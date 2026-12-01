import { Component, computed, inject } from '@angular/core';
import { CdkDrag, CdkDragDrop, CdkDragHandle, CdkDropList } from '@angular/cdk/drag-drop';
import { EditorStore } from './editor-store';
import { El, FIELDS, FieldName, MAX_ELEMENTS, describe, newElement } from './geometry';

/** The left panel: buttons to add elements, and the elements front to back. */
@Component({
  selector: 'app-element-list',
  imports: [CdkDropList, CdkDrag, CdkDragHandle],
  template: `
    <section>
      <h3>Add</h3>
      <div class="adds">
        <button (click)="add('qr')">QR code</button>
        <button (click)="add('text')">Text</button>
        <button (click)="add('line')">Line</button>
        <button (click)="add('box')">Box</button>
      </div>
      <h4 class="muted">Fields</h4>
      <div class="adds">
        @for (f of fields; track f.name) {
          <button (click)="add(f.name)" [title]="'Text showing the ' + f.label.toLowerCase()">{{ f.label }}</button>
        }
      </div>
      @if (full()) {
        <p class="muted">A design can have at most {{ max }} elements.</p>
      }
    </section>
    <section class="list">
      <h3>Elements <span class="muted">front to back</span></h3>
      <ul class="plain" cdkDropList (cdkDropListDropped)="dropped($event)">
        @for (e of frontToBack(); track e.id; let i = $index) {
          <li cdkDrag [class.sel]="e.id === store.selectedId()" (click)="store.select(e.id)">
            <span class="grip" cdkDragHandle title="Drag to reorder">⋮⋮</span>
            <span class="name">{{ name(e) }}</span>
            @if (e.hide_when_empty) {
              <span class="cond" [title]="'Hidden when ' + e.hide_when_empty + ' is empty'">if {{ e.hide_when_empty }}</span>
            }
            <span class="tools">
              <button class="link" (click)="forward(e, $event)" [disabled]="i === 0" title="Bring forward" aria-label="Bring forward">↑</button>
              <button class="link" (click)="backward(e, $event)" [disabled]="i === frontToBack().length - 1" title="Send backward" aria-label="Send backward">↓</button>
              <button class="link" (click)="duplicate(e, $event)" title="Duplicate (Ctrl/⌘+D)" aria-label="Duplicate">⧉</button>
              <button class="link danger" (click)="remove(e, $event)" title="Delete (Del)" aria-label="Delete">✕</button>
            </span>
          </li>
        } @empty {
          <li class="muted">Nothing on the label yet.</li>
        }
      </ul>
    </section>
  `,
  styles: `
    :host { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; align-content: start; }
    h3 { font-size: .95rem; margin: 0 0 6px; }
    h3 .muted { font-weight: normal; font-size: .8rem; }
    h4 { margin: 8px 0 4px; font-weight: normal; font-size: .8rem; }
    .adds { display: flex; flex-wrap: wrap; gap: 4px; }
    .adds button { padding: 4px 8px; font-size: .85rem; }
    ul.plain li { padding: 3px 4px; gap: 4px; cursor: pointer; border-radius: 6px; background: var(--card); font-size: .9rem; }
    ul.plain li.sel { background: color-mix(in srgb, var(--accent) 16%, var(--card)); }
    .grip { cursor: grab; color: var(--muted); letter-spacing: -2px; padding: 0 2px; }
    .name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .cond { flex: none; max-width: 40%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--muted); font-size: .75rem; }
    .tools { display: flex; flex: none; }
    .tools button { padding: 2px 5px; }
    .tools button.danger { color: var(--danger); }
    .cdk-drag-preview { box-shadow: 0 2px 8px rgb(0 0 0 / .25); }
    .cdk-drag-placeholder { opacity: .3; }
  `,
})
export class ElementList {
  protected readonly store = inject(EditorStore);
  protected readonly fields = FIELDS;
  protected readonly max = MAX_ELEMENTS;
  protected readonly frontToBack = computed(() => [...this.store.elements()].reverse());
  protected readonly full = computed(() => this.store.elements().length >= MAX_ELEMENTS);

  protected name(e: El): string {
    return describe(e);
  }

  add(kind: 'qr' | 'text' | 'line' | 'box' | FieldName) {
    if (this.full()) return;
    const { label_width_mm: lw, label_height_mm: lh } = this.store.settings();
    this.store.add(newElement(kind, lw, lh));
  }

  private index(e: El): number {
    return this.store.elements().findIndex((x) => x.id === e.id);
  }

  protected forward(e: El, ev: Event) {
    ev.stopPropagation();
    const i = this.index(e);
    this.store.reorder(i, i + 1);
  }

  protected backward(e: El, ev: Event) {
    ev.stopPropagation();
    const i = this.index(e);
    this.store.reorder(i, i - 1);
  }

  protected duplicate(e: El, ev: Event) {
    ev.stopPropagation();
    this.store.duplicate(e.id);
  }

  protected remove(e: El, ev: Event) {
    ev.stopPropagation();
    this.store.remove(e.id);
  }

  protected dropped(ev: CdkDragDrop<unknown>) {
    // The list shows front first, the design stores back first.
    const n = this.store.elements().length;
    this.store.reorder(n - 1 - ev.previousIndex, n - 1 - ev.currentIndex);
  }
}
