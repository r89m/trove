import hashlib
import hmac
import secrets

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

# Codes are printed on labels and sometimes typed by hand, so:
# - no vowels (or Y), which keeps random codes from spelling words, offensive ones included;
# - no 0, 1 or L, which are easily misread.
CODE_ALPHABET = "23456789BCDFGHJKMNPQRSTVWXZ"


def new_box_code() -> str:
    """A short permanent code, used for boxes and locations alike."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(5))


def new_share_token() -> str:
    return secrets.token_urlsafe(24)


# Siblings are listed in physical order: numbered slots first, the rest by name.
BY_POSITION = [models.F("position").asc(nulls_last=True), "name"]


# Columns are lettered on labels and in the app, so there are at most as many as letters.
MAX_GRID_COLUMNS = 26
MAX_GRID_ROWS = 50


def grid_cell(position: int | None, columns: int, rows: int) -> tuple[int, int] | None:
    """(row, column), counted from 0, of a slot position laid out row by row; None when not placed."""
    if position is None or not 1 <= position <= columns * rows:
        return None
    return divmod(position - 1, columns)


def grid_position(row: int, column: int, columns: int, rows: int) -> int | None:
    if not (0 <= row < rows and 0 <= column < columns):
        return None
    return row * columns + column + 1


def grid_ref(position: int | None, columns: int, rows: int) -> str | None:
    """"B2" for position 7 in a 5-wide grid: column letter from the left, row number from the top."""
    cell = grid_cell(position, columns, rows)
    if cell is None:
        return None
    row, column = cell
    return f"{chr(ord('A') + column)}{row + 1}"


class Location(models.Model):
    """A fixed place: room > unit > drawer or shelf > ... Boxes are what can be picked up and moved.

    A location can hold boxes, and can also hold items and photos directly (a fixed drawer).
    """

    class Kind(models.TextChoices):
        ROOM = "room", "Room"
        UNIT = "unit", "Unit"
        DRAWER = "drawer", "Drawer"
        SHELF = "shelf", "Shelf"
        OTHER = "other", "Other"

    # Like a box's code: permanent, so a link or label for this location never goes stale.
    code = models.CharField(max_length=8, unique=True, default=new_box_code, editable=False)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.ROOM)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="children"
    )
    # Physical order among its siblings (drawer 1, 2, 3 from the top), printed on its label.
    position = models.PositiveIntegerField(null=True, blank=True)
    # Optional layout of what is inside: slot positions run row by row across the grid.
    grid_columns = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(MAX_GRID_COLUMNS)]
    )
    grid_rows = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(MAX_GRID_ROWS)]
    )
    # The location directly behind this one in a unit with depth, e.g. Front.behind = Back, so a
    # front drawer's label can name the drawer behind it.
    behind = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="in_front"
    )
    # The label template for things inside: boxes here and further in, and child locations' own
    # labels, unless something nearer sets its own (see label_default). Not this location's label.
    default_label_template = models.ForeignKey(
        "LabelTemplate", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = BY_POSITION
        constraints = [
            models.CheckConstraint(
                condition=models.Q(grid_columns__isnull=True, grid_rows__isnull=True)
                | models.Q(
                    grid_columns__isnull=False,
                    grid_rows__isnull=False,
                    grid_columns__gte=1,
                    grid_columns__lte=MAX_GRID_COLUMNS,
                    grid_rows__gte=1,
                    grid_rows__lte=MAX_GRID_ROWS,
                ),
                name="location_grid_both_or_neither",
            )
        ]

    def __str__(self) -> str:
        return self.path

    def clean(self):
        if (self.grid_columns is None) != (self.grid_rows is None):
            raise ValidationError("Give a grid both columns and rows, or neither")
        if self.behind_id is not None:
            self.check_behind(self.behind)

    @property
    def has_grid(self) -> bool:
        return self.grid_columns is not None and self.grid_rows is not None

    @property
    def cell_count(self) -> int | None:
        return self.grid_columns * self.grid_rows if self.has_grid else None

    def grid_ref(self, position: int | None) -> str | None:
        """The cell a slot here is in ("B2"), or None without a grid or when it is not placed."""
        return grid_ref(position, self.grid_columns, self.grid_rows) if self.has_grid else None

    def slot_name(self, position: int | None) -> str | None:
        """How a slot here is shown and printed: its cell in a grid, otherwise its number."""
        if self.has_grid:
            return self.grid_ref(position)
        return None if position is None else str(position)

    def slots_at(self, position: int) -> list["Box | Location"]:
        """Everything directly inside here at one position, by name."""
        cached = getattr(self, "_slots_by_position", None)  # set when a whole list is worked out at once
        if cached is not None:
            return cached.get(position, [])
        found = list(self.children.filter(position=position)) + list(self.boxes.filter(position=position))
        return sorted(found, key=lambda o: o.name.lower())

    def check_behind(self, behind: "Location | None") -> None:
        if behind is None:
            return
        if self.pk is not None and behind.pk == self.pk:
            raise ValidationError("A location cannot be behind itself")
        if behind.parent_id != self.parent_id:
            raise ValidationError("The location behind must be in the same place as this one")
        node, seen = behind, set()
        while node is not None and node.pk not in seen:
            if self.pk is not None and node.pk == self.pk:
                raise ValidationError(f"{behind.name} is already in front of {self.name}")
            seen.add(node.pk)
            node = node.behind

    def grid_moves(self, columns: int | None, rows: int | None) -> list[tuple["Box | Location", int]]:
        """The slot positions that change when this grid becomes columns × rows.

        Placed slots keep their row and column. Raises ValidationError, changing nothing, if an
        occupied cell would fall outside the new grid. Without a new grid nothing moves.
        """
        if (columns is None) != (rows is None):
            raise ValidationError("Give a grid both columns and rows, or neither")
        if columns is None:
            return []
        slots = [s for s in [*self.children.all(), *self.boxes.all()] if s.position is not None]
        moves, outside = [], []
        for slot in slots:
            if self.has_grid:
                cell = grid_cell(slot.position, self.grid_columns, self.grid_rows)
                if cell is None:
                    continue  # already not placed; left as it is
                new = grid_position(*cell, columns, rows)
            else:
                # A plain numbered list is simply laid out row by row.
                new = slot.position if slot.position <= columns * rows else None
            if new is None:
                outside.append(f"{slot.name} ({self.slot_name(slot.position)})")
            elif new != slot.position:
                moves.append((slot, new))
        if outside:
            raise ValidationError(
                f"A {columns} × {rows} grid would leave {', '.join(sorted(outside))} outside it. "
                "Move or un-place them first."
            )
        return moves

    def set_grid(self, columns: int | None, rows: int | None) -> None:
        """Change the grid, moving slot positions so everything stays in its cell. Saves the slots, not this."""
        for slot, position in self.grid_moves(columns, rows):
            type(slot).objects.filter(pk=slot.pk).update(position=position)
        self.grid_columns, self.grid_rows = columns, rows

    @property
    def path(self) -> str:
        return " › ".join(node.name for node in reversed(self.ancestors()))

    @property
    def url(self) -> str:
        return f"{settings.PUBLIC_URL}/location/{self.code}"

    def ancestors(self) -> list["Location"]:
        """This location, then its parent, and so on up to the room."""
        found, node, seen = [], self, set()
        while node is not None and node.pk not in seen:
            seen.add(node.pk)
            found.append(node)
            node = node.parent
        return found

    def label_default(self) -> "tuple[LabelTemplate, Location] | None":
        """The template for labels of things inside here, and the location that sets it.

        This location's own default, else the nearest ancestor's, so setting it once on a unit
        covers its drawers too. None when nothing up the chain sets one.
        """
        for node in self.ancestors():
            if node.default_label_template_id is not None:
                return node.default_label_template, node
        return None

    def own_label_default(self) -> "tuple[LabelTemplate, Location] | None":
        """The template for this location's own label: its parent's, since a default is about what is inside."""
        return self.parent.label_default() if self.parent else None

    def descendant_ids(self) -> list[int]:
        ids, frontier = [self.pk], [self.pk]
        while frontier:
            frontier = list(
                Location.objects.filter(parent_id__in=frontier).values_list("pk", flat=True)
            )
            ids.extend(frontier)
        return ids


def same_cell(source: Location, target: Location, position: int | None) -> int | None:
    """The position in `target` that matches a slot position in `source`.

    With grids on both it is the same row and column; otherwise the same number. None when the
    slot is not placed or the cell does not exist in the target.
    """
    if position is None:
        return None
    if source.has_grid:
        cell = grid_cell(position, source.grid_columns, source.grid_rows)
        if cell is None:
            return None
        if target.has_grid:
            return grid_position(*cell, target.grid_columns, target.grid_rows)
    return position


def things_behind(location: Location | None, position: int | None) -> list["Box | Location"]:
    """What sits behind the slot at `position` in `location`, by name."""
    if location is None or location.behind is None:
        return []
    target = same_cell(location, location.behind, position)
    return [] if target is None else location.behind.slots_at(target)


def things_in_front(location: Location | None, position: int | None) -> list["Box | Location"]:
    """The reverse of things_behind: what sits in front of the slot at `position` in `location`."""
    if location is None:
        return []
    found = []
    for front in location.in_front.all():
        target = same_cell(location, front, position)
        if target is not None:
            found += front.slots_at(target)
    return found


class Box(models.Model):
    # The code is what the QR label encodes. It never changes, so labels never need reprinting.
    code = models.CharField(max_length=8, unique=True, default=new_box_code, editable=False)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="boxes"
    )
    # Its slot in that location, so a removable drawer taken out can be put back in the right place.
    # Only meaningful in its current location, so it is cleared when the box moves elsewhere.
    position = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "boxes"

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"

    @property
    def url(self) -> str:
        return f"{settings.PUBLIC_URL}/box/{self.code}"

    def label_default(self) -> "tuple[LabelTemplate, Location] | None":
        """The template its location (or the nearest location above) sets for its label."""
        return self.location.label_default() if self.location else None


# Exactly one of a box or a location: a fixed drawer or shelf has contents of its own.
def _in_box_or_location(name: str) -> models.CheckConstraint:
    return models.CheckConstraint(
        condition=models.Q(box__isnull=False, location__isnull=True)
        | models.Q(box__isnull=True, location__isnull=False),
        name=name,
    )


class Item(models.Model):
    box = models.ForeignKey(Box, null=True, blank=True, on_delete=models.CASCADE, related_name="items")
    location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.CASCADE, related_name="items"
    )
    name = models.CharField(max_length=200)
    quantity = models.PositiveIntegerField(default=1)
    notes = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [_in_box_or_location("item_in_box_or_location")]

    def __str__(self) -> str:
        return self.name


class Embedding(models.Model):
    """The search model's vector for one box, location or item's text (see inventory.search).

    SQL triggers delete it when that text changes or the thing is deleted; the next search or
    `manage.py rebuild_search_index` makes a new one.
    """

    kind = models.CharField(max_length=10)  # "box", "location" or "item"
    object_id = models.BigIntegerField()
    text = models.TextField()
    model = models.CharField(max_length=100)
    vector = models.BinaryField()  # float32, normalised

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "object_id"], name="embedding_one_per_object")]


class Photo(models.Model):
    box = models.ForeignKey(Box, null=True, blank=True, on_delete=models.CASCADE, related_name="photos")
    location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.CASCADE, related_name="photos"
    )
    image = models.ImageField(upload_to="photos/%Y/%m/")
    caption = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [_in_box_or_location("photo_in_box_or_location")]


class MoveEvent(models.Model):
    box = models.ForeignKey(Box, on_delete=models.CASCADE, related_name="moves")
    from_location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    to_location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Location names at the time, so history survives a location being renamed or deleted.
    from_path = models.CharField(max_length=500, blank=True)
    to_path = models.CharField(max_length=500, blank=True)
    moved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    moved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-moved_at"]


class ShareLink(models.Model):
    """A secret read-only link. With no box it covers the whole house."""

    token = models.CharField(max_length=64, unique=True, default=new_share_token, editable=False)
    box = models.ForeignKey(Box, null=True, blank=True, on_delete=models.CASCADE, related_name="shares")
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def url(self) -> str:
        return f"{settings.PUBLIC_URL}/s/{self.token}/"


class LabelTemplate(models.Model):
    """One label design for one stock size.

    `html` is a Django template rendered once per label with: name, description, code,
    location (where the thing is, as a path), location_name (that place's own name), url, qr (an image URL; with qr_glyph, the code has a box or a
    map pin in its middle), and the thing's slot in its parent:
    position (the slot as shown: a number, or the grid cell such as "B3" when the parent has a
    grid; None when it has no slot), position_in (where the slot is: the parent's name, plus the
    grandparent's when the parent is part of a unit or room, e.g. "Tool unit › Back") and
    position_text (e.g. "Slot 3 in Tool unit" or "Slot B3 in Tool unit", or "" when there is no
    slot), and behind (the names of what sits directly behind it, e.g. the back drawer behind a
    front one, joined with ", "; "" when nothing is). Boxes and locations both use it.
    A page holds as many labels as fit, so small labels tile onto a larger sheet for cutting, with a faint
    cutting guide between neighbours (drawn by the page, see inventory.labels.page_guides).
    """

    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=100)
    page_width_mm = models.DecimalField(max_digits=6, decimal_places=1)
    page_height_mm = models.DecimalField(max_digits=6, decimal_places=1)
    label_width_mm = models.DecimalField(max_digits=6, decimal_places=1)
    label_height_mm = models.DecimalField(max_digits=6, decimal_places=1)
    html = models.TextField()
    css = models.TextField(blank=True)
    # A design made in the app's label editor (see inventory.label_layout); html and css are then
    # generated from it on every save. None for a template written by hand (the built-ins, admin).
    layout = models.JSONField(null=True, blank=True)
    # When what it prints last changed (see PRINTED_FIELDS), so labels printed before can be
    # flagged. Set by save() only on a real change: saving it unchanged, renaming it, or seeding
    # the built-ins again on every start leaves it alone.
    updated_at = models.DateTimeField(default=timezone.now)
    # A box or a map pin in the middle of the QR code (see inventory.qr). It makes the code denser
    # (error correction H), so it is off unless chosen; the seed never changes it, not even --reset.
    qr_glyph = models.BooleanField(
        "Show a box or pin in the QR code",
        default=False,
        help_text="A box on box labels and a map pin on location labels, in the middle of the QR code. "
        "It makes the code denser, so test-scan the smallest labels before relying on it.",
    )

    PRINTED_FIELDS = (
        "page_width_mm", "page_height_mm", "label_width_mm", "label_height_mm", "html", "css", "qr_glyph",
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def has_layout(self) -> bool:
        return self.layout is not None

    def clean(self):
        if self.layout is not None:
            from pydantic import ValidationError as LayoutError

            from .label_layout import render_layout

            try:
                render_layout(self.layout)
            except LayoutError as e:
                raise ValidationError({"layout": f"Not a valid layout: {e}"})

    def save(self, *args, **kwargs):
        if self.layout is not None:
            from .label_layout import render_layout  # imports labels, which imports this module

            self.layout, self.html, self.css = render_layout(self.layout)
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = {*kwargs["update_fields"], "layout", "html", "css"}
        if self.pk is not None:
            old = LabelTemplate.objects.filter(pk=self.pk).values(*self.PRINTED_FIELDS).first()
            if old is not None and any(old[f] != getattr(self, f) for f in self.PRINTED_FIELDS):
                self.updated_at = timezone.now()
                if kwargs.get("update_fields") is not None:
                    kwargs["update_fields"] = {*kwargs["update_fields"], "updated_at"}
        super().save(*args, **kwargs)

    @property
    def per_page(self) -> int:
        cols = int(self.page_width_mm // self.label_width_mm)
        rows = int(self.page_height_mm // self.label_height_mm)
        return max(1, cols * rows)


class LabelPrint(models.Model):
    """The latest printing of one box's or location's label: what the template read, and its values.

    Comparing those with the label as it would print now says whether the printed one is out of
    date (see inventory.labels.label_status). Only the latest print is kept.
    """

    box = models.OneToOneField(Box, null=True, blank=True, on_delete=models.CASCADE, related_name="label_print")
    location = models.OneToOneField(
        Location, null=True, blank=True, on_delete=models.CASCADE, related_name="label_print"
    )
    template = models.ForeignKey(LabelTemplate, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    # As printed, so the record still reads sensibly once the template is deleted.
    template_slug = models.CharField(max_length=50)
    template_name = models.CharField(max_length=100)
    # {field: value} for the label fields the template read, e.g. {"name": "Fuses", "position": "B2"}.
    fields = models.JSONField(default=dict)
    printed_at = models.DateTimeField(default=timezone.now)
    printed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [_in_box_or_location("label_print_for_box_or_location")]


class LabelBatchEntry(models.Model):
    """One label in a user's print batch: a box or location, and the template to print it with.

    Each user has one batch (cleared_at is null) and, after "Clear", the last cleared batch
    (cleared_at set), kept so it can be restored. A deleted box or location takes its entries with
    it; a deleted template leaves template null, and the thing's default is used instead.
    """

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="label_batch")
    box = models.ForeignKey(Box, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    template = models.ForeignKey(LabelTemplate, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    added_at = models.DateTimeField(default=timezone.now)
    cleared_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        constraints = [_in_box_or_location("label_batch_entry_for_box_or_location")]

    @property
    def thing(self) -> "Box | Location":
        return self.box if self.box_id else self.location


# Personal access tokens look like "trove_<43 random characters>". Only a SHA-256 hash is stored:
# the token is long and random, so a slow password hash would add nothing.
ACCESS_TOKEN_PREFIX = "trove_"
# How much of a token is kept in the clear to tell tokens apart: "trove_" and 4 random characters.
ACCESS_TOKEN_SHOWN = len(ACCESS_TOKEN_PREFIX) + 4
# last_used_at is written at most this often, not on every request.
ACCESS_TOKEN_TOUCH_SECONDS = 5 * 60


def hash_access_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AccessTokenQuerySet(models.QuerySet):
    def usable(self):
        """Not revoked, and the owner's account is still active."""
        return self.filter(revoked_at__isnull=True, owner__is_active=True)


class AccessToken(models.Model):
    """A personal token for the MCP server, made and revoked by its owner in the app."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="access_tokens")
    name = models.CharField(max_length=100)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    prefix = models.CharField(max_length=20, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True, editable=False)
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects = AccessTokenQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.name} ({self.prefix}…)"

    @classmethod
    def issue(cls, owner, name: str) -> "tuple[AccessToken, str]":
        """A new token for owner; returns the record and the token, which is never stored or shown again."""
        token = ACCESS_TOKEN_PREFIX + secrets.token_urlsafe(32)
        record = cls.objects.create(
            owner=owner, name=name, token_hash=hash_access_token(token), prefix=token[:ACCESS_TOKEN_SHOWN]
        )
        return record, token

    @classmethod
    def authenticate(cls, token: str) -> "AccessToken | None":
        """The usable token record matching token, if any; notes when it was used."""
        if not token.startswith(ACCESS_TOKEN_PREFIX):
            return None
        digest = hash_access_token(token)
        record = cls.objects.usable().select_related("owner").filter(token_hash=digest).first()
        # The lookup is by an indexed hash; compare again in constant time for good measure.
        if record is None or not hmac.compare_digest(record.token_hash, digest):
            return None
        now = timezone.now()
        if record.last_used_at is None or (now - record.last_used_at).total_seconds() >= ACCESS_TOKEN_TOUCH_SECONDS:
            cls.objects.filter(pk=record.pk).update(last_used_at=now)
            record.last_used_at = now
        return record
