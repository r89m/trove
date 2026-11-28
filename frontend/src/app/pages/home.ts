import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { Api } from '../api/api';
import { createBox, listBoxes, listLocations, searchLocations } from '../api/functions';
import { BoxSummary, LocationMatch, LocationOut } from '../api/models';
import { BoxCard } from '../components/box-card';
import { LocationCard } from '../components/location-card';
import { errorText } from '../session';

@Component({
  imports: [FormsModule, BoxCard, LocationCard],
  template: `
    <div class="row">
      <input class="grow" type="search" placeholder="Search boxes, drawers and contents, e.g. scissors"
        [ngModel]="q()" (ngModelChange)="search($event)" />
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
    @for (place of places(); track place.code) {
      <app-location-card [place]="place" />
    }
    @if (boxes(); as list) {
      @for (box of list; track box.code) {
        <app-box-card [box]="box" />
      } @empty {
        @if (!places().length) {
          <p class="muted">{{ q() || locationId() !== null ? 'Nothing matches.' : 'No boxes yet. Add your first one below.' }}</p>
        }
      }
    }

    <form class="card stack" (ngSubmit)="add()">
      <h2>New box</h2>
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
  `,
})
export class HomePage {
  private api = inject(Api);
  private router = inject(Router);
  protected boxes = signal<BoxSummary[] | null>(null);
  protected places = signal<LocationMatch[]>([]);
  protected locations = signal<LocationOut[]>([]);
  protected q = signal('');
  protected locationId = signal<number | null>(null);
  protected error = signal('');
  protected name = '';
  protected description = '';
  protected newLocationId: number | null = null;
  private timer?: ReturnType<typeof setTimeout>;

  constructor() {
    this.load();
    this.api.invoke(listLocations).then((l) => this.locations.set(l));
  }

  search(q: string) {
    this.q.set(q);
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.load(), 250);
  }

  async load() {
    const q = this.q();
    try {
      const location_id = this.locationId() ?? undefined;
      const [boxes, places] = await Promise.all([
        this.api.invoke(listBoxes, { q, location_id }),
        q.trim() ? this.api.invoke(searchLocations, { q, location_id }) : Promise.resolve([]),
      ]);
      // A slow response for an older query must not overwrite a newer one.
      if (q === this.q()) {
        this.boxes.set(boxes);
        this.places.set(places);
      }
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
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
