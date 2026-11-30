import { Component, ElementRef, computed, input, signal, viewChild } from '@angular/core';
import { PhotoOut } from '../api/models';

/**
 * Photos to look at: the first as a banner, the rest as a strip of thumbnails that scrolls sideways,
 * and any of them full size in a dialog with previous and next. Renders nothing without photos.
 */
@Component({
  selector: 'app-photo-gallery',
  template: `
    @if (photos().length) {
      <button class="banner" (click)="open(0)" [attr.aria-label]="openLabel(0)">
        <img [src]="photos()[0].url" [alt]="alt(0)" />
      </button>
      @if (photos().length > 1) {
        <ul class="strip" aria-label="Photos">
          @for (p of photos(); track p.id) {
            <li>
              <button class="thumb" (click)="open($index)" [attr.aria-label]="openLabel($index)">
                <img [src]="p.url" [alt]="alt($index)" loading="lazy" />
              </button>
            </li>
          }
        </ul>
      }

      <dialog #viewer class="viewer" [attr.aria-label]="label(index())"
        (keydown)="key($event)" (pointerdown)="pointerDown($event)" (click)="backdropClick($event)" (close)="shown.set(false)">
        @if (shown() && current(); as p) {
          <img [src]="p.url" [alt]="alt(index())" />
          <div class="bar">
            <button (click)="step(-1)" [disabled]="photos().length < 2" aria-label="Previous photo">‹ Previous</button>
            <span class="muted count" aria-live="polite">{{ index() + 1 }} of {{ photos().length }}</span>
            <button (click)="step(1)" [disabled]="photos().length < 2" aria-label="Next photo">Next ›</button>
            <button class="primary" (click)="viewer.close()">Close</button>
          </div>
        }
      </dialog>
    }
  `,
  styles: `
    :host { display: block; min-width: 0; margin: 12px 0; }
    button.banner, button.thumb { display: block; padding: 0; border: 0; background: none; cursor: zoom-in; }
    button.banner { width: 100%; }
    .banner img {
      display: block; width: 100%; height: 180px; object-fit: cover;
      border-radius: 12px; border: 1px solid var(--line); background: var(--card);
    }
    .strip {
      list-style: none; margin: 8px 0 0; padding: 0 0 4px; display: flex; gap: 8px;
      overflow-x: auto; scroll-snap-type: x mandatory; overscroll-behavior-x: contain; scrollbar-width: thin;
    }
    .strip li { flex: none; scroll-snap-align: start; }
    .thumb img { display: block; width: 72px; height: 72px; object-fit: cover; border-radius: 8px; border: 1px solid var(--line); }
    dialog.viewer {
      width: fit-content; max-width: calc(100vw - 16px); max-height: calc(100dvh - 16px); padding: 0;
      border: 1px solid var(--line); border-radius: 12px; background: var(--card); color: var(--text); overflow: hidden;
    }
    dialog.viewer::backdrop { background: rgb(0 0 0 / .75); }
    .viewer img { display: block; max-width: calc(100vw - 18px); max-height: calc(100dvh - 90px); margin: 0 auto; object-fit: contain; }
    .bar { display: flex; gap: 8px; align-items: center; padding: 8px; flex-wrap: wrap; justify-content: center; }
    .bar .count { min-width: 4.5em; text-align: center; }
  `,
})
export class PhotoGallery {
  readonly photos = input.required<PhotoOut[]>();
  private viewer = viewChild<ElementRef<HTMLDialogElement>>('viewer');
  protected index = signal(0);
  /** Whether the dialog is open (its full-size image is only loaded then). */
  protected shown = signal(false);
  // Clamped, since a reload can leave fewer photos than the index.
  protected current = computed(() => this.photos()[Math.min(this.index(), this.photos().length - 1)]);
  private downOutside = false;

  /** "Photo 2 of 5". */
  protected label(i: number) {
    return `Photo ${i + 1} of ${this.photos().length}`;
  }

  protected openLabel(i: number) {
    return `Open photo ${i + 1} of ${this.photos().length} full size`;
  }

  /** Its caption, else "Photo 2 of 5". */
  protected alt(i: number) {
    return this.photos()[i]?.caption || this.label(i);
  }

  protected open(i: number) {
    this.index.set(i);
    this.shown.set(true);
    this.viewer()?.nativeElement.showModal();
  }

  protected step(by: number) {
    const n = this.photos().length;
    this.index.set((Math.min(this.index(), n - 1) + by + n) % n);
  }

  protected key(event: KeyboardEvent) {
    if (event.key === 'ArrowLeft') this.step(-1);
    else if (event.key === 'ArrowRight') this.step(1);
    else return;
    event.preventDefault();
  }

  /** Whether a pointer event is on the backdrop rather than the dialog. */
  private outside(event: MouseEvent) {
    const r = this.viewer()!.nativeElement.getBoundingClientRect();
    return event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom;
  }

  protected pointerDown(event: PointerEvent) {
    this.downOutside = this.outside(event);
  }

  /** Closes on a click that starts and ends on the backdrop. */
  protected backdropClick(event: MouseEvent) {
    if (this.downOutside && event.target === this.viewer()!.nativeElement && this.outside(event)) {
      this.viewer()!.nativeElement.close();
    }
  }
}
