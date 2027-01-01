import { serverLogo } from '../utils/server-logos';
import { presetStyles } from './read-only-preset';
import { unreachableSentence } from '../utils/server-contact';
import type { ConsoleColumn } from './console-windowed-list';
import { sortChoices } from './page-filters';
import './server-audience';
import type { Audience } from './server-audience';
import './page-filters';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import { pageCrumb } from './page-crumb';
import { disclose } from '../console-motion';
import { canConfigureTool, canReviewToolRule } from '../utils/rule-authority';
import {
  serviceQuery,
  anyOf,
  inventoryFilters,
  serverColumns as columns,
  toolColumns,
  serverTabs,
  serverToolColumns,
} from './tools-route';
import {
  kindWords,
  outcomeFilter,
  type OutcomeTotals,
  type SavedOutcome,
} from './tool-outcomes';
import type { EffectiveAccessPreview } from './effective-access-preview';
import { pinControl } from './pin-view';
import { anyOfLine, withoutValue, type AnyOfGroup } from './any-of-filters';
import { returnToSetup } from './connection-setup-page';
import { backToPlan } from '../utils/plan-return';
import { html, css, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import {
  deleteMCPServer,
  getApprovalWorkflows,
  getMCPServer,
  getMcpServerCatalogEntry,
  scanMCPServer,
} from '../api';
import { type ConsoleSession, isHistoryTraversal } from '../console-session';
import { hasPermission } from '../permissions';
import { Router } from '../router';
import { pageTitle } from '../utils/page-title';
import { getConsoleAuthIdentity } from '../utils/console-auth-identity';
import {
  discoveryDiagnostic,
  watchPendingSignIns,
  verifySignInViewer,
  temporarySignInFailure,
  knownState,
  memberConnection,
  registerClientAgain,
  signInFailure,
} from '../utils/mcp-sign-in';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import {
  pendingRuleSuggestions,
  clearRuleSuggestions,
} from '../utils/pending-rule-suggestions';
import { runnerEditor, runnerScanMessage, runnerSetup } from './runner-server';
import { confirmDialog } from './confirm-dialog';
import { changeServerStatus } from './mcp-server-form';
import type { ConnectServer } from './connect-server';
import {
  ruleReviewAvailable,
  ServerRuleReview,
  type PresetDiscovery,
} from './plan-rule-review';
import { invalidateRules } from './rule-matches';
import { type ConsoleRow, type ListAnchor } from './console-windowed-list';
import {
  Directory,
  filter,
  focusTitle,
  hasOwnerSignInAccess,
  inventory,
  invalidateTools,
  request,
  selections,
  tabs,
  toolsStyles,
  withMemberStates,
  type ToolDirectoryList,
  type ServerSummary,
  type ToolRoute,
  primeDirectory,
} from './tool-directory';
import { type MCPServer } from './mcp-server-card';
import { type Tool } from './tool-card';
import type { McpDefault } from '../types';
import { statusBadge, type StatusTone } from '../utils/status-badge';
import './connect-server';
import './connection-note';
import './code-protection-preview';
import './ask-for-server';
import './server-asks';
import { forgetServerRequest } from '../utils/server-requests';
import './upstream-connections';
import './tool-outcomes';
import './tool-list-item';

const root = '/console/tools';
const serverHref = (id: string): string =>
  root + '?server=' + encodeURIComponent(id);
const ruleHref = (id: string, name?: string): string =>
  '/console/rules/edit?' +
  new URLSearchParams(
    name ? { server: id, source: id, tool: name } : { server: id }
  );
const stamp = (time: string | null): unknown =>
  time
    ? html`<time title=${formatLocalDateTime(time)} datetime=${time}
        >${formatRelativeTime(time)}</time
      >`
    : 'Never';
function signInIssue(row: ServerSummary): string | undefined {
  if (
    row.status === 'error' &&
    row.auth_type === 'oauth' &&
    row.shared === false
  )
    return discoveryDiagnostic(row.sign_in_issue);
}
function serverState(row: ServerSummary): string {
  if (row.status === 'disabled') return 'Disabled';
  if (row.status === 'error')
    return signInIssue(row) ? 'Sign-in needed' : 'Scan failed';
  if (row.status !== 'active') return 'Unknown';
  if (row.transport === 'runner')
    return (row.runner_online ? 'Online' : 'Offline') + ' · ' + row.runner_name;
  if (row.unreachable) return 'Unreachable';
  if (!row.last_scan_at) return 'Unverified';
  return row.connection_mode === 'per_member' ? 'Active' : 'Connected';
}
const signin = (row: ServerSummary): string =>
  row.transport === 'runner'
    ? row.runner_shared
      ? 'Runner · Whole account'
      : 'Runner · Private'
    : row.connection_mode === 'per_member'
      ? 'Personal'
      : row.auth_type === 'none'
        ? 'None'
        : 'Shared';
const states = [
  ['active', 'Active'],
  ['error', 'Needs attention'],
  ['disabled', 'Disabled'],
];
const coverage = [
  ['no_rules', 'No rule'],
  ['with_rules', 'With rules'],
  ['require_approval', 'Needs approval'],
  ['disabled', 'Disabled'],
  ['unknown', 'Unknown'],
];
const anchors = new WeakMap<object, Map<string, ListAnchor>>();

/** This element is mounted by the window only while the route is expanded. */
@customElement('inspect-tool')
export class InspectTool extends LitElement {
  static styles = [
    ...toolsStyles,
    css`
      sl-dialog {
        --width: 48rem;
      }
      @media (min-width: 768px) {
        sl-dialog::part(panel) {
          height: min(75dvh, 34rem);
        }
      }
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        font-size: var(--console-text-meta);
      }
    `,
  ];
  @property({ attribute: false }) session!: ConsoleSession;
  @property({ attribute: false }) tool!: ToolRoute;
  @property() version = 0;
  private get route(): string {
    return this.tool.id;
  }
  @property({ type: Boolean }) readonly = false;
  @state() private detail?: Tool & { input_schema: unknown };
  @state() private error = false;
  @state() private mcpDefault: McpDefault | null = null;
  private observer?: AbortController;
  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has('tool') || changed.has('version')) {
      if (changed.has('version') || changed.get('tool')?.id !== this.route)
        this.read();
    }
  }
  disconnectedCallback(): void {
    this.observer?.abort();
    super.disconnectedCallback();
  }
  private read(): void {
    this.observer?.abort();
    const observer = (this.observer = new AbortController());
    const read = this.session.cache.read(
      { resource: 'tool.detail', filters: { id: this.route } },
      (signal) =>
        request<Tool & { input_schema: unknown }>(
          inventory + '/' + this.route,
          { signal }
        ),
      observer.signal
    );
    if (hasPermission(this.session.permissions, 'view_policies')) {
      const policy = this.session.cache.read(
        { resource: 'tool.defaults' },
        (signal) =>
          request<{ mcp_default: McpDefault | null }>(
            '/account/governance-defaults',
            { signal }
          ),
        observer.signal
      );
      this.mcpDefault = policy.hit?.value.mcp_default ?? null;
      void policy.refresh.then(
        (result) => {
          if (!observer.signal.aborted) this.mcpDefault = result.mcp_default;
        },
        () => {
          if (!observer.signal.aborted) this.mcpDefault = null;
        }
      );
    }
    this.detail = read.hit?.value;
    this.error = false;
    void read.refresh.then(
      (detail) => {
        if (!observer.signal.aborted) this.detail = detail;
      },
      () => {
        if (!observer.signal.aborted) this.error = true;
      }
    );
  }
  render(): unknown {
    const detail = this.detail;
    return html`<sl-dialog
      open
      label=${this.tool.name}
      @sl-after-hide=${(e: Event) => {
        if (e.target !== e.currentTarget) return;
        const button =
          this.closest('tr')?.querySelector<HTMLButtonElement>(
            '.action button'
          );
        button?.click();
        button?.focus({ preventScroll: true });
      }}
    >
      <div class="fields">
        <small
          >${this.tool.source_name} · Upstream name ·
          ${this.tool.upstream_name}</small
        >
        ${this.error ? html`<p role="alert">Could not load these checks. <sl-button size="small" @click=${this.read}>Retry</sl-button></p>` : nothing}
        ${
          detail
            ? html`${
                  detail.inspection_profile && !this.tool.shared && !this.error
                    ? html` <p>
                          ${
                            detail.inspection_profile === 'unsupported'
                              ? 'Whole script only. Review or block every call unless you enable compatible inspection.'
                              : 'One decision covers the whole script. The provider runs it and controls each request.'
                          }
                        </p>
                        <code-protection-preview
                          .session=${this.session}
                          .toolId=${this.tool.source_id + '/' + this.tool.upstream_name}
                          .toolName=${this.tool.name}
                          .profile=${detail.inspection_profile}
                        ></code-protection-preview>`
                    : nothing
                }
                <tool-list-item
                  expanded
                  .mcpDefault=${this.mcpDefault}
                  .detailView=${true}
                  .readOnly=${this.readonly}
                  .tool=${{ ...detail, source: 'mcp', schema: detail.input_schema }}
                  @tool-updated=${() => {
                    this.session.cache.invalidate('tool.detail');
                    this.read();
                  }}
                  .accessRules=${detail.access_rules ?? []}
                  @toggle-expand=${(e: Event) => {
                    const item = e.currentTarget as HTMLElement & {
                      expanded: boolean;
                    };
                    item.expanded = !item.expanded;
                  }}
                >
                </tool-list-item>
                <details>
                  <summary>Arguments and schema</summary>
                  <pre>${JSON.stringify(detail.input_schema, null, 2)}</pre>
                </details>`
            : this.error
              ? nothing
              : html`<sl-skeleton effect="none"></sl-skeleton>`
        }
      </div>
      <footer slot="footer">
        <sl-button
          size="small"
          @click=${() => this.renderRoot.querySelector('sl-dialog')?.hide()}
          >Close</sl-button
        >
        ${!this.readonly && canReviewToolRule(this.session.permissions) ? html`<sl-button size="small" variant="primary" href=${ruleHref(this.tool.source_id, detail?.inspection_profile ? this.tool.source_id + '/' + this.tool.upstream_name : this.tool.name)}>${detail?.inspection_profile ? 'Protect this script tool' : 'Write a rule'}</sl-button>` : nothing}
      </footer>
    </sl-dialog>`;
  }
}

