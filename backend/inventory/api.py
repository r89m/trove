"""JSON API used by the Angular app. The OpenAPI schema is served at /api/openapi.json."""
from collections import Counter
from datetime import datetime, timedelta
import logging
from decimal import Decimal
from io import BytesIO
from typing import Literal

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import ProtectedError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.template import TemplateSyntaxError
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.csrf import ensure_csrf_cookie
from ninja import Field, File, NinjaAPI, Query, Schema, UploadedFile
from ninja.decorators import decorate_view
from ninja.errors import HttpError
from ninja.security import django_auth
from PIL import Image, ImageOps

from .label_layout import Layout, render_layout
from .labels import (
    BatchLabel,
    label_for,
    label_status,
    plan_sheets,
    record_prints,
    render_batch_pdf,
    render_label_pdf,
    render_label_preview,
)
from .models import (
    MAX_GRID_COLUMNS,
    AccessToken,
    MAX_GRID_ROWS,
    Box,
    Item,
    LabelBatchEntry,
    LabelPrint,
    LabelTemplate,
    Location,
    MoveEvent,
    Photo,
    ShareLink,
    same_cell,
    things_behind,
    things_in_front,
)
from .search import search as find
from .views import serve_protected

log = logging.getLogger(__name__)

MAX_PHOTO_PX = 2000
# How many item names a slot in a location's overview shows before "+N more".
SLOT_ITEM_PREVIEW = 3


class Api(NinjaAPI):
    def get_openapi_operation_id(self, operation) -> str:
        # Plain function names give the generated Angular client readable method names.
        return operation.view_func.__name__


api = Api(title="Trove", version="0.1.0", auth=django_auth)


# ---------------------------------------------------------------- schemas


class SessionOut(Schema):
    authenticated: bool
    username: str
    is_staff: bool
    needs_setup: bool
    can_edit_label_templates: bool = Field(description="May design label templates and preview unsaved ones")


class CredentialsIn(Schema):
    username: str
    password: str


GRID_REF_DESCRIPTION = 'The slot as a grid cell, e.g. "B2", when the parent has a grid and it is placed'


class LabelDefaultOut(Schema):
    """The label template a location sets for what is inside it, and which location sets it."""

    template: str = Field(description="The template's slug")
    template_name: str
    location_code: str
    location_name: str


def _label_default(found: "tuple[LabelTemplate, Location] | None") -> dict | None:
    if found is None:
        return None
    template, location = found
    return {
        "template": template.slug,
        "template_name": template.name,
        "location_code": location.code,
        "location_name": location.name,
    }


class LabelChangeOut(Schema):
    field: str = Field(description='The label field, e.g. "position"')
    label: str = Field(description='What to call it, e.g. "Position"')
    was: str | None = Field(description="As printed")
    now: str | None = Field(description="As it would print now")


class LabelStatusOut(Schema):
    """Whether the printed label still says what it would print now."""

    state: Literal["never", "current", "outdated"]
    printed_at: datetime | None
    template: str | None = Field(description="Slug of the template it was last printed with")
    template_name: str | None
    template_exists: bool = Field(description="False once that template has been deleted")
    changes: list[LabelChangeOut] = Field(description="Fields the printed label shows that have changed since")
    template_changed: bool = Field(description="The template was edited, or deleted, after printing")


class LocationOut(Schema):
    id: int
    code: str
    url: str
    name: str
    kind: Location.Kind
    parent_id: int | None
    position: int | None
    grid_ref: str | None = Field(description=GRID_REF_DESCRIPTION)
    grid_columns: int | None
    grid_rows: int | None
    behind_id: int | None = Field(description="The location directly behind this one")
    default_label_template: str | None = Field(
        description="Slug of the label template set here for what is inside (not inherited)"
    )
    path: str
    box_count: int

    @staticmethod
    def resolve_box_count(obj) -> int:
        return obj.boxes.count()

    @staticmethod
    def resolve_default_label_template(obj) -> str | None:
        return obj.default_label_template.slug if obj.default_label_template else None

    @staticmethod
    def resolve_grid_ref(obj) -> str | None:
        return obj.parent.grid_ref(obj.position) if obj.parent_id else None


class LocationIn(Schema):
    """A grid needs both columns and rows; leave both out (or null) for a plain list."""

    name: str
    kind: Location.Kind = Location.Kind.ROOM
    parent_id: int | None = None
    position: int | None = Field(None, ge=1)
    grid_columns: int | None = Field(None, ge=1, le=MAX_GRID_COLUMNS)
    grid_rows: int | None = Field(None, ge=1, le=MAX_GRID_ROWS)
    behind_id: int | None = None
    default_label_template: str | None = Field(
        None, description="Slug of the label template for what is inside; null to inherit from the parent"
    )


# Most locations "Add N shelves / drawers" creates in one go, and the highest number it starts at.
MAX_NUMBERED_LOCATIONS = 50
MAX_NUMBERED_START = 999


class NumberedLocationsIn(Schema):
    """Several child locations at once, named with a stem and a number: "Shelf 1", "Shelf 2"..."""

    stem: str = Field(description='The name before the number, e.g. "Shelf" or "Drawer"')
    count: int = Field(ge=1, le=MAX_NUMBERED_LOCATIONS)
    start: int = Field(1, ge=1, le=MAX_NUMBERED_START, description="The first one's number")
    kind: Location.Kind = Location.Kind.OTHER
    number_slots: bool = Field(
        True, description="Also put each in the slot of its number (in a grid, the cell), as if typed in by hand"
    )


class ItemOut(Schema):
    id: int
    name: str
    quantity: int
    notes: str


class ItemIn(Schema):
    name: str
    quantity: int = 1
    notes: str = ""


class PhotoOut(Schema):
    id: int
    caption: str
    url: str
    created_at: datetime

    @staticmethod
    def resolve_url(obj) -> str:
        return f"/api/photos/{obj.id}/file"


class SlotOut(Schema):
    """One thing directly inside a location: a child location (drawer, shelf...) or a box."""

    type: Literal["location", "box"]
    code: str
    name: str
    kind: Location.Kind | None = None
    position: int | None
    grid_ref: str | None = Field(description=GRID_REF_DESCRIPTION)
    cover_photo_url: str | None
    item_names: list[str] = Field(description=f"The first {SLOT_ITEM_PREVIEW} items, by name")
    item_count: int
    box_count: int | None = Field(None, description="Boxes anywhere inside a child location")


class CellOut(Schema):
    """One cell of a location's grid."""

    position: int
    grid_ref: str
    behind: list[str] = Field(description="Names of what is in the same cell of the location behind")


class LocationDetail(LocationOut):
    items: list[ItemOut]
    photos: list[PhotoOut]
    slots: list[SlotOut] = Field(description="Child locations and boxes in physical order")
    cells: list[CellOut] = Field(description="The grid's cells row by row, from A1; empty without a grid")
    behind_name: str | None = Field(description="Name of the location directly behind this one")
    label_default: LabelDefaultOut | None = Field(
        description="The template for this location's own label: the nearest default above it"
    )
    contents_label_default: LabelDefaultOut | None = Field(
        description="The template for labels of what is inside: this location's default, else the nearest above"
    )
    label_status: LabelStatusOut

    @staticmethod
    def resolve_label_status(obj) -> dict:
        return label_status(obj)

    @staticmethod
    def resolve_label_default(obj) -> dict | None:
        return _label_default(obj.own_label_default())

    @staticmethod
    def resolve_contents_label_default(obj) -> dict | None:
        return _label_default(obj.label_default())


class SlotPositionIn(Schema):
    type: Literal["location", "box"]
    code: str
    position: int | None = Field(None, ge=1)


