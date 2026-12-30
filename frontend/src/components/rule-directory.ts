import './answer-window';
import { approvalRouteLabel } from '../utils/approval-route-label';
import { toolLabel } from '../utils/tool-label';
import { canConfigureTool, canReviewToolRule } from '../utils/rule-authority';
import { openRuleEditor } from '../utils/rule-motion';
import './discovery-rule-form';
import {
  directoryColumns,
  rulesTabs,
  ruleDirectoryLayout,
} from './tools-route';
import { pinControl } from './pin-view';
import { anyOf } from './tools-route';
import { anyOfLine, withoutValue } from './any-of-filters';
import { policyReviews } from './policy-proposals';
import './policy-generate-dialog';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';
import { REST_API_PREFIX } from '../api-path';
import { LitElement, html, css, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import {
  APPROVAL_ROUTES_PATH,
  createToolConfiguration,
  updateToolConfiguration,
  fetchWithAuth,
  getApprovalWorkflow,
  getFeatures,
  getUserProfile,
  getAccountGovernanceDefaults,
  type UserProfile,
} from '../api';
import { capabilitiesOf } from '../capabilities';
import {
  canonicalRulesAddress,
  focusRulesPage,
  rulesMore,
} from './rule-navigation';
import { acceptsConsoleProfile, type ConsoleSession } from '../console-session';
import { Router } from '../router';
import { backToPlan } from '../utils/plan-return';
import { hasPermission } from '../permissions';
import { formatRelativeTime } from '../utils/date';
import { pageTitle } from '../utils/page-title';
import { statusBadge } from '../utils/status-badge';
import { confirmDialog } from './confirm-dialog';
import {
  Directory,
  DirectoryError,
  tabs,
  filter,
  request,
  focusTitle,
  primeDirectory,
  type ToolDirectoryList,
} from './tool-directory';
import {
  NATIVE_ADAPTERS,
  nativeAdapterGroupName,
} from './tools-editor-component';
import type { ConsoleColumn, ConsoleRow } from './console-windowed-list';
import {
  directory,
  index,
  root,
  actions,
  send,
  invalidateRules,
  routeText,
  workflowUsage,
  duration,
  ruleStyles,
  type Tool,
  type Destination,
  type Detail,
  type Action,
} from './rule-matches';
import type { ApprovalWorkflow } from './tool-card';
import './write-rule';
import './approval-workflow-dialog';

type Kind = 'rules' | 'workflows' | 'native';
type Effect = 'held' | 'refused' | 'allowed' | 'none';
interface Entry extends Tool, Destination {
  tool_name: string;
  tool_source?: string;
  mcp_server_id?: string;
  tool_default?: boolean;
  caller?: { kind: 'member' | 'client' | 'agent'; label: string };
  source: string;
  action: Action;
  priority: number;
  is_enabled: boolean;
  workflow?: string;
  workflow_id?: string;
  workflow_source?: 'rule' | 'tool' | 'account' | 'missing' | 'unavailable';
  requires_replacement?: boolean;
  can_remove?: boolean;
  config_id?: string;
  case?: { id: string; time: string };
  managed_agent_id?: string;
  /** Tools with this same rule, and on how many of them it is on. */
  copies?: number;
  copies_on?: number;
  /** What a call really meets because of this row. Absent for several tools. */
  effect?: Effect;
  gateway_block?: string;
  gateway_blocked_copies?: number;
  effect_reason?:
    'tool_off' | 'tool_route' | 'native_route' | 'earlier_rule' | null;
  mode: string;
  rule?: string;
  rule_id?: string;
  enabled: boolean;
  state: string;
}
interface Plan {
  revision: string;
  overrides: number;
  inherited: number;
  warnings: string[];
  route?: Destination;
  items: { id?: string; tool: string; label: string; state: string }[];
}
const titles = {
  rules: 'Rules',
  workflows: 'Approval routes',
  native: 'Native tools',
};
const columns: Record<Kind, ConsoleColumn[]> = {
  rules: directoryColumns.rules,
  workflows: directoryColumns.workflows,
  native: directoryColumns.native,
};
const nativeFilters: Record<string, string> = {
  with_rules: 'With rules',
  no_rules: 'No rules',
  require_approval: 'Needs approval',
  allowed: 'Allowed',
  blocked: 'Blocked',
};
const workflowPage = '/console/inbox/approval-routes';
const writeDialog = (params: URLSearchParams): boolean =>
  ['write', 'write-rule'].includes(params.get('dialog') || '');
const flowLink = (id: string): string =>
  workflowPage + '?edit_workflow=' + encodeURIComponent(id);
const result = (action: Action): string =>
  action === 'require_approval'
    ? 'Held'
    : action === 'deny'
      ? 'Refused'
      : 'Allowed';

const effects: Record<Effect, string> = {
  held: 'Held',
  refused: 'Refused',
  allowed: 'Allowed',
  none: 'No effect',
};
const reasons = {
  earlier_rule: [
    'never applies',
    'An earlier rule of this tool answers every call first. Open the tool to change the order.',
  ],
  tool_off: ['tool is off', 'The tool is off, so every call is refused.'],
  tool_route: [
    "by the tool's route",
    'No rule of this tool is on, so its own approval route holds every call.',
  ],
  native_route: [
    'route only',
    'A route alone does not hold a native tool. Only a rule, or the agent asking, does.',
  ],
};
/** The outcome a call gets, not only the one that was written down. */
const outcome = (row: Entry): unknown => {
  if (row.gateway_block) {
    const blocked = row.gateway_blocked_copies;
    const label =
      blocked && row.copies && blocked < row.copies
        ? `Blocked on ${blocked} of ${row.copies}`
        : 'Blocked';
    return html`<span>${label}<small>${row.gateway_block}</small></span>`;
  }
  const wanted = result(row.action);
  if (!row.effect) return wanted;
  const text = effects[row.effect];
  const [note, title] = row.effect_reason
    ? // A newer server may know a reason this page does not.
      (reasons[row.effect_reason] ?? ['', ''])
    : row.is_enabled
      ? ['', '']
      : [
          wanted.toLowerCase() + ' when on',
          'This rule is off. When it is on: ' + wanted + '.',
        ];
  return note
    ? html`<span title=${title}>${text}<small>${note}</small></span>`
    : text;
};

interface RuleFocus {
  selector?: string;
  selection?: [number, number, 'forward' | 'backward' | 'none'];
}

/** Remember only the control, never a detached form or its contents. */
function ruleFocus(active: Element): RuleFocus {
  const label = active.getAttribute('aria-label');
  if (label && active.closest('.bar')) {
    const input = active.shadowRoot?.activeElement;
    const selector = `.bar [aria-label="${CSS.escape(label)}"]`;
    if (!(input instanceof HTMLInputElement)) return { selector };
    const { selectionStart, selectionEnd, selectionDirection } = input;
    if (selectionStart === null || selectionEnd === null) return { selector };
    return {
      selector,
      selection: [selectionStart, selectionEnd, selectionDirection ?? 'none'],
    };
  }
  const href = active.getAttribute('href');
  if (href && active.matches('nav a'))
    return { selector: `nav a[href="${CSS.escape(href)}"]` };
  return {
    selector: [
      '#generate-policy',
      'header [slot=trigger]',
      'header sl-button[variant=primary]',
      '.bar sl-button.phone',
      '.bar sl-button.wide',
      '.bar pin-view',
    ].find((selector) => active.matches(selector)),
  };
}

/** Read the first page of Rules ahead of a likely visit. */
export async function warmRules(session: ConsoleSession): Promise<void> {
  const can = (permission: string): boolean =>
    hasPermission(session.permissions, permission);
  if (can('view_tools') && can('view_policies'))
    await primeDirectory(session.cache, index, {
      q: '',
      state: '',
      source: '',
      scope: '',
      action: '',
      workflow: '',
      sort: 'source',
      grouped: 'true',
      defaults: 'false',
    });
}

const copyColumns: ConsoleColumn[] = [
  { label: 'Tool' },
  { label: 'State', wrap: true },
  { label: 'Server' },
  { label: 'Order', numeric: true },
  { label: 'Last matched' },
];

/** The tools behind one row, read when the row opens. */
@customElement('rule-copies')
export class RuleCopies extends LitElement {
  static styles = ruleStyles;
  @property({ attribute: false }) session!: ConsoleSession;
  @property() rule = '';
  /** Counts the changes to rules made while the row is open. */
  @property({ type: Number }) version = 0;
  @property({ attribute: false }) present!: (row: Entry) => ConsoleRow;
  private list?: Directory<Entry>;
  protected willUpdate(changes: PropertyValues<this>): void {
    if (this.list && !changes.has('session') && !changes.has('rule')) {
      // Rules changed: read again in place, without an empty list between.
      if (changes.has('version')) void this.list.pager.refresh(true);
      return;
    }
    this.list?.pager.disconnect();
    this.list = new Directory(this, this.session, index, {
      copies_of: this.rule,
      sort: 'tool',
    });
  }
  disconnectedCallback(): void {
    this.list?.pager.disconnect();
    this.list = undefined;
    super.disconnectedCallback();
  }
  render(): unknown {
    return this.list?.render(
      'Tools with this rule',
      copyColumns,
      this.present,
      () => {},
      'No tool has this rule now.',
      true
    );
  }
}

@customElement('rule-directory')
export class RuleDirectory extends LitElement {
  static styles = [
    ...ruleStyles,
    ruleDirectoryLayout,
    css`
      .surface h2 {
        margin: 0;
      }
      .made {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
        padding: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        color: var(--console-meta-color);
      }
      .made button {
        font: inherit;
        color: var(--console-link-color);
        background: none;
        border: none;
        cursor: pointer;
        min-height: var(--target);
        padding: 0;
      }
      .count sl-skeleton {
        width: 100%;
        height: 1em;
      }
      summary {
        min-height: var(--target);
        line-height: var(--target);
      }
      summary sl-skeleton {
        display: inline-block;
        width: 13rem;
        vertical-align: middle;
      }
      @media (max-width: 767px) {
        .count {
          justify-content: flex-start;
        }
      }
      .notice {
        border-block-start: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-medium);
      }
      policy-generate-dialog {
        display: contents;
      }
    `,
  ];
  @property({ attribute: false }) session!: ConsoleSession;
  @property() address = location.href;
  @property({ type: Boolean }) exporting = false;
  @property() kind: Kind = 'rules';
  @state() private filters: Record<string, string> = {};
  @state() private message = '';
  @state() private error = '';
  @state() private dialog = '';
  @state() private draft?: { yaml: string; workflows: ApprovalWorkflow[] };
  @state() private draftError?: 'denied' | 'unavailable';
  @state() private policy: ApprovalWorkflow | null = null;
  @state() private selected?: Entry;
  @state() private defaults?: Awaited<
    ReturnType<typeof getAccountGovernanceDefaults>
  >;
  /** The account default could not be read: say so instead of waiting on. */
  @state() private defaultsFailed = false;
  @state() private plan?: Plan;
  @state() private presetDenied = false;
  @state() private mode = 'enforce';
  @state() private workflow = '';
  @state() private busy = false;
  @state() private secret = '';
  @state() private features: Record<string, boolean | string[]> = {};
  @state() private extra = false;
  @state() private phoneFilters = false;
  @state() private changing = '';
  private consumedAddress?: string;
  private filterAddress?: string;
  private renewalFocus?: RuleFocus;
  private timer?: number;
  private list?: Directory<Entry>;
  private exceptions?: Directory<{ id: string; name: string }>;
  private controller?: AbortController;
  private stop?: () => void;
  private get heading(): string {
    return titles[this.kind];
  }
  private get native(): boolean {
    return this.kind === 'native';
  }
  private get workflows(): boolean {
    return this.kind === 'workflows';
  }
  private can(permission: string): boolean {
    return hasPermission(this.session.permissions, permission);
  }
  private get canWriteRule(): boolean {
    return canReviewToolRule(this.session.permissions);
  }
  private get proposing(): boolean {
    return (
      this.kind === 'rules' &&
      this.features.rbac === true &&
      this.can('view_policies') &&
      (!this.can('manage_policies') ||
        (this.can('view_tools') && !this.canWriteRule))
    );
  }
  private get manage(): boolean {
    if (this.workflows) return this.can('manage_approval_routes');
    if (this.native) return this.can('manage_policies');
    return this.canWriteRule;
  }
  private canRemove(row: Entry): boolean {
    if (!this.manage || !this.can('view_approvals') || row.can_remove === false)
      return false;
    if (!(row.requires_replacement ?? (row.used || row.default))) return true;
    // A default without explicit bindings needs no tool rule change.
    return (
      this.canWriteRule ||
      !!(row.default && row.can_remove && this.can('manage_tools'))
    );
  }
  private get allowed(): boolean {
    return this.workflows
      ? this.can('view_approvals')
      : this.can('view_tools') && (this.native || this.can('view_policies'));
  }
  private readonly shortcut = (e: KeyboardEvent): void => {
    const el = e.composedPath()[0] as HTMLElement;
    if (
      e.key === '/' &&
      !this.dialog &&
      !this.draft &&
      !el.isContentEditable &&
      !['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) &&
      !e.metaKey &&
      !e.ctrlKey &&
      !e.altKey
    ) {
      e.preventDefault();
      this.renderRoot.querySelector('sl-input')?.focus();
    }
  };
  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('keydown', this.shortcut);
  }
  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.removeEventListener('keydown', this.shortcut);
    this.stop?.();
    this.renewalFocus = undefined;
    this.filterAddress = undefined;
    this.reset();
  }
  private reset(): void {
    clearTimeout(this.timer);
    this.controller?.abort();
    this.list?.pager.disconnect();
    this.list = undefined;
    this.exceptions?.pager.disconnect();
    this.exceptions = undefined;
    this.features = {};
    this.phoneFilters = false;
    this.changing = '';
    this.consumedAddress = undefined;
    this.dialog = '';
    this.draft = undefined;
    this.draftError = undefined;
    this.selected = undefined;
    this.policy = null;
    this.secret = '';
    this.mode = 'enforce';
    this.presetDenied = false;
    this.workflow = '';
    this.plan = undefined;
    this.defaults = undefined;
    this.error = this.message = '';
    this.busy = false;
  }
  protected willUpdate(changes: PropertyValues<this>): void {
    // Disposal can render an empty directory before the shell supplies its
    // replacement session. Check focus at render time, not at notification.
    const active = this.shadowRoot?.activeElement;
    if (
      this.kind === 'rules' &&
      active &&
      (this.session?.cache.disposed || changes.get('session')?.cache.disposed)
    )
      this.renewalFocus = ruleFocus(active);

    // The host may finish entering after a fast workflow read consumed its
    // edit parameter. That address belongs to the dialog we just opened.
    if (
      changes.has('address') &&
      !changes.has('session') &&
      !changes.has('kind') &&
      this.address === this.consumedAddress
    ) {
      this.consumedAddress = undefined;
      return;
    }
    if (
      changes.has('address') ||
      changes.has('session') ||
      changes.has('kind')
    ) {
      this.stop?.();
      this.reset();
      if (
        !this.session?.enabled ||
        this.session.cache.disposed ||
        (!this.allowed && !(this.kind === 'rules' && this.can('view_policies')))
      )
        return;
      this.stop = this.session.cache.onDispose(() => {
        this.reset();
        this.requestUpdate();
      });
      const { signal } = (this.controller = new AbortController());
      const url = new URL(
          this.workflows && this.address === location.href
            ? canonicalRulesAddress()
            : this.address
        ),
        p = url.searchParams;
      this.filters = {
        q: p.get(this.native ? 'native_q' : 'q') || '',
        state: this.native
          ? nativeFilters[p.get('native_rule') || ''] || ''
          : p.get('state') || '',
        source: p.get(this.native ? 'native_agent' : 'server') || '',
        scope: p.get('tool') || '',
        action: p.get('outcome') || '',
        workflow: this.can('view_approvals') ? p.get('workflow') || '' : '',
        sort: p.get('sort') || this.firstSort,
        ...this.folded(p),
      };
      if (this.native) {
        // Repeated values of old bookmarks match any of them.
        const many = anyOf(p, ['native_rule', 'native_agent']);
        if (many.native_rule) {
          this.filters.state = '';
          this.filters.states = many.native_rule
            .map((v) => nativeFilters[v] || v)
            .join(',');
        }
        if (many.native_agent) {
          this.filters.source = '';
          this.filters.sources = many.native_agent.join(',');
        }
      }
      this.extra = !!(
        this.filters.workflow ||
        this.filters.scope ||
        (this.filters.source && !this.native)
      );
      document.title = pageTitle(this.heading);
      if (!this.native && this.can('view_policies')) {
        void getFeatures()
          .then(async ({ features }) => {
            if (signal.aborted) return;
            this.features = features ?? {};
            // The shell lets instance admins see the Policies page even
            // when the deployment hides its links from other members.
            if (this.workflows && features?.policies_console === false) {
              const profile = await getUserProfile();
              if (!signal.aborted && profile.is_superuser === true)
                this.features = { ...features, policies_console: true };
            }
          })
          .catch(() => {});
      }
      if (!this.allowed) return;
      this.refresh();
      if (this.native && this.can('view_policies'))
        void this.loadDefaults(signal);
      if (this.workflows && (p.has('edit_workflow') || p.has('ai_model_id'))) {
        const id = p.get('edit_workflow') || 'new';
        const requested = url.href;
        url.searchParams.delete('edit_workflow');
        if (url.pathname === '/console/tools') url.pathname = workflowPage;
        if (this.manage)
          void this.editWorkflow(id).then(() => {
            if (signal.aborted || location.href !== requested) return;
            this.consumedAddress = url.href;
            history.replaceState(history.state, '', url);
          });
        else this.error = 'You cannot edit approval routes here.';
      }
      if (this.kind === 'rules' && writeDialog(p) && this.manage)
        this.dialog = 'write';
    }
  }
  protected updated(changes: PropertyValues<this>): void {
    const renewal =
      this.kind === 'rules' &&
      changes.get('session')?.cache.disposed &&
      !changes.has('kind') &&
      (!changes.has('address') || this.address === this.filterAddress);
    if (!renewal && !changes.has('address') && !changes.has('kind')) return;
    this.filterAddress = undefined;
    const focus = this.renewalFocus;
    this.renewalFocus = undefined;
    if (this.native || this.dialog) return;
    if (!renewal) focusRulesPage(this);
    else if (focus && this.controller)
      void this.restoreFocus(focus, this.controller.signal);
  }
  private async restoreFocus(
    focus: RuleFocus,
    signal: AbortSignal
  ): Promise<void> {
    const target = focus.selector
      ? this.renderRoot.querySelector<HTMLElement>(focus.selector)
      : null;
    if (target instanceof LitElement) await target.updateComplete;
    if (
      signal.aborted ||
      !this.isConnected ||
      this.dialog ||
      document.activeElement !== document.body
    )
      return;
    const control = target?.matches('pin-view')
      ? target.shadowRoot?.querySelector('button')
      : target;
    if (control && !control.matches('[disabled], [aria-disabled=true]'))
      control.focus({ preventScroll: true });
    const input = control?.shadowRoot?.activeElement;
    if (input instanceof HTMLInputElement && focus.selection)
      input.setSelectionRange(...focus.selection);
    if (document.activeElement === document.body) focusRulesPage(this);
  }
  private async loadDefaults(signal: AbortSignal): Promise<void> {
    this.defaultsFailed = false;
    const saved = this.session.cache.read(
      { resource: 'native.defaults' },
      () => getAccountGovernanceDefaults(),
      signal
    );
    if (saved.hit) this.defaults = saved.hit.value;
    try {
      const row = await saved.refresh;
      if (!signal.aborted) this.defaults = row;
    } catch {
      if (!signal.aborted) {
        this.defaultsFailed = true;
        this.error = 'Could not load the account default.';
      }
    }
  }
  private refresh(): void {
    this.list?.pager.disconnect();
    this.list = new Directory(
      this,
      this.session,
      this.kind === 'rules' ? index : directory,
      {
        ...this.filters,
        ...(this.kind === 'rules' ? { grouped: 'true' } : { kind: this.kind }),
      }
    );
  }
  /** Rules start by server; every other list starts by name. */
  private get firstSort(): string {
    return this.kind === 'rules' ? 'source' : 'name';
  }
  /** Rows nobody wrote are counted in one line, unless the address opens them. */
  private folded(p: URLSearchParams): Record<string, string> {
    if (this.native) return {};
    const open = p.get('made') === '1';
    if (this.workflows) return { generated: open ? 'true' : '' };
    return { defaults: open ? 'true' : p.get('tool') ? '' : 'false' };
  }
  private get madeOpen(): boolean {
    return [this.filters.defaults, this.filters.generated].includes('true');
  }
  private showMade(open: boolean): void {
    const url = new URL(location.href);
    if (open) url.searchParams.set('made', '1');
    else url.searchParams.delete('made');
    history.replaceState(history.state, '', url);
    if (this.kind === 'rules') this.filterAddress = url.href;
    this.filters = { ...this.filters, ...this.folded(url.searchParams) };
    this.refresh();
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>('.made button')
        ?.focus({ preventScroll: true })
    );
  }
  /** The one row that stands for everything Preloop made by itself. */
  private made(): unknown {
    const count = this.list?.totals;
    const open = this.madeOpen;
    const n = (this.workflows ? count?.generated : count?.defaults) ?? 0;
    if (this.native || (!open && !n)) return nothing;
    const text = open
      ? this.workflows
        ? 'Routes Preloop made to ask an owner one question.'
        : 'Tools with an approval route and no rule.'
      : this.workflows
        ? `${n.toLocaleString()} ${n === 1 ? 'route' : 'routes'} made by Preloop to ask an owner one question`
        : `${n.toLocaleString()} ${n === 1 ? 'tool has' : 'tools have'} an approval route and no rule`;
    return html`<div class="made">
      <span>${text}</span>
      <button type="button" @click=${() => this.showMade(!open)}>
        ${open ? (this.workflows ? 'Back to your routes' : 'Back to your rules') : 'Show'}
      </button>
    </div>`;
  }
  private updateFilter(key: string, value: string): void {
    clearTimeout(this.timer);
    const url = new URL(location.href);
    const name = (
      {
        q: this.native ? 'native_q' : 'q',
        state: this.native ? 'native_rule' : 'state',
        source: this.native ? 'native_agent' : 'server',
        action: 'outcome',
        workflow: 'workflow',
        scope: 'tool',
        sort: 'sort',
      } as Record<string, string>
    )[key];
    const wire =
      key === 'state' && this.native
        ? Object.keys(nativeFilters).find((k) => nativeFilters[k] === value)
        : value;
    if (name) {
      if (wire) url.searchParams.set(name, wire);
      else url.searchParams.delete(name);
    } else
      for (const k of [
        'q',
        'native_q',
        'state',
        'native_rule',
        'native_agent',
        'server',
        'tool',
        'workflow',
        'outcome',
        'made',
        'sort',
      ])
        url.searchParams.delete(k);
    history.replaceState(history.state, '', url);
    // The shell picks up this in-place edit when it renews the reader.
    if (this.kind === 'rules') this.filterAddress = url.href;
    // A chosen value replaces the repeated values of an old bookmark.
    const plural: Record<string, string> = {
      state: 'states',
      source: 'sources',
    };
    this.filters = key
      ? {
          ...this.filters,
          [key]: value,
          ...(plural[key] ? { [plural[key]]: '' } : {}),
        }
      : {
          sort: this.firstSort,
          ...this.folded(new URLSearchParams()),
        };
    // One tool or rule asked for by name shows whatever it has.
    if (this.kind === 'rules' && key === 'scope')
      this.filters.defaults = value ? '' : 'false';
    if (['q', 'workflow', 'scope'].includes(key))
      this.timer = window.setTimeout(() => this.refresh(), 200);
    else this.refresh();
  }
  private async editWorkflow(id: string): Promise<void> {
    if (this.busy) return;
    const signal = this.controller!.signal;
    this.error = '';
    this.busy = true;
    try {
      const [policy, facts] =
        id === 'new'
          ? [null, undefined]
          : await Promise.all([
              getApprovalWorkflow(encodeURIComponent(id)),
              request<{ items: Entry[] }>(
                directory + '?kind=workflows&scope=' + encodeURIComponent(id),
                { signal }
              ),
            ]);
      if (signal.aborted) return;
      if (
        id !== 'new' &&
        (!this.manage || !this.allowed || facts?.items[0]?.id !== id)
      ) {
        this.error = 'The approval route is no longer available.';
        return;
      }
      this.policy = policy;
      this.selected = facts?.items[0];
      this.dialog = 'workflow';
    } catch {
      if (!signal.aborted)
        this.error =
          'The approval route is no longer available. Choose a route in this list.';
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }
  private close(): void {
    const url = new URL(location.href);
    if (this.dialog === 'write' && writeDialog(url.searchParams)) {
      if (backToPlan()) return;
      url.searchParams.delete('dialog');
      history.replaceState(history.state, '', url);
    }
    const previous = this.dialog;
    this.dialog = '';
    this.plan = undefined;
    this.selected = undefined;
    this.policy = null;
    this.secret = '';
    this.error = '';
    this.workflow = '';
    // Only after the dialog left the page: until then it pulls the focus back.
    void this.updateComplete.then(() => {
      if (!this.isConnected || this.dialog || !previous) return;
      const root = this.renderRoot.querySelector(
        'tool-directory-list'
      )?.shadowRoot;
      const active = root?.querySelector<HTMLElement>('tr.open .action button');
      const fallback = this.renderRoot.querySelector<HTMLElement>(
        'header sl-button[variant=primary]'
      );
      (active || fallback)?.focus({ preventScroll: true });
    });
  }
  private generation = 0;
  private changed(): void {
    ++this.generation;
    this.requestUpdate();
    invalidateRules(this.session);
    void this.list?.pager.refresh(true);
  }
  private async saved(e: CustomEvent): Promise<void> {
    this.changed();
    const signal = this.controller!.signal;
    const { policy } = e.detail;
    try {
      const row = await getApprovalWorkflow(policy.id);
      if (signal.aborted) return;
      this.message =
        row.name === policy.name
          ? 'Routing saved. Waiting for a real request.'
          : 'Routing changed. Check the current route.';
      if (policy.webhook_secret) {
        this.secret = policy.webhook_secret;
        this.dialog = 'secret';
      }
    } catch {
      if (!signal.aborted)
        this.error = 'Routing was saved. Refresh to verify it.';
    }
  }
  private async removeWorkflow(): Promise<void> {
    const row = this.selected!;
    const signal = this.controller!.signal;
    if (
      this.busy ||
      !this.canRemove(row) ||
      !(await confirmDialog({
        title: 'Delete this approval route?',
        message:
          'Future calls will use the reviewed replacement or remaining defaults.',
        confirmLabel: 'Delete route',
        variant: 'danger',
      })) ||
      signal.aborted ||
      !this.canRemove(row)
    )
      return;
    this.busy = true;
    try {
      await send(
        '/workflows/' + row.id + '/remove',
        { revision: row.revision, replacement: this.workflow || null },
        signal
      );
      if (!signal.aborted) {
        this.close();
        this.changed();
        this.message = 'Route deleted.';
      }
    } catch (e) {
      if (!signal.aborted) this.error = (e as Error).message;
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }
  private async rotate(row: Entry): Promise<void> {
    const signal = this.controller!.signal;
    if (
      !(await confirmDialog({
        title: 'Rotate webhook secret?',
        message:
          'The next delivery for ' +
          approvalRouteLabel(row.name) +
          ' will use a new signing secret. Update the receiver immediately.',
        confirmLabel: 'Rotate secret',
        variant: 'danger',
      })) ||
      signal.aborted
    )
      return;
    try {
      const response = await request<{ webhook_secret: string }>(
        '/approval-routes/' + row.id + '/webhook-secret/rotate',
        { method: 'POST', signal }
      );
      if (signal.aborted) return;
      this.secret = response.webhook_secret;
      this.dialog = 'secret';
      this.changed();
    } catch (e) {
      if (!signal.aborted) this.error = (e as Error).message;
    }
  }
  private get canApplyPreset(): boolean {
    return this.canWriteRule && !this.presetDenied;
  }
  private openNative(preset: boolean): void {
    if (preset && !this.canApplyPreset) return;
    this.mode = preset
      ? 'preset'
      : this.defaults?.defaults.native_tool_approvals === 'off'
        ? 'off'
        : 'enforce';
    this.workflow = this.defaults?.defaults.approval_workflow_id || '';
    this.dialog = preset ? 'Apply shell preset' : 'Change default';
    this.error = '';
    this.plan = undefined;
    void focusTitle(this);
  }
  private async updateNative(): Promise<void> {
    if (
      this.busy ||
      (this.mode === 'preset' ? !this.canApplyPreset : !this.manage)
    )
      return;
    this.busy = true;
    this.error = '';
    const signal = this.controller!.signal;
    try {
      const result = await send<Plan>(
        '/native',
        {
          mode: this.mode,
          workflow_id: this.mode === 'off' ? null : this.workflow || null,
          revision: this.plan?.revision,
        },
        signal
      );
      if (signal.aborted) return;
      if (this.plan) {
        const verified =
          this.mode !== 'preset' ||
          (result.items.length === this.plan.items.length &&
            result.items.every((r) => r.id && r.state === 'Unchanged'));
        this.message = !verified
          ? 'Shell rules changed. Review them again.'
          : this.mode === 'preset'
            ? 'Shell rules saved. Waiting for a real call.'
            : 'Default saved. Waiting for a real call.';
        this.close();
        this.changed();
        void this.loadDefaults(signal);
      } else this.plan = result;
    } catch (e) {
      if (!signal.aborted) {
        if (
          this.mode === 'preset' &&
          e instanceof DirectoryError &&
          e.status === 403
        ) {
          this.presetDenied = true;
          this.close();
        }
        this.error = (e as Error).message;
        this.plan = undefined;
      }
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }
  private workflowRow(row: Entry): ConsoleRow {
    const href = flowLink(row.id);
    return {
      id: row.id,
      name: approvalRouteLabel(row.name),
      href: this.manage
        ? href
        : workflowPage + '?tool=' + encodeURIComponent(row.id),
      activate: this.manage ? () => this.editWorkflow(row.id) : undefined,
      annotation: row.default ? html`<small>Default</small>` : nothing,
      facts: [
        statusBadge(row.state, row.ready ? 'success' : 'warning'),
        row.reviewers || 'No eligible reviewer',
        row.channel,
        row.unanswered + ' · ' + duration(row.timeout),
        row.used ?? '—',
      ],
      actions: html`<section>
        <div class="full">
          <p>
            ${row.default ? 'Account default · ' : ''}${row.required} required ·
            ${row.channel === 'Inbox and Slack' ? 'Reply in Slack or Inbox.' : 'Open the case to decide.'}
            ${row.fallback ? 'Fallback · ' + approvalRouteLabel(row.fallback) : ''}
          </p>
          <p>
            Notice preview · An agent requested a tool call. Review the matching
            rule and protected arguments in the case.
          </p>
          ${row.used && this.can('view_policies') && this.can('view_tools') ? html`<a href=${'/console/rules?workflow=' + encodeURIComponent(row.id)}>Used by ${row.used} ${row.used === 1 ? 'rule' : 'rules'}</a> ${row.rules?.join(', ')}` : nothing}
        </div>
        ${
          this.manage
            ? html`<button @click=${() => this.editWorkflow(row.id)}>
                  Edit route
                </button>
                ${row.webhook ? html`<button @click=${() => this.rotate(row)}>Rotate secret</button>` : nothing}
                ${
                  this.canRemove(row)
                    ? html`<sl-button
                        size="small"
                        variant="danger"
                        outline
                        class="danger"
                        @click=${() => {
                          this.selected = row;
                          this.dialog = 'remove';
                        }}
                        >Delete</sl-button
                      >`
                    : nothing
                }`
            : nothing
        }
      </section>`,
    };
  }
  private async toggleBlock(
    row: Entry,
    toggle: HTMLInputElement
  ): Promise<void> {
    toggle.checked = !row.enabled;
    if (this.changing || !canConfigureTool(this.session.permissions)) return;
    const signal = this.controller!.signal;
    const verb = row.enabled ? 'Block' : 'Unblock';
    this.changing = row.id;
    this.message = this.error = '';
    try {
      if (
        !(await confirmDialog({
          title: verb + ' ' + row.name + '?',
          signal,
          returnFocusOnCancel: toggle,
          message: row.enabled
            ? 'Native calls checked by Preloop will be refused. Existing rules stay in place.'
            : 'Native calls checked by Preloop will follow the existing rules and approval settings.',
          confirmLabel: verb,
          variant: row.enabled ? 'danger' : 'primary',
        })) ||
        signal.aborted ||
        !canConfigureTool(this.session.permissions)
      )
        return;
      if (row.config_id)
        await updateToolConfiguration(row.config_id, {
          is_enabled: !row.enabled,
        });
      else
        await createToolConfiguration({
          tool_source: 'agent',
          tool_name: row.name,
          account_id: '',
          is_enabled: !row.enabled,
        });
      if (!signal.aborted) this.changed();
    } catch {
      if (!signal.aborted) {
        this.error =
          'Could not verify the tool setting. Check the current state before trying again.';
        this.changed();
      }
    } finally {
      if (!signal.aborted) this.changing = '';
    }
  }
  private nativeRow(row: Entry): ConsoleRow {
    const href =
      '/console/rules/edit?' +
      new URLSearchParams({
        tool: row.name,
        source: 'agent',
        back: location.pathname + location.search,
      });
    const label = !row.enabled
      ? 'Disabled'
      : row.mode === 'off'
        ? 'Automatic'
        : row.action === 'deny'
          ? 'Refused'
          : row.action === 'allow'
            ? 'Allowed'
            : 'Ask';
    return {
      id: row.id,
      name: row.name,
      href: this.canWriteRule
        ? href
        : '/console/rules?tool=' + encodeURIComponent(row.name),
      facts: [
        statusBadge(label, label === 'Ask' ? 'warning' : 'neutral'),
        row.adapters.map(nativeAdapterGroupName).join(', ') ||
          'Seen from agents',
        row.rule || 'Account default',
        this.can('view_approvals')
          ? approvalRouteLabel(row.workflow || 'Inherited')
          : '—',
      ],
      actions: html`<section>
        ${
          canConfigureTool(this.session.permissions)
            ? html`<sl-switch
                aria-label=${'Block ' + row.name}
                ?checked=${!row.enabled}
                ?disabled=${!!this.changing}
                @sl-change=${(event: Event) => this.toggleBlock(row, event.currentTarget as HTMLInputElement)}
                >Block</sl-switch
              >`
            : nothing
        }
        <p class="full">
          No device evidence. A native call can be held only when the agent
          reports it through an installed approval check.
        </p>
        ${this.canWriteRule ? html`<a href=${href}>Write a rule</a>${row.rule_id ? html`<a href=${href + '&rule=' + row.rule_id}>Edit rule</a>` : nothing}` : nothing}
        <a href=${'/console/rules?tool=' + encodeURIComponent(row.name)}
          >All rules</a
        ><a href="/console/agents">Agents</a>
      </section>`,
    };
  }
  private workflowFact(row: Entry): unknown {
    if (row.action !== 'require_approval' || !this.can('view_approvals'))
      return '—';
    if (row.workflow_source === 'missing') return 'No route';
    if (row.workflow_source === 'unavailable' || !row.workflow?.trim())
      return 'Unavailable';
    const inherited =
      row.workflow_source === 'tool' || row.workflow_source === 'account';
    const name =
      (inherited ? 'Default: ' : '') + approvalRouteLabel(row.workflow);
    if (!row.workflow_id) return name;
    const href = this.can('manage_approval_routes')
      ? flowLink(row.workflow_id)
      : workflowPage + '?tool=' + encodeURIComponent(row.workflow_id);
    return html`<a class="workflow" href=${href} title=${name}>${name}</a>`;
  }
  /** One tool of a rule that several tools share. */
  private copyRow = (row: Entry): ConsoleRow => {
    const one = this.row(row);
    return {
      ...one,
      name: toolLabel({
        name: row.tool_name,
        source: row.tool_source ?? row.source,
      }),
      facts: [
        row.gateway_block
          ? html`${one.facts[0]}<small>${row.gateway_block}</small>`
          : row.effect_reason
            ? html`${one.facts[0]}<small title=${reasons[row.effect_reason][1]}
                  >${reasons[row.effect_reason][0]}</small
                >`
            : one.facts[0],
        row.source,
        one.facts[4],
        one.facts[5],
      ],
      compactSummary: undefined,
    };
  };
  /** The same rule on several tools, shown once. */
  private copiesRow(row: Entry): ConsoleRow {
    const n = row.copies!;
    const on = row.copies_on ?? 0;
    const one = this.row({ ...row, copies: undefined });
    const href =
      '/console/rules/edit?' +
      new URLSearchParams({
        back: location.pathname + location.search,
        rule: row.id,
        copies: '1',
      });
    // An agent's own rule has its own editor, one tool at a time.
    const all = this.manage && !this.proposing && !row.managed_agent_id;
    return {
      ...one,
      href: all ? href : one.href,
      activate: () =>
        this.renderRoot
          .querySelector<ToolDirectoryList>('tool-directory-list')
          ?.toggleDetails(row.id),
      facts: [
        statusBadge(
          on === n ? 'On' : on ? 'On for ' + on + ' of ' + n : 'Off',
          on === n ? 'success' : on ? 'warning' : 'neutral'
        ),
        n + ' tools',
        outcome(row),
        one.facts[3],
        'See tools',
        one.facts[5],
      ],
      compactSummary: html` · ${outcome(row)}`,
      actions: html`<section>
        ${
          all
            ? html`<a href=${href}>Edit all ${n}</a>
                ${on < n ? html`<a href=${href + '&operation=enable'}>Enable all</a>` : nothing}
                ${on ? html`<a href=${href + '&operation=disable'}>Disable all</a>` : nothing}
                <sl-button
                  variant="danger"
                  outline
                  class="danger"
                  size="small"
                  href=${href + '&operation=delete'}
                  >Delete all</sl-button
                >`
            : nothing
        }
        <rule-copies
          class="full"
          .session=${this.session}
          .rule=${row.id}
          .version=${this.generation}
          .present=${this.copyRow}
        ></rule-copies>
      </section>`,
    };
  }
  private row = (row: Entry): ConsoleRow => {
    if (this.workflows) return this.workflowRow(row);
    if (this.native) return this.nativeRow(row);
    if ((row.copies ?? 1) > 1) return this.copiesRow(row);
    const advanced = row.tool_default || this.proposing || row.caller;
    const params = new URLSearchParams({
      back: location.pathname + location.search,
    });
    if (advanced) {
      params.set('tool', row.tool_name);
      params.set('source', row.mcp_server_id || row.tool_source || row.source);
      params.set('editor', 'advanced');
      if (this.proposing) params.set('intent', 'propose');
    }
    if (row.tool_default) params.set('caller', 'member');
    else params.set('rule', row.id);
    const href = '/console/rules/edit?' + params;
    const label = toolLabel({
      name: row.tool_name,
      source: row.tool_source ?? row.source,
    });
    const source =
      row.source === 'agent'
        ? 'Native tools'
        : row.source === 'builtin'
          ? 'Preloop'
          : row.source;
    return {
      id: row.id,
      name: row.caller
        ? `Only ${row.caller.label} · ${row.caller.kind} · ${row.name === row.tool_name ? label : row.name}`
        : row.tool_default
          ? label
          : row.name === row.tool_name
            ? label
            : row.name,
      href:
        this.proposing || this.manage
          ? href
          : '/console/rules?tool=' + encodeURIComponent(row.id),
      warm:
        this.manage && !row.tool_default
          ? () => {
              const filters = { rule_id: row.id };
              const saved = this.session.cache.read<Detail>(
                { resource: root + '/detail', filters },
                (signal) =>
                  request(root + '/detail?' + new URLSearchParams(filters), {
                    signal,
                  })
              );
              void saved.refresh.catch(() => {});
            }
          : undefined,
      facts: [
        row.tool_default
          ? statusBadge(row.is_enabled ? 'Tool on' : 'Tool off', 'neutral')
          : statusBadge(
              row.is_enabled ? 'On' : 'Off',
              row.is_enabled ? 'success' : 'neutral'
            ),
        html`<span class="rule-tool">${label}</span> (${source})`,
        outcome(row),
        this.workflowFact(row),
        row.tool_default ? '—' : row.priority + 1,
        row.case && this.can('view_approvals')
          ? html`<a
              href=${'/console/approvals/' + row.case.id}
              title=${row.case.time}
              >${formatRelativeTime(row.case.time)}</a
            >`
          : '—',
      ],
      compactSummary: html` ·
      ${outcome(row)}${row.tool_default ? nothing : ` · Order ${row.priority + 1} for this tool`}`,
      actions:
        row.tool_default || this.proposing
          ? html`<sl-button
              size="small"
              ?disabled=${!this.proposing && !this.manage}
              title=${!this.proposing && !this.manage ? 'Requires Change rules, Manage tools and View requests.' : ''}
              href=${href}
              >${row.tool_default ? (this.proposing ? 'Propose rule' : 'Add member rule') : 'Propose change'}</sl-button
            >`
          : html`<section>
              ${this.manage ? html`<a href=${href}>Compare and edit</a><a href=${href + '&operation=toggle'}>${row.is_enabled ? 'Disable' : 'Enable'}</a>` : nothing}
              ${this.manage ? html`<sl-button variant="danger" outline class="danger" size="small" href=${href + '&operation=delete'}>Delete</sl-button>` : nothing}
            </section>`,
    };
  };
  private navigation(): unknown {
    if (this.native) return tabs('Native tools');
    return rulesTabs(this.heading, this.session.permissions, this.workflows);
  }
  private proposeRule(event: Event): void {
    if (!this.proposing || this.session.cache.disposed) return;
    openRuleEditor(event.currentTarget as HTMLElement, undefined, undefined, {
      editor: 'proposal',
    });
  }
  private get canDescribe(): boolean {
    return (
      this.kind === 'rules' &&
      this.session.enabled &&
      this.can('view_policies') &&
      (this.can('manage_policies') ||
        (this.proposing && this.can('view_tools'))) &&
      this.draftError !== 'denied'
    );
  }
  private async describeChange(): Promise<void> {
    if (!this.canDescribe || this.busy || this.dialog || this.draft) return;
    const { signal } = this.controller!;
    const reader = getConsoleReaderIdentity();
    const current = (): boolean =>
      !signal.aborted &&
      reader === getConsoleReaderIdentity() &&
      this.canDescribe;
    if (!reader || !current()) return;
    if (!this.can('manage_policies')) {
      this.draft = { yaml: '', workflows: [] };
      return;
    }
    this.busy = true;
    this.draftError = undefined;
    try {
      const options = {
        signal,
        cache: 'no-store',
        isCurrent: current,
      } as const;
      const profile = await request<UserProfile>('/auth/users/me', options);
      if (!current()) return;
      const { scope } = this.session.cache;
      if (
        !acceptsConsoleProfile(profile) ||
        profile.enroll_only ||
        profile.id !== scope.effectivePerson ||
        profile.account_id !== scope.account ||
        (profile.person_id ?? profile.id) !== scope.person ||
        (this.session.permissions !== null && profile.permissions === null) ||
        !hasPermission(profile.permissions, 'view_policies') ||
        !hasPermission(profile.permissions, 'manage_policies')
      ) {
        this.draftError = 'denied';
        return;
      }
      const [response, workflows] = await Promise.all([
        fetchWithAuth(
          REST_API_PREFIX + '/policies/export?format=yaml',
          options
        ),
        this.can('view_approvals') &&
        hasPermission(profile.permissions, 'view_approvals')
          ? request<ApprovalWorkflow[]>(APPROVAL_ROUTES_PATH, options).catch(
              () => []
            )
          : [],
      ]);
      if (!response.ok)
        throw new DirectoryError(
          'Could not read the policy file.',
          response.status
        );
      const yaml = await response.text();
      if (!current()) return;
      if (yaml.trim()) this.draft = { yaml, workflows };
      else this.draftError = 'unavailable';
    } catch (error) {
      if (current())
        this.draftError =
          error instanceof DirectoryError && error.status === 403
            ? 'denied'
            : 'unavailable';
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }
  private policyDialog(): unknown {
    if (this.draftError === 'denied')
      return html`<p role="alert">You cannot change rules here.</p>`;
    if (!this.canDescribe) return nothing;
    return html`
      ${this.draftError ? html`<p role="alert">Could not load the current policy file. Try Describe a change again.</p>` : nothing}
      <policy-generate-dialog
        .open=${!!this.draft}
        .proposalOnly=${!this.can('manage_policies')}
        .currentYaml=${this.draft?.yaml ?? ''}
        .workflows=${this.draft?.workflows ?? []}
        @sl-initial-focus=${(event: Event) => {
          // With reduced motion the prompt tab becomes visible after the panel.
          const dialog = event.currentTarget as HTMLElement;
          requestAnimationFrame(() => {
            const root = dialog.shadowRoot;
            if (root?.activeElement?.localName === 'sl-dialog')
              root.querySelector('sl-textarea')?.focus();
          });
        }}
        @policy-saved=${this.changed}
        @closed=${() => {
          if (!this.draft) return;
          this.draft = undefined;
          this.renderRoot
            .querySelector<HTMLElement>('#generate-policy')
            ?.focus();
        }}
      ></policy-generate-dialog>
    `;
  }
  private ruleActions(): unknown {
    return html`<div class="page-actions">
      ${this.more()}
      ${this.canDescribe ? html`<sl-button id="generate-policy" size="small" aria-haspopup="dialog" ?loading=${this.busy} @click=${this.describeChange}>Describe a change</sl-button>` : nothing}
      ${this.proposing ? html`<sl-button size="small" variant="primary" @click=${this.proposeRule}>Propose rule</sl-button>` : nothing}
      ${this.manage && this.allowed ? html`<sl-button size="small" variant="primary" ?disabled=${this.busy || (this.native && !this.defaults)} @click=${() => (this.native ? this.openNative(false) : this.workflows ? this.editWorkflow('new') : (this.dialog = 'write'))}>${this.native ? 'Change default' : this.workflows ? 'Create route' : 'Write a rule'}</sl-button>` : nothing}
    </div>`;
  }
  private more(): unknown {
    if (this.workflows && this.features.policies_console === false)
      return nothing;
    if (!this.native)
      return rulesMore(
        this.session.permissions,
        capabilitiesOf(this.features),
        this.features.preloop_agent === true
      );
    return html`<sl-dropdown hoist placement="bottom-end"
      ><sl-button slot="trigger" size="small" caret>More</sl-button
      ><sl-menu
        @sl-select=${(e: CustomEvent) => {
          const path = e.detail.item.value;
          if (this.native && ['import', 'export'].includes(path)) {
            if (this.session.cache.disposed) return;
            if (
              path === 'import' &&
              !canConfigureTool(this.session.permissions)
            )
              return;
            this.dispatchEvent(
              new CustomEvent('tools-action', { detail: path })
            );
          } else if (path) Router.go(path);
        }}
      >
        <sl-menu-item value="/console/agents/connections?dialog=connect"
          >Connect an agent</sl-menu-item
        >
        <sl-menu-item value="/console/tools?setup=mcp"
          >Connection setup</sl-menu-item
        >
        ${canConfigureTool(this.session.permissions) ? html`<sl-menu-item value="import">Import configuration</sl-menu-item>` : nothing}
        <sl-menu-item value="export" ?disabled=${this.exporting}
          >Export configuration</sl-menu-item
        >
        ${this.canApplyPreset ? html`<sl-menu-item @click=${() => this.openNative(true)}>Apply shell preset</sl-menu-item>` : nothing}
        <sl-menu-item value=${this.advancedNativeUrl()}
          >Usage and tool settings</sl-menu-item
        >
        ${this.can('view_approvals') ? html`<sl-menu-item value="/console/inbox/approval-routes">Approval routes</sl-menu-item>` : nothing}
      </sl-menu></sl-dropdown
    >`;
  }
  /** The editors that hold bulk actions and usage, named where they are used. */
  private advancedNativeUrl(): string {
    const url = new URL(location.href);
    url.searchParams.set('editor', 'advanced');
    return url.pathname + url.search + url.hash;
  }
  private toggleExceptions(event: Event): void {
    this.exceptions?.pager.disconnect();
    this.exceptions = undefined;
    if (
      (event.currentTarget as HTMLDetailsElement).open &&
      this.can('view_agents') &&
      this.defaults?.override_agent_ids.length
    )
      this.exceptions = new Directory(this, this.session, directory, {
        kind: 'overrides',
      });
    this.requestUpdate();
  }
  private dialogs(): unknown {
    if (!this.dialog) return nothing;
    if (this.dialog === 'write')
      return this.canWriteRule
        ? html`<write-rule
            overlay
            .session=${this.session}
            @close=${() => this.close()}
            @rule-saved=${() => this.changed()}
          ></write-rule>`
        : nothing;
    if (this.dialog === 'workflow')
      return html`<approval-workflow-dialog
        open
        reviewed
        .initialModel=${new URL(this.address).searchParams.get('ai_model_id') || ''}
        .policy=${this.policy}
        .dependencies=${this.selected ? this.selected.used : 0}
        .existingPolicies=${this.list?.pager.rows || []}
        @saved=${this.saved}
        @close=${() => this.close()}
      ></approval-workflow-dialog>`;
    const row = this.selected;
    const removing = this.dialog === 'remove';
    const preset = this.mode === 'preset';
    if (
      (preset && !this.canApplyPreset) ||
      (removing && (!row || !this.canRemove(row)))
    )
      return nothing;
    return html`<sl-dialog
      open
      label=${this.secret ? 'Webhook signing secret' : removing ? 'Delete route' : this.dialog}
      @sl-request-close=${(e: Event) => {
        if (e.target === e.currentTarget) {
          e.preventDefault();
          if (!this.busy) this.close();
        }
      }}
    >
      <div class="fields" ?inert=${this.busy}>
        ${
          this.secret
            ? html`<p>Save this secret now. You can only see it once.</p>
                <code>${this.secret}</code>`
            : removing && row
              ? html`<p>
                    ${approvalRouteLabel(row.name)} · ${workflowUsage(row.used)}
                    ${row.rules?.join(', ')}
                  </p>
                  ${
                    (row.requires_replacement ?? (row.used || row.default))
                      ? html`<p>
                            Choose a replacement for existing rules and tool
                            defaults before deleting this route.
                          </p>
                          ${this.picker('Replacement route')}`
                      : nothing
                  }`
              : this.plan
                ? html`<p>
                      ${this.plan.route ? routeText(this.plan.route) : 'Native approval prompts will be approved automatically.'}
                    </p>
                    <p>
                      ${this.plan.inherited} agents inherit the default.
                      ${this.plan.overrides} agent overrides stay in place. No
                      device evidence. Agents need an installed approval check.
                    </p>
                    ${this.plan.warnings.map((issue) => html`<small>${issue}</small>`)}
                    ${this.plan.items.map((item) => html`<div class="line"><span>${item.tool} · ${item.label}</span>${item.state}</div>`)}`
                : html`${
                    preset
                      ? html`<p>
                          Review destructive shell commands before they run.
                          Existing rules stay ahead of new permissions.
                        </p>`
                      : html`<label
                          >Default for native calls<select
                            @change=${(e: Event) => (this.mode = (e.target as HTMLSelectElement).value)}
                          >
                            <option
                              value="enforce"
                              ?selected=${this.mode === 'enforce'}
                            >
                              Enforce
                            </option>
                            <option
                              value="off"
                              ?selected=${this.mode === 'off'}
                            >
                              Approve automatically
                            </option>
                          </select></label
                        >`
                  }
                  ${this.mode !== 'off' ? this.picker('Approval route') : nothing}`
        }
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      </div>
      <footer slot="footer">
        <sl-button
          size="small"
          ?disabled=${this.busy}
          @click=${() => (this.plan ? (this.plan = undefined) : this.close())}
          >${this.plan ? 'Back' : 'Close'}</sl-button
        >
        ${
          this.secret
            ? nothing
            : removing
              ? html`<sl-button
                  size="small"
                  variant="danger"
                  outline
                  ?disabled=${this.busy}
                  @click=${this.removeWorkflow}
                  >Delete</sl-button
                >`
              : html`<sl-button
                  size="small"
                  variant="primary"
                  ?disabled=${this.busy}
                  @click=${this.updateNative}
                  >${this.plan ? (preset ? 'Apply shell preset' : 'Save default') : 'Review'}</sl-button
                >`
        }
      </footer></sl-dialog
    >`;
  }
  private picker(label: string): unknown {
    return html`<rule-picker
      kind="workflows"
      .session=${this.session}
      .label=${label}
      placeholder="Choose a route"
      .selected=${this.workflow}
      @choose=${(e: CustomEvent) => (this.workflow = e.detail?.id || '')}
    ></rule-picker>`;
  }
  private resultCount(): unknown {
    const count = this.list?.totals;
    if (!count) return html`<sl-skeleton effect="none"></sl-skeleton>`;
    const search = this.kind === 'rules' && this.filters.q;
    if (!count.total) return search ? '0 saved rules' : nothing;
    const total =
      count.matched.toLocaleString() + ' of ' + count.total.toLocaleString();
    if (count.rows !== undefined && count.rows < count.matched) {
      return (
        total +
        (search ? ' saved rules in ' : ' rules in ') +
        count.rows.toLocaleString() +
        (count.rows === 1 ? ' row' : ' rows')
      );
    }
    return total + (search ? ' saved rules' : '');
  }

  private toolbar(): unknown {
    const f = this.filters;
    const choice = (key: string, label: string, choices: string[][]): unknown =>
      filter(
        label,
        (f[key] || '').replace(/ /g, '_'),
        choices.map(([id, text]) => [id.replace(/ /g, '_'), text]),
        (v) =>
          this.updateFilter(
            key,
            choices.find(([id]) => id.replace(/ /g, '_') === v)?.[0] || ''
          )
      );
    const text = (key: string, label: string): unknown =>
      html`<sl-input
        size="small"
        clearable
        aria-label=${label}
        placeholder=${label}
        .value=${f[key] || ''}
        class=${key === 'q' ? 'search' : 'fine'}
        @sl-input=${(e: Event) => this.updateFilter(key, (e.target as HTMLInputElement).value)}
      ></sl-input>`;
    const advanced = this.extra || this.phoneFilters;
    const active = Object.entries(f).filter(
      ([key, value]) =>
        value && !['q', 'sort', 'defaults', 'generated'].includes(key)
    ).length;
    return html`<div class="bar page-bar" ?data-expanded=${this.phoneFilters}>
        ${text('q', 'Search ' + this.heading.toLowerCase())}
        <sl-button
          size="small"
          class="phone"
          aria-expanded=${this.phoneFilters}
          aria-controls="rule-choices"
          @click=${() => (this.phoneFilters = !this.phoneFilters)}
          >Filters${active ? ' (' + active + ')' : nothing}</sl-button
        >
        <div class="choices" id="rule-choices">
          ${choice(
            'state',
            'All states',
            this.native
              ? Object.values(nativeFilters).map((v) => [v, v])
              : this.workflows
                ? [
                    ['Ready', 'Ready'],
                    ['Needs setup', 'Needs setup'],
                  ]
                : [
                    ['on', 'On'],
                    ['off', 'Off'],
                  ]
          )}
          ${
            this.native
              ? choice('source', 'Any agent', [
                  ...NATIVE_ADAPTERS.map((a) => [a.value, a.label]),
                  ['seen', 'Seen from agents'],
                ])
              : this.workflows
                ? choice(
                    'scope',
                    'All channels',
                    [
                      'Inbox',
                      'Slack',
                      'Model',
                      'Webhook',
                      'Teams',
                      'Mattermost',
                    ].map((v) => [v, v])
                  )
                : html` ${choice('action', 'All decisions', Object.entries(actions))}
                    <sl-button
                      size="small"
                      class="wide"
                      aria-expanded=${this.extra}
                      @click=${() => (this.extra = !this.extra)}
                      >Filters</sl-button
                    >
                    ${
                      advanced
                        ? html`${choice('source', 'All sources', [
                            ['mcp', 'Servers'],
                            ['builtin', 'Preloop'],
                            ['agent', 'Native tools'],
                          ])}${this.can('view_approvals') ? text('workflow', 'Route') : nothing}${text('scope', 'Tool or agent')}`
                        : nothing
                    }`
          }
          <sl-select
            aria-label="Sort by"
            class="phone"
            size="small"
            .value=${f.sort || this.firstSort}
            @sl-change=${(event: Event) => this.updateFilter('sort', (event.target as HTMLSelectElement).value)}
          >
            ${columns[this.kind]
              .filter((col) => col.sort)
              .map(
                (col) =>
                  html` <sl-option value=${col.sort!}
                      >Sort by ${col.label} ↑</sl-option
                    >
                    <sl-option value=${'-' + col.sort}
                      >Sort by ${col.label} ↓</sl-option
                    >`
              )}
          </sl-select>
          ${
            this.native && (f.states || f.sources)
              ? nothing
              : this.native
                ? pinControl('native', {
                    native_rule: Object.keys(nativeFilters).find(
                      (k) => nativeFilters[k] === f.state
                    ),
                    native_agent: f.source,
                    sort: f.sort,
                  })
                : this.workflows
                  ? pinControl('workflows', {
                      state: f.state?.replace(' ', '_'),
                      tool: f.scope,
                      sort: f.sort,
                    })
                  : pinControl('rules', {
                      state: f.state,
                      outcome: f.action,
                      server: f.source,
                      sort: f.sort,
                      restricted: !!(f.workflow || f.scope),
                    })
          }
        </div>
        <span class="count" data-skeleton-count aria-live="polite"
          >${this.resultCount()}</span
        >
      </div>
      ${this.native ? this.anyOf() : nothing}`;
  }
  /** Every value of a repeated native filter stays visible and removable. */
  private anyOf(): unknown {
    const many = anyOf(new URL(this.address || location.href).searchParams, [
      'native_rule',
      'native_agent',
    ]);
    const agents: Record<string, string> = Object.fromEntries([
      ...NATIVE_ADAPTERS.map((a) => [a.value, a.label]),
      ['seen', 'Seen from agents'],
    ]);
    return anyOfLine(
      Object.entries(many).map(([key, values]) => ({
        key,
        label: key === 'native_rule' ? 'State' : 'Agent',
        values: values.map((value) => ({
          value,
          label:
            (key === 'native_rule' ? nativeFilters : agents)[value] || value,
        })),
      })),
      (key, value) => {
        const url = withoutValue(new URL(location.href), key, value);
        history.replaceState(history.state, '', url);
        this.address = url.href;
        void this.updateComplete.then(() =>
          (
            this.renderRoot.querySelector<HTMLElement>('[data-any-of]') ??
            this.renderRoot.querySelector<HTMLElement>('.bar sl-input')
          )?.focus()
        );
      }
    );
  }
  render(): unknown {
    if (!this.session?.enabled || this.session.cache.disposed) return nothing;
    const reviews =
      this.kind === 'rules' && this.can('view_policies')
        ? policyReviews(
            this.session.cache,
            new URL(this.address).searchParams.get('proposal'),
            this.can('manage_policies') || 'mine',
            this.changed,
            this.filters.q
          )
        : nothing;
    if (!this.allowed && this.kind === 'rules' && this.can('view_policies'))
      return html`<main class="page">
        <div class="page-top">
          <header class="page-head">
            <div>
              <h1 tabindex="-1">Rules</h1>
              <div class="page-state" role="status">
                ${this.proposing ? 'You can propose model rules. Tool rules require access to tools.' : 'You need permission to view tools to see the rule list.'}
              </div>
            </div>
            ${this.ruleActions()}
          </header>
          ${this.navigation()}
        </div>
        ${this.policyDialog()} ${reviews}
      </main>`;
    if (!this.allowed)
      return html`<p role="alert">
        You cannot open ${this.heading} here. An account admin can review your
        access. <a href="/console">Home</a>
      </p>`;
    const overrides = this.defaults?.override_agent_ids;
    return html`<main class="page">
      <div class="page-top">
        <header class="page-head">
          <div>
            <h1 tabindex="-1">${this.heading}</h1>
            <div class="page-state">
              ${this.native ? 'See which native calls ask for approval.' : this.workflows ? 'Choose where held calls go and how long they wait.' : 'See which calls will be held and who will be asked.'}
            </div>
          </div>
          ${this.ruleActions()}
        </header>
        ${this.navigation()}
      </div>
      ${this.policyDialog()}
      ${this.kind === 'rules' && this.can('manage_agents') ? html`<discovery-rule-form summary .session=${this.session}></discovery-rule-form>` : nothing}
      ${
        this.native && this.can('view_policies')
          ? html`<details @toggle=${this.toggleExceptions}>
              <summary>
                ${this.defaults ? 'Account default · ' + (this.defaults.defaults.native_tool_approvals === 'off' ? 'Approve automatically' : 'Enforce') + ' · ' + overrides?.length + (overrides?.length === 1 ? ' override' : ' overrides') : this.defaultsFailed ? 'Account default not loaded' : html`<sl-skeleton effect="none"></sl-skeleton>`}
              </summary>
              <answer-window
                scope="account"
                .editable=${this.can('manage_account') && this.can('manage_policies')}
              ></answer-window>
              <p>
                No device evidence. A missing approval check can leave calls
                outside this default.
              </p>
              ${this.exceptions?.render(
                'Agent overrides',
                [{ label: 'Agent' }],
                ({ id, name }) => ({
                  id,
                  name,
                  href: '/console/agents/' + id + '?tab=rules',
                  facts: [],
                }),
                () => {},
                'No visible agent overrides.',
                true
              )}
            </details>`
          : nothing
      }
      ${this.proposing ? html`<small>${this.can('manage_policies') ? 'You can edit model rules and propose tool rules. Direct tool edits require Manage tools (manage_tools) and View requests (view_approvals).' : 'You can propose tool and model rules for review.'}</small>` : !this.manage ? html`<small>${this.kind === 'rules' ? 'The rule list is read only.' : 'Read only.'} An account admin can review your access.</small>` : nothing}
      ${this.message ? html`<p role="status">${this.message}</p>` : nothing}
      ${
        this.error && !this.dialog
          ? html`<p role="alert">
              ${this.error}
              <sl-button
                size="small"
                @click=${() => {
                  this.error = '';
                  this.refresh();
                  if (this.native)
                    void this.loadDefaults(this.controller!.signal);
                }}
                >${this.defaultsFailed ? 'Try again' : 'Retry'}</sl-button
              >
            </p>`
          : nothing
      }
      ${this.toolbar()} ${this.madeOpen ? this.made() : nothing} ${reviews}
      ${
        this.list
          ? keyed(
              this.kind,
              this.list.render(
                this.heading,
                columns[this.kind],
                this.changing ? (item) => this.row(item) : this.row,
                (order) => this.updateFilter('sort', order),
                this.list.totals?.total
                  ? html`${this.kind === 'rules' ? 'No saved rules match.' : 'No matches.'}
                      <sl-button
                        size="small"
                        @click=${() => this.updateFilter('', '')}
                        >Clear filters</sl-button
                      >`
                  : this.native
                    ? html`<a href="/console/agents">Onboard an agent</a> to see
                        its native tools.`
                    : this.workflows
                      ? 'Create a route to send held calls to the right people.'
                      : this.manage
                        ? 'Write a rule to decide when a call needs approval.'
                        : 'No rules yet.'
              )
            )
          : nothing
      }
      ${this.madeOpen ? nothing : this.made()} ${this.dialogs()}
    </main>`;
  }
}
