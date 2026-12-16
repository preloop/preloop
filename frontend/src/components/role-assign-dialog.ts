import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  assignTeamRole,
  assignUserRole,
  getFeatures,
  getRoles,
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
export function changeSentence(change: RoleChange): string {
  const names = (list: Role[]) => list.map(roleTitle).join(', ');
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
  @state() private saving = false;
  @state() private confirming = false;
  @state() private error = '';
  @state() private done = '';
  @state() private candidates: Candidate[] = [];
  @state() private searched = false;
  /** Role controls exist on this edition; null while unknown. */
  @state() private enforced: boolean | null = null;
  private controller = new AbortController();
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
    return hasPermission(
      this.session?.permissions,
      this.subject?.kind === 'team' ? 'manage_teams' : 'assign_roles'
    );
  }

  private close(): void {
    this.dispatchEvent(new CustomEvent('role-assign-close'));
  }

  private async loadCatalogue(): Promise<void> {
    if (!this.allowed) return;
    const features = await getFeatures().catch(() => null);
    this.enforced = features?.features?.rbac === true;
    if (!this.enforced) return;
    try {
      this.roles = (await getRoles()).roles;
    } catch {
      this.error = 'Could not load the roles. Try again.';
    }
  }

  private async loadSubject(subject: RoleSubject): Promise<void> {
    if (!this.allowed) return;
    if (this.enforced === null) await this.catalogue;
    if (!this.enforced) {
      this.subject = subject;
      return;
    }
    this.subject = subject;
    this.loading = true;
    this.error = '';
    this.done = '';
    this.confirming = false;
    try {
      const held =
        subject.kind === 'team'
          ? await getTeamRoles(subject.id)
          : await getUserRoles(subject.id);
      this.saved = held.map((r) => r.id);
      this.selected = [...this.saved];
    } catch {
      this.error = 'Could not load the current roles. Try again.';
      this.saved = this.selected = [];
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
    if (!q) return;
    try {
      const page = await accessRead<{ items: Candidate[] }>(
        '/people?state=active&limit=8&q=' + encodeURIComponent(q),
        signal
      );
      if (signal.aborted) return;
      this.candidates = page.items.filter((item) => item.kind === 'member');
      this.searched = true;
    } catch {
      if (!signal.aborted)
        this.error = 'Could not find members. Try a different search.';
    }
  }

  private toggle = (id: string, checked: boolean): void => {
    this.done = '';
    this.confirming = false;
    this.selected = checked
      ? [...new Set([...this.selected, id])]
      : this.selected.filter((x) => x !== id);
  };

  private async save(): Promise<void> {
    const subject = this.subject;
    if (!subject || this.saving || !this.allowed) return;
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
    for (const role of change.add)
      await (team ? assignTeamRole : assignUserRole)(subject.id, role.id).catch(
        (e: unknown) => failed.push(`${roleTitle(role)}: ${message(e)}`)
      );
    for (const role of change.remove)
      await (team ? removeTeamRole : removeUserRole)(subject.id, role.id).catch(
        (e: unknown) => failed.push(`${roleTitle(role)}: ${message(e)}`)
      );
    this.saving = false;
    this.confirming = false;
    accessChanged();
    this.dispatchEvent(
      new CustomEvent('role-assign-saved', { detail: subject })
    );
    // The server is the record: show the roles as they are now.
    await this.loadSubject(subject);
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
      : this.enforced === false
        ? html`<p>
            Roles are available in Preloop Cloud and Preloop Enterprise. On this
            edition every member can manage people and rules.
          </p>`
        : !subject
          ? this.renderPicker()
          : this.loading || !this.roles.length
            ? html`<p role="status">Loading roles…</p>`
            : html`${
                  subject.kind === 'team'
                    ? html`<p class="meta">
                        Every member of this team holds these roles in addition
                        to their own.
                      </p>`
                    : nothing
                }
                ${renderRoles(this.roles, {
                  ids: this.selected,
                  disabled: this.saving,
                  toggle: this.toggle,
                })}
                <p class="change" role="status" aria-live="polite">
                  ${changeSentence(change)}
                </p>
                ${
                  this.confirming
                    ? html`<p class="meta">
                        Removing a role takes effect on the next request. Save
                        again to confirm.
                      </p>`
                    : nothing
                }`;
    return html`<sl-dialog
      open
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
          subject && this.allowed && this.enforced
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
