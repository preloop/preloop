/** The reserved agent and its human-only policy editors share one scoped read. */
import { pageCrumb } from './page-crumb';
import { pageFrameStyles } from '../styles/page-frame';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { statusBadge } from '../utils/status-badge';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { ApiError, fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { ConsolePager } from '../console-paging';
import { consoleSessionReady, currentConsoleSession } from '../console-session';
import {
  consolePanelMotion,
  enterConsolePage,
  consoleDialogMotion,
} from '../console-transition';
import { askPreloopAgent } from './agent-ask';
import { withLocalReset } from './agent-day';
import {
  isNewConsole,
  getConsolePreferences,
} from '../utils/console-preferences';
import { formatRelativeTime } from '../utils/date';
import { formatUsd } from '../utils/money';
import consoleStyles from '../styles/console-styles.css?inline';
import './console-windowed-list';
import type { ConsoleRow } from './console-windowed-list';

const agentPath = '/console/agents/preloop_agent';
const rulePath = '/console/rules/edit?builtin=preloop_agent';
const tools = ['preloop_find_operations', 'preloop_call', 'preloop_code_mode'];
const toolNames: Record<string, string> = {
  preloop_call: 'Call an operation',
  preloop_find_operations: 'Find operations',
  preloop_code_mode: 'Dry run',
  preloop_lookup: 'Look up what Preloop does',
  preloop_assess: 'Judge whether a goal fits',
  preloop_guide: 'Send you to a page or form',
  preloop_propose_contribution: 'Draft a public issue for your review',
};
const tabs = ['Activity', 'Access', 'Rules', 'Cost', 'Extensions'];
const readKey = { resource: 'agent.eligibility' };
interface Action {
  id: string;
  title: string;
  default: boolean;
}
interface Access {
  account: string;
  instance_enabled: boolean;
  enabled: boolean;
  /** The operator lets accounts publish to Preloop as the person. */
  publish_offered?: boolean;
  /** This account turned it on. */
  publish_enabled?: boolean;
  available: boolean;
  reason: string;
  rollout: boolean;
  can_manage: boolean;
  can_rules: boolean;
  can_sessions: boolean;
  can_end: boolean;
  can_audit: boolean;
  can_cost: boolean;
  can_decisions: boolean;
  can_choose_model: boolean;
  can_view: boolean;
  can_invite: boolean;
  can_pause: boolean;
  hosted: boolean;
  stopped: boolean;
  model?: string;
  model_status?: string;
  /** False only when the account's own key pays, so nothing is capped. */
  model_capped?: boolean;
  effective_tools?: string[];
  daily_usd: number | null;
  remaining_usd: number | null;
  revision: string;
  held: string[];
  tools: string[];
  actions: Action[];
}
interface Thread {
  id: string;
  conversation_id: string;
  display_title: string;
  state: string;
  model: string | null;
  last_activity_at: string;
  turn_count: number;
  can_continue: boolean;
  control?: { turn_state: string };
  estimated_cost?: number | null;
}
interface Page {
  items: Thread[];
  next_cursor: string | null;
  total: number;
}
const reasons: Record<string, string> = {
  instance_off:
    'The Preloop agent is not enabled here. Your installation administrator can enable it.',
  account_off: 'The Preloop agent is off.',
  cap_missing: 'An account admin can set a daily limit in the agent settings.',
  rollout: 'The Preloop agent is not available for this account yet.',
  admins_only: 'The Preloop agent is for owners and admins of this account.',
  no_model: 'Choose one visible default model that uses the hosted gateway.',
  host_unavailable: 'Check the default model and hosted checkpoint storage.',
  emergency_stop: 'Emergency stop is active. New requests are blocked.',
  daily_cap: 'You’ve reached your daily limit. It resets at midnight UTC.',
  allowance:
    'The account’s built-in model allowance is used up. Add credit or set your own default model.',
  no_access: 'You need permission to view and run this flow.',
};
const groups: [string, RegExp][] = [
  ['People and access', /^(person|invitation|team|role|access|toolset)\./],
  ['Rules and approval routes', /^(rule|workflow|policy)\./],
  [
    'Credentials and connections',
    /^(credential|key|server|ci|tracker|chat|webhook)\./,
  ],
  [
    'Limits and account changes',
    /^(budget|price|model|retention|subaccount)\./,
  ],
  ['Flows, runs and other changes', /./],
];

async function request<T>(
  path: string,
  signal: AbortSignal,
  body?: unknown,
  method = 'PUT'
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    signal,
    cache: 'no-store',
    passive: !body || path === '/sessions/query',
    readOnly: path === '/sessions/query',
    ...(body
      ? {
          method,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      : {}),
  });
  if (!response.ok)
    throw new ApiError('Could not verify the request.', response.status);
  return response.json();
}

@customElement('builtin-agent-settings')
export class BuiltinAgentSettings extends LitElement {
  @property() page: 'agent' | 'rule' | 'conversations' = 'agent';
  @property() tab = 'activity';
  @state() private access?: Access;
  @state() private error = '';
  @state() private disabledHere = false;
  @state() private retryRead = false;
  @state() private notice = '';
  @state() private busy = false;
  @state() private mode: 'settings' | 'rule' | 'end' = 'settings';
  @state() private review = false;
  @state() private confirmed = false;
  @state() private enabled = false;
  @state() private publish = false;
  @state() private cap = '';
  @state() private scope = 'all';
  private get management(): boolean {
    return this.allowedTools.includes('preloop_call');
  }
  private get allowedTools(): string[] {
    return this.scope === 'all'
      ? tools
      : this.scope === 'none'
        ? []
        : this.scope.split(',');
  }
  @state() private held = new Set<string>();
  @state() private sample = 'flow.pause';
  private selected?: Thread;
  private status = '';
  private abort = new AbortController();
  private unsubscribe?: () => void;
  private motion?: () => void;
  private pager?: ConsolePager<Thread>;
  private query = '';
  private model = '';
  private date = '';
  private continuable = false;
  private timer?: number;

