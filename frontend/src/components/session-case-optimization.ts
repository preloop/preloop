/** Optimize mode for the session case. Playback never enters this controller. */
import { consoleDialogMotion } from '../console-transition';
import { css, html, nothing, type LitElement } from 'lit';
import { live } from 'lit/directives/live.js';
import {
  getRuntimeSessionOptimizationJob,
  sessionAnalysis,
  type AnalysisScope,
  type AnalysisSelection,
  type AnalysisSuggestion,
  type AnalysisPreview,
  type AnalysisReceipt,
  type AnalysisReview,
} from '../api';
import { currentConsoleSession } from '../console-session';
import { readStatus } from '../console-read-cache';
import { hasPermission, humanizePermission } from '../permissions';
import type { RuntimeSessionOptimizationAppliedAction } from '../types';
import { formatRelativeTime } from '../utils/date';
import { OPTIMIZATION_ACTION_PERMISSIONS } from './session-optimization-panel';
import './what-this-allows';
import './tool-output-filter-dialog';
import './console-windowed-list';

const SOURCES = {
  user: 'User',
  agent: 'Agent',
  system: 'System',
  developer: 'Developer',
  tool: 'Tool call',
};
const RESOURCE = 'session.analysis';
const HISTORY = 'session.analysis.history';
const money = (value?: number | null): string =>
  value == null || !Number.isFinite(value)
    ? 'Unavailable'
    : '$' + value.toFixed(value > 0 && value < 0.01 ? 4 : 2);
const number = (value = 0): string => value.toLocaleString();
const words = (value: unknown): string =>
  value === true ? 'On' : value === false ? 'Off' : String(value);
const strings = (value: unknown): string[] =>
  Array.isArray(value)
    ? value.filter((v) => typeof v === 'string' && v.trim())
    : [];
/**
 * What failed, then why: a server's own reason when it gave one, never a
 * browser's fetch text. `what` is a full sentence such as
 * "Couldn’t read the turns to analyze."
 */
const errorText = (error: unknown, what: string): string => {
  const status = readStatus(error);
  if (!status)
    return `${what} Couldn’t reach Preloop. Check your connection, then retry.`;
  if (status >= 500)
    return `${what} Preloop is unavailable right now. Nothing was sent to a model.`;
  return error instanceof Error && error.message
    ? `${what} ${error.message}`
    : `${what} Try again.`;
};

/** Which part of the scope keeps Generate off, and the words for it. */
interface Problem {
  field: 'sources' | 'first' | 'through' | 'range' | 'model';
  text: string;
  /** The furthest Through that fits the size limit, when one does. */
  fit?: number;
}

/** Checks a selection can fail before the server is asked. */
function rangeProblem(
  selection: AnalysisSelection,
  total: number
): Problem | null {
  const turns = total === 1 ? '1 turn' : number(total) + ' turns';
  if (!total)
    return { field: 'range', text: 'This session has no recorded turns yet.' };
  if (!selection.sources.length)
    return { field: 'sources', text: 'Tick at least one source.' };
  const { first, through } = selection;
  if (!Number.isInteger(first) || first < 1 || first > total)
    return {
      field: 'first',
      text: `From must be a turn from 1 to ${number(total)}. This session has ${turns}.`,
    };
  if (through != null && (!Number.isInteger(through) || through < 1))
    return {
      field: 'through',
      text: `Through must be a turn from 1 to ${number(total)}.`,
    };
  if ((through ?? total) > total)
    return {
      field: 'through',
      text: `This session has ${turns}; try ${number(first)} to ${number(total)}.`,
    };
  if (first > (through ?? total))
    return { field: 'first', text: 'From must not be after Through.' };
  return null;
}
const allowed = (permission: string): boolean =>
  hasPermission(currentConsoleSession()?.permissions, permission);
const reasons: Record<string, string> = {
  daily_cap_reached: 'Daily model budget reached.',
  monthly_analysis_quota_reached: 'Monthly analysis quota reached.',
  model_error: 'The model request failed.',
  model_empty_response: 'The model returned no usable suggestions.',
};

export function initialThrough(
  scope: Pick<AnalysisScope, 'too_large' | 'fits_through'> & {
    selection: Pick<AnalysisSelection, 'first' | 'through'>;
  }
): number | undefined {
  const fit = scope.fits_through;
  return scope.too_large &&
    fit != null &&
    fit >= scope.selection.first &&
    (scope.selection.through == null || fit < scope.selection.through)
    ? fit
    : undefined;
}

export class CaseOptimization {
  private id = '';
  private active = false;
  private read?: AbortController;
  private timer?: number;
  private scope?: AnalysisScope;
  private selection?: AnalysisSelection;
  private error = '';
  private failed = false;
  private pending = false;
  private busy = false;
  private job = '';
  private blocked = false;
  private notice = '';
  private history: RuntimeSessionOptimizationAppliedAction[] = [];
  private total?: number;
  private historyOpen = false;
  private historyBusy = false;
  private historyError = false;
  private review?: AnalysisReview;
  private preview?: AnalysisPreview;
  private previewError = '';
  private previewRead?: AbortController;
  private consent = false;
  private saving = false;
  private output?: AnalysisSuggestion;
  private receipts = new Map<string, AnalysisReceipt>();
  private trigger?: HTMLElement;
  private evidence?: HTMLElement;
  private dispose?: () => void;
  private revision = 0;
  private generation = 0;
  private readonly refresh = (): void => {
    window.clearTimeout(this.timer);
    if (
      !this.active ||
      document.hidden ||
      this.review ||
      this.output ||
      this.blocked
    )
      return;
    if (this.job) this.poll(this.job);
    else if (!this.busy) void this.load();
  };

