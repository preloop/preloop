import '../../components/answer-window';
import {
  matchesAudience,
  type Audience,
} from '../../components/server-audience';
import { approvalRouteLabel } from '../../utils/approval-route-label';
import { observeToolLabels } from '../../utils/tool-label';
import { EditorSession } from '../../utils/editor-session';
import { editorIdentity } from '../../utils/rule-editor-review';
import {
  approvalWarning,
  canReviewPreset,
  canSetBulkRule,
  completeInventory,
  enabledPresetTool,
  expectedRules,
  presetSnapshot,
  presetService,
  presetVerified,
  PresetSelection,
  presetStyles,
  type Choices,
  saveReadPreset,
} from '../../components/read-only-preset';
import {
  getConsoleAuthIdentity,
  getConsoleReaderIdentity,
} from '../../utils/console-auth-identity';
import {
  builtinTools,
  useToolsDirectory,
  serviceQuery,
} from '../../components/tools-route';
import { resumeSetupAddress } from '../../components/connection-setup-page';
import '../../components/builtin-tools';
import '../../components/connection-note';
import '../../components/rule-directory';
import { focusFormTitle, type FormRequest } from '../../services/console-form';
import {
  consoleHref,
  consolePanel,
  toolsSetup,
} from '../../console-route-aliases';
import {
  currentConsoleSession,
  consoleSessionReady,
  consoleSessionResolving,
  type ConsoleSession,
} from '../../console-session';
import { runnerEditor, runnerSetup } from '../../components/runner-server';
import '../../components/server-inventory';
import '../../components/code-read-settings';
import './connections-view';
import type { ConnectionsView } from './connections-view';
import type { ServerInventory } from '../../components/server-inventory';
import {
  getConsolePreferences,
  isNewConsole,
  subscribeConsolePreferences,
} from '../../utils/console-preferences';
import {
  assignmentBlocker,
  toolSetRequest,
  type MemberAccess,
  type ToolSet,
} from '../../services/tool-sets';
import {
  focusTitle,
  request,
  withMemberStates,
} from '../../components/tool-directory';
import '../../components/approval-readiness';
import { REST_API_PREFIX } from '../../api-path';
import { ConsoleStatus } from '../../controllers/console-status';
import { replaceListFilters } from '../../utils/list-filter-url';
import {
  LitElement,
  html,
  css,
  unsafeCSS,
  nothing,
  type TemplateResult,
} from 'lit';
import { keyed } from 'lit/directives/keyed.js';
import { customElement, state } from 'lit/decorators.js';
import {
  ApiError,
  onApiCachesInvalidated,
  tokenSubject,
  getTools,
  getToolsSummary,
  getMCPServers,
  getMcpServerCatalogEntry,
  getMCPServer,
  deleteMCPServer,
  scanMCPServer,
  createToolConfiguration,
  updateToolConfiguration,
  getApprovalWorkflows,
  deleteApprovalWorkflow,
  getFeatures,
  getUserProfile,
  invalidateUserProfileCache,
  getAIModels,
  getToolUsageStats,
  saveSuggestedRules,
  type RuleAction,
  reorderAccessRules,
  deleteAccessRule,
  fetchWithAuth,
  getAccountGovernanceDefaults,
  updateAccountGovernanceDefaults,
  getAccountAgent,
  getAccountAgents,
  listConnectedMcpClients,
} from '../../api';
import type {
  AccountGovernanceDefaults,
  AccountGovernanceDefaultsResponse,
  McpDefault,
} from '../../types';
import { changeServerStatus } from '../../components/mcp-server-form';
import type { MCPServerForm } from '../../components/mcp-server-form';
import '../../components/upstream-connections';
import { withGuideLink } from '../../utils/internal-address';
import type {
  MemberStatus,
  UpstreamConnections,
} from '../../components/upstream-connections';
import {
  signInFailure,
  serverProblem,
  watchPendingSignIns,
  knownState,
  personalServer,
  signInError,
  temporarySignInFailure,
  registerClientAgain,
} from '../../utils/mcp-sign-in';
import {
  clearRuleSuggestions,
  pendingRuleSuggestions,
  readPendingReview,
} from '../../utils/pending-rule-suggestions';
import type { SavedSuggestedRule } from '../../api';
import '../../components/server-rule-suggestions';
import '../../components/code-rule-presets';
import '../../components/code-protection-preview';
import { isUpstreamExecutor } from '../../utils/upstream-executor';
import { canReviewToolRule } from '../../utils/rule-authority';
import '../../components/tools-editor-component';
import {
  clientServers,
  type MCPSetupDialog,
} from '../../components/mcp-setup-dialog';
import {
  includesSetupTool,
  type McpConnectionSetup,
} from '../../components/mcp-connection-setup';
import type { UserProfile } from '../../api';
import {
  canManageServer,
  canWriteToolRules,
  hasPermission,
} from '../../permissions';
import { canConfigureTool } from '../../utils/rule-authority';
import { pageTitle } from '../../utils/page-title';
import '../../components/tools-page-header';
import '../../components/connected-mcp-clients';
import {
  selectedSetBlocker,
  type ToolSetsPanel,
} from '../../components/tool-sets-panel';
import '../../components/approval-workflow-dialog';
import { approvalIntentViewer } from '../../components/approval-intent-setting';
import '../../components/list-toolbar';
import type { Tool, ApprovalWorkflow } from '../../components/tool-card';
import type { MCPServer } from '../../components/mcp-server-card';
import type { AccessRuleSummary } from '../../components/governance-rule-set-editor';
import {
  loadViewMode,
  saveViewMode,
  type ListViewMode,
} from '../../utils/view-mode';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/menu-label/menu-label.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import '@shoelace-style/shoelace/dist/components/tag/tag.js';
import consoleStyles from '../../styles/console-styles.css?inline';

import {
  NATIVE_ADAPTERS,
  nativeAdapterGroupName,
  SEEN_FROM_AGENTS_LABEL,
  type ToolWithRules,
} from '../../components/tools-editor-component';
import type { GatewayUsageByTool } from '../../types';
import { consoleDialogStyles } from '../../styles/console-dialog';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import { ruleActionLabel } from '../../utils/rule-actions';
import { CODE_RULE_GUIDANCE } from '../../utils/rule-words';
import { Router, type RouterLocation, type RouterCommands } from '../../router';
import {
  hasFileDraft,
  discardFileDraft,
  confirmDiscardYaml,
  staysInRules,
} from './rule-file-draft';
import '../../components/view-header';
import {
  TOOL_SORTS,
  serverAccessText,
  toolCountsAsEnabled,
  countTools,
  isToolSort,
  searchRank,
  serverLocation,
  toolHasRules,
  type ToolSort,
  toolRowKey,
} from '../../utils/tools-organisation';
import type {
  ToolSectionsState,
  ToolsEditorAgent,
} from '../../components/tools-editor-component';

type ToolsTab = 'clients' | 'mcp' | 'native' | 'workflows';

interface ToolsFilters {
  query: string;
  statuses: string[];
  servers: string[];
  rules: string[];
  workflows: string[];
}

/** How the page was left: kept in the URL with the filters. */
interface ToolsLayout {
  sort: ToolSort;
  open: string[];
  closed: string[];
}

interface NativeShellPreset {
  name: string;
  description: string;
  rules: Array<{
    id: string;
    label: string;
    checked_against: Array<{ command: string; matches: boolean }>;
  }>;
}

const destructiveShellPresetPath = `${REST_API_PREFIX}/tools/presets/destructive-shell`;

const EMPTY_LAYOUT: ToolsLayout = { sort: 'rules', open: [], closed: [] };

/**
 * Servers per page once the server list pages. Measured on the editor with
 * every section open, 30 tools each (a section lists at most 25), Chrome at
 * 4x CPU throttling for a mid-range laptop: 40 servers render in about
 * 1.2 s and re-render in 0.34 s, linearly (80 servers: 2.2 s). Up to 40
 * servers is one list; above that the list pages 40 servers at a time.
 */
export const SERVER_PAGE_THRESHOLD = 40;

const STATUS_LABELS: Record<string, string> = {
  enabled: 'Enabled',
  disabled: 'Disabled',
  unavailable: 'Unavailable',
};
const RULE_LABELS: Record<string, string> = {
  with_rules: 'With rules',
  no_rules: 'No rules',
  require_approval: 'Require approval',
  allowed: 'Allowed',
  blocked: 'Blocked',
};

interface NativeFilters {
  query: string;
  agents: string[];
  rules: string[];
}

const TAB_STORAGE_KEY = 'preloop.tools.tab';
const MCP_SETUP_RESUME = 'preloop.tools.mcpSetup';
const MCP_SETUP_SCOPE = MCP_SETUP_RESUME + '.scope';

function setupScope(): string {
  return JSON.stringify([
    getConsolePreferences().scope,
    tokenSubject(localStorage.getItem('accessToken')),
  ]);
}

const VIEW_MODE_KEY = 'preloop.tools.view_mode';
// Cards only until the flat table lands; a List/Cards toggle would persist
// a choice that does not change the page.
const TOOLS_VIEWS: ListViewMode[] = ['cards'];
const EMPTY_FILTERS: ToolsFilters = {
  query: '',
  statuses: [],
  servers: [],
  rules: [],
  workflows: [],
};
const EMPTY_NATIVE_FILTERS: NativeFilters = {
  query: '',
  agents: [],
  rules: [],
};

function isToolsTab(value: string | null | undefined): value is ToolsTab {
  return (
    value === 'clients' ||
    value === 'mcp' ||
    value === 'native' ||
    value === 'workflows'
  );
}

function selectValue(event: Event): string {
  const select = event.target as HTMLElement & { value: string | string[] };
  const value = Array.isArray(select.value) ? select.value[0] : select.value;
  return value || '';
}

// Only a server-level callback can finish a new server's access choice.
// Personal and assigned sign-ins have their own destinations.
function returnedConnectionMode(
  url: URL,
  oauth: URLSearchParams,
  serverId: string
): MCPServer['connection_mode'] {
  if (
    url.pathname !== '/console/tools' ||
    (url.search && url.search !== '?tab=mcp') ||
    oauth.getAll('setup_mcp').length !== 1 ||
    oauth.getAll('server').some((id) => id !== serverId) ||
    oauth.size !== (oauth.has('server') ? 2 : 1)
  )
    return;
  switch (oauth.get('setup_mcp')) {
    case 'success':
      return 'shared';
    case 'discovery':
      return 'per_member';
  }
}

function sameMember(a: UserProfile | null, b: UserProfile | null): boolean {
  return (
    !!a?.id &&
    a.id === b?.id &&
    a.account_id === b.account_id &&
    a.person_id === b.person_id
  );
}

function sameReviewer(
  member: UserProfile | null,
  profile: UserProfile
): boolean {
  return (
    !!member &&
    editorIdentity(member) === editorIdentity(profile) &&
    canWriteToolRules(profile.permissions)
  );
}

/** Match the original service once, including its owner and grant revision. */
function reviewedServer(
  profile: UserProfile,
  target: MCPServer,
  servers: MCPServer[]
): MCPServer | undefined {
  const matches = servers.filter((row) => row.id === target.id);
  const current = matches[0];
  if (
    matches.length === 1 &&
    !current.is_shared &&
    !current.read_only &&
    (!current.account_id || current.account_id === profile.account_id) &&
    presetService(current) === presetService(target)
  )
    return current;
}

@customElement('tools-view')
export class ToolsView extends LitElement {
  @state() private audience: Audience = 'visible';
  private checkingSignIns?: number;
  private readonly signInCurrent = watchPendingSignIns(
    this,
    () =>
      this.initialized &&
      !this.directorySession &&
      !this.disposed &&
      !this.toolsDenied &&
      (this.checkingSignIns === this.toolsLoadGeneration ||
        this.mcpServers.some(
          (s) => personalServer(s) && s.member_connection_state === 'connecting'
        )),
    (signal) => this.refreshSignIns(signal),
    () => {
      if (this.initialized) this.retireTools();
      this._clearMcpSetupReturn();
    }
  );

  /** Keep passive reads independent of setup edits and explicit refreshes. */
  private async refreshSignIns(signal: AbortSignal): Promise<void> {
    if (this.refreshing || this.loading) return;
    const generation = this.toolsLoadGeneration;
    const previous = this.mcpServers;
    // Settling the last pending row must not cancel an outstanding access
    // check. A new Tools load still supersedes the whole request.
    const sameLoad = () =>
      !signal.aborted &&
      this.signInCurrent() &&
      generation === this.toolsLoadGeneration;
    const current = () => sameLoad() && this.mcpServers === previous;
    this.checkingSignIns = generation;
    try {
      const options = { cache: 'no-store', passive: true, signal } as const;
      const read = async <T>(path: string): Promise<T> => {
        const response = await fetchWithAuth(REST_API_PREFIX + path, options);
        if (!response.ok)
          throw new ApiError('Access unavailable.', response.status);
        return response.json();
      };
      const selected = this.selectedToolSet;
      const [servers, profile, access, sets] = await Promise.all([
        getMCPServers(options),
        read<UserProfile>('/auth/users/me'),
        this.memberAccess ? read<MemberAccess>('/tool-sets/mine') : null,
        selected ? read<ToolSet[]>('/tool-sets') : null,
      ]);
      if (!sameLoad()) return;
      if (
        !profile?.id ||
        profile.enroll_only ||
        profile.id !== this.currentUser?.id ||
        profile.account_id !== this.currentUser.account_id ||
        profile.person_id !== this.currentUser.person_id ||
        JSON.stringify(profile.permissions) !==
          JSON.stringify(this.currentUser.permissions) ||
        JSON.stringify(access) !== JSON.stringify(this.memberAccess)
      ) {
        this.clearTools();
        this.setupError = 'Access changed. Refresh tools.';
        return;
      }
      if (
        selected &&
        this.selectedToolSet === selected &&
        !sets?.some(
          (set) =>
            set.id === selected.id &&
            set.enabled &&
            set.slug === selected.slug &&
            set.read_only === selected.read_only &&
            set.approve_changes === selected.approve_changes &&
            set.include_builtins === selected.include_builtins &&
            JSON.stringify(set.members) === JSON.stringify(selected.members) &&
            JSON.stringify(set.rules) === JSON.stringify(selected.rules)
        )
      ) {
        this.showSetupDialog = false;
        this.selectedToolSet = null;
        this.selectionLost = true;
        this.renderRoot
          .querySelector<ToolSetsPanel>('tool-sets-panel')
          ?.refreshSets(sets ?? []);
      }
      if (!current()) return;
      const fresh = new Map<string, MCPServer>(servers.map((s) => [s.id, s]));
      const targets = previous.filter(personalServer);
      const legacy = targets.flatMap(({ id }) => {
        const server = fresh.get(id);
        return server &&
          personalServer(server) &&
          server.member_connection_state === undefined
          ? [server]
          : [];
      });
      if (legacy.length) {
        const resolved = await withMemberStates(legacy, signal, profile);
        for (const row of resolved) fresh.set(row.id, row);
      }
      if (!current()) return;
      const removed = new Set<string>();
      const rows = targets.map((old) => {
        const server = fresh.get(old.id);
        if (
          !server ||
          !personalServer(server) ||
          server.grant_revision !== old.grant_revision ||
          server.account_id !== old.account_id ||
          server.owner_user_id !== old.owner_user_id ||
          server.auth_type !== old.auth_type ||
          server.url !== old.url ||
          server.name !== old.name
        ) {
          removed.add(old.id);
          return { server_id: old.id, state: null };
        }
        return {
          server_id: old.id,
          state: server.member_connection_state ?? null,
          sign_in_error: server.member_sign_in_error,
        };
      });
      if (removed.size) {
        this.mcpServers = previous.filter((s) => !removed.has(s.id));
        if (this.editingMCPServer && removed.has(this.editingMCPServer.id))
          this.editingMCPServer = null;
        this.showSetupDialog = false;
        this.setupError = 'Services changed. Refresh tools.';
      }
      // The list can already have a newer answer. Recheck before replacing
      // either copy, but withdraw removed and unavailable grants immediately.
      const changes = rows.filter(
        (row, i) =>
          row.state !== targets[i].member_connection_state ||
          signInError(row.state, row.sign_in_error) !==
            targets[i].member_sign_in_error
      );
      if (
        !removed.size &&
        changes.length &&
        changes.every((row) => knownState(row.state))
      ) {
        const list = this.renderRoot.querySelector<UpstreamConnections>(
          'upstream-connections'
        );
        if (list && (await list.refreshMembers(previous, changes, signal)))
          return;
        if (!current()) return;
      }
      if (rows.length) this._updateMemberConnections(rows);
    } catch (error) {
      if (!sameLoad() || temporarySignInFailure(error)) return;
      this.clearTools();
      this.setupError = 'Could not refresh connections. Refresh tools.';
    } finally {
      this.checkingSignIns = undefined;
    }
  }

  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private tools: ToolWithRules[] = [];
  @state() private mcpServers: MCPServer[] = [];
  @state() private approvalPolicies: ApprovalWorkflow[] = [];
  @state() private shellPreset: NativeShellPreset | null = null;
  @state() private shellPresetWorkflow = '';
  @state() private shellPresetBusy = false;
  @state() private shellPresetError = '';

  @state() private loading = true;
  @state() private refreshing = false;
  private hasLoadedTools = false;
  private filterSearchTimer: number | null = null;
  private nativeSearchTimer: number | null = null;
  @state() private error: string | null = null;
  // Account-wide native tool-approval defaults (inherited by agents).
  @state() private governanceResponse?: AccountGovernanceDefaultsResponse;
  private get governanceDefaults(): AccountGovernanceDefaults | null {
    return this.governanceResponse?.defaults ?? null;
  }
  @state() private governanceOverrideAgents: {
    id: string;
    name: string;
  }[] = [];
  @state() private savingGovernanceDefaults = false;
  @state() private governanceSaveError: string | null = null;
  @state() private governanceLoadFailed = false;
  @state() private isAddingMCPServer = false;
  @state() private editingMCPServer: MCPServer | null = null;
  @state() private memberAccess: MemberAccess | null = null;
  @state() private fullCatalogue = false;
  private get assignments() {
    return this.memberAccess?.assignments ?? [];
  }
  private get limited(): boolean {
    return (
      !this.fullCatalogue &&
      (this.assignments.length > 0 ||
        this.tools.some((tool) => tool.in_tool_sets != null))
    );
  }
  private get visibleServers(): MCPServer[] {
    if (!this.limited) return this.mcpServers;
    const ids = new Set(this._mcpTools().map((tool) => tool.source_id));
    return this.mcpServers.filter((server) => ids.has(server.id));
  }
  @state() private selectionLost = false;
  @state() private toolsDenied = false;
  @state() private setupError = '';
  private releaseApi?: () => void;

  private get setupBlocked(): boolean {
    return this.toolsDenied || !!this.clientBlocker;
  }

  private setupReturn?: AbortController;

  private openSetupDialog(): void {
    if (this.setupBlocked) return;
    this.setupReturn?.abort();
    this.showSetupDialog = true;
  }

  private get connectAgentButton(): HTMLElement | null {
    return this.renderRoot.querySelector('[data-connect-agent]');
  }

  private restoreSetupFocus(event: Event): void {
    const dialog = event.composedPath()[0];
    const opener = this.connectAgentButton;
    if (
      !(dialog instanceof SlDialog) ||
      dialog.getRootNode() !==
        (event.currentTarget as HTMLElement).shadowRoot ||
      isNewConsole() ||
      !opener
    )
      return;

    // A new focus destination wins, even if it blurs before the hide finishes.
    this.setupReturn?.abort();
    const pending = (this.setupReturn = new AbortController());
    const { signal } = pending;
    document.addEventListener('focusin', () => pending.abort(), {
      capture: true,
      signal,
    });
    const restore = (): void => {
      if (signal.aborted) return;
      pending.abort();
      if (
        dialog.isConnected &&
        !dialog.open &&
        !this.showSetupDialog &&
        !this.setupBlocked &&
        !isNewConsole() &&
        opener === this.connectAgentButton &&
        !opener.closest('[hidden], [inert], [disabled]') &&
        !document.documentElement.classList.contains('sl-scroll-lock') &&
        (document.activeElement === document.body ||
          dialog.matches(':focus-within'))
      )
        opener.focus();
    };
    // Close can still own focus at sl-after-hide. Let Shoelace finish its
    // queued return to the outer shadow host before focusing the button.
    dialog.addEventListener(
      'sl-after-hide',
      (hide) => {
        if (hide.target === dialog) setTimeout(restore);
      },
      { signal }
    );
  }

  private async reviewToolSet(): Promise<void> {
    if (!this.memberAccess) return this.loadData();
    this.selectionLost = false;
    await this.updateComplete;
    this.connectAgentButton?.focus();
  }
  private panelRevision = 0;

  private clearSelection(): void {
    this.selectionLost = true;
    this.selectedToolSet = null;
    this.panelRevision++;
  }

  private get clientBlocker(): string {
    if (this.toolsContextLoading || this.refreshing)
      return 'Checking tool set access…';
    if (this.setupError) return this.setupError;
    if (this.selectionLost)
      return 'Tool set access changed. Choose a tool set again before connecting.';
    if (!this.currentUser?.id || this.currentUser.enroll_only)
      return 'Could not verify this membership.';
    return (
      selectedSetBlocker(this.selectedToolSet) ||
      assignmentBlocker(this.memberAccess)
    );
  }

  private clientServers(): MCPServer[] {
    if (!this.showSetupDialog || this.clientBlocker) return [];
    const set = this.selectedToolSet;
    const ids = new Set(
      this.tools
        .filter(
          (tool) =>
            tool.is_enabled &&
            !tool.missing_tool &&
            !tool.shadowed &&
            tool.is_supported !== false &&
            (!this.assignments.length || tool.in_tool_sets === true) &&
            (!set || includesSetupTool(set, tool))
        )
        .map((tool) => tool.source_id)
    );
    return this.mcpServers.filter((server) => ids.has(server.id));
  }
  private get permissions() {
    return this.currentUser && !this.currentUser.enroll_only
      ? this.currentUser.permissions
      : [];
  }
  private can(permission: string): boolean {
    return hasPermission(this.permissions, permission);
  }
  // /mine checks the same account authority as per-member discovery.
  // An absent permissions array alone only indicates that RBAC is off.
  private get canManageConnections(): boolean {
    return (
      !!this.currentUser?.id &&
      !this.currentUser.enroll_only &&
      this.memberAccess?.can_manage === true
    );
  }

  private canConfigure(server: MCPServer): boolean {
    return (
      !server.read_only &&
      !server.is_shared &&
      (server.connection_mode !== 'per_member' || this.canManageConnections)
    );
  }

  @state() private currentUser: UserProfile | null = null;
  @state() private mcpSetupRequested = false;
  @state() private mcpSetupComplete = false;
  @state() private guideExpanded = false;

  private get mcpSetupOpen(): boolean {
    // A selected service or an OAuth return always resumes its setup step.
    if (this.mcpSetupServer || !this.mcpSetupComplete)
      return this.mcpSetupRequested;
    return (
      this.guideExpanded &&
      (this.mcpSetupRequested ||
        (this.activeTab === 'mcp' &&
          !new URLSearchParams(location.search).has('connect')))
    );
  }

