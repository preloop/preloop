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

/**
 * Skip step: record why a step can wait. The step stays in order as
 * Skipped with its reason; nothing about the account changes and skipping
 * never satisfies a prerequisite.
 */
@customElement('plan-skip')
export class PlanSkip extends LitElement {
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
      .consequence {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin: 0 0 var(--sl-spacing-medium);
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
    this.saving = true;
    this.error = '';
    try {
      const plan: ConsolePlan = await changeStep(step.key, {
        action: 'skip',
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
      // Keep the text so a retry sends the same reason.
      this.error =
        (error as { status?: number }).status === 409
          ? 'This step changed. Review it again.'
          : (error as { status?: number }).status === 403
            ? 'Only an editor can skip. Contact the plan owner.'
            : 'Could not save your reason.';
      if ((error as { status?: number }).status === 409)
        this.dispatchEvent(new CustomEvent('plan-stale', { bubbles: true }));
    } finally {
      this.saving = false;
    }
  }

  render() {
    const step = this.step;
    return html`<sl-dialog
      label="Skip step"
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
              <label for="reason">Reason</label>
              <textarea
                id="reason"
                maxlength="1000"
                placeholder="Explain why this can wait."
                aria-invalid=${this.error === 'Enter a reason.' ? 'true' : 'false'}
                aria-describedby="skip-error"
                .value=${this.reason}
                @input=${(e: Event) => {
                  this.reason = (e.target as HTMLTextAreaElement).value;
                }}
              ></textarea>
              ${
                this.error
                  ? html`<div class="error" id="skip-error" role="alert">
                      ${this.error}
                    </div>`
                  : nothing
              }
              <p class="consequence">
                The step stays visible as skipped. No settings change.
              </p>`
          : nothing
      }
      <sl-button slot="footer" ?disabled=${this.saving} @click=${this.close}
        >Cancel</sl-button
      >
      <sl-button
        slot="footer"
        variant="primary"
        ?loading=${this.saving}
        @click=${this.submit}
        >${this.error && this.error !== 'Enter a reason.' ? 'Retry' : 'Skip step'}</sl-button
      >
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'plan-skip': PlanSkip;
  }
}
