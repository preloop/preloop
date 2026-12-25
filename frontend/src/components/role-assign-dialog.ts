import { disclose } from '../console-motion';
import { directoryRoles } from '../services/directory-roles';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  assignTeamRole,
  assignUserRole,
  getFeatures,
  getTeamRoles,
  getUserRoles,
  removeTeamRole,
  removeUserRole,
} from '../api';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { accessChanged, accessRead } from '../services/people-access';
import type { Role } from '../types';
import { roleTitle } from '../utils/role-label';
import { accessStyles } from './access-request-dialog';
import { renderRoles, roleStyles } from './role-picker';

/** Who the roles are for: one member or one team. */
export interface RoleSubject {
  kind: 'user' | 'team';
  id: string;
  name: string;
}

/** The change a save would make, in the order it is applied. */
export interface RoleChange {
  add: Role[];
  remove: Role[];
}

/** Compare the saved roles with the selection. Pure, for the preview line. */
export function roleChange(
  roles: Role[],
  saved: string[],
  selected: string[]
): RoleChange {
  const before = new Set(saved);
  const after = new Set(selected);
  return {
    add: roles.filter((r) => after.has(r.id) && !before.has(r.id)),
    remove: roles.filter((r) => before.has(r.id) && !after.has(r.id)),
  };
}

/** "Adds Admin. Removes Member (Executor)." or "No change yet." */
export function changeSentence(
  change: RoleChange,
  title: (role: Role) => string = roleTitle
): string {
  const names = (list: Role[]) => list.map(title).join(', ');
  const parts = [
    change.add.length ? `Adds ${names(change.add)}.` : '',
    change.remove.length ? `Removes ${names(change.remove)}.` : '',
  ].filter(Boolean);
  return parts.join(' ') || 'No change yet.';
}

interface Candidate {
  id: string;
  name: string;
  kind: string;
  email?: string | null;
}

/**
 * Assign roles to a member or a team on the new console page, without the
 * old members table. Every role of the account is listed, choices are kept
 * local until Save, the change is stated before it applies and the server
 * result is shown after. Removing a role needs a second confirmation step.
 */
@customElement('role-assign-dialog')
export class RoleAssignDialog extends LitElement {
  static styles = [
    ...accessStyles,
    roleStyles,
    css`
      .change {
        margin-top: var(--sl-spacing-medium);
      }
      .candidates {
        display: grid;
        gap: var(--sl-spacing-2x-small);
      }
      .candidates button {
        font: inherit;
        color: inherit;
        text-align: start;
        background: none;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        min-height: var(--hit, 32px);
        cursor: pointer;
      }
      .candidates button:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
      }
      input[type='search'] {
        width: 100%;
      }
      @media (max-width: 767px) {
        input[type='search'],
        .candidates button {
          min-height: 44px;
        }
      }
    `,
  ];

  /** Preset subject; without one the dialog first asks for a member. */
  @property({ attribute: false }) subject: RoleSubject | null = null;
  @state() private roles: Role[] = [];
  @state() private saved: string[] = [];
  @state() private selected: string[] = [];
  @state() private loading = false;
  @state() private loadError = '';
  @state() private saving = false;
  @state() private confirming = false;
  @state() private error = '';
  @state() private done = '';
  @state() private candidates: Candidate[] = [];
  @state() private searched = false;
  /** Role controls exist on this edition; null while unknown. */
  @state() private enforced: boolean | null = null;
  private controller = new AbortController();
  private repeatedTitles = new Set<string>();
  private catalogue: Promise<void> = Promise.resolve();
  private timer?: number;
  private release?: () => void;
  private session = currentConsoleSession();

  connectedCallback(): void {
    super.connectedCallback();
    this.release = this.session?.cache.onDispose(() => {
      this.controller.abort();
      this.close();
    });
    this.loadRoles();
  }

  private loadRoles(): void {
    this.loadError = '';
    this.error = '';
    this.catalogue = this.loadCatalogue();
    if (this.subject) void this.loadSubject(this.subject);
  }

  disconnectedCallback(): void {
    this.release?.();
    clearTimeout(this.timer);
    this.controller.abort();
    super.disconnectedCallback();
  }