  @state() private mcpSetupServer = '';
  @state() private mcpSetupInventoryReady = false;
  @state() private showSetupDialog = false;
  @state() private features: { [key: string]: boolean | string[] } = {};
  @state() private selectedToolSet: ToolSet | null = null;
  @state() private activeTab: ToolsTab = 'mcp';
  @state() private viewMode: ListViewMode = loadViewMode(VIEW_MODE_KEY);
  @state() private filters: ToolsFilters = { ...EMPTY_FILTERS };
  @state() private layout: ToolsLayout = { ...EMPTY_LAYOUT };
  @state() private nativeLayout: ToolsLayout = { ...EMPTY_LAYOUT };
  /** Enrolled agents, to say which agent import added a server. */
  @state() private importAgents: ToolsEditorAgent[] = [];
  @state() private detailId: string | null = null;
  @state() private detailQuery = '';
  @state() private mcpFiltersExpanded = false;
  @state() private nativeFilters: NativeFilters = { ...EMPTY_NATIVE_FILTERS };
  @state() private isExporting = false;
  @state() private oauthFailure = 'Start sign-in again from the server.';
  @state() private oauthRecovery: { id: string; apiKey: boolean } | null = null;
  @state() private editingWithKey = false;
  @state() private oauthAlert: 'success' | 'discovery' | 'error' | null = null;
  /** The rules saved from a server's suggestions, until dismissed. */
  @state() private starterNotice: {
    counts: string;
    summaries: string[];
    server?: Pick<MCPServer, 'id' | 'name'>;
  } | null = null;
  @state() private mcpDefault: McpDefault | null = null;
  @state() private showCodeReads = false;
  @state() private codeModeServerId: string | null = null;
  @state() private accessServer: MCPServer | null = null;
  @state() private accessSaving = false;
  @state() private presetOnly = false;
  @state() private presetReady = false;
  private unverifiedPresetServer?: string;
  @state() private checkingPreset = false;
  @state() private presetSaved: SavedSuggestedRule[] | null = null;
  @state() private showInspection = false;
  @state() private accessError = '';
  /** The server whose suggested rules are open, and how long to wait. */
  @state() private suggestRulesFor: {
    server: MCPServer;
    waitSeconds: number;
    authoring: boolean;
  } | null = null;
  @state() private bulkServer: MCPServer | null = null;
  @state() private bulkFilter = '';
  @state() private bulkSelected = new Set<string>();
  @state() private bulkAction: RuleAction = 'require_approval';
  @state() private bulkSaving = false;
  @state() private bulkError = '';
  @state() private hasDefaultAIModel = false;
  @state() private toolUsageStats: GatewayUsageByTool[] = [];

  // Approval route dialog
  @state() private showPolicyDialog = false;
  @state() private editingPolicy: ApprovalWorkflow | null = null;

  static styles = [
    consoleDialogStyles,
    presetStyles,
    unsafeCSS(consoleStyles),
    css`
      @media (max-width: 767px), (pointer: coarse) {
        connections-view [slot='more'] {
          --sl-input-height-small: 44px;
        }
        connections-view [slot='more'] sl-menu-item::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
      sl-tab-group[page-tabs]::part(nav) {
        display: none;
      }

      .access-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }

      .read-preset {
        padding: var(--sl-spacing-medium);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        margin-block-end: var(--sl-spacing-medium);
      }
      .preset-dialog .read-preset {
        padding: 0;
        margin: 0;
        border: none;
      }
      .preset-dialog::part(title) {
        overflow-wrap: anywhere;
      }
      .preset-dialog::part(body) {
        padding-block-start: 0;
      }
      .preset-dialog .access-actions {
        justify-content: flex-end;
      }
      .read-preset p {
        margin-block: var(--sl-spacing-small);
        font-size: var(--sl-font-size-small);
      }
      .read-preset summary {
        cursor: pointer;
        padding-block: var(--sl-spacing-x-small);
      }
      .read-preset ul {
        padding-inline-start: var(--sl-spacing-large);
        line-height: var(--sl-line-height-normal);
        max-height: 10rem;
        overflow: auto;
        overflow-wrap: anywhere;
        margin-block: var(--sl-spacing-x-small);
      }
      .read-preset sl-button {
        margin-top: var(--sl-spacing-small);
      }

      .shell-preset-dialog sl-select {
        margin-block-end: var(--sl-spacing-medium);
      }
      .shell-preset-dialog details {
        padding: var(--sl-spacing-x-small) 0;
      }
      .shell-preset-dialog summary {
        cursor: pointer;
      }

      mcp-setup-dialog {
        display: contents;
      }

      [data-setup-guide] {
        align-self: flex-start;
        width: fit-content;
      }

      .tab-intro {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta, var(--sl-font-size-small));
        margin: 0 0 var(--sl-spacing-small);
      }

      .filter-chips {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
        margin: var(--sl-spacing-x-small) 0 var(--sl-spacing-small);
      }
      .sort-select {
        min-width: 10rem;
      }
      .summary-strip {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 8px 0;
        padding: 12px 0;
        border-top: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        border-bottom: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        margin-bottom: var(--sl-spacing-medium);
        color: var(--sl-color-neutral-900);
        font-size: var(--console-text-body, var(--sl-font-size-small));
        font-variant-numeric: tabular-nums;
      }

      .strip-sep {
        color: var(--console-meta-color, var(--sl-color-neutral-500));
        margin: 0 8px;
      }

      .strip-count {
        background: none;
        border: none;
        padding: 0;
        color: inherit;
        font: inherit;
        font-variant-numeric: tabular-nums;
        cursor: pointer;
      }

      .strip-count:hover {
        color: var(--sl-color-primary-700);
      }

      .strip-count.active {
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-primary-700);
      }

      /* Meta note at the end of a summary strip (token cost on MCP, the
         account default on Native). */
      .strip-note {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
      }

      .strip-note strong {
        font-variant-numeric: tabular-nums;
        color: var(--sl-color-neutral-900);
      }

      .toolbar-wrap {
        width: 100%;
        margin-bottom: var(--sl-spacing-medium);
      }

      .toolbar-wrap [slot='count'] {
        white-space: normal;
        overflow-wrap: anywhere;
      }

      view-header [hidden] {
        display: none;
      }
      .back-to-tools {
        display: inline-flex;
        align-items: center;
        gap: 0.4em;
        color: var(--sl-color-primary-600);
        margin-block: 0.5rem;
      }
      .mcp-filter-toggle {
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-0);
        color: var(--sl-color-neutral-700);
        font: inherit;
        min-height: 44px;
        padding: 0 var(--sl-spacing-medium);
        cursor: pointer;
      }
      .mcp-filter-toggle:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }

      .mcp-filter-controls {
        display: none;
      }

      .mcp-filter-controls.expanded {
        display: contents;
      }

      .mcp-filter-controls sl-select {
        min-width: 180px;
      }

      @media (max-width: 640px) {
        .mcp-filter-toggle {
          display: inline-block;
        }

        .mcp-filter-controls {
          display: none;
          flex: 1 1 100%;
          grid-template-columns: repeat(2, minmax(0, 1fr));
          gap: var(--sl-spacing-small);
        }

        .mcp-filter-controls.expanded {
          display: grid;
        }

        .mcp-filter-controls sl-select {
          min-width: 0;
          width: 100%;
        }
      }

      sl-select::part(form-control-label) {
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

      .defaults-strip {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
        padding: 12px 0;
        border-top: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        border-bottom: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        margin-bottom: var(--sl-spacing-medium);
      }

      .defaults-strip-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 8px 12px;
      }

      .defaults-strip .meta-line {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta, var(--sl-font-size-small));
      }

      .defaults-strip .governance-notice {
        color: var(--sl-color-warning-700);
        font-size: var(--sl-font-size-small);
        display: flex;
        gap: 6px;
        align-items: center;
      }

      .defaults-strip .governance-error {
        color: var(--sl-color-danger-600);
        font-size: var(--sl-font-size-small);
      }

      .native-empty {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-body, var(--sl-font-size-small));
        padding: var(--sl-spacing-large) 0;
      }

      .tools-placeholder {
        display: grid;
        gap: 1rem;
      }
      .tools-placeholder sl-skeleton {
        height: 2rem;
      }
      .tools-placeholder .summary-placeholder {
        padding: 0.75rem 0;
        border-block: 1px solid var(--console-hairline);
      }
      .tools-placeholder .summary-placeholder sl-skeleton {
        width: min(100%, 32rem);
        height: 1.25rem;
      }
      .tool-count {
        display: inline-block;
        min-width: 3ch;
        text-align: left;
        font-variant-numeric: tabular-nums;
      }
      .loading-indicator {
        display: flex;
        justify-content: center;
        align-items: center;
        height: 200px;
      }

      .empty-state {
        text-align: center;
        padding: var(--sl-spacing-x-large);
        color: var(--console-meta-color);
      }
    `,
  ];

  @state() private directorySession?: ConsoleSession;
  @state() private directoryAddress = '';
  private connectionServers: MCPSetupDialog['servers'] = [];
  @state() private connectionAccess?: MemberAccess;
  @state() private connectionError = '';
  @state() private connectionRead?: AbortController;

  private resetConnection(): void {
    this.connectionRead?.abort();
    this.connectionRead = undefined;
    this.connectionError = '';
    this.connectionAccess = undefined;
    this.connectionServers = [];
  }

  private async closeConnection(): Promise<void> {
    this.resetConnection();
    await this.updateComplete;
    this.renderRoot
      .querySelector<ServerInventory>('server-inventory')
      ?.focusAgentAction();
  }

  /** Recheck this membership on each open, even when the directory is warm. */
  private async connectAgent(): Promise<void> {
    const session = this.directorySession;
    if (
      !session ||
      session.cache.disposed ||
      !hasPermission(session.permissions, 'view_tools')
    )
      return;
    const previous = this.connectionAccess;
    this.resetConnection();
    const { signal } = (this.connectionRead = new AbortController());
    try {
      const mine = await request<MemberAccess>('/tool-sets/mine', {
        signal,
        cache: 'no-store',
      });
      if (signal.aborted || !this.policyScopeCurrent(session)) return;
      this.connectionError = assignmentBlocker(mine);
      if (this.connectionError) return;
      if (
        previous &&
        JSON.stringify(previous.assignments) !==
          JSON.stringify(mine.assignments)
      ) {
        this.connectionError =
          'Tool set access changed. Reopen setup to review the endpoint.';
        return;
      }
      const servers = await clientServers(session, signal);
      if (signal.aborted || !this.policyScopeCurrent(session)) return;
      this.connectionServers = servers;
      this.connectionAccess = mine;
    } catch {
      if (!signal.aborted && this.policyScopeCurrent(session))
        this.connectionError = 'Could not verify your assigned tool sets.';
      return;
    } finally {
      if (!signal.aborted) this.connectionRead = undefined;
    }
    await this.updateComplete;
    const dialog =
      this.renderRoot.querySelector<MCPSetupDialog>('mcp-setup-dialog');
    if (dialog && !signal.aborted && this.policyScopeCurrent(session))
      await focusTitle(dialog);
  }
  @state() private resolving = false;
  private unsubscribeFrame?: () => void;
  private unsubscribeScope?: () => void;
  private initialized = false;
  private _tabFromMemory = false;
  private disposed = false;

  constructor() {
    super();
    observeToolLabels(this);
  }

  /** Wait for the shell's choice before consulting the classic remembered tab. */
  connectedCallback(): void {
    super.connectedCallback();
    this.initialized = false;
    this.disposed = false;
    this.releaseApi = onApiCachesInvalidated((reason) => {
      if (reason === 'refresh') return;
      this.resetConnection();
      if (this.initialized) this.retireTools();
    });
    this.unsubscribeFrame = subscribeConsolePreferences((change) => {
      if (change === 'reset' && this.initialized) this.retireTools();
      if (isNewConsole() && this._tabFromMemory) {
        const url = new URL(location.href);
        url.searchParams.delete('tab');
        history.replaceState(history.state, '', url);
        this.activeTab = this._resolveInitialTab();
      }
      queueMicrotask(this.routeTools);
    });
    window.addEventListener('popstate', this.routeTools);
    window.addEventListener('beforeunload', this.beforeUnload);
    if (consoleSessionResolving()) {
      this.resolving = true;
      void consoleSessionReady().then(this.routeTools);
    } else this.routeTools();
  }

  private routeTools = (): void => {
    if (!this.isConnected || consoleSessionResolving()) return;
    this.resolving = false;
    const session = currentConsoleSession();
    if (
      this.directoryAddress !== location.href ||
      this.directorySession?.cache !== session?.cache
    )
      this.resetConnection();
    if (session?.enabled && isNewConsole()) {
      // Provider sign-in started from setup comes back to setup.
      const resumed = resumeSetupAddress(location.href);
      if (resumed) history.replaceState(history.state, '', resumed);
    }
    const params = new URLSearchParams(location.search);
    const modern =
      session?.enabled &&
      isNewConsole() &&
      useToolsDirectory(location.pathname, params);
    if (modern) {
      if (this.initialized) {
        this._clearPreset();
        this.initialized = false;
        ++this.toolsLoadGeneration;
        this.memberRead?.abort();
        this._cancelFilterSearch();
        window.removeEventListener('keydown', this._onSlashKey);
        this.showSetupDialog = false;
      }
      if (this.directorySession?.cache !== session.cache) {
        this.unsubscribeScope?.();
        this.disposed = false;
        this.directorySession = session;
        this.unsubscribeScope = session.cache.onDispose(() => {
          this.resetConnection();
          this.disposed = true;
          this.directorySession = undefined;
          this.showSetupDialog = false;
          this.requestUpdate();
        });
      }
      this.directoryAddress = location.href;
      return;
    }
    if (this.disposed && !session) return;
    this.unsubscribeScope?.();
    if (this.directorySession) {
      this.resetConnection();
      this.fullCatalogue = false;
      this.selectedToolSet = null;
    }
    this.directorySession = undefined;
    this.disposed = false;
    this.unsubscribeScope = session?.cache.onDispose(() => this.retireTools());
    if (!this.initialized) {
      this.initialized = true;
      this.startClassic();
    } else this._onFilterPopState();
  };

  /** Launcher handoff. Opening the form never contacts the chosen provider. */
  async openConsoleForm({ id, signal }: FormRequest): Promise<void> {
    if (!['agent.connect', 'server.connect'].includes(id) || signal.aborted)
      return;
    await consoleSessionReady();
    if (
      !this.isConnected ||
      signal.aborted ||
      !currentConsoleSession()?.enabled
    )
      return;
    this.routeTools();
    await this.updateComplete;
    if (signal.aborted || !this.isConnected) return;
    if (id === 'agent.connect') {
      await this.renderRoot
        .querySelector<ConnectionsView>('connections-view')
        ?.openForm(signal);
      return;
    }
    if (this.directorySession?.enabled) {
      await this.renderRoot
        .querySelector<ServerInventory>('server-inventory')
        ?.openForm(signal);
      return;
    }
    await this.openClassicServerForm(signal);
  }

  private startClassic(): void {
    const entry = new URL(location.href);
    this._readMcpSetupLocation();
    this.activeTab = this._resolveInitialTab();
    this._readFilterLocation();
    window.addEventListener('keydown', this._onSlashKey);

    // Check for OAuth callback hash (#setup_mcp=success or #setup_mcp=error)
    if (window.location.hash) {
      const hashParams = new URLSearchParams(window.location.hash.substring(1));
      const setupMcp = hashParams.get('setup_mcp');
      if (setupMcp === 'success' || setupMcp === 'discovery') {
        this.oauthAlert = setupMcp;
      } else if (setupMcp === 'error') {
        this.oauthFailure = signInFailure(hashParams);
        const id = hashParams.get('server');
        if (id && /^[0-9a-f-]{36}$/i.test(id)) {
          this.oauthRecovery = {
            id,
            apiKey: hashParams.get('api_key') === '1',
          };
        }
        this.oauthAlert = 'error';
      }
      // Arriving from an approval's "Review this rule" link. There is no
      // per-tool route yet, so narrow the list to that tool instead of
      // dropping the reviewer into the full catalogue.
      const tool = hashParams.get('tool');
      if (tool) {
        this.filters = { ...this.filters, query: tool };
      }
      // Consume known setup/rule deep links; preserve unrelated anchors.
      if (hashParams.has('setup_mcp') || hashParams.has('tool')) {
        const url = new URL(window.location.href);
        if (hashParams.has('setup_mcp')) {
          for (const key of [
            'setup_mcp',
            'server',
            'api_key',
            'stage',
            'reason',
          ])
            hashParams.delete(key);
        }
        hashParams.delete('tool');
        url.hash = hashParams.toString();
        window.history.replaceState(window.history.state, '', url);
      }
    }

    if (!isNewConsole() && this.activeTab !== 'workflows')
      this._rememberTab(this.activeTab);
    this._syncFilterLocation();
    void this._loadOnEntry(entry);
  }

  async onBeforeLeave(next: RouterLocation, commands: RouterCommands) {
    const cache =
      this.directorySession?.cache ?? currentConsoleSession()?.cache;
    if (!hasFileDraft(cache) || staysInRules(next)) return;
    if (!(await confirmDiscardYaml())) return commands.prevent();
    discardFileDraft(cache);
  }

  private beforeUnload = (event: BeforeUnloadEvent): void => {
    if (
      !hasFileDraft(
        this.directorySession?.cache ?? currentConsoleSession()?.cache
      )
    )
      return;
    event.preventDefault();
    event.returnValue = '';
  };

  disconnectedCallback(): void {
    this.setupReturn?.abort();
    this.resetConnection();
    super.disconnectedCallback();
    window.removeEventListener('popstate', this.routeTools);
    window.removeEventListener('beforeunload', this.beforeUnload);
    this.unsubscribeScope?.();
    this.unsubscribeFrame?.();
    this.releaseApi?.();
    this._clearPreset();
    window.removeEventListener('keydown', this._onSlashKey);
    this._cancelFilterSearch();
    this._clearMcpSetupReturn();
    ++this.toolsLoadGeneration;
    this.memberRead?.abort();
    this.toolsSchemaRequest = null;
    this.toolsSchemasLoading = false;
  }

  private _resolveInitialTab(): ToolsTab {
    this._tabFromMemory = false;
    const params = new URLSearchParams(window.location.search);
    if (consolePanel(location.pathname, new URLSearchParams()) === 'workflows')
      return 'workflows';
    if (params.get('connect')) return 'mcp';
    const fromUrl =
      !isNewConsole() && location.pathname === '/console/tools'
        ? params.get('tab')
        : consolePanel(location.pathname, params);
    if (isToolsTab(fromUrl)) {
      return fromUrl;
    }
    if (isNewConsole() || params.get('setup') === 'mcp') return 'mcp';
    try {
      const remembered = window.localStorage.getItem(TAB_STORAGE_KEY);
      if (isToolsTab(remembered) && remembered !== 'workflows') {
        this._tabFromMemory = true;
        return remembered;
      }
    } catch {
      // Private-mode storage failures must not keep the page from rendering.
    }
    return 'mcp';
  }

  private _rememberTab(tab: ToolsTab) {
    try {
      window.localStorage.setItem(TAB_STORAGE_KEY, tab);
    } catch {
      // Remembering the tab is a convenience, not a requirement.
    }
    const url = new URL(window.location.href);
    const pinned = consolePanel(url.pathname, new URLSearchParams());
    if (isToolsTab(pinned) && pinned !== tab) url.pathname = '/console/tools';
    if (
      url.searchParams.get('tab') !== tab ||
      url.pathname !== location.pathname
    ) {
      url.searchParams.set('tab', tab);
      window.history.replaceState(
        window.history.state,
        '',
        `${url.pathname}${url.search}${url.hash}`
      );
    }
  }

  private _handleTabShow(event: CustomEvent<{ name: string }>) {
    const name = event.detail?.name;
    if (!isToolsTab(name)) {
      return;
    }
    if (name !== this.activeTab) this._tabFromMemory = false;
    this.activeTab = name;
    if (!isNewConsole()) this._rememberTab(name);
  }

  private toolsLoadGeneration = 0;
  private memberRead?: AbortController;
  private toolsSchemasReady = false;
  @state() private toolsSchemasLoading = false;
  private toolsSchemaRequest: Promise<void> | null = null;
  @state() private toolsContextLoading = true;

  private async loadToolSchemas(): Promise<void> {
    if (this.toolsSchemasReady) return;
    if (this.toolsSchemaRequest) return this.toolsSchemaRequest;
    const generation = this.toolsLoadGeneration;
    this.toolsSchemasLoading = true;
    const request: Promise<void> = getTools()
      .then((tools) => {
        if (generation !== this.toolsLoadGeneration) return;
        // Only hydrate schemas: a late catalogue must not overwrite a rule
        // the user changed while this request was in flight.
        this.tools = this.tools.map((tool) => {
          const full = tools.find(
            (item) =>
              item.name === tool.name &&
              item.source_id === tool.source_id &&
              item.source === tool.source
          );
          return full
            ? { ...tool, schema: full.schema, parameters: full.parameters }
            : tool;
        });
        this.toolsSchemasReady = true;
      })
      .catch((error) => {
        if (generation !== this.toolsLoadGeneration) return;
        console.error('Failed to load tool schemas:', error);
        this.error = 'Could not load tool schemas. Expand a tool to retry.';
      })
      .finally(() => {
        if (this.toolsSchemaRequest === request) this.toolsSchemaRequest = null;
        if (generation === this.toolsLoadGeneration)
          this.toolsSchemasLoading = false;
      });
    this.toolsSchemaRequest = request;
    return request;
  }

  private clearTools(): void {
    this._clearPreset();
    this.selectionLost ||= !!this.selectedToolSet || !!this.assignments.length;
    this.panelRevision++;
    this.selectedToolSet = null;
    this.showSetupDialog = false;
    this.currentUser = null;
    this.memberAccess = null;
    this.fullCatalogue = false;
    this.hasLoadedTools = false;
    this.tools = [];
    this.mcpServers = [];
    this.mcpSetupInventoryReady = false;
    this.mcpSetupComplete = false;
    this.mcpSetupServer = '';
    this.importAgents = [];
    this.toolUsageStats = [];
    this.approvalPolicies = [];
    this.isAddingMCPServer = false;
    this.editingMCPServer = null;
    this.editingWithKey = false;
    this.accessServer = null;
    this.bulkServer = null;
    this.suggestRulesFor = null;
    this.starterNotice = null;
    this.shellPreset = null;
    this.oauthRecovery = null;
    this.oauthAlert = null;
    this.showPolicyDialog = false;
    this.editingPolicy = null;
  }

  private presetSelection = new PresetSelection();
  private review?: EditorSession;
  private reviewGeneration = 0;

  private _watchReview(server: MCPServer): EditorSession {
    this.review?.dispose();
    this.presetSelection = new PresetSelection();
    this.reviewGeneration = this.toolsLoadGeneration;
    const member = this.currentUser;
    this.review = new EditorSession(async (review) => {
      const [profile, servers] = await Promise.all([
        getUserProfile(),
        getMCPServers({ cache: 'no-store' }),
      ]);
      return (
        review.matches(profile) &&
        sameReviewer(member, profile) &&
        !!reviewedServer(profile, server, servers)
      );
    }, this._clearPreset);
    return this.review;
  }

  private _endReview(): void {
    this.review?.dispose();
    this.review = undefined;
    this.accessServer = null;
    this.suggestRulesFor = null;
  }

  private _cancelReview(): void {
    const server = this.accessServer ?? this.suggestRulesFor?.server;
    if (!server) return;
    if (!this.review?.current) return this._clearPreset();
    const interrupted =
      this.reviewGeneration === this.toolsLoadGeneration &&
      (!this.presetReady ||
        (!this.presetSaved &&
          (this.checkingPreset || this.review.revision > 0)));
    this._endReview();
    if (!interrupted) return;

    // Disposing the editor cancels its check. Give the menu its own read,
    // without carrying over the dialog, Apply callback or a pending write.
    this.presetReady = false;
    const reader = this._watchReview(server);
    void this._readInventory(reader, server).finally(() => {
      if (this.review === reader) this._endReview();
    });
  }

  private _clearPreset = (): void => {
    this._endReview();
    this.presetReady = false;
    this.unverifiedPresetServer = undefined;
    this.accessError = '';
  };

  private retireTools(): void {
    ++this.toolsLoadGeneration;
    this.memberRead?.abort();
    this.clearTools();
    this.loading = this.refreshing = this.toolsContextLoading = false;
    this.toolsDenied = true;
    this.setupError = 'Your access changed. Check your account and try again.';
  }

