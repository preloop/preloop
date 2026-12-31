import { redactionReachStyles } from '../../utils/redaction-reach';
import { pageCrumb } from '../../components/page-crumb';
import { canReviewToolRule } from '../../utils/rule-authority';
import { pinControl } from '../../components/pin-view';
import '../../components/rule-directory';
import '../../components/governance-policy-panel';
import { keyed } from 'lit/directives/keyed.js';
import { LitElement, html, css, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { getFeatures } from '../../api';
import { capabilitiesOf, type CapabilitySet } from '../../capabilities';
import type { ConsoleSession } from '../../console-session';
import type { FormRequest } from '../../services/console-form';
import { modelSource } from './model-data';
import { CONSOLE_PAGE_SIZE } from '../../console-paging';
import { warmOnIntent } from '../../console-intent';
import { focusRulesPage, rulesMore } from '../../components/rule-navigation';
import { hasPermission } from '../../permissions';
import { pageTitle } from '../../utils/page-title';
import { formatRelativeTime } from '../../utils/date';
import { statusBadge } from '../../utils/status-badge';
import { confirmDialog } from '../../components/confirm-dialog';
import {
  Directory,
  filter,
  request,
  DirectoryError,
  inventory,
  type ToolDirectoryList,
} from '../../components/tool-directory';
import { ruleStyles } from '../../components/rule-matches';
import type {
  ConsoleColumn,
  ConsoleRow,
} from '../../components/console-windowed-list';
import { PolicyFiles } from './rule-files';
import type { AccessRulesPanel } from './hierarchy/access-rules-panel';
import type { GovernancePolicyPanel } from '../../components/governance-policy-panel';

import { panels, rulesTabs, type Panel } from '../../components/tools-route';
export type { Panel } from '../../components/tools-route';
type Route = {
  id: string;
  tool_name: string;
  tool_source: string;
  server_name?: string;
  server_label?: string;
  mcp_server_id?: string;
  first_seen_agent_name?: string;
  first_seen_agent_id?: string;
  first_seen_at: string;
  last_seen_at: string;
  seen_count: number;
  state: 'pending' | 'approved' | 'denied';
  revision: string;
  approval_request_id?: string;
  coverage?: string;
  decided_by_user_id?: string;
  decided_at?: string;
};
const registry = '/tools/registry/directory';
const decisions = [
  ['pending', 'Pending'],
  ['approved', 'Approved'],
  ['denied', 'Denied'],
];
const routes: ConsoleColumn[] = [
  { label: 'Tool', sort: 'name' },
  { label: 'Decision', sort: 'state' },
  { label: 'Server', sort: 'source' },
  { label: 'First agent' },
  { label: 'Last seen', sort: 'last' },
  { label: 'Count', numeric: true, sort: 'count' },
];

export function when(value: string): unknown {
  return html`<time datetime=${value} title=${new Date(value).toLocaleString()}
    >${formatRelativeTime(value)}</time
  >`;
}

@customElement('rule-panels')
export class RulePanels extends LitElement {
  static styles = [
    ...ruleStyles,
    redactionReachStyles,
    css`
      nav a,
      sl-menu-item,
      sl-button {
        touch-action: manipulation;
      }
      [data-policy-progress] {
        font-size: var(--console-text-meta);
        color: var(--sl-color-neutral-800);
        flex: 1 1 100%;
        text-align: start;
        padding-block: var(--sl-spacing-x-small);
      }
      [data-policy-progress] progress {
        display: block;
        width: 100%;
        height: 0.35rem;
        margin-block-end: 0.35rem;
        accent-color: var(--sl-color-primary-600);
      }
      .surface[data-skeleton-facts] {
        min-height: 18rem;
        align-content: space-evenly;
      }
      .surface[data-skeleton-facts] sl-skeleton {
        min-height: var(--target);
      }
      .defaults {
        max-width: var(--console-reading-width, 68ch);
      }
      .defaults > * {
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .defaults sl-switch::part(base) {
        min-height: var(--target);
        align-items: center;
      }
      .surface pre,
      textarea.code {
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        line-height: 1.55;
      }
      .surface pre {
        max-height: 14rem;
        overflow: auto;
        margin-bottom: 0;
      }
      .surface h2 {
        margin-top: 0;
      }
      .surface > .actions {
        margin-block: var(--sl-spacing-small);
      }
      .bar sl-select {
        width: 11rem;
      }
      .bar {
        margin-bottom: var(--sl-spacing-small);
      }
      .bar .count {
        white-space: nowrap;
        min-width: 6rem;
        text-align: right;
      }
      .bar .count sl-skeleton {
        width: 6rem;
      }
      .file-format,
      .file-history {
        min-width: 0;
      }
      .file-format > summary,
      .file-history > summary {
        cursor: pointer;
        min-height: var(--target);
        align-content: center;
        font-weight: 600;
      }
      sl-dialog[data-rule-editor] {
        --width: 42rem;
      }
      sl-dialog .line {
        align-items: baseline;
      }
      sl-dialog sl-select {
        min-width: 0;
      }
      .fields pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      tool-directory-list[label='Tools seen'] {
        --console-columns: minmax(0, 2fr) minmax(0, 1.2fr) minmax(0, 1.6fr)
          minmax(0, 1.5fr) minmax(0, 1.2fr) 5rem 4rem;
      }
      @media (max-width: 767px) {
        nav {
          gap: 0 var(--sl-spacing-medium);
        }
        .bar sl-select {
          width: 100%;
        }
        .bar .count {
          margin-inline-start: auto;
        }
        .crumb {
          margin-block-end: calc(-1 * var(--sl-spacing-medium));
        }
      }
    `,
  ];
  @property({ attribute: false }) session!: ConsoleSession;
  @property() address = location.href;
  @property() panel!: Panel;
  @state() private builtin = false;
  @state() capabilities?: CapabilitySet;
  @state() error = '';
  @state() message = '';
  @state() pending = '';
  @state() private reviewing = false;
  @state() private guidanceReady = false;
  @state() filters: Record<string, string> = {};
  private list?: Directory<Route>;
  private reveal = false;
  private timer?: number;
  private stop?: () => void;
  private lifetime = new AbortController();
  files = new PolicyFiles(this);

  get fullFile(): boolean {
    return (
      this.panel === 'files' &&
      new URL(this.address).searchParams.get('view') === 'full'
    );
  }
  get manage(): boolean {
    return this.can('manage_policies');
  }
  can(permission: string): boolean {
    return hasPermission(this.session.permissions, permission);
  }
  get signal(): AbortSignal {
    return this.lifetime.signal;
  }
  get dirty(): boolean {
    return this.files.dirty;
  }
  private reset(): void {
    this.lifetime.abort();
    this.stop?.();
    this.list?.pager.disconnect();
    this.list = undefined;
    this.files.disconnect();
    clearTimeout(this.timer);
    this.reveal = false;
    this.filters = {};
    this.capabilities = undefined;
    this.builtin = false;
    this.error = this.message = this.pending = '';
    this.reviewing = this.guidanceReady = false;
  }
  disconnectedCallback(): void {
    this.reset();
    super.disconnectedCallback();
  }
  protected willUpdate(changes: PropertyValues<this>): void {
    if (
      !changes.has('address') &&
      !changes.has('session') &&
      !changes.has('panel')
    )
      return;
    this.reset();
    if (
      !this.session?.enabled ||
      this.session.cache.disposed ||
      !this.can('view_policies')
    )
      return;
    this.lifetime = new AbortController();
    this.files = new PolicyFiles(this);
    const signal = this.signal;
    this.stop = this.session.cache.onDispose(() => {
      this.reset();
      this.requestUpdate();
    });
    const p = new URL(this.address).searchParams;
    document.title = pageTitle(
      this.fullFile ? 'Current policy file' : panels[this.panel][0]
    );
    const seen = this.panel === 'tools-seen';
    const focus = p.get('item') || '';
    const state = p.get('state') || p.get('decision') || '';
    this.filters = {
      q: p.get('q') || p.get('search') || '',
      state: seen && !decisions.some(([k]) => k === state) ? '' : state,
      sort:
        p.get('sort') ||
        (seen ? '-last' : this.panel === 'files' ? '-name' : 'name'),
      item: focus,
    };
    if (this.panel === 'access-rules') {
      this.filters.resource_type = p.get('resource_type') || '';
      this.filters.resource_id = p.get('resource_id') || '';
    }
    if (seen) {
      this.reveal = !!focus;
      this.filters.server = p.get('server') || '';
      this.filters.tool = p.get('tool') || '';
      this.loadList();
    } else if (
      this.panel === 'files' ||
      this.panel === 'sensitive-data' ||
      this.panel === 'defaults'
    ) {
      this.files.start();
    }
    void getFeatures()
      .then(async (response) => {
        const capabilities = capabilitiesOf(response.features);
        if (signal.aborted) return;
        if (this.panel === 'access-rules' && capabilities.has('abac_rules'))
          await import('./hierarchy/access-rules-panel');
        if (!signal.aborted) {
          this.capabilities = capabilities;
          this.builtin = response.features.preloop_agent === true;
        }
      })
      .catch(() => {
        if (!signal.aborted) this.capabilities = new Set();
      });
  }
  /** Open Detector settings with a new classifier to fill in. */
  async openConsoleForm({ id, signal }: FormRequest): Promise<void> {
    if (id !== 'classifier.add' || this.panel !== 'sensitive-data') return;
    await this.updateComplete;
    if (!signal.aborted && this.manage) await this.files.addClassifier(signal);
  }
  private loadList(): void {
    if (this.panel === 'access-rules') {
      this.renderRoot
        .querySelector<AccessRulesPanel>('access-rules-panel')
        ?.loadList();
      return;
    }
    if (this.panel !== 'tools-seen') {
      this.files.loadList();
      return;
    }
    this.list?.pager.disconnect();
    this.list = new Directory<Route>(
      this,
      this.session,
      registry,
      this.filters
    );
  }
  updateFilter(key = '', value = ''): void {
    clearTimeout(this.timer);
    const url = new URL(location.href);
    const filters = { ...this.filters };
    for (const name of ['decision', 'search']) url.searchParams.delete(name);
    for (const name of Object.keys(filters)) {
      if (!key || name === 'item') filters[name] = '';
      if (name === key) filters[name] = value;
      if (filters[name]) url.searchParams.set(name, filters[name]);
      else url.searchParams.delete(name);
    }
    if (!key)
      filters.sort =
        this.panel === 'tools-seen'
          ? '-last'
          : this.panel === 'files'
            ? '-name'
            : 'name';
    history.replaceState(history.state, '', url);
    this.filters = filters;
    if (key === 'q') this.timer = window.setTimeout(() => this.loadList(), 180);
    else this.loadList();
  }
  href(id: string): string {
    const url = new URL(location.href);
    url.searchParams.set('item', id);
    return url.pathname + url.search + url.hash;
  }
  directory<T extends { id: string }>(
    list: Directory<T>,
    label: string,
    columns: ConsoleColumn[],
    choices: string[][],
    present: (row: T) => ConsoleRow,
    empty: unknown
  ): unknown {
    const p = list.pager;
    const filtered = Object.entries(this.filters).some(
      ([k, v]) => k !== 'sort' && v
    );
    const clear = html`<sl-button
      size="small"
      @click=${() => this.updateFilter()}
      >Clear filters</sl-button
    >`;
    return html`<section aria-label=${label}>
      <div class="bar page-bar">
        <sl-input
          clearable
          size="small"
          placeholder=${'Search ' + label.toLowerCase()}
          aria-label=${'Search ' + label.toLowerCase()}
          .value=${this.filters.q || ''}
          @sl-input=${(e: Event) => this.updateFilter('q', (e.target as HTMLInputElement).value)}
        ></sl-input>
        ${filter(this.panel === 'sensitive-data' ? 'All traffic' : 'All states', this.filters.state || '', choices, (v) => this.updateFilter('state', v))}
        ${this.panel === 'governance' || this.panel === 'defaults' ? nothing : pinControl(this.panel, { ...this.filters, q: undefined, item: undefined })}
        ${filtered && p.rows.length ? clear : nothing}
        <span class="count" role="status" data-skeleton-count
          >${!p.count ? html`<sl-skeleton effect="none"></sl-skeleton>` : p.count.total ? `${p.count.matched.toLocaleString()} of ${p.count.total.toLocaleString()} rows` : nothing}</span
        >
      </div>
      ${list.render(label, columns, present, (v) => this.updateFilter('sort', v), filtered ? html`No matching rows. ${clear}` : empty)}
    </section>`;
  }
  /** Keep the status in the open dialog's accessible footer until it closes. */
  private policyProgress(): void {
    const dialog = this.renderRoot.querySelector('sl-dialog[data-rule-editor]');
    const status = this.renderRoot.querySelector<HTMLElement>(
      '[data-policy-progress]'
    );
    if (!this.files.busy) {
      status?.remove();
      return;
    }
    const parent = dialog ?? this.renderRoot.querySelector('.page-top');
    if (!parent || status?.parentElement === parent) return;
    status?.remove();
    const progress = document.createElement('div');
    progress.dataset.policyProgress = '';
    progress.setAttribute('role', 'status');
    if (dialog) progress.slot = 'footer';
    progress.textContent = dialog
      ? 'Checking the policy revision and processing changes…'
      : 'Checking the active version…';
    const indicator = document.createElement('progress');
    indicator.setAttribute('aria-hidden', 'true');
    progress.prepend(indicator);
    parent.append(progress);
  }

  protected updated(changes: PropertyValues<this>): void {
    this.policyProgress();
    if (changes.has('panel') || changes.has('address')) focusRulesPage(this);
    if (!this.reveal || !this.list?.pager.ready) return;
    const id = this.filters.item;
    const list = this.renderRoot.querySelector<ToolDirectoryList>(
      'tool-directory-list'
    );
    if (!list || !id) return;
    this.reveal = false;
    void list.updateComplete.then(() => {
      if (!list.isConnected || id !== this.filters.item) return;
      const button = list.shadowRoot?.querySelector<HTMLButtonElement>(
        'tr[data-id="' + CSS.escape(id) + '"] .action button'
      );
      if (button?.getAttribute('aria-expanded') === 'false') button.click();
      button?.focus();
    });
  }
  warmModels(): () => void {
    const session = this.session;
    const filters = { group: 'false' };
    const range = 'last-30',
      sort = 'name';
    return warmOnIntent({
      cache: session.cache,
      allowed: () => this.session === session && this.can('view_ai_models'),
      load: () => import('./model-providers'),
      query: { resource: 'models', filters, range, sort, cursor: null },
      summary: (signal) =>
        modelSource(filters, range, sort).page(null, CONSOLE_PAGE_SIZE, signal),
    });
  }
  warmTools(server = ''): () => void {
    const session = this.session;
    const filters: Record<string, string> = server
      ? { server_id: server }
      : {
          query: '',
          status: '',
          state: '',
          mode: '',
          coverage: '',
          hint: '',
          workflow: '',
          server_id: '',
          sort: 'name',
        };
    const query = new URLSearchParams({ limit: '50' });
    if (server) query.set('server_id', server);
    return warmOnIntent({
      cache: session.cache,
      allowed: () =>
        this.session === session &&
        this.can('view_tools') &&
        this.can('view_mcp_servers'),
      load: () => import('../../components/server-inventory'),
      query: { resource: inventory, filters, cursor: null },
      summary: (signal) => request(inventory + '?' + query, { signal }),
    });
  }
  private async reviewNext(): Promise<void> {
    if (this.reviewing || this.pending) return;
    const signal = this.signal;
    this.reviewing = true;
    this.error = this.message = '';
    try {
      const page = await request<{ items: Route[] }>(
        registry + '?state=pending&sort=first&limit=1',
        { signal }
      );
      if (signal.aborted) return;
      if (!page.items.length) {
        this.message = 'No pending routes.';
        this.session.cache.invalidate(registry, registry + '.count');
        await this.list?.pager.refresh();
        return;
      }
      const row = page.items[0];
      const url = new URL(location.href);
      for (const key of [...Object.keys(this.filters), 'search', 'decision'])
        url.searchParams.delete(key);
      url.searchParams.set('item', row.id);
      const { Router } = await import('../../router');
      if (!signal.aborted) Router.go(url.pathname + url.search + url.hash);
    } catch {
      if (!signal.aborted)
        this.error = 'Could not load the next route. Try again.';
    } finally {
      if (!signal.aborted) this.reviewing = false;
    }
  }
  private async decide(
    row: Route,
    state: 'approved' | 'denied'
  ): Promise<void> {
    const signal = this.signal;
    const approve = state === 'approved';
    const server = row.server_name || row.server_label;
    if (!this.manage || this.pending || !server || !row.revision) return;
    if (
      !(await confirmDialog({
        title: approve ? 'Approve this route?' : 'Deny this route?',
        message: `What this allows · ${row.tool_name} on ${server} ${approve ? 'can pass the route check. Other rules can still hold or refuse each call.' : 'will be refused at the route check, including future calls.'}`,
        detail: `${row.tool_source} · ${row.mcp_server_id || server}. ${row.approval_request_id ? 'This also settles the linked pending request. ' : ''}Extension approvals are separate.`,
        confirmLabel: approve ? 'Approve' : 'Deny',
        variant: approve ? 'primary' : 'danger',
      }))
    )
      return;
    if (signal.aborted || this.pending) return;
    const cache = this.session.cache;
    this.pending = row.id;
    this.error = this.message = '';
    try {
      const saved = await request<Route>(
        '/tools/registry/' + encodeURIComponent(row.id) + '/decision',
        {
          method: 'POST',
          body: JSON.stringify({ state, expected_revision: row.revision }),
        }
      );
      if (signal.aborted) return;
      if (saved.state !== state || saved.id !== row.id) throw Error();
      this.message = `${row.tool_name} on ${server} · ${approve ? 'Approved' : 'Denied'}. Other checks still apply.`;
    } catch (error) {
      if (signal.aborted) return;
      this.error =
        error instanceof DirectoryError && error.status === 409
          ? 'This route changed. Review it again.'
          : error instanceof DirectoryError && error.status === 403
            ? 'You cannot decide this request with this sign-in.'
            : 'Could not verify the decision. Check the refreshed route before retrying.';
    } finally {
      cache.invalidate(registry, registry + '.count', 'home', 'inbox');
      if (!signal.aborted) {
        await this.list?.pager.refresh();
        if (!signal.aborted) this.pending = '';
      }
    }
  }
  private route(row: Route): ConsoleRow {
    const server = row.server_name || row.server_label;
    const busy = this.pending === row.id;
    const state = row.state;
    const available =
      !!server && (!row.mcp_server_id || !!row.server_name) && !!row.revision;
    const params = new URLSearchParams({
      tool: row.tool_name,
      source: row.tool_source,
    });
    if (row.mcp_server_id) params.set('server', row.mcp_server_id);
    if (row.approval_request_id)
      params.set('from_approval', row.approval_request_id);
    const decision = (value: 'approved' | 'denied') =>
      html`<sl-button
        size="small"
        ?disabled=${!!this.pending || state === value || !available}
        @click=${() => this.decide(row, value)}
        >${value === 'approved' ? 'Approve' : 'Deny'}</sl-button
      >`;
    const warm = row.mcp_server_id
      ? this.warmTools(row.mcp_server_id)
      : undefined;
    return {
      id: row.id,
      name: row.tool_name,
      href: this.href(row.id),
      busy,
      warm,
      annotation:
        row.coverage === 'no_rules'
          ? statusBadge('No rule', 'warning')
          : nothing,
      facts: [
        busy
          ? statusBadge('Saving…')
          : statusBadge(
              state === 'approved'
                ? 'Approved'
                : state === 'denied'
                  ? 'Denied'
                  : 'Pending',
              state === 'approved'
                ? 'success'
                : state === 'denied'
                  ? 'danger'
                  : 'warning'
            ),
        server || 'Server removed',
        row.first_seen_agent_name || 'Unknown observer',
        when(row.last_seen_at),
        row.seen_count.toLocaleString(),
      ],
      actions: html`<section>
        <div class="full">
          ${row.tool_source} · ${server || 'Server removed'}
          ${row.mcp_server_id} · First seen ${when(row.first_seen_at)}
          ${row.first_seen_agent_id || nothing}
        </div>
        <div class="full">
          ${row.coverage === 'with_rules' ? 'Rules apply.' : row.coverage === 'no_rules' ? 'No tool rule covers this route.' : row.coverage === 'disabled' ? 'This tool is disabled.' : 'Rule coverage · Cannot tell yet'}
        </div>
        ${row.decided_at ? html`<div class="full">Decided ${when(row.decided_at)} · ${row.decided_by_user_id || 'Unknown reviewer'}</div>` : nothing}
        <div class="full">
          ${available ? 'Route approval leaves the usual call checks in force. It is separate from extension approval.' : 'Cannot verify this server. Decisions are unavailable.'}
        </div>
        ${this.manage ? decision('approved') : nothing}
        ${row.mcp_server_id && this.can('view_tools') && this.can('view_mcp_servers') ? html`<a @focus=${warm} @pointerenter=${warm} href=${'/console/tools?server=' + row.mcp_server_id}>Server</a>` : nothing}
        ${row.first_seen_agent_id && this.can('view_agents') ? html`<a href=${'/console/agents/' + row.first_seen_agent_id}>Agent</a>` : nothing}
        ${row.approval_request_id && this.can('view_approvals') ? html`<a href=${'/console/approvals/' + row.approval_request_id}>Request</a>` : nothing}
        ${canReviewToolRule(this.session.permissions) ? html`<a href=${'/console/rules/edit?' + params}>Create a rule from this call</a>` : row.approval_request_id && this.can('view_approvals') && this.can('decide_approvals') ? html`<a href=${'/console/rules/edit?from_approval=' + encodeURIComponent(row.approval_request_id)}>Propose a rule from this call</a>` : nothing}
        ${this.manage ? decision('denied') : nothing}
      </section>`,
    };
  }
  private get primaryReady(): boolean {
    if (
      this.signal.aborted ||
      this.reviewing ||
      this.pending ||
      this.files.busy
    )
      return false;
    if (this.panel === 'tools-seen') {
      const pager = this.list?.pager;
      const count = this.list?.totals;
      return (
        !!pager?.ready &&
        !pager.pageFailed &&
        !pager.countFailed &&
        (count?.pending ?? 0) > 0
      );
    }
    if (!this.manage) return false;
    switch (this.panel) {
      case 'governance':
        return this.guidanceReady;
      case 'access-rules':
        return !!this.capabilities?.has('abac_rules');
      case 'defaults':
        return this.files.canReviewDefaults;
      case 'files':
        return this.files.canReviewFile;
      case 'sensitive-data':
        return true;
    }
  }
  private primary(): void {
    if (!this.primaryReady) return;
    if (this.panel === 'tools-seen') void this.reviewNext();
    else if (this.panel === 'governance')
      void this.renderRoot
        .querySelector<GovernancePolicyPanel>('governance-policy-panel')
        ?.saveGuidance();
    else if (this.panel === 'access-rules')
      this.renderRoot
        .querySelector<AccessRulesPanel>('access-rules-panel')
        ?.add();
    else this.files.primary();
  }
  private more(): unknown {
    const p = this.panel;
    const actions =
      p === 'sensitive-data' || p === 'files'
        ? this.files.more()
        : p === 'tools-seen'
          ? html`<sl-menu-item @click=${() => this.list?.pager.refresh()}
              >Refresh</sl-menu-item
            >`
          : nothing;
    return rulesMore(
      this.session.permissions,
      this.capabilities,
      this.builtin,
      actions
    );
  }
  render(): unknown {
    if (
      !this.session?.enabled ||
      this.session.cache.disposed ||
      (this.signal.aborted && this.can('view_policies'))
    )
      return nothing;
    const p = this.panel;
    const [title, description, action] = panels[p];
    const access = p === 'access-rules';
    const plugin = access
      ? 'abac_rules'
      : p === 'governance'
        ? 'governance_review'
        : null;
    const permitted = this.can('view_policies');
    if (!permitted)
      return html`<p role="alert">
        You cannot open ${title} here. An account admin can review your access.
        <a href="/console">Home</a>
      </p>`;
    if (plugin && this.capabilities && !this.capabilities.has(plugin)) {
      return html`<p role="status">
          ${title} is unavailable here.
          <a href="/console/rules">Return to Rules</a>
        </p>
        <rule-directory
          .session=${this.session}
          .address=${location.origin + '/console/rules'}
        ></rule-directory>`;
    }
    if (this.fullFile)
      return html`<main class="page">${this.files.render()}</main>`;
    const active = p === 'files' || p === 'sensitive-data' ? title : 'Rules';
    const waiting = plugin && !this.capabilities;
    return html`<main class="page">
      <div class="page-top">
        ${active === 'Rules' ? pageCrumb([{ label: 'Rules', href: '/console/rules' }], title) : nothing}
        <header class="page-head">
          <div>
            <h1 tabindex="-1">${title}</h1>
            <div class="page-state">${description}</div>
          </div>
          <div class="page-actions">
            ${this.more()}
            ${this.manage || p === 'tools-seen' ? html`<sl-button size="small" variant="primary" ?disabled=${!this.primaryReady} @click=${this.primary}>${this.reviewing ? 'Checking…' : action}</sl-button>` : nothing}
          </div>
        </header>
        ${active === 'Rules' ? nothing : rulesTabs(active, this.session.permissions)}
      </div>
      ${!this.manage ? html`<div class="note">You cannot ${p === 'tools-seen' ? 'decide a route' : p === 'defaults' ? 'change rule defaults' : p === 'files' ? 'apply a policy file' : p === 'governance' ? 'save guidance' : access ? 'add an access rule' : 'add a data rule'} here. An account admin can review your access.</div>` : nothing}
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${this.message ? html`<p role="status">${this.message}</p>` : nothing}
      ${
        waiting
          ? this.skeleton()
          : access
            ? keyed(
                this.signal,
                html`<access-rules-panel
                  directory
                  .panelHost=${this}
                  .capabilities=${this.capabilities}
                  @capability-off=${() => (this.capabilities = new Set())}
                ></access-rules-panel>`
              )
            : p === 'governance'
              ? keyed(
                  this.signal,
                  html`<governance-policy-panel
                    @guidance-ready=${(event: CustomEvent<boolean>) => {
                      this.guidanceReady = event.detail;
                    }}
                    .warmModels=${this.warmModels()}
                    .session=${this.session}
                    .canManage=${this.manage}
                    .canManageAccount=${this.can('manage_account')}
                    @capability-off=${() => (this.capabilities = new Set())}
                  ></governance-policy-panel>`
                )
              : p === 'tools-seen' && this.list
                ? this.directory(
                    this.list,
                    title,
                    routes,
                    decisions,
                    (r) => this.route(r),
                    html`A tool appears here when it is first observed.
                    ${this.can('view_tools') ? html`<a href="/console/tools">Open Tools</a>` : nothing}`
                  )
                : this.files.render()
      }
    </main>`;
  }
  skeleton(): unknown {
    return html`<div
      class="surface fields"
      aria-busy="true"
      data-skeleton-facts
    >
      ${Array.from({ length: 5 }, () => html`<sl-skeleton data-skeleton-row effect="none" aria-hidden="true"></sl-skeleton>`)}
    </div>`;
  }
}
