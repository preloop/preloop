import './approval-readiness';
import './notification-policy';
import type { NotificationPolicy } from '../types';
import { approvalRouteLabel } from '../utils/approval-route-label';
import { focusTitle } from './tool-directory';
import {
  send,
  routeText,
  workflowUsage,
  duration,
  type Destination,
} from './rule-matches';
import { currentConsoleSession } from '../console-session';
import { validRouteWindow } from './answer-window';
import { confirmDialog } from './confirm-dialog';
import { savedBesideDraft } from './saved-beside-draft';
import { FormDraft } from '../controllers/form-draft';
import { failureText, gotNoAnswer } from '../utils/save-failure';
import './approval-intent-setting';
import './question-defaults-setting';
import { hasPermission } from '../permissions';
import type { IntentViewer } from './approval-intent-setting';
import {
  listChatConnections,
  listSlackChannels,
  type ChatConnection,
} from '../services/chat-api';
import { LitElement, html, css, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  ApiError,
  getUsers,
  getConfigurationCapabilities,
  getTeams,
  getAIModels,
  getApprovalWorkflow,
  createApprovalWorkflow,
  updateApprovalWorkflow,
  sendSlackTestMessage,
} from '../api';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import '@shoelace-style/shoelace/dist/components/range/range.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import './add-ai-model-modal';
import './notify-recipients-field.ts';
import type { NotifyRecipientsValue } from './notify-recipients-field.ts';
import { consoleDialogStyles } from '../styles/console-dialog';

/** What the API returns for a stored credential. Sending it back keeps it. */
const SAVED_CREDENTIAL = '••••••••';

export interface ApprovalWorkflow {
  id: string;
  name: string;
  description?: string;
  approval_type: string;
  channel?: string;
  user?: string;
  channel_configs?: {
    slack?: { url?: string; webhook_url?: string };
    slack_bot?: {
      connection_id: string;
      channel_id?: string;
      channel_name?: string;
      dms: boolean;
    };
    [key: string]: unknown;
  };
  approval_config?: {
    webhook_url?: string | null;
  };
  is_default?: boolean;
  approver_user_ids?: string[];
  approver_team_ids?: string[];
  close_on_decline?: boolean;
  approvals_required?: number;
  timeout_seconds?: number | null;
  expired_unanswered_30d?: number;
  timeout_decision?: 'decline' | 'approve';
  /** False while nobody chose timeout_decision and it is only the default. */
  timeout_decision_set?: boolean;
  /** Unset follows the account. */
  notification_policy?: NotificationPolicy | null;
  question_defaults_on_timeout?: boolean | null;
  escalation_user_ids?: string[];
  escalation_team_ids?: string[];
  ai_model?: string;
  ai_guidelines?: string;
  ai_confidence_threshold?: number;
  ai_fallback_behavior?: 'escalate' | 'approve' | 'deny';
  escalation_workflow_id?: string;
  wake_after_approval?: boolean;
  async_approval_enabled?: boolean;
}

interface AIModel {
  id: string;
  name: string;
  provider_name: string;
  model_identifier: string;
}

interface User {
  id: string;
  username: string | null;
  email: string | null;
}

interface Team {
  id: string;
  name: string;
}

/** What happens to an unanswered question whose agent named a default. */
type QuestionDefaults = 'account' | 'apply' | 'wait';

const QUESTION_DEFAULTS: Record<QuestionDefaults, string> = {
  account: 'Follow the account setting',
  apply: 'Use the default',
  wait: 'Wait for a person',
};

const questionDefaults = (route: ApprovalWorkflow | null): QuestionDefaults => {
  const own = route?.question_defaults_on_timeout;
  return own === true ? 'apply' : own === false ? 'wait' : 'account';
};

/** What a person entered. A webhook address is a credential, so it is not. */
interface TypedRoute {
  name: string;
  description: string;
  type: string;
  timeout: number | null;
  unanswered: 'decline' | 'approve';
  questions: QuestionDefaults;
  alerts?: NotificationPolicy | null;
  isDefault: boolean;
  wake?: boolean;
  isAsync: boolean;
  users: string[];
  teams: string[];
  closeOnDecline: boolean;
  required: number;
  aiModel: string;
  aiGuidelines: string;
  aiConfidence: number;
  aiFallback: 'escalate' | 'approve' | 'deny';
  escalation: string;
  channel: string;
  slackId: string;
  slackChannel: string;
  slackDms: boolean;
  webhook_url?: string;
  /** The saved route that this draft started from. */
  base: string;
}

/** What a saved route says, to see whether somebody changed it. */
const routeFacts = (route: ApprovalWorkflow | null): string =>
  route
    ? JSON.stringify([
        route.name,
        route.description || '',
        route.approval_type,
        route.timeout_seconds,
        route.timeout_decision,
        route.question_defaults_on_timeout ?? null,
        route.notification_policy ?? null,
        !!route.is_default,
        route.wake_after_approval !== false,
        !!route.async_approval_enabled,
        !!route.close_on_decline,
        route.approvals_required || 1,
        route.approver_user_ids || [],
        route.approver_team_ids || [],
        route.ai_model || '',
        route.ai_guidelines || '',
        route.ai_confidence_threshold,
        route.ai_fallback_behavior,
        route.escalation_workflow_id || '',
        route.channel || '',
        route.channel_configs?.slack_bot,
      ])
    : '';

@customElement('approval-workflow-dialog')
export class ApprovalWorkflowDialog extends LitElement {
  @property({ type: Boolean }) open = false;
  @property({ attribute: false }) viewer?: IntentViewer | null;
  @property({ type: Boolean, reflect: true }) reviewed = false;
  @property({ type: Number }) dependencies: number | null = 0;
  @state() private route?: Destination;
  @property() initialModel = '';

  @property({ type: Object }) policy: ApprovalWorkflow | null = null;
  @property({ type: Array }) existingPolicies: ApprovalWorkflow[] = [];
  @property({ type: Object }) features: { [key: string]: boolean | string[] } =
    {};

  /**
   * Check if advanced approvals feature is enabled (EE only).
   * This gates multi-user approvers and AI-driven approvals.
   */
  private _hasAdvancedApprovals(): boolean {
    return this._advancedApprovalsAllowed === true;
  }

  /** Without a list of grants the server decides. */
  private _hasGrant(permission: string): boolean {
    const grants = this.viewer?.permissions;
    return !Array.isArray(grants) || hasPermission(grants, permission);
  }

