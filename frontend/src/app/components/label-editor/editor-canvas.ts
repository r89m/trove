import {
  Component, DestroyRef, ElementRef, afterNextRender, computed, effect, inject, input, signal, untracked, viewChild,
} from '@angular/core';
import { Api } from '../../api/api';
import { previewLabelTemplate } from '../../api/functions';
import { EditorStore } from './editor-store';
import { El, HANDLES, Handle, PX_PER_MM, Rect, moveRect, resizeRect, tag } from './geometry';
import { problemText } from './problems';

/** A box or location whose label the canvas shows. */
export interface Sample {
  type: 'box' | 'location';
  code: string;
  name: string;
}

/** How long the design must stay still before the label is rendered again. */
const RENDER_DEBOUNCE_MS = 150;
/** Pointer travel, in px, before a press on an element becomes a drag. */
const DRAG_THRESHOLD_PX = 3;
const ZOOMS = [0.5, 0.75, 1, 1.5, 2, 3, 4, 5, 6, 8, 10, 12, 16, 20];

interface Drag {
  id: string;
  handle: Handle | null; // null: moving
  start: Rect;
  x0: number;
  y0: number;
  moved: boolean;
}

/**
 * One label at a zoom that fits, drawn by the server exactly as it prints (a single-label preview of
 * the unsaved design for the first sample), with each element as an outline over it to select,
 * drag and resize.
 */
@Component({
  selector: 'app-editor-canvas',
  template: `
    <div class="bar">
      <button class="icon" (click)="zoomBy(-1)" title="Zoom out" aria-label="Zoom out">−</button>
      <span class="zoom">{{ percent() }}%</span>
      <button class="icon" (click)="zoomBy(1)" title="Zoom in" aria-label="Zoom in">+</button>
      <button class="small" (click)="fitNow()" [class.on]="fitting()">Fit</button>
      <label class="check"><input type="checkbox" [checked]="grid()" (change)="grid.set(!grid())" /> 5 mm grid</label>
      <span class="grow"></span>
      @if (loading()) {
        <span class="muted">Rendering…</span>
      }
    </div>
    @if (error(); as e) {
      <div class="problem" role="alert">{{ e }}</div>
    } @else if (!sample()) {
      <div class="problem muted">Add a box or location to preview with, above, to see the label as it prints.</div>
    }
    <div class="viewport" #viewport (pointerdown)="background($event)">
      <div
        class="label"
        #label
        [style.width.px]="lw() * scale()"
        [style.height.px]="lh() * scale()"
        [style.--grid]="5 * scale() + 'px'"
        (pointermove)="pointerMove($event)"
        (pointerup)="pointerUp($event)"
        (pointercancel)="pointerUp($event)"
        (lostpointercapture)="pointerUp($event)"
      >
        @if (image(); as src) {
          <img class="bg" [src]="src" alt="" draggable="false" />
        }
        @if (grid()) {
          <div class="grid"></div>
        }
        @for (e of store.elements(); track e.id) {
          <div
            class="el"
            [class.sel]="e.id === store.selectedId()"
            [class.dragging]="dragging() === e.id"
            [attr.data-id]="e.id"
            [style.left.px]="e.x * scale()"
            [style.top.px]="e.y * scale()"
            [style.width.px]="e.w * scale()"
            [style.height.px]="e.h * scale()"
            (pointerdown)="pressElement($event, e)"
          >
            <span class="tag">{{ tagOf(e) }}{{ e.hide_when_empty ? ' · if ' + e.hide_when_empty : '' }}</span>
            @if (e.id === store.selectedId()) {
              @for (h of handlesFor(e); track h) {
                <span class="h" [attr.data-h]="h" (pointerdown)="pressHandle($event, e, h)"></span>
              }
            }
          </div>
        }
      </div>
    </div>
    <div class="hint muted">
      Drag to move, corners and edges to resize; snaps to 1 mm, hold Alt for 0.1 mm. Arrow keys move 1 mm, with
      Shift 0.1 mm. Delete removes; Ctrl/⌘+D duplicates; Ctrl/⌘+Z undoes.
    </div>
  `,
  styles: `
    :host { display: flex; flex-direction: column; min-height: 0; min-width: 0; }
    .bar { display: flex; gap: 6px; align-items: center; padding: 0 0 8px; }
    .bar .grow { flex: 1; }
    button.icon, button.small { padding: 4px 10px; line-height: 1.2; }
    button.small.on { background: var(--bg); font-weight: 600; }
    .zoom { min-width: 3.5em; text-align: center; font-variant-numeric: tabular-nums; }
    .check { display: flex; gap: 4px; align-items: center; margin-left: 8px; white-space: nowrap; }
    .problem { margin: 0 0 8px; padding: 6px 10px; border-radius: 8px; background: var(--warn-bg); color: var(--danger); font-size: .9rem; }
    .viewport {
      flex: 1; min-height: 0; overflow: auto; display: flex; padding: 28px;
      background: var(--bg); border: 1px solid var(--line); border-radius: 10px;
    }
    .label {
      margin: auto; flex: none; position: relative; background: #fff;
      box-shadow: 0 1px 6px rgb(0 0 0 / .25); touch-action: none; user-select: none;
    }
    .bg { position: absolute; inset: 0; width: 100%; height: 100%; display: block; pointer-events: none; }
    .grid {
      position: absolute; inset: 0; pointer-events: none;
      background-image:
        linear-gradient(to right, rgb(40 120 220 / .16) 1px, transparent 1px),
        linear-gradient(to bottom, rgb(40 120 220 / .16) 1px, transparent 1px);
      background-size: var(--grid) var(--grid);
    }
    .el { position: absolute; cursor: move; outline: 1px dashed rgb(40 120 220 / .35); outline-offset: 0; }
    .el::before { content: ''; position: absolute; inset: -4px; } /* easier to grab thin lines */
    .el:hover { outline: 1px solid rgb(40 120 220 / .9); }
    .el.sel { outline: 2px solid rgb(40 120 220); z-index: 1; }
    .tag {
      position: absolute; left: -2px; bottom: 100%; margin-bottom: 2px; padding: 0 4px; border-radius: 3px;
      background: rgb(40 120 220); color: #fff; font-size: 11px; line-height: 16px; white-space: nowrap;
      pointer-events: none; display: none;
    }
    .el:hover .tag, .el.sel .tag { display: block; }
    .el.dragging .tag { display: none; }
    .h {
      position: absolute; width: 10px; height: 10px; margin: -5px 0 0 -5px; background: #fff;
      border: 1.5px solid rgb(40 120 220); border-radius: 2px; z-index: 2;
    }
    .h[data-h='nw'] { left: 0; top: 0; cursor: nwse-resize; }
    .h[data-h='n'] { left: 50%; top: 0; cursor: ns-resize; }
    .h[data-h='ne'] { left: 100%; top: 0; cursor: nesw-resize; }
    .h[data-h='e'] { left: 100%; top: 50%; cursor: ew-resize; }
    .h[data-h='se'] { left: 100%; top: 100%; cursor: nwse-resize; }
    .h[data-h='s'] { left: 50%; top: 100%; cursor: ns-resize; }
    .h[data-h='sw'] { left: 0; top: 100%; cursor: nesw-resize; }
    .h[data-h='w'] { left: 0; top: 50%; cursor: ew-resize; }
    .hint { padding-top: 6px; font-size: .8rem; }
  `,
})
export class EditorCanvas {
  protected readonly store = inject(EditorStore);
  private readonly api = inject(Api);
  /** Whose label is drawn: the first sample. */
  readonly sample = input<Sample | null>(null);

