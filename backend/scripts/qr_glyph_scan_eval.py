"""How much the QR glyph costs in scanning: built-in labels, printed and photographed (simulated).

For each built-in template, with and without the glyph, for a short and a long URL, this renders a
real label through the PDF path, rasterises it as a thermal printer would (203 and 300 dpi, 1-bit),
then makes simulated phone photos of the QR code at several apparent sizes (blur, noise, rotation,
perspective, low contrast, JPEG) and counts how many decode with ZXing-C++ (the engine behind the
app's scanner fallback, zxing-wasm) and OpenCV's ArUco-based QR detector as a second opinion. Every
condition uses the same random seeds with and without the glyph, so they are compared photo for photo.
Also tries the glyph at level H, which needs a denser code, to compare.

    cd backend
    DEBUG=1 uv run --with opencv-python-headless python scripts/qr_glyph_scan_eval.py [--trials 30] [--out results.md] [--images DIR]

Needs Pango for WeasyPrint (on macOS: DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib) and the dev
dependency zxing-cpp. Nothing touches the database.
"""
import argparse
import os
import sys
import zlib
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

import cv2  # noqa: E402
import pypdfium2 as pdfium  # noqa: E402
import zxingcpp  # noqa: E402
from PIL import Image  # noqa: E402

from inventory import qr  # noqa: E402
from inventory.labels import Label, render_label_pdf  # noqa: E402
from inventory.management.commands.seed_label_templates import TEMPLATES  # noqa: E402
from inventory.models import LabelTemplate  # noqa: E402

URLS = {
    "short": ("box", "https://storage.example.com/box/K7M2Q"),
    "long": ("location", "http://storage.home.arpa:8088/location/K7M2Q"),
}
SIZES_PX = (60, 80, 100, 130, 180, 260)  # how wide the QR code appears in the camera frame
DPIS = (203, 300)


def single(slug, name, _pw, _ph, lw, lh, html, css, glyph):
    return LabelTemplate(slug=slug, name=name, page_width_mm=lw, page_height_mm=lh, label_width_mm=lw,
                         label_height_mm=lh, html=html, css=css, qr_glyph=glyph)


def label(kind, url):
    return Label("Fuses and spare bulbs", "Glass, 5x20", "K7M2Q", url, "Garage › Tool unit",
                 "B2", "Tool unit", "Slot B2 in Tool unit", "", kind=kind)


def print_raster(pdf: bytes, dpi: int) -> np.ndarray:
    """The page as a thermal printer would put it down: one dot per pixel, black or white."""
    doc = pdfium.PdfDocument(pdf)
    page = doc[0]
    grey = page.render(scale=dpi / 72, fill_color=(255, 255, 255, 255), grayscale=True).to_numpy()
    page.close()
    doc.close()
    grey = grey[..., 0] if grey.ndim == 3 else grey
    return np.where(grey < 128, 0, 255).astype(np.uint8)


def locate(image: np.ndarray, url: str):
    found = [r for r in zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode) if r.text == url]
    if not found:
        return None
    p = found[0].position
    xs = [p.top_left.x, p.top_right.x, p.bottom_left.x, p.bottom_right.x]
    ys = [p.top_left.y, p.top_right.y, p.bottom_left.y, p.bottom_right.y]
    return min(xs), min(ys), max(xs), max(ys)


def photo(printed: np.ndarray, box, size_px: int, rng: np.random.Generator) -> np.ndarray:
    """A phone's view of the printed QR code, `size_px` wide, with the label around it."""
    x0, y0, x1, y1 = box
    side = max(x1 - x0, y1 - y0)
    pad = int(side * 0.35)  # some label around the code, as in a real frame
    padded = cv2.copyMakeBorder(printed, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=255)
    crop = padded[y0: y1 + 2 * pad, x0: x1 + 2 * pad].astype(np.float32)
    scale = size_px / side
    # Rotation, scale and a little perspective in one warp, sampled smoothly (optics are not nearest-neighbour).
    h, w = crop.shape
    out_w, out_h = int(w * scale), int(h * scale)
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    jitter = rng.uniform(-0.04, 0.04, (4, 2)) * [out_w, out_h]
    dst = (src * scale + jitter).astype(np.float32)
    centre = (out_w / 2, out_h / 2)
    rot = cv2.getRotationMatrix2D(centre, rng.uniform(-8, 8), 1.0)
    dst = np.hstack([dst, np.ones((4, 1), np.float32)]) @ rot.T
    m = cv2.getPerspectiveTransform(src, dst.astype(np.float32))
    # Supersample: warp at 4x then area-downscale, as a sensor integrates light over each pixel.
    up = 4
    m_up = np.diag([up, up, 1]).astype(np.float64) @ m
    big = cv2.warpPerspective(crop, m_up, (out_w * up, out_h * up), flags=cv2.INTER_LINEAR, borderValue=255)
    img = cv2.resize(big, (out_w, out_h), interpolation=cv2.INTER_AREA)
    img = cv2.GaussianBlur(img, (0, 0), rng.uniform(0.6, 1.3))  # focus and motion
    black, white = rng.uniform(50, 90), rng.uniform(160, 215)  # dull light, grey-ish paper
    img = black + img / 255 * (white - black)
    yy, xx = np.mgrid[0:out_h, 0:out_w]
    img = img * (1 + rng.uniform(-0.12, 0.12) * (xx / out_w - 0.5) + rng.uniform(-0.12, 0.12) * (yy / out_h - 0.5))
    img = img + rng.normal(0, rng.uniform(4, 10), img.shape)  # sensor noise
    img = np.clip(img, 0, 255).astype(np.uint8)
    ok, jpeg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(rng.uniform(55, 85))])
    return cv2.imdecode(jpeg, cv2.IMREAD_GRAYSCALE)


