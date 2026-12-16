import {
  consoleSessionReady,
  type ConsoleSession,
} from '../../../console-session';
import './governor-settings';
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

  @state() private frame: ConsoleSession | null | undefined;
  private visit = 0;

  disconnectedCallback(): void {
    this.visit++;
    this.frame = undefined;
    super.disconnectedCallback();
  }

  connectedCallback(): void {
    super.connectedCallback();
    const visit = ++this.visit;
    void consoleSessionReady().then((frame) => {
      if (visit !== this.visit) return;
      this.frame = frame;
      if (!frame?.enabled) this.loadClassic();
    });
  }

  private loadClassic(): void {
    void getUserProfile()
      .then((profile) => {
        this.canEdit = hasPermission(profile?.permissions, 'edit_flows');
      })
      .catch(() => undefined);
  }

  render() {
    if (this.frame === undefined) return html``;
    if (this.frame?.enabled)
      return html`<governor-settings
        .session=${this.frame}
      ></governor-settings>`;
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
