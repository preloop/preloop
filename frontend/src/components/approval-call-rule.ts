import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  createAccessRule,
  createToolConfiguration,
  getApprovalRequest,
  getApprovalWorkflows,
  getToolRules,
  getTools,
  type ToolRuleIndexRow,
} from '../api';
import {
  approvalRuleHref,
  isUnmatchedHookCall,
} from '../utils/approval-question';
import { withoutApprovalMetadata } from '../utils/approval-identity';
import type { ApprovalRequest } from '../types';
import type { ApprovalWorkflow } from './tool-card';
import type { RuleFormData } from './tool-rule-editor';
import type { Arguments, InputSchema } from '../utils/call-rule-proposals';
import { showToast } from './confirm-dialog';
import './call-rule-panel';
import './rule-side-panel';

/** Only the exact tool and still-active originating rule can seed this draft. */
function resolveOrigin(request: ApprovalRequest, tools: ToolRuleIndexRow[]) {
  const matches = tools.filter(
    (tool) =>
      tool.name === request.tool_name &&
      (!isUnmatchedHookCall(request) ||
        (tool.source === 'agent' && !tool.missing_tool)) &&
      (request.tool_configuration_id
        ? tool.config_id === request.tool_configuration_id
        : !request.server_name || tool.source_name === request.server_name)
  );
  if (matches.length !== 1 || !approvalRuleHref(request))
    throw new Error('The original tool or call arguments are unavailable.');
  const tool = matches[0];
  const context = request.rule_context;
  let before = '';
  if (
    context?.source === 'tool_access_rule' ||
    context?.source === 'rule_evaluation_error'
  ) {
    const origin = tool.access_rules.find(
      (r) => r.id === context.rule_id && r.is_enabled
    );
    if (
      !origin ||
      (context.source === 'tool_access_rule' &&
        origin.action !== 'require_approval')
    )
      throw new Error('The original approval rule has changed.');
    before = origin.id;
  }
  return {
    tool,
    before,
    ambiguousHistory: tools.some(
      (other) => other !== tool && other.name === tool.name
    ),
  };
}

@customElement('approval-call-rule')
export class ApprovalCallRule extends LitElement {
  @property() requestId = '';
  @property() href = '';
  @property({ type: Boolean }) open = false;
  @property({ attribute: false }) tools?: ToolRuleIndexRow[];
  @property({ attribute: false }) workflows?: ApprovalWorkflow[];
  @state() private origin: ReturnType<typeof resolveOrigin> | null = null;
  @state() private args: Arguments | null = null;
  @state() private schema: InputSchema | null = null;
  @state() private initialWorkflow = '';
  @state() private choices: ApprovalWorkflow[] = [];
  @state() private error = '';
  private generation = 0;
  static styles = css`
    a {
      color: var(--console-link-color);
    }
    p {
      overflow-wrap: anywhere;
    }
  `;

  protected updated(changed: PropertyValues): void {
    if (changed.has('open') || changed.has('requestId')) {
      ++this.generation;
      if (this.open) void this.load();
    }
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    this.origin = null;
    this.error = '';
    try {
      const [request, tools, workflows] = await Promise.all([
        getApprovalRequest(this.requestId),
        this.tools || getToolRules(),
        this.workflows || getApprovalWorkflows(),
      ]);
      const origin = resolveOrigin(request, tools);
      if (this.generation !== generation || !this.isConnected) return;
      this.choices = workflows;
      this.args = withoutApprovalMetadata(request.tool_args);
      this.initialWorkflow = workflows.some(
        (w) => w.id === request.approval_workflow_id
      )
        ? request.approval_workflow_id || ''
        : '';
      this.schema = null;
      this.origin = origin;
      const full = (await getTools().catch(() => [])).find(
        (t) =>
          t.name === origin.tool.name &&
          t.source === origin.tool.source &&
          t.source_id === origin.tool.source_id
      );
      if (this.generation === generation && this.isConnected)
        this.schema =
          full?.schema ||
          (full?.parameters
            ? { type: 'object', properties: full.parameters }
            : null);
    } catch (error) {
      if (this.generation === generation)
        this.error =
          error instanceof Error ? error.message : 'Could not open this call.';
    }
  }

  private async save(
    event: CustomEvent<{
      formData: RuleFormData;
      resolve: () => void;
      reject: (error: unknown) => void;
    }>
  ): Promise<void> {
    event.stopPropagation();
    const tool = this.origin!.tool;
    try {
      const id =
        tool.config_id ||
        (
          await createToolConfiguration({
            tool_name: tool.name,
            upstream_name: tool.upstream_name,
            tool_source: tool.source,
            mcp_server_id: tool.source_id,
            account_id: '',
            is_enabled: true,
          })
        ).id;
      tool.config_id = id;
      await createAccessRule(id, { ...event.detail.formData, priority: null });
      event.detail.resolve();
      showToast('Rule saved.', 'success');
      this.dispatchEvent(
        new CustomEvent('rule-saved', { bubbles: true, composed: true })
      );
    } catch (err) {
      event.detail.reject(err);
    }
  }

  private close(): void {
    this.open = false;
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector('a')?.focus({ preventScroll: true })
    );
    this.dispatchEvent(
      new CustomEvent('approval-panel-closed', {
        bubbles: true,
        composed: true,
      })
    );
  }

  render() {
    const tool = this.origin?.tool;
    return html`${
      this.href
        ? html`<a
            href=${this.href}
            @click=${(e: MouseEvent) => {
              e.stopPropagation();
              if (e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
                return;
              e.preventDefault();
              this.open = true;
            }}
            >Create a rule from this call</a
          >`
        : nothing
    }
    ${
      !this.open
        ? nothing
        : tool
          ? html`<call-rule-panel
              .toolName=${tool.name}
              .serverName=${tool.source === 'mcp' ? tool.source_name : ''}
              .serverId=${tool.source === 'mcp' ? tool.source_id || '' : ''}
              .configId=${tool.config_id || ''}
              .rules=${tool.access_rules}
              .workflows=${this.choices}
              .ambiguousHistory=${this.origin!.ambiguousHistory}
              .approvalCall=${this.args}
              .toolSchema=${this.schema}
              .initialBefore=${this.origin!.before}
              .initialWorkflow=${this.initialWorkflow}
              .freeFormCode=${tool.free_form_code && !this.origin?.before}
              @save-rule=${this.save}
              @close=${this.close}
              @code-rules-added=${() => this.dispatchEvent(new CustomEvent('rule-saved', { bubbles: true, composed: true }))}
            ></call-rule-panel>`
          : html`<rule-side-panel
              heading="Add rule"
              context="From an approval"
              @panel-close=${this.close}
            >
              ${
                this.error
                  ? html`<p role="alert">${this.error}</p>
                      <button @click=${this.load}>Retry</button>`
                  : html`<p role="status">Loading the original call…</p>`
              }
            </rule-side-panel>`
    }`;
  }
}
