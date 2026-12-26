import {
  css,
  html,
  LitElement,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import { answerWorkerQuestion, type WorkerAnswerReceipt } from '../api';
import {
  INBOX_CHANGED_EVENT,
  pendingDecision,
  type InboxRow,
} from '../console-inbox-item';
import { consoleHref } from '../console-route-aliases';
import { currentConsoleSession } from '../console-session';
import { hasPermission, type UserPermissions } from '../permissions';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  continueWith,
  effectLabel,
  planLine,
  planOf,
  planSummary,
  receiptLine,
  receiptOf,
  sameWay,
  wayLabel,
  waysOf,
  type ContinuationReceipt,
  type IfDecided,
  type Way,
} from '../utils/continuation';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import { shortSessionId } from '../utils/note-session';
import { pullRequestLink } from '../utils/pull-request-link';
import type { InboxDecidedDetail } from './inbox-decision';
import type { NoticeDismissDetail } from './inbox-notice';

/** Longest answer the server takes. */
const ANSWER_LIMIT = 2000;

/** The recorded facts of one supervised worker, as the Inbox projects them. */
export interface WorkerEvidence {
  source: 'worker';
  worker_state: 'needs_owner' | 'failed' | 'ended_without_outcome';
  spawn_id: string;
  worker: string;
  task?: string | null;
  session_id?: string | null;
  parent_session_id?: string | null;
  parent?: string | null;
  running?: boolean;
  outcome_id?: string | null;
  question?: string | null;
  summary?: string | null;
  links?: string[];
  exit_code?: number | null;
  exit_signal?: number | null;
  exited_at?: string | null;
  /** The session an answer goes to. */
  answer_to?: {
    kind: 'worker' | 'parent';
    session_id: string;
    /** The alias, else the title, which is often the first prompt. */
    name?: string | null;
    alias?: string | null;
    /** The managed agent that runs the session. */
    agent?: string | null;
  } | null;
  can_answer?: boolean;
  answer_blocked?: {
    message?: string | null;
    resume_command?: string | null;
  };
  /** How the answer reaches that session; decided by the server. */
  answer_delivery?: {
    mode: 'prompt' | 'note';
    queued: boolean;
    reason?: string | null;
  };
  undelivered_answer?: { state: string; text?: string | null };
  /** Set in Decided. */
  comment?: string | null;
  answered_by?: string | null;
  answer_state?: string | null;
  /** What the answer did next, on an answered row. */
  continuation?: unknown;
}

/** Whether a row is a supervised worker rather than an approval or a notice. */
export function isWorkerRow(row: InboxRow): boolean {
  return row.evidence?.source === 'worker';
}

/** Session page that shows this worker's own result. */
function workerHref(evidence: WorkerEvidence): string | null {
  const session = evidence.session_id ?? evidence.parent_session_id;
  return session
    ? consoleHref(
        `/console/runtime-sessions/${encodeURIComponent(session)}?spawn_id=${encodeURIComponent(evidence.spawn_id)}`
      )
    : null;
}

/** How an answer is read, said before it is sent and after. */
function reading(mode: 'prompt' | 'note', queued: boolean): string {
  if (mode === 'note') {
    return 'It is a note, read at the next step of that session.';
  }
  return queued
    ? 'It is queued there as the next prompt.'
    : 'It starts a turn there.';
}

/**
 * The reader of an answer. The worker goes by its alias, as in the title of
 * the row. A parent goes by its alias or agent and a short session reference:
 * its title is often the first prompt, which reads as an instruction.
 */
function readerName(
  evidence: WorkerEvidence,
  target: WorkerEvidence['answer_to'] = evidence.answer_to
): string {
  if (target?.kind === 'worker') return `worker ${evidence.worker}`;
  if (!target) return 'the session that started it';
  const who = [target.alias, target.agent].filter(Boolean).join(', ');
  const session = `session ${shortSessionId(target.session_id)}`;
  return `its parent, ${who ? `${who}, ` : ''}${session}`;
}

function refusal(error: unknown): string {
  const { status, message, code } = error as {
    status?: number;
    message?: string;
    code?: string;
  };
  if (status === 404) return 'This worker is no longer available to you.';
  if (status === 403) return 'You may not send text to sessions.';
  if (code === 'answer_not_delivered')
    return `The answer reached nobody, so the question stays here. ${message ?? ''}`.trim();
  if (status === 422 && /way of continuing/.test(message ?? ''))
    return 'What happens next changed. Check the line under the button, then send again.';
  if (status !== undefined && status < 500 && message) return message;
  return 'Could not confirm that the answer was sent. Check the session before you send it again.';
}

