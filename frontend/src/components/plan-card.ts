import { disclose } from '../console-motion';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import type {
  OutcomeChoice,
  PlanStep,
  RailFacts,
  TeamPlan,
} from '../console-plan-api';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../styles/reduced-motion';
import {
  nextStep,
  outcomeTitle,
  RAIL_STEPS,
  STATE_LABEL,
  stepAction,
  stepWords,
  TEAM_STEPS,
} from '../utils/plan-catalogue';

/** Events the rows raise; the owner opens the dialog in place. */
export type PlanRowEvent =
  | 'plan-handoff'
  | 'plan-handback'
  | 'plan-skip'
  | 'plan-restore'
  | 'plan-controls';

/** The six step keys in plan order. */
const ORDER = Object.keys(TEAM_STEPS);

/** A required row's outcome progress, when the team choice is not chosen. */
export function railFacts(step: PlanStep): RailFacts | undefined {
  const rail = step.facts.rail as RailFacts | undefined;
  return rail && typeof rail.total === 'number' ? rail : undefined;
}

/** "{outcome} · N of M steps complete · {next} next." for an outcome row. */
export function railSentence(rail: RailFacts): string {
  const head = `${outcomeTitle(rail.outcome)} · ${rail.verified} of ${rail.total} steps complete`;
  if (rail.verified >= rail.total || !rail.next) return head + '.';
  const next = RAIL_STEPS[rail.next]?.title ?? rail.next;
  return `${head} · ${next} next.`;
}

/** Required rows only: optional rows count for nothing. */
export function requiredSteps(steps: PlanStep[]): PlanStep[] {
  return steps.filter((step) => !step.optional);
}

/**
 * One sentence of the plan's state, as on the page and the Home card. A count
 * of nothing says nothing on Home, and neither does the reader's own name.
 */
export function planSummary(
  plan: TeamPlan,
  reader?: string,
  home = false
): string {
  const { verified, skipped, total } = plan.progress;
  const parts: string[] = [];
  if (verified || !home) parts.push(`${verified} of ${total} verified`);
  if (skipped) parts.push(`${skipped} skipped`);
  const next = plan.steps.find((step) => step.key === plan.next?.key);
  if (next) {
    parts.push(`${stepWords(next).title} next`);
    if (next.owner?.name && next.owner.id !== reader)
      parts.push(next.owner.name);
  } else if (verified + skipped === total && total) {
    parts.push('Complete');
  }
  return parts.join(' · ');
}

/** A member's own next step: the earliest that needs work, else the first. */
function ownNext(plan: TeamPlan): PlanStep | undefined {
  return nextStep(plan.steps) ?? plan.steps[0];
}

/** "You own N of 6 steps · {step} · {state}" for a member who is not an editor. */
export function memberSummary(plan: TeamPlan): string {
  const next = ownNext(plan);
  const parts = [`You own ${plan.steps.length} of 6 steps`];
  if (next) parts.push(stepWords(next).title, STATE_LABEL[next.state]);
  return parts.join(' · ');
}

/** "{step} · Step N of 6 · {state}" after "Your plan" on a member's Home. */
export function memberHomeLine(plan: TeamPlan): string {
  const next = ownNext(plan);
  if (!next) return '';
  const number = next.number ?? ORDER.indexOf(next.key) + 1;
  return [
    stepWords(next).title,
    `Step ${number} of 6`,
    STATE_LABEL[next.state],
  ].join(' · ');
}

/** Short date for owner lines, in the reader's locale. */
function day(at: string | null | undefined): string {
  if (!at) return '';
  const date = new Date(at);
  return Number.isNaN(date.getTime())
    ? ''
    : date.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}

