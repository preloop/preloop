import { isNewConsole } from '../../../utils/console-preferences';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../../console-session';
import { hasPermission } from '../../../permissions';
import { settingsStyles, settingsBadge } from './settings-sections';
import { DraftPreview, draftStyles } from './draft-preview';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import { ConsoleStatus } from '../../../controllers/console-status';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { activateKillSwitch, deactivateKillSwitch } from '../../../api';
import type {
  KillSwitchScope,
  KillSwitchScopeState,
  KillSwitchStatus,
} from '../../../types';
import {
  refreshKillSwitch,
  setKillSwitchStatus,
  subscribeKillSwitch,
} from '../../../services/kill-switch-store';
import consoleStyles from '../../../styles/console-styles.css?inline';
import '../../../components/view-header.ts';
import { confirmDialog } from '../../../components/confirm-dialog';
import { formatRelativeTime, parseUTCDate } from '../../../utils/date';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';

/**
 * Emergency controls: the account kill switch (#157).
 *
 * Its own page, and not a card halfway down the account page, for one
 * reason: the person who needs it is in a hurry and is not reading. A page
 * with one purpose can be reached from the sidebar, linked to from a runbook
 * and opened without scrolling past an organisation name field, a
 * subscription and a usage table.
 *
 * Nothing here is billing. The kill switch is part of the open-source
 * console and works identically without the billing plugin, so this page
 * carries no plan gate.
 */