class SearchHit(Schema):
    """A box or location found by a search, with the contents that matched."""

    type: Literal["location", "box"]
    code: str
    name: str
    description: str
    kind: Location.Kind | None = Field(None, description="For a location")
    location_path: str = Field(description="Where it is: the path of the location it is in, or empty")
    position: int | None
    grid_ref: str | None = Field(description=GRID_REF_DESCRIPTION)
    cover_photo_url: str | None
    matched_items: list[str] = Field(description="Its contents that matched")
    related: bool = Field(description="Found by meaning, not by the words typed, e.g. shears for scissors")


class MoveOut(Schema):
    from_path: str
    to_path: str
    moved_by: str
    moved_at: datetime

    @staticmethod
    def resolve_moved_by(obj) -> str:
        return obj.moved_by.username if obj.moved_by else ""


class BoxSummary(Schema):
    code: str
    name: str
    description: str
    location_id: int | None
    location_path: str
    position: int | None
    grid_ref: str | None = Field(description=GRID_REF_DESCRIPTION)
    photo_count: int
    cover_photo_url: str | None
    last_verified_at: datetime | None

    @staticmethod
    def resolve_location_path(obj) -> str:
        return obj.location.path if obj.location else ""

    @staticmethod
    def resolve_grid_ref(obj) -> str | None:
        return obj.location.grid_ref(obj.position) if obj.location else None

    @staticmethod
    def resolve_photo_count(obj) -> int:
        return len(obj.photos.all())

    @staticmethod
    def resolve_cover_photo_url(obj) -> str | None:
        photos = list(obj.photos.all())
        return f"/api/photos/{photos[0].id}/file" if photos else None


class SlotRef(Schema):
    type: Literal["location", "box"]
    code: str
    name: str


def _refs(things) -> list[dict]:
    return [
        {"type": "box" if isinstance(t, Box) else "location", "code": t.code, "name": t.name} for t in things
    ]


class BoxDetail(Schema):
    code: str
    name: str
    description: str
    location_id: int | None
    location_path: str
    position: int | None
    grid_ref: str | None = Field(description=GRID_REF_DESCRIPTION)
    behind: list[SlotRef] = Field(description="What sits directly behind this box, e.g. the back drawer")
    in_front: list[SlotRef] = Field(description="What sits directly in front of this box")
    label_default: LabelDefaultOut | None = Field(
        description="The template its location, or the nearest above, sets for its label"
    )
    url: str
    created_at: datetime
    updated_at: datetime
    last_verified_at: datetime | None
    items: list[ItemOut]
    photos: list[PhotoOut]
    moves: list[MoveOut]
    label_status: LabelStatusOut

    @staticmethod
    def resolve_label_status(obj) -> dict:
        return label_status(obj)

    @staticmethod
    def resolve_location_path(obj) -> str:
        return obj.location.path if obj.location else ""

    @staticmethod
    def resolve_grid_ref(obj) -> str | None:
        return obj.location.grid_ref(obj.position) if obj.location else None

    @staticmethod
    def resolve_behind(obj) -> list[dict]:
        return _refs(things_behind(obj.location, obj.position))

    @staticmethod
    def resolve_in_front(obj) -> list[dict]:
        return _refs(things_in_front(obj.location, obj.position))

    @staticmethod
    def resolve_label_default(obj) -> dict | None:
        return _label_default(obj.label_default())


class BoxIn(Schema):
    name: str
    description: str = ""
    location_id: int | None = None
    position: int | None = Field(None, ge=1)


# Most boxes "Add several boxes" creates in one go.
MAX_SEVERAL_BOXES = 50


class SeveralBoxesIn(Schema):
    """Several boxes at once, in one location: one name each, e.g. pasted one per line."""

    names: list[str] = Field(
        max_length=MAX_SEVERAL_BOXES * 4,
        description="One per box, in order. Spaces around a name are trimmed and blank ones skipped.",
    )
    fill_slots: bool = Field(
        False,
        description="Put each in the next free slot, in order: in a grid, the empty cells row by row from A1; "
        "otherwise the lowest numbers nothing here has. Decided when they are added.",
    )


class BoxPatch(Schema):
    """Only the fields sent are changed. Send `position: null` to clear the slot."""

    name: str | None = None
    description: str | None = None
    position: int | None = Field(None, ge=1)


class MoveIn(Schema):
    """Send `position` too to give the box its slot or cell in the same request (e.g. to undo a move)."""

    location_id: int | None
    position: int | None = Field(None, ge=1)


class CodeLookupOut(Schema):
    """What a label's code belongs to."""

    type: Literal["location", "box"]
    code: str
    name: str


class ShareOut(Schema):
    id: int
    url: str
    box_code: str | None
    box_name: str | None
    note: str
    created_at: datetime
    expires_at: datetime | None

    @staticmethod
    def resolve_box_code(obj) -> str | None:
        return obj.box.code if obj.box else None

    @staticmethod
    def resolve_box_name(obj) -> str | None:
        return obj.box.name if obj.box else None


class ShareIn(Schema):
    box_code: str | None = None
    note: str = ""
    expires_at: datetime | None = None


class LabelToPrintOut(Schema):
    """A box or location whose label is out of date or has never been printed."""

    type: Literal["location", "box"]
    code: str
    name: str
    location_path: str = Field(description="Where it is: the path of the location it is in, or empty")
    state: Literal["never", "outdated"]
    printed_at: datetime | None
    changes: list[LabelChangeOut]
    template_changed: bool
    template: str | None = Field(description="Slug of the template it was last printed with, if that still exists")
    default_template: str | None = Field(
        description="Slug of the default template for its label (its location's, or the nearest above)"
    )


class LabelPreviewOut(Schema):
    """The first page of the label PDF as it would print, as a PNG. Previewing records nothing as printed."""

    image: str = Field(description="data:image/png;base64,... of the first page")
    width_px: int
    height_px: int
    pages: int = Field(description="How many pages the whole PDF would have")
    labels: int = Field(description="How many labels the whole PDF would have")
    page_width_mm: float
    page_height_mm: float


# Bounds for a template sent inline: generous for any label stock, small enough to render quickly.
MAX_TEMPLATE_MM = 1000
MAX_TEMPLATE_SOURCE = 100_000


class LabelSizesIn(Schema):
    """Sizes in mm, rounded to 0.1 mm."""

    page_width_mm: float = Field(gt=0, le=MAX_TEMPLATE_MM, allow_inf_nan=False)
    page_height_mm: float = Field(gt=0, le=MAX_TEMPLATE_MM, allow_inf_nan=False)
    label_width_mm: float = Field(gt=0, le=MAX_TEMPLATE_MM, allow_inf_nan=False)
    label_height_mm: float = Field(gt=0, le=MAX_TEMPLATE_MM, allow_inf_nan=False)


class LabelTemplateIn(LabelSizesIn):
    """A label template's definition, as in LabelTemplate, without saving it.

    Either `html` (and `css`), or a `layout` from the label editor, from which they are generated.
    """

    html: str = Field("", max_length=MAX_TEMPLATE_SOURCE, description="Django template rendered once per label")
    css: str = Field("", max_length=MAX_TEMPLATE_SOURCE)
    layout: Layout | None = Field(None, description="A design from the label editor; html and css are then ignored")
    qr_glyph: bool = Field(
        False, description="A box (box labels) or a map pin (location labels) in the middle of the QR code; makes it denser"
    )


class LabelPreviewIn(Schema):
    template: LabelTemplateIn
    codes: list[str] = Field([], description="Box codes, in order")
    locations: list[str] = Field([], description="Location codes, after the boxes, in order")
    single: bool = Field(False, description="Just the first label, on its own, instead of page 1")


class LabelTemplateOut(Schema):
    slug: str
    name: str
    page_width_mm: float
    page_height_mm: float
    label_width_mm: float
    label_height_mm: float
    per_page: int
    has_layout: bool = Field(description="Designed in the label editor; otherwise hand-written (edited in admin)")
    qr_glyph: bool = Field(description="A box or a map pin in the middle of the QR code")
    default_for: int = Field(description="How many locations have it as their default label template")

    @staticmethod
    def resolve_default_for(obj) -> int:
        n = getattr(obj, "default_for", None)
        return n if n is not None else Location.objects.filter(default_label_template=obj).count()


