"""Render labels for boxes and locations to a PDF sized exactly to the label stock."""
from dataclasses import asdict, dataclass

from django.template import Context, Template
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

import segno

from .models import Box, LabelTemplate, Location, things_behind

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


def render_label_html(template: LabelTemplate, labels: list[Label]) -> str:
    body = Template(template.html)
    rendered = [
        format_html(
            '<div class="label">{}</div>',
            mark_safe(body.render(Context({**asdict(label), "qr": qr_data_uri(label.url)}))),
        )
        for label in labels
    ]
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


def render_label_pdf(template: LabelTemplate, labels: list[Label]) -> bytes:
    # Imported here because WeasyPrint needs system libraries (Pango) that only
    # have to exist where labels are actually rendered.
    from weasyprint import HTML

    return HTML(string=render_label_html(template, labels)).write_pdf()
