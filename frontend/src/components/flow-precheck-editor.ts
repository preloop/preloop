import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import './flow-precheck-decision';

import { evaluateFlowPrecheck } from '../api';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  MAX_PRECHECK_CHECKS,
  MAX_PRECHECK_ITEMS,
  MAX_PRECHECK_OLDEST_MINUTES,
  MAX_PRECHECK_QUEUED,
  PRECHECK_CHECK_TYPE_LABELS,
  PRECHECK_CHECK_TYPES,
  PRECHECK_TRIGGER_KIND_LABELS,
  PRECHECK_TRIGGER_KINDS,
  PULL_REQUEST_NEED_LABELS,
  PULL_REQUEST_NEEDS,
  changePrecheckCheckType,
  defaultPrecheck,
  newPrecheckCheck,
  parseNameList,
  precheckDraftError,
  type FlowPrecheck,
  type PrecheckCheck,
  type PrecheckCheckType,
  type PrecheckEvaluation,
} from '../utils/flow-precheck';

type Path = string[];

function getAt(check: PrecheckCheck, path: Path): unknown {
  let value: unknown = check;
  for (const key of path) {
    if (typeof value !== 'object' || value === null) return undefined;
    value = (value as Record<string, unknown>)[key];
  }
  return value;
}

/**
 * A copy of `check` with `path` set to `value`. `undefined` removes the key,
 * and an object left empty by that is removed too, so the server applies its
 * own default instead of receiving `{}`.
 */
function setAt(
  check: PrecheckCheck,
  path: Path,
  value: unknown
): PrecheckCheck {
  const next = structuredClone(check);
  const parents: Record<string, unknown>[] = [next];
  let cursor = next as Record<string, unknown>;
  for (const key of path.slice(0, -1)) {
    const child = cursor[key];
    cursor[key] =
      typeof child === 'object' && child !== null && !Array.isArray(child)
        ? child
        : {};
    cursor = cursor[key] as Record<string, unknown>;
    parents.push(cursor);
  }
  const last = path[path.length - 1];
  if (value === undefined) delete cursor[last];
  else cursor[last] = value;
  for (let depth = path.length - 1; depth > 0; depth -= 1) {
    const holder = parents[depth - 1];
    const key = path[depth - 1];
    const child = holder[key] as Record<string, unknown>;
    if (child && !Object.keys(child).length) delete holder[key];
  }
  return next;
}

/**
 * The flow form's Pre-check section (#2541).
 *
 * Holds `flow.precheck` as a draft: whether a pre-check exists at all, the
 * kinds of run it applies to, `run_if`, `on_error`, `max_skip_hours`,
 * `skip_unchanged`, and up to eight checks with the fields each type takes.
 * Keys this editor does not render (for example a pull request check's
 * exclusions) are kept as they were loaded, so editing one field never
 * drops another. Every change is announced with `precheck-change`
 * (`detail.value` is the draft, or null when the pre-check was removed).
 *
 * "Evaluate now" sends the draft to the dry-run endpoint and shows the
 * decision it would make; nothing is recorded. A new flow has no projects
 * to read yet, so it has to be saved first.
 */
