import { Component, computed, effect, inject, input, signal, untracked } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api/api';
import { listLabelTemplates } from '../api/functions';
import { LabelDefaultOut, LabelTemplateOut } from '../api/models';

/** Address of the label PDF. It is opened directly so the browser's own print dialog handles it. */
export function labelPdfUrl(template: string, boxes: string[], locations: string[] = []): string {
  const params = new URLSearchParams({ template });
  for (const code of boxes) params.append('codes', code);
  for (const code of locations) params.append('locations', code);
  return `/api/labels.pdf?${params}`;
}

/** A default template to start with, and the location it comes from (for the hint). */
export type SuggestedTemplate = Pick<LabelDefaultOut, 'template' | 'location_name'>;

/** Template picker plus a button that opens the label PDF for the given boxes and locations. */
@Component({
  selector: 'app-label-print',
  imports: [FormsModule],
  template: `
    <div class="row">
      <select class="grow" [ngModel]="template()" (ngModelChange)="template.set($event)" aria-label="Label template">
        @for (t of templates(); track t.slug) {
          <option [value]="t.slug">{{ t.name }}</option>
        }
      </select>
      <button class="primary" (click)="open()" [disabled]="!template() || !(boxes().length + locations().length)">Open PDF</button>
    </div>
    @if (suggested(); as s) {
      <div class="muted hint">
        @if (template() === s.template) {
          Default for {{ s.location_name }}
        } @else {
          Default for {{ s.location_name }}: {{ nameOf(s.template) }}
        }
      </div>
    }
  `,
  styles: `.hint { margin-top: 4px; }`,
})
export class LabelPrint {
  readonly boxes = input<string[]>([]);
  readonly locations = input<string[]>([]);
  /** Preselected when given (it can still be changed); without one the first template is. */
  readonly suggested = input<SuggestedTemplate | null>(null);
  readonly templates = signal<LabelTemplateOut[]>([]);
  readonly template = signal('');
  // By slug, so reloading the same box or location does not undo a template picked by hand.
  private suggestedSlug = computed(() => this.suggested()?.template ?? null);

  constructor() {
    inject(Api)
      .invoke(listLabelTemplates)
      .then((t) => this.templates.set(t));
    effect(() => {
      const templates = this.templates();
      const slug = this.suggestedSlug();
      untracked(() => {
        if (slug && templates.some((t) => t.slug === slug)) this.template.set(slug);
        else if (!templates.some((t) => t.slug === this.template())) this.template.set(templates[0]?.slug ?? '');
      });
    });
  }

  open() {
    window.open(labelPdfUrl(this.template(), this.boxes(), this.locations()), '_blank', 'noopener');
  }

  protected nameOf(slug: string): string {
    return this.templates().find((t) => t.slug === slug)?.name ?? slug;
  }

  /** How many labels of the chosen template fit on one page. */
  perPage(): number {
    return this.templates().find((t) => t.slug === this.template())?.per_page ?? 1;
  }
}
