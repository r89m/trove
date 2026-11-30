import { Component, input } from '@angular/core';
import { PhotoOut } from '../api/models';
import { PhotoViewer } from './photo-viewer';

/**
 * Photos to look at: the first as a banner, the rest as a strip of thumbnails that scrolls sideways,
 * and any of them full size in the viewer. Renders nothing without photos.
 */
@Component({
  selector: 'app-photo-gallery',
  imports: [PhotoViewer],
  template: `
    @if (photos().length) {
      <button class="banner" (click)="viewer.open(0)" [attr.aria-label]="openLabel(0)">
        <img [src]="photos()[0].url" [alt]="viewer.alt(0)" />
      </button>
      @if (photos().length > 1) {
        <ul class="strip" aria-label="Photos">
          @for (p of photos(); track p.id) {
            <li>
              <button class="thumb" (click)="viewer.open($index)" [attr.aria-label]="openLabel($index)">
                <img [src]="p.url" [alt]="viewer.alt($index)" loading="lazy" />
              </button>
            </li>
          }
        </ul>
      }
    }
    <app-photo-viewer #viewer [photos]="photos()" />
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
  `,
})
export class PhotoGallery {
  readonly photos = input.required<PhotoOut[]>();

  protected openLabel(i: number) {
    return `Open photo ${i + 1} of ${this.photos().length} full size`;
  }
}