  private readonly viewport = viewChild.required<ElementRef<HTMLElement>>('viewport');
  private readonly labelEl = viewChild.required<ElementRef<HTMLElement>>('label');

  protected readonly lw = computed(() => this.store.settings().label_width_mm);
  protected readonly lh = computed(() => this.store.settings().label_height_mm);
  /** px per mm. */
  readonly scale = signal(4);
  protected readonly fitting = signal(true);
  protected readonly percent = computed(() => Math.round((this.scale() / PX_PER_MM) * 100));
  protected readonly grid = signal(true);
  private readonly viewSize = signal({ w: 600, h: 500 });

  protected readonly image = signal<string | null>(null);
  protected readonly loading = signal(false);
  protected readonly error = signal('');
  protected readonly dragging = signal<string | null>(null);
  private drag: Drag | null = null;

  // Only what the picture depends on, compared as text so a selection change does not render again.
  private readonly request = computed(() => {
    const s = this.sample();
    if (!s) return null;
    const { name: _name, ...sizes } = this.store.settings();
    return JSON.stringify({
      template: { ...sizes, layout: { elements: this.store.elements() } },
      codes: s.type === 'box' ? [s.code] : [],
      locations: s.type === 'location' ? [s.code] : [],
      single: true,
    });
  });
  private seq = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor() {
    const destroy = inject(DestroyRef);
    destroy.onDestroy(() => {
      clearTimeout(this.timer);
      this.seq++;
    });
    effect(() => {
      const body = this.request();
      untracked(() => this.schedule(body));
    });
    // Fit the label to the space whenever either changes, until zoomed by hand.
    effect(() => {
      const { w, h } = this.viewSize();
      const lw = this.lw();
      const lh = this.lh();
      if (!this.fitting()) return;
      const pad = 64;
      const fit = Math.min((w - pad) / lw, (h - pad) / lh);
      untracked(() => this.scale.set(Math.max(0.5, Math.round(fit * 100) / 100)));
    });
    afterNextRender(() => {
      const el = this.viewport().nativeElement;
      const observer = new ResizeObserver(() => this.viewSize.set({ w: el.clientWidth, h: el.clientHeight }));
      observer.observe(el);
      destroy.onDestroy(() => observer.disconnect());
    });
  }

