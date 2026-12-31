import {
  peopleControls,
  peopleSearch,
  peopleFilters,
  peopleSelect,
} from './people-controls';
import { pinControl } from '../../components/pin-view';
import { focusFormTitle, type FormRequest } from '../../services/console-form';
import { LOCATION_CHANGED, Router } from '../../router';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { ApiError, fetchWithAuth, getFeatures } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { peopleShape } from './people-routes';
import type { ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import { artifactLimits } from '../../components/artifact-limits';
import '../../components/console-route-skeleton';
import { type ConsoleRow } from '../../components/console-windowed-list';
import '../../components/console-windowed-list';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import {
  InvitationSession,
  sessionOwner,
} from '../../controllers/invitation-session';
import {
  activeInviteHost,
  discardInviteDraft,
  takeInviteDraft,
  type ReviewedDraft,
} from '../../components/invitation-checkout';
import '../../components/invite-person';
import '../../components/invite-several';
import '../../components/member-create-dialog';
import { copyInvitationLink } from '../../components/invitation-link';
import type { DirectDraft } from '../../components/invite-person';
import '../../components/role-assign-dialog';
import { roleLabel } from '../../utils/role-label';
import type { RoleSubject } from '../../components/role-assign-dialog';
import { warmOnIntent } from '../../console-intent';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import type { ConsoleQuery } from '../../console-read-cache';
import {
  ConsolePager,
  primePage,
  type CursorSource,
} from '../../console-paging';
import type { ConsoleReadCache } from '../../console-read-cache';
import {
  consoleSessionReady,
  type ConsoleSession,
} from '../../console-session';
import { enterConsolePage } from '../../console-transition';
import { hasPermission } from '../../permissions';
import { invitationAllowed, verifyInviter } from '../../services/invite-access';
import { pageTitle } from '../../utils/page-title';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  formatRelativeTime,
  formatLocalDateTime,
  formatRelativeOrFuture,
  parseUTCDate,
} from '../../utils/date';

/** One member or invitation, projected for the list. No grants, no tokens. */
export interface PersonRow {
  id: string;
  key: string;
  kind: 'member' | 'invitation';
  personId: string;
  name: string;
  email: string;
  state: string;
  role: string;
  inherited?: string;
  approver?: boolean;
  rolesEnabled?: boolean;
  toolSet: string;
  team: string;
  when?: string;
  sentAt?: string;
  invitedBy?: string;
  inviterName?: string;
  acceptedAt?: string;
  signIn?: SignIn;
  acceptedUserId?: string;
}

interface ApiRole {
  label: 'admin' | 'member' | 'approver';
  owner: boolean;
  extra: string[];
  enforced: boolean;
  assigned?: string[];
  inherited?: string[];
  approver?: boolean;
}

interface SignIn {
  user_source: string;
  oauth_provider?: string | null;
  email_verified: boolean | null;
  last_login: string | null;
}

const sourceLabels = new Map([
  ['local', 'Password'],
  ['password', 'Password'],
  ['google', 'Google'],
  ['github', 'GitHub'],
  ['microsoft', 'Microsoft'],
  ['saml', 'SSO'],
  ['sso', 'SSO'],
  ['ldap', 'LDAP'],
  ['ad', 'Active Directory'],
  ['oauth', 'OAuth'],
  ['invitation', 'Invitation'],
]);
function sourceLabel(signIn: SignIn): string {
  const source = signIn.user_source?.toLowerCase();
  const key = (
    source === 'oauth' ? signIn.oauth_provider?.toLowerCase() || source : source
  )?.replace(/^oauth_/, '');
  return key
    ? (sourceLabels.get(key) ??
        key.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()))
    : 'Unknown';
}

function loginTime(date: string | null): unknown {
  if (date === null) return 'Never';
  if (!date || !Number.isFinite(parseUTCDate(date).getTime())) return 'Unknown';
  return html`<time datetime=${date} title=${formatLocalDateTime(date)}
    >${formatRelativeTime(date, new Date(), { maxRelativeDays: Number.POSITIVE_INFINITY })}</time
  >`;
}

interface ApiPerson {
  key: string;
  kind: 'member' | 'invitation';
  id: string;
  name: string | null;
  email: string | null;
  state: string;
  role: ApiRole;
  teams: { id: string; name: string }[];
  tool_set_name: string | null;
  last_activity: string | null;
  sign_in?: SignIn | null;
  expires_at: string | null;
  sent_at?: string | null;
  invited_by?: string | null;
  accepted_at?: string | null;
  accepted_user_id: string | null;
}

interface ApiPage {
  items: ApiPerson[];
  next_cursor: string | null;
  counts: {
    members: number;
    invitations: number;
    all_members: number;
    open_invitations: number;
  };
}

