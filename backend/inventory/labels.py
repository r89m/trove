"""Render labels for boxes and locations to a PDF sized exactly to the label stock."""
from dataclasses import asdict, dataclass, fields as dataclass_fields

from django.db import transaction
from django.template import Context, Template
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

import segno

from .models import Box, LabelPrint, LabelTemplate, Location, things_behind

PAGE_CSS = """
@page {{ size: {pw}mm {ph}mm; margin: 0; }}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; padding: 0; font-family: "DejaVu Sans", Helvetica, Arial, sans-serif; }}
.page {{ width: {pw}mm; height: {ph}mm; overflow: hidden; break-after: page; }}
.page:last-child {{ break-after: auto; }}
.label {{ width: {lw}mm; height: {lh}mm; float: left; overflow: hidden; position: relative; }}
"""


@dataclass
class Label:
    """What a template can print. The same for a box and a location, so templates serve both."""

    name: str
    description: str
    code: str
    url: str
    location: str
    # Slot within the parent, so things taken out together can be put back in order:
    # its number, or its grid cell ("B3") when the parent has a grid.
    position: str | None = None
    position_in: str = ""
    position_text: str = ""
    # Names of what sits directly behind it (the back drawer behind a front one).
    behind: str = ""


def _slot_place(parent: Location) -> str:
    """Where the slot is, named so it still makes sense once the thing is out of its place.

    A room or unit names itself ("Tool unit"); a part of one, like a unit's back row, needs its
    parent too, since "Back 3" alone is ambiguous: "Tool unit › Back".
    """
    if parent.parent is None or parent.kind in (Location.Kind.ROOM, Location.Kind.UNIT):
        return parent.name
    return f"{parent.parent.name} › {parent.name}"


def _slot(position: int | None, parent: Location | None) -> dict:
    name = parent.slot_name(position) if parent is not None else None
    if name is None:
        return {}
    place = _slot_place(parent)
    return {
        "position": name,
        "position_in": place,
        "position_text": f"Slot {name} in {place}",
        "behind": ", ".join(thing.name for thing in things_behind(parent, position)),
    }


def box_label(box: Box) -> Label:
    return Label(
        box.name,
        box.description,
        box.code,
        box.url,
        box.location.path if box.location else "",
        **_slot(box.position, box.location),
    )


def location_label(location: Location) -> Label:
    parent = location.parent.path if location.parent else ""
    return Label(
        location.name, parent, location.code, location.url, parent, **_slot(location.position, location.parent)
    )


def qr_data_uri(text: str) -> str:
    return segno.make(text, error="m").svg_data_uri(border=0)


# What each label field is called when saying what changed since a label was printed.
FIELD_NAMES = {
    "name": "Name",
    "description": "Description",
    "code": "Code",
    "url": "QR code link",
    "location": "Location",
    "position": "Position",
    "position_in": "Position in",
    "position_text": "Slot",
    "behind": "Behind",
}
LABEL_FIELDS = tuple(f.name for f in dataclass_fields(Label))


class RecordingContext(Context):
    """A template context that notes which label fields the template reads.

    The context is flat, so every `{{ name }}`, `{% if position %}` or `{{ position|length }}`
    comes through here as a lookup of the top-level name. Only label fields are noted: Django's
    own names (True, forloop, block...) are not. Reading `qr` notes `url`, since the QR code
    encodes it (the image itself is not worth storing).
    """

    def __init__(self, label: "Label"):
        super().__init__({**asdict(label), "qr": qr_data_uri(label.url)})
        self.used: set[str] = set()

    def _note(self, key):
        if key == "qr":
            self.used.add("url")
        elif key in LABEL_FIELDS:
            self.used.add(key)

    def __getitem__(self, key):
        self._note(key)
        return super().__getitem__(key)

    def get(self, key, otherwise=None):
        self._note(key)
        return super().get(key, otherwise)


def render_one(body: Template, label: "Label") -> tuple[str, dict]:
    """One label's HTML, and {field: value} for the fields its template actually read."""
    context = RecordingContext(label)
    html = body.render(context)
    values = asdict(label)
    return html, {field: values[field] for field in LABEL_FIELDS if field in context.used}


