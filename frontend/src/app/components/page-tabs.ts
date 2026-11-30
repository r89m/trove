import { Component, input } from '@angular/core';
import { RouterLink } from '@angular/router';

/** One section of a page, by the value of the `tab` query parameter; the first section has none. */
export interface PageTab {
  readonly id: string;
  readonly name: string;
  readonly param: string | null;
}

/**
 * Which tab a `tab` query parameter shows: its own, an old name still in use (e.g. in bookmarks),
 * or else the first.
 */
export function tabFor<T extends PageTab>(
  tabs: readonly T[], param: string | undefined, renamed: ReadonlyMap<string, T['id']> = new Map(),
): T['id'] {
  return tabs.find((t) => t.param === param)?.id ?? (param !== undefined ? renamed.get(param) : undefined) ?? tabs[0].id;
}

/** The section links at the top of a page, the current one picked out; a count follows a name when above 0. */
@Component({
  selector: 'app-page-tabs',
  imports: [RouterLink],
  template: `
    <!-- Links, not a tablist: each section has its own address, so back, reload and sharing work. -->
    <nav class="tabs" [attr.aria-label]="label()">
      @for (t of tabs(); track t.id) {
        <a [routerLink]="[]" [queryParams]="{ tab: t.param }" [attr.aria-current]="current() === t.id ? 'page' : null">
          {{ t.name }}@if (counts()[t.id]; as n) { ({{ n }}) }
        </a>
      }
    </nav>
  `,
  styles: `
    .tabs {
      display: flex; gap: 2px; padding: 3px; margin: 0 0 12px;
      background: var(--card); border: 1px solid var(--line); border-radius: 10px;
    }
    .tabs a {
      flex: 1; min-width: 0; padding: 8px 6px; border-radius: 7px; text-align: center;
      color: var(--text); text-decoration: none;
    }
    .tabs a:hover { background: var(--bg); }
    .tabs a[aria-current='page'] { background: var(--accent); color: var(--accent-text); font-weight: 600; }
  `,
})
export class PageTabs {
  readonly tabs = input.required<readonly PageTab[]>();
  readonly current = input.required<string>();
  /** Names the navigation for screen readers, e.g. "Sections of this box". */
  readonly label = input.required<string>();
  readonly counts = input<Readonly<Record<string, number>>>({});
}
