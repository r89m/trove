import { Component, inject } from '@angular/core';
import { Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { Session } from './session';

@Component({
  selector: 'app-root',
  imports: [RouterOutlet, RouterLink, RouterLinkActive],
  template: `
    @if (session.state()?.authenticated) {
      <nav>
        <a routerLink="/" routerLinkActive="on" [routerLinkActiveOptions]="{ exact: true }">Boxes</a>
        <a routerLink="/locations" routerLinkActive="on">Locations</a>
        <a routerLink="/labels" routerLinkActive="on">Labels</a>
        <span class="spacer"></span>
        @if (session.state()?.is_staff) {
          <a href="/admin/">Admin</a>
        }
        <button class="link" (click)="logOut()">Log out</button>
      </nav>
    }
    <main><router-outlet /></main>
  `,
  styles: `
    nav { display: flex; gap: 4px; align-items: center; padding: 8px 12px; border-bottom: 1px solid var(--line); background: var(--card); overflow-x: auto; }
    nav a { padding: 8px 10px; border-radius: 8px; text-decoration: none; color: var(--text); white-space: nowrap; }
    nav a.on { background: var(--bg); font-weight: 600; }
    .spacer { flex: 1; }
  `,
})
export class App {
  protected session = inject(Session);
  private router = inject(Router);

  async logOut() {
    await this.session.logOut();
    this.router.navigateByUrl('/login');
  }
}
