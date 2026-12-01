import { Component, DestroyRef, computed, effect, inject, input, signal, untracked } from '@angular/core';
import { HttpErrorResponse } from '@angular/common/http';
import { Api } from '../api/api';
import { previewLabelTemplate, previewLabels } from '../api/functions';
import { LabelPreviewOut, LabelTemplateIn } from '../api/models';

/** How long the inputs must stay still before a preview is fetched. */
const DEBOUNCE_MS = 200;

/** A page size in millimetres, to reserve the preview's space before the picture arrives. */
export interface PageSize {
  page_width_mm: number;
  page_height_mm: number;
}

/**
 * Page 1 of the label PDF as it would print, rendered by the server exactly as the PDF is (a PNG of
 * the PDF's first page). Previewing never counts as printing.
 *
 * Give either `template` (a saved template's slug) or `definition` (an unsaved one, e.g. in an editor;
 * only those who may edit templates can preview one). With no boxes or locations nothing is shown.
 */
@Component({
  selector: 'app-label-preview',
  template: `
    @if (wanted()) {
      <figure [style.--w]="size().page_width_mm" [style.--h]="size().page_height_mm">
        <div class="paper" [class.loading]="loading()" [hidden]="!!error() && !loading()">
          @if (preview(); as p) {
            <img [src]="p.image" [alt]="'Preview of page 1 of the labels'" />
          }
        </div>
        <figcaption class="muted">
          @if (error(); as e) {
            {{ e }}
          } @else if (preview(); as p) {
            @if (p.pages > 1) {
              Page 1 of {{ p.pages }}
            }
          }
        </figcaption>
      </figure>
    }
  `,
  styles: `
    :host { display: block; }
    figure { margin: 0; display: grid; justify-items: center; gap: 4px; }
    .paper {
      --max-h: 320px;
      /* As wide as fits, but no taller than --max-h: both limits as widths, keeping the page's shape. */
      width: min(100%, calc(var(--max-h) * var(--w) / var(--h)));
      aspect-ratio: var(--w) / var(--h);
      background: #fff; border: 1px solid var(--line); box-shadow: 0 1px 4px rgb(0 0 0 / .18);
      transition: opacity .15s;
    }
    @media (max-width: 600px) { .paper { --max-h: 240px; } }
    .paper.loading { opacity: .55; }
    .paper.loading:empty { background: linear-gradient(100deg, #fff 40%, #f1f1f1 50%, #fff 60%) 0 0 / 200% 100%; animation: shimmer 1.2s linear infinite; opacity: 1; }
    @keyframes shimmer { to { background-position: -200% 0; } }
    .paper[hidden] { display: none; }
    img { display: block; width: 100%; height: 100%; }
    figcaption { min-height: 1.3em; text-align: center; overflow-wrap: anywhere; }
  `,
})
export class LabelPreview {
  /** A saved template's slug. */
  readonly template = input<string | null>(null);
  /** An unsaved template, used instead of `template` when given. */
  readonly definition = input<LabelTemplateIn | null>(null);
  /** The saved template's page size, so the space is reserved before the first picture arrives. */
  readonly pageSize = input<PageSize | null>(null);
  readonly boxes = input<string[]>([]);
  readonly locations = input<string[]>([]);

  protected readonly preview = signal<LabelPreviewOut | null>(null);
  protected readonly loading = signal(false);
  protected readonly error = signal('');

  private api = inject(Api);
  private request = computed(() => {
    const boxes = this.boxes();
    const locations = this.locations();
    const definition = this.definition();
    const template = this.template();
    if (!boxes.length && !locations.length) return null;
    if (definition) return { definition, boxes, locations };
    return template ? { template, boxes, locations } : null;
  });
  // Compared as text so new but equal arrays (a parent re-rendering) do not fetch again.
  private requestKey = computed(() => JSON.stringify(this.request()));
  protected wanted = computed(() => this.request() !== null);
  protected size = computed<PageSize>(() => {
    const d = this.definition();
    if (d) return d;
    const p = this.preview();
    return this.pageSize() ?? p ?? { page_width_mm: 100, page_height_mm: 150 };
  });

  private seq = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      clearTimeout(this.timer);
      this.seq++;
    });
    effect(() => {
      this.requestKey();
      const request = untracked(() => this.request());
      clearTimeout(this.timer);
      const seq = ++this.seq;
      if (!request) {
        this.preview.set(null);
        this.loading.set(false);
        this.error.set('');
        return;
      }
      this.loading.set(true);
      this.timer = setTimeout(() => this.fetch(seq, request), DEBOUNCE_MS);
    });
  }

  private async fetch(
    seq: number,
    r: { template?: string; definition?: LabelTemplateIn; boxes: string[]; locations: string[] },
  ) {
    try {
      const result = r.definition
        ? await this.api.invoke(previewLabelTemplate, {
            body: { template: r.definition, codes: r.boxes, locations: r.locations },
          })
        : await this.api.invoke(previewLabels, { template: r.template!, codes: r.boxes, locations: r.locations });
      if (seq !== this.seq) return; // a newer request has been made since
      this.preview.set(result);
      this.error.set('');
    } catch (e) {
      if (seq !== this.seq) return;
      this.preview.set(null);
      const detail = e instanceof HttpErrorResponse && typeof e.error?.detail === 'string' ? e.error.detail : '';
      this.error.set(detail || 'Preview not available.');
    } finally {
      if (seq === this.seq) this.loading.set(false);
    }
  }
}
