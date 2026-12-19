/**
 * The preview a person reads before a runner change applies.
 *
 * Retire, pause, consent, concurrency and the account default pool all open
 * this dialog. It reads the server's impact for the exact change (the flows
 * it reaches and what happens to each, work held or waiting, live sessions,
 * the heartbeat and capacity), and applies with the runner revision it read,
 * so a change made in between is refused and the impact is read again.
 * Blockers (the last eligible runner of a pool) disable the confirm button.
 */
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  RunnerChangedError,
  type DefaultPoolImpact,
  type RunnerFlowEffect,
  type RunnerImpact,
} from '../run-groups-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../styles/reduced-motion';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';

export type ImpactRead = RunnerImpact | DefaultPoolImpact;

export interface ImpactRequest<T extends ImpactRead = ImpactRead> {
  title: string;
  /** The confirm button: "Retire runner", "Change consent". */
  verb: string;
  /** What will happen, above the facts. */
  sentence: string;
  danger?: boolean;
  read: (signal: AbortSignal) => Promise<T>;
  /** Apply with the revision the preview read (runner changes only). */
  apply: (impact: T) => Promise<unknown>;
  /** The receipt after apply. */
  receipt?: (impact: T, result: unknown) => string;
  done?: (result: unknown) => void;
}

const EFFECT_WORDS: Record<RunnerFlowEffect, string> = {
  moves: 'Another runner takes it',
  waits: 'Waits for a runner',
  stranded: 'No other runner',
  allowed: 'Runs',
  asks: 'Asks the owner each time',
  refused: 'Refused',
  unchanged: 'Unchanged',
};

const WARNING_WORDS: Record<string, string> = {
  running_work: 'Running work finishes first.',
  active_sessions: 'Live sessions on this runner keep running until they end.',
  queued_work: 'Some runs are waiting for a runner in this pool.',
  heartbeat_lost:
    'No recent heartbeat: availability is unknown. Check the last contact.',
  heartbeat_never: 'This runner has never reported a heartbeat.',
  reported_below_limit:
    'The runner process reports a lower limit; the lower one applies.',
  grants_unused: 'Flows you always allowed will be refused too.',
  no_runner_in_pool: 'No runner serves this pool yet. These flows will wait.',
  no_runner_accepting: 'No runner in this pool accepts work right now.',
};

const BLOCKER_WORDS: Record<string, string> = {
  last_eligible_runner: 'Move or pause affected flows first.',
};

function isRunnerImpact(impact: ImpactRead): impact is RunnerImpact {
  return 'runner_id' in impact;
}

function deepActive(): HTMLElement | null {
  let active = document.activeElement as HTMLElement | null;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement as HTMLElement;
  return active;
}

function count(value: number, one: string, many = one + 's'): string {
  return `${value.toLocaleString()} ${value === 1 ? one : many}`;
}

@customElement('runner-impact-dialog')
export class RunnerImpactDialog extends LitElement {
  @state() private request?: ImpactRequest;
  @state() private impact?: ImpactRead;
  @state() private readError = '';
  @state() private applyError = '';
  @state() private notice = '';
  @state() private busy = false;
  @state() private receipt = '';
  @state() private isOpen = false;
  private trigger: HTMLElement | null = null;
  private reading?: AbortController;
  private result: unknown;

  /** Read the impact of one change and show it; focus returns to `trigger`. */
  open<T extends ImpactRead>(
    request: ImpactRequest<T>,
    trigger?: HTMLElement | null
  ): void {
    this.trigger = trigger ?? deepActive();
    this.request = request as unknown as ImpactRequest;
    this.receipt = '';
    this.notice = '';
    this.result = undefined;
    this.isOpen = true;
    void this.read();
  }

  close(): void {
    this.isOpen = false;
  }

  /** Read by tests. */
  get current(): ImpactRead | undefined {
    return this.impact;
  }

  private get dialog(): SlDialog | null {
    return this.renderRoot.querySelector('sl-dialog');
  }

