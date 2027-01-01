import { runnerScanMessage } from './runner-server';
import { pageCrumb } from './page-crumb';
import { css, html, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  fetchWithAuth,
  getMCPServers,
  scanMCPServer,
  type UserProfile,
} from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession, type ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { Router } from '../router';
import { assignmentBlocker, type MemberAccess } from '../services/tool-sets';
import type { ToolWithRules } from './tools-editor-component';
import { pageTitle } from '../utils/page-title';
import {
  knownState,
  safeSetupError,
  signInFailure,
  setupFailureParams,
  watchPendingSignIns,
  verifySignInViewer,
  temporarySignInFailure,
} from '../utils/mcp-sign-in';
import {
  clearRuleSuggestions,
  pendingRuleSuggestions,
} from '../utils/pending-rule-suggestions';
import type { McpConnectionSetup } from './mcp-connection-setup';
import { type MCPServer } from './mcp-server-card';
import {
  DirectoryError,
  hasOwnerSignInAccess,
  invalidateTools,
  request,
  tabs,
  toolsStyles,
  withMemberStates,
} from './tool-directory';
import {
  serviceQuery,
  setupHref,
  setupReturn,
  setupState,
} from './tools-route';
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

export function rememberSetup(
  value: string | null,
  session?: ConsoleSession
): void {
  try {
    // Keep the Classic kind:id prefix. New also checks the initiating scope.
    if (value && session)
      sessionStorage.setItem(
        SETUP_RESUME,
        value + ':' + JSON.stringify(session.cache.scope)
      );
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
  private consumedAddress = '';

  private readonly signInCurrent = watchPendingSignIns(
    this,
    () =>
      this.ready &&
      !this.denied &&
      this.servers.some((s) => s.member_connection_state === 'connecting'),
    async (signal) => {
      const previous = this.servers;
      const access = this.access;
      const controller = this.controller;
      const current = () =>
        !signal.aborted &&
        !this.loading &&
        this.signInCurrent() &&
        controller === this.controller &&
        previous === this.servers &&
        access === this.access;
      if (!current()) return;
      try {
        await verifySignInViewer(signal);
        if (!current()) return;
        const [servers, mine] = await Promise.all([
          getMCPServers({ cache: 'no-store', signal, passive: true }),
          request<MemberAccess>('/tool-sets/mine', {
            signal,
            cache: 'no-store',
          }),
        ]);
        if (!current()) return;
        if (JSON.stringify(mine) !== JSON.stringify(access))
          throw new Error('Access changed.');
        const rows = await withMemberStates(
          servers,
          signal,
          this.user ?? undefined
        );
        if (!current()) return;
        const fresh = new Map(rows.map((s) => [s.id, s]));
        this.servers = previous.map((row) => {
          const next = fresh.get(row.id);
          if (
            !next ||
            next.status !== row.status ||
            next.connection_mode !== row.connection_mode ||
            next.is_shared !== row.is_shared ||
            next.read_only !== row.read_only ||
            next.account_id !== row.account_id ||
            next.owner_user_id !== row.owner_user_id ||
            (row.connection_mode === 'shared' &&
              next.connection_state !== row.connection_state) ||
            next.auth_type !== row.auth_type ||
            next.name !== row.name
          )
            throw new Error('Service changed.');
          return {
            ...row,
            member_connection_state: next.member_connection_state,
            member_sign_in_error: next.member_sign_in_error,
          };
        });
      } catch (error) {
        if (current() && !temporarySignInFailure(error)) {
          this.ready = false;
          this.failed = true;
          this.access = null;
          this.servers = [];
        }
      }
    },
    () => {
      this.controller?.abort();
      this.servers = [];
      this.denied = true;
    }
  );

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
    if (!changed.has('session') && !changed.has('address')) return;
    if (changed.has('session')) {
      this.user = null;
      this.servers = [];
      this.tools = [];
      this.access = null;
      this.denied = false;
      this.ready = false;
      this.watchSession();
    }
    const address = new URL(this.address || location.href, location.href);
    if (!changed.has('session') && address.href === this.consumedAddress)
      return;
    this.consumedAddress = '';
    this.message = '';
    const hash = new URLSearchParams(location.hash.slice(1));
    const result = hash.get('setup_mcp');
    if (result) {
      this.message =
        result === 'discovery'
          ? 'Discovery sign-in completed. Check your own provider sign-in separately.'
          : result === 'success'
            ? 'Provider sign-in completed. Check the last scan before making a call.'
            : result === 'error'
              ? 'Provider sign-in did not finish. ' + signInFailure(hash)
              : '';
      for (const key of ['setup_mcp', 'server', 'api_key', 'stage', 'reason'])
        hash.delete(key);
      const url = new URL(location.href);
      url.hash = hash.toString();
      this.consumedAddress = url.href;
      history.replaceState(history.state, '', url);
      invalidateTools(this.session.cache);
    }
    if (changed.has('session') || result) void this.read();
  }

  connectedCallback(): void {
    super.connectedCallback();
    document.title = pageTitle('Connection setup');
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
    this.ready = false;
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
          ? getMCPServers({ signal, cache: 'no-store', passive: true }).catch(
              () => null
            )
          : Promise.resolve([]),
        request<UserProfile>('/auth/users/me', {
          signal,
          cache: 'no-store',
        }).catch(() => null),
        access.refresh.catch(() => null),
      ]);
      if (signal.aborted || this.session.cache.disposed) return;
      const { effectivePerson, account } = this.session.cache.scope;
      if (
        user &&
        (user.id !== effectivePerson ||
          (user.account_id && user.account_id !== account))
      ) {
        this.denied = true;
        this.servers = [];
        return;
      }
      const resolved =
        user && !user.enroll_only && user.account_id === account && servers
          ? await withMemberStates(servers, signal, user)
          : [];
      if (signal.aborted || this.session.cache.disposed) return;
      this.tools = tools;
      this.ready = servers !== null;
      this.servers = resolved
        .filter((row: MCPServer) => !!row.status)
        .map((row: MCPServer) => ({
          ...row,
          last_error: safeSetupError(row.last_error),
        }));
      this.user =
        user?.id === effectivePerson &&
        !user.enroll_only &&
        user.account_id === account
          ? user
          : null;
      this.access =
        Array.isArray(mine?.assignments) &&
        mine.assignments.every((set) => set?.name)
          ? mine
          : null;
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
    rememberSetup(null);
    go('/console/tools');
  };

  private hasDiscoveryPermission(permission: string): boolean {
    return (
      !!this.user &&
      this.can(permission) &&
      hasPermission(this.user.permissions, permission)
    );
  }

  private canSignInAsOwner(server: MCPServer, user: UserProfile): boolean {
    const { account, effectivePerson, person } = this.session.cache.scope;
    return (
      server.connection_mode === 'shared' &&
      server.auth_type === 'oauth' &&
      (server.status === 'active' || server.status === 'error') &&
      knownState(server.connection_state) &&
      server.connection_state !== 'connected' &&
      (server.connection_state !== 'connecting' || server.status === 'error') &&
      server.account_id === account &&
      server.owner_user_id === user.id &&
      user.id === effectivePerson &&
      (user.person_id || user.id) === person &&
      user.account_id === account &&
      typeof this.access?.can_manage === 'boolean' &&
      hasOwnerSignInAccess(this.session, user) &&
      this.signInCurrent()
    );
  }

  private canChangeDiscovery(id: string, permission: string): boolean {
    const server = this.servers.find((s) => s.id === id);
    return !!(
      this.isConnected &&
      !this.session.cache.disposed &&
      this.ready &&
      !this.loading &&
      !this.denied &&
      !this.failed &&
      this.user &&
      this.params.get('setup_service') === id &&
      server &&
      !server.is_shared &&
      !server.read_only &&
      server.status !== 'disabled' &&
      (this.hasDiscoveryPermission(permission) ||
        (permission === 'edit_mcp_servers' &&
          this.canSignInAsOwner(server, this.user))) &&
      (server.connection_mode !== 'per_member' ||
        this.access?.can_manage === true)
    );
  }

  private async connect(id: string): Promise<void> {
    const session = this.session;
    const current = (): boolean =>
      this.session === session &&
      this.canChangeDiscovery(id, 'edit_mcp_servers') &&
      this.servers.some(
        (s) =>
          s.id === id &&
          s.auth_type === 'oauth' &&
          s.connection_state !== 'connected'
      );
    if (!current()) return;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/mcp-servers/${encodeURIComponent(id)}/oauth/authorize-token`,
        {
          method: 'POST',
          noReplay: true,
          retryAuth: false,
          isCurrent: current,
          redirect: 'error',
        }
      );
      if (!response.ok) throw new Error('authorize');
      const { authorize_token: token } = await response.json();
      if (!current()) return;
      if (typeof token !== 'string' || !token) throw new Error('authorize');
      rememberSetup('discovery:' + id, session);
      window.location.assign(
        `${REST_API_PREFIX}/mcp-servers/${encodeURIComponent(id)}/oauth/authorize?code=${encodeURIComponent(token)}`
      );
    } catch {
      if (!current()) return;
      rememberSetup(null);
      this.message =
        'Preloop could not open provider sign-in. Refresh and try again.';
    }
  }

  private async scan(id: string): Promise<void> {
    if (!this.canChangeDiscovery(id, 'manage_mcp_servers')) return;
    const session = this.session;
    this.message = 'Scanning the server…';
    let result: string;
    try {
      await scanMCPServer(id);
      result = 'Scan finished.';
    } catch (error) {
      result =
        runnerScanMessage(
          this.servers.find((s) => s.id === id)?.transport,
          error
        ) ?? 'Scan failed. Check the connection and try again.';
    }
    if (
      session !== this.session ||
      !this.canChangeDiscovery(id, 'manage_mcp_servers')
    )
      return;
    this.message = result;
    session.cache.invalidate(summary);
    await this.read();
  }

  render(): unknown {
    const id = this.params.get('setup_service');
    const service = this.servers.find((row) => row.id === id);
    const selected =
      service?.status === 'disabled' ? '' : serviceQuery(service?.id ?? null);
    const setsHref = '/console/tools/tool-sets?setup_return=mcp' + selected;
    return html`<div class="page">
      <div class="page-top">
        ${pageCrumb([{ label: 'Tools', href: '/console/tools' }], 'Connection setup')}
        <header class="page-head">
          <div>
            <h1 tabindex="-1">Connection setup</h1>
            <div class="page-state">${setupState}</div>
          </div>
          <div class="page-actions">
            <sl-button size="small" href=${setsHref}>Tool sets</sl-button>
            ${this.can('view_tools') && !this.denied ? html`<sl-button size="small" href="/console/tools?editor=advanced">What you can call</sl-button>` : nothing}
          </div>
        </header>
      </div>
      ${id && !service && this.ready && !this.loading ? html`<p role="status">This service is unavailable. Choose a service to continue.</p>` : nothing}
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
                  data-console-setup
                  .user=${this.user}
                  .toolSetsHref=${setsHref}
                  .assignments=${this.access?.assignments ?? []}
                  .assignedSlug=${this.access?.assignments?.[0]?.slug ?? ''}
                  .assignmentBlocker=${this.loading ? 'Checking tool set access…' : assignmentBlocker(this.access)}
                  .servers=${this.servers}
                  .tools=${this.tools}
                  .serverId=${service?.id ?? ''}
                  .discoveryActions=${{
                    signIn: this.canChangeDiscovery(
                      service?.id ?? '',
                      'edit_mcp_servers'
                    ),
                    edit: this.hasDiscoveryPermission('edit_mcp_servers'),
                    scan: this.hasDiscoveryPermission('manage_mcp_servers'),
                  }}
                  .canRegister=${this.session.enabled && this.can('manage_own_agents')}
                  .memberAccess=${this.session.enabled ? this.access : undefined}
                  .inventoryReady=${this.ready}
                  .loading=${this.loading}
                  @setup-close=${this.close}
                  @setup-select-server=${(e: CustomEvent<string>) =>
                    this.select(e.detail)}
                  @setup-add-server=${() => {
                    rememberSetup('discovery:', this.session);
                    go(
                      '/console/tools?dialog=connect&setup_return=mcp' +
                        selected
                    );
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
                  @member-connections-changed=${() => {
                    rememberSetup(null);
                    invalidateTools(this.session.cache);
                    void this.read();
                  }}
                  @setup-refresh=${() => void this.read()}
                  @setup-personal-action=${(e: CustomEvent<string>) =>
                    rememberSetup('personal:' + e.detail, this.session)}
                  @setup-personal-finished=${() => rememberSetup(null)}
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
  if (!setupReturn(url.searchParams)) return false;
  rememberSetup(null);
  go(setupHref(url.searchParams.get('setup_service')));
  return true;
}

/**
 * After provider sign-in started from setup, return to setup for the same
 * service. Returns the address to show, or null to leave the page as it is.
 */
export function resumeSetupAddress(href: string): string | null {
  const url = new URL(href);
  if (
    url.origin !== location.origin ||
    !/^\/console\/tools\/?$/.test(url.pathname)
  )
    return null;
  const oauth = new URLSearchParams(url.hash.slice(1));
  const personal = url.searchParams.get('connect');
  const result = oauth.get('setup_mcp');
  if (!result && !(personal && url.searchParams.has('result'))) {
    // A provider can return via a plain Back to Tools link after refusal.
    if (!setupReturn(url.searchParams)) {
      rememberSetup(null);
      clearRuleSuggestions();
    }
    return null;
  }
  if (personal || !['discovery', 'success', 'error'].includes(result ?? ''))
    clearRuleSuggestions();
  let saved: string | null = null;
  try {
    saved = sessionStorage.getItem(SETUP_RESUME);
    sessionStorage.removeItem(SETUP_RESUME);
  } catch {
    return null;
  }
  if (!saved) return null;
  const [kind, id = '', ...scope] = saved.split(':');
  const pending =
    kind === 'discovery' && result ? pendingRuleSuggestions() : null;
  if (
    url.searchParams.has('setup') ||
    !scope.length ||
    scope.join(':') !== JSON.stringify(currentConsoleSession()?.cache.scope)
  ) {
    if (pending) clearRuleSuggestions();
    return null;
  }
  const failure = setupFailureParams(oauth);
  if (kind === 'personal') {
    clearRuleSuggestions();
    if (
      !personal &&
      result === 'error' &&
      oauth.get('server') === id &&
      serviceQuery(id)
    )
      return url.origin + setupHref(id) + '#' + failure.toString();
    if (window.opener) return null;
    const outcome = url.searchParams.get('result');
    return !result &&
      personal === id &&
      serviceQuery(id) &&
      (outcome === 'connected' || outcome === 'failed')
      ? url.origin + setupHref(id)
      : null;
  }
  const server = oauth.get('server');
  const service = id || pending;
  if (
    kind !== 'discovery' ||
    personal ||
    (server && server !== service) ||
    !serviceQuery(service) ||
    (result !== 'success' && result !== 'error' && result !== 'discovery')
  ) {
    if (pending) clearRuleSuggestions();
    return null;
  }
  // The inventory consumes the saved id to verify a newly added server.
  // Closing that receipt continues setup without repeating the scan.
  if (!id && pending && (result === 'success' || result === 'discovery'))
    return (
      url.origin +
      '/console/tools?setup_return=mcp' +
      serviceQuery(pending) +
      '#setup_mcp=' +
      result
    );
  if (pending) clearRuleSuggestions();
  return (
    url.origin +
    setupHref(service) +
    '#' +
    (result === 'error' ? failure.toString() : 'setup_mcp=' + result)
  );
}
