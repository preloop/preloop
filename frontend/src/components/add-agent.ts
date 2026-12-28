import { FormDraft } from '../controllers/form-draft';
import { NOT_REACHED } from '../utils/save-failure';
import { routeChoiceLabel } from '../utils/approval-route-choice';
import { approvalRouteLabel } from '../utils/approval-route-label';
/**
 * Add an agent: a production identity with its own key and a small explicit
 * tool list, created in one server operation and verified by its first read.
 *
 * Identity / Tools / Review / Verify. Back keeps the draft. Cancel discards
 * every secret. The key and any service sign-in stay in this element's
 * memory only and are never logged, cached or written to the address.
 */
import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { keyed } from 'lit/directives/keyed.js';
import { ApiError, getTools, getUserProfile } from '../api';
import { getConsoleAuthIdentity } from '../utils/console-auth-identity';
import type { ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { type McpMode, mcpModeSelector, mcpEndpoint } from './mcp-discovery';
import { connectSnippets } from '../utils/agent-setup';
import { toolSetRequest, type Caller } from '../services/tool-sets';
import {
  AgentAccessError,
  cancelAgentAccess,
  createAgentWithAccess,
  endpointUrl,
  previewAgentAccess,
  readAgentAccess,
  replaceAgentKey,
  selectableTools,
  type AgentAccessReceipt,
  type AgentAccessReview,
  type AgentArrival,
  type AgentAccessSelection,
  type SelectableTool,
} from '../services/agent-access';
import { request, toolsStyles } from './tool-directory';
import { confirmDialog } from './confirm-dialog';
import { auditHref } from '../utils/audit-link';
import type { AccessSample } from './what-this-allows';
import './what-this-allows';
import type { TestDraft } from './effective-access-preview';
import './effective-access-preview';

const STEPS = ['Identity', 'Tools', 'Review', 'Verify'] as const;
const EXPIRY_DAYS = [7, 30, 90, 365];
/** Rows drawn at once; search narrows the rest. */
const VISIBLE_TOOLS = 50;
/** How often to look for the first read while the dialog is open. */
export const FIRST_USE_POLL_MS = 5000;
/** After this long waiting, look less often: each check reads the audit log. */
export const SLOW_POLL_AFTER_MS = 10 * 60_000;
export const SLOW_POLL_MS = 30_000;
/** A dialog left open does not check for ever. Check now still works. */
export const STOP_POLL_AFTER_MS = 60 * 60_000;
/** A copy, paste and run takes less than a minute. */
export const NOTHING_YET_AFTER_MS = 60_000;
/** The address names the operation so the check survives closing. */
export const OPERATION_PARAM = 'operation';
const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const ARRIVAL_WORDS: Record<AgentArrival['result'], string> = {
  allowed: 'Allowed',
  held: 'Held',
  refused: 'Refused',
  failed: 'Failed',
};

function clock(value: string | Date): string {
  return new Date(value).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
  });
}

interface Workflow {
  id: string;
  name: string;
}

/** What a person entered. Service sign-ins and the new key are never kept. */
interface TypedAgent {
  name: string;
  owner: string;
  expires: number;
  reads: string[];
  writes: string[];
  trusted: string[];
  allowWrites: boolean;
  workflowId: string;
  step: number;
}

type Phase =
  'editing' | 'creating' | 'checking' | 'unconfirmed' | 'issued' | 'cancelled';

