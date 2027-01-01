import { audienceChoice } from './server-audience';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import './rest-operation-editor';
import * as api from '../api';
import { consoleDialogStyles } from '../styles/console-dialog';
import {
  createRestApi,
  hostOf,
  isRead,
  manualRow,
  previewRestApi,
  readRestApi,
  refreshRestApi,
  reviewRestApi,
  type ManualOperation,
  type RestApiDetails,
  type RestOperationRow,
  type RestPreview,
  type RestSource,
} from '../utils/rest-api';
import type { MCPServer } from './mcp-server-card';
import type { RestOperationEditor } from './rest-operation-editor';

/** Rows shown before "Show more". The filter always searches all of them. */
const PAGE = 100;

const AUTH_TYPES: Record<string, string> = {
  none: 'None',
  bearer: 'Bearer token',
  api_key: 'API key',
  basic: 'Username and password',
};

type SavedServer = MCPServer & {
  auth_config?: Record<string, string> | null;
  connection_mode?: 'shared' | 'per_member';
};

const value = (event: Event): string =>
  (event.target as HTMLInputElement).value;

/**
 * Add or edit a REST API: where its operations come from, how requests sign
 * in, and which operations agents may call.
 *
 * Emits `rest-api-saved` with the server and `close-form`.
 */
@customElement('rest-api-form')
export class RestApiForm extends LitElement {
  @state() private onlyMe = false;
  /** The saved service, or nothing to add one. */
  @property({ attribute: false }) server: SavedServer | null = null;
  /** Only account administrators may let each member sign in. */
  @property({ type: Boolean }) canManageDiscovery = false;
  /** Go back to the list of servers. */
  @property({ attribute: false }) back?: () => void;
  /** Review the callers that lose their connection. Null means "keep". */
  @property({ attribute: false }) confirmReset?: (
    settings: { mode: string; authType: string },
    switching: boolean
  ) => Promise<string | null>;

  @state() private step: 'source' | 'review' = 'source';
  @state() private sourceKind: 'url' | 'upload' | 'manual' = 'url';
  @state() private specUrl = '';
  @state() private content = '';
  @state() private fileName = '';
  @state() private preview?: RestPreview;
  /** The document that filled in the form. Null for operations by hand. */
  private loaded?: RestSource | null;
  @state() private details?: RestApiDetails;

  @state() private name = '';
  @state() private baseUrl = '';
  @state() private toolPrefix = '';
  @state() private mode: 'shared' | 'per_member' = 'shared';
  @state() private authType = 'none';
  @state() private keyName = 'X-API-Key';
  @state() private keyIn: 'header' | 'query' = 'header';
  @state() private secret = '';
  @state() private username = '';
  @state() private readOnly = true;
  /** The pair of hosts that a person confirmed. */
  @state() private confirmed = '';

  @state() private rows: RestOperationRow[] = [];
  @state() private manual: ManualOperation[] = [];
  @state() private selected: ReadonlySet<string> = new Set();
  @state() private filter = '';
  @state() private shown = PAGE;
  @state() private editing = false;

  @state() private busy = '';
  @state() private error = '';
  @state() private notice = '';
  @query('rest-operation-editor') private editor?: RestOperationEditor;

