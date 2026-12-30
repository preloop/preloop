import { peopleTabs } from './people-routes';
import {
  peopleControls,
  peopleSearch,
  peopleFilters,
  peopleSelect,
} from './people-controls';
import { LitElement, html, nothing } from 'lit';
import { pinControl } from '../../components/pin-view';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import { ApiError } from '../../api';
import { ConsolePager } from '../../console-paging';
import {
  currentConsoleSession,
  consoleSessionReady,
  type ConsoleSession,
} from '../../console-session';
import { enterConsolePage } from '../../console-transition';
import { warmOnIntent } from '../../console-intent';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import { hasPermission } from '../../permissions';
import { pageTitle } from '../../utils/page-title';
import { formatRelativeTime } from '../../utils/date';
import {
  accessRead,
  accessSource,
  type Assignment,
} from '../../services/people-access';
import {
  accessLaunch,
  accessStyles,
  type AccessLaunch,
} from '../../components/access-request-dialog';
import '../../components/access-request-dialog';
import '../../components/team-access-dialog';
import '../../components/role-assign-dialog';
import type { RoleSubject } from '../../components/role-assign-dialog';
import {
  type ConsoleRouteShape,
  type ConsoleRouteSkeleton,
} from '../../components/console-route-skeleton';
import '../../components/console-route-skeleton';
import type { ConsoleRow } from '../../components/console-windowed-list';

