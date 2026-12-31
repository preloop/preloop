import { updateUser } from '../api';
import type { User } from '../types';
import { chosenUsername, memberName } from '../utils/member-name';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import { currentConsoleSession, consoleSessionReady } from '../console-session';
import { ConsolePager } from '../console-paging';
import { enterConsolePage } from '../console-transition';
import { hasPermission } from '../permissions';
import { pageTitle } from '../utils/page-title';
import {
  formatLocalDateTime,
  formatRelativeTime,
  parseUTCDate,
} from '../utils/date';
import { roleLabel } from '../utils/role-label';
import {
  accessChanged,
  accessRead,
  accessSource,
  type AccessPage,
} from '../services/people-access';
import { accessStyles, type AccessLaunch } from './access-request-dialog';
import './access-request-dialog';
import './what-this-allows';
import './member-asks';
import type { WhatThisAllows } from './what-this-allows';
import './role-assign-dialog';
import { confirmDialog } from './confirm-dialog';
import { type ConsoleRow } from './console-windowed-list';
import {
  type ConsoleRouteShape,
  type ConsoleRouteSkeleton,
} from './console-route-skeleton';
import './console-route-skeleton';

interface Person {
  id: string;
  name: string;
  self: boolean;
  can_manage: boolean;
  can_view_activity?: boolean;
  active: boolean;
  last_login: string | null;
  /** Present only for a viewer the server lets read this member. */
  email?: string | null;
  username?: string | null;
  member_since?: string | null;
  roles: string[];
  inherited: string[];
  /** Only supplied with role controls. Older summaries also omit it. */
  inherited_role_sources?: { name: string; team_ids?: string[] }[];
  approver: boolean;
  limits: { name: string; label: string }[];
  teams: { id: string; name: string }[];
  servers: { name: string; state: string }[];
}
interface Call {
  id: string;
  /** Null for a signed-in app or personal key, which has no session. */
  runtime_session_id: string | null;
  tool_name: string;
  server_name: string;
  status: string;
  timestamp: string;
  connection?: string;
}

/** Stored outcomes of calls without a session, in the words of a case. */
const CALL_STATUS: Record<string, string> = {
  executed: 'Allowed',
  success: 'Allowed',
  denied: 'Refused',
  blocked: 'Refused',
  failure: 'Failed',
  error: 'Failed',
  pending_approval: 'Waiting for approval',
  declined: 'Refused',
  expired: 'Expired',
  cancelled: 'Cancelled',
  upstream_error: 'Failed',
};

@customElement('person-access')
export class PersonAccess extends LitElement {
  static styles = [
    ...accessStyles,
    css`
      .facts {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr));
        gap: var(--sl-spacing-medium);
        margin: var(--sl-spacing-medium) 0;
      }
      .facts > div,
      .first {
        padding: var(--sl-spacing-medium);
        background: var(--console-surface);
        border-radius: var(--console-card-radius);
      }
      .facts h3 {
        margin-top: 0;
      }
      .links {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-medium);
        margin: var(--sl-spacing-small) 0 var(--sl-spacing-medium);
      }
      .links a {
        text-decoration: none;
      }
      @media (max-width: 767px) {
        .links {
          gap: 0 var(--sl-spacing-medium);
        }
      }
    `,
  ];
  @property() memberId = '';
  @state() private person?: Person;
  @state() private coworker?: Pick<
    User,
    'display_name' | 'email' | 'is_active'
  >;

