"""Label templates designed in the app's editor: a list of positioned elements instead of HTML.

A layout is turned into the template's `html` and `css` (render_layout) whenever the template is
saved or previewed, so printing, previews and print tracking work on it exactly as on a
hand-written template. Everything is positioned absolutely in millimetres from the label's top-left.

Nothing the user types can reach the template language: fixed text is HTML-escaped and its braces
become character references, so it can never form `{{`, `{%` or `{#`; the only template tags
written are `{{ field }}` for a known label field, `{{ qr }}`, and `{% if field %}`.
"""
import html
import math
import re
from typing import Annotated, Literal

from pydantic import AfterValidator, ConfigDict, Field, model_validator
from ninja import Schema

from .labels import LABEL_FIELDS

# Label fields a layout can print or test: all but the URL, which only the QR code shows.
LAYOUT_FIELDS = tuple(f for f in LABEL_FIELDS if f != "url")
LayoutField = Literal[LAYOUT_FIELDS]  # type: ignore[valid-type]

MAX_MM = 1000  # as for a template's sizes
MAX_ELEMENTS = 100
MAX_TEXT = 500

PLACEHOLDER = re.compile(r"\{(" + "|".join(LAYOUT_FIELDS) + r")\}")


def _tenth(value: float) -> float:
    return round(value, 1)


# Positions and sizes in mm, to 0.1 mm.
Position = Annotated[float, Field(ge=0, le=MAX_MM, allow_inf_nan=False), AfterValidator(_tenth)]
Extent = Annotated[float, Field(ge=0.1, le=MAX_MM, allow_inf_nan=False), AfterValidator(_tenth)]


def _bounded(low: float, high: float, description: str):
    return Annotated[float, Field(ge=low, le=high, allow_inf_nan=False, description=description), AfterValidator(_tenth)]


class _Element(Schema):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$", description="Unique within the layout")
    x: Position = Field(description="Left edge, mm from the label's left")
    y: Position = Field(description="Top edge, mm from the label's top")
    w: Extent = Field(description="Width in mm")
    h: Extent = Field(description="Height in mm")
    hide_when_empty: LayoutField | None = Field(None, description="Left out when this label field is empty")


class QrElement(_Element):
    """The QR code, as large a square as fits, centred in the box."""

    type: Literal["qr"]


class TextElement(_Element):
    """Text, with {name}, {code}... replaced by the label's fields."""

    type: Literal["text"]
    text: str = Field("", max_length=MAX_TEXT)
    font_size: _bounded(2, 200, "pt") = 10
    line_height: _bounded(0.5, 4, "Times the font size") = 1.2
    letter_spacing: _bounded(0, 20, "pt") = 0
    bold: bool = False
    italic: bool = False
    uppercase: bool = False
    mono: bool = False
    align: Literal["left", "center", "right"] = "left"
    valign: Literal["top", "middle", "bottom"] = "top"
    wrap: bool = Field(True, description="Wrap onto more lines (cut off at the box); else one line ending in …")
    border: _bounded(0, 20, "mm; 0 for none") = 0
    radius: _bounded(0, 100, "Corner radius, mm") = 0
    padding: _bounded(0, 100, "mm") = 0
    invert: bool = Field(False, description="White on black")


class BoxElement(_Element):
    """A rectangle: an outline, or filled for a solid block or (made thin) a line."""

    type: Literal["box"]
    border: _bounded(0, 20, "mm; 0 for none") = 0.3
    radius: _bounded(0, 100, "Corner radius, mm") = 0
    fill: bool = False


Element = Annotated[QrElement | TextElement | BoxElement, Field(discriminator="type")]


class Layout(Schema):
    """A label design: elements in stacking order, the first at the back."""

    model_config = ConfigDict(extra="forbid")

    elements: list[Element] = Field(default_factory=list, max_length=MAX_ELEMENTS)

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [e.id for e in self.elements]
        if len(ids) != len(set(ids)):
            raise ValueError("Each element needs its own id")
        return self


# ---------------------------------------------------------------- generating the template


def _n(value: float, unit: str) -> str:
    if not math.isfinite(value):  # cannot happen after validation; never write it into CSS
        value = 0
    return f"{round(value, 2):g}{unit}"


