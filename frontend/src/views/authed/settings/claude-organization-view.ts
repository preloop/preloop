import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '../../../components/view-header';
import consoleStyles from '../../../styles/console-styles.css?inline';
import { ConsoleStatus } from '../../../controllers/console-status';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import {
  ClaudeOrgApiError,
  claudeOrgApi,
  parseDomains,
} from '../../../services/claude-org-api';
import type {
  ClaudeOrgConnection,
  ClaudeOrgManagedSettings,
} from '../../../services/claude-org-api';

const ADMIN_ONLY = 'Only account admins can manage Claude organizations.';

function errorText(error: unknown, fallback: string): string {
  if (error instanceof ClaudeOrgApiError && error.status === 403)
    return ADMIN_ONLY;
  return error instanceof Error && error.message ? error.message : fallback;
}

@customElement('claude-organization-view')
export class ClaudeOrganizationView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private connections: ClaudeOrgConnection[] = [];
  @state() private loading = true;
  @state() private busy = false;
  @state() private denied = false;
  @state() private error = '';
  @state() private formError = '';
  @state() private name = '';
  @state() private orgId = '';
  @state() private domains = '';
  @state() private selectedId = '';
  @state() private settings: ClaudeOrgManagedSettings | null = null;
  @state() private settingsError = '';
  private generation = 0;

  connectedCallback() {
    super.connectedCallback();
    void this.load();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this.generation++;
  }

  private async load() {
    const generation = this.generation;
    this.loading = true;
    this.error = '';
    try {
      const rows = await claudeOrgApi.list();
      if (generation !== this.generation) return;
      this.connections = rows;
      this.denied = false;
      const keep = rows.find((row) => row.id === this.selectedId);
      if (!keep) {
        this.selectedId = '';
        this.settings = null;
        if (rows.length) void this.select(rows[0].id);
      }
    } catch (error) {
      if (generation !== this.generation) return;
      if (error instanceof ClaudeOrgApiError && error.status === 403) {
        this.denied = true;
      } else {
        this.error = errorText(error, 'Unable to load Claude organizations.');
      }
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private async select(connectionId: string) {
    const generation = this.generation;
    this.selectedId = connectionId;
    this.settings = null;
    this.settingsError = '';
    try {
      const result = await claudeOrgApi.managedSettings(connectionId);
      if (generation !== this.generation || this.selectedId !== connectionId)
        return;
      this.settings = result;
    } catch (error) {
      if (generation === this.generation && this.selectedId === connectionId)
        this.settingsError = errorText(
          error,
          'Unable to load the managed settings.'
        );
    }
  }

  private async connect(event: Event) {
    event.preventDefault();
    const generation = this.generation;
    this.formError = '';
    const name = this.name.trim();
    const orgId = this.orgId.trim();
    if (!name || !orgId) {
      this.formError = 'Enter a name and a Claude organization ID.';
      return;
    }
    const domains = parseDomains(this.domains);
    this.busy = true;
    try {
      const created = await claudeOrgApi.create({
        name,
        claude_organization_uuid: orgId,
        ...(domains.length ? { allowed_email_domains: domains } : {}),
      });
      if (generation !== this.generation) return;
      this.connections = [...this.connections, created];
      this.name = '';
      this.orgId = '';
      this.domains = '';
      void this.select(created.id);
    } catch (error) {
      if (generation === this.generation)
        this.formError = errorText(
          error,
          'Unable to connect this organization.'
        );
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async toggle(connection: ClaudeOrgConnection) {
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      const updated = await claudeOrgApi.update(connection.id, {
        enabled: !connection.enabled,
      });
      if (generation !== this.generation) return;
      this.connections = this.connections.map((row) =>
        row.id === updated.id ? updated : row
      );
    } catch (error) {
      if (generation === this.generation)
        this.error = errorText(error, 'Unable to update this connection.');
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async disconnect(connection: ClaudeOrgConnection) {
    const confirmed = await confirmDialog({
      title: 'Disconnect Claude organization',
      message: `Disconnect ${connection.name}?`,
      detail:
        'Seats in this organization stop routing through Preloop. Remove the managed settings in claude.ai too.',
      confirmLabel: 'Disconnect',
      variant: 'danger',
    });
    if (!confirmed) return;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      await claudeOrgApi.remove(connection.id);
      if (generation !== this.generation) return;
      this.connections = this.connections.filter(
        (row) => row.id !== connection.id
      );
      if (this.selectedId === connection.id) {
        this.selectedId = '';
        this.settings = null;
      }
    } catch (error) {
      if (generation === this.generation)
        this.error = errorText(
          error,
          'Unable to disconnect this organization.'
        );
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async copy(text: string, label: string) {
    try {
      await navigator.clipboard.writeText(text);
      showToast(`${label} copied.`, 'success');
    } catch {
      showToast('Copy failed. Select the text and copy it by hand.', 'danger');
    }
  }

  private renderForm() {
    return html`<form
      aria-label="Connect a Claude organization"
      @submit=${this.connect}
    >
      <h2>Connect an organization</h2>
      <sl-input
        label="Name"
        name="name"
        placeholder="Example Team"
        .value=${this.name}
        @sl-input=${(e: Event) => {
          this.name = (e.target as HTMLInputElement).value;
        }}
      ></sl-input>
      <sl-input
        label="Claude organization ID"
        name="claude_organization_uuid"
        placeholder="00000000-0000-0000-0000-000000000000"
        help-text="A UUID. It is shown as the organization in the claude.ai admin URL, or in Claude Code /status."
        .value=${this.orgId}
        @sl-input=${(e: Event) => {
          this.orgId = (e.target as HTMLInputElement).value;
        }}
      ></sl-input>
      <sl-input
        label="Allowed email domains (optional)"
        name="allowed_email_domains"
        placeholder="example.com, example.org"
        help-text="Comma separated. Leave empty to accept every seat in the organization."
        .value=${this.domains}
        @sl-input=${(e: Event) => {
          this.domains = (e.target as HTMLInputElement).value;
        }}
      ></sl-input>
      ${
        this.formError
          ? html`<p role="alert" class="form-error">${this.formError}</p>`
          : nothing
      }
      <sl-button
        type="submit"
        variant="primary"
        data-action="connect"
        ?loading=${this.busy}
        ?disabled=${this.busy}
        >Connect</sl-button
      >
    </form>`;
  }

  private renderConnection(connection: ClaudeOrgConnection) {
    const selected = connection.id === this.selectedId;
    return html`<li
      class=${selected ? 'selected' : ''}
      data-connection=${connection.id}
    >
      <div class="row">
        <div class="info">
          <strong>${connection.name}</strong>
          <span class="meta"
            >Organization
            <code>${connection.claude_organization_uuid}</code></span
          >
          <span class="meta"
            >${
              connection.allowed_email_domains.length
                ? `Domains: ${connection.allowed_email_domains.join(', ')}`
                : 'All email domains'
            }</span
          >
        </div>
        <div class="actions">
          <sl-switch
            data-action="toggle"
            ?checked=${connection.enabled}
            ?disabled=${this.busy}
            @sl-change=${() => this.toggle(connection)}
            >Enabled</sl-switch
          >
          <sl-button
            size="small"
            data-action="select"
            ?disabled=${selected}
            @click=${() => this.select(connection.id)}
            >Show settings</sl-button
          >
          <sl-button
            size="small"
            variant="danger"
            outline
            data-action="disconnect"
            ?disabled=${this.busy}
            @click=${() => this.disconnect(connection)}
            >Disconnect</sl-button
          >
        </div>
      </div>
    </li>`;
  }

  private renderSettings() {
    if (!this.selectedId) return nothing;
    if (this.settingsError)
      return html`<p role="alert">${this.settingsError}</p>`;
    if (!this.settings)
      return html`<p role="status">Loading managed settings…</p>`;
    const managed = JSON.stringify(this.settings.managed_settings, null, 2);
    const hooks = JSON.stringify(this.settings.hooks_block, null, 2);
    return html`<section aria-label="Managed settings" class="settings">
      <h2>Paste into claude.ai managed settings</h2>
      <p class="meta">
        In claude.ai, open Organization settings, then Claude Code, then Managed
        settings. Paste this JSON there.
      </p>
      <div class="code-head">
        <sl-button
          size="small"
          data-action="copy-managed"
          @click=${() => this.copy(managed, 'Managed settings')}
          >Copy</sl-button
        >
      </div>
      <pre data-block="managed"><code>${managed}</code></pre>
      ${
        this.settings.notes.length
          ? html`<ul class="notes">
              ${this.settings.notes.map((note) => html`<li>${note}</li>`)}
            </ul>`
          : nothing
      }
      <sl-details summary="Optional: approval hooks">
        <p class="warning">
          Hooks need a Preloop credential on each device. Without one, they deny
          tool calls.
        </p>
        <div class="code-head">
          <sl-button
            size="small"
            data-action="copy-hooks"
            @click=${() => this.copy(hooks, 'Approval hooks')}
            >Copy</sl-button
          >
        </div>
        <pre data-block="hooks"><code>${hooks}</code></pre>
      </sl-details>
    </section>`;
  }

  render() {
    return html`<view-header headerText="Claude organization"></view-header>
      <main>
        <p>
          Deliver Preloop to every seat in your Claude Team or Enterprise
          organization. Claude Code routes each seat through Preloop. Each seat
          keeps using its own Claude subscription. Your organization policy
          keeps applying. No setup is needed on each device for routing.
        </p>
        ${
          this.loading
            ? html`<p role="status">Loading Claude organizations…</p>`
            : this.denied
              ? html`<p role="alert" data-state="denied">${ADMIN_ONLY}</p>`
              : html`
                  ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
                  ${this.renderForm()}
                  <h2>Connected organizations</h2>
                  ${
                    this.connections.length
                      ? html`<ul class="connections">
                          ${this.connections.map((row) =>
                            this.renderConnection(row)
                          )}
                        </ul>`
                      : html`<p class="meta">
                          No Claude organization is connected yet.
                        </p>`
                  }
                  ${this.renderSettings()}
                `
        }
      </main>`;
  }

  static styles = [
    css`
      ${unsafeCSS(consoleStyles)}
    `,
    css`
      :host {
        display: block;
      }
      main {
        max-width: 850px;
        padding: var(--sl-spacing-large);
      }
      form,
      .settings {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-large);
        margin: var(--sl-spacing-large) 0;
      }
      h2 {
        font-size: var(--sl-font-size-large);
        margin: var(--sl-spacing-large) 0 var(--sl-spacing-small);
      }
      form h2,
      .settings h2 {
        margin-top: 0;
      }
      sl-input {
        margin-bottom: var(--sl-spacing-medium);
      }
      .meta {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--sl-font-size-small);
      }
      .connections {
        list-style: none;
        padding: 0;
        margin: 0;
      }
      .connections li {
        border-bottom: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-medium) 0;
      }
      .row {
        display: flex;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
        flex-wrap: wrap;
      }
      .info {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
      }
      .actions,
      .code-head {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        flex-wrap: wrap;
      }
      .code-head {
        justify-content: flex-end;
        margin-bottom: var(--sl-spacing-x-small);
      }
      pre {
        overflow: auto;
        font-size: var(--sl-font-size-small);
        margin: 0;
      }
      code {
        overflow-wrap: anywhere;
      }
      .notes {
        margin: var(--sl-spacing-medium) 0;
      }
      .warning {
        color: var(--sl-color-warning-800);
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
    `,
  ];
}
