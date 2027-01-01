import {
  planOf,
  planLine,
  waysOf,
  receiptOf,
  receiptLine,
} from '../../utils/continuation';
import { notificationReceipts } from '../../components/notification-receipts';
import {
  approvalBatches,
  hasToolArguments,
} from '../../utils/approval-batches';
import { diffLines, toDiffLines } from '../../utils/line-diff';
import { visibleLine, visibleText } from '../../utils/visible-text';
import { saveGovernanceChange } from '../../utils/governance-change';
import { approvalRouteLabel } from '../../utils/approval-route-label';
import { onLiveReturn } from '../../utils/live-return';
import { calledTool, callLabel } from '../../utils/tool-label';
import { pageTitle } from '../../utils/page-title';
import { consoleHref } from '../../console-route-aliases';
import { isNewConsole } from '../../utils/console-preferences';
import { inboxOrigin, type InboxRow } from '../../console-inbox-item';
import {
  isFinalRefusal,
  refusedStatus,
  reportRefusal,
} from '../../components/inbox-decision';
import '../../components/work-case';
import {
  heldUntil,
  holdApproval,
  isHeld,
  onHeld,
  undoHeld,
} from '../../approval-hold';
import '../../components/hold-countdown';
import { deliberatePressesOnly } from '../../utils/deliberate-press';
import type { CaseStep, ChipTone } from '../../components/work-case';
import {
  invalidateCase,
  readApprovalCase,
  type ApprovalCase,
} from '../../work-case-api';
import {
  approvalRuleAction,
  approvalRuleHref,
  RULE_FOR_TOOL,
  ruleForToolHref,
  OWNER_CONSENT_RULE_REASON,
  hookToolsTab,
  isUnmatchedHookCall,
} from '../../utils/approval-question';
import '../../components/approval-readiness';
import { askedByArgumentRule } from '../../utils/talk-control';
import { sqlStatements } from '../../utils/sql-inspection';
import { approvalDecisionCause } from '../../utils/approvals';
import {
  denyConfirmation,
  hasExternalDecision,
} from '../../actions/approval-actions';
import { REST_API_PREFIX } from '../../api-path';
import { ConsoleStatus } from '../../controllers/console-status';
import { html, css, nothing, unsafeCSS, type PropertyValues } from 'lit';
import { keyed } from 'lit/directives/keyed.js';
import { customElement, state, property } from 'lit/decorators.js';
import {
  AuthedElement,
  fetchWithAuth,
  getAgentGovernance,
  createRunnerFlowGrant,
  revokeRunnerFlowGrant,
  getApprovalRequest,
  getUserProfile,
  hasPermission,
  permissionErrorFromResponse,
  updateAgentGovernance,
} from '../../api';
import type {
  AnswerFieldError,
  ApprovalDecisionOptions,
  ApprovalRequest,
  SubjectGovernanceResponse,
} from '../../types';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import '../../components/legal-hold-control';
import {
  approvalRequesterName,
  formatApprovalSource,
  getApprovalRepository,
  getApprovalSource,
  visibleApprovalArguments,
} from '../../utils/approval-identity';
import {
  agentCallTitle,
  agentWords,
  commandLine,
  isGeneratedSummary,
} from '../../utils/call-title';
import {
  APPROVAL_REQUESTS_PAGE_LIMIT,
  approvalOutcomeLabel,
  asksNext,
  pendingDeclineMessage,
  approvalStatusVariant,
  approvedButDidNotRun,
  CALL_END,
  CALL_RUNNING,
  callerStoppedWaiting,
  liveRuleContext,
  callRunsWhenAsked,
  NOT_RUN_YET,
  NOT_RUN_YET_LABEL,
  RUNS_WHEN_ASKED,
  localPromptAsker,
  localPromptOutcome,
  formatNextWaitingLabel,
  historyDetail,
  isExpiringSoon,
  awaitsMyDecision,
  isUnexpiredPendingRequest,
  millisUntilExpiry,
  normalizeApprovalRequest,
  canOverruleDefault,
  defaultApplied,
  timeoutNotice,
} from '../../utils/approvals';
import { DecisionKeys } from '../../utils/decision-keys';
import { letterKeysOn } from '../../console-inbox-bulk';
import { isDecidableRequest } from '../../actions/approval-actions';
import { confirmWithReason, showToast } from '../../components/confirm-dialog';
import { formatRelativeTime, parseUTCDate } from '../../utils/date';
import { claudePromptSettingLink } from '../../utils/claude-prompts';
import { formatAnswerValue } from '../../utils/question-form';
import {
  normalizeScopedToolRules,
  serializeScopedToolRules,
} from '../../utils/scoped-governance';
import '../../components/question-answer-panel';
import '../../components/answer-form';
import type { AnswerForm } from '../../components/answer-form';
import '../../components/approval-rule-context-block';
import '../../components/runner-flow-approval-context';
import '../../components/attribution-line';
import '../../components/repository-chip';
import '../../components/args-diff';
import '../../components/argument-changes';
import '../../components/argument-editor';
import {
  dropDraft,
  hasDraft,
  isEditRefusal,
  type ArgumentCorrection,
  type ArgumentEditDetail,
  type ArgumentEditor,
} from '../../components/argument-editor';
import { namesInWords } from '../../utils/argument-edit';
import '../../components/bounded-content';
import {
  hiddenLinesText,
  type BoundedContent,
  type HiddenLinesDetail,
} from '../../components/bounded-content';
import {
  approvalQuestion,
  classifierTiming,
  approvalTarget,
} from '../../utils/approval-question';
import { requestOutline } from '../../components/approval-request-content';
import type { HeldSegment } from '../../components/approval-request-content';
import { fileEditsFromArgs } from '../../components/args-diff';
import type { QuestionAnswerDetail } from '../../components/question-answer-panel';
import consoleStyles from '../../styles/console-styles.css?inline';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import { debugLog } from '../../utils/debug';

/** A heading this short is never cut, at any width that hides the command. */
const SHORT_HEADING = 80;

/** One workflow-history entry as returned by the history API. */
/**
 * True when the rule that asked looks at the call's arguments.
 *
 * "Always allow <tool>" writes an allow for the whole tool. Behind a rule
 * that only asks about some calls (refunds on a generic Stripe write tool),
 * that allow would wave through every other operation the tool can do, so
 * the option is offered only when the rule asked about the tool as a whole.
 */
export { askedByArgumentRule };

export interface ApprovalTimelineEntry {
  event_type: string;
  detail: string;
  comment?: string | null;
  actor_email?: string | null;
  timestamp: string;
}

