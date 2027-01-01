import { withGuideLink } from '../utils/internal-address';
import {
  catalogIdForUrl,
  serverLogo,
  serverLogoStyles,
} from '../utils/server-logos';
import { observeToolLabels } from '../utils/tool-label';
import {
  canManageServer,
  canWriteToolRules,
  hasPermission,
  type UserPermissions,
} from '../permissions';
import { canReviewToolRule } from '../utils/rule-authority';
import { isUpstreamExecutor } from '../utils/upstream-executor';
import { openRuleEditor } from '../utils/rule-motion';
import { runnerLabel } from './runner-server';
import { LitElement, html, css, nothing } from 'lit';
import { ruleActionMeta } from '../utils/rule-actions';
import { formatAbsoluteTime } from '../utils/date';
import { customElement, property, state } from 'lit/decorators.js';
import { provideResizeObserver } from '@lit-labs/virtualizer/polyfillLoaders/ResizeObserver.js';
import {
  virtualize,
  virtualizerRef,
  type VirtualizerHostElement,
} from '@lit-labs/virtualizer/virtualize.js';
import { styleMap } from 'lit/directives/style-map.js';
import { repeat } from 'lit/directives/repeat.js';
import type SlDropdown from '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import './upstream-connections';
import './builtin-prefix-setting';
import { incompleteSignIn, serverProblem } from '../utils/mcp-sign-in';
import type { MCPServer } from './mcp-server-card';
import type { Tool, ApprovalWorkflow } from './tool-card';
import type { AccessRuleSummary } from './governance-rule-set-editor';
import type { AgentToolLimit, GatewayUsageByTool, McpDefault } from '../types';
import './tool-list-item';
import './code-protection-preview';
import '../table/table-pagination';
import { confirmDialog } from './confirm-dialog';
import {
  DESCRIPTION_ONLY_RANK,
  countTools,
  orderServers,
  searchRank,
  serverOrigins,
  serverLocation,
  sortTools,
  toolIsAvailable,
  type ServerOrigin,
  type ToolSort,
  toolRowKey,
} from '../utils/tools-organisation';

// The variable-height layout measures rows and writes their positions.
// Deliver those measurements after the browser finishes its resize pass.
class FrameResizeObserver extends ResizeObserver {
  private frames = new Set<number>();

  constructor(callback: ResizeObserverCallback) {
    super((entries, observer) => {
      const frame = requestAnimationFrame(() => {
        this.frames.delete(frame);
        callback(entries, observer);
      });
      this.frames.add(frame);
    });
  }

  disconnect(): void {
    super.disconnect();
    this.frames.forEach(cancelAnimationFrame);
    this.frames.clear();
  }
}
provideResizeObserver(FrameResizeObserver);

export type ToolWithRules = Omit<Tool, 'access_rules'> & {
  in_tool_sets?: boolean | null;
  code_inspection?: boolean;
  access_rules?: AccessRuleSummary[];
};

export const NATIVE_ADAPTERS: ReadonlyArray<{
  value: string;
  label: string;
}> = [
  { value: 'claude-code', label: 'Claude Code' },
  { value: 'codex-cli', label: 'Codex CLI' },
  { value: 'cursor', label: 'Cursor' },
  { value: 'openclaw', label: 'OpenClaw' },
  { value: 'hermes', label: 'Hermes' },
  { value: 'opencode', label: 'OpenCode' },
  { value: 'pi', label: 'Pi' },
  { value: 'deepseek', label: 'DeepSeek Harness' },
];

export const NATIVE_ADAPTER_LABELS = NATIVE_ADAPTERS.map(
  (adapter) => adapter.label
);

export const SEEN_FROM_AGENTS_LABEL = 'Seen from agents';

/** Map a wire adapter (id or display label) onto the catalogue label. */
export function nativeAdapterGroupName(raw: string | undefined): string {
  const name = (raw || '').trim();
  if (!name || name === SEEN_FROM_AGENTS_LABEL) {
    return SEEN_FROM_AGENTS_LABEL;
  }
  const hit = NATIVE_ADAPTERS.find(
    (adapter) => adapter.value === name || adapter.label === name
  );
  return hit ? hit.label : SEEN_FROM_AGENTS_LABEL;
}

export type ToolsEditorFamily = 'mcp' | 'native';

interface ToolGroup {
  id: string;
  name: string;
  /** `imported`: unreachable servers one agent import added, as one section. */
  type: 'builtin' | 'mcp' | 'http' | 'agent' | 'imported';
  server?: MCPServer;
  servers?: MCPServer[];
  origin?: ServerOrigin;
  tools: ToolWithRules[];
  collapsed: boolean;
}

/** An enrolled agent, as far as server attribution needs it. */
export interface ToolsEditorAgent {
  display_name: string;
  managed_mcp_servers?: string[];
}

export interface ToolSectionsState {
  open: string[];
  closed: string[];
}

/** Tools listed under one server before "Show all". */
const GROUP_TOOL_LIMIT = 25;

@customElement('tools-editor-component')
export class ToolsEditorComponent extends LitElement {
  @property({ type: Boolean }) canManageDiscovery = false;
  @property({ attribute: false }) memberId?: string;
  @property({ attribute: false }) permissions: UserPermissions;
  private can(permission: string): boolean {
    return hasPermission(this.permissions, permission);
  }
  @property({ attribute: false }) mcpDefault: McpDefault | null = null;
  /** Server-wide access messages computed before any search/filter is applied. */
  @property({ attribute: false }) serverAccess: Record<string, string> = {};
  @property({ attribute: false }) readPresetServers = new Set<string>();
  @property({ type: Array }) tools: ToolWithRules[] = [];
  @property({ type: Array }) mcpServers: MCPServer[] = [];
  @property({ type: Boolean }) serverStatusLoading = false;
  @property({ type: Object }) scopedToolRules: Record<
    string,
    AccessRuleSummary[]
  > = {};
  /** The agent's tool sets; tools outside them are counted as refused. */
  @property({ attribute: false }) toolLimit: AgentToolLimit | null = null;
  private limitKeys?: Set<string>;
  @property({ type: Object }) toolEnabledOverrides: Record<string, boolean> =
    {};
  @property({ type: Array }) approvalPolicies: ApprovalWorkflow[] = [];
  @property({ type: Object }) features: Record<string, any> = {};
  @property({ type: String }) filterText: string = '';
  @property({ type: String }) mode: 'global' | 'scoped' = 'global';
  @property({ type: Boolean }) hasDefaultAIModel: boolean = false;
  @property({ type: Boolean }) collapseByDefault: boolean = false;
  @property({ type: String }) family: ToolsEditorFamily = 'mcp';
  /**
   * Account default for native tool calls, stated on every native row.
   * `null` while unread or after a load failure — rows must not claim
   * "allowed" until this is a boolean.
   */
  @property({ attribute: false }) accountAsksByDefault: boolean | null = null;
  @property({ type: Object }) toolStats: Record<string, GatewayUsageByTool> =
    {};

  /**
   * Maximum servers (groups) per page; zero is unpaged. A page never splits
   * a server: its header says how many tools it has, and all of them are
   * on the same page.
   */
  @property({ type: Number }) pageSize = 0;
  /** A search or filter is active: servers with no match are left out. */
  @property({ type: Boolean }) filtered = false;
  /** Order inside each server. */
  @property({ type: String }) sort: ToolSort = 'rules';
  /** Search text: ranks name matches first and is marked on the rows. */
  @property({ type: String }) query = '';
  /** Enrolled agents, to say which agent import added a server. */
  @property({ attribute: false }) agents: ToolsEditorAgent[] = [];
  /**
   * Sections the user opened or closed against their default (global page
   * only; scoped embeds keep `collapseByDefault`). The page keeps these in
   * the URL and hears about changes through `sections-change`.
   */
  @property({ attribute: false }) openSections: string[] = [];
  @property({ attribute: false }) closedSections: string[] = [];
  /** Host this console is served from: decides whether loopback is reachable. */
  @property({ type: Boolean }) serverDirectory = false;
  @property({ type: Boolean }) matchServerNames = false;
  @property({ type: Boolean }) detailView = false;
  @property({ type: String }) instanceHost = window.location.hostname;
  /**
   * Sections closed during the current search. A saved close does not hide
   * matches; a close made while searching does, until the search changes.
   */
  @state() private searchClosed: Set<string> = new Set();
  /** Servers whose long tool list the user asked to see in full. */
  @state() private showAllGroups: Set<string> = new Set();
  /** Sections whose unavailable tools the user unfolded. */
  @state() private showUnavailable: Set<string> = new Set();
  private closingPanels = new Map<string, ToolGroup>();
  @state() private pageIndex = 0;
  private pageCatalogKey = '';

  @state() private expandedTools: Set<string> = new Set();
  @state() private collapsedGroups: Set<string> = new Set();
  private _hasAutoCollapsed = false;

