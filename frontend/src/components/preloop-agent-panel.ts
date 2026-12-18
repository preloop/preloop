/**
 * The Preloop agent panel and the activity it shares with the session window.
 *
 * One panel stays mounted across navigation in the new frame. It pushes the
 * page at 1440 px and wider, overlays it from 768 px and takes the whole
 * screen below that. Close keeps the thread; End is explicit. Drafts, the
 * follow position and the mode stay in this view's memory only.
 *
 * Every copy of a conversation (this panel in any tab and its session
 * window) reads one owner-checked snapshot from the server and merges it by
 * message, request and receipt id. Only a scoped id and a revision travel
 * between views, as a hint to read again. A pending turn locks Send in every
 * view; when two views race, the server admits one and the other draft stays.
 * Held calls and receipts are rendered from server records only.
 */
import {
  ASK_EVENT,
  ONBOARDING_UNAVAILABLE,
  takePendingAsk,
  takePendingAsks,
  type AskDetail,
  type OnboardingTarget,
} from './agent-ask';
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, property, query, state } from 'lit/decorators.js';

import consoleStyles from '../styles/console-styles.css?inline';
import { getFeatures, getHostedModels, getUserProfile } from '../api';
import { consolePanelMotion } from '../console-transition';
import { serverTranscriptionAllowed } from '../utils/speech-capture';
import { recordRead } from '../views/authed/record-list';
import {
  canAskFromStart,
  matchesTarget,
  readOnboardingThread,
  readOnboardingAccess,
  sendOnboardingTurn,
  validRevision,
} from '../utils/onboarding-conversation';
import { currentConsoleSession } from '../console-session';
import { formatUsd } from '../utils/money';
import {
  SESSION_NARROW_QUERY,
  SessionSync,
  openSessionWindow,
  sessionCaseHref,
} from '../utils/session-window';
import { AgentDictation } from './agent-dictation';
import { confirmDialog } from './confirm-dialog';
import { type AgentChange, auditHref } from './agent-receipt';
import './agent-approval';
import './agent-plan';
import './contribution-confirm';
import './contribution-result';
import type { Proposal } from './contribution-result';
import './access-request-dialog';
import './agent-dictation';
import './agent-receipt';
import {
  checkSuggestion,
  formInProgress,
  requestOpen,
  type AgentSuggestion,
  type OpenOutcome,
} from './agent-suggestion';
import './agent-suggestion';

// ---------------------------------------------------------------------------
// Server shapes

export interface AgentAccess {
  account: string;
  available: boolean;
  reason: string;
  enabled: boolean;
  can_manage: boolean;
  can_models: boolean;
  can_audit: boolean;
  can_sessions?: boolean;
  effective_tools?: string[];
  flow_id?: string;
  model_id?: string;
  model?: string;
  /** Which model pays for a turn: the built-in one or the account's own. */
  model_source?: 'built_in' | 'own' | null;
  hosted?: boolean;
  model_status?: string;
  onboarding_revision?: string | null;
  daily_usd: number | string | null;
  remaining_usd: number | string | null;
}

export interface AgentMessage {
  id: string;
  turn: number;
  input_source: 'typed' | 'voice';
  text: string;
  answer: string;
  status: string;
  /** Untrusted until {@link checkSuggestion} accepts it. */
  suggestion?: unknown;
}

export interface AgentHold {
  request_id: string;
  status: 'held' | 'ready' | 'committed' | 'cancelled' | 'expired' | 'failed';
  expires_at: string;
  audit_ids: string[];
}

export interface AgentEvents {
  conversation_id: string;
  onboarding_revision?: string | null;
  session_id: string;
  state: string;
  notice: string;
  turns: number;
  max_turns: number;
  idle_deadline: string | null;
  pending_turn: boolean;
  messages: AgentMessage[];
  holds: AgentHold[];
  plan?: { id: string; status: string; revision: string } | null;
  review_scope?: string | null;
  can_propose?: boolean;
  contribution_draft?: string | null;
  contribution?: { id: string; status: string; revision: string } | null;
  changes: AgentChange[];
  revision: string;
}

export type InputSource = 'typed' | 'voice';

export { ASK_EVENT, askPreloopAgent, type AskDetail } from './agent-ask';

/** Unsent words kept aside in memory, with the conversation they belong to. */
export interface SetAside {
  text: string;
  source: InputSource;
  conversationId: string;
  onboarding?: OnboardingTarget;
}

/** Admission offered in Find, rechecked before accepting a new draft. */
export interface SetupChoice {
  kind: 'setup';
  target: OnboardingTarget;
  remaining: number;
  daily: number;
}

/** A Find selection is valid only for this open dialog and panel. */
interface FindDraft {
  scope: string;
  account: string;
  text: string;
  setup: SetupChoice | null;
  current: () => boolean;
  accepted: () => void;
  signal: AbortSignal;
}

/** Said when the account allowance is used up or held, beside the limit. */
const LIMIT_APART =
  'Your daily limit is separate from the account allowance above.';

/** At most this many sets of words wait aside; more are refused, not dropped. */
export const SET_ASIDE_LIMIT = 5;

function sameAside(a: SetAside, b: SetAside): boolean {
  return (
    a.text === b.text &&
    a.source === b.source &&
    a.conversationId === b.conversationId &&
    a.onboarding?.modelId === b.onboarding?.modelId &&
    a.onboarding?.flowId === b.onboarding?.flowId &&
    a.onboarding?.revision === b.onboarding?.revision
  );
}

/** A short single-line preview of set-aside words. */
function preview(text: string): string {
  const line = text.trim().replace(/\s+/g, ' ');
  return line.length > 60 ? `${line.slice(0, 59)}…` : line;
}

/** Suggested outcomes fill the draft; the person still reviews and sends. */
export const STARTERS: readonly string[] = [
  'Invite a person to this account',
  'Pause a flow',
  'Show what is waiting for me',
  'Send the weekly report to Microsoft Teams',
];

/** Why the agent cannot answer, in the words the person sees. */
/** What the allowance read may truthfully add; `unknown` says nothing. */
export type AllowanceHint = 'unknown' | 'open' | 'held' | 'spent';

/**
 * Read the account allowance from the hosted catalog for a built-in model.
 * Only a known, verified answer counts; pending holds are told apart from a
 * spent allowance, and anything unclear stays `unknown`. The gateway still
 * decides each request.
 */
export function allowanceHint(
  catalog: {
    models: Array<{
      id: string;
      available: boolean;
      own_alias_shadowing?: boolean;
    }>;
    allowance: {
      remaining_usd: number | null;
      held_usd: number | null;
      coverage: string;
    };
  },
  modelId: string | undefined
): AllowanceHint {
  const { allowance } = catalog;
  const listed = catalog.models.find((m) => m.id === modelId);
  if (
    !listed ||
    !listed.available ||
    listed.own_alias_shadowing === true ||
    allowance.coverage !== 'known' ||
    allowance.remaining_usd === null ||
    !Number.isFinite(Number(allowance.remaining_usd))
  )
    return 'unknown';
  if (Number(allowance.remaining_usd) > 0) return 'open';
  return Number(allowance.held_usd ?? 0) > 0 ? 'held' : 'spent';
}

/**
 * One sentence on who pays for a turn, before anything is sent. The personal
 * daily limit sits in the footer facts beside it. The account allowance is
 * named only when the hosted catalog verified it: a deployment default alone
 * does not prove a metered balance, and prepaid credit may still pay once
 * the allowance is used.
 */
export function payerCopy(
  access: AgentAccess,
  hint: AllowanceHint
): string | null {
  if (access.model_source === 'own')
    return 'Uses the account’s own model, billed by its provider.';
  if (access.model_source !== 'built_in') return null;
  if (hint === 'unknown') return 'Uses the built-in model.';
  const note =
    hint === 'spent'
      ? ' The allowance looks used up; Send may be refused unless prepaid credit covers it.'
      : hint === 'held'
        ? ' Calls in progress are holding the allowance; Send may wait.'
        : '';
  return `Uses the built-in model, paid from the account allowance.${note}`;
}

