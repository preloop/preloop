import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { collapsedGuideSteps, type ResolvedStep } from '../utils/guide-steps';

export const HIDE_NEXT_STEPS_LABEL = 'Hide Next steps';

/**
 * Next steps on the Overview: a short ranked checklist, not a wizard.
 *
 * Collapsed, it shows the first three open steps (fix, then setup, then
 * grow), each with one line of why and a Skip control. "Show all" adds the
 * done steps, ticked, and the skipped ones, muted with "Undo skip". The
 * component decides nothing about the account: the host resolves `steps`
 * with `resolveGuideSteps` and turns the events into requests.
 *
 * Events (all bubble and are composed):
 * - `guide-step-open` `{id, target}`: a step was clicked.
 * - `guide-step-skip` `{id}` and `guide-step-unskip` `{id}`.
 * - `next-steps-hide`: the card's X was clicked; the host confirms.
 */
@customElement('next-steps-card')
export class NextStepsCard extends LitElement {
  /** Every applicable step, ranked. */
  @property({ attribute: false }) steps: ResolvedStep[] = [];
  /** Steps already on screen this load; see `collapsedGuideSteps`. */
  @property({ attribute: false }) pinned: ReadonlySet<string> = new Set();
  @property({ type: Boolean, reflect: true }) expanded = false;
  /** Skip needs the server to keep it; an older server has no Skip. */
  @property({ type: Boolean }) skippable = false;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      sl-card {
        width: 100%;
      }
      .next-steps-list {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
      }
      .next-step {
        align-items: flex-start;
        display: flex;
        gap: var(--sl-spacing-x-small);
      }
      .next-step-link {
        align-items: flex-start;
        background: none;
        border: none;
        color: var(--sl-color-neutral-900);
        cursor: pointer;
        display: flex;
        flex: 1;
        font: inherit;
        gap: var(--sl-spacing-x-small);
        min-width: 0;
        padding: var(--sl-spacing-2x-small) 0;
        text-align: left;
        text-decoration: none;
      }
      .next-step-link:hover .next-step-label {
        text-decoration: underline;
      }
      .next-step-text {
        display: flex;
        flex-direction: column;
        min-width: 0;
      }
      .next-step-reason {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .next-step-mark {
        color: var(--console-meta-color);
        flex-shrink: 0;
        font-size: 16px;
        margin-top: 2px;
      }
      .next-step-mark.done {
        color: var(--sl-color-success-600);
      }
      .next-step.done .next-step-label {
        color: var(--console-meta-color);
        text-decoration: line-through;
      }
      .next-step.skipped .next-step-label,
      .next-step.skipped .next-step-mark {
        color: var(--console-meta-color);
      }
      .next-steps-footer {
        margin-top: var(--sl-spacing-x-small);
      }
    `,
  ];

  private emit(name: string, detail?: unknown): void {
    this.dispatchEvent(
      new CustomEvent(name, { bubbles: true, composed: true, detail })
    );
  }

  /** The rows on screen: the collapsed three, or every applicable step. */
  get visibleSteps(): ResolvedStep[] {
    return this.expanded
      ? this.steps
      : collapsedGuideSteps(this.steps, this.pinned);
  }

  private renderStep(step: ResolvedStep) {
    const label = html`
      <sl-icon
        class="next-step-mark ${step.done ? 'done' : ''}"
        name=${step.done ? 'check-circle-fill' : 'circle'}
        aria-hidden="true"
      ></sl-icon>
      <span class="next-step-text">
        <span class="next-step-label">${step.label}</span>
        ${
          step.reason
            ? html`<span class="next-step-reason">${step.reason}</span>`
            : nothing
        }
      </span>
    `;
    const open = () =>
      this.emit('guide-step-open', { id: step.id, target: step.target });
    const link =
      'href' in step.target
        ? html`<a class="next-step-link" href=${step.target.href} @click=${open}
            >${label}</a
          >`
        : html`<button class="next-step-link" type="button" @click=${open}>
            ${label}
          </button>`;
    let control: unknown = nothing;
    if (!this.skippable) {
      control = nothing;
    } else if (step.skipped) {
      control = html`<sl-button
        class="next-step-unskip"
        variant="text"
        size="small"
        @click=${() => this.emit('guide-step-unskip', { id: step.id })}
        >Undo skip</sl-button
      >`;
    } else if (!step.done) {
      control = html`<sl-icon-button
        class="next-step-skip"
        name="x"
        label="Skip ${step.label}"
        @click=${() => this.emit('guide-step-skip', { id: step.id })}
      ></sl-icon-button>`;
    }
    const state = step.done ? 'done' : step.skipped ? 'skipped' : '';
    return html`<div class="next-step ${state}" data-step=${step.id}>
      ${link}${control}
    </div>`;
  }

  render() {
    const total = this.steps.length;
    const done = this.steps.filter((step) => step.done).length;
    const progress = `${done} of ${total} done`;
    return html`
      <sl-card class="content-card next-steps-card">
        <div slot="header" class="card-header-with-action">
          <div class="card-title">Next steps</div>
          <sl-icon-button
            class="next-steps-hide"
            name="x-lg"
            label=${HIDE_NEXT_STEPS_LABEL}
            @click=${() => this.emit('next-steps-hide')}
          ></sl-icon-button>
        </div>
        <div class="next-steps-list">
          ${this.visibleSteps.map((step) => this.renderStep(step))}
        </div>
        <div class="next-steps-footer">
          <sl-button
            class="next-steps-toggle"
            variant="text"
            size="small"
            aria-expanded=${this.expanded ? 'true' : 'false'}
            @click=${() => (this.expanded = !this.expanded)}
            >${this.expanded ? 'Show fewer' : `Show all (${total})`} ·
            ${progress}</sl-button
          >
        </div>
      </sl-card>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'next-steps-card': NextStepsCard;
  }
}