class LabelTemplateDetail(LabelTemplateOut):
    layout: Layout | None = Field(description="The design, for a template made in the label editor")
    updated_at: datetime = Field(description="When what it prints last changed")


class LabelDesignIn(LabelSizesIn):
    """A label template designed in the label editor."""

    name: str = Field(min_length=1, max_length=100)
    layout: Layout
    qr_glyph: bool = Field(
        False, description="A box (box labels) or a map pin (location labels) in the middle of the QR code; makes it denser"
    )


# ---------------------------------------------------------------- auth


def _session(request) -> dict:
    user = request.user
    return {
        "authenticated": user.is_authenticated,
        "username": user.get_username() if user.is_authenticated else "",
        "is_staff": bool(user.is_staff),
        "needs_setup": not get_user_model().objects.exists(),
        "can_edit_label_templates": user.is_authenticated and can_edit_label_templates(user),
    }


@api.get("/auth/session", response=SessionOut, auth=None, tags=["auth"])
@decorate_view(ensure_csrf_cookie)
def get_session(request):
    return _session(request)


@api.post("/auth/login", response=SessionOut, auth=None, tags=["auth"])
def log_in(request, data: CredentialsIn):
    user = authenticate(request, username=data.username, password=data.password)
    if user is None:
        raise HttpError(401, "Wrong username or password")
    login(request, user)
    return _session(request)


@api.post("/auth/logout", response=SessionOut, auth=None, tags=["auth"])
def log_out(request):
    logout(request)
    return _session(request)


@api.post("/auth/setup", response=SessionOut, auth=None, tags=["auth"])
def setup_first_user(request, data: CredentialsIn):
    """Create the first (admin) account. Only works while no accounts exist."""
    User = get_user_model()
    if User.objects.exists():
        raise HttpError(403, "Setup has already been completed")
    try:
        validate_password(data.password)
    except ValidationError as e:
        raise HttpError(400, " ".join(e.messages))
    if not data.username.strip():
        raise HttpError(400, "Username is required")
    user = User.objects.create_superuser(username=data.username.strip(), password=data.password)
    login(request, user)
    return _session(request)


# ---------------------------------------------------------------- locations


@api.get("/locations", response=list[LocationOut], tags=["locations"])
def list_locations(request):
    """Every location as a tree, depth first, with siblings in physical order."""
    # Already in sibling order.
    locations = list(Location.objects.select_related("parent__parent__parent", "default_label_template"))
    children: dict[int | None, list[Location]] = {}
    for l in locations:
        children.setdefault(l.parent_id, []).append(l)
    known = {l.pk for l in locations}
    # A parent that is not in the list cannot happen, but would otherwise hide a whole subtree.
    roots = [l for l in locations if l.parent_id is None or l.parent_id not in known]
    ordered, stack, seen = [], list(reversed(roots)), set()
    while stack:
        node = stack.pop()
        if node.pk in seen:
            continue
        seen.add(node.pk)
        ordered.append(node)
        stack.extend(reversed(children.get(node.pk, [])))
    return ordered


def _cover_url(photos) -> str | None:
    photos = list(photos)
    return f"/api/photos/{photos[0].id}/file" if photos else None


def _slots(location: Location) -> list[dict]:
    children = list(location.children.prefetch_related("items", "photos"))
    boxes = list(location.boxes.prefetch_related("items", "photos"))
    # Boxes anywhere below each child, counted from two cheap queries rather than one per child.
    parents = dict(Location.objects.values_list("pk", "parent_id"))
    per_location = Counter(Box.objects.filter(location__isnull=False).values_list("location_id", flat=True))
    under = Counter()
    for location_id, n in per_location.items():
        node, seen = location_id, set()
        while node is not None and node not in seen:
            seen.add(node)
            under[node] += n
            node = parents.get(node)

    def contents(obj) -> dict:
        items = list(obj.items.all())
        return {
            "code": obj.code,
            "name": obj.name,
            "position": obj.position,
            "grid_ref": location.grid_ref(obj.position),
            "cover_photo_url": _cover_url(obj.photos.all()),
            "item_names": [i.name for i in items[:SLOT_ITEM_PREVIEW]],
            "item_count": len(items),
        }

    slots = [
        {"type": "location", "kind": c.kind, "box_count": under[c.pk], **contents(c)} for c in children
    ] + [{"type": "box", **contents(b)} for b in boxes]
    slots.sort(key=lambda s: (s["position"] is None, s["position"] or 0, s["name"].lower()))
    return slots


def _cells(location: Location) -> list[dict]:
    if not location.has_grid:
        return []
    behind: dict[int, list[str]] = {}
    if location.behind is not None:
        back = location.behind
        for thing in sorted([*back.children.all(), *back.boxes.all()], key=lambda t: t.name.lower()):
            if thing.position is not None:
                behind.setdefault(thing.position, []).append(thing.name)
    cells = []
    for position in range(1, location.cell_count + 1):
        target = same_cell(location, location.behind, position) if location.behind else None
        cells.append(
            {"position": position, "grid_ref": location.grid_ref(position), "behind": behind.get(target, [])}
        )
    return cells


def _location_detail(location: Location) -> Location:
    location.slots = _slots(location)
    location.cells = _cells(location)
    location.behind_name = location.behind.name if location.behind else None
    return location


def _location(code: str) -> Location:
    return get_object_or_404(
        Location.objects.select_related(
            "parent__parent__parent", "behind", "default_label_template", "label_print__template"
        ).prefetch_related(
            "items", "photos"
        ),
        code=code.upper(),
    )


@api.get("/codes/{code}", response=CodeLookupOut, tags=["locations"])
def look_up_code(request, code: str):
    """Whether a label's code is a box's or a location's, e.g. for a code typed in by hand."""
    code = code.strip().upper()
    for type_, model in (("box", Box), ("location", Location)):
        thing = model.objects.filter(code=code).only("code", "name").first()
        if thing is not None:
            return {"type": type_, "code": thing.code, "name": thing.name}
    raise HttpError(404, f"No box or location has the code {code}")


@api.get("/locations/code/{code}", response=LocationDetail, tags=["locations"])
def get_location(request, code: str):
    """A location with its own contents and photos, and its slots in physical order."""
    return _location_detail(_location(code))


@api.post("/locations/code/{code}/positions", response=LocationDetail, tags=["locations"])
def set_slot_positions(request, code: str, data: list[SlotPositionIn]):
    """Set the positions of things directly inside this location, all at once."""
    location = _location(code)
    with transaction.atomic():
        for slot in data:
            _check_slot(location, slot.position)
            model, parent = (Location, "parent") if slot.type == "location" else (Box, "location")
            updated = model.objects.filter(code=slot.code.upper(), **{parent: location}).update(
                position=slot.position
            )
            if not updated:
                raise HttpError(400, f"{slot.code} is not directly inside {location.name}")
    return _location_detail(location)


def _check_slot(parent: Location | None, position: int | None) -> None:
    """A slot in a grid has to be one of its cells."""
    if parent is not None and position is not None and parent.has_grid and position > parent.cell_count:
        raise HttpError(
            400, f"{parent.name} has a {parent.grid_columns} × {parent.grid_rows} grid, so no slot {position}"
        )


def _check_parent(location: Location | None, parent_id: int | None) -> None:
    if parent_id is None:
        return
    if not Location.objects.filter(pk=parent_id).exists():
        raise HttpError(400, "Parent location does not exist")
    if location is not None and parent_id in location.descendant_ids():
        raise HttpError(400, "A location cannot be moved inside itself")


