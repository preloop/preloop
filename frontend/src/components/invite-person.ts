import { invitationLimit } from '../services/plan-limit';
import { directoryRoles } from '../services/directory-roles';
import { ROLE_LABELS, roleLabel, type RoleLabelId } from '../utils/role-labels';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  APPROVAL_ROUTES_PATH,
  ApiError,
  createInvitation,
  getFeatures,
  getMCPServers,
  getToolsSummary,
  resendInvitation,
} from '../api';
import './invitation-link';
import './tool-sets-panel';
import {
  InvitationSession,
  sessionOwner,
} from '../controllers/invitation-session';
import { currentConsoleSession } from '../console-session';
import { consoleHref } from '../console-route-aliases';
import { hasPermission } from '../permissions';
import {
  ACCESS_UNAVAILABLE,
  InviteAccessError,
  PlanLimitError,
  ROLES_UNAVAILABLE,
  invitationAllowed,
  readInviteAccess,
  readInviteOption,
} from '../services/invite-access';
import {
  activeInviteHost,
  startTeamTrial,
  type ReviewedDraft,
} from './invitation-checkout';
import type { MemberAccess, ToolSet } from '../services/tool-sets';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import type { Role, Team, InvitationCreate } from '../types';
import { readPreviewChoices } from './effective-access-preview';
import {
  dependsOnSignIn,
  type AllowsState,
  type PlannedAccess,
} from './what-this-allows';

export type RoleChoice = RoleLabelId;

/** What each label means: the one list the Roles page also reads. */
export const ROLE_MEANING = Object.fromEntries(
  ROLE_LABELS.map((label) => [label.id, label.meaning])
) as Record<RoleChoice, string>;

export const ROLE_TITLE: Record<RoleChoice, string> = {
  admin: roleLabel('admin').name,
  developer: roleLabel('developer').name,
  member: roleLabel('member').name,
  viewer: roleLabel('viewer').name,
  approver: roleLabel('approver').name,
};

/** The role each label stands for. Labels are never stored as roles. */
export const ROLE_NAME: Record<RoleChoice, string> = {
  admin: 'admin',
  developer: 'developer',
  member: 'executor',
  viewer: 'viewer',
  approver: 'executor',
};

/** Never substitute an account role for the built-in behind an invite label. */
function inviteRole(roles: Role[], choice: RoleChoice): Role | undefined {
  const matches = roles.filter(
    (r) => r.is_system_role === true && r.name === ROLE_NAME[choice]
  );
  const role = matches[0];
  return matches.length === 1 &&
    typeof role?.id === 'string' &&
    role.id.trim() &&
    roles.filter((r) => r.id === role.id).length === 1
    ? role
    : undefined;
}

/** An invitation that waits, and the access it carries in words. */
export interface PendingInvitation {
  id: string;
  access: string;
}

/** What was already chosen when the account is created directly instead. */
export interface DirectDraft {
  email: string;
  /** Set once an invitation is pending: its access goes to the new person. */
  invitation?: PendingInvitation;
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
    if (!role) throw new InviteAccessError(ROLES_UNAVAILABLE);
    body.role_ids = [role.id];
  }
  if (input.toolSet === NO_TOOLS) body.no_tools = true;
  else if (input.toolSet) body.tool_set_id = input.toolSet;
  if (input.role === 'approver' && input.workflowId)
    body.workflow_id = input.workflowId;
  return body;
}

