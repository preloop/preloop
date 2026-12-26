import {
  approvalRouteLabel,
  approvalRouteSentence,
} from '../utils/approval-route-label';
import { callerIntent } from '../utils/caller-intent';
import { openRuleEditor } from '../utils/rule-motion';
import { currentConsoleSession } from '../console-session';
import { consoleHref } from '../console-route-aliases';
import { toolMatchStyles, toolMatchPreview } from './tool-match-preview';
import { getConsoleAuthIdentity } from '../utils/console-auth-identity';
import { REST_API_PREFIX } from '../api-path';
import { LitElement, html, css, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  fetchWithAuth,
  getApprovalWorkflows,
  extractErrorMessage,
  type GeneratedPolicy,
  PolicyReferenceError,
  type PolicyReferenceProblem,
  type PolicyExampleCheck,
  type PolicyToolChange,
  type PolicyToolMatch,
} from '../api';
import { showToast } from './confirm-dialog';
import { Router } from '../router';
import { parseDocument } from 'yaml';
import type { ModelIORule } from '../api';
import {
  isEveryCall,
  reviewModelRule,
  reviewToolRule,
} from '../utils/rule-review';
import {
  unifiedYamlDiff,
  yamlDocumentsEqual,
} from '../utils/yaml-unified-diff';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import {
  approvalDestinationSentence,
  postsToSlack,
  workflowEditHref,
  workflowForRule,
  type WorkflowLike,
} from '../utils/approval-destinations';

function policyFile(yaml: string): FormData {
  const body = new FormData();
  body.append(
    'file',
    new File([yaml], 'generated.yaml', { type: 'application/x-yaml' })
  );
  return body;
}

interface DraftTool {
  name: string;
  source?: string;
  server_id?: string;
  enabled?: boolean;
  conditions?: unknown[];
  approval_workflow?: string;
}

function readDraft(text: string) {
  const document = parseDocument(text);
  if (document.errors.length)
    throw new Error('Cannot review invalid policy file.');
  const policy = document.toJS();
  for (const entries of [policy?.tools, policy?.model_io]) {
    if (!Array.isArray(entries)) continue;
    for (const rule of entries) {
      if (rule?.approval_route) rule.approval_workflow = rule.approval_route;
    }
  }
  const models: ModelIORule[] = Array.isArray(policy?.model_io)
    ? policy.model_io
    : [];
  const tools: DraftTool[] = Array.isArray(policy?.tools) ? policy.tools : [];
  return {
    models: models.filter(
      (rule) =>
        Array.isArray(rule?.conditions) &&
        rule.conditions.every((c) => typeof c?.expression === 'string')
    ),
    tools: tools.filter(
      (tool) =>
        tool?.approval_workflow &&
        tool.enabled !== false &&
        !tool.conditions?.length
    ),
  };
}

// A workflow without conditions applies to every call. The generation API
// describes it in prose but can leave the structured rules list empty.
function withWorkflowRules(
  changes: PolicyToolChange[],
  before: DraftTool[],
  after: DraftTool[]
) {
  const result = [...changes];
  for (const tool of after) {
    const source = tool.source || 'builtin';
    if (
      before.some(
        (old) =>
          old.name === tool.name &&
          (old.source || 'builtin') === source &&
          old.server_id === tool.server_id &&
          old.approval_workflow === tool.approval_workflow
      )
    )
      continue;
    const index = result.findIndex(
      (c) =>
        c.tool === tool.name &&
        (c.server || 'builtin') === source &&
        !c.rules.length
    );
    const change = result[index] || {
      tool: tool.name,
      server: source,
      server_label: source,
      sentences: [],
    };
    result[index < 0 ? result.length : index] = {
      ...change,
      rules: [
        {
          expression: 'true',
          action: 'require_approval',
          approval_workflow: tool.approval_workflow,
          new: true,
          summary: change.sentences[change.sentences.length - 1] || '',
        },
      ],
    };
  }
  return result;
}

@customElement('policy-generate-dialog')
export class PolicyGenerateDialog extends LitElement {
  private _open = false;
  private releaseScope?: () => void;
  private _identity: string | null = null;
  @state() private _hiding = false;

  @property({ type: Boolean })
  get open(): boolean {
    return this._open;
  }

  set open(value: boolean) {
    if (value === this._open) return;
    this._open = value;
    this.releaseScope?.();
    this.releaseScope = value
      ? currentConsoleSession()?.cache.onDispose(() => this._handleClose())
      : undefined;
    this._identity = value ? getConsoleAuthIdentity() : null;
    if (!value) {
      this._discard();
      this._prompt = '';
      this._startDate = '';
      this._endDate = '';
      this._includeContext = true;
      this._activeTab = 'prompt';
    }
  }

  /** A reader can hand off a scoped proposal without exporting account policy. */
  @property({ type: Boolean }) proposalOnly = false;
  @property({ type: String }) currentYaml = '';
  /** MCP server the request starts from (a server's "Describe a rule"). */
  @property({ type: String }) scopeServer = '';
  /** Tool the request starts from, the name agents see. Needs scopeServer. */
  @property({ type: String }) scopeTool = '';
  @property({ type: Boolean }) freeFormCode = false;
  /** A direct editor can review a complete policy draft instead of one rule. */
  @property({ attribute: false }) verifyEditor?: () => Promise<boolean>;
  /** The account's approval routes, to say where an approval goes. */
  @property({ attribute: false }) workflows: WorkflowLike[] = [];
  private _reviewRoutes: WorkflowLike[] = [];

