import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  changeStep,
  type ConsolePlan,
  type PlanStep,
} from '../console-plan-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { stepWords } from '../utils/plan-catalogue';

const LIMIT = 1000;

function day(at: string | null | undefined): string {
  if (!at) return '';
  const date = new Date(at);
  return Number.isNaN(date.getTime())
    ? ''
    : date.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}

/**
 * Hand back: the owner of a step another member gave them returns it with
 * a reason. It changes who holds that one step and nothing else; the
 * giver gets it back in their Inbox and nobody's access changes.
 */
@customElement('plan-handback')
export class PlanHandback extends LitElement {
  @property({ attribute: false }) step?: PlanStep;
  @property({ type: Boolean }) open = false;
  @state() private reason = '';
  @state() private error = '';
  @state() private saving = false;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      sl-dialog::part(panel) {
        max-width: 520px;
      }
      label {
        display: block;
        font-weight: 600;
        margin-bottom: var(--sl-spacing-x-small);
      }
      textarea {
        width: 100%;
        min-height: 96px;
        box-sizing: border-box;
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: 8px 10px;
        resize: vertical;
      }
      textarea[aria-invalid='true'] {
        border-color: var(--sl-color-danger-600);
      }
      .need,
      .consequence,
      .from {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin: 0 0 var(--sl-spacing-medium);
        overflow-wrap: anywhere;
      }
      .consequence {
        margin: var(--sl-spacing-medium) 0 0;
      }
      .error {
        color: var(--sl-color-danger-600);
        margin-top: var(--sl-spacing-small);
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
    if (changed.has('step') || (changed.has('open') && this.open)) {
      if (changed.has('step')) this.reason = '';
      this.error = '';
    }
  }

  private close(): void {
    this.dispatchEvent(new CustomEvent('plan-dialog-close', { bubbles: true }));
  }

  private async submit(): Promise<void> {
    const step = this.step;
    if (!step || this.saving) return;
    const text = this.reason.trim();
    if (!text) {
      this.error = 'Enter a reason.';
      this.renderRoot.querySelector('textarea')?.focus();
      return;
    }
    if (text.length > LIMIT) {
      this.error = 'Keep the reason under 1000 characters.';
      return;
    }
    this.saving = true;
    this.error = '';
    try {
      const plan: ConsolePlan = await changeStep(step.key, {
        action: 'hand_back',
        revision: step.revision ?? 1,
        reason: text,
      });
      if (!this.open || this.step !== step) return;
      this.reason = '';
      this.dispatchEvent(
        new CustomEvent('plan-saved', { detail: plan, bubbles: true })
      );
    } catch (error) {
      if (!this.open || this.step !== step) return;
      const status = (error as { status?: number }).status;
      // Keep the reason so a retry sends the same text.
      this.error =
        status === 409
          ? 'This step changed. Review it again.'
          : status === 403
            ? 'This step is no longer yours.'
            : status === 422
              ? (error as Error).message || 'Enter a reason.'
              : 'Could not hand the step back.';
      if (status === 409 || status === 403)
        this.dispatchEvent(new CustomEvent('plan-stale', { bubbles: true }));
    } finally {
      this.saving = false;
    }
  }

  render() {
    const step = this.step;
    const giver = step?.assigned?.by ?? 'the person who gave it';
    return html`<sl-dialog
      label="Hand back"
      ?open=${this.open}
      @sl-initial-focus=${(event: Event) => {
        event.preventDefault();
        this.renderRoot.querySelector('textarea')?.focus();
      }}
      @sl-request-close=${(event: CustomEvent) => {
        if ((event.target as Element).localName !== 'sl-dialog') return;
        if (this.saving) event.preventDefault();
        else this.close();
      }}
    >
      ${
        step
          ? html`<p class="need">
                <strong>${stepWords(step).title}</strong> ·
                ${stepWords(step).need}
              </p>
              ${
                step.assigned?.by
                  ? html`<p class="from">
                      Handed to you by
                      ${step.assigned.by}${
                        day(step.assigned.at)
                          ? ` on ${day(step.assigned.at)}`
                          : ''
                      }.
                    </p>`
                  : nothing
              }
              <label for="reason">Reason</label>
              <textarea
                id="reason"
                maxlength=${LIMIT}
                aria-invalid=${this.error === 'Enter a reason.' ? 'true' : 'false'}
                aria-describedby="handback-error"
                .value=${this.reason}
                @input=${(e: Event) => {
                  this.reason = (e.target as HTMLTextAreaElement).value;
                  if (this.error === 'Enter a reason.') this.error = '';
                }}
              ></textarea>
              ${
                this.error
                  ? html`<div class="error" id="handback-error" role="alert">
                      ${this.error}
                    </div>`
                  : nothing
              }
              <p class="consequence">
                ${giver} gets this step back in their Inbox with your reason.
                Your access stays the same.
              </p>`
          : nothing
      }
      <sl-button slot="footer" ?disabled=${this.saving} @click=${this.close}
        >Cancel</sl-button
      >
      <sl-button
        slot="footer"
        variant="primary"
        ?disabled=${!this.reason.trim()}
        ?loading=${this.saving}
        @click=${this.submit}
        >Hand back</sl-button
      >
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'plan-handback': PlanHandback;
  }
}