  static styles = [
    consoleDialogStyles,
    css`
      sl-dialog {
        --width: 46rem;
      }
      .fields {
        display: grid;
        gap: var(--sl-spacing-medium);
      }
      .pair {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
        gap: var(--sl-spacing-medium);
        align-items: start;
      }
      p,
      h3 {
        margin: 0;
      }
      h3 {
        font-size: var(--console-text-card-title, 15px);
        font-weight: 600;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 13px);
      }
      .notice {
        padding: var(--sl-spacing-small);
        border-radius: var(--sl-border-radius-small);
        background: var(--sl-color-warning-50);
        color: var(--sl-color-warning-700);
      }
      .hosts {
        display: grid;
        gap: var(--sl-spacing-x-small);
        overflow-wrap: anywhere;
      }
      .error {
        color: var(--sl-color-danger-700);
        overflow-wrap: anywhere;
        margin-top: var(--sl-spacing-medium);
      }
      .tools {
        display: flex;
        flex-wrap: wrap;
        align-items: flex-end;
        gap: var(--sl-spacing-x-small);
      }
      .tools sl-input {
        flex: 1 1 14rem;
      }
      .operations {
        list-style: none;
        margin: 0;
        padding: 0;
        border-top: 1px solid var(--console-hairline);
      }
      .operations li {
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      sl-checkbox {
        display: block;
      }
      sl-checkbox::part(base) {
        display: flex;
        align-items: flex-start;
      }
      sl-checkbox::part(label) {
        flex: 1;
        min-width: 0;
      }
      .route {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 0 var(--sl-spacing-x-small);
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta, 13px);
        overflow-wrap: anywhere;
      }
      .method {
        min-width: 3.75rem;
        font-weight: 600;
      }
      .detail {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 13px);
        overflow-wrap: anywhere;
      }
      .writes {
        color: var(--sl-color-warning-700);
      }
      .file {
        display: grid;
        gap: var(--sl-spacing-2x-small);
      }
      .footer {
        display: flex;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    if (this.server) void this.open(this.server);
  }

  disconnectedCallback(): void {
    this.secret = '';
    super.disconnectedCallback();
  }

  private readonly current = (): boolean => this.isConnected;

  /** Run one request, and keep the entries when it fails. */
  private async run(label: string, work: () => Promise<void>): Promise<void> {
    if (this.busy) return;
    this.busy = label;
    this.error = '';
    this.notice = '';
    try {
      await work();
    } catch (error) {
      this.error =
        error instanceof api.ConnectionReviewUnavailable
          ? 'The server settings changed. Close this form and open it again.'
          : error instanceof Error
            ? error.message
            : 'The request failed. Try again.';
    } finally {
      this.busy = '';
    }
  }

  private async open(server: SavedServer): Promise<void> {
    this.step = 'review';
    this.name = server.name;
    this.baseUrl = server.url;
    this.toolPrefix = server.tool_prefix ?? '';
    this.mode = server.connection_mode ?? 'shared';
    this.authType = server.auth_type;
    this.keyName = server.auth_config?.key_name ?? 'X-API-Key';
    this.keyIn = server.auth_config?.key_in === 'query' ? 'query' : 'header';
    this.username = server.auth_config?.username ?? '';
    await this.run('Loading operations', async () => {
      this.show(await readRestApi(server.id, this.current), true);
    });
  }

  /** Show the saved operations. New ones always start unselected. */
  private show(details: RestApiDetails, first = false): void {
    const chosen = this.selected;
    const known = new Set(this.rows.map((row) => row.key));
    this.details = details;
    this.rows = details.operations;
    this.manual = details.manual_operations;
    if (first) this.readOnly = details.read_only;
    this.selected = new Set(
      details.operations
        .filter((row) =>
          first || !known.has(row.key) ? row.selected : chosen.has(row.key)
        )
        .filter((row) => row.state !== 'removed')
        .map((row) => row.key)
    );
    if (details.spec_url) this.specUrl = details.spec_url;
  }

  private source(): RestSource | null {
    if (this.sourceKind === 'upload')
      return this.content ? { content: this.content } : null;
    const address = this.specUrl.trim();
    return address ? { spec_url: address } : null;
  }

  private async pickFile(event: Event): Promise<void> {
    const file = (event.target as HTMLInputElement).files?.[0];
    this.content = file ? await file.text() : '';
    this.fileName = file?.name ?? '';
    this.error = '';
    if (this.server && this.content) await this.refresh();
  }

  private async continue(): Promise<void> {
    if (this.sourceKind === 'manual') {
      this.adopt(null);
      this.editing = !this.manual.length;
      this.step = 'review';
      return;
    }
    const source = this.source();
    if (!source) {
      this.error =
        this.sourceKind === 'upload'
          ? 'Choose an OpenAPI document.'
          : 'Enter the address of the OpenAPI document.';
      return;
    }
    await this.run('Reading the document', async () => {
      this.adopt(source, await previewRestApi(source, this.current));
      this.step = 'review';
    });
  }

  /**
   * Fill in the form from a source. Another source replaces everything the
   * last one suggested, so that no credential goes to the host of another API.
   */
  private adopt(source: RestSource | null, preview?: RestPreview): void {
    const identity = (from?: RestSource | null, read?: RestPreview): string =>
      JSON.stringify([from && 'spec_url' in from ? from.spec_url : null, read]);
    const same =
      this.loaded !== undefined &&
      identity(this.loaded, this.preview) === identity(source, preview);
    const suggested = this.preview?.title ?? '';
    this.loaded = source;
    this.preview = preview;
    this.rows = [...(preview?.operations ?? []), ...this.manual.map(manualRow)];
    if (same) return;
    if (!this.name.trim() || this.name === suggested)
      this.name = preview?.title ?? '';
    this.baseUrl = preview?.base_urls[0] ?? '';
    this.authType = preview?.auth.auth_type ?? 'none';
    this.keyName = preview?.auth.key_name ?? 'X-API-Key';
    this.keyIn = preview?.auth.key_in ?? 'header';
    this.username = '';
    this.secret = '';
    this.selected = new Set();
    this.confirmed = '';
  }

  private async refresh(): Promise<void> {
    const server = this.server;
    if (!server) return;
    const source: RestSource | Record<string, never> =
      this.details?.spec_source === 'url' ? {} : { content: this.content };
    await this.run('Reading the document', async () => {
      const servers = (): string =>
        JSON.stringify([...(this.details?.base_urls ?? [])].sort());
      const before = servers();
      const details = await refreshRestApi(server.id, source, this.current);
      this.show(details);
      this.confirmed = '';
      const moved = before !== servers();
      // The key was typed for the servers that were shown then.
      if (moved) this.secret = '';
      this.notice =
        details.pending_review || moved
          ? ''
          : 'Nothing changed in the document.';
    });
  }

  private toggle(key: string, on: boolean): void {
    const next = new Set(this.selected);
    if (on) next.add(key);
    else next.delete(key);
    this.selected = next;
  }

  private get found(): RestOperationRow[] {
    const words = this.filter.trim().toLowerCase();
    if (!words) return this.rows;
    return this.rows.filter((row) =>
      `${row.key} ${row.tool_name} ${row.description ?? ''}`
        .toLowerCase()
        .includes(words)
    );
  }

  private selectReads(): void {
    this.selected = new Set([
      ...this.selected,
      ...this.found
        .filter(
          (row) => row.read_only && !row.unsupported && row.state !== 'removed'
        )
        .map((row) => row.key),
    ]);
  }

  private addOperation(event: CustomEvent<ManualOperation>): void {
    const row = manualRow(event.detail);
    if (this.rows.some((other) => other.key === row.key)) {
      this.error = `${row.key} is already in the list.`;
      return;
    }
    this.error = '';
    this.manual = [...this.manual, event.detail];
    this.rows = [...this.rows, row];
    this.toggle(row.key, true);
    this.editing = false;
  }

  private removeOperation(key: string): void {
    this.manual = this.manual.filter(
      (item) => `${item.method} ${item.path}` !== key
    );
    this.rows = this.rows.filter((row) => row.key !== key);
    this.toggle(key, false);
  }

  /** The credential to send, or null to keep the saved one. */
  private credential(): Record<string, string> | null {
    const saved = this.server;
    const secret = this.secret;
    const placement: Record<string, string> =
      this.authType === 'api_key'
        ? { key_name: this.keyName.trim(), key_in: this.keyIn }
        : {};
    if (this.authType === 'none') return null;
    if (this.mode === 'per_member')
      return Object.keys(placement).length ? placement : null;
    if (secret) {
      if (this.authType === 'bearer') return { token: secret };
      if (this.authType === 'basic')
        return { username: this.username, password: secret };
      return { api_key: secret, ...placement };
    }
    if (!saved || saved.auth_type !== this.authType) return null;
    // Redacted secrets go back as they came, which keeps them stored.
    return {
      ...(saved.auth_config ?? {}),
      ...placement,
      ...(this.authType === 'basic' ? { username: this.username } : {}),
    };
  }

  /** What is missing, in the words of the field. */
  private problem(): string {
    if (!this.name.trim()) return 'Enter a name.';
    if (!hostOf(this.baseUrl)) return 'Enter the base URL of the API.';
    if (this.mismatch && !this.accepted)
      return `Confirm that requests go to ${this.mismatch.host}, or correct the base URL.`;
    if (
      this.toolPrefix.trim() &&
      !/^[a-z0-9_]{1,32}$/.test(this.toolPrefix.trim())
    )
      return 'The tool prefix uses lowercase letters, digits and underscores.';
    if (this.authType === 'api_key' && !this.keyName.trim())
      return 'Enter the name of the header or parameter that carries the key.';
    const kept = this.server?.auth_type === this.authType && !this.moved;
    if (
      this.mode === 'shared' &&
      this.authType !== 'none' &&
      !this.secret &&
      !(kept && this.server?.connection_mode !== 'per_member')
    )
      return this.moved
        ? 'The address changed. Enter the credential again.'
        : 'Enter the credential.';
    if (this.mode === 'per_member' && this.authType === 'none')
      return 'Choose how each member signs in.';
    if (this.editing && this.editor?.dirty)
      return 'Add the open operation to the list, or cancel it.';
    if (!this.server && !this.selected.size)
      return 'Select at least one operation.';
    return '';
  }

  /** The saved credential belongs to one host. */
  private get moved(): boolean {
    if (!this.server) return false;
    try {
      return new URL(this.server.url).origin !== new URL(this.baseUrl).origin;
    } catch {
      return true;
    }
  }

  /**
   * The host of the base URL when the document does not name it. `named` is
   * null when the servers of the document were never read.
   */
  private get mismatch(): { host: string; named: string[] | null } | null {
    const host = hostOf(this.baseUrl);
    const manual = this.details?.spec_source === 'manual';
    if (!host || (this.server ? !this.details || manual : !this.preview))
      return null;
    const urls = this.server
      ? this.details?.base_urls
      : this.preview?.base_urls;
    if (!urls) return this.moved ? { host, named: null } : null;
    const named = [...new Set(urls.map(hostOf).filter(Boolean))];
    if (!named.includes(host)) return { host, named };
    // Plain http to a host that the document names only with https.
    const plain = (url: string): boolean => /^\s*http:/i.test(url);
    if (
      !plain(this.baseUrl) ||
      urls.some((url) => hostOf(url) === host && plain(url))
    )
      return null;
    return { host: `http://${host}`, named: [`https://${host}`] };
  }

