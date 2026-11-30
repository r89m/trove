import { Component, input, output } from '@angular/core';
import { PhotoOut } from '../api/models';
import { Owner } from './contents-card';
import { PhotoUpload } from './photo-upload';
import { PhotoViewer } from './photo-viewer';

/**
 * Every photo of a location, large: upload buttons on top, a grid of square crops below, each opening
 * the viewer, where a photo can be removed. Emits `changed` after each edit.
 */
@Component({
  selector: 'app-photos-panel',
  imports: [PhotoUpload, PhotoViewer],
  template: `
    <app-photo-upload [owner]="owner()" (changed)="changed.emit()" />
    @if (photos().length) {
      <ul class="grid" aria-label="Photos">
        @for (p of photos(); track p.id) {
          <li>
            <button (click)="viewer.open($index)" [attr.aria-label]="'Open photo ' + ($index + 1) + ' of ' + photos().length + ' full size'">
              <img [src]="p.url" [alt]="viewer.alt($index)" loading="lazy" />
            </button>
          </li>
        }
      </ul>
    } @else {
      <p class="muted">No photos yet.</p>
    }
    <app-photo-viewer #viewer [photos]="photos()" [removable]="true" (changed)="changed.emit()" />
  `,
  styles: `
    :host { display: block; margin: 12px 0; }
    .grid {
      list-style: none; margin: 12px 0 0; padding: 0;
      display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 8px;
    }
    .grid button { display: block; width: 100%; padding: 0; border: 0; background: none; cursor: zoom-in; }
    .grid img {
      display: block; width: 100%; aspect-ratio: 1; object-fit: cover;
      border-radius: 10px; border: 1px solid var(--line); background: var(--card);
    }
    p.muted { margin: 12px 0 0; }
  `,
})
export class PhotosPanel {
  readonly owner = input.required<Owner>();
  readonly photos = input.required<PhotoOut[]>();
  readonly changed = output();
}
