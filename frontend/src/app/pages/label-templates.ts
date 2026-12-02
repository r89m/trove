import { Component, computed, inject, signal } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { deleteLabelDesign, duplicateLabelDesign, listLabelTemplates } from '../api/functions';
import { LabelTemplateOut } from '../api/models';
import { PRESETS, fit } from '../components/label-editor/geometry';
import { Session, errorText } from '../session';

/** The label templates: designs made in the label editor, and hand-written ones (edited in admin). */
@Component({
  imports: [RouterLink],
  template: `
    <p><a routerLink="/labels">← Print labels</a></p>
    <h1>Label designs</h1>
    @if (!allowed()) {
      <p class="muted">Only those who can edit label templates can design labels.</p>
    } @else {
      <div class="card stack">
        <h2>New design</h2>
        <div class="row">
          <select class="grow" [value]="stock()" (change)="stock.set($any($event.target).value)" aria-label="Label stock">
            @for (p of presets; track p.id) {
              <option [value]="p.id">{{ p.name }}</option>
            }
          </select>
          <a class="button primary" [routerLink]="['/labels/templates', 'new']" [queryParams]="{ stock: stock() }">New design</a>
        </div>
        @if (narrow()) {
          <p class="muted">Designing labels needs a larger screen, at least 900 pixels wide.</p>
        }
      </div>
      @if (error(); as e) {
        <p class="error">{{ e }}</p>
      }
      <div class="card">
        <ul class="plain">
          @for (t of templates(); track t.slug) {
            <li>
              <span class="sheet" [style.--pw]="t.page_width_mm" [style.--ph]="t.page_height_mm" aria-hidden="true">
                @for (_ of cells(t); track $index) {
                  <span [style.width.%]="(t.label_width_mm / t.page_width_mm) * 100" [style.height.%]="(t.label_height_mm / t.page_height_mm) * 100"></span>
                }
              </span>
              <span class="grow">
                <span class="name">{{ t.name }}</span>
                <span class="muted block">
                  Page {{ t.page_width_mm }}×{{ t.page_height_mm }} mm · label {{ t.label_width_mm }}×{{ t.label_height_mm }} mm ·
                  {{ t.per_page }} per page
                  @if (t.default_for) {
                    · default for {{ t.default_for }} {{ t.default_for === 1 ? 'location' : 'locations' }}
                  }
                </span>
                @if (t.has_layout) {
                  <span class="badge">Designed here</span>
                } @else {
                  <span class="badge plain">Hand-written · edit in <a href="/admin/inventory/labeltemplate/">Admin</a></span>
                }
                @if (t.qr_glyph) {
                  <span class="badge plain" data-test="glyph" title="A box or a map pin in the middle of the QR code">QR glyph</span>
                }
              </span>
              @if (t.has_layout) {
                <a [routerLink]="['/labels/templates', t.slug]" class="action">Edit</a>
                <button class="link" (click)="duplicate(t)">Duplicate</button>
                <button class="link danger" (click)="remove(t)">Delete</button>
              }
            </li>
          } @empty {
            <li class="muted">No label templates yet.</li>
          }
        </ul>
      </div>
    }
  `,
  styles: `
    a.button { display: inline-block; padding: 10px 14px; border-radius: 8px; text-decoration: none; }
    a.button.primary { background: var(--accent); color: var(--accent-text); font-weight: 600; }
    ul.plain li { align-items: flex-start; padding: 10px 0; }
    .name { font-weight: 600; }
    .block { display: block; }
    .badge { display: inline-block; margin-top: 4px; padding: 1px 8px; border-radius: 999px; font-size: .8rem; background: color-mix(in srgb, var(--accent) 15%, var(--card)); color: var(--accent); }
    .badge.plain { background: var(--bg); color: var(--muted); }
    .action { padding: 4px 6px; }
    button.danger { color: var(--danger); }
    /* The page with its labels tiled on it, to scale. */
    .sheet {
      flex: none; display: flex; flex-wrap: wrap; align-content: flex-start;
      width: calc(56px * var(--pw) / max(var(--pw), var(--ph))); aspect-ratio: var(--pw) / var(--ph);
      background: #fff; border: 1px solid var(--line); box-shadow: 0 1px 3px rgb(0 0 0 / .15); overflow: hidden;
    }
    .sheet span { border: 1px dashed #9ab; box-sizing: border-box; }
  `,
})
export class LabelTemplatesPage {
  private readonly api = inject(Api);
  private readonly router = inject(Router);
  private readonly session = inject(Session);
  protected readonly presets = PRESETS;
  protected readonly stock = signal(PRESETS[0].id);
  protected readonly templates = signal<LabelTemplateOut[]>([]);
  protected readonly error = signal('');
  protected readonly allowed = computed(() => !!this.session.state()?.can_edit_label_templates);
  protected readonly narrow = signal(!window.matchMedia('(min-width: 900px)').matches);

  constructor() {
    this.load();
  }

  private async load() {
    try {
      // Designs first, then the hand-written ones, each by name.
      const all = await this.api.invoke(listLabelTemplates);
      this.templates.set([...all.filter((t) => t.has_layout), ...all.filter((t) => !t.has_layout)]);
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  protected cells(t: LabelTemplateOut): number[] {
    const { cols, rows } = fit(t);
    return Array.from({ length: Math.min(cols * rows, 60) });
  }

  protected async duplicate(t: LabelTemplateOut) {
    try {
      const copy = await this.api.invoke(duplicateLabelDesign, { slug: t.slug });
      this.error.set('');
      await this.router.navigate(['/labels/templates', copy.slug]);
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  protected async remove(t: LabelTemplateOut) {
    const used = t.default_for
      ? ` ${t.default_for} ${t.default_for === 1 ? 'location uses' : 'locations use'} it as the default label template;` +
        ' they will use the default from further up instead, or none.'
      : '';
    if (!confirm(`Delete the design “${t.name}”?${used} Labels already printed with it will show as out of date.`)) return;
    try {
      await this.api.invoke(deleteLabelDesign, { slug: t.slug });
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
    await this.load();
  }
}
