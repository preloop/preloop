import { disclose } from '../console-motion';
import { REST_API_PREFIX } from '../api-path';
import { LitElement, html, css } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { fetchWithAuth, getUserProfile } from '../api';
import { whenQuiet } from '../utils/when-quiet';

interface VersionStatus {
  version: string;
  update_available: boolean;
  latest_version: string | null;
  update_url: string | null;
  changelog_url: string | null;
  checked_at: string | null;
  telemetry_enabled: boolean;
}

let deniedIdentity: string | null = null;

function versionCheckIdentity(token: string): string {
  try {
    const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const { sub } = JSON.parse(atob(payload));
    if (typeof sub === 'string' && sub) return sub;
  } catch {
    // The token itself identifies sessions using an opaque token.
  }
  return token;
}

const DISMISS_KEY = 'updateBannerDismissed';

/**
 * Update-available banner for self-hosted administrators.
 *
 * Renders only for superusers when the instance's daily version check (see
 * backend GET /api/v1/version/status) reports a newer Preloop release.
 * Dismissal is per-version: the banner returns for the next release.
 * Instances with telemetry disabled never see it (no check result exists).
 */
@customElement('update-banner')
export class UpdateBanner extends LitElement {
  @state() private _status: VersionStatus | null = null;
  @state() private _dismissed = false;
  private _cancel?: () => void;

  static styles = css`
    :host {
      display: block;
    }
    .banner {
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 0.75rem;
      padding: 0.5rem 1rem;
      background: var(--sl-color-primary-600, #4a4bd6);
      color: #fff;
      font-size: 0.875rem;
    }
    .banner a {
      color: #fff;
      font-weight: 600;
      text-decoration: underline;
    }
    .dismiss {
      background: none;
      border: none;
      color: #fff;
      cursor: pointer;
      font-size: 1rem;
      line-height: 1;
      padding: 0.25rem;
    }
  `;

  connectedCallback() {
    super.connectedCallback();
    // News for an administrator. The page they opened comes first.
    this._cancel = whenQuiet(() => void this._check());
    window.addEventListener('auth-change', this._onAuthChange);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._cancel?.();
    window.removeEventListener('auth-change', this._onAuthChange);
  }

  private _onAuthChange = () => {
    this._check();
  };

  private async _check() {
    const token = localStorage.getItem('accessToken');
    if (!token) {
      deniedIdentity = null;
      this._status = null;
      return;
    }
    const identity = versionCheckIdentity(token);
    if (deniedIdentity === identity) {
      this._status = null;
      return;
    }
    try {
      // The update status is for instance admins only. Asking as anyone else
      // got a 403 on every load, so do not ask.
      const user = await getUserProfile().catch(() => null);
      const afterProfile = localStorage.getItem('accessToken');
      if (!afterProfile || versionCheckIdentity(afterProfile) !== identity)
        return;
      if (!user?.is_superuser) {
        this._status = null;
        return;
      }
      const response = await fetchWithAuth(REST_API_PREFIX + '/version/status');
      const current = localStorage.getItem('accessToken');
      if (!current || versionCheckIdentity(current) !== identity) return;
      if (!response.ok) {
        // Older backends (404) simply get no banner. A 403 is remembered so
        // the same session does not ask again on every page load.
        if (response.status === 403) deniedIdentity = identity;
        this._status = null;
        return;
      }
      const status: VersionStatus = await response.json();
      this._status = status;
      this._dismissed =
        localStorage.getItem(DISMISS_KEY) === status.latest_version;
    } catch {
      this._status = null;
    }
  }

  private _dismiss() {
    if (this._status?.latest_version) {
      localStorage.setItem(DISMISS_KEY, this._status.latest_version);
    }
    this._dismissed = true;
  }

  render() {
    const status = this._status;
    return disclose(
      !this._dismissed && status?.update_available ? status : null,
      (status) => html`
        <div class="banner" role="status">
          <span>
            Preloop ${status.latest_version} is available. You are running
            ${status.version}.
          </span>
          <a
            href=${status.update_url || status.changelog_url || 'https://docs.preloop.ai/upgrade'}
            target="_blank"
            rel="noopener"
            >View upgrade guide</a
          >
          <button
            class="dismiss"
            aria-label="Dismiss update notice"
            @click=${this._dismiss}
          >
            ✕
          </button>
        </div>
      `
    );
  }
}
