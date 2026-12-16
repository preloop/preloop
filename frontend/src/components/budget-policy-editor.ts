import { currentConsoleSession } from '../console-session';
import { isNewConsole } from '../utils/console-preferences';
import { replaceListFilters } from '../utils/list-filter-url';
import { modelStyles } from '../styles/model-console';
import { formatLocalDateTime } from '../utils/date';
import { ApiError } from '../api';
import { hasPermission } from '../permissions';
import { ConsolePager } from '../console-paging';
import { modelSource } from '../views/authed/model-data';
import type { ConsoleRow } from './console-windowed-list';
import './console-windowed-list';
import { REST_API_PREFIX } from '../api-path';
import { EditPermissions } from '../controllers/edit-permissions';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  BudgetPolicy,
  BudgetPolicyCreate,
  getBudgetPolicies,
  createBudgetPolicy,
  updateBudgetPolicy,
  deleteBudgetPolicy,
  getAIModels,
  getAIModel,
  getAccountAgents,
  getTeams,
  getConfigurationCapabilities,
  fetchWithAuth,
} from '../api.js';
import type {
  User,
  UserListResponse,
  Team,
  AIModel,
  ManagedAgentSummary,
} from '../types.js';
import { budgetTrackStyles, renderBudgetTrack } from '../styles/budget-track';
import { formatUsd, formatUsdExact } from '../utils/money';
import './notify-recipients-field.ts';
import type { NotifyRecipientsValue } from './notify-recipients-field.ts';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio-button/radio-button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import { consoleDialogStyles } from '../styles/console-dialog';

/** List groups, in display order. Rendered only when they hold a limit. */
const SUBJECT_GROUPS: {
  types: string[];
  label: string;
  icon: string;
}[] = [
  { types: ['global', 'account'], label: 'Global', icon: 'globe' },
  { types: ['managed_agent'], label: 'Agents', icon: 'robot' },
  { types: ['ai_model'], label: 'Models', icon: 'cpu' },
  { types: ['user'], label: 'Agent owners', icon: 'person' },
  { types: ['team'], label: 'Teams', icon: 'people' },
  { types: ['api_key'], label: 'API keys', icon: 'key' },
];

const PERIOD_LABELS: Record<string, string> = {
  hourly: 'Hourly',
  daily: 'Daily',
  weekly: 'Weekly',
  monthly: 'Monthly',
  yearly: 'Yearly',
  all_time: 'All time',
};

const SCOPE_CHOICES: { value: string; label: string }[] = [
  { value: 'global', label: 'Global' },
  { value: 'managed_agent', label: 'Agent' },
  { value: 'ai_model', label: 'Model' },
  { value: 'user', label: 'Agent owner' },
];

/** Above this many options the subject picker grows a search box. */
const SUBJECT_SEARCH_THRESHOLD = 8;

/**
 * Two steps in one component: a grouped list of the limits that exist, and a
 * form that replaces the list while an operator writes one. Embedded scoped
 * (agent, model, API key detail pages) it shows a flat list for that subject
 * only, which is why the public API stays `subjectType` / `subjectId` /
 * `billingEnabled` plus the `budget-policies-changed` event.
 */
@customElement('budget-policy-editor')
export class BudgetPolicyEditor extends LitElement {
  private readonly editPermissions = new EditPermissions(this);
  @property({ type: Boolean }) readOnly = false;
  private get canManage(): boolean {
    return (
      !this.readOnly &&
      (this.guided
        ? hasPermission(currentConsoleSession()?.permissions, 'manage_budgets')
        : this.editPermissions.allows('manage_budgets'))
    );
  }
  @property({ type: String }) subjectType?: string;
  @property({ type: String }) subjectId?: string;
  /** Skip the features round-trip when the parent already knows billing is on. */
  @property({ type: Boolean }) billingEnabled = false;

  @state() private policies: BudgetPolicy[] = [];
  @state() private step: 'list' | 'form' = 'list';
  @state() private editingPolicyId: string | null = null;
  @state() private error = '';
  @state() private formError = '';
  @state() private pendingDeleteId: string | null = null;

  @state() private models: Pick<
    AIModel,
    'id' | 'name' | 'alias' | 'model_identifier'
  >[] = [];
  @state() private agents: ManagedAgentSummary[] = [];
  @state() private teams: Team[] = [];
  @state() private loadingSubjects = false;
  @state() private loadingFeatures = false;
  @state() private loadingPolicies = false;
  @state() private saving = false;
  @state() private subjectsLoaded = false;
  @state() private features: Record<string, boolean> = {};
  @state() private availableUsers: User[] = [];
  @state() private subjectFilter = '';

  // Form state
  @state() private newSubjectType = 'global';
  @state() private newSubjectId = 'global';
  @state() private newPeriod = 'monthly';
  @state() private newHardLimit = '';
  @state() private newSoftLimit = '';
  @state() private newNotifySoft = false;
  @state() private newNotifyHard = false;
  @state() private newNotifyUserIds: string[] = [];
  @state() private newNotifyTeamIds: string[] = [];
  @state() private newCustomEmails: string[] = [];

  static styles = [
    consoleDialogStyles,
    modelStyles,
    css`
      .console-form h2 {
        margin: 0;
        font-size: var(--console-stat-value);
      }
      .console-form .form {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        gap: var(--sl-spacing-medium);
      }
      .console-form .form > * {
        min-width: 0;
      }
      console-windowed-list {
        --console-list-height: 26rem;
      }
    `,
    budgetTrackStyles,
    css`
      :host {
        display: block;
        font-family: var(--sl-font-sans);
        color: var(--sl-color-neutral-900);
      }
      .header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      h4 {
        margin: 0;
        font-size: var(--console-text-card-title, 0.9375rem);
        font-weight: 600;
      }
      .group {
        margin-top: var(--sl-spacing-medium);
      }
      .group-label {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-2x-small);
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        font-weight: var(--sl-font-weight-semibold);
        letter-spacing: 0.04em;
        text-transform: uppercase;
        margin-bottom: var(--sl-spacing-2x-small);
      }
      .limit-row {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) 0;
      }
      .limit-row + .limit-row {
        border-top: 1px solid var(--console-hairline);
      }
      .row-main {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small);
        min-width: 0;
      }
      .row-name {
        font-weight: var(--sl-font-weight-semibold);
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      /* The soft chip recipe from console-styles.css, repeated here because
         this editor is not inside a console view's scope: a period is a
         label on a row, so it is a tint and not a filled pill. */
      sl-badge.chip::part(base) {
        background-color: color-mix(
          in srgb,
          var(--sl-color-neutral-500) 16%,
          transparent
        );
        border-width: 0;
        color: var(--sl-color-neutral-800);
        font-size: 0.75rem;
        font-weight: 500;
        line-height: 1.4;
        padding: 2px 8px;
      }
      .row-limits {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        font-variant-numeric: tabular-nums;
      }
      .row-meter {
        margin-left: auto;
        width: 96px;
        flex-shrink: 0;
      }
      .row-notify {
        color: var(--console-meta-color);
        flex-shrink: 0;
      }
      .empty {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin: var(--sl-spacing-medium) 0;
      }
      .form {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }
      .form-top {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      .back-button::part(base) {
        padding-left: 0;
      }
      .form-row {
        display: flex;
        gap: var(--sl-spacing-medium);
      }
      .form-row > * {
        flex: 1;
      }
      .switch-row {
        display: flex;
        gap: var(--sl-spacing-large);
        align-items: center;
      }
      .field-error {
        color: var(--sl-color-danger-700);
        font-size: var(--sl-font-size-small);
      }
      .form-actions {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      .form-actions .spacer {
        margin-left: auto;
      }
      .loading-state {
        display: flex;
        align-items: center;
        justify-content: center;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-large);
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }
    `,
  ];

