import { Component, inject, input, output, signal } from '@angular/core';
import { Api } from '../api/api';
import { addLocationPhoto, addPhoto } from '../api/functions';
import { errorText } from '../session';
import { Owner } from './contents-card';

/**
 * Adds photos to a box or location, from the camera or the library. Emits `changed` after each upload.
 *
 * `buttons`: two dashed buttons side by side. `prompt`: one slim dashed row inviting the first photo.
 * Either way a phone gets "Take photo" (straight to the rear camera) and a way into the library;
 * with a mouse there is no camera, so only the file picker shows.
 */
@Component({
  selector: 'app-photo-upload',
  template: `
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    @if (look() === 'prompt') {
      <div class="prompt">
        <span class="muted invite">No photos of this yet.</span>
        <label class="go camera">
          <input type="file" accept="image/*" capture="environment" (change)="upload($event)" [disabled]="uploading()" />
          {{ uploading() ? 'Uploading…' : 'Take photo' }}
        </label>
        <label class="go files">
          <input type="file" accept="image/*" multiple (change)="upload($event)" [disabled]="uploading()" />
          {{ uploading() ? 'Uploading…' : 'Add a photo' }}
        </label>
        <label class="library muted">
          <input type="file" accept="image/*" multiple (change)="upload($event)" [disabled]="uploading()" />
          or choose from library
        </label>
      </div>
    } @else {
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
    }
  `,
  styles: `
    :host { display: block; }
    input { display: none; }
    label { cursor: pointer; }
    .uploads { display: flex; gap: 8px; }
    .upload { flex: 1; display: block; padding: 12px; text-align: center; border: 1px dashed var(--line); border-radius: 8px; }

    .prompt {
      display: flex; align-items: center; gap: 10px; min-height: 52px; padding: 6px 6px 6px 12px;
      border: 1px dashed var(--line); border-radius: 12px;
    }
    .go {
      flex: none; padding: 7px 14px; border-radius: 8px; font-weight: 600;
      background: var(--accent); color: var(--accent-text);
    }
    .library { flex: 1; min-width: 0; text-decoration: underline; }
    /* A phone has the camera button and the library link side by side; no room for the words too. */
    .invite, .files { display: none; }

    /* With a mouse there is no camera to open: capture is ignored, so offer the file picker alone. */
    @media (hover: hover) and (pointer: fine) {
      .camera, .library { display: none; }
      .invite { display: block; flex: 1; min-width: 0; }
      .files { display: block; }
    }
  `,
})
export class PhotoUpload {
  private api = inject(Api);
  readonly owner = input.required<Owner>();
  readonly look = input<'buttons' | 'prompt'>('buttons');
  readonly changed = output();
  protected error = signal('');
  protected uploading = signal(false);

  async upload(event: Event) {
    const input = event.target as HTMLInputElement;
    const files = [...(input.files ?? [])];
    input.value = '';
    if (!files.length) return;
    const { type, code } = this.owner();
    this.uploading.set(true);
    try {
      for (const image of files) {
        if (type === 'box') await this.api.invoke(addPhoto, { code, body: { image } });
        else await this.api.invoke(addLocationPhoto, { code, body: { image } });
      }
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
    this.uploading.set(false);
    // Even after a failure, some photos may have been added.
    this.changed.emit();
  }
}
