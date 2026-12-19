import { pressConsoleLink } from '../console-transition';
import { html, nothing } from 'lit';
import { property, state, customElement } from 'lit/decorators.js';
import { when } from '../views/authed/agent-collection';
import { DiscoveryRead } from './discovery-read';
import { request, DirectoryError } from './tool-directory';

interface Recipient {
  id: string;
  name: string;
  role: string;
}
interface Assignment {
  id: string;
  reason: string;
  recipient_id: string | null;
}
interface Proof {
  fingerprint: string;
  label?: string;
  platform?: string;
  revision: number;
  status: string;
  reported_at?: string;
  expected?: string;
  received?: string;
  observed_at?: string;
  received_at?: string;
  completeness?: string;
  complete_at?: string;
  gaps: string[];
  assignments: Assignment[];
  recipients: Recipient[];
  mismatches: string[];
  history: {
    source: string;
    platform: string;
    state: string;
    current_report: boolean;
    observed_at?: string;
    received_at: string;
    matches: boolean;
  }[];
  token: string;
  /** Who reported the current settings: the device's runner or an administrator. */
  receipt_source?: 'runner' | 'manual' | null;
  verified?: boolean;
  inventory_state?: string;
  runtime?: null;
}
/** Receipt origin words. Only the device's own runner report is device proof. */
export function receiptSourceLabel(source?: string | null): string {
  return source === 'runner' || source === 'Runner'
    ? 'Reported by the device'
    : source === 'manual' || source === 'Administrator'
      ? 'Reported manually by an administrator, not device proof'
      : 'No settings receipt';
}
const reasons: Record<string, string> = {
  failed: 'Check the failed write and unlock the managed settings destination.',
  stale: 'Fetch current settings and report the revision again.',
  removed: 'Check why the managed settings were removed.',
  missing: 'Send a complete inventory report from this machine.',
  version: 'Update the agent to the pinned release and report again.',
};
const states: Record<string, string> = {
  failed: 'Write failed',
  stale: 'Older settings',
  removed: 'Settings removed',
  current: 'Applied',
  unverified: 'Cannot tell yet',
};