  private get accepted(): boolean {
    return this.confirmed === JSON.stringify(this.mismatch);
  }

  private async save(): Promise<void> {
    const problem = this.problem();
    if (problem) {
      this.error = problem;
      return;
    }
    await this.run('Saving', async () => {
      const server = this.server
        ? await this.saveChanges(this.server)
        : await this.create();
      if (!server || !this.isConnected) return;
      this.secret = '';
      this.dispatchEvent(
        new CustomEvent('rest-api-saved', { detail: { server } })
      );
    });
  }

  private async create(): Promise<MCPServer> {
    const source = this.loaded;
    const { server } = await createRestApi(
      {
        name: this.name.trim(),
        ...(this.onlyMe ? { only_me: true } : {}),
        base_url: this.baseUrl.trim(),
        tool_prefix: this.toolPrefix.trim() || null,
        connection_mode: this.mode,
        auth_type: this.authType,
        auth_config: this.credential(),
        read_only: this.readOnly,
        operations: [...this.selected],
        manual_operations: this.manual,
        ...(source ? { ...source, spec_digest: this.preview?.digest } : {}),
      },
      this.current
    );
    return server;
  }

  /** Save the settings first: they decide where the operations are sent. */
  private async saveChanges(saved: SavedServer): Promise<MCPServer | null> {
    const details = this.details;
    if (!details)
      throw new Error('Open the form again to load the operations.');
    const config = this.credential();
    const was = saved.auth_config ?? {};
    const switching = (saved.connection_mode ?? 'shared') !== this.mode;
    const signIn =
      saved.auth_type !== this.authType ||
      saved.url !== this.baseUrl.trim() ||
      (config?.key_name ?? null) !== (was.key_name ?? null) ||
      (config?.key_in ?? 'header') !== (was.key_in ?? 'header');
    let server: MCPServer = saved;
    if (
      switching ||
      signIn ||
      this.secret ||
      saved.name !== this.name.trim() ||
      (saved.tool_prefix ?? '') !== this.toolPrefix.trim() ||
      (was.username ?? '') !== (this.authType === 'basic' ? this.username : '')
    ) {
      let review: string | null = null;
      if (switching || (saved.connection_mode === 'per_member' && signIn)) {
        review =
          (await this.confirmReset?.(
            { mode: this.mode, authType: this.authType },
            switching
          )) ?? null;
        if (!review) return null;
      }
      server = await api.updateMCPServer(
        saved.id,
        {
          ...(saved.grant_revision
            ? { expected_grant_revision: saved.grant_revision }
            : {}),
          ...(review ? { expected_connection_review: review } : {}),
          name: this.name.trim(),
          url: this.baseUrl.trim(),
          tool_prefix: this.toolPrefix.trim() || null,
          connection_mode: this.mode,
          auth_type: this.authType,
          auth_config: config,
        },
        this.current
      );
      // A failed review below can be repeated from here.
      this.server = { ...saved, ...server };
    }
    const reviewed = await reviewRestApi(
      saved.id,
      {
        revision: details.revision,
        operations: [...this.selected],
        read_only: this.readOnly,
        manual_operations: this.manual,
      },
      this.current
    );
    this.show(reviewed, true);
    return server;
  }

