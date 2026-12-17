import { pressConsoleLink } from '../console-transition';
import { html, nothing } from 'lit';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { property, state, customElement } from 'lit/decorators.js';
import { Router } from '../router';
import {
  describeAgentPolicy,
  parseVersionList,
  type AgentDecisionEvent,
  type AgentReason,
  type AgentSighting,
  type AgentDecision,
  type Verdict,
} from '../agent-approval-api';
import { agentKindLabel } from '../utils/agent-kinds';
import { isFingerprint } from '../discovery-devices-api';
import { when } from '../views/authed/agent-collection';
import { DiscoveryRead } from './discovery-read';
import { request, DirectoryError } from './tool-directory';

/** Installations of one exact reported release, null when unreported. */
export interface VersionImpact {
  version: string | null;
  installations: number;
  devices: number;
  verdict: Verdict;
  reason: AgentReason;
}
/** One installation with its later complete observation, if any. */
export interface TypeInstallation extends AgentSighting {
  verification?: string | null;
  complete_at?: string | null;
  complete_version?: string | null;
  follow_up?: string | null;
}
interface Scope {
  agent_kind: string;
  device_count: number;
  total: number;
  releases: string[];
  evidence_revision: string;
  decision: AgentDecision | null;
  impact?: VersionImpact[];
  devices: TypeInstallation[];
  next_cursor: string | null;
  last_event?: AgentDecisionEvent | null;
}

export type Outcome =
  'Allowed' | 'Refused' | 'Cannot tell yet' | 'Needs a decision';

/** Compare dotted releases numerically; suffixes only break exact ties. */
export function compareVersions(a: string, b: string): number {
  const parts = (v: string) =>
    v
      .replace(/^[vV]/, '')
      .split(/[.+_-]/)
      .map((p) => (/^\d+$/.test(p) ? Number(p) : p));
  const x = parts(a),
    y = parts(b);
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const p = x[i] ?? 0,
      q = y[i] ?? 0;
    if (p === q) continue;
    if (typeof p === 'number' && typeof q === 'number') return p - q;
    return String(p) < String(q) ? -1 : 1;
  }
  return 0;
}

/**
 * What a proposed type decision would mean for one reported release. A
 * missing version is never guessed; the pin compares the full string,
 * including any suffix.
 */
export function typeOutcome(
  choice: string,
  version: string | null,
  rules: { release: string; minimum: string; excluded: string[] }
): Outcome {
  if (choice === 'Reset decision') return 'Needs a decision';
  if (choice === 'Deny type') return 'Refused';
  if (!version) return 'Cannot tell yet';
  if (choice === 'Pin version')
    return version === rules.release ? 'Allowed' : 'Refused';
  if (
    rules.excluded.some((e) =>
      e.endsWith('.*') ? version.startsWith(e.slice(0, -1)) : e === version
    )
  )
    return 'Refused';
  if (rules.minimum && compareVersions(version, rules.minimum) < 0)
    return 'Refused';
  return 'Allowed';
}

const OUTCOME_VARIANT: Record<Outcome, 'success' | 'warning' | 'neutral'> = {
  Allowed: 'success',
  Refused: 'warning',
  'Cannot tell yet': 'neutral',
  'Needs a decision': 'neutral',
};
function chip(o: Outcome): unknown {
  return OUTCOME_VARIANT[o] === 'success'
    ? html`<sl-badge class="chip" pill variant="success">${o}</sl-badge>`
    : OUTCOME_VARIANT[o] === 'warning'
      ? html`<sl-badge class="chip" pill variant="warning">${o}</sl-badge>`
      : html`<sl-badge class="chip" pill variant="neutral">${o}</sl-badge>`;
}

