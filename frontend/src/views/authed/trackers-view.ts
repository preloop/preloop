import {
  callerPath,
  can,
  invalidateWork,
  workRequest,
} from './tracker-work-data';
import './tracker-work';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../console-session';
import { focusFormTitle, type FormRequest } from '../../services/console-form';
import { ConsoleStatus } from '../../controllers/console-status';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state, query } from 'lit/decorators.js';
import { Router } from '../../router';
import '../../components/tracker-list.ts';
import '../../components/add-tracker-modal.ts';
import '../../components/unlocked-tools-review-dialog.ts';
import type { Tracker } from '../../components/tracker-item.ts';
import type { TrackerList } from '../../components/tracker-list.ts';
import {
  BITBUCKET_CONNECT_ERROR_PARAM,
  BITBUCKET_CONNECT_HANDLE_PARAM,
  BITBUCKET_CONNECT_TRACKER_PARAM,
  describeBitbucketConnectError,
  describeJiraConnectError,
  JIRA_CONNECT_ERROR_PARAM,
  JIRA_CONNECT_HANDLE_PARAM,
  JIRA_CONNECT_TRACKER_PARAM,
} from '../../api';
import consoleStyles from '../../styles/console-styles.css?inline';
import '../../components/view-header';
import { pageTitle } from '../../utils/page-title';

