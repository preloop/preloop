import { pinControl } from '../../components/pin-view';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { getFeatures } from '../../api';
import { accessRead } from '../../services/people-access';
import { formatRelativeTime } from '../../utils/date';
import {
  type ConsoleRouteShape,
  type ConsoleRouteSkeleton,
} from '../../components/console-route-skeleton';
import '../../components/console-route-skeleton';
import { type ConsoleRow } from '../../components/console-windowed-list';
import '../../components/console-windowed-list';
import {
  consoleSessionReady,
  type ConsoleSession,
} from '../../console-session';
import { enterConsolePage } from '../../console-transition';
import { hasPermission } from '../../permissions';
import { pageTitle } from '../../utils/page-title';
import consoleStyles from '../../styles/console-styles.css?inline';
import type { Role, RoleListResponse } from '../../types';
import { roleSummary } from '../../components/role-picker';
import { orderedRoles, roleTitle } from '../../utils/role-label';
import '../../components/role-assign-dialog';

export interface LabelRow {
  id: 'admin' | 'member' | 'approver';
  name: string;
  meaning: string;
  assignment: string;
}

/** The three labels. They are projections of real roles, never stored rows. */
export const LABEL_ROWS: readonly LabelRow[] = [
  {
    id: 'admin',
    name: 'Admin',
    meaning: 'Manages people and rules. Billing depends on owner rights.',
    assignment: 'Owner or admin',
  },
  {
    id: 'member',
    name: 'Member',
    meaning:
      'Uses assigned tools and sees their own activity. Cannot change rules.',
    assignment: 'Assigned tools',
  },
  {
    id: 'approver',
    name: 'Approver',
    meaning: 'A Member who also decides on held calls routed to them.',
    assignment: 'Named workflow',
  },
];

/** The label a stored role is shown under, when it stands for one. */
const LABEL_OF: Record<string, LabelRow['id']> = {
  owner: 'admin',
  admin: 'admin',
  executor: 'member',
};

/** Owner first, then the recommended roles, the rest and custom roles. */
export function rolesInOrder(roles: Role[]): Role[] {
  const owner = roles.filter((r) => r.is_system_role && r.name === 'owner');
  return [...owner, ...orderedRoles(roles.filter((r) => !owner.includes(r)))];
}

/** The role catalogue's plain sentence, or the count sentence without one. */
function describeRole(role: Role): string {
  return Array.isArray(role.permissions) && role.permissions.length
    ? roleSummary(role)
    : permissionSentence(role);
}

/** The People filter for a role, when its label has one. */
export function roleHref(role: Role): string {
  const label = role.is_system_role ? LABEL_OF[role.name] : undefined;
  return label
    ? `/console/people?role=${label}`
    : `/console/people/roles#role-${encodeURIComponent(role.id)}`;
}

/** One sentence from a role's actual permissions. */
export function permissionSentence(role: Role): string {
  const names = (role.permissions ?? []).map((p) =>
    typeof p === 'string' ? p : p.name
  );
  if (!names.length) return 'Grants no permissions.';
  const manage = names.filter((n) =>
    /^(manage|edit|create|delete|assign)_/.test(n)
  );
  const view = names.filter((n) => n.startsWith('view_'));
  const parts: string[] = [];
  if (manage.length)
    parts.push(
      `can change ${manage.length} kind${manage.length === 1 ? '' : 's'} of item`
    );
  if (view.length) parts.push(`can view ${view.length}`);
  const rest = names.length - manage.length - view.length;
  if (rest) parts.push(`${rest} other permission${rest === 1 ? '' : 's'}`);
  return parts.join(', ').replace(/^./, (c) => c.toUpperCase()) + '.';
}

export function rolesShape(permissions: string[] | null): ConsoleRouteShape {
  return {
    heading: 'Roles',
    state:
      'Every role in this account, and the three labels that explain them.',
    action: hasPermission(permissions, 'assign_roles')
      ? { label: 'Assign role', href: '/console/people/roles?dialog=assign' }
      : undefined,
    tabs: [
      { label: 'Members', href: '/console/people' },
      { label: 'Teams', href: '/console/people/teams' },
      { label: 'Roles', href: '/console/people/roles' },
      { label: 'Access', href: '/console/people/access' },
    ],
    filters: ['Search roles'],
    columns: [
      { label: 'Role' },
      { label: 'Scope' },
      { label: 'Meaning' },
      { label: 'Label' },
    ],
    noun: 'roles',
  };
}