  async connectedCallback() {
    super.connectedCallback();
    if (this.guided) {
      if (!hasPermission(currentConsoleSession()?.permissions, 'view_cost'))
        return;
      const params = new URLSearchParams(location.search);
      this.source = new AbortController();
      this.target = params.get('policy') || '';
      this.launched = params.get('dialog') === 'set';
      this.loadingFeatures = true;
      this.release = currentConsoleSession()!.cache.onDispose(() => {
        this.source?.abort();
        this.policies = [];
        this.models = [];
        this.availableUsers = [];
        this.agents = [];
        this.teams = [];
        this.showList();
        this.requestUpdate();
      });
      this.loadDirectory();
      this.features = {
        ...(await getConfigurationCapabilities().catch(() => ({
          advanced_budget_administration: false,
        }))),
      };
      if (this.source.signal.aborted) return;
      this.loadingFeatures = false;
      void this.loadChoices();
      return;
    }
    this.loadingPolicies = true;
    try {
      this.features = {
        ...(await getConfigurationCapabilities().catch(() => ({
          advanced_budget_administration: false,
        }))),
      };
      await this.loadPolicies();
      if (this.needsSubjectMetadata()) {
        void this.loadSubjects();
      }
    } finally {
      this.loadingPolicies = false;
    }
  }

  private needsSubjectMetadata(): boolean {
    if (this.subjectType) {
      return false;
    }
    if (this.step === 'form') {
      return true;
    }
    return this.policies.some(
      (policy) => policy.subject_type !== 'global' && policy.subject_id
    );
  }

  private async ensureSubjectsLoaded(): Promise<void> {
    if (this.subjectType || this.subjectsLoaded || this.loadingSubjects) {
      return;
    }
    await this.loadSubjects();
  }

  private dispatchPoliciesChanged(): void {
    if (this.guided) {
      currentConsoleSession()?.cache.invalidate(
        'budgets',
        'budgets.count',
        'spend',
        'inbox',
        'home'
      );
      this.loadDirectory();
    }
    this.dispatchEvent(
      new CustomEvent('budget-policies-changed', {
        bubbles: true,
        composed: true,
        detail: { policies: [...this.policies] },
      })
    );
  }

  /** Human label for a model: its gateway alias, else its name, never a bare id. */
  private modelLabel(
    model: Pick<AIModel, 'id' | 'name' | 'alias' | 'model_identifier'>
  ): string {
    return model.alias || model.name || model.model_identifier || model.id;
  }

  private getSubjectName(type: string, id: string): string {
    if (type === 'ai_model') {
      const model = this.models.find((m) => m.id === id);
      return model ? this.modelLabel(model) : id;
    }
    if (type === 'managed_agent') {
      const agent = this.agents.find((a) => a.id === id);
      return agent ? agent.display_name || agent.id : id;
    }
    if (type === 'user') {
      const user = this.availableUsers.find((u) => u.id === id);
      return user ? user.username || user.email || user.id : id;
    }
    if (type === 'team') {
      const team = this.teams.find((t) => t.id === id);
      return team ? team.name || team.id : id;
    }
    return id;
  }

  async loadSubjects() {
    this.loadingSubjects = true;
    this.error = '';
    try {
      const [models, agentsResponse, userProfile, usersRes, teamsResponse] =
        await Promise.all([
          getAIModels(),
          getAccountAgents({ status: 'all', limit: 100 }),
          fetchWithAuth(REST_API_PREFIX + '/auth/users/me').then((r) =>
            r.ok ? r.json() : null
          ),
          (this.features.advanced_budget_administration
            ? fetchWithAuth(REST_API_PREFIX + '/users?limit=100')
            : Promise.resolve(new Response(JSON.stringify({ users: [] })))
          ).then((r) =>
            r.ok
              ? r.json()
              : ({
                  users: [],
                  total: 0,
                  skip: 0,
                  limit: 100,
                } satisfies UserListResponse)
          ),
          this.features.advanced_budget_administration
            ? getTeams().catch(() => ({ teams: [] as Team[], total: 0 }))
            : Promise.resolve({ teams: [], total: 0 }),
        ]);
      this.models = models;
      this.agents = agentsResponse.items || [];
      this.availableUsers = (usersRes as UserListResponse).users || [];
      this.teams = teamsResponse.teams || [];
      // /auth/users/me now returns `id`, but a server older than that field
      // sends none: the email fallback below keeps this from posting `[null]`,
      // which the API 422'd on UUID validation.
      const selfId = this.currentUserNotifyId(userProfile);
      if (
        selfId &&
        this.newNotifyUserIds.length === 0 &&
        this.newNotifyTeamIds.length === 0 &&
        this.newCustomEmails.length === 0
      ) {
        this.newNotifyUserIds = [selfId];
      }
      this.subjectsLoaded = true;
    } catch (e) {
      console.error('Failed to load subjects', e);
      this.error =
        'Failed to load budget policy subjects. Some selectors may be empty.';
      this.models = [];
      this.agents = [];
      this.availableUsers = [];
      this.teams = [];
    } finally {
      this.loadingSubjects = false;
    }
  }

  async loadPolicies() {
    try {
      const result = await getBudgetPolicies(this.subjectType, this.subjectId);
      if (Array.isArray(result)) {
        this.policies = result;
      } else {
        this.error =
          'Failed to load budget policies. Server returned an error.';
        this.policies = [];
        console.error('Non-array response:', result);
      }
    } catch (e: any) {
      this.error = 'Failed to load budget policies.';
      this.policies = [];
      console.error(e);
    }
  }

  private async handleDelete(id: string) {
    if (!this.canManage) return;
    this.saving = true;
    this.error = '';
    try {
      await deleteBudgetPolicy(id);
      if (this.editingPolicyId === id) {
        this.showList();
      }
      this.policies = this.policies.filter((policy) => policy.id !== id);
      this.dispatchPoliciesChanged();
    } catch (e: any) {
      this.error = 'Failed to delete limit.';
    } finally {
      this.pendingDeleteId = null;
      this.saving = false;
    }
  }

  private startAdd() {
    if (!this.canManage) return;
    this.resetForm();
    this.editingPolicyId = null;
    this.error = '';
    this.formError = '';
    this.step = 'form';
    if (!this.guided) void this.ensureSubjectsLoaded();
  }