/** The one quiet line under the owner's name: the first that applies. */
export function ownerLine(step: PlanStep): string {
  if (step.owner_left) return 'Owner left';
  if (step.invitation)
    return `Invitation ${step.invitation.status} · ${step.invitation.email}`;
  const assigned = step.assigned;
  if (assigned?.back)
    return `Handed back by ${assigned.by ?? 'a colleague'}: "${assigned.reason ?? ''}"`;
  if (assigned?.by_you) return `Handed over by you on ${day(assigned.at)}`;
  if (assigned?.to_you && assigned.by)
    return `Handed to you by ${assigned.by} on ${day(assigned.at)}`;
  return '';
}

const rowStyles = css`
  .rows {
    background: var(--console-surface);
    border-radius: var(--sl-border-radius-large);
  }
  .row {
    display: grid;
    grid-template-columns: 32px minmax(0, 1fr) minmax(8ch, 160px) 140px 32px;
    gap: var(--sl-spacing-medium);
    align-items: center;
    padding: var(--sl-spacing-medium) var(--sl-spacing-large);
    scroll-margin-top: 80px;
  }
  .row + .row {
    border-top: 1px solid var(--console-hairline);
  }
  .row:target {
    background: var(--console-hover-tint);
  }
  .mark {
    width: 24px;
    height: 24px;
    border-radius: 50%;
    border: 1px solid var(--console-hairline);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: var(--console-text-meta);
    color: var(--console-meta-color);
  }
  .mark.done {
    border-color: transparent;
    color: var(--sl-color-success-600);
    font-size: 18px;
  }
  .mark.needs_you {
    border-color: var(--sl-color-warning-600);
    color: var(--sl-color-warning-600);
  }
  .name {
    font-weight: 600;
    overflow-wrap: anywhere;
  }
  .need {
    margin-top: 2px;
    font-size: var(--console-text-meta);
    color: var(--console-meta-color);
  }
  .evidence {
    margin-top: 2px;
    font-size: var(--console-text-meta);
    overflow-wrap: anywhere;
  }
  .evidence .state {
    color: var(--console-meta-color);
  }
  .evidence .state.needs_you {
    color: var(--sl-color-warning-600);
  }
  .owner {
    font-size: var(--console-text-meta);
    overflow-wrap: anywhere;
  }
  .owner .pending {
    display: block;
    color: var(--console-meta-color);
  }
  .action sl-button {
    width: 100%;
  }
  .resume {
    display: inline-flex;
    align-items: center;
    color: var(--console-link-color);
    font-size: var(--console-text-meta);
    overflow-wrap: anywhere;
    margin-top: var(--sl-spacing-x-small);
  }
  .quiet .name,
  .quiet .owner {
    font-weight: 400;
    color: var(--console-meta-color);
  }
  .optional {
    font-weight: 400;
    font-size: var(--console-text-meta);
    color: var(--console-meta-color);
  }
  @media (max-width: 1023px) {
    .row {
      grid-template-columns: 28px minmax(0, 1fr) 140px 32px;
    }
    .owner {
      grid-column: 2;
      grid-row: 2;
    }
    .action {
      grid-column: 3;
      grid-row: 1 / span 2;
    }
    .menu {
      grid-column: 4;
      grid-row: 1 / span 2;
    }
  }
  @media (max-width: 767px) {
    .row {
      grid-template-columns: 28px minmax(0, 1fr) 32px;
      padding: var(--sl-spacing-medium);
    }
    .owner {
      grid-column: 2;
      grid-row: 2;
    }
    .action {
      grid-column: 2;
      grid-row: 3;
    }
    .menu {
      grid-column: 3;
      grid-row: 1;
    }
    .action sl-button::part(base) {
      min-height: 44px;
      align-items: center;
    }
  }
`;

/**
 * The six ordered rows of the team plan: need, derived state and evidence,
 * one owner, one button, and Hand off, Skip and Restore in a row menu.
 */
@customElement('plan-rows')
export class PlanRows extends LitElement {
  @property({ attribute: false }) steps: PlanStep[] = [];
  @property({ type: Boolean }) editor = false;
  /** Rails chosen with the plan; unrelated steps read as optional. */
  @property({ attribute: false }) rails: string[] = [];

  static styles = [unsafeCSS(consoleStyles), reducedMotionStyles, rowStyles];

