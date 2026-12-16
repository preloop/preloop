import { pressConsoleLink } from '../console-transition';
import { html, nothing } from 'lit';
import { property, state, customElement } from 'lit/decorators.js';
import { Router } from '../router';
import {
  describeAgentPolicy,
  parseVersionList,
  type AgentSighting,
  type AgentDecision,
} from '../agent-approval-api';
import { agentKindLabel } from '../utils/agent-kinds';
import { isFingerprint } from '../discovery-devices-api';
import { when } from '../views/authed/agent-collection';
import { DiscoveryRead } from './discovery-read';
import { request, DirectoryError } from './tool-directory';

interface Scope {
  agent_kind: string;
  device_count: number;
  total: number;
  releases: string[];
  evidence_revision: string;
  decision: AgentDecision | null;
  devices: AgentSighting[];
  next_cursor: string | null;
}
@customElement('discovery-type-review')
export class DiscoveryTypeReview extends DiscoveryRead<Scope> {
  @property() address = '';
  protected permission = 'view_agents';
  private pages: string[] = [];
  @state() private paging = false;
  protected get path(): string {
    const query = new URLSearchParams();
    const id = this.params.get('reviewId');
    if (id && this.step !== 4) query.set('review_id', id);
    const cursor = this.pages[this.pages.length - 1];
    if (cursor) query.set('cursor', cursor);
    return (
      '/agents/discovery-types/' +
      encodeURIComponent(this.params.get('reviewType') || '') +
      '?' +
      query
    );
  }
  protected override async fetchData(
    path: string,
    signal: AbortSignal
  ): Promise<Scope> {
    const [summary, rows] = await Promise.all([
      request<Omit<Scope, 'devices' | 'next_cursor'>>(path + '&count=true', {
        signal,
      }),
      request<Pick<Scope, 'devices' | 'next_cursor'>>(path, { signal }),
    ]);
    if (summary.agent_kind !== this.params.get('reviewType'))
      throw new DirectoryError('Check the reported type.', 409);
    return { ...summary, ...rows };
  }
  private async page(next: boolean): Promise<void> {
    if (this.paging || this.busy) return;
    const previous = this.pages.slice();
    if (next && this.item?.next_cursor) this.pages.push(this.item.next_cursor);
    else if (!next) this.pages.pop();
    this.paging = true;
    await this.load();
    if (this.failed) this.pages = previous;
    this.paging = false;
  }
  protected resource = 'agent.versions';
  @state() private choice = '';
  @state() private release = '';
  @state() private minimum = '';
  @state() private excluded = '';
  @state() private note = '';
  @state() private step = 1;

