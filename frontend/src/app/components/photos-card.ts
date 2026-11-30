import { Component, inject, input, output, signal } from '@angular/core';
import { Api } from '../api/api';
import { deletePhoto } from '../api/functions';
import { PhotoOut } from '../api/models';
import { errorText } from '../session';
import { Owner } from './contents-card';
import { PhotoUpload } from './photo-upload';

/** Photos of a box's or location's contents, with upload and removal. Emits `changed` after each edit. */
@Component({
  selector: 'app-photos-card',
  imports: [PhotoUpload],
  template: `
    <div class="card">
      <h2>Photos</h2>
      @if (error()) {
        <p class="error">{{ error() }}</p>
      }
      <div class="photos">
        @for (p of photos(); track p.id) {
          <figure>
            <a [href]="p.url" target="_blank"><img [src]="p.url" alt="Contents" loading="lazy" /></a>
            <button class="link danger" (click)="remove(p.id)">Remove</button>
          </figure>
        }
      </div>
      <app-photo-upload [owner]="owner()" (changed)="changed.emit()" />
    </div>
  `,
  styles: `
    .photos { display: grid; grid-template-columns: repeat(auto-fill, minmax(130px, 1fr)); gap: 8px; }
    figure { margin: 0; text-align: center; }
    figure img { width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 8px; display: block; }
    app-photo-upload { margin-top: 10px; }
  `,
})
export class PhotosCard {
  private api = inject(Api);
  readonly owner = input.required<Owner>();
  readonly photos = input.required<PhotoOut[]>();
  readonly changed = output();
  protected error = signal('');

  remove(photo_id: number) {
    if (!confirm('Remove this photo?')) return;
    this.api.invoke(deletePhoto, { photo_id }).then(
      () => {
        this.error.set('');
        this.changed.emit();
      },
      (e) => this.error.set(errorText(e)),
    );
  }
}
