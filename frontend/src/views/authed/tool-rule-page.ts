import {
  claimDrafts,
  draftsOutliveSession,
  trackOwnDraft,
  forStorage,
} from '../../services/form-drafts';
import { failureText } from '../../utils/save-failure';
import { visibleLine, visibleText } from '../../utils/visible-text';
import { disclose } from '../../console-motion';
import { routeChoiceLabel } from '../../utils/approval-route-choice';
import { approvalRouteLabel } from '../../utils/approval-route-label';
import { setBuiltinPrefix, toolLabel } from '../../utils/tool-label';
import { canonicalRulesAddress } from '../../components/rule-navigation';
import { pageTitle } from '../../utils/page-title';
import '../../components/builtin-agent-settings';
import '../../components/write-rule';
import '../../components/policy-generate-dialog';
import {
  approvalChoice,
  approvalLabels,
  scopedPrecedence,
  memberDestination,
} from '../../components/rule-caller';
import { request } from '../../components/tool-directory';
import {
  callerIntent,
  takeIntent,
  type CallerIntent,
} from '../../utils/caller-intent';
import { canReviewToolRule } from '../../utils/rule-authority';
import {
  consoleSessionReady,
  currentConsoleSession,
  consoleSessionResolving,
  type ConsoleSession,
} from '../../console-session';
import { isNewConsole } from '../../utils/console-preferences';
import { getConsoleReaderIdentity } from '../../utils/console-auth-identity';
import { consoleHref, legacyConsolePath } from '../../console-route-aliases';
import { LitElement, html, nothing, type TemplateResult } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { live } from 'lit/directives/live.js';
import { repeat } from 'lit/directives/repeat.js';
import { Router, type RouterCommands, type RouterLocation } from '../../router';
import {
  onApiCachesInvalidated,
  createAccessRule,
  getFeatures,
  getMcpServerCatalogEntry,
  type CatalogServer,
  createToolConfiguration,
  updateAccessRule,
  createModelIORule,
  getTools,
  getApprovalWorkflows,
  getMCPServers,
  getApprovalRequest,
  getUserProfile,
  getUsers,
  getTeams,
  getRecentToolCalls,
  getAccountGovernanceDefaults,
  listModelIORules,
  generatePolicy,
  updateModelIORule,
  deleteModelIORule,
  deleteAccessRule,
  fetchWithAuth,
  DuplicateAccessRuleError,
  type AccessRule,
  type GeneratedPolicy,
  type RecentToolCall,
  type ModelIORule,
} from '../../api';
import type { Tool, ApprovalWorkflow } from '../../components/tool-card';
import type { McpDefault } from '../../types';
import { canWriteToolRules, hasPermission } from '../../permissions';
import {
  approvalRuleHref,
  isUnmatchedHookCall,
} from '../../utils/approval-question';
import { visibleApprovalArguments } from '../../utils/approval-identity';
import { CODE_RULE_GUIDANCE, describeCondition } from '../../utils/rule-words';
import {
  operatorWords,
  operatorsFor,
  ruleReturnHref,
  shortValue,
  type ArgumentCondition,
} from '../../utils/rule-page-draft';
import { ruleActionLabel, ruleActionMeta } from '../../utils/rule-actions';
import {
  approvalDestinations,
  joinWords,
} from '../../utils/approval-destinations';
import { formatCallDuration } from '../../utils/duration';
import { REST_API_PREFIX } from '../../api-path';
import {
  blockToForm,
  readSensitiveData,
} from '../../utils/sensitive-data-policy';
import { expressionError } from '../../utils/rule-review';
import { activityCall, journeyId } from '../../utils/rule-source';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import '../../components/approval-workflow-dialog';
import '../../components/code-rule-presets';
import '../../components/code-protection-preview';
import {
  toolMatchStyles,
  toolMatchPreview,
} from '../../components/tool-match-preview';
import '../../components/policy-simulator';
import '../../components/rule-call-preview';
import {
  approvalIntentViewer,
  type IntentViewer,
} from '../../components/approval-intent-setting';
import '../../components/approval-code';
import { requestOutline } from '../../components/approval-request-content';
import {
  argumentInspection,
  argumentLanguage,
} from '../../utils/argument-language';
import { ruleWords } from '../../components/tool-rule-ladder';
import { transitionRules } from '../../utils/rule-motion';
import {
  MODEL_IO_PRESETS,
  detectorFacts,
  buildModelRule,
  loadModelDraft,
  conditionTypeFor,
} from '../../utils/model-rule-options';
import {
  steps,
  initialDraft,
  defaultFields,
  longArgument,
  toolKey,
  sharedPaths,
  classSelection,
  expressionForDraft,
  isToolDecision,
  type Step,
  type Mode,
  type Target,
  type RuleDraft,
  type CallerScope,
  type Decision,
} from '../../utils/rule-journey';
import {
  checkTools,
  checkWorkflow,
  editorIdentity,
  editorProfile,
  readCurrent,
  ReviewChanged,
  reviewedIndex,
  reviewedWrite,
  toolSnapshot,
  uniqueWorkflow,
  writableTools,
} from '../../utils/rule-editor-review';
import type { PolicyProposal } from '../../policy-proposals-api';
import { EditorSession } from '../../utils/editor-session';
import { rulePageStyles } from './tool-rule-page.styles';

const titles: Record<Step, string> = {
  scope: 'What does this rule govern?',
  when: 'When should it apply?',
  decision: 'What happens?',
  check: 'Check your rule',
};
const targets: Record<Target, string> = {
  tool: 'Tools',
  'model.request': 'Model requests',
  'model.response': 'Model responses',
};
const modes: Record<Mode, string> = {
  every: 'Every call',
  conditions: 'Conditions',
  words: 'Describe in words',
  call: 'From a past call',
  expression: 'Expression',
};
const toggle = (keys: string[], key: string): string[] =>
  keys.includes(key) ? keys.filter((k) => k !== key) : [...keys, key];
const valueOf = (event: Event): string =>
  (event.target as HTMLInputElement).value;
const serverName = (t: Tool): string =>
  t.source === 'agent' ? 'Native tools' : t.source_name || 'Built-in';
const apiServer = (t: Tool): string =>
  t.source === 'mcp' ? t.source_name : 'builtin';
const stepFrom = (params: URLSearchParams): Step | undefined =>
  steps.find((step) => step === params.get('step'));

@customElement('tool-rule-page')
export class ToolRulePage extends LitElement {
  static styles = [rulePageStyles, toolMatchStyles];
  @state() private draft = initialDraft();
  @state() private step: Step = 'scope';
  @state() private ready = false;
  @state() private error = '';
  @state() private saving = false;
  @state() private busy = false;
  @state() private search = '';
  @state() private server = '';
  @state() private directory = new Map<string, string>();
  @state() private calls = new Map<string, RecentToolCall[]>();
  @state() private callErrors = new Map<string, string>();
  @state() private groupPage = 0;
  @state() private expandedTool = '';
  @state() private canSimulate = false;
  private inventory: Tool[] = [];
  private byKey = new Map<string, Tool>();
  @state() private workflows: ApprovalWorkflow[] = [];
  private workflowsUnavailable = false;
  @state() private createWorkflow = false;
  @state() private intentViewer?: IntentViewer | null;
  @state() private features: Record<string, boolean | string[]> = {};
  @state() private catalog = new Map<string, CatalogServer | null>();
  private scoped = false;
  private canScope = false;
  private canInspect = false;
  private canDescribe = false;
  private canScopeAgent = false;
  private identity = '';
  private review?: EditorSession;
  private scopedReader?: string | null;
  private releaseScope?: () => void;
  @state() private receipt = '';

  private retire(
    message = 'Your session changed. Reopen the rule to review it.'
  ): void {
    this.review?.dispose();
    this.loadVersion++;
    this.proposalVersion++;
    this.ready = false;
    this.saving = false;
    this.receipt = '';
    this.createWorkflow = false;
    this.error = message;
    window.removeEventListener('beforeunload', this.beforeUnload);
  }

  private current(version: number): boolean {
    if (!this.isConnected || version !== this.loadVersion) return false;
    if (
      this.scoped
        ? this.scopedReader !== getConsoleReaderIdentity()
        : !this.review?.current
    ) {
      this.retire();
      return false;
    }
    return true;
  }

  private bindReview(): void {
    this.intentViewer = null;
    this.review?.dispose();
    this.releaseScope?.();
    if (this.scoped) {
      this.scopedReader = getConsoleReaderIdentity();
      const unbind = currentConsoleSession()?.cache.onDispose(() =>
        this.retire()
      );
      const unsubscribe = onApiCachesInvalidated(() => {
        if (this.scopedReader !== getConsoleReaderIdentity()) this.retire();
      });
      this.releaseScope = () => {
        unbind?.();
        unsubscribe();
      };
    }
    this.proposalVersion++;
    this.generated = undefined;
    this.busy = false;
    this.error = '';
  }

  /** Overrides are owned by their parent. Never post them as account rules. */
  openScoped(
    tool: Tool,
    workflows: ApprovalWorkflow[],
    rule?: AccessRule,
    describe = false
  ): void {
    this.scoped = true;
    this.bindReview();
    this.proposeTools = this.proposeModels = false;
    this.fullProposal = false;
    const version = ++this.loadVersion;
    this.canSimulate = false;
    this.canWorkflows = false;
    void Promise.all([getUserProfile(), getFeatures()])
      .then(([profile, result]) => {
        if (!this.current(version)) return;
        this.intentViewer = approvalIntentViewer(
          profile,
          result.features?.rbac
        );
        this.canWorkflows = hasPermission(
          profile.permissions,
          'manage_approval_routes'
        );
        this.canSimulate =
          result.features?.policy_simulation === true &&
          hasPermission(profile.permissions, 'view_policies');
      })
      .catch(() => {
        // A failed permission read must not leave the setting loading forever.
        if (this.current(version)) this.intentViewer = undefined;
      });
    this.canTools = true;
    this.inventory = [tool];
    this.byKey = new Map([[toolKey(tool), tool]]);
    this.workflows = workflows;
    this.editing = rule;
    this.draft = initialDraft(tool, rule);
    this.draft.workflow ||= workflows.find((w) => w.is_default)?.id || '';
    if (describe) this.draft.mode = 'words';
    this.baseline = this.contents(this.draft);
    this.step = 'when';
    this.ready = true;
    this.fetchCalls();
    void this.updateComplete.then(() => this.focusStep());
  }

  async cancelScoped(): Promise<void> {
    if (this.saving || !(await this.canDiscard())) return;
    this.clearDraft();
    this.dispatchEvent(new CustomEvent('close'));
  }

  private async canDiscard(): Promise<boolean> {
    return (
      !this.dirty ||
      confirmDialog({
        title: 'Discard changes?',
        message: 'Your changes to this rule have not been saved.',
        confirmLabel: 'Discard changes',
        variant: 'danger',
      })
    );
  }

  private async openWorkflow(): Promise<void> {
    const version = this.loadVersion;
    if (this.proposing || !this.canWorkflows || !this.current(version)) return;
    const result = await getFeatures().catch(() => null);
    if (!this.current(version) || this.proposing) return;
    this.features = result?.features || {};
    this.createWorkflow = true;
  }

  private workflowCreated(
    event: CustomEvent<{ workflow: ApprovalWorkflow }>
  ): void {
    if (!this.createWorkflow || this.proposing || !this.canWorkflows) return;
    this.createWorkflow = false;
    const workflow = event.detail.workflow;
    if (!workflow) return;
    this.workflows = [
      ...this.workflows.filter((w) => w.id !== workflow.id),
      workflow,
    ];
    this.patch({ workflow: workflow.id });
    this.dispatchEvent(new CustomEvent('workflow-created'));
  }

  private get entry(): CatalogServer | null {
    const [tool] = this.tools;
    return tool?.source_id && this.tools.length === 1
      ? this.catalog.get(tool.source_id) || null
      : null;
  }

  private models: ModelIORule[] = [];
  @state() private canWorkflows = false;
  private canTools = false;
  private proposeTools = false;
  private proposeModels = false;
  private toolHelp = '';
  private intent?: CallerIntent;
  private selfName = '';
  private get proposing(): boolean {
    return this.model ? this.proposeModels : this.proposeTools;
  }
  private get reviewer(): string {
    if (this.model) return 'A rule manager';
    return this.draft.caller && !this.fullProposal
      ? 'A different account owner'
      : 'A different rule manager';
  }
  private fullProposal = false;
  private canModels = false;
  private mcpDefault: McpDefault | null = null;
  private nativeDefault: boolean | null = null;
  private back = '/console/tools';
  private editing?: AccessRule;
  private anchor?: AccessRule;
  private pinned?: RecentToolCall;
  private duplicateNames = new Set<string>();
  private loadingCalls = new Set<string>();
  private loadVersion = 0;
  private proposalVersion = 0;
  private session = '';
  private storedModel?: ModelIORule;
  private baseline = '';
  private duplicate?: DuplicateAccessRuleError;
  @state() private classifiers: string[] = [];
  @state() private generated?: GeneratedPolicy;

  private beforeUnload = (event: BeforeUnloadEvent): void => {
    event.preventDefault();
    event.returnValue = true;
  };

  private get dirty(): boolean {
    return (
      this.ready &&
      !!this.baseline &&
      this.baseline !== this.contents(this.draft)
    );
  }

  private contents(draft: RuleDraft): string {
    return JSON.stringify({ ...draft, reached: 0 });
  }

  async onBeforeLeave(location: RouterLocation, commands: RouterCommands) {
    if (this.saving) return commands.prevent();
    // The session ended: the same person can go on after signing in.
    if (draftsOutliveSession()) return;
    if (
      legacyConsolePath(location.pathname) === '/console/rule-editor' &&
      journeyId(location.searchParams) === this.session
    )
      return;
    if (!(await this.canDiscard())) return commands.prevent();
    this.clearDraft();
  }