function toolRow(
  session: ConsoleSession,
  tool: ToolRoute,
  version: number,
  totals?: OutcomeTotals,
  cases?: CaseLink[]
): ConsoleRow {
  const write = canConfigureTool(session.permissions) && !tool.shared;
  const href =
    serverHref(tool.source_id) + '&mcp_q=' + encodeURIComponent(tool.name);
  return {
    id: tool.id,
    name: tool.name,
    href,
    annotation: html`<small title=${tool.description || nothing}
      >${[tool.kind && kindWords[tool.kind], tool.description].filter(Boolean).join(' · ')}</small
    >`,
    facts: [
      html`<tool-outcome
        .tool=${tool}
        .access=${tool.shared ? null : (totals?.rule_access ?? null)}
        ?rules=${hasPermission(session.permissions, 'view_policies')}
        ?test=${!tool.shared && totals?.can_manage === true}
      ></tool-outcome>`,
      cases
        ? recentToolCall(tool, cases)
        : html`<a href=${serverHref(tool.source_id)}>${tool.source_name}</a>`,
    ],
    actions: html`<inspect-tool
      .session=${session}
      .tool=${tool}
      .version=${version}
      .readonly=${!write}
    ></inspect-tool>`,
  };
}

/** Read the first page of Tools ahead of a likely visit. */
export async function warmTools(session: ConsoleSession): Promise<void> {
  if (
    hasPermission(session.permissions, 'view_tools') &&
    hasPermission(session.permissions, 'view_mcp_servers')
  ) {
    // The server list has no tool filters, and the cache key must match it.
    const { outcome, kind, ...filters } = inventoryFilters(
      new URLSearchParams(),
      ''
    );
    await primeDirectory(session.cache, inventory, {
      ...filters,
      audience: 'visible',
      server_id: '',
      sort: 'name',
    });
  }
}

@customElement('server-tool-rows')
export class ServerToolRows extends LitElement {
  static styles = toolsStyles;
  @property({ attribute: false }) session!: ConsoleSession;
  @property({ attribute: false }) filters: Record<string, string> = {};
  @property() version = 0;
  private list?: Directory<ToolRoute>;
  @state() private order = 'name';
  protected willUpdate(): void {
    const filters = {
      ...this.filters,
      tools: 'true',
      outcomes: 'true',
      sort: this.order,
    };
    const key = JSON.stringify([filters, this.version]);
    if (this.last === key) return;
    this.last = key;
    this.list?.pager.disconnect();
    this.list = new Directory(this, this.session, inventory, filters);
  }
  private last = '';
  disconnectedCallback(): void {
    this.list?.pager.disconnect();
    this.last = '';
    super.disconnectedCallback();
  }
  render(): unknown {
    return html`<div class="count" role="status">
        ${this.list?.totals ? this.list.totals.matched + ' of ' + this.list.totals.total + ' tools' : nothing}
      </div>
      ${this.list?.render(
        'Tools',
        toolColumns,
        (t) => toolRow(this.session, t, this.version, this.list?.totals),
        (order) => (this.order = order),
        'No matching tools.',
        true
      )}`;
  }
}

interface CaseLink {
  id: string;
  action: string;
  status: string;
  timestamp: string;
  resource_id: string;
  actor?: string;
}

/** What happened to a recorded call, from its stored status. */
export function callOutcome(call: { action: string; status: string }): string {
  if (
    call.action === 'policy_require_approval' ||
    call.status === 'pending_approval'
  )
    return 'Held';
  if (
    call.action === 'policy_deny' ||
    ['blocked', 'deny', 'denied', 'refused', 'declined'].includes(call.status)
  )
    return 'Refused';
  if (['success', 'succeeded', 'executed', 'allowed'].includes(call.status))
    return 'Allowed';
  return (
    { expired: 'Expired', cancelled: 'Cancelled' }[call.status] ?? 'Failed'
  );
}

function recentToolCall(tool: ToolRoute, cases: CaseLink[]): unknown {
  const match = cases.find(
    (c) => c.resource_id === tool.name || c.resource_id === tool.upstream_name
  );
  return match
    ? html`<a href=${'/console/audit?entry=' + match.id}
        >${stamp(match.timestamp)}</a
      >`
    : '—';
}

@customElement('server-inventory')
export class ServerInventory extends LitElement {
  @state() private audience: Audience = 'visible';
  static styles = [
    presetStyles,
    ...toolsStyles,
    css`
      @media (max-width: 767px) {
        .page {
          --console-narrow-sort: none;
        }
      }
      .scan-result {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
        overflow-wrap: anywhere;
      }
      .read-preset {
        min-height: 100%;
        display: flex;
        flex-direction: column;
        line-height: 1.55;
      }
      .read-preset summary {
        color: var(--console-link-color);
      }
      .read-preset ul {
        max-height: 10rem;
        overflow: auto;
        margin-block: var(--sl-spacing-x-small);
        padding-inline-start: var(--sl-spacing-large);
      }
      .access-actions {
        padding-top: var(--sl-spacing-medium);
        margin-top: auto;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-dialog sl-button {
          --sl-input-height-medium: var(--target);
        }
      }
    `,
  ];
  @property({ attribute: false }) session!: ConsoleSession;
  @property() address = '';
  @state() private form = false;
  @state() private editing?: MCPServer;
  @state() private resume = '';
  private resumeMode?: MCPServer['connection_mode'];
  @state() private message = '';
  @state() private scanned?: PresetDiscovery;
  @state() private review?: ServerRuleReview;
  @state() private applied = false;
  private reviewer: string | null = null;
  @state() private discovery?: MCPServer['connection_state'];
  @state() private selfState?: MCPServer['member_connection_state'];
  @state() private selfError?: string | null;
  private discoveryRead?: AbortController;
  private readonly signInCurrent = watchPendingSignIns(
    this,
    () => {
      const pager = (this.source ?? this.list)?.pager;
      // The targeted Connections panel owns the newer self read.
      return (
        this.panel !== 'connections' &&
        !!pager &&
        !pager.pageFailed &&
        pager.rows.some((row) => row.personal_state === 'connecting')
      );
    },
    async (signal) => {
      const pager = (this.source ?? this.list)?.pager;
      const generation = this.generation;
      if (!pager || pager.loading || this.form || this.pending) return;
      try {
        await verifySignInViewer(signal);
        if (
          !signal.aborted &&
          this.signInCurrent() &&
          generation === this.generation &&
          !this.form &&
          !this.pending &&
          !pager.loading
        )
          await pager.refresh();
      } catch (error) {
        if (
          !signal.aborted &&
          generation === this.generation &&
          !this.form &&
          !this.pending &&
          !temporarySignInFailure(error)
        ) {
          this.stop();
          this.signInDenied = true;
        }
      }
    },
    () => this.stop()
  );