  private async read(): Promise<void> {
    const request = this.request;
    if (!request) return;
    this.reading?.abort();
    const reading = new AbortController();
    this.reading = reading;
    this.impact = undefined;
    this.readError = '';
    this.applyError = '';
    try {
      const impact = await request.read(reading.signal);
      if (reading.signal.aborted) return;
      this.impact = impact;
    } catch (error) {
      if (reading.signal.aborted) return;
      this.readError =
        error instanceof Error && error.message
          ? error.message
          : 'Impact could not be read.';
    }
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('.step-title')?.focus();
  }

  private async apply(): Promise<void> {
    const request = this.request;
    const impact = this.impact;
    if (!request || !impact || this.busy || this.blocked) return;
    this.busy = true;
    this.applyError = '';
    try {
      this.result = await request.apply(impact);
      this.receipt = request.receipt?.(impact, this.result) ?? 'Done.';
      await this.updateComplete;
      this.renderRoot.querySelector<HTMLElement>('.step-title')?.focus();
    } catch (error) {
      if (error instanceof RunnerChangedError) {
        // Read again; the person confirms what is true now.
        this.notice = error.message;
        this.busy = false;
        await this.read();
        return;
      }
      this.applyError =
        error instanceof Error && error.message
          ? error.message
          : 'Could not apply this change.';
    } finally {
      this.busy = false;
    }
  }

  private get blocked(): boolean {
    const impact = this.impact;
    return !!impact && isRunnerImpact(impact) && impact.blockers.length > 0;
  }

  private afterHide(event: Event): void {
    if (event.target !== this.dialog) return;
    this.isOpen = false;
    this.reading?.abort();
    const trigger = this.trigger;
    this.trigger = null;
    if (this.receipt) this.request?.done?.(this.result);
    if (trigger?.isConnected) trigger.focus();
    this.dispatchEvent(new CustomEvent('runner-impact-closed'));
  }

  private renderFlows(
    flows: ReadonlyArray<{
      id: string;
      name: string;
      queued: number;
      effect?: RunnerFlowEffect;
      pool?: string;
    }>,
    hidden: number
  ): unknown {
    if (!flows.length && !hidden)
      return html`<p class="meta">No enabled flow depends on this.</p>`;
    return html`<h3>Affected flows</h3>
      <ul class="items" aria-label="Affected flows">
        ${flows.map(
          (flow) =>
            html`<li class="item" data-flow=${flow.id}>
              <span class="grow">
                <a href=${'/console/flows/' + encodeURIComponent(flow.id)}
                  >${flow.name}</a
                >
                ${
                  flow.queued
                    ? html`<span class="meta"
                        >${count(flow.queued, 'run')} waiting</span
                      >`
                    : nothing
                }
              </span>
              ${
                flow.effect === 'stranded' || flow.effect === 'refused'
                  ? html`<sl-badge class="chip" pill variant="warning"
                      >${EFFECT_WORDS[flow.effect]}</sl-badge
                    >`
                  : flow.effect
                    ? html`<sl-badge class="chip" pill variant="neutral"
                        >${EFFECT_WORDS[flow.effect]}</sl-badge
                      >`
                    : nothing
              }
            </li>`
        )}
      </ul>
      ${
        hidden
          ? html`<p class="meta hidden-flows">
              ${count(hidden, 'more flow')} outside your access.
            </p>`
          : nothing
      }`;
  }