  // Floating UI treats a query container as the fixed menu's offset parent.
  // Use the observed host width for wrapping, including in side columns.
  private directorySize = new FrameResizeObserver(([entry]) => {
    this.toggleAttribute('data-narrow', entry.contentRect.width <= 600);
    if (!this.serverDirectory) return;
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const columns = Math.max(
      1,
      Math.min(3, Math.floor(entry.contentRect.width / (19 * rem)))
    );
    if (this.style.getPropertyValue('--server-columns') !== String(columns)) {
      this.style.setProperty('--server-columns', String(columns));
      // Reflow can move the trigger without resizing it.
      this.renderRoot
        .querySelector<SlDropdown>('.server-card sl-dropdown[open]')
        ?.reposition();
    }
  });

  connectedCallback(): void {
    super.connectedCallback();
    this.directorySize.observe(this);
  }

  disconnectedCallback(): void {
    this.directorySize.disconnect();
    super.disconnectedCallback();
  }

  constructor() {
    super();
    observeToolLabels(this);
    try {
      const savedExpanded = sessionStorage.getItem('preloopExpandedTools');
      if (savedExpanded) {
        this.expandedTools = new Set(JSON.parse(savedExpanded));
      }
      const savedCollapsed = sessionStorage.getItem('preloopCollapsedGroups');
      if (savedCollapsed) {
        this.collapsedGroups = new Set(JSON.parse(savedCollapsed));
        this._hasAutoCollapsed = true;
      }
    } catch (e) {
      console.warn('Failed to load tool editor state', e);
    }
  }

  willUpdate(changedProperties: Map<string | number | symbol, unknown>) {
    if (changedProperties.has('toolLimit')) this.limitKeys = undefined;
    if (changedProperties.has('query') || changedProperties.has('filtered')) {
      this.searchClosed = new Set();
    }
    if (
      changedProperties.has('tools') ||
      changedProperties.has('family') ||
      changedProperties.has('mcpServers') ||
      changedProperties.has('filterText')
    ) {
      // Context and schema loads replace tool objects while the reader edits a
      // row. Only a changed catalog should send them back to the first page.
      const catalogKey = JSON.stringify(
        this._getToolGroups().map((group) => [
          group.id,
          ...group.tools.map((tool) => toolRowKey(tool)),
        ])
      );
      if (catalogKey !== this.pageCatalogKey) this.pageIndex = 0;
      this.pageCatalogKey = catalogKey;
    }
    // Only collapse by default if it's the first time we load tools
    if (
      this.collapseByDefault &&
      !this._hasAutoCollapsed &&
      this.tools.length > 0
    ) {
      this._hasAutoCollapsed = true;
      const groupsToCollapse = new Set<string>();
      for (const server of this.mcpServers) groupsToCollapse.add(server.id);
      groupsToCollapse.add('builtin');
      groupsToCollapse.add('http');
      for (const adapter of NATIVE_ADAPTER_LABELS) {
        groupsToCollapse.add(`agent:${adapter}`);
      }
      groupsToCollapse.add(`agent:${SEEN_FROM_AGENTS_LABEL}`);
      this.collapsedGroups = groupsToCollapse;
      try {
        sessionStorage.setItem(
          'preloopCollapsedGroups',
          JSON.stringify([...groupsToCollapse])
        );
      } catch {}
    }
  }

  static styles = css`
    ${serverLogoStyles}
    .server-access {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      padding: 0 var(--sl-spacing-medium) var(--sl-spacing-small);
      font-size: var(--sl-font-size-small);
      color: var(--console-meta-color);
    }
    :host {
      display: block;
      contain: inline-size;
    }
    .tool-groups {
      display: flex;
      flex-direction: column;
      gap: var(--sl-spacing-medium);
    }
    .directory {
      display: grid;
      grid-template-columns: repeat(var(--server-columns, 1), minmax(0, 1fr));
      gap: 0 var(--sl-spacing-medium, 16px);
    }

    /* Order each row's cards before its panels, including after a resize. */
    .directory > * {
      --row: round(down, calc(var(--index) / var(--server-columns, 1)), 1);
      order: calc(var(--row) * 2);
    }
    .server-card {
      grid-row: span 4;
      display: grid;
      grid-template-rows: subgrid;
      min-width: 0;
      margin-top: var(--sl-spacing-medium, 16px);
      --card-inset: var(--sl-spacing-medium, 16px);
      padding: 0 var(--card-inset);
      background: var(--console-surface);
      border: var(--console-card-border);
      border-radius: var(--console-card-radius);
      box-shadow: var(--console-card-shadow);
    }
    .server-card[data-expanded] .section-toggle {
      color: var(--console-link-color);
      font-weight: 600;
    }
    .card-heading,
    .card-meta,
    .card-rules {
      display: flex;
      align-items: center;
      gap: 0.4rem 0.65rem;
    }
    .card-heading {
      padding-top: 0.75rem;
      justify-content: space-between;
      min-height: 2rem;
    }
    .server-link,
    .card-name {
      min-width: 0;
      display: flex;
      align-items: center;
      gap: 0.6rem;
      color: var(--console-body-color);
      text-decoration: none;
    }
    .server-link:hover .section-title {
      text-decoration: underline;
    }
    .card-heading .section-title {
      overflow: hidden;
      white-space: nowrap;
      text-overflow: ellipsis;
    }
    .initial {
      flex: none;
      display: grid;
      place-items: center;
      width: 1.8rem;
      height: 1.8rem;
      border-radius: 4px;
      background: var(--console-hover-tint);
      color: var(--console-meta-color);
    }
    .server-card .section-actions {
      flex: none;
      background: transparent;
      padding: 0;
    }
    .server-card .section-actions sl-button::part(base) {
      background: transparent;
      border-color: transparent;
    }
    .server-card .section-actions sl-button:hover::part(base) {
      background: var(--console-hover-tint);
    }
    .card-meta,
    .card-rules {
      flex-wrap: wrap;
      align-content: start;
      font-size: var(--sl-font-size-small);
      line-height: 1.4;
      color: var(--console-meta-color);
    }
    .card-meta {
      padding: 0.65rem 0 0.4rem;
    }
    .card-meta .origin {
      overflow-wrap: anywhere;
    }
    .card-status,
    .decision {
      display: inline-flex;
      align-items: center;
      gap: 0.3rem;
    }
    .card-status {
      overflow-wrap: anywhere;
    }
    .card-status::before {
      flex-shrink: 0;
      content: '';
      width: 0.4rem;
      height: 0.4rem;
      border-radius: 50%;
      background: currentColor;
    }
    .card-status.problem {
      color: var(--sl-color-danger-700);
    }
    .card-rules {
      padding-bottom: 0.75rem;
      font-size: var(--sl-font-size-x-small);
    }
    .server-card .section-toggle {
      border-top: 1px solid var(--console-hairline);
      justify-content: space-between;
      min-height: 44px;
      margin-inline: calc(-1 * var(--card-inset));
      padding: var(--sl-spacing-small) var(--card-inset);
      border-radius: 0 0 var(--console-card-radius) var(--console-card-radius);
      color: var(--console-body-color);
      font-size: var(--sl-font-size-small);
    }
    .server-card .section-toggle:hover {
      background: var(--console-hover-tint);
    }
    .server-panel {
      order: calc(var(--row) * 2 + 1);
      grid-column: 1 / -1;
      display: grid;
      grid-template-rows: 1fr;
      opacity: 1;
      transition:
        grid-template-rows var(--console-motion-duration)
          var(--console-motion-easing),
        opacity var(--console-motion-duration) var(--console-motion-easing);
    }
    .server-panel[hidden] {
      display: none;
    }
    .server-panel[inert] {
      grid-template-rows: 0fr;
      opacity: 0;
    }
    @starting-style {
      .server-panel {
        grid-template-rows: 0fr;
        opacity: 0;
      }
    }
    .panel-clip {
      overflow: hidden;
      min-height: 0;
    }
    .server-panel .panel-clip {
      margin-top: var(--sl-spacing-small);
      background: var(--console-surface);
      border: var(--console-card-border);
      border-radius: var(--console-card-radius);
    }
    .panel-title {
      margin: 0;
      padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      overflow-wrap: anywhere;
      box-shadow: inset 3px 0 var(--sl-color-primary-600);
      font-size: var(--sl-font-size-small);
      color: var(--console-body-color);
    }
    @media (prefers-reduced-motion: reduce) {
      .server-panel,
      .section-icon {
        transition: none !important;
      }
    }
    .connection {
      padding: 0.8rem 1rem;
    }
    .connection h2,
    .detail-heading h2 {
      margin: 0 0 0.4rem;
      font-size: 1rem;
    }
    .connection p {
      margin: 0.45rem 0;
      overflow-wrap: anywhere;
    }
    .executor-review {
      margin-top: var(--sl-spacing-medium);
      padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      border-inline-start: 3px solid var(--sl-color-primary-500);
      background: var(--console-hover-tint);
      font-size: var(--sl-font-size-small);
      overflow-wrap: anywhere;
    }
    .connection .facts {
      color: var(--console-meta-color);
    }
    .connection .problem {
      color: var(--sl-color-warning-700);
    }
    .detail-heading {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      padding: 0.8rem 1rem;
      gap: 0.75rem;
      justify-content: space-between;
    }
    .detail-heading sl-input {
      width: min(100%, 16rem);
    }
    .directory .section-actions sl-button::part(base),
    .detail .section-actions sl-button::part(base) {
      min-width: 2rem;
    }
    .detail .section-actions {
      margin-left: auto;
    }
    .detail .section-header {
      align-items: start;
      cursor: default;
    }
    .detail .connection {
      flex: 1;
      min-width: 0;
      padding: 0;
    }
    .detail .section-line {
      display: none;
    }
    .tool-group {
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: var(--sl-border-radius-medium);
      overflow: hidden;
      background: var(--sl-color-neutral-0);
    }
    .section-header {
      display: flex;
      align-items: center;
      padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      background: var(--sl-color-neutral-50);
      cursor: pointer;
      user-select: none;
      gap: var(--sl-spacing-small);
      position: relative;
    }
    .section-toggle {
      display: inline-flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      min-width: 0;
      padding: 0;
      border: 0;
      background: none;
      font: inherit;
      color: inherit;
      text-align: left;
      cursor: pointer;
    }
    .section-toggle[hidden] {
      display: none;
    }
    .section-toggle:focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: var(--sl-focus-ring-offset);
      border-radius: var(--sl-border-radius-small);
    }
    .section-icon {
      transition: transform 0.2s ease;
      color: var(--console-meta-color);
    }
    .section-icon.open {
      transform: rotate(90deg);
    }
    .section-title {
      font-weight: 600;
      color: var(--sl-color-neutral-900);
    }
    .section-meta {
      font-size: var(--sl-font-size-small);
      color: var(--console-meta-color);
      margin-left: var(--sl-spacing-medium);
    }
    .section-actions {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-x-small);
      margin-left: auto;
      background: var(--sl-color-neutral-50);
      padding-left: var(--sl-spacing-small);
    }
    .virtual-tool-list {
      height: min(60vh, 640px);
      overflow: auto;
    }
    .virtual-tool-list > tool-list-item {
      display: block;
      width: 100%;
    }
    .section-actions sl-icon-button {
      font-size: 1.1rem;
      color: var(--sl-color-neutral-600);
    }
    .section-actions sl-icon-button::part(base) {
      padding: 0.25rem;
    }
    .section-actions sl-icon-button:hover {
      color: var(--sl-color-primary-600);
    }
    .section-line {
      flex: 1;
    }
    .show-all {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      padding: 0.5rem 1rem;
      font-size: var(--console-text-meta, 13px);
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }

    .section-origin {
      font-size: var(--sl-font-size-small);
      color: var(--console-meta-color);
      white-space: nowrap;
    }
    .rule-sum {
      font-size: var(--sl-font-size-x-small);
      font-weight: 600;
      white-space: nowrap;
    }
    .rule-sum.deny {
      color: var(--sl-color-danger-700);
    }
    .rule-sum.require_approval {
      color: var(--sl-color-warning-700);
    }
    .rule-sum.allow {
      color: var(--sl-color-success-700);
    }
    .imported-servers {
      margin: 0;
      padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      list-style: none;
      font-size: var(--sl-font-size-small);
    }
    .imported-servers li {
      padding: 0.25rem 0;
    }
    .imported-servers code {
      color: var(--console-meta-color);
      margin-left: var(--sl-spacing-small);
      word-break: break-all;
    }
    .empty-result {
      padding: 2rem;
      text-align: center;
      color: var(--console-meta-color);
    }
    :host([data-narrow]) {
      .section-header,
      .section-toggle,
      .section-actions {
        flex-wrap: wrap;
      }
      .section-meta,
      .section-actions {
        margin-left: 0;
      }
    }
    @media (max-width: 600px) {
      .section-header {
        flex-wrap: wrap;
      }
      .section-toggle {
        flex-wrap: wrap;
      }
      .section-meta {
        margin-left: 0;
      }
      .section-actions {
        margin-left: 0;
        flex-wrap: wrap;
      }
    }

    .tool-list {
      display: flex;
      flex-direction: column;
      border-top: 1px solid var(--sl-color-neutral-200);
    }
    .tool-list > *:not(:last-child) {
      border-bottom: 1px solid var(--sl-color-neutral-200);
    }
  `;

