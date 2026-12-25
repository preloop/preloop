import { keyed } from 'lit/directives/keyed.js';
import './tracker-work';
import { canBindRepository } from '../../components/jira-repository-binding';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../console-session';
import { consoleHref } from '../../console-route-aliases';
import { REST_API_PREFIX } from '../../api-path';
import {
  renderTrackerStatus,
  authorizationStatus,
} from '../../utils/tracker-status';
import { ConsoleStatus } from '../../controllers/console-status';
import { tableScrollStyles } from '../../styles/table-scroll';
import { LitElement, html, css, unsafeCSS, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { Router } from '../../router';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '../../components/delivery-report-policy-settings.ts';
import '../../components/azure-devops-webhook-panel.ts';
import '../../components/view-header.ts';
import '../../components/resource-actions.ts';
import '../../components/list-toolbar.ts';
import type { ResourceAction } from '../../components/resource-actions.ts';
import {
  BITBUCKET_CLOUD_OAUTH_FEATURE,
  ApiError,
  JIRA_CLOUD_OAUTH_FEATURE,
  disconnectJira,
  getJiraConnectionStatus,
  startJiraReconnect,
  type JiraConnectionStatus,
  fetchWithAuth,
  getFeatures,
  deleteTracker,
  disconnectBitbucket,
  getBitbucketConnectionStatus,
  listIssues,
  listOrganizations,
  listProjectPullRequests,
  listProjects,
  startBitbucketReconnect,
  syncTracker,
  type BitbucketConnectionStatus,
  type FeaturesResponse,
} from '../../api';
import { openRunPresetDialog } from '../../components/run-preset-dialog';
import type {
  IssueListItem,
  Organization,
  Project,
  PullRequestListItem,
} from '../../types';
import {
  describeTrackerScope,
  groupProjectsByGroup,
  groupProjectsByOrganization,
} from '../../utils/tracker-scope';
import { formatLocalDateTime, formatRelativeTime } from '../../utils/date';
import { confirmDialog } from '../../components/confirm-dialog';
import { trackerKindLabel } from '../../components/tracker-list';
import { getStatusVariant } from '../../utils/verdict';
import { WEBHOOKS_REMOVED } from '../../utils/tracker-status';
import consoleStyles from '../../styles/console-styles.css?inline';
import '../../components/add-tracker-modal';

/** Where the last project read on a tracker is remembered, per session. */
const PROJECT_MEMORY_KEY = 'preloop.tracker.project.';

/** How many projects we will count open issues for to pick a default. */
const OPEN_COUNT_PROBE_LIMIT = 8;

interface TrackerDetail {
  id: string;
  name: string;
  tracker_type: string;
  created: string;
  last_updated: string;
  is_valid: boolean;
  last_validation?: string | null;
  authorization_state?: string | null;
  validation_message?: string;
  url?: string;
  auth_type?: string;
  connection_details?: Record<string, any> | null;
  /**
   * Present when a pasted Jira token cannot register webhooks. The secret
   * is the organization webhook secret, not the API token.
   */
  jira_manual_webhook?: {
    organization_id: string;
    url: string;
    /** Present only for callers who can manage trackers. */
    secret?: string | null;
    events: string[];
  } | null;
  /** When the stored token expires, if recorded (Bitbucket). */
  token_expires_at?: string | null;
  /** 'expired', 'expiring' (within 14 days), 'ok', or null when unknown. */
  token_expiry_status?: 'expired' | 'expiring' | 'ok' | null;
  scope_rules?: Array<{
    scope_type: string;
    rule_type: string;
    identifier: string;
  }>;
}

@customElement('tracker-detail-view')
export class TrackerDetailView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private _tracker: TrackerDetail | null = null;

  @state()
  private _projects: Project[] = [];

  /** Open issues per project, read once to pick the default project. */
  private _openIssueCounts = new Map<string, number>();

  @state()
  private _organizations: Organization[] = [];

  @state()
  private _loading = true;

  @state()
  private _error: string | null = null;

  @state()
  private _editingTracker: TrackerDetail | null = null;

  @state()
  private _features: FeaturesResponse['features'] = {};

  @state()
  private _featuresLoaded = false;

  /** Managed Bitbucket connection status (sanitized, never tokens). */
  @state()
  private _managedStatus: BitbucketConnectionStatus | null = null;

  /** Full-page navigation to the provider consent URL (overridable in tests). */
  private _navigate(url: string): void {
    window.location.href = url;
  }

  @state()
  private _managedBusy = false;

  /** Managed Jira connection status (sanitized, never tokens). */
  @state()
  private _jiraStatus: JiraConnectionStatus | null = null;

  @state()
  private _syncing = false;

  @state()
  private _syncMessage: string | null = null;

  @state()
  private _activeTab: 'projects' | 'issues' | 'pull-requests' = 'projects';

  @state()
  private _selectedProjectId = '';

  /** The project whose Delivery Report policy card is open, if any. */
  @state()
  private _policyProjectId = '';

  @state()
  private _repositoryProjectId = '';

  @state()
  private _issueStatus: 'open' | 'closed' | 'all' = 'open';

  @state()
  private _issueSearch = '';

  @state()
  private _issues: IssueListItem[] = [];

  @state()
  private _issuesTotal = 0;

  @state()
  private _issuesSkip = 0;

  @state()
  private _issuesLoading = false;

  @state()
  private _issuesError: string | null = null;

  @state()
  private _selectedIssueIds: string[] = [];

  @state()
  private _pullRequests: PullRequestListItem[] = [];

  @state()
  private _prsTotal: number | null = null;

  @state()
  private _prsPage = 1;

  @state()
  private _prsHasMore = false;

  @state()
  private _prsLoading = false;

  @state()
  private _prsError: Error | null = null;

  private _trackerId = '';
  private readonly _issuesPageSize = 20;
  private readonly _triageBatchMax = 25;
  private _issuesRequestId = 0;
  private _issueSearchTimer: number | null = null;
  private readonly _prsPageSize = 20;

  static styles = [
    tableScrollStyles,
    [
      unsafeCSS(consoleStyles),
      css`
        .tracker-header {
          flex-wrap: wrap;
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-medium);
          margin-bottom: var(--sl-spacing-small);
        }

        .tracker-icon {
          font-size: 2.5rem;
          color: var(--sl-color-primary-600);
        }

        .tracker-meta {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-medium);
          margin-bottom: var(--sl-spacing-medium);
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }

        .tracker-meta span {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-x-small);
        }

        .managed-connection-panel {
          margin: 0 0 var(--sl-spacing-large) 0;
        }

        summary {
          cursor: pointer;
          font-weight: var(--sl-font-weight-semibold);
        }

        .similar-issues {
          margin-inline-start: auto;
        }

        .jira-manual-webhook code {
          word-break: break-all;
        }

        .managed-connection-facts {
          display: grid;
          grid-template-columns: max-content 1fr;
          gap: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
          margin: 0;
          font-size: var(--sl-font-size-small);
        }

        .managed-connection-facts dt {
          color: var(--sl-color-neutral-600);
        }

        .managed-connection-facts dd {
          margin: 0;
        }

        .scope-summary {
          margin: 0 0 var(--sl-spacing-large) 0;
          padding: var(--sl-spacing-medium);
          background: var(--sl-color-neutral-50);
          border-radius: var(--sl-border-radius-medium);
          font-size: var(--sl-font-size-small);
          color: var(--sl-color-neutral-700);
          line-height: 1.5;
        }

        .scope-summary strong {
          color: var(--sl-color-neutral-900);
        }

        .section-header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: var(--sl-spacing-medium);
          flex-wrap: wrap;
          margin: var(--sl-spacing-large) 0 var(--sl-spacing-medium) 0;
        }

        .section-title {
          font-size: var(--console-text-card-title);
          font-weight: 600;
          margin: 0;
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-x-small);
        }

        .analytics-grid {
          display: grid;
          grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
          gap: var(--sl-spacing-medium);
        }

        .analytics-card {
          cursor: pointer;
          transition: box-shadow 0.2s ease;
        }

        .analytics-card:hover {
          box-shadow: var(--sl-shadow-medium);
        }

        .analytics-card .card-header {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-small);
          margin-bottom: var(--sl-spacing-small);
        }

        .analytics-card .card-header sl-icon {
          font-size: 1.25rem;
          color: var(--sl-color-primary-600);
        }

        .analytics-card .card-header h3 {
          margin: 0;
          font-size: var(--console-text-card-title);
          font-weight: 600;
        }

        .analytics-card p {
          margin: 0;
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }

        .org-group {
          margin-bottom: var(--sl-spacing-large);
        }

        .org-group:last-child {
          margin-bottom: 0;
        }

        .org-header {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-x-small);
          margin-bottom: var(--sl-spacing-small);
          font-size: var(--sl-font-size-small);
          font-weight: var(--sl-font-weight-semibold);
          color: var(--sl-color-neutral-700);
        }

        .projects-list {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-x-small);
        }

        .project-row {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: var(--sl-spacing-medium);
          padding: var(--sl-spacing-small) 0;
          border-bottom: 1px solid var(--console-hairline);
          font-size: var(--console-text-body);
        }

        .project-actions {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-x-small);
          flex-shrink: 0;
        }

        .project-row:last-child {
          border-bottom: none;
        }

        sl-tab-group::part(tabs) {
          border-bottom: 1px solid var(--console-hairline);
        }

        sl-tab::part(base) {
          font-size: var(--console-text-body);
        }

        /* Issues and pull requests are collections, so their tabs are panes
         that span the page: a filter bar, then the table, with no card
         around them and no title (the tab is the title). Flows is the
         reference collection page and this is the same bar. */
        .collection-pane {
          display: block;
          width: 100%;
          padding-top: var(--sl-spacing-medium);
        }

        .collection-pane list-toolbar {
          margin-bottom: var(--sl-spacing-small);
        }

        .collection-pane sl-select {
          min-width: 180px;
        }

        /* The bar has no room for a stacked label above every control, so each
         select names itself inside its own combobox ("Project Alpha",
         "Status Open") and the label is left for assistive tech. A dropdown
         reading only "Alpha" names nothing. */
        .collection-pane sl-select .select-name {
          color: var(--console-meta-color, var(--sl-color-neutral-500));
        }

        .collection-pane sl-select::part(form-control-label) {
          position: absolute;
          width: 1px;
          height: 1px;
          padding: 0;
          margin: -1px;
          overflow: hidden;
          clip: rect(0 0 0 0);
          white-space: nowrap;
          border: 0;
        }

        .collection-pane .styled-table {
          width: 100%;
        }

        .actions-cell {
          width: 56px;
          text-align: right;
          overflow: visible;
        }

        .select-col {
          width: 2.5rem;
        }

        /* One line, the height of a table row, so an empty pane is the same
         page as a full one rather than a collapsed card. */
        .issues-empty,
        .issues-error,
        .prs-empty,
        .prs-error {
          display: flex;
          align-items: center;
          flex-wrap: wrap;
          gap: var(--sl-spacing-x-small);
          min-height: 72px;
          border-top: 1px solid var(--console-hairline);
          color: var(--console-meta-color);
          font-size: var(--console-text-body);
        }

        .live-note,
        .pr-branches {
          font-size: 13px;
          color: var(--console-meta-color);
        }

        .live-note {
          margin: 0 0 var(--sl-spacing-small) 0;
        }

        .load-more {
          display: block;
          margin-top: var(--sl-spacing-small);
          font-size: var(--console-text-meta);
        }

        .visually-hidden {
          position: absolute;
          width: 1px;
          height: 1px;
          overflow: hidden;
          clip: rect(0 0 0 0);
          white-space: nowrap;
        }

        .project-info {
          display: flex;
          align-items: flex-start;
          gap: var(--sl-spacing-small);
          min-width: 0;
        }

        .project-text {
          min-width: 0;
        }

        .project-name {
          font-weight: var(--sl-font-weight-semibold);
          color: var(--sl-color-neutral-900);
        }

        .project-description {
          color: var(--console-meta-color);
          font-size: var(--sl-font-size-x-small);
          margin-top: 2px;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }

        .header-actions {
          display: flex;
          justify-content: flex-end;
          align-items: center;
          gap: var(--sl-spacing-small);
          flex: 1;
          min-width: min(100%, 360px);
        }

        .project-subgroup {
          font-size: var(--console-text-meta, var(--sl-font-size-small));
          font-weight: var(--sl-font-weight-semibold);
          color: var(--console-meta-color);
          padding: var(--sl-spacing-x-small) 0;
        }

        .no-analytics,
        .no-projects {
          padding: var(--sl-spacing-medium) 0;
          color: var(--console-meta-color);
          font-size: var(--console-text-body);
          line-height: 1.5;
        }
      `,
    ],
  ];

  onAfterEnter(): void {
    // The router reuses a leaf when only the tab or route parameters change.
    if (this.workEnabled) this.requestUpdate();
  }

  @state() private workEnabled = currentConsoleSession()?.enabled ?? false;
  async connectedCallback() {
    super.connectedCallback();
    this.workEnabled = (await consoleSessionReady())?.enabled ?? false;
    if (!this.isConnected || this.workEnabled) return;
    this._trackerId = (this as any).location?.params?.trackerId || '';
    this._readUrl();
    this._loadData();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._issueSearchTimer !== null) {
      window.clearTimeout(this._issueSearchTimer);
      this._issueSearchTimer = null;
    }
  }

  private async _loadProjectsForTracker() {
    const [organizations, allProjects] = await Promise.all([
      listOrganizations().catch(() => []),
      listProjects().catch(() => []),
    ]);
    this._organizations = organizations.filter(
      (org) => org.tracker_id === this._trackerId
    );
    const orgIds = new Set(this._organizations.map((org) => org.id));
    this._projects = allProjects
      .filter((project) => orgIds.has(project.organization_id))
      .sort((left, right) => (left.name || '').localeCompare(right.name || ''));
    // The probe costs one request per project, and it only decides which
    // project the Issues tab opens on. A URL that names one, a project read
    // earlier this session, or a tab that does not list issues all answer
    // the question for free, so none of them pays for it.
    if (
      this._activeTab === 'issues' &&
      !this._selectedProjectId &&
      !this._projectMatching(this._rememberedProjectId())
    ) {
      await this._loadOpenIssueCounts();
    }
    this._ensureSelectedProject();
    // The address bar states which project the tab opened on, so a reload or
    // a shared link lands on the same one rather than picking again.
    this._updateUrl();
    if (this._activeTab === 'issues') {
      await this._loadIssues(true);
    } else if (this._activeTab === 'pull-requests') {
      await this._loadPullRequests(true);
    }
  }

  private _readUrl() {
    const params = new URLSearchParams(window.location.search);
    const tab = params.get('tab');
    if (tab === 'issues') {
      this._activeTab = 'issues';
    } else if (tab === 'pull-requests') {
      this._activeTab = 'pull-requests';
    } else {
      this._activeTab = 'projects';
    }
    const status = params.get('status');
    if (status === 'open' || status === 'closed' || status === 'all') {
      this._issueStatus = status;
    }
    this._selectedProjectId = params.get('project') || '';
  }

  private _updateUrl() {
    // Both the old path and its Flows path (new navigation) mount this view.
    const path = window.location.pathname;
    if (
      !path.includes('/console/trackers/') &&
      !path.includes('/console/flows/trackers/')
    ) {
      return;
    }
    const params = new URLSearchParams(window.location.search);
    for (const key of ['tab', 'project', 'status']) params.delete(key);
    if (this._activeTab === 'issues') {
      params.set('tab', 'issues');
      if (this._selectedProjectId) {
        params.set('project', this._selectedProjectId);
      }
      params.set('status', this._issueStatus);
    } else if (this._activeTab === 'pull-requests') {
      params.set('tab', 'pull-requests');
      if (this._selectedProjectId) {
        params.set('project', this._selectedProjectId);
      }
    }
    const query = params.toString();
    const next = query
      ? `${window.location.pathname}?${query}`
      : window.location.pathname;
    window.history.replaceState(
      window.history.state,
      '',
      next + window.location.hash
    );
  }

  /**
   * How many open issues each project has, for the default selection only.
   *
   * The count endpoint is one cheap request per project (limit 1, read the
   * total), so this asks for a handful and gives up quietly on the rest: a
   * default is worth one round trip, not twenty.
   */
  private async _loadOpenIssueCounts(): Promise<void> {
    const projects = this._projects.slice(0, OPEN_COUNT_PROBE_LIMIT);
    if (projects.length < 2) return;
    const counts = new Map<string, number>();
    await Promise.all(
      projects.map(async (project) => {
        try {
          const page = await listIssues({
            project_id: project.id,
            status: 'open',
            skip: 0,
            limit: 1,
          });
          counts.set(project.id, Number(page.total) || 0);
        } catch {
          // A project whose count we could not read simply does not win.
        }
      })
    );
    this._openIssueCounts = counts;
  }

  /**
   * Which project the tabs open on.
   *
   * A URL that names one wins. Otherwise the tracker remembers the last one
   * read this session, and failing that the tab opens on the project with
   * the most open issues: landing on an empty project because its name
   * starts with "A" is how the page taught people it was broken.
   */
  private _ensureSelectedProject() {
    if (this._projects.length === 0) {
      this._selectedProjectId = '';
      return;
    }
    const requested = this._selectedProjectId || this._rememberedProjectId();
    const match = this._projectMatching(requested);
    if (match) {
      this._selectedProjectId = match.id;
      // A link followed once is what this tracker is being read on, so the
      // next visit without the query lands on it too.
      this._rememberProject(match.id);
      return;
    }
    const busiest = [...this._projects].sort(
      (left, right) =>
        (this._openIssueCounts.get(right.id) || 0) -
        (this._openIssueCounts.get(left.id) || 0)
    )[0];
    this._selectedProjectId = busiest ? busiest.id : this._projects[0].id;
    this._rememberProject(this._selectedProjectId);
  }

  /** The loaded project an id names, by full id or by its short form. */
  private _projectMatching(requested: string): Project | undefined {
    if (!requested) return undefined;
    return this._projects.find(
      (project) =>
        project.id === requested ||
        this._shortProjectId(project.id) === requested
    );
  }

  /** The project this tracker was last read on, per tab session. */
  private _rememberedProjectId(): string {
    if (!this._trackerId) return '';
    try {
      return sessionStorage.getItem(PROJECT_MEMORY_KEY + this._trackerId) || '';
    } catch {
      return '';
    }
  }

  private _rememberProject(projectId: string): void {
    if (!this._trackerId || !projectId) return;
    try {
      sessionStorage.setItem(PROJECT_MEMORY_KEY + this._trackerId, projectId);
    } catch {
      // A browser with storage disabled just does not remember.
    }
  }

  private _selectedProject(): Project | undefined {
    return this._projects.find(
      (project) => project.id === this._selectedProjectId
    );
  }

  private async _loadIssues(reset = true) {
    if (!this._selectedProjectId) {
      this._issues = [];
      this._issuesTotal = 0;
      return;
    }
    const requestId = ++this._issuesRequestId;
    if (reset) {
      this._issuesSkip = 0;
      this._issues = [];
      this._selectedIssueIds = [];
    }
    this._issuesLoading = true;
    this._issuesError = null;
    const q = this._issueSearch.trim();
    try {
      const data = await listIssues({
        project_id: this._selectedProjectId,
        status: this._issueStatus,
        q: q || undefined,
        skip: this._issuesSkip,
        limit: this._issuesPageSize,
        sort: 'updated_desc',
      });
      if (requestId !== this._issuesRequestId) {
        return;
      }
      this._issues = reset ? data.items : [...this._issues, ...data.items];
      this._issuesTotal = data.total;
      this._issuesSkip = data.skip;
    } catch (error) {
      if (requestId !== this._issuesRequestId) {
        return;
      }
      this._issuesError =
        error instanceof Error ? error.message : 'Could not load issues.';
    } finally {
      if (requestId === this._issuesRequestId) {
        this._issuesLoading = false;
      }
    }
  }

  private _visibleIssues(): IssueListItem[] {
    return this._issues;
  }

  private _showTab(name: 'projects' | 'issues' | 'pull-requests') {
    this._activeTab = name;
    const group = this.renderRoot.querySelector('sl-tab-group') as {
      show?: (panel: string) => void;
    } | null;
    group?.show?.(name);
  }

  private _onTabShow(event: CustomEvent<{ name: string }>) {
    const name = event.detail.name;
    if (name !== 'projects' && name !== 'issues' && name !== 'pull-requests') {
      return;
    }
    if (this._activeTab === name) return;
    this._activeTab = name;
    this._updateUrl();
    if (name === 'issues') {
      void this._loadIssues(true);
    } else if (name === 'pull-requests') {
      void this._loadPullRequests(true);
    }
  }

  private _showIssuesForProject(projectId: string) {
    this._selectedProjectId = projectId;
    this._rememberProject(projectId);
    this._showTab('issues');
    this._updateUrl();
    void this._loadIssues(true);
  }

  private _showPullRequestsForProject(projectId: string) {
    this._selectedProjectId = projectId;
    this._rememberProject(projectId);
    this._showTab('pull-requests');
    this._updateUrl();
    void this._loadPullRequests(true);
  }

  private _onProjectFilter(event: Event) {
    const value = (event.target as HTMLSelectElement).value;
    if (!value || value === this._selectedProjectId) return;
    this._selectedProjectId = value;
    this._rememberProject(value);
    this._updateUrl();
    if (this._activeTab === 'pull-requests') {
      void this._loadPullRequests(true);
    } else {
      void this._loadIssues(true);
    }
  }

  private _onStatusFilter(event: Event) {
    const value = (event.target as HTMLSelectElement).value as
      'open' | 'closed' | 'all';
    this._issueStatus = value;
    this._updateUrl();
    void this._loadIssues(true);
  }

  /**
   * The bar reports a search as `search-change` with the text on `detail`;
   * a bare input reports it on its target. Both are read here so the pane and
   * the tests can drive the same handler.
   */
  private _onIssueSearch(event: Event) {
    const detail = (event as CustomEvent<{ value?: string }>).detail;
    this._issueSearch =
      detail && typeof detail.value === 'string'
        ? detail.value
        : (event.target as HTMLInputElement).value;
    if (this._issueSearchTimer !== null) {
      window.clearTimeout(this._issueSearchTimer);
    }
    this._issueSearchTimer = window.setTimeout(() => {
      this._issueSearchTimer = null;
      void this._loadIssues(true);
    }, 250);
  }

  private _loadMoreIssues() {
    this._issuesSkip = this._issues.length;
    void this._loadIssues(false);
  }

  private _isGitTracker(): boolean {
    const type = this._tracker?.tracker_type?.toLowerCase() || '';
    return type.includes('github') || type.includes('gitlab');
  }

  /**
   * How many rows the filters matched, in the place the reference collection
   * page puts it (the right end of the bar). "N of M" while more are on the
   * server, because the pane never claims to be showing what it is not.
   */
  private _issuesCountLabel(): string {
    const loaded = this._issues.length;
    const total = this._issuesTotal;
    const noun = total === 1 ? 'issue' : 'issues';
    if (total > loaded) {
      return `${loaded} of ${total.toLocaleString()} ${noun}`;
    }
    return `${total.toLocaleString()} ${noun}`;
  }

  private _pullRequestsCountLabel(): string {
    if (this._prsError) return 'Count unavailable';
    if (this._prsLoading && !this._pullRequests.length) return 'Loading…';
    const loaded = this._pullRequests.length;
    const noun = this._prNoun();
    const singular = noun.endsWith('s') ? noun.slice(0, -1) : noun;
    const unit = loaded === 1 ? singular : noun;
    const total = this._prsTotal;
    if (total != null) {
      if (total > loaded) {
        const totalUnit = total === 1 ? singular : noun;
        return `${loaded} of ${total.toLocaleString()} open ${totalUnit}`;
      }
      return `${total.toLocaleString()} open ${total === 1 ? singular : noun}`;
    }
    if (this._prsHasMore) {
      return `showing ${loaded.toLocaleString()} ${unit}`;
    }
    return `${loaded} open ${unit}`;
  }

  /** Row actions live in the row's kebab, not as a button per row. */
  private _issueRowActions(issue: IssueListItem): ResourceAction[] {
    return [
      {
        id: 'run-implementer',
        label: 'Run implementer',
        icon: 'play',
        onClick: () => this._runImplementer(issue),
      },
    ];
  }

  private _pullRequestRowActions(pr: PullRequestListItem): ResourceAction[] {
    return [
      {
        id: 'run-reviewer',
        label: 'Run reviewer',
        icon: 'play',
        onClick: () => this._runReviewer(pr),
      },
    ];
  }

  private _runImplementer(issue: IssueListItem) {
    void openRunPresetDialog({
      presetSlug: 'automated-issue-implementation',
      target: { kind: 'issue', issue_id: issue.id },
      issueKey: issue.key,
      role: 'implementer',
    });
  }

  private _selectedVisibleIssues(): IssueListItem[] {
    const selected = new Set(this._selectedIssueIds);
    return this._visibleIssues().filter((issue) => selected.has(issue.id));
  }

  private _toggleIssueSelection(issueId: string, checked: boolean) {
    if (checked) {
      if (this._selectedIssueIds.includes(issueId)) return;
      if (this._selectedIssueIds.length >= this._triageBatchMax) return;
      this._selectedIssueIds = [...this._selectedIssueIds, issueId];
      return;
    }
    this._selectedIssueIds = this._selectedIssueIds.filter(
      (id) => id !== issueId
    );
  }

  private _toggleSelectVisible(checked: boolean) {
    if (!checked) {
      this._selectedIssueIds = [];
      return;
    }
    const visibleIds = this._visibleIssues().map((issue) => issue.id);
    this._selectedIssueIds = visibleIds.slice(0, this._triageBatchMax);
  }

  private _runTriageOnSelected() {
    const selected = this._selectedVisibleIssues();
    if (selected.length === 0) return;
    void openRunPresetDialog({
      presetSlug: 'issue-triage-assistant',
      targets: selected.map((issue) => ({
        kind: 'issue' as const,
        issue_id: issue.id,
      })),
      issueKey:
        selected.length === 1 ? selected[0].key : `${selected.length} issues`,
      role: 'triage',
    });
  }

  private _isGitlab(): boolean {
    return (this._tracker?.tracker_type || '').toLowerCase().includes('gitlab');
  }

  private _isJira(): boolean {
    return (this._tracker?.tracker_type || '').toLowerCase().includes('jira');
  }

  private _supportsPullRequests(): boolean {
    return !this._isJira();
  }

  private _prNoun(): string {
    return this._isGitlab() ? 'merge requests' : 'pull requests';
  }

  private _prTabLabel(): string {
    return this._isGitlab() ? 'Merge requests' : 'Pull requests';
  }

  private _prHost(): string {
    if (this._isBitbucket()) return 'Bitbucket';
    if (this._isAzureDevOps()) return 'Azure DevOps';
    return this._isGitlab() ? 'GitLab' : 'GitHub';
  }

  private _isBitbucket(): boolean {
    return (this._tracker?.tracker_type || '')
      .toLowerCase()
      .includes('bitbucket');
  }

  private _isAzureDevOps(): boolean {
    return (this._tracker?.tracker_type || '').toLowerCase() === 'azure_devops';
  }

  /** A managed Bitbucket grant (browser consent, no pasted token). */
  private _isManagedBitbucket(): boolean {
    return this._isBitbucket() && this._tracker?.auth_type === 'managed_oauth';
  }

  private _managedFeatureEnabled(): boolean {
    return this._features?.[BITBUCKET_CLOUD_OAUTH_FEATURE] === true;
  }

  /** A managed Jira grant (Atlassian consent, no pasted token). */
  private _isManagedJira(): boolean {
    return (
      this._tracker?.tracker_type === 'jira' &&
      this._tracker?.auth_type === 'managed_oauth'
    );
  }

  private _jiraFeatureEnabled(): boolean {
    return this._features?.[JIRA_CLOUD_OAUTH_FEATURE] === true;
  }

  private async _loadJiraStatus() {
    this._jiraStatus = null;
    if (!this._isManagedJira() || !this._jiraFeatureEnabled()) {
      return;
    }
    try {
      this._jiraStatus = await getJiraConnectionStatus(this._trackerId);
    } catch (error) {
      console.error('Failed to read the Jira connection status:', error);
    }
  }

  private async _reconnectJira() {
    if (this._managedBusy) return;
    this._managedBusy = true;
    this._error = null;
    try {
      const start = await startJiraReconnect(
        this._trackerId,
        '/console/trackers'
      );
      this._navigate(start.authorization_url);
    } catch (error) {
      this._error =
        error instanceof Error
          ? error.message
          : 'Failed to start the Jira reconnect';
    } finally {
      this._managedBusy = false;
    }
  }

  private async _disconnectJira() {
    if (!this._tracker || this._managedBusy) return;
    const confirmed = await confirmDialog({
      title: 'Disconnect Jira',
      message: `Disconnect the Jira connection of "${this._tracker.name}"?`,
      detail:
        'The grant is erased and the tracker is disabled until it is reconnected.',
      confirmLabel: 'Disconnect',
      variant: 'danger',
    });
    if (!confirmed) return;
    this._managedBusy = true;
    this._error = null;
    try {
      await disconnectJira(this._trackerId);
      await this._loadData();
    } catch (error) {
      this._error =
        error instanceof Error
          ? error.message
          : 'Failed to disconnect the Jira connection';
    } finally {
      this._managedBusy = false;
    }
  }

  /** Steps for an admin when a pasted token cannot register Jira webhooks. */
  private _renderManualJiraWebhook() {
    const manual = this._tracker?.jira_manual_webhook;
    if (!manual?.url || !manual.organization_id) {
      return nothing;
    }
    const events = (manual.events || []).join(', ');
    const secret = manual.secret
      ? html`<dd class="jira-manual-webhook-secret">
          <code>${manual.secret}</code>
        </dd>`
      : html`<dd class="jira-manual-webhook-secret">
          A member who can manage trackers can read the organization webhook
          secret and paste it into Jira.
        </dd>`;
    return html`
      <sl-alert variant="warning" open class="jira-manual-webhook">
        <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
        <strong>Register the Jira webhook manually.</strong>
        This API token cannot register webhooks.
        <details>
          <summary>Webhook setup details</summary>
          <p>
            In Jira, open
            <strong>Jira admin &gt; System &gt; WebHooks</strong> and create a
            webhook with the callback, secret and events below.
          </p>
          <dl class="managed-connection-facts">
            <dt>URL</dt>
            <dd class="jira-manual-webhook-url"><code>${manual.url}</code></dd>
            <dt>Secret</dt>
            ${secret}
            <dt>Events</dt>
            <dd class="jira-manual-webhook-events">${events}</dd>
          </dl>
        </details>
      </sl-alert>
    `;
  }

  /** Managed Jira panel: actor, site, actual expiry, state; no token fields. */
  private _renderJiraConnection() {
    if (!this._isManagedJira()) {
      return nothing;
    }
    if (!this._jiraFeatureEnabled()) {
      return html`
        <sl-alert variant="warning" open class="managed-connection-panel">
          <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
          <strong>Managed Jira connections are unavailable here.</strong>
          Credentials cannot refresh.
          <details>
            <summary>Provider configuration</summary>
            This tracker authenticates through a managed provider that is not
            configured on this deployment, so it cannot refresh its credential
            until an administrator enables the <code>jira_cloud_oauth</code>
            capability. API token trackers are unaffected.
          </details>
        </sl-alert>
      `;
    }
    const status = this._jiraStatus;
    if (!status) {
      return nothing;
    }
    const chip = this._managedStateChip(status.state);
    const busy = this._managedBusy;
    return html`
      <sl-card
        class="managed-connection-panel jira-managed-connection"
        data-state=${status.state}
      >
        <div
          slot="header"
          style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem;"
        >
          <strong>Managed Jira connection</strong>
          <div style="display:flex; gap:0.5rem;">
            <sl-button
              size="small"
              class="managed-reconnect"
              .loading=${busy}
              ?disabled=${busy}
              @click=${() => this._reconnectJira()}
            >
              <sl-icon slot="prefix" name="arrow-repeat"></sl-icon>
              Reconnect
            </sl-button>
            <sl-button
              size="small"
              variant="danger"
              outline
              class="managed-disconnect"
              .loading=${busy}
              ?disabled=${busy || status.state === 'disconnected'}
              @click=${() => this._disconnectJira()}
            >
              <sl-icon slot="prefix" name="plug"></sl-icon>
              Disconnect
            </sl-button>
          </div>
        </div>
        <dl class="managed-connection-facts">
          <dt>State</dt>
          <dd class="managed-state">
            ${status.state === 'site_required' ? 'Site required' : chip.text}
          </dd>
          <dt>Authorized by</dt>
          <dd class="managed-actor">
            ${status.actor?.name || 'unknown actor'}
          </dd>
          <dt>Site</dt>
          <dd class="jira-site">
            ${status.site_name || status.site_url || 'not selected'}
          </dd>
          <dt>Access token expiry</dt>
          <dd class="managed-expiry">
            ${
              status.expires_at
                ? formatLocalDateTime(status.expires_at)
                : 'none (reconnect required)'
            }
            <span style="color: var(--console-meta-color);">
              (renewed by the provider service)</span
            >
          </dd>
          ${
            status.reconnect_reason
              ? html`<dt>Reason</dt>
                  <dd class="managed-reason">${status.reconnect_reason}</dd>`
              : ''
          }
        </dl>
      </sl-card>
    `;
  }

  private async _loadManagedStatus() {
    void this._loadJiraStatus();
    this._managedStatus = null;
    if (!this._isManagedBitbucket() || !this._managedFeatureEnabled()) {
      return;
    }
    try {
      this._managedStatus = await getBitbucketConnectionStatus(this._trackerId);
    } catch (error) {
      console.error('Failed to read the Bitbucket connection status:', error);
    }
  }

  private async _reconnectBitbucket() {
    if (this._managedBusy) return;
    this._managedBusy = true;
    this._error = null;
    try {
      const start = await startBitbucketReconnect(
        this._trackerId,
        '/console/trackers'
      );
      this._navigate(start.authorization_url);
    } catch (error) {
      this._error =
        error instanceof Error
          ? error.message
          : 'Failed to start the Bitbucket reconnect';
    } finally {
      this._managedBusy = false;
    }
  }

  private async _disconnectBitbucket() {
    if (!this._tracker || this._managedBusy) return;
    const confirmed = await confirmDialog({
      title: 'Disconnect Bitbucket',
      message: `Disconnect the Bitbucket connection of "${this._tracker.name}"?`,
      detail:
        'The grant is erased and the tracker is disabled until it is reconnected. The Bitbucket OAuth consumer is kept.',
      confirmLabel: 'Disconnect',
      variant: 'danger',
    });
    if (!confirmed) return;
    this._managedBusy = true;
    this._error = null;
    try {
      await disconnectBitbucket(this._trackerId);
      await this._loadData();
    } catch (error) {
      this._error =
        error instanceof Error
          ? error.message
          : 'Failed to disconnect the Bitbucket connection';
    } finally {
      this._managedBusy = false;
    }
  }

  private _managedStateChip(
    state: BitbucketConnectionStatus['state'] | JiraConnectionStatus['state']
  ) {
    return authorizationStatus(state);
  }

  private _capabilityLabel(value: boolean | null | undefined): string {
    if (value === true) return 'granted';
    if (value === false) return 'missing';
    return 'unknown';
  }

  /** Managed connection panel: actor, selection, actual expiry, capabilities. */
  private _renderManagedConnection() {
    if (!this._isManagedBitbucket()) {
      return nothing;
    }
    if (!this._managedFeatureEnabled()) {
      return html`
        <sl-alert variant="warning" open class="managed-connection-panel">
          <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
          <strong>Managed Bitbucket connections are unavailable here.</strong>
          Credentials cannot refresh.
          <details>
            <summary>Provider configuration</summary>
            This tracker authenticates through a managed provider that is not
            configured on this deployment, so it cannot refresh its credential
            until an administrator enables the
            <code>bitbucket_cloud_oauth</code>
            capability. Pasted-token trackers are unaffected.
          </details>
        </sl-alert>
      `;
    }
    const status = this._managedStatus;
    if (!status) {
      return nothing;
    }
    const actor =
      status.actor?.display_name || status.actor?.nickname || 'unknown actor';
    const busy = this._managedBusy;
    return html`
      <sl-card class="managed-connection-panel" data-state=${status.state}>
        <div
          slot="header"
          style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem;"
        >
          <strong>Managed Bitbucket connection</strong>
          <div style="display:flex; gap:0.5rem;">
            <sl-button
              size="small"
              class="managed-reconnect"
              .loading=${busy}
              ?disabled=${busy}
              @click=${() => this._reconnectBitbucket()}
            >
              <sl-icon slot="prefix" name="arrow-repeat"></sl-icon>
              Reconnect
            </sl-button>
            <sl-button
              size="small"
              variant="danger"
              outline
              class="managed-disconnect"
              .loading=${busy}
              ?disabled=${busy || status.state === 'disconnected'}
              @click=${() => this._disconnectBitbucket()}
            >
              <sl-icon slot="prefix" name="plug"></sl-icon>
              Disconnect
            </sl-button>
          </div>
        </div>
        <dl class="managed-connection-facts">
          <dt>Authorized by</dt>
          <dd class="managed-actor">${actor}</dd>
          <dt>Workspace</dt>
          <dd>${status.workspace ?? 'not selected'}</dd>
          <dt>Repository</dt>
          <dd>${status.repository ?? 'any in the workspace'}</dd>
          <dt>Access token expiry</dt>
          <dd class="managed-expiry">
            ${
              status.expires_at
                ? formatLocalDateTime(status.expires_at)
                : 'none (reconnect required)'
            }
            <span style="color: var(--console-meta-color);">
              (renewed by the provider service)</span
            >
          </dd>
          ${
            status.reconnect_reason
              ? html`<dt>Reason</dt>
                  <dd class="managed-reason">${status.reconnect_reason}</dd>`
              : ''
          }
        </dl>
        <p style="margin: 0.5rem 0 0.25rem 0;"><strong>Capabilities</strong></p>
        <ul
          class="managed-capabilities"
          style="margin:0; padding-left:1.25rem;"
        >
          ${Object.entries(status.capabilities ?? {}).map(
            ([name, value]) => html`
              <li
                data-capability=${name}
                data-value=${this._capabilityLabel(value)}
              >
                ${name.replace(/_/g, ' ')}: ${this._capabilityLabel(value)}
              </li>
            `
          )}
        </ul>
        <p
          style="color: var(--console-meta-color); font-size: var(--sl-font-size-small); margin: 0.5rem 0 0 0;"
        >
          Capabilities reflect consented scopes. Push, approval and webhook
          operations are not tested until first use.
          ${status.state === 'disconnected' ? 'Reconnect before using these capabilities.' : ''}
        </p>
      </sl-card>
    `;
  }

  /** Warning chip when the recorded token expiry is near or past. */
  private _renderTokenExpiry(tracker: TrackerDetail) {
    if (this._isManagedBitbucket() || this._isManagedJira()) {
      // Managed grants report their real expiry through the provider status.
      return nothing;
    }
    const status = tracker.token_expiry_status;
    if (status !== 'expired' && status !== 'expiring') {
      return nothing;
    }
    const when = tracker.token_expires_at ?? '';
    return html`<sl-badge
      class="chip token-expiry"
      variant=${status === 'expired' ? 'danger' : 'warning'}
      pill
      title=${when ? `Token expiry: ${when}` : ''}
      >${status === 'expired' ? 'Token expired' : `Token expires ${when}`}</sl-badge
    >`;
  }

  private _renderProjectRow(project: Project) {
    return html`
      <div class="project-row">
        <div class="project-info">
          <sl-icon
            name="folder"
            style="color: var(--sl-color-primary-500); flex-shrink: 0;"
          ></sl-icon>
          <div class="project-text">
            <div class="project-name">${project.name}</div>
            ${
              project.description
                ? html`<div class="project-description">
                    ${project.description}
                  </div>`
                : ''
            }
          </div>
        </div>
        <div class="project-actions">
          ${
            this._isBitbucket() || this._isAzureDevOps()
              ? ''
              : html`<sl-button
                  size="small"
                  variant="text"
                  @click=${() => this._showIssuesForProject(project.id)}
                >
                  Issues
                </sl-button>`
          }
          ${
            this._supportsPullRequests()
              ? html`<sl-button
                  size="small"
                  variant="text"
                  @click=${() => this._showPullRequestsForProject(project.id)}
                >
                  ${this._prTabLabel()}
                </sl-button>`
              : ''
          }
          ${
            this._isJira() && canBindRepository()
              ? html`<sl-button
                  size="small"
                  variant="text"
                  data-action="repository"
                  aria-expanded=${this._repositoryProjectId === project.id}
                  @click=${() =>
                    (this._repositoryProjectId =
                      this._repositoryProjectId === project.id
                        ? ''
                        : project.id)}
                >
                  Repository
                </sl-button>`
              : ''
          }
          <sl-button
            size="small"
            variant="text"
            data-action="report-policy"
            @click=${() =>
              (this._policyProjectId =
                this._policyProjectId === project.id ? '' : project.id)}
          >
            Report policy
          </sl-button>
        </div>
      </div>
      ${
        this._repositoryProjectId === project.id
          ? html`<jira-repository-binding
              project-id=${project.id}
            ></jira-repository-binding>`
          : nothing
      }
      ${
        this._policyProjectId === project.id
          ? html`<delivery-report-policy-settings
              project-id=${project.id}
            ></delivery-report-policy-settings>`
          : nothing
      }
    `;
  }

  /** Projects of one organization, sub-grouped by `group` when present. */
  private _renderProjectList(projects: Project[], organization: string) {
    const groups = groupProjectsByGroup(projects, organization);
    if (groups.length <= 1 && !groups[0]?.name) {
      return projects.map((project) => this._renderProjectRow(project));
    }
    return groups.map(
      (group) => html`
        <div class="project-subgroup" data-group=${group.name || 'other'}>
          ${group.name || 'No project'}
        </div>
        ${group.projects.map((project) => this._renderProjectRow(project))}
      `
    );
  }

  private async _loadPullRequests(reset = true) {
    if (!this._selectedProjectId) {
      this._pullRequests = [];
      this._prsHasMore = false;
      this._prsTotal = null;
      return;
    }
    if (reset) {
      this._prsPage = 1;
      this._pullRequests = [];
      this._prsTotal = null;
    }
    this._prsLoading = true;
    this._prsError = null;
    try {
      const data = await listProjectPullRequests(this._selectedProjectId, {
        state: 'open',
        page: this._prsPage,
        limit: this._prsPageSize,
      });
      if (!data.supported) {
        this._pullRequests = [];
        this._prsHasMore = false;
        this._prsTotal = null;
        return;
      }
      this._pullRequests = reset
        ? data.items
        : [...this._pullRequests, ...data.items];
      this._prsHasMore = data.has_more;
      if (typeof data.total === 'number' && Number.isFinite(data.total)) {
        this._prsTotal = data.total;
      } else if (reset) {
        this._prsTotal = null;
      }
    } catch (error) {
      this._prsError =
        error instanceof Error
          ? error
          : new Error('Failed to fetch pull requests');
    } finally {
      this._prsLoading = false;
    }
  }

  private _loadMorePullRequests() {
    this._prsPage += 1;
    void this._loadPullRequests(false);
  }

  private _retryPullRequests() {
    void this._loadPullRequests(this._pullRequests.length === 0);
  }

  private _renderPrsError() {
    const error = this._prsError;
    const configuration =
      error instanceof ApiError && error.code === 'tracker_configuration_error';
    const repairable =
      error instanceof ApiError && error.code === 'tracker_repair_required';
    const upstream =
      error instanceof ApiError && [502, 503, 504].includes(error.status);
    const message = configuration
      ? `${this._prHost()} configuration error. Check the tracker connection settings and credentials.`
      : repairable
        ? error.message
        : upstream
          ? `${this._prHost()} request failed. Check connectivity and tracker access, then retry.`
          : `Could not load ${this._prNoun()} from ${this._prHost()}. Retry, or check the tracker settings if this continues.`;
    return html`<div class="prs-error" role="alert">
      ${message}
      ${configuration || repairable ? html`<sl-button size="small" variant="text" @click=${this.handleEdit}>Edit tracker</sl-button>` : ''}
      <sl-button
        size="small"
        variant="text"
        @click=${() => this._retryPullRequests()}
        >Retry</sl-button
      >
    </div>`;
  }

  private _renderPrBranches(pr: PullRequestListItem) {
    const source = pr.source_branch || '';
    const target = pr.target_branch || '';
    if (!source || !target) {
      return html`<td class="pr-branches"></td>`;
    }
    return html`<td class="pr-branches" aria-label="${source} to ${target}">
      ${source}
      <span aria-hidden="true"> -> </span>
      <span class="visually-hidden">to</span>
      ${target}
    </td>`;
  }

  private _runReviewer(pr: PullRequestListItem) {
    void openRunPresetDialog({
      presetSlug: 'pull-request-reviewer',
      target: {
        kind: 'pull_request',
        project_id: this._selectedProjectId,
        number: pr.number,
      },
      issueKey: `#${pr.number}`,
      role: 'reviewer',
    });
  }

  private async _loadData() {
    this._loading = true;
    this._error = null;

    try {
      const [trackerRes, featuresRes] = await Promise.all([
        fetchWithAuth(`${REST_API_PREFIX}/trackers/${this._trackerId}`),
        getFeatures(),
      ]);

      if (!trackerRes.ok) {
        throw new Error('Tracker not found');
      }

      this._tracker = await trackerRes.json();
      this._features = featuresRes.features;
      this._featuresLoaded = true;
      await this._loadManagedStatus();
      await this._loadProjectsForTracker();
      if (
        this._activeTab === 'pull-requests' &&
        !this._supportsPullRequests()
      ) {
        this._activeTab = 'projects';
        this._updateUrl();
      }
      if (this._activeTab === 'issues') {
        this._showTab('issues');
      } else if (this._activeTab === 'pull-requests') {
        this._showTab('pull-requests');
      }
    } catch (error) {
      this._error =
        error instanceof Error ? error.message : 'Failed to load tracker';
    } finally {
      this._loading = false;
    }
  }

  private _describeScope(): string {
    return describeTrackerScope(
      this._tracker?.scope_rules,
      this._organizations,
      this._projects
    );
  }

  private _projectsByOrganization() {
    return groupProjectsByOrganization(this._organizations, this._projects);
  }

  private _hasAnyAnalyticsFeature(): boolean {
    return !!(
      this._features.issue_compliance ||
      this._features.issue_duplicates ||
      this._features.issue_dependencies
    );
  }

  private _getTrackerIcon(): string {
    const type = this._tracker?.tracker_type?.toLowerCase() || '';
    if (type.includes('jira')) return 'git';
    if (type.includes('github')) return 'github';
    if (type.includes('gitlab')) return 'gitlab';
    if (type.includes('bitbucket')) return 'bucket';
    if (type.includes('azure')) return 'microsoft';
    return 'box-seam';
  }

  private _shortProjectId(projectId: string): string {
    return projectId.split('-')[0];
  }

  private _getProjectIds(): string {
    return this._projects.map((p) => this._shortProjectId(p.id)).join(',');
  }

  private _buildIssuesUrl(subpath: string, projectIds?: string[]): string {
    const ids =
      projectIds && projectIds.length > 0
        ? projectIds.map((id) => this._shortProjectId(id)).join(',')
        : this._getProjectIds();
    const base = consoleHref(`/console/issues${subpath}`);
    return ids ? `${base}?projects=${ids}` : base;
  }

  private handleEdit() {
    if (this._tracker) {
      this._editingTracker = this._tracker;
    }
  }

  private async handleDelete() {
    if (!this._tracker) return;
    const confirmed = await confirmDialog({
      title: 'Delete tracker',
      message: `Delete the tracker "${this._tracker.name}"?`,
      detail: `Flows that trigger on it stop firing. The issues themselves stay in the tracker. ${WEBHOOKS_REMOVED}`,
      confirmLabel: 'Delete tracker',
      variant: 'danger',
    });
    if (!confirmed) return;

    this._loading = true;
    try {
      await deleteTracker(this._trackerId);
      Router.go(consoleHref('/console/trackers'));
    } catch (error) {
      this._error =
        error instanceof Error ? error.message : 'Failed to delete tracker';
      this._loading = false;
    }
  }

  private async handleSync() {
    if (!this._tracker || this._syncing) return;

    this._syncing = true;
    this._error = null;
    this._syncMessage = null;

    try {
      await syncTracker(this._trackerId);
      this._syncMessage =
        'Sync queued. Projects will refresh as the tracker finishes scanning.';
      window.setTimeout(() => void this._loadProjectsForTracker(), 3000);
      window.setTimeout(() => void this._loadProjectsForTracker(), 10000);
    } catch (error) {
      this._error =
        error instanceof Error ? error.message : 'Failed to sync tracker';
    } finally {
      this._syncing = false;
    }
  }

  private _handleTrackerUpdated() {
    this._editingTracker = null;
    this._loadData();
  }

  private _closeAddTrackerForm() {
    this._editingTracker = null;
  }

  private _renderIssuesTab() {
    if (this._projects.length === 0) {
      return html`<div class="no-projects">
        No projects synced yet. Run <strong>Sync Now</strong> or edit the
        tracker to choose groups and projects, then sync again.
      </div>`;
    }

    const project = this._selectedProject();
    const visible = this._visibleIssues();
    const canLoadMore = this._issues.length < this._issuesTotal;

    return html`
      <div class="collection-pane">
        <list-toolbar
          .search=${this._issueSearch}
          searchPlaceholder="Search key or title"
          searchLabel="Search issues"
          .views=${['list']}
          @search-change=${this._onIssueSearch}
        >
          <sl-select
            label="Project"
            value=${this._selectedProjectId}
            @sl-change=${this._onProjectFilter}
          >
            <span slot="prefix" class="select-name">Project</span>
            ${this._projects.map(
              (item) =>
                html`<sl-option value=${item.id}>${item.name}</sl-option>`
            )}
          </sl-select>
          <sl-select
            label="Status"
            value=${this._issueStatus}
            @sl-change=${this._onStatusFilter}
          >
            <span slot="prefix" class="select-name">Status</span>
            <sl-option value="open">Open</sl-option>
            <sl-option value="closed">Closed</sl-option>
            <sl-option value="all">All</sl-option>
          </sl-select>
          <sl-button
            size="small"
            ?disabled=${this._selectedIssueIds.length === 0}
            data-testid="run-triage-selected"
            @click=${() => this._runTriageOnSelected()}
          >
            Run triage on selected
            ${
              this._selectedIssueIds.length
                ? html`(${this._selectedIssueIds.length})`
                : nothing
            }
          </sl-button>
          <span slot="count">${this._issuesCountLabel()}</span>
        </list-toolbar>
        ${
          this._issuesError
            ? html`<div class="issues-error">
                Could not load issues.
                <sl-button
                  size="small"
                  variant="text"
                  @click=${() => this._loadIssues(true)}
                  >Retry</sl-button
                >
              </div>`
            : this._issuesLoading && this._issues.length === 0
              ? html`<div class="spinner-container">
                  <sl-spinner></sl-spinner>
                </div>`
              : visible.length === 0
                ? html`<div class="issues-empty">
                    ${
                      this._issueSearch.trim()
                        ? `No issues match '${this._issueSearch.trim()}'.`
                        : this._issueStatus === 'open'
                          ? `No open issues in ${project?.name || 'this project'}. Switch the status filter to see closed issues.`
                          : `No issues in ${project?.name || 'this project'}.`
                    }
                  </div>`
                : html`
                    <div class="table-scroll">
                      <table class="styled-table">
                        <thead>
                          <tr>
                            <th class="select-col">
                              <sl-checkbox
                                ?checked=${
                                  this._visibleIssues().length > 0 &&
                                  this._selectedVisibleIssues().length ===
                                    Math.min(
                                      this._visibleIssues().length,
                                      this._triageBatchMax
                                    )
                                }
                                ?indeterminate=${
                                  this._selectedVisibleIssues().length > 0 &&
                                  this._selectedVisibleIssues().length <
                                    Math.min(
                                      this._visibleIssues().length,
                                      this._triageBatchMax
                                    )
                                }
                                @sl-change=${(event: Event) => {
                                  const checkbox = event.target as {
                                    checked?: boolean;
                                  };
                                  this._toggleSelectVisible(
                                    Boolean(checkbox.checked)
                                  );
                                }}
                              >
                                <span class="visually-hidden"
                                  >Select issues</span
                                >
                              </sl-checkbox>
                            </th>
                            <th>Key</th>
                            <th>Title</th>
                            <th>Status</th>
                            <th>Updated</th>
                            <th>
                              <span class="visually-hidden">Actions</span>
                            </th>
                          </tr>
                        </thead>
                        <tbody>
                          ${visible.map(
                            (issue) => html`
                              <tr>
                                <td class="select-col">
                                  <sl-checkbox
                                    ?checked=${this._selectedIssueIds.includes(
                                      issue.id
                                    )}
                                    ?disabled=${
                                      !this._selectedIssueIds.includes(
                                        issue.id
                                      ) &&
                                      this._selectedIssueIds.length >=
                                        this._triageBatchMax
                                    }
                                    @sl-change=${(event: Event) => {
                                      const checkbox = event.target as {
                                        checked?: boolean;
                                      };
                                      this._toggleIssueSelection(
                                        issue.id,
                                        Boolean(checkbox.checked)
                                      );
                                    }}
                                  >
                                    <span class="visually-hidden"
                                      >Select ${issue.key}</span
                                    >
                                  </sl-checkbox>
                                </td>
                                <td>
                                  <a
                                    href=${consoleHref(`/console/trackers/${this._trackerId}/issues/${issue.id}`)}
                                  >
                                    ${issue.key}
                                  </a>
                                </td>
                                <td>${issue.title}</td>
                                <td>
                                  <sl-badge
                                    pill
                                    variant=${getStatusVariant(
                                      issue.status || ''
                                    )}
                                    >${issue.status}</sl-badge
                                  >
                                </td>
                                <td title=${issue.updated_at}>
                                  ${formatRelativeTime(issue.updated_at)}
                                </td>
                                <td class="actions-cell">
                                  ${
                                    this._isGitTracker()
                                      ? html`
                                          <resource-actions
                                            menu-only
                                            .actions=${this._issueRowActions(
                                              issue
                                            )}
                                          ></resource-actions>
                                        `
                                      : nothing
                                  }
                                </td>
                              </tr>
                            `
                          )}
                        </tbody>
                      </table>
                    </div>
                    ${
                      canLoadMore
                        ? html`<sl-button
                            class="load-more"
                            size="small"
                            variant="text"
                            ?loading=${this._issuesLoading}
                            @click=${() => this._loadMoreIssues()}
                            >Load more</sl-button
                          >`
                        : ''
                    }
                  `
        }
      </div>
    `;
  }

  private _renderPullRequestsTab() {
    if (this._projects.length === 0) {
      return html`<div class="no-projects">
        No projects synced yet. Run <strong>Sync Now</strong> or edit the
        tracker to choose groups and projects, then sync again.
      </div>`;
    }

    const project = this._selectedProject();
    const empty = `No open ${this._prNoun()} in ${project?.name || 'this project'}.`;
    const errorHost = this._prHost();

    return html`
      <div class="collection-pane">
        <list-toolbar .views=${['list']} ?searchable=${false}>
          <sl-select
            label="Project"
            value=${this._selectedProjectId}
            @sl-change=${this._onProjectFilter}
          >
            <span slot="prefix" class="select-name">Project</span>
            ${this._projects.map(
              (item) =>
                html`<sl-option value=${item.id}>${item.name}</sl-option>`
            )}
          </sl-select>
          <span slot="count">${this._pullRequestsCountLabel()}</span>
        </list-toolbar>
        <p class="live-note">Live from ${errorHost}, refreshed every minute.</p>
        ${
          this._prsLoading && this._pullRequests.length === 0
            ? html`<div class="spinner-container">
                <sl-spinner></sl-spinner>
              </div>`
            : this._pullRequests.length === 0
              ? this._prsError
                ? this._renderPrsError()
                : html`<div class="prs-empty">${empty}</div>`
              : html`
                  <div class="table-scroll">
                    <table class="styled-table">
                      <thead>
                        <tr>
                          <th>Number</th>
                          <th>Title</th>
                          <th>Author</th>
                          <th>Branches</th>
                          <th>Updated</th>
                          <th>
                            <span class="visually-hidden">Actions</span>
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        ${this._pullRequests.map(
                          (pr) => html`
                            <tr>
                              <td>
                                <a
                                  href=${pr.url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  >#${pr.number}</a
                                >
                              </td>
                              <td>${pr.title}</td>
                              <td>${pr.author || ''}</td>
                              ${this._renderPrBranches(pr)}
                              <td title=${pr.updated_at || ''}>
                                ${
                                  pr.updated_at
                                    ? formatRelativeTime(pr.updated_at)
                                    : ''
                                }
                              </td>
                              <td class="actions-cell">
                                <resource-actions
                                  menu-only
                                  .actions=${this._pullRequestRowActions(pr)}
                                ></resource-actions>
                              </td>
                            </tr>
                          `
                        )}
                      </tbody>
                    </table>
                  </div>
                  ${
                    this._prsHasMore
                      ? html`<sl-button
                          class="load-more"
                          size="small"
                          variant="text"
                          ?loading=${this._prsLoading}
                          @click=${() => this._loadMorePullRequests()}
                          >Load more</sl-button
                        >`
                      : ''
                  }
                  ${this._prsError ? this._renderPrsError() : ''}
                `
        }
      </div>
    `;
  }

  private _renderProjectGroups() {
    const groups = this._projectsByOrganization();
    if (groups.length === 0) {
      return html`<div class="no-projects">
        No projects synced yet. Run <strong>Sync Now</strong> or edit the
        tracker to choose groups and projects, then sync again.
      </div>`;
    }

    return html`
      ${groups.map(
        (group) => html`
          <div class="org-group">
            <div class="org-header">
              <sl-icon name="collection"></sl-icon>
              ${group.organization.name}
              <sl-badge class="solid" variant="neutral" pill
                >${group.projects.length}</sl-badge
              >
            </div>
            <div class="projects-list">
              ${this._renderProjectList(group.projects, group.organization.name)}
            </div>
          </div>
        `
      )}
    `;
  }

  render() {
    if (this.workEnabled) {
      const params = (
        this as { location?: { params?: Record<string, string> } }
      ).location?.params;
      return keyed(
        location.href,
        html`<tracker-work
          page="tracker"
          .tracker=${params?.trackerId ?? ''}
          .issue=${params?.issueId ?? ''}
        ></tracker-work>`
      );
    }
    if (this._loading) {
      return html`
        <div
          style="display: flex; justify-content: center; padding: var(--sl-spacing-2x-large);"
        >
          <sl-spinner style="font-size: 2rem;"></sl-spinner>
        </div>
      `;
    }

    if (this._error || !this._tracker) {
      return html`
        <view-header headerText="Tracker details" width="narrow">
          <div slot="top" style="margin-bottom: var(--sl-spacing-small);">
            <sl-button
              variant="text"
              size="small"
              href=${consoleHref('/console/trackers')}
              style="margin-left: -12px;"
            >
              <sl-icon slot="prefix" name="arrow-left"></sl-icon> Back to
              Trackers
            </sl-button>
          </div>
        </view-header>
        <div class="column-layout narrow" style="padding-top: 0;">
          <div class="main-column">
            <sl-alert variant="danger" open>
              <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
              ${this._error || 'Tracker not found'}
            </sl-alert>
          </div>
        </div>
      `;
    }

    const tracker = this._tracker;
    const authorizationState =
      (this._isManagedJira() && !this._jiraFeatureEnabled()) ||
      (this._isManagedBitbucket() && !this._managedFeatureEnabled())
        ? 'unavailable'
        : ((this._isManagedJira() ? this._jiraStatus : this._managedStatus)
            ?.state ?? tracker.authorization_state);
    // Relative in the line, exact in the title: "2d ago" is the fact an
    // operator is checking, a date is what they check it against.
    const createdDate = formatRelativeTime(tracker.created);
    const updatedDate = formatRelativeTime(tracker.last_updated);
    const icon = this._getTrackerIcon();
    const hasAnalytics = this._hasAnyAnalyticsFeature();
    const hasProjects = this._projects.length > 0;

    return html`
      ${
        this._editingTracker
          ? html`<add-tracker-modal
              .tracker=${this._editingTracker}
              @tracker-updated=${this._handleTrackerUpdated}
              @close-modal=${this._closeAddTrackerForm}
            ></add-tracker-modal>`
          : ''
      }
      <view-header headerText=${tracker.name} width="narrow">
        <div slot="top" style="margin-bottom: var(--sl-spacing-small);">
          <sl-button
            variant="text"
            size="small"
            href=${consoleHref('/console/trackers')}
            style="margin-left: -12px;"
          >
            <sl-icon slot="prefix" name="arrow-left"></sl-icon> Back to trackers
          </sl-button>
        </div>
        <div slot="main-column" class="header-actions">
          <resource-actions
            .collapseOverflow=${false}
            .actions=${[
              {
                id: 'edit',
                label: 'Edit',
                icon: 'pencil',
                onClick: () => this.handleEdit(),
              },
              {
                id: 'sync',
                label: 'Sync now',
                icon: 'arrow-repeat',
                loading: this._syncing,
                disabled: this._syncing,
                onClick: () => this.handleSync(),
              },
              // Destructive last, outlined and pushed away from the rest,
              // so Delete is never the button next to Edit (DESIGN.md,
              // "Destructive actions").
              {
                id: 'delete',
                label: 'Delete',
                icon: 'trash',
                variant: 'danger',
                outline: true,
                separated: true,
                onClick: () => this.handleDelete(),
              },
            ]}
          ></resource-actions>
        </div>
      </view-header>
      <div class="column-layout narrow" style="padding-top: 0;">
        <div class="main-column">
          <div class="tracker-header">
            <sl-icon class="tracker-icon" name=${icon}></sl-icon>
            ${renderTrackerStatus({
              ...tracker,
              authorization_state: authorizationState,
            })}
            ${this._renderTokenExpiry(tracker)}
            ${
              hasProjects && this._features.issue_duplicates
                ? html`<sl-button
                    class="similar-issues"
                    size="small"
                    href=${this._buildIssuesUrl('')}
                  >
                    <sl-icon slot="prefix" name="intersect"></sl-icon>
                    Similar issues
                  </sl-button>`
                : nothing
            }
          </div>

          ${
            tracker.auth_type === 'managed_oauth' &&
            !tracker.is_valid &&
            !tracker.last_validation &&
            !tracker.validation_message
              ? html`<p class="initial-sync-help">
                  ${
                    authorizationState === 'connected'
                      ? 'Authorization succeeded. Projects will appear after the first sync completes.'
                      : 'This tracker has not synced yet. Complete authorization and use Sync now to request a sync.'
                  }
                </p>`
              : nothing
          }

          <div class="tracker-meta">
            <span>
              <sl-icon name="tag"></sl-icon>
              ${trackerKindLabel(tracker.tracker_type)}
            </span>
            <span title=${formatLocalDateTime(tracker.created)}>
              <sl-icon name="calendar3"></sl-icon>
              Created ${createdDate}
            </span>
            <span title=${formatLocalDateTime(tracker.last_updated)}>
              <sl-icon name="clock-history"></sl-icon>
              Updated ${updatedDate}
            </span>
            ${
              tracker.url
                ? html`<span>
                    <sl-icon name="link-45deg"></sl-icon>
                    ${tracker.url}
                  </span>`
                : ''
            }
          </div>

          ${this._renderManagedConnection()} ${this._renderJiraConnection()}
          ${this._renderManualJiraWebhook()}
          ${
            this._isAzureDevOps()
              ? html`<azure-devops-webhook-panel
                  .trackerId=${tracker.id}
                ></azure-devops-webhook-panel>`
              : nothing
          }
          ${
            this._isAzureDevOps() && !hasProjects
              ? html`<p class="empty-repository-scope" role="status">
                  <strong>0 repositories imported.</strong>
                  ${
                    !tracker.scope_rules?.some(
                      (rule) =>
                        rule.rule_type === 'INCLUDE' &&
                        rule.scope_type === 'ORGANIZATION'
                    )
                      ? 'No organization is included in the tracker scope. Edit the tracker and select repositories, then sync again.'
                      : tracker.validation_message ||
                        'Sync has not imported any repositories. Check the selected scope and token access, then select Sync Now.'
                  }
                </p>`
              : nothing
          }

          <p class="scope-summary">
            <strong>Scope:</strong> ${this._describeScope()}
            ${
              tracker.scope_rules && tracker.scope_rules.length > 0
                ? html` Use <strong>Edit</strong> to change which groups and
                    projects are scanned.`
                : ''
            }
          </p>

          ${
            this._syncMessage
              ? html`<sl-alert
                  variant="success"
                  open
                  style="margin-bottom: 1rem;"
                >
                  <sl-icon slot="icon" name="check-circle"></sl-icon>
                  ${this._syncMessage}
                </sl-alert>`
              : ''
          }
          ${
            this._error
              ? html`<sl-alert
                  variant="danger"
                  open
                  style="margin-bottom: 1rem;"
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  ${this._error}
                </sl-alert>`
              : ''
          }

          <sl-tab-group @sl-tab-show=${this._onTabShow}>
            <sl-tab
              slot="nav"
              panel="projects"
              ?active=${this._activeTab === 'projects'}
              >Projects</sl-tab
            >
            <sl-tab
              slot="nav"
              panel="issues"
              ?active=${this._activeTab === 'issues'}
              >Issues</sl-tab
            >
            ${
              this._supportsPullRequests()
                ? html`<sl-tab
                    slot="nav"
                    panel="pull-requests"
                    ?active=${this._activeTab === 'pull-requests'}
                    >${this._prTabLabel()}</sl-tab
                  >`
                : ''
            }
            <sl-tab-panel name="projects">
              <div class="section-header">
                <h2 class="section-title">
                  Synced projects
                  ${
                    hasProjects
                      ? html`<sl-badge class="solid" variant="neutral" pill
                          >${this._projects.length}</sl-badge
                        >`
                      : ''
                  }
                </h2>
              </div>
              ${this._renderProjectGroups()}
            </sl-tab-panel>
            <sl-tab-panel name="issues">
              ${this._renderIssuesTab()}
            </sl-tab-panel>
            ${
              this._supportsPullRequests()
                ? html`<sl-tab-panel name="pull-requests">
                    ${this._renderPullRequestsTab()}
                  </sl-tab-panel>`
                : ''
            }
          </sl-tab-group>

          <sl-divider></sl-divider>

          <div class="section-header">
            <h2 class="section-title">Issue analytics</h2>
            ${
              hasProjects && !this._features.issue_duplicates
                ? html`<sl-button
                    variant="text"
                    size="small"
                    href=${this._buildIssuesUrl('')}
                  >
                    Similar issues
                  </sl-button>`
                : ''
            }
          </div>

          ${
            hasAnalytics && hasProjects
              ? html`
                  <div class="analytics-grid">
                    ${
                      this._features.issue_duplicates
                        ? html`
                            <a
                              href=${this._buildIssuesUrl('')}
                              style="text-decoration: none; color: inherit;"
                            >
                              <sl-card class="analytics-card">
                                <div class="card-header">
                                  <sl-icon name="intersect"></sl-icon>
                                  <h3>Similar issues</h3>
                                </div>
                                <p>
                                  Find duplicate and overlapping issues across
                                  ${this._projects.length} synced
                                  project${this._projects.length === 1 ? '' : 's'}.
                                </p>
                              </sl-card>
                            </a>
                          `
                        : ''
                    }
                    ${
                      this._features.issue_compliance
                        ? html`
                            <a
                              href=${this._buildIssuesUrl('/compliance')}
                              style="text-decoration: none; color: inherit;"
                            >
                              <sl-card class="analytics-card">
                                <div class="card-header">
                                  <sl-icon name="clipboard-check"></sl-icon>
                                  <h3>Compliance</h3>
                                </div>
                                <p>
                                  Evaluate issue quality against compliance
                                  metrics for synced projects.
                                </p>
                              </sl-card>
                            </a>
                          `
                        : ''
                    }
                    ${
                      this._features.issue_dependencies
                        ? html`
                            <a
                              href=${this._buildIssuesUrl('/dependencies')}
                              style="text-decoration: none; color: inherit;"
                            >
                              <sl-card class="analytics-card">
                                <div class="card-header">
                                  <sl-icon name="diagram-3"></sl-icon>
                                  <h3>Dependencies</h3>
                                </div>
                                <p>
                                  Detect unmapped dependencies between issues in
                                  synced projects.
                                </p>
                              </sl-card>
                            </a>
                          `
                        : ''
                    }
                  </div>
                `
              : html`
                  <div class="no-analytics">
                    ${
                      !hasProjects
                        ? 'Issue analytics become available after projects sync. Run Sync Now once scope is configured.'
                        : 'Issue analytics features are not enabled for this instance.'
                    }
                  </div>
                `
          }
        </div>
      </div>
    `;
  }
}
