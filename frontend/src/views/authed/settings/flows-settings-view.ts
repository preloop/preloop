import { LitElement, css, html, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';

import { getUserProfile } from '../../../api';
import '../../../components/flow-governor-card';
import '../../../components/view-header.ts';
import { hasPermission } from '../../../permissions';
import consoleStyles from '../../../styles/console-styles.css?inline';

/**
 * Settings > Flows: account-wide settings that apply to every flow. Today
 * that is the flow governor (#2542).
 */
@customElement('flows-settings-view')
export class FlowsSettingsView extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
    `,
  ];

  @state() private canEdit = true;

  connectedCallback(): void {
    super.connectedCallback();
    void getUserProfile()
      .then((profile) => {
        this.canEdit = hasPermission(profile?.permissions, 'edit_flows');
      })
      .catch(() => undefined);
  }

  render() {
    return html`
      <view-header headerText="Flows" width="narrow"></view-header>
      <div class="column-layout narrow">
        <div class="main-column">
          <flow-governor-card .canEdit=${this.canEdit}></flow-governor-card>
        </div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'flows-settings-view': FlowsSettingsView;
  }
}
