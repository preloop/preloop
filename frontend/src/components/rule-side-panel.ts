import { LitElement, css, html } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';

function focusedElement(): HTMLElement | null {
  let active = document.activeElement;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement;
  return active instanceof HTMLElement ? active : null;
}

/** A non-modal top-layer panel, including when its tool row clips overflow. */
@customElement('rule-side-panel')
export class RuleSidePanel extends LitElement {
  @property() heading = 'Add rule';
  @property() context = '';
  @property({ type: Boolean }) busy = false;
  private opener: HTMLElement | null = null;

  static styles = css`
    aside {
      position: fixed;
      inset: 0 0 0 auto;
      margin: 0;
      width: min(520px, 100vw);
      height: 100dvh;
      max-height: 100dvh;
      max-width: 100vw;
      box-sizing: border-box;
      padding: 0;
      border: 0;
      border-inline-start: 1px solid var(--console-hairline);
      background: var(--console-surface);
      color: var(--console-body-color);
      box-shadow: var(--console-raised-shadow);
      font: 400 14px/1.45 var(--sl-font-sans);
    }
    aside:popover-open {
      display: flex;
      flex-direction: column;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding: 20px 24px 18px;
      border-bottom: 1px solid var(--console-hairline);
    }
    header div {
      min-width: 0;
    }
    h2 {
      font-size: 24px;
      font-weight: 600;
      letter-spacing: -0.03em;
      margin: 0;
    }
    p {
      margin: 3px 0 0;
      color: var(--console-meta-color);
      overflow-wrap: anywhere;
    }
    button {
      width: 36px;
      height: 36px;
      flex: none;
      display: grid;
      place-items: center;
      color: inherit;
      background: none;
      border: 1px solid var(--console-button-border);
      border-radius: 4px;
      cursor: pointer;
      font-size: 18px;
    }
    button:hover {
      background: var(--console-hover-tint);
    }
    :focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: 2px;
    }
    main {
      flex: 1;
      min-height: 0;
      overflow: auto;
      overscroll-behavior: contain;
      padding: 0 24px 24px;
    }
    footer {
      flex: none;
    }
    ::slotted([slot='footer']) {
      display: block;
      padding: 14px 24px max(16px, env(safe-area-inset-bottom));
      border-top: 1px solid var(--console-hairline);
    }
    .boundary {
      display: none;
    }
    @media (max-width: 540px) {
      aside {
        width: 100vw;
        border: 0;
      }
      header {
        padding: 15px 16px;
      }
      main {
        padding: 0 16px 16px;
      }
      ::slotted([slot='footer']) {
        padding-inline: 16px;
      }
      .boundary {
        display: block;
        position: absolute;
        width: 0;
        height: 0;
        overflow: hidden;
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    this.opener = focusedElement();
  }

  firstUpdated(): void {
    this.renderRoot.querySelector('aside')?.showPopover();
    this.renderRoot.querySelector('h2')?.focus({ preventScroll: true });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    if (this.opener?.isConnected) this.opener.focus({ preventScroll: true });
  }

  private close(): void {
    if (!this.busy)
      this.dispatchEvent(
        new CustomEvent('panel-close', { bubbles: true, composed: true })
      );
  }

  private focusLast(): void {
    const controls = this.querySelectorAll<HTMLElement>(
      'a[href],button:not(:disabled),input:not(:disabled),select:not(:disabled),summary,[tabindex="0"],sl-button:not([disabled])'
    );
    const last = Array.from(controls)
      .reverse()
      .find((el) => el.checkVisibility() && !el.closest('[inert]'));
    (last || this.renderRoot.querySelector('button'))?.focus();
  }

  render() {
    return html`<aside
      popover="manual"
      role="dialog"
      aria-labelledby="heading"
      aria-describedby="context"
      @keydown=${(e: KeyboardEvent) => {
        if (e.key === 'Escape' && !e.defaultPrevented) {
          e.stopPropagation();
          this.close();
        }
      }}
    >
      <span class="boundary" tabindex="0" @focus=${this.focusLast}></span>
      <header>
        <div>
          <h2 id="heading" tabindex="-1">${this.heading}</h2>
          <p id="context">${this.context}</p>
        </div>
        <button
          aria-label="Close panel"
          ?disabled=${this.busy}
          @click=${this.close}
        >
          <sl-icon name="x-lg"></sl-icon>
        </button>
      </header>
      <main><slot></slot></main>
      <footer><slot name="footer"></slot></footer>
      <span
        class="boundary"
        tabindex="0"
        @focus=${() => this.renderRoot.querySelector('button')?.focus()}
      ></span>
    </aside>`;
  }
}