  constructor(
    private host: LitElement,
    private inspect: (id: string) => void
  ) {}

  private paint(): void {
    this.host.requestUpdate();
  }

  /** Enter on intent, keep an independent frozen position in each window. */
  sync(id: string, active: boolean): void {
    if (this.id !== id) {
      this.reset();
      this.id = id;
      if (id)
        this.dispose = currentConsoleSession()?.cache.onDispose(() =>
          this.deny()
        );
    }
    if (this.active === active) return;
    this.active = active;
    if (active) {
      if (!allowed('view_cost') || this.blocked) return this.deny();
      document.addEventListener('visibilitychange', this.refresh);
      window.addEventListener('online', this.refresh);
      this.refresh();
      void this.loadHistory();
    } else this.pause();
  }

  private pause(): void {
    this.historyOpen = false;
    this.read?.abort();
    this.previewRead?.abort();
    window.clearTimeout(this.timer);
    this.review = undefined;
    this.output = undefined;
    this.consent = false;
    document.removeEventListener('visibilitychange', this.refresh);
    window.removeEventListener('online', this.refresh);
  }

  reset(): void {
    this.pause();
    this.dispose?.();
    this.dispose = undefined;
    this.id = '';
    this.active = false;
    this.scope = undefined;
    this.selection = undefined;
    this.receipts.clear();
    this.history = [];
    this.historyOpen = false;
    this.total = undefined;
    this.job = this.error = this.notice = '';
    this.blocked =
      this.busy =
      this.pending =
      this.failed =
      this.saving =
      this.historyBusy =
      this.historyError =
        false;
    this.generation++;
    this.revision++;
    this.evidence = undefined;
  }

  private deny(): void {
    this.pause();
    this.revision++;
    this.generation++;
    this.job = this.notice = '';
    this.selection = undefined;
    this.preview = undefined;
    currentConsoleSession()?.cache.invalidate(RESOURCE, HISTORY);
    this.scope = undefined;
    this.history = [];
    this.receipts.clear();
    this.blocked = true;
    this.pending = this.busy = false;
    this.error =
      'You need access to this session and its costs to read analysis.';
    this.paint();
  }

  private accept(scope: AnalysisScope): void {
    if (this.scope?.result_id !== scope.result_id) this.receipts.clear();
    this.scope = scope;
    this.selection = scope.selection;
    this.busy = Boolean(scope.active_job);
    this.paint();
  }

  private async load(fallback?: AnalysisScope): Promise<void> {
    const cache = currentConsoleSession()?.cache;
    if (!this.active || !cache || cache.disposed || this.blocked) return;
    this.read?.abort();
    const read = (this.read = new AbortController());
    const id = this.id;
    const initial = !this.selection;
    const selection = this.selection ?? {};
    this.pending = true;
    this.error = '';
    const { hit, refresh } = cache.read(
      {
        resource: RESOURCE,
        filters: { id, selection: JSON.stringify(selection) },
      },
      (signal) => sessionAnalysis(id, 'scope', selection, signal),
      read.signal
    );
    if (hit && !this.scope && !(initial && initialThrough(hit.value))) {
      this.accept(hit.value);
      this.busy = false;
    }
    this.paint();
    try {
      const data = await refresh;
      if (read.signal.aborted) return;
      const through = initial && !data.active_job && initialThrough(data);
      if (through) {
        this.selection = { ...data.selection, through };
        return this.load(data);
      }
      this.accept(data);
      if (data.active_job) this.poll(data.active_job);
    } catch (error) {
      if (read.signal.aborted) return;
      if ([401, 403, 404].includes(readStatus(error) ?? 0)) return this.deny();
      if ([409, 422].includes(readStatus(error) ?? 0)) {
        cache.invalidate(RESOURCE);
        this.scope = undefined;
        this.selection = undefined;
        this.receipts.clear();
      } else if (!this.scope && (fallback || hit)) {
        // Keep the range controls available offline. Never restore on refusal
        // or after the server invalidates the snapshot.
        this.accept(fallback ?? hit!.value);
      }
      this.error = errorText(error, 'Couldn’t read the turns to analyze.');
    } finally {
      if (!read.signal.aborted) {
        this.pending = false;
        this.paint();
      }
    }
  }

  private async loadHistory(more = false): Promise<void> {
    const cache = currentConsoleSession()?.cache;
    if (!cache || cache.disposed || this.historyBusy || this.blocked) return;
    const id = this.id,
      generation = this.generation;
    const offset = more ? this.history.length : 0;
    this.historyBusy = true;
    this.historyError = false;
    const { hit, refresh } = cache.read(
      { resource: HISTORY, filters: { id, offset } },
      (signal) => sessionAnalysis(id, 'history', { offset }, signal)
    );
    if (hit && !more) {
      this.history = hit.value.items;
      this.total = hit.value.total;
    }
    this.paint();
    try {
      const page = await refresh;
      if (generation !== this.generation || this.blocked) return;
      this.history = more ? [...this.history, ...page.items] : page.items;
      this.total = page.total;
    } catch (error) {
      if (generation !== this.generation) return;
      if ([401, 403].includes(readStatus(error) ?? 0)) return this.deny();
      this.historyError = true;
    } finally {
      if (generation === this.generation) {
        this.historyBusy = false;
        this.paint();
      }
    }
  }

