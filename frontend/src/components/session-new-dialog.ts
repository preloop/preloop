/**
 * New session: choose an agent this person may control, then write the first
 * message. The composer's own start picker offers the agent's directories,
 * and its first send starts the session (`start_new_session`).
 *
 * Opening the dialog never writes and never takes control. Nothing is sent
 * until Send. The new session is opened only once the server names it; until
 * then the dialog says it is waiting and offers Check delivery instead of a
 * blind retry, so a lost response never starts a second session.
 */
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { getAccountAgents } from '../api';
import type { ManagedAgentSummary } from '../types';
import { TALK_MESSAGE_SENT_EVENT } from './talk-composer';
import './talk-composer';

export const NEW_SESSION_WAITING =
  'Waiting for the new session. Check delivery before retrying.';
export const NEW_SESSION_NO_TARGET =
  'No agent you can control can start a new session.';

/** Agents a person may start a session on: control on, new sessions offered. */
export function canStartSession(agent: ManagedAgentSummary): boolean {
  return (
    agent.control_enabled !== false &&
    agent.supports_new_session !== false &&
    !['suspended', 'decommissioned', 'disabled'].includes(agent.lifecycle_state)
  );
}

type Composer = HTMLElement & {
  checkDelivery(): Promise<void>;
  focusInput(): void;
};

@customElement('session-new-dialog')
export class SessionNewDialog extends LitElement {
  /** The agent offered first, usually the current session's. */
  @property() agentId = '';
  @property({ type: Boolean, reflect: true }) open = false;

  @state() private agents: ManagedAgentSummary[] = [];
  @state() private loading = false;
  @state() private failed = false;
  @state() private selected = '';
  @state() private waiting = false;
  private reads: AbortController | null = null;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      sl-dialog {
        --width: 36rem;
      }
      sl-dialog::part(footer) {
        border-top: 1px solid var(--console-hairline);
      }
      label {
        display: block;
        font-weight: 600;
        margin-bottom: 4px;
      }
      select {
        width: 100%;
        min-height: var(--sl-input-height-small);
        font: inherit;
        color: var(--sl-input-color);
        background: var(--sl-input-background-color);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-border-radius-medium);
        padding: 0 var(--sl-spacing-small);
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        margin: 6px 0 12px;
      }
      .status {
        margin: 12px 0 0;
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
      @media (max-width: 767px), (pointer: coarse) {
        select {
          min-height: 44px;
        }
        sl-button {
          --sl-input-height-small: 44px;
        }
      }
      @media (max-width: 767px) {
        sl-dialog::part(panel) {
          width: 100%;
          max-width: 100%;
          height: 100dvh;
          max-height: 100dvh;
          border-radius: 0;
        }
      }
    `,
  ];

  /** Open on a direct gesture. Reads the permitted agents, writes nothing. */
  show(): void {
    this.open = true;
    this.waiting = false;
    this.selected = this.agentId;
    void this.loadAgents();
  }

  hide(): void {
    this.open = false;
    this.reads?.abort();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.reads?.abort();
  }

  private async loadAgents(): Promise<void> {
    this.reads?.abort();
    const reads = new AbortController();
    this.reads = reads;
    this.loading = true;
    this.failed = false;
    try {
      const page = await getAccountAgents(
        { status: 'active', limit: 50 },
        reads.signal
      );
      if (reads.signal.aborted) return;
      this.agents = page.items.filter(canStartSession);
      if (!this.agents.some((agent) => agent.id === this.selected))
        this.selected = this.agents[0]?.id ?? '';
    } catch {
      if (!reads.signal.aborted) this.failed = true;
    } finally {
      if (!reads.signal.aborted) this.loading = false;
    }
  }

  private get agent(): ManagedAgentSummary | null {
    return this.agents.find((agent) => agent.id === this.selected) ?? null;
  }

  private onSent = (event: Event): void => {
    const detail = (
      event as CustomEvent<{ response?: { target_session_id?: unknown } }>
    ).detail;
    const id = detail?.response?.target_session_id;
    if (typeof id === 'string' && id) {
      this.waiting = false;
      this.dispatchEvent(
        new CustomEvent('session-started', {
          detail: { sessionId: id },
          bubbles: true,
          composed: true,
        })
      );
      this.hide();
      return;
    }
    this.waiting = true;
  };

  private renderBody(): unknown {
    if (this.loading && !this.agents.length)
      return html`<p class="meta" role="status">Loading agents…</p>`;
    if (this.failed)
      return html`<p role="alert">
        Agents could not load.
        <sl-button size="small" @click=${() => void this.loadAgents()}
          >Retry</sl-button
        >
      </p>`;
    if (!this.agents.length)
      return html`<p class="meta" data-testid="new-session-empty">
        ${NEW_SESSION_NO_TARGET}
      </p>`;
    const agent = this.agent;
    return html`<label for="new-session-agent">Agent</label>
      <select
        id="new-session-agent"
        data-testid="new-session-agent"
        ?disabled=${this.waiting}
        @change=${(event: Event) => {
          this.selected = (event.target as HTMLSelectElement).value;
        }}
      >
        ${this.agents.map(
          (item) =>
            html`<option
              value=${item.id}
              ?selected=${item.id === this.selected}
            >
              ${item.display_name}
            </option>`
        )}
      </select>
      <p class="meta">
        Choose a directory available on this agent, then write the first
        message. Sending takes control until you release it.
      </p>
      ${
        agent
          ? html`<talk-composer
              data-testid="new-session-composer"
              .agent=${agent}
              .sessionId=${null}
              sourceContext="session-new"
              @talk-message-sent=${this.onSent}
            ></talk-composer>`
          : nothing
      }
      ${
        this.waiting
          ? html`<p
              class="status"
              role="status"
              data-testid="new-session-waiting"
            >
              ${NEW_SESSION_WAITING}
              <sl-button
                size="small"
                @click=${() =>
                  void (
                    this.renderRoot.querySelector(
                      'talk-composer'
                    ) as Composer | null
                  )?.checkDelivery()}
                >Check delivery</sl-button
              >
            </p>`
          : nothing
      }`;
  }

  render(): unknown {
    return html`<sl-dialog
      label="New session"
      ?open=${this.open}
      @sl-after-hide=${(event: Event) => {
        if (event.target !== event.currentTarget) return;
        this.hide();
        this.dispatchEvent(new Event('session-new-closed'));
      }}
    >
      ${this.open ? this.renderBody() : nothing}
      <sl-button slot="footer" size="small" @click=${() => this.hide()}
        >Close</sl-button
      >
    </sl-dialog>`;
  }
}

/** The event name a started session is announced with. */
export const SESSION_STARTED_EVENT = 'session-started';
export { TALK_MESSAGE_SENT_EVENT };

declare global {
  interface HTMLElementTagNameMap {
    'session-new-dialog': SessionNewDialog;
  }
}
