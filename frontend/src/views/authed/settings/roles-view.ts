import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type TemplateResult,
} from 'lit';
import { isNewConsole } from '../../../utils/console-preferences';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '../../../components/view-header';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import {
  groupPermissions,
  permissionNames,
  renderRoles,
  roleStyles,
} from '../../../components/role-picker';
import {
  fetchWithAuth,
  getFeatures,
  getRoles,
  getUserProfile,
  invalidateUserProfileCache,
  onApiCachesInvalidated,
  tokenSubject,
} from '../../../api';
import { currentConsoleSession } from '../../../console-session';
import { accessChanged } from '../../../services/people-access';
import { REST_API_PREFIX } from '../../../api-path';
import {
  canonicalPermission,
  hasPermission,
  type UserPermissions,
} from '../../../permissions';
import type { Role, RoleListResponse } from '../../../types';
import { EditorSession, type EditorCheck } from '../../../utils/editor-session';
import { editorIdentity } from '../../../utils/rule-editor-review';
import { roleTitle } from '../../../utils/role-label';
import consoleStyles from '../../../styles/console-styles.css?inline';

type Choice = { name: string; label: string };

function sameRole(saved: Role | undefined, expected: Role): boolean {
  return (
    saved?.is_system_role === false &&
    Array.isArray(saved.permissions) &&
    saved.name.trim() === expected.name.trim() &&
    (saved.description ?? '').trim() === (expected.description ?? '').trim() &&
    JSON.stringify(permissionNames(saved).sort()) ===
      JSON.stringify(permissionNames(expected).sort())
  );
}

const proposalReads = ['view_policies', 'view_tools'];

@customElement('classic-roles-view')
export class RolesView extends LitElement {
  @state() private catalog?: RoleListResponse;
  @state() private loading = true;
  @state() private error = '';
  @state() private busy = false;
  @state() private editing?: Role;
  @state() private selected = new Set<string>();
  @state() private search = '';
  private held: UserPermissions = [];
  private actor?: string;

  static styles = [
    unsafeCSS(consoleStyles),
    roleStyles,
    css`
      :host {
        display: block;
        font-size: var(--console-text-body);
      }
      main {
        max-width: var(--console-container-max-width);
        margin: auto;
      }
      .row,
      .actions {
        display: flex;
        align-items: center;
        gap: 12px;
        flex-wrap: wrap;
      }
      .row {
        border-bottom: 1px solid var(--console-hairline);
        padding: 16px 0;
      }
      .row > div:first-child {
        flex: 1;
        min-width: 200px;
        overflow-wrap: anywhere;
      }
      p {
        color: var(--console-meta-color);
        line-height: 1.5;
        margin: 6px 0;
      }
      strong,
      h2,
      legend {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      h2 {
        margin: 0 0 12px;
      }
      form {
        display: grid;
        grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
        gap: 24px;
      }
      aside {
        position: sticky;
        top: 16px;
        align-self: start;
        max-height: calc(100vh - 100px);
        overflow: auto;
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        padding: 20px;
      }
      label {
        display: flex;
        align-items: center;
        gap: 8px;
        min-height: 32px;
        cursor: pointer;
      }
      fieldset {
        border: 0;
        border-top: 1px solid var(--console-hairline);
        padding: 12px 0;
        margin: 16px 0;
        min-width: 0;
      }
      legend {
        padding-right: 12px;
      }
      input:not([type='checkbox']) {
        display: block;
        box-sizing: border-box;
        width: 100%;
        margin: 4px 0 12px;
        padding: 10px;
        font: inherit;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-border-radius-small);
      }
      input[type='checkbox'] {
        width: 16px;
        height: 16px;
        accent-color: var(--sl-color-primary-600);
      }
      ul {
        line-height: 1.6;
        padding-left: 20px;
        margin-top: 6px;
      }
      .actions {
        margin: 16px 0;
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
      button {
        font: inherit;
        cursor: pointer;
        border: none;
        padding: 9px 16px;
        border-radius: 4px;
        background: var(--sl-color-primary-600);
        color: var(--sl-color-neutral-0);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
          --sl-input-height-medium: 44px;
        }
        label,
        button,
        input:not([type='checkbox']),
        summary,
        a {
          min-height: 44px;
        }
        a {
          display: inline-flex;
          align-items: center;
        }
        summary {
          line-height: 44px;
        }
      }
      @media (max-width: 767px) {
        form {
          display: block;
        }
        aside {
          position: static;
          max-height: none;
        }
      }
    `,
  ];

