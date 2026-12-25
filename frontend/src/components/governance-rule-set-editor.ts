import { approvalRouteLabel } from '../utils/approval-route-label';
import { consoleHref } from '../console-route-aliases';
import { LitElement, html, css } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import type { ToolRulePage } from '../views/authed/tool-rule-page';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import type { ApprovalWorkflow } from './tool-card';
import type { AccessRule } from '../api';
type RuleFormData = Omit<AccessRuleSummary, 'priority' | 'id'>;
import { ruleActionMeta } from '../utils/rule-actions';

export interface AccessRuleSummary {
  source?: string;
  inherit_on_miss?: boolean;
  approval_behavior?: AccessRule['approval_behavior'];
  member_decides?: boolean;
  caller?: AccessRule['caller'];
  proposal_only?: boolean;
  id: string;
  action: string;
  condition_expression: string | null;
  condition_type: string;
  priority: number;
  description: string | null;
  is_enabled: boolean;
  approval_workflow_id: string | null;
}

@customElement('governance-rule-set-editor')
export class GovernanceRuleSetEditor extends LitElement {
  @property({ type: String }) toolName = '';
  /** MCP server name and id for an MCP tool; empty for built-in tools. */
  @property({ type: String }) serverName = '';
  @property({ type: Boolean }) builtin = false;
  @property({ type: String }) serverId = '';
  @property({ type: Boolean }) readOnly = false;
  @property({ type: Boolean }) freeFormCode = false;
  @property({ type: Object }) toolSchema: Record<string, unknown> | null = null;
  @property({ type: Array }) rules: AccessRuleSummary[] = [];
  @property({ type: Array }) workflows: ApprovalWorkflow[] = [];
  @property({ type: Object }) features: { [key: string]: boolean | string[] } =
    {};
  @property({ type: String }) emptyMessage = 'No scoped rules configured yet.';
  @property({ type: String }) addButtonLabel = 'Add rule';

  @state() private _showRuleEditor = false;
  private describe = false;
  @state() private _editingRule: AccessRule | null = null;
  @state() private _dragIndex: number | null = null;
  @state() private _dragOverIndex: number | null = null;