def render_label_html(template: LabelTemplate, labels: list[Label], used: list[dict] | None = None) -> str:
    """The labels as one HTML document; `used`, when given, gets each label's fields as read."""
    body = Template(template.html)
    rendered = []
    for label in labels:
        html, fields = render_one(body, label)
        rendered.append(format_html('<div class="label">{}</div>', mark_safe(html)))
        if used is not None:
            used.append(fields)
    n = template.per_page
    pages = format_html_join(
        "",
        '<div class="page">{}</div>',
        ((mark_safe("".join(rendered[i : i + n])),) for i in range(0, len(rendered), n)),
    )
    css = PAGE_CSS.format(
        pw=template.page_width_mm,
        ph=template.page_height_mm,
        lw=template.label_width_mm,
        lh=template.label_height_mm,
    )
    return format_html(
        '<!doctype html><html><head><meta charset="utf-8"><style>{}{}</style></head><body>{}</body></html>',
        mark_safe(css),
        mark_safe(template.css),
        pages,
    )


def render_label_pdf(template: LabelTemplate, labels: list[Label], used: list[dict] | None = None) -> bytes:
    """The labels as a PDF; `used`, when given, gets each label's fields as read (see render_one)."""
    # Imported here because WeasyPrint needs system libraries (Pango) that only
    # have to exist where labels are actually rendered.
    from weasyprint import HTML

    return HTML(string=render_label_html(template, labels, used)).write_pdf()


# ---------------------------------------------------------------- printed labels going out of date

Thing = Box | Location


def label_for(thing: Thing) -> Label:
    return box_label(thing) if isinstance(thing, Box) else location_label(thing)


def record_prints(template: LabelTemplate, things: list[Thing], used: list[dict], user=None) -> None:
    """Note that each thing's label was just printed with `template`, reading `used` (one dict each)."""
    now = timezone.now()
    user = user if user is not None and user.is_authenticated else None
    with transaction.atomic():
        for thing, fields in zip(things, used, strict=True):
            owner = {"box": thing} if isinstance(thing, Box) else {"location": thing}
            LabelPrint.objects.update_or_create(
                **owner,
                defaults={
                    "template": template,
                    "template_slug": template.slug,
                    "template_name": template.name,
                    "fields": fields,
                    "printed_at": now,
                    "printed_by": user,
                },
            )


def _printed(thing: Thing) -> LabelPrint | None:
    try:
        return thing.label_print
    except LabelPrint.DoesNotExist:
        return None


def label_changes(printed: LabelPrint, label: Label, is_location: bool = False) -> list[dict]:
    """What the label would say differently now, in label field order.

    Only fields the template read when it was printed count. A field no longer on Label is
    ignored. "Slot" is left out when the position or its place already says what changed.
    """
    now = asdict(label)
    changes = []
    for field in LABEL_FIELDS:
        if field not in printed.fields or printed.fields[field] == now[field]:
            continue
        name = FIELD_NAMES.get(field, field)
        if is_location and field == "description":
            name = "Location"  # a location's label describes it by where it is
        change = {"field": field, "label": name, "was": printed.fields[field], "now": now[field]}
        if not any((c["label"], c["was"], c["now"]) == (name, change["was"], change["now"]) for c in changes):
            changes.append(change)
    if any(c["field"] in ("position", "position_in") for c in changes):
        changes = [c for c in changes if c["field"] != "position_text"]
    return changes


_LOOK_IT_UP = object()


def label_status(thing: Thing, printed=_LOOK_IT_UP, label: Label | None = None) -> dict:
    """Whether the printed label still says what it would say now.

    state is "never" (no print recorded), "current", or "outdated", with the changes and/or
    template_changed (edited after printing, or deleted since).
    `printed` and `label` can be passed in when already at hand (a whole list at once).
    """
    if printed is _LOOK_IT_UP:
        printed = _printed(thing)
    if printed is None:
        return {
            "state": "never", "printed_at": None, "template": None, "template_name": None,
            "template_exists": False, "changes": [], "template_changed": False,
        }
    template = printed.template
    template_changed = template is None or template.updated_at > printed.printed_at
    changes = label_changes(printed, label or label_for(thing), isinstance(thing, Location))
    return {
        "state": "outdated" if changes or template_changed else "current",
        "printed_at": printed.printed_at,
        "template": template.slug if template else printed.template_slug,
        "template_name": template.name if template else printed.template_name,
        "template_exists": template is not None,
        "changes": changes,
        "template_changed": template_changed,
    }
