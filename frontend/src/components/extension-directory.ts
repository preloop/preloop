import { disclose } from '../console-motion';
import { pinControl } from './pin-view';
import { html, css, nothing } from 'lit';
import { customElement, state, property } from 'lit/decorators.js';
import {
  AgentCollection,
  deviceGaps,
  type DeviceGaps,
  when,
  summaryPath,
  statusChip,
} from '../views/authed/agent-collection';
import { request, DirectoryError } from './tool-directory';
import {
  CAPABILITY_FILTER_LABELS,
  DECISION_WORDS,
  EXTENSION_KIND_LABELS,
  SOURCE_LABELS,
  decisionWord,
} from './extension-decision';
import {
  inventory,
  path,
  keyOf,
  label,
  route,
  readScope,
  invalidate,
  type Selection,
  type Key,
} from './extension-evidence';
import type { ConsoleRow } from './console-windowed-list';
import { downloadText } from '../utils/records-format';
import { forgetKept, readKept } from '../console-session';
import { plural } from '../views/authed/grouped-list';
import { agentKindLabel } from '../utils/agent-kinds';
import {
  fetchExtensionPolicyText,
  getExtensionInventorySettings,
  type ExtensionAggregate,
} from '../extension-inventory-api';
import {
  getExtensionContentSettings,
  updateExtensionContentSettings,
  type ExtensionContentSettings,
} from '../extension-content-api';

import { extensionsRoute } from '../views/authed/agent-routes';
import { pressConsoleLink } from '../console-transition';
import './view-header';
import './extension-enforcement';
import './extension-bulk-review';
import './inventory-risk-check';
import './extension-collection-settings';

interface Row extends ExtensionAggregate {
  snapshot?: string;
  id: string;
  name: string;
  revision: number;
  legacy: boolean;
  decidable: boolean;
  sources: string[];
  scopes: string[];
  installations: number;
  direct?: string;
  attribution: string;
  sessions?: number;
  last_load?: string;
  size?: number;
  decided_at?: string;
}
interface Counts {
  snapshot?: string;
  matched: number;
  total: number;
  installations: number;
  reported_only: number;
}
type Panel =
  'enforcement' | 'settings' | 'coverage' | 'history' | 'export' | '';
const filters = {
  query: '',
  sort: 'name',
  view: 'definitions',
  state: '',
  group: '',
  agent_kind: '',
  extension_kind: '',
  extension_id: '',
  source_kind: '',
  capability: '',
  scope: '',
  person_id: '',
  fingerprint: '',
  agent_id: '',
  attribution: '',
};
const columns = extensionsRoute.columns;
const states: [string, string][] = [
  ['waiting', 'Needs review'],
  ['waiting_on_devices', 'Needs review, on devices'],
  ['waiting_reported', 'Needs review, only in reports'],
  ...Object.entries(DECISION_WORDS),
  ['legacy', 'Legacy approval'],
  ['reported', 'Reported only'],
];
function summary(r: Row): string {
  if (!r.decidable) return 'Withheld';
  if (r.legacy) return 'Legacy approval';
  return decisionWord(r.effective_state || r.approval_state);
}

export function reportingHint(
  rows: readonly { versions?: string[]; loaded?: unknown; direct?: string }[]
): string {
  const hints = [];
  if (rows.some((row) => !row.versions?.length))
    hints.push(
      'Versions appear when a device reports an installed extension’s version.'
    );
  if (rows.some((row) => !row.direct && row.loaded == null))
    hints.push(
      'Loaded needs direct evidence or Claude Code extension load telemetry. Unknown does not mean unused.'
    );
  return hints.join(' ');
}