  @state() private _advancedApprovalsAllowed = false;
  @state() private _capabilitiesLoading = true;
  @state() private _loading = false;
  @state() private _error: string | null = null;
  /** The route as somebody else saved it while this form was open. */
  @state() private conflict?: ApprovalWorkflow;
  private base = '';
  private savedWebhook = '';
  private readonly draft = new FormDraft<TypedRoute>(this, {
    kind: 'route',
    read: () => ({
      name: this._name,
      description: this._description,
      type: this._approvalType,
      timeout: this._timeoutSeconds,
      unanswered: this._timeoutDecision,
      questions: this._questionDefaults,
      alerts: this._alerts,
      isDefault: this._isDefault,
      wake: this._wake,
      isAsync: this._asyncApprovalEnabled,
      users: this._approverUserIds,
      teams: this._approverTeamIds,
      closeOnDecline: this._closeOnDecline,
      required: this._approvalsRequired,
      aiModel: this._aiModel,
      aiGuidelines: this._aiGuidelines,
      aiConfidence: this._aiConfidenceThreshold,
      aiFallback: this._aiFallbackBehavior,
      escalation: this._escalationWorkflowId,
      channel: this._channel,
      slackId: this._slackId,
      slackChannel: this._slackChannel,
      slackDms: this._slackDms,
      // Named so that the draft store leaves it out and says so.
      webhook_url:
        this._webhookUrl === this.savedWebhook ? undefined : this._webhookUrl,
      base: this.base,
    }),
    // Inside another form, that form is the one to return to.
    address: () =>
      location.pathname === '/console/inbox/approval-routes'
        ? location.pathname +
          '?edit_workflow=' +
          encodeURIComponent(this.policy?.id ?? 'new')
        : '',
  });
  private directoryLoad = 0;
  @state() private usersError = '';
  @state() private teamsError = '';
  @state() private _users: User[] = [];
  @state() private _teams: Team[] = [];
  @state() private _aiModels: AIModel[] = [];
  @state() private _loadingModels = false;
  @state() private _showAddModelModal = false;

  // Form state
  @state() private _name = '';
  @state() private _description = '';
  @state() private _approvalType = 'standard';
  @state() private _timeoutSeconds: number | null = null;
  @state() private _timeoutDecision: 'decline' | 'approve' = 'decline';
  @state() private _alerts: NotificationPolicy | null = null;
  @state() private _questionDefaults: QuestionDefaults = 'account';
  @state() private _isDefault = false;
  @state() private _wake = true;
  @state() private _asyncApprovalEnabled = false;

  // Standard type fields
  @state() private _approverUserIds: string[] = [];
  @state() private _approverTeamIds: string[] = [];
  @state() private _closeOnDecline = true;
  @state() private _approvalsRequired = 1;

  // AI-driven type fields
  @state() private _aiModel = '';
  @state() private _aiGuidelines = '';
  @state() private _aiConfidenceThreshold = 0.8;
  @state() private _aiFallbackBehavior: 'escalate' | 'approve' | 'deny' =
    'escalate';
  @state() private _escalationWorkflowId = '';

  // Slack/Mattermost fields
  @state() private _channel = '';