  /** Same gates as the old pages: members need assign_roles, teams manage_teams. */
  private get allowed(): boolean {
    return (
      !!this.session?.enabled &&
      !this.session.cache.disposed &&
      this.isConnected &&
      (this.subject !== null ||
        hasPermission(this.session.permissions, 'view_users')) &&
      hasPermission(
        this.session.permissions,
        this.subject?.kind === 'team' ? 'manage_teams' : 'assign_roles'
      )
    );
  }

  protected async firstUpdated(): Promise<void> {
    // An initially open Shoelace dialog skips its initial focus event.
    const dialog = this.renderRoot.querySelector('sl-dialog')!;
    await dialog.updateComplete;
    if (this.isConnected && !this.session?.cache.disposed) await dialog.show();
  }

  private close(): void {
    this.dispatchEvent(new CustomEvent('role-assign-close'));
  }

  private async loadCatalogue(): Promise<void> {
    if (!this.allowed) return;
    this.enforced = null;
    try {
      const features = await getFeatures();
      if (!this.allowed) return;
      this.enforced = features.features?.rbac === true;
      if (!this.enforced) return;
      const { roles } = await directoryRoles();
      if (!this.allowed) return;
      const seen = new Set<string>();
      this.repeatedTitles.clear();
      for (const role of roles) {
        const title = roleTitle(role);
        if (seen.has(title)) this.repeatedTitles.add(title);
        seen.add(title);
      }
      this.roles = roles;
      if (!roles.length) this.loadError = 'No roles are available.';
    } catch {
      if (this.allowed) this.loadError = 'Could not load the roles.';
    }
  }

  private async loadSubject(subject: RoleSubject): Promise<void> {
    if (!this.allowed) return;
    this.subject = subject;
    this.loading = true;
    this.error = '';
    this.done = '';
    this.confirming = false;
    try {
      await this.catalogue;
      if (!this.allowed || this.loadError || !this.enforced) return;
      const held =
        subject.kind === 'team'
          ? await getTeamRoles(subject.id)
          : await getUserRoles(subject.id);
      if (!this.allowed || this.subject !== subject) return;
      this.saved = held.map((r) => r.id);
      this.selected = [...this.saved];
    } catch {
      if (this.allowed) this.loadError = 'Could not load the current roles.';
    } finally {
      this.loading = false;
    }
  }

  private search(q: string): void {
    clearTimeout(this.timer);
    this.timer = window.setTimeout(() => void this.find(q.trim()), 200);
  }

  private async find(q: string): Promise<void> {
    this.controller.abort();
    const signal = (this.controller = new AbortController()).signal;
    this.candidates = [];
    this.searched = false;
    this.error = '';
    if (!q || !this.allowed || this.subject) return;
    try {
      const page = await accessRead<{ items: Candidate[] }>(
        '/people?part=page&state=active&limit=8&q=' + encodeURIComponent(q),
        signal
      );
      if (signal.aborted || !this.allowed) return;
      this.candidates = page.items.filter((item) => item.kind === 'member');
      this.searched = true;
    } catch {
      if (!signal.aborted)
        this.error = 'Could not find members. Try a different search.';
    }
  }

  /** Use the same unambiguous title in the picker, preview and save errors. */
  private titleFor = (role: Role): string => {
    const title = roleTitle(role);
    if (!this.repeatedTitles.has(title)) return title;
    const origin =
      role.is_system_role === true
        ? 'Built in'
        : role.is_system_role === false
          ? 'Custom'
          : 'Unknown';
    return title + ' (' + origin + ')';
  };

  private toggle = (id: string, checked: boolean): void => {
    this.done = '';
    this.confirming = false;
    this.selected = checked
      ? [...new Set([...this.selected, id])]
      : this.selected.filter((x) => x !== id);
  };

  private async save(): Promise<void> {
    const subject = this.subject;
    if (
      !subject ||
      this.loading ||
      this.loadError ||
      this.saving ||
      !this.allowed
    )
      return;
    const change = roleChange(this.roles, this.saved, this.selected);
    if (!change.add.length && !change.remove.length) return;
    if (change.remove.length && !this.confirming) {
      this.confirming = true;
      return;
    }
    this.saving = true;
    this.error = '';
    const failed: string[] = [];
    const team = subject.kind === 'team';
    for (const [roles, apply] of [
      [change.add, team ? assignTeamRole : assignUserRole],
      [change.remove, team ? removeTeamRole : removeUserRole],
    ] as const) {
      for (const role of roles) {
        if (!this.allowed || this.subject !== subject) return;
        try {
          await apply(subject.id, role.id);
        } catch (error) {
          failed.push(`${this.titleFor(role)}: ${message(error)}`);
        }
      }
    }
    if (!this.allowed || this.subject !== subject) return;
    this.saving = false;
    this.confirming = false;
    accessChanged();
    this.dispatchEvent(
      new CustomEvent('role-assign-saved', { detail: subject })
    );
    // The server is the record: show the roles as they are now.
    await this.loadSubject(subject);
    if (!this.allowed || this.loadError) return;
    if (failed.length)
      this.error = `Some changes were refused. ${failed.join(' ')}`;
    else this.done = `Roles saved for ${subject.name}.`;
  }