export function unavailableCopy(access: AgentAccess): {
  title: string;
  body: string;
  action?: { label: string; href: string };
} {
  switch (access.reason) {
    case 'instance_off':
      return {
        title: 'The Preloop agent is not enabled here.',
        body: 'Your installation administrator can enable it.',
      };
    case 'daily_cap':
      return {
        title: 'You’ve reached your daily limit.',
        body: 'It resets at midnight UTC.',
      };
    case 'no_model':
      return {
        title: 'Find or ask',
        body: 'Add a model to describe an outcome in your own words.',
        action: access.can_models
          ? { label: 'Open Models', href: '/console/models' }
          : undefined,
      };
    case 'account_off':
      return {
        title: 'The Preloop agent is off.',
        body: access.can_manage
          ? 'Turn it on in the agent settings with a model and a daily cap.'
          : 'An account admin can turn it on. Find still works.',
        action: access.can_manage
          ? {
              label: 'Agent settings',
              href: '/console/agents/preloop_agent?tab=access',
            }
          : undefined,
      };
    case 'no_access':
    case 'rollout':
      return {
        title: 'Your role cannot start this conversation.',
        body: 'An account admin can review your access.',
      };
    case 'emergency_stop':
      return {
        title: 'Emergency stop is on.',
        body: 'Asks resume when an admin resumes this area.',
      };
    default:
      return {
        title: 'The Preloop agent is unavailable right now.',
        body: 'Find still works. Try again later.',
      };
  }
}

/** Merge a snapshot into what is on screen, keeping ids stable. */
export function mergeEvents(
  current: AgentEvents | null,
  next: AgentEvents
): AgentEvents {
  if (!current || current.conversation_id !== next.conversation_id) return next;
  if (current.revision === next.revision) return current;
  const byId = <T>(items: T[], key: (item: T) => string): T[] => {
    const seen = new Set<string>();
    return items.filter((item) => {
      const id = key(item);
      if (seen.has(id)) return false;
      seen.add(id);
      return true;
    });
  };
  return {
    ...next,
    messages: byId(next.messages, (m) => m.id).sort((a, b) => a.turn - b.turn),
    holds: byId(next.holds, (h) => h.request_id),
    changes: byId(next.changes, (c) => c.audit_id),
  };
}

function last<T>(items: T[] | undefined): T | undefined {
  return items?.length ? items[items.length - 1] : undefined;
}

function eventsPath(conversationId: string): string {
  return (
    '/agent/conversations/' + encodeURIComponent(conversationId) + '/events'
  );
}

// ---------------------------------------------------------------------------
// Shared activity: held cards, receipts and the cross-view hints

/**
 * Held cards and change receipts of one conversation, kept in step with
 * every other view of it. The panel and the hosted Talk window both mount it.
 */
@customElement('preloop-agent-activity')
export class PreloopAgentActivity extends LitElement {
  @property({ attribute: 'conversation-id' }) conversationId = '';
  /** Account id for the hint channel. */
  @property() account = '';
  @property() person = '';
  @property({ type: Boolean, attribute: 'can-audit' }) canAudit = false;
  /** Snapshot supplied by a host that already reads it (the panel). */
  @property({ attribute: false }) events: AgentEvents | null = null;

  @state() private own: AgentEvents | null = null;
  @state() private proposing?: {
    teams: boolean;
    issue?: Proposal;
    resume?: string;
  };
  private origin?: HTMLElement;
  @state() private error = '';

  private sync: SessionSync | null = null;
  private timer: number | null = null;
  private generation = 0;

  static styles = css`
    :host {
      display: block;
    }
    .offer {
      padding-block: var(--sl-spacing-small);
      font-size: var(--console-text-meta);
    }
    .offer a,
    summary {
      display: flex;
      align-items: center;
      color: var(--console-link-color);
      cursor: pointer;
      text-decoration: none;
      min-height: 44px;
    }
    summary {
      display: list-item;
      line-height: 44px;
    }
    .offer sl-button {
      --sl-input-height-small: 44px;
    }
    .offer p {
      margin: 0;
    }
    h3 {
      margin: 12px 0 0;
      font-size: var(--console-text-eyebrow, 12px);
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--console-meta-color);
    }
    .meta {
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
  `;

  private offer(events: AgentEvents): unknown {
    const turn = last(events.messages);
    if (!events.can_propose) return nothing;
    if (events.contribution_draft && (!this.proposing || this.proposing.resume))
      return html`<div class="offer">
        <sl-button
          size="small"
          @click=${(event: Event) => {
            this.origin = event.currentTarget as HTMLElement;
            this.proposing = {
              teams: false,
              resume: events.contribution_draft || undefined,
            };
          }}
          >Resume private draft</sl-button
        >
      </div>`;
    if (
      !turn?.answer ||
      events.pending_turn ||
      events.holds.some((h) => h.status === 'held') ||
      (events.plan &&
        ['preview', 'awaiting', 'applying'].includes(events.plan.status))
    )
      return nothing;
    // The starter has a known product alternative. No model content is
    // parsed for controls, destinations or words to publish.
    const teams =
      events.onboarding_revision == null &&
      /\bteams\b/i.test(turn.text) &&
      /\b(weekly|scheduled)\b/i.test(turn.text) &&
      /\breports?\b/i.test(turn.text);
    const launch = html`<sl-button
      size="small"
      data-testid="agent-propose"
      @click=${(event: Event) => {
        this.origin = event.currentTarget as HTMLElement;
        this.proposing = { teams };
      }}
      >Propose it to Preloop</sl-button
    >`;
    if (teams && !events.contribution)
      return html`<div class="offer">
        <p class="meta">Weekly reports · Slack supported · Teams unavailable</p>
        <a href="/console/reports/delivery">Review delivery reports</a>
        ${launch}
      </div>`;
    return html`<details class="offer">
      <summary>Missing a feature?</summary>
      <p class="meta">
        ${
          events.onboarding_revision
            ? 'Check setup and access first. If a feature is missing, review a separate public issue. A pull request requires your own eligible model.'
            : 'Check your settings and access first. Only propose a feature if Preloop does not support the outcome.'
        }
      </p>
      ${launch}
    </details>`;
  }

  get reviewingContribution(): boolean {
    return !!this.proposing;
  }

  private finishProposal(): void {
    this.proposing = undefined;
    this.changed();
    const origin = this.origin;
    this.origin = undefined;
    void this.updateComplete.then(() => {
      if (origin?.isConnected) origin.focus();
      else
        this.renderRoot
          .querySelector<HTMLElement>('.offer sl-button, summary')
          ?.focus();
    });
  }

  private get hosted(): boolean {
    return this.events === null;
  }

  private get snapshot(): AgentEvents | null {
    return this.events ?? this.own;
  }

  connectedCallback(): void {
    super.connectedCallback();
    // The first update connects once all host attributes have been applied.
    if (this.hasUpdated) this.connect();
  }

  disconnectedCallback(): void {
    this.disconnect();
    super.disconnectedCallback();
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    if (!this.snapshot?.can_propose) this.proposing = undefined;
    if (
      changed.has('conversationId') ||
      changed.has('account') ||
      changed.has('person')
    ) {
      this.disconnect();
      this.own = null;
      this.proposing = undefined;
      this.error = '';
      this.connect();
    }
  }

  private connect(): void {
    if (!this.conversationId || !this.hosted) return;
    if (this.account)
      this.sync = new SessionSync(
        this.account,
        'thread-' + this.conversationId,
        (hint) => {
          if (hint.revision !== this.own?.revision) void this.refresh();
        },
        () => void this.refresh()
      );
    void this.refresh();
  }

  private disconnect(): void {
    this.sync?.close();
    this.sync = null;
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
    this.generation++;
  }

  /** Read the snapshot again (hosted mode only). */
  async refresh(): Promise<void> {
    if (!this.conversationId || !this.hosted) return;
    const generation = ++this.generation;
    if (this.timer !== null) window.clearTimeout(this.timer);
    try {
      const next = await recordRead<AgentEvents>(
        eventsPath(this.conversationId)
      );
      if (generation !== this.generation) return;
      this.own = mergeEvents(this.own, next);
      this.error = '';
    } catch (error) {
      if (generation !== this.generation) return;
      const status = (error as { status?: number }).status;
      if (status === 404 || status === 403 || status === 401) {
        // Not a built-in thread, or access was lost: show nothing.
        this.own = null;
        this.disconnect();
        return;
      }
      this.error = 'Could not load Preloop agent. Retrying.';
    }
    if (this.isConnected && generation === this.generation)
      this.timer = window.setTimeout(
        () => void this.refresh(),
        this.own?.pending_turn ||
          this.own?.holds.some((h) => h.status === 'held')
          ? 2000
          : 10000
      );
  }

