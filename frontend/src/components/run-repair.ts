import { pressConsoleLink } from '../console-transition';
/**
 * Fix and run again (#3260): a guided repair of one failed run.
 *
 * 1. Cause: the first recorded failure and which branch fixes it.
 * 2. Fix: edit the prompt, the model or the limit that stopped the run inline, or fix the sign-in or rule in its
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
import './what-this-allows';
import { currentConsoleSession } from '../console-session';
import { getAIModels, getFlow } from '../api';
import { consoleHref } from '../console-route-aliases';
import {
  RepairApiError,
  applyRepair,
  readRepair,
  reviewSentence,
  newRequestId,
  previewRepair,
  type RepairChanges,
  type RepairPlan,
  type RepairReceipt,
} from '../repair-api';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import type { AIModel } from '../types';
import {
  LIMIT_FIELDS,
  limitAdvice,
  limitAmount,
  limitAtMax,
  limitPredicate,
  limitSettingHref,
  suggestedLimit,
  type RunLimit,
} from '../utils/run-limit';

export type RepairBranch = 'signin' | 'rule' | 'prompt' | 'limit' | 'external';

const STEPS = ['Cause', 'Fix', 'Review', 'Receipt'] as const;
const STALE = 'This changed since you opened it. Compare again.';

/**
 * Identify a suggested fix from the stored cause. A limit comes
 * first: "token limit" is not a sign-in.
 */
export function suggestedRepair(
  category: string | null | undefined,
  limit: RunLimit | null = null
): RepairBranch | null {
  if (limit?.setting) return limitAtMax(limit) ? 'prompt' : 'limit';
  // Another model has another hosted limit. Nothing on the flow changes the rest.
  if (limit) return limit.key === 'limit_hosted' ? 'prompt' : 'external';
  const value = (category || '').toLowerCase();
  if (/^(limit_|budget_|default_limit)/.test(value)) return 'external';
  if (
    /^(model_config|model_policy|result_schema_invalid|context_truncated_suspected|agent_tool_loop|agent_no_progress|prompt|invalid_prompt)/.test(
      value
    )
  )
    return 'prompt';
  if (
    /(auth|credential|sign_in|signin|permission|forbidden|tracker|repository_access)/.test(
      value
    )
  )
    return 'signin';
  if (/(policy|rule|denied|blocked|approval)/.test(value)) return 'rule';
  return null;
}