  private close(): void {
    this.secret = '';
    this.dispatchEvent(new CustomEvent('close-form'));
  }

  private renderSource() {
    return html`
      <p>
        Preloop calls the API itself. Each operation you select becomes a tool
        that follows your rules, approvals and tool sets.
      </p>
      <sl-radio-group
        label="Where are the operations described?"
        name="source"
        .value=${this.sourceKind}
        @sl-change=${(e: Event) => {
          this.sourceKind = value(e) as typeof this.sourceKind;
          this.error = '';
        }}
      >
        <sl-radio value="url">OpenAPI document at an address</sl-radio>
        <sl-radio value="upload">OpenAPI file</sl-radio>
        <sl-radio value="manual">I enter them by hand</sl-radio>
      </sl-radio-group>
      ${
        this.sourceKind === 'url'
          ? html`<sl-input
              label="OpenAPI address"
              name="spec_url"
              type="url"
              placeholder="https://api.example.com/openapi.json"
              help-text="OpenAPI 3.x, JSON or YAML. It is read without a credential."
              .value=${this.specUrl}
              @sl-input=${(e: Event) => (this.specUrl = value(e))}
              @keydown=${(e: KeyboardEvent) => {
                if (e.key === 'Enter' && !e.isComposing) void this.continue();
              }}
            ></sl-input>`
          : this.sourceKind === 'upload'
            ? this.renderFile('OpenAPI file')
            : nothing
      }
    `;
  }

