import { Injectable, computed, signal } from '@angular/core';
import { Doc, El, Rect, Settings, clampRect, newId, sanitize } from './geometry';

export type { Doc } from './geometry';

/** How long repeated edits of one property (typing in a field) still make a single undo step. */
const COALESCE_MS = 1500;
const MAX_HISTORY = 200;

/**
 * The label editor's state: the design, which element is selected, and undo/redo.
 *
 * Every change goes through `change`, which records an undo step. A drag or resize is one
 * gesture: `begin()`, any number of changes, `end()`, and it undoes in one step.
 */
@Injectable()
export class EditorStore {
  readonly doc = signal<Doc>({
    settings: { name: '', page_width_mm: 100, page_height_mm: 150, label_width_mm: 100, label_height_mm: 150, qr_glyph: false },
    elements: [],
  });
  readonly selectedId = signal<string | null>(null);
  readonly selected = computed(() => this.doc().elements.find((e) => e.id === this.selectedId()) ?? null);
  readonly settings = computed(() => this.doc().settings);
  readonly elements = computed(() => this.doc().elements);

  private readonly past = signal<Doc[]>([]);
  private readonly future = signal<Doc[]>([]);
  readonly canUndo = computed(() => this.past().length > 0);
  readonly canRedo = computed(() => this.future().length > 0);

  private readonly saved = signal('');
  readonly dirty = computed(() => JSON.stringify(this.doc()) !== this.saved());

  private gestureStart: Doc | null = null;
  private lastKey = '';
  private lastAt = 0;

  /** Starts editing `doc` afresh: no history, nothing selected. `dirty` unless `saved`. */
  load(doc: Doc, saved = true) {
    this.doc.set(doc);
    this.past.set([]);
    this.future.set([]);
    this.selectedId.set(null);
    this.saved.set(saved ? JSON.stringify(doc) : '');
  }

  /**
   * `sent` was saved and the server stored it as `stored`. Unless it has been edited since
   * (while saving), the design becomes the stored copy, which only differs in rounding.
   */
  markSaved(sent: Doc, stored: Doc) {
    if (this.doc() === sent) this.doc.set(stored);
    this.saved.set(JSON.stringify(stored));
  }

  select(id: string | null) {
    this.selectedId.set(id);
  }

  /** Applies `fn` as one undo step; repeated changes with the same `key` close together are one step. */
  change(fn: (d: Doc) => Doc, key?: string) {
    const before = this.doc();
    const after = fn(before);
    if (after === before) return;
    if (this.gestureStart) {
      this.doc.set(after);
      return;
    }
    const now = Date.now();
    if (!key || key !== this.lastKey || now - this.lastAt > COALESCE_MS) {
      this.past.update((p) => [...p, before].slice(-MAX_HISTORY));
    }
    this.lastKey = key ?? '';
    this.lastAt = now;
    this.future.set([]);
    this.doc.set(after);
  }

  begin() {
    this.gestureStart = this.doc();
    this.lastKey = '';
  }

  end() {
    const start = this.gestureStart;
    this.gestureStart = null;
    if (start && start !== this.doc()) {
      this.past.update((p) => [...p, start].slice(-MAX_HISTORY));
      this.future.set([]);
    }
  }

  undo() {
    this.end();
    const past = this.past();
    if (!past.length) return;
    this.future.update((f) => [this.doc(), ...f]);
    this.past.set(past.slice(0, -1));
    this.restore(past[past.length - 1]);
  }

  redo() {
    this.end();
    const [next, ...rest] = this.future();
    if (!next) return;
    this.past.update((p) => [...p, this.doc()]);
    this.future.set(rest);
    this.restore(next);
  }

  private restore(doc: Doc) {
    this.lastKey = '';
    this.doc.set(doc);
    if (!doc.elements.some((e) => e.id === this.selectedId())) this.selectedId.set(null);
  }

  // ---------------------------------------------------------------- edits

  private mapElement(id: string, fn: (e: El) => El, key?: string) {
    this.change((d) => {
      const i = d.elements.findIndex((e) => e.id === id);
      if (i < 0) return d;
      const next = fn(d.elements[i]);
      if (JSON.stringify(next) === JSON.stringify(d.elements[i])) return d;
      const elements = [...d.elements];
      elements[i] = next;
      return { ...d, elements };
    }, key);
  }

  add(el: El) {
    this.change((d) => ({ ...d, elements: [...d.elements, el] }));
    this.selectedId.set(el.id);
  }

  remove(id: string) {
    this.change((d) => ({ ...d, elements: d.elements.filter((e) => e.id !== id) }));
    if (this.selectedId() === id) this.selectedId.set(null);
  }

  /** A copy just below and to the right, in front of the original, selected. */
  duplicate(id: string) {
    const d = this.doc();
    const i = d.elements.findIndex((e) => e.id === id);
    if (i < 0) return;
    const { label_width_mm: lw, label_height_mm: lh } = d.settings;
    const source = d.elements[i];
    const copy = { ...source, id: newId(), ...clampRect({ ...source, x: source.x + 2, y: source.y + 2 }, lw, lh) } as El;
    this.change((doc) => ({ ...doc, elements: [...doc.elements.slice(0, i + 1), copy, ...doc.elements.slice(i + 1)] }));
    this.selectedId.set(copy.id);
  }

  setRect(id: string, rect: Rect, key?: string) {
    this.mapElement(id, (e) => ({ ...e, ...rect }), key);
  }

  /** Moves by (dx, dy) mm, kept inside the label. */
  nudge(id: string, dx: number, dy: number) {
    const { label_width_mm: lw, label_height_mm: lh } = this.settings();
    this.mapElement(id, (e) => ({ ...e, ...clampRect({ x: e.x + dx, y: e.y + dy, w: e.w, h: e.h }, lw, lh) }), `nudge:${id}`);
  }

  patch(id: string, changes: Partial<El>, key?: string) {
    this.mapElement(id, (e) => sanitize({ ...e, ...changes } as El), key);
  }

  /** Moves the element at `from` (back-to-front index) to `to`. */
  reorder(from: number, to: number) {
    this.change((d) => {
      if (from === to || from < 0 || to < 0 || from >= d.elements.length || to >= d.elements.length) return d;
      const elements = [...d.elements];
      const [moved] = elements.splice(from, 1);
      elements.splice(to, 0, moved);
      return { ...d, elements };
    });
  }

  /** Changes settings; a new label size pulls every element back inside the label. */
  setSettings(changes: Partial<Settings>, key?: string) {
    this.change((d) => {
      const settings = { ...d.settings, ...changes };
      if (JSON.stringify(settings) === JSON.stringify(d.settings)) return d;
      const resized =
        settings.label_width_mm !== d.settings.label_width_mm || settings.label_height_mm !== d.settings.label_height_mm;
      const elements = resized
        ? d.elements.map((e) => ({ ...e, ...clampRect(e, settings.label_width_mm, settings.label_height_mm) }))
        : d.elements;
      return { settings, elements };
    }, key);
  }
}
