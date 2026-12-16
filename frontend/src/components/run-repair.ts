/**
 * Fix and run again (#3260): a guided repair of one failed run.
 *
 * 1. Cause: the first recorded failure and which branch fixes it.
 * 2. Fix: edit the prompt or model inline, or fix the sign-in or rule in its
 *    owning dialog (with a return marker) and recheck here.
 * 3. Review: the server preview of the exact change, revision, original
 *    trigger, estimate and what may repeat. Nothing is written before this.
 * 4. Receipt: the saved revision and the new attempt, or why it did not start.
 *
 * One request id is kept per confirmed plan, so a lost response is reconciled
 * and a double click never starts two runs. The failed run is never changed.
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import { getAIModels, getFlow } from '../api';
import { consoleHref } from '../console-route-aliases';
import {
  RepairApiError,
  applyRepair,
  newRequestId,
  previewRepair,
  type RepairChanges,
  type RepairPlan,
  type RepairReceipt,
} from '../repair-api';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import type { AIModel } from '../types';

export type RepairBranch = 'signin' | 'rule' | 'prompt' | 'external';

const STEPS = ['Cause', 'Fix', 'Review', 'Receipt'] as const;
const STALE = 'This changed since you opened it. Compare again.';

/** Pick the branch the failure category points to; prompt when unknown. */
export function branchFor(category: string | null | undefined): RepairBranch {
  const value = (category || '').toLowerCase();
  if (/(auth|credential|token|sign|permission|forbidden|tracker)/.test(value))
    return 'signin';
  if (/(policy|rule|denied|blocked|approval)/.test(value)) return 'rule';
  return 'prompt';
}

