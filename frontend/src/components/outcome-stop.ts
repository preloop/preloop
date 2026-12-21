import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  stopTracking,
  type ConsoleOutcomes,
  type OutcomeChoice,
} from '../console-plan-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { outcomeTitle } from '../utils/plan-catalogue';

/** What stays when an outcome stops being tracked, per outcome. */
export const WHAT_STAYS: Record<OutcomeChoice, string> = {
  approve: 'The server, its rule and its connection stay as they are.',
  review: 'The review flow, its tracker and its runs stay as they are.',
  govern: 'Agents, machines and their rules stay as they are.',
  automate: 'Flows, their triggers and their runs stay as they are.',
  team: 'People, agents, flows, rules and budgets stay as they are.',
};

/**
 * Stop tracking: remove one chosen outcome. It undoes exactly what
 * Continue did. Nothing that was set up changes, and choosing it again
 * brings back the plan's owners, skip reasons and history.
 */
@customElement('outcome-stop')
export class OutcomeStop extends LitElement {
  @property() choice?: OutcomeChoice;
  /** The selection revision the editor saw. */
  @property() revision = '';
  @property() account = '';
  /** Handed steps that leave their owners' Inbox when the plan goes. */
  @property({ type: Number }) handed = 0;
  @property({ type: Boolean }) open = false;
  @state() private error = '';
  @state() private saving = false;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      sl-dialog::part(panel) {
        max-width: 560px;
      }
      p {
        margin: 0 0 var(--sl-spacing-medium);
        overflow-wrap: anywhere;
      }
      .again {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .error {
        color: var(--sl-color-danger-600);
      }
      @media (max-width: 767px) {
        sl-dialog::part(panel) {
          width: 100vw;
          max-width: 100vw;
          height: 100dvh;
          max-height: 100dvh;
          border-radius: 0;
        }
        sl-dialog::part(footer) {
          position: sticky;
          bottom: 0;
          background: var(--sl-panel-background-color);
        }
        sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
    `,
  ];

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('open') && this.open) this.error = '';
  }

  private close(): void {
    this.dispatchEvent(
      new CustomEvent('outcome-stop-close', { bubbles: true })
    );
  }

  private async confirm(): Promise<void> {
    const choice = this.choice;
    if (!choice || this.saving) return;
    this.saving = true;
    this.error = '';
    try {
      const saved = await stopTracking(choice, this.revision);
      if (!this.open || this.choice !== choice) return;
      this.dispatchEvent(
        new CustomEvent<ConsoleOutcomes>('outcome-stopped', {
          detail: saved,
          bubbles: true,
        })
      );
    } catch (error) {
      if (!this.open || this.choice !== choice) return;
      const status = (error as { status?: number }).status;
      this.error =
        status === 409
          ? 'Your plan changed. Review it again.'
          : status === 403
            ? 'Only an admin can change account setup.'
            : 'Could not stop tracking. Try again.';
      if (status === 409 || status === 404)
        this.dispatchEvent(
          new CustomEvent('outcome-stop-stale', { bubbles: true })
        );
    } finally {
      this.saving = false;
    }
  }

  render() {
    const choice = this.choice;
    return html`<sl-dialog
      label=${choice ? `Stop tracking ${outcomeTitle(choice)}?` : 'Stop tracking'}
      ?open=${this.open}
      @sl-request-close=${(event: CustomEvent) => {
        if ((event.target as Element).localName !== 'sl-dialog') return;
        if (this.saving) event.preventDefault();
        else this.close();
      }}
    >
      ${
        choice
          ? html`<p>
                Its plan leaves Home for everyone in
                ${this.account || 'this account'}.
              </p>
              <p>Nothing you set up changes. ${WHAT_STAYS[choice]}</p>
              <p class="again">
                You can choose it again on this page. Owners and skip reasons
                come back with it.
                ${
                  this.handed
                    ? `${this.handed} handed ${this.handed === 1 ? "step leaves its owner's" : "steps leave their owners'"} Inbox.`
                    : ''
                }
              </p>
              ${
                this.error
                  ? html`<p class="error" role="alert">${this.error}</p>`
                  : nothing
              }`
          : nothing
      }
      <sl-button slot="footer" ?disabled=${this.saving} @click=${this.close}
        >Cancel</sl-button
      >
      <sl-button
        slot="footer"
        variant="danger"
        outline
        ?loading=${this.saving}
        @click=${this.confirm}
        >Stop tracking</sl-button
      >
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'outcome-stop': OutcomeStop;
  }
}
