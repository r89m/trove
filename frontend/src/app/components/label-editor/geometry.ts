/**
 * Plain helpers for the label editor: element types, millimetre maths (snapping, clamping, resizing),
 * stock presets and the starter design. No Angular in here.
 */
import { BoxElement, LabelDesignIn, LabelTemplateDetail, QrElement, TextElement } from '../../api/models';

export type FieldName = NonNullable<TextElement['hide_when_empty']>;
export type QrEl = Required<QrElement>;
export type TextEl = Required<TextElement>;
export type BoxEl = Required<BoxElement>;
/** An element with every property present, as the server stores it. */
export type El = QrEl | TextEl | BoxEl;

/** The label fields a design can print, in the order of the Label dataclass (the URL only via the QR). */
export const FIELDS: readonly { name: FieldName; label: string }[] = [
  { name: 'name', label: 'Name' },
  { name: 'description', label: 'Description' },
  { name: 'code', label: 'Code' },
  { name: 'location', label: 'Location' },
  { name: 'location_name', label: 'Location name' },
  { name: 'position', label: 'Position' },
  { name: 'position_in', label: 'Position in' },
  { name: 'position_text', label: 'Position text' },
  { name: 'behind', label: 'Behind' },
];

export interface Sizes {
  page_width_mm: number;
  page_height_mm: number;
  label_width_mm: number;
  label_height_mm: number;
}

export interface Settings extends Sizes {
  name: string;
  /** A box or a map pin in the middle of the QR code (denser code: error correction H). */
  qr_glyph: boolean;
}

/** The common stocks: the built-in templates' sizes. */
export const PRESETS: readonly ({ id: string; name: string } & Sizes)[] = [
  { id: '100x150-full', name: '100×150 mm – one label', page_width_mm: 100, page_height_mm: 150, label_width_mm: 100, label_height_mm: 150 },
  { id: '100x150-3up', name: '100×150 mm – three 100×50 strips', page_width_mm: 100, page_height_mm: 150, label_width_mm: 100, label_height_mm: 50 },
  { id: '100x150-6up', name: '100×150 mm – six 50×50 squares', page_width_mm: 100, page_height_mm: 150, label_width_mm: 50, label_height_mm: 50 },
  { id: '150x100-2up', name: '150×100 mm – two 150×50 strips', page_width_mm: 150, page_height_mm: 100, label_width_mm: 150, label_height_mm: 50 },
];

export const MAX_MM = 1000;
export const MIN_SIZE = 0.1;
export const MAX_ELEMENTS = 100;
export const MAX_TEXT = 500;
/** CSS pixels per millimetre at 100% (96 dpi). */
export const PX_PER_MM = 96 / 25.4;

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** To 0.1 mm, the precision positions are stored at. */
export function round1(v: number): number {
  return Math.round(v * 10) / 10;
}

export function clamp(v: number, low: number, high: number): number {
  return Math.min(Math.max(v, low), high);
}

/** The nearest multiple of `step` (mm), to 0.1 mm. */
export function snap(v: number, step: number): number {
  return round1(Math.round(v / step) * step);
}

/** How many labels fit on a page, as columns × rows (at least one, as the server counts). */
export function fit(s: Sizes): { cols: number; rows: number; perPage: number } {
  const cols = Math.floor(s.page_width_mm / s.label_width_mm + 1e-9);
  const rows = Math.floor(s.page_height_mm / s.label_height_mm + 1e-9);
  return { cols, rows, perPage: Math.max(1, cols * rows) };
}

/** A rectangle kept inside the label: no smaller than MIN_SIZE, no larger than the label. */
export function clampRect(r: Rect, lw: number, lh: number): Rect {
  const w = round1(clamp(r.w, MIN_SIZE, lw));
  const h = round1(clamp(r.h, MIN_SIZE, lh));
  return { x: round1(clamp(r.x, 0, lw - w)), y: round1(clamp(r.y, 0, lh - h)), w, h };
}

