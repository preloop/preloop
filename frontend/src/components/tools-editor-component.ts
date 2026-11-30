import { LitElement, html, css } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import type { Tool, ApprovalWorkflow } from './tool-card';
import type { AccessRuleSummary } from './governance-rule-set-editor';
import type { RuleFormData } from './tool-rule-editor';
import type { GatewayUsageByTool } from '../types';
import './tool-list-item';
import '../table/table-pagination';
import { confirmDialog } from './confirm-dialog';

export type ToolWithRules = Omit<Tool, 'access_rules'> & {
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
  type: 'builtin' | 'mcp' | 'http' | 'agent';
  server?: any;
  tools: ToolWithRules[];
  collapsed: boolean;
}

/** Tools listed under one server before "Show all". */
const GROUP_TOOL_LIMIT = 25;

@customElement('tools-editor-component')
export class ToolsEditorComponent extends LitElement {
  @property({ type: Array }) tools: ToolWithRules[] = [];
  @property({ type: Array }) mcpServers: any[] = [];
  @property({ type: Object }) scopedToolRules: Record<
    string,
    AccessRuleSummary[]
  > = {};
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
  /** Servers whose long tool list the user asked to see in full. */
  @state() private showAllGroups: Set<string> = new Set();
  @state() private pageIndex = 0;
  private pageCatalogKey = '';

  @state() private expandedTools: Set<string> = new Set();
  @state() private collapsedGroups: Set<string> = new Set();
  private _hasAutoCollapsed = false;

