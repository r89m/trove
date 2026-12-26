"""Render labels for boxes and locations to a PDF sized exactly to the label stock."""
import base64
import io
import math
from dataclasses import asdict, dataclass, fields as dataclass_fields

from django.db import transaction
from django.template import Context, Template
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from . import qr
from .models import Box, LabelPrint, LabelTemplate, Location, things_behind

PAGE_CSS = """
@page {{ size: {pw}mm {ph}mm; margin: 0; }}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; padding: 0; font-family: "DejaVu Sans", Helvetica, Arial, sans-serif; }}
.page {{ width: {pw}mm; height: {ph}mm; overflow: hidden; break-after: page; }}
.page:last-child {{ break-after: auto; }}
.label {{ width: {lw}mm; height: {lh}mm; float: left; overflow: hidden; position: relative; }}
"""

# Cutting guides, on pages holding more than one label: drawn over the labels (never taking room from
# them), centred on the line between two neighbouring labels, and only where both cells hold one.
# Label stock goes through 203 dpi direct-thermal printers, which print in pure black or not at all:
# a grey line would be dithered away or come out solid. So the line is black, about one printer dot
# wide (0.125 mm; a little more so that some dot is always mostly covered, whatever the alignment),
# and faint because it is mostly gaps: short dashes far apart.
GUIDE_CSS = """
.page { position: relative; }
.page > img.cut { position: absolute; z-index: 2147483647; display: block; margin: 0; padding: 0; border: 0; max-width: none; }
"""
GUIDE_WIDTH_MM = 0.18
GUIDE_DASH_MM = 0.3
GUIDE_GAP_MM = 1.5


def _mm(value) -> str:
    """A length in mm as CSS/SVG wants it: no exponent, no needless trailing zeros."""
    return f"{float(value):.3f}".rstrip("0").rstrip(".") or "0"


def grid_of(template: LabelTemplate) -> tuple[int, int]:
    """(columns, rows) of labels on a page, as the floats lay them out (see LabelTemplate.per_page)."""
    return int(template.page_width_mm // template.label_width_mm), int(template.page_height_mm // template.label_height_mm)


def _guide(left, top, length, vertical: bool) -> str:
    """One run of dashes, `length` mm long, its middle line at (left, top) as an <img> of an SVG."""
    w, h = (GUIDE_WIDTH_MM, length) if vertical else (length, GUIDE_WIDTH_MM)
    half = GUIDE_WIDTH_MM / 2
    x1, y1, x2, y2 = (half, 0, half, length) if vertical else (0, half, length, half)
    # The pattern starts half a gap in, so no dash sits on a corner where two runs cross.
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_mm(w)}mm" height="{_mm(h)}mm" viewBox="0 0 {_mm(w)} {_mm(h)}">'
        f'<line x1="{_mm(x1)}" y1="{_mm(y1)}" x2="{_mm(x2)}" y2="{_mm(y2)}" stroke="#000" stroke-width="{_mm(GUIDE_WIDTH_MM)}" '
        f'stroke-dasharray="{_mm(GUIDE_DASH_MM)} {_mm(GUIDE_GAP_MM)}" stroke-dashoffset="{_mm(-GUIDE_GAP_MM / 2)}"/></svg>'
    )
    left, top = (float(left) - half, float(top)) if vertical else (float(left), float(top) - half)
    return format_html(
        '<img class="cut" alt="" src="data:image/svg+xml;base64,{}" style="left: {}mm; top: {}mm; width: {}mm; height: {}mm">',
        base64.b64encode(svg.encode()).decode("ascii"), _mm(left), _mm(top), _mm(w), _mm(h),
    )


def page_guides(template: LabelTemplate, count: int) -> str:
    """The cutting guides for a page holding its first `count` labels (filled row by row).

    A line between two cells is drawn only where both hold a label, never along the page's edge;
    a page of one label has none. Neighbouring stretches of one line are drawn as one run, so its
    dashes keep an even rhythm.
    """
    cols, rows = grid_of(template)
    lw, lh = float(template.label_width_mm), float(template.label_height_mm)
    filled = lambda r, c: r * cols + c < count
    guides = []
    for c in range(1, cols):  # vertical lines, left of column c
        r = 0
        while r < rows:
            if filled(r, c - 1) and filled(r, c):
                start = r
                while r < rows and filled(r, c - 1) and filled(r, c):
                    r += 1
                guides.append(_guide(c * lw, start * lh, (r - start) * lh, vertical=True))
            else:
                r += 1
    for r in range(1, rows):  # horizontal lines, above row r
        c = 0
        while c < cols:
            if filled(r - 1, c) and filled(r, c):
                start = c
                while c < cols and filled(r - 1, c) and filled(r, c):
                    c += 1
                guides.append(_guide(start * lw, r * lh, (c - start) * lw, vertical=False))
            else:
                c += 1
    return "".join(guides)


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
    # "box" or "location": which glyph the QR code gets when the template asks for one. Not a
    # field templates print (it is not in LABEL_FIELDS), since a thing never changes kind.
    kind: str = "box"
    # Just the name of the place it is in ("Front"), where `location` is the whole path to it. Last,
    # so that labels built by position keep meaning what they did.
    location_name: str = ""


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
        location_name=box.location.name if box.location else "",
        **_slot(box.position, box.location),
        kind="box",
    )