  private emit(type: PlanRowEvent, step: PlanStep): void {
    this.dispatchEvent(
      new CustomEvent(type, { detail: step, bubbles: true, composed: true })
    );
  }

  private resumeLinks(step: PlanStep): unknown {
    // An outcome row already links to its outcome with its own button.
    if (!this.editor || railFacts(step)) return nothing;
    const rows: Partial<Record<OutcomeChoice, string>> = {
      approve: 'controls',
      govern: 'agents',
      review: 'review',
      automate: 'presets',
    };
    return (this.rails as OutcomeChoice[])
      .filter((choice) => rows[choice] === step.key)
      .map(
        (choice) => html`
          <a class="resume" href=${'/console?outcome=' + choice}
            >${outcomeTitle(choice)}</a
          >
        `
      );
  }

  private renderMark(step: PlanStep, index: number): unknown {
    const number = step.number ?? index + 1;
    if (step.state === 'done')
      return html`<span class="mark done" aria-hidden="true"
        ><sl-icon name="check-lg"></sl-icon
      ></span>`;
    return html`<span class="mark ${step.state}" aria-hidden="true"
      >${number}</span
    >`;
  }

  private renderEvidence(step: PlanStep, need = ''): unknown {
    if (step.state === 'skipped' && step.skipped)
      return html`<div class="evidence">
        <span class="state">Skipped</span> · ${step.skipped.reason}
        ${step.skipped.by ? html` · ${step.skipped.by}` : nothing}
        ${step.skipped.at ? html` · <time datetime=${step.skipped.at}>${new Date(step.skipped.at).toLocaleString()}</time>` : nothing}
      </div>`;
    const rail = railFacts(step);
    if (rail)
      return html`<div class="evidence">
        ${
          step.state === 'done'
            ? nothing
            : html`<span class="state ${step.state}"
                  >${STATE_LABEL[step.state]}</span
                >
                · `
        }${railSentence(rail)}
      </div>`;
    // Nothing measured yet: the need line already says it.
    if (step.state === 'todo' && step.evidence.trim() === need.trim())
      return nothing;
    const label =
      step.state === 'done' || step.state === 'todo'
        ? nothing
        : html`<span class="state ${step.state}"
              >${STATE_LABEL[step.state]}</span
            >
            · `;
    return html`<div class="evidence">${label}${step.evidence}</div>`;
  }

  private renderAction(step: PlanStep): unknown {
    if (step.state === 'skipped' || step.facts.reason === 'no_access')
      return nothing;
    const { label, href } = stepAction(step);
    const rail = railFacts(step);
    if (rail)
      return html`<sl-button
        size="small"
        href=${`/console?outcome=${rail.outcome}`}
        >${step.state === 'done' ? label : 'Continue'}</sl-button
      >`;
    if (step.key === 'controls')
      return html`<sl-button
        size="small"
        @click=${() => this.emit('plan-controls', step)}
        >${step.state === 'done' ? 'Open controls' : 'Open next control'}</sl-button
      >`;
    return html`<sl-button size="small" href=${href}>${label}</sl-button>`;
  }

  private renderMenu(step: PlanStep): unknown {
    const editing = this.editor && step.state !== 'done';
    const back = step.can_hand_back === true && step.state !== 'done';
    if (!editing && !back) return html`<span></span>`;
    const title = stepWords(step).title;
    return html`<sl-dropdown placement="bottom-end" hoist>
      <sl-icon-button
        slot="trigger"
        name="three-dots"
        label=${`More for ${title}`}
      ></sl-icon-button>
      <sl-menu
        @sl-select=${(event: CustomEvent<{ item: { value: string } }>) => {
          const value = event.detail.item.value as PlanRowEvent;
          this.emit(value, step);
        }}
      >
        ${
          editing &&
          !(step.facts.can_search === false && step.facts.can_invite === false)
            ? html`<sl-menu-item value="plan-handoff">Hand off</sl-menu-item>`
            : nothing
        }
        ${back ? html`<sl-menu-item value="plan-handback">Hand back</sl-menu-item>` : nothing}
        ${
          !editing
            ? nothing
            : step.state === 'skipped'
              ? html`<sl-menu-item value="plan-restore">Restore</sl-menu-item>`
              : step.optional
                ? nothing
                : html`<sl-menu-item value="plan-skip">Skip</sl-menu-item>`
        }
      </sl-menu>
    </sl-dropdown>`;
  }

