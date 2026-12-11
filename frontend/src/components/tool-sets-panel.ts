import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  toolSetRequest,
  type SetInput,
  type SetMember,
  type ToolSet,
  type SetRule,
  type Caller,
  bindingPath,
} from '../services/tool-sets';
import { consoleDialogStyles } from '../styles/console-dialog';
import { confirmDialog } from './confirm-dialog';
import './mcp-setup-dialog';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';

interface Choice extends SetMember {
  label: string;
  group: string;
}
interface CatalogueTool {
  name: string;
  source: string;
  source_id?: string | null;
  upstream_name?: string | null;
  source_name?: string;
  missing_tool?: boolean;
  is_enabled?: boolean;
  read_only_hint?: boolean;
}

function sameMember(a: SetMember, b: SetMember) {
  return a.mcp_server_id === b.mcp_server_id && a.tool_name === b.tool_name;
}

@customElement('tool-sets-panel')
export class ToolSetsPanel extends LitElement {
  @property({ attribute: false }) tools: CatalogueTool[] = [];
  @property({ attribute: false }) servers: { id: string; name: string }[] = [];
  @state() private sets: ToolSet[] | null = null;
  @state() private draft: SetInput | null = null;
  @state() private editing = '';
  @state() private query = '';
  @state() private page = 0;
  @state() private busy = false;
  @state() private error = '';
  @state() private connect = '';
  @state() private assigning: ToolSet | null = null;
  @state() private callers: Caller[] = [];
  @state() private callerSearch = '';

  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: block;
        font-size: var(--console-text-body, 0.875rem);
      }
      header,
      footer,
      .actions,
      .pager {
        display: flex;
        align-items: center;
        gap: 0.5rem;
      }
      header,
      .pager {
        justify-content: space-between;
      }
      h2 {
        font-size: 1.05rem;
      }
      table {
        border-collapse: collapse;
        width: 100%;
        margin-top: 0.75rem;
      }
      td,
      th {
        text-align: left;
        padding: 0.6rem 0.5rem;
        border-bottom: 1px solid var(--console-hairline);
      }
      small,
      .meta {
        color: var(--console-meta-color);
      }
      small {
        display: block;
      }
      sl-dialog {
        --width: 38rem;
      }
      form {
        display: grid;
        gap: 0.75rem;
      }
      .choices {
        height: 13rem;
        overflow: auto;
        border-block: 1px solid var(--console-hairline);
      }
      .choice {
        display: flex;
        align-items: center;
        gap: 0.5rem;
      }
      .choice label {
        flex: 1;
      }
      select {
        font: inherit;
        background: var(--sl-input-background-color);
        color: var(--sl-input-color);
      }
      .choices label {
        display: flex;
        align-items: center;
        gap: 0.5rem;
        padding: 0.3rem;
        cursor: pointer;
      }
      .choices small {
        margin-inline-start: auto;
      }
      [role='alert'] {
        color: var(--sl-color-danger-600);
      }
      @media (max-width: 640px) {
        .list {
          overflow-x: auto;
        }
        .actions {
          flex-wrap: wrap;
        }
      }
    `,
  ];
  connectedCallback() {
    super.connectedCallback();
    void this.load();
  }
  private async load() {
    try {
      this.sets = await toolSetRequest<ToolSet[]>();
    } catch (error) {
      this.error = (error as Error).message;
    }
  }
  private edit(set?: ToolSet) {
    this.error = '';
    this.editing = set?.id || '';
    this.query = '';
    this.page = 0;
    this.draft = set
      ? { ...set, members: [...set.members] }
      : {
          name: '',
          slug: '',
          description: '',
          enabled: true,
          include_builtins: true,
          members: [],
        };
  }
  private change(patch: Partial<SetInput>) {
    if (this.draft) this.draft = { ...this.draft, ...patch };
  }
  private async save() {
    if (!this.draft || this.busy) return;
    this.busy = true;
    this.error = '';
    try {
      await toolSetRequest(
        this.editing ? '/' + this.editing : '',
        this.editing ? 'PUT' : 'POST',
        this.draft
      );
      this.draft = null;
      await this.load();
    } catch (error) {
      this.error = (error as Error).message;
    } finally {
      this.busy = false;
    }
  }
  private async deleteSet(set: ToolSet) {
    if (
      !(await confirmDialog({
        title: 'Delete tool set?',
        message: `Remove ${set.name} and its endpoint?`,
        confirmLabel: 'Delete',
        variant: 'danger',
      }))
    )
      return;
    try {
      await toolSetRequest('/' + set.id, 'DELETE');
      this.error = '';
      await this.load();
    } catch (error) {
      this.error = (error as Error).message;
    }
  }
  private async openAssignments(set: ToolSet) {
    this.assigning = set;
    this.callerSearch = '';
    this.callers = [];
    this.error = '';
    try {
      this.callers = await toolSetRequest<Caller[]>('/callers', 'GET');
    } catch (error) {
      this.error = (error as Error).message;
    }
  }

  private async assign(caller: Caller) {
    if (!this.assigning || this.busy) return;
    this.error = '';
    const id =
      caller.tool_set_id === this.assigning.id ? null : this.assigning.id;
    this.busy = true;
    try {
      await toolSetRequest(bindingPath(caller), 'PUT', { tool_set_id: id });
      this.callers = this.callers.map((c) =>
        c === caller ? { ...c, tool_set_id: id } : c
      );
      await this.load();
    } catch (error) {
      this.error = (error as Error).message;
    } finally {
      this.busy = false;
    }
  }

  private assignmentDialog() {
    const set = this.assigning;
    if (!set) return nothing;
    const kinds = {
      users: 'Member',
      teams: 'Team',
      agents: 'Agent',
      keys: 'API key',
      clients: 'Sign-in client',
    };
    const visible = this.callers.filter((c) =>
      (c.name + ' ' + kinds[c.kind])
        .toLowerCase()
        .includes(this.callerSearch.toLowerCase())
    );
    return html`<sl-dialog
      open
      label="Who uses this set"
      @sl-request-close=${() => (this.assigning = null)}
    >
      <p>
        Assignments to ${set.name} limit calls on every MCP endpoint. When
        several sets apply, callers need access in each one.
      </p>
      <sl-input
        label="Find a caller"
        @sl-input=${(e: Event) => (this.callerSearch = (e.target as HTMLInputElement).value)}
      ></sl-input>
      <table>
        <thead>
          <tr>
            <th>Caller</th>
            <th>Assigned set</th>
            <th>Action</th>
          </tr>
        </thead>
        <tbody>
          ${visible.map(
            (c) =>
              html`<tr>
                <td>${c.name}<small>${kinds[c.kind]}</small></td>
                <td>
                  ${this.sets?.find((s) => s.id === c.tool_set_id)?.name ?? 'None'}
                </td>
                <td>
                  <sl-button
                    size="small"
                    ?disabled=${this.busy}
                    @click=${() => this.assign(c)}
                    >${c.tool_set_id === set.id ? 'Remove' : c.tool_set_id ? 'Reassign' : 'Assign'}</sl-button
                  >
                </td>
              </tr>`
          )}
        </tbody>
      </table>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
    </sl-dialog>`;
  }

  private toolCount(set: ToolSet): number {
    if (!set.enabled) return 0;
    return this.tools.filter((tool) => {
      if (tool.missing_tool || !tool.is_enabled) return false;
      if (set.read_only && !tool.read_only_hint) return false;
      if (
        set.rules?.some(
          (r) =>
            r.decision === 'deny' &&
            r.mcp_server_id === (tool.source_id ?? null) &&
            r.tool_name === (tool.upstream_name ?? tool.name)
        )
      )
        return false;
      if (tool.source === 'builtin') {
        return (
          set.include_builtins ||
          set.members.some(
            (m) => m.mcp_server_id === null && m.tool_name === tool.name
          )
        );
      }
      return (
        tool.source === 'mcp' &&
        set.members.some(
          (m) =>
            m.mcp_server_id === tool.source_id &&
            (m.tool_name === null || m.tool_name === tool.upstream_name)
        )
      );
    }).length;
  }
  private choices(): Choice[] {
    const choices: Choice[] = this.servers.map((server) => ({
      label: server.name,
      group: 'Whole server',
      mcp_server_id: server.id,
      tool_name: null,
    }));
    for (const tool of this.tools) {
      if (tool.source === 'builtin')
        choices.push({
          label: tool.name,
          group: 'Built-in',
          mcp_server_id: null,
          tool_name: tool.name,
        });
      if (
        tool.source === 'mcp' &&
        tool.source_id &&
        tool.upstream_name &&
        !tool.missing_tool
      )
        choices.push({
          label: tool.name,
          group: tool.source_name || '',
          mcp_server_id: tool.source_id,
          tool_name: tool.upstream_name,
        });
    }
    const query = this.query.trim().toLowerCase();
    return choices.filter((row) =>
      (row.label + ' ' + row.group).toLowerCase().includes(query)
    );
  }
  private choice(row: Choice, draft: SetInput) {
    const identity = {
      mcp_server_id: row.mcp_server_id,
      tool_name: row.tool_name,
    };
    const selected = draft.members.some((m) => sameMember(m, row));
    const included =
      selected ||
      (row.mcp_server_id === null
        ? draft.include_builtins
        : draft.members.some(
            (m) => m.mcp_server_id === row.mcp_server_id && m.tool_name === null
          ));
    const rules = draft.rules ?? [];
    const current = rules.find((r) => sameMember(r, row));
    return html`<div class="choice">
      <label
        ><input
          type="checkbox"
          .checked=${selected}
          @change=${() => this.change({ members: selected ? draft.members.filter((m) => !sameMember(m, row)) : [...draft.members, identity] })}
        />
        ${row.label}<small>${row.group}</small></label
      >
      ${
        row.tool_name && (included || current)
          ? html`<select
              aria-label=${'Decision for ' + row.label}
              @change=${(e: Event) => {
                const value = (e.target as HTMLSelectElement).value as
                  SetRule['decision'] | '';
                this.change({
                  rules: [
                    ...rules.filter((r) => !sameMember(r, row)),
                    ...(value ? [{ ...identity, decision: value }] : []),
                  ],
                });
              }}
            >
              ${[
                ['', 'Account rules'],
                ['allow', 'Allow within set'],
                ['deny', 'Deny'],
                ['require_approval', 'Require approval'],
              ].map(
                ([value, label]) =>
                  html`<option
                    value=${value}
                    ?selected=${value === (current?.decision ?? '')}
                  >
                    ${label}
                  </option>`
              )}
            </select>`
          : nothing
      }
    </div>`;
  }

  private editor() {
    const draft = this.draft;
    if (!draft) return nothing;
    const choices = this.choices(),
      offset = this.page * 40;
    const text = (event: Event) => (event.target as HTMLInputElement).value;
    const checked = (event: Event) =>
      (event.target as HTMLInputElement).checked;
    return html`<sl-dialog
      open
      label=${this.editing ? 'Edit tool set' : 'Create tool set'}
      @sl-request-close=${(e: Event) => {
        if (this.busy) e.preventDefault();
        else this.draft = null;
      }}
    >
      <form
        @submit=${(e: Event) => {
          e.preventDefault();
          void this.save();
        }}
      >
        <sl-input
          label="Name"
          required
          maxlength="100"
          .value=${draft.name}
          @sl-input=${(e: Event) => {
            const name = text(e);
            this.change({
              name,
              ...(!this.editing &&
              (!draft.slug || draft.slug === this.slug(draft.name))
                ? { slug: this.slug(name) }
                : {}),
            });
          }}
        ></sl-input>
        <sl-input
          label="Endpoint slug"
          required
          maxlength="80"
          pattern="[a-z0-9]+(-[a-z0-9]+)*"
          .value=${draft.slug}
          @sl-input=${(e: Event) => this.change({ slug: text(e) })}
        ></sl-input>
        <sl-input
          label="Description"
          .value=${draft.description}
          @sl-input=${(e: Event) => this.change({ description: text(e) })}
        ></sl-input>
        <sl-checkbox
          .checked=${draft.enabled}
          @sl-change=${(e: Event) => this.change({ enabled: checked(e) })}
          >Enable this set</sl-checkbox
        >
        <sl-checkbox
          .checked=${draft.include_builtins}
          @sl-change=${(e: Event) => this.change({ include_builtins: checked(e) })}
          >Include all enabled built-in tools</sl-checkbox
        >
        <sl-checkbox
          .checked=${draft.read_only ?? false}
          @sl-change=${(e: Event) => this.change({ read_only: checked(e) })}
        >
          Read-only · require a server read-only hint
        </sl-checkbox>
        <sl-input
          label="Search servers and tools"
          clearable
          .value=${this.query}
          @sl-input=${(e: Event) => {
            this.query = text(e);
            this.page = 0;
          }}
        ></sl-input>
        <div class="choices">
          ${choices.slice(offset, offset + 40).map((row) => this.choice(row, draft))}
        </div>
        <div class="pager">
          <span aria-live="polite"
            >${choices.length ? offset + 1 : 0}–${Math.min(offset + 40, choices.length)}
            of ${choices.length}</span
          >
          <div>
            <sl-button
              size="small"
              ?disabled=${!this.page}
              @click=${() => this.page--}
              >Previous</sl-button
            ><sl-button
              size="small"
              ?disabled=${offset + 40 >= choices.length}
              @click=${() => this.page++}
              >Next</sl-button
            >
          </div>
        </div>
        ${this.error ? html`<div role="alert">${this.error}</div>` : nothing}
        <footer>
          <sl-button type="submit" variant="primary" ?loading=${this.busy}
            >Save set</sl-button
          ><sl-button ?disabled=${this.busy} @click=${() => (this.draft = null)}
            >Cancel</sl-button
          >
        </footer>
      </form></sl-dialog
    >`;
  }
  private slug(name: string) {
    return name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-|-$/g, '');
  }
  render() {
    return html`<header>
        <h2>Tool sets</h2>
        <sl-button size="small" variant="primary" @click=${() => this.edit()}
          >Create tool set</sl-button
        >
      </header>
      <p>
        A tool set groups tools from selected servers and can add its own rules.
        A support group might read issues and reply. An investigation group
        might read issues and search other servers with writes blocked. Only an
        assignment is a hard limit.
      </p>
      ${this.error && !this.draft ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        this.sets?.length
          ? html`<div class="list">
              <table>
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Whole servers</th>
                    <th>Enabled tools</th>
                    <th>Bound callers</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  ${this.sets.map(
                    (set) =>
                      html`<tr>
                        <td>
                          ${set.name}<small
                            >${set.enabled ? set.description : 'Disabled'}</small
                          >
                        </td>
                        <td>
                          ${set.members.filter((m) => m.tool_name === null).length}
                        </td>
                        <td>${this.toolCount(set)}</td>
                        <td title=${set.bound_callers.join(', ')}>
                          <sl-button
                            size="small"
                            @click=${() => this.openAssignments(set)}
                            >Who uses this set
                            (${set.bound_callers.length})</sl-button
                          >
                        </td>
                        <td>
                          <div class="actions">
                            <sl-button
                              size="small"
                              @click=${() => (this.connect = set.slug)}
                              >Connect an agent</sl-button
                            ><sl-button
                              size="small"
                              @click=${() => this.edit(set)}
                              >Edit</sl-button
                            ><sl-button
                              size="small"
                              @click=${() => this.deleteSet(set)}
                              >Delete</sl-button
                            >
                          </div>
                        </td>
                      </tr>`
                  )}
                </tbody>
              </table>
            </div>`
          : this.sets
            ? html`<p>
                No tool sets yet. Create a set, choose its tools, then assign
                the people or agents who should use it.
              </p>`
            : nothing
      }
      ${this.assignmentDialog()}${this.editor()}${this.connect ? html`<mcp-setup-dialog open .setSlug=${this.connect} @close=${() => (this.connect = '')}></mcp-setup-dialog>` : nothing}`;
  }
}