  private poll(job: string): void {
    window.clearTimeout(this.timer);
    this.job = job;
    if (!this.active || document.hidden) return;
    const id = this.id,
      revision = this.revision;
    this.timer = window.setTimeout(async () => {
      if (!this.active || document.hidden) return;
      try {
        const status = await getRuntimeSessionOptimizationJob(id, job);
        if (revision !== this.revision || !this.active) return;
        if (status.status === 'pending' || status.status === 'running')
          return this.poll(job);
        this.job = '';
        this.notice = '';
        this.busy = false;
        this.failed = status.status !== 'succeeded';
        if (!this.failed) {
          this.notice = 'Analysis complete. No settings changed.';
          currentConsoleSession()?.cache.invalidate(RESOURCE);
          await this.load();
        }
      } catch (error) {
        if (revision !== this.revision || !this.active) return;
        if ([401, 403, 404].includes(readStatus(error) ?? 0))
          return this.deny();
        this.notice = 'Connection interrupted. Checking analysis again…';
        this.poll(job);
      }
      this.paint();
    }, 1800);
  }

  /**
   * Why Generate is off, named at the field at fault. Local checks come
   * first; the scope's counts are read only once they answer this selection.
   */
  private get problem(): Problem | null {
    const selection = this.selection;
    if (!selection || !this.scope) return null;
    const local = rangeProblem(selection, this.scope.total);
    if (local) return local;
    if (this.pending) return null;
    const { first } = selection;
    const through = selection.through ?? this.scope.total;
    if (!this.scope.requests)
      return {
        field: 'range',
        text: `No captured requests in turns ${number(first)} to ${number(through)} for these sources. Tick more sources or widen the range.`,
      };
    if (this.scope.too_large) {
      const fits = this.scope.fits_through;
      if (fits == null)
        return {
          field: 'range',
          text: 'Too much recorded content for one analysis. Choose fewer turns or untick sources.',
        };
      if (fits >= first)
        return {
          field: 'range',
          text: `Too much recorded content for one analysis. Up to about ${number(fits - first + 1)} turns from turn ${number(first)}; try ${number(first)} to ${number(fits)}.`,
          fit: fits,
        };
      return {
        field: 'range',
        text:
          `Turn ${number(first)} alone holds too much recorded content to analyze.` +
          (first < this.scope.total
            ? ` Start from turn ${number(first + 1)}, or untick sources.`
            : ' Untick sources to make it smaller.'),
      };
    }
    if (!selection.model_id)
      return { field: 'model', text: 'Choose a model that supports analysis.' };
    return null;
  }

  private change(next?: AnalysisSelection): void {
    this.read?.abort();
    this.revision++;
    this.job = '';
    this.busy = false;
    window.clearTimeout(this.timer);
    this.failed = false;
    this.error = this.notice = '';
    this.receipts.clear();
    this.selection = next;
    if (this.scope)
      this.scope = { ...this.scope, result: null, result_id: null };
    if (!next) {
      this.scope = undefined;
      void this.load();
      return;
    }
    this.pending = false;
    this.paint();
    if (rangeProblem(next, this.scope?.total ?? 0)) return;
    this.pending = true;
    this.timer = window.setTimeout(() => void this.load(), 180);
  }

  private get disabled(): boolean {
    return Boolean(
      this.blocked ||
      (this.error && !this.failed) ||
      !this.scope?.can_generate ||
      this.problem ||
      this.pending ||
      this.busy ||
      this.saving
    );
  }

  private async generate(): Promise<void> {
    if (this.disabled || !this.scope) return;
    const { selection, key, result } = this.scope;
    const revision = this.revision;
    this.busy = true;
    this.error = '';
    this.failed = false;
    this.notice = 'Analyzing the selected turns…';
    this.paint();
    try {
      const job = await sessionAnalysis(this.id, 'generate', {
        selection,
        key,
        regenerate: Boolean(result),
      });
      if (revision !== this.revision) return;
      this.poll(job.job_id);
    } catch (error) {
      if (revision !== this.revision) return;
      this.busy = false;
      this.notice = '';
      this.failed = true;
      if (readStatus(error))
        this.error = errorText(error, 'Couldn’t start the analysis.');
      this.paint();
    }
  }

  primary(): unknown {
    if (this.blocked || this.scope?.can_generate === false) return nothing;
    return html`<sl-button
      size="small"
      variant="primary"
      data-testid="case-generate"
      ?disabled=${this.disabled}
      @click=${() => void this.generate()}
    >
      ${this.busy ? 'Analyzing…' : this.failed ? 'Retry' : this.scope?.result ? 'Regenerate' : 'Generate'}
    </sl-button>`;
  }

  private async requestPreview(): Promise<void> {
    this.previewRead?.abort();
    this.preview = undefined;
    this.consent = false;
    this.previewError = '';
    const review = this.review;
    this.paint();
    if (!review) return;
    if (review.operation === 'apply' && this.toolChange && !review.tools.length)
      return;
    const read = (this.previewRead = new AbortController());
    try {
      const data = await sessionAnalysis(
        this.id,
        'preview',
        review,
        read.signal
      );
      if (!read.signal.aborted) this.preview = data;
    } catch (error) {
      if (!read.signal.aborted)
        this.previewError = errorText(
          error,
          'Couldn’t read the preview of this change.'
        );
    }
    this.paint();
  }

  private get suggestion(): AnalysisSuggestion | undefined {
    return this.scope?.result?.suggestions.find(
      (s) => s.id === this.review?.suggestion_id
    );
  }

  private get toolChange(): boolean {
    return ['scope_tools', 'disable_builtin_tools'].includes(
      this.suggestion?.action?.type ?? ''
    );
  }

