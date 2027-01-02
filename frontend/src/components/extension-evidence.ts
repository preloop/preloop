import { readAdvice, skillOrigin } from '../utils/extension-read';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import type { ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { agentKindLabel } from '../utils/agent-kinds';
import { deviceHref } from '../discovery-devices-api';
import { when, invalidateDirectory } from '../views/authed/agent-collection';
import { Directory, request, toolsStyles } from './tool-directory';
import {
  EXTENSION_KIND_LABELS,
  SOURCE_LABELS,
  extensionPurpose,
  bundleSummary,
} from './extension-decision';
import type { ConsoleRow } from './console-windowed-list';
import type {
  ExtensionKey,
  ExtensionDecision,
  InstalledExtension,
  ExtensionSource,
  ExtensionDetails,
  ExtensionCoverage,
} from '../extension-inventory-api';
import {
  collectorTooOld,
  reasonText,
  reportStale,
  COLLECTOR_TOO_OLD,
} from './extension-inventory';
import {
  ExtensionContentFacts,
  contentFacts,
  type ContentsByHash,
} from '../utils/extension-content-facts';
import './extension-content';

export const path = '/agents/discovery-extensions/directory';
export const inventory = '/console/agents/extensions';
export type Key = Pick<
  ExtensionKey,
  'agent_kind' | 'extension_kind' | 'extension_id'
>;
export type Selection = Key & {
  revision?: number;
  review_id?: string;
  content_hash?: string;
};
export interface Approval extends ExtensionDecision, Key {
  revision: number;
  decided_at: string;
  previous_hashes?: string[];
}
export interface Review extends Key {
  needs_decision?: boolean;
  account: string;
  revision: number;
  evidence_revision: string;
  approval: Approval | null;
  hashes: string[];
  missing_hashes: number;
  files: {
    content_hash: string;
    verification: string;
    entry_count: number;
    stored_count: number;
    withheld_count: number;
    withheld_reason?: string;
    redaction_count: number;
  }[];
  devices: string[];
  failed: number;
  failures: string[];
  delivered: number;
  installations: number;
  versions: string[];
  sources: ExtensionSource[];
  scopes: string[];
  sessions: number | null;
  seats?: number;
  verification_reason?: string;
  capabilities?: { label: string; key: string }[];
  first_load: string | null;
  last_load: string | null;
  decidable: boolean;
  policy_revision: number;
  delivery_enabled: boolean;
  runtime: boolean;
  scoped_refusal?: boolean;
  denial: { status: string; reason: string; mechanism?: string };
  latest?: {
    details?: ExtensionDetails;
    last_seen_at: string;
    version: string;
    content_hash?: string;
  };
}
export function keyOf(k: Key): Key {
  return {
    agent_kind: k.agent_kind,
    extension_kind: k.extension_kind,
    extension_id: k.extension_id,
  };
}
export function route(k: Key): string {
  return (
    '/' +
    [k.agent_kind, k.extension_kind, k.extension_id]
      .map(encodeURIComponent)
      .join('/')
  );
}
export function sameIdentity(a: Key, b: Key): boolean {
  return (
    a.agent_kind === b.agent_kind &&
    a.extension_kind === b.extension_kind &&
    a.extension_id === b.extension_id
  );
}
function reviewKey(k: Selection): Record<string, string> {
  return {
    ...keyOf(k),
    ...(k.review_id
      ? {
          review_id: k.review_id,
          ...(k.content_hash ? { content_hash: k.content_hash } : {}),
        }
      : {}),
  };
}
export async function preflight(
  k: Selection,
  signal?: AbortSignal
): Promise<Review> {
  const review = await request<Review>(
    path + '?' + new URLSearchParams({ view: 'review', ...reviewKey(k) }),
    { signal }
  );
  if (
    !sameIdentity(k, review) ||
    (review.approval &&
      (!sameIdentity(k, review.approval) ||
        review.approval.revision !== review.revision))
  )
    throw new Error('Review does not match the requested extension');
  return review;
}
export function readScope(
  session: ConsoleSession,
  k: Selection,
  signal?: AbortSignal
) {
  return session.cache.read(
    { resource: 'extension.review', filters: reviewKey(k) },
    (s) => preflight(k, s),
    signal
  );
}
export function invalidate(session: ConsoleSession): void {
  session.cache.invalidate(
    path,
    path + '.count',
    'extension.review',
    'extension.waiting',
    'inbox',
    'inbox.count',
    'console.inbox',
    'console.inbox.count',
    'console.home.inbox',
    'discovery.rule',
    'device.evidence'
  );
  invalidateDirectory(session);
}
export const pins = (r: Review): string[] =>
  r.approval?.pins?.map((p) => p.content_hash) ?? [];
export function decisionLabel(r: Review): string {
  const a = r.approval;
  if (!a || a.approval_state === 'unknown')
    return r.needs_decision === false ? 'Undecided' : 'Needs review';
  if (a.approval_state === 'unapproved') return 'Denied';
  if (a.approval_mode === 'legacy_any_version')
    return 'Legacy approval · Any version';
  if (a.content_scope === 'any') return 'Approved · Any version';
  if (!pins(r).length) return 'No accepted hashes';
  if (r.hashes.some((h) => !pins(r).includes(h))) return 'Content changed';
  if (r.missing_hashes) return 'Unverified content';
  return 'Approved · Exact content';
}
export const label = (k: Key): string =>
  EXTENSION_KIND_LABELS[k.extension_kind] || k.extension_kind;
export function definition(r: Review, details = true): unknown {
  return html`<strong>${r.latest?.details?.name || r.extension_id}</strong> ·
    ${label(r)} ${r.versions.join(', ')}
    <small
      >${r.account} · ${agentKindLabel(r.agent_kind)} · ${r.extension_id}</small
    >
    <small
      >${r.sources.map((s) => SOURCE_LABELS[s]).join(', ') || 'No installation source'}
      · ${r.scopes.join(', ') || 'Scope unknown'} ·
      ${r.latest ? when(r.latest.last_seen_at) : 'No current installation'}</small
    >
    ${details ? capability(r) : nothing}`;
}
export function capability(r: Review): unknown {
  const d = r.latest?.details;
  const labels = r.capabilities
    ?.filter((c) => c.key !== 'unknown')
    .map((c) => c.label);
  return html`${d?.description || (d?.description_withheld ? 'Description withheld' : '')}
  ${labels?.length ? html`<small>${labels.join(' · ')}</small>` : nothing}`;
}
export function loads(r: Review): unknown {
  return r.sessions
    ? html`${r.seats || 1} ${r.seats === 1 ? 'seat' : 'seats'} · ${r.sessions}
      ${r.sessions === 1 ? 'session' : 'sessions'} in 90 days ·
      ${when(r.first_load)} to ${when(r.last_load)} · Machine unknown`
    : 'Unknown · No seat reported a load in the last 90 days.';
}
export function effects(r: Review): unknown {
  return html`<div class="line">
      <div>
        Settings · ${r.delivered} of ${r.devices.length} current
        <small
          >${r.delivery_enabled ? 'Compare the device receipt with the current settings.' : 'Delivery is off.'}
          ${r.failed ? r.failed + (r.failed === 1 ? ' failed write. ' : ' failed writes. ') : ''}${r.denial.status === 'blocked' ? 'A denial can change managed settings after sync.' : r.scoped_refusal || r.denial.status === 'runtime_denied' ? 'A denial can refuse supported calls.' : r.denial.status === 'will_block' ? 'A denial needs an active check to take effect.' : r.denial.reason}</small
        >
      </div>
    </div>
    <div class="line">
      <div>
        Runtime ·
        ${r.scoped_refusal ? 'Refuse until approved' : r.runtime ? 'Check enabled' : 'Cannot tell yet'}
        <small
          >${r.scoped_refusal ? 'The discovery rule refuses this name on supported checks. An offline device may use older settings.' : r.runtime ? 'A supported call can be refused. A missing hash or stale cache can leave use unverified.' : 'Ask owners to check local files.'}
          No later call confirmed.</small
        >
      </div>
    </div>
    <div class="line">
      <small
        >Approval cannot install software, grant access or override other rules.
        Retry any refused call.</small
      >
    </div>`;
}

export const evidenceStyles = [
  ...toolsStyles,
  css`
    :host {
      overflow-wrap: anywhere;
      line-height: 1.5;
    }
    .notice a.pending,
    .crumbs a.pending {
      background: var(--console-hover-tint);
    }
    .surface h2 {
      margin: 0;
    }
    .surface .line {
      padding-block: var(--sl-spacing-small);
    }
    small,
    code {
      display: block;
      overflow-wrap: anywhere;
    }
    code {
      font-size: var(--console-text-meta);
      white-space: normal;
    }
    .line > div {
      min-width: 0;
    }
    .line button,
    button.link {
      font: inherit;
      background: none;
      border: 0;
      color: var(--console-link-color);
      min-height: var(--target);
      padding: 0;
      cursor: pointer;
    }
    .details {
      padding-block: var(--sl-spacing-small);
    }
    sl-checkbox {
      display: block;
      min-height: var(--target);
      align-content: center;
    }
    summary {
      color: var(--console-link-color);
    }
    /* The longest choice of these filters is "All capabilities". */
    .bar sl-select {
      min-width: 11.5rem;
    }
    .stack {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
      gap: var(--sl-spacing-small);
    }
    .hash {
      padding-block: var(--sl-spacing-small);
      border-top: 1px solid var(--console-hairline);
    }
    .alert {
      color: var(--sl-color-danger-700);
    }
    h2 {
      font-weight: 600;
    }
  `,
];

@customElement('extension-files')
export class ExtensionFiles extends LitElement {
  static styles = evidenceStyles;
  @property({ attribute: false }) review!: Review;
  @property({ type: Boolean }) manage = false;
  /** Shared by a parent that names the same contents; read here otherwise. */
  @property({ attribute: false }) contents?: ContentsByHash;
  @state() private reading = '';
  private readonly own = new ExtensionContentFacts(this);
  protected willUpdate(): void {
    this.own.show(
      !this.contents && this.review?.hashes.length ? this.review : undefined
    );
  }
  render(): unknown {
    const contents = this.contents ?? this.own.contents;
    const r = this.review,
      active = pins(r),
      all = [...new Set([...r.hashes, ...active])];
    return html`${r.missing_hashes ? html`<p>${r.missing_hashes} ${r.missing_hashes === 1 ? 'installation has' : 'installations have'} no readable hash. ${r.extension_kind === 'mcp_server' ? 'MCP server bodies are never collected.' : 'These bytes cannot be verified.'}</p>` : nothing}
    ${all.map((h) => {
      const file = r.files.find((f) => f.content_hash === h);
      const pin = r.approval?.pins?.find((p) => p.content_hash === h);
      return html`<div class="hash">
        ${pin ? 'Pinned' : active.length ? 'Changed' : 'Reported'}${!r.hashes.includes(h) ? ' · No current installation' : ''}
        ${contents.has(h) ? html`<div>${contentFacts(contents.get(h))}</div>` : nothing}
        <code>${h}</code
        >${pin ? html`<small>${pin.pinned_by || 'Former member'} · ${when(pin.pinned_at)} ${pin.version} ${pin.note}</small>` : nothing}
        <small
          >${file ? html`${file.verification} · ${file.stored_count} of ${file.entry_count} files · ${file.withheld_count} withheld ${file.withheld_reason} · ${file.redaction_count} ${file.redaction_count === 1 ? 'redaction' : 'redactions'}` : 'Metadata only · No stored text'}</small
        >
        ${this.manage && file?.stored_count ? html`<button class="link" @click=${() => (this.reading = this.reading === h ? '' : h)}>${this.reading === h ? 'Close content' : 'Read content · Audited'}</button>` : nothing}
        ${this.manage && this.reading === h ? keyed(h, html`<extension-content-viewer .extension=${r} .contentHash=${h} .pinnedHashes=${active} .comparisonHashes=${r.files.filter((f) => f.stored_count).map((f) => f.content_hash)} canManage inspectOnly></extension-content-viewer>`) : nothing}
      </div>`;
    })}`;
  }
}

export interface Installation extends InstalledExtension {
  id: string;
  source: string;
  reporter?: string;
  owner?: string;
  received_at?: string;
  current: boolean;
  decided_at?: string;
  delivery?: string;
  delivery_at?: string;
  policy_revision_hash?: string;
  revision?: number;
  direct?: string;
  receipt_source?: 'runner' | 'manual' | null;
  load_evidence?: 'linked' | 'none' | 'unavailable';
}
interface EventRow extends Key {
  id: string;
  actor: string;
  created_at: string;
  action: string;
  previous_state: string;
  new_state: string;
  content_hash?: string;
  devices?: string[];
  note: string;
  revision?: number;
  content_scope?: string;
}
interface Seat {
  id: string;
  named_seat: boolean;
  session_count: number;
  first_loaded_at: string;
  last_loaded_at: string;
  version?: string;
  scope?: string;
}
type Evidence =
  Installation | EventRow | Seat | (ExtensionCoverage & { id: string });
export function delivery(row: Installation): string {
  if (row.delivery === 'not_delivered') return 'Write failed';
  if (row.delivery === 'removed') return 'Settings removed';
  if (
    row.decided_at &&
    row.delivery_at &&
    Date.parse(row.delivery_at) < Date.parse(row.decided_at)
  )
    return 'Receipt predates decision';
  if (row.current && row.receipt_source === 'manual')
    return 'Current settings, reported manually';
  return row.current
    ? 'Current settings'
    : row.delivery
      ? 'Stale receipt'
      : 'No receipt';
}

/** Say what is known about use, never inferring it from shared telemetry. */
export function loadEvidence(row: Installation): string {
  if (row.direct) return 'Direct load ' + when(row.direct);
  if (row.load_evidence === 'unavailable')
    return 'Authenticated load evidence unavailable';
  return row.load_state
    ? 'Installed but not loaded at this observation'
    : 'Load unknown';
}
function metadata(r: Installation): unknown {
  const d = r.details;
  return html`${extensionPurpose(r)}
    <small
      >${r.capabilities?.map((c) => c.label).join(', ')} ${d?.invocation}
      ${d?.description_withheld ? 'Description withheld' : ''}</small
    >
    <small
      >${[d?.plugin, d?.marketplace, d?.author, d?.license, d?.modified_at, d?.transport, d?.url_host, d?.command].filter(Boolean).join(' · ')}</small
    >
    ${[d?.homepage_host, d?.repository_host].map((host) => (host ? html`<a href=${'https://' + host} rel="noreferrer" target="_blank">${host}</a> ` : nothing))}
    ${d?.allowed_tools?.length ? html`<small>Tools · ${d.allowed_tools.join(', ')}</small>` : nothing}
    ${d?.hook_events?.length ? html`<small>Hooks · ${d.hook_events.join(', ')}</small>` : nothing}
    ${d?.script_count != null ? html`<small>Scripts · ${d.script_count}</small>` : nothing}
    ${d?.hook_matchers?.map((m) => html`<small>${m.matcher_withheld ? 'Matcher withheld' : m.matcher} · ${m.count} · ${m.commands.map((c) => [c.executable, c.preloop_managed ? 'Preloop' : '', c.script ? 'Script' : '', c.in_project ? 'Project' : ''].filter(Boolean).join(' ')).join(', ')}</small>`)}
    ${bundleSummary(r)}
    ${Object.entries(d?.bundle_names || {}).map(([k, v]) => html`<small>${k} · ${v.join(', ')}</small>`)}`;
}

export function evidenceRow(r: Evidence, session: ConsoleSession): unknown {
  if ('completeness' in r) {
    const reasons = [
      ...r.reasons.map(reasonText),
      ...(collectorTooOld(r.collector_version ?? null)
        ? [COLLECTOR_TOO_OLD]
        : []),
    ];
    return html`<strong>Device …${r.fingerprint.slice(-8)}</strong> ·
      ${r.completeness} · ${r.collector_version || 'Collector unknown'} ·
      ${when(r.reported_at)} ${reportStale(r) ? ' · Stale' : ''}
      ${r.partial_kinds?.join(', ')}
      ${reasons.map((reason) => html`<small>${reason.text} ${reason.step}${reason.command ? html` <code>${reason.command}</code>` : ''}</small>`)}`;
  }
  if ('session_count' in r)
    return html`${r.named_seat ? 'Seat report …' + r.id.slice(-6) : 'Unnamed seat'}
      · ${r.session_count} sessions · ${r.version} ${r.scope}
      <small
        >${when(r.first_loaded_at)} to ${when(r.last_loaded_at)} · Device
        unknown</small
      >`;
  if ('action' in r)
    return html`<strong>${r.actor || 'Former member'}</strong> ·
      ${when(r.created_at)} ${r.revision ? ' · Revision ' + r.revision : ''}
      <small
        ><a href=${inventory + route(r)}>${r.extension_id}</a> ·
        ${agentKindLabel(r.agent_kind)} · ${label(r)}</small
      >
      ${r.action === 'state_changed' ? html`${r.previous_state === 'unapproved' ? 'denied' : r.previous_state || 'unknown'} → ${r.new_state === 'unapproved' ? 'denied' : r.new_state} ${r.content_scope}` : r.action === 'pin_added' ? 'Pinned' : 'Unpinned'}
      ${r.note}<code>${r.content_hash}</code> ${
        r.devices?.length
          ? html`<details>
              <summary>${r.devices.length} affected devices</summary>
              ${r.devices.map((d) => html`<code>${d}</code>`)}
            </details>`
          : nothing
      }`;
  const machine = 'Device …' + r.fingerprint.slice(-8);
  return html`<strong
      >${hasPermission(session.permissions, 'view_device_fleet') ? html`<a href=${deviceHref(r.fingerprint) + '?tab=evidence'}>${machine}</a>` : machine}</strong
    >
    · ${delivery(r)} · ${r.version || 'Version unknown'} ·
    ${SOURCE_LABELS[r.source_kind]}
    <small
      >${r.source} ${r.reporter} · ${r.scope} · ${r.profile_ref} ·
      ${when(r.last_seen_at)} · ${loadEvidence(r)}</small
    >
    ${r.details?.skill_origin ? html`<small>Linked from ${skillOrigin(r.details.skill_origin)}</small>` : nothing}
    ${r.content_hash_status && r.content_hash_status !== 'ok' ? html`<small>Not read. ${readAdvice(r.details?.read_problem || r.content_hash_status)}</small>` : nothing}
    <details>
      <summary>Installation and receipt</summary>
      ${metadata(r)}
      <code
        >${r.content_hash || 'Hash unavailable · ' + r.content_hash_status}</code
      >
      <small
        >First seen ${when(r.first_seen_at)} · Received ${when(r.received_at)} ·
        Enabled ${r.enabled} · Claimed owner ${r.owner || 'unknown'}</small
      >
      <small
        >Decision ${r.revision ?? 'unknown'} ·
        ${r.effective_state?.replace(/_/g, ' ')} · Settings report
        ${when(r.delivery_at)}
        ${r.receipt_source === 'runner' ? '· Reported by the device' : r.receipt_source === 'manual' ? '· Reported by an administrator' : ''}</small
      >
      <code
        >${r.policy_revision_hash} ${r.source_ref_hash}
        ${r.project_ref_hash}</code
      ><code>${r.fingerprint}</code>
    </details>`;
}

@customElement('extension-reports')
export class ExtensionReports extends LitElement {
  static styles = evidenceStyles;
  @property({ attribute: false }) session!: ConsoleSession;
  @property({ attribute: false }) filters: Record<string, string> = {};
  @property() heading = 'Installations';
  @state() private denied = false;
  private data?: Directory<Evidence>;
  private signature = '';
  private dispose?: () => void;
  protected willUpdate(changes: Map<PropertyKey, unknown>): void {
    if (changes.has('session')) {
      this.dispose?.();
      this.data?.pager.disconnect();
      this.data = undefined;
      this.denied = false;
    }
    const signature = JSON.stringify(this.filters);
    if (
      !this.isConnected ||
      this.session.cache.disposed ||
      this.denied ||
      (this.signature === signature && this.data)
    )
      return;
    this.signature = signature;
    this.data?.pager.disconnect();
    this.dispose?.();
    const data = new Directory<Evidence>(
      this,
      this.session,
      path,
      this.filters,
      () => {
        if (data === this.data) this.clear();
      }
    );
    this.data = data;
    this.dispose = this.session.cache.onDispose(() => this.clear());
  }
  private clear(): void {
    this.denied = true;
    invalidate(this.session);
    this.data?.pager.disconnect();
    this.data = undefined;
    this.requestUpdate();
  }
  disconnectedCallback(): void {
    this.dispose?.();
    this.data?.pager.disconnect();
    this.data = undefined;
    super.disconnectedCallback();
  }
  render(): unknown {
    if (!this.data || this.denied) return html`<p>Reports unavailable.</p>`;
    const d = this.data;
    return html`<h2>
        ${this.heading}
        ${d.totals?.matched ? html`<small>${d.pager.rows.length} of ${d.totals.matched}</small>` : nothing}
      </h2>
      ${d.render(
        this.heading,
        [],
        (r): ConsoleRow => ({
          id: r.id,
          name: r.id,
          href: '',
          facts: [],
          content: html`<div class="extension-report">
            ${evidenceRow(r, this.session)}
          </div>`,
        }),
        () => {},
        'No matching reports.',
        true
      )}`;
  }
}