  static styles = [
    unsafeCSS(consoleStyles),
    consolePanelMotion,
    consoleDialogMotion,
    css`
      :host {
        display: block;
        min-width: 0;
        color: var(--sl-color-neutral-1000);
        font-size: var(--console-text-body);
        line-height: 1.5;
        overflow-wrap: anywhere;
      }
      * {
        box-sizing: border-box;
      }
      main {
        max-width: var(--console-max-width, 100%);
        margin: auto;
      }
      h1,
      h2,
      p {
        margin: 0;
      }
      h1 {
        font-size: var(--console-text-h1);
        line-height: 1.25;
        font-weight: 600;
      }
      h2,
      strong {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      p,
      small,
      summary,
      header > a {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      a {
        color: var(--console-link-color);
        text-decoration: none;
      }
      a:hover {
        text-decoration: underline;
      }
      header {
        margin-bottom: var(--sl-spacing-large);
      }
      .page-top {
        margin-bottom: var(--sl-spacing-medium);
      }
      .row,
      footer,
      nav,
      .facts,
      .filters {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      .row,
      footer {
        justify-content: space-between;
      }
      .row > div {
        flex: 1;
        min-width: 0;
      }
      .layout {
        display: grid;
        grid-template-columns: minmax(0, 1.9fr) minmax(0, 1fr);
        gap: var(--sl-spacing-large);
      }
      .stack {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
        min-width: 0;
      }
      section {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
        min-width: 0;
      }
      section h2 {
        margin-bottom: var(--sl-spacing-small);
      }
      .item,
      details,
      .facts {
        border-top: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-small);
      }
      .item:last-child {
        padding-bottom: 0;
      }
      .links a {
        display: block;
        padding-block: var(--sl-spacing-x-small);
      }
      .links a::before {
        content: '›';
        margin-right: var(--sl-spacing-x-small);
      }
      .facts {
        gap: var(--sl-spacing-large);
        padding-top: var(--sl-spacing-medium);
      }
      .facts small,
      .facts strong {
        display: block;
      }
      nav {
        margin-block: var(--sl-spacing-medium);
        border-bottom: 1px solid var(--console-hairline);
        gap: var(--sl-spacing-large);
      }
      nav a {
        padding-block: var(--sl-spacing-small);
        color: var(--console-meta-color);
        border-bottom: 2px solid transparent;
      }
      nav a[aria-current='page'] {
        border-color: var(--sl-color-primary-600);
        color: inherit;
      }
      sl-badge::part(base) {
        font-weight: 500;
      }
      sl-button {
        max-width: 100%;
      }
      sl-skeleton {
        margin-block: var(--sl-spacing-large);
      }
      dialog {
        margin: auto;
        padding: 0;
        width: min(100%, 36rem);
        max-width: 100%;
        max-height: 90dvh;
        border: 0;
        border-radius: var(--sl-border-radius-large);
        background: var(--console-surface-raised);
        color: inherit;
      }
      dialog[open] {
        display: flex;
        flex-direction: column;
        animation: open var(--console-panel-duration) ease-out;
      }
      @keyframes open {
        from {
          opacity: 0;
          transform: translateY(var(--sl-spacing-small));
        }
      }
      dialog::backdrop {
        background: var(--sl-overlay-background-color);
      }
      .dialog-head,
      footer {
        padding: var(--sl-spacing-small) var(--sl-spacing-large);
      }
      .dialog-head {
        border-bottom: 1px solid var(--console-hairline);
      }
      footer {
        border-top: 1px solid var(--console-hairline);
        justify-content: flex-end;
      }
      .body {
        overflow: auto;
        padding: var(--sl-spacing-large);
        gap: var(--sl-spacing-medium);
      }
      .fields {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: var(--sl-spacing-medium);
      }
      input,
      select,
      textarea {
        width: 100%;
        min-width: 0;
        min-height: var(--sl-input-height-medium);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-input-background-color);
        color: inherit;
        font: inherit;
      }
      .check {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        cursor: pointer;
        min-height: var(--sl-input-height-medium);
      }
      input[type='checkbox'] {
        width: var(--sl-spacing-medium);
        height: var(--sl-spacing-medium);
        min-height: 0;
        flex-shrink: 0;
        accent-color: var(--sl-color-primary-600);
      }
      .group {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      .group details {
        flex: 1;
        min-width: 0;
        border: 0;
        padding: 0;
      }
      summary {
        cursor: pointer;
        color: inherit;
        font-size: inherit;
        line-height: var(--sl-input-height-medium);
      }
      .group input {
        align-self: flex-start;
        margin-top: var(--sl-spacing-small);
      }
      .filters > * {
        flex: 1 1 8rem;
      }
      .filters {
        margin-bottom: var(--sl-spacing-medium);
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
      [role='status'] {
        color: var(--console-meta-color);
      }
      .info {
        padding-block: var(--sl-spacing-small);
      }
      @media (max-width: 1000px) {
        .layout {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base),
        input,
        select,
        summary,
        .check,
        nav a,
        .links a {
          min-height: 44px;
        }
        .links a {
          display: flex;
          align-items: center;
        }
      }
      @media (max-width: 767px) {
        section,
        .body {
          padding: var(--sl-spacing-medium);
        }
        .fields {
          grid-template-columns: 1fr;
        }
        dialog {
          width: 100%;
          height: 100dvh;
          max-height: 100dvh;
          border-radius: 0;
        }
        .body {
          flex: 1;
        }
        .dialog-head,
        footer {
          padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        }
        .facts,
        nav {
          gap: var(--sl-spacing-medium);
        }
        .window {
          display: none;
        }
      }
    `,
    pageFrameStyles,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.abort = new AbortController();
    this.motion = enterConsolePage(this);
    void this.load();
  }