  private async open(
    event: Event,
    s: AnalysisSuggestion,
    operation: AnalysisReview['operation']
  ): Promise<void> {
    if (!this.scope?.result_id || this.review) return;
    this.trigger = event.currentTarget as HTMLElement;
    this.review = {
      job_id: this.scope.result_id,
      suggestion_id: s.id,
      operation,
      tools: [],
    };
    void this.requestPreview();
    await this.host.updateComplete;
    this.dialog?.showModal();
  }

  private get dialog(): HTMLDialogElement | null {
    return (
      this.host.shadowRoot?.querySelector<HTMLDialogElement>(
        'dialog.analysis'
      ) ?? null
    );
  }

  private close(): void {
    this.previewRead?.abort();
    this.dialog?.close();
    this.review = undefined;
    this.preview = undefined;
    this.consent = false;
    this.paint();
    void this.host.updateComplete.then(() =>
      this.trigger?.hasAttribute('disabled')
        ? this.host.shadowRoot
            ?.querySelector<HTMLElement>('.analysis h2')
            ?.focus()
        : this.trigger?.focus()
    );
  }

  private async confirm(): Promise<void> {
    const review = this.review;
    if (
      !this.preview ||
      !review ||
      this.saving ||
      (review.operation === 'verify' && !this.consent)
    )
      return;
    const revision = this.revision;
    this.saving = true;
    const consented = this.consent;
    this.consent = false;
    this.paint();
    try {
      const receipt = await sessionAnalysis(this.id, 'confirm', {
        ...review,
        revision: this.preview.revision,
        consented,
      });
      if (revision !== this.revision) return;
      this.receipts.set(review.suggestion_id, receipt);
      if (receipt.applied) {
        currentConsoleSession()?.cache.invalidate(HISTORY);
        void this.loadHistory();
      }
      this.close();
    } catch (error) {
      if (revision !== this.revision) return;
      this.previewError = errorText(error, 'Couldn’t apply this change.');
      this.preview = undefined;
    } finally {
      if (revision === this.revision) {
        this.saving = false;
        this.paint();
      }
    }
  }

  private renderDialog(): unknown {
    const s = this.suggestion,
      review = this.review;
    if (!s || !review) return nothing;
    const verify = review.operation === 'verify',
      p = this.preview,
      params = s.action?.params ?? {};
    const tools = strings(params.tool_names);
    const empty = !verify && this.toolChange && !review.tools.length;
    return html`<dialog
      class="analysis"
      aria-labelledby="analysis-heading"
      @cancel=${(event: Event) => {
        event.preventDefault();
        if (!this.saving) this.close();
      }}
    >
      <h2 id="analysis-heading">
        ${verify ? 'Verify savings' : 'Apply change'}
      </h2>
      <div class="body">
        <h3>${s.title}</h3>
        ${
          verify
            ? html`
                <p>
                  This sends the stored request to the model with and without
                  the change and spends from your budget.
                </p>
                <p>
                  ${tools.length ? 'Remove ' + tools.join(', ') : 'Filter ' + strings(params.suggested_fields).join(', ') + ' from ' + params.tool_name}.
                </p>
                ${
                  p
                    ? html`<p>Turn ${p.turn} · ${p.provider} · ${p.model}</p>
                        <p>
                          ${p.trials} trials with and without the change · Est.
                          ${money(p.estimate)} · Spend cap ${money(p.cap)}
                        </p>
                        ${p.compacted ? html`<p class="meta">This measurement uses the stored request. Earlier messages may be missing and some content may be shortened.</p>` : nothing}
                        <p class="meta">This does not change live settings.</p>
                        <label
                          ><input
                            type="checkbox"
                            .checked=${this.consent}
                            ?disabled=${this.saving}
                            @change=${(e: Event) => {
                              this.consent = (
                                e.target as HTMLInputElement
                              ).checked;
                              this.paint();
                            }}
                          />
                          Confirm sending this request again.</label
                        >`
                    : nothing
                }
              `
            : html`
                <p>
                  ${
                    s.action?.type === 'disable_builtin_tools'
                      ? 'These tools will stop appearing for every agent in this account.'
                      : this.toolChange
                        ? 'These tools will stop appearing on the agent’s next turn.'
                        : s.action?.type === 'set_budget'
                          ? 'This budget will apply to the next model calls.'
                          : 'The next turn will use these settings.'
                  }
                </p>
                <strong
                  >${params.subject_name ?? 'All agents in this account'}</strong
                >
                ${
                  s.action?.type === 'scope_tools' &&
                  typeof params.subject_id === 'string'
                    ? html`<p>
                        <a
                          href=${'/console/agents/' + encodeURIComponent(params.subject_id) + '?tab=tools'}
                          >Review agent tools</a
                        >
                      </p>`
                    : nothing
                }
                ${tools.map(
                  (name) =>
                    html`<label
                      ><input
                        type="checkbox"
                        ?disabled=${this.saving}
                        .checked=${review.tools.includes(name)}
                        @change=${(e: Event) => {
                          const tools = (e.target as HTMLInputElement).checked
                            ? [...review.tools, name]
                            : review.tools.filter((n) => n !== name);
                          this.review = { ...review, tools };
                          void this.requestPreview();
                        }}
                      />${name}</label
                    >`
                )}
                ${empty ? html`<p class="meta">Select at least one tool.</p>` : nothing}
                ${p?.changes?.map((c) => html`<p>${c.name} · ${words(c.before)} → <strong>${words(c.after)}</strong></p>`)}
                ${
                  p?.samples?.length
                    ? html`<what-this-allows
                        .samples=${p.samples}
                        .subjectName=${params.subject_name ?? 'This agent'}
                        .allowCustom=${false}
                      ></what-this-allows>`
                    : p?.samples
                      ? html`<p class="meta">
                          No recorded sample calls are available.
                        </p>`
                      : nothing
                }
              `
        }
        ${
          this.previewError
            ? html`<p role="alert">${this.previewError}</p>
                <button class="link" @click=${() => void this.requestPreview()}>
                  Review again
                </button>`
            : !p && !empty
              ? html`<p role="status">Checking the change…</p>`
              : nothing
        }
      </div>
      <footer>
        <sl-button
          size="small"
          ?disabled=${this.saving}
          @click=${() => this.close()}
          >Cancel</sl-button
        >
        <sl-button
          size="small"
          variant="primary"
          ?disabled=${!p || empty || this.saving || (verify && !this.consent)}
          @click=${() => void this.confirm()}
          >${this.saving ? 'Working…' : verify ? 'Verify savings' : 'Apply'}</sl-button
        >
      </footer>
    </dialog>`;
  }