  private clearDraft(): void {
    this.baseline = '';
    window.removeEventListener('beforeunload', this.beforeUnload);
    if (this.scoped) return;
    try {
      sessionStorage.removeItem(this.storageKey);
    } catch {
      /* Storage is optional. */
    }
  }

  private finish(message: string): void {
    this.clearDraft();
    this.saving = false;
    showToast(message, 'success');
    Router.go(this.back);
  }

  private async removeRule(): Promise<void> {
    const version = this.loadVersion;
    const id = this.editing?.id || this.storedModel?.id;
    if (
      !id ||
      !this.ready ||
      this.receipt ||
      this.saving ||
      !(await confirmDialog({
        title: this.proposing ? 'Propose removal' : 'Delete rule',
        message: this.proposing
          ? 'This rule will stay active until a rule manager approves its removal.'
          : 'Delete this rule? This cannot be undone.',
        confirmLabel: this.proposing ? 'Propose removal' : 'Delete rule',
        variant: 'danger',
      }))
    )
      return;
    if (!this.current(version) || this.saving || this.receipt) return;
    this.saving = true;
    try {
      if (!(await this.verifyReview(version, true))) return;
      if (!this.current(version)) return;
      if (this.proposing) {
        await this.submitProposal(version, true);
        return;
      }
      if (this.editing) await deleteAccessRule(id, reviewedWrite);
      else await deleteModelIORule(id, reviewedWrite);
      if (await this.verified(version)) this.finish('Rule deleted.');
    } catch (error) {
      if (!this.current(version)) return;
      if (error instanceof ReviewChanged) this.retire(error.message);
      else this.error = (error as Error).message;
    } finally {
      if (this.current(version)) this.saving = false;
    }
  }

  private storageKey = '';
  private untrack?: () => void;
  private storageWarning = '';
  private params = new URLSearchParams();
  @state() private builtin = false;

  @state() private editorSession?: ConsoleSession;
  @state() private editorAddress = '';
  async onAfterEnter(location: RouterLocation): Promise<void> {
    this.params = location.searchParams;
    if (consoleSessionResolving()) await consoleSessionReady();
    const frame = currentConsoleSession();
    this.builtin =
      isNewConsole() && this.params.get('builtin') === 'preloop_agent';
    if (frame?.enabled && isNewConsole() && this.isConnected) {
      canonicalRulesAddress();
      document.title = pageTitle(
        this.params.has('from_approval') || this.params.has('fromCase')
          ? 'Create a rule from this call'
          : 'Rule editor'
      );
    }
    if (this.builtin) {
      this.review?.dispose();
      ++this.loadVersion;
      this.ready = false;
      return;
    }
    this.editorSession = undefined;
    if (
      frame?.enabled &&
      isNewConsole() &&
      !this.scoped &&
      (this.params.has('from_approval') ||
        this.params.has('fromCase') ||
        (!this.params.has('model') &&
          !this.params.has('from_activity') &&
          this.params.get('editor') !== 'advanced' &&
          !this.params.getAll('intent').includes('propose')))
    ) {
      this.review?.dispose();
      ++this.loadVersion;
      this.ready = false;
      this.editorSession = frame;
      this.editorAddress = window.location.href;
      return;
    }
    const session = journeyId(this.params);
    const step = stepFrom(this.params);
    if (this.ready && this.session === session) {
      if (this.saving || !this.current(this.loadVersion) || this.receipt)
        return;
      void this.changeStep(
        step ||
          (this.pinned
            ? this.draft.fields.length
              ? 'decision'
              : 'when'
            : 'scope')
      );
      return;
    }
    this.session = session;
    void this.load();
  }

  disconnectedCallback(): void {
    this.review?.dispose();
    this.releaseScope?.();
    this.untrack?.();
    this.untrack = undefined;
    this.ready = false;
    window.removeEventListener('beforeunload', this.beforeUnload);
    this.loadVersion++;
    this.proposalVersion++;
    super.disconnectedCallback();
  }

  private async load(renewed = false): Promise<void> {
    const version = ++this.loadVersion;
    this.untrack ??= trackOwnDraft(() => this.storageKey);
    this.bindReview();
    const cache = currentConsoleSession()?.cache;
    this.ready = false;
    this.saving = false;
    this.receipt = '';
    this.review = new EditorSession(
      async (review) => {
        if (!this.ready) {
          // Supersede an unfinished load before it can expose old controls.
          void this.load(true);
          return true;
        }
        const profile = await editorProfile();
        return (
          review.matches(profile) && editorIdentity(profile) === this.identity
        );
      },
      () => this.retire()
    );
    this.identity = '';
    this.canWorkflows = false;
    this.createWorkflow = false;
    this.inventory = [];
    this.byKey.clear();
    this.catalog.clear();
    this.workflows = [];
    this.workflowsUnavailable = false;
    this.expandedTool = '';
    this.canSimulate = false;
    this.baseline = '';
    this.storedModel = undefined;
    this.duplicate = undefined;
    this.search = '';
    this.server = this.params.get('server') || '';
    this.storageWarning = '';
    this.classifiers = [];
    this.pinned = undefined;
    this.anchor = undefined;
    this.editing = undefined;
    this.calls = new Map();
    this.callErrors = new Map();
    this.loadingCalls.clear();
    const params = this.params;
    const approvalId = params.get('from_approval');
    const name = params.get('tool');
    const activityId = params.get('from_activity');
    const modelId = params.get('model');
    const caller = params.get('caller');
    this.intent = takeIntent(params.get('draft'));
    const ruleId = params.get('rule');
    const reopen = params.get('reopen');
    this.back = approvalId
      ? consoleHref('/console/approvals')
      : consoleHref(ruleReturnHref(params));
    try {
      const [profile, features] = await Promise.all([
        editorProfile(),
        getFeatures().catch(() => null),
      ]);
      if (!this.current(version)) return;
      if (renewed && !this.review.matches(profile)) {
        this.retire();
        return;
      }
      if (
        profile.permissions === undefined &&
        (!features || features.features?.rbac === true)
      )
        throw new Error('Your current permissions are unavailable.');
      if (
        cache &&
        (profile.id !== cache.scope.effectivePerson ||
          profile.account_id !== cache.scope.account ||
          (profile.person_id ?? profile.id) !== cache.scope.person)
      ) {
        this.retire();
        return;
      }
      setBuiltinPrefix(profile.prefix_builtin_tools === true);
      this.intentViewer = approvalIntentViewer(
        profile,
        features?.features?.rbac
      );
      this.identity = editorIdentity(profile);
      this.selfName = profile.full_name || profile.username || 'you';
      this.canScope = canReviewToolRule(profile.permissions);
      this.canInspect = hasPermission(profile.permissions, 'manage_account');
      this.canScopeAgent =
        hasPermission(profile.permissions, 'view_agents') &&
        hasPermission(profile.permissions, 'manage_own_agents');
      this.canSimulate =
        features?.features?.policy_simulation === true &&
        hasPermission(profile.permissions, 'view_policies');
      this.canWorkflows = hasPermission(
        profile.permissions,
        'manage_approval_routes'
      );
      const canRead = hasPermission(profile.permissions, 'view_policies');
      const readTools = hasPermission(profile.permissions, 'view_tools');
      this.canDescribe = this.canScope && canRead && readTools;
      const proposals = features?.features?.rbac === true && canRead;
      const managePolicies = hasPermission(
        profile.permissions,
        'manage_policies'
      );
      this.proposeModels = proposals && !managePolicies;
      this.proposeTools = proposals && readTools && !this.canScope;
      const missing = [
        !managePolicies && 'Change rules (manage_policies)',
        !hasPermission(profile.permissions, 'manage_tools') &&
          'Manage tools (manage_tools)',
        !hasPermission(profile.permissions, 'view_approvals') &&
          'View requests (view_approvals)',
      ].filter(Boolean);
      this.toolHelp =
        !readTools && !this.canScope
          ? 'Tools require View tools (view_tools).'
          : missing.length
            ? 'To edit tool rules directly, ask for ' +
              missing.join(' and ') +
              '.'
            : '';
      this.fullProposal =
        this.proposeTools &&
        hasPermission(profile.permissions, 'propose_rule_changes');
      if (this.fullProposal) this.canScopeAgent = true;
      // A proposal link must never become a direct edit after a role change.
      const proposalLink = params.getAll('intent').includes('propose');
      if (
        proposalLink &&
        !(modelId || !readTools ? this.proposeModels : this.proposeTools)
      )
        throw new Error(
          'Proposal access changed. Reopen Rules to check your access.'
        );
      if (this.proposeTools) this.canWorkflows = false;
      this.canTools =
        this.proposeTools || canWriteToolRules(profile.permissions);
      this.canModels =
        this.proposeModels || (!proposalLink && managePolicies && canRead);
      if (params.has('caller')) {
        if (
          !caller ||
          !['member', 'agent', 'client', 'me'].includes(caller) ||
          modelId ||
          ruleId ||
          approvalId ||
          activityId
        )
          throw new Error('Invalid scoped rule link.');
        if (!this.canTools)
          throw new Error(
            'Scoped rules require View tools (view_tools) and View rules (view_policies).'
          );
        if (
          (caller === 'client' || caller === 'agent') &&
          this.proposeTools &&
          !this.fullProposal
        )
          throw new Error(
            'Proposing a rule for this caller requires Propose rule changes (propose_rule_changes).'
          );
        if (caller === 'agent' && !this.canScopeAgent)
          throw new Error(
            'Agent rules require View agents (view_agents) and Manage own agents (manage_own_agents).'
          );
        this.canModels = false;
      }
      if (
        [
          'caller',
          'reopen',
          'from_approval',
          'from_activity',
          'model',
          'rule',
          'tool',
          'source',
        ].some((key) => params.getAll(key).length > 1) ||
        [approvalId, activityId, modelId, name].filter(Boolean).length > 1 ||
        (ruleId && !name && !reopen) ||
        (params.has('reopen') &&
          (!reopen ||
            !proposalLink ||
            !ruleId ||
            name ||
            modelId ||
            activityId ||
            approvalId ||
            !this.proposeTools))
      )
        throw new Error('Invalid rule link.');
      if (
        (modelId && !this.canModels) ||
        (!this.canTools &&
          (name || approvalId || activityId || !this.canModels))
      )
        throw new Error(
          modelId
            ? 'You need permission to view and manage rules.'
            : 'You need permission to manage tools.'
        );
      let proposed: PolicyProposal['reopen_rule'];
      if (reopen) {
        const [own] = await readCurrent<PolicyProposal[]>(
          '/policies/proposals/mine?proposal=' + encodeURIComponent(reopen)
        );
        if (!this.current(version)) return;
        proposed = own?.reopen_rule;
        if (own?.id !== reopen || !proposed || proposed.rule_id !== ruleId)
          throw new Error('This proposal is no longer available to reopen.');
      }
      const allowModelFallback =
        this.proposeTools &&
        !caller &&
        !reopen &&
        !name &&
        !approvalId &&
        !activityId &&
        !modelId;
      let inventoryFailed = false;
      const [tools, servers, workflowList, defaults, request, models] =
        await Promise.all([
          this.canTools && !modelId
            ? (reopen
                ? readCurrent<Tool[]>('/tools')
                : (getTools() as Promise<Tool[]>)
              ).catch((error) => {
                if (!allowModelFallback) throw error;
                inventoryFailed = true;
                return [];
              })
            : [],
          this.canTools &&
          !modelId &&
          (!this.proposeTools ||
            hasPermission(profile.permissions, 'view_mcp_servers'))
            ? getMCPServers().catch((error) => {
                if (this.proposeTools) return [];
                throw error;
              })
            : [],
          hasPermission(profile.permissions, 'view_approvals')
            ? getApprovalWorkflows().catch(() => null)
            : null,
          this.canTools && !modelId
            ? getAccountGovernanceDefaults().catch(() => null)
            : null,
          approvalId
            ? getApprovalRequest(encodeURIComponent(approvalId))
            : null,
          this.canModels && !ruleId && !approvalId && !activityId
            ? listModelIORules()
            : [],
        ]);
      if (!this.current(version)) return;
      this.workflowsUnavailable = !Array.isArray(workflowList);
      const flows: ApprovalWorkflow[] = Array.isArray(workflowList)
        ? workflowList
        : [];
      // Only non-approval model work is independent of this read for direct
      // writers. Never turn a refused tool link into a different target.
      if (this.workflowsUnavailable && !this.proposeTools && this.canTools) {
        if (name || approvalId || activityId || !this.canModels)
          throw new Error(
            'Approval routes are unavailable. Reopen the rule to try again.'
          );
        this.canTools = false;
      }
      if (inventoryFailed) {
        this.canTools = false;
        this.storageWarning = this.proposeModels
          ? 'Tools are unavailable. You can still propose a model rule.'
          : 'Tools are unavailable. You can still edit model rules.';
      }
      if (modelId && models.filter((m) => m.id === modelId).length !== 1)
        throw new Error('The model rule is no longer available.');
      this.storedModel = models.find((m) => m.id === modelId);
      if (
        this.workflowsUnavailable &&
        !this.proposeModels &&
        this.storedModel?.conditions.some(
          (c) => c.action === 'require_approval'
        )
      )
        throw new Error(
          'This rule requires approval. Reopen it when you can verify the route.'
        );
      this.workflows = flows;
      this.models = models;
      this.mcpDefault = defaults?.mcp_default ?? null;
      this.nativeDefault = defaults
        ? defaults.defaults.native_tool_approvals !== 'off'
        : null;
      this.directory = new Map([[profile.id, 'You']]);
      void this.loadDirectory(profile.permissions, version);
      const seen = new Set<string>();
      this.duplicateNames.clear();
      for (const tool of tools) {
        if (seen.has(tool.name)) this.duplicateNames.add(tool.name);
        seen.add(tool.name);
      }
      this.inventory = writableTools(tools, servers).filter(
        (tool) =>
          (ruleId && !this.proposeTools
            ? true
            : !tool.missing_tool &&
              !tool.shadowed &&
              tool.is_supported !== false) &&
          (!ruleId ||
            [...(tool.access_rules || []), ...(tool.caller_rules || [])].filter(
              (r) => r.id === ruleId
            ).length === 1) &&
          (!this.proposeTools ||
            (tool.source !== 'http' &&
              !(
                tool.source === 'mcp' &&
                ['builtin', 'agent', 'mcp', 'http'].includes(
                  tool.source_name.toLowerCase()
                )
              )))
      );
      this.byKey = new Map(this.inventory.map((t) => [toolKey(t), t]));
      const matches = this.inventory.filter((t) =>
        request
          ? t.name === (request.called_name ?? request.tool_name) &&
            (!isUnmatchedHookCall(request) || t.source === 'agent') &&
            (request.tool_configuration_id
              ? t.config_id === request.tool_configuration_id
              : !request.server_name || t.source_name === request.server_name)
          : proposed
            ? proposed.ids[0] ===
              (t.source_id || t.source) + '/' + (t.upstream_name || t.name)
            : t.name === name &&
              (t.source_id || t.source) === params.get('source')
      );
      const activity = activityId
        ? await activityCall(activityId, this.inventory)
        : undefined;
      if (!this.current(version)) return;
      const tool =
        activity?.tool || (matches.length === 1 ? matches[0] : undefined);
      if ((name || approvalId || ruleId) && !tool)
        throw new Error('The original tool is unavailable or read-only.');
      this.editing =
        tool?.access_rules?.find((r) => r.id === ruleId) ??
        tool?.caller_rules?.find((r) => r.id === ruleId);
      if (ruleId && !this.editing)
        throw new Error('The rule is no longer available.');
      const draft = initialDraft(tool, this.editing);
      draft.caller = this.editing?.caller;
      if (this.editing?.member_decides) draft.workflow = 'member';
      if (proposed) {
        const current = this.editing;
        const scope = current?.caller;
        if (
          !scope ||
          !current.rule_revision ||
          proposed[`${scope.kind}_id`] !== scope.id ||
          (!this.fullProposal &&
            (scope.kind !== 'member' || scope.id !== profile.id))
        )
          throw new Error('The caller rule is no longer available.');
        Object.assign(
          draft,
          initialDraft(tool, {
            ...current,
            action: proposed.action,
            condition_expression: proposed.condition_expression,
            description: proposed.description,
            is_enabled: proposed.is_enabled,
            approval_behavior: proposed.approval_behavior,
            approval_workflow_id: proposed.workflow_id,
          })
        );
        draft.workflow = proposed.member_decides
          ? 'member'
          : proposed.workflow_id || '';
      }
      if (caller) {
        draft.caller =
          caller === 'me'
            ? { kind: 'member', id: profile.id, label: 'Me' }
            : {
                kind:
                  caller === 'agent' || caller === 'client' ? caller : 'member',
                id: '',
                label: '',
              };
        if (this.intent) {
          const { action, prompt, server, tool: toolName } = this.intent;
          draft.action = action;
          const tokens = prompt.toLowerCase().split(/[^a-z0-9_.-]+/);
          const matches = this.inventory.filter(
            (t) =>
              (!server || t.source_name === server) &&
              (toolName
                ? t.name === toolName
                : tokens.includes(t.name.toLowerCase()))
          );
          if (toolName && matches.length !== 1)
            throw new Error('The original tool is unavailable or ambiguous.');
          if (matches.length === 1) draft.keys = [toolKey(matches[0])];
          if (server) {
            const ids = new Set(
              this.inventory
                .filter((t) => t.source_name === server)
                .map((t) => t.source_id)
            );
            if (ids.size !== 1)
              throw new Error(
                'The original server is unavailable or ambiguous.'
              );
            this.server = [...ids][0] || '';
          }
        }
      }
      if (!this.canTools) draft.target = 'model.request';
      const guarding =
        params.get('detector') === 'classifier' && !this.storedModel && !tool;
      if (guarding)
        Object.assign(draft, {
          target: 'model.request',
          modelMode: 'conditions',
          modelExpression: 'classifier.flagged == true',
          detectors: { classifier: { name: '' } },
          reached: 1,
        });
      if (this.storedModel) {
        const flow = uniqueWorkflow(flows, this.storedModel.approval_workflow);
        Object.assign(draft, loadModelDraft(this.storedModel, flow?.id || ''));
      }
      if (activity)
        this.pinned = { arguments: activity.args, event_id: activityId };
      if (request) {
        if (!approvalRuleHref(request))
          throw new Error('The original arguments are unavailable.');
        const context = request.rule_context;
        if (
          context?.source === 'tool_access_rule' ||
          context?.source === 'rule_evaluation_error'
        ) {
          this.anchor = tool?.access_rules?.find(
            (r) => r.id === context.rule_id && r.is_enabled
          );
          if (
            !this.anchor ||
            (context.source === 'tool_access_rule' &&
              this.anchor.action !== 'require_approval')
          )
            throw new Error('The original approval rule has changed.');
        }
        this.pinned = {
          arguments: visibleApprovalArguments(request.tool_args),
          event_id: 'approval',
          inspection: argumentInspection(context),
        };
        draft.workflow = request.approval_workflow_id || draft.workflow;
      }
      if (this.pinned) {
        draft.callId = this.pinned.event_id!;
        draft.fields =
          approvalId && params.get('select_arguments') === 'none'
            ? []
            : defaultFields(this.pinned.arguments);
        draft.mode = Object.keys(this.pinned.arguments).length
          ? 'call'
          : 'every';
        draft.reached = 2;
      }
      if (!proposed && !this.storedModel && !this.editing?.approval_workflow_id)
        draft.workflow ||= flows.find((w) => w.is_default)?.id || '';
      this.storageKey = [
        'preloop.rule.v3',
        this.proposeModels
          ? 'proposal'
          : this.proposeTools
            ? 'mixed'
            : 'direct',
        profile.account_id,
        profile.id,
        this.session,
        tool && toolKey(tool),
        ruleId,
      ].join(':');
      let saved: RuleDraft | undefined;
      try {
        const raw = sessionStorage.getItem(this.storageKey);
        if (raw) {
          const recovery = JSON.parse(raw);
          if (recovery.review === this.reviewKey(recovery.draft)) {
            saved = recovery.draft;
            if (recovery.leftOut)
              this.storageWarning =
                'Your draft is back. Passwords and keys are never kept. Enter them again.';
          } else
            this.storageWarning =
              'The saved draft is out of date. Review the current rule.';
        }
      } catch {
        this.storageWarning = 'Draft recovery is unavailable in this tab.';
      }
      this.baseline = this.contents(draft);
      if (
        saved &&
        (saved.target === 'tool'
          ? !this.canTools ||
            modelId ||
            ((this.editing || this.pinned) &&
              JSON.stringify(saved.keys) !== JSON.stringify(draft.keys))
          : !this.canModels ||
            ruleId ||
            this.pinned ||
            (modelId && saved.modelId !== modelId))
      )
        saved = undefined;
      if (
        caller &&
        (!saved?.caller ||
          saved.caller.kind !== draft.caller?.kind ||
          (caller === 'me' && saved.caller.id !== profile.id))
      )
        saved = undefined;
      this.draft = saved || draft;
      if (this.editing) this.draft.caller = this.editing.caller;
      if (this.draft.target === 'model.request')
        void this.loadClassifiers(version);
      this.groupPage = 0;
      this.step =
        stepFrom(params) ||
        (this.pinned
          ? draft.mode === 'call' && !draft.fields.length
            ? 'when'
            : 'decision'
          : tool || modelId
            ? 'when'
            : 'scope');
      this.draft.reached = Math.max(
        this.draft.reached,
        steps.indexOf(this.step)
      );
      this.ready = true;
      if (saved) this.persist();
      this.fetchCalls();
      await this.updateComplete;
      this.focusStep();
      window.dispatchEvent(
        new CustomEvent('rule-page-mounted', {
          detail: this.renderRoot.querySelector('main'),
        })
      );
    } catch (error) {
      if (version === this.loadVersion) this.error = (error as Error).message;
    }
  }
  private async loadClassifiers(version: number): Promise<void> {
    try {
      const res = await fetchWithAuth(
        REST_API_PREFIX + '/policies/export?format=yaml'
      );
      if (!res.ok) return;
      const yaml = await res.text();
      if (version === this.loadVersion)
        this.classifiers = blockToForm(readSensitiveData(yaml))
          .classifiers.map((c) => c.name)
          .filter(Boolean);
      const { classifier } = this.draft.detectors;
      // One classifier is no choice to make.
      if (
        version === this.loadVersion &&
        this.params.get('detector') === 'classifier' &&
        this.classifiers.length === 1 &&
        classifier?.name === ''
      )
        this.draft = {
          ...this.draft,
          detectors: {
            ...this.draft.detectors,
            classifier: { name: this.classifiers[0] },
          },
        };
    } catch {
      /* Classifiers are optional. Retain any stored selection. */
    }
  }