export const STATE_FILTERS = [
  ['', 'All states'],
  ['active', 'Active'],
  ['pending', 'Pending'],
  ['expired', 'Expired'],
  ['inactive', 'Inactive'],
  ['history', 'Invitation history'],
] as const;

const STATE_LABEL: Record<string, [string, 'success' | 'warning' | 'neutral']> =
  {
    active: ['Active', 'success'],
    inactive: ['Inactive', 'neutral'],
    pending: ['Pending', 'warning'],
    expired: ['Expired', 'neutral'],
    accepted: ['Accepted', 'neutral'],
    cancelled: ['Cancelled', 'neutral'],
  };

/** "Admin · Owner", "Approver", "Member + tracker_manager". */
export function roleText(role: ApiRole): string {
  const base = { admin: 'Admin', member: 'Member', approver: 'Approver' }[
    role.label
  ];
  const owner = role.owner ? `${base} · Owner` : base;
  return role.extra.length ? `${owner} + ${role.extra.join(', ')}` : owner;
}

export function projectPerson(item: ApiPerson): PersonRow {
  return {
    id: item.key,
    key: item.key,
    kind: item.kind,
    personId: item.id,
    name: item.name || item.email || 'Unnamed',
    email: item.email ?? '',
    state: item.state,
    role: item.role.assigned
      ? item.role.assigned.map(roleLabel).join(', ') || 'No direct role'
      : roleText(item.role),
    inherited: item.role.inherited?.map(roleLabel).join(', '),
    approver: item.role.approver,
    rolesEnabled: item.role.enforced,
    toolSet:
      item.tool_set_name ?? (item.kind === 'invitation' ? 'Not set' : '—'),
    team: item.teams.map((t) => t.name).join(', ') || '—',
    signIn: item.kind === 'member' ? (item.sign_in ?? undefined) : undefined,
    when:
      (item.kind === 'member' ? item.last_activity : item.expires_at) ??
      undefined,
    sentAt: item.sent_at ?? undefined,
    invitedBy:
      item.kind === 'invitation' &&
      item.invited_by &&
      /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(item.invited_by)
        ? item.invited_by
        : undefined,
    acceptedAt: item.accepted_at ?? undefined,
    acceptedUserId: item.accepted_user_id ?? undefined,
  };
}

/** "Sent 3 days ago · Expires in 4 days", or Accepted once joined. */
function invitationDates(row: PersonRow): unknown {
  if (row.kind !== 'invitation') return nothing;
  const at = (label: string, date?: string) =>
    date && Number.isFinite(parseUTCDate(date).getTime())
      ? html`${label}
          <time datetime=${date} title=${formatLocalDateTime(date)}
            >${formatRelativeOrFuture(date)}</time
          >`
      : null;
  const parts = [
    at('Sent', row.sentAt),
    row.acceptedAt
      ? at('Accepted', row.acceptedAt)
      : row.state === 'pending' || row.state === 'expired'
        ? at(row.state === 'expired' ? 'Expired' : 'Expires', row.when)
        : null,
  ].filter(Boolean);
  return parts.length
    ? parts.map((part, i) => html`${i ? ' · ' : ''}${part}`)
    : nothing;
}

export interface PeopleQuery {
  q: string;
  state: string;
  role?: string;
  team_id?: string;
  tool_set_id?: string;
  descending?: string;
}

function peopleKey(query: PeopleQuery): ConsoleQuery {
  return {
    resource: 'people',
    filters: {
      q: query.q,
      state: query.state,
      role: query.role ?? '',
      team_id: query.team_id ?? '',
      tool_set_id: query.tool_set_id ?? '',
    },
    sort: query.descending ? '-name,-key' : 'name,key',
  };
}

/** Read the first page of People ahead of a likely visit. */
export async function warmPeople(session: ConsoleSession): Promise<void> {
  if (!hasPermission(session.permissions, 'view_users')) return;
  const query = { q: '', state: '' };
  await primePage(session.cache, peopleKey(query), peopleSource(query));
}

