import { HttpErrorResponse } from '@angular/common/http';
import { Injectable, inject, signal } from '@angular/core';
import { CanActivateFn, Router } from '@angular/router';
import { Api } from './api/api';
import { getSession, logIn, logOut, setupFirstUser } from './api/functions';
import { SessionOut } from './api/models';

@Injectable({ providedIn: 'root' })
export class Session {
  private api = inject(Api);
  readonly state = signal<SessionOut | null>(null);

  async load(): Promise<SessionOut> {
    const current = this.state() ?? (await this.api.invoke(getSession));
    this.state.set(current);
    return current;
  }

  async logIn(username: string, password: string, firstUser: boolean) {
    const fn = firstUser ? setupFirstUser : logIn;
    this.state.set(await this.api.invoke(fn, { body: { username, password } }));
  }

  async logOut() {
    this.state.set(await this.api.invoke(logOut));
  }
}

export const loggedIn: CanActivateFn = async (_route, state) => {
  // inject() only works before the first await.
  const router = inject(Router);
  const session = await inject(Session).load();
  return session.authenticated || router.createUrlTree(['/login'], { queryParams: { next: state.url } });
};

/** The API's own message for a failed call, falling back to something generic. */
export function errorText(e: unknown): string {
  if (e instanceof HttpErrorResponse) {
    const detail = e.error?.detail;
    if (typeof detail === 'string') return detail;
    if (e.status === 0) return 'Could not reach the server.';
    return `Request failed (${e.status}).`;
  }
  return 'Something went wrong.';
}