  /** Another person's step, for a member: number and title only. */
  private renderQuiet(key: string, index: number): unknown {
    return html`<div class="row quiet" role="listitem" id=${key}>
      <span class="mark" aria-hidden="true">${index + 1}</span>
      <div class="name">${TEAM_STEPS[key].title}</div>
      <div class="owner">Someone else's step</div>
      <div class="action"></div>
      <div class="menu"></div>
    </div>`;
  }

  render() {
    // A member who is not an editor sees all six titles in order; only
    // their own steps were sent, so the rest come from the page's words.
    if (!this.editor && this.steps.length && this.steps.length < 6) {
      const mine = new Map(this.steps.map((step) => [step.key, step]));
      return html`<div class="rows" role="list" aria-label="Rollout steps">
        ${ORDER.map((key, index) => {
          const step = mine.get(key);
          return step
            ? this.renderRow(step, index)
            : this.renderQuiet(key, index);
        })}
      </div>`;
    }
    return html`<div class="rows" role="list" aria-label="Rollout steps">
      ${this.steps.map((step, index) => this.renderRow(step, index))}
    </div>`;
  }

  private renderRow(step: PlanStep, index: number): unknown {
    const words = stepWords(step);
    return html`<div class="row" role="listitem" id=${step.key}>
      ${this.renderMark(step, index)}
      <div>
        <div class="name">
          ${words.title}
          ${
            step.optional
              ? html`<span class="optional">Optional</span>`
              : nothing
          }
        </div>
        <div class="need">${words.need}</div>
        ${this.renderEvidence(step, words.need)} ${this.resumeLinks(step)}
      </div>
      <div class="owner">
        ${step.owner?.name ?? (step.unowned ? 'No owner' : nothing)}
        ${
          ownerLine(step)
            ? html`<span class="pending">${ownerLine(step)}</span>`
            : nothing
        }
      </div>
      <div class="action">${this.renderAction(step)}</div>
      <div class="menu">${this.renderMenu(step)}</div>
    </div>`;
  }
}

/** A required step is To do, Waiting or Needs you. */
export function needsWork(steps: PlanStep[]): boolean {
  return requiredSteps(steps).some((step) =>
    ['todo', 'waiting', 'needs_you'].includes(step.state)
  );
}

const RECEIPT_KEY = 'preloop.console.plan.receipt';
const OPEN_KEY = 'preloop.console.plan.open';

/** Presentation state stays with the person: local, never shared. */
function remembered(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function remember(key: string, value: string | null): void {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // Private browsing: the choice lasts for this page only.
  }
}

/**
 * Your plan on Home for the team rollout: one line with progress, the next
 * step and its owner, opening in place to the same six rows. When every
 * step is verified or skipped it leaves one dismissible receipt.
 */
@customElement('plan-card')
export class PlanCard extends LitElement {
  @property({ attribute: false }) plan?: TeamPlan;
  @property({ type: Boolean }) editor = false;
  /** Key per account so a receipt dismissed elsewhere stays separate. */
  @property() scope = '';
  @state() private open = false;
  @state() private dismissed = false;