  disconnectedCallback(): void {
    this.clear();
    super.disconnectedCallback();
  }

  protected updated(changed: Map<string, unknown>): void {
    if (
      changed.has('tab') &&
      this.tab === 'activity' &&
      this.access?.can_sessions &&
      !this.pager
    )
      this.list();
  }

  private clear(): void {
    this.abort.abort();
    this.unsubscribe?.();
    this.motion?.();
    this.pager?.disconnect();
    this.pager = undefined;
    clearTimeout(this.timer);
    this.dialog?.close();
    this.access = undefined;
    this.retryRead = this.disabledHere = false;
    this.query =
      this.model =
      this.date =
      this.cap =
      this.error =
      this.notice =
        '';
    this.held = new Set();
    this.selected = undefined;
    this.status = '';
    this.continuable = this.busy = this.confirmed = this.review = false;
  }

  private async load(): Promise<void> {
    if (this.abort.signal.aborted) this.abort = new AbortController();
    const { signal } = this.abort;
    const session = currentConsoleSession() ?? (await consoleSessionReady());
    if (
      signal.aborted ||
      !isNewConsole() ||
      !session?.enabled ||
      getConsolePreferences().impersonating
    ) {
      if (!signal.aborted)
        this.error = 'This page requires your own session in the new console.';
      return;
    }
    this.error = '';
    this.retryRead = false;
    this.unsubscribe?.();
    this.unsubscribe = session.cache.onDispose(() => {
      this.clear();
      this.error = 'Access changed. Check your permissions.';
    });
    const read = session.cache.read(
      readKey,
      (s) => request<Access>('/agent/eligibility', s),
      signal
    );
    if (read.hit && !this.access) this.apply(read.hit.value);
    try {
      const data = await read.refresh;
      if (signal.aborted) return;
      if (this.dialog?.open && data.revision !== this.access?.revision)
        this.dialog.close();
      this.apply(data);
    } catch (error) {
      if (signal.aborted) return;
      const status = (error as ApiError).status;
      this.retryRead =
        !status || status >= 500 || status === 408 || status === 429;
      if (!this.retryRead) {
        this.clear();
        this.error =
          status === 404
            ? 'This page is unavailable.'
            : 'Access changed. Check your permissions.';
        return;
      }
      this.disabledHere = false;
      this.error =
        this.page === 'rule'
          ? 'Could not load the built-in rule.'
          : this.page === 'conversations'
            ? 'Could not load Preloop agent conversations.'
            : 'Could not load Preloop agent settings.';
    }
  }

  private apply(data: Access): void {
    this.retryRead = false;
    this.disabledHere =
      data.instance_enabled === false && data.reason === 'instance_off';
    if (
      !data.can_view ||
      !data.instance_enabled ||
      !data.rollout ||
      (this.page === 'conversations' && !data.can_sessions)
    ) {
      this.pager?.disconnect();
      this.pager = undefined;
      this.dialog?.close();
      this.selected = undefined;
      this.cap = '';
      this.held = new Set();
      this.access = undefined;
      this.error = this.disabledHere
        ? ''
        : (reasons[data.reason] ?? 'You do not have access to this agent.');
      return;
    }
    const changed = this.access?.revision !== data.revision;
    if (!data.can_sessions) {
      this.pager?.disconnect();
      this.pager = undefined;
    }
    this.access = data;
    if (changed) this.resetDraft(data);
    if (
      !this.pager &&
      data.can_sessions &&
      (this.page === 'conversations' ||
        (this.page === 'agent' && this.tab === 'activity'))
    )
      this.list();
  }

  private resetDraft(data: Access): void {
    this.enabled = data.enabled;
    this.publish = !!data.publish_enabled;
    this.scope = tools.every((name) => data.tools.includes(name))
      ? 'all'
      : tools.filter((name) => data.tools.includes(name)).join(',') || 'none';
    this.held = new Set(data.held);
    this.cap = data.daily_usd ? String(Number(data.daily_usd)) : '';
  }

