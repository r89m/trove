import { NgTemplateOutlet } from '@angular/common';
import { Component, ElementRef, computed, inject, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { createLocation, deleteLocation, listLocations, updateLocation } from '../api/functions';
import { Kind, LocationOut } from '../api/models';
import { KIND } from '../api/models/kind-array';
import { errorText } from '../session';

/** One location in the tree, with what is inside it. */
interface TreeNode {
  location: LocationOut;
  children: TreeNode[];
  depth: number;
  /** Boxes here and anywhere further in. */
  boxes: number;
}

/** Where the open and closed branches are kept between visits. */
const OPEN_KEY = 'trove.locations.open';
/** Branches not opened or closed by hand: rooms start open, everything further in closed. */
const OPEN_BY_DEFAULT_ABOVE_DEPTH = 1;

/** As children are listed on a location's page: by slot, unplaced last, then by name. */
function bySlot(a: LocationOut, b: LocationOut): number {
  if ((a.position === null) !== (b.position === null)) return a.position === null ? 1 : -1;
  if (a.position !== b.position) return (a.position ?? 0) - (b.position ?? 0);
  const [x, y] = [a.name.toLowerCase(), b.name.toLowerCase()];
  return x < y ? -1 : x > y ? 1 : 0;
}

function buildTree(locations: LocationOut[]): TreeNode[] {
  const known = new Set(locations.map((l) => l.id));
  const children = new Map<number | null, LocationOut[]>();
  for (const l of locations) {
    // A parent missing from the list cannot happen, but would otherwise hide a whole branch.
    const parent = l.parent_id !== null && known.has(l.parent_id) ? l.parent_id : null;
    children.set(parent, [...(children.get(parent) ?? []), l]);
  }
  const seen = new Set<number>();
  const grow = (parent: number | null, depth: number): TreeNode[] =>
    (children.get(parent) ?? [])
      .filter((l) => !seen.has(l.id) && seen.add(l.id))
      .sort(bySlot)
      .map((location) => {
        const inside = grow(location.id, depth + 1);
        const boxes = location.box_count + inside.reduce((n, c) => n + c.boxes, 0);
        return { location, children: inside, depth, boxes };
      });
  return grow(null, 0);
}

function readOpen(): Record<number, boolean> {
  try {
    return JSON.parse(localStorage.getItem(OPEN_KEY) ?? '{}') ?? {};
  } catch {
    return {};
  }
}

@Component({
  imports: [FormsModule, NgTemplateOutlet, RouterLink],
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
      @if (hasBranches()) {
        <div class="all">
          <button class="link" (click)="openAll(true)">Open all</button>
          <button class="link" (click)="openAll(false)">Close all</button>
        </div>
      }
      @if (tree().length) {
        <ul class="tree">
          <ng-container *ngTemplateOutlet="branch; context: { $implicit: tree() }" />
        </ul>
      } @else {
        <p class="muted">No locations yet.</p>
      }
    </div>

    <ng-template #branch let-nodes>
      @for (n of nodes; track n.location.id) {
        <li>
          <div class="node">
            @if (n.children.length) {
              <button class="toggle" [attr.aria-expanded]="isOpen(n)" [attr.aria-controls]="'inside-' + n.location.id"
                [attr.aria-label]="'Inside ' + n.location.name" (click)="toggle(n)">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg>
              </button>
            } @else {
              <span class="toggle"></span>
            }
            <span class="label">
              <a [routerLink]="['/location', n.location.code]">{{ n.location.name }}</a>
              <span class="muted meta">{{ n.location.kind }}@if (n.location.position !== null) { {{ n.location.grid_ref ?? n.location.position }}}@if (n.location.grid_columns) { · {{ n.location.grid_columns }}×{{ n.location.grid_rows }} grid}@if (n.boxes) { · {{ n.boxes }} {{ n.boxes === 1 ? 'box' : 'boxes' }}}@if (n.children.length && !isOpen(n)) { · {{ n.children.length }} inside}</span>
            </span>
            <button class="link more" [attr.aria-expanded]="actionsFor() === n.location.id"
              [attr.aria-label]="'Change ' + n.location.name" title="Add inside, rename, grid, delete" (click)="showActions(n)">
              <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.8" /><circle cx="12" cy="12" r="1.8" /><circle cx="19" cy="12" r="1.8" /></svg>
            </button>
          </div>
          @if (actionsFor() === n.location.id) {
            <div class="actions" (keydown.escape)="actionsFor.set(null)">
              <button class="link" (click)="addInside(n)">Add inside</button>
              <button class="link" (click)="rename(n.location)">Rename</button>
              <button class="link" (click)="setGrid(n.location)">Grid</button>
              <button class="link danger" (click)="remove(n.location)">Delete</button>
            </div>
          }
          @if (n.children.length) {
            <ul [id]="'inside-' + n.location.id" [class.deep]="n.depth >= 2" [hidden]="!isOpen(n)">
              <ng-container *ngTemplateOutlet="branch; context: { $implicit: n.children }" />
            </ul>
          }
        </li>
      }
    </ng-template>

    <form class="card stack" (ngSubmit)="add()">
      <h2>New location</h2>
      <input #nameInput name="name" [(ngModel)]="name" placeholder="Name, e.g. Garage or Shelf A" required />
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
  styles: `
    .all { display: flex; justify-content: flex-end; gap: 4px; margin: -6px -6px 4px 0; }
    .tree, .tree ul { list-style: none; margin: 0; padding: 0; }
    /* Each level steps in under its parent's arrow, with a line down the side to show what belongs to it. */
    .tree ul { margin-left: 17px; padding-left: 8px; border-left: 1px solid var(--line); }
    .node { display: flex; align-items: center; gap: 2px; min-height: 44px; border-top: 1px solid var(--line); }
    .tree > li:first-child > .node { border-top: 0; }
    .toggle {
      flex: none; display: grid; place-items: center; width: 34px; height: 40px; padding: 0;
      border: 0; background: none; color: var(--muted);
    }
    svg { width: 20px; height: 20px; display: block; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .toggle svg { transition: transform .15s; }
    .toggle[aria-expanded='true'] svg { transform: rotate(90deg); }
    .label { flex: 1; min-width: 0; padding: 6px 0; overflow-wrap: anywhere; }
    .meta { margin-left: 6px; }
    .more { flex: none; display: grid; place-items: center; width: 40px; height: 40px; padding: 0; }
    .more svg { fill: currentColor; stroke: none; }
    .more[aria-expanded='true'] { color: var(--text); }
    .actions { display: flex; flex-wrap: wrap; gap: 4px; padding: 0 0 8px 34px; }
    /* Narrow screens: from the fourth level in, step in only a little, so names keep their room. */
    @media (max-width: 639px) {
      .tree ul { margin-left: 15px; padding-left: 4px; }
      .tree ul.deep { margin-left: 4px; }
      .meta { display: block; margin-left: 0; }
    }
  `,
})
export class LocationsPage {
  private api = inject(Api);
  private nameInput = viewChild.required<ElementRef<HTMLInputElement>>('nameInput');
  protected locations = signal<LocationOut[]>([]);
  protected tree = computed(() => buildTree(this.locations()));
  protected hasBranches = computed(() => this.locations().some((l) => l.parent_id !== null));
  /** Branches opened or closed by hand, by location id; the rest follow the default. */
  private open = signal<Record<number, boolean>>(readOpen());
  /** The location whose actions are showing. */
  protected actionsFor = signal<number | null>(null);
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

  protected isOpen(n: TreeNode): boolean {
    return this.open()[n.location.id] ?? n.depth < OPEN_BY_DEFAULT_ABOVE_DEPTH;
  }

  private setOpen(open: Record<number, boolean>) {
    this.open.set(open);
    try {
      localStorage.setItem(OPEN_KEY, JSON.stringify(open));
    } catch {
      // Private browsing or full storage: the tree still works, it just forgets.
    }
  }

  protected toggle(n: TreeNode) {
    this.setOpen({ ...this.open(), [n.location.id]: !this.isOpen(n) });
  }

  protected openAll(open: boolean) {
    this.setOpen(Object.fromEntries(this.locations().map((l) => [l.id, open])));
  }

  protected showActions(n: TreeNode) {
    this.actionsFor.update((id) => (id === n.location.id ? null : n.location.id));
  }

  /** Points the form below at this location and moves to it. */
  protected addInside(n: TreeNode) {
    this.parentId = n.location.id;
    // A room inside something is unlikely: suggest what usually goes in there instead.
    if (this.kind === 'room') this.kind = n.location.kind === 'room' ? 'unit' : 'drawer';
    this.actionsFor.set(null);
    const input = this.nameInput().nativeElement;
    input.scrollIntoView({ behavior: 'smooth', block: 'center' });
    input.focus({ preventScroll: true });
  }

  add() {
    const parent = this.parentId;
    return this.run(async () => {
      await this.api.invoke(createLocation, { body: { name: this.name.trim(), kind: this.kind, parent_id: parent } });
      this.name = '';
      // Show the new one where it went.
      if (parent !== null) this.openPath(parent);
    });
  }

  /** Opens a location and everything it is inside. */
  private openPath(id: number) {
    const byId = new Map(this.locations().map((l) => [l.id, l]));
    const open = { ...this.open() };
    for (let l = byId.get(id); l; l = l.parent_id === null ? undefined : byId.get(l.parent_id)) {
      open[l.id] = true;
    }
    this.setOpen(open);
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
