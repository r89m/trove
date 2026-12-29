import { Component, computed, inject, input, linkedSignal, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { createLocation } from '../api/functions';
import { Kind, LocationDetail } from '../api/models';
import { KIND } from '../api/models/kind-array';
import { BatchThing } from '../print-batch';
import { errorText } from '../session';
import { BatchToggle } from './batch-toggle';

/** As long as a location's name can be. */
const MAX_NAME = 100;

/**
 * "Add a location inside" on a location's page: one child location, e.g. a unit in a room. It starts
 * without a slot, to be numbered or placed in the grid like anything else here. Emits `added` once it exists.
 */
@Component({
  selector: 'app-add-location',
  imports: [BatchToggle, FormsModule, RouterLink],
  template: `
    <details class="card" [open]="open()" (toggle)="open.set($any($event.target).open)">
      <summary><h2>Add a location inside</h2></summary>
      <form class="stack" (ngSubmit)="add()">
        <div class="row">
          <input class="grow" name="name" aria-label="Name" placeholder="Name, e.g. Tool unit" required [attr.maxlength]="maxName"
            [ngModel]="name()" (ngModelChange)="name.set($event)" />
          <select class="grow" name="kind" aria-label="Kind" [ngModel]="kind()" (ngModelChange)="kind.set($event)">
            @for (k of kinds; track k) {
              <option [value]="k">{{ k[0].toUpperCase() + k.slice(1) }}</option>
            }
          </select>
        </div>
        @if (warning()) {
          <p class="warn">{{ warning() }}</p>
        }
        @if (error()) {
          <p class="error">{{ error() }}</p>
        }
        @if (done(); as d) {
          <p class="done">
            <span class="muted">Added {{ d.name }}.</span>
            <a [routerLink]="['/location', d.code]">Open it</a>
            <app-batch-toggle [things]="d.things" />
          </p>
        }
        <div><button class="primary" [disabled]="busy() || !cleanName()">Add</button></div>
      </form>
    </details>
  `,
  styles: `
    summary { cursor: pointer; }
    summary h2 { display: inline; margin: 0; }
    details[open] summary { margin-bottom: 10px; }
    .warn { margin: 0; color: var(--warn); }
    .done { margin: 0; display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: center; }
    .done a { font-weight: 600; }
  `,
})
export class AddLocation {
  private api = inject(Api);
  readonly location = input.required<LocationDetail>();
  readonly added = output();
  protected readonly kinds = KIND;
  protected readonly maxName = MAX_NAME;

  /** Changes only on moving to another location (or a change of kind), not each time this one is fetched again. */
  private parent = computed(() => ({ code: this.location().code, kind: this.location().kind }), {
    equal: (a, b) => a.code === b.code && a.kind === b.kind,
  });

  protected open = signal(false);
  protected name = signal('');
  /** What usually goes in here, as the Locations page suggests; follows the location until changed by hand. */
  protected kind = linkedSignal<Kind>(() => (this.parent().kind === 'room' ? 'unit' : 'drawer'));
  protected busy = signal(false);
  protected error = signal('');
  /** What was just added, with the label it would print with; cleared on another location, e.g. after "Open it". */
  protected done = linkedSignal<unknown, { name: string; code: string; things: BatchThing[] } | null>({
    source: this.parent,
    computation: () => null,
  });

  /** The name as it will be saved: trimmed, with single spaces. */
  protected cleanName = computed(() => this.name().trim().replace(/\s+/g, ' '));

  /** Worth knowing, but does not stop the adding: the name is already in use here. */
  protected warning = computed(() => {
    const name = this.cleanName();
    const here = this.location().slots.some((s) => s.name.trim().toLowerCase() === name.toLowerCase());
    return name && here ? `Already here: ${name}. It would be added again.` : '';
  });

  protected async add() {
    const name = this.cleanName();
    if (!name || this.busy()) return;
    this.busy.set(true);
    this.done.set(null);
    try {
      const created = await this.api.invoke(createLocation, {
        body: { name, kind: this.kind(), parent_id: this.location().id },
      });
      this.error.set('');
      this.name.set('');
      this.done.set({
        name: created.name, code: created.code,
        things: [{ type: 'location', code: created.code, template: null }],
      });
      this.added.emit();
    } catch (e) {
      this.error.set(errorText(e));
    } finally {
      this.busy.set(false);
    }
  }
}
