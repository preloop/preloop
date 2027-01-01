import { visibleLine, visibleText } from '../../utils/visible-text';
import { disclose } from '../../console-motion';
import { ActivityRefresh, isAgentActivity } from '../../utils/activity-refresh';
import {
  ClassicPrices,
  priceAdviceStyles,
} from '../../controllers/classic-prices';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../console-session';
import {
  setBulkExtensionApproval,
  type ExtensionKey,
} from '../../extension-inventory-api';
import { inventoryLimitation } from '../../device-fleet-api';
import type { PreparedExtensionAttentionItem } from '../../utils/attention-extension';
import type { DeliveryReportAttention } from '../../delivery-reports-api';
import { decideMCPFinding, type MCPFinding } from '../../mcp-findings-api';
import { ConsoleStatus } from '../../controllers/console-status';
import { tableScrollStyles } from '../../styles/table-scroll';
import { formatUsd, formatUsdExact } from '../../utils/money';
import { recoverStaleBuild } from '../../utils/stale-build';
import { css, html, nothing, unsafeCSS } from 'lit';
import {
  unifiedInboxChosen,
  unifiedInboxKnownOff,
} from '../../console-inbox-item';
import { customElement, state } from 'lit/decorators.js';
import { isNewConsole } from '../../utils/console-preferences';
import { repeat } from 'lit/directives/repeat.js';

import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '../../components/argument-changes';
import '../../components/attribution-line.ts';
import '../../components/budget-limits-dialog.ts';
import '../../components/spend-outlier-settings-dialog.ts';
import '../../components/route-loading';
import '../../components/view-header.ts';
import '../../components/policy-proposals';
import { keyed } from 'lit/directives/keyed.js';
import {
  proposalPrefix,
  receipt,
} from '../../components/rule-proposal-summary';
import type { PolicyProposal } from '../../policy-proposals-api';

import {
  AuthedElement,
  APPROVAL_DECIDED,
  approveRequest,
  declineRequest,
  dismissAttentionItem,
  getApprovalRequest,
  getFeatures,
  getUserProfile,
  hasPermission,
  removeAccountAgent,
  restoreAttentionItem,
  type AttentionDismissal,
  type BudgetPolicy,
  type UserPermissions,
} from '../../api';
import {
  confirmDialog,
  confirmWithReason,
  showToast,
} from '../../components/confirm-dialog';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import consoleStyles from '../../styles/console-styles.css?inline';
import type {
  AccountGatewayUsageSummaryResponse,
  GatewayUsageSearchResultItem,
  ManagedAgentSummary,
  RuntimeSessionSummary,
} from '../../types';
import {
  ATTENTION_KIND_META,
  ATTENTION_KIND_ORDER,
  answeredItemId,
  answerProvenance,
  attentionKindChipLabel,
  deriveAttentionItems,
  errorHeadline,
  groupAttentionItems,
  type AttentionApproval,
  type AttentionFlowExecution,
  type AttentionInputs,
  type AttentionItem,
  type AttentionKind,
  type AttentionPriceOverride,
  type DismissedAttentionItem,
  type NeedsYouAnsweredRow,
  type NeedsYouLane,
  type NeedsYouSection,
} from '../../utils/attention';
import type { SpendOutlierFinding } from '../../spend-outliers-api';
import { confirmAgentRemoval } from '../../components/agent-remove-dialog';
import { loadAttentionInputs } from '../../utils/attention-data';
import {
  POLICY_NOTICE_HREF,
  type AttentionClassifierStatus,
  type AttentionPolicyBlock,
  type AttentionPolicyNotice,
} from '../../utils/attention-policy';
import { publishAttentionSummary } from '../../utils/attention-summary';
import {
  formatFutureRelativeTime,
  formatLocalDateTime,
  formatRelativeTime,
  parseUTCDate,
} from '../../utils/date';
import { renderFailureCategoryChip } from '../../utils/failure-category';
import {
  executionSubjectCss,
  renderExecutionSubject,
} from '../../utils/execution-subject';

/** Rows in a section this small are open on arrival; longer lists start shut. */
const AUTO_EXPAND_MAX_ROWS = 3;

/** The Attention link Cost's Spend settings menu uses for outlier alerts. */
const SPEND_OUTLIERS_HASH = '#spend-outliers';

/** Long enough to notice after a jump, short enough not to look like state. */
const HIGHLIGHT_MS = 2400;

const DISMISS_REASON_LABELS: Record<string, string> = {
  expected: 'Expected',
  snoozed: 'Snoozed',
  fixed: 'Marked fixed',
};

/**
 * One page for everything waiting on a human or degraded right now. The
 * Overview shows the first five of exactly this list; this view is where the
 * count in the hero metric leads.
 *
 * Every row can be opened to show the evidence behind it (which runs failed,
 * which models have no price) and dismissed with a reason. A dismissal is
 * pinned to a fingerprint, so the item comes back by itself when the situation
 * changes rather than staying hidden forever.
 */
