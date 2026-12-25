import { LitElement, html } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import { tabs, toolsStyles } from './tool-directory';

/**
 * The header and tabs that Servers and Tool sets use, for a Tools page that
 * still renders its body in the Tools view (Native tools). The title, the
 * state sentence and the tab row stay in light DOM order: title, state,
 * actions, tabs. Actions come through the `actions` slot so the host keeps
 * its handlers.
 */
@customElement('tools-page-header')
export class ToolsPageHeader extends LitElement {
  static styles = toolsStyles;
  @property() heading = '';
  @property() state = '';
  @property() active = '';

  /** Focus the title, as the console transition does for other pages. */
  focusHeading(): void {
    this.renderRoot
      .querySelector<HTMLElement>('h1')
      ?.focus({ preventScroll: true });
  }

  render(): unknown {
    return html`<div class="page-top">
      <header class="page-head">
        <div>
          <h1 tabindex="-1">${this.heading}</h1>
          <div class="page-state">${this.state}</div>
        </div>
        <div class="page-actions"><slot name="actions"></slot></div>
      </header>
      ${tabs(this.active)}
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'tools-page-header': ToolsPageHeader;
  }
}
