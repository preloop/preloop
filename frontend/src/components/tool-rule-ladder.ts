import { isNewConsole } from '../utils/console-preferences';
import { consoleHref } from '../console-route-aliases';
import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import type { McpDefault } from '../types';
import type { ToolWithRules } from './tools-editor-component';
import type { AccessRuleSummary } from './governance-rule-set-editor';
import type { ApprovalWorkflow } from './tool-card';
import { openRuleEditor, transitionRules } from '../utils/rule-motion';
import {
  conditionWords,
  parseConditions,
  shortValue,
} from '../utils/rule-page-draft';
import { ruleActionLabel } from '../utils/rule-actions';

export function ruleWords(expression: string | null): string {
  if (!expression || expression === 'true') return 'If called';
  if (expression === 'sql.writes')
    return 'If the query writes or cannot be inspected';
  if (expression === 'sql.read_only') return 'If the query only reads';
  if (expression === '!sql.strict_read_only')
    return 'If the query may write or calls an unverified function';
  if (expression === 'sql.strict_read_only')
    return 'If the query only reads and uses known-pure functions';
  if (expression === 'code.writes')
    return 'If the code writes or cannot be inspected';
  if (expression === 'code.read_only') return 'If the code only reads';
  const parsed = parseConditions(expression, []);
  return (
    'If ' +
    (parsed
      ? parsed.rows
          .map(conditionWords)
          .join(parsed.join === 'AND' ? ' and ' : ' or ')
      : shortValue(expression, 90))
  );
}

@customElement('tool-rule-ladder')
export class ToolRuleLadder extends LitElement {
  @property({ attribute: false }) tool!: ToolWithRules;
  @property({ attribute: false }) workflows: ApprovalWorkflow[] = [];
  @property({ attribute: false }) mcpDefault: McpDefault | null = null;
  @property({ attribute: false }) nativeDefault: boolean | null = null;
  @property({ type: Boolean }) sharedServer = false;
  @property({ type: Boolean }) readOnly = false;
  @property() previewId = '';
  @state() private pending: string[] | null = null;
  @state() private message = '';
  private dragged = '';

  private get rules(): AccessRuleSummary[] {
    const order = this.pending;
    return [...(this.tool.access_rules || [])].sort((a, b) =>
      order
        ? order.indexOf(a.id) - order.indexOf(b.id)
        : a.priority - b.priority || a.id.localeCompare(b.id)
    );
  }
  private workflow(id: string | null): string {
    return (
      this.workflows.find((w) => (id ? w.id === id : w.is_default))?.name ||
      (id ? 'Selected route' : 'Default route')
    );
  }
  private get fallback(): [string, string] {
    const t = this.tool;
    if (t.gateway_block) return ['Blocked', t.gateway_block];
    if (t.missing_tool || t.shadowed || t.is_supported === false)
      return ['Unavailable', 'Tool availability'];
    if (this.sharedServer && !this.previewId && t.source === 'mcp')
      return ['Set by owner', 'Shared server policy'];
    if (!t.is_enabled) return ['Deny', 'Tool disabled'];
    if (t.approval_workflow_id && !this.rules.some((r) => r.is_enabled))
      return ['Ask ' + this.workflow(t.approval_workflow_id), 'Tool route'];
    if (t.source === 'mcp')
      return [
        this.mcpDefault === 'approve_first_use'
          ? 'Ask on first use'
          : this.mcpDefault
            ? ruleActionLabel(this.mcpDefault)
            : 'Unavailable',
        'Account default',
      ];
    if (t.source === 'agent')
      return [
        this.nativeDefault === null
          ? 'Unavailable'
          : this.nativeDefault
            ? 'Ask for approval'
            : 'Allow',
        'Account default',
      ];
    return ['Allow', 'Tool policy default'];
  }
  private parts(): Record<string, HTMLElement> {
    return Object.fromEntries(
      [...this.renderRoot.querySelectorAll<HTMLElement>('[data-rule]')].map(
        (el) => [el.dataset.rule!, el]
      )
    );
  }
  private async move(id: string, destination: number): Promise<void> {
    const previous = this.rules.map((r) => r.id);
    const index = previous.indexOf(id);
    if (
      this.readOnly ||
      this.pending ||
      index < 0 ||
      destination < 0 ||
      destination >= previous.length ||
      index === destination
    )
      return;
    const ordered = [...previous];
    ordered.splice(destination, 0, ordered.splice(index, 1)[0]);
    const apply = async (order: string[] | null): Promise<void> => {
      await transitionRules(this.parts(), async () => {
        this.pending = order;
        await this.updateComplete;
        this.parts()
          [id]?.querySelector<HTMLElement>('.grip')
          ?.focus({ preventScroll: true });
        return this.parts();
      });
    };
    await apply(ordered);
    try {
      await new Promise<void>((resolve, reject) =>
        this.dispatchEvent(
          new CustomEvent('reorder-rules', {
            bubbles: true,
            composed: true,
            detail: { tool: this.tool, previous, ordered, resolve, reject },
          })
        )
      );
      this.pending = null;
      this.message = 'Moved rule to position ' + (destination + 1) + '.';
    } catch (error) {
      await apply(null);
      this.message = (error as Error).message;
    }
  }