  private list(): void {
    const cache = currentConsoleSession()?.cache;
    if (!cache || !this.access?.can_sessions) return;
    const query = this.query.trim();
    const filters = {
      source: 'preloop_agent',
      ...(this.status ? { state: this.status } : {}),
      can_continue: this.continuable,
      sort: 'last_activity',
      ...(this.model.trim() ? { model: this.model.trim() } : {}),
      ...(this.date ? { start_date: new Date(this.date).toISOString() } : {}),
    };
    const get = (
      signal: AbortSignal,
      count_only: boolean,
      cursor: string | null = null,
      limit = 50
    ) =>
      request<Page>(
        '/sessions/query',
        signal,
        {
          query,
          filters,
          count_only,
          cursor,
          limit,
          // The first words tell the rows apart. Only their writer has a row.
          include_snippet_text: true,
        },
        'POST'
      );
    this.pager?.disconnect();
    this.pager = new ConsolePager<Thread>(
      cache,
      { resource: 'agent.threads', filters: { ...filters, query } },
      {
        async page(cursor, limit, signal) {
          const data = await get(signal, false, cursor, limit);
          return { items: data.items, nextCursor: data.next_cursor };
        },
        async count(signal) {
          const { total } = await get(signal, true);
          return { matched: total, total };
        },
      },
      () => this.requestUpdate()
    );
    void this.pager.refresh();
  }

  private filter(field: 'query' | 'date' | 'model', event: Event): void {
    this[field] = (event.target as HTMLInputElement).value;
    clearTimeout(this.timer);
    this.timer = window.setTimeout(() => this.list(), 180);
  }

  private get dialog(): HTMLDialogElement | null {
    return this.renderRoot?.querySelector('dialog') ?? null;
  }
  private async open(mode: 'settings' | 'rule' | 'end'): Promise<void> {
    if (!this.access) return;
    this.mode = mode;
    this.review = this.confirmed = false;
    this.notice = this.error = '';
    if (mode === 'settings') this.resetDraft(this.access);
    await this.updateComplete;
    this.dialog?.showModal();
  }

  private async save(): Promise<void> {
    const data = this.access;
    if (!data || this.busy) return;
    const { signal } = this.abort;
    this.error = '';
    if (
      this.mode === 'settings' &&
      ((this.cap !== '' && !(Number(this.cap) > 0)) ||
        (this.enabled && !this.cap && data.model_capped !== false))
    ) {
      this.error =
        this.cap === ''
          ? 'Set a daily cap before turning on.'
          : 'Set a daily cap above zero.';
      return;
    }
    if (this.mode === 'settings' && !this.review) {
      this.review = true;
      return;
    }
    this.busy = true;
    try {
      if (this.mode === 'end') {
        if (!this.selected || !data.can_end) return;
        const id = this.selected.conversation_id;
        const path = '/flow-conversations/' + encodeURIComponent(id);
        const receipt = await request<{ id: string }>(
          path + '/end',
          signal,
          {},
          'POST'
        );
        const saved = await request<{ id: string; state: string }>(
          path,
          signal
        );
        if (signal.aborted) return;
        if (receipt.id !== id || saved.id !== id || saved.state !== 'ended')
          throw new Error();
        this.dialog?.close();
        this.notice = 'Conversation ended.';
        currentConsoleSession()?.cache.invalidate(
          'agent.threads',
          'agent.threads.count'
        );
        void this.pager?.refresh();
        return;
      }
      const body =
        this.mode === 'settings'
          ? {
              enabled: this.enabled,
              daily_usd: this.cap || null,
              tools: this.allowedTools,
              ...(data.publish_offered ? { publish: this.publish } : {}),
            }
          : { held: Array.from(this.held), confirm_narrowing: this.confirmed };
      const receipt = await request<Access>('/agent/' + this.mode, signal, {
        ...body,
        revision: data.revision,
      });
      currentConsoleSession()?.cache.invalidate(
        readKey.resource,
        'agent.threads',
        'agent.threads.count'
      );
      const saved = await request<Access>('/agent/eligibility', signal);
      if (signal.aborted) return;
      const equal = (a: string[], b: string[]): boolean =>
        a.length === b.length && a.every((item) => b.includes(item));
      const matches =
        this.mode === 'settings'
          ? saved.enabled === this.enabled &&
            (!data.publish_offered ||
              !!saved.publish_enabled === this.publish) &&
            Number(saved.daily_usd) === Number(this.cap) &&
            equal(saved.tools, this.allowedTools)
          : equal(saved.held, Array.from(this.held));
      if (
        !matches ||
        receipt.revision !== saved.revision ||
        receipt.revision === data.revision
      )
        throw new Error();
      this.apply(saved);
      this.dialog?.close();
      this.notice =
        this.mode === 'rule' ? 'Held changes saved.' : 'Agent settings saved.';
      void this.pager?.refresh();
    } catch (e) {
      if (signal.aborted) return;
      const status = (e as ApiError).status;
      if (status === 403 || status === 401) {
        this.dialog?.close();
        this.access = undefined;
        this.pager?.disconnect();
        this.pager = undefined;
        this.error = 'Access changed. Check your permissions.';
      } else if (status === 409) {
        this.dialog?.close();
        await this.load();
        this.error = 'Review the change again.';
      } else
        this.error =
          status === 422
            ? 'Check the amount and the selected changes.'
            : 'Could not verify yet. Check again.';
    } finally {
      this.busy = false;
    }
  }

  private item(title: string, detail: unknown, state?: unknown): unknown {
    return html`<div class="item row">
      <div>
        <b>${title}</b>
        <p>${detail}</p>
      </div>
      ${state}
    </div>`;
  }