  private async loadData(
    setRead?: Promise<ToolSet[]>,
    forPreset = false,
    fresh: () => boolean = () => true,
    cancelledServer?: MCPServer
  ): Promise<void> {
    if (this.directorySession) {
      this.renderRoot
        .querySelector<ConnectionsView>('connections-view')
        ?.refresh();
      this.renderRoot
        .querySelector<ServerInventory>('server-inventory')
        ?.refresh();
      return;
    }
    // A newer page load also supersedes any pending menu verification.
    if (
      !cancelledServer &&
      this.review &&
      !this.accessServer &&
      !this.suggestRulesFor
    )
      this._endReview();
    const member = this.currentUser;
    const reader = getConsoleReaderIdentity();
    this.presetReady = false;
    const generation = ++this.toolsLoadGeneration;
    this.memberRead?.abort();
    const { signal } = (this.memberRead = new AbortController());
    this.toolsSchemaRequest = null;
    this.toolsSchemasLoading = false;
    this.toolsSchemasReady = false;
    const cache = forPreset || generation > 1 ? 'no-store' : undefined;
    this.toolsContextLoading = !this.hasLoadedTools;
    this.loading = !this.hasLoadedTools;
    this.refreshing = this.hasLoadedTools;
    this.error = null;

    // Which agent import added which server. Best effort and off the
    // critical path for showing the configured servers.
    // Share only this load's first page with the override list, even if it
    // settles before the governance defaults arrive.
    const routesOnly = this.activeTab === 'workflows';
    const agents = routesOnly ? undefined : getAccountAgents({ limit: 100 });
    void agents
      ?.then((response) => {
        if (
          fresh() &&
          generation === this.toolsLoadGeneration &&
          !this.toolsDenied
        ) {
          this.importAgents = response.items || [];
        }
      })
      .catch(() => undefined);

    try {
      const selection = this.selectedToolSet;
      if (cache) invalidateUserProfileCache();
      const summary = routesOnly
        ? Promise.resolve(null)
        : getToolsSummary(cache).catch((error: unknown) => {
            if (
              (error instanceof ApiError &&
                [401, 403].includes(error.status)) ||
              !localStorage.getItem('accessToken')
            )
              throw error;
            return null;
          });
      const [
        tools,
        servers,
        policies,
        featuresResponse,
        currentUser,
        access,
        choices,
      ] = await Promise.all([
        summary.then((tools) => {
          if (
            tools &&
            fresh() &&
            generation === this.toolsLoadGeneration &&
            !this.hasLoadedTools &&
            !this.toolsDenied
          ) {
            this.tools = tools.map((tool) => ({
              ...tool,
              schema: {},
            })) as ToolWithRules[];
            const servers = new Map(
              this.mcpServers.map((server) => [server.id, server])
            );
            for (const tool of tools) {
              if (
                tool.source === 'mcp' &&
                tool.source_id &&
                !servers.has(tool.source_id)
              ) {
                servers.set(tool.source_id, {
                  id: tool.source_id,
                  name: tool.source_name,
                  url: '',
                  transport: '',
                  auth_type: '',
                  status: '',
                  created_at: '',
                  updated_at: '',
                });
              }
            }
            this.mcpServers = [...servers.values()];
            this.hasLoadedTools = true;
            this.loading = false;
          }
          return tools;
        }),
        routesOnly
          ? null
          : getMCPServers({ cache, signal, passive: true }).catch(() => null),
        getApprovalWorkflows(cache, signal).catch(() => null),
        getFeatures().catch(() => ({ features: this.features })),
        request<UserProfile>('/auth/users/me', {
          signal,
          cache: 'no-store',
        }).catch(() => null),
        routesOnly
          ? null
          : toolSetRequest<MemberAccess>(
              '/mine',
              'GET',
              undefined,
              cache
            ).catch(() => null),
        routesOnly
          ? undefined
          : (
              setRead ??
              (selection
                ? toolSetRequest<ToolSet[]>('', 'GET', undefined, cache)
                : undefined)
            )?.catch(() => null),
      ]);

      if (!fresh() || generation !== this.toolsLoadGeneration) return;
      if (!currentUser?.id || currentUser.enroll_only) {
        this.retireTools();
        return;
      }
      const session = currentConsoleSession();
      if (
        session &&
        (currentUser.id !== session.cache.scope.effectivePerson ||
          currentUser.account_id !== session.cache.scope.account ||
          (currentUser.person_id ?? currentUser.id) !==
            session.cache.scope.person)
      ) {
        this.retireTools();
        return;
      }
      if (routesOnly) {
        this.clearTools();
        this.toolsDenied = false;
        this.setupError = '';
        if (
          !hasPermission(currentUser.permissions, 'view_approvals') ||
          (session?.permissions != null &&
            !Array.isArray(currentUser.permissions))
        ) {
          this.setupError = 'You don’t have access to approval routes.';
          return;
        }
        if (!Array.isArray(policies)) {
          this.setupError = 'Could not load approval routes.';
          return;
        }
        this.currentUser = currentUser;
        this.features = featuresResponse.features || {};
        this.approvalPolicies = policies;
        this.toolsContextLoading = false;
        this._openWorkflowDeepLink();
        return;
      }
      if (
        currentUser?.id &&
        !this.currentUser?.id &&
        !this.layout.open.length &&
        !this.layout.closed.length
      ) {
        try {
          const saved = JSON.parse(
            localStorage.getItem(
              `preloop.tools.openServers.${currentUser.id}`
            ) || '[]'
          );
          if (Array.isArray(saved)) {
            this.layout = {
              ...this.layout,
              open: saved.filter((id) => typeof id === 'string'),
            };
          }
        } catch {
          /* Storage is optional. */
        }
      }
      const resolved = Array.isArray(servers)
        ? await withMemberStates(servers, signal, currentUser)
        : null;
      if (!fresh() || signal.aborted || generation !== this.toolsLoadGeneration)
        return;
      const changedViewer =
        this.currentUser?.id !== currentUser.id ||
        this.currentUser?.account_id !== currentUser.account_id ||
        JSON.stringify(this.currentUser.permissions?.slice().sort()) !==
          JSON.stringify(currentUser.permissions?.slice().sort());
      if (changedViewer) {
        if (this.currentUser) this.clearTools();
        this.showSetupDialog = false;
        this.fullCatalogue = false;
        this.mcpSetupComplete = false;
        this.guideExpanded = false;
        if (currentUser?.id) {
          try {
            this.guideExpanded =
              localStorage.getItem(
                `preloop.tools.setupGuide.${currentUser.id}`
              ) === 'open';
          } catch {
            // The toggle still works when local storage is unavailable.
          }
        }
      }
      const previousAccess = this.memberAccess;
      if (
        this.currentUser &&
        (!sameMember(this.currentUser, currentUser) ||
          currentUser?.enroll_only ||
          !canWriteToolRules(currentUser?.permissions))
      ) {
        this._clearPreset();
      }
      this.currentUser = currentUser;
      this.memberAccess = access;
      this.toolsDenied = false;
      this.setupError = '';
      if (
        !access ||
        JSON.stringify(previousAccess) !== JSON.stringify(access)
      ) {
        this.showSetupDialog = false;
        this.fullCatalogue = false;
        if (previousAccess?.assignments.length) this.selectionLost = true;
      }
      if (
        this.selectedToolSet &&
        (!this.canManageConnections || assignmentBlocker(access))
      ) {
        this.clearSelection();
      } else if (
        this.canManageConnections &&
        !changedViewer &&
        choices !== undefined
      ) {
        if (Array.isArray(choices)) {
          this.renderRoot
            .querySelector<ToolSetsPanel>('tool-sets-panel')
            ?.refreshSets(choices);
        } else if (this.selectedToolSet) {
          this.setupError = 'Could not check the selected tool set.';
        }
      }
      if (!tools) {
        this.setupError = 'Could not refresh tools.';
        this.showSetupDialog = false;
        this.mcpSetupInventoryReady = false;
        this.mcpServers = [];
        this.editingMCPServer = null;
        if (changedViewer || !access) this.clearTools();
        return;
      }
      if (!access && !this.selectionLost)
        this.setupError = 'Could not check tool set access.';
      if (this.setupError) this.showSetupDialog = false;
      this.hasLoadedTools = true;
      this.toolsContextLoading = false;
      this.features = featuresResponse.features || {};
      this.tools = tools.map((tool) => ({
        ...tool,
        schema: {},
      })) as ToolWithRules[];
      this.mcpSetupInventoryReady = Array.isArray(servers);
      this.mcpServers = resolved ?? [];
      if (this.editingMCPServer && personalServer(this.editingMCPServer)) {
        const fresh = this.mcpServers.find(
          (s) => s.id === this.editingMCPServer?.id
        );
        if (
          !fresh ||
          !personalServer(fresh) ||
          !this.canConfigure(fresh) ||
          fresh.auth_type !== this.editingMCPServer.auth_type
        )
          this.editingMCPServer = null;
        else
          this._updateMemberConnections([
            {
              server_id: fresh.id,
              state: fresh.member_connection_state ?? null,
              sign_in_error: fresh.member_sign_in_error,
            },
          ]);
      }
      if (
        this.editingMCPServer?.connection_mode === 'per_member' &&
        (!access?.can_manage ||
          !servers?.some((s: MCPServer) => s.id === this.editingMCPServer?.id))
      )
        this.editingMCPServer = null;
      if (
        agents &&
        currentUser?.id &&
        !currentUser.enroll_only &&
        servers?.length
      )
        void this._checkMcpSetup(agents, generation);
      else this.mcpSetupComplete = false;
      if (Array.isArray(policies)) this.approvalPolicies = policies;
      // A changed target invalidates only its own menu entry. The other
      // servers still have fresh inventory from this same authorized read.
      const restored =
        cancelledServer &&
        reviewedServer(currentUser, cancelledServer, this.mcpServers);
      this.unverifiedPresetServer =
        cancelledServer &&
        (!restored || !completeInventory(restored, this.tools))
          ? cancelledServer.id
          : undefined;
      this.presetReady =
        Array.isArray(servers) &&
        Array.isArray(policies) &&
        !!reader &&
        reader === getConsoleReaderIdentity() &&
        canWriteToolRules(session?.permissions) &&
        (session?.permissions == null ||
          Array.isArray(currentUser.permissions)) &&
        (!cancelledServer ||
          (sameReviewer(member, currentUser) && (!previousAccess || !!access)));
      this._openWorkflowDeepLink();
      // AI-assisted rule authoring needs this flag. MCP setup can render
      // before model inventory resolves.
      if (!forPreset)
        void getAIModels({ defaultOnly: true })
          .then((models) => {
            if (generation === this.toolsLoadGeneration)
              this.hasDefaultAIModel = models.some((model) => model.is_default);
          })
          .catch(() => undefined);
      try {
        if (
          JSON.parse(sessionStorage.getItem('preloopExpandedTools') || '[]')
            .length
        ) {
          void this.loadToolSchemas();
        }
      } catch {
        /* Invalid remembered expansion is ignored. */
      }
      // Tool usage stats are intentionally async and must not block the tools
      // list — kick off after list data is assigned so first paint stays fast.
      void this._loadToolUsageStats();
      // Same for the native-approvals defaults card: best-effort side data.
      void this._loadGovernanceDefaults(agents);
    } catch (err: unknown) {
      if (!fresh() || generation !== this.toolsLoadGeneration) return;
      this.clearTools();
      this.toolsDenied = true;
      this.setupError =
        err instanceof ApiError && [401, 403].includes(err.status)
          ? 'You don’t have access to tools.'
          : 'Could not load tools.';
    } finally {
      if (generation === this.toolsLoadGeneration) {
        this.loading = false;
        this.refreshing = false;
        this.toolsContextLoading = false;
      }
    }
  }

  private async _loadToolUsageStats() {
    const generation = this.toolsLoadGeneration;
    try {
      const end = new Date();
      const start = new Date(end);
      start.setDate(start.getDate() - 30);
      const stats = await getToolUsageStats(
        {
          startDate: start.toISOString(),
          endDate: end.toISOString(),
        },
        { includeAgents: false }
      );
      if (generation === this.toolsLoadGeneration)
        this.toolUsageStats = stats.tools || [];
    } catch {
      if (generation === this.toolsLoadGeneration) this.toolUsageStats = [];
    }
  }

  private _getToolStatsMap(): Map<string, GatewayUsageByTool> {
    return new Map(this.toolUsageStats.map((row) => [row.tool_name, row]));
  }

  /** The section name a tool is listed under, for search. */
  private _serverNameFor(tool: ToolWithRules): string {
    if (tool.source === 'builtin') return 'Built-in';
    if (tool.source === 'http') return 'HTTP Tools';
    return (
      this.mcpServers.find((server) => server.id === tool.source_id)?.name ||
      tool.source_name ||
      ''
    );
  }

  private _isMcpTool(tool: ToolWithRules): boolean {
    return tool.source !== 'agent';
  }

  private _mcpTools(): ToolWithRules[] {
    const limited = this.limited;
    return this.tools.filter(
      (tool) =>
        this._isMcpTool(tool) && (!limited || tool.in_tool_sets === true)
    );
  }

  private _nativeTools(): ToolWithRules[] {
    return this.tools.filter((tool) => tool.source === 'agent');
  }

  /**
   * Only enabled rules count, as on the rows: a tool whose only rules are
   * switched off reads "No rules" in its row, so the strip must not count it
   * "with rules" either.
   */
  private _toolHasRules(tool: ToolWithRules): boolean {
    return toolHasRules(tool);
  }

  private _toolRequiresApproval(tool: ToolWithRules): boolean {
    return Boolean(
      tool.access_rules?.some(
        (rule) => rule.action === 'require_approval' && rule.is_enabled
      ) || tool.approval_workflow_id
    );
  }

  private _toolUsesWorkflow(tool: ToolWithRules, workflowId: string): boolean {
    return (
      tool.approval_workflow_id === workflowId ||
      Boolean(
        tool.access_rules?.some(
          (rule) => rule.approval_workflow_id === workflowId
        )
      )
    );
  }

  private _toolMatchesStatus(tool: ToolWithRules, status: string): boolean {
    const available = tool.is_supported !== false;
    if (status === 'enabled') {
      return available && tool.is_enabled;
    }
    if (status === 'disabled') {
      return available && !tool.is_enabled;
    }
    if (status === 'unavailable') {
      return !available;
    }
    return true;
  }

  private _toolMatchesServer(tool: ToolWithRules, server: string): boolean {
    if (server === 'preloop') {
      return tool.source === 'builtin';
    }
    return tool.source === 'mcp' && tool.source_id === server;
  }

  private _toolMatchesRuleFilter(tool: ToolWithRules, rule: string): boolean {
    if (rule === 'with_rules') {
      return this._toolHasRules(tool);
    }
    if (rule === 'no_rules') {
      return !this._toolHasRules(tool);
    }
    if (rule === 'require_approval') {
      return this._toolRequiresApproval(tool);
    }
    return true;
  }

  // ─── Stats helpers ──────────────────────────────────

  private _getStats() {
    const all = this._mcpTools();
    const unavailable = all.filter((tool) => tool.is_supported === false);
    // The same count the server headers use, so the headers add up to it.
    const counts = countTools(all);
    const enabled = all.filter(
      (tool) => tool.is_supported !== false && tool.is_enabled
    );
    const withRules = all.filter((tool) => this._toolHasRules(tool));
    const requireApproval = all.filter((tool) =>
      this._toolRequiresApproval(tool)
    );
    const contextTaxTokens = enabled.reduce((sum, tool) => {
      const tokens = tool.schema_tokens_estimate;
      return sum + (typeof tokens === 'number' && tokens > 0 ? tokens : 0);
    }, 0);

    return {
      total: counts.total,
      unavailable: counts.unavailable,
      enabled: counts.enabled,
      withRules: withRules.length,
      requireApproval: requireApproval.length,
      contextTaxTokens,
      unavailableReasons: [
        ...new Set(
          unavailable
            .map((tool) => tool.unsupported_reason)
            .filter((reason): reason is string => !!reason)
        ),
      ],
    };
  }

  private _getFilteredTools(): ToolWithRules[] {
    let tools = this._mcpTools();
    const { query, statuses, servers, rules, workflows } = this.filters;

    if (statuses.length > 0) {
      tools = tools.filter((tool) =>
        statuses.some((status) => this._toolMatchesStatus(tool, status))
      );
    }
    if (servers.length > 0) {
      tools = tools.filter((tool) =>
        servers.some((server) => this._toolMatchesServer(tool, server))
      );
    }
    if (rules.length > 0) {
      tools = tools.filter((tool) =>
        rules.some((rule) => this._toolMatchesRuleFilter(tool, rule))
      );
    }
    if (workflows.length > 0) {
      tools = tools.filter((tool) =>
        workflows.some((workflowId) => this._toolUsesWorkflow(tool, workflowId))
      );
    }
    if (query) {
      // Name, then server name, then description; the editor orders rows
      // by the same rank and marks description-only matches.
      tools = tools.filter(
        (tool) => searchRank(tool, query, this._serverNameFor(tool)) !== null
      );
    }

    return tools;
  }

  private _toolMatchesNativeRuleFilter(
    tool: ToolWithRules,
    rule: string
  ): boolean {
    if (rule === 'blocked') {
      return !tool.is_enabled;
    }
    if (rule === 'allowed') {
      return tool.is_enabled;
    }
    return this._toolMatchesRuleFilter(tool, rule);
  }

  private _getFilteredNativeTools(): ToolWithRules[] {
    let tools = this._nativeTools();
    const { query, agents, rules } = this.nativeFilters;

    if (agents.length > 0) {
      const wanted = new Set(
        agents.map((agent) => nativeAdapterGroupName(agent))
      );
      tools = tools.filter((tool) => {
        const names =
          tool.adapters && tool.adapters.length > 0
            ? tool.adapters.map((adapter) => nativeAdapterGroupName(adapter))
            : [SEEN_FROM_AGENTS_LABEL];
        return names.some((name) => wanted.has(name));
      });
    }
    if (rules.length > 0) {
      tools = tools.filter((tool) =>
        rules.some((rule) => this._toolMatchesNativeRuleFilter(tool, rule))
      );
    }
    if (query) {
      tools = tools.filter(
        (tool) =>
          searchRank(
            tool,
            query,
            (tool.adapters || [])
              // Wire ids (claude-code) and labels (Claude Code) both match.
              .map((adapter) => `${adapter} ${nativeAdapterGroupName(adapter)}`)
              .join(' ')
          ) !== null
      );
    }

    return tools;
  }

  private _getServerTools(serverId: string): ToolWithRules[] {
    return this._mcpTools().filter(
      (tool) => tool.source === 'mcp' && tool.source_id === serverId
    );
  }

  /** "Suggest rules" from a server's row: the user asked, so wait longer. */
  private _openRuleSuggestions(serverId: string) {
    const server = this.mcpServers.find((s) => s.id === serverId);
    if (!server) return;
    this.accessError = '';
    this.presetSaved = null;
    this._watchReview(server);
    this.suggestRulesFor = { server, waitSeconds: 45, authoring: true };
  }

  private _renderCodeGuidance(serverId: string) {
    const names = this._getServerTools(serverId)
      .filter((tool) => tool.free_form_code)
      .map((tool) => tool.name);
    return names.length
      ? html`<p><strong>${names.join(', ')}.</strong> ${CODE_RULE_GUIDANCE}</p>`
      : nothing;
  }

  private _openBulkRule(server: MCPServer) {
    this.bulkServer = server;
    this._endReview();
    this.bulkSelected = new Set();
    this.bulkFilter = '';
    this.bulkAction = 'require_approval';
    this.bulkError = '';
  }

  private _chooseAccess(
    server: MCPServer,
    entry: 'choice' | 'preset' | 'return' | 'protect' = 'choice'
  ) {
    this.accessError = '';
    this.presetOnly = entry === 'preset';
    this.presetSaved = null;
    const review = this._watchReview(server);
    this.accessServer = server;
    this.codeModeServerId = null;
    if (this.presetOnly) {
      this.presetReady = false;
      void this._readInventory(review);
      return;
    }
    if (entry === 'protect') {
      this.showInspection = true;
      this.codeModeServerId = server.id;
      return;
    }
    // Code inspection fetches its own suggestions when mounted.
    this.showInspection =
      entry !== 'return' &&
      !this.tools.some(
        (tool) =>
          tool.source_id === server.id &&
          enabledPresetTool(tool) &&
          typeof tool.read_only_hint === 'boolean'
      );
    if (
      server.status === 'active' &&
      this._getServerTools(server.id).some((tool) => tool.free_form_code)
    ) {
      void getMcpServerCatalogEntry(server.id)
        .then((entry) => {
          if (entry?.code_mode && this.accessServer === server)
            this.codeModeServerId = server.id;
        })
        .catch(() => undefined);
    }
  }

  private _enabledServerTools(serverId: string): ToolWithRules[] {
    return this._getServerTools(serverId).filter(
      (tool) =>
        toolCountsAsEnabled(tool) && !tool.missing_tool && !tool.shadowed
    );
  }

  /** Row copy always uses the whole server, including tools hidden by a filter. */
  private _serverAccessMessages(): Record<string, string> {
    const messages: Record<string, string> = {};
    for (const server of this.mcpServers) {
      if (
        server.is_shared ||
        server.read_only ||
        server.status !== 'active' ||
        (server.auth_type === 'oauth' &&
          server.connection_state !== 'connected')
      )
        continue;
      const enabled = this._enabledServerTools(server.id);
      if (enabled.length && !enabled.some(toolHasRules)) {
        messages[server.id] = serverAccessText(enabled.length, this.mcpDefault);
      }
    }
    return messages;
  }

  private _approvalWarning(): TemplateResult | typeof nothing {
    return approvalWarning(this.approvalPolicies);
  }

  /** The summary includes the whole catalogue even in the member's filtered view. */
  private _presetServers(): Set<string> {
    if (!this.presetReady) return new Set();
    const hinted = new Set(
      this.tools
        .filter(
          (tool) =>
            enabledPresetTool(tool) && typeof tool.read_only_hint === 'boolean'
        )
        .map((tool) => tool.source_id)
    );
    return new Set(
      this.mcpServers
        .filter(
          (server) =>
            server.id !== this.unverifiedPresetServer &&
            canReviewPreset(server, this.currentUser) &&
            hinted.has(server.id)
        )
        .map((server) => server.id)
    );
  }

  private _presetTools(server: MCPServer): ToolWithRules[] {
    if (
      !this.presetReady ||
      server.id === this.unverifiedPresetServer ||
      !canReviewPreset(server, this.currentUser) ||
      !this.mcpServers.includes(server)
    )
      return [];
    return this.tools.filter(
      (tool) => tool.source_id === server.id && enabledPresetTool(tool)
    );
  }

  private _presetSnapshot(server: MCPServer, tools: ToolWithRules[]): string {
    return presetSnapshot(
      server,
      tools,
      this.currentUser,
      this.approvalPolicies
    );
  }

  /** Show the same provider-based split at discovery and on the server row. */
  private _renderReadPreset(
    server: MCPServer,
    warningAlreadyShown = false
  ): TemplateResult | typeof nothing {
    if (this.loading || this.refreshing)
      return html`<p role="status">Checking tool access…</p>`;
    const current = this.mcpServers.find((row) => row.id === server.id);
    if (
      !this.presetReady ||
      this.presetSaved ||
      (current && !completeInventory(current, this.tools))
    ) {
      return html`<p role="alert">
          ${
            this.presetSaved
              ? 'Preset saved. Check the current rules before making another change.'
              : 'Could not verify the tools and approval routes.'
          }
        </p>
        <sl-button @click=${() => this._reloadPreset(server)}
          >Reload tools</sl-button
        >`;
    }
    const tools = current ? this._presetTools(current) : [];
    if (
      !current ||
      !tools.some((tool) => typeof tool.read_only_hint === 'boolean')
    )
      return nothing;
    const snapshot = this._presetSnapshot(current, tools);
    const reviewer = getConsoleAuthIdentity();
    const selection = this.presetSelection;
    return selection.render(tools, {
      server: current.name,
      snapshot,
      update: () => this.requestUpdate(),
      warning: warningAlreadyShown ? nothing : this._approvalWarning(),
      cancel:
        this.presetOnly && this.accessServer ? this._cancelPreset() : nothing,
      busy: this.accessSaving || this.checkingPreset,
      apply: (choices) => {
        if (selection === this.presetSelection)
          void this._applyReadPreset(current, snapshot, reviewer, choices);
      },
    });
  }

  private _cancelPreset(): TemplateResult {
    return html`<sl-button
      ?disabled=${this.accessSaving}
      @click=${this._closePreset}
      >${this.presetSaved ? 'Close' : 'Cancel'}</sl-button
    >`;
  }

