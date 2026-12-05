from django.core.management.base import BaseCommand

from inventory.models import LabelTemplate

# Text that does not fit is cut off at the bottom of its box, so the boxes holding a name and a
# description (.top, .text) are sized to end on a whole line: their height is the description's
# margin plus a whole number of description lines, and a name line is exactly two description
# lines, so the description is never cut through the middle however many lines the name takes.
# line-clamp keeps a long name to as many lines as fit, ending it with "…".
FULL_HTML = """<div class="full{% if position %} has-slot{% endif %}{% if behind %} has-behind{% endif %}">
  <div class="top">
    <div class="name">{{ name }}</div>
    <div class="desc">{{ description }}</div>
  </div>
  {% if behind %}<div class="behind"><div class="cap">Behind</div><div class="bn">{{ behind }}</div></div>{% endif %}
  {% if position %}<div class="slot"><span class="n">{{ position }}</span>in {{ position_in }}</div>{% endif %}
  <img class="qr" src="{{ qr }}">
  <div class="code">{{ code }}</div>
</div>"""

FULL_CSS = """.full { padding: 8mm; height: 100%; text-align: center; }
.full .top { max-height: 62mm; overflow: hidden; }
.full .name { font-size: 30pt; font-weight: bold; line-height: 11.6mm; line-clamp: 5; }
.full .desc { font-size: 14pt; line-height: 5.8mm; margin-top: 4mm; }
.full.has-slot .top { max-height: 50.4mm; }
.full.has-slot .name { line-clamp: 4; }
.full.has-behind .top { max-height: 38.8mm; }
.full.has-behind .name { line-clamp: 3; }
.full .behind { position: absolute; left: 8mm; right: 8mm; bottom: 89mm; height: 12mm; padding-top: 1mm; border-top: 0.3mm solid #000; text-align: left; }
.full .behind .cap { font-size: 7pt; line-height: 3.5mm; letter-spacing: 1pt; text-transform: uppercase; }
.full .behind .bn { font-size: 13pt; line-height: 6mm; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.full .slot { position: absolute; left: 8mm; right: 8mm; bottom: 74mm; height: 13mm; line-height: 13mm; font-size: 14pt; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.full .slot .n { display: inline-block; vertical-align: top; min-width: 13mm; height: 13mm; padding: 0 1.5mm; margin-right: 3mm; border: 0.6mm solid #000; border-radius: 2mm; font-size: 26pt; font-weight: bold; line-height: 11.8mm; }
.full .qr { width: 52mm; height: 52mm; position: absolute; left: 24mm; bottom: 20mm; }
.full .code { position: absolute; left: 0; right: 0; bottom: 8mm; font-size: 18pt; letter-spacing: 2pt; font-family: "DejaVu Sans Mono", monospace; }"""

STRIP_HTML = """<div class="strip{% if position %} has-slot{% endif %}{% if behind %} has-behind{% endif %}">
  <img class="qr" src="{{ qr }}">
  <div class="text">
    <div class="name">{{ name }}</div>
    <div class="desc">{{ description }}</div>
  </div>
  {% if behind %}<div class="behind"><span class="cap">Behind</span> {{ behind }}</div>{% endif %}
  {% if position %}<div class="n{% if position|length > 2 %} long{% endif %}">{{ position }}</div><div class="slot">{{ position_text }}</div>{% endif %}
  <div class="code">{{ code }}</div>
</div>"""

