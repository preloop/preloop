import { disclose } from '../console-motion';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import './plan-target';
import {
  PLAN_CHANGED_EVENT,
  type OutcomeRail,
  type PlanStep,
} from '../console-plan-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../styles/reduced-motion';
import {
  nextStep,
  outcomeTitle,
  STATE_LABEL,
  stepAction,
  stepWords,
} from '../utils/plan-catalogue';

const OPEN_KEY = 'preloop.console.rail.closed';
const EXPANDED_KEY = 'preloop.console.rail.expanded';
const DONE_KEY = 'preloop.console.rail.dismissed';

function stored(key: string): string[] {
  try {
    return JSON.parse(localStorage.getItem(key) ?? '[]');
  } catch {
    return [];
  }
}

function store(key: string, values: string[]): void {
  try {
    localStorage.setItem(key, JSON.stringify(values));
  } catch {
    // The choice lasts for this page only.
  }
}

const STATE_ICON: Record<string, string> = {
  done: 'check-lg',
  waiting: 'clock',
  needs_you: 'exclamation-circle',
  unknown: 'question-circle',
  todo: 'circle',
};

/**
 * Your plan for one outcome: closed it names the outcome, progress and the
 * next step; open it lists each ordered need with its derived state,
 * evidence and link, with Continue beside the first actionable step.
 * A finished outcome becomes one dismissible line.
 */
@customElement('outcome-rail')
export class OutcomeRailView extends LitElement {
  @property({ attribute: false }) rail?: OutcomeRail;
  /** Key per account so dismissals stay with their account. */
  @property() scope = '';
  /** A title for the personal plan, which has no outcome. */
  @property() heading = '';
  @property({ type: Boolean }) resume = false;
  @property({ type: Boolean }) compact = false;
  @state() private closed = false;
  @state() private dismissed = false;
  /** Collapsed by hand on this page; a refresh must not open it again. */
  private folded = '';