  private _getToolGroups(): ToolGroup[] {
    const groups =
      this.family === 'native'
        ? this._getNativeToolGroups()
        : this._getMcpToolGroups();
    for (const group of groups) {
      group.collapsed = this._isCollapsed(group, groups);
    }
    return groups;
  }

  /**
   * Built-in is half unavailable tools on most accounts, so it starts closed
   * whenever the account has another server; unreachable imports start
   * closed too. Individual MCP servers open on request.
   */
  private _defaultCollapsed(group: ToolGroup, groups: ToolGroup[]): boolean {
    if (group.type === 'builtin') {
      return (
        this.serverDirectory || groups.some((other) => other.type !== 'builtin')
      );
    }
    return (
      this.serverDirectory ||
      group.type === 'imported' ||
      (group.type === 'mcp' && this.mode === 'global')
    );
  }

  private _isCollapsed(group: ToolGroup, groups: ToolGroup[]): boolean {
    if (this.detailView) return false;
    if (this.collapseByDefault) return this.collapsedGroups.has(group.id);
    // While searching or filtering, every section left on the page has a
    // match, so it opens, even if the user closed it on an earlier visit.
    if (this.filtered) return this.searchClosed.has(group.id);
    if (this.closedSections.includes(group.id)) return true;
    if (this.openSections.includes(group.id)) return false;
    return this._defaultCollapsed(group, groups);
  }

  private _getMcpToolGroups(): ToolGroup[] {
    const groups: ToolGroup[] = [];
    const tools = this.tools.filter((t) => t.source !== 'agent');

    // The user's own servers first, newest first so the one just added is
    // where the user looks; then what agent imports added.
    const origins = serverOrigins(
      this.mcpServers,
      this.agents,
      this.instanceHost
    );
    const servers = orderServers(this.mcpServers, origins);
    const toolsOf = (serverId: string) =>
      tools.filter((t) => t.source === 'mcp' && t.source_id === serverId);
    const unreachableByAgent = new Map<string, MCPServer[]>();
    for (const server of servers) {
      const origin = origins.get(server.id);
      if (!this.detailView && origin?.unreachable && origin.agent) {
        const list = unreachableByAgent.get(origin.agent) || [];
        list.push(server);
        unreachableByAgent.set(origin.agent, list);
        continue;
      }
      const serverTools = toolsOf(server.id);
      if (
        this.filtered &&
        serverTools.length === 0 &&
        !(
          this.matchServerNames &&
          server.name?.toLowerCase().includes(this.query.trim().toLowerCase())
        )
      )
        continue;
      groups.push({
        id: server.id,
        name: server.name || 'MCP server',
        type: 'mcp',
        server,
        origin,
        tools: serverTools,
        collapsed: false,
      });
    }
    // Servers an agent import added but Preloop cannot reach (a loopback or
    // placeholder URL) are one section per agent, so they do not read like
    // working servers and can go in one step.
    for (const [agent, agentServers] of unreachableByAgent) {
      const bundleTools = agentServers.flatMap((server) => toolsOf(server.id));
      if (this.filtered && bundleTools.length === 0) continue;
      groups.push({
        id: `imported:${agent}`,
        name: `Imported from ${agent}`,
        type: 'imported',
        servers: agentServers,
        origin: { kind: 'imported', agent, unreachable: true },
        tools: bundleTools,
        collapsed: false,
      });
    }

    const httpTools = tools.filter((t) => t.source === 'http');
    if (httpTools.length > 0) {
      groups.push({
        id: 'http',
        name: 'HTTP Tools',
        type: 'http',
        tools: httpTools,
        collapsed: false,
      });
    }

    const builtinTools = tools.filter((t) => t.source === 'builtin');
    if (builtinTools.length > 0 || this.mode === 'scoped') {
      // Only show Built-in by default if there are tools or in scoped mode (where we always might want to override)
      if (builtinTools.length > 0) {
        groups.push({
          id: 'builtin',
          name: 'Built-in',
          type: 'builtin',
          tools: builtinTools,
          collapsed: false,
        });
      }
    }

    return groups;
  }

  private _adapterGroupName(adapter: string | undefined): string {
    return nativeAdapterGroupName(adapter);
  }

