import { HttpErrorResponse } from '@angular/common/http';
import { Component, ElementRef, computed, effect, inject, input, output, signal, untracked, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { getLocation, moveBox, updateBox } from '../api/functions';
import { BoxDetail, LocationDetail, LocationOut } from '../api/models';
import { errorText } from '../session';
import { QrScanner, ScannedLabel } from './qr-scanner';
import { Placement, SlotGrid, savePlacements } from './slot-grid';

/**
 * Where a box lives, and moving it: its location, its cell or slot there (with a dialog to place it on
 * the location's grid), and what is behind and in front of it. Emits `updated` with the box after a
 * move, and `changed` when the grid dialog closes, as the box then needs fetching again.
 */
@Component({
  selector: 'app-box-placement',
  imports: [FormsModule, RouterLink, QrScanner, SlotGrid],
  template: `
    @let b = box();
    <div class="card stack">
      <div class="row">
        <h2 class="grow">Where it lives</h2>
        <button (click)="scanner.open()">Scan its location</button>
      </div>
      <app-qr-scanner #scanner (scanned)="scanned($event)">
        <strong scanHeading>Scan the label of where {{ b.name }} lives</strong>
        <p class="muted">The shelf, drawer or unit it goes in. It is moved there at once; you can then choose its cell or slot.</p>
      </app-qr-scanner>
      @if (error()) {
        <p class="error">{{ error() }}</p>
      }
      <label class="stack">
        <span class="muted">
          Location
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
          <div class="row">
            <span class="grow muted">{{ b.grid_ref === null ? 'Not in a cell yet: see the grid and drag it into place.' : 'In cell ' + b.grid_ref + ': see it on the grid or drag it elsewhere.' }}</span>
            <button [class.primary]="b.grid_ref === null" (click)="openGrid()">Choose on grid</button>
          </div>
          <!-- Rearrange the box's location here, with this box picked out; closing reloads the box. -->
          <dialog #placer class="placer" [attr.aria-label]="'Place ' + b.name + ' in ' + grid.name"
            (close)="closeGrid()" (pointerdown)="pointerDown($event)" (click)="backdropClick($event)">
            <div class="inner">
              <div class="row">
                <h2 class="grow">Place {{ b.name }} in {{ grid.name }}</h2>
                <button class="primary" (click)="placer.close()">Done</button>
              </div>
              @if (placeError()) {
                <p class="error">{{ placeError() }}</p>
              }
              @if (placing()) {
                <app-slot-grid [location]="grid" [arrangeOnly]="true" [highlight]="me()" (place)="place(grid.code, $event)" />
              }
            </div>
          </dialog>
        }
      } @else if (b.location_id !== null) {
        <label class="row">
          <span class="grow muted">Slot in {{ currentLocation()?.name ?? 'its location' }}, printed on the label</span>
          <input #slotInput class="slot" type="number" min="1" inputmode="numeric" placeholder="None"
            [value]="b.position ?? ''" (change)="setPosition($event)" />
        </label>
      }
      @for (t of b.behind; track t.code) {
        <div class="muted">Behind this: <a [routerLink]="[t.type === 'box' ? '/box' : '/location', t.code]">{{ t.name }}</a></div>
      }
      @for (t of b.in_front; track t.code) {
        <div class="muted">In front of this: <a [routerLink]="[t.type === 'box' ? '/box' : '/location', t.code]">{{ t.name }}</a></div>
      }
    </div>
  `,
  styles: `
    .slot { width: 6.5em; }
    h2.grow { margin: 0; }
    dialog.placer {
      /* Held at the top, so the grid stays put while the cell panel opens and closes below it. */
      width: min(720px, calc(100vw - 16px)); max-width: none; max-height: calc(100dvh - 16px); margin: 8px auto auto; padding: 0;
      border: 1px solid var(--line); border-radius: 12px; background: var(--card); color: var(--text); overscroll-behavior: contain;
    }
    dialog.placer::backdrop { background: rgb(0 0 0 / .45); }
    .placer .inner { padding: 14px; }
    .placer h2 { margin: 0; }
  `,
})
export class BoxPlacement {
  private api = inject(Api);
  readonly box = input.required<BoxDetail>();
  /** Every location, for the select. */
  readonly locations = input.required<LocationOut[]>();
  readonly updated = output<BoxDetail>();
  readonly changed = output();

  protected error = signal('');
  protected currentLocation = computed(() => this.locations().find((l) => l.id === this.box().location_id));
  /** The box's location when it has a grid, for picking a cell. */
  protected parentGrid = signal<LocationDetail | null>(null);
  private placer = viewChild<ElementRef<HTMLDialogElement>>('placer');
  private slotInput = viewChild<ElementRef<HTMLInputElement>>('slotInput');
  private scanner = viewChild.required(QrScanner);
  /** A location just scanned: once the box shows it, its grid dialog opens or its slot input takes focus. */
  private scannedInto = signal<string | null>(null);
  /** Whether the grid dialog is open (its grid is only built then). */
  protected placing = signal(false);
  protected placeError = signal('');
  private code = computed(() => this.box().code);
  protected me = computed(() => ({ type: 'box' as const, code: this.code() }));
  private downOutside = false;

  constructor() {
    effect(() => {
      this.code();
      // Following a link out of the grid dialog to another box keeps this card, so close it.
      untracked(() => this.placer()?.nativeElement.close());
    });
    effect(() => {
      const location = this.currentLocation();
      this.box(); // occupants change as boxes move
      if (!location?.grid_columns) {
        this.parentGrid.set(null);
        return;
      }
      this.api.invoke(getLocation, { code: location.code }).then((l) => this.parentGrid.set(l), () => this.parentGrid.set(null));
    });
    effect(() => {
      const code = this.scannedInto();
      const location = this.currentLocation();
      if (!code || location?.code !== code) return;
      if (location.grid_columns) {
        // Wait for the grid to load and its dialog to be on the page.
        if (this.parentGrid()?.code !== code || !this.placer()) return;
        untracked(() => this.openGrid());
      } else {
        const input = this.slotInput();
        if (!input) return;
        input.nativeElement.focus();
      }
      this.scannedInto.set(null);
    });
  }

  /** "B2 · Screws" for a cell, naming whatever else is in it. */
  protected cellText(grid: LocationDetail, position: number, ref: string) {
    const others = grid.slots.filter((s) => s.position === position && s.grid_ref && s.code !== this.code());
    return others.length ? `${ref} · ${others.map((s) => s.name).join(', ')}` : ref;
  }

  protected openGrid() {
    this.placeError.set('');
    this.placing.set(true);
    this.placer()?.nativeElement.showModal();
  }

  protected closeGrid() {
    if (!this.placing()) return;
    this.placing.set(false);
    // The cell, what is behind and in front, and the label all follow from the box.
    this.changed.emit();
  }

  /** Whether a pointer event is on the backdrop rather than the dialog (or its scrollbar). */
  protected outside(event: MouseEvent) {
    const r = this.placer()!.nativeElement.getBoundingClientRect();
    return event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom;
  }

  // A method, not an assignment in the template: a handler that yields false cancels the event (and with it the drag).
  protected pointerDown(event: PointerEvent) {
    this.downOutside = this.outside(event);
  }

  /** Closes on a click that starts and ends on the backdrop; a drag let go there is not one. */
  protected backdropClick(event: MouseEvent) {
    if (this.downOutside && event.target === this.placer()!.nativeElement && this.outside(event)) {
      this.placer()!.nativeElement.close();
    }
  }

  protected place(code: string, placements: Placement[]) {
    savePlacements(this.api, code, placements).then(
      (grid) => {
        this.parentGrid.set(grid);
        this.placeError.set('');
      },
      (e) => this.placeError.set(errorText(e)),
    );
  }

  /** A label scanned from "Scan its location": a location's moves the box there; a box's is refused. */
  protected async scanned(label: ScannedLabel) {
    const scanner = this.scanner();
    if (label.type === 'box') {
      scanner.say('That is a box label; scan a shelf, drawer or unit.', false);
      return;
    }
    try {
      // Locations made since the page loaded are not in the list; the API knows them all.
      const id = this.locations().find((l) => l.code === label.code)?.id
        ?? (await this.api.invoke(getLocation, { code: label.code })).id;
      const box = await this.api.invoke(moveBox, { code: this.code(), body: { location_id: id } });
      this.error.set('');
      this.scannedInto.set(label.code);
      scanner.close();
      this.updated.emit(box);
    } catch (e) {
      scanner.say(e instanceof HttpErrorResponse && e.status === 404 ? `No location has the code ${label.code}` : errorText(e), false);
    }
  }

  /** Runs an action and shows the API's message if it fails. */
  private async run(action: () => Promise<unknown>) {
    try {
      await action();
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  move(location_id: number | null) {
    this.run(async () => this.updated.emit(await this.api.invoke(moveBox, { code: this.code(), body: { location_id } })));
  }

  setPosition(event: Event) {
    const input = event.target as HTMLInputElement | HTMLSelectElement;
    const position = input.value === '' ? null : Number(input.value);
    this.run(async () => {
      // The input only takes the parent's new box at the next change detection, so keep the answer here.
      let box = this.box();
      try {
        box = await this.api.invoke(updateBox, { code: this.code(), body: { position } });
        this.updated.emit(box);
      } finally {
        // A select shows "Not placed" for a slot outside the grid.
        input.value = String((input instanceof HTMLSelectElement && !box.grid_ref ? null : box.position) ?? '');
      }
    });
  }
}
