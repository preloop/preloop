import { css, html, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  fetchWithAuth,
  getMCPServers,
  getUserProfile,
  scanMCPServer,
  type UserProfile,
} from '../api';
import { REST_API_PREFIX } from '../api-path';
import { type ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { Router } from '../router';
import { assignmentBlocker, type MemberAccess } from '../services/tool-sets';
import type { ToolWithRules } from './tools-editor-component';
import { pageTitle } from '../utils/page-title';
import { safeSetupError } from '../utils/mcp-sign-in';
import type { McpConnectionSetup } from './mcp-connection-setup';
import { type MCPServer } from './mcp-server-card';
import { DirectoryError, request, tabs, toolsStyles } from './tool-directory';
import { setupState } from './tools-route';
import './mcp-connection-setup';
import './preloop-deploy-wizard';

/** The key the old page used to come back to setup after provider sign-in. */
export const SETUP_RESUME = 'preloop.tools.mcpSetup';
const summary = '/tools/summary';

/** Navigate in the app, also when no router outlet is mounted. */
function go(path: string): void {
  if (Router.go(path)) return;
  history.pushState(null, '', path);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

function remember(value: string | null): void {
  try {
    if (value) sessionStorage.setItem(SETUP_RESUME, value);
    else sessionStorage.removeItem(SETUP_RESUME);
  } catch {
    // Storage is optional; sign-in still returns to Tools.
  }
}

/**
 * Connection setup in the new frame. It hosts the shared setup body, reads
 * only, and writes nothing until a person chooses an action.
 */
@customElement('connection-setup-page')
export class ConnectionSetupPage extends LitElement {
  static styles = [
    ...toolsStyles,
    css`
      mcp-connection-setup {
        --sl-input-height-small: var(--target);
      }
    `,
  ];
  @property({ attribute: false }) session!: ConsoleSession;
  @property() address = '';
  @state() private user: UserProfile | null = null;
  @state() private servers: MCPServer[] = [];
  @state() private tools: ToolWithRules[] = [];
  @state() private access: MemberAccess | null = null;
  @state() private ready = false;
  @state() private loading = true;
  @state() private failed = false;
  @state() private denied = false;
  @state() private message = '';
  private controller?: AbortController;
  private release?: () => void;

  private watchSession(): void {
    this.release?.();
    this.release = this.session.cache.onDispose(() => {
      this.controller?.abort();
      this.user = this.access = null;
      this.denied = true;
    });
  }

  private get params(): URLSearchParams {
    return new URL(this.address || location.href, location.href).searchParams;
  }

  private can(permission: string): boolean {
    return hasPermission(this.session.permissions, permission);
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has('session')) {
      this.user = null;
      this.access = null;
      this.denied = false;
      this.watchSession();
      void this.read();
    }
  }

  connectedCallback(): void {
    super.connectedCallback();
    document.title = pageTitle('Connection setup');
    const hash = new URLSearchParams(location.hash.slice(1));
    const result = hash.get('setup_mcp');
    if (result) {
      this.message =
        result === 'success'
          ? 'Provider sign-in completed. Check the last scan before making a call.'
          : 'Provider sign-in did not finish. Choose the service and try again.';
      history.replaceState(
        history.state,
        '',
        location.pathname + location.search
      );
    }
    if (this.hasUpdated) {
      this.watchSession();
      void this.read();
    }
  }

  disconnectedCallback(): void {
    this.release?.();
    this.controller?.abort();
    super.disconnectedCallback();
  }

  /** Saved tools at once; servers and access always fresh. */
  private async read(): Promise<void> {
    if (!this.session || this.session.cache.disposed) return;
    this.controller?.abort();
    const controller = (this.controller = new AbortController());
    const { signal } = controller;
    if (!this.can('view_tools')) {
      this.denied = true;
      this.loading = false;
      return;
    }
    this.failed = false;
    this.loading = true;
    const cached = this.session.cache.read(
      { resource: summary },
      (s) => request<ToolWithRules[]>(summary, { signal: s }),
      signal
    );
    if (cached.hit) this.tools = cached.hit.value;
    const access = this.session.cache.read(
      { resource: '/tool-sets/mine' },
      (s) => request<MemberAccess>('/tool-sets/mine', { signal: s }),
      signal
    );
    this.access = null;
    try {
      const [tools, servers, user, mine] = await Promise.all([
        cached.refresh,
        // Server rows carry connection settings, so they stay out of the cache.
        this.can('view_mcp_servers')
          ? getMCPServers().catch(() => null)
          : Promise.resolve([]),
        getUserProfile().catch(() => null),
        access.refresh.catch(() => null),
      ]);
      if (signal.aborted) return;
      this.tools = tools;
      this.ready = servers !== null;
      this.servers = (servers ?? [])
        .filter((row: MCPServer) => !!row.status)
        .map((row: MCPServer) => ({
          ...row,
          last_error: safeSetupError(row.last_error),
        }));
      const { account, effectivePerson } = this.session.cache.scope;
      this.user =
        user?.id === effectivePerson && user.account_id === account
          ? user
          : null;
      this.access = mine;
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof DirectoryError && [401, 403].includes(error.status))
        this.denied = true;
      else this.failed = true;
    } finally {
      if (!signal.aborted) this.loading = false;
    }
  }

  async focusHeading(): Promise<void> {
    await this.updateComplete;
    const body = this.renderRoot.querySelector<McpConnectionSetup>(
      'mcp-connection-setup'
    );
    await body?.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('h1')?.focus();
  }

  private select(id: string): void {
    const url = new URL(location.href);
    if (id) url.searchParams.set('setup_service', id);
    else url.searchParams.delete('setup_service');
    history.replaceState(history.state, '', url);
    this.address = url.href;
  }

  private close = (): void => {
    remember(null);
    go('/console/tools');
  };

  private async connect(id: string): Promise<void> {
    remember('discovery:' + id);
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/mcp-servers/${encodeURIComponent(id)}/oauth/authorize-token`,
        { method: 'POST' }
      );
      if (!response.ok) throw new Error('authorize');
      const { authorize_token: token } = await response.json();
      window.location.assign(
        `${REST_API_PREFIX}/mcp-servers/${encodeURIComponent(id)}/oauth/authorize?code=${encodeURIComponent(token)}`
      );
    } catch {
      remember(null);
      this.message =
        'Preloop could not open provider sign-in. Refresh and try again.';
    }
  }

  private async scan(id: string): Promise<void> {
    this.message = 'Scanning the server…';
    try {
      await scanMCPServer(id);
      this.message = 'Scan finished.';
    } catch {
      this.message = 'Scan failed. Check the connection and try again.';
    }
    this.session.cache.invalidate(summary);
    await this.read();
  }

  render(): unknown {
    const service = this.params.get('setup_service') || '';
    return html`<div class="page">
      <div class="links">
        <a href="/console/tools">← Tools</a>
        ${this.can('view_tools') && !this.denied ? html`<a href="/console/tools?editor=advanced">What you can call</a>` : nothing}
      </div>
      <header>
        <div>
          <h1 tabindex="-1">Connection setup</h1>
          <div class="state">${setupState}</div>
        </div>
      </header>
      ${tabs('Servers')}
      ${this.message ? html`<p role="status">${this.message}</p>` : nothing}
      ${
        this.denied
          ? html`<p role="alert">
              You cannot set up connections here. An account admin can review
              your access. <a href="/console">Home</a>
            </p>`
          : this.failed
            ? html`<p role="alert">
                Could not load connection setup.
                <sl-button size="small" @click=${() => void this.read()}
                  >Retry</sl-button
                >
              </p>`
            : this.loading && !this.user
              ? html`<div
                  data-skeleton-facts
                  role="status"
                  aria-label="Loading"
                >
                  ${Array.from({ length: 5 }, () => html`<sl-skeleton effect="none"></sl-skeleton>`)}
                </div>`
              : html`<mcp-connection-setup
                  .user=${this.user}
                  toolSetsHref="/console/tools/tool-sets"
                  .assignedSlug=${this.access?.assignments?.[0]?.slug ?? ''}
                  .assignmentBlocker=${this.loading ? 'Checking tool set access…' : assignmentBlocker(this.access)}
                  .servers=${this.servers}
                  .tools=${this.tools}
                  .serverId=${service}
                  .canRegister=${this.session.enabled && this.can('manage_own_agents')}
                  .memberAccess=${this.session.enabled ? this.access : undefined}
                  .inventoryReady=${this.ready}
                  .loading=${this.loading}
                  @setup-close=${this.close}
                  @setup-select-server=${(e: CustomEvent<string>) =>
                    this.select(e.detail)}
                  @setup-add-server=${() => {
                    remember('discovery:');
                    go('/console/tools?dialog=connect&setup_return=mcp');
                  }}
                  @setup-connect-server=${(e: CustomEvent<string>) =>
                    void this.connect(e.detail)}
                  @setup-edit-server=${(e: CustomEvent<string>) =>
                    go(
                      '/console/tools?server=' +
                        encodeURIComponent(e.detail) +
                        '&section=connections'
                    )}
                  @setup-scan-server=${(e: CustomEvent<string>) =>
                    void this.scan(e.detail)}
                  @setup-refresh=${() => void this.read()}
                  @setup-personal-action=${(e: CustomEvent<string>) =>
                    remember('personal:' + e.detail)}
                  @setup-personal-finished=${() => remember(null)}
                ></mcp-connection-setup>`
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'connection-setup-page': ConnectionSetupPage;
  }
}

/**
 * When the connect form opened from setup closes in the page (saved without
 * provider sign-in, or cancelled), forget the pending sign-in and return to
 * setup. Returns false when the form was not opened from setup.
 */
export function returnToSetup(href: string): boolean {
  const url = new URL(href);
  if (url.searchParams.get('setup_return') !== 'mcp') return false;
  remember(null);
  go('/console/tools?setup=mcp');
  return true;
}

/**
 * After provider sign-in started from setup, return to setup for the same
 * service. Returns the address to show, or null to leave the page as it is.
 */
export function resumeSetupAddress(href: string): string | null {
  const url = new URL(href);
  const oauth = new URLSearchParams(url.hash.slice(1));
  const personal = url.searchParams.get('connect');
  if (
    url.searchParams.has('setup') ||
    !(oauth.has('setup_mcp') || (personal && url.searchParams.has('result')))
  )
    return null;
  let saved: string | null = null;
  try {
    saved = sessionStorage.getItem(SETUP_RESUME);
    sessionStorage.removeItem(SETUP_RESUME);
  } catch {
    return null;
  }
  if (!saved) return null;
  const [kind, id = ''] = saved.split(':', 2);
  const discovery = oauth.get('server') || '';
  const service =
    kind === 'personal' && personal === id
      ? id
      : kind === 'discovery' &&
          oauth.has('setup_mcp') &&
          (!id || !discovery || discovery === id)
        ? discovery || id
        : '';
  if (!service) return null;
  url.searchParams.set('setup', 'mcp');
  url.searchParams.set('setup_service', service);
  return url.href;
}
