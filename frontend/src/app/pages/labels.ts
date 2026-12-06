import { Component, computed, effect, inject, input, signal, untracked, viewChild } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { labelsToPrint, listBoxes, listLocations } from '../api/functions';
import { BoxSummary, LabelToPrintOut, LocationOut } from '../api/models';
import { DatePipe } from '@angular/common';
import { BatchToggle } from '../components/batch-toggle';
import { LabelPrint, NoDefault, SuggestedTemplate } from '../components/label-print';
import { reasons } from '../components/label-status';
import { PrintBatch, onBatchPrinted, plural } from '../print-batch';
import { Session } from '../session';

/** Labels to print in one PDF: one PDF has one page size, so one template. */
interface PrintGroup {
  key: string;
  boxes: string[];
  locations: string[];
  suggested: SuggestedTemplate | null;
}

/** Said in a group of labels to reprint that were never printed and have no default. */
const NO_DEFAULT: NoDefault = { text: 'No default label set for these.' };

@Component({
  imports: [BatchToggle, DatePipe, LabelPrint, RouterLink],
  template: `
    <div class="title">
      <h1>Print labels</h1>
      @if (session.state()?.can_edit_label_templates) {
        <a routerLink="/labels/templates">Label designs</a>
      }
    </div>
    @if (batch.state()?.cleared; as c) {
      <p class="restore">
        <button class="link" (click)="batch.restore()" [disabled]="batch.busy()">Restore last print batch ({{ plural(c.labels, 'label') }})</button>
        <span class="muted">cleared {{ c.cleared_at | date: 'd MMM, HH:mm' }}@if (batch.count()) {; added to what is in the batch now}</span>
      </p>
    }

    @if (loaded()) {
      @if (outdated().length || never().length) {
        <div class="card stack">
          <h2>Needs reprinting</h2>
          @if (outdated().length) {
            <div class="row">
              <span class="grow muted">Changed since their labels were printed</span>
              <button class="link" (click)="toggleAll(needSel, outdatedCodes())">{{ allTicked(outdatedCodes()) ? 'Select none' : 'Select all' }}</button>
            </div>
            <ul class="plain">
              @for (t of outdated(); track key(t)) {
                <li>
                  <label class="grow need">
                    <input type="checkbox" [checked]="needSel().has(key(t))" (change)="toggle(needSel, key(t))" />
                    <span>
                      <a [routerLink]="[t.type === 'box' ? '/box' : '/location', t.code]">{{ t.name }}</a>
                      <span class="code">{{ t.code }}</span>
                      @if (t.location_path) { <span class="muted path">{{ t.location_path }}</span> }
                      <span class="why">{{ why(t) }}</span>
                    </span>
                  </label>
                  <app-batch-toggle [small]="true" [things]="[batchThing(t)]" />
                </li>
              }
            </ul>
          } @else {
            <p class="muted">No printed label is out of date.</p>
          }

          @if (never().length) {
            <details [open]="!outdated().length && never().length <= 8">
              <summary>Never printed ({{ never().length }})</summary>
              <div class="row">
                <span class="grow"></span>
                <button class="link" (click)="toggleAll(needSel, neverCodes())">{{ allTicked(neverCodes()) ? 'Select none' : 'Select all' }}</button>
              </div>
              <ul class="plain">
                @for (t of never(); track key(t)) {
                  <li>
                    <label class="grow need">
                      <input type="checkbox" [checked]="needSel().has(key(t))" (change)="toggle(needSel, key(t))" />
                      <span>
                        <a [routerLink]="[t.type === 'box' ? '/box' : '/location', t.code]">{{ t.name }}</a>
                        <span class="code">{{ t.code }}</span>
                        @if (t.location_path) { <span class="muted path">{{ t.location_path }}</span> }
                      </span>
                    </label>
                    <app-batch-toggle [small]="true" [things]="[batchThing(t)]" />
                  </li>
                }
              </ul>
            </details>
          }

          @if (groups().length > 1) {
            <p class="muted">
              One PDF has one label size, so the selection is split by template: each label is printed with the template
              it was last printed with, or else its default.
            </p>
          }
          @for (g of groups(); track g.key) {
            <div class="group">
              <span class="muted">{{ g.boxes.length + g.locations.length }} selected</span>
              <app-label-print [boxes]="g.boxes" [locations]="g.locations" [suggested]="g.suggested" [noDefault]="noDefaultGroup" [collapsedPreview]="true" (printed)="loadNeeds()" />
            </div>
          }
        </div>
      } @else {
        <p class="muted">All labels are up to date.</p>
      }
    }

    <div class="card stack">
      <app-label-print #main [boxes]="boxCodes()" [locations]="locationCodes()" [suggested]="suggested()" [noDefault]="noDefault()" />
      <span class="muted">{{ count() }} selected · {{ pages() }} {{ pages() === 1 ? 'page' : 'pages' }}</span>
    </div>

    <div class="card">
      <div class="row">
        <h2 class="grow">Boxes</h2>
        <button class="link" (click)="toggleAll(boxSel, allBoxCodes())">{{ boxSel().size && boxSel().size === boxes().length ? 'Select none' : 'Select all' }}</button>
      </div>
      <ul class="plain">
        @for (box of boxes(); track box.code) {
          <li>
            <label class="grow">
              <input type="checkbox" [checked]="boxSel().has(box.code)" (change)="toggle(boxSel, box.code)" />
              {{ box.name }} <span class="code">{{ box.code }}</span>
              <span class="muted">{{ box.location_path }}</span>
            </label>
          </li>
        } @empty {
          <li class="muted">No boxes yet.</li>
        }
      </ul>
    </div>

    <div class="card">
      <div class="row">
        <h2 class="grow">Locations</h2>
        <button class="link" (click)="toggleAll(locSel, allLocationCodes())">{{ locSel().size && locSel().size === locations().length ? 'Select none' : 'Select all' }}</button>
      </div>
      <ul class="plain">
        @for (l of locations(); track l.code) {
          <li>
            <label class="grow">
              <input type="checkbox" [checked]="locSel().has(l.code)" (change)="toggle(locSel, l.code)" />
              {{ l.path }} <span class="code">{{ l.code }}</span>
            </label>
          </li>
        } @empty {
          <li class="muted">No locations yet.</li>
        }
      </ul>
    </div>
  `,
  styles: `
    .title { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
    h2 { margin: 0; }
    details > summary { cursor: pointer; padding: 6px 0; }
    .need { display: flex; gap: 8px; align-items: flex-start; }
    .need input { margin-top: 4px; flex: none; }
    .need > span { min-width: 0; overflow-wrap: anywhere; }
    .need .code { margin-left: 6px; }
    .path { display: block; }
    .why { display: block; color: var(--warn); font-size: .9rem; }
    .restore { margin: -4px 0 8px; display: flex; flex-wrap: wrap; gap: 0 8px; align-items: baseline; }
    .restore .link { padding: 4px 0; color: var(--accent); font-weight: 600; }
    .group { display: grid; gap: 4px; padding-top: 10px; border-top: 1px solid var(--line); }
  `,
})
export class LabelsPage {
  private api = inject(Api);
  protected session = inject(Session);
  protected batch = inject(PrintBatch);
  protected plural = plural;
  private printer = viewChild.required<LabelPrint>('main');
  /** Boxes to start with ticked, from the `boxes` query parameter: codes separated by commas, e.g. after adding several. */
  readonly preselect = input<string | undefined>(undefined, { alias: 'boxes' });
  protected boxes = signal<BoxSummary[]>([]);
  protected locations = signal<LocationOut[]>([]);
  protected boxSel = signal(new Set<string>());
  protected locSel = signal(new Set<string>());
  protected allBoxCodes = computed(() => this.boxes().map((b) => b.code));
  protected allLocationCodes = computed(() => this.locations().map((l) => l.code));
  // Printed in list order, whatever order they were ticked in.
  protected boxCodes = computed(() => this.allBoxCodes().filter((c) => this.boxSel().has(c)));
  protected locationCodes = computed(() => this.allLocationCodes().filter((c) => this.locSel().has(c)));
  protected count = computed(() => this.boxSel().size + this.locSel().size);
  protected pages = computed(() => Math.ceil(this.count() / this.printer().perPage()));