@customElement('attention-view')
export class AttentionView extends AuthedElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private loading = true;
  @state() private approvals: AttentionApproval[] = [];
  @state() private approvalsReady = false;
  @state() private answeredItems: AttentionApproval[] = [];
  private resolvedApprovalIds = new Set<string>();
  private resolvedPolicyIds = new Set<string>();
  @state() private agents: ManagedAgentSummary[] = [];
  @state() private sessions: RuntimeSessionSummary[] = [];
  @state() private executions: AttentionFlowExecution[] = [];
  @state() private gatewayFailures: GatewayUsageSearchResultItem[] = [];
  @state() private budgetPolicies: BudgetPolicy[] = [];
  @state() private priceOverrides: AttentionPriceOverride[] = [];
  @state() private mcpFindingsEnabled = false;
  @state() private mcpFindings: MCPFinding[] = [];
  @state() private approvingBaselineExtensions = false;
  @state() private extensionItems: PreparedExtensionAttentionItem[] = [];
  @state() private deliveryReports: DeliveryReportAttention[] = [];
  @state() private proposalSearch = '';
  @state() private proposalReceipt?: PolicyProposal;
  @state() private policyProposals: AttentionInputs['policyProposals'] = [];
  @state() private policyNotices: AttentionPolicyNotice[] = [];
  @state() private classifierStatus: AttentionClassifierStatus[] = [];
  @state() private policyBlocks: AttentionPolicyBlock[] = [];
  @state() private spendOutliers: SpendOutlierFinding[] = [];
  /** The flow governor's holds (#2542); null when it could not be read. */
  @state() private flowGovernor: AttentionInputs['flowGovernor'] = null;
  @state() private sessionSummaries: AttentionInputs['sessionSummaries'] = null;
  @state() private showSpendSettings = false;

  @state() private usageSummary: AccountGatewayUsageSummaryResponse | null =
    null;
  @state() private dismissals: AttentionDismissal[] = [];
  /** False on a server without the endpoint: no dismiss controls at all. */
  @state() private dismissalsSupported = false;
  /**
   * `null` when RBAC is off (the permission helpers then allow everything);
   * an allow-list otherwise. Writing a dismissal needs `manage_agents`.
   */
  @state() private permissions: UserPermissions = null;
  @state() private permissionsReady = false;
  @state() private permissionsLoading = false;
  @state() private permissionsError: string | null = null;
  private permissionsRequest: Promise<void> | null = null;
  private permissionsGeneration = 0;
  @state() private lastUpdatedAt: string | null = null;
  @state() private billingEnabled = false;
  @state() private showLimitsDialog = false;
  @state() private showDismissed = false;
  @state() private highlightedId: string | null = null;
  @state() private busyItemId: string | null = null;
  @state() private dismissError: string | null = null;
  /** Explicit open/close per row; sections of 3 or fewer default to open. */
  @state() private rowOverrides: Record<string, boolean> = {};

  private unsubscribeRealtime?: () => void;
  private highlightTimer: number | null = null;
  private handledHash: string | null = null;

  private readonly prices = new ClassicPrices(
    () => {
      this.requestUpdate();
      publishAttentionSummary(this.items.filter((item) => item.kind !== 'mcp'));
    },
    () => {
      this.usageSummary = null;
      this.requestUpdate();
      publishAttentionSummary(null);
    }
  );

  static styles = [
    priceAdviceStyles,
    tableScrollStyles,
    [
      unsafeCSS(consoleStyles),
      unsafeCSS(executionSubjectCss),
      css`
        /* "Needs you": lanes inside one card, same rows as every section. */
        .needs-you-lane + .needs-you-lane {
          border-top: 1px solid var(--console-hairline);
          margin-top: var(--sl-spacing-small);
          padding-top: var(--sl-spacing-small);
        }
        .lane-title {
          align-items: center;
          color: var(--console-meta-color);
          display: flex;
          font-size: var(--sl-font-size-small);
          font-weight: var(--sl-font-weight-semibold);
          gap: var(--sl-spacing-x-small);
        }
        .lane-more {
          margin: var(--sl-spacing-2x-small) 0 0;
        }
        .human-context {
          display: block;
        }
        /* The agent's words: quiet and set apart, never styled as an ask. */
        .agent-brief {
          border-left: 2px solid var(--console-hairline);
          color: var(--console-meta-color);
          display: flex;
          flex-direction: column;
          font-size: var(--sl-font-size-small);
          margin-top: var(--sl-spacing-2x-small);
          padding-left: var(--sl-spacing-small);
        }
        .agent-brief-label {
          font-size: var(--sl-font-size-x-small);
          text-transform: uppercase;
        }
        .human-options,
        .human-answer {
          align-items: center;
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-x-small);
          margin-top: var(--sl-spacing-x-small);
        }
        .human-answer {
          align-items: flex-end;
          flex-wrap: nowrap;
        }
        .human-answer-input {
          flex: 1 1 16rem;
          max-width: 28rem;
        }
        .suggested-label {
          color: var(--console-meta-color);
          font-size: var(--sl-font-size-x-small);
          margin-left: var(--sl-spacing-2x-small);
        }
        .recorded-answer {
          font-size: var(--sl-font-size-small);
          margin-top: var(--sl-spacing-x-small);
        }

        :host {
          display: block;
        }

        .chip-strip {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-x-small);
          margin-bottom: var(--sl-spacing-large);
        }

        /* Scoped to the strip: as a bare .chip it also boxed the category
           chips inside the evidence rows, which follow the borderless chip
           recipe (U-14). */
        .chip-strip .chip {
          align-items: center;
          background: var(--console-surface);
          border: 1px solid var(--console-hairline);
          border-radius: var(--sl-border-radius-pill);
          color: var(--sl-color-neutral-800);
          cursor: pointer;
          display: inline-flex;
          font-size: var(--sl-font-size-small);
          font-variant-numeric: tabular-nums;
          gap: var(--sl-spacing-2x-small);
          padding: var(--sl-spacing-2x-small) var(--sl-spacing-small);
        }

        .chip-strip .chip sl-icon {
          color: var(--console-meta-color);
        }

        .sections {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-large);
        }

        .section-title {
          align-items: center;
          display: flex;
          font-weight: 600;
          gap: var(--sl-spacing-2x-small);
        }

        .attention-row {
          border-radius: var(--sl-border-radius-medium);
          padding: var(--sl-spacing-x-small) 0;
        }

        .attention-row + .attention-row {
          border-top: 1px solid var(--console-hairline);
        }

        /* A jump from the Overview strip has to land somewhere visible. The tint
         fades out on its own: it says "here", it is not a state. */
        .attention-row.highlighted {
          animation: row-highlight ${unsafeCSS(HIGHLIGHT_MS)}ms ease-out;
        }

        @keyframes row-highlight {
          0% {
            background: color-mix(
              in srgb,
              var(--sl-color-primary-500) 18%,
              transparent
            );
          }
          100% {
            background: transparent;
          }
        }

        @media (prefers-reduced-motion: reduce) {
          .attention-row.highlighted {
            animation: none;
            background: color-mix(
              in srgb,
              var(--sl-color-primary-500) 12%,
              transparent
            );
          }
        }

        .row-head {
          align-items: center;
          display: flex;
          gap: var(--sl-spacing-small);
        }

        .row-toggle {
          align-items: center;
          background: none;
          border: none;
          color: var(--console-meta-color);
          cursor: pointer;
          display: flex;
          flex-shrink: 0;
          padding: 2px;
        }

        .row-toggle sl-icon {
          transition: transform 0.15s ease;
        }

        .row-toggle[aria-expanded='true'] sl-icon {
          transform: rotate(90deg);
        }

        .row-spacer {
          flex-shrink: 0;
          width: 20px;
        }

        .severity-dot {
          background: var(--sl-color-warning-600);
          border-radius: 50%;
          flex-shrink: 0;
          height: 8px;
          width: 8px;
        }

        .severity-dot.critical {
          background: var(--sl-color-danger-600);
        }

        /* Low tone: worth naming once, not worth an amber dot. */
        .severity-dot.low {
          background: var(--sl-color-neutral-400);
        }

        .row-evidence pre {
          white-space: pre-wrap;
          overflow-wrap: anywhere;
        }
        .row-body {
          display: flex;
          flex-direction: column;
          gap: 2px;
          min-width: 0;
        }

        .row-title {
          color: var(--sl-color-neutral-900);
          text-decoration: none;
        }

        .row-title:hover {
          text-decoration: underline;
        }

        .row-detail {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
          font-variant-numeric: tabular-nums;
        }

        .row-attribution {
          margin-top: 2px;
        }

        .expiry-chip {
          margin-left: var(--sl-spacing-x-small);
          vertical-align: middle;
        }

        .row-actions {
          align-items: center;
          display: flex;
          gap: var(--sl-spacing-2x-small);
          margin-left: auto;
        }

        .report-proposals a {
          text-decoration: underline;
        }
        .report-proposals li + li {
          margin-top: 8px;
        }
        .row-evidence {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-x-small);
          padding: var(--sl-spacing-x-small) 0 var(--sl-spacing-small) 40px;
        }

        .evidence-line {
          color: var(--sl-color-neutral-700);
          font-size: var(--console-text-meta);
        }

        .evidence-line .mono,
        .evidence-table .mono {
          font-family: var(--sl-font-mono);
          font-size: 12px;
        }

        .policy-notice-excerpt {
          overflow-wrap: anywhere;
          white-space: pre-wrap;
        }

        .evidence-table {
          border-collapse: collapse;
          font-size: var(--console-text-meta);
          table-layout: fixed;
          width: 100%;
        }

        .evidence-table th {
          color: var(--console-meta-color);
          font-weight: 500;
          padding: 2px var(--sl-spacing-x-small) 2px 0;
          text-align: left;
        }

        .evidence-table td {
          color: var(--sl-color-neutral-700);
          font-variant-numeric: tabular-nums;
          overflow: hidden;
          padding: 3px var(--sl-spacing-x-small) 3px 0;
          text-overflow: ellipsis;
          white-space: nowrap;
        }

        .evidence-table td a {
          color: var(--console-link-color);
          text-decoration: none;
        }

        .evidence-table .numeric {
          text-align: right;
        }

        /* The subject is what the reader scans this table for, so it gets the
         body colour while the timings stay in the -700 register. */
        .evidence-table .subject-cell {
          color: var(--console-body-color);
        }

        .runs-table .subject-cell {
          width: 30%;
        }
        .runs-table .started-cell {
          width: 18%;
        }
        .runs-table .duration-cell {
          width: 12%;
        }
        .runs-table .open-cell {
          width: 60px;
        }

        /* The category column takes its width from the subject, which has the
         most to give: a chip needs a fixed amount and a truncated chip says
         nothing. Overflow stays visible so the tooltip's chip is not clipped. */
        .runs-table .category-cell {
          overflow: visible;
          width: 18%;
        }
        .runs-table.has-category .subject-cell {
          width: 22%;
        }
        .runs-table.has-category .started-cell {
          width: 15%;
        }
        .runs-table.has-category .duration-cell {
          width: 10%;
        }

        /* On a phone the five columns collide and every one of them is cut off
         mid-word. Duration and the error text are the ones to drop: the error
         is repeated in full above the table as "most common", and the run is
         one tap away. Subject and when it ran stay, and the subject takes the
         width the other two gave up. */
        @media (max-width: 700px) {
          .runs-table .duration-cell,
          .runs-table .error-cell {
            display: none;
          }
          .runs-table .subject-cell {
            width: 58%;
          }
          .runs-table .started-cell {
            width: 22%;
          }
          /* The category survives the narrow layout: it is the shortest
           statement of why the run failed, and it is what the error column
           would have said in more words. */
          .runs-table.has-category .subject-cell {
            width: 40%;
          }
          .runs-table.has-category .started-cell {
            width: 20%;
          }
          .runs-table.has-category .category-cell {
            width: 34%;
          }
        }

        /* At 390px even those three columns collide: the category chip is wider
         than 34% of the table and overprints "Open run". Started goes (the
         subject link keeps the exact time in its title), the chip takes the
         width it needs, and Open keeps a column of its own. */
        @media (max-width: 480px) {
          .runs-table.has-category .started-cell {
            display: none;
          }
          .runs-table.has-category .subject-cell {
            width: 38%;
          }
          .runs-table.has-category .category-cell {
            width: 42%;
          }
          .runs-table.has-category .open-cell {
            width: 20%;
          }
          .runs-table.has-category .category-cell sl-badge.chip::part(base) {
            font-size: 11px;
            padding: 1px 6px;
          }
        }

        /* Pricing evidence: the same widths the columns carried inline, now in
         the stylesheet so the phone layout below can change them. */
        .pricing-table td.price-advice {
          white-space: normal;
          overflow-wrap: anywhere;
          padding-bottom: var(--sl-spacing-small);
        }
        .pricing-table .provider-cell {
          width: 18%;
        }
        .pricing-table .requests-cell,
        .pricing-table .tokens-cell {
          width: 12%;
        }
        .pricing-table .last-request-cell {
          width: 16%;
        }
        .pricing-table .price-cell {
          white-space: normal;
          width: 80px;
        }
        .pricing-table .stacked-provider {
          display: none;
        }

        /* On a phone six columns cannot hold six headers, and a fixed table
         lets them overprint each other ("Model" over "Provider"). Tokens and
         the last request go (both are on the model page), the provider moves
         under the alias, and every header clips to its own column. */
        @media (max-width: 700px) {
          .pricing-table .tokens-cell,
          .pricing-table .last-request-cell,
          .pricing-table .provider-cell {
            display: none;
          }
          .pricing-table .model-cell {
            width: 52%;
          }
          .pricing-table .requests-cell {
            width: 22%;
          }
          .pricing-table .price-cell {
            width: 26%;
          }
          .pricing-table .stacked-provider {
            color: var(--console-meta-color);
            display: block;
            font-family: var(--sl-font-sans);
            overflow: hidden;
            text-overflow: ellipsis;
          }
          .pricing-table th {
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
          }
        }

        /* The one filled block allowed inside a card body: a command to copy,
         on the page colour, no border. */
        .evidence-command {
          align-items: center;
          background: var(--console-page);
          border: none;
          border-radius: var(--sl-border-radius-medium);
          display: flex;
          gap: var(--sl-spacing-x-small);
          max-width: 100%;
          overflow: hidden;
          padding: 2px var(--sl-spacing-2x-small) 2px var(--sl-spacing-x-small);
        }

        .evidence-command code {
          font-family: var(--sl-font-mono);
          font-size: 12px;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }

        .evidence-reason {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-2x-small);
        }

        .evidence-actions {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-x-small);
        }

        .dismissed-toggle {
          align-items: center;
          background: none;
          border: none;
          color: var(--sl-color-neutral-700);
          cursor: pointer;
          display: flex;
          font-family: inherit;
          font-size: var(--console-text-card-title);
          font-weight: 600;
          gap: var(--sl-spacing-2x-small);
          padding: 0;
        }

        .dismissed-row {
          align-items: center;
          display: flex;
          gap: var(--sl-spacing-small);
          padding: var(--sl-spacing-x-small) 0;
        }

        .dismissed-row + .dismissed-row {
          border-top: 1px solid var(--console-hairline);
        }

        .all-clear {
          align-items: center;
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-small);
          padding: var(--sl-spacing-2x-large);
          text-align: center;
        }

        .all-clear sl-icon {
          color: var(--sl-color-success-600);
          font-size: 2.5rem;
        }

        .approvals-link {
          margin-right: var(--sl-spacing-small);
        }
        .updated-at {
          color: var(--console-meta-color);
          font-size: var(--sl-font-size-small);
        }

        .loading-container {
          display: flex;
          justify-content: center;
          padding: var(--sl-spacing-2x-large);
        }

        @media (max-width: 640px) {
          .row-head {
            flex-wrap: wrap;
          }

          .row-actions {
            margin-left: 28px;
          }

          .row-evidence {
            padding-left: var(--sl-spacing-x-small);
          }
        }
      `,
    ],
  ];

  /** True once the new console hands this address to the unified Inbox. */
  @state() private unified = false;
  @state() private choosing = false;
  /** Seam for tests, which cannot take a file off the server. */
  importInbox = (): Promise<unknown> => import('./inbox-view');
  @state() private missing?: 'unsaved' | 'failed';

  connectedCallback(): void {
    super.connectedCallback();
    // Discovery links use the same routed review in both console frames.
    if (new URLSearchParams(location.search).get('kind') === 'discoveries') {
      this.choosing = true;
      void this.loadInbox().then((loaded) => {
        if (!this.isConnected) return;
        this.unified = loaded;
        this.choosing = false;
      });
      return;
    }
    if (unifiedInboxKnownOff()) {
      this.startLegacy();
      return;
    }
    // Cold load in the new frame: wait for the frame before any read.
    this.choosing = true;
    void unifiedInboxChosen().then(async (unified) => {
      if (!this.isConnected) return;
      if (unified && !(await this.loadInbox())) return;
      this.choosing = false;
      this.unified = unified;
      if (!unified) this.startLegacy();
    });
  }

  /** Load the Inbox, or say why it is not there: a blank page tells nothing. */
  private async loadInbox(): Promise<boolean> {
    try {
      await this.importInbox();
      return true;
    } catch (error) {
      const outcome = await recoverStaleBuild(error);
      if (outcome !== 'reloading') this.missing = outcome;
      return false;
    }
  }

  private startLegacy(): void {
    // Permissions recover independently when an older analytics wave is held.
    void this.loadPermissions();
    void this.fetchAll();
    this.connectRealtime();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.prices.clear();
    this.usageSummary = null;
    ++this.refreshGeneration;
    ++this.permissionsGeneration;
    this.permissionsRequest = null;
    this.permissionsLoading = false;
    this.permissionsReady = false;
    this.proposalSearch = '';
    this.proposalReceipt = undefined;
    this.policyProposals = [];
    this.resolvedPolicyIds.clear();
    this.permissions = null;
    this.permissionsError = null;
    this.refreshQueued = false;
    this.activity.reset();
    this.heldSummary = undefined;
    this.unsubscribeRealtime?.();
    if (this.highlightTimer !== null) {
      window.clearTimeout(this.highlightTimer);
      this.highlightTimer = null;
    }
  }

  private activity = new ActivityRefresh(() => void this.fetchAll(true));
  /** The last spend summary, which live activity does not renew each time. */
  private heldSummary?: {
    source: unknown;
    value: AccountGatewayUsageSummaryResponse;
  };

  private connectRealtime(): void {
    const scheduleRefresh = this.activity.prompt;
    const onDecision = (): void => {
      if (currentConsoleSession()?.enabled) scheduleRefresh();
    };
    window.addEventListener(APPROVAL_DECIDED, onDecision);
    const unsubscribers = [
      () => window.removeEventListener(APPROVAL_DECIDED, onDecision),
      unifiedWebSocketManager.subscribe('approvals', scheduleRefresh),
      unifiedWebSocketManager.subscribe('managed_agents', (message) => {
        if (isAgentActivity(message)) this.activity.request();
        else scheduleRefresh();
      }),
      unifiedWebSocketManager.subscribe('flow_executions', scheduleRefresh),
      unifiedWebSocketManager.subscribe(
        'gateway_activity',
        this.activity.request
      ),
      unifiedWebSocketManager.subscribe('budget_health', scheduleRefresh),
    ];
    this.unsubscribeRealtime = () => {
      for (const unsubscribe of unsubscribers) {
        unsubscribe();
      }
    };
    void unifiedWebSocketManager.connect();
  }

  private refreshInFlight: Promise<void> | null = null;
  private refreshQueued = false;
  private refreshGeneration = 0;

  private async fetchAll(passive = false): Promise<void> {
    if (this.refreshInFlight) {
      this.refreshQueued = true;
      return this.refreshInFlight;
    }
    this.refreshQueued = false;
    const finish = this.activity.begin();
    const pending = this.performFetchAll(++this.refreshGeneration, passive);
    this.refreshInFlight = pending;
    try {
      await pending;
    } finally {
      finish();
      if (this.refreshInFlight === pending) this.refreshInFlight = null;
      if (this.refreshQueued && this.isConnected) {
        this.refreshQueued = false;
        this.activity.prompt();
      }
    }
  }

  /** Retry permissions separately so a slow analytics wave cannot block recovery. */
  private loadPermissions(): Promise<void> {
    if (this.permissionsRequest) return this.permissionsRequest;
    const generation = ++this.permissionsGeneration;
    this.permissionsLoading = true;
    this.permissionsError = null;
    const request = getUserProfile()
      .then((profile) => {
        if (generation !== this.permissionsGeneration || !this.isConnected)
          return;
        this.permissions = profile?.permissions ?? null;
        this.permissionsReady = true;
      })
      .catch(() => {
        if (generation !== this.permissionsGeneration || !this.isConnected)
          return;
        this.permissionsReady = false;
        this.permissionsError =
          'Could not load your permissions. Retry to enable approval decisions.';
      })
      .finally(() => {
        if (this.permissionsRequest === request) this.permissionsRequest = null;
        if (generation === this.permissionsGeneration)
          this.permissionsLoading = false;
      });
    this.permissionsRequest = request;
    return request;
  }

  private async performFetchAll(
    generation: number,
    passive: boolean
  ): Promise<void> {
    const source = (await consoleSessionReady())?.cache;
    if (generation !== this.refreshGeneration || !this.isConnected) return;
    const priceScope = this.prices.watch();
    const held =
      this.heldSummary?.source === source ? this.heldSummary?.value : undefined;
    const usageSummary = this.activity.totals(passive && !!held)
      ? undefined
      : held;
    // Exactly the same loader the Overview uses, so the hero count and this
    // page can never be computed from differently shaped data.
    const [inputs, features] = await Promise.all([
      loadAttentionInputs({
        prefetched: { usageSummary },
        includeMCPFindings: this.focusedItemId?.startsWith('mcp:'),
        onAnswersLoaded: (answers, dismissals) => {
          // Subsequent refreshes must keep the existing, interactive lane
          // intact until the whole batch is ready.
          if (
            !this.loading ||
            source !== currentConsoleSession()?.cache ||
            generation !== this.refreshGeneration ||
            !this.isConnected
          )
            return;
          this.answeredItems = answers;
          this.dismissals = dismissals;
        },
        onApprovalsLoaded: (approvals) => {
          if (
            generation !== this.refreshGeneration ||
            !this.isConnected ||
            source !== currentConsoleSession()?.cache
          )
            return;
          this.approvals = this.withRecordedAnswers(approvals);
          this.approvalsReady = true;
        },
      }),
      getFeatures().catch(() => null),
      this.loadPermissions(),
    ]);

    if (generation !== this.refreshGeneration || !this.isConnected) return;
    if (source !== currentConsoleSession()?.cache) return;
    // A row answered elsewhere keeps showing the recorded answer until the
    // page is left, instead of vanishing under the person reading it.
    this.approvals = this.withRecordedAnswers(
      (inputs.approvals || []) as AttentionApproval[]
    );
    this.answeredItems = inputs.answeredItems || [];
    this.agents = inputs.agents || [];
    this.sessions = inputs.sessions || [];
    this.executions = (inputs.executions || []) as AttentionFlowExecution[];
    this.gatewayFailures = inputs.gatewayFailures || [];
    this.budgetPolicies = inputs.budgetPolicies || [];
    this.heldSummary = inputs.usageSummary
      ? { source, value: inputs.usageSummary }
      : undefined;
    const summary =
      priceScope() && hasPermission(this.permissions, 'view_cost')
        ? (inputs.usageSummary ?? null)
        : null;
    void this.prices.load(this.permissionsReady ? summary : null);
    this.usageSummary = this.prices.denied ? null : summary;
    this.priceOverrides = inputs.priceOverrides || [];
    this.mcpFindings = inputs.mcpFindings || [];
    this.policyProposals = inputs.policyProposals?.filter(
      (row) => !this.resolvedPolicyIds.has(row.id)
    );
    this.policyNotices = inputs.policyNotices || [];
    this.classifierStatus = inputs.classifierStatus || [];
    this.policyBlocks = inputs.policyBlocks || [];
    this.spendOutliers = inputs.spendOutliers || [];
    this.flowGovernor = inputs.flowGovernor ?? null;
    this.sessionSummaries = inputs.sessionSummaries ?? null;
    this.dismissals = (inputs.dismissals || []) as AttentionDismissal[];
    this.dismissalsSupported = inputs.dismissalsSupported;
    this.billingEnabled = features?.features?.billing === true;
    this.mcpFindingsEnabled = features?.features?.mcp_findings === true;

    this.extensionItems = inputs.extensionItems || [];
    this.deliveryReports = inputs.deliveryReports || [];
    this.lastUpdatedAt = new Date().toISOString();
    this.loading = false;
    // The header's bell has no budget for these nine requests; it states the
    // counts this page just derived.
    publishAttentionSummary(this.items.filter((item) => item.kind !== 'mcp'));
  }

  private policyDecided(id: string): void {
    // A previous analytics wave may still hold the pending version of this row.
    this.resolvedPolicyIds.add(id);
    this.policyProposals = this.policyProposals?.filter((row) => row.id !== id);
    publishAttentionSummary(this.items.filter((item) => item.kind !== 'mcp'));
    void this.fetchAll();
  }

  private get focusedItemId(): string | undefined {
    try {
      if (window.location.hash.startsWith('#item-')) {
        return decodeURIComponent(window.location.hash.slice('#item-'.length));
      }
    } catch {
      // A malformed link must not prevent the rest of Attention from loading.
    }
    return undefined;
  }

  private get derived() {
    return deriveAttentionItems({
      focusedItemId: this.focusedItemId,
      approvals: this.approvals,
      agents: this.agents,
      sessions: this.sessions,
      executions: this.executions,
      gatewayFailures: this.gatewayFailures,
      budgetPolicies: this.budgetPolicies,
      usageSummary: this.usageSummary,
      priceAdvice: this.prices,
      priceOverrides: this.priceOverrides,
      mcpFindings: this.mcpFindings,
      policyProposals:
        this.permissionsReady &&
        hasPermission(this.permissions, 'manage_policies')
          ? this.policyProposals
          : [],
      policyNotices: this.policyNotices,
      classifierStatus: this.classifierStatus,
      policyBlocks: this.policyBlocks,
      spendOutliers: this.spendOutliers,
      flowGovernor: this.flowGovernor,
      sessionSummaries: this.sessionSummaries,
      dismissals: this.dismissals,
      extensionItems: this.extensionItems,
      deliveryReports: this.deliveryReports,
      answeredItems: this.answeredItems,
    });
  }

  private get items(): AttentionItem[] {
    return this.derived.items;
  }

  /**
   * `approval` -> `approvals`, `pricing` -> `pricing`,
   * `spend` -> `spend-outliers` (an id cannot hold a space).
   */
  private sectionId(kind: AttentionKind): string {
    // Keep the existing section anchor when the display label changes.
    if (kind === 'policy') return 'policy-notices';
    return ATTENTION_KIND_META[kind].plural.toLowerCase().replace(/\s+/g, '-');
  }

  private scrollToSection(kind: AttentionKind): void {
    const section = this.renderRoot.querySelector(`#${this.sectionId(kind)}`);
    section?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  protected updated(): void {
    if (!this.loading) {
      this.applyHashTarget();
    }
  }

  /**
   * `/console/attention#item-<id>` comes from the Overview strip chips: open
   * that row, scroll it into view and tint it once so the jump lands.
   */
  private applyHashTarget(): void {
    const hash = window.location.hash;
    if (!hash || hash === this.handledHash) {
      return;
    }
    if (hash === SPEND_OUTLIERS_HASH) {
      // Cost's Spend settings menu links here for outlier alerts: open the
      // alert settings for someone who may change them, and bring any open
      // outlier cards into view.
      this.handledHash = hash;
      if (this.canEditSpendSettings) this.showSpendSettings = true;
      this.renderRoot
        .querySelector(`#${this.sectionId('spend')}`)
        ?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      return;
    }
    if (!hash.startsWith('#item-')) {
      return;
    }
    const itemId = decodeURIComponent(hash.slice('#item-'.length));
    const row = this.renderRoot.querySelector(
      `[data-item-id="${CSS.escape(itemId)}"]`
    );
    if (!row) {
      return;
    }
    this.handledHash = hash;
    this.rowOverrides = { ...this.rowOverrides, [itemId]: true };
    row.scrollIntoView({ behavior: 'smooth', block: 'center' });
    this.highlightedId = itemId;
    if (this.highlightTimer !== null) {
      window.clearTimeout(this.highlightTimer);
    }
    this.highlightTimer = window.setTimeout(() => {
      this.highlightTimer = null;
      this.highlightedId = null;
    }, HIGHLIGHT_MS);
  }

  private isExpanded(item: AttentionItem, sectionSize: number): boolean {
    const override = this.rowOverrides[item.id];
    if (override !== undefined) {
      return override;
    }
    return !item.evidence?.fleetFinding && sectionSize <= AUTO_EXPAND_MAX_ROWS;
  }

  private toggleRow(item: AttentionItem, sectionSize: number): void {
    this.rowOverrides = {
      ...this.rowOverrides,
      [item.id]: !this.isExpanded(item, sectionSize),
    };
  }

  private async dismiss(
    item: AttentionItem,
    reason: 'expected' | 'snoozed' | 'fixed'
  ): Promise<void> {
    if (
      item.id === 'pricing:catalog' &&
      (!this.canManageNotice(item.id) ||
        !this.items.some(
          (current) =>
            current.id === item.id && current.fingerprint === item.fingerprint
        ))
    )
      return;
    this.busyItemId = item.id;
    this.dismissError = null;
    try {
      await dismissAttentionItem(item.id, {
        fingerprint: item.fingerprint,
        reason,
        snooze_days: reason === 'snoozed' ? 7 : undefined,
      });
      await this.fetchAll();
    } catch {
      this.dismissError = 'Could not dismiss that item. Try again.';
    } finally {
      this.busyItemId = null;
    }
  }

  private async restore(itemId: string): Promise<void> {
    if (
      itemId === 'pricing:catalog' &&
      (!this.canManageNotice(itemId) ||
        !this.derived.dismissed.some(({ item }) => item.id === itemId))
    )
      return;
    this.busyItemId = itemId;
    this.dismissError = null;
    try {
      await restoreAttentionItem(itemId);
      await this.fetchAll();
    } catch {
      this.dismissError = 'Could not restore that item. Try again.';
    } finally {
      this.busyItemId = null;
    }
  }

  private async copyCommand(command: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(command);
    } catch {
      // Clipboard permission denied: the text is on screen and selectable.
    }
  }

  private renderChipStrip(grouped: Map<AttentionKind, AttentionItem[]>) {
    return html`
      <div class="chip-strip">
        ${ATTENTION_KIND_ORDER.filter(
          // No counter says zero (DESIGN.md "Attention"): a kind with
          // nothing in it gets no chip at all.
          (kind) =>
            (kind !== 'mcp' || this.mcpFindingsEnabled) &&
            (grouped.get(kind)?.length || 0) > 0
        ).map((kind) => {
          const session = currentConsoleSession();
          const count =
            kind === 'approval' && session?.enabled
              ? session.waiting
              : grouped.get(kind)?.length;
          if (count === 0) return nothing;
          return html`
            <button class="chip" @click=${() => this.scrollToSection(kind)}>
              <sl-icon name=${ATTENTION_KIND_META[kind].icon}></sl-icon>
              ${count === undefined ? ATTENTION_KIND_META[kind].plural : attentionKindChipLabel(kind, count)}
            </button>
          `;
        })}
      </div>
    `;
  }

  private renderAction(item: AttentionItem) {
    // A waiting approval is a decision, not a link. Questions still open the
    // detail page: they need an answer typed, not a yes or a no.
    if (item.approval && !item.approval.isQuestion) {
      const changed = !!item.approval.changes?.length;
      return html`
        ${
          changed || item.approval.requireReason
            ? nothing
            : html`<sl-button
                class="row-approve"
                size="small"
                variant="success"
                ?loading=${this.busyItemId === item.id}
                ?disabled=${
                  this.busyItemId === item.id || !this.permissionsReady
                }
                @click=${() => this.approveFromRow(item)}
              >
                Approve
              </sl-button>`
        }
        <sl-button
          class="row-deny"
          size="small"
          variant="danger"
          outline
          ?disabled=${this.busyItemId === item.id || !this.permissionsReady}
          @click=${() => this.denyFromRow(item)}
        >
          Deny
        </sl-button>
        <sl-button class="row-action" size="small" href=${item.href}>
          ${changed ? 'Review changes' : 'Details'}
        </sl-button>
      `;
    }
    if (item.action?.event === 'configure-limits') {
      return html`
        <sl-button
          class="row-action"
          size="small"
          @click=${() => (this.showLimitsDialog = true)}
        >
          ${item.action.label}
        </sl-button>
      `;
    }
    if (item.action?.href) {
      return html`
        <sl-button class="row-action" size="small" href=${item.action.href}>
          ${item.action.label}
        </sl-button>
      `;
    }
    return html`
      <sl-button class="row-action" size="small" href=${item.href}>
        ${item.kind === 'approval' ? 'Review' : 'Open'}
      </sl-button>
    `;
  }

  /**
   * Writing a dismissal needs `manage_agents`, the permission the backend
   * checks on `PUT/DELETE /attention/dismissals`; any member can read the
   * inbox. Without it the controls are absent rather than present and
   * answering with a 403.
   */
  private get canWriteDismissals(): boolean {
    return (
      this.dismissalsSupported &&
      hasPermission(this.permissions, 'manage_agents')
    );
  }

  private canManageNotice(id: string): boolean {
    return (
      this.canWriteDismissals &&
      (id !== 'pricing:catalog' ||
        (this.permissionsReady &&
          hasPermission(currentConsoleSession()?.permissions, 'manage_agents')))
    );
  }

  /** Removing an agent is the same permission the agent page checks. */
  private get canRemoveAgents(): boolean {
    return hasPermission(this.permissions, 'manage_agents');
  }

  /**
   * The Remove offered next to "start it where it runs": one confirmation
   * naming the agent and its consequence, then the same DELETE the agent page
   * uses, then a refetch so the row leaves the inbox.
   */
  private async removeAgent(
    item: AttentionItem,
    agent: { id: string; name: string }
  ): Promise<void> {
    const confirmed = await confirmAgentRemoval(agent.name, null);
    if (!confirmed) {
      return;
    }
    this.busyItemId = item.id;
    this.dismissError = null;
    try {
      await removeAccountAgent(agent.id, { detachSubscriptions: true });
      await this.fetchAll();
    } catch (error) {
      this.dismissError =
        error instanceof Error
          ? error.message
          : 'Could not remove that agent. Try again.';
    } finally {
      this.busyItemId = null;
    }
  }

  /** Recorded answers of rows answered elsewhere while their form was open. */
  @state() private recordedAnswers = new Map<
    string,
    { answer: string; provenance: string }
  >();
  /**
   * Rows answered elsewhere while their form was open stay on the page,
   * showing the recorded answer, until it is left. Both refresh paths (the
   * early approvals callback and the full load) go through here.
   */
  private withRecordedAnswers(
    approvals: AttentionApproval[]
  ): AttentionApproval[] {
    const fresh = approvals.filter(
      (approval) => !this.resolvedApprovalIds.has(approval.id)
    );
    const freshIds = new Set(fresh.map((approval) => approval.id));
    const held = [...this.recordedRows.values()].filter(
      (approval) => !freshIds.has(approval.id)
    );
    return [...fresh, ...held];
  }

  /** The pending rows behind `recordedAnswers`, kept across refreshes. */
  private recordedRows = new Map<string, AttentionApproval>();

  /** Typed but not yet sent answers, by approval id. */
  private humanDrafts = new Map<string, string>();

  /**
   * Answer a human item through the same decision calls the detail page uses.
   * When somebody answered first (Slack, the CLI, a default), the server says
   * the request is already resolved; the row then shows that answer instead
   * of an error.
   */
  private async answerHumanItem(
    item: AttentionItem,
    approved: boolean,
    options: {
      selected_option?: string;
      answer_text?: string;
      comment?: string;
    }
  ): Promise<void> {
    const approval = item.approval;
    if (!approval || !this.permissionsReady) return;
    this.busyItemId = item.id;
    try {
      if (approved) {
        await approveRequest(approval.id, options);
      } else {
        await declineRequest(approval.id, options);
      }
      this.resolvedApprovalIds.add(approval.id);
      this.humanDrafts.delete(approval.id);
      this.approvals = this.approvals.filter(
        (request) => request.id !== approval.id
      );
      showToast(approved ? 'Answer sent.' : 'Skipped.', 'success');
      void this.fetchAll();
    } catch (error: any) {
      const recorded = await this.recordedAnswerOf(approval.id);
      if (recorded) {
        this.humanDrafts.delete(approval.id);
        const row = this.approvals.find((entry) => entry.id === approval.id);
        if (row) this.recordedRows.set(approval.id, row);
        this.recordedAnswers = new Map(this.recordedAnswers).set(
          approval.id,
          recorded
        );
      } else {
        showToast(error?.message || 'Failed to send the answer', 'danger');
      }
    } finally {
      this.busyItemId = null;
    }
  }

  /** The answer somebody else recorded, or null while the item is open. */
  private async recordedAnswerOf(
    approvalId: string
  ): Promise<{ answer: string; provenance: string } | null> {
    try {
      const row = (await getApprovalRequest(approvalId)) as AttentionApproval;
      if (!row || !row.status || row.status === 'pending') return null;
      return {
        answer:
          row.approver_comment ||
          (row.status === 'declined' ? 'Dismissed' : 'Answered'),
        provenance: answerProvenance(row),
      };
    } catch {
      return null;
    }
  }

  private sendHumanDraft(item: AttentionItem): void {
    const id = item.approval?.id;
    const text = id ? (this.humanDrafts.get(id) || '').trim() : '';
    if (!text) return;
    void this.answerHumanItem(item, true, { answer_text: text });
  }

  private renderHumanFreeText(item: AttentionItem, label: string) {
    const id = item.approval!.id;
    const busy = this.busyItemId === item.id || !this.permissionsReady;
    return html`
      <form
        class="human-answer"
        @submit=${(event: Event) => {
          event.preventDefault();
          this.sendHumanDraft(item);
        }}
      >
        <sl-input
          class="human-answer-input"
          size="small"
          label=${label}
          .value=${this.humanDrafts.get(id) || ''}
          ?disabled=${busy}
          @sl-input=${(event: Event) =>
            this.humanDrafts.set(id, (event.target as HTMLInputElement).value)}
        ></sl-input>
        <sl-button
          class="human-send"
          size="small"
          type="submit"
          ?loading=${this.busyItemId === item.id}
          ?disabled=${busy}
          >Send</sl-button
        >
      </form>
    `;
  }

  private renderHumanControls(item: AttentionItem) {
    const human = item.approval!.humanItem!;
    const busy = this.busyItemId === item.id || !this.permissionsReady;
    if (human.kind === 'act') {
      return html`<div class="human-options">
        <sl-button
          class="human-done"
          size="small"
          variant="primary"
          ?disabled=${busy}
          @click=${() =>
            this.answerHumanItem(item, true, { selected_option: 'Done' })}
          >Done</sl-button
        >
        <sl-button
          class="human-skip"
          size="small"
          ?disabled=${busy}
          @click=${() =>
            this.answerHumanItem(item, false, { comment: 'Skipped' })}
          >Skip</sl-button
        >
      </div>`;
    }
    if (human.kind === 'provide') {
      return this.renderHumanFreeText(item, 'Value');
    }
    return html`
      ${
        human.options.length > 0
          ? html`<div class="human-options">
              ${human.options.map(
                (option) => html`
                  <sl-button
                    class="human-option"
                    size="small"
                    ?disabled=${busy}
                    @click=${() =>
                      this.answerHumanItem(item, true, {
                        selected_option: option,
                      })}
                  >
                    ${visibleText(option)}
                    ${
                      option === human.defaultOption
                        ? html`<span class="suggested-label">suggested</span>`
                        : nothing
                    }
                  </sl-button>
                `
              )}
            </div>`
          : nothing
      }
      ${
        human.allowFreeText
          ? this.renderHumanFreeText(
              item,
              human.options.length > 0 ? 'Or type an answer' : 'Answer'
            )
          : nothing
      }
    `;
  }

  /** Blocks, repository and source: why this question matters, and where. */
  private renderHumanContext(context: {
    blocks: string | null;
    repoKey: string | null;
    source?: string | null;
  }) {
    const parts = [
      context.blocks ? `Blocks: ${context.blocks}` : '',
      context.repoKey ? `Repo: ${context.repoKey}` : '',
      context.source ? `From: ${context.source}` : '',
    ].filter(Boolean);
    return parts.length > 0
      ? html`<span class="row-detail human-context"
          >${visibleLine(parts.join(' · '))}</span
        >`
      : nothing;
  }

  /**
   * The asking agent's own plan for the answer. Shown beside the question so a
   * person can see what their answer will set off, and labelled as the
   * agent's words: it is never an instruction from a person.
   */
  private renderAgentBrief(brief: string | null) {
    if (!brief) return nothing;
    return html`<div class="agent-brief">
      <span class="agent-brief-label">Agent's plan (written by the agent)</span>
      <span class="agent-brief-text">${visibleText(brief)}</span>
    </div>`;
  }

  private renderDueChip(dueAt: string | null) {
    if (!dueAt) return nothing;
    return html`<sl-badge
      class="chip due-chip"
      pill
      variant="neutral"
      title=${formatLocalDateTime(dueAt)}
    >
      <sl-icon name="calendar"></sl-icon>
      due ${formatLocalDateTime(dueAt)}
    </sl-badge>`;
  }

  /** When the suggested option applies itself; meta text, not an option. */
  private renderDefaultNote(human: {
    defaultOption: string | null;
    dueAt: string | null;
    options: string[];
  }) {
    if (!human.defaultOption || !human.options.includes(human.defaultOption)) {
      return nothing;
    }
    return html`<span class="default-note"
      >${
        human.dueAt
          ? ` · ${visibleLine(human.defaultOption)} applies ${formatLocalDateTime(human.dueAt)}`
          : ` · ${visibleLine(human.defaultOption)} suggested`
      }</span
    >`;
  }

  private renderHumanRow(item: AttentionItem) {
    const approval = item.approval!;
    const human = approval.humanItem!;
    const recorded = this.recordedAnswers.get(approval.id);
    return html`
      <div
        class="attention-row human-item ${
          this.highlightedId === item.id ? 'highlighted' : ''
        }"
        data-item-id=${item.id}
        data-human-kind=${human.kind}
      >
        <div class="row-head">
          <span class="row-spacer"></span>
          <span class="severity-dot ${item.severity}" aria-hidden="true"></span>
          <div class="row-body">
            <a class="row-title" href=${item.href}
              >${visibleLine(item.title)}</a
            >
            <span
              class="row-detail"
              title=${item.at ? formatLocalDateTime(item.at) : nothing}
              >${visibleLine(item.detail)}${this.renderExpiry(item)}${this.renderDueChip(
                human.dueAt
              )}${this.renderDefaultNote(human)}</span
            >
            ${this.renderHumanContext(human)}
            ${this.renderAgentBrief(human.brief)}
            ${
              recorded
                ? html`<div class="recorded-answer" role="status">
                    Answered elsewhere:
                    <strong>${recorded.answer}</strong> · ${recorded.provenance}
                  </div>`
                : this.renderHumanControls(item)
            }
          </div>
        </div>
      </div>
    `;
  }

  private async dismissAnsweredRow(row: NeedsYouAnsweredRow): Promise<void> {
    const itemId = answeredItemId(row.id);
    this.busyItemId = itemId;
    try {
      const dismissal = await dismissAttentionItem(itemId, {
        fingerprint: row.fingerprint,
        reason: 'expected',
      });
      this.dismissals = [
        ...this.dismissals.filter((entry) => entry.item_id !== itemId),
        dismissal,
      ];
    } catch (error: any) {
      showToast(error?.message || 'Failed to dismiss the answer', 'danger');
    } finally {
      this.busyItemId = null;
    }
  }

  private renderAnsweredRow(row: NeedsYouAnsweredRow) {
    return html`
      <div
        class="attention-row human-answered"
        data-item-id=${answeredItemId(row.id)}
      >
        <div class="row-head">
          <span class="row-spacer"></span>
          <span class="severity-dot low" aria-hidden="true"></span>
          <div class="row-body">
            <a class="row-title" href=${`/console/approval/${row.id}`}
              >${visibleLine(row.question)}</a
            >
            <span class="row-detail answered-answer"
              ><strong>${visibleLine(row.answer || 'Answered')}</strong> ·
              <span class="answer-provenance">${row.provenance}</span></span
            >
            ${this.renderHumanContext(row)} ${this.renderAgentBrief(row.brief)}
          </div>
          <div class="row-actions">
            ${
              row.stale && this.canWriteDismissals
                ? html`<sl-button
                    class="answered-dismiss"
                    size="small"
                    ?disabled=${this.busyItemId === answeredItemId(row.id)}
                    @click=${() => this.dismissAnsweredRow(row)}
                    >Dismiss</sl-button
                  >`
                : nothing
            }
          </div>
        </div>
      </div>
    `;
  }

  private renderLane<T>(
    lane: NeedsYouLane<T>,
    renderRow: (row: T) => unknown,
    key: (row: T) => string
  ) {
    const session = currentConsoleSession();
    const preview =
      lane.key !== 'answered' &&
      session?.enabled &&
      (session.waiting === undefined ||
        session.waiting > this.approvals.length);
    return html`
      <div class="needs-you-lane" data-lane=${lane.key}>
        <div class="lane-title">
          ${lane.title}
          <span class="lane-count"
            >${lane.total}${preview ? ' in preview' : ''}</span
          >
        </div>
        <div class="list">${repeat(lane.rows, key, renderRow)}</div>
        ${
          lane.more > 0
            ? html`<p class="row-detail lane-more">+${lane.more} more</p>`
            : nothing
        }
      </div>
    `;
  }

  /**
   * "Needs you": everything a person has to answer, in four lanes. Approvals
   * without a kind are the same rows as before, now in "Waiting now".
   */
  private renderNeedsYou({ open, answered, count }: NeedsYouSection) {
    if (open.length === 0 && !answered) return nothing;
    const prefix = proposalPrefix(this.proposalSearch);
    const session = currentConsoleSession();
    const waiting = session?.enabled ? session.waiting : count;
    return html`
      <sl-card class="content-card needs-you" id=${this.sectionId('approval')}>
        <div slot="header" class="card-header-with-action">
          <div class="section-title">
            <sl-icon name=${ATTENTION_KIND_META.approval.icon}></sl-icon>
            Needs you
            ${
              waiting
                ? html`<sl-badge class="solid" variant="neutral" pill
                    >${waiting}</sl-badge
                  >`
                : nothing
            }
          </div>
        </div>
        ${
          this.policyProposals?.length &&
          hasPermission(this.permissions, 'manage_policies')
            ? html`
                <sl-input
                  type="search"
                  clearable
                  placeholder="Search proposal ID"
                  aria-label="Search proposal ID"
                  .value=${this.proposalSearch}
                  @sl-input=${(event: Event) => {
                    this.proposalSearch = (
                      event.target as HTMLInputElement
                    ).value;
                  }}
                ></sl-input>
                ${
                  prefix
                    ? keyed(
                        prefix,
                        html`<policy-proposals
                          .focusId=${null}
                          .prefix=${prefix}
                          @policy-decided=${(
                            event: CustomEvent<PolicyProposal>
                          ) => {
                            this.proposalReceipt = event.detail;
                            this.proposalSearch = '';
                            this.policyDecided(event.detail.id);
                          }}
                        ></policy-proposals>`
                      )
                    : nothing
                }
              `
            : nothing
        }
        ${open.map((lane) =>
          this.renderLane(
            prefix
              ? {
                  ...lane,
                  rows: lane.rows.filter((item) => !item.policyProposal),
                }
              : lane,
            (item) =>
              item.policyProposal
                ? html`<policy-proposals
                    class="attention-row ${this.highlightedId === item.id ? 'highlighted' : ''}"
                    .expanded=${this.rowOverrides[item.id] === true}
                    data-item-id=${item.id}
                    .proposal=${item.policyProposal}
                    @policy-decided=${(event: CustomEvent<PolicyProposal>) => {
                      this.proposalReceipt = event.detail;
                      this.policyDecided(item.policyProposal!.id);
                    }}
                  ></policy-proposals>`
                : item.approval?.humanItem
                  ? this.renderHumanRow(item)
                  : this.renderRow(item, lane.total),
            (item) => item.id
          )
        )}
        ${
          answered
            ? this.renderLane(
                answered,
                (row) => this.renderAnsweredRow(row),
                (row) => row.id
              )
            : nothing
        }
      </sl-card>
    `;
  }

  /**
   * Decide an approval from the inbox. Same call the list and the detail page
   * make: the row is where the request was noticed, so it is where it can be
   * answered. Approving is not destructive, so it does not confirm.
   */
  private async approveFromRow(item: AttentionItem): Promise<void> {
    const approval = item.approval;
    if (!approval || !this.permissionsReady) return;
    this.busyItemId = item.id;
    try {
      await approveRequest(approval.id, {
        arguments_version: this.approvals.find(({ id }) => id === approval.id)
          ?.arguments_version,
      });
      this.resolvedApprovalIds.add(approval.id);
      this.approvals = this.approvals.filter(
        (request) => request.id !== approval.id
      );
      showToast(`Approved ${approval.toolName}.`, 'success');
      void this.fetchAll();
    } catch (error: any) {
      showToast(error?.message || 'Failed to approve the request', 'danger');
    } finally {
      this.busyItemId = null;
    }
  }

  /** Denying stops the agent, so it confirms first (DESIGN.md destructive). */
  private async denyFromRow(item: AttentionItem): Promise<void> {
    const approval = item.approval;
    if (!approval || !this.permissionsReady) return;
    const comment = await confirmWithReason(
      {
        title: 'Deny this request?',
        message: `${approval.toolName} will not run.`,
        detail: approval.requester
          ? `${visibleLine(approval.requester)} is told no and continues without it.`
          : 'The agent is told no and continues without it.',
        confirmLabel: 'Deny',
        variant: 'danger',
      },
      approval.requireReason
    );
    if (comment === null) return;
    this.busyItemId = item.id;
    try {
      await declineRequest(approval.id, { comment: comment || null });
      this.resolvedApprovalIds.add(approval.id);
      this.approvals = this.approvals.filter(
        (request) => request.id !== approval.id
      );
      showToast(`Denied ${approval.toolName}.`, 'neutral');
      void this.fetchAll();
    } catch (error: any) {
      showToast(error?.message || 'Failed to deny the request', 'danger');
    } finally {
      this.busyItemId = null;
    }
  }

  /**
   * Approvals are never dismissable, and a server without the endpoint gets no
   * controls at all rather than buttons that fail.
   */
  private renderDismiss(item: AttentionItem) {
    if (!this.canManageNotice(item.id) || !item.dismissable) {
      return nothing;
    }
    // Where the answer is only ever "yes, that is expected", a menu is one
    // click too many.
    if (item.quickDismiss) {
      return html`
        <sl-button
          size="small"
          data-testid="quick-dismiss"
          ?loading=${this.busyItemId === item.id}
          @click=${() =>
            void this.dismiss(item, item.quickDismiss?.reason || 'expected')}
          >${item.quickDismiss.label}</sl-button
        >
      `;
    }
    return html`
      <sl-dropdown class="dismiss-dropdown" hoist>
        <sl-button
          slot="trigger"
          size="small"
          caret
          ?loading=${this.busyItemId === item.id}
          >${item.kind === 'pricing' ? 'Dismiss for account' : 'Dismiss'}</sl-button
        >
        <sl-menu
          @sl-select=${(event: CustomEvent<{ item: { value: string } }>) =>
            void this.dismiss(
              item,
              event.detail.item.value as 'expected' | 'snoozed' | 'fixed'
            )}
        >
          <sl-menu-item value="expected"
            >Expected, keep quiet until it changes</sl-menu-item
          >
          <sl-menu-item value="snoozed">Snooze 7 days</sl-menu-item>
          <sl-menu-item value="fixed">Fixed</sl-menu-item>
        </sl-menu>
      </sl-dropdown>
    `;
  }

  private renderCommand(command: string) {
    return html`
      <div class="evidence-command">
        <code>${command}</code>
        <sl-icon-button
          name="clipboard"
          label="Copy command"
          @click=${() => void this.copyCommand(command)}
        ></sl-icon-button>
      </div>
    `;
  }

  private renderFlowEvidence(item: AttentionItem) {
    const runs = item.evidence?.failedRuns || [];
    const common = item.evidence?.mostCommonError;
    const flowId = item.evidence?.flowId;
    // The column exists only when the server categorises failures. A column of
    // blanks against an older server would say "we do not know" five times.
    const showCategory = runs.some((run) => Boolean(run.failureCategory));
    return html`
      ${
        common
          ? html`<div class="evidence-line">
              Most common: <span class="mono">${common.message}</span>
              (${common.count} of ${common.total})
            </div>`
          : nothing
      }
      <div class="table-scroll">
        <table
          class="evidence-table runs-table ${showCategory ? 'has-category' : ''}"
        >
          <thead>
            <tr>
              <!-- Subject first: six failures of one flow differ by what they
                 ran on, not by when they ran. Column widths live in the
                 stylesheet, not in style attributes, so the narrow layout
                 below can widen the subject. -->
              <th class="subject-cell">Subject</th>
              <th class="started-cell">Started</th>
              <th class="duration-cell">Duration</th>
              ${
                showCategory
                  ? html`<th class="category-cell">Category</th>`
                  : nothing
              }
              <th class="error-cell">Error</th>
              <th class="open-cell"></th>
            </tr>
          </thead>
          <tbody>
            ${runs.map(
              (run) => html`
                <tr>
                  <td class="subject-cell">
                    ${renderExecutionSubject({
                      id: run.id,
                      trigger_subject: run.subject,
                      trigger_subject_url: run.subjectUrl,
                    })}
                  </td>
                  <td
                    class="started-cell"
                    title=${
                      run.startedAt
                        ? formatLocalDateTime(run.startedAt)
                        : nothing
                    }
                  >
                    ${run.startedAt ? formatRelativeTime(run.startedAt) : 'n/a'}
                  </td>
                  <td class="duration-cell">${run.durationText || 'n/a'}</td>
                  ${
                    showCategory
                      ? html`<td class="category-cell">
                          ${renderFailureCategoryChip(run.failureCategory)}
                        </td>`
                      : nothing
                  }
                  <td
                    class="mono error-cell"
                    title=${run.errorMessage || nothing}
                  >
                    ${
                      errorHeadline(run.errorMessage) ||
                      'No error message recorded'
                    }
                  </td>
                  <td class="open-cell">
                    <a href="/console/flows/executions/${run.id}">Open run</a>
                  </td>
                </tr>
              `
            )}
          </tbody>
        </table>
      </div>
      <div class="evidence-actions">
        ${
          flowId
            ? html`<sl-button
                size="small"
                href="/console/flows/executions?flow_id=${encodeURIComponent(
                  flowId
                )}&status=FAILED"
                >Open runs</sl-button
              >`
            : nothing
        }
        ${
          flowId
            ? html`<sl-button size="small" href="/console/flows/${flowId}"
                >Open flow</sl-button
              >`
            : nothing
        }
      </div>
    `;
  }

  private renderAgentEvidence(item: AttentionItem) {
    const reasons = item.evidence?.agentReasons || [];
    return html`
      ${reasons.map(
        (reason) => html`
          <div class="evidence-reason">
            <div class="evidence-line">${reason.text}</div>
            ${reason.command ? this.renderCommand(reason.command) : nothing}
            ${
              reason.action || reason.removeAgent
                ? html`<div class="evidence-actions">
                    ${
                      reason.action
                        ? html`<sl-button
                            size="small"
                            href=${reason.action.href}
                            >${reason.action.label}</sl-button
                          >`
                        : nothing
                    }
                    ${
                      reason.removeAgent && this.canRemoveAgents
                        ? html`<sl-button
                            size="small"
                            variant="danger"
                            outline
                            data-testid="remove-agent"
                            ?loading=${this.busyItemId === item.id}
                            @click=${() =>
                              this.removeAgent(item, reason.removeAgent!)}
                            >Remove</sl-button
                          >`
                        : nothing
                    }
                  </div>`
                : nothing
            }
          </div>
        `
      )}
    `;
  }

  private renderModelEvidence(item: AttentionItem) {
    const failures = item.evidence?.modelFailures || [];
    return html`
      <div class="table-scroll">
        <table class="evidence-table">
          <thead>
            <tr>
              <th style="width: 22%">When</th>
              <th style="width: 12%">Status</th>
              <th>Error</th>
              <th style="width: 90px"></th>
            </tr>
          </thead>
          <tbody>
            ${failures.map(
              (failure) => html`
                <tr>
                  <td
                    title=${failure.at ? formatLocalDateTime(failure.at) : nothing}
                  >
                    ${failure.at ? formatRelativeTime(failure.at) : 'n/a'}
                  </td>
                  <td>${failure.statusCode ?? 'n/a'}</td>
                  <td class="mono" title=${failure.excerpt || nothing}>
                    ${failure.excerpt || 'No response body recorded'}
                  </td>
                  <td>
                    ${
                      failure.sessionId
                        ? html`<a
                            href="/console/runtime-sessions?sessionId=${failure.sessionId}"
                            >Open session</a
                          >`
                        : nothing
                    }
                  </td>
                </tr>
              `
            )}
          </tbody>
        </table>
      </div>
      <div class="evidence-actions">
        <sl-button size="small" href=${item.href}>Open model</sl-button>
      </div>
    `;
  }

  /**
   * Whole under a thousand, compact above it, with the exact figure in the
   * cell's title: the console's number rule, and 95,592,073 tokens in a table
   * cell is a width, not a fact.
   */
  private formatCount(value: number): string {
    if (value < 1000) return String(Math.round(value));
    return new Intl.NumberFormat(undefined, {
      notation: 'compact',
      maximumFractionDigits: 1,
    }).format(value);
  }

  private renderPricingEvidence(item: AttentionItem) {
    const zeroPriced = item.evidence?.zeroPricedModels || [];
    const models = zeroPriced.length
      ? zeroPriced
      : item.evidence?.unpricedModels || [];
    const catalogMissing = item.evidence?.catalogMissing === true;
    const explained = new Set<string>();
    const firstNotice = (id: string): boolean => {
      if (explained.has(id)) return false;
      explained.add(id);
      return true;
    };
    // A column of "n/a" is a column of nothing: the gateway summary only
    // carries a last-request time for some breakdowns.
    const anyLastRequest =
      !zeroPriced.length &&
      models.some((model) => Boolean(model.lastRequestAt));
    return html`
      ${
        catalogMissing
          ? html`<div class="evidence-line">
              Open pricing to check the catalog and account price overrides.
            </div>`
          : nothing
      }
      ${
        zeroPriced.length > 0
          ? html`<div class="evidence-line">
              These requests used tokens and recorded $0 in spend.
              Subscription-covered requests and client cancellations (HTTP 499)
              are excluded.
              ${this.canWriteDismissals ? 'Expected dismisses this question for the account.' : nothing}
            </div>`
          : nothing
      }
      ${
        models.length > 0
          ? html`
              <div class="table-scroll">
                <table class="evidence-table pricing-table">
                  <thead>
                    <tr>
                      <th class="model-cell">Model</th>
                      <th class="provider-cell">Provider</th>
                      <th class="requests-cell numeric">
                        ${zeroPriced.length ? '$0 requests' : 'Requests'}
                      </th>
                      ${
                        zeroPriced.length
                          ? nothing
                          : html`<th class="tokens-cell numeric">Tokens</th>`
                      }
                      ${
                        anyLastRequest
                          ? html`<th class="last-request-cell">
                              Last request
                            </th>`
                          : nothing
                      }
                      <th class="price-cell"></th>
                    </tr>
                  </thead>
                  <tbody>
                    ${models.map(
                      (model) => html`
                        <tr>
                          <td class="mono model-cell" title=${model.alias}>
                            ${model.alias}
                            <!-- The provider column is dropped on a phone, so
                               the provider rides under the alias there. -->
                            <span class="stacked-provider"
                              >${model.provider || 'n/a'}</span
                            >
                          </td>
                          <td class="provider-cell">
                            ${model.provider || 'n/a'}
                          </td>
                          <td
                            class="numeric requests-cell"
                            title=${model.requests.toLocaleString()}
                          >
                            ${this.formatCount(model.requests)}
                          </td>
                          ${
                            zeroPriced.length
                              ? nothing
                              : html`<td
                                  class="numeric tokens-cell"
                                  title=${model.tokens.toLocaleString()}
                                >
                                  ${this.formatCount(model.tokens)}
                                </td>`
                          }
                          ${
                            anyLastRequest
                              ? html`<td
                                  class="last-request-cell"
                                  title=${
                                    model.lastRequestAt
                                      ? formatLocalDateTime(model.lastRequestAt)
                                      : nothing
                                  }
                                >
                                  ${
                                    model.lastRequestAt
                                      ? formatRelativeTime(model.lastRequestAt)
                                      : ''
                                  }
                                </td>`
                              : nothing
                          }
                          <td class="price-cell">
                            ${
                              zeroPriced.length
                                ? html`<a
                                    href="/console/cost/spend?panel=pricing"
                                    >Review price</a
                                  >`
                                : this.prices.editor(model.gap)
                            }
                          </td>
                        </tr>
                        ${
                          model.gap && firstNotice(model.gap.id)
                            ? html`<tr>
                                <td
                                  class="price-advice"
                                  colspan=${anyLastRequest ? 6 : 5}
                                >
                                  ${model.gap.requests.toLocaleString()}
                                  unpriced in all · latest
                                  ${formatLocalDateTime(model.gap.last_at)}.
                                  ${this.prices.advice(model.gap)}
                                </td>
                              </tr>`
                            : nothing
                        }
                      `
                    )}
                  </tbody>
                </table>
              </div>
            `
          : nothing
      }
      <div class="evidence-actions">
        <sl-button size="small" href="/console/cost/spend?panel=pricing"
          >Open pricing</sl-button
        >
      </div>
    `;
  }

  private renderBudgetEvidence(item: AttentionItem) {
    const budget = item.evidence?.budget;
    if (!budget) {
      return nothing;
    }

    return html`
      <div class="table-scroll">
        <table class="evidence-table">
          <tbody>
            <tr>
              <th style="width: 40%">Spend this ${budget.period} period</th>
              <td>
                ${html`<span title=${formatUsdExact(budget.spendUsd)}>${formatUsd(budget.spendUsd)}</span>`}
              </td>
            </tr>
            <tr>
              <th>Soft limit</th>
              <td>
                ${budget.softLimitUsd ? html`<span title=${formatUsdExact(budget.softLimitUsd)}>${formatUsd(budget.softLimitUsd)}</span>` : 'none'}
              </td>
            </tr>
            <tr>
              <th>Hard limit</th>
              <td>
                ${budget.hardLimitUsd ? html`<span title=${formatUsdExact(budget.hardLimitUsd)}>${formatUsd(budget.hardLimitUsd)}</span>` : 'none'}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="evidence-actions">
        <sl-button size="small" @click=${() => (this.showLimitsDialog = true)}
          >Configure limits</sl-button
        >
      </div>
    `;
  }

  private async decideMCP(item: MCPFinding, action: 'approve' | 'ignore') {
    const accepted = await confirmDialog({
      title:
        action === 'approve'
          ? 'Approve inventory route?'
          : 'Ignore finding for 7 days?',
      message:
        action === 'approve'
          ? 'This approves only this account registry revision. It grants no execution permission, enrollment or OAuth access.'
          : 'Evidence remains recorded. This finding returns after 7 days unless resolved.',
      confirmLabel:
        action === 'approve' ? 'Approve inventory' : 'Ignore for 7 days',
    });
    if (!accepted) return;
    try {
      await decideMCPFinding(item.id, action);
      await this.fetchAll();
    } catch {
      showToast('Could not save the MCP inventory decision', 'danger');
    }
  }

  private renderMCPEvidence(item: AttentionItem) {
    const finding = item.evidence?.mcpFinding;
    if (!finding) return nothing;
    return html`
      <p>Registry ID: <code>${finding.server_id}</code></p>
      <p>
        Evidence:
        ${finding.evidence_class === 'observed_call' ? 'completed routed call' : 'configuration only'}.
        Approval: ${finding.approval_state}. Person:
        ${finding.person_id || 'unknown'}.
      </p>
      <p>${finding.limitation}</p>
      <div class="evidence-actions">
        ${
          finding.state === 'open' &&
          hasPermission(this.permissions, 'approve_mcp_servers')
            ? html`
                <sl-button
                  size="small"
                  @click=${() => void this.decideMCP(finding, 'approve')}
                  >Approve inventory</sl-button
                >
              `
            : nothing
        }
        ${
          finding.state === 'open' &&
          hasPermission(this.permissions, 'ignore_mcp_findings')
            ? html`
                <sl-button
                  size="small"
                  @click=${() => void this.decideMCP(finding, 'ignore')}
                  >Ignore for 7 days</sl-button
                >
              `
            : nothing
        }
      </div>
    `;
  }

  private renderPolicyEvidence(item: AttentionItem) {
    const notice = item.evidence?.policyNotice;
    if (!notice) {
      return nothing;
    }
    return html`
      <div class="table-scroll">
        <table class="evidence-table">
          <tbody>
            <tr>
              <th style="width: 40%">Rule</th>
              <td><code>${notice.ruleId}</code></td>
            </tr>
            <tr>
              <th>Matches in the last 7 days</th>
              <td>${notice.count}</td>
            </tr>
            <tr>
              <th>Last match</th>
              <td
                title=${notice.lastAt ? formatLocalDateTime(notice.lastAt) : nothing}
              >
                ${notice.lastAt ? formatRelativeTime(notice.lastAt) : 'unknown'}
                ${notice.lastBy ? html`by ${notice.lastBy}` : nothing}
              </td>
            </tr>
            <tr>
              <th>Latest excerpt (secrets redacted)</th>
              <td>
                ${
                  notice.lastExcerpt
                    ? html`<code class="policy-notice-excerpt"
                        >${notice.lastExcerpt}</code
                      >`
                    : 'Not available'
                }
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="evidence-actions">
        <sl-button size="small" href=${POLICY_NOTICE_HREF}
          >Review rule</sl-button
        >
      </div>
    `;
  }

  /** Settings writes need `manage_budgets`, as on the server. */
  private get canEditSpendSettings(): boolean {
    return hasPermission(this.permissions, 'manage_budgets');
  }

  private renderSpendEvidence(item: AttentionItem) {
    const spend = item.evidence?.spendOutlier;
    if (!spend) {
      return nothing;
    }
    const spendCell = (value: number | null) =>
      value === null
        ? 'n/a'
        : html`<span title=${formatUsdExact(value)}>${formatUsd(value)}</span>`;
    const percent = (value: number | null) =>
      value === null ? 'n/a' : `${Math.round(value * 100)}%`;
    const rows: Array<[string, string | ReturnType<typeof html>]> = [
      ['Developer', spend.userName],
      ['Day (UTC)', spend.day],
    ];
    if (spend.rule === 'daily_spend') {
      rows.push(
        ['Spend that day', spendCell(spend.spendUsd)],
        ['28-day median', spendCell(spend.medianUsd)],
        [
          'Multiple',
          spend.multiple === null
            ? 'n/a'
            : `${spend.multiple.toFixed(1)}x (alert at ${
                spend.thresholdMultiple ?? 'n/a'
              }x)`,
        ]
      );
    } else if (spend.rule === 'model_mix') {
      rows.push(
        ['Model', spend.model || 'n/a'],
        ['Share that day', percent(spend.share)],
        ['Share the day before', percent(spend.previousShare)],
        ['Alert above', percent(spend.thresholdShare)],
        ['Spend that day', spendCell(spend.spendUsd)]
      );
    } else {
      rows.push(
        ['Session', spend.sessionTitle || spend.sessionId || 'n/a'],
        ['Session cost', spendCell(spend.spendUsd)],
        ['Threshold', spendCell(spend.thresholdUsd)]
      );
    }
    if (spend.importedUsd > 0) {
      rows.push([
        'Imported spend',
        `${spendCell(spend.importedUsd)} from ${
          spend.importedSources.join(', ') || 'another source'
        }, not metered by the gateway`,
      ]);
    }
    return html`
      <div class="table-scroll">
        <table class="evidence-table">
          <tbody>
            ${rows.map(
              ([label, value], index) =>
                html`<tr>
                  <th style=${index === 0 ? 'width: 40%' : ''}>${label}</th>
                  <td>${value}</td>
                </tr>`
            )}
          </tbody>
        </table>
      </div>
      <div class="evidence-actions">
        <sl-button size="small" href=${item.href}
          >${spend.rule === 'session_cost' ? 'Open session' : 'Open cost'}</sl-button
        >
        ${
          this.canEditSpendSettings
            ? html`<sl-button
                size="small"
                @click=${() => (this.showSpendSettings = true)}
                >Alert settings</sl-button
              >`
            : nothing
        }
      </div>
    `;
  }

  private renderEvidence(item: AttentionItem) {
    switch (item.kind) {
      case 'extension':
        return html`<strong>Evidence</strong>
          <pre>
${JSON.stringify(item.evidence?.fleetFinding?.evidence, null, 2)}</pre>`;
      case 'delivery_report':
        return html`<ul class="report-proposals">
          ${item.evidence?.deliveryReport?.proposals.map(
            (proposal) =>
              html`<li>
                <a href=${item.href}>${proposal.title}</a>
                ${proposal.stale_reason ? html`<sl-badge class="status-chip" pill variant="neutral" title=${proposal.stale_reason}>Stale</sl-badge>` : nothing}
                ${proposal.unconfirmed ? html`<sl-badge class="status-chip" pill variant="warning">Check tracker</sl-badge>` : nothing}
                ${proposal.reason ? html`<div>${proposal.reason}</div>` : nothing}
              </li>`
          )}
        </ul>`;
      case 'flow':
        return this.renderFlowEvidence(item);
      case 'agent':
        return this.renderAgentEvidence(item);
      case 'model':
        return this.renderModelEvidence(item);
      case 'pricing':
        return this.renderPricingEvidence(item);
      case 'budget':
        return this.renderBudgetEvidence(item);
      case 'mcp':
        return this.renderMCPEvidence(item);
      case 'policy':
        return this.renderPolicyEvidence(item);
      case 'spend':
        return this.renderSpendEvidence(item);
      default:
        return nothing;
    }
  }

  private hasEvidence(item: AttentionItem): boolean {
    const evidence = item.evidence;
    if (!evidence) return false;
    return Boolean(
      evidence.fleetFinding ||
      evidence.deliveryReport?.proposals.length ||
      evidence.failedRuns?.length ||
      evidence.agentReasons?.length ||
      evidence.modelFailures?.length ||
      evidence.unpricedModels?.length ||
      evidence.zeroPricedModels?.length ||
      evidence.catalogMissing ||
      evidence.budget ||
      evidence.policyNotice ||
      evidence.spendOutlier
    );
  }

  /**
   * How long is left to decide. Rows are already sorted by this, so the chip
   * explains the order rather than adding a number nobody asked for.
   */
  private renderExpiry(item: AttentionItem) {
    const expiresAt = item.approval?.expiresAt;
    if (!expiresAt) return nothing;
    const remainingMs = parseUTCDate(expiresAt).getTime() - Date.now();
    const soon = remainingMs <= 60 * 60 * 1000;
    // A deadline already past reads "expired", not "expires expired": the
    // backend has simply not reaped the row yet.
    const label =
      remainingMs <= 0
        ? 'expired'
        : `expires ${formatFutureRelativeTime(expiresAt)}`;
    return html`
      <sl-badge
        class="chip expiry-chip"
        pill
        variant=${soon ? 'warning' : 'neutral'}
        title=${formatLocalDateTime(expiresAt)}
      >
        <sl-icon name="hourglass"></sl-icon>
        ${label}
      </sl-badge>
    `;
  }

  private renderRow(item: AttentionItem, sectionSize: number) {
    const finding = item.evidence?.fleetFinding;
    const firstSeen =
      finding && String(finding.evidence.first_seen_at || finding.opened_at);
    const expandable = this.hasEvidence(item);
    const expanded = expandable && this.isExpanded(item, sectionSize);
    return html`
      <div
        class="attention-row ${
          this.highlightedId === item.id ? 'highlighted' : ''
        }"
        data-item-id=${item.id}
      >
        <div class="row-head">
          ${
            expandable
              ? html`<button
                  class="row-toggle"
                  aria-expanded=${expanded ? 'true' : 'false'}
                  aria-label=${expanded ? 'Hide details' : 'Show details'}
                  @click=${() => this.toggleRow(item, sectionSize)}
                >
                  <sl-icon name="chevron-right"></sl-icon>
                </button>`
              : html`<span class="row-spacer"></span>`
          }
          <span class="severity-dot ${item.severity}" aria-hidden="true"></span>
          <div class="row-body">
            <a class="row-title" href=${item.href}
              >${visibleLine(item.title)}</a
            >
            <span
              class="row-detail"
              title=${item.at ? formatLocalDateTime(item.at) : nothing}
              >${visibleLine(item.detail)}${firstSeen ? html` · First seen <time datetime=${firstSeen} title=${firstSeen}>${formatRelativeTime(firstSeen)}</time>` : nothing}${this.renderExpiry(item)}</span
            >
            ${
              item.approval?.changes?.length
                ? html`<argument-changes
                    .changes=${item.approval.changes}
                    .history=${item.approval.history ?? []}
                  ></argument-changes>`
                : nothing
            }
            ${
              // Deciding here means deciding without opening the request, so
              // the row names the agent, the key, the session and the run.
              item.approval?.attribution
                ? html`<attribution-line
                    class="row-attribution"
                    .source=${item.approval.attribution}
                  ></attribution-line>`
                : nothing
            }
          </div>
          <div class="row-actions">
            ${this.renderAction(item)} ${this.renderDismiss(item)}
          </div>
        </div>
        ${disclose(expanded, () => html`<div class="row-evidence">${this.renderEvidence(item)}</div>`)}
      </div>
    `;
  }

  private baselineExtensionKeys(items: AttentionItem[]): ExtensionKey[] {
    const keys = new Map<string, ExtensionKey>();
    for (const item of items) {
      const evidence = item.evidence?.fleetFinding?.evidence;
      if (
        evidence?.reason !== 'new_since_baseline' ||
        typeof evidence.agent_kind !== 'string' ||
        typeof evidence.extension_id !== 'string' ||
        typeof evidence.kind !== 'string'
      )
        continue;
      const key = {
        agent_kind: evidence.agent_kind,
        extension_kind: evidence.kind,
        extension_id: evidence.extension_id,
        approval_state: 'unknown',
      } as ExtensionKey;
      keys.set(
        JSON.stringify([key.agent_kind, key.extension_kind, key.extension_id]),
        key
      );
    }
    return [...keys.values()];
  }

  private async approveBaselineExtensions(keys: ExtensionKey[]): Promise<void> {
    if (this.approvingBaselineExtensions) return;
    this.approvingBaselineExtensions = true;
    try {
      if (
        !(await confirmDialog({
          title: `Approve ${keys.length} new extensions?`,
          message:
            'Approves these extensions across the account and pins the content devices currently report. Existing decisions and version constraints are kept.',
          confirmLabel: 'Approve',
        }))
      )
        return;
      await setBulkExtensionApproval(keys, 'approved', true);
      showToast(
        'Approved new extensions that were still undecided.',
        'success'
      );
    } catch (error) {
      showToast(
        error instanceof Error
          ? error.message
          : 'Could not approve extensions.',
        'danger'
      );
    } finally {
      this.approvingBaselineExtensions = false;
      await this.fetchAll();
    }
  }

  private renderExtensionGroups(items: AttentionItem[]) {
    const groups = [
      {
        title: 'Unapproved',
        items: items.filter(
          (item) =>
            item.evidence?.fleetFinding?.evidence.reason === 'unapproved'
        ),
      },
      {
        title: 'Other findings',
        items: items.filter((item) => {
          const reason = item.evidence?.fleetFinding?.evidence.reason;
          return reason !== 'unapproved' && reason !== 'new_since_baseline';
        }),
      },
      {
        title: 'New since baseline',
        items: items.filter(
          (item) =>
            item.evidence?.fleetFinding?.evidence.reason ===
            'new_since_baseline'
        ),
      },
    ];
    return groups
      .filter((group) => group.items.length)
      .map(
        (group) => html`
          <div class="list">
            <h3>${group.title} (${group.items.length})</h3>
            ${repeat(
              group.items,
              (item) => item.id,
              (item) => this.renderRow(item, items.length)
            )}
          </div>
        `
      );
  }

  private renderSection(kind: AttentionKind, items: AttentionItem[]) {
    if (items.length === 0) {
      return nothing;
    }
    const meta = ATTENTION_KIND_META[kind];
    const baselineKeys =
      kind === 'extension' && hasPermission(this.permissions, 'manage_agents')
        ? this.baselineExtensionKeys(items)
        : [];
    return html`
      <sl-card class="content-card" id=${this.sectionId(kind)}>
        <div slot="header" class="card-header-with-action">
          <div class="section-title">
            <sl-icon name=${meta.icon}></sl-icon>
            ${meta.plural}
            <!-- A section count stays a solid pill (wave 4): it is a
                 badge on a heading, not a state on a row. It says so with
                 .solid, because a pill without it is a tint. -->
            <sl-badge class="solid" variant="neutral" pill
              >${items.length}</sl-badge
            >
          </div>
          ${
            baselineKeys.length
              ? html`<sl-button
                  size="small"
                  ?loading=${this.approvingBaselineExtensions}
                  @click=${() => void this.approveBaselineExtensions(baselineKeys)}
                  >Approve ${baselineKeys.length} new extensions</sl-button
                >`
              : nothing
          }
        </div>
        ${items.some((item) => item.evidence?.fleetFinding) ? html`<p class="row-detail">${inventoryLimitation}</p>` : nothing}
        ${
          kind === 'extension'
            ? this.renderExtensionGroups(items)
            : html`<div class="list">
                ${repeat(
                  items,
                  (item) => item.id,
                  (item) => this.renderRow(item, items.length)
                )}
              </div>`
        }
      </sl-card>
    `;
  }

  private renderDismissedSection(dismissed: DismissedAttentionItem[]) {
    if (dismissed.length === 0) {
      return nothing;
    }
    return html`
      <sl-card class="content-card" id="dismissed">
        <div slot="header" class="card-header-with-action">
          <button
            class="dismissed-toggle"
            aria-expanded=${this.showDismissed ? 'true' : 'false'}
            @click=${() => (this.showDismissed = !this.showDismissed)}
          >
            <sl-icon
              name=${this.showDismissed ? 'chevron-down' : 'chevron-right'}
            ></sl-icon>
            Dismissed (${dismissed.length})
          </button>
        </div>
        ${disclose(
          this.showDismissed,
          () =>
            html`<div class="list">
              ${dismissed.map(
                ({ item, dismissal }) => html`
                  <div class="dismissed-row">
                    <div class="row-body">
                      <a class="row-title" href=${item.href}
                        >${visibleLine(item.title)}</a
                      >
                      <span class="row-detail">
                        ${
                          DISMISS_REASON_LABELS[dismissal.reason] ||
                          dismissal.reason
                        }
                        ${
                          dismissal.snooze_until
                            ? ` until ${formatLocalDateTime(
                                dismissal.snooze_until
                              )}`
                            : ''
                        }
                        ${
                          dismissal.dismissed_by_username
                            ? ` · by ${dismissal.dismissed_by_username}`
                            : ''
                        }
                        ${
                          dismissal.created_at
                            ? ` · ${formatRelativeTime(dismissal.created_at)}`
                            : ''
                        }
                      </span>
                    </div>
                    ${
                      this.canManageNotice(item.id)
                        ? html`<sl-button
                            class="row-action"
                            size="small"
                            ?loading=${this.busyItemId === item.id}
                            @click=${() => void this.restore(item.id)}
                            >${item.kind === 'pricing' ? 'Restore for account' : 'Restore'}</sl-button
                          >`
                        : nothing
                    }
                  </div>
                `
              )}
            </div>`
        )}
      </sl-card>
    `;
  }

  private renderAllClear(dismissedCount: number) {
    return html`
      <sl-card class="content-card">
        <div class="all-clear">
          <sl-icon name="check-circle"></sl-icon>
          <div>Nothing needs you right now.</div>
          ${
            dismissedCount > 0
              ? html`<div class="row-detail">
                  ${dismissedCount} dismissed
                  ${dismissedCount === 1 ? 'item is' : 'items are'} hidden
                  below.
                </div>`
              : nothing
          }
          ${
            isNewConsole()
              ? html`<a href="/console">Go Home</a>`
              : html`<a href="/console">Back to Overview</a>`
          }
        </div>
      </sl-card>
    `;
  }

  render() {
    if (this.unified) {
      // The unified Inbox owns the page's padding and width.
      this.style.padding = '0';
      this.style.maxWidth = 'none';
      return html`<inbox-view></inbox-view>`;
    }
    if (this.missing)
      return html`<route-load-error
        ?unsaved=${this.missing === 'unsaved'}
      ></route-load-error>`;
    if (this.choosing) return nothing;
    const { items, dismissed, needsYou } = this.derived;
    const result =
      this.permissionsReady &&
      this.proposalReceipt &&
      hasPermission(this.permissions, 'manage_policies')
        ? receipt(this.proposalReceipt, false, this.policyProposals?.[0]?.id)
        : nothing;
    const grouped = groupAttentionItems(items);
    const session = currentConsoleSession();
    const showApprovals =
      (session?.enabled ?? isNewConsole()) &&
      this.permissionsReady &&
      hasPermission(this.permissions, 'view_approvals') &&
      (!session || hasPermission(session.permissions, 'view_approvals'));

    return html`${result}
      <view-header headerText="Needs attention" width="wide">
        ${
          // The session rule is off until someone sets a threshold, so the
          // settings need an entry point even when no spend card is open.
          this.canEditSpendSettings || showApprovals
            ? html`<div slot="main-column">
                ${showApprovals ? html`<a class="approvals-link" href="/console/inbox/approvals">View all approvals</a>` : nothing}
                ${
                  this.canEditSpendSettings
                    ? html`<sl-button
                        size="small"
                        class="spend-settings-button"
                        @click=${() => (this.showSpendSettings = true)}
                        >Spend alerts</sl-button
                      >`
                    : nothing
                }
              </div>`
            : nothing
        }
        <div slot="description">
          Everything waiting on you or degraded right now: approvals, agents,
          flows, models, budgets, spend outliers, and rule notices.
          ${
            this.lastUpdatedAt
              ? html`<span class="updated-at"
                  >Updated ${formatRelativeTime(this.lastUpdatedAt)}</span
                >`
              : nothing
          }
        </div>
      </view-header>

      <div class="column-layout wide">
        <div class="main-column">
          ${
            this.permissionsError
              ? html`<div role="alert" class="row-detail">
                  ${this.permissionsError}
                  <sl-button
                    class="retry-permissions"
                    size="small"
                    ?loading=${this.permissionsLoading}
                    @click=${() => void this.loadPermissions()}
                    >Retry permissions</sl-button
                  >
                </div>`
              : nothing
          }
          ${
            this.loading
              ? html`${this.approvalsReady ? this.renderNeedsYou(needsYou) : nothing}
                  <div class="loading-container" role="status">
                    <sl-spinner style="font-size: 2rem;"></sl-spinner>
                    <span>Loading other attention items…</span>
                  </div>`
              : html`
                  ${this.renderChipStrip(grouped)}
                  ${
                    this.dismissError
                      ? html`<div class="row-detail" role="alert">
                          ${this.dismissError}
                        </div>`
                      : nothing
                  }
                  <div class="sections">
                    ${this.renderNeedsYou(needsYou)}
                    ${
                      items.length === 0
                        ? this.renderAllClear(dismissed.length)
                        : ATTENTION_KIND_ORDER.filter(
                            (kind) =>
                              // Approvals are drawn in "Needs you" above.
                              kind !== 'approval' &&
                              (kind !== 'mcp' || this.mcpFindingsEnabled) &&
                              (kind !== 'extension' ||
                                (grouped.get(kind)?.length || 0) > 0)
                          ).map((kind) =>
                            this.renderSection(kind, grouped.get(kind) || [])
                          )
                    }
                    ${this.prices.recovery()}
                    ${this.renderDismissedSection(dismissed)}
                  </div>
                `
          }
        </div>
      </div>

      <budget-limits-dialog
        ?open=${this.showLimitsDialog}
        .billingEnabled=${this.billingEnabled}
        @budget-limits-hide=${() => (this.showLimitsDialog = false)}
        @budget-policies-changed=${() => void this.fetchAll()}
      ></budget-limits-dialog>

      <spend-outlier-settings-dialog
        ?open=${this.showSpendSettings}
        @spend-outlier-settings-hide=${() => (this.showSpendSettings = false)}
      ></spend-outlier-settings-dialog> `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'attention-view': AttentionView;
  }
}