  @state() private _prompt = '';
  @state() private _includeContext = true;
  @state() private _loading = false;
  @state() private _error = '';
  @state() private _generatedYaml = '';
  @state() private _unifiedDiff = '';
  @state() private _unchanged = false;
  @state() private _diffSummary = '';
  @state() private _warnings: string[] = [];
  @state() private _activeTab = 'prompt';
  @state() private _startDate = '';
  @state() private _endDate = '';
  @state() private _deviations: string[] = [];
  private _requestedDraft?: GeneratedPolicy | null;
  @state() private _keptDraft = false;
  @state() private _matches: PolicyToolMatch[] = [];
  @state() private _changes: PolicyToolChange[] = [];
  @state() private _modelChanges: ModelIORule[] = [];
  @state() private _confirmEvery = false;

  private get _needsScopeConfirmation() {
    return (
      !this._confirmEvery &&
      (this._changes.some((c) =>
        c.rules.some(
          (r) => r.new && (!r.expression.trim() || isEveryCall(r.expression))
        )
      ) ||
        this._modelChanges.some((r) =>
          r.conditions.some((c) => isEveryCall(c.expression))
        ))
    );
  }

  @state() private _problems: PolicyReferenceProblem[] = [];
  @state() private _saving = false;
  @state() private _checks: PolicyExampleCheck[] = [];
  @state() private _already: string[] | null = null;
  @state() private _unchangedElsewhere = false;
  /** Seconds since the request was sent, for the progress steps. */
  @state() private _elapsed = 0;
  private _timer: ReturnType<typeof setInterval> | null = null;
  // One controller owns a generation, its evidence and its eventual upload.
  // Some transports still settle after abort, including response body reads.
  private _review = new AbortController();
  private _inputs?: readonly unknown[];

  private _reviewInputs(): readonly unknown[] {
    return [
      this._prompt,
      this._activeTab,
      this._startDate,
      this._endDate,
      this._includeContext,
      this.currentYaml,
      this.scopeServer,
      this.scopeTool,
      this.freeFormCode,
      this.verifyEditor,
      this.workflows,
    ];
  }

  private _checkIdentity = (): void => {
    if (
      this.open &&
      (!this._identity || this._identity !== getConsoleAuthIdentity())
    ) {
      this._handleClose();
    }
  };

  private _isCurrent(review: AbortController): boolean {
    if (!this.isConnected || !this.open || review !== this._review)
      return false;
    this._checkIdentity();
    // A second event can arrive before Lit updates the footer.
    this._invalidateEditedReview();
    return review === this._review && this.open;
  }

  private _invalidateEditedReview(): void {
    if (!this._inputs) return;
    const inputs = this._reviewInputs();
    if (this._inputs.some((value, i) => value !== inputs[i])) this._discard();
  }

  protected willUpdate(): void {
    this._invalidateEditedReview();
  }

  protected updated(changed: PropertyValues): void {
    if (!this.open || this._loading || !this.isConnected) return;
    if (changed.get('_loading') || (changed.has('_error') && this._error)) {
      // The footer button that started generation is gone. Start the review
      // at its first warning, including on narrow screens.
      this._focusReview();
    }
  }

  private _focusReview(): void {
    this.renderRoot
      .querySelector<HTMLElement>(
        '[data-testid=generate-error], .warning-list, [data-testid=draft-deviations], .result, sl-alert[variant=primary]'
      )
      ?.focus();
  }

