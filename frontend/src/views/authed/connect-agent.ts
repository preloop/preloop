import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { parseUTCDate } from '../../utils/date';
import { REST_API_PREFIX } from '../../api-path';
import type { ConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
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
import { connectionsPath, when } from './agent-collection';
import type { Connection } from './connections-view';
import '../../components/what-this-allows';
import '../../components/upstream-connections';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';

interface Service {
  id: string;
  name: string;
  mode: string;
  auth: string;
  state?: string;
  provider_identity?: string;
  assignment?: string;
  consented?: boolean;
}
interface Setup {
  checked_at: string;
  first_use?: string;
  member: string;
  sets: { id: string; name: string }[];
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
const serviceReady = (s: Service): boolean =>
  s.mode !== 'per_member' ||
  (s.assignment
    ? s.state === 'connected' &&
      s.assignment !== 'unassigned' &&
      (s.assignment !== 'member' || s.consented === true)
    : s.state === 'connected');

/** The provider round trip stays in a separate window. Drafts never leave this host. */
@customElement('connect-agent')
export class ConnectAgent extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  @state() private step = 0;
  @state() private options?: Setup;
  @state() private kind: 'app' | 'key' = 'app';
  @state() private selected = '';
  @state() private endpoint = '';
  @state() private app: McpSetupClientId | 'other' = 'other';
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
  private readonly life = new AbortController();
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
      .warning {
        border-left: 3px solid var(--sl-color-warning-600);
        padding-left: var(--sl-spacing-medium);
      }
      pre {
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
  protected firstUpdated(): void {
    this.choose('app');
  }
  disconnectedCallback(): void {
    this.generation++;
    this.life.abort();
    this.choices?.pager.disconnect();
    clearInterval(this.watch);
    this.popup?.close();
    super.disconnectedCallback();
  }
  private get live(): boolean {
    return (
      this.isConnected &&
      !this.session.cache.disposed &&
      !this.life.signal.aborted
    );
  }
  private choose(kind: 'app' | 'key'): void {
    this.kind = kind;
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
  private async read(): Promise<Setup | undefined> {
    const ticket = ++this.generation;
    this.busy = true;
    this.error = '';
    const params = new URLSearchParams();
    if (this.endpoint) params.set('selection', this.endpoint);
    if (this.selected) params.set('connection', this.selected);
    try {
      const options = await request<Setup>(
        connectionsPath + '/setup?' + params,
        { cache: 'no-store', signal: this.life.signal }
      );
      if (ticket !== this.generation || !this.live) return;
      const reviewed = this.checks.slice(0, this.provider);
      this.options = options;
      // Consenting to one service may coincide with a change to a previous one.
      if (
        this.step === 1 &&
        JSON.stringify(reviewed) !==
          JSON.stringify(this.checks.slice(0, this.provider))
      ) {
        this.provider = 0;
        this.confirmed = false;
        this.error = 'A previous provider changed. Check the accounts again.';
      }
      return options;
    } catch {
      if (ticket === this.generation && this.live) {
        this.options = undefined;
        this.error =
          'Could not load available connections. Check the binding and your access.';
      }
    } finally {
      if (ticket === this.generation) this.busy = false;
    }
  }
  private get url(): string {
    return (
      location.origin +
      '/mcp/v1' +
      (this.options?.slug
        ? '/sets/' + encodeURIComponent(this.options.slug)
        : '')
    );
  }
  private get selectedRow(): Connection | undefined {
    return this.choices?.pager.rows.find((c) => c.id === this.selected);
  }
  private get checks(): Service[] {
    const servers = this.options?.servers || [];
    const shared = servers.filter((s) => s.mode !== 'per_member');
    return [
      ...servers.filter((s) => s.mode === 'per_member'),
      ...(shared.length
        ? [
            {
              ...shared[0],
              name:
                shared.length === 1
                  ? shared[0].name
                  : shared.length + ' shared servers',
            },
          ]
        : []),
    ];
  }
  private get signIn(): Service | undefined {
    return this.checks[this.provider];
  }
  private close = (): void => {
    this.dispatchEvent(new Event('setup-close'));
  };
  private async oauth(s: Service): Promise<void> {
    if (this.busy || !this.live) return;
    const popup = window.open('about:blank', '_blank', 'popup');
    if (!popup) {
      this.error = 'Allow the sign-in window and try again.';
      return;
    }
    popup.opener = null;
    this.popup = popup;
    this.busy = true;
    this.error = '';
    try {
      const result = await request<{ authorize_token: string }>(
        '/upstream-connections/' + s.id + '/authorize-token',
        { method: 'POST', cache: 'no-store', signal: this.life.signal }
      );
      if (!this.live || popup.closed) {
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
      this.watch = window.setInterval(() => {
        let returned = false,
          success = false;
        try {
          if (!popup.closed) {
            const callback = new URL(popup.location.href);
            returned =
              callback.origin === location.origin &&
              callback.pathname === '/console/tools' &&
              callback.searchParams.get('connect') === s.id;
            success =
              returned && callback.searchParams.get('result') === 'connected';
          }
        } catch {
          return;
        }
        if (!popup.closed && !returned) return;
        clearInterval(this.watch);
        popup.close();
        this.confirmed = false;
        void this.read().then(() => {
          if (this.live && !success)
            this.error = 'Sign-in did not finish. Your choices are still here.';
        });
      }, 350);
    } catch {
      popup.close();
      this.busy = false;
      this.error = 'Could not start sign-in. Try again.';
    }
  }
  private get ready(): boolean {
    if (this.busy || !this.options || this.choices?.pager.pageFailed)
      return false;
    if (this.step === 0) return this.kind === 'app' || !!this.selectedRow;
    if (this.step === 1)
      return !this.signIn || (serviceReady(this.signIn) && this.confirmed);
    return true;
  }
  private async next(): Promise<void> {
    if (!this.ready) return;
    this.error = '';
    if (this.step === 0) {
      this.provider = 0;
      this.confirmed = false;
      this.step = 1;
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
        fresh.slug !== old.slug ||
        fresh.bound !== old.bound ||
        fresh.member !== old.member ||
        fresh.agent_id !== old.agent_id ||
        JSON.stringify(fresh.servers) !== JSON.stringify(old.servers) ||
        !fresh.servers.every(serviceReady)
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
  private async verify(): Promise<void> {
    this.busy = true;
    this.session.cache.invalidate(connectionsPath, connectionsPath + '.count');
    await this.choices?.pager.refresh();
    if (!this.live) return;
    if (!this.selected) {
      this.busy = false;
      this.error =
        'Choose the exact registration after signing in to check its first call.';
      return;
    }
    const result = await this.read();
    if (!result) return;
    const baseline = this.baseline;
    if (
      !baseline ||
      result.slug !== baseline.slug ||
      result.bound !== baseline.bound ||
      result.agent_id !== baseline.agent_id ||
      result.member !== baseline.member ||
      JSON.stringify(result.servers) !== JSON.stringify(baseline.servers)
    ) {
      this.provider = 0;
      this.confirmed = false;
      this.step = 1;
      this.error =
        'This connection has different limits or sign-ins. Review the binding again.';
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
    else
      this.error =
        'Waiting for a new call on this connection. Retry after using it.';
  }
  private chooseConnection(): unknown {
    const pager = this.choices?.pager;
    return html`<label
        >${this.kind === 'app' ? 'Signed-in app' : 'Existing binding'}
        <select
          ?disabled=${this.step === 3 && this.busy}
          .value=${this.selected}
          @change=${(e: Event) => {
            this.selected = input(e);
            this.error = '';
            if (this.step === 0) {
              this.endpoint = '';
              void this.read();
            }
          }}
        >
          <option value="">
            ${this.kind === 'app' ? 'Sign in with a new app' : 'Choose an agent key'}
          </option>
          ${pager?.rows.map((r) => html`<option value=${r.id} ?selected=${this.selected === r.id}>${r.name} · ${r.subject}</option>`)}
        </select>
      </label>
      ${pager?.hasMore ? html`<sl-button size="small" @click=${() => pager.loadMore()}>Load more</sl-button>` : nothing}
      ${pager?.pageFailed ? html`<p role="alert">Could not load connections. <sl-button size="small" @click=${() => pager.retry()}>Retry</sl-button></p>` : nothing}
      ${this.kind === 'key' && pager?.ready && !pager.rows.length ? html`<a href="/console/agents?dialog=add">Add an agent</a>` : nothing}`;
  }
  private connection(options?: Setup): unknown {
    return html`<p>
        Connect for tools only. Your model traffic stays where it is.
      </p>
      <label
        >Authentication<select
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
        this.kind === 'app'
          ? html`<label
              >App setup<select
                @change=${(e: Event) => (this.app = input(e) as typeof this.app)}
              >
                <option value="other">Custom MCP app</option>
                ${Object.entries(MCP_SETUP_CLIENTS).map(([v, name]) => html`<option value=${v} ?selected=${this.app === v}>${name}</option>`)}
              </select></label
            >`
          : nothing
      }
      ${
        options
          ? html`<label
                >Tool set<select
                  ?disabled=${!!options.bound || this.busy}
                  @change=${(e: Event) => {
                    this.endpoint = input(e);
                    void this.read();
                  }}
                >
                  ${!options.bound ? html`<option value="">Current inherited access</option>` : nothing}
                  ${options.sets.map((s) => html`<option value=${s.id} ?selected=${(options.bound || this.endpoint) === s.id}>${s.name}</option>`)}
                </select></label
              ><small
                >Other limits still apply. The selected endpoint cannot expand
                them.</small
              >`
          : nothing
      }`;
  }
  private providers(options: Setup): unknown {
    const s = this.signIn;
    if (!s)
      return html`<p>
        No required provider sign-ins were found. If no server is available, ask
        an account admin for access.
      </p>`;
    return html`<strong
        >${s.name} · ${this.provider + 1} of ${this.checks.length}</strong
      >
      ${
        s.mode !== 'per_member'
          ? html`<p class="warning">
              Calls use a shared connection for
              ${options.servers
                .filter((s) => s.mode !== 'per_member')
                .map((s) => s.name)
                .join(', ')}.
              These servers will not use your personal sign-in.
            </p>`
          : s.assignment
            ? html`<p>
                Agent connection · ${s.assignment}.
                ${serviceReady(s) ? '' : 'Waiting for assignment or consent. Check the agent’s provider sign-in in Connections.'}
              </p>`
            : html`<p>
                  Only your sign-in for ${s.name} will be used under shared
                  rules.
                  ${s.state === 'connected' ? s.provider_identity || 'The provider did not return an account label.' : 'Missing sign-in.'}
                </p>
                ${s.auth === 'oauth' ? html`<sl-button size="small" ?disabled=${this.busy} @click=${() => this.oauth(s)}>${s.state === 'connected' ? 'Use another account' : 'Sign in'}</sl-button>` : html`<upstream-connections .serverId=${s.id}></upstream-connections>`}`
      }
      ${serviceReady(s) ? html`<sl-checkbox .checked=${this.confirmed} @sl-change=${(e: Event) => (this.confirmed = (e.target as HTMLInputElement).checked)}>I checked that this is the intended account for ${s.name}.</sl-checkbox>` : html`<sl-button size="small" ?disabled=${this.busy} @click=${() => this.read()}>Check sign-in</sl-button>`}`;
  }
  private review(options: Setup): unknown {
    const id = options.agent_id || this.selected.slice(4) || options.member;
    const set = options.bound || this.endpoint;
    const ceiling = !!set && (!!options.agent_id || !this.selected);
    return html`<p>
        ${this.selectedRow?.name || 'Your app'} will use
        ${this.kind === 'key' ? 'the existing agent binding' : 'your Preloop membership'}
        under shared rules. Model traffic stays where it is.
      </p>
      <code>${this.url}</code>
      ${options.servers.map((s) => html`<span>${s.name} · ${s.assignment || s.provider_identity || (s.mode === 'per_member' ? 'Your sign-in' : 'Shared connection')}</span>`)}
      ${
        options.can_preview &&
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
                >Cannot tell yet which calls will pass. The gateway checks each
                call against your access and shared rules.</small
              >`
      }`;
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
    return html`<p>
        ${this.kind === 'key' ? 'Configure this endpoint and supply the existing key separately through the app’s credential settings.' : 'Add this Streamable HTTP endpoint to your app and sign in to Preloop.'}
      </p>
      <div class="line">
        <code>${this.url}</code
        ><sl-copy-button
          .value=${this.url}
          copy-label="Copy endpoint"
        ></sl-copy-button>
      </div>
      ${
        config
          ? html`<pre>${config.code}</pre>
              <small>${config.instructions}</small>`
          : nothing
      }
      ${
        this.verified
          ? html`<p role="status">
              New use recorded ${when(options.last_use)}.
            </p>`
          : html` <p>
                Waiting for the first attributed call. No call is sent
                automatically.
              </p>
              ${this.kind === 'app' && this.baseline?.tool_calls == null ? this.chooseConnection() : nothing}`
      }`;
  }
  render(): unknown {
    if (!this.live) return nothing;
    const o = this.options;
    return html`<sl-dialog
      open
      label="Connect an agent"
      @sl-request-close=${this.close}
    >
      <div class="fields">
        <small class="steps" role="status"
          >Step ${this.step + 1} of 4 · ${steps[this.step]}</small
        >
        ${this.step === 0 ? this.connection(o) : o ? (this.step === 1 ? this.providers(o) : this.step === 2 ? this.review(o) : this.check(o)) : nothing}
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
            if (this.step === 1 && this.provider > 0) this.provider--;
            else this.step--;
            this.confirmed = false;
            this.error = '';
            this.verified = false;
          }}
          ?disabled=${this.busy && this.step > 0}
          >${this.step ? 'Back' : 'Cancel'}</sl-button
        >
        <sl-button
          size="small"
          variant="primary"
          ?disabled=${!this.ready}
          @click=${this.next}
          >${this.step === 3 ? (this.verified ? 'Done' : 'Check connection') : this.step === 2 ? 'Connect an agent' : 'Continue'}</sl-button
        >
      </footer>
    </sl-dialog>`;
  }
}
