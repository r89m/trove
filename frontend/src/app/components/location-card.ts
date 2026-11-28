import { Component, input } from '@angular/core';
import { RouterLink } from '@angular/router';
import { LocationMatch } from '../api/models';

/** A location found by a search, e.g. the fixed drawer holding the scissors. Styled like a box card. */
@Component({
  selector: 'app-location-card',
  imports: [RouterLink],
  template: `
    <a class="card place" [routerLink]="['/location', place().code]">
      @if (place().cover_photo_url) {
        <img [src]="place().cover_photo_url" alt="" loading="lazy" />
      } @else {
        <div class="nophoto">{{ place().kind }}</div>
      }
      <div class="info">
        <strong>{{ place().name }}</strong> <span class="code">{{ place().code }}</span>
        <div class="muted">{{ place().path }} · {{ place().kind }}@if (place().position !== null) { · slot {{ place().grid_ref ?? place().position }}}</div>
        @if (place().matched_items.length) {
          <div>Contains: {{ place().matched_items.join(', ') }}</div>
        }
      </div>
    </a>
  `,
  styles: `
    .place { display: flex; gap: 12px; text-decoration: none; color: inherit; }
    .place img, .nophoto { width: 76px; height: 76px; border-radius: 8px; object-fit: cover; flex: none; }
    .nophoto { background: var(--bg); color: var(--muted); font-size: .75rem; display: grid; place-items: center; text-transform: capitalize; }
    .info { min-width: 0; }
    .info .code { margin-left: 6px; }
  `,
})
export class LocationCard {
  readonly place = input.required<LocationMatch>();
}