  private renderFile(label: string) {
    return html`<label class="file"
      >${label}
      <input
        type="file"
        name="spec_file"
        accept=".json,.yaml,.yml,application/json,application/yaml"
        @change=${(e: Event) => void this.pickFile(e)}
      />
      <span class="meta">OpenAPI 3.x, JSON or YAML, up to 5 MB.</span></label
    >`;
  }

  private renderHosts() {
    const mismatch = this.mismatch;
    if (!mismatch) return nothing;
    const { host, named } = mismatch;
    return html`<div
      class="notice hosts"
      role="note"
      data-testid="host-mismatch"
    >
      <p>
        ${
          named === null
            ? 'Preloop has not read which servers the document names.'
            : named.length
              ? html`The document points to
                  <strong>${named.join(', ')}</strong>.`
              : 'The document names no server.'
        }
        Requests and the credential go to <strong>${host}</strong>.
      </p>
      <sl-checkbox
        size="small"
        name="confirm_host"
        ?checked=${this.accepted}
        @sl-change=${(e: Event) => {
          this.confirmed = (e.target as HTMLInputElement).checked
            ? JSON.stringify(mismatch)
            : '';
        }}
        >Send them to ${host}</sl-checkbox
      >
    </div>`;
  }

  private renderSignIn() {
    const shared = this.mode === 'shared';
    const keep =
      this.server?.auth_type === this.authType &&
      this.server?.connection_mode !== 'per_member' &&
      !this.moved;
    return html`
      <div class="pair">
        <sl-select
          label="Authentication"
          name="auth_type"
          .value=${this.authType}
          @sl-change=${(e: Event) => {
            this.authType = value(e);
            this.secret = '';
          }}
        >
          ${Object.entries(AUTH_TYPES).map(([key, label]) => html`<sl-option value=${key}>${label}</sl-option>`)}
        </sl-select>
        ${
          this.canManageDiscovery || this.mode === 'per_member'
            ? html`<sl-select
                label="Whose credential"
                ?disabled=${this.onlyMe}
                name="connection_mode"
                .value=${this.mode}
                @sl-change=${(e: Event) => {
                  this.mode = value(e) as typeof this.mode;
                  this.secret = '';
                }}
              >
                <sl-option value="shared"
                  >${this.onlyMe || this.server?.only_me ? 'My credential' : 'One shared credential'}</sl-option
                >
                <sl-option value="per_member">Each member’s own</sl-option>
              </sl-select>`
            : nothing
        }
      </div>
      ${
        this.authType === 'api_key'
          ? html`<div class="pair">
              <sl-select
                label="Send the key in"
                name="key_in"
                .value=${this.keyIn}
                @sl-change=${(e: Event) => (this.keyIn = value(e) as typeof this.keyIn)}
              >
                <sl-option value="header">Header</sl-option>
                <sl-option value="query">Query parameter</sl-option>
              </sl-select>
              <sl-input
                label=${this.keyIn === 'query' ? 'Parameter name' : 'Header name'}
                name="key_name"
                .value=${this.keyName}
                @sl-input=${(e: Event) => (this.keyName = value(e))}
              ></sl-input>
            </div>`
          : nothing
      }
      ${
        this.authType === 'none'
          ? nothing
          : shared
            ? html`<div class="pair">
                ${
                  this.authType === 'basic'
                    ? html`<sl-input
                        label="Username"
                        name="username"
                        autocomplete="off"
                        .value=${this.username}
                        @sl-input=${(e: Event) => (this.username = value(e))}
                      ></sl-input>`
                    : nothing
                }
                <sl-input
                  label=${this.authType === 'basic' ? 'Password' : this.authType === 'bearer' ? 'Token' : 'API key'}
                  name="secret"
                  type="password"
                  password-toggle
                  autocomplete="off"
                  placeholder=${keep ? 'Saved. Enter a new one to replace it.' : ''}
                  help-text="Stored encrypted and sent only to the base URL’s host."
                  .value=${this.secret}
                  @sl-input=${(e: Event) => (this.secret = value(e))}
                ></sl-input>
              </div>`
            : html`<p class="meta">
                Each member enters their credential on the server’s page. Agents
                and keys need their own, or a member’s consent.
              </p>`
      }
    `;
  }