  private generation = 0;
  private session?: EditorSession;
  private confirming?: Role;
  private unsubscribe?: () => void;

  connectedCallback(): void {
    super.connectedCallback();
    // Stay subscribed after a refusal or logout. A new membership gets a
    // fresh catalogue, never the previous editor or its confirmation.
    this.unsubscribe = onApiCachesInvalidated((reason) => {
      if (reason === 'refresh' && (this.catalog || this.loading)) return;
      this.reset();
      const generation = this.generation;
      queueMicrotask(() => {
        if (
          generation === this.generation &&
          localStorage.getItem('accessToken')
        )
          void this.load();
      });
    });
    void this.load();
  }

  disconnectedCallback(): void {
    this.unsubscribe?.();
    this.reset();
    super.disconnectedCallback();
  }

  private async renew(session: EditorCheck): Promise<boolean> {
    // An initial load or save verification already discards superseded reads.
    if (!this.catalog) return true;
    const revision = session.revision;
    const current = () => session.current && revision === session.revision;
    if ((await getFeatures()).features?.rbac !== true || !current())
      return false;
    const profile = await getUserProfile();
    if (
      !current() ||
      !session.matches(profile) ||
      this.actor !== editorIdentity(profile)
    )
      return false;
    const catalog = await getRoles(current, true);
    if (!current()) return false;
    if (this.confirming)
      return this.canSave(
        this.confirming,
        undefined,
        catalog,
        profile.permissions
      );
    const role = this.editing;
    if (role || this.busy) {
      if (catalog.can_manage !== true || !Array.isArray(catalog.permissions))
        return false;
      // The submitted definition may already be visible. Check it against
      // the expected result in write(), never against the previous definition.
      if (this.busy) return true;
      if (
        role &&
        !this.canSave(role, [...this.selected], catalog, profile.permissions)
      )
        return false;
    }
    this.catalog = catalog;
    return true;
  }

  private reset(): void {
    ++this.generation;
    this.session?.dispose();
    this.session = undefined;
    this.confirming = undefined;
    this.catalog = undefined;
    this.editing = undefined;
    this.selected = new Set();
    this.held = [];
    this.search = '';
    this.actor = undefined;
    this.error = '';
    this.loading = this.busy = false;
  }

