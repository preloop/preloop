import { peopleControls, peopleSearch } from './people-controls';
import { pinControl } from '../../components/pin-view';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { getFeatures } from '../../api';
import { directoryRoles } from '../../services/directory-roles';
import { formatRelativeTime } from '../../utils/date';
import { rolesShape } from './people-routes';
import type { ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import '../../components/console-route-skeleton';
import {
  type ConsoleRow,
  type ConsoleWindowedList,
} from '../../components/console-windowed-list';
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
import { roleSummary, permissionNames } from '../../components/role-picker';
import { orderedRoles, roleTitle, roleLabel } from '../../utils/role-label';
import '../../components/role-assign-dialog';
import { ROLE_LABELS, type RoleLabel } from '../../utils/role-labels';

export type LabelRow = RoleLabel & { id: 'admin' | 'member' | 'approver' };

/**
 * The three labels People filters by, in the words the invite uses too.
 * Viewer and Developer appear with their stored permissions below.
 */
export const LABEL_ROWS: readonly LabelRow[] = ROLE_LABELS.filter(
  (label): label is LabelRow =>
    label.id !== 'viewer' && label.id !== 'developer'
);

/** A label's name. */
function roleLabelName(id: LabelRow['id']): string {
  return LABEL_ROWS.find((row) => row.id === id)!.name;
}

/** The label a stored role is shown under, when it stands for one. */
function labelOf(role: Role): LabelRow['id'] | undefined {
  if (role.is_system_role !== true) return undefined;
  if (role.name === 'owner' || role.name === 'admin') return 'admin';
  if (role.name === 'executor') return 'member';
  return undefined;
}

/** Owner first, then the recommended roles, the rest and custom roles. */
export function rolesInOrder(roles: Role[]): Role[] {
  const owner = roles.filter(
    (r) => r.is_system_role === true && r.name === 'owner'
  );
  return [...owner, ...orderedRoles(roles.filter((r) => !owner.includes(r)))];
}

/** The role catalogue's plain sentence, or the count sentence without one. */
function describeRole(role: Role): string {
  if (!Array.isArray(role.permissions)) return 'Permissions unavailable.';
  return role.permissions.length ? roleSummary(role) : permissionSentence(role);
}

/** The People filter for a role, when its label has one. */
export function roleHref(role: Role): string {
  const label = labelOf(role);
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
      console-route-skeleton,
      console-windowed-list {
        --console-columns: minmax(0, 1.5fr) 7rem minmax(0, 4fr) 7rem 4rem;
      }
      console-windowed-list[no-labels] {
        --console-columns: minmax(0, 1.5fr) 7rem minmax(0, 4fr) 4rem;
      }
      .card a {
        color: var(--console-link-color);
        display: inline-flex;
        align-items: center;
        min-width: 44px;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .card a {
          min-height: 44px;
        }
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
        return directoryRoles(aborted);
      },
      signal
    );
    const show = (catalogue: RoleListResponse | null): void => {
      this.enforced = !!catalogue;
      this.roles = catalogue ? rolesInOrder(catalogue.roles) : [];
      this.total = !catalogue
        ? LABEL_ROWS.length
        : Number.isSafeInteger(catalogue.total) &&
            catalogue.total >= catalogue.roles.length
          ? catalogue.total
          : undefined;
      this.loading = false;
    };
    this.loading = !read.hit;
    if (read.hit) show(read.hit.value);
    try {
      const result = await read.refresh;
      if (!signal.aborted) {
        show(result);
        const linked = this.roles.find(
          (role) => location.hash === '#role-' + encodeURIComponent(role.id)
        );
        if (linked && !this.assigning) {
          await this.updateComplete;
          if (signal.aborted) return;
          const list = this.renderRoot.querySelector<ConsoleWindowedList<Role>>(
            'console-windowed-list'
          );
          list?.toggleDetails(linked.id, true);
          await list?.restore({ id: linked.id, offset: 0 });
        }
      }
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

  private presentRole(role: Role, showLabels: boolean): ConsoleRow {
    const id = labelOf(role);
    // Approver is a Member with a named workflow: list it on the same role.
    const label =
      id === 'member'
        ? `${roleLabelName('member')}, ${roleLabelName('approver')}`
        : id && roleLabelName(id);
    const origin =
      role.is_system_role === true
        ? 'Built in'
        : role.is_system_role === false
          ? 'Custom'
          : 'Unknown';
    const description = role.description?.trim();
    const grants = permissionNames(role);
    // A custom description can outlive the grants it describes.
    const meaning =
      description && (role.is_system_role === true || grants.length)
        ? description
        : describeRole(role);
    return {
      id: role.id,
      name: roleTitle(role),
      href: roleHref(role),
      activate: label
        ? undefined
        : () => {
            this.renderRoot
              .querySelector<ConsoleWindowedList<Role>>('console-windowed-list')
              ?.toggleDetails(role.id);
          },
      compactSummary: label ? html` · Label · ${label}` : nothing,
      facts: [
        html`<sl-badge class="chip" pill variant="neutral"
          >${origin}</sl-badge
        >`,
        id === 'member'
          ? html`Member and Approver share the Executor role. A named route
            routes decisions to an Approver. ${meaning}`
          : meaning,
        ...(showLabels ? [label ?? '—'] : []),
      ],
      actions: html`${description && description !== meaning ? html`<div>Description · ${description}</div>` : nothing}
        <div>
          Permissions ·
          ${grants.length ? grants.map(roleLabel).join(' · ') : describeRole(role)}
        </div>`,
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
    const q = this.search.trim().toLowerCase();
    const mapped = new Set(this.roles.map(labelOf));
    const guide = LABEL_ROWS.filter((row) =>
      mapped.has(row.id === 'approver' ? 'member' : row.id)
    );
    if (this.enforced && !guide.length)
      shape.columns = shape.columns?.slice(0, 3);
    const labels = LABEL_ROWS.filter(
      (r) => !q || `${r.name} ${r.meaning}`.toLowerCase().includes(q)
    );
    const roles = this.roles.filter(
      (r) =>
        !q ||
        `${roleTitle(r)} ${r.name} ${r.description ?? ''} ${describeRole(r)} ${labelOf(r) ?? ''}`
          .toLowerCase()
          .includes(q)
    );
    // Without role controls there are no stored roles: the labels are the list.
    const listed = this.enforced ? roles.length : labels.length;
    const total = this.total;
    const empty = this.enforced && !this.roles.length;
    return html`<console-route-skeleton
        directory
        .shape=${shape}
        .busy=${this.loading}
        .empty=${empty}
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
        <div slot="filters" class="filters">
          ${peopleSearch('Search roles', this.search, (value) => (this.search = value))}
          ${this.enforced ? html`<a href="/console/people/roles?editor=custom">Custom roles</a>` : nothing}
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
                  This account has no role controls. Every member can manage
                  people and rules. The labels describe typical
                  responsibilities.
                </p>`
              : nothing
        }
        ${
          !this.enforced && total === undefined
            ? nothing
            : empty
              ? html`<p>No roles are available in this account.</p>`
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
                      ?no-labels=${!guide.length}
                      .rows=${roles}
                      .present=${(row: Role) => this.presentRole(row, guide.length > 0)}
                    ></console-windowed-list>`
                  : html`<console-windowed-list
                      label="Roles"
                      .columns=${shape.columns}
                      .rows=${labels}
                      .present=${(row: LabelRow) => this.present(row)}
                    ></console-windowed-list>`
        }
        ${
          this.enforced && listed && guide.length
            ? html`<section class="card" aria-labelledby="labels">
                <h2 id="labels">What the labels mean</h2>
                <ul>
                  ${guide.map(
                    (row) =>
                      html`<li>
                        <a href=${`/console/people?role=${row.id}`}
                          >${row.name}</a
                        >
                        <span class="meta"
                          >${row.meaning}
                          ${
                            row.id === 'approver'
                              ? 'A named route determines which calls they decide.'
                              : 'Shown for ' +
                                this.roles
                                  .filter((r) => labelOf(r) === row.id)
                                  .map((r) => roleLabel(r.name))
                                  .join(' and ') +
                                '.'
                          }</span
                        >
                      </li>`
                  )}
                </ul>
              </section>`
            : this.enforced && listed && !guide.length
              ? html`<section class="card">
                  <h2>Role permissions</h2>
                  <p>
                    Open a role’s details to check its permissions. Roles with
                    the same name can grant different access.
                  </p>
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