  private renderRow(row: RestOperationRow) {
    const gone = row.state === 'removed';
    const blocked = gone || !!row.unsupported;
    const badge = { new: 'New', changed: 'Changed', removed: 'Removed' }[
      row.state as string
    ];
    return html`<li data-operation=${row.key}>
      <sl-checkbox
        size="small"
        ?checked=${this.selected.has(row.key)}
        ?disabled=${blocked}
        @sl-change=${(e: Event) => this.toggle(row.key, (e.target as HTMLInputElement).checked)}
      >
        <span class="route"
          ><span class="method">${row.method}</span
          ><span>${row.path}</span>
          ${this.server && badge ? html`<sl-badge pill variant="neutral">${badge}</sl-badge>` : nothing}</span
        >
        <span class="detail"
          >${row.tool_name}${row.read_only ? '' : html` · <span class="writes">Can change data</span>`}${row.description ? ` · ${row.description}` : ''}</span
        >
        ${row.unsupported ? html`<span class="detail">Not available: ${row.unsupported}</span>` : nothing}
        ${gone && row.selected ? html`<span class="detail">No longer in the document. Agents can call it until you save.</span>` : nothing}
        ${row.changes.map((change) => html`<span class="detail">${change}</span>`)}
      </sl-checkbox>
      ${
        row.origin === 'manual'
          ? html`<sl-button
              size="small"
              variant="text"
              @click=${() => this.removeOperation(row.key)}
              >Delete</sl-button
            >`
          : nothing
      }
    </li>`;
  }