  static styles = [
    consoleDialogStyles,
    toolMatchStyles,
    css`
      :host {
        --dialog-width: 720px;
      }

      sl-dialog::part(panel) {
        max-width: var(--dialog-width);
        width: 90vw;
      }

      sl-dialog::part(body) {
        padding: 1rem 1.5rem;
      }

      .description {
        color: var(--sl-color-neutral-600);
        font-size: 0.875rem;
        margin-bottom: 1rem;
        line-height: 1.5;
      }

      .form-group {
        margin-bottom: 1rem;
      }

      .form-row {
        display: flex;
        flex-wrap: wrap;
        gap: 1rem;
      }

      .form-row > * {
        flex: 1 1 auto;
      }

      .options-row {
        display: flex;
        align-items: center;
        gap: 1rem;
        margin-top: 0.75rem;
      }

      .options-row sl-switch {
        font-size: 0.875rem;
      }

      .yaml-preview {
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: 1rem;
        margin-top: 1rem;
        position: relative;
        max-height: 400px;
        overflow: auto;
      }

      .yaml-preview pre,
      .yaml-diff pre {
        margin: 0;
        font-family: var(--sl-font-mono);
        font-size: 0.8125rem;
        line-height: 1.6;
        white-space: pre-wrap;
        word-break: break-word;
      }

      .yaml-diff {
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: 4px;
        padding: 0.75rem 1rem;
        margin-top: 0.5rem;
        max-height: 360px;
        overflow: auto;
      }

      .models-link {
        color: var(--sl-color-primary-700);
      }

      .yaml-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-top: 1rem;
        margin-bottom: 0.5rem;
      }

      .yaml-header h4 {
        margin: 0;
        font-size: 0.875rem;
        color: var(--sl-color-neutral-700);
      }

      .yaml-actions {
        display: flex;
        gap: 0.5rem;
      }

      .loading-container {
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        padding: 2rem;
        gap: 1rem;
        color: var(--sl-color-neutral-600);
      }

      .progress-steps {
        margin: 0;
        padding-left: 1.25rem;
        font-size: var(--sl-font-size-small);
        line-height: 1.7;
        color: var(--console-meta-color, var(--sl-color-neutral-600));
      }
      .progress-steps li.done {
        text-decoration: line-through;
      }
      .progress-steps li.now {
        color: var(--sl-color-neutral-900);
        font-weight: 500;
      }
      .elapsed {
        font-size: var(--sl-font-size-x-small);
        color: var(--console-meta-color, var(--sl-color-neutral-600));
      }
      .checks {
        margin-top: 0.75rem;
      }
      .checks-title {
        font-size: var(--sl-font-size-small);
        color: var(--console-meta-color, var(--sl-color-neutral-600));
      }
      .checks ul {
        list-style: none;
        margin: 0.25rem 0 0;
        padding: 0;
      }
      .checks li {
        display: flex;
        justify-content: space-between;
        gap: 1rem;
        padding: 0.2rem 0;
        font-size: var(--sl-font-size-small);
      }
      .check-outcome {
        border-radius: var(--sl-border-radius-pill);
        padding: 0 0.5rem;
        font-size: var(--sl-font-size-x-small);
        font-weight: 500;
      }
      .check-outcome.allow {
        background: color-mix(
          in srgb,
          var(--sl-color-success-600) 16%,
          transparent
        );
        color: var(--sl-color-success-800);
      }
      .check-outcome.require_approval {
        background: color-mix(
          in srgb,
          var(--sl-color-warning-600) 16%,
          transparent
        );
        color: var(--sl-color-warning-800);
      }
      .check-outcome.deny {
        background: color-mix(
          in srgb,
          var(--sl-color-danger-600) 16%,
          transparent
        );
        color: var(--sl-color-danger-800);
      }

      .loading-container sl-spinner {
        font-size: 2rem;
        --track-width: 3px;
      }

      /* Shoelace alerts use display: contents, which cannot receive focus. */
      sl-alert[tabindex] {
        display: block;
      }

      .draft-review {
        overflow-wrap: anywhere;
      }

      .draft-actions {
        display: flex;
        flex-wrap: wrap;
        gap: 0.5rem;
        margin-top: 0.75rem;
      }

      .warning-list {
        margin-top: 0.5rem;
      }

      .footer-actions {
        display: flex;
        gap: 0.75rem;
        justify-content: flex-end;
      }

      .scope-line {
        font-size: var(--console-text-meta, 13px);
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        margin: 0 0 0.75rem;
      }

      .scope-line code,
      .plain code,
      .rule-line code {
        font-family: var(--sl-font-mono);
        font-size: 0.8125rem;
      }

      .result {
        margin-top: 1rem;
      }

      .result:focus {
        outline-offset: 4px;
      }
      .result .checks {
        padding: 0.75rem;
        border-radius: 0.5rem;
        background: var(--sl-color-neutral-50);
        margin-bottom: 0.75rem;
      }
      .checks li {
        align-items: flex-start;
        overflow-wrap: anywhere;
      }
      .check-outcome {
        flex-shrink: 0;
        max-width: 48%;
      }
      .result h4 {
        margin: 0 0 0.5rem;
        font-size: var(--console-text-card-title, 15px);
        font-weight: 600;
        color: var(--sl-color-neutral-900);
      }

      .scope-review,
      .plain {
        font-size: var(--console-text-prose, 0.9375rem);
        line-height: var(--console-prose-leading, 1.4375rem);
        overflow-wrap: anywhere;
        max-width: 68ch;
      }
      .scope-review code {
        display: block;
        font-size: 0.8125rem;
        line-height: 1.25rem;
      }
      .plain {
        margin: 0;
        padding-left: 1.25rem;
        color: var(--sl-color-neutral-900);
      }

      .plain li + li {
        margin-top: 0.25rem;
      }

      .destination {
        margin: 0.5rem 0 0;
        font-size: var(--console-text-body, 14px);
      }

      .destination a {
        color: var(--console-link-color, var(--sl-color-primary-600));
        margin-left: 0.25rem;
      }

      .unchanged {
        margin: 0.5rem 0 0;
        font-size: var(--console-text-body, 14px);
        color: var(--console-meta-color, var(--sl-color-neutral-600));
      }

      .rule-lines {
        margin: 1rem 0 0;
        padding: 0;
        list-style: none;
        border-top: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
      }

      .rule-line {
        padding: 0.5rem 0;
        border-bottom: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        font-size: var(--console-text-meta, 13px);
        color: var(--sl-color-neutral-800);
        overflow-wrap: anywhere;
      }

      .rule-line .label {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        margin-right: 0.25rem;
      }

      .problems {
        margin: 0.5rem 0 0;
        padding-left: 1.25rem;
      }

      sl-details.yaml-changes {
        margin-top: 1rem;
      }
    `,
  ];

  private _editText(
    field: '_prompt' | '_startDate' | '_endDate',
    event: Event
  ): void {
    const value = (event.target as HTMLInputElement).value;
    this[field] = value;
    this._invalidateEditedReview();
  }

  private get _callerIntent() {
    return this.scopeTool || this._activeTab === 'prompt'
      ? callerIntent(this._prompt)
      : undefined;
  }

  private _renderPrompt() {
    return html`<div class="form-group">
      <sl-textarea
        label="What should happen?"
        placeholder=${this.proposalOnly ? 'Allow search for my user only' : this.scopeTool ? 'e.g. Require approval for every call.' : 'e.g. Require approval for refunds.'}
        rows="4"
        .value=${this._prompt}
        @sl-input=${(e: Event) => this._editText('_prompt', e)}
        ?disabled=${this._loading || this._saving}
      ></sl-textarea>
      ${this._callerIntent && !this.proposalOnly ? html`<p role="status">Open a scoped rule to confirm the caller, tools and conditions. A general rule would apply to everyone.</p>` : ''}
    </div>`;
  }

