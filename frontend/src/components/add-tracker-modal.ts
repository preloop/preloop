import consoleStyles from '../styles/console-styles.css?inline';
import { currentConsoleSession } from '../console-session';
import {
  previewStyles,
  sampleRow,
  type TrackerPreview,
} from './tracker-preview';
import { hookLabel } from '../utils/tracker-status';
import { pageTitle } from '../utils/page-title';
import { parseUTCDate } from '../utils/date';
import {
  can,
  providers,
  workRequest,
  type WorkItem,
} from '../views/authed/tracker-work-data';
import { LitElement, html, css, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import * as api from '../api';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import type SlInput from '@shoelace-style/shoelace/dist/components/input/input.js';
import type SlTreeItem from '@shoelace-style/shoelace/dist/components/tree-item/tree-item.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/tree/tree.js';
import '@shoelace-style/shoelace/dist/components/tree-item/tree-item.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import type { Tracker } from './tracker-item.ts';
import { groupProjectsByGroup, projectPath } from '../utils/tracker-scope';

const hookHelp: Record<string, string> = {
  github:
    'App hooks are managed for you. Tokens need repository webhook access.',
  gitlab:
    'Preloop creates project hooks with Maintainer access. Ask an Owner for group hooks.',
  azure_devops:
    'Preloop creates service hooks with View and Edit subscriptions. Otherwise ask a project admin.',
  bitbucket:
    'Preloop needs webhook access to create hooks. Ask a workspace admin if access is missing.',
  bitbucket_dc:
    'A repository admin can grant Preloop permission to create hooks.',
  linear: 'Read issues and linked pull requests by team or project.',
  jira: 'For issues only. A site admin may need to add the hook.',
};

const BITBUCKET_WEB_URL = 'https://bitbucket.org';

/** Azure DevOps Services host. Only dev.azure.com organizations are supported. */
export const AZURE_DEVOPS_URL = 'https://dev.azure.com';

const AZURE_DEVOPS_GUIDE_URL =
  'https://docs.preloop.ai/guide/azure-devops-tracker/';

/** Connection details sent for an Azure DevOps tracker. */
export interface AzureDevOpsConnectionDetails {
  cast_token_owner_vote: boolean;
  organization: string;
  project?: string;
  repository?: string;
}

/**
 * The only Bitbucket Data Center release the adapter is validated against.
 * Other releases are reported by the backend as unsupported or unvalidated;
 * they never fall back to Bitbucket Cloud behaviour.
 */
export const BITBUCKET_DC_VERSION = '10.2';

/**
 * Result of normalising a user-entered Bitbucket Data Center URL.
 * `url` is the canonical `https://host[:port][/context]` origin with no
 * trailing slash; `error` explains why the input was rejected.
 */
export interface BitbucketDcUrlResult {
  url: string | null;
  error: string | null;
}

/**
 * Normalise a Bitbucket Data Center instance URL to its canonical form.
 *
 * This is early client-side feedback only. The backend applies the deployment
 * policy (administrator-approved origins, ports and context paths, DNS and
 * redirect checks); nothing accepted here is treated as approved.
 *
 * Rejected: non-https schemes, userinfo, query strings, fragments and path
 * traversal segments. Trailing slashes are dropped and the host is lowercased
 * so the same instance always serialises to the same string.
 */
export function canonicalizeBitbucketDcUrl(raw: string): BitbucketDcUrlResult {
  const trimmed = (raw ?? '').trim();
  if (!trimmed) {
    return {
      url: null,
      error: 'Enter the Bitbucket Data Center instance URL.',
    };
  }
  // Reject encoded paths and backslashes before the URL parser can normalise
  // them into a different administrator-approved context path.
  if (/[\\%\u0000-\u0020\u007f]/.test(trimmed)) {
    return {
      url: null,
      error:
        'Use an unencoded HTTPS instance URL without spaces or backslashes.',
    };
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return {
      url: null,
      error:
        'Enter a full instance URL such as https://bitbucket.example.com or https://bitbucket.example.com/stash.',
    };
  }
  if (parsed.protocol !== 'https:') {
    return {
      url: null,
      error: 'Bitbucket Data Center instances must use https://.',
    };
  }
  if (parsed.username || parsed.password) {
    return {
      url: null,
      error:
        'Remove credentials from the instance URL; the personal access token is entered separately.',
    };
  }
  if (parsed.search || trimmed.includes('?')) {
    return {
      url: null,
      error: 'The instance URL must not contain a query string.',
    };
  }
  if (parsed.hash || trimmed.includes('#')) {
    return {
      url: null,
      error: 'The instance URL must not contain a fragment.',
    };
  }
  // Compare the raw path so URL's own dot-segment normalisation cannot hide
  // a traversal attempt such as /stash/../admin.
  const rawPath = trimmed.slice(parsed.origin.length);
  const rawSegments = rawPath.split('/').filter((segment) => segment !== '');
  if (rawSegments.some((segment) => segment === '.' || segment === '..')) {
    return {
      url: null,
      error: 'The instance URL must not contain "." or ".." path segments.',
    };
  }
  const segments = parsed.pathname
    .split('/')
    .filter((segment) => segment !== '');
  const contextPath = segments.length ? `/${segments.join('/')}` : '';
  return { url: `${parsed.origin}${contextPath}`, error: null };
}

/** Connection details persisted for a Bitbucket Data Center tracker. */
export type BitbucketDcConnectionDetails = {
  instance_url: string;
  version: string;
  project_key?: string;
  repository_id?: number;
  repository_slug?: string;
  username?: string;
};

type ProjectLoadState = 'loading' | 'loaded' | 'failed';

@customElement('add-tracker-modal')
export class AddTrackerModal extends LitElement {
  @property({ type: Boolean }) focusTitle = false;

  @property({ type: Object })
  tracker: any = null;

  /**
   * Trackers already on this account, when the parent view has them.
   * Used to annotate installations that already back a tracker. Does not
   * hide options or block creating a second tracker on the same installation.
   */
  @property({ type: Array })
  existingTrackers: Tracker[] = [];

  /**
   * @internal
   */
  _api = api;

  /**
   * Full-page navigation to the provider consent URL. Overridable so tests
   * can observe the redirect without leaving the test page.
   * @internal
   */
  _navigate = (url: string): void => {
    window.location.href = url;
  };

  @property({ type: Boolean })
  opened = true;

  @state()
  private step = 1;

  @state()
  private trackerName = '';

  @state()
  private nameSuggested = false;

  @state()
  private trackerType = 'github';

  @state() private selfHosted = false;

  @state()
  private trackerUrl = 'https://api.github.com';

  @state()
  private trackerToken = '';

  @state()
  private trackerUsername = '';

  /** Bitbucket: `api_token` (API or access token) or `oauth_token`. */
  @state()
  private bitbucketAuthType: 'api_token' | 'oauth_token' = 'api_token';

  /** Bitbucket: personal API token or repository access token. */
  @state()
  private bitbucketTokenKind: 'api_token' | 'access_token' = 'api_token';

  @state()
  private bitbucketWorkspace = '';

  @state()
  private bitbucketRepository = '';

  @state()
  private bitbucketEmail = '';

  /** ISO date (YYYY-MM-DD) the token expires on, if known. */
  @state()
  private tokenExpiresAt = '';

  /**
   * Whether the deployment exposes the opt-in `bitbucket_dc` capability
   * (`features.bitbucket_dc` from `/features`). Off by default; the Data
   * Center option is hidden until the backend reports it enabled.
   */
  @state()
  private bitbucketDcEnabled = false;

  /** Set once the /features lookup has settled, so the gate is not applied on a stale default. */
  @state()
  private bitbucketDcFeatureLoaded = false;

  /**
   * Whether a managed Bitbucket Cloud provider is configured
   * (`features.bitbucket_cloud_oauth`). Off by default: the Connect button,
   * connection status and reconnect/disconnect stay hidden, and pasted-token
   * onboarding keeps working unchanged.
   */
  @state()
  private bitbucketCloudOAuthEnabled = false;

  /**
   * Opaque completion handle recovered from the consent callback
   * (`?bitbucket_connect=`). Only the handle is ever seen by the browser; it
   * is exchanged once and never stored.
   */
  @property({ type: String })
  bitbucketConnectHandle: string | null = null;

  /** Reconnect completion: the managed tracker the handle belongs to. */
  @property({ type: String })
  bitbucketReconnectTrackerId: string | null = null;

  /** Sanitized managed-connection status, never tokens. */
  @state()
  private managedStatus: api.BitbucketConnectionStatus | null = null;

  /** Accessible workspaces/repositories for the authorizing actor. */
  @state()
  private managedDiscovery: api.BitbucketDiscovery | null = null;

  @state()
  private managedWorkspace = '';

  @state()
  private managedRepository = '';

  @state()
  private managedRepositoriesState: 'idle' | 'loading' | 'loaded' | 'failed' =
    'idle';

  @state()
  private managedRepositoriesError = '';

  private managedRepositoriesRequest = 0;
  private managedRepositoriesWorkspace = '';

  @state()
  private managedBusy = false;

  /** Tracker created by the managed completion (before any scope is saved). */
  @state()
  private managedTrackerId: string | null = null;

  /**
   * Managed tracker edited while its provider is unavailable: the stored
   * scope rules are shown read-only and left untouched on save, because the
   * project list needed to rebuild them cannot be read.
   */
  @state()
  private managedOfflineEdit = false;

  /**
   * Whether a managed Jira Cloud provider is configured
   * (`features.jira_cloud_oauth`). Off: the Jira form is unchanged.
   */
  @state()
  private jiraCloudOAuthEnabled = false;

  /** Opaque Jira completion handle (`?jira_connect=`), exchanged once. */
  @property({ type: String })
  jiraConnectHandle: string | null = null;

  /** Jira reconnect completion: the managed tracker the handle belongs to. */
  @property({ type: String })
  jiraReconnectTrackerId: string | null = null;

  /** Sanitized managed Jira status (actor, site, expiry), never tokens. */
  @state()
  private jiraStatus: api.JiraConnectionStatus | null = null;

  /** Sites the Jira grant can access, when a choice is needed. */
  @state()
  private jiraSites: api.JiraSite[] = [];

  @state()
  private jiraSiteId = '';

  /** Tracker created by the managed Jira completion. */
  @state()
  private jiraManagedTrackerId: string | null = null;

  /** Bitbucket Data Center: instance URL as typed (canonicalised on submit). */
  @state()
  private bitbucketDcInstanceUrl = '';

  /** Bitbucket Data Center: optional project key for manual discovery. */
  @state()
  private bitbucketDcProjectKey = '';

  /** Bitbucket Data Center: optional immutable numeric repository id. */
  @state()
  private bitbucketDcRepositoryId = '';

  /** Bitbucket Data Center: optional repository slug (may change on rename). */
  @state()
  private bitbucketDcRepositorySlug = '';

  /** Azure DevOps: organization name (dev.azure.com/{organization}). */
  @state()
  private azureDevOpsOrganization = '';

  /** Azure DevOps: optional project name that limits the repositories listed. */
  @state()
  private azureDevOpsProject = '';

  /** Azure DevOps: optional repository name; requires a project. */
  @state()
  private azureDevOpsRepository = '';

  @state()
  private azureDevOpsCastVote = false;

  @state()
  private orgs: any[] = [];

  @state()
  private projects: Record<string, any[]> = {};

  @state()
  private selectedOrgs: Record<string, boolean> = {};

  /**
   * Per-org project listing state. A failed listing is never retried
   * automatically (preloop#1762): only the inline Retry control re-fires it.
   */
  @state()
  private projectLoadState: Record<string, ProjectLoadState> = {};

  @state()
  private projectLoadErrors: Record<string, string> = {};

  @state()
  private selectedProjects: Record<string, Record<string, boolean>> = {};

  @state()
  private areAllProjectsSelected = false;

  @state()
  private includeFutureProjects = true;

  @state()
  private isLoading = false;

  @state()
  private errorMessage = '';

  @state()
  private warningMessages: string[] = [];

  @state()
  private githubAppConfigured = false;

  @state()
  private authMethod: 'api_token' | 'github_app' = 'api_token';

  /**
   * GitHub App installations already registered on this account. Offered as
   * a picker when adding a tracker so an App that is already installed on the
   * target account (GitHub shows its Configure page and never calls our setup
   * callback) can still be bound.
   */
  @state()
  private installations: api.GitHubInstallation[] = [];

  // Properties passed from trackers-view after GitHub OAuth callback
  @property({ type: String })
  githubInstallationId: string | null = null;

  @property({ type: String })
  githubTargetLogin: string | null = null;

  static styles = [
    consoleDialogStyles,
    previewStyles,
    css`
      .guided {
        --width: 37rem;
        --sl-input-height-medium: 32px;
        --sl-input-font-size-medium: var(--console-text-body);
        --header-spacing: var(--sl-spacing-large);
        --body-spacing: var(--sl-spacing-large);
      }
      .guided::part(title) {
        font-size: var(--console-text-card-title);
        font-weight: 600;
        line-height: 1.55;
      }
      .guided::part(header) {
        border-bottom: 1px solid var(--console-hairline);
      }
      .guided::part(footer) {
        border-top: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      .guide {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        gap: var(--sl-spacing-medium);
        font-size: var(--console-text-body);
        line-height: 1.5;
        overflow-wrap: anywhere;
      }
      .guide sl-input,
      .guide sl-select,
      .guide p,
      .guide ul {
        margin: 0;
      }
      .step {
        font-size: var(--console-text-eyebrow);
        text-transform: uppercase;
        letter-spacing: 0.1em;
        color: var(--console-meta-color);
      }
      .guide .rights,
      .guide small {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .guide .rights {
        display: grid;
        gap: var(--sl-spacing-x-small);
      }
      .guide sl-option small {
        white-space: normal;
        color: inherit;
        margin-inline-start: 0;
        line-height: 1.4;
      }
      .guide sl-switch::part(base) {
        display: flex;
        align-items: center;
        min-height: var(--sl-input-height-medium);
      }
      .guide sl-option::part(base) {
        display: grid;
        grid-template-columns: auto auto minmax(0, 1fr);
        min-height: var(--sl-input-height-medium);
      }
      .guide sl-option::part(suffix) {
        grid-column: 3;
        min-width: 0;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .guided {
          --sl-input-height-medium: 44px;
          --sl-input-height-small: 44px;
        }
        .guide summary {
          min-height: 44px;
          line-height: 44px;
        }
        .guide sl-checkbox::part(base),
        .guide a {
          display: flex;
          align-items: center;
          min-height: 44px;
          min-width: 44px;
        }
      }
      @media (max-width: 767px) {
        .guided::part(panel) {
          width: 100vw;
          max-width: none;
          height: 100dvh;
          max-height: none;
          border-radius: 0;
        }
        .guided::part(body) {
          flex: 1;
        }
        .guided::part(base) {
          left: 0;
        }
      }
      .error {
        color: var(--sl-color-danger-700);
      }
      sl-input,
      sl-select {
        margin-bottom: 1rem;
      }
      .select-all {
        margin-bottom: 1rem;
        margin-left: 0.5rem;
      }
      .include-future {
        margin-left: 0.5rem;
        margin-top: 1rem;
      }
      .project-group {
        font-size: var(--sl-font-size-small);
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-600);
        margin: 0.5rem 0 0.25rem 1.5rem;
      }
    `,
  ];

  connectedCallback() {
    super.connectedCallback();
    if (this.guided) {
      this.unsubscribe = currentConsoleSession()?.cache.onDispose(() => {
        this.invalidateDraft();
        this.trackerToken = '';
        this.receipts = [];
        this.projects = {};
        this.selectedProjects = {};
        this.orgs = [];
        this.step = 1;
        this.opened = false;
        this.shadowRoot?.querySelector('sl-dialog')?.hide();
      });
    }
    if (this.guided && !this.tracker) {
      this.includeFutureProjects = false;
      this.trackerName = 'GitHub';
    }
    if (this.tracker) {
      this.trackerName = this.tracker.name;
      this.trackerType = this.tracker.tracker_type;
      this.trackerUrl = this.tracker.url || '';
      if (this.guided && ['github', 'gitlab'].includes(this.trackerType)) {
        const hosted =
          this.trackerType === 'github'
            ? ['https://github.com', 'https://api.github.com']
            : ['https://gitlab.com'];
        this.selfHosted = !hosted.includes(this.trackerUrl.replace(/\/+$/, ''));
        if (this.selfHosted && !this.validHost()) this.trackerUrl = '';
      }
      this.trackerToken = 'unchanged';
      this.trackerUsername = this.tracker.connection_details?.username;
      if (this.tracker.tracker_type === 'bitbucket') {
        const details = this.tracker.connection_details ?? {};
        this.bitbucketAuthType =
          this.tracker.auth_type === 'oauth_token'
            ? 'oauth_token'
            : 'api_token';
        this.bitbucketTokenKind =
          details.token_kind === 'access_token' ? 'access_token' : 'api_token';
        this.bitbucketWorkspace = details.workspace ?? '';
        this.bitbucketRepository = details.repository ?? '';
        this.bitbucketEmail = details.email ?? '';
        // A managed grant reports its real expiry through the provider
        // status; the manual date never applies to it.
        this.tokenExpiresAt = this.isManagedTracker(this.tracker)
          ? ''
          : (details.token_expires_at ?? '');
        if (this.isManagedTracker(this.tracker)) {
          this.managedTrackerId = this.tracker.id;
          this.managedWorkspace = details.workspace ?? '';
          this.managedRepository = details.repository ?? '';
        }
      }
      if (this.tracker.tracker_type === 'bitbucket_dc') {
        // instance_url is the canonical origin plus context path; it is the
        // identity the stored PAT is bound to, so prefer it over `url`.
        const details = this.tracker.connection_details ?? {};
        this.bitbucketDcInstanceUrl =
          details.instance_url ?? this.tracker.url ?? '';
        this.trackerUrl = this.bitbucketDcInstanceUrl;
        this.bitbucketDcProjectKey = details.project_key ?? '';
        this.bitbucketDcRepositoryId =
          details.repository_id === undefined || details.repository_id === null
            ? ''
            : String(details.repository_id);
        this.bitbucketDcRepositorySlug = details.repository_slug ?? '';
      }
      if (this.tracker.tracker_type === 'azure_devops') {
        const details = this.tracker.connection_details ?? {};
        this.trackerUrl = AZURE_DEVOPS_URL;
        this.azureDevOpsOrganization = details.organization ?? '';
        this.azureDevOpsProject = details.project ?? '';
        this.azureDevOpsRepository = details.repository ?? '';
        this.azureDevOpsCastVote = details.cast_token_owner_vote ?? true;
      }
      this.authMethod = this.isOAuthAuthType(this.tracker.auth_type)
        ? 'github_app'
        : 'api_token';
      // An existing App tracker keeps its installation binding; the backend
      // resolves it from the tracker id, so no installation id is needed here
      // (oauth_installation_id is our internal UUID, not GitHub's id).
      if (this.authMethod === 'github_app') {
        this.githubTargetLogin =
          this.tracker.github_installation_target_login ?? null;
      }
      this.selectedOrgs = this.tracker.scope_rules
        .filter(
          (x: any) => x.rule_type == 'INCLUDE' && x.scope_type == 'ORGANIZATION'
        )
        .reduce((acc: any, x: any) => {
          acc[x.identifier] = true;
          return acc;
        }, {});
      this.selectedProjects = {};
      this.includeFutureProjects = !this.tracker.scope_rules.filter(
        (x: any) => x.rule_type == 'INCLUDE' && x.scope_type == 'PROJECT'
      ).length;
      // Token is not pre-filled for security reasons
      if (this.tracker) {
        this.trackerToken = 'unchanged';
      }
    }
    // Check if GitHub App OAuth is available
    this.checkGitHubAppAvailability();
    // Check whether this deployment opted in to Bitbucket Data Center and
    // whether a managed Bitbucket Cloud provider is configured
    this.checkBitbucketDcAvailability();

    // Returning from Bitbucket consent: the modal opens straight into the
    // managed completion for a new tracker, or finishes a reconnect.
    if (this.bitbucketConnectHandle && !this.tracker) {
      this.trackerType = 'bitbucket';
      this.trackerUrl = BITBUCKET_WEB_URL;
      this.step = 1;
    }

    // Returning from Atlassian consent: finish the managed Jira connection.
    if (this.jiraConnectHandle && !this.tracker) {
      this.trackerType = 'jira';
      this.step = 1;
    }

    // If we have a GitHub installation ID from OAuth callback (not editing), set up for GitHub App flow
    // Only apply these defaults for new trackers, not when editing existing ones
    if (this.githubInstallationId && !this.tracker) {
      this.trackerType = 'github';
      this.authMethod = 'github_app';
      this.trackerUrl = 'https://github.com';
      if (this.githubTargetLogin) {
        this.trackerName = `GitHub - ${this.githubTargetLogin}`;
      }
      // Skip auth method selection, go directly to step 1
      this.step = 1;
    }
  }

  private isOAuthAuthType(authType: string | undefined | null): boolean {
    return authType === 'github_app' || authType === 'oauth_app';
  }

  private get isEditingAppTracker(): boolean {
    return !!this.tracker && this.authMethod === 'github_app';
  }

  private get isBitbucketDc(): boolean {
    return this.trackerType === 'bitbucket_dc';
  }

  private get isAzureDevOps(): boolean {
    return this.trackerType === 'azure_devops';
  }

  /**
   * An existing Data Center tracker is being edited on a deployment that has
   * the capability switched off. The form keeps its real type (never a silent
   * Cloud fallback) and blocks submission until an administrator enables it.
   */
  private get isBitbucketDcEditBlocked(): boolean {
    return (
      !!this.tracker &&
      this.tracker.tracker_type === 'bitbucket_dc' &&
      this.bitbucketDcFeatureLoaded &&
      !this.bitbucketDcEnabled
    );
  }

  async checkBitbucketDcAvailability() {
    try {
      const response = await this._api.getFeatures();
      this.bitbucketDcEnabled = response.features?.['bitbucket_dc'] === true;
      this.bitbucketCloudOAuthEnabled =
        response.features?.[api.BITBUCKET_CLOUD_OAUTH_FEATURE] === true;
      this.jiraCloudOAuthEnabled =
        response.features?.[api.JIRA_CLOUD_OAUTH_FEATURE] === true;
    } catch (error) {
      console.error(
        'Failed to check Bitbucket Data Center availability:',
        error
      );
      this.bitbucketDcEnabled = false;
      this.bitbucketCloudOAuthEnabled = false;
      this.jiraCloudOAuthEnabled = false;
    } finally {
      this.bitbucketDcFeatureLoaded = true;
    }
  }

  private isManagedTracker(tracker: Tracker | null | undefined): boolean {
    return !!tracker && tracker.auth_type === 'managed_oauth';
  }

  /** The tracker on screen authenticates through a managed Bitbucket grant. */
  private get isManagedBitbucket(): boolean {
    return (
      this.trackerType === 'bitbucket' &&
      (this.isManagedTracker(this.tracker) || !!this.managedTrackerId)
    );
  }

  /** Start browser consent. Only an opaque handle comes back to the console. */
  async startBitbucketConnect() {
    this.isLoading = true;
    this.managedBusy = true;
    this.errorMessage = '';
    try {
      const start = await this._api.startBitbucketConnect('/console/trackers');
      if (this.guided && (!this.opened || !this.isConnected)) return;
      sessionStorage.setItem(
        'bitbucket_connect_tracker_name',
        this.trackerName.trim()
      );
      if (this.guided) this.dispatchEvent(new CustomEvent('tracker-consent'));
      this._navigate(start.authorization_url);
    } catch (error: any) {
      this.errorMessage =
        error?.message || 'Failed to start the Bitbucket connection';
    } finally {
      this.isLoading = false;
      this.managedBusy = false;
    }
  }

  /**
   * Exchange the callback handle once. A new connection creates the tracker
   * server-side and then lists the actor's workspaces; a reconnect replaces
   * the grant of the existing tracker.
   */
  async completeBitbucketConnect() {
    const handle = this.bitbucketConnectHandle;
    if (!handle) {
      return;
    }
    this.bitbucketConnectHandle = null;
    this.isLoading = true;
    this.managedBusy = true;
    this.errorMessage = '';
    try {
      const rememberedName =
        sessionStorage.getItem('bitbucket_connect_tracker_name') ?? '';
      sessionStorage.removeItem('bitbucket_connect_tracker_name');
      if (this.bitbucketReconnectTrackerId) {
        this.managedStatus = await this._api.completeBitbucketReconnect(
          this.bitbucketReconnectTrackerId,
          handle
        );
        if (this.guided && (!this.opened || !this.isConnected)) return;
        this.managedTrackerId = this.managedStatus.tracker_id;
        this.dispatchEvent(
          new CustomEvent('tracker-updated', {
            detail: { tracker: { id: this.managedTrackerId } },
          })
        );
        if (this.guided) {
          this.connectedId = this.managedStatus.tracker_id;
          this.step = 4;
          await this.verifyTargets();
          return;
        }
        this.closeModal(true);
        return;
      }
      const name = this.trackerName.trim() || rememberedName;
      this.managedStatus = await this._api.completeBitbucketConnect({
        handle,
        ...(name ? { name } : {}),
      });
      this.managedTrackerId = this.managedStatus.tracker_id;
      this.trackerName = this.managedStatus.name;
      this.managedWorkspace = this.managedStatus.workspace ?? '';
      this.managedRepository = this.managedStatus.repository ?? '';
      this.managedDiscovery = await this._api.getBitbucketDiscovery(
        this.managedTrackerId
      );
      if (
        !this.managedWorkspace &&
        this.managedDiscovery.workspaces.length === 1
      ) {
        this.managedWorkspace = this.managedDiscovery.workspaces[0].slug;
      }
      if (this.managedWorkspace) {
        await this.loadManagedRepositories(this.managedWorkspace);
      }
    } catch (error: any) {
      this.errorMessage =
        error?.message || 'Failed to complete the Bitbucket connection';
    } finally {
      this.isLoading = false;
      this.managedBusy = false;
    }
  }

  private async loadManagedRepositories(workspace: string) {
    if (
      this.managedRepositoriesState === 'loading' &&
      this.managedRepositoriesWorkspace === workspace
    ) {
      return;
    }
    this.managedRepositoriesWorkspace = workspace;
    // Invalidate in-flight results before clearing the previous workspace's options.
    const request = ++this.managedRepositoriesRequest;
    this.managedRepositoriesError = '';
    this.managedRepositoriesState = 'idle';
    if (this.managedDiscovery) {
      this.managedDiscovery = { ...this.managedDiscovery, repositories: null };
    }
    if (!this.managedTrackerId || !workspace) {
      return;
    }
    this.managedRepositoriesState = 'loading';
    try {
      const discovery = await this._api.getBitbucketDiscovery(
        this.managedTrackerId,
        workspace
      );
      if (request !== this.managedRepositoriesRequest) {
        return;
      }
      this.managedDiscovery = discovery;
      this.managedRepositoriesState = 'loaded';
    } catch (error: any) {
      if (request !== this.managedRepositoriesRequest) {
        return;
      }
      this.managedRepositoriesError =
        error?.message || 'Failed to list accessible Bitbucket repositories';
      this.managedRepositoriesState = 'failed';
    }
  }

  /** Bind the selected workspace/repository, then reuse the scope preview. */
  private async bindManagedSelectionAndPreview(): Promise<boolean> {
    if (!this.managedTrackerId) {
      return false;
    }
    const workspace = this.managedWorkspace.trim();
    if (!workspace) {
      this.errorMessage = 'Select the Bitbucket workspace Preloop may act on.';
      return false;
    }
    if (!this.guided || this.pendingBinding) {
      this.managedStatus = await this._api.bindBitbucketRepository(
        this.managedTrackerId,
        {
          workspace,
          ...(this.managedRepository.trim()
            ? { repository: this.managedRepository.trim() }
            : {}),
        }
      );
    }
    this.bitbucketWorkspace = workspace;
    this.bitbucketRepository = this.managedRepository.trim();
    const response = await this._api.validateTrackerToken(
      'bitbucket',
      'unchanged',
      BITBUCKET_WEB_URL,
      undefined,
      this.managedTrackerId,
      { connectionDetails: this.bitbucketConnectionDetails() }
    );
    if (!response.success) {
      this.errorMessage = this.guided
        ? 'Check this host and sign-in.'
        : response.message.split('\n')[0];
      return false;
    }
    this.orgs = response.orgs;
    if (!this.guided || !this.tracker) {
      this.selectedOrgs = {};
      for (const org of this.orgs) this.selectedOrgs[org.id] = true;
    }
    this.step = 2;
    return true;
  }

  /**
   * Scope step from the tracker's stored INCLUDE organization rules, for a
   * managed tracker whose provider is not configured here. The tree is shown
   * for orientation only: without the provider the repositories cannot be
   * listed, so the stored scope rules (including project exclusions) are not
   * rebuilt and handleSave leaves them untouched.
   */
  private seedScopeFromExistingRules() {
    const rules = this.tracker?.scope_rules ?? [];
    const included: string[] = rules
      .filter(
        (rule: any) =>
          rule.rule_type === 'INCLUDE' && rule.scope_type === 'ORGANIZATION'
      )
      .map((rule: any) => String(rule.identifier));
    const workspace = (this.managedWorkspace || this.bitbucketWorkspace).trim();
    const ids: string[] =
      included.length > 0 ? included : workspace ? [workspace] : [];
    if (ids.length === 0) {
      this.errorMessage =
        'This managed tracker has no workspace to scope; enable the managed provider to select one.';
      return;
    }
    this.orgs = ids.map((id) => ({ id, name: id }));
    this.projects = {};
    this.projectLoadState = {};
    this.projectLoadErrors = {};
    this.selectedOrgs = {};
    for (const id of ids) {
      this.selectedOrgs[id] = true;
    }
    this.includeFutureProjects = true;
    this.managedOfflineEdit = true;
    this.step = 2;
  }

  async startBitbucketReconnect() {
    if (!this.managedTrackerId) {
      return;
    }
    this.managedBusy = true;
    this.errorMessage = '';
    try {
      const start = await this._api.startBitbucketReconnect(
        this.managedTrackerId,
        '/console/trackers'
      );
      if (this.guided && (!this.opened || !this.isConnected)) return;
      if (this.guided) this.dispatchEvent(new CustomEvent('tracker-consent'));
      this._navigate(start.authorization_url);
    } catch (error: any) {
      this.errorMessage =
        error?.message || 'Failed to start the Bitbucket reconnect';
    } finally {
      this.managedBusy = false;
    }
  }

  async disconnectBitbucket() {
    if (!this.managedTrackerId) {
      return;
    }
    this.managedBusy = true;
    this.errorMessage = '';
    try {
      await this._api.disconnectBitbucket(this.managedTrackerId);
      this.managedStatus = await this._api.getBitbucketConnectionStatus(
        this.managedTrackerId
      );
      this.dispatchEvent(
        new CustomEvent('tracker-updated', {
          detail: { tracker: { id: this.managedTrackerId } },
        })
      );
    } catch (error: any) {
      this.errorMessage =
        error?.message || 'Failed to disconnect the Bitbucket connection';
    } finally {
      this.managedBusy = false;
    }
  }

  private async loadManagedStatus() {
    if (!this.managedTrackerId || !this.bitbucketCloudOAuthEnabled) {
      return;
    }
    try {
      this.managedStatus = await this._api.getBitbucketConnectionStatus(
        this.managedTrackerId
      );
      if (this.managedWorkspace) {
        await this.loadManagedRepositories(this.managedWorkspace);
      } else {
        this.managedDiscovery = await this._api.getBitbucketDiscovery(
          this.managedTrackerId
        );
      }
    } catch (error) {
      console.error('Failed to read the Bitbucket connection status:', error);
    }
  }

  /** The tracker on screen authenticates through a managed Jira grant. */
  private get isManagedJira(): boolean {
    return (
      this.trackerType === 'jira' &&
      ((this.isManagedTracker(this.tracker) &&
        this.tracker?.tracker_type === 'jira') ||
        !!this.jiraManagedTrackerId)
    );
  }

  /** Connect Jira leads the form for a new Jira tracker when configured. */
  private get offersJiraConnect(): boolean {
    return (
      this.trackerType === 'jira' &&
      (this.isManagedJira ||
        !!this.jiraConnectHandle ||
        (this.jiraCloudOAuthEnabled && !this.tracker))
    );
  }

  async startJiraConnect() {
    this.managedBusy = true;
    this.errorMessage = '';
    try {
      const start = await this._api.startJiraConnect('/console/trackers');
      if (this.guided && (!this.opened || !this.isConnected)) return;
      sessionStorage.setItem(
        'jira_connect_tracker_name',
        this.trackerName.trim()
      );
      if (this.guided) this.dispatchEvent(new CustomEvent('tracker-consent'));
      this._navigate(start.authorization_url);
    } catch (error: any) {
      this.errorMessage =
        error?.message || 'Failed to start the Jira connection';
    } finally {
      this.managedBusy = false;
    }
  }

  /**
   * Exchange the callback handle once. A new connection creates the tracker
   * server-side; when the grant sees several Jira sites the user picks one
   * before the tracker becomes active (`site_required`).
   */
  async completeJiraConnect() {
    const handle = this.jiraConnectHandle;
    if (!handle) {
      return;
    }
    this.jiraConnectHandle = null;
    this.isLoading = true;
    this.managedBusy = true;
    this.errorMessage = '';
    try {
      const rememberedName =
        sessionStorage.getItem('jira_connect_tracker_name') ?? '';
      sessionStorage.removeItem('jira_connect_tracker_name');
      if (this.jiraReconnectTrackerId) {
        this.jiraStatus = await this._api.completeJiraReconnect(
          this.jiraReconnectTrackerId,
          handle
        );
        if (this.guided && (!this.opened || !this.isConnected)) return;
        this.dispatchEvent(
          new CustomEvent('tracker-updated', {
            detail: { tracker: { id: this.jiraStatus.tracker_id } },
          })
        );
        if (this.guided) {
          this.connectedId = this.jiraStatus.tracker_id;
          this.step = 4;
          await this.verifyTargets();
          return;
        }
        this.closeModal(true);
        return;
      }
      const name = this.trackerName.trim() || rememberedName;
      this.jiraStatus = await this._api.completeJiraConnect({
        handle,
        ...(name ? { name } : {}),
      });
      this.applyJiraStatus(this.jiraStatus);
      this.trackerName = this.jiraStatus.name;
      if (this.jiraStatus.state === 'site_required') {
        await this.loadJiraSites();
      }
    } catch (error: any) {
      this.errorMessage =
        error?.message || 'Failed to complete the Jira connection';
    } finally {
      this.isLoading = false;
      this.managedBusy = false;
    }
  }

  private applyJiraStatus(status: api.JiraConnectionStatus) {
    this.jiraManagedTrackerId = status.tracker_id;
    this.jiraSiteId = status.cloud_id ?? this.jiraSiteId;
    if (status.site_url) {
      this.trackerUrl = status.site_url;
    }
  }

  private async loadJiraSites() {
    if (!this.jiraManagedTrackerId) {
      return;
    }
    try {
      const response = await this._api.getJiraSites(this.jiraManagedTrackerId);
      this.jiraSites = response.sites ?? [];
      if (!this.jiraSiteId && this.jiraSites.length === 1) {
        this.jiraSiteId = this.jiraSites[0].id;
      }
    } catch (error: any) {
      this.errorMessage = error?.message || 'Failed to list the Jira sites';
    }
  }

  private async loadJiraStatus() {
    if (!this.jiraManagedTrackerId || !this.jiraCloudOAuthEnabled) {
      return;
    }
    try {
      this.jiraStatus = await this._api.getJiraConnectionStatus(
        this.jiraManagedTrackerId
      );
      this.applyJiraStatus(this.jiraStatus);
      if (this.jiraStatus.state === 'site_required') {
        await this.loadJiraSites();
      }
    } catch (error) {
      console.error('Failed to read the Jira connection status:', error);
    }
  }

  /** Bind the chosen site if needed, then reuse the scope preview. */
  private async bindJiraSiteAndPreview(): Promise<boolean> {
    const trackerId = this.jiraManagedTrackerId;
    if (!trackerId) {
      return false;
    }
    if (
      this.jiraStatus?.state === 'site_required' ||
      (this.jiraSiteId && this.jiraSiteId !== this.jiraStatus?.cloud_id)
    ) {
      if (!this.jiraSiteId) {
        this.errorMessage = 'Select the Jira site Preloop may act on.';
        return false;
      }
      this.jiraStatus = await this._api.bindJiraSite(
        trackerId,
        this.jiraSiteId
      );
      this.applyJiraStatus(this.jiraStatus);
    }
    const response = await this._api.validateTrackerToken(
      'jira',
      'unchanged',
      this.trackerUrl,
      undefined,
      trackerId
    );
    if (!response.success) {
      this.errorMessage = this.guided
        ? 'Check this host and sign-in.'
        : response.message.split('\n')[0];
      return false;
    }
    this.orgs = response.orgs;
    if (!this.guided || !this.tracker) {
      this.selectedOrgs = {};
      for (const org of this.orgs) this.selectedOrgs[org.id] = true;
    }
    this.step = 2;
    return true;
  }

  async startJiraReconnect() {
    if (!this.jiraManagedTrackerId) {
      return;
    }
    this.managedBusy = true;
    this.errorMessage = '';
    try {
      const start = await this._api.startJiraReconnect(
        this.jiraManagedTrackerId,
        '/console/trackers'
      );
      if (this.guided && (!this.opened || !this.isConnected)) return;
      if (this.guided) this.dispatchEvent(new CustomEvent('tracker-consent'));
      this._navigate(start.authorization_url);
    } catch (error: any) {
      this.errorMessage =
        error?.message || 'Failed to start the Jira reconnect';
    } finally {
      this.managedBusy = false;
    }
  }

  async disconnectJira() {
    if (!this.jiraManagedTrackerId) {
      return;
    }
    this.managedBusy = true;
    this.errorMessage = '';
    try {
      await this._api.disconnectJira(this.jiraManagedTrackerId);
      this.jiraStatus = await this._api.getJiraConnectionStatus(
        this.jiraManagedTrackerId
      );
      this.dispatchEvent(
        new CustomEvent('tracker-updated', {
          detail: { tracker: { id: this.jiraManagedTrackerId } },
        })
      );
    } catch (error: any) {
      this.errorMessage =
        error?.message || 'Failed to disconnect the Jira connection';
    } finally {
      this.managedBusy = false;
    }
  }

  async checkGitHubAppAvailability() {
    try {
      const authMethods = await this._api.getTrackerAuthMethods();
      this.githubAppConfigured = authMethods.github_app_configured;
      // Don't auto-show auth selection on load - user should see the tracker form first
      // Auth selection is triggered when user clicks "Next" with GitHub selected
    } catch (error) {
      console.error('Failed to check GitHub App availability:', error);
      this.githubAppConfigured = false;
    }
    if (this.githubAppConfigured && !this.tracker) {
      await this.loadExistingInstallations();
    }
  }

  private async loadExistingInstallations() {
    try {
      this.installations = await this._api.getGitHubInstallations();
    } catch (error) {
      console.error('Failed to load GitHub App installations:', error);
      this.installations = [];
    }
  }

  private selectExistingInstallation(installationId: string) {
    const installation = this.installations.find(
      (inst) => String(inst.installation_id) === installationId
    );
    if (!installation) {
      return;
    }
    this.errorMessage = '';
    this.trackerType = 'github';
    this.trackerUrl = 'https://github.com';
    this.authMethod = 'github_app';
    this.githubInstallationId = String(installation.installation_id);
    this.githubTargetLogin = installation.target_login;
    if (!this.trackerName) {
      this.trackerName = `GitHub - ${installation.target_login}`;
    }
  }

  private installationAlreadyTracking(
    installation: api.GitHubInstallation
  ): boolean {
    return this.existingTrackers.some(
      (tracker) => tracker.oauth_installation_id === installation.id
    );
  }

  private installationLabel(installation: api.GitHubInstallation): string {
    const label =
      `${installation.target_login} (${installation.target_type})` +
      (this.guided ? ` · ${installation.installation_id}` : '');
    if (this.installationAlreadyTracking(installation)) {
      return `${label} (already tracking)`;
    }
    return label;
  }
  updated(changed: PropertyValues) {
    super.updated?.(changed);
    if (this.guided && this.opened && this.isConnected && changed.has('step')) {
      document.title = pageTitle(
        this.tracker ? 'Reconnect tracker' : 'Connect a tracker'
      );
      if (changed.get('step') !== undefined) {
        this.renderRoot.querySelector<HTMLElement>('.step')?.focus();
      }
    }
    if (
      changed.has('orgs') ||
      changed.has('step') ||
      changed.has('selectedOrgs')
    ) {
      this.loadSelectedOrgProjects();
    }
  }

  /**
   * Start the initial listing for selected orgs once. Guarded by the per-org
   * load state so re-renders never re-fire a listing.
   */
  private loadSelectedOrgProjects() {
    // Offline managed edit never renders the tree and makes no provider calls.
    if (
      this.step !== 2 ||
      (this.authMethod === 'github_app' && !this.guided) ||
      this.managedOfflineEdit
    ) {
      return;
    }
    for (const org of this.orgs) {
      if (
        this.selectedOrgs[org.id] &&
        !this.projects[org.id] &&
        !this.projectLoadState[org.id]
      ) {
        void this.loadProjects(org.id);
      }
    }
  }

  firstUpdated() {
    // Reset state when modal is shown
    this.warningMessages = [];
    this.errorMessage = '';
    this.shadowRoot?.querySelector('sl-dialog')?.show();

    // Auto-trigger tracker creation when coming from GitHub App OAuth callback
    if (this.githubInstallationId && !this.tracker) {
      // Small delay to let the dialog render, then auto-save
      setTimeout(() => {
        if (this.isConnected) void this.testConnection();
      }, 200);
    } else if (this.bitbucketConnectHandle) {
      void this.completeBitbucketConnect();
    } else if (this.jiraConnectHandle) {
      void this.completeJiraConnect();
    } else if (
      this.isManagedTracker(this.tracker) &&
      this.tracker?.tracker_type === 'jira'
    ) {
      this.jiraManagedTrackerId = this.tracker.id;
      void this.checkBitbucketDcAvailability().then(() =>
        this.loadJiraStatus()
      );
    } else if (this.isManagedTracker(this.tracker)) {
      void this.checkBitbucketDcAvailability().then(() =>
        this.loadManagedStatus()
      );
    } else if (!this.focusTitle) {
      setTimeout(() => {
        // A guarded route can mount the dialog before Find hands over focus.
        if (this.focusTitle || !this.isConnected) return;
        const input = this.shadowRoot?.querySelector<SlInput>('sl-input');
        input?.focus();
      }, 100);
    }
  }
  private linearSecret = '';
  @property({ type: Boolean }) guided = false;
  @property() requestedProject = '';
  @state() private repositoryFilter = '';
  @state() private displayLimit = 50;
  @state() private connectedId = '';
  @state() private receipts: WorkItem[] = [];
  @state() private draft?: TrackerPreview;
  @state() private reconnecting = false;
  @state() private binding = '';

  // A managed provider needs an explicit site or workspace binding before
  // it can list projects. Keep that write distinct from the read-only check.
  private get pendingBinding(): string {
    if (
      this.isManagedJira &&
      this.jiraCloudOAuthEnabled &&
      this.jiraSiteId &&
      this.jiraSiteId !== this.jiraStatus?.cloud_id
    ) {
      return this.jiraSiteId;
    }
    if (
      this.isManagedBitbucket &&
      this.bitbucketCloudOAuthEnabled &&
      this.managedWorkspace.trim()
    ) {
      const current = this.managedStatus ?? this.tracker?.connection_details;
      if (
        current?.workspace !== this.managedWorkspace.trim() ||
        (current?.repository || '') !== this.managedRepository.trim()
      ) {
        return (
          this.managedWorkspace.trim() +
          ' / ' +
          (this.managedRepository.trim() || 'All repositories')
        );
      }
    }
    return '';
  }

  private get storedScope(): boolean {
    return this.managedOfflineEdit || this.reconnecting || !!this.binding;
  }
  @state() private incomplete = true;
  @state() private returnedProject = '';
  @state() private reviewPage = 0;
  private preferredIdentifier = '';
  private check?: AbortController;
  private unsubscribe?: () => void;

  disconnectedCallback(): void {
    this.unsubscribe?.();
    this.invalidateDraft();
    if (this.guided) this.trackerToken = '';
    super.disconnectedCallback();
  }

  private invalidateDraft(): void {
    this.check?.abort();
    this.draft = undefined;
    this.reconnecting = false;
    this.binding = '';
    this.reviewPage = 0;
    this.preferredIdentifier = '';
  }

  private buildRules(): {
    rule_type: string;
    scope_type: string;
    identifier: string;
  }[] {
    const scopeRules = [];
    for (const org of this.orgs) {
      if (
        this.guided &&
        !Object.values(this.selectedProjects[org.id] ?? {}).some(Boolean)
      )
        continue;
      if (this.selectedOrgs[org.id]) {
        scopeRules.push({
          rule_type: 'INCLUDE',
          scope_type: 'ORGANIZATION',
          identifier: String(org.id),
        });
        if (this.includeFutureProjects) {
          for (const proj of this.projects[org.id] || []) {
            const projectIdentifier = this.projectScopeIdentifier(proj);
            if (!this.selectedProjects[org.id]?.[proj.id]) {
              scopeRules.push({
                rule_type: 'EXCLUDE',
                scope_type: 'PROJECT',
                identifier: projectIdentifier,
              });
            }
          }
        } else {
          const byId = new Map(
            (this.projects[org.id] ?? []).map((p) => [p.id, p])
          );
          for (const [projectId, selected] of Object.entries(
            this.selectedProjects[org.id] || {}
          )) {
            if (!selected) {
              continue;
            }
            const project = byId.get(projectId);
            scopeRules.push({
              rule_type: 'INCLUDE',
              scope_type: 'PROJECT',
              identifier: project
                ? this.projectScopeIdentifier(project)
                : String(projectId),
            });
          }
        }
      }
    }
    if (this.guided && this.includeFutureProjects && this.tracker) {
      // Keep exclusions that the new sign-in cannot see. Dropping them
      // would grant access automatically on a later provider change.
      const discovered = new Set<string>();
      for (const project of Object.values(this.projects).flat()) {
        discovered.add(this.projectScopeIdentifier(project));
        if (this.trackerType === 'jira' && project.key !== undefined)
          discovered.add(String(project.key));
      }
      for (const rule of this.tracker.scope_rules ?? []) {
        if (
          rule.scope_type === 'PROJECT' &&
          rule.rule_type === 'EXCLUDE' &&
          !discovered.has(String(rule.identifier))
        ) {
          scopeRules.push({
            scope_type: 'PROJECT',
            rule_type: 'EXCLUDE',
            identifier: rule.identifier,
          });
        }
      }
    }
    return scopeRules;
  }

  private get discovered() {
    return this.orgs.flatMap((org) =>
      (this.projects[org.id] ?? []).map((p) => ({
        organization: String(org.id),
        identifier: this.projectScopeIdentifier(p),
        slug: p.key as string | undefined,
        selected: !!(
          this.selectedOrgs[org.id] && this.selectedProjects[org.id]?.[p.id]
        ),
        label: `${projectPath(org.name, p.group)} / ${p.name}`,
        readable: p.readable !== false,
        hook: p.can_register_hook as boolean | null | undefined,
        post: p.can_post_review as boolean | null | undefined,
      }))
    );
  }

  private get selection() {
    return this.discovered.filter((p) => p.selected);
  }

  private get examples() {
    const all = this.discovered;
    const preferred = all.find(
      (p) =>
        p.identifier === (this.preferredIdentifier || this.requestedProject)
    );
    const selected = preferred?.selected
      ? preferred
      : all.find((p) => p.selected);
    const excluded =
      preferred && !preferred.selected
        ? preferred
        : all.find((p) => !p.selected);
    return selected ? (excluded ? [selected, excluded] : [selected]) : [];
  }

  private async scopedProjects(org: string): Promise<any[]> {
    if (this.authMethod === 'github_app' && !this.tracker) {
      return workRequest(
        '/work/installations/' +
          encodeURIComponent(this.githubInstallationId ?? '') +
          '/projects'
      );
    }
    return this._api.listProjectsForOrg(
      this.trackerType,
      this.trackerToken,
      org,
      this.trackerUrl,
      this.trackerUsername,
      this.tracker?.id ??
        this.managedTrackerId ??
        this.jiraManagedTrackerId ??
        undefined,
      this.connectionOptions()
    );
  }

  private async revalidateSelection(signal: AbortSignal): Promise<boolean> {
    if (this.storedScope) return true;
    if (!this.selection.length) {
      this.errorMessage = 'Select an accessible repository.';
      return false;
    }
    const selected = this.orgs.filter(
      (org) =>
        this.selectedOrgs[org.id] &&
        Object.values(this.selectedProjects[org.id] ?? {}).some(Boolean)
    );
    for (const org of selected) {
      if (signal.aborted) return false;
      const current = await this.scopedProjects(org.id);
      if (signal.aborted) return false;
      const latest = new Map(
        current.map((p) => [this.projectScopeIdentifier(p), p])
      );
      const previous = this.projects[org.id] ?? [];
      if (
        !current.length ||
        !previous.length ||
        previous.some((p) => {
          if (!this.selectedProjects[org.id]?.[p.id])
            return (
              this.includeFutureProjects &&
              !latest.has(this.projectScopeIdentifier(p))
            );
          const fresh = latest.get(this.projectScopeIdentifier(p));
          return (
            !fresh ||
            fresh.readable === false ||
            fresh.name !== p.name ||
            fresh.key !== p.key ||
            fresh.group !== p.group ||
            fresh.can_register_hook !== p.can_register_hook ||
            fresh.can_post_review !== p.can_post_review
          );
        }) ||
        (this.includeFutureProjects && previous.length !== current.length)
      ) {
        this.errorMessage =
          'Repository access changed. Check this sign-in and select the scope again.';
        this.step = 1;
        this.projects = {};
        this.projectLoadState = {};
        this.selectedProjects = {};
        this.selectedOrgs = {};
        this.draft = undefined;
        return false;
      }
    }
    return true;
  }

  private async readScope(signal: AbortSignal): Promise<TrackerPreview> {
    const stored = this.storedScope;
    // Review setup can pass a local project UUID. Resolve only that visible
    // project for the sample, keeping the callback and saved rules intact.
    if (
      !stored &&
      this.tracker &&
      this.requestedProject &&
      !this.discovered.some((p) => p.identifier === this.requestedProject)
    ) {
      const page = await workRequest<{ items: WorkItem[] }>(
        '/work/trackers?projects=true&limit=1&tracker_id=' +
          encodeURIComponent(this.tracker.id) +
          '&preferred=' +
          encodeURIComponent(this.requestedProject),
        signal
      );
      if (signal.aborted) throw Error('Cancelled');
      this.preferredIdentifier =
        page.items.find((p) => p.id === this.requestedProject)?.identifier ??
        '';
    }
    const examples = stored ? [] : this.examples;
    const result = await workRequest<TrackerPreview>(
      '/work/trackers/preview',
      signal,
      {
        provider: this.trackerType,
        tracker_id:
          this.tracker?.id ??
          this.managedTrackerId ??
          this.jiraManagedTrackerId,
        preferred: this.requestedProject,
        rules: stored ? null : this.buildRules(),
        samples: examples.map(({ organization, identifier, slug }) => ({
          organization,
          identifier,
          slug,
        })),
      }
    );
    const managed = this.isManagedJira || this.isManagedBitbucket;
    if (managed && !stored && result.authorization !== 'connected')
      throw Error('Sign-in unavailable');
    if (
      (this.reconnecting || this.binding) &&
      result.authorization === 'unavailable'
    )
      throw Error('Sign-in unavailable');
    if (
      !result.revision ||
      (!stored &&
        (result.samples.length !== examples.length ||
          result.samples.some(
            (row, i) => row.proposed !== examples[i].selected
          )))
    ) {
      throw Error('Scope unavailable');
    }
    return result;
  }

  private async previewScope(
    action: 'scope' | 'reconnect' | 'bind' = 'scope'
  ): Promise<void> {
    if (this.isLoading || !this.opened || !this.isConnected) return;
    this.invalidateDraft();
    this.reconnecting = action === 'reconnect';
    this.binding = action === 'bind' ? this.pendingBinding : '';
    const check = (this.check = new AbortController());
    this.isLoading = true;
    this.errorMessage = '';
    try {
      if (
        !this.storedScope &&
        (!this.selection.length || this.selection.some((p) => !p.readable))
      ) {
        this.errorMessage = 'Select an accessible repository.';
        return;
      }
      const result = await this.readScope(check.signal);
      if (check.signal.aborted) return;
      this.draft = result;
      this.step = 3;
    } catch {
      if (!check.signal.aborted) {
        this.errorMessage =
          'We could not verify this connection. Retry the scope check.';
        this.reconnecting = false;
        this.binding = '';
      }
    } finally {
      if (!check.signal.aborted) this.isLoading = false;
    }
  }

  private async confirmScope(): Promise<boolean> {
    const check = this.check;
    if (!check || !this.draft || check.signal.aborted || this.step !== 3)
      return false;
    try {
      if (!(await this.revalidateSelection(check.signal))) return false;
      const fresh = await this.readScope(check.signal);
      if (check.signal.aborted) return false;
      if (this.draft?.revision === fresh.revision) return true;
      this.errorMessage =
        'Access changed. Review the current scope before continuing.';
    } catch {
      if (check.signal.aborted) return false;
      this.errorMessage = 'Cannot tell yet. Check access and try again.';
    }
    this.step = this.reconnecting || this.binding ? 1 : 2;
    this.invalidateDraft();
    return false;
  }

  private async reconnect(): Promise<void> {
    this.isLoading = true;
    try {
      if (!(await this.confirmScope()) || !this.opened || !this.isConnected)
        return;
      if (this.isManagedJira) await this.startJiraReconnect();
      else await this.startBitbucketReconnect();
    } finally {
      this.isLoading = false;
    }
  }

  private async verifyTargets(): Promise<void> {
    if (!this.connectedId) return;
    if (!this.isConnected || !this.opened) return;
    this.incomplete = true;
    const previous = this.returnedProject;
    this.returnedProject = '';
    this.receipts = [];
    this.isLoading = true;
    this.errorMessage = '';
    try {
      const path =
        '/work/trackers?projects=true&tracker_id=' +
        encodeURIComponent(this.connectedId) +
        (this.requestedProject
          ? '&preferred=' + encodeURIComponent(this.requestedProject)
          : '');
      const data = await workRequest<{
        items: WorkItem[];
        nextCursor: string | null;
      }>(path);
      if (!this.isConnected || !this.opened) return;
      const chosen = this.selection;
      const intended = new Set(chosen.map((p) => p.identifier));
      this.receipts = data.items.filter((p) =>
        intended.size
          ? intended.has(p.identifier || '')
          : !this.requestedProject ||
            p.id === this.requestedProject ||
            p.identifier === this.requestedProject
      );
      this.incomplete =
        !!data.nextCursor ||
        chosen.some(
          (item) =>
            !this.receipts.some((row) => row.identifier === item.identifier)
        );
      this.returnedProject =
        this.receipts.find(
          (p) =>
            p.identifier === this.requestedProject ||
            p.id === this.requestedProject
        )?.id ||
        (!this.requestedProject
          ? this.receipts.find((p) => p.id === previous)?.id ||
            (this.receipts.length === 1 && !data.nextCursor
              ? this.receipts[0].id
              : '')
          : '') ||
        '';
      if (!this.managedOfflineEdit && can('edit_trackers')) {
        for (const row of this.receipts) {
          if (!this.isConnected || !this.opened || !can('edit_trackers'))
            return;
          if (
            this.verified(row) ||
            ['registered', 'provider'].includes(row.subscription || '')
          )
            continue;
          try {
            const result = await workRequest<{ subscription: string }>(
              '/work/trackers/' + this.connectedId + '/hooks/' + row.id,
              undefined,
              {}
            );
            this.receipts = this.receipts.map((p) =>
              p.id === row.id
                ? {
                    ...row,
                    state: result.subscription,
                    subscription: result.subscription,
                  }
                : p
            );
          } catch {
            this.errorMessage =
              'Check webhook permissions and retry. Only missing subscriptions will be retried.';
          }
        }
      }
      if (this.requestedProject && !this.returnedProject)
        this.errorMessage =
          'The requested repository has not synced. Check your selection and retry.';
      else if (this.incomplete)
        this.errorMessage =
          'Some repositories are still syncing. Open Projects to inspect all subscriptions.';
    } catch {
      this.errorMessage = 'We could not verify this connection. Check again.';
    } finally {
      this.isLoading = false;
    }
  }

  /** The form wrote this name itself, so another suggestion may replace it. */
  private get defaultName(): boolean {
    return [
      providers[this.trackerType],
      `GitHub - ${this.githubTargetLogin}`,
    ].includes(this.trackerName);
  }

  /**
   * After GitHub the form goes on to the repositories by itself, so a name
   * the agent suggests is shown here for the person to check. Without one
   * this step stays as it is.
   */
  private suggestedName(): unknown {
    if (this.tracker || !this.githubInstallationId) return nothing;
    return html`<div
      data-agent-field="name"
      data-agent-again
      .fillFromAgent=${(value: string): boolean => {
        if (!this.defaultName && this.trackerName !== value) return false;
        this.trackerName = value;
        this.nameSuggested = true;
        return true;
      }}
    >
      ${
        this.nameSuggested
          ? html`<sl-input
              label="Name"
              name="name"
              .value=${this.trackerName}
              @sl-input=${(event: Event) =>
                (this.trackerName = (event.target as SlInput).value)}
              required
            ></sl-input>`
          : nothing
      }
      <div data-agent-mark="name"></div>
    </div>`;
  }

  private scopeSelector(): unknown {
    if (this.managedOfflineEdit) return this.renderStep2();
    const filter = this.repositoryFilter.toLowerCase();
    const all = this.orgs.flatMap((org) =>
      (this.projects[org.id] ?? []).map((project) => ({ org, project }))
    );
    const visible = all.filter(({ org, project }) =>
      [org.name, project.group, project.name]
        .join(' ')
        .toLowerCase()
        .includes(filter)
    );
    const selectable = visible.filter(
      ({ project }) => project.readable !== false
    );
    const set = (org: string, id: string, value: boolean) => {
      this.selectedProjects = {
        ...this.selectedProjects,
        [org]: { ...this.selectedProjects[org], [id]: value },
      };
      this.selectedOrgs = {
        ...this.selectedOrgs,
        [org]: Object.values(this.selectedProjects[org]).some(Boolean),
      };
    };
    return html`${this.suggestedName()}<b
        >Choose only the repositories you need.</b
      >
      <sl-input
        label="Find a repository"
        placeholder="Organization or repository"
        .value=${this.repositoryFilter}
        @sl-input=${(e: Event) => {
          this.repositoryFilter = (e.target as SlInput).value;
          this.displayLimit = 50;
        }}
      ></sl-input>
      ${this.orgs
        .filter((org) => !this.projects[org.id])
        .slice(0, this.displayLimit)
        .map(
          (org) =>
            html`<sl-button
              ?disabled=${this.isLoading}
              @click=${() => this.loadProjects(org.id, undefined, { retry: true })}
              >${this.projectLoadState[org.id] === 'failed' ? 'Retry' : 'List projects'}
              · ${org.name}</sl-button
            >`
        )}
      ${
        selectable.length
          ? html`<sl-checkbox
              ?disabled=${this.isLoading}
              .checked=${selectable.every(({ org, project }) => this.selectedProjects[org.id]?.[project.id])}
              @sl-change=${(e: Event) => selectable.forEach(({ org, project }) => set(org.id, project.id, (e.target as HTMLInputElement).checked))}
              >Select all matching repositories</sl-checkbox
            >`
          : nothing
      }
      ${visible
        .slice(0, this.displayLimit)
        .map(
          ({ org, project }) =>
            html`<sl-checkbox
              ?disabled=${this.isLoading || project.readable === false}
              .checked=${!!this.selectedProjects[org.id]?.[project.id]}
              @sl-change=${(e: Event) => set(org.id, project.id, (e.target as HTMLInputElement).checked)}
              >${projectPath(org.name, project.group)} /
              ${project.name}</sl-checkbox
            >`
        )}
      ${Math.max(this.orgs.length, visible.length) > this.displayLimit ? html`<sl-button @click=${() => (this.displayLimit += 50)}>Load more</sl-button>` : nothing}
      ${!this.orgs.length || (this.orgs.length === 1 && this.projects[this.orgs[0].id]?.length === 0) ? html`<p>No repositories are visible. Ask a provider admin for access.</p>` : nothing}
      <sl-checkbox
        ?disabled=${this.isLoading}
        .checked=${this.includeFutureProjects}
        @sl-change=${(e: Event) => (this.includeFutureProjects = (e.target as HTMLInputElement).checked)}
        >Include future projects in the selected organizations</sl-checkbox
      >
      <small
        >${this.selection.length} selected · Read pull requests and receive
        changes through hooks.</small
      >`;
  }

  private scopePreview(): unknown {
    const draft = this.draft;
    if (!draft) return html`<p role="status">Checking access…</p>`;
    const app = this.authMethod === 'github_app';
    const method = app
      ? 'GitHub App'
      : this.isManagedBitbucket || this.isManagedJira
        ? 'Managed sign-in'
        : this.trackerToken === 'unchanged'
          ? 'Saved token'
          : this.tracker
            ? 'Replacement token'
            : 'Scoped token';
    const stored = this.reconnecting || this.managedOfflineEdit;
    const [selected, excluded] = this.examples;
    const [first, outside] = draft.samples;
    const scope = (item: TrackerPreview['samples'][number]) =>
      item.saved === null
        ? item.proposed
          ? 'In scope'
          : 'Outside scope'
        : (item.saved ? 'Included' : 'Excluded') +
          ' → ' +
          (item.proposed ? 'Included' : 'Excluded');
    const projects = this.discovered;
    const chosen = projects.filter((p) => p.selected);
    const name = stored ? draft.project : selected?.label;
    const grant = (value?: boolean | null) =>
      value === true
        ? 'Grant reported'
        : value === false
          ? 'Refused'
          : 'Cannot tell yet';
    const future = this.includeFutureProjects;
    const previous = draft.saved_includes
      ? draft.saved_includes + ' selected'
      : draft.saved_organizations
        ? 'Includes future projects · ' + draft.saved_excludes + ' excluded'
        : 'No projects';
    if (this.binding) {
      const current = this.isManagedJira
        ? this.jiraStatus?.site_name
        : [
            this.managedStatus?.workspace ??
              this.tracker?.connection_details?.workspace,
            this.managedStatus?.repository ??
              this.tracker?.connection_details?.repository,
          ]
            .filter(Boolean)
            .join(' / ');
      return html`<section class="scope-check">
        <strong>${this.trackerName} · Managed sign-in</strong>
        <div>
          Saved · ${current || 'No selection'}<br />Proposed ·
          ${this.isManagedJira ? this.jiraSites.find((site) => site.id === this.binding)?.name || 'Selected Jira site' : this.binding}
        </div>
        <small>Saved project rules · ${previous}</small>
        ${this.tracker ? html`<small>Affected flows · ${draft.flows?.join(', ') || (draft.flows ? 'None' : 'Ask an admin to review flow access.')}</small>` : nothing}
        <strong>What this allows</strong>
        <div>
          Save this selection on the tracker to list its projects. Cancelling
          later will keep this change.
        </div>
        ${sampleRow('Read and post', 'indeterminate', 'Check individual projects and hook permissions after selection.')}
      </section>`;
    }
    return html`<section class="scope-check">
      <strong>${this.trackerName} · ${method}</strong>
      ${
        stored
          ? html`<div>Saved scope unchanged · ${previous}</div>`
          : html`
              <div>
                ${this.tracker ? html`Saved · ${previous}<br />Proposed · ` : nothing}
                ${chosen.length} selected · ${projects.length - chosen.length}
                excluded
                <small
                  >${future ? 'Includes future projects in the selected organizations.' : 'Only the selected projects will be included.'}</small
                >
              </div>
              <details>
                <summary>Review projects and provider grants</summary>
                <small
                  >Preloop will read the included projects and subscribe to
                  their events. Reviews can post only with the tracker’s
                  rights.</small
                >
                ${projects
                  .slice(this.reviewPage * 50, (this.reviewPage + 1) * 50)
                  .map(
                    (p) =>
                      html` <div class="sample">
                        <strong>${p.label}</strong
                        >${p.selected ? 'Included' : 'Excluded'}
                        ${p.selected ? html`<small>Hook · ${app ? 'Provider-managed' : grant(p.hook)} · Posting · ${grant(p.post)}</small>` : nothing}
                      </div>`
                  )}
                ${
                  projects.length > 50
                    ? html`<sl-button
                          ?disabled=${!this.reviewPage}
                          @click=${() => this.reviewPage--}
                          >Previous</sl-button
                        >
                        <sl-button
                          ?disabled=${(this.reviewPage + 1) * 50 >= projects.length}
                          @click=${() => this.reviewPage++}
                          >Next</sl-button
                        >`
                    : nothing
                }
              </details>
            `
      }
      ${this.tracker ? html`<small>Affected flows · ${draft.flows?.join(', ') || (draft.flows ? 'None' : 'Ask an admin to review flow access.')}</small>` : nothing}
      <strong>What this allows</strong>
      ${draft.authorization && draft.authorization !== 'connected' && !this.managedOfflineEdit ? html`<small>Saved sign-in · ${draft.authorization.replace(/_/g, ' ')}</small>` : nothing}
      ${this.reconnecting ? html`<div>Reconnecting will replace the sign-in for every project in this scope.</div>` : nothing}
      ${this.managedOfflineEdit ? html`<div>Managed sign-in unavailable. Only the stored settings can be checked.</div>` : nothing}
      ${!stored && this.requestedProject && !projects.some((p) => p.identifier === (this.preferredIdentifier || this.requestedProject)) ? html`<small>The requested project is unavailable. These examples apply only to the listed projects.</small>` : nothing}
      <small
        >Preloop project
        rules${this.tracker ? ' · Saved → Proposed' : ''}</small
      >
      ${
        first && name
          ? sampleRow(
              'Read ' + name,
              first.proposed ? 'allowed' : 'blocked',
              scope(first) +
                (stored
                  ? ' · Provider access unknown until sign-in'
                  : ' · Visible to this sign-in. Content access is unverified.')
            )
          : sampleRow(
              'Read the requested project',
              'indeterminate',
              'No visible project to check.'
            )
      }
      ${
        outside && excluded
          ? sampleRow(
              'Read ' + excluded.label,
              outside.proposed ? 'allowed' : 'blocked',
              scope(outside)
            )
          : !stored
            ? sampleRow(
                'Read outside this scope',
                'blocked',
                'Only included projects can be read through this tracker.'
              )
            : nothing
      }
      <small>Provider permissions</small>
      ${sampleRow(
        'Register hook',
        !stored && !app && selected?.hook === false
          ? 'blocked'
          : 'indeterminate',
        app
          ? 'GitHub manages the installation hook. Delivery is checked after connection.'
          : stored
            ? 'Check webhook access after signing in.'
            : selected?.hook === false
              ? 'Ask a provider admin for webhook access.'
              : selected?.hook
                ? 'Grant reported. Registration and delivery need separate checks.'
                : 'The provider checks webhook permissions during setup.'
      )}
      ${sampleRow(
        this.trackerType === 'jira' ? 'Post comment' : 'Post review',
        !stored && selected?.post === false ? 'blocked' : 'indeterminate',
        (!stored && selected?.post != null
          ? grant(selected.post) + ' · '
          : '') +
          'The provider checks posting separately. Flow rules apply when a flow runs.'
      )}
    </section>`;
  }

  private validHost(): boolean {
    try {
      const url = new URL(this.trackerUrl);
      return (
        ['https:', 'http:'].includes(url.protocol) &&
        !url.username &&
        !url.password &&
        !url.search &&
        !url.hash
      );
    } catch {
      return false;
    }
  }

  private verified(row: WorkItem): boolean {
    return (
      !!row.delivered_at &&
      !['manual', 'denied'].includes(row.subscription || '')
    );
  }

  private hookMessage(row: WorkItem): string {
    const label = hookLabel(row);
    if (!['manual', 'denied'].includes(row.subscription || row.state))
      return label;
    return (
      label +
      '. ' +
      (row.delivered_at ? 'An earlier event arrived. ' : '') +
      'Ask a provider admin to grant webhook access, then check again.'
    );
  }

  private guidedDialog(): unknown {
    const ready =
      !this.incomplete &&
      !!this.returnedProject &&
      this.receipts.length > 0 &&
      this.receipts.every((row) => this.verified(row));
    const next = async () => {
      if (this.isLoading || !this.opened) return;
      if (this.step <= 2 && !this.trackerName.trim())
        this.trackerName = providers[this.trackerType];
      if (this.step === 1) {
        if (this.selfHosted && !this.validHost()) {
          this.errorMessage =
            'Enter a host address without credentials, query or fragment.';
          return;
        }
        if (
          this.tracker &&
          !this.isManagedJira &&
          (!this.trackerToken.trim() || this.trackerToken === 'unchanged') &&
          ['gitlab', 'jira', 'github'].includes(this.trackerType) &&
          (this.tracker.url || '').replace(/\/+$/, '') !==
            (this.trackerUrl || '').replace(/\/+$/, '')
        ) {
          this.errorMessage = 'Enter a new token to change the host.';
          return;
        }
        if (
          this.trackerType === 'bitbucket_dc' &&
          (!this.bitbucketDcRepositoryId || !this.trackerUsername)
        ) {
          this.errorMessage = 'Enter the repository ID and reviewer user slug.';
          return;
        }
        this.projects = {};
        this.projectLoadState = {};
        await this.testConnection();
        if (
          Number(this.step) === 2 &&
          this.orgs.length === 1 &&
          !this.projects[this.orgs[0].id]
        )
          await this.loadProjects(this.orgs[0].id);
      } else if (this.step === 2) await this.previewScope();
      else if (this.step === 3) {
        if (this.reconnecting) await this.reconnect();
        else if (this.binding) {
          this.isLoading = true;
          try {
            if (
              !(await this.confirmScope()) ||
              !this.opened ||
              !this.isConnected
            )
              return;
            this.step = 1;
            if (this.binding === this.pendingBinding) {
              this.projects = {};
              this.projectLoadState = {};
              await this.testConnection();
            } else this.errorMessage = 'Review the changed selection again.';
            this.invalidateDraft();
          } finally {
            this.isLoading = false;
          }
        } else await this.handleSave();
      } else if (ready) this.closeModal(true);
      else await this.verifyTargets();
    };
    return html`<style>
        ${consoleStyles}</style
      ><sl-dialog
        class="guided"
        label="Connect a tracker"
        @sl-request-close=${(event: Event) => {
          event.preventDefault();
          this.closeModal();
        }}
      >
        <div slot="label">
          <div class="step" tabindex="-1">
            Step ${this.binding ? 1 : this.step} of 4
          </div>
          ${this.tracker ? 'Reconnect tracker' : 'Connect a tracker'}
        </div>
        <div class="guide">
          ${
            this.step === 1
              ? html`<strong
                    >${this.trackerType === 'linear' ? 'Choose the teams and projects Preloop may read.' : 'Choose which repositories Preloop may read.'}</strong
                  >
                  ${this.renderStep1()}`
              : this.step === 2
                ? this.scopeSelector()
                : this.step === 3
                  ? this.scopePreview()
                  : html` <b
                        >${ready ? 'Connection verified' : 'Tracker connected'}</b
                      >
                      ${
                        this.receipts.length > 1 && !this.requestedProject
                          ? html`<sl-select
                              label="Project to use"
                              .value=${this.returnedProject}
                              @sl-change=${(event: Event) => (this.returnedProject = (event.target as HTMLSelectElement).value)}
                            >
                              ${this.receipts.map((row) => html`<sl-option value=${row.id}>${row.name}</sl-option>`)}
                            </sl-select>`
                          : nothing
                      }
                      ${this.receipts.length ? this.receipts.map((row) => html`<div><b>${row.name}</b> · ${this.hookMessage(row)}</div>`) : html`<p>Sync pending. Check again after the first project sync.</p>`}
                      ${this.warningMessages.map((message) => html`<p>${message}</p>`)}`
          }
          ${this.errorMessage ? html`<p role="alert">${this.errorMessage}</p>` : nothing}
        </div>
        <div slot="footer">
          ${
            this.step > 1 && this.step < 4
              ? html`<sl-button
                  ?disabled=${this.isLoading}
                  @click=${() => {
                    this.errorMessage = '';
                    this.step =
                      this.reconnecting || this.binding ? 1 : this.step - 1;
                    this.invalidateDraft();
                  }}
                  >Back</sl-button
                >`
              : nothing
          }
          ${this.step < 4 ? html`<sl-button @click=${() => this.closeModal()}>Cancel</sl-button>` : nothing}
          ${this.step === 4 && !ready && this.returnedProject ? html`<sl-button ?disabled=${this.isLoading} @click=${() => this.closeModal(true)}>Use while waiting</sl-button>` : nothing}
          <sl-button
            variant="primary"
            ?disabled=${this.isBitbucketDcEditBlocked || this.isLoading || this.managedBusy}
            .loading=${this.isLoading}
            @click=${next}
            >${['', this.pendingBinding ? 'Review selection' : 'Continue', 'Check scope', this.binding ? 'Save selection' : this.reconnecting ? 'Continue to sign-in' : this.tracker ? 'Save changes' : 'Connect tracker', ready ? 'Use tracker' : 'Check again'][this.step]}</sl-button
          >
        </div>
      </sl-dialog>`;
  }

  render() {
    if (this.guided) return this.guidedDialog();
    return html`
      <sl-dialog
        label="${this.tracker ? 'Edit' : 'Add'} Tracker"
        @sl-request-close=${() => this.closeModal()}
      >
        ${this.step === 1 ? this.renderStep1() : this.renderStep2()}
        ${
          this.warningMessages.length > 0
            ? html`
                <sl-alert variant="warning" open style="margin-top: 1rem;">
                  <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                  <strong>Warnings:</strong>
                  <ul style="margin: 0.5rem 0 0 0; padding-left: 1.5rem;">
                    ${this.warningMessages.map((w) => html`<li>${w}</li>`)}
                  </ul>
                </sl-alert>
              `
            : ''
        }
        ${
          this.errorMessage
            ? html`<p class="error">${this.errorMessage}</p>`
            : ''
        }
        <div slot="footer">${this.renderFooterButtons()}</div>
      </sl-dialog>
    `;
  }

  renderFooterButtons() {
    // Show "Done" button after successful save with warnings
    if (this.warningMessages.length > 0) {
      return html`
        <sl-button variant="primary" @click=${() => this.closeModal(true)}>
          Done
        </sl-button>
      `;
    }
    if (this.step === 1) {
      return html`
        <sl-button @click=${() => this.closeModal()}>Cancel</sl-button>
        <sl-button
          variant="primary"
          @click=${this.testConnection}
          .loading=${this.isLoading}
          ?disabled=${this.isBitbucketDcEditBlocked}
          >Next</sl-button
        >
      `;
    }
    return html`
      <sl-button @click=${() => (this.step = 1)}>Back</sl-button>
      <sl-button
        variant="primary"
        @click=${this.handleSave}
        .loading=${this.isLoading}
      >
        ${this.tracker ? 'Save' : 'Add'}
      </sl-button>
    `;
  }

  async startGitHubOAuth() {
    this.isLoading = true;
    this.errorMessage = '';
    try {
      if (this.guided && (!this.opened || !this.isConnected)) return;
      if (this.guided) this.dispatchEvent(new CustomEvent('tracker-consent'));
      else
        sessionStorage.setItem(
          'github_oauth_redirect_back',
          window.location.pathname + window.location.search
        );

      const { authorization_url, state } = await this._api.getGitHubAuthUrl();
      if (this.guided && (!this.opened || !this.isConnected)) return;
      // Store state for CSRF validation on callback
      sessionStorage.setItem('github_oauth_state', state);
      this.dispatchEvent(
        new CustomEvent('github-oauth-starting', {
          bubbles: true,
          composed: true,
        })
      );
      // Redirect to GitHub
      window.location.href = authorization_url;
    } catch (error: any) {
      this.dispatchEvent(
        new CustomEvent('github-oauth-failed', {
          bubbles: true,
          composed: true,
        })
      );
      this.errorMessage = error.message || 'Failed to start GitHub OAuth';
      this.authMethod = 'api_token'; // Fall back to API token
    } finally {
      this.isLoading = false;
    }
  }

  renderStep1() {
    return html`
      <sl-input
        label="Name"
        name="name"
        data-agent-field="name"
        ?data-agent-default=${this.defaultName}
        .value=${this.trackerName}
        @sl-input=${(e: any) => (this.trackerName = e.target.value)}
        required
        tabindex="0"
        autofocus
      ></sl-input>
      <sl-select
        label=${this.guided ? 'Provider' : 'Type'}
        name="type"
        data-agent-field="provider"
        .value=${this.trackerType}
        ?disabled=${this.isBitbucketDcEditBlocked || (this.guided && !!this.tracker)}
        @sl-change=${(e: any) => {
          if (this.guided) {
            if (
              !this.trackerName ||
              this.trackerName === providers[this.trackerType]
            )
              this.trackerName = providers[e.target.value];
            this.trackerToken = '';
            this.authMethod = 'api_token';
            this.selfHosted = false;
            this.githubInstallationId = null;
            this.projects = {};
            this.selectedOrgs = {};
            this.selectedProjects = {};
            this.errorMessage = '';
          }
          this.linearSecret = '';
          if (this.trackerType === 'linear' || e.target.value === 'linear') {
            this.trackerToken = '';
            this.authMethod = 'api_token';
            this.githubInstallationId = null;
          }
          this.trackerType = e.target.value;
          const urlInput = this.shadowRoot?.querySelector(
            'sl-input[name="url"]'
          ) as HTMLInputElement;
          if (this.trackerType === 'bitbucket') {
            this.trackerUrl = BITBUCKET_WEB_URL;
          } else if (this.trackerType === 'linear') {
            this.trackerUrl = 'https://linear.app';
          } else if (this.trackerType === 'azure_devops') {
            this.trackerUrl = AZURE_DEVOPS_URL;
          } else if (this.trackerType === 'bitbucket_dc') {
            // The canonical instance URL is derived from the DC field on
            // submit; keep the shared url state in step with it.
            this.trackerUrl = this.bitbucketDcInstanceUrl;
          } else if (this.trackerType === 'gitlab') {
            this.trackerUrl = 'https://gitlab.com';
            if (urlInput) {
              urlInput.placeholder = 'e.g., https://gitlab.example.com';
            }
          } else if (this.trackerType === 'github') {
            this.trackerUrl = 'https://github.com';
            if (urlInput) {
              urlInput.placeholder = 'e.g., https://github.example.com';
            }
            // Auth method selection is shown when clicking "Next" via testConnection
          } else {
            this.trackerUrl = '';
            if (urlInput) {
              urlInput.placeholder = 'e.g., https://your-team.atlassian.net';
            }
          }
        }}
      >
        ${[
          'github',
          'linear',
          'gitlab',
          'jira',
          'bitbucket',
          'azure_devops',
          ...(this.bitbucketDcEnabled ||
          this.tracker?.tracker_type === 'bitbucket_dc'
            ? ['bitbucket_dc']
            : []),
        ].map(
          (kind) => html`
            <sl-option value=${kind}
              >${providers[kind]}${this.guided ? html`<small slot="suffix">${hookHelp[kind]}</small>` : nothing}</sl-option
            >
          `
        )}
      </sl-select>
      ${
        this.guided
          ? html`<div class="rights" aria-live="polite">
              ${
                this.selfHosted && this.trackerType === 'github'
                  ? 'Preloop creates hooks with repository webhook access. Ask a repository admin if access is missing.'
                  : hookHelp[this.trackerType]
              }
            </div>`
          : nothing
      }
      ${
        this.isBitbucketDcEditBlocked
          ? html`
              <sl-alert variant="warning" open class="bitbucket-dc-disabled">
                <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                <strong
                  >Bitbucket Data Center is disabled on this deployment.</strong
                >
                This tracker keeps its Data Center configuration and stored
                token, but it cannot be tested or saved until an administrator
                enables the <code>bitbucket_dc</code> capability. It is not
                treated as a Bitbucket Cloud tracker.
              </sl-alert>
            `
          : ''
      }
      ${
        this.trackerType === 'linear'
          ? html`<p>
                Use a dedicated read-only Linear API key. Your Linear MCP
                sign-in stays separate. Polling works without a webhook.
              </p>
              ${
                this.tracker
                  ? html`<details>
                      <summary>Optional signed webhook</summary>
                      <p style="overflow-wrap:anywhere">
                        In Linear, send issue and attachment events to
                        ${location.origin}/api/v1/private/webhooks/linear/${this.tracker.id}
                      </p>
                      <sl-input
                        type="password"
                        label="New signing secret"
                        autocomplete="off"
                        @sl-input=${(e: Event) => (this.linearSecret = (e.target as HTMLInputElement).value)}
                      ></sl-input>
                    </details>`
                  : nothing
              }`
          : this.offersJiraConnect
            ? this.renderJiraConnectFields()
            : this.trackerType === 'bitbucket'
              ? this.renderBitbucketFields()
              : this.isBitbucketDc
                ? this.renderBitbucketDcFields()
                : this.isAzureDevOps
                  ? this.renderAzureDevOpsFields()
                  : this.guided &&
                      ['github', 'gitlab'].includes(this.trackerType)
                    ? this.authMethod === 'github_app'
                      ? nothing
                      : html`
                          <sl-switch
                            name="self-hosted"
                            .checked=${this.selfHosted}
                            @sl-change=${(event: Event) => {
                              this.selfHosted = (
                                event.target as HTMLInputElement
                              ).checked;
                              this.trackerUrl = this.selfHosted
                                ? ''
                                : this.trackerType === 'github'
                                  ? 'https://github.com'
                                  : 'https://gitlab.com';
                              this.trackerToken = '';
                              this.errorMessage = '';
                            }}
                            >Self-hosted</sl-switch
                          >
                          ${
                            this.selfHosted
                              ? html`<sl-input
                                  name="url"
                                  required
                                  label="Server address"
                                  .value=${this.trackerUrl}
                                  placeholder=${'https://' + this.trackerType + '.example.com'}
                                  @sl-input=${(event: Event) => {
                                    this.trackerUrl = (
                                      event.target as HTMLInputElement
                                    ).value;
                                    this.trackerToken = '';
                                  }}
                                ></sl-input>`
                              : nothing
                          }
                        `
                    : html`
                        <sl-input
                          label="URL"
                          name="url"
                          .value=${this.trackerUrl}
                          @sl-input=${(e: any) => (this.trackerUrl = e.target.value)}
                          placeholder="e.g., https://github.example.com"
                        ></sl-input>
                      `
      }
      ${
        this.trackerType === 'jira' && !this.offersJiraConnect
          ? html`
              <sl-input
                label="Jira Username"
                name="username"
                .value=${this.trackerUsername}
                @sl-input=${(e: any) => (this.trackerUsername = e.target.value)}
                required
              ></sl-input>
            `
          : ''
      }
      ${
        this.isEditingAppTracker
          ? html`
              <sl-alert variant="neutral" open>
                <sl-icon slot="icon" name="github"></sl-icon>
                Authenticates through the GitHub App installation
                ${
                  this.githubTargetLogin
                    ? html`for <strong>${this.githubTargetLogin}</strong>`
                    : ''
                }.
                No API token is needed.
              </sl-alert>
            `
          : this.authMethod === 'github_app' && this.githubInstallationId
            ? html`
                <sl-alert variant="success" open>
                  <sl-icon slot="icon" name="check-circle"></sl-icon>
                  Connected to GitHub as
                  <strong>${this.githubTargetLogin}</strong>
                </sl-alert>
              `
            : this.trackerType === 'github' &&
                !this.selfHosted &&
                this.githubAppConfigured &&
                !this.tracker
              ? html`
                  <div style="margin-bottom: 1rem;">
                    <sl-button
                      data-agent-next
                      variant=${this.guided ? 'default' : 'primary'}
                      size="large"
                      @click=${this.startGitHubOAuth}
                      .loading=${this.isLoading}
                      style="width: 100%;"
                    >
                      <sl-icon slot="prefix" name="github"></sl-icon>
                      Connect with GitHub
                    </sl-button>
                    <p
                      style="text-align: center; margin: 0.75rem 0 0.5rem 0; color: var(--console-meta-color); font-size: var(--sl-font-size-small);"
                    >
                      Recommended: One-click OAuth connection
                    </p>
                    ${
                      this.installations.length > 0
                        ? html`
                            <sl-select
                              label="Use an existing installation"
                              name="installation"
                              placeholder="Select an installation"
                              help-text="The GitHub App is already installed on these accounts."
                              @sl-change=${(e: any) =>
                                this.selectExistingInstallation(
                                  String(e.target.value)
                                )}
                            >
                              ${this.installations.map(
                                (inst) => html`
                                  <sl-option value="${inst.installation_id}">
                                    ${this.installationLabel(inst)}
                                  </sl-option>
                                `
                              )}
                            </sl-select>
                          `
                        : ''
                    }
                  </div>
                  <details style="margin-bottom: 1rem;">
                    <summary
                      style="cursor: pointer; color: var(--sl-color-neutral-600); font-size: var(--sl-font-size-small);"
                    >
                      Or use an API token instead
                    </summary>
                    <sl-input
                      type="password"
                      password-toggle
                      label="API key"
                      name="api_key"
                      .value=${this.trackerToken}
                      @sl-input=${(e: any) => (this.trackerToken = e.target.value)}
                      style="margin-top: 0.5rem;"
                    ></sl-input>
                  </details>
                `
              : this.isBitbucketDc ||
                  this.isAzureDevOps ||
                  this.hidesPastedTokenInput
                ? ''
                : html`
                    <sl-input
                      data-agent-next
                      type="password"
                      password-toggle
                      label="API key"
                      name="api_key"
                      .value=${this.trackerToken}
                      @sl-input=${(e: any) =>
                        (this.trackerToken = e.target.value)}
                      help-text=${
                        this.trackerType === 'gitlab'
                          ? this.guided
                            ? 'Use a personal or group token with the api scope. Group hooks require GitLab Premium or Ultimate.'
                            : 'Use a personal or group access token with the api scope. Project webhooks require Maintainer; group webhooks require Owner and GitLab Premium or Ultimate. Use Owner for automatic group webhook setup; Maintainer alone may not complete setup. When editing, leave the token unchanged to keep it, or enter a new token to replace it.'
                          : ''
                      }
                      required
                    ></sl-input>
                  `
      }
    `;
  }

  /**
   * The pasted-token input is withheld for managed Bitbucket grants (there is
   * no token to paste or replace) and while the Connect button is offered for
   * a new Bitbucket tracker, where the manual fields carry their own input.
   */
  private get hidesPastedTokenInput(): boolean {
    if (this.offersJiraConnect) {
      return true;
    }
    if (this.trackerType !== 'bitbucket') {
      return false;
    }
    return (
      this.isManagedBitbucket ||
      !!this.bitbucketConnectHandle ||
      (this.bitbucketCloudOAuthEnabled && !this.tracker)
    );
  }

  /**
   * Bitbucket Data Center settings: canonical instance URL, PAT and optional
   * project/repository hints for manual discovery.
   */
  renderBitbucketDcFields() {
    const blocked = this.isBitbucketDcEditBlocked;
    return html`
      <sl-alert variant="neutral" open class="bitbucket-dc-notice">
        <sl-icon slot="icon" name="info-circle"></sl-icon>
        <p style="margin: 0 0 0.5rem 0;">
          <strong>Administrator approval required.</strong> Preloop only
          connects to Bitbucket Data Center instances whose origin, port and
          context path an administrator has approved for this deployment.
          Private-network instances also need an explicit allowlist entry.
          Unapproved instances are rejected when you continue.
        </p>
        <p style="margin: 0;">
          <strong
            >Fixture-tested against Data Center ${BITBUCKET_DC_VERSION}
            LTS</strong
          >
          (REST 1.0); live certification is separate. Other releases are
          reported as unsupported or unvalidated and operations the release does
          not support are declined, never faked and never routed through
          Bitbucket Cloud behaviour.
        </p>
      </sl-alert>
      <sl-input
        label="Instance URL"
        name="url"
        .value=${this.bitbucketDcInstanceUrl}
        ?disabled=${!!this.tracker}
        @sl-input=${(e: any) => {
          this.bitbucketDcInstanceUrl = e.target.value;
          this.trackerUrl = e.target.value;
        }}
        placeholder="https://bitbucket.example.com/stash"
        help-text=${
          this.tracker
            ? 'The stored token is bound to this instance. Create a new tracker to connect a different instance.'
            : 'https origin plus context path, if any. No credentials, query string or fragment.'
        }
        required
      ></sl-input>
      <sl-input
        type="password"
        label="Personal access token"
        name="api_key"
        .value=${this.trackerToken}
        ?disabled=${blocked}
        @sl-input=${(e: any) => (this.trackerToken = e.target.value)}
        help-text=${
          this.tracker
            ? 'Leave as is to keep the stored token. Enter a new token to replace it.'
            : 'A Bitbucket Data Center personal access token with repository read and write permissions. Stored encrypted; never written to logs.'
        }
        password-toggle
        required
      ></sl-input>
      <sl-input
        label="Reviewer user slug"
        name="bitbucket_dc_username"
        .value=${this.trackerUsername ?? ''}
        ?disabled=${blocked}
        @sl-input=${(e: any) => (this.trackerUsername = e.target.value)}
        help-text="Optional. Your Data Center user slug for review verdicts when the server does not identify the current user in its response. The PAT still uses Bearer authentication."
      ></sl-input>
      <sl-input
        label="Project key"
        name="bitbucket_dc_project_key"
        .value=${this.bitbucketDcProjectKey}
        ?disabled=${blocked}
        @sl-input=${(e: any) => (this.bitbucketDcProjectKey = e.target.value)}
        help-text="Optional. Limit discovery to one Data Center project key."
      ></sl-input>
      <sl-input
        label="Repository ID"
        name="bitbucket_dc_repository_id"
        type="number"
        min="1"
        step="1"
        .value=${this.bitbucketDcRepositoryId}
        ?disabled=${blocked}
        @sl-input=${(e: any) => (this.bitbucketDcRepositoryId = e.target.value)}
        help-text="Optional. The numeric repository id stays stable when the repository is renamed."
      ></sl-input>
      <sl-input
        label="Repository slug"
        name="bitbucket_dc_repository_slug"
        .value=${this.bitbucketDcRepositorySlug}
        ?disabled=${blocked}
        @sl-input=${(e: any) =>
          (this.bitbucketDcRepositorySlug = e.target.value)}
        help-text="Optional. The current repository slug; discovery resolves it against the repository id."
      ></sl-input>
    `;
  }

  /**
   * Azure DevOps Services settings: organization, optional project and
   * repository, and a personal access token.
   */
  renderAzureDevOpsFields() {
    return html`
      <sl-input
        label="Organization"
        name="azure_devops_organization"
        .value=${this.azureDevOpsOrganization}
        @sl-input=${(e: any) => (this.azureDevOpsOrganization = e.target.value)}
        placeholder="example-org"
        help-text="The organization name in https://dev.azure.com/{organization}. Old {organization}.visualstudio.com URLs are not accepted."
        required
      ></sl-input>
      <sl-input
        label="Project"
        name="azure_devops_project"
        .value=${this.azureDevOpsProject}
        @sl-input=${(e: any) => (this.azureDevOpsProject = e.target.value)}
        help-text="Optional. Limit the repositories listed to one Azure DevOps project."
      ></sl-input>
      <sl-input
        label="Repository"
        name="azure_devops_repository"
        .value=${this.azureDevOpsRepository}
        @sl-input=${(e: any) => (this.azureDevOpsRepository = e.target.value)}
        help-text="Optional. Limit to one Azure Repos repository. Requires a project."
      ></sl-input>
      <sl-input
        type="password"
        password-toggle
        label="Personal access token"
        name="api_key"
        .value=${this.trackerToken}
        @sl-input=${(e: any) => (this.trackerToken = e.target.value)}
        help-text=${
          this.tracker
            ? 'Leave as is to keep the stored token. Enter a new token to replace it.'
            : 'Minimum scopes: Code (Read) and Pull Request Threads (Read & write). Add Work Items (Read & write) for Azure Boards. Automatic service hook registration also needs project View subscriptions and Edit subscriptions permissions; manual setup is available.'
        }
        required
      ></sl-input>
      <sl-switch
        name="azure_devops_cast_token_owner_vote"
        .checked=${this.azureDevOpsCastVote}
        @sl-change=${(e: Event) => {
          this.azureDevOpsCastVote = (e.target as HTMLInputElement).checked;
        }}
        help-text="When enabled, approve and request changes also set the PAT owner's vote. When disabled, the decision appears only in the summary. Use a dedicated Azure DevOps user for Preloop."
        >Cast the token owner's vote</sl-switch
      >
      <p
        class="azure-devops-guide"
        style="font-size: var(--sl-font-size-small);"
      >
        <a href=${AZURE_DEVOPS_GUIDE_URL} target="_blank" rel="noopener"
          >Azure DevOps setup guide</a
        >
      </p>
    `;
  }

  /**
   * Connection details sent for an Azure DevOps tracker.
   *
   * @throws Error when the organization is missing, is a URL, or a
   *   repository is set without a project.
   */
  azureDevOpsConnectionDetails(): AzureDevOpsConnectionDetails {
    const organization = this.azureDevOpsOrganization.trim();
    if (!organization) {
      throw new Error('Enter the Azure DevOps organization name.');
    }
    if (/[/:]/.test(organization) || /visualstudio\.com/i.test(organization)) {
      throw new Error(
        'Enter only the organization name from https://dev.azure.com/{organization}, not a URL.'
      );
    }
    const details: AzureDevOpsConnectionDetails = {
      organization,
      cast_token_owner_vote: this.azureDevOpsCastVote,
    };
    const project = this.azureDevOpsProject.trim();
    const repository = this.azureDevOpsRepository.trim();
    if (repository && !project) {
      throw new Error(
        'Enter the Azure DevOps project that holds the repository.'
      );
    }
    if (project) {
      details.project = project;
    }
    if (repository) {
      details.repository = repository;
    }
    return details;
  }

  /**
   * Validate the Azure DevOps form. Returns null (with `errorMessage` set)
   * when the form cannot be submitted.
   */
  private prepareAzureDevOps(): AzureDevOpsConnectionDetails | null {
    if (!this.tracker && !this.trackerToken.trim()) {
      this.errorMessage = 'Enter a personal access token to continue.';
      return null;
    }
    try {
      const details = this.azureDevOpsConnectionDetails();
      this.trackerUrl = AZURE_DEVOPS_URL;
      return details;
    } catch (error: any) {
      this.errorMessage = this.guided
        ? 'We could not verify this connection. Check this host and sign-in.'
        : error.message;
      return null;
    }
  }

  /**
   * Connection details sent for a Bitbucket Data Center tracker. The instance
   * URL is canonical (https origin plus context path, no trailing slash) and
   * optional discovery hints are only included when set.
   *
   * @throws Error when the instance URL or repository id is invalid.
   */
  bitbucketDcConnectionDetails(): BitbucketDcConnectionDetails {
    const { url, error } = canonicalizeBitbucketDcUrl(
      this.bitbucketDcInstanceUrl
    );
    if (!url) {
      throw new Error(error ?? 'Invalid Bitbucket Data Center instance URL.');
    }
    const details: BitbucketDcConnectionDetails = {
      instance_url: url,
      version: BITBUCKET_DC_VERSION,
    };
    const reviewer = (this.trackerUsername ?? '').trim();
    if (reviewer) {
      details.username = reviewer;
    }
    const projectKey = this.bitbucketDcProjectKey.trim();
    if (projectKey) {
      details.project_key = projectKey;
    }
    const repositoryId = this.bitbucketDcRepositoryId.trim();
    if (repositoryId) {
      if (
        !/^\d+$/.test(repositoryId) ||
        !Number.isSafeInteger(Number(repositoryId)) ||
        Number(repositoryId) <= 0
      ) {
        throw new Error('Repository ID must be a positive whole number.');
      }
      details.repository_id = Number(repositoryId);
    }
    const repositorySlug = this.bitbucketDcRepositorySlug.trim();
    if (repositorySlug) {
      details.repository_slug = repositorySlug;
    }
    return details;
  }

  /** Capability label: true granted, false missing, null unknown (untested). */
  private capabilityLabel(value: boolean | null | undefined): string {
    if (value === true) return 'granted';
    if (value === false) return 'missing';
    return 'unknown';
  }

  private managedStateLabel(state: api.BitbucketConnectionState | undefined) {
    switch (state) {
      case 'connected':
        return { text: 'Connected', variant: 'success' };
      case 'workspace_required':
        return { text: 'Workspace required', variant: 'warning' };
      case 'reconnect_required':
        return { text: 'Reconnect required', variant: 'danger' };
      case 'disconnected':
        return { text: 'Disconnected', variant: 'neutral' };
      case 'unavailable':
        return { text: 'Provider unavailable', variant: 'warning' };
      default:
        return { text: 'Not managed', variant: 'neutral' };
    }
  }

  /** Sanitized managed status: actor, selection, expiry and capabilities. */
  renderManagedStatus() {
    const status = this.managedStatus;
    if (!status) {
      return html`<p class="managed-status-pending">
        Reading the Bitbucket connection status...
      </p>`;
    }
    const state = this.managedStateLabel(status.state);
    const actor =
      status.actor?.display_name || status.actor?.nickname || 'unknown actor';
    const expiry = status.expires_at
      ? parseUTCDate(status.expires_at).toLocaleString()
      : 'reported by the provider when connected';
    return html`
      <sl-alert
        variant=${state.variant as any}
        open
        class="bitbucket-managed-status"
        data-state=${status.state}
      >
        <sl-icon slot="icon" name="shield-lock"></sl-icon>
        <strong>${state.text}.</strong>
        Managed Bitbucket Cloud connection authorized by
        <strong class="managed-actor">${actor}</strong>.
        ${
          status.reconnect_reason
            ? html`<span class="managed-reason">
                (${status.reconnect_reason})</span
              >`
            : ''
        }
        <div class="managed-expiry">
          Access token expiry: <span>${expiry}</span>. Renewed automatically by
          the provider service; there is no date to enter.
        </div>
        <ul class="managed-capabilities">
          ${Object.entries(status.capabilities ?? {}).map(
            ([name, value]) => html`
              <li
                data-capability=${name}
                data-value=${this.capabilityLabel(value)}
              >
                ${name.replace(/_/g, ' ')}: ${this.capabilityLabel(value)}
              </li>
            `
          )}
        </ul>
        <p class="managed-capability-note">
          Capabilities reflect consented scopes. Push, approval and webhook
          operations are not tested until first use.
          ${status.state === 'disconnected' ? 'Reconnect before using these capabilities.' : ''}
        </p>
      </sl-alert>
    `;
  }

  /** Managed tracker edit: status plus reconnect/disconnect, no token fields. */
  renderManagedBitbucketEdit() {
    if (!this.bitbucketCloudOAuthEnabled) {
      return html`
        <sl-alert variant="warning" open class="bitbucket-managed-disabled">
          <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
          <strong>Managed Bitbucket connections are unavailable here.</strong>
          This tracker was connected through a managed provider that is not
          configured on this deployment. Its name and workspace scope can still
          be saved from the stored rules; it cannot test the connection, be
          reconnected, or be converted to a pasted token.
        </sl-alert>
        ${this.renderManagedBitbucketSelection()}
      `;
    }
    const busy = this.managedBusy;
    return html`
      ${this.renderManagedStatus()}
      <div
        class="managed-actions"
        style="display:flex; gap:0.5rem; margin-bottom:1rem;"
      >
        <sl-button
          size="small"
          name="bitbucket-reconnect"
          .loading=${busy}
          ?disabled=${busy}
          @click=${this.guided ? () => this.previewScope('reconnect') : this.startBitbucketReconnect}
        >
          <sl-icon slot="prefix" name="arrow-repeat"></sl-icon>
          Reconnect
        </sl-button>
        <sl-button
          size="small"
          variant="danger"
          outline
          name="bitbucket-disconnect"
          .loading=${busy}
          ?disabled=${busy || this.managedStatus?.state === 'disconnected'}
          @click=${this.disconnectBitbucket}
        >
          <sl-icon slot="prefix" name="plug"></sl-icon>
          Disconnect
        </sl-button>
      </div>
      ${this.renderManagedBitbucketSelection()}
    `;
  }

  /** Workspace and repository choices from the server-held grant. */
  renderManagedBitbucketSelection() {
    const workspaces = this.managedDiscovery?.workspaces ?? [];
    const repositories = this.managedDiscovery?.repositories ?? null;
    return html`
      ${
        workspaces.length > 0
          ? html`
              <sl-select
                label="Workspace"
                name="bitbucket_managed_workspace"
                .value=${this.managedWorkspace}
                help-text="Accessible to the authorizing actor. Selection limits Preloop, not the token."
                @sl-change=${(e: any) => {
                  this.managedWorkspace = e.target.value;
                  this.managedRepository = '';
                  void this.loadManagedRepositories(e.target.value);
                }}
              >
                ${workspaces.map(
                  (ws) => html`
                    <sl-option value=${ws.slug}
                      >${ws.name || ws.slug}</sl-option
                    >
                  `
                )}
              </sl-select>
            `
          : html`
              <sl-input
                label="Workspace"
                name="bitbucket_managed_workspace"
                .value=${this.managedWorkspace}
                @sl-change=${(e: any) => {
                  this.managedWorkspace = e.target.value;
                  this.managedRepository = '';
                  if (this.bitbucketCloudOAuthEnabled) {
                    void this.loadManagedRepositories(e.target.value);
                  }
                }}
                help-text="The workspace ID from bitbucket.org/<workspace>."
                required
              ></sl-input>
            `
      }
      <sl-select
        label="Repository"
        name="bitbucket_managed_repository"
        .value=${this.managedRepository}
        clearable
        ?disabled=${this.managedRepositoriesState !== 'loaded' || !repositories?.length}
        help-text=${
          this.managedRepositoriesState === 'loading'
            ? 'Loading accessible repositories…'
            : this.managedRepositoriesState === 'failed'
              ? 'Repository discovery failed. Retry to choose a repository.'
              : this.managedRepositoriesState === 'loaded' &&
                  !repositories?.length
                ? 'No accessible repositories in this workspace.'
                : !this.managedWorkspace
                  ? 'Select a workspace to list its repositories.'
                  : 'Optional: limit the tracker to one accessible repository.'
        }
        @sl-change=${(e: any) => (this.managedRepository = e.target.value ?? '')}
      >
        ${(repositories ?? []).map(
          (repo) =>
            html`<sl-option value=${repo.slug}
              >${repo.full_name || repo.slug}</sl-option
            >`
        )}
      </sl-select>
      ${
        this.managedRepositoriesState === 'failed'
          ? html`<p role="alert">${this.managedRepositoriesError}</p>
              <sl-button
                name="bitbucket-repositories-retry"
                size="small"
                @click=${() => this.loadManagedRepositories(this.managedWorkspace)}
                >Retry repositories</sl-button
              >`
          : ''
      }
    `;
  }

  /** Managed completion for a new tracker: actor, selection, no token. */
  renderManagedBitbucketCompletion() {
    return html`
      ${this.renderManagedStatus()} ${this.renderManagedBitbucketSelection()}
    `;
  }

  private jiraStateLabel(state: api.JiraConnectionState): {
    text: string;
    variant: string;
  } {
    switch (state) {
      case 'connected':
        return { text: 'Connected', variant: 'success' };
      case 'site_required':
        return { text: 'Choose a Jira site', variant: 'warning' };
      case 'reconnect_required':
        return { text: 'Reconnect required', variant: 'danger' };
      case 'disconnected':
        return { text: 'Disconnected', variant: 'neutral' };
      case 'unavailable':
        return { text: 'Provider unavailable', variant: 'warning' };
      default:
        return { text: 'Not managed', variant: 'neutral' };
    }
  }

  /** Sanitized managed Jira status: actor, site, expiry. */
  renderJiraStatus() {
    const status = this.jiraStatus;
    if (!status) {
      return html`<p class="jira-managed-status-pending">
        Reading the Jira connection status...
      </p>`;
    }
    const state = this.jiraStateLabel(status.state);
    const actor = status.actor?.name || 'unknown actor';
    const expiry = status.expires_at
      ? parseUTCDate(status.expires_at).toLocaleString()
      : 'reported by the provider when connected';
    return html`
      <sl-alert
        variant=${state.variant as any}
        open
        class="jira-managed-status"
        data-state=${status.state}
      >
        <sl-icon slot="icon" name="shield-lock"></sl-icon>
        <strong>${state.text}.</strong>
        Managed Jira Cloud connection authorized by
        <strong class="managed-actor">${actor}</strong>${
          status.site_url
            ? html` for
                <strong class="jira-site"
                  >${status.site_name || status.site_url}</strong
                >`
            : ''
        }.
        ${
          status.reconnect_reason
            ? html`<span class="managed-reason">
                (${status.reconnect_reason})</span
              >`
            : ''
        }
        <div class="managed-expiry">
          Access token expiry: <span>${expiry}</span>. Renewed automatically by
          the provider service; there is no date to enter.
        </div>
      </sl-alert>
    `;
  }

  /** Site picker shown when the grant can see several Jira sites. */
  renderJiraSitePicker() {
    if (
      this.jiraSites.length < 2 &&
      this.jiraStatus?.state !== 'site_required'
    ) {
      return '';
    }
    return html`
      <sl-select
        label="Jira site"
        name="jira_managed_site"
        .value=${this.jiraSiteId}
        help-text="This Atlassian account can access several sites. Preloop acts on the one you choose."
        @sl-change=${(e: any) => (this.jiraSiteId = e.target.value)}
      >
        ${this.jiraSites.map(
          (site) => html`
            <sl-option value=${site.id}>${site.name || site.url}</sl-option>
          `
        )}
      </sl-select>
    `;
  }

  /** Managed Jira edit or completion, or Connect Jira with the token form collapsed. */
  renderJiraConnectFields() {
    if (this.isManagedJira && this.tracker && !this.jiraCloudOAuthEnabled) {
      return html`
        <sl-alert variant="warning" open class="jira-managed-disabled">
          <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
          <strong>Managed Jira connections are unavailable here.</strong>
          This tracker was connected through a managed provider that is not
          configured on this deployment. Its name and scope can still be saved
          from the stored rules; it cannot test the connection, be reconnected,
          or be converted to a pasted token.
        </sl-alert>
      `;
    }
    if (this.isManagedJira || this.jiraConnectHandle) {
      const busy = this.managedBusy;
      return html`
        ${this.renderJiraStatus()} ${this.renderJiraSitePicker()}
        ${
          this.tracker
            ? html`
                <div
                  class="managed-actions"
                  style="display:flex; gap:0.5rem; margin-bottom:1rem;"
                >
                  <sl-button
                    size="small"
                    name="jira-reconnect"
                    .loading=${busy}
                    ?disabled=${busy}
                    @click=${this.guided ? () => this.previewScope('reconnect') : this.startJiraReconnect}
                  >
                    <sl-icon slot="prefix" name="arrow-repeat"></sl-icon>
                    Reconnect
                  </sl-button>
                  <sl-button
                    size="small"
                    variant="danger"
                    outline
                    name="jira-disconnect"
                    .loading=${busy}
                    ?disabled=${busy || this.jiraStatus?.state === 'disconnected'}
                    @click=${this.disconnectJira}
                  >
                    <sl-icon slot="prefix" name="plug"></sl-icon>
                    Disconnect
                  </sl-button>
                </div>
              `
            : ''
        }
      `;
    }
    return html`
      <div style="margin-bottom: 1rem;">
        <sl-button
          variant="primary"
          size="large"
          name="jira-connect"
          style="width: 100%;"
          .loading=${this.managedBusy}
          @click=${this.startJiraConnect}
        >
          <sl-icon slot="prefix" name="shield-lock"></sl-icon>
          Connect Jira
        </sl-button>
        <p
          style="text-align: center; margin: 0.75rem 0 0.5rem 0; color: var(--console-meta-color); font-size: var(--sl-font-size-small);"
        >
          Recommended: Atlassian consent with automatic token renewal and
          webhooks
        </p>
      </div>
      <details class="jira-manual-fallback" style="margin-bottom: 1rem;">
        <summary
          style="cursor: pointer; color: var(--sl-color-neutral-600); font-size: var(--sl-font-size-small);"
        >
          Use an API token instead (not renewed automatically)
        </summary>
        <sl-input
          label="URL"
          name="url"
          .value=${this.trackerUrl}
          @sl-input=${(e: any) => (this.trackerUrl = e.target.value)}
          placeholder="e.g., https://your-site.atlassian.net"
        ></sl-input>
        <sl-input
          label="Jira Username"
          name="username"
          .value=${this.trackerUsername}
          @sl-input=${(e: any) => (this.trackerUsername = e.target.value)}
        ></sl-input>
        <sl-input
          type="password"
          password-toggle
          label="API key"
          name="api_key"
          .value=${this.trackerToken}
          @sl-input=${(e: any) => (this.trackerToken = e.target.value)}
        ></sl-input>
      </details>
    `;
  }

  /** Bitbucket Cloud settings: workspace, token kind and git identity. */
  renderBitbucketFields() {
    if (this.isManagedBitbucket && this.tracker) {
      return this.renderManagedBitbucketEdit();
    }
    if (this.isManagedBitbucket || this.bitbucketConnectHandle) {
      return this.renderManagedBitbucketCompletion();
    }
    const manualFields = this.renderBitbucketManualFields();
    if (!this.bitbucketCloudOAuthEnabled || this.tracker) {
      return manualFields;
    }
    return html`
      <div style="margin-bottom: 1rem;">
        <sl-button
          variant="primary"
          size="large"
          name="bitbucket-connect"
          style="width: 100%;"
          .loading=${this.managedBusy}
          @click=${this.startBitbucketConnect}
        >
          <sl-icon slot="prefix" name="shield-lock"></sl-icon>
          Connect Bitbucket
        </sl-button>
        <p
          style="text-align: center; margin: 0.75rem 0 0.5rem 0; color: var(--console-meta-color); font-size: var(--sl-font-size-small);"
        >
          Recommended: browser consent with automatic token renewal
        </p>
      </div>
      <details class="bitbucket-manual-fallback" style="margin-bottom: 1rem;">
        <summary
          style="cursor: pointer; color: var(--sl-color-neutral-600); font-size: var(--sl-font-size-small);"
        >
          Or paste a token instead (not renewed automatically)
        </summary>
        ${manualFields}
        <sl-input
          type="password"
          label="API Key"
          name="api_key"
          .value=${this.trackerToken}
          @sl-input=${(e: any) => (this.trackerToken = e.target.value)}
        ></sl-input>
      </details>
    `;
  }

  /** Pasted-token Bitbucket Cloud fields (unmanaged). */
  renderBitbucketManualFields() {
    const isAccessToken =
      this.bitbucketAuthType === 'api_token' &&
      this.bitbucketTokenKind === 'access_token';
    return html`
      <sl-input
        label="Workspace"
        name="bitbucket_workspace"
        .value=${this.bitbucketWorkspace}
        @sl-input=${(e: any) => (this.bitbucketWorkspace = e.target.value)}
        help-text="The workspace ID from bitbucket.org/<workspace>."
        required
      ></sl-input>
      <sl-select
        label="Authentication"
        name="bitbucket_auth_type"
        .value=${this.bitbucketAuthType}
        ?disabled=${!!this.tracker}
        @sl-change=${(e: any) => (this.bitbucketAuthType = e.target.value)}
      >
        <sl-option value="api_token">API token or access token</sl-option>
        <sl-option value="oauth_token">OAuth access token</sl-option>
      </sl-select>
      ${
        this.bitbucketAuthType === 'api_token'
          ? html`
              <sl-select
                label="Token kind"
                name="bitbucket_token_kind"
                .value=${this.bitbucketTokenKind}
                @sl-change=${(e: any) =>
                  (this.bitbucketTokenKind = e.target.value)}
                help-text="App passwords are not accepted. Create an API token with Bitbucket scopes instead."
              >
                <sl-option value="api_token">Personal API token</sl-option>
                <sl-option value="access_token"
                  >Repository access token</sl-option
                >
              </sl-select>
            `
          : ''
      }
      <sl-input
        label="Repository"
        name="bitbucket_repository"
        .value=${this.bitbucketRepository}
        @sl-input=${(e: any) => (this.bitbucketRepository = e.target.value)}
        help-text=${
          isAccessToken
            ? 'Required: a repository access token works on one repository.'
            : 'Optional: limit the tracker to one repository slug.'
        }
        ?required=${isAccessToken}
      ></sl-input>
      ${
        this.bitbucketAuthType === 'api_token' && !isAccessToken
          ? html`
              <sl-input
                label="Atlassian account email"
                name="bitbucket_email"
                type="email"
                .value=${this.bitbucketEmail}
                @sl-input=${(e: any) => (this.bitbucketEmail = e.target.value)}
                help-text="Used only for the REST API Basic auth fallback. Never used for git."
              ></sl-input>
              <sl-input
                label="Bitbucket username"
                name="bitbucket_username"
                .value=${this.trackerUsername ?? ''}
                @sl-input=${(e: any) => (this.trackerUsername = e.target.value)}
                help-text="Used as the git username for clones and pushes. Leave empty to use x-bitbucket-api-token-auth."
              ></sl-input>
            `
          : ''
      }
      <sl-input
        label="Token expires on"
        name="token_expires_at"
        type="date"
        .value=${this.tokenExpiresAt}
        @sl-input=${(e: any) => (this.tokenExpiresAt = e.target.value)}
        help-text="Optional. Preloop warns 14 days before the token expires."
      ></sl-input>
    `;
  }

  /** Connection details sent for a Bitbucket tracker. */
  bitbucketConnectionDetails(): Record<string, string> {
    if (this.isManagedBitbucket) {
      // Managed grants carry no token kind, email or manual expiry; the
      // provider service owns the rest of the connection metadata.
      const managed: Record<string, string> = {
        workspace: (this.managedWorkspace || this.bitbucketWorkspace).trim(),
      };
      const repository = (
        this.managedRepository || this.bitbucketRepository
      ).trim();
      if (repository) {
        managed.repository = repository;
      }
      return managed;
    }
    const details: Record<string, string> = {
      workspace: this.bitbucketWorkspace.trim(),
    };
    if (this.bitbucketAuthType === 'api_token') {
      details.token_kind = this.bitbucketTokenKind;
    }
    if (this.bitbucketRepository.trim()) {
      details.repository = this.bitbucketRepository.trim();
    }
    const usesPersonalToken =
      this.bitbucketAuthType === 'api_token' &&
      this.bitbucketTokenKind === 'api_token';
    if (usesPersonalToken && this.bitbucketEmail.trim()) {
      details.email = this.bitbucketEmail.trim();
    }
    if (usesPersonalToken && this.trackerUsername?.trim()) {
      details.username = this.trackerUsername.trim();
    }
    if (this.tokenExpiresAt) {
      details.token_expires_at = this.tokenExpiresAt;
    }
    return details;
  }

  /** Extra options for the test and project-listing endpoints. */
  private connectionOptions(): api.TrackerConnectionOptions {
    if (this.isBitbucketDc) {
      return {
        connectionDetails: this.bitbucketDcConnectionDetails(),
        authType: 'api_token',
      };
    }
    if (this.isAzureDevOps) {
      return {
        connectionDetails: { ...this.azureDevOpsConnectionDetails() },
        authType: 'api_token',
      };
    }
    if (this.trackerType !== 'bitbucket') {
      return {};
    }
    return {
      connectionDetails: this.bitbucketConnectionDetails(),
      authType: this.bitbucketAuthType,
    };
  }

  /**
   * Resolve the Data Center form into the canonical instance URL and
   * connection details, surfacing validation problems as the form error.
   * Returns null (with `errorMessage` set) when the form cannot be submitted.
   */
  private prepareBitbucketDc(): BitbucketDcConnectionDetails | null {
    if (this.isBitbucketDcEditBlocked) {
      this.errorMessage =
        'Bitbucket Data Center is disabled on this deployment. Ask an administrator to enable the bitbucket_dc capability before editing this tracker.';
      return null;
    }
    if (!this.tracker && !this.trackerToken.trim()) {
      this.errorMessage = 'Enter a personal access token to continue.';
      return null;
    }
    try {
      const details = this.bitbucketDcConnectionDetails();
      this.trackerUrl = details.instance_url;
      return details;
    } catch (error: any) {
      this.errorMessage = this.guided
        ? 'We could not verify this connection. Check this host and sign-in.'
        : error.message;
      return null;
    }
  }

  /**
   * Render the project items of one organization. Bitbucket repositories are
   * grouped under their Bitbucket project; other trackers stay flat.
   */
  renderProjectItems(orgId: string, projects: any[]) {
    const item = (proj: any) => html`
      <sl-tree-item
        value="${proj.id}"
        ?selected=${this.selectedProjects[orgId]?.[proj.id]}
      >
        ${proj.name}
      </sl-tree-item>
    `;
    const organization = this.orgs.find((org) => org.id === orgId)?.name;
    const groups = groupProjectsByGroup(projects, organization);
    if (groups.length <= 1 && !groups[0]?.name) {
      return projects.map(item);
    }
    return groups.map(
      (group) => html`
        <div
          class="project-group"
          slot="children"
          data-group=${group.name || 'other'}
        >
          ${group.name || 'No project'}
        </div>
        ${group.projects.map(item)}
      `
    );
  }

  renderStep2() {
    if (this.managedOfflineEdit) {
      const rules = this.tracker?.scope_rules ?? [];
      return html`
        <h2>Configure Project Scope</h2>
        <sl-alert variant="neutral" open class="managed-offline-scope">
          <sl-icon slot="icon" name="lock"></sl-icon>
          <strong>Scope is kept as stored.</strong> The managed provider is not
          configured on this deployment, so repositories cannot be listed and
          the ${rules.length} stored scope rule${rules.length === 1 ? '' : 's'}
          below are left unchanged by Save. Enable the provider to change them.
        </sl-alert>
        <ul class="managed-offline-rules">
          ${rules.map(
            (rule: any) => html`
              <li>
                ${rule.rule_type} ${rule.scope_type}
                <code>${rule.identifier}</code>
              </li>
            `
          )}
        </ul>
      `;
    }
    return html`
      <h2>Configure Project Scope</h2>
      <div>
        <sl-checkbox
          .checked=${this.areAllProjectsSelected}
          @sl-change=${this.toggleSelectAll}
          class="select-all"
        >
          Select All
        </sl-checkbox>
      </div>
      ${this.renderOrgTree()}
      <div>
        <sl-checkbox
          .checked=${this.includeFutureProjects}
          @sl-change=${(e: any) =>
            (this.includeFutureProjects = e.target.checked)}
          class="include-future"
        >
          Include future projects
        </sl-checkbox>
      </div>
    `;
  }

  renderOrgTree() {
    // For GitHub App auth, orgs represent installations - no expandable projects
    const isGitHubApp = this.authMethod === 'github_app';

    const failedOrgs = isGitHubApp
      ? []
      : this.orgs.filter(
          (org: any) => this.projectLoadState[org.id] === 'failed'
        );
    return html`
      <sl-tree
        selection="multiple"
        @sl-selection-change=${this.handleSelectionChange}
      >
        ${this.orgs.map(
          (org: any) => html`
            <sl-tree-item
              value="${org.id}"
              ?selected=${this.selectedOrgs[org.id]}
              ?lazy=${
                !isGitHubApp &&
                !this.projects[org.id] &&
                this.projectLoadState[org.id] !== 'failed'
              }
              ?loading=${this.projectLoadState[org.id] === 'loading'}
              ?expanded=${!isGitHubApp && this.selectedOrgs[org.id]}
              @sl-lazy-load=${(e: { target: SlTreeItem }) =>
                this.loadProjects(org.id, e.target)}
            >
              ${org.name}
              ${
                !isGitHubApp && this.projects[org.id]
                  ? this.renderProjectItems(org.id, this.projects[org.id])
                  : ''
              }
            </sl-tree-item>
          `
        )}
      </sl-tree>
      ${failedOrgs.map(
        (org: any) => html`
          <div class="project-load-error error" data-org-id="${org.id}">
            Could not list projects for ${org.name}:
            ${this.projectLoadErrors[org.id]}
            <sl-button
              size="small"
              class="retry-projects"
              @click=${() => this.retryProjects(org.id)}
            >
              Retry
            </sl-button>
          </div>
        `
      )}
    `;
  }

  /** Explicit user retry of one failed org listing: exactly one request. */
  retryProjects(orgId: string) {
    if (this.projectLoadState[orgId] !== 'failed') {
      return Promise.resolve();
    }
    return this.loadProjects(orgId, undefined, { retry: true });
  }

  async testConnection() {
    if (this.guided && (!this.opened || !this.isConnected)) return;
    if (
      this.guided &&
      this.pendingBinding &&
      (this.binding !== this.pendingBinding || this.step !== 1)
    ) {
      await this.previewScope('bind');
      return;
    }
    this.isLoading = true;
    this.errorMessage = '';

    // For GitHub with GitHub App configured but no auth chosen yet, show error
    if (
      this.trackerType === 'github' &&
      !this.selfHosted &&
      this.githubAppConfigured &&
      !this.tracker &&
      !this.githubInstallationId &&
      !this.trackerToken
    ) {
      this.isLoading = false;
      this.errorMessage =
        'Please connect with GitHub or enter an API token to continue.';
      return;
    }

    // Data Center: validate the form before the PAT leaves the browser.
    if (this.isBitbucketDc && !this.prepareBitbucketDc()) {
      this.isLoading = false;
      return;
    }
    if (this.isAzureDevOps && !this.prepareAzureDevOps()) {
      this.isLoading = false;
      return;
    }

    // A pasted token is never required for a managed Bitbucket grant.
    if (
      this.trackerType === 'bitbucket' &&
      !this.isManagedBitbucket &&
      this.bitbucketCloudOAuthEnabled &&
      !this.tracker &&
      !this.trackerToken
    ) {
      this.isLoading = false;
      this.errorMessage =
        'Connect Bitbucket, or expand the pasted-token option and enter a token.';
      return;
    }

    if (
      this.trackerType === 'jira' &&
      this.offersJiraConnect &&
      !this.isManagedJira &&
      !this.jiraConnectHandle &&
      !this.trackerToken
    ) {
      this.isLoading = false;
      this.errorMessage =
        'Connect Jira, or expand the API token option and enter a token.';
      return;
    }

    try {
      if (this.isManagedJira && this.tracker && !this.jiraCloudOAuthEnabled) {
        // Provider unavailable: edit the stored scope offline, as for Bitbucket.
        this.seedScopeFromExistingRules();
        return;
      }
      if (this.isManagedJira) {
        await this.bindJiraSiteAndPreview();
        return;
      }
      if (
        this.isManagedBitbucket &&
        this.tracker &&
        !this.bitbucketCloudOAuthEnabled
      ) {
        // Provider unavailable on this deployment: the binding and preview
        // endpoints cannot answer, so the existing scope is edited offline
        // from the tracker's own rules. Nothing is bound or resolved.
        this.seedScopeFromExistingRules();
        return;
      }
      if (this.isManagedBitbucket) {
        // Managed grant: bind the selection (or keep it on edit) and reuse
        // the scope preview through the tracker id. No token leaves the row.
        await this.bindManagedSelectionAndPreview();
        return;
      }
      if (this.isEditingAppTracker) {
        // Editing an App tracker: the backend resolves the tracker's own
        // installation from the tracker id and lists the owners it can see,
        // so the scope tree only offers ids that match its scope rules.
        const response = await this._api.validateTrackerToken(
          this.trackerType,
          'unchanged',
          this.trackerUrl,
          this.trackerUsername,
          this.tracker.id
        );
        if (!response.success) {
          this.errorMessage = this.guided
            ? 'Check this host and sign-in.'
            : response.message.split('\n')[0];
          return;
        }
        if (!response.orgs || response.orgs.length === 0) {
          // An empty tree would let Save write scope_rules: [] and wipe the
          // tracker's scope. Keep the existing rules and explain instead.
          this.errorMessage =
            'This installation has no accessible repositories; grant the App access on GitHub first.';
          return;
        }
        this.orgs = response.orgs;
        this.step = 2;
        return;
      }

      // For GitHub App auth, complete the installation and save directly
      // Users already select org/repo access during GitHub App installation
      if (this.authMethod === 'github_app' && this.githubInstallationId) {
        // Complete the installation to associate it with the account
        await this._api.completeGitHubInstallation({
          installation_id: this.githubInstallationId,
        });

        // One tracker is bound to one installation: scope it to that
        // installation's owner only, not to every installation on the account.
        const installations = await this._api.getGitHubInstallations();
        const bound = installations.filter(
          (inst) =>
            String(inst.installation_id) === String(this.githubInstallationId)
        );
        if (bound.length === 0) {
          this.errorMessage = `GitHub App installation ${this.githubInstallationId} is not registered on this account.`;
          return;
        }
        // Use target_id (GitHub org/user ID) as the identifier for scope rules
        this.orgs = bound.map((inst) => ({
          id: String(inst.target_id),
          name: inst.target_login,
          type: inst.target_type,
        }));

        // Auto-select the installation owner (user already selected access during GitHub App setup)
        this.selectedOrgs = {};
        for (const org of this.orgs) {
          this.selectedOrgs[org.id] = true;
        }

        if (this.guided) {
          this.step = 2;
          return;
        }
        await this.handleSave();
      } else {
        // Standard API token flow
        const response = await this._api.validateTrackerToken(
          this.trackerType,
          this.trackerToken,
          this.trackerUrl,
          this.trackerUsername,
          this.tracker?.id,
          this.connectionOptions()
        );
        if (!response.success) {
          this.errorMessage = this.guided
            ? 'Check this host and sign-in.'
            : response.message.split('\n')[0];
          return;
        }
        this.orgs = response.orgs;
        this.step = 2;
      }
    } catch (error: any) {
      this.errorMessage = this.guided
        ? 'We could not verify this connection. Check this host and sign-in.'
        : error.message;
    } finally {
      this.isLoading = false;
    }
  }

  async loadProjects(
    orgId: string,
    item?: SlTreeItem,
    { retry = false }: { retry?: boolean } = {}
  ) {
    const resetItem = () => {
      if (item) {
        item.loading = false;
        item.lazy = false;
      }
    };
    const state = this.projectLoadState[orgId];
    if (
      this.projects[orgId] ||
      state === 'loading' ||
      (state === 'failed' && !retry)
    ) {
      // Already loaded, in flight, or failed (only Retry re-fires a failure).
      if (state !== 'loading') {
        resetItem();
      }
      return;
    }
    if (!this.guided && this.authMethod === 'github_app') {
      return;
    }
    this.projectLoadState = { ...this.projectLoadState, [orgId]: 'loading' };
    const { [orgId]: _cleared, ...otherErrors } = this.projectLoadErrors;
    this.projectLoadErrors = otherErrors;
    this.isLoading = true;
    if (item) {
      item.loading = true;
    }
    try {
      const projects = this.guided
        ? await this.scopedProjects(orgId)
        : await this._api.listProjectsForOrg(
            this.trackerType,
            this.trackerToken,
            orgId,
            this.trackerUrl,
            this.trackerUsername,
            this.tracker?.id ??
              (this.isManagedBitbucket ? this.managedTrackerId : undefined) ??
              (this.isManagedJira ? this.jiraManagedTrackerId : undefined),
            this.connectionOptions()
          );
      if (this.guided && (!this.opened || !this.isConnected)) return;
      this.projects = { ...this.projects, [orgId]: projects };
      this.projectLoadState = { ...this.projectLoadState, [orgId]: 'loaded' };
      if (this.selectedOrgs[orgId]) {
        if (!this.includeFutureProjects) {
          this.selectedProjects[orgId] = projects.reduce(
            (acc: Record<string, boolean>, proj: any) => {
              acc[proj.id] =
                this.tracker?.scope_rules.some(
                  (rule: any) =>
                    rule.rule_type === 'INCLUDE' &&
                    rule.scope_type === 'PROJECT' &&
                    this.projectMatchesScopeIdentifier(proj, rule.identifier)
                ) ?? false;
              return acc;
            },
            {} as Record<string, boolean>
          );
        } else {
          this.selectedProjects[orgId] = projects.reduce(
            (acc: Record<string, boolean>, proj: any) => {
              acc[proj.id] = !this.tracker?.scope_rules.some(
                (rule: any) =>
                  rule.rule_type === 'EXCLUDE' &&
                  rule.scope_type === 'PROJECT' &&
                  this.projectMatchesScopeIdentifier(proj, rule.identifier)
              );
              return acc;
            },
            {} as Record<string, boolean>
          );
        }
      }
      if (this.guided && !this.tracker && this.requestedProject) {
        const match = projects.find(
          (p: { id: string; readable?: boolean }) =>
            p.readable !== false &&
            this.projectMatchesScopeIdentifier(p, this.requestedProject)
        );
        if (match) {
          this.selectedOrgs = { ...this.selectedOrgs, [orgId]: true };
          this.selectedProjects = {
            ...this.selectedProjects,
            [orgId]: { [match.id]: true },
          };
        }
      }
    } catch (error: any) {
      this.projectLoadState = { ...this.projectLoadState, [orgId]: 'failed' };
      this.projectLoadErrors = {
        ...this.projectLoadErrors,
        [orgId]: error?.message || 'Request failed',
      };
    } finally {
      this.isLoading = Object.values(this.projectLoadState).includes('loading');
      if (item) {
        item.loading = false;
        item.lazy = false;
      }
      this.requestUpdate();
    }
  }

  handleSelectionChange(event: CustomEvent) {
    const selectedItems = event.detail.selection as SlTreeItem[];
    const newSelectedOrgs: Record<string, boolean> = {};
    const newSelectedProjects: Record<string, Record<string, boolean>> = {};
    // Initialize projects map
    this.orgs.forEach((org) => {
      newSelectedProjects[org.id] = {};
    });

    selectedItems.forEach((item) => {
      const value = item.getAttribute('value');
      if (!value) return;
      const org = item.parentElement?.getAttribute('value');
      if (!org) {
        // Top-level item: an organization without project children
        // (GitHub App trackers scope at the installation owner level).
        if (value in newSelectedProjects) {
          newSelectedOrgs[value] = true;
        }
        return;
      }
      newSelectedOrgs[org] = true;
      newSelectedProjects[org][value] = true;
    });

    this.selectedOrgs = newSelectedOrgs;
    this.selectedProjects = newSelectedProjects;
    this.updateSelectAllState();
  }

  async toggleSelectAll() {
    this.areAllProjectsSelected = !this.areAllProjectsSelected;

    if (this.areAllProjectsSelected) {
      this.isLoading = true;
      const promises = this.orgs
        .filter((org) => !this.projects[org.id])
        .map((org) => this.loadProjects(org.id));
      await Promise.all(promises);
      this.isLoading = false;
    }

    const newSelectedOrgs: Record<string, boolean> = {};
    const newSelectedProjects: Record<string, Record<string, boolean>> = {};

    this.orgs.forEach((org) => {
      newSelectedOrgs[org.id] = this.areAllProjectsSelected;
      newSelectedProjects[org.id] = {};
      if (this.projects[org.id]) {
        this.projects[org.id].forEach((proj) => {
          newSelectedProjects[org.id][proj.id] = this.areAllProjectsSelected;
        });
      }
    });

    this.selectedOrgs = newSelectedOrgs;
    this.selectedProjects = newSelectedProjects;
    this.requestUpdate();
  }

  updateSelectAllState() {
    // Only consider loaded projects for the "Select All" state
    const loadedProjects = this.orgs
      .filter((org) => this.projects[org.id])
      .flatMap((org) => this.projects[org.id]);

    if (loadedProjects.length === 0) {
      this.areAllProjectsSelected = false;
      return;
    }

    let allSelected = true;
    for (const org of this.orgs) {
      if (this.projects[org.id]) {
        for (const proj of this.projects[org.id]) {
          if (!this.selectedProjects[org.id]?.[proj.id]) {
            allSelected = false;
            break;
          }
        }
      }
      if (!allSelected) break;
    }
    this.areAllProjectsSelected = allSelected;
  }

  private projectScopeIdentifier(project: {
    id: string;
    identifier?: string;
  }): string {
    // Jira keys can change; its persisted project identity is the numeric ID.
    return String(
      this.trackerType === 'jira'
        ? project.id
        : (project.identifier ?? project.id)
    );
  }

  private projectMatchesScopeIdentifier(
    project: { id: string; identifier?: string; key?: string },
    identifier: string
  ): boolean {
    return (
      String(identifier) === this.projectScopeIdentifier(project) ||
      (this.trackerType === 'jira' &&
        project.key !== undefined &&
        String(identifier) === String(project.key))
    );
  }

  async handleSave() {
    this.isLoading = true;
    this.errorMessage = '';
    let bitbucketDcDetails: BitbucketDcConnectionDetails | null = null;
    if (this.isBitbucketDc) {
      bitbucketDcDetails = this.prepareBitbucketDc();
      if (!bitbucketDcDetails) {
        this.isLoading = false;
        return;
      }
    }
    let azureDevOpsDetails: AzureDevOpsConnectionDetails | null = null;
    if (this.isAzureDevOps) {
      azureDevOpsDetails = this.prepareAzureDevOps();
      if (!azureDevOpsDetails) {
        this.isLoading = false;
        return;
      }
    }
    // An org whose listing failed has no project selection; saving it would
    // silently widen a project-level scope to the whole organization.
    const unlisted = this.orgs.filter(
      (org: any) =>
        this.selectedOrgs[org.id] && this.projectLoadState[org.id] === 'failed'
    );
    if (unlisted.length > 0) {
      this.errorMessage = `Projects for ${unlisted
        .map((org: any) => org.name)
        .join(', ')} could not be listed. Retry, or deselect ${
        unlisted.length > 1 ? 'them' : 'it'
      } before saving.`;
      this.isLoading = false;
      return;
    }
    const hasSelection = this.orgs.some(
      (org) =>
        this.selectedOrgs[org.id] &&
        (this.includeFutureProjects ||
          this.authMethod === 'github_app' ||
          Object.values(this.selectedProjects[org.id] || {}).some(Boolean))
    );
    if (!this.managedOfflineEdit && !hasSelection) {
      this.errorMessage =
        'Select at least one organization or repository before saving.';
      this.isLoading = false;
      return;
    }
    const scopeRules = this.buildRules();

    const connectionDetails: Record<string, unknown> = bitbucketDcDetails
      ? bitbucketDcDetails
      : azureDevOpsDetails
        ? { ...azureDevOpsDetails }
        : this.trackerType === 'bitbucket'
          ? this.bitbucketConnectionDetails()
          : {
              username: this.trackerUsername,
            };
    const trackerData: any = {
      name: this.trackerName,
      type: this.trackerType,
      url: this.trackerUrl,
      scope_rules: scopeRules,
      // Updates persist connection_details. config is the legacy key.
      // Send both while older servers still read config.
      config: connectionDetails,
      connection_details: connectionDetails,
    };
    if (this.trackerType === 'linear' && this.tracker && this.linearSecret)
      trackerData.linear_webhook_secret = this.linearSecret;
    if (this.managedOfflineEdit) {
      // The project list behind the stored EXCLUDE/PROJECT rules could not
      // be read, so the rules cannot be rebuilt. Omitting the key keeps the
      // server from replacing them (update_tracker only touches scope_rules
      // when present).
      delete trackerData.scope_rules;
    }

    // Add auth-specific fields
    if (this.authMethod === 'github_app') {
      trackerData.auth_type = 'github_app';
      // No API key needed for GitHub App auth. On edit the tracker keeps its
      // existing installation binding, so only new trackers send the id.
      if (!this.tracker && this.githubInstallationId) {
        trackerData.github_installation_id = this.githubInstallationId;
      }
    } else {
      trackerData.auth_type = 'api_token';
      trackerData.api_key = this.trackerToken;
    }
    if (this.trackerType === 'bitbucket') {
      trackerData.url = BITBUCKET_WEB_URL;
      trackerData.auth_type = this.bitbucketAuthType;
    }
    if (this.isManagedBitbucket) {
      // The managed tracker already exists (created by the consent
      // completion). Only name, scope and selection are saved; the grant and
      // its auth mode are never touched from here.
      trackerData.auth_type = 'managed_oauth';
      trackerData.api_key = 'unchanged';
    }
    if (this.isManagedJira) {
      // The managed Jira tracker already exists (created by the consent
      // completion). The site binding is pinned server-side; only name and
      // scope are saved, never a username or token.
      trackerData.auth_type = 'managed_oauth';
      trackerData.api_key = 'unchanged';
      trackerData.config = {};
      trackerData.connection_details = {};
      // The row URL is the grant's canonical instance (the Atlassian API
      // gateway), owned by the provider; links use connection_details.site_url.
      delete trackerData.url;
    }
    if (bitbucketDcDetails) {
      // The tracker URL is the canonical instance URL (origin plus context
      // path); it must match connection_details.instance_url on the backend.
      // Only manual PAT auth is supported; an untouched token stays
      // 'unchanged' so the stored secret is preserved on edit.
      trackerData.url = bitbucketDcDetails.instance_url;
      trackerData.auth_type = 'api_token';
      trackerData.api_key = this.trackerToken;
    }

    if (azureDevOpsDetails) {
      trackerData.url = AZURE_DEVOPS_URL;
      trackerData.auth_type = 'api_token';
      trackerData.api_key = this.trackerToken;
    }

    try {
      if (this.guided) {
        if (!(await this.confirmScope()) || !this.opened || !this.isConnected)
          return;
        if (this.managedOfflineEdit) {
          delete trackerData.config;
          delete trackerData.connection_details;
          delete trackerData.url;
        } else if (this.trackerType !== 'linear') {
          trackerData.repository_hooks = true;
          trackerData.meta_data = { repository_hooks: true };
        }
      }
      let response;
      const existingId =
        this.tracker?.id ?? this.managedTrackerId ?? this.jiraManagedTrackerId;
      if (existingId) {
        response = await this._api.updateTracker(existingId, trackerData);
      } else {
        response = await this._api.addTracker(trackerData);
      }

      if (this.guided) {
        if (!this.isConnected || !this.opened) return;
        this.connectedId = response.id || existingId;
        if (!this.connectedId) throw Error('Tracker unavailable');
        this.trackerToken = '';
        this.warningMessages = response.warnings ?? [];
        this.dispatchEvent(
          new CustomEvent(existingId ? 'tracker-updated' : 'tracker-added', {
            detail: {
              tracker: {
                id: this.connectedId,
                unlocked_tool_names: response.unlocked_tool_names,
              },
            },
          })
        );
        this.step = 4;
        await this.verifyTargets();
        return;
      }

      // Check for warnings in response and display them before closing
      if (response?.warnings && response.warnings.length > 0) {
        this.warningMessages = response.warnings;
        this.isLoading = false;
        // Dispatch event but don't close modal yet - let user see the warnings
        this.dispatchEvent(
          new CustomEvent(this.tracker ? 'tracker-updated' : 'tracker-added', {
            detail: { tracker: response, hasWarnings: true },
          })
        );
        return;
      }

      // No warnings - dispatch event and close
      this.dispatchEvent(
        new CustomEvent(this.tracker ? 'tracker-updated' : 'tracker-added', {
          detail: { tracker: response },
        })
      );
      this.closeModal(true);
    } catch (error: any) {
      this.errorMessage = this.guided
        ? 'We could not verify this connection. Check this host and sign-in.'
        : error.message;
    } finally {
      this.isLoading = false;
    }
  }

  closeModal(success = false) {
    if (typeof success !== 'boolean') {
      success = false;
    }
    const event = new CustomEvent('close-modal', {
      bubbles: true,
      composed: true,
      detail: this.guided
        ? {
            success,
            trackerId:
              this.connectedId ||
              this.managedTrackerId ||
              this.jiraStatus?.tracker_id,
            project: this.returnedProject,
          }
        : { success },
    });
    if (this.guided) {
      this.invalidateDraft();
      this.receipts = [];
      this.trackerToken = '';
    }
    this.dispatchEvent(event);
    this.opened = false;
  }
}