  @state() private signInDenied = false;
  @state() private pending = '';
  @state() private cases?: CaseLink[];
  @state() private caseError = false;
  @state() private workflows?: string[][];
  @state() private advanced = false;
  @state() private generation = 0;
  private list?: Directory<ServerSummary>;
  private tools?: Directory<ToolRoute>;
  private source?: Directory<ServerSummary>;
  private filters: Record<string, string> = {};
  private server = '';
  private panel = '';
  private timer?: number;
  private anchorKey = '';
  private caseRequest?: AbortController;
  private launch?: AbortSignal;
  private editRequest = 0;
  private editingRead?: AbortController;
  private consumedAddress = '';
  private get row(): ServerSummary | undefined {
    return this.source?.pager.rows[0];
  }
  private can(permission: string): boolean {
    return hasPermission(this.session.permissions, permission);
  }
  private get selected(): boolean {
    return Object.values(this.filters).some(Boolean);
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.reviewer = getConsoleAuthIdentity();
    window.addEventListener('keydown', this.shortcut);
  }
  private shortcut = (event: KeyboardEvent): void => {
    const target = event.composedPath()[0] as HTMLElement;
    if (
      event.key === '/' &&
      !this.form &&
      !this.review &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.altKey &&
      !target.isContentEditable &&
      !['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)
    ) {
      event.preventDefault();
      this.renderRoot.querySelector('sl-input')?.focus();
    }
  };
  private stop(): void {
    this.clearReview();
    this.scanned = undefined;
    const anchor = this.renderRoot
      ?.querySelector<ToolDirectoryList>('tool-directory-list')
      ?.anchor();
    if (anchor && this.anchorKey && !this.session.cache.disposed) {
      const saved = anchors.get(this.session.cache) ?? new Map();
      if (saved.size >= 16) saved.delete(saved.keys().next().value!);
      saved.set(this.anchorKey, anchor);
      anchors.set(this.session.cache, saved);
    }
    this.list?.pager.disconnect();
    this.tools?.pager.disconnect();
    this.source?.pager.disconnect();
    this.list = undefined;
    this.tools = undefined;
    this.source = undefined;
    this.caseRequest?.abort();
    this.testing = undefined;
    this.discoveryRead?.abort();
    this.editingRead?.abort();
    this.selfError = this.discovery = this.selfState = undefined;
    window.clearTimeout(this.timer);
  }
  disconnectedCallback(): void {
    this.stop();
    window.removeEventListener('keydown', this.shortcut);
    super.disconnectedCallback();
  }
  protected willUpdate(changed: PropertyValues<this>): void {
    if (!changed.has('address') && !changed.has('session')) return;
    if (this.session.cache.disposed) return;
    if (changed.has('session')) this.signInDenied = false;
    if (this.signInDenied) return;
    const url = new URL(this.address || location.href, location.href);
    // The shell can deliver the cleaned address after the initial render.
    // Keep the receipt and recovery controls until an actual navigation.
    if (!changed.has('session') && url.href === this.consumedAddress) return;
    this.consumedAddress = '';
    const params = url.searchParams;
    this.editRequest++;
    this.form = false;
    this.launch = undefined;
    this.editing = undefined;
    this.resume = '';
    this.message = '';
    this.recovery = this.apiKeyUrl = '';
    this.editWithKey = false;
    const hash = new URLSearchParams(url.hash.slice(1));
    const personal = params.get('connect');
    this.server = personal || params.get('server') || '';
    this.panel = personal ? 'connections' : params.get('section') || 'tools';
    this.filters = inventoryFilters(params, url.hash);
    this.advanced = !!(
      this.filters.workflow ||
      this.filters.status ||
      this.filters.hint
    );
    const result = hash.get('setup_mcp');
    const outcome = personal && params.get('result');
    if (result || outcome) {
      invalidateTools(this.session.cache);
      const pending = pendingRuleSuggestions();
      clearRuleSuggestions();
      const id = hash.get('server');
      if (outcome) {
        // A dedicated service authorization has the same return as a member.
        if (outcome === 'connected' || outcome === 'failed')
          this.message =
            'Provider sign-in returned. Check your connection or the service assignment.';
        // The wizard verifies the provider on return, even after URL cleanup.
        if (!window.opener) params.delete('result');
      } else if (result === 'success' || result === 'discovery') {
        this.message =
          result === 'discovery'
            ? 'Discovery connection saved. Check your own provider sign-in separately.'
            : 'Provider sign-in completed. Check the last scan before making a call.';
        if (
          pending &&
          !params.has('connect') &&
          !params.has('result') &&
          !params.has('assign') &&
          hash.getAll('setup_mcp').length === 1 &&
          hash.getAll('server').length <= 1 &&
          params.getAll('server').length <= 1 &&
          serviceQuery(pending) &&
          (!id || id === pending) &&
          (!this.server || this.server === pending) &&
          this.can('view_mcp_servers')
        ) {
          this.resumeMode = result === 'discovery' ? 'per_member' : 'shared';
          this.resume = pending;
          this.form = true;
        }
      } else if (result === 'error') {
        this.message =
          'Provider sign-in did not finish. ' + signInFailure(hash);
        const recovery = id || pending;
        if (recovery && serviceQuery(recovery)) {
          this.recovery = recovery;
          if (
            hash.get('api_key') === '1' &&
            this.can('view_tools') &&
            this.can('view_mcp_servers') &&
            this.can('edit_mcp_servers')
          ) {
            const generation = this.editRequest;
            void getMcpServerCatalogEntry(recovery)
              .then((entry) => {
                if (
                  generation === this.editRequest &&
                  entry?.bearer_auth_note &&
                  !this.session.cache.disposed
                )
                  this.apiKeyUrl = entry.url;
              })
              .catch(() => undefined);
          }
        }
      }
      if (result) {
        for (const key of ['setup_mcp', 'server', 'api_key', 'stage', 'reason'])
          hash.delete(key);
        url.hash = hash.toString();
      }
      this.consumedAddress = url.href;
      history.replaceState(history.state, '', url);
    } else if (
      ['connect', 'ask'].includes(params.get('dialog') || '') ||
      params.has('add_server')
    ) {
      void this.openForm();
    }
    this.reload(params);
  }
  protected updated(): void {
    if (this.isConnected) document.title = pageTitle(this.row?.name || 'Tools');
  }
  private listFilters: Record<string, string> = {};
  private recovery = '';
  @state() private apiKeyUrl = '';
  private editWithKey = false;

  private recoveryActions(): unknown {
    if (!this.recovery) return nothing;
    const row = (this.source ?? this.list)?.pager.rows.find(
      (item) => item.id === this.recovery
    );
    return html`<a href=${serverHref(this.recovery)}>Open server</a> ${
        row?.connection_mode === 'per_member' &&
        !row.shared &&
        row.status !== 'disabled'
          ? html`<a href=${serverHref(this.recovery) + '&section=connections'}
              >Check your connection</a
            >`
          : nothing
      }
      ${
        this.apiKeyUrl &&
        row?.auth_type === 'oauth' &&
        row.status !== 'disabled' &&
        this.canChange(row, 'edit_mcp_servers')
          ? html`<sl-button size="small" @click=${() => this.edit(row, true)}
              >Change server authentication to a bearer token</sl-button
            >`
          : nothing
      }`;
  }

  private reload(params = new URLSearchParams(location.search)): void {
    this.stop();
    this.cases = undefined;
    this.caseError = false;
    if (
      !this.can('view_tools') ||
      !this.can('view_mcp_servers') ||
      this.session.cache.disposed
    )
      return;
    const many = this.many(params);
    const single =
      this.server || (many.mcp_server ? '' : params.get('mcp_server') || '');
    // Repeated values filter tools, as the old page did, so open the tool list.
    const tools =
      !!this.server ||
      params.get('scope') === 'all' ||
      Object.keys(many).length > 0;
    this.loadNames(many);
    const sort = params.get('mcp_sort') || (this.server ? 'kind' : 'name');
    // Old bookmarks may still sort tools by their rule state.
    const allowed = tools
      ? [...toolColumns.map((c) => c.sort), 'kind', 'coverage']
      : columns.map((c) => c.sort);
    const { outcome, kind, ...shared } = this.filters;
    const filters: Record<string, string> = {
      ...shared,
      ...(tools ? { outcome, kind } : {}),
      ...(!this.server && !single ? { audience: this.audience } : {}),
      server_id: single,
      sort: allowed.includes(sort.replace(/^-/, '')) ? sort : 'name',
    };
    this.listFilters = filters;
    this.anchorKey = JSON.stringify([tools, filters]);
    if (this.server) {
      this.source = new Directory(this, this.session, inventory, {
        server_id: this.server,
      });
      if (this.can('view_audit_logs')) this.loadCases();
      if (this.panel === 'connections') void this.readDiscovery();
    }
    if (tools) {
      if (this.panel !== 'connections')
        this.tools = new Directory(this, this.session, inventory, {
          ...filters,
          tools: 'true',
          outcomes: 'true',
          ...(this.panel === 'rules' ? { coverage: 'with_rules' } : {}),
        });
    } else this.list = new Directory(this, this.session, inventory, filters);
    if (isHistoryTraversal()) {
      const anchor = anchors.get(this.session.cache)?.get(this.anchorKey);
      if (anchor)
        void this.updateComplete.then(() =>
          this.renderRoot
            .querySelector<ToolDirectoryList>('tool-directory-list')
            ?.restore(anchor)
        );
    }
  }
  /** Only the open connection detail needs the account's OAuth state. */
  private async readDiscovery(): Promise<void> {
    this.discoveryRead?.abort();
    const { signal } = (this.discoveryRead = new AbortController());
    this.discovery = undefined;
    const id = this.server;
    try {
      const row = await request<MCPServer>(
        '/mcp-servers/' + encodeURIComponent(id),
        {
          signal,
          cache: 'no-store',
        }
      );
      if (signal.aborted || this.session.cache.disposed) return;
      this.discovery =
        row.id === id &&
        !row.is_shared &&
        row.status !== 'disabled' &&
        row.connection_mode === 'per_member' &&
        knownState(row.connection_state)
          ? row.connection_state
          : null;
    } catch {
      if (!signal.aborted) this.discovery = null;
    }
  }

  private loadCases(): void {
    this.caseRequest?.abort();
    const controller = (this.caseRequest = new AbortController());
    this.caseError = false;
    const id = this.server;
    const read = this.session.cache.read(
      { resource: 'server.cases', filters: { id } },
      (signal) =>
        request<CaseLink[]>(
          '/mcp-servers/' + encodeURIComponent(id) + '/cases',
          { signal }
        ),
      controller.signal
    );
    this.cases = read.hit?.value;
    void read.refresh.then(
      (items) => {
        if (!controller.signal.aborted) this.cases = items;
      },
      () => {
        if (!controller.signal.aborted) this.caseError = true;
      }
    );
  }
  refresh(): void {
    invalidateTools(this.session.cache);
    this.generation++;
    this.selfState = null;
    if (this.panel === 'connections' && this.source) void this.readDiscovery();
    for (const dir of [this.source, this.tools, this.list])
      void dir?.pager.refresh();
    if (this.server && this.can('view_audit_logs')) this.loadCases();
  }
  private updateFilter(key: string, value: string): void {
    const url = new URL(location.href);
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
    if (key === 'mcp_rule' && !value) url.searchParams.delete('scope');
    if (key === 'mcp_q' && url.hash.startsWith('#tool=')) url.hash = '';
    history.replaceState(history.state, '', url);
    this.filters = inventoryFilters(url.searchParams, url.hash);
    this.reload(url.searchParams);
    this.requestUpdate();
  }
  async openForm(signal?: AbortSignal, sample = false): Promise<void> {
    if (signal?.aborted || !this.isConnected || this.session.cache.disposed)
      return;
    if (!this.can('create_mcp_servers')) {
      this.asking = true;
      return;
    }
    this.request =
      new URLSearchParams(location.search).get('server_request') || '';
    this.editRequest++;
    this.launch = signal;
    this.editing = undefined;
    this.resume = '';
    this.sample = sample;
    this.form = true;
    signal?.addEventListener(
      'abort',
      () => {
        if (this.launch === signal && this.isConnected) this.closeForm();
      },
      { once: true }
    );
    await this.updateComplete;
    const host = this.renderRoot.querySelector<LitElement>('connect-server');
    if (host) await focusTitle(host);
  }
  /** A person who may not connect a server asks for it here. */
  @state() private asking = false;
  /** The request an admin opened from the Inbox. */
  private request = '';
  /** Open the connect dialog on the sample server. */
  private sample = false;
  private closeAsking = (): void => {
    this.asking = false;
    const url = new URL(location.href);
    url.searchParams.delete('dialog');
    url.searchParams.delete('add_server');
    history.replaceState(history.state, '', url);
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>('[data-primary]')?.focus()
    );
  };
  private closeForm(): void {
    this.request = '';
    forgetServerRequest();
    const resumed = !!this.resume;
    this.clearReview();
    clearRuleSuggestions();
    this.form = false;
    this.editing = undefined;
    this.resume = '';
    this.launch = undefined;
    if (returnToSetup(location.href) || backToPlan(resumed)) return;
    const url = new URL(location.href);
    url.searchParams.delete('dialog');
    url.searchParams.delete('add_server');
    url.searchParams.delete('server_request');
    if (url.hash.startsWith('#setup_mcp=')) url.hash = '';
    history.replaceState(history.state, '', url);
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>('[data-primary]')?.focus()
    );
  }
  private canChange(row: ServerSummary, permission: string): boolean {
    const directory = this.source ?? this.list;
    return (
      !!directory &&
      !directory.pager.pageFailed &&
      !this.session.cache.disposed &&
      !row.shared &&
      !row.read_only &&
      this.can(permission) &&
      (permission === 'delete_mcp_servers' ||
        row.connection_mode === 'shared' ||
        (row.connection_mode === 'per_member' &&
          !directory.pager.countFailed &&
          directory.confirmedCount?.can_manage === true))
    );
  }

  private canScan(row: ServerSummary): boolean {
    return (
      row.rest_source !== 'manual' &&
      row.rest_source !== 'upload' &&
      row.status !== 'disabled' &&
      !signInIssue(row) &&
      this.canChange(row, 'manage_mcp_servers')
    );
  }

  private personal(row: ServerSummary): unknown {
    if (
      row.connection_mode !== 'per_member' ||
      row.shared ||
      row.status === 'disabled'
    )
      return nothing;
    const state = (this.source ?? this.list)?.pager.pageFailed
      ? null
      : this.panel === 'connections' && this.selfState !== undefined
        ? this.selfState
        : row.personal_state;
    const reason =
      this.panel === 'connections' && this.selfState !== undefined
        ? this.selfError
        : row.personal_sign_in_error;
    const member = memberConnection(knownState(state) ? state : null, reason);
    return html`<span class="personal"
      >${member.label}
      ${
        member.action && this.panel !== 'connections'
          ? html`<a
              href=${serverHref(row.id) + '&section=connections'}
              aria-label=${(member.connected ? 'Manage' : member.action) + ' · ' + row.name}
              >${member.connected ? 'Manage' : member.action}</a
            >`
          : nothing
      }</span
    >`;
  }

  private async edit(row: ServerSummary, useApiKey = false): Promise<void> {
    if (!this.canChange(row, 'edit_mcp_servers')) return;
    const id = row.id;
    const generation = ++this.editRequest;
    try {
      this.editingRead?.abort();
      const { signal } = (this.editingRead = new AbortController());
      const [data] = await withMemberStates([await getMCPServer(id)], signal);
      if (signal.aborted) return;
      if (
        generation !== this.editRequest ||
        !this.isConnected ||
        this.session.cache.disposed
      )
        return;
      if (
        data.id !== id ||
        data.is_shared ||
        data.read_only ||
        (useApiKey &&
          (data.url !== this.apiKeyUrl ||
            data.status === 'disabled' ||
            data.auth_type !== 'oauth')) ||
        !this.canChange(
          {
            ...row,
            connection_mode: data.connection_mode ?? row.connection_mode,
          },
          'edit_mcp_servers'
        )
      )
        throw new Error('Connection unavailable');
      this.editWithKey = useApiKey;
      this.editing = data;
      this.form = true;
    } catch {
      if (generation === this.editRequest)
        this.message = 'Could not load this connection. Try again.';
    }
  }
  private async act(row: ServerSummary, action: string): Promise<void> {
    if (this.pending) return;
    if (action === 'edit') {
      await this.edit(row);
      return;
    }
    const scan = action === 'scan',
      remove = action === 'delete',
      disconnect = action === 'disconnect';
    const allowed = (): boolean =>
      scan
        ? this.canScan(row)
        : this.canChange(
            row,
            remove ? 'delete_mcp_servers' : 'edit_mcp_servers'
          );
    if (!allowed()) return;
    const directory = this.source ?? this.list;
    const current = () =>
      this.signInCurrent() &&
      !!this.reviewer &&
      this.reviewer === getConsoleAuthIdentity() &&
      directory === (this.source ?? this.list) &&
      allowed();
    if (action === 'toggle') {
      this.pending = row.id;
      this.message = '';
      try {
        if (await changeServerStatus(row, current)) {
          this.scanned = undefined;
          this.refresh();
        }
      } catch {
        if (current()) {
          this.message =
            'Could not confirm the change. Check the refreshed server before trying again.';
          this.refresh();
        }
      } finally {
        this.pending = '';
      }
      return;
    }
    if (action === 'register') {
      const result = await registerClientAgain(row, current);
      if (result && current()) this.message = result.message;
      return;
    }
    if (!scan && !remove && !disconnect) return;
    const verb = scan
      ? 'Scan tools'
      : remove
        ? 'Delete server'
        : this.disconnectLabel(row);
    const ok = await confirmDialog({
      title: verb + ' · ' + row.name,
      message: scan
        ? 'Scanning contacts this server and refreshes the tools available through it. Whole-server selections include future tools.'
        : remove
          ? 'This removes the server, its tools and their rules. Clients and selections that rely on them will stop working.'
          : row.connection_mode === 'per_member'
            ? 'Discovery will stop until an administrator reconnects. Personal sign-ins and service assignments are separate.'
            : 'Provider calls will stop until you sign in again.',
      confirmLabel: verb,
      variant: scan ? 'primary' : 'danger',
    });
    if (!ok || this.pending || !current()) return;
    this.pending = row.id;
    this.message = '';
    this.scanned = undefined;
    try {
      if (scan) {
        const result = await scanMCPServer(row.id);
        if (directory !== (this.source ?? this.list)) return;
        const tools = Number(result.tool_count);
        if (
          result.server_id !== row.id ||
          !result.scanned_at ||
          !/^\d+$/.test(result.tool_count) ||
          !Number.isSafeInteger(tools)
        ) {
          this.message =
            'Could not verify the scan. Check the refreshed server.';
          return;
        }
        this.scanned = {
          id: row.id,
          name: row.name,
          auth_type: row.auth_type,
          connection_mode: row.connection_mode,
          last_scan_at: result.scanned_at,
          tools,
        };
        this.message =
          row.name +
          ' · ' +
          result.tool_count +
          ' tools discovered. Check No rule for uncovered tools.';
      } else if (remove) {
        await deleteMCPServer(row.id);
        if (this.server) {
          invalidateTools(this.session.cache);
          Router.go(root);
          return;
        }
      } else if (disconnect)
        await request('/mcp-servers/' + row.id + '/oauth/disconnect', {
          method: 'POST',
          noReplay: true,
          retryAuth: false,
          redirect: 'error',
          isCurrent: current,
        });
    } catch (error) {
      if (directory !== (this.source ?? this.list)) return;
      const diagnostic = scan && runnerScanMessage(row.transport, error);
      if (diagnostic) {
        this.message = diagnostic;
        return;
      }
      this.message = scan
        ? 'Scan failed. Last successful scan · ' +
          (row.last_scan_at ? formatLocalDateTime(row.last_scan_at) : 'None') +
          '. Retry from the server menu.'
        : 'Could not confirm the change. Check the refreshed server before trying again.';
    } finally {
      this.pending = '';
      if (this.isConnected && !this.session.cache.disposed) this.refresh();
    }
  }
  private href(row: ServerSummary): string {
    const params = new URLSearchParams(location.search);
    for (const key of [
      'scope',
      'dialog',
      'mcp_server',
      'mcp_sort',
      'add_server',
      'server_request',
    ])
      params.delete(key);
    params.set('server', row.id);
    return root + '?' + params;
  }
  private discoveryNotice(row: ServerSummary): unknown {
    const issue = signInIssue(row);
    if (!issue) return nothing;
    const pager = (this.source ?? this.list)?.pager;
    const canRetry =
      this.canChange(row, 'edit_mcp_servers') ||
      (row.can_retry_own_sign_in === true &&
        !!row.id &&
        (!this.server || row.id === this.server) &&
        row.connection_mode === 'shared' &&
        !row.read_only &&
        pager?.countConfirmed &&
        !pager.loading &&
        !pager.pageFailed &&
        hasOwnerSignInAccess(this.session) &&
        this.signInCurrent());
    return html`<div class="full links">
      <span>Discovery · ${issue}</span>
      ${
        canRetry
          ? html`<a
              href=${root + '?setup=mcp&setup_service=' + encodeURIComponent(row.id)}
              aria-label=${'Retry discovery sign-in for ' + row.name}
              >Retry</a
            >`
          : nothing
      }
    </div>`;
  }
  /** The server did not answer the last call: since when, and what to do. */
  private contactNotice(row: ServerSummary): unknown {
    if (!row.unreachable) return nothing;
    return html`<div class="full" role="status" data-unreachable>
      <p>
        Unreachable${row.unreachable_since ? html` since ${stamp(row.unreachable_since)}` : nothing}.
        Callers get: “${unreachableSentence(row.name)}”
      </p>
      ${
        this.canScan(row)
          ? html`<sl-button
              size="small"
              ?loading=${this.pending === row.id}
              ?disabled=${!!this.pending}
              @click=${() => void this.checkAgain(row)}
              >Check again</sl-button
            >`
          : nothing
      }
    </div>`;
  }

  /** One scan, asked for by a person. It changes nothing when it fails. */
  private async checkAgain(row: ServerSummary): Promise<void> {
    if (this.pending || !this.canScan(row)) return;
    const directory = this.source ?? this.list;
    this.pending = row.id;
    this.message = '';
    this.scanned = undefined;
    try {
      const result = await scanMCPServer(row.id);
      if (directory !== (this.source ?? this.list)) return;
      this.message = `${row.name} answers again · ${result.tool_count} tools.`;
    } catch (error) {
      if (directory !== (this.source ?? this.list)) return;
      this.message =
        runnerScanMessage(row.transport, error) ??
        `${row.name} still cannot be reached. Its tools stay listed and work again as soon as it answers.`;
    } finally {
      this.pending = '';
      if (this.isConnected && !this.session.cache.disposed) this.refresh();
    }
  }

  private serverActions(row: ServerSummary): unknown {
    const href = serverHref(row.id);
    return html`<section>
      ${this.discoveryNotice(row)} ${this.contactNotice(row)}
      <a href=${href}>Open server</a
      ><a href=${href + '&section=connections'}>Connections</a>
      ${!row.shared && canReviewToolRule(this.session.permissions) ? html`<a href=${ruleHref(row.id)}>Write a rule</a>` : nothing}
      ${this.canScan(row) ? html`<sl-button size="small" ?loading=${this.pending === row.id} @click=${() => this.act(row, 'scan')}>Scan tools</sl-button>` : nothing}
      ${this.canChange(row, 'edit_mcp_servers') ? html`<sl-button size="small" @click=${() => this.edit(row)}>Edit server</sl-button>` : nothing}
      ${
        signInIssue(row) && !row.tools
          ? nothing
          : html`<server-tool-rows
              class="full"
              .version=${this.generation}
              .session=${this.session}
              .filters=${{ ...this.filters, server_id: row.id }}
            ></server-tool-rows>`
      }
    </section>`;
  }
  private serverRow(row: ServerSummary): ConsoleRow {
    const href = this.href(row);
    const label = serverState(row);
    const variant: StatusTone = signInIssue(row)
      ? 'warning'
      : row.status === 'error' || label === 'Unreachable'
        ? 'danger'
        : label === 'Connected' || label === 'Active'
          ? 'success'
          : 'neutral';
    const warm = (): void => {
      if (this.session.cache.disposed) return;
      const key = {
        resource: inventory,
        filters: { server_id: row.id },
        cursor: null,
      };
      if (!this.session.cache.peek(key))
        void this.session.cache
          .read(key, (signal) =>
            request(
              inventory +
                '?server_id=' +
                encodeURIComponent(row.id) +
                '&limit=50',
              { signal }
            )
          )
          .refresh.catch(() => undefined);
    };
    const activate = (): void => {
      const address = location.href;
      const link = this.renderRoot
        .querySelector('tool-directory-list')
        ?.shadowRoot?.querySelector<HTMLAnchorElement>(
          'tr[data-id="' + CSS.escape(row.id) + '"] .name a'
        );
      link?.setAttribute('aria-busy', 'true');
      requestAnimationFrame(() => {
        if (
          this.isConnected &&
          !this.session.cache.disposed &&
          location.href === address
        )
          Router.go(href);
        link?.removeAttribute('aria-busy');
      });
    };
    return {
      id: row.id,
      name: row.name,
      icon: serverLogo(row.catalog_id),
      href,
      warm,
      activate,
      busy: this.pending === row.id,
      compactSummary:
        row.connection_mode === 'per_member' &&
        !row.shared &&
        row.status !== 'disabled'
          ? this.personal(row)
          : undefined,
      facts: [
        statusBadge(label, variant),
        row.no_rule == null
          ? 'Unknown'
          : html`<a
              aria-label=${row.no_rule + ' without a rule on ' + row.name}
              href=${serverHref(row.id) + '&mcp_rule=no_rules'}
              >${row.no_rule}</a
            >`,
        row.no_rule == null && !row.tools ? 'Unknown' : row.tools,
        row.connection_mode === 'per_member' &&
        !row.shared &&
        row.status !== 'disabled'
          ? this.personal(row)
          : signin(row),
        stamp(row.last_scan_at),
      ],
      actions: this.serverActions(row),
    };
  }
  private disconnectLabel(row: ServerSummary): string {
    if (row.connection_mode !== 'per_member') return 'Disconnect';
    return this.discovery === 'connecting'
      ? 'Cancel discovery sign-in'
      : 'Disconnect discovery';
  }
  /** Return to the visible entry point after the client dialog closes. */
  focusAgentAction(): void {
    const trigger = this.list ? '[data-connect-agent]' : '[slot="trigger"]';
    this.renderRoot.querySelector<HTMLElement>('header ' + trigger)?.focus();
  }

  private toolsAction(action: string): void {
    this.dispatchEvent(new CustomEvent('tools-action', { detail: action }));
  }

  private more(): unknown {
    const row = this.row;
    return html`<sl-dropdown placement="bottom-end" hoist>
      <sl-button slot="trigger" size="small" caret>More</sl-button>
      <sl-menu
        @sl-select=${(e: CustomEvent) => {
          const action = e.detail.item.value;
          if (action === 'setup' || action === 'advanced')
            Router.go(
              action === 'setup'
                ? root + '?setup=mcp'
                : root + '?editor=advanced' + (row ? '&server=' + row.id : '')
            );
          else if (action.startsWith('/')) Router.go(action);
          else if (['import', 'export', 'agent', 'code-reads'].includes(action))
            this.toolsAction(action);
          else if (row) void this.act(row, action);
        }}
      >
        ${
          row && !row.shared
            ? html` ${this.canScan(row) ? html`<sl-menu-item value="scan">Scan tools</sl-menu-item>` : nothing}
              ${
                this.canChange(row, 'edit_mcp_servers')
                  ? html`${
                        row.transport === 'runner'
                          ? nothing
                          : html`<sl-menu-item value="edit"
                              >${row.rest_source === 'manual' ? 'Edit operations' : row.rest_source === 'upload' ? 'Upload a newer document' : 'Edit server'}</sl-menu-item
                            >`
                      }
                      <sl-menu-item value="toggle"
                        >${row.status === 'disabled' ? 'Enable' : 'Disable'}
                        server</sl-menu-item
                      >
                      ${
                        row.auth_type === 'oauth' &&
                        row.status !== 'disabled' &&
                        (row.connection_mode === 'shared' ||
                          (!!this.discovery &&
                            this.discovery !== 'disconnected'))
                          ? html`<sl-menu-item value="disconnect"
                              >${this.disconnectLabel(row)}</sl-menu-item
                            >`
                          : nothing
                      }
                      ${row.auth_type === 'oauth' && row.status !== 'disabled' ? html`<sl-menu-item value="register">Register again</sl-menu-item>` : nothing}`
                  : nothing
              }`
            : nothing
        }
        ${this.list ? nothing : html`<sl-menu-item value="agent">Connect an agent</sl-menu-item>`}
        ${this.list ? nothing : html`<sl-menu-item value="setup">Connection setup</sl-menu-item>`}
        ${this.can('manage_tools') ? html`<sl-menu-item data-code-reads value="code-reads">Code Mode reads</sl-menu-item>` : nothing}
        <sl-menu-item value="advanced"
          >What you can call, bulk actions and usage</sl-menu-item
        >
        ${canConfigureTool(this.session.permissions) ? html`<sl-menu-item value="import">Import</sl-menu-item>` : nothing}
        <sl-menu-item value="export">Export</sl-menu-item>
        ${
          this.server
            ? html`<sl-divider></sl-divider>
                <sl-menu-item value="/console/tools/tool-sets"
                  >Tool sets</sl-menu-item
                >
                ${this.can('view_agents') ? html`<sl-menu-item value="/console/agents">Agents</sl-menu-item>` : nothing}
                <sl-menu-item value="/console/rules">All rules</sl-menu-item>
                <sl-menu-item value="/console/agents/connections"
                  >Agent connections</sl-menu-item
                >`
            : nothing
        }
        ${row && this.canChange(row, 'delete_mcp_servers') ? html`<sl-menu-item class="danger" value="delete">Delete server</sl-menu-item>` : nothing}
      </sl-menu></sl-dropdown
    >`;
  }
  private many(params = new URLSearchParams(location.search)) {
    return anyOf(params, [
      'mcp_server',
      'mcp_rule',
      'mcp_status',
      'mcp_workflow',
    ]);
  }
  @state() private names: Record<string, string> = {};
  /** Name the servers and workflows of a repeated filter from passive reads. */
  private loadNames(many: Record<string, string[]>): void {
    const ids = (many.mcp_server || []).filter((v) => v !== 'preloop');
    if (ids.length) {
      const path = inventory + '?servers=' + ids.join(',') + '&limit=50';
      const read = this.session.cache.read(
        { resource: inventory + '.names', filters: { servers: ids.join(',') } },
        (signal) => request<{ items: ServerSummary[] }>(path, { signal })
      );
      const keep = (page: { items: ServerSummary[] }): void => {
        this.names = {
          ...this.names,
          ...Object.fromEntries(page.items.map((r) => [r.id, r.name])),
        };
      };
      if (read.hit) keep(read.hit.value);
      void read.refresh.then(keep, () => undefined);
    }
    if (many.mcp_workflow && !this.workflows)
      void getApprovalWorkflows().then(
        (rows) => (this.workflows = rows.map((w) => [w.id, w.name])),
        () => undefined
      );
  }
  /** Readable groups for every repeated key; unknown ids stay visible. */
  private groups(): AnyOfGroup[] {
    const many = this.many(new URL(this.address || location.href).searchParams);
    const flows = Object.fromEntries(this.workflows || []);
    const named: Record<string, [string, (v: string) => string]> = {
      mcp_server: [
        'Server',
        (v) =>
          v === 'preloop'
            ? 'Preloop tools'
            : this.names[v] || 'Server ' + v.slice(0, 8),
      ],
      mcp_rule: [
        'Rule state',
        (v) => coverage.find(([k]) => k === v)?.[1] || v,
      ],
      mcp_status: [
        'Access',
        (v) =>
          ({
            enabled: 'Enabled',
            disabled: 'Disabled',
            unavailable: 'Unavailable',
          })[v] || v,
      ],
      mcp_workflow: ['Route', (v) => flows[v] || 'Route ' + v.slice(0, 8)],
    };
    return Object.entries(many).map(([key, values]) => ({
      key,
      label: named[key][0],
      values: values.map((value) => ({ value, label: named[key][1](value) })),
    }));
  }
  private removeValue = async (key: string, value: string): Promise<void> => {
    const url = withoutValue(new URL(location.href), key, value);
    history.replaceState(history.state, '', url);
    this.address = url.href;
    await this.updateComplete;
    // Keep focus on the line, or return it to the search when it is gone.
    (
      this.renderRoot.querySelector<HTMLElement>('[data-any-of]') ??
      this.renderRoot.querySelector<HTMLElement>('sl-input')
    )?.focus();
  };
  /** Carry the rule and access filters to the built-in list. */
  private builtinQuery(): string {
    const params = new URLSearchParams(location.search);
    const out = new URLSearchParams();
    for (const key of ['mcp_q', 'mcp_rule', 'mcp_status'])
      for (const v of params.getAll(key)) out.append(key, v);
    const text = out.toString();
    return text ? '&' + text : '';
  }
  private async loadWorkflows(): Promise<void> {
    this.advanced = !this.advanced;
    if (this.advanced && !this.workflows)
      try {
        this.workflows = (await getApprovalWorkflows()).map((w) => [
          w.id,
          w.name,
        ]);
      } catch {
        this.message =
          'Could not load approval routes. Reopen filters to retry.';
      }
  }
  private toolbar(
    sortable: readonly ConsoleColumn[],
    sort: (value: string) => void
  ): unknown {
    const f = this.filters;
    const count = (this.tools ?? this.list)?.totals;
    const global = this.list?.totals;
    const label = this.tools ? 'tools' : 'servers';
    const reset = this.server
      ? serverHref(this.server) +
        (this.panel === 'rules' ? '&section=rules' : '')
      : root;
    return html` <div class="bar page-bar">
        <sl-input
          clearable
          size="small"
          maxlength="255"
          aria-label="Search tools"
          placeholder=${this.server ? 'Search tools or prefix' : 'Search servers or tools'}
          .value=${f.query}
          @sl-input=${(e: Event) => {
            const text = (e.target as HTMLInputElement).value;
            window.clearTimeout(this.timer);
            this.timer = window.setTimeout(
              () => this.updateFilter('mcp_q', text),
              180
            );
          }}
        ></sl-input>
        <page-filters
          .sorts=${sortChoices(sortable)}
          .sort=${this.listFilters.sort}
          @sort-change=${(e: CustomEvent<string>) => sort(e.detail)}
          @open-change=${(e: CustomEvent<boolean>) => {
            if (e.detail !== this.advanced) this.loadWorkflows();
          }}
        >
          ${this.list ? filter('All states', f.state, states, (v) => this.updateFilter('state', v)) : nothing}
          ${this.tools ? filter('All outcomes', f.outcome.includes(',') ? '' : f.outcome, outcomeFilter, (v) => this.updateFilter('mcp_outcome', v)) : nothing}
          ${this.panel !== 'rules' ? filter('All rules', f.coverage, coverage, (v) => this.updateFilter('mcp_rule', v)) : nothing}
          <sl-button
            class="wide-only"
            size="small"
            aria-expanded=${this.advanced}
            @click=${this.loadWorkflows}
            >Filters</sl-button
          >
          <span class="pin-slot">
            ${Object.keys(this.many()).length ? nothing : pinControl('tools', { scope: this.tools ? 'all' : '', mcp_status: f.status, state: f.state, mode: f.mode, mcp_rule: this.panel === 'rules' ? 'with_rules' : f.coverage, hint: f.hint, mcp_workflow: f.workflow, mcp_server: this.server || this.listFilters.server_id, mcp_sort: this.listFilters.sort, ...(this.tools ? { mcp_outcome: f.outcome, mcp_kind: f.kind } : {}) })}
          </span>
        </page-filters>
        ${this.selected ? html`<a href=${reset}>Clear filters</a>` : nothing}
        ${this.list && !global ? html`<span class="reserve"><sl-skeleton effect="none"></sl-skeleton></span>` : nothing}
        ${
          // A server that was never scanned leaves its tools unknown, and
          // unknown is not zero.
          global && global.rules_available !== false
            ? html`${
                global.no_rule || !global.unknown
                  ? html`<a
                      class="uncovered"
                      href="/console/tools?scope=all&mcp_rule=no_rules"
                      >No rule · ${global.no_rule}</a
                    >`
                  : nothing
              }${
                global.unknown
                  ? html`<a
                      class="uncovered"
                      href="/console/tools?scope=all&mcp_rule=unknown"
                      >Rules unknown · ${global.unknown}</a
                    >`
                  : nothing
              }`
            : nothing
        }
        <span class="count" role="status" data-kind=${label}
          >${count ? count.matched + ' of ' + count.total + ' ' + label + (this.list ? ' · ' + count.tools + ' tools' : '') : html`<sl-skeleton data-skeleton-count effect="none"></sl-skeleton>`}</span
        >
      </div>
      ${disclose(
        this.advanced,
        () =>
          html`<div class="bar page-bar">
            ${
              this.list
                ? filter(
                    'All sign-ins',
                    f.mode,
                    [
                      ['shared', 'Shared'],
                      ['per_member', 'Personal'],
                    ],
                    (v) => this.updateFilter('mode', v)
                  )
                : nothing
            }
            ${filter(
              'All access',
              f.status,
              [
                ['enabled', 'Enabled'],
                ['disabled', 'Disabled'],
                ['unavailable', 'Unavailable'],
              ],
              (v) => this.updateFilter('mcp_status', v)
            )}
            ${filter(
              'All hints',
              f.hint,
              [
                ['read', 'Read hint'],
                ['other', 'No read hint'],
              ],
              (v) => this.updateFilter('hint', v)
            )}
            ${filter('All workflows', f.workflow, this.workflows || [], (v) => this.updateFilter('mcp_workflow', v))}
            <a href="/console/tools?mcp_server=preloop">Preloop tools</a>
          </div>`
      )}
      ${anyOfLine(this.groups(), this.removeValue)}
      ${this.many().mcp_server?.includes('preloop') ? html`<small>Preloop tools are listed on their own page. <a href=${'/console/tools?mcp_server=preloop' + this.builtinQuery()}>Preloop tools</a></small>` : nothing}
      ${count?.rules_available === false ? html`<div role="alert">Rule coverage is unavailable. <sl-button size="small" @click=${this.refresh}>Retry</sl-button></div>` : nothing}`;
  }
  private detailTabs(): unknown {
    return serverTabs(
      new URLSearchParams(location.search),
      this.server,
      this.panel
    );
  }
  private connections(): unknown {
    const row = this.row;
    if (!row) return nothing;
    if (
      row.shared ||
      row.status === 'disabled' ||
      this.source?.pager.pageFailed
    )
      return html`<p>Personal sign-in is unavailable for this server.</p>`;
    return row.connection_mode === 'per_member'
      ? html`<p>
            Each member signs in personally. A service connection applies only
            to its assigned key or agent.
          </p>
          ${keyed(
            this.generation,
            html`<upstream-connections
              .serverId=${row.id}
              @member-connection-read=${(
                event: CustomEvent<{
                  state: MCPServer['member_connection_state'];
                  sign_in_error: string | null;
                }>
              ) => {
                this.selfState = event.detail.state;
                this.selfError = event.detail.sign_in_error;
              }}
            ></upstream-connections>`
          )}
          <section class="surface">
            <h2>Discovery connection</h2>
            <div class="line">
              <span
                >${row.auth_type === 'oauth' ? memberConnection(this.discovery).label + ' · ' : nothing}Lists
                tools for the account.</span
              >
              ${this.canChange(row, 'edit_mcp_servers') ? html`<sl-button size="small" @click=${() => this.edit(row)}>Edit connection</sl-button>` : nothing}
            </div>
          </section>`
      : html`<div class="surface">
          ${new URLSearchParams(location.search).has('connect') ? html`<p>Personal sign-in is unavailable for this server.</p>` : nothing}
          ${row.transport === 'runner' ? 'The runner owner manages sign-in on the computer.' : row.auth_type === 'none' ? 'This server does not require sign-in.' : 'Calls use the shared service connection. Members still follow the same rules.'}
          ${this.canChange(row, 'edit_mcp_servers') ? html`<sl-button size="small" @click=${() => this.edit(row)}>Edit connection</sl-button>` : nothing}
        </div>`;
  }
  private recent(): unknown {
    if (!this.server || !this.can('view_audit_logs')) return nothing;
    return html`<section>
      <h2>Recent cases</h2>
      ${this.caseError ? html`<p role="alert">Could not load recent calls. <sl-button size="small" @click=${this.loadCases}>Retry</sl-button></p>` : nothing}
      ${this.cases?.map((c) => html`<div class="line"><a href=${'/console/audit?entry=' + c.id}>${c.resource_id}</a> ${c.actor || 'Unknown actor'} · ${callOutcome(c)} · ${stamp(c.timestamp)}</div>`)}
      ${this.cases?.length === 0 ? html`<small>No calls linked to this server. Older calls may not name their server: <a href="/console/audit">Open the audit log</a>.</small>` : nothing}
    </section>`;
  }
  private warmSets = (): void => {
    if (!this.list?.totals?.can_manage || this.session.cache.disposed) return;
    const key = {
      resource: selections,
      filters: { query: '', state: '', sort: 'name' },
      cursor: null,
    };
    if (!this.session.cache.peek(key))
      void this.session.cache
        .read(key, (signal) =>
          request(selections + '?sort=name&limit=50', { signal })
        )
        .refresh.catch(() => undefined);
  };
  private connectDialog(): unknown {
    if (this.form && this.editing?.transport === 'runner')
      return runnerEditor(
        this.editing,
        this.can('manage_mcp_servers'),
        () => this.closeForm(),
        () => {
          this.refresh();
          this.closeForm();
        }
      );
    const canWrite = canReviewToolRule(this.session.permissions);
    return this.form
      ? keyed(
          this.editing?.id || this.resume || 'new',
          html`<connect-server
            .server=${this.editing}
            .useApiKey=${!!this.editing && this.editWithKey}
            .resume=${this.resume}
            .request=${this.request}
            .sample=${this.sample}
            .resumeMode=${this.resume ? this.resumeMode : undefined}
            .canList=${this.can('view_mcp_servers')}
            .canManageDiscovery=${(this.source ?? this.list)?.confirmedCount?.can_manage === true && !(this.source ?? this.list)?.pager.countFailed}
            .canScan=${this.can('manage_mcp_servers')}
            .canWrite=${canWrite}
            .reviewing=${!!this.review && this.canReview}
            .reviewPreset=${this.canReview ? this.openReview : undefined}
            @inventory-change=${this.refresh}
            @close-modal=${this.closeForm}
          ></connect-server>`
        )
      : nothing;
  }
  private get canReview(): boolean {
    const params = new URLSearchParams(location.search);
    return (
      this.isConnected &&
      !this.pending &&
      !params.has('connect') &&
      !params.has('assign') &&
      ruleReviewAvailable(this.session.cache, this.reviewer, 'server')
    );
  }

  private clearReview(): void {
    this.review?.dispose();
    this.review = undefined;
    this.applied = false;
  }

  private openReview = (target: PresetDiscovery, opener: HTMLElement): void => {
    if (
      this.review ||
      !this.canReview ||
      !opener.isConnected ||
      !serviceQuery(target.id) ||
      !target.name ||
      !target.last_scan_at ||
      !Number.isSafeInteger(target.tools) ||
      target.tools < 1
    )
      return;
    const address = location.href;
    const form = this.renderRoot.querySelector<ConnectServer>('connect-server');
    const review: ServerRuleReview = new ServerRuleReview(
      { ...target, source: 'server' },
      () =>
        this.review === review &&
        this.canReview &&
        location.href === address &&
        (form ? form.isConnected : opener.isConnected),
      () => this.requestUpdate(),
      (saved) => {
        if (this.review !== review) return;
        if (review.accepted && !this.applied) {
          invalidateRules(this.session);
          if (form) form.refreshCoverage();
          else this.refresh();
        }
        if (saved) {
          this.applied = true;
          void focusTitle(this);
          return;
        }
        this.clearReview();
        void this.updateComplete.then(async () => {
          if (form) await form.updateComplete;
          if (this.review || !this.isConnected || location.href !== address)
            return;
          const button = (
            form?.shadowRoot ?? this.renderRoot
          ).querySelector<HTMLElement>('[data-preset]');
          if (button) button.focus();
          else if (form) await focusTitle(form);
          else this.renderRoot.querySelector('h1')?.focus();
        });
      }
    );
    this.review = review;
    void review.load();
    void focusTitle(this);
  };

  private presetAction(target: ServerSummary | PresetDiscovery): unknown {
    const directory = this.source ?? this.list;
    const time = target.last_scan_at;
    if (
      !this.canReview ||
      !time ||
      !target.tools ||
      !directory?.confirmedCount ||
      directory.pager.pageFailed ||
      directory.confirmedCount.rules_available === false ||
      (this.server && target.id !== this.server) ||
      (this.source &&
        (!this.row ||
          this.row.id !== target.id ||
          this.row.status !== 'active' ||
          this.row.shared ||
          this.row.read_only ||
          this.row.last_scan_at !== time))
    )
      return nothing;
    return html`<sl-button
      data-preset
      size="small"
      @click=${(event: Event) => this.openReview({ ...target, last_scan_at: time }, event.currentTarget as HTMLElement)}
      >Review server preset</sl-button
    >`;
  }

  private toolGroups(totals?: OutcomeTotals): unknown {
    const { kind, ...others } = this.filters;
    return html`<tool-groups
      .server=${this.server}
      .serverName=${this.row?.name ?? ''}
      .totals=${this.row?.shared && totals ? { ...totals, rule_access: null } : totals}
      .kind=${kind}
      .filtered=${Object.values(others).some(Boolean)}
      @kind-picked=${(event: CustomEvent<string>) => this.updateFilter('mcp_kind', event.detail)}
    ></tool-groups>`;
  }

  /** What an account outcome leaves out, said once under the list. */
  private outcomeNote(): string {
    return 'This is what the account’s rules do for any agent. A tool set or an agent’s own settings can still narrow a call.';
  }

  /** Show the saved answer in place. Undo stays with the row that changed. */
  private outcomesChanged = (event: CustomEvent<SavedOutcome[]>): void => {
    const pager = this.tools?.pager;
    for (const { id, ...saved } of event.detail)
      pager?.patch(id, (row) => Object.assign(row, saved));
    invalidateTools(this.session.cache);
    invalidateRules(this.session);
    // An outcome filter would drop the row, and its Undo, from under the hand.
    if (!this.filters.outcome) void pager?.revalidate(true);
    void this.source?.pager.revalidate(true);
  };

  @state() private testing?: ToolRoute;
  private async openTest(tool: ToolRoute): Promise<void> {
    this.testing = tool;
    if (tool.inspection_profile && !tool.shared) {
      await this.updateComplete;
      void focusTitle(this);
      return;
    }
    void import('./effective-access-preview');
    await this.updateComplete;
    void focusTitle(this);
    await customElements.whenDefined('effective-access-preview');
    if (this.testing !== tool) return;
    this.renderRoot
      .querySelector<EffectiveAccessPreview>('effective-access-preview')
      ?.chooseTool(tool.source_id + '/' + tool.upstream_name);
  }

  private testDialog(): unknown {
    const tool = this.testing;
    if (!tool) return nothing;
    return html`<sl-dialog
      open
      data-console-form
      label=${'Test a call · ' + tool.name}
      @sl-after-hide=${(event: Event) => {
        if (event.target === event.currentTarget) {
          this.testing = undefined;
        }
      }}
    >
      ${
        tool.inspection_profile && !tool.shared
          ? html`<code-protection-preview
              .expanded=${true}
              .session=${this.session}
              .toolId=${tool.source_id + '/' + tool.upstream_name}
              .toolName=${tool.name}
              .profile=${tool.inspection_profile}
            ></code-protection-preview>`
          : html`<p>
                Nothing runs. Choose who calls it to see the answer they would
                get.
              </p>
              <effective-access-preview></effective-access-preview>`
      }
    </sl-dialog>`;
  }

  private reviewDialog(): unknown {
    const review = this.review;
    if (!review || !this.canReview) return nothing;
    return html`<sl-dialog
      open
      data-console-form
      label=${'Tool access · ' + review.target.name}
      @sl-request-close=${(event: Event) => {
        event.preventDefault();
        review.close();
      }}
    >
      ${
        this.applied
          ? html`<p role="status">
                Preset applied. The saved rules match the review.
              </p>
              <a
                href=${'/console/rules?server=' + encodeURIComponent(review.target.id)}
                >View rules</a
              >
              <sl-button slot="footer" @click=${() => review.close()}
                >Close</sl-button
              >`
          : review.render()
      }
    </sl-dialog>`;
  }

  render(): unknown {
    if (this.signInDenied)
      return html`<p role="alert">
        Access changed. Reload Tools to check your access.
      </p>`;
    if (
      this.session.cache.disposed ||
      !this.can('view_tools') ||
      !this.can('view_mcp_servers')
    )
      return html`<p role="alert">
          You cannot view servers here. An account admin can review your access.
          ${!this.session.cache.disposed ? html`<a href="/console/settings/my-access">What you can call</a>` : nothing}
          <a href="/console">Home</a>
        </p>
        ${this.form && this.can('create_mcp_servers') && !this.session.cache.disposed ? this.connectDialog() : nothing}
        ${this.server && this.panel === 'connections' && !this.session.cache.disposed ? html`<upstream-connections .serverId=${this.server}></upstream-connections>` : nothing}`;
    const row = this.row;
    const all = !!this.tools && !this.server;
    const uncovered = all && this.filters.coverage === 'no_rules';
    const recent = this.server
      ? serverToolColumns(this.can('view_audit_logs'))
      : toolColumns;
    const totals = this.tools?.totals as OutcomeTotals | undefined;
    const empty = this.list?.totals?.total === 0;
    const noMatches = html`No matches.
      <a href=${this.server ? serverHref(this.server) : root}
        >Clear filters</a
      >`;
    const sort = (v: string): void => this.updateFilter('mcp_sort', v);
    const missing = this.source?.pager.ready && !row;
    const issue = row && signInIssue(row);
    const waitingForSignIn = issue && this.tools?.totals?.total === 0;
    const canWrite = canReviewToolRule(this.session.permissions);
    return keyed(
      this.server || all,
      html`<div
        class="page"
        @member-connections-changed=${this.refresh}
        @outcomes-changed=${this.outcomesChanged}
        @test-call=${(event: CustomEvent<ToolRoute>) => void this.openTest(event.detail)}
      >
        <div class="page-top">
          ${this.server || all ? pageCrumb([{ label: 'Tools', href: root }], this.server ? row?.name || 'Server' : uncovered ? 'Tools without a rule' : 'All tools') : nothing}
          <header class="page-head">
            <div>
              <h1 tabindex="-1">
                ${this.server ? row?.name || 'Server' : uncovered ? 'Tools without a rule' : all ? 'All tools' : 'Tools'}
              </h1>
              <div class="page-state">
                ${
                  row
                    ? row.transport === 'runner'
                      ? html`<runner-server
                          .server=${row}
                          .manage=${this.can('manage_mcp_servers')}
                          .edit=${this.canChange(row, 'edit_mcp_servers')}
                          @runner-changed=${this.refresh}
                        ></runner-server>`
                      : html`${issue ? this.discoveryNotice(row) : (row.connection_mode === 'per_member' ? 'Server · ' : '') + serverState(row) + ' ·'}
                        ${row.no_rule == null && !row.tools ? 'Tool count unknown' : row.tools + ' tools'}
                        · Last scan ${stamp(row.last_scan_at)} ·
                        ${row.connection_mode === 'per_member' && !row.shared && row.status !== 'disabled' ? html`Your connection · ${this.personal(row)}` : html`${row.auth_type === 'none' ? 'No' : signin(row)} sign-in`}`
                    : this.server && !missing
                      ? html`<sl-skeleton effect="none"></sl-skeleton>`
                      : this.server
                        ? 'Check the tools and sign-in for this server.'
                        : uncovered
                          ? 'No enabled explicit rule applies. Account defaults still matter.'
                          : 'Check the rules and sign-in for each server.'
                }
              </div>
            </div>
            <div class="page-actions">
              ${this.more()}
              ${
                this.list
                  ? html`${this.can('view_tools') && this.can('manage_tools') ? html`<connection-note></connection-note>` : nothing}
                      <sl-button
                        size="small"
                        data-connection-setup
                        href=${root + '?setup=mcp'}
                        >Connection setup</sl-button
                      >
                      <sl-button
                        size="small"
                        data-connect-agent
                        @click=${() => this.toolsAction('agent')}
                        >Connect an agent</sl-button
                      >`
                  : nothing
              }
              ${row && !this.scanned ? this.presetAction(row) : nothing}
              ${this.server && !row && canWrite && !missing ? html`<sl-skeleton class="reserve primary" effect="none"></sl-skeleton>` : nothing}
              ${
                this.server
                  ? row && canWrite && !row.shared
                    ? html`<sl-button
                        data-primary
                        size="small"
                        variant="primary"
                        href=${ruleHref(row.id)}
                        >Write a rule</sl-button
                      >`
                    : nothing
                  : this.can('create_mcp_servers')
                    ? html`<sl-button
                        data-primary
                        size="small"
                        variant="primary"
                        @click=${() => this.openForm()}
                        >Connect a server</sl-button
                      >`
                    : html`<sl-button
                        data-primary
                        size="small"
                        variant="primary"
                        @click=${() => (this.asking = true)}
                        >Ask for a server</sl-button
                      >`
              }
            </div>
          </header>
          ${this.server ? this.detailTabs() : all ? nothing : tabs('Servers', this.warmSets)}
        </div>
        ${
          !this.server && !all && this.can('create_mcp_servers')
            ? html`<details>
                <summary>Use a local MCP server</summary>
                ${runnerSetup}
              </details>`
            : nothing
        }
        ${
          !this.server
            ? html`<server-audience
                .audience=${this.audience}
                @audience-change=${(e: CustomEvent<Audience>) => {
                  this.audience = e.detail;
                  this.reload();
                }}
                @servers-changed=${() => {
                  invalidateTools(this.session.cache);
                  this.reload();
                  this.requestUpdate();
                }}
              ></server-audience>`
            : nothing
        }
        <slot name="connection-status"></slot>
        ${this.server && row ? this.contactNotice(row) : nothing}
        ${!this.server && !all && !this.can('create_mcp_servers') ? html`<server-asks></server-asks>` : nothing}
        ${this.message ? html`<div role="status" class=${this.scanned ? 'scan-result' : ''}>${this.message} ${this.recoveryActions()} ${this.scanned ? this.presetAction(this.scanned) : nothing}</div>` : nothing}
        ${this.pending ? html`<div role="status">Waiting for the server…</div>` : nothing}
        ${
          missing
            ? html`<p role="alert">
                This server is unavailable.
                <a href="/console/tools">All servers</a>
              </p>`
            : this.source?.pager.pageFailed
              ? html`<p role="alert">
                  Could not load this server.
                  <sl-button @click=${() => this.source?.pager.retry()}
                    >Retry</sl-button
                  >
                </p>`
              : nothing
        }
        ${
          missing
            ? nothing
            : this.panel === 'connections'
              ? this.connections()
              : empty
                ? html`<div class="empty">
                    ${
                      this.can('create_mcp_servers')
                        ? html`<p>
                              Connect a server to see which tools it offers.
                            </p>
                            <sl-button
                              size="small"
                              data-sample
                              @click=${() => this.openForm(undefined, true)}
                              >Try the sample server</sl-button
                            >`
                        : html`<p>
                            No servers yet. Ask an admin for the one you need.
                          </p>`
                    }
                  </div>`
                : html` ${this.server && this.panel === 'tools' && !waitingForSignIn && totals?.total !== 0 ? this.toolGroups(totals) : nothing}
                  ${waitingForSignIn && !this.selected ? nothing : this.toolbar(this.list ? columns : recent, sort)}
                  ${this.list?.render('Servers', columns, (r) => this.serverRow(r), sort, noMatches)}
                  ${this.tools?.render(
                    'Tools',
                    recent,
                    (t) =>
                      toolRow(
                        this.session,
                        t,
                        this.generation,
                        totals,
                        this.server && this.can('view_audit_logs')
                          ? (this.cases ?? [])
                          : undefined
                      ),
                    sort,
                    row && this.tools.totals?.total === 0
                      ? waitingForSignIn
                        ? 'Tools will appear after provider sign-in and a successful scan.'
                        : html`Scan this server to see the tools it offers.
                          ${this.canScan(row) ? html`<sl-button size="small" @click=${() => this.act(row, 'scan')}>Scan tools</sl-button>` : nothing}`
                      : noMatches
                  )}
                  ${this.tools && !waitingForSignIn ? html`<small>${this.outcomeNote()}</small>` : nothing}`
        }
        ${this.recent()}
        ${this.asking && !this.can('create_mcp_servers') ? html`<ask-for-server @close-modal=${this.closeAsking}></ask-for-server>` : nothing}
        ${this.connectDialog()} ${this.reviewDialog()} ${this.testDialog()}
      </div>`
    );
  }
}