def _save_location(location: Location, data: LocationIn) -> Location:
    """Create or update from the API, keeping slots in their cells when the grid changes."""
    _check_parent(location if location.pk else None, data.parent_id)
    if (data.grid_columns is None) != (data.grid_rows is None):
        raise HttpError(400, "Give the grid both columns and rows, or neither")
    parent = Location.objects.filter(pk=data.parent_id).first() if data.parent_id else None
    _check_slot(parent, data.position)
    fields = data.dict(exclude={"grid_columns", "grid_rows", "behind_id", "default_label_template"})
    for field, value in fields.items():
        setattr(location, field, value)
    behind = None
    if data.behind_id is not None:
        behind = Location.objects.filter(pk=data.behind_id).first()
        if behind is None:
            raise HttpError(400, "The location behind does not exist")
    template = None
    if data.default_label_template is not None:
        template = LabelTemplate.objects.filter(slug=data.default_label_template).first()
        if template is None:
            raise HttpError(400, "That label template does not exist")
    try:
        location.check_behind(behind)
        with transaction.atomic():
            if location.pk:
                location.set_grid(data.grid_columns, data.grid_rows)
            else:
                location.grid_columns, location.grid_rows = data.grid_columns, data.grid_rows
            location.behind = behind
            location.default_label_template = template
            location.save()
    except ValidationError as e:
        raise HttpError(400, " ".join(e.messages))
    return location


@api.post("/locations", response=LocationOut, tags=["locations"])
def create_location(request, data: LocationIn):
    return _save_location(Location(), data)


@api.post("/locations/code/{code}/numbered", response=list[LocationOut], tags=["locations"])
def add_numbered_locations(request, code: str, data: NumberedLocationsIn):
    """Add several shelves or drawers inside this location in one step, e.g. Shelf 1 to Shelf 5.

    Each is an ordinary location, created as one would be on its own. Either all are added or,
    if any is refused (e.g. a slot outside the grid), none.
    """
    parent = _location(code)
    stem = " ".join(data.stem.split())
    if not stem:
        raise HttpError(400, "Give them a name, e.g. Shelf")
    last = data.start + data.count - 1
    name_length = Location._meta.get_field("name").max_length
    if len(f"{stem} {last}") > name_length:
        raise HttpError(400, f"The name is too long: at most {name_length} characters with the number")
    created = []
    with transaction.atomic():
        for number in range(data.start, last + 1):
            spec = LocationIn(
                name=f"{stem} {number}",
                kind=data.kind,
                parent_id=parent.pk,
                position=number if data.number_slots else None,
            )
            created.append(_save_location(Location(), spec))
    return created


@api.put("/locations/{location_id}", response=LocationOut, tags=["locations"])
def update_location(request, location_id: int, data: LocationIn):
    """Replace a location's settings. Changing the grid keeps everything in its row and column,
    and is refused if that would leave something outside the grid."""
    return _save_location(get_object_or_404(Location, pk=location_id), data)


@api.delete("/locations/{location_id}", response={204: None}, tags=["locations"])
def delete_location(request, location_id: int):
    """Delete an empty location. Its own contents list and photos go with it."""
    location = get_object_or_404(Location, pk=location_id)
    if location.boxes.exists():
        raise HttpError(409, "Move the boxes out of this location first")
    if location.children.exists():
        raise HttpError(409, "Remove the locations inside this one first")
    files = [photo.image for photo in location.photos.all()]
    try:
        location.delete()
    except ProtectedError:
        raise HttpError(409, "Remove the locations inside this one first")
    # Only once the rows are gone, so a failed delete never leaves photos without files.
    for image in files:
        image.delete(save=False)
    return 204, None


# ---------------------------------------------------------------- boxes


def _boxes():
    return Box.objects.select_related(
        "location__parent__parent__parent", "location__behind", "label_print__template"
    ).prefetch_related("photos")


def _box(code: str) -> Box:
    return get_object_or_404(_boxes(), code=code.upper())


@api.get("/boxes", response=list[BoxSummary], tags=["boxes"])
def list_boxes(request, location_id: int | None = None):
    """List boxes, by name; with `location_id`, those in that location or anywhere below it."""
    boxes = _boxes()
    if location_id is not None:
        location = get_object_or_404(Location, pk=location_id)
        boxes = boxes.filter(location_id__in=location.descendant_ids())
    return boxes


# ---------------------------------------------------------------- search


@api.get("/search", response=list[SearchHit], tags=["search"])
def search(request, q: str, location_id: int | None = None):
    """Boxes and locations whose names, descriptions, codes or contents match `q`.

    Words match as typed, by prefix ("sciss") and by stem ("screws" for "screw"), and the matches
    come first, best first. Then come up to a few `related` ones found by meaning ("shears" for
    "scissors") when the search model is available. With `location_id`, only that location and
    what is inside it are searched.
    """
    within = set(get_object_or_404(Location, pk=location_id).descendant_ids()) if location_id is not None else None
    return search_results(q, within)


def search_results(q: str, within: set[int] | None = None) -> list[dict]:
    """Search hits as SearchHit dicts, best first. Also used by the MCP server (inventory.mcp)."""
    hits = find(q, within)
    boxes = _boxes().in_bulk([h.pk for h in hits if h.type == "box"])
    locations = (
        Location.objects.select_related("parent__parent__parent")
        .prefetch_related("photos")
        .in_bulk([h.pk for h in hits if h.type == "location"])
    )
    names = dict(Item.objects.filter(pk__in={i for h in hits for i in h.item_ids}).values_list("pk", "name"))
    results = []
    for hit in hits:
        thing = boxes.get(hit.pk) if hit.type == "box" else locations.get(hit.pk)
        if thing is None:
            continue
        place = thing.location if hit.type == "box" else thing.parent
        results.append(
            {
                "type": hit.type,
                "code": thing.code,
                "name": thing.name,
                "description": getattr(thing, "description", ""),
                "kind": thing.kind if hit.type == "location" else None,
                "location_path": place.path if place else "",
                "position": thing.position,
                "grid_ref": place.grid_ref(thing.position) if place else None,
                "cover_photo_url": _cover_url(thing.photos.all()),
                "matched_items": sorted((names[i] for i in hit.item_ids if i in names), key=str.lower),
                "related": hit.related,
            }
        )
    return results


NO_SLOT_WITHOUT_LOCATION = "Give the box a location before giving it a slot"


def _new_box(request, data: BoxIn) -> Box:
    """A new box, checked and recorded as arriving in its location; one path for one box or several."""
    if data.location_id is not None and not Location.objects.filter(pk=data.location_id).exists():
        raise HttpError(400, "Location does not exist")
    if data.position is not None and data.location_id is None:
        raise HttpError(400, NO_SLOT_WITHOUT_LOCATION)
    _check_slot(Location.objects.filter(pk=data.location_id).first(), data.position)
    box = Box.objects.create(**data.dict())
    if box.location_id:
        MoveEvent.objects.create(
            box=box, to_location=box.location, to_path=box.location.path, moved_by=request.user
        )
    return box


@api.post("/boxes", response=BoxDetail, tags=["boxes"])
def create_box(request, data: BoxIn):
    return _new_box(request, data)


def _free_slots(location: Location, count: int) -> list[int]:
    """The first `count` positions with nothing directly in this location at them: in a grid, its
    empty cells row by row; otherwise the lowest unused numbers. Fewer when the grid is short of cells."""
    taken = set(location.children.exclude(position=None).values_list("position", flat=True))
    taken |= set(location.boxes.exclude(position=None).values_list("position", flat=True))
    last = location.cell_count if location.has_grid else len(taken) + count
    return [p for p in range(1, last + 1) if p not in taken][:count]


