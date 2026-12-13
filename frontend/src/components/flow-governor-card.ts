import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';

import {
  GovernorRevisionConflictError,
  evaluateFlowGovernor,
  getFlowGovernor,
  updateFlowGovernor,
} from '../flow-governor-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatLocalDateTime } from '../utils/date';
import {
  GOVERNOR_RULE_TYPE_LABELS,
  GOVERNOR_RULE_TYPES,
  MAX_GOVERNOR_MIN_COUNT,
  MAX_GOVERNOR_RULES,
  changeGovernorRuleType,
  governorDraftError,
  governorDraftOf,
  governorHeldLine,
  newGovernorRule,
  type GovernorEvaluation,
  type GovernorPolicy,
  type GovernorRule,
  type GovernorRuleType,
} from '../utils/flow-governor';
import { parseNameList } from '../utils/flow-precheck';

function flowHref(flowId: string): string {
  return `/console/flows/${encodeURIComponent(flowId)}`;
}

/**
 * The Governor card (#2542): the account-wide policy that holds every flow
 * whose pre-check obeys it while a rule matches.
 *
 * The card loads the policy and edits a draft of it: the switch, up to
 * eight rules (a type and that type's fields), and after how many hours a
 * hold is raised on the Attention page. Save sends the revision the draft
 * was made against; a 412 means somebody else saved first, and the card
 * says to reload instead of overwriting their change. "Evaluate now" sends
 * the draft to the dry-run endpoint and lists which flows it would hold;
 * nothing is recorded.
 */
