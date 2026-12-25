import { disclose } from '../../console-motion';
import { formatCount, formatCountExact } from '../../utils/count-format';
import { pinControl } from '../../components/pin-view';
import { sameBinding } from './connection-binding';
import { connectionsRoute } from './agent-routes';
import '../../components/effective-access-preview';
import '../../components/view-header';
import { html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import {
  Directory,
  selections,
  invalidateTools,
  request,
  focusTitle,
} from '../../components/tool-directory';
import { confirmDialog } from '../../components/confirm-dialog';
import type { ConsoleRow } from '../../components/console-windowed-list';
import type { AllowsState } from '../../components/what-this-allows';
import '../../components/what-this-allows';
import '../../components/upstream-connections';
import { focusFormTitle } from '../../services/console-form';
import {
  AgentCollection,
  connectionsPath,
  statusChip,
  when,
} from './agent-collection';
import './connect-agent';
import { backToPlan } from '../../utils/plan-return';

export interface Connection {
  id: string;
  kind: 'app' | 'key' | 'ci';
  name: string;
  state: string;
  subject: string;
  user_id: string;
  client_id: string;
  own: boolean;
  direct?: string;
  tool_set_id: string | null;
  agent_id?: string;
  first_use?: string;
  last_use?: string;
  tool_calls?: number;
  inherited: { name: string; label: string; source: string }[];
}
interface SetChoice {
  id: string;
  name: string;
}
interface Projection {
  review: string;
  selected: number | null;
  held: number;
  limits: string[];
  revision: string;
}
const label = { app: 'Signed-in app', key: 'API key', ci: 'CI identity' };
const client = (r: Connection) => ({
  kind: 'client' as const,
  id: r.user_id + ':' + r.client_id,
});

@customElement('connections-view')
export class ConnectionsView extends AgentCollection<Connection> {
  protected path = connectionsPath;
  protected defaults = {
    query: '',
    sort: '-seen',
    kind: '',
    state: 'active',
    seen: '',
    identify: '',
    agent: '',
  };
  @state() private connecting = false;
  @state() private busy = false;
  @state() private editing?: Connection;
  @state() private choices?: Directory<SetChoice>;
  @state() private target = '';
  @state() private projection?: Projection;
  @state() private fresh = false;
  @state() private issue = '';
  @state() private providers = false;
  @state() private providerFor?: Connection;
  private generation = 0;
  private get manager(): boolean {
    return (
      this.directory?.confirmedCount?.can_manage === true &&
      !this.directory.pager.pageFailed
    );
  }
  private get ci(): boolean {
    return (this.directory?.totals as { ci?: boolean })?.ci === true;
  }
  private providerChanged = (): void => {
    invalidateTools(this.session.cache);
    this.providerFor = undefined;
    this.refresh();
  };
  protected resetDraft(): void {
    this.generation++;
    this.connecting = this.providers = this.busy = this.fresh = false;
    this.choices?.pager.disconnect();
    this.editing = this.choices = this.projection = undefined;
    this.issue = '';
    this.providerFor = undefined;
  }
  protected willUpdate(changes: Map<PropertyKey, unknown>): void {
    super.willUpdate(changes);
    if (
      this.providerFor &&
      (!this.directory?.pager.rows.includes(this.providerFor) ||
        this.directory.pager.pageFailed ||
        this.directory.pager.loading ||
        (this.providerFor.kind === 'key' && !this.manager))
    )
      this.providerFor = undefined;
    if (this.live && changes.has('address')) {
      this.providerFor = undefined;
      const params = new URL(this.address || location.href, location.href)
        .searchParams;
      if (params.get('dialog') === 'connect') void this.openForm();
      else this.connecting = false;
    }
  }
  public async openForm(signal?: AbortSignal): Promise<void> {
    if (!this.live || signal?.aborted) return;
    this.editing = undefined;
    this.connecting = true;
    signal?.addEventListener(
      'abort',
      () => {
        this.connecting = false;
      },
      { once: true }
    );
    await focusFormTitle(
      this,
      signal || new AbortController().signal,
      'connect-agent'
    );
  }
  private close = (): void => {
    this.generation++;
    this.connecting = false;
    this.choices?.pager.disconnect();
    this.editing = this.projection = this.choices = undefined;
    const url = new URL(location.href);
    if (url.searchParams.get('dialog') === 'connect') {
      if (backToPlan()) return;
      url.searchParams.delete('dialog');
      history.replaceState(history.state, '', url);
    }
    this.renderRoot.querySelector<HTMLElement>('[data-primary]')?.focus();
  };
  private async revoke(row: Connection): Promise<void> {
    if (
      this.busy ||
      !(await confirmDialog({
        title: 'Revoke connection',
        message: `${row.name} will lose access for ${row.subject}.`,
        detail:
          'This person will need to sign in again. Other sign-ins stay connected.',
        confirmLabel: 'Revoke connection',
        variant: 'danger',
      })) ||
      !this.live
    )
      return;
    this.busy = true;
    this.notice = '';
    try {
      await request(
        '/connected-mcp-clients/' +
          row.user_id +
          '/' +
          encodeURIComponent(row.client_id),
        { method: 'DELETE' }
      );
      this.notice = 'Connection revoked.';
    } catch {
      this.notice =
        'Could not confirm revocation. Check the refreshed connection before retrying.';
    } finally {
      this.busy = false;
      this.refresh();
    }
  }
  private edit(row: Connection): void {
    this.generation++;
    this.editing = row;
    this.target = row.tool_set_id || '';
    this.issue = '';
    this.projection = undefined;
    this.choices?.pager.disconnect();
    this.choices = new Directory<SetChoice>(this, this.session, selections, {
      sort: 'name',
    });
    void focusTitle(this);
  }
  private async preview(target: string): Promise<void> {
    const row = this.editing!;
    const ticket = ++this.generation;
    this.target = target;
    this.projection = undefined;
    this.issue = '';
    this.fresh = false;
    if (target === (row.tool_set_id || '')) return;
    try {
      const [projection, selection] = await Promise.all([
        request<Projection>('/tool-sets/projection', {
          method: 'POST',
          body: JSON.stringify({
            kind: row.kind === 'app' ? 'clients' : 'keys',
            subject_id: row.client_id || row.id.slice(4),
            user_id: row.kind === 'app' ? row.user_id : null,
            previous: row.tool_set_id,
            target: target || null,
          }),
        }),
        request<{ revision: string }>(
          '/tool-sets/selection/' + (target || row.tool_set_id)
        ),
      ]);
      if (ticket === this.generation)
        this.projection = { ...projection, revision: selection.revision };
    } catch {
      if (ticket === this.generation)
        this.issue =
          'Could not verify this change. Check the connection and try again.';
    }
  }
  private async bind(): Promise<void> {
    const row = this.editing,
      preview = this.projection;
    if (
      !this.live ||
      !row ||
      !preview ||
      this.busy ||
      !this.manager ||
      (this.needsSamples && !this.fresh)
    )
      return;
    this.busy = true;
    try {
      const path =
        row.kind === 'app'
          ? '/clients/' + row.user_id + '/' + encodeURIComponent(row.client_id)
          : '/keys/' + row.id.slice(4);
      await request('/tool-sets' + path, {
        method: 'PUT',
        body: JSON.stringify({
          tool_set_id: this.target || null,
          previous: row.tool_set_id,
          review: preview.review,
          revision: preview.revision,
        }),
      });
      invalidateTools(this.session.cache);
      this.close();
      this.refresh();
    } catch {
      this.projection = undefined;
      this.issue =
        'Access may have changed. Close and review the current limits again.';
      this.refresh();
    } finally {
      this.busy = false;
    }
  }
  private get needsSamples(): boolean {
    return (
      !!this.target &&
      !!this.editing &&
      (this.editing.kind === 'app' ||
        this.editing.own ||
        !!this.editing.agent_id)
    );
  }
  private editor(row: Connection): unknown {
    const p = this.projection;
    return html`<sl-dialog
      label="Review tool access"
      open
      @sl-request-close=${this.close}
    >
      <div class="fields">
        <strong>${row.name} · ${row.subject}</strong>
        <sl-select
          label="Direct tool set"
          .value=${this.target}
          ?disabled=${!this.choices?.pager.ready || this.busy}
          @sl-change=${(e: Event) => this.preview((e.target as HTMLSelectElement).value)}
        >
          <sl-option value="">No direct assignment</sl-option>
          ${row.tool_set_id && !this.choices?.pager.rows.some((s) => s.id === row.tool_set_id) ? html`<sl-option value=${row.tool_set_id}>${row.direct || 'Current assignment'}</sl-option>` : nothing}
          ${this.choices?.pager.rows.map((s) => html`<sl-option value=${s.id}>${s.name}</sl-option>`)}
        </sl-select>
        ${this.choices?.pager.hasMore ? html`<sl-button size="small" @click=${() => this.choices?.pager.loadMore()}>More tool sets</sl-button>` : nothing}
        ${this.choices?.pager.pageFailed ? html`<p role="alert">Could not load tool sets. <sl-button size="small" @click=${() => this.choices?.pager.retry()}>Retry</sl-button></p>` : nothing}
        ${this.issue ? html`<p role="alert">${this.issue}</p>` : nothing}
        ${
          p
            ? html`<p>
                  ${this.target ? 'The selected limit will apply to this connection.' : 'Removing this limit may allow more tools.'}
                  ${p.selected ?? 'Unknown'} selected · ${p.held} held.
                  ${p.limits.join(' · ')}
                </p>
                ${this.needsSamples ? keyed(this.target, html`<what-this-allows .subject=${row.kind === 'app' ? client(row) : { kind: row.agent_id ? 'agent' : 'member', id: row.agent_id || row.user_id }} .keyBinding=${row.kind === 'key'} .subjectName=${row.name} .toolSetId=${this.target} .assign=${true} @what-this-allows-state=${(e: CustomEvent<AllowsState>) => (this.fresh = e.detail.fresh)}></what-this-allows>`) : html`<small>Cannot tell yet which calls will pass. Other limits and provider sign-ins still apply.</small>`}`
            : nothing
        }
      </div>
      <sl-button slot="footer" size="small" @click=${this.close}
        >Cancel</sl-button
      >
      <sl-button
        slot="footer"
        size="small"
        variant="primary"
        ?disabled=${this.busy || !p || (this.needsSamples && !this.fresh)}
        @click=${this.bind}
        >Save access</sl-button
      >
    </sl-dialog>`;
  }
  private get assignmentTarget(): string {
    return this.filters.identify?.startsWith('key:')
      ? new URL(this.address || location.href, location.href).searchParams.get(
          'assign'
        ) || ''
      : '';
  }
  private assignments(row: Connection, server = ''): unknown {
    if (
      !this.manager ||
      row.state !== 'active' ||
      row.kind !== 'key' ||
      !row.id.startsWith('key:') ||
      !row.id.slice(4)
    )
      return nothing;
    return keyed(
      row,
      html`<upstream-connections
        ?embedded=${!server}
        .kind=${row.agent_id ? 'agent' : 'key'}
        .principalId=${row.agent_id || row.id.slice(4)}
        .sourceKey=${row.id}
        .ownerId=${row.user_id}
        .focusServer=${server}
        .checkBinding=${(signal: AbortSignal) => sameBinding(row, signal)}
        @assignment-changed=${this.providerChanged}
      ></upstream-connections>`
    );
  }

  private recoverAssignment(): unknown {
    if (!this.assignmentTarget || !this.directory) return nothing;
    const pager = this.directory.pager;
    if (pager.loading || (!pager.countConfirmed && !pager.countFailed))
      return html`<sl-skeleton effect="none"></sl-skeleton>`;
    const row = pager.rows.find(
      (r) =>
        r.id === this.filters.identify &&
        r.kind === 'key' &&
        r.state === 'active'
    );
    if (!row || !this.manager)
      return html`<p role="status">
        Provider assignment unavailable. Ask an account admin to check the key
        and service.
      </p>`;
    return html`<div>
      <strong>${row.name} · ${row.subject}</strong
      >${this.assignments(row, this.assignmentTarget)}
    </div>`;
  }

  private row = (r: Connection): ConsoleRow => {
    const access = [r.direct, ...r.inherited.map((s) => s.name)].filter(
      Boolean
    );
    const agent = r.agent_id ? '/console/agents/' + r.agent_id : '';
    const ci = '/console/agents/connections/ci?identify=' + r.id.slice(3);
    const href =
      r.kind === 'ci'
        ? ci
        : '/console/agents/connections?identify=' + encodeURIComponent(r.id);
    return {
      id: r.id,
      name: r.name,
      href,
      facts: [
        statusChip(
          r.state,
          r.kind === 'app' && r.state === 'active' ? 'Signed in' : undefined
        ),
        r.subject,
        label[r.kind],
        access.join(', ') || '—',
        when(r.last_use),
      ],
      actions: html`<section>
        <span class="full"
          ><strong>${r.name}</strong> · ${label[r.kind]} · ${r.subject} · Last
          used ${when(r.last_use)}</span
        >
        ${
          r.kind === 'ci'
            ? html`<a href=${ci}>Review CI binding</a>`
            : html` <span class="full"
                  >Direct limit · ${r.direct || 'None'}
                  ${r.inherited.map((s) => html` · Inherits ${s.name} from ${s.source} ${s.label}`)}</span
                >
                ${r.kind === 'app' ? html`<span class="full">First use ${when(r.first_use)} · ${r.tool_calls} tool calls</span>` : nothing}
                ${agent ? html`<a href=${agent}>Open agent</a>` : nothing}
                ${r.kind === 'key' && r.own ? html`<a href=${'/console/settings/integrations/api-keys/' + r.id.slice(4)}>Manage keys</a>` : nothing}
                ${r.kind === 'app' && this.can('view_users') ? html`<a href=${'/console/people/' + r.user_id}>Open person</a>` : nothing}
                ${
                  this.manager
                    ? html`${r.state === 'active' || r.tool_set_id ? html`<sl-button size="small" @click=${() => this.edit(r)}>Change tool set</sl-button>` : nothing}
                      ${r.kind === 'app' ? html`<effective-access-preview collapsed .subject=${client(r)} .subjectName=${r.name}></effective-access-preview>` : nothing}`
                    : nothing
                }
                ${
                  r.state === 'active' &&
                  !this.directory?.pager.loading &&
                  !this.directory?.pager.pageFailed &&
                  ((r.kind === 'app' && r.own) ||
                    (r.kind === 'key' &&
                      this.manager &&
                      !this.assignmentTarget))
                    ? html`<details
                        class="full"
                        .open=${this.providerFor === r}
                        @toggle=${(e: Event) => {
                          if ((e.target as HTMLDetailsElement).open) {
                            this.providerFor = r;
                            this.providers = false;
                          } else if (this.providerFor === r)
                            this.providerFor = undefined;
                        }}
                      >
                        <summary
                          style="min-height:var(--target);line-height:var(--target)"
                        >
                          ${r.kind === 'app' ? 'My provider sign-ins' : r.agent_id ? 'Agent provider assignments' : 'Key provider assignments'}
                        </summary>
                        ${this.providerFor === r ? (r.kind === 'app' ? html`<upstream-connections @member-connections-changed=${this.providerChanged}></upstream-connections>` : this.assignments(r)) : nothing}
                      </details>`
                    : r.kind === 'key' &&
                        r.own &&
                        r.state === 'active' &&
                        !this.manager &&
                        !this.assignmentTarget
                      ? html`<small
                          >Ask an account admin to check provider
                          assignments.</small
                        >`
                      : nothing
                }
                ${r.kind === 'app' && r.state === 'active' ? html`<sl-button size="small" class="danger" variant="danger" outline ?disabled=${this.busy} @click=${() => this.revoke(r)}>Revoke connection</sl-button>` : nothing}`
        }
      </section>`,
    };
  };
  private get states(): Record<string, number> | undefined {
    return (this.directory?.totals as { states?: Record<string, number> })
      ?.states;
  }
  private stateCount(): unknown {
    const states = this.states;
    if (!states || !Object.keys(states).length)
      return this.count('connections', 'connection');
    const order = [
      'active',
      'expired',
      'inactive',
      'paused',
      'no_key',
      'retired',
      'revoked',
    ];
    const counts = this.directory!.totals!;
    const summary = (format: typeof formatCount): string => {
      const prefix = this.filtered
        ? `${format(counts.matched)} of ${format(counts.total)} connections · `
        : '';
      return (
        prefix +
        order
          .filter((state) => states[state] || state === 'active')
          .map(
            (state) =>
              format(states[state] ?? 0) + ' ' + state.replace('_', ' ')
          )
          .join(' · ')
      );
    };
    return html`${this.filtered ? html`<sl-button size="small" variant="text" @click=${this.clear}>Clear filters</sl-button>` : nothing}
      <span
        class="count"
        data-skeleton-count
        role="status"
        title=${summary(formatCountExact)}
      >
        ${summary(formatCount)}
      </span>`;
  }
  private noConnections(): unknown {
    if (
      this.filters.state === 'active' &&
      this.states &&
      Object.keys(this.states).length
    )
      return html`No active connections.
        <sl-button size="small" @click=${() => this.change('state', 'all')}
          >Show all states</sl-button
        >`;
    if (!this.directory?.totals && !this.filtered)
      return this.directory?.pager.countFailed
        ? nothing
        : html`<sl-skeleton effect="none"></sl-skeleton>`;
    return this.empty(
      html`Connect an app to use tools through Preloop.
        <a href="/console/tools?setup=mcp">Set up a connection</a>`
    );
  }
  render(): unknown {
    if (!this.live || !this.directory) return this.unavailable;
    const d = this.directory;
    return html`<div class="page inventory">
      <view-header
        directory
        headerText="Connections"
        description=${connectionsRoute.state}
        width="extra-wide"
      >
        <div slot="main-column" class="actions">
          <slot name="more"></slot>
          <sl-button
            size="small"
            data-primary
            variant="primary"
            @click=${() => this.openForm()}
            >Connect an agent</sl-button
          >
        </div>
      </view-header>
      <div class="secondary">
        <sl-button
          size="small"
          @click=${() => {
            this.providerFor = undefined;
            this.providers = !this.providers;
          }}
          aria-expanded=${String(this.providers)}
          >My provider sign-ins</sl-button
        >
        ${this.manager ? html`<small>Check access before a call. Nothing runs or is saved.</small><effective-access-preview collapsed></effective-access-preview>` : nothing}
      </div>
      ${disclose(this.providers, () => html`<upstream-connections @member-connections-changed=${this.providerChanged}></upstream-connections>`)}
      ${this.recoverAssignment()}
      <div class="bar page-bar">
        ${this.search(connectionsRoute.filters[0])}
        ${this.filterButton([this.filters.kind, this.filters.seen, this.filters.state !== 'active'].filter(Boolean).length, true)}
        <div class="quick" ?data-open=${this.filtersOpen}>
          ${this.pick(
            'kind',
            'All types',
            Object.entries(label)
              .filter(([k]) => k !== 'ci' || this.ci)
              .map(([v, t]) => [v, t])
          )}
          <sl-select
            aria-label="Connection state"
            size="small"
            .value=${this.filters.state}
            @sl-change=${(e: Event) => this.change('state', (e.target as HTMLSelectElement).value)}
          >
            ${[
              ['active', 'Active'],
              ['all', 'All states'],
              ['revoked', 'Revoked'],
              ['expired', 'Expired'],
              ['inactive', 'Inactive'],
              ...(this.ci
                ? [
                    ['paused', 'Paused'],
                    ['retired', 'Retired'],
                    ['no_key', 'No key'],
                  ]
                : []),
            ].map(
              ([value, label]) =>
                html`<sl-option value=${value}>${label}</sl-option>`
            )}
          </sl-select>
          ${this.seen('Last used')}${this.phoneSort(connectionsRoute.columns)}
        </div>
        ${this.stateCount()}
        ${pinControl('connections', { ...this.filters, query: undefined })}
      </div>
      ${this.notice ? html`<p role="status">${this.notice}</p>` : nothing}
      ${d.render(
        'Connections',
        connectionsRoute.columns,
        (r) => this.row(r),
        this.sort,
        this.noConnections()
      )}
      ${this.connecting ? html`<connect-agent .session=${this.session} @setup-close=${this.close} @verified=${() => this.refresh()}></connect-agent>` : nothing}
      ${this.editing && this.manager ? this.editor(this.editing) : nothing}
    </div>`;
  }
}
