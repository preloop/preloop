import { getConsoleAuthIdentity } from '../utils/console-auth-identity';
import { agentSetupHelp } from './agent-setup-help';
import { currentConsoleSession } from '../console-session';
import { consoleHref } from '../console-route-aliases';
import {
  toolSetRequest,
  type Caller,
  type ToolSet,
} from '../services/tool-sets';
import { scopeDecisions } from '../services/grant-access';
import { type McpMode, mcpModeSelector, mcpEndpoint } from './mcp-discovery';
import { ToolSetsPanel } from './tool-sets-panel';
import './upstream-connections';
import { REST_API_PREFIX } from '../api-path';
import { gatewayExample, setupUrl } from '../utils/agent-setup';
import { cliInstallCommand } from '../utils/cli-install';
import type { Edition } from '../api';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import type { TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import type SlButton from '@shoelace-style/shoelace/dist/components/button/button.js';
import type SlSelect from '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import {
  ApiError,
  fetchWithAuth,
  getAIModels,
  getToolsSummary,
  getMCPServers,
  type ToolSummary,
  getAccountDetails,
  getAccountAgents,
  createFlow,
  createManagedAgent,
  createManagedAgentCredential,
  getManagedAgentCredentialFirstUse,
  revokeManagedAgentCredential,
  replaceManagedAgentModelBindings,
  updateManagedAgent,
  removeAccountAgent,
  getUserProfile,
  hasConsoleIdentity,
  invalidateUserProfileCache,
  onApiCachesInvalidated,
  type UserProfile,
  hasPermission,
} from '../api';
import { Router } from '../router';
import type { ManagedAgentModelBindingSyncItem } from '../api';
import type { AIModel, ManagedAgentSummary } from '../types';
import type { GuideIntent } from '../utils/guide-steps';
import './preloop-flow-form';
import './preloop-agent-deployer';
import consoleStyles from '../styles/console-styles.css?inline';
import { deployWizardStyles } from '../styles/deploy-wizard';

type AgentUsage = 'mcp' | 'models' | 'both';
type OnboardingPath = 'choose' | 'govern' | 'cli' | 'deploy' | 'custom';

// Compare the saved selection independently of row order or unrelated bindings.
function assignmentScope(set: ToolSet): string {
  return JSON.stringify([
    set.id,
    set.slug,
    set.name,
    set.enabled,
    set.include_builtins,
    set.read_only,
    set.approve_changes,
    set.members
      .map(({ mcp_server_id, tool_name }) =>
        JSON.stringify([mcp_server_id, tool_name])
      )
      .sort(),
    (set.rules ?? [])
      .map(({ mcp_server_id, tool_name, decision, preset }) =>
        JSON.stringify([mcp_server_id, tool_name, decision, preset])
      )
      .sort(),
  ]);
}

interface SetupReceipt {
  agentId: string;
  ownerId?: string | null;
  credentialId: string;
  keyId?: string;
  issuedAt?: string;
  usage: AgentUsage;
}

