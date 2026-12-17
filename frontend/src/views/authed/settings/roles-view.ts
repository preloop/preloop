import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type TemplateResult,
} from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '../../../components/view-header';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import {
  permissionGroups,
  permissionNames,
} from '../../../components/role-picker';
import {
  fetchWithAuth,
  getFeatures,
  getRoles,
  getUserProfile,
} from '../../../api';
import { REST_API_PREFIX } from '../../../api-path';
import { hasPermission, type UserPermissions } from '../../../permissions';
import type { Role, RoleListResponse } from '../../../types';
import { roleLabel, roleTitle } from '../../../utils/role-label';
import consoleStyles from '../../../styles/console-styles.css?inline';

type Choice = { name: string; label: string };

@customElement('roles-view')
export class RolesView extends LitElement {
  @state() private catalog?: RoleListResponse;
  @state() private loading = true;
  @state() private error = '';
  @state() private busy = false;
  @state() private editing?: Role;
  @state() private selected = new Set<string>();
  @state() private search = '';
  private held: UserPermissions = [];

  static styles = [
    unsafeCSS(consoleStyles),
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
      @media (max-width: 720px) {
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

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  private async load(): Promise<void> {
    try {
      if ((await getFeatures()).features?.rbac !== true) return;
      const [catalog, profile] = await Promise.all([
        getRoles(true),
        getUserProfile(),
      ]);
      this.catalog = catalog;
      this.held = profile.permissions;
    } catch (error) {
      this.error = (error as Error).message;
    } finally {
      this.loading = false;
    }
  }

  private get groups(): Map<string, Choice[]> {
    const groups = new Map<string, Choice[]>();
    for (const p of this.catalog?.permissions ?? []) {
      const entry = Object.entries(permissionGroups).find(([, labels]) =>
        Object.prototype.hasOwnProperty.call(labels, p.name)
      );
      const title = entry?.[0] ?? roleLabel(p.category);
      const choices = groups.get(title) ?? [];
      choices.push({
        name: p.name,
        label: entry?.[1][p.name] ?? p.description ?? roleLabel(p.name),
      });
      groups.set(title, choices);
    }
    return groups;
  }

  private open(role?: Role): void {
    this.error = '';
    this.editing = role ?? {
      id: '',
      name: '',
      description: '',
      permissions: [],
      is_system_role: false,
    };
    this.selected = new Set(permissionNames(this.editing));
    this.search = '';
  }

  private toggle(name: string, checked: boolean): void {
    const grants = new Set(this.selected);
    if (checked) grants.add(name);
    else grants.delete(name);
    if (checked && name === 'manage_agents') grants.add('manage_own_agents');
    if (!checked && name === 'manage_own_agents')
      grants.delete('manage_agents');
    this.selected = grants;
  }

  private async write(role: Role, form?: FormData): Promise<void> {
    if (this.busy || role.is_system_role) return;
    if (
      !form &&
      !(await confirmDialog({
        title: 'Delete role?',
        message: 'Delete “' + role.name + '”? This cannot be undone.',
        confirmLabel: 'Delete role',
        variant: 'danger',
      }))
    )
      return;
    this.busy = true;
    this.error = '';
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX +
          '/roles' +
          (role.id ? '/' + encodeURIComponent(role.id) : ''),
        {
          method: form ? (role.id ? 'PUT' : 'POST') : 'DELETE',
          headers: { 'Content-Type': 'application/json' },
          body: form
            ? JSON.stringify({
                name: form.get('name'),
                description: form.get('description'),
                permissions: [...this.selected],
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
      this.editing = undefined;
      showToast(form ? 'Role saved.' : 'Role deleted.', 'success');
      await this.load();
    } catch (error) {
      this.error = (error as Error).message;
    } finally {
      this.busy = false;
    }
  }

  private preview(grants: Set<string>): TemplateResult {
    const choices = [...this.groups.values()].flat();
    return html`<p>Other roles and team memberships can add permissions.</p>
      ${grants.has('manage_tools') && !grants.has('manage_policies') ? html`<p>This role also needs Change policies to edit tool configurations and rules directly.</p>` : nothing}
      ${grants.has('view_policies') && !grants.has('manage_policies') ? html`<p>Propose rule changes for approval. Live rules stay unchanged until a policy manager approves.</p>` : nothing}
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
                        ?disabled=${!hasPermission(this.held, p.name)}
                        @change=${(event: Event) => this.toggle(p.name, (event.target as HTMLInputElement).checked)}
                      />${p.label}</label
                    >`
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
    if (this.loading) return html`<p role="status">Loading roles…</p>`;
    const catalog = this.catalog;
    if (!catalog)
      return html`<main>
        ${this.error || 'Role management is unavailable for this account.'}
      </main>`;
    return html`<view-header
        width="narrow"
        headerText=${this.editing ? (this.editing.id ? 'Edit role' : 'Create role') : 'Roles'}
      >
        ${catalog.can_manage && !this.editing ? html`<sl-button slot="main-column" variant="primary" @click=${() => this.open()}>Create role</sl-button>` : nothing}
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
                                    ${permissionNames(role).length} permissions
                                  </summary>
                                  ${this.preview(new Set(permissionNames(role)))}
                                </details>
                              </div>
                              ${
                                !system && catalog.can_manage
                                  ? html`<sl-button
                                        size="small"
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
