import { Component, computed, inject, input } from '@angular/core';
import { BatchThing, PrintBatch } from '../print-batch';

/**
 * "Add to print batch" for one or more boxes and locations, each with the template to print it with
 * (null: the one it would print with now). Once they are all in the batch it says so, and pressing
 * it again takes them out.
 */
@Component({
  selector: 'app-batch-toggle',
  template: `
    <button type="button" [class.small]="small()" [class.in]="allIn()" [attr.aria-pressed]="allIn()" [disabled]="!things().length || batch.busy()"
      [title]="allIn() ? 'In the print batch: press to take ' + (things().length === 1 ? 'it' : 'them') + ' out' : 'Add to the print batch, to print later with other labels'"
      (click)="toggle()">
      @if (allIn()) {
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
        {{ small() ? 'In batch' : 'In print batch' }}
      } @else {
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
        @if (small()) {
          Batch
        } @else if (someIn()) {
          Add the other {{ missing().length }} to print batch
        } @else if (things().length > 1) {
          Add {{ things().length }} to print batch
        } @else {
          Add to print batch
        }
      }
    </button>
  `,
  styles: `
    :host { display: inline-block; }
    button { display: inline-flex; gap: 6px; align-items: center; white-space: nowrap; }
    button.in { border-color: var(--accent); color: var(--accent); font-weight: 600; }
    button.small { padding: 4px 8px; font-size: .85rem; min-height: 32px; }
    svg { width: 16px; height: 16px; flex: none; fill: none; stroke: currentColor; stroke-width: 2.5; stroke-linecap: round; stroke-linejoin: round; }
  `,
})
export class BatchToggle {
  protected batch = inject(PrintBatch);
  readonly things = input.required<BatchThing[]>();
  /** A compact button for lists: "Batch" / "In batch". */
  readonly small = input(false);

  protected missing = computed(() => this.things().filter((t) => !this.batch.contains(t)));
  protected allIn = computed(() => this.things().length > 0 && this.missing().length === 0);
  protected someIn = computed(() => this.missing().length > 0 && this.missing().length < this.things().length);

  protected toggle() {
    if (this.allIn()) this.batch.removeThings(this.things());
    else this.batch.add(this.missing());
  }
}