  render() {
    return html`
      ${
        this.verifyEditor && this.scopeServer && this.scopeTool
          ? html`<sl-button
              size="small"
              data-describe-tool
              aria-haspopup="dialog"
              @click=${() => {
                this.open = true;
              }}
              >Describe rules for this tool</sl-button
            >`
          : ''
      }
      <sl-dialog
        label=${this.scopeTool ? 'Write a rule for this tool' : this.scopeServer ? 'Describe a rule' : 'Describe a change'}
        ?open=${this.open && !this._hiding}
        @sl-request-close=${this._handleClose}
        @sl-after-show=${this._focusInput}
        @sl-hide=${this._handleHide}
        @sl-after-hide=${this._handleAfterHide}
      >
        <p class="description ${this.freeFormCode ? 'code-guidance' : ''}">
          ${this.proposalOnly ? 'Describe a tool and who the rule applies to. Include “for my user only” for a personal rule. Confirm the caller and conditions before sending the proposal for review.' : this.freeFormCode ? 'Describe which calls may run and which need approval. For free-form code, review how the inspector handled the examples before saving.' : 'Describe what should happen when a tool is called. You can review the proposed rule before saving.'}
        </p>
        ${
          this.scopeServer
            ? html`<p class="scope-line" data-testid="generate-scope">
                For
                ${
                  this.scopeTool ? html`<code>${this.scopeTool}</code> on ` : ''
                }<code>${this.scopeServer}</code>
                ${this.verifyEditor ? ' · All callers. Saving applies the complete reviewed draft. Edits in the single-rule form are excluded.' : ''}
              </p>`
            : ''
        }
        ${
          this.scopeTool || this.proposalOnly
            ? this._renderPrompt()
            : html`<sl-tab-group @sl-tab-show=${this._handleTabChange}>
                <sl-tab
                  slot="nav"
                  panel="prompt"
                  ?disabled=${this._saving}
                  ?active=${this._activeTab === 'prompt'}
                >
                  From Description
                </sl-tab>
                <sl-tab
                  slot="nav"
                  panel="audit"
                  ?disabled=${this._saving}
                  ?active=${this._activeTab === 'audit'}
                >
                  From Audit Logs
                </sl-tab>

                <sl-tab-panel name="prompt">
                  ${this._renderPrompt()}
                  <div class="options-row">
                    <sl-switch
                      ?checked=${this._includeContext}
                      @sl-change=${(e: Event) => {
                        this._includeContext = (
                          e.target as HTMLInputElement
                        ).checked;
                        this._invalidateEditedReview();
                      }}
                      ?disabled=${this._loading || this._saving}
                    >
                      ${
                        this.scopeServer
                          ? `Draft with my current ${this.scopeServer} rules in view`
                          : 'Draft with my current rules in view'
                      }
                    </sl-switch>
                  </div>
                </sl-tab-panel>

                <sl-tab-panel name="audit">
                  <p class="description">
                    Analyse your historical tool-call patterns and generate a
                    policy file that allows normal usage and flags outliers.
                  </p>
                  <div class="form-row">
                    <sl-input
                      label="Start date (optional)"
                      type="date"
                      .value=${this._startDate}
                      @sl-input=${(e: Event) => this._editText('_startDate', e)}
                      ?disabled=${this._loading || this._saving}
                    ></sl-input>
                    <sl-input
                      label="End date (optional)"
                      type="date"
                      .value=${this._endDate}
                      @sl-input=${(e: Event) => this._editText('_endDate', e)}
                      ?disabled=${this._loading || this._saving}
                    ></sl-input>
                  </div>
                </sl-tab-panel>
              </sl-tab-group>`
        }
        ${this._loading ? this._renderProgress() : ''}
        ${
          this._error
            ? html`
                <sl-alert
                  variant="danger"
                  open
                  tabindex="-1"
                  data-testid="generate-error"
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  ${this._error}
                  ${
                    this._problems.length
                      ? html`<ul
                            class="problems"
                            data-testid="generate-problems"
                          >
                            ${this._problems.map((p) => html`<li>${p.message}</li>`)}
                          </ul>
                          <div>
                            ${
                              this._problems.every(
                                (p) => p.kind === 'not_expressible'
                              )
                                ? 'A rule can only check what a call sends: the tool and its arguments.'
                                : 'Try again and name the server and what the call does, for example "refunds on Stripe need approval".'
                            }
                          </div>`
                      : ''
                  }
                  ${
                    this._isMissingModelError
                      ? html`
                          <div>
                            <a
                              class="models-link"
                              href=${consoleHref('/console/ai-models')}
                              >Open Models settings</a
                            >
                          </div>
                        `
                      : ''
                  }
                </sl-alert>
              `
            : ''
        }
        ${
          this._warnings.length > 0
            ? html`
                <div class="warning-list" tabindex="-1">
                  ${this._warnings.map(
                    (w) => html`
                      <sl-alert variant="warning" open>
                        <sl-icon
                          slot="icon"
                          name="exclamation-triangle"
                        ></sl-icon>
                        ${w}
                      </sl-alert>
                    `
                  )}
                </div>
              `
            : ''
        }
        ${this._renderDeviations()}
        ${
          this._unchanged
            ? html`
                <sl-alert variant="primary" open tabindex="-1">
                  The generated policy file matches the current export. Nothing
                  to save.
                </sl-alert>
                ${toolMatchPreview(this._matches)}
              `
            : ''
        }
        ${
          this._already
            ? html`
                <section
                  class="result"
                  tabindex="-1"
                  data-testid="generate-already"
                >
                  <h4>
                    ${this._deviations.length ? 'Current rules' : 'This is already the case'}
                  </h4>
                  ${toolMatchPreview(this._matches)}
                  <ul class="plain">
                    ${this._already.map((s) => html`<li>${approvalRouteSentence(s)}</li>`)}
                  </ul>
                  <p class="unchanged">Nothing to save.</p>
                </section>
              `
            : ''
        }
        ${
          this._generatedYaml && !this._unchanged
            ? html`
                <section
                  class="result"
                  tabindex="-1"
                  data-testid="generate-result"
                >
                  <h4>What this will do</h4>
                  ${toolMatchPreview(this._matches)} ${this._renderChecks()}
                  ${this._renderPlainWords()}
                  ${this._changes.flatMap((change) =>
                    this.verifyEditor &&
                    this._checks.length &&
                    change.sentences?.length &&
                    change.rules
                      .filter((rule) => rule.new)
                      .every((rule) => !isEveryCall(rule.expression))
                      ? []
                      : change.rules
                          .filter((rule) => rule.new)
                          .map(
                            (rule) =>
                              html`<p
                                class="scope-review"
                                data-testid="generated-scope"
                              >
                                ${reviewToolRule(rule.action, change.tool, change.server_label, rule.expression, rule.approval_workflow)}
                                ${rule.expression && rule.expression.trim() !== 'true' ? html`<code>${rule.expression}</code>` : ''}
                              </p>`
                          )
                  )}
                  ${this._modelChanges.map(
                    (rule) =>
                      html`<div class="scope-review">
                        <strong
                          >${rule.id}${rule.enabled === false ? ' (disabled)' : ''}</strong
                        >
                        ${rule.conditions.map((condition, i) => html`<p>${reviewModelRule(rule, i)}<code>${condition.expression}</code></p>`)}
                      </div>`
                  )}
                  ${this._renderApprovalDestination()}
                  ${
                    this._needsScopeConfirmation || this._confirmEvery
                      ? html` <sl-checkbox
                          data-testid="confirm-every"
                          .checked=${this._confirmEvery}
                          ?disabled=${this._saving}
                          @sl-change=${(e: Event) => {
                            this._confirmEvery = (
                              e.target as HTMLInputElement
                            ).checked;
                          }}
                          >I intend the unconditional rules above to apply to
                          every call in their scope.</sl-checkbox
                        >`
                      : ''
                  }
                </section>
                <sl-details class="yaml-changes">
                  <span slot="summary">Exact rule and YAML</span>
                  ${this._renderExactRules()}
                  <div class="yaml-header">
                    <span class="scope-line">${this._diffSummary}</span>
                    <div class="yaml-actions">
                      <sl-copy-button
                        .value=${this._generatedYaml}
                      ></sl-copy-button>
                      <sl-button size="small" @click=${this._downloadYaml}>
                        <sl-icon slot="prefix" name="download"></sl-icon>
                        Download
                      </sl-button>
                    </div>
                  </div>
                  <div class="yaml-diff">
                    <pre>${this._unifiedDiff}</pre>
                  </div>
                </sl-details>
              `
            : ''
        }
        ${this._saving ? html`<p role="status">Saving the policy file. The save may finish after you close this dialog.</p>` : ''}
        <div slot="footer" class="footer-actions">
          ${
            this._generatedYaml
              ? html`
                  <sl-button
                    variant="default"
                    ?disabled=${this._saving}
                    @click=${this._discardAndFocus}
                  >
                    Discard
                  </sl-button>
                  <sl-button
                    variant="primary"
                    @click=${this._applyPolicy}
                    ?disabled=${this._unchanged || this._needsScopeConfirmation || this._saving}
                    ?loading=${this._loading || this._saving}
                  >
                    Save
                  </sl-button>
                `
              : html`
                  <sl-button
                    variant="default"
                    @click=${this._loading ? this._cancelGenerate : this._handleClose}
                    >Cancel</sl-button
                  >
                  <sl-button
                    variant="primary"
                    @click=${() => this._generate()}
                    ?loading=${this._loading}
                    ?disabled=${
                      this.proposalOnly
                        ? !this._callerIntent
                        : (this.scopeTool || this._activeTab === 'prompt') &&
                          !this._prompt.trim()
                    }
                  >
                    <sl-icon slot="prefix" name="magic"></sl-icon>
                    ${this.proposalOnly ? 'Open scoped proposal' : this._callerIntent ? 'Open scoped rule' : 'Suggest a rule'}
                  </sl-button>
                `
          }
        </div>
      </sl-dialog>
    `;
  }