def location_label(location: Location) -> Label:
    parent = location.parent.path if location.parent else ""
    return Label(
        location.name, parent, location.code, location.url, parent,
        location_name=location.parent.name if location.parent else "",
        **_slot(location.position, location.parent),
        kind="location",
    )


def qr_data_uri(text: str, glyph: str | None = None) -> str:
    """The QR code for `text` as an SVG data: URI; `glyph` ("box" or "location") marks its middle (see inventory.qr)."""
    return qr.svg_data_uri(text, glyph)


# What each label field is called when saying what changed since a label was printed.
FIELD_NAMES = {
    "name": "Name",
    "description": "Description",
    "code": "Code",
    "url": "QR code link",
    "location": "Location",
    "location_name": "Location name",
    "position": "Position",
    "position_in": "Position in",
    "position_text": "Slot",
    "behind": "Behind",
}
LABEL_FIELDS = tuple(f.name for f in dataclass_fields(Label) if f.name != "kind")


class RecordingContext(Context):
    """A template context that notes which label fields the template reads.

    The context is flat, so every `{{ name }}`, `{% if position %}` or `{{ position|length }}`
    comes through here as a lookup of the top-level name. Only label fields are noted: Django's
    own names (True, forloop, block...) are not. Reading `qr` notes `url`, since the QR code
    encodes it (the image itself is not worth storing).
    With `glyph`, the QR code has the label's kind (a box or a map pin) in its middle.
    """

    def __init__(self, label: "Label", glyph: bool = False):
        values = {field: value for field, value in asdict(label).items() if field in LABEL_FIELDS}
        super().__init__({**values, "qr": qr_data_uri(label.url, label.kind if glyph else None)})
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


def render_one(body: Template, label: "Label", glyph: bool = False) -> tuple[str, dict]:
    """One label's HTML, and {field: value} for the fields its template actually read."""
    context = RecordingContext(label, glyph)
    html = body.render(context)
    values = asdict(label)
    return html, {field: values[field] for field in LABEL_FIELDS if field in context.used}


def render_label_html(template: LabelTemplate, labels: list[Label], used: list[dict] | None = None) -> str:
    """The labels as one HTML document; `used`, when given, gets each label's fields as read."""
    body = Template(template.html)
    rendered = []
    for label in labels:
        html, fields = render_one(body, label, template.qr_glyph)
        rendered.append(format_html('<div class="label">{}</div>', mark_safe(html)))
        if used is not None:
            used.append(fields)
    n = template.per_page
    pages = format_html_join(
        "",
        '<div class="page">{}{}</div>',
        (
            (mark_safe("".join(rendered[i : i + n])), mark_safe(page_guides(template, len(rendered[i : i + n]))))
            for i in range(0, len(rendered), n)
        ),
    )
    css = PAGE_CSS.format(
        pw=template.page_width_mm,
        ph=template.page_height_mm,
        lw=template.label_width_mm,
        lh=template.label_height_mm,
    )
    if n > 1:
        css += GUIDE_CSS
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

    return HTML(string=render_label_html(template, labels, used), url_fetcher=label_url_fetcher()).write_pdf()


def label_url_fetcher():
    """What WeasyPrint may load while rendering labels: data: URIs (the QR code) and nothing else.

    A template is HTML and CSS, so without this it could read files on the server (file:) or make
    it fetch addresses on the network (http:). A refused URL is skipped with a warning.
    """
    from weasyprint.urls import URLFetcher

    return URLFetcher(allowed_protocols={"data"}, allow_redirects=False)


# ---------------------------------------------------------------- preview

# The preview image's longest side, in pixels: twice what the app shows at most, so text stays sharp.
PREVIEW_MAX_PX = 1200


@dataclass
class LabelPreview:
    """The first page of what the PDF would be, as a PNG."""

    png: bytes
    width_px: int
    height_px: int
    pages: int  # how many pages the whole PDF would have
    labels: int  # how many labels the whole PDF would have

    @property
    def data_uri(self) -> str:
        return "data:image/png;base64," + base64.b64encode(self.png).decode("ascii")


