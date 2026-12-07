import { LitElement, html, css, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  extractErrorMessage,
  fetchWithAuth,
  getFeatures,
  getUserProfile,
  hasPermission,
} from '../api';
import { REST_API_PREFIX } from '../api-path';
import { showToast } from './confirm-dialog';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';

export interface MemberVisibility {
  members_view_others_work: boolean;
  caller_views_others_work: boolean;
}

const PATH = `${REST_API_PREFIX}/account/member-visibility`;

async function request(options?: RequestInit): Promise<MemberVisibility> {
  const response = await fetchWithAuth(PATH, {
    ...options,
    passive: !options?.method,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(
      extractErrorMessage(
        body,
        response.status === 403
          ? 'Only owners and admins can change this for the account.'
          : 'Could not load the visibility setting.'
      )
    );
  }
  return response.json();
}

/**
 * "Members can view other people's sessions and flow executions", under
 * Account settings. Shown only where roles exist: without them every member
 * of an account sees everything, so there is nothing to switch.
 */
@customElement('member-visibility-settings')
export class MemberVisibilitySettings extends LitElement {
  @state() private value: MemberVisibility | null = null;
  @state() private canManage = false;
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
    p,
    .meta {
      margin: 0 0 0.75rem;
      font-size: 13px;
      color: var(--sl-color-neutral-600);
      line-height: 1.5;
    }
    .meta {
      margin: 0.25rem 0 0 3rem;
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
      const features = await getFeatures();
      if (generation !== this.generation || features.features?.rbac !== true)
        return;
      const [user, value] = await Promise.all([getUserProfile(), request()]);
      if (generation !== this.generation) return;
      this.canManage = hasPermission(user.permissions, 'manage_account');
      this.value = value;
    } catch {
      // A server without the setting shows no card.
    }
  }

  private async toggle(control: HTMLInputElement): Promise<void> {
    if (this.saving) return;
    const on = control.checked;
    this.saving = true;
    try {
      this.value = await request({
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ members_view_others_work: on }),
      });
      showToast(
        on
          ? "Members can view other people's sessions and flow executions."
          : 'Members now see only their own sessions and flow executions.',
        'success'
      );
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'Could not change the setting',
        'danger'
      );
      control.checked = !!this.value?.members_view_others_work;
    } finally {
      this.saving = false;
    }
  }

  render() {
    const value = this.value;
    if (!value) return nothing;
    const on = value.members_view_others_work;
    return html`<section aria-labelledby="member-visibility-title">
      <h2 id="member-visibility-title">Sessions and flow executions</h2>
      <p>
        Owners and admins always see everything, and so does any role that
        grants it (Analyst does).
        ${this.canManage ? '' : 'Owners and admins can change this.'}
      </p>
      <sl-switch
        data-testid="member-visibility-switch"
        ?checked=${on}
        ?disabled=${!this.canManage || this.saving}
        @sl-change=${(event: Event) =>
          void this.toggle(event.target as HTMLInputElement)}
        >Members can view other people's sessions and flow executions</sl-switch
      >
      <div class="meta" data-testid="member-visibility-meta">
        ${
          on
            ? 'Every member sees every session and flow execution in the account.'
            : 'Members see only the sessions of agents they own and the runs of flows they created.'
        }
      </div>
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'member-visibility-settings': MemberVisibilitySettings;
  }
}
