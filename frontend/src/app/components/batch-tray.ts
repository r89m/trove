import { Component, DestroyRef, ElementRef, computed, effect, inject, signal, viewChild } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { listLabelTemplates } from '../api/functions';
import { BatchEntryOut, BatchGroupOut, LabelTemplateOut } from '../api/models';
import { PrintBatch, plural, stockText } from '../print-batch';

/** A group of the expanded tray: labels cut the same way, sharing sheets. */
interface ShownGroup {
  group: BatchGroupOut;
  entries: BatchEntryOut[];
  /** The designs it mixes, when more than one. */
  designs: string[];
}

/**
 * The print batch along the bottom of every signed-in page while it holds anything: how many labels
 * on how many sheets, Print and Clear, and, opened, the labels grouped by sheet to change or remove.
 * The page is padded at the bottom by the bar's height (the --batch-tray property), so nothing hides
 * behind it.
 */
@Component({
  selector: 'app-batch-tray',
  imports: [RouterLink],
  host: { '(document:keydown.escape)': 'open.set(false)' },
  template: `
    @if (shown()) {
      <div class="tray" role="region" aria-label="Print batch">
        @if (open() && batch.count()) {
          <div class="panel" id="batch-panel">
            <div class="head">
              <h2>Print batch</h2>
              <button class="link" (click)="open.set(false)">Close</button>
            </div>
            <p class="muted">
              {{ summary() }}. Labels of the same size share sheets, even with different designs.
            </p>
            @for (g of groups(); track $index) {
              <section>
                <h3>{{ sheetText(g.group) }}</h3>
                <p class="muted">
                  {{ plural(g.group.sheets, 'sheet') }}@if (g.group.empty_spaces) {, {{ plural(g.group.empty_spaces, 'empty space') }} on the last sheet}
                  @if (g.designs.length > 1) { · shared by {{ g.designs.join(' and ') }} }
                </p>
                <ul class="plain">
                  @for (e of g.entries; track e.id) {
                    <li>
                      <div class="what">
                        <a [routerLink]="[e.type === 'box' ? '/box' : '/location', e.code]" (click)="open.set(false)">{{ e.name }}</a>
                        <span class="code">{{ e.code }}</span>
                        @if (e.location_path) { <span class="muted path">{{ e.location_path }}</span> }
                        @if (e.template_fallback) { <span class="muted path">Its design was deleted: printing with its default.</span> }
                      </div>
                      <span class="controls">
                      <select [value]="e.template ?? ''" (change)="change(e, $event)" [attr.aria-label]="'Label design for ' + e.name" [disabled]="batch.busy()">
                        @for (t of templates(); track t.slug) {
                          <option [value]="t.slug" [selected]="t.slug === e.template">{{ t.name }}</option>
                        }
                      </select>
                      <button class="link danger remove" (click)="batch.removeIds([e.id])" [attr.aria-label]="'Remove ' + e.name" title="Remove" [disabled]="batch.busy()">
                        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" /></svg>
                      </button>
                      </span>
                    </li>
                  }
                </ul>
              </section>
            }
            @if (unprintable().length) {
              <p class="error">No label design to print {{ unprintable().map(nameOf).join(', ') }} with.</p>
            }
            @if (stocks().length > 1) {
              <div class="stocks">
                <p class="muted">
                  The PDF has pages of {{ stocks().length }} sizes, each the size of its stock. To load one stock at a time, print one size:
                </p>
                <div class="row">
                  @for (s of stocks(); track s.stock) {
                    <button (click)="print(s.stock)">Only {{ stockText(s.stock) }} ({{ plural(s.sheets, 'sheet') }})</button>
                  }
                </div>
              </div>
            }
          </div>
        }

        <div class="bar" #bar>
          @if (!batch.count() && batch.justCleared(); as c) {
            <span class="grow">Print batch cleared ({{ plural(c.labels, 'label') }}).</span>
            <button (click)="batch.restore()" [disabled]="batch.busy()">Undo</button>
            <button class="link" (click)="batch.forgetUndo()" aria-label="Dismiss" title="Dismiss">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" /></svg>
            </button>
          } @else if (batch.askAfterPrint()) {
            <span class="grow">Did they all print? Clear the batch, or keep it to try again.</span>
            <span class="actions">
              <button (click)="batch.askAfterPrint.set(false)">Keep</button>
              <button class="primary" (click)="clear()" [disabled]="batch.busy()">Clear the batch</button>
            </span>
          } @else {
            <button class="summary" (click)="open.set(!open())" [attr.aria-expanded]="open()" aria-controls="batch-panel">
              <svg class="chevron" [class.up]="!open()" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
              <span class="text">
                <strong>Print batch</strong>
                <span class="muted">{{ summary() }}</span>
              </span>
            </button>
            <span class="actions">
              <button class="link danger" (click)="clear()" [disabled]="batch.busy()">Clear</button>
              <button class="primary" (click)="print()" [disabled]="!(batch.state()?.sheets)">Print</button>
            </span>
          }
        </div>
        @if (batch.error()) {
          <p class="error problem">{{ batch.error() }}</p>
        }
      </div>
    }
  `,
  styles: `
    .tray {
      position: fixed; left: 0; right: 0; bottom: 0; z-index: 20;
      display: flex; flex-direction: column; pointer-events: none;
    }
    .tray > * { pointer-events: auto; }
    .bar, .panel, .problem {
      width: 100%; max-width: 860px; margin: 0 auto; background: var(--card); border: 1px solid var(--line);
    }
    .bar {
      display: flex; gap: 8px; align-items: center; min-height: 56px;
      padding: 6px max(10px, env(safe-area-inset-right)) calc(6px + env(safe-area-inset-bottom)) max(10px, env(safe-area-inset-left));
      border-bottom: 0; border-radius: 12px 12px 0 0; box-shadow: 0 -4px 18px rgb(0 0 0 / .12);
    }
    .panel + .bar { border-radius: 0; box-shadow: none; }
    .bar .grow { flex: 1; min-width: 0; }
    .summary {
      flex: 1; min-width: 0; display: flex; gap: 8px; align-items: center; padding: 6px 4px; border: 0; background: none; text-align: left;
    }
    .summary .text { display: grid; min-width: 0; line-height: 1.25; }
    .summary .muted { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .actions { display: flex; gap: 6px; align-items: center; flex: none; }
    svg { width: 18px; height: 18px; flex: none; fill: none; stroke: currentColor; stroke-width: 2.2; stroke-linecap: round; stroke-linejoin: round; }
    .chevron { color: var(--muted); transition: transform .15s; }
    .chevron.up { transform: rotate(180deg); }
    .panel {
      max-height: min(65dvh, 560px); overflow: auto; overscroll-behavior: contain; padding: 12px 14px 8px;
      border-bottom: 0; border-radius: 12px 12px 0 0; box-shadow: 0 -6px 24px rgb(0 0 0 / .18);
    }
    .head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    .head h2 { margin: 0; }
    .panel > p { margin: 4px 0 8px; }
    section { padding-top: 8px; margin-top: 8px; border-top: 1px solid var(--line); }
    h3 { font-size: 1rem; margin: 0; }
    section > p { margin: 2px 0 4px; }
    li { flex-wrap: wrap; }
    .what { flex: 1 1 12em; min-width: 0; overflow-wrap: anywhere; }
    .what .code { margin-left: 6px; }
    .path { display: block; }
    .controls { flex: 1 1 11em; max-width: 19em; min-width: 0; display: flex; gap: 4px; align-items: center; }
    .controls select { flex: 1; width: auto; min-width: 0; padding: 6px 8px; }
    .remove { padding: 8px; min-width: 36px; min-height: 36px; display: grid; place-items: center; }
    .stocks { padding-top: 8px; margin-top: 8px; border-top: 1px solid var(--line); }
    .stocks p { margin: 0 0 6px; }
    .problem { margin: 0 auto; padding: 4px 14px 8px; border-top: 0; }
  `,
})
export class BatchTray {
  protected batch = inject(PrintBatch);
  private api = inject(Api);
  protected open = signal(false);
  protected templates = signal<LabelTemplateOut[]>([]);
  private bar = viewChild<ElementRef<HTMLElement>>('bar');
  protected plural = plural;
  protected stockText = stockText;