  static styles = [
    unsafeCSS(consoleStyles),
    reducedMotionStyles,
    css`
      :host {
        display: block;
      }
      section {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      .head {
        flex-wrap: wrap;
        display: flex;
        align-items: baseline;
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      .head.compact {
        padding-block: var(--sl-spacing-x-small);
        min-height: 44px;
        box-sizing: border-box;
        align-items: center;
        font-size: var(--console-text-body);
      }
      .head.compact .next {
        white-space: normal;
        overflow-wrap: anywhere;
      }
      @media (max-width: 767px) {
        .head.compact {
          display: grid;
          grid-template-columns: minmax(0, 1fr) auto;
          gap: 0 var(--sl-spacing-small);
          padding-block: 0;
        }
        .head.compact .summary {
          grid-column: 1/-1;
          grid-row: 2;
        }
        .head.compact .link {
          grid-column: 2;
          grid-row: 1;
          min-height: 44px;
        }
        .head.compact:has(.next) .summary {
          grid-column: 1;
          grid-row: 2;
          padding-bottom: var(--sl-spacing-x-small);
        }
        .head.compact .next {
          grid-column: 2;
          grid-row: 2;
          justify-self: end;
          max-width: 8rem;
        }
      }
      .head + .body {
        border-top: 1px solid var(--console-hairline);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      .summary {
        flex: 1;
        min-width: 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      .summary[role='status'] {
        flex-basis: 12rem;
      }
      .body {
        padding: var(--sl-spacing-small) var(--sl-spacing-large)
          var(--sl-spacing-medium);
      }
      .outcome {
        font-weight: 600;
        margin-top: var(--sl-spacing-x-small);
      }
      .count {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .step {
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        gap: var(--sl-spacing-small);
        align-items: center;
        padding: var(--sl-spacing-small) 0;
      }
      .step + .step {
        border-top: 1px solid var(--console-hairline);
      }
      .step > div {
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .need,
      .evidence {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      .evidence.needs_you {
        color: var(--sl-color-warning-600);
      }
      .icon {
        font-size: 16px;
        color: var(--console-meta-color);
      }
      .title {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      .icon.done {
        color: var(--sl-color-success-600);
      }
      .icon.needs_you {
        color: var(--sl-color-warning-600);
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
        white-space: nowrap;
      }
      .title a {
        color: inherit;
        white-space: normal;
      }
      .title a:hover,
      .title a:focus-visible {
        color: var(--console-link-color);
      }
      @media (max-width: 767px) {
        .head {
          gap: var(--sl-spacing-small);
        }
        .head,
        .body {
          padding-inline: var(--sl-spacing-medium);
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

  private get key(): string {
    return `${this.scope}:${this.heading || this.rail?.outcome}:${this.rail?.target?.id ?? ''}`;
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (
      changed.has('rail') ||
      changed.has('scope') ||
      changed.has('compact') ||
      changed.has('resume')
    ) {
      this.closed =
        (this.resume && this.folded === this.key) ||
        (!this.resume &&
          (stored(OPEN_KEY).includes(this.key) ||
            (this.compact && !stored(EXPANDED_KEY).includes(this.key))));
      this.dismissed = stored(DONE_KEY).includes(this.key);
    }
    const progress = this.rail?.progress;
    this.hidden = !!(
      this.dismissed &&
      !this.resume &&
      progress?.total &&
      progress.total === progress.verified
    );
  }

  private toggle(): void {
    this.closed = !this.closed;
    this.folded = this.closed ? this.key : '';
    for (const [key, active] of [
      [OPEN_KEY, this.closed],
      [EXPANDED_KEY, !this.closed],
    ] as const) {
      const rest = stored(key).filter((value) => value !== this.key);
      store(key, active ? [...rest, this.key] : rest);
    }
  }

  private dismiss(): void {
    this.dismissed = true;
    store(DONE_KEY, [...stored(DONE_KEY), this.key]);
  }

  private renderStep(step: PlanStep, next?: PlanStep): unknown {
    const words = stepWords(step);
    const action = stepAction(step);
    const personal = Boolean(this.heading);
    const right =
      personal && step.state === 'done'
        ? html`<sl-icon
            class="icon done"
            name="check-lg"
            label="Connected"
          ></sl-icon>`
        : step.state === 'unknown'
          ? step.facts.reason === 'error'
            ? html`<button
                class="link"
                @click=${() => window.dispatchEvent(new CustomEvent(PLAN_CHANGED_EVENT))}
              >
                Retry
              </button>`
            : nothing
          : personal && step.state === 'todo' && step.key.startsWith('sign_in:')
            ? html`<button
                class="link"
                @click=${() => this.dispatchEvent(new CustomEvent('plan-sign-in', { detail: step, bubbles: true, composed: true }))}
              >
                Sign in
              </button>`
            : personal && step.state === 'todo'
              ? html`<a href=${action.href}>Connect</a>`
              : step === next && step.state !== 'waiting'
                ? html`<a href=${action.href}>Continue</a>`
                : (step.state === 'done' ||
                      step.state === 'waiting' ||
                      step.state === 'needs_you') &&
                    step.href
                  ? html`<a href=${action.href}>${action.label}</a>`
                  : step.state === 'done'
                    ? nothing
                    : html`<sl-icon
                        class="icon ${step.state}"
                        name=${STATE_ICON[step.state] ?? 'circle'}
                        label=${STATE_LABEL[step.state]}
                      ></sl-icon>`;
    const evidence =
      step.facts.reason === 'choose'
        ? words.need
        : step.state === 'todo'
          ? step.evidence || words.need
          : `${step.state === 'done' ? '' : STATE_LABEL[step.state] + ' · '}${step.evidence}`;
    const named = this.rail?.target?.name;
    const where =
      step.state === 'done' && named && !evidence.includes(named)
        ? ` · ${named}`
        : '';
    const doneMark =
      step.state === 'done' && !personal
        ? html`<sl-icon
            class="icon done"
            name="check-lg"
            label="Done"
          ></sl-icon>`
        : nothing;
    // A title opens the step's own dialog. A step that waits for another one
    // would only open an empty list, so it stays plain text.
    const opens =
      !personal &&
      step.state !== 'unknown' &&
      !!step.href &&
      (step.state !== 'todo' ||
        step === next ||
        /[?&](dialog|add_server|setup)=/.test(action.href));
    const title = opens
      ? html`<a href=${action.href}>${words.title}</a>`
      : words.title;
    return html`<div class="step ${step.state}">
      <div>
        <div class="title">${doneMark}${title}</div>
        <div class="evidence ${step.state}">${evidence}${where}</div>
      </div>
      ${right}
    </div>`;
  }

  /**
   * Whether there is something to choose the plan's evidence from. Before
   * the first server exists the list is empty, and "Choose server" above
   * "Connect a server" is a wrong turn.
   */
  private get choosable(): boolean {
    const { target, steps } = this.rail!;
    return (
      !!target &&
      (!!target.name ||
        steps.some(
          (step) => step.state !== 'todo' && step.state !== 'waiting'
        ) ||
        steps.some((step) => step.facts.reason === 'choose'))
    );
  }

  render() {
    const rail = this.rail;
    if (!rail) return nothing;
    const title = this.heading || outcomeTitle(rail.outcome);
    const { verified, total } = rail.progress;
    const next = nextStep(rail.steps);
    if (verified === total && total && !this.resume) {
      if (this.dismissed) return nothing;
      const last = rail.steps[rail.steps.length - 1];
      return html`<section aria-label="Your plan">
        <div class="head">
          <h2>Your plan</h2>
          <span class="summary" role="status">${title} is verified.</span>
          ${rail.target?.name ? html`<plan-target .rail=${rail}></plan-target>` : nothing}
          ${last?.href && !this.heading ? html`<a href=${last.href}>Open result</a>` : nothing}
          <button class="link" @click=${this.dismiss}>Dismiss</button>
        </div>
      </section>`;
    }
    const summary = `${title} · ${verified} of ${total} ${
      this.heading ? 'connected' : 'steps complete'
    }${next ? ` · ${stepWords(next).title} next` : ''}`;
    return html`<section aria-label="Your plan">
      <div class="head ${this.closed && this.compact ? 'compact' : ''}">
        <h2>Your plan</h2>
        <span class="summary"
          >${this.closed ? (this.compact ? `${title} · ${verified} of ${total} steps complete${next?.owner?.name ? ' · ' + next.owner.name : ''}` : summary) : this.heading ? `${verified} of ${total} connected` : ''}</span
        >
        ${
          this.closed && this.compact && next
            ? next.state === 'unknown' ||
              (next.state === 'waiting' && !next.href)
              ? html`<span class="next"
                  >${STATE_LABEL[next.state]} · ${stepWords(next).title}</span
                >`
              : html`<a class="next" href=${stepAction(next).href}
                  >${stepWords(next).title}</a
                >`
            : nothing
        }
        <button
          class="link"
          aria-expanded=${this.closed ? 'false' : 'true'}
          @click=${this.toggle}
        >
          ${this.closed ? 'Expand' : 'Collapse'}
        </button>
      </div>
      ${disclose(
        !this.closed,
        () =>
          html`<div class="body">
            ${
              this.heading
                ? nothing
                : html`<div class="outcome">${title}</div>
                    <div class="count">
                      ${verified} of ${total} steps complete
                    </div>`
            }
            ${this.choosable ? html`<plan-target .rail=${rail}></plan-target>` : nothing}
            ${rail.steps.map((step) => this.renderStep(step, next))}
          </div>`
      )}
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'outcome-rail': OutcomeRailView;
  }
}
