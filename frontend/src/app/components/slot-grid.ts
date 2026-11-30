import { CdkDrag, CdkDragDrop, CdkDragHandle, CdkDropList, CdkDropListGroup } from '@angular/cdk/drag-drop';
import { NgTemplateOutlet } from '@angular/common';
import { Component, computed, inject, input, linkedSignal, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { createBox, setSlotPositions } from '../api/functions';
import { CellOut, LocationDetail, SlotOut } from '../api/models';
import { errorText } from '../session';

/** A slot moved to a position, or taken out of the grid (null). */
export interface Placement {
  slot: SlotOut;
  position: number | null;
}

/** Saved in one request, so a swap happens whole or not at all. Returns the location as it now is. */
export function savePlacements(api: Api, code: string, placements: Placement[]) {
  const body = placements.map(({ slot, position }) => ({ type: slot.type, code: slot.code, position }));
  return api.invoke(setSlotPositions, { code, body });
}

interface Cell extends CellOut {
  slots: SlotOut[];
}

/** Where a drag starts or ends: a cell's position, or null for "Not placed". */
type DropData = number | null;

/**
 * What is inside a location with a grid, laid out cell by cell. Cell references come from the API.
 * Tapping an empty cell offers the things not yet placed, and a new box made straight in that cell
 * (saved here, then `changed` is emitted so the page fetches the location again); in Rearrange mode things can be dragged
 * between cells and "Not placed", and any cell can be opened to move or take out what is in it
 * without dragging. Given a thing to highlight (the box page's "Choose on grid"), it stands out, comes
 * first in "Not placed", and tapping an empty cell while rearranging puts it straight there.
 */
@Component({
  selector: 'app-slot-grid',
  imports: [FormsModule, RouterLink, NgTemplateOutlet, CdkDrag, CdkDragHandle, CdkDropList, CdkDropListGroup],
  template: `
    <div class="row head">
      <p class="muted grow">
        @if (arranging() && mine(); as m) {
          Drag <strong>{{ m.name }}</strong> to its cell (on a phone, press and hold first), or tap an empty cell to put it there.
          Dropping it on a full cell swaps the two. Tap a full cell to move or take out what is in it.
        } @else {
          {{ arranging() ? 'Drag things between cells (on a phone, press and hold first), or tap a cell to move or take out what is in it.' : 'Tap an empty cell to put something there.' }}
          The cell is printed on each label.
        }
      </p>
      @if (!arrangeOnly()) {
        <button (click)="arranging.set(!arranging()); picked.set(null)">{{ arranging() ? 'Done' : 'Rearrange' }}</button>
      }
    </div>

    <div cdkDropListGroup>
      <div class="scroll">
        <div class="grid" [style.grid-template-columns]="'1.4em repeat(' + columns().length + ', minmax(52px, 1fr))'">
          <span></span>
          @for (c of columns(); track c) {
            <span class="axis">{{ c }}</span>
          }
          @for (row of rows(); track $index) {
            <span class="axis">{{ $index + 1 }}</span>
            @for (cell of row; track cell.position) {
              @if (arranging()) {
                <!-- Dropping on an occupied cell swaps; the drag preview stands in for what moves. -->
                <button class="cell arrange" cdkDropList cdkDropListSortingDisabled [cdkDropListData]="cell.position"
                  [class.empty]="!cell.slots.length" [class.shared]="cell.slots.length > 1" [class.picked]="picked() === cell.position"
                  [class.over]="over() === cell.position" [class.mine]="has(cell.slots)"
                  [attr.aria-label]="cell.grid_ref + ': ' + (cell.slots.length ? names(cell.slots) : 'empty')"
                  (cdkDropListEntered)="over.set(cell.position)" (cdkDropListExited)="leave(cell.position)"
                  (cdkDropListDropped)="drop($event)" (click)="pick(cell.position, $event)">
                  @for (s of cell.slots; track s.type + s.code) {
                    <span class="thing" [class.mine]="isMine(s)" cdkDrag [cdkDragData]="s" [cdkDragStartDelay]="{ touch: 300, mouse: 0 }"
                      (cdkDragStarted)="over.set(cell.position)" (cdkDragEnded)="dragEnded()">
                      <span class="name">{{ s.name }}</span>
                    </span>
                  } @empty {
                    <span class="ref">{{ cell.grid_ref }}</span>
                  }
                  @if (cell.behind.length) {
                    <span class="behind" [title]="'Behind: ' + cell.behind.join(', ')">↳ {{ cell.behind.join(', ') }}</span>
                  }
                </button>
              } @else if (!cell.slots.length) {
                <button class="cell empty" [class.picked]="picked() === cell.position" [attr.aria-label]="cell.grid_ref + ': empty'"
                  (click)="pick(cell.position)">
                  <ng-container *ngTemplateOutlet="contents; context: { $implicit: cell }" />
                </button>
              } @else {
                <div class="cell" [class.shared]="cell.slots.length > 1">
                  <ng-container *ngTemplateOutlet="contents; context: { $implicit: cell }" />
                </div>
              }
            }
          }
        </div>
      </div>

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
              <button (click)="place.emit([{ slot: s, position: null }]); picked.set(null)">Take out</button>
            </div>
          }
          @if (notPlaced().length) {
            <div class="muted">{{ cell.slots.length ? 'Also put here:' : 'Put here:' }}</div>
            <div class="row">
              @for (s of notPlaced(); track s.type + s.code) {
                <button (click)="place.emit([{ slot: s, position: cell.position }]); picked.set(null)">{{ s.name }}</button>
              }
            </div>
          } @else if (!cell.slots.length && !canCreate()) {
            <div class="muted">Everything here already has a cell. Use Rearrange to move something into this one.</div>
          }
          @if (!cell.slots.length && canCreate()) {
            <form class="stack" (ngSubmit)="create(cell.position)">
              <div class="muted">{{ notPlaced().length ? 'Or add a new box here:' : 'Add a new box here:' }}</div>
              @if (createError()) {
                <p class="error">{{ createError() }}</p>
              }
              <div class="row">
                <input class="grow" name="newBox" [ngModel]="newName()" (ngModelChange)="newName.set($event)"
                  placeholder="Name, e.g. Spanners" [attr.aria-label]="'Name of a new box in ' + cell.grid_ref" />
                <button class="primary" [disabled]="!newName().trim() || creating()">{{ creating() ? 'Adding…' : 'Add box' }}</button>
              </div>
            </form>
          }
        </div>
      }

      @if (arranging()) {
        <h2 class="unplaced">Not placed</h2>
        <ul class="plain drop" cdkDropList cdkDropListSortingDisabled [cdkDropListData]="null" [class.over]="over() === null"
          (cdkDropListEntered)="over.set(null)" (cdkDropListExited)="leave(null)" (cdkDropListDropped)="drop($event)">
          @for (s of notPlaced(); track s.type + s.code) {
            <li cdkDrag [class.mine]="isMine(s)" [cdkDragData]="s" (cdkDragStarted)="over.set(null)" (cdkDragEnded)="dragEnded()">
              <span class="grip" cdkDragHandle aria-hidden="true" title="Drag into a cell">⠿</span>
              <a class="grow" [routerLink]="[s.type === 'box' ? '/box' : '/location', s.code]">{{ s.name }}</a>
              <span class="muted">{{ s.type === 'box' ? 'box' : s.kind }}</span>
              <ng-container *ngTemplateOutlet="placeIn; context: { $implicit: s }" />
            </li>
          } @empty {
            <li class="muted hint">Drag something here to take it out of the grid.</li>
          }
        </ul>
      } @else if (notPlaced().length) {
        <h2 class="unplaced">Not placed</h2>
        <ul class="plain">
          @for (s of notPlaced(); track s.type + s.code) {
            <li>
              <a class="grow" [routerLink]="[s.type === 'box' ? '/box' : '/location', s.code]">{{ s.name }}</a>
              <span class="muted">{{ s.type === 'box' ? 'box' : s.kind }}</span>
              <ng-container *ngTemplateOutlet="placeIn; context: { $implicit: s }" />
            </li>
          }
        </ul>
      }
    </div>

    <ng-template #placeIn let-s>
      <select class="move" [attr.aria-label]="'Place ' + s.name" (change)="moveTo(s, $event)">
        <option value="" selected disabled>Place in…</option>
        @for (c of location().cells; track c.position) {
          <option [value]="c.position">{{ optionText(c) }}</option>
        }
      </select>
    </ng-template>

    <ng-template #contents let-cell>
      @for (s of cell.slots; track s.type + s.code) {
        <a class="thing" [class.mine]="isMine(s)" [routerLink]="[s.type === 'box' ? '/box' : '/location', s.code]">
          @if (s.cover_photo_url && cell.slots.length === 1) { <img [src]="s.cover_photo_url" alt="" loading="lazy" /> }
          <span class="name">{{ s.name }}</span>
        </a>
      } @empty {
        <span class="ref">{{ cell.grid_ref }}</span>
      }
      @if (cell.behind.length) {
        <span class="behind" [title]="'Behind: ' + cell.behind.join(', ')">↳ {{ cell.behind.join(', ') }}</span>
      }
    </ng-template>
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
    .panel p.error { margin: 0; }
    .move { width: auto; max-width: 9.5em; padding: 6px; }
    h2.unplaced { margin-top: 14px; }
    /* Rearranging: long-pressing a thing picks it up, so keep the phone from selecting text instead. */
    .arrange { user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
    .arrange .thing { flex: 1; cursor: grab; }
    .cell.over, .drop.over { outline: 2px solid var(--accent); outline-offset: 1px; background: color-mix(in srgb, var(--accent) 18%, transparent); }
    .drop { min-height: 44px; border-radius: 6px; }
    .drop .hint { justify-content: center; }
    .grip { cursor: grab; padding: 6px 8px; margin: -6px 0; font-size: 1.2rem; color: var(--muted); touch-action: none; user-select: none; -webkit-user-select: none; }
    .cdk-drag-preview {
      box-sizing: border-box; padding: 4px 6px; border: 1px solid var(--accent); border-radius: 6px; background: var(--card);
      font-size: .72rem; line-height: 1.2; box-shadow: 0 4px 14px rgb(0 0 0 / .25); list-style: none;
    }
    li.cdk-drag-preview { display: flex; gap: 8px; align-items: center; font-size: 1rem; }
    .cdk-drag-placeholder { opacity: .35; }
    /* The thing being placed from the box page. */
    .cell.mine { border: 2px solid var(--accent); }
    .thing.mine { background: var(--accent); color: var(--accent-text); border-radius: 4px; padding: 2px 4px; font-weight: 600; }
    a.thing.mine .name { color: inherit; }
    li.mine { background: color-mix(in srgb, var(--accent) 16%, var(--card)); border-radius: 6px; padding-left: 6px; font-weight: 600; }
  `,
})
export class SlotGrid {
  readonly location = input.required<LocationDetail>();
  /** Start in Rearrange mode and stay there (no Rearrange/Done button). */
  readonly arrangeOnly = input(false);
  /** The thing being placed, highlighted wherever it is. */
  readonly highlight = input<Pick<SlotOut, 'type' | 'code'> | null>(null);
  /** Placements to save together, e.g. both halves of a swap. */
  readonly place = output<Placement[]>();
  /** A box was made in a cell; the location needs fetching again. */
  readonly changed = output();
  private api = inject(Api);
  protected arranging = linkedSignal(() => this.arrangeOnly());
  protected picked = signal<number | null>(null);
  /** The cell (or null for "Not placed") a dragged thing would land in; undefined when not dragging. */
  protected over = signal<DropData | undefined>(undefined);
  private dragEndedAt = 0;

  protected mine = computed(() => this.location().slots.find((s) => this.isMine(s)));
  /** Not in a cell; the highlighted thing first. */
  protected notPlaced = computed(() =>
    this.location().slots.filter((s) => s.grid_ref === null).sort((a, b) => +this.isMine(b) - +this.isMine(a)),
  );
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
  /** Not while placing one highlighted thing (the box page's "Choose on grid"). */
  protected canCreate = computed(() => !(this.arrangeOnly() && this.highlight()));
  /** The new box's name and the last error, both cleared whenever another cell (or none) is picked. */
  protected newName = linkedSignal<number | null, string>({ source: this.picked, computation: () => '' });
  protected createError = linkedSignal<number | null, string>({ source: this.picked, computation: () => '' });
  protected creating = signal(false);

  protected isMine(slot: SlotOut) {
    const h = this.highlight();
    return !!h && slot.type === h.type && slot.code === h.code;
  }

  protected has(slots: SlotOut[]) {
    return slots.some((s) => this.isMine(s));
  }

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
    this.place.emit([{ slot, position }]);
  }

  protected pick(position: number, event?: MouseEvent) {
    // A mouse drag that ends where it started still clicks the cell; that is not a tap.
    // (Keyboard clicks have no detail, so Enter and Space always get through.)
    if (event?.detail && Date.now() - this.dragEndedAt < 300) return;
    // Placing a highlighted thing: an empty cell takes it at once; a full one opens as usual.
    const mine = this.mine();
    if (mine && this.arranging() && !this.cells().find((c) => c.position === position)?.slots.length) {
      this.picked.set(null);
      this.place.emit([{ slot: mine, position }]);
      return;
    }
    this.picked.set(this.picked() === position ? null : position);
  }

  /** One request makes the box in this location and cell; the server checks the cell is in the grid. */
  protected async create(position: number) {
    const name = this.newName().trim();
    if (!name || this.creating()) return;
    this.creating.set(true);
    try {
      await this.api.invoke(createBox, { body: { name, location_id: this.location().id, position } });
      this.picked.set(null);
      this.changed.emit();
    } catch (e) {
      this.createError.set(errorText(e));
    } finally {
      this.creating.set(false);
    }
  }

  protected leave(target: DropData) {
    if (this.over() === target) this.over.set(undefined);
  }

  protected dragEnded() {
    this.over.set(undefined);
    this.dragEndedAt = Date.now();
  }

  /**
   * A thing dropped on an empty cell or on "Not placed" moves alone. Dropped on an occupied cell,
   * the two cells swap everything in them; coming from "Not placed", what was there is taken out.
   */
  protected drop<T extends DropData>(event: CdkDragDrop<T, DropData, SlotOut>) {
    const from = event.previousContainer.data;
    const to = event.container.data;
    if (from === to || !event.isPointerOverContainer) return;
    const at = (position: DropData) => this.cells().find((c) => c.position === position)?.slots ?? [];
    const there = to === null ? [] : at(to);
    const moving = from === null || !there.length ? [event.item.data] : at(from);
    this.picked.set(null);
    this.place.emit([
      ...moving.map((slot) => ({ slot, position: to })),
      ...there.map((slot) => ({ slot, position: from })),
    ]);
  }
}
