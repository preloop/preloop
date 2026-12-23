import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  listConnectedMcpClients,
  revokeMcpClient,
  type ConnectedMcpClient,
} from '../api';
import { request } from './tool-directory';
import './tool-set-binding';
import './effective-access-preview';
import type { EffectiveAccessPreview } from './effective-access-preview';
import { toolSetRequest, type ToolSet } from '../services/tool-sets';
import { confirmDialog } from './confirm-dialog';
import {
  isNewConsole,
  subscribeConsolePreferences,
} from '../utils/console-preferences';

@customElement('connected-mcp-clients')
export class ConnectedMcpClients extends LitElement {
  @state() private sets: ToolSet[] | null = null;
  @state() private newConsole = false;
  private unsubscribe?: () => void;
  static styles = css`
    :host {
      display: block;
      overflow-x: auto;
    }
    .empty {
      padding: var(--sl-spacing-large) 0;
      color: var(--console-help-color);
    }
    .empty strong {
      color: var(--console-body-color, inherit);
    }
    .empty p {
      margin: 0 0 var(--sl-spacing-x-small);
    }
    .empty a {
      color: var(--console-link-color);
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
    summary {
      cursor: pointer;
      color: var(--console-link-color);
      margin-top: 0.25rem;
    }
    details p {
      max-width: 22rem;
      overflow-wrap: anywhere;
      font-weight: 400;
    }
    code {
      display: block;
      margin-block: 0.5rem;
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
    table[data-new] {
      overflow-wrap: anywhere;
    }
    @media (max-width: 1199px) {
      table[data-new],
      table[data-new] tbody {
        display: block;
      }
      table[data-new] thead {
        position: absolute;
        clip-path: inset(50%);
        width: 1px;
        height: 1px;
        overflow: hidden;
      }
      table[data-new] tbody tr {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 0.5rem 1rem;
        padding-block: 0.75rem;
        border-bottom: 1px solid var(--console-hairline);
      }
      table[data-new] :is(th, td) {
        padding: 0;
        border: none;
        min-width: 0;
      }
      table[data-new] [data-label]::before {
        content: attr(data-label) ' ';
        color: var(--console-meta-color);
      }
      table[data-new] .count::before {
        content: 'Tool calls ';
        color: var(--console-meta-color);
      }
      table[data-new] td:last-child {
        display: flex;
        gap: 0.5rem;
        margin-inline-start: auto;
      }
    }
    @media (max-width: 767px) {
      table[data-new] .binding {
        flex-basis: 100%;
      }
    }
    @media (max-width: 767px), (pointer: coarse) {
      table[data-new] sl-button::part(base),
      table[data-new] tool-set-binding::part(select) {
        min-height: 44px;
      }
    }
    section.preview {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem 1rem;
      margin-block-end: 1rem;
    }
    section.preview p {
      flex: 1 1 16rem;
      margin: 0;
      color: var(--console-meta-color);
      font-size: var(--console-text-meta, 0.8125rem);
    }
    section.preview effective-access-preview[open] {
      flex-basis: 100%;
    }
  `;

  private previewClient(client: ConnectedMcpClient): void {
    const preview = this.renderRoot.querySelector<EffectiveAccessPreview>(
      'effective-access-preview'
    );
    if (!preview) return;
    preview.collapsed = false;
    preview.chooseSubject({
      kind: 'client',
      id: `${client.user_id}:${client.client_id}`,
    });
    preview.scrollIntoView({ block: 'nearest' });
    preview.focus();
  }

  private renderInherited(client: ConnectedMcpClient) {
    const inherited = client.inherited_tool_sets ?? [];
    if (!inherited.length) return nothing;
    if (!this.newConsole)
      return inherited.map(
        (set) =>
          html`<div>
            ${set.source === 'team' ? 'Team ' + set.label : 'Member'} ·
            ${set.name}
          </div>`
      );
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
    return html`<section class="preview" aria-label="Test a call">
      <p>
        Check what a person, agent or app may call before it happens. Nothing
        runs and nothing is saved.
      </p>
      <effective-access-preview
        collapsed
        tabindex="-1"
      ></effective-access-preview>
    </section>`;
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.newConsole = isNewConsole();
    this.unsubscribe = subscribeConsolePreferences(() => {
      this.newConsole = isNewConsole();
    });
    void this.loadConnections();
  }