  private schedule(body: string | null) {
    clearTimeout(this.timer);
    const seq = ++this.seq;
    if (!body) {
      this.loading.set(false);
      return;
    }
    this.loading.set(true);
    this.timer = setTimeout(() => this.render(seq, body), RENDER_DEBOUNCE_MS);
  }

  private async render(seq: number, body: string) {
    try {
      const result = await this.api.invoke(previewLabelTemplate, { body: JSON.parse(body) });
      if (seq !== this.seq) return; // the design has changed since; a newer picture is on its way
      this.image.set(result.image);
      this.error.set('');
    } catch (e) {
      if (seq !== this.seq) return;
      this.error.set(problemText(e, this.store.elements()));
    } finally {
      if (seq === this.seq) this.loading.set(false);
    }
  }

  // ---------------------------------------------------------------- zoom

  zoomBy(direction: 1 | -1) {
    const now = this.scale() / PX_PER_MM;
    const next = direction > 0 ? ZOOMS.find((z) => z > now + 0.01) : [...ZOOMS].reverse().find((z) => z < now - 0.01);
    if (next === undefined) return;
    this.fitting.set(false);
    this.scale.set(next * PX_PER_MM);
  }

  fitNow() {
    this.fitting.set(true);
    this.viewSize.update((s) => ({ ...s }));
  }

  // ---------------------------------------------------------------- pointer

  protected tagOf(e: El): string {
    return tag(e);
  }

  /** Handles that fit: a thin line gets only the ones along it. */
  protected handlesFor(e: El): readonly Handle[] {
    const w = e.w * this.scale();
    const h = e.h * this.scale();
    if (w < 16 && h < 16) return ['se'];
    if (h < 16) return ['w', 'e'];
    if (w < 16) return ['n', 's'];
    return HANDLES;
  }

  protected background(ev: PointerEvent) {
    if (ev.button !== 0) return;
    (document.activeElement as HTMLElement | null)?.blur?.();
    this.store.select(null);
  }

  protected pressElement(ev: PointerEvent, e: El) {
    this.press(ev, e, null);
  }

  protected pressHandle(ev: PointerEvent, e: El, h: Handle) {
    this.press(ev, e, h);
  }

  private press(ev: PointerEvent, e: El, handle: Handle | null) {
    if (ev.button !== 0) return;
    ev.stopPropagation();
    ev.preventDefault();
    (document.activeElement as HTMLElement | null)?.blur?.(); // so the keyboard shortcuts work next
    this.store.select(e.id);
    this.drag = { id: e.id, handle, start: { x: e.x, y: e.y, w: e.w, h: e.h }, x0: ev.clientX, y0: ev.clientY, moved: false };
    this.labelEl().nativeElement.setPointerCapture(ev.pointerId);
    this.store.begin();
  }

  protected pointerMove(ev: PointerEvent) {
    const d = this.drag;
    if (!d) return;
    const px = ev.clientX - d.x0;
    const py = ev.clientY - d.y0;
    if (!d.moved && Math.hypot(px, py) < DRAG_THRESHOLD_PX) return;
    d.moved = true;
    this.dragging.set(d.id);
    const dx = px / this.scale();
    const dy = py / this.scale();
    const step = ev.altKey ? 0.1 : 1;
    const lw = this.lw();
    const lh = this.lh();
    const rect = d.handle ? resizeRect(d.start, d.handle, dx, dy, step, lw, lh) : moveRect(d.start, dx, dy, step, lw, lh);
    this.store.setRect(d.id, rect);
  }

  protected pointerUp(ev: PointerEvent) {
    if (!this.drag) return;
    const label = this.labelEl().nativeElement;
    if (label.hasPointerCapture(ev.pointerId)) label.releasePointerCapture(ev.pointerId);
    this.drag = null;
    this.dragging.set(null);
    this.store.end();
  }
}