/** Where a rectangle dragged by (dx, dy) mm from `start` lands: its corner snapped to `step`, inside the label. */
export function moveRect(start: Rect, dx: number, dy: number, step: number, lw: number, lh: number): Rect {
  return clampRect({ ...start, x: snap(start.x + dx, step), y: snap(start.y + dy, step) }, lw, lh);
}

export type Handle = 'n' | 's' | 'e' | 'w' | 'ne' | 'nw' | 'se' | 'sw';
export const HANDLES: readonly Handle[] = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];

/**
 * A rectangle resized by dragging one handle by (dx, dy) mm: the edges that handle moves follow the
 * pointer, snapped to `step`, and stop at the label's edges and at `step` (or 0.1 mm) from the opposite edge.
 */
export function resizeRect(start: Rect, handle: Handle, dx: number, dy: number, step: number, lw: number, lh: number): Rect {
  const min = Math.max(MIN_SIZE, Math.min(step, 1));
  let left = start.x;
  let top = start.y;
  let right = start.x + start.w;
  let bottom = start.y + start.h;
  if (handle.includes('w')) left = clamp(snap(left + dx, step), 0, right - min);
  if (handle.includes('e')) right = clamp(snap(right + dx, step), left + min, lw);
  if (handle.includes('n')) top = clamp(snap(top + dy, step), 0, bottom - min);
  if (handle.includes('s')) bottom = clamp(snap(bottom + dy, step), top + min, lh);
  return { x: round1(left), y: round1(top), w: round1(right - left), h: round1(bottom - top) };
}

// ---------------------------------------------------------------- elements

let counter = 0;
/** A new element id, unique enough within one design. */
export function newId(): string {
  counter = (counter + 1) % 1296;
  return Date.now().toString(36).slice(-5) + counter.toString(36).padStart(2, '0');
}

export function textEl(rect: Rect, text: string, style: Partial<TextEl> = {}): TextEl {
  return {
    id: newId(), type: 'text', ...rect, hide_when_empty: null, text,
    font_size: 10, line_height: 1.2, letter_spacing: 0, bold: false, italic: false, uppercase: false, mono: false,
    align: 'left', valign: 'top', wrap: true, border: 0, radius: 0, padding: 0, invert: false,
    ...style,
  };
}

export function qrEl(rect: Rect): QrEl {
  return { id: newId(), type: 'qr', ...rect, hide_when_empty: null };
}

export function boxEl(rect: Rect, style: Partial<BoxEl> = {}): BoxEl {
  return { id: newId(), type: 'box', ...rect, hide_when_empty: null, border: 0.3, radius: 0, fill: false, ...style };
}

/** The server's limits for each numeric style property (see backend/inventory/label_layout.py). */
export const BOUNDS: Readonly<Record<string, readonly [number, number]>> = {
  font_size: [2, 200],
  line_height: [0.5, 4],
  letter_spacing: [0, 20],
  border: [0, 20],
  radius: [0, 100],
  padding: [0, 100],
};

/** The element with every number within the server's limits and to 0.1. */
export function sanitize<T extends El>(e: T): T {
  const out: Record<string, unknown> = { ...e };
  for (const [key, [low, high]] of Object.entries(BOUNDS)) {
    if (typeof out[key] === 'number') out[key] = round1(clamp(Number.isFinite(out[key] as number) ? (out[key] as number) : low, low, high));
  }
  if (e.type === 'text') out['text'] = e.text.slice(0, MAX_TEXT);
  return out as T;
}

/** Fills in anything missing (an element from the server always has everything). */
export function complete(e: QrElement | TextElement | BoxElement): El {
  const rect = { x: e.x, y: e.y, w: e.w, h: e.h };
  if (e.type === 'qr') return { ...qrEl(rect), ...e } as QrEl;
  if (e.type === 'text') return { ...textEl(rect, ''), ...e } as TextEl;
  return { ...boxEl(rect), ...e } as BoxEl;
}

export function isLine(e: El): boolean {
  return e.type === 'box' && e.fill && (e.h <= 1 || e.w <= 1);
}