  private changed = (): void => {
    this.dispatchEvent(
      new CustomEvent('agent-activity', { bubbles: true, composed: true })
    );
    if (this.hosted) {
      void this.refresh().then(() =>
        this.sync?.post('send', this.own?.revision ?? '')
      );
    }
  };

  render() {
    const events = this.snapshot;
    if (!events)
      return this.error
        ? html`<p class="meta" role="status">${this.error}</p>`
        : nothing;
    const held = events.holds.filter((h) => h.status === 'held');
    const changes = events.changes.filter(
      (change) => !events.plan || change.plan_id !== events.plan.id
    );
    return html`<div
      @agent-decided=${this.changed}
      @agent-changed=${this.changed}
      @review-issue=${(event: CustomEvent<Proposal>) => {
        if (
          events.can_propose &&
          event.detail.conversation_id === events.conversation_id
        ) {
          this.origin = event
            .composedPath()
            .find(
              (node) =>
                node instanceof HTMLElement && node.localName === 'sl-button'
            ) as HTMLElement;
          this.proposing = { teams: false, issue: event.detail };
        }
      }}
    >
      ${
        events.contribution
          ? html`<contribution-result
              request=${events.contribution.id}
              selected=${this.hosted ? new URLSearchParams(location.search).get('contribution') || '' : ''}
              revision=${events.contribution.revision}
              conversation=${events.conversation_id}
            ></contribution-result>`
          : nothing
      }
      ${this.offer(events)}
      ${
        events.can_propose &&
        this.proposing &&
        (events.onboarding_revision == null ||
          validRevision(events.onboarding_revision))
          ? html`<contribution-confirm
              conversation=${events.conversation_id}
              .onboardingRevision=${events.onboarding_revision ?? undefined}
              ?teams=${this.proposing.teams}
              .issue=${this.proposing.issue}
              resume=${this.proposing.resume || ''}
              @contribution-close=${this.finishProposal}
            ></contribution-confirm>`
          : nothing
      }
      ${repeat(
        events.plan ? [events.plan] : [],
        (plan) =>
          [
            events.conversation_id,
            plan.id,
            plan.revision,
            events.review_scope,
          ].join('/'),
        (plan) =>
          html`<agent-plan
            plan-id=${plan.id}
            conversation-id=${events.conversation_id}
            .changes=${events.changes}
            ?can-audit=${this.canAudit}
          ></agent-plan>`
      )}
      ${repeat(
        held,
        (hold) =>
          [events.conversation_id, hold.request_id, events.review_scope].join(
            '/'
          ),
        (hold) =>
          html`<agent-approval
            request-id=${hold.request_id}
            conversation-id=${events.conversation_id}
          ></agent-approval>`
      )}
      ${
        changes.length
          ? html`<h3>Changes</h3>
              ${repeat(
                changes,
                (change) => change.audit_id,
                (change) =>
                  html`<agent-receipt
                    conversation-id=${events.conversation_id}
                    .change=${change}
                    ?can-audit=${this.canAudit}
                  ></agent-receipt>`
              )}`
          : nothing
      }
      ${
        this.error
          ? html`<p class="meta" role="status">${this.error}</p>`
          : nothing
      }
    </div>`;
  }
}

// ---------------------------------------------------------------------------
// The panel

export type PanelLayout = 'push' | 'overlay' | 'full';

export const PUSH_QUERY = '(min-width: 1440px)';
export const PANEL_WIDTH = 420;

export function panelLayout(): PanelLayout {
  if (matchMedia(SESSION_NARROW_QUERY).matches) return 'full';
  return matchMedia(PUSH_QUERY).matches ? 'push' : 'overlay';
}

@customElement('preloop-agent-panel')
export class PreloopAgentPanel extends LitElement {
  /** Account and identity; a change clears the thread and the draft. */
  @property() scope = '';
  /** Account id, for window names and hints. */
  @property() account = '';

  @state() open = false;
  @state() private onboarding?: OnboardingTarget;
  private forgetScope?: () => void;
  @state() private requestingAccess = false;
  @state() access: AgentAccess | null = null;
  @state() private allowance: AllowanceHint = 'unknown';
  /** Only the latest allowance read may set the hint, success or failure. */
  private allowanceRead = 0;
  @state() loadError = '';
  private retryAccess = false;
  @state() events: AgentEvents | null = null;
  @state() conversationId = '';
  @state() draft = '';
  @state() private revising = '';
  @state() source: InputSource = 'typed';
  @state() sending = false;
  @state() notice = '';
  @state() layout: PanelLayout = 'overlay';
  @state() private person = '';
  @state() private following = true;
  @state() private offline = !navigator.onLine;
  /**
   * Unsent words set aside when Find or Start began a new conversation,
   * newest first, each with the conversation it was written in. Held in
   * memory for this account and identity only; never stored or sent.
   */
  @state() setAside: SetAside[] = [];
  /** Both the popup and a tab were blocked: offer the ordinary link. */
  @state() private windowBlocked = false;
  /** Suggestions being checked or already opened in this view, by id. */
  @state() private suggestions: Record<string, 'checking' | 'opened'> = {};

  @query('textarea') private input?: HTMLTextAreaElement;
  @query('agent-dictation') private dictation?: AgentDictation;
  @query('.transcript') private transcript?: HTMLElement;

  /** Stable per draft, so a retried Send is the same request. */
  private requestId = '';
  private requestText = '';
  private sync: SessionSync | null = null;
  private timer: number | null = null;
  private generation = 0;
  private findAttempt = 0;
  private returnFocus: HTMLElement | null = null;
  private media: MediaQueryList[] = [];