  private renderReceipt(receipt?: AnalysisReceipt): unknown {
    const v = receipt?.verification;
    if (v) {
      return html`<div role="status">
        <p>
          <strong
            >${
              v.status === 'aborted_budget'
                ? 'Stopped at the cap. Savings are inconclusive.'
                : v.status !== 'completed' || v.inconclusive
                  ? 'Savings are inconclusive.'
                  : 'Verification complete.'
            }</strong
          >
        </p>
        <p>
          Input change · ${number(v.input_delta_tokens)} tokens saved
          (${Math.round(v.input_pct_saved * 100)}%)
        </p>
        ${
          v.end_to_end_delta_median != null
            ? html`<p>
                Including output · ${number(v.end_to_end_delta_median)} tokens
                saved (range ${v.end_to_end_delta_low} to
                ${v.end_to_end_delta_high}) · ${v.n_runs} trials
              </p>`
            : nothing
        }
        <p class="meta">
          Verification spend ·
          ${v.cost_spent == null ? 'Not reported' : money(v.cost_spent) + ' est.'}
          · No settings changed.
        </p>
      </div>`;
    }
    if (!receipt?.applied) return nothing;
    return html`<p role="status">
      Applied ·
      ${receipt.effective?.map((c) => c.name + ' ' + words(c.before)).join(' · ')}
      ${receipt.audit_id ? html`<a href=${'/console/audit?event=' + encodeURIComponent(receipt.audit_id)}>Open in the audit log</a>` : nothing}
    </p>`;
  }

  private renderSuggestion(s: AnalysisSuggestion): unknown {
    const type = s.action?.type ?? '';
    const params = s.action?.params ?? {};
    const receipt = this.receipts.get(s.id);
    const applied =
      receipt?.applied ||
      this.history.some(
        (row) => row.suggestion_id === s.id && row.action_type === type
      );
    const permission = OPTIMIZATION_ACTION_PERMISSIONS[type];
    const filter = type === 'manage_output_filter';
    const verify = s.verifiable;
    const edit = allowed('edit_ai_models');
    const missing = !edit
      ? 'edit_ai_models'
      : permission && !allowed(permission)
        ? permission
        : null;
    const turns = s.turns ?? [];
    return html`<article>
      <div class="line">
        <h3>${s.title}</h3>
        <sl-badge pill variant="neutral">${s.confidence} confidence</sl-badge>
      </div>
      <p>${s.description}</p>
      ${
        s.expected_savings_tokens > 0
          ? html`<p class="meta">
              Potential savings · ${number(s.expected_savings_tokens)} tokens
              ${this.scope?.result?.metered && s.expected_savings_usd > 0 ? ' · ' + money(s.expected_savings_usd) + ' est.' : ''}
            </p>`
          : nothing
      }
      ${s.evidence.length ? html`<p class="meta">${s.evidence.join(' · ')}</p>` : nothing}
      <div class="line controls">
        ${
          turns.length
            ? html`<button
                  class="link"
                  data-inspect=${s.id}
                  @click=${(event: Event) => {
                    this.evidence = event.currentTarget as HTMLElement;
                    this.inspect(turns[0].id);
                  }}
                >
                  Inspect turns
                </button>
                ${
                  turns.length > 1
                    ? html`<select
                        aria-label="Inspect another turn"
                        @change=${(event: Event) => {
                          const select = event.target as HTMLSelectElement;
                          if (select.value) {
                            this.evidence = select;
                            this.inspect(select.value);
                          }
                        }}
                      >
                        <option value="">All ${turns.length} turns</option>
                        ${turns.map((turn) => html`<option value=${turn.id}>Turn ${turn.number}</option>`)}
                      </select>`
                    : nothing
                }`
            : html`<span class="meta">No turn cited</span>`
        }
        <div class="changes">
          ${
            verify
              ? html`<sl-button
                  size="small"
                  ?disabled=${!edit || this.busy}
                  @click=${(event: Event) => void this.open(event, s, 'verify')}
                  >Verify savings</sl-button
                >`
              : nothing
          }
          ${
            permission
              ? html`<sl-button
                  size="small"
                  ?disabled=${Boolean(applied || missing || this.busy)}
                  @click=${(event: Event) => void this.open(event, s, 'apply')}
                  >${applied ? 'Applied' : 'Apply'}</sl-button
                >`
              : nothing
          }
          ${
            filter
              ? html`<sl-button
                  size="small"
                  ?disabled=${!edit || this.busy}
                  @click=${() => {
                    this.output = s;
                    this.paint();
                  }}
                  >Filter tool output</sl-button
                >`
              : nothing
          }
        </div>
      </div>
      ${missing && (verify || permission || filter) ? html`<p class="meta">Requires permission to ${humanizePermission(missing).toLowerCase()}.</p>` : nothing}
      ${this.renderReceipt(receipt)}
    </article>`;
  }