/**
 * A supervised worker in the Inbox and on Home: its question with a place to
 * answer it, or its failure with the evidence and Mark as handled.
 *
 * The answer goes where the work can go on, which is not always the worker,
 * so the row names the reader before and after sending.
 */
@customElement('inbox-worker')
export class InboxWorker extends LitElement {
  @property({ attribute: false }) row?: InboxRow;
  /** The caller's permissions, `null` when access control is off. */
  @property({ attribute: false }) permissions: UserPermissions = undefined;
  /** On Home: one line, opened to answer. */
  @property({ type: Boolean }) compact = false;

  @state() private draft = '';
  @state() private busy = false;
  @state() private error = '';
  @state() private opened = false;
  /** The draft was written for an earlier question. */
  @state() private outdated = false;
  /** The way of continuing picked from the menu. None means the default. */
  @state() private way: Way | null = null;
  /**
   * The server refused the plan on screen. Its default is not sent either:
   * Send waits until the row was read again.
   */
  @state() private stalePlan = false;
  private asked?: string | null;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      p {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-body);
      }
      .words {
        white-space: pre-wrap;
      }
      .question {
        color: var(--sl-color-neutral-900);
      }
      .note {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      dl {
        margin: 0 0 var(--sl-spacing-small);
      }
      .fact {
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      dt {
        font-size: var(--console-text-body);
        color: var(--sl-color-neutral-900);
      }
      dd {
        margin: 2px 0 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      sl-textarea {
        margin-bottom: var(--sl-spacing-x-small);
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        align-items: center;
      }
      .scope {
        margin: 0;
      }
      .next {
        margin: var(--sl-spacing-x-small) 0 0;
      }
      .link-button {
        display: inline-flex;
        align-items: center;
        gap: var(--sl-spacing-3x-small);
        border: 0;
        background: none;
        padding: 0;
        font: inherit;
        font-size: var(--console-text-meta);
        color: var(--console-link-color);
        cursor: pointer;
      }
      :host([compact]) p {
        margin-bottom: var(--sl-spacing-x-small);
      }
      .command {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        background: var(--console-page);
        border-radius: var(--sl-border-radius-medium);
      }
      code {
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        white-space: pre-wrap;
      }
      a {
        color: var(--console-link-color);
      }
      [role='alert'] {
        font-size: var(--console-text-meta);
        color: var(--sl-color-danger-700);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        a,
        .link-button {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
        /* Part of a sentence: it wraps with it, and stays easy to press. */
        #reader a {
          display: inline;
          padding-block: 12px;
        }
      }
    `,
  ];

  protected willUpdate(changed: PropertyValues<this>): void {
    if (!changed.has('row')) return;
    // The row as the server has it now, with its plan.
    this.stalePlan = false;
    if (changed.get('row')?.id !== this.row?.id) this.way = null;
    const asked = this.evidence?.outcome_id;
    // A draft for one question must not go out as the answer to the next. It is
    // kept, but Send waits until the person edits it for the new question.
    if (this.asked && asked !== this.asked && this.draft.trim()) {
      this.outdated = true;
      this.error =
        'The worker asked something else. Edit your answer for this question to send it.';
    }
    this.asked = asked;
  }

  private get evidence(): WorkerEvidence | undefined {
    return this.row?.evidence as unknown as WorkerEvidence | undefined;
  }

  /** What an answer does next, while one can still be sent. */
  private get plan(): IfDecided | null {
    return this.row?.state === 'waiting' ? planOf(this.row) : null;
  }

  /** The picked way while the plan still offers it, else the default. */
  private get chosen(): Way | null {
    const plan = this.plan;
    if (!plan) return null;
    const ways = waysOf(plan);
    return ways.find((way) => sameWay(way, this.way)) ?? ways[0];
  }

  /** What was recorded, in one or two sentences, for the place the row leaves. */
  private sentText(
    evidence: WorkerEvidence,
    receipt: WorkerAnswerReceipt
  ): string {
    const next = receiptOf(receipt.continuation);
    const to = receipt.delivered_to;
    if (next?.action === 'resume' || next?.action === 'start')
      return `Answer sent. ${receiptLine(next)}.`;
    if (next?.action === 'hold') {
      if (next.fallback_from?.length) return `${receiptLine(next)}.`;
      if (!to) return 'Answer recorded. Nothing was started.';
      return next.reason ?? `Answer kept for ${readerName(evidence, to)}.`;
    }
    if (!to) return 'Answer recorded.';
    return (
      `Answer sent to ${readerName(evidence, to)}.` +
      ` ${reading(receipt.delivery, receipt.queued)}`
    );
  }

  /** Focus the first thing to do. False when there is only text. */
  focusDecision(options?: FocusOptions): boolean {
    const target = this.renderRoot.querySelector<HTMLElement>(
      'sl-textarea, sl-button, a'
    );
    target?.focus(options);
    return Boolean(target);
  }

  private async open(): Promise<void> {
    this.opened = true;
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('sl-textarea, a')?.focus();
  }

  private async send(): Promise<void> {
    const { row, evidence } = this;
    const answer = this.draft.trim();
    if (
      !row ||
      !evidence?.outcome_id ||
      !answer ||
      this.busy ||
      this.outdated ||
      this.stalePlan
    )
      return;
    this.busy = true;
    this.error = '';
    const settle = pendingDecision();
    let receipt: WorkerAnswerReceipt;
    const picked = continueWith(this.chosen);
    try {
      receipt = await answerWorkerQuestion(
        evidence.spawn_id,
        evidence.outcome_id,
        answer,
        picked
      );
    } catch (error) {
      settle(true);
      this.error = refusal(error);
      if ((error as { status?: number }).status === 422) {
        // The item no longer offers the picked way. What it offers now is
        // not on screen yet, so nothing goes out before it was read again.
        this.way = null;
        if (picked) {
          this.stalePlan = true;
          currentConsoleSession()?.cache.invalidate(
            'console.inbox',
            'console.home.inbox'
          );
          window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
        }
      }
      return;
    } finally {
      this.busy = false;
    }
    this.draft = '';
    this.dispatchEvent(
      new CustomEvent<InboxDecidedDetail>('inbox-decided', {
        detail: {
          id: row.id,
          approved: true,
          text: this.sentText(evidence, receipt),
          // Recorded only: there is no session to open.
          ...(receipt.delivered_to && {
            href: consoleHref(
              `/console/runtime-sessions/${encodeURIComponent(receipt.delivered_to.session_id)}`
            ),
            linkLabel: 'Open session',
          }),
          ...(receipt.continuation && {
            receipt: receiptOf(receipt.continuation),
          }),
        },
        bubbles: true,
        composed: true,
      })
    );
    settle(false);
  }

  private handled(): void {
    if (!this.row) return;
    this.dispatchEvent(
      new CustomEvent<NoticeDismissDetail>('inbox-notice-dismiss', {
        detail: { row: this.row, reason: 'fixed' },
        bubbles: true,
        composed: true,
      })
    );
  }

  /**
   * Put the item away for the account. Also on a question: it may have been
   * settled elsewhere, or nobody may be left to read an answer.
   */
  private handledButton(): unknown {
    // A newer server lets the row itself be dismissed, in one place for all.
    return !this.compact &&
      this.row?.can_dismiss === undefined &&
      this.row?.fingerprint &&
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'manage_agents')
      ? html`<sl-button
            size="small"
            data-handled
            ?disabled=${this.busy}
            @click=${() => this.handled()}
            >Mark as handled for everyone</sl-button
          >
          <p class="note scope" data-scope>
            Takes it off the Inbox of everyone in this account. You can undo it
            here, or restore it later under Dismissed.
          </p>`
      : nothing;
  }

  private links(evidence: WorkerEvidence): unknown {
    const own = workerHref(evidence);
    const parent = evidence.parent_session_id;
    return html`${
      own
        ? html`<a href=${own} data-link="session"
            >${evidence.session_id ? 'Open session' : 'Open parent session'}</a
          >`
        : nothing
    }
    ${
      parent && evidence.session_id
        ? html`<a
            data-link="parent"
            href=${consoleHref(`/console/runtime-sessions/${encodeURIComponent(parent)}`)}
            >Open parent session</a
          >`
        : nothing
    }
    ${
      this.compact
        ? nothing
        : html`<a
            data-link="results"
            href=${consoleHref(`/console/worker-results${parent ? `?parent=${encodeURIComponent(parent)}` : ''}`)}
            >Worker results</a
          >`
    }`;
  }

  /** Where the answer will go, said before anything is typed. */
  private destination(evidence: WorkerEvidence): unknown {
    const to = evidence.answer_to;
    const name = to
      ? html`<a
          data-link="reader"
          title=${to.name ?? nothing}
          href=${consoleHref(`/console/runtime-sessions/${encodeURIComponent(to.session_id)}`)}
          >${readerName(evidence)}</a
        >`
      : readerName(evidence);
    const way = evidence.answer_delivery;
    const where =
      evidence.answer_to?.kind === 'worker'
        ? evidence.running
          ? html`Your answer goes to ${name}, which is still running.`
          : html`Your answer goes to ${name} and resumes it.`
        : html`This worker has ended. Your answer goes to ${name}, which can
          start it again.`;
    return html`<p class="note" id="reader">
      ${where} ${way ? reading(way.mode, way.queued) : nothing}
    </p>`;
  }

  private renderAnswer(evidence: WorkerEvidence): unknown {
    const lost = evidence.undelivered_answer;
    const blocked = evidence.answer_blocked;
    return html`${
        lost
          ? html`<p class="note" data-lost>
              ${lost.state === 'expired' ? 'An earlier answer was not read in time.' : 'An earlier answer could not be delivered.'}
              ${lost.text ? html`It said: ${lost.text}` : nothing}
            </p>`
          : nothing
      }
      ${
        evidence.can_answer
          ? html`${this.plan ? nothing : this.destination(evidence)}<sl-textarea
                size="small"
                rows="2"
                resize="auto"
                label="Answer"
                maxlength=${ANSWER_LIMIT}
                .value=${this.draft}
                ?disabled=${this.busy}
                @sl-input=${(event: Event) => {
                  this.draft = (event.target as HTMLTextAreaElement).value;
                  if (this.outdated) this.error = '';
                  this.outdated = false;
                }}
              ></sl-textarea>
              ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`
          : html`<p class="note" data-blocked>
                ${
                  blocked
                    ? `No answer can reach ${readerName(evidence)}: ${blocked.message ?? 'the session has ended.'}`
                    : evidence.answer_to
                      ? 'You may read this question, but not send text to sessions.'
                      : 'No session you can write to is left to read an answer.'
                }
              </p>
              ${
                blocked?.resume_command
                  ? html`<div class="command">
                      <code>${blocked.resume_command}</code>
                      <sl-copy-button
                        value=${blocked.resume_command}
                        copy-label="Copy command"
                      ></sl-copy-button>
                    </div>`
                  : nothing
              }`
      }
      <div class="actions">
        ${
          evidence.can_answer
            ? html`<sl-button
                  size="small"
                  variant="primary"
                  data-send
                  ?loading=${this.busy}
                  ?disabled=${this.busy || this.outdated || this.stalePlan || !this.draft.trim()}
                  @click=${() => void this.send()}
                  >${this.chosen ? effectLabel('Send', this.chosen, 'Send answer') : 'Send answer'}</sl-button
                >${this.renderWays()}`
            : nothing
        }
        ${this.links(evidence)}${this.handledButton()}
      </div>
      ${evidence.can_answer ? this.renderNext() : nothing}`;
  }

  /**
   * The other ways an answer can continue the work. Picking one changes what
   * the button says; nothing is sent until it is pressed.
   */
  private renderWays(): unknown {
    const plan = this.plan;
    const chosen = this.chosen;
    if (!plan || !chosen) return nothing;
    const ways = waysOf(plan);
    return html`<sl-dropdown placement="bottom-start" data-ways>
      <button
        slot="trigger"
        type="button"
        class="link-button"
        aria-label="Change what happens next"
        ?disabled=${this.busy}
      >
        Other ways<sl-icon name="chevron-down" aria-hidden="true"></sl-icon>
      </button>
      <sl-menu
        @sl-select=${(event: CustomEvent<{ item: { value: string } }>) => {
          this.way = ways[Number(event.detail.item.value)] ?? null;
          this.error = this.outdated ? this.error : '';
        }}
      >
        ${ways.map(
          (way, index) =>
            html`<sl-menu-item
              type="checkbox"
              value=${String(index)}
              ?checked=${sameWay(way, chosen)}
              >${wayLabel(way)}</sl-menu-item
            >`
        )}
      </sl-menu>
    </sl-dropdown>`;
  }

  /** Under the button: the session, the machine and why. */
  private renderNext(): unknown {
    const plan = this.plan;
    const chosen = this.chosen;
    if (!plan || !chosen) return nothing;
    return html`<p class="note next" id="reader" data-next aria-live="polite">
      ${planLine(plan, chosen)}
    </p>`;
  }

  private renderQuestion(evidence: WorkerEvidence): unknown {
    const plan = this.plan;
    const summary = plan ? planSummary(plan, 'answer') : '';
    if (this.compact && !this.opened)
      return html`<p>${this.row?.detail}</p>
        ${summary ? html`<p class="note" data-plan>${summary}</p>` : nothing}
        <div class="actions">
          <sl-button size="small" data-open @click=${() => void this.open()}
            >${evidence.can_answer ? 'Answer' : 'Review'}</sl-button
          >
          ${this.links(evidence)}
        </div>`;
    // The row says a short question in full already.
    const said =
      !this.compact &&
      (evidence.question ?? '').trim() === (this.row?.title ?? '').trim();
    return html`${said ? nothing : html`<p class="words question">${evidence.question}</p>`}
    ${this.renderReport(evidence)}${this.renderAnswer(evidence)}`;
  }

  /** What the worker wrote besides its question, and the links it declared. */
  private renderReport(evidence: WorkerEvidence): unknown {
    const links = evidence.links ?? [];
    return html`${
      evidence.summary && evidence.summary !== evidence.question
        ? html`<p class="words">${evidence.summary}</p>`
        : nothing
    }${links.length ? html`<p>${links.map((link) => html`${pullRequestLink(link)} `)}</p>` : nothing}`;
  }

  private renderAnswered(evidence: WorkerEvidence): unknown {
    const at = this.row?.decided_at;
    return html`<p class="words question">${evidence.question}</p>
      <dl>
        <div class="fact">
          <dt>
            ${evidence.answered_by ? `${evidence.answered_by} answered` : 'Answer'}
          </dt>
          <dd
            class="words"
            .textContent=${evidence.comment ?? 'The text is no longer stored.'}
          ></dd>
        </div>
        ${this.renderDid(receiptOf(evidence.continuation))}
        <div class="fact">
          <dt>Sent to</dt>
          <dd>
            ${evidence.answer_to ? readerName(evidence) : 'A session that no longer exists'}${
              at
                ? html` ·
                    <time datetime=${at} title=${formatLocalDateTime(at)}
                      >${formatRelativeTime(at)}</time
                    >`
                : nothing
            }
          </dd>
        </div>
      </dl>
      <div class="actions">${this.links(evidence)}</div>`;
  }

  /** What the answer did next, when the server recorded it. */
  private renderDid(receipt: ContinuationReceipt | null): unknown {
    if (!receipt) return nothing;
    return html`<div class="fact" data-did>
      <dt>What happened next</dt>
      <dd>${receiptLine(receipt)}</dd>
    </div>`;
  }

  private renderFailure(evidence: WorkerEvidence): unknown {
    if (this.compact)
      return html`<p>${this.row?.detail}</p>
        <div class="actions">${this.links(evidence)}</div>`;
    const ended = evidence.exited_at;
    const facts: Array<[string, unknown]> = [];
    if (evidence.task) facts.push(['Task', evidence.task]);
    if (evidence.parent) facts.push(['Started by', evidence.parent]);
    if (evidence.exit_signal != null)
      facts.push(['Exit signal', evidence.exit_signal]);
    else if (evidence.exit_code != null)
      facts.push(['Exit code', evidence.exit_code]);
    if (ended)
      facts.push([
        'Ended',
        html`<time datetime=${ended}
          >${formatLocalDateTime(ended)} · ${formatRelativeTime(ended)}</time
        >`,
      ]);
    const words =
      evidence.summary ||
      (evidence.worker_state === 'failed'
        ? 'The worker stopped without saying why.'
        : 'The worker ended without recording a result.');
    // The worker's own line breaks are kept, so none may come from here.
    return html`<p class="words" .textContent=${words}></p>
      ${this.renderReport({ ...evidence, summary: null })}
      <dl>
        ${facts.map(
          ([label, value]) =>
            html`<div class="fact">
              <dt>${label}</dt>
              <dd>${value}</dd>
            </div>`
        )}
      </dl>
      <div class="actions">
        ${this.links(evidence)}${this.handledButton()}
      </div>`;
  }

  render(): unknown {
    const { row, evidence } = this;
    if (!row || !evidence) return nothing;
    if (row.state === 'decided') return this.renderAnswered(evidence);
    return row.kind === 'questions'
      ? this.renderQuestion(evidence)
      : this.renderFailure(evidence);
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-worker': InboxWorker;
  }
}