STRIP_CSS = """.strip { padding: 5mm; height: 100%; }
.strip .qr { width: 36mm; height: 36mm; position: absolute; left: 5mm; top: 5mm; }
.strip .text { margin-left: 41mm; height: 35.3mm; overflow: hidden; }
.strip .name { font-size: 17pt; font-weight: bold; line-height: 7.4mm; line-clamp: 4; }
.strip .desc { font-size: 9.5pt; line-height: 3.7mm; margin-top: 2mm; }
.strip.has-slot .text { height: 27.9mm; margin-right: 18mm; overflow-wrap: break-word; }
.strip.has-slot .name { line-clamp: 3; }
.strip .n { position: absolute; right: 5mm; top: 5mm; min-width: 13mm; height: 13mm; padding: 0 1mm; border: 0.6mm solid #000; border-radius: 2mm; text-align: center; font-size: 22pt; font-weight: bold; line-height: 11.8mm; }
.strip .n.long { font-size: 17pt; }
.strip.has-behind .text { height: 24.2mm; }
.strip.has-behind .name { line-clamp: 3; }
.strip .behind { position: absolute; left: 46mm; right: 5mm; bottom: 11.5mm; height: 5.5mm; padding-top: 0.8mm; border-top: 0.2mm solid #000; font-size: 9pt; line-height: 4.5mm; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.strip .behind .cap { font-size: 6.5pt; letter-spacing: 0.8pt; text-transform: uppercase; }
.strip .slot { position: absolute; left: 46mm; right: 5mm; bottom: 6mm; height: 5mm; font-size: 9.5pt; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.strip .code { position: absolute; left: 5mm; width: 36mm; bottom: 2.5mm; text-align: center; font-size: 10pt; letter-spacing: 1.5pt; font-family: "DejaVu Sans Mono", monospace; }"""

# A 29-module QR (every URL this app prints) at 28 mm has 0.97 mm modules, so the four-module
# quiet zone it needs is 3.9 mm. The QR keeps that clear of the badge, the text and the cut lines
# on every side (the page draws them between labels; see inventory.labels); the badge sits in the
# column beside it, and the QR is centred when there is no badge. The text is centred in the space under
# the QR's quiet zone as a table cell, not by a transform, which would move it only after layout: lines laid out
# past the bottom of the page were dropped before the transform could lift them back into view.
SQUARE_HTML = """<div class="sq{% if position %} has-slot{% endif %}{% if behind %} has-behind{% endif %}">
  {% if position %}<div class="n{% if position|length > 2 %} long{% endif %}">{{ position }}</div>{% endif %}
  <img class="qr" src="{{ qr }}">
  <div class="info"><div class="mid">
    <div class="name">{{ name }}</div>
    {% if behind %}<div class="behind">Behind: {{ behind }}</div>{% endif %}
    {% if position %}<div class="place">{{ position_in }}</div>{% endif %}
    <div class="code">{{ code }}</div>
  </div></div>
</div>"""

SQUARE_CSS = """.sq { height: 100%; text-align: center; }
.sq .qr { position: absolute; top: 3.9mm; left: 11mm; width: 28mm; height: 28mm; }
.sq.has-slot .qr { left: 17.9mm; }
.sq .n { position: absolute; left: 2.5mm; top: 3.9mm; width: 11mm; height: 11mm; border: 0.5mm solid #000; border-radius: 1.6mm; font-size: 17pt; font-weight: bold; line-height: 10mm; white-space: nowrap; overflow: hidden; }
.sq .n.long { font-size: 12pt; }
.sq .info { position: absolute; left: 2.5mm; top: 35.8mm; width: 45mm; height: 13.6mm; display: table; table-layout: fixed; }
.sq .mid { display: table-cell; vertical-align: middle; }
.sq .name { font-size: 9pt; font-weight: bold; line-height: 3.4mm; max-height: 6.8mm; overflow: hidden; line-clamp: 2; }
.sq.has-behind .name { max-height: 3.4mm; white-space: nowrap; text-overflow: ellipsis; }
.sq .behind, .sq .place { height: 3mm; line-height: 3mm; font-size: 6.5pt; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sq .code { height: 3.3mm; line-height: 3.3mm; font-size: 8pt; letter-spacing: 1pt; font-family: "DejaVu Sans Mono", monospace; }"""

# Landscape 100×150 stock cut into two 150×50 strips. The QR follows the square template's rule:
# at 32 mm a 29-module QR has 1.1 mm modules, so its four-module quiet zone is 4.4 mm, and it keeps
# at least 5 mm clear of the cut lines above and below it, the code under it and the
# text beside it. The badge sits at the far end of the strip, nowhere near the QR.
WIDE_HTML = """<div class="wide{% if position %} has-slot{% endif %}{% if behind %} has-behind{% endif %}">
  <img class="qr" src="{{ qr }}">
  <div class="code">{{ code }}</div>
  <div class="text">
    <div class="name">{{ name }}</div>
    <div class="desc">{{ description }}</div>
  </div>
  {% if position %}<div class="n{% if position|length > 2 %} long{% endif %}">{{ position }}</div>{% endif %}
  <div class="foot">
    {% if behind %}<div class="behind"><span class="cap">Behind</span> {{ behind }}</div>{% endif %}
    {% if position %}<div class="slot">{{ position_text }}</div>{% endif %}
  </div>
</div>"""