@customElement('emergency-view')
export class EmergencyView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private _haltStatus: KillSwitchStatus | null = null;
  /**
   * Whether `_haltStatus` can be trusted. Until the first read succeeds the
   * page does not know whether agents are halted, and it must not show the
   * "not halted" form: an operator would halt twice, or believe a halted
   * account is live.
   */
  @state() private _statusState: 'loading' | 'unknown' | 'known' = 'loading';
  @state() private _haltReason = '';
  @state() private _haltBusy = false;
  @state() private _haltError: string | null = null;

  private static readonly HALT_SCOPE_LABELS: Record<KillSwitchScope, string> = {
    gateway: 'Model requests',
    tools: 'Tool calls',
    flows: 'Flow executions',
  };

  private _unsubscribeHalt?: () => void;
  private release?: () => void;
  private readonly examples = new DraftPreview(
    this,
    () => {
      const session = currentConsoleSession();
      const status = this._haltStatus;
      if (
        !session?.enabled ||
        !isNewConsole() ||
        !this.selected.length ||
        this._statusState !== 'known' ||
        !status ||
        status.account_id !== session.cache.scope.account ||
        !hasPermission(session.permissions, 'manage_kill_switch')
      )
        return null;
      return {
        path: '/account/kill-switch/preview',
        body: {
          expected_account_id: session.cache.scope.account,
          expected_user_id: session.cache.scope.effectivePerson,
          expected_activation: Object.fromEntries(
            status.scopes.map((row) => [row.scope, row.activated_at])
          ),
          scopes: this.selected,
        },
      };
    },
    () => {
      this.selected = [];
      this._haltError =
        'The stop or your access changed. Check the current status.';
      void this._refreshHaltStatus();
    }
  );

  connectedCallback() {
    super.connectedCallback();
    void consoleSessionReady().then((session) => {
      if (!this.isConnected) return;
      if (session?.enabled) {
        this.release = session.cache.onDispose(() => {
          this._unsubscribeHalt?.();
          this._haltStatus = null;
          this._statusState = 'unknown';
          this.selected = [];
          this._haltReason = this.receipt = '';
          this._haltError = null;
        });
        if (
          this._haltStatus?.active &&
          this._haltStatus.account_id !== session.cache.scope.account
        ) {
          this._applyHaltStatus(null, false);
        }
      }
      this.requestUpdate();
    });
    if (!this._haltStatus) this._statusState = 'loading';
    // The same shared read the console banner uses: one request for both.
    this._unsubscribeHalt = subscribeKillSwitch((status, failed) =>
      this._applyHaltStatus(status, failed)
    );
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._unsubscribeHalt?.();
    this.release?.();
    this._unsubscribeHalt = undefined;
  }

  /** Ask again now, for the Retry button. */
  private async _refreshHaltStatus() {
    await refreshKillSwitch({ force: true });
  }

  /**
   * Take a kill-switch read. A failed read keeps a state already read; with
   * nothing read yet the state is unknown, never "not halted".
   */
  private _applyHaltStatus(status: KillSwitchStatus | null, failed: boolean) {
    const session = currentConsoleSession();
    if (
      session?.enabled &&
      status &&
      (status.active || status.account_id) &&
      status.account_id !== session.cache.scope.account
    ) {
      status = null;
    }
    if (failed || !status) {
      if (failed) console.warn('Failed to read the kill switch status');
      if (isNewConsole() || !this._haltStatus) this._statusState = 'unknown';
      if (isNewConsole()) {
        this.selected = [];
        if (!status) this._haltStatus = null;
      }
      return;
    }
    this.selected = this.selected.filter((scope) => {
      const previous = this._haltStatus?.scopes.find(
        (row) => row.scope === scope
      );
      const current = status.scopes.find((row) => row.scope === scope);
      return (
        !!previous &&
        !!current &&
        this._haltStatus?.account_id === status.account_id &&
        previous.operation_id === current.operation_id &&
        previous.activated_at === current.activated_at
      );
    });
    this._haltStatus = status;
    this._statusState = 'known';
  }

  private async _confirmHalt() {
    const scopes = Object.values(EmergencyView.HALT_SCOPE_LABELS)
      .map((label) => `• ${label}`)
      .join('\n');
    const confirmed = await confirmDialog({
      title: 'Halt agent activity?',
      message: `This blocks, for the whole account, within five seconds:\n${scopes}`,
      detail:
        'Running managed flows receive stop requests. You can resume each scope separately afterwards.',
      confirmLabel: 'Halt now',
      variant: 'danger',
    });
    if (confirmed) await this._handleHalt();
  }

  private async _handleHalt() {
    this._haltBusy = true;
    this._haltError = null;
    try {
      this._haltStatus = await activateKillSwitch({
        reason: this._haltReason.trim() || null,
      });
      setKillSwitchStatus(this._haltStatus);
      this._statusState = 'known';
      this._haltReason = '';
      this.dispatchEvent(
        new CustomEvent('kill-switch-changed', {
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      this._haltError =
        (error as Error).message || 'Failed to activate the halt.';
    } finally {
      this._haltBusy = false;
    }
  }

  private async _handleResume(scopes: KillSwitchScope[]) {
    this._haltBusy = true;
    this._haltError = null;
    try {
      this._haltStatus = await deactivateKillSwitch({
        scopes,
        reason: this._haltReason.trim() || null,
      });
      setKillSwitchStatus(this._haltStatus);
      this._statusState = 'known';
      this.dispatchEvent(
        new CustomEvent('kill-switch-changed', {
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      this._haltError = (error as Error).message || 'Failed to lift the halt.';
    } finally {
      this._haltBusy = false;
    }
  }

  @state() private selected: KillSwitchScope[] = [];
  @state() private receipt = '';
  private readonly areas: Record<KillSwitchScope, string> = {
    gateway: 'Model gateway',
    tools: 'Tools',
    flows: 'Flow starts',
  };

  private get account(): string {
    return (
      this._haltStatus?.account_name ||
      currentConsoleSession()?.cache.scope.account ||
      'Current account'
    );
  }

  /**
   * What a resume of these areas has not compared, in words. The comparison
   * is evidence, never a gate: after a false alarm it must be possible to
   * resume while it is slow or down, knowing what was not looked at.
   */
  private unchecked(scopes: KillSwitchScope[]): string {
    const compared =
      this.examples.ready &&
      scopes.length === this.selected.length &&
      scopes.every((scope) => this.selected.includes(scope));
    if (compared) return '';
    const why =
      scopes.length !== this.selected.length || this.examples.state === 'none'
        ? 'were not compared'
        : this.examples.state === 'failed'
          ? 'could not be compared'
          : 'are still being compared';
    return `Not checked: example requests ${why}, so what new work in ${scopes
      .map((scope) => this.areas[scope])
      .join(', ')} will be allowed, held or blocked is not shown.`;
  }

  private async changeAreas(
    resume: boolean,
    event: Event,
    all = false
  ): Promise<void> {
    const session = currentConsoleSession();
    if (
      this._haltBusy ||
      !session?.enabled ||
      !hasPermission(session.permissions, 'manage_kill_switch')
    )
      return;
    const reviewed = this._haltStatus;
    const scopes = all
      ? (reviewed?.scopes ?? []).map((row) => row.scope)
      : [...this.selected];
    const reason = this._haltReason.trim();
    const account = this.account;
    if (resume && (!scopes.length || this._statusState !== 'known')) return;
    const label = !resume
      ? 'Stop everything'
      : all
        ? 'Resume all'
        : 'Resume selected';
    const stillStopped = (reviewed?.scopes.length ?? 0) > scopes.length;
    const confirmed = await confirmDialog({
      title: label,
      returnFocusOnCancel: event.currentTarget as HTMLElement,
      message: resume
        ? `Resume ${scopes.map((scope) => this.areas[scope]).join(', ')} in ${account}?`
        : `Block new model calls, tools and flow starts in ${account}?`,
      detail: [
        resume && this.unchecked(scopes),
        resume
          ? `Current rules will apply. ${stillStopped ? 'Other stopped areas remain blocked. ' : ''}Interrupted work will not restart.`
          : 'Running flows receive stop requests. Work already sent to a provider may finish. Only a person can resume work.',
        reason && 'Reason: ' + reason,
      ]
        .filter(Boolean)
        .join('\n'),
      confirmLabel: label,
      variant: resume ? 'primary' : 'danger',
    });
    if (!confirmed || !this.isConnected) return;
    const current = currentConsoleSession();
    if (
      !current?.enabled ||
      !hasPermission(current.permissions, 'manage_kill_switch') ||
      session.cache !== current.cache ||
      account !== this.account ||
      (resume &&
        (this._statusState !== 'known' ||
          (!all && scopes.join() !== this.selected.join()) ||
          this._haltStatus?.scopes.length !== reviewed?.scopes.length ||
          reviewed?.scopes.some(
            (row) =>
              !this._haltStatus?.scopes.some(
                (currentRow) =>
                  currentRow.scope === row.scope &&
                  currentRow.operation_id === row.operation_id &&
                  currentRow.activated_at === row.activated_at
              )
          )))
    ) {
      this._haltError = 'The account or stop changed. Review it again.';
      return;
    }
    this._haltBusy = true;
    this.receipt = '';
    this._haltError = null;
    try {
      const target = {
        reason: reason || null,
        expected_account_id: session.cache.scope.account,
      };
      const expected_activation = Object.fromEntries(
        (reviewed?.scopes ?? [])
          .filter((row) => scopes.includes(row.scope) && row.activated_at)
          .map((row) => [row.scope, row.activated_at!])
      );
      const result = resume
        ? await deactivateKillSwitch({ ...target, scopes, expected_activation })
        : await activateKillSwitch(target);
      if (session.cache.disposed) return;
      setKillSwitchStatus(result);
      this.selected = [];
      this._haltReason = '';
      const latest = await refreshKillSwitch({ force: true });
      if (session.cache.disposed) return;
      if (
        this._statusState !== 'known' ||
        !latest ||
        (resume
          ? latest.scopes.some((item) => scopes.includes(item.scope))
          : latest.scopes.length !== 3)
      ) {
        this._haltError =
          'Could not verify every area. Check the latest status.';
      } else {
        this.receipt = resume
          ? `${all ? 'All areas' : 'Selected areas'} resumed. Interrupted work stays stopped.`
          : 'New calls and starts are blocked. Check running work below.';
      }
    } catch {
      if (session.cache.disposed) return;
      await refreshKillSwitch({ force: true });
      this._haltError =
        'Could not confirm the change. Check the current status before trying again.';
    } finally {
      this._haltBusy = false;
    }
  }

  private renderEmergency() {
    const stale = this._statusState === 'unknown';
    const busy = this._statusState === 'loading';
    const status = this._haltStatus;
    const halted = status?.scopes ?? [];
    const session = currentConsoleSession();
    const canAudit =
      session && hasPermission(session.permissions, 'view_audit_logs');
    if (
      session?.enabled &&
      !hasPermission(session.permissions, 'manage_kill_switch')
    )
      return html` <view-header headerText="Emergency stop"></view-header>
        <section class="settings-panel settings-body" role="alert">
          An account admin can grant access to Emergency stop.
        </section>`;
    const full = halted.length === 3 && !stale;
    const state = busy
      ? 'Checking current coverage…'
      : stale
        ? 'Status unknown'
        : full
          ? 'All new calls and starts are blocked.'
          : halted.length
            ? 'Some areas are stopped.'
            : 'All three areas are accepting requests.';
    return html` <view-header headerText="Emergency stop" description=${state}>
        ${
          !full
            ? html`<sl-button
                slot="main-column"
                class="settings-button"
                size="small"
                variant="danger"
                outline
                ?disabled=${busy || this._haltBusy}
                @click=${(event: Event) => this.changeAreas(false, event)}
                >Stop everything</sl-button
              >`
            : nothing
        }
      </view-header>
      <div class="column-layout dashboard">
        <div class="main-column">
          <section class="settings-panel">
            <h2>${this.account}</h2>
            <div class="settings-body">
              <sl-textarea
                rows="2"
                label="Reason for the audit log (optional)"
                maxlength="500"
                .value=${this._haltReason}
                ?disabled=${this._haltBusy}
                @sl-input=${(event: Event) => (this._haltReason = (event.target as HTMLTextAreaElement).value)}
              ></sl-textarea>
              <p class="settings-meta">
                ${full ? 'Choose an area to resume. Current rules still apply.' : 'Block new model calls, tools and flow starts in this account. Work already sent may finish.'}
              </p>
              ${
                stale || this._haltError
                  ? html`<div role="alert">
                      ${this._haltError || 'Status unknown. You can still stop everything.'}
                      <sl-button
                        size="small"
                        class="settings-button"
                        @click=${this._refreshHaltStatus}
                        >Retry</sl-button
                      >
                    </div>`
                  : nothing
              }
              <div role="status">
                ${this._haltBusy ? 'Checking the change…' : this.receipt}
              </div>
            </div>
          </section>
          <section class="settings-panel" aria-busy=${busy}>
            <h2>Current coverage</h2>
            <div class="settings-row settings-labels">
              <span>Area</span><span>State</span><span>In-flight work</span>
            </div>
            ${(Object.keys(this.areas) as KillSwitchScope[]).map((scope) => {
              const row = halted.find((entry) => entry.scope === scope);
              const requested = row?.stop_requested;
              const confirmed = row?.stop_confirmed;
              const pending =
                requested != null && confirmed != null
                  ? requested - confirmed
                  : null;
              const checked = this.selected.includes(scope);
              return html`<div class="settings-row">
                <span
                  >${
                    row && !stale
                      ? html`<sl-checkbox
                          .checked=${checked}
                          ?disabled=${this._haltBusy}
                          @sl-change=${() => (this.selected = checked ? this.selected.filter((x) => x !== scope) : [...this.selected, scope])}
                          >${this.areas[scope]}</sl-checkbox
                        >`
                      : this.areas[scope]
                  }
                  ${
                    row
                      ? html`<small
                            >${row.activated_by_username || 'Unknown operator'}
                            ·
                            ${row.activated_at ? parseUTCDate(row.activated_at).toUTCString() : 'Time unknown'}</small
                          >
                          <small>${row.reason}</small>`
                      : nothing
                  }
                </span>
                ${busy ? html`<sl-skeleton></sl-skeleton>` : settingsBadge(stale ? 'Unknown' : row ? 'Blocked' : 'Active', stale ? 'neutral' : row ? 'warning' : 'success')}
                <small
                  >${
                    busy
                      ? ''
                      : stale
                        ? 'Check status again.'
                        : row
                          ? scope === 'flows'
                            ? pending === null
                              ? 'Stop requested · acknowledgment unknown'
                              : requested === 0
                                ? 'No managed runs to stop'
                                : `${confirmed} stopped · ${pending} pending`
                            : 'Work already sent may finish.'
                          : {
                              gateway: 'New model requests allowed',
                              tools: 'New tool calls allowed',
                              flows: 'New flow starts allowed',
                            }[scope]
                  }</small
                >
              </div>`;
            })}
            ${
              halted.length && !stale
                ? html`<div class="settings-body">
                    ${
                      this.selected.length
                        ? html`
                            ${this.examples.render()}
                            <p class="settings-meta">
                              Examples use your sign-in. Only new work can
                              start. Interrupted work stays stopped.
                            </p>
                          `
                        : html`<p class="settings-meta">
                            Choose an area to compare new requests first, or
                            resume all without comparing.
                          </p>`
                    }
                    ${
                      this.selected.length && !this.examples.ready
                        ? html`<p class="settings-meta" data-unchecked>
                            ${this.unchecked(this.selected)} You can resume
                            without it.
                          </p>`
                        : nothing
                    }
                    <sl-button
                      size="small"
                      class="settings-button"
                      data-resume="selected"
                      variant=${full ? 'primary' : 'default'}
                      ?disabled=${!this.selected.length || this._haltBusy}
                      @click=${(event: Event) => this.changeAreas(true, event)}
                      >Resume selected</sl-button
                    >
                    <sl-button
                      size="small"
                      class="settings-button"
                      data-resume="all"
                      ?disabled=${this._haltBusy}
                      @click=${(event: Event) => this.changeAreas(true, event, true)}
                      >Resume all</sl-button
                    >
                  </div>`
                : nothing
            }
          </section>
        </div>
        <aside class="settings-panel settings-links">
          <h2>In this account</h2>
          <div class="settings-body">
            Direct traffic outside Preloop is unaffected. Interrupted work will
            not restart automatically.
            ${status?.checked_at ? html`<p class="settings-meta">Last checked · ${parseUTCDate(status.checked_at).toUTCString()}</p>` : nothing}
          </div>
          ${canAudit ? html`<a class="settings-row" href="/console/audit?action=kill_switch_activated">Find events in Audit log</a>` : nothing}
        </aside>
      </div>`;
  }

  render() {
    if (isNewConsole()) return this.renderEmergency();
    return html`
      <view-header headerText="Emergency" width="narrow"></view-header>
      <div class="column-layout narrow">
        <div class="main-column">
          <sl-card style="margin-bottom: 2rem;">
            ${
              this._haltError
                ? html`
                    <sl-alert variant="danger" open closable>
                      <sl-icon
                        slot="icon"
                        name="exclamation-triangle"
                      ></sl-icon>
                      ${this._haltError}
                    </sl-alert>
                  `
                : ''
            }
            ${
              this._statusState === 'loading'
                ? this._renderLoading()
                : this._statusState === 'unknown'
                  ? this._renderUnknown()
                  : this._haltStatus?.active
                    ? html`
                        <div
                          style="display: flex; flex-direction: column; gap: 0.75rem;"
                        >
                          <div>
                            <strong style="color: var(--sl-color-danger-600);">
                              Agent activity is halted.
                            </strong>
                            The following traffic is rejected until the halt is
                            lifted:
                          </div>
                          <ul class="scope-list">
                            ${this._haltStatus.scopes.map(
                              (entry) => html`
                                <li>
                                  <span class="status-chip pending">
                                    ${EmergencyView.HALT_SCOPE_LABELS[entry.scope]}
                                    blocked
                                  </span>
                                  ${this._renderAttribution(entry)}
                                </li>
                              `
                            )}
                          </ul>
                          ${
                            this._haltStatus.scopes.find((s) => s.reason)
                              ?.reason
                              ? html`
                                  <div>
                                    Reason:
                                    ${
                                      this._haltStatus.scopes.find(
                                        (s) => s.reason
                                      )!.reason
                                    }
                                  </div>
                                `
                              : ''
                          }
                          <sl-input
                            label="Recovery reason"
                            maxlength="500"
                            value=${this._haltReason}
                            @sl-input=${(e: any) => (this._haltReason = e.target.value)}
                            ?disabled=${this._haltBusy}
                          ></sl-input>
                          <div
                            style="display: flex; flex-wrap: wrap; gap: 0.5rem;"
                          >
                            ${this._haltStatus.scopes.map(
                              (entry) => html`
                                <sl-button
                                  size="small"
                                  outline
                                  ?disabled=${this._haltBusy}
                                  @click=${() => this._handleResume([entry.scope])}
                                >
                                  Resume
                                  ${EmergencyView.HALT_SCOPE_LABELS[
                                    entry.scope
                                  ].toLowerCase()}
                                </sl-button>
                              `
                            )}
                            ${
                              this._haltStatus.scopes.length > 1
                                ? html`
                                    <sl-button
                                      size="small"
                                      variant="primary"
                                      ?disabled=${this._haltBusy}
                                      @click=${() =>
                                        this._handleResume(
                                          this._haltStatus!.scopes.map(
                                            (entry) => entry.scope
                                          )
                                        )}
                                    >
                                      Resume all
                                    </sl-button>
                                  `
                                : ''
                            }
                          </div>
                          <div class="more">
                            Staged recovery: restore model requests first and
                            verify behavior, then tool calls, then flow
                            executions.
                          </div>
                        </div>
                      `
                    : html`
                        <div
                          style="display: flex; flex-direction: column; gap: 0.75rem;"
                        >
                          <div>
                            The kill switch blocks new model requests, MCP tool
                            calls, and flow starts for this account within five
                            seconds. Managed flow executions receive stop
                            requests; termination is confirmed separately.
                            Activation is audited.
                          </div>
                          <sl-textarea
                            label="Reason (recorded for audit)"
                            placeholder="What is going wrong?"
                            value=${this._haltReason}
                            @sl-input=${(e: any) =>
                              (this._haltReason = e.target.value)}
                            ?disabled=${this._haltBusy}
                          ></sl-textarea>
                          <div>
                            <sl-button
                              variant="danger"
                              ?loading=${this._haltBusy}
                              @click=${this._confirmHalt}
                            >
                              Block new agent requests
                            </sl-button>
                          </div>
                        </div>
                      `
            }
          </sl-card>
        </div>
      </div>
    `;
  }

  private _renderLoading() {
    return html`
      <div class="status-loading" role="status" aria-live="polite">
        <sl-spinner></sl-spinner>
        Checking whether agent activity is halted…
      </div>
    `;
  }

  private _renderUnknown() {
    return html`
      <sl-alert variant="warning" open role="alert">
        <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
        <strong>Couldn't read the halt status.</strong>
        Agent activity may or may not be halted right now.
        <div class="unknown-actions">
          <sl-button size="small" @click=${() => this._refreshHaltStatus()}>
            <sl-icon slot="prefix" name="arrow-clockwise"></sl-icon>
            Retry
          </sl-button>
          <sl-button
            size="small"
            variant="danger"
            outline
            ?loading=${this._haltBusy}
            @click=${this._confirmHalt}
          >
            Halt anyway
          </sl-button>
        </div>
      </sl-alert>
    `;
  }

  /** "Halted by Jane Doe · 3m ago", with the exact time on hover. */
  private _renderAttribution(entry: KillSwitchScopeState) {
    const parts: string[] = [];
    if (entry.activated_by_username) {
      parts.push(`Halted by ${entry.activated_by_username}`);
    }
    let exact = '';
    if (entry.activated_at) {
      const date = parseUTCDate(entry.activated_at);
      if (!Number.isNaN(date.getTime())) {
        exact = date.toLocaleString();
        parts.push(formatRelativeTime(entry.activated_at));
      }
    }
    if (parts.length === 0) return nothing;
    if (!entry.activated_by_username) parts[0] = `Halted ${parts[0]}`;
    return html`<span class="scope-meta" title=${exact || nothing}
      >${parts.join(' · ')}</span
    >`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    settingsStyles,
    draftStyles,
    css`
      :host {
        display: block;
      }

      .status-chip {
        display: inline-flex;
        align-items: center;
        gap: 0.5rem;
        padding: 0.25rem 0.5rem;
        border-radius: 999px;
        background: var(--sl-color-neutral-200);
        color: var(--sl-color-neutral-800);
        font-weight: 600;
        font-size: 0.85rem;
      }

      .status-chip.pending {
        background: var(--sl-color-warning-200);
        color: var(--sl-color-warning-800);
      }

      .more {
        color: var(--sl-color-neutral-600);
        font-size: 0.95rem;
      }

      .scope-list {
        list-style: none;
        margin: 0;
        padding: 0;
        display: flex;
        flex-direction: column;
        gap: 0.5rem;
      }

      .scope-list li {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.5rem;
      }

      .scope-meta {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .status-loading {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        color: var(--sl-color-neutral-600);
      }

      .unknown-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-small);
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    'emergency-view': EmergencyView;
  }
}
