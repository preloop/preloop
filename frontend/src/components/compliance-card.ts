import { LitElement, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { overviewCardStyles } from './overview-card-styles';
import { complianceSectionHref } from '../compliance-settings';
import {
  CHECK_NAMES,
  type CheckScope,
  type ComplianceCheck,
} from '../utils/overview-compliance';

export const ALL_CLEAR = 'No exceptions in evaluated checks';
export const NO_POLICIES = 'No policies configured';
export const OSS_COVERAGE_NOTE =
  'Preloop Cloud Team and Enterprise add device, people and required-runner checks across the fleet.';

const SCOPE_LABELS: Record<CheckScope, string> = {
  now: 'Now',
  period: 'Selected period',
};

/**
 * Compliance: whether the fleet keeps to the account's standards.
 *
 * Rows in two scopes, each a count and a way to its evidence. **Now** is the
 * state of the fleet at this moment (discovered agents not onboarded,
 * unapproved extensions loaded, agents over budget); **Selected period**
 * counts what policy did in the page range (redactions, blocks). A check
 * that measured zero is not drawn, a check whose read failed says
 * "Unavailable", and when every evaluated check is zero the card says so in
 * one line and names what it checked. The OSS edition adds one line naming
 * what the paid editions check besides.
 */
@customElement('compliance-card')
export class ComplianceCard extends LitElement {
  @property({ attribute: false }) checks: ComplianceCheck[] = [];
  /** False when the account has no tool policy; null while unknown. */
  @property({ attribute: false }) policiesConfigured: boolean | null = null;
  @property({ type: Boolean }) oss = false;
  @property({ type: String }) rangePhrase = '';

  @state() private open = false;

  static styles = [unsafeCSS(consoleStyles), overviewCardStyles];

  private emitAction(action: string): void {
    this.dispatchEvent(
      new CustomEvent(action, { bubbles: true, composed: true })
    );
  }

  private renderCheck(check: ComplianceCheck) {
    const value = check.value;
    const unavailable = value === 'unavailable';
    const label = unavailable
      ? check.label.charAt(0).toUpperCase() + check.label.slice(1)
      : check.label;
    const text = unavailable
      ? html`${label}`
      : html`${(value as number).toLocaleString()}
        ${value === 1 ? check.one : label}`;
    const link = check.action
      ? html`<button
          type="button"
          class="link-button row-primary"
          @click=${() => this.emitAction(check.action as string)}
        >
          ${text}
        </button>`
      : html`<a class="row-primary" href=${check.href ?? '#'}>${text}</a>`;
    return html`<div class="check-row" data-check=${check.id}>
      ${link}
      ${
        unavailable
          ? html`<span class="output-when">Unavailable</span>`
          : nothing
      }
      <a
        class="output-when"
        data-manage=${check.section}
        href=${complianceSectionHref(check.section)}
        aria-label=${`Manage the policy for ${check.label}`}
        >Manage</a
      >
    </div>`;
  }

  /** Counts above zero and failed reads; zeros are not exceptions. */
  get visibleChecks(): ComplianceCheck[] {
    return this.checks.filter(
      (check) =>
        check.value === 'unavailable' ||
        (typeof check.value === 'number' && check.value > 0)
    );
  }

  get summary(): string {
    const shown = this.visibleChecks.filter(
      (check) => check.value !== 'unavailable'
    );
    // Counts of different things do not add up; say how many checks flag.
    const flagged = shown.length;
    return flagged === 0
      ? ALL_CLEAR
      : `${flagged} of ${this.checks.length} checks flagged`;
  }

  private renderBody() {
    const loading = this.checks.some((check) => check.value === null);
    if (loading && this.visibleChecks.length === 0) {
      return html`<sl-skeleton
        effect="none"
        style="width: 70%; height: 1rem;"
      ></sl-skeleton>`;
    }
    const visible = this.visibleChecks;
    const evaluated = this.checks.filter(
      (check) => typeof check.value === 'number'
    );
    const noPolicies =
      this.policiesConfigured === false
        ? html`<div class="empty-line" data-testid="compliance-no-policies">
            ${NO_POLICIES} ·
            <a href="/console/policies">Configure policies</a>
          </div>`
        : nothing;
    const coverage = this.oss
      ? html`<div class="meta" data-testid="compliance-coverage">
          ${OSS_COVERAGE_NOTE}
        </div>`
      : nothing;
    if (visible.length === 0) {
      const names = [
        ...new Set(evaluated.map((check) => CHECK_NAMES[check.id] ?? check.id)),
      ];
      return html`${noPolicies}
        <div class="empty-line" data-testid="compliance-clear">
          ${ALL_CLEAR}
        </div>
        ${
          names.length
            ? html`<div class="meta">Checked: ${names.join(', ')}.</div>`
            : nothing
        }
        ${coverage}`;
    }
    const scopes = (['now', 'period'] as CheckScope[])
      .map((scope) => ({
        scope,
        rows: visible.filter((check) => check.scope === scope),
      }))
      .filter((group) => group.rows.length > 0);
    return html`${noPolicies}
      <div
        class="figures detail-toggle-summary"
        data-testid="compliance-summary"
      >
        ${this.summary}
      </div>
      <button
        type="button"
        class="link-button detail-toggle"
        aria-expanded=${this.open ? 'true' : 'false'}
        aria-controls="compliance-detail"
        @click=${() => (this.open = !this.open)}
      >
        ${this.open ? 'Hide checks' : 'Show checks'}
      </button>
      <div
        id="compliance-detail"
        class="detail checks ${this.open ? 'open' : ''}"
        data-testid="compliance-rows"
      >
        ${scopes.map(
          (group) =>
            html`<div class="scope">
                ${SCOPE_LABELS[group.scope]}${
                  group.scope === 'period' && this.rangePhrase
                    ? html` · ${this.rangePhrase}`
                    : nothing
                }
              </div>
              ${group.rows.map((check) => this.renderCheck(check))}`
        )}
      </div>
      ${coverage}`;
  }

  render() {
    return html`
      <sl-card class="content-card">
        <div slot="header" class="card-head">
          <div class="title">Compliance</div>
          <a class="range" href="/console/settings/compliance"
            >Manage compliance</a
          >
        </div>
        <div class="body">${this.renderBody()}</div>
      </sl-card>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'compliance-card': ComplianceCard;
  }
}
