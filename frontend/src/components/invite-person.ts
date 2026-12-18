import { directoryRoles } from '../services/directory-roles';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  ApiError,
  createInvitation,
  resendInvitation,
  getApprovalWorkflows,
  getFeatures,
  getTeams,
} from '../api';
import {
  InvitationSession,
  sessionOwner,
} from '../controllers/invitation-session';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import {
  activeInviteHost,
  startTeamTrial,
  type ReviewedDraft,
} from './invitation-checkout';
import { toolSetRequest, type ToolSet } from '../services/tool-sets';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import type { Role, Team, InvitationCreate } from '../types';
import { readPreviewChoices } from './effective-access-preview';
import {
  dependsOnSignIn,
  type AllowsState,
  type PlannedAccess,
} from './what-this-allows';

export type RoleChoice = 'admin' | 'member' | 'approver';

/** What each label means, in the words the page uses. */
export const ROLE_MEANING: Record<RoleChoice, string> = {
  admin: 'Manages people and rules. Billing depends on owner rights.',
  member:
    'Uses assigned tools and sees their own activity. Cannot change rules.',
  approver: 'A Member who also decides on held calls routed to them.',
};

export const ROLE_TITLE: Record<RoleChoice, string> = {
  admin: 'Admin',
  member: 'Member',
  approver: 'Approver',
};

/** The role each label stands for. Labels are never stored as roles. */
export const ROLE_NAME: Record<RoleChoice, string> = {
  admin: 'admin',
  member: 'executor',
  approver: 'executor',
};

/** Never substitute an account role for the built-in behind an invite label. */
function inviteRole(roles: Role[], choice: RoleChoice): Role | undefined {
  const matches = roles.filter(
    (r) => r.is_system_role === true && r.name === ROLE_NAME[choice]
  );
  return matches.length === 1 ? matches[0] : undefined;
}

export const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const STEPS = ['Person', 'Tools', 'Review', 'Verify'] as const;
export const NO_TOOLS = 'none';

interface Workflow {
  id: string;
  name: string;
}

interface Sent {
  id: string;
  email: string;
  status: string;
  email_sent?: boolean;
  email_error?: string | null;
  expires_at?: string;
}

/** Permission names a role carries, from either API shape. */
function permissionsOf(role: Role | undefined): Set<string> {
  return new Set(
    (role?.permissions ?? []).map((p) => (typeof p === 'string' ? p : p.name))
  );
}

/** The invitation body for a reviewed choice. Exported for tests. */
export function invitationBody(input: {
  email: string;
  role: RoleChoice;
  roles: Role[];
  rolesEnforced: boolean;
  toolSet: string;
  workflowId: string;
  teamIds: string[];
}): InvitationCreate {
  const body: InvitationCreate = {
    email: input.email.trim(),
    team_ids: input.teamIds,
  };
  if (input.rolesEnforced) {
    const role = inviteRole(input.roles, input.role);
    body.role_ids = role ? [role.id] : [];
  }
  if (input.toolSet === NO_TOOLS) body.no_tools = true;
  else if (input.toolSet) body.tool_set_id = input.toolSet;
  if (input.role === 'approver' && input.workflowId)
    body.workflow_id = input.workflowId;
  return body;
}

/**
 * Invite a person: email, one of three role labels, exactly one tool set (or
 * an explicit No tools), a review on the runtime evaluator and a verify step
 * that reports the pending invitation and its delivery. Send invite is the
 * confirmation and the only primary action of the dialog.
 *
 * Emits `invite-person-sent` with the created invitation.
 */
@customElement('invite-person')
export class InvitePerson extends LitElement {
  @property({ type: Boolean, reflect: true }) open = false;

