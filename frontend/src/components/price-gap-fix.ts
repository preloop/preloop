import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { isTokenRefresh, tokenSubject } from '../api';
import { consoleHref } from '../console-route-aliases';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import { listPriceGaps, PriceGapError, type PriceGap } from '../price-gap-api';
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

/**
 * The one target for `alias` among the server's gaps for this person.
 *
 * @param alias - The unpriced model alias.
 * @param gaps - This person's gaps with dismissed ones marked, or the reason
 *   they could not be read.
 * @param back - Where the price editor returns to.
 */
export function priceGapTarget(
  alias: string,
  gaps: PriceGap[] | 'no_access' | 'unknown',
  back: string
): PriceGapTarget {
  if (gaps === 'no_access' || gaps === 'unknown') return { kind: gaps };
  const id = `price:${alias}`;
  const gap = gaps.find((g) => g.id === id);
  // Not an open gap for this person now: say so, link nowhere.
  if (!gap) return { kind: 'closed' };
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
  return {
    kind: 'inbox',
    href: consoleHref('/console/inbox?item=' + encodeURIComponent(id)),
    reason: reasonOf(gap),
  };
}

// One read shared by every Fix price on the page, per person and scope.
let shared: {
  subject: string | null;
  at: number;
  promise: Promise<PriceGap[] | 'no_access' | 'unknown'>;
} | null = null;
const FRESH_MS = 30_000;

/** Every Fix price on the page asks again, through one shared read. */
const RETRY_EVENT = 'price-gap-fix-retry';

/** Forget the shared read: a gap was dismissed, restored or priced. */
export function forgetPriceGapTargets(): void {
  shared = null;
}

if (typeof window !== 'undefined') {
  window.addEventListener(INBOX_CHANGED_EVENT, forgetPriceGapTargets);
  window.addEventListener('auth-change', (event) => {
    if (!isTokenRefresh(event)) forgetPriceGapTargets();
  });
}

function readGaps(): Promise<PriceGap[] | 'no_access' | 'unknown'> {
  const subject = tokenSubject(localStorage.getItem('accessToken'));
  if (shared && shared.subject === subject && Date.now() - shared.at < FRESH_MS)
    return shared.promise;
  const promise = listPriceGaps({ includeDismissed: true }).catch(
    (error: unknown) =>
      error instanceof PriceGapError && error.status === 403
        ? ('no_access' as const)
        : ('unknown' as const)
  );
  const entry = { subject, at: Date.now(), promise };
  shared = entry;
  // A failed read is not kept: the next Fix price asks again.
  void promise.then((result) => {
    if (result === 'unknown' && shared === entry) shared = null;
  });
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
      button.link:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
    `,
  ];

  private readonly reload = (): void => void this.resolve();

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.addEventListener('auth-change', this.reload);
    window.addEventListener(RETRY_EVENT, this.reload);
  }

  disconnectedCallback(): void {
    window.removeEventListener(INBOX_CHANGED_EVENT, this.reload);
    window.removeEventListener('auth-change', this.reload);
    window.removeEventListener(RETRY_EVENT, this.reload);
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
    this.target = null;
    const gaps = await readGaps();
    if (generation !== this.generation) return;
    this.target = priceGapTarget(
      this.alias,
      gaps,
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