const labels = { teams: 'Team', users: 'Member', agents: 'Agent' };
@customElement('access-directory')
export class AccessDirectory extends LitElement {
  @property({ type: Boolean }) teams = false;
  @property({ type: Boolean }) hierarchy = false;
  @state() private grant: AccessLaunch | null = null;
  @state() private team?: { id: string; action: string };
  @state() private teamRoles: RoleSubject | null = null;
  @state() private manager = false;
  @state() private denied = false;
  @state() private tick = 0;
  @state() private filtersOpen = false;
  private session: ConsoleSession | null = null;
  private pager?: ConsolePager<Assignment>;
  private cleanup: (() => void)[] = [];
  private search = '';
  private source = '';
  private sort = 'name';
  private timer?: number;
  private trigger?: HTMLElement;
  static styles = [...accessStyles, peopleControls];
  connectedCallback(): void {
    super.connectedCallback();
    void consoleSessionReady().then(this.syncSession);
  }
  /** A permission refresh can replace the cache without replacing the view. */
  syncSession = (): void => {
    const session = currentConsoleSession();
    if (
      !this.isConnected ||
      !session?.enabled ||
      this.session?.cache === session.cache
    )
      return;
    this.session = session;
    this.denied = false;
    const params = new URLSearchParams(location.search);
    this.search = params.get('q') || '';
    this.source = params.get('source') || '';
    this.sort = params.get('sort') || 'name';
    document.title = pageTitle(this.teams ? 'Teams' : 'Access');
    this.cleanup.push(session.cache.onDispose(this.reset));
    this.route();
    this.start();
    void this.updateComplete.then(() => {
      const shell = this.renderRoot.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      );
      if (shell && this.session === session)
        this.cleanup.push(enterConsolePage(shell));
    });
  };
  route(): void {
    if (!this.session?.enabled || this.session.cache.disposed) return;
    const params = new URLSearchParams(location.search);
    const q = params.get('q') || '',
      source = params.get('source') || '',
      sort = params.get('sort') || 'name';
    if (q !== this.search || source !== this.source || sort !== this.sort) {
      this.search = q;
      this.source = source;
      this.sort = sort;
      this.start();
    }
    if (this.teams) {
      const id = params.get('team');
      this.team =
        params.get('dialog') === 'create'
          ? { id: '', action: 'create' }
          : id
            ? { id, action: 'inspect' }
            : undefined;
    } else this.grant = accessLaunch(location.search);
  }
  private reset = (): void => {
    clearTimeout(this.timer);
    this.pager?.disconnect();
    this.pager = undefined;
    this.cleanup.splice(0).forEach((f) => f());
    this.session = null;
    this.filtersOpen = false;
    this.trigger = undefined;
    this.teamRoles = null;
    this.grant = null;
    this.team = undefined;
    this.denied = true;
    this.manager = false;
  };
  disconnectedCallback(): void {
    this.reset();
    super.disconnectedCallback();
  }
  private can(permission: string): boolean {
    return (
      !!this.session?.enabled &&
      !this.session.cache.disposed &&
      hasPermission(this.session.permissions, permission)
    );
  }
  private start(): void {
    this.pager?.disconnect();
    if (!this.session?.enabled || this.session.cache.disposed) return;
    const resource = this.teams ? 'team-directory' : 'access-directory';
    const filters = {
      q: this.search,
      source: this.source,
      descending: this.sort === '-name' ? 'true' : 'false',
    };
    const path = '/' + resource + '?' + new URLSearchParams(filters);
    const source = accessSource<Assignment>(path, (page) => {
      this.manager = !!page.can_manage;
      this.denied = !this.teams && !this.manager;
    });
    this.pager = new ConsolePager(
      this.session.cache,
      { resource, filters, sort: this.sort },
      {
        count: source.count,
        page: async (cursor, limit, signal) => {
          try {
            const result = await source.page(cursor, limit, signal);
            return result;
          } catch (error) {
            if (
              !signal.aborted &&
              error instanceof ApiError &&
              [401, 403].includes(error.status)
            ) {
              this.manager = false;
              this.denied = true;
            }
            throw error;
          }
        },
      },
      () => this.tick++
    );
    void this.pager.refresh();
  }
  private filter(): void {
    clearTimeout(this.timer);
    if (!this.session || this.session.cache.disposed) return;
    const url = new URL(location.href);
    for (const [key, value] of Object.entries({
      q: this.search,
      source: this.source,
      sort: this.sort,
    })) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    history.replaceState(history.state, '', url);
    this.start();
  }
  private shape(): ConsoleRouteShape {
    const tabs = peopleTabs(this.session ? this.session.permissions : []);
    const heading = this.teams ? 'Teams' : 'Access';
    return {
      heading,
      tabs,
      filters: ['Search', 'All sources'],
      noun: this.teams ? 'teams' : 'assignments',
      state: this.teams
        ? 'People inherit roles and limits through their teams.'
        : 'Tool sets limit tools. Teams group people. Sub-accounts separate both.',
      action: this.teams
        ? this.can('create_teams')
          ? {
              label: 'Create team',
              href: '/console/people/teams?dialog=create',
            }
          : undefined
        : this.manager
          ? { label: 'Give access', href: '/console/people/access?give=' }
          : undefined,
      more: this.teams
        ? [
            ...tabs.filter((tab) => tab.label === 'Roles'),
            ...(this.manager && this.can('view_tools')
              ? [{ label: 'Tool sets', href: '/console/tools/tool-sets' }]
              : []),
          ]
        : [
            { label: 'Tool sets', href: '/console/tools/tool-sets' },
            { label: 'Access requests', href: '/console/inbox?kind=access' },
            ...(this.hierarchy
              ? [{ label: 'Sub-account grants', href: '#subaccounts' }]
              : []),
          ],
      columns: (this.teams
        ? ['Team', 'State', 'Members', 'Tool set', 'Roles']
        : ['Subject', 'Access', 'Source', 'Scope', 'Changed']
      ).map((label, index) => ({
        label,
        sort: index === 0 ? 'name' : undefined,
      })),
    };
  }
  private openTeamRoles(subject: RoleSubject, trigger?: HTMLElement): void {
    this.trigger = trigger ?? this.trigger;
    this.team = undefined;
    this.teamRoles = subject;
  }
  private closeTeamRoles(): void {
    this.teamRoles = null;
    this.close();
  }
  private openTeam(row: Assignment, action = 'inspect'): void {
    this.trigger = this.shadowRoot?.activeElement as HTMLElement;
    this.team = { id: row.subject_id, action };
  }
  private close(): void {
    this.team = undefined;
    this.grant = null;
    const url = new URL(location.href);
    for (const key of [
      'give',
      'request',
      'status',
      'ask',
      'kind',
      'set',
      'revoke',
      'dialog',
      'decline',
      'team',
    ])
      url.searchParams.delete(key);
    history.replaceState(history.state, '', url);
    const target =
      this.trigger ??
      this.renderRoot
        .querySelector('console-route-skeleton')
        ?.shadowRoot?.querySelector<HTMLElement>('.primary');
    target?.focus();
    this.trigger = undefined;
    void this.pager?.refresh(true);
  }
  private present(row: Assignment): ConsoleRow {
    const id = row.subject_id;
    const href =
      row.kind === 'teams'
        ? '/console/people/teams?team=' + id
        : row.kind === 'agents'
          ? '/console/agents/' + id
          : '/console/people/' + id;
    const grant = '/console/people/access?give=' + id + '&kind=' + row.kind;
    const choice = row.selection || 'No assigned set';
    const date = row.changed ? new Date(row.changed) : null;
    return {
      id: row.id,
      name: row.name,
      href,
      activate: this.teams ? () => this.openTeam(row) : undefined,
      warm:
        row.kind === 'users' && this.session
          ? warmOnIntent({
              cache: this.session.cache,
              allowed: () => this.can('view_users'),
              load: consoleRouteLoaders['user-detail-view'],
              query: { resource: 'person-access', filters: { id } },
              summary: (signal) => accessRead('/person-access/' + id, signal),
            })
          : undefined,
      facts: this.teams
        ? [
            html`<sl-badge class="chip" pill variant="neutral"
              >${row.members ? 'Active' : 'Empty'}</sl-badge
            >`,
            row.members + ' ' + (row.members === 1 ? 'member' : 'members'),
            choice,
            row.roles.join(', ') || '—',
          ]
        : [
            html`<sl-badge class="chip" pill variant="neutral"
              >${row.enabled === false ? 'Disabled' : labels[row.kind]}</sl-badge
            >`,
            choice + ' · ' + row.source,
            'This account',
            date
              ? html`<time
                  title=${date.toLocaleString()}
                  datetime=${date.toISOString()}
                  >${formatRelativeTime(date.toISOString())}</time
                >`
              : '—',
          ],
      actions: html`<div class="line">
        ${
          this.teams
            ? html`<sl-button size="small" @click=${() => this.openTeam(row)}
                  >Members</sl-button
                >
                ${this.can('edit_teams') ? html`<sl-button size="small" @click=${() => this.openTeam(row, 'edit')}>Edit team</sl-button>` : nothing}`
            : nothing
        }
        ${!this.manager ? nothing : this.teams || row.id.startsWith('m:') ? html`<a href=${grant}>Give access</a>` : html`<a href=${href}>See all limits</a>`}
        ${this.manager && !this.teams && row.id.startsWith('m:') ? html`<a href=${grant + '&revoke=1'}>Revoke tool access</a>` : nothing}
        ${this.teams && this.can('delete_teams') ? html`<sl-button size="small" @click=${() => this.openTeam(row, 'delete')}>Delete team</sl-button>` : nothing}
      </div>`,
    };
  }
  render(): unknown {
    void this.tick;
    const shape = this.shape(),
      pager = this.pager;
    const filtered = !!(this.search || this.source);
    const empty = pager?.ready && !pager.rows.length;
    const failed = pager?.pageFailed || pager?.countFailed;
    const sources = this.teams
      ? [['unassigned', 'No tool set']]
      : [
          ['users', 'Members'],
          ['teams', 'Teams'],
          ['agents', 'Agents'],
          ['direct', 'Direct'],
          ['inherited', 'Inherited'],
          ['unassigned', 'No direct set'],
        ];
    return html`<console-route-skeleton
        directory
        .shape=${shape}
        .busy=${!this.denied && !pager?.ready && !failed}
        .empty=${this.denied || (empty && !filtered)}
        .count=${this.denied ? undefined : pager?.count}
        @click=${(e: MouseEvent) => {
          const el = e.composedPath()[0] as HTMLElement;
          if (
            !el.classList?.contains('primary') ||
            e.ctrlKey ||
            e.metaKey ||
            e.shiftKey
          )
            return;
          e.preventDefault();
          this.trigger = el;
          if (this.teams) this.team = { id: '', action: 'create' };
          else this.grant = {};
        }}
      >
        <div slot="filters" class="filters">
          ${peopleSearch(
            this.teams ? 'Search teams' : 'Search people, sets or tools',
            this.search,
            (value) => {
              this.search = value;
              clearTimeout(this.timer);
              this.timer = window.setTimeout(() => this.filter(), 220);
            }
          )}
          ${peopleFilters(
            this.filtersOpen,
            () => (this.filtersOpen = !this.filtersOpen),
            html`
              ${peopleSelect(
                'Source',
                this.source,
                [['', 'All sources'], ...sources],
                (value) => {
                  this.source = value;
                  this.filter();
                }
              )}
              ${peopleSelect(
                'Sort by',
                this.sort,
                [
                  ['name', 'Name A–Z'],
                  ['-name', 'Name Z–A'],
                ],
                (value) => {
                  this.sort = value;
                  this.filter();
                },
                true
              )}
            `
          )}
          ${this.denied ? nothing : pinControl(this.teams ? 'teams' : 'grants', { source: this.source, sort: this.sort })}
        </div>
        ${
          this.denied
            ? html`<p>
                  You cannot ${this.teams ? 'manage teams' : 'give access'}
                  here. An account admin can review your access.
                </p>
                <a href="/console/inbox?kind=access&state=decided"
                  >My access requests</a
                >`
            : html`${failed ? html`<p slot="notice" role="alert">Could not load ${shape.heading.toLowerCase()}. ${pager?.staleSince ? 'Showing results saved ' + formatRelativeTime(new Date(pager.staleSince).toISOString()) + '.' : ''} <sl-button size="small" @click=${() => pager?.retry()}>Retry</sl-button></p>` : nothing}
              ${
                empty
                  ? html`<p>
                      ${filtered ? html`No matches. <a href=${location.pathname}>Clear filters</a>` : this.teams ? (this.can('create_teams') ? 'Create a team to give people shared access.' : 'No teams yet.') : 'Give access to set the first tool limit.'}
                    </p>`
                  : pager?.ready
                    ? html`<console-windowed-list
                        .columns=${shape.columns}
                        .label=${shape.heading}
                        .count=${pager.count}
                        .rows=${pager.rows}
                        .present=${(row: Assignment) => this.present(row)}
                        .sort=${this.sort}
                        .more=${pager.hasMore}
                        .fetching=${pager.loading}
                        @load-more=${() => pager.loadMore()}
                        @sort-change=${(e: CustomEvent<string>) => {
                          this.sort = e.detail;
                          this.filter();
                        }}
                      ></console-windowed-list>`
                    : nothing
              }`
        }
        <slot></slot>
      </console-route-skeleton>
      ${this.grant ? keyed(this.grant, html`<access-request-dialog .launch=${this.grant} @access-close=${this.close}></access-request-dialog>`) : nothing}
      ${this.team ? keyed(this.team, html`<team-access-dialog .teamId=${this.team.id} .action=${this.team.action} @access-close=${this.close} @team-roles=${(e: CustomEvent<RoleSubject>) => this.openTeamRoles(e.detail)}></team-access-dialog>`) : nothing}
      ${this.teamRoles ? html`<role-assign-dialog .subject=${this.teamRoles} @role-assign-saved=${() => void this.pager?.refresh(true)} @role-assign-close=${this.closeTeamRoles}></role-assign-dialog>` : nothing}`;
  }
}
