import '../../../components/page-filters';
import { pageFrameStyles } from '../../../styles/page-frame';
import { pinControl, readPinOptions } from '../../../components/pin-view';
import {
  consoleSessionReady,
  consoleSessionResolving,
  currentConsoleSession,
  type ConsoleSession,
} from '../../../console-session';
import { type ExportEvidence } from '../../../components/export-evidence';
import '../../../components/export-evidence';
import { recordRead, recordStyles, badge } from '../record-list';
import { REST_API_PREFIX } from '../../../api-path';
import { formatCount, formatCountExact } from '../../../utils/count-format';
import { ConsoleStatus } from '../../../controllers/console-status';
import { tableScrollStyles } from '../../../styles/table-scroll';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { formatUTCDateTime, parseUtc } from '../../../utils/date';
import { relativeTime } from '../../../utils/relative-time';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '../../../components/view-header.ts';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import { getUserProfile, hasPermission } from '../../../api';
import {
  createLegalHold,
  createPeriodExport,
  getAuditChainStatus,
  getRetentionSettings,
  listAuditChainCheckpoints,
  listLegalHolds,
  listSigningKeys,
  previewRetentionPurge,
  releaseLegalHold,
  rotateSigningKey,
  updateRetentionSettings,
  verifyAuditChain,
  type ChainCheckpoint,
  type ChainStatus,
  type ChainVerifyResult,
  type LegalHold,
  type PurgePreview,
  type RetentionSettings,
  type SigningKeyList,
} from '../../../records-api';
import { consoleDialogStyles } from '../../../styles/console-dialog';
import '../../../table/table-pagination';
import '../../../components/collapsible-section';
import consoleStyles from '../../../styles/console-styles.css?inline';
import {
  CHAIN_HONESTY,
  DEFAULT_VERIFY_ROWS,
  HOLD_DOES,
  HOLD_DOES_NOT,
  MAX_EXPORT_DAYS,
  MAX_HOLD_REASON,
  MIN_HOLD_REASON,
  OBJECT_LOCK_NOTE,
  clampRetentionDays,
  defaultVerifyRange,
  downloadBlob,
  downloadText,
  evidenceVerifyCommand,
  holdResourceHref,
  isUuid,
  offlineAuditCommand,
  periodDefaultRange,
  retentionDiff,
  retentionRowEditable,
  retentionUpdatePayload,
  truncateMiddle,
  wholeChainRange,
  type VerifyRange,
} from '../../../utils/records-format';

/** Ten checkpoints a page: 50 made Records 6.4 viewports on prod (#1585). */
export const CHECKPOINT_PAGE = 10;
const RESOURCE_TYPES = [
  { value: 'execution', label: 'Flow execution' },
  { value: 'approval', label: 'Approval request' },
  { value: 'evidence_pack', label: 'Evidence pack' },
  { value: 'runtime_session', label: 'Runtime session' },
] as const;