export function branchFor(
  category: string | null | undefined,
  limit: RunLimit | null = null
): RepairBranch {
  return suggestedRepair(category, limit) ?? 'prompt';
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
      sl-dialog {
        --header-spacing: var(--sl-spacing-medium);
        --body-spacing: var(--sl-spacing-medium);
        --footer-spacing: var(--sl-spacing-medium);
      }
      sl-dialog::part(header) {
        border-bottom: 1px solid var(--console-hairline);
      }
      sl-dialog::part(footer) {
        border-top: 1px solid var(--console-hairline);
      }
      sl-button.pending {
        opacity: 0.7;
      }
      .stack {
        font-size: var(--console-text-body);
      }
      dd .meta {
        display: block;
      }
      code {
        font-size: var(--console-text-meta);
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
      .stack,
      fieldset {
        min-inline-size: 0;
        overflow-wrap: anywhere;
      }
      a {
        color: var(--console-link-color);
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
      input[type='number'],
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
        a,
        sl-checkbox::part(base) {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
        select,
        input[type='number'],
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
  /** The limit that stopped the run, as the server recorded it. */
  @property({ attribute: false }) limit: RunLimit | null = null;
  @property({ type: Boolean }) open = false;
  @property({ type: Boolean }) canEditFlows = false;
  @property({ type: Boolean }) canViewCost = false;
  /** Reconnect link that returns here with ?step=repair. */
  @property() signinHref = '';
  @property() trackerReturn = '';
  @property() ruleHref = '';
  @property() flowEditHref = '';

  @state() private step = 0;
  @state() private branch: RepairBranch = 'prompt';
  @state() private prompt = '';
  @state() private model = '';
  @state() private allowance = '';
  @state() private savedAllowance: number | null = null;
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
  private generation = 0;
  private unbind?: () => void;
  @state() private stale = false;
  @state() private pending = false;
  @state() private denied = false;
  @property({ type: Boolean }) canEditTrackers = false;
  @property({ type: Boolean }) canEditRules = false;

  connectedCallback(): void {
    super.connectedCallback();
    this.unbind = currentConsoleSession()?.cache.onDispose(() => {
      this.reset();
      this.denied = true;
      this.open = false;
    });
  }
  disconnectedCallback(): void {
    ++this.generation;
    this.admissionBlockers = [];
    this.checkingAdmission = false;
    this.unbind?.();
    super.disconnectedCallback();
  }

  private get receiptKey(): string {
    const scope = currentConsoleSession()?.cache.scope;
    return scope
      ? 'repair:' +
          JSON.stringify([
            scope.account,
            scope.person,
            scope.effectivePerson,
            this.executionId,
          ])
      : '';
  }
  private remember(value: string): void {
    const key = this.receiptKey;
    if (!key) return;
    try {
      if (value) sessionStorage.setItem(key, value);
      else sessionStorage.removeItem(key);
    } catch {
      /* Storage is optional. */
    }
  }
  private async reconcile(): Promise<void> {
    if (this.busy) return;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      const receipt = await readRepair(this.executionId, this.requestId);
      if (generation !== this.generation) return;
      this.accept(receipt);
    } catch (error) {
      if (generation !== this.generation) return;
      if (
        error instanceof RepairApiError &&
        [401, 403].includes(error.status)
      ) {
        this.revoke();
        return;
      }
      if (
        error instanceof RepairApiError &&
        error.status === 404 &&
        !this.receipt
      ) {
        this.pending = false;
        this.confirmed = false;
        if (!this.plan) {
          this.planKey = '';
          if (this.canEditFlows) void this.loadFlow();
        }
      }
      this.error =
        'No receipt yet. Check again before submitting another repair.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private accept(receipt: RepairReceipt): void {
    if (
      receipt.execution_id !== this.executionId ||
      receipt.flow_id !== this.flowId ||
      receipt.request_id !== this.requestId
    ) {
      this.pending = true;
      this.error = 'Could not match this receipt to your repair. Check again.';
      return;
    }
    this.receipt = receipt;
    this.step = 3;
    this.pending = ['applying', 'saved'].includes(receipt.state);
    if (!this.pending) this.remember('');
    this.dispatchEvent(
      new CustomEvent('repair-applied', {
        detail: receipt,
        bubbles: true,
        composed: true,
      })
    );
  }

  private revoke(): void {
    this.reset();
    this.denied = true;
  }
  private opener: Element | null = null;

  protected willUpdate(changed: Map<string, unknown>): void {
    if (
      !['open', 'flowId', 'executionId', 'canEditFlows'].some((key) =>
        changed.has(key)
      )
    )
      return;
    this.reset();
    if (this.open) {
      let opener = document.activeElement;
      while (opener?.shadowRoot?.activeElement)
        opener = opener.shadowRoot.activeElement;
      this.opener = opener;
      this.branch = this.trackerReturn
        ? 'signin'
        : branchFor(this.failureCategory, this.limit);
      if (this.trackerReturn) this.step = 1;
      try {
        this.requestId =
          (this.receiptKey && sessionStorage.getItem(this.receiptKey)) || '';
      } catch {
        /* Storage is optional. */
      }
      if (this.requestId) {
        this.pending = true;
        void this.reconcile();
      } else {
        if (this.canEditFlows) void this.loadFlow();
        if (this.step === 0) void this.checkAdmission();
      }
    }
  }

  @state() private admissionBlockers: string[] = [];
  @state() private checkingAdmission = false;

  /** Check common retry guards before asking for edits or contacting a tracker. */
  private async checkAdmission(): Promise<void> {
    const generation = this.generation;
    this.checkingAdmission = true;
    try {
      const plan = await previewRepair(this.executionId, {}, 'external');
      if (generation !== this.generation) return;
      if (
        plan.execution_id !== this.executionId ||
        plan.flow_id !== this.flowId
      ) {
        this.revoke();
        return;
      }
      this.admissionBlockers = plan.blockers;
    } catch (error) {
      if (generation !== this.generation) return;
      if (
        error instanceof RepairApiError &&
        [401, 403, 404].includes(error.status)
      ) {
        this.revoke();
      }
      // Preview and apply both enforce admission if this early read fails.
    } finally {
      if (generation === this.generation) this.checkingAdmission = false;
    }
  }

  protected updated(changed: Map<string, unknown>): void {
    if (changed.has('step') && this.open) {
      const dialog = this.shadowRoot?.querySelector('sl-dialog');
      const body =
        dialog?.shadowRoot?.querySelector<HTMLElement>('[part=body]');
      if (body) body.scrollTop = 0;
      this.shadowRoot
        ?.querySelector<HTMLElement>('.title')
        ?.focus({ preventScroll: true });
    }
  }

  private reset(): void {
    ++this.generation;
    this.admissionBlockers = [];
    this.checkingAdmission = false;
    this.busy =
      this.pending =
      this.stale =
      this.denied =
      this.flowReady =
        false;
    this.models = [];
    this.previewed = {};
    this.savedAllowance = null;
    this.allowance =
      this.prompt =
      this.model =
      this.savedModel =
      this.savedPrompt =
      this.loadedFor =
      this.loadError =
        '';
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
    const generation = this.generation;
    try {
      const [flow, models] = await Promise.all([
        getFlow(this.flowId),
        this.canEditFlows ? getAIModels().catch(() => []) : Promise.resolve([]),
      ]);
      if (generation !== this.generation) return;
      if (flow.id !== this.flowId) {
        this.revoke();
        return;
      }
      this.savedPrompt = this.prompt = flow.prompt_template || '';
      this.savedModel = this.model = flow.ai_model_id || '';
      if (this.limit?.setting) {
        const saved = flow[this.limit.setting];
        this.savedAllowance = typeof saved === 'number' ? saved : null;
        this.allowance = String(
          suggestedLimit(this.limit, this.savedAllowance) ?? ''
        );
      }
      this.models = models as AIModel[];
      this.loadedFor = this.flowId;
      this.flowReady = true;
    } catch {
      if (generation !== this.generation) return;
      this.loadError = 'Could not read the flow. Retry to edit it.';
    }
  }

  /** Why the typed limit cannot be used, or an empty string. */
  private get limitError(): string {
    const limit = this.limit;
    if (this.branch !== 'limit' || !limit?.setting || !this.canEditFlows)
      return '';
    const { min, max, step } = LIMIT_FIELDS[limit.setting];
    const value = Number(this.allowance);
    if (!this.allowance.trim() || !Number.isFinite(value))
      return 'Enter the new limit.';
    if (value < min || value > max || (step === 1 && !Number.isInteger(value)))
      return `Enter ${step === 1 ? 'a whole number' : 'an amount'} from ${min.toLocaleString('en-US')} to ${max.toLocaleString('en-US')}.`;
    if (limit.allowed !== null && value <= limit.allowed)
      return `Enter more than ${limitAmount(limit.setting, limit.allowed)}. The run stopped there.`;
    return '';
  }

  /** Only the fields that differ from the saved flow, on the chosen branch. */
  private get changes(): RepairChanges {
    if (this.branch === 'limit' && this.limit?.setting && this.canEditFlows) {
      const value = Number(this.allowance);
      return value === this.savedAllowance
        ? {}
        : { [this.limit.setting]: value };
    }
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
    if (this.busy || this.pending || this.denied || this.limitError) return;
    const generation = this.generation;
    this.confirmed = false;
    this.busy = true;
    this.error = '';
    const changes = this.changes;
    try {
      const plan = await previewRepair(this.executionId, changes, this.branch);
      if (generation !== this.generation) return;
      if (
        plan.execution_id !== this.executionId ||
        plan.flow_id !== this.flowId ||
        (Object.keys(changes).length && !plan.can_save)
      ) {
        this.revoke();
        return;
      }
      this.stale = false;
      this.previewed = changes;
      const key = plan.plan_digest;
      // A new plan gets a new request id; the same plan keeps its id.
      if (key !== this.planKey) {
        if (!this.requestId || this.planKey) this.requestId = newRequestId();
        this.planKey = key;
        this.confirmed = false;
      }
      this.plan = plan;
      this.step = 2;
    } catch (error) {
      if (generation !== this.generation) return;
      if (
        error instanceof RepairApiError &&
        [401, 403, 404].includes(error.status)
      ) {
        this.revoke();
        return;
      }
      this.error =
        error instanceof RepairApiError
          ? error.message
          : 'Check failed. Reconnect or correct the change.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async apply(): Promise<void> {
    const plan = this.plan;
    if (
      !plan?.can_retry ||
      this.stale ||
      this.busy ||
      this.pending ||
      !this.confirmed ||
      this.denied
    )
      return;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    this.remember(this.requestId);
    try {
      const receipt = await applyRepair(
        this.executionId,
        plan,
        this.previewed,
        this.requestId,
        undefined,
        this.branch
      );
      if (generation !== this.generation) return;
      this.accept(receipt);
    } catch (error) {
      if (generation !== this.generation) return;
      if (error instanceof RepairApiError && error.status !== 0)
        this.remember('');
      if (
        error instanceof RepairApiError &&
        [401, 403, 404].includes(error.status)
      ) {
        this.revoke();
        return;
      }
      if (
        error instanceof RepairApiError &&
        error.status === 0 &&
        error.detail !== 'absent'
      )
        this.pending = true;
      if (
        error instanceof RepairApiError &&
        [409, 412].includes(error.status)
      ) {
        this.stale = true;
        this.error = error.message === 'Request failed' ? STALE : error.message;
        this.confirmed = false;
      } else {
        this.error =
          error instanceof Error ? error.message : 'Run did not start.';
      }
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  /** Discard the draft and preview a retry with the current settings. */
  private async retryOnly(): Promise<void> {
    this.planKey = this.requestId = '';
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
      ${this.admissionBlockers.map((reason) => html`<p role="alert">${reason}</p>`)}
      ${this.renderLimitNote()}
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
        ${this.limit?.setting && !limitAtMax(this.limit) ? option('limit', 'A higher limit', `Raise "${LIMIT_FIELDS[this.limit.setting].label}" on this flow and run again.`) : nothing}
        ${option('signin', 'Tracker sign-in', 'Replace or renew the sign-in the run used.')}
        ${option('rule', 'A rule', 'Change the rule that refused or held a call.')}
        ${option('prompt', 'Prompt or model', 'Edit the flow and run again with the change.')}
        ${option('external', 'Already fixed elsewhere', 'Run again with the current settings.')}
      </fieldset>
    </div>`;
  }

  /** Where the limit is set, when the error line alone does not say it. */
  private renderLimitNote() {
    if (!this.limit) return nothing;
    const place = limitSettingHref(this.limit, this.flowId);
    const advice = limitAdvice(this.limit);
    if (!place && !advice) return nothing;
    return html`<p>
      ${advice}
      ${place ? html`<a href=${consoleHref(place.href)}>${place.label}</a>` : nothing}
    </p>`;
  }

  private renderLimitField() {
    const setting = this.limit!.setting!;
    const field = LIMIT_FIELDS[setting];
    const { allowed } = this.limit!;
    const raised =
      allowed !== null &&
      this.savedAllowance !== null &&
      this.savedAllowance > allowed;
    return html`<div class="stack">
      <p>The run ${limitPredicate(this.limit!)}.</p>
      <label class="field"
        >${field.label}
        <input
          type="number"
          name=${setting}
          min=${field.min}
          max=${field.max}
          step=${field.step}
          ?disabled=${this.busy}
          .value=${this.allowance}
          @input=${(event: Event) =>
            (this.allowance = (event.target as HTMLInputElement).value)}
        />
      </label>
      ${this.limitError ? html`<p role="alert">${this.limitError}</p>` : nothing}
      <p class="meta">
        ${
          raised
            ? `The flow already allows ${limitAmount(setting, this.savedAllowance!)} now. `
            : ''
        }Future
        runs of this flow use this limit.
        <a href=${consoleHref(limitSettingHref(this.limit!, this.flowId)!.href)}
          >Open this setting</a
        >
      </p>
    </div>`;
  }

  private renderFix() {
    if (this.branch === 'signin' || this.branch === 'rule') {
      const signin = this.branch === 'signin';
      const editable = signin
        ? this.canEditTrackers && this.signinHref.includes('dialog=connect')
        : this.canEditRules;
      return html`<div class="stack">
        ${signin && this.trackerReturn ? html`<p role="status">${this.trackerReturn}</p>` : nothing}
        <p>
          ${
            signin
              ? 'Recheck the tracker sign-in against the original pull request and its current revision.'
              : 'Simulate the current rules for reading the diff and posting a review. Recheck after any rule change.'
          }
        </p>
        <p>
          <a href=${signin ? this.signinHref : this.ruleHref}
            >${editable ? (signin ? 'Reconnect a tracker' : 'Edit rules') : signin ? 'Open Trackers' : 'Open Rules'}</a
          >
        </p>
        ${!editable ? html`<p>Ask the owner to make any needed change, then recheck here.</p>` : nothing}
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
        <p>Editing the flow needs flow edit access.</p>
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
    if (this.branch === 'limit') return this.renderLimitField();
    return html`<div class="stack">
      <label class="field"
        >Prompt
        <textarea
          ?disabled=${this.busy}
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
                ?disabled=${this.busy}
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
    const sentence = reviewSentence(
      plan.preview,
      { flow: plan.flow_name, run: 'this run' },
      plan.samples
    );
    const original = plan.trigger.event_type?.replace(/_/g, ' ');
    const provider =
      (
        {
          github: 'GitHub',
          gitlab: 'GitLab',
          bitbucket: 'Bitbucket',
          bitbucket_dc: 'Bitbucket',
          azure_devops: 'Azure DevOps',
        } as Record<string, string>
      )[plan.trigger.source || ''] ?? plan.trigger.source;
    const cost =
      plan.estimated_cost != null
        ? `est. $${plan.estimated_cost.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 6 })}`
        : 'Estimate unavailable';
    return html`<div class="stack">
      ${sentence ? html`<p>${sentence}</p>` : nothing}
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
          : html`<p>
              ${plan.samples?.length && !plan.blockers.length ? 'Tracker read check passed. ' : ''}No
              change is saved.
            </p>`
      }
      <dl aria-label=${sentence || 'Repair details'}>
        <dt>Flow</dt>
        <dd>${plan.flow_name} · revision ${plan.revision}</dd>
        <dt>Original event</dt>
        <dd>
          ${
            [
              original && original[0]!.toUpperCase() + original.slice(1),
              provider,
            ]
              .filter(Boolean)
              .join(' · ') || 'Recorded trigger'
          }
        </dd>
        ${
          plan.target
            ? html`<dt>Destination</dt>
                <dd>
                  ${plan.target.repository} #${plan.target.number}
                  ${plan.target.branch ? '→ ' + plan.target.branch : ''}
                </dd>
                <dt>Reviewed head</dt>
                <dd><code>${plan.target.head}</code></dd>`
            : nothing
        }
        ${
          this.canViewCost
            ? html`<dt>Cost</dt>
                <dd>
                  ${cost}
                  <span class="meta"
                    >${plan.cost_basis.replace(/^Estimate unavailable: (.)/, (_, letter: string) => letter.toUpperCase())}</span
                  >
                </dd>`
            : nothing
        }
      </dl>
      ${plan.samples?.length ? html`<what-this-allows review .samples=${plan.samples} .allowCustom=${false} subjectName="PR reviewer"></what-this-allows>` : nothing}
      ${plan.effects.map((effect) => html`<p class="meta">${effect}</p>`)}
      ${
        plan.blockers.length
          ? html`<div role="alert">
              ${plan.blockers.map((blocker) => html`<p>${blocker}</p>`)}
              ${
                plan.changes.length
                  ? html`<sl-button
                      @pointerdown=${pressConsoleLink}
                      ?disabled=${this.busy}
                      @click=${() => void this.retryOnly()}
                      >Run without this change</sl-button
                    >`
                  : nothing
              }
            </div>`
          : this.stale
            ? nothing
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
    if (receipt.state === 'saved')
      return html`<p>
        Change saved as revision ${receipt.revision_after}. Waiting for the new
        attempt.
      </p>`;
    if (receipt.state === 'applying')
      return html`<p>
        This repair is still being applied. Check again shortly.
      </p>`;
    return html`<p role="alert">
      ${receipt.error || 'The change was not saved.'}
    </p>`;
  }

  private renderFoot() {
    if (this.pending)
      return html`<div slot="footer" class="foot">
        <sl-button
          @pointerdown=${pressConsoleLink}
          variant="primary"
          ?disabled=${this.busy}
          @click=${() => void this.reconcile()}
          >Check receipt</sl-button
        >
      </div>`;
    if (this.denied)
      return html`<sl-button
        @pointerdown=${pressConsoleLink}
        slot="footer"
        @click=${() => this.close()}
        >Close</sl-button
      >`;
    const back =
      this.step > 0 && this.step < 3
        ? html`<sl-button
            @pointerdown=${pressConsoleLink}
            ?disabled=${this.busy}
            @click=${() => {
              this.error = '';
              this.confirmed = false;
              this.step -= 1;
            }}
            >Back</sl-button
          >`
        : nothing;
    let primary;
    if (this.step === 0)
      primary = html`<sl-button
        @pointerdown=${pressConsoleLink}
        variant="primary"
        ?loading=${this.checkingAdmission}
        ?disabled=${this.checkingAdmission || this.admissionBlockers.length > 0}
        @click=${() => (this.step = 1)}
        >Continue</sl-button
      >`;
    else if (this.step === 1)
      primary = html`<sl-button
        @pointerdown=${pressConsoleLink}
        variant="primary"
        ?loading=${this.busy}
        ?disabled=${
          this.busy ||
          !!this.limitError ||
          (['prompt', 'limit'].includes(this.branch) &&
            this.canEditFlows &&
            !this.flowReady)
        }
        @click=${() => void this.check()}
        >${['prompt', 'limit'].includes(this.branch) && this.canEditFlows ? 'Check change' : 'Recheck'}</sl-button
      >`;
    else if (this.step === 2) {
      const stale = this.stale;
      const saves = !!this.plan?.changes.length;
      primary = stale
        ? html`<sl-button
            @pointerdown=${pressConsoleLink}
            variant="primary"
            ?loading=${this.busy}
            @click=${() => void this.check()}
            >Compare again</sl-button
          >`
        : html`<sl-button
            @pointerdown=${pressConsoleLink}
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
              @pointerdown=${pressConsoleLink}
              variant="primary"
              href=${consoleHref(`/console/runs/${receipt.child_execution_id}`)}
              >Open new case</sl-button
            >`
          : receipt?.state === 'retry_failed'
            ? html`<sl-button
                @pointerdown=${pressConsoleLink}
                variant="primary"
                ?loading=${this.busy}
                @click=${() => void this.retryOnly()}
                >Retry this run only</sl-button
              >`
            : html`<sl-button
                @pointerdown=${pressConsoleLink}
                variant="primary"
                @click=${() => this.close()}
                >Close</sl-button
              >`;
    }
    return html`<div slot="footer" class="foot">${back}${primary}</div>`;
  }

  render() {
    const body = this.denied
      ? html`<p role="alert">This run or change is outside your access.</p>`
      : this.pending && !this.receipt
        ? html`<p>Checking the original repair receipt.</p>`
        : [
            () => this.renderCause(),
            () => this.renderFix(),
            () => this.renderReview(),
            () => this.renderReceipt(),
          ][this.step]!();
    return html`<sl-dialog
      data-console-form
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
        ><span class="title" tabindex="-1">Fix and run again</span></span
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