  private renderSelection(
    data: AnalysisScope,
    selection: AnalysisSelection
  ): unknown {
    const model = data.models.find((m) => m.id === selection.model_id);
    const sources = selection.sources;
    const all = sources.length === 5;
    const problem = this.problem;
    const at = (field: Problem['field']) => problem?.field === field;
    const said = (fields: Problem['field'][]) =>
      problem && fields.includes(problem.field)
        ? html`<p
            id="analysis-problem"
            class="problem"
            role="status"
            data-problem=${problem.field}
          >
            ${problem.text}
            ${
              problem.fit
                ? html`<button
                    class="link"
                    data-fit
                    @click=${() =>
                      this.change({ ...selection, through: problem.fit! })}
                  >
                    Use turns ${number(selection.first)} to
                    ${number(problem.fit)}
                  </button>`
                : nothing
            }
          </p>`
        : nothing;
    const field = (key: 'first' | 'through', label: string) =>
      html`<label class="field"
        >${label}
        <input
          type="number"
          min="1"
          max=${data.total}
          aria-invalid=${at(key) ? 'true' : 'false'}
          aria-describedby=${at(key) ? 'analysis-problem' : nothing}
          .value=${live(String(selection[key] || ''))}
          @input=${(e: Event) => this.change({ ...selection, [key]: (e.target as HTMLInputElement).valueAsNumber })}
        />
      </label>`;
    const fieldFault = ['first', 'through', 'model', 'sources'].includes(
      problem?.field ?? ''
    );
    return html`<details class="scope" ?open=${!data.result || fieldFault}>
        <summary>Analysis scope</summary>
        <fieldset ?disabled=${this.busy}>
          <div class="fields">
            <div class="range">
              ${field('first', 'From')}${field('through', 'Through')}
              ${said(['first', 'through'])}
            </div>
            <label class="field"
              >Model
              <select
                aria-invalid=${at('model') ? 'true' : 'false'}
                aria-describedby=${at('model') ? 'analysis-problem' : nothing}
                @change=${(e: Event) => this.change({ ...selection, model_id: (e.target as HTMLSelectElement).value })}
              >
                ${!data.models.length ? html`<option selected disabled>No eligible models</option>` : nothing}
                ${data.models.map((m) => html`<option value=${m.id} ?selected=${m.id === model?.id}>${m.name} · ${m.provider}</option>`)}
              </select>
            </label>
          </div>
          ${said(['model'])}
          <div
            class="line"
            role="group"
            aria-label="Sources"
            aria-describedby=${at('sources') ? 'analysis-problem' : nothing}
          >
            ${Object.entries(SOURCES).map(
              ([key, name]) =>
                html`<label>
                  <input
                    type="checkbox"
                    .checked=${sources.includes(key)}
                    @change=${() => {
                      this.change({
                        ...selection,
                        sources: sources.includes(key)
                          ? sources.filter((s) => s !== key)
                          : [...sources, key],
                      });
                    }}
                  />
                  ${name}</label
                >`
            )}
          </div>
          ${said(['sources'])}
          <p class="meta">
            ${
              model
                ? model.input_price != null && model.output_price != null
                  ? money(model.input_price) +
                    ' input and ' +
                    money(model.output_price) +
                    ' output per million tokens.'
                  : 'Price unavailable.'
                : 'Add a model with credentials for server-side analysis.'
            }
            Only captured requests count. Analysis sends a usage summary and
            excerpts from matching requests.
          </p>
          <button class="link" @click=${() => this.change()}>
            Use latest turns and defaults
          </button>
        </fieldset>
      </details>
      <div class="line">
        <span class="meta" role="status"
          >${
            ['first', 'through'].includes(
              rangeProblem(selection, data.total)?.field ?? ''
            )
              ? `Range to fix · ${number(data.total)} turns in this session`
              : `Turns ${number(selection.first)} to ${number(selection.through ?? data.total)} of ${number(data.total)}`
          }
          ·
          ${all ? 'All sources' : sources.map((k) => SOURCES[k as keyof typeof SOURCES]).join(', ') || 'No sources'}
          · ${model?.name ?? 'No eligible model'}
          ${this.pending ? '· Checking…' : rangeProblem(selection, data.total) ? '' : '· ' + number(data.requests) + ' captured requests'}</span
        >
        ${
          data.previous && !this.busy
            ? html`<button
                class="link"
                @click=${() => this.change(data.previous!)}
              >
                Previous result · Turns ${number(data.previous.first)} to
                ${number(data.previous.through ?? data.total)}
              </button>`
            : nothing
        }
      </div>
      ${
        !data.can_generate
          ? html`<p class="meta">
              You can read results. Generating requires permission to run
              session optimizations.
            </p>`
          : problem?.field === 'range'
            ? said(['range'])
            : problem
              ? nothing
              : html`<p class="meta">
                  The selected turns go to this model and may cost money.
                </p>`
      } `;
  }

