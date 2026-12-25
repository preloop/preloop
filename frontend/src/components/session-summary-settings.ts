import { LitElement, html, css, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import {
  getSessionSummarySetting,
  summariesOffLine,
  updateSessionSummarySetting,
  type SessionSummarySetting,
  type SessionSummarySettingUpdate,
} from '../session-summary-api';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import { showToast } from './confirm-dialog';

/** The picker's value for "no choice": the account's default model. */
const DEFAULT = 'default';

/**
 * "Session summaries", under Account settings: on or off, and which model
 * writes them. When repeated failures turned them off, it says since when and
 * why, with the way back on. People who may not save see the same, read only.
 */
@customElement('session-summary-settings')
export class SessionSummarySettings extends LitElement {
  @state() private value: SessionSummarySetting | null = null;
  @state() private saving = false;
  private generation = 0;

  static styles = css`
    :host {
      display: block;
      margin-bottom: 2rem;
    }
    section {
      padding: 1.25rem;
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: 0.5rem;
    }
    h2 {
      margin: 0 0 0.25rem;
      font-size: var(--console-text-card-title, 0.9375rem);
      font-weight: 600;
    }
    p {
      margin: 0 0 0.75rem;
      font-size: 13px;
      color: var(--sl-color-neutral-600);
      line-height: 1.5;
    }
    .off {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem 0.75rem;
      margin: 0.75rem 0 0;
    }
    .off p {
      flex: 1 1 18rem;
      margin: 0;
      overflow-wrap: anywhere;
    }
    .off.failed p {
      color: var(--sl-color-warning-700);
    }
    sl-select {
      max-width: 28rem;
      margin-top: 1rem;
    }
    sl-select::part(form-control-label) {
      font-size: 13px;
    }
    .note {
      margin: 0.5rem 0 0;
    }
    @media (max-width: 767px), (pointer: coarse) {
      .off sl-button {
        --sl-input-height-small: 44px;
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  disconnectedCallback(): void {
    ++this.generation;
    this.value = null;
    super.disconnectedCallback();
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    try {
      const value = await getSessionSummarySetting();
      if (generation !== this.generation) return;
      this.value = value;
      await this.updateComplete;
      // The page scrolled to its linked section before this card had content.
      if (window.location.hash === '#' + this.id)
        this.scrollIntoView({ block: 'start' });
    } catch {
      // A server without the setting shows no card.
    }
  }

  private async save(
    update: SessionSummarySettingUpdate,
    done: string
  ): Promise<boolean> {
    if (this.saving) return false;
    const generation = this.generation;
    this.saving = true;
    try {
      const value = await updateSessionSummarySetting(update);
      if (generation === this.generation) this.value = value;
      showToast(done, 'success');
      if (update.enabled !== undefined)
        window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
      return true;
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'Could not save the setting',
        'danger'
      );
      return false;
    } finally {
      this.saving = false;
    }
  }

  private async setEnabled(
    enabled: boolean,
    control?: HTMLInputElement
  ): Promise<void> {
    const saved = await this.save(
      { enabled },
      enabled
        ? 'Session summaries are on.'
        : 'Session summaries are off. Summaries already written stay.'
    );
    if (!saved && control) control.checked = !!this.value?.enabled;
  }

  private async setModel(control: HTMLInputElement): Promise<void> {
    const id = control.value;
    const saved = await this.save(
      { ai_model_id: id === DEFAULT ? null : id },
      'Summary model saved.'
    );
    if (!saved) control.value = this.selected;
  }

  private get selected(): string {
    const value = this.value;
    const listed = value?.models.some(
      (model) => model.id === value.ai_model_id
    );
    return listed ? value!.ai_model_id! : DEFAULT;
  }

  private renderModel(value: SessionSummarySetting): unknown {
    const fallback = value.default_model_name ?? 'none yet';
    const lost =
      value.model_state === 'deleted'
        ? 'was deleted'
        : value.model_state === 'unavailable'
          ? 'cannot be used right now'
          : '';
    return html`${
        value.can_edit
          ? html`<sl-select
              label="Summary model"
              size="small"
              hoist
              data-testid="session-summary-model"
              .value=${this.selected}
              ?disabled=${this.saving}
              @sl-change=${(event: Event) =>
                void this.setModel(event.target as HTMLInputElement)}
            >
              <sl-option value=${DEFAULT}
                >Account default model (${fallback})</sl-option
              >
              ${value.models.map(
                (model) =>
                  html`<sl-option value=${model.id}
                    >${model.name} · ${model.provider_name}</sl-option
                  >`
              )}
            </sl-select>`
          : html`<p class="note">
              Summary model: ${value.effective_model_name ?? 'none yet'}
            </p>`
      }
      ${
        lost
          ? html`<p class="note" data-testid="session-summary-fallback">
              ${value.chosen_model_name ?? 'The chosen model'} ${lost}, so the
              account’s default
              model${value.default_model_name ? ` (${value.default_model_name})` : ''}
              writes summaries.
            </p>`
          : nothing
      }
      ${
        !value.effective_model_name
          ? html`<p class="note">
              No model here can write summaries. Add one with its own API
              credentials.
            </p>`
          : nothing
      }
      <p class="note">${value.model_help}</p>`;
  }

  render() {
    const value = this.value;
    if (!value) return nothing;
    return html`<section aria-labelledby="session-summary-title">
      <h2 id="session-summary-title">Session summaries</h2>
      <p>
        A model reads excerpts of a session and writes one short summary of it.
        After ${value.failure_threshold} failed attempts in a row, summaries
        turn themselves off.
        ${value.can_edit ? '' : 'People who manage the account’s models can change this.'}
      </p>
      <sl-switch
        data-testid="session-summary-switch"
        .checked=${value.enabled}
        ?disabled=${!value.can_edit || this.saving}
        @sl-change=${(event: Event) => {
          const control = event.target as HTMLInputElement;
          void this.setEnabled(control.checked, control);
        }}
        >Write session summaries</sl-switch
      >
      ${
        value.enabled
          ? nothing
          : html`<div
              class="off ${value.auto_disabled ? 'failed' : ''}"
              data-testid="session-summary-off"
            >
              <p>
                ${summariesOffLine(value.off_since, value.off_reason)}
                ${value.auto_disabled && value.last_failure_model ? `Model: ${value.last_failure_model}.` : ''}
              </p>
              ${
                value.can_edit
                  ? html`<sl-button
                      size="small"
                      ?loading=${this.saving}
                      @click=${() => void this.setEnabled(true)}
                      >Turn on</sl-button
                    >`
                  : nothing
              }
            </div>`
      }
      ${this.renderModel(value)}
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'session-summary-settings': SessionSummarySettings;
  }
}
