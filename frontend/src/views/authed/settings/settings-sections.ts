import '../../../components/view-header';
import { selectArrowStyles } from '../../../styles/page-frame';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  css,
  html,
  nothing,
  type LitElement,
  type ReactiveController,
  type TemplateResult,
} from 'lit';
import {
  fetchWithAuth,
  getApiKeyCount,
  getFeatures,
  getUserProfile,
} from '../../../api';
import { REST_API_PREFIX } from '../../../api-path';
import { consoleSessionReady } from '../../../console-session';
import type { NavLink } from '../../../components/console-navigation';
import { mfaRequest, needsBrowserSignIn } from '../../../services/mfa';

/** The second factor row for a session that is not a browser sign-in. */
export const BROWSER_SIGN_IN_NEEDED = 'Browser sign-in needed';
import { ssoApi } from '../../../services/sso-api';
import { countLinkedChatConnections } from '../../../services/chat-api';
import { isNewConsole } from '../../../utils/console-preferences';
import type { ConsoleShell } from '../console-shell';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';

export function settingsBadge(label: string, tone: string): TemplateResult {
  switch (tone) {
    case 'success':
      return html`<sl-badge class="chip" pill variant="success"
        >${label}</sl-badge
      >`;
    case 'warning':
      return html`<sl-badge class="chip" pill variant="warning"
        >${label}</sl-badge
      >`;
    case 'danger':
      return html`<sl-badge class="chip" pill variant="danger"
        >${label}</sl-badge
      >`;
    default:
      return html`<sl-badge class="chip" pill variant="neutral"
        >${label}</sl-badge
      >`;
  }
}

export const settingsStyles = css`
  .settings-panel {
    display: block;
    background: var(--console-surface);
    border: var(--console-card-border);
    box-shadow: var(--console-card-shadow);
    border-radius: var(--sl-border-radius-large);
    overflow-wrap: anywhere;
  }
  .settings-panel h2,
  .settings-body {
    font-size: var(--console-text-card-title);
    font-weight: 600;
    margin: 0;
    padding: var(--sl-spacing-medium);
  }
  .settings-body {
    font-size: var(--console-text-body);
    font-weight: 400;
  }
  .settings-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 0.6fr) minmax(0, 1.2fr);
    gap: var(--sl-spacing-small);
    align-items: center;
    padding: var(--sl-spacing-small) var(--sl-spacing-medium);
    min-height: 32px;
    color: inherit;
    text-decoration: none;
    border-top: 1px solid var(--console-hairline);
    font-size: var(--console-text-body);
  }
  .settings-row small,
  .settings-meta,
  .settings-labels {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
    line-height: var(--console-prose-leading);
  }
  .settings-row small {
    display: block;
  }
  .settings-links .settings-row {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .settings-links .settings-row,
  a.settings-row:hover {
    color: var(--console-link-color);
  }
  a.settings-row:hover {
    background: var(--console-hover-tint);
  }
  .settings-controls {
    display: flex;
    gap: var(--sl-spacing-small);
    align-items: center;
    flex-wrap: wrap;
  }
  .settings-controls input,
  .settings-controls select {
    box-sizing: border-box;
    background: var(--console-page);
    color: inherit;
    font: inherit;
    max-width: 100%;
    border: 1px solid var(--console-hairline);
    padding: 0 var(--sl-spacing-small);
    min-height: 34px;
    border-radius: var(--sl-border-radius-medium);
  }
  .settings-controls select {
    ${selectArrowStyles}
  }
  .settings-button {
    width: auto;
  }
  .settings-controls input {
    flex: 1;
    min-width: 0;
  }
  .settings-controls .settings-meta {
    margin-left: auto;
  }
  .settings-row sl-badge {
    justify-self: start;
  }
  .settings-row sl-skeleton {
    min-width: 44px;
  }
  @media (max-width: 767px), (pointer: coarse) {
    .settings-controls input,
    .settings-controls select,
    .settings-button::part(base) {
      min-height: 44px;
    }
  }
  @media (max-width: 767px) {
    .settings-row {
      grid-template-columns: minmax(0, 1fr) auto;
    }
    .settings-row > :nth-child(3) {
      grid-column: 1/-1;
    }
    .settings-labels {
      display: none;
    }
    .settings-controls .settings-meta {
      width: 100%;
    }
  }
`;

const descriptions: Record<string, [string, string]> = {
  Profile: ['Personal', 'Display name, picture and email'],
  'My access': ['This account', 'Roles, teams, permissions and caller rules'],
  Security: ['Personal', 'Second factor, sign-in and sessions'],
  Appearance: ['This device', 'Theme and Your plan'],
  Notifications: ['Personal', 'Inbox, email and paired devices'],
  'API keys': ['Personal', 'Authenticate an app or agent'],
  Webhooks: ['Account', 'Deliver selected events'],
  Chat: ['Account and personal', 'Connect a workspace and link your identity'],
  'Inference hooks': ['Account', 'Inspect model requests'],
};

