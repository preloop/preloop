import { LitElement, css, html, svg, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

const RADIUS = 6;
const LENGTH = 2 * Math.PI * RADIUS;

/**
 * How long an approval can still be taken back: a ring that empties and the
 * seconds left. The words around it say the same without counting, so a
 * screen reader is not interrupted every second.
 */
@customElement('hold-countdown')
export class HoldCountdown extends LitElement {
  /** When the approval is sent, on the clock of `performance.now()`. */
  @property({ attribute: false }) until?: number;
  @state() private left = 0;
  /** The seconds on show at first, which are the whole ring. */
  private total = 0;
  /** How long the ring takes to empty. */
  private drain = 0;
  private timer?: number;

  static styles = css`
    :host {
      white-space: nowrap;
    }
    svg {
      width: 1em;
      height: 1em;
      margin-inline-end: 0.35em;
      vertical-align: -0.125em;
      transform: rotate(-90deg);
    }
    circle {
      fill: none;
      stroke: var(--sl-color-neutral-300);
      stroke-width: 2.5;
    }
    circle.left {
      stroke: currentColor;
    }
    .seconds {
      font-variant-numeric: tabular-nums;
    }
    @media (prefers-reduced-motion: no-preference) {
      circle.left {
        animation: drain linear forwards;
      }
    }
    @keyframes drain {
      from {
        stroke-dashoffset: 0;
      }
      to {
        stroke-dashoffset: ${unsafeCSS(LENGTH)};
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    if (this.until !== undefined) this.tick();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.clearTimeout(this.timer);
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (!changed.has('until')) return;
    this.total = 0;
    this.drain = Math.max(0, (this.until ?? 0) - performance.now());
    this.tick();
  }

  private tick(): void {
    window.clearTimeout(this.timer);
    const ms = Math.max(0, (this.until ?? 0) - performance.now());
    this.left = Math.ceil(ms / 1000);
    this.total ||= this.left;
    if (ms > 0 && this.isConnected)
      this.timer = window.setTimeout(() => this.tick(), ms % 1000 || 1000);
  }

  protected render(): unknown {
    // Without motion the ring steps with the number.
    const share = this.total ? this.left / this.total : 0;
    return html`<svg viewBox="0 0 16 16" aria-hidden="true">
        ${svg`<circle cx="8" cy="8" r=${RADIUS}></circle>
        <circle class="left" cx="8" cy="8" r=${RADIUS}
          stroke-dasharray=${LENGTH}
          stroke-dashoffset=${LENGTH * (1 - share)}
          style="animation-duration:${Math.round(this.drain)}ms"></circle>`}</svg
      ><slot></slot
      ><span class="seconds" aria-hidden="true"> in ${this.left}s</span>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'hold-countdown': HoldCountdown;
  }
}
