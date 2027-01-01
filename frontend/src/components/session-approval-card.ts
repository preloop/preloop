import { batchLines, hasToolArguments } from '../utils/approval-batches';
import { visibleText } from '../utils/visible-text';
import { callLabel } from '../utils/tool-label';
import { consoleHref } from '../console-route-aliases';
import { argumentInspection } from '../utils/argument-language';
import { hasExternalDecision } from '../actions/approval-actions';
import { scopesForRequest } from '../utils/talk-control';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { parseUTCDate } from '../utils/date';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import consoleStyles from '../styles/console-styles.css?inline';
import { customElement, property, state } from 'lit/decorators.js';
import { approveRequest, declineRequest, getApprovalRequest } from '../api';
import type { ApprovalRequest, ApprovalDecisionOptions } from '../types';
import {
  awaitsMyDecision,
  normalizeApprovalRequest,
  approvalStateLabel,
  approvalStateVariant,
  isAbandoned,
  approvalDecisionCause,
  timeoutNotice,
} from '../utils/approvals';
import './argument-changes';
import './approval-request-content';
import { visibleApprovalArguments } from '../utils/approval-identity';
import { requestNeedsForm } from '../actions/approval-actions';
import { confirmWithReason } from './confirm-dialog';
import './question-answer-panel';
import type { QuestionAnswerDetail } from './question-answer-panel';
import './answer-form';
import type { AnswerForm } from './answer-form';
import './approval-rule-context-block';

/** Decisions always pass through the existing authenticated workflow API. */
/** The resolved card's state chip, with a literal variant per state. */
function resolvedChip(variant: string, label: string) {
  if (variant === 'success')
    return html`<sl-badge pill class="chip" variant="success"
      >${label}</sl-badge
    >`;
  if (variant === 'danger')
    return html`<sl-badge pill class="chip" variant="danger"
      >${label}</sl-badge
    >`;
  return html`<sl-badge pill class="chip" variant="neutral"
    >${label}</sl-badge
  >`;
}

@customElement('session-approval-card')
export class SessionApprovalCard extends LitElement {
  @property({ attribute: false }) request!: ApprovalRequest;
  @property({ type: Boolean }) canDecide = false;
  /**
   * Scopes beyond `once` the agent supports. With any, Approve becomes
   * Allow once plus Allow for this session / Always allow.
   */
  @property({ attribute: false }) approvalScopes: Array<'session' | 'always'> =
    [];
  @property({ type: String }) author = '';