@customElement('run-repair')
export class RunRepair extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    css`
      sl-dialog::part(panel) {
        width: min(40rem, 100vw);
      }
      .step {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-weight: 400;
        text-transform: uppercase;
        letter-spacing: 0.06em;
      }
      .title {
        font-size: var(--console-text-section);
        font-weight: 600;
      }
      .stack {
        display: grid;
        gap: var(--sl-spacing-medium);
        min-width: 0;
      }
      p {
        margin: 0;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      fieldset {
        border: 0;
        margin: 0;
        padding: 0;
        display: grid;
        gap: var(--sl-spacing-x-small);
      }
      legend {
        font-weight: 600;
        margin-bottom: var(--sl-spacing-x-small);
      }
      label.choice {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: baseline;
        min-height: 2.75rem;
      }
      label.field {
        display: grid;
        gap: var(--sl-spacing-2x-small);
        font-weight: 600;
      }
      textarea,
      select {
        font: inherit;
        font-weight: 400;
        color: var(--sl-input-color);
        background: var(--sl-input-background-color);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-input-border-radius-medium);
        padding: var(--sl-spacing-x-small);
        width: 100%;
        min-width: 0;
        box-sizing: border-box;
      }
      textarea {
        min-height: 8rem;
        resize: vertical;
      }
      dl {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr);
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
        margin: 0;
      }
      dt {
        color: var(--console-meta-color);
      }
      dd {
        margin: 0;
        overflow-wrap: anywhere;
      }
      .diff {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
        gap: var(--sl-spacing-small);
      }
      .diff pre {
        margin: 0;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        max-height: 10rem;
        overflow: auto;
        font-size: var(--console-text-meta);
        padding: var(--sl-spacing-x-small);
        border: 1px solid
          var(--console-border-color, var(--sl-color-neutral-200));
        border-radius: var(--sl-input-border-radius-medium);
      }
      [role='alert'] {
        color: var(--sl-color-danger-600);
      }
      .foot {
        display: flex;
        justify-content: flex-end;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .diff {
          grid-template-columns: minmax(0, 1fr);
        }
        sl-button::part(base) {
          min-height: 44px;
        }
      }
    `,
  ];

  @property() executionId = '';
  @property() flowId = '';
  @property() errorLine = '';
  @property() failureCategory = '';
  @property({ type: Boolean }) open = false;
  @property({ type: Boolean }) canEditFlows = false;
  /** Reconnect link that returns here with ?step=repair. */
  @property() signinHref = '';
  @property() ruleHref = '';
  @property() flowEditHref = '';

  @state() private step = 0;
  @state() private branch: RepairBranch = 'prompt';
  @state() private prompt = '';
  @state() private model = '';
  @state() private savedPrompt = '';
  @state() private savedModel = '';
  @state() private models: AIModel[] = [];
  @state() private plan: RepairPlan | null = null;
  @state() private receipt: RepairReceipt | null = null;
  @state() private confirmed = false;
  @state() private busy = false;
  @state() private error = '';
  @state() private loadError = '';
  @state() private flowReady = false;
  private requestId = '';
  private planKey = '';
  /** Exactly what the current plan previewed; apply sends these. */
  private previewed: RepairChanges = {};
  private loadedFor = '';
  private opener: Element | null = null;

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('open') && this.open) {
      this.opener = document.activeElement;
      this.branch = branchFor(this.failureCategory);
      if (this.step === 3 && this.receipt) this.reset();
      void this.loadFlow();
    }
  }

  private reset(): void {
    this.step = 0;
    this.plan = null;
    this.receipt = null;
    this.confirmed = false;
    this.error = '';
    this.requestId = '';
    this.planKey = '';
  }

  private async loadFlow(): Promise<void> {
    if (!this.flowId || this.loadedFor === this.flowId) return;
    this.loadError = '';
    try {
      const [flow, models] = await Promise.all([
        getFlow(this.flowId),
        this.canEditFlows ? getAIModels().catch(() => []) : Promise.resolve([]),
      ]);
      this.savedPrompt = this.prompt = flow.prompt_template || '';
      this.savedModel = this.model = flow.ai_model_id || '';
      this.models = models as AIModel[];
      this.loadedFor = this.flowId;
      this.flowReady = true;
    } catch {
      this.loadError = 'Could not read the flow. Retry to edit the prompt.';
    }
  }

  /** Only the fields that differ from the saved flow, and only on the prompt branch. */
  private get changes(): RepairChanges {
    if (this.branch !== 'prompt' || !this.canEditFlows) return {};
    const changes: RepairChanges = {};
    if (this.prompt !== this.savedPrompt) changes.prompt_template = this.prompt;
    if (this.model && this.model !== this.savedModel)
      changes.ai_model_id = this.model;
    return changes;
  }

  private close(): void {
    this.dispatchEvent(
      new CustomEvent('repair-close', { bubbles: true, composed: true })
    );
    const opener = this.opener as HTMLElement | null;
    if (opener && typeof opener.focus === 'function') opener.focus();
  }

  private async check(): Promise<void> {
    this.busy = true;
    this.error = '';
    const changes = this.changes;
    try {
      const plan = await previewRepair(this.executionId, changes);
      this.previewed = changes;
      const key = plan.plan_digest;
      // A new plan gets a new request id; the same plan keeps its id.
      if (key !== this.planKey) {
        this.planKey = key;
        this.requestId = newRequestId();
        this.confirmed = false;
      }
      this.plan = plan;
      this.step = 2;
    } catch (error) {
      this.error =
        error instanceof RepairApiError
          ? error.message
          : 'Check failed. Reconnect or correct the change.';
    } finally {
      this.busy = false;
    }
  }

  private async apply(): Promise<void> {
    const plan = this.plan;
    if (!plan || this.busy || !this.confirmed) return;
    this.busy = true;
    this.error = '';
    try {
      this.receipt = await applyRepair(
        this.executionId,
        plan,
        this.previewed,
        this.requestId
      );
      this.step = 3;
      this.dispatchEvent(
        new CustomEvent('repair-applied', {
          detail: this.receipt,
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      if (
        error instanceof RepairApiError &&
        [409, 412].includes(error.status)
      ) {
        this.error = error.message === 'Request failed' ? STALE : error.message;
        this.confirmed = false;
      } else {
        this.error =
          error instanceof Error ? error.message : 'Run did not start.';
      }
    } finally {
      this.busy = false;
    }
  }

  /** After "Change saved. Run did not start.": retry the run alone. */
  private async retryOnly(): Promise<void> {
    this.branch = 'external';
    this.step = 1;
    this.receipt = null;
    await this.check();
  }

  private renderCause() {
    const cause =
      this.errorLine ||
      this.plan?.cause.message ||
      'Cause unknown. Inspect the call.';
    const option = (value: RepairBranch, label: string, help: string) =>
      html`<label class="choice"
        ><input
          type="radio"
          name="branch"
          .checked=${this.branch === value}
          @change=${() => (this.branch = value)}
        /><span>${label}<br /><span class="meta">${help}</span></span></label
      >`;
    return html`<div class="stack">
      <p><b>${cause}</b></p>
      <p class="meta">
        The failed run stays as it is. A new attempt is linked to it.
        <a
          href="#"
          @click=${(event: Event) => {
            event.preventDefault();
            this.dispatchEvent(
              new CustomEvent('repair-inspect', {
                bubbles: true,
                composed: true,
              })
            );
          }}
          >Inspect the call</a
        >
      </p>
      <fieldset>
        <legend>What fixes it</legend>
        ${option('signin', 'Tracker sign-in', 'Replace or renew the sign-in the run used.')}
        ${option('rule', 'A rule', 'Change the rule that refused or held a call.')}
        ${option('prompt', 'Prompt or model', 'Edit the flow and run again with the change.')}
        ${option('external', 'Already fixed elsewhere', 'Run again with the current settings.')}
      </fieldset>
    </div>`;
  }

  private renderFix() {
    if (this.branch === 'signin' || this.branch === 'rule') {
      const signin = this.branch === 'signin';
      return html`<div class="stack">
        <p>
          ${
            signin
              ? 'Reconnect the tracker in its own dialog. You come back here with this run selected.'
              : 'Edit the rule in Rules and review its impact there. Then recheck here.'
          }
        </p>
        <p>
          <a href=${signin ? this.signinHref : this.ruleHref}
            >${signin ? 'Reconnect a tracker' : 'Edit rules'}</a
          >
        </p>
        <p class="meta">
          Access is never changed by this repair. Recheck runs every check again
          with your current rights.
        </p>
      </div>`;
    }
    if (this.branch === 'external')
      return html`<p>
        Run again uses the flow as it is now and the original event.
      </p>`;
    if (!this.canEditFlows)
      return html`<div class="stack">
        <p>Editing the prompt needs flow edit access.</p>
        <p>
          <a href=${this.flowEditHref}>Open the flow</a> to ask its owner, then
          recheck here.
        </p>
      </div>`;
    if (this.loadError)
      return html`<p role="alert">
        ${this.loadError}
        <sl-button
          size="small"
          @click=${() => {
            this.loadedFor = '';
            void this.loadFlow();
          }}
          >Retry</sl-button
        >
      </p>`;
    if (!this.flowReady)
      return html`<div class="stack" aria-busy="true">
        <span class="meta">Prompt</span><span class="meta">Model</span>
      </div>`;
    return html`<div class="stack">
      <label class="field"
        >Prompt
        <textarea
          .value=${this.prompt}
          @input=${(event: Event) =>
            (this.prompt = (event.target as HTMLTextAreaElement).value)}
        ></textarea>
      </label>
      ${
        this.models.length
          ? html`<label class="field"
              >Model
              <select
                @change=${(event: Event) =>
                  (this.model = (event.target as HTMLSelectElement).value)}
              >
                ${this.models.map(
                  (m) =>
                    html`<option value=${m.id} .selected=${m.id === this.model}>
                      ${m.name} · ${m.provider_name}
                    </option>`
                )}
              </select>
            </label>`
          : nothing
      }
      <p class="meta">
        Future runs use this prompt and model. Existing runs keep their original
        inputs.
      </p>
    </div>`;
  }

  private renderReview() {
    const plan = this.plan!;
    const cost =
      plan.estimated_cost != null
        ? `est. $${plan.estimated_cost.toFixed(2)}`
        : 'Estimate unavailable';
    return html`<div class="stack">
      ${
        plan.changes.length
          ? plan.changes.map(
              (change) =>
                html`<div>
                  <b>${change.label}</b>
                  <div class="diff">
                    <div>
                      <span class="meta">Now</span>
                      <pre>${change.before ?? 'Not set'}</pre>
                    </div>
                    <div>
                      <span class="meta">After</span>
                      <pre>${change.after}</pre>
                    </div>
                  </div>
                </div>`
            )
          : html`<p>No change is saved. The flow runs as it is now.</p>`
      }
      <dl>
        <dt>Flow</dt>
        <dd>${plan.flow_name} · revision ${plan.revision}</dd>
        <dt>Original event</dt>
        <dd>
          ${
            [plan.trigger.event_type, plan.trigger.source]
              .filter(Boolean)
              .join(' · ') || 'Recorded trigger'
          }
        </dd>
        <dt>Cost</dt>
        <dd>
          ${cost}
          <span class="meta"
            >${plan.cost_basis.replace(/^Estimate unavailable: /, '')}</span
          >
        </dd>
      </dl>
      ${plan.effects.map((effect) => html`<p class="meta">${effect}</p>`)}
      ${
        plan.blockers.length
          ? html`<div role="alert">
              ${plan.blockers.map((blocker) => html`<p>${blocker}</p>`)}
            </div>`
          : html`<sl-checkbox
              .checked=${this.confirmed}
              @sl-change=${(event: Event) =>
                (this.confirmed = (event.target as HTMLInputElement).checked)}
              >I understand a new attempt may post again.</sl-checkbox
            >`
      }
    </div>`;
  }

  private renderReceipt() {
    const receipt = this.receipt!;
    const child = receipt.child_execution_id;
    if (receipt.state === 'started' && child)
      return html`<div class="stack">
        <p>
          <b
            >${
              receipt.revision_after != null
                ? `Change saved as revision ${receipt.revision_after}. The new attempt started.`
                : 'The new attempt started.'
            }</b
          >
        </p>
        <p class="meta">
          The failed attempt remains linked to this run. Follow the new case for
          its first event.
        </p>
      </div>`;
    if (receipt.state === 'retry_failed')
      return html`<div class="stack">
        <p role="alert">
          ${
            receipt.revision_after != null
              ? 'Change saved. Run did not start. Retry this run only.'
              : 'Run did not start.'
          }
        </p>
        ${receipt.error ? html`<p class="meta">${receipt.error}</p>` : nothing}
      </div>`;
    if (receipt.state === 'applying')
      return html`<p>
        This repair is still being applied. Check again shortly.
      </p>`;
    return html`<p role="alert">
      ${receipt.error || 'The change was not saved.'}
    </p>`;
  }

  private renderFoot() {
    const back =
      this.step > 0 && this.step < 3
        ? html`<sl-button
            ?disabled=${this.busy}
            @click=${() => {
              this.error = '';
              this.step -= 1;
            }}
            >Back</sl-button
          >`
        : nothing;
    let primary;
    if (this.step === 0)
      primary = html`<sl-button
        variant="primary"
        @click=${() => (this.step = 1)}
        >Continue</sl-button
      >`;
    else if (this.step === 1)
      primary = html`<sl-button
        variant="primary"
        ?loading=${this.busy}
        ?disabled=${
          this.busy ||
          (this.branch === 'prompt' && this.canEditFlows && !this.flowReady)
        }
        @click=${() => void this.check()}
        >${this.branch === 'prompt' && this.canEditFlows ? 'Check change' : 'Recheck'}</sl-button
      >`;
    else if (this.step === 2) {
      const stale = this.error === STALE;
      const saves = !!this.plan?.changes.length;
      primary = stale
        ? html`<sl-button
            variant="primary"
            ?loading=${this.busy}
            @click=${() => void this.check()}
            >Compare again</sl-button
          >`
        : html`<sl-button
            variant="primary"
            ?loading=${this.busy}
            ?disabled=${this.busy || !this.confirmed || !this.plan?.can_retry}
            @click=${() => void this.apply()}
            >${saves ? 'Save change and run again' : 'Run again'}</sl-button
          >`;
    } else {
      const receipt = this.receipt;
      primary =
        receipt?.state === 'started' && receipt.child_execution_id
          ? html`<sl-button
              variant="primary"
              href=${consoleHref(`/console/runs/${receipt.child_execution_id}`)}
              >Open new case</sl-button
            >`
          : receipt?.state === 'retry_failed'
            ? html`<sl-button
                variant="primary"
                ?loading=${this.busy}
                @click=${() => void this.retryOnly()}
                >Retry this run only</sl-button
              >`
            : html`<sl-button variant="primary" @click=${() => this.close()}
                >Close</sl-button
              >`;
    }
    return html`<div slot="footer" class="foot">${back}${primary}</div>`;
  }

  render() {
    const body = [
      () => this.renderCause(),
      () => this.renderFix(),
      () => this.renderReview(),
      () => this.renderReceipt(),
    ][this.step]!();
    return html`<sl-dialog
      ?open=${this.open}
      @sl-request-close=${(event: CustomEvent) => {
        if (this.busy) event.preventDefault();
      }}
      @sl-after-hide=${(event: Event) => {
        if (event.target === event.currentTarget) this.close();
      }}
    >
      <span slot="label"
        ><span class="step"
          >Step ${this.step + 1} of 4 · ${STEPS[this.step]}</span
        ><span class="title">Fix and run again</span></span
      >
      <div class="stack">
        ${body}
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      </div>
      ${this.renderFoot()}
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'run-repair': RunRepair;
  }
}
