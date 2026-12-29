import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { getConsoleAuthIdentity } from '../../utils/console-auth-identity';
import { parseUTCDate } from '../../utils/date';
import { REST_API_PREFIX } from '../../api-path';
import type { ConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
import { focusFormTitle } from '../../services/console-form';
import {
  type McpMode,
  mcpModeSelector,
  mcpEndpoint,
} from '../../components/mcp-discovery';
import {
  Directory,
  request,
  toolsStyles,
} from '../../components/tool-directory';
import {
  MCP_SETUP_CLIENTS,
  mcpSignInSetup,
  type McpSetupClientId,
} from '../../utils/ide-configs';
import {
  knownState,
  memberConnection,
  signInError,
  signInGuidance,
  verifySignInViewer,
  watchPendingSignIns,
} from '../../utils/mcp-sign-in';
import { assignmentHref } from './connection-binding';
import { connectionsPath, when } from './agent-collection';
import type { Connection } from './connections-view';
import { planParam } from '../../utils/plan-return';
import '../../components/what-this-allows';
import '../../components/upstream-connections';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';

interface Service {
  id: string;
  name: string;
  mode: string;
  auth: string;
  state?: string;
  sign_in_error?: string | null;
  revision?: number;
  binding_revision?: string;
  credential_kind?: 'oauth' | 'key';
  provider_identity?: string;
  assignment?: string;
  consented?: boolean;
}
interface Setup {
  checked_at: string;
  first_use?: string;
  member: string;
  sets: { id: string; name: string; slug?: string }[];
  bound: string | null;
  slug: string | null;
  agent_id?: string;
  can_preview: boolean;
  servers: Service[];
  last_use?: string;
  tool_calls?: number;
}
const steps = ['Connection', 'Sign-in', 'Review', 'Verify'];
const input = (e: Event): string => (e.target as HTMLInputElement).value;
function methodMatches(s: Service): boolean {
  if (s.mode === 'shared')
    return (
      !s.assignment && s.credential_kind == null && s.binding_revision == null
    );
  if (s.assignment !== 'service')
    return (
      s.credential_kind == null &&
      (!!s.assignment || s.binding_revision == null)
    );
  // Older setup replies have neither field. Keep their generic label.
  if (s.credential_kind === undefined && s.binding_revision === undefined)
    return true;
  if (typeof s.binding_revision !== 'string' || !s.binding_revision.trim())
    return false;
  if (s.credential_kind === 'oauth') return s.auth === 'oauth';
  return (
    s.credential_kind === 'key' &&
    ['oauth', 'bearer', 'api_key'].includes(s.auth) &&
    ['connected', 'reconnect_required'].includes(s.state ?? '')
  );
}

function serviceReady(s: Service, machine: boolean): boolean {
  if (!methodMatches(s)) return false;
  if (s.mode === 'shared') return true;
  if (s.mode !== 'per_member' || s.state !== 'connected') return false;
  if (!machine) return !s.assignment;
  return (
    s.assignment === 'owner' ||
    s.assignment === 'service' ||
    (s.assignment === 'member' && s.consented === true)
  );
}

function providerLabel(s: Service, machine: boolean): string {
  if (!methodMatches(s)) return 'Provider assignment unavailable';
  if (s.mode === 'shared')
    return !s.auth || s.auth === 'none'
      ? 'No provider sign-in required'
      : 'Shared connection';
  if (s.mode !== 'per_member') return 'Status unavailable';
  const state = memberConnection(
    knownState(s.state) ? s.state : null,
    machine && s.assignment !== 'service' ? null : s.sign_in_error
  ).label;
  if (!machine)
    return s.assignment
      ? 'Status unavailable'
      : state +
          (s.state === 'connected' && s.provider_identity
            ? ' as ' + s.provider_identity
            : '');
  switch (s.assignment) {
    case 'unassigned':
      return 'No connection assigned';
    case 'owner':
      return 'Owner connection · ' + state;
    case 'member':
      return (
        'Named member · ' +
        (s.consented ? 'consent recorded' : 'awaiting consent') +
        ' · ' +
        state
      );
    case 'service':
      if (s.credential_kind === 'key') {
        const label =
          s.auth === 'bearer' ? 'Dedicated bearer token' : 'Dedicated API key';
        return (
          label +
          (s.state === 'connected' ? ' · Connected' : ' · Needs replacement')
        );
      }
      if (s.state === 'confirmation_required')
        return 'Dedicated account · Awaiting administrator confirmation';
      return (
        (s.credential_kind === 'oauth'
          ? 'Dedicated account · '
          : 'Dedicated service connection · ') + state
      );
    default:
      return 'Provider assignment unavailable';
  }
}

/** The provider round trip stays in a separate window. Drafts never leave this host. */
@customElement('connect-agent')
export class ConnectAgent extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  @state() private step = 0;
  @state() private options?: Setup;
  @state() private managed = false;
  @state() private mcpMode: McpMode = 'native';
  @state() private kind: 'app' | 'key' = 'app';
  @state() private selected = '';
  @state() private endpoint = '';
  @state() private app: McpSetupClientId | 'other' = 'claude-code';
  @state() private more = false;
  @state() private busy = false;
  @state() private error = '';
  @state() private verified = false;
  @state() private confirmed = false;
  @state() private provider = 0;
  private choices?: Directory<Connection>;
  private generation = 0;
  private popup?: Window | null;
  private watch?: number;
  private baseline?: Setup;
  private life = new AbortController();
  private readonly signInCurrent = watchPendingSignIns(
    this,
    () =>
      this.live &&
      this.step === 1 &&
      this.signIn?.state === 'connecting' &&
      this.signIn.mode === 'per_member',
    async (signal) => {
      const ticket = this.generation;
      const service = this.signIn;
      const current = () =>
        !signal.aborted &&
        this.live &&
        this.signInCurrent() &&
        !this.busy &&
        ticket === this.generation &&
        service === this.signIn &&
        this.step === 1;
      if (!current()) return;
      try {
        await verifySignInViewer(signal);
        if (!current()) return;
        const next = await this.readOptions(signal);
        if (!current() || !this.options) return;
        if (
          !this.sameScope(this.options, next) ||
          this.options.servers.length !== next.servers.length ||
          this.options.servers.some((s, i) => {
            const updated = next.servers[i];
            return (
              s.id !== updated.id ||
              s.auth !== updated.auth ||
              s.mode !== updated.mode ||
              s.assignment !== updated.assignment ||
              (i !== this.provider &&
                JSON.stringify(s) !== JSON.stringify(updated))
            );
          })
        )
          throw new Error('Scope changed.');
        this.options = next;
        this.confirmed = false;
      } catch {
        if (current()) this.invalidateSetup();
      }
    },
    () => this.stop()
  );

  private invalidateSetup(): void {
    this.options = this.baseline = undefined;
    this.mcpMode = 'native';
    this.confirmed = this.verified = false;
    this.step = this.provider = 0;
    this.error =
      'Could not verify the connection. Check your access and try again.';
  }

  static styles = [
    ...toolsStyles,
    css`
      .steps {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .line {
        align-items: flex-start;
      }
      label {
        display: grid;
        gap: var(--sl-spacing-x-small);
      }
      select,
      input {
        font: inherit;
        background: var(--console-surface);
        color: inherit;
        min-height: var(--target);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding-inline: var(--sl-spacing-small);
        max-width: 100%;
        min-width: 0;
      }
      a {
        display: inline-flex;
        align-items: center;
        min-height: var(--target);
      }
      .warning {
        border-left: 3px solid var(--sl-color-warning-600);
        padding-left: var(--sl-spacing-medium);
      }
      pre {
        margin: 0;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        max-width: 100%;
        font-size: var(--console-text-meta);
      }
      footer {
        width: 100%;
      }
      sl-copy-button {
        min-width: var(--target);
        min-height: var(--target);
      }
      p {
        margin: 0;
        line-height: 1.55;
      }
    `,
  ];
  private membership: string | null = null;
  private release?: () => void;
  private managedFocus?: AbortController;

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (!changed.has('session')) return;
    this.release?.();
    this.stop();
    this.life = new AbortController();
    this.membership = getConsoleAuthIdentity();
    this.release = this.session.cache.onDispose(() => this.stop());
    this.step = 0;
    this.app = 'claude-code';
    this.more = false;
    if (this.live) this.choose('app');
  }
  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('focus', this.returned);
  }
  /** Back from the terminal or the app: look again without being asked. */
  private returned = (): void => {
    if (this.step === 3 && !this.verified && !this.busy && this.baseline)
      void this.verify(true);
  };
  disconnectedCallback(): void {
    window.removeEventListener('focus', this.returned);
    this.release?.();
    this.stop();
    super.disconnectedCallback();
  }
  private stop(): void {
    this.managedFocus?.abort();
    this.options = this.baseline = undefined;
    this.confirmed = this.verified = false;
    this.managed = false;
    this.mcpMode = 'native';
    this.generation++;
    this.life.abort();
    this.choices?.pager.disconnect();
    clearInterval(this.watch);
    this.popup?.close();
    this.popup = null;
    this.requestUpdate();
  }
  private get live(): boolean {
    return (
      this.isConnected &&
      !!this.membership &&
      this.membership === getConsoleAuthIdentity() &&
      !this.session.cache.disposed &&
      !this.life.signal.aborted
    );
  }
  private choose(kind: 'app' | 'key'): void {
    this.mcpMode = 'native';
    this.kind = kind;
    this.options = this.baseline = undefined;
    this.selected = this.endpoint = '';
    this.provider = 0;
    this.choices?.pager.disconnect();
    this.choices = new Directory(this, this.session, connectionsPath, {
      own: 'true',
      state: 'active',
      kind,
    });
    void this.read();
  }
  private async readOptions(signal: AbortSignal): Promise<Setup> {
    const params = new URLSearchParams();
    if (this.endpoint) params.set('selection', this.endpoint);
    if (this.selected) params.set('connection', this.selected);
    const options = await request<Setup>(connectionsPath + '/setup?' + params, {
      cache: 'no-store',
      signal,
    });
    for (const server of options.servers) {
      server.sign_in_error =
        !server.assignment ||
        (server.assignment === 'service' &&
          server.credential_kind !== 'key' &&
          options.can_preview === true)
          ? signInError(server.state, server.sign_in_error)
          : null;
      if (server.state !== 'connected' || server.assignment)
        delete server.provider_identity;
    }
    return options;
  }
  private async read(): Promise<Setup | undefined> {
    const ticket = ++this.generation;
    this.busy = true;
    this.error = '';
    try {
      const options = await this.readOptions(this.life.signal);
      if (ticket !== this.generation || !this.live) return;
      const reviewed = this.checks.slice(0, this.provider);
      const old = this.options;
      const selection = this.endpoint || options.bound;
      const set = options.sets.find((s) => s.id === selection);
      const machine = this.kind === 'key' && !!this.selected;
      const row = this.selectedRow;
      if (this.options && !this.sameAccess(options, this.options))
        this.mcpMode = 'native';
      if (
        this.step > 0 &&
        machine &&
        row &&
        options.agent_id &&
        row.agent_id !== options.agent_id
      ) {
        this.step = 1;
        this.provider = 0;
        this.options = this.baseline = undefined;
        this.confirmed = this.verified = false;
        this.error =
          'The agent for this key changed. Go back and choose the connection. Review the binding again.';
        return;
      }
      if (
        options.member !== this.session.cache.scope.effectivePerson ||
        machine !== !!options.agent_id ||
        (machine &&
          !hasPermission(this.session.permissions, 'manage_own_agents')) ||
        (selection &&
          (!set || !options.slug || (set.slug && set.slug !== options.slug))) ||
        (this.endpoint && options.bound && this.endpoint !== options.bound) ||
        (!selection && !!options.slug) ||
        (this.selected &&
          (!row ||
            (row.tool_set_id ?? null) !== options.bound ||
            (machine && row.agent_id !== options.agent_id)))
      )
        throw new Error('Connection unavailable');
      this.options = options;
      this.confirmed = false;
      // Consenting to one service may coincide with a change to a previous one.
      if (
        this.step === 1 &&
        ((old && !this.sameScope(options, old)) ||
          JSON.stringify(reviewed) !==
            JSON.stringify(this.checks.slice(0, this.provider)) ||
          old?.servers[this.provider]?.id !== this.signIn?.id)
      ) {
        this.provider = 0;
        this.confirmed = false;
        this.error =
          'A provider or access limit changed. Check the accounts again.';
      }
      return options;
    } catch {
      if (ticket === this.generation && this.live) {
        this.mcpMode = 'native';
        this.step = this.provider = 0;
        this.verified = this.confirmed = false;
        this.baseline = this.options = undefined;
        this.error =
          'Could not load available connections. Check the binding and your access.';
      }
    } finally {
      if (ticket === this.generation) this.busy = false;
    }
  }
  private sameScope(a: Setup, b: Setup): boolean {
    return (
      a.slug === b.slug &&
      a.bound === b.bound &&
      a.member === b.member &&
      a.agent_id === b.agent_id &&
      a.can_preview === b.can_preview &&
      JSON.stringify(
        a.sets.find((s) => s.id === (this.endpoint || a.bound))
      ) ===
        JSON.stringify(b.sets.find((s) => s.id === (this.endpoint || b.bound)))
    );
  }
  private sameAccess(a: Setup, b: Setup): boolean {
    return (
      this.sameScope(a, b) &&
      JSON.stringify(a.servers) === JSON.stringify(b.servers)
    );
  }

  private get url(): string {
    return mcpEndpoint(this.options?.slug ?? '', this.mcpMode);
  }
  private mode(): unknown {
    return this.session.enabled
      ? mcpModeSelector(this.mcpMode, (mode) => (this.mcpMode = mode))
      : nothing;
  }
  private allowed(row: Connection): boolean {
    return (
      row.kind === this.kind &&
      row.own &&
      row.state === 'active' &&
      row.user_id === this.session.cache.scope.effectivePerson &&
      (this.kind === 'app' || !!row.agent_id)
    );
  }
  private get selectedRow(): Connection | undefined {
    return this.choices?.pager.rows.find(
      (c) => c.id === this.selected && this.allowed(c)
    );
  }
  private get checks(): Service[] {
    return this.options?.servers || [];
  }
  /**
   * No server needs this person's own sign-in, so there is nothing to confirm
   * between choosing the app and copying its command.
   */
  private get simple(): boolean {
    return (
      this.kind === 'app' &&
      !this.selected &&
      !!this.options &&
      this.checks.every((s) => s.mode === 'shared' && methodMatches(s))
    );
  }
  /** This setup went straight to the command; Back returns to the choice. */
  @state() private direct = false;
  private get short(): boolean {
    return this.step === 3 ? this.direct : this.simple;
  }
  private get signIn(): Service | undefined {
    return this.checks[this.provider];
  }
  private close = (): void => {
    // The parent focuses the opener synchronously. After a disabled select
    // blurs to body, the still-active trap would pull focus back to Close.
    if (this.step === 0 && !this.managed)
      this.renderRoot.querySelector('sl-dialog')?.modal.deactivate();
    this.mcpMode = 'native';
    this.managed = false;
    this.dispatchEvent(new Event('setup-close'));
  };
  private async oauth(s: Service): Promise<void> {
    if (
      this.busy ||
      !this.live ||
      this.kind !== 'app' ||
      s.assignment ||
      s.auth !== 'oauth' ||
      s.mode !== 'per_member' ||
      !methodMatches(s) ||
      this.signIn !== s ||
      !knownState(s.state)
    )
      return;
    const ticket = this.generation;
    const popup = window.open('about:blank', '_blank', 'popup');
    if (!popup) {
      this.error = 'Allow the sign-in window and try again.';
      return;
    }
    popup.opener = null;
    this.popup = popup;
    this.busy = true;
    this.error = '';
    const current = () =>
      this.live &&
      ticket === this.generation &&
      this.popup === popup &&
      this.signIn === s &&
      this.kind === 'app' &&
      this.step === 1;
    const check = async (): Promise<void> => {
      const { signal } = this.life;
      await verifySignInViewer(signal);
      if (!current() || popup.closed) throw new Error('Sign-in cancelled.');
      const fresh = await this.readOptions(signal);
      if (
        !current() ||
        popup.closed ||
        !this.options ||
        !this.sameAccess(this.options, fresh)
      )
        throw new Error('Connection changed.');
    };
    try {
      await check();
      const result = await request<{ authorize_token: string }>(
        '/upstream-connections/' + s.id + '/authorize-token',
        {
          method: 'POST',
          retryAuth: false,
          redirect: 'error',
          isCurrent: current,
          cache: 'no-store',
          signal: this.life.signal,
        }
      );
      if (
        !current() ||
        typeof result.authorize_token !== 'string' ||
        !result.authorize_token
      )
        throw new Error('Sign-in unavailable.');
      await check();
      if (!current() || popup.closed) {
        popup.close();
        this.busy = false;
        return;
      }
      popup.location.replace(
        REST_API_PREFIX +
          '/mcp-servers/' +
          s.id +
          '/oauth/authorize?code=' +
          encodeURIComponent(result.authorize_token)
      );
      const deadline = Date.now() + 11 * 60_000;
      this.watch = window.setInterval(() => {
        if (!current() || Date.now() >= deadline) {
          clearInterval(this.watch);
          popup.close();
          if (current()) {
            this.busy = false;
            this.error =
              'Sign-in timed out. Check sign-in before trying again.';
          }
          return;
        }
        let returned = false;
        try {
          if (!popup.closed) {
            const callback = new URL(popup.location.href);
            returned =
              callback.origin === location.origin &&
              callback.pathname === '/console/tools' &&
              callback.searchParams.get('connect') === s.id;
          }
        } catch {
          return;
        }
        if (!popup.closed && !returned) return;
        clearInterval(this.watch);
        popup.close();
        this.confirmed = false;
        this.popup = null;
        void this.read().then((fresh) => {
          if (
            fresh &&
            this.live &&
            ticket + 1 === this.generation &&
            this.signIn?.id === s.id &&
            !serviceReady(this.signIn, false) &&
            this.signIn.state !== 'connecting'
          )
            this.error = 'Sign-in did not finish. Your choices are still here.';
        });
      }, 350);
    } catch {
      popup.close();
      if (ticket !== this.generation || !this.live) return;
      this.busy = false;
      this.popup = null;
      this.invalidateSetup();
    }
  }
  private get ready(): boolean {
    if (this.busy || !this.options || this.choices?.pager.pageFailed)
      return false;
    if (this.step === 0) {
      if (!this.selected) return this.kind === 'app';
      const row = this.selectedRow;
      return (
        !!row &&
        !this.choices?.pager.loading &&
        (this.kind === 'app' || row.agent_id === this.options.agent_id)
      );
    }
    if (this.step === 1)
      return (
        !this.signIn ||
        (serviceReady(this.signIn, this.kind === 'key') && this.confirmed)
      );
    return true;
  }
  private async next(): Promise<void> {
    if (!this.live || !this.ready) return;
    this.error = '';
    if (this.step === 0) {
      this.provider = 0;
      this.confirmed = false;
      this.direct = this.simple;
      if (this.direct) {
        this.baseline = this.options;
        this.step = 3;
      } else this.step = 1;
      return;
    }
    if (this.step === 1) {
      if (this.provider + 1 < this.checks.length) {
        this.provider++;
        this.confirmed = false;
        return;
      }
      this.step = 2;
      return;
    }
    if (this.step === 2) {
      const old = this.options!;
      const fresh = await this.read();
      if (!fresh) return;
      if (
        !this.sameAccess(fresh, old) ||
        !fresh.servers.every((s) => serviceReady(s, this.kind === 'key'))
      ) {
        this.error =
          'A provider or access limit changed. Review sign-in again.';
        this.provider = 0;
        this.confirmed = false;
        this.step = 1;
        return;
      }
      this.baseline = fresh;
      this.step = 3;
    } else if (this.verified) this.close();
    else await this.verify();
  }
  private async verify(quiet = false): Promise<void> {
    this.busy = true;
    this.session.cache.invalidate(connectionsPath, connectionsPath + '.count');
    const ticket = this.generation;
    await this.choices?.pager.refresh();
    if (!this.live || ticket !== this.generation) return;
    if (
      this.choices?.pager.pageFailed ||
      (this.selected && !this.selectedRow)
    ) {
      this.mcpMode = 'native';
      this.verified = this.confirmed = this.busy = false;
      this.step = this.provider = 0;
      this.selected = this.endpoint = '';
      this.baseline = this.options = undefined;
      this.error =
        'Could not verify this connection. Check your access and select it again.';
      return;
    }
    if (!this.selected && this.baseline) {
      // The app signed in after the command was shown. One match is that app.
      const since = parseUTCDate(this.baseline.checked_at);
      const [app, other] = (this.choices?.pager.rows ?? []).filter(
        (r) =>
          this.allowed(r) && !!r.last_use && parseUTCDate(r.last_use) >= since
      );
      if (app && !other) this.selected = app.id;
    }
    const result = await this.read();
    if (!result) return;
    const baseline = this.baseline;
    if (!baseline || !this.sameAccess(result, baseline)) {
      this.mcpMode = 'native';
      this.provider = 0;
      this.confirmed = false;
      this.step = 1;
      this.error =
        'This connection has different limits or sign-ins. Review the binding again.';
      return;
    }
    if (!this.selected) {
      if (!quiet)
        this.error =
          'No call from your app yet. Sign in from the app and ask it to use a tool, then check again.';
      return;
    }
    this.verified =
      !!result.last_use &&
      (this.kind === 'app'
        ? (result.tool_calls ?? 0) > (baseline.tool_calls ?? 0) &&
          (baseline.tool_calls != null ||
            (!!result.first_use &&
              parseUTCDate(result.first_use) >=
                parseUTCDate(baseline.checked_at)))
        : parseUTCDate(result.last_use) >= parseUTCDate(baseline.checked_at) &&
          (!baseline.last_use ||
            parseUTCDate(result.last_use) > parseUTCDate(baseline.last_use)));
    if (this.verified) this.dispatchEvent(new Event('verified'));
    else if (!quiet)
      this.error =
        'Waiting for a new call on this connection. Retry after using it.';
  }
  private chooseConnection(): unknown {
    const pager = this.choices?.pager;
    return html`<label
        >${this.kind === 'app' ? 'Signed-in app' : 'Existing binding'}
        <select
          data-connection
          ?disabled=${this.step === 3 && this.busy}
          .value=${this.selected}
          @change=${(e: Event) => {
            this.selected = input(e);
            this.error = '';
            if (this.step === 0) {
              this.mcpMode = 'native';
              this.endpoint = '';
              void this.read();
            }
          }}
        >
          <option value="">
            ${this.kind === 'app' ? 'Sign in with a new app' : 'Choose an agent key'}
          </option>
          ${pager?.rows.filter((r) => this.allowed(r)).map((r) => html`<option value=${r.id} ?selected=${this.selected === r.id}>${r.name} · ${r.subject}</option>`)}
        </select>
      </label>
      ${pager?.hasMore ? html`<sl-button size="small" @click=${() => pager.loadMore()}>Load more</sl-button>` : nothing}
      ${pager?.pageFailed ? html`<p role="alert">Could not load connections. <sl-button size="small" @click=${() => pager.retry()}>Retry</sl-button></p>` : nothing}
      ${this.kind === 'key' && pager?.ready && !pager.rows.length ? html`<a href="/console/agents?dialog=add">Add an agent</a>` : nothing}`;
  }
  /** Existing registrations and keys keep their own identity and limits. */
  private get canRegister(): boolean {
    const setup = this.options;
    return (
      this.session.enabled &&
      hasPermission(this.session.permissions, 'manage_own_agents') &&
      this.step === 0 &&
      this.kind === 'app' &&
      !this.selected &&
      this.ready &&
      !!setup &&
      !setup.bound &&
      !setup.agent_id &&
      (!setup.slug || setup.can_preview)
    );
  }

  private async openManaged(): Promise<void> {
    const setup = this.options;
    try {
      await import('../../components/preloop-deploy-wizard');
    } catch {
      this.error = 'Could not load managed agent setup. Try again.';
      return;
    }
    if (!this.live || !this.canRegister || setup !== this.options) return;
    this.managed = true;
    this.managedFocus = new AbortController();
    await focusFormTitle(this, this.managedFocus.signal);
  }

  private async returnToConnection(): Promise<void> {
    this.managedFocus?.abort();
    this.managed = false;
    await this.updateComplete;
    const button =
      this.renderRoot.querySelector<HTMLElementTagNameMap['sl-button']>(
        '[data-managed]'
      );
    await button?.updateComplete;
    if (button?.isConnected) button.focus();
  }

  private async changeToolSet(event: Event): Promise<void> {
    const field = event.currentTarget as HTMLSelectElement;
    const dialog = field.closest('sl-dialog');
    this.mcpMode = 'native';
    this.endpoint = field.value;
    if (!field.matches(':focus')) {
      await this.read();
      return;
    }

    // Disabling the select during the check can blur it. A new focus
    // destination wins even if it also blurs before the reply arrives.
    const pending = new AbortController();
    const signal = AbortSignal.any([this.life.signal, pending.signal]);
    const cancel = (): void => pending.abort();
    const listen = { capture: true, signal };
    // Focus moves within a shadow root need not reach the document.
    document.addEventListener('focusin', cancel, listen);
    this.renderRoot.addEventListener('focusin', cancel, listen);
    window.addEventListener('blur', cancel, { signal });
    try {
      const options = await this.read();
      if (!options) return;
      await this.updateComplete;
      if (
        !signal.aborted &&
        this.live &&
        this.options === options &&
        field.isConnected &&
        !field.disabled &&
        dialog?.open &&
        dialog.modal.isActive() &&
        document.activeElement === document.body
      )
        field.focus();
    } finally {
      pending.abort();
    }
  }

  private connection(options?: Setup): unknown {
    return html`<p>
        Connect for tools only. Your model traffic stays where it is.
      </p>
      ${
        this.kind === 'app'
          ? html`<label
              >App<select
                data-app
                @change=${(e: Event) => (this.app = input(e) as typeof this.app)}
              >
                ${Object.entries(MCP_SETUP_CLIENTS).map(([v, name]) => html`<option value=${v} ?selected=${this.app === v}>${name}</option>`)}
                <option value="other" ?selected=${this.app === 'other'}>
                  Another MCP app
                </option>
              </select></label
            >`
          : nothing
      }
      <details
        ?open=${this.more}
        @toggle=${(e: Event) => (this.more = (e.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>More options</summary>
        <div class="fields">${this.moreOptions(options)}</div>
      </details>`;
  }

  private moreOptions(options?: Setup): unknown {
    return html`<label
        >Authentication<select
          data-auth
          @change=${(e: Event) => this.choose(input(e) as 'app' | 'key')}
        >
          <option value="app" ?selected=${this.kind === 'app'}>
            My Preloop sign-in
          </option>
          ${hasPermission(this.session.permissions, 'manage_own_agents') ? html`<option value="key" ?selected=${this.kind === 'key'}>Existing agent key</option>` : nothing}
        </select></label
      >
      ${this.chooseConnection()}
      ${
        options
          ? html`<label
                >Tool set<select
                  ?disabled=${!!options.bound || this.busy}
                  @change=${this.changeToolSet}
                >
                  ${!options.bound ? html`<option value="">Current inherited access</option>` : nothing}
                  ${options.sets.map((s) => html`<option value=${s.id} ?selected=${(options.bound || this.endpoint) === s.id}>${s.name}</option>`)}
                </select></label
              ><small
                >Other limits still apply. The selected endpoint cannot expand
                them.</small
              >`
          : nothing
      }
      ${this.ready ? this.mode() : nothing}
      ${
        this.canRegister
          ? html`<div class="line">
              <span>Need a separate identity and key?</span>
              <sl-button size="small" data-managed @click=${this.openManaged}
                >Set up a managed agent</sl-button
              >
            </div>`
          : nothing
      }`;
  }
  private providerHelp(s: Service, options: Setup): unknown {
    if (!methodMatches(s)) return nothing;
    if (s.mode === 'shared') {
      return html`<p class="warning">
        ${
          !s.auth || s.auth === 'none'
            ? 'This shared connection requires no provider credentials.'
            : 'Calls use shared provider credentials.'
        }
        No call has been tested.
      </p>`;
    }
    if (s.mode !== 'per_member') return nothing;
    if (this.kind === 'key') {
      if (serviceReady(s, true)) return nothing;
      let help = 'An account admin can check the agent’s provider assignment.';
      if (s.credential_kind === 'key') {
        help =
          'An account admin must replace this credential in the agent assignment.';
      } else if (
        s.assignment === 'service' &&
        s.state === 'confirmation_required'
      ) {
        help =
          'An account admin must check and confirm the provider account in the agent assignment.';
      } else if (s.assignment === 'member') {
        help = s.consented
          ? 'Ask the named member to check their sign-in.'
          : 'Only the named member can allow this agent in My provider sign-ins.';
      } else if (s.assignment === 'owner') {
        help =
          'Ask an account admin to check the agent’s current owner. The owner can check their grant in My provider sign-ins.';
      }
      return html`<p class="warning">${help}</p>
        ${
          options.can_preview === true
            ? html`<a href=${assignmentHref(this.selected, s.id)}
                >Review agent assignment in Connections</a
              >`
            : nothing
        }`;
    }
    if (s.assignment || !methodMatches(s) || !knownState(s.state))
      return nothing;
    const member = memberConnection(s.state, s.sign_in_error);
    return html`<p>
        Only your sign-in for ${s.name} will be used under shared rules.
        ${member.connected && !s.provider_identity ? 'The provider did not return an account label.' : nothing}
      </p>
      ${s.auth === 'oauth' && !member.connected ? html`<p class="guidance">${signInGuidance(s.name, s.state, s.sign_in_error)}</p>` : nothing}
      ${
        s.auth === 'oauth'
          ? html`<sl-button
              size="small"
              ?disabled=${this.busy}
              @click=${() => this.oauth(s)}
              >${member.connected ? 'Use another account' : member.action}</sl-button
            >`
          : html`<upstream-connections
              .serverId=${s.id}
              @member-connections-changed=${() => this.read()}
            ></upstream-connections>`
      }`;
  }

  private providers(options: Setup): unknown {
    const s = this.signIn;
    if (!s)
      return html`<p>
        No required provider sign-ins were found. If no server is available, ask
        an account admin for access.
      </p>`;
    const machine = this.kind === 'key';
    const shared = s.mode === 'shared';
    const ready = serviceReady(s, machine);
    return html`<strong
        >${s.name} · ${this.provider + 1} of ${this.checks.length}</strong
      >
      <p role="status">${providerLabel(s, machine)}</p>
      ${this.providerHelp(s, options)}
      ${
        ready
          ? html`<sl-checkbox
              .checked=${this.confirmed}
              @sl-change=${(e: Event) => (this.confirmed = (e.target as HTMLInputElement).checked)}
            >
              ${machine || shared ? 'I checked the connection for' : 'I checked that this is the intended account for'}
              ${s.name}.</sl-checkbox
            >`
          : html`<sl-button
              size="small"
              ?disabled=${this.busy}
              @click=${() => this.read()}
              >${machine ? 'Check assignment' : 'Check sign-in'}</sl-button
            >`
      }`;
  }
  private accessSummary(): unknown {
    return html`<p>
      ${this.selectedRow?.name || 'Your app'} will use
      ${this.kind === 'key' ? 'the existing agent binding' : 'your Preloop membership'}
      under shared rules. Model traffic stays where it is.
    </p>`;
  }

  private review(options: Setup): unknown {
    return html`${this.accessSummary()} ${this.mode()}
      <code>${this.url}</code>
      ${options.servers.map((s) => html`<span>${s.name} · ${providerLabel(s, this.kind === 'key')}</span>`)}
      ${this.accessPreview(options)}`;
  }

  private accessPreview(options: Setup): unknown {
    const set = options.bound || this.endpoint;
    if (!set) return nothing;
    const id = options.agent_id || this.selected.slice(4) || options.member;
    const ceiling = !!options.agent_id || !this.selected;
    return options.can_preview &&
      !(this.selected && this.endpoint && !options.bound && !options.agent_id)
      ? html`<what-this-allows
          .subject=${{ kind: options.agent_id ? 'agent' : this.selected ? 'client' : 'member', id }}
          .subjectName=${this.selectedRow?.name || 'You'}
          .toolSetId=${set}
          .assign=${ceiling}
          .keyBinding=${ceiling}
        ></what-this-allows>`
      : html`<p>What this allows</p>
          <small
            >Cannot tell yet which calls will pass. The gateway checks each call
            against your access and shared rules.</small
          >`;
  }

  private check(options: Setup): unknown {
    const config =
      this.kind === 'app' && this.app !== 'other'
        ? mcpSignInSetup(
            MCP_SETUP_CLIENTS[this.app],
            location.origin,
            'project',
            this.url
          )
        : null;
    const endpoint = html`<div class="line">
      <code>${this.url}</code
      ><sl-copy-button
        .value=${this.url}
        copy-label="Copy endpoint"
      ></sl-copy-button>
    </div>`;
    return html`<p>
        ${config && config.code !== this.url ? `Run this for ${MCP_SETUP_CLIENTS[this.app as McpSetupClientId]}, then sign in to Preloop when it asks.` : this.kind === 'key' ? 'Configure this endpoint and supply the existing key separately through the app’s credential settings.' : 'Add this Streamable HTTP endpoint to your app and sign in to Preloop.'}
      </p>
      ${config && config.code !== this.url ? nothing : endpoint}
      ${
        config
          ? html`${
                config.code !== this.url
                  ? html`<div class="line">
                      <pre>${config.code}</pre>
                      <sl-copy-button
                        .value=${config.code}
                        copy-label="Copy setup command"
                      ></sl-copy-button>
                    </div>`
                  : nothing
              } <small>${config.instructions}</small>`
          : nothing
      }
      ${
        !this.direct
          ? nothing
          : options.bound || this.endpoint
            ? html`<details>
                <summary>What this allows</summary>
                <div class="fields">${this.review(options)}</div>
              </details>`
            : this.accessSummary()
      }
      ${this.mcpMode === 'discovery' ? html`<small>Use <code>search_tools</code> to find available tools and <code>call_tool</code> to request one. Check the result in your app. Activity alone does not confirm success.</small>` : nothing}
      ${
        this.verified
          ? html`<p role="status">
              New use recorded ${when(options.last_use)}. Check the result in
              your app.
            </p>`
          : html` <p>
                Waiting for the first call from your app. No call is sent
                automatically.
              </p>
              ${this.kind === 'app' && this.baseline?.tool_calls == null ? this.chooseConnection() : nothing}`
      }`;
  }
  render(): unknown {
    if (!this.live) return nothing;
    return html`<sl-dialog
      open
      label=${this.managed ? 'Set up a managed agent' : 'Connect an agent'}
      @sl-request-close=${(event: Event) => {
        if (event.target === event.currentTarget) this.close();
      }}
    >
      ${
        this.managed && this.canRegister
          ? html`<preloop-deploy-wizard
              .initialPath=${'custom'}
              .initialUsage=${'mcp'}
              .mcpMode=${this.mcpMode}
              .initialSetSlug=${this.endpoint ? (this.options?.slug ?? '') : ''}
              .initialSetId=${this.endpoint}
              @deploy-cancel=${this.returnToConnection}
              @deploy-wizard-done=${this.close}
            ></preloop-deploy-wizard>`
          : this.renderPersonalSetup()
      }
    </sl-dialog>`;
  }

  private renderPersonalSetup(): unknown {
    const o = this.options;
    return html`<div class="fields">
        <small class="steps" role="status"
          >${o || this.step ? (this.short ? `Step ${this.step ? 2 : 1} of 2 · ` : `Step ${this.step + 1} of 4 · `) : nothing}${steps[this.step]}</small
        >
        ${this.step === 0 ? this.connection(o) : o && !this.busy ? (this.step === 1 ? this.providers(o) : this.step === 2 ? this.review(o) : this.check(o)) : nothing}
        ${this.busy ? html`<sl-skeleton effect="none"></sl-skeleton>` : nothing}
        ${this.error ? html`<p role="alert">${this.error} ${!o ? html`<sl-button size="small" @click=${() => this.read()}>Retry</sl-button>` : nothing}</p>` : nothing}
      </div>
      <footer slot="footer">
        <sl-button
          size="small"
          @click=${() => {
            if (!this.step) {
              this.close();
              return;
            }
            if (this.short) this.step = 0;
            else if (this.step === 1 && this.provider > 0) this.provider--;
            else this.step--;
            this.confirmed = false;
            this.error = '';
            this.verified = false;
          }}
          ?disabled=${this.busy && this.step > 0}
          >${this.step ? 'Back' : 'Cancel'}</sl-button
        >
        ${this.step === 3 && !this.verified && planParam() ? html`<sl-button size="small" @click=${this.close}>Back to plan</sl-button>` : nothing}
        <sl-button
          size="small"
          variant="primary"
          ?disabled=${!this.ready}
          @click=${this.next}
          >${this.step === 3 ? (this.verified ? 'Done' : 'Check connection') : this.step === 2 ? 'Connect an agent' : 'Continue'}</sl-button
        >
      </footer>`;
  }
}