  static styles = [
    unsafeCSS(consoleStyles),
    consolePanelMotion,
    css`
      :host {
        display: contents;
      }
      aside {
        position: fixed;
        top: 0;
        right: 0;
        bottom: 0;
        z-index: 40;
        width: ${PANEL_WIDTH}px;
        max-width: 100vw;
        display: flex;
        flex-direction: column;
        background: var(--console-surface);
        border-left: 1px solid var(--console-hairline);
        color: var(--console-body-color, inherit);
        font-size: var(--console-text-body);
        line-height: 1.45;
        transform: none;
      }
      aside[data-layout='overlay'] {
        box-shadow: var(--console-raised-shadow);
      }
      aside[data-layout='full'] {
        width: 100vw;
        border-left: 0;
      }
      @starting-style {
        aside:not([hidden]) {
          transform: translateX(100%);
        }
      }
      aside[hidden] {
        display: none;
      }
      header {
        display: flex;
        align-items: flex-start;
        gap: 10px;
        padding: 14px 16px;
        border-bottom: 1px solid var(--console-hairline);
      }
      header .who {
        flex: 1;
        min-width: 0;
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
      }
      .meta {
        margin: 2px 0 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        overflow-wrap: anywhere;
      }
      .aside p {
        margin: 0;
      }
      .aside ul {
        margin: 4px 0 0;
        padding: 0;
        list-style: none;
      }
      .aside li {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 4px 10px;
        padding: 4px 0;
        border-top: 1px solid var(--console-hairline);
      }
      .aside-text {
        flex: 1 1 12rem;
        min-width: 0;
        color: var(--console-body-color, inherit);
      }
      .aside-where {
        color: var(--console-meta-color);
      }
      @media (pointer: coarse) {
        .aside .link {
          min-height: 44px;
        }
      }
      a,
      .link {
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        cursor: pointer;
        text-decoration: none;
      }
      .icon {
        min-width: 32px;
        min-height: 32px;
        background: none;
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        color: inherit;
        cursor: pointer;
      }
      .transcript {
        flex: 1;
        overflow-y: auto;
        padding: 12px 16px;
        overscroll-behavior: contain;
        scroll-padding-bottom: 5rem;
      }
      .transcript:has(preloop-agent-activity) {
        padding-bottom: 0;
      }
      .starter {
        display: block;
        width: 100%;
        text-align: left;
        margin: 8px 0 0;
        padding: 10px 12px;
        background: var(--console-page);
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        color: inherit;
        font: inherit;
        cursor: pointer;
      }
      .starter:hover {
        background: var(--console-hover-tint);
      }
      .turn {
        padding: 10px 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      .eyebrow {
        font-size: var(--console-text-eyebrow, 12px);
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: var(--console-meta-color);
      }
      .words,
      .answer {
        margin: 4px 0 0;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      .pending {
        color: var(--console-meta-color);
      }
      .jump {
        margin-inline-start: auto;
        white-space: nowrap;
      }
      [data-testid='agent-footer'] {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      [data-testid='agent-ask-access'] {
        margin-block: var(--sl-spacing-medium);
      }
      header a,
      button.icon {
        display: inline-flex;
        align-items: center;
        justify-content: center;
      }
      footer {
        padding: 12px 16px;
        border-top: 1px solid var(--console-hairline);
        /* Set-aside words can make the footer taller than a short screen
           (a phone with the keyboard open); scroll it instead of clipping
           the list and Send. */
        min-height: 0;
        overflow-y: auto;
      }
      textarea {
        box-sizing: border-box;
        width: 100%;
        min-height: 64px;
        resize: vertical;
        font: inherit;
        color: inherit;
        background: var(--console-page);
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        padding: 8px 10px;
      }
      .row {
        display: flex;
        align-items: center;
        gap: 10px;
        margin-top: 8px;
      }
      .row .grow {
        flex: 1;
      }
      footer.review textarea,
      footer.review .icon,
      footer.review [data-testid='agent-send'],
      footer.review [data-testid='agent-dry-run'] {
        display: none;
      }
      footer.review .row {
        margin-top: 0;
      }
      .skeleton {
        height: 14px;
        margin: 10px 0;
        border-radius: 4px;
        background: var(--console-hover-tint);
      }
      .notice {
        margin: 8px 0 0;
        font-size: var(--console-text-meta);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        .icon,
        .link,
        header a,
        .starter,
        .row a {
          min-height: 44px;
          min-width: 44px;
        }
        .row a {
          display: inline-flex;
          align-items: center;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener(ASK_EVENT, this.onAsk as EventListener);
    window.addEventListener('online', this.onOnline);
    window.addEventListener('offline', this.onOnline);
    this.media = [matchMedia(SESSION_NARROW_QUERY), matchMedia(PUSH_QUERY)];
    for (const media of this.media)
      media.addEventListener('change', this.onLayout);
    window.addEventListener('resize', this.onLayout);
    this.layout = panelLayout();
    // An Ask made while this module was still loading opens the panel now.
    for (const waiting of takePendingAsks(this.scope)) this.handleAsk(waiting);
  }

  disconnectedCallback(): void {
    window.removeEventListener(ASK_EVENT, this.onAsk as EventListener);
    window.removeEventListener('online', this.onOnline);
    window.removeEventListener('offline', this.onOnline);
    for (const media of this.media)
      media.removeEventListener('change', this.onLayout);
    window.removeEventListener('resize', this.onLayout);
    this.findAttempt++;
    if (this.onboarding) this.reset();
    this.forgetScope?.();
    this.stopFollowing();
    this.setPush(false);
    super.disconnectedCallback();
  }

  protected updated(changed: PropertyValues<this>): void {
    // A new account or person never sees the previous thread or draft.
    if (changed.has('scope') && changed.get('scope') !== undefined)
      this.reset();
    if (changed.has('open') || changed.has('layout'))
      this.setPush(this.open && this.layout === 'push');
  }

  private onLayout = (): void => {
    this.layout = panelLayout();
  };

  private onOnline = (): void => {
    this.offline = !navigator.onLine;
    if (!this.offline) void this.refresh();
  };

  private onAsk = (event: CustomEvent<AskDetail>): void => {
    // Handled here, so a panel mounted later does not replay it.
    takePendingAsk(this.scope);
    const detail = event.detail ?? {};
    if (detail.scope !== undefined && detail.scope !== this.scope) return;
    this.handleAsk(detail);
  };

  private handleAsk(detail: AskDetail): void {
    if (
      detail.onboarding &&
      (!detail.fresh ||
        detail.scope !== this.scope ||
        !canAskFromStart(this.scope) ||
        (detail.isCurrent && !detail.isCurrent()))
    )
      return;
    if (detail.fresh) {
      if (
        !this.startFresh(detail.text ?? '', detail.source, detail.onboarding) &&
        detail.onboarding
      ) {
        window.dispatchEvent(
          new CustomEvent('show-toast', {
            detail: { message: this.notice, variant: 'warning' },
          })
        );
        return;
      }
    } else if (
      detail.text &&
      (!this.draft.trim() || this.draft === detail.text)
    )
      this.setDraft(detail.text, detail.source ?? 'typed');
    void this.show();
  }

  /**
   * Find keeps the words until this exact panel accepts them. A late check
   * cannot reopen a closed panel, displace another Ask or queue a replay.
   */
  async reviewFindDraft({
    scope,
    account,
    text,
    setup,
    current,
    accepted,
    signal,
  }: FindDraft): Promise<'changed' | 'busy' | 'full' | 'opened'> {
    const generation = this.generation;
    const attempt = ++this.findAttempt;
    const session = currentConsoleSession();
    const ready = () =>
      session?.enabled &&
      session.cache === currentConsoleSession()?.cache &&
      session.cache.scope.account === account &&
      this.isConnected &&
      this.scope === scope &&
      this.account === account &&
      this.findAttempt === attempt &&
      generation === this.generation &&
      !this.sending &&
      !signal.aborted &&
      current();
    if (!ready()) return 'busy';
    const access = setup ? await readOnboardingAccess(scope, signal) : null;
    if (!ready()) return 'busy';
    if (
      setup &&
      (!setup.target.modelId ||
        setup.target.conversationId ||
        !matchesTarget(access, setup.target) ||
        Number(access.remaining_usd) !== setup.remaining ||
        Number(access.daily_usd) !== setup.daily)
    )
      return 'changed';
    if (!this.startFresh(text, 'typed', setup?.target)) return 'full';
    accepted();
    void this.showPanel(access);
    return 'opened';
  }

  /**
   * A new conversation for words from Find or Start. The open thread keeps
   * running and stays under Sessions; its unsent words are set aside with
   * it, so they can be put back. When the set-aside list is full nothing is
   * replaced: the new words are refused with a notice instead.
   */
  private startFresh(
    text: string,
    source: InputSource = 'typed',
    target?: OnboardingTarget
  ): boolean {
    if (!this.keepAside(text, target)) return false;
    this.switchTarget(target);
    this.dictation?.cancel();
    this.generation++;
    this.sending = false;
    this.revising = '';
    this.requestId = this.requestText = '';
    this.newConversation();
    this.conversationId = target?.conversationId ?? '';
    this.setDraft(text, source);
    return true;
  }

  /** An ordinary Ask and a reviewed Start draft must never inherit each other's transport. */
  private switchTarget(target?: OnboardingTarget): void {
    if (!this.onboarding && !target) return;
    this.access = null;
    this.loadError = '';
    this.requestingAccess = false;
    this.allowance = 'unknown';
    this.onboarding = target;
    if (target && !this.forgetScope)
      this.forgetScope = currentConsoleSession()?.cache.onDispose(() =>
        this.reset()
      );
  }

  /**
   * Set the current unsent words aside before they are replaced.
   *
   * @param incoming The words about to take the field.
   * @returns False when the list is full and the field must stay as it is.
   */
  private keepAside(incoming: string, target?: OnboardingTarget): boolean {
    const text = this.draft.trim();
    if (
      !text ||
      (this.draft === incoming &&
        !this.conversationId &&
        this.source === 'typed' &&
        !this.onboarding &&
        !target)
    )
      return true;
    const entry: SetAside = {
      text: this.draft,
      source: this.source,
      conversationId: this.conversationId,
      ...(this.onboarding && { onboarding: this.onboarding }),
    };
    if (this.setAside.some((e) => sameAside(e, entry))) return true;
    if (this.setAside.length >= SET_ASIDE_LIMIT) {
      this.notice = `${SET_ASIDE_LIMIT} earlier drafts are already set aside. Put one back or discard one, then ask again. Your new words were not added.`;
      return false;
    }
    this.setAside = [entry, ...this.setAside];
    return true;
  }

  /**
   * Put set-aside words back, with the conversation they belong to. The
   * words in the field are set aside in turn, so this can be undone.
   */
  private putBack(entry: SetAside): void {
    const rest = this.setAside.filter((e) => e !== entry);
    const current: SetAside = {
      text: this.draft,
      source: this.source,
      conversationId: this.conversationId,
      ...(this.onboarding && { onboarding: this.onboarding }),
    };
    this.setAside =
      current.text.trim() && !rest.some((e) => sameAside(e, current))
        ? [current, ...rest]
        : rest;
    this.notice = '';
    if (
      entry.conversationId !== this.conversationId ||
      entry.onboarding !== this.onboarding
    ) {
      const reload = !!(this.onboarding || entry.onboarding);
      this.switchTarget(entry.onboarding);
      this.dictation?.cancel();
      this.generation++;
      this.sending = false;
      this.revising = '';
      this.requestId = this.requestText = '';
      this.stopFollowing();
      this.events = null;
      this.conversationId = entry.conversationId;
      if (reload) void this.loadAccess();
      if (!this.onboarding) this.follow();
    }
    this.setDraft(entry.text, entry.source);
    void this.updateComplete.then(() => this.input?.focus());
  }

  /** Discard one set of set-aside words, deliberately. */
  private discardAside(entry: SetAside): void {
    this.setAside = this.setAside.filter((e) => e !== entry);
    this.notice = '';
    void this.updateComplete.then(() =>
      (
        this.renderRoot.querySelector<HTMLElement>(
          '[data-testid="agent-set-aside"] button'
        ) ?? this.input
      )?.focus()
    );
  }

  /** Open the panel, read access (cached first) and focus the field. */
  show(): Promise<void> {
    return this.showPanel(null);
  }

  private async showPanel(verified: AgentAccess | null): Promise<void> {
    this.findAttempt++;
    if (!this.open) {
      this.returnFocus = document.activeElement as HTMLElement | null;
      if (this.onboarding)
        while (this.returnFocus?.shadowRoot?.activeElement)
          this.returnFocus = this.returnFocus.shadowRoot
            .activeElement as HTMLElement;
      this.open = true;
    }
    void this.loadAccess(verified);
    if (this.conversationId && !this.onboarding) this.follow();
    await this.updateComplete;
    (
      this.input ?? this.renderRoot.querySelector<HTMLElement>('.icon')
    )?.focus();
  }

  /** Close keeps the thread and the draft. */
  close(): void {
    this.findAttempt++;
    if (this.onboarding) {
      this.generation++;
      this.sending = false;
      this.dictation?.cancel();
    }
    this.open = this.requestingAccess = false;
    this.stopFollowing();
    this.returnFocus?.focus?.();
    this.returnFocus = null;
  }

  private reset(): void {
    this.forgetScope?.();
    this.forgetScope = undefined;
    this.onboarding = undefined;
    this.sending = false;
    this.dictation?.cancel();
    this.revising = '';
    this.stopFollowing();
    this.generation++;
    this.access = null;
    this.events = null;
    this.conversationId = '';
    this.draft = this.requestId = this.requestText = '';
    this.setAside = [];
    this.suggestions = {};
    this.source = 'typed';
    this.notice = this.loadError = '';
    this.open = this.requestingAccess = false;
    this.person = '';
  }

  private setPush(on: boolean): void {
    document.documentElement.style.setProperty(
      '--console-agent-push',
      on ? PANEL_WIDTH + 'px' : '0px'
    );
  }

  private async loadAccess(verified: AgentAccess | null = null): Promise<void> {
    const generation = this.generation;
    try {
      const target = this.onboarding;
      const [access, profile] = await Promise.all([
        target
          ? (verified ?? readOnboardingAccess(this.scope))
          : recordRead<AgentAccess>('/agent/eligibility'),
        this.person
          ? Promise.resolve(null)
          : getUserProfile().catch(() => null),
      ]);
      if (generation !== this.generation) return;
      if (target?.conversationId && matchesTarget(access, target)) {
        await readOnboardingThread(
          target,
          () => generation === this.generation && canAskFromStart(this.scope)
        );
        if (generation !== this.generation) return;
      }
      if (
        !access ||
        (target &&
          (!canAskFromStart(this.scope) || !matchesTarget(access, target)))
      )
        throw new Error();
      if (
        ['instance_off', 'no_access', 'rollout', 'old_console'].includes(
          access.reason
        )
      ) {
        this.events = null;
        this.conversationId = '';
        this.stopFollowing();
      }
      this.access = access;
      this.loadError = '';
      if (target && this.conversationId) this.follow();
      void this.loadAllowance(access, generation);
      if (profile)
        this.person =
          (profile as { full_name?: string; username?: string }).full_name ||
          (profile as { username?: string }).username ||
          '';
      await this.updateComplete;
      if (
        this.shadowRoot?.activeElement?.matches('.icon') ||
        (target && this.open && !this.shadowRoot?.activeElement)
      ) {
        (
          this.input ??
          this.renderRoot.querySelector<HTMLElement>(
            '[data-testid=agent-ask-access]'
          )
        )?.focus();
      }
    } catch (error) {
      if (generation !== this.generation) return;
      const status = (error as { status?: number }).status;
      if (this.onboarding) {
        this.withdrawOnboarding();
        return;
      }
      if ([401, 403, 404].includes(status ?? 0)) {
        this.access = this.events = null;
        this.conversationId = '';
        this.stopFollowing();
        this.requestingAccess = false;
      }
      this.retryAccess =
        !status || status === 408 || status === 429 || status >= 500;
      this.loadError =
        status === 403
          ? 'Your role cannot start this conversation.'
          : 'Could not load Preloop agent.';
    }
  }

  private withdrawOnboarding(): void {
    this.generation++;
    this.sending = false;
    this.stopFollowing();
    this.dictation?.cancel();
    this.access = this.events = null;
    this.retryAccess = true;
    this.loadError =
      'Could not verify this built-in chat. Your draft is kept. Retry or return to Start.';
    window.dispatchEvent(
      new CustomEvent(ONBOARDING_UNAVAILABLE, { detail: this.scope })
    );
  }

  /**
   * On panel entry only, and only where the person may see models, the
   * deployment offers hosted models and the turn uses the built-in one.
   * A failure says nothing rather than guessing.
   */
  private async loadAllowance(
    access: AgentAccess,
    generation: number
  ): Promise<void> {
    const read = ++this.allowanceRead;
    this.allowance = 'unknown';
    if (
      !access.available ||
      access.model_source !== 'built_in' ||
      !access.can_models
    )
      return;
    try {
      const latest = (): boolean =>
        read === this.allowanceRead &&
        generation === this.generation &&
        this.access === access;
      if ((await getFeatures()).features.hosted_models !== true) return;
      if (!latest() || !this.open) return;
      const catalog = await getHostedModels();
      if (latest()) this.allowance = allowanceHint(catalog, access.model_id);
    } catch {
      // A failed read says nothing, and a stale one never clears a newer
      // answer: the hint was reset to unknown when this read began.
    }
  }

  // --- following one conversation -----------------------------------------

  private follow(refresh = true): void {
    if (!this.conversationId) return;
    if (!this.sync && this.account)
      this.sync = new SessionSync(
        this.account,
        'thread-' + this.conversationId,
        (hint) => {
          if (hint.revision !== this.events?.revision) void this.refresh();
        },
        () => void this.refresh()
      );
    if (refresh) void this.refresh();
  }

  private stopFollowing(): void {
    this.sync?.close();
    this.sync = null;
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
  }

  /** Read the snapshot; on a gap or reconnect this is the whole catch-up. */
  async refresh(): Promise<void> {
    const id = this.conversationId;
    if (
      !id ||
      (this.onboarding &&
        (!this.open || !this.access || !canAskFromStart(this.scope)))
    )
      return;
    const generation = this.generation;
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
    try {
      const next = await recordRead<AgentEvents>(eventsPath(id));
      if (generation !== this.generation || id !== this.conversationId) return;
      if (
        this.onboarding &&
        (next.conversation_id !== id ||
          next.onboarding_revision !== this.onboarding.revision ||
          !canAskFromStart(this.scope))
      ) {
        this.withdrawOnboarding();
        return;
      }
      const answered =
        this.onboarding &&
        !next.pending_turn &&
        // History already has a fresh entry read. Its first snapshot is
        // not a new answer and must not invalidate that allowance lookup.
        (this.events
          ? this.events.pending_turn || this.events.turns !== next.turns
          : this.sending);
      const grew =
        next.contribution?.id !== this.events?.contribution?.id ||
        (next.messages.length ?? 0) !== (this.events?.messages.length ?? 0) ||
        last(next.messages)?.answer !== last(this.events?.messages)?.answer;
      this.events = mergeEvents(this.events, next);
      if (grew && this.following) void this.scrollToEnd();
      if (answered) {
        // The last turn may have reduced the amount shown for the next one.
        const access = await readOnboardingAccess(this.scope);
        if (generation !== this.generation || !this.onboarding) return;
        if (!matchesTarget(access, this.onboarding))
          return this.withdrawOnboarding();
        this.access = access;
        void this.loadAllowance(access, generation);
      }
    } catch (error) {
      if (generation !== this.generation) return;
      const status = (error as { status?: number }).status;
      if (status === 404 || status === 403 || status === 401) {
        // Access lost or thread gone: clear it, keep the draft.
        this.events = null;
        if (this.onboarding) return this.withdrawOnboarding();
        this.conversationId = '';
        this.stopFollowing();
        this.notice = 'This conversation is no longer available.';
        return;
      }
    }
    if (this.open && generation === this.generation)
      this.timer = window.setTimeout(
        () => void this.refresh(),
        this.events?.pending_turn ? 1500 : 8000
      );
  }

  private async scrollToEnd(): Promise<void> {
    await this.updateComplete;
    const box = this.transcript;
    if (box) box.scrollTop = box.scrollHeight;
  }

  private onScroll = (): void => {
    const box = this.transcript;
    if (!box) return;
    this.following = box.scrollHeight - box.scrollTop - box.clientHeight < 24;
  };

  // --- suggested pages and drafts --------------------------------------------

  /**
   * Open a suggested page or draft after a deliberate press. The snapshot is
   * read again first: the same suggestion must still be the latest one for
   * this person's current access. An open form is never replaced, and the
   * shell checks the route and the form's permission once more.
   */
  private async openSuggestion(suggestion: AgentSuggestion): Promise<void> {
    const id = suggestion.id;
    const conversation = this.conversationId;
    const generation = this.generation;
    const scope = this.scope;
    if (this.suggestions[id] || !conversation) return;
    const target = this.onboarding;
    const origin = location.href;
    this.suggestions = { ...this.suggestions, [id]: 'checking' };
    this.notice = '';
    let outcome: OpenOutcome | 'changed' = 'failed';
    try {
      if (
        target &&
        (!matchesTarget(await readOnboardingAccess(scope), target) ||
          generation !== this.generation ||
          origin !== location.href)
      )
        throw new Error();
      const fresh = await recordRead<AgentEvents>(eventsPath(conversation));
      if (
        generation !== this.generation ||
        conversation !== this.conversationId ||
        scope !== this.scope
      )
        return;
      if (
        target &&
        (!canAskFromStart(scope) ||
          fresh.conversation_id !== conversation ||
          fresh.onboarding_revision !== target.revision ||
          origin !== location.href)
      )
        throw new Error();
      this.events = mergeEvents(this.events, fresh);
      const current = checkSuggestion(last(fresh.messages)?.suggestion);
      if (
        !current ||
        current.id !== id ||
        current.revision !== suggestion.revision
      )
        outcome = 'changed';
      else if (formInProgress()) outcome = 'busy';
      else outcome = await requestOpen(current, scope);
    } catch {
      outcome = 'failed';
    }
    if (generation !== this.generation || scope !== this.scope) return;
    const next = { ...this.suggestions };
    if (outcome === 'opened') next[id] = 'opened';
    else delete next[id];
    this.suggestions = next;
    this.notice = {
      opened: '',
      changed: 'This suggestion changed. Ask again.',
      busy: 'Finish or close the open form first. Your entries stay.',
      denied: 'You cannot open this here. Ask an admin about access.',
      failed: 'Could not open this. Try again.',
    }[outcome];
    // Show the opened page or form; the push layout keeps both in view.
    if (outcome === 'opened' && this.layout !== 'push') {
      this.returnFocus = null;
      this.close();
    }
  }

  // --- composing and sending -------------------------------------------------

  private setDraft(text: string, source: InputSource): void {
    this.draft = text;
    this.source = source;
  }

  private get blocked(): string {
    const events = this.events;
    if (this.offline) return 'You are offline. Your draft stays here.';
    if (events?.pending_turn || this.sending) return 'Wait for this reply.';
    if (this.onboarding && this.conversationId && !events)
      return 'Checking this conversation…';
    if (events && events.turns >= events.max_turns)
      return 'This conversation reached its limit. Start a new conversation.';
    if (events && (events.state === 'ended' || events.state === 'failed'))
      return 'This conversation has ended. Start a new conversation.';
    return '';
  }

  async send(dryRun = false): Promise<void> {
    const draft = this.draft.trim();
    const text =
      dryRun && draft && !/^dry run:/i.test(draft)
        ? 'Dry run: ' + draft
        : draft;
    const access = this.access;
    if (!text || !access?.available || this.blocked) return;
    const target = this.onboarding;
    if (
      target &&
      (dryRun ||
        !this.open ||
        !canAskFromStart(this.scope) ||
        !matchesTarget(access, target) ||
        (target.conversationId ?? '') !== this.conversationId)
    )
      return;
    if (text !== this.requestText || !this.requestId) {
      this.requestId = crypto.randomUUID();
      this.requestText = text;
    }
    const generation = this.generation;
    this.sending = true;
    this.notice = '';
    const body = {
      message: text,
      request_id: this.requestId,
      input_source: this.source,
    };
    try {
      if (target) {
        const scope = this.scope;
        const origin = location.href;
        const current = () =>
          generation === this.generation &&
          this.open &&
          this.isConnected &&
          this.scope === scope &&
          canAskFromStart(scope) &&
          this.onboarding === target &&
          this.access === access &&
          location.href === origin &&
          this.draft.trim() === draft &&
          this.source === body.input_source;
        const thread = await sendOnboardingTurn(
          scope,
          target,
          access,
          body,
          current
        );
        if (!current()) return;
        this.conversationId = thread.id;
        this.onboarding = { ...target, conversationId: thread.id };
      } else if (!this.conversationId) {
        if (!access.flow_id) throw Object.assign(Error(), { status: 409 });
        const started = await recordRead<{ id: string }>(
          '/flows/' + encodeURIComponent(access.flow_id) + '/conversations',
          undefined,
          { ...body, origin: 'console' }
        );
        if (generation !== this.generation) return;
        this.conversationId = started.id;
      } else {
        await recordRead(
          '/flow-conversations/' +
            encodeURIComponent(this.conversationId) +
            '/messages',
          undefined,
          body
        );
        if (generation !== this.generation) return;
      }
      this.draft = this.requestId = this.requestText = '';
      this.source = 'typed';
      this.following = true;
      this.follow(!target);
      await this.refresh();
      this.sync?.post('send', this.events?.revision ?? '');
    } catch (error) {
      if (generation !== this.generation) return;
      // A refused or raced draft stays, word for word.
      const status = (error as { status?: number }).status;
      const message = error instanceof Error ? error.message : '';
      this.notice =
        status === 402
          ? 'The built-in model allowance and any prepaid credit cannot cover this turn. Your words are kept.'
          : status === 429
            ? 'Send is held for now, by calls in progress or a rate limit. Your words are kept; try again shortly.'
            : status === 403
              ? message || 'Your role does not allow this.'
              : status === 409
                ? message || 'Wait for this reply.'
                : status === 422
                  ? message || 'Review your request.'
                  : status === 410
                    ? message || 'This conversation can no longer continue.'
                    : 'Could not verify yet. Check again.';
      if (target && status !== 402 && status !== 429) {
        this.notice =
          'Could not verify this turn. Your words are kept. Check the conversation before retrying.';
        if (status && [401, 403, 404, 409, 422].includes(status)) {
          this.access = null;
          void this.loadAccess();
        }
      } else if (status === 403) void this.loadAccess();
      if (status === 409) void this.refresh();
    } finally {
      if (generation === this.generation) this.sending = false;
    }
  }

  /** End is explicit and confirmed; the record stays under Sessions. */
  async end(): Promise<void> {
    const id = this.conversationId;
    if (!id || this.sending) return;
    const ok = await confirmDialog({
      title: 'End conversation?',
      message: 'You will need a new conversation to ask again.',
      detail: 'Pending changes are cancelled. The record stays under Sessions.',
      confirmLabel: 'End conversation',
      variant: 'danger',
    });
    if (!ok || id !== this.conversationId) return;
    try {
      await recordRead(
        '/flow-conversations/' + encodeURIComponent(id) + '/end',
        undefined,
        {}
      );
      await this.refresh();
      this.sync?.post('release', this.events?.revision ?? '');
    } catch (error) {
      this.notice =
        error instanceof Error && error.message
          ? error.message
          : 'Could not verify yet. Check again.';
    }
  }

  private newConversation(): void {
    this.stopFollowing();
    this.events = null;
    this.conversationId = '';
    this.notice = '';
    void this.updateComplete.then(() => this.input?.focus());
  }

  private onKeydown = (event: KeyboardEvent): void => {
    if (
      !this.onboarding &&
      event.key === 'Enter' &&
      !event.shiftKey &&
      !event.isComposing
    ) {
      event.preventDefault();
      void this.send();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      this.close();
    }
  };

  /**
   * The opt-in server path needs the permission the transcription endpoint
   * checks; whether the account has a speech model is learnt on first use.
   */
  private get serverTranscription(): boolean {
    return serverTranscriptionAllowed();
  }

  private async dictate(): Promise<void> {
    if (
      this.onboarding &&
      (!this.open || !canAskFromStart(this.scope) || this.sending)
    )
      return;
    const generation = this.generation;
    const words = await this.dictation?.open();
    // A new conversation from Find or Start began meanwhile: late words
    // belong to the earlier draft, never to the new one.
    if (generation !== this.generation) return;
    if (words && (!this.onboarding || canAskFromStart(this.scope))) {
      const draft = this.draft.trim();
      this.setDraft(draft ? `${draft} ${words}` : words, 'voice');
    }
    await this.updateComplete;
    this.input?.focus();
  }

  private openWindow = (event: MouseEvent): void => {
    if (!this.conversationId || !this.account) return;
    const outcome = openSessionWindow(
      event,
      this.account,
      'thread-' + this.conversationId
    );
    if (outcome === 'link') {
      // Popups and tabs are blocked: show the ordinary session link instead.
      event.preventDefault();
      this.windowBlocked = true;
    }
  };

  // --- rendering ---------------------------------------------------------------

  private renderHeader(): unknown {
    const access = this.access;
    const id = 'thread-' + this.conversationId;
    // On a phone the session opens full screen in place, never in a popup.
    const windowLink = !this.conversationId
      ? nothing
      : this.layout === 'full' || this.windowBlocked
        ? html`<a href=${sessionCaseHref(id)} data-testid="agent-open-live"
            >Open Live</a
          >`
        : html`<a
            href=${sessionCaseHref(id, { popup: true })}
            data-testid="agent-open-window"
            @click=${this.openWindow}
            >Open in window</a
          >`;
    return html`<header>
      <div class="who">
        <h2 id="agent-panel-title">Preloop agent</h2>
        <p class="meta">
          ${access?.account ? `${access.account} · ` : ''}Acts as
          ${this.person || 'you'}, within your access.
        </p>
      </div>
      ${windowLink}
      <button
        class="icon"
        type="button"
        aria-label="Close"
        data-testid="agent-close"
        @click=${() => this.close()}
      >
        ×
      </button>
    </header>`;
  }

  private renderUnavailable(access: AgentAccess): unknown {
    const copy = unavailableCopy(access);
    return html`<div class="transcript" data-testid="agent-unavailable">
      <p><b>${copy.title}</b></p>
      <p class="meta">${copy.body}</p>
      ${
        copy.action
          ? html`<p><a href=${copy.action.href}>${copy.action.label}</a></p>`
          : nothing
      }
      ${
        ['no_access', 'rollout'].includes(access.reason)
          ? html`
              <sl-button
                size="small"
                variant="primary"
                data-testid="agent-ask-access"
                @click=${() => (this.requestingAccess = true)}
                >Ask for access</sl-button
              >
            `
          : nothing
      }
      <p class="meta">
        Use Find or ask to open pages and supported actions directly.
      </p>
    </div>`;
  }

  private renderTranscript(): unknown {
    const events = this.events;
    if (!events && this.conversationId)
      return html`<div class="transcript" aria-busy="true">
        <div class="skeleton" style="width:60%"></div>
        <div class="skeleton" style="width:85%"></div>
      </div>`;
    if (!events)
      return html`<div class="transcript" data-testid="agent-empty">
        <p class="meta">
          ${
            this.onboarding
              ? 'Ask about setup, then follow up here. You choose which steps to take.'
              : 'Describe the change you want. Review held calls here before anything changes.'
          }
        </p>
        ${(this.onboarding
          ? this.draft.trim()
            ? []
            : [
                'How do I set up code review?',
                'Where should I start with approvals?',
              ]
          : STARTERS
        ).map(
          (text) =>
            html`<button
              class="starter"
              type="button"
              @click=${() => {
                if (this.onboarding && (this.sending || this.draft.trim()))
                  return;
                this.setDraft(text, 'typed');
                this.input?.focus();
              }}
            >
              ${text}
            </button>`
        )}
      </div>`;
    return html`<div
      class="transcript"
      role="log"
      aria-live="polite"
      aria-relevant="additions"
      @scroll=${this.onScroll}
    >
      ${events.messages.map(
        (message) =>
          html`<div class="turn" data-turn=${message.turn}>
            <div class="eyebrow">
              You${message.input_source === 'voice' ? ' · dictated' : ''}
            </div>
            <p class="words" .textContent=${message.text}></p>
            ${
              message.answer
                ? html`<p
                    class="answer"
                    data-testid="agent-answer"
                    .textContent=${message.answer}
                  ></p>`
                : message.status === 'pending'
                  ? html`<p class="answer pending">Working…</p>`
                  : nothing
            }
            ${this.renderSuggestion(events, message)}
          </div>`
      )}
      <preloop-agent-activity
        .events=${events}
        conversation-id=${events.conversation_id}
        person=${this.person}
        ?can-audit=${!!this.access?.can_audit}
        @click=${(event: MouseEvent) => {
          if (
            event.button ||
            event.metaKey ||
            event.ctrlKey ||
            event.shiftKey ||
            event.altKey
          )
            return;
          const path = event.composedPath();
          const link = path.find((item) => item instanceof HTMLAnchorElement);
          if (
            link instanceof HTMLAnchorElement &&
            link.origin === location.origin &&
            path.some(
              (item) =>
                item instanceof HTMLElement &&
                (item.localName === 'contribution-result' ||
                  item.classList.contains('offer'))
            )
          )
            this.close();
        }}
        @agent-activity=${() =>
          void this.refresh().then(() =>
            this.sync?.post('send', this.events?.revision ?? '')
          )}
      ></preloop-agent-activity>
      ${
        events.notice && events.state !== 'working'
          ? html`<p class="meta" role="status">${events.notice}</p>`
          : nothing
      }
    </div>`;
  }

  /** Only the latest answered turn may carry a suggestion. */
  private renderSuggestion(
    events: AgentEvents,
    message: AgentMessage
  ): unknown {
    if (
      message !== last(events.messages) ||
      message.status === 'pending' ||
      events.pending_turn ||
      !this.access?.available
    )
      return nothing;
    const suggestion = checkSuggestion(message.suggestion);
    if (!suggestion) return nothing;
    return html`<agent-suggestion
      .suggestion=${suggestion}
      state=${this.suggestions[suggestion.id] ?? 'ready'}
      @suggestion-open=${(event: CustomEvent<AgentSuggestion>) =>
        void this.openSuggestion(event.detail)}
    ></agent-suggestion>`;
  }

  private renderFooter(access: AgentAccess): unknown {
    const events = this.events;
    const blocked = this.blocked;
    const ended =
      !!events &&
      (events.turns >= events.max_turns ||
        events.state === 'ended' ||
        events.state === 'failed');
    const remaining =
      access.remaining_usd === null ? null : Number(access.remaining_usd);
    const payer =
      this.onboarding && this.allowance === 'unknown'
        ? 'Uses the built-in model. Account allowance could not be verified.'
        : access.available
          ? payerCopy(access, this.allowance)
          : null;
    const review =
      !ended &&
      !this.draft &&
      events?.plan &&
      events.plan.id !== this.revising &&
      ['preview', 'awaiting', 'applying'].includes(events.plan.status) &&
      last(events.messages);
    return html`<footer class=${review ? 'review' : ''}>
      <textarea
        aria-label="Ask the Preloop agent"
        placeholder="Ask the Preloop agent"
        .value=${this.draft}
        ?disabled=${ended || (!!this.onboarding && this.sending)}
        @input=${(e: Event) => {
          this.draft = (e.target as HTMLTextAreaElement).value;
          if (!this.draft) this.source = 'typed';
        }}
        @keydown=${this.onKeydown}
      ></textarea>
      ${
        (!this.conversationId || this.onboarding) && !blocked && payer
          ? html`<p class="meta" data-testid="agent-payer">${payer}</p>`
          : nothing
      }
      ${
        (!this.conversationId || this.onboarding) &&
        this.draft.trim() &&
        !blocked
          ? html`<p class="meta" data-testid="agent-allowance">
              Nothing is sent until you choose Send. Send starts one turn as
              you${
                remaining === null
                  ? ''
                  : html`, within your personal daily limit
                    (${formatUsd(remaining)} left today)`
              }.${
                remaining !== null &&
                (this.allowance === 'spent' || this.allowance === 'held')
                  ? ` ${LIMIT_APART}`
                  : nothing
              }
            </p>`
          : nothing
      }
      ${
        this.setAside.length
          ? html`<div class="meta aside" data-testid="agent-earlier-draft">
              <p>
                Your earlier words were set aside (${this.setAside.length} of
                ${SET_ASIDE_LIMIT}). Put them back to continue, or discard them.
              </p>
              <ul>
                ${this.setAside.map(
                  (entry) =>
                    html`<li data-testid="agent-set-aside">
                      <span class="aside-text"
                        >“${preview(entry.text)}”${
                          entry.conversationId
                            ? html` <span class="aside-where"
                                >· earlier conversation</span
                              >`
                            : nothing
                        }</span
                      >
                      <button
                        class="link"
                        type="button"
                        aria-label="Put back: ${preview(entry.text)}"
                        @click=${() => this.putBack(entry)}
                      >
                        Put them back
                      </button>
                      <button
                        class="link"
                        type="button"
                        aria-label="Discard: ${preview(entry.text)}"
                        @click=${() => this.discardAside(entry)}
                      >
                        Discard
                      </button>
                    </li>`
                )}
              </ul>
            </div>`
          : nothing
      }
      ${
        this.notice || blocked
          ? html`<p class="notice" role="status" data-testid="agent-notice">
              ${this.notice || blocked}
            </p>`
          : nothing
      }
      <div class="row">
        ${!access.can_sessions ? html`<span class="grow"></span>` : html`<a class="grow" href="/console/agent">Saved under Sessions</a>`}
        ${
          review
            ? html`<button
                class="link"
                ?disabled=${events.plan?.status === 'applying'}
                @click=${async () => {
                  this.revising = events.plan?.id ?? '';
                  this.setDraft(
                    'Dry run: ' + review.text.replace(/^dry run:\s*/i, ''),
                    review.input_source
                  );
                  await this.updateComplete;
                  this.input?.focus();
                }}
              >
                Revise
              </button>`
            : nothing
        }
        ${
          ended && !this.onboarding
            ? html`<sl-button
                size="small"
                @click=${() => this.newConversation()}
                >New conversation</sl-button
              >`
            : nothing
        }
        ${
          this.conversationId && !ended
            ? html`<button
                class="link"
                type="button"
                data-testid="agent-end"
                @click=${() => void this.end()}
              >
                End
              </button>`
            : nothing
        }
        ${
          AgentDictation.supported ||
          (this.serverTranscription && AgentDictation.canRecord)
            ? html`<button
                class="icon"
                type="button"
                aria-label="Dictate a request"
                data-testid="agent-mic"
                ?disabled=${ended || (!!this.onboarding && this.sending)}
                @click=${() => void this.dictate()}
              >
                <sl-icon name="mic" aria-hidden="true"></sl-icon>
              </button>`
            : nothing
        }
        ${!this.onboarding && !ended && access.effective_tools?.includes('preloop_code_mode') && access.effective_tools.includes('preloop_call') ? html`<sl-button size="small" data-testid="agent-dry-run" ?disabled=${!this.draft.trim() || !!blocked} @click=${() => void this.send(true)}>Dry run</sl-button>` : nothing}
        <sl-button
          variant=${this.events?.holds.some((h) => h.status === 'held') || ['preview', 'awaiting', 'applying'].includes(events?.plan?.status ?? '') ? 'default' : 'primary'}
          size="small"
          data-testid="agent-send"
          ?disabled=${!this.draft.trim() || !!blocked || ended}
          ?loading=${this.sending}
          @click=${() => void this.send()}
          >Send</sl-button
        >
      </div>
      <p class="meta" data-testid="agent-footer">
        ${[
          access.model,
          `${events?.turns ?? 0} ${events?.turns === 1 ? 'ask' : 'asks'}`,
          remaining === null
            ? null
            : `Your daily limit: ${formatUsd(remaining)} left today`,
        ]
          .filter(Boolean)
          .join(' · ')}
        ${
          events && !this.following
            ? html`<button
                class="link jump"
                type="button"
                @click=${() => {
                  this.following = true;
                  void this.scrollToEnd();
                }}
              >
                Jump to latest
              </button>`
            : nothing
        }
      </p>
    </footer>`;
  }

  render() {
    const access = this.access;
    let body: unknown;
    if (this.loadError && !access)
      body = html`<div class="transcript" role="alert">
        <p>${this.loadError}</p>
        ${
          this.retryAccess
            ? html`<sl-button
                size="small"
                @click=${() => void this.loadAccess()}
                >Retry</sl-button
              >`
            : nothing
        }
      </div>`;
    else if (!access)
      body = html`<div class="transcript" aria-busy="true">
        <div class="skeleton" style="width:70%"></div>
        <div class="skeleton"></div>
        <div class="skeleton"></div>
      </div>`;
    else if (!access.available && !this.conversationId)
      body = this.renderUnavailable(access);
    else
      body = html`${this.renderTranscript()}
      ${access.available ? this.renderFooter(access) : this.renderUnavailable(access)}`;
    return html`<aside
        data-console-panel
        data-layout=${this.layout}
        role=${this.layout === 'push' ? 'complementary' : 'dialog'}
        aria-modal=${this.layout === 'push' ? 'false' : 'true'}
        aria-labelledby="agent-panel-title"
        @keydown=${(event: KeyboardEvent) => {
          if (
            event.key === 'Escape' &&
            !event.defaultPrevented &&
            !this.requestingAccess &&
            !this.renderRoot.querySelector<PreloopAgentActivity>(
              'preloop-agent-activity'
            )?.reviewingContribution
          ) {
            event.stopPropagation();
            this.close();
          }
        }}
        ?hidden=${!this.open}
      >
        ${this.open ? html`${this.renderHeader()}${body}` : nothing}
      </aside>
      ${
        this.open &&
        this.requestingAccess &&
        access &&
        ['no_access', 'rollout'].includes(access.reason)
          ? html`<access-request-dialog
              .launch=${{ agent: true }}
              @access-close=${() => {
                this.requestingAccess = false;
                this.renderRoot
                  .querySelector<HTMLElement>('[data-testid=agent-ask-access]')
                  ?.focus();
                void this.loadAccess();
              }}
            ></access-request-dialog>`
          : nothing
      }
      <agent-dictation
        scope=${this.scope}
        ?serverTranscription=${this.serverTranscription}
      ></agent-dictation>`;
  }
}

/** For the integrator's tests: the audit link a receipt uses. */
export { auditHref };

declare global {
  interface HTMLElementTagNameMap {
    'preloop-agent-panel': PreloopAgentPanel;
    'preloop-agent-activity': PreloopAgentActivity;
  }
  interface WindowEventMap {
    [ASK_EVENT]: CustomEvent<AskDetail>;
  }
}
