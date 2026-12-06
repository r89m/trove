import { Component, computed, inject, input, linkedSignal, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { addSeveralBoxes } from '../api/functions';
import { BoxSummary, LocationDetail } from '../api/models';
import { BatchThing } from '../print-batch';
import { errorText } from '../session';
import { BatchToggle } from './batch-toggle';

/** As many as the server adds in one go. */
const MAX_COUNT = 50;
/** As long as a box's name can be. */
const MAX_NAME = 100;

/** One box to be added, as the preview shows it. */
interface Planned {
  name: string;
  /** Its slot as shown: the cell in a grid, otherwise the number; null when not placed. */
  slot: string | null;
}

/**
 * The names in what was typed or pasted: one per line, trimmed, single-spaced, blank lines skipped.
 * A row pasted from a spreadsheet with several columns gives its first filled-in cell.
 */
export function namesIn(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => (line.split('\t').find((cell) => cell.trim()) ?? '').trim().replace(/\s+/g, ' '))
    .filter((name) => name);
}

/**
 * "Add several boxes" for one location: names typed or pasted one per line, or filled in as
 * "Box 1" … "Box 8", all added in one step, optionally in the free slots or cells in order.
 * Emits `added` with the new boxes once they exist. Without a location (e.g. none chosen yet on the
 * Boxes page) it asks for one; content projected into it goes above the names, e.g. a location picker.
 */
@Component({
  selector: 'app-add-boxes',
  imports: [BatchToggle, FormsModule, RouterLink],
  template: `
    <details class="card" [open]="open()" (toggle)="open.set($any($event.target).open)">
      <summary><h2>Add several boxes</h2></summary>
      <form class="stack" (ngSubmit)="add()">
        <p class="muted">One name per line, typed or pasted, e.g. a column from a spreadsheet. Each is a box of its own, like one added by hand.</p>
        <ng-content />
        <textarea name="names" rows="6" aria-label="Box names, one per line" placeholder="Christmas lights&#10;Camping gear&#10;Tax papers"
          [ngModel]="text()" (ngModelChange)="text.set($event)"></textarea>
        <div class="row">
          <span class="muted">Or number them:</span>
          <span class="numbering">
            <input name="stem" aria-label="Name before the number" [ngModel]="stem()" (ngModelChange)="stem.set($event)" />
            <span class="muted">×</span>
            <input class="count" name="count" aria-label="How many" type="number" min="1" [max]="maxCount" inputmode="numeric"
              [ngModel]="count()" (ngModelChange)="count.set($event)" />
          </span>
          <button type="button" [disabled]="!numbered().length" (click)="fillNumbered()">
            @if (numbered().length) { Fill in {{ numbered()[0] }}@if (numbered().length > 1) { – {{ numbered().at(-1) }} } } @else { Fill in }
          </button>
        </div>
        @if (location(); as l) {
          <label class="check">
            <input type="checkbox" name="fillSlots" [ngModel]="fillSlots()" (ngModelChange)="fillSlots.set($event)" />
            @if (l.grid_columns) {
              Fill free cells in order (A1, B1… along the rows)
            } @else {
              Fill free slots in order (the lowest free numbers)
            }
          </label>
        }

        @if (planned().length) {
          <ol class="preview">
            @for (p of planned(); track $index) {
              <li><span class="name">{{ p.name }}</span>@if (p.slot) { <span class="muted"> · {{ location()?.grid_columns ? 'cell' : 'slot' }} {{ p.slot }}</span> }</li>
            }
          </ol>
        }
        @if (problem()) {
          <p class="error">{{ problem() }}</p>
        }
        @for (w of warnings(); track w) {
          <p class="warn">{{ w }}</p>
        }
        @if (error()) {
          <p class="error">{{ error() }}</p>
        }
        @if (done(); as d) {
          <p class="done">
            {{ d.text }}
            <a routerLink="/labels" [queryParams]="{ boxes: d.codes.join(',') }">Print their labels</a>
            <app-batch-toggle [things]="d.things" />
          </p>
        }
        <div><button class="primary" [disabled]="busy() || !names().length || !!problem()">Add {{ names().length || '' }} {{ names().length === 1 ? 'box' : 'boxes' }}</button></div>
      </form>
    </details>
  `,
  styles: `
    summary { cursor: pointer; }
    summary h2 { display: inline; margin: 0; }
    details[open] summary { margin-bottom: 10px; }
    textarea { resize: vertical; }
    .numbering { flex: 1 1 13em; display: flex; gap: 6px; align-items: center; min-width: 0; }
    .numbering input { min-width: 0; }
    .numbering .count { width: 4.5em; flex: none; }
    .check { display: flex; gap: 8px; align-items: center; }
    .check input { width: auto; flex: none; }
    .preview { margin: 0; padding-left: 2em; columns: 14em; column-gap: 20px; }
    .preview li { break-inside: avoid; overflow-wrap: anywhere; }
    .warn { margin: 0; color: var(--warn); }
    .done { margin: 0; display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: center; }
    .done a { font-weight: 600; }
  `,
})
export class AddBoxes {
  private api = inject(Api);
  readonly location = input.required<LocationDetail | null>();
  readonly startOpen = input(false);
  readonly added = output<BoxSummary[]>();
  protected readonly maxCount = MAX_COUNT;