  private startEdit(policy: BudgetPolicy) {
    if (!this.canManage) return;
    this.stage = 0;
    this.saved = undefined;
    this.percentage = false;
    this.alias = policy.model_alias || '';
    this.matching = undefined;
    this.editingPolicyId = policy.id;
    this.error = '';
    this.formError = '';
    this.newSubjectType = policy.subject_type;
    this.newSubjectId = policy.subject_id || 'global';
    this.newPeriod = policy.period;
    this.newHardLimit =
      policy.hard_limit_usd != null ? String(policy.hard_limit_usd) : '';
    this.newSoftLimit =
      policy.soft_limit_usd != null ? String(policy.soft_limit_usd) : '';
    this.newNotifySoft = policy.notify_on_soft;
    this.newNotifyHard = policy.notify_on_hard;
    this.newNotifyUserIds = this.compactIds(policy.notification_user_ids || []);
    this.newNotifyTeamIds = this.compactIds(policy.notification_team_ids || []);
    this.newCustomEmails = this.compactIds(policy.notification_emails || []);
    this.step = 'form';
    if (!this.guided) void this.ensureSubjectsLoaded();
  }

  private showList() {
    this.launched = false;
    if (
      this.guided &&
      new URLSearchParams(location.search).get('dialog') === 'set'
    )
      replaceListFilters({ dialog: null });

    this.step = 'list';
    this.editingPolicyId = null;
    this.formError = '';
    this.subjectFilter = '';
    this.resetForm();
  }

  /**
   * Prefer the `id` from `/auth/users/me`, then the account user list matched
   * by email (case-insensitive) for servers that predate that field,
   * otherwise leave recipients empty rather than posting `[null]`.
   */
  private currentUserNotifyId(
    userProfile: { id?: unknown; email?: string } | null
  ): string | undefined {
    if (typeof userProfile?.id === 'string' && userProfile.id.length > 0) {
      return userProfile.id;
    }
    const email = userProfile?.email;
    if (!email) {
      return undefined;
    }
    const needle = email.toLowerCase();
    return this.availableUsers.find(
      (user) => user.email?.toLowerCase() === needle
    )?.id;
  }

  private compactIds(ids: Array<string | null | undefined>): string[] {
    return ids.filter(
      (id): id is string => typeof id === 'string' && id.length > 0
    );
  }

  private buildNotifyPayload() {
    const userIds = this.compactIds(this.newNotifyUserIds);
    const teamIds = this.compactIds(this.newNotifyTeamIds);
    const emails = this.compactIds(this.newCustomEmails);
    return {
      notification_user_ids: userIds.length > 0 ? userIds : null,
      notification_team_ids: teamIds.length > 0 ? teamIds : null,
      notification_emails: emails.length > 0 ? emails : null,
    };
  }

  private handleNotifyRecipientsChange(
    event: CustomEvent<NotifyRecipientsValue>
  ) {
    this.newNotifyUserIds = this.compactIds(event.detail.userIds);
    this.newNotifyTeamIds = this.compactIds(event.detail.teamIds);
    this.newCustomEmails = this.compactIds(event.detail.customEmails);
  }

  /** Inline validation, so a typo never reaches the server as a 422. */
  private validate(soft: number | null, hard: number | null): string {
    if (soft === null && hard === null) {
      return 'Set a soft limit, a hard limit, or both.';
    }
    if (soft !== null && (!Number.isFinite(soft) || soft < 0)) {
      return 'The soft limit must be zero or greater.';
    }
    if (hard !== null && (!Number.isFinite(hard) || hard < 0)) {
      return 'The hard limit must be zero or greater.';
    }
    if (soft !== null && hard !== null && soft > hard) {
      return 'The soft limit must be at or below the hard limit.';
    }
    if (
      !this.subjectType &&
      this.newSubjectType !== 'global' &&
      !this.newSubjectId
    ) {
      return 'Choose what this limit applies to.';
    }
    return '';
  }

  private async handleSave() {
    if (!this.canManage || this.saving) return;
    const hardLimit = this.hard;
    const softLimit = this.soft;
    const validationError = this.validate(softLimit, hardLimit);
    if (validationError) {
      this.formError = validationError;
      return;
    }

    this.error = '';
    this.formError = '';
    this.saving = true;
    const notifyPayload = this.buildNotifyPayload();

    try {
      if (this.editingPolicyId) {
        const updated = await updateBudgetPolicy(this.editingPolicyId, {
          hard_limit_usd: hardLimit,
          soft_limit_usd: softLimit,
          notify_on_soft: this.newNotifySoft,
          notify_on_hard: this.newNotifyHard,
          ...notifyPayload,
        });
        this.policies = this.policies.map((policy) =>
          policy.id === updated.id ? updated : policy
        );
        this.verified(updated);
        this.dispatchPoliciesChanged();
        return;
      }

      const payload: BudgetPolicyCreate = {
        subject_type: this.subjectType || this.newSubjectType,
        subject_id: this.subjectType
          ? this.subjectId || 'global'
          : this.newSubjectId,
        model_alias: this.alias || null,
        period: this.newPeriod,
        hard_limit_usd: hardLimit,
        soft_limit_usd: softLimit,
        notify_on_soft: this.newNotifySoft,
        notify_on_hard: this.newNotifyHard,
        ...notifyPayload,
      };

      const created = await createBudgetPolicy(payload);
      this.policies = [...this.policies, created];
      this.verified(created);
      this.dispatchPoliciesChanged();
    } catch (err: any) {
      this.formError =
        'Failed to save limit. ' + (err instanceof Error ? err.message : '');
    } finally {
      this.saving = false;
    }
  }

  private resetForm() {
    this.matching = undefined;
    this.stage = 0;
    this.saved = undefined;
    this.percentage = false;
    this.alias = '';
    this.newSubjectType = 'global';
    this.newSubjectId = 'global';
    this.newPeriod = 'monthly';
    this.newHardLimit = '';
    this.newSoftLimit = '';
    this.newNotifySoft = false;
    this.newNotifyHard = false;
    this.newNotifyUserIds = [];
    this.newNotifyTeamIds = [];
    this.newCustomEmails = [];
  }

  private formatCurrency(value: number): string {
    return formatUsd(value);
  }

  private recipientCount(policy: BudgetPolicy): number {
    return (
      (policy.notification_user_ids?.length || 0) +
      (policy.notification_team_ids?.length || 0) +
      (policy.notification_emails?.length || 0)
    );
  }

  private policyRowName(policy: BudgetPolicy): string {
    if (policy.subject_type === 'global' || policy.subject_type === 'account') {
      return policy.model_alias ? `Model: ${policy.model_alias}` : 'Global';
    }
    if (!policy.subject_id) {
      return policy.subject_type.replace(/_/g, ' ');
    }
    return this.getSubjectName(policy.subject_type, policy.subject_id);
  }

