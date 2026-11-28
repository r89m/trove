import { Component, input } from '@angular/core';
import { RouterLink } from '@angular/router';
import { BoxSummary } from '../api/models';

/** One box in a list: cover photo, name, code, where it is, and any contents that matched a search. */
@Component({
  selector: 'app-box-card',
  imports: [RouterLink],
  template: `
    <a class="card box" [routerLink]="['/box', box().code]">
      @if (box().cover_photo_url) {
        <img [src]="box().cover_photo_url" alt="" loading="lazy" />
      } @else {
        <div class="nophoto">No photo</div>
      }
      <div class="info">
        <strong>{{ box().name }}</strong> <span class="code">{{ box().code }}</span>
        <div class="muted">
          {{ box().location_path || 'No location set' }}@if (box().position !== null) { · slot {{ box().grid_ref ?? box().position }}}
        </div>
        @if (box().matched_items?.length) {
          <div>Contains: {{ box().matched_items!.join(', ') }}</div>
        } @else if (box().description) {
          <div class="muted desc">{{ box().description }}</div>
        }
      </div>
    </a>
  `,
  styles: `
    .box { display: flex; gap: 12px; text-decoration: none; color: inherit; }
    .box img, .nophoto { width: 76px; height: 76px; border-radius: 8px; object-fit: cover; flex: none; }
    .nophoto { background: var(--bg); color: var(--muted); font-size: .75rem; display: grid; place-items: center; }
    .info { min-width: 0; }
    .info .code { margin-left: 6px; }
    .desc { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  `,
})
export class BoxCard {
  readonly box = input.required<BoxSummary>();
}