@api.post("/locations/code/{code}/boxes", response=list[BoxSummary], tags=["boxes"])
def add_several_boxes(request, code: str, data: SeveralBoxesIn):
    """Add several boxes to this location in one step, e.g. names pasted one per line.

    Each is an ordinary box, created and recorded as one added on its own would be. With
    `fill_slots`, the free slots are worked out here, as they are added. Either all are added or,
    if any is refused (e.g. too few free cells in the grid), none.
    """
    location = _location(code)
    names = [" ".join(n.split()) for n in data.names]
    names = [n for n in names if n]
    if not names:
        raise HttpError(400, "Give at least one name, one per line")
    if len(names) > MAX_SEVERAL_BOXES:
        raise HttpError(400, f"Add at most {MAX_SEVERAL_BOXES} boxes at a time")
    name_length = Box._meta.get_field("name").max_length
    too_long = [n for n in names if len(n) > name_length]
    if too_long:
        raise HttpError(400, f"A name can be at most {name_length} characters: {too_long[0][:30]}…")
    with transaction.atomic():
        positions: list[int | None] = [None] * len(names)
        if data.fill_slots:
            positions = _free_slots(location, len(names))
            if len(positions) < len(names):
                free = len(positions)
                raise HttpError(
                    400,
                    f"{location.name} has {free} free {'cell' if free == 1 else 'cells'}, not enough for "
                    f"{len(names)} boxes. Add fewer, or add them without filling the free cells.",
                )
        created = [
            _new_box(request, BoxIn(name=name, location_id=location.pk, position=position))
            for name, position in zip(names, positions)
        ]
    by_pk = _boxes().in_bulk([b.pk for b in created])
    return [by_pk[b.pk] for b in created]


@api.get("/boxes/{code}", response=BoxDetail, tags=["boxes"])
def get_box(request, code: str):
    return _box(code)


@api.patch("/boxes/{code}", response=BoxDetail, tags=["boxes"])
def update_box(request, code: str, data: BoxPatch):
    box = _box(code)
    for field, value in data.dict(exclude_unset=True).items():
        # null means "leave alone" for the text fields, but "no slot" for the position.
        if value is not None or field == "position":
            setattr(box, field, value)
    if box.position is not None and box.location_id is None:
        raise HttpError(400, NO_SLOT_WITHOUT_LOCATION)
    _check_slot(box.location, box.position)
    box.save()
    return box


@api.delete("/boxes/{code}", response={204: None}, tags=["boxes"])
def delete_box(request, code: str):
    box = _box(code)
    for photo in box.photos.all():
        photo.image.delete(save=False)
    box.delete()
    return 204, None


@api.post("/boxes/{code}/move", response=BoxDetail, tags=["boxes"])
def move_box(request, code: str, data: MoveIn):
    """Move a box, recording the move; its old slot is cleared unless `position` is sent."""
    box = _box(code)
    target = get_object_or_404(Location, pk=data.location_id) if data.location_id else None
    position_sent = "position" in data.model_fields_set
    if position_sent:
        if data.position is not None and target is None:
            raise HttpError(400, NO_SLOT_WITHOUT_LOCATION)
        _check_slot(target, data.position)
    moving = (target.pk if target else None) != box.location_id
    if not moving and not position_sent:
        return box
    with transaction.atomic():
        if moving:
            MoveEvent.objects.create(
                box=box,
                from_location=box.location,
                to_location=target,
                from_path=box.location.path if box.location else "",
                to_path=target.path if target else "",
                moved_by=request.user,
            )
            box.location = target
            box.position = None  # its old slot means nothing in the new place
        if position_sent:
            box.position = data.position
        box.save()
    return box


@api.post("/boxes/{code}/verify", response=BoxDetail, tags=["boxes"])
def verify_box(request, code: str):
    """Record that someone has just checked the box's contents match its record."""
    box = _box(code)
    box.last_verified_at = timezone.now()
    box.save()
    return box


# ---------------------------------------------------------------- items & photos


def _new_item(data: ItemIn, **owner) -> Item:
    if not data.name.strip():
        raise HttpError(400, "Item name is required")
    return Item.objects.create(**owner, **data.dict())


@api.post("/boxes/{code}/items", response=ItemOut, tags=["items"])
def add_item(request, code: str, data: ItemIn):
    return _new_item(data, box=_box(code))


@api.post("/locations/code/{code}/items", response=ItemOut, tags=["items"])
def add_location_item(request, code: str, data: ItemIn):
    """Add to the contents list of a fixed drawer or shelf itself (not a box in it)."""
    return _new_item(data, location=_location(code))


@api.delete("/items/{item_id}", response={204: None}, tags=["items"])
def delete_item(request, item_id: int):
    get_object_or_404(Item, pk=item_id).delete()
    return 204, None


def _as_jpeg(image: UploadedFile) -> ContentFile:
    """The upload upright, at most MAX_PHOTO_PX on its longer side, as a JPEG; 400 if it is not an image."""
    try:
        img = ImageOps.exif_transpose(Image.open(image))
        img.thumbnail((MAX_PHOTO_PX, MAX_PHOTO_PX))
        out = BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=85)
    except Exception:
        raise HttpError(400, "That file could not be read as an image")
    return ContentFile(out.getvalue())


def _new_photo(image: UploadedFile, code: str, **owner) -> Photo:
    photo = Photo(**owner)
    photo.image.save(f"{code}.jpg", _as_jpeg(image))
    return photo


@api.post("/boxes/{code}/photos", response=PhotoOut, tags=["photos"])
def add_photo(request, code: str, image: UploadedFile = File(...)):
    box = _box(code)
    return _new_photo(image, box.code, box=box)


@api.post("/locations/code/{code}/photos", response=PhotoOut, tags=["photos"])
def add_location_photo(request, code: str, image: UploadedFile = File(...)):
    location = _location(code)
    return _new_photo(image, location.code, location=location)


@api.delete("/photos/{photo_id}", response={204: None}, tags=["photos"])
def delete_photo(request, photo_id: int):
    photo = get_object_or_404(Photo, pk=photo_id)
    photo.image.delete(save=False)
    photo.delete()
    return 204, None


@api.post("/photos/{photo_id}/replace", response=PhotoOut, tags=["photos"])
def replace_photo(request, photo_id: int, image: UploadedFile = File(...)):
    """Swap a photo's image for a new one, keeping its caption and its place in the order (so the first
    photo stays the cover). The result is a new photo with a new id, and so a new URL: the old one may be
    cached for a day. If the upload is not an image, nothing changes."""
    old = get_object_or_404(Photo, pk=photo_id)
    owner = old.box or old.location
    content = _as_jpeg(image)
    photo = Photo(box_id=old.box_id, location_id=old.location_id, caption=old.caption)
    photo.image.save(f"{owner.code}.jpg", content, save=False)
    try:
        with transaction.atomic():
            photo.save()
            # Photos are ordered by created_at: taking the old one's puts this one in its place.
            Photo.objects.filter(pk=photo.pk).update(created_at=old.created_at)
            old.delete()
    except Exception:
        photo.image.delete(save=False)
        raise
    # Only once the rows are swapped, so a failure never leaves a photo without its file.
    old.image.delete(save=False)
    photo.created_at = old.created_at
    return photo


@api.get("/photos/{photo_id}/file", include_in_schema=False)
def photo_file(request, photo_id: int):
    return serve_protected(get_object_or_404(Photo, pk=photo_id).image)


# ---------------------------------------------------------------- personal access tokens (MCP)


class AccessTokenOut(Schema):
    id: int
    name: str
    prefix: str = Field(description='The start of the token, e.g. "trove_Ab3x", to tell tokens apart')
    owner: str = Field(description="Username of the token's owner")
    mine: bool
    created_at: datetime
    last_used_at: datetime | None = Field(description="Updated at most every few minutes")


class AccessTokensOut(Schema):
    mcp_url: str = Field(description="The MCP server's address, for configuring a client")
    can_manage_all: bool = Field(description="Sees and may revoke everyone's tokens (an admin)")
    tokens: list[AccessTokenOut]


class AccessTokenIn(Schema):
    name: str = Field(description='What the token is for, e.g. "Claude on my laptop"')


class NewAccessTokenOut(AccessTokenOut):
    token: str = Field(description="The token itself. Shown only this once; only a hash is kept")