  private async _chooseDraft(
    review: AbortController,
    revision?: GeneratedPolicy
  ): Promise<void> {
    if (
      !this._isCurrent(review) ||
      this._loading ||
      this._saving ||
      this._keptDraft
    )
      return;
    if (revision) {
      if (revision === this._requestedDraft) await this._generate(revision);
      return;
    }
    this._keptDraft = true;
    this._requestedDraft = null;
    await this.updateComplete;
    if (this._isCurrent(review)) this._focusReview();
  }

  private _renderDeviations() {
    if (!this._deviations.length || this._keptDraft) return '';
    const review = this._review;
    const revision = this._requestedDraft;
    return html`<div
      class="draft-review"
      role="region"
      aria-labelledby="draft-review-heading"
      tabindex="0"
      data-testid="draft-deviations"
    >
      <sl-alert variant="warning" open>
        <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
        <strong id="draft-review-heading"
          >Check this draft against your request</strong
        >
        <ul class="problems">
          ${this._deviations.map((message) => html`<li>${message}</li>`)}
        </ul>
        <div class="draft-actions">
          ${
            revision
              ? html`<sl-button
                  size="small"
                  data-testid="use-request"
                  ?disabled=${this._loading || this._saving}
                  @click=${() => this._chooseDraft(review, revision)}
                  >Apply requested decisions</sl-button
                >`
              : ''
          }
          <sl-button
            size="small"
            data-testid="keep-draft"
            ?disabled=${this._loading || this._saving}
            @click=${() => this._chooseDraft(review)}
            >Keep draft</sl-button
          >
        </div>
      </sl-alert>
    </div>`;
  }

