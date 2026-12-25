import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { isTokenRefresh } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { consoleHref } from '../console-route-aliases';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import { currentConsoleSession } from '../console-session';
import {
  PRICE_GAP_PAGE,
  PriceGapError,
  readPriceGaps,
  type PriceGap,
} from '../price-gap-api';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';
import consoleStyles from '../styles/console-styles.css?inline';

/**
 * Where "Fix price" for one unpriced alias may lead, as the server allows it
 * for this person. Never a model search: an alias is not proof of a model.
 */
export type PriceGapTarget =
  | { kind: 'editor'; href: string }
  | { kind: 'inbox'; href: string; reason: string }
  | { kind: 'dismissed'; href: string }
  | { kind: 'closed' }
  | { kind: 'no_access' }
  | { kind: 'unknown' };

/** Why a gap has no one-step editor, in one sentence. */
function reasonOf(gap: PriceGap): string {
  switch (gap.cause) {
    case 'id_absent':
      return 'These requests name no model record you can open.';
    case 'unavailable':
      return 'The model these requests used is not available to you.';
    case 'ambiguous':
      return 'More than one provider or model answers to this alias.';
    case 'built_in':
      return 'A built-in model shared by the instance; an admin prices it.';
    default:
      return 'An admin with model access can set this price.';
  }
}

/** What the server said about one alias for this person. */
export type PriceGapAnswer = PriceGap | null | 'no_access' | 'unknown';

/**
 * The Inbox address of one price notice. The exact item id also travels as
 * the search, so the Inbox reads that one notice even when the account has
 * more gaps than its first page holds.
 */
function inboxItemHref(id: string): string {
  const params = new URLSearchParams();
  // An exact price id is a valid search at any alias length the server keeps.
  params.set('q', id);
  params.set('item', id);
  return consoleHref('/console/inbox?' + params.toString());
}

/**
 * The one target for `alias`, from the server's answer for that exact alias.
 *
 * @param alias - The unpriced model alias.
 * @param answer - This alias's gap with its dismissal marked, null when the
 *   server answered that it has no open gap, or why it could not be read.
 *   An array is the older whole-list shape and is searched for the alias.
 * @param back - Where the price editor returns to.
 */
export function priceGapTarget(
  alias: string,
  answer: PriceGapAnswer | PriceGap[],
  back: string
): PriceGapTarget {
  if (answer === 'no_access' || answer === 'unknown') return { kind: answer };
  const id = `price:${alias}`;
  const gap = Array.isArray(answer)
    ? (answer.find((g) => g.id === id) ?? null)
    : answer;
  // Not an open gap for this person now: say so, link nowhere.
  if (!gap || gap.id !== id) return { kind: 'closed' };
  if (gap.dismissed)
    return { kind: 'dismissed', href: consoleHref('/console/inbox') };
  if (gap.editor.available && gap.editor.ai_model_id)
    return {
      kind: 'editor',
      href: consoleHref(
        `/console/models/${encodeURIComponent(gap.editor.ai_model_id)}` +
          `?pricing=edit&back=${encodeURIComponent(back)}`
      ),
    };
  return { kind: 'inbox', href: inboxItemHref(id), reason: reasonOf(gap) };
}

/**
 * The login, membership and delegation identify the reader. The shell
 * replaces its cache when scope or permissions change.
 */
const scopeIds = new WeakMap<object, number>();
let nextScopeId = 1;
function scopeKey(): string {
  const cache = currentConsoleSession()?.cache;
  let scopeId = 0;
  if (cache) {
    let known = scopeIds.get(cache);
    if (known === undefined) {
      known = nextScopeId++;
      scopeIds.set(cache, known);
      // Scope or rights moved: drop every answer and clear shown links now.
      // The shell installs the next session right after disposing this
      // one, so the new ask waits one microtask to be keyed to it.
      cache.onDispose(() => {
        forgetPriceGapTargets();
        queueMicrotask(() => window.dispatchEvent(new Event(RETRY_EVENT)));
      });
    }
    scopeId = known;
  }
  return `${getConsoleReaderIdentity() ?? ''}|${scopeId}`;
}

/** Answers are kept this long for one person and scope, never longer. */
const FRESH_MS = 30_000;

/**
 * Answers per alias for one person, scope and epoch. Any change of either
 * starts an empty store: no answer, link or name crosses it.
 */
interface AnswerStore {
  key: string;
  controller: AbortController;
  answers: Map<string, { at: number; promise: Promise<PriceGapAnswer> }>;
  waiting: Map<
    string,
    { bytes: number; settle: (answer: PriceGapAnswer) => void }
  >;
  flushing: boolean;
}
let store: AnswerStore | null = null;
let epoch = 0;

/** Every Fix price on the page asks again, through one shared read. */
const RETRY_EVENT = 'price-gap-fix-retry';
const ACCESS_LOST_EVENT = 'price-gap-fix-access-lost';