def can_manage_all_tokens(user) -> bool:
    """Who sees and may revoke everyone's tokens: whoever may change them in Django admin."""
    return user.is_active and user.is_staff and user.has_perm("inventory.change_accesstoken")


def _token_out(token: AccessToken, user) -> dict:
    return {
        "id": token.pk, "name": token.name, "prefix": token.prefix, "owner": token.owner.get_username(),
        "mine": token.owner_id == user.pk, "created_at": token.created_at, "last_used_at": token.last_used_at,
    }


def _visible_tokens(user):
    tokens = AccessToken.objects.filter(revoked_at__isnull=True).select_related("owner")
    return tokens if can_manage_all_tokens(user) else tokens.filter(owner=user)


@api.get("/access-tokens", response=AccessTokensOut, tags=["tokens"])
def list_access_tokens(request):
    """Your personal tokens for the MCP server; an admin sees everyone's."""
    user = request.user
    return {
        "mcp_url": f"{settings.PUBLIC_URL}/api/mcp",
        "can_manage_all": can_manage_all_tokens(user),
        "tokens": [_token_out(t, user) for t in _visible_tokens(user)],
    }


@api.post("/access-tokens", response=NewAccessTokenOut, tags=["tokens"])
def create_access_token(request, data: AccessTokenIn):
    name = data.name.strip()
    if not name:
        raise HttpError(400, "Give the token a name")
    if len(name) > 100:
        raise HttpError(400, "The name can be at most 100 characters")
    record, token = AccessToken.issue(request.user, name)
    return {**_token_out(record, request.user), "token": token}


@api.delete("/access-tokens/{token_id}", response={204: None}, tags=["tokens"])
def revoke_access_token(request, token_id: int):
    """Stops a token working at once. It is kept, revoked, for the record (see Django admin)."""
    token = get_object_or_404(_visible_tokens(request.user), pk=token_id)
    token.revoked_at = timezone.now()
    token.save(update_fields=["revoked_at"])
    return 204, None


# ---------------------------------------------------------------- share links


@api.get("/shares", response=list[ShareOut], tags=["shares"])
def list_shares(request, box_code: str | None = None):
    shares = ShareLink.objects.select_related("box")
    if box_code:
        shares = shares.filter(box__code=box_code.upper())
    return shares


@api.post("/shares", response=ShareOut, tags=["shares"])
def create_share(request, data: ShareIn):
    box = _box(data.box_code) if data.box_code else None
    return ShareLink.objects.create(
        box=box, note=data.note, expires_at=data.expires_at, created_by=request.user
    )


@api.delete("/shares/{share_id}", response={204: None}, tags=["shares"])
def delete_share(request, share_id: int):
    get_object_or_404(ShareLink, pk=share_id).delete()
    return 204, None


# ---------------------------------------------------------------- labels


@api.get("/label-templates", response=list[LabelTemplateOut], tags=["labels"])
def list_label_templates(request):
    return _templates()


def _templates():
    counts = Counter(
        Location.objects.filter(default_label_template__isnull=False).values_list("default_label_template_id", flat=True)
    )
    templates = list(LabelTemplate.objects.all())
    for t in templates:
        t.default_for = counts[t.pk]
    return templates


def _require_template_editor(request) -> None:
    if not can_edit_label_templates(request.user):
        raise HttpError(403, "Only those who can edit label templates can do that")


def _design(slug: str) -> LabelTemplate:
    """A template made in the label editor; a hand-written one cannot be changed here."""
    template = get_object_or_404(LabelTemplate, slug=slug)
    if template.layout is None:
        raise HttpError(
            409, f"“{template.name}” is written by hand in HTML, so it can only be changed in Admin"
        )
    return template


def _unique_slug(name: str) -> str:
    from .management.commands.seed_label_templates import TEMPLATES

    # Never a built-in's slug, even one deleted since: seeding would bring it back on top of this one.
    reserved = {t[0] for t in TEMPLATES}
    base = slugify(name)[:40].strip("-") or "label"
    slug, n = base, 1
    while slug in reserved or LabelTemplate.objects.filter(slug=slug).exists():
        n += 1
        slug = f"{base}-{n}"
    return slug


def _apply_design(template: LabelTemplate, data: LabelDesignIn) -> LabelTemplate:
    name = data.name.strip()
    if not name:
        raise HttpError(400, "Give the design a name")
    template.name = name
    template.page_width_mm = _mm(data.page_width_mm)
    template.page_height_mm = _mm(data.page_height_mm)
    template.label_width_mm = _mm(data.label_width_mm)
    template.label_height_mm = _mm(data.label_height_mm)
    if template.label_width_mm > template.page_width_mm or template.label_height_mm > template.page_height_mm:
        raise HttpError(400, "The label is larger than the page: make the page at least as large as one label")
    template.layout = data.layout.model_dump(mode="json")
    template.qr_glyph = data.qr_glyph
    if template.pk is None:
        template.slug = _unique_slug(name)
    template.save()  # generates html and css from the layout
    template.default_for = Location.objects.filter(default_label_template=template).count()
    return template


@api.get("/label-templates/{slug}", response=LabelTemplateDetail, tags=["labels"])
def get_label_template(request, slug: str):
    """One template, with its design when it was made in the label editor."""
    _require_template_editor(request)
    return get_object_or_404(LabelTemplate, slug=slug)


@api.post("/label-templates", response=LabelTemplateDetail, tags=["labels"])
def create_label_design(request, data: LabelDesignIn):
    """A new template designed in the label editor. Its slug comes from the name and never changes."""
    _require_template_editor(request)
    with transaction.atomic():
        return _apply_design(LabelTemplate(), data)


@api.put("/label-templates/{slug}", response=LabelTemplateDetail, tags=["labels"])
def update_label_design(request, slug: str, data: LabelDesignIn):
    """Replace a designed template's name, sizes and layout. Hand-written templates are refused (409)."""
    _require_template_editor(request)
    with transaction.atomic():
        return _apply_design(_design(slug), data)


@api.post("/label-templates/{slug}/duplicate", response=LabelTemplateDetail, tags=["labels"])
def duplicate_label_design(request, slug: str):
    """A copy of a designed template, named "Copy of ..."."""
    _require_template_editor(request)
    source = _design(slug)
    data = LabelDesignIn(
        name=f"Copy of {source.name}"[:100],
        page_width_mm=float(source.page_width_mm),
        page_height_mm=float(source.page_height_mm),
        label_width_mm=float(source.label_width_mm),
        label_height_mm=float(source.label_height_mm),
        layout=Layout.model_validate(source.layout),
        qr_glyph=source.qr_glyph,
    )
    with transaction.atomic():
        return _apply_design(LabelTemplate(), data)


@api.delete("/label-templates/{slug}", response={204: None}, tags=["labels"])
def delete_label_design(request, slug: str):
    """Delete a designed template. Locations using it as their default go back to inheriting one."""
    _require_template_editor(request)
    _design(slug).delete()
    return 204, None


def _things_to_label(codes: list[str], locations: list[str]) -> list:
    """The boxes in `codes` followed by the locations in `locations`, in the order given; unknown codes left out."""
    codes = [c.upper() for c in codes]
    locations = [c.upper() for c in locations]
    boxes = {b.code: b for b in _boxes().filter(code__in=codes)}
    places = {
        l.code: l
        for l in Location.objects.select_related("parent__parent__parent").filter(code__in=locations)
    }
    things = [boxes[c] for c in codes if c in boxes] + [places[c] for c in locations if c in places]
    if not things:
        raise HttpError(400, "Nothing to print")
    return things


