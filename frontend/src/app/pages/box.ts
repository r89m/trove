import { DatePipe } from '@angular/common';
import { Component, computed, effect, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { Api } from '../api/api';
import {
  createShare, deleteBox, deleteShare, getBox, getLocation, listLocations, listShares, moveBox, updateBox, verifyBox,
} from '../api/functions';
import { BoxDetail, LocationDetail, LocationOut, ShareOut } from '../api/models';
import { errorText } from '../session';
import { ContentsCard } from '../components/contents-card';
import { LabelPrint } from '../components/label-print';
import { PhotosCard } from '../components/photos-card';

@Component({
  imports: [FormsModule, DatePipe, RouterLink, LabelPrint, ContentsCard, PhotosCard],
  template: `
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    @if (box(); as b) {
      <div class="card stack">
        <div class="row">
          <input class="grow name" [(ngModel)]="name" (blur)="saveDetails()" aria-label="Name" />
          <span class="code">{{ b.code }}</span>
        </div>
        <textarea rows="2" [(ngModel)]="description" (blur)="saveDetails()" placeholder="Short description for the label"></textarea>
        <label class="stack">
          <span class="muted">
            Where it lives
            @if (currentLocation(); as l) {
              · <a [routerLink]="['/location', l.code]">open {{ l.name }}</a>
            }
          </span>
          <select [ngModel]="b.location_id" (ngModelChange)="move($event)">
            <option [ngValue]="null">No location set</option>
            @for (l of locations(); track l.id) {
              <option [ngValue]="l.id">{{ l.path }}</option>
            }
          </select>
        </label>
        @if (b.location_id !== null && currentLocation()?.grid_columns) {
          @if (parentGrid(); as grid) {
            <label class="row">
              <span class="grow muted">Cell in {{ grid.name }}, printed on the label</span>
              <select class="grow" (change)="setPosition($event)">
                <option value="">Not placed</option>
                @for (c of grid.cells; track c.position) {
                  <option [value]="c.position" [selected]="b.grid_ref !== null && c.position === b.position">{{ cellText(grid, c.position, c.grid_ref) }}</option>
                }
              </select>
            </label>
          }
        } @else if (b.location_id !== null) {
          <label class="row">
            <span class="grow muted">Slot in {{ currentLocation()?.name ?? 'its location' }}, printed on the label</span>
            <input class="slot" type="number" min="1" inputmode="numeric" placeholder="None"
              [value]="b.position ?? ''" (change)="setPosition($event)" />
          </label>
        }
        @for (t of b.behind; track t.code) {
          <div class="muted">Behind this: <a [routerLink]="[t.type === 'box' ? '/box' : '/location', t.code]">{{ t.name }}</a></div>
        }
        @for (t of b.in_front; track t.code) {
          <div class="muted">In front of this: <a [routerLink]="[t.type === 'box' ? '/box' : '/location', t.code]">{{ t.name }}</a></div>
        }
        <div class="row">
          <span class="grow muted">
            {{ b.last_verified_at ? 'Contents checked ' + (b.last_verified_at | date: 'd MMM y') : 'Contents never checked' }}
          </span>
          <button (click)="run(verify)">Mark as checked</button>
        </div>
      </div>

      <app-photos-card [owner]="owner()" [photos]="b.photos" (changed)="run(reload)" />
      <app-contents-card [owner]="owner()" [items]="b.items" (changed)="run(reload)" />

      <div class="card stack">
        <h2>Label</h2>
        <app-label-print [boxes]="[b.code]" />
      </div>

      <div class="card stack">
        <h2>Share links</h2>
        <p class="muted">Anyone with a link can see this box without logging in. They cannot change anything.</p>
        <ul class="plain">
          @for (s of shares(); track s.id) {
            <li>
              <a class="grow" [href]="s.url" target="_blank">{{ s.url }}</a>
              <button class="link" (click)="copy(s.url)">{{ copied() === s.url ? 'Copied' : 'Copy' }}</button>
              <button class="link danger" (click)="revoke(s.id)">Revoke</button>
            </li>
          }
        </ul>
        <button (click)="share(b.code)">Create share link</button>
      </div>

      <div class="card">
        <h2>History</h2>
        <ul class="plain">
          @for (m of b.moves; track $index) {
            <li>
              <span class="grow">{{ m.from_path || 'Nowhere' }} → {{ m.to_path || 'Nowhere' }}</span>
              <span class="muted">{{ m.moved_by }} · {{ m.moved_at | date: 'd MMM y, HH:mm' }}</span>
            </li>
          } @empty {
            <li class="muted">Not moved yet.</li>
          }
        </ul>
      </div>

      <button class="danger" (click)="remove(b)">Delete this box</button>
    }
  `,
  styles: `
    .name { font-size: 1.25rem; font-weight: 600; }
    .slot { width: 6.5em; }
  `,
})
export class BoxPage {
  private api = inject(Api);
  private router = inject(Router);
  readonly code = input.required<string>();

  protected box = signal<BoxDetail | null>(null);
  protected locations = signal<LocationOut[]>([]);
  protected currentLocation = computed(() => this.locations().find((l) => l.id === this.box()?.location_id));
  protected owner = computed(() => ({ type: 'box' as const, code: this.code() }));
  /** The box's location when it has a grid, for picking a cell. */
  protected parentGrid = signal<LocationDetail | null>(null);
  protected shares = signal<ShareOut[]>([]);
  protected error = signal('');
  protected copied = signal('');
  protected name = '';
  protected description = '';

  constructor() {
    effect(() => {
      const code = this.code();
      this.run(async () => {
        this.show(await this.api.invoke(getBox, { code }));
        this.shares.set(await this.api.invoke(listShares, { box_code: code }));
      });
    });
    this.api.invoke(listLocations).then((l) => this.locations.set(l));
    effect(() => {
      const location = this.currentLocation();
      this.box(); // occupants change as boxes move
      if (!location?.grid_columns) {
        this.parentGrid.set(null);
        return;
      }
      this.api.invoke(getLocation, { code: location.code }).then((l) => this.parentGrid.set(l), () => this.parentGrid.set(null));
    });
  }

  /** "B2 · Screws" for a cell, naming whatever else is in it. */
  protected cellText(grid: LocationDetail, position: number, ref: string) {
    const others = grid.slots.filter((s) => s.position === position && s.grid_ref && s.code !== this.code().toUpperCase());
    return others.length ? `${ref} · ${others.map((s) => s.name).join(', ')}` : ref;
  }

  private show(box: BoxDetail) {
    this.box.set(box);
    this.name = box.name;
    this.description = box.description;
  }

  /** Runs an action and shows the API's message if it fails. */
  protected async run(action: () => Promise<unknown>) {
    try {
      await action();
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  protected reload = async () => this.show(await this.api.invoke(getBox, { code: this.code() }));
  protected verify = async () => this.show(await this.api.invoke(verifyBox, { code: this.code() }));

  saveDetails() {
    const box = this.box();
    const name = this.name.trim();
    if (!box || !name || (name === box.name && this.description === box.description)) return;
    this.run(async () =>
      this.show(await this.api.invoke(updateBox, { code: box.code, body: { name, description: this.description } })),
    );
  }

  move(location_id: number | null) {
    this.run(async () => this.show(await this.api.invoke(moveBox, { code: this.code(), body: { location_id } })));
  }

  setPosition(event: Event) {
    const input = event.target as HTMLInputElement | HTMLSelectElement;
    const position = input.value === '' ? null : Number(input.value);
    this.run(async () => {
      try {
        this.show(await this.api.invoke(updateBox, { code: this.code(), body: { position } }));
      } finally {
        const box = this.box();
        // A select shows "Not placed" for a slot outside the grid.
        input.value = String((input instanceof HTMLSelectElement && !box?.grid_ref ? null : box?.position) ?? '');
      }
    });
  }

  share(box_code: string) {
    this.run(async () => {
      const share = await this.api.invoke(createShare, { body: { box_code } });
      this.shares.update((s) => [share, ...s]);
    });
  }

  revoke(share_id: number) {
    if (!confirm('Revoke this link? Anyone using it will lose access.')) return;
    this.run(async () => {
      await this.api.invoke(deleteShare, { share_id });
      this.shares.update((s) => s.filter((x) => x.id !== share_id));
    });
  }

  async copy(url: string) {
    await navigator.clipboard.writeText(url);
    this.copied.set(url);
  }

  remove(box: BoxDetail) {
    if (!confirm(`Delete "${box.name}" with its photos and contents list? This cannot be undone.`)) return;
    this.run(async () => {
      await this.api.invoke(deleteBox, { code: box.code });
      this.router.navigateByUrl('/');
    });
  }
}
