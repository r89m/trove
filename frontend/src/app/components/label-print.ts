import { Component, DestroyRef, computed, effect, inject, input, output, signal, untracked } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { listLabelTemplates } from '../api/functions';
import { LabelDefaultOut, LabelTemplateOut } from '../api/models';
import { PrintBatch } from '../print-batch';
import { BatchToggle } from './batch-toggle';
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

/**
 * Why nothing is preselected, said under the select when there is no suggestion: `text`, then the
 * location where a default could be set (linked to its Settings tab), if there is one.
 */
export interface NoDefault {
  text: string;
  location?: { name: string; code: string };
}

/** How long after opening the PDF to assume it has been fetched, if the page never loses focus. */
const PRINTED_AFTER_MS = 2500;
/** How long coming back to the page still counts as coming back from the PDF. */
const WAIT_FOR_RETURN_MS = 5 * 60_000;

/** Template picker plus a button that opens the label PDF for the given boxes and locations. */
@Component({
  selector: 'app-label-print',
  imports: [BatchToggle, FormsModule, LabelPreview, NgTemplateOutlet, RouterLink],
  template: `
    <div class="row">
      <select class="grow" [ngModel]="template()" (ngModelChange)="pick($event)" aria-label="Label template">
        @for (t of templates(); track t.slug) {
          <option [value]="t.slug">{{ t.name }}</option>
        }
      </select>
      <button class="primary" (click)="open()" [disabled]="!template() || !(boxes().length + locations().length)">Open PDF</button>
    </div>
    @if (template() && batchThings().length) {
      <div class="row batch">
        <app-batch-toggle [things]="batchThings()" />
        @if (otherTemplates(); as other) {
          <span class="muted">Also in the batch with {{ other }}</span>
        }
      </div>
    }
    @if (suggested(); as s) {
      <div class="muted hint">
        @if (template() === s.template) {
          {{ s.note ?? 'Default for ' + s.location_name }}
        } @else {
          {{ s.note ?? 'Default for ' + s.location_name }}: {{ nameOf(s.template) }}
        }
      </div>
    } @else if (noDefault(); as n) {
      <div class="muted hint">
        {{ n.text }}
        @if (n.location; as l) {
          <a [routerLink]="['/location', l.code]" [queryParams]="{ tab: 'settings' }">{{ l.name }}</a>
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
    .batch { margin-top: 8px; }
    .preview { margin-top: 10px; }
    summary { cursor: pointer; color: var(--muted); }
    details[open] summary { margin-bottom: 8px; }
  `,
})
export class LabelPrint {
  readonly boxes = input<string[]>([]);
  readonly locations = input<string[]>([]);
  /**
   * Preselected when given, and again whenever it changes, until a template is picked by hand.
   * Without one the first template is (also when a suggestion goes away), so a template left over
   * from an earlier suggestion never looks like a default.
   */
  readonly suggested = input<SuggestedTemplate | null>(null);
  /** Shown instead of the suggestion's hint when there is none, saying why. */
  readonly noDefault = input<NoDefault | null>(null);
  /** Put the preview behind a "Preview" disclosure (fetched only when opened), for pages with several. */
  readonly collapsedPreview = input(false);
  protected readonly previewOpen = signal(false);
  readonly templates = signal<LabelTemplateOut[]>([]);
  readonly template = signal('');
  /** Whether the template was picked by hand, which suggestions then leave alone. */
  private picked = false;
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
        const exists = (s: string | null) => !!s && templates.some((t) => t.slug === s);
        if (this.picked && exists(this.template())) return;
        this.template.set(exists(slug) ? slug! : (templates[0]?.slug ?? ''));
      });
    });
  }

  protected pick(slug: string) {
    this.picked = true;
    this.template.set(slug);
  }

  open() {
    window.open(labelPdfUrl(this.template(), this.boxes(), this.locations()), '_blank', 'noopener');
    this.waitUntil = Date.now() + WAIT_FOR_RETURN_MS;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.printed.emit(), PRINTED_AFTER_MS);
  }

  private batch = inject(PrintBatch);
  /** What "Add to print batch" adds: everything here, with the template chosen above. */
  protected batchThings = computed(() => [
    ...this.boxes().map((code) => ({ type: 'box' as const, code, template: this.template() })),
    ...this.locations().map((code) => ({ type: 'location' as const, code, template: this.template() })),
  ]);
  /** For a single label: the other templates it is in the batch with, if any. */
  protected otherTemplates = computed(() => {
    const things = this.batchThings();
    if (things.length !== 1) return '';
    const names = this.batch
      .entriesFor(things[0].type, things[0].code)
      .filter((e) => e.template !== this.template())
      .map((e) => e.template_name ?? 'no template');
    return names.join(', ');
  });

  protected chosen = computed(() => this.templates().find((t) => t.slug === this.template()) ?? null);

  protected nameOf(slug: string): string {
    return this.templates().find((t) => t.slug === slug)?.name ?? slug;
  }

  /** How many labels of the chosen template fit on one page. */
  perPage(): number {
    return this.templates().find((t) => t.slug === this.template())?.per_page ?? 1;
  }
}