@customElement('extension-directory')
export class ExtensionDirectory extends AgentCollection<Row> {
  protected path = path;
  protected defaults: Record<string, string> = { ...filters };
  @property({ attribute: false }) features: Record<string, unknown> = {};
  @state() private extra = false;
  @state() private selecting = false;
  @state() private freezing = false;
  @state() private pending = new Set<string>();
  @state() private selected = new Map<string, Selection>();
  @state() private selection?: Selection[];
  private together = false;
  @state() private panel: Panel = '';
  @state() private excluded = 0;
  @state() private waiting?: number;
  @state() private waitingReported = 0;
  @state() private first?: Key;
  @state() private fleet?: DeviceGaps;
  @state() private failed = false;
  @state() private settings?: ExtensionContentSettings;
  @state() private collecting?: boolean;
  /**
   * Both settings are known or failed, so no notice can still arrive on top.
   * Kept answers count: a return shows the list at once.
   */
  @state() private noticesSettled = false;
  private generation = 0;
  private opener?: HTMLElement;
  static styles = [
    ...AgentCollection.styles,
    css`
      .bar .count {
        min-width: auto;
      }
      .count small {
        display: block;
      }
      .bar sl-input {
        max-width: 20rem;
      }
      .bar.extra sl-input {
        flex: 1 1 11rem;
      }
      .bar.extra sl-select {
        width: auto;
        flex: 1 1 10rem;
      }
      .notice.quiet {
        box-sizing: border-box;
        min-height: var(--target);
        border-color: transparent;
        background: none;
        color: var(--console-meta-color);
      }
      .notice a {
        cursor: pointer;
      }

      .help {
        margin-bottom: var(--sl-spacing-medium);
      }
      sl-dialog {
        --width: 46rem;
      }
      @media (max-width: 767px) {
        .bar sl-input {
          flex-basis: 100%;
          max-width: none;
        }
        .bar .count {
          text-align: left;
        }
        .bar .count small {
          display: inline;
        }
        .bar .count small::before {
          content: ' · ';
        }
      }
    `,
  ];
  protected get readable(): boolean {
    return this.can('view_agents');
  }
  protected resetDraft(): void {
    if (this.isConnected && !this.live) invalidate(this.session);
    this.generation++;
    this.pending = new Set();
    this.selected = new Map();
    this.selection = undefined;
    this.settings = undefined;
    this.collecting = undefined;
    this.noticesSettled = false;
    this.opener = undefined;
    this.excluded = 0;
    this.selecting = this.extra = this.failed = this.freezing = false;
    this.panel = '';
    this.waiting = this.first = this.fleet = undefined;
  }
  protected startScope(): void {
    if (!this.readable) return;
    if (location.hash === '#extension-enforcement' && this.can('manage_agents'))
      this.panel = 'enforcement';
    void this.attention();
    const s = this.session;
    const inventoryRead = readKept({ resource: 'extension.settings' }, () =>
      getExtensionInventorySettings()
    );
    this.collecting = inventoryRead.hit?.value.collect_enabled;
    let known = !!inventoryRead.hit;
    const reads: Promise<unknown>[] = [
      inventoryRead.refresh.then((r) => {
        if (this.live && s === this.session)
          this.collecting = r.collect_enabled;
      }),
    ];
    if (this.can('manage_policies')) {
      const contentRead = readKept(
        { resource: 'extension.content-settings' },
        () => getExtensionContentSettings()
      );
      this.settings = contentRead.hit?.value;
      known &&= !!contentRead.hit;
      reads.push(
        contentRead.refresh.then((r) => {
          if (this.live && s === this.session) this.settings = r;
        })
      );
    }
    this.noticesSettled = known;
    void Promise.allSettled(reads).then(() => {
      if (this.live && s === this.session) this.noticesSettled = true;
    });
  }
  private async attention(): Promise<void> {
    if (!this.can('manage_agents')) return;
    const ticket = ++this.generation;
    this.failed = false;
    const cache = this.session.cache;
    const read = cache.read(
      { resource: 'extension.waiting' },
      async (signal) => {
        const count = await request<Counts>(
          path + '?state=waiting&count=true',
          { signal }
        );
        const first = count.matched
          ? (
              await request<{ items: Row[] }>(path + '?state=waiting&limit=1', {
                signal,
              })
            ).items[0]
          : undefined;
        return { count, first };
      }
    );
    const fleet = cache.read({ resource: summaryPath }, (signal) =>
      request<DeviceGaps>(summaryPath, { signal })
    );
    if (read.hit) {
      this.waiting = read.hit.value.count.matched;
      this.waitingReported = read.hit.value.count.reported_only ?? 0;
      this.first = read.hit.value.first;
    }
    if (fleet.hit) this.fleet = fleet.hit.value;
    void fleet.refresh
      .then((s) => {
        if (this.live && ticket === this.generation) this.fleet = s;
      })
      .catch(() => {});
    try {
      const { count, first } = await read.refresh;
      if (this.live && ticket === this.generation) {
        this.waiting = count.matched;
        this.waitingReported = count.reported_only ?? 0;
        this.first = first;
      }
    } catch {
      if (this.live && ticket === this.generation) this.failed = true;
    }
  }
  override refresh(): void {
    if (!this.live) return;
    invalidate(this.session);
    void this.directory?.pager.refresh();
    void this.attention();
  }
  /**
   * Agents and Devices count only what a device has installed. Reports name
   * more, so the wider number here is split into the two, each with its rows.
   */
  private waitingText(): unknown {
    const n = this.waiting ?? 0;
    const reported = Math.min(this.waitingReported, n);
    const found = n - reported;
    const part = (state: string, text: string) =>
      html`<a href=${inventory + '?state=' + state}>${text}</a>`;
    return html`${n.toLocaleString()}
    ${n === 1 ? 'extension needs' : 'extensions need'} a
    decision${
      !reported
        ? '.'
        : !found
          ? html`, ${part('waiting_reported', 'seen only in reports')}.`
          : html`:
            ${part('waiting_on_devices', `${found.toLocaleString()} on devices`)},
            ${part('waiting_reported', `${reported.toLocaleString()} seen only in reports`)}.`
    }`;
  }
  private strip(): unknown {
    if (!this.can('manage_agents')) return nothing;
    if (this.failed)
      return html`<p role="alert">
        Could not check discoveries.
        <sl-button size="small" @click=${() => this.attention()}
          >Retry</sl-button
        >
      </p>`;
    if (this.waiting === undefined)
      return html`<div class="notice placeholder">
        <sl-skeleton effect="none"></sl-skeleton>
      </div>`;
    const n = this.waiting,
      s = this.fleet;
    // The same height as a notice, so the list below stays where it is.
    if (!n && !s?.failed && !s?.missing)
      return html`<div class="notice quiet">No decisions pending.</div>`;
    return html`<aside class="notice">
      <sl-icon name="exclamation-triangle"></sl-icon
      ><span
        >${s?.machines ? s.machines + ' expected machines. ' : ''}${n ? this.waitingText() : nothing}</span
      >
      ${
        n
          ? html`<a
              @pointerdown=${pressConsoleLink}
              href=${this.first ? inventory + route(this.first) + '?review=1' : inventory + '?state=waiting'}
              >Review</a
            >`
          : nothing
      }
      ${
        n && n > 1
          ? html`<sl-button
              size="small"
              ?disabled=${this.freezing}
              @click=${this.reviewAll}
              >Review all ${n} together</sl-button
            >`
          : nothing
      }
      ${deviceGaps(s)}
    </aside>`;
  }
  /** Freeze everything that waits, then decide on it in one review. */
  private async reviewAll(e: Event): Promise<void> {
    if (this.freezing || !this.can('manage_agents')) return;
    this.opener = e.currentTarget as HTMLElement;
    this.freezing = true;
    this.notice = '';
    try {
      const { items } = await request<{ items: Row[] }>(
        path + '?state=waiting&freeze=true'
      );
      if (!this.live) return;
      const chosen = items.filter((r) => r.decidable);
      this.excluded = items.length - chosen.length;
      if (!chosen.length) {
        this.notice = 'These extensions need an individual review.';
        return;
      }
      this.together = true;
      this.selection = chosen.map((r) => ({
        ...keyOf(r),
        revision: r.revision,
      }));
    } catch (error) {
      if (
        error instanceof DirectoryError &&
        [401, 403].includes(error.status)
      ) {
        this.session.cache.dispose();
        return;
      }
      if (this.live)
        this.notice =
          error instanceof DirectoryError && error.status === 422
            ? 'More than 500 extensions wait. Filter the list and select fewer.'
            : 'Could not read the extensions that wait. Try again.';
    } finally {
      this.freezing = false;
    }
  }
  private action(panel: Panel): void {
    this.panel = panel;
    this.notice = '';
  }
  private async download(): Promise<void> {
    try {
      const text = await fetchExtensionPolicyText();
      if (this.live) {
        downloadText('preloop-extension-policy.json', text);
        this.action('');
      }
    } catch {
      this.notice = 'Could not export decisions. Try again.';
      this.panel = '';
    }
  }
  private toggleSelection(): void {
    this.selecting = !this.selecting;
    this.selected = new Map();
    this.excluded = 0;
  }
  private more(): unknown {
    return html`<sl-dropdown hoist placement="bottom-end">
      <sl-button slot="trigger" size="small" caret>More</sl-button>
      <sl-menu
        @sl-select=${(e: CustomEvent) => {
          const v = e.detail.item.value;
          if (v === 'select') {
            this.toggleSelection();
          } else if (v === 'decisions')
            this.change(
              'view',
              this.filters.view === 'decisions' ? 'definitions' : 'decisions'
            );
          else if (
            [
              'coverage',
              'settings',
              'history',
              'export',
              'enforcement',
            ].includes(v)
          )
            this.action(v);
          else
            this.dispatchEvent(new CustomEvent('agents-action', { detail: v }));
        }}
      >
        ${this.can('manage_agents') ? html`<sl-menu-item value="select">${this.selecting ? 'Cancel selection' : 'Select definitions'}</sl-menu-item>` : nothing}
        <sl-menu-item value="decisions"
          >${this.filters.view === 'decisions' ? 'Installed and reported' : 'Saved decisions'}</sl-menu-item
        >
        <sl-menu-item value="history">Decision history</sl-menu-item>
        <sl-menu-item value="export">Export decisions</sl-menu-item>
        <sl-menu-item value="coverage">Coverage</sl-menu-item>
        ${this.can('manage_agents') ? html`<sl-menu-item value="approval">New extensions need approval</sl-menu-item><sl-menu-item value="enforcement">Device settings</sl-menu-item><sl-menu-item value="onboard">Onboard agents</sl-menu-item><sl-menu-item value="types">Review agent type</sl-menu-item>` : nothing}
        <sl-menu-item value="settings"
          >Inventory and content settings</sl-menu-item
        >
      </sl-menu></sl-dropdown
    >`;
  }
  private dialogs(): unknown {
    if (!this.panel) return nothing;
    const title = {
      enforcement: 'Device settings',
      settings: 'Inventory and content settings',
      export: 'Export decisions',
      history: 'Decision history',
      coverage: 'Coverage',
    }[this.panel];
    return html`<sl-dialog
      open
      data-console-form
      label=${title}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.action('');
      }}
    >
      ${
        this.panel === 'enforcement' && this.can('manage_agents')
          ? html`<extension-enforcement
              .canManage=${true}
              @enforcement-changed=${this.refresh}
            ></extension-enforcement>`
          : this.panel === 'settings'
            ? html`<extension-collection-settings
                  .session=${this.session}
                  @settings-changed=${() => {
                    this.refresh();
                    this.startScope();
                  }}
                ></extension-collection-settings>
                <div class="links">
                  <a href="/console/rules?discovery=1"
                    >New extensions need approval</a
                  >
                  <a href="/console/settings/account#extension-content"
                    >Content notice</a
                  >
                </div>`
            : this.panel === 'export'
              ? html`<p>
                    Download all account decisions, including removed
                    extensions, with hash scope, pins and export time. Notes and
                    device data stay here.
                  </p>
                  <sl-button
                    slot="footer"
                    size="small"
                    variant="primary"
                    @click=${() => this.download()}
                    >Export decisions</sl-button
                  >`
              : html`${
                    this.panel === 'coverage'
                      ? html`<div class="help">
                          Reports describe what the collector could inspect.
                          Collect a fresh report on the machine with
                          <code>preloop agents discover --report</code
                          ><sl-copy-button
                            value="preloop agents discover --report"
                          ></sl-copy-button>
                          <details>
                            <summary>Sign in and report a project</summary>
                            <code
                              >preloop auth login --url ${location.origin}</code
                            ><sl-copy-button
                              value=${'preloop auth login --url ' + location.origin}
                            ></sl-copy-button>
                            <code
                              >preloop agents discover --report --project
                              .</code
                            ><sl-copy-button
                              value="preloop agents discover --report --project ."
                            ></sl-copy-button>
                            <p>
                              Reports include names, hashes and, when enabled,
                              redacted content. Add
                              <code>--no-extension-content</code> to keep text
                              on the device. Refresh after reporting.
                            </p>
                          </details>
                          ${this.features.fleet_coverage && this.can('view_device_fleet') ? html`<a href="/console/devices">Devices</a>` : nothing}
                        </div>`
                      : nothing
                  }
                  ${
                    this.panel === 'history'
                      ? html`<p>
                          <a
                            href="/console/reports/compliance?inventory=1#decisions"
                            >Decisions table and CSV</a
                          >
                        </p>`
                      : nothing
                  }
                  <extension-reports
                    heading=${this.panel === 'coverage' ? 'Latest reports' : 'Changes'}
                    .session=${this.session}
                    .filters=${{ view: this.panel }}
                  ></extension-reports>`
      }
    </sl-dialog>`;
  }
  private open(items: Selection[], e: Event): void {
    this.opener = e.currentTarget as HTMLElement;
    this.together = false;
    this.selection = items;
  }
  private close(): void {
    this.selection = undefined;
    this.opener?.focus();
    this.opener = undefined;
  }
  private async freeze(): Promise<void> {
    const d = this.directory;
    if (!d || this.freezing || !this.can('manage_agents')) return;
    this.freezing = true;
    this.notice = '';
    try {
      const params = new URLSearchParams(
        Object.entries(this.filters).filter(([, v]) => v)
      );
      params.set('freeze', 'true');
      const page = await request<{ items: Row[]; snapshot: string }>(
        path + '?' + params
      );
      if (this.live && this.directory === d && this.selecting) {
        if (
          page.snapshot &&
          page.snapshot !== (d.totals as Counts | undefined)?.snapshot
        ) {
          this.notice =
            'Discoveries changed. Check the refreshed list and select again.';
          this.selected = new Map();
          this.excluded = 0;
          this.refresh();
          return;
        }
        this.selected = new Map(
          page.items
            .filter((r) => r.decidable)
            .map((r) => [r.id, { ...keyOf(r), revision: r.revision }])
        );
        this.excluded = page.items.length - this.selected.size;
      }
    } catch (e) {
      if (e instanceof DirectoryError && [401, 403].includes(e.status)) {
        this.session.cache.dispose();
        return;
      }
      if (this.live && this.directory === d)
        this.notice =
          e instanceof DirectoryError && e.status === 422
            ? 'Narrow the selection to 500 definitions.'
            : 'Could not freeze this selection.';
    } finally {
      this.freezing = false;
    }
  }
  protected willUpdate(changes: Map<PropertyKey, unknown>): void {
    const before = this.directory;
    super.willUpdate(changes);
    if (before !== this.directory || changes.has('directory')) {
      this.selected = new Map();
      this.excluded = 0;
    }
  }
  private row = (r: Row): ConsoleRow => {
    if (r.size) {
      const u = new URL(location.href);
      u.searchParams.delete('group');
      u.searchParams.set('extension_kind', r.id);
      return {
        id: r.id,
        name: EXTENSION_KIND_LABELS[r.id as Key['extension_kind']] || r.id,
        href: u.href,
        facts: [r.size],
        actions: html`<section>
          <a href=${u.href}>Show ${r.size} definitions</a>
        </section>`,
      };
    }
    const href = inventory + route(r);
    const load = r.direct
      ? html`Direct · ${when(r.direct)}`
      : r.loaded == null
        ? 'Unknown'
        : r.loaded.seats
          ? r.loaded.seats + (r.loaded.seats === 1 ? ' seat' : ' seats')
          : html`<span title="No reported loads in the last 90 days"
              >No report</span
            >`;
    return {
      id: r.id,
      name: r.name,
      href,
      warm: () => {
        if (this.live && r.decidable)
          void readScope(this.session, r).refresh.catch(() => {});
      },
      annotation:
        this.selecting && r.decidable
          ? html`<label
              class="choice"
              style="min-height:var(--hit);min-width:var(--hit);width:fit-content"
              ><input
                type="checkbox"
                aria-label=${'Select ' + r.name}
                .checked=${this.selected.has(r.id)}
                @change=${(e: Event) => {
                  const next = new Map(this.selected);
                  if ((e.target as HTMLInputElement).checked)
                    next.set(r.id, { ...keyOf(r), revision: r.revision });
                  else next.delete(r.id);
                  this.selected = next;
                }}
            /></label>`
          : nothing,
      facts: [
        this.pending.has(route(r))
          ? 'Saving…'
          : r.effective_state === 'unapproved'
            ? html`<sl-badge pill variant="danger">${summary(r)}</sl-badge>`
            : statusChip(
                r.effective_state === 'approved' && !r.legacy
                  ? 'active'
                  : r.effective_state === 'content_changed'
                    ? 'discovered'
                    : 'neutral',
                summary(r)
              ),
        html`${label(r)}
        ${r.versions?.[0] ? ' · ' + r.versions[0] : ''}${r.versions?.length > 1 ? ' +' + (r.versions.length - 1) : ''}`,
        r.evidence_only ? 'Reported only' : r.device_count || 'Removed',
        load,
        when(r.last_seen_at),
      ],
      actions: html`<section>
        <strong>${agentKindLabel(r.agent_kind)} · ${r.extension_id}</strong>
        ${r.installations} installations · ${r.scopes?.join(', ')}
        ${r.versions?.join(', ')} ${r.sources?.join(', ')}
        ${r.last_load ? html`<span>Seat report · ${r.sessions} sessions in 90 days · ${when(r.last_load)} · Machine unknown</span>` : nothing}
        ${r.version_constraint ? 'Version constraint ' + r.version_constraint : ''}
        ${this.filters.agent_id ? html`<span>${r.attribution === 'direct' ? 'Direct load' : r.attribution === 'device' ? 'Reported on this device' : 'Reported for this agent type only'}</span>` : nothing}
        <a href=${href}>Open definition</a
        ><a href=${href + '?tab=history'}>History</a>
        ${r.decidable && this.can('manage_agents') ? html`<sl-button size="small" @click=${(e: Event) => this.open([{ ...keyOf(r), revision: r.revision }], e)}>Review decision</sl-button>` : nothing}
        <extension-reports
          class="full"
          .session=${this.session}
          .filters=${{ view: r.evidence_only ? 'loads' : 'installations', ...keyOf(r) }}
          heading=${r.evidence_only ? 'Seat reports' : 'Installations'}
        ></extension-reports>
      </section>`,
    };
  };
  private async dismiss(): Promise<void> {
    const session = this.session;
    if (!this.live || !this.can('manage_policies')) return;
    try {
      const settings = await updateExtensionContentSettings({
        acknowledge_notice: true,
      });
      forgetKept('extension.content-settings');
      if (this.live && session === this.session) this.settings = settings;
    } catch {
      if (!this.live || session !== this.session) return;
      this.notice = 'Could not dismiss this notice.';
    }
  }
  render(): unknown {
    if (!this.live || !this.directory || !this.readable)
      return html`<p role="alert">
        You cannot review discoveries here. An account admin can review your
        access. <a href="/console">Home</a>
      </p>`;
    const d = this.directory,
      f = this.filters,
      counts = d.totals as Counts | undefined,
      grouped = !!f.group,
      empty = counts?.total === 0 && !this.filtered;
    const hint = grouped ? '' : reportingHint(d.pager.rows);
    const mismatch =
      // Two reads under way answer one after the other. That is no change.
      !d.pager.loading &&
      d.pager.countConfirmed &&
      counts?.snapshot &&
      d.pager.rows.length &&
      counts.snapshot !== d.pager.rows[0].snapshot;
    // The list takes its place once nothing can still arrive above it. Rows
    // that come first wait for that, and later rows fill the list in place.
    const listed = this.noticesSettled;
    const more = !!(
      f.agent_kind ||
      f.extension_kind ||
      f.scope ||
      f.capability ||
      f.person_id ||
      f.fingerprint ||
      f.source_kind
    );
    return html`<div class="page">
      <view-header
        directory
        width="extra-wide"
        headerText="Extensions"
        description=${extensionsRoute.state}
      >
        <div class="actions" slot="main-column">
          ${this.more()}
          ${
            this.waiting
              ? html`<sl-button
                  size="small"
                  variant="primary"
                  href=${inventory + '?state=waiting'}
                  >Review discoveries</sl-button
                >`
              : this.waiting === 0 && !empty && this.can('manage_agents')
                ? html`<sl-button size="small" @click=${this.toggleSelection}
                    >${this.selecting ? 'Cancel selection' : 'Select to review'}</sl-button
                  >`
                : nothing
          }
        </div>
      </view-header>
      ${this.strip()}
      ${this.collecting === false ? html`<small>Collection is off. These reports are historical. <sl-button variant="text" size="small" @click=${() => this.action('settings')}>Inventory settings</sl-button></small>` : nothing}
      ${
        this.settings?.notice_pending
          ? html`<div class="bar">
              Extension content collection is
              ${this.settings.collect_enabled ? 'on' : 'off'}. Redacted files
              are visible to reviewers.
              <sl-button size="small" @click=${() => this.action('settings')}
                >Content notice</sl-button
              ><sl-button size="small" @click=${this.dismiss}
                >Dismiss</sl-button
              >
            </div>`
          : nothing
      }
      ${mismatch || (d.pager.pageFailed && d.pager.ready) ? html`<p role="alert">The list may have changed. <sl-button size="small" @click=${this.refresh}>Refresh list</sl-button></p>` : nothing}
      ${this.notice ? html`<p role="alert">${this.notice}</p>` : nothing}
      ${f.view === 'decisions' ? html`<div class="bar">Saved decisions, including removed extensions <sl-button size="small" @click=${this.clear}>Show inventory</sl-button></div>` : nothing}
      ${
        empty || !listed
          ? nothing
          : html`<div class="bar page-bar">
              ${this.search('Search extensions')}${this.pick('state', 'All states', states)}
              <sl-button
                size="small"
                aria-expanded=${String(this.extra)}
                @click=${() => (this.extra = !this.extra)}
                >Filters${more ? ' · On' : ''}</sl-button
              >
              <sl-button
                size="small"
                @click=${() => this.change('group', grouped ? '' : 'kind')}
                >${grouped ? 'Ungroup' : 'Group by kind'}</sl-button
              >
              ${pinControl('extensions', { ...f, query: undefined })}
              ${this.filtered ? html`<sl-button size="small" variant="text" @click=${this.clear}>Clear filters</sl-button>` : nothing}
              <span class="count" aria-live="polite"
                >${
                  counts && !mismatch
                    ? html`${grouped ? d.pager.rows.length + (d.pager.rows.length === 1 ? ' group · ' : ' groups · ') : d.pager.rows.length + ' of '}${plural(counts.matched, 'definition')}
                        <small
                          >${plural(counts.installations, 'installation')}${counts.reported_only ? ' · ' + counts.reported_only + ' reported only' : ''}</small
                        >`
                    : html`<sl-skeleton effect="none"></sl-skeleton>`
                }</span
              >
            </div>`
      }
      ${disclose(
        this.extra,
        () =>
          html`<div class="bar extra page-bar">
            ${this.pick('extension_kind', 'All kinds', Object.entries(EXTENSION_KIND_LABELS))}
            ${this.pick('source_kind', 'All sources', Object.entries(SOURCE_LABELS))}
            ${this.pick('scope', 'All scopes', [
              ['user', 'User'],
              ['project', 'Project'],
              ['managed', 'Managed'],
            ])}
            ${this.pick('capability', 'All capabilities', Object.entries(CAPABILITY_FILTER_LABELS))}
            ${[['agent_kind', 'Agent type'], ['fingerprint', 'Device fingerprint'], ...(this.can('view_users') ? [['person_id', 'Person ID']] : [])].map(([key, title]) => html`<sl-input size="small" clearable aria-label=${title} placeholder=${title} .value=${f[key]} @sl-change=${(e: Event) => this.change(key, (e.target as HTMLInputElement).value.trim())}></sl-input>`)}
          </div>`
      )}
      ${
        this.selecting
          ? html`<div class="bar">
              ${this.selected.size} selected · ${this.excluded} excluded
              <sl-button
                size="small"
                ?disabled=${this.freezing || !!mismatch || !counts}
                @click=${this.freeze}
                >${this.freezing ? 'Freezing…' : 'Select all matching'}</sl-button
              >
              <sl-button
                size="small"
                ?disabled=${!this.selected.size || this.freezing}
                @click=${(e: Event) => this.open([...this.selected.values()], e)}
                >Review selected</sl-button
              >
              <sl-button
                size="small"
                @click=${() => {
                  this.selecting = false;
                  this.selected = new Map();
                }}
                >Cancel</sl-button
              >
            </div>`
          : nothing
      }
      ${
        listed &&
        this.can('manage_agents') &&
        f.view === 'definitions' &&
        !empty
          ? html`<inventory-risk-check
              .selected=${this.selected}
              .selection=${[...this.selected.values()].map(keyOf)}
            ></inventory-risk-check>`
          : nothing
      }
      ${hint ? html`<p class="meta">${hint}</p>` : nothing}
      ${!listed ? nothing : d.render('Extensions', grouped ? [{ label: 'Kind' }, { label: 'Definitions', numeric: true }] : columns, (r) => this.row(r), this.sort, this.empty(html`Onboard agents to see their extensions. ${this.can('manage_agents') ? html`<a href="/console/agents?dialog=onboard">Onboard agents</a>` : nothing}`))}
      ${this.dialogs()}
      ${
        this.selection
          ? html`<extension-bulk-review
              .session=${this.session}
              .selection=${this.selection}
              .excluded=${this.excluded}
              .together=${this.together}
              @review-close=${this.close}
              @decisions-pending=${(e: CustomEvent<Key[]>) => (this.pending = new Set(e.detail.map(route)))}
              @decision-uncertain=${this.refresh}
              @decisions-saved=${(e: CustomEvent<Key[]>) => {
                const saved = new Set(e.detail.map(route));
                this.selected = new Map(
                  [...this.selected].filter(([, k]) => !saved.has(route(k)))
                );
                this.refresh();
              }}
            ></extension-bulk-review>`
          : nothing
      }
    </div>`;
  }
}
