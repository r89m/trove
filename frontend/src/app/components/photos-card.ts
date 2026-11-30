import { Component, inject, input, output, signal } from '@angular/core';
import { Api } from '../api/api';
import { addLocationPhoto, addPhoto, deletePhoto } from '../api/functions';
import { PhotoOut } from '../api/models';
import { errorText } from '../session';
import { Owner } from './contents-card';

/** Photos of a box's or location's contents, with upload and removal. Emits `changed` after each edit. */
@Component({
  selector: 'app-photos-card',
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
      <div class="uploads">
        <!-- capture opens the rear camera directly; it cannot also offer the library, hence two buttons. -->
        <label class="upload camera">
          <input type="file" accept="image/*" capture="environment" (change)="upload($event)" [disabled]="uploading()" />
          {{ uploading() ? 'Uploading…' : 'Take photo' }}
        </label>
        <label class="upload">
          <input type="file" accept="image/*" multiple (change)="upload($event)" [disabled]="uploading()" />
          {{ uploading() ? 'Uploading…' : 'Add from library' }}
        </label>
      </div>
    </div>
  `,
  styles: `
    .photos { display: grid; grid-template-columns: repeat(auto-fill, minmax(130px, 1fr)); gap: 8px; }
    figure { margin: 0; text-align: center; }
    figure img { width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 8px; display: block; }
    .uploads { display: flex; gap: 8px; margin-top: 10px; }
    /* With a mouse there is no camera to open: capture is ignored and both buttons would do the same. */
    @media (hover: hover) and (pointer: fine) { .camera { display: none; } }
    .upload { flex: 1; display: block; padding: 12px; text-align: center; border: 1px dashed var(--line); border-radius: 8px; cursor: pointer; }
    .upload input { display: none; }
  `,
})
export class PhotosCard {
  private api = inject(Api);
  readonly owner = input.required<Owner>();
  readonly photos = input.required<PhotoOut[]>();
  readonly changed = output();
  protected error = signal('');
  protected uploading = signal(false);

  private async run(action: () => Promise<unknown>) {
    try {
      await action();
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  async upload(event: Event) {
    const input = event.target as HTMLInputElement;
    const files = [...(input.files ?? [])];
    input.value = '';
    const { type, code } = this.owner();
    this.uploading.set(true);
    await this.run(async () => {
      for (const image of files) {
        if (type === 'box') await this.api.invoke(addPhoto, { code, body: { image } });
        else await this.api.invoke(addLocationPhoto, { code, body: { image } });
      }
    });
    this.uploading.set(false);
    // Even after a failure, some photos may have been added.
    this.changed.emit();
  }

  remove(photo_id: number) {
    if (!confirm('Remove this photo?')) return;
    this.run(async () => {
      await this.api.invoke(deletePhoto, { photo_id });
      this.changed.emit();
    });
  }
}
