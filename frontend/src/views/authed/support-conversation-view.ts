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

@customElement('support-conversation-view')
export class SupportConversationView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private data?: {
    status: string;
    page: string;
    messages: { sequence: number; role: string; text: string }[];
    delivery_jobs: { id: string; status: string; last_error?: string }[];
  };
  @state() private error = '';
  private generation = 0;
  private release?: () => void;
  @state() private delivery = false;
  @state() private page = 0;
  @state() private busy = false;
  private conversationId = window.location.pathname.split('/').pop() || '';
  connectedCallback(): void {
    super.connectedCallback();
    void consoleSessionReady().then((session) => {
      if (!this.isConnected) return;
      this.release = session?.cache.onDispose(() => {
        ++this.generation;
        this.data = undefined;
        this.error = 'Unavailable in this scope.';
      });
      void this.load();
    });
  }
  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.release?.();
    this.generation++;
    this.data = undefined;
  }
  private async request(action?: string) {
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/support/operator/conversations/${encodeURIComponent(this.conversationId)}${action ? '/actions' : ''}`,
      {
        cache: 'no-store',
        method: action ? 'POST' : 'GET',
        ...(action
          ? {
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ action, event_id: randomUuid() }),
            }
          : {}),
      }
    );
    if (!response.ok)
      throw new Error(
        response.status === 403
          ? 'Only the configured support operator can open this conversation.'
          : 'Conversation unavailable or operator delivery needs attention.'
      );
    return response.json();
  }
  private async load(action?: string) {
    if (this.busy) return;
    const generation = ++this.generation;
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
    this.error = '';
    try {
      this.busy = true;
      if (action) await this.request(action);
      if (generation !== this.generation) return;
      const data = await this.request();
      if (this.isConnected && generation === this.generation) this.data = data;
    } catch (error) {
      if (generation === this.generation) this.data = undefined;
      if (generation === this.generation)
        this.error =
          error instanceof Error ? error.message : 'Support unavailable.';
    } finally {
      this.busy = false;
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
      if (response.status === 403 || response.status === 404)
        this.data = undefined;
      if (!response.ok)
        throw new Error(
          'Only definitively failed deliveries can be retried. Reconcile uncertain sends first.'
        );
      await this.load();
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Retry unavailable.';
    } finally {
      this.busy = false;
    }
  }
  render() {
    if (isNewConsole()) {
      const data = this.data;
      const messages = data?.messages ?? [];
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
                  <sl-button @click=${() => this.load()}>Retry</sl-button>`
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
                  ${
                    this.delivery
                      ? html`
                          <h2>Operator delivery</h2>
                          ${
                            data.delivery_jobs.length
                              ? data.delivery_jobs.map(
                                  (job) =>
                                    html`<article>
                                      ${job.status} ${job.last_error}
                                      ${job.status === 'failed' ? html`<sl-button size="small" ?disabled=${this.busy} @click=${() => this.retryDelivery(job.id)}>Retry delivery</sl-button>` : nothing}
                                    </article>`
                                )
                              : 'No deliveries yet.'
                          }
                        `
                      : html`
                          ${
                            messages.length
                              ? messages.slice(this.page, this.page + 25).map(
                                  (message) =>
                                    html`<article>
                                      <strong>${message.role}</strong>
                                      <p>${message.text}</p>
                                    </article>`
                                )
                              : html`<p>No messages have arrived.</p>`
                          }
                          ${
                            messages.length > 25
                              ? html`<sl-button
                                    ?disabled=${!this.page}
                                    @click=${() => (this.page -= 25)}
                                    >Previous</sl-button
                                  >
                                  <sl-button
                                    ?disabled=${this.page + 25 >= messages.length}
                                    @click=${() => (this.page += 25)}
                                    >Next</sl-button
                                  >`
                              : nothing
                          }
                        `
                  }
                `
              : this.error
                ? nothing
                : html`<sl-skeleton></sl-skeleton>`
          }
        </main>`;
    }
    return html`<view-header
        headerText="Support conversation"
        description=${isNewConsole() ? 'Replies stay in the linked private thread.' : ''}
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