  private renderRunnerFacts(impact: RunnerImpact): unknown {
    const facts: unknown[] = [];
    if (impact.heartbeat === 'recent' && impact.last_heartbeat)
      facts.push(
        html`Last contact
          <time
            datetime=${impact.last_heartbeat}
            title=${formatLocalDateTime(impact.last_heartbeat)}
            >${formatRelativeTime(impact.last_heartbeat)}</time
          >`
      );
    else if (impact.heartbeat === 'lost' && impact.last_heartbeat)
      facts.push(
        html`Availability unknown · last contact
          <time
            datetime=${impact.last_heartbeat}
            title=${formatLocalDateTime(impact.last_heartbeat)}
            >${formatRelativeTime(impact.last_heartbeat)}</time
          >`
      );
    else facts.push('Never connected');
    if (impact.running)
      facts.push(count(impact.running, 'run') + ' in progress');
    if (impact.queued) facts.push(count(impact.queued, 'run') + ' waiting');
    if (impact.active_sessions)
      facts.push(count(impact.active_sessions, 'live session'));
    const capacity = impact.capacity;
    if (capacity && impact.change === 'concurrency' && capacity.proposed)
      facts.push(
        `Effective limit ${capacity.proposed_effective ?? capacity.proposed} of ${
          capacity.proposed
        } slots` +
          (capacity.reported != null
            ? ` · runner process reports ${capacity.reported}`
            : '')
      );
    else if (capacity)
      facts.push(
        `${count(capacity.effective, 'slot')} effective` +
          (capacity.reported != null && capacity.reported < capacity.configured
            ? ` · ${capacity.configured} configured`
            : '')
      );
    if (impact.consent?.always_allowed)
      facts.push(
        count(impact.consent.always_allowed, 'flow') + ' always allowed'
      );
    return html`<ul class="facts" aria-label="Runner facts">
      ${facts.map((fact) => html`<li>${fact}</li>`)}
    </ul>`;
  }

  private renderImpact(impact: ImpactRead): unknown {
    const runner = isRunnerImpact(impact);
    const warnings = impact.warnings.filter((code) => WARNING_WORDS[code]);
    const blockers = runner ? impact.blockers : [];
    return html`
      ${runner ? this.renderRunnerFacts(impact) : this.renderPoolFacts(impact)}
      ${
        blockers.length
          ? html`<div class="notice blocker" role="alert">
              ${blockers.map(
                (code) =>
                  html`<p>
                    ${BLOCKER_WORDS[code] ?? code.replace(/_/g, ' ')}
                    ${
                      code === 'last_eligible_runner'
                        ? html`This runner is the last one
                          ${count(
                            (impact as RunnerImpact).only_runner_for,
                            'flow'
                          )}
                          can use.`
                        : nothing
                    }
                  </p>`
              )}
            </div>`
          : nothing
      }
      ${
        warnings.length
          ? html`<ul class="warnings" aria-label="Check first">
              ${warnings.map((code) => html`<li>${WARNING_WORDS[code]}</li>`)}
            </ul>`
          : nothing
      }
      ${this.renderFlows(impact.flows, impact.hidden_flows)}
    `;
  }

  private renderPoolFacts(impact: DefaultPoolImpact): unknown {
    return html`<ul class="facts" aria-label="Pool facts">
      <li>Now: ${impact.current_label}</li>
      <li>
        ${count(impact.runners, 'runner')} in ${impact.proposed_label} ·
        ${impact.accepting_runners.toLocaleString()} accepting work
      </li>
      ${impact.queued ? html`<li>${count(impact.queued, 'run')} waiting</li>` : nothing}
    </ul>`;
  }

  private renderBody(): unknown {
    const request = this.request;
    if (!request) return nothing;
    if (this.receipt)
      return html`<h2 class="step-title" tabindex="-1">Done</h2>
        <p role="status" class="receipt">${this.receipt}</p>
        <div class="footer" slot="footer">
          <button
            type="button"
            class="btn primary"
            @click=${() => this.close()}
          >
            Close
          </button>
        </div>`;
    const impact = this.impact;
    const unchanged =
      !!impact &&
      !isRunnerImpact(impact) &&
      (impact as DefaultPoolImpact).unchanged;
    return html`<h2 class="step-title" tabindex="-1">${request.sentence}</h2>
      ${this.notice ? html`<p class="notice" role="status">${this.notice}</p>` : nothing}
      ${
        this.readError
          ? html`<div class="notice" role="alert">
              ${this.readError}
              <button
                type="button"
                class="btn"
                @click=${() => void this.read()}
              >
                Retry
              </button>
            </div>`
          : impact
            ? this.renderImpact(impact)
            : html`<div
                class="loading"
                aria-busy="true"
                aria-label="Reading impact"
              >
                <span class="stroke wide"></span><span class="stroke"></span
                ><span class="stroke wide"></span>
              </div>`
      }
      ${
        this.applyError
          ? html`<p class="error" role="alert">${this.applyError}</p>`
          : nothing
      }
      <div class="footer">
        <button type="button" class="btn" @click=${() => this.close()}>
          Cancel
        </button>
        <button
          type="button"
          class=${'btn primary' + (request.danger ? ' danger' : '')}
          ?disabled=${!impact || this.busy || this.blocked || unchanged}
          @click=${() => void this.apply()}
        >
          ${this.applyError ? 'Try again' : request.verb}
        </button>
      </div>`;
  }

