import { css, html, LitElement, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import { fetchWithAuth, isTokenRefresh } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { Router } from '../../router';
import { consoleHref } from '../../console-route-aliases';
import { hasPermission } from '../../permissions';
import { currentConsoleSession } from '../../console-session';
import {
  defaultScheduleConfig,
  type ScheduleConfig,
} from '../../components/schedule-config-editor';
import { pageFrameStyles } from '../../styles/page-frame';
import { auditActor } from '../../utils/audit-link';
import { visibleLine, visibleText } from '../../utils/visible-text';
import '@shoelace-style/shoelace/dist/components/button/button.js';

interface CodeFlow {
  flow_id: string;
  name: string;
  owner_id: string;
  version: number;
  latest_version: number;
  revision: number;
  is_enabled: boolean;
  digest: string;
  source_digest: string;
  source: string;
  mode: string;
  inputs: Record<string, string | number | boolean | null>;
  schedule_config: ScheduleConfig | null;
  limits: Record<string, number>;
  schemas: Record<string, string>;
  tools: Record<string, string>;
  servers: Record<string, string | null>;
  effects: Record<string, string>;
}

export function canSaveCodeFlow(): boolean {
  return hasPermission(currentConsoleSession()?.permissions, 'create_flows');
}

function canEdit(): boolean {
  return hasPermission(currentConsoleSession()?.permissions, 'edit_flows');
}

function canExecute(): boolean {
  return hasPermission(currentConsoleSession()?.permissions, 'execute_flows');
}

const base = REST_API_PREFIX + '/mcp/code-flows/';
const json = (value: unknown) => visibleText(JSON.stringify(value, null, 2));

function settings(flow: CodeFlow) {
  return html`<section>
    <h3>Version ${flow.version}</h3>
    <strong>Inputs</strong>
    <pre>${json(flow.inputs)}</pre>
    <strong>Trigger</strong
    >${flow.schedule_config ? html`<pre>${json(flow.schedule_config)}</pre>` : html`<p>Manual</p>`}
  </section>`;
}

/** Save a successful execution inline, or manage a flow on its own route. */
@customElement('code-flow-view')
export class CodeFlowView extends LitElement {
  @property({ attribute: false }) executionId = '';
  @property({ attribute: false }) sourceDigest = '';
  @state() private available = false;
  @state() private flow?: CodeFlow;
  @state() private previous?: CodeFlow;
  @state() private editing = false;
  @state() private reviewed = false;
  @state() private schedule: ScheduleConfig | null = null;
  @state() private busy = false;
  @state() private error = '';
  private editOnLoad = false;
  private flowId = '';
  private request?: AbortController;

  static styles = [
    css`
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
        line-height: 1.5;
      }
      .card {
        background: var(--console-surface);
        border: var(--console-card-border);
        box-shadow: var(--console-card-shadow);
        border-radius: var(--sl-border-radius-large);
        padding: 1rem;
        margin-block: 1rem;
      }
      .row {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 0.75rem;
      }
      h2 {
        font-size: var(--console-text-section);
        margin: 0.5rem 0;
      }
      h3 {
        font-size: 1rem;
      }
      label,
      summary {
        display: block;
        margin-block: 0.75rem;
        font-weight: 500;
      }
      summary {
        display: list-item;
        cursor: pointer;
      }
      input:not([type='checkbox']),
      textarea {
        display: block;
        width: 100%;
        min-height: 40px;
        box-sizing: border-box;
        margin-top: 0.25rem;
        padding: 0.5rem;
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
        color: inherit;
        background: var(--sl-input-background-color);
        font: inherit;
      }
      pre,
      code,
      textarea {
        font: var(--console-text-meta) var(--console-font-mono);
      }
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        margin: 0.5rem 0 1rem;
      }
      .comparison {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr));
        gap: 1rem;
      }
      li {
        border-bottom: 1px solid var(--console-hairline);
        padding-block: 0.5rem;
      }
      a {
        color: var(--console-link-color);
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-medium: 44px;
        }
        summary,
        label {
          min-height: 44px;
        }
      }
    `,
    pageFrameStyles,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('auth-change', this.authChanged);
    if (this.executionId && canSaveCodeFlow()) void this.checkAvailability();
  }

  disconnectedCallback(): void {
    window.removeEventListener('auth-change', this.authChanged);
    this.clear();
    super.disconnectedCallback();
  }

  private authChanged = (event: Event) => {
    if (!isTokenRefresh(event)) this.clear();
  };

  private clear(): void {
    this.request?.abort();
    this.flow = this.previous = undefined;
    this.available = this.editing = this.busy = this.reviewed = false;
    this.schedule = null;
    this.flowId = this.error = '';
  }

  private async checkAvailability(): Promise<void> {
    const controller = (this.request = new AbortController());
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/mcp/executions/availability',
        { signal: controller.signal, cache: 'no-store', passive: true }
      );
      const data = response.ok && (await response.json());
      if (!controller.signal.aborted)
        this.available = data?.enabled === true && data?.flows === true;
    } catch {
      /* Saving is optional. Leave execution receipts available. */
    }
  }

  onAfterEnter({
    params,
    searchParams,
    search,
  }: {
    params: { id?: string };
    searchParams?: URLSearchParams;
    search?: string;
  }): void {
    this.clear();
    this.editOnLoad =
      (searchParams ?? new URLSearchParams(search)).get('edit') === 'true';
    this.flowId = auditActor(params.id);
    if (this.flowId) void this.load();
    else this.error = 'Invalid flow ID.';
  }

  private async edit(flow: CodeFlow): Promise<void> {
    if (!canEdit() || this.flow !== flow) return;
    this.previous = undefined;
    this.reviewed = false;
    this.editing = true;
    this.schedule = flow.schedule_config;
    await this.updateComplete;
    if (this.flow === flow && this.editing)
      this.renderRoot.querySelector('textarea')?.focus();
  }

  private async load(
    action = '',
    body?: object,
    version?: number
  ): Promise<void> {
    if (this.busy) return;
    if (
      body &&
      (this.executionId
        ? !canSaveCodeFlow()
        : !canEdit() || (action === '/activate' && !canExecute()))
    ) {
      this.editing = this.reviewed = false;
      this.error =
        'Your flow permissions changed. Reload to review available actions.';
      return;
    }
    this.busy = true;
    this.error = '';
    this.reviewed = false;
    const controller = (this.request = new AbortController());
    const path = this.executionId
      ? 'from/' + this.executionId
      : this.flowId + action;
    try {
      const response = await fetchWithAuth(
        base + path + (version ? '?version=' + version : ''),
        {
          method: body ? 'POST' : 'GET',
          signal: controller.signal,
          cache: 'no-store',
          noReplay: !!body,
          headers: body ? { 'Content-Type': 'application/json' } : undefined,
          body: body ? JSON.stringify(body) : undefined,
        }
      );
      if (!response.ok) throw new Error();
      const flow: CodeFlow = await response.json();
      if (controller.signal.aborted) return;
      if (
        !auditActor(flow.flow_id) ||
        (this.flowId && flow.flow_id !== this.flowId)
      )
        throw new Error();
      if (!version && flow.version !== flow.latest_version) throw new Error();
      if (version) {
        if (flow.version !== version || flow.revision !== this.flow?.revision)
          throw new Error();
        this.previous = flow;
      } else {
        this.flow = flow;
        this.previous = undefined;
        this.editing = false;
        this.schedule = null;
        if (this.editOnLoad && !body) void this.edit(flow);
        this.editOnLoad = false;
      }
      if (body)
        currentConsoleSession()?.cache.expire(
          'flows',
          'flows.count',
          'flow.summary',
          'home'
        );
    } catch {
      if (controller.signal.aborted) return;
      this.error = this.executionId
        ? 'Draft save could not be confirmed. Check Flows, source, inputs and access before trying again.'
        : 'Flow unavailable or changed. Reload and verify your access before continuing.';
      if (!this.executionId) {
        this.flow = this.previous = undefined;
        this.editing = false;
      }
    } finally {
      if (!controller.signal.aborted) this.busy = false;
    }
  }

  private async runNow(flow: CodeFlow): Promise<void> {
    if (
      this.busy ||
      this.flow !== flow ||
      !canExecute() ||
      flow.schedule_config ||
      !flow.is_enabled
    )
      return;
    this.busy = true;
    this.error = '';
    const controller = (this.request = new AbortController());
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/flows/' + flow.flow_id + '/trigger',
        {
          method: 'POST',
          headers: { 'If-Match': '"' + flow.revision + '"' },
          signal: controller.signal,
          noReplay: true,
        }
      );
      const executionId = response.ok && auditActor((await response.json()).id);
      if (!executionId) throw new Error();
      if (!controller.signal.aborted)
        Router.go(consoleHref('/console/flows/executions/' + executionId));
    } catch {
      if (!controller.signal.aborted) {
        this.flow = undefined;
        this.error =
          'Could not confirm the run. Check execution history before trying again.';
      }
    } finally {
      if (!controller.signal.aborted) this.busy = false;
    }
  }

  private async save(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (this.busy) return;
    const form = new FormData(event.currentTarget as HTMLFormElement);
    let inputs: unknown;
    try {
      inputs = JSON.parse(String(form.get('inputs')));
      if (
        !inputs ||
        Array.isArray(inputs) ||
        typeof inputs !== 'object' ||
        Object.values(inputs).some(
          (value) =>
            (value !== null && typeof value === 'object') ||
            (typeof value === 'number' && !Number.isFinite(value))
        ) ||
        new TextEncoder().encode(JSON.stringify(inputs)).length > 8192
      )
        throw new Error();
    } catch {
      this.error =
        'Use a JSON object up to 8 KiB with text, numbers, booleans or null.';
      return;
    }
    const settings = { inputs, schedule_config: this.schedule };
    if (this.flow) {
      const { revision, version } = this.flow;
      return this.load('/draft', { revision, version, ...settings });
    }
    const source = String(form.get('source'));
    const name = String(form.get('name')).trim();
    if (!name || !source.trim()) {
      this.error = 'Provide a name and the exact source from the execution.';
      return;
    }
    if (crypto.subtle) {
      const request = this.request;
      const hash = await crypto.subtle.digest(
        'SHA-256',
        new TextEncoder().encode(source)
      );
      if (request?.signal.aborted || this.request !== request || !this.editing)
        return;
      const digest = Array.from(new Uint8Array(hash), (byte) =>
        byte.toString(16).padStart(2, '0')
      ).join('');
      if (digest !== this.sourceDigest) {
        this.error =
          'Source does not match the execution. Check the original text, including whitespace.';
        return;
      }
    }
    return this.load('', { name, source, ...settings });
  }

  private editor() {
    return html`<form class="card" autocomplete="off" @submit=${this.save}>
      <h2>${this.flow ? 'New draft' : 'Save as flow'}</h2>
      <p>
        Use nonsecret values only. Saving creates a disabled version.
        ${this.flow?.is_enabled ? 'This also disables the current version.' : ''}
      </p>
      ${
        !this.flow
          ? html`
              <label
                >Flow name<input required maxlength="120" name="name"
              /></label>
              <label
                >Original JavaScript<textarea
                  rows="6"
                  required
                  spellcheck="false"
                  name="source"
                ></textarea>
              </label>
              <details>
                <summary>Expected source digest</summary>
                <code>${this.sourceDigest}</code>
              </details>
            `
          : nothing
      }
      <label
        >Inputs (JSON object)<textarea
          rows="4"
          name="inputs"
          required
          spellcheck="false"
          .value=${JSON.stringify(this.flow?.inputs ?? {}, null, 2)}
        ></textarea>
      </label>
      <p>
        The function receives these values as its second argument,
        <code>inputs</code>. Use a new execution to change the source.
      </p>
      <label
        ><input
          type="checkbox"
          .checked=${!!this.schedule}
          @change=${(e: Event) => (this.schedule = (e.target as HTMLInputElement).checked ? defaultScheduleConfig() : null)}
        />
        Run on a schedule after activation</label
      >
      ${this.schedule ? html`<schedule-config-editor .value=${this.schedule} @schedule-change=${(event: CustomEvent) => (this.schedule = event.detail.value)}></schedule-config-editor>` : nothing}
      <div class="row">
        <sl-button type="submit" variant="primary" ?disabled=${this.busy}
          >Save disabled draft</sl-button
        >
        <sl-button
          ?disabled=${this.busy}
          @click=${() => {
            this.editing = false;
            this.error = '';
            this.schedule = null;
          }}
          >Cancel</sl-button
        >
      </div>
    </form>`;
  }

  private manage(flow: CodeFlow) {
    const { revision, digest, version, is_enabled } = flow;
    const old = this.previous;
    const editable = canEdit();
    const editing = this.editing && editable;
    return html`
      <div class="page-top">
        <header class="page-head">
          <h1>${visibleLine(flow.name)}</h1>
          <p class="page-state">
            Version ${version} · ${is_enabled ? 'Enabled' : 'Disabled'} ·
            ${flow.mode} · Owner ${flow.owner_id}
          </p>
        </header>
      </div>
      <div class="card">
        <h2>${old ? 'Compare inputs and triggers' : 'Review configuration'}</h2>
        <div class="comparison">
          ${settings(flow)}${old ? settings(old) : nothing}
        </div>
        <h3>Source</h3>
        <pre>${visibleText(flow.source)}</pre>
        <h3>Tool access</h3>
        <ul>
          ${Object.entries(flow.tools).map(
            ([id, name]) =>
              html`<li>
                <strong>${visibleLine(name)}</strong> · ${flow.effects[id]} ·
                ${flow.servers[id] ?? 'Built in'}
                <details>
                  <summary>Tool ID and schema digest</summary>
                  <code>${id}</code><br /><code>${flow.schemas[id]}</code>
                </details>
              </li>`
          )}
        </ul>
        <details>
          <summary>Execution limits and digests</summary>
          <pre>${json(flow.limits)}</pre>
          Source · <code>${flow.source_digest}</code><br />Version ·
          <code>${digest}</code>
        </details>
        ${
          editing
            ? nothing
            : html`
                <p>
                  Each run checks current access and returns only a receipt. If
                  an outcome is withheld, verify what happened at the
                  destination before retrying.
                </p>
                ${
                  flow.mode !== 'read'
                    ? html`<p>
                        Writes need fresh approval in the console. No external
                        notification is sent. Each approval expires after 60
                        seconds or when the 100-second run limit is reached,
                        whichever comes first.
                      </p>`
                    : nothing
                }
                ${
                  is_enabled
                    ? html`<div class="row">
                        ${
                          !flow.schedule_config && !old && canExecute()
                            ? html`<sl-button
                                variant="primary"
                                ?disabled=${this.busy}
                                @click=${() => this.runNow(flow)}
                                >Run now</sl-button
                              >`
                            : nothing
                        }
                        ${
                          editable
                            ? html`<sl-button
                                ?disabled=${this.busy}
                                @click=${() => this.load('/disable', { revision })}
                                >Disable flow</sl-button
                              >`
                            : nothing
                        }
                      </div>`
                    : !old && editable && canExecute()
                      ? html`<label
                            ><input
                              type="checkbox"
                              .checked=${this.reviewed}
                              @change=${(e: Event) => (this.reviewed = (e.target as HTMLInputElement).checked)}
                            />
                            I reviewed version ${version}, including its inputs,
                            tools and trigger.</label
                          >
                          <sl-button
                            variant="primary"
                            ?disabled=${!this.reviewed || this.busy}
                            @click=${() => this.reviewed && this.load('/activate', { revision, digest })}
                            >Activate version ${version}</sl-button
                          >`
                      : nothing
                }
              `
        }
      </div>
      ${
        editing
          ? this.editor()
          : html`<div class="row">
              ${
                editable
                  ? html`<sl-button
                      ?disabled=${this.busy}
                      @click=${() => this.edit(flow)}
                      >Edit inputs or trigger</sl-button
                    >`
                  : nothing
              }
              ${
                version > 1
                  ? html`<form
                      class="row"
                      @submit=${(e: SubmitEvent) => {
                        e.preventDefault();
                        void this.load(
                          '',
                          undefined,
                          Number(
                            new FormData(e.target as HTMLFormElement).get(
                              'version'
                            )
                          )
                        );
                      }}
                    >
                      <label
                        >Compare version<input
                          type="number"
                          required
                          name="version"
                          min="1"
                          max=${version - 1}
                          .value=${String(version - 1)} /></label
                      ><sl-button type="submit" ?disabled=${this.busy}
                        >Compare</sl-button
                      >
                    </form>`
                  : nothing
              }
            </div>`
      }
      ${
        old
          ? html`${
                editable
                  ? html`<p>
                      Restoring version ${old.version} creates a disabled draft.
                      ${is_enabled ? 'This disables the current version.' : ''}
                    </p>`
                  : nothing
              }
              <div class="row">
                ${
                  editable
                    ? html`<sl-button
                        ?disabled=${this.busy}
                        @click=${() => this.load('/draft', { revision, version: old.version, inputs: old.inputs, schedule_config: old.schedule_config })}
                        >Restore version ${old.version} as draft</sl-button
                      >`
                    : nothing
                }
                <sl-button @click=${() => (this.previous = undefined)}
                  >Close comparison</sl-button
                >
              </div>`
          : nothing
      }
    `;
  }

  render() {
    const flow = this.flow;
    if (this.executionId && (!this.available || !canSaveCodeFlow()))
      return nothing;
    return html`
      ${
        !this.executionId && !flow
          ? html`<div class="page-top">
              <header class="page-head"><h1>Code Mode flow</h1></header>
            </div>`
          : nothing
      }
      ${
        this.executionId
          ? flow
            ? html`<p>
                Draft saved.
                ${hasPermission(currentConsoleSession()?.permissions, 'view_flows') ? html`<a href=${'/console/code-flows/' + flow.flow_id}>Review ${visibleLine(flow.name)}</a>` : nothing}
              </p>`
            : this.editing
              ? this.editor()
              : html`<sl-button @click=${() => (this.editing = true)}
                  >Save as flow</sl-button
                >`
          : flow
            ? keyed(flow.revision, this.manage(flow))
            : this.flowId && this.error
              ? html`<sl-button @click=${() => this.load()}
                  >Reload flow</sl-button
                >`
              : nothing
      }
      <div role="status">${this.busy ? 'Updating…' : nothing}</div>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
    `;
  }
}