function newOperationId(): string {
  return crypto.randomUUID();
}

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? '' : 's'}`;
}

/** Map the server's comparison rows onto the shared block's samples. */
export function reviewSamples(
  review: AgentAccessReview,
  tools: SelectableTool[]
): AccessSample[] {
  const byId = new Map(tools.map((tool) => [tool.id, tool]));
  return review.samples.map((sample) => {
    const tool = byId.get(sample.tool_id);
    const reason = (
      ['recent', 'rule', 'read', 'write', 'outside', 'custom'] as const
    ).find((value) => value === sample.reason);
    return {
      tool_id: sample.tool_id,
      tool_name: tool?.name ?? sample.tool_id.split('/').slice(1).join('/'),
      server_name: tool?.server_name ?? '',
      reason: reason ?? (tool?.read_only === false ? 'write' : 'read'),
      read_only: tool?.read_only === true,
      preview: { ...sample.preview, scope: 'proposed' },
    };
  });
}

@customElement('add-agent')
export class AddAgent extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  /** The separate confirmation for revoking or replacing a key. */
  @property({ attribute: false }) confirm: typeof confirmDialog = confirmDialog;

  @state() private step = 0;
  @state() private phase: Phase = 'editing';
  @state() private error = '';
  @state() private loadError = '';
  @state() private loading = true;

  // Identity.
  @state() private name = '';
  @state() private owner = '';
  @state() private owners: { id: string; name: string }[] = [];
  @state() private expires = 30;

  // Tools.
  @state() private tools: SelectableTool[] = [];
  @state() private query = '';
  @state() private reads = new Set<string>();
  @state() private writes = new Set<string>();
  /** Tools their server does not mark, which this person treats as reads. */
  @state() private trusted = new Set<string>();
  /** Names of chosen tools that a newer read of the servers took away. */
  @state() private dropped: string[] = [];
  @state() private allowWrites = false;
  @state() private workflows: Workflow[] = [];
  @state() private workflowId = '';
  @state() private workflowsFailed = false;

  // Review.
  @state() private review: AgentAccessReview | null = null;
  @state() private reviewing = false;
  /** Service sign-ins by server id: write-only, memory only. */
  private services = new Map<string, string>();

  // Verify.
  @state() private receipt: AgentAccessReceipt | null = null;
  /** Shown once. Cleared on close, on first use and on replacement. */
  @state() private token = '';
  @state() private showToken = false;
  @state() private mcpMode: McpMode = 'native';
  /** Which value was last copied, for the button's own feedback. */
  @state() private copied: '' | 'endpoint' | 'key' | 'snippet' | 'review' = '';
  @state() private checkedAt = '';
  @state() private checkFailed = false;
  @state() private connectTab: 'client' | 'terminal' = 'client';
  /** Waiting with nothing seen for a minute: say what usually goes wrong. */
  @state() private nothingYet = false;
  /** The operation in the address that could not be read for now. */
  @state() private resumeFailed = '';
  /** A reopened address whose setup is not this person's or is gone. */
  @state() private foreign = false;

  /** The key shown now was copied, so closing no longer loses it. */
  @state() private keyCopied = false;
  /** Somebody tried to close before the key was copied. */
  @state() private keepKey = false;

  private readonly draft = new FormDraft<TypedAgent>(this, {
    kind: 'agent',
    read: () => ({
      name: this.name,
      owner: this.owner,
      expires: this.expires,
      reads: [...this.reads],
      writes: [...this.writes],
      trusted: [...this.trusted],
      allowWrites: this.allowWrites,
      workflowId: this.workflowId,
      step: Math.min(this.step, 1),
    }),
    address: () => '/console/agents?dialog=add',
  });

  private operationId = newOperationId();
  /** When Verify started waiting, for the slower and final checks. */
  private waitingSince = 0;
  private lastCheck = 0;
  private reviewRead?: AbortController;
  private reviewGeneration = 0;
  private poll?: number;
  private readonly life = new AbortController();

  static styles = [
    ...toolsStyles,
    css`
      .steps {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .steps:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      .fields {
        display: grid;
        gap: var(--sl-spacing-medium);
      }
      label.field {
        display: grid;
        gap: var(--sl-spacing-x-small);
      }
      select,
      input[type='text'],
      input[type='search'],
      input[type='password'] {
        font: inherit;
        background: var(--console-surface);
        color: inherit;
        min-height: var(--target);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding-inline: var(--sl-spacing-small);
        max-width: 100%;
        min-width: 0;
      }
      small,
      .meta {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        line-height: 1.55;
      }
      p {
        margin: 0;
        line-height: 1.55;
      }
      fieldset {
        border: 0;
        margin: 0;
        padding: 0;
        display: grid;
        gap: var(--sl-spacing-2x-small);
        min-width: 0;
      }
      legend {
        font-weight: 600;
        padding: 0;
        margin-bottom: var(--sl-spacing-x-small);
      }
      .tool-list ~ .field {
        margin-top: var(--sl-spacing-small);
      }
      .tool-list {
        list-style: none;
        margin: 0;
        padding: 0;
        border-top: 1px solid var(--console-hairline);
      }
      .tool-list li {
        border-bottom: 1px solid var(--console-hairline);
      }
      .tool-list label {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        min-height: var(--target);
        overflow-wrap: anywhere;
        min-width: 0;
      }
      .tool-list input {
        margin: 0;
        accent-color: var(--console-action);
      }
      .line {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
        padding-block: var(--sl-spacing-x-small);
        border-bottom: 1px solid var(--console-hairline);
      }
      .line > span {
        min-width: 0;
        overflow-wrap: anywhere;
      }
      code {
        overflow-wrap: anywhere;
      }
      .paths {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small) var(--sl-spacing-medium);
      }
      .warning {
        border-left: 3px solid var(--sl-color-warning-600);
        padding-left: var(--sl-spacing-medium);
      }
      .chip {
        display: inline-flex;
        align-items: center;
        border-radius: 999px;
        padding: 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        border: 1px solid var(--console-hairline);
        white-space: nowrap;
      }
      .chip.success {
        color: var(--sl-color-success-600);
        border-color: currentColor;
      }
      .chip.warning {
        color: var(--sl-color-warning-600);
        border-color: currentColor;
      }
      .line sl-button {
        min-width: var(--target);
        min-height: var(--target);
      }
      footer {
        display: flex;
        width: 100%;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
        flex-wrap: wrap;
      }
      .paths > *,
      button.link {
        display: inline-flex;
        align-items: center;
        min-height: var(--target);
      }
      button.link {
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        color: var(--console-action);
        cursor: pointer;
      }
      button.link:hover {
        text-decoration: underline;
      }
      .all-tools summary {
        cursor: pointer;
        min-height: var(--target);
        display: flex;
        align-items: center;
        font-weight: 600;
      }
      .all-tools ul,
      .arrivals {
        list-style: none;
        margin: 0;
        padding: 0;
        max-height: 320px;
        overflow: auto;
      }
      .all-tools li {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: var(--sl-spacing-small);
        padding-block: var(--sl-spacing-2x-small);
      }
      .arrivals li {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-2x-small) var(--sl-spacing-small);
        border-left: 2px solid var(--console-hairline);
      }
      .arrivals li a {
        margin-inline-start: auto;
      }
      .note {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small);
      }
      .connect {
        display: grid;
        gap: var(--sl-spacing-x-small);
        padding-block: var(--sl-spacing-x-small);
        border-bottom: 1px solid var(--console-hairline);
      }
      .connect [role='tablist'] {
        display: flex;
        gap: var(--sl-spacing-medium);
        border-bottom: 1px solid var(--console-hairline);
      }
      .connect [role='tab'] {
        background: none;
        border: 0;
        border-bottom: 2px solid transparent;
        color: var(--console-meta-color);
        font: inherit;
        min-height: var(--target);
        padding: 0;
        cursor: pointer;
      }
      .connect [role='tab'][aria-selected='true'] {
        color: inherit;
        border-bottom-color: var(--console-action);
      }
      .connect pre {
        margin: 0;
        padding: var(--sl-spacing-small);
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-medium);
        overflow: auto;
        font-size: var(--console-text-meta);
      }
      .connect sl-button {
        justify-self: start;
      }
      footer .end {
        display: flex;
        gap: var(--sl-spacing-small);
        margin-inline-start: auto;
      }
    `,
  ];

  private get permitted(): boolean {
    const permissions = this.session?.permissions;
    return (
      hasPermission(permissions, 'manage_own_agents') &&
      hasPermission(permissions, 'view_tools') &&
      hasPermission(permissions, 'manage_tools')
    );
  }

  private get canWrite(): boolean {
    return hasPermission(this.session?.permissions, 'view_approvals');
  }

  private get live(): boolean {
    return (
      this.isConnected &&
      !!this.session &&
      !!this.membership &&
      !this.session.cache.disposed &&
      this.membership === getConsoleAuthIdentity() &&
      !this.life.signal.aborted
    );
  }

  private release?: () => void;
  private membership: string | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    this.membership = getConsoleAuthIdentity();
    // Signing out or switching account drops every pending secret.
    this.release = this.session?.cache.onDispose(this.retire);
    window.addEventListener('auth-change', this.authChanged);
    document.addEventListener('visibilitychange', this.visibility);
    window.addEventListener('beforeunload', this.beforeUnload);
  }

  /** The key is shown and only this page has it. */
  private get keyAtRisk(): boolean {
    return this.step === 3 && !!this.token && !this.keyCopied;
  }

  private readonly beforeUnload = (event: BeforeUnloadEvent): void => {
    if (this.live && this.keyAtRisk) event.preventDefault();
  };

  private readonly authChanged = (): void => {
    if (this.membership !== getConsoleAuthIdentity()) this.retire();
  };

  private readonly retire = (): void => {
    this.mcpMode = 'native';
    this.life.abort();
    this.reviewRead?.abort();
    this.stopPolling();
    this.discardSecrets();
    this.requestUpdate();
  };

  disconnectedCallback(): void {
    window.removeEventListener('auth-change', this.authChanged);
    document.removeEventListener('visibilitychange', this.visibility);
    window.removeEventListener('beforeunload', this.beforeUnload);
    this.release?.();
    this.retire();
    super.disconnectedCallback();
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (changed.has('session') && this.hasUpdated) this.retire();
    if (!this.permitted) {
      this.discardSecrets();
      this.review = null;
      this.reviewRead?.abort();
      ++this.reviewGeneration;
    }
    if (this.mcpMode === 'native') return;
    const previous = changed.get('receipt') as AgentAccessReceipt | undefined;
    if (
      changed.has('session') ||
      changed.has('step') ||
      (changed.has('receipt') &&
        (previous?.credential_id !== this.receipt?.credential_id ||
          previous?.endpoint !== this.receipt?.endpoint ||
          previous?.operation_id !== this.receipt?.operation_id ||
          !this.liveReceipt))
    )
      this.mcpMode = 'native';
  }

  protected firstUpdated(): void {
    const operation =
      new URLSearchParams(location.search).get(OPERATION_PARAM) ?? '';
    if (this.permitted && UUID_PATTERN.test(operation)) {
      this.loading = false;
      void this.resume(operation);
    } else if (this.permitted) void this.loadChoices();
    else this.loading = false;
  }

  protected updated(changed: PropertyValues): void {
    if (changed.has('step')) this.draft.stepped();
    if (changed.has('step') && this.step === 3) {
      this.draft.finish();
      this.rememberOperation();
      this.startPolling();
    }
    // Continue can turn disabled on the next step and drop focus. Land on
    // the step line instead, which names the step and any refusal.
    if (changed.has('step') && changed.get('step') !== undefined)
      this.renderRoot.querySelector<HTMLElement>('[data-step-status]')?.focus();
  }

  /** "Step 3 of 4 · Review · …", with a refused review named. */
  private stepLine(state: string): string {
    const refused =
      this.step === 2 &&
      !this.reviewing &&
      this.review &&
      !this.review.can_create;
    return `Step ${this.step + 1} of 4 · ${STEPS[this.step]} · ${
      refused ? 'This selection cannot be created.' : state
    }`;
  }

  /** Read owners, tools and workflows. Only permitted choices are cached. */
  private async loadChoices(): Promise<void> {
    this.loading = true;
    this.loadError = '';
    try {
      const [profile, rows, callers] = await Promise.all([
        getUserProfile(),
        getTools(),
        hasPermission(this.session.permissions, 'manage_agents')
          ? toolSetRequest<Caller[]>('/callers', 'GET').catch(() => [])
          : Promise.resolve([] as Caller[]),
      ]);
      if (!this.live) return;
      const people = callers
        .filter((caller) => caller.kind === 'users')
        .map((caller) => ({
          id: caller.user_id || caller.id,
          name: caller.name,
        }));
      if (!people.some((person) => person.id === profile.id))
        people.unshift({ id: profile.id, name: 'You' });
      this.owners = people;
      if (!this.owner) this.owner = profile.id;
      this.showTools(selectableTools(Array.isArray(rows) ? rows : []));
      // Without a marked read, only held calls can be offered.
      if (
        this.canWrite &&
        this.tools.length &&
        !this.tools.some((tool) => tool.read_only === true)
      )
        this.allowWrites = true;
      this.putBack();
    } catch {
      if (!this.live) return;
      this.loadError = 'Could not load available tools for this agent.';
    } finally {
      if (this.live) this.loading = false;
    }
    if (this.canWrite) void this.loadWorkflows();
  }

  private putBack(): void {
    const typed = this.draft.begin('new');
    if (!typed) return;
    this.name = typed.name;
    if (this.owners.some((person) => person.id === typed.owner))
      this.owner = typed.owner;
    this.expires = typed.expires;
    this.reads = new Set(typed.reads);
    this.writes = new Set(typed.writes);
    this.trusted = new Set(typed.trusted);
    this.allowWrites = typed.allowWrites && this.canWrite;
    this.workflowId = typed.workflowId;
    // A tool may be gone, or marked otherwise, since the draft was kept.
    this.showTools(this.tools);
    this.step = this.identityReady ? typed.step : 0;
  }

  private startOver(): void {
    this.draft.finish();
    this.name = '';
    this.owner = '';
    this.expires = 30;
    this.reads = new Set();
    this.writes = new Set();
    this.trusted = new Set();
    this.dropped = [];
    this.allowWrites = false;
    this.workflowId = '';
    this.review = null;
    this.error = '';
    this.step = 0;
    void this.loadChoices();
  }

  /**
   * Show a newer list of tools. A choice stays only while the server marks the
   * tool as it did when it was chosen; anything else is dropped by name.
   */
  private showTools(tools: SelectableTool[]): void {
    const names = new Map(this.tools.map((tool) => [tool.id, tool.name]));
    const marks = new Map(tools.map((tool) => [tool.id, tool.read_only]));
    const fits = {
      reads: (mark?: boolean | null) => mark === true,
      writes: (mark?: boolean | null) => mark === false || mark === null,
      trusted: (mark?: boolean | null) => mark === null,
    };
    const gone = new Set<string>();
    for (const kind of ['reads', 'writes', 'trusted'] as const) {
      const kept = [...this[kind]].filter((id) => {
        if (fits[kind](marks.get(id))) return true;
        gone.add(names.get(id) ?? id);
        return false;
      });
      if (kept.length < this[kind].size) this[kind] = new Set(kept);
    }
    this.tools = tools;
    this.dropped = [...gone];
    if (gone.size) this.review = null;
  }

  /** After a refused review: whether a chosen tool is marked otherwise now. */
  private async marksChanged(): Promise<boolean> {
    try {
      const rows = await getTools();
      if (!this.live || !Array.isArray(rows)) return false;
      this.showTools(selectableTools(rows));
      return this.dropped.length > 0;
    } catch {
      return false;
    }
  }

  private async loadWorkflows(): Promise<void> {
    this.workflowsFailed = false;
    try {
      const page = await request<{
        items: (Workflow & { default?: boolean })[];
      }>('/console/rules/directory?kind=workflows&limit=50');
      if (!this.live) return;
      this.workflows = page.items.map((item) => ({
        id: item.id,
        name: item.name,
      }));
      // One destination is not a choice, and the account's default is a safe one.
      if (!this.workflowId)
        this.workflowId =
          (
            page.items.find((item) => item.default) ??
            (page.items.length === 1 ? page.items[0] : undefined)
          )?.id ?? '';
      // The default route is not something the person typed.
      if (!this.draft.kept) this.draft.settle();
    } catch {
      if (this.live) this.workflowsFailed = true;
    }
  }

  private selection(): AgentAccessSelection {
    const writes = this.allowWrites ? [...this.writes] : [];
    return {
      operation_id: this.operationId,
      display_name: this.name.trim(),
      owner_user_id: this.owner,
      expires_in_days: this.expires,
      reads: [...this.reads],
      writes,
      ...(this.trusted.size ? { treat_as_read: [...this.trusted] } : {}),
      ...(writes.length ? { workflow_id: this.workflowId } : {}),
    };
  }

  private get identityReady(): boolean {
    const name = this.name.trim();
    return (
      !!name &&
      name.length <= 100 &&
      // Printable only, as the server checks.
      !/[\u0000-\u001f\u007f]/.test(name) &&
      !!this.owner
    );
  }

  private get toolsReady(): boolean {
    if ([this.reads, this.writes, this.trusted].some((set) => set.size > 50))
      return false;
    if (!this.allowWrites || !this.writes.size) return this.readCount > 0;
    return !!this.workflowId;
  }

  /** Tools that run without approval: marked reads and those treated as one. */
  private get readCount(): number {
    return this.reads.size + this.trusted.size;
  }

  private get servicesReady(): boolean {
    const review = this.review;
    if (!review) return false;
    return review.service_server_ids.every((id) => {
      const provider = review.providers.find((item) => item.server_id === id);
      const value = this.services.get(id) ?? '';
      if (!provider || !value.trim() || /[\r\n]/.test(value)) return false;
      return (
        provider.auth_type !== 'oauth' ||
        (value === value.trim() && !/[^ -~]/.test(value))
      );
    });
  }

  private get canCreate(): boolean {
    return (
      this.live &&
      this.permitted &&
      this.phase === 'editing' &&
      !this.reviewing &&
      !!this.review?.can_create &&
      this.servicesReady
    );
  }

  /** Match every proposed provider to an exact route before asking for a secret. */
  private matchesSelection(review: AgentAccessReview): boolean {
    const draft = this.selection();
    const servers = new Set(
      [...draft.reads, ...draft.writes, ...(draft.treat_as_read ?? [])].map(
        (route) => route.split('/')[0]
      )
    );
    const services = new Set(review.service_server_ids);
    if (services.size !== review.service_server_ids.length) return false;
    for (const provider of review.providers) {
      if (!servers.delete(provider.server_id)) return false;
      if (provider.mode !== 'service') {
        if (
          !['none', 'shared'].includes(provider.mode) ||
          provider.credential_kind != null ||
          provider.agent_key_header != null
        )
          return false;
        continue;
      }
      if (!services.delete(provider.server_id)) return false;
      if (provider.auth_type === 'oauth') {
        if (
          provider.credential_kind !== 'key' ||
          typeof provider.agent_key_header !== 'string' ||
          !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$/.test(provider.agent_key_header)
        )
          return false;
      } else if (
        !['api_key', 'bearer'].includes(provider.auth_type) ||
        (provider.credential_kind != null &&
          provider.credential_kind !== 'key') ||
        provider.agent_key_header != null
      )
        return false;
    }
    return servers.size === 0 && services.size === 0;
  }

  /** Read the authoritative review. Stale replies are ignored. */
  private async loadReview(keepError = false): Promise<void> {
    this.clearServices();
    this.review = null;
    this.reviewRead?.abort();
    const read = new AbortController();
    this.reviewRead = read;
    const generation = ++this.reviewGeneration;
    this.reviewing = true;
    if (!keepError) this.error = '';
    try {
      const review = await previewAgentAccess(this.selection(), read.signal);
      if (generation !== this.reviewGeneration || !this.live) return;
      if (!this.matchesSelection(review))
        throw new Error('Review the provider assignments again.');
      this.review = review;
    } catch (error) {
      if (generation !== this.reviewGeneration || !this.live) return;
      if ((error as Error).name === 'AbortError') return;
      this.review = null;
      if (
        error instanceof AgentAccessError &&
        [404, 409, 422].includes(error.status) &&
        (await this.marksChanged())
      ) {
        if (generation !== this.reviewGeneration || !this.live) return;
        // Back to the list: only the person can choose again.
        this.error = '';
        this.step = 1;
        return;
      }
      if (generation !== this.reviewGeneration || !this.live) return;
      this.error =
        error instanceof AgentAccessError
          ? error.message
          : 'Could not load a reliable preview.';
    } finally {
      if (generation === this.reviewGeneration && this.live)
        this.reviewing = false;
    }
  }

  /**
   * Test a call against the reviewed draft. Preview only: the server
   * predicts the call and nothing runs or is saved. A reply for another
   * revision means the review went stale, so the review is read again.
   */
  private testCall: TestDraft = async (call, signal) => {
    const reviewed = this.review;
    if (!this.live || !reviewed || this.phase !== 'editing')
      throw new Error('stale');
    let reply: AgentAccessReview;
    try {
      reply = await previewAgentAccess(this.selection(), signal, call);
    } catch (error) {
      if ((error as Error).name === 'AbortError') throw error;
      throw new ApiError(
        'Preview failed.',
        error instanceof AgentAccessError ? error.status : 0
      );
    }
    if (
      !this.live ||
      reply.revision !== reviewed.revision ||
      this.review !== reviewed ||
      !this.matchesSelection(reply)
    ) {
      if (this.live && this.review === reviewed) void this.loadReview();
      throw new Error('stale');
    }
    const row = reply.samples.find((sample) => sample.reason === 'custom');
    if (!row || row.tool_id !== call.tool_id) throw new Error('missing');
    // Only the prediction: the shared tester labels a before side "Now /
    // After recovery", which does not describe a new agent.
    return { preview: { ...row.preview, scope: 'proposed' } };
  };

  private async next(): Promise<void> {
    this.error = '';
    if (this.step === 0 && this.identityReady) this.step = 1;
    else if (this.step === 1 && this.toolsReady) {
      this.review = null;
      this.dropped = [];
      this.step = 2;
      await this.loadReview();
    } else if (this.step === 2) await this.create();
    else if (this.step === 3) this.done();
  }

  private back(): void {
    if (this.step === 0 || this.step === 3 || this.phase !== 'editing') return;
    this.reviewRead?.abort();
    this.reviewGeneration++;
    this.reviewing = false;
    this.clearServices();
    this.error = '';
    this.step -= 1;
  }

  private async create(): Promise<void> {
    const review = this.review;
    if (!this.live || !this.permitted) {
      this.discardSecrets();
      return;
    }
    if (!review || !this.canCreate) return;
    if (!navigator.onLine) {
      this.error = NOT_REACHED;
      return;
    }
    this.phase = 'creating';
    this.error = '';
    const services = review.service_server_ids.map((id) => ({
      server_id: id,
      token: this.services.get(id) ?? '',
    }));
    this.clearServices();
    try {
      const issued = await createAgentWithAccess(
        this.selection(),
        review.revision,
        services
      );
      if (!this.live || !this.permitted || this.phase !== 'creating') return;
      if (
        issued.operation_id !== this.operationId ||
        !issued.agent_id ||
        !issued.credential_id
      )
        throw new Error('Check the operation receipt.');
      this.token = issued.token ?? '';
      const { token: _secret, ...receipt } = issued;
      void _secret;
      this.receipt = receipt;
      this.phase = 'issued';
      this.step = 3;
      this.emit('agent-created', { agentId: receipt.agent_id });
    } catch (error) {
      if (!this.live) return;
      const failure =
        error instanceof AgentAccessError
          ? error
          : new AgentAccessError('The reply was lost.', 0, true);
      if (failure.uncertain || failure.status === 409) {
        await this.recover(failure);
        return;
      }
      this.phase = 'editing';
      this.error = failure.message;
      if (failure.status === 422 || failure.status === 404)
        void this.loadReview(true);
    }
  }

  /**
   * After a lost or ambiguous reply, ask the server what it kept. A missing
   * receipt never proves that nothing was written.
   */
  private async recover(failure?: AgentAccessError): Promise<void> {
    this.phase = 'checking';
    try {
      const receipt = await readAgentAccess(this.operationId);
      if (!this.live) return;
      if (
        receipt.operation_id !== this.operationId ||
        (receipt.state !== 'cancelled' &&
          (!receipt.agent_id || !receipt.credential_id))
      )
        throw new Error('Check the operation receipt.');
      this.clearServices();
      this.receipt = receipt;
      this.token = '';
      this.phase = 'issued';
      this.step = 3;
      if (receipt.agent_id)
        this.emit('agent-created', { agentId: receipt.agent_id });
    } catch (error) {
      if (!this.live) return;
      const status = error instanceof AgentAccessError ? error.status : 0;
      if (failure?.status === 409 && status === 404) {
        // A plain conflict with nothing saved: review again.
        this.phase = 'editing';
        this.error = failure.message;
        void this.loadReview(true);
        return;
      }
      this.phase = 'unconfirmed';
      this.error =
        'Could not confirm whether the agent was created. Check again, or cancel to stop a late creation.';
    }
  }

  /**
   * Check every 5 s for the first 10 minutes of waiting, then every 30 s,
   * and stop after 60 minutes. Paused while the tab is hidden; Check now
   * reads once at any time. One interval ticks; each tick decides.
   */
  private startPolling(): void {
    this.stopPolling();
    if (this.receipt?.state !== 'waiting') return;
    if (!this.waitingSince) this.waitingSince = Date.now();
    this.lastCheck = Date.now();
    this.poll = window.setInterval(() => this.tick(), FIRST_USE_POLL_MS);
  }

  private tick(): void {
    if (this.receipt?.state !== 'waiting') return this.stopPolling();
    const now = Date.now();
    const waited = now - this.waitingSince;
    if (waited >= STOP_POLL_AFTER_MS) return this.stopPolling();
    if (
      waited >= NOTHING_YET_AFTER_MS &&
      !this.receipt.connected_at &&
      !this.receipt.arrivals?.length
    )
      this.nothingYet = true;
    if (document.hidden) return;
    const every =
      waited < SLOW_POLL_AFTER_MS ? FIRST_USE_POLL_MS : SLOW_POLL_MS;
    // A tick may come a little early; never skip a 5 s check for that.
    if (
      every > FIRST_USE_POLL_MS &&
      now - this.lastCheck < every - FIRST_USE_POLL_MS / 2
    )
      return;
    this.lastCheck = now;
    void this.checkFirstUse();
  }

  private stopPolling(): void {
    if (this.poll !== undefined) window.clearInterval(this.poll);
    this.poll = undefined;
  }

  /** Hidden: ticks skip their read. Shown again: check once at once. */
  private readonly visibility = (): void => {
    if (document.hidden || this.step !== 3) return;
    if (this.receipt?.state !== 'waiting' || this.poll === undefined) return;
    this.lastCheck = Date.now();
    void this.checkFirstUse();
  };

  /** One read now, whatever the schedule says. */
  private async checkNow(): Promise<void> {
    this.lastCheck = Date.now();
    await this.checkFirstUse();
  }

  /** Put the operation in the address so closing the dialog keeps the check. */
  private rememberOperation(): void {
    const url = new URL(location.href);
    if (url.searchParams.get(OPERATION_PARAM) === this.operationId) return;
    url.searchParams.set(OPERATION_PARAM, this.operationId);
    history.replaceState(history.state, '', url);
  }

  private forgetOperation(): void {
    const url = new URL(location.href);
    if (!url.searchParams.has(OPERATION_PARAM)) return;
    url.searchParams.delete(OPERATION_PARAM);
    history.replaceState(history.state, '', url);
  }

  /**
   * Reopen the check from the address: Verify without the key. The server
   * answers the same for another person's setup and for an unknown one.
   */
  private async resume(operation: string): Promise<void> {
    this.operationId = operation;
    this.resumeFailed = '';
    this.phase = 'checking';
    try {
      const receipt = await readAgentAccess(operation, this.life.signal);
      if (!this.live) return;
      if (
        receipt.operation_id !== operation ||
        receipt.state === 'cancelled' ||
        !receipt.agent_id ||
        !receipt.credential_id
      )
        throw new AgentAccessError('Unknown setup.', 404);
      this.receipt = receipt;
      this.name = receipt.agent_name ?? '';
      this.token = '';
      this.phase = 'issued';
      this.step = 3;
    } catch (error) {
      if ((error as Error).name === 'AbortError' || !this.live) return;
      // Only "not found" or "not allowed" means the setup is gone or not
      // this person's; anything else may pass, so offer to read it again.
      const status = error instanceof AgentAccessError ? error.status : 0;
      if (status === 403 || status === 404) {
        this.phase = 'cancelled';
        this.foreign = true;
      } else this.resumeFailed = operation;
    }
  }

  /** Waiting until a real request on this key reaches the gateway. */
  private async checkFirstUse(): Promise<void> {
    const current = this.receipt;
    if (!this.live || !this.permitted || !current?.credential_id) return;
    try {
      const receipt = await readAgentAccess(this.operationId, this.life.signal);
      if (!this.live || !this.permitted || current !== this.receipt) return;
      if (
        receipt.operation_id !== this.operationId ||
        receipt.agent_id !== current.agent_id ||
        receipt.credential_id !== current.credential_id
      ) {
        this.checkFailed = true;
        return;
      }
      this.checkFailed = false;
      this.checkedAt = new Date().toLocaleTimeString();
      // Arrivals already shown stay when the next read has none.
      this.receipt =
        receipt.state === 'waiting' && !receipt.arrivals && current.arrivals
          ? { ...receipt, arrivals: current.arrivals }
          : receipt;
      if (receipt.connected_at || receipt.arrivals?.length)
        this.nothingYet = false;
      if (receipt.state !== 'waiting') {
        this.stopPolling();
        // The key did its job or can no longer be used: stop showing it.
        this.token = '';
        this.showToken = false;
      }
    } catch (error) {
      if ((error as Error).name === 'AbortError' || !this.live) return;
      this.checkFailed = true;
    }
  }

  /** Revoke the lost key and show its replacement once. */
  private async replaceKey(): Promise<void> {
    const receipt = this.receipt;
    if (!receipt?.credential_id || !receipt.revision) return;
    const confirmed = await this.confirm({
      title: 'Replace lost key',
      message:
        'The current key stops working now. A new key is shown once in its place.',
      confirmLabel: 'Replace key',
      consoleForm: true,
    });
    if (
      !confirmed ||
      !this.live ||
      !this.permitted ||
      receipt !== this.receipt ||
      this.phase !== 'issued'
    )
      return;
    this.error = '';
    this.phase = 'creating';
    try {
      const issued = await replaceAgentKey(
        this.operationId,
        receipt.credential_id,
        receipt.revision
      );
      if (!this.live || !this.permitted || this.phase !== 'creating') return;
      if (
        issued.operation_id !== this.operationId ||
        issued.agent_id !== receipt.agent_id ||
        !issued.credential_id ||
        issued.credential_id === receipt.credential_id ||
        issued.state !== 'waiting'
      )
        throw new Error('Check the replacement receipt.');
      this.token = issued.token ?? '';
      this.keyCopied = this.keepKey = false;
      const { token: _secret, ...next } = issued;
      void _secret;
      this.receipt = next;
      this.showToken = false;
      // A new key waits from now: fast checks again, no stale hint.
      this.waitingSince = 0;
      this.nothingYet = false;
      this.startPolling();
    } catch (error) {
      if (!this.live) return;
      this.error =
        error instanceof AgentAccessError
          ? error.message
          : 'Could not replace the key.';
      // A lost replacement reply: read the metadata again, never the key.
      await this.checkFirstUse();
    } finally {
      if (this.live) this.phase = 'issued';
    }
  }

  /** Revoke the pending key, or block a creation still in flight. */
  private async revoke(): Promise<boolean> {
    if (!this.live || !this.permitted) return false;
    try {
      const receipt = await cancelAgentAccess(
        this.operationId,
        this.receipt?.credential_id
      );
      if (!this.live) return true;
      if (
        receipt.operation_id !== this.operationId ||
        (this.receipt && receipt.credential_id !== this.receipt.credential_id)
      )
        throw new Error('Check the revocation receipt.');
      this.receipt = this.receipt ? { ...this.receipt, ...receipt } : receipt;
      this.token = '';
      this.stopPolling();
      return true;
    } catch (error) {
      if (!this.live) return false;
      this.error =
        error instanceof AgentAccessError
          ? error.message
          : 'Could not revoke the key.';
      return false;
    }
  }

  /** `discard` is the Cancel button. Every other way out keeps the draft. */
  private async cancelSetup(discard = false): Promise<void> {
    const pending =
      this.phase === 'creating' ||
      this.phase === 'checking' ||
      this.phase === 'unconfirmed';
    if (this.step === 3 && this.receipt?.state === 'waiting') {
      const confirmed = await this.confirm({
        title: 'Revoke key and cancel',
        message:
          'The Preloop key stops working now. The agent, its history and separate provider connections stay. Disconnect those from the agent’s Access page.',
        confirmLabel: 'Revoke key',
        consoleForm: true,
      });
      if (!confirmed) return;
      if (await this.revoke()) this.close();
      return;
    }
    if (pending) {
      // Stop a creation whose reply has not arrived from finishing later.
      if (!(await this.revoke())) return;
    }
    if (discard) this.draft.finish();
    this.close();
  }

  private done(): void {
    this.close();
  }

  /** Copy without echoing the value anywhere else. */
  private async copy(
    value: string,
    what: 'endpoint' | 'key' | 'snippet' | 'review'
  ): Promise<void> {
    try {
      if (!this.live || !this.permitted) return;
      await navigator.clipboard.writeText(value);
      if (!this.live) return;
      this.copied = what;
      if (what === 'key' && value === this.token) this.keyCopied = true;
    } catch {
      if (this.live)
        this.error =
          what === 'key'
            ? 'Could not copy the key. Use Show and copy it by hand.'
            : what === 'snippet'
              ? 'Could not copy the snippet.'
              : 'Could not copy the endpoint.';
    }
  }

  private clearServices(): void {
    this.services.clear();
    this.renderRoot
      ?.querySelectorAll<HTMLInputElement>('input[data-service]')
      .forEach((input) => {
        input.value = '';
      });
  }

  private discardSecrets(): void {
    this.token = '';
    this.showToken = false;
    this.clearServices();
  }

  private close = (): void => {
    this.draft.setAside();
    this.stopPolling();
    this.discardSecrets();
    this.forgetOperation();
    this.phase = this.phase === 'issued' ? 'issued' : 'cancelled';
    this.emit('setup-close', { agentId: this.receipt?.agent_id });
  };

  private emit(name: string, detail: Record<string, unknown>): void {
    this.dispatchEvent(
      new CustomEvent(name, { detail, bubbles: true, composed: true })
    );
  }

  private toggle(
    set: 'reads' | 'writes' | 'trusted',
    id: string,
    on: boolean
  ): void {
    const next = new Set(this[set]);
    if (on) next.add(id);
    else next.delete(id);
    this[set] = next;
    // A tool runs without approval or waits for it, never both.
    const other = set === 'trusted' ? 'writes' : 'trusted';
    if (on && set !== 'reads' && this[other].has(id)) {
      const left = new Set(this[other]);
      left.delete(id);
      this[other] = left;
    }
    this.review = null;
  }

  private renderIdentity(): unknown {
    return html`<fieldset>
        <legend>How this agent connects</legend>
        <div class="choice">
          <label
            ><input type="radio" name="mode" checked />
            <span
              ><b>Dedicated API key</b>
              <small
                >Connect your production agent. No CLI or model setup.</small
              ></span
            ></label
          >
        </div>
      </fieldset>
      <label class="field"
        >Agent name
        <input
          type="text"
          name="display_name"
          data-agent-field="name"
          maxlength="100"
          autocomplete="off"
          required
          .value=${this.name}
          @input=${(e: Event) => {
            this.name = (e.target as HTMLInputElement).value;
            this.review = null;
          }}
        />
        <small>Shown in cases, approvals and the audit log.</small>
      </label>
      <label class="field"
        >Owner
        <select
          name="owner"
          ?disabled=${this.owners.length < 2}
          @change=${(e: Event) => {
            this.owner = (e.target as HTMLSelectElement).value;
            this.review = null;
          }}
        >
          ${this.owners.map(
            (person) =>
              html`<option
                value=${person.id}
                ?selected=${person.id === this.owner}
              >
                ${person.name}
              </option>`
          )}
        </select>
        <small>The agent stays within its owner’s limits.</small>
      </label>
      <label class="field"
        >Key expiry
        <select
          name="expires"
          @change=${(e: Event) => {
            this.expires = Number((e.target as HTMLSelectElement).value);
            this.review = null;
          }}
        >
          ${EXPIRY_DAYS.map(
            (days) =>
              html`<option value=${days} ?selected=${days === this.expires}>
                ${plural(days, 'day')}
              </option>`
          )}
        </select>
      </label>
      <p class="meta">Model routing stays off. This agent uses tools only.</p>`;
  }

  /** Other ways in, for a person who wants an app or an existing agent. */
  private renderPaths(): unknown {
    return html`
      <div class="paths meta">
        <a href="/console/agents/connections?dialog=connect">Connect an app</a>
        ${
          hasPermission(this.session.permissions, 'manage_agents')
            ? html`<a href="/console/agents?dialog=onboard"
                >Onboard existing agents</a
              >`
            : nothing
        }
        <button
          type="button"
          class="link"
          data-other-setup
          @click=${() => this.emit('other-setup', {})}
        >
          Other setups
        </button>
      </div>
    `;
  }

  private matchesQuery(tool: SelectableTool): boolean {
    const q = this.query.trim().toLocaleLowerCase();
    return (
      !q ||
      tool.name.toLocaleLowerCase().includes(q) ||
      tool.server_name.toLocaleLowerCase().includes(q)
    );
  }

  private renderToolRows(
    kind: 'reads' | 'writes' | 'trusted',
    rows: SelectableTool[]
  ): unknown {
    const matched = rows.filter((tool) => this.matchesQuery(tool));
    const shown = matched.slice(0, VISIBLE_TOOLS);
    const chosen = this[kind];
    return html`<ul class="tool-list" data-list=${kind}>
        ${shown.map(
          (tool) =>
            html`<li>
              <label
                ><input
                  type="checkbox"
                  data-tool=${tool.id}
                  .checked=${chosen.has(tool.id)}
                  @change=${(e: Event) =>
                    this.toggle(
                      kind,
                      tool.id,
                      (e.target as HTMLInputElement).checked
                    )}
                />
                <span
                  >${tool.name}
                  <small
                    >·
                    ${tool.server_name}${kind === 'writes' && tool.read_only === null ? ' · Not marked' : ''}</small
                  ></span
                ></label
              >
            </li>`
        )}
      </ul>
      <small role="status"
        >${
          matched.length > shown.length
            ? `Showing ${shown.length} of ${matched.length}. Search to narrow.`
            : `${plural(matched.length, 'tool')}`
        }${chosen.size ? ` · ${chosen.size} chosen` : ''}</small
      >`;
  }

  private renderTools(): unknown {
    const reads = this.tools.filter((tool) => tool.read_only === true);
    // A server that does not say what a tool does cannot vouch for it, so the
    // call waits for a decision like any other change.
    const writes = this.tools.filter((tool) => tool.read_only !== true);
    const unhinted = writes.filter((tool) => tool.read_only === null);
    const unmarked = unhinted.length;
    if (!this.tools.length)
      return html`<p>
        Create a restricted selection to use with a dedicated key. No server
        tools are available yet.
        <a href="/console/tools?add_server=1">Connect a server</a>
      </p>`;
    return html`${
        this.dropped.length
          ? html`<p role="status" data-dropped>
              No longer chosen: ${this.dropped.join(', ')}. The server marks
              ${this.dropped.length === 1 ? 'it' : 'them'} differently now, or
              no longer offers ${this.dropped.length === 1 ? 'it' : 'them'}.
            </p>`
          : nothing
      }
      <fieldset>
        <legend>Access</legend>
        <div class="choice">
          <label
            ><input
              type="radio"
              name="writes"
              .checked=${!this.allowWrites}
              @change=${() => {
                this.allowWrites = false;
                this.review = null;
              }}
            />
            <span
              ><b>Read only</b>
              <small>Allow the named reads. Refuse every write.</small></span
            ></label
          >
        </div>
        ${
          this.canWrite
            ? html`<div class="choice">
                <label
                  ><input
                    type="radio"
                    name="writes"
                    data-allow-writes
                    .checked=${this.allowWrites}
                    ?disabled=${!writes.length}
                    @change=${() => {
                      this.allowWrites = true;
                      this.review = null;
                    }}
                  />
                  <span
                    ><b>Also allow chosen tools, with approval</b>
                    <small
                      >Each call to one of these waits until a person approves
                      it.</small
                    ></span
                  ></label
                >
              </div>`
            : nothing
        }
      </fieldset>
      <label class="field"
        >Search tools
        <input
          type="search"
          .value=${this.query}
          @input=${(e: Event) =>
            (this.query = (e.target as HTMLInputElement).value)}
        />
      </label>
      <section aria-label="Reads">
        <strong>Reads</strong>
        ${
          reads.length
            ? this.renderToolRows('reads', reads)
            : html`<p class="meta">
                No tool on your servers is marked as a read.
              </p>`
        }
      </section>
      ${
        this.allowWrites
          ? html`<section aria-label="Tools held for approval">
              <strong>Held for approval</strong>
              ${
                unmarked
                  ? html`<p class="meta" data-unhinted>
                      ${plural(unmarked, 'tool')} here
                      ${unmarked === 1 ? 'does' : 'do'} not say whether
                      ${unmarked === 1 ? 'it changes' : 'they change'} anything,
                      so every call waits for approval. If you know that one
                      only reads, choose it under Treat as read below.
                    </p>`
                  : nothing
              }
              ${this.renderToolRows('writes', writes)}
              <label class="field"
                >Approval route
                <select
                  name="workflow"
                  @change=${(e: Event) => {
                    this.workflowId = (e.target as HTMLSelectElement).value;
                    this.review = null;
                  }}
                >
                  <option value="" ?selected=${!this.workflowId}>
                    Choose a route
                  </option>
                  ${this.workflows.map(
                    (flow) =>
                      html`<option
                        value=${flow.id}
                        ?selected=${flow.id === this.workflowId}
                      >
                        ${routeChoiceLabel(flow, this.workflows)}
                      </option>`
                  )}
                </select>
                ${
                  this.workflowsFailed
                    ? html`<small role="alert"
                        >Could not load approval routes.
                        <button
                          type="button"
                          class="link"
                          @click=${() => this.loadWorkflows()}
                        >
                          Retry
                        </button></small
                      >`
                    : !this.workflows.length
                      ? html`<small
                          >No route yet. Keep read only or
                          <a href="/console/inbox/approval-routes"
                            >create a route</a
                          >.</small
                        >`
                      : nothing
                }
              </label>
            </section>`
          : nothing
      }
      ${
        !this.allowWrites && unmarked
          ? html`<p class="meta" data-unhinted>
              ${plural(unmarked, 'tool')} not marked as a read or a change can
              be chosen
              ${this.canWrite ? 'with approval, above.' : 'by someone who may set approvals.'}
            </p>`
          : nothing
      }
      ${
        unmarked
          ? html`<details data-treat-as-read ?open=${this.trusted.size > 0}>
              <summary>
                Treat as read · ${plural(unmarked, 'tool')} not marked
              </summary>
              <p class="meta">
                The server does not say whether
                ${unmarked === 1 ? 'this tool changes' : 'these tools change'}
                anything. Choose one here only if you know that it just reads:
                its calls run without approval. This ends if the server later
                marks it as a change.
              </p>
              ${this.renderToolRows('trusted', unhinted)}
            </details>`
          : nothing
      }
      <p class="meta">
        Tools you do not choose, and Preloop’s own tools, stay out. Other limits
        on the owner still apply.
      </p>`;
  }

  private renderReview(): unknown {
    const review = this.review;
    if (this.reviewing && !review)
      return html`<div aria-busy="true" class="fields">
        <sl-skeleton effect="none"></sl-skeleton>
        <sl-skeleton effect="none"></sl-skeleton>
        <sl-skeleton effect="none"></sl-skeleton>
      </div>`;
    if (!review)
      return html`<p class="meta">
        Could not load a reliable preview. Your choices are kept.
        <sl-button size="small" @click=${() => this.loadReview()}
          >Check again</sl-button
        >
      </p>`;
    const name = this.name.trim();
    const writes = this.allowWrites ? this.writes.size : 0;
    const reads = this.readCount;
    const sentence = writes
      ? `${reads ? `${name} can run ${plural(reads, 'named read')}. ` : ''}${plural(writes, 'chosen tool')} ${writes === 1 ? 'waits' : 'wait'} for approval on every call. Every other tool is refused.`
      : `Only the ${plural(reads, 'named read')} will be available to ${name}.`;
    const trusted = this.tools.filter((tool) => this.trusted.has(tool.id));
    return html`<p data-review-sentence>${sentence}</p>
      ${
        trusted.length
          ? html`<p class="meta" data-review-trusted>
              You treat ${trusted.map((tool) => tool.name).join(', ')} as
              ${trusted.length === 1 ? 'a read' : 'reads'}. The server does not
              say so.
            </p>`
          : nothing
      }
      <div class="line">
        <span>Tool selection</span
        ><span class="meta">${review.selection_name}</span>
      </div>
      ${review.providers.map(
        (provider) =>
          html`<div class="line" data-provider=${provider.server_id}>
            <span>${provider.server_name}</span>
            <span class="meta"
              >${
                provider.mode === 'service'
                  ? provider.auth_type === 'oauth'
                    ? 'Dedicated API key · ' +
                      (provider.agent_key_header === 'Authorization'
                        ? 'Bearer token in Authorization'
                        : 'Raw key in ' + provider.agent_key_header)
                    : provider.auth_type === 'bearer'
                      ? 'Dedicated bearer token'
                      : 'Dedicated API key'
                  : provider.mode === 'shared'
                    ? 'Shared connection'
                    : 'No sign-in is used'
              }</span
            >
          </div>`
      )}
      ${review.service_server_ids.map((id) => {
        const provider = review.providers.find((p) => p.server_id === id);
        return html`<label class="field"
          >${provider?.auth_type === 'oauth' ? 'Restricted API key' : 'Service sign-in'}
          for ${provider?.server_name ?? 'this server'}
          <input
            type="password"
            autocomplete="off"
            data-service=${id}
            ?disabled=${this.phase !== 'editing' || this.reviewing}
            maxlength="8192"
            @input=${(e: Event) => {
              if (
                this.review !== review ||
                !this.live ||
                this.phase !== 'editing' ||
                this.reviewing
              )
                return;
              this.services.set(id, (e.target as HTMLInputElement).value);
              this.requestUpdate();
            }}
          />
          <small
            >Saved encrypted for this agent only. Never your own sign-in.</small
          >
        </label>`;
      })}
      ${
        review.workflow
          ? html`<div class="line" data-workflow>
              <span>${approvalRouteLabel(review.workflow.name)}</span>
              <span class="meta"
                >${review.workflow.reviewers} ·
                ${review.workflow.ready ? 'Ready' : 'Not ready'}</span
              >
            </div>`
          : nothing
      }
      ${this.renderReviewEndpoint(review)} ${this.renderAllTools(review)}
      <what-this-allows
        review
        heading="What this allows"
        .allowCustom=${false}
        .samples=${reviewSamples(review, this.tools)}
      ></what-this-allows>
      ${
        this.phase === 'editing'
          ? keyed(
              review.revision,
              html`<effective-access-preview
                collapsed
                data-custom-call
                .testDraft=${this.testCall}
              ></effective-access-preview>`
            )
          : nothing
      }
      ${
        review.can_create
          ? nothing
          : html`<p class="warning" data-cannot-create>
              This selection cannot be created. A write needs a ready workflow,
              and every tool must stay within the owner’s limits.
            </p>`
      }`;
  }

  /** The address the agent will use, before anything is created. No key. */
  private renderReviewEndpoint(review: AgentAccessReview): unknown {
    const url = endpointUrl(review.endpoint);
    if (!url) return nothing;
    return html`<div class="line" data-review-endpoint>
        <span>Tool endpoint <code>${url}</code></span>
        <sl-button
          size="small"
          data-copy="review-endpoint"
          @click=${() => this.copy(url, 'review')}
          >${this.copied === 'review' ? 'Copied' : 'Copy endpoint'}</sl-button
        >
      </div>
      <small
        >Starts working when you create the agent. The key is created then and
        shown once.</small
      >`;
  }

  /** Every chosen tool with what will happen to it, from the person's choices. */
  private renderAllTools(review: AgentAccessReview): unknown {
    const byId = new Map(this.tools.map((tool) => [tool.id, tool]));
    const label = (id: string) => {
      const tool = byId.get(id);
      return tool
        ? `${tool.server_name} · ${tool.name}`
        : id.split('/').slice(1).join('/');
    };
    const writes = this.allowWrites ? [...this.writes] : [];
    const workflow =
      this.workflows.find((item) => item.id === this.workflowId)?.name ??
      review.workflow?.name ??
      '';
    return html`<details class="all-tools" data-all-tools>
      <summary>All ${plural(this.readCount + writes.length, 'tool')}</summary>
      <ul>
        ${[...this.reads, ...this.trusted].map(
          (id) =>
            html`<li data-tool=${id}>
              <code>${label(id)}</code><span class="chip success">Allowed</span>
            </li>`
        )}
        ${writes.map(
          (id) =>
            html`<li data-tool=${id}>
              <code>${label(id)}</code
              ><span
                >${workflow ? html`<span class="meta">${workflow}</span> ` : nothing}<span
                  class="chip"
                  >Held</span
                ></span
              >
            </li>`
        )}
      </ul>
      <p class="meta">Every other tool is refused.</p>
    </details>`;
  }

  /** Two snippets to paste, for the address shown above them. Never the key. */
  private renderConnect(url: string): unknown {
    const snippets = connectSnippets(url);
    const text =
      this.connectTab === 'client' ? snippets.client : snippets.terminal;
    const tab = (id: 'client' | 'terminal', label: string) =>
      html`<button
        type="button"
        role="tab"
        id="connect-${id}"
        aria-selected=${this.connectTab === id}
        aria-controls="connect-panel"
        tabindex=${this.connectTab === id ? 0 : -1}
        @click=${() => {
          this.connectTab = id;
          this.copied = '';
        }}
        @keydown=${(event: KeyboardEvent) => {
          if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
          event.preventDefault();
          this.connectTab = id === 'client' ? 'terminal' : 'client';
          this.copied = '';
          void this.updateComplete.then(() =>
            this.renderRoot
              .querySelector<HTMLElement>(`#connect-${this.connectTab}`)
              ?.focus()
          );
        }}
      >
        ${label}
      </button>`;
    return html`<section class="connect" data-connect aria-label="Connect">
      <b>Connect</b>
      <div role="tablist" aria-label="Snippet">
        ${tab('client', 'MCP client')} ${tab('terminal', 'Terminal check')}
      </div>
      <pre
        id="connect-panel"
        role="tabpanel"
        aria-labelledby="connect-${this.connectTab}"
        tabindex="0"
        data-snippet=${this.connectTab}
      ><code>${text}</code></pre>
      <sl-button
        size="small"
        data-copy="snippet"
        @click=${() => this.copy(text, 'snippet')}
        >${this.copied === 'snippet' ? 'Copied' : 'Copy snippet'}</sl-button
      >
      <small
        >The snippets read the key from PRELOOP_API_KEY. Set it where the agent
        runs. If your client cannot read it from there, put the key in its
        place.</small
      >
    </section>`;
  }

  /** Waiting, Connected, each arrival, then Verified; announced as it changes. */
  private renderFirstCall(receipt: AgentAccessReceipt): unknown {
    const state = receipt.state;
    const first = receipt.first_use;
    const waiting = state === 'waiting';
    const arrivals = waiting ? (receipt.arrivals ?? []) : [];
    const used = waiting ? receipt.connected_at : undefined;
    const connected = !!used || arrivals.length > 0;
    const agent = receipt.agent_name || this.name.trim() || 'this agent';
    const words = first
      ? html` · ${first.tool_name} ·
          <a href=${auditHref({ event: first.case_id })}>Open audit event</a>`
      : waiting && connected
        ? ` · ${used ? `The key was used at ${clock(used)}. ` : ''}${
            arrivals.length
              ? `${arrivals.length === 1 ? 'One call' : plural(arrivals.length, 'call')} arrived.`
              : 'No tool call yet. Listing tools does not count.'
          }`
        : waiting
          ? ' · Waiting for a request on this key.'
          : '';
    const chip = waiting
      ? connected
        ? 'Connected'
        : 'Waiting'
      : {
          waiting: 'Waiting',
          verified: 'Verified',
          revoked: 'Revoked',
          expired: 'Expired',
          changed: 'Access changed',
          cancelled: 'Cancelled',
        }[state];
    return html`<div role="status" data-first-call>
      <div class="line" data-first-use>
        <span>First call${words}</span>
        <span
          class="chip ${state === 'verified' ? 'success' : waiting ? 'warning' : ''}"
          data-chip
          >${chip}</span
        >
      </div>
      ${
        arrivals.length
          ? html`<ul class="arrivals" data-arrivals>
              ${arrivals.map(
                (call) =>
                  html`<li data-arrival=${call.result}>
                    <code>${call.tool_name}</code>
                    <span
                      class="chip ${call.result === 'allowed' ? 'success' : ''}"
                      >${ARRIVAL_WORDS[call.result]}</span
                    >
                    <span>as ${agent}</span>
                    <span class="meta">${clock(call.at)}</span>
                    <a href=${auditHref({ event: call.case_id })}
                      >Open audit event</a
                    >
                  </li>`
              )}
            </ul>`
          : nothing
      }
      ${
        arrivals.some((call) => call.result === 'held')
          ? html`<p class="note" data-held>
              This call arrived as ${agent} and is held for approval. Setup
              completes on the first ${this.proof} that runs.
            </p>`
          : nothing
      }
      ${
        waiting && this.nothingYet && !connected
          ? html`<p class="meta" data-nothing-yet>
              Nothing yet? The agent must send the key as a bearer token to this
              exact endpoint.
            </p>`
          : nothing
      }
    </div>`;
  }

  /** Only offer a variant of the exact scoped endpoint in a live receipt. */
  private get liveReceipt(): boolean {
    return (
      this.receipt?.state === 'waiting' || this.receipt?.state === 'verified'
    );
  }

  private renderVerify(): unknown {
    const receipt = this.receipt;
    if (!receipt) return nothing;
    const state = receipt.state;
    const endpoint =
      !this.session.enabled || this.liveReceipt
        ? endpointUrl(receipt.endpoint)
        : '';
    const slug =
      this.session.enabled && endpoint
        ? receipt.endpoint?.match(/^\/mcp\/v1\/sets\/([a-zA-Z0-9_-]+)$/)?.[1]
        : undefined;
    const url = slug ? mcpEndpoint(slug, this.mcpMode) : endpoint;
    return html`<p role="status" data-created>
        ${
          this.token
            ? 'Agent and key created. Store this key now. It appears only once.'
            : state === 'verified'
              ? 'Agent and key created.'
              : 'Agent and key created. The key cannot be shown again.'
        }
      </p>
      ${
        slug
          ? mcpModeSelector(this.mcpMode, (mode) => {
              this.copied = '';
              this.mcpMode = mode;
            })
          : nothing
      }
      ${
        url
          ? html`<div class="line">
              <span>Tool endpoint <code data-endpoint>${url}</code></span>
              <sl-button
                size="small"
                data-copy="endpoint"
                @click=${() => this.copy(url, 'endpoint')}
                >${this.copied === 'endpoint' ? 'Copied' : 'Copy endpoint'}</sl-button
              >
            </div>`
          : nothing
      }
      ${
        this.token
          ? html`<div class="line" data-key>
                <span
                  >API key
                  <code
                    @copy=${() => {
                      // Selected and copied by hand, while it is readable.
                      if (this.showToken) this.keyCopied = true;
                    }}
                    >${this.showToken ? this.token : '•'.repeat(24)}</code
                  ></span
                >
                <span>
                  <sl-button
                    size="small"
                    @click=${() => (this.showToken = !this.showToken)}
                    >${this.showToken ? 'Hide' : 'Show'}</sl-button
                  >
                  <sl-button
                    size="small"
                    data-copy="key"
                    @click=${() => this.copy(this.token, 'key')}
                    >${this.copied === 'key' ? 'Copied' : 'Copy key'}</sl-button
                  >
                </span>
              </div>
              ${this.keepKey && !this.keyCopied ? html`<p role="alert" class="warning" data-keep-key>Copy the key first. It is shown only once. Press Done to close without it.</p>` : nothing}
              <small
                >Send it as a bearer token. It is not part of the
                endpoint.</small
              >`
          : state === 'waiting' || state === 'expired'
            ? html`<div class="line">
                <span>API key · Hidden. Replace it if it was lost.</span>
                <sl-button
                  size="small"
                  data-replace
                  ?disabled=${this.phase === 'creating'}
                  @click=${() => this.replaceKey()}
                  >Replace lost key</sl-button
                >
              </div>`
            : nothing
      }
      ${url && this.liveReceipt ? this.renderConnect(url) : nothing}
      ${this.renderFirstCall(receipt)}
      ${
        state === 'waiting'
          ? html`<div class="line checked">
              <small
                >${this.checkFailed ? 'Could not check. ' : ''}${this.checkedAt ? `Checked ${this.checkedAt}. ` : ''}A
                preview never counts. Only a real ${this.proof} on this key
                completes setup.</small
              >
              <sl-button
                size="small"
                data-check-now
                @click=${() => this.checkNow()}
                >Check now</sl-button
              >
            </div>`
          : nothing
      }
      ${
        receipt.agent_id &&
        this.review?.service_server_ids.map(
          (id) =>
            html`<a
              href=${'/console/agents/' + encodeURIComponent(receipt.agent_id!) + '?tab=credentials&assign=' + encodeURIComponent(id)}
              >Review or disconnect
              ${this.review?.providers.find((provider) => provider.server_id === id)?.server_name}</a
            >`
        )
      }
      ${
        receipt.agent_id
          ? html`<a
              href=${`/console/agents/${encodeURIComponent(receipt.agent_id)}`}
              >Open agent</a
            >`
          : nothing
      }`;
  }

  private renderBody(): unknown {
    if (!this.permitted)
      return html`<p role="alert" data-no-access>
        You cannot create an agent and key here. An account admin can review
        your access.
      </p>`;
    if (this.loading)
      return html`<div aria-busy="true" class="fields">
        <sl-skeleton effect="none"></sl-skeleton>
        <sl-skeleton effect="none"></sl-skeleton>
        <sl-skeleton effect="none"></sl-skeleton>
      </div>`;
    if (this.loadError)
      return html`<p role="alert">
        ${this.loadError}
        <sl-button size="small" @click=${() => this.loadChoices()}
          >Retry</sl-button
        >
      </p>`;
    if (this.resumeFailed)
      return html`<p role="alert" data-resume-failed>
          Could not open this setup. Check your connection and try again.
        </p>
        <sl-button
          size="small"
          data-resume-retry
          @click=${() => this.resume(this.resumeFailed)}
          >Retry</sl-button
        >`;
    if (this.foreign)
      return html`<p role="alert" data-foreign>
          This setup is not yours or no longer exists.
        </p>
        <a href="/console/agents" @click=${this.close}>Open Agents</a>`;
    if (this.phase === 'checking' && !this.receipt && !this.review)
      return html`<div aria-busy="true" class="fields">
        <sl-skeleton effect="none"></sl-skeleton>
        <sl-skeleton effect="none"></sl-skeleton>
      </div>`;
    if (this.phase === 'checking' || this.phase === 'unconfirmed')
      return html`<p role="status" data-unconfirmed>
          ${
            this.phase === 'checking'
              ? 'The reply was lost. Checking what the server saved.'
              : 'No key is shown until the server confirms the agent.'
          }
        </p>
        ${
          this.phase === 'unconfirmed'
            ? html`<sl-button size="small" @click=${() => this.recover()}
                >Check again</sl-button
              >`
            : nothing
        }`;
    return [
      this.renderIdentity,
      this.renderTools,
      this.renderReview,
      this.renderVerify,
    ][this.step].call(this);
  }

  private primaryLabel(): string {
    if (this.step === 2) return 'Create agent and key';
    if (this.step === 3) return 'Done';
    return 'Continue';
  }

  private primaryReady(): boolean {
    if (!this.permitted || this.loading || this.loadError) return false;
    if (this.phase === 'checking' || this.phase === 'unconfirmed') return false;
    if (this.step === 0) return this.identityReady;
    if (this.step === 1) return this.toolsReady;
    if (this.step === 2) return this.canCreate;
    return this.phase !== 'creating';
  }

  /**
   * What completes setup: the first read that runs. An agent with held tools
   * only has no read, so its first approved call counts instead.
   */
  private get proof(): string {
    return this.allowWrites && this.writes.size && !this.readCount
      ? 'approved call'
      : 'read';
  }

  render(): unknown {
    if (!this.live) return nothing;
    const verify = this.step === 3;
    const busy = this.phase === 'creating' || this.phase === 'checking';
    const state =
      this.step === 3
        ? `Connect this agent, then wait for its first ${this.proof}.`
        : 'Set the limits before connecting this agent.';
    return html`<sl-dialog
      open
      data-agent-form=${this.draft.restored ? nothing : 'agent.add'}
      data-agent-restored=${this.draft.restored ? 'agent.add' : nothing}
      label="Add an agent"
      @sl-request-close=${(event: CustomEvent<{ source: string }>) => {
        if (event.target !== event.currentTarget) return;
        event.preventDefault();
        if (busy || this.draft.isStray(event)) return;
        if (verify && this.keyAtRisk) this.keepKey = true;
        else if (verify) this.done();
        else void this.cancelSetup();
      }}
    >
      <div class="fields">
        <small class="steps" role="status" tabindex="-1" data-step-status
          >${this.stepLine(state)}</small
        >
        ${verify ? nothing : this.draft.notice(() => this.startOver())}
        ${this.renderBody()}
        ${this.step === 0 && this.phase === 'editing' ? this.renderPaths() : nothing}
        ${this.error ? html`<p role="alert" data-error>${this.error}</p>` : nothing}
      </div>
      <footer slot="footer">
        ${
          verify && this.receipt?.state !== 'waiting'
            ? html`<span></span>`
            : verify
              ? html`<sl-button
                  size="small"
                  data-revoke
                  ?disabled=${busy}
                  @click=${() => this.cancelSetup()}
                  >Revoke key and cancel</sl-button
                >`
              : html`<sl-button
                  size="small"
                  data-back
                  ?disabled=${busy || verify}
                  @click=${() =>
                    this.step && this.phase === 'editing'
                      ? this.back()
                      : void this.cancelSetup(true)}
                  >${this.step && this.phase === 'editing' ? 'Back' : 'Cancel'}</sl-button
                >`
        }
        <span class="end">
          <sl-button
            size="small"
            variant="primary"
            data-primary
            ?loading=${busy || (this.step === 2 && this.reviewing)}
            ?disabled=${!this.primaryReady()}
            @click=${() => this.next()}
            >${this.primaryLabel()}</sl-button
          >
        </span>
      </footer>
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'add-agent': AddAgent;
  }
}
