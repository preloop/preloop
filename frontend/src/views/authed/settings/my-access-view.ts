import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { fetchWithAuth, onApiCachesInvalidated } from '../../../api';
import { REST_API_PREFIX } from '../../../api-path';
import { groupPermissions } from '../../../components/role-picker';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../../console-session';
import { isNewConsole } from '../../../utils/console-preferences';
import { getConsoleReaderIdentity } from '../../../utils/console-auth-identity';
import { roleLabel, roleTitle } from '../../../utils/role-label';
import consoleStyles from '../../../styles/console-styles.css?inline';
import '../../../components/view-header';
import '../../../components/my-servers';

interface MyAccess {
  unrestricted: boolean;
  teams: { name: string; sources: string[] }[];
  roles: { name: string; system: boolean; sources: string[] }[];
  permissions: {
    name: string;
    category: string;
    description: string;
    roles: string[];
  }[];
  grants: { source: string; level: string; targets: string[] | null }[];
  rules: {
    caller: string;
    tool: string;
    source?: string;
    action: string;
    condition: string;
  }[];
}

/** Personal access is independent of the administrator's directory. */
@customElement('my-access-view')
export class MyAccessView extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        overflow-wrap: anywhere;
      }
      main {
        max-width: 62rem;
        margin-inline: auto;
      }
      .columns {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr));
        gap: 1rem;
      }
      section {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-large);
        padding: 1rem 1.25rem;
        margin-block-end: 1rem;
      }
      h2 {
        font-size: 1.05rem;
        margin: 0 0 0.75rem;
      }
      h3 {
        font-size: 0.875rem;
        margin: 1rem 0 0.25rem;
        color: var(--sl-color-primary-700);
      }
      p {
        margin: 0.4rem 0;
      }
      .row {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: 0.3rem 1rem;
        padding: 0.45rem 0;
      }
      .row + .row {
        border-top: 1px solid var(--sl-color-neutral-200);
      }
      .meta {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
      }
      button {
        font: inherit;
        color: var(--sl-color-primary-700);
        background: none;
        border: none;
        cursor: pointer;
        padding: 0.5rem;
      }
    `,
  ];

  @state() private data?: MyAccess;
  @state() private failed = false;
  private generation = 0;
  private unsubscribe?: () => void;
  private dispose?: () => void;
  private shell: Element | null = null;
  private scope?: object;

  connectedCallback(): void {
    super.connectedCallback();
    this.shell = this.closest('console-shell');
    this.shell?.addEventListener('console-page-changed', this.sync);
    this.unsubscribe = onApiCachesInvalidated((reason) => {
      if (reason !== 'refresh') void this.load();
    });
    void this.load();
  }

  disconnectedCallback(): void {
    this.shell?.removeEventListener('console-page-changed', this.sync);
    this.unsubscribe?.();
    this.clear();
    super.disconnectedCallback();
  }

  private sync = (): void => {
    if (this.scope !== currentConsoleSession()?.cache) void this.load();
  };

  private clear = (): void => {
    this.generation++;
    this.dispose?.();
    this.scope = this.data = undefined;
    this.failed = false;
  };

  private async load(): Promise<void> {
    this.clear();
    const version = this.generation;
    const session = await consoleSessionReady();
    const identity = getConsoleReaderIdentity();
    if (!identity || version !== this.generation || !this.isConnected) return;
    this.scope = session?.cache;
    this.dispose = session?.cache.onDispose(this.clear);
    const current = () =>
      version === this.generation && identity === getConsoleReaderIdentity();
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/auth/users/me/access',
        {
          cache: 'no-store',
          isCurrent: current,
        }
      );
      if (!response.ok) throw new Error();
      const data: MyAccess = await response.json();
      if (
        ![
          data.roles,
          data.permissions,
          data.grants,
          data.teams,
          data.rules,
        ].every(Array.isArray)
      )
        throw new Error();
      if (current()) this.data = data;
    } catch {
      if (current()) this.failed = true;
    }
  }

  render(): unknown {
    const data = this.data;
    const header = html`<view-header
      headerText="My access"
      description="Your current account · Only your access is shown"
    ></view-header>`;
    if (!data)
      return html`${header}${this.failed ? html`<p role="alert">Could not load your access. <button @click=${this.load}>Retry</button></p>` : html`<p role="status">Loading your access…</p>`}`;
    const byName = new Map(data.permissions.map((p) => [p.name, p]));
    const roles = new Map(
      data.roles.map((r) => [
        r.name,
        roleTitle({ name: r.name, is_system_role: r.system }),
      ])
    );
    return html`<main>
      ${header} ${isNewConsole() ? html`<my-servers></my-servers>` : nothing}
      <div class="columns">
        <section>
          <h2>Roles</h2>
          ${data.roles.length ? data.roles.map((r) => html`<div class="row"><b>${roles.get(r.name)}</b><span class="meta">${r.sources.join(', ')}</span></div>`) : 'No roles assigned.'}
        </section>
        <section>
          <h2>Teams</h2>
          ${data.teams.length ? data.teams.map((team) => html`<div class="row">${team.name}<span class="meta">${team.sources.join(', ')}</span></div>`) : 'No team memberships.'}
        </section>
      </div>
      ${
        data.grants.length
          ? html`<section>
              <h2>Subaccount access</h2>
              ${data.grants.map((g) => html`<div class="row"><span>${roleLabel(g.level)} · ${g.targets === null ? 'All subaccounts' : g.targets.join(', ') || 'No selected subaccounts'}</span><span class="meta">${g.source}</span></div>`)}
            </section>`
          : nothing
      }
      <section>
        <h2>Caller rules</h2>
        ${
          data.rules.length
            ? data.rules.map(
                (r) =>
                  html`<div class="row">
                    <span
                      ><b
                        >${r.action === 'require_approval' ? 'Ask' : roleLabel(r.action)}</b
                      >
                      · ${r.source || 'All sources'} / ${r.tool} ·
                      ${r.condition === 'true' ? 'Every call' : html`<code>${r.condition}</code>`}</span
                    >
                    <span class="meta">${r.caller}</span>
                  </div>`
              )
            : 'No active rules specific to you, your clients or your agents.'
        }
        <p class="meta">General account rules can also apply.</p>
      </section>
      <section>
        <h2>Effective permissions</h2>
        ${data.unrestricted ? html`<p>All members have full access on this installation.</p>` : nothing}
        ${!data.permissions.length && !data.unrestricted ? 'No permissions granted.' : nothing}
        ${[...groupPermissions(data.permissions)].map(
          ([group, items]) =>
            html`<h3>${group}</h3>
              ${items.map(
                (p) =>
                  html`<div class="row">
                    <span>${p.label}</span
                    ><span class="meta"
                      >${
                        data.unrestricted
                          ? 'All members'
                          : byName
                              .get(p.name)
                              ?.roles.map((name) => roles.get(name))
                              .join(', ')
                      }</span
                    >
                  </div>`
              )}`
        )}
      </section>
    </main>`;
  }
}
