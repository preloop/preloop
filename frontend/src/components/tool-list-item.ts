import { disclose } from '../console-motion';
import { toolLabel } from '../utils/tool-label';
import { canConfigureTool, canReviewToolRule } from '../utils/rule-authority';
import './tool-description';
import './tool-rule-ladder';
import { formatUsd, formatUsdExact } from '../utils/money';
import { LitElement, html, css, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import './governance-rule-set-editor';
import type { Tool, ApprovalWorkflow } from './tool-card';
import type { AccessRuleSummary } from './governance-rule-set-editor';
import type { GatewayUsageByTool, McpDefault } from '../types';
import { consoleDialogStyles } from '../styles/console-dialog';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { ruleActionMeta } from '../utils/rule-actions';
import { highlightParts, mcpDefaultText } from '../utils/tools-organisation';

@customElement('tool-list-item')
export class ToolListItem extends LitElement {
  @property({ type: Object }) tool!: Tool;
  @property({ type: Array }) accessRules: AccessRuleSummary[] = [];
  @property({ type: Array }) policies: ApprovalWorkflow[] = [];
  @property({ type: Object }) features: { [key: string]: boolean | string[] } =
    {};
  @property({ type: Boolean }) detailView = false;
  @property({ type: Boolean }) expanded = false;
  @property({ type: Boolean }) sharedServer = false;
  @property({ type: Boolean }) readOnly = false;
  @property({ type: String }) mode: 'global' | 'scoped' = 'global';
  @property({ type: Boolean }) rulesInherited = false;
  @property({ type: Object }) usageStat: GatewayUsageByTool | null = null;
  /** Search text to mark in the name and description. */
  @property({ type: String }) highlight = '';
  /** Why a search shows this row when its name does not match. */
  @property({ type: String }) matchNote = '';
  @property({ attribute: false }) mcpDefault: McpDefault | null = null;
  /**
   * Account default for native tool calls ("Ask a human before running").
   * `true` / `false` once the defaults have loaded; `null` while unread or
   * after a load failure. A native row with no rules of its own is governed
   * by this, so it must not claim "allowed" until the value is known.
   */
  @property({ attribute: false }) accountAsksByDefault: boolean | null = null;

  @state() private _showJustificationDialog = false;
  @state() private _savingJustification = false;
  @state() private _justificationError = '';
  private _justificationRevision = 0;
  private _stopJustification?: () => void;
  private _existingConfig?: string;
  /**
   * The settings menu mounts on first use. An sl-dropdown in every row made
   * rendering a long tool list grow with the square of its length (1,000
   * rows: 2.5 s with it, 0.16 s without).
   */
  @state() private _menuMounted = false;
  @state() private _justificationMode: string = 'inherit';

  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: block;
      }

      sl-dialog p {
        overflow-wrap: anywhere;
        margin-top: 0;
        color: var(--console-meta-color);
      }
      sl-dialog [role='alert'] {
        margin-top: var(--sl-spacing-medium);
        color: var(--sl-color-danger-600);
      }
      @media (pointer: coarse), (max-width: 767px) {
        sl-dialog[data-console-form] sl-radio::part(base),
        sl-dialog[data-console-form] sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }

      .tool-row {
        border-radius: var(--sl-border-radius-medium);
        overflow: hidden;
        transition: background 0.15s ease;
      }

      .tool-row.expanded {
        background: var(--sl-color-neutral-50);
      }

      .tool-row.disabled {
        opacity: 0.65;
      }

      .tool-header {
        display: flex;
        align-items: center;
        padding: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
        cursor: pointer;
        user-select: none;
        gap: var(--sl-spacing-small);
        min-height: 36px;
      }

      .tool-header:hover {
        background: var(--sl-color-neutral-50);
      }

      .sr-only {
        position: absolute;
        width: 1px;
        height: 1px;
        padding: 0;
        margin: -1px;
        overflow: hidden;
        clip: rect(0, 0, 0, 0);
        white-space: nowrap;
        border: 0;
      }

      .expand-toggle {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        flex-shrink: 0;
        padding: 2px;
        margin: -2px;
        border: 0;
        border-radius: var(--sl-border-radius-small);
        background: none;
        color: inherit;
        font: inherit;
        cursor: pointer;
      }

      .expand-toggle:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }

      .expand-icon {
        color: var(--console-meta-color);
        transition: transform 0.2s ease;
        flex-shrink: 0;
      }

      .expand-icon.open {
        transform: rotate(90deg);
      }

      .tool-name {
        font-weight: var(--sl-font-weight-semibold);
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-900);
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }

      mark {
        background: var(--sl-color-warning-200);
        color: inherit;
        border-radius: 2px;
      }

      .match-note {
        font-size: var(--sl-font-size-x-small);
        font-style: italic;
        color: var(--console-meta-color);
        white-space: nowrap;
      }

      .tool-description {
        font-size: var(--sl-font-size-x-small);
        color: var(--console-meta-color);
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        flex: 1;
      }

      .tool-badges {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-2x-small);
        flex-shrink: 0;
      }

      /* Which agents can call a native tool is a label, not a state, so it
         gets no box: a leading tag icon and the word, in meta colour. */
      .tag-chip::part(base) {
        background-color: transparent;
        color: var(--console-meta-color, var(--sl-color-neutral-500));
        border-width: 0;
        padding: 2px 0;
        text-transform: none;
        font-weight: var(--sl-font-weight-normal);
      }

      .tag-chip sl-icon {
        font-size: 13px;
        vertical-align: -2px;
        margin-right: 3px;
      }

      .usage-stat {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        white-space: nowrap;
        flex-shrink: 0;
      }

      .schema-tokens {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        white-space: nowrap;
        flex-shrink: 0;
        font-variant-numeric: tabular-nums;
      }

      .rule-summary {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-2x-small);
        flex-shrink: 0;
        font-size: var(--sl-font-size-x-small);
      }

      .rule-summary .rule-count {
        display: inline-flex;
        align-items: center;
        gap: 3px;
        padding: 2px 8px;
        border-radius: var(--sl-border-radius-pill);
        font-weight: 500;
      }

      /* Classes are the shared rule-action variants (utils/rule-actions.ts). */
      .rule-count.danger {
        background: var(--sl-color-danger-100);
        color: var(--sl-color-danger-700);
      }

      .rule-count.warning {
        background: var(--sl-color-warning-100);
        color: var(--sl-color-warning-700);
      }

      .rule-count.success {
        background: var(--sl-color-success-100);
        color: var(--sl-color-success-700);
      }

      .no-rules {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
      }

      .tool-toggle {
        display: flex;
        align-items: center;
        gap: 6px;
        flex-shrink: 0;
        margin-top: -3px;
        font-size: var(--sl-font-size-x-small);
        color: var(--sl-color-neutral-600);
      }

      .server-tool:not(.expanded)
        :is(
          .tool-description,
          .rule-summary,
          .tool-toggle,
          .tool-menu,
          .schema-tokens,
          .usage-stat
        ) {
        display: none;
      }
      .server-tool:not(.expanded) .tool-badges {
        flex-basis: auto;
      }

      /* Expanded content */
      .tool-content {
        padding: var(--sl-spacing-small) var(--sl-spacing-medium)
          var(--sl-spacing-medium);
      }

      .unsupported-overlay {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        font-style: italic;
      }

      /* Phone: the row header is one non-wrapping flex line, so the agent
         tags squeezed the tool name out of a 390px row (B-T4). The name
         keeps its content width and everything else wraps beneath it. */
      @media (max-width: 480px) {
        .tool-header {
          flex-wrap: wrap;
          row-gap: var(--sl-spacing-2x-small);
        }
        .expand-toggle {
          order: 0;
        }
        .tool-name {
          order: 1;
          flex: 0 0 auto;
          max-width: calc(100% - 120px);
        }
        .tool-toggle {
          order: 2;
          margin-left: auto;
        }
        /* MCP rows carry a three-dots menu after the toggle. Without an
           order it would default to 0 and sort ahead of the name. */
        .tool-menu {
          order: 2;
        }
        .tool-badges {
          order: 3;
          flex-basis: 100%;
          flex-wrap: wrap;
        }
        .tool-description {
          order: 4;
          flex-basis: 100%;
          white-space: normal;
        }
        .rule-summary {
          order: 5;
          flex-basis: 100%;
          flex-wrap: wrap;
        }
      }
    `,
  ];

  private _getRuleSummary() {
    const rules = [
      ...(this.mode === 'global' ? this.tool.caller_rules || [] : []),
      ...this.accessRules,
    ].filter((r) => r.is_enabled);
    const deny = rules.filter((r) => r.action === 'deny').length;
    const approval = rules.filter(
      (r) => r.action === 'require_approval'
    ).length;
    const allow = rules.filter((r) => r.action === 'allow').length;
    return { deny, approval, allow, total: rules.length };
  }

  private _marked(text: string) {
    if (!this.highlight) return text;
    return highlightParts(text, this.highlight).map((part) =>
      part.match ? html`<mark>${part.text}</mark>` : part.text
    );
  }

  private _toggleExpanded() {
    this.dispatchEvent(
      new CustomEvent('toggle-expand', {
        detail: { tool: this.tool },
        bubbles: true,
        composed: true,
      })
    );
  }

  private _isNativeTool(): boolean {
    return this.tool.source === 'agent';
  }

  private _toolSchema(): Record<string, unknown> | null {
    const schema = this.tool.schema;
    if (schema && typeof schema === 'object' && schema.properties) {
      return schema;
    }
    if (this.tool.parameters) {
      return { type: 'object', properties: this.tool.parameters };
    }
    return schema || null;
  }

  private _handleToggleEnabled(e: Event) {
    e.stopPropagation();
    if (this.readOnly) return;
    const checked = (e.target as HTMLInputElement).checked;
    // Native rows use a Blocked switch (inverse of is_enabled).
    const isEnabled = this._isNativeTool() ? !checked : checked;
    this.dispatchEvent(
      new CustomEvent('toggle-enabled', {
        detail: { tool: this.tool, isEnabled },
        bubbles: true,
        composed: true,
      })
    );
  }

  private _revertToGlobal() {
    if (this.readOnly) return;
    this.dispatchEvent(
      new CustomEvent('revert-tool', {
        detail: { tool: this.tool },
        bubbles: true,
        composed: true,
      })
    );
  }

  private _handleSaveRule(e: CustomEvent) {
    e.stopPropagation();
    if (this.readOnly) {
      e.detail.reject?.('Shared server configuration is read-only.');
      return;
    }
    const { existingRule, formData, resolve, reject } = e.detail;
    this.dispatchEvent(
      new CustomEvent('save-rule', {
        detail: {
          tool: this.tool,
          existingRule,
          formData,
          resolve,
          reject,
        },
        bubbles: true,
        composed: true,
      })
    );
  }

  private _handleWorkflowCreated() {
    // Bubble up to tools-view to refresh the policies list
    this.dispatchEvent(
      new CustomEvent('workflow-created', {
        bubbles: true,
        composed: true,
      })
    );
  }

  private _handleDeleteRule(rule: AccessRuleSummary) {
    if (this.readOnly) return;
    this.dispatchEvent(
      new CustomEvent('delete-rule', {
        detail: {
          tool: this.tool,
          rule,
        },
        bubbles: true,
        composed: true,
      })
    );
  }

  /**
   * What happens to a call when the tool carries no rule of its own. Native
   * tools fall through to the account default, so "No rules" alone (or
   * "allow all") states the wrong policy whenever that default is on.
   * Returns null when the default is unread so the row claims nothing.
   */
  private _noRulesEffect(): string | null {
    if (!this.tool.is_enabled) {
      return 'blocked';
    }
    if (this._isNativeTool()) {
      if (this.accountAsksByDefault === null) {
        return null;
      }
      if (this.accountAsksByDefault) {
        return 'asks a human (account default)';
      }
    }
    return 'allowed';
  }

  /** A shared server or an unread account policy cannot promise an outcome. */
  private _mcpNoRulesEffect(): string | null {
    if (
      this.tool.missing_tool ||
      this.tool.shadowed ||
      this.tool.is_supported === false
    )
      return 'This tool is unavailable.';
    if (!this.tool.is_enabled) return 'This tool is disabled.';
    if (this.readOnly || this.mode !== 'global') return null;
    if (this.tool.approval_workflow_id) return 'This tool requires approval.';
    return this.mcpDefault ? mcpDefaultText(this.mcpDefault) : null;
  }

  private _renderRuleSummaryBadges() {
    if (this.tool.gateway_block)
      return html`<span class="no-rules"
        >Blocked · ${this.tool.gateway_block}</span
      >`;
    const summary = this._getRuleSummary();

    if (summary.total === 0) {
      if (this.tool.source === 'mcp') {
        const effect = this._mcpNoRulesEffect();
        return html`<span class="no-rules"
          >${effect ? `No active rules. ${effect}` : 'No active rules'}</span
        >`;
      }
      if (this._isNativeTool()) {
        const effect = this._noRulesEffect();
        return html`<span class="no-rules"
          >${effect ? `No rules · ${effect}` : 'No rules'}</span
        >`;
      }
      if (this.tool.is_enabled) {
        return html`<span class="no-rules">No rules (allow all)</span>`;
      }
      return html`<span class="no-rules">No rules</span>`;
    }

    // Same order, words, icons and colours as the rule list and Policies
    // (utils/rule-actions.ts): require approval is amber everywhere.
    const counts: Array<[string, number]> = [
      ['deny', summary.deny],
      ['require_approval', summary.approval],
      ['allow', summary.allow],
    ];
    return html`${counts.map(([action, count]) => {
      if (count === 0) return '';
      const meta = ruleActionMeta(action);
      const rulesWord = count === 1 ? 'rule' : 'rules';
      // One rule with its own words names what it does ("refunds require
      // human approval"); otherwise the pill counts rules, grammatically.
      const only = this.accessRules.filter(
        (r) => r.is_enabled && r.action === action
      );
      const named = count === 1 ? only[0]?.description?.trim() : '';
      const words =
        named || `${count} ${rulesWord}: ${meta.label.toLowerCase()}`;
      return html`<span
        class="rule-count ${meta.variant}"
        data-action=${action}
        title=${`${count} ${meta.label.toLowerCase()} ${rulesWord}`}
        ><sl-icon
          name=${meta.icon}
          style="font-size: 0.8em;"
          aria-hidden="true"
        ></sl-icon>
        ${words}</span
      >`;
    })}`;
  }

  private async _mountMenu(e: Event) {
    e.stopPropagation();
    this._menuMounted = true;
    await this.updateComplete;
    const dropdown = this.renderRoot.querySelector('sl-dropdown') as
      | (HTMLElement & {
          show(): Promise<void>;
          updateComplete?: Promise<unknown>;
        })
      | null;
    await dropdown?.updateComplete;
    await dropdown?.show();
    (
      this.renderRoot.querySelector('sl-menu-item') as HTMLElement | null
    )?.focus();
  }

  private get ruleReadOnly(): boolean {
    const session = currentConsoleSession();
    return (
      this.readOnly ||
      !!(
        this.detailView &&
        session?.enabled &&
        !canReviewToolRule(session.permissions)
      )
    );
  }

  private get _canSetJustification(): boolean {
    const session = currentConsoleSession();
    return (
      !this.readOnly &&
      !this.sharedServer &&
      this.mode === 'global' &&
      !this._isNativeTool() &&
      (session?.enabled
        ? canConfigureTool(session.permissions)
        : hasPermission(session?.permissions, 'manage_tools'))
    );
  }

  protected willUpdate(changes: PropertyValues<this>): void {
    if (!this._showJustificationDialog && !this._savingJustification) return;
    const previous = changes.get('tool');
    if (
      !this._canSetJustification ||
      (previous &&
        (previous.source !== this.tool.source ||
          previous.source_id !== this.tool.source_id ||
          previous.name !== this.tool.name ||
          previous.upstream_name !== this.tool.upstream_name ||
          previous.config_id !== this.tool.config_id))
    )
      this._closeJustification();
  }

  disconnectedCallback(): void {
    this._closeJustification();
    super.disconnectedCallback();
  }

  private _closeJustification(): void {
    this._stopJustification?.();
    this._stopJustification = undefined;
    this._justificationRevision++;
    this._existingConfig = undefined;
    this._savingJustification = false;
    this._justificationError = '';
    this._showJustificationDialog = false;
  }

  private _openJustificationDialog(): void {
    if (!this._canSetJustification || this._showJustificationDialog) return;
    this._justificationMode = this.tool.justification_mode || 'inherit';
    this._showJustificationDialog = true;
    this._stopJustification = currentConsoleSession()?.cache.onDispose(() =>
      this._closeJustification()
    );
  }

  private async _saveJustificationMode(): Promise<void> {
    if (!this._canSetJustification || this._savingJustification) return;
    const revision = this._justificationRevision;
    const tool = this.tool;
    const configId = tool.config_id || this._existingConfig;
    const justification_mode =
      this._justificationMode === 'inherit' ? null : this._justificationMode;
    this._savingJustification = true;
    this._justificationError = '';
    try {
      const { updateToolConfiguration, createToolConfiguration } =
        await import('../api');
      if (
        revision !== this._justificationRevision ||
        !this._canSetJustification
      )
        return;
      const result = configId
        ? await updateToolConfiguration(configId, { justification_mode })
        : await createToolConfiguration({
            tool_name: tool.name,
            upstream_name: tool.upstream_name,
            mcp_server_id: tool.source_id,
            account_id: '',
            tool_source: tool.source || 'builtin',
            is_enabled: tool.is_enabled !== false,
            justification_mode,
          });
      if (
        revision !== this._justificationRevision ||
        !this._canSetJustification
      )
        return;
      if (
        typeof result?.id !== 'string' ||
        !result.id ||
        (configId && result.id !== configId) ||
        (result.tool_source && result.tool_source !== tool.source) ||
        (tool.source === 'mcp' &&
          result.mcp_server_id &&
          result.mcp_server_id !== tool.source_id) ||
        result.managed_agent_id
      )
        throw new Error('Unconfirmed tool');
      // Create can return an existing configuration. Only an explicit retry
      // may change that configuration, and only the requested field.
      this._existingConfig = result.id;
      if (result.justification_mode !== justification_mode) {
        this._justificationError =
          'The saved setting differs from your choice. Retry to save your choice for this tool.';
        return;
      }
      this.tool = { ...this.tool, config_id: result.id, justification_mode };
      this._closeJustification();
      this.dispatchEvent(
        new CustomEvent('tool-updated', { bubbles: true, composed: true })
      );
    } catch {
      if (revision === this._justificationRevision)
        this._justificationError =
          'Could not confirm the setting for this tool. Check your access and retry.';
    } finally {
      if (revision === this._justificationRevision)
        this._savingJustification = false;
    }
  }

  private _emptyRulesMessage(): string {
    if (this.tool.source === 'mcp') {
      const effect = this._mcpNoRulesEffect();
      return effect
        ? `No access rules configured. ${effect}`
        : 'No access rules configured.';
    }
    if (!this.tool.is_enabled) {
      return 'No access rules configured. All calls to this tool are blocked (tool disabled).';
    }
    if (this._isNativeTool() && this.accountAsksByDefault === null) {
      return 'No access rules configured.';
    }
    if (this._isNativeTool() && this.accountAsksByDefault) {
      return 'No access rules configured. Calls to this tool ask a human first, from the account default.';
    }
    return 'No access rules configured. All calls to this tool are allowed.';
  }

  private _renderExpandedContent() {
    return html`
      <div class="tool-content">
        ${this.detailView ? html`<p>Tool ID <code>${this.tool.name}</code></p>` : ''}
        ${
          this.mode === 'scoped' && !this.readOnly
            ? this.rulesInherited
              ? html`
                  <sl-alert
                    variant="primary"
                    open
                    style="margin-bottom: var(--sl-spacing-medium);"
                  >
                    <sl-icon slot="icon" name="info-circle"></sl-icon>
                    <strong>Inherited Configuration</strong><br />
                    These rules are inherited from the global API Catalog.
                    Saving any changes or toggling this tool will create an
                    override specific to this agent.
                  </sl-alert>
                `
              : html`
                  <sl-button
                    variant="warning"
                    outline
                    size="small"
                    @click=${this._revertToGlobal}
                    style="margin-bottom: var(--sl-spacing-medium);"
                  >
                    <sl-icon
                      slot="prefix"
                      name="arrow-counterclockwise"
                    ></sl-icon>
                    Restore global settings
                  </sl-button>
                `
            : ''
        }
        ${
          this.tool.description
            ? html`<div
                style="font-size: var(--sl-font-size-x-small); color: var(--sl-color-neutral-600); margin-bottom: var(--sl-spacing-small);"
              >
                <tool-description
                  .description=${this.tool.description}
                  .toolName=${this.tool.name}
                ></tool-description>
              </div>`
            : ''
        }
        <slot name="caller-preview"></slot>
        ${
          this.mode === 'global'
            ? html`<tool-rule-ladder
                .tool=${{ ...this.tool, access_rules: this.accessRules }}
                .workflows=${this.policies}
                .readOnly=${this.ruleReadOnly}
                .sharedServer=${this.sharedServer}
                .mcpDefault=${this.mcpDefault}
                .nativeDefault=${this.accountAsksByDefault}
              ></tool-rule-ladder>`
            : html`<governance-rule-set-editor
                .builtin=${this.tool.source === 'builtin'}
                .readOnly=${this.readOnly}
                .toolName=${this.tool.name}
                .serverName=${this.tool.source === 'mcp' ? this.tool.source_name : ''}
                .serverId=${this.tool.source === 'mcp' ? this.tool.source_id || '' : ''}
                .freeFormCode=${this.tool.free_form_code === true}
                .toolSchema=${this._toolSchema()}
                .rules=${this.accessRules}
                .workflows=${this.policies}
                .features=${this.features}
                .emptyMessage=${this._emptyRulesMessage()}
                @save-rule=${this._handleSaveRule}
                @delete-rule=${(event: CustomEvent) => {
                  // Re-dispatched with the tool attached; letting the editor's own
                  // composed event through as well asked to delete the rule twice.
                  event.stopPropagation();
                  this._handleDeleteRule(event.detail.rule);
                }}
                @reorder-rules=${(event: CustomEvent) => {
                  event.stopPropagation();
                  if (this.readOnly) return;
                  this.dispatchEvent(
                    new CustomEvent('reorder-rules', {
                      detail: {
                        tool: this.tool,
                        reorderedRules: event.detail.reorderedRules,
                      },
                      bubbles: true,
                      composed: true,
                    })
                  );
                }}
                @workflow-created=${this._handleWorkflowCreated}
              ></governance-rule-set-editor>`
        }
      </div>
    `;
  }

  render() {
    const isUnsupported = this.tool.is_supported === false;

    return html`
      <div
        class="tool-row ${this.detailView ? 'server-tool' : ''} ${this.expanded ? 'expanded' : ''} ${
          !this.tool.is_enabled ? 'disabled' : ''
        }"
      >
        <div class="tool-header" @click=${this._toggleExpanded}>
          <!-- The row stays clickable for the mouse; this button is how a
               keyboard or screen-reader user opens the rules. It stops the
               click so the row does not toggle twice. -->
          <button
            type="button"
            class="expand-toggle"
            aria-expanded=${this.expanded ? 'true' : 'false'}
            aria-label=${`${this.detailView ? 'Details' : 'Rules'} for ${toolLabel(this.tool)}`}
            @click=${(e: Event) => {
              e.stopPropagation();
              this._toggleExpanded();
            }}
          >
            <sl-icon
              class="expand-icon ${this.expanded ? 'open' : ''}"
              name="chevron-right"
              aria-hidden="true"
            ></sl-icon>
          </button>

          <span class="tool-name">${this._marked(toolLabel(this.tool))}</span>

          <div class="tool-badges">
            ${
              this._isNativeTool()
                ? (this.tool.adapters || []).map(
                    (adapter) =>
                      html`<sl-badge class="tag-chip" variant="neutral" pill
                        ><sl-icon name="tag"></sl-icon>${adapter}</sl-badge
                      >`
                  )
                : ''
            }
            ${
              typeof this.tool.schema_tokens_estimate === 'number' &&
              this.tool.schema_tokens_estimate > 0
                ? html`<sl-tooltip
                    content="Estimated schema tokens added to every agent request that advertises this tool (includes justification parameters when configured)"
                  >
                    <span class="schema-tokens"
                      >~${this.tool.schema_tokens_estimate.toLocaleString()}
                      tokens/request</span
                    >
                  </sl-tooltip>`
                : ''
            }
            ${
              this.usageStat &&
              (this.usageStat.invocation_count > 0 ||
                this.usageStat.estimated_schema_cost > 0)
                ? html`<sl-tooltip
                    content=${`${this.usageStat.invocation_count} invocations · ${formatUsdExact(this.usageStat.estimated_schema_cost)} schema cost (30d)`}
                  >
                    <span class="usage-stat"
                      >${this.usageStat.invocation_count} calls ·
                      ${html`<span title=${formatUsdExact(this.usageStat.estimated_schema_cost)}>${formatUsd(this.usageStat.estimated_schema_cost)}</span>`}</span
                    >
                  </sl-tooltip>`
                : ''
            }
            ${
              this.tool.shadowed
                ? html`<sl-tooltip
                    content=${
                      (this.tool.warnings || []).join(' ') ||
                      'An older MCP server exposes the same tool name.'
                    }
                  >
                    <sl-badge
                      class="shadowed-badge"
                      variant="warning"
                      pill
                      data-testid="tool-shadowed-badge"
                      >Shadowed</sl-badge
                    >
                  </sl-tooltip>`
                : ''
            }
            ${
              isUnsupported
                ? html`<sl-tooltip
                    content=${
                      this.tool.unsupported_reason ||
                      'This tool is currently unavailable'
                    }
                  >
                    <sl-badge variant="neutral" pill>Unavailable</sl-badge>
                  </sl-tooltip>`
                : ''
            }
          </div>

          ${
            this.matchNote
              ? html`<span class="match-note" data-testid="match-note"
                  >${this.matchNote}</span
                >`
              : ''
          }
          ${
            this.detailView
              ? html`<span class="tool-description"></span>`
              : html`<tool-description
                  class="tool-description"
                  .highlight=${this.highlight}
                  .description=${this.tool.description}
                  .toolName=${this.tool.name}
                ></tool-description>`
          }

          <div class="rule-summary">
            ${
              this.rulesInherited
                ? html`<sl-badge
                    variant="neutral"
                    style="font-size: 0.7em; margin-right: 4px;"
                    >Inherited</sl-badge
                  >`
                : ''
            }
            ${this._renderRuleSummaryBadges()}
          </div>

          <div class="tool-toggle" @click=${(e: Event) => e.stopPropagation()}>
            <sl-switch
              aria-label="Tool availability"
              size="small"
              ?checked=${
                this._isNativeTool()
                  ? !this.tool.is_enabled
                  : this.tool.is_enabled
              }
              ?disabled=${isUnsupported || this.readOnly}
              @sl-change=${this._handleToggleEnabled}
              ><span
                class="switch-label ${this._isNativeTool() ? '' : 'sr-only'}"
                >${
                  // The two tabs keep their own polarity (native rows switch
                  // a block on, MCP rows switch the tool on), so each switch
                  // says what "on" means rather than leaving one unlabelled.
                  // MCP rows carry it for assistive tech only: a visible
                  // "Enabled" beside every switch, on or off, read as a
                  // status and was wrong for every disabled tool.
                  this._isNativeTool() ? 'Block' : 'Enabled'
                }</span
              ><span class="sr-only"> ${toolLabel(this.tool)}</span></sl-switch
            >
          </div>

          ${
            !this._canSetJustification
              ? ''
              : html`
                  <div
                    class="tool-menu"
                    @click=${(e: Event) => e.stopPropagation()}
                  >
                    ${
                      this._menuMounted
                        ? html`<sl-dropdown>
                            <sl-icon-button
                              slot="trigger"
                              name="three-dots-vertical"
                              label="Tool settings"
                              style="font-size: 1.2rem;"
                            ></sl-icon-button>
                            <sl-menu>
                              <sl-menu-item
                                @click=${() => this._openJustificationDialog()}
                              >
                                <sl-icon
                                  slot="prefix"
                                  name="shield-shaded"
                                ></sl-icon>
                                Justification settings
                              </sl-menu-item>
                            </sl-menu>
                          </sl-dropdown>`
                        : html`<sl-icon-button
                            name="three-dots-vertical"
                            label="Tool settings"
                            aria-haspopup="menu"
                            style="font-size: 1.2rem;"
                            @click=${this._mountMenu}
                          ></sl-icon-button>`
                    }
                  </div>
                `
          }
        </div>

        ${disclose(this.expanded, () => this._renderExpandedContent())}
      </div>

      ${this._showJustificationDialog ? this._renderJustificationDialog() : ''}
    `;
  }

  /**
   * Rendered only while open: a closed dialog, radio group and their
   * shadow roots in every row made a long tool list render in time that
   * grew with the square of its length.
   */
  private _renderJustificationDialog(): unknown {
    const modern = currentConsoleSession()?.enabled;
    return html`
      <sl-dialog
        label="Justification Settings"
        open
        ?data-console-form=${modern}
        @sl-request-close=${(event: Event) => {
          if (this._savingJustification) event.preventDefault();
        }}
        @sl-after-hide=${this._closeJustification}
      >
        ${
          modern
            ? html`<p>
                This setting applies only to
                <strong>${toolLabel(this.tool)}</strong>. Choose
                <strong>Use account default</strong> to remove the override.
              </p>`
            : html`<p>
                Configure whether agents must provide justification when calling
                this tool. Justification is used for auditing and approval
                routes.
              </p>`
        }
        <sl-radio-group
          label="Justification requirement"
          .value=${this._justificationMode}
          ?inert=${this._savingJustification}
          @sl-change=${(e: Event) => {
            if (!this._savingJustification)
              this._justificationMode = (e.target as HTMLInputElement).value;
          }}
        >
          <sl-radio value="inherit">Use account default</sl-radio>
          <sl-radio value="off">Off</sl-radio>
          <sl-radio value="optional">Optional</sl-radio>
          <sl-radio value="required">Required</sl-radio>
        </sl-radio-group>
        ${this._justificationError ? html`<p role="alert">${this._justificationError}</p>` : nothing}
        <div slot="footer">
          <sl-button
            variant="primary"
            ?disabled=${this._savingJustification}
            @click=${this._saveJustificationMode}
          >
            ${this._savingJustification ? 'Saving…' : this._justificationError ? 'Retry' : 'Save'}
          </sl-button>
        </div>
      </sl-dialog>
    `;
  }
}