const VERIFICATION: Record<string, string> = {
  waiting: 'Waiting for a later complete report',
  absent: 'Later report shows it removed',
  approved: 'Later report matches the decision',
  not_allowed: 'Later report is outside the decision',
  needs_decision: 'Later report needs a decision',
  unknown: 'Later report has no version',
};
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
    const [summary, rows, history] = await Promise.all([
      request<Omit<Scope, 'devices' | 'next_cursor'>>(path + '&count=true', {
        signal,
      }),
      request<Pick<Scope, 'devices' | 'next_cursor'>>(path, { signal }),
      // The actor of the current revision, kept even after they leave.
      request<{ items: AgentDecisionEvent[] }>(
        '/agents/agent-decisions?limit=50',
        {
          signal,
        }
      ).catch(() => ({ items: [] as AgentDecisionEvent[] })),
    ]);
    if (summary.agent_kind !== this.params.get('reviewType'))
      throw new DirectoryError('Check the reported type.', 409);
    const kind = summary.agent_kind;
    const last_event =
      history.items.find(
        (e) =>
          e.agent_kind === kind &&
          (summary.decision?.revision == null ||
            e.revision === summary.decision.revision)
      ) ?? null;
    return { ...summary, ...rows, last_event };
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
  private rules() {
    return {
      release: this.release,
      minimum: this.minimum.trim(),
      excluded: parseVersionList(this.excluded),
    };
  }
  private actor(item: Scope): string {
    const e = item.last_event;
    if (!e) return 'Actor not in recent history';
    const who =
      e.decided_by || (e.decided_by_user_id ? 'Former member' : 'System');
    return who + ' · ' + new Date(e.created_at).toLocaleString();
  }
  private impactList(item: Scope): unknown {
    const rows = item.impact || [];
    if (!rows.length) return nothing;
    return html`<div aria-label="Reported versions">
      ${rows.map(
        (r) =>
          html`<div class="line">
            <div>
              ${r.version ? 'Version ' + r.version : 'Version unknown'} ·
              ${r.devices} machine${r.devices === 1 ? '' : 's'}
              <small
                >${r.installations}
                installation${r.installations === 1 ? '' : 's'} ·
                ${r.verdict === 'approved' ? 'Accepted today' : r.verdict === 'not_allowed' ? 'Outside policy today' : 'Needs a decision today'}</small
              >
            </div>
          </div>`
      )}
    </div>`;
  }
  /** One sentence per release before saving. Type policy only. */
  private allows(item: Scope, pin: boolean): unknown {
    const name = agentKindLabel(item.agent_kind);
    const rules = this.rules();
    const consequence = pin
      ? 'Only version ' +
        this.release +
        ' will count as approved, including its exact suffix. Owners must update other versions.'
      : this.choice === 'Deny type'
        ? 'Every installation of this type is marked outside policy.'
        : this.choice === 'Reset decision'
          ? 'This type returns to review.'
          : 'Approve this type. Minimum ' +
            (rules.minimum || 'none') +
            ' · Exclusions ' +
            (rules.excluded.join(', ') || 'none') +
            '.';
    const rows = item.impact || [];
    return html`<div class="line">
        <div>
          ${name} · ${this.choice}<small
            >${consequence} This replaces previous version
            constraints.${this.note ? ' Reason: ' + this.note : ''}</small
          >
        </div>
      </div>
      <div class="line">
        <div>
          On each device<small
            >Software stays installed. A later report confirms the actual
            version. No process stops and no key is revoked.</small
          >
        </div>
      </div>
      <div class="line">
        <h2>What this allows</h2>
        <small>Type policy only</small>
      </div>
      ${rows.map((r) => {
        const o = typeOutcome(this.choice, r.version, rules);
        const where = r.devices + ' machine' + (r.devices === 1 ? '' : 's');
        const missing = where + (r.devices === 1 ? ' has' : ' have');
        return html`<div class="line">
          <div>
            ${chip(o)}
            ${r.version ? 'Version ' + r.version + ' on ' + where + '. Tool access stays unchanged.' : missing + ' no version report.'}
          </div>
        </div>`;
      })}`;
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
              ${item.decision?.revision ? html`<small>Revision ${item.decision.revision} · ${this.actor(item)}</small>` : nothing}
              ${!item.total ? html`<p>Onboard agents to see the versions in use. ${can ? html`<a href="/console/agents?dialog=onboard">Onboard agents</a>` : nothing}</p>` : nothing}
              ${this.step === 1 ? this.impactList(item) : nothing}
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
                      ${this.step === 3 ? this.allows(item, pin) : nothing}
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
                            ${this.step === 3 ? chip(typeOutcome(this.choice, d.version, this.rules())) : nothing}
                            ${this.step === 4 ? html`<small>${VERIFICATION[d.verification || 'waiting'] || VERIFICATION.waiting}${d.complete_version ? ' · ' + d.complete_version : ''}</small>` : nothing}
                            ${this.step === 4 && can && d.follow_up && !['approved', 'absent'].includes(d.verification || '') && isFingerprint(d.device) ? html`<a @pointerdown=${pressConsoleLink} href=${d.follow_up}>Ask owner to update</a>` : isFingerprint(d.device) ? html`<a @pointerdown=${pressConsoleLink} href=${'/console/devices/' + d.device + '?tab=evidence'}>Check evidence</a>` : nothing}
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