  private async loadDirectory(
    permissions: string[] | null | undefined,
    version: number
  ): Promise<void> {
    const moreUsers = this.workflows.some((w) =>
      w.approver_user_ids?.some((id) => !this.directory.has(id))
    );
    const moreTeams = this.workflows.some((w) => w.approver_team_ids?.length);
    const [users, teams] = await Promise.all([
      moreUsers && hasPermission(permissions, 'view_users')
        ? getUsers().catch(() => null)
        : null,
      moreTeams && hasPermission(permissions, 'view_teams')
        ? getTeams().catch(() => null)
        : null,
    ]);
    if (version !== this.loadVersion) return;
    const names = new Map(this.directory);
    for (const user of users?.users || [])
      if (!names.has(user.id))
        names.set(
          user.id,
          user.full_name || user.username || 'Assigned approver'
        );
    for (const team of teams?.teams || []) names.set(team.id, team.name);
    this.directory = names;
  }
  private workflowFacts(w: ApprovalWorkflow): {
    people: string;
    channel: string;
    limit: string;
  } {
    const people = (w.approver_user_ids || []).map(
      (id) => this.directory.get(id) || 'Assigned approver'
    );
    const teams = (w.approver_team_ids || []).map(
      (id) => this.directory.get(id) || 'Assigned team'
    );
    const destinations = approvalDestinations(w);
    if (w.approval_type === 'webhook' && !destinations.includes('a webhook'))
      destinations.push('a webhook');
    return {
      people:
        w.approval_type === 'ai_driven'
          ? 'AI reviewer'
          : joinWords([...people, ...teams]) ||
            w.user ||
            'Eligible account approvers',
      channel: joinWords(destinations) + (w.channel ? ' · ' + w.channel : ''),
      limit: w.timeout_seconds
        ? formatCallDuration(w.timeout_seconds * 1000)
        : 'Route default',
    };
  }
  private get tools(): Tool[] {
    return this.draft.keys.flatMap((key) => this.byKey.get(key) || []);
  }
  private get paths() {
    return sharedPaths(this.tools);
  }
  private get model(): boolean {
    return this.draft.target !== 'tool';
  }
  private get workflow(): ApprovalWorkflow | undefined {
    const flow = this.workflows.find((w) => w.id === this.draft.workflow);
    return flow && uniqueWorkflow(this.workflows, flow.name) === flow
      ? flow
      : undefined;
  }
  private get groups(): Tool[] {
    return this.tools.slice(this.groupPage * 3, this.groupPage * 3 + 3);
  }
  private samples(tool: Tool): RecentToolCall[] {
    const calls = this.calls.get(toolKey(tool)) || [];
    return this.pinned
      ? [
          this.pinned,
          ...calls.filter((c) => c.event_id !== this.pinned?.event_id),
        ]
      : calls;
  }
  private get call(): RecentToolCall | undefined {
    const tool = this.tools[0];
    return tool && this.draft.callId
      ? this.samples(tool).find((c) => c.event_id === this.draft.callId)
      : undefined;
  }
  private fetchCalls(): void {
    if (this.model || this.step === 'scope') return;
    const version = this.loadVersion;
    for (const tool of this.groups) {
      const key = toolKey(tool);
      const server = tool.source_id;
      if (tool.source === 'mcp' && server && !this.catalog.has(server)) {
        this.catalog.set(server, null);
        void getMcpServerCatalogEntry(server)
          .then((entry) => {
            if (this.loadVersion === version)
              this.catalog = new Map(this.catalog).set(server, entry);
          })
          .catch(() => {
            /* Hints are optional. */
          });
      }
      if (this.calls.has(key) || this.loadingCalls.has(key)) continue;
      if (tool.missing_tool || this.duplicateNames.has(tool.name)) {
        this.callErrors = new Map(this.callErrors).set(
          key,
          'Recorded calls cannot distinguish tools with this name.'
        );
        continue;
      }
      this.loadingCalls.add(key);
      void getRecentToolCalls(tool.name, { recorded: true })
        .then((calls) => {
          if (version === this.loadVersion)
            this.calls = new Map(this.calls).set(key, calls);
        })
        .catch((error) => {
          if (version === this.loadVersion)
            this.callErrors = new Map(this.callErrors).set(key, error.message);
        })
        .finally(() => this.loadingCalls.delete(key));
    }
  }
  private reviewKey(draft: RuleDraft): string {
    const seen = [
      this.identity,
      this.anchor?.id,
      draft.target === 'tool'
        ? draft.keys.map((key) => {
            const tool = this.byKey.get(key);
            return tool && JSON.parse(toolSnapshot(tool));
          })
        : this.storedModel,
      this.workflows.find((flow) => flow.id === draft.workflow)?.name,
    ];
    // Saved conditions are stored with the draft, so they are filtered too.
    return JSON.stringify(forStorage(seen).data);
  }

