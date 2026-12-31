import { FormDraft } from '../../../controllers/form-draft';
import { failureText } from '../../../utils/save-failure';
import { SettingsSections, settingsStyles } from './settings-sections';
import { consoleHref } from '../../../console-route-aliases';
import { isNewConsole } from '../../../utils/console-preferences';
import { REST_API_PREFIX } from '../../../api-path';
import '../../../components/runner-policy-settings';
import '../../../components/sso-settings';
import '../../../components/extension-content-setting';
import '../../../components/extension-risk-setting';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import '../../../components/weekly-report-settings';
import '../../../components/member-visibility-settings';
import '../../../components/session-summary-settings';
import '../../../components/usage-summary-panel';
import '../../../components/delivery-report-policy-settings';
import '../../../components/outcome-definition-settings';
import { hasPermission, type UserPermissions } from '../../../permissions';
import { ConsoleStatus } from '../../../controllers/console-status';
import { getConsoleAuthIdentity } from '../../../utils/console-auth-identity';
import { parseUTCDate } from '../../../utils/date';
import { billingStatusLabel } from '../../../utils/billing-status';
import { LitElement, html, css, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  fetchWithAuth,
  getAccountOrganization,
  updateAccountOrganization,
  getFeatures,
  getUserProfile,
  FeaturesResponse,
  BILLING_SUBSCRIPTION_CHANGED,
} from '../../../api';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import consoleStyles from '../../../styles/console-styles.css?inline';
import pricingStyles from '../../../styles/pricing-styles.css?inline';
import type {
  SessionArtifactSettings,
  SessionArtifactUsage,
} from '../../../types';
import { PLAN_PAGE_PATH } from '../../../utils/premium-features';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '../../../components/view-header';
import { hasCapability } from '../../../capabilities';
import '../hierarchy/subaccounts-view';

import type { BillingSummary } from '../../../types/billing-summary';

@customElement('account-view')
export class AccountView extends LitElement {
  private readonly sections = new SettingsSections(this);
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private accountTab =
    new URLSearchParams(window.location.search).get('tab') === 'sso'
      ? 'sso'
      : 'general';
  @state() private permissions: UserPermissions = undefined;
  @state() private permissionsLoading = true;
  @state() private features?: FeaturesResponse | null;
  @state() private organizationName: string = '';
  @state() private isSavingOrg = false;
  @state() private orgSuccessMessage = '';
  @state() private orgErrorMessage = '';
  @state() private _billingSummary?: BillingSummary | null;
  @state() private _loading = true;
  @state() private signedIn = false;
  @state() private _error: string | null = null;
  @state() private _sessionArtifactUsage?: SessionArtifactUsage | null;
  @state() private _artifactSettings?: SessionArtifactSettings | null;
  @state() private _audioRetentionDraft = '';
  /** A retention from the draft, until the saved one has been read. */
  private typedDays = '';
  @state() private _artifactSettingsSaving = false;
  @state() private _artifactSettingsError = '';

  /** The name as it is saved, to tell what a person typed from it. */
  private savedName = '';
  private readonly draft = new FormDraft<{ name: string; days: string }>(this, {
    kind: 'account',
    read: () => ({
      name: this.organizationName,
      days:
        this._audioRetentionDraft ===
        String(this._artifactSettings?.audio_retention_days ?? '')
          ? ''
          : this._audioRetentionDraft,
    }),
    address: () => location.pathname + location.search,
  });

  private generation = 0;
  private billingRequest = 0;
  private authIdentity: string | null = null;

  private get canManageAccount(): boolean {
    return (
      !this.permissionsLoading &&
      hasPermission(this.permissions, 'manage_account')
    );
  }

  private _handleSubscriptionChanged = (event: Event): void => {
    if (event.target !== window || this.features?.features.billing !== true)
      return;
    void this._refreshBillingSummary(this.generation, true);
  };

  private _handleAuthChange = (): void => {
    if (getConsoleAuthIdentity() !== this.authIdentity) {
      this._fetchData();
    }
  };

