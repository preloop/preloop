import './effective-access-preview';
import './what-this-allows';
import { keyed } from 'lit/directives/keyed.js';
import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type TemplateResult,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { deleteApiKey, fetchWithAuth, getAccountAgents } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import type { ToolSet } from '../services/tool-sets';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import { confirmDialog } from './confirm-dialog';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';

/** The secret exists only in this dialog, for one successful redemption. */
/** The focused element, looking through open shadow roots. */
function deepActiveElement(): HTMLElement | undefined {
  let active: Element | null = document.activeElement;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement;
  return active instanceof HTMLElement && active !== document.body
    ? active
    : undefined;
}

@customElement('issue-key')
export class IssueKey extends LitElement {
  @property({ attribute: false }) sets: ToolSet[] | null = null;
  @state() private open = false;
  private returnTo?: HTMLElement;
  @state() private busy = false;
  @state() private name = '';
  @state() private agent = '';
  @state() private purpose = 'integration';
  @state() private access = 'read';
  @state() private days = '30';
  @state() private setId = '';
  @state() private handle = '';
  @state() private sample = false;
  @state() private secret = '';
  @state() private error = '';
  @state() private agents: { id: string; display_name: string }[] = [];
  private keyId = '';
  private generation = 0;
  private search = 0;
  private release?: () => void;

  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    css`
      .fields {
        display: grid;
        gap: var(--sl-spacing-medium);
      }
      p,
      h3 {
        margin: 0;
      }
      h3 {
        font-size: var(--console-text-card-title);
      }
      li {
        border-top: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-small);
      }
      ul {
        list-style: none;
        padding: 0;
        margin: 0;
      }
      p,
      li {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        line-height: var(--console-prose-leading);
      }
      code {
        user-select: all;
        overflow-wrap: anywhere;
      }
      @media (max-width: 767px) {
        sl-dialog::part(panel) {
          width: 100%;
          height: 100dvh;
          max-height: 100dvh;
          max-width: 100%;
          border-radius: 0;
        }
        sl-dialog::part(body) {
          overflow: auto;
        }
        sl-dialog::part(footer) {
          padding-bottom: calc(
            var(--sl-spacing-medium) + env(safe-area-inset-bottom)
          );
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base),
        sl-select::part(combobox),
        sl-input::part(base) {
          min-height: 44px;
        }
      }
    `,
  ];

  /** The signal closes the form when the console opens another one. */
  show(signal?: AbortSignal): void {
    if (this.open || signal?.aborted) return;
    const session = currentConsoleSession();
    if (!session?.enabled) return;
    this.release = session.cache.onDispose(this.close);
    this.returnTo = deepActiveElement();
    this.open = true;
    signal?.addEventListener(
      'abort',
      () => {
        // A created key is shown once. It never closes by itself.
        if (!this.secret && !this.busy) this.close();
      },
      { once: true }
    );
  }

  /**
   * The dialog itself only knows the outermost shadow host, so closing it
   * (Escape included) would drop focus to the page body. Put it back on
   * the control that opened the dialog.
   */
  private restoreFocus = (event: Event): void => {
    if (event.target !== event.currentTarget) return;
    const target = this.returnTo;
    this.returnTo = undefined;
    if (target?.isConnected) target.focus();
  };

  private close = (): void => {
    ++this.generation;
    ++this.search;
    this.release?.();
    this.open = this.busy = false;
    this.secret =
      this.handle =
      this.name =
      this.error =
      this.agent =
      this.setId =
      this.keyId =
        '';
    this.purpose = 'integration';
    this.days = '30';
    this.access = 'read';
    this.sample = false;
    this.agents = [];
  };

  disconnectedCallback(): void {
    this.close();
    super.disconnectedCallback();
  }

  private async findAgents(query = ''): Promise<void> {
    const search = ++this.search;
    this.agent = '';
    this.agents = [];
    try {
      const data = await getAccountAgents({ query, limit: 50 });
      if (search === this.search)
        this.agents = data.items.filter(
          (row) => row.lifecycle_state === 'active' && !row.is_shared
        );
    } catch {
      if (search === this.search)
        this.error = 'Cannot load agents. Check your access and try again.';
    }
  }

  private changed(): void {
    currentConsoleSession()?.cache.invalidate(
      'api-keys',
      'api-keys.count',
      'settings:API keys',
      'api-key'
    );
    this.dispatchEvent(new CustomEvent('keys-changed'));
  }

  private async submit(): Promise<void> {
    if (this.busy || !this.open) return;
    const generation = this.generation;
    const issue = !!this.handle;
    this.error = '';
    this.busy = true;
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/auth/api-keys/' + (issue ? 'reveal' : 'review'),
        {
          method: 'POST',
          cache: 'no-store',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: this.name.trim(),
            days: Number(this.days) || null,
            access: this.access,
            agent_id: this.purpose === 'agent' ? this.agent : null,
            tool_set_id: this.setId || null,
            ...(issue ? { handle: this.handle } : {}),
          }),
        }
      );
      if (generation !== this.generation) return;
      if (!response.ok) {
        this.handle = '';
        this.error =
          response.status === 403
            ? 'Sign in again or choose an allowed scope.'
            : response.status === 409
              ? 'Check for an existing key with this name and review the change again.'
              : 'Could not save this key. Check your access and try again.';
        if (issue) this.changed();
        return;
      }
      const result = await response.json();
      if (generation !== this.generation) return;
      if (!issue) {
        this.handle = result.handle;
        return;
      }
      this.handle = '';
      this.keyId = result.id;
      this.secret = result.key;
      this.changed();
    } catch {
      if (generation !== this.generation) return;
      this.error = issue
        ? 'Could not verify creation. Check your keys before trying again.'
        : 'Could not review the key. Try again.';
      if (issue) this.changed();
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async revoke(): Promise<void> {
    const id = this.keyId;
    if (
      !(await confirmDialog({
        title: 'Revoke API key',
        message: 'Requests using this key will fail immediately.',
        confirmLabel: 'Revoke key',
        variant: 'danger',
      })) ||
      id !== this.keyId
    )
      return;
    this.busy = true;
    try {
      await deleteApiKey(id);
      this.changed();
      this.close();
    } catch {
      this.error = 'Could not revoke the key. Check its current state.';
    } finally {
      this.busy = false;
    }
  }

  private fields(): TemplateResult {
    const session = currentConsoleSession();
    const agent = this.purpose === 'agent';
    const locked = this.busy || !!this.handle;
    const selected = this.sets?.find((set) => set.id === this.setId);
    return html`
      <sl-input
        autofocus
        label="Key name"
        data-agent-field="name"
        maxlength="100"
        .value=${this.name}
        ?disabled=${locked}
        @sl-input=${(e: Event) => (this.name = (e.target as HTMLInputElement).value)}
      ></sl-input>
      <sl-select
        label="Purpose"
        .value=${this.purpose}
        ?disabled=${locked}
        @sl-change=${(e: Event) => {
          this.purpose = (e.target as HTMLSelectElement).value;
          this.agent = '';
          this.access = 'read';
          if (this.purpose === 'agent') void this.findAgents();
        }}
      >
        <sl-option value="integration">Integration</sl-option>
        ${session && hasPermission(session.permissions, 'manage_own_agents') ? html`<sl-option value="agent">Agent</sl-option>` : nothing}
      </sl-select>
      ${
        agent
          ? html`
              ${locked ? nothing : html`<sl-input label="Search agents" @sl-input=${(e: Event) => this.findAgents((e.target as HTMLInputElement).value)}></sl-input>`}
              <sl-select
                label="Agent"
                .value=${this.agent}
                ?disabled=${locked}
                @sl-change=${(e: Event) => (this.agent = (e.target as HTMLSelectElement).value)}
              >
                ${this.agents.map((item) => html`<sl-option value=${item.id}>${item.display_name}</sl-option>`)}
              </sl-select>
              ${
                !this.agents.length
                  ? html`<a
                        href="/console/agents"
                        target="_blank"
                        rel="noopener"
                        >Add an agent</a
                      >
                      <sl-button @click=${() => this.findAgents()}
                        >Refresh agents</sl-button
                      >`
                  : nothing
              }
            `
          : nothing
      }
      <sl-select
        label="Access"
        .value=${this.access}
        ?disabled=${locked}
        @sl-change=${(e: Event) => {
          this.access = (e.target as HTMLSelectElement).value;
          if (this.access === 'personal') this.setId = '';
        }}
      >
        <sl-option value="read">Read only · MCP</sl-option>
        <sl-option value="write">Read and call tools · MCP</sl-option>
        ${!agent && new URLSearchParams(location.search).get('purpose') !== 'mcp_client' ? html`<sl-option value="personal">Personal API access</sl-option>` : nothing}
      </sl-select>
      ${
        this.access !== 'personal' && (agent || this.sets?.length)
          ? html`
              <sl-select
                label="Tool set"
                placeholder=${agent ? 'Choose a tool set' : 'Use existing limits'}
                .value=${this.setId}
                ?disabled=${locked}
                clearable
                @sl-change=${(e: Event) => (this.setId = (e.target as HTMLSelectElement).value)}
              >
                ${this.sets?.filter((set) => set.enabled).map((set) => html`<sl-option value=${set.id}>${set.name}</sl-option>`)}
              </sl-select>
              ${agent && !this.sets?.some((set) => set.enabled) ? html`<p>Ask an account manager for an enabled tool set.</p>` : nothing}
            `
          : nothing
      }
      <sl-select
        label="Expiry"
        data-agent-field="expiry"
        .value=${this.days}
        ?disabled=${locked}
        @sl-change=${(e: Event) => (this.days = (e.target as HTMLSelectElement).value)}
      >
        ${[7, 30, 90, 180, 365].map((days) => html`<sl-option value=${String(days)} data-agent-name=${`${days}days`}>${days} days</sl-option>`)}
        <sl-option value="0">No expiry</sl-option>
      </sl-select>
      <section>
        <h3>What this allows</h3>
        <ul>
          <li>
            List available tools · Allowed within
            ${selected?.name || 'your current access'}.
          </li>
          <li>
            Run a tool ·
            ${this.access === 'read' ? 'Refused. Read access covers discovery only.' : 'Current sign-in, approval and tool rules apply.'}
          </li>
          <li>
            ${selected ? 'Outside this set · Refused.' : this.access === 'personal' ? 'This key can use the API with your permissions.' : 'Other API requests · No general API access.'}
          </li>
          <li>Provider sign-in · Cannot tell yet. No request has been sent.</li>
        </ul>
        ${
          session &&
          this.access === 'write' &&
          (!agent || (this.agent && this.setId)) &&
          hasPermission(session.permissions, 'manage_account')
            ? html`
                ${keyed(
                  [this.agent, this.setId].join(':'),
                  html`<what-this-allows
                    heading="Example calls"
                    .allowCustom=${false}
                    .subject=${{
                      kind: agent ? 'agent' : 'member',
                      id: agent
                        ? this.agent
                        : session.cache.scope.effectivePerson,
                    }}
                    .keyBinding=${true}
                    .assign=${!!this.setId}
                    .toolSetId=${this.setId}
                  ></what-this-allows>`
                )}
                <details
                  @toggle=${(event: Event) => (this.sample = (event.target as HTMLDetailsElement).open)}
                >
                  <summary>Try a tool call</summary>
                  <p>
                    Check the caller’s rules and key limits with sample
                    arguments. No tool will run.
                  </p>
                  ${
                    this.sample
                      ? keyed(
                          [this.agent, this.setId].join(':'),
                          html`
                            <effective-access-preview
                              .fixedCaller=${true}
                              .subject=${{ kind: agent ? 'agent' : 'member', id: agent ? this.agent : session.cache.scope.effectivePerson }}
                              .keyBinding=${true}
                              .assign=${!!this.setId}
                              .toolSetId=${this.setId}
                            ></effective-access-preview>
                          `
                        )
                      : nothing
                  }
                </details>
              `
            : nothing
        }
        ${this.days === '0' ? html`<p>This key remains valid until you revoke it.</p>` : nothing}
      </section>
      ${this.handle ? html`<strong role="status">Review these limits. Only you will see the key, once.</strong>` : nothing}
    `;
  }

  render(): TemplateResult {
    const missing =
      !this.name.trim() ||
      (this.purpose === 'agent' && (!this.agent || !this.setId));
    return html`<sl-dialog
      data-agent-form=${this.open && !this.secret ? 'key.issue' : nothing}
      label=${this.secret ? 'Copy your key' : 'Create API key'}
      .open=${this.open}
      @sl-request-close=${(event: CustomEvent<{ source: string }>) => {
        if (
          this.busy ||
          (this.secret && event.detail.source !== 'close-button')
        )
          event.preventDefault();
      }}
      @sl-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.close();
      }}
      @sl-after-hide=${this.restoreFocus}
    >
      <div class="fields">
        ${
          this.secret
            ? html`
                <p>Copy this key now. It cannot be shown again.</p>
                <code>${this.secret}</code
                ><sl-copy-button
                  .value=${this.secret}
                  copy-label="Copy key once"
                  ><span slot="copy-icon">Copy key once</span></sl-copy-button
                >
                <p>
                  Waiting for first use. Check last activity on the key page.
                </p>
                <sl-button variant="danger" outline @click=${this.revoke}
                  >Revoke key</sl-button
                >
              `
            : this.open
              ? this.fields()
              : nothing
        }
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      </div>
      ${
        this.secret
          ? html`<sl-button slot="footer" variant="primary" @click=${this.close}
              >Done</sl-button
            >`
          : html` <sl-button
                slot="footer"
                ?disabled=${this.busy}
                @click=${this.close}
                >Cancel</sl-button
              >
              ${this.handle ? html`<sl-button slot="footer" ?disabled=${this.busy} @click=${() => (this.handle = '')}>Edit</sl-button>` : nothing}
              <sl-button
                slot="footer"
                variant="primary"
                ?loading=${this.busy}
                ?disabled=${missing || this.busy}
                @click=${this.submit}
                >${this.handle ? 'Create API key' : 'Review access'}</sl-button
              >`
      }
    </sl-dialog>`;
  }
}
