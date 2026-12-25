import { accessChanged, accessRead } from '../services/people-access';
import { currentConsoleSession, type ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { DirectoryError, invalidateTools, request } from './tool-directory';
import type { AllowsState } from './what-this-allows';
import './what-this-allows';
import { isNewConsole } from '../utils/console-preferences';
import { LitElement, html, css, nothing, type TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { getRoles, getTeams, reviewedWriteCurrent } from '../api';
import type { Role, Team } from '../types';
import { consoleDialogStyles } from '../styles/console-dialog';
import {
  applyGrant,
  emptyDraft,
  isApprovalPoller,
  endpointFor,
  planSteps,
  revokeGrant,
  roleCapabilities,
  scopeDecisions,
  validate,
  withReadMode,
  type GrantDraft,
  type GrantPath,
  type GrantProgress,
  type GrantTool,
  type ReadMode,
} from '../services/grant-access';
import {
  toolSetRequest,
  ToolSetRequestError,
  type Caller,
  type MemberAccess,
  type SetInput,
  type SetMember,
  type ToolSet,
} from '../services/tool-sets';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';

import './effective-access-preview';

type Step = 'who' | 'scope' | 'details' | 'plan' | 'result';

const STEP_LABELS: Record<Step, string> = {
  who: 'Step 1 of 4 · Who',
  scope: 'Step 2 of 4 · Tools',
  details: 'Step 3 of 4 · Details',
  plan: 'Step 4 of 4 · Review',
  result: 'Result',
};

const READ_MODES: [ReadMode, string, string][] = [
  ['as_selected', 'As selected', 'Every selected tool, with its own rules.'],
  [
    'strict_read_only',
    'Strict read-only',
    'Only tools the server marks read-only. Writes are excluded.',
  ],
  [
    'approve_changes',
    'Reads allowed, changes need approval',
    'Read-only tools run; every other selected tool waits for approval.',
  ],
];

function slugify(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '');
}

/** A server label and, when readable, whose sign-in it uses. */
export interface GrantServer {
  id: string;
  name: string;
  connection_mode?: 'shared' | 'per_member';
}

/**
 * One guided flow that gives a person or an agent scoped tool access.
 *
 * @fires grant-access-closed - The wizard closed; `detail.applied` says
 *   whether anything was changed so the host can reload.
 */
@customElement('grant-access-wizard')
export class GrantAccessWizard extends LitElement {
  @property({ attribute: false }) tools: GrantTool[] = [];
  @property({ attribute: false }) servers: GrantServer[] = [];
  @property({ attribute: false }) sets: ToolSet[] = [];
  @property({ attribute: false }) initialSetId = '';
  /** The New Tools directory supplies a scope instead of a loaded catalogue. */
  @property({ attribute: false }) session?: ConsoleSession;

  @state() private step: Step = 'who';
  @state() private draft: GrantDraft = emptyDraft('person');
  @state() private callers: Caller[] = [];
  @state() private roles: Role[] = [];
  @state() private teams: Team[] = [];
  @state() private forbidden = false;
  @state() private loadError = '';
  @state() private loading = false;
  @state() private busy = false;
  @state() private error = '';
  @state() private progress: GrantProgress = { done: [] };
  private invitationReview?: () => boolean;
  @state() private revoked = false;
  @state() private copied = false;
  @state() private comparison?: {
    current_id: string | null;
    current: string;
    proposed: string;
    revision: string;
  };
  @state() private fresh = false;
  private read?: AbortController;
  private readonly lifetime = new AbortController();
  private dispose?: () => void;
  private createdSet = false;
  /** One-time secret: rendered once, never persisted or logged. */
  @state() private token = '';

  static styles = [
    consoleDialogStyles,
    css`
      sl-dialog {
        --width: 44rem;
      }
      fieldset {
        border: 0;
        padding: 0;
        margin: 0 0 0.75rem;
        display: grid;
        gap: 0.4rem;
      }
      legend {
        font-weight: 600;
        margin-bottom: 0.3rem;
      }
      label {
        display: flex;
        gap: 0.5rem;
        align-items: baseline;
      }
      input[type='text'],
      input[type='email'],
      input[type='number'],
      select {
        font: inherit;
        padding: 0.4rem 0.6rem;
        border: 1px solid var(--sl-input-border-color);
        border-radius: 4px;
        background: var(--sl-input-background-color);
        color: var(--sl-input-color);
        flex: 1;
      }
      .scope-choice,
      .scope-choice select,
      [data-reassign] {
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .scope-choice ~ .issues {
        margin-top: var(--sl-spacing-small);
        color: var(--console-help-color);
      }
      small,
      .meta {
        color: var(--console-meta-color);
      }
      small {
        display: block;
      }
      .tools {
        max-height: 14rem;
        overflow: auto;
        border-block: 1px solid var(--console-hairline);
      }
      table {
        border-collapse: collapse;
        width: 100%;
      }
      td,
      th {
        text-align: left;
        padding: 0.3rem 0.4rem;
        border-bottom: 1px solid var(--console-hairline);
      }
      .excluded {
        color: var(--console-meta-color);
      }
      ol {
        padding-inline-start: 1.2rem;
      }
      .secret {
        font-family: var(--sl-font-mono);
        overflow-wrap: anywhere;
      }
      [role='alert'] {
        color: var(--sl-color-danger-600);
      }
      footer {
        display: flex;
        gap: 0.5rem;
        justify-content: flex-end;
        margin-top: 1rem;
      }
      [data-console-form] {
        font-size: var(--console-text-body);
        line-height: 1.5;
        overflow-wrap: anywhere;
      }
      [data-console-form] small {
        font-size: var(--console-text-meta);
      }
      [data-console-form]::part(title) {
        font-size: var(--console-stat-value);
        font-weight: 600;
      }
      [data-console-form]::part(header) {
        border-bottom: 1px solid var(--console-hairline);
      }
      [data-console-form]::part(footer) {
        border-top: 1px solid var(--console-hairline);
      }
      [data-console-form] footer {
        flex-wrap: wrap;
        margin: 0;
      }
      [data-console-form] footer > sl-button:first-child:not(:only-child) {
        margin-inline-end: auto;
      }
      [data-console-form] table {
        font-size: var(--console-text-meta);
      }
      [data-console-form] [slot='label'] {
        display: block;
      }
      [data-console-form] fieldset,
      [data-console-form] label > * {
        min-width: 0;
      }
      [data-console-form] label {
        align-items: center;
      }
      [data-console-form] label:has(input[type='radio']) {
        padding-block: var(--sl-spacing-x-small);
        cursor: pointer;
      }
      [data-console-form] input {
        accent-color: var(--console-action);
      }
      [data-console-form] [slot='label'] small {
        font-weight: 400;
      }
      @media (max-width: 767px), (pointer: coarse) {
        [data-console-form] {
          --body-spacing: var(--sl-spacing-medium);
          --header-spacing: var(--sl-spacing-medium);
          --footer-spacing: var(--sl-spacing-medium);
          --sl-input-height-medium: 44px;
          --sl-input-height-small: 44px;
        }
        [data-console-form]
          :is(label, select, input:not([type='checkbox'], [type='radio'])) {
          min-height: 44px;
          box-sizing: border-box;
        }
        [data-console-form]::part(close-button) {
          min-width: 44px;
          min-height: 44px;
        }
      }
      @media (max-width: 767px) {
        .scope-choice label,
        [data-console-form]
          label:has(
            select,
            code,
            input:not([type='checkbox'], [type='radio'])
          ) {
          display: grid;
          gap: var(--sl-spacing-2x-small);
        }
        [data-console-form] table {
          table-layout: fixed;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.draft = emptyDraft('person', this.initialSetId);
    if (isNewConsole()) {
      this.dispose = currentConsoleSession()?.cache.onDispose(() => {
        this.read?.abort();
        this.close();
      });
    }
    void this.loadChoices();
  }

  disconnectedCallback(): void {
    this.lifetime.abort();
    this.read?.abort();
    this.dispose?.();
    this.token = '';
    super.disconnectedCallback();
  }

  private async loadChoices(): Promise<void> {
    this.loading = !!this.session;
    this.loadError = '';
    try {
      const { signal } = this.lifetime;
      const [callers, roles, teams, catalogue] = await Promise.all([
        this.session
          ? request<Caller[]>('/tool-sets/callers', {
              signal,
              cache: 'no-store',
            })
          : toolSetRequest<Caller[]>('/callers', 'GET'),
        this.session
          ? request<{ roles: Role[] }>('/roles', { signal })
              .then((r) => r.roles)
              .catch((error: unknown) => {
                // Instances without role management can still register an agent.
                if (error instanceof DirectoryError && error.status === 404)
                  return [];
                throw error;
              })
          : getRoles().then((r) => r.roles),
        getTeams()
          .then((t) => t.teams)
          .catch(() => [] as Team[]),
        this.session ? this.loadCatalogue() : null,
      ]);
      if (!this.current()) return;
      if (catalogue) {
        if (
          ![callers, roles, catalogue.sets, catalogue.tools].every(
            Array.isArray
          )
        )
          throw new Error('Could not load access choices.');
        this.sets = catalogue.sets;
        this.servers = catalogue.servers;
        this.tools = catalogue.tools;
      }
      this.callers = callers;
      this.roles = roles;
      this.teams = teams ?? [];
    } catch (error) {
      if (!this.current()) return;
      if (
        (error instanceof ToolSetRequestError ||
          error instanceof DirectoryError) &&
        [401, 403].includes(error.status)
      )
        this.forbidden = true;
      else this.loadError = (error as Error).message;
    } finally {
      this.loading = false;
      if (this.session) {
        await this.updateComplete;
        this.focusChoice();
      }
    }
  }

  private focusChoice(): void {
    if (this.session && this.current() && this.step === 'who')
      this.renderRoot
        .querySelector<HTMLElement>('input[name=path]:checked, [data-retry]')
        ?.focus();
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    if (!this.session || !changed.has('step')) return;
    if (this.step === 'who') this.focusChoice();
    else {
      const first = this.renderRoot.querySelector<HTMLElement>(
        'fieldset select, fieldset input, [data-summary]'
      );
      first?.focus();
    }
  }

  private current(): boolean {
    return (
      !this.session ||
      (this.isConnected &&
        !this.lifetime.signal.aborted &&
        !this.session.cache.disposed &&
        currentConsoleSession()?.cache === this.session.cache &&
        isNewConsole() &&
        hasPermission(this.session.permissions, 'view_tools'))
    );
  }

  private async loadCatalogue(): Promise<{
    sets: ToolSet[];
    tools: GrantTool[];
    servers: GrantServer[];
  }> {
    const { signal } = this.lifetime;
    const [sets, tools, servers] = await Promise.all([
      request<ToolSet[]>('/tool-sets', { signal }),
      request<GrantTool[]>('/tools/summary', { signal }),
      hasPermission(this.session?.permissions, 'view_mcp_servers')
        ? request<GrantServer[]>('/mcp-servers', { signal })
        : [],
    ]);
    // Keep only labels and whose sign-in a server uses, never its
    // configuration or sign-in data.
    const modes = new Map(
      servers.map(({ id, connection_mode }) => [id, connection_mode])
    );
    const labels = new Map(servers.map(({ id, name }) => [id, name]));
    for (const t of tools)
      if (
        t.source === 'mcp' &&
        t.source_id &&
        t.source_name &&
        !labels.has(t.source_id)
      )
        labels.set(t.source_id, t.source_name);
    return {
      sets,
      tools,
      servers: Array.from(labels, ([id, name]) => {
        const mode = modes.get(id);
        return mode === 'shared' || mode === 'per_member'
          ? { id, name, connection_mode: mode }
          : { id, name };
      }),
    };
  }

  /** Whose sign-in each chosen server uses, as the server is set up (#3356). */
  private signInSentence(): string {
    const scope = this.scope;
    const ids = new Set(
      (scope?.members ?? [])
        .map((m) => m.mcp_server_id)
        .filter((id): id is string => !!id)
    );
    const chosen = this.servers.filter((s) => ids.has(s.id));
    const names = (mode?: GrantServer['connection_mode']) =>
      chosen
        .filter((s) => s.connection_mode === mode)
        .map((s) => s.name)
        .join(', ');
    const own = names('per_member');
    const shared = names('shared');
    const unknown = names(undefined);
    const parts = ['Everyone assigned to this tool set shares its policy.'];
    if (own)
      parts.push(
        `Each person signs in to ${own} with their own account the first time they use it.`
      );
    if (shared)
      parts.push(
        `${shared} ${shared.includes(',') ? 'use' : 'uses'} the account's shared connection; nobody signs in separately.`
      );
    if (unknown)
      parts.push(
        `Whether people sign in to ${unknown} themselves depends on that server's settings.`
      );
    return parts.join(' ');
  }

  private async checkAccess(): Promise<boolean> {
    if (!this.session) return true;
    if (!this.current()) return false;
    this.busy = true;
    try {
      const mine = await request<MemberAccess>('/tool-sets/mine', {
        signal: this.lifetime.signal,
        cache: 'no-store',
      });
      this.forbidden = mine.can_manage !== true;
      return this.current() && !this.forbidden;
    } catch (error) {
      if (error instanceof DirectoryError && [401, 403].includes(error.status))
        this.forbidden = true;
      else this.error = 'Could not verify access. Try again.';
      return false;
    } finally {
      this.busy = false;
    }
  }

  private changed(): void {
    if (this.session) {
      invalidateTools(this.session.cache);
      this.session.cache.invalidate(
        'tool.set.mine',
        '/tool-sets/mine',
        '/tools/summary'
      );
    }
    if (isNewConsole()) accessChanged();
  }

  private patch(patch: Partial<GrantDraft>): void {
    this.draft = { ...this.draft, ...patch };
    this.error = '';
  }

  private get existingSet(): ToolSet | null {
    return this.sets.find((s) => s.id === this.draft.toolSetId) ?? null;
  }

  /** Scope as it will apply: the chosen set, or the new one with read mode. */
  private get scope(): SetInput | null {
    if (this.draft.newScope)
      return withReadMode(this.draft.newScope, this.draft.readMode, this.tools);
    return this.existingSet;
  }

  private get connections(): string[] {
    const scope = this.scope;
    if (!scope) return [];
    const ids = new Set(
      scope.members
        .map((m) => m.mcp_server_id)
        .filter((id): id is string => !!id)
    );
    return this.servers.filter((s) => ids.has(s.id)).map((s) => s.name);
  }

  private close(): void {
    this.token = '';
    this.dispatchEvent(
      new CustomEvent('grant-access-closed', {
        detail: { applied: this.createdSet || this.progress.done.length > 0 },
        bubbles: true,
        composed: true,
      })
    );
  }

  private get subjectId(): string {
    return this.draft.path === 'person'
      ? this.draft.memberId
      : this.draft.agentId;
  }

  private summary(): TemplateResult | typeof nothing {
    if (!this.session) return nothing;
    const d = this.draft;
    const person = d.path === 'person';
    const subject = this.subjectId
      ? this.callers.find(
          (c) =>
            c.kind === (person ? 'users' : 'agents') && c.id === this.subjectId
        )?.name
      : person
        ? d.inviteEmail
        : d.newAgentName;
    const team =
      person && !this.subjectId && this.teams.find((t) => t.id === d.teamId);
    return html`<p tabindex="-1" data-summary>
      <strong>${subject}</strong> · ${this.scope?.name}
      ${team ? html` · Team ${team.name}` : nothing}
      ${!person && this.connections.length ? html`<small>Upstream connections · ${this.connections.join(', ')}</small>` : nothing}
    </p>`;
  }

  private get needsReview(): boolean {
    if (!isNewConsole() || this.draft.newScope) return false;
    return this.subjectId
      ? !this.comparison?.revision || !this.fresh
      : this.draft.path === 'person' && !this.fresh;
  }

  private async review(): Promise<void> {
    if (!this.current()) return;
    this.invitationReview =
      isNewConsole() && this.draft.path === 'person' && !this.draft.memberId
        ? reviewedWriteCurrent()
        : undefined;
    this.step = 'plan';
    this.error = '';
    this.comparison = undefined;
    this.fresh = false;
    if (!isNewConsole() || !this.subjectId || this.draft.newScope) return;
    this.read?.abort();
    const controller = (this.read = new AbortController());
    this.busy = true;
    try {
      const current = await accessRead<
        NonNullable<GrantAccessWizard['comparison']>
      >('/access-bindings/preview', controller.signal, 'POST', {
        action: 'assign',
        kind: this.draft.path === 'person' ? 'users' : 'agents',
        subject_id: this.subjectId,
        tool_set_id: this.draft.toolSetId,
      });
      if (controller.signal.aborted) return;
      this.comparison = current;
      if (!this.progress.done.includes('bind')) {
        this.patch({
          previousToolSetId: current.current_id,
          previousToolSetName: current.current,
        });
      }
    } catch (error) {
      if (!controller.signal.aborted) this.error = (error as Error).message;
    } finally {
      if (!controller.signal.aborted) this.busy = false;
    }
  }

  private async apply(): Promise<void> {
    if (
      this.busy ||
      this.needsReview ||
      this.progress.invitationUnconfirmed ||
      this.forbidden ||
      this.step !== 'plan' ||
      this.blocking().length
    )
      return;
    if (
      this.session &&
      (!(await this.checkAccess()) ||
        !this.current() ||
        this.needsReview ||
        this.blocking().length)
    )
      return;
    if (
      this.invitationReview &&
      (!isNewConsole() || !this.invitationReview())
    ) {
      this.error = 'Access changed. Review access again.';
      return;
    }
    if (isNewConsole() && this.draft.newScope) {
      // Save only the unbound set. Its real id is needed for the comparison.
      this.busy = true;
      try {
        const created = await toolSetRequest<ToolSet>('', 'POST', this.scope);
        if (!this.current()) return;
        this.changed();
        this.createdSet = true;
        this.sets = [...this.sets, created];
        this.patch({ newScope: null, toolSetId: created.id });
        await this.review();
      } catch (error) {
        this.error = (error as Error).message;
      } finally {
        this.busy = false;
      }
      return;
    }
    this.busy = true;
    this.error = '';
    const scope = this.scope;
    const draft = this.draft.newScope
      ? { ...this.draft, newScope: scope }
      : this.draft;
    const result = await applyGrant(
      draft,
      this.existingSet,
      this.progress,
      isNewConsole()
        ? {
            revision: this.comparison?.revision,
            current: () =>
              this.current() && this.invitationReview?.() !== false,
            sameSession: () =>
              !this.session ||
              currentConsoleSession()?.cache === this.session.cache,
          }
        : undefined
    );
    if (!this.current()) return;
    this.changed();
    this.busy = false;
    this.progress =
      isNewConsole() &&
      result.error &&
      result.progress.done.every((step) => step === 'scope')
        ? {
            done: [],
            invitationUnconfirmed: result.progress.invitationUnconfirmed,
          }
        : result.progress;
    if (result.error) {
      if (isNewConsole() && this.subjectId) {
        this.comparison = undefined;
        this.fresh = false;
      }
      this.error = result.error;
      return;
    }
    this.token = result.token ?? '';
    this.step = 'result';
  }

  private async revoke(): Promise<void> {
    if (
      this.busy ||
      (this.session && (!(await this.checkAccess()) || !this.current()))
    )
      return;
    this.busy = true;
    // Restoring an old assignment may widen access or overwrite a newer limit.
    const errors = await revokeGrant(
      isNewConsole()
        ? { ...this.progress, previousToolSetId: null }
        : this.progress
    );
    if (!this.current()) return;
    this.changed();
    this.busy = false;
    this.token = '';
    if (errors.length) this.error = errors.join(' ');
    else {
      this.revoked = true;
      if (isNewConsole()) {
        this.error = '';
        this.step = 'result';
      }
    }
  }

  private async copy(text: string): Promise<void> {
    await navigator.clipboard?.writeText(text);
    this.copied = true;
  }

  // ---------------------------------------------------------------- steps

  private who(): TemplateResult {
    const option = (path: GrantPath, label: string, hint: string) =>
      html`<label
        ><input
          type="radio"
          name="path"
          .checked=${this.draft.path === path}
          @change=${() =>
            (this.draft = {
              ...emptyDraft(path, this.draft.toolSetId),
              newScope: this.draft.newScope,
              readMode: this.draft.readMode,
            })}
        />
        <span>${label}<small>${hint}</small></span></label
      >`;
    return html`<fieldset>
      <legend>Who needs access?</legend>
      ${option('person', 'A person', 'A member of this account, or someone you invite by email.')}
      ${option('agent', 'An agent', 'An agent with its own credential and endpoint.')}
    </fieldset>`;
  }

  private scopeStep(): TemplateResult {
    const draft = this.draft;
    const creating = !!draft.newScope;
    const selected = this.existingSet;
    const unavailable = !!draft.toolSetId && !selected?.enabled;
    return html`<fieldset class="scope-choice">
        <legend>Which tools?</legend>
        <label
          >Tool set
          <select
            aria-label="Tool set"
            aria-describedby=${unavailable ? 'grant-issues' : nothing}
            @change=${(e: Event) => {
              const value = (e.target as HTMLSelectElement).value;
              this.patch(
                value === '+'
                  ? {
                      toolSetId: '',
                      newScope: {
                        name: '',
                        slug: '',
                        description: '',
                        enabled: true,
                        include_builtins: false,
                        members: [],
                        rules: [],
                      },
                    }
                  : { toolSetId: value, newScope: null }
              );
            }}
          >
            <option value="" .selected=${!selected && !creating} disabled>
              Choose a tool set
            </option>
            ${this.sets.map(
              (s) =>
                html`<option
                  value=${s.id}
                  ?disabled=${!s.enabled}
                  .selected=${s.id === draft.toolSetId}
                >
                  ${s.name}${s.enabled ? '' : ' · Disabled'}
                </option>`
            )}
            <option value="+" .selected=${creating}>
              + New tool set from individual tools
            </option>
          </select></label
        >
      </fieldset>
      ${this.reassignment()} ${creating ? this.newScopeEditor() : nothing}
      ${this.decisionsTable()}`;
  }

  private toggleMember(member: SetMember, on: boolean): void {
    const scope = this.draft.newScope!;
    const members = scope.members.filter(
      (m) =>
        !(
          m.mcp_server_id === member.mcp_server_id &&
          m.tool_name === member.tool_name
        )
    );
    if (on) members.push(member);
    this.patch({ newScope: { ...scope, members } });
  }

  private newScopeEditor(): TemplateResult {
    const scope = this.draft.newScope!;
    const has = (m: SetMember) =>
      scope.members.some(
        (x) =>
          x.mcp_server_id === m.mcp_server_id && x.tool_name === m.tool_name
      );
    const box = (m: SetMember, label: TemplateResult | string) =>
      html`<label
        ><input
          type="checkbox"
          .checked=${has(m)}
          @change=${(e: Event) => this.toggleMember(m, (e.target as HTMLInputElement).checked)}
        />${label}</label
      >`;
    return html`<fieldset>
        <label
          >Name
          <input
            type="text"
            aria-label="New tool set name"
            maxlength="100"
            .value=${scope.name}
            @input=${(e: Event) => {
              const name = (e.target as HTMLInputElement).value;
              this.patch({ newScope: { ...scope, name, slug: slugify(name) } });
            }}
        /></label>
        <small>Endpoint ${scope.slug ? endpointFor(scope.slug) : '—'}</small>
      </fieldset>
      <fieldset>
        <legend>Reads and changes</legend>
        ${READ_MODES.map(
          ([mode, label, hint]) =>
            html`<label
              ><input
                type="radio"
                name="read-mode"
                .checked=${this.draft.readMode === mode}
                @change=${() => this.patch({ readMode: mode })}
              /><span>${label}<small>${hint}</small></span></label
            >`
        )}
      </fieldset>
      <fieldset class="tools" aria-label="Tools">
        <legend>Individual tools</legend>
        ${this.servers.map(
          (server) =>
            html`<div>
              <strong>${server.name}</strong>
              ${this.tools
                .filter(
                  (t) =>
                    t.source === 'mcp' &&
                    t.source_id === server.id &&
                    t.upstream_name &&
                    !t.missing_tool
                )
                .map((t) =>
                  box(
                    { mcp_server_id: server.id, tool_name: t.upstream_name! },
                    t.name
                  )
                )}
              ${box(
                { mcp_server_id: server.id, tool_name: null },
                html`Whole server: every ${server.name} tool, including tools it
                adds later`
              )}
            </div>`
        )}
        <div>
          <strong>Built-in</strong>
          ${this.tools
            .filter((t) => t.source === 'builtin' && !isApprovalPoller(t))
            .map((t) =>
              box({ mcp_server_id: null, tool_name: t.name }, t.name)
            )}
          <label
            ><input
              type="checkbox"
              .checked=${scope.include_builtins}
              @change=${(e: Event) =>
                this.patch({
                  newScope: {
                    ...scope,
                    include_builtins: (e.target as HTMLInputElement).checked,
                  },
                })}
            />Every enabled built-in tool</label
          >
        </div>
      </fieldset>`;
  }

  private decisionsTable(): TemplateResult | typeof nothing {
    const scope = this.scope;
    if (!scope) return nothing;
    const rows = scopeDecisions(scope, this.tools);
    const included = rows.filter((r) => r.included);
    const excluded = rows.filter((r) => !r.included);
    const restriction = {
      allow: 'Allowed',
      deny: 'Excluded',
      require_approval: 'Requires approval',
      inherited: 'Inherited',
    };
    const mode = scope.read_only
      ? 'Strict read-only: only read-only tools are reachable.'
      : scope.approve_changes ||
          scope.rules?.some((r) => r.decision === 'require_approval')
        ? 'Reads allowed; some changes require approval.'
        : 'Not read-only.';
    if (!rows.length)
      return html`<p class="meta">
        No selectable tools in the catalogue yet.
      </p>`;
    return html`<p>
        ${included.length} included · ${excluded.length} excluded · ${mode}
      </p>
      ${
        !included.length
          ? html`<p role="alert">This tool set grants no selected tools.</p>`
          : nothing
      }
      ${scope.enabled && this.tools.some((t) => isApprovalPoller(t) && t.is_enabled !== false) ? html`<small>Callers can also check their own approval status.</small>` : nothing}
      <div class="tools">
        <table aria-label="Tool decisions">
          <thead>
            <tr>
              <th>Tool</th>
              <th>Effect</th>
              <th>Decided by</th>
            </tr>
          </thead>
          <tbody>
            ${[...included, ...excluded].map(
              (r) =>
                html`<tr class=${r.included ? '' : 'excluded'}>
                  <td>${r.tool}<small>${r.server}</small></td>
                  <td>
                    ${r.included ? restriction[r.restriction] : 'Excluded'}
                  </td>
                  <td>${r.source}</td>
                </tr>`
            )}
          </tbody>
        </table>
      </div>`;
  }

  /** Current direct assignment of an existing caller, which binding replaces. */
  private previousBinding(
    kind: 'users' | 'agents',
    id: string
  ): Pick<GrantDraft, 'previousToolSetId' | 'previousToolSetName'> {
    const current = this.callers.find((c) => c.kind === kind && c.id === id);
    const previous = current?.tool_set_id ?? null;
    return {
      previousToolSetId: previous,
      previousToolSetName: this.sets.find((s) => s.id === previous)?.name ?? '',
    };
  }

  private reassignment(): TemplateResult | typeof nothing {
    const d = this.draft;
    if (!d.previousToolSetId) return nothing;
    const previous = this.sets.find((s) => s.id === d.previousToolSetId);
    const replacing = d.previousToolSetId !== d.toolSetId;
    if (!replacing && previous?.enabled) return nothing;
    const name = d.previousToolSetName || previous?.name || 'a tool set';
    const status = !previous
      ? ' (unavailable)'
      : previous.enabled
        ? ''
        : ' (disabled)';
    const warning = isNewConsole()
      ? 'Applying replaces that assignment. Restoring it requires another review.'
      : 'Applying replaces that assignment. Revoke puts it back.';
    return html`<p role="note" data-reassign>
      Already assigned to ${name}${status}. ${replacing ? warning : nothing}
    </p>`;
  }

  private personDetails(): TemplateResult {
    const d = this.draft;
    if (this.session && !this.roles.length)
      return html`<p role="alert">
        No roles are available. An account admin can review your access. Go back
        to choose an agent.
      </p>`;
    const members = this.callers.filter((c) => c.kind === 'users');
    const role = this.roles.find((r) => r.id === d.roleId);
    return html`<fieldset>
        <legend>Person</legend>
        <label
          >Member
          <select
            aria-label="Member"
            @change=${(e: Event) =>
              this.patch({
                ...this.previousBinding(
                  'users',
                  (e.target as HTMLSelectElement).value
                ),
                memberId: (e.target as HTMLSelectElement).value,
                inviteEmail: '',
              })}
          >
            <option value="" ?selected=${!d.memberId}>
              Invite by email instead
            </option>
            ${members.map(
              (m) =>
                html`<option value=${m.id} ?selected=${m.id === d.memberId}>
                  ${m.name}
                </option>`
            )}
          </select></label
        >
        ${
          !d.memberId
            ? html`<label
                  >Email
                  <input
                    type="email"
                    aria-label="Invite email"
                    placeholder="jane.doe@example.com"
                    .value=${d.inviteEmail}
                    @input=${(e: Event) => this.patch({ inviteEmail: (e.target as HTMLInputElement).value })}
                /></label>
                <small
                  >An invitation stays pending until accepted. A pending
                  invitation grants nothing.</small
                >`
            : nothing
        }
        <label
          >Role
          <select
            aria-label="Role"
            @change=${(e: Event) => this.patch({ roleId: (e.target as HTMLSelectElement).value })}
          >
            <option value="" ?selected=${!d.roleId} disabled>
              Choose a role
            </option>
            ${this.roles.map(
              (r) =>
                html`<option value=${r.id} ?selected=${r.id === d.roleId}>
                  ${r.name}
                </option>`
            )}
          </select></label
        >
        ${
          role
            ? html`<small
                >${role.description ?? ''} Can:
                ${roleCapabilities(role).join(', ') || 'nothing beyond membership'}.</small
              >`
            : nothing
        }
        ${
          !d.memberId
            ? html`<label
                >Team (optional)
                <select
                  aria-label="Team"
                  @change=${(e: Event) => this.patch({ teamId: (e.target as HTMLSelectElement).value })}
                >
                  <option value="">No team</option>
                  ${this.teams.map((t) => html`<option value=${t.id} ?selected=${t.id === d.teamId}>${t.name}</option>`)}
                </select></label
              >`
            : nothing
        }
      </fieldset>
      ${this.reassignment()}
      <p class="meta">${this.signInSentence()}</p>`;
  }

  private agentDetails(): TemplateResult {
    const d = this.draft;
    const agents = this.callers.filter((c) => c.kind === 'agents');
    return html`<fieldset>
        <legend>Agent</legend>
        <label
          >Agent
          <select
            aria-label="Agent"
            @change=${(e: Event) =>
              this.patch({
                ...this.previousBinding(
                  'agents',
                  (e.target as HTMLSelectElement).value
                ),
                agentId: (e.target as HTMLSelectElement).value,
              })}
          >
            <option value="" ?selected=${!d.agentId}>
              Register a new agent
            </option>
            ${agents.map((a) => html`<option value=${a.id} ?selected=${a.id === d.agentId}>${a.name}</option>`)}
          </select></label
        >
        ${
          !d.agentId
            ? html`<label
                >Agent name
                <input
                  type="text"
                  aria-label="New agent name"
                  maxlength="100"
                  .value=${d.newAgentName}
                  @input=${(e: Event) => this.patch({ newAgentName: (e.target as HTMLInputElement).value })}
              /></label>`
            : nothing
        }
        <label
          >Credential name
          <input
            type="text"
            aria-label="Credential name"
            maxlength="100"
            .value=${d.credentialName}
            @input=${(e: Event) => this.patch({ credentialName: (e.target as HTMLInputElement).value })}
        /></label>
        <label
          >Expires after (days)
          <input
            type="number"
            aria-label="Credential expiry in days"
            min="1"
            max="3650"
            .value=${String(d.expiresInDays)}
            @input=${(e: Event) =>
              this.patch({
                expiresInDays: Math.min(
                  3650,
                  Math.max(1, Number((e.target as HTMLInputElement).value) || 1)
                ),
              })}
        /></label>
        <small>No model configuration is needed to call tools.</small>
      </fieldset>
      ${this.reassignment()}
      <fieldset>
        <legend>Upstream connections</legend>
        ${
          this.connections.length
            ? this.connections.map(
                (name) =>
                  html`<label
                    ><input
                      type="checkbox"
                      .checked=${d.confirmedConnections.includes(name)}
                      @change=${(e: Event) => {
                        const on = (e.target as HTMLInputElement).checked;
                        this.patch({
                          confirmedConnections: on
                            ? [...d.confirmedConnections, name]
                            : d.confirmedConnections.filter((c) => c !== name),
                        });
                      }}
                    />The agent calls ${name} through this account's
                    connection</label
                  >`
              )
            : html`<small>This tool set reaches no upstream server.</small>`
        }
      </fieldset>`;
  }

  /** Show the proposed assignment only once both the caller and set exist. */
  private preview(): TemplateResult {
    const d = this.draft;
    if (d.newScope)
      return html`<p class="meta">
        Plan for a new tool set, computed here. It is not an authoritative
        preview; check it with the effective preview after the tool set exists.
      </p>`;
    const id = d.path === 'person' ? d.memberId : d.agentId;
    if (isNewConsole() && (id || d.path === 'person')) {
      if (id && !this.comparison)
        return html`<p role="status">
          ${this.busy ? 'Checking current limits…' : 'Review the current limits again.'}
        </p>`;
      return html` ${this.comparison ? html`<p>${this.comparison.current} → ${this.comparison.proposed}</p>` : nothing}
        <what-this-allows
          .subject=${id ? { kind: d.path === 'person' ? 'member' : 'agent', id } : { kind: 'invitee', id: 'new' }}
          .invitee=${id ? null : { tool_set_id: d.toolSetId, team_ids: d.teamId ? [d.teamId] : [] }}
          .toolSetId=${id ? d.toolSetId : ''}
          .assign=${!!id}
          @what-this-allows-state=${(event: CustomEvent<AllowsState>) => (this.fresh = event.detail.fresh)}
        ></what-this-allows>`;
    }
    if (!id || !d.toolSetId)
      return html`<p class="meta" data-preview="unknown">
        Effective access: unknown. The caller does not exist yet.
      </p>`;
    return html`<section aria-label="Effective access preview">
      <effective-access-preview
        collapsed
        .subject=${{ kind: d.path === 'person' ? 'member' : 'agent', id }}
        .toolSetId=${d.toolSetId}
        .assign=${true}
      ></effective-access-preview>
    </section>`;
  }

  private plan(): TemplateResult {
    const scopeName =
      this.draft.newScope?.name ||
      this.existingSet?.name ||
      'the unavailable tool set';
    const role = this.roles.find((r) => r.id === this.draft.roleId)?.name ?? '';
    const steps = planSteps(this.draft, scopeName, role, isNewConsole());
    return html`<p>
        ${isNewConsole() ? (this.draft.newScope ? 'Create this tool set first. Review access before assigning it.' : 'Review the following changes before applying them.') : 'Nothing has changed yet. Applying runs these steps in order:'}
      </p>
      ${this.draft.previousToolSetId === this.draft.toolSetId ? this.reassignment() : nothing}
      <ol aria-label="Plan">
        ${steps.map(
          (s) =>
            html`<li>
              ${s.label}${this.progress.done.includes(s.id) ? html` <small>(done)</small>` : nothing}
            </li>`
        )}
      </ol>
      ${this.decisionsTable()} ${this.preview()}`;
  }

  private result(): TemplateResult {
    const p = this.progress;
    const slug = p.toolSet?.slug ?? this.existingSet?.slug ?? '';
    const endpoint = slug ? endpointFor(slug) : '';
    if (this.revoked && isNewConsole()) {
      const restore = new URLSearchParams({
        give: p.memberId || p.agentId || '',
        kind: p.memberId ? 'users' : 'agents',
        set: p.previousToolSetId || '',
      });
      return html`<p role="status">
        ${p.invitationId ? 'Invitation cancelled.' : p.roleId || p.credentialId ? 'Removed the added role or credential. The current tool limit stays in place.' : 'The current tool limit stays in place.'}
        ${p.previousToolSetId ? html`<a href=${'/console/people/access?' + restore}>Review previous assignment</a>` : nothing}
      </p>`;
    }
    if (this.revoked)
      return html`<p role="status">
        Revoked what this grant added. The tool set assignment is kept, because
        removing it would widen access; change it in Who uses this tool set.
      </p>`;
    return html`${
      p.invitationId
        ? html`<p role="status">
            Invitation
            pending${p.invitationExpiresAt ? html` until ${new Date(p.invitationExpiresAt).toLocaleDateString()}` : nothing}.
            ${isNewConsole() ? 'The selected tool set will apply on acceptance.' : 'Not active: the person has no access until they accept. Then assign them to this tool set.'}
            ${p.invitationEmailSent === false ? 'Email not sent. Resend from People.' : nothing}
          </p>`
        : html`<p role="status">
            ${isNewConsole() ? 'Assignment saved. Other limits and sign-in requirements still apply.' : 'Access granted.'}
          </p>`
    }
    ${
      endpoint
        ? html`<label
            >Endpoint <code>${endpoint}</code
            ><sl-button size="small" @click=${() => this.copy(endpoint)}
              >Copy endpoint</sl-button
            ></label
          >`
        : nothing
    }
    ${
      this.token
        ? html`<p>
              Credential, shown once. Copy it now; it cannot be shown again.
            </p>
            <p class="secret" data-secret>${this.token}</p>
            <sl-button size="small" @click=${() => this.copy(this.token)}
              >Copy credential</sl-button
            >`
        : nothing
    }
    ${this.copied ? html`<small role="status">Copied.</small>` : nothing}`;
  }

  // ---------------------------------------------------------------- frame

  private next(): Step | null {
    return (
      {
        who: 'scope',
        scope: 'details',
        details: 'plan',
        plan: null,
        result: null,
      } as const
    )[this.step];
  }

  private back(): Step | null {
    return (
      {
        who: null,
        scope: 'who',
        details: 'scope',
        plan: 'details',
        result: null,
      } as const
    )[this.step];
  }

  private blocking(): string[] {
    const issues = validate(this.draft, this.connections);
    if (this.session && this.step !== 'who' && this.step !== 'scope') {
      const kind = this.draft.path === 'person' ? 'users' : 'agents';
      if (
        this.subjectId &&
        !this.callers.some((c) => c.kind === kind && c.id === this.subjectId)
      )
        issues.push('Choose an available person or agent.');
      if (
        this.draft.roleId &&
        !this.roles.some((r) => r.id === this.draft.roleId)
      )
        issues.push('Choose an available role.');
    }
    if (this.draft.toolSetId) {
      const selected = this.existingSet;
      if (!selected)
        issues.push(
          'This tool set is no longer available. Choose an enabled tool set.'
        );
      else if (!selected.enabled)
        issues.push('This tool set is disabled. Choose an enabled tool set.');
      else if (
        this.session &&
        selected.members.some(
          (m) =>
            m.mcp_server_id &&
            !this.servers.some((s) => s.id === m.mcp_server_id)
        )
      )
        issues.push(
          'A server in this tool set is unavailable. Check the selection.'
        );
    }
    if (this.step === 'scope')
      return issues.filter((i) => /tool set|tool for/.test(i));
    if (this.step === 'details' || this.step === 'plan') return issues;
    return [];
  }

  render(): TemplateResult {
    const body = this.loading
      ? html`<div role="status" aria-label="Loading choices">
          <sl-skeleton effect="none"></sl-skeleton>
          <sl-skeleton effect="none"></sl-skeleton>
        </div>`
      : this.forbidden
        ? html`<p role="alert">
            Granting access needs an account administrator. Ask one to grant it
            for you.
          </p>`
        : this.loadError
          ? html`<p role="alert">${this.loadError}</p>
              ${this.session ? html`<sl-button data-retry @click=${this.loadChoices}>Retry</sl-button>` : nothing}`
          : {
              who: () => this.who(),
              scope: () => this.scopeStep(),
              details: () =>
                this.draft.path === 'person'
                  ? this.personDetails()
                  : this.agentDetails(),
              plan: () => this.plan(),
              result: () => this.result(),
            }[this.step]();
    const issues = this.blocking();
    const ready =
      !this.forbidden && !(this.session && (this.loading || this.loadError));
    const next = this.next();
    const back = this.back();
    const applied =
      this.progress.done.some((step) => step !== 'scope') ||
      (!isNewConsole() && this.progress.done.length > 0);
    const recheck =
      isNewConsole() &&
      !!this.subjectId &&
      !this.comparison &&
      !!this.error &&
      !this.draft.newScope;
    return html`<sl-dialog
      open
      ?data-console-form=${!!this.session}
      label=${this.session ? 'Give access' : 'Grant access'}
      @sl-after-show=${this.focusChoice}
      @sl-request-close=${(e: Event) => {
        if (this.busy) e.preventDefault();
        else this.close();
      }}
    >
      ${
        this.session
          ? html`<span slot="label">
              <small>${STEP_LABELS[this.step]}</small>
              Give access
            </span>`
          : nothing
      }
      ${ready && (this.step === 'plan' || this.step === 'result') ? this.summary() : nothing}
      ${body}
      ${issues.length && this.step !== 'who' ? html`<small class="issues" id="grant-issues">${issues.join(' ')}</small>` : nothing}
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <footer slot=${this.session ? 'footer' : nothing}>
        ${
          ready && this.step === 'result' && !this.revoked
            ? html`<sl-button
                variant="danger"
                outline
                ?loading=${this.busy}
                @click=${() => this.revoke()}
                >Revoke</sl-button
              >`
            : nothing
        }
        ${
          ready && this.step === 'plan' && this.error && applied
            ? html`<sl-button
                variant="danger"
                outline
                ?disabled=${this.busy}
                @click=${() => this.revoke()}
                >Undo completed steps</sl-button
              >`
            : nothing
        }
        ${
          ready && back && !applied && !this.progress.invitationUnconfirmed
            ? html`<sl-button
                ?disabled=${this.busy}
                @click=${() => (this.step = back)}
                >Back</sl-button
              >`
            : nothing
        }
        <sl-button ?disabled=${this.busy} @click=${() => this.close()}
          >${this.step === 'result' ? 'Done' : 'Cancel'}</sl-button
        >
        ${
          next && ready
            ? html`<sl-button
                variant="primary"
                ?disabled=${issues.length > 0}
                @click=${() => {
                  if (this.blocking().length) return;
                  if (next === 'plan') void this.review();
                  else this.step = next;
                }}
                >Next</sl-button
              >`
            : nothing
        }
        ${
          this.step === 'plan' && ready && !this.progress.invitationUnconfirmed
            ? html`<sl-button
                variant="primary"
                ?loading=${this.busy}
                ?disabled=${issues.length > 0 || (!recheck && this.needsReview)}
                @click=${() => (recheck ? this.review() : this.apply())}
                >${recheck ? 'Review again' : isNewConsole() && this.draft.newScope ? 'Create tool set' : this.error && applied ? 'Retry' : 'Apply'}</sl-button
              >`
            : nothing
        }
      </footer>
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'grant-access-wizard': GrantAccessWizard;
  }
}