/**
 * Roles: the three labels with their meaning and where approval duty comes
 * from. Custom and other roles are listed separately with a sentence from
 * their actual permissions; no label hides an extra grant.
 */
@customElement('roles-view')
export class RolesView extends LitElement {
  @state() private session: ConsoleSession | null = null;
  @state() private loading = true;
  @state() private error = '';
  @state() private enforced = false;
  @state() private roles: Role[] = [];
  @state() private search = '';
  @state() private assigning = false;
  private cleanup: Array<() => void> = [];
  private total?: number;
  private observer?: AbortController;
  private reset = (): void => {
    this.observer?.abort();
    this.roles = [];
    this.total = undefined;
    this.search = this.error = '';
    this.enforced = this.assigning = false;
    this.requestUpdate();
  };

  static styles = [
    unsafeCSS(consoleStyles),
    peopleControls,
    css`
      :host {
        display: block;
      }
      .card {
        margin-top: var(--sl-spacing-medium);
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--console-card-radius);
      }
      .card h2 {
        margin: 0;
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        font-size: var(--console-text-card-title);
        border-bottom: 1px solid var(--console-hairline);
      }
      .card ul {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      .card li,
      .card p {
        margin: 0;
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      }
      .meta {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    void consoleSessionReady().then((session) => {
      if (!this.isConnected) return;
      this.session = session;
      if (!session?.enabled || session.cache.disposed) return;
      document.title = pageTitle('Roles');
      if (!hasPermission(session.permissions, 'view_users')) return;
      this.cleanup.push(session.cache.onDispose(this.reset));
      this.assigning =
        new URLSearchParams(location.search).get('dialog') === 'assign';
      void this.load();
      void this.updateComplete.then(() => {
        const skeleton = this.renderRoot.querySelector<ConsoleRouteSkeleton>(
          'console-route-skeleton'
        );
        if (skeleton) this.cleanup.push(enterConsolePage(skeleton));
      });
    });
  }

  disconnectedCallback(): void {
    this.reset();
    for (const release of this.cleanup.splice(0)) release();
    super.disconnectedCallback();
  }

  async load(): Promise<void> {
    const session = this.session;
    if (
      !session?.enabled ||
      session.cache.disposed ||
      !hasPermission(session.permissions, 'view_users')
    )
      return;
    this.observer?.abort();
    this.observer = new AbortController();
    const { signal } = this.observer;
    this.error = '';
    const read = session.cache.read(
      { resource: 'roles' },
      async (aborted) => {
        const features = await getFeatures();
        aborted.throwIfAborted();
        if (features.features?.rbac !== true) return null;
        return accessRead<RoleListResponse>('/roles', aborted);
      },
      signal
    );
    const show = (catalogue: RoleListResponse | null): void => {
      this.enforced = !!catalogue;
      this.roles = catalogue ? rolesInOrder(catalogue.roles) : [];
      this.total = catalogue?.total ?? LABEL_ROWS.length;
      this.loading = false;
    };
    this.loading = !read.hit;
    if (read.hit) show(read.hit.value);
    try {
      const result = await read.refresh;
      if (!signal.aborted) show(result);
    } catch {
      if (signal.aborted) return;
      this.loading = false;
      this.error =
        'Could not load roles.' +
        (read.hit
          ? ' Showing results saved ' +
            formatRelativeTime(new Date(read.hit.savedAt).toISOString()) +
            '.'
          : '');
    }
  }

  private present(row: LabelRow): ConsoleRow {
    return {
      id: row.id,
      name: row.name,
      href: `/console/people?role=${row.id}`,
      facts: [
        html`<sl-badge class="chip" pill variant="neutral">Default</sl-badge>`,
        row.meaning,
        row.assignment,
      ],
    };
  }

  private presentRole(role: Role): ConsoleRow {
    const label = role.is_system_role ? LABEL_OF[role.name] : undefined;
    return {
      id: role.id,
      name: roleTitle(role),
      href: roleHref(role),
      facts: [
        html`<sl-badge class="chip" pill variant="neutral"
          >${role.is_system_role ? 'Built in' : 'Custom'}</sl-badge
        >`,
        role.description || describeRole(role),
        label ? LABEL_ROWS.find((r) => r.id === label)!.name : '—',
      ],
    };
  }

  private get canAssign(): boolean {
    return (
      this.enforced &&
      hasPermission(this.session?.permissions ?? null, 'assign_roles')
    );
  }

  private setAssigning(open: boolean): void {
    this.assigning = open;
    const url = new URL(location.href);
    if (open) url.searchParams.set('dialog', 'assign');
    else url.searchParams.delete('dialog');
    history.replaceState(history.state, '', url);
    if (!open)
      this.renderRoot
        .querySelector('console-route-skeleton')
        ?.shadowRoot?.querySelector<HTMLElement>('.primary')
        ?.focus();
  }

  render() {
    const permissions = this.session?.permissions ?? null;
    if (this.session && !this.session.enabled)
      return html`<a href="/console/settings/users">Manage members</a>`;
    const shape = rolesShape(this.enforced ? permissions : []);
    if (
      this.session &&
      (this.session.cache.disposed || !hasPermission(permissions, 'view_users'))
    )
      return html`<console-route-skeleton
        directory
        .shape=${{ ...shape, action: undefined, filters: undefined, columns: undefined }}
        .busy=${false}
        ><p>
          You cannot assign roles here. An account admin can review your access.
        </p>
      </console-route-skeleton>`;
    const q = this.search.toLowerCase();
    const labels = LABEL_ROWS.filter(
      (r) => !q || `${r.name} ${r.meaning}`.toLowerCase().includes(q)
    );
    const roles = this.roles.filter(
      (r) =>
        !q ||
        `${roleTitle(r)} ${r.name} ${r.description ?? ''}`
          .toLowerCase()
          .includes(q)
    );
    // Without role controls there are no stored roles: the labels are the list.
    const listed = this.enforced ? roles.length : labels.length;
    const total = this.total;
    return html`<console-route-skeleton
        directory
        .shape=${shape}
        .busy=${this.loading}
        .count=${total === undefined ? undefined : { matched: listed, total }}
        @click=${(e: Event) => {
          const target = e.composedPath()[0] as HTMLElement;
          if (
            target.classList?.contains('primary') &&
            target.closest('header') &&
            this.canAssign
          ) {
            e.preventDefault();
            this.setAssigning(true);
          }
        }}
      >
        <div slot="filters">
          <input
            type="search"
            placeholder="Search roles"
            aria-label="Search roles"
            .value=${this.search}
            @input=${(e: Event) => (this.search = (e.target as HTMLInputElement).value)}
          />
          ${pinControl('roles', {})}
        </div>
        ${
          this.error
            ? html`<div slot="notice" role="alert">
                ${this.error}
                <sl-button size="small" @click=${this.load}>Retry</sl-button>
              </div>`
            : !this.enforced && !this.loading
              ? html`<p slot="notice">
                  This account has no role controls: every member can manage
                  people and rules. The labels explain intent; they do not limit
                  anyone.
                </p>`
              : nothing
        }
        ${
          total === undefined
            ? nothing
            : !listed
              ? html`<p>
                  No role matches.
                  <a
                    href="/console/people/roles"
                    @click=${(e: Event) => {
                      e.preventDefault();
                      this.search = '';
                    }}
                    >Clear search</a
                  >
                </p>`
              : this.enforced
                ? html`<console-windowed-list
                    label="Roles"
                    .columns=${shape.columns}
                    .rows=${roles}
                    .present=${(row: Role) => this.presentRole(row)}
                  ></console-windowed-list>`
                : html`<console-windowed-list
                    label="Roles"
                    .columns=${shape.columns}
                    .rows=${labels}
                    .present=${(row: LabelRow) => this.present(row)}
                  ></console-windowed-list>`
        }
        ${
          this.enforced
            ? html`<section class="card" aria-labelledby="labels">
                <h2 id="labels">What the labels mean</h2>
                <ul>
                  ${LABEL_ROWS.map(
                    (row) =>
                      html`<li>
                        <a href=${`/console/people?role=${row.id}`}
                          >${row.name}</a
                        >
                        <span class="meta"
                          >${row.meaning} Assigned through:
                          ${row.assignment.toLowerCase()}.</span
                        >
                      </li>`
                  )}
                </ul>
              </section>`
            : nothing
        }
      </console-route-skeleton>
      ${
        this.assigning && this.canAssign
          ? html`<role-assign-dialog
              @role-assign-close=${() => this.setAssigning(false)}
            ></role-assign-dialog>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'roles-view': RolesView;
  }
}