def _literal(text: str) -> str:
    """Fixed text as HTML that the template language passes through untouched."""
    return html.escape(text.replace("\r", ""), quote=True).replace("{", "&#123;").replace("}", "&#125;")


def text_template(text: str) -> str:
    """Text with its {field} placeholders as `{{ field }}` (escaped when rendered) and the rest literal."""
    out, pos = [], 0
    for match in PLACEHOLDER.finditer(text):
        out.append(_literal(text[pos : match.start()]))
        out.append("{{ " + match[1] + " }}")
        pos = match.end()
    out.append(_literal(text[pos:]))
    return "".join(out)


# A text element's inner div is given its width: a flex item's text-overflow ellipsis needs one in WeasyPrint.
BASE_CSS = ".el { position: absolute; overflow: hidden; }\n.el > div { width: 100%; }"
VALIGN = {"top": "flex-start", "middle": "center", "bottom": "flex-end"}


def _frame(el) -> list[str]:
    return [f"left: {_n(el.x, 'mm')}", f"top: {_n(el.y, 'mm')}", f"width: {_n(el.w, 'mm')}", f"height: {_n(el.h, 'mm')}"]


def _element(index: int, el) -> tuple[str, str]:
    cls = f"el{index}"
    rules = _frame(el)
    inner_css = ""
    if el.type == "qr":
        side = min(el.w, el.h)
        body = '<img src="{{ qr }}" alt="">'
        inner_css = (
            f".{cls} img {{ position: absolute; display: block; left: {_n((el.w - side) / 2, 'mm')}; "
            f"top: {_n((el.h - side) / 2, 'mm')}; width: {_n(side, 'mm')}; height: {_n(side, 'mm')}; }}"
        )
    elif el.type == "text":
        rules += [
            "display: flex", "flex-direction: column", f"justify-content: {VALIGN[el.valign]}",
            f"font-size: {_n(el.font_size, 'pt')}", f"line-height: {_n(el.line_height, '')}",
            f"text-align: {el.align}", f"padding: {_n(el.padding, 'mm')}",
        ]
        if el.bold:
            rules.append("font-weight: bold")
        if el.italic:
            rules.append("font-style: italic")
        if el.uppercase:
            rules.append("text-transform: uppercase")
        if el.mono:
            rules.append('font-family: "DejaVu Sans Mono", monospace')
        if el.letter_spacing:
            rules.append(f"letter-spacing: {_n(el.letter_spacing, 'pt')}")
        if el.border:
            rules.append(f"border: {_n(el.border, 'mm')} solid #000")
        if el.radius:
            rules.append(f"border-radius: {_n(el.radius, 'mm')}")
        if el.invert:
            rules += ["background: #000", "color: #fff"]
        if el.wrap:
            inner_css = f".{cls} > div {{ white-space: pre-line; overflow-wrap: break-word; }}"
        else:
            inner_css = f".{cls} > div {{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}"
        body = f"<div>{text_template(el.text)}</div>"
    else:  # box
        if el.border:
            rules.append(f"border: {_n(el.border, 'mm')} solid #000")
        if el.radius:
            rules.append(f"border-radius: {_n(el.radius, 'mm')}")
        if el.fill:
            rules.append("background: #000")
        body = ""
    markup = f'<div class="el {cls}">{body}</div>'
    if el.hide_when_empty:
        markup = "{% if " + el.hide_when_empty + " %}" + markup + "{% endif %}"
    css = f".{cls} {{ {'; '.join(rules)}; }}"
    return markup, css + ("\n" + inner_css if inner_css else "")


def render_layout(layout: dict | Layout) -> tuple[dict, str, str]:
    """(the layout as stored, the template's html, its css). Raises pydantic.ValidationError if invalid."""
    parsed = layout if isinstance(layout, Layout) else Layout.model_validate(layout)
    parts = [_element(i, el) for i, el in enumerate(parsed.elements)]
    html_out = "\n".join(markup for markup, _ in parts)
    css_out = "\n".join([BASE_CSS, *(css for _, css in parts)])
    return parsed.model_dump(mode="json"), html_out, css_out