@api.get("/labels.pdf", include_in_schema=False)
def labels_pdf(
    request,
    template: str,
    codes: list[str] = Query(default=[]),
    locations: list[str] = Query(default=[]),
):
    """Labels for the boxes in `codes` followed by the locations in `locations`, in the order given."""
    label_template = get_object_or_404(LabelTemplate, slug=template)
    things = _things_to_label(codes, locations)
    labels = [label_for(t) for t in things]
    # Opening the PDF counts as printing: note what each label says, read while rendering it.
    used: list[dict] = []
    pdf = render_label_pdf(label_template, labels, used=used)
    if len(used) == len(things):  # always, unless rendering is replaced (in tests)
        record_prints(label_template, things, used, request.user)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="labels.pdf"'
    return response


def _preview(template: LabelTemplate, codes: list[str], locations: list[str], single: bool = False) -> dict:
    """The first page of the PDF labels.pdf would serve, without recording anything as printed."""
    labels = [label_for(t) for t in _things_to_label(codes, locations)]
    try:
        preview = render_label_preview(template, labels, single=single)
    except TemplateSyntaxError as e:
        raise HttpError(400, f"The template has an error: {e}")
    except Exception as e:  # a broken template or stylesheet can fail in many ways; say so instead of a 500
        log.exception("Label preview failed")
        raise HttpError(400, f"The label could not be rendered: {e}")
    return {
        "image": preview.data_uri,
        "width_px": preview.width_px,
        "height_px": preview.height_px,
        "pages": preview.pages,
        "labels": preview.labels,
        "page_width_mm": template.label_width_mm if single else template.page_width_mm,
        "page_height_mm": template.label_height_mm if single else template.page_height_mm,
    }


@api.get("/labels/preview", response=LabelPreviewOut, tags=["labels"])
def preview_labels(
    request,
    template: str,
    codes: list[str] = Query(default=[]),
    locations: list[str] = Query(default=[]),
):
    """Page 1 of the label PDF for these boxes and locations with a saved template. Records nothing as printed."""
    return _preview(get_object_or_404(LabelTemplate, slug=template), codes, locations)


def _mm(value: float) -> Decimal:
    """A size as LabelTemplate stores it: to 0.1 mm, and never 0."""
    return max(Decimal(str(round(value, 1))), Decimal("0.1"))


def can_edit_label_templates(user) -> bool:
    """Who may preview an unsaved template: whoever may change templates in Django admin."""
    return user.is_active and user.is_staff and user.has_perm("inventory.change_labeltemplate")


@api.post("/labels/preview", response=LabelPreviewOut, tags=["labels"])
def preview_label_template(request, data: LabelPreviewIn):
    """Page 1 of the label PDF with a template given inline (not saved), e.g. one being edited.

    Give html and css, or a layout from the label editor. With `single`, the picture is just the
    first label. Only for those allowed to edit templates in admin, since the template is code run
    on the server. Records nothing as printed.
    """
    if not can_edit_label_templates(request.user):
        raise HttpError(403, "Only those who can edit label templates can preview one")
    t = data.template
    html, css = t.html, t.css
    if t.layout is not None:
        _, html, css = render_layout(t.layout)
    template = LabelTemplate(
        name="Preview",
        page_width_mm=_mm(t.page_width_mm),
        page_height_mm=_mm(t.page_height_mm),
        label_width_mm=_mm(t.label_width_mm),
        label_height_mm=_mm(t.label_height_mm),
        html=html,
        css=css,
        qr_glyph=t.qr_glyph,
    )
    return _preview(template, data.codes, data.locations, single=data.single)


@api.get("/label-status", response=list[LabelToPrintOut], tags=["labels"])
def labels_to_print(request):
    """Every box and location whose label is out of date, then those never printed.

    Worked out from a handful of queries: the whole location tree is loaded once and linked up in
    memory, so paths, slots, what is behind and default templates need no further queries.
    """
    templates = LabelTemplate.objects.in_bulk()
    locations = list(Location.objects.all())
    by_id = {l.pk: l for l in locations}
    boxes = list(Box.objects.all())
    for l in locations:
        l.parent = by_id.get(l.parent_id)
        l.behind = by_id.get(l.behind_id)
        l.default_label_template = templates.get(l.default_label_template_id)
        l._slots_by_position = {}
    for b in boxes:
        b.location = by_id.get(b.location_id)
    for thing, parent_id in [*((l, l.parent_id) for l in locations), *((b, b.location_id) for b in boxes)]:
        if parent_id in by_id and thing.position is not None:
            by_id[parent_id]._slots_by_position.setdefault(thing.position, []).append(thing)
    for l in locations:
        for slot in l._slots_by_position.values():
            slot.sort(key=lambda t: t.name.lower())
    prints = {}
    for p in LabelPrint.objects.all():
        p.template = templates.get(p.template_id)
        prints[("box", p.box_id) if p.box_id else ("location", p.location_id)] = p

    found = []
    for kind, thing in [*(("box", b) for b in boxes), *(("location", l) for l in locations)]:
        status = label_status(thing, prints.get((kind, thing.pk)))
        if status["state"] == "current":
            continue
        place = thing.location if kind == "box" else thing.parent
        default = thing.label_default() if kind == "box" else thing.own_label_default()
        found.append(
            {
                "type": kind,
                "code": thing.code,
                "name": thing.name,
                "location_path": place.path if place else "",
                "state": status["state"],
                "printed_at": status["printed_at"],
                "changes": status["changes"],
                "template_changed": status["template_changed"],
                "template": status["template"] if status["template_exists"] else None,
                "default_template": default[0].slug if default else None,
            }
        )
    found.sort(key=lambda f: (f["state"] != "outdated", f["location_path"].lower(), f["name"].lower()))
    return found


# ---------------------------------------------------------------- print batch

# The last cleared batch can be restored for this long, unless cleared again first.
CLEARED_BATCH_DAYS = 30
MAX_BATCH_ADD = 500


class BatchEntryIn(Schema):
    type: Literal["box", "location"]
    code: str
    template: str | None = Field(
        None, description="Slug of the template to print it with; null for the one it would print with now"
    )


class BatchAddIn(Schema):
    entries: list[BatchEntryIn] = Field(max_length=MAX_BATCH_ADD)


class BatchEntryPatch(Schema):
    template: str = Field(description="Slug of the template to print it with")


class BatchEntryOut(Schema):
    id: int
    type: Literal["box", "location"]
    code: str
    name: str
    location_path: str = Field(description="Where it is: the path of the location it is in, or empty")
    template: str | None = Field(description="Slug of the template it prints with; null when there is none at all")
    template_name: str | None
    template_fallback: bool = Field(
        description="The template chosen for it was deleted, so it prints with its default instead"
    )


class BatchGroupOut(Schema):
    """Labels cut the same way (same page and label size), so they share sheets, whatever their templates."""

    stock: str = Field(description='The stock, smaller side first, e.g. "100x150"')
    page_width_mm: float
    page_height_mm: float
    label_width_mm: float
    label_height_mm: float
    per_page: int
    labels: int
    sheets: int
    empty_spaces: int = Field(description="Unused labels on the last sheet")
    entries: list[int] = Field(description="Entry ids in the order they print")


class BatchStockOut(Schema):
    stock: str
    labels: int
    sheets: int


class ClearedBatchOut(Schema):
    labels: int
    cleared_at: datetime


class LabelBatchOut(Schema):
    """The signed-in user's print batch, in the order it prints, and how much stock it takes."""

    entries: list[BatchEntryOut]
    groups: list[BatchGroupOut]
    stocks: list[BatchStockOut] = Field(description="Sheets per stock size, in the order they print")
    labels: int
    sheets: int
    cleared: ClearedBatchOut | None = Field(description="The last cleared batch, while it can still be restored")


def _batch(user):
    return LabelBatchEntry.objects.filter(owner=user).select_related(
        "template",
        "box__location__parent__parent__parent",
        "location__parent__parent__parent",
    )


