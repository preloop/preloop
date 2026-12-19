import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { fetchWithAuth, getAllFlowSummaries, type FlowSummary } from '../api';
import { REST_API_PREFIX } from '../api-path';

type Scope = 'project' | 'flows' | 'account';

@customElement('flow-review-grant')
export class FlowReviewGrant extends LitElement {
  @property({ attribute: false }) loadFlows = getAllFlowSummaries;
  @property() flowId = '';
  @property({ attribute: false }) checkAccess?: (atSubmit?: boolean) => boolean;
  private generation = 0;
  @state() private mode: Scope = 'project';
  @state() private selected: string[] = [];
  @state() private project = '';
  @state() private excluded: string[] = [];
  @state() private includeDisabled = false;
  @state() private flows: FlowSummary[] = [];
  @state() private loaded = false;
  @state() private saving = false;
  @state() private message = '';

  connectedCallback(): void {
    super.connectedCallback();
    if (this.hasUpdated && !this.loaded && this.flowId) void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.generation++;
    this.saving = false;
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    if (changed.has('flowId')) {
      this.generation++;
      this.saving = false;
      if (this.flowId) void this.load();
      else this.loaded = false;
    }
  }

  private path(id: string): string {
    return REST_API_PREFIX + '/flows/' + id + '/review-grant';
  }

  private async load(): Promise<void> {
    const id = this.flowId;
    const generation = this.generation;
    this.loaded = false;
    this.message = '';
    try {
      const [response, flows] = await Promise.all([
        fetchWithAuth(this.path(id)),
        this.loadFlows(),
      ]);
      if (!response.ok || flows.truncated)
        throw new Error('Could not load review scope.');
      const grant = await response.json();
      if (generation !== this.generation || id !== this.flowId) return;
      this.mode = grant.mode;
      this.selected = grant.flow_ids;
      this.project = grant.project_id ?? '';
      this.excluded = grant.exclude_flow_ids ?? [];
      this.includeDisabled = grant.include_disabled ?? false;
      this.flows = flows.flows.filter((f) => f.id !== id && !f.is_preset);
      this.loaded = true;
    } catch (error) {
      if (generation === this.generation && id === this.flowId)
        this.message = (error as Error).message;
    }
  }

  private async save(): Promise<void> {
    const id = this.flowId;
    const check = this.checkAccess;
    const generation = this.generation;
    const current = (atSubmit = false) =>
      this.isConnected &&
      this.flowId === id &&
      this.generation === generation &&
      check?.(atSubmit) !== false;
    if (!id || !this.loaded || this.saving || !current(true)) return;
    this.saving = true;
    try {
      const r = await fetchWithAuth(this.path(id), {
        method: 'PUT',
        noReplay: true,
        isCurrent: current,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mode: this.mode,
          flow_ids: this.mode === 'flows' ? this.selected : [],
          project_id:
            this.mode === 'project' ? this.project.trim() || null : null,
          exclude_flow_ids: this.mode === 'flows' ? [] : this.excluded,
          include_disabled: this.mode !== 'flows' && this.includeDisabled,
        }),
      });
      if (!r.ok) throw new Error('Could not save the selected review scope.');
      if (current()) this.message = 'Review scope saved.';
    } catch (error) {
      if (current()) this.message = (error as Error).message;
    } finally {
      if (generation === this.generation) this.saving = false;
    }
  }

  render() {
    return html`<fieldset ?disabled=${!this.loaded || this.saving}>
        <legend>May review flows</legend>
        <select
          aria-label="Review scope"
          .value=${this.mode}
          @change=${(e: Event) => {
            this.mode = (e.target as HTMLSelectElement).value as Scope;
            this.message = '';
          }}
        >
          <option value="project">One project</option>
          <option value="flows">Selected flows</option>
          <option value="account">All flows in this account</option>
        </select>
        ${
          this.mode === 'project'
            ? html`<label
                >Project ID (defaults to this flow’s project)
                <input
                  .value=${this.project}
                  @input=${(e: Event) => (this.project = (e.target as HTMLInputElement).value)}
              /></label>`
            : nothing
        }
        ${
          this.mode === 'flows'
            ? html`<label
                >Flows
                <select
                  multiple
                  @change=${(e: Event) => (this.selected = Array.from((e.target as HTMLSelectElement).selectedOptions, (o) => o.value))}
                >
                  ${this.flows.map((f) => html`<option value=${f.id} .selected=${this.selected.includes(f.id)}>${f.name}</option>`)}
                </select></label
              >`
            : nothing
        }
        ${
          this.mode !== 'flows'
            ? html`<label
                  >Except these flows
                  <select
                    multiple
                    @change=${(e: Event) => (this.excluded = Array.from((e.target as HTMLSelectElement).selectedOptions, (o) => o.value))}
                  >
                    ${this.flows.map((f) => html`<option value=${f.id} .selected=${this.excluded.includes(f.id)}>${f.name}</option>`)}
                  </select></label
                >
                <label class="inline"
                  ><input
                    type="checkbox"
                    .checked=${this.includeDisabled}
                    @change=${(e: Event) => (this.includeDisabled = (e.target as HTMLInputElement).checked)}
                  />
                  Include disabled flows</label
                >`
            : nothing
        }
        <sl-button
          size="small"
          ?disabled=${!this.loaded || this.saving || (this.mode === 'flows' && !this.selected.length)}
          @click=${this.save}
          >Save review scope</sl-button
        >
      </fieldset>
      <span role="status">${this.message}</span>`;
  }

  static styles = css`
    fieldset {
      margin: 1rem 0 0;
      padding: 1rem;
      border: 1px solid var(--console-hairline);
      display: grid;
      gap: 0.7rem;
      justify-items: start;
    }
    label {
      display: grid;
      gap: 0.25rem;
    }
    label.inline {
      display: flex;
      align-items: center;
    }
    select,
    input {
      font: inherit;
      background: var(--console-surface);
      color: var(--sl-color-neutral-900);
      border: 1px solid var(--sl-color-neutral-400);
      border-radius: 0.3rem;
      padding: 0.4rem;
      max-width: 100%;
    }
  `;
}