  private renderPicker() {
    return html`<label
        >Find a member
        <input
          type="search"
          autocomplete="off"
          placeholder="Name or email"
          @input=${(e: Event) => this.search((e.target as HTMLInputElement).value)}
      /></label>
      <div class="candidates" role="list" aria-label="Matching members">
        ${this.candidates.map(
          (c) =>
            html`<button
              type="button"
              role="listitem"
              @click=${() =>
                void this.loadSubject({ kind: 'user', id: c.id, name: c.name })}
            >
              ${c.name}${c.email ? html` <small>${c.email}</small>` : nothing}
            </button>`
        )}
      </div>
      ${
        this.searched && !this.candidates.length
          ? html`<p role="status">No active member matches.</p>`
          : nothing
      }`;
  }

  render() {
    const subject = this.subject;
    const change = roleChange(this.roles, this.saved, this.selected);
    const dirty = Boolean(change.add.length || change.remove.length);
    const title = subject ? `Roles for ${subject.name}` : 'Assign role';
    const body = !this.allowed
      ? html`<p>
          You cannot assign roles here. An account admin can review your access.
        </p>`
      : this.loadError
        ? html`<p role="alert">${this.loadError}</p>
            <sl-button size="small" @click=${this.loadRoles}
              >Try again</sl-button
            >`
        : this.enforced === false
          ? html`<p>
              Roles are available in Preloop Cloud and Preloop Enterprise. On
              this edition every member can manage people and rules.
            </p>`
          : !subject
            ? this.renderPicker()
            : this.loading || !this.roles.length
              ? html`<p role="status">Loading roles…</p>`
              : html`${
                    subject.kind === 'team'
                      ? html`<p class="meta">
                          Every member of this team holds these roles in
                          addition to their own.
                        </p>`
                      : nothing
                  }
                  ${renderRoles(this.roles, {
                    title: this.titleFor,
                    ids: this.selected,
                    disabled: this.saving,
                    toggle: this.toggle,
                  })}
                  <p class="change" role="status" aria-live="polite">
                    ${changeSentence(change, this.titleFor)}
                  </p>
                  ${disclose(
                    this.confirming,
                    () =>
                      html`<p class="meta">
                        Removing a role takes effect on the next request. Save
                        again to confirm.
                      </p>`
                  )}`;
    return html`<sl-dialog
      label=${title}
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        this.renderRoot.querySelector<HTMLElement>('.title')?.focus();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.close();
      }}
    >
      <span slot="label" tabindex="-1" class="title">${title}</span>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${this.done ? html`<p role="status">${this.done}</p>` : nothing} ${body}
      <div slot="footer" class="line">
        ${
          subject && this.allowed && this.enforced && !this.saving
            ? html`<sl-button
                size="small"
                @click=${() => {
                  if (this.confirming) this.confirming = false;
                  else this.close();
                }}
                >${this.confirming ? 'Back' : 'Cancel'}</sl-button
              >`
            : html`<sl-button size="small" @click=${this.close}
                >Close</sl-button
              >`
        }
        ${
          subject && this.allowed && this.enforced && !this.loadError
            ? html`<sl-button
                style="margin-inline-start:auto"
                size="small"
                variant=${this.confirming ? 'danger' : 'primary'}
                ?disabled=${!dirty || this.saving || this.loading}
                ?loading=${this.saving}
                @click=${() => void this.save()}
                >${this.confirming ? 'Remove and save' : 'Save roles'}</sl-button
              >`
            : nothing
        }
      </div>
    </sl-dialog>`;
  }
}

function message(error: unknown): string {
  return error instanceof Error ? error.message : 'Refused.';
}

declare global {
  interface HTMLElementTagNameMap {
    'role-assign-dialog': RoleAssignDialog;
  }
}
