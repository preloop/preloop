import { getConsoleReaderIdentity } from '../utils/console-auth-identity';
import { setBuiltinPrefix } from '../utils/tool-label';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  getAccountGovernanceDefaults,
  updateAccountGovernanceDefaults,
} from '../api';

/** Account-wide MCP naming preference shared by the two tool catalogues. */
@customElement('builtin-prefix-setting')
export class BuiltinPrefixSetting extends LitElement {
  @state() private enabled?: boolean;
  @state() private saving = false;
  @state() private message = '';
  private generation = 0;
  static styles = css`
    :host {
      display: block;
      margin-block: 1rem;
      font-size: var(--sl-font-size-small);
    }
    label {
      display: flex;
      align-items: center;
      gap: 0.45rem;
      font-weight: 500;
    }
    input {
      accent-color: var(--sl-color-primary-600);
      width: 1rem;
      height: 1rem;
      margin: 0;
    }
    small {
      display: block;
      color: var(--console-help-color);
      margin: 0.35rem 0 0 1.45rem;
      font-size: var(--sl-font-size-small);
    }
  `;
  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }
  disconnectedCallback(): void {
    this.generation++;
    super.disconnectedCallback();
  }
  private async load(): Promise<void> {
    const reader = getConsoleReaderIdentity();
    const generation = ++this.generation;
    this.enabled = undefined;
    this.message = '';
    this.saving = false;
    try {
      const { defaults } = await getAccountGovernanceDefaults();
      if (
        generation === this.generation &&
        reader === getConsoleReaderIdentity()
      ) {
        this.enabled = defaults.prefix_builtin_tools ?? false;
        setBuiltinPrefix(this.enabled);
      }
    } catch {
      if (generation === this.generation)
        this.message = 'Could not load the account setting.';
    }
  }
  private async toggle(event: Event): Promise<void> {
    const field = event.target as HTMLInputElement;
    const value = field.checked;
    field.checked = this.enabled === true;
    if (this.saving || this.enabled === undefined) return;
    const generation = this.generation;
    this.saving = true;
    this.message = 'Saving…';
    try {
      const { defaults } = await updateAccountGovernanceDefaults({
        prefix_builtin_tools: value,
      });
      if (generation !== this.generation) return;
      if (defaults.prefix_builtin_tools !== value) throw Error();
      this.enabled = value;
      this.message = 'Saved. Refresh the tool list in connected clients.';
    } catch {
      if (generation === this.generation)
        this.message = 'Could not save the prefix. Try again.';
    } finally {
      if (generation === this.generation) this.saving = false;
    }
  }
  render(): unknown {
    return html`<label
        ><input
          type="checkbox"
          .checked=${this.enabled === true}
          ?disabled=${this.saving || this.enabled === undefined}
          @change=${this.toggle}
        />Prefix built-in MCP tools with <code>preloop_</code></label
      >
      <small
        >For this account, clients see
        <code>${this.enabled ? 'preloop_search' : 'search'}</code>. Existing
        rules keep their tool names.</small
      >
      ${this.message ? html`<small role="status">${this.message} ${this.enabled === undefined ? html`<button @click=${this.load}>Retry</button>` : nothing}</small>` : nothing}`;
  }
}

/** The built-in server has no external MCP server record or credentials. */
@customElement('builtin-server-settings')
export class BuiltinServerSettings extends LitElement {
  @state() private open = false;

  render(): unknown {
    return html`<sl-button
        size="small"
        aria-label="Edit built-in server"
        @click=${() => (this.open = true)}
        >Edit server</sl-button
      >
      <sl-dialog
        label="Built-in server settings"
        ?open=${this.open}
        @sl-after-hide=${() => (this.open = false)}
      >
        ${this.open ? html`<builtin-prefix-setting></builtin-prefix-setting>` : nothing}
        <sl-button slot="footer" @click=${() => (this.open = false)}
          >Done</sl-button
        >
      </sl-dialog>`;
  }
}
