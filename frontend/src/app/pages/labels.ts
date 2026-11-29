import { Component, computed, inject, signal, viewChild } from '@angular/core';
import { Api } from '../api/api';
import { listBoxes, listLocations } from '../api/functions';
import { BoxSummary, LocationOut } from '../api/models';
import { LabelPrint, SuggestedTemplate } from '../components/label-print';

@Component({
  imports: [LabelPrint],
  template: `
    <h1>Print labels</h1>
    <div class="card stack">
      <app-label-print [boxes]="boxCodes()" [locations]="locationCodes()" [suggested]="suggested()" />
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
  styles: `h2 { margin: 0; }`,
})
export class LabelsPage {
  private api = inject(Api);
  private printer = viewChild.required(LabelPrint);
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

  /** The default template of everything selected, when they all have the same one. */
  protected suggested = computed<SuggestedTemplate | null>(() => {
    const byId = new Map(this.locations().map((l) => [l.id, l]));
    // The location setting the default for things directly inside `id`: it, or the nearest above.
    const from = (id: number | null): LocationOut | null => {
      const seen = new Set<number>();
      let l = id === null ? undefined : byId.get(id);
      while (l && !seen.has(l.id)) {
        if (l.default_label_template) return l;
        seen.add(l.id);
        l = l.parent_id === null ? undefined : byId.get(l.parent_id);
      }
      return null;
    };
    const sources = [
      ...this.boxes().filter((b) => this.boxSel().has(b.code)).map((b) => from(b.location_id)),
      ...this.locations().filter((l) => this.locSel().has(l.code)).map((l) => from(l.parent_id)),
    ];
    const first = sources[0];
    if (!first || sources.some((s) => s?.default_label_template !== first.default_label_template)) return null;
    const names = new Set(sources.map((s) => s!.name));
    return { template: first.default_label_template!, location_name: names.size === 1 ? first.name : 'everything selected' };
  });

  constructor() {
    this.api.invoke(listBoxes).then((b) => this.boxes.set(b));
    this.api.invoke(listLocations).then((l) => this.locations.set(l));
  }

  toggle(selection: typeof this.boxSel, code: string) {
    const next = new Set(selection());
    if (!next.delete(code)) next.add(code);
    selection.set(next);
  }

  toggleAll(selection: typeof this.boxSel, all: string[]) {
    selection.set(new Set(selection().size === all.length ? [] : all));
  }
}