  render(): unknown {
    return html`<sl-dialog
      label=${this.request?.title ?? ''}
      ?open=${this.isOpen}
      @sl-request-close=${(event: Event) => {
        if (this.busy) event.preventDefault();
      }}
      @sl-after-hide=${this.afterHide}
      @sl-hide=${(event: Event) => {
        if (event.target === this.dialog) this.isOpen = false;
      }}
    >
      ${this.renderBody()}
    </sl-dialog>`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        --hit: 32px;
      }
      sl-dialog::part(panel) {
        background: var(--console-surface-raised, var(--console-surface));
        width: min(36rem, 100vw);
      }
      sl-dialog::part(title) {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      sl-dialog::part(body) {
        font-size: var(--console-text-body);
      }
      h2 {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-body);
        font-weight: 500;
      }
      h2:focus {
        outline: none;
      }
      h3 {
        margin: var(--sl-spacing-medium) 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      p {
        margin: var(--sl-spacing-x-small) 0;
      }
      a {
        color: inherit;
      }
      .meta,
      .facts {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .facts,
      .warnings {
        margin: 0;
        padding: 0;
        list-style: none;
        display: flex;
        flex-direction: column;
        gap: 2px;
      }
      .warnings {
        margin-top: var(--sl-spacing-small);
      }
      .warnings li::before {
        content: '· ';
        color: var(--console-meta-color);
      }
      .notice {
        margin-top: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
      }
      .notice.blocker {
        border-color: var(--sl-color-warning-600);
        display: block;
      }
      .error {
        color: var(--console-body-color);
        font-weight: 500;
      }
      .items {
        list-style: none;
        margin: 0;
        padding: 0;
        max-height: 16rem;
        overflow: auto;
      }
      .item {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        min-height: 2.5rem;
        padding: 0.4rem 0;
        border-top: 1px solid var(--console-hairline);
      }
      .item:first-child {
        border-top: none;
      }
      .item .meta {
        display: block;
      }
      .grow {
        flex: 1;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .loading {
        display: flex;
        flex-direction: column;
        gap: 8px;
        padding: var(--sl-spacing-small) 0;
      }
      .stroke {
        display: block;
        height: 10px;
        width: 40%;
        border-radius: 4px;
        background: var(--console-hairline);
      }
      .stroke.wide {
        width: 75%;
      }
      .footer {
        display: flex;
        justify-content: flex-end;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
        margin-top: var(--sl-spacing-medium);
      }
      .btn {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        min-height: var(--hit);
        min-width: var(--hit);
        box-sizing: border-box;
        padding: 0 var(--sl-spacing-medium);
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
        background: var(--console-button-face);
        color: inherit;
        font: inherit;
        font-size: var(--console-text-meta);
        font-weight: 500;
        cursor: pointer;
      }
      .btn[disabled] {
        opacity: 0.55;
        cursor: default;
      }
      .btn.primary {
        background: var(--console-action);
        border-color: var(--console-action);
        color: var(--sl-color-neutral-0);
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host {
          --hit: 44px;
        }
      }
      @media (max-width: 767px) {
        sl-dialog::part(panel) {
          width: 100vw;
          max-height: 92vh;
          margin-top: auto;
          border-radius: var(--sl-border-radius-large)
            var(--sl-border-radius-large) 0 0;
        }
        .footer .btn {
          flex: 1;
        }
      }
    `,
    reducedMotionStyles,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    'runner-impact-dialog': RunnerImpactDialog;
  }
}
