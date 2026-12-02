import { Component, ElementRef, computed, inject, viewChild } from '@angular/core';
import { EditorStore } from './editor-store';
import {
  BoxEl, El, FIELDS, FieldName, MAX_MM, MAX_TEXT, PRESETS, Settings, TextEl, clampRect, describe, fit, round1,
} from './geometry';

type NumberKey = 'font_size' | 'line_height' | 'letter_spacing' | 'border' | 'radius' | 'padding';
type FlagKey = 'bold' | 'italic' | 'uppercase' | 'mono' | 'wrap' | 'invert' | 'fill';
type SizeKey = 'page_width_mm' | 'page_height_mm' | 'label_width_mm' | 'label_height_mm';

/** The right panel: the selected element's properties, or the design's settings when none is selected. */
@Component({
  selector: 'app-element-props',
  template: `
    @if (store.selected(); as e) {
      <div class="head">
        <h3>{{ title(e) }}</h3>
        <button class="link" (click)="store.select(null)">Design settings</button>
      </div>
      <div class="grid4">
        @for (k of rectKeys; track k) {
          <label>
            <span>{{ k.toUpperCase() }} <small>mm</small></span>
            <input type="number" step="0.1" min="0" [max]="maxFor(k)" [value]="e[k]" (change)="setRect(e, k, $event)" [attr.data-prop]="k" />
          </label>
        }
      </div>

      @if (asText(e); as t) {
        <label class="block">
          <span>Text</span>
          <textarea #text rows="3" [maxLength]="maxText" [value]="t.text" (input)="setText(t, $event)" data-prop="text"></textarea>
        </label>
        <div class="row">
          <select class="grow" (change)="insertField(t, $event)" aria-label="Insert field" data-prop="insert">
            <option value="">Insert field…</option>
            @for (f of fields; track f.name) {
              <option [value]="f.name">{{ f.label }}</option>
            }
          </select>
        </div>
        <div class="grid3">
          <label><span>Size <small>pt</small></span>
            <input type="number" step="0.5" min="2" max="200" [value]="t.font_size" (change)="setNumber(t, 'font_size', $event)" data-prop="font_size" /></label>
          <label><span>Line height</span>
            <input type="number" step="0.1" min="0.5" max="4" [value]="t.line_height" (change)="setNumber(t, 'line_height', $event)" data-prop="line_height" /></label>
          <label><span>Spacing <small>pt</small></span>
            <input type="number" step="0.5" min="0" max="20" [value]="t.letter_spacing" (change)="setNumber(t, 'letter_spacing', $event)" data-prop="letter_spacing" /></label>
        </div>
        <div class="seg" role="group" aria-label="Horizontal alignment">
          @for (a of aligns; track a.value) {
            <button [class.on]="t.align === a.value" (click)="patch(t, { align: a.value })" [attr.data-align]="a.value">{{ a.label }}</button>
          }
        </div>
        <div class="seg" role="group" aria-label="Vertical alignment">
          @for (a of valigns; track a.value) {
            <button [class.on]="t.valign === a.value" (click)="patch(t, { valign: a.value })" [attr.data-valign]="a.value">{{ a.label }}</button>
          }
        </div>
        <div class="flags">
          @for (f of textFlags; track f.key) {
            <label class="check"><input type="checkbox" [checked]="t[f.key]" (change)="setFlag(t, f.key, $event)" [attr.data-prop]="f.key" /> {{ f.label }}</label>
          }
        </div>
        <div class="grid3">
          <label><span>Border <small>mm</small></span>
            <input type="number" step="0.1" min="0" max="20" [value]="t.border" (change)="setNumber(t, 'border', $event)" data-prop="border" /></label>
          <label><span>Radius <small>mm</small></span>
            <input type="number" step="0.5" min="0" max="100" [value]="t.radius" (change)="setNumber(t, 'radius', $event)" data-prop="radius" /></label>
          <label><span>Padding <small>mm</small></span>
            <input type="number" step="0.5" min="0" max="100" [value]="t.padding" (change)="setNumber(t, 'padding', $event)" data-prop="padding" /></label>
        </div>
      }

      @if (asBox(e); as b) {
        <div class="grid3">
          <label><span>Border <small>mm</small></span>
            <input type="number" step="0.1" min="0" max="20" [value]="b.border" (change)="setNumber(b, 'border', $event)" data-prop="border" /></label>
          <label><span>Radius <small>mm</small></span>
            <input type="number" step="0.5" min="0" max="100" [value]="b.radius" (change)="setNumber(b, 'radius', $event)" data-prop="radius" /></label>
        </div>
        <label class="check"><input type="checkbox" [checked]="b.fill" (change)="setFlag(b, 'fill', $event)" data-prop="fill" /> Filled black (a line is a thin filled box)</label>
      }

      @if (e.type === 'qr') {
        <p class="muted">The QR code links to the box or location. It is drawn as the largest square that fits, centred.</p>
      }

      <label class="block">
        <span>Hide when empty</span>
        <select (change)="setHide(e, $event)" data-prop="hide_when_empty">
          <option value="" [selected]="!e.hide_when_empty">Always show</option>
          @for (f of fields; track f.name) {
            <option [value]="f.name" [selected]="e.hide_when_empty === f.name">Hide when {{ f.label.toLowerCase() }} is empty</option>
          }
        </select>
      </label>
      <div class="row actions">
        <button (click)="store.duplicate(e.id)">Duplicate</button>
        <button class="danger" (click)="store.remove(e.id)">Delete</button>
      </div>
    } @else {
      <h3>Design</h3>
      <label class="block">
        <span>Name</span>
        <input [value]="settings().name" (input)="setName($event)" maxlength="100" data-prop="name" />
      </label>
      <label class="block">
        <span>Stock</span>
        <select (change)="preset($event)" data-prop="preset">
          <option value="" [selected]="!presetId()">Custom size</option>
          @for (p of presets; track p.id) {
            <option [value]="p.id" [selected]="presetId() === p.id">{{ p.name }}</option>
          }
        </select>
      </label>
      <div class="grid2">
        <label><span>Page width <small>mm</small></span>
          <input type="number" step="0.1" min="1" [max]="maxMm" [value]="settings().page_width_mm" (change)="setSize('page_width_mm', $event)" data-prop="page_width_mm" /></label>
        <label><span>Page height <small>mm</small></span>
          <input type="number" step="0.1" min="1" [max]="maxMm" [value]="settings().page_height_mm" (change)="setSize('page_height_mm', $event)" data-prop="page_height_mm" /></label>
        <label><span>Label width <small>mm</small></span>
          <input type="number" step="0.1" min="1" [max]="maxMm" [value]="settings().label_width_mm" (change)="setSize('label_width_mm', $event)" data-prop="label_width_mm" /></label>
        <label><span>Label height <small>mm</small></span>
          <input type="number" step="0.1" min="1" [max]="maxMm" [value]="settings().label_height_mm" (change)="setSize('label_height_mm', $event)" data-prop="label_height_mm" /></label>
      </div>
      @if (tooBig()) {
        <p class="warn" data-test="per-page">The label is larger than the page, so it will not save. Make the page at least as large as one label.</p>
      } @else {
        <p class="muted" data-test="per-page">
          {{ perPage().perPage }} {{ perPage().perPage === 1 ? 'label' : 'labels' }} per page ({{ perPage().cols }} across × {{ perPage().rows }} down)
        </p>
      }
      <label class="check">
        <input type="checkbox" [checked]="settings().qr_glyph" (change)="setGlyph($event)" data-prop="qr_glyph" />
        Show a box or pin in the QR code
      </label>
      <p class="muted hint">A box on box labels, a map pin on location labels. It makes the code denser, so test-scan a printed label before relying on it.</p>
      <p class="muted">Select an element on the label or in the list to change it.</p>
    }
  `,
  styles: `
    :host { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; align-content: start; font-size: .9rem; }
    h3 { font-size: .95rem; margin: 0; }
    .head { display: flex; align-items: baseline; justify-content: space-between; gap: 6px; }
    label > span { display: block; color: var(--muted); font-size: .8rem; margin-bottom: 2px; }
    small { font-size: .75rem; }
    input, select, textarea { padding: 5px 7px; font-size: .9rem; }
    textarea { resize: vertical; font-family: inherit; }
    .grid4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; }
    .grid3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
    .grid2 { display: grid; grid-template-columns: repeat(2, 1fr); gap: 6px; }
    .seg { display: flex; }
    .seg button { flex: 1; padding: 4px 6px; font-size: .85rem; border-radius: 0; margin-left: -1px; }
    .seg button:first-child { border-radius: 8px 0 0 8px; margin-left: 0; }
    .seg button:last-child { border-radius: 0 8px 8px 0; }
    .seg button.on { background: var(--accent); border-color: var(--accent); color: var(--accent-text); position: relative; }
    .flags { display: grid; grid-template-columns: repeat(3, auto); gap: 4px 10px; justify-content: start; }
    .check { display: flex; gap: 5px; align-items: center; }
    .actions button { padding: 5px 10px; }
    .warn { color: var(--warn); margin: 0; }
    .hint { font-size: .8rem; margin-top: -6px; }
    p { margin: 0; }
  `,
})
export class ElementProps {
  protected readonly store = inject(EditorStore);
  protected readonly fields = FIELDS;
  protected readonly presets = PRESETS;
  protected readonly maxText = MAX_TEXT;
  protected readonly maxMm = MAX_MM;
  protected readonly rectKeys = ['x', 'y', 'w', 'h'] as const;
  protected readonly aligns = [
    { value: 'left', label: 'Left' }, { value: 'center', label: 'Centre' }, { value: 'right', label: 'Right' },
  ] as const;
  protected readonly valigns = [
    { value: 'top', label: 'Top' }, { value: 'middle', label: 'Middle' }, { value: 'bottom', label: 'Bottom' },
  ] as const;
  protected readonly textFlags: readonly { key: FlagKey & keyof TextEl; label: string }[] = [
    { key: 'bold', label: 'Bold' }, { key: 'italic', label: 'Italic' }, { key: 'uppercase', label: 'Capitals' },
    { key: 'mono', label: 'Monospace' }, { key: 'wrap', label: 'Wrap' }, { key: 'invert', label: 'White on black' },
  ];
  private readonly textArea = viewChild<ElementRef<HTMLTextAreaElement>>('text');