  private _getNativeToolGroups(): ToolGroup[] {
    const groups: ToolGroup[] = [];
    const tools = this.tools.filter((t) => t.source === 'agent');
    const byAdapter = new Map<string, ToolWithRules[]>();

    for (const tool of tools) {
      const adapters =
        tool.adapters && tool.adapters.length > 0
          ? tool.adapters
          : [SEEN_FROM_AGENTS_LABEL];
      const seen = new Set<string>();
      for (const adapter of adapters) {
        const name = this._adapterGroupName(adapter);
        if (seen.has(name)) {
          continue;
        }
        seen.add(name);
        const list = byAdapter.get(name) || [];
        list.push(tool);
        byAdapter.set(name, list);
      }
    }

    const extraNames = [...byAdapter.keys()]
      .filter(
        (name) =>
          !(NATIVE_ADAPTER_LABELS as readonly string[]).includes(name) &&
          name !== SEEN_FROM_AGENTS_LABEL
      )
      .sort((a, b) => a.localeCompare(b));
    const order = [
      ...NATIVE_ADAPTER_LABELS,
      ...extraNames,
      SEEN_FROM_AGENTS_LABEL,
    ];

    for (const name of order) {
      const adapterTools = byAdapter.get(name);
      if (!adapterTools || adapterTools.length === 0) {
        continue;
      }
      const id = `agent:${name}`;
      groups.push({
        id,
        name,
        type: 'agent',
        tools: adapterTools,
        collapsed: false,
      });
    }

    return groups;
  }

  private _toggleGroup(group: ToolGroup) {
    const groupId = group.id;
    if (!this.collapseByDefault && this.filtered) {
      const closed = new Set(this.searchClosed);
      if (group.collapsed) closed.delete(groupId);
      else closed.add(groupId);
      this.searchClosed = closed;
      return;
    }
    if (!this.collapseByDefault) {
      const open = new Set(this.openSections);
      const closed = new Set(this.closedSections);
      if (group.collapsed) {
        closed.delete(groupId);
        open.add(groupId);
      } else {
        open.delete(groupId);
        closed.add(groupId);
      }
      this.openSections = [...open];
      this.closedSections = [...closed];
      this.dispatchEvent(
        new CustomEvent<ToolSectionsState>('sections-change', {
          detail: { open: this.openSections, closed: this.closedSections },
        })
      );
      return;
    }
    const updated = new Set(this.collapsedGroups);
    if (updated.has(groupId)) {
      updated.delete(groupId);
    } else {
      updated.add(groupId);
    }
    this.collapsedGroups = updated;
    this.pageIndex = 0;
    this._hasAutoCollapsed = true;
    try {
      sessionStorage.setItem(
        'preloopCollapsedGroups',
        JSON.stringify([...updated])
      );
    } catch {}
  }

  private _handleToggleExpand(e: CustomEvent) {
    const key = toolRowKey(e.detail.tool);
    const updated = new Set(this.expandedTools);
    if (updated.has(key)) {
      updated.delete(key);
    } else {
      updated.add(key);
    }
    this.expandedTools = updated;
    try {
      sessionStorage.setItem(
        'preloopExpandedTools',
        JSON.stringify([...updated])
      );
    } catch {}
  }

  /**
   * Deleting a server takes its tools and their access rules with it, and
   * agents calling those tools start failing, so the confirm says how much
   * goes before anything is sent.
   */
  private async _confirmDeleteServer(group: ToolGroup) {
    const toolCount = group.tools.length;
    const ruleCount = group.tools.reduce(
      (sum, tool) => sum + (tool.access_rules?.length ?? 0),
      0
    );
    const plural = (n: number, one: string, many: string) =>
      `${n} ${n === 1 ? one : many}`;
    const confirmed = await confirmDialog({
      title: 'Delete this MCP server?',
      message: `"${group.name}" will be removed with ${plural(
        toolCount,
        'tool',
        'tools'
      )} and ${plural(ruleCount, 'access rule', 'access rules')}. This cannot be undone.`,
      detail:
        'Agents that call these tools through Preloop will get an error until the server is added again.',
      confirmLabel: 'Delete server',
      variant: 'danger',
    });
    if (!confirmed) return;
    this.dispatchEvent(
      new CustomEvent('delete-server', {
        detail: group.id,
      })
    );
  }

  /**
   * Remove every unreachable server one agent import added, after one
   * confirm that names each of them.
   */
  private async _confirmRemoveImported(group: ToolGroup) {
    const servers = group.servers || [];
    const confirmed = await confirmDialog({
      title: `Remove ${servers.length} unreachable ${
        servers.length === 1 ? 'server' : 'servers'
      }?`,
      message: `${group.name}: ${servers
        .map((server) => `${server.name} (${server.url || 'no address'})`)
        .join(', ')}.`,
      detail:
        'Preloop cannot reach these addresses, so agents get no tools from them. Their tools and access rules are removed too.',
      confirmLabel: 'Remove all',
      variant: 'danger',
    });
    if (!confirmed) return;
    this.dispatchEvent(
      new CustomEvent<string[]>('delete-servers', {
        detail: servers.map((server) => server.id),
      })
    );
  }

  /** Where a server came from, said in the header. */
  private _originLabel(group: ToolGroup): string {
    if (group.type === 'builtin') return 'Built in';
    if (group.type !== 'mcp' || group.server?.is_shared) return '';
    return group.origin?.kind === 'imported'
      ? `Imported from ${group.origin.agent}`
      : group.server?.added_by
        ? `Added by ${group.server.added_by}`
        : '';
  }

  /** The rules in effect for a tool here: a scope's own, else the global. */
  private _effectiveRules(tool: ToolWithRules): AccessRuleSummary[] {
    return this.mode === 'scoped' && tool.name in this.scopedToolRules
      ? this.scopedToolRules[tool.name]
      : this.mode === 'global' && tool.caller_rules?.length
        ? [...tool.caller_rules, ...(tool.access_rules || [])]
        : tool.access_rules || [];
  }

  /** Enabled rules over every tool in the section, by action. */
  private _ruleSums(group: ToolGroup): Array<[string, number]> {
    const sums = new Map<string, number>();
    for (const tool of group.tools) {
      for (const rule of this._effectiveRules(tool)) {
        if (rule.is_enabled === false) continue;
        sums.set(rule.action, (sums.get(rule.action) || 0) + 1);
      }
    }
    return [...new Set(['deny', 'require_approval', 'allow', ...sums.keys()])]
      .filter((action) => sums.has(action))
      .map((action) => [action, sums.get(action)!]);
  }

  private _toolUsage(): Record<string, number> {
    const usage: Record<string, number> = {};
    for (const [name, stat] of Object.entries(this.toolStats)) {
      usage[name] = stat?.invocation_count || 0;
    }
    return usage;
  }

  /** Arrow keys move between rows; Enter on a row opens it. */
  private async _onRowKeydown(e: KeyboardEvent): Promise<void> {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const path = e.composedPath();
    const origin = path[0] as HTMLElement | undefined;
    // Inside an open row the arrows belong to its fields and menus.
    if (!origin?.classList?.contains('expand-toggle')) return;
    const rows = Array.from(this.renderRoot.querySelectorAll('tool-list-item'));
    const index = rows.findIndex((row) => path.includes(row));
    if (index < 0) return;
    const step = e.key === 'ArrowDown' ? 1 : -1;
    let next = rows[index + step];
    const host =
      rows[index].closest<VirtualizerHostElement>('.virtual-tool-list');
    const virtualizer = host?.[virtualizerRef];
    if (host && virtualizer && next?.parentElement !== host) {
      const target = Number(rows[index].getAttribute('data-row-index')) + step;
      const item = virtualizer.element(target);
      if (item) {
        e.preventDefault();
        item.scrollIntoView({ block: 'nearest' });
        await virtualizer.layoutComplete;
        next = host.querySelector(
          `tool-list-item[data-row-index="${target}"]`
        )!;
      }
    }
    if (!next) return;
    e.preventDefault();
    (
      next.shadowRoot?.querySelector('.expand-toggle') as HTMLElement | null
    )?.focus();
  }

  private _warningLabel(count: number): string {
    return `${count} warning${count === 1 ? '' : 's'}`;
  }

