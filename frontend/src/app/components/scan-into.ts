import { HttpErrorResponse } from '@angular/common/http';
import { Component, computed, inject, input, linkedSignal, output, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api/api';
import { getBox, getLocation, moveBox, updateBox } from '../api/functions';
import { LocationDetail, LocationOut } from '../api/models';
import { errorText } from '../session';
import { QrScanner, ScannedLabel } from './qr-scanner';

/** A box scanned in, newest first in the list. */
interface Entry {
  code: string;
  name: string;
  /** The target it went to, and what that is called in the list. */
  targetId: number;
  targetName: string;
  /** Where it was before, for Undo. */
  from: { location_id: number | null; position: number | null };
  already: boolean;
  position: number | null;
  gridRef: string | null;
  undone: boolean;
  error: string;
}

/**
 * "Scan boxes into here" on a location's page: scanning box labels one after another moves each box
 * into this location, or a shelf or drawer inside it (the target, chosen in the dialog or by scanning
 * its label). Right after each scan the box can be given its cell (on a grid) or slot number, and the
 * latest can be undone. Emits `closed` when the scanner closes, as the page then needs fetching again.
 */
@Component({
  selector: 'app-scan-into',
  imports: [FormsModule, QrScanner],
  template: `
    <button class="primary open" (click)="open()">Scan boxes into here</button>
    <app-qr-scanner #scanner (scanned)="queue($event)" (closed)="closed.emit()">
      <label scanHeading class="target">
        <span>Putting boxes into</span>
        <select [ngModel]="targetId()" (ngModelChange)="choose($event)" aria-label="Putting boxes into">
          @for (t of targets(); track t.id) {
            <option [ngValue]="t.id">{{ t.label }}</option>
          }
        </select>
      </label>
      @if (error()) {
        <p class="error">{{ error() }}</p>
      }
      @if (!entries().length) {
        <p class="muted">Point the camera at a box’s label. Each box is moved as soon as it is read; you can then give it a {{ detail()?.grid_columns ? 'cell' : 'slot' }}.</p>
      }
      <ul class="plain entries">
        @for (e of entries(); track $index; let first = $first) {
          <li class="entry" [class.undone]="e.undone">
            <div class="row">
              <span class="grow">
                <strong>{{ e.name }}</strong>
                @if (e.undone) {
                  <span class="muted"> · put back</span>
                } @else {
                  {{ e.already ? ' already in ' : ' → ' }}{{ e.targetName }}
                  @if (e.gridRef) { · cell {{ e.gridRef }} } @else if (e.position !== null) { · slot {{ e.position }} }
                }
              </span>
              @if (first && !e.undone) {
                <button class="link" [disabled]="busy()" (click)="undo(e)">Undo</button>
              }
            </div>
            @if (e.error) {
              <p class="error">{{ e.error }}</p>
            }
            @if (first && !e.undone && detailFor(e); as d) {
              @if (d.grid_columns) {
                <div class="muted">Its cell in {{ d.name }}:</div>
                <div class="cells" [style.grid-template-columns]="'repeat(' + d.grid_columns + ', minmax(38px, 1fr))'">
                  @for (c of d.cells; track c.position) {
                    @let others = othersIn(d, c.position, e.code);
                    <button class="cell" [class.taken]="others.length" [class.chosen]="e.gridRef !== null && e.position === c.position"
                      [attr.aria-label]="c.grid_ref + (others.length ? ': ' + others.join(', ') : ': empty')" [title]="others.join(', ')"
                      [disabled]="busy()" (click)="setPosition(e, c.position)">{{ c.grid_ref }}</button>
                  }
                </div>
                <div><button class="none" [class.chosen]="e.gridRef === null" [disabled]="busy()" (click)="setPosition(e, null)">No cell</button></div>
              } @else {
                <div class="row slot">
                  <label class="row grow">
                    <span class="muted">Slot in {{ d.name }}</span>
                    <input type="number" min="1" inputmode="numeric" placeholder="None" [value]="e.position ?? ''"
                      [attr.aria-label]="'Slot for ' + e.name" (change)="typedPosition(e, $event)" />
                  </label>
                  @if (e.position === null) {
                    <button [disabled]="busy()" (click)="setPosition(e, nextFree(d, e.code))">Slot {{ nextFree(d, e.code) }}</button>
                  }
                </div>
              }
            }
          </li>
        }
      </ul>
    </app-qr-scanner>
  `,
  styles: `
    :host { display: block; }
    .open { width: 100%; margin: 4px 0 12px; }
    .target { display: grid; gap: 2px; font-weight: 600; }
    .target select { padding: 6px 8px; font-weight: 400; }
    .entry { display: block; padding: 8px 0; }
    .entry.undone { opacity: .6; }
    .entry p.error { margin: 4px 0 0; }
    .cells { display: grid; gap: 4px; margin: 6px 0; max-height: 34dvh; overflow: auto; }
    .cell, .none { padding: 8px 2px; font-size: .8rem; border: 1px dashed var(--accent); color: var(--accent); background: none; }
    .none { padding: 6px 12px; border-style: solid; border-color: var(--line); color: inherit; }
    .cell.taken { border-style: solid; border-color: var(--line); color: var(--muted); background: var(--bg); }
    .cell.chosen, .none.chosen { background: var(--accent); border: 1px solid var(--accent); color: var(--accent-text); font-weight: 600; }
    .slot { margin-top: 6px; }
    .slot input { width: 6em; padding: 6px; }
  `,
})
export class ScanInto {
  private api = inject(Api);
  /** The location whose page this is. */
  readonly location = input.required<LocationDetail>();
  /** Every location, in tree order. */
  readonly locations = input.required<LocationOut[]>();
  readonly closed = output();

  private scanner = viewChild.required(QrScanner);
  /** Where scanned boxes go: this location, or one inside it. Kept between scans. */
  protected targetId = linkedSignal(() => this.location().id);
  /** This location and everything inside it, named from here ("Shelving › Top shelf"). */
  protected targets = computed(() => {
    const here = this.location();
    const inside = new Set([here.id]);
    // The list is depth first, so a child always comes after its parent.
    const found = this.locations().filter((l) => {
      if (l.id === here.id || (l.parent_id !== null && inside.has(l.parent_id))) {
        inside.add(l.id);
        return true;
      }
      return false;
    });
    const cut = here.path.length - here.name.length;
    return (found.length ? found : [here]).map((l) => ({ id: l.id, code: l.code, label: l.path.slice(cut) }));
  });
  protected target = computed(() => this.targets().find((t) => t.id === this.targetId()) ?? null);
  /** The target with its cells and what is in them. */
  protected detail = signal<LocationDetail | null>(null);
  protected entries = signal<Entry[]>([]);
  protected error = signal('');
  protected busy = signal(false);
  /** Scans are handled one at a time, in order. */
  private pending: Promise<unknown> = Promise.resolve();

  open() {
    this.entries.set([]);
    this.error.set('');
    this.loadTarget();
    this.scanner().open();
  }

  protected choose(id: number) {
    this.targetId.set(id);
    this.loadTarget();
  }

  private async loadTarget() {
    const target = this.target();
    if (!target) return;
    try {
      const detail = await this.api.invoke(getLocation, { code: target.code });
      if (detail.id === this.targetId()) this.detail.set(detail);
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  protected queue(label: ScannedLabel) {
    this.pending = this.pending.then(() => (label.type === 'box' ? this.scanBox(label.code) : this.scanLocation(label.code)));
  }

  private async scanLocation(code: string) {
    const target = this.targets().find((t) => t.code === code);
    if (target) {
      this.choose(target.id);
      this.scanner().say(`Now putting boxes into ${target.label}`);
      return;
    }
    const here = this.location().name;
    try {
      const other = await this.api.invoke(getLocation, { code });
      this.scanner().say(`${other.name} is not inside ${here}. To fill it, open its own page.`, false);
    } catch (e) {
      this.scanner().say(this.notFound(e) ? `No location has the code ${code}` : errorText(e), false);
    }
  }

  private async scanBox(code: string) {
    const target = this.target();
    if (!target) return;
    this.busy.set(true);
    try {
      const before = await this.api.invoke(getBox, { code });
      const already = before.location_id === target.id;
      const box = already ? before : await this.api.invoke(moveBox, { code, body: { location_id: target.id } });
      this.entries.update((list) => [
        {
          code: box.code, name: box.name, targetId: target.id, targetName: target.label.split(' › ').pop()!,
          from: { location_id: before.location_id, position: before.position },
          already, position: box.position, gridRef: box.grid_ref, undone: false, error: '',
        },
        ...list,
      ]);
      this.error.set('');
      this.scanner().say(already ? `${box.name} is already here` : `${box.name} → ${target.label}`);
      await this.loadTarget();
    } catch (e) {
      const text = this.notFound(e) ? `No box has the code ${code}` : errorText(e);
      this.error.set(text);
      this.scanner().say(text, false);
    } finally {
      this.busy.set(false);
    }
  }

  private notFound(e: unknown) {
    return e instanceof HttpErrorResponse && e.status === 404;
  }

  /** The target's cells and slots, for the entry just scanned into it while it is still the target. */
  protected detailFor(entry: Entry) {
    const detail = this.detail();
    return entry.targetId === this.targetId() && detail?.id === entry.targetId ? detail : null;
  }

  /** Names of the other things in a cell. */
  protected othersIn(location: LocationDetail, position: number, code: string) {
    return location.slots.filter((s) => s.position === position && s.grid_ref && s.code !== code).map((s) => s.name);
  }

  /** The number after the highest slot taken here. */
  protected nextFree(location: LocationDetail, code: string) {
    return Math.max(0, ...location.slots.filter((s) => s.code !== code).map((s) => s.position ?? 0)) + 1;
  }

  private change(entry: Entry, changes: Partial<Entry>) {
    this.entries.update((list) => list.map((e) => (e === entry ? { ...e, ...changes } : e)));
  }

  protected typedPosition(entry: Entry, event: Event) {
    const value = (event.target as HTMLInputElement).value;
    this.setPosition(entry, value === '' ? null : Number(value));
  }

  protected async setPosition(entry: Entry, position: number | null) {
    this.busy.set(true);
    try {
      const box = await this.api.invoke(updateBox, { code: entry.code, body: { position } });
      this.change(entry, { position: box.position, gridRef: box.grid_ref, error: '' });
      await this.loadTarget();
    } catch (e) {
      this.change(entry, { error: errorText(e) });
    } finally {
      this.busy.set(false);
    }
  }

  /** Puts the box back where it was, in its old slot or cell. */
  protected async undo(entry: Entry) {
    this.busy.set(true);
    try {
      await this.api.invoke(moveBox, { code: entry.code, body: entry.from });
      this.change(entry, { undone: true, error: '' });
      this.scanner().say(`${entry.name} put back`);
      await this.loadTarget();
    } catch (e) {
      this.change(entry, { error: errorText(e) });
    } finally {
      this.busy.set(false);
    }
  }
}
