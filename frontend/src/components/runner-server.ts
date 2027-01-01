import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { fetchWithAuth, updateMCPServer } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { confirmDialog } from './confirm-dialog';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';

export interface RunnerSummary {
  only_me?: boolean;
  hidden?: boolean;
  runner_local_name?: string | null;
  runner_name?: string;
  runner_owner?: boolean;
  runner_online?: boolean;
  runner_shared?: boolean;
}

export const runnerSetup = html`On the machine, run
  <code>preloop runner mcp discover</code> then
  <code>preloop runner mcp add &lt;name&gt;</code>.`;

export function runnerLabel(row: RunnerSummary): string {
  return `Runner · ${row.runner_name || 'Unavailable'} · ${row.runner_online ? 'Online' : 'Offline'} · ${row.runner_shared ? 'Whole account' : 'Private'}`;
}

/** Only runner listing diagnostics are suitable for the scan notice. */
export function runnerScanMessage(
  transport: string | undefined,
  error: unknown
): string | undefined {
  if (transport !== 'runner' || !(error instanceof Error)) return;
  const message = error.message.replace(
    /^Scan failed\. Cached tools were retained\. /,
    ''
  );
  return message.startsWith('Cannot list tools on ') ? message : undefined;
}

export function runnerEditor(
  server: RunnerServer['server'],
  manage: boolean,
  close: () => void,
  saved: () => void
) {
  return html`<sl-dialog
    open
    label="Edit local server"
    @sl-request-close=${(event: Event) => {
      if (event.target === event.currentTarget) close();
    }}
  >
    <runner-server
      .server=${server}
      edit
      .manage=${manage}
      @runner-changed=${saved}
    ></runner-server>
  </sl-dialog>`;
}

@customElement('runner-server')
export class RunnerServer extends LitElement {
  @property({ attribute: false }) server!: RunnerSummary & {
    id: string;
    name: string;
    tool_prefix?: string | null;
  };
  @property({ type: Boolean }) manage = false;
  @property({ type: Boolean }) edit = false;
  @state() private saving = false;
  @state() private error = '';
  static styles = css`
    :host {
      display: block;
      line-height: 1.6;
      overflow-wrap: anywhere;
    }
    .controls {
      display: flex;
      align-items: end;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
      margin-top: var(--sl-spacing-small);
    }
    [role='alert'] {
      color: var(--sl-color-danger-600);
    }
    code {
      color: var(--sl-color-neutral-900);
    }
  `;

  private async save(access: boolean): Promise<void> {
    const server = this.server;
    const shared = !server.runner_shared;
    if (this.saving) return;
    if (
      access &&
      shared &&
      !(await confirmDialog({
        title: 'Share ' + server.name + ' with the whole account?',
        message: `Members and their agents can run tools on ${server.runner_name} with your access. Review tool rules and approvals before sharing.`,
        confirmLabel: 'Share with whole account',
        variant: 'danger',
      }))
    )
      return;
    if (!this.isConnected || this.server !== server) return;
    this.error = '';
    this.saving = true;
    try {
      if (access) {
        let revision: string | undefined;
        if (!shared) {
          const preview = await fetchWithAuth(
            REST_API_PREFIX +
              '/mcp-servers/' +
              encodeURIComponent(server.id) +
              '/audience'
          );
          if (!preview.ok) throw new Error();
          const review = await preview.json();
          revision = review.revision;
          if (
            !(await confirmDialog({
              title: 'Make ' + server.name + ' private?',
              message:
                'Other members, shared keys, shared agents and flows will lose access. Rules stay attached. ' +
                ['Rules', 'Tool sets', 'Flows', 'Agents']
                  .map(
                    (label, i) =>
                      label +
                      ' · ' +
                      ([review.rules, review.sets, review.flows, review.agents][
                        i
                      ].join(', ') || 'None')
                  )
                  .join('. '),
              confirmLabel: 'Make private',
              variant: 'danger',
            })) ||
            !this.isConnected ||
            this.server !== server
          )
            return;
        }
        const response = await fetchWithAuth(
          REST_API_PREFIX +
            '/mcp-servers/' +
            encodeURIComponent(server.id) +
            '/runner-access',
          {
            method: 'PUT',
            noReplay: true,
            retryAuth: false,
            redirect: 'error',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              shared,
              revision,
              acknowledge_machine_access: shared,
            }),
          }
        );
        if (!response.ok) throw new Error();
      } else {
        const [name, prefix] = this.renderRoot.querySelectorAll('sl-input');
        if (!name.reportValidity() || !prefix.reportValidity()) return;
        await updateMCPServer(server.id, {
          name: name.value.trim(),
          tool_prefix: prefix.value || null,
        });
      }
      this.dispatchEvent(
        new CustomEvent('runner-changed', { bubbles: true, composed: true })
      );
    } catch {
      this.error =
        'Could not save this change. Check your permissions and refresh Tools.';
    } finally {
      this.saving = false;
    }
  }

  render() {
    const row = this.server;
    const localName = row.runner_local_name ?? row.name;
    const valid = /^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,62}$/.test(localName);
    const argument = localName.startsWith('-') ? '-- ' + localName : localName;
    const command = 'preloop runner mcp update';
    return html`<strong>${runnerLabel(row)}</strong>
      <div>
        ${
          row.runner_owner && valid
            ? html`<div>
                  After editing your local configuration, run
                  <code>${command} ${argument}</code> on the runner.
                </div>
                <div>
                  To replace just the HTTP token, run
                  <code>${command} --ask-token ${argument}</code>.
                </div>
                Scan tools again after either change.`
            : html`Ask the runner owner to update local connection settings and
              scan tools again.`
        }
      </div>
      <div class="controls">
        ${
          this.edit
            ? html`<sl-input
                  size="small"
                  label="Server name"
                  maxlength="255"
                  required
                  pattern=".*\\S.*"
                  .value=${row.name}
                ></sl-input>
                <sl-input
                  size="small"
                  label="Tool prefix"
                  maxlength="32"
                  pattern="[a-z0-9_]*"
                  .value=${row.tool_prefix || ''}
                ></sl-input>
                <sl-button
                  size="small"
                  ?disabled=${this.saving}
                  @click=${() => this.save(false)}
                  >Save changes</sl-button
                >`
            : nothing
        }
        ${
          this.manage && (row.runner_owner || row.runner_shared)
            ? html` <sl-button
                size="small"
                ?disabled=${this.saving}
                @click=${() => this.save(true)}
                >${row.runner_shared ? 'Make private' : 'Share with whole account'}</sl-button
              >`
            : nothing
        }
      </div>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
  }
}
