import { Component, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api/api';
import { listLabelTemplates } from '../api/functions';
import { LabelTemplateOut } from '../api/models';

/** Address of the label PDF. It is opened directly so the browser's own print dialog handles it. */
export function labelPdfUrl(template: string, boxes: string[], locations: string[] = []): string {
  const params = new URLSearchParams({ template });
  for (const code of boxes) params.append('codes', code);
  for (const code of locations) params.append('locations', code);
  return `/api/labels.pdf?${params}`;
}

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
  `,
})
export class LabelPrint {
  readonly boxes = input<string[]>([]);
  readonly locations = input<string[]>([]);
  readonly templates = signal<LabelTemplateOut[]>([]);
  readonly template = signal('');

  constructor() {
    inject(Api)
      .invoke(listLabelTemplates)
      .then((t) => {
        this.templates.set(t);
        this.template.set(t[0]?.slug ?? '');
      });
  }

  open() {
    window.open(labelPdfUrl(this.template(), this.boxes(), this.locations()), '_blank', 'noopener');
  }

  /** How many labels of the chosen template fit on one page. */
  perPage(): number {
    return this.templates().find((t) => t.slug === this.template())?.per_page ?? 1;
  }
}
