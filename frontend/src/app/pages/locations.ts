import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { createLocation, deleteLocation, listLocations, updateLocation } from '../api/functions';
import { Kind, LocationOut } from '../api/models';
import { KIND } from '../api/models/kind-array';
import { errorText } from '../session';

@Component({
  imports: [FormsModule, RouterLink],
  template: `
    <h1>Locations</h1>
    <p class="muted">
      Rooms hold units, units hold drawers, shelves and boxes. A location is a fixed place; anything you
      can pick up and move, a removable drawer included, is a box. Nest them as deeply as you need.
    </p>
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    <div class="card">
      <ul class="plain">
        @for (l of locations(); track l.id) {
          <li>
            <span class="grow"><a [routerLink]="['/location', l.code]">{{ l.path }}</a> <span class="muted">· {{ l.kind }}@if (l.position !== null) { {{ l.grid_ref ?? l.position }}}@if (l.grid_columns) { · {{ l.grid_columns }}×{{ l.grid_rows }} grid} · {{ l.box_count }} {{ l.box_count === 1 ? 'box' : 'boxes' }}</span></span>
            <button class="link" (click)="rename(l)">Rename</button>
            <button class="link" (click)="setGrid(l)">Grid</button>
            <button class="link danger" (click)="remove(l)">Delete</button>
          </li>
        } @empty {
          <li class="muted">No locations yet.</li>
        }
      </ul>
    </div>
    <form class="card stack" (ngSubmit)="add()">
      <h2>New location</h2>
      <input name="name" [(ngModel)]="name" placeholder="Name, e.g. Garage or Shelf A" required />
      <div class="row">
        <select class="grow" name="kind" [(ngModel)]="kind">
          @for (k of kinds; track k) {
            <option [value]="k">{{ k[0].toUpperCase() + k.slice(1) }}</option>
          }
        </select>
        <select class="grow" name="parent" [(ngModel)]="parentId">
          <option [ngValue]="null">Top level</option>
          @for (l of locations(); track l.id) {
            <option [ngValue]="l.id">Inside {{ l.path }}</option>
          }
        </select>
      </div>
      <button class="primary" [disabled]="!name.trim()">Add location</button>
    </form>
  `,
})
export class LocationsPage {
  private api = inject(Api);
  protected locations = signal<LocationOut[]>([]);
  protected error = signal('');
  protected name = '';
  protected readonly kinds = KIND;
  protected kind: Kind = 'room';
  protected parentId: number | null = null;

  constructor() {
    this.load();
  }

  private async run(action: () => Promise<unknown>) {
    try {
      await action();
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
    await this.load();
  }

  async load() {
    this.locations.set(await this.api.invoke(listLocations));
  }

  add() {
    return this.run(async () => {
      await this.api.invoke(createLocation, { body: { name: this.name.trim(), kind: this.kind, parent_id: this.parentId } });
      this.name = '';
    });
  }

  rename(l: LocationOut) {
    const name = prompt('New name', l.name)?.trim();
    if (!name) return;
    return this.run(() =>
      this.api.invoke(updateLocation, { location_id: l.id, body: { ...this.settings(l), name } }),
    );
  }

  /** Everything the update replaces, as it is now. */
  private settings(l: LocationOut) {
    const { name, kind, parent_id, position, grid_columns, grid_rows, behind_id, default_label_template } = l;
    return { name, kind, parent_id, position, grid_columns, grid_rows, behind_id, default_label_template };
  }

  setGrid(l: LocationOut) {
    const current = l.grid_columns ? `${l.grid_columns}×${l.grid_rows}` : '';
    const answer = prompt('Grid as columns × rows, e.g. 5×5. Leave empty for a numbered list.', current);
    if (answer === null) return;
    const size = answer.trim().match(/^(\d+)\s*[x×*]\s*(\d+)$/i);
    if (answer.trim() && !size) {
      this.error.set('Write the grid as columns × rows, e.g. 5×5');
      return;
    }
    const [grid_columns, grid_rows] = size ? [Number(size[1]), Number(size[2])] : [null, null];
    return this.run(() =>
      this.api.invoke(updateLocation, { location_id: l.id, body: { ...this.settings(l), grid_columns, grid_rows } }),
    );
  }

  remove(l: LocationOut) {
    if (!confirm(`Delete ${l.path}?`)) return;
    return this.run(() => this.api.invoke(deleteLocation, { location_id: l.id }));
  }
}
