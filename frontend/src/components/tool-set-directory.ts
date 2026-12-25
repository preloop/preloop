import {
  continueSetup,
  directoryColumns,
  pendingSetActions,
  serviceQuery,
  setupReturn,
  toolsSetup,
} from './tools-route';
import { hasInAppHistory } from '../utils/in-app-history';
import { hasPermission } from '../permissions';
import './grant-access-wizard';
import { pinControl } from './pin-view';
import { html, css, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { pageTitle } from '../utils/page-title';
import { keyed } from 'lit/directives/keyed.js';
import { ref } from 'lit/directives/ref.js';
import { discoveryToggle, mcpEndpoint } from './mcp-discovery';
import { type ConsoleSession } from '../console-session';
import {
  assignmentBlocker,
  bindingPath,
  type SetInput,
  type MemberAccess,
  type SetRule,
  type SetMember,
  type Caller,
} from '../services/tool-sets';
import { type ConsoleRow } from './console-windowed-list';
import {
  Directory,
  filter,
  focusTitle,
  inventory,
  invalidateTools,
  request,
  selections,
  tabs,
  toolsStyles,
  type ServerSummary,
  type ToolRoute,
} from './tool-directory';
import { confirmDialog } from './confirm-dialog';
import { type AllowsState } from './what-this-allows';
import './what-this-allows';
import './effective-access-preview';
import { clientServers, type MCPSetupDialog } from './mcp-setup-dialog';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';

interface SetSummary {
  id: string;
  name: string;
  slug: string;
  enabled: boolean;
  read_only: boolean;
  approve_changes?: boolean;
  selected: number;
  whole: number;
  include_builtins: boolean;
  assigned: number;
}
interface Assignment extends Caller {
  subject_id: string;
  assigned: string | null;
  limits: { label: string; name: string; source: string }[];
}
interface Review {
  review: string;
  rules: SetRule[];
  future: boolean;
  assigned: number;
  selected: number;
  held: number;
  workflow: string | null;
}
interface Selection extends SetInput {
  id: string;
  revision: string;
  sources: Record<string, string>;
}
interface Projection {
  review: string;
  selected: number | null;
  held: number;
  limits: string[];
  blocked?: { server: string; name: string; limit: string; reason: string };
}
type Mode = 'read' | 'approval' | 'custom';
type Stage = 'edit' | 'scope' | 'review' | 'saved' | 'assign' | 'confirm';
const callerKinds = {
  users: 'Member',
  agents: 'Agent',
  teams: 'Team',
  clients: 'Signed-in app',
  keys: 'API key',
};
const path = '/console/tools/tool-sets';

/** Access owns principal grants. Credentials bind to their own connection. */
function assignHref(setId: string, caller?: Assignment): string {
  const params = new URLSearchParams({ give: caller?.subject_id || '' });
  if (caller) params.set('kind', caller.kind);
  params.set('set', caller?.tool_set_id === setId ? 'clear' : setId);
  return '/console/people/access?' + params;
}
const value = (e: Event): string => (e.target as HTMLInputElement).value;
const checked = (e: Event): boolean => (e.target as HTMLInputElement).checked;
const slug = (name: string): string =>
  name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 80)
    .replace(/-$/, '');
const empty = (): SetInput => ({
  name: '',
  slug: '',
  description: '',
  enabled: true,
  include_builtins: false,
  read_only: true,
  members: [],
  rules: [],
});
const same = (a: SetMember, b: SetMember): boolean =>
  a.mcp_server_id === b.mcp_server_id && a.tool_name === b.tool_name;
const scope = (row: SetSummary): string =>
  !row.selected && !row.include_builtins
    ? 'No tools'
    : [
        row.read_only
          ? 'Read only'
          : row.approve_changes
            ? 'Writes need approval'
            : 'Selected tools',
        row.whole
          ? row.whole + ' whole ' + (row.whole === 1 ? 'server' : 'servers')
          : '',
        row.selected > row.whole ? row.selected - row.whole + ' named' : '',
        row.include_builtins ? 'Built-ins' : '',
      ]
        .filter(Boolean)
        .join(' · ');

function subject(
  row: Assignment
): { kind: 'member' | 'agent' | 'client'; id: string } | null {
  if (row.kind === 'users') return { kind: 'member', id: row.subject_id };
  if (row.kind === 'agents') return { kind: 'agent', id: row.subject_id };
  if (row.kind === 'clients')
    return { kind: 'client', id: row.user_id + ':' + row.subject_id };
  return null;
}

