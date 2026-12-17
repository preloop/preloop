/**
 * The agent's keys on its Access tab, each with a comparison of what a call
 * through that key would do against the saved access.
 *
 * Preview only: the server predicts the calls, nothing runs and nothing is
 * saved. An issued key is compared through its own binding
 * (`credential_id`); a key that no tool set limits can be compared with a
 * chosen tool set (`key_tool_set_id`). Cancel discards the comparison.
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import type SlSelect from '@shoelace-style/shoelace/dist/components/select/select.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { currentConsoleSession } from '../console-session';
import {
  AgentAccessError,
  previewSavedAgent,
  readSavedAgentAccess,
  type AgentAccessComparison,
  type AgentKeyBinding,
} from '../services/agent-access';
import { toolSetRequest, type ToolSet } from '../services/tool-sets';
import { readPreviewChoices } from './effective-access-preview';
import { outcomeLabel } from './what-this-allows';

/** The server compares at most five calls at once. */
export const MAX_COMPARED_TOOLS = 5;

const DENIED =
  'You cannot compare keys here. An account admin can review your access.';
const GONE = 'This key or tool set is no longer available.';
const STALE = 'Access changed since you compared. Compare again.';

interface Comparison {
  credentialId: string;
  /** For a key no tool set limits: the set to compare with. */
  toolSetId: string;
  toolIds: string[];
  loading: boolean;
  rows: AgentAccessComparison[] | null;
  error: string;
}