  private renderPolicyRow(policy: BudgetPolicy) {
    const soft = policy.soft_limit_usd || 0;
    const hard = policy.hard_limit_usd || 0;
    const spend = policy.current_spend_usd || 0;
    const limits = [
      policy.soft_limit_usd != null
        ? `Soft ${this.formatCurrency(soft)}`
        : null,
      policy.hard_limit_usd != null
        ? `Hard ${this.formatCurrency(hard)}`
        : null,
    ].filter(Boolean);
    // The rounded amounts can hide a sub-cent limit; the exact ones stay on
    // hover.
    const exactLimits = [
      policy.soft_limit_usd != null ? `Soft ${formatUsdExact(soft)}` : null,
      policy.hard_limit_usd != null ? `Hard ${formatUsdExact(hard)}` : null,
    ]
      .filter(Boolean)
      .join(' · ');
    const notifies = policy.notify_on_soft || policy.notify_on_hard;
    const recipients = this.recipientCount(policy);

    return html`
      <div class="limit-row">
        <div class="row-main">
          <span class="row-name">${this.policyRowName(policy)}</span>
          <sl-badge class="chip" variant="neutral" pill
            >${PERIOD_LABELS[policy.period] || policy.period}</sl-badge
          >
          <span class="row-limits" title=${exactLimits || nothing}
            >${limits.length ? limits.join(' · ') : 'No limit set'}</span
          >
        </div>
        <div class="row-meter">
          ${renderBudgetTrack({
            spend,
            softLimit: soft,
            hardLimit: hard,
            label: `${this.policyRowName(policy)} limit`,
          })}
        </div>
        ${
          notifies
            ? html`<sl-tooltip
                content=${
                  recipients > 0
                    ? `Notifies ${recipients} recipient${recipients === 1 ? '' : 's'}`
                    : 'Notifications on, no recipients yet'
                }
              >
                <sl-icon class="row-notify" name="bell"></sl-icon>
              </sl-tooltip>`
            : nothing
        }
        ${
          this.canManage
            ? html`<sl-dropdown hoist>
                <sl-icon-button
                  slot="trigger"
                  name="three-dots-vertical"
                  label="Limit actions"
                  ?disabled=${this.saving}
                ></sl-icon-button>
                <sl-menu>
                  <sl-menu-item @click=${() => this.startEdit(policy)}>
                    <sl-icon slot="prefix" name="pencil"></sl-icon>
                    Edit
                  </sl-menu-item>
                  <sl-menu-item
                    @click=${() => (this.pendingDeleteId = policy.id)}
                  >
                    <sl-icon slot="prefix" name="trash"></sl-icon>
                    Delete
                  </sl-menu-item>
                </sl-menu>
              </sl-dropdown>`
            : nothing
        }
      </div>
    `;
  }

  private renderList() {
    if (this.loadingPolicies) {
      return html`
        <div class="loading-state" role="status" aria-live="polite">
          <sl-spinner></sl-spinner>
          Loading limits…
        </div>
      `;
    }

    if (this.policies.length === 0) {
      return html`
        <div class="empty">
          No limits yet. Start with a global monthly hard limit.
        </div>
      `;
    }

    // Scoped embeds already filter to one subject, so grouping would print a
    // single header over a single list.
    if (this.subjectType) {
      return html`<div class="group">
        ${this.policies.map((policy) => this.renderPolicyRow(policy))}
      </div>`;
    }

    const seen = new Set<string>();
    const groups = SUBJECT_GROUPS.map((group) => {
      const policies = this.policies.filter((policy) =>
        group.types.includes(policy.subject_type)
      );
      policies.forEach((policy) => seen.add(policy.id));
      return { ...group, policies };
    }).filter((group) => group.policies.length > 0);

    const other = this.policies.filter((policy) => !seen.has(policy.id));
    if (other.length > 0) {
      groups.push({
        types: [],
        label: 'Other',
        icon: 'sliders',
        policies: other,
      });
    }

    return html`
      ${groups.map(
        (group) => html`
          <div class="group">
            <div class="group-label">
              <sl-icon name=${group.icon}></sl-icon>
              ${group.label}
            </div>
            ${group.policies.map((policy) => this.renderPolicyRow(policy))}
          </div>
        `
      )}
    `;
  }

  private subjectOptions(): { value: string; label: string }[] {
    if (this.newSubjectType === 'ai_model') {
      return this.models.map((m) => ({
        value: m.id,
        label: this.modelLabel(m),
      }));
    }
    if (this.newSubjectType === 'managed_agent') {
      return this.agents.map((a) => ({
        value: a.id,
        label: a.display_name || a.id,
      }));
    }
    if (this.newSubjectType === 'user') {
      return this.availableUsers.map((u) => ({
        value: u.id,
        label: u.username || u.email || u.id,
      }));
    }
    return [];
  }

  private renderSubjectField() {
    const options = this.subjectOptions();
    const filter = this.subjectFilter.trim().toLowerCase();
    const visible = filter
      ? options.filter((option) => option.label.toLowerCase().includes(filter))
      : options;
    const searchable = options.length > SUBJECT_SEARCH_THRESHOLD;
    const label =
      this.newSubjectType === 'ai_model'
        ? 'Model'
        : this.newSubjectType === 'managed_agent'
          ? 'Agent'
          : 'Agent owner';

    return html`
      <div>
        ${
          searchable
            ? html`<sl-input
                size="small"
                clearable
                placeholder=${`Search ${label.toLowerCase()}s`}
                aria-label=${`Search ${label.toLowerCase()}s`}
                .value=${this.subjectFilter}
                @sl-input=${(e: any) => (this.subjectFilter = e.target.value)}
                style="margin-bottom: var(--sl-spacing-2x-small);"
              >
                <sl-icon slot="prefix" name="search"></sl-icon>
              </sl-input>`
            : nothing
        }
        <sl-select
          label=${label}
          help-text=${this.newSubjectType === 'user' ? 'Applies to model spending by agents owned by this person.' : ''}
          value=${this.newSubjectId}
          hoist
          ?disabled=${this.loadingSubjects || this.editingPolicyId !== null}
          @sl-change=${(e: any) => (this.newSubjectId = e.target.value)}
        >
          ${visible.map(
            (option) =>
              html`<sl-option value=${option.value}>${option.label}</sl-option>`
          )}
        </sl-select>
      </div>
    `;
  }

