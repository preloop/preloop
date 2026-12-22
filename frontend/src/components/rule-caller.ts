import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { listConnectedMcpClients } from '../api';
import type { CallerScope } from '../utils/rule-journey';
import { request } from './tool-directory';

type Choice = { id: string; name: string };

/** Keep incomplete selections explicit so a missing caller cannot widen a rule. */
@customElement('rule-caller')
export class RuleCaller extends LitElement {
  @property({ attribute: false }) caller?: CallerScope;
  @property({ type: Boolean }) agents = false;
  @state() private choices?: Choice[];
  @state() private failed = false;
  private generation = 0;

  static styles = css`
    :host {
      display: block;
      margin-block: 0.5rem;
    }
    .fields {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr));
      gap: 0.75rem;
    }
    label {
      display: grid;
      gap: 0.4rem;
      font-size: var(--sl-font-size-small);
      font-weight: 500;
      min-width: 0;
    }
    select {
      font: inherit;
      font-weight: 400;
      width: 100%;
      min-width: 0;
      padding: 0 0.5rem;
      min-height: 2.4rem;
      background: var(--sl-input-background-color);
      color: var(--sl-input-color);
      border: 1px solid var(--sl-input-border-color);
      border-radius: var(--sl-border-radius-medium);
    }
    small {
      display: block;
      margin-top: 0.5rem;
      color: var(--console-help-color);
    }
  `;

  protected willUpdate(changes: PropertyValues<this>): void {
    if (
      changes.has('caller') &&
      changes.get('caller')?.kind !== this.caller?.kind
    )
      void this.load();
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    this.choices = undefined;
    this.failed = false;
    if (!this.caller) return;
    try {
      const rows =
        this.caller.kind === 'agent'
          ? await request<Choice[]>('/scoped-rules/agents')
          : (await listConnectedMcpClients()).map((c) => ({
              id: c.user_id + ':' + c.client_id,
              name: [
                c.client_name || 'MCP client',
                c.user_name,
                c.client_id.slice(-8),
              ].join(' · '),
            }));
      if (generation === this.generation) this.choices = rows;
    } catch {
      if (generation === this.generation) this.failed = true;
    }
  }

  private choose(kind?: CallerScope['kind'], choice?: Choice): void {
    this.dispatchEvent(
      new CustomEvent<CallerScope | undefined>('caller-change', {
        detail: kind
          ? { kind, id: choice?.id || '', label: choice?.name || '' }
          : undefined,
      })
    );
  }

  render(): unknown {
    const scope = this.caller;
    const label = scope?.kind === 'agent' ? 'Agent' : 'Connected MCP client';
    return html`<div class="fields">
        <label
          >Applies to
          <select
            aria-label="Applies to"
            @change=${(event: Event) => {
              const kind = (event.target as HTMLSelectElement).value;
              this.choose(
                kind === 'agent' || kind === 'client' ? kind : undefined
              );
            }}
          >
            <option value="all" ?selected=${!scope}>All callers</option>
            ${this.agents || scope?.kind === 'agent' ? html`<option value="agent" ?selected=${scope?.kind === 'agent'}>A specific agent</option>` : nothing}
            <option value="client" ?selected=${scope?.kind === 'client'}>
              A specific connected MCP client
            </option>
          </select>
        </label>
        ${
          scope
            ? html`<label
                >${label}
                <select
                  aria-label=${label}
                  @change=${(event: Event) =>
                    this.choose(
                      scope.kind,
                      this.choices?.find(
                        (row) =>
                          row.id === (event.target as HTMLSelectElement).value
                      )
                    )}
                >
                  <option value="" ?selected=${!scope.id}>
                    ${this.choices ? (this.choices.length ? 'Choose…' : 'No callers available') : this.failed ? 'Unavailable' : 'Loading…'}
                  </option>
                  ${scope.id && !this.choices?.some((c) => c.id === scope.id) ? html`<option selected disabled>${scope.label || 'Current selection'}</option>` : nothing}
                  ${this.choices?.map((row) => html`<option value=${row.id} ?selected=${row.id === scope.id}>${row.name}</option>`)}
                </select>
              </label>`
            : nothing
        }
      </div>
      ${this.failed ? html`<small role="alert">Could not load callers. <button @click=${this.load}>Retry</button></small>` : nothing}
      ${scope ? html`<small>Scoped rules run before general rules. If this rule doesn’t match, checks continue.</small>` : nothing}`;
  }
}