  protected readonly settings = computed(() => this.store.settings());
  protected readonly perPage = computed(() => fit(this.settings()));
  protected readonly tooBig = computed(() => {
    const s = this.settings();
    return s.label_width_mm > s.page_width_mm || s.label_height_mm > s.page_height_mm;
  });
  protected readonly presetId = computed(() => {
    const s = this.settings();
    return PRESETS.find((p) => (['page_width_mm', 'page_height_mm', 'label_width_mm', 'label_height_mm'] as const).every((k) => p[k] === s[k]))?.id ?? '';
  });

  protected title(e: El): string {
    return describe(e);
  }

  protected asText(e: El): TextEl | null {
    return e.type === 'text' ? e : null;
  }

  protected asBox(e: El): BoxEl | null {
    return e.type === 'box' ? e : null;
  }

  protected maxFor(k: 'x' | 'y' | 'w' | 'h'): number {
    const s = this.settings();
    return k === 'x' || k === 'w' ? s.label_width_mm : s.label_height_mm;
  }

  private static number(ev: Event): number | null {
    const v = (ev.target as HTMLInputElement).valueAsNumber;
    return Number.isFinite(v) ? v : null;
  }

  protected setRect(e: El, k: 'x' | 'y' | 'w' | 'h', ev: Event) {
    const v = ElementProps.number(ev);
    const input = ev.target as HTMLInputElement;
    if (v === null) {
      input.value = String(e[k]);
      return;
    }
    const s = this.settings();
    const rect = clampRect({ x: e.x, y: e.y, w: e.w, h: e.h, [k]: v }, s.label_width_mm, s.label_height_mm);
    this.store.setRect(e.id, rect);
    input.value = String(rect[k]); // shows the clamped value even when nothing changed
  }