/** The same filters for the page and the count; counts never follow loaded rows. */
export function peopleSource(
  query: PeopleQuery,
  onDenied?: () => void
): CursorSource<PersonRow> {
  const params = (cursor: string | null, limit: number): string => {
    const search = new URLSearchParams({ limit: String(limit) });
    if (query.q) search.set('q', query.q);
    if (query.state) search.set('state', query.state);
    if (query.role) search.set('role', query.role);
    if (query.team_id) search.set('team_id', query.team_id);
    if (query.tool_set_id) search.set('tool_set_id', query.tool_set_id);
    if (query.descending === 'true') search.set('descending', 'true');
    if (cursor) search.set('cursor', cursor);
    return search.toString();
  };
  const read = async (path: string, signal: AbortSignal): Promise<ApiPage> => {
    const response = await fetchWithAuth(`${REST_API_PREFIX}/people?${path}`, {
      signal,
      passive: true,
    });
    if (response.status === 403 && !signal.aborted) onDenied?.();
    if (!response.ok)
      throw new ApiError('Could not load people.', response.status);
    return response.json();
  };
  return {
    async page(cursor, limit, signal) {
      const page = await read(params(cursor, limit) + '&part=page', signal);
      const items = page.items.map(projectPerson);
      const names = new Map(
        items
          .filter((row) => row.kind === 'member')
          .map((row) => [row.personId, row.name])
      );
      for (const row of items) {
        if (row.invitedBy) row.inviterName = names.get(row.invitedBy);
      }
      return {
        items,
        nextCursor: page.next_cursor,
      };
    },
    async count(signal) {
      const { counts } = await read(params(null, 1) + '&part=count', signal);
      const matched = counts.members + counts.invitations;
      const total = counts.all_members + counts.open_invitations;
      return { matched, total: Math.max(total, matched) };
    },
  };
}

/**
 * People: members and invitations in one list. A pending row shows planned
 * access, never a live grant; Resend and Cancel apply only to outstanding
 * invitations. Behind the new console switch; the old frame keeps
 * user-management-view.
 */
@customElement('members-view')
export class MembersView extends LitElement {
  @state() private session: ConsoleSession | null = null;
  @state() private query: PeopleQuery = { q: '', state: '' };
  @state() private inviting = false;
  /** An invite link brought a person here who may not invite. */
  @state() private inviteDenied = false;
  /** Invite several people: drafts live only inside that dialog. */
  @state() private invitingSeveral = false;
  @state() private resumed?: ReviewedDraft;
  private activation = 0;
  @state() private accessLost = false;
  @state() private directoryDenied = false;
  private readonly renewal = new InvitationSession(
    this,
    () => sessionOwner(this.session),
    () => {
      this.clearInvite();
      this.invitingSeveral = false;
      this.accessLost = true;
      this.pager?.disconnect();
    }
  );
  @state() private artifactGuide = false;
  @state() private creating = false;
  /** What the invite dialog already asked, carried into the create form. */
  @state() private directDraft: DirectDraft | null = null;
  /** The server said it has no mail server; unknown reads as false. */
  @state() private mailMissing = false;
  @state() private roleFor: RoleSubject | null = null;
  private returnFocus?: HTMLElement | null;
  @state() private initialEmail?: string;
  private launch?: AbortSignal;
  @state() private message = '';
  @state() private tick = 0;
  @state() private filtersOpen = false;
  private pager?: ConsolePager<PersonRow>;
  private pending = false;
  private cleanup: Array<() => void> = [];
  private searchTimer?: number;