/** What to call an element in the list and on the canvas. */
export function describe(e: El): string {
  if (e.type === 'qr') return 'QR code';
  if (e.type === 'box') return isLine(e) ? 'Line' : 'Box';
  const field = FIELDS.find((f) => e.text === `{${f.name}}`);
  if (field) return field.label;
  const text = e.text.trim().replace(/\s+/g, ' ');
  return text ? `“${text.length > 24 ? text.slice(0, 23) + '…' : text}”` : 'Text (empty)';
}

/** A short tag for the canvas outline. */
export function tag(e: El): string {
  if (e.type !== 'text') return describe(e);
  const field = FIELDS.find((f) => e.text === `{${f.name}}`);
  return field ? field.label : 'Text';
}

/** Elements of a design, ready to add: sized for the label, placed in its middle. */
export function newElement(kind: 'qr' | 'text' | 'line' | 'box' | FieldName, lw: number, lh: number): El {
  const s = Math.min(lw, lh);
  const centred = (w: number, h: number): Rect => clampRect({ x: (lw - w) / 2, y: (lh - h) / 2, w, h }, lw, lh);
  const wide = Math.min(lw - 4, Math.max(30, lw * 0.6));
  switch (kind) {
    case 'qr': {
      const side = round1(Math.min(30, s * 0.5));
      return qrEl(centred(side, side));
    }
    case 'text':
      return textEl(centred(wide, 8), 'Text');
    case 'line':
      return boxEl(centred(lw - 8, 0.3), { border: 0, fill: true });
    case 'box':
      return boxEl(centred(20, 12));
    case 'name':
      return textEl(centred(wide, 10), '{name}', { font_size: 16, bold: true, line_height: 1.1 });
    case 'description':
      return textEl(centred(wide, 14), '{description}', { font_size: 10 });
    case 'code':
      return textEl(centred(30, 7), '{code}', { font_size: 12, mono: true, letter_spacing: 1.5, align: 'center', wrap: false });
    case 'position':
      return textEl(centred(14, 12), '{position}', {
        font_size: 20, bold: true, align: 'center', valign: 'middle', wrap: false, border: 0.6, radius: 2,
        hide_when_empty: 'position',
      });
    default:
      return textEl(centred(wide, 6), `{${kind}}`, { font_size: 9, wrap: false, valign: 'middle', hide_when_empty: kind });
  }
}

