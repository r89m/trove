import { Component, computed, effect, inject, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { getLocation, listBoxes, listLocations, setSlotPositions } from '../api/functions';
import { BoxSummary, LocationDetail, LocationOut, SlotOut } from '../api/models';
import { BoxCard } from '../components/box-card';
import { ContentsCard } from '../components/contents-card';
import { LabelPrint } from '../components/label-print';
import { PhotosCard } from '../components/photos-card';
import { errorText } from '../session';

/** Everything in one location, reached by its permanent link. */
@Component({
  imports: [RouterLink, BoxCard, ContentsCard, LabelPrint, PhotosCard],
  template: `
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    @if (location(); as l) {
      <h1>{{ l.name }} <span class="code">{{ l.code }}</span></h1>
      <p class="muted">
        @if (parent(); as p) {
          Inside <a [routerLink]="['/location', p.code]">{{ p.path }}</a>
          @if (l.position !== null) { (slot {{ l.position }}) } ·
        }
        {{ l.kind }}
      </p>

      @if (l.slots.length) {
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
          <h2 class="print">Print labels for everything here</h2>
          <app-label-print [boxes]="slotBoxCodes()" [locations]="slotLocationCodes()" />
        </div>
      }

      <app-photos-card [owner]="owner()" [photos]="l.photos" (changed)="reload()" />
      <app-contents-card [owner]="owner()" [items]="l.items" (changed)="reload()" />

      <div class="card stack">
        <h2>Label</h2>
        <p class="muted">Stick it on the shelf or unit; scanning it opens this page.</p>
        <app-label-print [locations]="[l.code]" />
      </div>

      @if (deeperBoxes().length) {
        <h2>Boxes further in</h2>
        @for (box of deeperBoxes(); track box.code) {
          <app-box-card [box]="box" />
        }
      }
    }
  `,
  styles: `
    .pos { width: 4.2em; flex: none; padding: 8px 6px; text-align: center; }
    .slot { flex: 1; min-width: 0; display: flex; gap: 10px; align-items: center; text-decoration: none; color: inherit; }
    .slot img, .nophoto { width: 56px; height: 56px; border-radius: 8px; object-fit: cover; flex: none; }
    .nophoto { background: var(--bg); color: var(--muted); font-size: .7rem; display: grid; place-items: center; text-align: center; }
    .info { min-width: 0; overflow-wrap: anywhere; }
    .kind { margin-left: 6px; }
    h2.print { margin-top: 14px; }
  `,
})
export class LocationPage {
  private api = inject(Api);
  readonly code = input.required<string>();
  protected location = signal<LocationDetail | null>(null);
  protected boxes = signal<BoxSummary[]>([]);
  protected all = signal<LocationOut[]>([]);
  protected error = signal('');
  protected parent = computed(() => this.all().find((l) => l.id === this.location()?.parent_id));
  protected owner = computed(() => ({ type: 'location' as const, code: this.code() }));
  // Boxes directly here are already in the slot list above.
  protected deeperBoxes = computed(() => this.boxes().filter((b) => b.location_id !== this.location()?.id));

  constructor() {
    this.api.invoke(listLocations).then((l) => this.all.set(l));
    effect(async () => {
      const code = this.code();
      try {
        const location = await this.api.invoke(getLocation, { code });
        const boxes = await this.api.invoke(listBoxes, { location_id: location.id });
        this.location.set(location);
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

  reload() {
    return this.run(async () => this.location.set(await this.api.invoke(getLocation, { code: this.code() })));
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
