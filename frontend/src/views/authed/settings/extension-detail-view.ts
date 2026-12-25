import { claimedBadge } from '../../../utils/claimed-identity';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import type { TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '../../../components/view-header';
import '../../../components/extension-content';
import '../../../components/extension-definition';
import {
  currentConsoleSession,
  consoleSessionReady,
  consoleSessionResolving,
} from '../../../console-session';
import { isNewConsole } from '../../../utils/console-preferences';
import { diffHunks } from '../../../components/extension-content';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import { approveDialog } from '../../../components/extension-approve-dialog';
import {
  EXTENSION_MODE_HREF,
  changedContentConsequence,
  type ChangedContentMode,
} from '../../../compliance-settings';
import { loadExtensionMode } from '../../../extension-mode-api';
import {
  complianceHref,
  detailStyles,
  factList,
  shortHash,
  modeChip,
  stateChip,
  when,
  type Fact,
} from '../../../components/compliance-detail-parts';
import {
  SOURCE_LABELS,
  displayName,
  extensionPurpose,
} from '../../../components/extension-decision';
import consoleStyles from '../../../styles/console-styles.css?inline';
import {
  agentLabel,
  extensionDecisionRow,
  extensionKindLabel,
  getExtensionDecisions,
  type ExtensionDecisionEvent,
} from '../../../compliance-api';
import {
  deviceHref,
  deviceName,
  extensionHref,
  getDiscoveryDevices,
  isFingerprint,
  indexDirectory,
  personHref,
  type DevicePerson,
  type DiscoveryDevice,
  type DiscoveryDeviceList,
} from '../../../discovery-devices-api';
import {
  extensionScopeLabel,
  extensionAccess,
  allPages,
  getExtensionDevices,
  getExtensionPins,
  getExtensions,
  getCurrentHashes,
  setExtensionApproval,
  type ExtensionAggregate,
  type ExtensionFilters,
  type ExtensionKey,
  type ExtensionPage,
  type ExtensionPin,
  type InstalledExtension,
} from '../../../extension-inventory-api';
import {
  getExtensionContent,
  type ExtensionContent,
} from '../../../extension-content-api';
import {
  getExtensionEnforcementStatuses,
  type ExtensionEnforcementStatus,
  type ExtensionIdentity,
} from '../../../extension-enforcement-api';
import { decideExtension } from '../../../extension-decide-api';
import {
  contentDiff,
  type ContentFileChange,
} from '../../../utils/content-diff';

type Key = Pick<ExtensionKey, 'agent_kind' | 'extension_kind' | 'extension_id'>;

/** Everything the page reads or writes, injectable for tests. */
export interface ExtensionDetailDeps {
  extensions: (filters: ExtensionFilters) => Promise<ExtensionPage>;
  devices: (key: ExtensionKey) => Promise<ExtensionPage>;
  directory: (fingerprints: string[]) => Promise<DiscoveryDeviceList>;
  decisions: (key: Key) => Promise<ExtensionDecisionEvent[]>;
  pins: (key: ExtensionKey) => Promise<ExtensionPin[]>;
  access: () => Promise<{ view: boolean; manage: boolean }>;
  enforcement: (
    ids: ExtensionIdentity[]
  ) => Promise<ExtensionEnforcementStatus[]>;
  content: typeof getExtensionContent;
  decide: typeof decideExtension;
  approveContent: typeof setExtensionApproval;
  confirm: typeof confirmDialog;
  askApprove: typeof approveDialog;
  currentHashes: typeof getCurrentHashes;
  extensionMode: () => Promise<ChangedContentMode>;
}

export const DEFAULT_EXTENSION_DETAIL_DEPS: ExtensionDetailDeps = {
  extensions: getExtensions,
  devices: (key) => allPages((cursor) => getExtensionDevices(key, cursor)),
  directory: (fingerprints) => getDiscoveryDevices({ fingerprints }),
  decisions: (key) => getExtensionDecisions(50, undefined, key),
  pins: getExtensionPins,
  access: extensionAccess,
  enforcement: getExtensionEnforcementStatuses,
  content: getExtensionContent,
  decide: decideExtension,
  approveContent: setExtensionApproval,
  confirm: confirmDialog,
  askApprove: approveDialog,
  currentHashes: getCurrentHashes,
  extensionMode: loadExtensionMode,
};

interface Params {
  agentKind?: string;
  extensionKind?: string;
  extensionId?: string;
}

interface Loaded {
  row: ExtensionAggregate | null;
  devices: InstalledExtension[] | null;
  /** The device list stopped at the page cap. */
  devicesPartial: boolean;
  directory: Map<string, DiscoveryDevice>;
  people: Map<string, DevicePerson>;
  others: ExtensionAggregate[];
  decisions: ExtensionDecisionEvent[] | null;
  pins: ExtensionPin[];
  enforcement: ExtensionEnforcementStatus | null;
  /** "Unapproved extensions", read only for pinned or changed content. */
  mode: ChangedContentMode;
}

const settled = <T>(result: PromiseSettledResult<T>): T | null =>
  result.status === 'fulfilled' ? result.value : null;

/** Content devices report that no pin covers, or the server says so. */
function contentEvidence(row: ExtensionAggregate | null, pins: ExtensionPin[]) {
  const pinned = pins.map((pin) => pin.content_hash);
  const unpinned = (row?.content_hashes ?? []).filter(
    (b) => b.content_hash && !b.pinned && !pinned.includes(b.content_hash)
  );
  const changed =
    row?.effective_state === 'content_changed' ||
    (pinned.length > 0 && unpinned.length > 0);
  return { pinned, unpinned, changed };
}

const sameKey = (a: Key, b: Key): boolean =>
  a.agent_kind === b.agent_kind &&
  a.extension_kind === b.extension_kind &&
  a.extension_id === b.extension_id;

const hostLink = (host: string | undefined): TemplateResult | null =>
  host
    ? html`<a href="https://${host}" target="_blank" rel="noopener noreferrer"
        >${host}</a
      >`
    : null;

/**
 * One extension: what it is, where it runs, who decided what, and whether
 * its content drifted from what was approved. Deciding needs manage_agents.
 */
@customElement('extension-detail-view')
export class ExtensionDetailView extends LitElement {
  @property({ type: Object }) location?: { params?: Params };
  @property({ attribute: false }) deps: ExtensionDetailDeps =
    DEFAULT_EXTENSION_DETAIL_DEPS;

  @state() private key: Key | null = null;
  @state() private status: 'loading' | 'ready' | 'not_found' | 'error' =
    'loading';
  @state() private data: Loaded | null = null;
  @state() private canManage = false;
  @state() private canView = true;
  @state() private reason = '';
  @state() private busy = false;
  @state() private reading = '';
  @state() private diff:
    | { status: 'loading' }
    | { status: 'ready'; changes: ContentFileChange[] }
    | { status: 'absent' }
    | null = null;
  private generation = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    detailStyles,
    css`
      .diff-file {
        margin-top: var(--sl-spacing-medium);
      }
      .diff-lines {
        margin: 4px 0 0;
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        white-space: pre-wrap;
        overflow-x: auto;
      }
      .diff-lines .added {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 16%,
          transparent
        );
        color: var(--sl-color-success-800);
      }
      .diff-lines .removed {
        background: color-mix(
          in srgb,
          var(--sl-color-danger-500) 16%,
          transparent
        );
        color: var(--sl-color-danger-800);
      }
      .diff-lines .gap {
        color: var(--console-meta-color);
      }
      sl-textarea {
        margin-top: var(--sl-spacing-small);
      }
      details summary {
        cursor: pointer;
        font-weight: 600;
      }
    `,
  ];

  @state() private address = '';

  onAfterEnter(): void {
    this.address = location.href;
  }

  onBeforeEnter(location: { params?: Params }): void {
    this.setKey(location.params);
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (!this.key) this.setKey(this.location?.params);
    else void this.load();
  }

  disconnectedCallback(): void {
    this.generation += 1;
    super.disconnectedCallback();
  }

  private setKey(params: Params | undefined): void {
    const next =
      params?.agentKind && params.extensionKind && params.extensionId
        ? {
            agent_kind: params.agentKind,
            extension_kind:
              params.extensionKind as ExtensionKey['extension_kind'],
            extension_id: params.extensionId,
          }
        : null;
    if (this.key && next && sameKey(this.key, next)) return;
    this.key = next;
    if (this.isConnected) void this.load();
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    if (consoleSessionResolving()) {
      await consoleSessionReady();
      if (!this.isConnected || generation !== this.generation) return;
      this.requestUpdate();
    }
    if (isNewConsole() && currentConsoleSession()?.enabled) return;
    const key = this.key;
    this.diff = null;
    this.reading = '';
    if (!key) {
      this.status = 'not_found';
      return;
    }
    this.status = 'loading';
    const deps = this.deps;
    const access = await deps
      .access()
      .catch(() => ({ view: true, manage: false }));
    if (generation !== this.generation) return;
    this.canView = access.view;
    this.canManage = access.manage;
    if (!access.view) {
      this.status = 'ready';
      this.data = null;
      return;
    }
    const asKey = { ...key, approval_state: 'unknown' } as ExtensionKey;
    const [main, devices, siblings, decisions, pins] = await Promise.allSettled(
      [
        deps.extensions({ ...key }),
        deps.devices(asKey),
        deps.extensions({
          extension_kind: key.extension_kind,
          extension_id: key.extension_id,
        }),
        deps.decisions(key),
        deps.pins(asKey),
      ]
    );
    if (generation !== this.generation) return;
    if (main.status === 'rejected' && decisions.status === 'rejected') {
      this.status = 'error';
      return;
    }
    const row =
      ((settled(main)?.items ?? []).find(
        (item) => !('fingerprint' in item) && sameKey(item, key)
      ) as ExtensionAggregate | undefined) ?? null;
    const deviceRows = settled(devices)
      ? (settled(devices)!.items.filter(
          (item) => 'fingerprint' in item && sameKey(item, key)
        ) as InstalledExtension[])
      : null;
    const events = settled(decisions);
    if (!row && !deviceRows?.length && !events?.length) {
      this.status = 'not_found';
      this.data = null;
      return;
    }
    const wanted = new Set([
      ...(deviceRows ?? []).map((d) => d.fingerprint),
      ...(row?.device_refs ?? []),
    ]);
    const directory = await deps
      .directory([...wanted].filter(isFingerprint).slice(0, 1000))
      .catch(() => null);
    if (generation !== this.generation) return;
    const index = indexDirectory(directory?.items ?? []);
    let enforcement: ExtensionEnforcementStatus | null = null;
    if (row?.approval_state === 'unapproved')
      enforcement = (await deps.enforcement([key]).catch(() => []))[0] ?? null;
    // The mode only explains changed content, so only then is it read.
    const mode = contentEvidence(row, settled(pins) ?? []).changed
      ? await deps.extensionMode().catch(() => null)
      : null;
    if (generation !== this.generation) return;
    this.data = {
      row,
      devices: deviceRows,
      devicesPartial: !!settled(devices)?.next_cursor,
      directory: index.devices,
      people: index.people,
      others: (settled(siblings)?.items ?? []).filter(
        (item): item is ExtensionAggregate =>
          !('fingerprint' in item) &&
          item.extension_id === key.extension_id &&
          item.agent_kind !== key.agent_kind
      ),
      decisions: events,
      pins: settled(pins) ?? [],
      enforcement,
      mode,
    };
    this.status = 'ready';
  }

  // ---------------------------------------------------------------- actions

  private async decide(next: 'approved' | 'unapproved'): Promise<void> {
    const key = this.key;
    if (!key || !this.canManage || this.busy) return;
    const name = this.name();
    if (next === 'approved') return this.approve(name);
    const ok = await this.deps.confirm({
      title: `Mark ${name} not allowed?`,
      message:
        'It is recorded as not allowed for the whole account. Where extension blocking is delivered, devices block it.',
      detail: this.reason.trim()
        ? `Reason: ${this.reason.trim()}`
        : 'No reason given.',
      confirmLabel: 'Not allowed',
      variant: 'danger',
    });
    if (!ok) return;
    this.busy = true;
    try {
      await this.deps.decide(key, next, this.reason.trim() || null);
      this.reason = '';
      showToast(`${name} marked not allowed.`, 'success');
      await this.load();
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'The decision was not saved.',
        'danger'
      );
    } finally {
      this.busy = false;
    }
  }

  /** Approve pins current content, or any version with a reason. */
  private async approve(name: string, pinOnly = false): Promise<void> {
    const key = this.key;
    if (!key) return;
    const choice = await this.deps.askApprove({
      name,
      kind: key.extension_kind,
      extension: key,
      hashes: await this.deps.currentHashes(key),
      hasPins: (this.data?.pins.length ?? 0) > 0,
      pinOnly,
      title: pinOnly ? `Pin current content of ${name}` : undefined,
    });
    if (!choice) return;
    this.busy = true;
    try {
      await this.deps.decide(
        key,
        'approved',
        choice.scope === 'any' ? choice.note : this.reason.trim() || null,
        {
          contentScope: choice.scope,
          keepExistingPins: choice.keepExistingPins,
        }
      );
      this.reason = '';
      showToast(
        choice.scope === 'any'
          ? `${name} approved for any version.`
          : `${name} approved.`,
        'success'
      );
      await this.load();
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'The decision was not saved.',
        'danger'
      );
    } finally {
      this.busy = false;
    }
  }

  private async approveContent(contentHash: string): Promise<void> {
    const key = this.key;
    if (!key || !this.canManage) return;
    let keepExistingPins = false;
    if (this.data?.pins.length) {
      // Approving new content replaces older pins unless asked to keep them.
      const choice = await this.deps.askApprove({
        name: this.name(),
        kind: key.extension_kind,
        extension: key,
        hashes: [contentHash],
        hasPins: true,
        pinOnly: true,
        title: 'Approve this exact content?',
      });
      if (!choice) return;
      keepExistingPins = choice.keepExistingPins;
    } else {
      const ok = await this.deps.confirm({
        title: 'Approve this exact content?',
        message: `Content ${shortHash(contentHash)} is approved; other content will show as changed.`,
        confirmLabel: 'Approve content',
      });
      if (!ok) return;
    }
    this.busy = true;
    try {
      await this.deps.approveContent(
        { ...key, approval_state: 'approved' } as ExtensionKey,
        'approved',
        contentHash,
        { keepExistingPins }
      );
      await this.load();
    } catch {
      showToast('The content was not approved.', 'danger');
    } finally {
      this.busy = false;
    }
  }

  private async compare(approved: string, current: string): Promise<void> {
    const key = this.key;
    if (!key || !this.canManage) return;
    this.diff = { status: 'loading' };
    try {
      const [before, after] = await Promise.all([
        this.deps.content(key.extension_kind, approved),
        this.deps.content(key.extension_kind, current),
      ]);
      this.diff =
        before && after
          ? { status: 'ready', changes: contentDiff(before, after) }
          : { status: 'absent' };
    } catch {
      this.diff = { status: 'absent' };
    }
  }

  // ---------------------------------------------------------------- render

  private name(): string {
    const row = this.data?.row;
    if (row) return displayName(row);
    return this.key?.extension_id ?? 'Extension';
  }

  private renderHeader(): TemplateResult {
    const key = this.key;
    const row = this.data?.row;
    return html`<view-header
      headerText=${this.name()}
      width="wide"
      .crumbs=${[{ label: 'Compliance', href: complianceHref() }]}
    >
      <a slot="top" class="back" href=${complianceHref()}>← Compliance</a>
      ${
        key
          ? html`<div slot="description" class="header-line identity-line">
              <span>${extensionKindLabel(key.extension_kind)}</span>
              <span aria-hidden="true">·</span>
              <span>${agentLabel(key.agent_kind)}</span>
              ${
                row
                  ? stateChip(row.effective_state ?? row.approval_state)
                  : nothing
              }
              ${modeChip(row?.effective_state === 'approved' ? row.approval_mode : null)}
              ${
                row?.details?.name && row.details.name !== key.extension_id
                  ? html`<code title="Identifier">${key.extension_id}</code>`
                  : nothing
              }
            </div>`
          : nothing
      }
    </view-header>`;
  }

  private renderAbout(row: ExtensionAggregate | null): TemplateResult {
    const d = row?.details ?? {};
    const tools = d.allowed_tools?.length ? d.allowed_tools.join(', ') : null;
    const kind = this.key?.extension_kind;
    const facts: Fact[] = [
      ['Description', row ? extensionPurpose(row) || null : null],
      ['Invocation', d.invocation ? html`<code>${d.invocation}</code>` : null],
    ];
    if (kind !== 'hook') facts.push(['Tools', tools]);
    if (kind === 'hook' || d.hook_events?.length)
      facts.push(['Hook events', d.hook_events?.join(', ') || null]);
    if (kind === 'mcp_server') {
      facts.push(['Transport', d.transport || null]);
      facts.push([
        'Runs',
        d.command ? html`<code>${d.command}</code>` : (d.url_host ?? null),
      ]);
    }
    const capabilities = row?.capabilities?.filter((c) => c.key !== 'unknown');
    if (capabilities?.length)
      facts.push(['Can', capabilities.map((c) => c.label).join(', ')]);
    const sources = row?.source_kinds ?? [];
    const origin: Fact[] = [
      [
        'Source',
        sources.length
          ? sources.map((s) => SOURCE_LABELS[s] ?? s).join(', ')
          : null,
      ],
      ['Publisher', d.author ?? null],
      ['Marketplace', d.marketplace ?? null],
      ['Repository', hostLink(d.repository_host)],
      ['Homepage', hostLink(d.homepage_host)],
      ['Plugin', d.plugin ?? null],
      ['Licence', d.license ?? null],
    ];
    return html`<sl-card data-testid="extension-about">
      <div slot="header" class="card-title">What it is</div>
      ${factList([...facts, ...origin])}
    </sl-card>`;
  }

  private renderVersions(
    row: ExtensionAggregate | null,
    devices: InstalledExtension[] | null
  ): TemplateResult {
    const counts = new Map<string, number>();
    for (const device of devices ?? []) {
      const version = device.version ?? 'Not reported';
      counts.set(version, (counts.get(version) ?? 0) + 1);
    }
    for (const version of row?.versions ?? [])
      if (!counts.has(version)) counts.set(version, 0);
    const firstSeen =
      row?.first_seen_at ??
      (devices ?? []).map((d) => d.first_seen_at).sort()[0] ??
      null;
    const lastSeen =
      row?.last_seen_at ??
      (devices ?? [])
        .map((d) => d.last_seen_at)
        .sort()
        .reverse()[0] ??
      null;
    return html`<sl-card data-testid="extension-versions">
      <div slot="header" class="card-title">Versions</div>
      ${
        counts.size
          ? html`<ul class="rows">
              ${[...counts].map(
                ([version, count]) =>
                  html`<li>
                    <span>${version}</span>
                    <span class="meta"
                      >${count ? `${count} device${count === 1 ? '' : 's'}` : ''}</span
                    >
                  </li>`
              )}
            </ul>`
          : html`<p class="card-empty">No version reported.</p>`
      }
      ${factList([
        ['First seen', firstSeen ? when(firstSeen) : null],
        ['Last seen', lastSeen ? when(lastSeen) : null],
      ])}
    </sl-card>`;
  }

  private renderWhere(data: Loaded): TemplateResult {
    const rows = data.devices;
    const people = new Map<string, DevicePerson | null>();
    for (const id of data.row?.person_ids ?? [])
      people.set(id, data.people.get(id) ?? null);
    for (const device of rows ?? [])
      for (const person of data.directory.get(device.fingerprint)?.people ?? [])
        people.set(person.id, person);
    const nameOf = (fp: string) =>
      deviceName(
        data.directory.get(fp) ?? {
          name: null,
          people: [],
          os: null,
          fingerprint: fp,
        }
      );
    return html`<sl-card data-testid="extension-where">
      <div slot="header" class="card-title">Where it is</div>
      ${
        rows === null
          ? html`<p class="card-empty" role="alert">
              Devices could not be loaded.
            </p>`
          : rows.length
            ? html`<div class="table-scroll">
                <table class="styled-table" data-testid="extension-devices">
                  <thead>
                    <tr>
                      <th>Device</th>
                      <th>Version</th>
                      <th>Scope</th>
                      <th>Status</th>
                      <th>Last seen</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${[...rows]
                      .sort((a, b) =>
                        nameOf(a.fingerprint).localeCompare(
                          nameOf(b.fingerprint)
                        )
                      )
                      .map(
                        (device) =>
                          html`<tr>
                            <td>
                              <a
                                href=${complianceHref(deviceHref(device.fingerprint))}
                                >${nameOf(device.fingerprint)}</a
                              >
                            </td>
                            <td>${device.version ?? '—'}</td>
                            <td>
                              ${extensionScopeLabel(device.scope)}
                              ${device.enabled === 'false' ? html`<span class="meta">· disabled</span>` : nothing}
                            </td>
                            <td>
                              ${stateChip(device.effective_state ?? device.approval_state)}
                            </td>
                            <td>${when(device.last_seen_at)}</td>
                          </tr>`
                      )}
                  </tbody>
                </table>
              </div>`
            : html`<p class="card-empty">No device reports it now.</p>`
      }
      ${
        data.devicesPartial && rows
          ? html`<p class="meta" data-testid="rows-partial">
              Showing the first ${rows.length} devices; more exist.
            </p>`
          : nothing
      }
      <h3 class="card-title">People</h3>
      ${
        people.size
          ? html`<ul class="rows" data-testid="extension-people">
              ${[...people].map(
                ([id, person]) =>
                  html`<li>
                    <div class="row-main">
                      <a href=${personHref(id)}
                        >${person?.name ?? 'Account member'}</a
                      >
                      ${person?.claimed ? claimedBadge() : nothing}
                      ${person?.email ? html`<span class="meta">${person.email}</span>` : nothing}
                    </div>
                  </li>`
              )}
            </ul>`
          : html`<p class="card-empty">
              No person is linked to these reports.
            </p>`
      }
      <h3 class="card-title">Agents</h3>
      <ul class="rows" data-testid="extension-agents">
        <li>
          <span>${agentLabel(this.key!.agent_kind)}</span
          ><span class="meta">This page</span>
        </li>
        ${data.others.map(
          (other) =>
            html`<li>
              <a href=${complianceHref(extensionHref(other))}
                >${agentLabel(other.agent_kind)}</a
              >
              ${stateChip(other.effective_state ?? other.approval_state)}
            </li>`
        )}
      </ul>
    </sl-card>`;
  }

  private renderHistory(
    events: ExtensionDecisionEvent[] | null
  ): TemplateResult {
    return html`<sl-card data-testid="extension-history">
      <div slot="header" class="card-title">Decision history</div>
      ${
        events === null
          ? html`<p class="card-empty" role="alert">
              Decisions could not be loaded.
            </p>`
          : events.length
            ? html`<div class="table-scroll">
                <table class="styled-table">
                  <thead>
                    <tr>
                      <th>When</th>
                      <th>Who</th>
                      <th>What</th>
                      <th>Why</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${events.map((event) => {
                      const row = extensionDecisionRow(event);
                      return html`<tr>
                        <td>${when(event.created_at)}</td>
                        <td>${row.who}</td>
                        <td>
                          ${row.change}
                          ${event.content_hash ? html`<code title=${event.content_hash}>${shortHash(event.content_hash)}</code>` : nothing}
                        </td>
                        <td>
                          ${event.note ?? html`<span class="meta">No reason given</span>`}
                        </td>
                      </tr>`;
                    })}
                  </tbody>
                </table>
              </div>`
            : html`<p class="card-empty">Nobody has decided on it yet.</p>`
      }
    </sl-card>`;
  }

  private renderDiffLines(lines: ContentFileChange['lines']): TemplateResult {
    const rows = diffHunks(lines).map((line) => {
      const prefix = { added: '+ ', removed: '- ', gap: '', context: '  ' }[
        line.type
      ];
      const text = prefix + line.text;
      return html`<div class=${line.type}>${text}</div>`;
    });
    return html`<pre class="diff-lines">${rows}</pre>`;
  }

  private renderDiff(): TemplateResult | typeof nothing {
    const diff = this.diff;
    if (!diff) return nothing;
    if (diff.status === 'loading')
      return html`<sl-skeleton effect="none"></sl-skeleton>`;
    if (diff.status === 'absent')
      return html`<p class="meta">
        The text of one of the two versions is not stored, so they cannot be
        compared.
      </p>`;
    if (!diff.changes.length)
      return html`<p class="meta">The stored text is the same.</p>`;
    return html`<div data-testid="content-diff">
      ${diff.changes.map(
        (file) =>
          html`<div class="diff-file">
            <code>${file.path}</code>
            <span class="meta"
              >${file.change === 'added' ? 'added' : file.change === 'removed' ? 'removed' : 'changed'}</span
            >
            ${
              file.lines.length
                ? this.renderDiffLines(file.lines)
                : html`<p class="meta">No readable text on one side.</p>`
            }
          </div>`
      )}
    </div>`;
  }

  private renderDrift(data: Loaded): TemplateResult {
    const row = data.row;
    const buckets = row?.content_hashes ?? [];
    const { pinned, unpinned, changed } = contentEvidence(row, data.pins);
    const kind = this.key!.extension_kind;
    const readable = kind !== 'mcp_server';
    return html`<sl-card data-testid="extension-drift">
      <div slot="header" class="card-title">Content</div>
      ${
        changed
          ? html`<p data-testid="content-changed">
              ${stateChip('content_changed')}
              <span class="meta" data-testid="changed-consequence"
                >${changedContentConsequence(data.mode, [kind])}
                <a href=${EXTENSION_MODE_HREF}>Change setting</a></span
              >
            </p>`
          : nothing
      }
      ${
        buckets.length
          ? html`<ul class="rows">
              ${buckets.map(
                (bucket) =>
                  html`<li>
                    <div class="row-main">
                      ${
                        bucket.content_hash
                          ? html`<code title=${bucket.content_hash}
                              >${shortHash(bucket.content_hash)}</code
                            >`
                          : html`<span class="meta"
                              >${bucket.status === 'too_large' ? 'Too large to hash' : 'Could not be read'}</span
                            >`
                      }
                      <span class="meta"
                        >${bucket.device_count}
                        device${bucket.device_count === 1 ? '' : 's'}${
                          bucket.pinned ||
                          (bucket.content_hash &&
                            pinned.includes(bucket.content_hash))
                            ? ' · approved content'
                            : pinned.length
                              ? ' · not the approved content'
                              : ''
                        }</span
                      >
                    </div>
                    ${
                      this.canManage && readable && bucket.content_hash
                        ? html`<sl-button
                            size="small"
                            variant="text"
                            class="read-content"
                            @click=${() =>
                              (this.reading =
                                this.reading === bucket.content_hash
                                  ? ''
                                  : bucket.content_hash!)}
                            >${this.reading === bucket.content_hash ? 'Hide text' : 'Read text'}</sl-button
                          >`
                        : nothing
                    }
                  </li>`
              )}
            </ul>`
          : html`<p class="card-empty">No content hash reported.</p>`
      }
      ${
        changed &&
        this.canManage &&
        readable &&
        pinned.length &&
        unpinned.length
          ? html`<div class="actions">
              <sl-button
                size="small"
                class="compare"
                @click=${() =>
                  void this.compare(pinned[0], unpinned[0].content_hash!)}
                >Compare approved and current text</sl-button
              >
              <span class="meta">Each read is audited.</span>
            </div>`
          : nothing
      }
      ${this.renderDiff()}
      ${
        !readable
          ? nothing
          : this.canManage
            ? this.reading
              ? html`<details open data-testid="stored-text">
                  <summary>Stored text</summary>
                  <extension-content-viewer
                    .extension=${{ ...this.key!, approval_state: row?.approval_state ?? 'unknown' }}
                    .contentHash=${this.reading}
                    .pinnedHashes=${pinned}
                    .canManage=${true}
                    .busy=${this.busy}
                    .loader=${this.deps.content}
                    @approve-content=${(
                      event: CustomEvent<{ contentHash: string }>
                    ) => void this.approveContent(event.detail.contentHash)}
                  ></extension-content-viewer>
                </details>`
              : nothing
            : html`<p class="meta" data-testid="text-hidden">
                Stored text is shown only to people who can manage agents,
                because every read is audited.
              </p>`
      }
    </sl-card>`;
  }

  private renderDecide(data: Loaded): TemplateResult {
    const { changed, pinned, unpinned } = contentEvidence(data.row, data.pins);
    const current = data.row?.approval_state ?? 'unknown';
    const mode = current === 'approved' ? data.row?.approval_mode : null;
    // Approving again is how changed content gets reviewed and pinned.
    const approvedAsIs =
      current === 'approved' &&
      data.row?.effective_state === 'approved' &&
      mode !== 'legacy_any_version';
    if (!this.canManage)
      return html`<sl-card data-testid="extension-decide">
        <div slot="header" class="card-title">Decide</div>
        <p class="meta" data-testid="decide-hidden">
          Deciding on extensions needs the Manage agents permission.
        </p>
      </sl-card>`;
    return html`<sl-card data-testid="extension-decide">
      <div slot="header" class="card-title">Decide</div>
      ${
        changed
          ? html` <p data-testid="decision-evidence">
              <strong>Changed since approval</strong><br />
              Approved hashes:
              ${pinned.length ? pinned.map((hash, i) => html`${i ? ', ' : ''}<code title=${hash}>${shortHash(hash)}</code>`) : 'Unavailable'}
              ${unpinned.map((bucket) => html`<br />Unpinned hash: <code title=${bucket.content_hash!}>${shortHash(bucket.content_hash!)}</code> · ${bucket.device_count} device${bucket.device_count === 1 ? '' : 's'}`)}
            </p>`
          : nothing
      }
      <sl-textarea
        label="Reason (optional)"
        rows="2"
        resize="auto"
        help-text="Saved with the decision and shown in its history."
        .value=${this.reason}
        @sl-input=${(event: Event) =>
          (this.reason = (event.target as HTMLTextAreaElement).value)}
      ></sl-textarea>
      <div class="actions">
        <sl-button
          variant="primary"
          class="approve"
          ?disabled=${this.busy || approvedAsIs}
          @click=${() => void this.decide('approved')}
          >Approve</sl-button
        >
        ${
          mode === 'legacy_any_version'
            ? html`<sl-button
                class="pin-current"
                ?disabled=${this.busy}
                @click=${() => void this.approve(this.name(), true)}
                >Pin current content</sl-button
              >`
            : nothing
        }
        <sl-button
          variant="danger"
          outline
          class="not-allowed"
          ?disabled=${this.busy || current === 'unapproved'}
          @click=${() => void this.decide('unapproved')}
          >Not allowed</sl-button
        >
      </div>
      ${
        data.enforcement && data.enforcement.status !== 'n_a'
          ? html`<p class="meta" data-testid="enforcement">
              ${data.enforcement.reason}
            </p>`
          : current === 'unapproved'
            ? html`<p class="meta">
                Not allowed is recorded; devices block it only where extension
                blocking is delivered.
              </p>`
            : nothing
      }
    </sl-card>`;
  }

  render() {
    const session = currentConsoleSession();
    if (isNewConsole() && session?.enabled && this.key) {
      return html`<extension-definition
        .identity=${this.key}
        .session=${session}
        .address=${this.address}
      ></extension-definition>`;
    }
    if (!this.canView)
      return html`${this.renderHeader()}
        <div class="content">
          <p class="page-message">
            You do not have permission to see agent extensions.
          </p>
        </div>`;
    if (this.status === 'loading')
      return html`${this.renderHeader()}
        <div class="content">
          <sl-skeleton effect="none"></sl-skeleton>
        </div>`;
    if (this.status === 'not_found')
      return html`${this.renderHeader()}
        <div class="content">
          <p class="page-message" data-testid="not-found">
            No device reports this extension and nobody has decided on it.
            <a href=${complianceHref()}>Back to Compliance</a>
          </p>
        </div>`;
    if (this.status === 'error' || !this.data)
      return html`${this.renderHeader()}
        <div class="content">
          <p class="page-message" role="alert">
            This extension could not be loaded.
            <sl-button size="small" @click=${() => void this.load()}
              >Retry</sl-button
            >
          </p>
        </div>`;
    const data = this.data;
    const { changed } = contentEvidence(data.row, data.pins);
    const review = html`<div class="detail-grid">
      ${this.renderDrift(data)} ${this.renderDecide(data)}
    </div>`;
    return html`${this.renderHeader()}
      <div class="content">
        ${
          data.row
            ? nothing
            : html`<p class="meta" data-testid="not-reported-now">
                No device reports this extension now; its decisions are kept.
              </p>`
        }
        ${changed ? review : nothing}
        <div class="detail-grid">
          ${this.renderAbout(data.row)}
          ${this.renderVersions(data.row, data.devices)}
        </div>
        ${this.renderWhere(data)} ${changed ? nothing : review}
        ${this.renderHistory(data.decisions)}
      </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'extension-detail-view': ExtensionDetailView;
  }
}
