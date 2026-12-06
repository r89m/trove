import { DatePipe } from '@angular/common';
import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api/api';
import { createAccessToken, listAccessTokens, revokeAccessToken } from '../api/functions';
import { AccessTokenOut, AccessTokensOut, NewAccessTokenOut } from '../api/models';
import { Session, errorText } from '../session';

/** The signed-in user's account: for now, their personal tokens for the MCP server. */
@Component({
  imports: [FormsModule, DatePipe],
  template: `
    <h1>Account</h1>
    <p class="muted">Signed in as {{ session.state()?.username }}.</p>

    <div class="card stack">
      <h2>MCP access</h2>
      <p class="muted">
        A token lets an AI assistant (an MCP client, e.g. Claude) read the whole inventory as you. It cannot change anything.
        Make one per app or device, and revoke it when you stop using it.
      </p>

      @if (made(); as m) {
        <div class="made stack" data-test="new-token">
          <strong>Copy your token now. It will not be shown again.</strong>
          <div class="copyable">
            <code class="grow">{{ m.token }}</code>
            <button (click)="copy('token', m.token)">{{ copied() === 'token' ? 'Copied' : 'Copy' }}</button>
          </div>
          <span class="muted">Server address</span>
          <div class="copyable">
            <code class="grow">{{ mcpUrl() }}</code>
            <button (click)="copy('url', mcpUrl())">{{ copied() === 'url' ? 'Copied' : 'Copy' }}</button>
          </div>
          <span class="muted">To connect a client, add this to its MCP settings:</span>
          <div class="copyable">
            <pre class="grow">{{ example() }}</pre>
            <button (click)="copy('example', example())">{{ copied() === 'example' ? 'Copied' : 'Copy' }}</button>
          </div>
          <span class="muted">Or for Claude Code, run:</span>
          <div class="copyable">
            <pre class="grow">{{ command() }}</pre>
            <button (click)="copy('command', command())">{{ copied() === 'command' ? 'Copied' : 'Copy' }}</button>
          </div>
          <div><button class="primary" (click)="made.set(null)">Done</button></div>
        </div>
      } @else {
        <form class="row" (ngSubmit)="create()">
          <input class="grow" name="name" [(ngModel)]="name" maxlength="100" placeholder="Name, e.g. Claude on my laptop"
            aria-label="Token name" autocomplete="off" />
          <button class="primary" [disabled]="busy() || !name.trim()">New token</button>
        </form>
      }

      @if (error(); as e) {
        <p class="error">{{ e }}</p>
      }

      @if (data(); as d) {
        @if (d.can_manage_all) {
          <p class="muted">As an admin you also see everyone else’s tokens, and can revoke them.</p>
        }
        <ul class="plain">
          @for (t of d.tokens; track t.id) {
            <li>
              <span class="grow">
                <span class="name">{{ t.name }}</span>
                @if (!t.mine) {
                  <span class="badge">{{ t.owner }}</span>
                }
                <span class="muted block">
                  <span class="code">{{ t.prefix }}…</span> · made {{ t.created_at | date: 'd MMM y' }} ·
                  {{ t.last_used_at ? 'last used ' + (t.last_used_at | date: 'd MMM y, HH:mm') : 'never used' }}
                </span>
              </span>
              <button class="link danger" (click)="revoke(t)">Revoke</button>
            </li>
          } @empty {
            <li class="muted">No tokens yet.</li>
          }
        </ul>
      }
    </div>
  `,
  styles: `
    /* Phones put the button under the name, so the placeholder is not cut short. */
    form > input.grow { flex-basis: 260px; }
    .name { font-weight: 600; }
    .block { display: block; }
    .badge { margin-left: 6px; padding: 1px 8px; border-radius: 999px; font-size: .8rem; background: var(--bg); color: var(--muted); }
    .made { padding: 12px; border-radius: 10px; background: var(--warn-bg); }
    .copyable { display: flex; gap: 8px; align-items: flex-start; }
    .copyable > .grow { flex: 1; min-width: 0; }
    code, pre {
      display: block; margin: 0; padding: 10px; border: 1px solid var(--line); border-radius: 8px; background: var(--card);
      font: .85rem/1.4 ui-monospace, monospace; overflow-wrap: anywhere;
    }
    pre { white-space: pre-wrap; }
    /* Break the token anywhere, not only at its hyphens, which look like part of a line break. */
    code { word-break: break-all; }
    .copyable button { flex: none; }
  `,
})
export class AccountPage {
  private readonly api = inject(Api);
  protected readonly session = inject(Session);
  protected readonly data = signal<AccessTokensOut | null>(null);
  protected readonly made = signal<NewAccessTokenOut | null>(null);
  protected readonly copied = signal('');
  protected readonly error = signal('');
  protected readonly busy = signal(false);
  protected name = '';

  protected readonly mcpUrl = computed(() => this.data()?.mcp_url ?? '');
  protected readonly example = computed(() =>
    JSON.stringify(
      {
        mcpServers: {
          trove: { type: 'http', url: this.mcpUrl(), headers: { Authorization: `Bearer ${this.made()?.token ?? ''}` } },
        },
      },
      null,
      2,
    ),
  );
  protected readonly command = computed(
    () => `claude mcp add --transport http trove ${this.mcpUrl()} --header "Authorization: Bearer ${this.made()?.token ?? ''}"`,
  );

  constructor() {
    this.load();
  }

  private async load() {
    try {
      this.data.set(await this.api.invoke(listAccessTokens));
    } catch (e) {
      this.error.set(errorText(e));
    }
  }

  protected async create() {
    const name = this.name.trim();
    if (!name || this.busy()) return;
    this.busy.set(true);
    try {
      this.made.set(await this.api.invoke(createAccessToken, { body: { name } }));
      this.name = '';
      this.copied.set('');
      this.error.set('');
      await this.load();
    } catch (e) {
      this.error.set(errorText(e));
    } finally {
      this.busy.set(false);
    }
  }

  protected async revoke(t: AccessTokenOut) {
    const whose = t.mine ? '' : ` (${t.owner}’s)`;
    if (!confirm(`Revoke the token “${t.name}”${whose}? Anything using it loses access at once.`)) return;
    try {
      await this.api.invoke(revokeAccessToken, { token_id: t.id });
      if (this.made()?.id === t.id) this.made.set(null);
      this.error.set('');
    } catch (e) {
      this.error.set(errorText(e));
    }
    await this.load();
  }

  protected async copy(what: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      this.copied.set(what);
    } catch {
      this.error.set('Could not copy. Select the text and copy it yourself.');
    }
  }
}