  private async _closePreset(): Promise<void> {
    const id = this.presetOnly && this.accessServer?.id;
    this._cancelReview();
    if (!id) return;
    await this.updateComplete;
    this.shadowRoot
      ?.querySelector('tools-editor-component[family=mcp]')
      ?.shadowRoot?.querySelector<HTMLElement>(
        `[data-server-actions="${CSS.escape(id)}"]`
      )
      ?.focus();
  }

  /** After a successful write, retry only the read until the rules are visible. */
  private async _reloadPreset(server: MCPServer): Promise<void> {
    const saved = this.presetSaved;
    const review = this.review;
    if (!review) return;
    const generation = await this._readInventory(review);
    if (
      review !== this.review ||
      generation !== this.toolsLoadGeneration ||
      !saved ||
      saved !== this.presetSaved ||
      !this.presetReady ||
      server.id !== (this.accessServer ?? this.suggestRulesFor?.server)?.id
    )
      return;
    const current = this.mcpServers.find((row) => row.id === server.id);
    if (
      !current ||
      presetService(current) !== presetService(server) ||
      !completeInventory(current, this.tools)
    )
      return;
    if (!presetVerified(this._presetTools(current), saved)) return;
    this._reportSavedRules(saved, current);
    await this._closePreset();
  }

  private _readInventory(
    review: EditorSession,
    cancelledServer?: MCPServer
  ): Promise<number | undefined> {
    let load = this.toolsLoadGeneration;
    return review.read(async (fresh) => {
      if (load !== this.toolsLoadGeneration) return;
      const check = this.loadData(undefined, true, fresh, cancelledServer);
      load = this.toolsLoadGeneration;
      this.reviewGeneration = load;
      await check;
      return load;
    });
  }

  private async _applyReadPreset(
    server: MCPServer,
    snapshot: string,
    reviewer: string | null,
    choices: Choices
  ): Promise<void> {
    const target = this.accessServer ?? this.suggestRulesFor?.server;
    const review = this.review;
    if (
      !review ||
      target?.id !== server.id ||
      this.accessSaving ||
      this.checkingPreset ||
      !this._presetTools(server).length ||
      this.presetSaved
    )
      return;

    const stillOpen = (): boolean => {
      if (
        !this.isConnected ||
        review !== this.review ||
        target !== (this.accessServer ?? this.suggestRulesFor?.server)
      )
        return false;
      if (
        !review.current ||
        !reviewer ||
        reviewer !== getConsoleAuthIdentity()
      ) {
        this._clearPreset();
        return false;
      }
      return true;
    };
    if (!stillOpen()) return;
    this.checkingPreset = true;
    this.accessError = '';
    try {
      const generation = await this._readInventory(review);
      if (!stillOpen() || generation !== this.toolsLoadGeneration) return;
      const current = this.mcpServers.find((row) => row.id === server.id);
      const tools = current ? this._presetTools(current) : [];
      if (
        !current ||
        !completeInventory(current, this.tools) ||
        this._presetSnapshot(current, tools) !== snapshot
      ) {
        this.accessError =
          'Tool access changed. Review the current split before applying.';
        return;
      }
      this.accessSaving = true;
      const results = await saveReadPreset(server, tools, choices);
      await review.verified();
      if (!stillOpen()) return;
      this.presetSaved = results;
      await this._reloadPreset(server);
    } catch (error) {
      if (!stillOpen()) return;
      await this._readInventory(review);
      if (stillOpen()) {
        const detail = error instanceof Error ? error.message : '';
        this.accessError = `Preloop could not confirm the rules were saved. ${detail} Review the split before trying again.`;
      }
    } finally {
      this.accessSaving = false;
      this.checkingPreset = false;
    }
  }

  private async _saveAccess(
    server: MCPServer,
    tools: ToolWithRules[],
    action: 'allow' | 'require_approval'
  ): Promise<void> {
    const review = this.review;
    if (!review || !tools.length || this.accessSaving) return;
    this.accessSaving = true;
    this.accessError = '';
    try {
      if (!(await review.verified()) || this.accessServer?.id !== server.id)
        return;
      if (review.revision) {
        const previous = this._presetSnapshot(server, tools);
        const load = await this._readInventory(review);
        if (!review.current || load !== this.toolsLoadGeneration) return;
        const current = this.mcpServers.find((row) => row.id === server.id);
        if (
          !current ||
          !this.presetReady ||
          previous !==
            this._presetSnapshot(current, this._enabledServerTools(server.id))
        ) {
          this.accessError =
            'Tool access changed. Review the current tools before saving.';
          return;
        }
      }
      await saveSuggestedRules(
        server.id,
        tools.map((tool) => ({ tool: tool.name, action })),
        undefined,
        undefined,
        { retryAuth: false }
      );
      if (!(await review.verified()) || this.accessServer?.id !== server.id)
        return;
      this._endReview();
      showToast(
        `Saved ${action === 'allow' ? 'allow' : 'approval'} rules for ${tools.length} ${tools.length === 1 ? 'tool' : 'tools'}.`,
        'success'
      );
      await this.loadData();
    } catch (error) {
      if (!review.current || this.accessServer?.id !== server.id) return;
      const detail = error instanceof Error ? error.message : '';
      this.accessError = `Preloop could not confirm the rules were saved. ${detail} Try again.`;
    } finally {
      this.accessSaving = false;
    }
  }

  private _renderAccessChoice() {
    if (!this.accessServer || !canWriteToolRules(this.permissions))
      return nothing;
    const server =
      this.mcpServers.find((row) => row.id === this.accessServer?.id) ??
      this.accessServer;
    const enabled = this._enabledServerTools(server.id);
    const needsChoice = enabled.length > 0 && !enabled.some(toolHasRules);
    const failed = server.status === 'error';
    if (this.presetOnly) {
      const review = this._renderReadPreset(server);
      return html`<sl-dialog
        class="preset-dialog"
        open
        label=${`Tool access · ${server.name}`}
        data-testid="server-access-dialog"
        @sl-request-close=${(event: CustomEvent) => {
          if (this.accessSaving) event.preventDefault();
          else void this._closePreset();
        }}
      >
        ${this.accessError ? html`<p role="alert">${this.accessError}</p>` : nothing}
        ${review === nothing ? html`<p role="alert">This preset is no longer available for this server.</p>` : review}
        ${
          review === nothing ||
          !this.presetReady ||
          this.presetSaved ||
          !completeInventory(server, this.tools)
            ? html`<div slot="footer">${this._cancelPreset()}</div>`
            : nothing
        }
      </sl-dialog>`;
    }
    return html`<sl-dialog
      open
      label=${`${failed ? (server.connection_mode === 'per_member' ? 'Check discovery' : 'Check connection') : 'Tool access'} · ${server.name}`}
      data-testid="server-access-dialog"
      @sl-request-close=${(event: CustomEvent) => {
        if (event.target !== event.currentTarget) return;
        if (this.accessSaving) event.preventDefault();
        else this._cancelReview();
      }}
    >
      ${
        this.codeModeServerId === server.id && !failed
          ? !this.showInspection
            ? html`<sl-button @click=${() => (this.showInspection = true)}
                >Review script inspection</sl-button
              >`
            : enabled
                .filter((tool) => tool.free_form_code)
                .map(
                  (tool) =>
                    html`${
                        isUpstreamExecutor(tool) &&
                        tool.upstream_name &&
                        this.canManageConnections
                          ? html`<code-protection-preview
                              .toolId=${server.id + '/' + tool.upstream_name}
                              .toolName=${tool.name}
                              .profile=${tool.inspection_profile}
                              .inspection=${tool.code_inspection === true}
                            ></code-protection-preview>`
                          : nothing
                      }
                      <code-rule-presets
                        .editorSession=${this.review}
                        .serverId=${server.id}
                        .toolName=${tool.name}
                        @code-rules-added=${(event: CustomEvent) => {
                          this._endReview();
                          if (
                            this._reportSavedRules(event.detail.results, server)
                          )
                            void this.loadData();
                        }}
                      ></code-rule-presets>`
                )
          : nothing
      }
      <p>
        ${
          failed
            ? withGuideLink(
                serverProblem(server) ||
                  'Preloop saved this server but could not connect. Check the URL and credentials, then refresh its tools.'
              )
            : needsChoice
              ? serverAccessText(enabled.length, this.mcpDefault)
              : enabled.length
                ? 'This server already has tool rules. Review them before adding more.'
                : 'No enabled tools were found. Refresh the tools to check what the server offers.'
        }
      </p>
      ${needsChoice && !failed ? this._approvalWarning() : nothing}
      ${this.accessError ? html`<p role="alert">${this.accessError}</p>` : nothing}
      ${this._renderReadPreset(server, needsChoice)}
      <div class="access-actions" ?inert=${this.checkingPreset}>
        ${
          failed &&
          this.canConfigure(server) &&
          canManageServer(
            this.permissions,
            this.currentUser?.id,
            server,
            'edit_mcp_servers'
          )
            ? html`<sl-button
                variant="primary"
                @click=${() => {
                  this._endReview();
                  void this._handleServerEdit(
                    new CustomEvent('edit-server', { detail: server })
                  );
                }}
                >Edit connection</sl-button
              >`
            : nothing
        }
        ${
          failed || !enabled.length
            ? !this.canConfigure(server) ||
              !canManageServer(
                this.permissions,
                this.currentUser?.id,
                server,
                'manage_mcp_servers'
              )
              ? nothing
              : html`<sl-button
                  ?loading=${this.accessSaving}
                  @click=${async () => {
                    if (this.accessSaving) return;
                    this.accessSaving = true;
                    this.accessError = '';
                    try {
                      this.accessError = await this._handleScanMCPServer(
                        server.id
                      );
                    } finally {
                      this.accessSaving = false;
                    }
                  }}
                  >Refresh tools</sl-button
                >`
            : html` <sl-button
                  ?disabled=${this.accessSaving}
                  variant="primary"
                  @click=${async () => {
                    const review = this.review;
                    if (
                      !review ||
                      !(await review.verified()) ||
                      review !== this.review
                    )
                      return;
                    this._endReview();
                    this._openRuleSuggestions(server.id);
                  }}
                  >Add rules</sl-button
                >
                ${
                  needsChoice
                    ? html`
                        <sl-button
                          ?disabled=${this.accessSaving}
                          @click=${() => this._saveAccess(server, enabled, 'require_approval')}
                          >Require approval for all</sl-button
                        >
                        <sl-button
                          ?disabled=${this.accessSaving}
                          @click=${() => this._saveAccess(server, enabled, 'allow')}
                          >Allow every call</sl-button
                        >
                      `
                    : nothing
                }`
        }
      </div>
    </sl-dialog>`;
  }

  private async _applyBulkRule() {
    if (!this.bulkServer || !this.bulkSelected.size || this.bulkSaving) return;
    this.bulkSaving = true;
    this.bulkError = '';
    try {
      const server = this.bulkServer;
      const selected = this._getServerTools(server.id).filter((tool) =>
        this.bulkSelected.has(tool.name)
      );
      if (
        selected.length !== this.bulkSelected.size ||
        !selected.every((tool) => canSetBulkRule(tool))
      )
        throw new Error(
          'Review your selection. Some tools have different rules.'
        );
      const results = await saveSuggestedRules(
        server.id,
        [...this.bulkSelected].map((tool) => ({
          tool,
          action: this.bulkAction,
        })),
        expectedRules(selected)
      );
      this.bulkServer = null;
      if (this._reportSavedRules(results, server)) await this.loadData();
    } catch (error) {
      this.bulkError =
        error instanceof Error ? error.message : 'Could not save rules.';
      await this.loadData();
    } finally {
      this.bulkSaving = false;
    }
  }

  private _renderBulkRule() {
    if (!this.bulkServer) return nothing;
    const tools = this._getServerTools(this.bulkServer.id);
    const visible = tools.filter((tool) =>
      tool.name.toLowerCase().includes(this.bulkFilter.toLowerCase())
    );
    const eligible = visible.filter((tool) => canSetBulkRule(tool));
    const selected = tools.filter((tool) => this.bulkSelected.has(tool.name));
    const changed = selected.filter(
      (tool) =>
        tool.access_rules?.length &&
        tool.access_rules[0].action !== this.bulkAction
    ).length;
    const added = selected.filter((tool) => !tool.access_rules?.length).length;
    const toggle = (names: string[], checked: boolean) => {
      const selected = new Set(this.bulkSelected);
      for (const name of names) {
        if (checked) selected.add(name);
        else selected.delete(name);
      }
      this.bulkSelected = selected;
    };
    return html`<sl-dialog
      open
      label=${`Set rules on ${this.bulkServer.name}`}
      @sl-request-close=${(event: Event) => {
        if (this.bulkSaving) event.preventDefault();
        else this.bulkServer = null;
      }}
    >
      ${this._renderCodeGuidance(this.bulkServer.id)}
      <sl-input
        label="Filter tools"
        .value=${this.bulkFilter}
        @sl-input=${(event: Event) => (this.bulkFilter = (event.target as HTMLInputElement).value)}
      ></sl-input>
      <sl-checkbox
        ?disabled=${!eligible.length}
        ?checked=${eligible.length > 0 && eligible.every((tool) => this.bulkSelected.has(tool.name))}
        @sl-change=${(event: Event) =>
          toggle(
            eligible.map((t) => t.name),
            (event.target as HTMLInputElement).checked
          )}
      >
        Select all ${eligible.length} matching tools
      </sl-checkbox>
      <ul
        style="max-height: 32vh; overflow: auto; list-style: none; padding: 0;"
      >
        ${visible.map(
          (tool) =>
            html`<li>
              <sl-checkbox
                ?disabled=${!canSetBulkRule(tool)}
                ?checked=${this.bulkSelected.has(tool.name)}
                @sl-change=${(event: Event) => toggle([tool.name], (event.target as HTMLInputElement).checked)}
                >${tool.name} ·
                ${!canSetBulkRule(tool) ? 'Edit rules on the tool' : tool.access_rules?.length ? ruleActionLabel(tool.access_rules[0].action) : 'No rule'}</sl-checkbox
              >
            </li>`
        )}
      </ul>
      <sl-select
        label="Rule for every call"
        .value=${this.bulkAction}
        @sl-change=${(event: Event) => (this.bulkAction = (event.target as HTMLSelectElement).value as RuleAction)}
      >
        <sl-option value="require_approval">Require approval</sl-option>
        <sl-option value="deny">Deny</sl-option
        ><sl-option value="allow">Allow</sl-option>
      </sl-select>
      ${selected.length ? html`<p role="status">${added} to add · ${changed} to change · ${selected.length - added - changed} already set</p>` : nothing}
      ${this.bulkError ? html`<p role="alert">${this.bulkError}</p>` : nothing}
      <sl-button
        slot="footer"
        ?disabled=${this.bulkSaving}
        @click=${() => (this.bulkServer = null)}
        >Cancel</sl-button
      >
      <sl-button
        slot="footer"
        variant="primary"
        ?loading=${this.bulkSaving}
        ?disabled=${!this.bulkSelected.size}
        @click=${this._applyBulkRule}
        >Save for ${this.bulkSelected.size} tools</sl-button
      >
    </sl-dialog>`;
  }

  private async _closeRuleSuggestions(
    results: SavedSuggestedRule[] = []
  ): Promise<void> {
    const server = this.suggestRulesFor?.server;
    const review = this.review;
    if (
      results.length &&
      (!review || !(await review.verified()) || review !== this.review)
    )
      return;
    if (results.length) this._endReview();
    else this._cancelReview();
    if (this._reportSavedRules(results, server)) void this.loadData();
  }

  // ─── Event handlers ──────────────────────────────────

  private _isSharedTool(tool: ToolWithRules): boolean {
    if (tool.source !== 'mcp') return false;
    const server = this.mcpServers.find(
      (server) => server.id === tool.source_id
    );
    return Boolean(server?.is_shared || server?.read_only);
  }

  private async _handleToggleEnabled(e: CustomEvent) {
    const detail = e.detail;
    const tool: ToolWithRules = detail.tool ? detail.tool : detail;
    if (this._isSharedTool(tool)) return;
    const isEnabled: boolean =
      detail.isEnabled !== undefined ? detail.isEnabled : !tool.is_enabled;

    try {
      this.tools = this.tools.map((t) => {
        if (toolRowKey(t) === toolRowKey(tool)) {
          return { ...t, is_enabled: isEnabled };
        }
        return t;
      });

      if (tool.config_id) {
        await updateToolConfiguration(tool.config_id, {
          is_enabled: isEnabled,
        });
      } else {
        const config = await createToolConfiguration({
          tool_name: tool.name,
          upstream_name: tool.upstream_name,
          tool_source: tool.source,
          mcp_server_id: tool.source_id,
          is_enabled: isEnabled,
          account_id: '',
        });
        this.tools = this.tools.map((t) => {
          if (toolRowKey(t) === toolRowKey(tool)) {
            return { ...t, config_id: config.id };
          }
          return t;
        });
      }
    } catch (err: any) {
      this.error = err.message || 'Failed to toggle tool';
      await this.loadData();
    }
  }

  private async _handleDeleteRule(e: CustomEvent) {
    const session = this.directorySession;
    if (e.detail.tool && this._isSharedTool(e.detail.tool)) return;
    const { rule, tool } = e.detail as {
      rule: AccessRuleSummary;
      tool?: { name?: string };
    };
    const toolName = tool?.name;
    const confirmed = await confirmDialog({
      title: 'Delete this access rule?',
      message: `The ${ruleActionLabel(rule.action).toLowerCase()} rule${
        toolName ? ` on ${toolName}` : ''
      }${rule.caller ? ' for ' + rule.caller.label : ''} stops applying as soon as it is deleted. This cannot be undone.`,
      detail:
        'Calls it matched fall through to the next rule, or to the default when no other rule matches.',
      confirmLabel: 'Delete rule',
      variant: 'danger',
    });
    if (!confirmed || (session && !this.canChangeTool(session))) {
      return;
    }

    try {
      await deleteAccessRule(rule.id);
      await this.loadData();
    } catch (err: any) {
      this.error = err.message || 'Failed to delete rule';
    }
  }

  private async _handleReorderRules(e: CustomEvent) {
    if (e.detail.tool && this._isSharedTool(e.detail.tool)) return;
    const { tool, previous, ordered, resolve, reject } = e.detail;
    try {
      await reorderAccessRules(tool.config_id, previous, ordered);
      this.tools = this.tools.map((item) =>
        item.config_id !== tool.config_id
          ? item
          : {
              ...item,
              access_rules: ordered.map((id: string, priority: number) => ({
                ...item.access_rules?.find((rule) => rule.id === id),
                priority,
              })),
            }
      );
      resolve();
    } catch (error) {
      reject(error);
    }
  }

  // ─── MCP Server handlers ────────────────────────────

  /** A search or any native filter is set. */
  private _nativeFiltersActive(): boolean {
    const { query, agents, rules } = this.nativeFilters;
    return Boolean(query?.trim() || agents.length || rules.length);
  }

  /** A search or any MCP filter is set. */
  private _mcpFiltersActive(): boolean {
    const { query, statuses, servers, rules, workflows } = this.filters;
    return Boolean(
      query?.trim() ||
      statuses.length ||
      servers.length ||
      rules.length ||
      workflows.length
    );
  }

  private async _handleServerAdded(e: CustomEvent) {
    this.oauthAlert = null;
    this.launchingServer = false;
    this.isAddingMCPServer = false;
    this._reportSavedRules(e.detail?.savedRules || [], e.detail?.server);
    if (e.detail?.suggestionNote) {
      showToast(`Server added. ${e.detail.suggestionNote}`, 'primary');
    }
    await this.loadData();
    if (e.detail?.server) {
      if (this.mcpSetupOpen) this._selectMcpSetupServer(e.detail.server.id);
      else this._chooseAccess(e.detail.server);
    }
  }

  /** Report the last save and return whether the inventory needs refreshing. */
  private _reportSavedRules(
    results: SavedSuggestedRule[],
    server?: Pick<MCPServer, 'id' | 'name'>
  ): boolean {
    if (!results.length) return false;
    const counts: string[] = [];
    for (const [status, label] of [
      ['created', 'added'],
      ['updated', 'changed'],
      ['exists', 'already exist'],
    ]) {
      const n = results.filter((r) => r.status === status).length;
      if (n) {
        const verb = status === 'exists' && n === 1 ? 'already exists' : label;
        counts.push(`${n} ${n === 1 ? 'rule' : 'rules'} ${verb}`);
      }
    }
    const changed = results.filter((r) => r.status !== 'exists');
    this.starterNotice = {
      counts: counts.join(' · '),
      summaries: changed.length <= 3 ? changed.map((r) => r.summary) : [],
      server,
    };
    return changed.length > 0;
  }

  private async _handleServerUpdated(
    event: CustomEvent<{ server: MCPServer }>
  ) {
    const saved = event.detail.server;
    if (this.mcpSetupOpen) this._selectMcpSetupServer(saved.id);
    const reconnecting =
      this.editingMCPServer?.status === 'error' ||
      (saved.auth_type === 'bearer' &&
        this.editingMCPServer?.auth_type === 'oauth');
    this.editingMCPServer = null;
    if (
      reconnecting &&
      saved.status !== 'disabled' &&
      this.canConfigure(saved) &&
      canManageServer(
        this.permissions,
        this.currentUser?.id,
        saved,
        'manage_mcp_servers'
      )
    ) {
      this.oauthAlert = null;
      this.oauthRecovery = null;
      await this._handleScanMCPServer(saved.id);
      if (!this.mcpSetupOpen) {
        this._chooseAccess(
          this.mcpServers.find((server) => server.id === saved.id) || saved
        );
      }
      return;
    }
    await this.loadData();
  }

  private async _closeServerForm(
    event: CustomEvent<{ success: boolean }>
  ): Promise<void> {
    const adding = this.isAddingMCPServer;
    this.launchingServer = false;
    this.isAddingMCPServer = false;
    this.editingMCPServer = null;
    this._clearMcpSetupReturn();
    clearRuleSuggestions();
    if (!this.mcpSetupOpen || !adding || event.detail?.success) return;
    // The form can save an OAuth server before it opens provider sign-in.
    // Re-read inventory so a retry uses that saved server.
    const form = event.currentTarget as MCPServerForm;
    const savedId = form.server?.id;
    this.mcpSetupInventoryReady = false;
    await this.loadData();
    if (
      this.mcpSetupOpen &&
      savedId &&
      this.mcpServers.some((server) => server.id === savedId)
    ) {
      this._selectMcpSetupServer(savedId);
    }
  }

  private _handleServerEdit(e: CustomEvent) {
    return this._editServer((e.detail.server ?? e.detail).id);
  }

  private get recoverableServer(): MCPServer | undefined {
    if (!this.oauthRecovery || this.toolsContextLoading || this.refreshing)
      return;
    return this.mcpServers.find(
      (server) =>
        server.id.toLowerCase() === this.oauthRecovery?.id.toLowerCase() &&
        canManageServer(
          this.permissions,
          this.currentUser?.id,
          server,
          'edit_mcp_servers'
        ) &&
        !server.is_shared &&
        !server.read_only &&
        server.status &&
        server.status !== 'disabled' &&
        (server.connection_mode !== 'per_member' ||
          this.memberAccess?.can_manage === true)
    );
  }

  private serverAction(): () => boolean {
    const generation = this.toolsLoadGeneration;
    const membership = getConsoleAuthIdentity();
    const user = this.currentUser?.id;
    return () =>
      this.signInCurrent() &&
      generation === this.toolsLoadGeneration &&
      membership === getConsoleAuthIdentity() &&
      user === this.currentUser?.id;
  }

  private canEditOAuth(serverId: string): boolean {
    const server = this.mcpServers.find((item) => item.id === serverId);
    return (
      !!this.currentUser &&
      !!server &&
      server.auth_type === 'oauth' &&
      server.status !== 'disabled' &&
      this.canConfigure(server) &&
      canManageServer(
        this.permissions,
        this.currentUser.id,
        server,
        'edit_mcp_servers'
      )
    );
  }