  private renderForm() {
    const editing = this.editingPolicyId !== null;

    return html`
      <div class="form">
        <div class="form-top">
          <sl-button
            class="back-button"
            variant="text"
            size="small"
            @click=${this.showList}
          >
            ← Limits
          </sl-button>
          <h4 id="budget-policy-editor-title">
            ${editing ? 'Edit limit' : 'New limit'}
          </h4>
        </div>

        ${
          this.subjectType
            ? nothing
            : html`
                <sl-radio-group
                  label="Scope"
                  value=${this.newSubjectType}
                  @sl-change=${(e: any) => {
                    this.newSubjectType = e.target.value;
                    this.newSubjectId =
                      this.newSubjectType === 'global' ? 'global' : '';
                    this.subjectFilter = '';
                  }}
                >
                  ${SCOPE_CHOICES.filter(
                    (scope) =>
                      scope.value !== 'user' ||
                      this.features.advanced_budget_administration
                  ).map(
                    (choice) => html`
                      <sl-radio-button
                        size="small"
                        value=${choice.value}
                        ?disabled=${editing}
                        >${choice.label}</sl-radio-button
                      >
                    `
                  )}
                </sl-radio-group>
                ${
                  this.newSubjectType === 'global'
                    ? nothing
                    : this.renderSubjectField()
                }
              `
        }

        <sl-select
          label="Period"
          value=${this.newPeriod}
          hoist
          ?disabled=${editing}
          @sl-change=${(e: any) => (this.newPeriod = e.target.value)}
        >
          ${Object.entries(PERIOD_LABELS).map(
            ([value, label]) =>
              html`<sl-option value=${value}>${label}</sl-option>`
          )}
        </sl-select>

        <div class="form-row">
          <sl-input
            label="Soft limit (USD)"
            type="number"
            step="0.0001"
            inputmode="decimal"
            help-text="Highlights spend approaching the hard limit"
            .value=${this.newSoftLimit}
            @sl-input=${(e: any) => (this.newSoftLimit = e.target.value)}
          ></sl-input>
          <sl-input
            label="Hard limit (USD)"
            type="number"
            step="0.0001"
            inputmode="decimal"
            help-text="Blank means no hard limit. $0 blocks priced requests. Concurrent in-flight calls can exceed a limit."
            .value=${this.newHardLimit}
            @sl-input=${(e: any) => (this.newHardLimit = e.target.value)}
          ></sl-input>
        </div>

        ${
          this.formError
            ? html`<div class="field-error" role="alert">
                ${this.formError}
              </div>`
            : nothing
        }
        ${this.notifications()}
        <div class="form-actions">
          ${
            editing
              ? html`<sl-button
                  variant="danger"
                  outline
                  size="small"
                  ?disabled=${this.saving}
                  @click=${() => (this.pendingDeleteId = this.editingPolicyId)}
                >
                  Delete
                </sl-button>`
              : nothing
          }
          <span class="spacer"></span>
          <sl-button
            size="small"
            ?disabled=${this.saving}
            @click=${this.showList}
            >Cancel</sl-button
          >
          <sl-button
            variant="primary"
            size="small"
            ?loading=${this.saving}
            ?disabled=${this.saving}
            @click=${this.handleSave}
          >
            Save limit
          </sl-button>
        </div>
      </div>
    `;
  }

  private renderDeleteConfirm() {
    const policy = this.policies.find(
      (candidate) => candidate.id === this.pendingDeleteId
    );
    return html`
      <sl-dialog
        label="Delete limit"
        ?open=${this.pendingDeleteId !== null}
        @sl-hide=${() => (this.pendingDeleteId = null)}
      >
        Delete the ${policy ? this.policyRowName(policy) : ''}
        ${
          policy
            ? (PERIOD_LABELS[policy.period] || policy.period).toLowerCase()
            : ''
        }
        limit?
        ${this.guided ? 'This limit stops applying. Any other budgets still apply.' : 'Spending will no longer be capped for that scope.'}
        <div slot="footer">
          <sl-button
            size="small"
            @click=${() => (this.pendingDeleteId = null)}
            ?disabled=${this.saving}
            >Cancel</sl-button
          >
          <sl-button
            variant="danger"
            size="small"
            ?loading=${this.saving}
            @click=${() =>
              this.pendingDeleteId && this.handleDelete(this.pendingDeleteId)}
            >Delete limit</sl-button
          >
        </div>
      </sl-dialog>
    `;
  }

  private notifications() {
    return html`
      ${
        this.features.advanced_budget_administration
          ? html`
              <div class="switch-row">
                <sl-switch
                  ?checked=${this.newNotifySoft}
                  @sl-change=${(e: any) => (this.newNotifySoft = e.target.checked)}
                >
                  Notify on soft
                </sl-switch>
                <sl-switch
                  ?checked=${this.newNotifyHard}
                  @sl-change=${(e: any) => (this.newNotifyHard = e.target.checked)}
                >
                  Notify on hard
                </sl-switch>
              </div>

              ${
                this.newNotifySoft || this.newNotifyHard
                  ? html`
                      <notify-recipients-field
                        .users=${this.availableUsers}
                        .teams=${this.teams}
                        .userIds=${this.newNotifyUserIds}
                        .teamIds=${this.newNotifyTeamIds}
                        .customEmails=${this.newCustomEmails}
                        help-text="Recipients are notified via their email and mobile app preferences. Add custom emails when needed."
                        @notify-recipients-change=${this.handleNotifyRecipientsChange}
                      ></notify-recipients-field>
                    `
                  : nothing
              }
            `
          : html`<p class="muted">
              Team scopes and routed budget notifications are available with
              advanced administration.
            </p>`
      }
    `;
  }

  protected willUpdate(): void {
    this.toggleAttribute('data-model-console', this.guided);
  }

  private get guided(): boolean {
    return !!currentConsoleSession()?.enabled && isNewConsole();
  }
  @state() private stage = 0;
  @state() private percentage = false;
  @state() private alias = '';
  @state() private saved?: BudgetPolicy;
  @state() private target = '';
  private pager?: ConsolePager<BudgetPolicy>;
  private release?: () => void;
  private active?: AbortSignal;
  private launched = false;
  private modelChoices?: ReturnType<typeof modelSource>;
  private nextModel: string | null = null;
  private source?: AbortController;
  private get scope(): string {
    return this.subjectType || this.newSubjectType;
  }
  private get identity(): string {
    return this.subjectId || this.newSubjectId;
  }
  private get dates(): string {
    if (this.newPeriod === 'all_time') return 'All time · No reset';
    const end = new Date();
    end.setUTCMinutes(0, 0, 0);
    if (this.newPeriod === 'hourly') end.setUTCHours(end.getUTCHours() + 1);
    else {
      end.setUTCHours(0);
      if (this.newPeriod === 'daily') end.setUTCDate(end.getUTCDate() + 1);
      if (this.newPeriod === 'weekly')
        end.setUTCDate(end.getUTCDate() + 7 - ((end.getUTCDay() + 6) % 7));
      if (this.newPeriod === 'monthly')
        end.setUTCMonth(end.getUTCMonth() + 1, 1);
      if (this.newPeriod === 'yearly')
        end.setUTCFullYear(end.getUTCFullYear() + 1, 0, 1);
    }
    return (
      PERIOD_LABELS[this.newPeriod] +
      ' · Resets ' +
      formatLocalDateTime(this.saved?.period_end || end.toISOString())
    );
  }
  private get hard(): number | null {
    return this.newHardLimit.trim() ? Number(this.newHardLimit) : null;
  }
  private get soft(): number | null {
    if (!this.newSoftLimit.trim()) return null;
    const value = Number(this.newSoftLimit);
    return this.percentage
      ? Number(((value * (this.hard ?? 0)) / 100).toPrecision(12))
      : value;
  }
  @state() private matching?: BudgetPolicy;
  private get duplicate(): BudgetPolicy | undefined {
    if (this.matching) return this.matching;
    const type =
      this.scope === 'global' || this.scope === 'ai_model'
        ? 'account'
        : this.scope;
    const label =
      this.scope === 'ai_model'
        ? this.models.find((m) => m.id === this.identity)?.alias
        : this.alias;
    return this.policies.find(
      (p) =>
        p.id !== this.editingPolicyId &&
        p.period === this.newPeriod &&
        (p.subject_type === 'global' ? 'account' : p.subject_type) === type &&
        (type === 'account' || p.subject_id === this.identity) &&
        ((p.model_alias || '') === (label || '') ||
          this.subjectType === 'ai_model')
    );
  }
  private get context(): string {
    const name =
      this.scope === 'global' || this.scope === 'account'
        ? 'Account'
        : this.getSubjectName(this.scope, this.identity);
    return name + (this.alias ? ' · ' + this.alias : '');
  }

