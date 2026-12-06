import { DatePipe } from '@angular/common';
import { Component, computed, effect, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { createShare, deleteBox, deleteShare, getBox, listLocations, listShares, updateBox, verifyBox } from '../api/functions';
import { BoxDetail, LocationOut, ShareOut } from '../api/models';
import { onBatchPrinted } from '../print-batch';
import { errorText } from '../session';
import { BoxPlacement } from '../components/box-placement';
import { ContentsCard } from '../components/contents-card';
import { LabelPrint, NoDefault } from '../components/label-print';
import { LabelStatusDetail, LabelStatusLine } from '../components/label-status';
import { PageTab, PageTabs, tabFor } from '../components/page-tabs';
import { PhotoGallery } from '../components/photo-gallery';
import { PhotoUpload } from '../components/photo-upload';
import { PhotosPanel } from '../components/photos-panel';

/** The page's tabs, by the value of the `tab` query parameter; Overview has none. */
const TABS = [
  { id: 'overview', name: 'Overview', param: null },
  { id: 'photos', name: 'Photos', param: 'photos' },
  { id: 'settings', name: 'Settings', param: 'settings' },
] as const satisfies readonly PageTab[];
type Tab = (typeof TABS)[number]['id'];

/** One box, reached by its permanent link (printed on its label). */
@Component({
  imports: [
    FormsModule, DatePipe, RouterLink, BoxPlacement, ContentsCard, LabelPrint, LabelStatusDetail, LabelStatusLine, PageTabs, PhotoGallery, PhotoUpload, PhotosPanel,
  ],
  template: `
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    @if (box(); as b) {
      <h1>{{ b.name }} <span class="code">{{ b.code }}</span></h1>
      @if (b.description) {
        <p class="description">{{ b.description }}</p>
      }
      <p class="muted where">
        @if (b.location_id === null) {
          No location set
        } @else {
          @if (location(); as l) {
            <a [routerLink]="['/location', l.code]">{{ b.location_path }}</a>
          } @else {
            {{ b.location_path }}
          }
          @if (b.grid_ref) { · cell {{ b.grid_ref }} } @else if (b.position !== null) { · slot {{ b.position }} }
        }
      </p>
      <app-label-status-line [status]="b.label_status" />

      <app-page-tabs label="Sections of this box" [tabs]="tabs" [current]="current()" [counts]="{ photos: b.photos.length }" />

      @switch (current()) {
        @case ('overview') {
          @if (b.photos.length) {
            <app-photo-gallery [photos]="b.photos" />
          } @else {
            <app-photo-upload class="first" look="prompt" [owner]="owner()" (changed)="run(reload)" />
          }

          <app-contents-card [owner]="owner()" [items]="b.items" (changed)="run(reload)">
            <div class="row checked">
              <span class="grow muted">
                {{ b.last_verified_at ? 'Contents checked ' + (b.last_verified_at | date: 'd MMM y') : 'Contents never checked' }}
              </span>
              <button (click)="run(verify)">Mark as checked</button>
            </div>
          </app-contents-card>

          <app-box-placement [box]="b" [locations]="locations()" (updated)="show($event)" (changed)="run(reload)" />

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
        }

        @case ('photos') {
          <app-photos-panel [owner]="owner()" [photos]="b.photos" (changed)="run(reload)" />
        }

        @case ('settings') {
          <div class="card stack">
            <h2>Details</h2>
            <label class="stack">
              <span class="muted">Name</span>
              <input [(ngModel)]="name" (blur)="saveDetails()" />
            </label>
            <label class="stack">
              <span class="muted">Description, printed on the label</span>
              <textarea rows="2" [(ngModel)]="description" (blur)="saveDetails()" placeholder="Short description for the label"></textarea>
            </label>
          </div>

          <div class="card stack">
            <h2>Label</h2>
            <p class="muted">Stick it on the box; scanning it opens this page.</p>
            <app-label-status-detail [status]="b.label_status" />
            <app-label-print [boxes]="[b.code]" [suggested]="b.label_default" [noDefault]="noDefault()" (printed)="run(reload)" />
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
      }
    }
  `,
  styles: `
    .description { margin: -6px 0 4px; white-space: pre-line; overflow-wrap: anywhere; }
    .where { margin: 0 0 12px; overflow-wrap: anywhere; }
    .first { margin: 12px 0; }
    .checked { margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--line); }
  `,
})
export class BoxPage {
  private api = inject(Api);
  private router = inject(Router);
  readonly code = input.required<string>();
  /** The `tab` query parameter; anything unknown shows Overview. */
  readonly tab = input<string>();
  protected tabs = TABS;
  protected current = computed<Tab>(() => tabFor(TABS, this.tab()));

  protected box = signal<BoxDetail | null>(null);
  protected locations = signal<LocationOut[]>([]);
  protected location = computed(() => this.locations().find((l) => l.id === this.box()?.location_id));
  /** Why no template is preselected for the label, when none is: nothing up its location chain sets one. */
  protected noDefault = computed<NoDefault | null>(() => {
    const box = this.box();
    if (!box || box.label_default) return null;
    if (box.location_id === null) return { text: 'No location set, so no default label.' };
    const l = this.location();
    return l ? { text: 'No default label set for', location: { name: l.name, code: l.code } } : null;
  });
  protected owner = computed(() => ({ type: 'box' as const, code: this.code() }));
  protected shares = signal<ShareOut[]>([]);
  protected error = signal('');
  protected copied = signal('');
  // The details form in Settings, reset from the box whenever it loads.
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
    onBatchPrinted(() => this.run(this.reload));
  }

  protected show(box: BoxDetail) {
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