  private persist(): void {
    if (this.dirty) window.addEventListener('beforeunload', this.beforeUnload);
    else window.removeEventListener('beforeunload', this.beforeUnload);
    if (this.scoped) return;
    try {
      if (!this.dirty) {
        sessionStorage.removeItem(this.storageKey);
        return;
      }
      claimDrafts();
      const { data, leftOut } = forStorage(this.draft);
      sessionStorage.setItem(
        this.storageKey,
        JSON.stringify({
          draft: data,
          leftOut,
          review: this.reviewKey(this.draft),
        })
      );
    } catch {
      this.storageWarning =
        'This browser cannot restore your draft after reload.';
    }
  }
  private patch(change: Partial<RuleDraft>): void {
    if (this.saving || !this.ready || this.receipt) return;
    this.error = '';
    this.proposalVersion++;
    this.busy = false;
    this.duplicate = undefined;
    if (change.keys || change.words !== undefined || change.target) {
      this.generated = undefined;
      change.proposed = undefined;
      change.proposedAction = undefined;
      change.proposedWorkflow = undefined;
      change.proposedWriteWarning = undefined;
      change.proposalScope = undefined;
      change.checks = [];
      change.warnings = [];
    }
    if (change.keys) {
      this.groupPage = 0;
      this.expandedTool = '';
    }
    if (change.target && change.target !== 'tool') change.caller = undefined;
    if (
      'caller' in change &&
      change.caller?.kind !== 'member' &&
      this.draft.workflow === 'member'
    )
      change.workflow = '';
    if (change.target === 'tool' && !isToolDecision(this.draft.action))
      change.action = 'deny';
    if (
      change.target === 'model.request' &&
      this.draft.target !== change.target
    )
      void this.loadClassifiers(this.loadVersion);
    if (change.target === 'model.response') {
      change.detectors = { ...this.draft.detectors, classifier: undefined };
      change.rewrite = false;
    }
    this.draft = { ...this.draft, ...change };
    this.persist();
  }
  private get expression(): string | null {
    const d = this.draft;
    if (this.editing && !this.model) {
      const base = initialDraft(this.tools[0], this.editing);
      if (
        base.mode === d.mode &&
        base.join === d.join &&
        base.expression === d.expression &&
        JSON.stringify(base.rows) === JSON.stringify(d.rows)
      )
        return this.editing.condition_expression;
    }
    return expressionForDraft(d, this.tools, this.call);
  }
  private problem(step: Step): string {
    const d = this.draft;
    if (step === 'scope') {
      if (this.model)
        return this.canModels && !this.editing && !this.pinned
          ? ''
          : 'Model rules are unavailable.';
      if (this.params.has('caller') && !d.caller) return 'Choose a caller.';
      if (d.caller) {
        if (!d.caller.id) return 'Choose a caller.';
        if (
          (this.proposing
            ? !this.fullProposal && d.caller.kind !== 'member'
            : !this.canScope) ||
          (this.editing && !this.editing.caller) ||
          (d.caller.kind === 'agent' && !this.canScopeAgent)
        )
          return 'Caller scope is unavailable.';
        if (
          d.caller.kind === 'client' &&
          this.tools.some((tool) => tool.source === 'agent')
        )
          return 'Connected MCP clients cannot call native tools.';
      }
      if (!this.canTools || !d.keys.length) return 'Choose at least one tool.';
      if (this.proposing && d.keys.length > 100)
        return 'Select up to 100 tools per proposal.';
      if (this.tools.length !== d.keys.length)
        return 'A selected tool is unavailable. Clear the selection and choose again.';
    }
    if (step === 'when') {
      if (this.model && d.detectors.classifier && !d.detectors.classifier.name)
        return 'Pick a classifier or turn off the classifier detector.';
      if (
        this.model &&
        d.modelMode === 'conditions' &&
        d.language === 'simple' &&
        conditionTypeFor(d.modelExpression) === 'cel'
      )
        return 'Choose CEL or automatic detection for this expression.';
      if (this.model && d.modelMode === 'conditions') {
        const issue = expressionError(d.modelExpression);
        if (issue) return issue;
      }
      if (!this.model && d.mode === 'expression') {
        const issue = expressionError(d.expression);
        if (issue) return issue;
      }
      if (this.model && d.modelMode === 'conditions') {
        const missing = (
          ['pii', 'injection', 'moderation', 'classifier'] as const
        ).find(
          (name) => d.modelExpression.includes(name + '.') && !d.detectors[name]
        );
        if (missing)
          return 'Enable the ' + missing + ' detector used by this condition.';
        if (
          d.modelExpression.includes(
            d.target === 'model.request' ? 'response.text' : 'request.text'
          )
        )
          return 'Choose a condition for this model target.';
      }
      if (
        !this.model &&
        this.tools.some((t) => t.free_form_code) &&
        !this.editing &&
        !this.scoped &&
        !['every', 'call'].includes(d.mode)
      )
        return this.proposing
          ? 'Choose Every call for this tool.'
          : 'Use an inspection preset or choose Every call.';
      try {
        if ((this.expression?.length || 0) > 10000)
          return 'Shorten the expression to 10,000 characters.';
      } catch (error) {
        return (error as Error).message;
      }
    }
    if (step === 'decision') {
      if (!this.model && !isToolDecision(d.action))
        return 'Choose a decision for tool calls.';
      if (
        this.storedModel?.approval_workflow &&
        !uniqueWorkflow(this.workflows, this.storedModel.approval_workflow)
      )
        return 'The original route is unavailable. Reopen this rule when you can verify it.';
      if (
        this.sharedWorkflow &&
        (!this.workflow ||
          this.workflow.name !== this.storedModel?.approval_workflow)
      )
        return 'This route also applies to other conditions. Keep the original route.';
      if (
        d.action === 'require_approval' &&
        !this.memberDecides &&
        !this.workflow
      )
        return 'Choose an approval route.';
      if (
        this.model &&
        d.detectors.classifier &&
        !d.rewrite &&
        (d.action === 'redact' ||
          this.storedModel?.conditions
            .slice(1)
            .some((c) => c.action === 'redact'))
      )
        return 'Classifier redaction requires rewriting flagged segments upstream.';
      if (
        this.model &&
        d.action === 'redact' &&
        !d.detectors.classifier &&
        !d.detectors.pii
      )
        return 'Redaction requires a personal data or classifier detector.';
    }
    if (step === 'check' && this.model) {
      if (!d.modelId.trim()) return 'Enter a rule ID.';
      if (
        !this.storedModel &&
        this.models.some((m) => m.id === d.modelId.trim())
      )
        return 'This rule ID is already in use.';
    }
    return '';
  }
  private get sharedWorkflow(): boolean {
    return !!this.storedModel?.conditions
      .slice(1)
      .some((c) => c.action === 'require_approval');
  }
  private get memberDecides(): boolean {
    return (
      this.draft.action === 'require_approval' &&
      this.draft.caller?.kind === 'member' &&
      this.draft.workflow === 'member'
    );
  }
  private get needsWorkflow(): boolean {
    return (
      (this.draft.action === 'require_approval' && !this.memberDecides) ||
      this.sharedWorkflow
    );
  }
  private get invalid(): Step | undefined {
    return steps.find((step) => this.problem(step));
  }
  private navigate(step: Step): void {
    if (this.step === step || this.saving) return;
    if (this.scoped) {
      void this.changeStep(step);
      return;
    }
    const params = new URLSearchParams(this.params);
    params.set('step', step);
    Router.go(consoleHref('/console/rule-editor?' + params));
  }
  private focusStep(): void {
    const heading = this.renderRoot.querySelector('h2');
    heading?.focus({ preventScroll: true });
    this.renderRoot
      .querySelector('main')
      ?.scrollIntoView({ block: 'start', behavior: 'instant' });
  }
  private parts(): Record<string, HTMLElement> {
    return Object.fromEntries(
      [...this.renderRoot.querySelectorAll<HTMLElement>('[data-motion]')].map(
        (el) => [el.dataset.motion!, el]
      )
    );
  }
  private async changeStep(step: Step): Promise<void> {
    const version = this.loadVersion;
    await transitionRules(this.parts(), async () => {
      if (!this.current(version) || this.saving || this.receipt) return {};
      this.step = step;
      this.patch({
        reached: Math.max(this.draft.reached, steps.indexOf(step)),
      });
      this.fetchCalls();
      await this.updateComplete;
      this.focusStep();
      return this.parts();
    });
  }
  private next(): void {
    if (!this.ready || this.receipt || this.busy || this.saving) return;
    const index = steps.indexOf(this.step);
    const invalid = this.invalid;
    if (invalid && steps.indexOf(invalid) <= index) {
      if (invalid !== this.step) this.navigate(invalid);
      else this.error = this.problem(invalid);
      return;
    }
    if (this.step === 'check') void this.save();
    else this.navigate(steps[index + 1]);
  }
  private changeRow(index: number, change: Partial<ArgumentCondition>): void {
    this.patch({
      rows: this.draft.rows.map((row, i) =>
        i === index ? { ...row, ...change } : row
      ),
    });
  }
  private addRow(): void {
    const path = this.paths[0];
    this.patch({
      rows: [
        ...this.draft.rows,
        {
          field: path?.path || '',
          operator: '==',
          type: path?.freeForm ? 'string' : path?.type || 'string',
          key: path?.freeForm ? '' : undefined,
          value: '',
        },
      ],
    });
  }
  private row(row: ArgumentCondition, i: number): TemplateResult {
    const field = this.paths.find((p) => p.path === row.field);
    const setField = (e: Event) => {
      const value = (e.target as HTMLInputElement).value;
      const path = this.paths.find((p) => p.path === value);
      this.changeRow(i, {
        field: value,
        type: path?.freeForm ? 'string' : path?.type || 'string',
        key: path?.freeForm ? '' : undefined,
        operator: '==',
        value: '',
      });
    };
    return html`<div class="row">
      <label
        >Argument
        ${
          this.paths.length
            ? html`<select
                aria-label=${'Argument ' + (i + 1)}
                @change=${setField}
              >
                ${!field ? html`<option value=${row.field} selected>${row.field || 'Choose an argument'}</option>` : nothing}
                ${this.paths.map((p) => html`<option value=${p.path} ?selected=${p.path === row.field}>${p.path} · ${p.type || 'value'}</option>`)}
              </select>`
            : html`<input
                aria-label="Argument name"
                .value=${live(row.field)}
                @input=${(e: Event) => this.changeRow(i, { field: (e.target as HTMLInputElement).value })}
              />`
        }</label
      >
      ${field?.freeForm ? html`<label>Key in ${field.path}<input .value=${live(row.key || '')} @input=${(e: Event) => this.changeRow(i, { key: valueOf(e) })} /></label>` : nothing}
      ${row.operator === 'glob' ? html`<p class="help">Path patterns are saved as anchored regular expressions.</p>` : nothing}
      ${field?.description ? html`<p class="help">${field.description}</p>` : nothing}
      <div class="row-fields">
        <label
          >Operator<select
            aria-label=${'Operator ' + (i + 1)}
            @change=${(e: Event) => this.changeRow(i, { operator: (e.target as HTMLSelectElement).value })}
          >
            ${operatorsFor(row.type).map((op) => html`<option value=${op} ?selected=${op === row.operator}>${operatorWords[op]}</option>`)}
          </select></label
        >
        <label
          >Value${
            row.type === 'boolean'
              ? html`<select
                  aria-label=${'Value ' + (i + 1)}
                  @change=${(e: Event) => this.changeRow(i, { value: (e.target as HTMLSelectElement).value })}
                >
                  <option value="" ?selected=${!row.value}>Choose…</option>
                  ${['true', 'false'].map((v) => html`<option ?selected=${v === row.value}>${v}</option>`)}
                </select>`
              : html`<input
                  ?disabled=${row.operator === 'empty'}
                  aria-label=${'Value ' + (i + 1)}
                  .value=${live(row.value)}
                  placeholder=${row.operator === 'in' ? 'One, two, three' : row.type === 'object' ? 'JSON object' : 'Enter value'}
                  @input=${(e: Event) => this.changeRow(i, { value: (e.target as HTMLInputElement).value })}
                />`
          }</label
        >
      </div>
      ${
        row.value.length > 80 && row.type === 'string'
          ? html`<div class="chips">
              <span class="help"
                >${row.value.length.toLocaleString()} characters</span
              >
              <button
                class="chip"
                @click=${() => this.changeRow(i, { operator: 'startsWith', value: row.value.slice(0, 40) })}
              >
                Starts with first 40
              </button>
              <button
                class="chip"
                @click=${() => this.changeRow(i, { operator: 'contains', value: row.value.slice(0, 40) })}
              >
                Contains first 40
              </button>
            </div>`
          : nothing
      }
      ${field?.suggestions.length ? html`<div class="chips">${field.suggestions.slice(0, 6).map((v) => html`<button class="chip" @click=${() => this.changeRow(i, { value: v })}>${shortValue(v)}</button>`)}</div>` : nothing}
      ${
        this.draft.rows.length > 1
          ? html`<button
              class="link"
              aria-label=${'Remove condition ' + (i + 1)}
              @click=${() => {
                this.patch({
                  rows: this.draft.rows.filter((_, index) => index !== i),
                });
              }}
            >
              Remove condition
            </button>`
          : nothing
      }
    </div>`;
  }
  private async propose(): Promise<void> {
    const d = this.draft;
    const tool = this.tools[0];
    if (
      !tool ||
      this.busy ||
      this.saving ||
      !this.ready ||
      this.receipt ||
      !d.words.trim()
    )
      return;
    const load = this.loadVersion;
    if (!this.current(load)) return;
    this.patch({
      proposed: undefined,
      proposedWriteWarning: undefined,
      checks: [],
      warnings: [],
    });
    this.generated = undefined;
    const version = ++this.proposalVersion;
    this.busy = true;
    this.error = '';
    try {
      if (callerIntent(d.words))
        throw new Error(
          'Choose the caller in Scope and set the decision in Decision. Describe only the tool arguments here.'
        );
      const proposalScope = JSON.stringify(d.keys);
      if (tool.source !== 'mcp' || this.tools.length > 1)
        throw new Error('Use the condition builder for this scope.');
      const result = await generatePolicy({
        ...reviewedWrite,
        prompt: d.words,
        scopeMcpServerName: tool.source_name,
        scopeToolName: tool.name,
        includeCurrentConfig: true,
      });
      if (!(await this.verified(load)) || version !== this.proposalVersion)
        return;
      const changes =
        result.changes?.flatMap((c) =>
          c.rules
            .filter((r) => r.new)
            .map((rule) => ({ rule, tool: c.tool, server: c.server }))
        ) || [];
      const first = changes[0];
      // Coverage includes unchanged tools and earlier conditional decisions.
      // Only the single new rule can become an edit in this writer.
      const match = result.tool_matches?.find(
        (m) =>
          m.server === tool.source_name &&
          m.tool === tool.name &&
          m.action === first?.rule.action
      );
      if (
        changes.length !== 1 ||
        result.changes?.length !== 1 ||
        result.already?.length ||
        (result.tool_matches && !match) ||
        result.tool_matches?.some((m) => m.server !== tool.source_name) ||
        !first.rule.expression?.trim() ||
        first.tool !== tool.name ||
        first.server !== tool.source_name ||
        !isToolDecision(first.rule.action as Decision)
      )
        throw new Error(
          result.already?.join(' ') ||
            'Describe a single additional rule for this tool.'
        );
      const rule = first.rule;
      this.generated = result;
      this.patch({
        warnings: result.warnings,
        proposed: rule.expression ?? '',
        proposedAction: rule.action as Decision,
        proposedWorkflow: rule.approval_workflow,
        proposedWriteWarning: match?.allow_warning || match?.write_warning,
        proposalScope,
        action: rule.action as Decision,
        workflow:
          rule.action === 'require_approval'
            ? uniqueWorkflow(this.workflows, rule.approval_workflow)?.id || ''
            : d.workflow,
        checks: result.checks?.map(
          (c) =>
            c.label + ' · ' + c.outcome_text + (c.ok ? '' : ' · unexpected')
        ),
      });
    } catch (error) {
      if (this.current(load) && version === this.proposalVersion)
        this.error = (error as Error).message;
    } finally {
      if (version === this.proposalVersion) this.busy = false;
    }
  }