function deviceTheme(): string {
  try {
    const theme = localStorage.getItem('theme');
    return theme === 'dark' ? 'Dark' : theme === 'light' ? 'Light' : 'System';
  } catch {
    return 'This session';
  }
}

/** Small projections only. Never keep a device identifier, proof or key in a landing page. */
export class SettingsSections implements ReactiveController {
  private generation = 0;
  private search = '';
  private filter = '';
  private facts = new Map<string, string>();
  private shell?: ConsoleShell;
  private release?: () => void;
  private controller?: AbortController;

  constructor(
    private host: LitElement,
    private group?: 'Personal' | 'Integrations'
  ) {
    host.addController(this);
  }

  get landing(): boolean {
    return (
      !!this.group &&
      isNewConsole() &&
      location.pathname.replace(/\/$/, '') ===
        '/console/settings/' + this.group.toLowerCase()
    );
  }

  private get links(): NavLink[] {
    return this.shell?.pageNavigation?.sections ?? [];
  }

  hostConnected(): void {
    this.shell = this.host.parentElement as ConsoleShell;
    this.shell?.addEventListener('console-page-changed', this.reload);
    this.reload();
  }
  hostDisconnected(): void {
    this.shell?.removeEventListener('console-page-changed', this.reload);
    this.reset();
  }
  private reset = (): void => {
    ++this.generation;
    this.controller?.abort();
    this.release?.();
    this.facts.clear();
    this.host.requestUpdate();
  };
  refreshSecurity(): void {
    if (!isNewConsole()) return;
    this.reload();
  }
  private reload = (): void => {
    this.reset();
    const version = this.generation;
    void consoleSessionReady().then((session) => {
      if (
        version !== this.generation ||
        !session?.enabled ||
        (this.group && !this.landing)
      )
        return;
      this.release = session.cache.onDispose(this.reset);
      this.controller = new AbortController();
      const read = (name: string, load: () => Promise<string>): void => {
        const { hit, refresh } = session.cache.read(
          { resource: 'settings:' + name },
          load,
          this.controller!.signal
        );
        const show = (value: string): void => {
          if (this.generation !== version) return;
          this.facts.set(name, value);
          this.host.requestUpdate();
        };
        if (hit) show(hit.value);
        void refresh.then(show, () => show('Unknown'));
      };
      this.host.requestUpdate();
      read('API keys', async () => (await getApiKeyCount()).active + ' active');
      if (this.group === 'Integrations') {
        if (this.links.some((x) => x.label === 'Chat'))
          read('Chat', async () =>
            (await countLinkedChatConnections()).matched > 0
              ? 'Linked'
              : 'Not linked'
          );
        return;
      }
      read('Security', async () => {
        let status;
        try {
          status = await mfaRequest('status');
        } catch (error) {
          // A signed-in session that is not a browser sign-in: say so and
          // keep the person signed in; any other failure stays Unknown.
          if (needsBrowserSignIn(error)) return BROWSER_SIGN_IN_NEEDED;
          throw error;
        }
        if (
          !status.totp_enabled &&
          (await getFeatures()).features.mfa_totp === false
        )
          return 'Unavailable';
        return status.totp_needs_setup
          ? 'Setup needed'
          : status.totp_enabled
            ? 'On'
            : 'Off';
      });
      read('Single sign-on', async () => {
        const user = await getUserProfile();
        if (!(
          user.is_superuser ||
          user.is_account_owner ||
          user.permissions?.includes('manage_account')
        ))
          return 'Restricted';
        if (!(await getFeatures()).features.enterprise_sso)
          return 'Unavailable';
        const policy = await ssoApi.policy(user.account_id);
        if (policy.enforce) return 'Required';
        return (await ssoApi.connections(user.account_id)).some(
          (c) => c.enabled
        )
          ? 'Optional'
          : 'Off';
      });
      if (this.group === 'Personal') {
        read('Profile', async () =>
          (await getUserProfile()).email_verified ? 'Verified' : 'Pending'
        );
        read('Notifications', async () => {
          const response = await fetchWithAuth(
            REST_API_PREFIX + '/notification-preferences/me'
          );
          if (!response.ok) throw Error();
          const prefs = await response.json();
          const { features } = await getFeatures();
          if (features?.email_delivery === false) return 'Email unavailable';
          return prefs.enable_email ? 'Email on' : 'Email off';
        });
      }
    });
  };
  private state(label: string): string | undefined {
    if (label === 'My access') return 'Read only';
    if (label === 'Appearance') return deviceTheme();
    if (label === 'Webhooks' || label === 'Inference hooks') return 'Available';
    return this.facts.get(label);
  }

