import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  listConnectedMcpClients,
  revokeMcpClient,
  type ConnectedMcpClient,
} from '../api';
import './tool-set-binding';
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
  `;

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
                        </td>
                        <td>
                          ${client.first_use ? new Date(client.first_use).toLocaleString() : 'Unobserved'}
                        </td>
                        <td>
                          ${client.last_use ? new Date(client.last_use).toLocaleString() : 'Unobserved'}
                        </td>
                        <td class="count">${client.tool_calls}</td>
                        <td>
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
    `;
  }
}
