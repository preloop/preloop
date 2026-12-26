import { selectArrowStyles } from '../styles/page-frame';
import { disclose } from '../console-motion';
import { toolLabel } from '../utils/tool-label';
import { Router } from '../router';
import { isNewConsole } from '../utils/console-preferences';
import {
  isApprovalPoller,
  scopeDecisions,
  type GrantTool,
} from '../services/grant-access';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  toolSetRequest,
  ToolSetRequestError,
  type SetInput,
  type SetMember,
  type ToolSet,
  type SetRule,
  type Caller,
  bindingPath,
} from '../services/tool-sets';
import { ruleActionLabel } from '../utils/rule-actions';
import type { ToolSummary } from '../api';
import { consoleDialogStyles } from '../styles/console-dialog';
import { confirmDialog } from './confirm-dialog';
import { type McpMode, mcpModeSelector, mcpEndpoint } from './mcp-discovery';
import './grant-access-wizard';
import './console-windowed-list';
import './tool-set-directory';
import type { ConsoleSession } from '../console-session';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';

interface Choice extends SetMember {
  label: string;
  group: string;
  tool?: CatalogueTool;
}
interface CatalogueTool extends GrantTool {
  name: string;
  source: string;
  source_id?: string | null;
  upstream_name?: string | null;
  source_name?: string;
  missing_tool?: boolean;
  is_enabled?: boolean;
  read_only_hint?: boolean;
  access_rules?: ToolSummary['access_rules'];
  approval_workflow_id?: string | null;
}

function sameMember(a: SetMember, b: SetMember) {
  return a.mcp_server_id === b.mcp_server_id && a.tool_name === b.tool_name;
}

/** Keep an unavailable selection distinct from the account endpoint. */
export function selectedSetBlocker(set: ToolSet | null): string {
  return set && (!set.enabled || !set.id || !set.slug)
    ? 'Enable this tool set and save a valid slug before connecting an agent.'
    : '';
}