  protected open = linkedSignal(() => this.startOpen());
  protected text = signal('');
  protected stem = signal('Box');
  protected count = signal<number | null>(5);
  protected busy = signal(false);
  protected error = signal('');
  protected done = signal<{ text: string; codes: string[]; things: BatchThing[] } | null>(null);

  protected names = computed(() => namesIn(this.text()));

  /**
   * On where adding one box puts it in a slot: in a grid (tapping an empty cell), or in a numbered list
   * already in use. Follows the location (e.g. another one picked) until changed by hand.
   */
  private fillByDefault = computed(() => {
    const l = this.location();
    return !!l && (!!l.grid_columns || l.slots.some((s) => s.position !== null));
  });
  protected fillSlots = linkedSignal(() => this.fillByDefault());

  /** The free positions here in order, as the server would fill them now: empty cells, or unused numbers. */
  private free = computed(() => {
    const l = this.location();
    if (!l) return [];
    const taken = new Set(l.slots.map((s) => s.position).filter((p) => p !== null));
    if (l.grid_columns) return l.cells.filter((c) => !taken.has(c.position)).map((c) => ({ position: c.position, label: c.grid_ref }));
    const free = [];
    for (let p = 1; free.length < MAX_COUNT; p++) if (!taken.has(p)) free.push({ position: p, label: String(p) });
    return free;
  });

  protected planned = computed<Planned[]>(() => {
    const free = this.fillSlots() ? this.free() : [];
    return this.names().map((name, i) => ({ name, slot: free[i]?.label ?? null }));
  });

  /** "Box 6" … "Box 10": the stem numbered on from the highest already here or in the list. */
  protected numbered = computed(() => {
    const stem = this.stem().trim().replace(/\s+/g, ' ');
    const n = this.count();
    if (!stem || n === null || !Number.isInteger(n) || n < 1 || n > MAX_COUNT) return [];
    let highest = 0;
    const existing = [...(this.location()?.slots ?? []).map((s) => s.name), ...this.names()];
    for (const name of existing) {
      const match = name.trim().replace(/\s+/g, ' ').toLowerCase().match(/^(.*) (\d+)$/);
      if (match && match[1] === stem.toLowerCase()) highest = Math.max(highest, Number(match[2]));
    }
    return Array.from({ length: n }, (_, i) => `${stem} ${highest + 1 + i}`);
  });

  /** Why nothing can be added yet. */
  protected problem = computed(() => {
    const l = this.location();
    const names = this.names();
    if (!l) return 'Choose where they go.';
    if (!names.length) return '';
    if (names.length > MAX_COUNT) return `That is ${names.length} names: add at most ${MAX_COUNT} at a time.`;
    const long = names.find((n) => n.length > MAX_NAME);
    if (long) return `A name can be at most ${MAX_NAME} characters: ${long.slice(0, 30)}…`;
    const free = this.free().length;
    if (this.fillSlots() && l.grid_columns && names.length > free) {
      return `${l.name} has ${free} free ${free === 1 ? 'cell' : 'cells'}, not enough for ${names.length} boxes. Add fewer, or untick filling the free cells.`;
    }
    return '';
  });

  /** Things worth knowing that do not stop the adding: names already here, or twice in the list. */
  protected warnings = computed(() => {
    const here = new Set((this.location()?.slots ?? []).map((s) => s.name.trim().toLowerCase()));
    const seen = new Set<string>();
    const sameName = new Set<string>();
    const twice = new Set<string>();
    for (const name of this.names()) {
      const key = name.toLowerCase();
      if (here.has(key)) sameName.add(name);
      if (seen.has(key)) twice.add(name);
      seen.add(key);
    }
    const warnings = [];
    if (sameName.size) warnings.push(`Already here: ${[...sameName].join(', ')}. They would be added again.`);
    if (twice.size) warnings.push(`In the list twice: ${[...twice].join(', ')}.`);
    return warnings;
  });

  protected fillNumbered() {
    const lines = this.numbered();
    if (!lines.length) return;
    const text = this.text().replace(/\s+$/, '');
    this.text.set((text ? text + '\n' : '') + lines.join('\n') + '\n');
  }

  protected async add() {
    const l = this.location();
    const names = this.names();
    if (!l || !names.length || this.problem() || this.busy()) return;
    this.busy.set(true);
    this.done.set(null);
    try {
      const boxes = await this.api.invoke(addSeveralBoxes, {
        code: l.code,
        body: { names, fill_slots: this.fillSlots() },
      });
      this.error.set('');
      this.text.set('');
      this.done.set({
        text: boxes.length === 1 ? `Added ${boxes[0].name} to ${l.name}.` : `Added ${boxes.length} boxes to ${l.name}.`,
        codes: boxes.map((b) => b.code),
        // Each with the label it would print with: its location's default, or the nearest above.
        things: boxes.map((b) => ({ type: 'box' as const, code: b.code, template: null })),
      });
      this.added.emit(boxes);
    } catch (e) {
      this.error.set(errorText(e));
    } finally {
      this.busy.set(false);
    }
  }
}