  protected noDefaultGroup = NO_DEFAULT;
  private byId = computed(() => new Map(this.locations().map((l) => [l.id, l])));
  /** Where each selected label's thing is: a box's location, a location's parent (null for none). */
  private places = computed(() => [
    ...this.boxes().filter((b) => this.boxSel().has(b.code)).map((b) => b.location_id),
    ...this.locations().filter((l) => this.locSel().has(l.code)).map((l) => l.parent_id),
  ]);
  /** For each selected label, the location setting its default: where it is, or the nearest above; null for none. */
  private sources = computed(() => {
    const byId = this.byId();
    return this.places().map((id) => {
      const seen = new Set<number>();
      let l = id === null ? undefined : byId.get(id);
      while (l && !seen.has(l.id)) {
        if (l.default_label_template) return l;
        seen.add(l.id);
        l = l.parent_id === null ? undefined : byId.get(l.parent_id);
      }
      return null;
    });
  });

  /** The default template of everything selected, when they all have the same one. */
  protected suggested = computed<SuggestedTemplate | null>(() => {
    const sources = this.sources();
    const first = sources[0];
    if (!first || sources.some((s) => s?.default_label_template !== first.default_label_template)) return null;
    const names = new Set(sources.map((s) => s!.name));
    return { template: first.default_label_template!, location_name: names.size === 1 ? first.name : 'everything selected' };
  });