  constructor() {
    super();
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
          ...group.tools.map((tool) => this._getToolKey(tool)),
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
    :host {
      display: block;
    }
    .tool-groups {
      display: flex;
      flex-direction: column;
      gap: var(--sl-spacing-medium);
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
      z-index: 2;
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

    .tool-list {
      display: flex;
      flex-direction: column;
      border-top: 1px solid var(--sl-color-neutral-200);
    }
    .tool-list > *:not(:last-child) {
      border-bottom: 1px solid var(--sl-color-neutral-200);
    }
  `;

  private _getToolKey(tool: {
    name: string;
    source: string;
    source_id?: string | null;
  }): string {
    return `${tool.name}-${tool.source}-${tool.source_id || 'none'}`;
  }

  private _getToolGroups(): ToolGroup[] {
    if (this.family === 'native') {
      return this._getNativeToolGroups();
    }
    return this._getMcpToolGroups();
  }

  private _getMcpToolGroups(): ToolGroup[] {
    const groups: ToolGroup[] = [];
    const tools = this.tools.filter((t) => t.source !== 'agent');

    // Newest server first, so the one just added is where the user looks.
    const servers = [...this.mcpServers].sort((a, b) =>
      (b.created_at || '').localeCompare(a.created_at || '')
    );
    for (const server of servers) {
      const serverTools = tools.filter(
        (t) => t.source === 'mcp' && t.source_id === server.id
      );
      if (this.filtered && serverTools.length === 0) continue;
      groups.push({
        id: server.id,
        name: server.name,
        type: 'mcp',
        server,
        tools: serverTools,
        collapsed: this.collapsedGroups.has(server.id),
      });
    }

    const httpTools = tools.filter((t) => t.source === 'http');
    if (httpTools.length > 0) {
      groups.push({
        id: 'http',
        name: 'HTTP Tools',
        type: 'http',
        tools: httpTools,
        collapsed: this.collapsedGroups.has('http'),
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
          collapsed: this.collapsedGroups.has('builtin'),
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
        collapsed: this.collapsedGroups.has(id),
      });
    }

    return groups;
  }

  private _toggleGroup(groupId: string) {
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
    const key = this._getToolKey(e.detail.tool);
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
        detail: group.server.id,
      })
    );
  }

  private _warningLabel(count: number): string {
    return `${count} warning${count === 1 ? '' : 's'}`;
  }

  private _renderToolGroup(group: ToolGroup, visibleTools = group.tools) {
    const readOnly =
      this.mode === 'global' &&
      Boolean(group.server?.is_shared || group.server?.read_only);
    const isEnabled = (t: ToolWithRules) =>
      this.mode === 'scoped' && t.name in this.toolEnabledOverrides
        ? this.toolEnabledOverrides[t.name]
        : t.is_enabled;

    const enabledCount = group.tools.filter(isEnabled).length;
    const totalCount = group.tools.length;

    return html`
      <div class="tool-group">
        <div class="section-header" @click=${() => this._toggleGroup(group.id)}>
          <!-- The whole header stays clickable for the mouse; this button is
               the keyboard and screen-reader way to open or close the group.
               It stops the click so the header does not toggle twice. -->
          <button
            type="button"
            class="section-toggle"
            aria-expanded=${group.collapsed ? 'false' : 'true'}
            @click=${(e: Event) => {
              e.stopPropagation();
              this._toggleGroup(group.id);
            }}
          >
            <sl-icon
              class="section-icon ${!group.collapsed ? 'open' : ''}"
              name="chevron-right"
              aria-hidden="true"
            ></sl-icon>
            <span class="section-title">${group.name}</span>
            ${readOnly ? html`<sl-badge variant="neutral">Shared server · read-only</sl-badge>` : ''}
            ${
              group.type === 'mcp' && group.server?.tool_prefix
                ? html`<span class="section-meta"
                    >prefix ${group.server.tool_prefix}_</span
                  >`
                : ''
            }
            ${
              group.type === 'mcp' && group.server?.warnings?.length
                ? html`<sl-badge
                    variant="warning"
                    pill
                    data-testid="server-warning-badge"
                    >${this._warningLabel(group.server.warnings.length)}</sl-badge
                  >`
                : ''
            }
            ${
              group.type === 'mcp' && group.server?.auth_type === 'oauth'
                ? html`<sl-badge
                    data-testid="oauth-connection-state"
                    role="status"
                    variant=${group.server.connection_state === 'connected' ? 'success' : group.server.connection_state === 'reconnect_required' ? 'warning' : 'neutral'}
                  >
                    ${({ disconnected: 'Disconnected', connecting: 'Connecting', connected: 'Connected', reconnect_required: 'Reconnect required' } as Record<string, string>)[group.server.connection_state || 'disconnected']}
                  </sl-badge>`
                : ''
            }
            <span class="section-meta">
              ${
                group.type === 'agent'
                  ? `${enabledCount}/${totalCount}`
                  : `${enabledCount}/${totalCount} enabled`
              }
            </span>
          </button>
          <div class="section-line"></div>
          ${
            group.type === 'mcp' &&
            group.server &&
            this.mode === 'global' &&
            !readOnly
              ? html`
                  <div
                    class="section-actions"
                    @click=${(e: Event) => e.stopPropagation()}
                  >
                    ${
                      group.server.auth_type === 'oauth'
                        ? html`
                            <sl-button
                              size="small"
                              data-testid="oauth-connect"
                              ?disabled=${group.server.connection_state === 'connecting'}
                              @click=${() => this.dispatchEvent(new CustomEvent('connect-oauth', { detail: group.server.id }))}
                            >
                              ${group.server.connection_state === 'connecting' ? 'Connecting…' : group.server.connection_state === 'reconnect_required' || group.server.connection_state === 'connected' ? 'Reconnect' : 'Connect'}
                            </sl-button>
                            ${
                              group.server.connection_state &&
                              group.server.connection_state !== 'disconnected'
                                ? html` <sl-button
                                    size="small"
                                    data-testid="oauth-disconnect"
                                    @click=${() => this.dispatchEvent(new CustomEvent('disconnect-oauth', { detail: group.server.id }))}
                                  >
                                    ${group.server.connection_state === 'connecting' ? 'Cancel connection' : 'Disconnect'}
                                  </sl-button>`
                                : ''
                            }
                          `
                        : ''
                    }
                    <sl-tooltip
                      content="Refresh tools: add new ones and update changed arguments"
                    >
                      <sl-icon-button
                        name="arrow-clockwise"
                        label="Refresh tools"
                        @click=${() =>
                          this.dispatchEvent(
                            new CustomEvent('scan-server', {
                              detail: group.server.id,
                            })
                          )}
                      ></sl-icon-button>
                    </sl-tooltip>
                    <sl-tooltip
                      content=${
                        this.hasDefaultAIModel
                          ? 'Suggest starter policy'
                          : 'Set a default AI model to suggest a starter policy'
                      }
                    >
                      <sl-icon-button
                        name="magic"
                        label="Suggest starter policy"
                        @click=${() =>
                          this.dispatchEvent(
                            new CustomEvent('suggest-starter-policy', {
                              detail: group.server.id,
                            })
                          )}
                      ></sl-icon-button>
                    </sl-tooltip>
                    <sl-tooltip
                      content=${
                        this.hasDefaultAIModel
                          ? 'Describe a rule for this server in your own words'
                          : 'Set a default AI model to describe rules in your own words'
                      }
                    >
                      <sl-icon-button
                        name="chat-left-text"
                        label=${`Describe a rule for ${group.name}`}
                        data-testid="describe-server-rule"
                        @click=${() =>
                          this.dispatchEvent(
                            new CustomEvent('describe-rule', {
                              detail: { serverName: group.server.name },
                              bubbles: true,
                              composed: true,
                            })
                          )}
                      ></sl-icon-button>
                    </sl-tooltip>
                    <sl-tooltip content="Edit server">
                      <sl-icon-button
                        name="pencil"
                        label=${`Edit server ${group.name}`}
                        @click=${() =>
                          this.dispatchEvent(
                            new CustomEvent('edit-server', {
                              detail: group.server,
                            })
                          )}
                      ></sl-icon-button>
                    </sl-tooltip>
                    <sl-tooltip content="Delete server">
                      <sl-icon-button
                        name="trash"
                        label=${`Delete server ${group.name}`}
                        @click=${() => void this._confirmDeleteServer(group)}
                      ></sl-icon-button>
                    </sl-tooltip>
                  </div>
                `
              : ''
          }
        </div>

        ${
          !group.collapsed
            ? html`
                <div class="tool-list">
                  ${
                    group.type === 'mcp' && group.server?.warnings?.length
                      ? html`<div
                          class="server-warnings"
                          role="note"
                          data-testid="server-warnings"
                          style="padding: var(--sl-spacing-small); color: var(--sl-color-warning-700); font-size: var(--sl-font-size-small);"
                        >
                          ${group.server.warnings.map(
                            (warning: string) => html`<div>${warning}</div>`
                          )}
                        </div>`
                      : ''
                  }
                  ${
                    group.tools.length === 0
                      ? html`<div
                          style="padding: var(--sl-spacing-small); color: var(--console-meta-color); font-size: var(--sl-font-size-small);"
                        >
                          No tools${this.filterText ? ' matching filter' : ''}.
                          ${
                            group.type === 'mcp' &&
                            this.mode === 'global' &&
                            !readOnly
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
                      : repeat(
                          visibleTools,
                          (tool) => this._getToolKey(tool),
                          (tool) => {
                            // determine rules
                            const hasScopedRules =
                              tool.name in this.scopedToolRules;
                            const rules =
                              this.mode === 'scoped' && hasScopedRules
                                ? this.scopedToolRules[tool.name]
                                : tool.access_rules || [];

                            const rulesInherited =
                              this.mode === 'scoped' && !hasScopedRules;
                            const toolIsEnabled =
                              this.mode === 'scoped' &&
                              tool.name in this.toolEnabledOverrides
                                ? this.toolEnabledOverrides[tool.name]
                                : tool.is_enabled;

                            return html`
                              <tool-list-item
                                .mode=${this.mode}
                                .readOnly=${readOnly}
                                .tool=${{ ...tool, is_enabled: toolIsEnabled }}
                                .usageStat=${this.toolStats[tool.name] || null}
                                .accessRules=${rules}
                                .rulesInherited=${rulesInherited}
                                .accountAsksByDefault=${
                                  this.accountAsksByDefault
                                }
                                .policies=${this.approvalPolicies}
                                .features=${this.features}
                                .expanded=${this.expandedTools.has(
                                  this._getToolKey(tool)
                                )}
                                @toggle-expand=${this._handleToggleExpand}
                              ></tool-list-item>
                            `;
                          }
                        )
                  }
                  ${
                    visibleTools.length < group.tools.length
                      ? html`<div class="show-all" data-testid="show-all-tools">
                          Showing ${visibleTools.length} of
                          ${group.tools.length} tools.
                          <sl-button
                            size="small"
                            variant="text"
                            @click=${() => {
                              this.showAllGroups = new Set([
                                ...this.showAllGroups,
                                group.id,
                              ]);
                            }}
                            >Show all ${group.tools.length}</sl-button
                          >
                        </div>`
                      : ''
                  }
                </div>
              `
            : ''
        }
      </div>
    `;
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
    const groups = (
      this.pageSize > 0
        ? allGroups.slice(start, start + this.pageSize)
        : allGroups
    ).map((group) => ({
      group,
      // A very long server lists its first tools and says how many more
      // there are, so the page stays short and the count stays honest.
      visibleTools:
        this.showAllGroups.has(group.id) ||
        group.tools.length <= GROUP_TOOL_LIMIT
          ? group.tools
          : group.tools.slice(0, GROUP_TOOL_LIMIT),
    }));
    return html`
      <div class="tool-groups">
        ${
          groups.length === 0
            ? html`<div
                style="padding: 2rem; text-align: center; color: var(--console-meta-color);"
              >
                ${
                  this.family === 'native'
                    ? 'No native tools match these filters.'
                    : this.mode === 'global'
                      ? 'No tools found. Add an MCP server to get started.'
                      : 'No managed tools found for this scope.'
                }
              </div>`
            : repeat(
                groups,
                (item) => item.group.id,
                (item) => this._renderToolGroup(item.group, item.visibleTools)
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
