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
import { memberName } from '../utils/member-name';
import {
  ASK_EVENT,
  PREPARE_EVENT,
  takePendingAsk,
  takePendingAsks,
  type AskDetail,
  type AgentStatus,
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
import { FollowLatest, jumpToLatestLabel } from '../controllers/follow-latest';
import { serverTranscriptionAllowed } from '../utils/speech-capture';
import { recordRead } from '../views/authed/record-list';
import { formatElapsedCompact } from '../utils/duration';
import { formatUsd } from '../utils/money';
import { reducedMotionStyles } from '../styles/reduced-motion';
import {
  SESSION_NARROW_QUERY,
  SessionSync,
  openSessionWindow,
  sessionCaseHref,
} from '../utils/session-window';
import {
  closedForToday,
  dailyCapCopy,
  spendCopy,
  withLocalReset,
} from './agent-day';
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
  checkForm,
  checkSuggestion,
  destinationOf,
  formSuggestion,
  formInProgress,
  blockingDialog,
  leaveForm,
  pageAsked,
  requestOpen,
  type AgentForm,
  type AgentSuggestion,
  type OpenOutcome,
} from './agent-suggestion';
import './agent-suggestion';
import {
  checkGuide,
  stepSuggestion,
  type AgentGuide,
  type AgentStep,
} from './agent-guide';
import './agent-guide';
import { stopFormWatch, watchForm } from './agent-form-watch';
import {
  checkVerdict,
  verdictSuggestion,
  type AgentVerdict,
} from './agent-verdict';
import './agent-verdict';
import {
  checkOpening,
  openingSuggestion,
  type AgentOpening,
} from './agent-opening';
import './agent-opening';
import {
  formName,
  mounted,
  openForm,
  restoredForm,
  page,
  startFill,
  stopFill,
  unfilled,
} from './agent-fill';

// ---------------------------------------------------------------------------
// Server shapes

export interface AgentAccess {
  account: string;
  available: boolean;
  reason: string;
  enabled: boolean;
  can_manage: boolean;
  can_models: boolean;
  can_choose_model?: boolean;
  can_audit: boolean;
  can_sessions?: boolean;
  effective_tools?: string[];
  flow_id?: string | null;
  model_changed?: boolean;
  model_id?: string;
  model?: string;
  /** Which model pays for a turn: the built-in one or the account's own. */
  model_source?: 'built_in' | 'own' | null;
  /** False only when the account's own key pays, so nothing is capped. */
  model_capped?: boolean;
  /** Why the built-in model replaces the account's own default, if it does. */
  model_fallback_reason?: string | null;
  daily_usd: number | string | null;
  remaining_usd: number | string | null;
  /** Settled today, apart from what requests in progress still hold. */
  spent_usd?: number | string | null;
  reserved_usd?: number | string | null;
  /** Why the day's limit refuses: money spent, or only reservations. */
  limit_cause?: 'spent' | 'reserved' | null;
  /** When a used-up day resets. Null when midnight is not the answer. */
  cap_resets_at?: string | null;
  /** Amounts are an estimate at the configured price of the own model. */
  estimate?: boolean;
}

export interface AgentMessage {
  id: string;
  turn: number;
  /** `server`: the person pressed Continue, and Preloop wrote the text. */
  input_source: 'typed' | 'voice' | 'server';
  text: string;
  answer: string;
  status: string;
  /** Untrusted until {@link checkSuggestion} accepts it. */
  suggestion?: unknown;
}

/** What the server does for the open turn. The words are the server's own. */
export interface AgentProgress {
  phase:
    | 'queued'
    | 'starting'
    | 'connecting'
    | 'thinking'
    | 'tool'
    | 'writing'
    | 'stopping';
  label: string;
  /** This turn also waits for a workspace to start. */
  cold: boolean;
  elapsed_seconds: number;
  /** The person's own conversation they can end while this turn has no slot. */
  oldest?: {
    conversation_id: string;
    title: string;
    state: 'answered' | 'answering' | 'review';
  } | null;
}

export interface AgentHold {
  request_id: string;
  status: 'held' | 'ready' | 'committed' | 'cancelled' | 'expired' | 'failed';
  expires_at: string;
  audit_ids: string[];
  proposer?: 'person' | 'agent';
}