  private renderOperations() {
    const matches = this.found;
    const host = hostOf(this.baseUrl);
    const writes = this.rows.filter(
      (row) => this.selected.has(row.key) && !isRead(row.method)
    ).length;
    return html`
      <h3 id="operations">
        Operations · ${this.selected.size} of ${this.rows.length} selected
      </h3>
      <p class="meta">
        ${host ? `Requests go to ${host}. ` : ''}Agents see only the operations
        you select.
      </p>
      <sl-switch
        name="read_only"
        ?checked=${this.readOnly}
        @sl-change=${(e: Event) => (this.readOnly = (e.target as HTMLInputElement).checked)}
        help-text="Refuse every method except GET and HEAD when a tool is called, even if a rule allows it."
        >Read-only</sl-switch
      >
      ${
        this.readOnly && writes
          ? html`<p class="notice" role="note" data-testid="writes-refused">
              ${writes === 1 ? '1 selected operation' : `${writes} selected operations`}
              can change data. Calls are refused while Read-only is on.
            </p>`
          : nothing
      }
      <div class="tools">
        <sl-input
          size="small"
          type="search"
          name="filter"
          clearable
          label="Find an operation"
          placeholder="Path, name or purpose"
          .value=${this.filter}
          @sl-input=${(e: Event) => {
            this.filter = value(e);
            this.shown = PAGE;
          }}
        ></sl-input>
        <sl-button
          size="small"
          data-testid="select-reads"
          @click=${() => this.selectReads()}
          >Select ${this.filter.trim() ? 'matching' : 'all'} reads</sl-button
        >
        <sl-button size="small" @click=${() => (this.selected = new Set())}
          >Clear</sl-button
        >
        ${
          this.details?.spec_source === 'url'
            ? html`<sl-button
                size="small"
                data-testid="refresh"
                @click=${() => void this.refresh()}
                >Refresh from document</sl-button
              >`
            : nothing
        }
      </div>
      ${this.details?.spec_source === 'upload' ? this.renderFile('Upload a newer document') : nothing}
      <ul class="operations" aria-labelledby="operations">
        ${matches.slice(0, this.shown).map((row) => this.renderRow(row))}
      </ul>
      ${matches.length ? nothing : html`<p class="meta" role="status">${this.rows.length ? 'No operation matches.' : 'No operations yet.'}</p>`}
      ${
        matches.length > this.shown
          ? html`<sl-button size="small" @click=${() => (this.shown += PAGE)}
              >Show more (${matches.length - this.shown} left)</sl-button
            >`
          : nothing
      }
      ${
        this.editing
          ? html`<rest-operation-editor
              @operation-added=${(e: CustomEvent<ManualOperation>) => this.addOperation(e)}
              @editor-closed=${() => (this.editing = false)}
            ></rest-operation-editor>`
          : html`<div>
              <sl-button
                size="small"
                data-testid="new-operation"
                @click=${() => (this.editing = true)}
                >Add an operation by hand</sl-button
              >
            </div>`
      }
    `;
  }

