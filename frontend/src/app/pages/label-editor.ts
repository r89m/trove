import { Component, DestroyRef, computed, effect, inject, input, signal, untracked } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { Api } from '../api/api';
import { createLabelDesign, getLabelTemplate, updateLabelDesign } from '../api/functions';
import { LabelTemplateIn } from '../api/models';
import { LabelPreview } from '../components/label-preview';
import { EditorCanvas, Sample } from '../components/label-editor/editor-canvas';
import { EditorStore } from '../components/label-editor/editor-store';
import { ElementList } from '../components/label-editor/element-list';
import { ElementProps } from '../components/label-editor/element-props';
import { PRESETS, designBody, docFrom, newDoc } from '../components/label-editor/geometry';
import { problemText } from '../components/label-editor/problems';
import { SamplePicker } from '../components/label-editor/sample-picker';
import { Session, errorText } from '../session';

/** The editor needs room for its three panels; narrower screens get a note instead. */
const WIDE_ENOUGH = '(min-width: 900px)';

/**
 * The label designer: a new design (`/labels/templates/new?stock=<preset>`) or a saved one by slug.
 * Only templates made here can be edited here; hand-written ones are edited in Django admin.
 */
@Component({
  imports: [RouterLink, LabelPreview, EditorCanvas, ElementList, ElementProps, SamplePicker],
  providers: [EditorStore],
  host: {
    '(document:keydown)': 'key($event)',
    '(window:beforeunload)': 'beforeUnload($event)',
  },
  template: `
    @if (!wideEnough()) {
      <p><a routerLink="/labels/templates">← Label designs</a></p>
      <div class="card">
        <h1>Designing labels needs a larger screen</h1>
        <p class="muted">The label editor needs a window at least 900 pixels wide. Open this page on a computer, or widen the window.</p>
      </div>
    } @else if (!allowed()) {
      <p><a routerLink="/labels">← Labels</a></p>
      <p class="muted">Only those who can edit label templates can design labels.</p>
    } @else if (loadError(); as e) {
      <p><a routerLink="/labels/templates">← Label designs</a></p>
      <div class="card">
        <p class="error">{{ e }}</p>
        @if (handWritten()) {
          <p class="muted">Hand-written templates are HTML and CSS, edited in <a href="/admin/inventory/labeltemplate/">Admin</a>.</p>
        }
      </div>
    } @else if (ready()) {
      <div class="editor">
        <header class="top">
          <a routerLink="/labels/templates" class="back">← Label designs</a>
          <h1>{{ store.settings().name || 'Untitled design' }}</h1>
          @if (store.dirty() || isNew()) {
            <span class="dirty" data-test="dirty">{{ isNew() ? 'Not saved yet' : 'Unsaved changes' }}</span>
          } @else {
            <span class="muted" data-test="saved">Saved</span>
          }
          <span class="grow"></span>
          @if (saveError(); as e) {
            <span class="error save-error" role="alert">{{ e }}</span>
          }
          <button (click)="store.undo()" [disabled]="!store.canUndo()" title="Undo (Ctrl/⌘+Z)">Undo</button>
          <button (click)="store.redo()" [disabled]="!store.canRedo()" title="Redo (Shift+Ctrl/⌘+Z)">Redo</button>
          <button class="primary" (click)="save()" [disabled]="saving() || (!store.dirty() && !isNew())" title="Save (Ctrl/⌘+S)">
            {{ saving() ? 'Saving…' : 'Save' }}
          </button>
        </header>
        <app-sample-picker class="samples" [(samples)]="samples" />
        <aside class="left panel"><app-element-list /></aside>
        <section class="centre"><app-editor-canvas [sample]="samples()[0] ?? null" /></section>
        <aside class="right panel">
          <app-element-props />
          <div class="page">
            <h3>Page preview</h3>
            @if (samples().length) {
              <app-label-preview [definition]="definition()" [boxes]="sampleBoxes()" [locations]="sampleLocations()" />
            } @else {
              <p class="muted">Add a box or location to preview with.</p>
            }
          </div>
        </aside>
      </div>
    }
  `,
  styles: `
    .editor {
      display: grid; gap: 10px 14px;
      grid-template-columns: 260px minmax(0, 1fr) 330px;
      grid-template-rows: auto auto minmax(0, 1fr);
      grid-template-areas: 'top top top' 'left samples right' 'left centre right';
      /* Less the print batch bar, when it is shown along the bottom. */
      height: calc(100dvh - 92px - var(--batch-tray, 0px)); min-height: 560px;
    }
    .top { grid-area: top; display: flex; align-items: center; gap: 8px; min-width: 0; }
    .top h1 { margin: 0 8px 0 6px; font-size: 1.2rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
    .top .grow { flex: 1; }
    .top button { padding: 6px 12px; }
    .back { white-space: nowrap; }
    .dirty { color: var(--warn); font-size: .9rem; white-space: nowrap; }
    .save-error { font-size: .9rem; max-width: 45%; }
    .samples { grid-area: samples; }
    .left { grid-area: left; }
    .centre { grid-area: centre; display: flex; flex-direction: column; min-height: 0; }
    .centre app-editor-canvas { flex: 1; }
    .right { grid-area: right; display: grid; gap: 14px; align-content: start; }
    .panel { overflow: auto; min-height: 0; background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 12px; }
    .page h3 { font-size: .95rem; margin: 0 0 6px; }
    .page { border-top: 1px solid var(--line); padding-top: 10px; }
  `,
})
export class LabelEditorPage {
  /** From the route: a saved template's slug, or "new". */
  readonly slug = input.required<string>();
  /** From the query string, for a new design: a preset id such as "100x150-3up". */
  readonly stock = input<string | undefined>();

