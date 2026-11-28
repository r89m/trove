import { Component, computed, input } from '@angular/core';
import { RouterLink } from '@angular/router';
import { SearchHit } from '../api/models';

/** A box or location found by a search: where it is, and which of its contents matched. Styled like a box card. */
@Component({
  selector: 'app-search-result',
  imports: [RouterLink],
  template: `
    <a class="card hit" [routerLink]="[hit().type === 'box' ? '/box' : '/location', hit().code]">
      @if (hit().cover_photo_url) {
        <img [src]="hit().cover_photo_url" alt="" loading="lazy" />
      } @else {
        <div class="nophoto" [class.kind]="hit().kind">{{ hit().kind ?? 'No photo' }}</div>
      }
      <div class="info">
        <strong>{{ hit().name }}</strong> <span class="code">{{ hit().code }}</span>
        <div class="muted">{{ where() }}</div>
        @if (hit().matched_items.length) {
          <div class="contains">Contains: {{ hit().matched_items.join(', ') }}</div>
        } @else if (hit().description) {
          <div class="muted desc">{{ hit().description }}</div>
        }
      </div>
    </a>
  `,
  styles: `
    .hit { display: flex; gap: 12px; text-decoration: none; color: inherit; }
    .hit img, .nophoto { width: 76px; height: 76px; border-radius: 8px; object-fit: cover; flex: none; }
    .nophoto { background: var(--bg); color: var(--muted); font-size: .75rem; display: grid; place-items: center; }
    .nophoto.kind { text-transform: capitalize; }
    .info { min-width: 0; overflow-wrap: anywhere; }
    .info .code { margin-left: 6px; }
    .desc { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  `,
})
export class SearchResult {
  readonly hit = input.required<SearchHit>();

  protected where = computed(() => {
    const h = this.hit();
    const parts = [h.location_path || (h.type === 'box' ? 'No location set' : 'Top level')];
    if (h.kind) parts.push(h.kind);
    if (h.position !== null) parts.push(`slot ${h.grid_ref ?? h.position}`);
    return parts.join(' · ');
  });
}