  /** Why nothing is preselected for what is selected, when something is. */
  protected noDefault = computed<NoDefault | null>(() => {
    const sources = this.sources();
    if (!sources.length || this.suggested()) return null;
    if (sources.some((s) => s)) return { text: 'The selected labels have different default labels.' };
    const places = new Set(this.places());
    const only = places.size === 1 ? [...places][0] : null;
    const place = only === null ? undefined : this.byId().get(only);
    if (place) return { text: 'No default label set for', location: { name: place.name, code: place.code } };
    // Boxes in no location, rooms (their own label), or several places.
    return { text: places.size === 1 ? 'No default label: not inside a location.' : 'No default label set for where these are.' };
  });

  // Needs reprinting: outdated labels first, then those never printed; ticked by "type:code".
  protected needs = signal<LabelToPrintOut[]>([]);
  protected loaded = signal(false);
  protected needSel = signal(new Set<string>());
  protected outdated = computed(() => this.needs().filter((t) => t.state === 'outdated'));
  protected never = computed(() => this.needs().filter((t) => t.state === 'never'));
  protected outdatedCodes = computed(() => this.outdated().map((t) => this.key(t)));
  protected neverCodes = computed(() => this.never().map((t) => this.key(t)));

  /**
   * The ticked labels, split by the template each is printed with: the one it was last printed
   * with, else its default, else whichever is picked for the rest.
   */
  protected groups = computed<PrintGroup[]>(() => {
    const groups = new Map<string, PrintGroup>();
    for (const t of this.needs()) {
      if (!this.needSel().has(this.key(t))) continue;
      const slug = t.template ?? t.default_template;
      const key = slug ?? '';
      let g = groups.get(key);
      if (!g) {
        const suggested: SuggestedTemplate | null = !slug
          ? null
          : { template: slug, location_name: '', note: t.template ? 'Last printed with' : 'Default' };
        g = { key, boxes: [], locations: [], suggested };
        groups.set(key, g);
      }
      (t.type === 'box' ? g.boxes : g.locations).push(t.code);
      // Mixed reasons within a group: say what they have in common.
      if (g.suggested && g.suggested.note !== (t.template ? 'Last printed with' : 'Default')) {
        g.suggested = { ...g.suggested, note: 'Last printed with, or default' };
      }
    }
    return [...groups.values()];
  });

  constructor() {
    effect(() => {
      const codes = (this.preselect() ?? '').split(',').map((c) => c.trim().toUpperCase()).filter((c) => c);
      if (codes.length) untracked(() => this.boxSel.set(new Set(codes)));
    });
    this.api.invoke(listBoxes).then((b) => this.boxes.set(b));
    this.api.invoke(listLocations).then((l) => this.locations.set(l));
    this.loadNeeds();
    onBatchPrinted(() => this.loadNeeds()); // printing the batch changes what needs printing
  }

  /** A label to reprint, for the print batch: with the template it was last printed with, else its default. */
  protected batchThing(t: LabelToPrintOut) {
    return { type: t.type, code: t.code, template: t.template ?? t.default_template ?? null };
  }

  protected key(t: LabelToPrintOut): string {
    return `${t.type}:${t.code}`;
  }

  protected why(t: LabelToPrintOut): string {
    const all = reasons(t);
    return all.length ? all.join('; ') : 'Template changed since printing';
  }

  protected allTicked(keys: string[]): boolean {
    return keys.length > 0 && keys.every((k) => this.needSel().has(k));
  }

  /** Loads what needs printing; outdated labels start ticked, those never printed do not. */
  loadNeeds() {
    this.api.invoke(labelsToPrint).then((needs) => {
      const known = new Set(this.needs().map((t) => this.key(t)));
      const ticked = this.needSel();
      // Keep choices made by hand for what is still listed; tick anything newly out of date.
      const next = new Set(
        needs.filter((t) => (known.has(this.key(t)) ? ticked.has(this.key(t)) : t.state === 'outdated')).map((t) => this.key(t)),
      );
      this.needs.set(needs);
      this.needSel.set(next);
      this.loaded.set(true);
    });
  }

  toggle(selection: typeof this.boxSel, code: string) {
    const next = new Set(selection());
    if (!next.delete(code)) next.add(code);
    selection.set(next);
  }

  toggleAll(selection: typeof this.boxSel, all: string[]) {
    // Only within `all`, so ticking one list leaves the other as it is.
    const next = new Set(selection());
    const every = all.every((c) => next.has(c));
    for (const c of all) every ? next.delete(c) : next.add(c);
    selection.set(next);
  }
}