  static styles = css`
    :host {
      display: block;
    }

    sl-dialog::part(panel) {
      width: 100vw;
      max-width: none;
      height: 100dvh;
      max-height: none;
      border-radius: 0;
      background: var(--console-page);
    }
    .rules-list {
      display: flex;
      flex-direction: column;
      gap: 2px;
    }

    .rule-item {
      display: flex;
      align-items: flex-start;
      gap: var(--sl-spacing-small);
      padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      border-radius: var(--sl-border-radius-small);
      font-size: var(--sl-font-size-small);
      transition: background 0.1s ease;
    }

    .rule-item:hover {
      background: var(--sl-color-neutral-100);
    }

    .rule-item.disabled-rule {
      opacity: 0.5;
    }

    .rule-item[draggable='true'] {
      cursor: grab;
    }

    .rule-item.dragging {
      opacity: 0.4;
      cursor: grabbing;
    }

    .rule-item.drag-over-top {
      border-top: 2px solid var(--sl-color-primary-500);
      padding-top: calc(var(--sl-spacing-x-small) - 2px);
    }

    .rule-item.drag-over-bottom {
      border-bottom: 2px solid var(--sl-color-primary-500);
      padding-bottom: calc(var(--sl-spacing-x-small) - 2px);
    }

    .drag-handle {
      color: var(--console-meta-color);
      cursor: grab;
      flex-shrink: 0;
      font-size: 0.85rem;
      padding-top: 2px;
    }

    .drag-handle:hover {
      color: var(--sl-color-neutral-600);
    }

    .rule-priority {
      font-size: var(--sl-font-size-x-small);
      font-weight: var(--sl-font-weight-semibold);
      color: var(--console-meta-color);
      min-width: 20px;
      text-align: center;
      padding-top: 2px;
    }

    .rule-action-icon {
      flex-shrink: 0;
      font-size: 1rem;
      padding-top: 1px;
    }

    /* Colour by the shared rule-action variant (utils/rule-actions.ts). */
    .rule-action-icon.danger {
      color: var(--sl-color-danger-600);
    }

    .rule-action-icon.warning {
      color: var(--sl-color-warning-600);
    }

    .rule-action-icon.success {
      color: var(--sl-color-success-600);
    }

    .rule-action-icon.primary {
      color: var(--sl-color-primary-600);
    }

    .rule-action-icon.neutral {
      color: var(--sl-color-neutral-600);
    }

    .rule-details {
      flex: 1;
      min-width: 0;
    }

    .rule-action-label {
      font-weight: var(--sl-font-weight-semibold);
      font-size: var(--sl-font-size-small);
    }

    .rule-action-label.danger {
      color: var(--sl-color-danger-700);
    }

    .rule-action-label.warning {
      color: var(--sl-color-warning-700);
    }

    .rule-action-label.success {
      color: var(--sl-color-success-700);
    }

    .rule-action-label.primary {
      color: var(--sl-color-primary-700);
    }

    .rule-action-label.neutral {
      color: var(--sl-color-neutral-700);
    }

    .rule-condition {
      font-size: var(--sl-font-size-x-small);
      color: var(--sl-color-neutral-600);
      font-family: var(--sl-font-mono);
      margin-top: 2px;
      word-break: break-all;
    }

    .rule-description {
      font-size: var(--sl-font-size-x-small);
      color: var(--console-meta-color);
      font-style: italic;
      margin-top: 2px;
    }

    .rule-actions {
      display: flex;
      gap: var(--sl-spacing-2x-small);
      flex-shrink: 0;
    }

    .rules-footer {
      display: flex;
      justify-content: flex-start;
      gap: var(--sl-spacing-small);
      margin-top: var(--sl-spacing-small);
    }

    .rules-hint a {
      color: var(--console-link-color, var(--sl-color-primary-600));
    }

    .empty-rules {
      text-align: center;
      padding: var(--sl-spacing-medium);
      color: var(--console-meta-color);
      font-size: var(--sl-font-size-small);
      border: 1px dashed var(--sl-color-neutral-300);
      border-radius: var(--sl-border-radius-medium);
      background: var(--sl-color-neutral-50);
    }
  `;

  private async _openRuleEditor(
    rule: AccessRuleSummary | null = null,
    describe = false
  ): Promise<void> {
    if (this.readOnly) return;
    await import('../views/authed/tool-rule-page');
    if (!this.isConnected || this.readOnly) return;
    this._editingRule = rule as AccessRule | null;
    this.describe = describe;
    this._showRuleEditor = true;
    await this.updateComplete;
    const editor =
      this.renderRoot.querySelector<ToolRulePage>('tool-rule-page');
    editor?.openScoped(
      {
        name: this.toolName,
        source: this.serverName ? 'mcp' : this.builtin ? 'builtin' : 'agent',
        source_name: this.serverName,
        source_id: this.serverId || null,
        description: '',
        schema: this.toolSchema || {},
        is_enabled: true,
        approval_workflow_id: null,
        has_approval_condition: false,
        config_id: null,
        free_form_code: this.freeFormCode,
        access_rules: this.rules as AccessRule[],
      },
      this.workflows,
      this._editingRule || undefined,
      this.describe
    );
  }

  private _closeRuleEditor() {
    this._showRuleEditor = false;
    this._editingRule = null;
  }

  private _handleSaveRule(e: CustomEvent) {
    e.stopPropagation();
    if (this.readOnly) {
      e.detail.reject?.('Shared server configuration is read-only.');
      return;
    }
    const { rule, formData, resolve, reject } = e.detail as {
      resolve: () => void;
      reject: (message: string) => void;
      rule: AccessRuleSummary | null;
      formData: RuleFormData;
    };
    this.dispatchEvent(
      new CustomEvent('save-rule', {
        detail: {
          toolName: this.toolName,
          existingRule: rule,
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
          toolName: this.toolName,
          rule,
        },
        bubbles: true,
        composed: true,
      })
    );
  }

