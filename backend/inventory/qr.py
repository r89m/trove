"""QR codes for labels, optionally with a glyph in the middle: a box, or a map pin for a location.

The glyph lets the two kinds of label be told apart at a glance. It sits on a blank square patch
in the middle of the code, which wipes out the data modules under it; the code survives because a
glyph code uses error correction level Q (about 25% of each block recoverable; segno raises it to
H when that fits in the same size) instead of the usual M, and the patch is kept small: at most a
fifth of the code's width (4% of its area), snapped to whole modules, never over a finder, timing,
alignment, format or version pattern, and shrunk until it costs no Reed-Solomon block more than
40% of what that block can correct, so a glyph code keeps about as much spare correction for
smudges and glare as a plain level-M code. When no such patch fits (version 7 and up have an
alignment pattern in the very middle), the plain code is used instead.

Q rather than H: H makes the URLs this app prints a version 5 code (37 modules) instead of 3 or 4,
and simulated phone photos of printed labels showed that density, not the patch, is what costs
scans; Q keeps them at version 4 and scanned almost exactly like today's codes
(see scripts/qr_glyph_scan_eval.py).

Without a glyph the code is exactly what it always was, byte for byte.
"""
from urllib.parse import quote

import segno
from segno import consts, writers

# Glyphs are drawn in a 24 × 24 square, solid black (even-odd fill, so a hole is a second
# outline). They are printed about 4 mm across on the smallest label, on 203 dpi thermal printers,
# so every part and every gap is at least ~2.5 units (≈ 2 printer dots there) wide.
GLYPHS = {
    # A box seen from above a corner: its three faces, split by white gaps 2.5 units wide.
    "box": (
        "M12 1.4L20.4 6L12 10.6L3.6 6Z"
        "M2.2 8.1L10.8 12.7L10.8 21.9L2.2 17.3Z"
        "M21.8 8.1L21.8 17.3L13.2 21.9L13.2 12.7Z"
    ),
    # A map pin with a round hole.
    "location": (
        "M12 1C6.8 1 3 4.9 3 9.8C3 15.6 12 23 12 23C12 23 21 15.6 21 9.8C21 4.9 17.2 1 12 1Z"
        "M8.4 9.6A3.6 3.6 0 1 0 15.6 9.6A3.6 3.6 0 1 0 8.4 9.6Z"
    ),
}

# The patch's side is the largest odd number of modules (odd, so it is centred on the middle
# module) at most this fraction of the code's side, and at least MIN_PATCH, or there is no glyph.
PATCH_FRACTION = 0.21
MIN_PATCH = 5
# The most of any block's correction capacity the patch may use up (counting every codeword it touches).
MAX_PATCH_COST = 0.4
# White space round the glyph inside the patch, in modules, so it does not touch the modules around.
GLYPH_MARGIN = 0.5

PLAIN_ERROR = "m"  # what labels have always used (segno may boost it when that costs nothing)
GLYPH_ERROR = "q"

_DATA = (consts.TYPE_DATA_DARK, consts.TYPE_DATA_LIGHT)


def make(text: str, glyph: str | None = None) -> segno.QRCode:
    if glyph is None:
        return segno.make(text, error=PLAIN_ERROR)
    return segno.make(text, error=GLYPH_ERROR, micro=False)


def module_types(qr: segno.QRCode) -> list[list[int]]:
    """Each module's role (segno's TYPE_* constants), without the quiet zone."""
    return [list(row) for row in qr.matrix_iter(border=0, verbose=True)]


def patch_for(qr: segno.QRCode) -> tuple[int, int] | None:
    """(first row/column, side) of the glyph's patch in modules, or None when no safe one fits.

    Safe means every module it covers is a data module (no function pattern is ever touched), and
    no Reed-Solomon block loses more than MAX_PATCH_COST of what it can correct.
    """
    size = qr.symbol_size(border=0)[0]
    side = int(size * PATCH_FRACTION)
    if side % 2 == 0:
        side -= 1
    types = module_types(qr)
    while side >= MIN_PATCH:
        start = (size - side) // 2
        covered = (types[r][c] for r in range(start, start + side) for c in range(start, start + side))
        if any(t not in _DATA for t in covered):
            return None  # a smaller patch is no further from the middle's pattern
        damage = patch_damage(qr, start, side)
        if all(t <= c * MAX_PATCH_COST for t, c in zip(damage["touched"], damage["correctable"], strict=True)):
            return start, side
        side -= 2
    return None