@customElement('tool-set-directory')
export class ToolSetDirectory extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  @property() address = '';
  @state() private mine?: MemberAccess;
  @state() private accessFailed = false;
  private granting = false;
  private params = new URLSearchParams();
  private get directoryHref(): string {
    return setupReturn(this.params)
      ? path +
          '?setup_return=mcp' +
          serviceQuery(this.params.get('setup_service'))
      : path;
  }
  private initialSetId = '';
  private returnFocus = false;
  private accessRead?: AbortController;
  @state() private stage?: Stage;
  @state() private selected?: Selection;
  @state() private draft: SetInput = empty();
  @state() private proposal?: Review;
  @state() private caller?: Assignment;
  @state() private fresh = false;
  @state() private projection?: Projection;
  @state() private loadFailure = false;
  private labels: Record<string, string> = {};
  private projectionId = 0;
  @state() private busy = false;
  @state() private message = '';
  @state() private mode: Mode = 'read';
  private clientServers: MCPSetupDialog['servers'] = [];
  private clientRead?: AbortController;
  @state() private clientSet?: SetSummary;
  @state() private discoveryFor?: SetSummary;
  @state() private savedDiscovery = false;
  private forgetSession?: () => void;

  /** Details disappear on collapse and when a virtualized row leaves the list. */
  private readonly watchEndpoint = (element?: Element): void => {
    if (!element) this.discoveryFor = undefined;
  };
  @state() private builtin: { name: string; read_hint: boolean }[] = [];
  @state() private source = 'tools';
  @state() private confirmFuture = false;
  private search = '';
  private pickerSearch = '';
  private kind = '';
  private stateFilter = '';
  private sort = 'name';
  private list?: Directory<SetSummary>;
  private callers?: Directory<Assignment>;
  private choices?: Directory<ToolRoute | ServerSummary>;
  private timer?: number;
  private requestId = 0;
  private opener?: HTMLElement;
  private requested = '';
  private readonly lifetime = new AbortController();
  static styles = [
    ...toolsStyles,
    css`
      sl-dialog {
        --width: 42rem;
      }
      .picker {
        --console-list-height: 28dvh;
        min-width: 0;
      }
      .picker .bar sl-input {
        flex: 1 1 12rem;
      }
      .picker .bar {
        margin-block: var(--sl-spacing-small);
      }
      .selection {
        max-height: 12rem;
        overflow: auto;
      }
      p {
        margin: 0;
        line-height: 1.55;
      }
      .line > sl-button {
        max-width: 100%;
      }
      code {
        overflow-wrap: anywhere;
      }
    `,
  ];
  private async connectClient(row: SetSummary): Promise<void> {
    this.clientRead?.abort();
    const { signal } = (this.clientRead = new AbortController());
    const session = this.session;
    this.message = 'Checking your tool sets…';
    this.clientSet = undefined;
    try {
      const [mine, servers] = await Promise.all([
        request<MemberAccess>('/tool-sets/mine', { cache: 'no-store', signal }),
        clientServers(session, signal, row),
      ]);
      if (signal.aborted || session.cache.disposed) return;
      if (!mine.can_manage || assignmentBlocker(mine) || !row.enabled)
        throw new Error('Tool set unavailable.');
      this.mine = mine;
      this.clientServers = servers;
      this.message = '';
      this.clientSet = row;
    } catch {
      if (!signal.aborted && !session.cache.disposed)
        this.message =
          'Could not verify this tool set and your provider connections. Reopen setup to try again.';
    }
  }

  private clearEndpoint(): void {
    this.clientRead?.abort();
    this.clientServers = [];
    this.clientSet = undefined;
    this.discoveryFor = undefined;
    this.savedDiscovery = false;
  }

  protected willUpdate(changed: PropertyValues): void {
    if (changed.has('session')) {
      this.forgetSession?.();
      this.forgetSession = this.session.cache.onDispose(() => {
        this.clearEndpoint();
        this.requestUpdate();
      });
    }
    if (changed.get('clientSet') && !this.clientSet)
      this.discoveryFor = undefined;
    if (
      this.clientSet &&
      !this.list?.pager.rows.some(
        (row) =>
          row.enabled &&
          row.id === this.clientSet?.id &&
          row.slug === this.clientSet.slug
      )
    ) {
      this.clearEndpoint();
      this.message = 'Choose an enabled tool set to connect an agent.';
    }
    if (!changed.has('session') && !changed.has('address')) return;
    this.clearEndpoint();
    const params = new URL(this.address || location.href, location.href)
      .searchParams;
    this.params = params;
    document.title = pageTitle('Tool sets');
    const returning = this.granting;
    this.granting = toolsSetup(params) === 'access';
    this.returnFocus =
      !this.granting && (returning || history.state?.returnToGiveAccess);
    this.initialSetId = this.granting ? params.get('set') || '' : '';
    if (this.granting || changed.has('session')) {
      ++this.requestId;
      this.release();
      this.stage = undefined;
      this.clientSet = undefined;
    }
    if (!hasPermission(this.session.permissions, 'view_tools')) {
      this.mine = undefined;
      this.requested = '';
      return;
    }
    if (changed.has('session') || this.granting || returning) this.readAccess();
    this.search = params.get('q') || '';
    this.stateFilter = params.get('state') || '';
    this.sort = params.get('sort') || 'name';
    this.load();
    const id = params.get('set');
    this.requested = this.granting
      ? ''
      : id || (params.get('dialog') === 'create' ? 'create' : '');
  }
  private readAccess(): void {
    this.accessRead?.abort();
    const { signal } = (this.accessRead = new AbortController());
    const { cache } = this.session;
    this.accessFailed = false;
    const read = cache.read(
      { resource: 'tool.set.mine' },
      (s) =>
        request<MemberAccess>('/tool-sets/mine', {
          signal: s,
          cache: 'no-store',
        }),
      signal
    );
    // A cached summary can describe assignments, never authorize a grant.
    this.mine = this.granting ? undefined : read.hit?.value;
    void read.refresh.then(
      (mine) => {
        if (signal.aborted || cache.disposed) return;
        if (typeof mine?.can_manage !== 'boolean') this.accessFailed = true;
        else this.mine = mine;
      },
      () => {
        if (signal.aborted || cache.disposed) return;
        this.mine = undefined;
        this.accessFailed = true;
      }
    );
  }
  private closeGrant(): void {
    if (!this.isConnected || this.session.cache.disposed || !this.granting)
      return;
    if (hasInAppHistory()) {
      history.back();
      return;
    }
    // A saved link can be the first history entry, including in a new tab.
    const url = new URL(location.href);
    url.searchParams.delete('setup');
    if (url.pathname === '/console/tools' && !url.searchParams.has('tab'))
      url.pathname = path;
    history.replaceState(history.state, '', url);
    window.dispatchEvent(
      new PopStateEvent('popstate', { state: history.state })
    );
  }
  protected updated(): void {
    if (this.returnFocus && !this.requested) {
      const link = this.renderRoot.querySelector('sl-button[data-give]') as
        HTMLElementTagNameMap['sl-button'] | null;
      if (link) {
        this.returnFocus = false;
        if (history.state?.returnToGiveAccess) {
          const state = { ...history.state };
          delete state.returnToGiveAccess;
          history.replaceState(state, '', location.href);
        }
        void link.updateComplete.then(() => {
          if (link.isConnected) link.focus({ preventScroll: true });
        });
      }
    }
    if (
      this.requested &&
      this.mine?.can_manage &&
      this.list?.pager.ready &&
      this.list.totals &&
      this.list.totals.can_manage !== false
    ) {
      const id = this.requested;
      this.requested = '';
      void this.open(id === 'create' ? '' : id, 'edit');
    }
    // Seed the newly mounted dialog once. Its own controls take over on open.
    if (this.clientSet && this.discoveryFor === this.clientSet) {
      const dialog =
        this.renderRoot.querySelector<MCPSetupDialog>('mcp-setup-dialog');
      if (dialog && !dialog.hasUpdated) dialog.initialDiscovery = true;
    }
  }
  disconnectedCallback(): void {
    this.accessRead?.abort();
    this.lifetime.abort();
    this.requestId++;
    this.forgetSession?.();
    this.clearEndpoint();
    this.list?.pager.disconnect();
    this.release();
    super.disconnectedCallback();
  }
  private release(): void {
    window.clearTimeout(this.timer);
    this.callers?.pager.disconnect();
    this.callers = undefined;
    this.choices?.pager.disconnect();
    this.choices = undefined;
  }
  private load(): void {
    this.clearEndpoint();
    this.list?.pager.disconnect();
    this.list = new Directory(this, this.session, selections, {
      query: this.search,
      state: this.stateFilter,
      sort: this.sort,
    });
  }
  private changeFilter(key: string, text: string): void {
    if (key === 'sort') this.sort = text;
    else if (key === 'q') this.search = text;
    else this.stateFilter = text;
    const url = new URL(location.href);
    if (text) url.searchParams.set(key, text);
    else url.searchParams.delete(key);
    history.replaceState(history.state, '', url);
    this.load();
    this.requestUpdate();
  }
  private close(): void {
    this.savedDiscovery = false;
    this.requestId++;
    this.projectionId++;
    this.release();
    this.stage = undefined;
    this.selected = undefined;
    this.caller = undefined;
    this.message = '';
    this.proposal = undefined;
    this.busy = false;
    this.fresh = false;
    const url = new URL(location.href);
    url.searchParams.delete('set');
    url.searchParams.delete('dialog');
    history.replaceState(history.state, '', url);
    const target = this.opener;
    void this.updateComplete.then(() => {
      if (target?.isConnected) target.focus();
      else this.renderRoot.querySelector<HTMLElement>('[data-create]')?.focus();
    });
  }
  private go(stage: Stage): void {
    this.stage = stage;
    this.message = '';
    this.fresh = false;
    void focusTitle(this);
  }
  private async open(id: string, stage: Stage): Promise<void> {
    if (this.busy || this.session.cache.disposed) return;
    this.discoveryFor = undefined;
    const generation = ++this.requestId;
    this.opener =
      (this.renderRoot.querySelector('tool-directory-list')?.shadowRoot
        ?.activeElement as HTMLElement) ||
      (this.shadowRoot?.activeElement as HTMLElement);
    this.source = 'tools';
    this.pickerSearch = '';
    this.kind = '';
    this.proposal = undefined;
    this.caller = undefined;
    this.confirmFuture = false;
    this.selected = undefined;
    this.labels = {};
    this.loadFailure = false;
    this.projection = undefined;
    this.draft = empty();
    this.mode = 'read';
    this.go(stage);
    if (id) {
      this.busy = true;
      try {
        const read = this.session.cache.read(
          { resource: 'tool.set', filters: { id } },
          (signal) =>
            request<Selection>(
              '/tool-sets/selection/' + encodeURIComponent(id),
              { signal }
            ),
          this.lifetime.signal
        );
        const row = await read.refresh;
        if (generation !== this.requestId) return;
        const { id: _, revision: __, sources, ...input } = row;
        this.labels = { ...sources };
        this.selected = row;
        this.draft = input;
        this.mode = row.read_only
          ? 'read'
          : row.approve_changes
            ? 'approval'
            : 'custom';
      } catch {
        if (generation === this.requestId) {
          this.loadFailure = true;
          this.message =
            'Could not load this tool set. Reopen it to try again.';
        }
        return;
      } finally {
        if (generation === this.requestId) this.busy = false;
      }
    }
    if (stage === 'assign') this.loadCallers();
    else if (stage === 'review') {
      this.change({ enabled: !this.draft.enabled });
      await this.review();
    } else this.loadChoices();
  }
  private change(patch: Partial<SetInput>): void {
    this.draft = { ...this.draft, ...patch };
    this.proposal = undefined;
    this.message = '';
    this.fresh = false;
    this.confirmFuture = false;
  }
  private loadChoices(): void {
    this.choices?.pager.disconnect();
    this.choices = undefined;
    if (this.source === 'builtins') {
      void request<typeof this.builtin>('/tool-sets/builtins', {
        signal: this.lifetime.signal,
      }).then(
        (rows) => (this.builtin = rows),
        () =>
          (this.message =
            'Could not load built-ins. Choose Built-ins again to retry.')
      );
    } else {
      this.choices = new Directory(this, this.session, inventory, {
        tools: String(this.source === 'tools'),
        query: this.pickerSearch,
      });
    }
    this.requestUpdate();
  }
  private loadCallers(): void {
    this.callers?.pager.disconnect();
    this.callers = new Directory(this, this.session, selections, {
      callers: 'true',
      set_id: this.stage === 'assign' ? '' : this.selected?.id || '',
      query: this.pickerSearch,
      state: this.kind,
    });
  }
  private async review(): Promise<void> {
    if (this.busy) return;
    this.busy = true;
    this.message = '';
    const id = ++this.requestId;
    try {
      const current = this.selected;
      const result = await request<Review>(
        '/tool-sets/review' +
          (current
            ? '?set_id=' + current.id + '&revision=' + current.revision
            : ''),
        {
          method: 'POST',
          body: JSON.stringify(this.draft),
          signal: this.lifetime.signal,
        }
      );
      if (id !== this.requestId) return;
      this.go('review');
      this.proposal = result;
      this.pickerSearch = '';
      this.kind = '';
      if (result.assigned) this.loadCallers();
    } catch (error) {
      if (id === this.requestId) {
        this.message = (error as Error).message;
        if (!this.proposal && this.stage === 'review') this.stage = 'scope';
      }
    } finally {
      if (id === this.requestId) this.busy = false;
    }
  }
  private invalidate(): void {
    invalidateTools(this.session.cache);
    void this.list?.pager.refresh();
  }
  private async save(): Promise<void> {
    if (
      this.busy ||
      !this.proposal ||
      this.session.cache.disposed ||
      (this.proposal.assigned &&
        (!this.caller ||
          !this.projection ||
          (subject(this.caller) && !this.fresh))) ||
      ((this.proposal.future || this.draft.include_builtins) &&
        !this.confirmFuture)
    )
      return;
    this.busy = true;
    this.message = '';
    const id = ++this.requestId;
    try {
      const result = await request<{ id: string }>(
        '/tool-sets' +
          (this.selected ? '/' + this.selected.id : '') +
          '?review=' +
          this.proposal.review,
        {
          method: this.selected ? 'PUT' : 'POST',
          body: JSON.stringify({ ...this.draft, rules: this.proposal.rules }),
          signal: this.lifetime.signal,
        }
      );
      this.invalidate();
      if (id !== this.requestId) return;
      this.projection = undefined;
      this.selected = undefined;
      this.go('saved');
      const verified = await request<Selection>(
        '/tool-sets/selection/' + result.id,
        { signal: this.lifetime.signal }
      );
      if (id === this.requestId) {
        this.selected = verified;
        if (this.caller) void this.project(this.caller);
      }
    } catch (error) {
      if (id !== this.requestId) return;
      if (this.stage === 'saved') {
        this.message =
          'Saved. Could not verify the selection. Reopen it to check access.';
        return;
      }
      this.stage = 'scope';
      this.proposal = undefined;
      this.caller = undefined;
      this.message = (error as Error).message;
      this.invalidate();
    } finally {
      if (id === this.requestId) this.busy = false;
    }
  }
  private async deleteSet(row: SetSummary): Promise<void> {
    if (this.busy || row.assigned) return;
    const confirm = await confirmDialog({
      title: 'Delete tool set?',
      message:
        'Remove ' + row.name + ' and its endpoint? This cannot be undone.',
      variant: 'danger',
      confirmLabel: 'Delete tool set',
    });
    if (
      !confirm ||
      this.busy ||
      this.session.cache.disposed ||
      !this.isConnected
    )
      return;
    this.busy = true;
    this.message = '';
    try {
      await request('/tool-sets/' + row.id, { method: 'DELETE' });
      this.invalidate();
      this.message = 'Tool set deleted.';
    } catch (error) {
      this.message = (error as Error).message;
      this.invalidate();
    } finally {
      this.busy = false;
    }
  }
  private async project(row: Assignment): Promise<void> {
    if (!this.selected) return;
    const generation = ++this.projectionId;
    this.caller = row;
    this.fresh = false;
    this.projection = undefined;
    this.message = '';
    const removing =
      this.stage === 'confirm' && row.tool_set_id === this.selected.id;
    try {
      const data = await request<Projection>('/tool-sets/projection', {
        method: 'POST',
        signal: this.lifetime.signal,
        body: JSON.stringify({
          kind: row.kind,
          subject_id: row.subject_id,
          user_id: row.user_id,
          previous: row.tool_set_id,
          target: removing ? null : this.selected.id,
          proposed:
            this.stage === 'review'
              ? { ...this.draft, rules: this.proposal?.rules }
              : null,
        }),
      });
      if (generation === this.projectionId) this.projection = data;
    } catch (error) {
      if (generation === this.projectionId)
        this.message = (error as Error).message;
    }
  }
  private async assign(): Promise<void> {
    const row = this.caller,
      set = this.selected;
    if (
      !row ||
      !set ||
      !this.projection ||
      (!!subject(row) && row.tool_set_id !== set.id && !this.fresh) ||
      this.busy ||
      this.session.cache.disposed
    )
      return;
    const generation = ++this.requestId;
    this.busy = true;
    const removing = row.tool_set_id === set.id;
    const caller = { ...row, id: row.subject_id };
    try {
      await request('/tool-sets' + bindingPath(caller), {
        method: 'PUT',
        body: JSON.stringify({
          tool_set_id: removing ? null : set.id,
          previous: row.tool_set_id,
          revision: set.revision,
          review: this.projection.review,
        }),
        signal: this.lifetime.signal,
      });
      this.invalidate();
      if (generation !== this.requestId) return;
      this.go('saved');
      if (removing) this.caller = undefined;
      else void this.project({ ...row, tool_set_id: set.id });
      this.message = removing
        ? 'Direct assignment removed. Other limits still apply.'
        : 'Access saved. Other limits still apply.';
    } catch (error) {
      if (generation === this.requestId) {
        this.message = (error as Error).message;
        this.fresh = false;
        this.projection = undefined;
        this.invalidate();
      }
    } finally {
      if (generation === this.requestId) this.busy = false;
    }
  }
  private endpoint(
    slug: string,
    discovery: boolean,
    change: (enabled: boolean) => void
  ): unknown {
    const url = mcpEndpoint(slug, discovery);
    return html`${discoveryToggle(discovery, change)}
      <div class="line">
        <code>${url}</code>
        <sl-copy-button
          .value=${url}
          copy-label="Copy endpoint"
        ></sl-copy-button>
      </div>`;
  }

  private savedEndpoint(): unknown {
    const row = this.selected;
    if (!row)
      return this.busy
        ? html`<p role="status">Checking the saved tool set…</p>`
        : nothing;
    return html`<p>${row.name} · ${row.enabled ? 'Active' : 'Disabled'}</p>
      ${
        row.enabled && row.slug
          ? html` ${this.endpoint(row.slug, this.savedDiscovery, (enabled) => (this.savedDiscovery = enabled))}
              <a href=${assignHref(row.id)}>Assign</a>`
          : nothing
      }
      ${this.preview()}`;
  }

  private row(row: SetSummary): ConsoleRow {
    const active = row.enabled && !!row.slug;
    const discovery = active && this.discoveryFor === row;
    const url = mcpEndpoint(row.slug, discovery);
    const link = new URL(this.directoryHref, location.origin);
    link.searchParams.set('set', row.id);
    const open = (): void => {
      void this.open(row.id, 'edit');
    };
    return {
      id: row.id,
      name: row.name,
      href: link.pathname + link.search,
      activate: open,
      facts: [
        row.enabled
          ? html`<sl-badge class="chip" pill variant="success"
              >Active</sl-badge
            >`
          : html`<sl-badge class="chip" pill variant="neutral"
              >Disabled</sl-badge
            >`,
        scope(row),
        html`${row.assigned}
        ${row.enabled ? html`<a class="assign" href=${assignHref(row.id)}>Assign</a>` : nothing}`,
        html`<span title=${active ? url : nothing}>${row.slug}</span>`,
      ],
      actions: html`<section>
        <sl-button size="small" @click=${open}>Edit selection</sl-button>
        <sl-button size="small" @click=${() => this.open(row.id, 'assign')}
          >Who uses this tool set</sl-button
        >
        <sl-button
          size="small"
          ?disabled=${!row.enabled || !!assignmentBlocker(this.mine ?? null)}
          @click=${() => void this.connectClient(row)}
          >Connect an agent</sl-button
        >
        <sl-button size="small" @click=${() => this.open(row.id, 'review')}
          >${row.enabled ? 'Disable' : 'Enable'}</sl-button
        >
        <sl-button
          class="danger"
          variant="danger"
          outline
          size="small"
          ?disabled=${row.assigned > 0}
          @click=${() => this.deleteSet(row)}
          >Delete</sl-button
        >
        ${
          row.assigned || row.whole
            ? html`<small class="full">
                ${row.assigned ? 'Remove assignments before deleting. ' : ''}
                ${row.whole ? 'Whole servers include future tools.' : ''}
              </small>`
            : nothing
        }
        ${
          active
            ? html`<div class="full" ${ref(this.watchEndpoint)}>
                ${this.endpoint(row.slug, discovery, (enabled) => (this.discoveryFor = enabled ? row : undefined))}
              </div>`
            : html`<small class="full"
                >A valid, enabled tool set is required to connect an
                agent.</small
              >`
        }
      </section>`,
    };
  }

  private option(
    key: SetMember,
    label: string,
    detail: string,
    blocked = false,
    codeExecutor = false
  ): unknown {
    const draft = this.draft;
    const whole =
      !!key.tool_name &&
      (key.mcp_server_id === null
        ? draft.include_builtins
        : draft.members.some(
            (m) => m.mcp_server_id === key.mcp_server_id && !m.tool_name
          ));
    const named = draft.members.some((m) => same(m, key));
    const rule = draft.rules?.find((r) => same(r, key));
    const selected = whole || named;
    const choose = (on: boolean): void => {
      const members = draft.members.filter((m) =>
        key.tool_name ? !same(m, key) : m.mcp_server_id !== key.mcp_server_id
      );
      if (on && !whole) members.push(key);
      const rules = (draft.rules || []).filter((r) =>
        key.tool_name
          ? !same(r, key)
          : on || r.mcp_server_id !== key.mcp_server_id
      );
      if (!on && whole) rules.push({ ...key, decision: 'deny' });
      this.change({ members, rules });
    };
    return html`<div class="choice">
      <label>
        <input
          type="checkbox"
          .checked=${selected && rule?.decision !== 'deny'}
          ?disabled=${blocked && !selected}
          @change=${(e: Event) => choose(checked(e))}
        />
        <span>${label}<small>${detail}</small></span></label
      >
      ${
        key.tool_name && (selected || rule)
          ? html`<select
              aria-label=${'Decision for ' + label}
              @change=${(e: Event) => {
                const decision = value(e) as
                  SetRule['decision'] | NonNullable<SetRule['preset']>;
                const rules = (draft.rules || []).filter((r) => !same(r, key));
                if (decision === 'code_writes' || decision === 'code_no_delete')
                  rules.push({
                    ...key,
                    decision: 'require_approval',
                    preset: decision,
                  });
                else if (decision === 'treat_as_read')
                  rules.push({ ...key, decision: 'allow', preset: decision });
                else if (decision) rules.push({ ...key, decision });
                this.change({ rules });
              }}
            >
              ${[
                ['', 'Inherit account rules'],
                ['allow', 'Allow within set'],
                ['deny', 'Deny'],
                ['require_approval', 'Require approval'],
                ...(rule?.preset === 'treat_as_read'
                  ? [['treat_as_read', 'Treat as read']]
                  : []),
                ...(codeExecutor ||
                (rule?.preset && rule.preset !== 'treat_as_read')
                  ? [
                      ['code_writes', 'Reads run, writes need approval'],
                      ['code_no_delete', 'Deny deletes, approve other writes'],
                    ]
                  : []),
              ].map(
                ([key, text]) =>
                  html`<option
                    value=${key}
                    ?selected=${(rule?.preset ?? rule?.decision ?? '') === key}
                  >
                    ${text}
                  </option>`
              )}
            </select>`
          : nothing
      }
    </div>`;
  }
  private choice(row: ToolRoute | ServerSummary): ConsoleRow {
    const tool = 'source_id' in row;
    const key = {
      mcp_server_id: tool ? row.source_id : row.id,
      tool_name: tool ? row.upstream_name : null,
    };
    this.labels[key.mcp_server_id] = tool ? row.source_name : row.name;
    const detail = tool
      ? [
          row.source_name,
          row.read_hint ? 'Read hint' : 'No read hint',
          row.coverage === 'unknown'
            ? 'Unavailable'
            : !row.is_enabled
              ? 'Disabled'
              : row.coverage === 'with_rules'
                ? 'Account rules apply'
                : 'Account default',
        ].join(' · ')
      : 'Includes all future tools';
    return {
      id: row.id,
      name: row.name,
      href: '',
      facts: [],
      content: this.option(
        key,
        tool ? row.upstream_name : row.name,
        detail,
        row.shared || (tool && (!row.is_enabled || row.coverage === 'unknown')),
        tool && row.code_executor
      ),
    };
  }
  private picker(): unknown {
    return html`<div class="picker">
      <div class="bar">
        <sl-input
          size="small"
          clearable
          aria-label="Find tools"
          placeholder="Search servers and tools"
          .value=${this.pickerSearch}
          @sl-input=${(e: Event) => {
            this.pickerSearch = value(e);
            window.clearTimeout(this.timer);
            this.timer = window.setTimeout(() => this.loadChoices(), 180);
          }}
        ></sl-input>
        ${filter(
          'Individual tools',
          this.source === 'tools' ? '' : this.source,
          [
            ['servers', 'Whole servers'],
            ['builtins', 'Built-ins'],
          ],
          (key) => {
            this.source = key || 'tools';
            this.pickerSearch = '';
            this.loadChoices();
          }
        )}
        <small>${this.draft.members.length} selected</small>
      </div>
      ${
        this.source === 'builtins'
          ? html` <sl-checkbox
                .checked=${this.draft.include_builtins}
                @sl-change=${(e: Event) => this.change({ include_builtins: checked(e), rules: this.draft.rules?.filter((r) => checked(e) || r.mcp_server_id || this.draft.members.some((m) => same(r, m))) })}
                >Include all built-ins, including future additions</sl-checkbox
              >
              <div class="selection">
                ${this.builtin.filter((b) => b.name.toLowerCase().includes(this.pickerSearch.toLowerCase())).map((b) => this.option({ mcp_server_id: null, tool_name: b.name }, b.name, b.read_hint ? 'Read hint' : 'No read hint'))}
              </div>`
          : this.choices?.render(
              'Available tools',
              [],
              (row) => this.choice(row),
              () => {},
              'No matching tools.',
              true
            )
      }
      <small
        >${this.choices?.totals ? this.choices.totals.matched + ' of ' + this.choices.totals.total + ' available. ' : ''}Only
        named tools are included unless you choose a whole server.</small
      >
      ${
        this.draft.members.length
          ? html`<details>
              <summary>Review selected tools</summary>
              <div class="selection">
                ${this.draft.members.map(
                  (m) =>
                    html`<div class="line">
                      <span
                        >${m.tool_name || 'Whole server'}<small
                          >${m.mcp_server_id ? this.labels[m.mcp_server_id] || 'Unavailable server' : 'Built-in'}</small
                        ></span
                      ><sl-button
                        size="small"
                        @click=${() => this.change({ members: this.draft.members.filter((other) => other !== m), rules: this.draft.rules?.filter((r) => (m.tool_name ? !same(m, r) : r.mcp_server_id !== m.mcp_server_id)) })}
                        >Remove</sl-button
                      >
                    </div>`
                )}
              </div>
            </details>`
          : nothing
      }
      ${
        this.draft.rules?.length
          ? html`<details>
              <summary>Rule exceptions (${this.draft.rules.length})</summary>
              <div class="selection">
                ${this.draft.rules.map(
                  (rule) =>
                    html`<div class="line">
                      <span
                        >${rule.tool_name}<small
                          >${rule.mcp_server_id ? this.labels[rule.mcp_server_id] || 'Unavailable server' : 'Built-in'}
                          ·
                          ${rule.preset === 'treat_as_read' ? 'Treated as a read' : rule.preset === 'code_no_delete' ? 'Deny deletes, approve other writes' : rule.preset === 'code_writes' ? 'Reads run, writes need approval' : rule.decision.replace(/_/g, ' ')}</small
                        ></span
                      ><sl-button
                        size="small"
                        @click=${() => this.change({ rules: this.draft.rules?.filter((other) => other !== rule) })}
                        >Remove</sl-button
                      >
                    </div>`
                )}
              </div>
            </details>`
          : nothing
      }
    </div>`;
  }
  private editor(): unknown {
    return html`<sl-input
        label="Name"
        name="name"
        required
        maxlength="100"
        .value=${this.draft.name}
        @sl-input=${(e: Event) => {
          const name = value(e);
          this.change({
            name,
            ...(!this.selected &&
            (!this.draft.slug || this.draft.slug === slug(this.draft.name))
              ? { slug: slug(name) }
              : {}),
          });
        }}
      ></sl-input>
      <sl-input
        label="Endpoint slug"
        required
        maxlength="80"
        name="slug"
        .value=${this.draft.slug}
        @sl-input=${(e: Event) => this.change({ slug: value(e) })}
      ></sl-input>
      ${this.picker()}
      <sl-details summary="More options">
        <sl-textarea
          label="Description"
          maxlength="4000"
          .value=${this.draft.description}
          @sl-input=${(e: Event) => this.change({ description: value(e) })}
        ></sl-textarea>
        <sl-checkbox
          .checked=${this.draft.enabled}
          @sl-change=${(e: Event) => this.change({ enabled: checked(e) })}
          >Enabled</sl-checkbox
        >
      </sl-details>`;
  }
  private scopeFields(): unknown {
    return html`<p>
        Every assigned limit applies. A stricter rule on a member, team, key,
        agent or app still wins.
      </p>
      ${[
        [
          'read',
          'Strict read-only',
          'Only verified reads or tools with a positive read hint can pass.',
        ],
        [
          'approval',
          'Writes need approval',
          'Writes and unknown calls need approval. Verified reads can pass.',
        ],
        [
          'custom',
          'Individual decisions',
          'Keep each tool’s explicit decision and the account rules. Writes may be allowed.',
        ],
      ].map(
        ([id, title, help]) =>
          html` <label class="line"
            ><span><strong>${title}</strong><small>${help}</small></span>
            <input
              type="radio"
              name="mode"
              .value=${id}
              .checked=${this.mode === id}
              @change=${() => {
                this.mode = id as Mode;
                this.change({
                  read_only: id === 'read',
                  approve_changes: id === 'approval',
                });
              }}
          /></label>`
      )}
      ${this.draft.slug ? html`<small>${mcpEndpoint(this.draft.slug, false)}</small>` : nothing}
      ${this.selected && this.draft.slug !== this.selected.slug ? html`<p>The old endpoint will stop working. Update existing clients.</p>` : nothing}
      ${!this.draft.members.length && !this.draft.include_builtins ? html`<p>No tools. Assigned callers will be refused on every endpoint.</p>` : nothing}`;
  }

  private callerAction(row: Assignment): unknown {
    const set = this.selected;
    if (!set) return nothing;
    if (this.stage !== 'assign')
      return html`<sl-button size="small" @click=${() => this.project(row)}
        >Check limits</sl-button
      >`;
    const removing = row.tool_set_id === set.id;
    const label = removing ? 'Remove' : row.tool_set_id ? 'Reassign' : 'Assign';
    if (row.kind !== 'clients' && row.kind !== 'keys') {
      return html`<sl-button
        size="small"
        ?disabled=${!set.enabled && !removing}
        href=${assignHref(set.id, row)}
        >${label}</sl-button
      >`;
    }
    return html`<sl-button
      size="small"
      ?disabled=${!set.enabled && !removing}
      @click=${() => {
        this.go('confirm');
        void this.project(row);
      }}
      >${label}</sl-button
    >`;
  }
  private callerList(): unknown {
    const count = this.callers?.totals;
    return html`<section class="picker">
      <div class="bar">
        <sl-input
          size="small"
          clearable
          placeholder="Find a caller"
          aria-label="Find a caller"
          .value=${this.pickerSearch}
          @sl-input=${(e: Event) => {
            this.pickerSearch = value(e);
            window.clearTimeout(this.timer);
            this.timer = window.setTimeout(() => this.loadCallers(), 180);
          }}
        ></sl-input>
        ${filter(
          'All callers',
          this.kind,
          Object.entries(callerKinds),
          (key) => {
            this.kind = key;
            this.loadCallers();
          }
        )}
        <small role="status"
          >${count ? count.matched + ' of ' + count.total : nothing}</small
        >
      </div>
      ${this.callers?.render(
        'Assignments',
        [],
        (row) => ({
          id: row.id,
          name: row.name,
          href: '',
          facts: [],
          content: html`<div class="choice">
            <span
              >${row.name}<small
                >${callerKinds[row.kind]} ·
                ${row.assigned || 'No assigned set'}</small
              ></span
            >
            ${this.callerAction(row)}
          </div>`,
        }),
        () => {},
        'No matching callers.',
        true
      )}
    </section>`;
  }
  private preview(): unknown {
    if (!this.caller || !this.selected) return nothing;
    const row = this.caller;
    const saving = this.stage === 'confirm';
    const removing = saving && row.tool_set_id === this.selected.id;
    const who = subject(row);
    const limits = this.projection;
    const custom =
      'collapsed' in
      (customElements.get('effective-access-preview')?.prototype || {});
    const proposed =
      this.stage === 'review'
        ? { ...this.draft, rules: this.proposal?.rules }
        : null;
    return html`<p><strong>${row.name}</strong> · ${callerKinds[row.kind]}</p>
      ${
        limits
          ? html`<p>
                ${
                  limits.selected === null
                    ? 'No assigned set. Account rules still apply.'
                    : limits.selected +
                      (limits.selected === 1 ? ' tool passes' : ' tools pass') +
                      ' the combined selections. ' +
                      limits.held +
                      (limits.held === 1 ? ' requires' : ' require') +
                      ' approval.'
                }
              </p>
              ${limits.blocked ? html`<small>${limits.blocked.server} · ${limits.blocked.name} is refused by ${limits.blocked.limit} (${limits.blocked.reason}).</small>` : nothing}`
          : this.message
            ? html`<sl-button size="small" @click=${() => this.project(row)}
                >Check again</sl-button
              >`
            : html`<sl-skeleton effect="none"></sl-skeleton>`
      }
      ${row.limits.map((l) => html`<small>${l.source === 'team' ? 'Team' : 'Member'} ${l.label} also limits calls to ${l.name}.</small>`)}
      ${
        removing
          ? html`<p>
              Removing this assignment leaves no direct set. Calls may gain
              access. Other limits still apply. An empty set would refuse every
              tool.
            </p>`
          : !who
            ? html`<p>
                Cannot tell yet. Account rules and each caller’s inherited
                limits still apply. Test an individual member or signed-in app
                to check a call.
              </p>`
            : !limits
              ? nothing
              : keyed(
                  row.id + this.stage + this.projectionId,
                  html`<what-this-allows
                      .subject=${who}
                      .subjectName=${row.name}
                      .toolSetId=${this.selected.id}
                      .proposed=${proposed}
                      .assign=${saving}
                      .allowCustom=${!custom}
                      @what-this-allows-state=${(e: CustomEvent<AllowsState>) => (this.fresh = e.detail.fresh)}
                    ></what-this-allows>
                    ${
                      custom
                        ? html`<effective-access-preview
                            collapsed
                            .subject=${who}
                            .subjectName=${row.name}
                            .toolSetId=${this.selected.id}
                            .proposed=${proposed}
                            .assign=${saving}
                          ></effective-access-preview>`
                        : nothing
                    }`
                )
      }
      ${saving && row.tool_set_id && !removing ? html`<p>This replaces ${row.assigned} for this caller.</p>` : nothing}`;
  }
  private reviewFields(): unknown {
    const check = this.proposal;
    if (!check) return nothing;
    return html`<p>
        ${this.draft.name}
        ${this.draft.enabled ? 'limits' : 'refuses calls for'} ${check.assigned}
        direct assignments. Other limits still apply.
      </p>
      <h2>What this allows</h2>
      ${check.rules.some((r) => r.preset) || this.draft.approve_changes ? html`<p>Code inspection can verify reads. Unverified calls require approval. Stricter limits still apply.</p>` : nothing}
      <p>
        ${check.selected} ${check.selected === 1 ? 'tool passes' : 'tools pass'}
        this selection. ${check.held}
        ${check.held === 1 ? 'requires' : 'require'}
        approval${check.workflow ? ' through ' + check.workflow : ''}. Account
        rules and provider access can still refuse calls.
      </p>
      ${check.future || this.draft.include_builtins ? html`<sl-checkbox .checked=${this.confirmFuture} @sl-change=${(e: Event) => (this.confirmFuture = checked(e))}>Include future tools from whole servers or all built-ins under the same limits.</sl-checkbox>` : nothing}
      ${
        check.assigned
          ? html`<p>Check an affected caller before saving.</p>
              ${this.callerList()} ${this.preview()}`
          : html`<small
              >No assignments yet. Check an individual caller before giving
              access.</small
            >`
      }`;
  }
  private next(): void {
    if (this.stage === 'edit') {
      if (
        !this.draft.name.trim() ||
        !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(this.draft.slug)
      ) {
        this.message =
          'Enter a name and a slug with lowercase letters, digits and single hyphens.';
        return;
      }
      this.go('scope');
    } else if (this.stage === 'scope') void this.review();
    else if (this.stage === 'review') void this.save();
    else if (this.stage === 'confirm') void this.assign();
    else this.close();
  }
  private dialog(): unknown {
    const step = this.stage;
    if (!step) return nothing;
    const title =
      step === 'assign' || step === 'confirm'
        ? 'Give access'
        : step === 'saved'
          ? 'Saved'
          : this.selected
            ? 'Edit tool set'
            : 'Create tool set';
    const remove =
      this.caller?.tool_set_id === this.selected?.id && !!this.caller;
    const check = this.proposal;
    const needsPreview = !!(
      this.caller &&
      subject(this.caller) &&
      (step === 'review' || (step === 'confirm' && !remove))
    );
    const disabled =
      this.busy ||
      this.loadFailure ||
      (needsPreview && !this.fresh) ||
      (step !== 'saved' && !!this.caller && !this.projection) ||
      (step === 'review' &&
        (!check ||
          (!!check.assigned && !this.caller) ||
          ((check.future || this.draft.include_builtins) &&
            !this.confirmFuture)));
    const actions = {
      edit: 'Choose scope',
      scope: 'Review',
      review: this.selected ? 'Save changes' : 'Create tool set',
      assign: '',
      confirm: remove ? 'Remove assignment' : 'Give access',
      saved: 'Done',
    };
    return html`<sl-dialog
      open
      label=${title}
      @sl-request-close=${(e: Event) => {
        if (e.target === e.currentTarget) {
          e.preventDefault();
          this.close();
        }
      }}
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        void focusTitle(this);
      }}
    >
      <div class="fields" ?inert=${this.busy}>
        ${
          this.loadFailure
            ? nothing
            : this.busy && !this.selected && !this.draft.name
              ? html`<sl-skeleton effect="none"></sl-skeleton>`
              : step === 'edit'
                ? this.editor()
                : step === 'scope'
                  ? this.scopeFields()
                  : step === 'review'
                    ? this.reviewFields()
                    : step === 'assign'
                      ? html`<p>
                            Choose who will be limited by
                            ${this.selected?.name}. All their other limits still
                            apply.
                          </p>
                          ${this.selected?.enabled ? html`<a href=${assignHref(this.selected.id)}>Assign</a>` : nothing}
                          ${this.callerList()}`
                      : step === 'confirm'
                        ? html`<p>
                              ${remove ? 'Remove' : 'Assign'}
                              ${this.selected?.name} ${remove ? 'from' : 'to'}
                              this caller on every endpoint.
                            </p>
                            ${this.preview()}`
                        : this.savedEndpoint()
        }
      </div>
      ${this.message ? html`<p role="alert">${this.message}</p>` : nothing}
      <footer slot="footer">
        ${
          step !== 'saved'
            ? html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => {
                  if (
                    this.loadFailure ||
                    step === 'edit' ||
                    step === 'assign'
                  ) {
                    this.close();
                    return;
                  }
                  this.caller = undefined;
                  this.proposal = undefined;
                  this.confirmFuture = false;
                  if (step === 'confirm') this.go('assign');
                  else if (step === 'review') this.go('scope');
                  else {
                    this.go('edit');
                    this.loadChoices();
                  }
                }}
                >${step === 'edit' || step === 'assign' ? 'Cancel' : 'Back'}</sl-button
              >`
            : nothing
        }
        ${actions[step] ? html`<sl-button size="small" variant="primary" ?disabled=${disabled} ?loading=${this.busy} @click=${this.next}>${actions[step]}</sl-button>` : nothing}
      </footer></sl-dialog
    >`;
  }
  private assignments(): unknown {
    if (this.session.cache.disposed || !this.mine?.assignments?.length)
      return nothing;
    return html`<section aria-label="Your tool sets">
      <strong>Your tool sets</strong>
      ${this.mine.assignments.map((set) => html`<div>${set.name} · ${set.source === 'team' ? 'Team ' + set.label : 'Direct assignment'}${set.enabled ? '' : ' · Disabled'}</div>`)}
      <p>
        Every assigned set applies. Account rules and upstream permissions still
        apply.
      </p>
      <a href="/console/tools?editor=advanced">What you can call</a>
    </section>`;
  }
  render(): unknown {
    if (this.session.cache.disposed) return nothing;
    const count = this.list?.totals;
    if (
      count?.can_manage === false ||
      this.mine?.can_manage === false ||
      !hasPermission(this.session.permissions, 'view_tools')
    )
      return html`<div class="page">
        <div class="page-top">
          <header class="page-head">
            <h1 tabindex="-1">Tool sets</h1>
            <div class="page-state">
              Limit tools by purpose. Every assigned limit applies.
            </div>
          </header>
          ${tabs('Tool sets', undefined, this.directoryHref)}
        </div>
        ${hasPermission(this.session.permissions, 'view_tools') ? continueSetup(this.params) : nothing}
        ${this.assignments()}
        <p role="alert">
          You cannot manage tool sets here. An account admin can review your
          access. <a href="/console/tools">Return to Tools</a>
        </p>
      </div>`;
    return html`<div class="page">
      <div class="page-top">
        <header class="page-head">
          <div>
            <h1 tabindex="-1">Tool sets</h1>
            <div class="page-state">
              Limit tools by purpose. Every assigned limit applies.
            </div>
          </div>
          <div class="page-actions set-actions">
            ${
              this.list?.pager.ready && count && this.mine?.can_manage
                ? html`<sl-button
                      data-give
                      size="small"
                      href="/console/tools?setup=access"
                      @click=${(event: MouseEvent) => {
                        if (
                          event.button ||
                          event.metaKey ||
                          event.ctrlKey ||
                          event.shiftKey ||
                          event.altKey
                        )
                          return;
                        history.replaceState(
                          { ...history.state, returnToGiveAccess: true },
                          '',
                          location.href
                        );
                      }}
                      >Give access</sl-button
                    >
                    <sl-button
                      data-create
                      variant="primary"
                      size="small"
                      @click=${() => this.open('', 'edit')}
                      >Create tool set</sl-button
                    >`
                : pendingSetActions
            }
          </div>
        </header>
        ${tabs('Tool sets', undefined, this.directoryHref)}
      </div>
      ${continueSetup(this.params)} ${this.assignments()}
      ${
        this.accessFailed
          ? html`<p role="alert">
              Could not check your tool access.
              <sl-button size="small" @click=${this.readAccess}
                >Retry</sl-button
              >
              ${this.granting ? html`<sl-button size="small" @click=${this.closeGrant}>Cancel</sl-button>` : nothing}
            </p>`
          : nothing
      }
      ${
        this.granting && !this.accessFailed
          ? this.mine?.can_manage
            ? keyed(
                this.address,
                html`<grant-access-wizard
                  .session=${this.session}
                  .initialSetId=${this.initialSetId}
                  @grant-access-closed=${this.closeGrant}
                ></grant-access-wizard>`
              )
            : html`<p role="status">Checking who can give access…</p>`
          : nothing
      }
      ${!this.stage && this.message ? html`<div role="status">${this.message}</div>` : nothing}
      ${
        count?.total === 0
          ? html`<div class="empty">
              Create a tool set to limit a connection.
            </div>`
          : html` <div class="bar page-bar">
                <sl-input
                  size="small"
                  clearable
                  placeholder="Search tool sets"
                  aria-label="Search tool sets"
                  .value=${this.search}
                  @sl-input=${(e: Event) => {
                    const text = value(e);
                    window.clearTimeout(this.timer);
                    this.timer = window.setTimeout(
                      () => this.changeFilter('q', text),
                      180
                    );
                  }}
                ></sl-input>
                ${filter(
                  'All states',
                  this.stateFilter,
                  [
                    ['active', 'Active'],
                    ['disabled', 'Disabled'],
                  ],
                  (key) => this.changeFilter('state', key)
                )}
                ${pinControl('sets', { state: this.stateFilter, sort: this.sort })}
                <span class="count" role="status"
                  >${count ? count.matched + ' of ' + count.total + ' tool sets' : html`<sl-skeleton data-skeleton-count effect="none"></sl-skeleton>`}</span
                >
              </div>
              ${this.list?.render(
                'Tool sets',
                directoryColumns.sets,
                (r) => this.row(r),
                (v) => this.changeFilter('sort', v),
                html`No matches.
                  <a href=${this.directoryHref}>Clear filters</a>`
              )}`
      }
      ${this.dialog()}
      ${
        this.clientSet && this.mine && !assignmentBlocker(this.mine)
          ? html`<mcp-setup-dialog
              open
              .clientSession=${this.session}
              .clientAccess=${this.mine}
              .servers=${this.clientServers}
              @member-connections-changed=${() => {
                invalidateTools(this.session.cache);
                if (this.clientSet) void this.connectClient(this.clientSet);
              }}
              .setSlug=${this.clientSet.slug}
              .setId=${this.clientSet.id}
              .setName=${this.clientSet.name}
              .assignedSets=${this.mine.assignments.map((set) => set.name)}
              @close=${() => (this.clientSet = undefined)}
            ></mcp-setup-dialog>`
          : nothing
      }
    </div>`;
  }
}