export interface AgentEvents {
  conversation_id: string;
  session_id: string;
  state: string;
  notice: string;
  turns: number;
  max_turns: number;
  idle_deadline: string | null;
  pending_turn: boolean;
  /** Null when no turn is open. */
  progress?: AgentProgress | null;
  messages: AgentMessage[];
  holds: AgentHold[];
  /** Untrusted until {@link checkForm} accepts each one. */
  forms?: unknown[];
  /** Untrusted until {@link checkGuide} accepts it. */
  guide?: unknown;
  /** Untrusted until {@link checkVerdict} accepts each card. */
  verdicts?: unknown[];
  /** Untrusted until {@link checkOpening} accepts each card. */
  openings?: unknown[];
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
export { spendCopy } from './agent-day';

/** Unsent words kept aside in memory, with the conversation they belong to. */
export interface SetAside {
  text: string;
  source: InputSource;
  conversationId: string;
}

/** Said when the account allowance is used up or held, beside the limit. */
const LIMIT_APART =
  'Your daily limit is separate from the account allowance above.';

/** At most this many sets of words wait aside; more are refused, not dropped. */
export const SET_ASIDE_LIMIT = 5;

function sameAside(a: SetAside, b: SetAside): boolean {
  return (
    a.text.trim() === b.text.trim() && a.conversationId === b.conversationId
  );
}

/** A short single-line preview of set-aside words. */
function preview(text: string): string {
  const line = text.trim().replace(/\s+/g, ' ');
  return line.length > 60 ? `${line.slice(0, 59)}…` : line;
}

/** Suggested outcomes fill the draft; the person still reviews and sends. */
export const STARTERS: readonly string[] = [
  'How do I make my agents ask before they do something risky?',
  'Review our pull requests automatically and help us ship faster',
  'Show what we spend on tokens and help me set a limit',
  'Which agents does this account run, and what may they do?',
];

/** Seconds a turn runs before its line also counts them. */
export const SHOW_ELAPSED_AFTER = 4;
/** Reads are closer together while a person waits for the first words. */
const FAST_READ_MS = 600;
const FAST_READS_FOR_MS = 60_000;
/** A screen reader hears at most one step in this time. */
const ANNOUNCE_EVERY_MS = 4000;
/** After this a wait says that it is long and what the person can do. */
const LONG_WAIT_SECONDS = 45;
/** Reads in a row that fail before the wait says so. */
const LOST_READS = 3;
/** An unused workspace is asked for again no sooner than this. */
export const PREPARE_EVERY_MS = 45_000;
/** How often an open panel asks whether a used-up day has room again. */
const DAY_CHECK_MS = 60_000;
/** Send waits this long for a workspace request that is still on its way. */
const PREPARE_GRACE_MS = 1500;

/** What the allowance read may truthfully add; `unknown` says nothing. */
export type AllowanceHint =
  'unknown' | 'open' | 'held' | 'spent' | 'insufficient';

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

/** Name the payer even when the catalog cannot verify the current balance. */
export function payerCopy(
  access: AgentAccess,
  hint: AllowanceHint
): string | null {
  if (access.model_source === 'own')
    return access.model_capped !== false
      ? 'Uses the account’s own model with this server’s cloud credentials.'
      : 'Uses the account’s default model with the account’s own key. Preloop does not charge for it or cap it.';
  if (access.model_source !== 'built_in') return null;
  const note =
    hint === 'spent'
      ? ' The allowance is used up. Prepaid credit may still cover this turn.'
      : hint === 'held'
        ? ' Calls in progress are holding the allowance. Send may wait.'
        : '';
  return `Uses the built-in model, paid from the account allowance.${note}`;
}

/**
 * The account's own model on the account's own key: nothing caps it here
 * and Preloop does not know what it costs. Said in words, never as an
 * amount. An account amount limits only what the deployment pays, so it
 * leaves nothing remaining to show and does not count as a cap here. An own
 * model the deployment pays for is capped like a built-in one.
 */
export function uncappedCopy(access: AgentAccess): string | null {
  if (access.model_source !== 'own' || access.model_capped === true)
    return null;
  if (access.remaining_usd !== null && access.remaining_usd !== undefined)
    return null;
  return 'Not capped. Cost unknown, billed by your provider.';
}

const FALLBACK_REASONS = new Map([
  ['hidden', 'you do not have access to it'],
  ['ambiguous', 'more than one model is set as the default'],
  ['unpriced', 'its price or token limits are not set'],
  ['no_alias', 'it is not available through the gateway'],
  ['runner_hosted', 'it runs on a private runner'],
  ['no_key', 'it has no API key'],
  ['credentials_rejected', 'its provider rejected the credentials'],
  ['personal_sign_in', 'it uses one person’s subscription sign-in'],
]);

/** Say why the built-in model stands in for the account's own default. */
export function fallbackCopy(access: AgentAccess): string | null {
  const code = access.model_fallback_reason;
  if (access.model_source !== 'built_in' || !code) return null;
  const reason = FALLBACK_REASONS.get(code);
  const why = reason ? `: ${reason}` : '';
  return `The account’s default model cannot be used here${why}.`;
}

/** Why the agent cannot answer, in the words the person sees. */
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
      return dailyCapCopy(access);
    case 'no_model':
      return {
        title: 'No usable default model.',
        body: access.can_choose_model
          ? 'Choose a compatible default model to start a conversation.'
          : 'Ask an account admin to choose a default model you can use.',
        action: access.can_choose_model
          ? { label: 'Open Models', href: '/console/models' }
          : undefined,
      };
    case 'cap_missing':
      return {
        title: 'A daily limit is required.',
        body: 'An account admin can set a daily limit in the agent settings.',
      };
    case 'account_off':
      return {
        title: 'The Preloop agent is off.',
        body: access.can_manage
          ? 'Turn it on in the agent settings. The built-in model also needs a daily cap.'
          : 'An account admin can turn it on. Find still works.',
        action: access.can_manage
          ? {
              label: 'Agent settings',
              href: '/console/agents/preloop_agent?tab=access',
            }
          : undefined,
      };
    // Say what is missing, not only that something is (#3357).
    case 'rollout':
      return {
        title: 'The Preloop agent is not available for this account yet.',
        body: 'It is being turned on for accounts in stages. Your role is not the reason. Find still works.',
      };
    case 'admins_only':
      return {
        title: 'The Preloop agent is for owners and admins of this account.',
        body: 'Ask an owner or admin if you need it. Find still works.',
      };
    case 'no_access':
      return {
        title: 'Your role cannot start this conversation.',
        body: 'Starting one needs permission to view and run flows and to view sessions. An account admin can review your access.',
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

/** No container answers in these states; a stopped one can be resumed. */
const TERMINAL = new Set(['ended', 'failed', 'stopped']);

function last<T>(items: T[] | undefined): T | undefined {
  return items?.length ? items[items.length - 1] : undefined;
}

/** The checked verdict cards of one turn, in the order they were given. */
function verdictsOf(events: AgentEvents, turn: number): AgentVerdict[] {
  return (events.verdicts ?? [])
    .filter(
      (item): item is { turn: number; card: unknown } =>
        !!item && (item as { turn?: unknown }).turn === turn
    )
    .map((item) => checkVerdict(item.card))
    .filter((card): card is AgentVerdict => !!card);
}

/** The next steps a greeting is answered with, for one turn. */
function openingOf(events: AgentEvents, turn: number): AgentOpening | null {
  return (
    (events.openings ?? [])
      .map(checkOpening)
      .find((opening) => opening?.turn === turn) ?? null
  );
}

/**
 * The open conversation, so a full page load brings the panel back: the
 * trip to a provider's sign-in and back is one. Only its id is kept, in this
 * tab, for one account and person. The server still checks who reads it.
 */
const THREAD_KEY = 'preloop-agent-thread';
/** How long a reloaded page may take to show its form again. */
const REFILL_WAIT_MS = 10_000;
/** When a value still missing from an open form is worth saying. */
const UNFILLED_AFTER_MS = 4000;

interface KeptThread {
  scope: string;
  conversation: string;
  open: boolean;
  /** The step or suggestion whose form is open. Its id only, no value. */
  form?: string;
}

/** An offer that met another open form, until the person decides. */
interface BlockedOffer {
  label: string;
  replace: () => void;
}

function keepThread(thread: KeptThread | null): void {
  try {
    if (thread) sessionStorage.setItem(THREAD_KEY, JSON.stringify(thread));
    else sessionStorage.removeItem(THREAD_KEY);
  } catch {
    // Without storage the conversation stays under Sessions.
  }
}

function keptThread(scope: string): KeptThread | null {
  try {
    const kept = JSON.parse(sessionStorage.getItem(THREAD_KEY) ?? 'null');
    return kept?.scope === scope &&
      /^[0-9a-z-]{1,64}$/iu.test(String(kept.conversation))
      ? (kept as KeptThread)
      : null;
  } catch {
    return null;
  }
}

/** What the server writes when the person presses Continue. */
const CONTINUED = 'The steps are finished. Continue.';

/** Who wrote the words of a turn. */
function speaker(source: AgentMessage['input_source']): string {
  if (source === 'server') return 'Preloop';
  return source === 'voice' ? 'You · dictated' : 'You';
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
    .offer p {
      margin: 0 0 var(--sl-spacing-x-small);
    }
    @media (max-width: 767px), (pointer: coarse) {
      .offer sl-button {
        --sl-input-height-small: 44px;
      }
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

  /**
   * A public draft is offered only after a checked "not found" verdict on
   * the latest turn, or to finish one the agent or the person began.
   */
  private offer(events: AgentEvents): unknown {
    const turn = last(events.messages);
    if (!events.can_propose) return nothing;
    if (events.contribution_draft && (!this.proposing || this.proposing.resume))
      return html`<div class="offer">
        <p class="meta">A private draft of a public issue is ready.</p>
        <sl-button
          size="small"
          data-testid="agent-review-draft"
          @click=${(event: Event) => {
            this.origin = event.currentTarget as HTMLElement;
            this.proposing = { resume: events.contribution_draft || undefined };
          }}
          >Review the draft</sl-button
        >
      </div>`;
    if (
      !turn?.answer ||
      events.pending_turn ||
      events.holds.some((h) => h.status === 'held') ||
      (events.plan &&
        ['preview', 'awaiting', 'applying'].includes(events.plan.status)) ||
      !verdictsOf(events, turn.turn).some((verdict) => verdict.canPropose)
    )
      return nothing;
    return html`<div class="offer">
      <p class="meta">
        You can ask for it in a public issue. You review the exact text first.
      </p>
      <sl-button
        size="small"
        data-testid="agent-propose"
        @click=${(event: Event) => {
          this.origin = event.currentTarget as HTMLElement;
          this.proposing = {};
        }}
        >Draft a public issue</sl-button
      >
    </div>`;
  }

  get reviewingContribution(): boolean {
    return !!this.proposing;
  }

  /** What waits for this person's decision, for the page to keep in view. */
  get waiting(): HTMLElement | null {
    const plan = this.snapshot?.plan?.status;
    return this.renderRoot.querySelector<HTMLElement>(
      plan === 'preview' || plan === 'awaiting'
        ? 'agent-plan, agent-approval'
        : 'agent-approval'
    );
  }

  private finishProposal(): void {
    this.proposing = undefined;
    this.changed();
    const origin = this.origin;
    this.origin = undefined;
    void this.updateComplete.then(() => {
      if (origin?.isConnected) origin.focus();
      else
        this.renderRoot.querySelector<HTMLElement>('.offer sl-button')?.focus();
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
          this.proposing = { issue: event.detail };
        }
      }}
      @resume-contribution=${(event: CustomEvent<Proposal>) => {
        // A prepared change or a code that waits for this person.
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
          this.proposing = { resume: event.detail.id };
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
        events.can_propose && this.proposing
          ? html`<contribution-confirm
              conversation=${events.conversation_id}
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
  /** After acceptance, the previous snapshot cannot tell us the turn is idle. */
  @state() private awaitingSnapshot = false;
  @state() notice = '';
  @state() layout: PanelLayout = 'overlay';
  @state() private person = '';
  private readonly stream = new FollowLatest(this, {
    container: () => this.transcript,
    newest: () => {
      const latest = last(this.events?.messages);
      return latest && this.messageKey(latest);
    },
  });
  @state() private offline = !navigator.onLine;
  /**
   * Unsent words set aside when Find or Start began a new conversation,
   * newest first, each with the conversation it was written in. Held in
   * memory for this account and identity only; never stored or sent.
   */
  @state() setAside: SetAside[] = [];
  /** Both the popup and a tab were blocked: offer the ordinary link. */
  @state() private windowBlocked = false;
  /** This view sent the latest turn, so its answer may move the console. */
  private sentHere = false;
  /** Steps whose values already went into the form that was still open. */
  private carried = new Set<string>();
  /** Suggestions being checked or already opened in this view, by id. */
  @state() private suggestions: Record<string, 'checking' | 'opened'> = {};
  /** Steps whose form was opened here and closed without a record of a save. */
  @state() private closedForms: ReadonlySet<string> = new Set();
  /** An offer that waits for the person to keep or replace the open form. */
  @state() private blockedOffer: BlockedOffer | null = null;
  /** The step or suggestion the open form belongs to. */
  @state() private formOf = '';
  /** The same after a reload, until its values are back in the form. */
  private refill = '';

  @query('textarea') private input?: HTMLTextAreaElement;
  @query('agent-dictation') private dictation?: AgentDictation;
  @query('.transcript') private transcript?: HTMLElement;

  /** Stable per draft, so a retried Send is the same request. */
  private requestId = '';
  private requestText = '';
  /** The same for Continue. */
  private continueId = '';
  private sync: SessionSync | null = null;
  private timer: number | null = null;
  private generation = 0;
  private returnFocus: HTMLElement | null = null;
  private restoreSetup?: () => void;
  private seenReply = '';
  private reportedStatus?: AgentStatus;
  private readNumber = 0;
  private media: MediaQueryList[] = [];

  /** Words on their way to the server, shown before its first snapshot. */
  @state() private asked: {
    text: string;
    source: InputSource | 'server';
  } | null = null;
  /** Messages sent while a turn is open. Each becomes the next prompt. */
  @state() private queue: { text: string; source: InputSource }[] = [];
  @state() private stopping = false;
  /** Another conversation is being ended to free its workspace. */
  @state() private freeing = false;
  @state() private lostReads = 0;
  /** The clock of the open turn; it ticks only while one is open. */
  @state() private clock = 0;
  @state() private announced = '';
  private announcedAt = 0;
  private turnStarted = 0;
  private ticker: number | null = null;
  /** The workspace that waits for the first message of a new conversation. */
  private workspace = '';
  private preparedAt = 0;
  private preparing: Promise<void> | null = null;
  private accessRead: Promise<void> = Promise.resolve();
  /** The latest read that began, and the one that is shown. */
  private accessReads = 0;
  private accessShown = 0;
  private dayTimer: number | null = null;
  /** The workspace offered with a request, kept while it is retried. */
  private requestWorkspace: string | null = null;
  /** Words on their way to the server, given back when it refuses them. */
  private inFlight: { text: string; source: InputSource } | null = null;
  /** The last words the server accepted from this view. */
  private accepted = '';

  static styles = [
    unsafeCSS(consoleStyles),
    consolePanelMotion,
    reducedMotionStyles,
    css`
      :host {
        display: contents;
      }
      .working {
        display: flex;
        flex-wrap: wrap;
        align-items: flex-start;
        gap: 0 12px;
      }
      .working > div {
        flex: 1;
        min-width: 0;
      }
      .working > .link {
        margin-top: 8px;
      }
      .working > .free {
        flex-basis: 100%;
        text-align: left;
      }
      .progress {
        display: flex;
        align-items: baseline;
        gap: 8px;
        margin: 8px 0 0;
        color: var(--console-meta-color);
        font-variant-numeric: tabular-nums;
      }
      .progress .dot {
        flex: none;
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: var(--sl-color-primary-600);
        animation: agent-progress 1.4s ease-in-out infinite;
      }
      @keyframes agent-progress {
        50% {
          opacity: 0.25;
        }
      }
      .spoken {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip-path: inset(50%);
        white-space: nowrap;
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
      .continue {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 4px 10px;
        margin-top: 8px;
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
      .link:disabled {
        color: var(--console-meta-color);
        cursor: not-allowed;
        text-decoration: none;
      }
      .resting {
        padding: 10px 16px 0;
        border-top: 1px solid var(--console-hairline);
      }
      .resting p {
        margin: 0 0 6px;
      }
      .resting + footer {
        border-top: 0;
        padding-top: 4px;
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
        .working {
          align-items: center;
        }
        .working > .link {
          margin-top: 0;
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
    window.addEventListener(PREPARE_EVENT, this.onPrepare);
    document.addEventListener('visibilitychange', this.reportStatus);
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
    window.removeEventListener(PREPARE_EVENT, this.onPrepare);
    document.removeEventListener('visibilitychange', this.reportStatus);
    this.reset();
    window.removeEventListener('online', this.onOnline);
    window.removeEventListener('offline', this.onOnline);
    for (const media of this.media)
      media.removeEventListener('change', this.onLayout);
    window.removeEventListener('resize', this.onLayout);
    this.setPush(false);
    super.disconnectedCallback();
  }

  protected willUpdate(): void {
    this.watchTurn();
  }

  protected updated(changed: PropertyValues<this>): void {
    // A new account or person never sees the previous thread or draft.
    const kept =
      changed.has('scope') && this.scope ? keptThread(this.scope) : null;
    if (changed.has('scope') && changed.get('scope') !== undefined)
      this.reset();
    if (changed.has('scope')) {
      if (kept && !this.open && !this.draft) this.restore(kept);
    } else if (
      this.scope &&
      (changed.has('conversationId') ||
        changed.has('open') ||
        (changed as ReadonlyMap<PropertyKey, unknown>).has('formOf'))
    )
      keepThread(
        this.conversationId
          ? {
              scope: this.scope,
              conversation: this.conversationId,
              open: this.open,
              ...(this.formOf ? { form: this.formOf } : {}),
            }
          : null
      );
    if (changed.has('open') || changed.has('layout'))
      this.setPush(this.open && this.layout === 'push');
    this.reportStatus();
  }

  // --- the open turn's progress ----------------------------------------------

  /** Run the clock while a turn is open, from Send to its last word. */
  private watchTurn(): void {
    const open = !!this.asked || this.sending || this.working;
    if (open && this.ticker === null) {
      const told = this.events?.progress?.elapsed_seconds ?? 0;
      this.turnStarted = Date.now() - told * 1000;
      this.announcedAt = 0;
      this.tick();
      this.ticker = window.setInterval(this.tick, 1000);
    } else if (!open && this.ticker !== null) this.stopClock();
  }

  private stopClock(): void {
    if (this.ticker !== null) window.clearInterval(this.ticker);
    this.ticker = null;
    this.announced = '';
    this.clock = 0;
  }

  private tick = (): void => {
    const now = Date.now();
    this.clock = now;
    const { label } = this.step();
    if (
      label !== this.announced &&
      now - this.announcedAt >= ANNOUNCE_EVERY_MS
    ) {
      this.announced = label;
      this.announcedAt = now;
    }
  };

  /** The current step, and why this turn takes longer when it does. */
  private step(): { label: string; why: string } {
    const { events } = this;
    if (events?.holds.some((hold) => hold.status === 'held'))
      return { label: 'Waiting for your decision', why: '' };
    if (this.lostReads >= LOST_READS)
      return {
        label: 'Reconnecting',
        why: 'Preloop cannot be reached. The reply appears here once it can.',
      };
    if (this.stopping) return { label: 'Stopping', why: '' };
    const progress = this.asked ? null : events?.progress;
    if (progress)
      return {
        label: progress.label,
        why:
          !progress.cold || progress.phase === 'queued'
            ? ''
            : (last(events?.messages)?.turn ?? 1) > 1
              ? 'The workspace had stopped, so it starts again first.'
              : 'The first message takes longer, because a workspace starts for this conversation.',
      };
    return { label: this.asked ? 'Sending' : 'Working', why: '' };
  }

  private renderProgress(): unknown {
    const { label, why } = this.step();
    const seconds = this.clock
      ? Math.max(0, Math.floor((this.clock - this.turnStarted) / 1000))
      : 0;
    const note =
      why ||
      (seconds >= LONG_WAIT_SECONDS && !this.needsDecision
        ? 'This takes longer than usual. You can close the panel and come back, or stop it.'
        : '');
    const canStop =
      !!this.conversationId &&
      !this.asked &&
      !this.stopping &&
      this.events?.progress?.phase !== 'stopping';
    return html`<div class="working">
      <div aria-hidden="true" data-testid="agent-progress">
        <p class="progress">
          <span class="dot"></span>
          <span
            >${label}${
              seconds >= SHOW_ELAPSED_AFTER
                ? ` · ${formatElapsedCompact(seconds * 1000)}`
                : ''
            }</span
          >
        </p>
        ${note ? html`<p class="meta">${note}</p>` : nothing}
      </div>
      ${
        canStop
          ? html`<button
              class="link"
              type="button"
              aria-label="Stop this reply"
              data-testid="agent-stop"
              @click=${() => void this.stopTurn()}
            >
              Stop
            </button>`
          : nothing
      }
      ${
        canStop && this.events?.progress?.oldest
          ? html`<button
              class="link free"
              type="button"
              data-testid="agent-end-oldest"
              ?disabled=${this.freeing}
              @click=${() => void this.endOldest()}
            >
              End the oldest conversation
            </button>`
          : nothing
      }
    </div>`;
  }

  /** Give up the open turn. The conversation and any queued words go on. */
  private async stopTurn(): Promise<void> {
    const id = this.conversationId;
    const { generation } = this;
    if (!id || this.stopping) return;
    this.stopping = true;
    this.notice = '';
    try {
      await recordRead(
        '/agent/conversations/' + encodeURIComponent(id) + '/stop',
        undefined,
        {}
      );
    } catch {
      if (generation === this.generation)
        this.notice = 'Could not stop this reply. Try again.';
    }
    if (generation !== this.generation) return;
    await this.refresh();
    this.stopping = false;
    this.input?.focus();
  }

  /** End another conversation of this person, so this turn gets its slot. */
  private async endOldest(): Promise<void> {
    const oldest = this.events?.progress?.oldest;
    const { generation } = this;
    if (!oldest || this.freeing) return;
    const ok = await confirmDialog({
      title: 'End the oldest conversation?',
      message: oldest.title
        ? `You asked: ${oldest.title}`
        : 'You will need a new conversation to ask there again.',
      detail: {
        answered: 'It is answered. You can still read it, but not continue it.',
        answering:
          'Its answer is not finished and stops where it is. You can still read it, but not continue it.',
        review:
          'A change in it waits for your review and is cancelled. You can still read it, but not continue it.',
      }[oldest.state],
      confirmLabel: 'End conversation',
      variant: 'danger',
    });
    if (!ok || generation !== this.generation) return;
    this.freeing = true;
    try {
      await recordRead(
        '/agent/conversations/' +
          encodeURIComponent(oldest.conversation_id) +
          '/end',
        undefined,
        {}
      );
    } catch {
      if (generation === this.generation)
        this.notice = 'Could not end that conversation. Try again.';
    }
    this.freeing = false;
    if (generation === this.generation) await this.refresh();
  }

  /** What became of a turn that ended without a whole answer. */
  private renderOutcome(events: AgentEvents, message: AgentMessage): unknown {
    const stopped = message.status === 'interrupted';
    if (!stopped && message.status !== 'failed' && message.answer)
      return nothing;
    const over = events.state === 'ended' || events.state === 'failed';
    const words = stopped
      ? 'Stopped before it finished.'
      : 'Preloop could not answer this.';
    if (message !== last(events.messages))
      return html`<p class="meta">${words}</p>`;
    return html`<div data-testid="agent-outcome">
      <p class="meta">
        ${words}
        ${
          over
            ? 'Ask again in a new conversation.'
            : this.resting
              ? ''
              : stopped
                ? 'Send another message to go on.'
                : 'Ask again, or say it in another way.'
        }
      </p>
      <button
        class="link"
        type="button"
        data-testid="agent-ask-again"
        ?disabled=${this.resting}
        @click=${() => this.askAgain(message, over)}
      >
        Ask again
      </button>
    </div>`;
  }

  /** Put the words back in the field. The person still presses Send. */
  private askAgain(message: AgentMessage, fresh: boolean): void {
    const source = message.input_source === 'voice' ? 'voice' : 'typed';
    if (fresh) this.startFresh(message.text, source);
    else if (this.keepAside(message.text)) this.setDraft(message.text, source);
    void this.updateComplete.then(() => this.input?.focus());
  }

  // --- follow-ups written while a turn is open --------------------------------

  /** Send the next queued message once nothing is open. */
  private async sendQueued(): Promise<void> {
    if (!this.queue.length || this.working || this.sending) return;
    if (this.needsDecision) return;
    if (this.blocked || this.resting) {
      if (!this.offline) this.releaseQueue();
      return;
    }
    const [next, ...rest] = this.queue;
    const { generation } = this;
    this.queue = rest;
    if (await this.deliver(next.text, next.source)) {
      // A turn that is already over by now would not wake the next one.
      await this.sendQueued();
      return;
    }
    // Another conversation or account has the field now: not its words.
    if (generation !== this.generation) return;
    this.queue = [next, ...this.queue];
    this.releaseQueue();
  }

  /** Give queued words back as the draft, ahead of what is in the field. */
  private releaseQueue(): void {
    if (!this.queue.length) return;
    const voice = this.queue.some((entry) => entry.source === 'voice');
    this.setDraft(
      [...this.queue.map((entry) => entry.text), this.draft.trim()]
        .filter(Boolean)
        .join('\n\n'),
      voice ? 'voice' : this.source
    );
    this.queue = [];
  }

  private renderQueue(): unknown {
    return this.queue.map(
      (entry, index) =>
        html`<div class="turn" data-testid="agent-queued">
          <div class="eyebrow">You · next</div>
          <p class="words" .textContent=${entry.text}></p>
          <p class="meta">
            ${
              this.needsDecision
                ? 'Will be sent after your decision.'
                : 'Will be sent when this reply finishes.'
            }
            <button
              class="link"
              type="button"
              aria-label="Take back: ${preview(entry.text)}"
              @click=${() => {
                this.queue = this.queue.filter((_, at) => at !== index);
                this.setDraft(
                  [entry.text, this.draft.trim()].filter(Boolean).join('\n\n'),
                  entry.source === 'voice' ? 'voice' : this.source
                );
                this.input?.focus();
              }}
            >
              Take back
            </button>
          </p>
        </div>`
    );
  }

  // --- a workspace that starts while the person writes ------------------------

  private onPrepare = (): void => {
    void (async () => {
      if (!this.access) await this.loadAccess();
      this.prepare();
    })();
  };

  /**
   * Ask the server to start the workspace of a new conversation now. The
   * server decides whether there is room; without one, Send starts it.
   */
  private prepare(): void {
    const { access } = this;
    if (
      this.conversationId ||
      this.asked ||
      this.sending ||
      this.offline ||
      !access?.available ||
      !access.model_id ||
      Date.now() - this.preparedAt < PREPARE_EVERY_MS
    )
      return;
    // The words may start a conversation meanwhile; the account must be the same.
    const { scope } = this;
    this.preparedAt = Date.now();
    this.preparing = recordRead<{ workspace_id: string | null }>(
      '/agent/workspace',
      undefined,
      { model_id: access.model_id }
    )
      .then((ready) => {
        if (scope === this.scope) this.workspace = ready.workspace_id ?? '';
      })
      .catch(() => undefined)
      .finally(() => {
        this.preparing = null;
      });
  }

  /** The waiting workspace, taken once by the first message. */
  private async takeWorkspace(): Promise<string> {
    if (this.preparing)
      await Promise.race([
        this.preparing,
        new Promise((resolve) => window.setTimeout(resolve, PREPARE_GRACE_MS)),
      ]);
    const { workspace } = this;
    this.workspace = '';
    this.preparedAt = 0;
    return workspace;
  }

  /** Bring the conversation back after a full page load, without focus. */
  private restore(kept: KeptThread): void {
    this.conversationId = kept.conversation;
    this.formOf = this.refill =
      typeof kept.form === 'string' && /^[0-9a-f-]{32,36}$/iu.test(kept.form)
        ? kept.form
        : '';
    if (kept.open) {
      this.open = true;
      void this.loadAccess();
    }
    void this.follow();
  }

  private get working(): boolean {
    const events = this.events;
    // A turn left open by a run that is gone is over, whatever it says.
    if (events && TERMINAL.has(events.state) && !this.awaitingSnapshot)
      return false;
    return !!(
      this.awaitingSnapshot ||
      events?.pending_turn ||
      events?.state === 'working' ||
      events?.state === 'starting'
    );
  }

  private get needsDecision(): boolean {
    return (
      !!this.events?.holds.some((hold) => hold.status === 'held') ||
      ['preview', 'awaiting'].includes(this.events?.plan?.status ?? '')
    );
  }

  /** Only a status leaves the panel. An idle runtime is also called waiting. */
  private reportStatus = (): void => {
    const message = last(this.events?.messages);
    const reply =
      message?.answer && message.status === 'completed' ? message.id : '';
    if (reply && this.open && !document.hidden && this.stream.following)
      this.seenReply = reply;
    const status: AgentStatus = this.needsDecision
      ? 'decision'
      : this.sending || this.working
        ? 'working'
        : reply && this.seenReply !== reply
          ? 'unread'
          : 'idle';
    if (this.reportedStatus === status) return;
    this.reportedStatus = status;
    this.dispatchEvent(new CustomEvent('agent-status', { detail: status }));
  };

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
    let taken = false;
    if (detail.fresh) taken = this.startFresh(detail.text ?? '', detail.source);
    // A draft replaces an empty draft, never a different one.
    else if (detail.text && (!this.draft.trim() || this.draft === detail.text))
      this.setDraft(detail.text, detail.source ?? 'typed');
    const dialog = detail.dialog;
    if (dialog?.isConnected && dialog.open) {
      // Preserve the step, selections and unsaved form while the panel owns focus.
      const display = dialog.style.display;
      dialog.modal.activateExternal();
      dialog.style.display = 'none';
      this.restoreSetup = () => {
        dialog.style.display = display;
        dialog.modal.deactivateExternal();
        this.restoreSetup = undefined;
      };
    }
    void this.show();
    if (detail.trigger) this.returnFocus = detail.trigger;
    if (detail.send) void this.sendAsked(detail, taken);
  }

  /** Send words whose Send was pressed outside the panel. */
  private async sendAsked(detail: AskDetail, taken: boolean): Promise<void> {
    const generation = this.generation;
    const text = detail.text?.trim() ?? '';
    // Only this attempt counts, not equal words that were sent before.
    this.accepted = '';
    if (taken && text) {
      this.asked = { text, source: this.source };
      if (!this.access) await this.accessRead;
      if (generation === this.generation && detail.current?.() !== false) {
        // The words stay as the draft when the agent cannot take them.
        this.asked = null;
        await this.send();
      } else if (generation === this.generation) this.asked = null;
    }
    detail.settled?.(taken && !!text && this.accepted === text);
  }

  /**
   * A new conversation for words from Find or Start. The open thread keeps
   * running and stays under Sessions; its unsent words are set aside with
   * it, so they can be put back. When the set-aside list is full nothing is
   * replaced: the new words are refused with a notice instead.
   */
  private startFresh(text: string, source: InputSource = 'typed'): boolean {
    this.releaseQueue();
    this.recall();
    if (!this.keepAside(text)) return false;
    this.dictation?.cancel();
    this.generation++;
    this.sending = false;
    this.revising = '';
    this.requestId = this.requestText = '';
    this.newConversation();
    this.setDraft(text, source);
    return true;
  }

  /**
   * Set the current unsent words aside before they are replaced.
   *
   * @param incoming The words about to take the field.
   * @returns False when the list is full and the field must stay as it is.
   */
  private keepAside(incoming: string): boolean {
    const text = this.draft.trim();
    if (!text || text === incoming.trim()) return true;
    const entry: SetAside = {
      text: this.draft,
      source: this.source,
      conversationId: this.conversationId,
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
    if (entry.conversationId !== this.conversationId) this.releaseQueue();
    const rest = this.setAside.filter((e) => e !== entry);
    const current: SetAside = {
      text: this.draft,
      source: this.source,
      conversationId: this.conversationId,
    };
    this.setAside =
      current.text.trim() && !rest.some((e) => sameAside(e, current))
        ? [current, ...rest]
        : rest;
    this.notice = '';
    if (entry.conversationId !== this.conversationId) {
      this.dictation?.cancel();
      this.generation++;
      this.sending = false;
      this.revising = '';
      this.requestId = this.requestText = '';
      this.stopFollowing();
      this.events = null;
      this.conversationId = entry.conversationId;
      void this.follow();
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
  async show(): Promise<void> {
    if (!this.open) {
      this.returnFocus = (document.activeElement as HTMLElement) ?? null;
      this.open = true;
    }
    this.accessRead = this.loadAccess();
    void this.accessRead.then(() => {
      if (this.open) this.prepare();
    });
    if (this.conversationId) void this.follow();
    await this.updateComplete;
    (
      this.input ?? this.renderRoot.querySelector<HTMLElement>('.icon')
    )?.focus();
  }

  /** Close keeps the thread and the draft. */
  close(): void {
    this.open = this.requestingAccess = false;
    this.watchDay();
    if (!this.working && !this.needsDecision && !this.sending)
      this.stopFollowing();
    this.restoreSetup?.();
    this.returnFocus?.focus?.();
    this.returnFocus = null;
  }

  private reset(): void {
    keepThread(null);
    stopFill();
    stopFormWatch();
    this.formOf = this.refill = '';
    this.closedForms = new Set();
    this.blockedOffer = null;
    this.restoreSetup?.();
    this.returnFocus = null;
    this.seenReply = '';
    this.sending = false;
    this.revising = '';
    this.stopFollowing();
    this.stopClock();
    this.asked = null;
    this.queue = [];
    this.accepted = this.workspace = '';
    this.inFlight = null;
    this.preparedAt = 0;
    this.preparing = null;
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
    this.watchDay();
  }

  private setPush(on: boolean): void {
    document.documentElement.style.setProperty(
      '--console-agent-push',
      on ? PANEL_WIDTH + 'px' : '0px'
    );
  }

  /** The day's amount is used up. All but another answer still works. */
  private get resting(): boolean {
    return !!this.access && closedForToday(this.access);
  }

  /** Read again later what a new day, a raised limit or an own model opens. */
  private watchDay(): void {
    if (this.dayTimer !== null) window.clearTimeout(this.dayTimer);
    this.dayTimer = null;
    if (!this.open || !this.resting) return;
    this.dayTimer = window.setTimeout(
      () => void this.loadAccess(true),
      DAY_CHECK_MS
    );
  }

  /**
   * Read what this person may use now. The amounts shown come from here only.
   *
   * @param again Later reads keep the focus and the allowance hint.
   */
  private async loadAccess(again = false): Promise<void> {
    const generation = this.generation;
    // Equal reads share one request: do not join one from before the change.
    if (again) await this.accessRead;
    if (generation !== this.generation) return;
    const read = ++this.accessReads;
    try {
      const [access, profile] = await Promise.all([
        recordRead<AgentAccess>('/agent/eligibility'),
        this.person
          ? Promise.resolve(null)
          : getUserProfile().catch(() => null),
      ]);
      // A write in between lets two reads overlap: the newer answer stays.
      if (generation !== this.generation || read < this.accessShown) return;
      this.accessShown = read;
      if (
        [
          'instance_off',
          'no_access',
          'rollout',
          'admins_only',
          'old_console',
        ].includes(access.reason)
      ) {
        this.events = null;
        this.conversationId = '';
        this.stopFollowing();
      }
      const opened = again && !!this.access?.available;
      this.access = access;
      this.loadError = '';
      this.watchDay();
      if (!opened) void this.loadAllowance(access, generation);
      if (profile) this.person = memberName(profile);
      await this.updateComplete;
      if (!again && this.shadowRoot?.activeElement?.matches('.icon')) {
        (
          this.input ??
          this.renderRoot.querySelector<HTMLElement>(
            '[data-testid=agent-ask-access]'
          )
        )?.focus();
      }
    } catch (error) {
      if (generation !== this.generation || read < this.accessShown) return;
      this.watchDay();
      const status = (error as { status?: number }).status;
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
          ? 'This sign-in cannot start a conversation. Sign in to the console in a browser, or ask an account admin to review your role.'
          : 'Could not load Preloop agent.';
    }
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

  private async follow(): Promise<void> {
    if (!this.conversationId || !this.isConnected) return;
    if (!this.sync && this.account)
      this.sync = new SessionSync(
        this.account,
        'thread-' + this.conversationId,
        (hint) => {
          if (hint.revision !== this.events?.revision) void this.refresh();
        },
        () => void this.refresh()
      );
    await this.refresh();
  }

  private stopFollowing(): void {
    this.readNumber++;
    this.awaitingSnapshot = this.stopping = this.sentHere = false;
    this.lostReads = 0;
    this.sync?.close();
    this.sync = null;
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
  }

  /** Read the snapshot; on a gap or reconnect this is the whole catch-up. */
  async refresh(): Promise<void> {
    const id = this.conversationId;
    if (!id) return;
    const read = ++this.readNumber;
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
    try {
      const next = await recordRead<AgentEvents>(eventsPath(id));
      if (read !== this.readNumber || id !== this.conversationId) return;
      const answering = this.working;
      this.awaitingSnapshot = false;
      this.lostReads = 0;
      if (!this.sending || next.turns > (this.events?.turns ?? 0))
        this.asked = null;
      this.events = mergeEvents(this.events, next);
      // What the turn cost, or why it was refused, changes today's amounts.
      if (answering && !this.working && this.open) void this.loadAccess(true);
      // The other form is gone: the card's own button opens this one now.
      if (this.blockedOffer && !formInProgress()) this.blockedOffer = null;
      this.carryOver();
      void this.goThere();
      void this.fillAgain();
    } catch (error) {
      if (read !== this.readNumber) return;
      const status = (error as { status?: number }).status;
      if (status === 404 || status === 403 || status === 401) {
        // Access lost or thread gone: clear it, keep the draft.
        this.events = null;
        this.conversationId = '';
        this.stopFollowing();
        this.asked = null;
        this.releaseQueue();
        this.notice = 'This conversation is no longer available.';
        return;
      }
      this.lostReads++;
    }
    void this.sendQueued();
    if (
      this.open ||
      this.queue.length ||
      this.working ||
      this.needsDecision ||
      !this.events
    )
      this.timer = window.setTimeout(
        () => void this.refresh(),
        !this.working
          ? 8000
          : Date.now() - this.turnStarted < FAST_READS_FOR_MS
            ? FAST_READ_MS
            : 1500
      );
    else this.stopFollowing();
  }

  private messageKey(message: AgentMessage): string {
    return String(message.turn);
  }

  // --- suggested pages and drafts --------------------------------------------

  /**
   * Open a suggested page or draft after a deliberate press. The snapshot is
   * read again first: the same suggestion must still be the latest one for
   * this person's current access. An open form is never replaced, and the
   * shell checks the route and the form's permission once more.
   */
  private openSuggestion(
    suggestion: AgentSuggestion,
    form = false
  ): Promise<void> {
    return this.openOffer(suggestion, (fresh) => {
      if (!form) return checkSuggestion(last(fresh.messages)?.suggestion);
      const offered = (fresh.forms ?? [])
        .map(checkForm)
        .find((item) => item?.id === suggestion.id);
      return offered ? formSuggestion(offered) : null;
    });
  }

  private openStep(step: AgentStep, revision: string): Promise<void> {
    return this.openOffer(stepSuggestion(step, revision), (fresh) => {
      const guide = checkGuide(fresh.guide);
      const found = guide?.steps.find(
        (item) => item.id === step.id && item.state === 'open'
      );
      return guide && found ? stepSuggestion(found, guide.revision) : null;
    });
  }

  private async openOffer(
    suggestion: AgentSuggestion,
    find: (fresh: AgentEvents) => AgentSuggestion | null,
    unasked = false,
    replace?: HTMLElement | null
  ): Promise<void> {
    const id = suggestion.id;
    const conversation = this.conversationId;
    const generation = this.generation;
    const scope = this.scope;
    if (this.suggestions[id] === 'checking' || !conversation) return;
    this.suggestions = { ...this.suggestions, [id]: 'checking' };
    this.notice = '';
    this.blockedOffer = null;
    let outcome: OpenOutcome | 'changed' = 'failed';
    try {
      const fresh = await recordRead<AgentEvents>(eventsPath(conversation));
      if (
        generation !== this.generation ||
        conversation !== this.conversationId ||
        scope !== this.scope
      )
        return;
      this.events = mergeEvents(this.events, fresh);
      const current = find(fresh);
      if (
        !current ||
        current.id !== id ||
        current.revision !== suggestion.revision
      )
        outcome = 'changed';
      else outcome = await this.openChecked(current, scope, replace);
    } catch {
      outcome = 'failed';
    }
    if (generation !== this.generation || scope !== this.scope) return;
    this.opened(suggestion, outcome, unasked, (blocking) => {
      void this.openOffer(suggestion, find, false, blocking);
    });
  }

  /** Leave another form only after the person chose to replace it. */
  private async openChecked(
    current: AgentSuggestion,
    scope: string,
    replace?: HTMLElement | null
  ): Promise<OpenOutcome> {
    const { form } = destinationOf(current);
    if (replace === undefined) {
      // The step's own form, back with the person's draft: they go to it.
      const own =
        form && this.formOf === current.id ? restoredForm(form) : null;
      const object = own?.dataset.agentObject;
      if (
        own &&
        (!object || Object.values(current.chosen ?? {}).includes(object))
      ) {
        own.scrollIntoView({ block: 'nearest' });
        own.querySelector<HTMLElement>('[data-agent-field]')?.focus();
        return 'opened';
      }
      if (formInProgress(document, form)) return 'busy';
    } else if (!(await leaveForm(replace, form))) return 'busy';
    if (form) this.formOf = current.id;
    const outcome = await requestOpen(current, scope);
    // A page that did not load keeps the id: a reload brings the form back.
    if (outcome === 'busy' || outcome === 'denied') this.formOf = '';
    return outcome;
  }

  /** Say what came of opening it, and what the person can do about it. */
  private opened(
    suggestion: AgentSuggestion,
    outcome: OpenOutcome | 'changed',
    unasked: boolean,
    replace: (blocking: HTMLElement | null) => void
  ): void {
    const { id } = suggestion;
    const spec = destinationOf(suggestion);
    const next = { ...this.suggestions };
    if (outcome === 'opened') next[id] = 'opened';
    else delete next[id];
    this.suggestions = next;
    if (outcome === 'busy') {
      // Said on the screen at once, also when nobody pressed a button.
      const blocking = blockingDialog();
      this.blockedOffer = {
        label: spec.label,
        replace: () => replace(blocking),
      };
      this.stream.resume();
      return;
    }
    const unloaded = outcome === 'failed' && !!page('route-load-error');
    if (outcome === 'failed' && !unloaded) this.formOf = '';
    // A move nobody pressed fails quietly: the card with its button stays.
    this.notice = unloaded
      ? spec.form
        ? 'This page did not load. Reload it to go on with this draft.'
        : 'This page did not load. Reload it to try again.'
      : unasked
        ? ''
        : {
            opened: '',
            changed: 'This suggestion changed. Ask again.',
            denied: 'You cannot open this here. Ask an admin about access.',
            failed: 'Could not open this. Try again.',
          }[outcome];
    if (outcome === 'opened' && spec.form) this.follows(suggestion, spec.form);
    // Show the opened page or form; the push layout keeps both in view.
    if (outcome === 'opened' && this.layout !== 'push') {
      this.returnFocus = null;
      this.close();
    }
  }

  /** Keep the card true while the form is open, and once it is closed. */
  private follows(suggestion: AgentSuggestion, form: string): void {
    const { id } = suggestion;
    const { generation } = this;
    const closed = new Set(this.closedForms);
    closed.delete(id);
    this.closedForms = closed;
    this.formOf = id;
    watchForm(form, () => {
      if (generation !== this.generation) return;
      this.formOf = '';
      // The server may have the record of a save: it is asked first.
      void this.refresh().then(() => {
        if (generation !== this.generation) return;
        const { [id]: _gone, ...rest } = this.suggestions;
        this.suggestions = rest;
        this.closedForms = new Set([...this.closedForms, id]);
      });
    });
    window.setTimeout(() => {
      if (generation !== this.generation || this.formOf !== id) return;
      const spec = destinationOf(suggestion);
      const left = unfilled().map((name) => spec.fields[name].label);
      if (left.length)
        this.notice = `Not filled in: ${left.join(', ')}. The form has another entry there, or the value is not in its list.`;
    }, UNFILLED_AFTER_MS);
  }

  /**
   * After a reload the page may open the form again, with what is stored in
   * it. The values of the step it was opened for go back in, unless the form
   * brought back the person's own draft: that one stays as it is. When the
   * form did not come back, the person reads where the values still are.
   */
  private async fillAgain(): Promise<void> {
    const id = this.refill;
    const { events, generation } = this;
    if (!id || !events) return;
    this.refill = '';
    const guide = checkGuide(events.guide);
    const step = guide?.steps.find(
      (item) => item.id === id && item.state === 'open'
    );
    const found =
      guide && step
        ? stepSuggestion(step, guide.revision)
        : checkSuggestion(last(events.messages)?.suggestion);
    const form = found?.id === id ? destinationOf(found).form : undefined;
    if (!found || !form) {
      this.formOf = '';
      return;
    }
    const root = await mounted(
      () => openForm(form) ?? restoredForm(form),
      REFILL_WAIT_MS
    );
    if (generation !== this.generation || this.formOf !== id) return;
    const object = root?.dataset.agentObject;
    if (
      !root ||
      (object && !Object.values(found.chosen ?? {}).includes(object))
    ) {
      this.formOf = '';
      this.notice =
        'The form closed when the page reloaded. Its values are still on the card. Open it from there to fill them in again.';
      return;
    }
    if (!root.dataset.agentRestored)
      startFill(found.destination, found.draft, found.chosen);
    this.suggestions = { ...this.suggestions, [id]: 'opened' };
    this.follows(found, form);
  }

  /** Open a page the person named. No turn is used and no model answers. */
  private async openNamed(
    asked: AgentSuggestion,
    replace?: HTMLElement | null
  ): Promise<void> {
    const { generation, scope } = this;
    this.notice = '';
    this.blockedOffer = null;
    const outcome = await this.openChecked(asked, scope, replace).catch(
      (): OpenOutcome => 'failed'
    );
    if (generation !== this.generation || scope !== this.scope) return;
    if (outcome === 'opened') this.setDraft('', 'typed');
    this.opened(
      asked,
      outcome,
      false,
      (blocking) => void this.openNamed(asked, blocking)
    );
  }

  /**
   * Go where the person's own words asked to go, once, when the answer to a
   * turn sent from this view arrives. A form the answer is about opens too,
   * where the panel stays beside it: the answer and the screen then say the
   * same. Never after a reload and never in another
   * view. Over another open form the person chooses first.
   */
  private async goThere(): Promise<void> {
    const events = this.events;
    const turn = last(events?.messages);
    if (!this.sentHere || !events || !turn || this.working) return;
    if (turn.status === 'pending') return;
    this.sentHere = false;
    // A stopped turn moves nothing.
    if (turn.status === 'interrupted') return;
    if (!this.open || document.hidden) return;
    const guide = checkGuide(events.guide);
    const step = guide?.steps.find((item) => item.state === 'open');
    if (guide && step && this.goes(step)) {
      if (step.destination === 'page.documentation') return;
      await this.openOffer(
        stepSuggestion(step, guide.revision),
        (fresh) => {
          const now = checkGuide(fresh.guide);
          const found = now?.steps.find((item) => item.id === step.id);
          return now && found?.state === 'open'
            ? stepSuggestion(found, now.revision)
            : null;
        },
        true
      );
      return;
    }
    const suggestion = checkSuggestion(turn.suggestion);
    if (!suggestion || !this.goes(suggestion) || step) return;
    await this.openOffer(
      suggestion,
      (fresh) => checkSuggestion(last(fresh.messages)?.suggestion),
      true
    );
  }

  /** Without a press: when asked to, or when nothing has to be covered. */
  private goes(offer: { move?: boolean; opens?: boolean }): boolean {
    return !!(offer.move || (offer.opens && this.layout === 'push'));
  }

  /**
   * The next step can continue in the form that is still open: connecting
   * GitHub returns to the tracker form. Its values go in, marked, without
   * another press. Nothing opens and nothing is sent.
   */
  private carryOver(): void {
    const guide = checkGuide(this.events?.guide);
    const step = guide?.steps.find((item) => item.state === 'open');
    const before = guide?.steps.find(
      (item) => item.position === (step?.position ?? 0) - 1
    );
    if (!step || before?.state !== 'done' || this.carried.has(step.id)) return;
    const form = formName(destinationOf(step).form);
    if (!form || form !== formName(destinationOf(before).form)) return;
    this.carried.add(step.id);
    startFill(step.destination, step.fields, step.chosen);
  }

  // --- composing and sending -------------------------------------------------

  private setDraft(text: string, source: InputSource): void {
    this.draft = text;
    this.source = source;
  }

  private get blocked(): string {
    const events = this.events;
    if (this.offline) return 'You are offline. Your draft stays here.';
    if (this.conversationId && this.access?.model_changed)
      return 'The default model changed. Start a new conversation.';
    if (events && events.turns + this.queue.length >= events.max_turns)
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
    // On a used-up day a page still opens from the words that name it.
    const asked = this.resting && !dryRun ? pageAsked(draft) : null;
    if (asked) return this.openNamed(asked);
    if (!text || !this.access?.available || this.blocked) return;
    if (this.working || this.sending) {
      // One prompt at a time reaches the agent, in the order they were sent.
      this.queue = [...this.queue, { text, source: this.source }];
      this.setDraft('', 'typed');
      this.notice = '';
      this.stream.resume();
      return;
    }
    // The field is free for the next words at once. A second press sends nothing.
    const { generation, source } = this;
    this.inFlight = { text: draft, source };
    this.setDraft('', 'typed');
    const sent = await this.deliver(text, source);
    if (generation === this.generation && !sent) this.recall();
  }

  /** Put words the server did not take back, ahead of any newer ones. */
  private recall(): void {
    const { inFlight } = this;
    if (!inFlight) return;
    this.inFlight = null;
    const voice = inFlight.source === 'voice';
    this.setDraft(
      [inFlight.text, this.draft.trim()].filter(Boolean).join('\n\n'),
      voice ? 'voice' : this.source
    );
  }

  /** Send one message now. False when the server did not take it. */
  private async deliver(text: string, source: InputSource): Promise<boolean> {
    const { access } = this;
    if (!access) return false;
    if (text !== this.requestText || !this.requestId) {
      this.requestId = crypto.randomUUID();
      this.requestText = text;
      this.requestWorkspace = null;
    }
    const generation = this.generation;
    this.sending = true;
    this.accepted = '';
    this.asked = { text, source };
    this.stopClock();
    this.stream.resume();
    this.notice = '';
    const body = {
      message: text,
      model_id: access.model_id,
      request_id: this.requestId,
      input_source: source,
    };
    try {
      if (!this.conversationId) {
        // A retry names the same workspace, so it is the same message there.
        const workspace = (this.requestWorkspace ??=
          await this.takeWorkspace());
        if (generation !== this.generation) return false;
        const started = await recordRead<{ id: string }>(
          '/agent/conversations',
          undefined,
          workspace ? { ...body, workspace_id: workspace } : body
        );
        if (generation !== this.generation) return false;
        this.conversationId = started.id;
        if (this.access === access && access.model_changed)
          this.access = { ...access, model_changed: false };
      } else {
        await recordRead(
          '/agent/conversations/' +
            encodeURIComponent(this.conversationId) +
            '/messages',
          undefined,
          body
        );
        if (generation !== this.generation) return false;
      }
      this.accepted = text;
      this.inFlight = null;
      this.requestId = this.requestText = '';
      this.awaitingSnapshot = this.sentHere = true;
      this.stream.resume();
      await this.follow();
      if (generation !== this.generation) return true;
      this.sync?.post('send', this.events?.revision ?? '');
      return true;
    } catch (error) {
      if (generation !== this.generation) return false;
      this.asked = null;
      this.refused(error, access);
    } finally {
      if (generation === this.generation) this.sending = false;
    }
    return false;
  }

  /** Say why a turn was refused, and read again what may have changed. */
  private refused(error: unknown, access: AgentAccess): void {
    // A refused or raced draft stays, word for word.
    const status = (error as { status?: number }).status;
    const message = error instanceof Error ? error.message : '';
    this.notice =
      status === 402
        ? 'The built-in model allowance and any prepaid credit cannot cover this turn. Your words are kept.'
        : status === 429
          ? 'Send is held for now, by calls in progress or a rate limit. Your words are kept; try again shortly.'
          : status === 403
            ? withLocalReset(message) || 'Your role does not allow this.'
            : status === 409
              ? message || 'Wait for this reply.'
              : status === 422
                ? message || 'Review your request.'
                : status === 410
                  ? message || 'This conversation can no longer continue.'
                  : 'Could not verify yet. Check again.';
    if (status === 402 && access.model_source === 'built_in') {
      this.allowanceRead++;
      if (this.allowance !== 'spent') this.allowance = 'insufficient';
    }
    if (status && status < 500) void this.loadAccess(true);
    if (status === 409) void this.refresh();
  }

  /**
   * Hand the finished steps back to the agent. The server wrote the message
   * and checks that every step is done. It counts and costs as a turn.
   */
  async continueSteps(): Promise<void> {
    const access = this.access;
    const conversation = this.conversationId;
    if (!access?.available || !conversation || this.blocked) return;
    if (this.working || this.sending) return;
    const generation = this.generation;
    this.sending = true;
    this.asked = { text: CONTINUED, source: 'server' };
    this.stopClock();
    this.notice = '';
    this.continueId ||= crypto.randomUUID();
    try {
      await recordRead(
        '/agent/conversations/' +
          encodeURIComponent(conversation) +
          '/continue',
        undefined,
        { model_id: access.model_id, request_id: this.continueId }
      );
      if (generation !== this.generation) return;
      this.continueId = '';
      this.awaitingSnapshot = this.sentHere = true;
      this.stream.resume();
      await this.follow();
      if (generation !== this.generation) return;
      this.sync?.post('send', this.events?.revision ?? '');
    } catch (error) {
      if (generation !== this.generation) return;
      this.asked = null;
      this.refused(error, access);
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
      detail:
        this.access?.can_sessions === false
          ? 'Pending changes are cancelled.'
          : 'Pending changes are cancelled. The record stays under Sessions.',
      confirmLabel: 'End conversation',
      variant: 'danger',
    });
    if (!ok || id !== this.conversationId) return;
    try {
      await recordRead(
        '/agent/conversations/' + encodeURIComponent(id) + '/end',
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
    this.asked = null;
    this.events = null;
    this.conversationId = '';
    this.notice = '';
    void this.updateComplete.then(() => this.input?.focus());
  }

  private onKeydown = (event: KeyboardEvent): void => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      void this.send();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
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
    const generation = this.generation;
    const words = await this.dictation?.open();
    // A new conversation from Find or Start began meanwhile: late words
    // belong to the earlier draft, never to the new one.
    if (generation !== this.generation) return;
    if (words) {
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
    const windowLink =
      !this.conversationId || access?.can_sessions === false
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
    return html`<div
      class=${this.resting ? 'resting' : 'transcript'}
      role=${this.resting ? 'status' : nothing}
      data-testid="agent-unavailable"
    >
      <p><b>${copy.title}</b></p>
      <p class="meta">${copy.body}</p>
      ${
        copy.action
          ? html`<p><a href=${copy.action.href}>${copy.action.label}</a></p>`
          : nothing
      }
      ${
        ['no_access', 'rollout', 'admins_only'].includes(access.reason)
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
        ${
          this.resting
            ? 'You can still open pages and forms, here and in Find.'
            : 'Use Find or ask to open pages and supported actions directly.'
        }
      </p>
    </div>`;
  }

  private renderTranscript(): unknown {
    const { events, asked } = this;
    if (!events && !asked && this.conversationId)
      return html`<div class="transcript" aria-busy="true">
        <div class="skeleton" style="width:60%"></div>
        <div class="skeleton" style="width:85%"></div>
      </div>`;
    if (!events && !asked)
      return html`<div class="transcript" data-testid="agent-empty">
        <p class="meta">
          Describe the change you want. Review held calls here before anything
          changes.
        </p>
        ${STARTERS.map(
          (text) =>
            html`<button
              class="starter"
              type="button"
              @click=${() => {
                this.setDraft(text, 'typed');
                this.input?.focus();
              }}
            >
              ${text}
            </button>`
        )}
        ${this.renderBlockedOffer()}
      </div>`;
    const guide = events ? checkGuide(events.guide) : null;
    // Unfinished steps follow the conversation, so they stay in reach.
    const later =
      !!guide &&
      guide.turn !== last(events?.messages)?.turn &&
      (guide.canContinue || guide.steps.some((step) => step.state === 'open'));
    return html`<div
      class="transcript"
      role="log"
      aria-live="polite"
      aria-relevant="additions"
    >
      ${events?.messages.map((message) => {
        const open = this.isOpen(events, message);
        return html`<div
          class="turn"
          data-turn=${message.turn}
          aria-busy=${open ? 'true' : 'false'}
        >
          <div class="eyebrow">${speaker(message.input_source)}</div>
          <p class="words" .textContent=${message.text}></p>
          ${this.renderOpening(events, message)}
          ${
            !message.answer
              ? nothing
              : open
                ? // Each part would be read out; the whole answer is, once.
                  html`<p
                    class="answer"
                    aria-live="off"
                    data-testid="agent-answer"
                    .textContent=${message.answer}
                  ></p>`
                : html`<p
                    class="answer"
                    data-testid="agent-answer"
                    .textContent=${message.answer}
                  ></p>`
          }
          ${
            open && !asked
              ? this.renderProgress()
              : !open
                ? this.renderOutcome(events, message)
                : nothing
          }
          ${this.renderVerdicts(events, message)}
          ${guide?.turn === message.turn && !later ? this.renderGuide(guide, !!message.answer) : nothing}
          ${this.renderSuggestion(events, message, guide)}
          ${this.renderForms(events, message)}
        </div>`;
      })}
      ${
        asked
          ? html`<div class="turn" data-testid="agent-asked">
              <div class="eyebrow">${speaker(asked.source)}</div>
              <p class="words" .textContent=${asked.text}></p>
              ${this.renderProgress()}
            </div>`
          : nothing
      }
      ${guide && later ? html`<div class="turn">${this.renderGuide(guide)}</div>` : nothing}
      ${this.renderBlockedOffer()} ${this.renderQueue()}
      ${events ? this.renderActivity(events) : nothing}
    </div>`;
  }

  /** Another form is open: the person keeps it or lets the new one in. */
  private renderBlockedOffer(): unknown {
    const offer = this.blockedOffer;
    if (!offer) return nothing;
    return html`<div
      class="turn"
      role="status"
      data-testid="agent-blocked-offer"
    >
      <p
        class="words"
        .textContent=${`Another form is still open, so “${offer.label}” did not open. Replacing the open form drops what is not saved in it.`}
      ></p>
      <div class="continue">
        <sl-button
          size="small"
          data-testid="agent-keep-form"
          @click=${() => (this.blockedOffer = null)}
          >Keep the open form</sl-button
        >
        <sl-button
          size="small"
          data-testid="agent-replace-form"
          @click=${offer.replace}
          >Replace it</sl-button
        >
      </div>
    </div>`;
  }

  /** Whether the agent still works on this message. */
  private isOpen(events: AgentEvents, message: AgentMessage): boolean {
    return (
      message === last(events.messages) &&
      this.working &&
      ['pending', 'working', 'stopping'].includes(message.status)
    );
  }

  private renderActivity(events: AgentEvents): unknown {
    return html`<preloop-agent-activity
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
        events.notice &&
        events.state !== 'working' &&
        !this.asked &&
        !(events.state === 'starting' && events.progress) &&
        // The card below the conversation says the same about the day.
        !(this.resting && events.notice.includes('midnight UTC'))
          ? html`<p class="meta" role="status">
              ${withLocalReset(events.notice)}
            </p>`
          : nothing
      }`;
  }

  /** Only the latest answered turn may carry a suggestion. */
  private renderSuggestion(
    events: AgentEvents,
    message: AgentMessage,
    guide: AgentGuide | null
  ): unknown {
    if (
      // The agent's steps for this turn already say where to go.
      (guide?.turn === message.turn && guide.steps.length) ||
      message !== last(events.messages) ||
      message.status === 'pending' ||
      events.pending_turn ||
      !(this.access?.available || this.resting)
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

  /** The account's next steps, before the answer that says where to start. */
  private renderOpening(events: AgentEvents, message: AgentMessage): unknown {
    const opening = openingOf(events, message.turn);
    if (!opening) return nothing;
    return html`<agent-opening
      .opening=${opening}
      .opened=${this.suggestions}
      @opening-open=${(event: CustomEvent<string>) => {
        const offer = openingSuggestion(opening, event.detail);
        if (offer)
          void this.openOffer(offer, (fresh) => {
            const now = openingOf(fresh, message.turn);
            return now ? openingSuggestion(now, event.detail) : null;
          });
      }}
    ></agent-opening>`;
  }

  /** Verdict cards, each in the turn that asked. */
  private renderVerdicts(events: AgentEvents, message: AgentMessage): unknown {
    return verdictsOf(events, message.turn).map(
      (verdict) =>
        html`<agent-verdict
          .verdict=${verdict}
          .opening=${this.suggestions}
          @verdict-open=${(event: CustomEvent<number>) => {
            const offer = verdictSuggestion(
              verdict,
              event.detail,
              events.review_scope ?? ''
            );
            if (offer)
              void this.openOffer(offer, (fresh) => {
                const card = verdictsOf(fresh, message.turn).find(
                  (item) => item.id === verdict.id
                );
                return card
                  ? verdictSuggestion(
                      card,
                      event.detail,
                      fresh.review_scope ?? ''
                    )
                  : null;
              });
          }}
        ></agent-verdict>`
    );
  }

  /** Done lines, the step to take now, and Continue after the last one. */
  private renderGuide(guide: AgentGuide, answered = false): unknown {
    if (!this.access?.available && !this.resting && !guide.steps.length)
      return nothing;
    return html`<div data-testid="agent-guide">
      ${guide.steps.map(
        (step) =>
          html`<agent-step
            .step=${step}
            ?answered=${answered && guide.steps.length === 1}
            ?closed=${this.closedForms.has(step.id)}
            state=${this.suggestions[step.id] ?? 'ready'}
            @step-open=${() => void this.openStep(step, guide.revision)}
          ></agent-step>`
      )}
      ${
        guide.expired
          ? html`<p class="meta" data-testid="agent-steps-expired">
              These steps expired after 30 minutes without progress. Ask again
              to continue.
            </p>`
          : nothing
      }
      ${
        guide.canContinue
          ? html`<div class="continue">
              <sl-button
                size="small"
                data-testid="agent-continue"
                ?disabled=${!!this.blocked || this.resting || this.working || this.sending}
                @click=${() => void this.continueSteps()}
                >Continue with the agent</sl-button
              >
              <span class="meta">Counts and costs as one ask.</span>
            </div>`
          : nothing
      }
    </div>`;
  }

  /**
   * Forms the server offers for the latest turn: a change the agent may
   * not make, with the fields the person has to type left empty.
   */
  private renderForms(events: AgentEvents, message: AgentMessage): unknown {
    if (
      message !== last(events.messages) ||
      !(this.access?.available || this.resting)
    )
      return nothing;
    const forms = (events.forms ?? [])
      .map(checkForm)
      .filter((form): form is AgentForm => !!form);
    if (!forms.length) return nothing;
    return html`<div data-testid="agent-forms">
      ${forms.map(
        (form) =>
          html`<agent-suggestion
            .suggestion=${formSuggestion(form)}
            .form=${form}
            state=${this.suggestions[form.id] ?? 'ready'}
            @suggestion-open=${(event: CustomEvent<AgentSuggestion>) =>
              void this.openSuggestion(event.detail, true)}
          ></agent-suggestion>`
      )}
    </div>`;
  }

  private renderFooter(access: AgentAccess): unknown {
    const events = this.events;
    const blocked = this.blocked;
    const ended =
      (this.conversationId && access.model_changed) ||
      (!!events &&
        (events.turns >= events.max_turns ||
          events.state === 'ended' ||
          events.state === 'failed'));
    const remaining =
      access.remaining_usd === null ? null : Number(access.remaining_usd);
    const payer = access.available ? payerCopy(access, this.allowance) : null;
    const showPayer =
      payer &&
      ((!this.conversationId && !blocked) || this.allowance === 'spent');
    const fallback = showPayer ? fallbackCopy(access) : null;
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
        ?disabled=${ended}
        @input=${(e: Event) => {
          this.draft = (e.target as HTMLTextAreaElement).value;
          if (!this.draft) this.source = 'typed';
          else this.prepare();
        }}
        @focus=${() => this.prepare()}
        @keydown=${this.onKeydown}
      ></textarea>
      ${
        showPayer
          ? html`<p class="meta" data-testid="agent-payer">${payer}</p>`
          : nothing
      }
      ${
        fallback
          ? html`<p class="meta" data-testid="agent-model-fallback">
              ${fallback}
              ${
                access.can_choose_model
                  ? html`<a href="/console/models">Open Models</a> to change it.`
                  : 'An account admin can change it.'
              }
            </p>`
          : nothing
      }
      ${
        !fallback &&
        ['spent', 'insufficient'].includes(this.allowance) &&
        access.model_source === 'built_in'
          ? html`<p class="meta" data-testid="agent-model-choice">
              ${
                access.can_choose_model
                  ? html`<a href="/console/models">Open Models</a> to choose
                      your own default model.`
                  : 'Ask an account admin to choose the account’s own default model.'
              }
            </p>`
          : nothing
      }
      ${
        !this.conversationId && this.draft.trim() && !blocked && !this.resting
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
                    review.input_source === 'voice' ? 'voice' : 'typed'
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
          ended
            ? html`<sl-button
                size="small"
                data-testid="agent-new-conversation"
                @click=${() => {
                  this.newConversation();
                  this.prepare();
                }}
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
                ?disabled=${ended}
                @click=${() => void this.dictate()}
              >
                <sl-icon name="mic" aria-hidden="true"></sl-icon>
              </button>`
            : nothing
        }
        ${!ended && access.effective_tools?.includes('preloop_code_mode') && access.effective_tools.includes('preloop_call') ? html`<sl-button size="small" data-testid="agent-dry-run" ?disabled=${!this.draft.trim() || !!blocked || this.resting} @click=${() => void this.send(true)}>Dry run</sl-button>` : nothing}
        <sl-button
          variant=${this.events?.holds.some((h) => h.status === 'held') || ['preview', 'awaiting', 'applying'].includes(events?.plan?.status ?? '') ? 'default' : 'primary'}
          size="small"
          data-testid="agent-send"
          ?disabled=${this.resting ? !pageAsked(this.draft) : !this.draft.trim() || !!blocked || ended}
          @click=${() => void this.send()}
          >Send</sl-button
        >
      </div>
      ${
        access.available && uncappedCopy(access)
          ? html`<p class="meta" data-testid="agent-spend">
              ${uncappedCopy(access)}
            </p>`
          : remaining !== null && spendCopy(access)
            ? html`<p class="meta" data-testid="agent-spend">
                Today: ${spendCopy(access)}
              </p>`
            : nothing
      }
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
          this.conversationId && !ended
            ? html`<button
                class="link jump"
                type="button"
                data-testid="agent-new"
                @click=${() => {
                  this.startFresh('');
                  this.prepare();
                }}
              >
                New conversation
              </button>`
            : nothing
        }
        ${
          events && !this.stream.following
            ? html`<button
                class="link jump"
                type="button"
                @click=${() => this.stream.resume()}
              >
                ${jumpToLatestLabel(
                  this.stream.newSince(events.messages, (m) =>
                    this.messageKey(m)
                  ),
                  'message'
                )}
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
    else if (!access && this.asked) body = this.renderTranscript();
    else if (!access)
      body = html`<div class="transcript" aria-busy="true">
        <div class="skeleton" style="width:70%"></div>
        <div class="skeleton"></div>
        <div class="skeleton"></div>
      </div>`;
    else if (!access.available && !this.resting && !this.conversationId)
      body = this.renderUnavailable(access);
    else
      body = html`${this.renderTranscript()}
      ${access.available ? nothing : this.renderUnavailable(access)}
      ${access.available || this.resting ? this.renderFooter(access) : nothing}`;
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
        <span class="spoken" role="status" data-testid="agent-step"
          >${this.announced}</span
        >
      </aside>
      ${
        this.open &&
        this.requestingAccess &&
        access &&
        ['no_access', 'rollout', 'admins_only'].includes(access.reason)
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