@customElement('tool-sets-panel')
export class ToolSetsPanel extends LitElement {
  @property({ attribute: false }) session?: ConsoleSession;
  @property() address = '';
  /** Embed only the new-set dialog when another form owns the selection. */
  @property({ type: Boolean, attribute: 'create-only' }) createOnly = false;
  @property({ attribute: false }) tools: CatalogueTool[] = [];
  @property({ attribute: false }) servers: { id: string; name: string }[] = [];
  @property({ type: Boolean }) setupBlocked = false;
  private listGeneration = 0;
  @state() private sets: ToolSet[] | null = null;
  @state() private draft: SetInput | null = null;
  @state() private editing = '';
  @state() private query = '';
  @state() private page = 0;
  @state() private busy = false;
  @state() private error = '';
  @state() private mcpMode: McpMode = 'native';
  @state() private selected: ToolSet | null = null;
  @state() private creating = false;
  @state() private showIntroduction = false;
  @state() private dirty = false;
  @state() private assigning: ToolSet | null = null;
  @state() private callers: Caller[] = [];
  @state() private callerSearch = '';
  @state() private granting = false;

  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: block;
        font-size: var(--console-text-body, 0.875rem);
      }
      .set-picker {
        min-width: 0;
        flex: 1;
      }
      .set-picker sl-button[variant='text'] {
        min-width: 0;
      }
      .set-picker sl-button[variant='text']::part(label) {
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .set-picker summary {
        cursor: pointer;
        overflow-wrap: anywhere;
        padding-block: var(--sl-spacing-small);
      }
      .set-picker[open] {
        flex-basis: 100%;
      }
      header:has(.set-picker) {
        flex-wrap: wrap;
      }
      .endpoint,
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
      .endpoint {
        flex-wrap: wrap;
        margin-block: var(--sl-spacing-medium);
      }
      .endpoint code {
        overflow-wrap: anywhere;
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
      header {
        flex-wrap: wrap;
        padding-block: 0.5rem;
      }
      header label {
        display: flex;
        align-items: center;
        gap: 0.6rem;
        font-weight: 600;
      }
      header select,
      .choice select {
        border: 1px solid var(--sl-input-border-color);
        padding: 0.45rem 0.65rem;
        border-radius: 4px;
        ${selectArrowStyles}
      }
      /* As in every dialog: Cancel, then the action, at the right edge. */
      sl-dialog footer {
        justify-content: flex-end;
      }
      .catalogue {
        display: grid;
        gap: 0.75rem;
      }
      .catalogue .choices {
        height: auto;
        max-height: 34rem;
      }
      .choice {
        padding: 0.25rem 0.4rem;
        border-bottom: 1px solid var(--console-hairline);
        flex-wrap: wrap;
      }
      .choice label {
        min-width: 12rem;
        overflow-wrap: anywhere;
      }
      .choice select {
        max-width: 100%;
      }
      .choice .inherited {
        flex-basis: 100%;
        margin-left: 1.65rem;
      }
      [role='alert'] {
        color: var(--sl-color-danger-600);
      }
      .about-tool-sets,
      .grant-access-inline {
        display: none;
      }
      @media (max-width: 640px) {
        header {
          padding-block: 0.25rem;
        }
        .about-tool-sets,
        .grant-access-inline {
          display: inline-block;
        }
        /* Keep the phone header on one row; the action moves into About. */
        .grant-access {
          display: none;
        }
        .introduction:not(.expanded) {
          display: none;
        }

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
    if (this.createOnly) {
      this.edit();
      this.creating = true;
      return;
    }
    if (this.session?.enabled) return;
    // `/console/tools?setup=access` lands here with the wizard already open.
    this.granting =
      new URLSearchParams(window.location.search).get('setup') === 'access';
    void this.load();
  }
  private async load() {
    const generation = ++this.listGeneration;
    try {
      const sets = await toolSetRequest<ToolSet[]>();
      if (generation === this.listGeneration) this.refreshSets(sets);
    } catch (error) {
      if (generation !== this.listGeneration) return;
      if (error instanceof ToolSetRequestError && error.status === 403) return;
      this.error = (error as Error).message;
    }
  }

  /** Update the saved choices without replacing an unchanged editor draft. */
  refreshSets(sets: ToolSet[]): void {
    ++this.listGeneration;
    this.sets = sets;
    if (!this.selected) return;
    const saved = sets.find((set) => set.id === this.selected?.id);
    if (!saved || saved.slug !== this.selected.slug) {
      this.forgetSelection();
    } else if (JSON.stringify(saved) !== JSON.stringify(this.selected)) {
      if (this.dirty) {
        this.selected = saved;
        this.dispatchEvent(
          new CustomEvent('tool-set-changed', { detail: saved })
        );
      } else this.selectToolSet(saved);
    }
  }

  private forgetSelection(): void {
    this.assigning = null;
    this.selectToolSet(null);
    this.dispatchEvent(new CustomEvent('tool-set-unavailable'));
  }

  private edit(set?: ToolSet) {
    this.error = '';
    this.editing = set?.id || '';
    this.dirty = false;
    this.query = '';
    this.page = 0;
    this.draft = set
      ? { ...set, members: [...set.members] }
      : {
          name: '',
          slug: '',
          description: '',
          enabled: true,
          include_builtins: false,
          members: [],
        };
  }
  private change(patch: Partial<SetInput>) {
    if (this.draft) {
      this.draft = { ...this.draft, ...patch };
      this.dirty = true;
    }
  }
  private selectToolSet(toolSet: ToolSet | null) {
    if (
      this.selected?.id !== toolSet?.id ||
      this.selected?.slug !== toolSet?.slug ||
      !toolSet?.enabled
    )
      this.mcpMode = 'native';
    this.selected = toolSet;
    this.creating = false;
    if (toolSet) this.edit(toolSet);
    else {
      this.draft = null;
      this.dirty = false;
    }
    this.dispatchEvent(
      new CustomEvent('tool-set-changed', { detail: toolSet })
    );
  }

  private async switchToolSet(event: Event) {
    const select = event.target as HTMLSelectElement;
    const value = select.value;
    select.value = this.selected?.id ?? '';
    await this.chooseSet(value);
  }

  private async chooseSet(value: string): Promise<void> {
    if (this.busy || !this.sets) return;
    if (
      this.dirty &&
      !(await confirmDialog({
        title: 'Discard unsaved changes?',
        message: 'Your tool set has unsaved changes.',
        confirmLabel: 'Discard changes',
      }))
    )
      return;
    const picker =
      this.renderRoot.querySelector<HTMLDetailsElement>('.set-picker');
    if (picker) picker.open = false;
    if (value === '+') {
      this.edit();
      this.creating = true;
    } else {
      this.selectToolSet(this.sets?.find((set) => set.id === value) ?? null);
    }
  }

  private async save() {
    if (!this.draft || this.busy) return;
    this.busy = true;
    this.error = '';
    try {
      const saved = await toolSetRequest<ToolSet>(
        this.editing ? '/' + this.editing : '',
        this.editing ? 'PUT' : 'POST',
        this.draft
      );
      if (this.createOnly) {
        this.dispatchEvent(
          new CustomEvent('tool-set-created', { detail: saved })
        );
        return;
      }
      this.selectToolSet(saved);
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
      this.forgetSelection();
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
    if (isNewConsole() && caller.kind !== 'keys' && caller.kind !== 'clients') {
      const query = new URLSearchParams({
        give: caller.id,
        kind: caller.kind,
        set: id ?? 'clear',
      });
      Router.go('/console/people/access?' + query);
      return;
    }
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
      label="Who uses this tool set"
      @sl-request-close=${() => (this.assigning = null)}
    >
      <p>
        Assignments to ${set.name} limit calls on every MCP endpoint. When
        several tool sets apply, callers need access in each one.
      </p>
      <sl-input
        label="Find a caller"
        @sl-input=${(e: Event) => (this.callerSearch = (e.target as HTMLInputElement).value)}
      ></sl-input>
      <table>
        <thead>
          <tr>
            <th>Caller</th>
            <th>Assigned tool set</th>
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

  private grantDialog() {
    if (!this.granting || !this.sets) return nothing;
    return html`<grant-access-wizard
      .tools=${this.tools}
      .servers=${this.servers}
      .sets=${this.sets}
      .initialSetId=${this.selected?.id ?? ''}
      @grant-access-closed=${(e: CustomEvent<{ applied: boolean }>) => {
        this.granting = false;
        if (e.detail.applied) void this.load();
      }}
    ></grant-access-wizard>`;
  }

  private toolCount(set: ToolSet): number {
    return this.preview(set).filter((row) => row.included).length;
  }
  private preview(set: SetInput) {
    return scopeDecisions(set, this.tools).filter(
      (row) => row.source !== 'Not selected'
    );
  }
  private choices(): Choice[] {
    const groups = new Map<string, Choice[]>();
    const builtins: Choice[] = [];
    for (const tool of this.tools) {
      if (tool.source === 'builtin') {
        if (isApprovalPoller(tool)) continue;
        builtins.push({
          tool,
          label: toolLabel(tool),
          group: 'Built-in',
          mcp_server_id: null,
          tool_name: tool.name,
        });
      } else if (
        tool.source === 'mcp' &&
        tool.source_id &&
        tool.upstream_name &&
        !tool.missing_tool
      ) {
        const rows = groups.get(tool.source_id) ?? [];
        rows.push({
          tool,
          label: toolLabel(tool),
          group: tool.source_name || '',
          mcp_server_id: tool.source_id,
          tool_name: tool.upstream_name,
        });
        groups.set(tool.source_id, rows);
      }
    }
    const choices: Choice[] = [];
    for (const server of this.servers) {
      choices.push(
        {
          label: server.name,
          group: 'Whole server',
          mcp_server_id: server.id,
          tool_name: null,
        },
        ...(groups.get(server.id) ?? [])
      );
      groups.delete(server.id);
    }
    for (const rows of groups.values()) choices.push(...rows);
    choices.push(...builtins);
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
    const blocked =
      !!row.tool &&
      (row.tool.is_enabled === false ||
        (draft.read_only &&
          row.tool.read_only_hint !== true &&
          !row.tool.code_inspection));
    const whole =
      row.tool_name !== null &&
      (row.mcp_server_id === null
        ? draft.include_builtins
        : draft.members.some(
            (m) => m.mcp_server_id === row.mcp_server_id && !m.tool_name
          ));
    const inherited =
      row.tool?.access_rules
        ?.filter((rule) => rule.is_enabled)
        .map((rule) =>
          [
            ruleActionLabel(rule.action),
            rule.condition_expression,
            rule.description,
          ]
            .filter(Boolean)
            .join(' · ')
        ) ?? [];
    if (row.tool?.approval_workflow_id) inherited.push('Approval route');
    return html`<div class="choice">
      <label
        ><input
          type="checkbox"
          .checked=${!!included && !blocked && current?.decision !== 'deny'}
          ?disabled=${blocked || this.busy}
          @change=${(e: Event) => {
            const on = (e.target as HTMLInputElement).checked;
            const members = draft.members.filter((m) =>
              row.tool_name === null
                ? m.mcp_server_id !== row.mcp_server_id
                : !sameMember(m, row)
            );
            if (on && !whole) members.push(identity);
            const nextRules = rules.filter((r) => !sameMember(r, row));
            if (!on && whole)
              nextRules.push({
                ...identity,
                tool_name: row.tool_name!,
                decision: 'deny',
              });
            if (on && current && current.decision !== 'deny')
              nextRules.push(current);
            this.change({ members, rules: nextRules });
          }}
        />${row.label}<small
          >${row.group}${blocked ? (row.tool?.is_enabled === false ? ' · Disabled in All tools' : ' · No read-only hint') : ''}</small
        ></label
      >
      ${
        row.tool_name && !blocked && (included || current)
          ? html`<select
              aria-label=${'Decision for ' + row.label}
              @change=${(e: Event) => {
                const value = (e.target as HTMLSelectElement).value as
                  SetRule['decision'] | NonNullable<SetRule['preset']> | '';
                const rule: SetRule | null =
                  value === 'code_writes' || value === 'code_no_delete'
                    ? {
                        ...identity,
                        decision: 'require_approval',
                        preset: value,
                      }
                    : value === 'treat_as_read'
                      ? { ...identity, decision: 'allow', preset: value }
                      : value
                        ? { ...identity, decision: value }
                        : null;
                this.change({
                  rules: [
                    ...rules.filter((r) => !sameMember(r, row)),
                    ...(rule ? [rule] : []),
                  ],
                });
              }}
            >
              ${[
                ['', 'Inherit from All tools'],
                ['allow', 'Allow within tool set'],
                ['deny', 'Deny'],
                [
                  'require_approval',
                  row.tool?.free_form_code
                    ? 'Every call needs approval'
                    : 'Require approval',
                ],
                ...(current?.preset === 'treat_as_read'
                  ? [['treat_as_read', 'Treat as read']]
                  : []),
                ...(row.tool?.free_form_code || row.tool?.code_inspection
                  ? [
                      ['code_writes', 'Reads run, writes need approval'],
                      ['code_no_delete', 'Deny deletes, approve other writes'],
                    ]
                  : []),
              ].map(
                ([value, label]) =>
                  html`<option
                    value=${value}
                    .selected=${value === (current?.preset ?? current?.decision ?? '')}
                  >
                    ${label}
                  </option>`
              )}
            </select>`
          : nothing
      }
      ${row.tool?.code_inspection ? html`<small>Code inspection active</small>` : row.tool?.free_form_code ? html`<small>Configure code inspection on this tool to distinguish reads and deletes. Until then, code presets require approval for every call.</small>` : nothing}
      ${row.tool ? html`<small class="inherited">Inherited from All tools · ${inherited.length ? inherited.join(' / ') : 'Account defaults'}</small>` : nothing}
    </div>`;
  }

  /** A dialog mounted open does not receive Shoelace's initial focus event. */
  focusCreationName(): void {
    const dialog = this.renderRoot.querySelector('sl-dialog');
    if (this.createOnly && dialog?.open && dialog.modal.isActive())
      dialog.querySelector<HTMLElement>('sl-input[label="Name"]')?.focus();
  }

  /** Finish dismissing the nested dialog before its owner restores focus. */
  async hideCreationDialog(): Promise<void> {
    const dialog = this.renderRoot.querySelector('sl-dialog');
    if (!this.createOnly || !dialog?.open) return;
    dialog.inert = true;
    await dialog.hide();
  }

  private cancelCreation(): void {
    if (this.createOnly) this.dispatchEvent(new CustomEvent('tool-set-cancel'));
    else this.selectToolSet(this.selected);
  }

  private editor() {
    const draft = this.draft;
    if (!draft) return nothing;
    const preview = this.preview(draft);
    const excluded = preview.filter((row) => !row.included);
    const count = preview.length - excluded.length;
    const choices = this.choices(),
      offset = this.page * 40;
    const text = (event: Event) => (event.target as HTMLInputElement).value;
    const checked = (event: Event) =>
      (event.target as HTMLInputElement).checked;
    const content = html` <form
      @submit=${(e: Event) => {
        e.preventDefault();
        void this.save();
      }}
    >
      ${disclose(
        this.creating,
        () => html`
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
        `
      )}
      <details>
        <summary>Tool set settings</summary>
        ${
          !this.creating
            ? html`<sl-input
                label="Name"
                required
                maxlength="100"
                .value=${draft.name}
                @sl-input=${(e: Event) => this.change({ name: text(e) })}
              ></sl-input>`
            : nothing
        }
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
          >Enable this tool set</sl-checkbox
        >
        <sl-checkbox
          .checked=${draft.include_builtins}
          @sl-change=${(e: Event) => this.change({ include_builtins: checked(e) })}
          >Include all enabled built-in tools</sl-checkbox
        >
      </details>
      <sl-checkbox
        .checked=${draft.read_only ?? false}
        @sl-change=${(e: Event) => this.change({ read_only: checked(e), approve_changes: false })}
      >
        Read-only · require a server read-only hint
      </sl-checkbox>
      <sl-checkbox
        .checked=${draft.approve_changes ?? false}
        @sl-change=${(e: Event) => this.change({ approve_changes: checked(e), read_only: false })}
        >Reads run, changes need approval</sl-checkbox
      >
      <p role="status">
        ${count} ${count === 1 ? 'tool remains' : 'tools remain'} ·
        ${excluded.length} excluded. Callers can also check their own approvals.
      </p>
      ${draft.read_only || draft.approve_changes ? html`<p>Configured code inspection allows verified reads. Other code ${draft.read_only ? 'is blocked' : 'needs approval'}. Account rules still apply.</p>` : nothing}
      ${
        excluded.length
          ? html`<details>
              <summary>Excluded tools (${excluded.length})</summary>
              ${excluded.map((row) => html`<div>${row.server} · ${row.tool} — ${row.source === 'Strict read-only excludes writes' ? 'No read-only hint or configured code inspection' : row.source}</div>`)}
            </details>`
          : nothing
      }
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
        ${this.creating ? html`<sl-button ?disabled=${this.busy} @click=${this.cancelCreation}>Cancel</sl-button>` : nothing}
        <sl-button
          type="submit"
          variant="primary"
          ?loading=${this.busy}
          ?disabled=${!this.dirty || !draft.slug || !draft.name.trim()}
          >${this.creating ? 'Create tool set' : 'Save changes'}</sl-button
        >
      </footer>
    </form>`;
    return this.creating
      ? html`<sl-dialog
          open
          label="New tool set"
          @sl-request-close=${(e: Event) => {
            if (this.busy) e.preventDefault();
            else this.cancelCreation();
          }}
        >
          ${content}</sl-dialog
        >`
      : html`<section class="catalogue" aria-label="Tool set tools and rules">
          ${content}
        </section>`;
  }
  private slug(name: string) {
    return name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-|-$/g, '');
  }
  render() {
    if (this.createOnly) return this.editor();
    if (this.session?.enabled)
      return html`<tool-set-directory
        .session=${this.session}
        .address=${this.address}
      ></tool-set-directory>`;
    const selected = this.selected;
    const url =
      selected && !this.setupBlocked && !selectedSetBlocker(selected)
        ? mcpEndpoint(selected.slug, this.mcpMode)
        : '';
    return html`<header>
        ${
          isNewConsole()
            ? html`<details class="set-picker">
                <summary>Tool set · ${selected?.name || 'All tools'}</summary>
                <sl-button
                  size="small"
                  ?disabled=${this.busy || !this.sets}
                  @click=${() => this.chooseSet('')}
                  >All tools</sl-button
                >
                <sl-button
                  size="small"
                  ?disabled=${this.busy || !this.sets}
                  @click=${() => this.chooseSet('+')}
                  >New tool set</sl-button
                >
                <console-windowed-list
                  embedded
                  label="Tool sets"
                  .loading=${!this.sets && !this.error}
                  .rows=${this.sets || []}
                  .present=${(set: ToolSet) => ({
                    id: set.id,
                    name: set.name,
                    href: '',
                    facts: [],
                    content: html`<div
                      style="display:flex;align-items:center;justify-content:space-between;gap:var(--sl-spacing-small)"
                    >
                      <sl-button
                        size="small"
                        variant="text"
                        ?disabled=${this.busy}
                        @click=${() => this.chooseSet(set.id)}
                        >${set.name}</sl-button
                      >
                      <sl-button
                        size="small"
                        ?disabled=${this.busy || !set.enabled}
                        href=${'/console/people/access?give=&set=' + set.id}
                        >Assign</sl-button
                      >
                    </div>`,
                  })}
                ></console-windowed-list>
              </details>`
            : html`
                <label
                  >Tool set:
                  <select
                    aria-label="Tool set"
                    ?disabled=${this.busy || !this.sets}
                    @change=${this.switchToolSet}
                  >
                    <option value="" .selected=${!selected}>All tools</option>
                    ${this.sets?.map((set) => html`<option value=${set.id} .selected=${set.id === selected?.id}>${set.name}</option>`)}
                    <option value="+">+ New tool set</option>
                  </select></label
                >
              `
        }
        <sl-button
          class="about-tool-sets"
          size="small"
          aria-controls="tool-set-introduction"
          aria-expanded=${this.showIntroduction}
          @click=${() => (this.showIntroduction = !this.showIntroduction)}
          >About tool sets</sl-button
        >
        <sl-button
          class="grant-access"
          size="small"
          variant="primary"
          ?disabled=${!this.sets}
          @click=${() => (this.granting = true)}
          >Grant access</sl-button
        >
        ${
          selected
            ? html`<div class="actions">
                ${isNewConsole() ? html`<sl-button size="small" href=${'/console/people/access?give=&set=' + selected.id}>Assign</sl-button>` : nothing}
                <sl-button
                  size="small"
                  @click=${() => this.openAssignments(selected)}
                  >Who uses this tool set</sl-button
                >
                <sl-button size="small" @click=${() => this.deleteSet(selected)}
                  >Delete tool set</sl-button
                >
              </div>`
            : nothing
        }
      </header>
      <div
        id="tool-set-introduction"
        class="introduction ${this.showIntroduction ? 'expanded' : ''}"
      >
        <p>
          A tool set groups tools from selected servers and can add its own
          rules. A support tool set can read issues and reply. An investigation
          tool set can read issues and search other servers while blocking
          writes. Only an assignment is a hard limit.
        </p>
        <sl-button
          class="grant-access-inline"
          size="small"
          variant="primary"
          ?disabled=${!this.sets}
          @click=${() => (this.granting = true)}
          >Grant access</sl-button
        >
        ${!this.sets?.length && this.sets ? html`<p>All tools connects to your account endpoint. Choose <strong>+ New tool set</strong> to give a group its own tools and rules.</p>` : nothing}
      </div>
      ${this.error && !this.draft && !this.assigning ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        selected && !this.creating
          ? html`<h2>${selected.name}</h2>
              <p>
                Saved · ${this.toolCount(selected)} enabled tools ·
                ${selected.enabled ? 'Enabled' : 'Disabled'}
              </p>
              ${
                url
                  ? html`<div class="endpoint">
                      <strong>MCP URL</strong>
                      <code>${url}</code>
                      <sl-copy-button
                        .value=${url}
                        copy-label="Copy MCP URL"
                      ></sl-copy-button>
                      ${mcpModeSelector(this.mcpMode, (mode) => (this.mcpMode = mode))}
                    </div>`
                  : selectedSetBlocker(selected)
                    ? html`<p>${selectedSetBlocker(selected)}</p>`
                    : nothing
              }`
          : nothing
      }
      ${this.editor()}${this.assignmentDialog()}${this.grantDialog()}`;
  }
}