  private renderReview() {
    const pending = this.details?.pending_review ?? 0;
    return html`
      ${
        pending
          ? html`<p class="notice" role="status" data-testid="pending">
              ${pending === 1 ? '1 operation' : `${pending} operations`} differ
              from what you reviewed. Agents keep the reviewed operations until
              you save. New ones start unselected.
            </p>`
          : nothing
      }
      <div class="pair">
        <sl-input
          label="Name"
          name="name"
          required
          maxlength="255"
          .value=${this.name}
          @sl-input=${(e: Event) => (this.name = value(e))}
        ></sl-input>
        <sl-input
          label="Tool prefix (optional)"
          name="tool_prefix"
          maxlength="32"
          placeholder="crm"
          .value=${this.toolPrefix}
          @sl-input=${(e: Event) => (this.toolPrefix = value(e))}
        ></sl-input>
      </div>
      <sl-input
        label="Base URL"
        name="base_url"
        type="url"
        required
        placeholder="https://api.example.com"
        help-text=${this.preview && this.preview.base_urls.length > 1 ? `The document lists: ${this.preview.base_urls.join(', ')}` : ''}
        .value=${this.baseUrl}
        @sl-input=${(e: Event) => (this.baseUrl = value(e))}
      ></sl-input>
      ${
        this.server
          ? html`<p>
              Who can use this server ·
              ${this.server.only_me ? 'Only me' : 'Everyone in the account'}.
              Change this in Tools → Manage servers.
            </p>`
          : audienceChoice(this.onlyMe, (mine) => {
              this.onlyMe = mine;
              if (mine) this.mode = 'shared';
            })
      }
      ${this.renderHosts()} ${this.renderSignIn()} ${this.renderOperations()}
    `;
  }

  render() {
    const source = this.step === 'source';
    return html`<sl-dialog
      open
      data-console-form
      label=${this.server ? 'Edit REST API' : 'Add a REST API'}
      @sl-request-close=${(e: Event) => {
        if (e.target !== e.currentTarget) return;
        e.preventDefault();
        if (this.busy !== 'Saving') this.close();
      }}
    >
      <div
        class="fields"
        ?inert=${!!this.busy}
        @sl-input=${() => (this.error = '')}
        @sl-change=${() => (this.error = '')}
      >
        ${source ? this.renderSource() : this.renderReview()}
      </div>
      ${this.error ? html`<p class="error" role="alert">${this.error}</p>` : nothing}
      <p class="meta" role="status" ?hidden=${!this.busy && !this.notice}>
        ${this.busy ? `${this.busy}…` : this.notice}
      </p>
      <div class="footer" slot="footer">
        <sl-button
          ?disabled=${!!this.busy}
          @click=${() => {
            if (this.server || (source && !this.back)) this.close();
            else if (source) this.back?.();
            else this.step = 'source';
          }}
          >${this.server || (source && !this.back) ? 'Cancel' : 'Back'}</sl-button
        >
        <sl-button
          variant="primary"
          data-testid="save"
          ?loading=${!!this.busy}
          ?disabled=${!!this.server && !this.details}
          @click=${() => void (source ? this.continue() : this.save())}
          >${source ? 'Continue' : this.server ? 'Save' : 'Add'}</sl-button
        >
      </div>
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'rest-api-form': RestApiForm;
  }
}