  // Webhook fields
  @state() private _slackConnections: ChatConnection[] = [];
  @state() private _slackId = '';
  @state() private _slackChannels: { id: string; name: string }[] = [];
  @state() private _channelCursor = '';
  @state() private _channelError = '';
  @state() private _loadingSlackConnections = false;
  @state() private _loadingSlackChannels = false;
  @state() private _slackChannel = '';
  @state() private _slackDms = true;
  @state() private _webhookUrl = '';
  @state() private _slackTesting = false;
  @state() private _slackTestResult: { ok: boolean; message: string } | null =
    null;
  private _slackLoad = 0;
  private _channelLoad = 0;

  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: block;
      }

      sl-dialog::part(panel) {
        max-width: 650px;
      }

      :host([reviewed]) sl-dialog::part(title) {
        font-size: var(--console-stat-value);
        font-weight: 600;
      }
      :host([reviewed]) sl-dialog::part(footer) {
        border-top: 1px solid var(--console-hairline);
      }
      .routing-preview {
        line-height: 1.55;
        overflow-wrap: anywhere;
      }
      .routing-preview h3 {
        font-size: var(--console-text-card-title);
      }
      .routing-preview p {
        font-size: var(--console-text-body);
      }
      .routing-preview small {
        color: var(--console-meta-color);
      }
      @media (max-width: 767px) {
        :host([reviewed]) sl-dialog {
          --width: 100vw;
          --header-spacing: var(--sl-spacing-medium);
          --body-spacing: var(--sl-spacing-medium);
          --footer-spacing: var(--sl-spacing-medium);
        }
        :host([reviewed]) sl-dialog::part(panel) {
          height: 100dvh;
          max-height: 100dvh;
          max-width: 100vw;
          border-radius: 0;
        }
        :host([reviewed]) sl-dialog::part(footer) {
          padding-bottom: calc(
            var(--sl-spacing-medium) + env(safe-area-inset-bottom)
          );
        }
        :host([reviewed]) .form-row {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host([reviewed]) sl-dialog {
          --sl-input-height-medium: 44px;
          --sl-input-height-small: 44px;
        }
        :host([reviewed]) sl-switch {
          min-height: 44px;
          align-content: center;
        }
      }
      .slack-steps {
        margin: 0 0 0.75rem;
        padding-left: 1.25rem;
        font-size: var(--console-text-body, 14px);
        line-height: 1.5;
      }

      .slack-steps li + li {
        margin-top: 0.25rem;
      }

      .slack-steps a,
      .slack-guide a {
        color: var(--console-link-color, var(--sl-color-primary-600));
      }

      .slack-steps code {
        font-family: var(--sl-font-mono);
        font-size: 0.8125rem;
      }

      .slack-guide {
        margin: 0 0 1rem;
        font-size: var(--console-text-meta, 13px);
        color: var(--console-meta-color, var(--sl-color-neutral-600));
      }

      .slack-test {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.5rem;
        margin-top: 0.5rem;
        font-size: var(--console-text-meta, 13px);
      }

      .slack-test .test-ok {
        color: var(--sl-color-success-800);
      }

      .slack-test .test-failed {
        color: var(--sl-color-danger-800);
      }

      .form-field {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
        margin-bottom: var(--sl-spacing-medium);
      }

      .form-label {
        font-size: var(--sl-font-size-small);
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-700);
      }

      .form-label.required::after {
        content: ' *';
        color: var(--sl-color-danger-600);
      }

      .form-row {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--sl-spacing-medium);
      }

      .workflow-type-row {
        grid-template-columns: minmax(0, 1fr);
      }

      @media (max-width: 520px) {
        .workflow-type-row {
          grid-template-columns: minmax(0, 1fr);
        }
      }

      .type-section {
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        margin-bottom: var(--sl-spacing-medium);
      }

      .type-section-header {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        color: var(--sl-color-neutral-700);
        font-weight: 500;
        margin-bottom: var(--sl-spacing-medium);
      }

      .ai-section {
        background: var(--sl-color-primary-50);
        border-color: var(--sl-color-primary-200);
      }

      .ai-section .type-section-header {
        color: var(--sl-color-primary-700);
      }

      .dialog-footer {
        display: flex;
        justify-content: flex-end;
        gap: var(--sl-spacing-small);
      }

      .threshold-display {
        display: flex;
        justify-content: space-between;
        font-size: var(--sl-font-size-x-small);
        color: var(--console-meta-color);
        margin-top: var(--sl-spacing-2x-small);
      }

      .add-model-link {
        display: inline-flex;
        align-items: center;
        gap: var(--sl-spacing-2x-small);
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-primary-600);
        cursor: pointer;
        margin-top: var(--sl-spacing-x-small);
      }

      .add-model-link:hover {
        text-decoration: underline;
      }

      sl-divider {
        --spacing: var(--sl-spacing-medium);
      }
    `,
  ];

  willUpdate(changedProperties: PropertyValues<this>) {
    if (
      changedProperties.has('policy') ||
      (changedProperties.has('open') && this.open)
    ) {
      this.draft.stop();
      this.route = undefined;
      this.conflict = undefined;
      this._error = null;
      this._populateForm();
      if (this.reviewed && this.initialModel) {
        this._approvalType = 'ai_driven';
        this._aiModel = this.initialModel;
      }
      if (this.open) {
        this.base = routeFacts(this.policy);
        this.savedWebhook = this._webhookUrl;
        this._putBack(this.draft.begin(this.policy?.id ?? 'new'));
        void this._loadSlackConnections();
        if (changedProperties.has('open')) void this._loadData();
      }
    } else if (changedProperties.has('open')) {
      this.draft.stop();
      this.directoryLoad++;
      this._slackLoad++;
      this._channelLoad++;
    }
  }

  protected updated(changes: PropertyValues<this>): void {
    if (this.reviewed && this.open && changes.has('open'))
      void focusTitle(this);
  }

  private _putBack(typed?: TypedRoute): void {
    if (!typed) return;
    this._name = typed.name;
    this._description = typed.description;
    this._approvalType = typed.type;
    this._timeoutSeconds = typed.timeout;
    this._timeoutDecision = typed.unanswered;
    this._alerts = typed.alerts ?? null;
    this._questionDefaults = typed.questions ?? 'account';
    this._isDefault = typed.isDefault;
    this._wake = typed.wake ?? true;
    this._asyncApprovalEnabled = typed.isAsync;
    this._approverUserIds = typed.users;
    this._approverTeamIds = typed.teams;
    this._closeOnDecline = typed.closeOnDecline;
    this._approvalsRequired = typed.required;
    this._aiModel = typed.aiModel;
    this._aiGuidelines = typed.aiGuidelines;
    this._aiConfidenceThreshold = typed.aiConfidence;
    this._aiFallbackBehavior = typed.aiFallback;
    this._escalationWorkflowId = typed.escalation;
    this._channel = typed.channel;
    this._slackId = typed.slackId;
    this._slackChannel = typed.slackChannel;
    this._slackDms = typed.slackDms;
    this.base = typed.base;
  }

  /** Forget the draft and show the route as it is saved, or an empty form. */
  private _startOver(): void {
    this.draft.finish();
    this.conflict = undefined;
    this._error = null;
    this._populateForm();
    this.base = routeFacts(this.policy);
    this.draft.begin(this.policy?.id ?? 'new');
    this.requestUpdate();
  }

  /** Whether somebody saved this route after the form opened. */
  private async _changedElsewhere(): Promise<boolean> {
    if (!this.policy) return false;
    const id = this.policy.id;
    // The review itself reports a route that cannot be read any more.
    const saved: ApprovalWorkflow | undefined = await getApprovalWorkflow(
      encodeURIComponent(id)
    ).catch(() => undefined);
    if (saved?.id !== id || this.policy?.id !== id) return false;
    if (routeFacts(saved) === this.base) return false;
    this.route = undefined;
    this.conflict = saved;
    return true;
  }

  private _renderConflict(): unknown {
    const saved = this.conflict;
    if (!saved) return '';
    const answer = (value?: string): string =>
      value === 'approve' ? 'Approve' : 'Deny';
    const people = (users?: string[], teams?: string[]): string =>
      `${users?.length ?? 0} people, ${teams?.length ?? 0} teams`;
    return savedBesideDraft({
      what: 'route',
      rows: [
        ['Name', saved.name, this._name],
        [
          'Description',
          saved.description || 'None',
          this._description || 'None',
        ],
        [
          'Timeout',
          saved.timeout_seconds
            ? duration(saved.timeout_seconds)
            : 'Account setting',
          this._timeoutSeconds
            ? duration(this._timeoutSeconds)
            : 'Account setting',
        ],
        [
          'If nobody answers',
          answer(saved.timeout_decision),
          answer(this._timeoutDecision),
        ],
        [
          'Unanswered questions',
          QUESTION_DEFAULTS[questionDefaults(saved)],
          QUESTION_DEFAULTS[this._questionDefaults],
        ],
        [
          'Approvers',
          people(saved.approver_user_ids, saved.approver_team_ids),
          people(this._approverUserIds, this._approverTeamIds),
        ],
      ],
      keep: () => {
        this.base = routeFacts(saved);
        this.conflict = undefined;
        void focusTitle(this);
      },
      useSaved: () => {
        this.policy = saved;
        this._startOver();
        void focusTitle(this);
      },
    });
  }

  private async _loadData(): Promise<void> {
    const load = ++this.directoryLoad;
    this._users = [];
    this._teams = [];
    this.usersError = this.teamsError = '';
    const failure = (kind: 'users' | 'teams', error: unknown): string =>
      error instanceof ApiError && error.status === 403
        ? `To list ${kind}, ask for view_${kind}.`
        : `Could not load ${kind}. Reopen the route to retry.`;
    try {
      const capabilities = await getConfigurationCapabilities().catch(() => ({
        advanced_approvals: false,
      }));
      if (load !== this.directoryLoad) return;
      this._advancedApprovalsAllowed = capabilities.advanced_approvals === true;
      this._capabilitiesLoading = false;
      // Users, teams, and AI models are only needed for multi-user approver
      // selection and AI-driven approvals (EE features).  In OSS the
      // endpoints don't exist, so skip them to avoid 404s.
      if (this._hasAdvancedApprovals()) {
        await Promise.all([
          getUsers().then(
            (data) => {
              if (load === this.directoryLoad) this._users = data.users || [];
            },
            (error: unknown) => {
              if (load === this.directoryLoad)
                this.usersError = failure('users', error);
            }
          ),
          getTeams().then(
            (data) => {
              if (load === this.directoryLoad) this._teams = data.teams || [];
            },
            (error: unknown) => {
              if (load === this.directoryLoad)
                this.teamsError = failure('teams', error);
            }
          ),
          this._loadAIModels(),
        ]);
      }
    } catch (error) {
      console.error('Failed to load data:', error);
    }
  }

  private async _loadSlackConnections() {
    const load = ++this._slackLoad;
    this._channelLoad++;
    this._loadingSlackChannels = false;
    this._slackChannels = [];
    this._channelCursor = this._channelError = '';
    this._loadingSlackConnections = true;
    const result = await listChatConnections().catch(() => ({
      connections: [],
    }));
    if (load !== this._slackLoad) return;
    this._slackConnections = (result.connections ?? []).filter(
      (item) => item.provider === 'slack' && item.enabled
    );
    this._loadingSlackConnections = false;
    if (this._approvalType === 'slack_bot') void this._listSlackChannels();
  }

  private async _loadAIModels() {
    this._loadingModels = true;
    try {
      const models = await getAIModels();
      this._aiModels = models || [];
    } catch (error) {
      console.error('Failed to load AI models:', error);
      this._aiModels = [];
    } finally {
      this._loadingModels = false;
    }
  }

  private _populateForm() {
    if (this.policy) {
      this._name = this.policy.name || '';
      this._description = this.policy.description || '';
      // Preserve an existing workflow's type while loading account capabilities.
      // Older default workflows were stored with approval_type="manual"
      // (a legacy synonym for the in-UI human-approval flow). The dialog's
      // dropdown only renders "standard" for that case, so normalise here
      // — otherwise the type field appears blank in the editor.
      const rawType = this.policy.approval_type || 'standard';
      const policyType = rawType === 'manual' ? 'standard' : rawType;
      const destination = this.policy.channel_configs?.slack_bot;
      const slackWebhook = this.policy.channel_configs?.slack;
      this._approvalType = destination
        ? 'slack_bot'
        : slackWebhook?.url || slackWebhook?.webhook_url
          ? 'slack'
          : policyType;
      this._slackId = destination?.connection_id || '';
      this._slackChannel = destination?.channel_id || '';
      this._slackDms = destination?.dms ?? true;
      this._timeoutSeconds = this.policy.timeout_seconds ?? null;
      this._timeoutDecision = this.policy.timeout_decision ?? 'decline';
      this._alerts = this.policy.notification_policy ?? null;
      this._questionDefaults = questionDefaults(this.policy);
      this._isDefault = this.policy.is_default || false;
      this._wake = this.policy?.wake_after_approval !== false;
      this._asyncApprovalEnabled = this.policy?.async_approval_enabled ?? false;

      // Standard fields
      this._approverUserIds = this.policy.approver_user_ids || [];
      this._approverTeamIds = this.policy.approver_team_ids || [];
      this._closeOnDecline = this.policy.close_on_decline ?? false;
      this._approvalsRequired = this.policy.approvals_required || 1;

      // AI-driven fields
      this._aiModel = this.policy.ai_model || '';
      this._aiGuidelines = this.policy.ai_guidelines || '';
      this._aiConfidenceThreshold = this.policy.ai_confidence_threshold ?? 0.8;
      this._aiFallbackBehavior = this.policy.ai_fallback_behavior || 'escalate';
      this._escalationWorkflowId = this.policy.escalation_workflow_id || '';

      // Slack/Mattermost/Webhook
      this._channel = this.policy.channel || '';
      this._webhookUrl =
        slackWebhook?.url ||
        slackWebhook?.webhook_url ||
        this.policy.approval_config?.webhook_url ||
        '';
    } else {
      this._resetForm();
    }
  }

  private _resetForm() {
    this._name = '';
    this._description = '';
    this._approvalType = 'standard';
    this._slackId = this._slackChannel = '';
    this._slackDms = true;
    this._timeoutSeconds = null;
    this._timeoutDecision = 'decline';
    this._alerts = null;
    this._questionDefaults = 'account';
    this._isDefault = false;
    this._wake = true;
    this._asyncApprovalEnabled = false;
    this._approverUserIds = [];
    this._approverTeamIds = [];
    this._closeOnDecline = true;
    this._approvalsRequired = 1;
    this._aiModel = '';
    this._aiGuidelines = '';
    this._aiConfidenceThreshold = 0.8;
    this._aiFallbackBehavior = 'escalate';
    this._escalationWorkflowId = '';
    this._channel = '';
    this._webhookUrl = '';
    this._error = null;
  }

  private _handleClose() {
    this.dispatchEvent(
      new CustomEvent('close', { bubbles: true, composed: true })
    );
  }

  private _isFormValid(): boolean {
    if (!this._name.trim()) return false;
    if (!validRouteWindow(this._timeoutSeconds, this.policy?.timeout_seconds))
      return false;

    switch (this._approvalType) {
      case 'standard':
      case 'slack_bot':
        if (
          this._approvalType === 'slack_bot' &&
          (!this._slackConnections.some(
            (c) => c.id === this._selectedSlackId()
          ) ||
            (this._slackChannel &&
              !/^[CG][A-Z0-9]{2,30}$/.test(this._slackChannel)) ||
            (!this._slackChannel && !this._slackDms))
        )
          return false;
        // In EE mode, approvers are required; in OSS (single-user) they are not
        if (this._hasAdvancedApprovals()) {
          return (
            this._approverUserIds.length > 0 || this._approverTeamIds.length > 0
          );
        }
        return true;
      case 'ai_driven':
        // AI model is required
        return !!this._aiModel;
      case 'slack':
      case 'mattermost':
      case 'teams':
      case 'webhook':
        // Incoming webhook URL is required
        return !!this._webhookUrl.trim();
      default:
        return true;
    }
  }

  private async _handleSave() {
    if (this._loading) return;
    if (!this._isFormValid()) {
      this._error = 'Please fill in all required fields';
      return;
    }

    this._loading = true;
    this._error = null;

    try {
      const policyData: any = {
        name: this._name.trim(),
        description: this._description.trim() || null,
        approval_type:
          this._approvalType === 'slack_bot' ? 'standard' : this._approvalType,
        timeout_seconds: this._timeoutSeconds,
        timeout_decision: this._timeoutDecision,
        notification_policy: this._alerts,
        question_defaults_on_timeout:
          this._questionDefaults === 'account'
            ? null
            : this._questionDefaults === 'apply',
        close_on_decline: this._closeOnDecline,
        is_default: this._isDefault,
        wake_after_approval: this._wake,
        async_approval_enabled: this._asyncApprovalEnabled,
      };

      const channels = { ...this.policy?.channel_configs };
      if (this._approvalType === 'slack_bot') {
        delete channels.slack;
        channels.slack_bot = {
          connection_id: this._selectedSlackId(),
          channel_id: this._slackChannel,
          channel_name: this._slackChannels.find(
            (c) => c.id === this._slackChannel
          )?.name,
          dms: this._slackDms,
        };
        policyData.channel_configs = channels;
        if (this.policy?.approval_config?.webhook_url) {
          // Leaving a saved credential out keeps it; null removes it.
          policyData.approval_config = {
            ...this.policy.approval_config,
            webhook_url: null,
          };
        }
      } else if (channels.slack_bot) {
        delete channels.slack_bot;
        policyData.channel_configs = channels;
      }
      // Type-specific fields
      switch (this._approvalType) {
        case 'slack_bot':
        case 'standard':
          // Only send multi-user approval fields in EE mode
          if (this._hasAdvancedApprovals()) {
            policyData.approver_user_ids = this._approverUserIds;
            policyData.approver_team_ids = this._approverTeamIds;
            policyData.approvals_required = this._approvalsRequired;
          }
          break;

        case 'ai_driven':
          policyData.ai_model = this._aiModel;
          policyData.ai_guidelines = this._aiGuidelines || null;
          policyData.ai_confidence_threshold = this._aiConfidenceThreshold;
          policyData.ai_fallback_behavior = this._aiFallbackBehavior;
          if (
            this._aiFallbackBehavior === 'escalate' &&
            this._escalationWorkflowId
          ) {
            policyData.escalation_workflow_id = this._escalationWorkflowId;
          }
          break;

        case 'slack':
          if (channels.slack) {
            const field = channels.slack.url ? 'url' : 'webhook_url';
            policyData.channel_configs = {
              ...channels,
              slack: { ...channels.slack, [field]: this._webhookUrl.trim() },
            };
            policyData.channel = this._channel.trim();
            break;
          }
        // Legacy workflows store their webhook in approval_config.
        case 'mattermost':
        case 'teams':
          policyData.approval_config = {
            webhook_url: this._webhookUrl.trim(),
          };
          policyData.channel = this._channel.trim();
          break;

        case 'webhook':
          policyData.approval_config = {
            webhook_url: this._webhookUrl.trim(),
          };
          break;
      }

      let savedPolicy;
      if (this.reviewed) {
        policyData.approval_mode =
          this._approvalType === 'ai_driven' ? 'ai_driven' : 'standard';
        if (
          this._approvalType === 'standard' &&
          this.policy?.channel_configs?.slack
        ) {
          delete channels.slack;
          policyData.channel_configs = channels;
        }
        const body = {
          workflow_id: this.policy?.id,
          settings: policyData,
          revision: this.route?.revision,
        };
        if (!this.route) {
          if (await this._changedElsewhere()) return;
          this.route = await send<Destination>('/routing', body);
          this.draft.stepped();
          await this.updateComplete;
          this.renderRoot
            .querySelector<HTMLElement>('.routing-preview h3')
            ?.focus();
          return;
        }
        savedPolicy = await send<ApprovalWorkflow>('/routing', body);
      } else if (this.policy) {
        savedPolicy = await updateApprovalWorkflow(this.policy.id, policyData);
      } else {
        savedPolicy = await createApprovalWorkflow(policyData);
      }

      this.dispatchEvent(
        new CustomEvent('saved', {
          detail: { policy: savedPolicy },
          bubbles: true,
          composed: true,
        })
      );
      this.draft.finish();
      this._handleClose();
    } catch (error) {
      this._error = failureText(
        error,
        !this.reviewed || !!this.route,
        'Could not save the approval route.'
      );
      // Without an answer the review still holds. A refusal needs a new one.
      if (!gotNoAnswer(error)) {
        this.route = undefined;
        if (this.reviewed) await this._changedElsewhere();
      }
    } finally {
      this._loading = false;
    }
  }

  private _handleAddModel() {
    this._showAddModelModal = true;
  }

  private _handleAddModelModalClose() {
    this._showAddModelModal = false;
  }

  private async _handleModelCreated() {
    this._showAddModelModal = false;
    // Refresh the AI models list so the newly created model appears
    await this._loadAIModels();
  }

  private async _listSlackChannels(more = false) {
    const id = this._selectedSlackId();
    if (!this._slackConnections.some((connection) => connection.id === id))
      return;
    const load = ++this._channelLoad;
    this._loadingSlackChannels = true;
    this._channelError = '';
    if (!more) {
      this._slackChannels = [];
      this._channelCursor = '';
    }
    try {
      const savedChannel = /^[CG][A-Z0-9]{2,30}$/.test(this._slackChannel)
        ? this._slackChannel
        : '';
      const result = await listSlackChannels(
        id,
        this._channelCursor,
        more ? '' : savedChannel
      );
      if (load !== this._channelLoad) return;
      this._slackChannels = [
        ...this._slackChannels,
        ...result.channels.filter(
          (channel) =>
            !this._slackChannels.some((known) => known.id === channel.id)
        ),
      ];
      this._channelCursor = result.next_cursor;
    } catch (error) {
      if (load !== this._channelLoad) return;
      this._channelError =
        error instanceof Error ? error.message : 'Enter a channel ID below.';
    } finally {
      if (load === this._channelLoad) this._loadingSlackChannels = false;
    }
  }

  private _selectedSlackId(): string {
    return this._slackId || this._slackConnections[0]?.id || '';
  }

  private _renderTypeSpecificFields() {
    switch (this._approvalType) {
      case 'slack_bot':
        if (this._loadingSlackConnections) {
          return html`<p role="status">Loading Slack workspaces…</p>`;
        }
        return html`<sl-select
            label="Slack workspace"
            placeholder="Select a connected workspace"
            .value=${this._selectedSlackId()}
            @sl-change=${(e: Event) => {
              this._slackId = (e.target as HTMLSelectElement).value;
              this._slackChannel = '';
              void this._listSlackChannels();
            }}
          >
            ${this._slackConnections.map((c) => html`<sl-option value=${c.id}>${c.name}</sl-option>`)}
          </sl-select>
          <sl-select
            label="Slack channel"
            placeholder=${this._loadingSlackChannels ? 'Loading Slack channels…' : ''}
            ?disabled=${this._loadingSlackChannels && !this._slackChannels.length}
            .value=${this._loadingSlackChannels && !this._slackChannels.length ? '' : this._slackChannel || 'none'}
            @sl-change=${(e: Event) => {
              const v = (e.target as HTMLSelectElement).value;
              this._slackChannel = v === 'none' ? '' : v;
            }}
          >
            <sl-option value="none">No channel</sl-option>
            ${this._slackChannel && !this._slackChannels.some((c) => c.id === this._slackChannel) ? html`<sl-option value=${this._slackChannel}>${this._slackChannel}</sl-option>` : ''}
            ${this._slackChannels.map((c) => html`<sl-option value=${c.id}>#${c.name}</sl-option>`)}
          </sl-select>
          ${this._channelCursor ? html`<sl-button ?loading=${this._loadingSlackChannels} @click=${() => this._listSlackChannels(true)}>Load more channels</sl-button>` : ''}
          ${this._channelError ? html`<p role="status">${this._channelError}</p>` : ''}
          <details>
            <summary>Enter channel ID</summary>
            <sl-input
              label="Slack channel ID"
              help-text="Invite the app to the channel. Copy the ID from the bottom of its About tab. Everyone in the channel can read the approval."
              .value=${this._slackChannel}
              @sl-input=${(e: Event) => (this._slackChannel = (e.target as HTMLInputElement).value.trim())}
            ></sl-input>
          </details>
          <label
            ><input
              type="checkbox"
              .checked=${this._slackDms}
              @change=${(e: Event) => (this._slackDms = (e.target as HTMLInputElement).checked)}
            />
            Send to approvers’ DMs</label
          >
          ${this._renderStandardFields()}`;
      case 'standard':
        return this._renderStandardFields();
      case 'ai_driven':
        return this._renderAIDrivenFields();
      case 'slack':
      case 'mattermost':
      case 'teams':
        return this._renderChannelFields();
      case 'webhook':
        return this._renderWebhookFields();
      default:
        return null;
    }
  }

  private _renderStandardFields() {
    // In open-source (single-user) mode, there's no need to select
    // approvers or require multiple approvals — the sole user approves.
    if (!this._hasAdvancedApprovals()) {
      return html`<p>
        One person decides each request. Multiple approvers, team routing,
        quorum and escalations require advanced approvals.
      </p>`;
    }

    return html`
      <div class="type-section">
        <div class="type-section-header">
          <sl-icon name="people"></sl-icon>
          Human Approval Settings
        </div>

        ${this.usersError || this.teamsError ? html`<p role="status">${this.usersError} ${this.teamsError}</p>` : ''}
        <notify-recipients-field
          label="Approvers"
          .required=${true}
          .showCustomEmails=${false}
          .users=${this._users}
          .teams=${this._teams}
          .userIds=${this._approverUserIds}
          .teamIds=${this._approverTeamIds}
          helpText="Select one or more users or teams who can approve requests."
          @notify-recipients-change=${this._handleApproverRecipientsChange}
        ></notify-recipients-field>

        <div class="form-field">
          <label class="form-label">Approvals Required</label>
          <sl-input
            aria-label="Approvals required"
            type="number"
            min="1"
            .value=${String(this._approvalsRequired)}
            @sl-input=${(e: any) =>
              (this._approvalsRequired = parseInt(e.target.value) || 1)}
          ></sl-input>
          <small style="color: var(--console-meta-color);">
            Number of approvals needed before the action can proceed.
          </small>
        </div>
      </div>
    `;
  }

  private _handleApproverRecipientsChange(
    event: CustomEvent<NotifyRecipientsValue>
  ) {
    this._approverUserIds = event.detail.userIds;
    this._approverTeamIds = event.detail.teamIds;
  }

  private _renderAIDrivenFields() {
    const standardPolicies = this.existingPolicies.filter(
      (p) => p.approval_type === 'standard' && p.id !== this.policy?.id
    );

    return html`
      <div class="type-section ai-section">
        <div class="type-section-header">
          <sl-icon name="robot"></sl-icon>
          AI Approval Settings
        </div>

        <div class="form-field">
          <label class="form-label required">AI Model</label>
          <sl-select
            aria-label="AI model"
            hoist
            placeholder=${
              this._loadingModels ? 'Loading models…' : 'Select an AI model...'
            }
            .value=${this._aiModel}
            @sl-change=${(e: any) => (this._aiModel = e.target.value)}
            ?disabled=${this._loadingModels}
          >
            ${this._aiModels.map(
              (model) => html`
                <sl-option value=${model.model_identifier}>
                  ${model.name} (${model.provider_name})
                </sl-option>
              `
            )}
          </sl-select>
          ${
            this._aiModels.length === 0 && !this._loadingModels
              ? html`
                  <div class="add-model-link" @click=${this._handleAddModel}>
                    <sl-icon name="plus-circle"></sl-icon>
                    Configure an AI model first
                  </div>
                `
              : html`
                  <div class="add-model-link" @click=${this._handleAddModel}>
                    <sl-icon name="plus-circle"></sl-icon>
                    Add new model
                  </div>
                `
          }
        </div>

        <div class="form-field">
          <label class="form-label">Guidelines</label>
          <sl-textarea
            aria-label="AI approval guidelines"
            .value=${this._aiGuidelines}
            @sl-input=${(e: any) => (this._aiGuidelines = e.target.value)}
            placeholder="APPROVE if:
- Read-only operations
- Non-production environments

DENY if:
- Production data modifications
- Credential access"
            rows="6"
          ></sl-textarea>
          <small style="color: var(--console-meta-color);">
            Instructions for the AI to determine when to approve or deny.
          </small>
        </div>

        <div class="form-field">
          <label class="form-label">
            Confidence Threshold:
            ${Math.round(this._aiConfidenceThreshold * 100)}%
          </label>
          <sl-range
            aria-label="AI confidence threshold"
            .value=${this._aiConfidenceThreshold * 100}
            @sl-input=${(e: any) =>
              (this._aiConfidenceThreshold = Number(e.target.value) / 100)}
            min="0"
            max="100"
            step="5"
          ></sl-range>
          <div class="threshold-display">
            <span>0% (any confidence)</span>
            <span>100% (only full confidence)</span>
          </div>
        </div>

        <p class="threshold-explanation">
          At or above ${Math.round(this._aiConfidenceThreshold * 100)}%, the
          AI's approve or deny decision is applied. Below this threshold, or
          when the AI is uncertain, Preloop uses the selected fallback below.
        </p>

        <div class="form-field">
          <label class="form-label">When Uncertain</label>
          <sl-radio-group
            aria-label="AI fallback behavior"
            .value=${this._aiFallbackBehavior}
            @sl-change=${(e: any) =>
              (this._aiFallbackBehavior = e.target.value)}
          >
            <sl-radio value="escalate">Escalate to human approvers</sl-radio>
            <sl-radio value="approve">Approve automatically</sl-radio>
            <sl-radio value="deny">Deny automatically</sl-radio>
          </sl-radio-group>
        </div>

        ${
          this._aiFallbackBehavior === 'escalate'
            ? html`
                <div class="form-field">
                  ${
                    this.reviewed
                      ? html`<rule-picker
                          kind="workflows"
                          source="standard"
                          label="Escalation route"
                          placeholder="Choose a route"
                          .session=${currentConsoleSession()}
                          .selected=${this._escalationWorkflowId}
                          .omit=${this.policy?.id || ''}
                          @choose=${(event: CustomEvent) => (this._escalationWorkflowId = event.detail?.id || '')}
                        ></rule-picker>`
                      : html`<label class="form-label">Escalation route</label>
                          <sl-select
                            aria-label="Escalation route"
                            hoist
                            .value=${this._escalationWorkflowId}
                            @sl-change=${(e: any) =>
                              (this._escalationWorkflowId = e.target.value)}
                            placeholder="Select a route for escalation..."
                            clearable
                          >
                            ${standardPolicies.map(
                              (p) => html`
                                <sl-option value=${p.id}
                                  >${approvalRouteLabel(p.name)}</sl-option
                                >
                              `
                            )}
                          </sl-select>`
                  }
                  <small style="color: var(--console-meta-color);">
                    The approval route to use when AI confidence is below
                    threshold.
                  </small>
                </div>
              `
            : ''
        }
      </div>
    `;
  }

  /** The four steps on Slack's side, so nobody has to guess the URL. */
  private _renderSlackSteps() {
    return html`
      <ol class="slack-steps" data-testid="slack-steps">
        <li>
          <a
            href=${
              'https://api.slack.com/apps?new_app=1&manifest_json=' +
              encodeURIComponent(
                JSON.stringify({
                  display_information: { name: 'Preloop approval notices' },
                  oauth_config: { scopes: { bot: ['incoming-webhook'] } },
                  settings: {
                    incoming_webhooks: { incoming_webhooks_enabled: true },
                  },
                })
              )
            }
            target="_blank"
            rel="noopener"
            >Create the Slack app from the incoming-webhook manifest</a
          >
          and choose your workspace.
        </li>
        <li>
          If creating it manually, choose <strong>Pick features</strong> and add
          the <code>incoming-webhook</code> scope under OAuth &amp; Permissions.
          Open <strong>Incoming Webhooks</strong> and turn on
          <strong>Activate Incoming Webhooks</strong>.
        </li>
        <li>
          Click <strong>Add New Webhook to Workspace</strong>, pick the channel
          for approval requests and click <strong>Allow</strong>.
        </li>
        <li>
          Copy the webhook URL (it starts with
          <code>https://hooks.slack.com/services/</code>) and paste it below.
        </li>
      </ol>
      <p class="slack-guide">
        Each request arrives with a <strong>Review</strong> button that opens it
        in Preloop to approve or deny.
        <a
          href="https://docs.preloop.ai/guide/approvals/slack"
          target="_blank"
          rel="noopener"
          >Slack approvals guide</a
        >
      </p>
    `;
  }

  private async _sendSlackTest() {
    if (this._slackTesting) return;
    if (
      this.reviewed &&
      !(await confirmDialog({
        title: 'Send test to Slack?',
        message:
          'Preloop test message. Approval requests from this route will appear in this channel with a Review button.',
        confirmLabel: 'Send test',
        variant: 'primary',
      }))
    )
      return;
    this._slackTesting = true;
    this._slackTestResult = null;
    try {
      this._slackTestResult = await sendSlackTestMessage(
        this._webhookUrl === SAVED_CREDENTIAL && this.policy
          ? { workflow_id: this.policy.id }
          : { webhook_url: this._webhookUrl }
      );
    } catch {
      this._slackTestResult = {
        ok: false,
        message: 'Could not reach Preloop. Try again.',
      };
    } finally {
      this._slackTesting = false;
    }
  }

  private _renderChannelFields() {
    const typeName =
      this._approvalType === 'teams'
        ? 'Teams Workflows'
        : this._approvalType === 'slack'
          ? 'Slack'
          : 'Mattermost';

    return html`
      <div class="type-section">
        <div class="type-section-header">
          <sl-icon name="chat-square-text"></sl-icon>
          ${typeName} Settings
        </div>

        ${this._approvalType === 'slack' ? this._renderSlackSteps() : ''}
        <div class="form-field">
          <label class="form-label required">Incoming Webhook URL</label>
          <sl-input
            aria-label="Webhook URL"
            type=${
              this._approvalType === 'slack' ||
              this._webhookUrl === SAVED_CREDENTIAL
                ? 'password'
                : 'url'
            }
            autocomplete="off"
            .value=${this._webhookUrl}
            @sl-input=${(e: any) => (this._webhookUrl = e.target.value)}
            placeholder=${
              this._approvalType === 'slack'
                ? 'https://hooks.slack.com/services/...'
                : this._approvalType === 'teams'
                  ? 'https://example.com/workflows/...'
                  : 'https://your-mattermost.com/hooks/...'
            }
          ></sl-input>
          <small style="color: var(--console-meta-color);">
            ${
              this._webhookUrl === SAVED_CREDENTIAL
                ? 'Saved webhook. Paste a new URL to replace it.'
                : `Approval requests will be posted to this ${typeName} incoming webhook.`
            }
          </small>
          ${
            this._approvalType === 'slack'
              ? html`<div class="slack-test">
                  <sl-button
                    size="small"
                    data-testid="slack-test"
                    ?loading=${this._slackTesting}
                    ?disabled=${!this._webhookUrl.trim()}
                    @click=${this._sendSlackTest}
                    >Send test message</sl-button
                  >
                  ${
                    this._slackTestResult
                      ? html`<span
                          role="status"
                          class=${this._slackTestResult.ok ? 'test-ok' : 'test-failed'}
                          >${this._slackTestResult.message}</span
                        >`
                      : ''
                  }
                </div>`
              : ''
          }
        </div>

        <div class="form-field">
          <label class="form-label">Channel (Optional)</label>
          <sl-input
            aria-label="Notification channel"
            .value=${this._channel}
            @sl-input=${(e: any) => (this._channel = e.target.value)}
            placeholder="#approval-requests"
          ></sl-input>
          <small style="color: var(--console-meta-color);">
            Optional display target for your own bookkeeping.
          </small>
        </div>
      </div>
    `;
  }

  private _renderWebhookFields() {
    return html`
      <div class="type-section">
        <div class="type-section-header">
          <sl-icon name="broadcast"></sl-icon>
          Webhook Settings
        </div>

        <div class="form-field">
          <label class="form-label required">Webhook URL</label>
          <sl-input
            aria-label="Webhook URL"
            type=${this._webhookUrl === SAVED_CREDENTIAL ? 'password' : 'url'}
            autocomplete="off"
            .value=${this._webhookUrl}
            @sl-input=${(e: any) => (this._webhookUrl = e.target.value)}
            placeholder="https://your-service.com/approval-webhook"
          ></sl-input>
          <small style="color: var(--console-meta-color);">
            ${
              this._webhookUrl === SAVED_CREDENTIAL
                ? 'Saved webhook. Paste a new URL to replace it.'
                : 'Approval requests will be sent to this URL. The response should include an approval link.'
            }
          </small>
        </div>
      </div>
    `;
  }

  render() {
    return html`
      <sl-dialog
        label=${
          this.reviewed
            ? this.route
              ? 'Review routing'
              : this.policy
                ? 'Edit route'
                : 'Create route'
            : this.policy
              ? 'Edit approval route'
              : 'Create approval route'
        }
        ?open=${this.open}
        @sl-request-close=${(event: Event) => {
          if (event.target !== event.currentTarget) return;
          if (this._loading || this.draft.isStray(event)) {
            event.preventDefault();
            return;
          }
          this.draft.setAside();
          this._handleClose();
        }}
      >
        ${this.draft.notice(() => this._startOver())} ${this._renderConflict()}
        ${
          this._error
            ? html`
                <sl-alert variant="danger" open closable>
                  ${this._error}
                </sl-alert>
              `
            : ''
        }
        ${
          this.route
            ? html`<section class="routing-preview">
                <h3 tabindex="-1">${approvalRouteLabel(this.route.name)}</h3>
                <p>${routeText(this.route)}</p>
                <p>
                  ${this.route.required} required. Requesters cannot approve
                  their own call.
                </p>
                <p>
                  ${workflowUsage(this.route.used)}
                  ${this.route.rules.join(', ')}
                </p>
                ${this.route.unanswered === 'Approve' ? html`<strong>Unanswered calls can run automatically.</strong>` : ''}
                <h3>Notice preview</h3>
                <p>
                  An agent requested a tool call. Review the matching rule and
                  protected arguments in the case.
                </p>
                <small
                  >Only the people eligible for that case can decide. No test
                  message has been sent.</small
                >
              </section>`
            : ''
        }
        <div ?hidden=${!!this.route}>
          ${this.reviewed ? html`<p>${workflowUsage(this.dependencies)} Review who can decide before saving.</p>` : ''}
          <div class="form-field">
            <label class="form-label required">Name</label>
            <sl-input
              aria-label="Route name"
              .value=${this._name}
              @sl-input=${(e: any) => (this._name = e.target.value)}
              placeholder="e.g., Production Safeguards"
            ></sl-input>
          </div>

          <div class="form-field">
            <label class="form-label">Description</label>
            <sl-textarea
              aria-label="Description"
              .value=${this._description}
              @sl-input=${(e: any) => (this._description = e.target.value)}
              placeholder="Optional description"
              rows="2"
            ></sl-textarea>
          </div>

          ${this.open ? html`<approval-intent-setting .viewer=${this.viewer}></approval-intent-setting>` : null}
          <div class="form-row workflow-type-row">
            <div class="form-field">
              <label class="form-label">Type</label>
              <sl-select
                aria-label="Approval type"
                hoist
                .value=${this._approvalType}
                @sl-change=${(e: Event) => {
                  this._approvalType = (e.target as HTMLSelectElement).value;
                  if (this._approvalType === 'slack_bot')
                    void this._listSlackChannels();
                }}
              >
                <sl-option value="standard"
                  >${this.reviewed ? 'People in Inbox' : 'Standard Human Approval'}</sl-option
                >
                ${this._slackConnections.length || this._approvalType === 'slack_bot' ? html`<sl-option value="slack_bot">Slack: approve from the message</sl-option>` : ''}
                <sl-option value="slack"
                  >Other / webhook · Slack incoming webhook</sl-option
                >
                <sl-option value="mattermost">Mattermost</sl-option>
                <sl-option value="teams">Teams Workflows</sl-option>
                <sl-option value="webhook">Webhook</sl-option>
                ${
                  this._hasAdvancedApprovals()
                    ? html`
                        <sl-option value="ai_driven"
                          >AI-Driven Approval</sl-option
                        >
                      `
                    : ''
                }
              </sl-select>
              ${this._approvalType === 'slack_bot' ? html`<small>Slack messages have approval buttons and show the latest status.</small>` : ''}
              ${this._approvalType === 'slack' ? html`<small>An incoming webhook sends a link to review in Preloop.</small>` : ''}
            </div>

            <div class="form-field">
              <label class="form-label">Time to answer (seconds)</label>
              <sl-input
                aria-label="Timeout in seconds"
                type="number"
                min=${this._timeoutSeconds === this.policy?.timeout_seconds ? Math.min(300, this._timeoutSeconds ?? 300) : 300}
                max="2592000"
                placeholder="Use account setting"
                .value=${String(this._timeoutSeconds ?? '')}
                @sl-input=${(e: Event) => {
                  const value = (e.target as HTMLInputElement).value;
                  this._timeoutSeconds = value === '' ? null : Number(value);
                }}
              ></sl-input>
            </div>
          </div>
          <div class="form-field">
            <small
              >Leave blank to inherit, or set 5 minutes to 30 days. A flow can
              override this route.</small
            >
            ${
              this.open
                ? html`<answer-window
                    .seconds=${this._timeoutSeconds}
                    .editable=${this._hasGrant('manage_account') && this._hasGrant('manage_policies')}
                  ></answer-window>`
                : null
            }
            ${this.policy?.expired_unanswered_30d != null ? html`<small>${this.policy.expired_unanswered_30d} expired unanswered on this route among requests made in the last 30 days.</small>` : null}
          </div>

          <sl-divider></sl-divider>

          <div class="form-field">
            <sl-select
              label="If nobody answers in time"
              help-text=${`Approve lets the tool run when the timer ends unless an approver denies it first.${this.policy?.timeout_decision_set === false ? ' Nobody chose this yet, so Claude Code, Codex and Cursor ask at their own prompt instead. Saving this route turns that off.' : ''}`}
              .value=${this._timeoutDecision}
              @sl-change=${(event: Event) => {
                this._timeoutDecision =
                  (event.target as HTMLSelectElement).value === 'approve'
                    ? 'approve'
                    : 'decline';
              }}
            >
              <sl-option value="decline">Deny</sl-option>
              <sl-option value="approve">Approve</sl-option>
            </sl-select>
          </div>

          <notification-policy
            .value=${this._alerts}
            @policy-change=${(event: CustomEvent<NotificationPolicy>) => {
              this._alerts = event.detail;
            }}
          ></notification-policy>
          ${
            this.open && this.policy?.id && this._hasGrant('view_policies')
              ? html` <approval-readiness
                  compact
                  .workflowPreview=${true}
                  .workflowId=${this.policy.id}
                ></approval-readiness>`
              : nothing
          }
          <div class="form-field" data-question-defaults>
            <sl-select
              label="If nobody answers a question that has a default"
              help-text=${`The agent names the default when it asks. The person who can answer sees it with the deadline. ${this._timeoutDecision === 'approve' ? 'This route approves on timeout, so it uses the default unless you choose Wait for a person.' : 'Tool calls and form questions are not affected.'}`}
              .value=${this._questionDefaults}
              @sl-change=${(event: Event) => {
                const value = (event.target as HTMLSelectElement).value;
                this._questionDefaults =
                  value === 'apply' || value === 'wait' ? value : 'account';
              }}
            >
              ${Object.entries(QUESTION_DEFAULTS).map(
                ([value, label]) =>
                  html`<sl-option value=${value}>${label}</sl-option>`
              )}
            </sl-select>
          </div>
          ${
            this.open && this._hasGrant('view_policies')
              ? html`<div class="form-field">
                  <question-defaults-setting
                    .editable=${this._hasGrant('manage_policies')}
                  ></question-defaults-setting>
                </div>`
              : null
          }

          <div class="form-field">
            <sl-switch
              ?checked=${this._closeOnDecline}
              @sl-change=${(event: Event) => {
                this._closeOnDecline = (
                  event.target as HTMLInputElement
                ).checked;
              }}
              >One denial closes the request</sl-switch
            >
          </div>

          <div class="form-field">
            <sl-switch
              data-wake
              ?checked=${this._wake}
              @sl-change=${(event: Event) => {
                this._wake = (event.target as HTMLInputElement).checked;
              }}
              >Wake the asking session on this route</sl-switch
            >
            <small
              >Requires remote control and permission to prompt the agent.
              Turning this off keeps idle sessions asleep.</small
            >
          </div>
          ${this._renderTypeSpecificFields()}

          <div class="form-field">
            <div
              style="display: flex; justify-content: space-between; align-items: center;"
            >
              <label class="form-label">Enable Async Approvals</label>
              <sl-switch
                ?checked=${this._asyncApprovalEnabled}
                @sl-change=${(e: Event) => {
                  this._asyncApprovalEnabled = (e.target as any).checked;
                }}
              ></sl-switch>
            </div>
            <small style="color: var(--console-meta-color);">
              Replayable calls and each status check wait up to 40 seconds or
              the blocking limit, whichever is shorter. If the request stays
              open, the agent must keep checking. The deadline stays the same.
            </small>
          </div>

          <div class="form-field">
            <div
              style="display: flex; justify-content: space-between; align-items: center;"
            >
              <label class="form-label">Set as Default</label>
              <sl-switch
                ?checked=${this._isDefault}
                @sl-change=${(e: any) => (this._isDefault = e.target.checked)}
              ></sl-switch>
            </div>
            <small style="color: var(--console-meta-color);">
              Use this route when a rule leaves the choice open.
            </small>
          </div>
        </div>
        <div slot="footer" class="dialog-footer">
          <sl-button
            @click=${() => {
              if (this.route) {
                this.route = undefined;
                this.draft.stepped();
                void focusTitle(this);
              } else {
                this.draft.finish();
                this._handleClose();
              }
            }}
            >${this.route ? 'Back' : 'Cancel'}</sl-button
          >
          <sl-button
            variant="primary"
            @click=${this._handleSave}
            ?loading=${this._loading}
            ?disabled=${this._capabilitiesLoading || !!this.conflict || !this._isFormValid()}
          >
            ${this.reviewed ? (this.route ? 'Save route' : 'Review routing') : this.policy ? 'Save Changes' : 'Create route'}
          </sl-button>
        </div>
      </sl-dialog>

      <add-ai-model-modal
        ?open=${this._showAddModelModal}
        @close-modal=${this._handleAddModelModalClose}
        @model-created=${this._handleModelCreated}
      ></add-ai-model-modal>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'approval-workflow-dialog': ApprovalWorkflowDialog;
  }
}