WIDE_CSS = """.wide { height: 100%; }
.wide .qr { position: absolute; left: 5.5mm; top: 5.5mm; width: 32mm; height: 32mm; }
.wide .code { position: absolute; left: 3mm; width: 37mm; top: 42.5mm; height: 4mm; line-height: 4mm; text-align: center; font-size: 10pt; letter-spacing: 1.5pt; font-family: "DejaVu Sans Mono", monospace; }
.wide .text { position: absolute; left: 43mm; right: 5mm; top: 5mm; height: 40mm; overflow: hidden; overflow-wrap: break-word; }
.wide .name { font-size: 20pt; font-weight: bold; line-height: 8.8mm; max-height: 17.6mm; overflow: hidden; line-clamp: 2; }
.wide .desc { font-size: 10pt; line-height: 4.4mm; margin-top: 0.4mm; }
.wide.has-slot .text { right: 27mm; height: 31.2mm; }
.wide.has-behind .text { height: 31.2mm; }
.wide.has-slot.has-behind .text { height: 26.8mm; }
.wide .n { position: absolute; right: 5mm; top: 5mm; min-width: 16mm; height: 16mm; padding: 0 1mm; border: 0.6mm solid #000; border-radius: 2mm; text-align: center; font-size: 26pt; font-weight: bold; line-height: 14.8mm; white-space: nowrap; }
.wide .n.long { font-size: 19pt; }
.wide .foot { position: absolute; left: 43mm; right: 5mm; bottom: 5mm; }
.wide .behind { height: 6mm; padding-top: 0.8mm; border-top: 0.2mm solid #000; font-size: 10pt; line-height: 5mm; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.wide .behind .cap { font-size: 7pt; letter-spacing: 0.8pt; text-transform: uppercase; }
.wide .slot { height: 5mm; line-height: 5mm; font-size: 10.5pt; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }"""

# The cutting guides between labels on one page are drawn by the page (inventory.labels.page_guides),
# not here: these templates used to give .label a dashed grey border of their own. Installs seeded
# before then keep it until `seed_label_templates --reset`, and show both lines until then.
TEMPLATES = [
    ("100x150-full", "100×150 mm – one large label", 100, 150, 100, 150, FULL_HTML, FULL_CSS),
    ("100x150-3up", "100×150 mm – three 100×50 strips", 100, 150, 100, 50, STRIP_HTML, STRIP_CSS),
    ("100x150-6up", "100×150 mm – six 50×50 squares", 100, 150, 50, 50, SQUARE_HTML, SQUARE_CSS),
    ("150x100-2up", "150×100 mm – two 150×50 strips", 150, 100, 150, 50, WIDE_HTML, WIDE_CSS),
]


class Command(BaseCommand):
    help = "Create the built-in label templates if they do not exist."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset", action="store_true", help="Overwrite the built-in templates, discarding edits to them."
        )

    def handle(self, *args, reset=False, **options):
        for slug, name, pw, ph, lw, lh, html, css in TEMPLATES:
            existing = LabelTemplate.objects.filter(slug=slug).first()
            if existing is not None and existing.layout is not None:
                # A design from the label editor that happens to have this slug: never the seed's to change.
                self.stdout.write(f"skipped {slug} (a design from the label editor)")
                continue
            # qr_glyph is left out on purpose: whether the QR code shows a glyph is the household's
            # choice (made in admin for these), so not even --reset changes it.
            defaults = dict(
                name=name,
                page_width_mm=pw,
                page_height_mm=ph,
                label_width_mm=lw,
                label_height_mm=lh,
                html=html,
                css=css,
            )
            if reset:
                _, created = LabelTemplate.objects.update_or_create(slug=slug, defaults=defaults)
                self.stdout.write(f"{'created' if created else 'reset  '} {slug}")
            else:
                _, created = LabelTemplate.objects.get_or_create(slug=slug, defaults=defaults)
                self.stdout.write(f"{'created' if created else 'kept   '} {slug}")