def _would_print_with(thing, templates: list[LabelTemplate] | None = None) -> LabelTemplate | None:
    """The template a thing's label is printed with when none is chosen: its default, else the last one used, else the first."""
    default = thing.label_default() if isinstance(thing, Box) else thing.own_label_default()
    if default is not None:
        return default[0]
    try:
        last = thing.label_print.template
    except LabelPrint.DoesNotExist:
        last = None
    if last is not None:
        return last
    if templates is not None:
        return templates[0] if templates else None
    return LabelTemplate.objects.first()


def _batch_labels(entries: list[LabelBatchEntry]) -> tuple[list[BatchLabel], list[LabelBatchEntry]]:
    """The entries as labels to print, each with its template; and those with no template at all."""
    templates = list(LabelTemplate.objects.all())
    labels, unprintable = [], []
    for entry in entries:
        template = entry.template or _would_print_with(entry.thing, templates)
        if template is None:
            unprintable.append(entry)
        else:
            labels.append(BatchLabel(entry.thing, template, entry))
    return labels, unprintable


def _batch_out(user) -> dict:
    LabelBatchEntry.objects.filter(
        owner=user, cleared_at__lt=timezone.now() - timedelta(days=CLEARED_BATCH_DAYS)
    ).delete()
    entries = list(_batch(user))
    active = [e for e in entries if e.cleared_at is None]
    cleared = [e for e in entries if e.cleared_at is not None]
    labels, unprintable = _batch_labels(active)
    groups = plan_sheets(labels)

    def entry_out(entry: LabelBatchEntry, template: LabelTemplate | None) -> dict:
        thing = entry.thing
        place = thing.location if entry.box_id else thing.parent
        return {
            "id": entry.pk,
            "type": "box" if entry.box_id else "location",
            "code": thing.code,
            "name": thing.name,
            "location_path": place.path if place else "",
            "template": template.slug if template else None,
            "template_name": template.name if template else None,
            "template_fallback": entry.template_id is None,
        }

    stocks: dict[str, dict] = {}
    for g in groups:
        s = stocks.setdefault(g.stock, {"stock": g.stock, "labels": 0, "sheets": 0})
        s["labels"] += len(g.labels)
        s["sheets"] += g.sheet_count
    return {
        "entries": [entry_out(l.key, l.template) for g in groups for l in g.labels]
        + [entry_out(e, None) for e in unprintable],
        "groups": [
            {
                "stock": g.stock,
                "page_width_mm": g.page_width_mm,
                "page_height_mm": g.page_height_mm,
                "label_width_mm": g.label_width_mm,
                "label_height_mm": g.label_height_mm,
                "per_page": g.per_page,
                "labels": len(g.labels),
                "sheets": g.sheet_count,
                "empty_spaces": g.empty_spaces,
                "entries": [l.key.pk for l in g.labels],
            }
            for g in groups
        ],
        "stocks": list(stocks.values()),
        "labels": len(labels),
        "sheets": sum(g.sheet_count for g in groups),
        "cleared": {"labels": len(cleared), "cleared_at": max(e.cleared_at for e in cleared)} if cleared else None,
    }


def _same_entry(entry: LabelBatchEntry):
    """The user's other entries in the current batch for the same thing and template."""
    return LabelBatchEntry.objects.filter(
        owner_id=entry.owner_id, cleared_at__isnull=True, box_id=entry.box_id, location_id=entry.location_id,
        template_id=entry.template_id,
    ).exclude(pk=entry.pk)


@api.get("/label-batch", response=LabelBatchOut, tags=["label batch"])
def get_label_batch(request):
    """Your print batch: labels collected to print together, laid out to use as few sheets as possible."""
    return _batch_out(request.user)


@api.post("/label-batch/entries", response=LabelBatchOut, tags=["label batch"])
def add_to_label_batch(request, data: BatchAddIn):
    """Add boxes and locations to your print batch. One already in it with the same template stays as it is."""
    with transaction.atomic():
        for item in data.entries:
            code = item.code.upper()
            if item.type == "box":
                thing = get_object_or_404(Box, code=code)
            else:
                thing = get_object_or_404(Location, code=code)
            template = (
                get_object_or_404(LabelTemplate, slug=item.template) if item.template else _would_print_with(thing)
            )
            if template is None:
                raise HttpError(400, "There are no label templates yet")
            entry = LabelBatchEntry(owner=request.user, template=template, **{item.type: thing})
            if not _same_entry(entry).exists():
                entry.save()
    return _batch_out(request.user)


def _entry(request, entry_id: int) -> LabelBatchEntry:
    return get_object_or_404(LabelBatchEntry, pk=entry_id, owner=request.user, cleared_at__isnull=True)


@api.patch("/label-batch/entries/{entry_id}", response=LabelBatchOut, tags=["label batch"])
def change_label_batch_entry(request, entry_id: int, data: BatchEntryPatch):
    """Print one entry with another template. If that makes it the same as another entry, the two become one."""
    with transaction.atomic():
        entry = _entry(request, entry_id)
        entry.template = get_object_or_404(LabelTemplate, slug=data.template)
        if _same_entry(entry).exists():
            entry.delete()
        else:
            entry.save(update_fields=["template"])
    return _batch_out(request.user)


@api.delete("/label-batch/entries/{entry_id}", response=LabelBatchOut, tags=["label batch"])
def remove_from_label_batch(request, entry_id: int):
    _entry(request, entry_id).delete()
    return _batch_out(request.user)


class BatchRemoveIn(Schema):
    ids: list[int] = Field(max_length=MAX_BATCH_ADD, description="Entry ids; any not in your batch are ignored")


@api.post("/label-batch/remove", response=LabelBatchOut, tags=["label batch"])
def remove_several_from_label_batch(request, data: BatchRemoveIn):
    """Take several entries out of your print batch at once."""
    LabelBatchEntry.objects.filter(owner=request.user, cleared_at__isnull=True, pk__in=data.ids).delete()
    return _batch_out(request.user)


@api.post("/label-batch/clear", response=LabelBatchOut, tags=["label batch"])
def clear_label_batch(request):
    """Empty your print batch. It is kept as the last cleared batch, which can be restored, until the next clear."""
    with transaction.atomic():
        current = LabelBatchEntry.objects.filter(owner=request.user, cleared_at__isnull=True)
        if current.exists():  # clearing an empty batch keeps the one cleared before
            LabelBatchEntry.objects.filter(owner=request.user, cleared_at__isnull=False).delete()
            current.update(cleared_at=timezone.now())
    return _batch_out(request.user)


@api.post("/label-batch/restore", response=LabelBatchOut, tags=["label batch"])
def restore_label_batch(request):
    """Put the last cleared batch back, added to whatever is in the batch now."""
    with transaction.atomic():
        for entry in LabelBatchEntry.objects.filter(owner=request.user, cleared_at__isnull=False):
            entry.cleared_at = None
            if _same_entry(entry).exists():
                entry.delete()
            else:
                entry.save(update_fields=["cleared_at"])
    return _batch_out(request.user)


@api.get("/label-batch.pdf", include_in_schema=False)
def label_batch_pdf(request, stock: str | None = None):
    """Your whole print batch as one PDF, or only the sheets of one stock size (e.g. stock=100x150).

    Each page is the size of its stock, sheets of the same stock one after another. Opening it
    counts as printing, as with labels.pdf: each label is recorded with its own template.
    The batch itself is left as it is.
    """
    labels, _ = _batch_labels(list(_batch(request.user).filter(cleared_at__isnull=True)))
    groups = [g for g in plan_sheets(labels) if stock is None or g.stock == stock]
    if not groups:
        raise HttpError(400, "Nothing to print: the print batch is empty")
    pdf, read = render_batch_pdf(groups)
    by_template: dict[int, tuple[LabelTemplate, list, list]] = {}
    for label, fields in read:
        _, things, used = by_template.setdefault(label.template.pk, (label.template, [], []))
        things.append(label.thing)
        used.append(fields)
    for template, things, used in by_template.values():
        record_prints(template, things, used, request.user)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="label-batch.pdf"'
    return response
