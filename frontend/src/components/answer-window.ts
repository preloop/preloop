import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  getAccountGovernanceDefaults,
  updateAccountGovernanceDefaults,
} from '../api';
import type { AccountGovernanceDefaultsResponse } from '../types';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';

const fields = ['question_window_seconds', 'approval_window_seconds'] as const;
type Field = (typeof fields)[number];

/** An unrelated edit may keep the exact saved value of a legacy route. */
export function validRouteWindow(
  seconds: number | null,
  saved?: number | null
): boolean {
  return (
    seconds === null ||
    (Number.isInteger(seconds) &&
      seconds > 0 &&
      seconds <= 2592000 &&
      (seconds >= 300 || seconds === saved))
  );
}

export function windowDuration(value: number): string {
  for (const [unit, scale] of [
    ['day', 86400],
    ['hour', 3600],
    ['minute', 60],
    ['second', 1],
  ] as const) {
    if (value % scale === 0) {
      const n = value / scale;
      return n + ' ' + unit + (n === 1 ? '' : 's');
    }
  }
  return '';
}

/** Explain inheritance next to the control that sets the window. */
@customElement('answer-window')
export class AnswerWindow extends LitElement {
  @property() scope: 'account' | 'route' | 'flow' = 'route';
  @property({ attribute: false }) seconds: number | null = null;
  @property({ type: Boolean }) editable = false;
  @property({ attribute: false }) saved?: AccountGovernanceDefaultsResponse;
  @state() private message = '';
  @state() private saving = false;
  private generation = 0;
  static styles = css`
    :host {
      display: block;
      font-size: var(--console-text-meta, 14px);
      line-height: 1.55;
      margin: 0.55rem 0;
    }
    summary {
      cursor: pointer;
      font-weight: 600;
    }
    .fields {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 0.75rem;
      margin: 0.75rem 0;
    }
    p {
      margin: 0.3rem 0;
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    if (!this.saved) void this.load();
  }

  disconnectedCallback(): void {
    this.generation++;
    super.disconnectedCallback();
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    const reader = getConsoleReaderIdentity();
    try {
      const data = await getAccountGovernanceDefaults();
      if (
        generation === this.generation &&
        reader === getConsoleReaderIdentity() &&
        data.defaults
      )
        this.saved = data;
    } catch {
      if (generation === this.generation)
        this.message = 'Account defaults unavailable.';
    }
  }

  private effective(key: Field): string {
    const value = this.saved?.defaults[key];
    const fallback =
      key === fields[0]
        ? 604800
        : (this.saved?.default_approval_seconds ?? 86400);
    const chosen = this.seconds ?? value ?? fallback;
    const cap = this.saved?.window_cap_seconds ?? 2592000;
    const source =
      this.seconds != null
        ? this.scope
        : value != null
          ? 'account'
          : 'built-in default';
    return (
      windowDuration(Math.min(chosen, cap)) +
      ' (' +
      source +
      (chosen > cap ? ', capped' : '') +
      ')'
    );
  }

  private async save(): Promise<void> {
    if (!this.editable || this.saving) return;
    const input: Partial<Record<Field, number | null>> = {};
    for (const key of fields) {
      const field = this.shadowRoot!.querySelector<
        HTMLElementTagNameMap['sl-input']
      >('sl-input[name="' + key + '"]')!;
      if (!field.reportValidity()) return;
      input[key] = field.value === '' ? null : Number(field.value);
    }
    const generation = this.generation;
    this.saving = true;
    try {
      const data = await updateAccountGovernanceDefaults(input);
      if (generation !== this.generation) return;
      this.saved = data;
      this.dispatchEvent(new CustomEvent('defaults-saved', { detail: data }));
      this.message = 'Saved for the account.';
    } catch {
      if (generation === this.generation)
        this.message = 'Could not save account settings.';
    } finally {
      this.saving = false;
    }
  }

  render(): unknown {
    if (!this.saved) return this.message;
    return html` ${
        this.scope === 'flow' && this.seconds == null
          ? html`<div>When the route also inherits</div>`
          : nothing
      }
      <div>Questions · ${this.effective(fields[0])}</div>
      <div>Approvals · ${this.effective(fields[1])}</div>
      ${
        this.editable
          ? html`<details>
              <summary>Edit account defaults</summary>
              <p>
                Use 300 to 2,592,000 seconds. Clear a field to restore the
                built-in default.
              </p>
              <div class="fields">
                ${fields.map((key, i) => html`<sl-input name=${key} label=${(i ? 'Approvals' : 'Questions') + ' (seconds)'} type="number" min="300" max="2592000" step="1" ?disabled=${this.saving} placeholder="Use default" .value=${String(this.saved!.defaults[key] ?? '')}></sl-input>`)}
              </div>
              <sl-button
                size="small"
                variant="primary"
                ?loading=${this.saving}
                @click=${this.save}
                >Save account defaults</sl-button
              >
              ${this.message ? html`<p role="status">${this.message}</p>` : nothing}
            </details>`
          : nothing
      }`;
  }
}
