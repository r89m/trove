import { Component, computed, inject, input, linkedSignal, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api/api';
import { addNumberedLocations } from '../api/functions';
import { Kind, LocationDetail } from '../api/models';
import { KIND } from '../api/models/kind-array';
import { BatchThing } from '../print-batch';
import { errorText } from '../session';
import { BatchToggle } from './batch-toggle';

/** As many as the server adds in one go. */
const MAX_COUNT = 50;
/** Quick picks for the name, with the kind each sets. */
const PICKS: { stem: string; kind: Kind }[] = [
  { stem: 'Shelf', kind: 'shelf' },
  { stem: 'Drawer', kind: 'drawer' },
];
/** How many names the preview lists before shortening to "first … last". */
const PREVIEW_ALL = 6;

/** One location to be added, as the preview shows it. */
interface Planned {
  name: string;
  number: number;
  /** Its slot as shown: the cell in a grid, otherwise the number; null when not placed. */
  slot: string | null;
}

/**
 * "Add shelves or drawers" on a location's page: several child locations at once, named with a stem
 * and a number ("Shelf 1" … "Shelf 5"), each optionally in the slot of its number. Numbering carries
 * on after the ones already here with the same name. Emits `added` once they exist.
 */
@Component({
  selector: 'app-add-numbered',
  imports: [BatchToggle, FormsModule],
  template: `
    <details class="card" [open]="open()" (toggle)="open.set($any($event.target).open)">
      <summary><h2>Add shelves or drawers</h2></summary>
      <form class="stack" (ngSubmit)="add()">
        <p class="muted">Several at once, named and numbered. Each is a location of its own, like one added by hand.</p>
        <div class="row">
          @for (p of picks; track p.stem) {
            <button type="button" [class.chosen]="stem().trim() === p.stem" (click)="pick(p.stem, p.kind)">{{ p.stem }}</button>
          }
          <input class="grow" name="stem" aria-label="Name before the number" placeholder="Or another name, e.g. Cubby"
            [ngModel]="stem()" (ngModelChange)="typed($event)" />
        </div>
        <div class="row">
          <label class="num">How many <input name="count" aria-label="How many" type="number" min="1" [max]="maxCount" inputmode="numeric"
            [ngModel]="count()" (ngModelChange)="count.set($event)" /></label>
          <label class="num">Starting at <input name="start" aria-label="Starting at" type="number" min="1" inputmode="numeric"
            [ngModel]="start()" (ngModelChange)="start.set($event)" /></label>
          <select class="grow" name="kind" aria-label="Kind" [ngModel]="kind()" (ngModelChange)="kind.set($event)">
            @for (k of kinds; track k) {
              <option [value]="k">{{ k[0].toUpperCase() + k.slice(1) }}</option>
            }
          </select>
        </div>
        <label class="check">
          <input type="checkbox" name="numberSlots" [ngModel]="numberSlots()" (ngModelChange)="numberSlots.set($event)" />
          @if (location().grid_columns) {
            Put each in the cell of its number (1 is A1, then along the rows)
          } @else {
            Put each in the slot of its number
          }
        </label>

        @if (planned().length) {
          <p class="preview">
            @for (p of shown(); track $index) {
              @if (p) {
                <span class="name">{{ p.name }}@if (p.slot) { <span class="muted"> · {{ location().grid_columns ? 'cell' : 'slot' }} {{ p.slot }}</span> }</span>
              } @else {
                <span class="muted">…</span>
              }
            }
          </p>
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
        @if (done()) {
          <p class="done">
            <span class="muted">{{ done() }}</span>
            @if (made().length) {
              <app-batch-toggle [things]="made()" />
            }
          </p>
        }
        <div><button class="primary" [disabled]="busy() || !!problem()">Add {{ validCount() ? planned().length : '' }}</button></div>
      </form>
    </details>
  `,
  styles: `
    summary { cursor: pointer; }
    summary h2 { display: inline; margin: 0; }
    details[open] summary { margin-bottom: 10px; }
    .chosen { border-color: var(--accent); color: var(--accent); font-weight: 600; }
    .num { display: flex; gap: 6px; align-items: center; white-space: nowrap; }
    .num input { width: 5em; }
    .check { display: flex; gap: 8px; align-items: center; }
    .preview { margin: 0; display: flex; flex-wrap: wrap; gap: 4px 14px; }
    .name { white-space: nowrap; }
    .warn { margin: 0; color: var(--warn); }
    .done { margin: 0; display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: center; }
  `,
})
export class AddNumbered {
  private api = inject(Api);
  readonly location = input.required<LocationDetail>();
  readonly added = output();
  protected readonly picks = PICKS;
  protected readonly kinds = KIND;
  protected readonly maxCount = MAX_COUNT;

  protected open = signal(false);
  protected stem = signal('Shelf');
  protected kind = signal<Kind>('shelf');
  protected count = signal<number | null>(5);
  protected numberSlots = signal(true);
  protected busy = signal(false);
  protected error = signal('');
  protected done = signal('');
  /** What was just added, for "Add to print batch", each with the label it would print with. */
  protected made = signal<BatchThing[]>([]);

  /** The stem as it will be saved: trimmed, with single spaces. */
  private cleanStem = computed(() => this.stem().trim().replace(/\s+/g, ' '));

  /** One past the highest number already used here with this stem ("Shelf 3" → 4), else 1. */
  protected next = computed(() => {
    const stem = this.cleanStem().toLowerCase();
    let highest = 0;
    for (const s of this.location().slots) {
      if (s.type !== 'location') continue;
      const match = s.name.trim().replace(/\s+/g, ' ').toLowerCase().match(/^(.*) (\d+)$/);
      if (match && match[1] === stem) highest = Math.max(highest, Number(match[2]));
    }
    return highest + 1;
  });
  /** Follows `next` (a new stem, or after adding) until changed by hand. */
  protected start = linkedSignal<number | null>(() => this.next());

  protected validCount = computed(() => {
    const n = this.count();
    return n !== null && Number.isInteger(n) && n >= 1 && n <= MAX_COUNT;
  });

  protected planned = computed<Planned[]>(() => {
    const stem = this.cleanStem();
    const start = this.start();
    if (!stem || !this.validCount() || start === null || !Number.isInteger(start) || start < 1) return [];
    const cells = this.location().cells;
    return Array.from({ length: this.count()! }, (_, i) => {
      const number = start + i;
      const slot = !this.numberSlots()
        ? null
        : this.location().grid_columns
          ? (cells.find((c) => c.position === number)?.grid_ref ?? null)
          : String(number);
      return { name: `${stem} ${number}`, number, slot };
    });
  });

  /** The preview: all of them, or the first few, a gap (null) and the last. */
  protected shown = computed<(Planned | null)[]>(() => {
    const all = this.planned();
    return all.length <= PREVIEW_ALL ? all : [...all.slice(0, 3), null, all[all.length - 1]];
  });

  /** Why nothing can be added yet. */
  protected problem = computed(() => {
    if (!this.cleanStem()) return 'Give them a name, e.g. Shelf.';
    if (!this.validCount()) return `Add between 1 and ${MAX_COUNT} at a time.`;
    const start = this.start();
    if (start === null || !Number.isInteger(start) || start < 1) return 'Start at 1 or higher.';
    const l = this.location();
    const last = this.planned().at(-1);
    if (this.numberSlots() && l.grid_columns && last && last.number > l.cells.length) {
      return `${l.name} has ${l.cells.length} cells, so there is no cell for ${last.name}. Add fewer, or leave them out of the grid.`;
    }
    return '';
  });

  /** Things worth knowing that do not stop the adding: names or slots already in use here. */
  protected warnings = computed(() => {
    const slots = this.location().slots;
    const planned = this.planned();
    const names = new Set(slots.map((s) => s.name.trim().toLowerCase()));
    const sameName = planned.filter((p) => names.has(p.name.toLowerCase())).map((p) => p.name);
    const taken = planned
      .filter((p) => p.slot !== null && slots.some((s) => s.position === p.number))
      .map((p) => p.slot!);
    const warnings = [];
    if (sameName.length) warnings.push(`Already here: ${sameName.join(', ')}. They would be added again.`);
    if (taken.length) {
      const what = this.location().grid_columns ? (taken.length === 1 ? 'Cell' : 'Cells') : taken.length === 1 ? 'Slot' : 'Slots';
      warnings.push(`${what} ${taken.join(', ')} already ${taken.length === 1 ? 'holds' : 'hold'} something; they would share it.`);
    }
    return warnings;
  });

  protected pick(stem: string, kind: Kind) {
    this.stem.set(stem);
    this.kind.set(kind);
  }

  /** Typing "shelf" or "drawer" picks its kind too; anything else leaves the kind as chosen. */
  protected typed(value: string) {
    this.stem.set(value);
    const pick = PICKS.find((p) => p.stem.toLowerCase() === value.trim().toLowerCase());
    if (pick) this.kind.set(pick.kind);
  }

  protected async add() {
    const planned = this.planned();
    if (this.problem() || !planned.length || this.busy()) return;
    this.busy.set(true);
    this.done.set('');
    this.made.set([]);
    try {
      const created = await this.api.invoke(addNumberedLocations, {
        code: this.location().code,
        body: {
          stem: this.cleanStem(), count: planned.length, start: planned[0].number,
          kind: this.kind(), number_slots: this.numberSlots(),
        },
      });
      this.error.set('');
      const first = planned[0].name, last = planned[planned.length - 1].name;
      this.done.set(planned.length === 1 ? `Added ${first}.` : `Added ${first} to ${last}.`);
      this.made.set(created.map((l) => ({ type: 'location' as const, code: l.code, template: null })));
      this.added.emit();
    } catch (e) {
      this.error.set(errorText(e));
    } finally {
      this.busy.set(false);
    }
  }
}