  /**
   * The rows a section lists: sorted, best search matches first, tools this
   * instance cannot serve folded under one line (unless that is all the
   * section has, as when the status filter asks for them), and at most
   * GROUP_TOOL_LIMIT until the user asks for all.
   */
  private _rowsFor(group: ToolGroup): {
    rows: ToolWithRules[];
    listed: number;
    folded: number;
  } {
    // Sort on the rules and switch state in effect here, then hand back
    // the original tool objects.
    const byKey = new Map(group.tools.map((tool) => [toolRowKey(tool), tool]));
    const matches =
      this.detailView && this.query.trim()
        ? group.tools.filter(
            (tool) => searchRank(tool, this.query, '') !== null
          )
        : group.tools;
    const sorted = sortTools(
      matches.map((tool) => ({
        ...tool,
        access_rules: this._effectiveRules(tool),
        is_enabled:
          this.mode === 'scoped' && tool.name in this.toolEnabledOverrides
            ? this.toolEnabledOverrides[tool.name]
            : tool.is_enabled,
      })),
      this.sort,
      this._toolUsage(),
      this.query,
      group.name
    ).map((tool) => byKey.get(toolRowKey(tool))!);
    const visible = sorted.filter(
      (tool) => tool.missing_tool || toolIsAvailable(tool)
    );
    const unavailable = sorted.filter(
      (tool) => !tool.missing_tool && !toolIsAvailable(tool)
    );
    const fold =
      unavailable.length > 0 &&
      visible.length > 0 &&
      !this.showUnavailable.has(group.id);
    const listed = fold ? visible : [...visible, ...unavailable];
    const rows =
      this.showAllGroups.has(group.id) || listed.length <= GROUP_TOOL_LIMIT
        ? listed
        : listed.slice(0, GROUP_TOOL_LIMIT);
    return {
      rows,
      listed: listed.length,
      folded: fold ? unavailable.length : 0,
    };
  }

  private _renderImportedServers(group: ToolGroup) {
    return html`<ul class="imported-servers" data-testid="imported-servers">
      ${(group.servers || []).map(
        (server) =>
          html`<li>
            ${server.name}<code>${server.url || 'no address'}</code>
          </li>`
      )}
    </ul>`;
  }

  private _connectionStatus(server: MCPServer): string {
    if (!server.status && this.serverStatusLoading) return 'Checking status…';
    const diagnostic = incompleteSignIn(server);
    if (diagnostic) return diagnostic;
    const signInStates: Record<string, string> = {
      connected: 'Connected',
      reconnect_required: 'Reconnect required',
      connecting: 'Connecting',
      disconnected: 'Disconnected',
    };
    return server.status === 'disabled'
      ? 'Disabled'
      : server.status === 'error'
        ? 'Cannot connect'
        : server.auth_type === 'oauth'
          ? signInStates[server.connection_state || 'disconnected'] ||
            'Disconnected'
          : server.status === 'active'
            ? 'Active'
            : 'Status unavailable';
  }

  /** Coverage describes what can be inspected, never what the policy grants. */
  private _renderExecutorReview(group: ToolGroup, readOnly: boolean) {
    const server = group.server;
    if (
      this.mode !== 'global' ||
      readOnly ||
      server?.status !== 'active' ||
      (server.auth_type === 'oauth' &&
        server.connection_state !== 'connected') ||
      !canReviewToolRule(this.permissions) ||
      !this.can('view_tools') ||
      !this.can('view_policies')
    )
      return nothing;
    const executors = group.tools.filter(
      (tool) =>
        tool.is_enabled &&
        !tool.missing_tool &&
        !tool.shadowed &&
        toolIsAvailable(tool) &&
        isUpstreamExecutor(tool)
    );
    if (!executors.length) return nothing;
    const button = html`<sl-button
      data-protect-executor
      size="small"
      aria-label=${'Protect scripts on ' + server.name}
      @click=${() => this.dispatchEvent(new CustomEvent('protect-executor', { detail: server.id }))}
      >Protect scripts</sl-button
    >`;
    if (this.serverDirectory) return button;
    return html`<div class="executor-review" data-executor-coverage>
      <strong>Script execution</strong>
      ${executors.map(
        (tool) =>
          html`<p>
            <code>${tool.name}</code> ·
            ${
              tool.inspection_profile === 'cloudflare' ||
              tool.inspection_profile === 'fetch' ||
              (tool.inspection_profile === undefined && tool.code_inspection)
                ? 'Preloop can identify supported requests in the source before forwarding it.'
                : 'Preloop cannot identify requests with the current settings. Require approval or block the call.'
            }
          </p>`
      )}
      <p>
        One decision covers the whole script. The provider runs it. Search has
        separate rules.
      </p>
      ${button}
    </div>`;
  }

  private _renderConnection(group: ToolGroup, readOnly: boolean) {
    const server = group.server;
    if (!server) return nothing;
    if (server.transport === 'runner')
      return html`<section class="connection" aria-label="Connection">
        <runner-server
          .server=${server}
          .manage=${!readOnly && this.can('manage_mcp_servers')}
          .edit=${!readOnly && this.can('edit_mcp_servers')}
        ></runner-server>
        ${this._renderExecutorReview(group, readOnly)}
      </section>`;
    const oauth = server.auth_type === 'oauth';
    const state = this._connectionStatus(server);
    let host = '';
    try {
      host = new URL(server.url).host;
    } catch {
      /* Shared servers omit their address. */
    }
    const method = (
      {
        oauth: 'Provider sign-in',
        bearer: 'API key',
        api_key: 'API key',
        basic: 'Username and password',
        none: 'No authentication',
      } as Record<string, string>
    )[server.auth_type];
    return html`<section class="connection" aria-label="Connection">
      ${
        server.connection_mode === 'per_member'
          ? html`${
                server.status !== 'disabled' && !server.is_shared
                  ? html`<upstream-connections
                      .serverId=${server.id}
                      .inventory=${this.mcpServers}
                    ></upstream-connections>`
                  : nothing
              }
              <h2>Discovery connection</h2>
              <p>This administrator connection lists tools for the account.</p>`
          : html`<h2>Connection</h2>`
      }
      <p>
        <strong
          >${server.connection_mode === 'per_member' ? 'Discovery · ' : ''}${state}</strong
        >
        ${method ? `· ${method}` : ''} ${host ? `· ${host}` : ''}
      </p>
      <p class="facts">
        ${
          group.origin?.kind === 'imported'
            ? `Imported from ${group.origin.agent}`
            : readOnly
              ? 'Shared server'
              : server.added_by
                ? `Added by ${server.added_by}`
                : 'Creator not recorded'
        }
        ${server.created_at ? html` · ${formatAbsoluteTime(server.created_at)}` : nothing}
        ${server.tool_prefix ? html` · Tool prefix <code>${server.tool_prefix}_</code>` : nothing}
        ${server.rest_api ? ` · REST API${server.rest_api.read_only ? ', read-only' : ''}` : nothing}
      </p>
      ${
        server.rest_api?.pending_review
          ? html`<p class="problem" data-testid="rest-api-pending">
              ${server.rest_api.pending_review === 1 ? '1 operation' : `${server.rest_api.pending_review} operations`}
              in the API document changed. Agents keep the reviewed ones until
              you choose Edit connection and save.
            </p>`
          : nothing
      }
      ${server.status === 'error' && !incompleteSignIn(server) ? html`<p class="problem">${withGuideLink(serverProblem(server) || 'Preloop could not reach this server. Check its address and authentication, then refresh its tools.')}</p>` : nothing}
      ${
        readOnly ||
        !canManageServer(
          this.permissions,
          this.memberId,
          server,
          'edit_mcp_servers'
        ) ||
        (server.connection_mode === 'per_member' && !this.canManageDiscovery)
          ? nothing
          : html`
              ${
                oauth && server.status !== 'disabled'
                  ? html`<sl-button
                      size="small"
                      ?disabled=${server.connection_state === 'connecting' && !incompleteSignIn(server)}
                      @click=${() => this.dispatchEvent(new CustomEvent('connect-oauth', { detail: server.id }))}
                    >
                      ${server.connection_mode === 'per_member' ? 'Sign in for discovery' : incompleteSignIn(server) ? 'Retry' : server.connection_state === 'disconnected' ? 'Sign in' : 'Reconnect'}</sl-button
                    >`
                  : nothing
              }
              <sl-button
                size="small"
                @click=${() => this.dispatchEvent(new CustomEvent('edit-server', { detail: server }))}
                >Edit connection</sl-button
              >
            `
      }
      ${this._renderExecutorReview(group, readOnly)}
    </section>`;
  }