# OpenCV's classic QRCodeDetector cannot read some perfectly clean version 5 codes at all (with or
# without a glyph), so the ArUco-based one is the second opinion.
_cv = cv2.QRCodeDetectorAruco()


def decodes(img: np.ndarray, url: str) -> tuple[bool, bool]:
    zx = any(r.text == url for r in zxingcpp.read_barcodes(img, formats=zxingcpp.BarcodeFormat.QRCode))
    try:
        text = _cv.detectAndDecode(img)[0]
    except cv2.error:
        text = ""
    return zx, text == url


# "none": the code as printed without a glyph. "Q": the glyph as built (level Q, raised to H by segno
# when that fits in the same size). "H": the glyph at level H, as first planned (a denser code).
VARIANTS = ("none", "Q", "H")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=30)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--images", type=Path, help="save the 203 dpi print of each QR code here")
    args = parser.parse_args()

    lines = []
    say = lambda s="": (print(s), lines.append(s))
    say("# QR glyph scan evaluation")
    say()
    say(f"{args.trials} simulated photos per cell; each cell is `ZXing % / OpenCV-ArUco %` decoded correctly. "
        "Glyph: none (as today), Q (as built), H (level H, denser). The same photos (seeds) for every variant.")
    say()

    sizes_rows, results = [], []
    built = qr.GLYPH_ERROR
    for slug, name, pw, ph, lw, lh, html, css in TEMPLATES:
        for which, (kind, url) in URLS.items():
            for variant in VARIANTS:
                qr.GLYPH_ERROR = variant.lower() if variant != "none" else built
                glyph = variant != "none"
                template = single(slug, name, pw, ph, lw, lh, html, css, glyph)
                pdf = render_label_pdf(template, [label(kind, url)])
                code = qr.make(url, kind if glyph else None)
                modules = code.symbol_size(border=0)[0]
                patch = qr.patch_for(code) if glyph else None
                for dpi in DPIS:
                    printed = print_raster(pdf, dpi)
                    box = locate(printed, url)
                    if box is None:
                        results.append((slug, which, variant, dpi, None))
                        continue
                    qr_mm = (box[2] - box[0]) / dpi * 25.4
                    if dpi == 203:
                        module_mm = qr_mm / modules
                        sizes_rows.append((slug, which, variant, code.designator, modules, patch, qr_mm, module_mm,
                                           module_mm / 25.4 * 203, module_mm / 25.4 * 300))
                        if args.images is not None:
                            args.images.mkdir(parents=True, exist_ok=True)
                            crop = printed[max(0, box[1] - 30): box[3] + 30, max(0, box[0] - 30): box[2] + 30]
                            Image.fromarray(crop).save(args.images / f"{slug}-{which}-{variant}-203.png")
                    row = []
                    for size in SIZES_PX:
                        rng = np.random.default_rng(zlib.crc32(f"{slug} {which} {dpi} {size}".encode()))
                        zx = cv = 0
                        for _ in range(args.trials):
                            a, b = decodes(photo(printed, box, size, rng), url)
                            zx += a
                            cv += b
                        row.append((zx, cv))
                    results.append((slug, which, variant, dpi, row))
                    print(slug, which, variant, dpi, row, file=sys.stderr)
    qr.GLYPH_ERROR = built

    say("## Module sizes")
    say()
    say("| Template | URL | Glyph | Version | Modules | Patch | QR mm | Module mm | Dots @203 | Dots @300 |")
    say("|---|---|---|---|---|---|---|---|---|---|")
    for slug, which, variant, designator, modules, patch, qr_mm, module_mm, d203, d300 in sizes_rows:
        flag = " ⚠" if d203 < 3 else ""
        patch_text = f"{patch[1]}×{patch[1]} ({patch[1] / modules:.0%})" if patch else "–"
        say(f"| {slug} | {which} | {variant} | {designator} | {modules} | {patch_text} | {qr_mm:.1f} | "
            f"{module_mm:.2f} | {d203:.1f}{flag} | {d300:.1f} |")
    say()
    say("A module under 3 dots at 203 dpi would be flagged ⚠.")
    say()
    say("## Decode rates by apparent width of the QR code in the photo")
    say()
    say("| Template | URL | dpi | Glyph | " + " | ".join(f"{s} px" for s in SIZES_PX) + " |")
    say("|---|---|---|---|" + "---|" * len(SIZES_PX))
    pct = lambda n: f"{round(100 * n / args.trials)}"
    order = {v: i for i, v in enumerate(VARIANTS)}
    for slug, which, variant, dpi, row in sorted(results, key=lambda r: (r[0], r[1], r[3], order[r[2]])):
        if row is None:
            say(f"| {slug} | {which} | {dpi} | {variant} | " + " | ".join(["print did not decode"] * len(SIZES_PX)) + " |")
            continue
        say(f"| {slug} | {which} | {dpi} | {variant} | " + " | ".join(f"{pct(z)} / {pct(c)}" for z, c in row) + " |")
    say()
    say("## Totals (all four templates, both URLs, both dpi)")
    say()
    say("| Glyph | " + " | ".join(f"{s} px" for s in SIZES_PX) + " |")
    say("|---|" + "---|" * len(SIZES_PX))
    for variant in VARIANTS:
        rows = [r[4] for r in results if r[2] == variant and r[4] is not None]
        n = len(rows) * args.trials
        say(f"| {variant} | " + " | ".join(
            f"{round(100 * sum(r[i][0] for r in rows) / n)} / {round(100 * sum(r[i][1] for r in rows) / n)}"
            for i in range(len(SIZES_PX))) + " |")
    if args.out:
        args.out.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