def first_page_png(pdf: bytes, max_px: int = PREVIEW_MAX_PX) -> tuple[bytes, int, int]:
    """The PDF's first page rasterised (by PDFium) to a PNG whose longest side is `max_px`."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(pdf)
    try:
        page = doc[0]
        width_pt, height_pt = page.get_size()
        bitmap = page.render(scale=max_px / max(width_pt, height_pt), fill_color=(255, 255, 255, 255))
        image = bitmap.to_pil()
        page.close()
    finally:
        doc.close()
    out = io.BytesIO()
    image.convert("L" if _is_grey(image) else "RGB").save(out, "PNG", compress_level=6)
    return out.getvalue(), image.width, image.height


def _is_grey(image) -> bool:
    """Whether the picture has no colour in it, so it can be stored as greyscale (a third of the size)."""
    from PIL import ImageChops

    rgb = image.convert("RGB")
    r, g, b = rgb.split()
    return ImageChops.difference(r, g).getbbox() is None and ImageChops.difference(g, b).getbbox() is None


# A single label is shown larger (the label editor's canvas), so it gets more pixels.
SINGLE_PREVIEW_MAX_PX = 1600


def render_label_preview(template: LabelTemplate, labels: list[Label], single: bool = False) -> LabelPreview:
    """The first page of the label PDF, rendered exactly as the PDF is (same HTML, CSS and tiling).

    Only the labels on the first page are rendered: page one of the PDF of all of them is the same.
    Nothing is recorded as printed. `template` need not be saved, so an edited one can be previewed.
    With `single`, just the first label, on a page of its own exactly the label's size.
    """
    if not labels:
        raise ValueError("no labels to preview")
    if single:
        alone = LabelTemplate(
            name=template.name,
            page_width_mm=template.label_width_mm,
            page_height_mm=template.label_height_mm,
            label_width_mm=template.label_width_mm,
            label_height_mm=template.label_height_mm,
            html=template.html,
            css=template.css,
            qr_glyph=template.qr_glyph,
        )
        png, width, height = first_page_png(render_label_pdf(alone, labels[:1]), SINGLE_PREVIEW_MAX_PX)
        return LabelPreview(png, width, height, pages=1, labels=1)
    per_page = template.per_page
    pdf = render_label_pdf(template, labels[:per_page])
    png, width, height = first_page_png(pdf)
    return LabelPreview(png, width, height, pages=math.ceil(len(labels) / per_page), labels=len(labels))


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


# ---------------------------------------------------------------- print batches

# Labels of different templates share a sheet when the sheets are cut the same way: the same page
# size and the same label size, so the same grid of cells. Each label is still rendered by its own
# template alone (its own HTML and CSS, in a document of its own, on a page the size of one label)
# and the rendered label is then placed in its cell, so templates never see each other's CSS.

MM_TO_PT = 72 / 25.4


@dataclass
class BatchLabel:
    """One label to print in a batch: what it is for and the template it is printed with."""

    thing: "Thing"
    template: LabelTemplate
    key: object = None  # the caller's own reference, e.g. the batch entry


@dataclass
class SheetGroup:
    """Labels that are cut the same way, so they share sheets: same page size and same label size."""

    page_width_mm: float
    page_height_mm: float
    label_width_mm: float
    label_height_mm: float
    per_page: int
    labels: list[BatchLabel]

    @property
    def sheets(self) -> list[list[BatchLabel]]:
        n = self.per_page
        return [self.labels[i : i + n] for i in range(0, len(self.labels), n)]

    @property
    def sheet_count(self) -> int:
        return math.ceil(len(self.labels) / self.per_page)

    @property
    def empty_spaces(self) -> int:
        """Unused cells on the last sheet."""
        return self.sheet_count * self.per_page - len(self.labels)

    @property
    def stock(self) -> str:
        """The stock, whichever way round it goes through the printer: "100x150"."""
        return stock_name(self.page_width_mm, self.page_height_mm)


def _size(value) -> float:
    return float(round(float(value), 1))


def stock_name(width, height) -> str:
    small, large = sorted((_size(width), _size(height)))
    return f"{_mm(small)}x{_mm(large)}"


def geometry(template: LabelTemplate) -> tuple[float, float, float, float]:
    return (_size(template.page_width_mm), _size(template.page_height_mm),
            _size(template.label_width_mm), _size(template.label_height_mm))


def plan_sheets(labels: list[BatchLabel]) -> list[SheetGroup]:
    """The labels laid out on as few sheets as possible.

    Labels whose templates are cut the same way go on the same sheets, each template's labels
    together (in the order first added), so only a sheet where one template ends and the next
    begins holds more than one. Groups on the same stock come one after another, the stock in the
    order it first appears.
    """
    groups: dict[tuple, list[BatchLabel]] = {}
    for label in labels:
        groups.setdefault(geometry(label.template), []).append(label)
    first_stock: dict[str, int] = {}
    for i, key in enumerate(groups):
        first_stock.setdefault(stock_name(key[0], key[1]), i)
    planned = []
    for key, members in groups.items():
        order: dict[int, int] = {}
        for label in members:
            order.setdefault(label.template.pk, len(order))
        members = sorted(members, key=lambda label: order[label.template.pk])  # stable: keeps their own order
        pw, ph, lw, lh = key
        planned.append(SheetGroup(pw, ph, lw, lh, members[0].template.per_page, members))
    planned.sort(key=lambda g: first_stock[g.stock])  # stable: groups on one stock stay in order
    return planned


def _alone(template: LabelTemplate) -> LabelTemplate:
    """The template with a page exactly one label in size, so each label is a page of its own."""
    return LabelTemplate(
        pk=template.pk, slug=template.slug, name=template.name,
        page_width_mm=template.label_width_mm, page_height_mm=template.label_height_mm,
        label_width_mm=template.label_width_mm, label_height_mm=template.label_height_mm,
        html=template.html, css=template.css, qr_glyph=template.qr_glyph,
    )


def _shared_sheet(group: SheetGroup, sheet: list[BatchLabel], used: list[dict]) -> bytes:
    """One sheet holding labels of more than one template, as a one-page PDF; `used` gets each label's fields."""
    import pypdfium2 as pdfium
    from weasyprint import HTML

    template = sheet[0].template
    cols, _ = grid_of(template)
    page_w, page_h = group.page_width_mm * MM_TO_PT, group.page_height_mm * MM_TO_PT
    label_w, label_h = group.label_width_mm * MM_TO_PT, group.label_height_mm * MM_TO_PT

    # Each template's labels rendered by that template alone, one label per page, in sheet order.
    runs: list[tuple[LabelTemplate, list[BatchLabel]]] = []
    for label in sheet:
        if runs and runs[-1][0].pk == label.template.pk:
            runs[-1][1].append(label)
        else:
            runs.append((label.template, [label]))
    sources = []
    for run_template, run in runs:
        fields: list[dict] = []
        sources.append(pdfium.PdfDocument(render_label_pdf(_alone(run_template), [label_for(l.thing) for l in run], fields)))
        used.extend(fields)
    # The cutting guides for this many filled cells, drawn by the page as on any sheet.
    blank = LabelTemplate(
        page_width_mm=template.page_width_mm, page_height_mm=template.page_height_mm,
        label_width_mm=template.label_width_mm, label_height_mm=template.label_height_mm, html="",
    )
    empty = [Label("", "", "", "-", "")] * len(sheet)
    guides = pdfium.PdfDocument(HTML(string=render_label_html(blank, empty), url_fetcher=label_url_fetcher()).write_pdf())

    out = pdfium.PdfDocument.new()
    try:
        page = out.new_page(page_w, page_h)
        cell = 0
        for source in sources:
            for index in range(len(source)):
                row, col = divmod(cell, cols)
                placed = source.page_as_xobject(index, out).as_pageobject()
                placed.transform(pdfium.PdfMatrix().translate(col * label_w, page_h - (row + 1) * label_h))
                page.insert_obj(placed)
                cell += 1
        page.insert_obj(guides.page_as_xobject(0, out).as_pageobject())  # over the labels, as on any sheet
        page.gen_content()
        buffer = io.BytesIO()
        out.save(buffer)
        return buffer.getvalue()
    finally:
        out.close()
        guides.close()
        for source in sources:
            source.close()


