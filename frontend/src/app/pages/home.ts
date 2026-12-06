import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { Api } from '../api/api';
import { createBox, getLocation, listBoxes, listLocations, search } from '../api/functions';
import { BoxSummary, LocationDetail, LocationOut, SearchHit } from '../api/models';
import { AddBoxes } from '../components/add-boxes';
import { BoxCard } from '../components/box-card';
import { SearchResult } from '../components/search-result';
import { errorText } from '../session';

@Component({
  imports: [FormsModule, AddBoxes, BoxCard, SearchResult],
  template: `
    <div class="row">
      <input class="grow" type="search" placeholder="Search boxes, drawers and contents, e.g. scissors"
        [ngModel]="q()" (ngModelChange)="typed($event)" />
      <select class="grow" [ngModel]="locationId()" (ngModelChange)="locationId.set($event); load()">
        <option [ngValue]="null">Everywhere</option>
        @for (l of locations(); track l.id) {
          <option [ngValue]="l.id">{{ l.path }}</option>
        }
      </select>
    </div>

    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    @if (hits(); as found) {
      @if (matches().length) {
        <h2 class="found">{{ matches().length }} {{ matches().length === 1 ? 'match' : 'matches' }}</h2>
      }
      @for (hit of matches(); track hit.type + hit.code) {
        <app-search-result [hit]="hit" />
      }
      @if (related().length) {
        <h2 class="related">{{ matches().length ? 'Related' : 'No exact matches. Related' }}</h2>
        @for (hit of related(); track hit.type + hit.code) {
          <app-search-result [hit]="hit" />
        }
      }
      @if (!found.length) {
        <p class="muted">Nothing matches.</p>
      }
    } @else if (boxes(); as list) {
      @for (box of list; track box.code) {
        <app-box-card [box]="box" />
      } @empty {
        <p class="muted">{{ locationId() !== null ? 'No boxes here.' : 'No boxes yet. Add your first one below.' }}</p>
      }
    }

    <form class="card stack" (ngSubmit)="add()">
      <div class="row">
        <h2 class="grow">New box</h2>
        @if (!several()) {
          <button type="button" class="link" (click)="openSeveral()">Add several at once</button>
        }
      </div>
      <input name="name" [(ngModel)]="name" placeholder="Name, e.g. Christmas lights" required />
      <textarea name="description" [(ngModel)]="description" rows="2" placeholder="Short description for the label"></textarea>
      <select name="location" [(ngModel)]="newLocationId">
        <option [ngValue]="null">No location yet</option>
        @for (l of locations(); track l.id) {
          <option [ngValue]="l.id">{{ l.path }}</option>
        }
      </select>
      <button class="primary" [disabled]="!name.trim()">Add box</button>
    </form>

    @if (several()) {
      <app-add-boxes [location]="target()" [startOpen]="true" (added)="addedSeveral()">
        <select aria-label="Where they go" [ngModel]="targetId()" (ngModelChange)="pickTarget($event)">
          <option [ngValue]="null">Choose where they go</option>
          @for (l of locations(); track l.id) {
            <option [ngValue]="l.id">{{ l.path }}</option>
          }
        </select>
      </app-add-boxes>
    }
  `,
  styles: `
    .found, .related { margin: 20px 0 0; color: var(--muted); font-size: .95rem; }
    .found { margin-top: 4px; }
    h2.grow { margin: 0; }
  `,
})
export class HomePage {
  private api = inject(Api);
  private router = inject(Router);
  protected boxes = signal<BoxSummary[] | null>(null);
  /** Search results, or null when not searching. */
  protected hits = signal<SearchHit[] | null>(null);
  protected matches = computed(() => (this.hits() ?? []).filter((h) => !h.related));
  protected related = computed(() => (this.hits() ?? []).filter((h) => h.related));
  protected locations = signal<LocationOut[]>([]);
  protected q = signal('');
  protected locationId = signal<number | null>(null);
  protected error = signal('');
  protected name = '';
  protected description = '';
  protected newLocationId: number | null = null;
  private timer?: ReturnType<typeof setTimeout>;
  /** "Add several at once": shown once asked for, adding to the location picked in it. */
  protected several = signal(false);
  protected targetId = signal<number | null>(null);
  protected target = signal<LocationDetail | null>(null);

  constructor() {
    this.load();
    this.api.invoke(listLocations).then((l) => this.locations.set(l));
  }

  typed(q: string) {
    this.q.set(q);
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.load(), 250);
  }

  async load() {
    const q = this.q();
    try {
      const location_id = this.locationId() ?? undefined;
      if (q.trim()) {
        const hits = await this.api.invoke(search, { q, location_id });
        // A slow response for an older query must not overwrite a newer one.
        if (q !== this.q() || location_id !== (this.locationId() ?? undefined)) return;
        this.hits.set(hits);
      } else {
        const boxes = await this.api.invoke(listBoxes, { location_id });
        if (this.q().trim() || location_id !== (this.locationId() ?? undefined)) return;
        this.hits.set(null);
        this.boxes.set(boxes);
      }
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  openSeveral() {
    this.several.set(true);
    this.pickTarget(this.newLocationId ?? this.locationId());
  }

  /** Fetches the picked location, for its free slots and what is already there. */
  async pickTarget(id: number | null) {
    this.targetId.set(id);
    this.target.set(null);
    const code = this.locations().find((l) => l.id === id)?.code;
    if (!code) return;
    try {
      const location = await this.api.invoke(getLocation, { code });
      if (this.targetId() === id) this.target.set(location);
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  addedSeveral() {
    this.load();
    this.pickTarget(this.targetId());
  }

  async add() {
    try {
      const box = await this.api.invoke(createBox, {
        body: { name: this.name.trim(), description: this.description, location_id: this.newLocationId },
      });
      this.router.navigate(['/box', box.code]);
    } catch (e) {
      this.error.set(errorText(e));
    }
  }
}