  static styles = [
    unsafeCSS(consoleStyles),
    peopleControls,
    css`
      :host {
        display: block;
      }
      .person {
        display: inline-flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      console-route-skeleton,
      console-windowed-list {
        --console-columns: minmax(0, 1.5fr) minmax(7rem, 1fr) minmax(0, 1fr)
          minmax(6rem, 1fr) minmax(6rem, 1fr) minmax(0, 1fr) minmax(0, 1fr) 4rem;
      }
      .artifact-policy {
        margin-top: var(--sl-spacing-medium);
        font-size: var(--console-text-body);
        line-height: 1.5;
      }
      .artifact-policy summary,
      .artifact-policy a {
        cursor: pointer;
        color: var(--console-link-color);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .artifact-policy summary,
        .artifact-policy a {
          min-height: 44px;
          line-height: 44px;
        }
      }
      .empty p {
        color: var(--console-help-color);
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    const params = new URLSearchParams(location.search);
    this.accessLost = false;
    this.directoryDenied = false;
    window.addEventListener(LOCATION_CHANGED, this.followLink);
    const activation = ++this.activation;
    this.pending = location.pathname.endsWith('/invitations');
    this.query = {
      q: params.get('q') ?? '',
      state: params.get('state') ?? (this.pending ? 'pending' : ''),
      role: params.get('role') ?? '',
      team_id: params.get('team_id') ?? '',
      tool_set_id: params.get('tool_set_id') ?? '',
      descending: params.get('descending') === 'true' ? 'true' : '',
    };
    const invite = params.get('dialog') === 'invite';
    const create = params.get('dialog') === 'create';
    const several = params.get('dialog') === 'invite-several';
    void consoleSessionReady().then((session) => {
      if (!this.isConnected || activation !== this.activation) return;
      this.session = session;
      if (session?.enabled)
        document.title = pageTitle(
          this.pending ? 'Pending invitations' : 'People'
        );
      this.inviting = invite && this.canInvite;
      this.inviteDenied =
        (invite || several) && !!session?.enabled && !this.canInvite;
      this.invitingSeveral = several && this.allowed && this.canInvite;
      if (this.allowed) {
        const manage = hasPermission(session?.permissions, 'manage_users');
        void getFeatures()
          .then(({ features }) => {
            if (!this.isConnected || this.session !== session || !this.allowed)
              return;
            this.mailMissing = features?.email_delivery === false;
            this.artifactGuide =
              manage &&
              features?.rbac === true &&
              features.user_management === true;
          })
          .catch(() => {});
      }
      this.creating =
        create &&
        this.allowed &&
        hasPermission(session?.permissions ?? null, 'manage_users');
      if (session)
        this.cleanup.push(
          session.cache.onDispose(() => {
            clearTimeout(this.searchTimer);
            this.filtersOpen = false;
            this.artifactGuide = false;
            this.clearInvite();
            this.invitingSeveral = false;
            this.roleFor = null;
            this.creating = false;
            this.returnFocus = undefined;
            this.requestUpdate();
          })
        );
      // Direct entries must verify the live membership before a directory read.
      if (!this.inviting && !this.invitingSeveral) this.start();
      if (params.get('invite') === 'resume' && session?.enabled) {
        void this.resumeInvitation(activation);
      }
    });
  }

  disconnectedCallback(): void {
    ++this.activation;
    window.removeEventListener(LOCATION_CHANGED, this.followLink);
    this.clearInvite();
    for (const release of this.cleanup.splice(0)) release();
    this.pager?.disconnect();
    this.pager = undefined;
    clearTimeout(this.searchTimer);
    super.disconnectedCallback();
  }

  private get allowed(): boolean {
    return Boolean(
      !this.accessLost &&
      this.session?.enabled &&
      !this.session.cache.disposed &&
      hasPermission(this.session.permissions, 'view_users')
    );
  }

  private start(): void {
    this.pager?.disconnect();
    if (!this.allowed || !this.session) return;
    const cache: ConsoleReadCache = this.session.cache;
    this.pager = new ConsolePager(
      cache,
      peopleKey(this.query),
      peopleSource(this.query, () => {
        this.directoryDenied = true;
      }),
      () => this.tick++
    );
    void this.pager.refresh();
    void this.updateComplete.then(() => {
      const skeleton = this.renderRoot.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      );
      if (skeleton) this.cleanup.push(enterConsolePage(skeleton));
    });
  }

  private setQuery(next: Partial<PeopleQuery>): void {
    if (!this.allowed) return;
    this.query = { ...this.query, ...next };
    const url = new URL(location.href);
    for (const [key, value] of Object.entries(this.query)) {
      if (value || (key === 'state' && this.pending))
        url.searchParams.set(key, value || '');
      else url.searchParams.delete(key);
    }
    history.replaceState(history.state, '', url);
    this.start();
  }

  /** invite_users alone may invite; it never lists or reads members. */
  private get canInvite(): boolean {
    return !this.accessLost && invitationAllowed(this.session);
  }

  private inviteVerified(): void {
    // The Invitations URL also serves as a fresh entry after list refusal.
    // Keep that editor independent of the directory until it closes.
    if (!this.pending && !this.pager) this.start();
  }

  private async resumeDirectory(): Promise<void> {
    if (!this.allowed || this.pager) return;
    const activation = this.activation;
    const profile = await verifyInviter(this.session).catch(() => null);
    if (
      activation !== this.activation ||
      this.inviting ||
      this.invitingSeveral ||
      this.pager
    )
      return;
    if (profile && this.renewal.current && this.allowed) this.start();
    else this.accessLost = true;
  }

  async openConsoleForm({ id, email, signal }: FormRequest): Promise<void> {
    const session = await consoleSessionReady();
    if (
      signal.aborted ||
      id !== 'person.invite' ||
      !this.isConnected ||
      !this.canInvite ||
      session !== this.session
    )
      return;
    this.clearInvite();
    this.launch = signal;
    signal.addEventListener('abort', this.clearInvite, { once: true });
    this.initialEmail = email ?? '';
    this.openInvite();
    await focusFormTitle(this, signal, 'invite-person');
  }

  private async resumeInvitation(activation: number): Promise<void> {
    await this.updateComplete;
    const page = this.pending ? 'invitations' : 'users';
    const current = (): boolean =>
      activation === this.activation &&
      this.renewal.current &&
      !!this.session &&
      !this.session.cache.disposed &&
      activeInviteHost(this) &&
      !this.inviting &&
      !this.invitingSeveral &&
      !this.launch &&
      !this.creating;
    if (!current()) return;
    if (!this.canInvite || (!this.pending && !this.allowed)) {
      discardInviteDraft(page);
      return;
    }
    const draft = await takeInviteDraft(page, current, true).catch(() => null);
    if (!current() || !this.canInvite || !draft?.person) return;
    const several = draft.person.remaining !== undefined;
    if (several && !this.allowed) return;
    this.resumed = { ...draft, person: draft.person };
    this.invitingSeveral = several;
    this.inviting = !several;
  }

  private clearInvite = (): void => {
    this.resumed = undefined;
    this.launch?.removeEventListener('abort', this.clearInvite);
    this.launch = undefined;
    this.initialEmail = undefined;
    this.inviting = false;
  };

  /** The menu link can lead to the page that is already shown. */
  private readonly followLink = (): void => {
    const people = location.pathname.replace(/\/invitations\/?$/, '');
    if (
      people === '/console/people' &&
      new URLSearchParams(location.search).get('dialog') === 'invite'
    )
      this.openInvite();
  };

  private openInvite(): void {
    if (!this.canInvite) return;
    this.inviting = true;
    const url = new URL(location.href);
    url.searchParams.set('dialog', 'invite');
    history.replaceState(history.state, '', url);
  }

  private closeInvite(): void {
    this.clearInvite();
    void this.resumeDirectory();
    const url = new URL(location.href);
    url.searchParams.delete('dialog');
    history.replaceState(history.state, '', url);
    this.renderRoot
      .querySelector('console-route-skeleton')
      ?.shadowRoot?.querySelector<HTMLElement>('.primary')
      ?.focus();
  }

  /** Copy the join link of a pending invitation on a server without email. */
  private async copyLink(row: PersonRow): Promise<void> {
    try {
      const { url, copied } = await copyInvitationLink(row.personId);
      if (copied)
        showToast(
          `Invitation link copied. Send it only to ${row.email}.`,
          'success'
        );
      else
        await confirmDialog({
          title: 'Invitation link',
          message: url,
          detail: `Copy the link and send it only to ${row.email}.`,
          confirmLabel: 'Done',
        });
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'Could not get the link.',
        'warning'
      );
      this.invalidate();
    }
  }

  private setDialog(name: 'create' | 'invite-several' | null): void {
    if (!name) void this.resumeDirectory();
    this.resumed = undefined;
    this.creating = name === 'create';
    this.directDraft = null;
    this.invitingSeveral =
      name === 'invite-several' && this.allowed && this.canInvite;
    const url = new URL(location.href);
    if (name) url.searchParams.set('dialog', name);
    else url.searchParams.delete('dialog');
    history.replaceState(history.state, '', url);
    if (!name && this.allowed)
      this.renderRoot
        .querySelector('console-route-skeleton')
        ?.shadowRoot?.querySelector<HTMLElement>('.more summary')
        ?.focus({ preventScroll: true });
  }

  private openRole(row: PersonRow, event: Event): void {
    this.returnFocus = event.currentTarget as HTMLElement;
    this.roleFor = { kind: 'user', id: row.personId, name: row.name };
  }

  private closeRole(): void {
    this.roleFor = null;
    const target = this.returnFocus;
    this.returnFocus = undefined;
    if (target?.isConnected) target.focus();
  }

  private invalidate(): void {
    this.session?.cache.invalidate('people', 'people.count');
    void this.pager?.refresh();
  }

  private async invitationAction(
    row: PersonRow,
    action: 'resend' | 'cancel'
  ): Promise<void> {
    const session = this.session;
    const current = (): boolean =>
      session === this.session &&
      this.renewal.current &&
      activeInviteHost(this) &&
      this.allowed &&
      this.canInvite &&
      !!this.pager?.rows.some(
        (item) =>
          item.key === row.key &&
          item.personId === row.personId &&
          item.kind === 'invitation' &&
          item.state === 'pending'
      );
    if (!current()) return;
    if (action === 'cancel') {
      const ok = await confirmDialog({
        title: 'Cancel invitation',
        message: `Cancelling this invitation prevents ${row.email} from joining with this link.`,
        confirmLabel: 'Cancel invitation',
        cancelLabel: 'Keep invitation',
        variant: 'danger',
      });
      if (!ok || !current()) return;
    }
    if (!(await this.renewal.verified()) || !current()) return;
    const response = await fetchWithAuth(
      // Opt in to the 409 that names the member an accepted invitation made.
      `${REST_API_PREFIX}/invitations/${row.personId}${action === 'resend' ? '/resend' : ''}?conflict_detail=true`,
      {
        method: action === 'resend' ? 'POST' : 'DELETE',
        isCurrent: current,
        verifySession: this.renewal.verified,
      }
    ).catch(() => null);
    const body = await response?.json().catch(() => ({}));
    if (!(await this.renewal.verified()) || !current()) return;
    const detail = body?.detail;
    const accepted =
      response?.status === 409 && typeof detail === 'object'
        ? detail?.accepted_user_id
        : undefined;
    if (accepted) {
      showToast(`${row.email} has already joined.`, 'primary', {
        label: 'Open person',
        onClick: () => {
          if (
            session === this.session &&
            activeInviteHost(this) &&
            this.allowed
          )
            Router.go(`/console/people/${encodeURIComponent(accepted)}`);
        },
      });
    } else if (
      response?.status === 409 &&
      detail?.code === 'invitation_not_pending'
    ) {
      showToast(
        detail.message ?? 'This invitation is no longer pending.',
        'warning'
      );
    } else if (!response?.ok) {
      showToast(
        typeof detail === 'string'
          ? detail
          : (detail?.message ?? 'Could not update the invitation.'),
        'warning',
        {
          label: 'Retry',
          onClick: () => {
            if (current()) void this.invitationAction(row, action);
          },
        }
      );
    } else if (action === 'resend') {
      showToast(
        body?.email_sent === false
          ? `Delivery to ${row.email} failed: ${body.email_error ?? 'unknown error'}.`
          : `Invitation sent again to ${row.email}.`,
        body?.email_sent === false ? 'warning' : 'success'
      );
    } else {
      showToast(`Invitation for ${row.email} cancelled.`, 'success');
    }
    this.invalidate();
  }

  private warm(row: PersonRow): (() => void) | undefined {
    if (row.kind !== 'member' || !this.session) return undefined;
    return warmOnIntent({
      cache: this.session.cache,
      allowed: () =>
        this.allowed &&
        hasPermission(this.session?.permissions, 'manage_account'),
      load: consoleRouteLoaders['user-detail-view'],
      query: { resource: 'person-access', filters: { id: row.personId } },
      summary: async (signal) => {
        const response = await fetchWithAuth(
          `${REST_API_PREFIX}/person-access/${row.personId}`,
          { signal, passive: true }
        );
        if (!response.ok) throw new ApiError('', response.status);
        return response.json();
      },
    });
  }

  /** Row actions; destructive last. Only outstanding invitations resend or cancel. */
  private actions(row: PersonRow): unknown {
    const invite = hasPermission(
      this.session?.permissions ?? null,
      'invite_users'
    );
    if (row.kind === 'member') {
      const permissions = this.session?.permissions ?? null;
      const account = hasPermission(permissions, 'manage_account');
      const manage = account && hasPermission(permissions, 'manage_users');
      const person = `/console/people/${encodeURIComponent(row.personId)}`;
      return html`<a href=${person}>Open person</a>
        ${row.state === 'active' && account ? html`<a href=${`${person}?preview=1`}>Change access</a>` : nothing}
        ${
          row.rolesEnabled && hasPermission(permissions, 'assign_roles')
            ? html`<button
                type="button"
                @click=${(e: Event) => this.openRole(row, e)}
              >
                Assign role
              </button>`
            : nothing
        }
        ${
          manage && row.state === 'active'
            ? html`<a href=${`${person}?action=signout`}>Sign out everywhere</a>
                <a class="destructive" href=${`${person}?action=deactivate`}
                  >Deactivate membership</a
                >`
            : manage && row.state === 'inactive'
              ? html`<a href=${`${person}?action=reactivate`}
                  >Reactivate membership</a
                >`
              : nothing
        }`;
    }
    if (row.state === 'pending' && invite)
      return html`${
          this.mailMissing
            ? html`<button type="button" @click=${() => this.copyLink(row)}>
                Copy invitation link
              </button>`
            : html`<button
                type="button"
                @click=${() => this.invitationAction(row, 'resend')}
              >
                Resend
              </button>`
        }
        <button
          type="button"
          class="destructive"
          @click=${() => this.invitationAction(row, 'cancel')}
        >
          Cancel invitation
        </button>`;
    if (row.state === 'expired' && invite)
      return html`<button type="button" @click=${this.openInvite}>
        Invite again
      </button>`;
    if (row.acceptedUserId)
      return html`<a href=${`/console/people/${row.acceptedUserId}`}
        >Open person</a
      >`;
    return nothing;
  }

  private present(row: PersonRow): ConsoleRow {
    const [label, variant] = STATE_LABEL[row.state] ?? [row.state, 'neutral'];
    const source = row.signIn && sourceLabel(row.signIn);
    const last = row.signIn && loginTime(row.signIn.last_login);
    const verified = row.signIn?.email_verified;
    const verification =
      verified === false
        ? html`<sl-badge
            class="chip"
            pill
            variant="warning"
            title="This email address has not been confirmed"
            >Unverified</sl-badge
          >`
        : nothing;
    return {
      id: row.id,
      name: row.name,
      href:
        row.kind === 'member'
          ? `/console/people/${row.personId}`
          : row.acceptedUserId
            ? `/console/people/${row.acceptedUserId}`
            : row.state === 'pending'
              ? '/console/people/invitations'
              : row.state === 'expired'
                ? '/console/people?state=expired'
                : '/console/people?state=history',
      warm: this.warm(row),
      compactSummary: row.signIn
        ? html` · ${source} · Last login ${last} ${verification}`
        : row.kind === 'invitation' && (row.sentAt || row.when)
          ? html` · ${invitationDates(row)}`
          : nothing,
      facts: [
        html`<sl-badge class="chip" pill variant=${variant}
          >${label}</sl-badge
        >`,
        row.approver === undefined
          ? row.role
          : html` ${row.role}
              ${row.inherited ? html`<div>Inherited · ${row.inherited}</div>` : nothing}
              ${!row.rolesEnabled ? html`<small>Full admin access · Role controls off</small>` : nothing}
              <div>Approval duty · ${row.approver ? 'Approver' : 'None'}</div>`,
        row.signIn
          ? html`${source} ${verification}`
          : row.kind === 'invitation'
            ? invitationDates(row)
            : '—',
        last ?? '—',
        row.toolSet,
        row.team,
      ],
      actions: html`${row.invitedBy ? html`<div><a href=${'/console/people/' + row.invitedBy}>${row.inviterName ? 'Invited by ' + row.inviterName : 'View inviter'}</a></div>` : nothing}${row.kind === 'member' && row.email ? html`<div>Email · ${row.email}${verified === true ? ' · Verified' : nothing}</div>` : nothing}${this.actions(row)}`,
    };
  }

  private renderFilters() {
    return html`<div slot="filters" class="filters">
      ${peopleSearch('Search people', this.query.q, (q) => {
        clearTimeout(this.searchTimer);
        this.searchTimer = window.setTimeout(() => this.setQuery({ q }), 250);
      })}
      ${peopleFilters(
        this.filtersOpen,
        () => (this.filtersOpen = !this.filtersOpen),
        html`
          ${peopleSelect('State', this.query.state, STATE_FILTERS, (state) => this.setQuery({ state }))}
          ${peopleSelect(
            'Sort people',
            this.query.descending ?? '',
            [
              ['', 'Name A–Z'],
              ['true', 'Name Z–A'],
            ],
            (descending) => this.setQuery({ descending })
          )}
        `
      )}
      ${pinControl(this.pending ? 'invitations' : 'people', { ...this.query, q: undefined, state: this.query.state || (this.pending ? 'all' : '') })}
      ${
        this.pending ||
        this.query.team_id ||
        this.query.tool_set_id ||
        this.query.descending ||
        this.query.q ||
        this.query.state ||
        this.query.role
          ? html`<a href="/console/people">Clear filters</a>`
          : nothing
      }
    </div>`;
  }

  render() {
    if (this.session && !this.session.enabled) return nothing;
    void this.tick;
    const permissions = this.session?.permissions ?? null;
    const shape = peopleShape(this.session ? permissions : [], this.pending);
    if (!this.canInvite) {
      shape.action = undefined;
      shape.more = shape.more?.filter(
        (link) => !link.href.includes('dialog=invite')
      );
    }
    if (this.session && !this.allowed && this.canInvite)
      return html`<console-route-skeleton
          directory
          .shape=${{
            ...shape,
            heading: 'People',
            state: 'Invite someone to work under the account’s rules.',
            tabs: undefined,
            current: undefined,
            more: undefined,
            filters: undefined,
            columns: undefined,
          }}
          .busy=${false}
          @click=${(e: Event) => {
            const target = e.composedPath()[0] as HTMLElement;
            if (
              target.classList?.contains('primary') &&
              target.closest('header')
            ) {
              e.preventDefault();
              this.openInvite();
            }
          }}
        >
          <p>
            Seeing who is already a member or invited needs permission to view
            people.
          </p>
        </console-route-skeleton>
        <invite-person
          .resumed=${this.resumed}
          .initialEmail=${this.initialEmail}
          ?open=${this.inviting && this.canInvite}
          @invite-person-closed=${this.closeInvite}
        ></invite-person>`;
    if (this.accessLost || (this.session && !this.allowed))
      return html`<console-route-skeleton
        directory
        .shape=${{ ...shape, state: 'Access unavailable', tabs: undefined, action: undefined, more: undefined, filters: undefined, columns: undefined }}
        .busy=${false}
      >
        ${
          this.directoryDenied
            ? html`<p>Could not verify access to People.</p>
                ${
                  hasPermission(permissions, 'invite_users')
                    ? html`<sl-button
                        @click=${() =>
                          location.assign(
                            '/console/people/invitations?dialog=invite'
                          )}
                        >Check invitation access</sl-button
                      >`
                    : nothing
                }`
            : html`<p>
                You cannot invite a person here. An account admin can review
                your access.
              </p>`
        }
      </console-route-skeleton>`;
    const pager = this.pager;
    const ready = pager?.ready ?? false;
    const filtered = Boolean(
      this.query.q ||
      this.query.team_id ||
      this.query.tool_set_id ||
      this.query.role ||
      (this.query.state && !this.pending)
    );
    const empty = ready && !pager!.rows.length;
    const failed = pager?.pageFailed || pager?.countFailed;
    const age = pager?.staleSince;
    return html`<console-route-skeleton
        directory
        .shape=${shape}
        .busy=${!ready && !pager?.pageFailed}
        .empty=${empty && !filtered}
        .count=${pager?.count}
        @click=${(e: Event) => {
          const target = e.composedPath()[0] as HTMLElement;
          if (
            target.classList?.contains('primary') &&
            target.closest('header')
          ) {
            e.preventDefault();
            this.openInvite();
            return;
          }
          if (
            target instanceof HTMLAnchorElement &&
            new URL(target.href).searchParams.get('dialog') === 'create' &&
            hasPermission(permissions, 'manage_users')
          ) {
            e.preventDefault();
            target.closest('details')?.removeAttribute('open');
            this.setDialog('create');
            return;
          }
          if (
            target instanceof HTMLAnchorElement &&
            new URL(target.href).searchParams.get('dialog') ===
              'invite-several' &&
            this.canInvite
          ) {
            e.preventDefault();
            target.closest('details')?.removeAttribute('open');
            this.setDialog('invite-several');
          }
        }}
      >
        ${this.renderFilters()}
        ${
          this.inviteDenied
            ? html`<p slot="notice" role="status" data-invite-denied>
                Inviting people needs permission. Ask an account admin to invite
                them, or to review your access.
              </p>`
            : nothing
        }
        ${
          failed || this.message
            ? html`<div slot="notice" role="alert">
                ${this.message || (pager?.pageFailed ? 'Could not load people.' : 'Could not load the count.')}
                ${age ? `Showing results saved ${formatRelativeTime(new Date(age).toISOString())}.` : nothing}
                <sl-button size="small" @click=${() => pager?.retry()}
                  >Retry</sl-button
                >
              </div>`
            : nothing
        }
        ${
          empty
            ? html`<div class="empty">
                <p>
                  ${
                    filtered
                      ? 'No one matches these filters.'
                      : !this.canInvite
                        ? this.pending
                          ? 'No pending invitations.'
                          : 'No members yet.'
                        : this.pending
                          ? 'Invite someone to see whether they have joined.'
                          : 'Invite someone to work under the account’s rules.'
                  }
                </p>
                ${filtered ? html`<a href="/console/people">Clear filters</a>` : nothing}
              </div>`
            : ready
              ? html`<console-windowed-list
                  label="People"
                  .columns=${shape.columns}
                  .count=${pager!.count}
                  .rows=${pager!.rows}
                  .present=${(row: PersonRow) => this.present(row)}
                  .more=${pager!.hasMore}
                  .fetching=${pager!.loading}
                  @load-more=${() => pager!.loadMore()}
                ></console-windowed-list>`
              : nothing
        }
        ${
          this.artifactGuide && hasPermission(permissions, 'manage_users')
            ? html` <details class="artifact-policy">
                ${artifactLimits()}
              </details>`
            : nothing
        }
      </console-route-skeleton>
      <invite-person
        @invite-access-verified=${this.inviteVerified}
        .resumed=${this.inviting ? this.resumed : undefined}
        .initialEmail=${this.initialEmail}
        ?open=${this.inviting && this.canInvite}
        @invite-person-sent=${() => this.invalidate()}
        @invite-person-closed=${this.closeInvite}
        @invite-create-direct=${(e: Event) => {
          e.preventDefault();
          this.closeInvite();
          this.setDialog('create');
          this.directDraft = (e as CustomEvent<DirectDraft | null>).detail;
        }}
      ></invite-person>
      <invite-several
        @invite-access-verified=${this.inviteVerified}
        .resumed=${this.invitingSeveral ? this.resumed : undefined}
        ?open=${this.invitingSeveral && this.allowed && this.canInvite}
        @invite-person-sent=${() => this.invalidate()}
        @invite-several-closed=${() => this.setDialog(null)}
      ></invite-several>
      ${
        this.roleFor
          ? html`<role-assign-dialog
              .subject=${this.roleFor}
              @role-assign-saved=${() => this.invalidate()}
              @role-assign-close=${this.closeRole}
            ></role-assign-dialog>`
          : nothing
      }
      ${
        this.creating
          ? html`<member-create-dialog
              .draft=${this.directDraft}
              @member-created=${(e: CustomEvent<string>) => {
                this.setDialog(null);
                this.invalidate();
                Router.go(`/console/people/${encodeURIComponent(e.detail)}`);
              }}
              @member-create-close=${() => this.setDialog(null)}
            ></member-create-dialog>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'members-view': MembersView;
  }
}