  onAfterEnter(): void {
    this.accountTab =
      new URLSearchParams(window.location.search).get('tab') === 'sso'
        ? 'sso'
        : 'general';
    this.renderRoot.querySelector('sl-tab-group')?.show(this.accountTab);
  }

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('auth-change', this._handleAuthChange);
    window.addEventListener(
      BILLING_SUBSCRIPTION_CHANGED,
      this._handleSubscriptionChanged
    );
    this._fetchData();
  }

  disconnectedCallback(): void {
    window.removeEventListener('auth-change', this._handleAuthChange);
    window.removeEventListener(
      BILLING_SUBSCRIPTION_CHANGED,
      this._handleSubscriptionChanged
    );
    this.generation++;
    super.disconnectedCallback();
  }

  private _fetchData(): void {
    const generation = ++this.generation;
    this.authIdentity = getConsoleAuthIdentity();
    this.signedIn = this.authIdentity !== null;
    this._loading = this.signedIn;
    this._error = null;
    this.permissionsLoading = true;
    this.permissions = undefined;
    this.draft.stop();
    this.organizationName = '';
    this.isSavingOrg = false;
    this.orgSuccessMessage = '';
    this.orgErrorMessage = '';
    this.features = undefined;
    this._billingSummary = undefined;
    this._sessionArtifactUsage = undefined;
    this._artifactSettings = undefined;
    this._audioRetentionDraft = '';
    this._artifactSettingsSaving = false;
    this._artifactSettingsError = '';
    if (!this.signedIn) return;

    void this._loadOrganization(generation);
    void this._loadPermissions(generation);
    void this._loadFeatures(generation);
    void this._loadArtifactUsage(generation);
    void this._loadArtifactSettings(generation);
  }

  private async _loadOrganization(generation: number): Promise<void> {
    try {
      const account = await getAccountOrganization();
      if (generation === this.generation) {
        this.organizationName = this.savedName =
          account.organization_name ?? '';
        const typed = this.draft.begin('settings');
        if (typed) {
          this.organizationName = typed.name;
          this.typedDays = typed.days;
          if (typed.days && this._artifactSettings)
            this._audioRetentionDraft = typed.days;
        }
      }
    } catch (error) {
      if (generation === this.generation) {
        this._error =
          error instanceof Error
            ? error.message
            : 'Could not load the account.';
      }
    } finally {
      if (generation === this.generation) {
        this._loading = false;
        this._scrollToLinkedSection();
      }
    }
  }

  private async _loadPermissions(generation: number): Promise<void> {
    try {
      const profile = await getUserProfile();
      if (generation === this.generation)
        this.permissions = profile.permissions;
    } catch {
      // Preserve the fallback when the profile is unavailable. The server
      // enforces permissions on mutations.
    } finally {
      if (generation === this.generation) this.permissionsLoading = false;
    }
  }

  private async _loadFeatures(generation: number): Promise<void> {
    try {
      const features = await getFeatures();
      if (generation !== this.generation) return;
      this.features = features;
      if (features.features.billing === true) {
        void this._refreshBillingSummary(generation);
      }
    } catch {
      if (generation === this.generation) this.features = null;
    }
  }

  private async _loadArtifactUsage(generation: number): Promise<void> {
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/account/session-artifacts/usage'
      );
      const body = response.ok ? await response.json() : null;
      if (generation !== this.generation) return;
      const byKind = body?.by_kind;
      this._sessionArtifactUsage =
        typeof body?.used_bytes === 'number' &&
        typeof body?.budget_bytes === 'number' &&
        typeof byKind?.screenshot === 'number' &&
        typeof byKind?.recording === 'number'
          ? body
          : null;
    } catch {
      if (generation === this.generation) this._sessionArtifactUsage = null;
    }
  }

  private async _handleSaveOrganization(): Promise<void> {
    if (
      this._loading ||
      this._error ||
      !this.canManageAccount ||
      this.isSavingOrg
    )
      return;
    const generation = this.generation;
    this.isSavingOrg = true;
    this.orgSuccessMessage = '';
    this.orgErrorMessage = '';

    try {
      await updateAccountOrganization({
        organization_name: this.organizationName || null,
      });
      if (generation !== this.generation) return;
      this.savedName = this.organizationName;
      this.settled();
      this.orgSuccessMessage = 'Account name saved successfully';
      setTimeout(() => {
        if (generation === this.generation) this.orgSuccessMessage = '';
      }, 3000);
    } catch (error) {
      if (generation === this.generation) {
        this.orgErrorMessage = failureText(
          error,
          true,
          'Could not save the account name.'
        );
      }
    } finally {
      if (generation === this.generation) this.isSavingOrg = false;
    }
  }

  /** After a save only what is still not saved stays a draft. */
  private settled(): void {
    this.typedDays = '';
    const kept =
      this._audioRetentionDraft !==
      String(this._artifactSettings?.audio_retention_days ?? '');
    if (this.organizationName === this.savedName && !kept) {
      this.draft.finish();
      this.draft.begin('settings');
    }
  }

  private startOver(): void {
    this.draft.finish();
    this.typedDays = '';
    this.organizationName = this.savedName;
    if (this._artifactSettings)
      this._audioRetentionDraft = String(
        this._artifactSettings.audio_retention_days
      );
    this.draft.begin('settings');
    this.requestUpdate();
  }

  /** Format a byte count with binary units. */
  private _formatBytes(value: number): string {
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    let size = value;
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) {
      size /= 1024;
      unit += 1;
    }
    const text = Number.isInteger(size) ? String(size) : size.toFixed(1);
    return `${text} ${units[unit]}`;
  }

  /**
   * Scroll to linked storage or extension settings once the view renders.
   */
  private _scrollToLinkedSection(): void {
    const hash = window.location.hash;
    if (
      hash !== '#session-artifact-storage' &&
      hash !== '#extension-content' &&
      hash !== '#extension-risk'
    )
      return;
    void this.updateComplete.then(() => {
      this.renderRoot.querySelector(hash)?.scrollIntoView({ block: 'start' });
    });
  }

  /**
   * Kinds other than screenshot and recording that hold bytes. Shown with the
   * raw kind name until display labels land (#1083); unknown future kinds
   * render the same way instead of breaking the card.
   */
  private _otherArtifactKinds(usage: SessionArtifactUsage): [string, number][] {
    return Object.entries(usage.by_kind).filter(
      ([kind, bytes]) =>
        kind !== 'screenshot' &&
        kind !== 'recording' &&
        typeof bytes === 'number' &&
        bytes > 0
    );
  }

  /** ``generated_file`` becomes ``Generated file``. */
  private _kindLabel(kind: string): string {
    const words = kind.replace(/_/g, ' ');
    return words.charAt(0).toUpperCase() + words.slice(1);
  }

  private async _loadArtifactSettings(generation: number): Promise<void> {
    try {
      const res = await fetchWithAuth(
        REST_API_PREFIX + '/account/session-artifacts/settings'
      );
      const body = res.ok ? await res.json() : null;
      if (generation !== this.generation) return;
      if (
        typeof body?.audio_storage_enabled === 'boolean' &&
        typeof body.audio_retention_days === 'number' &&
        typeof body.audio_retention_max_days === 'number'
      ) {
        this._artifactSettings = body;
        this._audioRetentionDraft =
          this.typedDays || String(body.audio_retention_days);
      } else {
        this._artifactSettings = null;
      }
    } catch {
      if (generation === this.generation) this._artifactSettings = null;
    }
  }

  /** Saves the change; resolves true when the server accepted it. */
  private async _saveArtifactSettings(
    change: Partial<
      Pick<
        SessionArtifactSettings,
        'audio_storage_enabled' | 'audio_retention_days'
      >
    >
  ): Promise<boolean> {
    if (!this._artifactSettings || this._artifactSettingsSaving) return false;
    const generation = this.generation;
    this._artifactSettingsSaving = true;
    this._artifactSettingsError = '';
    try {
      const res = await fetchWithAuth(
        REST_API_PREFIX + '/account/session-artifacts/settings',
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(change),
        }
      );
      if (generation !== this.generation) return false;
      if (res.ok) {
        const body = await res.json();
        if (generation !== this.generation) return false;
        this._artifactSettings = body;
        // A toggle must not clobber a retention the user is still typing.
        if (change.audio_retention_days !== undefined) {
          this._audioRetentionDraft = String(body.audio_retention_days);
          this.settled();
        }
        return true;
      } else if (res.status === 403) {
        this._artifactSettingsError =
          'Only an account admin can change audio storage.';
      } else if (res.status === 422) {
        this._artifactSettingsError = `Retention must be between 1 and ${
          this._artifactSettings?.audio_retention_max_days ??
          'the session retention'
        } days.`;
      } else {
        this._artifactSettingsError = 'Could not save audio storage settings.';
      }
    } catch {
      if (generation === this.generation) {
        this._artifactSettingsError = 'Could not save audio storage settings.';
      }
    } finally {
      if (generation === this.generation) this._artifactSettingsSaving = false;
    }
    return false;
  }

  private async _onAudioToggle(event: Event): Promise<void> {
    const toggle = event.target as HTMLInputElement;
    const generation = this.generation;
    const saved = await this._saveArtifactSettings({
      audio_storage_enabled: toggle.checked,
    });
    if (!saved && generation === this.generation) {
      // Lit skips an unchanged ?checked binding, so put the control back to
      // what the server still has; it must never claim a state not saved.
      toggle.checked = this._artifactSettings?.audio_storage_enabled ?? false;
    }
  }

  private _onAudioRetentionSave(): void {
    const days = Number(this._audioRetentionDraft);
    if (!Number.isInteger(days)) {
      this._artifactSettingsError = 'Retention must be a whole number of days.';
      return;
    }
    void this._saveArtifactSettings({ audio_retention_days: days });
  }

  private _renderAudioStorageSettings() {
    const audio = this._artifactSettings;
    if (audio === undefined) {
      return html`<p class="usage-note" role="status">
        Loading audio storage settings…
      </p>`;
    }
    if (!audio) {
      return html`<p class="usage-note" role="status">
        Audio storage settings are unavailable.
      </p>`;
    }
    return html`
      <div class="audio-storage" data-testid="audio-storage-settings">
        <sl-switch
          data-testid="audio-storage-toggle"
          ?checked=${audio.audio_storage_enabled}
          ?disabled=${this._artifactSettingsSaving}
          @sl-change=${this._onAudioToggle}
          >Store raw audio</sl-switch
        >
        <div class="usage-note" data-testid="audio-storage-copy">
          Store raw audio deposited by agents. Off by default. Transcripts are
          stored either way.
        </div>
        <div class="audio-retention">
          <sl-input
            data-testid="audio-retention-days"
            type="number"
            min="1"
            max=${audio.audio_retention_max_days}
            label="Keep raw audio for (days)"
            value=${this._audioRetentionDraft}
            ?disabled=${this._artifactSettingsSaving}
            @sl-input=${(e: Event) =>
              (this._audioRetentionDraft = (
                e.target as HTMLInputElement
              ).value)}
          >
            <span slot="help-text">
              Older audio is expired: its bytes are dropped and the artifact row
              stays. At most ${audio.audio_retention_max_days} days (the session
              retention).
            </span>
          </sl-input>
          <sl-button
            size="small"
            data-testid="audio-retention-save"
            ?disabled=${
              this._artifactSettingsSaving ||
              this._audioRetentionDraft === String(audio.audio_retention_days)
            }
            @click=${this._onAudioRetentionSave}
            >Save retention</sl-button
          >
        </div>
        ${
          this._artifactSettingsError
            ? html`<sl-alert
                variant="danger"
                open
                data-testid="audio-storage-error"
                >${this._artifactSettingsError}</sl-alert
              >`
            : ''
        }
      </div>
    `;
  }

  /** Artifacts page filtered to one kind (#1087). */
  private _artifactsHref(kind?: string): string {
    return kind
      ? consoleHref(`/console/artifacts?kind=${encodeURIComponent(kind)}`)
      : consoleHref('/console/artifacts');
  }

  /** A usage cell whose label opens the Artifacts page for that kind. */
  private _kindUsageMetric(kind: string, label: string, bytes: number) {
    return html`
      <div class="usage-metric" data-kind=${kind}>
        <div class="usage-label">
          <a
            href=${this._artifactsHref(kind)}
            data-testid="artifact-kind-link"
            title="Browse ${label.toLowerCase()}"
            >${label}</a
          >
        </div>
        <div class="usage-value">${this._formatBytes(bytes)}</div>
      </div>
    `;
  }

  private _renderSessionArtifactUsage() {
    const usage = this._sessionArtifactUsage;
    return html`
      <div
        class="card"
        id="session-artifact-storage"
        data-testid="session-artifact-usage"
      >
        <div class="current-row">
          <span class="plan-name">Session artifact storage</span>
          ${
            usage
              ? html`<a
                  href=${this._artifactsHref()}
                  data-testid="browse-artifacts-link"
                  >Browse artifacts</a
                >`
              : ''
          }
        </div>
        ${
          usage === undefined
            ? html`<p class="usage-note" role="status">
                Loading storage usage…
              </p>`
            : usage
              ? html`<div class="usage-grid">
                  <div class="usage-metric">
                    <div class="usage-label">Used</div>
                    <div class="usage-value">
                      ${this._formatBytes(usage.used_bytes)} /
                      ${this._formatBytes(usage.budget_bytes)}
                    </div>
                  </div>
                  ${this._kindUsageMetric(
                    'screenshot',
                    'Screenshots',
                    usage.by_kind.screenshot
                  )}
                  ${this._kindUsageMetric(
                    'recording',
                    'Recordings',
                    usage.by_kind.recording
                  )}
                  ${this._otherArtifactKinds(usage).map(([kind, bytes]) =>
                    this._kindUsageMetric(kind, this._kindLabel(kind), bytes)
                  )}
                </div>`
              : html`<p class="usage-note" role="status">
                  Storage usage is unavailable.
                </p>`
        }
        ${this._renderAudioStorageSettings()}
      </div>
      <extension-content-setting
        id="extension-content"
      ></extension-content-setting>
      <extension-risk-setting id="extension-risk"></extension-risk-setting>
    `;
  }

  private async _refreshBillingSummary(
    generation: number,
    refresh = false
  ): Promise<void> {
    const request = ++this.billingRequest;
    let summary: BillingSummary | null = null;
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/billing/summary',
        refresh ? { cache: 'no-store' } : undefined
      );
      const body = response.ok ? await response.json() : null;
      if (
        body?.subscription === null ||
        typeof body?.subscription?.status === 'string'
      ) {
        summary = body;
      }
    } catch {
      // The section remains unavailable until a summary can be read.
    }
    if (generation !== this.generation || request !== this.billingRequest)
      return;
    if (summary || !refresh || this._billingSummary === undefined) {
      this._billingSummary = summary;
    }
  }

  private _renderBillingSummary() {
    if (this.features === null) {
      return html`<p role="status">
        Could not load optional account features.
      </p>`;
    }
    if (this.features?.features.billing !== true) return '';
    const summary = this._billingSummary;
    if (summary === undefined) {
      return html`<p role="status">Loading subscription details…</p>`;
    }
    if (!summary) {
      return html`<p role="status">Could not load subscription details.</p>`;
    }

    const subscription = summary.subscription;
    const periodEnd = subscription?.current_period_end;
    const trialExpired =
      summary.trial?.is_expired === true ||
      (subscription?.status === 'trialing' &&
        !!periodEnd &&
        parseUTCDate(periodEnd).getTime() < Date.now());
    const displayPlanName =
      summary.effective_plan?.name ??
      (trialExpired ? 'Free' : (summary.plan?.name ?? 'Free'));

    return html`<p class="current-plan" data-testid="billing-summary">
      You are on ${displayPlanName} ·
      ${trialExpired ? 'Free' : billingStatusLabel(subscription?.status)}.
      <a href=${consoleHref(PLAN_PAGE_PATH)}>Subscription, usage and seats</a>
    </p>`;
  }

  static styles = [
    unsafeCSS(pricingStyles),
    unsafeCSS(consoleStyles),
    settingsStyles,
    css`
      sl-tab-group[page-tabs]::part(nav) {
        display: none;
      }

      .status-chip {
        display: inline-flex;
        align-items: center;
        gap: 0.5rem;
        padding: 0.25rem 0.5rem;
        border-radius: 999px;
        background: var(--sl-color-neutral-200);
        color: var(--sl-color-neutral-800);
        font-weight: 600;
        font-size: 0.85rem;
      }
      .status-chip.pending {
        background: var(--sl-color-warning-200);
        color: var(--sl-color-warning-800);
      }

      .card {
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: 16px;
        padding: 1rem 1.25rem;
      }

      .plan-name {
        font-weight: 700;
      }

      .actions {
        display: flex;
        gap: 0.5rem;
        flex-wrap: wrap;
        margin-top: 0.5rem;
      }

      .billing-toggle {
        margin-bottom: 1rem;
      }

      .features {
        list-style: none;
        padding: 0;
        margin: 0.5rem 0 1rem 0;
        display: flex;
        flex-direction: column;
        gap: 0.5rem;
      }
      .feature {
        display: flex;
        gap: 0.5rem;
        align-items: baseline;
        color: var(--sl-color-neutral-800);
      }
      .feature.excluded {
        color: var(--console-meta-color);
      }
      .feat-icon {
        color: var(--sl-color-success-600);
      }
      .feature.excluded .feat-icon {
        color: var(--console-meta-color);
      }
      .feat-text {
        flex: 1;
      }
      .feat-value {
        color: var(--sl-color-neutral-700);
      }
      .more {
        color: var(--sl-color-neutral-600);
        font-size: 0.95rem;
      }

      .cta {
        margin-top: auto;
        width: 100%;
      }

      /* One hairline row, not five boxes inside a card: DESIGN.md depth
         limit two. The rule between the numbers separates them; a border and
         a fill around each one adds a third layer for no information. */
      .usage-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
        gap: 0.75rem;
        margin-top: 1rem;
        padding-bottom: 0.875rem;
        border-bottom: 1px solid var(--console-hairline);
        /* Clips the rule of whichever metric starts a row: see below. */
        overflow: hidden;
      }

      /* The separator is drawn in the gap to the metric's left rather than on
         its own border, because a border follows DOM order and this grid
         wraps: once it does, the first metric of the second row would carry a
         rule with nothing beside it. Sitting in the gap, that rule falls
         outside the grid's box and is clipped away. */
      .usage-metric {
        position: relative;
      }

      .usage-metric::before {
        content: '';
        position: absolute;
        top: 0;
        bottom: 0;
        left: -0.375rem;
        border-left: 1px solid var(--console-hairline);
      }

      .usage-label {
        color: var(--sl-color-neutral-600);
        font-size: 0.85rem;
        margin-bottom: 0.35rem;
      }

      .usage-value {
        color: var(--sl-color-neutral-900);
        font-size: 1rem;
        font-weight: 700;
      }

      .usage-note {
        margin-top: 1rem;
        color: var(--sl-color-neutral-700);
      }

      .audio-storage {
        margin-top: 1.25rem;
        display: flex;
        flex-direction: column;
        gap: 0.75rem;
      }

      .audio-storage sl-switch {
        /* Only the control and its label are clickable; no dead row. */
        align-self: flex-start;
      }

      .audio-storage .usage-note {
        margin-top: 0;
      }

      .audio-retention {
        display: flex;
        align-items: flex-start;
        gap: 0.75rem;
        max-width: 32rem;
      }

      .audio-retention sl-button {
        /* Line up with the input, below its label. */
        margin-top: calc(var(--sl-input-label-font-size-medium) * 1.8);
      }

      .usage-models {
        margin-top: 1rem;
        display: flex;
        flex-direction: column;
        gap: 0.75rem;
      }

      .usage-model-row {
        display: flex;
        justify-content: space-between;
        gap: 1rem;
        align-items: flex-start;
        padding-top: 0.75rem;
        border-top: 1px solid var(--sl-color-neutral-200);
      }

      .usage-model-row:first-child {
        border-top: none;
        padding-top: 0;
      }

      .usage-model-name {
        font-weight: 600;
        color: var(--sl-color-neutral-900);
      }

      .usage-model-meta {
        color: var(--sl-color-neutral-600);
        font-size: 0.9rem;
      }

      .usage-model-cost {
        font-weight: 700;
        color: var(--sl-color-neutral-900);
        white-space: nowrap;
      }

      .seat-warning {
        color: var(--sl-color-warning-700);
        font-weight: 600;
      }

      .quota-figures {
        color: var(--sl-color-neutral-700);
        font-size: 0.9rem;
        white-space: nowrap;
      }

      .quota-bar {
        height: 8px;
        border-radius: 999px;
        background: var(--sl-color-neutral-200);
        overflow: hidden;
        margin: 0.75rem 0 0.5rem 0;
      }

      .quota-fill {
        height: 100%;
        background: var(--sl-color-primary-600);
        transition: width 0.2s ease-in-out;
      }

      .quota-fill.warn {
        background: var(--sl-color-warning-600);
      }

      /* Over quota is amber, never red: nothing has broken and nothing has
         stopped, so the meter must not read as an outage. */
      .quota-fill.over {
        background: var(--sl-color-warning-700);
      }
    `,
  ];

  render() {
    const canManageAccount = this.canManageAccount;
    if (this.signedIn && isNewConsole()) {
      if (this.accountTab === 'sso')
        return html` <view-header
            headerText="Single sign-on"
            description="Test sign-in before making a provider mandatory."
          ></view-header>
          ${this.permissionsLoading ? html`<sl-skeleton></sl-skeleton>` : canManageAccount ? html`<sso-settings></sso-settings>` : html`<p>You need account management access to change sign-in.</p>`}`;
      return html` <view-header
          headerText="Account"
          description="These settings apply to everyone in this account."
        >
          ${
            canManageAccount
              ? html`<sl-button
                  size="small"
                  variant="primary"
                  class="settings-button"
                  slot="main-column"
                  data-testid="save-account-name"
                  @click=${this._handleSaveOrganization}
                  ?disabled=${this._loading || !!this._error || !this.organizationName.trim()}
                  ?loading=${this.isSavingOrg}
                  >Save account</sl-button
                >`
              : ''
          }
        </view-header>
        <div class="column-layout dashboard">
          <div class="main-column">
            ${
              this.permissionsLoading
                ? html`<div
                    aria-busy="true"
                    class="settings-panel settings-body"
                  >
                    <sl-skeleton></sl-skeleton>
                  </div>`
                : canManageAccount
                  ? html`
                      <section class="settings-panel settings-body">
                        ${
                          this._error
                            ? html`<p role="alert">
                                ${this._error}
                                <sl-button @click=${this._fetchData}
                                  >Retry</sl-button
                                >
                              </p>`
                            : html` ${this.draft.notice(() => this.startOver())}
                                <sl-input
                                  label="Account name"
                                  .value=${this.organizationName}
                                  ?disabled=${this._loading || this.isSavingOrg}
                                  @sl-input=${(event: Event) => (this.organizationName = (event.target as HTMLInputElement).value)}
                                ></sl-input>`
                        }
                        <div role="status">
                          ${this.orgSuccessMessage || this.orgErrorMessage}
                        </div>
                      </section>
                      ${this._renderSessionArtifactUsage()}
                    `
                  : ''
            }
            ${this.features?.features.billing ? this._renderBillingSummary() : ''}
            <session-summary-settings
              id="session-summaries"
            ></session-summary-settings>
            ${
              canManageAccount
                ? html`
                    <member-visibility-settings></member-visibility-settings>
                    <weekly-report-settings></weekly-report-settings>
                    <delivery-report-policy-settings></delivery-report-policy-settings>
                    <outcome-definition-settings></outcome-definition-settings>
                    <runner-policy-settings></runner-policy-settings>
                  `
                : ''
            }
            <usage-summary-panel></usage-summary-panel>
          </div>
          <aside class="side-column">${this.sections.security()}</aside>
        </div>`;
    }
    if (!this.signedIn || this._loading) {
      return html`
        <view-header headerText="Account" width="narrow"></view-header>
        <div class="column-layout narrow">
          <div class="main-column">
            ${
              this.signedIn
                ? html`<p role="status">Loading account details…</p>`
                : html`<p role="status">
                    <a href="/login">Sign in</a> to view account settings.
                  </p>`
            }
          </div>
        </div>
      `;
    }

    return html`
      <view-header headerText="Account" width="narrow"></view-header>
      ${isNewConsole() && this.features?.features.preloop_agent === true ? html`<sl-button variant="text" href="/console/agents/preloop_agent?tab=access">Preloop agent settings</sl-button>` : ''}
      <sl-tab-group
        ?page-tabs=${isNewConsole()}
        @sl-tab-show=${(event: CustomEvent<{ name: string }>) => {
          if (event.target !== event.currentTarget) return;
          this.accountTab = event.detail.name;
          const url = new URL(window.location.href);
          if (this.accountTab === 'sso') url.searchParams.set('tab', 'sso');
          else url.searchParams.delete('tab');
          window.history.replaceState(window.history.state, '', url);
        }}
      >
        <sl-tab
          slot="nav"
          panel="general"
          ?active=${this.accountTab === 'general'}
          >General</sl-tab
        >
        <sl-tab slot="nav" panel="sso" ?active=${this.accountTab === 'sso'}
          >Single sign-on</sl-tab
        >
        <sl-tab-panel name="general" ?active=${this.accountTab === 'general'}>
          <div class="column-layout narrow">
            <div class="main-column">
              <!-- Account details section -->
              <sl-card style="margin-bottom: 2rem;">
                <h2
                  slot="header"
                  style="margin: 0; font-size: var(--console-text-card-title);"
                >
                  Account
                </h2>

                ${
                  this.orgSuccessMessage
                    ? html`
                        <sl-alert variant="success" open closable>
                          <sl-icon slot="icon" name="check-circle"></sl-icon>
                          ${this.orgSuccessMessage}
                        </sl-alert>
                      `
                    : ''
                }
                ${
                  this.orgErrorMessage
                    ? html`
                        <sl-alert variant="danger" open closable>
                          <sl-icon
                            slot="icon"
                            name="exclamation-triangle"
                          ></sl-icon>
                          ${this.orgErrorMessage}
                        </sl-alert>
                      `
                    : ''
                }
                ${
                  this._error
                    ? html`<sl-alert variant="danger" open
                        >${this._error}</sl-alert
                      >`
                    : html`<div
                        style="display: flex; flex-direction: column; gap: 1rem;"
                      >
                        ${this.draft.notice(() => this.startOver())}
                        <sl-input
                          label="Account name"
                          placeholder="Enter your account name"
                          value=${this.organizationName}
                          @sl-input=${(e: any) =>
                            (this.organizationName = e.target.value)}
                          ?disabled=${this.isSavingOrg || !canManageAccount}
                        >
                          <span slot="help-text">
                            ${
                              this.permissionsLoading
                                ? 'Checking account permissions…'
                                : canManageAccount
                                  ? 'This name will be displayed across the application'
                                  : 'Changing the account name needs the manage account permission.'
                            }
                          </span>
                        </sl-input>

                        <div>
                          <sl-button
                            variant="primary"
                            @click=${this._handleSaveOrganization}
                            ?loading=${this.isSavingOrg}
                            ?disabled=${!canManageAccount}
                            data-testid="save-account-name"
                          >
                            Save account name
                          </sl-button>
                        </div>
                      </div>`
                }
              </sl-card>

              ${
                // Subaccounts are created from the account they sit under, so
                // the list lives here rather than behind its own nav entry. The
                // card hides itself on a subaccount.
                hasCapability(this.features?.features, 'account_hierarchy')
                  ? html`<subaccounts-view embedded></subaccounts-view>`
                  : ''
              }
              <member-visibility-settings></member-visibility-settings>
              <session-summary-settings
                id="session-summaries"
              ></session-summary-settings>
              <weekly-report-settings></weekly-report-settings>
              <delivery-report-policy-settings></delivery-report-policy-settings>
              <outcome-definition-settings></outcome-definition-settings>
              <runner-policy-settings></runner-policy-settings>
              ${this._renderSessionArtifactUsage()}
              ${this._renderBillingSummary()}
              <usage-summary-panel></usage-summary-panel>
            </div>
          </div>
        </sl-tab-panel>
        <sl-tab-panel name="sso" ?active=${this.accountTab === 'sso'}>
          ${this.accountTab === 'sso' ? html`<sso-settings></sso-settings>` : ''}
        </sl-tab-panel>
      </sl-tab-group>
    `;
  }
}