@customElement('trackers-view')
export class TrackersView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private isAddingTracker = false;

  @state()
  private editingTracker: Tracker | null = null;

  @state()
  private githubInstallationId: string | null = null;

  @state()
  private githubTargetLogin: string | null = null;

  @state()
  private githubError: string | null = null;

  /** Opaque Bitbucket consent completion handle from the callback redirect. */
  @state()
  private bitbucketConnectHandle: string | null = null;

  /** Managed tracker being reconnected, when the handle belongs to one. */
  @state()
  private bitbucketReconnectTrackerId: string | null = null;

  @state()
  private bitbucketError: string | null = null;

  /** Opaque Jira completion handle from `?jira_connect=` (never a token). */
  @state()
  private jiraConnectHandle: string | null = null;

  @state()
  private jiraReconnectTrackerId: string | null = null;

  @state()
  private jiraError: string | null = null;

  /** Stashed until the add-tracker modal fully closes (incl. warnings flow). */
  @state()
  private pendingUnlockedToolNames: string[] | null = null;

  @state()
  private showUnlockReview = false;

  @state()
  private unlockReviewToolNames: string[] = [];

  @query('tracker-list')
  private trackerListElement: TrackerList | undefined;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      details {
        overflow-wrap: anywhere;
      }
      summary {
        cursor: pointer;
      }
    `,
  ];

  private _connectionDetails(message: string) {
    if (message.length <= 160 && !message.includes('\n')) return message;
    return html`<details>
      <summary>Connection diagnostics</summary>
      ${message}
    </details>`;
  }

  private entry = '';
  onAfterEnter(): void {
    if (!this.workEnabled || this.entry === location.href) return;
    this.isAddingTracker = false;
    this.editingTracker = null;
    this._handleUrlAction();
    this._handleGitHubCallback();
    this._handleBitbucketCallback();
    this._handleJiraCallback();
    void this.openConnection();
  }
  @state() private workEnabled = currentConsoleSession()?.enabled;
  async connectedCallback() {
    super.connectedCallback();
    // This page draws its own heading rather than view-header, so it names
    // the tab itself; otherwise the tab keeps the marketing default.
    document.title = pageTitle('Trackers');
    this._handleUrlAction();
    this._handleGitHubCallback();
    this._handleBitbucketCallback();
    this._handleJiraCallback();
    this.workEnabled =
      currentConsoleSession()?.enabled ??
      (await consoleSessionReady())?.enabled ??
      false;
    if (this.workEnabled && this.isConnected) void this.openConnection();
  }

  /**
   * Jira (Atlassian) consent callback: same contract as Bitbucket. Only an
   * opaque handle or a sanitized error code arrives, and both leave the
   * address bar and history immediately.
   */
  private _handleJiraCallback() {
    const params = new URLSearchParams(window.location.search);
    const handle = params.get(JIRA_CONNECT_HANDLE_PARAM);
    const trackerId = params.get(JIRA_CONNECT_TRACKER_PARAM);
    const error = params.get(JIRA_CONNECT_ERROR_PARAM);
    if (!handle && !error) {
      return;
    }
    const cleaned = new URL(window.location.href);
    cleaned.searchParams.delete(JIRA_CONNECT_HANDLE_PARAM);
    cleaned.searchParams.delete(JIRA_CONNECT_TRACKER_PARAM);
    cleaned.searchParams.delete(JIRA_CONNECT_ERROR_PARAM);
    window.history.replaceState({}, '', cleaned.toString());
    if (error) {
      this.jiraError = describeJiraConnectError(error);
      return;
    }
    this.jiraConnectHandle = handle;
    this.jiraReconnectTrackerId = trackerId;
    this.isAddingTracker = true;
  }

  /**
   * Bitbucket consent callback. The URL carries only an opaque completion
   * handle (or a sanitized error code); both are removed from the address bar
   * and history immediately so a reload or a shared link cannot replay them.
   */
  private _handleBitbucketCallback() {
    const params = new URLSearchParams(window.location.search);
    const handle = params.get(BITBUCKET_CONNECT_HANDLE_PARAM);
    const trackerId = params.get(BITBUCKET_CONNECT_TRACKER_PARAM);
    const error = params.get(BITBUCKET_CONNECT_ERROR_PARAM);
    if (!handle && !error) {
      return;
    }
    const cleaned = new URL(window.location.href);
    cleaned.searchParams.delete(BITBUCKET_CONNECT_HANDLE_PARAM);
    cleaned.searchParams.delete(BITBUCKET_CONNECT_TRACKER_PARAM);
    cleaned.searchParams.delete(BITBUCKET_CONNECT_ERROR_PARAM);
    window.history.replaceState({}, '', cleaned.toString());
    if (error) {
      this.bitbucketError = describeBitbucketConnectError(error);
      return;
    }
    this.bitbucketConnectHandle = handle;
    this.bitbucketReconnectTrackerId = trackerId;
    this.isAddingTracker = true;
  }

  private _handleUrlAction() {
    const params = new URLSearchParams(window.location.search);
    if (params.get('action') === 'add') {
      this.isAddingTracker = true;
      // Clean up the URL subtly
      const newUrl = new URL(window.location.href);
      newUrl.searchParams.delete('action');
      window.history.replaceState({}, '', newUrl.toString());
    }
  }

  private _handleGitHubCallback() {
    const params = new URLSearchParams(window.location.search);

    // Handle GitHub OAuth callback
    const installationId = params.get('github_installation_id');
    const targetLogin = params.get('target_login');
    const returnedState = params.get('state');
    const error = params.get('github_error');
    const errorDescription = params.get('error_description');

    if (error || installationId) {
      const url = new URL(window.location.href);
      for (const field of [
        'github_installation_id',
        'target_login',
        'state',
        'github_error',
        'error_description',
      ])
        url.searchParams.delete(field);
      window.history.replaceState(window.history.state, '', url);
    }
    if (error) {
      this.githubError = errorDescription || error;
      // Clear stored state and URL params
      sessionStorage.removeItem('github_oauth_state');
      return;
    }

    if (installationId) {
      // Validate CSRF state token
      const storedState = sessionStorage.getItem('github_oauth_state');
      sessionStorage.removeItem('github_oauth_state');

      if (!storedState || storedState !== returnedState) {
        this.githubError =
          'OAuth state mismatch. This may be a CSRF attack or the session expired. Please try again.';
        return;
      }

      this.githubInstallationId = installationId;
      this.githubTargetLogin = targetLogin;
      // Auto-open the add tracker modal
      this.isAddingTracker = true;
    }
  }

  @state() private launchingTracker = false;

  async openConsoleForm({ id, signal }: FormRequest): Promise<void> {
    if (
      !['tracker.connect', 'github.connect'].includes(id) ||
      signal.aborted ||
      !this.workEnabled ||
      !can('create_trackers')
    )
      return;
    // A launcher must never resume an earlier provider callback.
    this.githubInstallationId = this.githubTargetLogin = null;
    this.bitbucketConnectHandle = this.jiraConnectHandle = null;
    this.bitbucketReconnectTrackerId = this.jiraReconnectTrackerId = null;
    this.githubError = this.bitbucketError = this.jiraError = null;
    this.returnTo = '';
    this.requestedProject = '';
    this.launchingTracker = true;
    this._openAddTrackerForm();
    signal.addEventListener(
      'abort',
      () => {
        this.launchingTracker = false;
        this.isAddingTracker = false;
      },
      { once: true }
    );
    await focusFormTitle(this, signal, 'add-tracker-modal');
  }

  private _openAddTrackerForm() {
    if (this.workEnabled) {
      const url = new URL(location.href);
      url.searchParams.set('dialog', 'connect');
      history.replaceState(history.state, '', url);
      this.entry = location.href;
    }
    this.isAddingTracker = true;
    this.editingTracker = null;
  }

  private _stashUnlockedTools(detail: {
    tracker?: { unlocked_tool_names?: string[] };
  }) {
    const names = detail?.tracker?.unlocked_tool_names;
    if (Array.isArray(names) && names.length > 0) {
      this.pendingUnlockedToolNames = names;
    }
  }

  private _openUnlockReviewIfPending() {
    if (!this.pendingUnlockedToolNames?.length || this.showUnlockReview) {
      return;
    }
    this.unlockReviewToolNames = [...this.pendingUnlockedToolNames];
    this.pendingUnlockedToolNames = null;
    this.showUnlockReview = true;
  }

  private _clearPendingUnlockReview() {
    this.pendingUnlockedToolNames = null;
  }

  private _closeUnlockReview() {
    this.showUnlockReview = false;
    this.unlockReviewToolNames = [];
  }

  private _maybeRedirectAfterTrackerModal(): boolean {
    const redirectBack = sessionStorage.getItem('github_oauth_redirect_back');
    if (redirectBack) {
      sessionStorage.removeItem('github_oauth_redirect_back');
      this._clearPendingUnlockReview();
      Router.go(redirectBack);
      return true;
    }

    const fromWelcome = sessionStorage.getItem('github_oauth_from_welcome');
    if (fromWelcome) {
      sessionStorage.removeItem('github_oauth_from_welcome');
      this._clearPendingUnlockReview();
      Router.go('/console');
      return true;
    }
    return false;
  }

  private _closeAddTrackerForm() {
    this.launchingTracker = false;
    this.isAddingTracker = false;
    this.editingTracker = null;
    this.bitbucketConnectHandle = null;
    this.bitbucketReconnectTrackerId = null;
    this.jiraConnectHandle = null;
    this.jiraReconnectTrackerId = null;

    if (this._maybeRedirectAfterTrackerModal()) {
      return;
    }
    // Warnings flow: add modal stays open until Done; open review after close.
    this._openUnlockReviewIfPending();
  }

  private async _handleTrackerAdded(event: CustomEvent) {
    this._stashUnlockedTools(event.detail ?? {});

    // Don't close modal if there are warnings to display
    if (!event.detail?.hasWarnings) {
      this.launchingTracker = false;
      this.isAddingTracker = false;

      if (this._maybeRedirectAfterTrackerModal()) {
        await this.trackerListElement?.fetchTrackers();
        return;
      }
      this._openUnlockReviewIfPending();
    }
    await this.trackerListElement?.fetchTrackers();
  }

  private async _handleTrackerUpdated(event: CustomEvent) {
    // Don't close modal if there are warnings to display
    if (!event.detail?.hasWarnings) {
      this.editingTracker = null;
    }
    await this.trackerListElement?.fetchTrackers();
  }

  private _handleTrackerEdit(event: CustomEvent) {
    this.editingTracker = event.detail.tracker;
    this.launchingTracker = false;
    this.isAddingTracker = false;
  }

  @state()
  private trackerCount: number | null = null;

  @state()
  private accountTrackers: Tracker[] = [];

  private _handleTrackersChanged(event: CustomEvent) {
    this.trackerCount = event.detail.count ?? 0;
    this.accountTrackers = event.detail.trackers ?? [];
  }

  private _dismissGitHubError() {
    this.githubError = null;
  }

  private _dismissBitbucketError() {
    this.bitbucketError = null;
  }

  @state() private returnTo = '';
  @state() private requestedProject = '';
  private async openConnection(): Promise<void> {
    const entry = (this.entry = location.href);
    const params = new URLSearchParams(location.search);
    this.returnTo = callerPath(params.get('returnTo'));
    this.requestedProject = params.get('project') || '';
    const callback =
      this.githubInstallationId ||
      this.bitbucketConnectHandle ||
      this.jiraConnectHandle ||
      this.githubError ||
      this.bitbucketError ||
      this.jiraError;
    if (callback) {
      const key = this.draftKey();
      const raw = sessionStorage.getItem(key);
      sessionStorage.removeItem(key);
      sessionStorage.removeItem('github_oauth_redirect_back');
      if (raw) {
        try {
          const draft = JSON.parse(raw);
          if (draft.expires > Date.now()) {
            this.returnTo = callerPath(draft.path);
            this.requestedProject = draft.project || '';
          }
        } catch {
          this.returnTo = '';
        }
      }
    }
    const edit = params.get('edit');
    const session = currentConsoleSession();
    if (edit && can('edit_trackers')) {
      try {
        const tracker = await workRequest<Tracker>(
          '/trackers/' + encodeURIComponent(edit)
        );
        if (
          !this.isConnected ||
          entry !== this.entry ||
          !session?.enabled ||
          currentConsoleSession()?.cache !== session.cache
        )
          return;
        const { jira_manual_webhook: _manual, ...connection } =
          tracker as Tracker & { jira_manual_webhook?: unknown };
        this.editingTracker = connection;
      } catch {
        if (
          entry === this.entry &&
          this.isConnected &&
          currentConsoleSession()?.cache === session?.cache
        )
          this.githubError = 'We could not verify this connection.';
      }
    } else if (edit) {
      this.githubError = 'You cannot edit this tracker.';
    } else if (params.get('dialog') === 'connect') this.isAddingTracker = true;
  }
  private draftKey(): string {
    const scope = currentConsoleSession()?.cache.scope;
    return 'tracker-return:' + JSON.stringify(scope);
  }
  private rememberCaller(): void {
    // Only the route, repository identity and expiry survive the provider round trip.
    sessionStorage.setItem(
      this.draftKey(),
      JSON.stringify({
        path: this.returnTo,
        project: this.requestedProject,
        expires: Date.now() + 900000,
      })
    );
  }
  private closeConnection(event: CustomEvent): void {
    this.launchingTracker = false;
    const detail = event.detail ?? {};
    sessionStorage.removeItem(this.draftKey());
    const url = new URL(this.returnTo || location.href, location.origin);
    if (!this.returnTo) {
      url.searchParams.delete('dialog');
      url.searchParams.delete('edit');
    }
    if (detail.success) {
      const cache = currentConsoleSession()?.cache;
      if (cache) invalidateWork(cache);
      if (detail.trackerId && this.returnTo) {
        url.searchParams.set('trackerId', detail.trackerId);
        if (detail.project) url.searchParams.set('project', detail.project);
      }
    }
    this.isAddingTracker = false;
    this.editingTracker = null;
    this.githubInstallationId =
      this.bitbucketConnectHandle =
      this.jiraConnectHandle =
        null;
    if (this.returnTo) {
      Router.go(url.pathname + url.search + url.hash);
      return;
    }
    history.replaceState(history.state, '', url);
    this.entry = location.href;
    this._openUnlockReviewIfPending();
    const page = this.shadowRoot?.querySelector('tracker-work');
    page?.dispatchEvent(new Event('connection-closed'));
    page?.shadowRoot?.querySelector<HTMLElement>('#connect')?.focus();
  }
  protected updated(): void {
    if (!this.isConnected || !this.workEnabled) return;
    document.title = pageTitle(
      this.shadowRoot?.querySelector('add-tracker-modal')
        ? this.editingTracker
          ? 'Reconnect tracker'
          : 'Connect a tracker'
        : 'Trackers'
    );
  }
  private workPage(): unknown {
    const open = this.isAddingTracker || !!this.editingTracker;
    const allowed = can(
      this.editingTracker ||
        this.bitbucketReconnectTrackerId ||
        this.jiraReconnectTrackerId
        ? 'edit_trackers'
        : 'create_trackers'
    );
    return html`<tracker-work
        page="trackers"
        @connect=${this._openAddTrackerForm}
      ></tracker-work>
      ${this.githubError || this.bitbucketError || this.jiraError ? html`<p role="alert">We could not verify this connection. ${this.bitbucketError || this.jiraError || 'Check the sign-in and try again.'}</p>` : ''}
      ${
        open && allowed
          ? html`<add-tracker-modal
              guided
              data-agent-form=${this.editingTracker ? nothing : 'tracker.connect'}
              .focusTitle=${this.launchingTracker}
              .tracker=${this.editingTracker}
              .requestedProject=${this.requestedProject}
              .githubInstallationId=${this.githubInstallationId}
              .githubTargetLogin=${this.githubTargetLogin}
              .bitbucketConnectHandle=${this.bitbucketConnectHandle}
              .bitbucketReconnectTrackerId=${this.bitbucketReconnectTrackerId}
              .jiraConnectHandle=${this.jiraConnectHandle}
              .jiraReconnectTrackerId=${this.jiraReconnectTrackerId}
              @tracker-consent=${this.rememberCaller}
              @tracker-added=${(e: CustomEvent) => this._stashUnlockedTools(e.detail)}
              @close-modal=${this.closeConnection}
            ></add-tracker-modal>`
          : open
            ? html`<p role="alert">
                You cannot register trackers or inspect these projects. Ask an
                admin for access.
              </p>`
            : ''
      }
      ${this.returnTo && (!open || !allowed) ? html`<sl-button @click=${() => this.closeConnection(new CustomEvent('close-modal'))}>Return without changes</sl-button>` : ''}
      <unlocked-tools-review-dialog
        .open=${this.showUnlockReview}
        .toolNames=${this.unlockReviewToolNames}
        @close=${this._closeUnlockReview}
      ></unlocked-tools-review-dialog>`;
  }

  render() {
    if (this.workEnabled === undefined) return html`<h1>Trackers</h1>`;
    if (this.workEnabled) return this.workPage();
    return html`
      <view-header
        headerText="Trackers"
        description="Issue trackers connected to Preloop, like GitHub, GitLab, or Jira. Trackers give flows their triggers and agents their issue tools."
        width="narrow"
      >
        ${
          this.trackerCount !== null && this.trackerCount > 0
            ? html`
                <div slot="main-column">
                  <sl-button
                    variant="primary"
                    @click=${this._openAddTrackerForm}
                  >
                    <sl-icon slot="prefix" name="plus-lg"></sl-icon>
                    Add tracker
                  </sl-button>
                </div>
              `
            : ''
        }
      </view-header>
      <div class="column-layout narrow">
        <div class="main-column">
          ${
            this.githubError
              ? html`
                  <sl-alert
                    variant="danger"
                    open
                    closable
                    @sl-after-hide=${this._dismissGitHubError}
                  >
                    <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                    <strong>GitHub Connection Failed</strong><br />
                    ${this._connectionDetails(this.githubError)}
                  </sl-alert>
                `
              : ''
          }
          ${
            this.bitbucketError
              ? html`
                  <sl-alert
                    variant="danger"
                    open
                    closable
                    class="bitbucket-connect-error"
                    @sl-after-hide=${this._dismissBitbucketError}
                  >
                    <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                    <strong>Bitbucket Connection Failed</strong><br />
                    ${this._connectionDetails(this.bitbucketError)}
                  </sl-alert>
                `
              : ''
          }
          ${
            this.jiraError
              ? html`
                  <sl-alert
                    variant="danger"
                    open
                    closable
                    class="jira-connect-error"
                    @sl-after-hide=${() => (this.jiraError = null)}
                  >
                    <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                    <strong>Jira Connection Failed</strong><br />
                    ${this._connectionDetails(this.jiraError)}
                  </sl-alert>
                `
              : ''
          }
          ${
            this.isAddingTracker
              ? html`<add-tracker-modal
                  .focusTitle=${this.launchingTracker}
                  .githubInstallationId=${this.githubInstallationId}
                  .githubTargetLogin=${this.githubTargetLogin}
                  .bitbucketConnectHandle=${this.bitbucketConnectHandle}
                  .bitbucketReconnectTrackerId=${this.bitbucketReconnectTrackerId}
                  .jiraConnectHandle=${this.jiraConnectHandle}
                  .jiraReconnectTrackerId=${this.jiraReconnectTrackerId}
                  .existingTrackers=${this.accountTrackers}
                  @tracker-added=${this._handleTrackerAdded}
                  @tracker-updated=${this._handleTrackerUpdated}
                  @close-modal=${this._closeAddTrackerForm}
                ></add-tracker-modal>`
              : ''
          }
          ${
            this.editingTracker
              ? html`<add-tracker-modal
                  .tracker=${this.editingTracker}
                  @tracker-updated=${this._handleTrackerUpdated}
                  @close-modal=${this._closeAddTrackerForm}
                ></add-tracker-modal>`
              : ''
          }
          <unlocked-tools-review-dialog
            .open=${this.showUnlockReview}
            .toolNames=${this.unlockReviewToolNames}
            @close=${this._closeUnlockReview}
          ></unlocked-tools-review-dialog>
          <tracker-list
            @tracker-edit=${this._handleTrackerEdit}
            @tracker-add-request=${this._openAddTrackerForm}
            @trackers-changed=${this._handleTrackersChanged}
          ></tracker-list>
        </div>
      </div>
    `;
  }
}