  private readonly present = (row: Thread): ConsoleRow => {
    const id = encodeURIComponent(row.conversation_id);
    const href = '/console/flow-conversations/' + id + '/talk';
    return {
      id: row.id,
      name: row.display_title,
      href,
      facts: [
        statusBadge(
          row.control?.turn_state === 'stopped'
            ? 'Stopped'
            : row.control?.turn_state === 'failed'
              ? 'Failed'
              : row.can_continue
                ? 'Can continue'
                : row.state === 'ended'
                  ? 'Ended'
                  : row.state === 'live'
                    ? 'Working'
                    : 'Waiting'
        ),
        html`<time title=${new Date(row.last_activity_at).toLocaleString()}
          >${formatRelativeTime(row.last_activity_at)}</time
        >`,
        row.turn_count,
        row.estimated_cost == null ? '—' : formatUsd(row.estimated_cost),
        row.model ?? '—',
      ],
      actions: html`<div class="links">
        <a class="window" href=${href} target=${'thread-' + id}
          >Open in window</a
        >
        ${this.access?.can_cost ? html`<a href=${'/console/spend?conversation_id=' + id}>Spend</a>` : nothing}
        ${this.access?.can_audit ? html`<a href=${'/console/audit?conversation_id=' + id}>Audit log</a>` : nothing}
        ${this.access?.can_decisions ? html`<a href=${'/console/inbox/approvals?conversation_id=' + id}>Decisions</a>` : nothing}
        ${
          this.access?.can_end && row.state !== 'ended'
            ? html`<sl-button
                variant="danger"
                outline
                data-end
                @click=${() => {
                  this.selected = row;
                  void this.open('end');
                }}
                >End conversation</sl-button
              >`
            : nothing
        }
      </div>`,
    };
  };

  private sessions(): unknown {
    const pager = this.pager;
    if (!pager)
      return html`<section>
        You need access to Sessions to see these conversations.
      </section>`;
    return html`<section>
      <h2>
        ${this.page === 'agent' ? 'Recent conversations' : 'Your sessions'}${pager.count?.matched ? html`<small aria-live="polite"> · ${pager.count.matched.toLocaleString()}</small>` : nothing}
      </h2>
      ${
        this.page === 'conversations'
          ? html`<div class="filters page-bar">
              <input
                type="search"
                aria-label="Search sessions"
                placeholder="Search"
                maxlength="256"
                @input=${(e: Event) => this.filter('query', e)}
              />
              <select
                aria-label="State"
                @change=${(e: Event) => {
                  this.status = (e.target as HTMLSelectElement).value;
                  this.list();
                }}
              >
                <option value="">All states</option>
                <option value="live">Working</option>
                <option value="idle">Idle</option>
                <option value="ended">Ended</option>
              </select>
              <input
                maxlength="256"
                aria-label="Model"
                placeholder="Model alias"
                @input=${(e: Event) => this.filter('model', e)}
              />
              <input
                type="date"
                aria-label="Active since"
                @input=${(e: Event) => this.filter('date', e)}
              />
              <label class="check"
                ><input
                  type="checkbox"
                  @change=${(e: Event) => {
                    this.continuable = (e.target as HTMLInputElement).checked;
                    this.list();
                  }}
                />Can continue</label
              >
            </div>`
          : nothing
      }
      ${pager.pageFailed || pager.countFailed ? html`<p role="alert">Could not refresh ${pager.pageFailed ? 'sessions' : 'the count'}. <sl-button @click=${() => pager.retry()}>Retry</sl-button></p>` : nothing}
      ${
        pager.ready && !pager.rows.length
          ? html`<p>
              ${this.query || this.model || this.date || this.status || this.continuable ? 'No conversations match these filters.' : 'Your first conversation will appear here.'}
            </p>`
          : html`<console-windowed-list
              label="Preloop agent conversations"
              .columns=${['Subject', 'State', 'Last activity', 'Asks', 'USD est.', 'Model'].map((label) => ({ label }))}
              .present=${this.present}
              .count=${pager.count}
              .rows=${pager.rows}
              .loading=${!pager.ready && !pager.pageFailed}
              .more=${pager.hasMore}
              .fetching=${pager.loading}
              @load-more=${() => pager.loadMore()}
            ></console-windowed-list>`
      }
    </section>`;
  }

  private examples(data: Access): unknown {
    const preview = (id: string, title: string): unknown => {
      const invite = id === 'person.invite';
      if (data.stopped)
        return this.item(
          title,
          'Emergency stop is active.',
          statusBadge('Refused')
        );
      const allowed =
        this.management && (invite ? data.can_invite : data.can_pause);
      if (!allowed)
        return this.item(
          title,
          'Your access or tool set does not allow this.',
          statusBadge('Refused')
        );
      if (!this.enabled)
        return this.item(
          title,
          'The Preloop agent is off.',
          statusBadge('Off')
        );
      if (!data.hosted || !data.model)
        return this.item(
          title,
          'Check the default model.',
          statusBadge('Cannot tell yet')
        );
      if (!invite && id !== 'flow.pause')
        return this.item(
          title,
          'Open the page to check this action.',
          statusBadge('Cannot tell yet')
        );
      const held = invite || this.held.has(id);
      return this.item(
        title,
        held
          ? 'Acts as you. Your OK is required.'
          : 'Uses your flow access. Other rules still apply.',
        statusBadge(held ? 'Held' : 'Allowed', held ? 'warning' : 'success')
      );
    };
    return html`<div>
      <h2>What this allows</h2>
      ${preview('person.invite', 'Invite a person')}
      ${preview('flow.pause', 'Pause a flow')}
      ${this.item('Approve a request', 'Only a person can decide.', statusBadge('Refused'))}
      <details>
        <summary>Try another call</summary>
        <select
          aria-label="Sample action"
          @change=${(e: Event) => (this.sample = (e.target as HTMLSelectElement).value)}
        >
          ${data.actions.map((a) => html`<option value=${a.id} ?selected=${a.id === this.sample}>${a.title}</option>`)}
        </select>
        ${preview(this.sample, data.actions.find((a) => a.id === this.sample)?.title ?? 'Sample')}
      </details>
      <p>
        Examples use your sign-in. Existing rules and approval routes still
        apply.
      </p>
    </div>`;
  }