@customElement('agent-key-compare')
export class AgentKeyCompare extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      .key {
        border-top: 1px solid
          var(--console-border-color, var(--sl-color-neutral-200));
        padding: var(--sl-spacing-small) 0;
      }
      .key:first-child {
        border-top: 0;
      }
      .line {
        align-items: baseline;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        justify-content: space-between;
      }
      .name {
        font-weight: var(--sl-font-weight-semibold);
        overflow-wrap: anywhere;
      }
      .meta,
      .empty {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .compare {
        display: grid;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-small);
      }
      .compare sl-select {
        max-width: 28em;
      }
      .rows li {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-small);
        justify-content: space-between;
        padding: var(--sl-spacing-2x-small) 0;
      }
      .rows li span:first-child {
        overflow-wrap: anywhere;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
        font-size: var(--console-text-meta);
        margin: 0;
      }
    `,
  ];

  @property() agentId = '';

  @state() private keys: AgentKeyBinding[] | null = null;
  @state() private loadError = '';
  @state() private denied = false;
  @state() private comparison: Comparison | null = null;
  @state() private sets: ToolSet[] | null = null;
  @state() private tools: { id: string; name: string; detail: string }[] = [];
  /** Tool set names this agent's saved access already names. */
  private setNames = new Map<string, string>();
  private revision = '';
  private read?: AbortController;
  private compareRead?: AbortController;
  private release?: () => void;

  connectedCallback(): void {
    super.connectedCallback();
    // Sign-out or account change: drop everything this block has read.
    this.release = currentConsoleSession()?.cache.onDispose(() => {
      this.read?.abort();
      this.discard();
      this.keys = null;
      this.revision = '';
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.read?.abort();
    this.compareRead?.abort();
    this.release?.();
  }

  protected updated(changed: Map<string, unknown>): void {
    if (changed.has('agentId')) {
      this.discard();
      void this.load();
    }
  }

  /** Read the saved keys and the revision a comparison is checked against. */
  async load(): Promise<void> {
    this.read?.abort();
    const read = (this.read = new AbortController());
    const agentId = this.agentId;
    if (!agentId) return;
    this.loadError = '';
    try {
      const saved = await readSavedAgentAccess(agentId, read.signal);
      if (read.signal.aborted || agentId !== this.agentId) return;
      this.revision = saved.revision;
      this.setNames = new Map(
        (saved.assignments ?? []).map((a) => [a.tool_set_id, a.name])
      );
      this.keys = saved.credentials ?? [];
      this.denied = false;
    } catch (error) {
      if (read.signal.aborted || agentId !== this.agentId) return;
      const status = error instanceof AgentAccessError ? error.status : 0;
      if (status === 403 || status === 404) {
        this.denied = true;
        this.keys = null;
      } else {
        this.loadError = 'Could not load this agent’s keys.';
      }
    }
  }

  private discard(): void {
    this.compareRead?.abort();
    this.compareRead = undefined;
    this.comparison = null;
  }

  private async open(key: AgentKeyBinding): Promise<void> {
    this.discard();
    this.comparison = {
      credentialId: key.credential_id,
      toolSetId: '',
      toolIds: [],
      loading: false,
      rows: null,
      error: '',
    };
    const choices = readPreviewChoices(undefined, true);
    if (choices.hit) this.tools = choices.hit.value.tools;
    const needsSet = !key.tool_set_id && this.sets === null;
    try {
      const [fresh, sets] = await Promise.all([
        choices.refresh,
        needsSet ? toolSetRequest<ToolSet[]>() : Promise.resolve(this.sets),
      ]);
      this.tools = fresh.tools;
      this.sets = sets;
    } catch {
      if (this.comparison?.credentialId === key.credential_id)
        this.comparison = {
          ...this.comparison,
          error: 'Could not load the tools to compare.',
        };
    }
  }

  private edit(change: Partial<Comparison>): void {
    if (!this.comparison) return;
    this.compareRead?.abort();
    // Any edit makes the last result stale: show it no longer.
    this.comparison = {
      ...this.comparison,
      ...change,
      rows: null,
      error: '',
      loading: false,
    };
  }

  private async compare(): Promise<void> {
    const current = this.comparison;
    const key = this.keys?.find(
      (k) => k.credential_id === current?.credentialId
    );
    if (!current || !key || !current.toolIds.length) return;
    if (!key.tool_set_id && !current.toolSetId) return;
    this.compareRead?.abort();
    const read = (this.compareRead = new AbortController());
    const agentId = this.agentId;
    this.comparison = { ...current, loading: true, rows: null, error: '' };
    try {
      const projected = await previewSavedAgent(
        agentId,
        this.revision,
        key.tool_set_id
          ? { credential_id: key.credential_id, tool_ids: current.toolIds }
          : { key_tool_set_id: current.toolSetId, tool_ids: current.toolIds },
        read.signal
      );
      if (read.signal.aborted || agentId !== this.agentId) return;
      this.comparison = {
        ...this.comparison!,
        loading: false,
        rows: projected.samples,
      };
    } catch (error) {
      if (read.signal.aborted || agentId !== this.agentId) return;
      const status = error instanceof AgentAccessError ? error.status : 0;
      if (status === 403) {
        this.discard();
        this.denied = true;
        this.keys = null;
        return;
      }
      if (status === 409) {
        // The saved access moved: read it again and keep the choices.
        await this.load();
        if (!this.keys?.some((k) => k.credential_id === current.credentialId)) {
          this.discard();
          return;
        }
      }
      if (!this.comparison) return;
      this.comparison = {
        ...this.comparison,
        loading: false,
        error:
          status === 409
            ? STALE
            : status === 404
              ? GONE
              : 'Could not load a reliable preview.',
      };
    }
  }

  private toolName(id: string): string {
    return (
      this.tools.find((tool) => tool.id === id)?.name ??
      id.split('/').slice(1).join('/')
    );
  }

  private renderCompare(key: AgentKeyBinding, current: Comparison) {
    const ready =
      current.toolIds.length > 0 && (!!key.tool_set_id || !!current.toolSetId);
    return html`<div class="compare" data-key-compare>
      <p class="meta">Preview only. No call runs and nothing is saved.</p>
      ${
        key.tool_set_id
          ? nothing
          : html`<sl-select
              size="small"
              label="Limit this key to"
              placeholder="Choose a tool set"
              hoist
              data-key-set
              value=${current.toolSetId}
              @sl-change=${(event: Event) =>
                this.edit({
                  toolSetId: String((event.target as SlSelect).value),
                })}
            >
              ${(this.sets ?? []).map(
                (set) =>
                  html`<sl-option value=${set.id}>${set.name}</sl-option>`
              )}
            </sl-select>`
      }
      <sl-select
        size="small"
        label="Calls to compare"
        help-text=${`Up to ${MAX_COMPARED_TOOLS} tools`}
        placeholder="Choose tools"
        multiple
        max-options-visible="2"
        hoist
        data-key-tools
        .value=${current.toolIds}
        @sl-change=${(event: Event) => {
          const value = (event.target as SlSelect).value;
          const ids = (Array.isArray(value) ? value : [value]).map(String);
          this.edit({ toolIds: ids.slice(0, MAX_COMPARED_TOOLS) });
        }}
      >
        ${this.tools.map(
          (tool) =>
            html`<sl-option
              value=${tool.id}
              ?disabled=${
                current.toolIds.length >= MAX_COMPARED_TOOLS &&
                !current.toolIds.includes(tool.id)
              }
              >${tool.name}${tool.detail ? html` · ${tool.detail}` : nothing}</sl-option
            >`
        )}
      </sl-select>
      ${current.error ? html`<p role="alert">${current.error}</p>` : nothing}
      ${
        current.loading
          ? html`<div aria-busy="true" aria-label="Comparing">
              <sl-skeleton effect="none"></sl-skeleton>
            </div>`
          : current.rows
            ? current.rows.length
              ? html`<ul class="rows" data-key-rows>
                  ${current.rows.map(
                    (row) =>
                      html`<li>
                        <span>${this.toolName(row.tool_id)}</span>
                        <span class="meta"
                          >Saved ${outcomeLabel(row.before.outcome)} · With this
                          key ${outcomeLabel(row.preview.outcome)}</span
                        >
                      </li>`
                  )}
                </ul>`
              : html`<p class="empty">No tool calls to compare yet.</p>`
            : nothing
      }
      <div class="actions">
        <sl-button
          size="small"
          data-key-run
          ?disabled=${!ready || current.loading}
          @click=${() => void this.compare()}
          >Compare</sl-button
        >
        <sl-button
          size="small"
          variant="text"
          data-key-cancel
          @click=${() => this.discard()}
          >Cancel</sl-button
        >
      </div>
    </div>`;
  }

  private renderKey(key: AgentKeyBinding) {
    const current =
      this.comparison?.credentialId === key.credential_id
        ? this.comparison
        : null;
    const set = key.tool_set_id
      ? (this.setNames.get(key.tool_set_id) ??
        this.sets?.find((s) => s.id === key.tool_set_id)?.name ??
        'a tool set')
      : '';
    return html`<li class="key" data-key=${key.credential_id}>
      <div class="line">
        <span class="name">${key.name}</span>
        <span class="meta"
          >${key.tool_set_id ? `Limited to ${set}` : 'Not limited to a tool set'}${
            key.can_call ? '' : ' · Cannot call'
          }${
            key.expires_at
              ? ` · Expires ${new Date(key.expires_at).toLocaleDateString()}`
              : ''
          }</span
        >
        ${
          current || !key.can_call
            ? nothing
            : html`<sl-button
                size="small"
                variant="text"
                data-key-open
                @click=${() => void this.open(key)}
                >Compare access</sl-button
              >`
        }
      </div>
      ${current ? this.renderCompare(key, current) : nothing}
    </li>`;
  }

  render() {
    if (this.denied) return html`<p class="empty">${DENIED}</p>`;
    if (this.loadError)
      return html`<p role="alert">
        ${this.loadError}
        <sl-button size="small" @click=${() => void this.load()}
          >Try again</sl-button
        >
      </p>`;
    if (!this.keys)
      return html`<div aria-busy="true" aria-label="Loading keys">
        <sl-skeleton effect="none"></sl-skeleton>
      </div>`;
    if (!this.keys.length)
      return html`<p class="empty">This agent has no keys.</p>`;
    return html`<ul>
      ${this.keys.map((key) => this.renderKey(key))}
    </ul>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-key-compare': AgentKeyCompare;
  }
}