  private get modelRule(): ModelIORule {
    return buildModelRule(
      this.draft,
      this.expression!,
      this.workflow?.name,
      this.storedModel
    );
  }
  private async verifyReview(
    version: number,
    remove = false
  ): Promise<boolean> {
    if (this.scoped) return true;
    if (!this.current(version)) return false;
    return !!(await this.review?.read((fresh) =>
      this.checkReview(version, remove, fresh)
    ));
  }

  private async checkReview(
    version: number,
    remove: boolean,
    fresh: () => boolean
  ): Promise<boolean> {
    const profile = await editorProfile();
    if (!fresh() || !this.current(version)) return false;
    if (editorIdentity(profile) !== this.identity) {
      this.retire();
      return false;
    }
    if (this.model && (this.proposing || this.storedModel)) {
      const { rules } = await readCurrent<{ rules: ModelIORule[] }>(
        '/policies/model-io-rules'
      );
      const id = this.storedModel?.id ?? this.draft.modelId.trim();
      const matches = rules.filter((r) => r.id === id);
      if (
        JSON.stringify(matches) !==
        JSON.stringify(this.storedModel ? [this.storedModel] : [])
      )
        throw new ReviewChanged(
          'The model rule changed. Reopen the editor to review it.'
        );
    } else if (
      !this.model &&
      (this.proposing || this.draft.mode === 'words' || this.review?.revision)
    ) {
      await checkTools(this.tools);
    }
    if (!fresh() || !this.current(version)) return false;
    if (!remove && this.needsWorkflow) {
      if (!this.workflow) throw new ReviewChanged('Choose an approval route.');
      await checkWorkflow(this.workflow);
    }
    return this.current(version);
  }

  private async verified(version: number): Promise<boolean> {
    if (!this.scoped) await this.review?.verified();
    return this.current(version);
  }

  private scopedChange(description?: string | null): Record<string, unknown> {
    const d = this.draft;
    if (!d.caller?.id) throw new ReviewChanged('Choose a caller.');
    return {
      ids: this.tools.map(
        (tool) =>
          (tool.source_id || tool.source) +
          '/' +
          (tool.upstream_name || tool.name)
      ),
      rule_id: this.editing?.id,
      rule_revision: this.editing?.rule_revision,
      agent_only: d.caller.kind === 'agent',
      agent_id: d.caller.kind === 'agent' ? d.caller.id : undefined,
      client_id: d.caller.kind === 'client' ? d.caller.id : undefined,
      action: d.action,
      condition_expression: this.expression,
      description,
      approval_behavior:
        d.action === 'require_approval' ? d.approval_behavior : undefined,
      member_id: d.caller.kind === 'member' ? d.caller.id : undefined,
      member_only: d.caller.kind === 'member',
      member_decides: this.memberDecides || undefined,
      workflow_id:
        d.action === 'require_approval' ? this.workflow?.id : undefined,
      is_enabled: d.enabled,
    };
  }

  private async submitProposal(
    version: number,
    remove: boolean,
    description?: string | null
  ): Promise<void> {
    const d = this.draft;
    const op = remove
      ? 'remove'
      : this.editing || this.storedModel
        ? 'replace'
        : 'add';
    const workflowId =
      !remove && this.needsWorkflow ? this.workflow?.id : undefined;
    const target = this.editing ?? this.anchor;
    const body = d.caller
      ? {
          replaces: this.params.get('reopen') || undefined,
          [this.fullProposal ? 'scoped_rule' : 'member_rule']: {
            ...this.scopedChange(description),
            remove,
          },
        }
      : this.model
        ? {
            op,
            expected_rule: this.storedModel,
            workflow_id: workflowId,
            model_id: this.storedModel?.id ?? this.modelRule.id,
            rule: remove ? undefined : this.modelRule,
          }
        : {
            workflow_id: workflowId,
            expected_targets: this.tools.map((tool) => ({
              server_id: tool.source === 'mcp' ? tool.source_id : null,
              config_id: tool.config_id,
              rule: target,
            })),
            operations: this.tools.map((tool) => {
              const index = reviewedIndex(tool, target);
              const expression = remove ? '' : this.expression || 'true';
              return {
                op,
                tool: tool.name,
                server: tool.source === 'agent' ? 'agent' : apiServer(tool),
                index,
                rule: remove
                  ? undefined
                  : {
                      action: d.action,
                      approval_behavior:
                        d.action === 'require_approval'
                          ? d.approval_behavior || undefined
                          : undefined,
                      expression,
                      enabled: d.enabled,
                      description,
                      condition_type:
                        (this.editing?.condition_expression === expression &&
                          this.editing.condition_type) ||
                        conditionTypeFor(expression),
                      approval_workflow:
                        d.action === 'require_approval'
                          ? this.workflow?.name
                          : null,
                    },
              };
            }),
          };
    const unconfirmed =
      'Could not confirm submission. Check with a rule manager before trying again.';
    const response = await fetchWithAuth(
      REST_API_PREFIX + '/policies/proposals',
      {
        ...reviewedWrite,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }
    ).catch(() => {
      throw new Error(unconfirmed);
    });
    if (response.status >= 500) throw new Error(unconfirmed);
    if (!response.ok) {
      const detail = (await response.json().catch(() => ({})))?.detail;
      if (Array.isArray(detail)) {
        const issues: string[] = [];
        for (const issue of detail) {
          const path: unknown[] = Array.isArray(issue?.loc) ? issue.loc : [];
          const field = path.findIndex(
            (key) =>
              key === 'operations' ||
              key === 'expected_targets' ||
              key === 'ids'
          );
          const index = path[field + 1];
          if (
            field < 0 ||
            typeof index !== 'number' ||
            typeof issue.msg !== 'string'
          )
            continue;
          const tool = this.tools[index];
          if (tool)
            issues.push(
              `Rule ${index + 1} (${serverName(tool)} / ${toolLabel(tool)}). ${issue.msg}`
            );
        }
        if (issues.length) throw new Error(issues.join(' '));
      }
      if (response.status === 409)
        throw new ReviewChanged(
          typeof detail === 'string'
            ? detail
            : 'The rule changed. Reopen the editor.'
        );
      throw new Error(
        typeof detail === 'string'
          ? detail
          : 'Could not submit this proposal. Check the rule and try again.'
      );
    }
    const result = await response.json().catch(() => null);
    if (!(await this.verified(version))) return;
    if (
      response.status !== 201 ||
      result?.status !== 'pending' ||
      typeof result.id !== 'string' ||
      !result.id.trim()
    )
      throw new Error(unconfirmed);
    this.clearDraft();
    this.receipt = result.id;
    await this.updateComplete;
    if (this.current(version)) this.focusStep();
  }

  private async save(): Promise<void> {
    const version = this.loadVersion;
    if (!this.ready || this.receipt || this.busy || this.saving || this.invalid)
      return;
    const d = this.draft;
    const expression = this.expression;
    const workflow = d.action === 'require_approval' ? this.workflow : null;
    const patterns =
      !this.model && d.mode === 'conditions'
        ? d.rows
            .filter((r) => r.operator === 'glob')
            .map((r) => 'Path pattern: ' + r.value)
        : [];
    const description = d.description.trim() || patterns.join(', ') || null;
    const completed = new Set<string>();
    this.saving = true;
    this.error = '';
    try {
      if (!(await this.verifyReview(version)) || !this.current(version)) return;
      if (this.proposing) {
        await this.submitProposal(version, false, description);
        return;
      }
      if (d.target !== 'tool') {
        if (this.storedModel)
          await updateModelIORule(
            this.storedModel.id,
            this.modelRule,
            reviewedWrite
          );
        else await createModelIORule(this.modelRule, reviewedWrite);
      } else if (d.caller) {
        const change = this.scopedChange(description);
        const { revision } = await request<{ revision: string }>(
          '/scoped-rules/review',
          { method: 'POST', body: JSON.stringify(change) }
        );
        if (!(await this.verified(version))) return;
        await request('/scoped-rules/apply', {
          method: 'POST',
          noReplay: true,
          body: JSON.stringify({ ...change, revision }),
        });
        for (const tool of this.tools) completed.add(toolKey(tool));
      } else if (isToolDecision(d.action)) {
        for (const tool of this.tools) {
          if (!(await this.verified(version))) return;
          if (!tool.config_id && !this.scoped) {
            const config = await createToolConfiguration(
              {
                tool_name: tool.name,
                upstream_name: tool.upstream_name,
                tool_source: tool.source,
                mcp_server_id: tool.source_id,
              },
              reviewedWrite
            );
            if (!(await this.verified(version))) return;
            tool.config_id = config.id;
          }
          const payload = {
            action: d.action,
            condition_expression: expression,
            condition_type:
              this.editing && this.editing.condition_expression === expression
                ? this.editing.condition_type
                : conditionTypeFor(expression || ''),
            description,
            is_enabled: d.enabled,
            approval_behavior: workflow ? d.approval_behavior : null,
            approval_workflow_id: workflow?.id || null,
          };
          if (this.scoped) {
            await new Promise<void>((resolve, reject) =>
              this.dispatchEvent(
                new CustomEvent('save-rule', {
                  detail: {
                    rule: this.editing || null,
                    formData: payload,
                    resolve,
                    reject,
                  },
                })
              )
            );
            this.clearDraft();
            this.dispatchEvent(new CustomEvent('close'));
            return;
          }
          if (this.editing)
            await updateAccessRule(this.editing.id, payload, reviewedWrite);
          else
            await createAccessRule(
              tool.config_id!,
              {
                ...payload,
                priority: null,
                ...(this.anchor
                  ? {
                      before_approval_rule_id: this.anchor.id,
                      before_rule_action: this.anchor.action,
                    }
                  : {}),
              },
              reviewedWrite
            );
          completed.add(toolKey(tool));
        }
      }
      if (!(await this.verified(version))) return;
      this.finish(
        completed.size > 1 ? completed.size + ' rules saved.' : 'Rule saved.'
      );
    } catch (error) {
      if (!this.current(version)) return;
      if (error instanceof ReviewChanged) {
        this.retire(error.message);
        return;
      }
      this.saving = false;
      if (completed.size) {
        this.patch({ keys: d.keys.filter((k) => !completed.has(k)) });
        this.fetchCalls();
      }
      if (error instanceof DuplicateAccessRuleError) this.duplicate = error;
      this.error =
        (completed.size
          ? completed.size + ' saved. Only the remaining tools are selected. '
          : '') + failureText(error);
    } finally {
      if (this.current(version)) this.saving = false;
    }
  }

