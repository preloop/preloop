import { memberName } from '../utils/member-name';
import { LitElement, html, css, nothing, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, state } from 'lit/decorators.js';
import { getFeatures, getUserProfile, hasPermission } from '../api';
import {
  runnerPolicyRequest,
  complianceLabel,
  type MemberCompliance,
  type RunnerCompliance,
} from '../api/runner-policy';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { isNewConsole } from '../utils/console-preferences';
import { formatLocalDateTime } from '../utils/date';

@customElement('runner-compliance')
export class RunnerComplianceView extends LitElement {
  @state() private enabled = false;
  @state() private page: RunnerCompliance | null = null;
  @state() private error = '';
  @state() private loading = false;
  private generation = 0;
  private refresh = () => {
    void this.load(this.page?.skip ?? 0);
  };
  static styles = css`
    :host {
      display: block;
    }
    h2 {
      margin: 0 0 0.5rem;
      font-size: var(--console-text-card-title, 0.9375rem);
      font-weight: 600;
    }
    section {
      margin: 1rem 0;
      padding: 1rem;
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: 0.5rem;
    }
    .scroll {
      overflow-x: auto;
    }
    table {
      border-collapse: collapse;
      width: 100%;
    }
    th,
    td {
      text-align: left;
      vertical-align: top;
      padding: 0.75rem;
      border-bottom: 1px solid var(--sl-color-neutral-200);
    }
    small {
      display: block;
    }
    button {
      font: inherit;
      margin: 0.5rem;
    }
    summary {
      cursor: pointer;
    }
    .pagination {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
    }
    /* The new console: a card like the rest of the page, secondary words in
       the meta colour, hairline rows and console buttons. */
    :host([modern]) section {
      margin: var(--sl-spacing-large) 0 0;
      padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      border: none;
      border-radius: var(--sl-border-radius-large);
      background: var(--console-surface);
      box-shadow: var(--console-card-shadow);
    }
    :host([modern]) .head {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: var(--sl-spacing-medium);
      flex-wrap: wrap;
    }
    :host([modern]) p,
    :host([modern]) small {
      color: var(--console-help-color);
      font-size: var(--console-text-meta);
    }
    :host([modern]) p {
      margin: var(--sl-spacing-2x-small) 0 var(--sl-spacing-small);
    }
    :host([modern]) th,
    :host([modern]) td {
      padding: var(--sl-spacing-small) var(--sl-spacing-small);
      border-bottom: 1px solid var(--console-hairline);
      font-size: var(--console-text-body);
    }
    :host([modern]) thead th {
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
      font-weight: 500;
    }
    :host([modern]) tbody th {
      font-weight: 500;
    }
    :host([modern]) tbody tr:last-child > * {
      border-bottom: none;
    }
    :host([modern]) .pagination {
      gap: var(--sl-spacing-small);
      justify-content: flex-end;
      margin-top: var(--sl-spacing-small);
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
  `;
  /** A button in the frame's own look: console buttons in the new frame. */
  private button(
    label: string,
    disabled: boolean,
    action: () => void
  ): TemplateResult {
    return this.hasAttribute('modern')
      ? html`<sl-button size="small" ?disabled=${disabled} @click=${action}
          >${label}</sl-button
        >`
      : html`<button type="button" ?disabled=${disabled} @click=${action}>
          ${label}
        </button>`;
  }
  connectedCallback(): void {
    super.connectedCallback();
    this.toggleAttribute('modern', isNewConsole());
    window.addEventListener('runner-policy-changed', this.refresh);
    void this.start();
  }
  disconnectedCallback(): void {
    ++this.generation;
    this.enabled = false;
    this.page = null;
    this.error = '';
    this.loading = false;
    window.removeEventListener('runner-policy-changed', this.refresh);
    super.disconnectedCallback();
  }
  private async start(): Promise<void> {
    const generation = ++this.generation;
    try {
      const features = await getFeatures();
      if (
        generation !== this.generation ||
        !features.features.runner_requirement_policy
      )
        return;
      const user = await getUserProfile();
      if (
        generation !== this.generation ||
        !hasPermission(user.permissions, 'view_users')
      )
        return;
      this.enabled = true;
      await this.load(0);
    } catch {
      if (generation === this.generation) {
        this.enabled = true;
        this.error = 'Could not load runner compliance.';
      }
    }
  }
  private async load(skip: number): Promise<void> {
    if (!this.enabled) return;
    const generation = ++this.generation;
    this.loading = true;
    this.error = '';
    try {
      const page = await runnerPolicyRequest<RunnerCompliance>(
        `runner-compliance?skip=${skip}&limit=100`
      );
      if (generation === this.generation) this.page = page;
    } catch (error) {
      if (generation === this.generation)
        this.error =
          error instanceof Error
            ? error.message
            : 'Could not load runner compliance.';
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }
  private renderInventory(member: MemberCompliance) {
    if (!member.inventory_known) return 'Inventory unknown';
    const entries = member.harnesses;
    const ungoverned = entries.filter(
      (entry) => entry.governance === 'ungoverned'
    ).length;
    const rows = entries.map(
      (entry) =>
        html`<div>
          ${entry.display_name || entry.harness} · ${entry.governance}
          <small>${entry.runner_name}</small>
        </div>`
    );
    return html`<small
        >${member.inventory_fresh ? 'Fresh inventory' : 'Stale inventory'}</small
      >
      ${
        entries.length > 1
          ? html`<details>
              <summary>
                ${entries.length} harness
                entries${ungoverned ? ` · ${ungoverned} ungoverned` : ''}
              </summary>
              ${rows}
            </details>`
          : entries.length
            ? rows
            : 'No harnesses reported'
      }`;
  }

  render() {
    if (!this.enabled) return nothing;
    return html`<section aria-label="Member runner compliance">
      <div class="head">
        <div>
          <h2>Member runner compliance</h2>
          <p>
            Compliance reflects runner heartbeats. Inventory freshness is shown
            separately; unenrolled machines are not visible.
          </p>
        </div>
        ${this.button('Refresh compliance', this.loading, this.refresh)}
      </div>
      ${this.loading ? html`<p role="status">Loading compliance…</p>` : nothing}
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        this.page
          ? html`<p>
                ${this.page.total} active members. Updated
                ${formatLocalDateTime(this.page.generated_at)}. Counts below
                cover this page.
              </p>
              <p>
                ${Object.entries(this.page.counts)
                  .map(
                    ([state, count]) => `${complianceLabel(state)}: ${count}`
                  )
                  .join(' · ')}
              </p>
              <div
                class="scroll"
                role="region"
                aria-label="Runner compliance roster"
                tabindex="0"
              >
                <table>
                  <thead>
                    <tr>
                      <th scope="col">Member</th>
                      <th scope="col">Compliance</th>
                      <th scope="col">Last heartbeat</th>
                      <th scope="col">Runners</th>
                      <th scope="col">Harness inventory</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${repeat(
                      this.page.members,
                      (member) => member.user_id,
                      (member) =>
                        html`<tr>
                          <th scope="row">
                            ${memberName(member) || 'Member'}<small
                              >${member.email ?? ''}</small
                            >
                          </th>
                          <td>
                            ${complianceLabel(member.state)}<small
                              >${member.requirement} ·
                              ${member.enforcement === 'warn' ? 'Warn' : 'Report only'}
                              · ${member.policy_source}</small
                            >${member.grace_until ? html`<small>Grace until ${formatLocalDateTime(member.grace_until)}</small>` : nothing}
                          </td>
                          <td>
                            ${member.last_heartbeat ? formatLocalDateTime(member.last_heartbeat) : 'Never'}
                          </td>
                          <td>
                            ${member.runners.length ? member.runners.map((runner) => html`<div>${runner.name} · ${runner.status}</div>`) : 'No runners'}
                          </td>
                          <td>${this.renderInventory(member)}</td>
                        </tr>`
                    )}
                  </tbody>
                </table>
              </div>
              ${!this.page.members.length ? html`<p>No members on this page.</p>` : nothing}
              <div class="pagination">
                ${this.button(
                  'Previous members',
                  this.loading || this.page.skip === 0,
                  () => void this.load(Math.max(0, this.page!.skip - 100))
                )}<span
                  >${this.page.skip + (this.page.members.length ? 1 : 0)}–${this.page.skip + this.page.members.length}
                  of ${this.page.total}</span
                >${this.button(
                  'Next members',
                  this.loading ||
                    this.page.skip + this.page.members.length >=
                      this.page.total,
                  () => void this.load(this.page!.skip + 100)
                )}
              </div>`
          : nothing
      }
    </section>`;
  }
}
