import { consoleHref } from '../../console-route-aliases';
import '../../components/runner-compliance';
import { hasPermission, type UserPermissions } from '../../permissions';
import { onLiveReturn } from '../../utils/live-return';
import { resolveAccountPoolLabel } from '../../utils/runner-pool';
import { RunLocation } from '../../controllers/run-location';
import { runsOnThisInstallation } from '../../utils/run-location';
import {
  hostExecRunnerChoices,
  runnerToken,
} from '../../utils/host-exec-runners';
import { ConsoleStatus } from '../../controllers/console-status';
import { tableScrollStyles } from '../../styles/table-scroll';
import { LitElement, html, css, unsafeCSS, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import type SlInput from '@shoelace-style/shoelace/dist/components/input/input.js';
import '../../components/view-header.ts';
import {
  deleteRunner,
  getAccountOrganization,
  getRunner,
  getRunners,
  getUserProfile,
  listRunnerFlowGrants,
  revokeRunnerFlowGrant,
  rotateRunnerToken,
  RunnerHasLeasesError,
  updateAccountOrganization,
  updateRunnerConcurrency,
  updateRunnerConsent,
  updateRunnerScheduling,
  type HarnessInventoryEntry,
  type RunnerFlowGrant,
  type RunnerRecord,
} from '../../api';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { confirmDialog } from '../../components/confirm-dialog';
import { formatLocalDateTime, formatRelativeTime } from '../../utils/date';
import {
  discoveryCoverageText,
  discoveryRowLines,
  discoveryScheduleText,
} from '../../utils/discovery-freshness';
import {
  AUTO_RUNNER_POOL,
  presenceTooltip,
  runnerPresence,
} from '../../utils/runner-pool';
import '../../components/preloop-runner-pool-select';
import '../../components/capability-extension';
import '../../components/new-runner-session-dialog';
import '../../components/owner-consent-control';
import {
  FLOW_CONSENT_LABEL,
  FLOW_CONSENT_OPTIONS,
  FLOW_CONSENT_OWNER_ONLY,
  type FlowExecutionConsent,
} from '../../utils/owner-consent';
import type { RunnerSessionStarted } from '../../api';
import { Router } from '../../router';
import { fleetAccess, fleetHref } from '../../device-fleet-api';
import consoleStyles from '../../styles/console-styles.css?inline';
import { resolvedFlowListSession, type FlowListSession } from './flows-route';

/** Who owns a runner, for the at-a-glance line: name, else email. */
export function runnerOwnerLabel(row: {
  owner_name?: string | null;
  registered_by_email?: string | null;
}): string {
  return row.owner_name || row.registered_by_email || 'Unknown owner';
}

/** Host and platform in one phrase, for example "uhura-mbp (darwin/arm64)". */
export function runnerHostLabel(row: {
  hostname?: string | null;
  os?: string | null;
  arch?: string | null;
}): string {
  const platform = [row.os, row.arch].filter(Boolean).join('/');
  const host = row.hostname || 'unknown host';
  return platform ? `${host} (${platform})` : host;
}

@customElement('runners-view')
export class RunnersView extends LitElement {
  protected readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  protected runners: RunnerRecord[] = [];
  @state() protected fleetEnabled = false;

  @state()
  protected loading = true;

  /** The signed-in user: only a runner's owner may change its flow consent. */
  @state() protected currentUserId: string | null = null;
  @state() protected permissions: UserPermissions = undefined;

  /** Flows the signed-in owner always allows, across their runners. */
  @state() protected flowGrants: RunnerFlowGrant[] = [];
  @state() protected consentError: {
    runnerId: string;
    message: string;
  } | null = null;

  /** Runner whose "New session" dialog is open, if any. */
  @state()
  protected sessionRunnerId = '';

  @state()
  protected error: string | null = null;

  @state()
  protected defaultRunnerPool: string | null = null;

  @state()
  protected hostedMinutesLeft: number | null = null;

  protected readonly runLocation = new RunLocation(this);

  @state()
  protected savingDefault = false;

  @state()
  protected defaultError: string | null = null;

  /** Runner whose slot count is being edited, if any. */
  @state()
  protected editingConcurrencyFor: string | null = null;

  @state()
  protected savingConcurrency = false;

  @state()
  protected concurrencyError: string | null = null;

  /**
   * Runners with a delete or rotate under way: from the click that opens
   * the confirmation until the request settles. Marked before the question
   * is awaited, so a second click cannot open another ask (which would
   * cancel the first) or send the request twice.
   */
  @state()
  protected busyRunners: ReadonlySet<string> = new Set();

  protected isBusy(runnerId: string): boolean {
    return this.busyRunners.has(runnerId);
  }

  /** Mark the row busy. False when it already was: the click is a repeat. */
  protected claimRow(runnerId: string): boolean {
    if (this.isBusy(runnerId)) return false;
    this.busyRunners = new Set([...this.busyRunners, runnerId]);
    return true;
  }

  protected releaseRow(runnerId: string): void {
    const next = new Set(this.busyRunners);
    next.delete(runnerId);
    this.busyRunners = next;
  }

  /**
   * Outcome of the last delete or rotate, shown under that runner's row.
   * ``conflict`` marks a delete the server refused because the runner still
   * holds executions, which is when "Force delete" is offered.
   */
  @state()
  protected actionNotice: {
    runnerId: string;
    text: string;
    conflict?: boolean;
  } | null = null;

  protected unsubscribe?: () => void;

  /** Matches MAX_RUNNER_CONCURRENCY on the control plane. */
  protected static readonly maxConcurrency = 32;

  static styles = [
    tableScrollStyles,
    [
      unsafeCSS(consoleStyles),
      css`
        .jumps {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
          margin-bottom: var(--sl-spacing-medium);
        }
        .default-pool,
        .table-scroll,
        .empty-state {
          scroll-margin-top: var(--sl-spacing-large);
        }
        .discovery-status {
          margin-top: var(--sl-spacing-2x-small);
          color: var(--sl-color-neutral-600);
          font-size: var(--console-text-meta, 13px);
          white-space: nowrap;
        }
        .flow-grants {
          list-style: none;
          margin: var(--sl-spacing-2x-small) 0 0;
          padding: 0;
          font-size: var(--sl-font-size-small);
        }
        .flow-grant {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-2x-small);
        }
        .runner-identity {
          display: flex;
          flex-direction: column;
          gap: 2px;
          min-width: 12rem;
        }
        .runner-where {
          display: flex;
          flex-wrap: wrap;
          gap: 2px var(--sl-spacing-small);
          font-size: var(--console-text-meta, 13px);
        }
        .runner-where sl-icon {
          vertical-align: -2px;
        }

        /* The runner a device page linked to: a rule, like the sidebar's
           active item, not a resting tint. */
        tr.linked > td:first-child {
          box-shadow: inset 3px 0 var(--sl-color-primary-600);
          font-weight: 600;
        }
        :host {
          display: block;
          font-size: 14px;
        }
        .muted {
          color: var(--console-meta-color);
          font-size: 13px;
        }
        .harnesses {
          display: flex;
          flex-direction: column;
          gap: 4px;
          min-width: 180px;
        }
        .harness summary {
          cursor: pointer;
          list-style: none;
          display: flex;
          gap: 6px;
          align-items: center;
          flex-wrap: wrap;
        }
        .harness dl {
          margin: 4px 0 0 0;
          display: grid;
          grid-template-columns: max-content 1fr;
          gap: 2px 8px;
          font-size: 13px;
        }
        .harness dt {
          color: var(--console-meta-color);
        }
        .harness dd {
          margin: 0;
        }
        table {
          width: 100%;
          border-collapse: collapse;
        }
        th,
        td {
          text-align: left;
          padding: 8px 10px;
          border-bottom: 1px solid var(--sl-color-neutral-200);
          font-size: 14px;
          vertical-align: top;
        }
        th {
          font-size: 13px;
          font-weight: 600;
          color: var(--sl-color-neutral-600);
        }
        .labels {
          display: flex;
          flex-wrap: wrap;
          gap: 4px;
        }
        a {
          color: var(--sl-color-primary-600);
        }
        /*
       * An empty page states one fact and hands over one command. The old
       * treatment (a 580px card, a 72px badge icon and a full width primary
       * button) spent a screen saying "nothing here yet".
       */
        .empty-state {
          /* The shared recipe stacks its empty states in a column; this one is
           a sentence, a command and a link that read as one line. Declared in
           full, including the 72px box, so it does not depend on which half
           of console-styles.css the cascade leaves standing. */
          box-sizing: border-box;
          display: flex;
          flex-flow: row wrap;
          align-items: center;
          justify-content: center;
          gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
          margin: 0;
          min-height: 72px;
          padding: var(--sl-spacing-medium);
          color: var(--sl-color-neutral-600);
          font-size: 13px;
        }
        .empty-command {
          display: inline-flex;
          align-items: center;
          gap: var(--sl-spacing-2x-small);
          font-family: var(--sl-font-mono);
        }
        .empty-command code {
          background: var(--sl-color-neutral-100);
          border-radius: var(--sl-border-radius-small);
          color: var(--sl-color-neutral-800);
          padding: 1px 6px;
        }
        .default-pool {
          margin: 0 0 var(--sl-spacing-large);
          max-width: 420px;
        }
        .default-pool sl-select {
          margin-bottom: var(--sl-spacing-2x-small);
        }
        .slots {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-2x-small);
        }
        .slot-edit {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-2x-small);
        }
        .slot-edit sl-input {
          width: 5.5rem;
        }
        .executions {
          display: flex;
          flex-direction: column;
          gap: 2px;
        }
        .actions {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-2x-small);
        }
        .action-notice td {
          border-bottom: 1px solid var(--sl-color-neutral-200);
          color: var(--sl-color-neutral-700);
          font-size: 13px;
        }
        .action-notice sl-button {
          margin-left: var(--sl-spacing-x-small);
        }
        .table-scroll {
          overflow-x: auto;
          -webkit-overflow-scrolling: touch;
        }
        .table-scroll table {
          min-width: 720px;
        }
        .grouped-actions {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
        }
        .load-error-actions {
          margin-top: var(--sl-spacing-small);
        }
      `,
    ],
  ];

  /** Set before connection by the frame; the new console mounts grouped Runners. */
  consoleSession?: FlowListSession;
  @state() protected grouped?: FlowListSession;

  connectedCallback() {
    super.connectedCallback();
    void this.begin();
  }

  /** Wait for the frame's choice on a cold load, as the Flows list does. */
  protected async begin(): Promise<void> {
    this.consoleSession ??= await resolvedFlowListSession();
    if (!this.isConnected) return;
    if (this.consoleSession?.enabled) {
      // Loaded on demand: the grouped page extends this class.
      await import('./grouped-runners');
      if (!this.isConnected) return;
      this.grouped = this.consoleSession;
      void fleetAccess()
        .then((access) => {
          if (this.isConnected) this.fleetEnabled = access.view;
        })
        .catch(() => undefined);
      return;
    }
    this.startLegacy();
  }

  protected startLegacy(): void {
    void this.load();
    this.connectLive();
  }

  /** Device fleet access and live runner events. */
  protected connectLive(): void {
    void fleetAccess()
      .then((access) => {
        if (this.isConnected) this.fleetEnabled = access.view;
      })
      .catch(() => {
        this.fleetEnabled = false;
      });
    const unsubscribe = unifiedWebSocketManager.subscribe(
      'runners',
      (message: { type?: string; payload?: Partial<RunnerRecord> }) =>
        this.handleRunnerEvent(message)
    );
    const unlisten = onLiveReturn(() => void this.catchUp());
    this.unsubscribe = () => {
      unsubscribe();
      unlisten();
    };
  }

  /** A catch-up that arrived while the first read was still in flight. */
  protected catchUpPending = false;

  /** Runner states that changed while live updates were away. */
  protected async catchUp(): Promise<void> {
    if (this.loading) {
      this.catchUpPending = true;
      return;
    }
    this.catchUpPending = false;
    try {
      const runners = await getRunners();
      if (this.isConnected && !this.loading) this.runners = runners;
    } catch {
      // The rows on screen stay; the next event or visit corrects them.
    }
  }

  /** Run a catch-up that waited for the first read. */
  protected flushCatchUp(): void {
    if (!this.catchUpPending || !this.isConnected) return;
    this.catchUpPending = false;
    void this.catchUp();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this.unsubscribe?.();
  }

  protected handleRunnerEvent(message: {
    type?: string;
    payload?: Partial<RunnerRecord>;
  }) {
    if (message.type === 'runner_deleted' && message.payload?.id) {
      this.removeRunner(message.payload.id);
      return;
    }
    if (message.type !== 'runner_updated' || !message.payload?.id) {
      return;
    }
    const incoming = message.payload as RunnerRecord;
    const index = this.runners.findIndex((row) => row.id === incoming.id);
    if (index === -1) {
      this.runners = [...this.runners, incoming];
      return;
    }
    const current = this.runners[index];
    // Console events carry the member view of the inventory (no version or
    // account host). Keep the fuller copy the API returned while the
    // inventory itself is unchanged.
    const sameInventory =
      !!incoming.harness_inventory &&
      incoming.harness_inventory.hash === current.harness_inventory?.hash;
    this.runners = [
      ...this.runners.slice(0, index),
      {
        ...current,
        ...incoming,
        registered_by_email:
          incoming.registered_by_email || current.registered_by_email,
        ...(sameInventory
          ? { harness_inventory: current.harness_inventory }
          : {}),
      },
      ...this.runners.slice(index + 1),
    ];
    if (
      incoming.harness_inventory &&
      !sameInventory &&
      this.inventoryHasHostDetails(current)
    ) {
      void this.refreshInventory(incoming.id, incoming.harness_inventory.hash);
    }
  }

  /** True when the API gave this viewer version or account host. */
  protected inventoryHasHostDetails(row: RunnerRecord): boolean {
    return (row.harness_inventory?.entries || []).some(
      (entry) => !!entry.version || !!entry.account_host
    );
  }

  /**
   * A changed inventory arrives as the member view. Owners and admins
   * re-read the runner so version and account host are not lost.
   */
  protected async refreshInventory(runnerId: string, hash: string) {
    try {
      const fresh = await getRunner(runnerId);
      this.runners = this.runners.map((row) =>
        row.id === runnerId && row.harness_inventory?.hash === hash
          ? {
              ...row,
              harness_inventory: fresh.harness_inventory,
              harness_inventory_updated_at: fresh.harness_inventory_updated_at,
            }
          : row
      );
    } catch {
      // Keep the member view; the next page load shows the full one.
    }
  }

  protected removeRunner(runnerId: string) {
    this.runners = this.runners.filter((row) => row.id !== runnerId);
    if (this.editingConcurrencyFor === runnerId) {
      this.editingConcurrencyFor = null;
    }
  }

  protected async handleDelete(row: RunnerRecord, force = false) {
    if (!this.claimRow(row.id)) return;
    const confirmed = await confirmDialog(
      force
        ? {
            title: 'Halt executions and delete runner',
            message: `Halt the executions ${row.name} is running and delete it?`,
            detail:
              'The running executions stop where they are. The runner token stops working. This cannot be undone.',
            confirmLabel: 'Halt and delete',
            variant: 'danger',
          }
        : {
            title: 'Delete runner',
            message: `Delete runner ${row.name}?`,
            detail:
              'Its token stops working and it disconnects. This cannot be undone.',
            confirmLabel: 'Delete runner',
            variant: 'danger',
          }
    );
    if (!confirmed) {
      this.releaseRow(row.id);
      return;
    }
    this.actionNotice = null;
    try {
      await deleteRunner(row.id, force);
      this.removeRunner(row.id);
    } catch (err) {
      this.actionNotice = {
        runnerId: row.id,
        text: err instanceof Error ? err.message : 'Failed to delete runner',
        conflict: err instanceof RunnerHasLeasesError,
      };
    } finally {
      this.releaseRow(row.id);
    }
  }

  protected async handleRotate(row: RunnerRecord) {
    if (!this.claimRow(row.id)) return;
    const confirmed = await confirmDialog({
      title: 'Rotate runner token',
      message: `Rotate the token for ${row.name}?`,
      detail:
        'The current token stops working and the runner disconnects. Run "preloop runner restart" on that machine to reconnect.',
      confirmLabel: 'Rotate token',
      variant: 'primary',
    });
    if (!confirmed) {
      this.releaseRow(row.id);
      return;
    }
    this.actionNotice = null;
    try {
      await rotateRunnerToken(row.id);
      // The new token is deliberately not shown: a runner service picks up a
      // fresh one on restart, and a secret on screen is one more to leak.
      this.actionNotice = {
        runnerId: row.id,
        text: 'Token rotated and the runner was disconnected. Run "preloop runner restart" on that machine to reconnect with a new token.',
      };
    } catch (err) {
      this.actionNotice = {
        runnerId: row.id,
        text:
          err instanceof Error ? err.message : 'Failed to rotate runner token',
      };
    } finally {
      this.releaseRow(row.id);
    }
  }

  protected static readonly loginLabels: Record<string, string> = {
    signed_in: 'signed in',
    signed_out: 'signed out',
    unknown: 'login unknown',
    not_applicable: 'no login',
  };

  protected static readonly governanceLabels: Record<string, string> = {
    governed: 'Governed (hooks and approvals)',
    partial: 'Partial (usage hooks or MCP only)',
    ungoverned: 'Ungoverned',
    unknown: 'Unknown',
  };

  protected static readonly billingLabels: Record<string, string> = {
    seat: 'Seat (not metered by gateway)',
    metered: 'Metered',
    unknown: 'Unknown',
  };

  protected static readonly supportLabels: Record<string, string> = {
    flows_and_sessions: 'Flows and sessions',
    flows_only: 'Flows',
    presence_only: 'Present only',
  };

  protected loginVariant(entry: HarnessInventoryEntry): string {
    if (!entry.enabled) return 'neutral';
    if (entry.login_state === 'signed_in') return 'success';
    if (entry.login_state === 'signed_out') return 'warning';
    return 'neutral';
  }

  /** Name, then owner and host on one muted line: who and where at a glance. */
  protected renderRunnerIdentity(row: RunnerRecord) {
    return html`<div class="runner-identity">
      <strong>${row.name}</strong>
      <div class="muted runner-where">
        <span title=${row.registered_by_email || ''}
          ><sl-icon name="person" aria-hidden="true"></sl-icon>
          ${runnerOwnerLabel(row)}</span
        >
        <span
          ><sl-icon name="pc-display" aria-hidden="true"></sl-icon>
          ${runnerHostLabel(row)}</span
        >
      </div>
    </div>`;
  }

  /** Minutes left on the hosted runner, which only Preloop Cloud has. */
  protected get hostedBalance(): number | null {
    return runsOnThisInstallation() ? null : this.hostedMinutesLeft;
  }

  /**
   * Preloop's hosted runner has no runner row of its own; when the account
   * can use it, it is listed first so the page shows every place a flow can
   * run.
   */
  protected renderHostedRow() {
    const minutes = this.hostedBalance;
    if (minutes === null) return nothing;
    const columns = this.fleetEnabled ? 10 : 9;
    return html`<tr class="hosted-row" data-runner-id="hosted">
      <td>
        <div class="runner-identity">
          <strong>Preloop hosted</strong>
          <div class="muted runner-where">
            <span
              ><sl-icon name="person" aria-hidden="true"></sl-icon> Managed by
              Preloop</span
            >
            <span
              ><sl-icon name="cloud" aria-hidden="true"></sl-icon> Preloop
              Cloud</span
            >
          </div>
        </div>
      </td>
      <td>
        ${
          minutes > 0
            ? html`<sl-badge class="chip presence" pill variant="success"
                >Available</sl-badge
              >`
            : html`<sl-badge class="chip presence" pill variant="warning"
                >Out of minutes</sl-badge
              >`
        }
      </td>
      <td class="muted" colspan=${columns - 2}>
        ${Math.max(0, Math.round(minutes))} hosted minutes left this period
      </td>
    </tr>`;
  }

  protected renderHarnesses(row: RunnerRecord) {
    const inventory = row.harness_inventory;
    if (!inventory) {
      return html`<span
        class="muted inventory-unknown"
        title="This runner has not reported its harnesses. Update the Preloop CLI on the host to see them."
        >Inventory unknown</span
      >`;
    }
    const unmanaged = (inventory.herdr?.agents ?? []).filter(
      (agent) => !agent.managed && !agent.runtime_session_id
    );
    if (inventory.entries.length === 0 && !unmanaged.length) {
      return html`<span class="muted">No harnesses found</span>`;
    }
    const updated = row.harness_inventory_updated_at || inventory.generated_at;
    return html`<div class="harnesses">
      ${unmanaged.map(
        (agent) =>
          html`<details class="harness" data-unmanaged-pane=${agent.pane_id}>
            <summary>
              ${agent.harness_kind}<sl-badge class="chip" pill variant="neutral"
                >Unmanaged agent</sl-badge
              >
            </summary>
            <dl>
              <dt>Directory</dt>
              <dd>${agent.cwd || 'Unknown'}</dd>
              <dt>Place</dt>
              <dd>
                ${agent.workspace_label || agent.workspace_id} /
                ${agent.tab_label || agent.tab_id}
              </dd>
              <dt>Pane</dt>
              <dd>
                ${agent.pane_label || agent.terminal_title || agent.pane_id}
              </dd>
            </dl>
            <p class="muted">
              Replies are not visible because no governed session is linked.
            </p>
          </details>`
      )}
      ${inventory.entries.map(
        (entry) =>
          html`<details class="harness" data-harness=${entry.harness}>
            <summary>
              <span>${entry.display_name}</span>
              <sl-badge class="chip" pill variant=${this.loginVariant(entry)}
                >${
                  entry.enabled
                    ? RunnersView.loginLabels[entry.login_state] ||
                      entry.login_state
                    : 'disabled'
                }</sl-badge
              >
            </summary>
            <dl>
              ${
                entry.version
                  ? html`<dt>Version</dt>
                      <dd>${entry.version}</dd>`
                  : nothing
              }
              ${
                entry.account_host
                  ? html`<dt>Account host</dt>
                      <dd>${entry.account_host}</dd>`
                  : nothing
              }
              <dt>Governance</dt>
              <dd>
                ${
                  RunnersView.governanceLabels[entry.governance] ||
                  entry.governance
                }
              </dd>
              <dt>Use</dt>
              <dd>
                ${
                  RunnersView.supportLabels[entry.support_level] ||
                  entry.support_level
                }
              </dd>
              <dt>Billing</dt>
              <dd>
                ${RunnersView.billingLabels[entry.billing] || entry.billing}
              </dd>
              ${
                entry.models.length
                  ? html`<dt>Models</dt>
                      <dd>
                        ${entry.models.map((model) => model.id).join(', ')}
                      </dd>`
                  : nothing
              }
              ${this.renderUseInFlow(row, entry)}
            </dl>
          </details>`
      )}
      ${
        updated
          ? html`<span class="muted" title=${formatLocalDateTime(updated)}
              >Reported ${formatRelativeTime(updated)}</span
            >`
          : nothing
      }
    </div>`;
  }

  /**
   * Point a runner's signed-in Cursor at the flow form, which preselects
   * "Cursor on my runner" and this runner.
   */
  protected renderUseInFlow(row: RunnerRecord, entry: HarnessInventoryEntry) {
    if (entry.harness !== 'cursor_cli') return nothing;
    const choice = hostExecRunnerChoices([row], 'cursor_cli')[0];
    if (!choice) return nothing;
    const token = runnerToken(row);
    return html`<dt>Flows</dt>
      <dd>
        <a
          data-use-in-flow
          href="/console/flows/new?agent_type=cursor&runner_pool=${encodeURIComponent(token)}"
          >Use Cursor on this runner in a new flow</a
        >
      </dd>`;
  }

  protected async setScheduling(
    row: RunnerRecord,
    settings: { paused?: boolean; accept_untagged?: boolean }
  ): Promise<void> {
    if (!this.claimRow(row.id)) return;
    try {
      const updated = await updateRunnerScheduling(row.id, settings);
      this.runners = this.runners.map((runner) =>
        runner.id === row.id ? updated : runner
      );
    } catch (error) {
      this.error = error instanceof Error ? error.message : String(error);
    } finally {
      this.releaseRow(row.id);
    }
  }

  protected async setConsent(
    row: RunnerRecord,
    value: FlowExecutionConsent
  ): Promise<void> {
    if (!this.claimRow(row.id)) return;
    this.consentError = null;
    try {
      const updated = await updateRunnerConsent(row.id, value);
      this.runners = this.runners.map((runner) =>
        runner.id === row.id ? updated : runner
      );
    } catch (error) {
      this.consentError = {
        runnerId: row.id,
        message: error instanceof Error ? error.message : String(error),
      };
    } finally {
      this.releaseRow(row.id);
    }
  }

  protected renderConsent(row: RunnerRecord) {
    const owner =
      this.currentUserId != null &&
      row.registered_by_user_id === this.currentUserId;
    return html`<owner-consent-control
        compact
        label=${FLOW_CONSENT_LABEL}
        value=${row.flow_execution_consent ?? 'ask_me'}
        .options=${FLOW_CONSENT_OPTIONS}
        ?editable=${owner}
        ?saving=${this.isBusy(row.id)}
        ownerOnly=${owner ? '' : FLOW_CONSENT_OWNER_ONLY}
        error=${this.consentError?.runnerId === row.id ? this.consentError.message : ''}
        @consent-change=${(
          event: CustomEvent<{ value: FlowExecutionConsent }>
        ) => void this.setConsent(row, event.detail.value)}
      ></owner-consent-control
      >${owner ? this.renderFlowGrants(row) : nothing}`;
  }

  protected async revokeFlowGrant(grant: RunnerFlowGrant): Promise<void> {
    this.consentError = null;
    try {
      await revokeRunnerFlowGrant(grant.id);
      this.flowGrants = this.flowGrants.filter((row) => row.id !== grant.id);
    } catch (error) {
      this.consentError = {
        runnerId: grant.runner_id,
        message: error instanceof Error ? error.message : String(error),
      };
    }
  }

  /** "Always allowed" flows on this runner, each revocable by its owner. */
  protected renderFlowGrants(row: RunnerRecord) {
    const grants = this.flowGrants.filter(
      (grant) => grant.runner_id === row.id
    );
    if (!grants.length) return nothing;
    return html`<ul class="flow-grants" aria-label="Always allowed flows">
      ${grants.map(
        (grant) =>
          html`<li class="flow-grant">
            <span>Always allowed: ${grant.flow_name || 'a flow'}</span>
            <sl-button
              class="revoke-flow-grant"
              size="small"
              variant="text"
              @click=${() => void this.revokeFlowGrant(grant)}
              >Revoke</sl-button
            >
          </li>`
      )}
    </ul>`;
  }

  protected renderActions(row: RunnerRecord) {
    const busy = this.isBusy(row.id);
    return html`
      <div class="actions">
        <sl-button
          class="pause-runner"
          size="small"
          ?disabled=${busy}
          @click=${() => void this.setScheduling(row, { paused: !row.paused })}
          >${row.paused ? 'Resume runner' : 'Pause runner'}</sl-button
        >
        <sl-button
          class="accept-untagged"
          size="small"
          ?disabled=${busy}
          aria-pressed=${String(row.accept_untagged === true)}
          @click=${() => void this.setScheduling(row, { accept_untagged: !row.accept_untagged })}
          >Untagged jobs: ${row.accept_untagged ? 'on' : 'off'}</sl-button
        >

        ${
          row.ephemeral
            ? nothing
            : html`<sl-button
                class="new-session"
                size="small"
                variant="primary"
                outline
                ?disabled=${busy || row.paused || !this.isPresent(row.status)}
                title="Start a session with an agent installed on this runner"
                @click=${() => (this.sessionRunnerId = row.id)}
                >New session</sl-button
              >`
        }
        <sl-button
          class="rotate-token"
          size="small"
          ?disabled=${busy}
          @click=${() => void this.handleRotate(row)}
          >Rotate token</sl-button
        >
        <sl-button
          class="delete-runner"
          size="small"
          variant="danger"
          outline
          ?disabled=${busy}
          @click=${() => void this.handleDelete(row)}
          >Delete</sl-button
        >
      </div>
    `;
  }

  protected renderActionNotice(row: RunnerRecord) {
    const notice = this.actionNotice;
    if (!notice || notice.runnerId !== row.id) {
      return nothing;
    }
    return html`
      <tr class="action-notice">
        <td colspan="10">
          <span class="action-notice-text">${notice.text}</span>
          ${
            notice.conflict
              ? html`<sl-button
                  class="force-delete"
                  size="small"
                  variant="danger"
                  ?disabled=${this.isBusy(row.id)}
                  @click=${() => void this.handleDelete(row, true)}
                  >Force delete</sl-button
                >`
              : nothing
          }
        </td>
      </tr>
    `;
  }

  protected async load() {
    this.loading = true;
    this.error = null;
    try {
      const [runners, account, profile, grants] = await Promise.all([
        getRunners(),
        getAccountOrganization().catch(() => null),
        getUserProfile().catch(() => null),
        listRunnerFlowGrants().catch(() => [] as RunnerFlowGrant[]),
      ]);
      this.runners = runners;
      this.flowGrants = Array.isArray(grants) ? grants : [];
      this.currentUserId = profile?.id ?? null;
      this.permissions = profile?.permissions;
      this.defaultRunnerPool = account?.default_runner_pool ?? null;
      this.hostedMinutesLeft = account?.hosted_minutes_remaining ?? null;
    } catch (err) {
      this.error =
        err instanceof Error ? err.message : 'Failed to load runners';
    } finally {
      this.loading = false;
      this.flushCatchUp();
    }
  }

  protected async handleDefaultPoolChange(
    event: CustomEvent<{ value: string | null }>
  ) {
    const raw = (event.detail?.value || '').trim();
    const next = !raw || raw === AUTO_RUNNER_POOL ? null : raw;
    const previous = this.defaultRunnerPool;
    this.defaultRunnerPool = next;
    this.savingDefault = true;
    this.defaultError = null;
    try {
      const updated = await updateAccountOrganization({
        default_runner_pool: next,
      });
      this.defaultRunnerPool = updated.default_runner_pool ?? null;
    } catch (err) {
      this.defaultRunnerPool = previous;
      this.defaultError =
        err instanceof Error ? err.message : 'Failed to save default runner';
    } finally {
      this.savingDefault = false;
    }
  }

  protected renderDefaultPoolControl() {
    if (!hasPermission(this.permissions, 'manage_account')) {
      return html`
        <div
          class="default-pool"
          tabindex="-1"
          data-testid="default-pool-readonly"
        >
          <p>
            Default runner pool:
            <strong
              >${resolveAccountPoolLabel(
                this.defaultRunnerPool,
                this.runners
              )}</strong
            >
          </p>
          <p class="muted">
            Changing the default runner pool needs the manage account
            permission.
          </p>
        </div>
      `;
    }
    return html`
      <div class="default-pool" tabindex="-1">
        <preloop-runner-pool-select
          label="Default runner pool"
          .helpText=${'Applies to every flow that does not pin a runner.'}
          context="account"
          .value=${this.defaultRunnerPool}
          .runners=${this.runners}
          .accountPool=${this.defaultRunnerPool}
          .hostedMinutesLeft=${this.hostedMinutesLeft}
          ?disabled=${this.savingDefault}
          @pool-change=${this.handleDefaultPoolChange}
        ></preloop-runner-pool-select>
        ${
          this.defaultError
            ? html`<p class="muted">${this.defaultError}</p>`
            : nothing
        }
      </div>
    `;
  }

  /**
   * Discovery freshness: the last successful scan, the next attempt and what
   * the scan covered. Distinct from flow placement ("Next run").
   */
  protected renderDiscoveryStatus(row: RunnerRecord) {
    const status = row.capabilities?.discovery_status;
    if (!status) return nothing;
    // Short lines keep the table's columns where they were; the full
    // sentences are in the title and on the device page.
    const title = [
      discoveryScheduleText(status),
      status.coverage ? discoveryCoverageText(status.coverage) : '',
      status.last_success
        ? `Last successful scan ${formatLocalDateTime(status.last_success)}`
        : '',
      status.next_attempt
        ? `Next attempt ${formatLocalDateTime(status.next_attempt)}`
        : '',
    ]
      .filter(Boolean)
      .join('\n');
    return html`<div
      class="discovery-status"
      data-testid="runner-discovery"
      title=${title}
    >
      ${discoveryRowLines(status).map((line) => html`<div>${line}</div>`)}
    </div>`;
  }

  /** "online" is a wire value; "Online" is what a person reads. */
  protected statusLabel(status: string): string {
    const raw = (status || '').trim();
    if (!raw) return 'Unknown';
    return raw.charAt(0).toUpperCase() + raw.slice(1).toLowerCase();
  }

  /** Online or busy: a runner that is actually connected right now. */
  protected isPresent(status: string): boolean {
    const value = (status || '').toLowerCase();
    return value === 'online' || value === 'busy';
  }

  protected statusVariant(status: string): string {
    switch ((status || '').toLowerCase()) {
      case 'online':
        return 'success';
      // Busy and idle are states, not outcomes (DESIGN.md Chips): neutral.
      case 'busy':
      case 'idle':
        return 'neutral';
      default:
        return 'neutral';
    }
  }

  /** Slots dispatch may use: the process can lower the owner's ceiling. */
  protected capacityOf(row: RunnerRecord): number {
    const capacity = row.capacity ?? row.concurrency ?? 1;
    return Math.max(1, Number(capacity) || 1);
  }

  protected runningIdsOf(row: RunnerRecord): string[] {
    const ids = row.running_execution_ids;
    if (ids && ids.length > 0) {
      return ids;
    }
    return row.current_execution_id ? [row.current_execution_id] : [];
  }

  protected async saveConcurrency(row: RunnerRecord, raw: string) {
    const requested = Number.parseInt(raw, 10);
    if (
      !Number.isFinite(requested) ||
      requested < 1 ||
      requested > RunnersView.maxConcurrency
    ) {
      this.concurrencyError = `Choose between 1 and ${RunnersView.maxConcurrency} slots.`;
      return;
    }
    this.savingConcurrency = true;
    this.concurrencyError = null;
    try {
      const updated = await updateRunnerConcurrency(row.id, requested);
      const index = this.runners.findIndex((entry) => entry.id === row.id);
      if (index !== -1) {
        this.runners = [
          ...this.runners.slice(0, index),
          { ...this.runners[index], ...updated },
          ...this.runners.slice(index + 1),
        ];
      }
      this.editingConcurrencyFor = null;
    } catch (err) {
      this.concurrencyError =
        err instanceof Error ? err.message : 'Failed to update runner slots';
    } finally {
      this.savingConcurrency = false;
    }
  }

  protected renderSlots(row: RunnerRecord) {
    const running = Math.max(0, Number(row.running_count ?? 0) || 0);
    const capacity = this.capacityOf(row);
    if (this.editingConcurrencyFor === row.id) {
      return html`
        <div class="slot-edit">
          <sl-input
            aria-label="Runner concurrency"
            type="number"
            size="small"
            min="1"
            max=${RunnersView.maxConcurrency}
            value=${String(row.concurrency ?? capacity)}
            ?disabled=${this.savingConcurrency}
            @keydown=${(event: KeyboardEvent) => {
              if (event.key === 'Enter') {
                const input = event.currentTarget as SlInput;
                void this.saveConcurrency(row, input.value);
              }
            }}
          ></sl-input>
          <sl-button
            size="small"
            variant="primary"
            ?disabled=${this.savingConcurrency}
            @click=${(event: Event) => {
              const input = (
                event.currentTarget as HTMLElement
              ).parentElement?.querySelector('sl-input') as SlInput | null;
              void this.saveConcurrency(row, input?.value ?? '');
            }}
            >Save</sl-button
          >
          <sl-button
            size="small"
            @click=${() => {
              this.editingConcurrencyFor = null;
              this.concurrencyError = null;
            }}
            >Cancel</sl-button
          >
        </div>
        ${
          this.concurrencyError
            ? html`<div class="muted">${this.concurrencyError}</div>`
            : nothing
        }
      `;
    }
    return html`
      <div class="slots">
        <span class="slot-count">${running} / ${capacity}</span>
        <sl-button
          size="small"
          variant="text"
          @click=${() => {
            this.editingConcurrencyFor = row.id;
            this.concurrencyError = null;
          }}
          >Edit</sl-button
        >
      </div>
      ${
        row.reported_concurrency != null &&
        row.concurrency != null &&
        row.reported_concurrency < row.concurrency
          ? html`<div class="muted">
              Runner process reports ${row.reported_concurrency}
            </div>`
          : nothing
      }
    `;
  }

  /**
   * `?runner=<id>` from a link elsewhere (a device page, say). The router constructs
   * the view before it writes the destination URL and reuses it between
   * queries, so the id comes from the route, not from construction time.
   */
  @state() protected linkedRunnerId = '';
  protected linkedRunnerShown = false;

  onBeforeEnter(context: { search: string }): void {
    this.linkedRunnerId =
      new URLSearchParams(context.search).get('runner') || '';
    this.linkedRunnerShown = false;
  }

  updated(): void {
    if (!this.linkedRunnerId || this.linkedRunnerShown) return;
    const row = this.shadowRoot?.querySelector(
      `tr[data-runner-id="${CSS.escape(this.linkedRunnerId)}"]`
    );
    if (!row) return;
    this.linkedRunnerShown = true;
    row.scrollIntoView?.({ block: 'center' });
  }

  protected jumpTo(section: 'inventory' | 'pool'): void {
    const target = this.renderRoot.querySelector<HTMLElement>(
      section === 'pool' ? '.default-pool' : '.table-scroll, .empty-state'
    );
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: 'start' });
  }

  render() {
    if (this.grouped) return this.renderGroupedFrame(this.grouped);
    return this.renderLegacy();
  }

  /**
   * The new console's header sits on the routed element itself: only there
   * does the frame give it the Flows, Proposals, Trackers and Runners tabs.
   */
  protected renderGroupedFrame(session: FlowListSession) {
    const manage = hasPermission(session.permissions, 'execute_flows');
    return html`<view-header
        headerText="Runners"
        description="See who can accept new work."
        width="extra-wide"
      >
        <div slot="main-column" class="grouped-actions">
          ${
            this.fleetEnabled
              ? html`<sl-button href=${fleetHref()}>Device fleet</sl-button>`
              : nothing
          }
          ${
            manage && hasPermission(session.permissions, 'view_flows')
              ? html`<sl-button
                  variant="primary"
                  class="add-runner"
                  @click=${(event: Event) =>
                    this.renderRoot
                      .querySelector<
                        HTMLElement & { openAdd(t?: HTMLElement): void }
                      >('console-runners-page')
                      ?.openAdd(event.currentTarget as HTMLElement)}
                  >Add runner</sl-button
                >`
              : nothing
          }
        </div>
      </view-header>
      <console-runners-page
        .session=${session}
        .linkedRunner=${this.linkedRunnerId}
      ></console-runners-page>`;
  }

  protected renderLegacy() {
    return html`
      <view-header
        headerText="Runners"
        description=${runsOnThisInstallation() ? 'Private runners connected to this account. Other runs stay on this installation.' : 'Self-hosted CLI runners and Preloop hosted runs for this account.'}
        >${this.fleetEnabled ? html`<a slot="main-column" href=${fleetHref()}>Device fleet</a>` : nothing}</view-header
      >
      ${
        this.loading || this.error
          ? nothing
          : html` <nav class="jumps" aria-label="Jump to runner section">
              <sl-button size="small" @click=${() => this.jumpTo('inventory')}
                >Runner inventory</sl-button
              >
              <sl-button size="small" @click=${() => this.jumpTo('pool')}
                >Default runner pool</sl-button
              >
            </nav>`
      }
      <runner-compliance></runner-compliance>
      ${this.loading ? nothing : this.renderDefaultPoolControl()}
      ${
        this.loading
          ? html`<sl-spinner></sl-spinner>`
          : this.error
            ? html`<sl-alert
                variant="danger"
                open
                role="alert"
                class="load-error"
              >
                <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                <strong>Could not load runners</strong><br />
                ${this.error}
                <div class="load-error-actions">
                  <sl-button size="small" @click=${() => void this.load()}
                    >Try again</sl-button
                  >
                </div>
              </sl-alert>`
            : this.runners.length === 0 && this.hostedBalance === null
              ? html`
                  <p class="empty-state" tabindex="-1">
                    <span>No runners registered. Start one:</span>
                    <span class="empty-command">
                      <code>preloop runner fg --labels local</code>
                      <sl-copy-button
                        value="preloop runner fg --labels local"
                      ></sl-copy-button>
                    </span>
                    <a
                      class="empty-docs"
                      href="https://docs.preloop.ai/guide/runners"
                      target="_blank"
                      rel="noopener noreferrer"
                      >Runner docs</a
                    >
                  </p>
                `
              : html`
                  <!-- Ten columns do not fit a phone: the table scrolls
                       sideways inside this box instead of the whole page. -->

                  <div class="table-scroll" tabindex="-1">
                    <table>
                      <thead>
                        <tr>
                          <th>Runner</th>
                          <th>Status</th>
                          <th>Harnesses</th>
                          <th>Labels</th>
                          <th>Flow runs</th>
                          ${this.fleetEnabled ? html`<th>Device</th>` : nothing}
                          <th>Last heartbeat</th>
                          <th>Running / slots</th>
                          <th>Executions</th>
                          <th>Actions</th>
                        </tr>
                      </thead>
                      <tbody>
                        ${this.renderHostedRow()}
                        ${this.runners.map(
                          (row) => html`
                            <tr
                              data-runner-id=${row.id}
                              class=${row.id === this.linkedRunnerId ? 'linked' : ''}
                              aria-current=${row.id === this.linkedRunnerId ? 'true' : 'false'}
                            >
                              <td>
                                ${this.renderRunnerIdentity(row)}
                                ${this.renderDiscoveryStatus(row)}
                              </td>
                              <td>
                                <sl-badge
                                  class="chip presence"
                                  pill
                                  variant=${this.statusVariant(
                                    runnerPresence(row)
                                  )}
                                  title=${presenceTooltip(row)}
                                >
                                  ${this.statusLabel(runnerPresence(row))}
                                </sl-badge>
                                ${
                                  row.capabilities?.discovery_failure
                                    ? html`
                                        <div>
                                          Discovery failed:
                                          ${row.capabilities.discovery_failure.reason}${row.capabilities.discovery_failure.http_status ? ` (HTTP ${row.capabilities.discovery_failure.http_status})` : ''}
                                        </div>
                                        <div>
                                          Next attempt
                                          <time
                                            datetime=${row.capabilities.discovery_failure.next_attempt}
                                            >${formatLocalDateTime(row.capabilities.discovery_failure.next_attempt)}</time
                                          >
                                        </div>
                                      `
                                    : nothing
                                }
                                ${
                                  /*
                                   * An ephemeral runner is only worth pointing
                                   * out while it is here: the row vanishes with
                                   * the CI job, so a reader seeing this badge
                                   * knows not to expect it back.
                                   */
                                  row.ephemeral && this.isPresent(row.status)
                                    ? html`<sl-badge
                                        class="chip"
                                        pill
                                        variant="neutral"
                                        title="One-shot CI runner. It unregisters when its job ends."
                                        >ephemeral</sl-badge
                                      >`
                                    : nothing
                                }
                              </td>
                              <td>${this.renderHarnesses(row)}</td>
                              <td>
                                <div class="labels">
                                  ${(row.labels || []).map(
                                    (label) =>
                                      html`<sl-badge
                                        class="tag-chip"
                                        variant="neutral"
                                        pill
                                        ><sl-icon name="tag"></sl-icon
                                        >${label}</sl-badge
                                      >`
                                  )}
                                </div>
                              </td>
                              <td>${this.renderConsent(row)}</td>
                              ${this.fleetEnabled ? html`<td>${row.ephemeral ? 'Ephemeral' : html`<a href=${fleetHref(row.workstation_fingerprint ? `fp:${row.workstation_fingerprint}` : `runner:${row.id}`)}>Device</a>`}</td>` : nothing}
                              <td class="muted">
                                ${
                                  row.last_heartbeat
                                    ? html`<span
                                        title=${formatLocalDateTime(
                                          row.last_heartbeat
                                        )}
                                        >${formatRelativeTime(
                                          row.last_heartbeat
                                        )}</span
                                      >`
                                    : '-'
                                }
                              </td>
                              <td>${this.renderSlots(row)}</td>
                              <td>
                                ${
                                  this.runningIdsOf(row).length === 0
                                    ? html`<span class="muted">Idle</span>`
                                    : html`<div class="executions">
                                        ${this.runningIdsOf(row).map(
                                          (executionId) =>
                                            html`<a
                                              href=${consoleHref(`/console/flows/executions/${executionId}`)}
                                              >${executionId.slice(0, 8)}…</a
                                            >`
                                        )}
                                      </div>`
                                }
                              </td>
                              <td>${this.renderActions(row)}</td>
                            </tr>
                            ${this.renderActionNotice(row)}
                          `
                        )}
                      </tbody>
                    </table>
                  </div>
                `
      }
      <new-runner-session-dialog
        runner-id=${this.sessionRunnerId}
        ?open=${Boolean(this.sessionRunnerId)}
        @runner-session-dialog-hide=${() => (this.sessionRunnerId = '')}
        @runner-session-started=${(e: CustomEvent<RunnerSessionStarted>) =>
          Router.go(
            consoleHref(
              `/console/runtime-sessions?sessionId=${encodeURIComponent(
                e.detail.session_id
              )}`
            )
          )}
      ></new-runner-session-dialog>
      <capability-extension
        name="runner-pools"
        .context=${{ pools: this.poolNames().join(',') }}
      ></capability-extension>
      <capability-extension
        name="runner-sharing"
        .context=${{
          runnerId: new URLSearchParams(window.location.search).get('sharing'),
          runners: this.runners
            .filter((row) => Boolean(row.registered_by_user_id))
            .map((row) => ({
              id: row.id,
              name: row.name,
              owner_user_id: row.registered_by_user_id,
            })),
        }}
      ></capability-extension>
    `;
  }

  /** Pool names are runner labels; the same label on two runners is one pool. */
  protected poolNames(): string[] {
    const names = new Set<string>();
    for (const row of this.runners) {
      for (const label of row.labels || []) names.add(label);
    }
    return [...names].sort();
  }
}