  private renderHistory(): unknown {
    return html`<details
      class="changes-history"
      @toggle=${(event: Event) => {
        this.historyOpen = (event.target as HTMLDetailsElement).open;
        this.paint();
      }}
    >
      <summary>
        Applied changes
        ${this.total == null ? '' : '(' + number(this.total) + ')'}
      </summary>
      ${
        this.historyError
          ? html`<p role="alert">
              Couldn’t load the applied changes.
              <button class="link" @click=${() => void this.loadHistory()}>
                Retry
              </button>
            </p>`
          : nothing
      }
      ${this.total === 0 ? html`<p class="meta">Nothing applied yet.</p>` : nothing}
      ${
        this.historyOpen && this.history.length
          ? html`<console-windowed-list
              embedded
              label="Applied changes"
              .rows=${this.history}
              .more=${this.history.length < (this.total ?? 0)}
              .fetching=${this.historyBusy}
              @load-more=${() => void this.loadHistory(true)}
              .present=${(row: RuntimeSessionOptimizationAppliedAction) => ({
                id: row.id,
                name: row.suggestion_title || row.suggestion_id,
                href: '',
                facts: [],
                content: html`<session-optimization-panel
                  case-detail="history"
                  .appliedActions=${[row]}
                ></session-optimization-panel>`,
              })}
            ></console-windowed-list>`
          : nothing
      }
    </details>`;
  }

  returnFocus(): void {
    const key = this.evidence?.dataset.inspect;
    const target = key
      ? this.host.shadowRoot?.querySelector<HTMLElement>(
          '[data-inspect="' + CSS.escape(key) + '"]'
        )
      : this.host.shadowRoot?.querySelector<HTMLElement>(
          '.analysis .controls select'
        );
    (
      target ?? this.host.shadowRoot?.querySelector<HTMLElement>('.analysis h2')
    )?.focus();
  }

  render(): unknown {
    const data = this.scope,
      selection = this.selection,
      result = data?.result;
    const params = this.output?.action?.params;
    return html`<section class="analysis" aria-label="Optimize">
      <h2 tabindex="-1">What could cost less?</h2>
      ${
        this.error
          ? html`<p role="alert">
              ${this.error}
              ${this.blocked ? nothing : html`<button class="link" @click=${() => void this.load()}>Retry</button>`}
            </p>`
          : nothing
      }
      ${
        !data && !this.error
          ? html`<div
              role="status"
              aria-label="Loading analysis scope"
              aria-busy="true"
            >
              <div class="stroke"></div>
              <div class="stroke"></div>
            </div>`
          : nothing
      }
      ${
        data && selection
          ? data.total
            ? this.renderSelection(data, selection)
            : html`<p>No retained turns are available for analysis.</p>`
          : nothing
      }
      <div role="status" aria-live="polite">
        ${this.failed ? 'Analysis failed. Try again.' : this.busy ? this.notice || 'Analyzing the selected turns…' : this.notice}
      </div>
      ${
        result
          ? html`<div class="metrics">
                <div>
                  Potential savings<strong
                    >${result.metered && Number.isFinite(result.potential_savings_usd) ? money(result.potential_savings_usd) + ' est.' : number(result.potential_savings_tokens) + ' tokens'}</strong
                  >
                  ${result.metered && Number.isFinite(result.potential_savings_usd) ? number(result.potential_savings_tokens) + ' tokens · ' : ''}Unverified
                  estimate
                </div>
                <div>
                  Recorded spend<strong
                    >${!result.metered ? 'Not metered' : Number.isFinite(result.analyzed_scope_estimated_cost) ? money(result.analyzed_scope_estimated_cost) + ' est.' : 'Price unknown'}</strong
                  >
                  ${number(result.analyzed_scope_total_tokens)} tokens
                </div>
                <div>
                  Analysis charge<strong
                    >${
                      result.generated_by === 'local'
                        ? 'Local analysis'
                        : Number.isFinite(result.estimated_optimization_cost)
                          ? money(result.estimated_optimization_cost) + ' est.'
                          : 'Not reported'
                    }</strong
                  >
                  ${result.token_usage?.total_tokens ? number(result.token_usage.total_tokens) + ' tokens' : ''}
                </div>
              </div>
              <p class="meta">
                ${result.generated_by === 'model' ? 'Generated by ' + result.model_name : 'Local checks only. ' + (reasons[result.llm_skipped_reason ?? ''] ?? '')}
                ${result.generated_at ? html`<time title=${result.generated_at}>${formatRelativeTime(result.generated_at)}</time>` : nothing}
                · Verify savings is optional. Applying a change is separate.
              </p>
              ${
                result.suggestions.length
                  ? result.suggestions.map((s) => this.renderSuggestion(s))
                  : html`<p>No changes suggested for these turns.</p>`
              }
              ${
                result.context_profile
                  ? html`<details>
                      <summary>Context profile</summary>
                      <session-optimization-panel
                        case-detail="profile"
                        .optimization=${result}
                      ></session-optimization-panel>
                    </details>`
                  : nothing
              }`
          : nothing
      }
      ${data ? this.renderHistory() : nothing} ${this.renderDialog()}
      ${
        params
          ? html`<tool-output-filter-dialog
              open
              .serverName=${params.server_name ?? null}
              .toolName=${params.tool_name}
              .suggestedFields=${strings(params.suggested_fields)}
              .managedAgentId=${params.managed_agent_id ?? null}
              @dialog-closed=${() => {
                this.output = undefined;
                this.paint();
              }}
            ></tool-output-filter-dialog>`
          : nothing
      }
    </section>`;
  }
}

