import { selectArrowStyles } from '../styles/page-frame';
import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { listConnectedMcpClients, type ApprovalBehavior } from '../api';
import type { CallerScope } from '../utils/rule-journey';
import { request } from './tool-directory';

type Choice = { id: string; name: string };

/** Keep incomplete selections explicit so a missing caller cannot widen a rule. */
@customElement('rule-caller')
export class RuleCaller extends LitElement {
  @property({ attribute: false }) caller?: CallerScope;
  @property({ type: Boolean }) fixedKind = false;
  @property() hint = '';
  @property({ type: Boolean }) proposing = false;
  @property({ type: Boolean }) fullProposal = false;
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
      ${selectArrowStyles}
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
      const rows = this.fullProposal
        ? await request<Choice[]>(
            '/scoped-rules/proposal-callers/' + this.caller.kind
          )
        : this.caller.kind !== 'client'
          ? await request<Choice[]>('/scoped-rules/' + this.caller.kind + 's')
          : (await listConnectedMcpClients()).map((c) => ({
              id: c.user_id + ':' + c.client_id,
              name: [
                c.client_name || 'MCP client',
                c.user_name,
                c.client_id.slice(-8),
              ].join(' · '),
            }));
      if (generation !== this.generation) return;
      this.choices = rows;
      if (this.hint && !this.caller.id) {
        const matches = rows.filter(
          (row) =>
            row.name.split(' · ')[0].toLowerCase() === this.hint.toLowerCase()
        );
        if (matches.length === 1) this.choose(this.caller.kind, matches[0]);
      }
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
    const label =
      scope?.kind === 'agent'
        ? 'Agent'
        : scope?.kind === 'member'
          ? 'Member'
          : 'Connected MCP client';
    return html`<div class="fields">
        <label
          >Applies to
          <select
            aria-label="Applies to"
            ?disabled=${this.fixedKind}
            @change=${(event: Event) => {
              const kind = (event.target as HTMLSelectElement).value;
              this.choose(
                kind === 'agent' || kind === 'client' || kind === 'member'
                  ? kind
                  : undefined
              );
            }}
          >
            <option value="all" ?selected=${!scope}>All callers</option>
            ${this.agents || scope?.kind === 'agent' ? html`<option value="agent" ?selected=${scope?.kind === 'agent'}>A specific agent</option>` : nothing}
            <option value="member" ?selected=${scope?.kind === 'member'}>
              A specific member
            </option>
            ${
              !this.proposing || this.fullProposal
                ? html`<option
                    value="client"
                    ?selected=${scope?.kind === 'client'}
                  >
                    A specific connected MCP client
                  </option>`
                : nothing
            }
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
      ${scope?.kind === 'member' ? html`<small>Applies across clients and agents acting for this member. ${this.proposing && !this.fullProposal ? 'The account owner must approve your proposal.' : ''}</small>` : nothing}
      ${scope ? html`<small>Scoped rules run before general rules. If this rule doesn’t match, checks continue.</small>` : nothing}`;
  }
}

export const memberDestination = 'The member this rule applies to';

export const scopedPrecedence =
  'A matching general Deny still wins. Allow skips general approval rules and the tool’s default route for this caller only.';

export const approvalLabels: Record<ApprovalBehavior, string> = {
  every_call: 'Ask on every call',
  attended_only: 'Ask, never from unattended runs',
};

/** Use identical approval choices in both rule editors. */
export function approvalChoice(
  behavior: ApprovalBehavior | null | undefined,
  change: (next: ApprovalBehavior | null) => void
): unknown {
  return html`<label
      >Approval behavior<select
        @change=${(event: Event) => change(((event.target as HTMLSelectElement).value as ApprovalBehavior) || null)}
      >
        <option value="" ?selected=${!behavior}>Use route defaults</option>
        ${Object.entries(approvalLabels).map(([id, label]) => html`<option value=${id} ?selected=${id === behavior}>${label}</option>`)}
      </select></label
    >
    ${behavior ? html`<small>${behavior === 'every_call' ? 'Ignore remembered approvals and allow only a single call.' : 'Deny without asking only for Preloop flows and executions or an explicit unattended signal. Preloop cannot distinguish scheduled tasks in external MCP clients from interactive calls.'}</small>` : nothing}`;
}