  /** The proposal in plain words, then "Everything else: unchanged." */
  private _renderPlainWords() {
    const sentences = this._changes.flatMap((change) => change.sentences);
    if (sentences.length === 0) {
      return html`<p class="unchanged" data-testid="generate-plain">
        ${this._diffSummary || 'Changes to your rules.'} Open Exact rule and
        YAML for the details.
      </p>`;
    }
    return html`
      <ul class="plain" data-testid="generate-plain">
        ${sentences.map((sentence) => html`<li>${approvalRouteSentence(sentence)}</li>`)}
      </ul>
      ${
        this._unchangedElsewhere
          ? html`<p class="unchanged" data-testid="generate-unchanged">
              Everything else: unchanged.
            </p>`
          : ''
      }
    `;
  }

  /**
   * The workflow a new approval rule sends its requests to, or `null` when
   * the draft asks for no approval or the workflows are not known.
   */
  private get _approvalWorkflow(): WorkflowLike | null {
    const asks = this._changes.flatMap((change) =>
      change.rules.filter(
        (rule) => rule.new && rule.action === 'require_approval'
      )
    );
    if (asks.length === 0) return null;
    const routes = this.workflows.length ? this.workflows : this._reviewRoutes;
    const name = asks[0].approval_workflow;
    if (
      this.verifyEditor &&
      name &&
      !routes.some((route) => route.name === name)
    )
      return null;
    return workflowForRule(routes, name);
  }

  /** Who approves and where, with the way to add Slack when it is missing. */
  private _renderApprovalDestination() {
    const workflow = this._approvalWorkflow;
    if (!workflow)
      return this.verifyEditor &&
        this._changes.some((c) =>
          c.rules.some((r) => r.new && r.action === 'require_approval')
        )
        ? html`<p class="destination">
            Could not confirm the approval destination. Check Approval routes
            before saving.
          </p>`
        : '';
    return html`<p class="destination" data-testid="generate-destination">
      ${approvalDestinationSentence(workflow)}
      ${
        postsToSlack(workflow)
          ? ''
          : html`<a
              href=${workflowEditHref(workflow)}
              target="_blank"
              rel="noopener"
              title="Opens the route in a new tab, so this draft stays open"
              >Add Slack</a
            >`
      }
    </p>`;
  }

  /** Example calls the server ran through the evaluator before showing this. */
  private _renderChecks() {
    if (this._checks.length === 0) return '';
    return html`
      <div class="checks" data-testid="generate-checks">
        <span class="checks-title">Checked against</span>
        <ul>
          ${this._checks.map(
            (check) =>
              html`<li>
                <span>${check.label}</span>
                <span class="check-outcome ${check.outcome}"
                  >${check.outcome_text}</span
                >
              </li>`
          )}
        </ul>
      </div>
    `;
  }

  /** Steps of the request, so a wait for the model does not look stuck. */
  private _renderProgress() {
    if (!this._timer)
      return html`<p role="status">Checking the revised draft.</p>`;
    const where = this.scopeServer ? `${this.scopeServer}'s` : 'your';
    const steps = [
      { after: 0, text: `Reading ${where} tools and current rules` },
      { after: 1, text: 'Writing the rule' },
      { after: 4, text: 'Checking it against example calls' },
    ];
    const current = steps.filter((s) => this._elapsed >= s.after).length - 1;
    return html`
      <div class="loading-container" data-testid="generate-progress">
        <sl-spinner></sl-spinner>
        <ol class="progress-steps">
          ${steps.map(
            (step, index) =>
              html`<li
                class=${index < current ? 'done' : index === current ? 'now' : ''}
              >
                ${step.text}
              </li>`
          )}
        </ol>
        <span class="elapsed">${this._elapsed} s</span>
      </div>
    `;
  }

  private _startProgress() {
    this._elapsed = 0;
    this._stopProgress();
    this._timer = setInterval(() => (this._elapsed += 1), 1000);
  }

  private _stopProgress() {
    if (this._timer) clearInterval(this._timer);
    this._timer = null;
  }

  private _focusInput(event?: Event): void {
    if (
      event &&
      (event.target !== event.currentTarget ||
        this.shadowRoot?.activeElement !== event.target)
    )
      return;
    if (!this.open || this._loading || this._saving) return;
    const field =
      !this.scopeTool && this._activeTab === 'audit'
        ? 'sl-input'
        : 'sl-textarea';
    this.renderRoot.querySelector<HTMLElement>(field)?.focus();
  }

  private async _discardAndFocus(): Promise<void> {
    if (this._saving) return;
    this._discard();
    const review = this._review;
    await this.updateComplete;
    if (this._isCurrent(review)) this._focusInput();
  }