  protected setNumber(e: El, k: NumberKey, ev: Event) {
    const v = ElementProps.number(ev);
    if (v === null) {
      (ev.target as HTMLInputElement).value = String((e as unknown as Record<string, number>)[k]);
      return;
    }
    this.store.patch(e.id, { [k]: v } as Partial<El>);
    const now = this.store.selected() as unknown as Record<string, number> | null;
    if (now) (ev.target as HTMLInputElement).value = String(now[k]);
  }

  protected setFlag(e: El, k: FlagKey, ev: Event) {
    this.store.patch(e.id, { [k]: (ev.target as HTMLInputElement).checked } as Partial<El>);
  }

  protected patch(e: El, changes: Partial<TextEl>) {
    this.store.patch(e.id, changes as Partial<El>);
  }

  protected setText(e: TextEl, ev: Event) {
    this.store.patch(e.id, { text: (ev.target as HTMLTextAreaElement).value }, `text:${e.id}`);
  }

  protected insertField(e: TextEl, ev: Event) {
    const select = ev.target as HTMLSelectElement;
    const field = select.value;
    select.value = '';
    if (!field) return;
    const area = this.textArea()?.nativeElement;
    const start = area?.selectionStart ?? e.text.length;
    const end = area?.selectionEnd ?? e.text.length;
    const piece = `{${field}}`;
    const text = (e.text.slice(0, start) + piece + e.text.slice(end)).slice(0, MAX_TEXT);
    this.store.patch(e.id, { text });
    if (area) {
      area.value = text;
      area.focus();
      area.setSelectionRange(start + piece.length, start + piece.length);
    }
  }

  protected setHide(e: El, ev: Event) {
    const value = (ev.target as HTMLSelectElement).value;
    this.store.patch(e.id, { hide_when_empty: (value || null) as FieldName | null });
  }

  protected setName(ev: Event) {
    this.store.setSettings({ name: (ev.target as HTMLInputElement).value }, 'name');
  }

  protected setGlyph(ev: Event) {
    this.store.setSettings({ qr_glyph: (ev.target as HTMLInputElement).checked });
  }

  protected preset(ev: Event) {
    const p = PRESETS.find((x) => x.id === (ev.target as HTMLSelectElement).value);
    if (!p) return;
    this.store.setSettings({
      page_width_mm: p.page_width_mm, page_height_mm: p.page_height_mm,
      label_width_mm: p.label_width_mm, label_height_mm: p.label_height_mm,
    });
  }

  protected setSize(k: SizeKey, ev: Event) {
    const v = ElementProps.number(ev);
    const input = ev.target as HTMLInputElement;
    if (v === null || v <= 0) {
      input.value = String(this.settings()[k]);
      return;
    }
    const value = round1(Math.min(Math.max(v, 1), MAX_MM));
    this.store.setSettings({ [k]: value } as Partial<Settings>);
    input.value = String(value);
  }
}