/**
 * Invite a person: email, a verified role where required, exactly one tool set (or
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
  @state() private planLimit = false;
  @state() private fieldError = '';
  @state() private sendError = '';
  @state() private sending = false;
  @state() private sent: Sent | null = null;
  /** The server said it has no mail server; unknown reads as false. */
  @state() private mailMissing = false;
  @state() private preview: AllowsState | null = null;
  /**
   * invite_users without tool-set authority: the server accepts a plain
   * invitation (no planned set), as the classic page sent it.
   */
  @state() private delegated = false;
  /** The in-place tool set editor, open from the Tools step (#3356). */
  @state() private creatingSet = false;
  @state() private catalogueLoading = false;
  @state() private catalogueError = false;
  @state() private catalogue: {
    tools: Awaited<ReturnType<typeof getToolsSummary>>;
    servers: { id: string; name: string }[];
  } | null = null;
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
      .error a {
        margin-inline-start: 0.3em;
        color: var(--sl-color-primary-600);
        text-decoration: underline;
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
      sl-dialog::part(body) {
        font-size: var(--console-text-body);
        line-height: 1.5;
        overflow-wrap: anywhere;
      }
      input[type='email'] {
        box-sizing: border-box;
        min-width: 0;
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base),
        sl-dialog::part(close-button) {
          min-height: 44px;
          min-width: 44px;
        }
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
      invitationAllowed(currentConsoleSession()) &&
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

  /** Read the current member's authority before requesting any catalogues. */
  private async choices(
    current: () => boolean,
    checking = false
  ): Promise<
    | {
        roles: Role[];
        teams: Team[];
        workflows: Workflow[];
        delegated: boolean;
        rbac: boolean;
      }
    | undefined
  > {
    const { signal } = this.reader;
    const access = await readInviteAccess(
      this.session,
      signal,
      this.queued
    ).catch((error: unknown) => {
      if (error instanceof InviteAccessError) throw error;
      throw new InviteAccessError(ACCESS_UNAVAILABLE);
    });
    if (!current() || !(await this.renewal.verified()) || !current()) return;
    const [roles, teams, mine] = await Promise.all([
      access.rbac ? this.readRoles(signal) : [],
      access.teams && (!checking || this.teamIds.length)
        ? readInviteOption<{ teams: Team[] }>('/teams?skip=0&limit=100', signal)
            .then((r) => r.teams)
            .catch(() => [])
        : [],
      readInviteOption<MemberAccess>('/tool-sets/mine', signal),
    ]);
    if (!current()) return;
    if (typeof mine?.can_manage !== 'boolean')
      throw new InviteAccessError(ACCESS_UNAVAILABLE);
    const delegated = !mine.can_manage;
    if (
      delegated &&
      (this.handoffStep || this.toolSet || this.resumed?.person.toolSet)
    )
      throw new InviteAccessError(
        'You cannot send an invitation here. An account admin must review the tool access.'
      );
    const workflows: Workflow[] =
      !delegated &&
      access.workflows &&
      (!checking || this.roleChoice === 'approver')
        ? await readInviteOption<Workflow[]>(
            APPROVAL_ROUTES_PATH,
            signal
          ).catch(() => [])
        : [];
    if (!current()) return;
    if (!Array.isArray(workflows))
      throw new InviteAccessError(ACCESS_UNAVAILABLE);
    if (
      !Array.isArray(teams) ||
      teams.some(
        (t) =>
          t.account_id && t.account_id !== this.session?.cache.scope.account
      )
    )
      throw new InviteAccessError('Could not verify teams. Try again.');
    return { roles, teams, delegated, workflows, rbac: access.rbac };
  }

  private async readRoles(signal: AbortSignal): Promise<Role[]> {
    try {
      const { roles } = await directoryRoles(signal, readInviteOption);
      if (
        Object.keys(ROLE_NAME).some((choice) =>
          inviteRole(roles, choice as RoleChoice)
        )
      )
        return roles;
    } catch (error) {
      signal.throwIfAborted();
      if (error instanceof PlanLimitError) throw error;
    }
    throw new InviteAccessError(ROLES_UNAVAILABLE);
  }

  async load(): Promise<void> {
    const generation = ++this.generation;
    this.reader.abort();
    this.reader = new AbortController();
    const current = (): boolean => this.current(generation);
    this.loadError = '';
    this.planLimit = false;
    this.roleChosen = false;
    this.step = 0;
    this.preview = null;
    this.sets = null;
    try {
      const options = await this.choices(current);
      if (!options || !current()) return;
      const [sets, choices] = options.delegated
        ? ([[], { tools: [] }] as const)
        : await Promise.all([
            readInviteOption<ToolSet[]>('/tool-sets', this.reader.signal),
            readPreviewChoices().refresh.catch(() => ({ tools: [] })),
          ]);
      if (!(await this.renewal.verified()) || !current()) return;
      if (!Array.isArray(sets)) throw new InviteAccessError(ACCESS_UNAVAILABLE);
      this.delegated = options.delegated;
      void getFeatures()
        .then(({ features }) => {
          if (current()) this.mailMissing = features?.email_delivery === false;
        })
        .catch(() => undefined);
      this.rolesEnforced = options.rbac;
      this.roles = options.roles;
      this.teams = options.teams;
      this.workflows = options.workflows;
      // One agent's own selection refuses everyone else.
      this.sets = sets.filter((set) => !set.private);
      if (this.resumed) this.restoreChoices(this.resumed, this.sets);
      this.toolNames = new Map(
        (choices.tools ?? []).map((t) => [
          t.id,
          { name: t.name, server: t.detail },
        ])
      );
      this.dispatchEvent(new CustomEvent('invite-access-verified'));
    } catch (error) {
      if (this.open && generation === this.generation) {
        this.planLimit = error instanceof PlanLimitError;
        this.loadError =
          error instanceof InviteAccessError
            ? error.message
            : 'Could not load available roles and tool sets.';
      }
    }
  }

  /** Recheck the exact choice. A changed grant needs another review. */
  private async verifyChoices(current: () => boolean): Promise<boolean> {
    try {
      if (!(await this.renewal.verified()) || !current()) return false;
      const next = await this.choices(current, true);
      if (!next || !(await this.renewal.verified()) || !current()) return false;
      const before = inviteRole(this.roles, this.roleChoice);
      const after = inviteRole(next.roles, this.roleChoice);
      if (
        next.rbac !== this.rolesEnforced ||
        next.delegated !== this.delegated ||
        (next.rbac &&
          (!this.roleChosen ||
            !before ||
            !after ||
            before.id !== after.id ||
            JSON.stringify([...permissionsOf(before)].sort()) !==
              JSON.stringify([...permissionsOf(after)].sort()))) ||
        this.teamIds.some((id) => !next.teams.some((t) => t.id === id)) ||
        (this.roleChoice === 'approver' &&
          !next.workflows.some((w) => w.id === this.workflowId))
      )
        throw new InviteAccessError(
          'Access choices changed. Close this invitation and review access again.'
        );
      return true;
    } catch (error) {
      if (current())
        this.sendError =
          error instanceof InviteAccessError
            ? error.message
            : ACCESS_UNAVAILABLE;
      return false;
    }
  }

  /** Return to Person. The previews and confirmation must be made again. */
  private restoreChoices(draft: ReviewedDraft, sets: ToolSet[]): void {
    const { role, workflowId, toolSet } = draft.person;
    const validRole = this.rolesEnforced
      ? draft.roleIds.length === 1 &&
        inviteRole(this.roles, role)?.id === draft.roleIds[0]
      : !draft.roleIds.length && (role === 'member' || role === 'approver');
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
    this.delegated = this.teamRequired = this.sending = false;
    this.inspect = this.loadError = '';
    this.step = 0;
    this.uncertain = false;
    this.email = '';
    this.roleChoice = 'member';
    this.roleChosen = false;
    this.rolesEnforced = false;
    this.workflowId = '';
    this.teamIds = [];
    this.toolSet = '';
    this.fieldError = '';
    this.planLimit = false;
    this.sendError = '';
    this.sent = null;
    this.preview = null;
    this.creatingSet = this.catalogueError = false;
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
      this.sets === null ||
      this.loadError ||
      (this.rolesEnforced && !this.roleChosen)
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
    if (
      this.roleChoice === 'approver' &&
      !this.workflows.some((w) => w.id === this.workflowId)
    ) {
      this.fieldError = 'Choose the route this approver decides for.';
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
    if (
      !this.current(this.generation) ||
      this.sending ||
      this.step >= 2 ||
      !this.validatePerson()
    )
      return;
    if (this.step === 1 && !this.toolSet && !this.plain) {
      this.fieldError = 'Choose a tool set or No tools.';
      return;
    }
    this.fieldError = '';
    this.preview = null;
    this.teamRequired = false;
    this.planLimit = false;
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

  /** The review found a selection that no person can use, so do not send. */
  private get refused(): boolean {
    return !!this.preview?.samples.some((sample) =>
      sample.preview.stages.some(
        (stage) =>
          stage.key === 'private_selection' && stage.outcome === 'block'
      )
    );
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
      !this.validatePerson() ||
      !(this.plain || (this.toolSet && this.preview?.fresh && !this.refused))
    )
      return;
    this.sending = true;
    this.planLimit = false;
    this.sendError = '';
    this.teamRequired = false;
    try {
      if (
        !(await this.verifyChoices(current)) ||
        !current() ||
        (!this.plain && !this.preview?.fresh)
      )
        return;
      const body = await createInvitation(this.body, {
        reviewed: !this.plain,
        passive: true,
        isCurrent: current,
        verifySession: () => this.verifyChoices(current),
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
        const limit =
          error.status === 402
            ? invitationLimit(
                error.detail,
                hasPermission(
                  this.session?.permissions ?? null,
                  'manage_billing'
                )
              )
            : undefined;
        this.teamRequired = !!limit?.trial;
        this.planLimit = !!limit && !limit.trial;
        this.sendError = limit?.message ?? error.message;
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

  /**
   * On a server without email the invitation cannot arrive. Say that a link
   * comes at the end, and offer to create the member directly to those who may.
   */
  private renderDirect() {
    if (!this.mailMissing) return nothing;
    const manage = hasPermission(
      currentConsoleSession()?.permissions ?? null,
      'manage_users'
    );
    const link = html`<a
      href="/console/people?dialog=create"
      @click=${(e: Event) => {
        const detail: DirectDraft = {
          email: this.email.trim(),
          ...(this.sent
            ? {
                invitation: { id: this.sent.id, access: this.accessSummary },
              }
            : {}),
        };
        const taken = !this.dispatchEvent(
          new CustomEvent('invite-create-direct', { cancelable: true, detail })
        );
        if (taken) e.preventDefault();
      }}
      >create the account for them</a
    >`;
    if (this.sent)
      return manage
        ? html`<p data-testid="invite-direct">
            Or ${link} and share a password. They keep the access you chose.
          </p>`
        : nothing;
    return html`<p data-testid="invite-direct">
      This server cannot send email. You get a link to share at the
      end${manage ? html`, or ${link} now` : nothing}.
    </p>`;
  }

  /** The reviewed access in words: role, tool set, teams and route. */
  private get accessSummary(): string {
    return [
      this.rolesEnforced ? ROLE_TITLE[this.roleChoice] : '',
      this.setName,
      ...this.teams
        .filter((team) => this.teamIds.includes(team.id))
        .map((team) => team.name),
      this.roleChoice === 'approver'
        ? (this.workflows.find((w) => w.id === this.workflowId)?.name ?? '')
        : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  private async resend(): Promise<void> {
    const generation = this.generation;
    const current = (): boolean => this.current(generation);
    const sent = this.sent;
    if (!current() || !sent || this.sending || sent.email_sent !== false)
      return;
    this.sending = true;
    this.planLimit = false;
    this.sendError = '';
    try {
      if (!(await this.verifyChoices(current)) || !current()) return;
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
      data-agent-form="person.invite"
      @submit=${(e: Event) => {
        e.preventDefault();
        this.next();
      }}
    >
      <label
        ><span class="label">Email</span>
        <input
          type="email"
          data-agent-field="email"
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
      ${this.renderDirect()}
      ${
        this.rolesEnforced
          ? html`<fieldset>
              <legend>Choose a role</legend>
              ${(Object.keys(ROLE_TITLE) as RoleChoice[])
                .filter((role) => inviteRole(this.roles, role))
                .map(
                  (role) =>
                    html`<label class="choice">
                      <input
                        type="radio"
                        name="role"
                        value=${role}
                        .checked=${this.roleChosen && this.roleChoice === role}
                        @change=${() => {
                          this.roleChosen = true;
                          this.roleChoice = role;
                          this.fieldError = '';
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
            </fieldset>`
          : html`
              <p>
                This account has no role controls.
                ${
                  this.session?.permissions === null
                    ? 'Every member can manage people and rules.'
                    : 'This invitation assigns no role. Account rules determine access.'
                }
              </p>
              ${
                this.workflows.length
                  ? html`<label class="choice">
                      <input
                        type="checkbox"
                        .checked=${this.roleChoice === 'approver'}
                        @change=${(event: Event) => {
                          this.roleChoice = (event.target as HTMLInputElement)
                            .checked
                            ? 'approver'
                            : 'member';
                        }}
                      />
                      Add to an approval route
                    </label>`
                  : nothing
              }
            `
      }
      ${
        this.roleChoice === 'approver'
          ? html`<label
              ><span class="label">Approval route</span>
              <select
                @change=${(e: Event) => (this.workflowId = (e.target as HTMLSelectElement).value)}
              >
                <option value="">Choose a route</option>
                ${this.workflows.map(
                  (w) =>
                    html`<option
                      value=${w.id}
                      .selected=${w.id === this.workflowId}
                    >
                      ${w.name}
                    </option>`
                )}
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

  /** Open the tool set editor in place; the invite keeps its draft. */
  private async createSet(): Promise<void> {
    if (this.catalogueLoading || this.delegated) return;
    const generation = this.generation;
    this.catalogueLoading = true;
    this.catalogueError = false;
    try {
      const [tools, servers] = this.catalogue
        ? [this.catalogue.tools, this.catalogue.servers]
        : await Promise.all([getToolsSummary(), getMCPServers()]);
      if (generation !== this.generation || !this.open) return;
      this.catalogue = {
        tools,
        servers: servers.map((server) => ({
          id: server.id,
          name: server.name,
        })),
      };
      this.creatingSet = true;
    } catch {
      if (generation === this.generation) this.catalogueError = true;
    } finally {
      if (generation === this.generation) this.catalogueLoading = false;
    }
  }

  /** The new set joins the choices and is selected, ready for Review. */
  private onSetCreated(event: CustomEvent<ToolSet>): void {
    const set = event.detail;
    if (!this.creatingSet || !set?.id || this.sets === null) return;
    this.sets = [...this.sets.filter((s) => s.id !== set.id), set];
    this.toolSet = set.id;
    this.fieldError = '';
    this.creatingSet = false;
  }

  private async onSetCancel(event: Event): Promise<void> {
    const editor = event.currentTarget as HTMLElement & {
      hideCreationDialog(): Promise<void>;
    };
    if (!this.creatingSet) return;
    await editor.hideCreationDialog?.();
    this.creatingSet = false;
  }

  private renderCreateSet() {
    return html`<sl-button
        variant="text"
        size="small"
        data-create-set
        ?loading=${this.catalogueLoading}
        @click=${() => this.createSet()}
        >Create a tool set</sl-button
      >
      ${
        this.catalogueError
          ? html`<p class="error" role="alert">
              Could not load the tools to choose from. Try again, or choose a
              saved set.
            </p>`
          : nothing
      }
      ${
        this.creatingSet && this.catalogue
          ? html`<tool-sets-panel
              create-only
              .tools=${this.catalogue.tools}
              .servers=${this.catalogue.servers}
              @tool-set-created=${this.onSetCreated}
              @tool-set-cancel=${this.onSetCancel}
            ></tool-sets-panel>`
          : nothing
      }`;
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
              No tool set exists yet. Create one here, or choose No tools.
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
      ${this.renderCreateSet()}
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
        <b>${this.email}</b> ·
        <b
          >${this.rolesEnforced ? ROLE_TITLE[this.roleChoice] : this.session?.permissions === null ? 'Full account access' : 'No role assigned'}</b
        >
        · ${this.setName}
        ${
          this.roleChoice === 'approver'
            ? html` · Approver for
              ${this.workflows.find((w) => w.id === this.workflowId)?.name}`
            : nothing
        }
        ${
          this.teamIds.length
            ? html` · Teams ·
              ${this.teams
                .filter((team) => this.teamIds.includes(team.id))
                .map((team) => team.name)
                .join(', ')}`
            : nothing
        }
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
              This invitation sets no tool limit. Existing account and team
              rules apply. There is no tool preview.
            </p>`
          : html`<what-this-allows
              .subject=${{ kind: 'invitee', id: 'new' }}
              .invitee=${this.planned}
              subjectName=${name}
              @what-this-allows-state=${(e: CustomEvent<AllowsState>) => (this.preview = e.detail)}
            ></what-this-allows>`
      }
      ${
        this.refused
          ? html`<p class="error" role="alert">
              This access includes a tool selection that belongs to one agent,
              so every call by ${name} would be refused. Go back and choose
              ${this.teamIds.length ? 'another tool set or team' : 'another tool set'}.
            </p>`
          : nothing
      }
      ${
        this.sendError
          ? html`<div class="error" role="alert" tabindex="-1">
              ${this.sendError}
              ${this.planLimit ? html`<a href=${consoleHref('/console/settings/plan')}>Compare plans</a>` : nothing}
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
            : this.mailMissing
              ? 'This server cannot send email, so share the link yourself.'
              : `The email was not delivered: ${(sent.email_error ?? 'unknown error').replace(/\.$/, '')}.`
        }
        ${
          this.mailMissing
            ? nothing
            : 'Delivery is not access: their first call shows which sign-in they used.'
        }
      </p>
      ${this.sendError ? html`<p role="alert">${this.sendError}</p>` : nothing}
      ${
        !delivered && this.mailMissing
          ? html`<invitation-link
                .invitationId=${sent.id}
                .email=${sent.email}
              ></invitation-link>
              ${this.renderDirect()}`
          : nothing
      }
      ${
        delivered || this.handoffStep || this.mailMissing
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
        ?disabled=${this.uncertain || !(this.plain || (this.preview?.fresh && !this.refused))}
        @click=${this.send}
        >${this.mailMissing ? 'Create invitation' : 'Send invite'}</sl-button
      >`;
    else
      primary = html`<sl-button
        variant=${this.mailMissing ? 'default' : 'primary'}
        @click=${this.close}
        >Done</sl-button
      >`;
    return html`<div slot="footer" class="foot">${back}${primary}</div>`;
  }

  render() {
    const body = this.loadError
      ? html`<div class="stack">
          <span role="alert">${this.loadError}</span>
          <div>
            ${
              this.planLimit
                ? html`<sl-button href=${consoleHref('/console/settings/plan')}
                    >Compare plans</sl-button
                  >`
                : html`<sl-button @click=${this.load}>Retry</sl-button>`
            }
          </div>
        </div>`
      : this.sets === null
        ? html`<div
            class="stack"
            aria-busy="true"
            aria-label="Checking invitation access"
          >
            ${[0, 1, 2].map(() => html`<div class="placeholder"></div>`)}
          </div>`
        : [
            this.renderPerson,
            this.renderTools,
            this.renderReview,
            this.renderVerify,
          ][this.step]!.call(this);
    return html`<sl-dialog
      data-console-form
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
      ${body}
      ${this.sets === null || this.loadError ? nothing : this.renderFoot()}
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'invite-person': InvitePerson;
  }
}