  /** Only self and account managers may read the access summary. */
  private get directoryOnly(): boolean {
    return (
      !!this.session &&
      this.session.cache.scope.effectivePerson !== this.memberId &&
      !hasPermission(this.session.permissions, 'manage_account')
    );
  }
  @state() private error = '';
  @state() private denied = false;
  @state() private first?: Call;
  @state() private tick = 0;
  @state() private launch: AccessLaunch | null = null;
  @state() private tab = 'Access';
  @state() private notice = '';
  @state() private roleOpen = false;
  private session = currentConsoleSession();
  private pager?: ConsolePager<Call>;
  private controller = new AbortController();
  private cleanup: (() => void)[] = [];
  private get path(): string {
    return '/person-access/' + encodeURIComponent(this.memberId);
  }
  connectedCallback(): void {
    super.connectedCallback();
    void consoleSessionReady().then((session) => {
      if (!this.isConnected) return;
      this.session = session;
      this.init();
    });
  }
  private init(): void {
    if (!this.session?.enabled || !this.memberId) return;
    this.cleanup.push(
      this.session.cache.onDispose(() => {
        this.coworker = undefined;
        this.person = this.first = undefined;
        this.denied = true;
        this.launch = null;
        this.controller.abort();
      })
    );
    this.route();
    this.load();
    void this.updateComplete.then(() => {
      const shell = this.renderRoot.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      );
      if (shell && this.isConnected) this.cleanup.push(enterConsolePage(shell));
    });
  }
  route(): void {
    const params = new URLSearchParams(location.search);
    this.tab =
      params.get('tab') === 'devices'
        ? 'Devices'
        : params.get('tab') === 'activity'
          ? 'Activity'
          : 'Access';
    if (
      this.person?.can_manage &&
      this.person.active &&
      (params.get('preview') === '1' ||
        ['give', 'revoke'].includes(params.get('action') || ''))
    )
      this.launch = {
        subject: this.memberId,
        revoke: params.get('action') === 'revoke',
      };
    if (
      this.person?.can_view_activity !== false &&
      this.person &&
      this.tab !== 'Access'
    )
      this.requestRelated();
    // Links from the People list land here with the action to run.
    const action = params.get('action') || '';
    if (!this.person || !action) return;
    if (action === 'role') {
      this.roleOpen = this.canAssign;
    } else if (['signout', 'deactivate', 'reactivate'].includes(action)) {
      const url = new URL(location.href);
      url.searchParams.delete('action');
      history.replaceState(history.state, '', url);
      void this.manage(action);
    }
  }
  private get canAssign(): boolean {
    return Boolean(
      this.person && hasPermission(this.session?.permissions, 'assign_roles')
    );
  }
  private closeRole(): void {
    this.roleOpen = false;
    const url = new URL(location.href);
    url.searchParams.delete('action');
    history.replaceState(history.state, '', url);
    this.renderRoot
      .querySelector('console-route-skeleton')
      ?.shadowRoot?.querySelector<HTMLElement>('.more summary')
      ?.focus();
  }
  private requestRelated(): void {
    this.dispatchEvent(
      new CustomEvent('related-request', { detail: this.tab })
    );
  }
  disconnectedCallback(): void {
    this.cleanup.splice(0).forEach((f) => f());
    this.pager?.disconnect();
    this.controller.abort();
    super.disconnectedCallback();
  }
  /** `changed` also re-reads the example calls the change may affect. */
  private load(changed = false): void {
    if (!this.session?.enabled || this.session.cache.disposed) return;
    this.controller.abort();
    const signal = (this.controller = new AbortController()).signal;
    this.error = '';
    const cache = this.session.cache;
    if (this.directoryOnly) {
      if (!hasPermission(this.session.permissions, 'view_users')) {
        this.denied = true;
        return;
      }
      void accessRead<User>(
        '/users/' + encodeURIComponent(this.memberId),
        signal
      )
        .then((user) => {
          if (signal.aborted) return;
          if (
            user.id !== this.memberId ||
            user.account_id !== cache.scope.account
          ) {
            this.denied = true;
            return;
          }
          const name = memberName(user) || 'Member';
          this.coworker = {
            display_name: name,
            email: user.email,
            is_active: user.is_active,
          };
          document.title = pageTitle(name);
        })
        .catch(() => {
          if (!signal.aborted) this.denied = true;
        });
      return;
    }
    const query = { resource: 'person-access', filters: { id: this.memberId } };
    const result = cache.read<Person>(
      query,
      (s) => accessRead(this.path, s),
      signal
    );
    this.person = result.hit?.value;
    void result.refresh
      .then((person) => {
        if (!signal.aborted) {
          this.person = person;
          document.title = pageTitle(person.name);
          this.route();
          if (changed)
            void this.renderRoot
              .querySelector<WhatThisAllows>('what-this-allows')
              ?.refresh();
        }
      })
      .catch((e) => {
        if (signal.aborted) return;
        if (e.status === 401 || e.status === 403 || e.status === 404) {
          this.person = this.first = undefined;
          this.denied = true;
          this.launch = null;
          this.pager?.disconnect();
          return;
        }
        this.error =
          'Could not load this member’s access.' +
          (result.hit
            ? ' Showing results saved ' +
              formatRelativeTime(new Date(result.hit.savedAt).toISOString()) +
              '.'
            : '');
      });
    const activity = this.path + '/activity';
    const recentQuery = { ...query, resource: 'person-activity' };
    this.first = cache.peek<AccessPage<Call>>({ ...recentQuery, cursor: null })
      ?.value.first;
    const recent = accessSource<Call>(activity, (page, cursor) => {
      if (!signal.aborted && !this.denied && !cursor) this.first = page.first;
    });
    this.pager?.disconnect();
    this.pager = new ConsolePager(
      cache,
      recentQuery,
      recent,
      () => this.tick++
    );
    void this.pager.refresh();
  }
  private origin(call: Call): string {
    return call.runtime_session_id ? 'Member session' : 'Signed-in app';
  }
  private row(call: Call): ConsoleRow {
    return {
      id: call.id,
      name:
        [call.tool_name, call.server_name].filter(Boolean).join(' · ') ||
        'Tool call',
      href: call.runtime_session_id
        ? '/console/sessions?sessionId=' +
          encodeURIComponent(call.runtime_session_id)
        : hasPermission(this.session?.permissions, 'view_audit_logs')
          ? '/console/audit?entry=' + encodeURIComponent(call.id)
          : '/console/people/' + this.memberId + '?tab=activity',
      facts: [
        CALL_STATUS[call.status] || call.status || 'Recorded',
        html`<time title=${new Date(call.timestamp).toLocaleString()}
          >${formatRelativeTime(call.timestamp)}</time
        >`,
        call.connection || this.origin(call),
      ],
    };
  }
  private async manage(action: string): Promise<void> {
    if (
      !this.person ||
      this.person.self ||
      !hasPermission(this.session?.permissions, 'manage_users')
    )
      return;
    if (action === 'reactivate') return this.reactivate();
    if (!this.person.active) return;
    const remove = action === 'deactivate';
    const label = remove ? 'Deactivate' : 'Revoke sessions';
    const name = this.person.name;
    const signal = this.controller.signal;
    if (
      !(await confirmDialog({
        title: label + '?',
        message: remove
          ? name + ' will lose access to this account.'
          : name + ' will be signed out of this account on all devices.',
        detail: remove
          ? 'Past cases stay visible. Review machine credentials separately.'
          : 'Tool assignments and machine credentials will stay the same.',
        confirmLabel: label,
        variant: 'danger',
      })) ||
      signal.aborted
    )
      return;
    this.notice = remove ? 'Deactivating…' : 'Revoking sessions…';
    try {
      await accessRead(
        '/users/' +
          this.memberId +
          (remove ? '/deactivate' : '/sessions/revoke-all'),
        signal,
        'POST'
      );
      if (signal.aborted) return;
      this.notice = remove ? 'Membership deactivated.' : 'Sessions revoked.';
      accessChanged();
      this.load(true);
    } catch {
      if (!signal.aborted)
        this.notice =
          'Could not confirm the change. Check the current access again.';
    }
  }
  private async reactivate(): Promise<void> {
    const person = this.person;
    if (!person || person.active) return;
    const signal = this.controller.signal;
    if (
      !(await confirmDialog({
        title: 'Reactivate membership?',
        message: person.name + ' will be able to use this account again.',
        detail:
          'Their roles, teams and tool limits are the ones they had before.',
        confirmLabel: 'Reactivate',
      })) ||
      signal.aborted
    )
      return;
    this.notice = 'Reactivating…';
    try {
      await updateUser(
        this.memberId,
        { is_active: true },
        signal,
        person.email || person.name
      );
      if (signal.aborted) return;
      this.notice = 'Membership reactivated.';
      accessChanged();
      this.load(true);
    } catch (error) {
      if (!signal.aborted)
        this.notice =
          error instanceof Error
            ? error.message
            : 'Could not confirm the change. Check the current access again.';
    }
  }
  private handle(event: MouseEvent): void {
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    const a = event.composedPath()[0];
    if (!(a instanceof HTMLAnchorElement)) return;
    const url = new URL(a.href);
    if (
      url.pathname !== '/console/people/' + this.memberId ||
      url.searchParams.has('classic')
    )
      return;
    const action = url.searchParams.get('action');
    event.preventDefault();
    if (
      action === 'signout' ||
      action === 'deactivate' ||
      action === 'reactivate'
    ) {
      void this.manage(action);
      return;
    }
    if (action === 'role') {
      a.closest('details')?.removeAttribute('open');
      this.roleOpen = this.canAssign;
      return;
    }
    if (action === 'give' || action === 'revoke') {
      this.launch = { subject: this.memberId, revoke: action === 'revoke' };
      return;
    }
    history.replaceState(history.state, '', url);
    this.route();
  }
  private close(): void {
    this.launch = null;
    const url = new URL(location.href);
    url.searchParams.delete('preview');
    url.searchParams.delete('action');
    history.replaceState(history.state, '', url);
    this.renderRoot
      .querySelector('console-route-skeleton')
      ?.shadowRoot?.querySelector<HTMLElement>('.primary')
      ?.focus();
    this.load(true);
  }
  /** Email, @username and Member since, as the classic page showed them. */
  private identity(person: Person): unknown {
    const since = person.member_since;
    const parts = [
      person.email || null,
      chosenUsername(person.username) ? '@' + person.username : null,
      since
        ? html`Member since
            <time datetime=${since} title=${formatLocalDateTime(since)}
              >${parseUTCDate(since).toLocaleDateString(undefined, {
                dateStyle: 'medium',
              })}</time
            >`
        : null,
    ].filter(Boolean);
    return parts.length
      ? html`<p class="identity">
          ${parts.map((part, i) => html`${i ? ' · ' : ''}${part}`)}
        </p>`
      : nothing;
  }
  private roles(person: Person): unknown {
    const sources = person.inherited_role_sources;
    const teams = new Map(person.teams.map((team) => [team.id, team.name]));
    const inherited =
      sources?.length === person.inherited.length
        ? sources
        : person.inherited.map((name) => ({ name, team_ids: [] }));
    return html`
      ${
        person.roles.length
          ? person.roles.map(
              (role) =>
                html`<p class="line">
                  ${roleLabel(role)}
                  ${sources ? html`<span class="meta">Direct</span>` : nothing}
                </p>`
            )
          : html`<p>No direct role</p>`
      }
      ${inherited.map((role) => {
        const names = (role.team_ids ?? [])
          .map((id) => teams.get(id))
          .filter(Boolean);
        return html`<p class="line">
          ${roleLabel(role.name)}
          ${
            names.length
              ? names.map(
                  (name) => html`<span class="meta">From team ${name}</span>`
                )
              : html`<span class="meta">Inherited</span>`
          }
        </p>`;
      })}
    `;
  }
  private details(person: Person): unknown {
    return html`${person.can_manage ? html`<what-this-allows reserve .subject=${{ kind: 'member', id: person.id }} .subjectName=${person.name}></what-this-allows>` : nothing}
      <div class="facts">
        <div>
          <h3>Roles and teams</h3>
          ${this.roles(person)}
          <div>
            Approval duty ·
            ${person.approver ? 'Approver' : person.approver === false ? 'None' : 'Unknown'}
            ${person.approver && hasPermission(this.session?.permissions, 'view_approvals') ? html`<a href="/console/inbox/approval-routes">Approval routes</a>` : nothing}
          </div>
          <div class="line">
            ${person.teams.map((team) => html`<a href=${'/console/people/teams?team=' + team.id}>${team.name}</a>`)}
          </div>
        </div>
        <div>
          <h3>Tool limits</h3>
          ${person.limits.length ? person.limits.map((item) => html`<p>${item.name} · ${item.label}</p>`) : html`<p>No member or team limit.</p>`}
          <small
            >Every limit must allow a call. Shared rules still apply.</small
          >
        </div>
        <div>
          <h3>Provider sign-ins</h3>
          ${person.servers.length ? person.servers.map((server) => html`<p>${server.name} · ${({ connected: 'Own sign-in', shared: 'Server settings', disconnected: 'Sign-in needed' } as Record<string, string>)[server.state] || 'Cannot tell yet'}</p>`) : 'No visible servers.'}
        </div>
      </div>
      <member-asks
        .memberId=${person.id}
        @routing-changed=${() => this.load(true)}
      ></member-asks>`;
  }
  render(): unknown {
    void this.tick;
    if (this.directoryOnly) {
      const member = this.coworker;
      const shape: ConsoleRouteShape = {
        heading: member?.display_name || 'Member',
        crumbs: [{ label: 'People', href: '/console/people' }],
        state: member
          ? member.is_active
            ? 'Active'
            : 'Inactive'
          : 'Member directory',
      };
      return html`<console-route-skeleton
        .shape=${shape}
        .busy=${!member && !this.denied}
      >
        ${this.denied ? html`<p role="alert">Member unavailable.</p>` : nothing}
        ${member?.email && member.email !== member.display_name ? html`<p>Email · ${member.email}</p>` : nothing}
      </console-route-skeleton>`;
    }
    const p = this.person;
    const pager = this.pager;
    const href = '/console/people/' + this.memberId;
    const modify = p?.can_manage && p.active;
    const manage =
      p &&
      !p.self &&
      p.active &&
      hasPermission(this.session?.permissions, 'manage_users');
    // Known before the person is, so the actions line does not arrive late.
    const related = [
      { label: 'Teams', href: '/console/people/teams' },
      { label: 'Roles', href: '/console/people/roles' },
      { label: 'Agent connections', href: '/console/agents/connections' },
      { label: 'All rules', href: '/console/rules' },
    ];
    const shape: ConsoleRouteShape = {
      heading: p?.name || 'Person',
      crumbs: [{ label: 'People', href: '/console/people' }],
      state: p
        ? [
            p.active ? 'Active' : 'Inactive',
            p.roles.map(roleLabel).join(', '),
            p.last_login
              ? 'Last sign-in ' + formatRelativeTime(p.last_login)
              : 'No sign-in yet',
          ]
            .filter(Boolean)
            .join(' · ')
        : 'See this member’s access and activity.',
      current: this.tab,
      tabs: ['Access', 'Activity', 'Devices'].map((label) => ({
        label,
        href: href + '?tab=' + label.toLowerCase(),
      })),
      action: modify
        ? { label: 'Change access', href: href + '?action=give' }
        : undefined,
      more: p
        ? [
            ...(hasPermission(this.session?.permissions, 'assign_roles')
              ? [{ label: 'Change role', href: href + '?action=role' }]
              : []),
            ...(modify
              ? [{ label: 'Revoke tool access', href: href + '?action=revoke' }]
              : []),
            ...(manage
              ? [
                  { label: 'Revoke sessions', href: href + '?action=signout' },
                  { label: 'Deactivate', href: href + '?action=deactivate' },
                ]
              : []),
            ...(p &&
            !p.self &&
            !p.active &&
            hasPermission(this.session?.permissions, 'manage_users')
              ? [
                  {
                    label: 'Reactivate membership',
                    href: href + '?action=reactivate',
                  },
                ]
              : []),
            ...related,
          ]
        : this.error || this.denied
          ? []
          : related,
      chain: [
        'Roles and teams',
        'Tool limits',
        'Provider sign-ins',
        'Recent cases',
      ],
    };
    return html`<console-route-skeleton
        .shape=${shape}
        .busy=${!this.error && !p && !this.denied}
        @click=${this.handle}
      >
        ${this.denied ? html`<p>You cannot view this member’s access. <a href="/console">Go Home</a></p>` : nothing}
        ${this.error ? html`<p role="alert">${this.error} <sl-button size="small" @click=${() => this.load()}>Retry</sl-button></p>` : nothing}
        ${this.notice ? html`<p role="status">${this.notice}</p>` : nothing}
        ${
          p
            ? html`${this.identity(p)}
                ${this.tab === 'Access' ? keyed(p.id, this.details(p)) : html`<slot></slot>`}
                <h2>Recent cases</h2>
                ${p.can_view_activity === false ? html`<p>You cannot view this member’s activity.</p>` : nothing}
                ${p.can_view_activity !== false && this.first ? html`<p class="first">First call · <a href=${this.row(this.first).href}>${this.row(this.first).name}</a> · ${this.first.connection || this.origin(this.first)} · ${formatRelativeTime(this.first.timestamp)}</p>` : nothing}
                ${pager?.pageFailed || pager?.countFailed ? html`<p role="alert">Could not load recent cases. <sl-button size="small" @click=${() => pager.retry()}>Retry</sl-button></p>` : nothing}
                ${
                  p.can_view_activity === false
                    ? nothing
                    : pager?.ready && !pager.rows.length
                      ? html`<p>
                          No calls recorded with this member’s sign-in, apps or
                          keys. Calls by an agent are on that agent’s page.
                        </p>`
                      : html`<console-windowed-list
                          label="Recent cases"
                          .columns=${['Call', 'Outcome', 'When', 'Connection'].map((label) => ({ label }))}
                          .rows=${pager?.rows || []}
                          .loading=${!pager?.ready}
                          .count=${pager?.count}
                          .present=${(call: Call) => this.row(call)}
                          .more=${pager?.hasMore}
                          .fetching=${pager?.loading}
                          @load-more=${() => pager?.loadMore()}
                        ></console-windowed-list>`
                }`
            : nothing
        }
      </console-route-skeleton>
      ${this.launch ? html`<access-request-dialog .launch=${this.launch} @access-close=${this.close}></access-request-dialog>` : nothing}
      ${
        this.roleOpen && p
          ? html`<role-assign-dialog
              .subject=${{ kind: 'user', id: p.id, name: p.name }}
              @role-assign-saved=${() => this.load(true)}
              @role-assign-close=${this.closeRole}
            ></role-assign-dialog>`
          : nothing
      }`;
  }
}
