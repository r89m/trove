import { Component, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { Session, errorText } from '../session';

@Component({
  imports: [FormsModule],
  template: `
    <form class="card stack" (ngSubmit)="submit()">
      <h1>{{ setup() ? 'Create the first account' : 'Log in' }}</h1>
      @if (setup()) {
        <p class="muted">Nobody has an account yet. This one becomes the administrator.</p>
      }
      <input name="username" [(ngModel)]="username" placeholder="Username" autocomplete="username" autocapitalize="none" required />
      <input name="password" [(ngModel)]="password" type="password" placeholder="Password"
        [autocomplete]="setup() ? 'new-password' : 'current-password'" required />
      @if (error()) {
        <div class="error">{{ error() }}</div>
      }
      <button class="primary" [disabled]="busy()">{{ setup() ? 'Create account' : 'Log in' }}</button>
    </form>
  `,
  styles: `form { max-width: 380px; margin: 10vh auto 0; }`,
})
export class LoginPage {
  private session = inject(Session);
  private router = inject(Router);
  readonly next = input<string>();
  protected username = '';
  protected password = '';
  protected setup = signal(false);
  protected error = signal('');
  protected busy = signal(false);

  constructor() {
    this.session.load().then((s) => this.setup.set(s.needs_setup));
  }

  async submit() {
    this.busy.set(true);
    this.error.set('');
    try {
      await this.session.logIn(this.username, this.password, this.setup());
      // Only follow in-app paths, so a crafted link cannot bounce a login elsewhere.
      const next = this.next();
      this.router.navigateByUrl(next?.startsWith('/') && !next.startsWith('//') ? next : '/');
    } catch (e) {
      this.error.set(errorText(e));
    } finally {
      this.busy.set(false);
    }
  }
}
