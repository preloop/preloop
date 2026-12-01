import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import type SlSwitch from '@shoelace-style/shoelace/dist/components/switch/switch.js';
import { css, html, LitElement, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  canManageExtensionInventorySettings,
  getExtensionInventorySettings,
  updateExtensionInventorySettings,
} from '../extension-inventory-api';

@customElement('extension-inventory-settings')
export class ExtensionInventorySettings extends LitElement {
  @property({ attribute: false }) loader = getExtensionInventorySettings;
  @property({ attribute: false }) updater = updateExtensionInventorySettings;
  @property({ attribute: false }) permissionLoader =
    canManageExtensionInventorySettings;

  @state() private enabled?: boolean;
  @state() private canManage = false;
  @state() private saving = false;
  @state() private error = '';

  static styles = css`
    :host {
      display: block;
      margin-bottom: var(--sl-spacing-large);
    }
    p {
      margin: var(--sl-spacing-2x-small) 0;
      color: var(--sl-color-neutral-600);
      font-size: var(--sl-font-size-small);
    }
  `;

  protected firstUpdated(): void {
    void this.load();
  }

  private async load(): Promise<void> {
    try {
      const [settings, canManage] = await Promise.all([
        this.loader(),
        this.permissionLoader().catch(() => false),
      ]);
      this.enabled = settings.collect_enabled;
      this.canManage = canManage;
    } catch {
      this.error = 'Could not load inventory settings.';
    }
  }

  private async save(event: Event): Promise<void> {
    if (!this.canManage || this.saving || this.enabled === undefined) return;
    const toggle = event.currentTarget as SlSwitch;
    this.error = '';
    this.saving = true;
    try {
      this.enabled = (await this.updater(toggle.checked)).collect_enabled;
    } catch {
      this.error = 'Could not save inventory settings.';
    } finally {
      toggle.checked = this.enabled;
      this.saving = false;
    }
  }

  render() {
    return html`
      ${
        this.enabled === undefined
          ? nothing
          : html`
              <sl-switch
                .checked=${this.enabled}
                ?disabled=${!this.canManage || this.saving}
                @sl-change=${this.save}
                >Collect an inventory of agents and extensions from onboarded
                machines</sl-switch
              >
              <p>
                Collects all agents and extension details found on reporting
                machines, including redacted extension text when enabled, so you
                can review unmanaged agents and unapproved extensions.
              </p>
              <p>
                Turning this off stops new reports. Existing inventory and text
                stay until their normal retention ends. Device links for agents
                that are still enrolled are kept.
              </p>
            `
      }
      ${
        this.error
          ? html`<sl-alert open variant="danger">${this.error}</sl-alert>`
          : nothing
      }
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'extension-inventory-settings': ExtensionInventorySettings;
  }
}