function settleWaiting(
  target: AnswerStore,
  answer: 'unknown' | 'no_access'
): void {
  for (const [alias, { settle }] of target.waiting) {
    target.answers.delete(alias);
    settle(answer);
  }
  target.waiting.clear();
}

/** Forget every answer: a gap was dismissed, restored or priced. */
export function forgetPriceGapTargets(): void {
  epoch++;
  const previous = store;
  store = null;
  if (!previous) return;
  previous.controller.abort();
  settleWaiting(previous, 'unknown');
}

if (typeof window !== 'undefined') {
  window.addEventListener(INBOX_CHANGED_EVENT, forgetPriceGapTargets);
  window.addEventListener('auth-change', (event) => {
    if (!isTokenRefresh(event)) forgetPriceGapTargets();
  });
  // Another tab may have priced, dismissed or restored a gap meanwhile.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') forgetPriceGapTargets();
  });
}

/** The scope and epoch an answer belongs to; compare before showing it. */
function currentTicket(): string {
  return `${scopeKey()}#${epoch}`;
}

/**
 * URLSearchParams serializes to ASCII, so each encoded character is one
 * byte. Reserve the entire fixed part of the HTTP/1.1 origin-form line.
 */
const MAX_ALIAS_CHARS = 255;
const ALIAS_BUDGET =
  4096 -
  `GET ${REST_API_PREFIX}/console/price-gaps?include_dismissed=true HTTP/1.1\r\n`
    .length;

/** Keep the active read in the queue so disposal can settle it immediately. */
function nextAliases(target: AnswerStore): string[] {
  const aliases: string[] = [];
  let remaining = ALIAS_BUDGET;
  for (const [alias, { bytes }] of target.waiting) {
    if (bytes > remaining) break;
    remaining -= bytes;
    aliases.push(alias);
    if (aliases.length === PRICE_GAP_PAGE) break;
  }
  return aliases;
}

/** Storage can change before the corresponding auth event arrives. */
function isCurrent(target: AnswerStore): boolean {
  if (target !== store) return false;
  if (target.key === scopeKey()) return true;
  forgetPriceGapTargets();
  return false;
}

/** One read at a time, including asks that arrive while a read is pending. */
async function flush(target: AnswerStore): Promise<void> {
  // Let every Fix price of this render ask before the read leaves.
  await Promise.resolve();
  while (target.waiting.size && isCurrent(target)) {
    const aliases = nextAliases(target);
    try {
      const page = await readPriceGaps({
        aliases,
        includeDismissed: true,
        // A new scope must never join an identical in-flight GET.
        signal: target.controller.signal,
      });
      if (!isCurrent(target)) return;
      const byId = new Map(page.items.map((gap) => [gap.id, gap]));
      for (const alias of aliases) {
        // Only a complete reply can establish that a gap is closed.
        const answer =
          byId.get(`price:${alias}`) ?? (page.complete ? null : 'unknown');
        if (answer === 'unknown') target.answers.delete(alias);
        target.waiting.get(alias)!.settle(answer);
        target.waiting.delete(alias);
      }
    } catch (error) {
      if (!isCurrent(target)) return;
      // Stop the queue on failure, including rate limits and older servers.
      const denied = error instanceof PriceGapError && error.status === 403;
      settleWaiting(target, denied ? 'no_access' : 'unknown');
      if (denied) {
        // A refusal also withdraws links from earlier successful chunks.
        forgetPriceGapTargets();
        window.dispatchEvent(new Event(ACCESS_LOST_EVENT));
      }
    }
  }
  target.flushing = false;
}

/**
 * The server's answer for one alias, shared by every Fix price that asks for
 * it within {@link FRESH_MS} for the same person, scope and epoch.
 */
export function readPriceGapAnswer(alias: string): Promise<PriceGapAnswer> {
  // An unsupported alias must neither spoil a valid batch nor be sent as
  // a different spelling. Even 255 four-byte scalars fit alone.
  if (
    !alias ||
    alias.length > 2 * MAX_ALIAS_CHARS ||
    [...alias].length > MAX_ALIAS_CHARS ||
    alias.includes('\0')
  )
    return Promise.resolve('unknown');
  const field = new URLSearchParams({ alias });
  // Each field adds one separator, including the one before include_dismissed.
  const bytes = field.toString().length + 1;
  if (bytes > ALIAS_BUDGET || field.get('alias') !== alias)
    return Promise.resolve('unknown');

  const key = scopeKey();
  if (store && store.key !== key) forgetPriceGapTargets();
  if (!store)
    store = {
      key,
      controller: new AbortController(),
      answers: new Map(),
      waiting: new Map(),
      flushing: false,
    };
  const known = store.answers.get(alias);
  if (known && (store.waiting.has(alias) || Date.now() - known.at < FRESH_MS))
    return known.promise;
  const target = store;
  const promise = new Promise<PriceGapAnswer>((resolve) =>
    target.waiting.set(alias, { bytes, settle: resolve })
  );
  target.answers.set(alias, { at: Date.now(), promise });
  if (!target.flushing) {
    target.flushing = true;
    void flush(target);
  }
  return promise;
}