  /** Undefined for a normal visit. Launchers never choose a role. */
  @property({ attribute: false }) initialEmail?: string;
  @property({ attribute: false }) handoffPermission?: string;
  @property({ attribute: false }) handoffStep?: string;
  /**
   * One person of a prepared list. Like a handoff, an unclear send result
   * stops here (`invite-person-uncertain`) and is never retried.
   */
  @property({ type: Boolean }) queued = false;
  @property({ attribute: false }) resumed?: ReviewedDraft;
  @property({ attribute: false }) remaining?: string[];
  @state() private teamRequired = false;
  private generation = 0;
  private reader = new AbortController();
  private readonly renewal = new InvitationSession(
    this,
    () => (this.open ? sessionOwner(this.session) : undefined),
    () => {
      if (this.open) this.close();
    }
  );
  private session = currentConsoleSession();
  @state() private uncertain = false;
  @state() private roleChosen = false;
  @state() private step = 0;
  @state() private email = '';
  @state() private roleChoice: RoleChoice = 'member';
  @state() private workflowId = '';
  @state() private teamIds: string[] = [];
  @state() private toolSet = '';
  @state() private inspect = '';
  @state() private roles: Role[] = [];
  @state() private rolesEnforced = false;
  @state() private teams: Team[] = [];
  @state() private sets: ToolSet[] | null = null;
  @state() private workflows: Workflow[] = [];
  @state() private toolNames = new Map<
    string,
    { name: string; server: string }
  >();
  @state() private loadError = '';
  @state() private fieldError = '';
  @state() private sendError = '';
  @state() private sending = false;
  @state() private sent: Sent | null = null;
  @state() private preview: AllowsState | null = null;
  @state() private denied = false;
  /**
   * invite_users without tool-set authority: the server accepts a plain
   * invitation (no planned set), as the classic page sent it.
   */
  @state() private delegated = false;
  @query('sl-dialog') private dialog?: SlDialog;

  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    css`
      sl-dialog::part(panel) {
        width: min(38rem, 100vw);
      }
      sl-dialog::part(title) {
        padding-block-end: var(--sl-spacing-small);
      }
      .step {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-weight: 400;
      }
      .title {
        font-size: var(--console-text-section);
        font-weight: 600;
      }
      form,
      .stack {
        display: grid;
        gap: var(--sl-spacing-medium);
      }
      label,
      fieldset {
        display: grid;
        gap: var(--sl-spacing-2x-small);
        margin: 0;
        border: 0;
        padding: 0;
      }
      legend,
      .label {
        font-weight: 600;
        margin-block-end: var(--sl-spacing-2x-small);
      }
      input[type='email'],
      select {
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        min-height: 2.25rem;
      }
      .choice {
        display: grid;
        grid-template-columns: auto 1fr;
        gap: var(--sl-spacing-x-small);
        align-items: baseline;
        padding: var(--sl-spacing-x-small) 0;
        cursor: pointer;
      }
      .choice small,
      .help {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .error {
        color: var(--sl-color-danger-600);
        font-size: var(--console-text-meta);
      }
      .error[tabindex] {
        margin: var(--sl-spacing-2x-small);
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small);
        color: var(--sl-color-danger-700);
        overflow-wrap: anywhere;
      }
      .set-tools {
        margin: 0 0 0 1.75rem;
        padding: 0;
        list-style: none;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      details > summary {
        cursor: pointer;
        color: var(--console-link-color);
      }
      .summary b {
        font-weight: 600;
      }
      .foot {
        display: flex;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
        width: 100%;
      }
      .placeholder {
        height: 1.25rem;
        border-radius: var(--sl-border-radius-small);
        background: var(--console-hover-tint);
      }
      @media (max-width: 767px) {
        input[type='email'],
        select,
        .choice,
        sl-button {
          min-height: 44px;
        }
      }
    `,
  ];

  disconnectedCallback(): void {
    this.reset();
    super.disconnectedCallback();
  }

  private current(generation: number): boolean {
    return (
      this.open &&
      this.renewal.current &&
      generation === this.generation &&
      this.session?.cache === currentConsoleSession()?.cache &&
      hasPermission(this.session?.permissions, 'invite_users') &&
      activeInviteHost(this)
    );
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (
      changed.has('open') ||
      changed.has('initialEmail') ||
      changed.has('resumed')
    ) {
      this.reset();
      if (this.open) {
        this.session = currentConsoleSession();
        this.email = this.resumed?.emails ?? this.initialEmail ?? '';
        if (this.resumed) this.roleChosen = false;
        void this.load();
      }
    } else if (changed.has('handoffStep') && this.open && this.delegated) {
      this.delegated = false;
      this.sets = null;
      void this.load();
    }
  }

  /** A plain invitation: delegated, and never for a handoff. */
  private get plain(): boolean {
    return this.delegated && !this.handoffStep;
  }

  /** Read roles, teams, sets and workflows. Permitted choices only. */
  async load(): Promise<void> {
    const generation = ++this.generation;
    this.reader.abort();
    this.reader = new AbortController();
    const current = (): boolean => this.current(generation);
    this.loadError = '';
    try {
      const features = this.handoffStep
        ? await getFeatures()
        : await getFeatures().catch(() => null);
      if (!current()) return;
      if (!features && this.resumed) throw new Error('Access unavailable');
      this.rolesEnforced = features?.features?.rbac === true;
      const planned = toolSetRequest<ToolSet[]>().catch(
        (error: { status?: number }) => {
          // A handoff needs an exact scope; only a plain invite may skip it.
          if (!current() || error?.status !== 403 || this.handoffStep)
            throw error;
          this.delegated = true;
          return [] as ToolSet[];
        }
      );
      const [roles, teams, sets, workflows, choices] = await Promise.all([
        this.rolesEnforced
          ? directoryRoles(this.reader.signal)
          : Promise.resolve({ roles: [] }),
        hasPermission(this.session?.permissions, 'view_teams')
          ? getTeams(0, 100, current).catch(() => ({ teams: [] }))
          : { teams: [] },
        planned,
        getApprovalWorkflows().catch(() => []),
        // Same admin gate as sets. A refused cached read would end the
        // console session, so a delegated inviter never asks for it.
        planned.then(() =>
          !current() || this.delegated
            ? { tools: [] }
            : readPreviewChoices().refresh.catch(() => ({ tools: [] }))
        ),
      ]);
      if (!current()) return;
      this.roles = roles.roles ?? [];
      this.teams = teams.teams ?? [];
      this.sets = sets;
      this.workflows = (workflows as Workflow[]).map((w) => ({
        id: w.id,
        name: w.name,
      }));
      if (this.resumed) this.restoreChoices(this.resumed, sets);
      this.toolNames = new Map(
        (choices.tools ?? []).map((t) => [
          t.id,
          { name: t.name, server: t.detail },
        ])
      );
    } catch (error) {
      if (!current()) return;
      const status = (error as { status?: number }).status;
      if (status === 403) this.denied = true;
      else this.loadError = 'Could not load available roles and tool sets.';
    }
  }

  /** Return to Person. The previews and confirmation must be made again. */
  private restoreChoices(draft: ReviewedDraft, sets: ToolSet[]): void {
    const { role, workflowId, toolSet } = draft.person;
    const validRole = this.rolesEnforced
      ? draft.roleIds.length === 1 &&
        inviteRole(this.roles, role)?.id === draft.roleIds[0]
      : !draft.roleIds.length && role === 'member';
    const validSet = this.plain
      ? !toolSet
      : toolSet === NO_TOOLS || sets.some((s) => s.id === toolSet);
    const validWorkflow =
      role === 'approver'
        ? !this.plain && this.workflows.some((w) => w.id === workflowId)
        : !workflowId;
    if (
      !validRole ||
      !validSet ||
      !validWorkflow ||
      !draft.teamIds.every((id) => this.teams.some((team) => team.id === id))
    ) {
      this.fieldError =
        'Access choices changed. Review the role, teams and tools again.';
      return;
    }
    this.roleChoice = role;
    this.roleChosen = true;
    this.workflowId = workflowId;
    this.teamIds = draft.teamIds;
    this.toolSet = toolSet;
  }

  show(): void {
    this.open = true;
  }

  private reset(): void {
    ++this.generation;
    this.reader.abort();
    this.sets = null;
    this.roles = [];
    this.teams = [];
    this.workflows = [];
    this.denied = this.delegated = this.teamRequired = this.sending = false;
    this.inspect = this.loadError = '';
    this.step = 0;
    this.uncertain = false;
    this.email = '';
    this.roleChoice = 'member';
    this.roleChosen = this.initialEmail === undefined;
    this.workflowId = '';
    this.teamIds = [];
    this.toolSet = '';
    this.fieldError = '';
    this.sendError = '';
    this.sent = null;
    this.preview = null;
  }

  private close(): void {
    this.open = false;
    this.reset();
    this.dispatchEvent(
      new CustomEvent('invite-person-closed', { bubbles: true, composed: true })
    );
  }

  /** Approver needs a workflow; a Member without enrollment rights is told so. */
  get roleLimit(): string {
    if (!this.rolesEnforced || !this.roleChosen) return '';
    const role = inviteRole(this.roles, this.roleChoice);
    if (!role) return 'This role is not available in this account.';
    if (!Array.isArray(role.permissions)) return 'Permissions unavailable.';
    const granted = permissionsOf(role);
    if (!granted.has('manage_agents') && !granted.has('manage_own_agents'))
      return 'This role cannot connect agents.';
    return '';
  }

  private validatePerson(): boolean {
    if (!EMAIL.test(this.email.trim())) {
      this.fieldError = 'Enter a valid address.';
      return false;
    }
    if (
      (this.initialEmail !== undefined || this.resumed) &&
      (this.sets === null || (this.rolesEnforced && !this.roleChosen))
    ) {
      this.fieldError =
        this.rolesEnforced && !this.roleChosen
          ? 'Choose a role.'
          : 'Wait for access choices to load.';
      return false;
    }
    if (this.roleChoice === 'approver' && this.delegated) {
      this.fieldError = 'An account admin invites approvers.';
      return false;
    }
    if (this.roleChoice === 'approver' && !this.workflowId) {
      this.fieldError = 'Choose the workflow this approver decides for.';
      return false;
    }
    if (this.rolesEnforced && !inviteRole(this.roles, this.roleChoice)) {
      this.fieldError = 'This role is not available in this account.';
      return false;
    }
    if (
      this.rolesEnforced &&
      this.handoffPermission &&
      !permissionsOf(inviteRole(this.roles, this.roleChoice)).has(
        this.handoffPermission
      )
    ) {
      this.fieldError =
        'This person needs more access. Choose a role that can perform the step.';
      return false;
    }
    this.fieldError = '';
    return true;
  }

  private next(): void {
    if (this.step === 0 && !this.validatePerson()) return;
    if (this.step === 1 && !this.toolSet && !this.plain) {
      this.fieldError = 'Choose a tool set or No tools.';
      return;
    }
    this.fieldError = '';
    this.preview = null;
    this.teamRequired = false;
    this.sendError = '';
    this.step += 1;
  }

  private get planned(): PlannedAccess {
    return this.toolSet === NO_TOOLS
      ? { no_tools: true, team_ids: this.teamIds }
      : { tool_set_id: this.toolSet, team_ids: this.teamIds };
  }

  private get firstName(): string {
    const local = this.email.split('@')[0] ?? '';
    const word = local.split(/[._-]/)[0] ?? '';
    return word ? word.charAt(0).toUpperCase() + word.slice(1) : 'They';
  }

  private get setName(): string {
    if (this.delegated) return 'No tool set planned';
    if (this.toolSet === NO_TOOLS) return 'No tools';
    return this.sets?.find((s) => s.id === this.toolSet)?.name ?? '';
  }

  private get body(): InvitationCreate {
    return invitationBody({
      email: this.email,
      role: this.roleChoice,
      roles: this.roles,
      rolesEnforced: this.rolesEnforced,
      toolSet: this.toolSet,
      workflowId: this.workflowId,
      teamIds: this.teamIds,
    });
  }

  private async checkout(): Promise<void> {
    const generation = this.generation;
    const current = (): boolean => this.current(generation);
    if (!current() || !this.teamRequired || this.sending || this.step !== 2)
      return;
    this.sending = true;
    try {
      const body = this.body;
      const message = await startTeamTrial(
        {
          emails: body.email,
          roleIds: body.role_ids ?? [],
          teamIds: this.teamIds,
          person: {
            role: this.roleChoice,
            toolSet: this.toolSet,
            workflowId: body.workflow_id ?? '',
            remaining: this.remaining,
          },
        },
        undefined,
        current,
        this.renewal.verified
      );
      if (current() && message) this.sendError = message;
    } catch {
      if (current()) this.sendError = 'Could not open checkout. Try again.';
    } finally {
      if (generation === this.generation) this.sending = false;
    }
  }

  async send(): Promise<void> {
    const generation = this.generation;
    const current = (): boolean => this.current(generation);
    if (
      !current() ||
      this.step !== 2 ||
      this.sending ||
      this.sent ||
      this.uncertain ||
      !(this.plain || this.preview?.fresh)
    )
      return;
    this.sending = true;
    this.sendError = '';
    this.teamRequired = false;
    try {
      if (
        this.renewal.checking &&
        (!(await this.renewal.verified()) || !current())
      )
        return;
      const body = await createInvitation(this.body, {
        reviewed: !this.plain,
        passive: true,
        isCurrent: current,
        verifySession: this.renewal.verified,
      });
      if (!(await this.renewal.verified()) || !current()) return;
      if (
        !body?.id ||
        typeof body.email !== 'string' ||
        body.email.toLowerCase() !== this.email.trim().toLowerCase() ||
        body.status !== 'pending'
      ) {
        this.markUncertain();
        return;
      }
      this.sent = body;
      this.step = 3;
      this.dispatchEvent(
        new CustomEvent('invite-person-sent', {
          detail: {
            id: body.id,
            email: body.email,
            email_sent: body.email_sent,
          },
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      if (!(await this.renewal.verified()) || !current()) return;
      if (error instanceof ApiError && error.status < 500) {
        this.teamRequired = error.detail?.required_plan === 'team';
        this.sendError = error.message;
        await this.updateComplete;
        if (current())
          this.renderRoot
            .querySelector<HTMLElement>('.error[role=alert]')
            ?.focus();
      } else this.markUncertain();
    } finally {
      if (this.generation === generation) this.sending = false;
    }
  }

  private markUncertain(): void {
    this.uncertain = true;
    this.sendError =
      'Could not confirm the invitation. Check People before sending another.';
    this.dispatchEvent(
      new CustomEvent('invite-person-uncertain', {
        detail: { email: this.email },
        bubbles: true,
        composed: true,
      })
    );
  }

  private async resend(): Promise<void> {
    const generation = this.generation;
    const current = (): boolean => this.current(generation);
    const sent = this.sent;
    if (!current() || !sent || this.sending || sent.email_sent !== false)
      return;
    this.sending = true;
    try {
      if (
        this.renewal.checking &&
        (!(await this.renewal.verified()) || !current())
      )
        return;
      const delivery = await resendInvitation(
        sent.id,
        () => !this.renewal.checking && current()
      );
      if (!(await this.renewal.verified())) return;
      if (current()) {
        this.sent = {
          ...sent,
          email_sent: delivery.email_sent === true,
          email_error: delivery.email_error,
        };
        if (this.queued && delivery.email_sent === true)
          this.dispatchEvent(new CustomEvent('invite-email-sent'));
      }
    } catch {
      if (current())
        this.sent = { ...sent, email_error: 'Could not confirm delivery.' };
    } finally {
      if (generation === this.generation) this.sending = false;
    }
  }

  private renderPerson() {
    return html`<form
      class="stack"
      @submit=${(e: Event) => {
        e.preventDefault();
        this.next();
      }}
    >
      <label
        ><span class="label">Email</span>
        <input
          type="email"
          autocomplete="off"
          .value=${this.email}
          @input=${(e: Event) => (this.email = (e.target as HTMLInputElement).value)}
          aria-describedby="email-help"
          required
        />
        <span id="email-help" class="help"
          >Only the address identifies them.</span
        >
      </label>
      <fieldset>
        <legend>Role</legend>
        ${
          this.rolesEnforced
            ? nothing
            : html`<p class="help">
                This account has no role controls: every member can manage
                people and rules. The label is shown, not enforced.
              </p>`
        }
        ${(Object.keys(ROLE_TITLE) as RoleChoice[]).map(
          (role) =>
            html`<label class="choice">
              <input
                type="radio"
                name="role"
                .checked=${(this.roleChosen || !this.rolesEnforced) && this.roleChoice === role}
                @change=${() => {
                  this.roleChosen = true;
                  this.roleChoice = role;
                }}
              />
              <span
                >${ROLE_TITLE[role]}<br /><small
                  >${ROLE_MEANING[role]}</small
                ></span
              >
            </label>`
        )}
        ${this.roleLimit ? html`<span class="help">${this.roleLimit}</span>` : nothing}
      </fieldset>
      ${
        this.roleChoice === 'approver'
          ? html`<label
              ><span class="label">Approval workflow</span>
              <select
                .value=${this.workflowId}
                @change=${(e: Event) => (this.workflowId = (e.target as HTMLSelectElement).value)}
              >
                <option value="">Choose a workflow</option>
                ${this.workflows.map((w) => html`<option value=${w.id}>${w.name}</option>`)}
              </select>
            </label>`
          : nothing
      }
      ${
        this.teams.length
          ? html`<details>
              <summary>More options</summary>
              <fieldset>
                <legend>Teams</legend>
                ${this.teams.map(
                  (team) =>
                    html`<label class="choice">
                      <input
                        type="checkbox"
                        .checked=${this.teamIds.includes(team.id)}
                        @change=${(e: Event) => {
                          const on = (e.target as HTMLInputElement).checked;
                          this.teamIds = on
                            ? [...this.teamIds, team.id]
                            : this.teamIds.filter((id) => id !== team.id);
                        }}
                      />
                      <span>${team.name}</span>
                    </label>`
                )}
              </fieldset>
            </details>`
          : nothing
      }
      ${this.fieldError ? html`<span class="error" role="alert">${this.fieldError}</span>` : nothing}
    </form>`;
  }

  private memberNames(set: ToolSet): string[] {
    return set.members.map((m) => {
      if (!m.mcp_server_id) return m.tool_name ?? 'Built-in tools';
      const any = [...this.toolNames.entries()].find(([id]) =>
        id.startsWith(m.mcp_server_id + '/')
      );
      const server = any?.[1].server ?? 'a server';
      return m.tool_name
        ? `${m.tool_name} on ${server}`
        : `Every tool on ${server}`;
    });
  }

  private renderTools() {
    if (this.delegated)
      return html`<div class="stack">
        <p>
          No tool set is planned. You can invite people, but choosing their
          tools needs an account admin. An admin can assign a tool set after
          they join.
        </p>
      </div>`;
    if (this.sets === null)
      return html`<div class="stack" aria-busy="true">
        ${[0, 1, 2].map(() => html`<div class="placeholder"></div>`)}
      </div>`;
    return html`<fieldset>
      <legend>Tool set</legend>
      ${
        this.sets.length
          ? nothing
          : html`<p class="help">
              Create a tool set or explicitly choose No tools.
            </p>`
      }
      ${this.sets.map(
        (set) =>
          html`<label class="choice">
              <input
                type="radio"
                name="set"
                .checked=${this.toolSet === set.id}
                @change=${() => (this.toolSet = set.id)}
              />
              <span
                >${set.name}${set.read_only ? html` <small>Read-only</small>` : nothing}<br /><small
                  >${set.description || `${set.members.length} selected`}</small
                ></span
              >
            </label>
            <details
              ?open=${this.inspect === set.id}
              @toggle=${(e: Event) => {
                if ((e.target as HTMLDetailsElement).open)
                  this.inspect = set.id;
              }}
            >
              <summary class="help">Inspect ${set.name}</summary>
              <ul class="set-tools">
                ${this.memberNames(set).map((name) => html`<li>${name}</li>`)}
                ${(set.rules ?? []).map(
                  (r) =>
                    html`<li>
                      ${r.tool_name ?? 'Every tool'}:
                      ${r.decision === 'require_approval' ? 'held for approval' : r.decision === 'deny' ? 'refused' : 'allowed'}
                    </li>`
                )}
              </ul>
            </details>`
      )}
      <label class="choice">
        <input
          type="radio"
          name="set"
          .checked=${this.toolSet === NO_TOOLS}
          @change=${() => (this.toolSet = NO_TOOLS)}
        />
        <span
          >No tools<br /><small
            >An explicit empty set. Add tools later.</small
          ></span
        >
      </label>
      ${this.fieldError ? html`<span class="error" role="alert">${this.fieldError}</span>` : nothing}
    </fieldset>`;
  }

  private renderReview() {
    const name = this.firstName;
    const servers = new Set(
      (this.preview?.samples ?? [])
        .filter(dependsOnSignIn)
        .flatMap((s) => (s.preview.signin ?? []).map((x) => x.server_name))
    );
    const signin = [...servers];
    return html`<div class="stack">
      <p class="summary">
        <b>${this.email}</b> · <b>${ROLE_TITLE[this.roleChoice]}</b> ·
        ${this.setName}
      </p>
      <p>
        ${
          signin.length
            ? `${name} signs in to ${signin.join(' and ')} with their own account. Shared rules apply.`
            : 'Shared rules apply to every call.'
        }
      </p>
      ${this.handoffStep ? html`<p>After sending, confirm Hand off to assign this step when the invitation is accepted.</p>` : nothing}
      ${
        this.delegated
          ? html`<p>
              No tool access is planned with this invitation, so there is no
              preview. An account admin decides it after they join.
            </p>`
          : html`<what-this-allows
              .subject=${{ kind: 'invitee', id: 'new' }}
              .invitee=${this.planned}
              subjectName=${name}
              @what-this-allows-state=${(e: CustomEvent<AllowsState>) => (this.preview = e.detail)}
            ></what-this-allows>`
      }
      ${
        this.sendError
          ? html`<div class="error" role="alert" tabindex="-1">
              ${this.sendError}
              ${this.teamRequired ? html`<sl-button ?loading=${this.sending} @click=${this.checkout}>Start Team trial</sl-button>` : nothing}
            </div>`
          : nothing
      }
    </div>`;
  }

  private renderVerify() {
    const sent = this.sent;
    if (!sent) return nothing;
    const delivered = sent.email_sent !== false;
    return html`<div class="stack" role="status">
      <p>
        <sl-badge class="chip" pill variant="warning"
          >Awaiting acceptance</sl-badge
        >
        Invitation for <b>${sent.email}</b> is pending.
      </p>
      <p>
        ${
          delivered
            ? 'The invitation email was sent.'
            : `The email was not delivered: ${sent.email_error ?? 'unknown error'}.`
        }
        Delivery is not access: their first call shows which sign-in they used.
      </p>
      ${
        delivered || this.handoffStep
          ? nothing
          : html`<sl-button
              size="small"
              ?loading=${this.sending}
              @click=${this.resend}
              >Retry delivery</sl-button
            >`
      }
    </div>`;
  }

  private renderFoot() {
    const back =
      this.step > 0 && this.step < 3
        ? html`<sl-button
            ?disabled=${this.sending || this.uncertain}
            @click=${() => (this.step -= 1)}
            >Back</sl-button
          >`
        : html`<span></span>`;
    let primary;
    if (this.step < 2)
      primary = html`<sl-button variant="primary" @click=${this.next}
        >Continue</sl-button
      >`;
    else if (this.step === 2)
      primary = html`<sl-button
        variant="primary"
        ?loading=${this.sending}
        ?disabled=${this.uncertain || !(this.plain || this.preview?.fresh)}
        @click=${this.send}
        >Send invite</sl-button
      >`;
    else
      primary = html`<sl-button variant="primary" @click=${this.close}
        >Done</sl-button
      >`;
    return html`<div slot="footer" class="foot">${back}${primary}</div>`;
  }

  render() {
    const body = this.denied
      ? html`<p>
          You cannot send an invitation here. An account admin can review your
          access.
        </p>`
      : this.loadError
        ? html`<p role="alert">
            ${this.loadError}
            <sl-button size="small" @click=${this.load}>Retry</sl-button>
          </p>`
        : [
            this.renderPerson,
            this.renderTools,
            this.renderReview,
            this.renderVerify,
          ][this.step]!.call(this);
    return html`<sl-dialog
      ?open=${this.open}
      @sl-request-close=${(e: CustomEvent) => {
        if (this.sending) e.preventDefault();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === this.dialog && !this.dialog?.open && this.open)
          this.close();
      }}
    >
      <span slot="label"
        ><span class="step"
          >Step ${this.step + 1} of 4 · ${STEPS[this.step]}</span
        ><span class="title">Invite a person</span></span
      >
      ${body} ${this.denied || this.loadError ? nothing : this.renderFoot()}
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'invite-person': InvitePerson;
  }
}