  private _renderGroupActions(group: ToolGroup, readOnly: boolean) {
    if (
      group.type === 'builtin' &&
      this.mode === 'global' &&
      hasPermission(this.permissions, 'view_policies') &&
      hasPermission(this.permissions, 'manage_policies')
    ) {
      return html`<builtin-server-settings
        @click=${(event: Event) => event.stopPropagation()}
      ></builtin-server-settings>`;
    }
    const server = group.server;
    const discovery = server?.connection_mode === 'per_member';
    const canEdit =
      server?.transport !== 'runner' &&
      (!discovery || this.canManageDiscovery) &&
      canManageServer(
        this.permissions,
        this.memberId,
        server,
        'edit_mcp_servers'
      );
    const canScan =
      !server?.rest_api &&
      server?.status !== 'disabled' &&
      (!discovery || this.canManageDiscovery) &&
      canManageServer(
        this.permissions,
        this.memberId,
        server,
        'manage_mcp_servers'
      );
    return html` ${
      group.type === 'imported' &&
      this.mode === 'global' &&
      this.can('delete_mcp_servers')
        ? html`<div
            class="section-actions"
            @click=${(e: Event) => e.stopPropagation()}
          >
            <sl-button
              size="small"
              variant="text"
              data-testid="remove-unreachable"
              @click=${() => void this._confirmRemoveImported(group)}
            >
              <sl-icon slot="prefix" name="trash"></sl-icon>
              Remove all ${group.servers?.length ?? 0}
            </sl-button>
          </div>`
        : ''
    }
    ${
      group.type === 'mcp' &&
      server &&
      this.mode === 'global' &&
      !readOnly &&
      (canEdit ||
        canScan ||
        canManageServer(
          this.permissions,
          this.memberId,
          server,
          'delete_mcp_servers'
        ) ||
        canWriteToolRules(this.permissions))
        ? html`
            <div
              class="section-actions"
              @click=${(e: Event) => e.stopPropagation()}
            >
              <sl-dropdown hoist>
                <sl-button
                  slot="trigger"
                  data-server-actions=${group.id}
                  size="small"
                  aria-label=${`Actions for ${group.name}`}
                  title=${`Actions for ${group.name}`}
                  ><sl-icon
                    name="three-dots"
                    label=${`Actions for ${group.name}`}
                  ></sl-icon
                ></sl-button>
                <sl-menu>
                  ${
                    this.serverDirectory &&
                    canWriteToolRules(this.permissions) &&
                    this.serverAccess[group.id]
                      ? html`<sl-menu-item
                          class="server-access-action"
                          @click=${() => this.dispatchEvent(new CustomEvent('choose-access', { detail: group.id }))}
                          >Choose access</sl-menu-item
                        >`
                      : nothing
                  }
                  ${
                    canEdit &&
                    server.auth_type === 'oauth' &&
                    server.status !== 'disabled'
                      ? html`
                          <sl-menu-item
                            data-testid=${discovery ? 'discovery-connect' : 'oauth-connect'}
                            ?disabled=${server.connection_state === 'connecting' && !incompleteSignIn(server)}
                            @click=${() => this.dispatchEvent(new CustomEvent('connect-oauth', { detail: server.id }))}
                          >
                            ${discovery ? 'Sign in for discovery' : incompleteSignIn(server) ? 'Retry' : server.connection_state === 'connecting' ? 'Connecting…' : ['reconnect_required', 'connected'].includes(server.connection_state || '') ? 'Reconnect' : 'Connect'}
                          </sl-menu-item>
                          ${
                            server.connection_state &&
                            server.connection_state !== 'disconnected'
                              ? html` <sl-menu-item
                                  data-testid=${discovery ? 'discovery-disconnect' : 'oauth-disconnect'}
                                  @click=${() => this.dispatchEvent(new CustomEvent('disconnect-oauth', { detail: server.id }))}
                                >
                                  ${
                                    server.connection_state === 'connecting'
                                      ? discovery
                                        ? 'Cancel discovery sign-in'
                                        : 'Cancel connection'
                                      : discovery
                                        ? 'Disconnect discovery'
                                        : 'Disconnect'
                                  }
                                </sl-menu-item>`
                              : ''
                          }
                          <sl-menu-item
                            data-testid="oauth-register"
                            @click=${() => this.dispatchEvent(new CustomEvent('register-oauth', { detail: server.id }))}
                            >Register again</sl-menu-item
                          >
                        `
                      : ''
                  }
                  ${
                    canScan
                      ? html`<sl-menu-item
                          data-action="refresh"
                          aria-label="Refresh tools"
                          @click=${() => this.dispatchEvent(new CustomEvent('scan-server', { detail: group.id }))}
                          >Refresh tools</sl-menu-item
                        >`
                      : nothing
                  }
                  ${
                    canWriteToolRules(this.permissions) &&
                    this.readPresetServers.has(group.id)
                      ? html`<sl-menu-item
                          data-action="read-preset"
                          @click=${() => this.dispatchEvent(new CustomEvent('read-preset', { detail: group.id }))}
                          >Review server preset</sl-menu-item
                        >`
                      : nothing
                  }
                  ${
                    canWriteToolRules(this.permissions)
                      ? html`<sl-menu-item
                          data-action="suggest"
                          data-testid="suggest-server-rules"
                          @click=${() => this.dispatchEvent(new CustomEvent('suggest-rules', { detail: group.id }))}
                          >Write rules for multiple tools</sl-menu-item
                        >`
                      : nothing
                  }
                  ${
                    canEdit
                      ? html`<sl-menu-item
                          data-action="edit"
                          aria-label=${`Edit server ${group.name}`}
                          @click=${() => this.dispatchEvent(new CustomEvent('edit-server', { detail: server }))}
                          >${server?.rest_api ? 'Edit operations' : 'Edit server'}</sl-menu-item
                        >`
                      : nothing
                  }
                  ${
                    canWriteToolRules(this.permissions)
                      ? html`<sl-menu-item
                          data-action="add-rule"
                          @click=${(e: Event) => openRuleEditor(e.currentTarget as HTMLElement, undefined, undefined, { server: server.id })}
                          >Add a rule</sl-menu-item
                        >`
                      : nothing
                  }
                  ${
                    canManageServer(
                      this.permissions,
                      this.memberId,
                      server,
                      'delete_mcp_servers'
                    )
                      ? html`<sl-divider></sl-divider>
                          <sl-menu-item
                            data-action="delete"
                            aria-label=${`Delete server ${group.name}`}
                            @click=${() => void this._confirmDeleteServer(group)}
                            >Delete server</sl-menu-item
                          >`
                      : nothing
                  }
                </sl-menu>
              </sl-dropdown>
            </div>
          `
        : ''
    }`;
  }

  /** Whether the agent's tool sets leave this tool callable. */
  private _withinLimit(tool: ToolWithRules): boolean {
    if (!this.toolLimit || tool.source === 'agent') return true;
    this.limitKeys ??= new Set(
      this.toolLimit.tools.map((t) => `${t.server_id ?? ''}/${t.name}`)
    );
    const server = tool.source === 'mcp' ? (tool.source_id ?? '') : '';
    return this.limitKeys.has(`${server}/${tool.name}`);
  }

  private _limitName(): string {
    return this.toolLimit?.sets.join(' and ') || 'its tool set';
  }

