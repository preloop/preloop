import { memberName } from '../utils/member-name';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../api';
import { isNewConsole } from '../utils/console-preferences';
import { BudgetsView } from '../views/authed/budgets-view';
import '../views/authed/budgets-view';
import { REST_API_PREFIX } from '../api-path';
import type { FormRequest } from '../services/console-form';
import { EditPermissions } from '../controllers/edit-permissions';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  BudgetBasis,
  BudgetPolicy,
  BudgetPolicyCreate,
  getBudgetPolicies,
  createBudgetPolicy,
  updateBudgetPolicy,
  deleteBudgetPolicy,
  getAIModels,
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
import {
  BASIS_CHOICES,
  ESTIMATE_BASIS,
  ESTIMATE_HELP,
  ESTIMATE_LABEL,
  allowsEstimate,
  budgetAmount,
  isEstimate,
} from '../utils/budget-basis';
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
  { value: 'team', label: 'Team' },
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
    return !this.readOnly && this.editPermissions.allows('manage_budgets');
  }
  @property({ type: String }) subjectType?: string;
  @property({ type: String }) subjectId?: string;
  /** New console: show this budget alone, with its form open. */
  @property({ type: String }) policyId?: string;
  /** Skip the features round-trip when the parent already knows billing is on. */
  @property({ type: Boolean }) billingEnabled = false;

  @state() private policies: BudgetPolicy[] = [];
  @state() private step: 'list' | 'form' = 'list';
  @state() private editingPolicyId: string | null = null;
  @state() private error = '';
  @state() private formError = '';
  @state() private pendingDeleteId: string | null = null;

  @state() private models: AIModel[] = [];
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
  @state() private newBasis: BudgetBasis = 'metered';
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

  @property({ type: Boolean }) page = false;
  @property({ type: Boolean }) builtin = false;

  openEditor(): void {
    this.renderRoot.querySelector<BudgetsView>('budgets-view')?.openEditor();
  }

  async openConsoleForm(request: FormRequest): Promise<void> {
    if (!['budget.set', 'budget.edit'].includes(request.id) || !isNewConsole())
      return;
    await this.updateComplete;
    if (request.signal.aborted || !this.isConnected || !this.canManage) return;
    await this.renderRoot
      .querySelector<BudgetsView>('budgets-view')
      ?.launchEditor(request.signal, {
        policy:
          request.id === 'budget.edit' ? request.chosen?.budget : undefined,
        fields: request.fields,
      });
  }

  async connectedCallback() {
    super.connectedCallback();
    if (isNewConsole()) return;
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
    this.dispatchEvent(
      new CustomEvent('budget-policies-changed', {
        bubbles: true,
        composed: true,
        // Hosts read these as metered spend, so an estimate stays out.
        detail: { policies: this.policies.filter((p) => !isEstimate(p)) },
      })
    );
  }

  /** Human label for a model: its gateway alias, else its name, never a bare id. */
  private modelLabel(model: AIModel): string {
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
      return user ? memberName(user) || user.id : id;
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
      const result = await getBudgetPolicies(
        this.subjectType,
        this.subjectId,
        'all'
      );
      if (Array.isArray(result)) {
        this.policies = result;
      } else {
        this.error = 'Failed to load budget rules. Server returned an error.';
        this.policies = [];
        console.error('Non-array response:', result);
      }
    } catch (e: any) {
      this.error = 'Failed to load budget rules.';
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
    void this.ensureSubjectsLoaded();
  }

  private startEdit(policy: BudgetPolicy) {
    if (!this.canManage) return;
    this.editingPolicyId = policy.id;
    this.error = '';
    this.formError = '';
    this.newSubjectType = policy.subject_type;
    this.newSubjectId = policy.subject_id || 'global';
    this.newBasis = policy.basis ?? 'metered';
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
    void this.ensureSubjectsLoaded();
  }

  private showList() {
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
    if (this.newBasis === ESTIMATE_BASIS && !(soft !== null && soft > 0)) {
      return 'Set a soft limit above zero.';
    }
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
    if (!this.canManage) return;
    // An estimate is not spend, so it never carries a hard limit.
    const estimate = this.newBasis === ESTIMATE_BASIS;
    const hardLimit =
      !estimate && this.newHardLimit ? parseFloat(this.newHardLimit) : null;
    const notifyHard = !estimate && this.newNotifyHard;
    const softLimit = this.newSoftLimit ? parseFloat(this.newSoftLimit) : null;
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
          notify_on_hard: notifyHard,
          ...notifyPayload,
        });
        this.policies = this.policies.map((policy) =>
          policy.id === updated.id ? updated : policy
        );
        this.showList();
        this.dispatchPoliciesChanged();
        return;
      }

      const payload: BudgetPolicyCreate = {
        subject_type: this.subjectType || this.newSubjectType,
        subject_id: this.subjectType
          ? this.subjectId || 'global'
          : this.newSubjectId,
        model_alias: null,
        basis: this.newBasis,
        period: this.newPeriod,
        hard_limit_usd: hardLimit,
        soft_limit_usd: softLimit,
        notify_on_soft: this.newNotifySoft,
        notify_on_hard: notifyHard,
        ...notifyPayload,
      };

      const created = await createBudgetPolicy(payload);
      this.policies = [...this.policies, created];
      this.showList();
      this.dispatchPoliciesChanged();
    } catch (err: any) {
      this.formError =
        'Failed to save limit. ' + (err instanceof Error ? err.message : '');
    } finally {
      this.saving = false;
    }
  }

  /** A budget on the estimate only alerts, so start with the alert on. */
  private setBasis(basis: BudgetBasis) {
    if (basis === ESTIMATE_BASIS && this.newBasis !== basis) {
      this.newNotifySoft = true;
    }
    this.newBasis = basis;
  }

  private resetForm() {
    this.newSubjectType = 'global';
    this.newSubjectId = 'global';
    this.newBasis = 'metered';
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
    const spend = budgetAmount(policy) || 0;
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
          ${
            isEstimate(policy)
              ? html`<span class="row-limits" title=${ESTIMATE_LABEL}
                  >${this.formatCurrency(spend)} est. usage, not a bill</span
                >`
              : nothing
          }
        </div>
        <div class="row-meter">
          ${renderBudgetTrack({
            spend,
            softLimit: soft,
            hardLimit: hard,
            label: `${this.policyRowName(policy)} ${isEstimate(policy) ? 'estimated' : 'limit'}`,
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
        label: memberName(u) || u.id,
      }));
    }
    if (this.newSubjectType === 'team') {
      return this.teams.map((t) => ({ value: t.id, label: t.name || t.id }));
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
          : this.newSubjectType === 'team'
            ? 'Team'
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
          help-text=${this.newSubjectType === 'user' && this.newBasis === 'metered' ? 'Applies to model spending by agents owned by this person.' : ''}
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
    const estimate = this.newBasis === ESTIMATE_BASIS;
    const subject = this.subjectType || this.newSubjectType;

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
                    // This form sets no metered team budget.
                    if (this.newSubjectType === 'team')
                      this.setBasis(ESTIMATE_BASIS);
                    else if (!allowsEstimate(this.newSubjectType))
                      this.newBasis = 'metered';
                  }}
                >
                  ${SCOPE_CHOICES.filter(
                    (scope) =>
                      !allowsEstimate(scope.value) ||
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
        ${
          allowsEstimate(subject) &&
          this.features.advanced_budget_administration
            ? html`<sl-select
                label="Counts"
                name="basis"
                help-text=${estimate ? ESTIMATE_HELP : ''}
                value=${this.newBasis}
                hoist
                ?disabled=${editing}
                @sl-change=${(e: any) => this.setBasis(e.target.value)}
              >
                ${Object.entries(BASIS_CHOICES)
                  .filter(
                    ([value]) =>
                      value === ESTIMATE_BASIS || editing || subject !== 'team'
                  )
                  .map(
                    ([value, label]) =>
                      html`<sl-option value=${value}>${label}</sl-option>`
                  )}
              </sl-select>`
            : nothing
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
            help-text=${estimate ? 'Alerts once per period when the estimate passes this' : 'Highlights spend approaching the hard limit'}
            .value=${this.newSoftLimit}
            @sl-input=${(e: any) => (this.newSoftLimit = e.target.value)}
          ></sl-input>
          ${
            estimate
              ? nothing
              : html`<sl-input
                  label="Hard limit (USD)"
                  type="number"
                  step="0.0001"
                  inputmode="decimal"
                  help-text="Blank means no hard limit. $0 blocks priced requests. Concurrent in-flight calls can exceed a limit."
                  .value=${this.newHardLimit}
                  @sl-input=${(e: any) => (this.newHardLimit = e.target.value)}
                ></sl-input>`
          }
        </div>

        ${
          this.formError
            ? html`<div class="field-error" role="alert">
                ${this.formError}
              </div>`
            : nothing
        }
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
                  ${
                    estimate
                      ? nothing
                      : html`<sl-switch
                          ?checked=${this.newNotifyHard}
                          @sl-change=${(e: any) => (this.newNotifyHard = e.target.checked)}
                        >
                          Notify on hard
                        </sl-switch>`
                  }
                </div>

                ${
                  this.newNotifySoft || (!estimate && this.newNotifyHard)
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
        ${policy && isEstimate(policy) ? 'Its alerts on estimated usage stop.' : 'Spending will no longer be capped for that scope.'}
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

  render() {
    const session = currentConsoleSession();
    if (
      isNewConsole() &&
      session &&
      !hasPermission(session.permissions, 'view_cost')
    )
      return html`<p>
        You cannot view budgets here. An account admin can review your access.
      </p>`;
    if (isNewConsole())
      return html`<budgets-view
        .embedded=${!this.page}
        .readOnly=${!this.canManage || (!!session && !hasPermission(session.permissions, 'manage_budgets'))}
        .builtin=${this.builtin}
        .subjectType=${this.subjectType}
        .subjectId=${this.subjectId}
        .policyId=${this.policyId}
      ></budgets-view>`;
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

declare global {
  interface HTMLElementTagNameMap {
    'budget-policy-editor': BudgetPolicyEditor;
  }
}
