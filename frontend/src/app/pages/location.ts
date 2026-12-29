import { Component, computed, effect, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import {
  getLocation, listBoxes, listLabelTemplates, listLocations, setSlotPositions, updateLocation,
} from '../api/functions';
import { BoxSummary, LabelTemplateOut, LocationDetail, LocationIn, LocationOut, SlotOut } from '../api/models';
import { AddBoxes } from '../components/add-boxes';
import { AddLocation } from '../components/add-location';
import { AddNumbered } from '../components/add-numbered';
import { BoxCard } from '../components/box-card';
import { ContentsCard } from '../components/contents-card';
import { LabelPrint, NoDefault } from '../components/label-print';
import { LabelStatusDetail, LabelStatusLine } from '../components/label-status';
import { PhotoGallery } from '../components/photo-gallery';
import { PhotoUpload } from '../components/photo-upload';
import { PageTabs, PageTab, tabFor } from '../components/page-tabs';
import { PhotosPanel } from '../components/photos-panel';
import { ScanInto } from '../components/scan-into';
import { Placement, SlotGrid, savePlacements } from '../components/slot-grid';
import { onBatchPrinted } from '../print-batch';
import { errorText } from '../session';

/** The page's tabs, by the value of the `tab` query parameter; Overview has none. */
const TABS = [
  { id: 'overview', name: 'Overview', param: null },
  { id: 'photos', name: 'Photos', param: 'photos' },
  { id: 'settings', name: 'Settings', param: 'settings' },
] as const satisfies readonly PageTab[];
type Tab = (typeof TABS)[number]['id'];
/** Old addresses still in use, e.g. bookmarks: the labels now live in Settings. */
const RENAMED = new Map<string, Tab>([['labels', 'settings']]);

/** Everything in one location, reached by its permanent link. */
@Component({
  imports: [FormsModule, RouterLink, AddBoxes, AddLocation, AddNumbered, BoxCard, ContentsCard, LabelPrint, LabelStatusDetail, LabelStatusLine, PageTabs, PhotoGallery, PhotoUpload, PhotosPanel, ScanInto, SlotGrid],
  template: `
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    @if (location(); as l) {
      <h1>{{ l.name }} <span class="code">{{ l.code }}</span></h1>
      <p class="muted">
        @if (parent(); as p) {
          Inside <a [routerLink]="['/location', p.code]">{{ p.path }}</a>
          @if (l.position !== null) { (slot {{ l.grid_ref ?? l.position }}) } ·
        }
        {{ l.kind }}
      </p>
      <app-label-status-line [status]="l.label_status" />

      <app-page-tabs label="Sections of this location" [tabs]="tabs" [current]="current()" [counts]="{ photos: l.photos.length }" />

      @switch (current()) {
        @case ('overview') {
          <app-scan-into [location]="l" [locations]="all()" (closed)="refresh()" />

          @if (l.photos.length) {
            <app-photo-gallery [photos]="l.photos" />
          } @else {
            <app-photo-upload class="first" look="prompt" [owner]="owner()" (changed)="reload()" />
          }

          @if (l.grid_columns) {
            <div class="card">
              <h2>Inside here, by cell</h2>
              <app-slot-grid [location]="l" (place)="place($event)" (changed)="reload()" />
            </div>
          } @else if (l.slots.length) {
            <div class="card">
              <h2>Inside here, in order</h2>
              <p class="muted">Number each drawer, shelf or box by where it sits, e.g. 1 at the top. The number is printed on its label.</p>
              <ul class="plain">
                @for (s of l.slots; track s.type + s.code) {
                  <li>
                    <input class="pos" type="number" min="1" inputmode="numeric" placeholder="–"
                      [attr.aria-label]="'Slot for ' + s.name" [value]="s.position ?? ''" (change)="setPosition(s, $event)" />
                    <a class="slot" [routerLink]="[s.type === 'box' ? '/box' : '/location', s.code]">
                      @if (s.cover_photo_url) {
                        <img [src]="s.cover_photo_url" alt="" loading="lazy" />
                      } @else {
                        <div class="nophoto">No photo</div>
                      }
                      <div class="info">
                        <strong>{{ s.name }}</strong><span class="muted kind">{{ s.type === 'box' ? 'box' : s.kind }}</span>
                        <div class="muted">
                          @if (s.item_count) {
                            {{ s.item_names.join(', ') }}
                            @if (s.item_count > s.item_names.length) { +{{ s.item_count - s.item_names.length }} more }
                          } @else {
                            No contents listed
                          }
                        </div>
                        @if (s.box_count) {
                          <div class="muted">{{ s.box_count }} {{ s.box_count === 1 ? 'box' : 'boxes' }} inside</div>
                        }
                      </div>
                    </a>
                  </li>
                }
              </ul>
            </div>
          }

          <app-add-boxes [location]="l" (added)="refresh()" />
          <app-add-location [location]="l" (added)="refresh()" />
          <app-add-numbered [location]="l" (added)="refresh()" />

          <app-contents-card [owner]="owner()" [items]="l.items" (changed)="reload()" />

          @if (deeperBoxes().length) {
            <h2>Boxes further in</h2>
            @for (box of deeperBoxes(); track box.code) {
              <app-box-card [box]="box" />
            }
          }
        }

        @case ('photos') {
          <app-photos-panel [owner]="owner()" [photos]="l.photos" (changed)="reload()" />
        }

        @case ('settings') {
          <form class="card stack" (ngSubmit)="saveLayout(l)">
            <h2>Layout</h2>
            <p class="muted">
              Give a drawer unit a grid to lay out what is inside by column (A, B, C… from the left) and row
              (1, 2, 3… from the top). Leave it empty for a numbered list.
            </p>
            <div class="row">
              <label class="size">Columns <input name="columns" type="number" min="1" max="26" inputmode="numeric" placeholder="–" [(ngModel)]="columns" /></label>
              <span class="muted">×</span>
              <label class="size">Rows <input name="rows" type="number" min="1" max="50" inputmode="numeric" placeholder="–" [(ngModel)]="rows" /></label>
            </div>
            @if (siblings().length) {
              <label class="stack">
                <span class="muted">Directly behind this, e.g. the back row of a unit two drawers deep. Front labels name what is behind them.</span>
                <select name="behind" [(ngModel)]="behindId">
                  <option [ngValue]="null">Nothing behind</option>
                  @for (s of siblings(); track s.id) {
                    <option [ngValue]="s.id">{{ s.name }}</option>
                  }
                </select>
              </label>
            }
            @if (layoutError()) {
              <p class="error">{{ layoutError() }}</p>
            }
            <div><button [disabled]="!layoutChanged(l)">Save layout</button></div>
          </form>

          <div class="card stack">
            <h2>Label</h2>
            <p class="muted">Stick it on the shelf or unit; scanning it opens this page.</p>
            <app-label-status-detail [status]="l.label_status" />
            <app-label-print [locations]="[l.code]" [suggested]="l.label_default" [noDefault]="ownNoDefault()" (printed)="reload()" />
          </div>

          @if (l.slots.length) {
            <div class="card stack">
              <h2>Print labels for everything here</h2>
              <app-label-print [boxes]="slotBoxCodes()" [locations]="slotLocationCodes()" [suggested]="l.contents_label_default" [noDefault]="contentsNoDefault()" (printed)="reload()" />
            </div>
          }

          <form class="card stack" (ngSubmit)="saveTemplate(l)">
            <h2>Default label for things inside</h2>
            <label class="stack">
              <span class="muted">Default label for boxes in here, and in the drawers or shelves inside it. Each can still pick another when printing.</span>
              <select name="defaultTemplate" [(ngModel)]="defaultTemplate">
                <option [ngValue]="null">
                  @if (l.label_default; as d) { Inherit: {{ d.template_name }} } @else { Inherit (nothing set above) }
                </option>
                @for (t of templates(); track t.slug) {
                  <option [ngValue]="t.slug">{{ t.name }}</option>
                }
              </select>
            </label>
            <!-- l.label_default is what the locations above give: what Inherit means here. -->
            @if (l.label_default; as d) {
              <p class="muted">
                @if (defaultTemplate === null) { Inherited from } @else { Instead of {{ d.template_name }}, from }
                <a [routerLink]="['/location', d.location_code]" [queryParams]="{ tab: 'settings' }">{{ d.location_name }}</a>.
              </p>
            } @else if (defaultTemplate === null) {
              <p class="muted">
                @if (parent()) { No location above this one sets a default, so there is none. }
                @else { This is a top-level location, so there is nothing to inherit: no default. }
              </p>
            }
            @if (templateError()) {
              <p class="error">{{ templateError() }}</p>
            }
            <div><button [disabled]="defaultTemplate === l.default_label_template">Save default label</button></div>
          </form>
        }
      }
    }
  `,
  styles: `
    .first { margin: 12px 0; }
    .pos { width: 4.2em; flex: none; padding: 8px 6px; text-align: center; }
    .slot { flex: 1; min-width: 0; display: flex; gap: 10px; align-items: center; text-decoration: none; color: inherit; }
    .slot img, .nophoto { width: 56px; height: 56px; border-radius: 8px; object-fit: cover; flex: none; }
    .nophoto { background: var(--bg); color: var(--muted); font-size: .7rem; display: grid; place-items: center; text-align: center; }
    .info { min-width: 0; overflow-wrap: anywhere; }
    .kind { margin-left: 6px; }
    .size { display: flex; gap: 6px; align-items: center; }
    .size input { width: 4.5em; }
  `,
})
export class LocationPage {
  private api = inject(Api);
  readonly code = input.required<string>();
  /** The `tab` query parameter; anything unknown shows Overview, the old `labels` Settings. */
  readonly tab = input<string>();
  protected tabs = TABS;
  protected current = computed<Tab>(() => tabFor(TABS, this.tab(), RENAMED));
  protected location = signal<LocationDetail | null>(null);
  protected boxes = signal<BoxSummary[]>([]);
  protected all = signal<LocationOut[]>([]);
  protected templates = signal<LabelTemplateOut[]>([]);
  protected error = signal('');
  protected layoutError = signal('');
  protected templateError = signal('');
  protected parent = computed(() => this.all().find((l) => l.id === this.location()?.parent_id));
  /**
   * Why nothing is preselected for this location's own label: its default comes from where it is
   * (a location's own default is for what is inside it), and nothing there sets one.
   */
  protected ownNoDefault = computed<NoDefault | null>(() => {
    const l = this.location();
    if (!l || l.label_default) return null;
    const p = this.parent();
    return p ? { text: 'No default label set for', location: { name: p.name, code: p.code } } : null;
  });
  /** Why nothing is preselected for the labels of everything here: neither here nor above sets a default. */
  protected contentsNoDefault = computed<NoDefault | null>(() => {
    const l = this.location();
    // This page's own setting is just below, so no link.
    return l && !l.contents_label_default ? { text: 'No default label set for things in here: choose one below.' } : null;
  });
  protected siblings = computed(() =>
    this.all().filter((l) => l.parent_id === this.location()?.parent_id && l.id !== this.location()?.id),
  );
  // The layout form and the default label (both in Settings): each reset from the location when it
  // loads and after its own save, so an edit left unsaved in one survives saving the other.
  protected columns: number | null = null;
  protected rows: number | null = null;
  protected behindId: number | null = null;
  protected defaultTemplate: string | null = null;
  protected owner = computed(() => ({ type: 'location' as const, code: this.code() }));
  // Boxes directly here are already in the slot list above.
  protected deeperBoxes = computed(() => this.boxes().filter((b) => b.location_id !== this.location()?.id));

  constructor() {
    onBatchPrinted(() => this.reload());
    this.api.invoke(listLocations).then((l) => this.all.set(l));
    this.api.invoke(listLabelTemplates).then((t) => this.templates.set(t));
    effect(async () => {
      const code = this.code();
      try {
        const location = await this.api.invoke(getLocation, { code });
        const boxes = await this.api.invoke(listBoxes, { location_id: location.id });
        this.location.set(location);
        this.resetLayout(location);
        this.defaultTemplate = location.default_label_template;
        this.layoutError.set('');
        this.templateError.set('');
        this.boxes.set(boxes);
        this.error.set('');
      } catch (e) {
        this.location.set(null);
        this.error.set(errorText(e));
      }
    });
  }

  private async run(action: () => Promise<unknown>) {
    try {
      await action();
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  protected slotBoxCodes = computed(() => this.slotCodes('box'));
  protected slotLocationCodes = computed(() => this.slotCodes('location'));

  private slotCodes(type: SlotOut['type']): string[] {
    return (this.location()?.slots ?? []).filter((s) => s.type === type).map((s) => s.code);
  }

  private resetLayout(location: LocationDetail) {
    this.columns = location.grid_columns;
    this.rows = location.grid_rows;
    this.behindId = location.behind_id;
  }

  /** Fetches the location, the boxes inside it and the list of locations again, e.g. after scanning boxes in. */
  refresh() {
    this.api.invoke(listLocations).then((l) => this.all.set(l));
    return this.run(async () => {
      const location = await this.api.invoke(getLocation, { code: this.code() });
      this.boxes.set(await this.api.invoke(listBoxes, { location_id: location.id }));
      this.location.set(location);
    });
  }

  /** Fetches the location again; the forms keep what is typed in them. */
  reload() {
    return this.run(async () => this.location.set(await this.api.invoke(getLocation, { code: this.code() })));
  }

  protected layoutChanged(l: LocationDetail) {
    return this.columns !== l.grid_columns || this.rows !== l.grid_rows || this.behindId !== l.behind_id;
  }

  /** Every setting as stored: the update replaces them all, so each form sends the others unchanged. */
  private stored(l: LocationDetail): LocationIn {
    return {
      name: l.name, kind: l.kind, parent_id: l.parent_id, position: l.position,
      grid_columns: l.grid_columns, grid_rows: l.grid_rows, behind_id: l.behind_id,
      default_label_template: l.default_label_template,
    };
  }

  async saveLayout(l: LocationDetail) {
    const body = { ...this.stored(l), grid_columns: this.columns, grid_rows: this.rows, behind_id: this.behindId };
    try {
      await this.api.invoke(updateLocation, { location_id: l.id, body });
      this.layoutError.set('');
    } catch (e) {
      // Shown by the form, since a refused resize says what is in the way.
      this.layoutError.set(errorText(e));
    }
    await this.reload();
    const saved = this.location();
    if (saved) this.resetLayout(saved);
  }

  async saveTemplate(l: LocationDetail) {
    const body = { ...this.stored(l), default_label_template: this.defaultTemplate };
    try {
      await this.api.invoke(updateLocation, { location_id: l.id, body });
      this.templateError.set('');
    } catch (e) {
      this.templateError.set(errorText(e));
    }
    await this.reload();
    this.defaultTemplate = this.location()?.default_label_template ?? null;
  }

  place(placements: Placement[]) {
    this.run(async () => {
      this.location.set(await savePlacements(this.api, this.code(), placements));
    });
  }

  setPosition(slot: SlotOut, event: Event) {
    const input = event.target as HTMLInputElement;
    const position = input.value === '' ? null : Number(input.value);
    this.run(async () => {
      try {
        const body = [{ type: slot.type, code: slot.code, position }];
        this.location.set(await this.api.invoke(setSlotPositions, { code: this.code(), body }));
      } finally {
        // The list re-sorts on success; on failure, show the stored value again.
        input.value = String(this.location()?.slots.find((s) => s.code === slot.code)?.position ?? '');
      }
    });
  }
}
