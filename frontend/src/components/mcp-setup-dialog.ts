import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import { createApiKey } from '../api';
import { consoleDialogStyles } from '../styles/console-dialog';
import { cliInstallCommand } from '../utils/cli-install';
import { randomUuid } from '../utils/random-uuid';
import { shellQuote } from '../utils/shell';

const clients = [
  'Claude Code',
  'Codex CLI',
  'Cursor',
  'Gemini CLI',
  'VS Code',
] as const;
type Client = (typeof clients)[number];

export function mcpSetupCommand(
  client: Client,
  key: string,
  origin: string
): string {
  const url = origin + '/mcp/v1';
  const header = shellQuote('Authorization: Bearer ' + key);
  switch (client) {
    case 'Claude Code':
      return `claude mcp add --transport http --scope user preloop ${shellQuote(url)} --header ${header}`;
    case 'Gemini CLI':
      return `gemini mcp add --transport http --scope user --header ${header} preloop ${shellQuote(url)}`;
    case 'Codex CLI':
      return `export PRELOOP_MCP_KEY=${shellQuote(key)} && codex mcp add preloop --url ${shellQuote(url)} --bearer-token-env-var PRELOOP_MCP_KEY`;
    case 'Cursor': {
      const config = JSON.stringify({
        url,
        headers: { Authorization: 'Bearer ' + key },
      });
      const link =
        'cursor://anysphere.cursor-deeplink/mcp/install?name=preloop&config=' +
        encodeURIComponent(btoa(config));
      return `cursor --open-url ${shellQuote(link)}`;
    }
    case 'VS Code':
      return `code --add-mcp ${shellQuote(JSON.stringify({ name: 'preloop', type: 'http', url, headers: { Authorization: 'Bearer ' + key } }))}`;
  }
}

@customElement('mcp-setup-dialog')
export class MCPSetupDialog extends LitElement {
  static styles = [
    consoleDialogStyles,
    css`
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      label,
      button {
        margin-inline-end: 0.5rem;
      }
    `,
  ];
  @property({ type: Boolean }) open = false;
  @state() private client: Client = 'Claude Code';
  @state() private key = '';
  @state() private pending = false;
  @state() private error = '';
  private generation = 0;

  protected willUpdate(changed: Map<PropertyKey, unknown>) {
    if (changed.has('open') && !this.open) {
      this.generation++;
      this.key = '';
      this.error = '';
      this.pending = false;
    }
  }

  private async createKey() {
    if (this.pending || this.key) return;
    this.pending = true;
    this.error = '';
    const generation = this.generation;
    try {
      const result = await createApiKey(
        `${this.client} MCP ${randomUuid().slice(0, 8)}`,
        null,
        'mcp_client'
      );
      if (generation !== this.generation) return;
      if (!result.key)
        throw new Error('The instance did not return an MCP key.');
      if (
        !result.scopes?.length ||
        !result.scopes.every(
          (scope) => scope === 'mcp:read' || scope === 'mcp:write'
        )
      ) {
        throw new Error(
          'The instance did not confirm a tool-scoped key. Review the key in Settings → API Keys.'
        );
      }
      this.key = result.key;
    } catch (error) {
      if (generation === this.generation) {
        this.error =
          error instanceof Error
            ? error.message
            : 'Could not create an MCP key.';
      }
    } finally {
      if (generation === this.generation) this.pending = false;
    }
  }

  render() {
    const agentName =
      this.client === 'VS Code' ? 'VSCode / Copilot' : this.client;
    const command =
      this.open && this.key
        ? mcpSetupCommand(this.client, this.key, window.location.origin)
        : '';
    return html`<sl-dialog
      label="Connect an agent"
      ?open=${this.open}
      @sl-hide=${(event: Event) => {
        if (event.target === event.currentTarget)
          this.dispatchEvent(new CustomEvent('close'));
      }}
    >
      <label
        >Agent
        <select
          .value=${this.client}
          ?disabled=${this.pending}
          @change=${(e: Event) => {
            this.client = (e.target as HTMLSelectElement).value as Client;
            this.key = '';
            this.error = '';
          }}
        >
          ${clients.map((name) => html`<option>${name}</option>`)}
        </select></label
      >
      <h3>Full onboarding</h3>
      <p>
        Install the CLI and sign in to set up tools, model budgets and supported
        console control for this agent.
      </p>
      <pre>${cliInstallCommand(window.location.origin, agentName)}</pre>
      <p>
        Already installed?
        <code>preloop agents onboard ${shellQuote(agentName)}</code>
      </p>
      <h3>MCP tools only, without the CLI</h3>
      <p>
        Connect this agent to the MCP servers and tool rules in your console.
      </p>
      ${
        command
          ? html`<p>Run this command on your machine.</p>
              <pre data-command>${command}</pre>
              <sl-copy-button
                .value=${command}
                copy-label="Copy setup command"
              ></sl-copy-button>
              ${this.client === 'Codex CLI' ? html`<p>Keep PRELOOP_MCP_KEY in the environment where you launch Codex.</p>` : nothing}`
          : html`<button
              data-create-key
              ?disabled=${this.pending}
              @click=${this.createKey}
            >
              Create tool-scoped key
            </button>`
      }
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
    </sl-dialog>`;
  }
}
