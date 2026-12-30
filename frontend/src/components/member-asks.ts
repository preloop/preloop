import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { ApiError } from '../api';
import { accessChanged, accessRead } from '../services/people-access';

interface AskState {
  enabled: boolean;
  can_edit: boolean;
  eligible: boolean;
}

/** One owner-controlled setting shared by Classic and People. */
@customElement('member-asks')
export class MemberAsks extends LitElement {
  @property() memberId = '';
  @state() private setting?: AskState;
  @state() private saving = false;
  @state() private saved = false;
  @state() private error = '';
  private request?: AbortController;

  static styles = css`
    section {
      margin: var(--sl-spacing-medium) 0;
      padding: var(--sl-spacing-medium);
      background: var(--console-surface);
      border-radius: var(--console-card-radius);
      font-size: var(--sl-font-size-small);
      line-height: var(--sl-line-height-normal);
    }
    sl-switch {
      font-weight: var(--sl-font-weight-semibold);
    }
    p {
      margin: var(--sl-spacing-x-small) 0 0;
    }
    .note {
      color: var(--console-meta-color);
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
    }
  `;

  protected updated(changes: PropertyValues): void {
    if (changes.has('memberId')) void this.load();
  }

  disconnectedCallback(): void {
    this.request?.abort();
    super.disconnectedCallback();
  }

  private async load(enabled?: boolean): Promise<void> {
    this.request?.abort();
    const { signal } = (this.request = new AbortController());
    this.error = '';
    this.saved = false;
    this.saving = enabled !== undefined;
    if (!this.saving) this.setting = undefined;
    if (!this.memberId) return;
    try {
      const result = await accessRead<AskState>(
        '/users/' + encodeURIComponent(this.memberId) + '/own-asks',
        signal,
        this.saving ? 'PUT' : 'GET',
        this.saving ? { enabled } : undefined
      );
      if (signal.aborted) return;
      this.setting = result;
      if (this.saving) {
        this.saved = true;
        accessChanged();
        this.dispatchEvent(new Event('routing-changed'));
      }
    } catch (error) {
      if (signal.aborted) return;
      if (!this.saving && error instanceof ApiError && error.status === 403)
        return;
      this.error = this.saving
        ? 'Could not save this setting. Check your access and try again.'
        : 'Could not load approval settings.';
    } finally {
      if (!signal.aborted) this.saving = false;
    }
  }

  private change(event: Event): void {
    if (!this.setting?.can_edit || this.saving) return;
    const control = event.currentTarget as HTMLInputElement;
    const next = control.checked;
    control.checked = this.setting.enabled;
    void this.load(next);
  }

  render(): unknown {
    const value = this.setting;
    if (!value && !this.error) return nothing;
    return html`<section aria-label="Ask calls">
      ${
        value
          ? html`<sl-switch
                .disabled=${!value.can_edit || this.saving}
                .checked=${value.enabled}
                @sl-change=${this.change}
                >Let this member decide their own Ask calls</sl-switch
              >
              <p>
                ${
                  value.enabled && value.eligible
                    ? 'Now, this member decides their own Ask calls and their agents’ calls without a second reviewer. If disabled, the reviewers on each rule or default route decide.'
                    : 'Now, the reviewers on each rule or default route decide. If enabled and eligible, this member decides their own Ask calls and their agents’ calls without a second reviewer.'
                }
              </p>
              <p class="note">
                Account-wide new tool reviews, external consent, escalation
                routes and routes with multiple approvals or stages keep their
                usual reviewers.
              </p>
              ${
                !value.eligible
                  ? html`<p>
                      Calls use the usual route until this member can sign in,
                      view requests and decide them.
                    </p>`
                  : nothing
              }
              ${
                !value.can_edit
                  ? html`<p class="note">
                      Only an account owner can change this.
                    </p>`
                  : nothing
              }
              ${this.saved ? html`<p role="status">Saved.</p>` : nothing}`
          : nothing
      }
      ${
        this.error
          ? html`<p role="alert">
              ${this.error}
              <sl-button size="small" @click=${() => this.load()}
                >Reload</sl-button
              >
            </p>`
          : nothing
      }
    </section>`;
  }
}