  protected readonly store = inject(EditorStore);
  private readonly api = inject(Api);
  private readonly router = inject(Router);
  private readonly session = inject(Session);

  protected readonly wideEnough = signal(true);
  protected readonly allowed = computed(() => !!this.session.state()?.can_edit_label_templates);
  protected readonly ready = signal(false);
  protected readonly loadError = signal('');
  protected readonly handWritten = signal(false);
  protected readonly isNew = signal(false);
  protected readonly saving = signal(false);
  protected readonly saveError = signal('');
  protected readonly samples = signal<Sample[]>([]);
  /** The slug being edited; a save of a new design moves the route here without loading it again. */
  private current: string | null = null;

  protected readonly sampleBoxes = computed(() => this.samples().filter((s) => s.type === 'box').map((s) => s.code));
  protected readonly sampleLocations = computed(() => this.samples().filter((s) => s.type === 'location').map((s) => s.code));
  protected readonly definition = computed<LabelTemplateIn>(() => {
    const { name: _name, ...sizes } = this.store.settings();
    return { ...sizes, layout: { elements: this.store.elements() } };
  });

  constructor() {
    const media = window.matchMedia(WIDE_ENOUGH);
    const update = () => this.wideEnough.set(media.matches);
    update();
    media.addEventListener('change', update);
    inject(DestroyRef).onDestroy(() => media.removeEventListener('change', update));
    effect(() => {
      const slug = this.slug();
      const stock = this.stock();
      untracked(() => {
        if (slug !== this.current) this.load(slug, stock);
      });
    });
  }

  private async load(slug: string, stock: string | undefined) {
    this.current = slug;
    this.ready.set(false);
    this.loadError.set('');
    this.handWritten.set(false);
    this.saveError.set('');
    if (slug === 'new') {
      const preset = PRESETS.find((p) => p.id === stock) ?? PRESETS[0];
      this.store.load(newDoc(preset));
      this.isNew.set(true);
      this.ready.set(true);
      return;
    }
    this.isNew.set(false);
    try {
      const t = await this.api.invoke(getLabelTemplate, { slug });
      if (slug !== this.current) return;
      if (!t.has_layout) {
        this.handWritten.set(true);
        this.loadError.set(`“${t.name}” is written by hand, so it cannot be changed in the label editor.`);
        return;
      }
      this.store.load(docFrom(t));
      this.ready.set(true);
    } catch (e) {
      if (slug === this.current) this.loadError.set(errorText(e));
    }
  }

  async save() {
    if (this.saving() || !this.ready()) return;
    this.saving.set(true);
    this.saveError.set('');
    const sent = this.store.doc();
    try {
      const body = designBody(sent);
      const saved = this.isNew()
        ? await this.api.invoke(createLabelDesign, { body })
        : await this.api.invoke(updateLabelDesign, { slug: this.current!, body });
      this.store.markSaved(sent, docFrom(saved));
      if (this.isNew()) {
        this.isNew.set(false);
        this.current = saved.slug;
        await this.router.navigate(['/labels/templates', saved.slug], { replaceUrl: true });
      }
    } catch (e) {
      this.saveError.set(problemText(e, sent.elements));
    } finally {
      this.saving.set(false);
    }
  }

  /** For the route guard: whether it is fine to leave, asking when there are unsaved changes. */
  canLeave(): boolean {
    return !this.ready() || !this.store.dirty() || confirm('Leave without saving your changes to this design?');
  }

  protected beforeUnload(ev: BeforeUnloadEvent) {
    if (this.ready() && this.store.dirty()) {
      ev.preventDefault();
      ev.returnValue = '';
    }
  }

  protected key(ev: KeyboardEvent) {
    if (!this.ready() || !this.wideEnough()) return;
    const mod = ev.ctrlKey || ev.metaKey;
    const k = ev.key.toLowerCase();
    if (mod && k === 's') {
      ev.preventDefault();
      this.save();
      return;
    }
    if (typing(ev.target)) return;
    if (mod && k === 'z') {
      ev.preventDefault();
      if (ev.shiftKey) this.store.redo();
      else this.store.undo();
      return;
    }
    if (mod && k === 'y') {
      ev.preventDefault();
      this.store.redo();
      return;
    }
    const id = this.store.selectedId();
    if (!id) return;
    if (mod && k === 'd') {
      ev.preventDefault();
      this.store.duplicate(id);
    } else if (!mod && (ev.key === 'Delete' || ev.key === 'Backspace')) {
      ev.preventDefault();
      this.store.remove(id);
    } else if (ev.key === 'Escape') {
      this.store.select(null);
    } else if (!mod && ev.key.startsWith('Arrow')) {
      ev.preventDefault();
      const step = ev.shiftKey ? 0.1 : 1;
      const dx = ev.key === 'ArrowLeft' ? -step : ev.key === 'ArrowRight' ? step : 0;
      const dy = ev.key === 'ArrowUp' ? -step : ev.key === 'ArrowDown' ? step : 0;
      this.store.nudge(id, dx, dy);
    }
  }
}

/** Whether a key press goes to a text field (or list), where keys keep their usual meaning. */
function typing(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return true;
  return target instanceof HTMLInputElement && !['checkbox', 'radio', 'button', 'submit', 'range'].includes(target.type);
}