  private reviewed?: string;
  private get params(): URLSearchParams {
    return new URL(this.address, location.origin).searchParams;
  }
  private get item() {
    return this.data;
  }
  protected reset(): void {
    this.choice = this.minimum = this.excluded = this.release = this.note = '';
    this.reviewed = undefined;
    this.pages = [];
    this.step = 1;
  }
  protected loaded(data: Scope): void {
    if (!this.reviewed) {
      this.minimum = data.decision?.min_version || '';
      this.excluded = data.decision?.blocked_versions.join(', ') || '';
    }
    if (this.reviewed && this.reviewed !== this.snapshot() && this.step !== 4) {
      this.reset();
      this.error = 'Reports changed. Review the current devices.';
    }
  }
  private snapshot(): string {
    const item = this.item;
    return JSON.stringify([
      item?.agent_kind,
      item?.decision,
      item?.evidence_revision,
    ]);
  }
  private close(): void {
    const url = new URL(this.address, location.origin);
    url.searchParams.delete('reviewType');
    url.searchParams.delete('reviewId');
    Router.go(url.pathname + url.search + url.hash);
  }
  private go(step: number): void {
    if (this.busy) return;
    if (step === 2) this.reviewed = this.snapshot();
    this.step = step;
    this.error = '';
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>('h2')?.focus()
    );
  }
  private async save(): Promise<void> {
    const item = this.item;
    if (
      !this.can('manage_agents') ||
      this.step !== 3 ||
      !item ||
      !this.choice ||
      this.busy ||
      this.failed ||
      this.paging ||
      this.reviewed !== this.snapshot()
    )
      return;
    const pin = this.choice === 'Pin version' ? this.release : null;
    const approve = this.choice === 'Approve type';
    const sent = {
      approval_state:
        this.choice === 'Deny type'
          ? 'unapproved'
          : this.choice === 'Reset decision'
            ? 'unknown'
            : 'approved',
      exact_version: pin,
      min_version: approve ? this.minimum.trim() || null : null,
      blocked_versions: approve ? parseVersionList(this.excluded) : [],
      note: this.note.trim() || null,
      evidence_revision: item.evidence_revision,
      expected_revision: item.decision?.revision ?? 0,
      review_id: this.params.get('reviewId'),
    };
    this.stopRead();
    this.busy = true;
    try {
      const result = await request<AgentDecision>(
        '/agents/agent-approvals/' + encodeURIComponent(item.agent_kind),
        { method: 'PUT', body: JSON.stringify(sent) }
      );
      if (!this.live) return;
      if (
        result.agent_kind !== item.agent_kind ||
        result.revision !== sent.expected_revision + 1 ||
        result.exact_version !== sent.exact_version ||
        result.approval_state !== sent.approval_state ||
        result.min_version !== sent.min_version ||
        result.note !== sent.note ||
        JSON.stringify(result.blocked_versions) !==
          JSON.stringify(sent.blocked_versions)
      )
        throw new Error();
      this.step = 4;
      this.pages = [];
      this.data = { ...item, decision: result };
      this.message =
        'Saved revision ' +
        result.revision +
        '. Check a later complete report for each device.';
    } catch (error) {
      if (!this.live || this.refused(error)) return;
      this.error =
        error instanceof DirectoryError
          ? error.message
          : 'Save could not be confirmed. Check current reports.';
      this.step = 1;
      this.reviewed = undefined;
    } finally {
      if (this.live) {
        this.changed();
        await this.load();
      }
      this.busy = false;
    }
  }
  render(): unknown {
    const item = this.item,
      pin = this.choice === 'Pin version',
      can = this.can('manage_agents');
    const versions =
      item?.releases.filter((v) => /^[vV]?\d[A-Za-z0-9.+_-]*$/.test(v)) || [];
    return html`<sl-dialog
      open
      label="Review agent type"
      @sl-request-close=${(e: Event) => {
        if (this.busy) e.preventDefault();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.close();
      }}
    >
      ${this.feedback()}
      ${
        item
          ? html`
              <small
                >Step ${this.step} of 4 ·
                ${['Scope', 'Decision', 'Review', 'Verify'][this.step - 1]}</small
              >
              <h2 tabindex="-1">
                ${agentKindLabel(item.agent_kind)} · ${item.device_count}
                device${item.device_count === 1 ? '' : 's'}
              </h2>
              <p>
                Account-wide type policy · ${item.total} reported installations.
                Software, agent identities, keys and tool access stay unchanged.
              </p>
              ${this.params.has('reviewId') && this.step !== 4 ? html`<p>Reported release · ${versions.join(', ') || 'Unknown'}</p>` : nothing}
              <p>Current decision · ${describeAgentPolicy(item.decision)}</p>
              ${this.paging ? html`<p role="alert">Loading devices…</p>` : nothing}
              ${
                this.step === 2
                  ? html`
                      <div class="options">
                        ${['Approve type', 'Pin version', 'Deny type', 'Reset decision'].map((choice) => html`<label><input type="radio" name="choice" ?disabled=${choice === 'Pin version' && !versions.length} .checked=${this.choice === choice} @change=${() => (this.choice = choice)} />${choice}</label>`)}
                      </div>
                      ${
                        pin
                          ? html`<label class="line"
                              ><span>Exact reported release</span
                              ><select
                                @change=${(e: Event) => (this.release = (e.target as HTMLSelectElement).value)}
                              >
                                <option value="">Choose a release</option>
                                ${versions.map((v) => html`<option .selected=${this.release === v}>${v}</option>`)}
                              </select></label
                            >`
                          : nothing
                      }
                      <details>
                        <summary>More options</summary>
                        ${
                          this.choice === 'Approve type'
                            ? html`<sl-input
                                  label="Minimum version"
                                  .value=${this.minimum}
                                  @sl-input=${(e: Event) => (this.minimum = (e.target as HTMLInputElement).value)}
                                ></sl-input>
                                <sl-input
                                  label="Excluded versions"
                                  .value=${this.excluded}
                                  @sl-input=${(e: Event) => (this.excluded = (e.target as HTMLInputElement).value)}
                                ></sl-input>`
                            : nothing
                        }
                        <sl-input
                          label="Reason"
                          maxlength="512"
                          .value=${this.note}
                          @sl-input=${(e: Event) => (this.note = (e.target as HTMLInputElement).value)}
                        ></sl-input>
                      </details>
                    `
                  : html`
                      ${
                        this.step === 3
                          ? html`<h2>What this allows</h2>
                              <p>
                                ${pin ? 'Only ' + this.release + ' counts as approved, including the exact suffix' : this.choice === 'Deny type' ? 'Flag all versions as outside policy' : this.choice === 'Reset decision' ? 'Return this type to review' : 'Approve this type. Minimum ' + (this.minimum || 'none') + ' · Exclusions ' + (this.excluded || 'none')}.
                                This replaces previous version constraints.
                                ${this.note}
                              </p>`
                          : nothing
                      }
                      ${item.devices.map(
                        (d) =>
                          html`<div class="line">
                            <div>
                              ${d.version || 'Version unknown'} · ${d.source}
                              <small
                                >Device …${d.device.slice(-8)} ·
                                ${when(d.last_seen_at)}</small
                              >
                            </div>
                            ${this.step === 3 && pin ? html`<span>${!d.version ? 'Cannot tell yet' : d.version === this.release ? 'Allowed' : 'Outside pin'}</span>` : nothing}
                            ${isFingerprint(d.device) ? html`<a @pointerdown=${pressConsoleLink} href=${'/console/devices/' + d.device + '?tab=evidence'}>Check evidence</a>` : nothing}
                          </div>`
                      )}
                      ${
                        item.total > 10
                          ? html`<div class="actions">
                              <sl-button
                                size="small"
                                ?disabled=${this.paging || !this.pages.length}
                                @click=${() => this.page(false)}
                                >Previous</sl-button
                              >
                              <sl-button
                                size="small"
                                ?disabled=${this.paging || !item.next_cursor}
                                @click=${() => this.page(true)}
                                >Next devices</sl-button
                              >
                            </div>`
                          : nothing
                      }
                    `
              }
            `
          : nothing
      }
      <div slot="footer" class="actions">
        <sl-button
          size="small"
          ?disabled=${this.busy}
          @click=${() => (this.step === 1 || this.step === 4 ? this.close() : this.go(this.step - 1))}
          >${this.step === 1 || this.step === 4 ? 'Close' : 'Back'}</sl-button
        >
        ${this.step < 4 && can && item?.total ? html`<sl-button size="small" variant="primary" ?loading=${this.busy} ?disabled=${this.busy || this.failed || this.paging || !item.devices.length || (this.step === 2 && (!this.choice || (pin && !this.release)))} @click=${() => (this.step === 3 ? this.save() : this.go(this.step + 1))}>${['Choose decision', 'Review decision', 'Save type decision'][this.step - 1]}</sl-button>` : nothing}
      </div>
    </sl-dialog>`;
  }
}
