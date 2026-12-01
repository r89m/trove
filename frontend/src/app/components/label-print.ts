import { Component, DestroyRef, computed, effect, inject, input, output, signal, untracked } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Api } from '../api/api';
import { listLabelTemplates } from '../api/functions';
import { LabelDefaultOut, LabelTemplateOut } from '../api/models';
import { LabelPreview } from './label-preview';

/** Address of the label PDF. It is opened directly so the browser's own print dialog handles it. */
export function labelPdfUrl(template: string, boxes: string[], locations: string[] = []): string {
  const params = new URLSearchParams({ template });
  for (const code of boxes) params.append('codes', code);
  for (const code of locations) params.append('locations', code);
  return `/api/labels.pdf?${params}`;
}

/**
 * A template to start with, and why (for the hint): by default "Default for <location_name>",
 * or `note` instead when given, e.g. "Last printed with".
 */
export type SuggestedTemplate = Pick<LabelDefaultOut, 'template' | 'location_name'> & { note?: string };

/** How long after opening the PDF to assume it has been fetched, if the page never loses focus. */
const PRINTED_AFTER_MS = 2500;
/** How long coming back to the page still counts as coming back from the PDF. */
const WAIT_FOR_RETURN_MS = 5 * 60_000;

/** Template picker plus a button that opens the label PDF for the given boxes and locations. */
@Component({
  selector: 'app-label-print',
  imports: [FormsModule, LabelPreview, NgTemplateOutlet],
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
          {{ s.note ?? 'Default for ' + s.location_name }}
        } @else {
          {{ s.note ?? 'Default for ' + s.location_name }}: {{ nameOf(s.template) }}
        }
      </div>
    }
    @if (boxes().length + locations().length) {
      @if (collapsedPreview()) {
        <details class="preview" (toggle)="previewOpen.set($any($event.target).open)">
          <summary>Preview</summary>
          @if (previewOpen()) {
            <ng-container *ngTemplateOutlet="preview" />
          }
        </details>
      } @else {
        <div class="preview"><ng-container *ngTemplateOutlet="preview" /></div>
      }
    }
    <ng-template #preview>
      <app-label-preview [template]="template()" [pageSize]="chosen()" [boxes]="boxes()" [locations]="locations()" />
    </ng-template>
  `,
  styles: `
    .hint { margin-top: 4px; }
    .preview { margin-top: 10px; }
    summary { cursor: pointer; color: var(--muted); }
    details[open] summary { margin-bottom: 8px; }
  `,
})
export class LabelPrint {
  readonly boxes = input<string[]>([]);
  readonly locations = input<string[]>([]);
  /** Preselected when given (it can still be changed); without one the first template is. */
  readonly suggested = input<SuggestedTemplate | null>(null);
  /** Put the preview behind a "Preview" disclosure (fetched only when opened), for pages with several. */
  readonly collapsedPreview = input(false);
  protected readonly previewOpen = signal(false);
  readonly templates = signal<LabelTemplateOut[]>([]);
  readonly template = signal('');
  // By slug, so reloading the same box or location does not undo a template picked by hand.
  private suggestedSlug = computed(() => this.suggested()?.template ?? null);
  /**
   * After the PDF was opened, once it has probably been fetched (and so recorded as printed): on
   * coming back to this page from the PDF's tab or window, or after a short while if it opened
   * without this page losing focus. Fired again on each return for a few minutes, since the PDF
   * may load late.
   */
  readonly printed = output<void>();
  private waitUntil = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor() {
    const back = () => {
      if (Date.now() < this.waitUntil && document.visibilityState === 'visible') this.printed.emit();
    };
    window.addEventListener('focus', back);
    document.addEventListener('visibilitychange', back);
    inject(DestroyRef).onDestroy(() => {
      window.removeEventListener('focus', back);
      document.removeEventListener('visibilitychange', back);
      clearTimeout(this.timer);
    });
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
    this.waitUntil = Date.now() + WAIT_FOR_RETURN_MS;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.printed.emit(), PRINTED_AFTER_MS);
  }

  protected chosen = computed(() => this.templates().find((t) => t.slug === this.template()) ?? null);

  protected nameOf(slug: string): string {
    return this.templates().find((t) => t.slug === slug)?.name ?? slug;
  }

  /** How many labels of the chosen template fit on one page. */
  perPage(): number {
    return this.templates().find((t) => t.slug === this.template())?.per_page ?? 1;
  }
}