/**
 * "Fix price" for one unpriced alias, resolved by the server for this person:
 * the model's price editor when they may edit that exact record, otherwise
 * the Inbox notice that explains the gap and offers Dismiss for me. It never
 * opens a model search and never asserts a model was deleted.
 */
@customElement('price-gap-fix')
export class PriceGapFix extends LitElement {
  @property() alias = '';
  /** Where the price editor returns to after Save price. */
  @property() back = '';
  /** Link text; the alias is appended when `named` is set. */
  @property() label = 'Fix price';
  @property({ type: Boolean }) named = false;
  /** Also show the one-sentence reason when there is no editor. */
  @property({ type: Boolean }) explain = false;

  @state() private target: PriceGapTarget | null = null;
  /** The person, scope and epoch `target` was answered for. */
  private ticket = '';
  private scoped = false;
  private generation = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: inline;
      }
      .muted {
        color: var(--console-meta-color);
      }
      button.link {
        font: inherit;
        color: var(--sl-color-primary-600);
        background: none;
        border: 0;
        padding: 0;
        cursor: pointer;
        text-decoration: underline;
      }
      /* A named link or note carries an alias that may be one long
         unbroken word: break it anywhere rather than overflow the line. */
      a,
      .muted {
        overflow-wrap: anywhere;
      }
      /* A short action stays on one line beside its reason; a named link
         carries a long alias and must wrap. */
      a.whole {
        white-space: nowrap;
      }
      button.link:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
    `,
  ];

  private readonly reload = (): void => void this.resolve();
  private readonly accessLost = (): void => {
    this.generation++;
    this.target = { kind: 'no_access' };
  };

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.addEventListener('auth-change', this.reload);
    window.addEventListener(RETRY_EVENT, this.reload);
    window.addEventListener(ACCESS_LOST_EVENT, this.accessLost);
    // Shown again (a reopened dialog or list): never keep an answer, or a
    // pending ask, from before; reuse a fresh one only for the same scope.
    if (this.hasUpdated && (!this.target || this.ticket !== currentTicket()))
      void this.resolve();
  }

  disconnectedCallback(): void {
    window.removeEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.removeEventListener('auth-change', this.reload);
    window.removeEventListener(RETRY_EVENT, this.reload);
    window.removeEventListener(ACCESS_LOST_EVENT, this.accessLost);
    this.generation++;
    super.disconnectedCallback();
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (changed.has('alias')) void this.resolve();
  }

  /** Retry: every Fix price on the page reads the server again. */
  private retry(): void {
    forgetPriceGapTargets();
    window.dispatchEvent(new Event(RETRY_EVENT));
  }

  /** Ask the server for this alias's target. */
  async resolve(): Promise<void> {
    const generation = ++this.generation;
    // Nothing of an earlier answer stays on screen while asking again.
    this.target = null;
    if (!this.alias) return;
    // A withdrawn scope is not permission to fall back to an unscoped read.
    if (this.scoped && !currentConsoleSession()) {
      this.target = { kind: 'unknown' };
      return;
    }
    this.scoped = !!currentConsoleSession();
    const pending = readPriceGapAnswer(this.alias);
    const ticket = currentTicket();
    const answer = await pending;
    if (generation !== this.generation || !this.isConnected) return;
    // Only an explicit reload can ask on behalf of the next reader.
    if (ticket !== currentTicket()) {
      this.target = { kind: 'unknown' };
      return;
    }
    this.ticket = ticket;
    this.target = priceGapTarget(
      this.alias,
      answer,
      this.back || location.pathname + location.search
    );
  }

  private text(): string {
    return this.named ? `${this.label} · ${this.alias}` : this.label;
  }

  render(): unknown {
    const t = this.target;
    if (!t)
      return html`<span class="muted" aria-busy="true">${this.text()}</span>`;
    switch (t.kind) {
      case 'editor':
        return html`<a href=${t.href}>${this.text()}</a>`;
      case 'inbox':
        return html`${this.explain ? html`<span>${t.reason}</span> ` : nothing}<a
            class=${this.named ? '' : 'whole'}
            href=${t.href}
            title=${t.reason}
            >${this.named ? `Open in Inbox · ${this.alias}` : 'Open in Inbox'}</a
          >`;
      case 'dismissed':
        return html`<a href=${t.href}
          >${this.named ? `Dismissed for you · ${this.alias}` : 'Dismissed for you'}</a
        >`;
      case 'closed':
        return html`<span class="muted"
          >${this.named ? `${this.alias} · ` : ''}Not among your open price
          gaps</span
        >`;
      case 'no_access':
        return html`<span class="muted"
          >An admin can grant access to spend.</span
        >`;
      default:
        return html`<span class="muted">Could not check this price.</span>
          <button class="link" type="button" @click=${() => this.retry()}>
            Retry
          </button>`;
    }
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'price-gap-fix': PriceGapFix;
  }
}