@customElement('device-evidence')
export class DeviceEvidence extends DiscoveryRead<Proof> {
  @property() fingerprint = '';
  /** Inside the device page, which owns the header, tabs and primary action. */
  @property({ type: Boolean }) embedded = false;
  protected permission = 'view_agents';
  protected resource = 'device.evidence';
  protected get path(): string {
    return (
      '/agents/discovery-devices/' +
      encodeURIComponent(this.fingerprint) +
      '/evidence'
    );
  }
  @state() private draft?: {
    assignment_id?: string;
    reason: string;
    recipient_id: string | null;
    withdraw: boolean;
    token: string;
  };
  @state() private verifying = false;
  protected reset(): void {
    this.draft = undefined;
  }
  protected loaded(data: Proof): void {
    if (data.fingerprint !== this.fingerprint) {
      this.revoke();
      return;
    }
    if (this.draft && data.token !== this.draft.token) {
      this.reset();
      this.error = 'Evidence changed. Check the repair again.';
    }
  }
  /** Read the evidence again; the device page's Check evidence calls this. */
  async check(): Promise<void> {
    await this.refresh();
  }
  private async refresh(): Promise<void> {
    this.verifying = true;
    this.error = this.message = '';
    this.reset();
    await this.load();
    this.verifying = false;
  }
  private async send(): Promise<void> {
    const draft = this.draft;
    if (
      !draft ||
      !this.can('manage_agents') ||
      this.busy ||
      draft.token !== this.data?.token
    )
      return;
    this.stopRead();
    this.busy = true;
    this.message = this.error = '';
    try {
      const receipt = await request<
        Assignment & { fingerprint: string; state: string }
      >(this.path.replace(/evidence$/, 'follow-up'), {
        method: 'PUT',
        body: JSON.stringify(draft),
      });
      if (!this.live) return;
      this.changed();
      const latest = await request<Proof>(this.path);
      if (!this.live) return;
      const matched = (a: Assignment) =>
        a.reason === draft.reason && a.recipient_id === draft.recipient_id;
      if (
        !receipt.id ||
        (draft.withdraw && draft.assignment_id !== receipt.id) ||
        receipt.fingerprint !== this.fingerprint ||
        !matched(receipt) ||
        latest.fingerprint !== this.fingerprint ||
        receipt.state !== (draft.withdraw ? 'withdrawn' : 'waiting') ||
        (draft.withdraw
          ? latest.assignments.some((a) => a.id === receipt.id)
          : !latest.assignments.some((a) => a.id === receipt.id && matched(a)))
      )
        throw new Error();
      this.data = latest;
      this.draft = undefined;
      this.message = draft.withdraw
        ? 'Request withdrawn. The gap remains.'
        : 'Assigned in Inbox. Waiting for new evidence.';
    } catch (error) {
      if (!this.live || this.refused(error)) return;
      this.changed();
      this.draft = undefined;
      this.error =
        error instanceof DirectoryError
          ? error.message
          : 'Assignment could not be confirmed. Check evidence before retrying.';
      await this.load();
    } finally {
      this.busy = false;
    }
  }
  private gap(reason: string, p: Proof): unknown {
    const assigned = p.assignments.find((a) => a.reason === reason);
    const draft = this.draft?.reason === reason ? this.draft : undefined;
    const person = p.recipients.find(
      (r) => r.id === (assigned?.recipient_id || draft?.recipient_id)
    );
    return html`<div class="line">
      <div>
        ${reasons[reason]}
        ${reason === 'version' ? p.mismatches.join(', ') : nothing}
        ${assigned ? html`<small>Assigned in Inbox · ${person?.name || 'Recipient unavailable'} · Waiting for evidence</small>` : nothing}
        ${draft ? html`<p>${draft.withdraw ? 'Withdraw the request from' : 'Send this request in Inbox to'} ${person?.name || 'the previous recipient'} for this device? This does not change settings.</p>` : nothing}
      </div>
      ${
        !this.can('manage_agents')
          ? nothing
          : draft
            ? html`<div class="actions">
                <sl-button
                  size="small"
                  ?disabled=${this.busy}
                  @click=${() => this.reset()}
                  >Cancel</sl-button
                >
                <sl-button
                  size="small"
                  variant="primary"
                  ?disabled=${this.busy || this.failed}
                  ?loading=${this.busy}
                  @click=${this.send}
                  >${draft.withdraw ? 'Withdraw request' : 'Send request'}</sl-button
                >
              </div>`
            : assigned
              ? html`<sl-button
                  size="small"
                  ?disabled=${this.busy || this.failed || this.verifying}
                  @click=${() => {
                    this.message = this.error = '';
                    this.draft = {
                      reason,
                      token: p.token,
                      recipient_id: assigned.recipient_id,
                      assignment_id: assigned.id,
                      withdraw: true,
                    };
                  }}
                  >Withdraw</sl-button
                >`
              : !p.recipients.length
                ? html`<small>No eligible owner or admin is visible.</small>`
                : html`<div class="actions">
                    ${p.recipients.map(
                      (r) =>
                        html` <sl-button
                          size="small"
                          ?disabled=${this.busy || this.failed || this.verifying}
                          @click=${() => {
                            this.message = this.error = '';
                            this.draft = {
                              reason,
                              token: p.token,
                              recipient_id: r.id,
                              withdraw: false,
                            };
                          }}
                          >${r.name === 'You' ? 'Assign to me' : 'Ask ' + r.name}
                          · ${r.role}</sl-button
                        >`
                    )}
                  </div>`
      }
    </div>`;
  }
  render(): unknown {
    const p = this.data;
    const root = '/console/devices/' + encodeURIComponent(this.fingerprint);
    if (this.denied) return this.feedback();
    if (this.embedded)
      return html`<section class="page" aria-label="Evidence">
        ${this.feedback(4)} ${p ? this.sections(p) : nothing}
      </section>`;
    return html`<main class="page">
      <header>
        <div>
          ${this.can('view_device_fleet') ? html`<a @pointerdown=${pressConsoleLink} href="/console/devices">Devices</a>` : html`<a @pointerdown=${pressConsoleLink} href="/console/agents">Agents</a>`}
          <h1 tabindex="-1">
            ${(p?.label || 'Device') + ' · ' + this.fingerprint.slice(0, 8) + '…'}
          </h1>
          <small
            >Check the latest report against the settings for this device.
            ${this.can('manage_agents') ? html`<a @pointerdown=${pressConsoleLink} href="/console/rules?discovery=1">Discovery rule</a>` : nothing}</small
          >
        </div>
        <sl-button
          size="small"
          variant=${this.draft ? 'default' : 'primary'}
          ?disabled=${this.busy || this.verifying}
          @click=${this.refresh}
          >${this.verifying ? 'Checking…' : 'Check evidence'}</sl-button
        >
      </header>
      <nav class="actions" aria-label="Device">
        <a @pointerdown=${pressConsoleLink} href=${root}>Agents</a
        ><a
          @pointerdown=${pressConsoleLink}
          href=${'/console/agents/extensions?fingerprint=' + encodeURIComponent(this.fingerprint)}
          >Extensions</a
        ><a
          @pointerdown=${pressConsoleLink}
          href=${root + '?tab=evidence'}
          aria-current="page"
          >Evidence</a
        >
      </nav>
      ${this.feedback(4)} ${p ? this.sections(p) : nothing}
    </main>`;
  }
  private sections(p: Proof): unknown {
    return html`<section class="surface">
        <h2>Evidence on this device</h2>
        <div class="line">
          <div>
            Managed settings ·
            ${p.platform === 'darwin' ? 'macOS' : p.platform || 'Platform unknown'}
            · Revision ${p.revision}
            <small
              >${
                p.expected
                  ? html`<details>
                      <summary>
                        Expected platform hash · ${p.expected.slice(0, 12)}…
                      </summary>
                      <code>${p.expected}</code>
                    </details>`
                  : 'No current platform settings confirmed'
              }</small
            >
          </div>
          <sl-badge pill variant="neutral">Account</sl-badge>
        </div>
        <div class="line">
          <div>
            ${p.status === 'failed' ? 'The device could not write the settings.' : p.status === 'current' ? 'The reported write matches the current settings.' : p.receipt_source === 'manual' ? 'An administrator reported these settings. The device has not confirmed them.' : 'Check the settings receipt.'}
            <small
              >${p.reported_at ? html`${when(p.reported_at)} · ${receiptSourceLabel(p.receipt_source)}` : 'No settings receipt'}
              ${
                p.received
                  ? html`<details>
                      <summary>
                        Reported hash · ${p.received.slice(0, 12)}…
                      </summary>
                      <code>${p.received}</code>
                    </details>`
                  : ''
              }</small
            >
          </div>
          ${
            p.status === 'current'
              ? html`<sl-badge pill variant="success">Applied</sl-badge>`
              : p.status === 'failed'
                ? html`<sl-badge pill variant="warning">Write failed</sl-badge>`
                : html`<sl-badge pill variant="neutral"
                    >${states[p.status]}</sl-badge
                  >`
          }
        </div>
        ${
          p.history?.length
            ? html`<details>
                <summary>Recent settings receipts</summary>
                ${p.history.map(
                  (e) =>
                    html`<div class="line">
                      <div>
                        ${receiptSourceLabel(e.source)} · ${e.platform} ·
                        ${e.state === 'not_delivered' ? 'Write failed' : e.state === 'removed' ? 'Removed' : e.matches ? 'Matching hash' : 'Different hash'}
                        <small
                          >${e.observed_at ? 'Observed ' + when(e.observed_at) : 'Observation time unavailable'}
                          · Received ${when(e.received_at)}</small
                        >
                      </div>
                      ${e.current_report ? 'Latest' : 'Earlier'}
                    </div>`
                )}
              </details>`
            : nothing
        }
        <div class="line">
          <div>
            Inventory report
            <small
              >${p.observed_at ? html`Observed ${when(p.observed_at)} · Received ${when(p.received_at)}` : 'No inventory observation'}</small
            >
            ${p.completeness !== 'complete' ? html`<small>Last complete report · ${when(p.complete_at)}. A partial scan cannot prove removal.</small>` : nothing}
          </div>
          <sl-badge pill variant="neutral"
            >${p.completeness || 'No report'}</sl-badge
          >
        </div>
        <div class="line">
          <div>
            Later runtime check<small
              >No matched call for this revision. A settings write cannot prove
              that a check ran.</small
            >
          </div>
          <sl-badge pill variant="neutral">Cannot tell yet</sl-badge>
        </div>
        <div class="line">
          <div>
            Load evidence<small
              >Authenticated load evidence unavailable. Seat telemetry and
              settings fetches do not show that an agent loaded an
              extension.</small
            >
          </div>
          <sl-badge pill variant="neutral">Unavailable</sl-badge>
        </div>
      </section>
      ${
        p.gaps.length || p.assignments.length
          ? html`<section class="surface">
              <h2>Follow-up</h2>
              ${[...new Set([...p.gaps, ...p.assignments.map((a) => a.reason)])].map((reason) => this.gap(reason, p))}
            </section>`
          : nothing
      }
      <a @pointerdown=${pressConsoleLink} href="/console/inbox?kind=discoveries"
        >Open Inbox</a
      >`;
  }
}