def glyph_svg(glyph: str, start: int, side: int) -> str:
    inner = side - 2 * GLYPH_MARGIN
    scale = inner / 24
    at = start + GLYPH_MARGIN
    return (
        f'<rect x="{start}" y="{start}" width="{side}" height="{side}" rx="1" fill="#fff"/>'
        f'<path fill="#000" fill-rule="evenodd" transform="translate({at:g} {at:g}) scale({scale:.6g})" '
        f'd="{GLYPHS[glyph]}"/>'
    )


def svg_data_uri(text: str, glyph: str | None = None) -> str:
    """The QR code for `text` as an SVG data: URI, one unit per module and no quiet zone.

    `glyph` ("box" or "location") puts that glyph in the middle, unless no safe patch fits.
    """
    if glyph is not None:
        if glyph not in GLYPHS:
            raise ValueError(f"unknown glyph {glyph!r}")
        qr = make(text, glyph)
        patch = patch_for(qr)
        if patch is not None:
            return _with_glyph(qr, glyph, *patch)
    return make(text).svg_data_uri(border=0)


def _with_glyph(qr: segno.QRCode, glyph: str, start: int, side: int) -> str:
    matrix = tuple(bytearray(row) for row in qr.matrix)
    for r in range(start, start + side):
        for c in range(start, start + side):
            matrix[r][c] = 0x0
    # segno writes the modules exactly as for a plain code; the patch and glyph go in before </svg>.
    uri = writers.as_svg_data_uri(matrix, qr.symbol_size(border=0), border=0)
    end = quote("</svg>", safe="")
    assert uri.endswith(end)
    return uri[: -len(end)] + quote(glyph_svg(glyph, start, side).replace('"', "'"), safe="") + end


# ---------------------------------------------------------------- how much the patch costs


def codeword_blocks(qr: segno.QRCode) -> tuple[list[tuple[int, int]], list[int]]:
    """For each data bit position in placement order, its (row, column); and each codeword's block.

    Follows ISO/IEC 18004 §7.7.3 (placement) and §7.6 (interleaving), so the patch's cost can be
    counted in codewords per Reed-Solomon block, which is what the decoder has to correct.
    """
    types = module_types(qr)
    size = len(types)
    order = []
    col, upward = size - 1, True
    while col > 0:
        if col == 6:  # the vertical timing pattern
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for c in (col, col - 1):
                if types[r][c] in _DATA:
                    order.append((r, c))
        upward = not upward
        col -= 2
    blocks = []  # (data codewords, ec codewords) for each block
    for ec in consts.ECC[qr.version][consts.ERROR_MAPPING[qr.error]]:
        blocks += [(ec.num_data, ec.num_total - ec.num_data)] * ec.num_blocks
    owner = []
    for i in range(max(d for d, _ in blocks)):
        owner += [b for b, (d, _) in enumerate(blocks) if i < d]
    for i in range(max(e for _, e in blocks)):
        owner += [b for b, (_, e) in enumerate(blocks) if i < e]
    return order, owner


def patch_damage(qr: segno.QRCode, start: int, side: int) -> dict:
    """How many codewords of each block the patch touches, against how many each block can correct."""
    order, owner = codeword_blocks(qr)
    touched: dict[int, set[int]] = {}
    for bit, (r, c) in enumerate(order):
        word = bit // 8
        if word < len(owner) and start <= r < start + side and start <= c < start + side:
            touched.setdefault(owner[word], set()).add(word)
    per_block = [len(touched.get(b, ())) for b in range(max(owner) + 1)]
    ecc = consts.ECC[qr.version][consts.ERROR_MAPPING[qr.error]]
    correctable = []
    for ec in ecc:
        correctable += [(ec.num_total - ec.num_data) // 2] * ec.num_blocks
    return {"touched": per_block, "correctable": correctable}