  private _cancelGenerate(): void {
    if (this._loading) void this._discardAndFocus();
  }

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('auth-change', this._checkIdentity);
  }

  disconnectedCallback(): void {
    window.removeEventListener('auth-change', this._checkIdentity);
    this.open = false;
    super.disconnectedCallback();
  }

  /** The exact rules a person can check against the tool's arguments. */
  private _renderExactRules() {
    const rules = this._changes.flatMap((change) =>
      change.rules.filter((rule) => rule.new).map((rule) => ({ change, rule }))
    );
    if (rules.length === 0) return '';
    const actionLabel: Record<string, string> = {
      require_approval: 'Ask for approval',
      deny: 'Block',
      allow: 'Allow',
    };
    return html`
      <ul class="rule-lines" data-testid="generate-rules">
        ${rules.map(
          ({ change, rule }) =>
            html`<li class="rule-line">
              <div>
                <span class="label">Tool</span><code>${change.tool}</code>
                <span class="label">on</span>${change.server_label}
              </div>
              <div>
                <span class="label">When</span><code>${rule.expression}</code>
              </div>
              <div>
                <span class="label">Then</span
                >${actionLabel[rule.action] || rule.action}${
                  rule.approval_workflow
                    ? ` (${approvalRouteLabel(rule.approval_workflow)})`
                    : ''
                }
              </div>
            </li>`
        )}
      </ul>
    `;
  }

  private _handleTabChange(e: CustomEvent<{ name: string }>): void {
    this._activeTab = e.detail.name;
    this._invalidateEditedReview();
  }

  private get _isMissingModelError(): boolean {
    return /no ai model/i.test(this._error);
  }

  private async _loadCurrentYaml(signal: AbortSignal): Promise<string> {
    if (this.currentYaml.trim()) {
      return this.currentYaml;
    }
    const response = await fetchWithAuth(
      REST_API_PREFIX + '/policies/export?format=yaml',
      { signal }
    );
    const yaml = response.ok ? await response.text() : '';
    if (!yaml.trim()) {
      throw new Error('Could not load the current policy file. Try again.');
    }
    return yaml;
  }

  private async _loadDiffSummary(
    yamlText: string,
    signal: AbortSignal
  ): Promise<string> {
    const response = await fetchWithAuth(REST_API_PREFIX + '/policies/diff', {
      method: 'POST',
      body: policyFile(yamlText),
      signal,
      retryAuth: false,
    }).catch(() => null);
    if (response?.status === 401 || response?.status === 403) {
      throw new Error(
        'Could not verify access to this policy file. Check your access and try again.'
      );
    }
    if (!response?.ok) return '';
    const data = await response.json().catch(() => null);
    return data?.summary || '';
  }

  /** The general generation helpers retry on 401. Only a click may spend again. */
  private async _requestPolicy(signal: AbortSignal): Promise<GeneratedPolicy> {
    const audit = !this.scopeTool && this._activeTab === 'audit';
    const body = audit
      ? { start_date: this._startDate || null, end_date: this._endDate || null }
      : {
          prompt: this._prompt,
          include_current_config: this.scopeTool ? true : this._includeContext,
          scope_mcp_server_name: this.scopeServer || undefined,
          scope_tool_name: (this.scopeServer && this.scopeTool) || undefined,
        };
    const response = await fetchWithAuth(
      REST_API_PREFIX +
        (audit ? '/policies/generate-from-audit' : '/policies/generate'),
      {
        method: 'POST',
        signal,
        retryAuth: false,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }
    );
    if (response.ok) return response.json();
    const data = await response.json().catch(() => null);
    const message = extractErrorMessage(
      data,
      audit
        ? 'Failed to generate a policy file from audit logs'
        : 'Failed to generate a policy file'
    );
    if (data?.detail?.code === 'unknown_references') {
      const problems = data.detail.problems;
      throw new PolicyReferenceError(
        message,
        Array.isArray(problems) ? problems : []
      );
    }
    throw new Error(message);
  }

  private _publishPreview(result: GeneratedPolicy): void {
    this._matches = result.tool_matches ?? [];
    this._warnings = result.warnings || [];
    this._deviations = result.deviations ?? [];
    this._requestedDraft = result.requested_draft;
  }

  private async _generate(revision?: GeneratedPolicy): Promise<void> {
    this._checkIdentity();
    if (!this.isConnected || !this.open || this._loading || this._saving)
      return;
    this._discard();
    const intent = this._callerIntent;
    if (intent) {
      openRuleEditor(this, undefined, undefined, {
        editor: this.proposalOnly ? 'proposal' : 'advanced',
        caller: intent.caller,
        intent: { ...intent, server: this.scopeServer, tool: this.scopeTool },
      });
      this._handleClose();
      return;
    }
    if (this.proposalOnly) return;
    const review = this._review;
    this._inputs = this._reviewInputs();
    this._loading = true;
    if (!revision) this._startProgress();

    try {
      if (this.verifyEditor) {
        const verified = await this.verifyEditor();
        if (!this._isCurrent(review)) return;
        if (!verified) return this._handleClose();
      }
      const result = revision ?? (await this._requestPolicy(review.signal));
      if (!this._isCurrent(review)) return;
      if (result.already) {
        this._publishPreview(result);
        // The server compared the proposal with the current rules: nothing
        // changes, so there is nothing to save.
        this._already = result.already;
        return;
      }
      if (
        this.verifyEditor &&
        (!result.unchanged_elsewhere ||
          !result.changes?.length ||
          result.changes.some(
            (c) => c.server !== this.scopeServer || c.tool !== this.scopeTool
          ))
      ) {
        throw new Error(
          'The draft could not be verified for this tool alone. Review your selection and try again.'
        );
      }
      const conditions =
        result.changes?.flatMap((change) =>
          change.rules
            .filter(
              (rule) =>
                rule.new &&
                rule.expression?.trim() &&
                !isEveryCall(rule.expression)
            )
            .map((rule) => rule.expression)
        ) ?? [];
      const inspected = /(?:^|[^.\w])(?:code|sql)\s*\./;
      if (
        this.freeFormCode &&
        conditions.some(
          (expression) =>
            !inspected.test(expression) || /\bargs\b/.test(expression)
        )
      ) {
        throw new Error(
          'The draft tried to match the contents of the code. Use an inspection preset or require approval for every call.'
        );
      }
      if (
        (conditions.some((expression) => inspected.test(expression)) ||
          (this.verifyEditor && conditions.length > 1)) &&
        (!result.checks?.length ||
          result.checks.some((c) => !c.ok || c.outcome !== c.expected))
      ) {
        throw new Error(
          'The draft needs verified examples before it can be saved.'
        );
      }
      if (!result.yaml?.trim())
        throw new Error('No policy file was generated. Try again.');
      const current = await this._loadCurrentYaml(review.signal);
      if (!this._isCurrent(review)) return;
      const prior = readDraft(current);
      const draft = readDraft(result.yaml);
      const unchanged = yamlDocumentsEqual(current, result.yaml);
      const diff = unchanged ? '' : unifiedYamlDiff(current, result.yaml);
      const summary = unchanged
        ? ''
        : await this._loadDiffSummary(result.yaml, review.signal);
      if (!this._isCurrent(review)) return;
      // The new editor loads its routes on demand. Keep this read tied to
      // the same identity and review lifetime as the policy diff.
      this._reviewRoutes = [];
      if (
        this.verifyEditor &&
        !this.workflows.length &&
        result.changes?.some((c) =>
          c.rules.some((r) => r.new && r.action === 'require_approval')
        )
      ) {
        const routes = await getApprovalWorkflows(
          'no-store',
          review.signal
        ).catch(() => []);
        if (!this._isCurrent(review)) return;
        this._reviewRoutes = Array.isArray(routes) ? routes : [];
      }
      this._publishPreview(result);
      this._checks = result.checks || [];
      this._unchangedElsewhere = Boolean(result.unchanged_elsewhere);
      this._changes = withWorkflowRules(
        result.changes || [],
        prior.tools,
        draft.tools
      );
      this._modelChanges = draft.models.filter(
        (rule) =>
          !prior.models.some(
            (old) => JSON.stringify(old) === JSON.stringify(rule)
          )
      );
      this._generatedYaml = result.yaml;
      this._unchanged = unchanged;
      this._unifiedDiff = diff;
      this._diffSummary = summary;
    } catch (err) {
      if (!this._isCurrent(review)) return;
      this._error = err instanceof Error ? err.message : 'Generation failed';
      if (err instanceof PolicyReferenceError) {
        this._problems = err.problems;
      }
    } finally {
      if (this._isCurrent(review)) {
        this._loading = false;
        this._stopProgress();
      }
    }
  }

  private _downloadYaml() {
    const blob = new Blob([this._generatedYaml], {
      type: 'application/x-yaml',
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'generated-policy.yaml';
    a.click();
    URL.revokeObjectURL(url);
  }

  /**
   * Save applies the proposal in one step and tells the page to reload.
   * The plain-words summary above is the review; there is no second diff.
   */
  private async _applyPolicy(): Promise<void> {
    const review = this._review;
    if (
      this.proposalOnly ||
      !this._isCurrent(review) ||
      !this._generatedYaml ||
      this._saving ||
      this._needsScopeConfirmation ||
      this._loading ||
      this._unchanged
    )
      return;

    const identity = this._identity;
    const yaml = this._generatedYaml;
    const workflow = this._approvalWorkflow;
    const destination = workflow ? approvalDestinationSentence(workflow) : '';
    const editHref =
      workflow && !postsToSlack(workflow) ? workflowEditHref(workflow) : '';
    this._saving = true;
    this._error = '';
    try {
      if (this.verifyEditor) {
        const verified = await this.verifyEditor();
        if (!this._isCurrent(review)) return;
        if (!verified) return this._handleClose();
      }
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/upload',
        {
          method: 'POST',
          body: policyFile(yaml),
          signal: review.signal,
          retryAuth: false,
        }
      );
      if (!this._isCurrent(review)) return;
      const data = await response.json().catch(() => null);
      if (!this._isCurrent(review)) return;
      if ((!response.ok && response.status < 500) || data?.success === false) {
        if ([401, 403, 409].includes(response.status)) this._discard();
        this._error = extractErrorMessage(
          data,
          data?.errors?.join(' ') || 'The rule could not be saved.'
        );
        const warnings = data?.detail?.warnings ?? data?.warnings;
        if (Array.isArray(warnings)) {
          this._warnings = [...new Set([...this._warnings, ...warnings])];
        }
        this._confirmEvery = false;
        return;
      }
      if (!response.ok || data?.success !== true) {
        this._unconfirmedSave();
        return;
      }
      const warnings = Array.isArray(data.warnings)
        ? data.warnings.join(' ')
        : '';
      showToast(
        warnings
          ? `Policy file saved with warnings. ${warnings}`
          : `Rule saved. ${destination}`.trim(),
        warnings ? 'warning' : 'success',
        editHref
          ? {
              label: 'Add Slack',
              onClick: () => {
                if (!this.open && identity === getConsoleAuthIdentity())
                  Router.go(editHref);
              },
            }
          : undefined
      );
      this.dispatchEvent(
        new CustomEvent('policy-saved', {
          detail: { yaml },
          bubbles: true,
          composed: true,
        })
      );
      if (this._isCurrent(review)) this._handleClose();
    } catch {
      if (this._isCurrent(review)) this._unconfirmedSave();
    } finally {
      if (this._isCurrent(review)) this._saving = false;
    }
  }

  private _unconfirmedSave(): void {
    this._discard();
    this._error =
      'We could not confirm the save. Check the current policy file before trying again.';
  }

  private _discard(): void {
    this._review.abort();
    this._review = new AbortController();
    this._inputs = undefined;
    this._stopProgress();
    this._loading = false;
    this._saving = false;
    this._confirmEvery = false;
    this._modelChanges = [];
    this._changes = [];
    this._matches = [];
    this._deviations = [];
    this._requestedDraft = null;
    this._keptDraft = false;
    this._checks = [];
    this._already = null;
    this._unchangedElsewhere = false;
    this._problems = [];
    this._generatedYaml = '';
    this._unifiedDiff = '';
    this._unchanged = false;
    this._diffSummary = '';
    this._warnings = [];
    this._error = '';
  }

  private _handleClose(): void {
    if (!this.open) return;
    this.open = false;
    this.dispatchEvent(new CustomEvent('closed'));
  }

  private _handleHide(event: Event): void {
    if (event.target !== event.currentTarget) return;
    // Let Shoelace finish hiding the old panel before showing it again.
    this._hiding = true;
    this._handleClose();
  }

  private _handleAfterHide(event: Event): void {
    if (event.target !== event.currentTarget) return;
    if (!this._hiding) this._handleClose();
    this._hiding = false;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'policy-generate-dialog': PolicyGenerateDialog;
  }
}
