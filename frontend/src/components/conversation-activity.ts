import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { consoleSessionReady } from '../console-session';
import { formatUsdExact } from '../utils/money';
import consoleStyles from '../styles/console-styles.css?inline';
import './view-header';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';

type Section = 'spend' | 'decisions';
interface Spend {
  requests: number;
  /** Null while a call on the account's own model has no price. */
  measured: string | null;
  /** Null when nothing is reserved: the account's own key pays. */
  reserved: string | null;
}
interface Decisions {
  items: Array<{
    action: string;
    status: string;
    requested_at: string;
    audit_ids: string[];
  }>;
  next_offset: number | null;
}

/** A private thread link must never fall back to an unfiltered account list. */
@customElement('conversation-activity')
export class ConversationActivity extends LitElement {
  @property() section: Section = 'spend';
  @property() conversation = '';
  @state() private result?: Spend | Decisions;
  @state() private error = '';
  private controller?: AbortController;
  private forget?: () => void;
  private offset = 0;

  disconnectedCallback(): void {
    this.clear();
    super.disconnectedCallback();
  }

  private clear(): void {
    this.controller?.abort();
    this.forget?.();
    this.result = undefined;
    this.error = '';
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has('section') || changed.has('conversation'))
      void this.load(0);
  }

  private async load(offset: number): Promise<void> {
    this.clear();
    this.offset = offset;
    const { signal } = (this.controller = new AbortController());
    const session = await consoleSessionReady();
    if (signal.aborted) return;
    if (!session?.enabled || session.cache.disposed || !this.conversation) {
      this.error = 'Conversation unavailable.';
      return;
    }
    this.forget = session.cache.onDispose(() => {
      this.clear();
      this.error = 'Access changed. Check your permissions.';
    });
    try {
      const id = encodeURIComponent(this.conversation);
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/agent/conversations/${id}/${this.section}?offset=${offset}`,
        { signal, cache: 'no-store', passive: true }
      );
      if (signal.aborted) return;
      if (!response.ok) {
        this.error =
          response.status < 500
            ? 'Conversation unavailable.'
            : 'Could not load this conversation.';
        return;
      }
      const result = await response.json();
      if (!signal.aborted) this.result = result;
    } catch {
      if (!signal.aborted) this.error = 'Could not load this conversation.';
    }
  }

  private body() {
    if (this.error)
      return html`<p role="alert">
        ${this.error}
        <button @click=${() => this.load(this.offset)}>Try again</button>
      </p>`;
    if (!this.result) return html`<sl-skeleton aria-busy="true"></sl-skeleton>`;
    if ('measured' in this.result)
      return this.result.requests
        ? html`
            <p>
              Measured spend ·
              <b
                >${
                  this.result.measured === null
                    ? 'Unknown'
                    : formatUsdExact(Number(this.result.measured))
                }</b
              >
            </p>
            ${
              this.result.reserved === null
                ? html`<p>
                    ${
                      this.result.measured === null
                        ? 'The account’s own key pays. At least one call has no price.'
                        : 'The account’s own key pays.'
                    }
                  </p>`
                : html`<p>
                      Still reserved ·
                      <b>${formatUsdExact(Number(this.result.reserved))}</b>
                    </p>
                    <p>
                      Reservations count against your limit until usage is
                      confirmed.
                    </p>`
            }
          `
        : html`<p>No model charges recorded for this conversation.</p>`;
    const { items, next_offset } = this.result;
    return html`
      ${
        items.length
          ? items.map(
              (item) =>
                html`<article>
                  <b>${item.action}</b> · ${item.status}
                  <time datetime=${item.requested_at}
                    >${new Date(item.requested_at).toLocaleString()}</time
                  >
                  ${item.audit_ids.map((id) => html`<a href=${'/console/audit?entry=' + encodeURIComponent(id)}>Audit receipt</a>`)}
                </article>`
            )
          : html`<p>No agent decisions recorded for this conversation.</p>`
      }
      ${this.offset ? html`<button @click=${() => this.load(Math.max(0, this.offset - 50))}>Previous</button>` : nothing}
      ${next_offset !== null ? html`<button @click=${() => this.load(next_offset)}>Next</button>` : nothing}
    `;
  }

  render() {
    const spend = this.section === 'spend';
    return html`<view-header
        headerText=${spend ? 'Spend' : 'Decisions'}
        description="This Preloop agent conversation"
      ></view-header>
      <section>
        ${this.body()}
        ${this.result ? html`<a href=${'/console/flow-conversations/' + encodeURIComponent(this.conversation) + '/talk'}>Open conversation</a>` : nothing}
        <a href=${spend ? '/console/spend' : '/console/inbox/approvals'}
          >${spend ? 'All spend' : 'All approvals'}</a
        >
      </section>`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      section {
        margin: var(--sl-spacing-large);
        padding: var(--sl-spacing-medium);
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        font-size: var(--console-text-body);
      }
      article {
        border-bottom: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-small);
      }
      time {
        display: block;
        color: var(--console-meta-color);
      }
      a,
      button {
        display: inline-flex;
        align-items: center;
        min-height: 44px;
        margin-inline-end: var(--sl-spacing-medium);
        color: var(--console-link-color);
      }
      button {
        font: inherit;
        background: transparent;
        border: 0;
        cursor: pointer;
      }
    `,
  ];
}
