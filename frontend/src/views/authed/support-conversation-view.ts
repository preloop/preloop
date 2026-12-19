import { consoleSessionReady } from '../../console-session';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { isNewConsole } from '../../utils/console-preferences';
import { REST_API_PREFIX } from '../../api-path';
import { confirmDialog } from '../../components/confirm-dialog';
import { randomUuid } from '../../utils/random-uuid';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { ConsoleStatus } from '../../controllers/console-status';
import { fetchWithAuth } from '../../api';
import '../../components/view-header';

import './settings/settings-list';
import { CONSOLE_PAGE_SIZE } from '../../console-paging';
import { formatLocalDateTime } from '../../utils/date';

interface Message {
  sequence: number;
  role: string;
  text: string;
  created_at?: string;
  delivery_status?: string;
}
interface Delivery {
  id: string;
  status: string;
  last_error?: string;
  created_at?: string;
}
interface Conversation {
  status: string;
  page: string;
  messages: Message[];
  delivery_jobs: Delivery[];
  next_cursor?: string | null;
}

@customElement('support-conversation-view')
export class SupportConversationView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private data?: Conversation;
  private controller?: AbortController;
  @state() private totals?: { messages: number; delivery_jobs: number };
  @state() private countFailed = false;
  private seen = new Set<string>();
  @state() private error = '';
  private generation = 0;
  private release?: () => void;
  private expired = false;
  @state() private delivery = false;
  @state() private busy = false;
  private conversationId = window.location.pathname.split('/').pop() || '';
  connectedCallback(): void {
    super.connectedCallback();
    const generation = this.generation;
    void consoleSessionReady().then((session) => {
      if (!this.isConnected || generation !== this.generation) return;
      this.expired = false;
      this.release = session?.cache.onDispose(() => {
        this.expired = true;
        this.reset();
        this.error = 'Unavailable in this scope.';
      });
      void this.load();
    });
  }
  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.release?.();
    this.reset();
  }

  private reset(): void {
    this.generation++;
    this.controller?.abort();
    this.data = this.totals = undefined;
    this.countFailed = this.delivery = this.busy = false;
    this.seen.clear();
  }

  private async request(action?: string, cursor?: string, count = false) {
    const query = new URLSearchParams({ limit: String(CONSOLE_PAGE_SIZE) });
    if (cursor) query.set('cursor', cursor);
    const suffix = action
      ? '/actions'
      : !isNewConsole()
        ? ''
        : count
          ? '?count_only=true'
          : '?' + query;
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/support/operator/conversations/${encodeURIComponent(this.conversationId)}${suffix}`,
      {
        cache: 'no-store',
        signal: this.controller?.signal,
        method: action ? 'POST' : 'GET',
        ...(action
          ? {
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ action, event_id: randomUuid() }),
            }
          : {}),
      }
    );
    if (!response.ok) {
      if (this.controller?.signal.aborted) throw new Error();
      throw Object.assign(
        new Error(
          response.status === 403
            ? 'Only the configured support operator can open this conversation.'
            : 'Conversation unavailable or operator delivery needs attention.'
        ),
        { status: response.status }
      );
    }
    return response.json();
  }

  private async count(generation: number): Promise<void> {
    this.countFailed = false;
    try {
      const result = await this.request(undefined, undefined, true);
      if (generation !== this.generation) return;
      if (
        !Number.isInteger(result.messages) ||
        !Number.isInteger(result.delivery_jobs)
      )
        throw new Error();
      this.totals = result;
    } catch (error) {
      if (generation !== this.generation) return;
      if ([401, 403, 404].includes((error as { status: number }).status)) {
        this.reset();
        this.error = 'Unavailable in this scope.';
      } else this.countFailed = true;
    }
  }

  private async load(action?: string, more = false) {
    if (this.busy || this.expired) return;
    const cursor = more ? this.data?.next_cursor : null;
    if (more && !cursor) return;
    const generation = this.generation;
    if (action && isNewConsole()) {
      const title = (
        {
          takeover: 'Take over',
          resume: 'Return to assistant',
          close: 'Close',
          reopen: 'Reopen',
        } as Record<string, string>
      )[action];
      if (
        !(await confirmDialog({
          title,
          message: 'Change who answers this private conversation?',
          confirmLabel: title,
          variant: 'primary',
        })) ||
        generation !== this.generation
      )
        return;
    }
    if (generation !== this.generation || this.busy) return;
    if (!more) {
      this.controller?.abort();
      this.controller = new AbortController();
      this.generation++;
      this.totals = undefined;
      this.seen.clear();
      this.countFailed = false;
    }
    const version = this.generation;
    this.error = '';
    try {
      this.busy = true;
      if (action) await this.request(action);
      if (version !== this.generation) return;
      const data: Conversation = await this.request(
        undefined,
        cursor || undefined
      );
      if (!this.isConnected || version !== this.generation) return;
      if (
        data.next_cursor &&
        (data.next_cursor === cursor || this.seen.has(data.next_cursor))
      )
        throw new Error(
          'History could not be continued. Refresh the conversation.'
        );
      if (cursor && this.data) {
        this.seen.add(cursor);
        data.messages = [
          ...new Map(
            [...this.data.messages, ...data.messages].map((m) => [
              m.sequence,
              m,
            ])
          ).values(),
        ];
        data.delivery_jobs = [
          ...new Map(
            [...this.data.delivery_jobs, ...data.delivery_jobs].map((job) => [
              job.id,
              job,
            ])
          ).values(),
        ];
      }
      this.data = data;
      // Only a service returning a continuation field advertises a count.
      // An older service can only show the private projection it returned.
      if (isNewConsole() && !more && 'next_cursor' in data)
        void this.count(version);
    } catch (error) {
      if (version !== this.generation) return;
      if (
        !more ||
        [401, 403, 404].includes((error as { status: number }).status)
      ) {
        this.data = this.totals = undefined;
        this.controller?.abort();
      }
      this.error =
        error instanceof Error ? error.message : 'Support unavailable.';
    } finally {
      if (version === this.generation) this.busy = false;
    }
  }
  private async retryDelivery(jobId: string): Promise<void> {
    if (
      isNewConsole() &&
      (!this.data?.delivery_jobs.some(
        (job) => job.id === jobId && job.status === 'failed'
      ) ||
        this.busy)
    )
      return;
    const generation = this.generation;
    try {
      this.busy = true;
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/support/operator/conversations/${encodeURIComponent(this.conversationId)}/deliveries/${encodeURIComponent(jobId)}/retry`,
        { method: 'POST' }
      );
      if (generation !== this.generation) return;
      this.busy = false;
      if ([401, 403, 404].includes(response.status)) {
        this.data = this.totals = undefined;
        this.controller?.abort();
      }
      if (!response.ok)
        throw new Error(
          'Only definitively failed deliveries can be retried. Reconcile uncertain sends first.'
        );
      await this.load();
    } catch (error) {
      if (generation === this.generation)
        this.error =
          error instanceof Error ? error.message : 'Retry unavailable.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private entry(item: Message | Delivery) {
    return html`<article class="entry-body" tabindex="-1" data-row-focus>
      ${
        'sequence' in item
          ? html`<strong>${item.role}</strong>
              ${item.delivery_status ? html`<span class="muted"> · ${item.delivery_status}</span>` : nothing}
              <p>${item.text}</p>`
          : html`<strong>${item.status}</strong> ${item.last_error}
              ${item.status === 'failed' ? html`<sl-button size="small" ?disabled=${this.busy} @click=${() => this.retryDelivery(item.id)}>Retry delivery</sl-button>` : nothing}`
      }
      ${item.created_at ? html`<small>${formatLocalDateTime(item.created_at)}</small>` : nothing}
    </article>`;
  }

  private history(data: Conversation) {
    const label = this.delivery ? 'deliveries' : 'messages';
    const rows = this.delivery
      ? data.delivery_jobs
      : data.messages.map((m) => ({ ...m, id: String(m.sequence) }));
    const total = this.delivery
      ? this.totals?.delivery_jobs
      : this.totals?.messages;
    return html`
      ${this.delivery ? html`<h2>Operator delivery</h2>` : nothing}
      ${
        this.countFailed
          ? html`<p role="alert">
              Could not verify the total.
              <sl-button
                size="small"
                @click=${() => this.count(this.generation)}
                >Retry count</sl-button
              >
            </p>`
          : nothing
      }
      ${
        rows.length || data.next_cursor
          ? html` <p role="status">
                ${rows.length}${total === undefined ? '' : ' of ' + total}
                ${label}
              </p>
              ${
                rows.length <= 20 && !data.next_cursor
                  ? rows.map((item) => this.entry(item))
                  : html`<settings-window
                      .label=${label}
                      .rows=${rows}
                      .count=${total === undefined ? undefined : { matched: total, total }}
                      .present=${(row: (Message | Delivery) & { id: string }) => ({ id: row.id, content: this.entry(row) })}
                      .more=${!!data.next_cursor}
                      .fetching=${this.busy}
                      @load-more=${() => this.load(undefined, true)}
                    ></settings-window>`
              }`
          : html`<p>
              ${this.delivery ? 'No deliveries yet.' : 'No messages have arrived.'}
            </p>`
      }
    `;
  }

  render() {
    if (isNewConsole()) {
      const data = this.data;
      return html`<view-header
          headerText="Support conversation"
          description="Replies stay in the linked private thread."
        >
          ${data ? html`<sl-button size="small" slot="main-column" variant="primary" ?disabled=${this.busy} @click=${() => this.load('takeover')}>Take over</sl-button>` : nothing}
        </view-header>
        <main class="conversation">
          ${
            this.error
              ? html`<p role="alert">${this.error}</p>
                  ${this.expired ? nothing : html`<sl-button @click=${() => this.load()}>Retry</sl-button>`}`
              : nothing
          }
          ${
            data
              ? html`
                  <p role="status">${data.page} · ${data.status}</p>
                  <div class="controls">
                    <sl-button
                      size="small"
                      ?disabled=${this.busy}
                      aria-pressed=${!this.delivery}
                      @click=${() => (this.delivery = false)}
                      >Messages</sl-button
                    >
                    <sl-button
                      size="small"
                      ?disabled=${this.busy}
                      aria-pressed=${this.delivery}
                      @click=${() => (this.delivery = true)}
                      >Delivery</sl-button
                    >
                    <sl-button
                      size="small"
                      ?disabled=${this.busy}
                      @click=${() => this.load()}
                      >Refresh</sl-button
                    >
                    <details>
                      <summary>More</summary>
                      ${Object.entries({ resume: 'Return to assistant', close: 'Close', reopen: 'Reopen' }).map(([id, label]) => html`<sl-button size="small" ?disabled=${this.busy} @click=${() => this.load(id)}>${label}</sl-button>`)}
                    </details>
                  </div>
                  ${this.history(data)}
                `
              : this.error
                ? nothing
                : html`<div aria-busy="true">
                    <sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton
                    ><settings-window
                      loading
                      label="messages"
                    ></settings-window>
                  </div>`
          }
        </main>`;
    }
    return html`<view-header
        headerText="Support conversation"
        description=""
      ></view-header>
      <main>
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}${
          this.data
            ? html`<p role="status">${this.data.page} · ${this.data.status}</p>
                <p>
                  Reply in the private Mattermost thread after taking over.
                  These actions require the configured support operator account.
                </p>
                ${['takeover', 'resume', 'close', 'reopen'].map((action) => html`<sl-button @click=${() => void this.load(action)}>${{ takeover: 'Take over', resume: 'Return to assistant', close: 'Close', reopen: 'Reopen' }[action]}</sl-button>`)}<sl-button
                  @click=${() => void this.load()}
                  >Refresh</sl-button
                >${this.data.messages.map(
                  (message) =>
                    html`<article>
                      <strong>${message.role}</strong>
                      <p>${message.text}</p>
                    </article>`
                )}
                <h2>Operator delivery</h2>
                ${this.data.delivery_jobs.map((job) => html`<p>${job.status}${job.last_error ? `: ${job.last_error}` : ''}${job.status === 'failed' ? html`<sl-button @click=${() => void this.retryDelivery(job.id)}>Retry delivery</sl-button>` : nothing}</p>`)}`
            : this.error
              ? html`<sl-button @click=${() => this.load()}>Retry</sl-button>`
              : html`<p role="status">Loading conversation…</p>`
        }
      </main>`;
  }
  static styles = css`
    :host {
      display: block;
    }
    .conversation {
      border: var(--console-card-border);
      background: var(--console-surface);
      border-radius: var(--sl-border-radius-large);
      padding: var(--sl-spacing-medium);
    }
    @media (max-width: 767px), (pointer: coarse) {
      .conversation sl-button::part(base),
      .conversation summary {
        min-height: 44px;
      }
    }
    .conversation > p {
      white-space: normal;
    }
    .conversation > p[role='status'] {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    .conversation article {
      padding-block: var(--sl-spacing-medium);
      border-color: var(--console-hairline);
    }
    .conversation .controls {
      padding-bottom: var(--sl-spacing-small);
      border-bottom: 1px solid var(--console-hairline);
    }
    .controls {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
    }
    .controls summary {
      cursor: pointer;
    }
    .controls [aria-pressed='true']::part(base) {
      background: var(--console-hover-tint);
    }
    main {
      overflow-wrap: anywhere;
      max-width: 60rem;
      padding: 1.5rem;
    }
    article {
      border-bottom: 1px solid var(--sl-color-neutral-200);
    }
    p {
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }
    sl-button {
      margin: 0.25rem;
    }
  `;
}