  private toggle(ids: string[], checked: boolean): void {
    const next = new Set(this.held);
    for (const id of ids)
      if (checked) next.add(id);
      else next.delete(id);
    this.held = next;
    this.notice = '';
  }

  private rule(data: Access): unknown {
    return html`<section>
        <h2>Changes that need your OK</h2>
        ${groups.map(([name], index) => {
          const list = data.actions.filter(
            (a) =>
              groups.findIndex(([, pattern]) => pattern.test(a.id)) === index
          );
          const checked = list.filter((a) => this.held.has(a.id)).length;
          return html`<div class="group">
            <input
              type="checkbox"
              aria-label=${name}
              ?disabled=${!data.can_rules}
              .checked=${checked === list.length}
              .indeterminate=${checked > 0 && checked < list.length}
              @change=${(e: Event) =>
                this.toggle(
                  list.map((a) => a.id),
                  (e.target as HTMLInputElement).checked
                )}
            />
            <details>
              <summary>
                ${name} <small> · ${checked} of ${list.length}</small>
              </summary>
              ${list.map((a) => html`<label class="check"><input type="checkbox" ?disabled=${!data.can_rules} .checked=${this.held.has(a.id)} @change=${(e: Event) => this.toggle([a.id], (e.target as HTMLInputElement).checked)} />${a.title}</label>`)}
            </details>
          </div>`;
        })}
        <p>
          Expand a group to choose individual actions. Checked changes wait for
          the person who asked. Protected calls still need confirmation.
        </p>
        ${!data.can_rules ? html`<p>Only a person with rule management access can edit this rule.</p>` : nothing}
      </section>
      <section>
        <h2>Only a person can</h2>
        ${this.item('Decide approvals', 'Including requests from other sessions.')}
        ${this.item('Change agent protections', 'This rule, the tool set, daily cap and switch.')}
        ${this.item('Manage sign-in and ownership', 'Single sign-on, second factor, account deletion and ownership transfer.')}
        ${this.item('Resume after Emergency stop', 'Each area must be resumed separately.')}
      </section>`;
  }

  private content(data: Access): unknown {
    if (this.page === 'rule') return this.rule(data);
    if (this.page === 'conversations') return this.sessions();
    switch (this.tab) {
      case 'access':
        return html`<section>
          <div class="row">
            <h2>Connections</h2>
            ${this.settingsButton(data)}
          </div>
          ${this.item('Hosted runtime', 'OpenCode · Private conversations', statusBadge(data.hosted ? 'Available' : 'Unavailable'))}
          ${this.item('Acts as you', 'Your permissions are checked again on every call.')}
          ${this.item('Tool set', (data.effective_tools ?? data.tools).length ? 'Management tools within your access' : 'No management tools')}
          ${this.item('Rollout', 'Active members included in the instance rollout.')}
          ${!data.can_manage ? html`<p>Only a person with account management access can change these settings.</p>` : nothing}
        </section>`;
      case 'rules':
        return html`<section class="links">
          <h2>Rules</h2>
          <a href=${rulePath}
            >Agent changes to people, rules, credentials and limits need your
            OK</a
          >
          <a href="/console/inbox/approval-routes">Approval routes</a>
        </section>`;
      case 'cost':
        return html`<section class="links">
          <h2>Your daily allowance</h2>
          ${data.model_capped === false ? this.item('No cap', 'The account’s own key pays for its default model.') : this.item(data.remaining_usd === null ? 'No cap set' : formatUsd(Number(data.remaining_usd)) + ' left', withLocalReset('Includes reserved requests. Resets at midnight UTC.'))}
          ${data.can_cost ? html`<a href="/console/spend">Open Spend</a>` : nothing}
        </section>`;
      case 'extensions':
        return html`<section>
          <h2>Approved tools</h2>
          ${(data.effective_tools ?? data.tools).map((tool) => this.item(toolNames[tool] ?? tool, tool))}
          <p>No unmanaged extensions.</p>
        </section>`;
      default:
        return this.sessions();
    }
  }

  private settingsButton(data: Access): unknown {
    return data.can_manage
      ? html`<sl-button data-settings @click=${() => this.open('settings')}
          >Agent settings</sl-button
        >`
      : nothing;
  }