  private scopeParams(): Record<string, string> {
    const params: Record<string, string> = {};
    if (this.subjectType && this.subjectId) {
      params.subject_type = this.subjectType;
      params.subject_id = this.subjectId;
    }
    if (this.target) params.policy_id = this.target;
    return params;
  }
  private async readPage(
    params: Record<string, string>,
    signal: AbortSignal
  ): Promise<{
    items: BudgetPolicy[];
    next_cursor: string | null;
    total: number;
    matched: number;
  }> {
    const response = await fetchWithAuth(
      REST_API_PREFIX + '/budget/directory?' + new URLSearchParams(params),
      { signal, passive: true }
    );
    if (!response.ok)
      throw new ApiError('Could not load spending limits.', response.status);
    return response.json();
  }
  private loadDirectory(): void {
    this.pager?.disconnect();
    const cache = currentConsoleSession()?.cache;
    if (!cache) return;
    const filters = this.scopeParams();
    const pager = new ConsolePager<BudgetPolicy>(
      cache,
      { resource: 'budgets', filters },
      {
        page: async (cursor, limit, signal) => {
          const page = await this.readPage(
            { ...filters, limit: String(limit), ...(cursor ? { cursor } : {}) },
            signal
          );
          // Keep delivery destinations out of saved lists. Read them for editing only.
          const items = page.items.map((policy) => ({
            ...policy,
            notification_user_ids: null,
            notification_team_ids: null,
            notification_emails: null,
          }));
          return { items, nextCursor: page.next_cursor };
        },
        count: async (signal) => {
          const { matched, total } = await this.readPage(
            { ...filters, limit: '0' },
            signal
          );
          return { matched, total };
        },
      },
      () => {
        this.policies = pager.rows;
        this.requestUpdate();
      }
    );
    this.pager = pager;
    void pager.refresh();
  }
  disconnectedCallback(): void {
    this.pager?.disconnect();
    this.release?.();
    this.source?.abort();
    super.disconnectedCallback();
  }
  private async editBudget(policy: BudgetPolicy): Promise<void> {
    if (!this.canManage || !this.source) return;
    const signal = this.source.signal;
    try {
      const answer = await this.readPage(
        { ...this.scopeParams(), policy_id: policy.id, limit: '1' },
        signal
      );
      if (signal.aborted) return;
      if (!answer.items.length) throw new Error();
      this.startEdit(answer.items[0]);
    } catch {
      this.error = 'Could not read the budget. Refresh and try again.';
    }
  }
  @state() private hasMoreAgents = false;
  @state() private hasMoreUsers = false;
  private async moreAgents(): Promise<void> {
    const signal = this.source!.signal;
    const r = await getAccountAgents({
      status: 'all',
      offset: this.agents.length,
      limit: 50,
    });
    if (signal.aborted) return;
    this.agents = [...this.agents, ...r.items];
    this.hasMoreAgents = this.agents.length < r.total;
  }
  private async moreUsers(): Promise<void> {
    const signal = this.source!.signal;
    const response = await fetchWithAuth(
      REST_API_PREFIX + '/users?limit=50&skip=' + this.availableUsers.length,
      { signal }
    );
    if (!response.ok) throw new Error();
    const page: UserListResponse = await response.json();
    if (signal.aborted) return;
    this.availableUsers = [...this.availableUsers, ...page.users];
    this.hasMoreUsers = this.availableUsers.length < page.total;
  }
  private async moreModels(): Promise<void> {
    if (!this.source || !this.modelChoices) return;
    const signal = this.source.signal;
    const page = await this.modelChoices.page(this.nextModel, 50, signal);
    signal.throwIfAborted();
    this.nextModel = page.nextCursor;
    this.models = [
      ...this.models,
      ...page.items
        .filter((m) => m.ownership === 'Account' && m.alias)
        .map((m) => ({
          id: m.id,
          name: m.name,
          provider_name: m.provider_id,
          model_identifier: m.identifier,
          alias: m.alias!,
        })),
    ];
  }
  private async loadChoices(): Promise<void> {
    const session = currentConsoleSession();
    if (!session || !this.source) return;
    const signal = this.source.signal;
    this.modelChoices = modelSource({ gateway: 'enabled' }, 'last-30', 'name');
    this.loadingSubjects = true;
    const advanced = this.features.advanced_budget_administration;
    const jobs: Promise<unknown>[] = [];
    const can = (permission: string) =>
      hasPermission(session.permissions, permission);
    if (
      this.subjectType === 'ai_model' &&
      this.subjectId &&
      can('view_ai_models')
    ) {
      jobs.push(
        getAIModel(this.subjectId).then((model) => {
          if (!signal.aborted)
            this.models = [
              {
                id: model.id,
                name: model.name,
                alias: model.alias,
                model_identifier: model.model_identifier,
              },
            ];
        })
      );
    } else if (can('view_ai_models')) jobs.push(this.moreModels());
    if (
      (!this.subjectType || this.subjectType === 'managed_agent') &&
      can('view_agents')
    )
      jobs.push(this.moreAgents());
    if (advanced && can('view_users')) jobs.push(this.moreUsers());
    if (advanced && can('view_teams'))
      jobs.push(
        getTeams().then((r) => {
          if (!signal.aborted) this.teams = r.teams || [];
        })
      );
    const result = await Promise.allSettled(jobs);
    if (signal.aborted) return;
    this.loadingSubjects = false;
    this.subjectsLoaded = true;
    if (result.some((r) => r.status === 'rejected'))
      this.error = 'Some budget choices are unavailable.';
  }
  private focusStage(): void {
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>('.console-form h2')?.focus()
    );
  }
  public async openConsoleForm(request: {
    id: string;
    signal: AbortSignal;
  }): Promise<void> {
    if (request.id !== 'budget.set' || request.signal.aborted || !this.guided)
      return;
    this.active = request.signal;
    this.launched = true;
    request.signal.addEventListener(
      'abort',
      () => {
        if (this.active === request.signal) this.showList();
      },
      { once: true }
    );
    this.requestUpdate();
    await this.updateComplete;
  }
  protected updated(): void {
    if (
      this.guided &&
      this.launched &&
      this.canManage &&
      !this.loadingFeatures
    ) {
      this.launched = false;
      this.startAdd();
    }
  }
  private async checkScope(): Promise<void> {
    if (!this.source || this.editingPolicyId) return;
    const signal = this.source.signal;
    this.matching = undefined;
    this.saving = true;
    try {
      const answer = await this.readPage(
        {
          subject_type: this.scope,
          ...(this.identity === 'global' ? {} : { subject_id: this.identity }),
          model_alias: this.alias,
          period: this.newPeriod,
          limit: '1',
        },
        signal
      );
      if (!signal.aborted) this.matching = answer.items[0];
    } catch {
      if (!signal.aborted)
        this.formError = 'Could not check existing budgets. Try again.';
    } finally {
      this.saving = false;
    }
  }
  private async nextStage(): Promise<void> {
    if (!this.canManage || this.saving) return;
    this.formError = '';
    if (!this.identity) {
      this.formError = 'Choose a subject.';
      return;
    }
    if (this.stage === 0) {
      if (this.scope === 'team' || this.scope === 'flow') {
        this.formError =
          'Use the team budget settings or choose a supported scope.';
        return;
      }
      await this.checkScope();
      if (this.formError || this.source?.signal.aborted || this.step !== 'form')
        return;
    }
    if (this.stage === 1) {
      this.formError = this.validate(this.soft, this.hard);
      if (
        this.percentage &&
        this.newSoftLimit &&
        !(this.hard != null && this.hard > 0)
      )
        this.formError = 'A percentage needs a positive hard limit.';
      if (
        (this.newNotifySoft && this.soft === null) ||
        (this.newNotifyHard && this.hard === null)
      )
        this.formError = 'Add the matching limit or turn off its notification.';
      if (
        (this.newNotifySoft || this.newNotifyHard) &&
        !this.newNotifyUserIds.length &&
        !this.newNotifyTeamIds.length &&
        !this.newCustomEmails.length
      )
        this.formError = 'Choose at least one recipient.';
      if (this.formError || this.duplicate) return;
    }
    if (this.stage === 2) {
      void this.handleSave();
      return;
    }
    if (this.stage === 3) {
      this.showList();
      return;
    }
    ++this.stage;
    this.focusStage();
  }

  private verified(policy: BudgetPolicy): void {
    if (!this.guided) {
      this.showList();
      return;
    }
    this.saved = policy;
    this.stage = 3;
    this.focusStage();
  }
  private renderGuided() {
    const pager = this.pager;
    const policy = this.saved;
    const edit = !!this.editingPolicyId;
    const period = policy?.period || this.newPeriod;
    const hard = policy ? policy.hard_limit_usd : this.hard;
    const soft = policy ? policy.soft_limit_usd : this.soft;
    const warning = soft == null ? 'No warning' : formatUsdExact(soft);
    const kind = this.scope;
    const locked = !!this.subjectType || edit;
    const spend = policy?.current_spend_usd;
    const onCancel = () => {
      if (this.saving) return;
      this.showList();
    };
    const canManage = this.canManage;
    const format = (value: number | null | undefined) =>
      value == null ? 'Unknown' : formatUsdExact(value);
    const subjects = SCOPE_CHOICES.filter(
      (choice) =>
        choice.value !== 'user' || this.features.advanced_budget_administration
    );
    return html`<div class="bar">
        <span role="status"
          >${pager?.count ? pager.count.matched.toLocaleString() + ' budgets' : 'Budgets'}</span
        >
        ${this.target ? html`<a href="/console/spend/budgets">All budgets</a>` : nothing}
        ${canManage ? html`<sl-button class="count" size="small" variant="primary" @click=${this.startAdd}>Set a budget</sl-button>` : html`<p>You cannot save this budget here. An account admin can review your access.</p>`}
      </div>
      ${
        this.error || pager?.pageFailed || pager?.countFailed
          ? html`<p role="alert">
              ${this.error || 'Could not load spending limits.'}
              <sl-button
                @click=${() => {
                  this.error = '';
                  this.loadDirectory();
                }}
                >Retry</sl-button
              >
            </p>`
          : nothing
      }
      ${
        pager?.ready && !pager.rows.length
          ? html`<p>
              ${this.target ? 'This budget is unavailable.' : 'Choose a subject to set a spending limit.'}
            </p>`
          : html`<console-windowed-list
              records
              label="Budgets"
              .columns=${['Subject', 'Period', 'Spend', 'Warning', 'Hard limit'].map((label) => ({ label }))}
              .rows=${this.policies}
              .count=${pager?.count}
              .present=${(p: BudgetPolicy): ConsoleRow => ({
                id: p.id,
                name: this.policyRowName(p),
                href:
                  '/console/spend/budgets?policy=' + encodeURIComponent(p.id),
                facts: [
                  PERIOD_LABELS[p.period],
                  format(p.current_spend_usd),
                  p.soft_limit_usd == null ? 'None' : format(p.soft_limit_usd),
                  p.hard_limit_usd == null
                    ? 'No cap'
                    : format(p.hard_limit_usd),
                ],
                annotation: p.crossing
                  ? html`<span
                      >${p.crossing.startsWith('hard') ? 'At limit' : 'Warning'}</span
                    >`
                  : nothing,
                actions: html`<p>
                    ${p.model_alias || 'All models'} ·
                    ${p.period_end ? 'Resets ' + formatLocalDateTime(p.period_end) : 'No reset'}
                  </p>
                  ${p.notify_on_hard || p.notify_on_soft ? 'Notifications configured.' : ''}
                  ${
                    canManage
                      ? html`<sl-button
                            size="small"
                            @click=${() => this.editBudget(p)}
                            >Edit budget</sl-button
                          >
                          <sl-button
                            size="small"
                            variant="danger"
                            outline
                            @click=${() => (this.pendingDeleteId = p.id)}
                            >Remove budget</sl-button
                          >`
                      : nothing
                  }`,
              })}
              .loading=${!pager?.ready && !pager?.pageFailed}
              .fetching=${pager?.loading}
              .more=${pager?.hasMore}
              @load-more=${() => pager?.loadMore()}
            ></console-windowed-list>`
      }
      ${this.renderDeleteConfirm()}
      ${
        this.step === 'form' && canManage
          ? html`<sl-dialog
              class="console-form"
              open
              label="Set a budget"
              data-console-form
              @sl-request-close=${(e: Event) => {
                if (this.saving) e.preventDefault();
                else onCancel();
              }}
              @sl-initial-focus=${(e: Event) => {
                e.preventDefault();
                this.focusStage();
              }}
            >
              <div slot="label">
                <div class="muted">
                  Step ${this.stage + 1} of 4 ·
                  ${['Scope', 'Limits', 'Review', 'Verify'][this.stage]}
                </div>
                <h2 tabindex="-1">${edit ? 'Edit budget' : 'Set a budget'}</h2>
              </div>
              <div class="form">
                ${
                  this.stage === 0
                    ? html` ${
                          locked
                            ? html`<strong>${this.context}</strong>`
                            : html`<sl-select
                                  label="Scope"
                                  .value=${kind}
                                  @sl-change=${(e: Event) => {
                                    this.newSubjectType = (
                                      e.target as HTMLSelectElement
                                    ).value;
                                    this.newSubjectId =
                                      this.newSubjectType === 'global'
                                        ? 'global'
                                        : '';
                                    this.subjectFilter = this.alias = '';
                                  }}
                                  >${subjects.map((c) => html`<sl-option value=${c.value}>${c.value === 'global' ? 'Account' : c.value === 'user' ? 'Person' : c.label}</sl-option>`)}</sl-select
                                >
                                ${kind !== 'global' ? this.renderSubjectField() : nothing}`
                        }
                        ${
                          kind !== 'ai_model' && !edit
                            ? html`<sl-select
                                label="Model filter"
                                .value=${this.alias}
                                placeholder="All models"
                                clearable
                                @sl-change=${(e: Event) => (this.alias = (e.target as HTMLSelectElement).value)}
                              >
                                ${this.models.map((m) => html`<sl-option value=${m.alias || ''}>${this.modelLabel(m)}</sl-option>`)}
                              </sl-select>`
                            : nothing
                        }
                        ${kind === 'managed_agent' && this.hasMoreAgents && !locked ? html`<sl-button @click=${() => this.moreAgents().catch(() => (this.formError = 'Could not load agents.'))}>More agents</sl-button>` : nothing}
                        ${kind === 'user' && this.hasMoreUsers && !locked ? html`<sl-button @click=${() => this.moreUsers().catch(() => (this.formError = 'Could not load people.'))}>More people</sl-button>` : nothing}
                        ${this.nextModel && !edit && (!locked || kind !== 'ai_model') ? html`<sl-button @click=${() => this.moreModels().catch(() => (this.formError = 'Could not load models.'))}>More models</sl-button>` : nothing}
                        <sl-select
                          label="Period"
                          .value=${period}
                          ?disabled=${edit}
                          @sl-change=${(e: Event) => (this.newPeriod = (e.target as HTMLSelectElement).value)}
                        >
                          ${Object.entries(PERIOD_LABELS).map(([v, label]) => html`<sl-option value=${v}>${label}</sl-option>`)}
                        </sl-select>
                        <span class="muted">${this.dates}</span>`
                    : html`<strong>${this.context}</strong
                        ><span class="muted">${this.dates}</span>`
                }
                ${kind === 'user' ? 'Person totals include owned agents and keys.' : nothing}
                ${
                  this.stage === 1
                    ? html` <sl-input
                          label="Hard limit (USD)"
                          inputmode="decimal"
                          help-text="Leave blank for no cap. Zero stops priced requests."
                          .value=${this.newHardLimit}
                          @sl-input=${(e: Event) => (this.newHardLimit = (e.target as HTMLInputElement).value)}
                        ></sl-input>
                        <sl-select
                          label="Warning unit"
                          .value=${this.percentage ? 'percent' : 'usd'}
                          @sl-change=${(e: Event) => {
                            this.percentage =
                              (e.target as HTMLSelectElement).value ===
                              'percent';
                            this.newSoftLimit = '';
                          }}
                        >
                          <sl-option value="usd">Amount in USD</sl-option
                          ><sl-option value="percent"
                            >Percentage of hard limit</sl-option
                          >
                        </sl-select>
                        <sl-input
                          label=${this.percentage ? 'Warning (%)' : 'Warning (USD)'}
                          inputmode="decimal"
                          .value=${this.newSoftLimit}
                          @sl-input=${(e: Event) => (this.newSoftLimit = (e.target as HTMLInputElement).value)}
                        ></sl-input>
                        ${this.percentage && this.hard && this.hard > 0 && soft != null && Number.isFinite(soft) ? html`<span>Warn at ${warning}</span>` : nothing}
                        ${this.notifications()}
                        ${this.duplicate ? html`<p>A budget already covers this subject, model and period. <sl-button @click=${() => this.editBudget(this.duplicate!)}>Edit existing budget</sl-button></p>` : nothing}`
                    : nothing
                }
                ${
                  this.stage >= 2
                    ? html`
                        ${policy ? html`<strong role="status">Budget saved · Current spend ${format(spend)}</strong>` : nothing}
                        <div>
                          ${soft == null ? warning : html`Account members who can see costs can see the Inbox warning at ${warning} ${this.percentage ? '(' + this.newSoftLimit + '%)' : ''}.`}
                          ${this.newNotifyHard || this.newNotifySoft ? html`<p>Additional notification recipients · ${[...this.newNotifyUserIds.map((id) => this.getSubjectName('user', id)), ...this.newNotifyTeamIds.map((id) => this.getSubjectName('team', id)), ...this.newCustomEmails].join(', ')}</p>` : nothing}
                        </div>
                        <div>
                          ${hard == null ? 'No hard limit.' : hard === 0 ? 'New priced requests stop immediately.' : html`New priced requests stop at ${format(hard)}. Requests already in flight can take spend over the limit.`}
                        </div>
                        <span class="muted"
                          >Unpriced usage can make spend incomplete. This budget
                          does not enforce a separate limit per flow.</span
                        >
                        ${
                          policy
                            ? html`<nav class="neighbours">
                                <a href="/console/spend">Spend</a>
                                ${policy.crossing ? html`<a href="/console/inbox?kind=limits">Check Inbox</a>` : 'No confirmed crossing.'}
                                ${kind === 'ai_model' || kind === 'managed_agent' ? html`<a href=${'/console/' + (kind === 'ai_model' ? 'models/' : 'agents/') + encodeURIComponent(this.identity)}>Back to ${kind === 'ai_model' ? 'model' : 'agent'}</a>` : nothing}
                              </nav>`
                            : nothing
                        }
                      `
                    : nothing
                }
                ${this.formError ? html`<p role="alert" class="error">${this.formError}</p>` : nothing}
              </div>
              ${
                this.stage < 3
                  ? html`<sl-button
                      slot="footer"
                      size="small"
                      ?disabled=${this.saving}
                      @click=${() => {
                        if (!this.stage) onCancel();
                        else {
                          --this.stage;
                          this.formError = '';
                          this.focusStage();
                        }
                      }}
                      >${this.stage ? 'Back' : 'Cancel'}</sl-button
                    >`
                  : nothing
              }
              <sl-button
                size="small"
                variant="primary"
                slot="footer"
                ?loading=${this.saving}
                @click=${this.nextStage}
                >${['Next', 'Review', 'Save budget', 'Done'][this.stage]}</sl-button
              >
            </sl-dialog>`
          : nothing
      }`;
  }

  render() {
    if (
      this.guided &&
      !hasPermission(currentConsoleSession()?.permissions, 'view_cost')
    )
      return html`<p>
        You cannot view budgets here. An account admin can review your access.
      </p>`;
    if (this.guided) return this.renderGuided();
    if (this.loadingFeatures) {
      return html`
        <div class="loading-state" role="status" aria-live="polite">
          <sl-spinner></sl-spinner>
          Loading budget settings…
        </div>
      `;
    }

    return html`
      <div role="region" aria-labelledby="budget-policy-editor-title">
        ${
          this.step === 'list'
            ? html`
                <div class="header">
                  <h4 id="budget-policy-editor-title">Limits</h4>
                  ${
                    this.canManage
                      ? html`<sl-button
                          size="small"
                          variant="primary"
                          @click=${this.startAdd}
                        >
                          <sl-icon slot="prefix" name="plus"></sl-icon>
                          Add limit
                        </sl-button>`
                      : nothing
                  }
                </div>
              `
            : nothing
        }
        ${
          this.error
            ? html`
                <sl-alert
                  variant="danger"
                  open
                  role="alert"
                  aria-live="assertive"
                  style="margin-top: var(--sl-spacing-medium);"
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  ${this.error}
                </sl-alert>
              `
            : nothing
        }
        ${!this.canManage || this.step === 'list' ? this.renderList() : this.renderForm()}
        ${this.canManage ? this.renderDeleteConfirm() : nothing}
      </div>
    `;
  }
}