def render_batch_pdf(groups: list[SheetGroup]) -> tuple[bytes, list[tuple[BatchLabel, dict]]]:
    """Every group's sheets in one PDF, each page the size of its stock, and each label's fields as read.

    Runs of sheets holding a single template are rendered as labels.pdf renders them (one document
    per run); a sheet shared by several templates is put together from each template's own labels.
    """
    import pypdfium2 as pdfium

    parts: list[bytes] = []
    read: list[tuple[BatchLabel, dict]] = []
    for group in groups:
        run: list[BatchLabel] = []

        def flush():
            if run:
                fields: list[dict] = []
                parts.append(render_label_pdf(run[0].template, [label_for(l.thing) for l in run], fields))
                read.extend(zip(run, fields))
                run.clear()

        for sheet in group.sheets:
            if len({label.template.pk for label in sheet}) == 1:
                if run and run[0].template.pk != sheet[0].template.pk:
                    flush()
                run.extend(sheet)
            else:
                flush()
                fields: list[dict] = []
                parts.append(_shared_sheet(group, sheet, fields))
                read.extend(zip(sheet, fields))
        flush()
    if len(parts) == 1:
        return parts[0], read
    out = pdfium.PdfDocument.new()
    try:
        for part in parts:
            source = pdfium.PdfDocument(part)
            out.import_pages(source)
            source.close()
        buffer = io.BytesIO()
        out.save(buffer)
        return buffer.getvalue(), read
    finally:
        out.close()