  private editRequest = 0;
  private async _editServer(id: string, useApiKey = false) {
    const action = this.serverAction();
    const request = ++this.editRequest;
    const current = () => action() && this.editRequest === request;
    try {
      // Lists contain public OAuth config only. Fetch redacted credential
      // markers on demand so an edit preserves stored write-only secrets.
      const signal = this.memberRead?.signal ?? new AbortController().signal;
      const [detail] = await withMemberStates<MCPServer>(
        [await getMCPServer(id, current)],
        signal,
        this.currentUser ?? undefined
      );
      if (!current()) return;
      if (
        signal.aborted ||
        !this.isConnected ||
        detail.id?.toLowerCase() !== id.toLowerCase() ||
        !canManageServer(
          this.permissions,
          this.currentUser?.id,
          detail,
          'edit_mcp_servers'
        ) ||
        !this.canConfigure(detail)
      )
        return;
      this._rememberMcpSetupReturn('discovery', detail.id);
      this.editingWithKey = useApiKey;
      this.editingMCPServer = detail;
      this.launchingServer = false;
      this.isAddingMCPServer = false;
    } catch (err: any) {
      if (current()) this.error = 'Failed to load MCP server for editing.';
    }
  }

  private async _handleConnectOAuth(serverId: string) {
    const action = this.serverAction();
    const current = () => action() && this.canEditOAuth(serverId);
    if (!current()) return;
    this._rememberMcpSetupReturn('discovery', serverId);
    this.mcpServers = this.mcpServers.map((server) =>
      server.id === serverId
        ? { ...server, connection_state: 'connecting' }
        : server
    );
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/mcp-servers/${serverId}/oauth/authorize-token`,
        {
          method: 'POST',
          retryAuth: false,
          noReplay: true,
          redirect: 'error',
          isCurrent: current,
        }
      );
      if (!current()) return;
      if (!response.ok) throw new Error('Could not start OAuth authorization.');
      const { authorize_token: token } = await response.json();
      if (!current()) return;
      if (typeof token !== 'string' || !token)
        throw new Error('Missing authorization.');
      window.location.assign(
        `${REST_API_PREFIX}/mcp-servers/${serverId}/oauth/authorize?code=${encodeURIComponent(token)}`
      );
    } catch {
      if (!current()) return;
      this._clearMcpSetupReturn();
      this.oauthRecovery = null;
      this.oauthFailure =
        'Preloop could not open provider sign-in. Refresh Tools and reconnect.';
      this.oauthAlert = 'error';
      await this.loadData();
    }
  }

  private async _handleDisconnectOAuth(serverId: string) {
    const action = this.serverAction();
    const current = () => action() && this.canEditOAuth(serverId);
    if (!current()) return;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/mcp-servers/${serverId}/oauth/disconnect`,
        {
          method: 'POST',
          retryAuth: false,
          noReplay: true,
          redirect: 'error',
          isCurrent: current,
        }
      );
      if (!current()) return;
      if (!response.ok) throw new Error('Could not disconnect OAuth.');
      const updated = await response.json();
      if (!current() || updated.id !== serverId) return;
      this.mcpServers = this.mcpServers.map((server) =>
        server.id === serverId ? updated : server
      );
    } catch {
      if (!current()) return;
      this.oauthRecovery = null;
      this.oauthFailure =
        'Preloop could not disconnect the account. Refresh Tools and try again.';
      this.oauthAlert = 'error';
    }
  }

  private async _handleRegisterOAuth(serverId: string): Promise<void> {
    const action = this.serverAction();
    const current = () => action() && this.canEditOAuth(serverId);
    const server = this.mcpServers.find((item) => item.id === serverId);
    if (!server || !current()) return;
    const result = await registerClientAgain(server, current);
    if (result && current())
      showToast(result.message, result.ok ? 'success' : 'warning');
  }

  /** Refresh server health and return only the diagnostic from this scan. */
  private async _handleScanMCPServer(serverId: string): Promise<string> {
    this.error = null;
    let diagnostic = '';
    try {
      await scanMCPServer(serverId);
    } catch (error) {
      diagnostic =
        error instanceof Error ? error.message : 'Failed to scan MCP server';
    }
    // A failed scan still updates server health and keeps its cached tools.
    await this.loadData();
    if (diagnostic) this.error = diagnostic;
    return diagnostic;
  }

  /** Remove several servers (unreachable imports) with one reload. */
  private async _handleDeleteMCPServers(serverIds: string[]) {
    const failed: string[] = [];
    for (const id of serverIds) {
      try {
        await deleteMCPServer(id);
      } catch {
        failed.push(
          this.mcpServers.find((server) => server.id === id)?.name || id
        );
      }
    }
    if (failed.length) {
      this.error = `Could not remove ${failed.join(', ')}. Try again, or remove them one by one.`;
    } else {
      showToast(
        `Removed ${serverIds.length} ${serverIds.length === 1 ? 'server' : 'servers'}.`,
        'success'
      );
    }
    await this.loadData();
  }

  private async _handleDeleteMCPServer(serverId: string) {
    try {
      await deleteMCPServer(serverId);
      await this.loadData();
    } catch (err: any) {
      this.error = err.message || 'Failed to delete MCP server';
    }
  }

  private async _handleToggleMCPServer(e: CustomEvent) {
    const { id, enabled } = e.detail;
    const server = this.mcpServers.find((item) => item.id === id);
    if (!server || enabled !== (server.status === 'disabled')) return;
    const active = this.serverAction();
    const current = () =>
      active() &&
      this.mcpServers.includes(server) &&
      this.canConfigure(server) &&
      canManageServer(
        this.permissions,
        this.currentUser?.id,
        server,
        'edit_mcp_servers'
      );
    if (!current()) return;
    try {
      if (await changeServerStatus(server, current)) await this.loadData();
    } catch {
      if (current())
        this.error =
          'Could not confirm the change. Refresh and check the server status.';
    }
  }

  // ─── Import / Export ─────────────────────────────────

  private canChangeTool(session?: ConsoleSession): boolean {
    return (
      !!session?.enabled &&
      this.policyScopeCurrent(session) &&
      canConfigureTool(session.permissions)
    );
  }

  private policyScopeCurrent(session?: ConsoleSession): boolean {
    return (
      !session ||
      (this.isConnected &&
        this.directorySession === session &&
        !session.cache.disposed)
    );
  }

  private async _exportPolicies(): Promise<void> {
    const session = this.directorySession;
    this.isExporting = true;
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/export?format=yaml'
      );
      if (!response.ok) {
        const error = await response.json();
        throw new Error(error.detail || 'Failed to export');
      }
      const blob = await response.blob();
      if (!this.policyScopeCurrent(session)) return;
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'preloop-tools-config.yaml';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.URL.revokeObjectURL(url);
    } catch (err: any) {
      if (this.policyScopeCurrent(session))
        this.error = err.message || 'Failed to export configuration';
    } finally {
      this.isExporting = false;
    }
  }

  private _triggerImport(): void {
    const session = this.directorySession;
    if (session && !this.canChangeTool(session)) return;
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = '.yaml,.yml';
    input.onchange = async () => {
      const file = input.files?.[0];
      if (!file || (session && !this.canChangeTool(session))) return;
      await this._importFile(file);
    };
    input.click();
  }

  /**
   * Apply a policy YAML file, after saying what it replaces.
   *
   * Tools has no diff of its own, so the confirm points at the Policies page,
   * whose Import shows one before anything changes.
   */
  private async _importFile(file: File): Promise<void> {
    const session = this.directorySession;
    const confirmed = await confirmDialog({
      title: 'Apply this configuration?',
      message: `Importing ${file.name} replaces the matching MCP servers, approval routes and access rules with the ones in the file. This page applies it without a preview.`,
      detail:
        'To see a diff before anything changes, cancel and use Import YAML on the Rules page.',
      confirmLabel: 'Apply file',
      variant: 'danger',
    });
    if (session && !this.canChangeTool(session)) return;
    if (!confirmed) {
      showToast('Nothing was imported.', 'neutral', {
        label: 'Preview on Rules',
        onClick: () => Router.go(consoleHref('/console/policies')),
      });
      return;
    }
    try {
      const formData = new FormData();
      formData.append('file', file);

      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/upload',
        {
          method: 'POST',
          body: formData,
        }
      );

      if (!response.ok) {
        const error = await response.json();
        throw new Error(
          error.detail?.message || error.detail || 'Failed to import'
        );
      }

      if (!this.policyScopeCurrent(session)) return;
      showToast(`Imported ${file.name}.`, 'success');
      await this.loadData();
    } catch (err: any) {
      if (this.policyScopeCurrent(session))
        this.error = err.message || 'Failed to import configuration';
    }
  }

  // ─── Approval Route handlers ────────────────────────

  private _openPolicyDialog(policy: ApprovalWorkflow | null = null) {
    if (!this.can('manage_approval_routes')) {
      this.error = 'You need permission to manage approval routes.';
      return;
    }
    this.editingPolicy = policy;
    this.showPolicyDialog = true;
  }

  private _closePolicyDialog() {
    this.showPolicyDialog = false;
    this.editingPolicy = null;
  }

  private async _handlePolicySaved() {
    this._closePolicyDialog();
    await this.loadData();
  }

  private async _handleDeletePolicy(policy: ApprovalWorkflow) {
    const usedBy = this.tools.filter((tool) =>
      this._toolUsesWorkflow(tool, policy.id)
    ).length;
    const confirmed = await confirmDialog({
      title: 'Delete this approval route?',
      message: `"${approvalRouteLabel(policy.name)}" will be deleted. This cannot be undone.`,
      detail:
        usedBy > 0
          ? `${usedBy} ${usedBy === 1 ? 'tool uses' : 'tools use'} it for approvals. Their rules are unlinked from it, so check that each still routes approvals where you expect.`
          : this.activeTab === 'workflows'
            ? 'Any rules using this route will be unlinked. Check their approval settings.'
            : 'No tool on this page uses it.',
      confirmLabel: 'Delete route',
      variant: 'danger',
    });
    if (!confirmed) {
      return;
    }
    try {
      await deleteApprovalWorkflow(policy.id);
      if (this.filters.workflows.includes(policy.id)) {
        this.filters = {
          ...this.filters,
          workflows: this.filters.workflows.filter((id) => id !== policy.id),
        };
        this._syncFilterLocation();
      }
      await this.loadData();
    } catch (err: any) {
      this.error = err.message || 'Failed to delete route';
    }
  }

  // ─── Render helpers ──────────────────────────────────

  /** "/" puts the cursor in the search box, unless the user is typing. */
  private _onSlashKey = (e: KeyboardEvent): void => {
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
    const target = e.composedPath()[0] as HTMLElement | undefined;
    if (
      target &&
      (target.isContentEditable ||
        ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))
    ) {
      return;
    }
    const toolbar = this.renderRoot.querySelector(
      this.activeTab === 'native'
        ? '.native-toolbar list-toolbar'
        : '.toolbar-wrap:not(.native-toolbar) list-toolbar'
    );
    const input = toolbar?.shadowRoot?.querySelector('sl-input') as
      HTMLElement | null | undefined;
    if (!input) return;
    e.preventDefault();
    input.focus();
  };

  private _cancelFilterSearch(): void {
    if (this.filterSearchTimer !== null)
      window.clearTimeout(this.filterSearchTimer);
    if (this.nativeSearchTimer !== null)
      window.clearTimeout(this.nativeSearchTimer);
    this.filterSearchTimer = this.nativeSearchTimer = null;
  }

  private _readFilterLocation(): void {
    const params = new URLSearchParams(window.location.search);
    const detailId = params.get('server');
    if (detailId !== this.detailId) this.detailQuery = '';
    this.detailId = this.activeTab === 'mcp' ? detailId : null;
    this.filters = {
      query: params.get('mcp_q') ?? '',
      statuses: params.getAll('mcp_status'),
      servers: params.getAll('mcp_server'),
      rules: params.getAll('mcp_rule'),
      workflows: params.getAll('mcp_workflow'),
    };
    this.nativeFilters = {
      query: params.get('native_q') ?? '',
      agents: params.getAll('native_agent'),
      rules: params.getAll('native_rule'),
    };
    const sort = params.get('mcp_sort');
    this.layout = {
      sort: isToolSort(sort) ? sort : 'rules',
      open: params.getAll('mcp_open'),
      closed: params.getAll('mcp_closed'),
    };
    const nativeSort = params.get('native_sort');
    this.nativeLayout = {
      sort: isToolSort(nativeSort) ? nativeSort : 'rules',
      open: params.getAll('native_open'),
      closed: params.getAll('native_closed'),
    };
  }

  private _syncFilterLocation(): void {
    replaceListFilters({
      mcp_q: this.filters.query,
      mcp_status: this.filters.statuses,
      mcp_server: this.filters.servers,
      mcp_rule: this.filters.rules,
      mcp_workflow: this.filters.workflows,
      native_q: this.nativeFilters.query,
      native_agent: this.nativeFilters.agents,
      native_rule: this.nativeFilters.rules,
      // The default sort stays out of the URL so plain links stay plain.
      mcp_sort: this.layout.sort === 'rules' ? null : this.layout.sort,
      mcp_open: this.layout.open,
      mcp_closed: this.layout.closed,
      native_sort:
        this.nativeLayout.sort === 'rules' ? null : this.nativeLayout.sort,
      native_open: this.nativeLayout.open,
      native_closed: this.nativeLayout.closed,
    });
  }

  private _setLayout(family: 'mcp' | 'native', patch: Partial<ToolsLayout>) {
    if (family === 'mcp') this.layout = { ...this.layout, ...patch };
    else this.nativeLayout = { ...this.nativeLayout, ...patch };
    this._syncFilterLocation();
  }

  private _onSectionsChange(
    family: 'mcp' | 'native',
    e: CustomEvent<ToolSectionsState>
  ) {
    if (family === 'mcp' && this.currentUser?.id) {
      try {
        localStorage.setItem(
          `preloop.tools.openServers.${this.currentUser.id}`,
          JSON.stringify(e.detail.open)
        );
      } catch {
        /* The URL still remembers this visit. */
      }
    }
    this._setLayout(family, { open: e.detail.open, closed: e.detail.closed });
  }

  private _renderSortSelect(family: 'mcp' | 'native') {
    const layout = family === 'mcp' ? this.layout : this.nativeLayout;
    return html`<sl-select
      class="sort-select"
      label="Sort tools"
      .value=${layout.sort}
      @sl-change=${(e: Event) => {
        const value = selectValue(e);
        this._setLayout(family, { sort: isToolSort(value) ? value : 'rules' });
      }}
    >
      ${TOOL_SORTS.map(
        (sort) => html`<sl-option value=${sort.value}>${sort.label}</sl-option>`
      )}
    </sl-select>`;
  }

  /**
   * What narrows the list now, one removable chip each, with "Clear all".
   * The selects say the same thing, but they sit behind "Filters" on a
   * phone and do not show a search at all.
   */
  private _renderFilterChips(
    chips: Array<{ label: string; remove: () => void }>,
    clearAll: () => void
  ) {
    if (chips.length === 0) return nothing;
    return html`<div
      class="filter-chips"
      role="group"
      aria-label="Active filters"
      data-testid="filter-chips"
    >
      ${chips.map(
        (chip) =>
          html`<sl-tag
            size="small"
            removable
            data-testid="filter-chip"
            @sl-remove=${chip.remove}
            >${chip.label}</sl-tag
          >`
      )}
      <sl-button
        size="small"
        variant="text"
        data-testid="clear-all-filters"
        @click=${clearAll}
        >Clear all</sl-button
      >
    </div>`;
  }

  private _serverLabel(id: string): string {
    return id === 'preloop'
      ? 'Built-in'
      : this.mcpServers.find((server) => server.id === id)?.name || id;
  }

  private _mcpFilterChips() {
    const { query, statuses, servers, rules, workflows } = this.filters;
    const workflowName = (id: string) =>
      this.approvalPolicies.find((policy) => policy.id === id)?.name || id;
    const without = (list: string[], value: string) =>
      list.filter((item) => item !== value);
    return [
      ...(query
        ? [
            {
              label: `Search: "${query}"`,
              remove: () => {
                this._cancelFilterSearch();
                this._setFilterValues({ query: '' });
              },
            },
          ]
        : []),
      ...statuses.map((value) => ({
        label: `Status: ${STATUS_LABELS[value] || value}`,
        remove: () =>
          this._setFilterValues({ statuses: without(statuses, value) }),
      })),
      ...servers.map((value) => ({
        label: `Server: ${this._serverLabel(value)}`,
        remove: () =>
          this._setFilterValues({ servers: without(servers, value) }),
      })),
      ...rules.map((value) => ({
        label: `Rules: ${RULE_LABELS[value] || value}`,
        remove: () => this._setFilterValues({ rules: without(rules, value) }),
      })),
      ...workflows.map((value) => ({
        label: `Route: ${approvalRouteLabel(workflowName(value))}`,
        remove: () =>
          this._setFilterValues({ workflows: without(workflows, value) }),
      })),
    ];
  }

  private _nativeFilterChips() {
    const { query, agents, rules } = this.nativeFilters;
    const without = (list: string[], value: string) =>
      list.filter((item) => item !== value);
    return [
      ...(query
        ? [
            {
              label: `Search: "${query}"`,
              remove: () => {
                this._cancelFilterSearch();
                this._setNativeFilterValues({ query: '' });
              },
            },
          ]
        : []),
      ...agents.map((value) => ({
        label: `Agent: ${nativeAdapterGroupName(value)}`,
        remove: () =>
          this._setNativeFilterValues({ agents: without(agents, value) }),
      })),
      ...rules.map((value) => ({
        label: `Rules: ${RULE_LABELS[value] || value}`,
        remove: () =>
          this._setNativeFilterValues({ rules: without(rules, value) }),
      })),
    ];
  }

  private _onFilterPopState = (): void => {
    this._cancelFilterSearch();
    this._readMcpSetupLocation();
    const previous = this.activeTab;
    this.activeTab = this._resolveInitialTab();
    this._readFilterLocation();
    if ((previous === 'workflows') !== (this.activeTab === 'workflows')) {
      this.clearTools();
      void this.loadData();
      return;
    }
    this._openWorkflowDeepLink();
  };

  private _clearFilters() {
    this._cancelFilterSearch();
    this.filters = { ...EMPTY_FILTERS };
    this._syncFilterLocation();
  }

  private _setFilterValues(patch: Partial<ToolsFilters>) {
    this.filters = { ...this.filters, ...patch };
    this._syncFilterLocation();
  }

  private _toggleSingleFilter(
    key: 'statuses' | 'servers' | 'rules' | 'workflows',
    value: string
  ) {
    const current = this.filters[key];
    const already = current.length === 1 && current[0] === value;
    this._setFilterValues({ [key]: already ? [] : [value] });
  }

  private _handleSearchChange(event: CustomEvent<{ value: string }>) {
    if (this.filterSearchTimer !== null)
      window.clearTimeout(this.filterSearchTimer);
    const query = event.detail.value;
    this.filterSearchTimer = window.setTimeout(() => {
      this.filterSearchTimer = null;
      this._setFilterValues({ query });
    }, 250);
  }

  private _handleViewChange(event: CustomEvent<{ value: ListViewMode }>) {
    this.viewMode = event.detail.value;
    saveViewMode(VIEW_MODE_KEY, event.detail.value);
  }

  private _handleStatusFilterChange(event: Event) {
    const value = selectValue(event);
    this._setFilterValues({ statuses: value ? [value] : [] });
  }

  private _handleServerFilterChange(event: Event) {
    const value = selectValue(event);
    this._setFilterValues({ servers: value ? [value] : [] });
  }

  private _handleRulesFilterChange(event: Event) {
    const value = selectValue(event);
    this._setFilterValues({ rules: value ? [value] : [] });
  }

  private _handleWorkflowFilterChange(event: Event) {
    const value = selectValue(event);
    this._setFilterValues({ workflows: value ? [value] : [] });
  }

  private _setNativeFilterValues(patch: Partial<NativeFilters>) {
    this.nativeFilters = { ...this.nativeFilters, ...patch };
    this._syncFilterLocation();
  }

  private _clearNativeFilters() {
    this._cancelFilterSearch();
    this.nativeFilters = { ...EMPTY_NATIVE_FILTERS };
    this._syncFilterLocation();
  }

  private _toggleSingleNativeFilter(value: string) {
    const current = this.nativeFilters.rules;
    const already = current.length === 1 && current[0] === value;
    this._setNativeFilterValues({ rules: already ? [] : [value] });
  }

  private _handleNativeSearchChange(event: CustomEvent<{ value: string }>) {
    if (this.nativeSearchTimer !== null)
      window.clearTimeout(this.nativeSearchTimer);
    const query = event.detail.value;
    this.nativeSearchTimer = window.setTimeout(() => {
      this.nativeSearchTimer = null;
      this._setNativeFilterValues({ query });
    }, 250);
  }

  private _handleNativeAgentFilterChange(event: Event) {
    const value = selectValue(event);
    this._setNativeFilterValues({ agents: value ? [value] : [] });
  }

  private _handleNativeRulesFilterChange(event: Event) {
    const value = selectValue(event);
    this._setNativeFilterValues({ rules: value ? [value] : [] });
  }

  private async _loadGovernanceDefaults(
    firstPage?: ReturnType<typeof getAccountAgents>
  ): Promise<void> {
    const generation = this.toolsLoadGeneration;
    try {
      const response = await getAccountGovernanceDefaults();
      if (generation !== this.toolsLoadGeneration) return;
      this.governanceOverrideAgents = [];
      this.mcpDefault = response.mcp_default ?? null;
      this.governanceResponse = response;
      this.governanceLoadFailed = false;
      if (response.override_agent_ids.length > 0) {
        try {
          const agents = await (firstPage ?? getAccountAgents({ limit: 100 }));
          if (generation !== this.toolsLoadGeneration) return;
          const names = new Map<string, string>(
            (agents.items || []).map((agent) => [agent.id, agent.display_name])
          );
          // An override can belong to an agent the first list page did not
          // return (retired, or past the first hundred). Ask for the ones the
          // line actually shows, by id; anything still unknown is "Unnamed
          // agent" with its id in the title, never a raw UUID in the text.
          const shown = response.override_agent_ids.slice(0, 5);
          await Promise.all(
            shown
              .filter((id) => !names.has(id))
              .map(async (id) => {
                try {
                  const detail = await getAccountAgent(id, { include: [] });
                  if (detail?.agent?.display_name) {
                    names.set(id, detail.agent.display_name);
                  }
                } catch {
                  // Unknown stays unnamed.
                }
              })
          );
          if (generation !== this.toolsLoadGeneration) return;
          this.governanceOverrideAgents = response.override_agent_ids.map(
            (id) => ({ id, name: names.get(id) || '' })
          );
        } catch {
          if (generation !== this.toolsLoadGeneration) return;
          this.governanceOverrideAgents = response.override_agent_ids.map(
            (id) => ({ id, name: '' })
          );
        }
      }
    } catch {
      if (generation !== this.toolsLoadGeneration) return;
      // Card is additive; a load failure must not degrade the Tools page.
      this.mcpDefault = null;
      this.governanceResponse = undefined;
      this.governanceLoadFailed = true;
    }
  }

  private async _saveGovernanceDefaults(
    patch: Partial<AccountGovernanceDefaults>
  ): Promise<boolean> {
    // Send only the edited native setting. Another form owns the MCP default.
    this.savingGovernanceDefaults = true;
    try {
      const response = await updateAccountGovernanceDefaults(patch);
      this.governanceResponse = response;
      this.governanceSaveError = null;
      return true;
    } catch {
      this.governanceSaveError = 'Could not save. Try again.';
      return false;
    } finally {
      this.savingGovernanceDefaults = false;
    }
  }

  /**
   * Account default for a native tool with no rule of its own.
   * `true` asks a human, `false` runs without asking, `null` is unread or
   * failed to load — the backend treats an unset default as enforce, so we
   * must not claim "allowed" until this value is known.
   */
  private _nativeAsksByDefault(): boolean | null {
    if (!this.governanceDefaults) {
      return null;
    }
    return this.governanceDefaults.native_tool_approvals !== 'off';
  }

  private _defaultWorkflowLabel(): string {
    const name = this.approvalPolicies.find((p) => p.is_default)?.name;
    return name ? `Default route (${name})` : 'Default route';
  }

  private _nativeWorkflowSelectValue(defaults: {
    approval_workflow_id?: string | null;
  }): string {
    const selected = defaults.approval_workflow_id ?? '';
    const defaultId = this.approvalPolicies.find((p) => p.is_default)?.id;
    return selected && selected === defaultId ? '' : selected;
  }

  /**
   * Account-default strip for native tool-call approvals. Same three ids as
   * the PR 382 card, flattened to one hairline row on the Native tab.
   */
  private _renderNativeApprovalDefaultsCard() {
    if (this.governanceLoadFailed) {
      return html`
        <div class="defaults-strip" id="native-approvals-defaults-card">
          <div class="governance-error">
            Could not load this setting.
            <a
              href="#"
              @click=${(e: Event) => {
                e.preventDefault();
                void this._loadGovernanceDefaults();
              }}
              >Retry</a
            >
          </div>
        </div>
      `;
    }
    if (!this.governanceDefaults) {
      return html``;
    }
    const defaults = this.governanceDefaults;
    const enforced = defaults.native_tool_approvals !== 'off';
    const overrides = this.governanceOverrideAgents;
    const shownOverrides = overrides.slice(0, 5);
    const hiddenOverrideCount = overrides.length - shownOverrides.length;
    return html`
      <div class="defaults-strip" id="native-approvals-defaults-card">
        <answer-window
          scope="account"
          .saved=${this.governanceResponse}
          @defaults-saved=${(
            event: CustomEvent<AccountGovernanceDefaultsResponse>
          ) => {
            this.governanceResponse = event.detail;
          }}
          .editable=${this.can('manage_account')}
        ></answer-window>
        <div class="defaults-strip-row">
          <sl-switch
            id="native-approvals-default-switch"
            size="small"
            ?checked=${enforced}
            ?disabled=${this.savingGovernanceDefaults}
            @sl-change=${async (e: Event) => {
              const target = e.target as HTMLInputElement;
              const saved = await this._saveGovernanceDefaults({
                native_tool_approvals: target.checked ? 'enforce' : 'off',
              });
              if (!saved) {
                target.checked = enforced;
              }
            }}
          >
            Ask a human before
            running${this.savingGovernanceDefaults ? ' Saving…' : ''}
          </sl-switch>
          ${
            enforced
              ? html`
                  <span class="strip-sep" aria-hidden="true">·</span>
                  <sl-select
                    id="native-approvals-default-workflow"
                    size="small"
                    hoist
                    label="Send requests to"
                    style="min-width: 260px;"
                    ?disabled=${this.savingGovernanceDefaults}
                    .value=${this._nativeWorkflowSelectValue(defaults)}
                    @sl-change=${(e: Event) => {
                      const select = e.target as HTMLSelectElement;
                      const previous =
                        this._nativeWorkflowSelectValue(defaults);
                      void this._saveGovernanceDefaults({
                        approval_workflow_id: select.value || null,
                      }).then((saved) => {
                        if (!saved) {
                          select.value = previous;
                        }
                      });
                    }}
                  >
                    <sl-option value=""
                      >${this._defaultWorkflowLabel()}</sl-option
                    >
                    ${this.approvalPolicies
                      .filter((workflow) => !workflow.is_default)
                      .map(
                        (workflow) => html`
                          <sl-option value=${workflow.id}>
                            ${approvalRouteLabel(workflow.name)}
                          </sl-option>
                        `
                      )}
                  </sl-select>
                `
              : ''
          }
          ${
            overrides.length > 0
              ? html`
                  <span class="strip-sep" aria-hidden="true">·</span>
                  <div class="meta-line" id="native-approvals-override-list">
                    ${
                      overrides.length === 1
                        ? '1 agent uses its own setting: '
                        : `${overrides.length} agents use their own setting: `
                    }
                    ${shownOverrides.map(
                      (agent, index) =>
                        html`${index > 0 ? ', ' : ''}<a
                            href="/console/agents/${agent.id}"
                            title=${agent.name ? nothing : agent.id}
                            >${agent.name || 'Unnamed agent'}</a
                          >`
                    )}${
                      hiddenOverrideCount > 0
                        ? html`,
                            <a href="/console/agents"
                              >and ${hiddenOverrideCount} more</a
                            >`
                        : ''
                    }
                  </div>
                `
              : ''
          }
        </div>
        <approval-readiness
          .enforced=${enforced}
          .revision=${this.approvalPolicies}
          .workflowId=${defaults.approval_workflow_id || ''}
        ></approval-readiness>
        ${
          !enforced
            ? html`
                <div class="governance-notice" role="status">
                  <sl-icon name="exclamation-triangle"></sl-icon>
                  Native tool calls run without asking. Calls are still
                  recorded. Agents set to always ask keep asking.
                </div>
              `
            : ''
        }
        ${
          this.governanceSaveError
            ? html`<div class="governance-error">
                ${this.governanceSaveError}
              </div>`
            : ''
        }
      </div>
    `;
  }

  private _toolNoun(count: number): string {
    return count === 1 ? 'tool' : 'tools';
  }

  private _resultsLabel(shown: number, total: number): string {
    const noun = this._toolNoun(total);
    if (shown === total) {
      return `${shown} ${noun}`;
    }
    return `${shown} of ${total} ${noun}`;
  }

  private _renderStripCount(
    count: number,
    label: string,
    options: {
      active?: boolean;
      tooltip?: string;
      onClick?: () => void;
    } = {}
  ) {
    const button = html`
      <button
        type="button"
        class="strip-count${options.active ? ' active' : ''}"
        aria-pressed=${String(Boolean(options.active))}
        @click=${options.onClick}
      >
        ${count} ${label}
      </button>
    `;
    if (options.tooltip) {
      return html`<sl-tooltip content=${options.tooltip}
        >${button}</sl-tooltip
      >`;
    }
    return button;
  }

  private _renderSummaryStrip() {
    const stats = this._getStats();
    const status = this.filters.statuses[0] || '';
    const rule = this.filters.rules[0] || '';
    const noFilters =
      this.filters.statuses.length === 0 &&
      this.filters.servers.length === 0 &&
      this.filters.rules.length === 0 &&
      this.filters.workflows.length === 0 &&
      !this.filters.query;
    const unavailableTooltip =
      stats.unavailableReasons.length > 0
        ? stats.unavailableReasons.join('; ')
        : 'Some tools require trackers to be configured';

    return html`
      <div class="summary-strip">
        ${this._renderStripCount(stats.total, this._toolNoun(stats.total), {
          active: noFilters,
          onClick: () => this._clearFilters(),
        })}
        <span class="strip-sep" aria-hidden="true">·</span>
        ${this._renderStripCount(stats.enabled, `of ${stats.total} enabled`, {
          active: status === 'enabled',
          onClick: () => this._toggleSingleFilter('statuses', 'enabled'),
        })}
        <span class="strip-sep" aria-hidden="true">·</span>
        ${this._renderStripCount(stats.withRules, 'with rules', {
          active: rule === 'with_rules',
          onClick: () => this._toggleSingleFilter('rules', 'with_rules'),
        })}
        <span class="strip-sep" aria-hidden="true">·</span>
        ${this._renderStripCount(stats.requireApproval, 'require approval', {
          active: rule === 'require_approval',
          onClick: () => this._toggleSingleFilter('rules', 'require_approval'),
        })}
        ${
          stats.contextTaxTokens > 0
            ? html`<span class="strip-sep" aria-hidden="true">·</span>
                <span class="strip-note">
                  Enabled tools add
                  <strong
                    >~${stats.contextTaxTokens.toLocaleString()} tokens</strong
                  >
                  to every request
                </span>`
            : ''
        }
        ${
          stats.unavailable > 0
            ? html`<span class="strip-sep" aria-hidden="true">·</span>
                ${this._renderStripCount(stats.unavailable, 'unavailable', {
                  active: status === 'unavailable',
                  tooltip: unavailableTooltip,
                  onClick: () =>
                    this._toggleSingleFilter('statuses', 'unavailable'),
                })}`
            : ''
        }
      </div>
    `;
  }

  private _openWorkflowDeepLink(): void {
    if (this.toolsContextLoading) return;
    this._openAddServerDeepLink();
    const url = new URL(window.location.href);
    const id = url.searchParams.get('edit_workflow');
    if (!id) return;
    if (isNewConsole() && url.pathname === '/console/tools')
      url.searchParams.set('tab', 'workflows');
    url.searchParams.delete('edit_workflow');
    window.history.replaceState(window.history.state, '', url);
    const workflow = this.approvalPolicies.find((item) => item.id === id);
    if (id === 'new' || workflow) this._openPolicyDialog(workflow || null);
    else
      this.error =
        'This approval route is no longer available. Choose another in Approvals.';
  }

  /**
   * `?add_server=1` opens the Add MCP server dialog: the Overview's
   * "Connect a tool" step and the onboarding wizard land here. The flag is
   * consumed so a reload or Back does not open the dialog again.
   */
  private _openAddServerDeepLink(): void {
    const url = new URL(window.location.href);
    if (!url.searchParams.has('add_server')) return;
    url.searchParams.delete('add_server');
    window.history.replaceState(window.history.state, '', url);
    this._openMcpServerForm();
  }

  /** Consume workflow links when the router reuses this mounted view. */
  onAfterEnter(): void {
    this.routeTools();
  }

  private _renderWorkflowDialog(): TemplateResult {
    return html`<approval-workflow-dialog
      ?open=${this.showPolicyDialog && this.can('manage_approval_routes')}
      .viewer=${approvalIntentViewer(this.currentUser, this.features.rbac)}
      .policy=${this.editingPolicy}
      .existingPolicies=${this.approvalPolicies}
      .features=${this.features}
      @close=${this._closePolicyDialog}
      @saved=${this._handlePolicySaved}
    ></approval-workflow-dialog>`;
  }

  private _renderWorkflows() {
    if (!this.can('manage_approval_routes'))
      return html`<section aria-label="Approval routes" class="workflows-list">
        <p>Editing requires permission to manage approval routes.</p>
        ${this.approvalPolicies.map((policy) => html`<div class="workflow-row">${approvalRouteLabel(policy.name)} ${policy.timeout_decision === 'approve' ? ' · Approves on timeout' : ''}</div>`)}
      </section>`;
    return html` <section aria-label="Approval routes" class="workflows-list">
      <sl-button data-workflow-new @click=${() => this._openPolicyDialog(null)}
        >New route</sl-button
      >
      ${this.approvalPolicies.map(
        (policy) =>
          html` <div class="workflow-row">
            <sl-button
              variant="text"
              data-workflow-edit=${policy.id}
              @click=${() => this._openPolicyDialog(policy)}
              >${approvalRouteLabel(policy.name)}</sl-button
            >
            ${policy.timeout_decision === 'approve' ? html`<span>Approves on timeout</span>` : nothing}
            ${
              isNewConsole()
                ? html`<sl-button
                    size="small"
                    variant="danger"
                    outline
                    data-workflow-delete=${policy.id}
                    @click=${() => this._handleDeletePolicy(policy)}
                    >Delete</sl-button
                  >`
                : html`<sl-dropdown hoist placement="bottom-end">
                    <sl-button
                      slot="trigger"
                      size="small"
                      caret
                      aria-label=${`Actions for ${approvalRouteLabel(policy.name)}`}
                      >Actions</sl-button
                    >
                    <sl-menu>
                      <sl-menu-item
                        data-workflow-delete=${policy.id}
                        @click=${() => this._handleDeletePolicy(policy)}
                        >Delete route</sl-menu-item
                      >
                    </sl-menu>
                  </sl-dropdown>`
            }
          </div>`
      )}
    </section>`;
  }

  private _renderMcpToolbar() {
    const filtered = this._getFilteredTools();
    const { servers, query } = this.filters;
    const tools = this._mcpTools();
    const total = servers.length
      ? tools.filter((tool) =>
          servers.some((id) => this._toolMatchesServer(tool, id))
        ).length
      : tools.length;
    const scope = servers.length
      ? servers.map((id) => this._serverLabel(id)).join(', ')
      : 'All servers';
    const activeFilters = [
      ...this.filters.statuses,
      ...this.filters.servers,
      ...this.filters.rules,
      ...this.filters.workflows,
    ].length;
    return html`
      <div class="toolbar-wrap">
        <list-toolbar
          .search=${this.filters.query}
          searchPlaceholder="Search tools or servers"
          toggleLabel="Tools view"
          .view=${'cards'}
          .views=${TOOLS_VIEWS}
          @search-change=${this._handleSearchChange}
          @view-change=${this._handleViewChange}
        >
          <button
            type="button"
            class="mcp-filter-toggle"
            aria-expanded=${String(this.mcpFiltersExpanded)}
            aria-controls="mcp-filter-controls"
            @click=${() => (this.mcpFiltersExpanded = !this.mcpFiltersExpanded)}
          >
            Filters${activeFilters ? ` (${activeFilters} active)` : ''}
          </button>
          <div
            id="mcp-filter-controls"
            class="mcp-filter-controls ${this.mcpFiltersExpanded ? 'expanded' : ''}"
          >
            <sl-select
              class="status-filter"
              label="Status"
              clearable
              placeholder="Any status"
              .value=${this.filters.statuses[0] || ''}
              @sl-change=${this._handleStatusFilterChange}
            >
              <sl-option value="enabled">Enabled</sl-option>
              <sl-option value="disabled">Disabled</sl-option>
              <sl-option value="unavailable">Unavailable</sl-option>
            </sl-select>
            <sl-select
              class="server-filter"
              label="Server"
              clearable
              placeholder="Any server"
              .value=${this.filters.servers[0] || ''}
              @sl-change=${this._handleServerFilterChange}
            >
              <sl-option value="preloop">Built-in</sl-option>
              ${this.visibleServers.map(
                (server) =>
                  html`<sl-option value=${server.id}>${server.name}</sl-option>`
              )}
            </sl-select>
            <sl-select
              class="rules-filter"
              label="Rules"
              clearable
              placeholder="Any rules"
              .value=${this.filters.rules[0] || ''}
              @sl-change=${this._handleRulesFilterChange}
            >
              <sl-option value="with_rules">With rules</sl-option>
              <sl-option value="no_rules">No rules</sl-option>
              <sl-option value="require_approval">Require approval</sl-option>
            </sl-select>
            <sl-select
              class="workflow-filter"
              label="Route"
              clearable
              placeholder="Any route"
              .value=${this.filters.workflows[0] || ''}
              @sl-change=${this._handleWorkflowFilterChange}
            >
              ${this.approvalPolicies.map(
                (policy) =>
                  html`<sl-option value=${policy.id}
                    >${approvalRouteLabel(policy.name)}</sl-option
                  >`
              )}
            </sl-select>
            ${this._renderSortSelect('mcp')}
          </div>

          <span slot="count"
            >${servers.length || query.trim() ? scope + ' · ' : ''}${this._resultsLabel(filtered.length, total)}</span
          >
        </list-toolbar>
        ${this._renderFilterChips(this._mcpFilterChips(), () =>
          this._clearFilters()
        )}
      </div>
    `;
  }

  private _renderMcpEditor(detail?: MCPServer) {
    const shown = detail
      ? [detail]
      : this.visibleServers.filter((row) =>
          matchesAudience(row, this.audience)
        );
    const ids = new Set(shown.map((row) => row.id));
    const tools = detail
      ? this._getServerTools(detail.id)
      : this._getFilteredTools().filter((tool) =>
          tool.source === 'mcp' && tool.source_id
            ? ids.has(tool.source_id)
            : ['visible', 'team'].includes(this.audience)
        );
    return html`
      <tools-editor-component
        @runner-changed=${() => void this.loadData()}
        .memberId=${this.currentUser?.id}
        .permissions=${this.permissions}
        .matchServerNames=${
          !detail &&
          Boolean(this.filters.query.trim()) &&
          !this.filters.statuses.length &&
          !this.filters.rules.length &&
          !this.filters.workflows.length &&
          !this.filters.servers.length
        }
        .serverDirectory=${!detail}
        .detailView=${Boolean(detail)}
        .pageSize=${
          !detail && this.mcpServers.length > SERVER_PAGE_THRESHOLD
            ? SERVER_PAGE_THRESHOLD
            : 0
        }
        ?filtered=${!detail && this._mcpFiltersActive()}
        .query=${detail ? this.detailQuery : this.filters.query}
        .sort=${this.layout.sort}
        .openSections=${this.layout.open}
        .closedSections=${this.layout.closed}
        .agents=${this.importAgents}
        @sections-change=${(e: CustomEvent<ToolSectionsState>) =>
          this._onSectionsChange('mcp', e)}
        @clear-filters=${() => this._clearFilters()}
        @detail-search=${(e: CustomEvent<string>) => (this.detailQuery = e.detail)}
        @delete-servers=${(e: CustomEvent<string[]>) =>
          this._handleDeleteMCPServers(e.detail)}
        ?inert=${this.toolsContextLoading || this.toolsSchemasLoading}
        @toggle-expand=${() => this.loadToolSchemas()}
        .mcpDefault=${this.mcpDefault}
        .serverAccess=${canWriteToolRules(this.permissions) ? this._serverAccessMessages() : {}}
        .readPresetServers=${this._presetServers()}
        @read-preset=${(event: CustomEvent<string>) => {
          const server = this.mcpServers.find((row) => row.id === event.detail);
          if (server && this._presetServers().has(server.id))
            this._chooseAccess(server, 'preset');
        }}
        @protect-executor=${(e: CustomEvent<string>) => {
          const server = this.mcpServers.find((item) => item.id === e.detail);
          if (
            server &&
            server.status === 'active' &&
            this.canConfigure(server) &&
            canReviewToolRule(this.permissions) &&
            this.can('view_tools') &&
            this.can('view_policies') &&
            this._enabledServerTools(server.id).some(isUpstreamExecutor)
          )
            this._chooseAccess(server, 'protect');
        }}
        @choose-access=${(e: CustomEvent<string>) => {
          const server = this.mcpServers.find((item) => item.id === e.detail);
          if (server) this._chooseAccess(server);
        }}
        family="mcp"
        .tools=${tools}
        .toolStats=${Object.fromEntries(this._getToolStatsMap())}
        .canManageDiscovery=${this.memberAccess?.can_manage === true && !this.toolsContextLoading && !this.refreshing}
        .mcpServers=${shown}
        .serverStatusLoading=${!isNewConsole() && this.toolsContextLoading}
        .approvalPolicies=${this.approvalPolicies}
        .features=${this.features}
        .hasDefaultAIModel=${this.hasDefaultAIModel}
        mode="global"
        @toggle-enabled=${this._handleToggleEnabled}
        @code-rules-added=${() => this.loadData()}
        @delete-rule=${this._handleDeleteRule}
        @reorder-rules=${this._handleReorderRules}
        @tool-updated=${() => this.loadData()}
        @connect-oauth=${(e: CustomEvent) => this._handleConnectOAuth(e.detail)}
        @disconnect-oauth=${(e: CustomEvent) => this._handleDisconnectOAuth(e.detail)}
        @register-oauth=${(e: CustomEvent) => this._handleRegisterOAuth(e.detail)}
        @scan-server=${(e: CustomEvent) => this._handleScanMCPServer(e.detail)}
        @suggest-rules=${(e: CustomEvent) =>
          this._openRuleSuggestions(e.detail)}
        @edit-server=${this._handleServerEdit}
        @delete-server=${(e: CustomEvent) =>
          this._handleDeleteMCPServer(e.detail)}
      ></tools-editor-component>
    `;
  }

  private readonly reconcileMembers = (
    inventory: MCPServer[],
    states: MemberStatus[]
  ): MCPServer[] | undefined => {
    if (
      inventory !== this.mcpServers ||
      !this.signInCurrent() ||
      this.toolsDenied
    )
      return;
    this._updateMemberConnections(states);
    return this.mcpServers;
  };

  private _updateMemberConnections(rows: MemberStatus[]): void {
    if (!rows.length) {
      this.mcpServers = this.mcpServers.map((server) =>
        personalServer(server)
          ? {
              ...server,
              member_connection_state: null,
              member_sign_in_error: null,
            }
          : server
      );
      this.editingMCPServer = null;
      void this.loadData();
      return;
    }
    const states = new Map(rows.map((row) => [row.server_id, row]));
    const update = (server: MCPServer): MCPServer => {
      const row = states.get(server.id);
      if (!row || !personalServer(server)) return server;
      const state = knownState(row.state) ? row.state : null;
      const error = signInError(state, row.sign_in_error);
      if (
        state === server.member_connection_state &&
        error === server.member_sign_in_error
      )
        return server;
      return {
        ...server,
        member_connection_state: state,
        member_sign_in_error: error,
      };
    };
    const updated = this.mcpServers.map(update);
    if (updated.some((row, i) => row !== this.mcpServers[i]))
      this.mcpServers = updated;
    if (this.editingMCPServer)
      this.editingMCPServer = update(this.editingMCPServer);
  }

  private personalConnections(): unknown {
    if (this.mcpSetupOpen) return nothing;
    const target = new URLSearchParams(location.search).get('connect');
    if (target && this.hasLoadedTools && !this.toolsContextLoading) {
      // A member may be allowed to read just their own grant.
      if (
        serviceQuery(target) &&
        !this.mcpSetupInventoryReady &&
        !this.can('view_mcp_servers')
      )
        return html`<upstream-connections
          .serverId=${target}
        ></upstream-connections>`;
      if (
        !this.mcpServers.some(
          (s) =>
            s.id === target &&
            personalServer(s) &&
            knownState(s.member_connection_state)
        )
      )
        return html`<p role="status">
          This provider connection is unavailable. Check the service and your
          access.
        </p>`;
    }
    return this.mcpServers.some(personalServer)
      ? html`<upstream-connections
          .inventory=${this.mcpServers}
          .reconcileMembers=${this.reconcileMembers}
        ></upstream-connections>`
      : nothing;
  }

  private _renderMcpTab() {
    return html`
      ${this.assignments.length ? html`<strong>${this.fullCatalogue ? 'Full account catalogue' : 'What you can call'}</strong>` : nothing}
      <p class="tab-intro">
        Served through Preloop's MCP firewall: the Preloop server and any MCP
        server you add.
      </p>
      ${this.personalConnections()} ${this._renderSummaryStrip()}
      <server-audience
        .audience=${this.audience}
        @audience-change=${(e: CustomEvent<Audience>) => (this.audience = e.detail)}
        @servers-changed=${() => void this.loadData()}
      ></server-audience>
      ${this._renderMcpToolbar()} ${this._renderMcpEditor()}
    `;
  }

  private _getNativeStats() {
    const all = this._nativeTools();
    const blocked = all.filter((tool) => !tool.is_enabled);
    const withRules = all.filter((tool) => this._toolHasRules(tool));
    return {
      total: all.length,
      allowed: all.length - blocked.length,
      blocked: blocked.length,
      withRules: withRules.length,
    };
  }

  /**
   * The Native tab had no summary strip while MCP did, so the same page ran
   * two toolbar patterns and never stated the account default in the list
   * itself (B-T2).
   */
  private _renderNativeSummaryStrip() {
    const stats = this._getNativeStats();
    const rule = this.nativeFilters.rules[0] || '';
    const noFilters =
      this.nativeFilters.agents.length === 0 &&
      this.nativeFilters.rules.length === 0 &&
      !this.nativeFilters.query;
    return html`
      <div class="summary-strip native-summary-strip">
        ${this._renderStripCount(stats.total, this._toolNoun(stats.total), {
          active: noFilters,
          onClick: () => this._clearNativeFilters(),
        })}
        <span class="strip-sep" aria-hidden="true">·</span>
        ${this._renderStripCount(stats.allowed, 'allowed', {
          active: rule === 'allowed',
          onClick: () => this._toggleSingleNativeFilter('allowed'),
        })}
        <span class="strip-sep" aria-hidden="true">·</span>
        ${this._renderStripCount(stats.blocked, 'blocked', {
          active: rule === 'blocked',
          onClick: () => this._toggleSingleNativeFilter('blocked'),
        })}
        <span class="strip-sep" aria-hidden="true">·</span>
        ${this._renderStripCount(stats.withRules, 'with rules', {
          active: rule === 'with_rules',
          onClick: () => this._toggleSingleNativeFilter('with_rules'),
        })}
        ${
          this.governanceDefaults
            ? html`<span class="strip-sep" aria-hidden="true">·</span>
                <span class="strip-note"
                  >${
                    this._nativeAsksByDefault() === true
                      ? 'asks a human by default'
                      : 'runs without asking by default'
                  }</span
                >`
            : ''
        }
      </div>
    `;
  }

  private _renderNativeToolbar() {
    const filtered = this._getFilteredNativeTools();
    const total = this._nativeTools().length;
    return html`
      <div class="toolbar-wrap native-toolbar">
        <list-toolbar
          .search=${this.nativeFilters.query}
          searchPlaceholder="Search native tools"
          toggleLabel="Native tools view"
          .view=${'cards'}
          .views=${TOOLS_VIEWS}
          @search-change=${this._handleNativeSearchChange}
          @view-change=${this._handleViewChange}
        >
          <sl-select
            class="agent-filter"
            label="Agent"
            clearable
            placeholder="Any agent"
            .value=${this.nativeFilters.agents[0] || ''}
            @sl-change=${this._handleNativeAgentFilterChange}
          >
            ${NATIVE_ADAPTERS.map(
              (adapter) =>
                html`<sl-option value=${adapter.value}
                  >${adapter.label}</sl-option
                >`
            )}
          </sl-select>
          <sl-select
            class="native-rules-filter"
            label="Rules"
            clearable
            placeholder="Any rules"
            .value=${this.nativeFilters.rules[0] || ''}
            @sl-change=${this._handleNativeRulesFilterChange}
          >
            <sl-option value="with_rules">With rules</sl-option>
            <sl-option value="no_rules">No rules</sl-option>
            <sl-option value="require_approval">Require approval</sl-option>
            <sl-option value="allowed">Allowed</sl-option>
            <sl-option value="blocked">Blocked</sl-option>
          </sl-select>
          ${this._renderSortSelect('native')}
          <span slot="count"
            >${this._resultsLabel(filtered.length, total)}</span
          >
        </list-toolbar>
        ${this._renderFilterChips(this._nativeFilterChips(), () =>
          this._clearNativeFilters()
        )}
      </div>
    `;
  }

  private _renderNativeEditor() {
    return html`
      <tools-editor-component
        .memberId=${this.currentUser?.id}
        .permissions=${this.permissions}
        ?filtered=${this._nativeFiltersActive()}
        .query=${this.nativeFilters.query}
        .sort=${this.nativeLayout.sort}
        .openSections=${this.nativeLayout.open}
        .closedSections=${this.nativeLayout.closed}
        .toolStats=${Object.fromEntries(this._getToolStatsMap())}
        @sections-change=${(e: CustomEvent<ToolSectionsState>) =>
          this._onSectionsChange('native', e)}
        @clear-filters=${() => this._clearNativeFilters()}
        ?inert=${this.toolsContextLoading || this.toolsSchemasLoading}
        @toggle-expand=${() => this.loadToolSchemas()}
        family="native"
        .tools=${this._getFilteredNativeTools()}
        .accountAsksByDefault=${this._nativeAsksByDefault()}
        .approvalPolicies=${this.approvalPolicies}
        .features=${this.features}
        mode="global"
        @toggle-enabled=${this._handleToggleEnabled}
        @code-rules-added=${() => this.loadData()}
        @delete-rule=${this._handleDeleteRule}
        @reorder-rules=${this._handleReorderRules}
        @tool-updated=${() => this.loadData()}
      ></tools-editor-component>
    `;
  }

  private async _openShellPreset() {
    this.shellPresetBusy = true;
    try {
      const response = await fetchWithAuth(destructiveShellPresetPath);
      if (!response.ok) throw new Error('Could not load the shell preset.');
      this.shellPreset = await response.json();
      this.shellPresetWorkflow = '';
      this.shellPresetError = '';
    } catch (error) {
      showToast((error as Error).message, 'danger');
    } finally {
      this.shellPresetBusy = false;
    }
  }

  private async _installShellPreset() {
    if (!this.shellPresetWorkflow || this.shellPresetBusy) return;
    this.shellPresetBusy = true;
    this.shellPresetError = '';
    try {
      const response = await fetchWithAuth(destructiveShellPresetPath, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          approval_workflow_id: this.shellPresetWorkflow,
        }),
      });
      if (!response.ok) {
        const error = await response.json().catch(() => null);
        throw new Error(
          typeof error?.detail === 'string'
            ? error.detail
            : 'Could not add the shell rules.'
        );
      }
      const result = await response.json();
      this.shellPreset = null;
      showToast(
        result.updated
          ? `Updated ${result.updated} shell rules. Added ${result.created}.`
          : result.created
            ? `Added ${result.created} shell rules.`
            : 'Shell rules are already installed.',
        'success'
      );
      await this.loadData();
    } catch (error) {
      this.shellPresetError = (error as Error).message;
    } finally {
      this.shellPresetBusy = false;
    }
  }

  private _renderShellPreset() {
    const preset = this.shellPreset;
    if (!preset) return nothing;
    return html`
      <sl-dialog
        open
        class="shell-preset-dialog"
        label=${preset.name}
        @sl-after-hide=${(event: Event) => {
          if (event.target === event.currentTarget) this.shellPreset = null;
        }}
      >
        <p>${preset.description}</p>
        <sl-select
          label="Approval route"
          placeholder="Choose a route"
          .value=${this.shellPresetWorkflow}
          @sl-change=${(event: Event) => {
            this.shellPresetWorkflow = (
              event.target as HTMLSelectElement
            ).value;
          }}
        >
          ${this.approvalPolicies.map(
            (workflow) =>
              html`<sl-option value=${workflow.id}
                >${approvalRouteLabel(workflow.name)}</sl-option
              >`
          )}
        </sl-select>
        ${this.approvalPolicies.length ? nothing : html`<p>Create a route in Approvals first.</p>`}
        ${preset.rules.map(
          (rule) => html`
            <details>
              <summary>${rule.label}</summary>
              <p>Checked against</p>
              <ul>
                ${rule.checked_against.map(
                  (example) => html`
                    <li>
                      <code>${example.command}</code> ·
                      ${example.matches ? 'Matches' : 'Does not match'}
                    </li>
                  `
                )}
              </ul>
            </details>
          `
        )}
        ${this.shellPresetError ? html`<p role="alert">${this.shellPresetError}</p>` : nothing}
        <sl-button
          slot="footer"
          variant="primary"
          ?disabled=${!this.shellPresetWorkflow}
          ?loading=${this.shellPresetBusy}
          @click=${this._installShellPreset}
          >Add rules</sl-button
        >
      </sl-dialog>
    `;
  }

  private _renderNativeTab() {
    const nativeTools = this._nativeTools();
    return html`
      <p class="tab-intro">
        Built into the agent itself, such as Bash, Edit and Write. Governed by
        the Preloop hook that "preloop agents onboard --approvals" installs.
      </p>
      ${this.can('manage_policies') ? this._renderNativeApprovalDefaultsCard() : nothing}
      ${
        canWriteToolRules(this.permissions)
          ? html`<p>
                <sl-button
                  size="small"
                  ?loading=${this.shellPresetBusy && !this.shellPreset}
                  @click=${this._openShellPreset}
                  >Destructive shell commands need approval</sl-button
                >
              </p>
              ${this._renderShellPreset()}`
          : nothing
      }
      ${
        nativeTools.length === 0
          ? html`
              <p class="native-empty">
                No native tool calls have reached Preloop yet. Onboard an agent
                with "preloop agents onboard --approvals" and its Bash, Edit and
                Write calls will show up here.
                ${isNewConsole() ? html`<a href="/console/agents?dialog=onboard">Onboard agents</a>` : nothing}
              </p>
            `
          : html`${this._renderNativeSummaryStrip()}
            ${this._renderNativeToolbar()} ${this._renderNativeEditor()}`
      }
    `;
  }

  private readDialog() {
    return html`<code-read-settings
      @close=${() => (this.showCodeReads = false)}
    ></code-read-settings>`;
  }

  private _canCreateMcpServer(): boolean {
    return Boolean(
      this.currentUser &&
      !this.currentUser.enroll_only &&
      hasPermission(this.currentUser.permissions, 'create_mcp_servers')
    );
  }

  /** Reuse the agent inventory and only fetch clients if needed. */
  private async _checkMcpSetup(
    agents: ReturnType<typeof getAccountAgents>,
    generation: number
  ): Promise<void> {
    const page = await agents.catch(() => null);
    if (generation !== this.toolsLoadGeneration) return;
    const connected = page?.items?.some(
      (agent) =>
        agent.lifecycle_state === 'active' &&
        (agent.mcp_proxy_configured ||
          agent.control_online ||
          agent.is_active_now)
    );
    const complete =
      connected ||
      (await listConnectedMcpClients()
        .then((clients) => clients.length > 0)
        .catch(() => false));
    if (generation === this.toolsLoadGeneration)
      this.mcpSetupComplete = complete;
  }

  private _rememberGuide(expanded: boolean): void {
    this.guideExpanded = expanded;
    if (!this.currentUser?.id) return;
    try {
      localStorage.setItem(
        `preloop.tools.setupGuide.${this.currentUser.id}`,
        expanded ? 'open' : 'closed'
      );
    } catch {
      // Storage is optional.
    }
  }

  /** Consume the two independent return destinations once, even on failure. */
  private async _loadOnEntry(url: URL): Promise<void> {
    const review = readPendingReview('take');
    const oauth = new URLSearchParams(url.hash.slice(1));
    const query = url.searchParams;
    if (
      !oauth.has('setup_mcp') &&
      !(query.has('connect') && query.has('result'))
    )
      return this.loadData();

    let resume: string | null;
    let scope: string | null;
    try {
      resume = sessionStorage.getItem(MCP_SETUP_RESUME);
      scope = sessionStorage.getItem(MCP_SETUP_SCOPE);
      this._clearMcpSetupReturn();
    } catch {
      return this.loadData();
    }
    const generation = this.toolsLoadGeneration;
    const identity = getConsoleAuthIdentity();
    const locationOnEntry = location.href;
    const session = await consoleSessionReady();
    if (generation !== this.toolsLoadGeneration || !this.isConnected) return;
    if (
      identity !== getConsoleAuthIdentity() ||
      locationOnEntry !== location.href
    )
      return this.loadData();

    // A setup return belongs only to its wizard. A stale or incomplete
    // wizard marker must never fall through to the ordinary access choice.
    const wizard = resume !== null || scope !== null;
    if (wizard) {
      const savedScope = resume?.split(':').slice(2).join(':');
      if (
        resume &&
        (!session ||
          (savedScope
            ? savedScope === JSON.stringify(session.cache.scope)
            : review?.scope && pendingRuleSuggestions(review))) &&
        (scope === setupScope() || (!scope && setupScope() === '["",null]'))
      )
        this._resumeMcpSetup(url, resume, pendingRuleSuggestions(review));
    }

    // Let setup inspect the original return and leave popups observable.
    // Only the personal read can establish the current grant.
    if (
      !window.opener &&
      url.pathname === '/console/tools' &&
      !oauth.has('setup_mcp') &&
      !query.has('assign') &&
      query.getAll('connect').length === 1 &&
      serviceQuery(query.get('connect')) &&
      query.getAll('result').length === 1 &&
      ['connected', 'failed'].includes(query.get('result') ?? '')
    )
      replaceListFilters({ result: null });
    if (wizard) return this.loadData();

    const serverId = pendingRuleSuggestions(review);
    if (!session || !review?.scope || !serverId) return this.loadData();
    const mode = returnedConnectionMode(url, oauth, serverId);
    if (!mode) return this.loadData();

    // The success fragment does not identify a server. Re-read the exact
    // marked row, reviewer and inventory without joining earlier requests.
    const check = this.loadData(undefined, true);
    const load = this.toolsLoadGeneration;
    await check;
    if (
      load !== this.toolsLoadGeneration ||
      session.cache !== currentConsoleSession()?.cache ||
      readPendingReview() ||
      pendingRuleSuggestions(review) !== serverId ||
      locationOnEntry !== location.href ||
      this.mcpSetupOpen
    )
      return;

    const member = this.currentUser;
    const { effectivePerson, account, person } = session.cache.scope;
    const matches = this.mcpServers.filter((row) => row.id === serverId);
    const server = matches[0];
    if (
      !member ||
      member.id !== effectivePerson ||
      member.account_id !== account ||
      (member.person_id ?? member.id) !== person ||
      matches.length !== 1 ||
      server.account_id !== account ||
      server.auth_type !== 'oauth' ||
      (server.connection_mode ?? 'shared') !== mode ||
      !canReviewPreset(server, member)
    )
      return;
    this._chooseAccess(server, 'return');
  }

  private _resumeMcpSetup(
    url: URL,
    resume: string,
    pendingId: string | null
  ): void {
    const oauth = new URLSearchParams(url.hash.slice(1));
    if (!url.searchParams.has('setup')) {
      const [kind, savedId] = resume.split(':', 2);
      const personalId = url.searchParams.get('connect');
      const discoveryId = oauth.get('server');
      const serverId =
        kind === 'personal' &&
        serviceQuery(savedId) &&
        ((!oauth.has('setup_mcp') &&
          personalId === savedId &&
          ['connected', 'failed'].includes(
            url.searchParams.get('result') || ''
          )) ||
          (!personalId &&
            oauth.get('setup_mcp') === 'error' &&
            discoveryId === savedId))
          ? savedId
          : kind === 'discovery' &&
              !personalId &&
              ['success', 'discovery', 'error'].includes(
                oauth.get('setup_mcp') || ''
              ) &&
              (!savedId || !discoveryId || discoveryId === savedId)
            ? discoveryId || savedId || pendingId
            : null;
      if (serverId) {
        this.activeTab = 'mcp';
        this._selectMcpSetupServer(serverId);
      }
    }
  }

  private _readMcpSetupLocation(): void {
    const url = new URL(window.location.href);
    if (this.mcpSetupOpen && url.searchParams.get('setup') !== 'mcp')
      this._clearMcpSetupReturn();
    this.mcpSetupRequested = url.searchParams.get('setup') === 'mcp';
    this.mcpSetupServer = this.mcpSetupRequested
      ? url.searchParams.get('setup_service') || ''
      : '';
  }

  private _selectMcpSetupServer(serverId: string): void {
    this.mcpSetupRequested = true;
    this.mcpSetupServer = serverId;
    replaceListFilters({ setup: 'mcp', setup_service: serverId || null });
  }

  private launchingServer = false;

  private async openClassicServerForm(signal: AbortSignal): Promise<void> {
    const user = await getUserProfile();
    if (signal.aborted || !this.isConnected) return;
    this.currentUser = user;
    if (!this._canCreateMcpServer()) return;
    this.launchingServer = true;
    this._openMcpServerForm();
    signal.addEventListener(
      'abort',
      () => {
        this.launchingServer = false;
        this.isAddingMCPServer = false;
      },
      { once: true }
    );
    await focusFormTitle(this, signal, 'mcp-server-form');
  }

  private _openMcpServerForm(): void {
    if (!this._canCreateMcpServer()) return;
    if (this.mcpSetupOpen && !this.mcpSetupInventoryReady) return;
    this._rememberMcpSetupReturn('discovery');
    this.isAddingMCPServer = true;
  }

  private _rememberMcpSetupReturn(
    kind: 'personal' | 'discovery',
    serverId = ''
  ): void {
    clearRuleSuggestions();
    if (!this.mcpSetupOpen) {
      this._clearMcpSetupReturn();
      return;
    }
    try {
      const scope = currentConsoleSession()?.cache.scope;
      sessionStorage.setItem(MCP_SETUP_SCOPE, setupScope());
      const value = kind + ':' + serverId;
      sessionStorage.setItem(
        MCP_SETUP_RESUME,
        scope ? value + ':' + JSON.stringify(scope) : value
      );
    } catch {
      // The OAuth callback can still be handled by the normal Tools view.
    }
  }

  private _clearMcpSetupReturn(): void {
    try {
      sessionStorage.removeItem(MCP_SETUP_RESUME);
      sessionStorage.removeItem(MCP_SETUP_SCOPE);
    } catch {
      // Storage is optional.
    }
  }

  private async _openMcpSetup(): Promise<void> {
    if (!this.mcpSetupOpen) this._clearMcpSetupReturn();
    this.mcpSetupRequested = true;
    this._rememberGuide(true);
    replaceListFilters({ setup: 'mcp' });
    await this.updateComplete;
    const setup = this.renderRoot.querySelector<McpConnectionSetup>(
      'mcp-connection-setup'
    );
    await setup?.updateComplete;
    setup?.focusHeading();
  }

  private async _closeMcpSetup(): Promise<void> {
    this.mcpSetupRequested = false;
    this._rememberGuide(false);
    this.mcpSetupServer = '';
    if (new URLSearchParams(window.location.search).get('setup') === 'mcp') {
      replaceListFilters({ setup: null, setup_service: null });
    }
    this._clearMcpSetupReturn();
    await this.updateComplete;
    (
      this.renderRoot.querySelector<HTMLElement>('[data-setup-guide]') ??
      this.renderRoot.querySelector<HTMLElement>('[data-mcp-setup]')
    )?.focus();
  }

  private _renderMcpSetup() {
    if (this.detailId) return nothing;
    if (!this.mcpSetupOpen) {
      return this.mcpSetupComplete && this.activeTab === 'mcp'
        ? html`<sl-button
            data-setup-guide
            size="small"
            variant="text"
            @click=${this._openMcpSetup}
            >Setup guide</sl-button
          >`
        : nothing;
    }
    return html`<mcp-connection-setup
      .user=${this.currentUser}
      .assignedSlug=${this.assignments[0]?.slug ?? ''}
      .memberAccess=${this.memberAccess}
      .assignmentBlocker=${assignmentBlocker(this.memberAccess)}
      .canRegister=${this.can('manage_own_agents')}
      .servers=${this.visibleServers.filter((server) => Boolean(server.status))}
      .tools=${this._mcpTools()}
      .serverId=${this.mcpSetupServer}
      .inventoryReady=${this.mcpSetupInventoryReady}
      .setupBlocked=${this.setupBlocked}
      .loading=${this.toolsContextLoading || this.refreshing}
      @setup-close=${this._closeMcpSetup}
      @setup-select-server=${(event: CustomEvent<string>) =>
        this._selectMcpSetupServer(event.detail)}
      @setup-add-server=${this._openMcpServerForm}
      @setup-connect-server=${(event: CustomEvent<string>) =>
        this._handleConnectOAuth(event.detail)}
      @setup-edit-server=${(event: CustomEvent<string>) =>
        this._editServer(event.detail)}
      @setup-scan-server=${(event: CustomEvent<string>) =>
        this._handleScanMCPServer(event.detail)}
      @setup-refresh=${(event: CustomEvent<Promise<ToolSet[]>>) => this.loadData(event.detail)}
      @setup-sets=${(event: CustomEvent<ToolSet[]>) => {
        if (!this.refreshing && this.canManageConnections)
          this.renderRoot
            .querySelector<ToolSetsPanel>('tool-sets-panel')
            ?.refreshSets(event.detail);
      }}
      @setup-personal-action=${(event: CustomEvent<string>) =>
        this._rememberMcpSetupReturn('personal', event.detail)}
      @setup-personal-finished=${this._clearMcpSetupReturn}
      @setup-open-tool-sets=${() =>
        this.renderRoot
          .querySelector<HTMLElement>('#mcp-setup-tool-sets')
          ?.focus()}
    ></mcp-connection-setup>`;
  }

  /**
   * Counts beside the page tabs. None in either frame: Servers and Tool sets
   * carry no tab counts, and a tool count under "Servers" read as a server
   * count. The live counts stay in each page's own count line.
   *
   * @returns No counts.
   */
  private _tabCounts(): Record<string, number | string> {
    return {};
  }

  private _renderTabs() {
    const count = (value: number) =>
      html`<span class="tool-count">${this.loading ? '…' : value}</span>`;
    const placeholder = html`<div
      class="tools-placeholder"
      role="status"
      aria-label="Loading tools"
    >
      <div class="summary-placeholder"><sl-skeleton></sl-skeleton></div>
      ${Array.from({ length: 8 }, () => html`<sl-skeleton></sl-skeleton>`)}
    </div>`;
    return html`
      <sl-tab-group
        ?page-tabs=${isNewConsole()}
        @sl-tab-show=${this._handleTabShow}
      >
        <sl-tab slot="nav" panel="mcp" ?active=${this.activeTab === 'mcp'}
          >MCP tools ${count(this._mcpTools().length)}</sl-tab
        >
        <sl-tab
          slot="nav"
          panel="clients"
          ?active=${this.activeTab === 'clients'}
          >Connected clients</sl-tab
        >
        <sl-tab slot="nav" panel="native" ?active=${this.activeTab === 'native'}
          >Native tools ${count(this._nativeTools().length)}</sl-tab
        >
        <sl-tab-panel name="clients" ?active=${this.activeTab === 'clients'}>
          ${this.activeTab === 'clients' ? html`<connected-mcp-clients></connected-mcp-clients>` : nothing}
        </sl-tab-panel>
        ${
          isNewConsole() &&
          !this.loading &&
          !this.toolsDenied &&
          ['mcp', 'native'].includes(this.activeTab)
            ? html`<p class="counts-note" data-counts-note>
                ${this._mcpTools().length} MCP and built-in tools,
                ${this._nativeTools().length} native. Disabled tools are
                included here; Home counts enabled ones.
              </p>`
            : nothing
        }
        <sl-tab-panel name="mcp" ?active=${this.activeTab === 'mcp'}>
          ${this.activeTab === 'mcp' ? (this.loading ? placeholder : this._renderMcpTab()) : nothing}
        </sl-tab-panel>
        <sl-tab-panel name="native" ?active=${this.activeTab === 'native'}>
          ${this.activeTab === 'native' ? (this.loading ? placeholder : this._renderNativeTab()) : nothing}
        </sl-tab-panel>
      </sl-tab-group>
    `;
  }

  /**
   * Header actions of Agents > Connections in the new frame: one primary,
   * Connect an agent, and today's server actions kept under More.
   *
   * @returns The header actions.
   */
  private _renderConnectionsActions() {
    const select = (event: CustomEvent<{ item: { value: string } }>) => {
      switch (event.detail.item.value) {
        case 'setup':
          void this._openMcpSetup();
          break;
        case 'add':
          this._openMcpServerForm();
          break;
        case 'import':
          if (this.can('manage_policies')) this._triggerImport();
          break;
        case 'export':
          if (this.can('view_policies')) void this._exportPolicies();
          break;
      }
    };
    return html`<div slot="main-column" data-connections-actions>
      <sl-button
        size="small"
        variant="primary"
        data-connect-agent
        ?disabled=${this.setupBlocked}
        @click=${this.openSetupDialog}
        >Connect an agent</sl-button
      >
      <sl-dropdown hoist placement="bottom-end">
        <sl-button
          slot="trigger"
          size="small"
          caret
          ?loading=${this.isExporting}
          >More</sl-button
        >
        <sl-menu @sl-select=${select}>
          <sl-menu-item value="setup">Set up MCP</sl-menu-item>
          ${
            this._canCreateMcpServer()
              ? html`<sl-menu-item value="add">Add MCP server</sl-menu-item>`
              : nothing
          }
          ${
            this.can('manage_policies')
              ? html`<sl-menu-item value="import"
                  >Import configuration</sl-menu-item
                >`
              : nothing
          }
          ${
            this.can('view_policies')
              ? html`<sl-menu-item value="export"
                  >Export configuration</sl-menu-item
                >`
              : nothing
          }
        </sl-menu>
      </sl-dropdown>
    </div>`;
  }

  /** Whether this is the new frame's Native tools page (not a detail). */
  private get nativePage(): boolean {
    return isNewConsole() && !this.detailId && this.activeTab === 'native';
  }

  /** Move to the account default, the page's one primary action. */
  private async _changeNativeDefault(): Promise<void> {
    await this.updateComplete;
    const strip = this.renderRoot.querySelector<HTMLElement>(
      '#native-approvals-defaults-card'
    );
    strip?.scrollIntoView?.({ block: 'center' });
    this.renderRoot
      .querySelector<HTMLElement>('#native-approvals-default-switch')
      ?.focus();
  }

  /**
   * Native tools in the new frame: the Servers and Tool sets header, one
   * primary (Change default) and the page actions under More.
   */
  private _renderNativeHeader() {
    document.title = pageTitle('Native tools');
    const user = this.currentUser;
    const canImport = Boolean(
      user && hasPermission(user.permissions, 'manage_tools')
    );
    return html`<tools-page-header
      heading=${new URLSearchParams(location.search).get('editor') === 'advanced' ? 'Usage and tool settings' : 'Native tools'}
      state="See which native calls ask for approval."
      active="Native tools"
    >
      <sl-dropdown slot="actions" placement="bottom-end" hoist>
        <sl-button slot="trigger" size="small" caret>More</sl-button>
        <sl-menu
          @sl-select=${(event: CustomEvent) => {
            const action = event.detail.item.value;
            if (action === 'agent') this.showSetupDialog = true;
            if (action === 'setup') Router.go('/console/tools?setup=mcp');
            if (action === 'import') this._triggerImport();
            if (action === 'export') void this._exportPolicies();
          }}
        >
          <sl-menu-item value="agent">Connect an agent</sl-menu-item>
          <sl-menu-item value="setup">Connection setup</sl-menu-item>
          ${canImport ? html`<sl-menu-item value="import">Import configuration</sl-menu-item>` : nothing}
          <sl-menu-item value="export" ?disabled=${this.isExporting}
            >Export configuration</sl-menu-item
          >
        </sl-menu>
      </sl-dropdown>
      ${
        user && hasPermission(user.permissions, 'manage_policies')
          ? html`<sl-button
              slot="actions"
              data-primary
              size="small"
              variant="primary"
              ?disabled=${!this.governanceDefaults}
              @click=${() => void this._changeNativeDefault()}
              >Change default</sl-button
            >`
          : nothing
      }
    </tools-page-header>`;
  }

  render() {
    const url = new URL(
      this.directorySession ? this.directoryAddress : location.href
    );
    const panel =
      url.searchParams.has('connect') && !url.searchParams.has('setup')
        ? 'mcp'
        : consolePanel(url.pathname, url.searchParams);
    const sets = panel === 'tool-sets';
    if (this.resolving) return html`<sl-skeleton effect="none"></sl-skeleton>`;
    if (this.disposed)
      return html`<p role="alert">
        Access changed. Return to <a href="/console">Home</a> to refresh your
        access.
      </p>`;
    if (this.directorySession && panel === 'clients') {
      const session = this.directorySession;
      const can = (permission: string): boolean =>
        this.policyScopeCurrent(session) &&
        hasPermission(session.permissions, permission);
      return html`<connections-view
          .session=${this.directorySession}
          .address=${this.directoryAddress}
        >
          <sl-dropdown slot="more" placement="bottom-end" hoist>
            <sl-button slot="trigger" size="small" caret>More</sl-button>
            <sl-menu
              @sl-select=${(event: CustomEvent) => {
                const action = event.detail.item.value;
                if (action === 'setup') Router.go('/console/tools?setup=mcp');
                if (action === 'connect')
                  Router.go('/console/tools?dialog=connect');
                if (action === 'import' && can('manage_policies'))
                  this._triggerImport();
                if (action === 'export' && can('view_policies'))
                  void this._exportPolicies();
              }}
            >
              <sl-menu-item value="setup">Connection setup</sl-menu-item>
              ${hasPermission(this.directorySession.permissions, 'create_mcp_servers') ? html`<sl-menu-item value="connect">Connect a server</sl-menu-item>` : nothing}
              ${can('manage_policies') ? html`<sl-menu-item value="import">Import</sl-menu-item>` : nothing}
              ${can('view_policies') ? html`<sl-menu-item value="export" ?disabled=${this.isExporting}>Export</sl-menu-item>` : nothing}
            </sl-menu>
          </sl-dropdown>
        </connections-view>
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
    }
    if (this.directorySession) {
      if (toolsSetup(url.searchParams, url.pathname) === 'mcp')
        return html`<connection-setup-page
            .session=${this.directorySession}
            .address=${this.directoryAddress}
          ></connection-setup-page>
          ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
      if ((!panel || panel === 'mcp') && builtinTools(url.searchParams))
        return html`<builtin-tools
            .session=${this.directorySession}
            .address=${this.directoryAddress}
          ></builtin-tools>
          ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
      if (panel === 'native' || panel === 'workflows')
        return html`<rule-directory
            .session=${this.directorySession}
            .address=${this.directoryAddress}
            .kind=${panel}
            .exporting=${this.isExporting}
            @tools-action=${(event: CustomEvent<string>) => {
              if (event.detail === 'import') this._triggerImport();
              if (event.detail === 'export') void this._exportPolicies();
            }}
          ></rule-directory>
          ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
    }
    if (this.directorySession)
      return html` ${
        sets
          ? html`<tool-sets-panel
              .session=${this.directorySession}
              .address=${this.directoryAddress}
            ></tool-sets-panel>`
          : html`<server-inventory
              .address=${this.directoryAddress}
              .session=${this.directorySession}
              @tools-action=${(e: CustomEvent<string>) => {
                if (e.detail === 'agent') void this.connectAgent();
                else if (e.detail === 'code-reads') this.showCodeReads = true;
                else if (e.detail === 'import') this._triggerImport();
                else void this._exportPolicies();
              }}
              @toggle-enabled=${async (e: CustomEvent) => {
                const session = this.directorySession;
                if (!this.canChangeTool(session)) return;
                const verb = e.detail.isEnabled ? 'Enable' : 'Disable';
                if (
                  (await confirmDialog({
                    title: verb + ' ' + e.detail.tool.name + '?',
                    message: e.detail.isEnabled
                      ? 'Calls can resume subject to existing rules.'
                      : 'Calls to this tool will stop.',
                    confirmLabel: verb,
                    variant: e.detail.isEnabled ? 'primary' : 'danger',
                  })) &&
                  this.canChangeTool(session)
                )
                  await this._handleToggleEnabled(e);
                await this.loadData();
              }}
              @delete-rule=${(e: CustomEvent) => {
                if (this.canChangeTool(this.directorySession))
                  void this._handleDeleteRule(e);
              }}
              @reorder-rules=${async (e: CustomEvent) => {
                if (!this.canChangeTool(this.directorySession)) {
                  e.detail.reject(new Error('You cannot change rules here.'));
                  return;
                }
                await this._handleReorderRules(e);
                await this.loadData();
              }}
              @tool-updated=${() => this.loadData()}
            >
              ${this.connectionRead ? html`<p slot="connection-status" role="status">Checking your tool sets…</p>` : nothing}
              ${
                this.connectionError
                  ? html`<p slot="connection-status" role="alert">
                      ${this.connectionError}
                      <sl-button size="small" @click=${this.connectAgent}
                        >Retry</sl-button
                      >
                    </p>`
                  : nothing
              }
            </server-inventory>`
      }
      ${!sets && this.showCodeReads && hasPermission(this.directorySession.permissions, 'manage_tools') ? this.readDialog() : nothing}
      ${
        this.connectionAccess
          ? html`<mcp-setup-dialog
              open
              .clientSession=${this.directorySession}
              .clientAccess=${this.connectionAccess}
              .servers=${this.connectionServers}
              @member-connections-changed=${() => {
                this.renderRoot
                  .querySelector<ServerInventory>('server-inventory')
                  ?.refresh();
                void this.connectAgent();
              }}
              .inheritedSlug=${this.connectionAccess.assignments[0]?.slug ?? ''}
              .assignedSets=${this.connectionAccess.assignments.map((set) => set.name)}
              @close=${this.closeConnection}
            ></mcp-setup-dialog>`
          : nothing
      }
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
    const retry = this.setupError
      ? html`<p role="alert">
          ${this.setupError}
          <sl-button
            size="small"
            ?loading=${this.loading || this.refreshing}
            @click=${() => this.loadData()}
            >${this.activeTab === 'workflows' ? 'Refresh routes' : 'Refresh tools'}</sl-button
          >
        </p>`
      : nothing;
    if (this.toolsDenied || (this.setupError && !this.hasLoadedTools))
      return html`<view-header
          headerText=${this.activeTab === 'workflows' ? 'Approval routes' : 'Tools'}
          width="extra-wide"
        ></view-header>
        <div class="column-layout extra-wide">
          <div class="main-column">${retry}</div>
        </div>`;
    if (this.activeTab === 'workflows')
      return html`<view-header
          headerText="Approval routes"
          width="wide"
          description="Choose who decides each request, where to notify them and what happens if nobody answers."
        >
          <a slot="top" href="/console/approvals">Approval requests</a>
        </view-header>
        <div class="column-layout wide">
          <div class="main-column">
            ${retry}
            ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
            ${this.loading ? html`<sl-spinner></sl-spinner>` : this._renderWorkflows()}
          </div>
        </div>
        ${this._renderWorkflowDialog()}`;
    const detail = this.detailId
      ? this.visibleServers.find((s) => s.id === this.detailId)
      : undefined;
    // Agents > Connections mounts this view on its clients tab.
    const connections =
      isNewConsole() && !this.detailId && this.activeTab === 'clients';
    const native = this.nativePage;
    const bulk =
      isNewConsole() &&
      this.activeTab === 'mcp' &&
      new URLSearchParams(location.search).get('editor') === 'advanced';
    return html`
      ${native ? this._renderNativeHeader() : nothing}
      ${this.showCodeReads && this.can('manage_tools') ? this.readDialog() : nothing}
      <view-header
        style=${native ? 'display:none' : ''}
        headerText=${this.detailId ? detail?.name || 'MCP server' : bulk ? 'Bulk actions and usage' : 'Tools'}
        description=${this.detailId || isNewConsole() ? '' : 'Tools your agents can call and the rules that govern them.'}
        width="extra-wide"
        .tabCounts=${this._tabCounts()}
        .crumbs=${this.detailId ? [{ label: 'Tools', href: serverLocation() }] : bulk ? [{ label: 'Tools', href: '/console/tools' }] : []}
      >
        ${
          connections
            ? html`<p slot="description" class="moved-pointers">
                See how apps reach the gateway and whose provider sign-in they
                use.
              </p>`
            : nothing
        }
        ${
          // The two tabs that moved out of Tools keep a pointer here.
          isNewConsole() && !this.detailId && !connections
            ? html`<p slot="description" class="moved-pointers">
                Tools your agents can call and the rules that govern them.
                Clients connect under
                <a href="/console/agents/connections">Connections</a>; approvals
                run through
                <a href="/console/inbox/approval-routes">Approval routes</a>.
              </p>`
            : nothing
        }
        ${
          this.detailId
            ? html`<a slot="top" class="back-to-tools" href=${serverLocation()}>
                <sl-icon name="arrow-left" aria-hidden="true"></sl-icon> All
                tools
              </a>`
            : nothing
        }
        ${!isNewConsole() && !this.detailId && this.can('view_approvals') ? html`<a slot="main-column" href="/console/inbox/approval-routes">Approval routes</a>` : nothing}
        ${connections ? this._renderConnectionsActions() : nothing}
        <div
          slot="main-column"
          ?hidden=${Boolean(this.detailId) || connections}
        >
          ${this.can('manage_tools') ? html`<sl-button size="small" data-code-reads @click=${() => (this.showCodeReads = true)}>Code Mode reads</sl-button>` : nothing}
          <sl-button
            data-mcp-setup
            size="small"
            variant="primary"
            @click=${() => this._openMcpSetup()}
            >Set up MCP</sl-button
          >

          ${
            this._canCreateMcpServer()
              ? html`<sl-button size="small" @click=${this._openMcpServerForm}>
                  <sl-icon slot="prefix" name="plus-lg"></sl-icon>
                  Add MCP server
                </sl-button>`
              : nothing
          }

          <sl-button
            size="small"
            data-connect-agent
            ?disabled=${this.setupBlocked}
            @click=${this.openSetupDialog}
          >
            Connect an agent
          </sl-button>

          ${this.can('view_tools') && this.can('manage_tools') ? html`<connection-note></connection-note>` : nothing}
          ${
            this.can('manage_policies')
              ? html`<sl-tooltip
                  content="Apply a configuration YAML file (no preview; Rules shows a diff first)"
                >
                  <sl-button size="small" @click=${this._triggerImport}>
                    <sl-icon slot="prefix" name="upload"></sl-icon>
                    Import
                  </sl-button>
                </sl-tooltip>`
              : nothing
          }
          ${
            this.can('view_policies')
              ? html`<sl-tooltip
                  content="Export full tool configuration as YAML"
                >
                  <sl-button
                    size="small"
                    ?loading=${this.isExporting}
                    @click=${this._exportPolicies}
                  >
                    <sl-icon slot="prefix" name="download"></sl-icon>
                    Export
                  </sl-button>
                </sl-tooltip>`
              : nothing
          }
        </div>
      </view-header>

      <div class="column-layout extra-wide">
        <div
          class="main-column"
          @member-connections-changed=${(event: CustomEvent) => this._updateMemberConnections(event.detail)}
        >
          ${
            this.isAddingMCPServer && this._canCreateMcpServer()
              ? html`<mcp-server-form
                  .canManageDiscovery=${this.memberAccess?.can_manage === true}
                  .focusTitle=${this.launchingServer}
                  .existingServers=${this.mcpServers.map((server) => ({
                    ...server,
                    tool_count: this._getServerTools(server.id).length,
                  }))}
                  @server-added=${this._handleServerAdded}
                  @server-updated=${this._handleServerUpdated}
                  @close-modal=${this._closeServerForm}
                ></mcp-server-form>`
              : ''
          }
          ${
            this.editingMCPServer &&
            this.canConfigure(this.editingMCPServer) &&
            canManageServer(
              this.permissions,
              this.currentUser?.id,
              this.editingMCPServer,
              'edit_mcp_servers'
            )
              ? this.editingMCPServer.transport === 'runner'
                ? runnerEditor(
                    this.editingMCPServer,
                    this.can('manage_mcp_servers'),
                    () => {
                      this.editingMCPServer = null;
                    },
                    () => {
                      this.editingMCPServer = null;
                      void this.loadData();
                    }
                  )
                : html`<mcp-server-form
                    .canManageDiscovery=${this.memberAccess?.can_manage === true}
                    .server=${this.editingMCPServer}
                    .useApiKey=${this.editingWithKey}
                    @server-updated=${this._handleServerUpdated}
                    @close-modal=${this._closeServerForm}
                  ></mcp-server-form>`
              : ''
          }
          ${
            this.oauthAlert === 'success' || this.oauthAlert === 'discovery'
              ? html`<sl-alert
                  variant="success"
                  open
                  closable
                  @sl-after-hide=${() => (this.oauthAlert = null)}
                >
                  <sl-icon slot="icon" name="check2-circle"></sl-icon>
                  <strong
                    >${this.oauthAlert === 'discovery' ? 'Discovery connection saved.' : 'Server connected.'}</strong
                  >
                </sl-alert>`
              : ''
          }
          ${
            this.starterNotice
              ? html`<sl-alert
                  variant="success"
                  open
                  closable
                  data-testid="starter-notice"
                  @sl-after-hide=${() => (this.starterNotice = null)}
                >
                  <sl-icon slot="icon" name="check2-circle"></sl-icon>
                  <strong>${this.starterNotice.counts}</strong>
                  ${
                    this.starterNotice.summaries.length
                      ? html`<ul>
                          ${this.starterNotice.summaries.map((s) => html`<li>${s}</li>`)}
                        </ul>`
                      : nothing
                  }
                  ${
                    this.starterNotice.server
                      ? html`<div>
                          <a
                            href=${consoleHref(`/console/policies?server=${encodeURIComponent(this.starterNotice.server.id)}`)}
                            >View rules for ${this.starterNotice.server.name}</a
                          >
                        </div>`
                      : nothing
                  }
                </sl-alert>`
              : ''
          }
          ${
            this.oauthAlert === 'error'
              ? html`<sl-alert
                  variant="danger"
                  open
                  closable
                  @sl-after-hide=${() => (this.oauthAlert = null)}
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  <strong>Sign-in failed.</strong> ${this.oauthFailure}
                  ${
                    this.oauthRecovery && this.recoverableServer
                      ? html`
                          <sl-button
                            size="small"
                            @click=${() => this._editServer(this.oauthRecovery!.id)}
                          >
                            Edit connection
                          </sl-button>
                          ${
                            this.oauthRecovery.apiKey
                              ? html`<sl-button
                                  size="small"
                                  variant="primary"
                                  @click=${() => this._editServer(this.oauthRecovery!.id, true)}
                                >
                                  Change server to an API key
                                </sl-button>`
                              : nothing
                          }
                        `
                      : nothing
                  }
                </sl-alert>`
              : ''
          }
          ${
            this.error
              ? html`<sl-alert
                  variant="danger"
                  open
                  closable
                  @sl-after-hide=${() => (this.error = null)}
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  <strong>Error:</strong> ${this.error}
                </sl-alert>`
              : ''
          }
          ${retry}
          ${
            this._canCreateMcpServer() && !this.detailId && !connections
              ? html`<details>
                  <summary>Use a local MCP server</summary>
                  ${runnerSetup}
                </details>`
              : nothing
          }
          ${
            this.selectedToolSet?.enabled === false
              ? html`<p role="status">
                  This tool set is disabled. Choose an enabled set or All tools
                  to connect an agent.
                </p>`
              : nothing
          }
          ${
            this.selectionLost && !this.setupError
              ? html`<p role="alert">
                  The selected tool set is no longer available for setup.
                  <sl-button
                    size="small"
                    ?loading=${this.refreshing}
                    @click=${this.reviewToolSet}
                    >${this.memberAccess ? 'Continue without a direct tool set' : 'Refresh tool set access'}</sl-button
                  >
                </p>`
              : nothing
          }
          ${this._renderMcpSetup()}
          ${
            !this.detailId && this.assignments.length
              ? html` <section aria-label="Your tool sets">
                  <strong>Your tool sets</strong>
                  ${this.assignments.map((a) => html`<div>${a.name} · ${a.source === 'team' ? 'Team ' + a.label : 'Direct assignment'}${a.enabled ? '' : ' · Disabled'}</div>`)}
                  <p>
                    Only tools in every assigned set are available. Account
                    rules and upstream permissions still apply.
                  </p>
                  ${
                    this.can('view_tools')
                      ? html`<sl-button
                          size="small"
                          data-catalogue
                          aria-pressed=${this.fullCatalogue}
                          @click=${() => {
                            this.fullCatalogue = !this.fullCatalogue;
                            this._clearFilters();
                          }}
                          >${this.fullCatalogue ? 'Show what you can call' : 'View full account catalogue'}</sl-button
                        >`
                      : nothing
                  }
                </section>`
              : nothing
          }
          ${
            !this.detailId &&
            this.memberAccess?.can_manage &&
            (!isNewConsole() ||
              sets ||
              new URLSearchParams(location.search).get('setup') === 'access')
              ? html`<div
                  id="mcp-setup-tool-sets"
                  tabindex="-1"
                  aria-label="Tool sets"
                >
                  ${keyed(
                    this.panelRevision,
                    html`<tool-sets-panel
                      .tools=${this.tools}
                      .servers=${this.mcpServers}
                      .setupBlocked=${this.setupBlocked}
                      @tool-set-unavailable=${() => {
                        this.selectionLost = true;
                      }}
                      @tool-set-changed=${(e: CustomEvent<ToolSet | null>) => {
                        if (!(e.currentTarget as HTMLElement).isConnected)
                          return;
                        this.showSetupDialog = false;
                        this.selectionLost = false;
                        this.selectedToolSet = e.detail;
                      }}
                    ></tool-sets-panel>`
                  )}
                </div>`
              : nothing
          }
          ${
            // Connections lists clients, not tools: no tool refresh line.
            connections || (native && !this.refreshing)
              ? nothing
              : html`<div
                  role="status"
                  aria-live="polite"
                  aria-atomic="true"
                  style="height: 1.5rem; min-height: 1.5rem; flex: 0 0 1.5rem; display: flex; align-items: center; gap: 0.5rem;"
                >
                  ${this.refreshing ? html`<sl-spinner></sl-spinner> Refreshing tools…` : nothing}
                </div>`
          }
          ${
            this.loading && this.detailId
              ? html`<div class="loading-indicator">
                  <sl-spinner></sl-spinner>
                </div>`
              : this.detailId
                ? detail
                  ? this._renderMcpEditor(detail)
                  : html`<p role="status">
                      This server is unavailable. Return to All tools to see the
                      servers you can access.
                    </p>`
                : native
                  ? this.loading
                    ? html`<div
                        class="tools-placeholder"
                        role="status"
                        aria-label="Loading tools"
                      >
                        ${Array.from({ length: 8 }, () => html`<sl-skeleton></sl-skeleton>`)}
                      </div>`
                    : this._renderNativeTab()
                  : (sets && isNewConsole()) ||
                      (this.selectedToolSet && this.activeTab !== 'clients')
                    ? nothing
                    : this._renderTabs()
          }
          <mcp-setup-dialog
            .servers=${this.clientServers()}
            @member-connections-changed=${(event: CustomEvent) => this._updateMemberConnections(event.detail)}
            .setupBlocker=${this.clientBlocker}
            .selectedSet=${this.setupBlocked ? null : this.selectedToolSet}
            .setSlug=${this.setupBlocked ? '' : (this.selectedToolSet?.slug ?? '')}
            .setId=${this.setupBlocked ? '' : (this.selectedToolSet?.id ?? '')}
            .setName=${this.selectedToolSet?.name ?? ''}
            .inheritedSlug=${this.assignments[0]?.slug ?? ''}
            .assignedSets=${this.assignments.map((a) => a.name)}
            ?open=${this.showSetupDialog}
            @close=${() => (this.showSetupDialog = false)}
            @sl-hide=${this.restoreSetupFocus}
          ></mcp-setup-dialog>
        </div>
        <div class="side-column"></div>
      </div>

      ${this._renderWorkflowDialog()} ${this._renderAccessChoice()}
      ${this._renderBulkRule()}
      <sl-dialog
        label=${`Write rules for ${this.suggestRulesFor?.server.name || 'multiple tools'}`}
        data-testid="suggest-rules-dialog"
        ?open=${this.suggestRulesFor !== null}
        @sl-request-close=${(e: CustomEvent) => {
          if (e.target !== e.currentTarget) return;
          if (this.accessSaving) e.preventDefault();
          else this._closeRuleSuggestions();
        }}
      >
        ${
          this.suggestRulesFor
            ? html`${this._renderCodeGuidance(this.suggestRulesFor.server.id)}
                ${this.accessError ? html`<p role="alert">${this.accessError}</p>` : nothing}
                ${this._renderReadPreset(this.suggestRulesFor.server)}
                <server-rule-suggestions
                  ?inert=${this.accessSaving || this.checkingPreset}
                  .editorSession=${this.review}
                  .authoring=${this.suggestRulesFor.authoring}
                  server-id=${this.suggestRulesFor.server.id}
                  server-name=${this.suggestRulesFor.server.name}
                  wait-seconds=${this.suggestRulesFor.waitSeconds}
                  @suggestions-done=${(e: CustomEvent) =>
                    this._closeRuleSuggestions(e.detail.results)}
                  @suggestions-loaded=${(e: CustomEvent) => {
                    if (!e.detail.offered) {
                      this._closeRuleSuggestions();
                      showToast(
                        e.detail.hasTools
                          ? e.detail.message ||
                              'No suggested rules for this server.'
                          : 'This server has not listed any tools yet. Scan it first.',
                        'primary'
                      );
                    }
                  }}
                  ><sl-button
                    slot="pick-tools"
                    size="small"
                    @click=${() => this.suggestRulesFor && this._openBulkRule(this.suggestRulesFor.server)}
                    >Choose tools manually</sl-button
                  ></server-rule-suggestions
                >`
            : nothing
        }
      </sl-dialog>
    `;
  }
}