@customElement('approval-view')
export class ApprovalView extends AuthedElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);

  constructor() {
    super();
    deliberatePressesOnly(this);
  }

  private stopHeld?: () => void;

  /** The arguments are open as fields. */
  @state() private editing = false;
  /** How many of them this person changed. */
  @state() private changedArguments = 0;
  /** Why a correction was not accepted. The request still waits. */
  @state() private editError = '';

  /** An approval of the shown request that was not sent yet. */
  private get undoable(): boolean {
    return isHeld(`approval:${this.requestId}`);
  }

  /** In place of Approve and Deny while Undo is offered. */
  private renderUndo(slot?: string) {
    return html`<span
        slot=${slot ?? nothing}
        role="status"
        data-testid="approving"
        ><hold-countdown .until=${heldUntil(`approval:${this.requestId}`)}
          >Approving</hold-countdown
        >. Nothing has run yet.</span
      ><sl-button
        slot=${slot ?? nothing}
        size="small"
        data-undo
        @click=${() => undoHeld(`approval:${this.requestId}`)}
        >Undo</sl-button
      >`;
  }

  @property({ type: String })
  requestId: string = '';

  @state()
  private approvalRequest: ApprovalRequest | null = null;

  /** New console only: the case read (routing, votes, receipt, record). */
  @state() private caseData: ApprovalCase | null = null;
  @state() private caseError = false;
  @state() private caseLoading = false;
  private caseKey = '';
  private caseAbort?: AbortController;

  @state()
  private history: ApprovalTimelineEntry[] = [];

  @state()
  private loading = true;

  @state() private heldContent: Record<string, unknown> | null = null;
  @state() private reconciliationRequired = false;
  @state() private reconciling = false;

  /**
   * Why the request could not be shown. "forbidden" (HTTP 403) blames the
   * viewer's access, "not_found" covers a missing request and one that lives
   * in another account (the API answers 404 for both), "error" is anything
   * else, such as an outage.
   */
  @state()
  private loadFailure: {
    kind: 'forbidden' | 'not_found' | 'error';
    message: string;
  } | null = null;

  /**
   * True when the request is rendered from the public token payload instead
   * of the authenticated API (viewer is signed in but not a member of the
   * request's account, e.g. an escalation recipient). Decisions then go
   * through the token endpoint.
   */
  @state()
  private publicOnly = false;

  @state()
  private comment = '';

  /** Lines of the call the page is not showing; stated beside Approve. */
  @state()
  private hiddenCallLines = 0;

  @state()
  private submitting = false;

  @state()
  private requesterCredentialError = false;

  /**
   * Ticks once a second while the request is live, so the countdown moves and
   * an expiry that passes while the page is open flips the page to not answered
   * instead of leaving dead buttons on screen.
   */
  @state()
  private nowMs = Date.now();

  /** Set once this page has taken a decision, to show where to go next. */
  @state()
  private decisionTaken = false;

  /** Other requests still waiting for this operator, fetched after a decision. */
  @state()
  private waitingNext: ApprovalRequest[] = [];

  /**
   * How many pending rows the queue fetch returned, before client-side
   * filtering. Used to say "100+" when the page is full rather than a
   * count that looks total and is not.
   */
  @state()
  private waitingNextFetched = 0;

  /**
   * Ticked by the operator to turn this approval into a standing allow rule
   * for this agent and this tool. Read on approve, never on deny.
   */
  @state()
  private alwaysAllow = false;
  /** Owner consent: also allow this flow on this runner until revoked. */
  @state() private alwaysAllowFlow = false;
  /** Problems the readiness check found; they open the delivery details. */
  @state() private readinessIssues = 0;

  /**
   * Permissions of the signed-in user. `null` is not "no permissions": it is
   * the RBAC-inactive contract of `/auth/users/me` (OSS and DISABLE_RBAC),
   * where `hasPermission` is permissive. Use `permissionsLoaded` to tell
   * "still fetching" from "RBAC is off".
   */
  @state()
  private permissions: string[] | null = null;

  /** True once the profile fetch has settled, whatever it returned. */
  @state()
  private permissionsLoaded = false;

  /**
   * The identity the platform will stamp into `x-autofill: author` fields.
   * Shown so the operator can see what will be recorded; it is never an input
   * and the value that lands is the server's, not this one.
   */
  @state()
  private decisionAuthor = '';

  private decisionKeys = new DecisionKeys(this);

  private choosePage = (event: MouseEvent): void => {
    if (
      event.detail !== 1 ||
      !this.canDecide ||
      event
        .composedPath()
        .some(
          (node) =>
            node instanceof HTMLElement &&
            (node.isContentEditable ||
              node.matches(
                'a,button,summary,input,textarea,select,sl-button,sl-checkbox,sl-dropdown,sl-menu,sl-dialog,sl-drawer,[role=button]'
              ))
        )
    )
      return;
    this.decisionKeys.choose(this, this.requestId);
  };

  private pageKey = (event: KeyboardEvent): void => {
    if (
      !this.canDecide ||
      this.submitting ||
      this.confirming ||
      !this.isLive ||
      this.approvalRequest?.id !== this.requestId ||
      this.decisionKeys.blocked(event)
    )
      return;
    const target = event.composedPath()[0];
    const key = event.key.toLowerCase();
    const moves = ['j', 'k', 'arrowup', 'arrowdown'].includes(key);
    // A case opens with the focus on its title, so a move may start there.
    const onTitle = target instanceof HTMLElement && target.matches('h1');
    if (
      target !== this &&
      target !== document.body &&
      target !== document &&
      !(moves && onTitle)
    )
      return;
    if (event.key.length === 1 && !letterKeysOn()) return;
    if (moves) {
      if (key.length === 1) event.preventDefault();
      this.decisionKeys.choose(this, this.requestId);
      return;
    }
    if (
      !['a', 'd'].includes(key) ||
      !this.decisionKeys.take(event, this.requestId)
    )
      return;
    const button = this.renderRoot.querySelector<
      HTMLElement & { disabled: boolean }
    >(key === 'a' ? '.approve' : '.deny');
    if (!button || button.disabled) return;
    if (key === 'a' && this.publicOnly) void this.handleApprove(true);
    else button.click();
  };

  private confirming = false;

  private unsubscribe?: () => void;
  private tickTimer?: ReturnType<typeof setInterval>;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      /* New console case (work-case): body parts slotted from this view. */
      .case-note {
        margin: 0;
        font-size: var(--console-text-body);
        color: var(--console-meta-color);
      }
      .case-details {
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--console-card-radius);
        padding: 12px 18px;
      }
      .case-details > summary {
        cursor: pointer;
        font-weight: 600;
        min-height: 32px;
        display: flex;
        align-items: center;
      }
      .case-details-body {
        margin-top: 12px;
      }
      .case-decision {
        display: flex;
        flex-direction: column;
        gap: 8px;
      }
      .case-decision .decision-comment {
        flex: none;
      }
      .case-call,
      .case-form {
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--console-card-radius);
        box-shadow: var(--console-card-shadow);
        padding: 16px 18px;
        min-width: 0;
      }
      .case-call .content-section,
      .case-form .content-section {
        margin: 0;
      }
      .case-call .content-section + .content-section {
        margin-top: var(--sl-spacing-medium);
      }
      .case-call h2,
      .case-form h2 {
        font-size: var(--console-text-card-title);
        font-weight: 600;
        margin: 0 0 var(--sl-spacing-x-small);
      }
      [data-material] {
        flex-basis: 100%;
        min-width: 0;
        max-height: 32vh;
        overflow: auto;
        overflow-wrap: anywhere;
        font-size: var(--console-text-meta);
      }
      [data-batch] {
        font-variant-numeric: tabular-nums;
        line-height: 1.35;
      }
      [data-batch] span {
        display: inline-block;
        max-width: 100%;
      }
      [data-material] summary {
        color: var(--console-link-color);
        cursor: pointer;
        padding-block: 0.5rem;
      }
      [data-material] pre {
        margin: 0;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      [data-material] button {
        min-height: 44px;
        background: none;
        color: var(--console-link-color);
        cursor: pointer;
        border: 0;
        font: inherit;
        text-decoration: underline;
      }
      .hidden-call {
        font-size: var(--console-text-meta);
        color: var(--sl-color-warning-800);
      }
      .hidden-call button {
        font: inherit;
        background: none;
        border: 0;
        padding: 0;
        min-height: 32px;
        color: var(--console-link-color);
        cursor: pointer;
      }
      .hidden-call > * {
        display: block;
      }
      .hidden-call code {
        font-family: var(--sl-font-mono);
        color: var(--sl-color-neutral-900);
        overflow-wrap: anywhere;
      }
      @media (min-width: 768px) {
        .hidden-call {
          max-width: 26rem;
        }
        /* The title beside it already ends with the command. */
        .hidden-call code.titled {
          display: none;
        }
      }
      @media (max-width: 767px) {
        /* In the pinned bar: the notice takes what the buttons leave. */
        .hidden-call {
          flex: 1 1 0;
          min-width: 0;
        }
      }
      .hidden-call button:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      .case-votes {
        list-style: none;
        margin: 8px 0 0;
        padding: 0;
        display: grid;
        gap: 4px;
      }
      .case-side-actions {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--console-card-radius);
        padding: 16px 18px;
      }
      [data-prompt-setting] {
        flex-basis: 100%;
        font-size: var(--console-text-meta);
        color: var(--console-link-color);
      }
      .stroke {
        display: inline-block;
        width: 12em;
        height: 0.8em;
        border-radius: 4px;
        background: var(--sl-color-neutral-200);
      }
      .mono {
        font-family: var(--console-font-mono);
        font-size: 0.8125rem;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .case-details > summary,
        .hidden-call button,
        .case-side-actions sl-button {
          min-height: 44px;
        }
      }
      .load-failure-body {
        margin: var(--sl-spacing-2x-small) 0 var(--sl-spacing-small);
      }

      .load-failure-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }

      /* No page geometry here: the shell owns the width and the side inset
         (styles/console-styles.css, "The page box"). */
      :host {
        display: block;
      }

      .header {
        display: block;
        margin-bottom: 2rem;
      }

      .header h1 {
        margin: 0 0 0.5rem 0;
        font-size: var(--console-text-h1, 1.625rem);
        font-weight: 600;
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 0.75rem;
      }

      sl-card {
        width: 100%;
        min-width: 0;
      }
      .header p,
      .fact,
      .fact code {
        overflow-wrap: anywhere;
      }
      .header p {
        margin: 0;
        color: var(--sl-color-neutral-600);
      }

      .status-badge {
        font-size: 0.875rem;
      }

      .console-links {
        display: flex;
        flex-wrap: wrap;
        gap: 0.75rem 1.5rem;
      }

      .content-section {
        margin-bottom: 1.5rem;
      }

      .content-section[slot='intent'] {
        margin: 0;
      }
      [slot='intent'] .reasoning-text {
        padding: 0 var(--sl-spacing-small);
        font-size: var(--console-text-body);
      }

      .content-section h2 {
        font-size: 1.125rem;
        margin: 0 0 0.75rem 0;
        font-weight: 600;
      }

      /* The facts on one hairline strip: no boxes, no grid of labels. */
      .fact-strip {
        display: flex;
        flex-wrap: wrap;
        gap: 0.35rem 1.5rem;
        padding: 0.75rem 0;
        margin-bottom: 1rem;
        border-top: 1px solid var(--console-hairline);
        border-bottom: 1px solid var(--console-hairline);
      }

      .fact {
        display: flex;
        align-items: center;
        gap: 0.4rem;
        font-size: var(--sl-font-size-small);
        min-width: 0;
      }

      .fact-label {
        flex-shrink: 0;
        color: var(--console-meta-color);
      }

      /* The attribution line renders in the meta register everywhere else.
         Inside this strip it sits on the same hairline row as the other
         facts, so it takes the strip's size: one type size per row. */
      .fact-strip attribution-line {
        --console-text-meta: var(--sl-font-size-small);
      }

      .fact code {
        font-family: monospace;
        font-size: 0.8125rem;
      }

      .fact a {
        color: var(--console-link-color);
      }

      .copy-id::part(base) {
        padding: 0;
        font-size: 0.875rem;
      }

      .note-review {
        overflow-wrap: anywhere;
      }
      .note-review h3 {
        margin: 1.25rem 0 0.4rem;
        font-size: 1rem;
      }
      .note-review pre {
        margin: 0;
        white-space: pre-wrap;
        font: inherit;
        line-height: 1.6;
      }
      .note-review pre > * {
        display: block;
        min-height: 1.6em;
        padding: 0.25rem 0.75rem;
        unicode-bidi: plaintext;
        text-decoration: none;
        border-left: 3px solid var(--console-hairline);
      }
      .note-review del {
        border-color: var(--sl-color-danger-600);
        background: var(--sl-color-danger-50);
        color: var(--sl-color-danger-900);
      }
      .note-review ins {
        border-color: var(--sl-color-success-600);
        background: var(--sl-color-success-50);
        color: var(--sl-color-success-900);
      }
      .note-review del::before {
        content: '− ';
      }
      .note-review ins::before {
        content: '+ ';
      }

      /* D27: a command block rests on the page surface, not on a third one. */
      .code-block {
        background: var(--console-page);
        padding: 1rem;
        border-radius: 4px;
        overflow-x: auto;
        font-family: monospace;
        font-size: 0.875rem;
        white-space: pre-wrap;
        word-break: break-word;
      }

      .reasoning-text {
        overflow-wrap: anywhere;
        white-space: pre-wrap;
        border-left: 3px solid var(--sl-color-primary-600);
        padding: 1rem;
        border-radius: 4px;
        margin-top: 0.5rem;
        color: var(--sl-color-neutral-900);
        line-height: 1.6;
      }

      .actions {
        display: flex;
        gap: 1rem;
        margin-top: 2rem;
      }

      .actions sl-button {
        flex: 1;
      }

      .comment-section {
        margin-top: 1.5rem;
      }

      .loading-state {
        display: flex;
        justify-content: center;
        align-items: center;
        padding: 3rem;
      }

      /* Depth limit two: what happened is a hairline block on the card, not a
         filled panel inside it. */
      .resolved-info {
        margin-top: 1rem;
        padding-top: 1rem;
        border-top: 1px solid var(--console-hairline);
      }

      .resolved-info h3 {
        margin: 0 0 0.5rem 0;
        font-size: 1rem;
        font-weight: 600;
        display: flex;
        align-items: center;
        gap: 0.5rem;
      }

      .metadata {
        font-size: 0.875rem;
        color: var(--sl-color-neutral-600);
        margin-top: 1rem;
      }

      /* The decision travels with the page: whatever the operator has scrolled
       to, the bar with the countdown and the two buttons is on screen. */
      .answer-list {
        display: grid;
        grid-template-columns: minmax(8rem, 12rem) 1fr;
        gap: 0.375rem 1rem;
        margin: 0;
      }

      .answer-list dt {
        font-size: var(--console-text-meta, 13px);
        color: var(--sl-color-neutral-600);
      }

      .answer-list dd {
        margin: 0;
        font-size: var(--console-text-body, 14px);
        color: var(--sl-color-neutral-900);
      }

      @media (max-width: 520px) {
        .answer-list {
          grid-template-columns: 1fr;
          gap: 0.125rem;
        }

        .answer-list dd {
          margin-bottom: 0.5rem;
        }
      }

      .decision-bar {
        position: sticky;
        bottom: 0;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-medium);
        margin: var(--sl-spacing-large) 0 0;
        padding: var(--sl-spacing-medium) 0;
        background: var(--console-surface, var(--sl-color-neutral-0));
        border-top: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        z-index: 1;
      }

      .decision-summary {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
        flex: 1 1 260px;
        min-width: 0;
      }

      .decision-title {
        font-weight: 600;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }

      @media (max-width: 767px) {
        .decision-title {
          white-space: normal;
          overflow-wrap: anywhere;
        }
        [data-material] + .decision-summary .decision-title {
          display: none;
        }
      }
      .decision-title code {
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-small);
      }

      .decision-paused {
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
      }

      .decision-error {
        flex-basis: 100%;
        margin: 0;
        color: var(--sl-color-danger-700);
        font-size: var(--sl-font-size-small);
      }

      .decision-comment {
        flex: 1 1 200px;
        min-width: 160px;
      }

      /*
       * The label repeats the placeholder and would cost the bar a whole row.
       * Keep it in the accessibility tree (Shoelace wires it to the input, so
       * the field has a name) and take it out of the picture.
       */
      .decision-comment::part(form-control-label) {
        clip: rect(0 0 0 0);
        clip-path: inset(50%);
        height: 1px;
        overflow: hidden;
        position: absolute;
        white-space: nowrap;
        width: 1px;
      }

      .delivery-details > summary,
      .records-row {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta, 13px);
      }
      .delivery-details > summary {
        cursor: pointer;
        margin: var(--sl-spacing-x-small) 0;
      }
      .records-row {
        display: flex;
        justify-content: flex-end;
        margin-top: var(--sl-spacing-medium);
      }
      .always-allow {
        min-width: 0;
        max-width: 100%;
      }

      .always-allow::part(base) {
        min-height: 44px;
        align-items: center;
      }

      .always-allow::part(label) {
        min-width: 0;
        white-space: normal;
        overflow-wrap: anywhere;
        font-size: var(--sl-font-size-small);
      }

      .decision-comment::part(base),
      .decision-buttons sl-button::part(base) {
        min-height: 44px;
      }

      .decision-buttons {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }

      /* Destructive last, after a large gap, never beside the everyday action. */
      .decision-buttons .deny {
        margin-left: var(--sl-spacing-large);
      }

      kbd {
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-x-small);
        border: 1px solid var(--console-hairline, var(--sl-color-neutral-200));
        border-radius: var(--sl-border-radius-small);
        padding: 0 4px;
        margin-left: 6px;
        color: inherit;
      }

      .post-decision {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-medium);
        font-size: var(--sl-font-size-small);
      }

      .post-decision .separator,
      .post-decision .muted {
        color: var(--sl-color-neutral-600);
      }

      @media (max-width: 640px) {
        .decision-buttons {
          flex: 1 1 100%;
        }

        .decision-buttons sl-button {
          flex: 1;
        }

        /* The stacked buttons take the full row, so the large gap still fits. */
        .decision-buttons .deny {
          margin-left: var(--sl-spacing-large);
        }
      }

      .timeline {
        list-style: none;
        margin: 0;
        padding: 0;
      }

      .timeline li {
        display: flex;
        gap: 0.75rem;
        padding: 0.5rem 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .timeline li:last-child {
        border-bottom: none;
      }

      .timeline-icon {
        flex: none;
        color: var(--console-meta-color);
        font-size: 1rem;
        margin-top: 0.1rem;
      }

      .timeline-body {
        flex: 1;
      }

      .timeline-detail {
        margin: 0;
        color: var(--sl-color-neutral-900);
        line-height: 1.4;
      }

      .timeline-meta {
        margin: 0.15rem 0 0 0;
        font-size: 0.8rem;
        color: var(--sl-color-neutral-600);
      }

      .timeline-comment {
        margin: 0.35rem 0 0 0;
        padding: 0.5rem;
        background: var(--sl-color-neutral-100);
        border-radius: 4px;
        font-size: 0.85rem;
        white-space: pre-wrap;
        word-break: break-word;
      }

      .raw-details {
        margin-top: var(--sl-spacing-medium);
      }

      .raw-details summary {
        cursor: pointer;
      }

      .raw-details pre {
        max-height: 24rem;
        overflow: auto;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }

      .expired-banner {
        margin-bottom: 1.5rem;
      }
    `,
  ];

  // Ignore work from previous visits, including navigation back to the same ID.
  private requestGeneration = 0;

  // The router reuses this element. Read params after it commits the URL so
  // public-token fallback also reads the destination query string.
  onAfterEnter(location: { params: { requestId?: string } }) {
    const requestId = location.params.requestId || '';
    if (requestId && requestId === this.requestId && this.hasUpdated) {
      void this.loadApprovalRequest();
    } else {
      this.requestId = requestId;
    }
  }

  protected willUpdate(changed: PropertyValues) {
    super.willUpdate(changed);
    if (changed.has('requestId')) {
      this.decisionKeys.clear();
      this.hiddenCallLines = 0;
      void this.loadApprovalRequest();
    }
  }

  connectedCallback() {
    super.connectedCallback();
    this.stopHeld = onHeld(() => this.requestUpdate());
    if (isNewConsole() && !this.publicOnly)
      document.title = pageTitle('Approval case');
    // Extract requestId from URL if not set. The console route
    // (/console/approval/:id), its new navigation path
    // (/console/approvals/:id) and the legacy top-level link (/approval/:id,
    // which the backend redirects here) must resolve (issue #335).
    if (!this.requestId) {
      const path = window.location.pathname;
      const match = path.match(
        /\/(?:console\/approvals\/|(?:console\/)?approval\/)([^/?]+)/
      );
      if (match) {
        this.requestId = match[1];
      }
    }

    // Connect to WebSocket for real-time approval updates
    this.connectWebSocket();

    this.tabIndex = -1;
    this.addEventListener('click', this.choosePage);
    window.addEventListener('keydown', this.pageKey);
    this.startTicking();
    void this.loadPermissions();
  }

  /**
   * Writing a standing rule needs `manage_agents`, the permission the backend
   * checks on `PUT /agents/{id}/governance`. Without it the checkbox is absent
   * rather than present and answering with a 403.
   */
  private async loadPermissions() {
    if (this.publicOnly) return;
    try {
      const profile = await getUserProfile();
      // Keep the null: on OSS and DISABLE_RBAC the endpoint returns no
      // permissions array at all, and `[]` would read as "allowed nothing".
      this.permissions = profile?.permissions ?? null;
      this.decisionAuthor = profile?.email || profile?.username || '';
    } catch {
      this.permissions = null;
    } finally {
      this.permissionsLoaded = true;
    }
  }

  disconnectedCallback() {
    this.removeEventListener('click', this.choosePage);
    window.removeEventListener('keydown', this.pageKey);
    ++this.requestGeneration;
    this.caseAbort?.abort();
    this.receiptDelays = [];
    this.caseKey = '';
    this.heldContent = null;
    super.disconnectedCallback();
    // Disconnect from WebSocket when view is destroyed
    this.unsubscribe?.();
    this.stopHeld?.();
    this.stopTicking();
  }

  private startTicking() {
    if (this.tickTimer) return;
    this.tickTimer = setInterval(() => {
      this.nowMs = Date.now();
      if (!this.isLive) {
        this.heldContent = null;
        this.stopTicking();
      }
    }, 1000);
  }

  private stopTicking() {
    if (this.tickTimer) {
      clearInterval(this.tickTimer);
      this.tickTimer = undefined;
    }
  }

  /** True while the request is pending and its expiry is still ahead. */
  private get isLive(): boolean {
    return (
      !!this.approvalRequest &&
      isUnexpiredPendingRequest(this.approvalRequest, this.nowMs)
    );
  }

  /**
   * Whether Approve and Deny are on offer at all: pending, unexpired and not
   * a question. One rule, from the shared registry.
   */
  private get caseAllowsDecision(): boolean {
    return (
      !isNewConsole() ||
      this.publicOnly ||
      Boolean(
        this.approvalRequest &&
        this.caseData?.id === this.approvalRequest.id &&
        this.caseData.can_decide
      )
    );
  }

  private get canDecide(): boolean {
    if (!this.caseAllowsDecision) return false;
    return (
      !this.reconciliationRequired &&
      !!this.approvalRequest &&
      !(this.publicOnly && approvalTarget(this.approvalRequest)) &&
      isDecidableRequest(this.approvalRequest, this.nowMs)
    );
  }

  private connectWebSocket() {
    const unsubscribe = unifiedWebSocketManager.subscribe(
      'approvals',
      (message: any) => this.handleWebSocketMessage(message),
      // Filter to only receive messages for this approval request
      (message: any) => message.approval_request_id === this.requestId
    );
    const unlisten = onLiveReturn(() => void this.catchUp());
    this.unsubscribe = () => {
      unsubscribe();
      unlisten();
    };
  }

  /** A catch-up that waits for the read or decision under way. */
  private missed = false;

  /**
   * Somebody may have decided while live updates were away. Only the request
   * is replaced: a typed reason and an open confirmation stay.
   */
  private async catchUp(): Promise<void> {
    // The read or decision under way may be older than the gap: look after it.
    this.missed = this.submitting || this.loading;
    const known = this.approvalRequest;
    if (this.missed || !known || this.publicOnly) return;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/approval-requests/${known.id}`
      );
      if (!response.ok) return;
      const now = normalizeApprovalRequest(await response.json());
      if (this.submitting) this.missed = true;
      if (this.approvalRequest !== known || this.submitting) return;
      this.approvalRequest = now;
      if (now.status !== known.status) {
        if (!this.isLive) this.heldContent = null;
        void this.loadHistory();
      }
    } catch {
      // What is on screen stays. The server refuses an outdated decision.
    }
  }

  private handleWebSocketMessage(message: any) {
    // Only process updates for the current approval request
    if (
      message.approval_request_id === this.requestId &&
      this.approvalRequest
    ) {
      debugLog('Received approval update:', message);

      const wasPending = this.approvalRequest.status === 'pending';
      const wasPolling =
        this.approvalRequest.rule_context?.mcp_execution === 'poll';
      this.approvalRequest = {
        ...this.approvalRequest,
        status: message.status,
        execution_notice: message.execution_notice,
        awaiting_poll: message.awaiting_poll,
        wake_state: message.wake_state ?? this.approvalRequest.wake_state,
        timeout_decision: message.timeout_decision,
        timeout_approval_notice: message.timeout_approval_notice,
        // Null after a person replaced an applied default.
        auto_approved_reason:
          'auto_approved_reason' in message
            ? message.auto_approved_reason
            : this.approvalRequest.auto_approved_reason,
        rule_context: liveRuleContext(
          message,
          this.approvalRequest.rule_context
        ),
        resolved_at: message.resolved_at || this.approvalRequest.resolved_at,
      };

      if (!this.isLive) this.heldContent = null;
      // The call was handed back, started or ended: its result is new.
      if (message.type === 'approval_updated') this.caseVersion++;

      // Report the change the way the rest of the console reports results,
      // unless this page took the decision: submitDecision already said so and
      // a broadcast echoed back here would toast the same thing twice.
      if (this.decisionTaken) return;
      // The broadcast can land before this page's own decide call returns;
      // that call toasts the result, so stay quiet while it is in flight.
      if (this.submitting) {
        this.loadHistory();
        return;
      }
      // Only a handoff or a decision changes the viewer's plan. A later
      // execution event already carries fresher state than a request read.
      const handedOff =
        !wasPolling &&
        this.approvalRequest.rule_context?.mcp_execution === 'poll';
      if (
        wasPending &&
        (this.isLive ? handedOff : this.approvalRequest.if_decided)
      ) {
        void this.catchUp();
      }
      if (message.type === 'approval_approved') {
        showToast(
          this.decidedMessage(
            this.approvalRequest,
            'This request was approved.'
          ),
          'success'
        );
      } else if (message.type === 'approval_declined') {
        showToast('This request was denied.', 'neutral');
      } else if (message.type === 'approval_expired') {
        showToast('Nobody answered this request in time.', 'warning');
      }

      // A state transition just landed; refresh the workflow timeline.
      this.loadHistory();
    }
  }

  private async loadApprovalRequest() {
    const generation = ++this.requestGeneration;
    const requestId = this.requestId;
    const linkedAction = new URLSearchParams(location.search).get('action');
    this.history = [];
    this.heldContent = null;
    this.reconciliationRequired = false;
    this.reconciling = false;
    this.comment = '';
    this.editing = hasDraft(this.requestId);
    this.changedArguments = 0;
    this.editError = '';
    this.readinessIssues = 0;
    this.submitting = false;
    this.requesterCredentialError = false;
    this.confirming = false;
    this.decisionTaken = false;
    this.waitingNext = [];
    this.waitingNextFetched = 0;
    this.alwaysAllow = false;
    this.alwaysAllowFlow = false;
    this.nowMs = Date.now();
    this.caseAbort?.abort();
    this.caseData = null;
    this.receiptDelays = [];
    this.caseKey = '';
    this.caseError = false;
    this.caseLoading = false;
    this.loading = true;
    this.publicOnly = false;
    this.loadFailure = null;
    this.approvalRequest = null;

    // Backend IDs are UUIDs; synthetic IDs in clients also use letters,
    // digits, underscores and hyphens. Reject decoded URL/path syntax before
    // constructing any authenticated endpoint (including dot segments).
    if (!/^[A-Za-z0-9_-]+$/.test(requestId)) {
      this.loadFailure = { kind: 'not_found', message: '' };
      this.loading = false;
      this.stopTicking();
      return;
    }

    try {
      // Read the status directly (not through fetchData, which folds every
      // failure into null) so the page can tell "you can't see this" from
      // "this does not exist" from "the server is down".
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/approval-requests/${requestId}`
      );
      const data = response.ok ? await response.json() : null;
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      if (data) {
        // A request the sweeper has not caught up with yet is still `pending`
        // in the database long after its expiry. Read the clock here so the
        // page never offers a decision that the backend would reject.
        this.approvalRequest = normalizeApprovalRequest(data);
        if (isNewConsole()) {
          this.loadCase();
          this.loading = false;
        }
        await Promise.all([this.loadHeldContent(), this.loadHistory()]);
        return;
      }
      // Authenticated read failed, whatever the reason: not a member of the
      // account, no access, request gone, an expired session or a server
      // blip. Fall back to the public token payload when the link carried
      // one, so escalation recipients can still see the request (issue
      // #335). The status only picks the message when no path worked.
      if (await this.loadPublicRequest(generation, requestId)) {
        return;
      }
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      const forbidden = response.status === 403;
      const missing = response.ok || response.status === 404;
      if (forbidden) {
        const error = await permissionErrorFromResponse(response);
        if (
          generation !== this.requestGeneration ||
          requestId !== this.requestId
        )
          return;
        this.loadFailure = { kind: 'forbidden', message: error.message };
      } else if (missing) {
        this.loadFailure = { kind: 'not_found', message: '' };
      } else {
        this.loadFailure = {
          kind: 'error',
          message: `The server answered HTTP ${response.status}.`,
        };
      }
    } catch (err: any) {
      console.error('Error loading approval request:', err);
      // A network error is a failed read too: try the token link first.
      if (
        !this.approvalRequest &&
        (await this.loadPublicRequest(generation, requestId))
      ) {
        return;
      }
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      this.loadFailure = {
        kind: 'error',
        message: err?.message || '',
      };
    } finally {
      if (
        generation === this.requestGeneration &&
        requestId === this.requestId
      ) {
        this.loading = false;
        this.startTicking();
        if (linkedAction === 'approve' || linkedAction === 'decline') {
          await this.updateComplete;
          if (
            this.isConnected &&
            generation === this.requestGeneration &&
            !this.publicOnly &&
            this.canDecide
          ) {
            const selector =
              linkedAction === 'decline' ? '.decision-comment' : '.approve';
            this.renderRoot.querySelector<HTMLElement>(selector)?.focus();
          }
        }
      }
    }
  }

  /** Load the request via the public token endpoint. True when it worked. */
  private async loadPublicRequest(
    generation: number,
    requestId: string
  ): Promise<boolean> {
    if (generation !== this.requestGeneration || requestId !== this.requestId)
      return false;
    const token = new URLSearchParams(window.location.search).get('token');
    if (!token) {
      return false;
    }
    try {
      const response = await fetch(
        `/approval/${requestId}/data?token=${encodeURIComponent(token)}`
      );
      if (!response.ok) {
        return false;
      }
      const data = await response.json();
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return false;
      // The public payload is a subset of ApprovalRequest; fill the gaps the
      // render path reads so the card renders without blowing up.
      this.approvalRequest = {
        ...data,
        // Older token endpoints included arguments in the decision payload.
        tool_args: {},
        tool_configuration_id: data.tool_configuration_id ?? '',
        approval_workflow_id: data.approval_workflow_id ?? '',
        account_id: data.account_id ?? '',
      } as ApprovalRequest;
      this.history = Array.isArray(data.history) ? data.history : [];
      this.publicOnly = true;
      return true;
    } catch (err) {
      console.error('Public token fallback failed:', err);
      return false;
    }
  }

  private async loadHeldContent() {
    const request = this.approvalRequest;
    if (!request || !this.isLive || !request.rule_context?.has_held_content)
      return;
    const generation = this.requestGeneration;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/approval-requests/${request.id}/original-args`,
        { cache: 'no-store' }
      );
      if (!response.ok) return;
      const data = await response.json();
      if (generation === this.requestGeneration && this.isLive) {
        this.heldContent = data.tool_args;
      }
    } catch {
      // The request and its rule context are still available.
    }
  }

  /** Fetch the workflow-history timeline (authenticated reads only). */
  private async loadHistory() {
    const generation = this.requestGeneration;
    const requestId = this.requestId;
    try {
      const events = await this.fetchData(
        `${REST_API_PREFIX}/approval-requests/${requestId}/history`
      );
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      if (Array.isArray(events)) {
        this.history = events as ApprovalTimelineEntry[];
      }
    } catch (err) {
      // Timeline is supplementary; the request card must still render.
      console.error('Error loading approval history:', err);
    }
  }

  /** True when the request is an agent question (`ask_user`), not a tool call. */
  private get isQuestion(): boolean {
    return this.approvalRequest?.is_question === true;
  }

  private get questionText(): string {
    const request = this.approvalRequest;
    if (!request) return '';
    return visibleText(
      request.question || request.summary || callLabel(request)
    );
  }

  /** Nobody answered, the default was applied, and it can be replaced. */
  private get canOverrule(): boolean {
    return (
      this.isQuestion &&
      !this.publicOnly &&
      !!this.approvalRequest &&
      canOverruleDefault(this.approvalRequest, this.nowMs)
    );
  }

  private isPendingQuestionOrCall(): boolean {
    return this.isQuestion
      ? !!this.approvalRequest &&
          (isUnexpiredPendingRequest(this.approvalRequest, this.nowMs) ||
            this.canOverrule)
      : this.canDecide;
  }

  /** This request as its Inbox row, for the record of a refused decision. */
  private inboxRow(): InboxRow {
    const request = this.approvalRequest!;
    return {
      id: `approval:${this.requestId}`,
      kind: this.isQuestion ? 'questions' : 'approvals',
      title: this.isQuestion ? 'Question' : request.tool_name,
      evidence: {
        request_id: this.requestId,
        tool: calledTool(request),
        tool_source: request.tool_source,
        arguments: request.tool_args ?? {},
      },
    } as unknown as InboxRow;
  }

  private async submitDecision(
    action: 'approve' | 'decline',
    options: ApprovalDecisionOptions,
    successMessage: string,
    keyboard = false
  ) {
    if (
      !this.approvalRequest ||
      hasExternalDecision(this.approvalRequest) ||
      (isNewConsole() &&
        !this.publicOnly &&
        (!this.caseAllowsDecision ||
          !this.isPendingQuestionOrCall() ||
          (action === 'approve' && this.caseData?.can_approve === false))) ||
      this.submitting ||
      this.undoable ||
      this.reconciliationRequired
    )
      return;

    const generation = this.requestGeneration;
    const requestId = this.requestId;
    const asked = this.inboxRow();
    this.submitting = true;
    this.requesterCredentialError = false;

    const body: Record<string, unknown> = {
      approved: action === 'approve',
      comment: options.comment || null,
    };
    if (options.selected_option) {
      body.selected_option = options.selected_option;
    }
    if (options.answer_text) {
      body.answer_text = options.answer_text;
    }
    // The filled-in form, validated again server-side. Sent only when one
    // exists, so a plain approve keeps the payload it always had.
    if (options.answer) {
      body.answer = options.answer;
    }
    const corrected = options.edited_arguments ? options : null;
    if (action === 'approve') {
      const version =
        corrected?.arguments_version ?? this.approvalRequest.arguments_version;
      if (version != null) body.arguments_version = version;
      if (corrected) {
        body.edited_arguments = corrected.edited_arguments;
        body.removed_arguments = corrected.removed_arguments;
      }
    }
    this.editError = '';

    const publicRequest = this.publicOnly;
    // A public click posts immediately. A keyboard approval can outlive
    // this page, so bind the token to its request before offering Undo.
    const token = publicRequest
      ? new URLSearchParams(window.location.search).get('token')
      : null;
    let held = false;
    if (
      action === 'approve' &&
      !this.isQuestion &&
      (!publicRequest || keyboard)
    ) {
      const waiting = holdApproval(
        [`approval:${requestId}`],
        this.approvalRequest.expires_at ?? null
      );
      held = this.undoable;
      if (held) {
        await this.updateComplete;
        this.renderRoot
          .querySelector<HTMLElement>('[data-undo]')
          ?.focus({ preventScroll: true });
      }
      const going = await waiting;
      // The page may show another request by now, or this one again. The
      // approval still goes out.
      if (requestId === this.requestId) this.submitting = going.size > 0;
      if (!going.size) return;
    }

    // Public-token rendering (viewer outside the account): the decision goes
    // through the token endpoint, which authorizes exactly this request.
    if (publicRequest) {
      try {
        const sent = JSON.stringify({
          action: action === 'approve' ? 'approve' : 'decline',
          comment: options.comment || null,
          ...(options.answer ? { answer: options.answer } : {}),
          ...(body.arguments_version != null
            ? { arguments_version: body.arguments_version }
            : {}),
        });
        const response = await fetch(
          `/approval/${requestId}/decide?token=${encodeURIComponent(
            token || ''
          )}`,
          {
            method: 'POST',
            // Browsers reject oversized keepalive requests even on an open page.
            keepalive: keyboard && new Blob([sent]).size <= 64 * 1024,
            headers: { 'Content-Type': 'application/json' },
            body: sent,
          }
        );
        if (!response.ok) {
          const error = await response.json().catch(() => ({}));
          if (
            generation !== this.requestGeneration ||
            requestId !== this.requestId
          )
            return;
          const message = this.decisionErrorMessage(error, action);
          if (response.status === 400 || response.status === 409) {
            await this.reconcileDecision();
          }
          throw new Error(message);
        }
        const updated = await response.json();
        if (
          generation !== this.requestGeneration ||
          requestId !== this.requestId
        )
          return;
        this.approvalRequest = {
          ...this.approvalRequest!,
          status: updated.status,
          rule_draft_eligible: updated.rule_draft_eligible,
          execution_notice: updated.execution_notice,
          awaiting_poll: updated.awaiting_poll,
          timeout_decision: updated.timeout_decision,
          timeout_approval_notice: updated.timeout_approval_notice,
          auto_approved_reason: updated.auto_approved_reason,
          resolved_at: updated.resolved_at ?? this.approvalRequest!.resolved_at,
        };
        // An empty array is the default when the decide payload omits
        // history; do not wipe a timeline we already rendered.
        if (Array.isArray(updated.history) && updated.history.length > 0) {
          this.history = updated.history;
        }
        this.decisionTaken = true;
        showToast(
          action === 'decline' && updated.status === 'pending'
            ? pendingDeclineMessage(updated)
            : this.decidedMessage(updated, successMessage),
          action === 'approve' ? 'success' : 'neutral'
        );
        this.comment = '';
      } catch (err: any) {
        if (
          generation !== this.requestGeneration ||
          requestId !== this.requestId
        )
          return;
        showToast(err.message || `Failed to ${action} request`, 'danger');
      } finally {
        if (
          generation === this.requestGeneration &&
          requestId === this.requestId
        )
          this.submitting = false;
      }
      return;
    }

    try {
      const sent = JSON.stringify(body);
      const response = await fetch(
        `${REST_API_PREFIX}/approval-requests/${requestId}/${action}`,
        {
          method: 'POST',
          keepalive: sent.length < 30_000,
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${localStorage.getItem('accessToken')}`,
          },
          body: sent,
        }
      );

      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        if (
          generation !== this.requestGeneration ||
          requestId !== this.requestId
        ) {
          // The person moved on and would not learn that it did not count.
          if (action === 'approve' && isNewConsole())
            void reportRefusal(
              asked,
              true,
              refusedStatus(this.decisionErrorMessage(error, action))
            );
          return;
        }
        if (isEditRefusal(error)) {
          // Nothing was decided, and what this person typed stays.
          const message = this.decisionErrorMessage(error, action);
          this.editError = message;
          if (!this.editing) showToast(message, 'warning');
          this.editor?.refused({ ...error, message });
          await this.rereadRequest();
          await this.updateComplete;
          // Approve is in the header, and a long form hides the end of itself.
          this.renderRoot
            .querySelector('.decision-error')
            ?.scrollIntoView({ block: 'nearest' });
          return;
        }
        if (
          this.canDecide &&
          response.status === 403 &&
          error?.detail?.code === 'requester_credential'
        ) {
          this.requesterCredentialError = true;
          return;
        }
        const message = this.decisionErrorMessage(error, action);
        if (response.status === 400 || response.status === 409) {
          await this.reconcileDecision();
          if (
            isNewConsole() &&
            isFinalRefusal({ status: response.status, message })
          ) {
            void reportRefusal(
              asked,
              action === 'approve',
              refusedStatus(message)
            );
            return;
          }
        }
        throw new Error(message);
      }

      const updated = await response.json();
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      const decided = this.approvalRequest;
      if (corrected) dropDraft(requestId);
      this.editing = false;
      this.changedArguments = 0;
      this.approvalRequest = updated;
      if (!this.isLive) this.heldContent = null;
      this.comment = '';
      this.decisionTaken = true;
      showToast(
        action === 'decline' && updated.status === 'pending'
          ? pendingDeclineMessage(updated)
          : corrected && updated.status === 'pending'
            ? updated.argument_history?.slice(-1)[0]?.sent_to_other_approvers
              ? 'Your changes are saved. The rules ask other approvers about the changed call, so it waits for them.'
              : 'Your changes and your approval are recorded. Waiting on others.'
            : this.decidedMessage(updated, successMessage),
        action === 'approve' ? 'success' : 'neutral'
      );
      // A changed call never becomes a standing rule.
      if (corrected || decided.argument_changes?.length)
        this.alwaysAllow = this.alwaysAllowFlow = false;
      // The standing rule is written only after the decision landed: a
      // failed approve must not leave a rule behind.
      if (action === 'approve' && this.alwaysAllow && decided) {
        this.alwaysAllow = false;
        await this.applyAlwaysAllow(decided);
      }
      if (action === 'approve' && this.alwaysAllowFlow && decided) {
        this.alwaysAllowFlow = false;
        await this.applyRunnerFlowGrant(decided);
      }
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      this.loadHistory();
      await this.loadWaitingNext();
    } catch (err: any) {
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      showToast(err.message || `Failed to ${action} request`, 'danger');
    } finally {
      if (generation === this.requestGeneration && requestId === this.requestId)
        this.submitting = false;
      // The person left and came back meanwhile: read what became of it.
      else if (held && requestId === this.requestId && this.isConnected)
        void this.loadApprovalRequest();
    }
  }

  /** An approval is not a run: say so while the call still waits. */
  private decidedMessage(updated: ApprovalRequest, usual: string): string {
    if (
      updated.status === 'approved' &&
      updated.rule_context?.connection_note_review &&
      updated.execution_notice
    )
      return updated.execution_notice;
    return updated.status === 'approved' && callRunsWhenAsked(updated)
      ? `Approved. ${NOT_RUN_YET}`
      : usual;
  }

  /** Re-read a rejected decision without discarding comments or form answers. */
  private async reconcileDecision() {
    if (this.reconciling) return;
    const restoreFocus =
      this.shadowRoot?.activeElement?.classList.contains('retry-status');
    const generation = this.requestGeneration;
    const requestId = this.requestId;
    this.reconciliationRequired = true;
    this.reconciling = true;
    this.accessibilityStatus.announce('Checking the latest request status.');
    try {
      let refreshed = false;
      if (!this.publicOnly) {
        try {
          const response = await fetchWithAuth(
            `${REST_API_PREFIX}/approval-requests/${requestId}`
          );
          const data = response.ok ? await response.json() : null;
          if (
            generation !== this.requestGeneration ||
            requestId !== this.requestId
          )
            return;
          if (data) {
            this.approvalRequest = normalizeApprovalRequest(data);
            refreshed = true;
            await this.loadHistory();
          }
        } catch {
          // A token link can still work when the authenticated read fails.
        }
      }
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      if (!refreshed) {
        refreshed = await this.loadPublicRequest(generation, requestId);
      }
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      if (refreshed) {
        this.reconciliationRequired = false;
        this.nowMs = Date.now();
        this.startTicking();
        this.accessibilityStatus.announce(
          `Request status: ${approvalOutcomeLabel(normalizeApprovalRequest(this.approvalRequest!, this.nowMs))}.`
        );
        await this.updateComplete;
        if (
          restoreFocus &&
          generation === this.requestGeneration &&
          requestId === this.requestId
        ) {
          this.shadowRoot?.querySelector<HTMLElement>('.status-badge')?.focus();
        }
      } else {
        this.accessibilityStatus.announce(
          'Could not refresh the request status. Use Retry status before deciding.'
        );
      }
    } finally {
      if (generation === this.requestGeneration && requestId === this.requestId)
        this.reconciling = false;
    }
  }

  /**
   * Turn a rejected decision into a sentence, and put a form rejection on the
   * fields it names. The server validates the answer again (it is the one
   * that decides), so its complaints have to reach the same fields the
   * client-side check would have marked.
   */
  private decisionErrorMessage(
    error: { detail?: unknown },
    action: 'approve' | 'decline'
  ): string {
    const detail = error?.detail;
    if (detail && typeof detail === 'object') {
      const structured = detail as {
        message?: string;
        errors?: AnswerFieldError[];
      };
      if (Array.isArray(structured.errors)) {
        this.activeForm?.setServerErrors(structured.errors);
        const first = structured.errors[0];
        const where = first?.path ? `${first.path}: ` : '';
        return `${structured.message || 'The answer does not fit this form'} (${where}${first?.message ?? ''})`;
      }
      if (structured.message) return structured.message;
    }
    if (typeof detail === 'string' && detail) return detail;
    return `Failed to ${action} request`;
  }

  /**
   * After a decision the page has nothing left to do, so it says where the
   * work is: back to the list, or straight into the next request waiting.
   */
  private async loadWaitingNext() {
    const generation = this.requestGeneration;
    const requestId = this.requestId;
    try {
      const data = await this.fetchData(
        `${REST_API_PREFIX}/approval-requests?status=pending&limit=${APPROVAL_REQUESTS_PAGE_LIMIT}`
      );
      if (generation !== this.requestGeneration || requestId !== this.requestId)
        return;
      if (Array.isArray(data)) {
        this.waitingNextFetched = data.length;
        this.waitingNext = (data as ApprovalRequest[]).filter(
          (request) =>
            request.id !== this.requestId &&
            awaitsMyDecision(request, Date.now())
        );
      }
    } catch (error) {
      // The decision landed; a missing queue count is not worth an error.
      console.error('Failed to load the waiting queue:', error);
    }
  }

  /**
   * The form on a tool approval that asks for data (not a question: those
   * render their form inside the question panel).
   */
  private get decisionForm(): AnswerForm | null {
    return (
      (this.shadowRoot?.querySelector('answer-form.decision-form') as
        AnswerForm | undefined) ?? null
    );
  }

  /** Whatever form is on screen, so a 422 lands on the field that earned it. */
  private get activeForm(): AnswerForm | null {
    const inQuestion = this.shadowRoot
      ?.querySelector('question-answer-panel')
      ?.shadowRoot?.querySelector('answer-form') as AnswerForm | undefined;
    return this.decisionForm ?? inQuestion ?? null;
  }

  private get editor(): ArgumentEditor | null {
    return this.renderRoot.querySelector('argument-editor');
  }

  /** Whether the call on this page is not, or will not be, the agent's own. */
  private get isCorrected(): boolean {
    return (
      (this.editing && this.changedArguments > 0) ||
      !!this.approvalRequest?.argument_changes?.length
    );
  }

  private async editArguments(): Promise<void> {
    this.editing = true;
    this.editError = '';
    await this.updateComplete;
    await this.editor?.focusFirst();
  }

  /** Edit, beside Approve, on a call this person can correct. */
  private renderEditButton(slot?: string, size?: 'small') {
    return this.approvalRequest?.can_edit_arguments &&
      !this.publicOnly &&
      !this.editing
      ? html`<sl-button
          slot=${slot ?? nothing}
          size=${size ?? 'medium'}
          class="edit"
          aria-label="Edit the arguments"
          ?disabled=${this.submitting}
          @click=${() => void this.editArguments()}
          >Edit</sl-button
        >`
      : nothing;
  }

  private get approveLabel(): string {
    return this.editing && this.changedArguments
      ? 'Approve with changes'
      : 'Approve';
  }

  /** The fields, or why there are none. */
  private renderEditor(request: ApprovalRequest) {
    if (this.publicOnly || this.isQuestion) return nothing;
    const late = !isUnexpiredPendingRequest(request, this.nowMs);
    if (late ? !hasDraft(request.id) : !this.editing)
      return late || request.can_edit_arguments || !request.edit_refusal
        ? nothing
        : html`<p class="case-note" data-testid="no-edit">
            ${request.edit_refusal}
          </p>`;
    return html`<argument-editor
        request-id=${request.id}
        .version=${request.arguments_version ?? 0}
        ?disabled=${this.submitting || this.undoable}
        ?late=${late}
        @argument-edit=${(event: CustomEvent<ArgumentEditDetail>) => {
          this.changedArguments = event.detail.changed;
          this.editError = '';
        }}
        @argument-edit-close=${() => {
          this.editing = false;
          this.changedArguments = 0;
          void this.updateComplete.then(() =>
            this.renderRoot
              .querySelector<HTMLElement>('sl-button.edit')
              ?.focus()
          );
        }}
      ></argument-editor>
      ${this.editError ? html`<p class="decision-error" role="alert">${this.editError}</p>` : nothing}`;
  }

  /** Read the request again after a refusal, and keep the page as it is. */
  private async rereadRequest(): Promise<void> {
    const generation = this.requestGeneration;
    const requestId = this.requestId;
    try {
      const data = await getApprovalRequest(requestId);
      if (generation === this.requestGeneration && requestId === this.requestId)
        this.approvalRequest = normalizeApprovalRequest(data);
    } catch {
      // The refusal said what happened. The editor reads the values itself.
    }
  }

  private keyLegend(): unknown {
    return letterKeysOn()
      ? html`<small
          >Click the request or press J or K to focus · A approve · D deny with
          a reason</small
        >`
      : nothing;
  }

  private async handleApprove(keyboard = false) {
    if (this.approvalRequest?.require_reason && !this.comment.trim()) {
      this.renderRoot.querySelector<HTMLElement>('.decision-comment')?.focus();
      showToast('Give a reason before approving.', 'warning');
      return;
    }
    let correction: ArgumentCorrection | null = null;
    if (this.editing) {
      const answer = this.editor?.correction() ?? null;
      if (answer === false) {
        this.editError = 'Check the marked argument, then approve.';
        return;
      }
      correction = answer;
    }
    const form = this.decisionForm;
    if (form && !form.validate()) {
      // Approving with an empty required field would record a decision the
      // agent cannot act on, so the click does nothing but point at the gap.
      showToast('Fill in the form before approving.', 'warning');
      await form.focusFirstError();
      return;
    }
    await this.submitDecision(
      'approve',
      {
        comment: this.comment,
        answer: form ? form.answer : null,
        ...correction,
      },
      correction ? 'Approved with changes.' : 'Request approved.',
      keyboard
    );
  }

  /** Denying stops the agent, so it confirms first (DESIGN.md destructive). */
  private async handleDeny() {
    const request = this.approvalRequest;
    if (!request || this.confirming) return;
    this.confirming = true;
    let comment: string | null;
    try {
      comment = await confirmWithReason(
        denyConfirmation({
          tool: request.tool_name,
          agent: request.managed_agent_name,
          approvalsRequired: this.caseData?.routing.approvals_required,
        }),
        request.require_reason,
        this.comment
      );
    } finally {
      this.confirming = false;
    }
    if (comment === null || request !== this.approvalRequest) return;
    this.comment = comment;
    await this.submitDecision(
      'decline',
      { comment: this.comment },
      'Request denied.'
    );
  }

  /** An answered question is submitted as an approve with the answer attached. */
  private async handleQuestionAnswer(e: CustomEvent<QuestionAnswerDetail>) {
    const { selectedOption, answerText, answer, comment } = e.detail;
    await this.submitDecision(
      'approve',
      {
        selected_option: selectedOption ?? null,
        answer_text: answerText ?? null,
        answer: answer ?? null,
        comment: comment ?? this.comment,
      },
      'Answer sent to the agent.'
    );
  }

  /** Dismissing a question declines it, exactly as the mobile apps do. */
  private async handleQuestionDismiss() {
    await this.submitDecision('decline', {}, 'Question dismissed.');
  }

  private formatDate(dateStr: string): string {
    const date = parseUTCDate(dateStr);
    return date.toLocaleString('en-US', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  }

  private getStatusVariant(
    status: string
  ): 'primary' | 'success' | 'warning' | 'danger' | 'neutral' {
    return approvalStatusVariant(status);
  }

  /** "expires in 4m 12s" while it matters, coarser once it is hours away. */
  private formatCountdown(request: ApprovalRequest): string | null {
    const remaining = millisUntilExpiry(request, this.nowMs);
    if (remaining === null) return null;
    if (remaining <= 0) return 'expired';
    const totalSeconds = Math.floor(remaining / 1000);
    const asks = asksNext(request);
    const prefix = asks
      ? `${asks} in`
      : request.timeout_decision === 'approve'
        ? request.is_question
          ? 'default applies in'
          : 'auto-approves in'
        : 'expires in';
    if (totalSeconds < 60) return `${prefix} ${totalSeconds}s`;
    const minutes = Math.floor(totalSeconds / 60);
    if (minutes < 60) {
      return `${prefix} ${minutes}m ${totalSeconds % 60}s`;
    }
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${prefix} ${hours}h ${minutes % 60}m`;
    return `${prefix} ${Math.floor(hours / 24)}d`;
  }

  /** The one-line summary the decision bar leads with. */
  private decisionSummary(request: ApprovalRequest): string {
    const args = visibleApprovalArguments(request.tool_args);
    const firstValue = Object.values(args).find(
      (value) => typeof value === 'string' && value.trim().length > 0
    ) as string | undefined;
    return visibleLine(
      request.summary?.trim() || firstValue?.trim() || callLabel(request)
    );
  }

  private formatToolArgs(args: Record<string, any>): string {
    // Convert args to JSON string with proper formatting
    const jsonStr = JSON.stringify(args, null, 2);

    // Replace escaped newlines with actual newlines for better readability
    // This handles strings that contain \n, \r\n, etc.
    return visibleText(
      jsonStr.replace(/\\n/g, '\n').replace(/\\r/g, '\r').replace(/\\t/g, '\t')
    );
  }

  /** Frozen isolated-publication destinations persisted on the approval. */
  private publicationDestinations(
    args: Record<string, any> | undefined
  ): Array<{
    repository_url: string;
    branch: string;
    base: string;
    head_sha: string;
  }> {
    const rows = args?.candidates ?? args?.targets ?? args?.bindings;
    if (!Array.isArray(rows)) return [];
    const destinations: Array<{
      repository_url: string;
      branch: string;
      base: string;
      head_sha: string;
    }> = [];
    for (const row of rows) {
      if (!row || typeof row !== 'object') continue;
      const repository_url = String(
        row.repository_url || row.remote || ''
      ).trim();
      const branch = String(row.branch || '').trim();
      const base = String(row.base || '').trim();
      const head_sha = String(
        row.head_sha || row.sha || row.commit || ''
      ).trim();
      if (repository_url && branch && base && head_sha) {
        destinations.push({ repository_url, branch, base, head_sha });
      }
    }
    return destinations;
  }

  private renderPublicationDestinations(request: ApprovalRequest) {
    const destinations = this.publicationDestinations(
      visibleApprovalArguments(request.tool_args)
    );
    if (!destinations.length) return '';
    return html`
      <div class="content-section">
        <h2>Publication destinations</h2>
        <ul class="timeline">
          ${destinations.map(
            (destination) => html`
              <li>
                <div class="timeline-body">
                  <p class="timeline-detail">
                    ${visibleLine(destination.repository_url)}
                  </p>
                  <p class="timeline-meta">
                    ${visibleLine(`${destination.branch} · base ${destination.base}`)}
                    · ${destination.head_sha}
                  </p>
                </div>
              </li>
            `
          )}
        </ul>
      </div>
    `;
  }

  private timelineIcon(event: ApprovalTimelineEntry): string {
    switch (event.event_type) {
      case 'approval_requested':
        return 'shield-check';
      case 'notification_sent':
        return this.undeliveredNotification(event) ? 'info-circle' : 'send';
      case 'viewed':
        return 'eye';
      case 'vote_received':
        return 'hand-thumbs-up';
      case 'approval_complete':
        return 'check-circle';
      case 'escalation_triggered':
        return 'arrow-up-circle';
      case 'asked_again':
        return 'arrow-repeat';
      case 'expired':
        return 'clock-history';
      case 'cancelled':
      case 'dismissed':
        return 'slash-circle';
      default:
        return 'dot';
    }
  }

  private undeliveredNotification(event: ApprovalTimelineEntry): string | null {
    if (event.event_type !== 'notification_sent') return null;
    const match =
      /^Notification via (email|mobile_push)(?: to .+)? \((no_devices|not_configured|skipped|failed)\)$/.exec(
        event.detail
      );
    if (!match) return null;
    const channel = match[1] === 'email' ? 'Email' : 'Mobile push';
    const status = match[2];
    if (status === 'failed') return `${channel} notification failed`;
    if (status === 'not_configured')
      return `${channel} notification not sent: no mail server is configured`;
    const reason =
      channel === 'Mobile push' && status === 'no_devices'
        ? ' (no registered devices)'
        : '';
    return `${channel} notification not delivered${reason}`;
  }

  /**
   * The page a deep link lands on when the request cannot be shown. People
   * reach it from a push, email or Slack notification, so it always says why
   * in terms of their access and offers a way back and a retry.
   */
  private renderLoadFailure(failure: {
    kind: 'forbidden' | 'not_found' | 'error';
    message: string;
  }) {
    const copy = {
      forbidden: {
        variant: 'warning',
        icon: 'shield-lock',
        title: "You can't see this request from this account",
        body: "Your role in the account you're signed into doesn't include viewing approval requests. Ask an account admin for access, or sign in to the account that sent you the link.",
      },
      not_found: {
        variant: 'warning',
        icon: 'exclamation-triangle',
        title: 'Approval request not found',
        body: "It may have been removed, or it belongs to a different account than the one you're signed into.",
      },
      error: {
        variant: 'danger',
        icon: 'exclamation-octagon',
        title: "Couldn't load this approval request",
        body: failure.message || 'Check your connection and try again.',
      },
    }[failure.kind];
    return html`
      <sl-alert
        variant=${copy.variant}
        open
        class="load-failure"
        data-kind=${failure.kind}
      >
        <sl-icon slot="icon" name=${copy.icon}></sl-icon>
        <strong>${copy.title}</strong>
        <p class="load-failure-body">${copy.body}</p>
        <div class="load-failure-actions">
          <sl-button size="small" href=${consoleHref('/console/approvals')}>
            <sl-icon slot="prefix" name="arrow-left"></sl-icon>
            Back to approvals
          </sl-button>
          <sl-button size="small" @click=${() => this.loadApprovalRequest()}>
            <sl-icon slot="prefix" name="arrow-clockwise"></sl-icon>
            Retry
          </sl-button>
        </div>
      </sl-alert>
    `;
  }

  /** Classic can reuse a stored call after expiry. The case editor cannot. */
  private caseRuleStatusReason(request: ApprovalRequest): string | null {
    if (request.arguments_version)
      return 'An approver changed this call, so no rule can be made from it.';
    if (request.status !== 'expired' && request.status !== 'cancelled')
      return null;
    const status = request.status === 'expired' ? 'expired' : 'been cancelled';
    return `This approval has ${status}, so no rule can be made from it.`;
  }

  /** Keep token decisions separate from the console's authenticated reads. */
  private renderPublicConsoleLinks(
    request: ApprovalRequest
  ): ReturnType<typeof html> {
    const consent = request.tool_name === 'owner_consent';
    const reason = consent
      ? OWNER_CONSENT_RULE_REASON
      : isNewConsole() && request.rule_draft_eligible
        ? this.caseRuleStatusReason(request)
        : null;
    const ruleHref =
      !reason && request.rule_draft_eligible === true
        ? approvalRuleHref(request)
        : null;
    return html`
      ${reason ? html`<p>${reason}</p>` : nothing}
      <p
        class="console-links"
        @click=${(event: Event) => event.stopPropagation()}
      >
        <a
          href=${consoleHref(`/console/approval/${encodeURIComponent(request.id)}`)}
          referrerpolicy="no-referrer"
          >${consent ? 'View consent in the console' : 'View call in the console'}</a
        >
        ${
          ruleHref
            ? html`<a href=${ruleHref} referrerpolicy="no-referrer"
                >Create a rule from this call</a
              >`
            : reason && !consent
              ? html`<a
                  href=${ruleForToolHref(request.id)}
                  referrerpolicy="no-referrer"
                  >${RULE_FOR_TOOL}</a
                >`
              : nothing
        }
      </p>
    `;
  }

  private continuationLine(request: ApprovalRequest) {
    if (this.publicOnly) return nothing;
    const plan = request.status === 'pending' ? planOf(request) : null;
    const receipt = receiptOf(request.continuation);
    const line = plan
      ? planLine(plan, waysOf(plan)[0])
      : receipt
        ? receiptLine(receipt)
        : '';
    return line
      ? html`<p class="case-note" role="status">${line}</p>`
      : nothing;
  }

  render() {
    const awaitingCase =
      this.isQuestion && this.caseLoading && !this.caseData && !this.publicOnly;
    if (isNewConsole() && (this.loading || this.loadFailure || awaitingCase)) {
      const failure = this.loadFailure;
      return html`<work-case
        kind="approval"
        crumb="Inbox"
        crumbHref=${inboxOrigin()}
        ?loading=${this.loading || awaitingCase}
        noAccess=${
          failure && failure.kind !== 'error'
            ? 'This request is unavailable to you.'
            : ''
        }
        error=${failure?.kind === 'error' ? 'The latest decision is unavailable.' : ''}
        .retry=${() => this.loadApprovalRequest()}
      ></work-case>`;
    }
    if (this.loading) {
      return html`
        <div class="loading-state">
          <sl-spinner style="font-size: 3rem;"></sl-spinner>
        </div>
      `;
    }

    if (this.loadFailure || !this.approvalRequest) {
      return this.renderLoadFailure(
        this.loadFailure ?? { kind: 'not_found', message: '' }
      );
    }

    // A request whose expiry passed is timed out, whatever the record says:
    // the buttons would post a decision the backend refuses.
    const request = normalizeApprovalRequest(this.approvalRequest, this.nowMs);
    // A request this user already voted on stays pending for the other
    // approvers, but offers this user nothing more to decide.
    const isPending = awaitsMyDecision(request, this.nowMs);
    const isResolved = [
      'approved',
      'declined',
      'expired',
      'cancelled',
    ].includes(request.status);
    const displayStatus = this.reconciliationRequired
      ? this.reconciling
        ? 'Refreshing status'
        : 'Status unavailable'
      : request.status === 'approved' &&
          request.auto_approved_reason === 'timeout'
        ? 'Approved at timeout'
        : request.status === 'approved' &&
            request.auto_approved_reason &&
            !defaultApplied(request)
          ? 'Auto-approved'
          : isNewConsole() && approvedButDidNotRun(request)
            ? 'Approved, did not run'
            : isNewConsole() &&
                request.status === 'approved' &&
                callRunsWhenAsked(request)
              ? NOT_RUN_YET_LABEL
              : approvalOutcomeLabel(request);
    const autoApproved =
      request.status === 'approved' && !!request.auto_approved_reason;
    // A caller that stopped waiting has no countdown on any surface (#2818).
    const stopped = callerStoppedWaiting(request);
    const countdown =
      isPending && !this.reconciliationRequired && !stopped
        ? this.formatCountdown(request)
        : null;
    const expiringSoon =
      isPending && !stopped && isExpiringSoon(request, this.nowMs);

    const storedArgs = visibleApprovalArguments(request.tool_args);
    const toolArgs = this.formatToolArgs(storedArgs);
    const source = formatApprovalSource(getApprovalSource(request.tool_args));
    const requester = approvalRequesterName(
      request,
      request.requester_name || 'AI agent'
    );

    const isQuestion = this.isQuestion;
    const ruleAction =
      !this.publicOnly && !isNewConsole() && !isQuestion
        ? approvalRuleAction(request, 'none')
        : null;
    const target = approvalTarget(request);
    const modelHold = target?.startsWith('model.');
    const content = this.isLive ? this.heldContent : null;
    const isReference = request.rule_context?.reference_only === true;
    const argumentsToShow =
      content ?? (target || isReference ? undefined : storedArgs);
    const segments =
      modelHold || target === 'tool.result'
        ? (content?.segments as HeldSegment[] | undefined)
        : undefined;
    const isFileDiff = fileEditsFromArgs(argumentsToShow).length > 0;
    const heading =
      target === 'model.request'
        ? 'Held prompt'
        : target === 'model.response'
          ? 'Held response'
          : target === 'tool.result'
            ? 'Held result'
            : this.argsHeading(request);
    const inspection =
      !isReference && !request.rule_context?.tool_args_redacted
        ? request.rule_context?.code_inspection
        : undefined;
    const sql =
      !isReference &&
      !request.rule_context?.reference_only &&
      !request.rule_context?.tool_args_redacted
        ? request.rule_context?.sql_inspection
        : undefined;
    // The new console's case frame bounds the call once, and says so.
    const full = isNewConsole() && !this.publicOnly;
    const argsSection = html`
      ${
        sql
          ? html`<section class="content-section">
              <h2>Statements</h2>
              ${sqlStatements(sql)}
            </section>`
          : nothing
      }
      ${
        inspection
          ? html`<section class="content-section">
              <h2>Requests</h2>
              ${requestOutline(inspection)}
            </section>`
          : nothing
      }
      <div class="content-section">
        <h2>${heading}</h2>
        ${
          isFileDiff
            ? html`<args-diff
                ?full=${full}
                .args=${argumentsToShow}
                .raw=${JSON.stringify(argumentsToShow, null, 2)}
              ></args-diff>`
            : argumentsToShow || segments
              ? html`<approval-request-content
                  ?full=${full}
                  .args=${segments ? undefined : argumentsToShow}
                  .inspection=${sql ?? inspection}
                  .segments=${segments}
                  .argumentSpans=${request.rule_context?.held_spans}
                  .flagged=${target === 'tool.args' && Boolean(request.rule_context?.detector_summary?.['classifier.flagged'])}
                ></approval-request-content>`
              : this.publicOnly && target && request.status === 'pending'
                ? html`<p>
                    <a
                      href="/login"
                      @click=${() =>
                        localStorage.setItem(
                          'loginRedirect',
                          consoleHref(`/console/approval/${request.id}`)
                        )}
                      >Sign in to review the held content.</a
                    >
                  </p>`
                : html`<p>
                    ${
                      request.status !== 'pending'
                        ? 'Original content is unavailable after the decision.'
                        : request.rule_context?.has_held_content
                          ? 'Original content is available to approvers in the signed-in console.'
                          : 'The rule kept the original content redacted.'
                    }
                  </p>`
        }
      </div>
      ${
        request.argument_changes?.length
          ? html`<div class="content-section">
              <h2>Changed before approval</h2>
              <argument-changes
                .changes=${request.argument_changes}
                .history=${request.argument_history ?? []}
              ></argument-changes>
            </div>`
          : nothing
      }
    `;
    // The public page has no argument values, so it only names what changed.
    const changedNames = this.publicOnly
      ? ((request as { changed_arguments?: string[] }).changed_arguments ?? [])
      : [];
    const runnerFlow = request.rule_context?.runner_flow ?? null;
    // A runner owner decides on the device, flow and harness; the ids the
    // decision binds to are for support, so they sit collapsed.
    const argsBlock =
      this.publicOnly && !target
        ? nothing
        : runnerFlow
          ? html`
              <div class="content-section">
                <details class="runner-flow-ids">
                  <summary>Request ids</summary>
                  <args-diff .args=${storedArgs} .raw=${toolArgs}></args-diff>
                </details>
              </div>
            `
          : request.rule_context?.connection_note_review
            ? this.renderNoteReview(storedArgs)
            : argsSection;
    const overruling = this.canOverrule;
    const deadlineNotice = request.timeout_approval_notice
      ? html`<p role="status" data-testid="timeout-notice">
          ${timeoutNotice(request.timeout_approval_notice, request.expires_at, this.nowMs)}
        </p>`
      : nothing;
    const questionPanel = html`
      ${
        isQuestion &&
        (isPending || overruling) &&
        this.caseAllowsDecision &&
        !hasExternalDecision(request)
          ? html`
              <div class="content-section">
                ${
                  overruling
                    ? html`<p data-testid="overrule-default">
                        Nobody answered in time, so the agent went ahead with:
                        <strong
                          >${visibleLine(request.approver_comment ?? '')}</strong
                        >. You can still give another answer. It reaches the
                        agent, but what the agent already did stays done.
                      </p>`
                    : nothing
                }
                ${isPending ? deadlineNotice : nothing}
                <question-answer-panel
                  .question=${this.questionText}
                  .options=${request.question_options ?? []}
                  .allowFreeText=${request.allow_free_text === true}
                  .inputSchema=${request.question_schema ?? null}
                  .items=${request.question_items ?? []}
                  .author=${this.decisionAuthor}
                  .submitting=${this.submitting || this.reconciliationRequired}
                  @question-answer=${this.handleQuestionAnswer}
                  @question-dismiss=${this.handleQuestionDismiss}
                ></question-answer-panel>
              </div>
            `
          : ''
      }
    `;
    // The case heading has the agent's own words, so the server's list of
    // the same arguments says nothing more.
    const listed =
      isNewConsole() &&
      !this.publicOnly &&
      agentWords(request.tool_args) !== null &&
      isGeneratedSummary(request.summary, calledTool(request));
    const summaryText = visibleText(request.summary ?? '');
    const requestSummary =
      (request.summary && !isQuestion && !listed) || changedNames.length
        ? html`
            <div class="content-section">
              <h2>Request</h2>
              <div class="reasoning-text">${summaryText}</div>
              ${
                changedNames.length
                  ? html`<p data-testid="changed-names">
                      An approver changed ${namesInWords(changedNames)} after
                      the agent asked. Sign in to see both values.
                    </p>`
                  : nothing
              }
            </div>
          `
        : '';
    const runnerContext = runnerFlow
      ? html`
          <div class="content-section">
            <h2>What will run</h2>
            <runner-flow-approval-context
              .context=${runnerFlow}
            ></runner-flow-approval-context>
          </div>
        `
      : nothing;
    const form =
      !isQuestion &&
      isPending &&
      !hasExternalDecision(request) &&
      request.question_schema
        ? html`
            <div class="content-section">
              <h2>What this decision needs</h2>
              <answer-form
                class="decision-form"
                .schema=${request.question_schema}
                .items=${request.question_items ?? []}
                .author=${this.decisionAuthor}
                .disabled=${this.submitting || this.reconciliationRequired}
              ></answer-form>
            </div>
          `
        : '';
    // In the case frame the call, the question and the form stand open beside
    // the decision. What is left here is the history that explains it.
    const inCase = isNewConsole() && !this.publicOnly;
    const callOpen = inCase && !isQuestion;
    const answeredQuestion =
      !inCase && isQuestion && !isPending && !overruling
        ? html`
            <div class="content-section">
              <h2>Question</h2>
              <div class="reasoning-text">${this.questionText}</div>
            </div>
            ${this.renderRecordedAnswer(request)}
          `
        : nothing;
    const cardBody = html`
      ${inCase ? nothing : questionPanel}
      ${isPending && !isQuestion ? deadlineNotice : ''}
      ${
        request.execution_notice && !isPending
          ? html`<p role="status">${request.execution_notice}</p>`
          : ''
      }
      ${request.rule_context?.upstream_identity ? html`<p>Upstream identity · ${request.rule_context.upstream_identity.mode} ${request.rule_context.upstream_identity.user_id || (request.rule_context.upstream_identity.mode === 'service' ? request.rule_context.upstream_identity.connection_id : '')}${request.rule_context.upstream_identity.mode === 'service' && request.rule_context.upstream_identity.credential_kind === 'key' ? ' · Dedicated API key' : ''}</p>` : ''}
      ${
        request.rule_context?.previous_expired_request_id
          ? html`<p>
              <a
                href=${consoleHref(`/console/approval/${encodeURIComponent(request.rule_context.previous_expired_request_id)}`)}
              >
                Previous expired request
              </a>
            </p>`
          : ''
      }
      ${callOpen ? nothing : requestSummary} ${answeredQuestion}
      ${callOpen ? nothing : runnerContext}
      ${this.renderFactStrip(request, source, isPending, countdown)}
      ${this.publicOnly || inCase ? nothing : notificationReceipts(request)}
      ${
        isPending &&
        !this.publicOnly &&
        request.managed_agent_id &&
        !isQuestion &&
        request.tool_name !== 'desktop_control'
          ? html`<details
              class="delivery-details"
              ?open=${this.readinessIssues > 0}
              @readiness-loaded=${(
                e: CustomEvent<{ issues: number; failed?: boolean }>
              ) =>
                (this.readinessIssues = e.detail.failed
                  ? Math.max(1, e.detail.issues)
                  : e.detail.issues)}
            >
              <summary>
                Who can decide, and
                where${this.readinessIssues > 0 ? ': needs attention' : ''}
              </summary>
              <approval-readiness
                .requestId=${request.id}
                .workflowId=${request.approval_workflow_id || ''}
                .expiresAt=${request.expires_at || ''}
              ></approval-readiness>
            </details>`
          : nothing
      }
      ${
        ruleAction?.href
          ? html` <a
              href=${ruleAction.href}
              @click=${(event: Event) => event.stopPropagation()}
            >
              Create a rule from this call
            </a>`
          : ruleAction?.reason
            ? html`<p>
                ${ruleAction.reason}
                ${
                  isUnmatchedHookCall(request)
                    ? html`<a
                        href=${consoleHref(`/console/tools?tab=${hookToolsTab(request)}`)}
                        >Open Tools</a
                      >`
                    : nothing
                }
              </p>`
            : this.publicOnly && !isQuestion && !target
              ? this.renderPublicConsoleLinks(request)
              : nothing
      }
      ${
        // The New console's case keeps it beside the other actions.
        isNewConsole()
          ? nothing
          : html`<p>${this.promptSettingLink(request)}</p>`
      }
      ${callOpen ? nothing : this.renderPublicationDestinations(request)}
      ${isFileDiff || callOpen ? nothing : argsBlock}
      ${
        request.rule_context
          ? html`
              <div class="content-section">
                <approval-rule-context-block
                  .ruleContext=${request.rule_context}
                  .autoApproved=${autoApproved && !isNewConsole()}
                  .toolName=${calledTool(request)}
                ></approval-rule-context-block>
              </div>
            `
          : ''
      }
      ${isFileDiff && !callOpen ? argsBlock : nothing}
      ${
        !this.publicOnly && !runnerFlow && !isQuestion
          ? html`<details class="content-section raw-details">
              <summary>Raw details</summary>
              <pre>
${visibleText(JSON.stringify({ tool_args: storedArgs, rule_context: request.rule_context }, null, 2))}</pre>
            </details>`
          : nothing
      }
      ${
        this.history.length
          ? html`
              <div class="content-section">
                <h2>Route history</h2>
                <ul class="timeline">
                  ${this.history.map(
                    (event) => html`
                      <li>
                        <sl-icon
                          class="timeline-icon"
                          name=${this.timelineIcon(event)}
                        ></sl-icon>
                        <div class="timeline-body">
                          <p class="timeline-detail">
                            ${this.undeliveredNotification(event) ?? historyDetail(event.detail)}
                          </p>
                          <p class="timeline-meta">
                            ${
                              event.actor_email
                                ? html`<strong>${event.actor_email}</strong>
                                    · `
                                : ''
                            }
                            ${this.formatDate(event.timestamp)}
                          </p>
                          ${
                            event.comment
                              ? html`<div class="timeline-comment">
                                  ${event.comment}
                                </div>`
                              : ''
                          }
                        </div>
                      </li>
                    `
                  )}
                </ul>
              </div>
            `
          : ''
      }
      ${inCase ? nothing : form}
      ${isQuestion ? nothing : this.renderRecordedAnswer(request)}
      ${isResolved ? this.renderResolvedHeader(request) : ''}
      ${
        // Only true while the agent is still waiting: once a request is
        // approved, denied or timed out, "requires human review" misleads.
        isPending &&
        !this.reconciliationRequired &&
        request.timeout_decision !== 'approve'
          ? html`<div class="metadata">
              <sl-icon name="info-circle"></sl-icon>
              ${
                isQuestion
                  ? 'An automated agent asked this question.'
                  : request.rule_context?.runner_flow
                    ? 'The flow run is queued and starts on this runner only if you approve.'
                    : modelHold
                      ? 'The model content is held until an approver decides.'
                      : 'The tool call is held until an approver decides.'
              }
            </div>`
          : ''
      }
      <div class="records-row">
        <legal-hold-control
          resource-type="approval"
          resource-id=${request.id}
        ></legal-hold-control>
      </div>
    `;
    const answerText =
      request.approver_comment?.trim() || 'The answer was not recorded.';
    if (inCase)
      return this.renderCase(request, {
        cardBody,
        argumentsToShow,
        call: isQuestion
          ? nothing
          : html`${requestSummary}${runnerContext}${this.renderPublicationDestinations(request)}${argsBlock}`,
        question: !isQuestion
          ? nothing
          : isPending || overruling
            ? questionPanel
            : html` <h2>Question</h2>
                <div class="reasoning-text">${this.questionText}</div>
                ${
                  request.status === 'approved'
                    ? request.structured_answer
                      ? this.renderRecordedAnswer(request)
                      : html`<h2>Answer</h2>
                          <div class="reasoning-text">${answerText}</div>`
                    : nothing
                }`,
        form: form || null,
        isPending,
        countdown,
        expiringSoon,
        displayStatus,
      });
    return html`
      <div class="header">
        <h1>
          <sl-icon
            name=${isQuestion ? 'chat-left-quote' : 'shield-check'}
          ></sl-icon>
          ${
            isQuestion
              ? 'Agent question'
              : runnerFlow
                ? 'Runner approval'
                : modelHold
                  ? 'Model content approval'
                  : 'Tool execution approval'
          }
          <sl-badge
            pill
            class="chip status-badge"
            tabindex="-1"
            variant=${
              autoApproved ? 'neutral' : this.getStatusVariant(request.status)
            }
          >
            ${displayStatus}
          </sl-badge>
          ${
            countdown
              ? html`<sl-badge
                  pill
                  class="chip status-badge"
                  variant=${expiringSoon ? 'warning' : 'neutral'}
                >
                  <sl-icon name="hourglass"></sl-icon>
                  ${countdown}
                </sl-badge>`
              : ''
          }
        </h1>
        <p>
          ${
            request.status === 'pending' && request.my_decision === 'declined'
              ? pendingDeclineMessage(request)
              : isQuestion
                ? defaultApplied(request)
                  ? `Nobody answered in time, so ${requester} went ahead with its default`
                  : request.execution_notice
                    ? `${requester} asked for your answer`
                    : `${requester} is waiting on your answer before it continues`
                : runnerFlow
                  ? isPending
                    ? 'Decide whether this flow may run on your runner'
                    : 'Runner approval for this flow run'
                  : request.auto_approved_reason === 'timeout'
                    ? `${requester}'s tool call was automatically approved`
                    : autoApproved
                      ? `${requester}'s tool call ran without review`
                      : isPending
                        ? (target && visibleLine(request.summary ?? '')) ||
                          approvalQuestion(request)
                        : `${requester}'s request for approval`
          }
        </p>
        ${
          classifierTiming(request)
            ? html`<p class="classifier-timing" data-testid="classifier-timing">
                <sl-icon name="stopwatch"></sl-icon>
                ${classifierTiming(request)}
              </p>`
            : ''
        }
      </div>

      ${this.renderIntent(request)}
      ${
        this.approvalRequest.status === 'expired'
          ? html`
              <sl-alert variant="warning" open class="expired-banner">
                <sl-icon slot="icon" name="clock-history"></sl-icon>
                <strong>${approvalOutcomeLabel(this.approvalRequest)}:</strong>
                ${
                  {
                    ran: 'nobody answered in Preloop, and Claude Code reported that the call ran.',
                    unknown: localPromptAsker(
                      this.approvalRequest.rule_context?.asked_locally_by
                    ),
                    none: 'no response within the window',
                  }[localPromptOutcome(this.approvalRequest) ?? 'none']
                }
              </sl-alert>
            `
          : ''
      }
      ${
        isPending && hasExternalDecision(request)
          ? html`<sl-alert open variant="primary">
              ${
                request.external_url
                  ? html`<p>The decision is made on the external service.</p>
                      <a
                        href=${request.external_url}
                        rel="noopener noreferrer"
                        referrerpolicy="no-referrer"
                        >Decide on external service</a
                      >`
                  : html`Waiting for the external service to provide a decision
                    link.`
              }
            </sl-alert>`
          : ''
      }
      <sl-card>${cardBody}</sl-card>
      ${this.continuationLine(request)}
      ${this.canDecide || hasDraft(request.id) ? this.renderEditor(request) : ''}
      ${this.decisionTaken ? this.renderPostDecision() : ''}
      ${
        this.reconciliationRequired
          ? html`<div class="decision-recovery">
              <p>
                ${
                  this.reconciling
                    ? 'Checking the latest request status…'
                    : 'Could not refresh this request after the rejected decision. Retry to see its current status before deciding.'
                }
              </p>
              <sl-button
                ?disabled=${this.reconciling}
                ?loading=${this.reconciling}
                class="retry-status"
                @click=${this.reconcileDecision}
                >Retry status</sl-button
              >
            </div>`
          : this.canDecide
            ? this.renderDecisionBar(
                request,
                countdown,
                expiringSoon,
                argumentsToShow
              )
            : ''
      }
    `;
  }

  /** Counts live changes that leave the status as it was. */
  private caseVersion = 0;

  private receiptDelays: number[] = [];

  /** A synchronous caller can finish after the decision read, without a live event. */
  private watchReceipt(data: ApprovalCase, signal: AbortSignal): void {
    if (
      !this.receiptDelays.length ||
      (data.receipt.state !== 'missing' && data.receipt.state !== 'running')
    ) {
      this.receiptDelays = [];
      return;
    }
    const timer = window.setTimeout(async () => {
      this.receiptDelays.shift();
      try {
        const { refresh } = readApprovalCase(data.id, signal);
        const next = await refresh;
        if (signal.aborted || next.id !== data.id) return;
        this.caseData = next;
        this.watchReceipt(next, signal);
      } catch {
        // Keep the last known outcome if a background read fails.
        if (!signal.aborted) this.watchReceipt(data, signal);
      }
    }, this.receiptDelays[0]);
    signal.addEventListener('abort', () => clearTimeout(timer), { once: true });
  }

  /** New console: read the case beside the request; reuse a cached answer. */
  private loadCase(force = false): void {
    const request = this.approvalRequest;
    if (!isNewConsole() || this.publicOnly || !request) return;
    const key = `${request.id}:${request.status}:${request.my_decision ?? ''}:${this.caseVersion}`;
    if (!force && key === this.caseKey) return;
    if (this.caseKey && key !== this.caseKey) invalidateCase('approval');
    this.caseKey = key;
    this.caseLoading = true;
    this.caseError = false;
    this.caseAbort?.abort();
    const controller = (this.caseAbort = new AbortController());
    const id = request.id;
    let read: ReturnType<typeof readApprovalCase>;
    try {
      read = readApprovalCase(id, controller.signal);
    } catch {
      this.caseLoading = false;
      this.caseError = true;
      return;
    }
    if (read.hit && read.hit.value.id === id) this.caseData = read.hit.value;
    read.refresh.then(
      (value) => {
        if (controller.signal.aborted || this.approvalRequest?.id !== id)
          return;
        this.caseLoading = false;
        if (value.id !== id) {
          this.caseError = true;
          return;
        }
        this.caseData = value;
        this.watchReceipt(value, controller.signal);
        this.caseError = false;
      },
      () => {
        if (controller.signal.aborted) return;
        this.caseLoading = false;
        this.caseError = true;
      }
    );
  }

  protected updated(changed: PropertyValues): void {
    super.updated?.(changed);
    if (this.missed && !this.submitting && !this.loading) void this.catchUp();
    if (changed.has('approvalRequest')) {
      const previous = changed.get('approvalRequest') as ApprovalRequest | null;
      const current = this.approvalRequest;
      if (current?.status !== 'approved' || this.isQuestion)
        this.receiptDelays = [];
      else if (previous?.id === current.id && previous.status === 'pending')
        this.receiptDelays = [1000, 2000, 4000, 8000, 16000];
      if (!this.approvalRequest) this.caseData = null;
      else this.loadCase();
    }
  }

  /** The decided vote of this person, from the case or the request. */
  private caseChip(
    request: ApprovalRequest,
    displayStatus: string
  ): {
    label: string;
    tone: ChipTone;
  } {
    if (this.reconciliationRequired) return { label: displayStatus, tone: '' };
    if (this.isQuestion && request.status === 'approved')
      return { label: 'Answered', tone: 'ok' };
    switch (request.status) {
      case 'pending':
        return { label: 'Held', tone: 'warn' };
      case 'approved':
        return {
          label: displayStatus,
          tone:
            approvedButDidNotRun(request) || callRunsWhenAsked(request)
              ? 'warn'
              : request.auto_approved_reason
                ? ''
                : 'ok',
        };
      case 'declined':
        return { label: 'Denied', tone: 'bad' };
      default:
        return { label: displayStatus, tone: '' };
    }
  }

  /**
   * What became of a call whose agent does not wait on the line. The same
   * line says first that it has not run, and then how it ended.
   */
  private caseNote(
    request: ApprovalRequest,
    data: ApprovalCase | null
  ): string {
    if (request.is_question && request.status === 'approved') {
      if (request.picked_up_at) return 'Answer collected.';
      return request.rule_context?.mcp_execution === 'poll' &&
        request.execution_notice
        ? 'Answer saved, awaiting pickup.'
        : 'Answer saved.';
    }
    if (
      request.execution_notice &&
      !callerStoppedWaiting(request) &&
      (request.status === 'pending' || request.status === 'approved')
    )
      return request.execution_notice;
    if (callRunsWhenAsked(request))
      return request.status === 'approved'
        ? `Approved. ${NOT_RUN_YET}`
        : RUNS_WHEN_ASKED;
    if (
      request.status !== 'approved' ||
      request.rule_context?.mcp_execution !== 'poll' ||
      this.isQuestion
    )
      return '';
    const receipt = data?.receipt;
    if (receipt?.state === 'running') return CALL_RUNNING;
    return receipt?.state === 'received'
      ? (CALL_END[receipt.status ?? ''] ?? '')
      : '';
  }

  /** Who asked, with the name the Inbox shows for the same request. */
  private asker(request: ApprovalRequest, data: ApprovalCase | null): string {
    return approvalRequesterName(
      data?.agent_name
        ? { ...request, agent: { id: null, name: data.agent_name } }
        : request,
      data?.requester_hidden
        ? 'A member'
        : data?.requester || request.requester_name || 'An agent'
    );
  }

  private caseSteps(
    request: ApprovalRequest,
    data: ApprovalCase | null,
    countdown: string | null = null
  ): CaseStep[] {
    const who = this.asker(request, data);
    const unknown = 'Cannot tell yet.';
    const person = data?.requester_hidden
      ? who === 'A member'
        ? null
        : 'a member you cannot see'
      : (data?.requester ?? request.requester_name ?? null);
    const signIn = data?.sign_in ?? request.api_key?.name ?? null;
    const asked = html`${who}${person && person !== who && !who.includes(', signed in as ') ? html` for ${person}` : nothing}${
      signIn && who !== `API key ${signIn}`
        ? html`, signed in as ${signIn}`
        : nothing
    }.${
      request.session?.subject
        ? html` <span class="meta">Session: ${request.session.subject}</span>`
        : nothing
    }`;
    const rule = data?.rule;
    const ruleText =
      rule && rule.source !== 'missing'
        ? html`${rule.expression?.trim() === 'true' ? 'Every call requires approval.' : (rule.explanation ?? rule.rule_name ?? 'A rule held this call.')}${
            rule.expression && rule.expression.trim() !== 'true'
              ? html` <code class="mono">${rule.expression}</code>`
              : nothing
          }${
            rule.source === 'current' && request.status !== 'pending'
              ? html` <span class="meta"
                  >(current rule; no snapshot was kept)</span
                >`
              : nothing
          }`
        : data
          ? data.routing.workflow
            ? html`Held for approval by
              ${approvalRouteLabel(data.routing.workflow)}. The rule was not
              recorded.`
            : unknown
          : html`<span class="stroke"></span>`;
    const routing = data?.routing;
    const approvers = routing
      ? [
          ...routing.approvers,
          ...(routing.hidden_approvers
            ? [`${routing.hidden_approvers} more`]
            : []),
        ]
      : [];
    const votes = routing?.votes ?? [];
    const quorum =
      routing && routing.approvals_required > 1
        ? ` ${routing.approvals_required} approvals are needed.`
        : '';
    const timeout =
      asksNext(request) ??
      (request.timeout_decision === 'approve'
        ? request.is_question
          ? 'the agent goes ahead with its default'
          : 'it is approved on timeout'
        : 'the request expires');
    const approval =
      request.status === 'pending'
        ? html`${
            request.rule_context?.connection_note_review
              ? 'Only a routed approver who can manage tools can decide this change.'
              : approvers.length
                ? `${approvers.join(' or ')} can decide in Inbox.`
                : 'Any approver can decide in Inbox.'
          }${quorum}${
            countdown
              ? ` If nobody decides ${countdown.slice(countdown.lastIndexOf(' in ') + 1)}, ${timeout}.`
              : ''
          }`
        : html`${this.isQuestion && request.status === 'approved' ? 'Answered' : approvalOutcomeLabel(request)}${
            request.resolved_at
              ? ` ${formatRelativeTime(request.resolved_at)}`
              : ''
          }.${
            request.status === 'declined' && request.approver_comment?.trim()
              ? html` <span data-testid="case-reason"
                  >Reason: “${request.approver_comment.trim()}”</span
                >`
              : nothing
          }`;
    const unasked =
      request.status === 'approved' && request.auto_approved_reason
        ? ` ${approvalDecisionCause(request).description}`
        : '';
    const voteList = votes.length
      ? html`<ul class="case-votes" data-testid="case-votes">
          ${votes.map(
            (vote) =>
              html`<li>
                <span
                  >${vote.mine ? 'You' : (vote.actor ?? 'A member you cannot see')}</span
                >
                ·
                ${vote.decision === 'approved' ? (this.isQuestion ? 'Answered' : 'Approved') : 'Denied'}
                ${vote.at ? html`· <span class="meta">${formatRelativeTime(vote.at)}</span>` : nothing}
                ${vote.channel ? html`· <span class="meta">${vote.channel}</span>` : nothing}
              </li>`
          )}
        </ul>`
      : nothing;
    const argCount = Object.keys(
      visibleApprovalArguments(request.tool_args)
    ).length;
    const receipt = data?.receipt;
    const result =
      request.status === 'pending'
        ? callerStoppedWaiting(request)
          ? 'The agent stopped waiting, so this call will not run.'
          : 'Waiting for a decision.'
        : receipt?.state === 'received' &&
            receipt.ran_at &&
            (!request.resolved_at ||
              Date.parse(receipt.ran_at) >= Date.parse(request.resolved_at))
          ? html`${CALL_END[receipt.status ?? ''] ?? 'The call ended.'}
              <span class="meta">${formatRelativeTime(receipt.ran_at)}</span>`
          : receipt?.state === 'received'
            ? (receipt.summary ??
              CALL_END[receipt.status ?? ''] ??
              `The tool reported ${receipt.status}.`)
            : receipt?.state === 'awaiting_poll'
              ? 'Not run yet. It runs when the agent asks again.'
              : receipt?.state === 'running'
                ? CALL_RUNNING
                : receipt?.state === 'not_run'
                  ? approvedButDidNotRun(request)
                    ? 'The call did not run. The agent had stopped waiting.'
                    : 'The call did not run.'
                  : receipt?.state === 'missing' && localPromptOutcome(request)
                    ? `Preloop cannot tell whether the call ran. ${localPromptAsker(request.rule_context?.asked_locally_by)}`
                    : receipt?.state === 'missing'
                      ? data?.record?.can_open
                        ? 'Cannot tell yet. No result was recorded for this call.'
                        : 'Cannot tell. The audit log may show whether this call ran, and you cannot open it.'
                      : html`<span class="stroke"></span>`;
    return [
      { id: 'asked', label: 'Asked by', body: asked },
      {
        id: 'rules',
        label: 'Rules evaluated',
        body: ruleText,
        unavailable: rule?.source === 'missing' && !data?.routing?.workflow,
      },
      {
        id: 'approval',
        label: this.isQuestion ? 'Answer' : 'Approval',
        body: html`${approval}${unasked}${voteList}`,
        tone: request.status === 'pending' ? 'warn' : undefined,
      },
      {
        id: 'calls',
        label: 'Calls',
        body: html`<b>${callLabel(request)}</b>${
            argCount && !this.isQuestion
              ? ` · ${argCount} argument${argCount === 1 ? '' : 's'}`
              : nothing
          }${
            request.status === 'pending' && callerStoppedWaiting(request)
              ? html`<div class="meta">
                  Approve or Deny only records your decision. If the agent tries
                  again, it asks again.
                </div>`
              : request.status === 'pending'
                ? html`<div class="meta">
                    Approving lets ${who} run this call
                    once${signIn ? ` with ${signIn}` : ''}${callRunsWhenAsked(request) ? ', when it asks again' : ''}.
                  </div>`
                : nothing
          }`,
      },
      {
        id: 'result',
        label: 'Result',
        body:
          this.isQuestion && request.status === 'approved'
            ? this.caseNote(request, data) || 'The answer was recorded.'
            : result,
        tone:
          receipt?.state === 'received'
            ? receipt.status !== 'executed' &&
              (receipt.ran_at || (receipt.status ?? '') in CALL_END)
              ? 'warn'
              : 'ok'
            : receipt?.state === 'missing' || receipt?.state === 'awaiting_poll'
              ? 'warn'
              : undefined,
      },
      {
        id: 'cost',
        label: 'Cost',
        body: this.isQuestion
          ? 'Preloop does not measure the cost of answers.'
          : 'Preloop does not measure the cost of this tool call.',
      },
    ];
  }

  /** Comment and standing-allow choices sent with the header decision. */
  private renderCaseDecision(request: ApprovalRequest) {
    return html`<div class="case-decision">
      ${this.keyLegend()}
      <sl-input
        class="decision-comment"
        size="small"
        ?required=${request.require_reason}
        placeholder=${request.require_reason ? 'Reason (required)' : 'Comment (optional), sent with your decision'}
        aria-label="Comment, sent with your decision"
        .value=${this.comment}
        @sl-input=${(e: any) => (this.comment = e.target.value)}
        ?disabled=${this.submitting}
      ></sl-input>
      ${
        this.canWriteAgentRules(request) &&
        !askedByArgumentRule(request) &&
        !this.isCorrected
          ? html`<sl-checkbox
              class="always-allow"
              size="small"
              ?checked=${this.alwaysAllow}
              ?disabled=${this.submitting}
              @sl-change=${(e: any) => (this.alwaysAllow = e.target.checked)}
            >
              Always allow ${callLabel(request)} for
              ${visibleLine(request.managed_agent_name || 'this agent')}
            </sl-checkbox>`
          : nothing
      }
      ${
        this.runnerFlowGrantTarget(request) && !this.isCorrected
          ? html`<sl-checkbox
              class="always-allow always-allow-flow"
              size="small"
              ?checked=${this.alwaysAllowFlow}
              ?disabled=${this.submitting}
              @sl-change=${(e: any) => (this.alwaysAllowFlow = e.target.checked)}
            >
              Always allow
              ${request.rule_context?.runner_flow?.flow?.name || 'this flow'} on
              ${request.rule_context?.runner_flow?.runner?.name || 'this runner'}
              until revoked
            </sl-checkbox>`
          : nothing
      }
      ${
        this.requesterCredentialError
          ? html`<p class="decision-error" role="alert">
              This request was raised from your own session. Someone else, or
              you from another sign-in, has to decide it.
            </p>`
          : nothing
      }
    </div>`;
  }

  /** Summarise only arguments the approver can already read on this page. */
  private batchSummary(
    request: ApprovalRequest,
    args: Record<string, unknown> | undefined,
    inCase: boolean
  ): unknown {
    if (!args || this.publicOnly || !hasToolArguments(request)) return nothing;
    const context = request.rule_context;
    const hidden =
      context?.tool_args_redacted ||
      context?.restorations?.length ||
      context?.approver_view === 'redacted';
    const batches = approvalBatches(visibleApprovalArguments(args));
    if (!batches.length) return nothing;
    return html`<div data-material slot=${inCase ? 'actions' : nothing}>
      <strong>${callLabel(request)}</strong>
      ${hidden ? html`<strong> · Some values are hidden.</strong>` : nothing}
      ${batches.map(({ path, items, summary, highest: first }) => {
        return html`<div>
          <div data-batch>
            <strong>${summary[0]}</strong> ·
            ${path}${summary.slice(1).map((part) => html` · <span>${part}</span>`)}
          </div>
          ${
            first
              ? html`<details>
                  <summary>Item ${first.index + 1} · ${first.label}</summary>
                  <pre>
${visibleText(JSON.stringify(items[first.index], null, 2))}</pre>
                </details>`
              : nothing
          }
        </div>`;
      })}
      ${!inCase || !this.hiddenCallLines ? html`<button type="button" @click=${this.showWholeCall}>Review arguments</button>` : nothing}
    </div>`;
  }

  private async showWholeCall() {
    const bounded = this.shadowRoot?.querySelector<BoundedContent>(
      '.case-call bounded-content'
    );
    if (!bounded) {
      const content = this.renderRoot.querySelector<HTMLElement>(
        'approval-request-content, args-diff'
      );
      content?.setAttribute('full', '');
      content?.scrollIntoView({ block: 'start' });
      return;
    }
    bounded.open = true;
    await bounded.updateComplete;
    this.shadowRoot
      ?.querySelector<HTMLElement>('.case-call')
      ?.scrollIntoView({ block: 'start' });
  }

  private renderCase(
    request: ApprovalRequest,
    parts: {
      cardBody: unknown;
      argumentsToShow: Record<string, unknown> | undefined;
      /** What the agent asked to run, open and bounded once. */
      call: unknown;
      question: unknown;
      /** The data an approval needs, or null when it needs none. */
      form: unknown;
      isPending: boolean;
      countdown: string | null;
      expiringSoon: boolean;
      displayStatus: string;
    }
  ) {
    const data =
      this.caseData && this.caseData.id === request.id ? this.caseData : null;
    const who = this.asker(request, data);
    const isQuestion = this.isQuestion;
    const external = hasExternalDecision(request);
    const chip = this.caseChip(request, parts.displayStatus);
    const heading = isQuestion
      ? `${who} asked a question`
      : (agentCallTitle(who, callLabel(request), request.tool_args) ??
        `${who} asked to run ${callLabel(request)}`);
    const command = commandLine(request.tool_args);
    // Keep the command beside the buttons unless a short heading already shows it.
    const titled =
      heading.length <= SHORT_HEADING &&
      agentCallTitle(who, callLabel(request), request.tool_args) !== null;
    const facts = [
      request.requested_at
        ? `Asked ${formatRelativeTime(request.requested_at)}`
        : '',
      parts.countdown ?? '',
      isQuestion ? '' : 'cost not metered',
    ].filter(Boolean);
    const blocked =
      data && !data.can_decide
        ? data.cannot_decide_reason
        : data?.can_approve === false
          ? 'Another admin must approve desktop control. You can deny it now.'
          : null;
    const decidable =
      parts.isPending &&
      !isQuestion &&
      !external &&
      this.canDecide &&
      !this.reconciliationRequired &&
      !(data && !data.can_decide);
    const voted = request.my_decision ?? data?.my_decision ?? null;
    const copyLink = () => {
      void navigator.clipboard
        ?.writeText(
          location.origin + consoleHref(`/console/approvals/${request.id}`)
        )
        .then(() => showToast('Link copied.', 'success'));
    };
    const auditHref = data?.record?.can_open ? data.record.href : null;
    const requested =
      !!data?.access_request_state && data.access_request_state !== 'withdrawn';
    // Who may edit rules changes the rule and has nobody to ask.
    const draft = data?.rule_draft?.propose_only === false && data.rule_draft;
    const heldBy = data?.links?.find((link) => link.kind === 'rule');
    const editRule = !draft
      ? null
      : heldBy?.href
        ? { href: heldBy.href, label: 'Open the rule' }
        : {
            href: draft.href,
            label: draft.blank ? RULE_FOR_TOOL : 'Create a rule from this call',
          };
    const primary = decidable
      ? html`${this.batchSummary(request, parts.argumentsToShow, true)}${
          command || (this.hiddenCallLines && !isQuestion)
            ? html`<span
                slot="actions"
                class="hidden-call"
                data-testid="hidden-call"
                >${
                  command
                    ? html`<code class=${titled ? 'titled' : nothing}
                        >${callLabel(request)}: ${command.text}</code
                      >`
                    : nothing
                }${
                  this.hiddenCallLines && !isQuestion
                    ? html`<span
                        >${hiddenLinesText(this.hiddenCallLines)}.
                        <button type="button" @click=${this.showWholeCall}>
                          Review arguments
                        </button></span
                      >`
                    : nothing
                }</span
              >`
            : nothing
        }${
          this.undoable
            ? this.renderUndo('actions')
            : html`<sl-button
                  slot="actions"
                  size="small"
                  class="deny"
                  ?disabled=${this.submitting}
                  @click=${this.handleDeny}
                  >Deny</sl-button
                >${this.renderEditButton('actions', 'small')}<sl-button
                  slot="actions"
                  size="small"
                  variant="primary"
                  class="approve"
                  ?loading=${this.submitting}
                  ?disabled=${this.submitting || data?.can_approve === false}
                  @click=${() => this.handleApprove()}
                  >${this.approveLabel}</sl-button
                >`
        }`
      : data?.own_refusal && !requested && editRule
        ? html`<sl-button
            slot="actions"
            size="small"
            variant="primary"
            data-testid="case-edit-rule"
            href=${consoleHref(editRule.href)}
            >${editRule.label}</sl-button
          >`
        : data?.own_refusal
          ? html`<sl-button
              slot="actions"
              size="small"
              variant="primary"
              href=${consoleHref(`/console/settings/access-grants?request=approval:${request.id}`)}
              >${requested ? 'View access request' : 'Ask for access'}</sl-button
            >`
          : auditHref && !parts.isPending
            ? html`<sl-button
                slot="actions"
                size="small"
                variant="primary"
                href=${auditHref}
                >Open in Audit log</sl-button
              >`
            : !(parts.isPending && isQuestion)
              ? html`<sl-button slot="actions" size="small" @click=${copyLink}
                  >Copy link</sl-button
                >`
              : nothing;
    return html`<work-case
      kind="approval"
      crumb="Inbox"
      crumbHref=${inboxOrigin()}
      heading=${heading}
      chip=${chip.label}
      chipTone=${chip.tone}
      note=${this.caseNote(request, data)}
      .facts=${facts}
      .steps=${this.caseSteps(request, data, parts.countdown)}
      .links=${data?.links ?? []}
      .record=${data?.record}
      ?recordFailed=${this.caseError}
      ?loading=${!data && !this.caseError}
      .actionsAt=${!decidable ? 'header' : parts.form ? 'decision' : 'narrow-decision'}
      error=${
        this.caseError
          ? 'The latest decision is unavailable.'
          : this.reconciliationRequired
            ? 'Could not refresh this request after the rejected decision.'
            : ''
      }
      .retry=${
        this.reconciliationRequired
          ? () => void this.reconcileDecision()
          : () => this.loadCase(true)
      }
    >
      ${primary}
      ${
        parts.call === nothing
          ? nothing
          : html`<section
              slot="call"
              class="case-call"
              data-testid="held-call"
              aria-label="What the agent asked to run"
            >
              ${keyed(
                request.id,
                html`<bounded-content
                  @hidden-lines=${(event: CustomEvent<HiddenLinesDetail>) =>
                    (this.hiddenCallLines = event.detail.lines)}
                  >${parts.call}</bounded-content
                >`
              )}
            </section>`
      }
      ${this.continuationLine(request)}
      ${
        parts.question === nothing
          ? nothing
          : html`<div slot="decision" class="case-form">${parts.question}</div>`
      }
      ${
        decidable
          ? html`<div slot="decision" class="case-decision">
              ${parts.form ? html`<div class="case-form">${parts.form}</div>` : nothing}
              ${this.renderEditor(request)}${this.renderCaseDecision(request)}
            </div>`
          : hasDraft(request.id)
            ? html`<div slot="decision">${this.renderEditor(request)}</div>`
            : nothing
      }
      ${
        voted && parts.isPending
          ? html`<p class="case-note" role="status">
              Your vote is recorded:
              ${voted === 'approved' ? (isQuestion ? 'Answered' : 'Approved') : 'Denied'}.
              ${pendingDeclineMessage(request)}
            </p>`
          : blocked && parts.isPending
            ? html`<p class="case-note" role="status">${blocked}</p>`
            : nothing
      }
      ${
        parts.isPending && external
          ? html`<p class="case-note">
              The decision is made on the external service.
              ${
                request.external_url
                  ? html`<a
                      href=${request.external_url}
                      rel="noopener noreferrer"
                      referrerpolicy="no-referrer"
                      >Decide on external service</a
                    >`
                  : nothing
              }
            </p>`
          : nothing
      }
      ${this.publicOnly ? nothing : notificationReceipts(request)}
      ${this.renderIntent(request, true)}
      <details class="case-details">
        <summary>
          ${isQuestion ? 'Arguments and history' : 'History and raw details'}
        </summary>
        <div class="case-details-body">${parts.cardBody}</div>
      </details>
      ${this.decisionTaken ? this.renderPostDecision() : nothing}
      <div slot="side" class="case-side-actions">
        ${isQuestion ? nothing : this.renderCaseRuleAction(request, data)}
        <sl-button
          size="small"
          href=${consoleHref(data?.decided_href ?? '/console/inbox?tab=decided')}
          >Show decided</sl-button
        >
        <sl-button size="small" @click=${copyLink}>Copy link</sl-button>
        ${this.promptSettingLink(request)}
      </div>
    </work-case>`;
  }

  /** From one of Claude Code's own prompts to the setting that answers them. */
  private promptSettingLink(request: ApprovalRequest): unknown {
    if (
      this.publicOnly ||
      !this.permissionsLoaded ||
      !request.rule_context?.asked_locally_on_expiry ||
      request.rule_context.asked_locally_by
    )
      return nothing;
    return claudePromptSettingLink(request.managed_agent_id, this.permissions);
  }

  /** The case editor resolves the tool without copying original arguments. */
  private renderCaseRuleAction(
    request: ApprovalRequest,
    data: ApprovalCase | null
  ) {
    if (request.tool_name === 'owner_consent')
      return html`<p class="case-note">${OWNER_CONSENT_RULE_REASON}</p>`;
    if (!data)
      return this.caseError
        ? html`<p class="case-note">
            Retry loading the case to check rule access.
          </p>`
        : nothing;
    const draft = data.rule_draft;
    const reason = this.caseRuleStatusReason(request);
    if (reason || draft?.blank)
      return html`<p class="case-note">
          ${reason ?? 'The time to answer has passed, so no rule can be made from this call.'}
        </p>
        ${draft?.blank ? html`<sl-button size="small" href=${draft.href}>${RULE_FOR_TOOL}</sl-button>` : nothing}`;
    if (!draft)
      return html`<p class="case-note">
        No rule draft is available for this approval. Ask a rule manager to
        review the tool.
      </p>`;
    return html`<sl-button size="small" href=${draft.href}
      >${draft.propose_only ? 'Propose a rule from this call' : 'Create a rule from this call'}</sl-button
    >`;
  }

  private renderIntent(request: ApprovalRequest, inCase = false) {
    // On one line with its tags below: the block keeps white space.
    const reasoning = visibleText(request.agent_reasoning ?? '');
    return request.agent_reasoning
      ? html`<div class="content-section" slot=${inCase ? 'intent' : nothing}>
          <h2>Why the agent wants this</h2>
          <div class="reasoning-text">${reasoning}</div>
        </div>`
      : nothing;
  }

  /**
   * The answer somebody already gave, as fields rather than as a JSON blob.
   *
   * The agent acts on the JSON; a person reading the record afterwards needs
   * the same facts in a shape they can scan.
   */
  private renderRecordedAnswer(request: ApprovalRequest) {
    const answer = request.structured_answer;
    if (!answer || Object.keys(answer).length === 0) return '';
    const properties = request.question_schema?.properties ?? {};
    const titles = new Map(
      request.question_items?.map((item) => [item.id, item.title])
    );
    const titled = (v: unknown): unknown => {
      if (typeof v === 'string' && titles.get(v))
        return `${titles.get(v)} (${v})`;
      if (v && typeof v === 'object' && 'id' in v)
        return { ...v, id: titled(v.id) };
      return v;
    };
    return html`
      <div class="content-section recorded-answer">
        <h2>Answer</h2>
        <dl class="answer-list">
          ${Object.entries(answer).map(
            ([name, value]) => html`
              <dt>
                ${visibleLine(properties[name]?.title || name.replace(/_/g, ' '))}
              </dt>
              <dd>
                ${visibleText(formatAnswerValue(Array.isArray(value) ? value.map(titled) : titled(value)))}
              </dd>
            `
          )}
        </dl>
      </div>
    `;
  }

  /**
   * The facts about this request on one hairline strip: who asked, what for,
   * where from, and when. Who asked is the attribution line, so the agent,
   * the key, the session and the run are all links: "which agent is this,
   * and on whose credential" is the first question a decision raises.
   */
  private renderFactStrip(
    request: ApprovalRequest,
    source: string | null,
    isPending: boolean,
    countdown: string | null
  ) {
    const shortId = request.id.slice(0, 8);
    return html`
      <div class="fact-strip">
        <attribution-line class="fact" .source=${request}></attribution-line>
        ${
          request.requester_name
            ? html`<div class="fact">
                <span class="fact-label">User</span
                ><span>${visibleLine(request.requester_name)}</span>
              </div>`
            : nothing
        }
        ${
          request.server_name
            ? html`<div class="fact">
                <span class="fact-label">Server</span
                ><span>${visibleLine(request.server_name)}</span>
              </div>`
            : nothing
        }

        <div class="fact">
          <span class="fact-label"
            >${approvalTarget(request)?.startsWith('model.') ? 'Model' : 'Tool'}</span
          >
          <code
            >${approvalTarget(request)?.startsWith('model.') ? visibleLine(String(request.tool_args.model || 'Unknown')) : callLabel(request)}</code
          >
        </div>
        ${
          source
            ? html`<div class="fact">
                <span class="fact-label">Adapter</span>
                <span>${source}</span>
              </div>`
            : ''
        }
        ${
          getApprovalRepository(request.tool_args)
            ? html`<div class="fact">
                <span class="fact-label">Repository</span>
                <repository-chip
                  .toolArgs=${request.tool_args}
                ></repository-chip>
              </div>`
            : ''
        }
        <div class="fact">
          <span class="fact-label">Requested</span>
          <span title=${this.formatDate(request.requested_at)}
            >${formatRelativeTime(request.requested_at)}</span
          >
        </div>
        ${
          // Once decided there is nothing left to expire, so the deadline goes.
          isPending && countdown
            ? html`<div class="fact">
                <span class="fact-label"
                  >${
                    asksNext(request)
                      ? request.rule_context?.asked_locally_by
                        ? 'Goes back to the agent'
                        : 'Asked in Claude Code'
                      : 'Expires'
                  }</span
                >
                <span title=${this.formatDate(request.expires_at || '')}
                  >${
                    asksNext(request)
                      ? countdown.slice(countdown.lastIndexOf(' in ') + 1)
                      : countdown.replace('expires ', '')
                  }</span
                >
              </div>`
            : ''
        }
        <div class="fact">
          <span class="fact-label">Request</span>
          <code class="request-id">${shortId}</code>
          <sl-icon-button
            class="copy-id"
            name="clipboard"
            label="Copy the full request id"
            @click=${() => this.copyRequestId(request.id)}
          ></sl-icon-button>
        </div>
      </div>
    `;
  }

  /**
   * Can this operator turn the decision into a standing rule?
   *
   * Only for a request that names its agent: the rule is stored on that
   * agent's scoped governance, so an approval with no `managed_agent_id` has
   * nowhere to put it. A public-token viewer never sees it.
   */
  private canWriteAgentRules(request: ApprovalRequest): boolean {
    if (this.publicOnly) return false;
    if (!request.managed_agent_id) return false;
    // Wait for the profile rather than drawing a checkbox that may vanish.
    if (!this.permissionsLoaded) return false;
    return hasPermission(this.permissions, 'manage_agents');
  }

  /**
   * Write "allow <tool> for this agent" as a scoped rule on the agent.
   *
   * The evaluator returns on the first matching scoped rule in list order
   * (`policy_evaluator._evaluate_rule_candidates`) and a rule with no
   * condition matches everything, so the new allow has to go in front: the
   * catch-all `require_approval` that raised this request is usually already
   * there, and an allow behind it would never be reached. The previous rule
   * set is kept so Undo can put it back exactly.
   */
  /** The runner id of an owner consent request that can carry a flow grant. */
  private runnerFlowGrantTarget(request: ApprovalRequest): string | null {
    // The signed-out token page cannot create a grant (no session).
    if (this.publicOnly || request.tool_name !== 'owner_consent') return null;
    if (!request.rule_context?.runner_flow?.flow) return null;
    const runnerId = (request.tool_args as Record<string, unknown> | undefined)
      ?.runner_id;
    return typeof runnerId === 'string' && runnerId ? runnerId : null;
  }

  /** Store "allow this flow on this runner until revoked" after approving. */
  private async applyRunnerFlowGrant(request: ApprovalRequest) {
    const runnerId = this.runnerFlowGrantTarget(request);
    if (!runnerId) return;
    const flowName =
      request.rule_context?.runner_flow?.flow?.name || 'this flow';
    try {
      const grant = await createRunnerFlowGrant(runnerId, {
        approval_request_id: request.id,
      });
      showToast(
        `Later runs of ${flowName} start on this runner without asking. Revoke it on the Runners page.`,
        'success',
        {
          label: 'Undo',
          onClick: () => {
            void revokeRunnerFlowGrant(grant.id).then(
              () =>
                showToast('Grant revoked. Later runs ask again.', 'neutral'),
              (err: Error) => showToast(err.message, 'danger')
            );
          },
        }
      );
    } catch (err: any) {
      showToast(
        `Approved, but the always-allow grant was not saved: ${err.message}`,
        'danger'
      );
    }
  }

  private async applyAlwaysAllow(request: ApprovalRequest) {
    const agentId = request.managed_agent_id;
    if (!agentId) return;
    try {
      const current = await getAgentGovernance(agentId);
      const config = current.config;
      const rules = normalizeScopedToolRules(config.tool_rules);
      // The next call arrives under the tool's own name.
      const toolName = calledTool(request);
      const forTool = rules[toolName] || [];
      const ruleId = `scoped:${toolName}:allow-from-${request.id.slice(0, 8)}`;
      rules[toolName] = [
        {
          id: ruleId,
          action: 'allow',
          condition_expression: null,
          condition_type: 'simple',
          priority: 0,
          description: `Created from approval ${request.id.slice(0, 8)}`,
          is_enabled: true,
          approval_workflow_id: null,
        },
        // Everything that was there keeps its relative order, one step down.
        ...forTool.map((rule, index) => ({ ...rule, priority: index + 1 })),
      ];
      await this.saveToolRules(
        agentId,
        current,
        serializeScopedToolRules(rules)
      );
      showToast(
        `Rule added. Future ${callLabel(request)} calls from ${visibleLine(
          request.managed_agent_name || 'this agent'
        )} run without asking.`,
        'success',
        {
          label: 'Undo',
          onClick: () => {
            void this.undoAlwaysAllow(agentId, toolName, ruleId);
          },
        }
      );
    } catch {
      showToast(
        'The decision was recorded, but the rule could not be saved.',
        'danger'
      );
    }
  }

  /** Take back this one rule. Everything saved since then stays. */
  private async undoAlwaysAllow(
    agentId: string,
    toolName: string,
    ruleId: string
  ) {
    try {
      const current = await getAgentGovernance(agentId);
      const rules = normalizeScopedToolRules(current.config.tool_rules);
      const left = (rules[toolName] || []).filter((rule) => rule.id !== ruleId);
      if (left.length) rules[toolName] = left;
      else delete rules[toolName];
      await this.saveToolRules(
        agentId,
        current,
        serializeScopedToolRules(rules)
      );
      showToast('Rule removed.', 'neutral');
    } catch {
      showToast('Could not remove the rule.', 'danger');
    }
  }

  /** Save the subject config with only `tool_rules` changed. */
  private async saveToolRules(
    agentId: string,
    base: SubjectGovernanceResponse,
    toolRules: Record<string, Array<Record<string, unknown>>>
  ) {
    await saveGovernanceChange({
      base,
      mine: { ...base.config, tool_rules: toolRules },
      read: () => getAgentGovernance(agentId),
      write: (config, revision) =>
        updateAgentGovernance(agentId, config, revision),
    });
  }

  /** Render the two complete texts, highlighting changes without parsing markup. */
  private renderNoteReview(args: Record<string, unknown>) {
    const { current_note: before, note: after, reason } = args;
    if (
      typeof before !== 'string' ||
      typeof after !== 'string' ||
      typeof reason !== 'string'
    ) {
      return html`<p>Full note unavailable. Do not approve this request.</p>`;
    }
    const lines = diffLines(
      before ? toDiffLines(before) : [],
      after ? toDiffLines(after) : []
    );
    const side = (current: boolean) =>
      lines.map(({ type, text }) => {
        const shown = visibleText(text);
        if (type === 'context') return html`<span>${shown}</span>`;
        if (current && type === 'removed') return html`<del>${shown}</del>`;
        if (!current && type === 'added') return html`<ins>${shown}</ins>`;
        return nothing;
      });
    return html`<section class="content-section note-review">
      <h2>Note for all agents</h2>
      <p>
        Preloop applies the note on approval, even if the agent disconnects.
        Every agent receives the new instructions on its next connection.
      </p>
      <h3>Agent’s reason</h3>
      <pre>${visibleText(reason)}</pre>
      <h3>Current note</h3>
      ${before ? html`<pre>${side(true)}</pre>` : 'No note set.'}
      <h3>Proposed note</h3>
      ${after ? html`<pre>${side(false)}</pre>` : 'Remove the note for all agents.'}
    </section>`;
  }

  /**
   * Bash and friends carry a command, a file edit carries changes, anything
   * else carries arguments. The heading names what is under it.
   */
  private argsHeading(request: ApprovalRequest): string {
    const args = visibleApprovalArguments(request.tool_args);
    if (typeof args.command === 'string' || typeof args.cmd === 'string') {
      return 'Command';
    }
    return fileEditsFromArgs(args).length > 0 ? 'Changes' : 'Arguments';
  }

  private async copyRequestId(id: string) {
    try {
      await navigator.clipboard.writeText(id);
      showToast('Request id copied.', 'success');
    } catch {
      showToast('Could not copy the request id.', 'danger');
    }
  }

  /**
   * What happened to a resolved request, in one line: who decided and how
   * long the agent waited. `responses[]` is not serialised by the API, so the
   * decider comes from the workflow-history timeline, which carries the actor.
   */
  private renderResolvedHeader(request: ApprovalRequest) {
    const label = approvalOutcomeLabel(request);
    // Nobody decided a closed request. The label names who put it away.
    const decider =
      request.closed_reason || defaultApplied(request) ? null : this.decider();
    const elapsed = this.decisionElapsed(request);
    const parts: string[] = [
      decider ? `${label} by ${decider}` : label,
      elapsed ? `${elapsed} after request` : '',
    ].filter(Boolean);
    return html`
      <div class="resolved-info">
        <h3>
          <sl-icon name=${this.resolvedIcon(request.status)}></sl-icon>
          ${parts.join(' · ')}
        </h3>
        ${
          request.approver_comment
            ? html`
                <p>
                  <strong
                    >${defaultApplied(request) ? 'Default' : 'Comment'}</strong
                  >
                </p>
                <div class="code-block">${request.approver_comment}</div>
              `
            : ''
        }
      </div>
    `;
  }

  private resolvedIcon(status: string): string {
    switch (status) {
      case 'approved':
        return 'check-circle';
      case 'declined':
        return 'x-circle';
      case 'expired':
        return 'clock-history';
      default:
        return 'slash-circle';
    }
  }

  /** Who decided: a person from the timeline, an AI judge, or a bypass. */
  private decider(): string | null {
    const request = this.approvalRequest;
    if (!request) return null;
    const cause = approvalDecisionCause(request);
    if (request.auto_approved_reason || request.decided_by_ai)
      return cause.decider;
    const vote = [...this.history]
      .reverse()
      .find((event) => event.event_type === 'vote_received');
    if (!vote) return cause.decider;
    return vote.actor_email || 'an approver';
  }

  /** How long the agent waited, as "12s", "4m" or "2h". */
  private decisionElapsed(request: ApprovalRequest): string | null {
    if (!request.resolved_at) return null;
    const elapsed =
      parseUTCDate(request.resolved_at).getTime() -
      parseUTCDate(request.requested_at).getTime();
    if (!Number.isFinite(elapsed) || elapsed < 0) return null;
    const seconds = Math.round(elapsed / 1000);
    if (seconds < 60) return `${seconds}s`;
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${minutes}m`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${hours}h`;
    return `${Math.round(hours / 24)}d`;
  }

  /** The decision, always on screen, whatever the operator has scrolled to. */
  private renderDecisionBar(
    request: ApprovalRequest,
    countdown: string | null,
    expiringSoon: boolean,
    argumentsToShow: Record<string, unknown> | undefined
  ) {
    const requester = approvalRequesterName(
      request,
      request.requester_name || 'AI agent'
    );
    return html`
      <div class="decision-bar">
        ${this.batchSummary(request, argumentsToShow, false)}
        <div class="decision-summary">
          <div class="decision-title" title=${this.decisionSummary(request)}>
            ${
              this.decisionSummary(request).includes(callLabel(request)) ||
              request.summary?.trim()
                ? nothing
                : html`<code>${callLabel(request)}</code> `
            }${this.decisionSummary(request)}
          </div>
          ${
            request.execution_notice || request.timeout_decision !== 'approve'
              ? html`
                  <div class="decision-paused">
                    ${request.execution_notice ?? `${requester} is paused until you decide`}
                  </div>
                `
              : nothing
          }
          ${
            countdown
              ? html`<sl-badge
                  pill
                  class="chip countdown-chip"
                  variant=${expiringSoon ? 'warning' : 'neutral'}
                >
                  <sl-icon name="hourglass"></sl-icon>
                  ${countdown}
                </sl-badge>`
              : ''
          }
        </div>
        ${this.keyLegend()}
        <sl-input
          class="decision-comment"
          size="small"
          ?required=${request.require_reason}
          label=${request.require_reason ? 'Reason (required)' : 'Comment (optional)'}
          placeholder=${request.require_reason ? 'Reason (required)' : 'Comment (optional)'}
          .value=${this.comment}
          @sl-input=${(e: any) => (this.comment = e.target.value)}
          ?disabled=${this.submitting}
        ></sl-input>
        ${
          this.canWriteAgentRules(request) &&
          !askedByArgumentRule(request) &&
          !this.isCorrected
            ? html`<sl-checkbox
                class="always-allow"
                ?checked=${this.alwaysAllow}
                ?disabled=${this.submitting}
                @sl-change=${(e: any) => (this.alwaysAllow = e.target.checked)}
              >
                Always allow ${callLabel(request)} for
                ${visibleLine(request.managed_agent_name || 'this agent')}
              </sl-checkbox>`
            : ''
        }
        ${
          this.runnerFlowGrantTarget(request) && !this.isCorrected
            ? html`<sl-checkbox
                class="always-allow always-allow-flow"
                ?checked=${this.alwaysAllowFlow}
                ?disabled=${this.submitting}
                @sl-change=${(e: any) => (this.alwaysAllowFlow = e.target.checked)}
              >
                Always allow
                ${request.rule_context?.runner_flow?.flow?.name || 'this flow'}
                on
                ${request.rule_context?.runner_flow?.runner?.name || 'this runner'}
                until revoked
              </sl-checkbox>`
            : ''
        }
        <div class="decision-buttons">
          ${
            this.undoable
              ? this.renderUndo()
              : html`<sl-button
                    class="approve"
                    variant="success"
                    @click=${() => this.handleApprove()}
                    ?loading=${this.submitting}
                    ?disabled=${this.submitting}
                  >
                    <sl-icon slot="prefix" name="check-circle"></sl-icon>
                    ${this.approveLabel}
                  </sl-button>
                  ${this.renderEditButton()}
                  <sl-button
                    class="deny"
                    variant="danger"
                    outline
                    @click=${this.handleDeny}
                    ?disabled=${this.submitting}
                  >
                    <sl-icon slot="prefix" name="x-circle"></sl-icon>
                    Deny
                  </sl-button>`
          }
        </div>
        ${
          this.requesterCredentialError
            ? html`<p class="decision-error" role="alert">
                This request was raised from your own session. Someone else, or
                you from another sign-in, has to decide it.
              </p>`
            : nothing
        }
      </div>
    `;
  }

  /** Where the work is now that this page has none left. */
  private renderPostDecision() {
    const waiting = this.waitingNext;
    return html`
      <div class="post-decision">
        <a href=${consoleHref('/console/approvals')}>Back to approvals</a>
        <span class="separator">·</span>
        ${
          waiting.length > 0
            ? html`<a href=${consoleHref(`/console/approval/${waiting[0].id}`)}
                >${formatNextWaitingLabel(
                  waiting.length,
                  this.waitingNextFetched
                )}</a
              >`
            : html`<span class="muted">Nothing else is waiting for you</span>`
        }
      </div>
    `;
  }
}