@customElement('records-view')
export class RecordsView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private canAudit = false;
  @state() private canPolicies = false;
  @state() private canManage = false;
  @state() private permissionsReady = false;

  @state() private status: ChainStatus | null = null;
  @state() private statusError: string | null = null;
  @state() private verifyMode: 'recent' | 'whole' | 'custom' = 'recent';
  @state() private rangeStart = '';
  @state() private rangeEnd = '';
  @state() private verifying = false;
  @state() private verdict: ChainVerifyResult | null = null;
  @state() private verifyError: string | null = null;

  @state() private checkpoints: ChainCheckpoint[] = [];
  /**
   * Keyset pages, oldest first: `checkpointAfter[i]` is the seq page i starts
   * after, so Previous is a page already seen. The shared pager labels the
   * direction ("Next" is newer checkpoints).
   */
  @state() private checkpointPage = 0;
  @state() private checkpointPageSize = CHECKPOINT_PAGE;
  @state() private checkpointAfter: Array<number | null> = [0];
  @state() private checkpointsLoading = false;
  @state() private checkpointError = '';

  @state() private keys: SigningKeyList | null = null;
  @state() private keysError: string | null = null;
  @state() private rotating = false;

  @state() private retention: RetentionSettings | null = null;
  @state() private drafts: Record<string, number> = {};
  @state() private retentionError: string | null = null;
  @state() private savingRetention = false;
  @state() private preview: PurgePreview | null = null;
  @state() private previewing = false;

  @state() private holds: LegalHold[] = [];
  @state() private holdsError: string | null = null;
  @state() private showReleased = false;
  @state() private placeOpen = false;
  @state() private placeType = 'execution';
  @state() private placeId = '';
  @state() private placeReason = '';
  @state() private placeError: string | null = null;
  @state() private placing = false;
  @state() private picker: { id: string; label: string }[] = [];
  @state() private releaseTarget: LegalHold | null = null;
  @state() private releaseReason = '';
  @state() private releaseError: string | null = null;
  @state() private releasing = false;

  @state() private exportStart = '';
  @state() private exportEnd = '';
  @state() private exporting = false;
  /** Set when the console opened this dialog from a session (#1088). */
  @state() private exportSession: string | null = null;
  @state() private exportError: string | null = null;
  @state() private exportResult: {
    filename: string;
    sizeBytes: number;
    keyId: string | null;
    signature: string | null;
  } | null = null;

  static styles = [
    recordStyles,
    css`
      .records-page .class-row {
        display: grid;
        grid-template-columns: 39fr 23fr 38fr;
        width: 100%;
        min-height: calc(var(--hit) + 1rem);
        align-items: center;
        text-align: left;
        border: none;
        border-top: 1px solid var(--console-hairline);
        border-radius: 0;
        background: transparent;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        font-size: var(--console-text-body);
        gap: var(--sl-spacing-x-small);
      }
      .class-row.labels {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        border: none;
        min-height: 2.5rem;
      }
      .class-row sl-badge {
        justify-self: start;
      }
      .stroke {
        height: var(--sl-spacing-small);
        background: var(--console-hairline);
        width: 80%;
      }
      #record-controls {
        margin-block: var(--sl-spacing-large);
        scroll-margin-top: 4.5rem;
        container-type: inline-size;
      }
      #record-controls > button {
        margin-bottom: var(--sl-spacing-small);
      }
      #record-controls .section {
        padding: var(--sl-spacing-medium);
        background: var(--console-surface);
        box-shadow: var(--console-card-shadow);
        border-radius: var(--sl-border-radius-large);
      }
      #record-controls sl-dialog sl-select,
      #record-controls sl-dialog sl-input {
        margin-bottom: var(--sl-spacing-small);
      }
      @container (max-width: 900px) {
        #record-controls .styled-table,
        #record-controls .styled-table tbody,
        #record-controls .styled-table tr {
          display: block;
          width: 100%;
        }
        #record-controls .styled-table thead {
          position: absolute;
          overflow: hidden;
          width: 1px;
          height: 1px;
          clip-path: inset(50%);
        }
        #record-controls .styled-table tr {
          border-top: 1px solid var(--console-hairline);
          padding-block: var(--sl-spacing-small);
        }
        #record-controls .styled-table td {
          display: grid;
          grid-template-columns: minmax(0, 1fr);
          padding: var(--sl-spacing-x-small) 0;
          white-space: normal;
          border: 0;
          text-align: left;
          overflow-wrap: anywhere;
          gap: var(--sl-spacing-x-small);
        }
        #record-controls td[data-label] {
          grid-template-columns: 35% minmax(0, 1fr);
          align-items: center;
        }
        #record-controls td[data-label]::before {
          content: attr(data-label);
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        #record-controls td:first-child:not([colspan]) {
          font-weight: 600;
        }
        #record-controls sl-input::part(base),
        #record-controls sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
      @media (max-width: 767px) {
        .class-row.labels {
          display: none;
        }
        .records-page .class-row {
          grid-template-columns: 1fr auto;
          min-height: 5rem;
        }
        .class-row .meta {
          grid-column: 1/-1;
        }
      }
    `,
    tableScrollStyles,
    [
      unsafeCSS(consoleStyles),
      consoleDialogStyles,
      css`
        .jump {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
          margin-bottom: var(--sl-spacing-large);
        }
        .section {
          scroll-margin-top: 72px;
          margin-bottom: var(--sl-spacing-large);
        }
        .facts {
          display: grid;
          grid-template-columns: minmax(9rem, 16rem) 1fr;
        }
        .facts dt,
        .facts dd {
          margin: 0;
          padding: var(--sl-spacing-x-small) 0;
          border-bottom: 1px solid var(--console-hairline);
        }
        .facts dt {
          color: var(--console-meta-color);
          font-size: var(--sl-font-size-small);
        }
        .honesty,
        .note {
          color: var(--console-meta-color);
          font-size: var(--sl-font-size-small);
        }
        .command {
          background: var(--console-page);
          padding: var(--sl-spacing-small);
          overflow-x: auto;
          font-family: var(--sl-font-mono);
          font-size: var(--sl-font-size-small);
        }
        .row-actions {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
          align-items: end;
          margin-top: var(--sl-spacing-medium);
        }
        .danger-gap {
          margin-left: var(--sl-spacing-large);
        }
        .warn {
          color: var(--sl-color-warning-700);
        }
        @media (max-width: 640px) {
          .facts {
            grid-template-columns: 1fr;
          }
          .danger-gap {
            margin-left: 0;
          }
          .row-actions {
            flex-direction: column;
            align-items: stretch;
          }
        }
      `,
    ],
    pageFrameStyles,
  ];

  private session?: ConsoleSession;
  private observer = new AbortController();
  private detach?: () => void;
  @state() private panel = '';
  @state() private query = '';
  @state() private stateFilter = readPinOptions('records').state || '';
  @state() private holdPage = 0;
  @state() private holdTotal?: number;
  @state() private activeTotal?: number;
  @state() private last?: {
    checked_at?: string;
    start_seq?: number;
    end_seq?: number;
  };
  @state() private errors: Record<string, string> = {};
  @state() private invalidDays = '';
  private dirty = false;

  disconnectedCallback(): void {
    this.observer.abort();
    this.detach?.();
    super.disconnectedCallback();
  }

  private read<T>(name: string, url: string, apply: (value: T) => void): void {
    const cache = this.session?.cache;
    if (!cache || cache.disposed) return;
    const read = cache.read<T>(
      {
        resource: 'audit.' + name,
        filters: Object.fromEntries(new URL(url, location.origin).searchParams),
      },
      (signal) => recordRead(url, signal),
      this.observer.signal
    );
    if (read.hit) apply(read.hit.value);
    void read.refresh.then(
      (value) => {
        if (!this.isConnected || cache.disposed) return;
        apply(value);
        this.errors = { ...this.errors, [name]: '' };
      },
      () => {
        if (!this.isConnected || cache.disposed) return;
        this.errors = {
          ...this.errors,
          [name]: read.hit
            ? 'Last updated ' + new Date(read.hit.savedAt).toLocaleTimeString()
            : 'Could not load ' + name,
        };
      }
    );
  }

  private refreshRecords(): void {
    if (this.canAudit) {
      this.read<ChainStatus>('integrity', '/audit/chain/status', (value) => {
        this.status = value;
        if (this.verifyMode !== 'custom') {
          const range =
            this.verifyMode === 'whole'
              ? wholeChainRange(value)
              : defaultVerifyRange(value);
          this.rangeStart = String(range.start);
          this.rangeEnd = String(range.end);
        }
      });
      this.read<SigningKeyList>(
        'keys',
        '/signing/keys',
        (value) => (this.keys = value)
      );
      this.read<NonNullable<typeof this.last>>(
        'verification',
        '/audit/chain/last-verification',
        (value) => (this.last = value)
      );
    }
    if (this.canPolicies) {
      this.read<RetentionSettings>(
        'retention',
        '/retention/settings',
        (value) => {
          if (this.dirty) return;
          this.retention = value;
          this.drafts = Object.fromEntries(
            value.classes.map((row) => [row.record_class, row.days])
          );
        }
      );
      this.read<{ total: number }>(
        'holds',
        '/retention/holds/count',
        (value) => (this.activeTotal = value.total)
      );
    }
  }

  private controlTrigger?: HTMLElement;

  private closePanel(): void {
    this.panel = '';
    if (location.hash)
      history.replaceState(
        history.state,
        '',
        location.pathname + location.search
      );
    this.controlTrigger?.focus();
  }

  private selectPanel(panel: string): void {
    if (
      this.session &&
      (this.session.cache.disposed ||
        (!this.canAudit &&
          ['period-exports', 'signing-keys', 'audit-integrity'].includes(
            panel
          )) ||
        (!this.canPolicies && ['retention', 'legal-holds'].includes(panel)))
    )
      return;
    this.controlTrigger = this.shadowRoot?.activeElement as
      HTMLElement | undefined;
    this.panel = panel;
    if (panel === 'legal-holds') void this.loadHolds();
    if (panel === 'audit-integrity') void this.loadCheckpoints(0);
    if (panel === 'period-exports') {
      this.panel = '';
      void this.renderRoot
        .querySelector<ExportEvidence>('export-evidence')
        ?.open(
          {
            start: this.exportSession
              ? new Date(this.exportStart).toISOString()
              : new Date(Date.now() - 86400000).toISOString(),
            end: this.exportSession
              ? new Date(this.exportEnd).toISOString()
              : new Date().toISOString(),
            ...(this.exportSession ? { session_id: this.exportSession } : {}),
          },
          undefined,
          this.exportSession ?? ''
        );
      return;
    }
    void this.updateComplete.then(() => {
      const controls =
        this.renderRoot.querySelector<HTMLElement>('#record-controls');
      controls?.focus({ preventScroll: true });
      controls?.scrollIntoView({ block: 'start' });
    });
  }

  private renderOverview(): unknown {
    const session = this.session!;
    if (session.cache.disposed || (!this.canAudit && !this.canPolicies))
      return html`<p>
        An admin can grant the required access. <a href="/console">Go back</a>
      </p>`;
    const controls = [
      {
        id: 'audit-integrity',
        name: 'Verification and checkpoints',
        allowed: this.canAudit,
        view: () => this.renderIntegrity(),
      },
      {
        id: 'signing-keys',
        name: 'Signing keys',
        allowed: this.canAudit,
        view: () => this.renderKeys(),
      },
      {
        id: 'retention',
        name: 'Retention',
        allowed: this.canPolicies,
        view: () => this.renderRetention(),
      },
      {
        id: 'legal-holds',
        name: 'Legal holds',
        allowed: this.canPolicies,
        view: () => this.renderHolds(),
      },
    ].filter((c) => c.allowed);
    const selected = controls.find((c) => c.id === this.panel);
    const check = this.last?.checked_at;
    const verified =
      !!check &&
      this.last?.end_seq === this.status?.head_seq &&
      this.last?.start_seq === (this.status?.pruned_below_seq ?? 0) + 1;
    const names: Record<string, string> = {
      audit: 'Audit events',
      approvals: 'Approvals',
      evidence: 'Evidence files',
      runtime_sessions: 'Session records',
      usage: 'Usage',
    };
    const rows = (this.retention?.classes ?? []).map((row) => ({
      name: names[row.record_class] || row.label,
      state:
        row.record_class === 'audit' && verified
          ? 'Verified'
          : row.floored
            ? 'Protected'
            : 'Active',
      detail:
        (row.source === 'subscription_history'
          ? 'Subscription'
          : row.source === 'account'
            ? 'Policy'
            : 'Inherited') +
        ' · ' +
        (row.days < 0 ? 'Unlimited' : row.days + ' days') +
        (row.record_class === 'evidence'
          ? ' · Payload ' + this.retention!.evidence_payload_hours + ' hours'
          : ''),
      panel: 'retention',
    }));
    if (this.canAudit && !this.canPolicies)
      rows.push({
        name: 'Audit events',
        state: verified ? 'Verified' : 'Unchecked',
        detail: this.status ? this.status.sealed_rows + ' sealed' : '',
        panel: 'audit-integrity',
      });
    if (this.canAudit && this.keys)
      rows.push({
        name: 'Signing keys',
        state: this.keys.active_key_id ? 'Active' : 'Unsigned',
        detail: this.keys.keys.length + ' published',
        panel: 'signing-keys',
      });
    const visible = rows.filter(
      (row) =>
        (!this.stateFilter || row.state === this.stateFilter) &&
        [row.name, row.detail]
          .join(' ')
          .toLowerCase()
          .includes(this.query.toLowerCase())
    );
    const loadingRetention =
      this.canPolicies && !this.retention && !this.errors.retention;
    const loadingKeys = this.canAudit && !this.keys && !this.errors.keys;
    const loading = loadingRetention || loadingKeys;
    // Keep independently fetched rows in their own slots so an early key
    // stays in place and retains focus when the retention classes arrive.
    const placeholder = html`<div
      class="class-row"
      aria-hidden="true"
      data-skeleton-row
    >
      <span class="stroke"></span><span class="stroke"></span
      ><span class="stroke"></span>
    </div>`;
    const renderRow = (row: (typeof rows)[number]) =>
      html`<button
        class="class-row"
        @click=${() => this.selectPanel(row.panel)}
      >
        <span>${row.name}</span>
        ${badge(row.state, ['Verified', 'Active'].includes(row.state) ? 'success' : 'neutral')}
        <span class="meta">${row.detail}</span>
      </button>`;
    return html`<view-header
        headerText="Records"
        width="wide"
        description=${verified ? 'The chain verifies through the last checkpoint.' : 'Check record integrity, retention and legal holds.'}
      >
        ${
          this.canAudit
            ? html`<sl-button
                slot="main-column"
                size="small"
                variant="primary"
                ?disabled=${this.verifying || !this.status}
                @click=${() => {
                  this.selectPanel('audit-integrity');
                  void this.verify();
                }}
                >${this.verifying ? 'Verifying…' : 'Verify records'}</sl-button
              >`
            : nothing
        }
      </view-header>
      <div class="records-page">
        <dl class="record-facts">
          ${
            this.canAudit
              ? html`<div>
                  <dt>Last check</dt>
                  <dd>
                    ${check ? relativeTime(check) : this.last ? 'No checks yet' : ' '}
                  </dd>
                </div>`
              : nothing
          }
          ${
            this.canPolicies
              ? html`<div>
                    <dt>Legal holds</dt>
                    <dd>${this.activeTotal ?? ' '}</dd>
                  </div>
                  <div>
                    <dt>Purge window</dt>
                    <dd>
                      ${this.retention ? (this.retention.purge_window_utc || 'Any hour') + ' UTC' : ' '}
                    </dd>
                  </div>
                  <div>
                    <dt>Purge</dt>
                    <dd>
                      ${!this.retention ? ' ' : !this.retention.purge_enabled ? 'Disabled' : this.retention.purge_dry_run ? 'Dry run' : 'Enabled'}
                    </dd>
                  </div>`
              : nothing
          }
        </dl>
        ${Object.entries(this.errors)
          .filter(([, v]) => v)
          .map(
            ([name, value]) =>
              html`<p role="alert">
                ${name === 'retention' ? 'Retention unavailable. ' : ''}${value}
                <button @click=${this.refreshRecords}>Retry</button>
              </p>`
          )}
        <div class="record-grid">
          <div>
            <div class="record-tools page-bar">
              <input
                type="search"
                aria-label="Search records"
                placeholder="Search records"
                .value=${this.query}
                @input=${(e: Event) => (this.query = (e.target as HTMLInputElement).value)}
              />
              <page-filters>
                <select
                  aria-label="Record state"
                  .value=${this.stateFilter}
                  @change=${(e: Event) => (this.stateFilter = (e.target as HTMLSelectElement).value)}
                >
                  <option value="">Any state</option>
                  ${['Active', 'Protected', 'Verified', 'Unsigned', 'Unchecked'].map((s) => html`<option>${s}</option>`)}
                </select>
                ${pinControl('records', { state: this.stateFilter })}
              </page-filters>
              <span class="record-count" role="status" data-skeleton-count
                >${!loading && rows.length ? visible.length + ' of ' + rows.length + ' results' : loading ? html`<span class="pending-count"></span>` : ''}</span
              >
            </div>
            ${
              loading || visible.length
                ? html`<section class="record-table" aria-busy=${loading}>
                    <h2>Record classes</h2>
                    <div class="class-row labels">
                      <span>Record class</span><span>State</span
                      ><span>Details</span>
                    </div>
                    ${loadingRetention ? Object.keys(names).map(() => placeholder) : visible.filter((row) => row.panel !== 'signing-keys').map(renderRow)}
                    ${loadingKeys ? placeholder : visible.filter((row) => row.panel === 'signing-keys').map(renderRow)}
                  </section>`
                : html`<p>
                    No records match.
                    <button
                      @click=${() => {
                        this.query = '';
                        this.stateFilter = '';
                      }}
                    >
                      Clear filters
                    </button>
                  </p>`
            }
          </div>
          <aside>
            <h2>In this account</h2>
            <p>
              A hold delays removal. Downloading a file leaves its retention
              unchanged.
            </p>
            ${check ? html`<div class="meta">Last verified · Sequences ${this.last?.start_seq}–${this.last?.end_seq}</div>` : nothing}
            ${this.canAudit ? html`<button class="link" @click=${() => this.selectPanel('period-exports')}>Export evidence</button>` : nothing}
            ${controls.map((c) => html`<button class="link" @click=${() => this.selectPanel(c.id)}>${c.name}</button>`)}
            ${hasPermission(session.permissions, 'view_runtime_sessions') ? html`<a href="/console/audit/artifacts">Artifacts</a>` : nothing}
          </aside>
        </div>
        ${
          selected
            ? html`<div id="record-controls" tabindex="-1">
                <button @click=${this.closePanel}>Close</button>
                ${this.invalidDays && selected.id === 'retention' ? html`<p role="alert">${this.invalidDays}</p>` : nothing}
                ${selected.view()}
                ${
                  selected.id === 'legal-holds' && this.holdTotal !== undefined
                    ? html`<div class="record-tools">
                        <button
                          ?disabled=${!this.holdPage}
                          @click=${() => {
                            this.holdPage--;
                            void this.loadHolds();
                          }}
                        >
                          Previous
                        </button>
                        <span>${this.holdTotal} holds</span>
                        <button
                          ?disabled=${(this.holdPage + 1) * 50 >= this.holdTotal}
                          @click=${() => {
                            this.holdPage++;
                            void this.loadHolds();
                          }}
                        >
                          Next
                        </button>
                      </div>`
                    : nothing
                }
              </div>`
            : nothing
        }
      </div>
      <export-evidence></export-evidence>`;
  }

  async connectedCallback(): Promise<void> {
    super.connectedCallback();
    const period = periodDefaultRange();
    this.exportStart = period.start;
    this.exportEnd = period.end;
    const params = new URLSearchParams(window.location.search);
    const selectedSession = params.get('runtime_session_id');
    if (selectedSession) {
      this.exportSession = selectedSession;
      const day = /^\d{4}-\d{2}-\d{2}$/;
      if (day.test(params.get('start') || '')) {
        this.exportStart = params.get('start')!;
      }
      if (day.test(params.get('end') || '')) {
        this.exportEnd = params.get('end')!;
      }
    }
    if (params.get('start_seq')) {
      this.verifyMode = 'custom';
      this.rangeStart = params.get('start_seq') || '';
      this.rangeEnd = params.get('end_seq') || '';
    }
    const session = consoleSessionResolving()
      ? await consoleSessionReady()
      : currentConsoleSession();
    if (!this.isConnected) return;
    if (session?.enabled) {
      this.session = session;
      this.observer = new AbortController();
      this.canAudit = hasPermission(session.permissions, 'view_audit_logs');
      this.canPolicies = hasPermission(session.permissions, 'view_policies');
      this.canManage = hasPermission(session.permissions, 'manage_policies');
      this.permissionsReady = true;
      this.detach = session.cache.onDispose(() => {
        this.observer.abort();
        this.holds = [];
        this.keys = null;
        this.retention = null;
        this.status = null;
        this.placeReason = this.releaseReason = this.query = '';
        this.panel = '';
        this.requestUpdate();
      });
      this.refreshRecords();
      this.requestUpdate();
      const panel =
        location.hash.slice(1) ||
        (params.has('start_seq') ? 'audit-integrity' : '');
      if (panel) void this.updateComplete.then(() => this.selectPanel(panel));
      return;
    }
    void this.load();
  }

  /** The hash target does not exist until permissions have loaded and the sections render. */
  private hashScrolled = false;

  protected updated(): void {
    if (this.hashScrolled || !this.permissionsReady) {
      return;
    }
    this.hashScrolled = true;
    const id = window.location.hash.replace(/^#/, '');
    if (id) {
      this.jump(id);
    }
  }

  private onJump = (event: Event): void => {
    const anchor = event.currentTarget as HTMLAnchorElement;
    const id = (anchor.getAttribute('href') || '').replace(/^#/, '');
    event.preventDefault();
    if (!id) {
      return;
    }
    window.history.replaceState(null, '', `#${id}`);
    this.jump(id);
  };

  private jump(id: string): void {
    this.shadowRoot?.getElementById(id)?.scrollIntoView({ block: 'start' });
  }

  private async load(): Promise<void> {
    try {
      const profile = await getUserProfile();
      this.canAudit = hasPermission(profile.permissions, 'view_audit_logs');
      this.canPolicies = hasPermission(profile.permissions, 'view_policies');
      this.canManage = hasPermission(profile.permissions, 'manage_policies');
    } catch {
      this.canAudit = false;
      this.canPolicies = false;
      this.canManage = false;
    }
    this.permissionsReady = true;
    if (this.canAudit) {
      void this.loadStatus();
      void this.loadCheckpoints(0);
      void this.loadKeys();
    }
    if (this.canPolicies) {
      void this.loadRetention();
      void this.loadHolds();
    }
  }

  private async loadStatus(): Promise<void> {
    try {
      this.status = await getAuditChainStatus();
      this.statusError = null;
      if (this.verifyMode !== 'custom' && this.status) {
        const range =
          this.verifyMode === 'whole'
            ? wholeChainRange(this.status)
            : defaultVerifyRange(this.status);
        this.rangeStart = String(range.start);
        this.rangeEnd = String(range.end);
      }
    } catch (err) {
      this.statusError =
        err instanceof Error ? err.message : 'Could not load audit integrity';
    }
  }

  private async loadCheckpoints(pageIndex: number): Promise<void> {
    const after = pageIndex === 0 ? 0 : this.checkpointAfter[pageIndex];
    if (after === null || after === undefined) return;
    this.checkpointsLoading = true;
    this.checkpointError = '';
    try {
      // One row more than the page: it says whether a next page exists, so
      // Next never leads to an empty page.
      const page = await listAuditChainCheckpoints({
        afterSeq: after,
        limit: this.checkpointPageSize + 1,
      });
      const all = Array.isArray(page) ? page : [];
      const hasMore = all.length > this.checkpointPageSize;
      const rows = hasMore ? all.slice(0, this.checkpointPageSize) : all;
      const last = rows[rows.length - 1];
      this.checkpoints = rows;
      this.checkpointPage = pageIndex;
      this.checkpointAfter = [
        ...this.checkpointAfter.slice(0, pageIndex + 1),
        hasMore && last ? last.seq : null,
      ];
    } catch (err) {
      const message =
        err instanceof Error ? err.message : 'Could not load checkpoints';
      if (pageIndex === 0) {
        this.statusError = message;
      } else {
        // The current page stays; the error sits beside the pager.
        this.checkpointError = message;
      }
    } finally {
      this.checkpointsLoading = false;
    }
  }

  private async loadKeys(): Promise<void> {
    try {
      const keys = await listSigningKeys();
      this.keys = keys && Array.isArray(keys.keys) ? keys : null;
      this.keysError = this.keys ? null : 'Signing keys were not returned.';
    } catch (err) {
      this.keysError =
        err instanceof Error ? err.message : 'Could not load signing keys';
    }
  }

  private async loadRetention(): Promise<void> {
    try {
      const settings = await getRetentionSettings();
      if (!settings || !Array.isArray(settings.classes)) {
        this.retentionError = 'Retention settings were not returned.';
        return;
      }
      this.retention = settings;
      this.drafts = Object.fromEntries(
        settings.classes.map((row) => [row.record_class, row.days])
      );
      this.retentionError = null;
    } catch (err) {
      this.retentionError =
        err instanceof Error ? err.message : 'Could not load retention';
    }
  }

  private async loadHolds(): Promise<void> {
    if (this.session) {
      const params = '?active_only=' + !this.showReleased;
      const page = this.holdPage;
      this.read<{ total: number }>(
        'holdCount',
        '/retention/holds/count' + params,
        (result) => {
          if (params === '?active_only=' + !this.showReleased)
            this.holdTotal = result.total;
        }
      );
      this.read<LegalHold[]>(
        'holdPage',
        '/retention/holds' + params + '&limit=50&offset=' + page * 50,
        (rows) => {
          if (
            this.holdPage === page &&
            params === '?active_only=' + !this.showReleased
          )
            this.holds = rows;
        }
      );
      this.refreshRecords();
      return;
    }
    try {
      const rows = await listLegalHolds({
        activeOnly: !this.showReleased,
        limit: 200,
      });
      this.holds = Array.isArray(rows) ? rows : [];
      this.holdsError = null;
    } catch (err) {
      this.holdsError =
        err instanceof Error ? err.message : 'Could not load legal holds';
    }
  }

  private selectedRange(): VerifyRange | null {
    if (!this.status) {
      return null;
    }
    if (this.verifyMode === 'whole') {
      return wholeChainRange(this.status);
    }
    if (this.verifyMode === 'recent') {
      return defaultVerifyRange(this.status);
    }
    const start = Number(this.rangeStart);
    const end = Number(this.rangeEnd);
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1) {
      return null;
    }
    return { start, end };
  }

  private async verify(): Promise<void> {
    const range = this.selectedRange();
    if (!range || range.end < range.start || this.status?.head_seq === 0) {
      this.verifyError = 'Nothing is sealed in this range.';
      return;
    }
    this.verifying = true;
    this.verifyError = null;
    try {
      this.verdict = await verifyAuditChain({
        startSeq: range.start,
        endSeq: range.end,
      });
      if (this.session) {
        this.session.cache.invalidate(
          'audit.verification',
          'audit.events',
          'audit.events.count',
          'home'
        );
        this.refreshRecords();
      }
    } catch (err) {
      this.verdict = null;
      this.verifyError =
        err instanceof Error ? err.message : 'Verification failed';
    } finally {
      this.verifying = false;
    }
  }

  private async rotate(): Promise<void> {
    const ok = await confirmDialog({
      title: 'Rotate signing key',
      message:
        'The current key is retired and stays published. Signatures it already made stay valid. New signatures use the replacement key.',
      detail: this.session
        ? 'Current key · ' + (this.keys?.active_key_id ?? 'Unsigned')
        : 'Invalidating old signatures would revoke records you already exported.',
      confirmLabel: 'Rotate key',
      variant: 'danger',
    });
    if (!ok) {
      return;
    }
    this.rotating = true;
    try {
      const rotation = await rotateSigningKey();
      this.session?.cache.invalidate(
        'audit.keys',
        'audit.integrity',
        'audit.events',
        'home'
      );
      await this.loadKeys();
      await this.loadStatus();
      if (
        this.session &&
        (!rotation.active.key_id ||
          this.keys?.active_key_id !== rotation.active.key_id)
      )
        throw Error('Could not verify yet. Check again.');
      showToast('Signing key rotated. Retired keys stay published.', 'success');
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : 'Could not rotate the key',
        'danger'
      );
    } finally {
      this.rotating = false;
    }
  }

  private setDraft(recordClass: string, raw: string): void {
    if (!this.retention) {
      return;
    }
    const parsed = Number(raw);
    if (this.session) {
      this.preview = null;
      this.dirty = true;
      const drafts = { ...this.drafts, [recordClass]: parsed };
      const values = this.retention.classes
        .filter(retentionRowEditable)
        .map((row) => drafts[row.record_class]);
      this.invalidDays = values.some(
        (v) => !Number.isInteger(v) || v < this.retention!.floor_days
      )
        ? 'Below the minimum for this class.'
        : values.some((v) => v > this.retention!.max_days)
          ? 'Above the maximum for this class.'
          : '';
      this.drafts = drafts;
      return;
    }
    this.drafts = {
      ...this.drafts,
      [recordClass]: clampRetentionDays(
        parsed,
        this.retention.floor_days,
        this.retention.max_days
      ),
    };
  }

  private async saveRetention(): Promise<void> {
    if (!this.retention) {
      return;
    }
    const diff = retentionDiff(this.retention.classes, this.drafts);
    if (diff.length === 0) {
      return;
    }
    if (this.session && (!this.preview || this.invalidDays)) return;
    const lines = diff
      .map((row) => `${row.label}: ${row.from} days to ${row.to} days`)
      .join('\n');
    const ok = await confirmDialog({
      title: 'Save retention',
      message:
        'These day counts become the account policy. A class left out of the save returns to the deployment default.',
      detail: this.session
        ? lines +
          '\n' +
          this.preview?.total +
          ' eligible now outside holds. A later purge may remove these records.'
        : lines,
      confirmLabel: 'Save retention',
      variant: 'danger',
    });
    if (!ok) {
      return;
    }
    this.savingRetention = true;
    try {
      const payload = retentionUpdatePayload(
        this.retention.classes,
        this.drafts
      );
      this.retention = await updateRetentionSettings(payload);
      if (this.session) {
        this.dirty = false;
        this.preview = null;
        this.session.cache.invalidate(
          'audit.retention',
          'audit.events',
          'audit.events.count',
          'audit.group',
          'home'
        );
        await this.loadRetention();
        if (
          this.retentionError ||
          !this.retention.classes.every(
            (row) =>
              !(row.record_class in payload) ||
              row.days === payload[row.record_class]
          )
        )
          throw Error('Could not verify yet. Check again.');
      }
      this.drafts = Object.fromEntries(
        this.retention.classes.map((row) => [row.record_class, row.days])
      );
      showToast('Retention saved.', 'success');
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : 'Could not save retention',
        'danger'
      );
    } finally {
      this.savingRetention = false;
    }
  }

  private async runPreview(): Promise<void> {
    if (this.invalidDays) return;
    this.previewing = true;
    try {
      if (this.session && this.retention) {
        const drafts = this.drafts;
        const result = await recordRead<PurgePreview>(
          '/retention/purge-preview',
          this.observer.signal,
          { classes: retentionUpdatePayload(this.retention.classes, drafts) }
        );
        if (this.drafts === drafts) this.preview = result;
      } else this.preview = await previewRetentionPurge();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : 'Could not preview the purge',
        'danger'
      );
    } finally {
      this.previewing = false;
    }
  }

  private async loadPicker(type: string): Promise<void> {
    this.picker = [];
    if (type !== 'execution' && type !== 'approval') {
      return;
    }
    try {
      const path =
        type === 'execution'
          ? REST_API_PREFIX + '/flows/executions?limit=25'
          : REST_API_PREFIX + '/approval-requests?limit=25';
      const { fetchWithAuth } = await import('../../../api');
      const response = await fetchWithAuth(path);
      if (!response.ok) {
        return;
      }
      const rows = (await response.json()) as Record<string, unknown>[];
      if (!Array.isArray(rows)) {
        return;
      }
      this.picker = rows
        .filter((row) => typeof row.id === 'string')
        .map((row) => ({
          id: String(row.id),
          label:
            type === 'approval'
              ? `${row.tool_name || 'Approval'} · ${row.status || ''} · ${row.id}`
              : `${row.status || 'Execution'} · ${row.start_time || ''} · ${row.id}`,
        }));
    } catch {
      this.picker = [];
    }
  }

  private async placeHold(): Promise<void> {
    const reason = this.placeReason.trim();
    if (!isUuid(this.placeId)) {
      this.placeError = 'Enter a valid resource id.';
      return;
    }
    if (reason.length < MIN_HOLD_REASON) {
      this.placeError = `A reason of at least ${MIN_HOLD_REASON} characters is required.`;
      return;
    }
    this.placing = true;
    this.placeError = null;
    try {
      const placed = await createLegalHold({
        resource_type: this.placeType,
        resource_id: this.placeId.trim(),
        reason,
      });
      if (
        this.session &&
        (!placed.active ||
          placed.resource_id !== this.placeId.trim().toLowerCase() ||
          placed.resource_type !== this.placeType)
      )
        throw Error('Could not verify yet. Check again.');
      this.session?.cache.invalidate(
        'audit.holdPage',
        'audit.holdCount',
        'audit.holds',
        'audit.files',
        'audit.group',
        'audit.events',
        'home'
      );
      this.holdPage = 0;
      this.placeOpen = false;
      this.placeReason = '';
      this.placeId = '';
      showToast('Legal hold placed.', 'success');
      await this.loadHolds();
    } catch (err) {
      this.placeError =
        err instanceof Error ? err.message : 'Could not place the hold';
    } finally {
      this.placing = false;
    }
  }

  private async confirmRelease(): Promise<void> {
    if (!this.releaseTarget) {
      return;
    }
    const reason = this.releaseReason.trim();
    if (reason.length < MIN_HOLD_REASON) {
      this.releaseError = `A reason of at least ${MIN_HOLD_REASON} characters is required.`;
      return;
    }
    this.releasing = true;
    this.releaseError = null;
    try {
      const released = await releaseLegalHold(this.releaseTarget.id, reason);
      if (
        this.session &&
        (released.active !== false ||
          released.id !== this.releaseTarget.id ||
          !released.released_at)
      )
        throw Error('Could not verify yet. Check again.');
      this.session?.cache.invalidate(
        'audit.holdPage',
        'audit.holdCount',
        'audit.holds',
        'audit.files',
        'audit.group',
        'audit.events',
        'home'
      );
      this.holdPage = 0;
      this.releaseTarget = null;
      this.releaseReason = '';
      showToast(
        'Hold released. The purge may remove the record on a later pass.',
        'success'
      );
      await this.loadHolds();
    } catch (err) {
      this.releaseError =
        err instanceof Error ? err.message : 'Could not release the hold';
    } finally {
      this.releasing = false;
    }
  }

  private async exportPeriod(): Promise<void> {
    if (this.exporting) {
      return;
    }
    if (
      !this.exportStart ||
      !this.exportEnd ||
      this.exportEnd <= this.exportStart
    ) {
      this.exportError = 'End must be after start. End is exclusive.';
      return;
    }
    const span =
      (Date.parse(`${this.exportEnd}T00:00:00Z`) -
        Date.parse(`${this.exportStart}T00:00:00Z`)) /
      86400000;
    if (span > MAX_EXPORT_DAYS) {
      this.exportError = `A period export covers at most ${MAX_EXPORT_DAYS} days.`;
      return;
    }
    this.exporting = true;
    this.exportError = null;
    this.exportResult = null;
    try {
      const file = await createPeriodExport(
        this.exportStart,
        this.exportEnd,
        this.exportSession
      );
      downloadBlob(file.blob, file.filename);
      this.exportResult = {
        filename: file.filename,
        sizeBytes: file.sizeBytes,
        keyId: file.headers.signingKeyId,
        signature: file.headers.signature,
      };
    } catch (err) {
      this.exportError = err instanceof Error ? err.message : 'Export failed';
    } finally {
      this.exporting = false;
    }
  }

  /**
   * Records are evidence, so a time here keeps its exact value on the page:
   * relative first like every console time, the exact UTC instant (to the
   * second, zone stated) beside it.
   */
  private stamp(value: string | null | undefined, fallback = '') {
    if (parseUtc(value) === null) return fallback;
    return html`${relativeTime(value)}
      <span class="note">${formatUTCDateTime(value as string)}</span>`;
  }

  private fact(label: string, value: unknown) {
    return html`<dt>${label}</dt>
      <dd>${value ?? 'None'}</dd>`;
  }

  /**
   * A failure on this page is a compliance fact (an export or a legal hold
   * that did not happen), so it is a danger alert that screen readers
   * announce, not a grey footnote.
   */
  private renderError(message: string) {
    return html`<sl-alert
      variant="danger"
      open
      class="records-error"
      data-testid="records-error"
    >
      <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
      ${message}
    </sl-alert>`;
  }

  /** The sections this viewer can see, in page order, for the jump links. */
  private visibleSections(): Array<{ id: string; label: string }> {
    const sections: Array<{ id: string; label: string; show: boolean }> = [
      { id: 'audit-integrity', label: 'Audit integrity', show: this.canAudit },
      { id: 'signing-keys', label: 'Signing keys', show: this.canAudit },
      { id: 'retention', label: 'Retention', show: this.canPolicies },
      { id: 'legal-holds', label: 'Legal holds', show: this.canPolicies },
      { id: 'period-exports', label: 'Period exports', show: this.canAudit },
    ];
    return sections.filter((section) => section.show);
  }

  private renderIntegrity() {
    if (!this.canAudit) {
      return html`<p class="note">
        Audit integrity needs the View Audit Logs permission.
      </p>`;
    }
    const status = this.status;
    const range = this.selectedRange();
    const activeKey = status?.active_key_id || this.keys?.active_key_id || null;
    return html`
      <section id="audit-integrity" class="section content-card">
        <h2>Audit integrity</h2>
        <p class="honesty" data-testid="chain-honesty">${CHAIN_HONESTY}</p>
        ${
          this.statusError
            ? this.renderError(this.statusError)
            : !status
              ? html`<sl-spinner></sl-spinner>`
              : html`<dl class="facts" data-testid="chain-status">
                  ${this.fact('Enabled', status.enabled ? 'Yes' : 'No')}
                  ${this.fact(
                    'Sealed rows',
                    html`<span
                      data-testid="sealed-rows"
                      title=${formatCountExact(status.sealed_rows)}
                      >${formatCount(status.sealed_rows)}</span
                    >`
                  )}
                  ${this.fact(
                    'Unsealed rows',
                    html`${status.unsealed_rows}
                      <span class="note">
                        Seal lag ${status.seal_lag_seconds}s. Sealing is a
                        background pass and this count lags the writes.
                      </span>`
                  )}
                  ${this.fact('Last sealed', this.stamp(status.last_sealed_at, 'Never'))}
                  ${this.fact(
                    'Pruned below',
                    `${status.pruned_below_seq} (retention purge, not tampering)`
                  )}
                  ${this.fact('Checkpoint interval', status.checkpoint_interval)}
                  ${this.fact(
                    'Latest checkpoint',
                    status.latest_checkpoint
                      ? html`seq ${status.latest_checkpoint.seq},
                        ${this.stamp(status.latest_checkpoint.checkpointed_at)},
                        key ${status.latest_checkpoint.signing_key_id || 'none'}`
                      : 'None yet'
                  )}
                </dl>`
        }
        <div class="row-actions">
          <sl-select
            label="Range"
            size="small"
            value=${this.verifyMode}
            @sl-change=${(event: Event) => {
              this.verifyMode = (event.target as HTMLInputElement).value as
                'recent' | 'whole' | 'custom';
              if (this.status && this.verifyMode !== 'custom') {
                const next =
                  this.verifyMode === 'whole'
                    ? wholeChainRange(this.status)
                    : defaultVerifyRange(this.status);
                this.rangeStart = String(next.start);
                this.rangeEnd = String(next.end);
              }
            }}
          >
            <sl-option value="recent"
              >Last ${DEFAULT_VERIFY_ROWS.toLocaleString()} rows</sl-option
            >
            <sl-option value="whole">Whole chain</sl-option>
            <sl-option value="custom">Custom sequence range</sl-option>
          </sl-select>
          <sl-input
            label="Start sequence"
            size="small"
            data-testid="verify-start"
            .value=${this.rangeStart}
            ?disabled=${this.verifyMode !== 'custom'}
            @sl-input=${(event: Event) => {
              this.rangeStart = (event.target as HTMLInputElement).value;
            }}
          ></sl-input>
          <sl-input
            label="End sequence"
            size="small"
            data-testid="verify-end"
            .value=${this.rangeEnd}
            ?disabled=${this.verifyMode !== 'custom'}
            @sl-input=${(event: Event) => {
              this.rangeEnd = (event.target as HTMLInputElement).value;
            }}
          ></sl-input>
          <sl-button
            variant=${this.session ? 'default' : 'primary'}
            data-testid="verify-chain"
            ?loading=${this.verifying}
            @click=${() => this.verify()}
            >Verify chain</sl-button
          >
        </div>
        ${
          this.verifyMode === 'whole'
            ? html`<p class="warn">
                A whole-chain walk can take a long time. The server stops at its
                row limit and marks the result as cut short.
              </p>`
            : nothing
        }
        <p class="note">
          Server-side verification. It asks this deployment what it believes.
          The offline walk below is the one an auditor trusts.
        </p>
        ${this.verifyError ? this.renderError(this.verifyError) : nothing}
        ${
          this.verdict
            ? html`<div data-testid="verify-result">
                <p>
                  <strong
                    >${
                      this.verdict.status === 'ok'
                        ? 'Intact'
                        : this.verdict.status === 'broken'
                          ? 'Broken'
                          : 'Empty'
                    }</strong
                  >
                  checked ${this.verdict.checked_rows} rows, sequences
                  ${this.verdict.start_seq} to ${this.verdict.end_seq}.
                  Checkpoints verified: ${this.verdict.checkpoints_verified}.
                  ${this.verdict.truncated ? 'The range was cut short.' : ''}
                </p>
                ${
                  this.verdict.first_break
                    ? html`<p data-testid="first-break">
                        First break at sequence ${this.verdict.first_break.seq},
                        row ${this.verdict.first_break.row_id || 'unknown'},
                        ${this.verdict.first_break.kind}:
                        ${this.verdict.first_break.detail}
                      </p>`
                    : nothing
                }
                <p class="honesty">${CHAIN_HONESTY}</p>
              </div>`
            : nothing
        }
        <h3>Verify offline</h3>
        <p class="note">
          The CLI recomputes every hash on your machine. Key
          ${activeKey || 'unavailable'}. Download that public key and keep it
          somewhere this deployment cannot write. The command does not take a
          key flag; checkpoints are checked against keys the CLI fetches, so a
          copy you already hold is what an auditor compares.
        </p>
        <pre class="command" data-testid="offline-command">
${offlineAuditCommand(range)}</pre>
        ${
          activeKey && this.keys
            ? html`<sl-button
                size="small"
                data-testid="download-public-key"
                @click=${() => {
                  const key = this.keys?.keys.find(
                    (row) => row.key_id === activeKey
                  );
                  if (key) {
                    downloadText(`${key.key_id}.pub`, key.public_key);
                  }
                }}
                >Download public key</sl-button
              >`
            : nothing
        }
        <h3>Checkpoints</h3>
        <!-- Closed by default: the status above already says whether the
             chain verifies, and the signed rows are evidence a reader opens
             on purpose. Open, the page stays within three viewports (#1585). -->
        <collapsible-section
          class="checkpoint-section"
          heading="checkpoints"
          storage-key="records:checkpoints"
        >
          ${
            this.checkpoints.length === 0
              ? html`<div class="empty-state">No checkpoints yet.</div>`
              : html`<div class="table-scroll">
                  <table class="styled-table">
                    <thead>
                      <tr>
                        <th>Seq</th>
                        <th>Row count</th>
                        <th>Checkpointed at</th>
                        <th>Key id</th>
                        <th>Signature</th>
                      </tr>
                    </thead>
                    <tbody>
                      ${this.checkpoints.map(
                        (row) =>
                          html`<tr>
                            <td>${row.seq}</td>
                            <td data-label="Row count">${row.row_count}</td>
                            <td data-label="Checkpointed">
                              ${this.stamp(row.checkpointed_at)}
                            </td>
                            <td data-label="Key ID">
                              ${row.signing_key_id || 'None'}
                            </td>
                            <td data-label="Signature">
                              ${
                                row.signature
                                  ? html`${truncateMiddle(row.signature)}
                                      <sl-copy-button
                                        value=${row.signature}
                                      ></sl-copy-button>`
                                  : 'None'
                              }
                            </td>
                          </tr>`
                      )}
                    </tbody>
                  </table>
                </div>`
          }
          <table-pagination
            class="checkpoint-pager"
            page-index=${this.checkpointPage}
            page-size=${this.checkpointPageSize}
            .pageSizes=${[10, 25, 50, 100]}
            .total=${null}
            page-rows=${this.checkpoints.length}
            ?has-next=${this.checkpointAfter[this.checkpointPage + 1] != null}
            ?loading=${this.checkpointsLoading}
            noun="checkpoints, oldest first"
            @page-change=${(event: CustomEvent<{ pageIndex: number }>) =>
              void this.loadCheckpoints(event.detail.pageIndex)}
            @page-size-change=${(event: CustomEvent<{ pageSize: number }>) => {
              this.checkpointPageSize = event.detail.pageSize;
              this.checkpointAfter = [0];
              void this.loadCheckpoints(0);
            }}
          ></table-pagination>
        </collapsible-section>
        ${
          this.checkpointError
            ? html`<div data-testid="checkpoint-error">
                ${this.renderError(this.checkpointError)}
              </div>`
            : nothing
        }
      </section>
    `;
  }

  private renderKeys() {
    if (!this.canAudit) {
      return nothing;
    }
    const keys = this.keys?.keys ?? [];
    return html`
      <section id="signing-keys" class="section content-card">
        <h2>Signing keys</h2>
        ${this.keysError ? this.renderError(this.keysError) : nothing}
        ${
          keys.length === 0
            ? html`<div class="empty-state">
                No signing key has been published.
              </div>`
            : html`<div class="table-scroll">
                <table class="styled-table">
                  <thead>
                    <tr>
                      <th>Key id</th>
                      <th>Algorithm</th>
                      <th>Created</th>
                      <th>Status</th>
                      <th>Public half</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${keys.map(
                      (key) =>
                        html`<tr>
                          <td>${key.key_id}</td>
                          <td data-label="Algorithm">${key.algorithm}</td>
                          <td data-label="Created">
                            ${this.stamp(key.created_at, 'Unknown')}
                          </td>
                          <td data-label="Status">
                            ${key.active ? 'Active' : html`Retired ${this.stamp(key.retired_at)}`}
                          </td>
                          <td data-label="Public key">
                            <code>${truncateMiddle(key.public_key, 24)}</code>
                            <sl-copy-button
                              value=${key.public_key}
                            ></sl-copy-button>
                            <sl-button
                              size="small"
                              variant="text"
                              @click=${() => downloadText(`${key.key_id}.pub`, key.public_key)}
                              >Download .pub</sl-button
                            >
                          </td>
                        </tr>`
                    )}
                  </tbody>
                </table>
              </div>`
        }
        ${
          this.canManage
            ? html`<div class="row-actions">
                <sl-button
                  class="danger-gap"
                  variant="danger"
                  outline
                  data-testid="rotate-key"
                  ?loading=${this.rotating}
                  @click=${() => this.rotate()}
                  >Rotate key</sl-button
                >
              </div>`
            : html`<p class="note">
                Rotating a key needs the Change rules permission.
              </p>`
        }
      </section>
    `;
  }

  private renderRetention() {
    if (!this.canPolicies) {
      return html`<p class="note">
        Retention needs the View rules permission.
      </p>`;
    }
    const settings = this.retention;
    const diff = settings ? retentionDiff(settings.classes, this.drafts) : [];
    return html`
      <section id="retention" class="section content-card">
        <h2>Retention</h2>
        ${
          this.retentionError
            ? this.renderError(this.retentionError)
            : !settings
              ? html`<sl-spinner></sl-spinner>`
              : html`
                  <p class="note">
                    Floor ${settings.floor_days} days. Default
                    ${settings.default_days}. Maximum ${settings.max_days}.
                    ${this.session ? 'Preview the proposed purge before saving. Eligibility does not guarantee deletion.' : 'Values below the floor are raised before they are saved.'}
                  </p>
                  <div class="table-scroll">
                    <table class="styled-table">
                      <thead>
                        <tr>
                          <th>Record class</th>
                          <th>Days</th>
                          <th>Source</th>
                          <th>Floored</th>
                        </tr>
                      </thead>
                      <tbody>
                        ${settings.classes.map((row) => {
                          const editable = retentionRowEditable(row);
                          return html`<tr>
                              <td>${row.label}</td>
                              <td data-label="Days">
                                ${
                                  editable
                                    ? html`<sl-input
                                        aria-label="Retention days"
                                        type="number"
                                        size="small"
                                        data-testid=${`retention-${row.record_class}`}
                                        min=${settings.floor_days}
                                        max=${settings.max_days}
                                        .value=${String(
                                          this.drafts[row.record_class] ??
                                            row.days
                                        )}
                                        @sl-change=${(event: Event) =>
                                          this.setDraft(
                                            row.record_class,
                                            (event.target as HTMLInputElement)
                                              .value
                                          )}
                                      ></sl-input>`
                                    : html`<span
                                        >${row.days === -1 ? 'Unlimited' : row.days}</span
                                      >`
                                }
                              </td>
                              <td data-label="Source">${row.source}</td>
                              <td data-label="Floor applied">
                                ${row.floored ? 'Yes' : 'No'}
                              </td>
                            </tr>
                            ${
                              !editable
                                ? html`<tr>
                                    <td colspan="4" class="note">
                                      ${
                                        row.days === -1
                                          ? 'Unlimited because a subscription history promise prevents deletion. This row is read-only.'
                                          : 'This class follows a subscription history promise and cannot be shortened here.'
                                      }
                                    </td>
                                  </tr>`
                                : nothing
                            }`;
                        })}
                      </tbody>
                    </table>
                  </div>
                  ${
                    this.canManage
                      ? html`<div class="row-actions">
                          <sl-button
                            variant=${this.session ? 'default' : 'primary'}
                            data-testid="save-retention"
                            ?disabled=${diff.length === 0 || (!!this.session && (!this.preview || !!this.invalidDays))}
                            ?loading=${this.savingRetention}
                            @click=${() => this.saveRetention()}
                            >Save retention</sl-button
                          >
                        </div>`
                      : html`<p class="note">
                          Saving retention needs the Change rules permission.
                        </p>`
                  }
                  <h3>Purge status</h3>
                  <p class="note">
                    Set by the deployment. This page cannot start a purge.
                  </p>
                  <dl class="facts">
                    ${this.fact('Enabled', settings.purge_enabled ? 'Yes' : 'No')}
                    ${this.fact('Dry run', settings.purge_dry_run ? 'Yes' : 'No')}
                    ${this.fact('UTC window', settings.purge_window_utc || 'Any hour')}
                    ${this.fact(
                      'Evidence payload hours',
                      settings.evidence_payload_hours
                    )}
                  </dl>
                  <sl-button
                    size="small"
                    data-testid="preview-purge"
                    ?loading=${this.previewing}
                    @click=${() => this.runPreview()}
                    >Preview purge</sl-button
                  >
                  ${
                    this.preview
                      ? html`<div class="table-scroll">
                          <table
                            class="styled-table"
                            data-testid="purge-preview"
                          >
                            <thead>
                              <tr>
                                <th>Class</th>
                                <th>Cutoff</th>
                                <th>Purgeable</th>
                                ${this.session ? html`<th>Oldest eligible record</th>` : nothing}
                              </tr>
                            </thead>
                            <tbody>
                              ${this.preview.classes.map(
                                (row) =>
                                  html`<tr>
                                    <td>${row.label}</td>
                                    <td data-label="Cutoff">
                                      ${row.cutoff || 'None'}
                                    </td>
                                    <td data-label="Eligible">
                                      ${row.purgeable}
                                    </td>
                                    ${this.session ? html`<td data-label="Oldest">${(row as { oldest?: string }).oldest ?? 'None'}</td>` : nothing}
                                  </tr>`
                              )}
                            </tbody>
                          </table>
                        </div>`
                      : nothing
                  }
                `
        }
      </section>
    `;
  }

  private renderHolds() {
    if (!this.canPolicies) {
      return nothing;
    }
    return html`
      <section id="legal-holds" class="section content-card">
        <h2>Legal holds</h2>
        ${this.session ? html`<p class="note">A legal hold keeps the selected record past its retention period. It cannot restore expired files or prevent a storage administrator from deleting them.</p>` : html`<p class="note">${HOLD_DOES} ${HOLD_DOES_NOT} ${OBJECT_LOCK_NOTE}</p>`}
        <div class="row-actions">
          ${
            this.canManage
              ? html`<sl-button
                  variant=${this.session ? 'default' : 'primary'}
                  data-testid="open-place-hold"
                  @click=${() => {
                    this.placeOpen = true;
                    this.placeError = null;
                    void this.loadPicker(this.placeType);
                  }}
                  >Place hold</sl-button
                >`
              : html`<p class="note">
                  Placing or releasing a hold needs the Change rules permission.
                </p>`
          }
          <sl-checkbox
            ?checked=${this.showReleased}
            @sl-change=${(event: Event) => {
              this.holdPage = 0;
              this.showReleased = (event.target as HTMLInputElement).checked;
              void this.loadHolds();
            }}
            >Show released</sl-checkbox
          >
        </div>
        ${this.holdsError ? this.renderError(this.holdsError) : nothing}
        ${
          this.holds.length === 0
            ? html`<div class="empty-state" data-testid="holds-empty">
                No legal holds.
                ${this.session ? nothing : html`${HOLD_DOES} ${HOLD_DOES_NOT}`}
              </div>`
            : html`<div class="table-scroll">
                <table class="styled-table" data-testid="holds-table">
                  <thead>
                    <tr>
                      <th>Resource</th>
                      <th>Id</th>
                      <th>Reason</th>
                      <th>Placed by</th>
                      <th>Placed at</th>
                      <th>Released</th>
                      <th>Status</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    ${this.holds.map((hold) => {
                      const href = holdResourceHref(
                        hold.resource_type,
                        hold.resource_id
                      );
                      return html`<tr>
                        <td>${hold.resource_type}</td>
                        <td data-label="ID">
                          ${
                            href
                              ? html`<a href=${href}>${hold.resource_id}</a>`
                              : html`<span
                                  >${hold.resource_id}
                                  <span class="note"
                                    >Evidence packs open from the execution that
                                    produced them.</span
                                  ></span
                                >`
                          }
                        </td>
                        <td data-label="Reason">${hold.reason}</td>
                        <td data-label="Placed by">
                          ${hold.placed_by_user_id || 'Unknown'}
                        </td>
                        <td data-label="Placed at">
                          ${this.stamp(hold.placed_at, 'Unknown')}
                        </td>
                        <td data-label="Released">
                          ${
                            hold.released_at
                              ? html`${this.stamp(hold.released_at)} by
                                ${hold.released_by_user_id || 'unknown'}`
                              : 'Still in force'
                          }
                        </td>
                        <td data-label="Status">
                          ${hold.active ? 'Active' : 'Released'}
                        </td>
                        <td>
                          ${
                            hold.active && this.canManage
                              ? html`<sl-button
                                  size="small"
                                  variant="danger"
                                  outline
                                  data-testid=${`release-${hold.id}`}
                                  @click=${() => {
                                    this.releaseTarget = hold;
                                    this.releaseReason = '';
                                    this.releaseError = null;
                                  }}
                                  >Release</sl-button
                                >`
                              : nothing
                          }
                        </td>
                      </tr>`;
                    })}
                  </tbody>
                </table>
              </div>`
        }
        <sl-dialog
          label="Place legal hold"
          ?open=${this.placeOpen}
          @sl-after-hide=${(event: Event) => {
            // A nested sl-select closing its listbox bubbles sl-after-hide
            // too; only the dialog's own hide closes the dialog (#2587).
            if (event.target !== event.currentTarget) return;
            this.placeOpen = false;
          }}
        >
          ${this.session ? nothing : html`<p>${HOLD_DOES} ${HOLD_DOES_NOT}</p>`}
          ${this.session ? html`<p>Protects ${({ execution: 'the execution and its evidence', approval: 'the selected approval', evidence_pack: 'the selected evidence pack', runtime_session: 'the session and its retained files' } as Record<string, string>)[this.placeType]}. Audit and usage records keep their own periods. Expired bytes cannot be restored.</p>` : nothing}
          <sl-select
            label="Resource type"
            value=${this.placeType}
            @sl-change=${(event: Event) => {
              this.placeType = (event.target as HTMLInputElement).value;
              this.placeId = '';
              void this.loadPicker(this.placeType);
            }}
          >
            ${RESOURCE_TYPES.map(
              (type) =>
                html`<sl-option value=${type.value}>${type.label}</sl-option>`
            )}
          </sl-select>
          ${
            this.picker.length
              ? html`<sl-select
                  label="Recent records"
                  placeholder="Choose one, or paste an id below"
                  @sl-change=${(event: Event) => {
                    this.placeId = (event.target as HTMLInputElement).value;
                  }}
                >
                  ${this.picker.map(
                    (row) =>
                      html`<sl-option value=${row.id}>${row.label}</sl-option>`
                  )}
                </sl-select>`
              : nothing
          }
          <sl-input
            label="Resource id"
            data-testid="place-resource-id"
            .value=${this.placeId}
            @sl-input=${(event: Event) => {
              this.placeId = (event.target as HTMLInputElement).value;
            }}
          ></sl-input>
          <sl-textarea
            label="Reason"
            data-testid="place-reason"
            maxlength=${MAX_HOLD_REASON}
            help-text=${`At least ${MIN_HOLD_REASON} characters.`}
            .value=${this.placeReason}
            @sl-input=${(event: Event) => {
              this.placeReason = (event.target as HTMLInputElement).value;
            }}
          ></sl-textarea>
          ${this.placeError ? this.renderError(this.placeError) : nothing}
          <sl-button slot="footer" @click=${() => (this.placeOpen = false)}
            >Cancel</sl-button
          >
          <sl-button
            slot="footer"
            variant="primary"
            data-testid="confirm-place-hold"
            ?loading=${this.placing}
            @click=${() => this.placeHold()}
            >Place hold</sl-button
          >
        </sl-dialog>
        <sl-dialog
          label="Release legal hold"
          ?open=${this.releaseTarget !== null}
          @sl-after-hide=${(event: Event) => {
            if (event.target !== event.currentTarget) return;
            if (!this.releasing) this.releaseTarget = null;
          }}
        >
          <p>
            Releasing the hold lets the next purge remove this record if it is
            past retention. The ciphertext can expire again. The reason is
            written to the audit log. A second hold on the same bytes, for
            example a pack hold beside an execution hold, stays in force.
          </p>
          <sl-textarea
            label="Reason"
            data-testid="release-reason"
            .value=${this.releaseReason}
            @sl-input=${(event: Event) => {
              this.releaseReason = (event.target as HTMLInputElement).value;
            }}
          ></sl-textarea>
          ${this.releaseError ? this.renderError(this.releaseError) : nothing}
          <sl-button slot="footer" @click=${() => (this.releaseTarget = null)}
            >Cancel</sl-button
          >
          <sl-button
            slot="footer"
            variant="danger"
            outline
            data-testid="confirm-release-hold"
            ?loading=${this.releasing}
            @click=${() => this.confirmRelease()}
            >Release hold</sl-button
          >
        </sl-dialog>
      </section>
    `;
  }

  private renderExports() {
    if (!this.canAudit) {
      return nothing;
    }
    const result = this.exportResult;
    return html`
      <section id="period-exports" class="section content-card">
        <h2>Period exports</h2>
        <p class="note">
          Start is inclusive and end is exclusive, so consecutive periods do not
          overlap. The archive is signed when it is built. A long export shows a
          spinner and is not started again. Session artifacts created in the
          period (transcripts, screenshots, files) are included with a sha256
          each and an A2A manifest at <code>artifacts/manifest.json</code>.
        </p>
        ${
          this.exportSession
            ? html`<sl-alert
                variant="primary"
                open
                data-testid="export-session-filter"
              >
                <sl-icon slot="icon" name="funnel"></sl-icon>
                Artifacts limited to session
                <code>${truncateMiddle(this.exportSession)}</code>. Audit rows,
                approvals, receipts and holds still cover the whole period.
                <sl-button
                  size="small"
                  variant="text"
                  data-testid="export-session-clear"
                  @click=${() => {
                    this.exportSession = null;
                  }}
                  >Include every session</sl-button
                >
              </sl-alert>`
            : nothing
        }
        <div class="row-actions">
          <label
            >Start
            <input
              type="date"
              data-testid="export-start"
              .value=${this.exportStart}
              @change=${(event: Event) => {
                this.exportStart = (event.target as HTMLInputElement).value;
              }}
          /></label>
          <label
            >End
            <input
              type="date"
              data-testid="export-end"
              .value=${this.exportEnd}
              @change=${(event: Event) => {
                this.exportEnd = (event.target as HTMLInputElement).value;
              }}
          /></label>
          <sl-button
            variant="primary"
            data-testid="export-period"
            ?loading=${this.exporting}
            ?disabled=${this.exporting}
            @click=${() => this.exportPeriod()}
            >Export</sl-button
          >
        </div>
        ${this.exportError ? this.renderError(this.exportError) : nothing}
        ${
          result
            ? html`<div data-testid="export-result">
                <p>
                  Downloaded ${result.filename} (${result.sizeBytes} bytes).
                  Signing key ${result.keyId || 'none'}.
                  ${
                    result.signature
                      ? html`Signature ${truncateMiddle(result.signature)}.`
                      : html`No signature header was returned.`
                  }
                </p>
                <pre class="command">
${evidenceVerifyCommand(result.filename, result.keyId)}</pre>
              </div>`
            : nothing
        }
      </section>
    `;
  }

  render() {
    if (this.session) return this.renderOverview();
    if (!this.permissionsReady) {
      return html`<sl-spinner></sl-spinner>`;
    }
    return html`
      <view-header
        headerText="Records"
        description="Audit integrity, signing keys, retention, legal holds, and signed period exports."
        width="wide"
      ></view-header>
      <div class="column-layout wide">
        <div class="main-column">
          ${
            // Only sections this viewer can see: a link to a section that is
            // not rendered does nothing.
            this.visibleSections().length > 1
              ? html`<nav class="jump" aria-label="Sections">
                  ${this.visibleSections().map(
                    (section) =>
                      html`<a href="#${section.id}" @click=${this.onJump}
                        >${section.label}</a
                      >`
                  )}
                </nav>`
              : nothing
          }
          ${this.renderIntegrity()} ${this.renderKeys()}
          ${this.renderRetention()} ${this.renderHolds()}
          ${this.renderExports()}
        </div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'records-view': RecordsView;
  }
}
