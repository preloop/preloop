import { LitElement, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { accessStyles } from './access-request-dialog';
import { currentConsoleSession } from '../console-session';
import { accessChanged, accessRead } from '../services/people-access';
import './console-windowed-list';
import { hasPermission } from '../permissions';

interface TeamReview {
  name: string;
  description?: string;
  roles: string[];
  selection?: string;
  can_manage?: boolean;
  controls?: boolean;
  revision: string;
  members: {
    id: string;
    name: string;
    remaining: string[];
    roles: string[];
    affected: boolean;
    gained: string[];
    lost: string[];
    gained_permissions: string[];
    lost_permissions: string[];
    before: number;
    after: number;
  }[];
}
interface Candidate {
  id: string;
  name: string;
  kind: string;
}

@customElement('team-access-dialog')
export class TeamAccessDialog extends LitElement {
  static styles = accessStyles;
  @property() teamId = '';
  @property() action = 'inspect';
  @state() private team?: TeamReview;
  @state() private name = '';
  @state() private description = '';
  @state() private person = '';
  @state() private candidates: Candidate[] = [];
  @state() private busy = false;
  @state() private error = '';
  private controller = new AbortController();
  private release?: () => void;
  private timer?: number;
  private session = currentConsoleSession();

  connectedCallback(): void {
    super.connectedCallback();
    this.release = this.session?.cache.onDispose(() => {
      this.controller.abort();
      this.team = undefined;
      this.candidates = [];
      this.close();
    });
    if (this.teamId) void this.load(this.action);
  }
  disconnectedCallback(): void {
    this.release?.();
    clearTimeout(this.timer);
    this.controller.abort();
    super.disconnectedCallback();
  }
  private close(): void {
    this.dispatchEvent(new CustomEvent('access-close'));
  }
  private async load(action: string, person = ''): Promise<void> {
    clearTimeout(this.timer);
    this.controller.abort();
    const signal = (this.controller = new AbortController()).signal;
    this.busy = true;
    this.error = '';
    this.person = person;
    this.action = action;
    try {
      const query = new URLSearchParams({
        action: action === 'edit' ? 'inspect' : action,
      });
      if (person) query.set('user_id', person);
      const result = await accessRead<TeamReview>(
        '/teams/' + encodeURIComponent(this.teamId) + '/review?' + query,
        signal
      );
      if (signal.aborted) return;
      this.team = result;
      this.name = result.name;
      this.description = result.description || '';
    } catch {
      if (!signal.aborted) {
        this.error = 'Could not check the team. Reload its current members.';
        this.team = undefined;
      }
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }
  private async search(q: string): Promise<void> {
    this.controller.abort();
    const signal = (this.controller = new AbortController()).signal;
    this.candidates = [];
    this.error = '';
    if (!q) return;
    try {
      const page = await accessRead<{ items: Candidate[] }>(
        '/people?state=active&q=' + encodeURIComponent(q),
        signal
      );
      if (!signal.aborted)
        this.candidates = page.items.filter(
          (item) =>
            item.kind === 'member' &&
            !this.team?.members.some((m) => m.id === item.id)
        );
    } catch {
      if (!signal.aborted)
        this.error = 'Could not find members. Try a different search.';
    }
  }
  private async save(): Promise<void> {
    if (this.busy) return;
    clearTimeout(this.timer);
    this.controller.abort();
    const signal = (this.controller = new AbortController()).signal;
    this.busy = true;
    this.error = '';
    const base = '/teams/' + encodeURIComponent(this.teamId);
    const rev = '?revision=' + encodeURIComponent(this.team?.revision || '');
    try {
      if (this.action === 'edit' || this.action === 'create') {
        const result = await accessRead<{ id: string }>(
          this.teamId ? base : '/teams',
          signal,
          this.teamId ? 'PATCH' : 'POST',
          { name: this.name.trim(), description: this.description.trim() }
        );
        if (signal.aborted) return;
        this.teamId = result.id;
      } else if (this.action === 'delete')
        await accessRead(base + rev, signal, 'DELETE');
      else if (this.action === 'remove')
        await accessRead(
          base + '/members/' + this.person + rev,
          signal,
          'DELETE'
        );
      else
        await accessRead(base + '/members' + rev, signal, 'POST', {
          user_id: this.person,
        });
      if (signal.aborted) return;
      accessChanged();
      this.candidates = [];
      if (this.action === 'delete') this.close();
      else await this.load('inspect');
    } catch (error) {
      if (!signal.aborted)
        this.error =
          error instanceof Error ? error.message : 'Could not save this team.';
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }
  private members(team: TeamReview, manage: boolean): unknown {
    const rows = team.members.filter(
      (m) => this.action === 'inspect' || m.affected
    );
    const card = (m: TeamReview['members'][number]) =>
      html`<div class="item">
        <div class="line">
          ${this.session?.enabled && hasPermission(this.session.permissions, 'view_users') ? html`<a href=${'/console/people/' + m.id}>${m.name}</a>` : m.name}
          ${this.action === 'inspect' && manage ? html`<sl-button size="small" @click=${() => this.load('remove', m.id)}>Remove</sl-button>` : nothing}
        </div>
        ${
          this.action !== 'inspect'
            ? html`<p>
                  ${m.before} → ${m.after} server tools within the limits,
                  before rules and sign-in.
                </p>
                ${team.controls && m.gained?.length ? html`<p>Gains ${m.gained.join(', ')} · ${m.gained_permissions.length} additional permissions</p>` : nothing}
                ${team.controls && m.lost?.length ? html`<p>Loses ${m.lost.join(', ')} · ${m.lost_permissions.length} fewer permissions</p>` : nothing}`
            : nothing
        }
        <small
          >${(team.controls && m.roles.join(', ')) || 'Account default'} ·
          ${m.remaining.length ? 'Other limits · ' + m.remaining.join(', ') : 'No other member or team limit'}</small
        >
      </div>`;
    if (rows.length <= 10) return rows.map(card);
    return html`<console-windowed-list
      embedded
      label="Members"
      .rows=${rows}
      .present=${(m: TeamReview['members'][number]) => ({ id: m.id, name: m.name, href: '/console/people/' + m.id, facts: [], content: card(m) })}
    ></console-windowed-list>`;
  }
  render(): unknown {
    const team = this.team;
    const editing = this.action === 'create' || this.action === 'edit';
    const manage = hasPermission(this.session?.permissions, 'manage_teams');
    const title = (
      {
        inspect: team?.name || 'Team',
        create: 'Create team',
        edit: 'Edit team',
        add: 'Add member',
        remove: 'Remove member',
        delete: 'Delete team',
      } as Record<string, string>
    )[this.action];
    return html`<sl-dialog
      open
      label=${title}
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        this.renderRoot.querySelector<HTMLElement>('.title')?.focus();
      }}
      @sl-after-hide=${this.close}
    >
      <span slot="label" tabindex="-1" class="title">${title}</span>
      ${
        this.error
          ? html`<p role="alert">${this.error}</p>
              ${this.teamId ? html`<sl-button size="small" @click=${() => this.load('inspect')}>Reload members</sl-button>` : nothing}`
          : nothing
      }
      ${
        this.busy
          ? html`<p role="status">Checking team access…</p>`
          : editing
            ? html` <label
                  >Team name<input
                    required
                    maxlength="255"
                    .value=${this.name}
                    @input=${(e: Event) => (this.name = (e.target as HTMLInputElement).value)}
                /></label>
                <label
                  >Description<textarea
                    rows="3"
                    .value=${this.description}
                    @input=${(e: Event) => (this.description = (e.target as HTMLInputElement).value)}
                  ></textarea>
                </label>
                <p class="meta">
                  ${this.teamId ? 'Membership and roles stay the same.' : 'This team starts with no people, roles or tool set. Add members after creating it.'}
                </p>`
            : team
              ? html`<p>${team.description}</p>
                  <p>
                    ${team.selection || 'No team tool limit'} ·
                    ${team.controls ? team.roles.join(', ') || 'No additional roles' : 'Account default'}
                  </p>
                  ${
                    this.action === 'inspect'
                      ? html` ${
                            manage
                              ? html`<label
                                    >Find a member to add<input
                                      type="search"
                                      @input=${(e: Event) => {
                                        const q = (e.target as HTMLInputElement)
                                          .value;
                                        clearTimeout(this.timer);
                                        this.timer = window.setTimeout(
                                          () => this.search(q),
                                          200
                                        );
                                      }}
                                  /></label>
                                  ${this.candidates.map((item) => html`<p><sl-button size="small" @click=${() => this.load('add', item.id)}>Add ${item.name}</sl-button></p>`)}`
                              : nothing
                          }
                          <h3>Members</h3>
                          ${!team.members.length ? html`<p>No members yet.</p>` : nothing}`
                      : html`<h3>What this allows</h3>
                          <p>
                            ${this.action === 'add' ? 'Joining ' + team.name + ' adds its roles. Only tools allowed by every applicable set remain available.' : 'Leaving ' + team.name + ' removes this source of roles and limits. Removing a limit can allow more tools.'}
                          </p>`
                  }
                  ${this.members(team, manage)}
                  ${
                    this.action === 'inspect'
                      ? html`<div class="line">
                          ${team.can_manage ? html`<a href=${'/console/people/access?give=' + this.teamId + '&kind=teams'}>Give access</a>` : nothing}
                          ${team.controls && manage ? html`<sl-button size="small" @click=${() => this.dispatchEvent(new CustomEvent('team-roles', { detail: { kind: 'team', id: this.teamId, name: team.name } }))}>Manage roles</sl-button>` : nothing}
                        </div>`
                      : nothing
                  }`
              : nothing
      }
      <div slot="footer" class="line">
        ${this.action !== 'inspect' ? html`<sl-button size="small" ?disabled=${this.busy} @click=${() => (this.teamId ? this.load('inspect') : this.close())}>${this.teamId ? 'Back' : 'Cancel'}</sl-button>` : nothing}
        <sl-button
          style="margin-inline-start:auto"
          size="small"
          variant="primary"
          ?disabled=${this.busy || (editing ? !this.name.trim() : !team || !!this.error)}
          @click=${() => (this.action === 'inspect' ? this.close() : this.save())}
          >${this.action === 'inspect' ? 'Done' : this.action === 'edit' ? 'Save changes' : title}</sl-button
        >
      </div>
    </sl-dialog>`;
  }
}