  protected shown = computed(() => this.batch.count() > 0 || !!this.batch.justCleared() || this.unprintable().length > 0);
  protected stocks = computed(() => this.batch.state()?.stocks ?? []);
  protected unprintable = computed(() => this.batch.entries().filter((e) => !e.template));

  protected summary = computed(() => {
    const s = this.batch.state();
    if (!s) return '';
    return `${plural(s.labels, 'label')} on ${plural(s.sheets, 'sheet')}`;
  });

  protected groups = computed<ShownGroup[]>(() => {
    const byId = new Map(this.batch.entries().map((e) => [e.id, e]));
    return (this.batch.state()?.groups ?? []).map((group) => {
      const entries = group.entries.map((id) => byId.get(id)!).filter((e) => e);
      return { group, entries, designs: [...new Set(entries.map((e) => e.template_name ?? ''))] };
    });
  });

  constructor() {
    // Pads the page by the bar's height while it is shown, so the end of every page can be reached.
    const root = document.documentElement;
    const observer = new ResizeObserver(() => this.pad());
    effect(() => {
      const bar = this.bar()?.nativeElement;
      observer.disconnect();
      if (bar) observer.observe(bar);
      this.pad();
    });
    inject(DestroyRef).onDestroy(() => {
      observer.disconnect();
      root.style.removeProperty('--batch-tray');
    });
    // The designs, for changing one entry's: fetched the first time the list is opened.
    effect(() => {
      if (this.open() && !this.templates().length) this.api.invoke(listLabelTemplates).then((t) => this.templates.set(t));
    });
    effect(() => {
      if (!this.batch.count()) this.open.set(false);
    });
  }

  private pad() {
    const bar = this.bar()?.nativeElement;
    const height = bar?.isConnected ? bar.getBoundingClientRect().height : 0;
    document.documentElement.style.setProperty('--batch-tray', `${Math.ceil(height)}px`);
  }

  protected sheetText(g: BatchGroupOut): string {
    const label = `${g.label_width_mm} × ${g.label_height_mm} mm`;
    if (g.per_page === 1) return `${stockText(`${g.page_width_mm}x${g.page_height_mm}`)}, one label a sheet`;
    return `${stockText(`${g.page_width_mm}x${g.page_height_mm}`)} sheets, ${g.per_page} labels of ${label}`;
  }

  protected nameOf = (e: BatchEntryOut) => e.name;

  protected change(e: BatchEntryOut, event: Event) {
    const slug = (event.target as HTMLSelectElement).value;
    if (slug && slug !== e.template) this.batch.change(e.id, slug);
  }

  protected print(stock?: string) {
    this.open.set(false);
    this.batch.print(stock);
  }

  protected clear() {
    this.open.set(false);
    this.batch.clear();
  }
}