  disconnectedCallback(): void {
    this.unsubscribe?.();
    super.disconnectedCallback();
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

  private async removeRule(
    client: ConnectedMcpClient,
    id: string,
    tool: string
  ): Promise<void> {
    if (
      !(await confirmDialog({
        title: 'Remove this scoped rule?',
        message:
          'Future calls to ' +
          tool +
          ' from this client will use the remaining checks.',
        confirmLabel: 'Remove rule',
        variant: 'danger',
      }))
    )
      return;
    if (!this.isConnected || !this.connections?.includes(client)) return;
    try {
      const query = new URLSearchParams({
        client_id: client.user_id + ':' + client.client_id,
      });
      await request(
        '/scoped-rules/clients/' + encodeURIComponent(id) + '?' + query,
        { method: 'DELETE', noReplay: true }
      );
      await this.loadConnections();
    } catch {
      this.connectionError =
        'Could not remove the scoped rule. Refresh and check your access.';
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
      ${this.newConsole && this.connections !== null ? this.renderPreview() : nothing}
      ${this.connectionError ? html`<p role="alert">${this.connectionError}</p>` : nothing}
      ${
        this.connections === null
          ? this.connectionError
            ? nothing
            : html`<p role="status">Loading clients…</p>`
          : this.connections.length
            ? html` <table
                aria-label="Connected clients"
                ?data-new=${this.newConsole}
              >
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
                          <span class="inherited"
                            >${client.client_id.slice(-8)}</span
                          >
                          ${
                            client.scoped_rules?.length
                              ? html`<details>
                                  <summary>
                                    ${client.scoped_rules.length} scoped
                                    ${client.scoped_rules.length === 1 ? 'rule' : 'rules'}
                                  </summary>
                                  ${client.scoped_rules.map(
                                    (rule) =>
                                      html`<p>
                                        ${rule.enabled ? '' : 'Disabled · '}${rule.action === 'deny' ? 'Deny' : 'Ask'}
                                        · ${rule.tool}
                                        <code>${rule.condition}</code>
                                        <sl-button
                                          size="small"
                                          variant="danger"
                                          outline
                                          @click=${() => this.removeRule(client, rule.id, rule.tool)}
                                          >Remove rule</sl-button
                                        >
                                      </p>`
                                  )}
                                </details>`
                              : nothing
                          }
                        </th>
                        <td data-label="Signed in as">${client.user_name}</td>
                        <td class="binding">
                          ${client.tool_set_id ? html`<div>Client · ${this.sets?.find((s) => s.id === client.tool_set_id)?.name ?? client.tool_set_name ?? 'Assigned set'}</div>` : nothing}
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
                        <td data-label="First use">
                          ${client.first_use ? new Date(client.first_use).toLocaleString() : 'Unobserved'}
                        </td>
                        <td data-label="Last use">
                          ${client.last_use ? new Date(client.last_use).toLocaleString() : 'Unobserved'}
                        </td>
                        <td class="count">${client.tool_calls}</td>
                        <td>
                          ${
                            !this.newConsole || this.sets === null
                              ? nothing
                              : html`<sl-button
                                  size="small"
                                  @click=${() => this.previewClient(client)}
                                  >Test a call</sl-button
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
            : this.newConsole
              ? html`<div class="empty" data-empty>
                  <p><strong>No client has signed in yet.</strong></p>
                  <p>
                    When an editor or agent signs in to the gateway, it is
                    listed here with the person it acts for, its tool set and
                    its last use.
                  </p>
                  <a href="/console/tools?setup=mcp">Set up a connection</a>
                </div>`
              : html`<p>No signed-in clients.</p>`
      }
    `;
  }
}
