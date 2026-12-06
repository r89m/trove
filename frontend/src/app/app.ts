import { Component, ComponentRef, ViewContainerRef, inject, viewChild } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { NavigationEnd, Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { filter, map } from 'rxjs';
import { BatchTray } from './components/batch-tray';
import type { NavScan } from './components/nav-scan';
import { Session } from './session';

@Component({
  selector: 'app-root',
  imports: [BatchTray, RouterOutlet, RouterLink, RouterLinkActive],
  template: `
    @if (session.state()?.authenticated) {
      <nav>
        <a routerLink="/" routerLinkActive="on" [routerLinkActiveOptions]="{ exact: true }">Boxes</a>
        <a routerLink="/locations" routerLinkActive="on">Locations</a>
        <a routerLink="/labels" routerLinkActive="on">Labels</a>
        <span class="spacer"></span>
        <button class="scan" (click)="scan()" aria-label="Scan a label" title="Scan a box’s or location’s label">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M3 8V5a2 2 0 0 1 2-2h3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3" />
            <path d="M7 7h4v4H7zM13 13h4v4h-4zM13 7h4v4M7 13v4h4" />
          </svg>
          <span class="text">Scan</span>
        </button>
        <!-- Wide windows show these here; narrow ones put them under "More". -->
        <a class="inline" routerLink="/account" routerLinkActive="on">Account</a>
        @if (session.state()?.is_staff) {
          <a class="inline" href="/admin/">Admin</a>
        }
        <button class="link inline" (click)="logOut()">Log out</button>
        <button class="more" popovertarget="more-menu" aria-label="More" title="More">
          <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.8" /><circle cx="12" cy="12" r="1.8" /><circle cx="19" cy="12" r="1.8" /></svg>
        </button>
      </nav>
      <div #menu id="more-menu" class="menu" popover>
        <a routerLink="/account" (click)="menu.hidePopover()">Account</a>
        @if (session.state()?.is_staff) {
          <a href="/admin/">Admin</a>
        }
        <button (click)="menu.hidePopover(); logOut()">Log out</button>
      </div>
      <!-- The scanner goes here, fetched the first time Scan is pressed (see scan()). -->
      <ng-container #scanHost />
    }
    <main [class.wide]="wide()"><router-outlet /></main>
    @if (session.state()?.authenticated) {
      <app-batch-tray />
    }
  `,
  styles: `
    nav { display: flex; gap: 2px; align-items: center; padding: 6px 8px; border-bottom: 1px solid var(--line); background: var(--card); }
    nav a { padding: 8px 8px; border-radius: 8px; text-decoration: none; color: var(--text); white-space: nowrap; }
    nav a.on { background: var(--bg); font-weight: 600; }
    .spacer { flex: 1; }
    nav button { flex: none; white-space: nowrap; }
    svg { width: 22px; height: 22px; display: block; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .scan {
      display: flex; align-items: center; gap: 6px; min-height: 44px; padding: 8px 12px; margin-left: 4px;
      background: var(--accent); border-color: var(--accent); color: var(--accent-text); font-weight: 600;
    }
    .more { display: grid; place-items: center; width: 40px; min-height: 44px; padding: 0; border: 0; background: none; color: var(--muted); }
    .more svg { fill: currentColor; stroke: none; }
    .inline { display: none; }
    /* The smallest phones: Scan keeps its icon, and its name for screen readers. */
    @media (max-width: 359px) {
      .scan { padding: 8px 10px; }
      .scan .text { display: none; }
      nav a { padding: 8px 6px; }
    }
    @media (min-width: 640px) {
      nav { gap: 4px; padding: 8px 12px; }
      nav a { padding: 8px 10px; }
      .scan { min-height: 0; }
      .inline { display: block; }
      .more { display: none; }
    }
    .menu {
      /* Under the More button, at the top right; a popover closes when tapping elsewhere or on Escape. */
      position: fixed; inset: 52px 8px auto auto; margin: 0; padding: 6px; min-width: 160px;
      border: 1px solid var(--line); border-radius: 10px; background: var(--card); color: var(--text);
      box-shadow: 0 6px 24px rgb(0 0 0 / .18);
    }
    .menu:popover-open { display: grid; gap: 2px; }
    .menu a, .menu button { display: block; width: 100%; padding: 12px 14px; border: 0; border-radius: 8px; background: none; text-align: left; text-decoration: none; color: inherit; font: inherit; }
    .menu a:hover, .menu button:hover { background: var(--bg); }
  `,
})
export class App {
  protected session = inject(Session);
  private router = inject(Router);
  private scanHost = viewChild('scanHost', { read: ViewContainerRef });
  private navScan: ComponentRef<NavScan> | null = null;
  /** Pages whose route data says `wide` (the label editor) use the whole width of the window. */
  protected wide = toSignal(
    this.router.events.pipe(
      filter((e) => e instanceof NavigationEnd),
      map(() => {
        let route = this.router.routerState.snapshot.root;
        while (route.firstChild) route = route.firstChild;
        return !!route.data['wide'];
      }),
    ),
    { initialValue: false },
  );

  /**
   * Opens the scanner. Its code is a separate chunk, imported on first use: a dynamic import and
   * not @defer, whose runtime would add more to the main bundle than the button itself.
   */
  protected async scan() {
    if (!this.navScan || this.navScan.hostView.destroyed) {
      const { NavScan } = await import('./components/nav-scan');
      const host = this.scanHost();
      if (!host) return; // logged out meanwhile
      this.navScan = host.createComponent(NavScan);
      this.navScan.changeDetectorRef.detectChanges();
    }
    this.navScan.instance.open();
  }

  async logOut() {
    await this.session.logOut();
    this.router.navigateByUrl('/login');
  }
}