  private badge(label: string): TemplateResult {
    const value = this.state(label);
    if (!value) return html`<sl-skeleton effect="none"></sl-skeleton>`;
    const good = ['On', 'Verified', 'Required', 'Linked', 'Email on'].includes(
      value
    );
    return settingsBadge(
      value,
      good ? 'success' : value === 'Setup needed' ? 'warning' : 'neutral'
    );
  }

  private retry(): unknown {
    return [...this.facts.values()].includes('Unknown')
      ? html`<div class="settings-body">
          Some details are unavailable.
          <sl-button size="small" @click=${this.reload}>Retry</sl-button>
        </div>`
      : nothing;
  }

  security(): TemplateResult {
    const sso = this.state('Single sign-on');
    const closed = sso === 'Restricted' || sso === 'Unavailable';
    const browserOnly = this.state('Security') === BROWSER_SIGN_IN_NEEDED;
    const rows = [
      [
        'Single sign-on',
        closed ? '' : '/console/settings/account?tab=sso',
        'Single sign-on',
      ],
      [
        'Second factor',
        browserOnly ? '' : '/console/settings/personal/security#second-factor',
        'Security',
      ],
      ['API keys', '/console/settings/integrations/api-keys', 'API keys'],
    ];
    return html`<section
      class="settings-panel settings-links"
      aria-label="Security summary"
    >
      <h2>Security</h2>
      ${rows.map(([name, href, fact]) =>
        !href || (fact === 'Single sign-on' && !this.state(fact))
          ? html`<div class="settings-row">${name}${this.badge(fact)}</div>`
          : html`<a class="settings-row" href=${href}
              >${name}${this.badge(fact)}</a
            >`
      )}
      ${this.retry()}
    </section>`;
  }

  render(): TemplateResult {
    const personal = this.group === 'Personal';
    const links = this.links;
    const matches = links.filter(
      (link) =>
        (!this.filter || this.state(link.label) === this.filter) &&
        [link.label, ...(descriptions[link.label] ?? [])]
          .join(' ')
          .toLowerCase()
          .includes(this.search.trim().toLowerCase())
    );
    const states = new Set(
      links.map((link) => this.state(link.label)).filter(Boolean)
    );
    const first = links[0];
    return html` <view-header
        headerText=${this.group}
        description=${personal ? 'These choices follow your sign-in unless marked for this device.' : 'Manage how apps and services connect to this account.'}
      >
        ${first ? html`<sl-button class="settings-button" slot="main-column" variant="primary" size="small" href=${first.href}>Open ${personal ? 'profile' : 'API keys'}</sl-button>` : nothing}
      </view-header>
      <div class="column-layout dashboard">
        <div class="main-column">
          <div class="settings-controls">
            <input
              type="search"
              aria-label="Search settings"
              placeholder=${'Search ' + this.group?.toLowerCase()}
              .value=${this.search}
              @input=${(event: Event) => {
                this.search = (event.target as HTMLInputElement).value;
                this.host.requestUpdate();
              }}
            />
            <select
              aria-label="State"
              .value=${this.filter}
              @change=${(event: Event) => {
                this.filter = (event.target as HTMLSelectElement).value;
                this.host.requestUpdate();
              }}
            >
              <option value="">Any state</option>
              ${[...states].map((state) => html`<option>${state}</option>`)}
            </select>
            <span class="settings-meta" aria-live="polite"
              >${links.length ? matches.length + ' of ' + links.length + ' results' : ''}</span
            >
          </div>
          <section class="settings-panel">
            <h2>${personal ? 'Page' : 'Integration'}</h2>
            <div class="settings-row settings-labels">
              <span>Name</span><span>State</span><span>Purpose</span>
            </div>
            ${matches.map(
              ({ label, href }) =>
                html`<a class="settings-row" href=${href}>
                  <span>${label}<small>${descriptions[label]?.[0]}</small></span
                  >${this.badge(label)}
                  <small>${descriptions[label]?.[1]}</small>
                </a>`
            )}
            ${
              !matches.length && links.length
                ? html`<div class="settings-body">
                    No matching settings.
                    <sl-button
                      @click=${() => {
                        this.filter = this.search = '';
                        this.host.requestUpdate();
                      }}
                      >Clear filters</sl-button
                    >
                  </div>`
                : nothing
            }
            ${this.retry()}
          </section>
        </div>
        <div class="side-column">
          ${
            personal
              ? this.security()
              : html`<section class="settings-panel settings-links">
                  <h2>In this account</h2>
                  <a
                    class="settings-row"
                    href="/console/settings/personal/security"
                    >Security</a
                  >
                  <a
                    class="settings-row"
                    href="/console/settings/personal/notifications"
                    >Notifications</a
                  >
                </section>`
          }
        </div>
      </div>`;
  }
}