  static styles = [
    unsafeCSS(consoleStyles),
    reducedMotionStyles,
    css`
      :host {
        display: block;
      }
      section {
        /* Keeps the bar's margin inside: outside it doubled the gap below. */
        display: flow-root;
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      .head {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      .summary {
        flex: 1;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .links {
        display: flex;
        gap: var(--sl-spacing-medium);
      }
      button.link,
      a {
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 0;
        font: inherit;
        cursor: pointer;
        text-decoration: none;
      }
      .bar {
        height: 4px;
        margin: 0 var(--sl-spacing-large) var(--sl-spacing-medium);
        background: var(--console-hairline);
        border-radius: 2px;
        overflow: hidden;
      }
      .bar span {
        display: block;
        height: 100%;
        background: var(--sl-color-primary-600);
      }
      plan-rows {
        display: block;
        border-top: 1px solid var(--console-hairline);
      }
      @media (max-width: 767px) {
        .links {
          width: 100%;
        }
        button.link,
        a {
          min-height: 44px;
          display: inline-flex;
          align-items: center;
        }
      }
    `,
  ];

  private get receiptKey(): string {
    return `${RECEIPT_KEY}.${this.scope}`;
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.open = remembered(OPEN_KEY + this.scope) === 'team';
    this.dismissed = remembered(this.receiptKey) === 'dismissed';
  }

  private toggle(): void {
    this.open = !this.open;
    remember(OPEN_KEY + this.scope, this.open ? 'team' : null);
  }

  protected willUpdate(): void {
    // A required step that needs work again brings the line back and
    // forgets the dismissal, so the next completion shows a new receipt.
    // "Cannot tell yet" alone never does: a slow read is not undone work.
    if (this.dismissed && this.plan && needsWork(this.plan.steps)) {
      this.dismissed = false;
      remember(this.receiptKey, null);
    }
  }

  private dismiss(): void {
    this.dismissed = true;
    remember(this.receiptKey, 'dismissed');
  }

  render() {
    const plan = this.plan;
    if (!plan || !plan.steps.length) return nothing;
    // A member who is not an editor: their own step and its place.
    if (!this.editor) {
      const own = ownNext(plan);
      return html`<section aria-label="Your plan">
        <div class="head">
          <h2>Your plan</h2>
          <span class="summary">${memberHomeLine(plan)}</span>
          <span class="links">
            <a href=${`/console/plan${own ? '#' + own.key : ''}`}>Open plan</a>
          </span>
        </div>
      </section>`;
    }
    const { verified, skipped, total } = plan.progress;
    const complete = verified + skipped === total;
    // No step to take: the plan has nothing to say on Home.
    if (!total || (!complete && !needsWork(plan.steps))) return nothing;
    if (complete) {
      if (this.dismissed) return nothing;
      return html`<section aria-label="Your plan">
        <div class="head">
          <h2>Your plan</h2>
          <span class="summary" role="status"
            >Rollout complete. ${verified} verified, ${skipped} skipped.</span
          >
          <span class="links">
            <a href="/console/plan">Open plan</a>
            <button class="link" @click=${this.dismiss}>Dismiss</button>
          </span>
        </div>
      </section>`;
    }
    const next = nextStep(requiredSteps(plan.steps));
    return html`<section aria-label="Your plan">
      <div class="head">
        <h2>Your plan</h2>
        <span class="summary"
          >${planSummary(plan, currentConsoleSession()?.cache.scope.person, true)}</span
        >
        <span class="links">
          <button
            class="link"
            aria-expanded=${this.open ? 'true' : 'false'}
            @click=${this.toggle}
          >
            ${this.open ? 'Collapse' : 'Expand'}
          </button>
          <a href=${`/console/plan${next ? '#' + next.key : ''}`}>Open plan</a>
        </span>
      </div>
      ${
        this.open || !verified
          ? nothing
          : html`<div
              class="bar"
              role="progressbar"
              aria-label="Plan progress"
              aria-valuemin="0"
              aria-valuemax=${total}
              aria-valuenow=${verified}
            >
              <span
                style=${`width:${total ? (verified / total) * 100 : 0}%`}
              ></span>
            </div>`
      }
      ${disclose(
        this.open,
        () =>
          html`<plan-rows
            .steps=${plan.steps}
            .rails=${plan.rails}
            ?editor=${this.editor}
          ></plan-rows>`
      )}
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'plan-rows': PlanRows;
    'plan-card': PlanCard;
  }
}
