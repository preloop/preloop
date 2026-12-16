import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  listConnectedMcpClients,
  revokeMcpClient,
  type ConnectedMcpClient,
} from '../api';
import './tool-set-binding';
import './effective-access-preview';
import type { EffectiveAccessPreview } from './effective-access-preview';
import { toolSetRequest, type ToolSet } from '../services/tool-sets';
import { confirmDialog } from './confirm-dialog';

@customElement('connected-mcp-clients')
export class ConnectedMcpClients extends LitElement {
  @state() private sets: ToolSet[] | null = null;
  static styles = css`
    :host {
      display: block;
      overflow-x: auto;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: var(--console-text-body, 0.875rem);
    }
    th,
    td {
      padding: 0.75rem;
      text-align: start;
      border-bottom: 1px solid var(--console-hairline);
    }
    thead th {
      font-weight: 500;
      color: var(--console-meta-color);
    }
    .count {
      font-variant-numeric: tabular-nums;
    }
    .inherited {
      display: block;
      margin-top: 0.25rem;
      color: var(--console-meta-color);
      font-size: var(--console-text-meta, 0.8125rem);
    }
    section.preview {
      margin-top: 1.5rem;
    }
    section.preview h3 {
      margin: 0 0 0.25rem;
      font-size: var(--console-text-card-title, 0.9375rem);
      font-weight: 600;
    }
    section.preview p {
      margin: 0 0 0.75rem;
      color: var(--console-meta-color);
      font-size: var(--console-text-meta, 0.8125rem);
    }
  `;

  private previewClient(client: ConnectedMcpClient): void {
    const preview = this.renderRoot.querySelector<EffectiveAccessPreview>(
      'effective-access-preview'
    );
    preview?.chooseSubject({
      kind: 'client',
      id: `${client.user_id}:${client.client_id}`,
    });
    preview?.scrollIntoView({ block: 'nearest' });
    preview?.focus();
  }

  private renderInherited(client: ConnectedMcpClient) {
    const inherited = client.inherited_tool_sets ?? [];
    if (client.tool_set_id || !inherited.length) return nothing;
    return html`<span class="inherited"
      >Inherits
      ${inherited
        .map((set) => `${set.name} from ${set.source} ${set.label}`)
        .join(', ')}</span
    >`;
  }

  private renderPreview() {
    // Tool sets load only for administrators; previews need the same rights.
    if (this.sets === null) return nothing;
    return html`<section class="preview" aria-labelledby="preview-title">
      <h3 id="preview-title">Preview effective access</h3>
      <p>
        See what the runtime would decide for a member, agent or client and one
        tool. Nothing is called, saved or sent for approval.
      </p>
      <effective-access-preview tabindex="-1"></effective-access-preview>
    </section>`;
  }

  connectedCallback(): void {
    super.connectedCallback();
    void this.loadConnections();
  }
  @state() private connections: ConnectedMcpClient[] | null = null;
  @state() private connectionError = '';
  @state() private revoking = false;

  private async loadConnections() {
    this.connections = null;
    this.connectionError = '';
    try {
      const [clients, sets] = await Promise.all([
        listConnectedMcpClients(),
        toolSetRequest<ToolSet[]>().catch(() => null),
      ]);
      this.sets = sets;
      this.connections = clients;
    } catch {
      this.connectionError = 'Could not load connected clients.';
    }
  }

  private async revoke(client: ConnectedMcpClient) {
    if (this.revoking) return;
    if (
      !(await confirmDialog({
        title: 'Revoke this connection?',
        message: `${client.client_name || 'This client'} will need to sign in again as ${client.user_name} to call tools.`,
        confirmLabel: 'Revoke connection',
        variant: 'danger',
      }))
    )
      return;
    this.revoking = true;
    try {
      await revokeMcpClient(client);
      await this.loadConnections();
    } catch {
      this.connectionError = 'Could not revoke the client. Try again.';
    } finally {
      this.revoking = false;
    }
  }

  render() {
    return html`
      ${this.connectionError ? html`<p role="alert">${this.connectionError}</p>` : nothing}
      ${
        this.connections === null
          ? this.connectionError
            ? nothing
            : html`<p role="status">Loading clients…</p>`
          : this.connections.length
            ? html` <table aria-label="Connected clients">
                <thead>
                  <tr>
                    <th>Client</th>
                    <th>Signed in as</th>
                    <th>Tool set</th>
                    <th>First use</th>
                    <th>Last use</th>
                    <th>Tool calls</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  ${this.connections.map(
                    (client) =>
                      html`<tr>
                        <th scope="row">
                          ${client.client_name || 'MCP client'}
                        </th>
                        <td>${client.user_name}</td>
                        <td>
                          ${client.tool_set_id ? html`<div>Client · ${this.sets?.find((s) => s.id === client.tool_set_id)?.name ?? client.tool_set_name ?? 'Assigned set'}</div>` : nothing}
                          ${client.inherited_tool_sets?.map((set) => html`<div>${set.source === 'team' ? 'Team ' + set.label : 'Member'} · ${set.name}</div>`)}
                          <tool-set-binding
                            .emptyLabel=${client.inherited_tool_sets?.length ? 'Use inherited sets' : 'No direct assignment'}
                            .sets=${this.sets}
                            .value=${client.tool_set_id || ''}
                            .path=${'/clients/' + encodeURIComponent(client.user_id) + '/' + encodeURIComponent(client.client_id)}
                            @binding-changed=${(event: CustomEvent<string>) => {
                              client.tool_set_id = event.detail || null;
                              this.requestUpdate();
                            }}
                          ></tool-set-binding>
                          ${this.renderInherited(client)}
                        </td>
                        <td>
                          ${client.first_use ? new Date(client.first_use).toLocaleString() : 'Unobserved'}
                        </td>
                        <td>
                          ${client.last_use ? new Date(client.last_use).toLocaleString() : 'Unobserved'}
                        </td>
                        <td class="count">${client.tool_calls}</td>
                        <td>
                          ${
                            this.sets === null
                              ? nothing
                              : html`<sl-button
                                  size="small"
                                  @click=${() => this.previewClient(client)}
                                  >Preview</sl-button
                                >`
                          }
                          <sl-button
                            size="small"
                            variant="danger"
                            outline
                            ?disabled=${this.revoking}
                            @click=${() => this.revoke(client)}
                            >Revoke</sl-button
                          >
                        </td>
                      </tr>`
                  )}
                </tbody>
              </table>`
            : html`<p>No signed-in clients.</p>`
      }
      ${this.connections === null ? nothing : this.renderPreview()}
    `;
  }
}