  private rung(rule: AccessRuleSummary, index: number): TemplateResult {
    const action =
      rule.action === 'require_approval'
        ? 'Ask ' +
          (rule.member_decides
            ? rule.caller?.label || 'the member'
            : this.workflow(
                rule.approval_workflow_id || this.tool.approval_workflow_id
              ))
        : ruleActionLabel(rule.action);
    const scope = rule.caller && 'Only ' + rule.caller.label;
    const proposal =
      rule.proposal_only && !this.sharedServer && !this.previewId;
    const text = html`${scope ? html`<b>${scope}</b>` : nothing}<span
        >${ruleWords(rule.condition_expression)}</span
      ><span class="arrow">→</span
      ><strong class=${rule.action}>${action}</strong
      >${rule.is_enabled ? nothing : html`<small>Disabled</small>`}`;
    return html`<li
      data-rule=${rule.id}
      class=${rule.id === this.previewId ? 'draft' : ''}
      @keydown=${(e: KeyboardEvent) => {
        if (!scope && e.altKey && ['ArrowUp', 'ArrowDown'].includes(e.key)) {
          e.preventDefault();
          void this.move(rule.id, index + (e.key === 'ArrowDown' ? 1 : -1));
        }
      }}
      @dragover=${(e: DragEvent) => {
        if (!scope && this.dragged) e.preventDefault();
      }}
      @drop=${(e: DragEvent) => {
        if (!scope && this.dragged) {
          e.preventDefault();
          void this.move(this.dragged, index);
          this.dragged = '';
        }
      }}
    >
      <span class="number">${scope ? '·' : index + 1}</span>
      ${
        this.readOnly && !proposal
          ? html`<div class="line">${text}</div>`
          : html` <button
                class="line"
                title=${proposal ? 'Propose change' : 'Edit rule'}
                ?disabled=${!!this.pending}
                @click=${(e: Event) => openRuleEditor((e.currentTarget as HTMLElement).parentElement!, this.tool, rule.id, { editor: proposal ? 'proposal' : undefined })}
              >
                ${text}
              </button>
              ${
                proposal
                  ? html`<small>Propose change</small>`
                  : html`<button
                      aria-label=${'Delete rule ' + (scope || index + 1)}
                      ?disabled=${!!this.pending}
                      @click=${(e: Event) => {
                        if (scope && isNewConsole()) {
                          openRuleEditor(
                            e.currentTarget as HTMLElement,
                            this.tool,
                            rule.id,
                            { operation: 'delete' }
                          );
                          return;
                        }
                        this.dispatchEvent(
                          new CustomEvent('delete-rule', {
                            bubbles: true,
                            composed: true,
                            detail: { tool: this.tool, rule },
                          })
                        );
                      }}
                    >
                      <sl-icon name="trash"></sl-icon>
                    </button>`
              }
              ${
                scope
                  ? nothing
                  : html`<button
                      class="grip"
                      draggable="true"
                      aria-label=${'Reorder rule ' + (index + 1) + ', Alt plus up or down'}
                      title="Drag or press Alt + ↑ / ↓"
                      @dragstart=${(e: DragEvent) => {
                        this.dragged = rule.id;
                        e.dataTransfer?.setData('text/plain', rule.id);
                      }}
                      @dragend=${() => (this.dragged = '')}
                    >
                      <sl-icon name="grip-vertical"></sl-icon>
                    </button>`
              }`
      }
    </li>`;
  }
  render() {
    if (!this.tool) return nothing;
    const [action, source] = this.fallback;
    return html`<header>
        <b>${this.previewId ? 'Place in the ladder' : 'Decision ladder'}</b
        ><small>${this.tool.gateway_block || 'First match wins'}</small>
      </header>
      <ol aria-label="Rule order">
        ${repeat(
          this.tool.caller_rules || [],
          (r) => r.id,
          (r, index) => this.rung(r, index)
        )}
        ${repeat(
          this.rules,
          (r) => r.id,
          (r, index) => this.rung(r, index)
        )}
        ${this.readOnly ? nothing : html`<li><span class="number">+</span><button class="line add" ?disabled=${!!this.pending} @click=${(e: Event) => openRuleEditor(e.currentTarget as HTMLElement, this.tool)}>Add a rule</button></li>`}
        <li class="fallback">
          <span class="number">↳</span>
          <div class="line">
            Otherwise <span class="arrow">→</span><strong>${action}</strong>
            ${source === 'Account default' && this.tool.source === 'mcp' ? html`<a href=${consoleHref('/console/policies?defaults=1')}>${source}</a>` : html`<small>${source}</small>`}
          </div>
        </li>
      </ol>
      <span role="status">${this.message}</span>`;
  }
  static styles = css`
    :host {
      display: block;
      min-width: 0;
      font: 14px/1.5 var(--sl-font-sans);
      color: var(--console-body-color);
    }
    header,
    li,
    .line {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    header {
      margin: 8px 0;
    }
    ol {
      list-style: none;
      padding: 0;
      margin: 0;
    }
    li {
      position: relative;
      gap: 4px;
      min-height: 44px;
    }
    li:not(:last-child)::after {
      content: '';
      position: absolute;
      left: 12px;
      top: calc(50% + 12px);
      bottom: calc(-50% + 12px);
      border-left: 1px solid var(--sl-color-neutral-300);
    }
    .number {
      width: 24px;
      flex: none;
      text-align: center;
      font-size: 13px;
      font-variant-numeric: tabular-nums;
    }
    button {
      color: inherit;
      border: 0;
      background: none;
      cursor: pointer;
      font: inherit;
      min-height: 40px;
      padding: 6px 9px;
      border-radius: 4px;
    }
    button:hover {
      background: var(--sl-color-neutral-100);
    }
    button:focus-visible {
      outline: 2px solid var(--sl-color-primary-600);
    }
    .line {
      flex: 1;
      flex-wrap: wrap;
      text-align: left;
      overflow-wrap: anywhere;
      min-width: 0;
      padding: 8px;
      gap: 4px 10px;
    }
    small,
    .number,
    .arrow,
    .grip,
    [role='status'] {
      color: var(--console-meta-color);
      font-size: 13px;
    }
    strong,
    b {
      font-weight: 600;
    }
    .draft,
    .add,
    a {
      color: var(--sl-color-primary-600);
    }
    .draft .number {
      background: var(--sl-color-primary-600);
      color: var(--sl-color-neutral-0);
      border-radius: 50%;
    }
    .allow {
      color: var(--sl-color-success-700);
    }
    .require_approval {
      color: var(--sl-color-warning-700);
    }
    .deny {
      color: var(--sl-color-danger-700);
    }
    .grip {
      cursor: grab;
    }
    a {
      font-size: 13px;
    }
    @media (max-width: 600px) {
      button {
        min-height: 44px;
        padding: 4px 6px;
      }
      li {
        gap: 0;
      }
      .line {
        padding: 8px 4px;
      }
    }
  `;
}
