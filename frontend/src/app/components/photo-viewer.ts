import { Component, ElementRef, computed, effect, inject, input, output, signal, viewChild } from '@angular/core';
import { Api } from '../api/api';
import { deletePhoto } from '../api/functions';
import { PhotoOut } from '../api/models';
import { errorText } from '../session';

/**
 * Photos full size in a dialog, with previous and next (also the arrow keys); open it with `open(i)`.
 * With `removable`, it also has a Remove button, emitting `changed` once a photo is gone: the photo
 * that moves into its place is shown next, and the dialog closes when none are left.
 */
@Component({
  selector: 'app-photo-viewer',
  template: `
    <dialog #viewer class="viewer" [attr.aria-label]="label(at())"
      (keydown)="key($event)" (pointerdown)="pointerDown($event)" (click)="backdropClick($event)" (close)="shown.set(false)">
      @if (shown() && current(); as p) {
        <img [src]="p.url" [alt]="alt(at())" />
        @if (error()) {
          <p class="error">{{ error() }}</p>
        }
        <div class="bar">
          <button (click)="step(-1)" [disabled]="list().length < 2" aria-label="Previous photo">‹ Previous</button>
          <span class="muted count" aria-live="polite">{{ at() + 1 }} of {{ list().length }}</span>
          <button (click)="step(1)" [disabled]="list().length < 2" aria-label="Next photo">Next ›</button>
          @if (removable()) {
            <!-- Not disabled while removing: that would drop focus out of the dialog, and the arrow keys with it. -->
            <button class="danger" (click)="remove(p)" [attr.aria-busy]="removing()">Remove</button>
          }
          <button class="primary" (click)="viewer.close()">Close</button>
        </div>
      }
    </dialog>
  `,
  styles: `
    dialog.viewer {
      width: fit-content; max-width: calc(100vw - 16px); max-height: calc(100dvh - 16px); padding: 0;
      border: 1px solid var(--line); border-radius: 12px; background: var(--card); color: var(--text); overflow: hidden;
    }
    dialog.viewer::backdrop { background: rgb(0 0 0 / .75); }
    .viewer img { display: block; max-width: calc(100vw - 18px); max-height: calc(100dvh - 90px); margin: 0 auto; object-fit: contain; }
    .viewer .error { margin: 8px 8px 0; text-align: center; }
    .bar { display: flex; gap: 8px; align-items: center; padding: 8px; flex-wrap: wrap; justify-content: center; }
    .bar .count { min-width: 4.5em; text-align: center; }
  `,
})
export class PhotoViewer {
  private api = inject(Api);
  readonly photos = input.required<PhotoOut[]>();
  readonly removable = input(false);
  readonly changed = output();
  /** Removed here, hidden at once rather than when the owner has reloaded. */
  private removed = signal<ReadonlySet<number>>(new Set());
  protected list = computed(() => this.photos().filter((p) => !this.removed().has(p.id)));
  private viewer = viewChild.required<ElementRef<HTMLDialogElement>>('viewer');
  protected index = signal(0);
  /** Whether the dialog is open (its full-size image is only loaded then). */
  protected shown = signal(false);
  // Clamped, since a removal or reload can leave fewer photos than the index.
  protected at = computed(() => Math.max(0, Math.min(this.index(), this.list().length - 1)));
  protected current = computed(() => this.list()[this.at()]);
  protected removing = signal(false);
  protected error = signal('');
  private downOutside = false;

  constructor() {
    // The last photo removed (here or by a reload): nothing left to show.
    effect(() => {
      if (this.shown() && !this.list().length) this.viewer().nativeElement.close();
    });
  }

  /** "Photo 2 of 5". */
  label(i: number) {
    return `Photo ${i + 1} of ${this.list().length}`;
  }

  /** Its caption, else "Photo 2 of 5". */
  alt(i: number) {
    return this.list()[i]?.caption || this.label(i);
  }

  open(i: number) {
    this.index.set(i);
    this.error.set('');
    this.shown.set(true);
    this.viewer().nativeElement.showModal();
  }

  protected step(by: number) {
    const n = this.list().length;
    this.index.set((this.at() + by + n) % n);
  }

  protected key(event: KeyboardEvent) {
    if (event.key === 'ArrowLeft') this.step(-1);
    else if (event.key === 'ArrowRight') this.step(1);
    else return;
    event.preventDefault();
  }

  protected async remove(photo: PhotoOut) {
    if (this.removing() || !confirm('Remove this photo?')) return;
    this.removing.set(true);
    try {
      await this.api.invoke(deletePhoto, { photo_id: photo.id });
      this.error.set('');
      // The index stays, so the photo after it moves into view (or the one before, at the end).
      this.removed.update((r) => new Set([...r, photo.id]));
      this.changed.emit();
    } catch (e) {
      this.error.set(errorText(e));
    }
    this.removing.set(false);
  }

  /** Whether a pointer event is on the backdrop rather than the dialog. */
  private outside(event: MouseEvent) {
    const r = this.viewer().nativeElement.getBoundingClientRect();
    return event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom;
  }

  protected pointerDown(event: PointerEvent) {
    this.downOutside = this.outside(event);
  }

  /** Closes on a click that starts and ends on the backdrop. */
  protected backdropClick(event: MouseEvent) {
    if (this.downOutside && event.target === this.viewer().nativeElement && this.outside(event)) {
      this.viewer().nativeElement.close();
    }
  }
}
