import { Component, DestroyRef, inject, model, signal } from '@angular/core';
import { Api } from '../../api/api';
import { getBox, listBoxes, listLocations, search } from '../../api/functions';
import { SearchHit } from '../../api/models';
import { Sample } from './editor-canvas';

const SEARCH_DEBOUNCE_MS = 250;
const DEFAULT_SAMPLES = 3;

/**
 * Which boxes and locations the editor previews with. The first is drawn on the canvas; all of them
 * fill the page preview. Starts with a few boxes, one with a slot and something behind it if there is one.
 */
@Component({
  selector: 'app-sample-picker',
  template: `
    <div class="picker">
      <span class="muted lead">Preview with</span>
      @for (s of samples(); track s.type + s.code; let i = $index) {
        <span class="chip" [class.first]="i === 0" [title]="i === 0 ? 'Shown on the canvas' : 'Click to show on the canvas'">
          <button class="link name" (click)="makeFirst(i)">{{ s.name }} <span class="code">{{ s.code }}</span></button>
          <button class="link x" (click)="remove(i)" [attr.aria-label]="'Remove ' + s.name">✕</button>
        </span>
      }
      <span class="search">
        <input
          type="search"
          placeholder="Add a box or location…"
          [value]="query()"
          (input)="typed($event)"
          (keydown.escape)="close()"
          (focus)="open.set(true)"
          (blur)="blurSoon()"
          aria-label="Find a box or location to preview with"
        />
        @if (open() && hits().length) {
          <ul class="hits">
            @for (h of hits(); track h.type + h.code) {
              <li>
                <button (mousedown)="$event.preventDefault()" (click)="add(h)">
                  {{ h.name }} <span class="code">{{ h.code }}</span>
                  <span class="muted">{{ h.type === 'location' ? 'location' : '' }} {{ h.location_path }}</span>
                </button>
              </li>
            }
          </ul>
        }
      </span>
    </div>
  `,
  styles: `
    .picker { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
    .lead { margin-right: 2px; }
    .chip { display: inline-flex; align-items: center; border: 1px solid var(--line); border-radius: 999px; background: var(--card); max-width: 260px; }
    .chip.first { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
    .chip .name { color: var(--text); padding: 3px 4px 3px 10px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
    .chip .x { padding: 3px 8px 3px 4px; }
    .code { font-size: .8rem; }
    .search { position: relative; flex: 1 1 200px; max-width: 320px; }
    .search input { padding: 5px 8px; font-size: .9rem; }
    .hits {
      position: absolute; z-index: 20; left: 0; right: 0; top: 100%; margin: 2px 0 0; padding: 4px; list-style: none;
      background: var(--card); border: 1px solid var(--line); border-radius: 8px; box-shadow: 0 4px 14px rgb(0 0 0 / .18);
      max-height: 320px; overflow: auto;
    }
    .hits button { display: block; width: 100%; text-align: left; border: 0; padding: 6px 8px; border-radius: 6px; background: none; font-size: .9rem; }
    .hits button:hover { background: var(--bg); }
  `,
})
export class SamplePicker {
  private readonly api = inject(Api);
  readonly samples = model<Sample[]>([]);
  protected readonly query = signal('');
  protected readonly hits = signal<SearchHit[]>([]);
  protected readonly open = signal(false);
  private timer: ReturnType<typeof setTimeout> | undefined;
  private seq = 0;

  constructor() {
    inject(DestroyRef).onDestroy(() => clearTimeout(this.timer));
    this.chooseDefaults();
  }

  /** The first few boxes, led by one with a slot and something behind it, else one with a slot. */
  private async chooseDefaults() {
    const boxes = await this.api.invoke(listBoxes);
    if (this.samples().length) return; // chosen by hand meanwhile
    let lead = boxes.find((b) => b.position !== null) ?? null;
    const locations = new Map((await this.api.invoke(listLocations)).map((l) => [l.id, l]));
    const candidates = boxes.filter((b) => b.position !== null && b.location_id !== null && locations.get(b.location_id)?.behind_id);
    for (const c of candidates.slice(0, 6)) {
      const detail = await this.api.invoke(getBox, { code: c.code });
      if (detail.behind.length) {
        lead = c;
        break;
      }
    }
    const picked = [...(lead ? [lead] : []), ...boxes.filter((b) => b !== lead)].slice(0, DEFAULT_SAMPLES);
    if (!picked.length) {
      const first = [...locations.values()][0];
      if (first && !this.samples().length) this.samples.set([{ type: 'location', code: first.code, name: first.name }]);
      return;
    }
    if (!this.samples().length) this.samples.set(picked.map((b) => ({ type: 'box', code: b.code, name: b.name })));
  }

  protected typed(ev: Event) {
    const q = (ev.target as HTMLInputElement).value;
    this.query.set(q);
    this.open.set(true);
    clearTimeout(this.timer);
    const seq = ++this.seq;
    if (!q.trim()) {
      this.hits.set([]);
      return;
    }
    this.timer = setTimeout(async () => {
      try {
        const hits = await this.api.invoke(search, { q });
        if (seq === this.seq) this.hits.set(hits.slice(0, 12));
      } catch {
        if (seq === this.seq) this.hits.set([]);
      }
    }, SEARCH_DEBOUNCE_MS);
  }

  protected add(h: SearchHit) {
    if (!this.samples().some((s) => s.type === h.type && s.code === h.code)) {
      this.samples.update((s) => [...s, { type: h.type, code: h.code, name: h.name }]);
    }
    this.query.set('');
    this.hits.set([]);
    this.open.set(false);
  }

  protected remove(i: number) {
    this.samples.update((s) => s.filter((_, j) => j !== i));
  }

  protected makeFirst(i: number) {
    if (i === 0) return;
    this.samples.update((s) => [s[i], ...s.filter((_, j) => j !== i)]);
  }

  protected close() {
    this.open.set(false);
  }

  protected blurSoon() {
    setTimeout(() => this.open.set(false), 150);
  }
}
