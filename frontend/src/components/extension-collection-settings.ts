import { LitElement, html, nothing } from 'lit';
import { customElement, state, property } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import type { ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import {
  getExtensionInventorySettings,
  updateExtensionInventorySettings,
} from '../extension-inventory-api';
import {
  getExtensionContentSettings,
  updateExtensionContentSettings,
  type ExtensionContentSettings,
} from '../extension-content-api';
import { evidenceStyles } from './extension-evidence';

@customElement('extension-collection-settings')
export class ExtensionCollectionSettings extends LitElement {
  static styles = evidenceStyles;
  @property({ attribute: false }) session!: ConsoleSession;
  @state() private inventory?: boolean;
  @state() private content?: ExtensionContentSettings;
  @state() private draft?: boolean;
  @state() private confirm?: 'inventory' | 'content';
  @state() private pending = false;
  @state() private error = '';
  @state() private verified = false;
  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }
  private get live(): boolean {
    return this.isConnected && !this.session.cache.disposed;
  }
  private async load(): Promise<void> {
    this.error = '';
    const [inventory, content] = await Promise.allSettled([
      getExtensionInventorySettings(),
      getExtensionContentSettings(),
    ]);
    if (!this.live) return;
    if (inventory.status === 'fulfilled')
      this.inventory = inventory.value.collect_enabled;
    if (content.status === 'fulfilled') this.content = content.value;
    if (inventory.status === 'rejected' || content.status === 'rejected')
      this.error = 'Some settings are unavailable.';
  }
  private async save(): Promise<void> {
    const inventory = this.confirm === 'inventory',
      draft = this.draft;
    if (
      !this.live ||
      this.pending ||
      !this.confirm ||
      draft === undefined ||
      !hasPermission(
        this.session.permissions,
        inventory ? 'manage_account' : 'manage_policies'
      )
    )
      return;
    this.pending = true;
    try {
      if (inventory) await updateExtensionInventorySettings(draft);
      else await updateExtensionContentSettings({ collect_enabled: draft });
      if (!this.live) return;
      await this.load();
      if (!this.live) return;
      this.verified =
        (inventory ? this.inventory : this.content?.collect_enabled) === draft;
      if (!this.verified)
        this.error = 'Could not verify the setting. Check again.';
      this.confirm = undefined;
      this.dispatchEvent(new CustomEvent('settings-changed'));
    } catch {
      this.error = 'Could not save this setting. Check it again.';
    } finally {
      this.pending = false;
    }
  }
  private toggle(
    kind: 'inventory' | 'content',
    title: string,
    value?: boolean
  ): unknown {
    return value === undefined
      ? nothing
      : html`<sl-switch
          .checked=${this.confirm === kind ? this.draft : value}
          ?disabled=${!!this.confirm || !hasPermission(this.session.permissions, kind === 'inventory' ? 'manage_account' : 'manage_policies')}
          @sl-change=${() => {
            this.verified = false;
            this.confirm = kind;
            this.draft = !value;
          }}
          >${title}</sl-switch
        >`;
  }
  render(): unknown {
    return html`<div class="stack">
      ${this.toggle('inventory', 'Collect an inventory from onboarded machines', this.inventory)}
      <small
        >Turning this off stops new reports. Existing reports and text stay
        until retention ends. Enrolled agents keep their device links.</small
      >
      ${this.toggle('content', 'Collect redacted extension text', this.content?.collect_enabled)}
      ${this.content ? html`<small>Only reviewers can read the stored text. Devices can omit files. Redaction may miss secrets. Text is encrypted and expires ${this.content.retention_days} days after the last report. MCP server bodies are omitted. <a href="https://docs.preloop.ai/guide/agent-discovery-reporting/#extension-content" target="_blank" rel="noopener">What is collected</a></small>` : nothing}
      ${
        this.confirm
          ? html`<strong>What this allows</strong>
              ${this.confirm === 'inventory' ? (this.draft ? 'Resume future inventory reports with the current text setting.' : 'Stop future inventory reports.') : this.draft ? 'Future reports can include redacted text for reviewers in this account.' : 'Delete all ' + this.content?.stored_contents + ' stored definitions now. Inventory and pins stay.'}
              <footer>
                <sl-button
                  size="small"
                  ?disabled=${this.pending}
                  @click=${() => (this.confirm = undefined)}
                  >Cancel</sl-button
                >
                <sl-button
                  size="small"
                  variant=${this.confirm === 'content' && !this.draft ? 'danger' : 'primary'}
                  ?disabled=${this.pending}
                  @click=${this.save}
                  >${this.confirm === 'content' && !this.draft ? 'Turn off and delete' : 'Save setting'}</sl-button
                >
              </footer>`
          : nothing
      }
      ${this.error ? html`<p role="alert">${this.error} <sl-button size="small" @click=${this.load}>Retry</sl-button></p>` : nothing}
      ${this.verified ? html`<p role="status">Setting verified. Check the next device report.</p>` : nothing}
    </div>`;
  }
}
