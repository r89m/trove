import { DatePipe } from '@angular/common';
import { Component, computed, input } from '@angular/core';
import { RouterLink } from '@angular/router';
import { LabelChangeOut, LabelStatusOut } from '../api/models';

/** "Position was B2, now C1"; an empty value reads "none". */
export function changeText(c: LabelChangeOut): string {
  const show = (v: string | null) => (v ? v : 'none');
  return `${c.label} was ${show(c.was)}, now ${show(c.now)}`;
}

/** Everything that makes a printed label out of date, as sentences, the template last. */
export function reasons(s: Pick<LabelStatusOut, 'changes' | 'template_changed'>): string[] {
  return [...s.changes.map(changeText), ...(s.template_changed ? ['template changed since printing'] : [])];
}

/** One line under a box's or location's header when its label needs printing, linking to the Label card. */
@Component({
  selector: 'app-label-status-line',
  imports: [RouterLink],
  template: `
    @switch (status().state) {
      @case ('outdated') {
        <a class="line warn" [routerLink]="[]" [queryParams]="{ tab: 'settings' }">
          <span class="dot" aria-hidden="true">!</span>
          <span>Label out of date: {{ first() }}@if (more()) {<span class="more"> +{{ more() }} more</span>}</span>
        </a>
      }
      @case ('never') {
        <a class="line muted" [routerLink]="[]" [queryParams]="{ tab: 'settings' }">No label printed yet</a>
      }
    }
  `,
  styles: `
    :host { display: block; }
    .line { display: flex; gap: 6px; align-items: baseline; margin: -4px 0 12px; text-decoration: none; overflow-wrap: anywhere; }
    .line.muted { color: var(--muted); }
    .line.muted:hover, .warn:hover span:last-child { text-decoration: underline; }
    .warn { color: var(--warn); font-size: .9rem; }
    .dot {
      flex: none; width: 1.15em; height: 1.15em; border-radius: 50%; background: var(--warn); color: var(--card);
      font-weight: 700; font-size: .8rem; line-height: 1.15em; text-align: center;
    }
    .more { white-space: nowrap; }
  `,
})
export class LabelStatusLine {
  readonly status = input.required<LabelStatusOut>();
  private all = computed(() => reasons(this.status()));
  protected first = computed(() => this.all()[0] ?? '');
  protected more = computed(() => Math.max(0, this.all().length - 1));
}

/** In the Label card: when and with what it was last printed, and everything that changed since. */
@Component({
  selector: 'app-label-status-detail',
  imports: [DatePipe],
  template: `
    @if (status(); as s) {
      @if (s.printed_at) {
        <p class="muted">
          Printed {{ s.printed_at | date: 'd MMM y' }} with {{ s.template_name }}@if (!s.template_exists) { (since deleted)}
        </p>
      } @else {
        <p class="muted">No label printed yet.</p>
      }
      @if (s.state === 'outdated') {
        <div class="warn">
          <strong>Out of date: reprint it.</strong>
          <ul>
            @for (r of all(); track $index) {
              <li>{{ r }}</li>
            }
          </ul>
        </div>
      }
    }
  `,
  styles: `
    :host { display: grid; gap: 6px; }
    p { margin: 0; }
    .warn {
      padding: 8px 10px; border-radius: 8px; border: 1px solid var(--warn); color: var(--text);
      background: var(--warn-bg); overflow-wrap: anywhere;
    }
    .warn strong { color: var(--warn); }
    ul { margin: 4px 0 0; padding-left: 1.2em; }
  `,
})
export class LabelStatusDetail {
  readonly status = input.required<LabelStatusOut>();
  protected all = computed(() => reasons(this.status()));
}