// A durable MCP credential may have no runtime session or metered requests.
const FIRST_DATA_POLL_INTERVAL_MS = 2500;
const FIRST_DATA_POLL_TIMEOUT_MS = 3 * 60 * 1000; // stop polling after ~3 minutes
// Absolute wall-clock cap for CLI-path polling. Soft deadline can extend on
// each new agent arrival, but never past this hard stop.
const CLI_AGENT_POLL_HARD_CAP_MS = 10 * 60 * 1000;
@customElement('preloop-deploy-wizard')
export class PreloopDeployWizard extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    deployWizardStyles,
    css`
      @media (max-width: 767px), (pointer: coarse) {
        .notice sl-switch::part(base) {
          min-height: 44px;
        }
      }
    `,
  ];

  @property({ type: Array })
  aiModels: AIModel[] = [];

  /**
   * When the host already fetches `GET /ai-models` (Overview), skip the
   * connect-time lookup so the page does not pay for the list twice.
   */
  @property({ type: Boolean })
  modelsFromHost = false;

  @property({ type: Boolean })
  computeFeatureEnabled = false;

  @property({ type: String })
  edition: Edition = 'oss';

  @property({ type: Boolean })
  isAdmin = false;

  @property({ type: Boolean, attribute: 'hide-cancel' })
  hideCancel = false;

  @state() private canConnectClaudeOrg = false;

  @property({ type: String, attribute: 'initial-path' })
  initialPath: OnboardingPath = 'choose';

  @property({ attribute: 'initial-usage' }) initialUsage: AgentUsage = 'both';
  @property({ attribute: false }) focusNameOnOpen = false;
  @property({ attribute: false }) initialSet: ToolSet | null = null;
  @property({ attribute: false }) initialSetSlug = '';
  @property({ attribute: false }) initialSetId = '';
  @property({ attribute: false }) mcpMode: McpMode = 'native';

  @property({ type: Boolean, attribute: 'hide-back' })
  hideBack = false;

  @property({ type: Boolean, attribute: 'hide-step-title' })
  hideStepTitle = false;

  /**
   * Offer "Look around first" under the first screen's cards. Only the
   * Overview's get-started takeover sets it: there the wizard is the whole
   * page, and a reader who is not ready to connect anything needs a way out
   * that still says what they came for.
   */
  @property({ type: Boolean, attribute: 'show-explore' })
  showExplore = false;

  @state()
  private onboardingPath: OnboardingPath = 'choose';

  @state()
  private deploySubStep:
    'type' | 'agent-host' | 'ssh-config' | 'fresh-vm-premium' | 'flow-config' =
    'type';

  // Custom-agent onboarding substeps:
  //  - 'name'   : collect display_name (+ optional description and tags)
  //  - 'models' : choose which gateway-enabled models the agent may use
  //  - 'result' : show the minted credential token + copy-paste snippet ONCE,
  //               then wait for the agent's first gateway request.
  @state()
  private customSubStep: 'name' | 'models' | 'result' = 'name';

  @state()
  private customDisplayName = '';

  @state()
  private customDescription = '';

  // Raw tag input: a space-separated list of `key` or `key=value` tokens. This
  // mirrors the tag-edit convention used in agent-detail-view / agents-view:
  // a valueless token becomes `{key: "true"}`, and tokens round-trip via the
  // same `key=value` / `split(/\s+/)` format. Parsed to a Record<string,string>
  // and sent to PATCH /api/v1/agents/{id} after registration.
  @state()
  private customTagsInput = '';

  @state()
  private customBusy = false;

  @state()
  private customError = '';

  // IDs of the gateway-enabled AI models the user picked for this agent.
  @state()
  private customSelectedModelIds: string[] = [];

  @state() private customProfile?: UserProfile;
  @state() private customOwners: Caller[] = [];
  @state() private customSets: ToolSet[] = [];
  @state() private customOwner = '';
  // null is a deliberate account choice. A missing selection remains unresolved.
  @state() private customSet: ToolSet | null | undefined;
  @state() private canAssignToolSet = false;
  // A changed launch context or a renamed selection needs a fresh review.
  private incomingSlug = '';
  private incomingId = '';
  private incomingSet: ToolSet | null = null;
  @state() private customUsage: AgentUsage = 'both';
  @state() private creatingSet = false;
  @state() private emptySetAccepted = false;
  @state() private customTools: ToolSummary[] | null = null;
  @state() private catalogueLoading = false;
  @state() private catalogueError = false;
  @state() private customServers: { id: string; name: string }[] = [];
  @state() private customChoicesLoading = false;
  @state() private customChoicesError = '';
  private customPreviousPath: 'govern' | 'deploy' = 'govern';

  private matchesInitialSet(set: ToolSet): boolean {
    return (
      set.enabled &&
      set.slug === this.initialSetSlug &&
      (!this.initialSetId || set.id === this.initialSetId)
    );
  }

  private get selectedOwner(): Caller | undefined {
    return this.customOwners.find((owner) => owner.id === this.customOwner);
  }

  private mayAssign(user: UserProfile): boolean {
    return !!(
      user.is_account_owner ||
      user.is_superuser ||
      (user.permissions?.includes('manage_account') &&
        hasPermission(this.setupSession?.permissions, 'manage_account'))
    );
  }

  private mayRegister(user: UserProfile): boolean {
    const session = this.setupSession;
    return (
      hasConsoleIdentity(user) &&
      !user.enroll_only &&
      hasPermission(user.permissions, 'manage_own_agents') &&
      (!session ||
        (!session.cache.disposed &&
          user.account_id === session.cache.scope.account &&
          user.id === session.cache.scope.effectivePerson &&
          hasPermission(session.permissions, 'manage_own_agents')))
    );
  }

  private async loadCustomChoices(): Promise<void> {
    if (this.customChoicesLoading || !this.setupAllowed) return;
    const generation = this.registrationGeneration;
    const retry = !!this.customChoicesError || this.choicesReady;
    this.customChoicesLoading = true;
    this.customChoicesError = '';
    try {
      if (retry) {
        invalidateUserProfileCache();
        const user = await getUserProfile();
        if (generation !== this.registrationGeneration) return;
        if (
          !this.mayRegister(user) ||
          user.id !== this.customProfile?.id ||
          user.account_id !== this.customProfile.account_id
        ) {
          this.setupAllowed = false;
          return;
        }
        this.canAssignToolSet = this.mayAssign(user);
      }
      if (!this.canAssignToolSet) return;
      const cache = retry ? 'no-store' : undefined;
      const [callers, sets] = await Promise.all([
        toolSetRequest<Caller[]>('/callers', 'GET', undefined, cache),
        toolSetRequest<ToolSet[]>('', 'GET', undefined, cache),
      ]);
      if (
        generation !== this.registrationGeneration ||
        this.setupSession?.cache.disposed
      )
        return;
      this.customOwners = callers.filter((caller) => caller.kind === 'users');
      this.customSets = sets;
      const requested = this.customSet;
      if (requested === null) return;
      const current = sets.find((set) =>
        requested ? set.id === requested.id : this.matchesInitialSet(set)
      );
      if (
        current?.enabled &&
        (!requested || assignmentScope(current) === assignmentScope(requested))
      ) {
        this.selectCustomSet(current.id);
      }
    } catch {
      if (generation === this.registrationGeneration)
        this.customChoicesError =
          'Could not verify your account, owner or tool set.';
    } finally {
      if (generation === this.registrationGeneration) {
        this.choicesReady = true;
        this.customChoicesLoading = false;
      }
    }
  }

  /** A set preview needs tool summaries. Only the editor needs server access. */
  private async loadCustomCatalogue(openEditor: boolean): Promise<void> {
    if (this.catalogueLoading) return;
    const dialog = this.closest('sl-dialog');
    if (openEditor && dialog?.open && dialog.modal.isActive())
      this.pendingFocus = 'editor';
    this.catalogueLoading = true;
    if (!this.customTools) this.emptySetAccepted = false;
    this.catalogueError = false;
    const generation = this.registrationGeneration;
    try {
      const [tools, servers] = await Promise.all([
        this.customTools ?? getToolsSummary(),
        openEditor ? getMCPServers() : [],
      ]);
      if (generation !== this.registrationGeneration) return;
      this.customTools = tools;
      if (openEditor) {
        // A late catalogue must not cover the field the user moved to.
        if (
          dialog &&
          (this.pendingFocus !== 'editor' ||
            !dialog.open ||
            !dialog.modal.isActive())
        )
          return;
        this.customServers = servers;
        this.creatingSet = true;
      }
    } catch {
      if (generation === this.registrationGeneration)
        this.catalogueError = true;
    } finally {
      if (generation === this.registrationGeneration)
        this.catalogueLoading = false;
    }
  }

  private async cancelSetCreation(event: Event): Promise<void> {
    const editor = event.currentTarget as ToolSetsPanel;
    if (!this.creatingSet || !editor.isConnected) return;
    const dialog = this.closest('sl-dialog');
    if (dialog?.open) {
      this.pendingFocus =
        this.renderRoot.querySelector<SlButton>('[data-create-set]') ??
        undefined;
      await editor.hideCreationDialog();
      if (!editor.isConnected) return;
    }
    this.creatingSet = false;
  }

  private get assignedSet(): ToolSet | undefined {
    // Usage controls the instructions and model bindings, never the key's limits.
    const set = this.customSet;
    return set?.enabled === true &&
      set.id &&
      set.slug &&
      this.customSets.includes(set)
      ? set
      : undefined;
  }

  private get needsSetAcknowledgement(): boolean {
    const set = this.assignedSet;
    return (
      !!set &&
      (!this.customTools ||
        !scopeDecisions(set, this.customTools).some((row) => row.included))
    );
  }

  private selectCustomSet(id: string): void {
    this.customSet =
      id === 'account' ? null : this.customSets.find((set) => set.id === id);
    if (this.assignedSet && !this.customTools)
      void this.loadCustomCatalogue(false);
    this.emptySetAccepted = false;
  }

  private enterCustomPath(): void {
    this.customPreviousPath =
      this.onboardingPath === 'deploy' ? 'deploy' : 'govern';
    this.resetCustomState();
    this.onboardingPath = 'custom';
  }

  // Populated after a successful register + mint. The token is shown ONCE.
  @state()
  private customAgentId: string | null = null;
  private customAssignmentOwner?: string | null;

  @state() private deployedDetail?: { agent: ManagedAgentSummary };

  // Never bind this to a Lit part or sl-copy-button. The latter emits
  // the copied value in a composed event and can outlive a detached view.
  private customCredentialToken: string | null = null;
  private receipt?: SetupReceipt;
  @state() private copyStatus = '';

  // The gateway alias the agent should pass as `model=...`. Derived from the
  // first selected model; falls back to a generic placeholder if none chosen.
  @state()
  private customModelAlias: string | null = null;

  @state() private confirmedCall?: AgentUsage;

  private get customConnState(): 'waiting' | 'connected' {
    return this.confirmedCall ? 'connected' : 'waiting';
  }

  private get canCheckReceipt(): boolean {
    const row = this.receipt;
    return !!(row?.ownerId && row.credentialId && row.keyId && row.issuedAt);
  }

  @state() private setupUnavailable = false;
  private pollController?: AbortController;
  private pollTimeout?: number;

  // Timer/handle bookkeeping so we can cancel cleanly on teardown / navigation.
  private customPollTimer: number | null = null;
  private customPollDeadline = 0;
  @state() private workspace = '';
  @state() private lastChecked = '';
  @state() private checkFailed = false;
  @state() private canViewSessions = false;
  @state() private canManageBudgets = false;
  @state() private canManageTools = false;
  private cliGeneration = 0;
  private registrationGeneration = 0;
  private readonly setupSession = currentConsoleSession();
  private readonly setupIdentity = getConsoleAuthIdentity();

  private get sameIssuer(): boolean {
    return (
      !!this.setupIdentity &&
      this.setupIdentity === getConsoleAuthIdentity() &&
      !this.setupSession?.cache.disposed
    );
  }

  private releaseSetup?: () => void;
  @state() private setupAllowed?: boolean;
  private choicesReady = false;
  @state()
  private customPolling = false;

  // CLI-path polling: while the CLI command screen is open we watch the
  // managed-agents list so the browser visibly reacts as `preloop agents
  // discover` onboards agents in the terminal. Reuses the custom-path poll
  // cadence and cap; polls only while the CLI screen is showing.
  @state()
  private cliConnectedAgents: ManagedAgentSummary[] = [];

  // Agent ids that already existed when the CLI screen opened — only agents
  // onboarded after that count as newly connected.
  private cliBaselineIds: Set<string> | null = null;

  @state()
  private cliPollingActive = false;

  private cliPollTimer: number | null = null;
  private cliPollDeadline = 0;
  private cliPollHardStop = 0;

  @property({ type: Boolean, attribute: 'remember-onboarding' })
  rememberOnboarding = false;

  async connectedCallback() {
    super.connectedCallback();
    const session = this.setupSession;
    let active = true;
    const retire = (): void => {
      active = false;
      this.setupAllowed = false;
      this.mcpMode = 'native';
      this.canAssignToolSet = this.canConnectClaudeOrg = false;
      this.customProfile = this.deployedDetail = undefined;
      this.workspace = '';
      this.resetCustomState();
    };
    const releaseSession = session?.cache.onDispose(retire);
    const releaseApi = onApiCachesInvalidated((reason) => {
      if (reason !== 'refresh') retire();
    });
    const dialog = this.closest('sl-dialog');
    const confirmClose = (event: Event): void => {
      if (event.target === dialog && !this.confirmDiscard())
        event.preventDefault();
    };
    const cancelFocus = (): void => {
      this.pendingFocus = undefined;
    };
    const hide = (event: Event): void => {
      if (event.target === dialog) {
        cancelFocus();
        this.retireSetup();
      }
    };
    window.addEventListener('pagehide', this.retireSetup);
    // Focus moves within this shadow root need not reach the outer dialog.
    this.renderRoot.addEventListener('focusin', cancelFocus);
    dialog?.addEventListener('focusin', cancelFocus);
    dialog?.addEventListener('sl-request-close', confirmClose);
    dialog?.addEventListener('sl-hide', hide);
    this.releaseSetup = () => {
      active = false;
      cancelFocus();
      this.renderRoot.removeEventListener('focusin', cancelFocus);
      dialog?.removeEventListener('focusin', cancelFocus);
      releaseSession?.();
      releaseApi();
      window.removeEventListener('pagehide', this.retireSetup);
      dialog?.removeEventListener('sl-request-close', confirmClose);
      dialog?.removeEventListener('sl-hide', hide);
    };
    // Only account admins can connect a Claude organization; the option is
    // not offered to anyone the settings page would refuse.
    void getUserProfile()
      .then((user) => {
        if (!active || !this.isConnected || session?.cache.disposed) return;
        this.setupAllowed = this.mayRegister(user);
        this.customProfile = user;
        this.canAssignToolSet = this.mayAssign(user);
        this.canViewSessions = hasPermission(
          user.permissions,
          'view_runtime_sessions'
        );
        this.canManageBudgets = hasPermission(
          user.permissions,
          'manage_budgets'
        );
        this.canManageTools = hasPermission(user.permissions, 'manage_tools');
        this.canConnectClaudeOrg = hasPermission(
          user.permissions,
          'manage_account'
        );
      })
      .catch(() => {
        if (!active) return;
        this.setupAllowed = false;
        this.canConnectClaudeOrg = false;
      });
    this.onboardingPath = this.savedOnboardingStep();
    if (this.initialPath === 'deploy') {
      this.deploySubStep = 'type';
    }
    if (this.initialPath === 'custom') {
      this.resetCustomState();
    }
  }

  protected async firstUpdated(
    changedProperties: Map<string, unknown>
  ): Promise<void> {
    super.firstUpdated(changedProperties);
    // Host properties are assigned before firstUpdated. Overview passes
    // modelsFromHost so this page does not fetch GET /ai-models twice.
    if (this.aiModels.length === 0 && !this.modelsFromHost) {
      this.aiModels = await getAIModels().catch(() => []);
    }
  }

  private savedOnboardingStep(): OnboardingPath {
    const step = new URL(window.location.href).searchParams.get('onboard');
    if (this.rememberOnboarding && (step === 'cli' || step === 'govern'))
      return step;
    return this.initialPath;
  }

  disconnectedCallback() {
    this.releaseSetup?.();
    this.mcpMode = 'native';
    this.releaseSetup = undefined;
    super.disconnectedCallback();
    // Cancel any in-flight polling timers so a torn-down wizard does
    // not keep firing fetches or dispatch events after it is gone.
    this.cancelFirstDataPolling();
    this.cancelCliAgentPolling();
    this.registrationGeneration++;
    this.clearKey();
  }

  private retireSetup = (): void => {
    if (!this.customBusy && !this.receipt && !this.customAgentId) return;
    this.registrationGeneration++;
    this.cancelFirstDataPolling();
    this.clearKey();
    this.customAgentId = null;
    this.customBusy = false;
    this.confirmedCall = undefined;
    this.setupUnavailable = true;
  };

  private clearKey(): void {
    this.customCredentialToken = null;
    this.receipt = undefined;
    this.copyStatus = '';
    this.requestUpdate();
  }

  private confirmDiscard(): boolean {
    return (
      !this.customCredentialToken ||
      window.confirm(
        'Have you saved the key? Leaving this screen will discard it. You cannot see it again.'
      )
    );
  }

  private async copyKey(header: boolean): Promise<void> {
    const receipt = this.receipt;
    if (!receipt || !this.activeReceipt(receipt)) return;
    try {
      await navigator.clipboard.writeText(
        (header ? 'Authorization: Bearer ' : '') + this.customCredentialToken
      );
      if (this.receipt === receipt)
        this.copyStatus = header
          ? 'Authorization header copied.'
          : 'Key copied.';
    } catch {
      if (this.receipt === receipt)
        this.copyStatus =
          'Could not copy. Allow clipboard access and try again.';
    }
  }

  private activeReceipt(receipt: SetupReceipt): boolean {
    if (!this.sameIssuer) {
      this.retireSetup();
      return false;
    }
    return (
      this.isConnected &&
      this.receipt === receipt &&
      !!this.customCredentialToken &&
      this.onboardingPath === 'custom' &&
      this.customSubStep === 'result' &&
      this.customAgentId === receipt.agentId &&
      this.customUsage === receipt.usage
    );
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (!this.hasUpdated) return;
    if (
      changed.has('customSets') ||
      changed.has('customTools') ||
      changed.has('initialSetId') ||
      changed.has('initialSetSlug')
    )
      this.emptySetAccepted = false;
    if (
      changed.has('initialSet') ||
      changed.has('initialSetId') ||
      changed.has('initialSetSlug') ||
      changed.has('initialUsage') ||
      (this.receipt &&
        (!this.activeReceipt(this.receipt) ||
          changed.has('initialPath') ||
          changed.has('customOwner') ||
          changed.has('customSet')))
    )
      this.retireSetup();
    // Loading the incoming selection is the only change that keeps the URL.
    const selectingInitial =
      changed.has('customSets') &&
      !this.selectedOwner &&
      this.assignedSet?.slug === this.initialSetSlug;
    if (
      changed.has('customOwner') ||
      changed.has('customUsage') ||
      (changed.has('customSet') && !selectingInitial) ||
      (changed.has('onboardingPath') && this.onboardingPath !== 'custom') ||
      changed.get('customSubStep') === 'result'
    ) {
      this.mcpMode = 'native';
    }
  }

  private pendingFocus?: 'name' | 'models' | 'editor' | SlSelect | SlButton;

  private async focusCustomField(): Promise<void> {
    // Wait for access, the set preview or the editor's hide to finish.
    const pending = this.pendingFocus;
    if (
      !pending ||
      this.setupAllowed === undefined ||
      (pending !== 'name' && this.catalogueLoading) ||
      (this.creatingSet && pending !== 'editor')
    )
      return;

    const selectors = {
      name: 'sl-input[name="display_name"]',
      models: this.hideStepTitle ? '.wizard-copy' : '.wizard-title',
      editor: 'tool-sets-panel',
    };
    const field =
      typeof pending === 'string'
        ? this.renderRoot.querySelector<HTMLElement>(selectors[pending])
        : pending;
    if (field && 'updateComplete' in field) await field.updateComplete;
    if (this.pendingFocus !== pending) return;
    this.pendingFocus = undefined;
    const dialog = this.closest('sl-dialog');
    if (
      !dialog?.open ||
      this.onboardingPath !== 'custom' ||
      this.setupBlocked ||
      !field?.isConnected ||
      field.matches('[disabled], [inert]') ||
      document.activeElement !== document.body
    )
      return;

    if (field instanceof ToolSetsPanel) {
      field.focusCreationName();
      return;
    }
    if (!dialog.modal.isActive()) return;
    if (pending === 'models') {
      // Shoelace needs a tabbable starting point to advance past Close.
      field.tabIndex = 0;
      field.addEventListener('blur', () => field.removeAttribute('tabindex'), {
        once: true,
      });
    }
    field.focus();
  }

  updated(changedProperties: Map<string, unknown>) {
    super.updated(changedProperties);
    if (changedProperties.has('focusNameOnOpen') && this.focusNameOnOpen)
      this.pendingFocus = 'name';
    if (this.pendingFocus) void this.focusCustomField();
    if (changedProperties.has('initialPath')) {
      this.onboardingPath = this.savedOnboardingStep();
      if (this.initialPath === 'deploy') {
        this.deploySubStep = 'type';
      }
      if (
        this.initialPath === 'custom' ||
        changedProperties.get('initialPath') === 'custom' ||
        this.customAgentId ||
        this.customBusy
      ) {
        this.resetCustomState();
      }
    }
    if (
      (changedProperties.has('onboardingPath') ||
        changedProperties.has('setupAllowed') ||
        changedProperties.has('canAssignToolSet')) &&
      this.onboardingPath === 'custom' &&
      this.setupAllowed &&
      this.canAssignToolSet
    ) {
      void this.loadCustomChoices();
    }
    // Poll for CLI-onboarded agents only while the CLI command screen is
    // showing (same lifecycle as the custom-path first-data poll).
    if (changedProperties.has('onboardingPath')) {
      if (!this.workspace && ['cli', 'custom'].includes(this.onboardingPath)) {
        void getAccountDetails()
          .then((account) => {
            if (!this.isConnected || this.setupAllowed === false) return;
            this.workspace = account.organization_name || account.id || '';
          })
          .catch(() => {
            this.workspace = '';
          });
      }
      if (this.rememberOnboarding) {
        const url = new URL(window.location.href);
        if (this.onboardingPath === 'cli' || this.onboardingPath === 'govern') {
          url.searchParams.set('onboard', this.onboardingPath);
        } else {
          url.searchParams.delete('onboard');
        }
        if (url.href !== window.location.href)
          history.replaceState(history.state, '', url);
      }
      if (this.onboardingPath === 'cli') {
        this.startCliAgentPolling();
      } else {
        this.cancelCliAgentPolling();
      }
    }
  }

  /**
   * Say which way the reader chose to start. The host records it; a host
   * that does not listen (the Agents page) records nothing.
   */
  private emitIntent(intent: GuideIntent): void {
    this.dispatchEvent(
      new CustomEvent('guide-intent', {
        bubbles: true,
        composed: true,
        detail: { intent },
      })
    );
  }

  private handleAgentDeployCancel(e: Event) {
    e.stopPropagation();
    this.deploySubStep = 'type';
    this.requestUpdate();
  }

  private async handleAgentDeploySuccess(
    event: CustomEvent<{ agent: ManagedAgentSummary }>
  ): Promise<void> {
    event.stopPropagation();
    const detail = event.detail;
    if (
      detail?.agent?.id &&
      !detail.agent.is_shared &&
      detail.agent.lifecycle_state === 'active'
    ) {
      try {
        const response = await fetchWithAuth(
          REST_API_PREFIX + '/upstream-connections',
          { cache: 'no-store', passive: true }
        );
        if (
          response.ok &&
          (await response.json()).some(
            (row: { can_administer: boolean }) => row.can_administer
          )
        ) {
          if (!this.isConnected || this.setupSession?.cache.disposed) return;
          this.deployedDetail = detail;
          return;
        }
      } catch {
        // Deployment succeeded. Assignments are also available on the agent page.
      }
    }
    this.finishDeployment(detail);
  }

  private finishDeployment(detail: { agent: ManagedAgentSummary }): void {
    this.deployedDetail = undefined;
    this.dispatchEvent(
      new CustomEvent('deploy-agent-success', {
        bubbles: true,
        composed: true,
        detail,
      })
    );
    // On agent success, we can fire wizard-done to close dialog/view
    this.dispatchEvent(
      new CustomEvent('deploy-wizard-done', {
        bubbles: true,
        composed: true,
      })
    );
  }

  private handleBack() {
    if (this.customBusy) return;
    if (this.onboardingPath === 'choose') {
      this.dispatchEvent(
        new CustomEvent('deploy-cancel', { bubbles: true, composed: true })
      );
    } else if (this.onboardingPath === 'govern') {
      // The govern sub-choice sits below the top-level choose screen. When the
      // wizard was opened directly at govern (e.g. the agents-view "Onboard
      // Agents" dialog, initial-path="govern") there is no choose screen above
      // it, so backing out cancels. Otherwise return to the choose screen.
      if (this.initialPath === 'govern') {
        this.dispatchEvent(
          new CustomEvent('deploy-cancel', { bubbles: true, composed: true })
        );
      } else {
        this.onboardingPath = 'choose';
      }
    } else if (this.onboardingPath === 'cli') {
      // The CLI path is reached from the govern sub-choice, so back returns
      // there rather than all the way to the top-level choose screen.
      this.onboardingPath = 'govern';
    } else if (this.onboardingPath === 'deploy') {
      if (this.deploySubStep === 'type') {
        this.onboardingPath = 'choose';
      } else if (this.deploySubStep === 'flow-config') {
        this.deploySubStep = 'type';
      }
    } else if (this.onboardingPath === 'custom') {
      if (this.customSubStep === 'name') {
        ++this.registrationGeneration;
        if (this.initialPath === 'custom') {
          this.dispatchEvent(
            new CustomEvent('deploy-cancel', { bubbles: true, composed: true })
          );
        } else {
          this.onboardingPath = this.customPreviousPath;
        }
      } else if (this.customSubStep === 'models') {
        // Model selection -> back to the name form.
        this.pendingFocus = 'name';
        this.customSubStep = 'name';
      } else if (this.customSubStep === 'result') {
        if (!this.confirmDiscard()) return;
        // Stop any first-data polling and discard the token from memory.
        this.cancelFirstDataPolling();
        this.clearKey();
        this.customAgentId = null;
        this.customSubStep = 'name';
      }
    }
    this.requestUpdate();
  }

  private resetCustomAssignment(): void {
    this.customChoicesLoading = false;
    this.customChoicesError = '';
    this.choicesReady = false;
    this.customSets = [];
    this.customSet =
      this.initialSet ?? (this.initialSetSlug ? undefined : null);
    this.emptySetAccepted = false;
    this.customTools = null;
    this.catalogueLoading = false;
    this.catalogueError = false;
    this.creatingSet = false;
  }

  private resetCustomState() {
    ++this.registrationGeneration;
    this.cancelFirstDataPolling();
    this.customSubStep = 'name';
    this.setupUnavailable = false;
    this.customDisplayName = '';
    this.customOwner = '';
    this.incomingSlug = this.initialSetSlug;
    this.incomingId = this.initialSetId;
    this.incomingSet = this.initialSet;
    this.customOwners = [];
    this.resetCustomAssignment();
    this.customUsage = this.initialUsage;
    this.customDescription = '';
    this.customTagsInput = '';
    this.customBusy = false;
    this.customError = '';
    this.customSelectedModelIds = [];
    this.customAgentId = null;
    this.customAssignmentOwner = undefined;
    this.clearKey();
    this.customModelAlias = null;
    this.confirmedCall = undefined;
  }

  /**
   * Gateway-enabled AI models the user can grant this agent. Mirrors the
   * backend filter in `resolve_ai_model_runtime`: a model is usable via the
   * gateway when `meta_data.gateway.enabled` is truthy. STT/TTS models are
   * excluded — only chat ("llm") models route through the OpenAI-compatible
   * gateway.
   */
  private gatewayEnabledModels(): AIModel[] {
    return (this.aiModels || []).filter((model) => {
      if (model.model_kind && model.model_kind !== 'llm') {
        return false;
      }
      const meta = (model.meta_data || {}) as Record<string, unknown>;
      const gateway = meta.gateway as Record<string, unknown> | undefined;
      return Boolean(gateway && gateway.enabled);
    });
  }

  /**
   * The gateway alias an agent passes as `model=...`. Mirrors the backend:
   * `meta_data.gateway.model_alias` when set, otherwise the default
   * `"{provider}/{model_identifier}"`. The gateway matches this exactly (or by
   * the suffix after the final "/").
   */
  private gatewayAliasForModel(model: AIModel): string {
    const meta = (model.meta_data || {}) as Record<string, unknown>;
    const gateway = (meta.gateway as Record<string, unknown> | undefined) || {};
    const explicit = gateway.model_alias;
    if (typeof explicit === 'string' && explicit.trim()) {
      return explicit.trim();
    }
    const provider = (model.provider_name || 'openai').trim().toLowerCase();
    const identifier = (model.model_identifier || '').trim();
    return identifier ? `${provider}/${identifier}` : provider;
  }

  /**
   * Parse the raw tag input into the `Record<string,string>` shape the backend
   * stores. Mirrors the agent-detail-view / agents-view convention exactly:
   * tokens are split on whitespace; each `key=value` token maps key -> value
   * (preserving any further `=` in the value), and a bare `key` token maps to
   * the boolean sentinel `"true"`. An empty / whitespace-only input yields {}.
   */
  private parseCustomTags(): Record<string, string> {
    const tags: Record<string, string> = {};
    this.customTagsInput.split(/\s+/).forEach((token) => {
      if (!token) {
        return;
      }
      const [key, ...valueParts] = token.split('=');
      if (!key) {
        return;
      }
      tags[key] = valueParts.length > 0 ? valueParts.join('=') : 'true';
    });
    return tags;
  }

  /**
   * Advance from the name form to the model-selection step. Validates the
   * display name first so the user cannot skip ahead without one.
   */
  private handleCustomContinueToModels() {
    if (this.registrationBlocked) return;
    const displayName = this.customDisplayName.trim();
    if (!displayName) {
      this.customError = 'Agent name is required.';
      return;
    }
    this.customError = '';
    this.pendingFocus = 'models';
    this.customSubStep = 'models';
    this.requestUpdate();
  }

  private async ownerCurrent(owner: Caller): Promise<boolean> {
    const callers = await toolSetRequest<Caller[]>(
      '/callers',
      'GET',
      undefined,
      'no-store'
    );
    return callers.some(
      (row) =>
        row.kind === 'users' &&
        row.id === owner.id &&
        row.name === owner.name &&
        row.tool_set_id === owner.tool_set_id
    );
  }

  private async selectionCurrent(set: ToolSet): Promise<boolean> {
    const current = await toolSetRequest<ToolSet>(
      '/selection/' + encodeURIComponent(set.id),
      'GET',
      undefined,
      'no-store'
    );
    return (
      current?.enabled === true &&
      Array.isArray(current.members) &&
      assignmentScope(current) === assignmentScope(set)
    );
  }

  /**
   * Register the agent, set its allowed model bindings, mint a gateway
   * credential, then move to the result screen and begin first-data polling.
   *
   * Sequence: register agent -> PUT model-bindings -> PATCH tags ->
   * mint credential -> result. Tags are optional; the PATCH is skipped when the
   * tag input is empty.
   *
   * MCP-only registration never sends bindings, including after Back.
   */
  private async handleCustomRegister(): Promise<void> {
    if (
      this.registrationBlocked ||
      !this.sameIssuer ||
      !this.isConnected ||
      this.customSubStep === 'result'
    ) {
      this.requestUpdate();
      return;
    }
    const generation = ++this.registrationGeneration;
    const registrationCurrent = (): boolean =>
      generation === this.registrationGeneration && this.sameIssuer;
    const usage = this.customUsage;
    const displayName = this.customDisplayName.trim();
    if (!displayName) {
      this.customError = 'Agent name is required.';
      this.customSubStep = 'name';
      return;
    }

    const enabledModels = this.gatewayEnabledModels();
    const selectedModels =
      this.customUsage === 'mcp'
        ? []
        : enabledModels.filter((m) =>
            this.customSelectedModelIds.includes(m.id)
          );

    this.customBusy = true;
    this.customError = '';
    // Set once the agent exists; any later failure deletes it again so a
    // failed connect never leaves an orphaned, credential-less agent behind.
    let createdAgentId: string | null = null;
    try {
      const owner = this.selectedOwner;
      const set = this.assignedSet;
      const reviewedSet = set && assignmentScope(set);
      const reviewedOwner = owner && { ...owner };
      const description = this.customDescription.trim();
      const [current, activeOwner] = await Promise.all([
        set ? this.selectionCurrent(set).catch(() => false) : true,
        owner ? this.ownerCurrent(owner).catch(() => false) : true,
      ]);
      if (!registrationCurrent()) return;
      // Do not share a profile request that began before the assignment checks.
      invalidateUserProfileCache();
      const user = await getUserProfile().catch((error: unknown) => {
        if (error instanceof ApiError && [401, 403].includes(error.status))
          return null;
        throw new Error('Could not verify your account. Try again.');
      });
      if (!registrationCurrent()) return;
      if (
        !user ||
        !this.mayRegister(user) ||
        user.id !== this.customProfile?.id ||
        user.account_id !== this.customProfile.account_id ||
        ((owner || set) && !this.mayAssign(user))
      ) {
        this.setupAllowed = false;
        this.customOwners = [];
        this.customSets = [];
        return;
      }
      if (
        !current ||
        !activeOwner ||
        !this.assignmentReady ||
        this.customUsage !== usage ||
        this.assignedSet !== set ||
        (set && assignmentScope(set) !== reviewedSet) ||
        this.selectedOwner !== owner ||
        (owner &&
          (owner.id !== reviewedOwner?.id ||
            owner.name !== reviewedOwner?.name ||
            owner.tool_set_id !== reviewedOwner?.tool_set_id)) ||
        this.customDisplayName.trim() !== displayName ||
        this.customDescription.trim() !== description
      ) {
        this.emptySetAccepted = false;
        this.customSubStep = 'name';
        this.customChoicesError = !activeOwner
          ? 'Could not confirm the selected owner. Review the assignment again.'
          : 'Could not confirm the reviewed tool set. Check the selection.';
        if (!current) this.customSets = [];
        if (!activeOwner) this.customOwners = [];
        return;
      }
      // 1. Register the agent: POST /api/v1/agents
      const agent = await createManagedAgent({
        display_name: displayName,
        ...(owner ? { owner_user_id: owner.id } : {}),
        ...(set ? { tool_set_id: set.id } : {}),
        ...(description ? { description } : {}),
      });
      if (!registrationCurrent()) return;
      createdAgentId = agent.id;
      this.customAgentId = agent.id;
      this.customAssignmentOwner =
        !agent.is_shared && agent.lifecycle_state === 'active'
          ? (agent.owner_user_id ?? null)
          : undefined;

      // 2. Set the allowed model bindings: PUT /api/v1/agents/{id}/model-bindings
      // Each binding maps an account AI model to the gateway alias the agent
      // passes as `model=...`. The first selected model is marked primary and
      // drives the snippet's `model` parameter.
      if (selectedModels.length > 0) {
        const bindings: ManagedAgentModelBindingSyncItem[] = selectedModels.map(
          (model, index) => {
            const alias = this.gatewayAliasForModel(model);
            return {
              ai_model_id: model.id,
              binding_type: 'configured',
              config_key: `onboarding.${alias}`,
              gateway_alias: alias,
              is_primary: index === 0,
              status: 'gateway_ready',
            };
          }
        );
        await replaceManagedAgentModelBindings(agent.id, { bindings });
        if (!registrationCurrent()) return;
        this.customModelAlias = bindings[0].gateway_alias;
      } else {
        this.customModelAlias = null;
      }

      // 3. Apply tags (optional): PATCH /api/v1/agents/{id}
      // The register endpoint accepts only {display_name, description}, so tags
      // are set in this follow-up PATCH. Skip the call entirely when no tags
      // were entered so we don't issue an empty update.
      const tags = this.parseCustomTags();
      if (Object.keys(tags).length > 0) {
        await updateManagedAgent(agent.id, { tags });
      }

      // 4. Mint a gateway credential: POST /api/v1/agents/{id}/credentials
      // Scopes must be in RUNTIME_SESSION_ALLOWED_SCOPES (api/auth/router.py);
      // mcp:read/mcp:write authorize gateway model traffic. gateway:invoke is
      // rejected at mint time (HTTP 400).
      // A user may close setup while registration is in progress. Leave
      // the agent available to resume, without issuing an unnecessary key.
      if (!registrationCurrent()) return;
      const result = await createManagedAgentCredential(agent.id, {
        name: `${displayName} credential`,
        scopes: ['mcp:read', 'mcp:write'],
      });
      // A late mint cannot be presented or cleaned up as a different member.
      if (!this.sameIssuer) return;
      if (
        generation !== this.registrationGeneration ||
        this.customUsage !== usage ||
        this.onboardingPath !== 'custom' ||
        this.customAgentId !== agent.id
      ) {
        // The user closed the wizard mid-mint. No one saw this key. Keep
        // the agent resumable and revoke only the unpresented credential.
        await revokeManagedAgentCredential(
          agent.id,
          result.credential.id
        ).catch(() =>
          console.warn('Could not revoke an unpresented gateway credential.')
        );
        return;
      }
      this.receipt = {
        agentId: agent.id,
        ownerId: agent.owner_user_id,
        credentialId: result.credential.id,
        keyId: result.credential.api_key_id,
        issuedAt: result.credential.last_issued_at,
        usage,
      };
      this.customCredentialToken = result.token;

      // 5. Show the receipt once and check this issuance for a successful call.
      this.confirmedCall = undefined;
      this.setupUnavailable = false;
      this.customSubStep = 'result';
      this.dispatchEvent(
        new CustomEvent('deploy-custom-agent-success', {
          bubbles: true,
          composed: true,
          detail: { agent },
        })
      );
      if (registrationCurrent()) this.startFirstDataPolling(agent.id);
    } catch (error: any) {
      if (!registrationCurrent()) return;
      if (createdAgentId) {
        await removeAccountAgent(createdAgentId, {
          detachSubscriptions: true,
        }).catch((cleanupError) =>
          console.warn(
            'Failed to remove the partially registered agent.',
            cleanupError
          )
        );
        if (!registrationCurrent()) return;
        this.customAgentId = null;
      }
      if (!registrationCurrent()) return;
      this.customError =
        error?.message || 'Failed to connect custom agent. Please try again.';
    } finally {
      if (generation === this.registrationGeneration) this.customBusy = false;
    }
  }

  /** Retry only the check for this issuance. Never infer success from traffic. */
  private startFirstDataPolling(agentId: string): void {
    const receipt = this.receipt;
    if (!receipt || receipt.agentId !== agentId || !this.activeReceipt(receipt))
      return;
    this.cancelFirstDataPolling();
    this.lastChecked = '';
    this.checkFailed = false;
    if (!this.canCheckReceipt) {
      this.checkFailed = true;
      return;
    }
    const controller = new AbortController();
    this.pollController = controller;
    const current = () =>
      !controller.signal.aborted && this.activeReceipt(receipt);
    this.customPolling = true;
    this.customPollDeadline = Date.now() + FIRST_DATA_POLL_TIMEOUT_MS;
    // Bound a stalled fetch as well as the interval between checks.
    this.pollTimeout = window.setTimeout(() => {
      if (current()) this.cancelFirstDataPolling();
    }, FIRST_DATA_POLL_TIMEOUT_MS);
    const poll = async (): Promise<void> => {
      if (!current()) return;
      if (Date.now() >= this.customPollDeadline) {
        this.cancelFirstDataPolling();
        return;
      }
      try {
        const data = await getManagedAgentCredentialFirstUse(
          agentId,
          receipt.credentialId,
          controller.signal
        );
        if (!current()) return;
        if (data === 'denied') {
          this.retireSetup();
          return;
        }
        if (Date.now() >= this.customPollDeadline) {
          this.cancelFirstDataPolling();
          return;
        }
        if (data === 'unknown') {
          // Older servers cannot verify first use. Leave the key and Done
          // available without falling back to last_used_at or session logs.
          this.checkFailed = true;
          this.cancelFirstDataPolling();
          return;
        }
        if (
          data.agent_id !== agentId ||
          data.owner_user_id !== receipt.ownerId ||
          data.credential_id !== receipt.credentialId ||
          data.api_key_id !== receipt.keyId ||
          data.last_issued_at !== receipt.issuedAt
        ) {
          this.retireSetup();
          return;
        }
        this.lastChecked = new Date().toLocaleTimeString();
        this.checkFailed = false;
        const model = receipt.usage !== 'mcp' && data.model_succeeded;
        const tool = receipt.usage !== 'models' && data.mcp_succeeded;
        if (model || tool) {
          this.confirmedCall =
            model && tool ? 'both' : model ? 'models' : 'mcp';
          this.cancelFirstDataPolling();
          this.clearKey();
          return;
        }
      } catch {
        if (!current()) return;
        this.checkFailed = true;
      }
      this.customPollTimer = window.setTimeout(
        poll,
        FIRST_DATA_POLL_INTERVAL_MS
      );
    };
    this.customPollTimer = window.setTimeout(poll, FIRST_DATA_POLL_INTERVAL_MS);
  }

  private cancelFirstDataPolling(): void {
    this.pollController?.abort();
    this.pollController = undefined;
    window.clearTimeout(this.pollTimeout);
    this.customPolling = false;
    if (this.customPollTimer !== null) {
      window.clearTimeout(this.customPollTimer);
      this.customPollTimer = null;
    }
  }

  /**
   * Begin watching the managed-agents list while the CLI command screen is
   * open. The first fetch snapshots the agents that already exist (the
   * baseline); every agent that appears afterwards was just onboarded by the
   * CLI and adds a registration link. Polling reuses
   * the custom-path cadence/cap and stops on navigation, teardown, or timeout.
   */
  private startCliAgentPolling(retry = false) {
    const baseline = this.cliBaselineIds;
    this.cancelCliAgentPolling();
    const generation = this.cliGeneration;
    this.lastChecked = '';
    this.checkFailed = false;
    if (retry) this.cliBaselineIds = baseline;
    else this.cliConnectedAgents = [];
    this.cliPollingActive = true;
    const now = Date.now();
    this.cliPollHardStop = now + CLI_AGENT_POLL_HARD_CAP_MS;
    this.cliPollDeadline = Math.min(
      now + FIRST_DATA_POLL_TIMEOUT_MS,
      this.cliPollHardStop
    );
    const poll = async () => {
      if (generation !== this.cliGeneration) {
        return;
      }
      try {
        const response = await getAccountAgents({ limit: 100 });
        const items = response.items || [];
        if (generation !== this.cliGeneration) {
          return;
        }
        this.lastChecked = new Date().toLocaleTimeString();
        this.checkFailed = false;
        if (this.cliBaselineIds === null) {
          this.cliBaselineIds = new Set(items.map((agent) => agent.id));
        } else {
          const knownIds = new Set(
            this.cliConnectedAgents.map((agent) => agent.id)
          );
          const arrivals = items.filter(
            (agent) =>
              !this.cliBaselineIds!.has(agent.id) &&
              !knownIds.has(agent.id) &&
              !agent.is_shared &&
              !agent.read_only &&
              agent.enrolled_via !== 'operator_registration'
          );
          if (arrivals.length > 0) {
            this.cliConnectedAgents = [...this.cliConnectedAgents, ...arrivals];
            // Agents are still landing — extend the soft window, but never
            // past the absolute wall-clock hard stop.
            this.cliPollDeadline = Math.min(
              Date.now() + FIRST_DATA_POLL_TIMEOUT_MS,
              this.cliPollHardStop
            );
          }
        }
      } catch {
        if (generation !== this.cliGeneration) return;
        this.checkFailed = true;
      }
      if (generation !== this.cliGeneration) {
        return;
      }
      if (Date.now() >= this.cliPollDeadline) {
        // Cap reached: stop polling quietly. Connected lines stay visible.
        this.cliPollingActive = false;
        this.cliPollTimer = null;
        return;
      }
      this.cliPollTimer = window.setTimeout(poll, FIRST_DATA_POLL_INTERVAL_MS);
    };
    // Snapshot the baseline immediately so the first CLI-onboarded agent is
    // detected one interval later, not two.
    void poll();
  }

  /** Stop the CLI-path agents-list polling and clear its timer. */
  private cancelCliAgentPolling() {
    ++this.cliGeneration;
    this.cliPollingActive = false;
    this.cliBaselineIds = null;
    if (this.cliPollTimer !== null) {
      window.clearTimeout(this.cliPollTimer);
      this.cliPollTimer = null;
    }
  }

  private buildGatewayBaseUrl(): string {
    // Mirror the installCommand hostname-switch pattern. On the hosted product
    // the gateway lives on the same origin; for self-hosted/dev we derive it
    // from window.location.origin. The OpenAI-compatible gateway is mounted at
    // /openai/v1 (SDKs append /chat/completions).
    return window.location.hostname === 'preloop.ai'
      ? 'https://preloop.ai/openai/v1'
      : `${window.location.origin}/openai/v1`;
  }

  private renderCheckStatus(active: boolean, retry: () => void) {
    return html`<div class="check-status">
      <span>Workspace · ${this.workspace || window.location.host}</span>
      ${this.lastChecked ? html`<span>Last checked · ${this.lastChecked}</span>` : nothing}
      ${this.checkFailed && (active || this.onboardingPath !== 'custom') ? html`<span role="status">Could not check the connection.</span>` : nothing}
      ${active ? nothing : html`<sl-button size="small" data-retry @click=${retry}>Check again</sl-button>`}
    </div>`;
  }

  /**
   * Where this screen sits in the path. `total` is null on a screen that
   * branches: the wizard cannot honestly promise a length before the user has
   * picked a path, so the header shows the number alone rather than inventing
   * a total it may not keep.
   */
  private stepPosition(): { index: number; total: number | null } {
    // The choose screen only counts as a step when the wizard starts there.
    // Deep links (initial-path="govern" from the agents view) start at 1.
    const base = this.initialPath === 'choose' ? 1 : 0;
    switch (this.onboardingPath) {
      case 'choose':
        return { index: 1, total: null };
      case 'govern':
        return { index: base + 1, total: null };
      case 'cli':
        return { index: base + 2, total: base + 2 };
      case 'custom': {
        const first = this.initialPath === 'custom' ? 1 : base + 2;
        const total = first + (this.customUsage === 'mcp' ? 1 : 2);
        const index =
          this.customSubStep === 'result'
            ? total
            : this.customSubStep === 'models'
              ? first + 1
              : first;
        return { index, total };
      }
      default:
        return this.deploySubStep === 'type'
          ? { index: base + 1, total: null }
          : { index: base + 2, total: base + 2 };
    }
  }

  /** Steps already taken when the nested deployer takes over the screen. */
  private deployerStepOffset(): number {
    return (this.initialPath === 'choose' ? 1 : 0) + 1;
  }

  /**
   * Every step opens the same way: which step this is, what it is for, and one
   * line of context. The rail is only drawn when the total is known.
   */
  private renderStepHeader(title: string, copy: unknown) {
    const { index, total } = this.stepPosition();
    return html`
      <div class="wizard-header">
        <div class="wizard-step-count">
          <span
            >${total === null ? `Step ${index}` : `Step ${index} of ${total}`}</span
          >
          ${
            total === null
              ? nothing
              : html`
                  <span class="wizard-step-rail" aria-hidden="true">
                    ${Array.from(
                      { length: total },
                      (_unused, i) =>
                        html`<span class=${i < index ? 'done' : ''}></span>`
                    )}
                  </span>
                `
          }
        </div>
        ${
          this.hideStepTitle
            ? nothing
            : html`<h3 class="wizard-title">${title}</h3>`
        }
        <p class="wizard-copy">${copy}</p>
        ${agentSetupHelp(`Help me set up an agent in Preloop. I’m on step ${index}, “${title}”. What should I do here?`)}
      </div>
    `;
  }

  /**
   * One action bar per step: the primary action on the right, Back as a text
   * button on the left. Back stays in the DOM before the primary so the
   * keyboard reaches the step's main action last.
   */
  private renderActions(showBack: boolean, primary: unknown = nothing) {
    if (!showBack && primary === nothing) {
      return nothing;
    }
    return html`
      <div class="wizard-actions">
        ${
          showBack
            ? html`
                <sl-button
                  class="wizard-back"
                  variant="text"
                  size="small"
                  @click=${this.handleBack}
                >
                  <sl-icon name="arrow-left" slot="prefix"></sl-icon> Back
                </sl-button>
              `
            : nothing
        }
        ${primary}
      </div>
    `;
  }

  /** A choice on a branch screen: icon column, title, one line, chevron. */
  private renderOptionCard(
    icon: string,
    title: string,
    description: string,
    onClick: () => void
  ): TemplateResult {
    return html`
      <button type="button" class="wizard-option-button" @click=${onClick}>
        <sl-icon class="wizard-option-icon" name=${icon}></sl-icon>
        <span class="wizard-option-copy">
          <span class="wizard-option-title">${title}</span>
          <span class="wizard-option-description">${description}</span>
        </span>
        <sl-icon class="wizard-option-arrow" name="chevron-right"></sl-icon>
      </button>
    `;
  }

  /** A labelled, copyable command. Long commands wrap; they never clip. */
  private renderCommandStep(
    label: string,
    command: string,
    index?: number
  ): TemplateResult {
    return html`
      <div class="command-step">
        <div class="command-label">
          ${index ? html`<span class="command-index">${index}</span>` : nothing}
          <span>${label}</span>
        </div>
        <div class="command-row">
          <code class="command-code">${command}</code>
          <sl-copy-button .value=${command}></sl-copy-button>
        </div>
      </div>
    `;
  }

  private renderError() {
    if (!this.customError) {
      return nothing;
    }
    return html`
      <div class="notice danger" role="alert">
        <sl-icon name="exclamation-octagon"></sl-icon>
        <span>${this.customError}</span>
      </div>
    `;
  }

  render() {
    return html`
      <div style="width: 100%;">
        ${
          this.onboardingPath === 'choose'
            ? this.renderChoosePathState()
            : this.onboardingPath === 'govern'
              ? this.renderGovernPathState()
              : this.onboardingPath === 'cli'
                ? this.renderCliPathState()
                : this.onboardingPath === 'custom'
                  ? this.renderCustomPathState()
                  : this.renderDeployPathState()
        }
      </div>
    `;
  }

  private renderChoosePathState() {
    return html`
      <div class="wizard-shell">
        ${this.renderStepHeader(
          'Choose how to start',
          `Preloop is the open source control plane for AI agents. Connect the
           agents you already run, or deploy a new one.`
        )}
        <div class="wizard-card-grid">
          ${this.renderOptionCard(
            'shield-check',
            'Govern Existing Agents',
            'Connect agents you already run, via CLI autodiscovery or by onboarding a custom agent.',
            () => {
              this.emitIntent('govern');
              this.onboardingPath = 'govern';
              this.requestUpdate();
            }
          )}
          ${this.renderOptionCard(
            'cloud-arrow-up',
            'Deploy New Agents',
            'Spin up a new persistent agent or an event-driven flow.',
            () => {
              this.onboardingPath = 'deploy';
              this.deploySubStep = 'type';
              this.requestUpdate();
            }
          )}
        </div>
        ${
          this.showExplore
            ? html`<div class="wizard-actions">
                <sl-button
                  class="wizard-explore"
                  variant="text"
                  size="small"
                  @click=${() => {
                    this.emitIntent('explore');
                    this.dispatchEvent(
                      new CustomEvent('deploy-wizard-done', {
                        bubbles: true,
                        composed: true,
                      })
                    );
                  }}
                  >Look around first</sl-button
                >
              </div>`
            : nothing
        }
      </div>
    `;
  }

  private renderGovernPathState() {
    // The govern sub-choice is the wizard's first screen only when it was
    // opened directly here (initial-path="govern", e.g. the agents-view
    // "Onboard Agents" dialog). In that case there is no previous step, so the
    // dialog's close button is the only exit and a Back link is just confusing.
    // Show Back only when govern was reached from the choose screen (e.g. the
    // "Get Started" flow, initial-path="choose").
    const hideGovernBack = this.hideBack || this.initialPath === 'govern';
    return html`
      <div class="wizard-shell">
        ${this.renderStepHeader(
          'Where do you run your agent?',
          'Choose how you manage its configuration.'
        )}

        <div class="wizard-card-grid">
          ${this.renderOptionCard(
            'terminal',
            'On this computer',
            'Use the CLI to find installed agents and choose which ones to configure.',
            () => {
              this.onboardingPath = 'cli';
              this.requestUpdate();
            }
          )}
          ${this.renderOptionCard(
            'plug',
            'In my own application',
            'Set the gateway URL and a private key in your server or SDK.',
            () => this.enterCustomPath()
          )}
          ${
            this.canConnectClaudeOrg
              ? html`<div class="wizard-card-wide" data-option="claude-org">
                  ${this.renderOptionCard(
                    'building',
                    'Managed Claude workspace',
                    'For Claude Team or Enterprise admins. Managed settings apply to every seat in the workspace.',
                    () => {
                      this.dispatchEvent(
                        new CustomEvent('deploy-cancel', {
                          bubbles: true,
                          composed: true,
                        })
                      );
                      const path = consoleHref(
                        '/console/settings/claude-organization'
                      );
                      if (!Router.go(path)) window.location.assign(path);
                    }
                  )}
                </div>`
              : nothing
          }
        </div>

        ${this.renderActions(!hideGovernBack)}
      </div>
    `;
  }

  private renderCliPathState() {
    const installCommand = cliInstallCommand();
    return html`
      <div class="wizard-shell">
        ${this.renderStepHeader(
          'Install the CLI and discover agents',
          `The CLI checks local agent configuration files. Sign in, review the agents it finds and choose which ones to set up.`
        )}

        <div class="command-steps">
          ${this.renderCommandStep(
            'Install the Preloop CLI tool',
            installCommand,
            1
          )}
          ${this.renderCliConnStatus()}
        </div>

        <p class="wizard-copy">
          Full setup updates local configuration, connects tools and supported
          model routes, enables approval hooks and installs a Preloop runner. To
          undo an agent’s setup, run <code>preloop agents offboard</code>
          and select the agent.
        </p>

        ${this.renderActions(!this.hideBack)}
      </div>
    `;
  }

  private renderCliConnStatus() {
    return html`<div class="conn-status">
      <div role="status">
        ${this.cliConnectedAgents.map(
          (agent) =>
            html` <div class="cli-connected-line">
              Registered ·
              <a
                class="cli-connected-link"
                href=${'/console/agents/' + encodeURIComponent(agent.id)}
                >${agent.display_name}</a
              >
            </div>`
        )}
        ${
          this.cliPollingActive
            ? html`<div class="conn-waiting">
                <sl-spinner></sl-spinner>Watching for new registrations…
              </div>`
            : html`<span
                >Automatic checks stopped. Confirm the CLI signed in to this
                workspace and finished setup.</span
              >`
        }
      </div>
      ${this.renderCheckStatus(this.cliPollingActive, () => this.startCliAgentPolling(true))}
      ${
        this.cliConnectedAgents.length > 0
          ? html`
              <p class="wizard-copy">
                Open the agent above to review its sessions. For a tool-only
                setup, ask the agent to list available tools. Model traffic is
                optional.
              </p>
              ${this.canManageTools ? html`<a class="cli-next-link" href="/console/tools?add_server=1">Connect a tool</a>` : nothing}
            `
          : nothing
      }
    </div>`;
  }

  /** A vanished Tools selection must never silently become account access. */
  private get setupBlocked(): boolean {
    return (
      !this.setupAllowed ||
      !this.sameIssuer ||
      !hasPermission(this.setupSession?.permissions, 'manage_own_agents') ||
      this.initialSet !== this.incomingSet ||
      this.initialSetId !== this.incomingId ||
      (!!this.initialSetId && !this.initialSetSlug) ||
      this.initialSetSlug !== this.incomingSlug ||
      (!!this.initialSetSlug && !this.initialSet && !this.canAssignToolSet) ||
      (!!this.initialSetSlug &&
        !this.initialSet &&
        this.choicesReady &&
        !this.customChoicesError &&
        !this.customSets.some((row) => this.matchesInitialSet(row)))
    );
  }

  private get needsSelection(): boolean {
    return this.customSet !== null && !this.assignedSet;
  }

  private get assignmentReady(): boolean {
    return (
      this.isConnected &&
      this.onboardingPath === 'custom' &&
      this.customSubStep !== 'result' &&
      !this.setupBlocked &&
      !!this.customProfile &&
      !this.creatingSet &&
      !this.needsSelection &&
      (!this.customOwner || (this.canAssignToolSet && !!this.selectedOwner)) &&
      (!this.assignedSet || this.canAssignToolSet) &&
      !this.customChoicesLoading &&
      !this.catalogueLoading &&
      !this.customChoicesError &&
      (!this.needsSetAcknowledgement || this.emptySetAccepted)
    );
  }

  private get registrationBlocked(): boolean {
    return this.customBusy || !this.assignmentReady;
  }

  private renderCustomAccess(): unknown {
    if (
      this.setupBlocked ||
      this.customChoicesError ||
      this.needsSelection ||
      (this.customOwner && !this.selectedOwner)
    )
      return nothing;
    const owner = this.selectedOwner;
    return html`<section class="notice info">
      <div class="wizard-section">
        <div>
          <strong>What this allows</strong><br />
          ${owner?.name || 'Current member'} ·
          ${this.assignedSet?.name ?? 'No direct tool set'}.
          ${!this.assignedSet ? 'The agent may use account tools.' : nothing}
          Account rules and inherited limits still apply. The usage choice
          guides setup and does not restrict the key.
          ${hasPermission(this.setupSession?.permissions, 'view_agents') ? nothing : 'Checking activity requires permission to view agents.'}
        </div>
        ${
          this.customUsage === 'models'
            ? nothing
            : html`
                ${this.customBusy ? nothing : mcpModeSelector(this.mcpMode, (mode) => (this.mcpMode = mode))}
                <div role="status">
                  Tool endpoint
                  <code style="overflow-wrap:anywhere"
                    >${mcpEndpoint(this.assignedSet?.slug ?? '', this.mcpMode)}</code
                  >
                </div>
              `
        }
      </div>
    </section>`;
  }

  private renderCustomPathState() {
    // A standalone, unscoped Classic form can show its fields while access loads.
    if (
      this.setupBlocked &&
      (this.setupAllowed !== undefined ||
        this.setupSession ||
        (this.initialSetSlug && !this.initialSet))
    ) {
      if (
        this.setupAllowed === undefined ||
        (this.setupAllowed &&
          this.canAssignToolSet &&
          !this.choicesReady &&
          !this.initialSet)
      )
        return html`<p role="status">Checking access…</p>`;
      return html`<div class="wizard-shell">
        <p role="alert">
          ${
            this.setupAllowed &&
            hasPermission(this.setupSession?.permissions, 'manage_own_agents')
              ? 'The owner or tool set is unavailable. Go back and check your selection.'
              : 'You cannot register a managed agent here. Check your account and permissions.'
          }
        </p>
        ${this.renderActions(!this.hideBack)}
      </div>`;
    }
    return html`
      <div class="wizard-shell">
        ${
          this.customSubStep === 'name'
            ? this.renderCustomNameState()
            : this.customSubStep === 'models'
              ? this.renderCustomModelState()
              : this.renderCustomResultState()
        }
      </div>
    `;
  }

  private renderCustomToolSet() {
    const disabled =
      this.customBusy ||
      this.customChoicesLoading ||
      this.catalogueLoading ||
      this.creatingSet ||
      !!this.customChoicesError;
    return html`
      <div class="wizard-field">
        <sl-select
          label="Tool set"
          .value=${this.assignedSet?.id ?? ''}
          placeholder=${this.customSet === null ? 'No direct assignment' : 'Choose a tool set'}
          ?disabled=${disabled}
          @sl-change=${(event: Event) => {
            const field = event.currentTarget as SlSelect;
            this.selectCustomSet(field.value as string);
            if (
              this.initialPath === 'custom' &&
              this.catalogueLoading &&
              field.matches(':focus-within')
            )
              this.pendingFocus = field;
          }}
        >
          <sl-option value="account">No direct assignment</sl-option>
          ${this.customSets.map((set) => html`<sl-option value=${set.id} ?disabled=${!set.enabled}>${set.name}${set.enabled ? '' : ' (disabled)'}</sl-option>`)}
        </sl-select>
        ${
          this.customSet !== null &&
          !this.assignedSet &&
          !this.customChoicesLoading &&
          !this.customChoicesError
            ? html`<div class="notice warning" role="alert">
                <span>
                  ${this.customSet?.name || this.initialSetSlug || 'The selected tool set'}
                  changed or is unavailable. Choose an enabled set or select “No
                  direct assignment”.
                </span>
                <sl-button size="small" @click=${() => this.loadCustomChoices()}
                  >Retry</sl-button
                >
              </div>`
            : nothing
        }
        <sl-button
          class="field-link"
          variant="text"
          size="small"
          data-create-set
          ?disabled=${disabled}
          ?loading=${this.catalogueLoading}
          @click=${() => this.loadCustomCatalogue(true)}
          >Create tool set</sl-button
        >
        ${
          this.catalogueError
            ? html`<p role="alert">
                Could not load the tool catalogue. You can still select a saved
                set or retry Create tool set.
              </p>`
            : nothing
        }
      </div>
      ${
        this.creatingSet
          ? html`<tool-sets-panel
              create-only
              .tools=${this.customTools ?? []}
              .servers=${this.customServers}
              @tool-set-cancel=${this.cancelSetCreation}
              @tool-set-created=${(event: CustomEvent<ToolSet>) => {
                if (
                  !this.creatingSet ||
                  !(event.target as HTMLElement).isConnected
                )
                  return;
                this.customSets = [...this.customSets, event.detail];
                this.selectCustomSet(event.detail.id);
                this.creatingSet = false;
              }}
            ></tool-sets-panel>`
          : nothing
      }
    `;
  }

  private renderCustomNameState() {
    return html`
      ${this.renderStepHeader(
        'Name the agent',
        'The agent uses its own credential. Its name appears in audit records and approval requests.'
      )}

      <div class="wizard-form">
        ${this.renderError()}
        <sl-input
          label="Agent name"
          name="display_name"
          help-text="The name you will recognise in the console, for example Support triage agent."
          required
          ?disabled=${this.customBusy}
          .value=${this.customDisplayName}
          @sl-input=${(e: Event) => {
            this.customDisplayName = (e.target as HTMLInputElement).value;
            this.emptySetAccepted = false;
          }}
        ></sl-input>

        <sl-select
          label="What will this agent use?"
          name="usage"
          .value=${this.customUsage}
          ?disabled=${this.customBusy}
          @sl-change=${(event: Event) => {
            this.customUsage = (event.target as HTMLSelectElement)
              .value as AgentUsage;
            this.emptySetAccepted = false;
          }}
        >
          <sl-option value="mcp">MCP tools only</sl-option>
          <sl-option value="models">Models only</sl-option>
          <sl-option value="both">MCP tools and models</sl-option>
        </sl-select>
        ${this.setupAllowed && !this.canAssignToolSet && this.customSet !== null ? html`<p role="alert">An account administrator must assign this tool set.</p>` : nothing}
        ${this.customChoicesError ? html`<p role="alert">${this.customChoicesError} <sl-button size="small" @click=${() => this.loadCustomChoices()}>Retry</sl-button></p>` : nothing}
        ${this.customChoicesLoading && !this.customBusy ? html`<p role="status">Checking the assignment…</p>` : nothing}
        ${
          this.canAssignToolSet
            ? html`<sl-select
                  label="Owner"
                  ?disabled=${this.customBusy || this.customChoicesLoading}
                  .value=${this.customOwner || 'current'}
                  placeholder="Choose an owner"
                  @sl-change=${(event: Event) => {
                    const id = (event.target as HTMLSelectElement).value;
                    this.customOwner = id === 'current' ? '' : id;
                    this.emptySetAccepted = false;
                  }}
                >
                  <sl-option value="current">Current member</sl-option>
                  ${this.customOwners.map((owner) => html`<sl-option value=${owner.id}>${owner.name}</sl-option>`)}
                </sl-select>
                ${this.customOwner && !this.selectedOwner ? html`<p role="alert">The selected owner is unavailable. Choose an owner.</p>` : nothing}
                ${this.renderCustomToolSet()}`
            : nothing
        }
        ${
          (this.customUsage !== 'models' || this.needsSetAcknowledgement) &&
          !this.customChoicesLoading
            ? this.renderCustomAccess()
            : nothing
        }
        ${
          this.canAssignToolSet &&
          this.needsSetAcknowledgement &&
          !this.catalogueLoading
            ? html`<sl-checkbox
                data-empty-set
                .checked=${this.emptySetAccepted}
                ?disabled=${this.customBusy}
                @sl-change=${(event: Event) => (this.emptySetAccepted = (event.target as HTMLInputElement).checked)}
                >${
                  this.customTools
                    ? 'I understand the current preview shows zero tools for this set.'
                    : 'I understand the tool count is unavailable and this set may contain no usable tools.'
                }</sl-checkbox
              >`
            : nothing
        }
        <sl-textarea
          label="Description"
          name="description"
          help-text="Optional. One line on what this agent does."
          rows="2"
          ?disabled=${this.customBusy}
          .value=${this.customDescription}
          @sl-input=${(e: Event) => {
            this.customDescription = (e.target as HTMLTextAreaElement).value;
          }}
        ></sl-textarea>

        <sl-input
          label="Tags"
          name="tags"
          help-text="Optional. Space-separated: key=value for pairs, or just key for a label. For example env=prod team=support."
          ?disabled=${this.customBusy}
          .value=${this.customTagsInput}
          @sl-input=${(e: Event) => {
            this.customTagsInput = (e.target as HTMLInputElement).value;
          }}
        ></sl-input>
        ${this.customUsage === 'mcp' ? this.renderCustomSummary([]) : nothing}
      </div>

      ${this.renderActions(
        !this.hideBack,
        html`
          <sl-button
            variant="primary"
            ?loading=${this.customBusy}
            ?disabled=${this.registrationBlocked || !this.customDisplayName.trim()}
            @click=${this.customUsage === 'mcp' ? this.handleCustomRegister : this.handleCustomContinueToModels}
          >
            ${this.customUsage === 'mcp' ? 'Register agent & mint credential' : 'Continue'}
          </sl-button>
        `
      )}
    `;
  }

  private renderCustomModelState() {
    const enabledModels = this.gatewayEnabledModels();
    const hasModels = enabledModels.length > 0;
    const canRegister = !this.registrationBlocked;

    return html`
      ${this.renderStepHeader(
        'Choose allowed models',
        'Select the models this agent can use, or leave this empty to configure them later.'
      )}

      <div class="wizard-form">
        ${this.renderError()}
        ${
          hasModels
            ? html`
                <sl-select
                  label="Allowed models"
                  name="allowed_models"
                  multiple
                  clearable
                  placeholder="Select one or more models"
                  help-text="Choose which models to bind to this agent."
                  ?disabled=${this.customBusy}
                  .value=${this.customSelectedModelIds}
                  @sl-change=${(e: Event) => {
                    const value = (
                      e.target as HTMLSelectElement & {
                        value: string[] | string;
                      }
                    ).value;
                    this.customSelectedModelIds = Array.isArray(value)
                      ? value
                      : [value].filter(Boolean);
                    this.customError = '';
                  }}
                >
                  ${enabledModels.map(
                    (model) => html`
                      <sl-option value=${model.id}>
                        ${model.name} (${this.gatewayAliasForModel(model)})
                      </sl-option>
                    `
                  )}
                </sl-select>
              `
            : html`
                <div class="notice info">
                  <sl-icon name="info-circle"></sl-icon>
                  <span>
                    No gateway-enabled models are configured for this account.
                    You can register the agent now and set its allowed model
                    later.
                  </span>
                </div>
              `
        }
        ${this.renderCustomSummary(enabledModels)} ${this.renderCustomAccess()}
      </div>

      ${this.renderActions(
        !this.hideBack,
        html`
          <sl-button
            variant="primary"
            ?loading=${this.customBusy}
            ?disabled=${!canRegister}
            @click=${this.handleCustomRegister}
          >
            Register agent &amp; mint credential
          </sl-button>
        `
      )}
    `;
  }

  /**
   * What the next click is about to create. Registering mints a credential
   * that is shown once, so the last screen before it states the agent it is
   * about to register rather than asking the user to remember two screens
   * back.
   */
  private renderCustomSummary(enabledModels: AIModel[]) {
    const selected = enabledModels.filter((model) =>
      this.customSelectedModelIds.includes(model.id)
    );
    const tags = Object.entries(this.parseCustomTags()).map(
      ([key, value]) => `${key}=${value}`
    );
    const row = (key: string, value: unknown) => html`
      <div class="wizard-summary-row">
        <span class="wizard-summary-key">${key}</span>
        <span class="wizard-summary-value">${value}</span>
      </div>
    `;
    return html`
      <div class="wizard-summary">
        <div class="wizard-summary-title">
          ${this.assignmentReady || this.customBusy ? 'About to register' : 'Review assignment'}
        </div>
        ${this.workspace ? row('Workspace', this.workspace) : nothing}
        ${row('Agent', this.customDisplayName.trim() || 'Not set')}
        ${
          this.customDescription.trim()
            ? row('Description', this.customDescription.trim())
            : nothing
        }
        ${tags.length > 0 ? row('Tags', tags.join(' ')) : nothing}
        ${row('Owner', this.customOwner ? (this.selectedOwner?.name ?? 'Unavailable') : 'Current member')}
        ${row('Usage', { mcp: 'MCP tools only', models: 'Models only', both: 'MCP tools and models' }[this.customUsage])}
        ${row(
          'Tool set',
          this.customSet === null
            ? 'No direct assignment'
            : this.assignedSet
              ? `${this.assignedSet.name} (${this.assignedSet.slug})`
              : 'Needs review'
        )}
        ${
          this.customUsage === 'mcp'
            ? nothing
            : row(
                'Models',
                selected.length > 0
                  ? selected.map((model) => model.name).join(', ')
                  : 'None selected'
              )
        }
        ${row('Credential', 'One managed agent credential, shown once')}
      </div>
    `;
  }

  private renderKeyCopy(header: boolean): TemplateResult {
    const label = header ? 'Authorization header' : 'Gateway credential';
    const receipt = this.receipt;
    return html`<div class="command-step">
      <div class="command-label">${label}</div>
      <div class="command-row">
        <code class="command-code"
          >${header ? 'Authorization: Bearer ' : ''}••••••••</code
        >
        <sl-button
          size="small"
          data-key
          aria-label=${'Copy ' + label.toLowerCase()}
          @click=${() => {
            if (receipt === this.receipt) void this.copyKey(header);
          }}
          >Copy</sl-button
        >
      </div>
    </div>`;
  }

  private renderCustomResultState() {
    const baseUrl = this.buildGatewayBaseUrl();
    const assigned = this.assignedSet;
    const mcpOnly = this.customUsage === 'mcp';
    const mcpUrl = mcpEndpoint(assigned?.slug ?? '', this.mcpMode);
    const guidance = {
      mcp: 'Call a tool with this key.',
      models: 'Send a model request.',
      both: 'Call a tool or send a model request with this key.',
    }[this.customUsage];
    const waiting = {
      mcp: 'a successful MCP tool call',
      models: 'a successful model request',
      both: 'a successful tool call or model request',
    }[this.customUsage];
    const snippet = mcpOnly
      ? ''
      : gatewayExample(baseUrl, this.customModelAlias);
    const connected = this.customConnState === 'connected';
    const agentId = this.customAgentId;
    const agentUrl = '/console/agents/' + encodeURIComponent(agentId ?? '');
    return html`
      ${this.renderStepHeader(
        this.setupUnavailable
          ? 'Setup unavailable'
          : connected
            ? 'First call seen'
            : 'Agent registered',
        this.setupUnavailable
          ? 'Access or the credential changed. Check the agent in Credentials before continuing.'
          : html`<strong>${this.customDisplayName}</strong> ·
              ${connected ? 'Your application reached the gateway.' : guidance}`
      )}
      ${
        this.customCredentialToken
          ? html`
              <div class="notice warning">
                <sl-icon name="exclamation-triangle"></sl-icon>
                <span
                  >Copy this key now. It disappears after ${waiting} or when you
                  leave. Store it as <code>PRELOOP_GATEWAY_KEY</code> in your
                  server environment.</span
                >
              </div>
            `
          : nothing
      }
      ${
        this.customCredentialToken
          ? html`
              <div class="command-steps">
                ${
                  this.customUsage === 'models'
                    ? nothing
                    : html`
                        ${this.renderCommandStep('MCP URL', mcpUrl)}
                        ${mcpModeSelector(this.mcpMode, (mode) => (this.mcpMode = mode))}
                        ${this.renderKeyCopy(true)}
                      `
                }
                ${this.renderKeyCopy(false)}
                ${this.copyStatus ? html`<span role="status">${this.copyStatus}</span>` : nothing}
                ${
                  this.customUsage === 'models'
                    ? nothing
                    : html`<p class="wizard-copy">
                        <strong>Test a call</strong> · Add the MCP URL and
                        authorization header to your client, then
                        ${this.mcpMode === 'code' ? 'use search and execute to run a read-only query.' : this.mcpMode === 'discovery' ? html`use <code>search_tools</code> to find a tool and <code>call_tool</code> to run it.` : 'call a tool in its tool list.'}
                      </p>`
                }
                ${
                  mcpOnly
                    ? nothing
                    : html` ${this.renderCommandStep('Gateway base URL', baseUrl)}
                        <p class="wizard-copy">
                          ${this.customModelAlias ? nothing : html`<a href=${agentUrl + '?tab=models'} target="_blank" rel="noopener">Configure a model</a> and replace <code>your-model-alias</code>. `}
                          Run this Python example with the OpenAI SDK. It sends
                          one short message without tools. Model charges may
                          apply.
                        </p>
                        <div class="command-step">
                          <div class="command-label">Test request</div>
                          <div class="command-row">
                            <pre class="command-code command-snippet">
${snippet}</pre>
                            <sl-copy-button
                              .value=${snippet}
                              copy-label="Copy test request"
                            ></sl-copy-button>
                          </div>
                        </div>`
                }
              </div>
            `
          : nothing
      }
      ${
        agentId && this.customAssignmentOwner !== undefined
          ? html`<upstream-connections
              .principalId=${agentId}
              .ownerId=${this.customAssignmentOwner}
            ></upstream-connections>`
          : nothing
      }
      ${
        this.customUsage !== 'models'
          ? html`<p class="wizard-copy">
              ${
                hasPermission(this.setupSession?.permissions, 'view_agents')
                  ? this.mcpMode !== 'native'
                    ? 'Searching alone does not verify a call. Check the requested tool’s result in your client.'
                    : 'Check the result in your client.'
                  : 'You may lack permission to verify activity. Check the result in your client.'
              }
            </p>`
          : nothing
      }
      <div class="conn-status">
        ${
          this.setupUnavailable
            ? nothing
            : connected
              ? html`
                  <div class="conn-connected" role="status">
                    <sl-icon name="check-circle"></sl-icon>
                    ${
                      this.confirmedCall === 'both'
                        ? 'Model request and tool call succeeded'
                        : this.confirmedCall === 'models'
                          ? 'Model request succeeded'
                          : 'MCP tool call succeeded'
                    }
                  </div>
                  ${this.canViewSessions && this.confirmedCall !== 'mcp' ? html`<a href=${agentUrl + '?tab=sessions'}>Inspect agent sessions</a>` : nothing}
                  ${!mcpOnly && this.canManageBudgets ? html`<a href=${agentUrl + '?tab=models'}>Review model budgets</a>` : nothing}
                `
              : html`
                  <div class="conn-waiting" role="status">
                    ${
                      this.customPolling
                        ? html`<sl-spinner></sl-spinner>Waiting for ${waiting}…`
                        : this.checkFailed
                          ? 'First use could not be verified. Save the key before leaving.'
                          : 'Automatic checks stopped. Check your setup and try again.'
                    }
                  </div>
                  ${
                    agentId
                      ? html`
                          ${this.canCheckReceipt ? this.renderCheckStatus(this.customPolling, () => this.startFirstDataPolling(agentId)) : nothing}
                          <a
                            href=${setupUrl(agentId)}
                            target="_blank"
                            rel="noopener"
                            >Resume setup in Credentials</a
                          >
                        `
                      : nothing
                  }
                `
        }
      </div>
      ${this.renderActions(
        !connected && !this.setupUnavailable && !this.hideBack,
        html`<sl-button
          variant="primary"
          @click=${() => {
            if (!this.confirmDiscard()) return;
            this.cancelFirstDataPolling();
            this.clearKey();
            this.dispatchEvent(
              new CustomEvent('deploy-wizard-done', {
                bubbles: true,
                composed: true,
              })
            );
          }}
          >Done</sl-button
        >`
      )}
    `;
  }

  /**
   * Create the flow the flow form submitted. A failure is shown on the form,
   * which is still busy until this settles.
   */
  private async createFlowFromForm(e: CustomEvent): Promise<void> {
    const form = e.target as HTMLElement & { formError?: string | null };
    try {
      const newFlow = await createFlow(e.detail.flow);
      this.dispatchEvent(
        new CustomEvent('deploy-flow-success', {
          bubbles: true,
          composed: true,
          detail: { flow: newFlow },
        })
      );
    } catch (error: unknown) {
      form.formError =
        error instanceof Error && error.message
          ? error.message
          : 'Failed to create flow.';
    }
  }

  private renderDeployPathState() {
    const detail = this.deployedDetail;
    if (detail)
      return html`<upstream-connections
          .principalId=${detail.agent.id}
          .ownerId=${detail.agent.owner_user_id ?? null}
        ></upstream-connections>
        <sl-button
          variant="primary"
          @click=${() => this.finishDeployment(detail)}
          >Done</sl-button
        >`;
    if (this.deploySubStep !== 'type' && this.deploySubStep !== 'flow-config') {
      return html`
        <preloop-agent-deployer
          .aiModels=${this.aiModels}
          .computeFeatureEnabled=${this.computeFeatureEnabled}
          .edition=${this.edition}
          .isAdmin=${this.isAdmin}
          .stepOffset=${this.deployerStepOffset()}
          @deploy-agent-success=${this.handleAgentDeploySuccess}
          @deploy-cancel=${this.handleAgentDeployCancel}
        ></preloop-agent-deployer>
      `;
    }

    if (this.deploySubStep === 'flow-config') {
      return html`
        <div class="wizard-shell wide">
          ${this.renderStepHeader(
            'Configure the event-driven flow',
            `Start an agent when an event fires (issue created, webhook) and
             stop it when the run completes.`
          )}
          <div class="wizard-section">
            <preloop-flow-form
              @flow-submit=${(e: CustomEvent) => {
                // Hand the create back so the form's button stays busy until
                // the request settles; a double click must not create two
                // flows.
                e.detail.waitUntil?.(this.createFlowFromForm(e));
              }}
              @flow-cancel=${() => {
                this.deploySubStep = 'type';
              }}
            ></preloop-flow-form>
          </div>
        </div>
      `;
    }

    return html`
      <div class="wizard-shell">
        ${this.renderStepHeader(
          'Deploy a new agent',
          'Choose how the new agent should run.'
        )}

        <div class="wizard-card-grid">
          ${this.renderOptionCard(
            'plug',
            'Connect a custom agent',
            'Give a framework agent an MCP credential and choose its tool set.',
            () => this.enterCustomPath()
          )}
          ${this.renderOptionCard(
            'server',
            'Deploy Persistent Agent',
            'Run a long-lived agent that stays connected and picks up work continuously.',
            () => {
              this.emitIntent('govern');
              this.deploySubStep = 'agent-host';
              this.requestUpdate();
            }
          )}
          ${this.renderOptionCard(
            'diagram-3',
            'Configure Event-Driven Flow',
            'Start an agent when an event fires (issue created, webhook), stop it when the run completes.',
            () => {
              this.emitIntent('flows');
              this.deploySubStep = 'flow-config';
              this.requestUpdate();
            }
          )}
        </div>

        ${this.renderActions(!this.hideBack && this.initialPath !== 'deploy')}
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'preloop-deploy-wizard': PreloopDeployWizard;
  }
}