  private _handleDragStart(index: number, e: DragEvent) {
    if (this.readOnly) return;
    this._dragIndex = index;
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', index.toString());
    }
  }

  private _handleDragOver(index: number, e: DragEvent) {
    e.preventDefault();
    if (this.readOnly) return;
    if (this._dragIndex === null || this._dragIndex === index) {
      return;
    }
    this._dragOverIndex = index;
    if (e.dataTransfer) {
      e.dataTransfer.dropEffect = 'move';
    }
  }

  private _handleDragLeave() {
    this._dragOverIndex = null;
  }

  private _handleDrop(index: number, e: DragEvent) {
    e.preventDefault();
    if (this.readOnly) return;
    if (this._dragIndex === null || this._dragIndex === index) {
      this._dragIndex = null;
      this._dragOverIndex = null;
      return;
    }

    const sortedRules = [...this.rules].sort((a, b) => a.priority - b.priority);
    const draggedRule = sortedRules[this._dragIndex];
    if (!draggedRule) {
      this._dragIndex = null;
      this._dragOverIndex = null;
      return;
    }

    const newRules = [...sortedRules];
    newRules.splice(this._dragIndex, 1);
    newRules.splice(index, 0, draggedRule);

    const reorderedRules = newRules.map((rule, newIndex) => ({
      id: rule.id,
      priority: newIndex,
    }));

    this.dispatchEvent(
      new CustomEvent('reorder-rules', {
        detail: {
          toolName: this.toolName,
          reorderedRules,
        },
        bubbles: true,
        composed: true,
      })
    );

    this._dragIndex = null;
    this._dragOverIndex = null;
  }

  private _moveRule(index: number, delta: number) {
    if (this.readOnly) return;
    const rules = [...this.rules].sort((a, b) => a.priority - b.priority);
    const target = index + delta;
    if (target < 0 || target >= rules.length) return;
    const [moved] = rules.splice(index, 1);
    rules.splice(target, 0, moved);
    this.dispatchEvent(
      new CustomEvent('reorder-rules', {
        detail: {
          toolName: this.toolName,
          reorderedRules: rules.map((rule, priority) => ({
            id: rule.id,
            priority,
          })),
        },
        bubbles: true,
        composed: true,
      })
    );
  }

  private _handleRuleKeydown(index: number, e: KeyboardEvent) {
    if (!e.altKey || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
    e.preventDefault();
    this._moveRule(index, e.key === 'ArrowUp' ? -1 : 1);
  }

  private _handleDragEnd() {
    this._dragIndex = null;
    this._dragOverIndex = null;
  }

  private _renderRuleItem(rule: AccessRuleSummary, index: number) {
    const workflow = rule.approval_workflow_id
      ? this.workflows.find((p) => p.id === rule.approval_workflow_id)
      : this.workflows.find((p) => p.is_default);
    const actionMeta = ruleActionMeta(rule.action);
    const colorClass = actionMeta.variant;
    const isDragging = this._dragIndex === index;
    const isDragOver = this._dragOverIndex === index;
    const dragPosition =
      isDragOver && this._dragIndex !== null
        ? index > this._dragIndex
          ? 'drag-over-bottom'
          : 'drag-over-top'
        : '';

    return html`
      <div
        class="rule-item ${!rule.is_enabled ? 'disabled-rule' : ''} ${
          isDragging ? 'dragging' : ''
        } ${dragPosition}"
        tabindex="0"
        @keydown=${(e: KeyboardEvent) => this._handleRuleKeydown(index, e)}
        draggable=${this.readOnly ? 'false' : 'true'}
        @dragstart=${(e: DragEvent) => this._handleDragStart(index, e)}
        @dragover=${(e: DragEvent) => this._handleDragOver(index, e)}
        @dragleave=${() => this._handleDragLeave()}
        @drop=${(e: DragEvent) => this._handleDrop(index, e)}
        @dragend=${() => this._handleDragEnd()}
      >
        <sl-icon class="drag-handle" name="grip-vertical"></sl-icon>
        <span class="rule-priority">${index + 1}.</span>
        <sl-icon
          class="rule-action-icon ${colorClass}"
          name=${actionMeta.icon}
        ></sl-icon>
        <div class="rule-details">
          <span class="rule-action-label ${colorClass}">
            ${actionMeta.label}${
              rule.action === 'require_approval' && workflow
                ? html` <a
                    href=${consoleHref(`/console/inbox/approval-routes?edit_workflow=${encodeURIComponent(workflow.id)}`)}
                    style="font-weight: normal; font-size: var(--sl-font-size-x-small);"
                    >(${approvalRouteLabel(workflow.name)})</a
                  >`
                : ''
            }
          </span>
          ${
            rule.condition_expression
              ? html`<div class="rule-condition">
                  when ${rule.condition_expression}
                </div>`
              : html`<div class="rule-condition">(always)</div>`
          }
          ${
            rule.description
              ? html`<div class="rule-description">
                  ${rule.action === 'deny' ? '\u2192 ' : ''}${rule.description}
                </div>`
              : ''
          }
        </div>
        <div class="rule-actions">
          <sl-icon-button
            name="arrow-up"
            label=${`Move rule ${index + 1} up`}
            ?disabled=${this.readOnly || index === 0}
            @click=${() => this._moveRule(index, -1)}
          ></sl-icon-button>
          <sl-icon-button
            name="arrow-down"
            label=${`Move rule ${index + 1} down`}
            ?disabled=${this.readOnly || index === this.rules.length - 1}
            @click=${() => this._moveRule(index, 1)}
          ></sl-icon-button>
          <sl-tooltip content="Edit rule">
            <sl-icon-button
              name="pencil"
              ?disabled=${this.readOnly}
              label=${`Edit rule ${index + 1}`}
              @click=${() => this._openRuleEditor(rule)}
            ></sl-icon-button>
          </sl-tooltip>
          <sl-tooltip content="Delete rule">
            <sl-icon-button
              name="trash"
              ?disabled=${this.readOnly}
              label=${`Delete rule ${index + 1}`}
              @click=${() => this._handleDeleteRule(rule)}
            ></sl-icon-button>
          </sl-tooltip>
        </div>
      </div>
    `;
  }

  render() {
    const sortedRules = [...this.rules].sort((a, b) => a.priority - b.priority);

    return html`
      <p class="rules-hint">
        Rules are checked in order. The first matching rule decides.
        ${
          this.serverId
            ? html`<a
                href=${consoleHref(`/console/policies?server=${encodeURIComponent(this.serverId)}`)}
                >View server rules</a
              > `
            : ''
        }
        ${this.toolName && !this.readOnly && (this.serverId || this.builtin) ? html`${this.serverId ? ' · ' : ''}<a target="_blank" rel="noopener" href=${consoleHref(`/console/policies?${this.serverId ? `server=${encodeURIComponent(this.serverId)}&` : ''}tool=${encodeURIComponent(this.toolName)}`)}>Add in Rules (new tab)</a>` : ''}
      </p>
      <div class="rules-list">
        ${
          sortedRules.length === 0
            ? html`<div class="empty-rules">${this.emptyMessage}</div>`
            : sortedRules.map((rule, index) =>
                this._renderRuleItem(rule, index)
              )
        }
      </div>

      <div class="rules-footer">
        <sl-button
          size="small"
          variant="default"
          ?disabled=${this.readOnly}
          @click=${() => this._openRuleEditor(null)}
        >
          <sl-icon slot="prefix" name="plus-lg"></sl-icon>
          ${this.addButtonLabel}
        </sl-button>
        ${
          this.serverName && !this.readOnly && !this.freeFormCode
            ? html`<sl-button
                size="small"
                variant="text"
                data-testid="describe-tool-rule"
                @click=${() => this._openRuleEditor(null, true)}
              >
                <sl-icon slot="prefix" name="chat-left-text"></sl-icon>
                Write a rule for this tool
              </sl-button>`
            : ''
        }
      </div>

      ${
        this._showRuleEditor
          ? html` <sl-dialog
              open
              label="Scoped tool rule"
              no-header
              @sl-request-close=${(e: CustomEvent) => {
                if (e.target !== e.currentTarget) return;
                e.preventDefault();
                if (e.detail.source === 'keyboard')
                  void this.renderRoot
                    .querySelector<ToolRulePage>('tool-rule-page')
                    ?.cancelScoped();
              }}
            >
              <tool-rule-page
                @save-rule=${this._handleSaveRule}
                @workflow-created=${this._handleWorkflowCreated}
                @close=${this._closeRuleEditor}
              ></tool-rule-page
            ></sl-dialog>`
          : ''
      }
    `;
  }
}