  private _renderToolList(group: ToolGroup, readOnly: boolean) {
    const server = group.server;
    const { rows: visibleTools, listed, folded } = this._rowsFor(group);
    const renderTool = (tool: ToolWithRules, index: number) => {
      // determine rules
      const hasScopedRules = tool.name in this.scopedToolRules;
      const rules =
        this.mode === 'scoped' && hasScopedRules
          ? this.scopedToolRules[tool.name]
          : tool.access_rules || [];

      const rulesInherited = this.mode === 'scoped' && !hasScopedRules;
      const toolIsEnabled =
        this.mode === 'scoped' && tool.name in this.toolEnabledOverrides
          ? this.toolEnabledOverrides[tool.name]
          : tool.is_enabled;

      const rank = searchRank(tool, this.query, group.name);
      const expanded = this.expandedTools.has(toolRowKey(tool));
      return html`
        <tool-list-item
          data-row-index=${index}
          .detailView=${this.detailView}
          .highlight=${this.query.trim()}
          .matchNote=${
            !this._withinLimit(tool)
              ? `refused: outside ${this._limitName()}`
              : rank === DESCRIPTION_ONLY_RANK
                ? 'mentioned in description'
                : ''
          }
          .mode=${this.mode}
          .sharedServer=${readOnly}
          .readOnly=${readOnly || (this.mode === 'global' && !canWriteToolRules(this.permissions))}
          .tool=${{ ...tool, is_enabled: toolIsEnabled }}
          .usageStat=${this.toolStats[tool.name] || null}
          .accessRules=${rules}
          .rulesInherited=${rulesInherited}
          .mcpDefault=${this.mcpDefault}
          .accountAsksByDefault=${this.accountAsksByDefault}
          .policies=${this.approvalPolicies}
          .features=${this.features}
          .expanded=${expanded}
          @toggle-expand=${this._handleToggleExpand}
        >
          ${
            expanded &&
            this.detailView &&
            this.mode === 'global' &&
            !readOnly &&
            this.canManageDiscovery &&
            this.can('manage_account') &&
            tool.source_id &&
            tool.upstream_name &&
            isUpstreamExecutor(tool)
              ? html`<code-protection-preview
                  slot="caller-preview"
                  .toolId=${tool.source_id + '/' + tool.upstream_name}
                  .toolName=${tool.name}
                  .profile=${tool.inspection_profile}
                  .inspection=${tool.code_inspection === true}
                ></code-protection-preview>`
              : nothing
          }
        </tool-list-item>
      `;
    };

    return html` ${
        this.detailView
          ? html`<div class="detail-heading">
                <h2>Tools (${group.tools.length})</h2>
                <sl-input
                  size="small"
                  clearable
                  aria-label="Search this server’s tools"
                  placeholder="Search this server’s tools"
                  .value=${this.query}
                  @sl-input=${(e: Event) =>
                    this.dispatchEvent(
                      new CustomEvent('detail-search', {
                        detail: (e.target as HTMLInputElement).value,
                      })
                    )}
                ></sl-input>
              </div>
              ${this.query && !listed ? html`<p role="status">No tools match this search.</p>` : nothing}`
          : nothing
      }
      <div class="tool-list">
        ${
          group.type === 'mcp' && server?.warnings?.length
            ? html`<div
                class="server-warnings"
                role="note"
                data-testid="server-warnings"
                style="padding: var(--sl-spacing-small); color: var(--sl-color-warning-700); font-size: var(--sl-font-size-small);"
              >
                ${server.warnings.map(
                  (warning: string) => html`<div>${warning}</div>`
                )}
              </div>`
            : ''
        }
        ${group.type === 'imported' ? this._renderImportedServers(group) : ''}
        ${
          group.tools.length === 0 && group.type === 'imported'
            ? ''
            : group.tools.length === 0
              ? html`<div
                  style="padding: var(--sl-spacing-small); color: var(--console-meta-color); font-size: var(--sl-font-size-small);"
                >
                  No tools${this.filterText ? ' matching filter' : ''}.
                  ${
                    group.type === 'mcp' &&
                    this.mode === 'global' &&
                    !readOnly &&
                    this.can('manage_mcp_servers') &&
                    server?.status !== 'disabled' &&
                    (server?.connection_mode !== 'per_member' ||
                      this.canManageDiscovery) &&
                    canManageServer(
                      this.permissions,
                      this.memberId,
                      server,
                      'manage_mcp_servers'
                    )
                      ? html`<sl-button
                          size="small"
                          variant="text"
                          @click=${() =>
                            this.dispatchEvent(
                              new CustomEvent('scan-server', {
                                detail: group.id,
                              })
                            )}
                          >Scan for tools</sl-button
                        >`
                      : ''
                  }
                </div>`
              : visibleTools.length > GROUP_TOOL_LIMIT
                ? html`<div class="virtual-tool-list">
                    ${virtualize({
                      scroller: true,
                      items: visibleTools,
                      keyFunction: (tool) => toolRowKey(tool),
                      renderItem: renderTool,
                    })}
                  </div>`
                : repeat(visibleTools, (tool) => toolRowKey(tool), renderTool)
        }
        ${
          folded > 0
            ? html`<div class="show-all" data-testid="unavailable-fold">
                ${folded} not available on this instance.
                <sl-button
                  size="small"
                  variant="text"
                  @click=${() => {
                    this.showUnavailable = new Set([
                      ...this.showUnavailable,
                      group.id,
                    ]);
                  }}
                  >Show</sl-button
                >
              </div>`
            : ''
        }
        ${
          visibleTools.length < listed
            ? html`<div class="show-all" data-testid="show-all-tools">
                Showing ${visibleTools.length} of ${listed} tools.
                <sl-button
                  size="small"
                  variant="text"
                  @click=${() => {
                    this.showAllGroups = new Set([
                      ...this.showAllGroups,
                      group.id,
                    ]);
                  }}
                  >Show all ${listed}</sl-button
                >
              </div>`
            : ''
        }
      </div>`;
  }

  /** Keep rows mounted through the closing transition, including a quick reversal. */
  private async _togglePanel(group: ToolGroup, panelId: string): Promise<void> {
    const closing = !group.collapsed;
    if (closing) this.closingPanels.set(group.id, group);
    else this.closingPanels.delete(group.id);
    this._toggleGroup(group);
    if (!closing) return;
    await this.updateComplete;
    const panel = this.shadowRoot?.getElementById(panelId);
    // Reading layout starts any pending CSS transitions. Reduced motion and
    // an already-removed panel have no animations to wait for.
    panel?.getBoundingClientRect();
    await Promise.allSettled(
      (panel?.getAnimations() || []).map((animation) => animation.finished)
    );
    if (this.closingPanels.get(group.id) === group) {
      this.closingPanels.delete(group.id);
      this.requestUpdate();
    }
  }

  private _noRulesSummary(group: ToolGroup, readOnly: boolean): string {
    if (readOnly) return 'No rules: shared server policy';
    if (
      group.tools.some(
        (tool) => tool.approval_workflow_id || tool.has_approval_condition
      )
    ) {
      return 'No rules: tool approvals apply';
    }
    const defaults: Record<McpDefault, string> = {
      allow: 'allow by default',
      deny: 'deny by default',
      require_approval: 'require approval by default',
      approve_first_use: 'approve first use by default',
    };
    return `No rules: ${this.mcpDefault ? defaults[this.mcpDefault] : 'account default unavailable'}`;
  }

  private _renderServerCard(
    group: ToolGroup,
    index: number,
    readOnly: boolean,
    counts: ReturnType<typeof countTools>,
    ruleSums: Array<[string, number]>
  ) {
    const server = group.server;
    const origin = this._originLabel(group);
    const status =
      server?.transport === 'runner'
        ? runnerLabel(server)
        : server
          ? this._connectionStatus(server)
          : '';
    const name = html`${serverLogo(catalogIdForUrl(server?.url), group.name.charAt(0).toUpperCase())}
      <span class="section-title" title=${group.name}>${group.name}</span>`;
    const placement = styleMap({ '--index': String(index) });
    const panelId = `tools-${encodeURIComponent(group.id)}`;
    const mounted = !group.collapsed || this.closingPanels.has(group.id);
    const subject =
      group.type === 'imported'
        ? `${group.servers?.length ?? 0} unreachable servers`
        : `${counts.total} ${counts.total === 1 ? 'tool' : 'tools'}`;
    const action = `${group.collapsed ? 'Show' : 'Hide'} ${subject}`;
    return html`
      <article
        class="server-card"
        ?data-expanded=${!group.collapsed}
        style=${placement}
        aria-label=${group.name}
      >
        <div class="card-heading">
          ${
            server
              ? html`<a class="server-link" href=${serverLocation(group.id)}
                  >${name}</a
                >`
              : html`<span class="card-name">${name}</span>`
          }
          ${this._renderGroupActions(group, readOnly)}
        </div>
        <div class="card-meta">
          ${
            server?.connection_mode === 'per_member'
              ? html`<upstream-connections
                    .summary=${server}
                  ></upstream-connections>
                  ${server.status !== 'active' ? html`<span>Server · ${server.status}</span>` : nothing}`
              : server
                ? html`<span
                    role=${server.auth_type === 'oauth' ? 'status' : nothing}
                    class="card-status ${server.status === 'error' || status === 'Reconnect required' ? 'problem' : ''}"
                    data-testid=${server.status === 'error' ? 'server-error-state' : server.auth_type === 'oauth' ? 'oauth-connection-state' : nothing}
                    title=${serverProblem(server) || nothing}
                    >${status}</span
                  >`
                : nothing
          }
          ${
            server &&
            server.connection_mode !== 'per_member' &&
            incompleteSignIn(server) &&
            !readOnly &&
            this.mode === 'global' &&
            canManageServer(
              this.permissions,
              this.memberId,
              server,
              'edit_mcp_servers'
            )
              ? html`<sl-button
                  size="small"
                  @click=${() => this.dispatchEvent(new CustomEvent('connect-oauth', { detail: server.id }))}
                  >Retry</sl-button
                >`
              : nothing
          }
          ${readOnly ? html`<span>Shared server · read-only</span>` : nothing}
          ${origin && group.type !== 'builtin' ? html`<span class="origin">${origin}</span>` : nothing}
          <span data-testid="group-count"
            >${counts.enabled} of ${counts.total}
            enabled${counts.unavailable ? ` · ${counts.unavailable} unavailable` : ''}</span
          >
          ${server?.tool_prefix ? html`<span>Prefix <code>${server.tool_prefix}_</code></span>` : nothing}
          ${server?.warnings?.length ? html`<span data-testid="server-warning-badge">${this._warningLabel(server.warnings.length)}</span>` : nothing}
        </div>
        <div class="card-rules">
          ${
            ruleSums.length
              ? ruleSums.map(([action, count]) => {
                  const meta = ruleActionMeta(action);
                  return html`<span class="decision"
                    ><sl-icon name=${meta.icon} aria-hidden="true"></sl-icon
                    >${count} ${count === 1 ? 'rule' : 'rules'}:
                    ${meta.label.toLowerCase()}</span
                  >`;
                })
              : this._noRulesSummary(group, readOnly)
          }
          ${this._renderExecutorReview(group, readOnly)}
        </div>
        <button
          type="button"
          class="section-toggle"
          aria-label=${`${action} for ${group.name}`}
          aria-expanded=${String(!group.collapsed)}
          aria-controls=${panelId}
          @click=${() => this._togglePanel(group, panelId)}
        >
          ${action}<sl-icon
            class="section-icon ${group.collapsed ? '' : 'open'}"
            name="chevron-right"
            aria-hidden="true"
          ></sl-icon>
        </button>
      </article>
      <section
        id=${panelId}
        class="server-panel"
        style=${placement}
        aria-label=${`${group.name} tools`}
        ?hidden=${!mounted}
        ?inert=${group.collapsed}
      >
        ${
          mounted
            ? html`<div class="panel-clip">
                <h3 class="panel-title">${group.name} · ${subject}</h3>
                ${this._renderToolList(group, readOnly)}
              </div>`
            : nothing
        }
      </section>
    `;
  }

