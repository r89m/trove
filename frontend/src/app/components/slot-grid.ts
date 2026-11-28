import { NgTemplateOutlet } from '@angular/common';
import { Component, computed, input, output, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { CellOut, LocationDetail, SlotOut } from '../api/models';

/** A slot moved to a position, or taken out of the grid (null). */
export interface Placement {
  slot: SlotOut;
  position: number | null;
}

interface Cell extends CellOut {
  slots: SlotOut[];
}

/**
 * What is inside a location with a grid, laid out cell by cell. Cell references come from the API.
 * Tapping an empty cell offers the things not yet placed; in Rearrange mode any cell can be
 * opened to move or take out what is in it.
 */
@Component({
  selector: 'app-slot-grid',
  imports: [RouterLink, NgTemplateOutlet],
  template: `
    <div class="row head">
      <p class="muted grow">
        {{ arranging() ? 'Tap a cell to move or take out what is in it.' : 'Tap an empty cell to put something there.' }}
        The cell is printed on each label.
      </p>
      <button (click)="arranging.set(!arranging()); picked.set(null)">{{ arranging() ? 'Done' : 'Rearrange' }}</button>
    </div>

    <div class="scroll">
      <div class="grid" [style.grid-template-columns]="'1.4em repeat(' + columns().length + ', minmax(52px, 1fr))'">
        <span></span>
        @for (c of columns(); track c) {
          <span class="axis">{{ c }}</span>
        }
        @for (row of rows(); track $index) {
          <span class="axis">{{ $index + 1 }}</span>
          @for (cell of row; track cell.position) {
            @if (arranging() || !cell.slots.length) {
              <button class="cell" [class.empty]="!cell.slots.length" [class.shared]="cell.slots.length > 1" [class.picked]="picked() === cell.position"
                [attr.aria-label]="cell.grid_ref + ': ' + (cell.slots.length ? names(cell.slots) : 'empty')"
                (click)="picked.set(picked() === cell.position ? null : cell.position)">
                <ng-container *ngTemplateOutlet="contents; context: { $implicit: cell, links: false }" />
              </button>
            } @else {
              <div class="cell" [class.shared]="cell.slots.length > 1">
                <ng-container *ngTemplateOutlet="contents; context: { $implicit: cell, links: true }" />
              </div>
            }
          }
        }
      </div>
    </div>

    <ng-template #contents let-cell let-links="links">
      @for (s of cell.slots; track s.type + s.code) {
        @if (links) {
          <a class="thing" [routerLink]="[s.type === 'box' ? '/box' : '/location', s.code]">
            @if (s.cover_photo_url && cell.slots.length === 1) { <img [src]="s.cover_photo_url" alt="" loading="lazy" /> }
            <span class="name">{{ s.name }}</span>
          </a>
        } @else {
          <span class="thing"><span class="name">{{ s.name }}</span></span>
        }
      } @empty {
        <span class="ref">{{ cell.grid_ref }}</span>
      }
      @if (cell.behind.length) {
        <span class="behind" [title]="'Behind: ' + cell.behind.join(', ')">↳ {{ cell.behind.join(', ') }}</span>
      }
    </ng-template>

    @if (pickedCell(); as cell) {
      <div class="panel stack">
        <div class="row">
          <strong class="grow">Cell {{ cell.grid_ref }}</strong>
          <button class="link" (click)="picked.set(null)">Close</button>
        </div>
        @if (cell.behind.length) {
          <div class="muted">Behind it: {{ cell.behind.join(', ') }}</div>
        }
        @for (s of cell.slots; track s.type + s.code) {
          <div class="row">
            <a class="grow" [routerLink]="[s.type === 'box' ? '/box' : '/location', s.code]">{{ s.name }}</a>
            <select class="move" [attr.aria-label]="'Move ' + s.name" (change)="moveTo(s, $event)">
              <option value="" selected disabled>Move to…</option>
              @for (c of location().cells; track c.position) {
                @if (c.position !== cell.position) { <option [value]="c.position">{{ optionText(c) }}</option> }
              }
            </select>
            <button (click)="place.emit({ slot: s, position: null }); picked.set(null)">Take out</button>
          </div>
        }
        @if (notPlaced().length) {
          <div class="muted">{{ cell.slots.length ? 'Also put here:' : 'Put here:' }}</div>
          <div class="row">
            @for (s of notPlaced(); track s.type + s.code) {
              <button (click)="place.emit({ slot: s, position: cell.position }); picked.set(null)">{{ s.name }}</button>
            }
          </div>
        } @else if (!cell.slots.length) {
          <div class="muted">Everything here already has a cell. Use Rearrange to move something into this one.</div>
        }
      </div>
    }

    @if (notPlaced().length) {
      <h2 class="unplaced">Not placed</h2>
      <ul class="plain">
        @for (s of notPlaced(); track s.type + s.code) {
          <li>
            <a class="grow" [routerLink]="[s.type === 'box' ? '/box' : '/location', s.code]">{{ s.name }}</a>
            <span class="muted">{{ s.type === 'box' ? 'box' : s.kind }}</span>
            <select class="move" [attr.aria-label]="'Place ' + s.name" (change)="moveTo(s, $event)">
              <option value="" selected disabled>Place in…</option>
              @for (c of location().cells; track c.position) {
                <option [value]="c.position">{{ optionText(c) }}</option>
              }
            </select>
          </li>
        }
      </ul>
    }
  `,
  styles: `
    :host { display: block; min-width: 0; }
    .head p { margin: 0; }
    .scroll { overflow-x: auto; margin: 10px 0; }
    .grid { display: grid; gap: 4px; min-width: min-content; }
    .axis { display: grid; place-items: center; color: var(--muted); font-size: .8rem; font-weight: 600; }
    .cell {
      container-type: inline-size; min-height: 64px; min-width: 0; padding: 3px; overflow: hidden;
      display: flex; flex-direction: column; gap: 2px; text-align: left;
      border: 1px solid var(--line); border-radius: 6px; background: var(--bg); font-size: .72rem; line-height: 1.2;
    }
    button.cell { cursor: pointer; }
    .cell.empty { border-style: dashed; background: none; }
    .cell.picked { outline: 2px solid var(--accent); outline-offset: 1px; }
    .cell.shared { border-color: var(--accent); }
    .thing { display: flex; flex-direction: column; gap: 2px; min-width: 0; color: inherit; text-decoration: none; }
    a.thing .name { color: var(--accent); }
    .name { overflow-wrap: break-word; hyphens: auto; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
    .shared .name { -webkit-line-clamp: 1; }
    .thing img { display: none; width: 100%; height: 48px; object-fit: cover; border-radius: 4px; }
    .ref { color: var(--muted); margin: auto; }
    .behind { display: none; color: var(--muted); font-size: .65rem; margin-top: auto; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    /* Thumbnails and what is behind only where a cell has room for them; the name comes first. */
    @container (min-width: 90px) { .thing img { display: block; } }
    @container (min-width: 72px) { .behind { display: block; } }
    .panel { border: 1px solid var(--accent); border-radius: 8px; padding: 10px; margin-bottom: 10px; }
    .panel .row > button { padding: 6px 10px; }
    .move { width: auto; max-width: 9.5em; padding: 6px; }
    h2.unplaced { margin-top: 14px; }
  `,
})
export class SlotGrid {
  readonly location = input.required<LocationDetail>();
  readonly place = output<Placement>();
  protected arranging = signal(false);
  protected picked = signal<number | null>(null);

  protected notPlaced = computed(() => this.location().slots.filter((s) => s.grid_ref === null));
  /** Column letters, taken from the API's references for the first row. */
  protected columns = computed(() =>
    this.location().cells.slice(0, this.location().grid_columns ?? 0).map((c) => c.grid_ref.replace(/\d+$/, '')),
  );
  private cells = computed<Cell[]>(() => {
    const slots = this.location().slots;
    return this.location().cells.map((c) => ({ ...c, slots: slots.filter((s) => s.position === c.position && s.grid_ref) }));
  });
  protected rows = computed(() => {
    const width = this.location().grid_columns ?? 1;
    const cells = this.cells();
    const rows: Cell[][] = [];
    for (let i = 0; i < cells.length; i += width) rows.push(cells.slice(i, i + width));
    return rows;
  });
  protected pickedCell = computed(() => this.cells().find((c) => c.position === this.picked()));

  protected names(slots: SlotOut[]) {
    return slots.map((s) => s.name).join(', ');
  }

  protected optionText(cell: CellOut) {
    const here = this.location().slots.filter((s) => s.position === cell.position && s.grid_ref);
    return here.length ? `${cell.grid_ref} · ${this.names(here)}` : cell.grid_ref;
  }

  protected moveTo(slot: SlotOut, event: Event) {
    const select = event.target as HTMLSelectElement;
    const position = Number(select.value);
    select.value = '';
    this.picked.set(null);
    this.place.emit({ slot, position });
  }
}
