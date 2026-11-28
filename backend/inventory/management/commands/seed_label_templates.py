from django.core.management.base import BaseCommand

from inventory.models import LabelTemplate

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
.full .name { font-size: 30pt; font-weight: bold; line-height: 1.1; }
.full .desc { font-size: 14pt; margin-top: 4mm; height: 42mm; overflow: hidden; }
.full.has-slot .top { max-height: 46.6mm; overflow: hidden; }
.full.has-slot .desc { height: 26mm; }
.full.has-behind .top { max-height: 35mm; }
.full.has-behind .desc { height: 12mm; }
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

STRIP_CSS = """.label { border-bottom: 0.2mm dashed #888; }
.strip { padding: 5mm; height: 100%; }
.strip .qr { width: 36mm; height: 36mm; position: absolute; left: 5mm; top: 5mm; }
.strip .text { margin-left: 41mm; height: 36mm; overflow: hidden; }
.strip .name { font-size: 17pt; font-weight: bold; line-height: 1.1; }
.strip .desc { font-size: 9.5pt; margin-top: 2mm; }
.strip.has-slot .text { height: 30mm; margin-right: 18mm; overflow-wrap: break-word; }
.strip.has-slot .name { max-height: 26.4mm; overflow: hidden; }
.strip .n { position: absolute; right: 5mm; top: 5mm; min-width: 13mm; height: 13mm; padding: 0 1mm; border: 0.6mm solid #000; border-radius: 2mm; text-align: center; font-size: 22pt; font-weight: bold; line-height: 11.8mm; }
.strip .n.long { font-size: 17pt; }
.strip.has-behind .text { height: 25mm; }
.strip.has-behind .name { max-height: 19.8mm; }
.strip .behind { position: absolute; left: 46mm; right: 5mm; bottom: 11.5mm; height: 5.5mm; padding-top: 0.8mm; border-top: 0.2mm solid #000; font-size: 9pt; line-height: 4.5mm; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.strip .behind .cap { font-size: 6.5pt; letter-spacing: 0.8pt; text-transform: uppercase; }
.strip .slot { position: absolute; left: 46mm; right: 5mm; bottom: 6mm; height: 5mm; font-size: 9.5pt; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.strip .code { position: absolute; left: 5mm; width: 36mm; bottom: 2.5mm; text-align: center; font-size: 10pt; letter-spacing: 1.5pt; font-family: "DejaVu Sans Mono", monospace; }"""

SQUARE_HTML = """<div class="sq{% if behind %} has-behind{% endif %}">
  {% if position %}<div class="n{% if position|length > 2 %} long{% endif %}">{{ position }}</div>{% endif %}
  <img class="qr" src="{{ qr }}">
  <div class="name">{{ name }}</div>
  {% if behind %}<div class="behind">Behind: {{ behind }}</div>{% endif %}
  {% if position %}<div class="place">{{ position_in }}</div>{% endif %}
  <div class="code">{{ code }}</div>
</div>"""

SQUARE_CSS = """.label { border-right: 0.2mm dashed #888; border-bottom: 0.2mm dashed #888; }
.sq { padding: 3mm; text-align: center; height: 100%; }
.sq .qr { width: 28mm; height: 28mm; }
.sq .name { font-size: 9pt; font-weight: bold; line-height: 1.1; max-height: 7mm; overflow: hidden; margin-top: 1mm; }
.sq .n { position: absolute; left: 1.5mm; top: 1.5mm; min-width: 8mm; height: 8mm; padding: 0 0.5mm; border: 0.4mm solid #000; border-radius: 1.2mm; font-size: 13pt; font-weight: bold; line-height: 7.2mm; text-align: center; }
.sq .n.long { font-size: 10pt; }
.sq.has-behind .name { max-height: 3.6mm; white-space: nowrap; text-overflow: ellipsis; }
.sq .behind { position: absolute; left: 2mm; right: 2mm; bottom: 8.8mm; height: 3mm; line-height: 3mm; font-size: 6pt; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sq .place { position: absolute; left: 2mm; right: 2mm; bottom: 5.6mm; height: 3mm; line-height: 3mm; font-size: 6.5pt; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sq .code { position: absolute; left: 0; right: 0; bottom: 2mm; font-size: 8pt; letter-spacing: 1pt; font-family: "DejaVu Sans Mono", monospace; }"""

TEMPLATES = [
    ("100x150-full", "100×150 mm – one large label", 100, 150, 100, 150, FULL_HTML, FULL_CSS),
    ("100x150-3up", "100×150 mm – three 100×50 strips", 100, 150, 100, 50, STRIP_HTML, STRIP_CSS),
    ("100x150-6up", "100×150 mm – six 50×50 squares", 100, 150, 50, 50, SQUARE_HTML, SQUARE_CSS),
]


class Command(BaseCommand):
    help = "Create the built-in label templates if they do not exist."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset", action="store_true", help="Overwrite the built-in templates, discarding edits to them."
        )

    def handle(self, *args, reset=False, **options):
        for slug, name, pw, ph, lw, lh, html, css in TEMPLATES:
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