@customElement('flow-precheck-editor')
export class FlowPrecheckEditor extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      .lead {
        margin: 0 0 var(--sl-spacing-medium);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr));
        gap: var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-medium);
      }
      .kinds {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-large);
      }
      fieldset {
        border: 0;
        margin: 0 0 var(--sl-spacing-medium);
        padding: 0;
      }
      legend {
        font-size: var(--sl-input-label-font-size-medium);
        margin-bottom: var(--sl-spacing-x-small);
      }
      .check {
        border-top: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-medium) 0;
      }
      .check-head {
        display: grid;
        grid-template-columns: minmax(10rem, 1fr) minmax(12rem, 1fr) auto;
        gap: var(--sl-spacing-medium);
        align-items: start;
      }
      .check-fields {
        margin-top: var(--sl-spacing-medium);
      }
      .checkboxes {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small) var(--sl-spacing-large);
        margin-bottom: var(--sl-spacing-medium);
      }
      .check-head sl-icon-button {
        margin-top: 1.75rem;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
        padding-top: var(--sl-spacing-medium);
      }
      .remove {
        margin-left: auto;
      }
      .error {
        color: var(--sl-color-danger-700);
        font-size: var(--console-text-meta);
        margin: var(--sl-spacing-small) 0 0;
      }
      .hint {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .result {
        margin-top: var(--sl-spacing-medium);
      }
      .governor {
        margin: var(--sl-spacing-medium) 0;
      }
      .governor .hint {
        margin: var(--sl-spacing-2x-small) 0 0;
      }
    `,
  ];

  /** The stored or draft pre-check; null when the flow has none. */
  @property({ attribute: false })
  value: FlowPrecheck | null = null;

  /** Saved flow id. Without one there is nothing to evaluate against. */
  @property({ attribute: 'flow-id' })
  flowId = '';

  @state()
  private evaluating = false;

  @state()
  private evaluation: PrecheckEvaluation | null = null;

  @state()
  private evaluationError = '';

  private emit(value: FlowPrecheck | null): void {
    this.value = value;
    this.evaluation = null;
    this.evaluationError = '';
    this.dispatchEvent(
      new CustomEvent('precheck-change', {
        detail: { value },
        bubbles: true,
        composed: true,
      })
    );
  }

  private patch(patch: Partial<FlowPrecheck>): void {
    if (!this.value) return;
    const next: FlowPrecheck = { ...this.value, ...patch };
    for (const [key, value] of Object.entries(patch)) {
      if (value === undefined) delete next[key];
    }
    this.emit(next);
  }

  private updateCheck(index: number, check: PrecheckCheck): void {
    if (!this.value) return;
    const checks = [...this.value.checks];
    checks[index] = check;
    this.patch({ checks });
  }

  private setField(index: number, path: Path, value: unknown): void {
    if (!this.value) return;
    this.updateCheck(index, setAt(this.value.checks[index], path, value));
  }

  private toggleKind(kind: string, on: boolean): void {
    const current = new Set(this.value?.applies_to || ['schedule']);
    if (on) current.add(kind);
    else current.delete(kind);
    this.patch({
      applies_to: PRECHECK_TRIGGER_KINDS.filter((k) => current.has(k)),
    });
  }

  private async evaluate(): Promise<void> {
    if (!this.value || !this.flowId) return;
    const problem = precheckDraftError(this.value);
    if (problem) {
      this.evaluationError = problem;
      this.evaluation = null;
      return;
    }
    this.evaluating = true;
    this.evaluationError = '';
    this.evaluation = null;
    try {
      this.evaluation = await evaluateFlowPrecheck(this.flowId, this.value);
    } catch (error) {
      this.evaluationError =
        error instanceof Error
          ? error.message
          : 'Could not evaluate the pre-check';
    } finally {
      this.evaluating = false;
    }
  }

  private nameListInput(
    index: number,
    path: Path,
    label: string,
    help: string
  ) {
    const check = this.value!.checks[index];
    const current = getAt(check, path);
    return html`<sl-input
      label=${label}
      help-text=${help}
      data-field=${path.join('.')}
      .value=${Array.isArray(current) ? current.join(', ') : ''}
      @sl-change=${(event: Event) => {
        const list = parseNameList((event.target as HTMLInputElement).value);
        this.setField(index, path, list.length ? list : undefined);
      }}
    ></sl-input>`;
  }

  private numberInput(
    index: number,
    path: Path,
    label: string,
    help: string,
    options: { min?: number; max?: number; integer?: boolean } = {}
  ) {
    const current = getAt(this.value!.checks[index], path);
    return html`<sl-input
      type="number"
      label=${label}
      help-text=${help}
      data-field=${path.join('.')}
      min=${options.min ?? nothing}
      max=${options.max ?? nothing}
      .value=${current === undefined || current === null ? '' : String(current)}
      @sl-change=${(event: Event) => {
        const raw = (event.target as HTMLInputElement).value.trim();
        const parsed = options.integer ? parseInt(raw, 10) : Number(raw);
        this.setField(
          index,
          path,
          raw === '' || !Number.isFinite(parsed) ? undefined : parsed
        );
      }}
    ></sl-input>`;
  }

  private checkbox(
    index: number,
    path: Path,
    label: string,
    fallback: boolean
  ) {
    const current = getAt(this.value!.checks[index], path);
    return html`<sl-checkbox
      data-field=${path.join('.')}
      ?checked=${typeof current === 'boolean' ? current : fallback}
      @sl-change=${(event: Event) =>
        this.setField(index, path, (event.target as HTMLInputElement).checked)}
      >${label}</sl-checkbox
    >`;
  }

  private renderTypeFields(index: number) {
    const check = this.value!.checks[index];
    switch (check.type) {
      case 'open_pull_requests': {
        const needs = new Set((check.needs_any as string[]) || []);
        return html`
          <fieldset>
            <legend>Needs any of</legend>
            <div class="checkboxes">
              ${PULL_REQUEST_NEEDS.map(
                (need) =>
                  html`<sl-checkbox
                    data-need=${need}
                    ?checked=${needs.has(need)}
                    @sl-change=${(event: Event) => {
                      const on = (event.target as HTMLInputElement).checked;
                      const next = new Set(needs);
                      if (on) next.add(need);
                      else next.delete(need);
                      const list = PULL_REQUEST_NEEDS.filter((n) =>
                        next.has(n)
                      );
                      this.setField(
                        index,
                        ['needs_any'],
                        list.length ? list : undefined
                      );
                    }}
                    >${PULL_REQUEST_NEED_LABELS[need]}</sl-checkbox
                  >`
              )}
            </div>
          </fieldset>
          <div class="grid">
            ${this.numberInput(
              index,
              ['idle_hours'],
              'Idle for at least (hours)',
              'Blank: any pull request, however recent.',
              { min: 1 }
            )}
            ${this.nameListInput(
              index,
              ['labels', 'none'],
              'Skip pull requests labelled',
              'Comma-separated.'
            )}
            ${this.nameListInput(
              index,
              ['authors', 'exclude'],
              'Skip authors',
              'Comma-separated logins.'
            )}
          </div>
          <div class="checkboxes">
            ${this.checkbox(index, ['include_drafts'], 'Include drafts', false)}
            ${this.checkbox(
              index,
              ['exclude', 'approved_and_mergeable'],
              'Leave out approved and mergeable',
              true
            )}
            ${this.checkbox(
              index,
              ['exclude', 'active_execution'],
              'Leave out pull requests a run is working on',
              true
            )}
          </div>
        `;
      }
      case 'ci_queue':
        return html`<div class="grid">
          ${this.numberInput(
            index,
            ['max_queued'],
            'Matches at queued runs',
            `1 to ${MAX_PRECHECK_QUEUED}. Blank: no limit on the count.`,
            { min: 1, max: MAX_PRECHECK_QUEUED, integer: true }
          )}
          ${this.numberInput(
            index,
            ['max_oldest_minutes'],
            'Matches when the oldest waits (minutes)',
            `1 to ${MAX_PRECHECK_OLDEST_MINUTES}. Blank: no limit on the wait.`,
            { min: 1, max: MAX_PRECHECK_OLDEST_MINUTES, integer: true }
          )}
          ${this.nameListInput(
            index,
            ['workflows'],
            'Workflows',
            'Comma-separated names. Blank: every workflow.'
          )}
        </div>`;
      case 'default_branch_ci':
        return html`<div class="grid">
          <sl-input
            label="Branch"
            help-text="Blank: the repository's default branch."
            data-field="branch"
            .value=${String(check.branch ?? '')}
            @sl-change=${(event: Event) => {
              const value = (event.target as HTMLInputElement).value.trim();
              this.setField(index, ['branch'], value || undefined);
            }}
          ></sl-input>
          <sl-select
            label="Matches when CI is"
            data-field="state"
            .value=${String(check.state ?? 'failing')}
            @sl-change=${(event: Event) =>
              this.setField(
                index,
                ['state'],
                (event.target as HTMLSelectElement).value
              )}
          >
            <sl-option value="failing">Failing</sl-option>
            <sl-option value="passing">Passing</sl-option>
          </sl-select>
          <div>
            ${this.checkbox(
              index,
              ['required_only'],
              'Required checks only',
              true
            )}
          </div>
        </div>`;
      case 'failed_ci_runs': {
        const since = check.since;
        const sinceKind =
          typeof since === 'object' && since !== null
            ? 'hours'
            : String(since ?? 'last_run');
        const hours =
          typeof since === 'object' && since !== null
            ? Number((since as { hours?: number }).hours) || ''
            : '';
        return html`<div class="grid">
          <sl-select
            label="Since"
            data-field="since"
            .value=${sinceKind}
            @sl-change=${(event: Event) => {
              const value = (event.target as HTMLSelectElement).value;
              this.setField(
                index,
                ['since'],
                value === 'hours' ? { hours: 24 } : value
              );
            }}
          >
            <sl-option value="last_run">The last real run</sl-option>
            <sl-option value="previous_tick">The previous tick</sl-option>
            <sl-option value="hours">A number of hours</sl-option>
          </sl-select>
          ${
            sinceKind === 'hours'
              ? html`<sl-input
                  type="number"
                  label="Hours"
                  min="1"
                  data-field="since.hours"
                  .value=${String(hours)}
                  @sl-change=${(event: Event) => {
                    const value = Number(
                      (event.target as HTMLInputElement).value
                    );
                    if (Number.isFinite(value) && value > 0) {
                      this.setField(index, ['since'], { hours: value });
                    }
                  }}
                ></sl-input>`
              : nothing
          }
          ${this.nameListInput(
            index,
            ['branches'],
            'Branches',
            'Comma-separated. Blank: every branch.'
          )}
          ${this.nameListInput(
            index,
            ['workflows'],
            'Workflows',
            'Comma-separated names. Blank: every workflow.'
          )}
        </div>`;
      }
      case 'issues':
        return html`<div class="grid">
            ${this.nameListInput(
              index,
              ['labels', 'all'],
              'Labelled with all of',
              'Comma-separated.'
            )}
            ${this.nameListInput(
              index,
              ['labels', 'none'],
              'Not labelled',
              'Comma-separated.'
            )}
            <sl-input
              label="Milestone"
              data-field="milestone"
              .value=${String(check.milestone ?? '')}
              @sl-change=${(event: Event) => {
                const value = (event.target as HTMLInputElement).value.trim();
                this.setField(index, ['milestone'], value || undefined);
              }}
            ></sl-input>
            ${this.nameListInput(
              index,
              ['order_by_labels'],
              'Order by labels',
              'Comma-separated, first is most urgent.'
            )}
          </div>
          ${this.checkbox(index, ['unassigned'], 'Unassigned only', false)}`;
      default:
        return html`<p class="hint">
          This check type is not editable here; it is kept as saved.
        </p>`;
    }
  }

  private renderCheck(check: PrecheckCheck, index: number) {
    const known = (PRECHECK_CHECK_TYPES as readonly string[]).includes(
      check.type
    );
    return html`<div class="check" data-precheck-check-index=${index}>
      <div class="check-head">
        <sl-input
          label="Check name"
          data-field="id"
          help-text="Names the check in the run's input."
          .value=${check.id}
          @sl-change=${(event: Event) =>
            this.updateCheck(index, {
              ...check,
              id: (event.target as HTMLInputElement).value.trim(),
            })}
        ></sl-input>
        <sl-select
          label="Type"
          data-field="type"
          .value=${check.type}
          ?disabled=${!known}
          @sl-change=${(event: Event) => {
            const type = (event.target as HTMLSelectElement)
              .value as PrecheckCheckType;
            if (type && type !== check.type) {
              this.updateCheck(index, changePrecheckCheckType(check, type));
            }
          }}
        >
          ${PRECHECK_CHECK_TYPES.map(
            (type) =>
              html`<sl-option value=${type}
                >${PRECHECK_CHECK_TYPE_LABELS[type]}</sl-option
              >`
          )}
        </sl-select>
        <sl-icon-button
          name="trash"
          label=${`Remove check ${check.id}`}
          data-remove-check
          ?disabled=${
            this.value!.checks.length <= 1 && this.value!.governor !== 'obey'
          }
          @click=${() =>
            this.patch({
              checks: this.value!.checks.filter((_, i) => i !== index),
            })}
        ></sl-icon-button>
      </div>
      <div class="check-fields">
        ${this.renderTypeFields(index)}
        <div class="grid">
          ${this.nameListInput(
            index,
            ['repositories'],
            'Repositories',
            "owner/name, comma-separated. Blank: the flow's repositories."
          )}
          ${
            check.type === 'ci_queue'
              ? nothing
              : this.numberInput(
                  index,
                  ['min_count'],
                  'Matches at',
                  'Items found. Blank: 1.',
                  { min: 1, max: MAX_PRECHECK_ITEMS, integer: true }
                )
          }
          ${this.numberInput(
            index,
            ['max_items'],
            'Items passed to the run',
            `At most ${MAX_PRECHECK_ITEMS}. Blank: 25.`,
            { min: 1, max: MAX_PRECHECK_ITEMS, integer: true }
          )}
        </div>
      </div>
    </div>`;
  }

  private renderEvaluation() {
    if (this.evaluating) {
      return html`<div class="result" data-precheck-evaluating>
        <sl-spinner></sl-spinner> Reading the tracker...
      </div>`;
    }
    if (this.evaluationError) {
      return html`<p class="error" role="alert" data-precheck-error>
        ${this.evaluationError}
      </p>`;
    }
    if (!this.evaluation) return nothing;
    return html`<div class="result" data-precheck-result>
      <flow-precheck-decision
        dry-run
        .document=${this.evaluation.document}
        .summary=${this.evaluation.summary}
      ></flow-precheck-decision>
    </div>`;
  }

  render() {
    const precheck = this.value;
    if (!precheck) {
      return html`
        <p class="lead">
          A pre-check reads the tracker before a run starts and skips the run
          when there is nothing to do. No agent starts and nothing is billed for
          a skip.
        </p>
        <sl-button
          size="small"
          data-add-precheck
          @click=${() => this.emit(defaultPrecheck())}
        >
          <sl-icon slot="prefix" name="plus-lg"></sl-icon>
          Add a pre-check
        </sl-button>
      `;
    }
    const kinds = new Set(precheck.applies_to || ['schedule']);
    return html`
      <p class="lead">
        Before a run starts, these checks read the tracker. When none of them
        finds work the run is recorded as Skipped and no agent starts.
      </p>
      <fieldset>
        <legend>Applies to</legend>
        <div class="kinds">
          ${PRECHECK_TRIGGER_KINDS.map(
            (kind) =>
              html`<sl-checkbox
                data-applies-to=${kind}
                ?checked=${kinds.has(kind)}
                @sl-change=${(event: Event) =>
                  this.toggleKind(
                    kind,
                    (event.target as HTMLInputElement).checked
                  )}
                >${PRECHECK_TRIGGER_KIND_LABELS[kind]}</sl-checkbox
              >`
          )}
        </div>
      </fieldset>
      <div class="grid">
        <sl-radio-group
          label="Run when"
          data-field="run_if"
          .value=${precheck.run_if || 'any'}
          @sl-change=${(event: Event) =>
            this.patch({
              run_if: (event.target as HTMLInputElement).value as 'any' | 'all',
            })}
        >
          <sl-radio value="any">Any check matches</sl-radio>
          <sl-radio value="all">Every check matches</sl-radio>
        </sl-radio-group>
        <sl-select
          label="If the pre-check cannot read the tracker"
          data-field="on_error"
          .value=${precheck.on_error || 'fail'}
          @sl-change=${(event: Event) =>
            this.patch({
              on_error: (event.target as HTMLSelectElement).value as
                'fail' | 'run',
            })}
        >
          <sl-option value="fail">Fail the run</sl-option>
          <sl-option value="run">Run anyway</sl-option>
        </sl-select>
        <sl-input
          type="number"
          min="1"
          label="Run anyway after (hours)"
          help-text="Without a real run for this long, the next one runs. Blank: never."
          data-field="max_skip_hours"
          .value=${
            precheck.max_skip_hours === undefined ||
            precheck.max_skip_hours === null
              ? ''
              : String(precheck.max_skip_hours)
          }
          @sl-change=${(event: Event) => {
            const raw = (event.target as HTMLInputElement).value.trim();
            const value = Number(raw);
            this.patch({
              max_skip_hours:
                raw === '' || !Number.isFinite(value) ? undefined : value,
            });
          }}
        ></sl-input>
      </div>
      <sl-checkbox
        data-field="skip_unchanged"
        ?checked=${Boolean(precheck.skip_unchanged)}
        @sl-change=${(event: Event) =>
          this.patch({
            skip_unchanged: (event.target as HTMLInputElement).checked,
          })}
        >Skip when the matched items are the same as the last successful
        run</sl-checkbox
      >
      <div class="governor">
        <sl-switch
          data-field="governor"
          ?checked=${precheck.governor === 'obey'}
          @sl-change=${(event: Event) =>
            this.patch({
              governor: (event.target as HTMLInputElement).checked
                ? 'obey'
                : 'exempt',
            })}
          >Obey the account governor</sl-switch
        >
        <p class="hint" data-governor-note>
          While a governor rule matches, this flow is held. Keep repair flows
          (PR shepherd, CI health, review) exempt so they can clear the backlog.
        </p>
      </div>
      ${precheck.checks.map((check, index) => this.renderCheck(check, index))}
      <div class="actions">
        <sl-button
          size="small"
          data-add-check
          ?disabled=${precheck.checks.length >= MAX_PRECHECK_CHECKS}
          @click=${() =>
            this.patch({
              checks: [
                ...precheck.checks,
                newPrecheckCheck('open_pull_requests', precheck.checks),
              ],
            })}
        >
          <sl-icon slot="prefix" name="plus-lg"></sl-icon>
          Add check
        </sl-button>
        <sl-button
          size="small"
          data-evaluate-precheck
          ?disabled=${!this.flowId || this.evaluating}
          @click=${() => void this.evaluate()}
        >
          <sl-icon slot="prefix" name="play"></sl-icon>
          Evaluate now
        </sl-button>
        ${
          this.flowId
            ? nothing
            : html`<span class="hint">Save the flow to evaluate it.</span>`
        }
        <sl-button
          class="remove"
          size="small"
          variant="text"
          data-remove-precheck
          @click=${() => this.emit(null)}
          >Remove pre-check</sl-button
        >
      </div>
      ${this.renderEvaluation()}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'flow-precheck-editor': FlowPrecheckEditor;
  }
}