  private editor(data: Access): unknown {
    const rule = this.mode === 'rule';
    const changes = data.actions.filter(
      (a) => this.held.has(a.id) !== data.held.includes(a.id)
    );
    const narrowing = rule && changes.some((a) => !this.held.has(a.id));
    const ending = this.mode === 'end';
    const title = ending
      ? 'End conversation?'
      : rule
        ? 'Save held changes'
        : 'Preloop agent settings';
    return html`<dialog
      data-console-panel
      aria-labelledby="dialog-title"
      @cancel=${(e: Event) => {
        if (this.busy) e.preventDefault();
      }}
      @close=${() => {
        if (!rule && this.access) this.resetDraft(this.access);
      }}
    >
      <div class="row dialog-head">
        <h2 id="dialog-title">${title}</h2>
        <sl-button
          aria-label="Close"
          ?disabled=${this.busy}
          @click=${() => this.dialog?.close()}
          >×</sl-button
        >
      </div>
      <div class="body stack">
        ${
          ending
            ? html`<strong>${this.selected?.display_title}</strong>
                <p>
                  You will need a new conversation to ask again. Pending changes
                  will be cancelled and this record will remain in Sessions.
                </p>`
            : rule
              ? html`
                  <p>
                    Ask the person before these changes. Fixed restrictions stay
                    in force.
                  </p>
                  ${changes.map((a) => this.item(a.title, this.held.has(a.id) ? 'Ask the requester' : 'Remove the additional hold'))}
                  ${narrowing ? html`<label class="check"><input type="checkbox" .checked=${this.confirmed} @change=${(e: Event) => (this.confirmed = (e.target as HTMLInputElement).checked)} />I confirm the narrower set of held changes.</label>` : nothing}
                `
              : this.review
                ? html`<p>
                      Apply this access and daily cap to each eligible person in
                      ${data.account}.
                    </p>
                    ${this.item(this.enabled ? 'On' : 'Off', this.allowedTools.join(', ') || 'No management tools')}
                    ${this.item('Daily cap', this.cap ? formatUsd(Number(this.cap)) : 'No cap')}
                    ${data.publish_offered ? this.item('Publish to Preloop as me', this.publish ? 'On. Each person approves the exact text or change first.' : 'Off') : nothing}
                    ${data.enabled ? html`<p>Saving ends current conversations and cancels pending changes.</p>` : nothing} `
                : html`<p>
                      ${data.model_capped === false ? 'The daily cap applies only when this server pays. A default model on the account’s own key does not need one.' : 'The switch requires a model and a daily cap.'}
                    </p>
                    <label class="check"
                      ><input
                        type="checkbox"
                        .checked=${this.enabled}
                        @change=${(e: Event) => (this.enabled = (e.target as HTMLInputElement).checked)}
                      />Enable the Preloop agent for ${data.account}</label
                    >
                    ${
                      data.publish_offered
                        ? html`<label class="check"
                            ><input
                              type="checkbox"
                              data-testid="agent-publish"
                              .checked=${this.publish}
                              @change=${(e: Event) => (this.publish = (e.target as HTMLInputElement).checked)}
                            />Publish to Preloop as me: people may send an issue
                            or a pull request to the public Preloop repository
                            under their own GitHub name, after they approve the
                            exact text or change</label
                          >`
                        : nothing
                    }
                    <div class="fields">
                      <label
                        >Daily USD per person<input
                          type="number"
                          step="any"
                          min="0"
                          .value=${this.cap}
                          @input=${(e: Event) => (this.cap = (e.target as HTMLInputElement).value)}
                      /></label>
                      <label
                        >Tool set<select
                          @change=${(e: Event) => (this.scope = (e.target as HTMLSelectElement).value)}
                        >
                          <option value="all" ?selected=${this.scope === 'all'}>
                            All management tools, including dry runs
                          </option>
                          <option
                            value="preloop_find_operations,preloop_call"
                            ?selected=${this.scope === 'preloop_find_operations,preloop_call'}
                          >
                            Find and call operations
                          </option>
                          ${this.scope.includes('preloop_code_mode') ? html`<option value=${this.scope} selected>${this.allowedTools.map((name) => toolNames[name]).join(', ')}</option>` : nothing}
                          <option
                            value="preloop_find_operations"
                            ?selected=${this.scope === 'preloop_find_operations'}
                          >
                            Find operations only
                          </option>
                          <option
                            value="preloop_call"
                            ?selected=${this.scope === 'preloop_call'}
                          >
                            Call an operation only
                          </option>
                          <option
                            value="none"
                            ?selected=${this.scope === 'none'}
                          >
                            No management tools
                          </option>
                        </select></label
                      >
                    </div>
                    <p>
                      Hosted runtime
                      ${data.hosted ? 'available' : 'unavailable'} ·
                      ${data.model ?? (data.model_status === 'unpriced' ? 'Fix price and token limits' : 'No compatible default')}
                      ${data.can_choose_model ? html`<a href="/console/models">Open Models</a>` : nothing}
                    </p>
                    ${this.examples(data)}
                    <p>
                      Each person acts within their own access. Page search
                      stays available when the agent is off.
                      <a href=${rulePath}>Built-in rule</a>
                    </p>`
        }
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      </div>
      <footer>
        <sl-button
          ?disabled=${this.busy}
          @click=${() => (this.review && !rule ? (this.review = false) : this.dialog?.close())}
          >${this.review && !rule ? 'Back' : 'Cancel'}</sl-button
        >
        <sl-button
          variant=${ending ? 'danger' : 'primary'}
          data-save
          ?loading=${this.busy}
          ?disabled=${this.busy || (!ending && (rule ? narrowing && !this.confirmed : this.enabled && (!data.model || !data.hosted || data.stopped)))}
          @click=${this.save}
          >${ending ? 'End conversation' : this.review ? 'Confirm' : rule ? 'Save held changes' : 'Save agent settings'}</sl-button
        >
      </footer>
    </dialog>`;
  }