/** The design a new template starts from: QR code, name, description, slot badge, location and code. */
export function starterLayout(lw: number, lh: number): El[] {
  if (lh >= lw * 0.9) {
    // Portrait or square: stacked, the QR code at the bottom.
    const k = Math.min(lw / 100, lh / 150) || 1; // 1 on a 100×150 label
    const m = round1(clamp(Math.min(lw, lh) * 0.06, 2, 8));
    const inner = round1(lw - 2 * m);
    const codeH = round1(clamp(9 * k, 3.5, 10));
    const side = round1(Math.min(lw * 0.5, lh * 0.34));
    const codeY = round1(lh - m - codeH);
    const qrY = round1(codeY - side - 1);
    const badge = round1(clamp(14 * k, 7, 16));
    const badgeY = round1(qrY - 3 * k - 6 * k - 2 - badge);
    const nameH = round1(lh * 0.14);
    return [
      textEl({ x: m, y: m, w: inner, h: nameH }, '{name}', { font_size: round1(26 * k), bold: true, line_height: 1.1, align: 'center' }),
      textEl({ x: m, y: round1(m + nameH + 2 * k), w: inner, h: round1(Math.max(4, badgeY - (m + nameH + 4 * k))) }, '{description}', {
        font_size: round1(12 * k), align: 'center',
      }),
      textEl({ x: m, y: badgeY, w: badge, h: badge }, '{position}', {
        font_size: round1(24 * k), bold: true, align: 'center', valign: 'middle', wrap: false, border: 0.6, radius: 2,
        hide_when_empty: 'position',
      }),
      textEl({ x: round1(m + badge + 3), y: badgeY, w: round1(inner - badge - 3), h: badge }, 'in {position_in}', {
        font_size: round1(13 * k), valign: 'middle', wrap: false, hide_when_empty: 'position',
      }),
      textEl({ x: m, y: round1(qrY - 6 * k - 2), w: inner, h: round1(6 * k) }, '{location}', {
        font_size: round1(10 * k), align: 'center', valign: 'middle', wrap: false,
      }),
      qrEl({ x: round1((lw - side) / 2), y: qrY, w: side, h: side }),
      textEl({ x: m, y: codeY, w: inner, h: codeH }, '{code}', {
        font_size: round1(16 * k), mono: true, letter_spacing: round1(2 * k), align: 'center', valign: 'middle', wrap: false,
      }),
    ].map((e) => sanitize({ ...e, ...clampRect(e, lw, lh) }));
  }
  // Wide: the QR code on the left with the code under it, text to its right.
  const m = round1(clamp(lh * 0.1, 2, 6));
  const codeH = round1(clamp(lh * 0.1, 3, 6));
  const side = round1(lh - 2 * m - codeH);
  const k = lh / 50; // 1 on a 50 mm tall strip
  const x0 = round1(m + side + m);
  const badge = round1(clamp(lh * 0.3, 7, 16));
  const right = round1(lw - m);
  const foot = round1(6 * k);
  return [
    qrEl({ x: m, y: m, w: side, h: side }),
    textEl({ x: m - 1 > 0 ? round1(m - 1) : 0, y: round1(m + side), w: round1(side + 2), h: codeH }, '{code}', {
      font_size: round1(10 * k), mono: true, letter_spacing: round1(1.5 * k), align: 'center', valign: 'middle', wrap: false,
    }),
    textEl({ x: x0, y: m, w: round1(right - x0 - badge - 3), h: round1(lh * 0.32) }, '{name}', {
      font_size: round1(18 * k), bold: true, line_height: 1.1,
    }),
    textEl({ x: x0, y: round1(m + lh * 0.34), w: round1(right - x0 - badge - 3), h: round1(lh - m - foot - 1 - (m + lh * 0.34)) }, '{description}', {
      font_size: round1(9.5 * k),
    }),
    textEl({ x: round1(right - badge), y: m, w: badge, h: badge }, '{position}', {
      font_size: round1(22 * k), bold: true, align: 'center', valign: 'middle', wrap: false, border: 0.6, radius: 2,
      hide_when_empty: 'position',
    }),
    textEl({ x: x0, y: round1(lh - m - foot), w: round1(right - x0), h: foot }, '{location}', {
      font_size: round1(9 * k), valign: 'bottom', wrap: false,
    }),
  ].map((e) => sanitize({ ...e, ...clampRect(e, lw, lh) }));
}

// ---------------------------------------------------------------- designs

/** Everything a design saves: its settings and its elements, back to front. */
export interface Doc {
  settings: Settings;
  elements: El[];
}

/** A saved template as the editor holds it, with keys in a fixed order so designs compare as JSON. */
export function docFrom(t: LabelTemplateDetail): Doc {
  return {
    settings: {
      name: t.name,
      page_width_mm: t.page_width_mm,
      page_height_mm: t.page_height_mm,
      label_width_mm: t.label_width_mm,
      label_height_mm: t.label_height_mm,
      qr_glyph: t.qr_glyph,
    },
    elements: (t.layout?.elements ?? []).map(complete),
  };
}

export function designBody(doc: Doc): LabelDesignIn {
  return { ...doc.settings, layout: { elements: doc.elements } };
}

/** A new design for a stock: its starter layout. */
export function newDoc(sizes: Sizes, name = 'New design'): Doc {
  const settings: Settings = {
    name,
    page_width_mm: sizes.page_width_mm,
    page_height_mm: sizes.page_height_mm,
    label_width_mm: sizes.label_width_mm,
    label_height_mm: sizes.label_height_mm,
    qr_glyph: false,
  };
  return { settings, elements: starterLayout(sizes.label_width_mm, sizes.label_height_mm) };
}