  private _renderToolGroup(group: ToolGroup, index: number) {
    const server = group.server;
    const readOnly =
      this.mode === 'global' && Boolean(server?.is_shared || server?.read_only);
    const isEnabled = (t: ToolWithRules) =>
      this.mode === 'scoped' && t.name in this.toolEnabledOverrides
        ? this.toolEnabledOverrides[t.name]
        : t.is_enabled;

    const counts = countTools(
      group.tools.map((t) => ({
        ...t,
        is_enabled: isEnabled(t) && this._withinLimit(t),
      }))
    );
    const limited = !!this.toolLimit && group.type !== 'agent';
    const ruleSums = this._ruleSums(group);

    if (this.serverDirectory) {
      return this._renderServerCard(group, index, readOnly, counts, ruleSums);
    }

    const origin = this._originLabel(group);
    return html`
      <div class="tool-group ${this.detailView ? 'detail' : ''}">
        <div
          class="section-header"
          @click=${() => {
            if (!this.detailView) this._toggleGroup(group);
          }}
        >
          ${this.detailView ? this._renderConnection(group, readOnly) : nothing}
          <button
            ?hidden=${this.detailView}
            type="button"
            class="section-toggle"
            aria-expanded=${group.collapsed ? 'false' : 'true'}
            @click=${(e: Event) => {
              e.stopPropagation();
              this._toggleGroup(group);
            }}
          >
            <sl-icon
              class="section-icon ${!group.collapsed ? 'open' : ''}"
              name="chevron-right"
              aria-hidden="true"
            ></sl-icon>
            <span class="section-title">${group.name}</span>
            ${origin ? html`<span class="section-origin">${origin}</span>` : ''}
            ${
              group.type === 'imported'
                ? html`<sl-badge
                    variant="warning"
                    data-testid="unreachable-badge"
                    >Unreachable</sl-badge
                  >`
                : ''
            }
            ${
              group.type === 'mcp' &&
              (server?.connection_mode === 'per_member' ||
                server?.auth_type !== 'oauth') &&
              server?.status === 'error'
                ? html`<sl-badge
                    variant="danger"
                    data-testid="server-error-state"
                    title=${serverProblem(server) || ''}
                    >${server.connection_mode === 'per_member' ? 'Server · error' : 'Cannot connect'}</sl-badge
                  >`
                : ''
            }
            ${readOnly ? html`<sl-badge variant="neutral">Shared server · read-only</sl-badge>` : ''}
            ${
              group.type === 'mcp' && server?.tool_prefix
                ? html`<span class="section-meta"
                    >prefix ${server.tool_prefix}_</span
                  >`
                : ''
            }
            ${
              group.type === 'mcp' && server?.warnings?.length
                ? html`<sl-badge
                    variant="warning"
                    pill
                    data-testid="server-warning-badge"
                    >${this._warningLabel(server.warnings.length)}</sl-badge
                  >`
                : ''
            }
            ${
              group.type === 'mcp' &&
              server?.auth_type === 'oauth' &&
              server.connection_mode !== 'per_member'
                ? html`<sl-badge
                    data-testid="oauth-connection-state"
                    role="status"
                    variant=${server.connection_state === 'connected' ? 'success' : server.connection_state === 'reconnect_required' ? 'warning' : 'neutral'}
                  >
                    ${incompleteSignIn(server) || ({ disconnected: 'Disconnected', connecting: 'Connecting', connected: 'Connected', reconnect_required: 'Reconnect required' } as Record<string, string>)[server.connection_state || 'disconnected']}
                  </sl-badge>`
                : ''
            }
            <span class="section-meta" data-testid="group-count">
              ${
                group.type === 'imported'
                  ? `${group.servers?.length ?? 0} unreachable ${
                      group.servers?.length === 1 ? 'server' : 'servers'
                    } · `
                  : ''
              }${
                group.type === 'imported' && counts.total === 0
                  ? 'no tools'
                  : `${counts.enabled} of ${counts.total} ${
                      limited
                        ? `allowed by ${this._limitName()}`
                        : group.type === 'agent'
                          ? 'allowed'
                          : 'enabled'
                    }`
              }${
                counts.unavailable > 0
                  ? ` · ${counts.unavailable} unavailable`
                  : ''
              }
            </span>
            ${ruleSums.map(
              ([action, n]) =>
                html`<span class="rule-sum ${action}"
                  >${n} ${n === 1 ? 'rule' : 'rules'}:
                  ${action === 'require_approval' ? 'require approval' : action}</span
                >`
            )}
          </button>
          ${
            !this.detailView &&
            this.mode === 'global' &&
            server?.connection_mode === 'per_member'
              ? html`<upstream-connections
                  .summary=${server}
                ></upstream-connections>`
              : nothing
          }
          <div class="section-line"></div>
          ${this._renderGroupActions(group, readOnly)}
        </div>

        ${
          this.serverAccess[group.id]
            ? html`<div class="server-access">
                <span>${this.serverAccess[group.id]}</span>
                <sl-button
                  size="small"
                  variant="text"
                  @click=${() => this.dispatchEvent(new CustomEvent('choose-access', { detail: group.id }))}
                  >Choose access</sl-button
                >
              </div>`
            : ''
        }
        ${group.collapsed ? nothing : this._renderToolList(group, readOnly)}
      </div>
    `;
  }

  /** Say what was searched, and offer the way back. */
  private _renderEmpty() {
    const query = this.query.trim();
    const message =
      this.filtered && query
        ? `No tools match "${query}".`
        : this.filtered
          ? 'No tools match these filters.'
          : this.family === 'native'
            ? 'No native tools match these filters.'
            : this.mode === 'global'
              ? 'No tools found. Add an MCP server to get started.'
              : 'No managed tools found for this scope.';
    return html`<div class="empty-result" data-testid="empty-result">
      ${message}
      ${
        this.filtered
          ? html`<sl-button
              size="small"
              variant="text"
              data-testid="empty-clear"
              @click=${() =>
                this.dispatchEvent(new CustomEvent('clear-filters'))}
              >Clear search and filters</sl-button
            >`
          : ''
      }
    </div>`;
  }

  render() {
    const allGroups = this._getToolGroups();
    // Page by server: a group is one row of the pager however many tools it
    // has, so a server's tools are never split across pages.
    const total = allGroups.length;
    const pageIndex =
      this.pageSize > 0
        ? Math.min(
            this.pageIndex,
            Math.max(0, Math.ceil(total / this.pageSize) - 1)
          )
        : 0;
    const start = pageIndex * this.pageSize;
    const groups =
      this.pageSize > 0
        ? allGroups.slice(start, start + this.pageSize)
        : allGroups;
    return html`
      ${
        this.serverDirectory && !this.mcpServers.length && !this.filtered
          ? html`<p class="empty-result">
              No external servers connected. Choose
              <strong>Add MCP server</strong> to connect your first one.
            </p>`
          : nothing
      }
      <div
        class="tool-groups ${this.serverDirectory ? 'directory' : ''}"
        @keydown=${this._onRowKeydown}
      >
        ${
          groups.length === 0
            ? this._renderEmpty()
            : repeat(
                groups,
                (group) => group.id,
                (group, index) => this._renderToolGroup(group, index)
              )
        }
      </div>
      ${
        this.pageSize > 0
          ? html`<table-pagination
              noun="servers"
              .pageSize=${this.pageSize}
              .pageSizes=${[this.pageSize]}
              .pageIndex=${pageIndex}
              .total=${total}
              .pageRows=${Math.min(this.pageSize, total - start)}
              @page-change=${(e: CustomEvent<{ pageIndex: number }>) => {
                this.pageIndex = e.detail.pageIndex;
              }}
            ></table-pagination>`
          : ''
      }
    `;
  }
}