@customElement('flow-governor-card')
export class FlowGovernorCard extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      sl-card {
        width: 100%;
      }
      h2 {
        margin: 0 0 var(--sl-spacing-x-small);
        font-size: var(--sl-font-size-large);
      }
      .lead,
      .hint,
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .lead {
        margin: 0 0 var(--sl-spacing-medium);
      }
      .grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(12rem, 1fr));
        gap: var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-medium);
      }
      .rule {
        border-top: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-medium) 0;
      }
      .rule-head {
        display: grid;
        grid-template-columns: minmax(10rem, 1fr) minmax(12rem, 1fr) auto;
        gap: var(--sl-spacing-medium);
        align-items: start;
        margin-bottom: var(--sl-spacing-medium);
      }
      .rule-head sl-icon-button {
        margin-top: 1.75rem;
      }
      .checkboxes {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small) var(--sl-spacing-large);
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
        padding-top: var(--sl-spacing-medium);
      }
      .actions .save {
        margin-left: auto;
      }
      .error {
        color: var(--sl-color-danger-700);
        font-size: var(--console-text-meta);
        margin: var(--sl-spacing-small) 0 0;
      }
      .list {
        list-style: none;
        margin: var(--sl-spacing-small) 0 0;
        padding: 0;
      }
      .list li {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) 0;
        border-top: 1px solid var(--console-hairline);
      }
      .list a {
        color: inherit;
        font-weight: 600;
      }
      h3 {
        margin: var(--sl-spacing-large) 0 0;
        font-size: var(--sl-font-size-medium);
      }
      .switch-row {
        margin-bottom: var(--sl-spacing-medium);
      }
    `,
  ];

  /** False when the viewer lacks `edit_flows`: the card is read-only. */
  @property({ type: Boolean, attribute: 'can-edit' })
  canEdit = true;

  @state() private policy: GovernorPolicy | null = null;
  @state() private draft: GovernorPolicy | null = null;
  @state() private loadError = '';
  @state() private saving = false;
  @state() private saveError = '';
  @state() private conflict = false;
  @state() private saved = false;
  @state() private evaluating = false;
  @state() private evaluation: GovernorEvaluation | null = null;
  @state() private evaluationError = '';

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  /** (Re)reads the policy and drops the draft. */
  async load(): Promise<void> {
    this.loadError = '';
    this.conflict = false;
    this.saveError = '';
    try {
      const policy = await getFlowGovernor();
      this.policy = policy;
      this.draft = structuredClone(policy);
    } catch (error) {
      this.loadError =
        error instanceof Error ? error.message : 'Could not load the governor';
    }
  }

  private change(patch: Partial<GovernorPolicy>): void {
    if (!this.draft) return;
    this.draft = { ...this.draft, ...patch };
    this.saved = false;
    this.saveError = '';
    this.evaluation = null;
    this.evaluationError = '';
  }

  private updateRule(index: number, rule: GovernorRule): void {
    if (!this.draft) return;
    const rules = [...this.draft.rules];
    rules[index] = rule;
    this.change({ rules });
  }

  private setField(index: number, key: string, value: unknown): void {
    if (!this.draft) return;
    const rule = { ...this.draft.rules[index] };
    if (value === undefined) delete rule[key];
    else rule[key] = value;
    this.updateRule(index, rule);
  }

  private async save(): Promise<void> {
    if (!this.draft || !this.policy) return;
    const draft = governorDraftOf(this.draft);
    const problem = governorDraftError(draft);
    if (problem) {
      this.saveError = problem;
      return;
    }
    this.saving = true;
    this.saveError = '';
    this.conflict = false;
    try {
      const saved = await updateFlowGovernor(draft, {
        revision: this.policy.revision,
      });
      this.policy = saved;
      this.draft = structuredClone(saved);
      this.saved = true;
    } catch (error) {
      if (error instanceof GovernorRevisionConflictError) {
        this.conflict = true;
      }
      this.saveError =
        error instanceof Error ? error.message : 'Could not save the governor';
    } finally {
      this.saving = false;
    }
  }

  private async evaluate(): Promise<void> {
    if (!this.draft) return;
    const draft = governorDraftOf(this.draft);
    const problem = governorDraftError(draft);
    if (problem) {
      this.evaluationError = problem;
      this.evaluation = null;
      return;
    }
    this.evaluating = true;
    this.evaluationError = '';
    this.evaluation = null;
    try {
      this.evaluation = await evaluateFlowGovernor({ policy: draft });
    } catch (error) {
      this.evaluationError =
        error instanceof Error
          ? error.message
          : 'Could not evaluate the governor';
    } finally {
      this.evaluating = false;
    }
  }

  private numberField(
    index: number,
    key: string,
    label: string,
    help: string,
    options: { min?: number; max?: number } = {}
  ) {
    const current = this.draft!.rules[index][key];
    return html`<sl-input
      type="number"
      label=${label}
      help-text=${help}
      data-field=${key}
      min=${options.min ?? nothing}
      max=${options.max ?? nothing}
      ?disabled=${!this.canEdit}
      .value=${current === undefined || current === null ? '' : String(current)}
      @sl-change=${(event: Event) => {
        const raw = (event.target as HTMLInputElement).value.trim();
        const parsed = parseInt(raw, 10);
        this.setField(
          index,
          key,
          raw === '' || !Number.isFinite(parsed) ? null : parsed
        );
      }}
    ></sl-input>`;
  }

  private renderTypeFields(rule: GovernorRule, index: number) {
    switch (rule.type) {
      case 'default_branch_ci':
        return html`<div class="grid">
            <sl-select
              label="Holds when CI is"
              data-field="state"
              ?disabled=${!this.canEdit}
              .value=${String(rule.state ?? 'failing')}
              @sl-change=${(event: Event) =>
                this.setField(
                  index,
                  'state',
                  (event.target as HTMLSelectElement).value
                )}
            >
              <sl-option value="failing">Failing</sl-option>
              <sl-option value="passing">Passing</sl-option>
            </sl-select>
          </div>
          <sl-checkbox
            data-field="required_only"
            ?disabled=${!this.canEdit}
            ?checked=${rule.required_only !== false}
            @sl-change=${(event: Event) =>
              this.setField(
                index,
                'required_only',
                (event.target as HTMLInputElement).checked
              )}
            >Only required checks</sl-checkbox
          >`;
      case 'open_pull_requests': {
        const authors = (rule.authors as {
          include?: string[];
          exclude?: string[];
        }) || { include: [], exclude: [] };
        const setAuthors = (key: 'include' | 'exclude', value: string) =>
          this.setField(index, 'authors', {
            include: authors.include || [],
            exclude: authors.exclude || [],
            [key]: parseNameList(value),
          });
        return html`<div class="grid">
            <sl-input
              label="Authors"
              help-text="Comma-separated logins. Blank: every author."
              data-field="authors.include"
              ?disabled=${!this.canEdit}
              .value=${(authors.include || []).join(', ')}
              @sl-change=${(event: Event) =>
                setAuthors('include', (event.target as HTMLInputElement).value)}
            ></sl-input>
            <sl-input
              label="Leave out authors"
              help-text="Comma-separated logins."
              data-field="authors.exclude"
              ?disabled=${!this.canEdit}
              .value=${(authors.exclude || []).join(', ')}
              @sl-change=${(event: Event) =>
                setAuthors('exclude', (event.target as HTMLInputElement).value)}
            ></sl-input>
            ${this.numberField(
              index,
              'min_count',
              'Hold at',
              `Open pull requests, 1 to ${MAX_GOVERNOR_MIN_COUNT}.`,
              { min: 1, max: MAX_GOVERNOR_MIN_COUNT }
            )}
          </div>
          <sl-checkbox
            data-field="include_drafts"
            ?disabled=${!this.canEdit}
            ?checked=${Boolean(rule.include_drafts)}
            @sl-change=${(event: Event) =>
              this.setField(
                index,
                'include_drafts',
                (event.target as HTMLInputElement).checked
              )}
            >Count drafts</sl-checkbox
          >`;
      }
      case 'ci_queue':
        return html`<div class="grid">
          ${this.numberField(
            index,
            'max_queued',
            'Hold at queued runs',
            'Blank: no limit on the count.',
            { min: 1 }
          )}
          ${this.numberField(
            index,
            'max_oldest_minutes',
            'Hold when the oldest waits (minutes)',
            'Blank: no limit on the wait.',
            { min: 1 }
          )}
          <sl-input
            label="Workflows"
            help-text="Comma-separated names. Blank: every workflow."
            data-field="workflows"
            ?disabled=${!this.canEdit}
            .value=${((rule.workflows as string[]) || []).join(', ')}
            @sl-change=${(event: Event) =>
              this.setField(
                index,
                'workflows',
                parseNameList((event.target as HTMLInputElement).value)
              )}
          ></sl-input>
        </div>`;
      default:
        return html`<p class="hint">
          This rule type is not editable here; it is kept as saved.
        </p>`;
    }
  }

  private renderRule(rule: GovernorRule, index: number) {
    return html`<div class="rule" data-governor-rule=${rule.id}>
      <div class="rule-head">
        <sl-input
          label="Rule name"
          data-field="id"
          ?disabled=${!this.canEdit}
          .value=${rule.id}
          @sl-change=${(event: Event) =>
            this.updateRule(index, {
              ...rule,
              id: (event.target as HTMLInputElement).value.trim(),
            })}
        ></sl-input>
        <sl-select
          label="Holds when"
          data-field="type"
          ?disabled=${!this.canEdit}
          .value=${rule.type}
          @sl-change=${(event: Event) => {
            const type = (event.target as HTMLSelectElement)
              .value as GovernorRuleType;
            if (type !== rule.type) {
              this.updateRule(index, changeGovernorRuleType(rule, type));
            }
          }}
        >
          ${GOVERNOR_RULE_TYPES.map(
            (type) =>
              html`<sl-option value=${type}
                >${GOVERNOR_RULE_TYPE_LABELS[type]}</sl-option
              >`
          )}
        </sl-select>
        <sl-icon-button
          name="trash"
          label=${`Remove rule ${rule.id}`}
          data-remove-rule
          ?disabled=${!this.canEdit}
          @click=${() =>
            this.change({
              rules: this.draft!.rules.filter((_, i) => i !== index),
            })}
        ></sl-icon-button>
      </div>
      ${this.renderTypeFields(rule, index)}
    </div>`;
  }

  private renderHolds() {
    const holds = this.policy?.active_holds || [];
    if (!holds.length) {
      return html`<p class="meta" data-governor-no-holds>
        No flow is held right now.
      </p>`;
    }
    return html`<ul class="list" data-governor-holds>
      ${holds.map(
        (hold) =>
          html`<li data-governor-hold=${hold.flow_id}>
            <a href=${flowHref(hold.flow_id)}
              >${hold.flow_name || 'Unnamed flow'}</a
            >
            <span
              class="meta"
              title=${hold.held_since ? formatLocalDateTime(hold.held_since) : ''}
              >${governorHeldLine({
                governor: hold.governor || { held_by: hold.held_by },
                since: hold.held_since,
              })}</span
            >
          </li>`
      )}
    </ul>`;
  }

  private renderEvaluation() {
    if (this.evaluating) {
      return html`<p class="meta" data-governor-evaluating>
        <sl-spinner></sl-spinner> Reading the trackers...
      </p>`;
    }
    if (this.evaluationError) {
      return html`<p class="error" role="alert" data-governor-evaluate-error>
        ${this.evaluationError}
      </p>`;
    }
    if (!this.evaluation) return nothing;
    const flows = this.evaluation.flows;
    const held = flows.filter((flow) => flow.action === 'held');
    const errors = flows.filter((flow) => flow.action === 'error');
    return html`<div data-governor-evaluation>
      <h3>Evaluated now</h3>
      <p class="meta">
        ${
          flows.length
            ? `${held.length} of ${flows.length} obeying ${flows.length === 1 ? 'flow' : 'flows'} would be held.`
            : 'No flow obeys the governor yet. Switch it on in a flow’s pre-check.'
        }
      </p>
      ${
        this.evaluation.truncated
          ? html`<p class="meta" data-governor-evaluation-truncated>
              Only the first ${flows.length} obeying flows were evaluated.
              Evaluate another flow from its pre-check section.
            </p>`
          : nothing
      }
      ${
        held.length || errors.length
          ? html`<ul class="list">
              ${[...held, ...errors].map(
                (flow) =>
                  html`<li data-governor-evaluated=${flow.flow_id}>
                    <a href=${flowHref(flow.flow_id)}
                      >${flow.flow_name || 'Unnamed flow'}</a
                    >
                    ${
                      flow.action === 'error'
                        ? html`<sl-badge
                            class="chip solid"
                            pill
                            variant="danger"
                            >Could not read</sl-badge
                          >`
                        : html`<sl-badge class="chip" pill variant="neutral"
                            >Would hold</sl-badge
                          >`
                    }
                    <span class="meta"
                      >${
                        flow.action === 'error'
                          ? flow.error_message || flow.summary || ''
                          : flow.summary ||
                            `Held by ${flow.held_by || 'a rule'}`
                      }</span
                    >
                  </li>`
              )}
            </ul>`
          : nothing
      }
    </div>`;
  }

  private renderBody() {
    const draft = this.draft!;
    const hours = draft.escalate_after_hours;
    return html`
      <div class="switch-row">
        <sl-switch
          data-field="enabled"
          ?disabled=${!this.canEdit}
          ?checked=${draft.enabled}
          @sl-change=${(event: Event) =>
            this.change({
              enabled: (event.target as HTMLInputElement).checked,
            })}
          >Hold obeying flows while a rule matches</sl-switch
        >
      </div>
      ${draft.rules.map((rule, index) => this.renderRule(rule, index))}
      <div class="grid">
        <sl-input
          type="number"
          min="1"
          label="Raise on Attention after (hours)"
          help-text="A hold older than this shows on the Attention page. Blank: never."
          data-field="escalate_after_hours"
          ?disabled=${!this.canEdit}
          .value=${hours === null || hours === undefined ? '' : String(hours)}
          @sl-change=${(event: Event) => {
            const raw = (event.target as HTMLInputElement).value.trim();
            const parsed = parseInt(raw, 10);
            this.change({
              escalate_after_hours:
                raw === '' || !Number.isFinite(parsed) ? null : parsed,
            });
          }}
        ></sl-input>
      </div>
      <div class="actions">
        <sl-button
          size="small"
          data-add-rule
          ?disabled=${!this.canEdit || draft.rules.length >= MAX_GOVERNOR_RULES}
          @click=${() =>
            this.change({
              rules: [
                ...draft.rules,
                newGovernorRule('open_pull_requests', draft.rules),
              ],
            })}
        >
          <sl-icon slot="prefix" name="plus-lg"></sl-icon>
          Add rule
        </sl-button>
        <sl-button
          size="small"
          data-evaluate-governor
          ?disabled=${this.evaluating}
          @click=${() => void this.evaluate()}
        >
          <sl-icon slot="prefix" name="play"></sl-icon>
          Evaluate now
        </sl-button>
        ${this.saved ? html`<span class="meta" data-governor-saved>Saved.</span>` : nothing}
        <sl-button
          class="save"
          size="small"
          variant="primary"
          data-save-governor
          ?disabled=${!this.canEdit || this.saving}
          ?loading=${this.saving}
          @click=${() => void this.save()}
          >Save</sl-button
        >
      </div>
      ${
        this.saveError
          ? html`<p class="error" role="alert" data-governor-save-error>
              ${this.saveError}
              ${
                this.conflict
                  ? html`<sl-button
                      size="small"
                      variant="text"
                      data-reload-governor
                      @click=${() => void this.load()}
                      >Reload</sl-button
                    >`
                  : nothing
              }
            </p>`
          : nothing
      }
      ${this.renderEvaluation()}
      <h3>Held now</h3>
      ${this.renderHolds()}
    `;
  }

  render() {
    return html`<sl-card data-governor-card>
      <h2>Governor</h2>
      <p class="lead">
        One account-wide limit for flows that open work. While a rule matches,
        every flow whose pre-check obeys the governor is held and its runs are
        recorded as Skipped. Repair flows stay exempt.
      </p>
      ${
        this.loadError
          ? html`<p class="error" role="alert" data-governor-load-error>
              ${this.loadError}
            </p>`
          : this.draft
            ? this.renderBody()
            : html`<p class="meta"><sl-spinner></sl-spinner> Loading...</p>`
      }
    </sl-card>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'flow-governor-card': FlowGovernorCard;
  }
}