  render(): unknown {
    const data = this.access,
      rule = this.page === 'rule',
      sessions = this.page === 'conversations';
    const setup = !data?.can_choose_model
      ? 'Ask an account admin to choose a default model you can use.'
      : data.model_status === 'unpriced'
        ? 'Fix the model price and token limits.'
        : data?.model_status === 'ambiguous'
          ? 'Choose one default model.'
          : reasons.no_model;
    const title = sessions
      ? 'Preloop agent conversations'
      : rule
        ? 'Agent changes to people, rules, credentials and limits need your OK'
        : 'Preloop agent';
    if (this.disabledHere)
      return html`<main>
        <div class="page-top">
          <header class="page-head">
            <h1>${rule ? 'Built-in rule' : title}</h1>
          </header>
        </div>
        <section role="status">${reasons.instance_off}</section>
      </main>`;
    const changed = data?.actions.some(
      (a) => this.held.has(a.id) !== data.held.includes(a.id)
    );
    return html`<main>
      <div class="page-top">
        ${sessions || (rule && !data?.can_rules) ? nothing : pageCrumb([rule ? { label: 'Rules', href: '/console/rules' } : { label: 'Agents', href: '/console/agents' }], rule ? 'Built-in rule' : title)}
        <header class="page-head">
          <div>
            <h1>${title}</h1>
            <p class="page-state">
              ${rule ? 'Only a person can change this rule.' : sessions ? 'Only you can see your conversations with the Preloop agent.' : 'Built in. Acts within the signed-in person’s access.'}
            </p>
          </div>
          <div class="page-actions">
            ${
              rule
                ? data?.can_rules
                  ? html`<sl-button
                      variant="primary"
                      ?disabled=${!changed}
                      data-rule
                      @click=${() => this.open('rule')}
                      >Save held changes</sl-button
                    >`
                  : nothing
                : data?.available
                  ? html`<sl-button
                      variant="primary"
                      data-ask
                      @click=${(event: MouseEvent) =>
                        askPreloopAgent({
                          fresh: true,
                          trigger: event.currentTarget as HTMLElement,
                        })}
                      >Ask the Preloop agent</sl-button
                    >`
                  : nothing
            }
          </div>
        </header>
        ${data && this.page === 'agent' ? html`<nav class="page-tabs" aria-label="Agent sections">${tabs.map((title) => html`<a href=${agentPath + '?tab=' + title.toLowerCase()} aria-current=${this.tab === title.toLowerCase() ? 'page' : 'false'}>${title}</a>`)}</nav>` : nothing}
      </div>
      <header>
        ${this.notice ? html`<p role="status">${this.notice}</p>` : nothing}
        ${this.error && !this.dialog?.open ? html`<div class="info" role="alert">${this.error} ${this.retryRead ? html`<sl-button @click=${this.load}>Retry</sl-button>` : nothing}</div>` : nothing}
        ${data && !data.available ? html`<div class="info">${data.reason === 'no_model' ? setup : withLocalReset(reasons[data.reason] ?? '')} ${!data.model && data.can_choose_model && ['no_model', 'account_off'].includes(data.reason) ? html`<a href="/console/models">Open Models</a>` : nothing}</div>` : nothing}
        ${
          data && this.page === 'agent'
            ? html`<div class="facts">
                <div><small>Identity</small><strong>Built in</strong></div>
                <div>
                  <small>Account</small
                  >${statusBadge(data.enabled ? 'On' : 'Off', data.enabled ? 'success' : 'neutral')}
                </div>
                <div>
                  <small>Connection</small
                  ><strong>${data.hosted ? 'Hosted' : 'Unavailable'}</strong>
                </div>
                <div>
                  <small>Model</small
                  ><strong>${data.model ?? 'Unavailable'}</strong>
                </div>
                <div>
                  <small>Daily cap per person</small
                  ><strong
                    >${data.model_capped === false ? 'None on your own key' : data.daily_usd ? formatUsd(Number(data.daily_usd)) : 'Not set'}</strong
                  >
                </div>
              </div>`
            : nothing
        }
      </header>
      ${
        data
          ? html`<div class="layout">
                <div class="stack">${this.content(data)}</div>
                <aside class="stack">
                  <section class="links">
                    <h2>${rule || sessions ? 'In this account' : 'Related'}</h2>
                    <p>
                      ${rule ? 'This rule adds your confirmation to the approvals already required by your account.' : 'The agent uses your access. A model cannot decide an approval or change its own controls.'}
                    </p>
                    ${this.page === 'agent' ? (this.tab !== 'access' && data.can_manage ? html`<a href=${agentPath + '?tab=access'}>Agent settings</a>` : nothing) : data.can_view ? html`<a href=${agentPath}>Preloop agent</a>` : nothing}
                    ${data.can_rules ? (!rule ? html`<a href=${rulePath}>Built-in rule</a>` : html`<a href="/console/inbox/approval-routes">Approval routes</a>`) : nothing}
                    ${!sessions && data.can_sessions ? html`<a href="/console/agent">Preloop agent conversations</a>` : nothing}
                  </section>
                  ${!sessions ? html`<section>${this.examples(data)}</section>` : nothing}
                </aside>
              </div>
              ${this.editor(data)}`
          : this.error
            ? nothing
            : html`<section aria-busy="true">
                <sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton
                ><sl-skeleton></sl-skeleton>
              </section>`
      }
    </main>`;
  }
}

/** The private collection has its own route, separate from the Sessions readers. */
@customElement('agent-conversations-view')
export class AgentConversationsView extends BuiltinAgentSettings {
  override page = 'conversations' as const;

  override render(): unknown {
    if (!isNewConsole()) return html`<a href="/console/sessions">Sessions</a>`;
    return super.render();
  }
}