  /** Scopes this request can carry, never one the server would refuse. */
  private get scopes(): Array<'session' | 'always'> {
    return scopesForRequest(this.request, this.approvalScopes);
  }
  @property({ type: Number }) now = Date.now();
  @state() private busy = false;
  @state() private confirming = false;
  @state() private comment = '';
  @state() private error = '';
  @state() private voted = false;
  @state() private forbidden = false;
  // The console stylesheet carries the chip recipe and the link colour
  // (DESIGN.md, Chips and Contrast), which a shadow root does not inherit.
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        font-family: var(--sl-font-sans, system-ui, sans-serif);
        color: var(--sl-color-neutral-900);
        display: block;
        margin: 0.5rem 0;
      }
      article {
        border: 1px solid var(--sl-color-warning-400);
        border-radius: 0.5rem;
        padding: 0.8rem;
        background: var(--sl-color-neutral-50);
        overflow-wrap: anywhere;
      }
      article.resolved {
        border-color: var(--console-hairline, var(--sl-color-neutral-200));
        display: flex;
        gap: 0.6rem;
        align-items: center;
        padding: 0.4rem 0.8rem;
      }
      [data-batch] {
        max-height: 32vh;
        overflow: auto;
      }
      pre.command {
        background: var(--console-page, var(--sl-color-neutral-0));
        padding: 0.5rem 0.6rem;
        border-radius: var(--sl-border-radius-medium);
        font-family: var(--console-font-mono, ui-monospace, monospace);
      }
      article:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      .keys {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta, 0.8125rem);
      }
      kbd {
        font-family: var(
          --console-font-mono,
          'JetBrains Mono',
          ui-monospace,
          monospace
        );
      }
      header,
      .actions {
        display: flex;
        gap: 0.6rem;
        flex-wrap: wrap;
        align-items: center;
      }
      header {
        font-weight: 600;
      }
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        max-height: 20rem;
        overflow: auto;
      }
      textarea {
        font: inherit;
        box-sizing: border-box;
        width: 100%;
        margin: 0.5rem 0;
        color: inherit;
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-300);
      }
      button,
      a {
        min-height: 2.5rem;
      }
      button:focus-visible,
      a:focus-visible {
        outline: 2px solid var(--sl-color-primary-500);
      }
      .error {
        color: var(--sl-color-danger-700);
      }
      /* Phone: 44px tap targets for the decision (DESIGN.md D24). */
      @media (max-width: 720px) {
        .actions sl-button {
          --sl-input-height-medium: 44px;
          min-width: 44px;
        }
        button,
        a {
          min-height: 44px;
        }
      }
    `,
  ];
  protected willUpdate(changed: Map<string | number | symbol, unknown>): void {
    const previous = changed.get('request') as ApprovalRequest | undefined;
    if (this.request?.status !== 'pending') this.voted = false;
    if (previous && previous.id !== this.request.id) {
      this.busy = false;
      this.confirming = false;
      this.comment = '';
      this.error = '';
      this.voted = false;
      this.forbidden = false;
    }
  }
  private updatedRequest(request: ApprovalRequest): void {
    if (request.id !== this.request.id) return;
    this.dispatchEvent(
      new CustomEvent('session-approval-updated', {
        detail: request,
        bubbles: true,
        composed: true,
      })
    );
  }
  private async decide(
    approved: boolean,
    options: ApprovalDecisionOptions = {}
  ): Promise<void> {
    if (
      !this.isConnected ||
      this.busy ||
      this.voted ||
      !this.canDecide ||
      hasExternalDecision(this.request) ||
      !awaitsMyDecision(this.request)
    )
      return;
    const id = this.request.id;
    this.busy = true;
    this.error = '';
    try {
      const updated = await (approved ? approveRequest : declineRequest)(id, {
        comment: this.comment,
        ...(approved && { arguments_version: this.request.arguments_version }),
        ...options,
      });
      if (this.request.id !== id) return;
      this.updatedRequest(updated);
      this.voted = updated.status === 'pending';
      this.comment = '';
    } catch (error) {
      if (this.request.id !== id) return;
      if ((error as { status?: number }).status === 403) this.forbidden = true;
      const detail = (
        error as { detail?: { errors?: import('../types').AnswerFieldError[] } }
      ).detail;
      const form =
        this.renderRoot.querySelector<AnswerForm>('answer-form') ||
        this.renderRoot
          .querySelector('question-answer-panel')
          ?.shadowRoot?.querySelector<AnswerForm>('answer-form');
      if (Array.isArray(detail?.errors)) form?.setServerErrors(detail.errors);
      this.error =
        error instanceof Error
          ? error.message
          : 'Decision failed. Retry after refreshing the request.';
      try {
        const updated = await getApprovalRequest(id);
        if (this.request.id === id) this.updatedRequest(updated);
      } catch {
        /* Keep the error and allow an explicit retry. */
      }
    } finally {
      if (this.request.id === id) this.busy = false;
    }
  }
  /** Put keyboard focus on the card, where Y and N decide. */
  public focusChoices(): boolean {
    const article = this.renderRoot.querySelector<HTMLElement>(
      'article[data-keyboard-choices]'
    );
    article?.focus({ preventScroll: true });
    return Boolean(article);
  }

  /**
   * The CLI's inline choice, by key: Y or 1 approves, N or 2 denies (still
   * through the deny confirmation). Keys typed into the comment box or a
   * form are text, not choices.
   */
  private onChoiceKey(event: KeyboardEvent): void {
    if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing)
      return;
    const origin = event.composedPath()[0] as HTMLElement | undefined;
    if (
      origin &&
      (origin.isContentEditable ||
        ['INPUT', 'TEXTAREA', 'SELECT'].includes(origin.tagName) ||
        origin.closest?.('answer-form, question-answer-panel'))
    )
      return;
    const key = event.key.toLowerCase();
    if (key === 'y' || key === '1') {
      event.preventDefault();
      if (!this.busy && !this.confirming) void this.approve();
    } else if (key === 'n' || key === '2') {
      event.preventDefault();
      void this.deny();
    }
  }

  private async approve(
    scope: 'once' | 'session' | 'always' | null = null
  ): Promise<void> {
    if (this.request.require_reason && !this.comment.trim()) {
      this.error = 'Give a reason before approving.';
      this.renderRoot.querySelector('textarea')?.focus();
      return;
    }
    const form = this.renderRoot.querySelector<AnswerForm>('answer-form');
    if (form && !form.validate()) return;
    await this.decide(true, {
      answer: form ? form.answer : null,
      ...(scope ? { scope } : {}),
    });
  }
  private async deny(): Promise<void> {
    if (this.busy || this.confirming) return;
    const id = this.request.id;
    this.confirming = true;
    try {
      const comment = await confirmWithReason(
        {
          title: 'Deny this request?',
          message: `${callLabel(this.request)} will not run.`,
          detail: 'The agent receives the denial and continues without it.',
          confirmLabel: 'Deny',
          variant: 'danger',
        },
        this.request.require_reason,
        this.comment
      );
      if (comment !== null && this.request.id === id) {
        this.comment = comment;
        await this.decide(false);
      }
    } finally {
      this.confirming = false;
    }
  }
  render() {
    if (!this.request) return nothing;
    const r = normalizeApprovalRequest(this.request, this.now);
    const unanswered = ['timeout', 'question_default'].includes(
      r.auto_approved_reason ?? ''
    );
    const unansweredLabel = approvalDecisionCause(r).label;
    const enabled =
      this.canDecide &&
      !hasExternalDecision(r) &&
      !this.forbidden &&
      awaitsMyDecision(r, this.now) &&
      !this.voted;
    const keyboardChoices = enabled && !r.is_question;
    const resolution = resolvedLine(r.status, (r as { scope?: unknown }).scope);
    if (resolution && r.resolved_at && !r.is_question) {
      // A decided request collapses to one line, like native approvals.
      const by = unanswered
        ? 'Preloop'
        : r.was_bypassed
          ? 'Bypass'
          : r.decided_by_ai
            ? 'AI decision'
            : r.decided_by_human
              ? 'Human decision'
              : '';
      return html`<article
        class="resolved"
        aria-label=${`Approval for ${callLabel(r)}`}
        data-testid="approval-resolved"
      >
        <header>
          <span>${callLabel(r)}</span>${resolvedChip(
            unanswered ? 'neutral' : approvalStateVariant(r),
            unanswered
              ? unansweredLabel
              : approvalStateVariant(r) === 'warning'
                ? approvalStateLabel(r)
                : resolution
          )}
        </header>
        ${by ? html`<span class="keys">Resolved · ${by}</span>` : nothing}
        <a href=${consoleHref(`/console/approval/${encodeURIComponent(r.id)}`)}
          >Details</a
        >
      </article>`;
    }
    const withheld =
      r.rule_context?.reference_only ||
      r.tool_args?._preloop_reference === true;
    const args = withheld ? {} : visibleApprovalArguments(r.tool_args);
    const command = commandOf(args);
    const batches = hasToolArguments(r) ? batchLines(args) : [];
    return html`<article
      aria-label=${`Approval for ${callLabel(r)}`}
      tabindex=${keyboardChoices ? '0' : nothing}
      ?data-keyboard-choices=${keyboardChoices}
      aria-keyshortcuts=${keyboardChoices ? 'Y N 1 2' : nothing}
      @keydown=${keyboardChoices ? (event: KeyboardEvent) => this.onChoiceKey(event) : nothing}
    >
      <header>
        <span>${callLabel(r)}</span
        ><sl-badge
          pill
          class="chip"
          variant=${unanswered ? 'neutral' : approvalStateVariant(r)}
          >${unanswered ? unansweredLabel : approvalStateLabel(r)}</sl-badge
        >
      </header>
      ${r.agent_reasoning ? html`<p><strong>Why the agent wants this</strong><br />${visibleText(r.agent_reasoning)}</p>` : nothing}
      ${
        command
          ? html`<pre
              class="command"
              data-testid="approval-command"
            ><code>${visibleText(command)}</code></pre>`
          : html`<p>${visibleText(r.summary || '')}</p>`
      }
      ${
        r.argument_changes?.length
          ? html`<argument-changes
              .changes=${r.argument_changes}
              .history=${r.argument_history ?? []}
            ></argument-changes>`
          : nothing
      }
      ${isAbandoned(r) && r.execution_notice ? html`<p>${r.execution_notice}</p>` : nothing}
      ${r.status === 'pending' && r.timeout_approval_notice ? html`<p>${timeoutNotice(r.timeout_approval_notice, r.expires_at, this.now)}</p>` : nothing}
      <div>
        Requested
        ${parseUTCDate(r.requested_at).toLocaleString()}${r.expires_at && !isAbandoned(r) ? ` · Expires ${parseUTCDate(r.expires_at).toLocaleString()}` : ''}
      </div>
      ${r.external_url ? html`<p>The decision is made on the external service. <a href=${r.external_url} rel="noopener noreferrer" referrerpolicy="no-referrer">Decide on external service</a></p>` : nothing}
      <approval-rule-context-block
        .ruleContext=${r.rule_context ?? null}
      ></approval-rule-context-block>
      ${
        withheld
          ? html`<p>Arguments withheld</p>`
          : html`<details>
              <summary>Arguments</summary>
              <approval-request-content
                outline
                .args=${args}
                .inspection=${argumentInspection(r.rule_context)}
              ></approval-request-content>
            </details>`
      }
      ${batches.length ? html`<p data-batch>${batches.join(' · ')}</p>` : nothing}
      ${
        enabled
          ? html` ${
              r.is_question
                ? html`<question-answer-panel
                    compact
                    .question=${r.question || r.summary || callLabel(r)}
                    .options=${r.question_options || []}
                    .allowFreeText=${r.allow_free_text || false}
                    .inputSchema=${r.question_schema ?? null}
                    .items=${r.question_items || []}
                    .author=${this.author}
                    .submitting=${this.busy}
                    @question-answer=${(event: CustomEvent<QuestionAnswerDetail>) => this.decide(true, { selected_option: event.detail.selectedOption, answer_text: event.detail.answerText, answer: event.detail.answer, comment: event.detail.comment ?? this.comment })}
                    @question-dismiss=${() => this.deny()}
                  ></question-answer-panel>`
                : html` ${requestNeedsForm(r) ? html`<answer-form .schema=${r.question_schema} .items=${r.question_items || []} .author=${this.author} .disabled=${this.busy}></answer-form>` : nothing}
                    <label
                      >${r.require_reason ? 'Reason (required)' : 'Comment (optional)'}<textarea
                        .value=${this.comment}
                        ?disabled=${this.busy}
                        @input=${(event: Event) => (this.comment = (event.target as HTMLTextAreaElement).value)}
                      ></textarea>
                    </label>
                    <div class="actions">
                      ${
                        this.scopes.length
                          ? html`<sl-button
                                ?disabled=${this.busy || this.confirming}
                                variant="success"
                                data-testid="approve-once"
                                @click=${() => this.approve('once')}
                                >${this.busy ? 'Posting…' : 'Allow once'}</sl-button
                              >${
                                this.scopes.includes('session')
                                  ? html`<sl-button
                                      ?disabled=${this.busy || this.confirming}
                                      variant="success"
                                      outline
                                      data-testid="approve-session"
                                      @click=${() => this.approve('session')}
                                      >Allow for this session</sl-button
                                    >`
                                  : nothing
                              }${
                                this.scopes.includes('always')
                                  ? html`<sl-button
                                      ?disabled=${this.busy || this.confirming}
                                      variant="success"
                                      outline
                                      data-testid="approve-always"
                                      @click=${() => this.approve('always')}
                                      >Always allow</sl-button
                                    >`
                                  : nothing
                              }`
                          : html`<sl-button
                              ?disabled=${this.busy || this.confirming}
                              variant="success"
                              @click=${() => this.approve()}
                            >
                              ${this.busy ? 'Posting…' : 'Approve'}</sl-button
                            >`
                      }<sl-button
                        ?disabled=${this.busy || this.confirming}
                        variant="danger"
                        outline
                        @click=${() => this.deny()}
                      >
                        Deny
                      </sl-button>
                      <span class="keys" data-testid="approval-keys"
                        ><kbd>Y</kbd> approve · <kbd>N</kbd> deny</span
                      >
                    </div>`
            }`
          : nothing
      }
      ${this.voted || (r.status === 'pending' && r.my_decision) ? html`<p role="status">Your vote was recorded. Waiting for the remaining approvers.</p>` : nothing}
      ${this.error ? html`<p class="error" role="alert">${this.error}</p>` : nothing}
      ${r.resolved_at ? html`<p>Resolved ${parseUTCDate(r.resolved_at).toLocaleString()} · ${unanswered ? 'Preloop' : r.was_bypassed ? 'Bypass' : r.decided_by_ai ? 'AI decision' : r.decided_by_human ? 'Human decision' : 'Decision attribution unavailable'}</p>` : nothing}
      ${r.approver_comment ? html`<p>${visibleText(r.approver_comment)}</p>` : nothing}
      <a href=${consoleHref(`/console/approval/${encodeURIComponent(r.id)}`)}
        >Approval details</a
      >
    </article>`;
  }
}

/** The shell command a tool call runs, when its arguments name one. */
export function commandOf(args: unknown): string | null {
  if (!args || typeof args !== 'object') return null;
  const value = (args as Record<string, unknown>).command;
  if (typeof value === 'string' && value.trim()) return value;
  if (Array.isArray(value) && value.every((part) => typeof part === 'string')) {
    return value.join(' ') || null;
  }
  return null;
}

/** One-line outcome of a decided request, or null while undecided. */
export function resolvedLine(status: unknown, scope: unknown): string | null {
  const scopes: Record<string, string> = {
    once: 'once',
    session: 'for this session',
    always: 'always',
  };
  const suffix =
    typeof scope === 'string' && scopes[scope] ? ` ${scopes[scope]}` : '';
  if (status === 'approved') return `Approved${suffix}`;
  if (status === 'denied' || status === 'declined') return 'Denied';
  return null;
}