  private get backLabel(): string {
    if (this.back.startsWith('/console/rules')) return 'Rules';
    if (this.back.startsWith('/console/policies')) return 'Rules';
    if (this.back.split(/[?#]/, 1)[0] === '/console/audit') return 'All events';
    if (this.params.has('from_activity')) return 'Activity';
    if (this.params.has('from_approval')) return 'Approvals';
    return 'Tools';
  }

  private get scopeLabel(): string {
    if (this.model) return targets[this.draft.target];
    const tools = this.tools;
    return tools.length > 1
      ? 'Applies to ' + tools.length + ' tools'
      : tools[0]
        ? toolLabel(tools[0])
        : 'Scope';
  }
  private get whenLabel(): string {
    if (this.problem('when')) return 'Review condition';
    if (this.model)
      return this.draft.modelMode === 'every'
        ? 'Every call'
        : this.draft.modelExpression;
    if (this.draft.mode === 'call') return 'From a past call';
    const name = this.tools[0]?.name;
    if (this.entry && this.draft.mode === 'conditions') {
      const hints = this.entry.hints?.filter((h) => h.tool === name);
      const amounts = this.entry.amounts?.filter((a) => a.tool === name);
      return this.draft.rows
        .map(
          (row) =>
            describeCondition(row, hints, amounts).replace(/^when /, '') ||
            'is empty'
        )
        .join(this.draft.join === 'AND' ? ' and ' : ' or ');
    }
    return this.expression && this.expression !== 'true'
      ? ruleWords(this.expression).replace(/^If /, '')
      : 'Every call';
  }
  private get memberName(): string {
    const label = this.draft.caller?.label;
    return label === 'Me' ? this.selfName : label || 'the member';
  }
  private get decisionLabel(): string {
    if (this.memberDecides) {
      return (
        (this.draft.approval_behavior
          ? approvalLabels[this.draft.approval_behavior]
          : 'Ask') +
        ' · Decided by ' +
        this.memberName
      );
    }
    return this.draft.action === 'require_approval'
      ? (this.draft.approval_behavior
          ? approvalLabels[this.draft.approval_behavior] + ' · '
          : 'Ask ') + approvalRouteLabel(this.workflow?.name || 'for approval')
      : ruleActionLabel(this.draft.action);
  }

  private breadcrumbs(): TemplateResult {
    const labels = {
      scope: this.scopeLabel,
      when: this.whenLabel,
      decision: this.decisionLabel,
      check: 'Check',
    };
    const tool = this.tools[0];
    return html`<nav aria-label="Rule steps">
      ${steps.map((step, i) => {
        const active = step === this.step;
        const future = i > this.draft.reached;
        const label =
          future || active
            ? ['Scope', 'When', 'Decision', 'Check'][i]
            : labels[step];
        return html`${i ? html`<sl-icon name="chevron-right"></sl-icon>` : nothing}
          <button
            title=${labels[step]}
            aria-current=${active ? 'step' : nothing}
            data-motion=${!future && !active ? step : nothing}
            ?disabled=${future || active || this.saving}
            @click=${() => this.navigate(step)}
          >
            ${step === 'scope' && !active && !this.model && this.tools.length === 1 ? html`${serverName(tool)} <sl-icon name="chevron-right"></sl-icon>` : nothing}
            ${shortValue(label, 42)}
          </button>`;
      })}
    </nav>`;
  }

  private callerPicker(): unknown {
    if (
      this.scoped ||
      this.model ||
      this.editing ||
      (!this.proposing && !this.canScope)
    )
      return nothing;
    return html`<rule-caller
      .fixedKind=${this.params.has('caller')}
      .hint=${this.intent?.hint || ''}
      .agents=${(!this.proposing || this.fullProposal) && this.canScopeAgent}
      .fullProposal=${this.fullProposal}
      .proposing=${this.proposing}
      .caller=${this.draft.caller}
      @caller-change=${(e: CustomEvent<CallerScope | undefined>) => this.patch({ caller: e.detail || undefined })}
    ></rule-caller>`;
  }
  private scope(): TemplateResult {
    const d = this.draft;
    if (this.storedModel)
      return html`<p>${this.scopeLabel} · ${this.storedModel.id}</p>`;
    if (this.scoped || this.editing || this.pinned)
      return html`<p>
          ${serverName(this.tools[0])} · <b>${this.scopeLabel}</b>
        </p>
        <p class="help">
          This
          ${this.scoped ? 'override' : this.editing ? 'saved rule' : 'call'}
          belongs to one tool.
        </p>
        ${d.caller && this.editing ? html`<p>Only ${d.caller.label}</p>` : this.callerPicker()}`;
    const servers = new Map(
      this.inventory
        .filter((t) => t.source === 'mcp' && t.source_id)
        .map((t) => [t.source_id!, t.source_name])
    );
    const matching = this.inventory.filter(
      (t) =>
        (!this.server || (t.source_id || t.source) === this.server) &&
        (serverName(t) + ' ' + t.name + ' ' + toolLabel(t))
          .toLowerCase()
          .includes(this.search.trim().toLowerCase())
    );
    const selected = new Set(d.keys);
    const combined = [...new Set([...d.keys, ...matching.map(toolKey)])];
    const writes = classSelection(this.inventory, this.server);
    const unknown = writes.filter(
      (t) => t.read_only_hint !== false && t.destructive_hint !== true
    ).length;
    return html`<div class="options">
        ${(Object.keys(targets) as Target[]).map(
          (target) =>
            html`<button
              aria-pressed=${d.target === target}
              title=${target === 'tool' ? this.toolHelp : ''}
              ?disabled=${target === 'tool' ? !this.canTools : !this.canModels}
              @click=${() => this.patch({ target })}
            >
              ${targets[target]}
            </button>`
        )}
      </div>
      ${this.toolHelp ? html`<p class="help">${this.toolHelp}</p>` : nothing}
      ${
        this.model
          ? html`<p>
              Applies to
              ${d.target === 'model.request' ? 'prompts sent to' : 'responses from'}
              all models in this account.
            </p>`
          : html` ${
                this.intent
                  ? html`<p>“${this.intent.prompt}”</p>
                      <p class="help">
                        Confirm the caller and tools here. Set any conditions in
                        When.
                      </p>`
                  : nothing
              }
              ${this.callerPicker()}
              <div class="filters">
                <label
                  >Find tools<input
                    type="search"
                    placeholder="Search by tool or server"
                    .value=${live(this.search)}
                    @input=${(e: Event) => (this.search = valueOf(e))}
                /></label>
                <label
                  >Server<select
                    aria-label="Server"
                    @change=${(e: Event) => (this.server = valueOf(e))}
                  >
                    <option value="">All servers</option>
                    ${[...servers].map(([id, name]) => html`<option value=${id} ?selected=${this.server === id}>${name}</option>`)}
                    ${['agent', 'builtin'].map((source) => (this.inventory.some((t) => t.source === source) ? html`<option value=${source} ?selected=${this.server === source}>${source === 'agent' ? 'Native tools' : 'Built-in'}</option>` : nothing))}
                  </select></label
                >
              </div>
              ${
                servers.has(this.server)
                  ? html`<button
                        class="link"
                        ?disabled=${!writes.length}
                        @click=${() => this.patch({ keys: [...new Set([...d.keys, ...writes.map(toolKey)])] })}
                      >
                        Select tools that change data on
                        ${servers.get(this.server)} (${writes.length})
                      </button>
                      <p class="help">
                        Current inventory only.
                        ${unknown ? unknown + ' lack a read-only hint and are included for review.' : 'Read-only tools are excluded.'}
                      </p>`
                  : nothing
              }
              <div class="split">
                <b aria-live="polite">${selected.size} selected</b>
                ${
                  this.proposing && matching.length > 1
                    ? html`<button
                        class="link"
                        ?disabled=${combined.length === selected.size || combined.length > 100}
                        @click=${() => this.patch({ keys: combined })}
                      >
                        Select all ${matching.length} matches
                      </button>`
                    : nothing
                }
                <button class="link" @click=${() => this.patch({ keys: [] })}>
                  Clear selection
                </button>
              </div>
              ${this.proposing ? html`<p class="help">Choose up to 100 tools. One proposal applies the same condition, decision and caller scope to every selected tool.</p>` : nothing}
              <button
                class="skip"
                @click=${() => this.renderRoot.querySelector<HTMLElement>('footer .primary')?.focus()}
              >
                Skip tool list
              </button>
              <div class="list">
                ${repeat(
                  matching,
                  toolKey,
                  (t) =>
                    html`<label class="choice"
                      ><input
                        type="checkbox"
                        .checked=${selected.has(toolKey(t))}
                        @change=${() => this.patch({ keys: toggle(d.keys, toolKey(t)) })}
                      />
                      <span>${toolLabel(t)}</span
                      ><small>${serverName(t)}</small></label
                    >`
                )}
                ${matching.length ? nothing : html`<p>No tools match this search.</p>`}
              </div>`
      } `;
  }

  private modelWhen(): TemplateResult {
    const d = this.draft;
    return html`<div class="options">
        ${(['every', 'conditions'] as const).map(
          (modelMode) =>
            html` <button
              aria-pressed=${d.modelMode === modelMode}
              @click=${() => this.patch({ modelMode })}
            >
              ${modes[modelMode]}
            </button>`
        )}
      </div>
      ${
        d.modelMode === 'conditions'
          ? html`
              <p>Start from a detector or enter an expression.</p>
              <div class="chips">
                ${MODEL_IO_PRESETS.filter((p) => p.target === d.target).map(
                  (p) =>
                    html` <button
                      @click=${() =>
                        this.patch({
                          modelExpression: p.expression,
                          detectors: {
                            ...(p.detectPii ? { pii: true } : {}),
                            ...(p.detectInjection ? { injection: true } : {}),
                            ...(p.detectModeration ? { moderation: true } : {}),
                          },
                          language: 'auto',
                          modelId:
                            this.storedModel ||
                            (d.modelId &&
                              !MODEL_IO_PRESETS.some(
                                (preset) => preset.id === d.modelId
                              ))
                              ? d.modelId
                              : p.id,
                          action: p.action,
                        })}
                    >
                      ${p.label}
                    </button>`
                )}
              </div>
              <label
                >Condition<textarea
                  .value=${live(d.modelExpression)}
                  @input=${(e: Event) => this.patch({ modelExpression: valueOf(e) })}
                ></textarea>
              </label>
              <label
                >Condition language<select
                  .value=${live(d.language)}
                  @change=${(e: Event) => this.patch({ language: valueOf(e) as RuleDraft['language'] })}
                >
                  <option value="auto">Detect automatically</option>
                  <option value="simple">Simple comparison</option>
                  <option value="cel">CEL expression</option>
                </select></label
              >
              <p class="help">
                Use model.id for the Preloop model UUID and model.name for the
                provider model identifier.
              </p>
            `
          : nothing
      }
      <h3>Detectors</h3>
      ${(Object.keys(detectorFacts) as (keyof typeof detectorFacts)[])
        .filter((key) => key !== 'classifier' || d.target === 'model.request')
        .map(
          (key) =>
            html` <label class="choice"
                ><input
                  type="checkbox"
                  data-detector=${key}
                  .checked=${!!d.detectors[key]}
                  @change=${() => this.patch({ detectors: { ...d.detectors, [key]: d.detectors[key] ? undefined : key === 'classifier' ? { name: '' } : true } })}
                />
                ${detectorFacts[key][0]}</label
              >
              <p class="help">${detectorFacts[key][1]}</p>`
        )}
      ${
        d.detectors.classifier
          ? html`
              <label
                >Classifier<select
                  @change=${(e: Event) => this.patch({ detectors: { ...d.detectors, classifier: { name: valueOf(e) } } })}
                >
                  <option value="">Pick a classifier</option>
                  ${this.classifiers.map((name) => html`<option value=${name} ?selected=${d.detectors.classifier?.name === name}>${name}</option>`)}
                </select></label
              >
              ${!this.classifiers.length ? html`<p>No classifier available. Configure one in Sensitive data.</p>` : nothing}
              ${d.detectors.classifier.name && !this.classifiers.includes(d.detectors.classifier.name) ? html`<p class="warning">Stored classifier ${d.detectors.classifier.name} is unavailable. This rule fails closed.</p>` : nothing}
            `
          : nothing
      }
      <label
        >On detector timeout<select
          @change=${(e: Event) => this.patch({ timeout: valueOf(e) as RuleDraft['timeout'] })}
        >
          <option value="deny">Deny</option>
          <option value="allow" ?selected=${d.timeout === 'allow'}>
            Allow
          </option>
        </select></label
      >
      ${(this.storedModel?.conditions.length || 0) > 1 ? html`<p class="help">Only the first condition is edited. Additional conditions keep their actions.</p>` : nothing} `;
  }

  private renderArgument(field: string, value: unknown): TemplateResult {
    const d = this.draft;
    const selected = d.fields.includes(field);
    const long = longArgument(value);
    const match =
      d.matches && Object.prototype.hasOwnProperty.call(d.matches, field)
        ? d.matches[field]
        : undefined;
    const literal = JSON.stringify(value);
    const language =
      typeof value === 'string'
        ? argumentLanguage(value, field, this.call?.inspection)
        : 'text';
    return html`<div class="argument">
      <input
        type="checkbox"
        aria-label=${'Match ' + visibleLine(field)}
        .checked=${selected}
        @change=${() => this.patch({ fields: toggle(d.fields, field) })}
      />
      <div>
        <b>${visibleLine(field)}</b>
        ${
          language !== 'text'
            ? html`<approval-code
                .source=${value}
                .language=${language}
              ></approval-code>`
            : long
              ? html`<details>
                  <summary>
                    ${shortValue(visibleText(literal), 96)} Full value
                  </summary>
                  <pre tabindex="0">
${visibleText(typeof value === 'string' ? value : JSON.stringify(value, null, 2))}</pre>
                </details>`
              : html`<pre>${visibleText(literal)}</pre>`
        }
        ${
          long && selected && typeof value === 'string'
            ? html` <label
                  >Match<select
                    @change=${(event: Event) => {
                      const matches = { ...d.matches };
                      const op = valueOf(event);
                      if (op === 'equals') delete matches[field];
                      else
                        this.patch({
                          matches: {
                            ...matches,
                            [field]: {
                              operator: op as 'startsWith' | 'contains',
                              text: match?.text,
                            },
                          },
                        });
                      if (op === 'equals') this.patch({ matches });
                    }}
                  >
                    <option value="equals">Equals</option>
                    <option
                      value="startsWith"
                      ?selected=${match?.operator === 'startsWith'}
                    >
                      Starts with
                    </option>
                    <option
                      value="contains"
                      ?selected=${match?.operator === 'contains'}
                    >
                      Contains
                    </option>
                  </select></label
                >
                ${match ? html`<label>Text to match<textarea rows="2" .value=${live(match.text ?? value.slice(0, 32))} @input=${(event: Event) => this.patch({ matches: { ...d.matches, [field]: { ...match, text: valueOf(event) } } })}></textarea></label>` : nothing}`
            : nothing
        }
      </div>
    </div>`;
  }
  private past(): TemplateResult {
    const tool = this.tools[0];
    if (!tool || this.tools.length !== 1)
      return html`<p>Choose one tool to start from a call.</p>`;
    const calls = this.samples(tool);
    const d = this.draft;
    if (!calls.length)
      return html`<p>
        ${this.callErrors.get(toolKey(tool)) || (this.calls.has(toolKey(tool)) ? 'No recent calls with retained arguments.' : 'Loading calls…')}
      </p>`;
    return html`<label
        >Recorded call<select
          @change=${(e: Event) => {
            const call = calls.find((c) => c.event_id === valueOf(e));
            this.patch({
              callId: call?.event_id || undefined,
              fields: defaultFields(call?.arguments || {}),
              matches: {},
            });
          }}
        >
          <option value="">Choose a call</option>
          ${calls.map((call, i) => html`<option value=${call.event_id || ''} ?selected=${call === this.call}>${call === this.pinned ? (this.params.has('from_activity') ? 'Activity call' : 'Approval call') : i + 1 + ' · ' + (call.called_at ? new Date(call.called_at).toLocaleString() : 'Recorded call') + ' · ' + shortValue(visibleLine(JSON.stringify(call.arguments)), 48)}</option>`)}
        </select></label
      >
      ${
        this.call
          ? html`${requestOutline(this.call.inspection)}
              <p>Choose arguments to match. Long values start unchecked.</p>
              ${Object.entries(this.call.arguments).map(([field, value]) => this.renderArgument(field, value))}`
          : nothing
      }`;
  }

  private verifyAuthor = async (): Promise<boolean> =>
    (await this.verified(this.loadVersion)) &&
    this.canDescribe &&
    !this.scoped &&
    !this.draft.caller &&
    !this.proposing &&
    !this.saving;

  private when(): TemplateResult {
    if (this.model) return this.modelWhen();
    const d = this.draft;
    const code = this.tools.find((t) => t.free_form_code);
    const tool = this.tools[0];
    const available = (Object.keys(modes) as Mode[])
      .filter(
        (mode) =>
          mode !== 'words' ||
          (this.tools.length === 1 && this.tools[0]?.source === 'mcp')
      )
      .filter(
        (mode) =>
          !code ||
          this.scoped ||
          this.editing ||
          mode === 'every' ||
          (mode === 'call' && this.pinned)
      );
    return html`${
        this.canDescribe &&
        !this.proposing &&
        !this.scoped &&
        !this.editing &&
        !d.caller &&
        !this.intent &&
        !this.pinned &&
        !this.busy &&
        !this.saving &&
        this.tools.length === 1 &&
        tool.source === 'mcp' &&
        tool.source_name &&
        tool.source_id
          ? html`<policy-generate-dialog
              .scopeServer=${tool.source_name}
              .scopeTool=${tool.name}
              .freeFormCode=${!!code}
              .workflows=${this.workflows}
              .verifyEditor=${this.verifyAuthor}
              @policy-saved=${() => {
                this.clearDraft();
                Router.go(this.back);
              }}
            ></policy-generate-dialog>`
          : nothing
      }
      <div class="options">
        ${available.map(
          (mode) =>
            html`<button
              aria-pressed=${d.mode === mode}
              ?disabled=${mode === 'call' && this.tools.length !== 1}
              @click=${() => {
                this.patch({ mode });
                if (mode === 'conditions' && !d.rows.length) this.addRow();
              }}
            >
              ${modes[mode]}
            </button>`
        )}
      </div>
      ${
        code
          ? html`<p class="help">
                ${this.proposing ? 'Argument rules cannot reliably distinguish reads from writes in free-form code. Consider requiring approval for every call.' : CODE_RULE_GUIDANCE}
              </p>
              ${
                code.source_id &&
                !this.editing &&
                !this.proposing &&
                !this.scoped &&
                !d.caller &&
                this.tools.length === 1
                  ? html`${
                        this.canInspect &&
                        code.inspection_profile &&
                        code.upstream_name
                          ? html`<code-protection-preview
                              .toolId=${code.source_id + '/' + code.upstream_name}
                              .toolName=${code.name}
                              .profile=${code.inspection_profile}
                            ></code-protection-preview>`
                          : nothing
                      }
                      <h3>Inspection presets</h3>
                      <code-rule-presets
                        .serverId=${code.source_id}
                        .toolName=${code.name}
                        @code-rules-added=${() => this.finish('Inspection rules added.')}
                      ></code-rule-presets>`
                  : nothing
              }`
          : nothing
      }
      ${
        d.mode === 'conditions'
          ? html`
              ${
                d.rows.length > 1
                  ? html`<label
                      >Match<select
                        @change=${(e: Event) => this.patch({ join: valueOf(e) as 'AND' | 'OR' })}
                      >
                        <option value="AND">All conditions</option>
                        <option value="OR" ?selected=${d.join === 'OR'}>
                          Any condition
                        </option>
                      </select></label
                    >`
                  : nothing
              }
              ${this.entry?.hints
                ?.filter((h) => h.tool === this.tools[0]?.name)
                .map(
                  (hint) =>
                    html` <button
                      class="chip"
                      @click=${() => {
                        const type =
                          this.paths.find((p) => p.path === hint.argument)
                            ?.type || 'string';
                        if (hint.values || hint.equals !== undefined) {
                          this.patch({
                            rows: [
                              {
                                field: hint.argument,
                                operator: hint.values ? 'in' : '==',
                                type,
                                value: hint.values
                                  ? hint.values.join(', ')
                                  : String(hint.equals),
                              },
                            ],
                          });
                        } else if (hint.condition)
                          this.patch({
                            mode: 'expression',
                            expression: hint.condition,
                          });
                      }}
                    >
                      ${hint.label}
                    </button>`
                )}
              ${d.rows.map((r, i) => this.row(r, i))}
              <button class="link" @click=${() => this.addRow()}>
                + Add condition
              </button>
              ${!this.paths.length ? html`<p>No shared arguments. Choose Expression to write a custom condition.</p>` : nothing}
            `
          : d.mode === 'call'
            ? this.past()
            : d.mode === 'words'
              ? html`
                  <label
                    >Describe the rule<textarea
                      rows="3"
                      placeholder="What should happen, and when?"
                      .value=${live(d.words)}
                      @input=${(e: Event) => this.patch({ words: valueOf(e) })}
                    ></textarea>
                  </label>
                  <button
                    @click=${this.propose}
                    ?disabled=${this.busy || !d.words.trim()}
                  >
                    ${this.busy ? 'Checking…' : 'Draft and check'}
                  </button>
                  ${
                    d.proposed !== undefined &&
                    d.proposalScope === JSON.stringify(d.keys)
                      ? html`<p>
                            ${ruleWords(d.proposed)} → ${this.decisionLabel}
                          </p>
                          ${d.proposedAction && this.revisedGeneration ? html`<p class="warning">The preview, examples and YAML below describe the original ${ruleActionLabel(d.proposedAction)} decision. Check the revised decision before saving.</p>` : nothing}
                          ${d.warnings?.map((w) => html`<p class="warning">${w}</p>`)}
                          ${toolMatchPreview(this.generated?.tool_matches ?? [])}
                          ${d.checks?.length ? html`<h3>Checked against</h3>` : nothing}
                          ${
                            this.generated?.yaml
                              ? html`<details>
                                  <summary>Full generated YAML</summary>
                                  <pre tabindex="0">${this.generated.yaml}</pre>
                                </details>`
                              : html`<p class="help">
                                  Draft and check again to view the generated
                                  YAML after reloading.
                                </p>`
                          }
                          ${d.checks?.map((c) => html`<p class="help">${c}</p>`)}`
                      : nothing
                  }
                `
              : d.mode === 'expression'
                ? html`<label
                    >Expression<textarea
                      rows="4"
                      .value=${live(d.expression)}
                      @input=${(e: Event) => this.patch({ expression: valueOf(e) })}
                    ></textarea>
                  </label>`
                : html`<p class="help">
                    This rule applies to every call that reaches it.
                  </p>`
      }`;
  }
  private decision(): TemplateResult {
    const d = this.draft;
    const actions: Decision[] = ['allow', 'require_approval', 'deny'];
    if (this.model) actions.push('notify', 'redact');
    const facts = this.workflow && this.workflowFacts(this.workflow);
    return html`<div class="options decisions">
        ${actions.map(
          (action) =>
            html` <button
              class=${action}
              aria-pressed=${d.action === action}
              @click=${() => this.patch({ action })}
            >
              <sl-icon name=${ruleActionMeta(action).icon}></sl-icon>
              ${action === 'require_approval' ? 'Ask' : ruleActionLabel(action)}
            </button>`
        )}
      </div>
      <p>${ruleActionMeta(d.action).description}</p>
      ${
        d.target === 'model.request' &&
        (d.action === 'redact' || d.rewrite || d.detectors.classifier)
          ? html` <label class="choice"
                ><input
                  type="checkbox"
                  .checked=${d.rewrite}
                  @change=${() => this.patch({ rewrite: !d.rewrite })}
                />Rewrite flagged segments before sending upstream</label
              >
              ${d.detectors.classifier ? html`<p class="help">Classifier redaction requires rewriting flagged segments upstream.</p>` : nothing}`
          : nothing
      }
      ${
        d.action === 'require_approval'
          ? html`${!this.model ? approvalChoice(d.approval_behavior, (approval_behavior) => this.patch({ approval_behavior })) : nothing}<label
                >Who decides?<select
                  @change=${(e: Event) => this.patch({ workflow: valueOf(e) })}
                >
                  <option value="">Choose a route</option>
                  ${d.caller?.kind === 'member' ? html`<option value="member" ?selected=${this.memberDecides}>${memberDestination}</option>` : nothing}
                  ${this.workflows.map((w) => html`<option value=${w.id} ?selected=${w.id === d.workflow}>${routeChoiceLabel(w, this.workflows)}</option>`)}
                </select></label
              >
              ${this.memberDecides ? html`<p class="help">Sent to this member’s Inbox and personal notifications according to their preferences.</p>` : nothing}
              ${!this.memberDecides && !this.workflow && !(d.mode === 'words' && d.proposedWorkflow) ? html`<p class="help">Choose an available approval route or a different decision.</p>` : nothing}
              ${this.sharedWorkflow ? html`<p class="help">Other conditions also use this rule’s route. Keep the original destination.</p>` : nothing}
              ${facts ? html`<p class="help">${facts.people} · ${facts.channel} · ${facts.limit}</p>` : nothing}
              ${!this.model && !this.proposing && this.intentViewer !== undefined ? html`<approval-intent-setting .viewer=${this.intentViewer}></approval-intent-setting>` : nothing}
              ${
                this.canWorkflows && !this.proposing
                  ? html`<button class="link" @click=${this.openWorkflow}>
                        Create route
                      </button>
                      <a
                        href=${'/console/inbox/approval-routes' + (this.workflow ? '?edit_workflow=' + encodeURIComponent(this.workflow.id) : '')}
                        target="_blank"
                        rel="noopener"
                        >Manage routes ↗</a
                      >`
                  : nothing
              }`
          : nothing
      }`;
  }
  private check(): TemplateResult {
    const d = this.draft;
    return html`${
        d.caller
          ? html`<p><b>Only ${d.caller.label}</b> · Before general rules</p>
              <p class="help">${scopedPrecedence}</p>`
          : nothing
      }
      <div class="summary">
        ${(['scope', 'when', 'decision'] as const).map(
          (s, i) =>
            html` <button @click=${() => this.navigate(s)}>
              <small>${['Scope', 'When', 'Decision'][i]}</small>
              <span
                >${[this.scopeLabel, this.whenLabel, this.decisionLabel][i]}</span
              ><sl-icon name="pencil"></sl-icon>
            </button>`
        )}
      </div>
      ${
        this.model
          ? html`<label
              >Rule ID<input
                ?readonly=${!!this.storedModel}
                .value=${live(d.modelId)}
                @input=${(e: Event) => this.patch({ modelId: valueOf(e) })}
            /></label>`
          : this.tools.length > 1
            ? html` <details>
                  <summary>Review all ${this.tools.length} tools</summary>
                  <div class="list">
                    ${this.tools.map((t) => html`<p>${serverName(t)} · ${toolLabel(t)}</p>`)}
                  </div>
                </details>
                <p class="help">
                  ${this.proposing ? 'One proposal covers all selected tools. Another reviewer approves or declines all rules together.' : 'Saves one independent rule per selected tool, in sequence.'}
                  New tools will not be added automatically.
                </p>`
            : nothing
      }
      ${
        !this.problem('when') && this.expression
          ? html`<details>
              <summary>Exact condition</summary>
              <pre tabindex="0">${this.expression}</pre>
            </details>`
          : nothing
      }
      <label
        >${!this.model && d.action === 'deny' ? 'Denial message returned to the agent (optional)' : 'Description (optional)'}<textarea
          rows="2"
          .value=${live(d.description)}
          @input=${(e: Event) => this.patch({ description: valueOf(e) })}
        ></textarea>
      </label>
      <label class="choice"
        ><input
          type="checkbox"
          .checked=${d.enabled}
          @change=${() => this.patch({ enabled: !d.enabled })}
        />Enabled</label
      >`;
  }
  private simulationUnavailable(): TemplateResult {
    return html`<p class="help">
      Simulation is unavailable for this account or role.
    </p>`;
  }

  private effect(tool: Tool): TemplateResult {
    const d = this.draft;
    if (d.caller)
      return html`<p>
        Only ${d.caller.label} · ${toolLabel(tool)}.
        ${this.editing ? 'Keeps its position for this caller.' : 'Existing scoped rules run first.'}
        General rules still apply if no scoped rule matches.
      </p>`;
    if (!isToolDecision(d.action)) return html``;
    const expression = this.expression;
    const rule = {
      id: this.editing?.id || 'draft-1',
      priority: 0,
      description: d.description,
      action: d.action,
      condition_expression: expression,
      condition_type:
        this.editing && this.editing.condition_expression === expression
          ? this.editing.condition_type
          : 'auto',
      is_enabled: d.enabled,
      approval_workflow_id: d.action === 'require_approval' ? d.workflow : null,
    };
    const stored = [...(tool.access_rules || [])].sort(
      (a, b) => a.priority - b.priority || a.id.localeCompare(b.id)
    );
    const order = stored.filter((r) => r.id !== rule.id);
    const index = stored.findIndex(
      (r) => r.id === (this.anchor || this.editing)?.id
    );
    const ladder = [
      ...order.slice(0, index < 0 ? order.length : index),
      rule,
      ...(index < 0 ? [] : order.slice(index)),
    ].map((r, priority) => ({ ...r, priority }));
    const key = toolKey(tool);
    const samples = this.samples(tool);
    const simulator = !this.canSimulate
      ? this.simulationUnavailable()
      : html`<details>
          <summary>Test with sample arguments</summary>
          <policy-simulator
            .draftRule=${rule}
            .draftRuleId=${this.scoped ? undefined : this.editing?.id}
            .toolName=${tool.name}
            .server=${apiServer(tool)}
            .toolSchema=${tool.schema}
            .sampleContext=${{ context: { tool_source: tool.source }, ...(!this.scoped && tool.config_id ? { tool_configuration_id: tool.config_id } : {}), ...(this.anchor ? { draft_before_rule_id: this.anchor.id } : {}) }}
            .recentCalls=${samples}
          ></policy-simulator>
        </details>`;
    if (this.scoped)
      return html`<p>Scoped override for ${toolLabel(tool)}</p>
        ${simulator}`;
    const ladderView = html` <tool-rule-ladder
      readOnly
      .previewId=${rule.id}
      .tool=${{ ...tool, access_rules: ladder }}
      .workflows=${this.workflows}
      .mcpDefault=${this.mcpDefault}
      .nativeDefault=${this.nativeDefault}
    ></tool-rule-ladder>`;
    const grouped = this.tools.length > 1;
    const expanded = !grouped || this.expandedTool === key;
    return html`<section class="effect">
      ${
        grouped
          ? html`<h3>${serverName(tool)} · ${toolLabel(tool)}</h3>
              ${
                this.canSimulate
                  ? html`<button
                      class="link"
                      aria-expanded=${expanded}
                      aria-label=${(expanded ? 'Hide details for ' : 'Show calls and ladder for ') + toolLabel(tool)}
                      @click=${() => (this.expandedTool = expanded ? '' : key)}
                    >
                      ${expanded ? 'Hide details' : 'Show calls and ladder'}
                    </button>`
                  : nothing
              }`
          : nothing
      }
      ${
        !this.canSimulate
          ? ladderView
          : disclose(
              expanded,
              () =>
                html` <rule-call-preview
                  .toolName=${tool.name}
                  .server=${apiServer(tool)}
                  .source=${tool.source}
                  .configId=${tool.config_id || ''}
                  .ruleId=${this.editing?.id || ''}
                  .beforeId=${this.anchor?.id || ''}
                  .draft=${{ action: rule.action, condition_expression: expression, condition_type: rule.condition_type, is_enabled: d.enabled }}
                  .rules=${stored}
                  .calls=${samples}
                  .unavailable=${samples.length ? '' : this.callErrors.get(key) || (this.calls.has(key) ? '' : 'Loading recorded calls…')}
                >
                  ${ladderView}
                </rule-call-preview>`
            )
      }
      ${disclose(expanded || !this.canSimulate, () => simulator)}
      ${order.some((r, i) => i < (index < 0 ? order.length : index) && r.is_enabled && (!r.condition_expression || r.condition_expression === 'true')) ? html`<p class="warning">An earlier rule already matches every call.</p>` : nothing}
    </section>`;
  }
  private get revisedGeneration(): boolean {
    const d = this.draft;
    return (
      d.proposedAction !== d.action ||
      !d.enabled ||
      (d.action === 'require_approval' &&
        !!this.workflow &&
        d.proposedWorkflow !== this.workflow.name)
    );
  }

  private generatedReview(): TemplateResult | typeof nothing {
    const d = this.draft;
    const [tool] = this.tools;
    if (
      this.model ||
      d.mode !== 'words' ||
      d.proposed === undefined ||
      d.proposalScope !== JSON.stringify(d.keys) ||
      !tool ||
      this.tools.length !== 1
    )
      return nothing;
    const risk =
      tool.destructive_hint === true
        ? 'Server marks this tool as destructive'
        : tool.read_only_hint === false
          ? 'Server marks this tool as writable'
          : d.proposedWriteWarning;
    return html`
      ${
        d.action === 'require_approval' && d.proposedWorkflow && !this.workflow
          ? html`<p class="warning">
              The generated rule names “${d.proposedWorkflow}”. Choose an
              available route before continuing.
            </p>`
          : nothing
      }
      ${
        this.revisedGeneration
          ? html`<p class="help">
              The generated examples and YAML describe the original decision.
              Review the revised rule below.
            </p>`
          : nothing
      }
      ${
        !d.enabled || !tool.is_enabled
          ? html`<p class="help">
              ${serverName(tool)} / ${toolLabel(tool)} ·
              ${!d.enabled ? 'Rule disabled' : 'Tool disabled'}
            </p>`
          : toolMatchPreview([
              {
                server: serverName(tool),
                tool: toolLabel(tool),
                action: d.action,
                conditional: d.proposed.trim().toLowerCase() !== 'true',
                write_warning: d.action === 'allow' ? risk : null,
              },
            ])
      }
    `;
  }

  private preview(): TemplateResult {
    const d = this.draft;
    const count = this.tools.length;
    const subject = this.model
      ? this.scopeLabel.toLowerCase()
      : count > 1
        ? 'calls to these ' + count + ' tools'
        : 'calls to ' + this.scopeLabel;
    const invalid = this.invalid;
    if (invalid && invalid !== 'check')
      return html`<aside>
        <h3>Rule in words</h3>
        <p>${this.problem(invalid)}</p>
      </aside>`;
    const condition =
      this.whenLabel === 'Every call'
        ? ''
        : d.mode === 'call' && !this.model
          ? ' matching the selected arguments'
          : ' when ' + this.whenLabel;
    return html`<aside>
      <h3>Rule in words</h3>
      <p class="sentence">
        ${!d.enabled ? 'This rule is disabled. ' : nothing}<b class=${d.action}
          >${this.memberDecides ? 'Ask ' + this.memberName : this.decisionLabel}</b
        >${d.action === 'require_approval' ? ' to approve ' : d.action === 'notify' ? ' rule owners about ' : ' '}${subject}${condition}.
      </p>
      ${
        this.model
          ? html`<h3>Model rules</h3>
              <p>
                Checks ${this.scopeLabel.toLowerCase()} across all models.
                Recorded tool calls do not apply.
              </p>
              <p>
                ${this.models.filter((m) => m.target === d.target).length}
                existing rules for this target.
              </p>
              ${
                this.canSimulate
                  ? html`<policy-simulator
                      .draftModel=${this.modelRule}
                    ></policy-simulator>`
                  : this.simulationUnavailable()
              }`
          : html` ${count > 1 ? html`<h3>Effect on recent calls</h3>` : nothing}
            ${
              count > 3
                ? html`<div class="split">
                    <button
                      ?disabled=${!this.groupPage}
                      @click=${() => {
                        this.expandedTool = '';
                        this.groupPage--;
                        this.fetchCalls();
                      }}
                    >
                      Previous
                    </button>
                    ${this.groupPage * 3 + 1}–${Math.min(count, this.groupPage * 3 + 3)}
                    of ${count}
                    <button
                      ?disabled=${(this.groupPage + 1) * 3 >= count}
                      @click=${() => {
                        this.expandedTool = '';
                        this.groupPage++;
                        this.fetchCalls();
                      }}
                    >
                      Next
                    </button>
                  </div>`
                : nothing
            }
            ${repeat(this.groups, toolKey, (tool) => this.effect(tool))}`
      }
    </aside>`;
  }

  private get nextLabel(): string {
    if (this.saving) return this.proposing ? 'Submitting…' : 'Saving…';
    if (this.step === 'decision') return 'Check rule';
    if (this.step !== 'check') return 'Continue';
    if (!this.model && this.tools.length > 1)
      return `${this.proposing ? 'Propose' : 'Save'} ${this.tools.length} rules`;
    return this.proposing ? 'Propose change' : 'Save rule';
  }

  render() {
    if (this.editorSession && !this.builtin)
      return html`<write-rule
        .session=${this.editorSession}
        .address=${this.editorAddress}
      ></write-rule>`;
    if (this.builtin)
      return html`<builtin-agent-settings
        page="rule"
      ></builtin-agent-settings>`;
    const d = this.draft;
    const active = this.step;
    const showPreview =
      active === 'decision' || active === 'check' || d.reached === 3;
    const invalid = this.invalid;
    const back = this.scoped
      ? html`<b>Scoped override</b>`
      : html`<a class="back" href=${this.back}
          ><sl-icon name="arrow-left"></sl-icon>${this.backLabel}</a
        >`;
    if (!this.ready)
      return html`<main>
        ${back}
        <p role="status">${this.error || 'Opening rule…'}</p>
      </main>`;
    if (this.receipt)
      return html`<main>
        ${back}
        <section class="editor" role="status">
          <h2 tabindex="-1">Pending review</h2>
          <p>Proposal <code>${this.receipt}</code> was sent to the Inbox.</p>
          <p>
            The live rules are unchanged. ${this.reviewer} must approve this
            proposal.
          </p>
        </section>
      </main>`;
    return html`<main
      data-motion="page"
      data-agent-form=${this.model && !this.storedModel && this.params.get('detector') === 'classifier' ? 'rule.model' : nothing}
      class=${showPreview ? 'wide' : ''}
    >
      <header>
        ${back}<small
          >${this.editing || this.storedModel ? 'Edit rule' : 'New rule'} ·
          ${steps.indexOf(active) + 1} of 4</small
        >
      </header>
      ${this.breadcrumbs()}
      <div class="layout">
        <section class="editor">
          <h2 tabindex="-1" data-motion=${active}>${titles[active]}</h2>
          ${this.params.has('reopen') && this.editing ? html`<p role="status">Your proposed change is prefilled. Current rule: ${this.editing.action === 'require_approval' ? 'Ask' : this.editing.action === 'deny' ? 'Deny' : 'Allow'} · <code>${this.editing.condition_expression || 'true'}</code></p>` : nothing}
          ${this.proposing ? html`<p class="help">${this.reviewer} must approve your proposal in the Inbox before the rule changes.</p>` : nothing}
          ${this.workflowsUnavailable && this.needsWorkflow && (active === 'decision' || active === 'check') ? html`<p role="status">Approval routes are unavailable. Ask requires View requests (view_approvals).</p>` : nothing}
          <fieldset ?disabled=${this.saving}>
            ${active === 'scope' ? this.scope() : active === 'when' ? this.when() : active === 'decision' ? this.decision() : this.check()}
          </fieldset>
          ${this.storageWarning ? html`<p role="status">${this.storageWarning}</p>` : nothing}
          ${this.error ? html`<p role="alert">${this.error} ${this.duplicate ? html`<a href=${consoleHref(this.duplicate.href)}>Open existing rule</a>` : nothing}</p>` : nothing}
          ${invalid && steps.indexOf(invalid) < steps.indexOf(active) ? html`<button class="link" @click=${() => this.navigate(invalid)}>${this.problem(invalid)} Review ${invalid}</button>` : nothing}
          ${!this.scoped && (this.editing || this.storedModel) ? html`<button class="link deny" ?disabled=${this.saving} @click=${this.removeRule}>${this.proposing ? 'Propose removal' : 'Delete rule'}</button>` : nothing}
          ${active === 'decision' || active === 'check' ? this.generatedReview() : nothing}
          <footer>
            <button
              class="link"
              ?disabled=${this.saving}
              @click=${() => (this.scoped ? this.cancelScoped() : Router.go(this.back))}
            >
              Cancel
            </button>
            <button
              class="primary"
              ?disabled=${this.busy || this.saving}
              @click=${this.next}
            >
              ${this.nextLabel}
              ${active === 'check' ? nothing : html`<sl-icon name="arrow-right"></sl-icon>`}
            </button>
          </footer>
        </section>
        ${showPreview ? this.preview() : nothing}
        ${
          !this.proposing && this.canWorkflows && this.createWorkflow
            ? html`<approval-workflow-dialog
                open
                .viewer=${this.intentViewer}
                .existingPolicies=${this.workflows}
                .features=${this.features}
                @saved=${this.workflowCreated}
                @close=${(event: Event) => {
                  event.stopPropagation();
                  this.createWorkflow = false;
                }}
              ></approval-workflow-dialog>`
            : nothing
        }
      </div>
    </main>`;
  }
}