  private async load(): Promise<void> {
    this.reset();
    const generation = this.generation;
    const session = new EditorSession(
      (active) => this.renew(active),
      () => this.reset()
    );
    this.session = session;
    const current = () =>
      this.isConnected && generation === this.generation && session.current;
    if (!session.current) return;
    this.loading = true;
    try {
      const access = await session.read(async (fresh) => {
        if ((await getFeatures()).features?.rbac !== true || !fresh()) return;
        const profile = await getUserProfile();
        if (
          !fresh() ||
          !profile?.id ||
          !profile.account_id ||
          profile.enroll_only ||
          !hasPermission(profile.permissions, 'view_users') ||
          (tokenSubject(localStorage.getItem('accessToken')) &&
            !session.matches(profile))
        )
          return;
        return { profile, catalog: await getRoles(fresh, true) };
      });
      if (!access || !current()) return;
      const { profile, catalog } = access;
      this.actor = editorIdentity(profile);
      this.held = profile.permissions;
      this.catalog = catalog;
    } catch (error) {
      if (current()) this.error = (error as Error).message;
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private get canManage(): boolean {
    return (
      this.catalog?.can_manage === true &&
      Array.isArray(this.catalog.permissions)
    );
  }

  private get groups(): Map<string, Choice[]> {
    return groupPermissions(this.catalog?.permissions ?? []);
  }

  private open(role?: Role): void {
    if (!this.canManage || (role && role.is_system_role !== false)) return;
    this.error = '';
    this.editing = role ?? {
      id: '',
      name: '',
      description: '',
      permissions: [],
      is_system_role: false,
    };
    this.selected = new Set(permissionNames(this.editing));
    if (this.selected.has('propose_rule_changes'))
      this.toggle('propose_rule_changes', true);
    this.search = '';
  }

  private canGrant(
    name: string,
    catalog = this.catalog,
    held = this.held
  ): boolean {
    const allowed = (grant: string) =>
      hasPermission(held, grant) &&
      catalog?.permissions?.some(
        (p) => canonicalPermission(p.name) === canonicalPermission(grant)
      ) === true;
    return (
      allowed(name) &&
      (name !== 'propose_rule_changes' || proposalReads.every(allowed)) &&
      (name !== 'manage_agents' || allowed('manage_own_agents'))
    );
  }

  private toggle(name: string, checked: boolean): void {
    if (!this.canGrant(name) || this.busy) return;
    const grants = new Set(this.selected);
    if (checked) grants.add(name);
    else grants.delete(name);
    if (checked && name === 'propose_rule_changes')
      proposalReads.forEach((read) => grants.add(read));
    if (!checked && proposalReads.includes(name))
      grants.delete('propose_rule_changes');
    if (checked && name === 'manage_agents') grants.add('manage_own_agents');
    if (!checked && name === 'manage_own_agents')
      grants.delete('manage_agents');
    this.selected = grants;
  }

  private canSave(
    role: Role,
    grants: string[] | undefined,
    catalog: RoleListResponse,
    held: UserPermissions
  ): boolean {
    return (
      catalog.can_manage === true &&
      Array.isArray(catalog.permissions) &&
      (!role.id ||
        sameRole(
          catalog.roles.find((r) => r.id === role.id),
          role
        )) &&
      (!grants ||
        [...permissionNames(role), ...grants].every((name) =>
          this.canGrant(name, catalog, held)
        ))
    );
  }

  private async write(role: Role, form?: FormData): Promise<void> {
    if (this.busy || this.confirming || role.is_system_role !== false) return;
    const generation = this.generation;
    const session = this.session;
    if (!session) return;
    const activeEditor = () =>
      this.isConnected &&
      this.canManage &&
      !currentConsoleSession()?.cache.disposed &&
      generation === this.generation &&
      (form
        ? this.editing === role
        : this.catalog?.roles.includes(role) === true);
    const current = () => activeEditor() && session.current;
    if (!current()) return;
    if (!form) {
      this.confirming = role;
      try {
        const confirmed = await confirmDialog({
          title: 'Delete role?',
          message: 'Delete “' + role.name + '”? This cannot be undone.',
          confirmLabel: 'Delete role',
          variant: 'danger',
        });
        if (!confirmed || !current() || this.busy) return;
      } finally {
        if (this.confirming === role) this.confirming = undefined;
      }
    }
    this.busy = true;
    this.error = '';
    const expected: Role = {
      ...role,
      name: String(form?.get('name') ?? role.name),
      description: String(form?.get('description') ?? role.description ?? ''),
      permissions: [...this.selected],
    };
    try {
      // Check the original role as well as the proposed grants. An unchanged
      // ID does not imply the same access after another administrator's edit.
      const verify = () =>
        session.read(async (fresh) => {
          invalidateUserProfileCache();
          if ((await getFeatures()).features?.rbac !== true || !fresh())
            return false;
          const profile = await getUserProfile().catch(() => undefined);
          if (!fresh() || !current()) return false;
          if (
            !profile ||
            profile.enroll_only ||
            this.actor !== editorIdentity(profile) ||
            !hasPermission(profile.permissions, 'view_users')
          ) {
            this.reset();
            this.error = 'Access changed. Reload before editing roles.';
            return false;
          }
          const latest = await getRoles(() => fresh() && current(), true);
          return this.canSave(
            role,
            form ? permissionNames(expected) : undefined,
            latest,
            profile.permissions
          );
        });
      const allowed = await verify();
      if (!current()) return;
      if (!allowed)
        throw new Error(
          'The role or available permissions changed. Reload and review access before saving.'
        );
      const response = await fetchWithAuth(
        REST_API_PREFIX +
          '/roles' +
          (role.id ? '/' + encodeURIComponent(role.id) : ''),
        {
          isCurrent: activeEditor,
          retryAuth: 'step-up',
          verifySession: async () => {
            // A successful step-up replaces the token. Recheck the actor,
            // original role and every grant before the single permitted retry.
            if (session.acceptStepUp() && (await verify().catch(() => false)))
              return true;
            if (activeEditor()) {
              this.reset();
              this.error = 'Access changed. Reload before editing roles.';
            }
            return false;
          },
          method: form ? (role.id ? 'PUT' : 'POST') : 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: form
            ? JSON.stringify({
                name: expected.name,
                description: expected.description,
                permissions: expected.permissions,
              })
            : undefined,
        }
      );
      if (!response.ok) {
        const detail = (await response.json().catch(() => ({}))).detail;
        throw new Error(
          typeof detail === 'string'
            ? detail
            : 'Could not save this role. Check its name and permissions.'
        );
      }
      if (!current()) return;
      const id = role.id || (await response.json().catch(() => null))?.id;
      if (!(await session.verified()) || !current()) return;
      const actor = this.actor;
      invalidateUserProfileCache();
      currentConsoleSession()?.cache.invalidate('roles');
      accessChanged();
      await this.load();
      if (
        !this.isConnected ||
        actor !== this.actor ||
        this.generation !== generation + 1 ||
        !this.catalog
      )
        return;
      const saved = this.catalog.roles.find((r) => r.id === id);
      if (
        !id ||
        (form
          ? !sameRole(saved, expected)
          : saved || this.catalog.total > this.catalog.roles.length)
      ) {
        this.error =
          'Could not verify the saved roles. Reload before trying again.';
        return;
      }
      showToast(form ? 'Role saved.' : 'Role deleted.', 'success');
    } catch (error) {
      if (current()) this.error = (error as Error).message;
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private preview(grants: Set<string>): TemplateResult {
    const choices = [...this.groups.values()].flat();
    const toolProposals =
      grants.has('view_policies') &&
      grants.has('view_tools') &&
      !['manage_policies', 'manage_tools', 'view_approvals'].every((grant) =>
        grants.has(grant)
      );
    return html`<p>Other roles and team memberships can add permissions.</p>
      ${grants.has('manage_tools') && !grants.has('manage_policies') ? html`<p>This role also needs Change rules to edit tool configurations and rules directly.</p>` : nothing}
      ${grants.has('manage_policies') && !grants.has('manage_tools') ? html`<p>Change rules allows model edits. Direct tool edits also require Manage tools (manage_tools).</p>` : nothing}
      ${grants.has('view_policies') && !grants.has('view_tools') ? html`<p>Tool proposals require View tools (view_tools).</p>` : nothing}
      ${grants.has('view_policies') && grants.has('view_tools') && !grants.has('view_approvals') ? html`<p>View requests (view_approvals) is required to choose approval routes and save tool rules directly.</p>` : nothing}
      ${toolProposals ? html`<p>Tool proposals leave live rules unchanged until a reviewer approves. ${grants.has('propose_rule_changes') ? 'You can choose any account caller for a proposal.' : 'You can propose a caller rule for yourself. A different account owner must approve it.'}</p>` : nothing}
      ${[true, false].map(
        (can) =>
          html`<strong>${can ? 'Can' : 'Cannot'}</strong>
            <ul>
              ${choices.filter((p) => grants.has(p.name) === can).map((p) => html`<li>${p.label}</li>`)}
            </ul>`
      )}`;
  }

  private editor(role: Role): TemplateResult {
    return html`<form
      @submit=${(event: SubmitEvent) => {
        event.preventDefault();
        void this.write(
          role,
          new FormData(event.currentTarget as HTMLFormElement)
        );
      }}
    >
      <div>
        <label for="name">Role name</label>
        <input
          id="name"
          name="name"
          maxlength="100"
          required
          pattern=".*\\S.*"
          .value=${role.name}
        />
        <label for="description">Description (optional)</label>
        <input
          id="description"
          name="description"
          maxlength="1000"
          .value=${role.description || ''}
        />
        <p>You can grant only permissions you hold.</p>
        <input
          type="search"
          aria-label="Find a permission"
          placeholder="Find a permission"
          @input=${(e: Event) => (this.search = (e.target as HTMLInputElement).value.toLowerCase())}
        />
        ${[...this.groups].map(([title, items]) => {
          const visible = items.filter((p) =>
            (title + ' ' + p.label + ' ' + p.name)
              .toLowerCase()
              .includes(this.search)
          );
          return visible.length
            ? html`<fieldset ?disabled=${this.busy}>
                <legend>${title}</legend>
                ${visible.map(
                  (p) =>
                    html`<label
                        ><input
                          type="checkbox"
                          .value=${p.name}
                          .checked=${this.selected.has(p.name)}
                          ?disabled=${!this.canGrant(p.name)}
                          @change=${(event: Event) => this.toggle(p.name, (event.target as HTMLInputElement).checked)}
                        />${p.label}</label
                      >${p.name === 'propose_rule_changes' ? html`<small>Draft rules for all callers or a member, client or agent. A rule manager must approve before changes take effect. Selecting this adds View rules and View tools. Removing either also removes Propose rule changes. Add View requests to choose approval routes.</small>` : nothing}`
                )}
              </fieldset>`
            : nothing;
        })}
      </div>
      <aside>
        <h2>Role preview</h2>
        <div class="actions">
          <button type="submit" ?disabled=${this.busy}>Save role</button>
          <sl-button
            size="small"
            ?disabled=${this.busy}
            @click=${() => {
              this.editing = undefined;
              this.error = '';
            }}
            >Cancel</sl-button
          >
        </div>
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
        ${this.preview(this.selected)}
      </aside>
    </form>`;
  }

  render(): TemplateResult {
    return html`${isNewConsole() ? html`<a href="/console/people/roles">Back to Roles</a>` : nothing}${this.catalogue()}`;
  }

  private catalogue(): TemplateResult {
    if (this.loading) return html`<p role="status">Loading roles…</p>`;
    const catalog = this.catalog;
    if (!catalog)
      return html`<main>
        ${this.error || 'Role management is unavailable for this account.'}
      </main>`;
    if (
      !catalog.permissions?.length ||
      catalog.roles.some(
        (role) =>
          typeof role.is_system_role !== 'boolean' ||
          !Array.isArray(role.permissions)
      )
    )
      return html`<view-header headerText="Roles" width="narrow"></view-header>
        <main>
          <p>
            These roles are available to compare. Role editing is unavailable.
          </p>
          ${renderRoles(catalog.roles)}
        </main>`;
    return html`<view-header
        width="narrow"
        headerText=${this.editing ? (this.editing.id ? 'Edit role' : 'Create role') : 'Roles'}
      >
        ${this.canManage && !this.editing ? html`<sl-button slot="main-column" variant="primary" ?disabled=${this.busy} @click=${() => this.open()}>Create role</sl-button>` : nothing}
      </view-header>
      <main>
        ${
          this.editing
            ? this.editor(this.editing)
            : html`
                ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
                <p>
                  Assign roles when inviting people or managing users and teams.
                </p>
                ${[false, true].map(
                  (system) =>
                    html`<section>
                      <h2>${system ? 'System roles' : 'Custom roles'}</h2>
                      ${!system && !catalog.roles.some((r) => !r.is_system_role) ? html`<p>No custom roles yet.</p>` : nothing}
                      ${catalog.roles
                        .filter((r) => r.is_system_role === system)
                        .map(
                          (role) =>
                            html`<div class="row">
                              <div>
                                <strong>${roleTitle(role)}</strong>
                                <p>${role.description}</p>
                                <details>
                                  <summary>
                                    ${permissionNames(role).length}
                                    ${permissionNames(role).length === 1 ? 'permission' : 'permissions'}
                                  </summary>
                                  ${this.preview(new Set(permissionNames(role)))}
                                </details>
                              </div>
                              ${
                                !system && this.canManage
                                  ? html`<sl-button
                                        size="small"
                                        ?disabled=${this.busy}
                                        data-edit
                                        @click=${() => this.open(role)}
                                        >Edit</sl-button
                                      >
                                      <sl-button
                                        size="small"
                                        ?disabled=${this.busy}
                                        @click=${() => void this.write(role)}
                                        >Delete</sl-button
                                      >`
                                  : nothing
                              }
                            </div>`
                        )}
                    </section>`
                )}
              `
        }
      </main>`;
  }
}