export const caseOptimizationStyles = [
  consoleDialogMotion,
  css`
    .analysis .problem {
      margin: 4px 0 0;
      color: var(--sl-color-warning-700);
    }
    .analysis .range {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 12px;
      min-width: 0;
    }
    .analysis .range .problem {
      grid-column: 1/-1;
      margin: 0;
    }
    .analysis {
      font-size: var(--console-text-body);
      font-variant-numeric: tabular-nums;
      line-height: 1.5;
      overflow-wrap: anywhere;
      min-width: 0;
    }
    .analysis h2 {
      font-size: var(--console-stat-value);
      font-weight: 600;
      margin: 0 0 16px;
    }
    .analysis h3 {
      font-size: var(--console-text-card-title);
      font-weight: 600;
      margin: 0;
      flex: 1 1 60%;
    }
    .analysis p {
      margin: 8px 0;
    }
    .analysis sl-badge::part(base) {
      background: color-mix(
        in srgb,
        var(--sl-color-neutral-500) 16%,
        transparent
      );
      color: var(--sl-color-neutral-800);
      border: none;
      padding: 2px 8px;
      font-weight: 500;
    }
    .analysis .meta,
    .analysis .metrics {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    .analysis .line,
    .analysis footer,
    .analysis label {
      display: flex;
      align-items: center;
      gap: 8px 16px;
      flex-wrap: wrap;
    }
    .analysis .changes {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    .analysis .changes:not(:has(sl-button)) {
      display: none;
    }
    .analysis .controls {
      gap: 8px;
      margin-top: 8px;
    }
    .analysis .metrics {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 16px;
      margin: 20px 0 12px;
    }
    .analysis .metrics strong {
      display: block;
      color: var(--sl-color-neutral-900);
      font-size: var(--console-stat-value);
      font-weight: 600;
    }
    .analysis article,
    .analysis details:not(.scope) {
      border-top: 1px solid var(--console-hairline);
      padding: 16px 0;
    }
    .analysis summary {
      font-weight: 600;
      cursor: pointer;
      line-height: 32px;
    }
    .analysis fieldset {
      margin: 0;
      padding: 8px 0;
      border: 0;
      min-width: 0;
    }
    .analysis .fields {
      display: grid;
      grid-template-columns: 2fr 3fr;
      gap: 12px;
      margin-bottom: 8px;
    }
    .analysis label {
      min-height: 32px;
      gap: 6px;
      cursor: pointer;
    }
    .analysis .field {
      display: grid;
      min-width: 0;
      font-size: var(--console-text-meta);
    }
    .analysis input[type='checkbox'] {
      margin: 0;
      accent-color: var(--sl-color-primary-600);
    }
    .analysis input[type='number'],
    .analysis select {
      background: var(--console-surface);
      color: inherit;
      min-height: 32px;
      font: inherit;
      border-radius: var(--sl-border-radius-medium);
      border: 1px solid var(--sl-color-neutral-300);
      min-width: 0;
      max-width: 100%;
      padding: 0 8px;
      box-sizing: border-box;
    }
    .analysis .field input,
    .analysis .field select {
      width: 100%;
    }
    .analysis .link {
      padding: 0;
      text-align: left;
    }
    .analysis a {
      color: var(--console-link-color);
    }
    .analysis .stroke {
      height: 12px;
      background: var(--console-hairline);
      width: 75%;
      margin: 16px 0;
      border-radius: var(--sl-border-radius-small);
    }
    .analysis .stroke:first-child {
      width: 32%;
    }
    dialog.analysis {
      background: var(--console-surface-raised);
      color: var(--sl-color-neutral-900);
      box-sizing: border-box;
      width: min(32rem, 100%);
      max-height: 90dvh;
      padding: 0;
      border: none;
      border-radius: var(--console-card-radius);
      box-shadow: var(--console-raised-shadow);
    }
    dialog.analysis[open] {
      display: flex;
      flex-direction: column;
    }
    dialog.analysis::backdrop {
      background: var(--sl-overlay-background-color);
    }
    dialog.analysis h2,
    dialog.analysis footer {
      padding: 20px 24px;
      margin: 0;
    }
    dialog.analysis .body {
      overflow: auto;
      min-height: 0;
      padding: 0 24px;
    }
    dialog.analysis label {
      flex-wrap: nowrap;
    }
    dialog.analysis footer {
      justify-content: flex-end;
      gap: 8px;
    }
    @media (max-width: 767px) {
      .analysis .fields {
        grid-template-columns: 1fr;
      }
      .analysis .metrics {
        grid-template-columns: 1fr;
        gap: 8px;
      }
      .analysis .metrics > div {
        display: grid;
        grid-template-columns: 1fr auto;
        align-items: center;
      }
      .analysis .metrics strong {
        font-size: var(--console-text-card-title);
        text-align: right;
      }
      dialog.analysis {
        inset: 0;
        max-width: 100vw;
        width: 100vw;
        height: 100dvh;
        max-height: 100dvh;
        border-radius: 0;
      }
      dialog.analysis .body {
        flex: 1;
      }
      dialog.analysis footer {
        padding-bottom: max(20px, env(safe-area-inset-bottom));
      }
    }
    @media (max-width: 767px), (pointer: coarse) {
      .analysis input[type='number'],
      .analysis select,
      .analysis label,
      .analysis summary,
      .analysis button.link,
      button.link.return-analysis,
      .analysis sl-button::part(base) {
        min-height: 44px;
        min-width: 44px;
      }
      .analysis sl-button::part(base) {
        align-items: center;
      }
      .analysis a {
        display: inline-flex;
        align-items: center;
        min-height: 44px;
      }
      .analysis summary {
        line-height: 44px;
      }
    }
  `,
];
