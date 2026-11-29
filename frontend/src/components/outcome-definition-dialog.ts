import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { consoleDialogStyles } from '../styles/console-dialog';
import { getAllFlowSummaries, listProjects } from '../api';
import {
  createOutcomeDefinition,
  getOutcomeDefinitionDraft,
  updateOutcomeDefinition,
  type FilterValue,
  type FlowStatus,
  type OutcomeDefinition,
  type OutcomeDefinitionIn,
  type OutcomeMatcher,
} from '../outcomes-api';
import { showToast } from './confirm-dialog';

type MatcherType = OutcomeMatcher['type'];

export const HISTORY_NOTE =
  'History is not counted for argument filters; counting starts now.';
export const ARGUMENT_COUNT_NOTE =
  'History is not counted when counting once per argument; counting starts now.';

const MATCHER_LABELS: Record<MatcherType, string> = {
  tool_call: 'Tool call',
  flow_result: 'Flow run',
  reported: 'Reported by the agent',
};
const FLOW_STATUSES: FlowStatus[] = [
  'SUCCEEDED',
  'FAILED',
  'STOPPED',
  'TIMEOUT',
  'CANCELLED',
];

interface Draft {
  name: string;
  unitLabel: string;
  type: MatcherType;
  serverName: string;
  toolName: string;
  flowId: string;
  statuses: FlowStatus[];
  reportedType: string;
  /** Filter candidates and whether each is applied. */
  candidates: Record<string, FilterValue>;
  checked: string[];
  dedupeKey: string;
  amount: string;
  currency: string;
  projectId: string;
  enabled: boolean;
}

function emptyDraft(): Draft {
  return {
    name: '',
    unitLabel: '',
    type: 'tool_call',
    serverName: '',
    toolName: '',
    flowId: '',
    statuses: ['SUCCEEDED'],
    reportedType: '',
    candidates: {},
    checked: [],
    dedupeKey: 'call',
    amount: '',
    currency: 'USD',
    projectId: '',
    enabled: true,
  };
}

function draftFrom(definition: OutcomeDefinition): Draft {
  const draft = emptyDraft();
  const matcher = definition.matcher;
  const filters =
    matcher.type === 'tool_call'
      ? matcher.argument_filters
      : matcher.type === 'flow_result'
        ? matcher.result_filters
        : {};
  return {
    ...draft,
    name: definition.name,
    unitLabel: definition.unit_label,
    type: matcher.type,
    serverName: matcher.type === 'tool_call' ? (matcher.server_name ?? '') : '',
    toolName: matcher.type === 'tool_call' ? matcher.tool_name : '',
    flowId: matcher.type === 'flow_result' ? matcher.flow_id : '',
    statuses: matcher.type === 'flow_result' ? matcher.statuses : ['SUCCEEDED'],
    reportedType: matcher.type === 'reported' ? matcher.reported_type : '',
    candidates: { ...filters },
    checked: Object.keys(filters),
    dedupeKey: definition.dedupe_key,
    amount: definition.value?.amount ?? '',
    currency: definition.value?.currency ?? 'USD',
    projectId: definition.project_id ?? '',
    enabled: definition.is_enabled,
  };
}

function defaultDedupe(type: MatcherType): string {
  return type === 'tool_call'
    ? 'call'
    : type === 'flow_result'
      ? 'execution'
      : 'reference';
}

/**
 * Define, or change, one outcome: what counts as one unit of delivered work.
 *
 * Opened three ways: from an Activity feed tool row (`auditEventId`, which
 * prefills tool, server and the call's scalar arguments from the draft
 * endpoint and fixes the matcher to a tool call), from Settings to edit
 * (`definition`), or empty to add one. Saving posts or patches, toasts
 * "Counting <unit label>" and emits `outcome-definition-saved` with the
 * stored definition.
 */
@customElement('outcome-definition-dialog')
export class OutcomeDefinitionDialog extends LitElement {
  /** A tool_call audit event to prefill from. */
  @property({ type: String }) auditEventId: string | null = null;
  /** A stored definition to edit. */
  @property({ attribute: false }) definition: OutcomeDefinition | null = null;
  @property({ type: Boolean, reflect: true }) open = false;

  @state() private draft: Draft = emptyDraft();
  @state() private loading = false;
  @state() private saving = false;
  @state() private error = '';
  @state() private flows: { id: string; name: string }[] = [];
  @state() private projects: { id: string; name: string }[] = [];

  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    css`
      form {
        display: grid;
        gap: var(--sl-spacing-medium);
      }
      .pair {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--sl-spacing-small);
      }
      fieldset {
        border: none;
        margin: 0;
        padding: 0;
        display: grid;
        gap: var(--sl-spacing-x-small);
      }
      legend {
        font-size: var(--console-text-body);
        margin-bottom: var(--sl-spacing-2x-small);
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .error {
        color: var(--sl-color-neutral-700);
        font-size: var(--console-text-meta);
      }
      @media (max-width: 640px) {
        .pair {
          grid-template-columns: 1fr;
        }
      }
    `,
  ];

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('open') && this.open) void this.prepare();
  }

  /** Fill the form for the way the dialog was opened. */
  private async prepare(): Promise<void> {
    this.error = '';
    this.draft = this.definition ? draftFrom(this.definition) : emptyDraft();
    void this.loadChoices();
    if (!this.auditEventId || this.definition) return;
    this.loading = true;
    try {
      const prefill = await getOutcomeDefinitionDraft(this.auditEventId);
      this.draft = {
        ...emptyDraft(),
        name: prefill.name,
        unitLabel: prefill.unit_label,
        serverName: prefill.matcher.server_name ?? '',
        toolName: prefill.matcher.tool_name,
        candidates: prefill.candidate_arguments,
        dedupeKey: prefill.dedupe_key,
      };
    } catch (err) {
      this.error = err instanceof Error ? err.message : String(err);
    } finally {
      this.loading = false;
    }
  }

  /** Projects for the scope select and flows for a flow-run matcher. */
  private async loadChoices(): Promise<void> {
    if (this.draft.type === 'flow_result') void this.loadFlows();
    try {
      const projects = await listProjects();
      this.projects = projects.map((p: any) => ({
        id: String(p.id),
        name: String(p.name ?? p.slug ?? p.id),
      }));
    } catch {
      this.projects = [];
    }
  }

  /** Flow names for the flow select, read only when a flow matcher is shown. */
  private async loadFlows(): Promise<void> {
    if (this.flows.length) return;
    try {
      const { flows } = await getAllFlowSummaries();
      this.flows = flows.map((f: any) => ({
        id: String(f.id),
        name: String(f.name ?? f.id),
      }));
    } catch {
      this.flows = [];
    }
  }

  private set<K extends keyof Draft>(key: K, value: Draft[K]): void {
    this.draft = { ...this.draft, [key]: value };
  }

  private setType(type: MatcherType): void {
    this.draft = {
      ...this.draft,
      type,
      dedupeKey: defaultDedupe(type),
      checked: [],
      candidates: {},
    };
    if (type === 'flow_result') void this.loadFlows();
  }

  private toggleFilter(name: string, on: boolean): void {
    const checked = new Set(this.draft.checked);
    if (on) checked.add(name);
    else checked.delete(name);
    this.set('checked', [...checked]);
  }

  /** The request body the API expects. */
  get payload(): OutcomeDefinitionIn {
    const d = this.draft;
    const filters = Object.fromEntries(
      d.checked
        .filter((name) => name in d.candidates)
        .map((name) => [name, d.candidates[name]])
    );
    const matcher: OutcomeMatcher =
      d.type === 'tool_call'
        ? {
            type: 'tool_call',
            server_name: d.serverName.trim() || null,
            tool_name: d.toolName.trim(),
            argument_filters: filters,
          }
        : d.type === 'flow_result'
          ? {
              type: 'flow_result',
              flow_id: d.flowId,
              statuses: d.statuses.length ? d.statuses : ['SUCCEEDED'],
              result_filters: filters,
            }
          : { type: 'reported', reported_type: d.reportedType.trim() };
    return {
      name: d.name.trim(),
      unit_label: d.unitLabel.trim(),
      project_id: d.projectId || null,
      matcher,
      dedupe_key: d.dedupeKey,
      value: d.amount.trim()
        ? { amount: d.amount.trim(), currency: d.currency.trim().toUpperCase() }
        : null,
      is_enabled: d.enabled,
    };
  }

  private async save(event?: Event): Promise<void> {
    event?.preventDefault();
    // Field rules first: the footer button sits outside the form.
    const form = this.renderRoot.querySelector('form');
    if (form && !form.reportValidity()) return;
    this.saving = true;
    this.error = '';
    try {
      const body = this.payload;
      const saved = this.definition
        ? await updateOutcomeDefinition(this.definition.id, body)
        : await createOutcomeDefinition(body);
      showToast(`Counting ${saved.unit_label}`, 'success');
      this.dispatchEvent(
        new CustomEvent('outcome-definition-saved', {
          detail: saved,
          bubbles: true,
          composed: true,
        })
      );
      this.close();
    } catch (err) {
      this.error = err instanceof Error ? err.message : String(err);
    } finally {
      this.saving = false;
    }
  }

  private close(): void {
    this.open = false;
    this.dispatchEvent(
      new CustomEvent('outcome-definition-closed', {
        bubbles: true,
        composed: true,
      })
    );
  }

  private dedupeOptions(): { value: string; label: string }[] {
    const d = this.draft;
    if (d.type === 'reported') {
      return [{ value: 'reference', label: 'Each reference once' }];
    }
    const names = Object.keys(d.candidates);
    if (d.dedupeKey.includes(':')) {
      const name = d.dedupeKey.split(':').slice(1).join(':');
      if (!names.includes(name)) names.push(name);
    }
    const prefix = d.type === 'tool_call' ? 'arg' : 'result';
    return [
      d.type === 'tool_call'
        ? { value: 'call', label: 'Each call' }
        : { value: 'execution', label: 'Each run' },
      ...names.map((name) => ({
        value: `${prefix}:${name}`,
        label: `Once per ${name}`,
      })),
    ];
  }

  private renderMatcher() {
    const d = this.draft;
    if (d.type === 'tool_call') {
      return html`<div class="pair">
        <sl-input
          label="Server"
          name="server"
          help-text="Leave empty for any server"
          .value=${d.serverName}
          @sl-input=${(e: Event) =>
            this.set('serverName', (e.target as HTMLInputElement).value)}
        ></sl-input>
        <sl-input
          label="Tool"
          name="tool"
          required
          .value=${d.toolName}
          @sl-input=${(e: Event) =>
            this.set('toolName', (e.target as HTMLInputElement).value)}
        ></sl-input>
      </div>`;
    }
    if (d.type === 'flow_result') {
      return html`<div class="pair">
        <sl-select
          label="Flow"
          name="flow"
          required
          .value=${d.flowId}
          @sl-change=${(e: Event) =>
            this.set('flowId', String((e.target as HTMLSelectElement).value))}
        >
          ${this.flows.map(
            (flow) => html`<sl-option value=${flow.id}>${flow.name}</sl-option>`
          )}
        </sl-select>
        <sl-select
          label="Run status"
          name="statuses"
          multiple
          .value=${d.statuses}
          @sl-change=${(e: Event) =>
            this.set('statuses', [
              ...((e.target as unknown as { value: string[] }).value ?? []),
            ] as FlowStatus[])}
        >
          ${FLOW_STATUSES.map(
            (status) =>
              html`<sl-option value=${status}
                >${status.charAt(0)}${status.slice(1).toLowerCase()}</sl-option
              >`
          )}
        </sl-select>
      </div>`;
    }
    return html`<sl-input
      label="Reported type"
      name="reported-type"
      required
      pattern="^[a-z0-9_]{1,64}$"
      help-text="Agents pass this as type to report_outcome, e.g. ticket_resolved"
      .value=${d.reportedType}
      @sl-input=${(e: Event) =>
        this.set('reportedType', (e.target as HTMLInputElement).value)}
    ></sl-input>`;
  }

  private renderFilters() {
    const d = this.draft;
    const names = Object.keys(d.candidates);
    if (d.type === 'reported' || names.length === 0) return nothing;
    return html`<fieldset data-testid="argument-filters">
      <legend>
        Only count ${d.type === 'tool_call' ? 'calls' : 'runs'} where
      </legend>
      ${names.map(
        (name) =>
          html`<sl-checkbox
            data-name=${name}
            ?checked=${d.checked.includes(name)}
            @sl-change=${(e: Event) =>
              this.toggleFilter(name, (e.target as HTMLInputElement).checked)}
            >${name} = ${String(d.candidates[name])}</sl-checkbox
          >`
      )}
    </fieldset>`;
  }

  /** Neither filters nor a per-argument count can be applied to history. */
  private renderHistoryNote() {
    const d = this.draft;
    if (d.type !== 'tool_call') return nothing;
    const note =
      d.checked.length > 0
        ? HISTORY_NOTE
        : d.dedupeKey.startsWith('arg:')
          ? ARGUMENT_COUNT_NOTE
          : null;
    return note
      ? html`<div class="meta" data-testid="history-note">${note}</div>`
      : nothing;
  }

  private renderForm() {
    const d = this.draft;
    const fromFeed = Boolean(this.auditEventId) && !this.definition;
    return html`<form @submit=${(e: Event) => this.save(e)}>
      <div class="pair">
        <sl-input
          label="Name"
          name="name"
          required
          maxlength="120"
          .value=${d.name}
          @sl-input=${(e: Event) =>
            this.set('name', (e.target as HTMLInputElement).value)}
        ></sl-input>
        <sl-input
          label="Unit label"
          name="unit-label"
          required
          maxlength="40"
          help-text='Printed after the count, e.g. "tickets resolved"'
          .value=${d.unitLabel}
          @sl-input=${(e: Event) =>
            this.set('unitLabel', (e.target as HTMLInputElement).value)}
        ></sl-input>
      </div>
      <sl-select
        label="Counts"
        name="matcher-type"
        .value=${d.type}
        ?disabled=${fromFeed}
        @sl-change=${(e: Event) =>
          this.setType(
            String((e.target as HTMLSelectElement).value) as MatcherType
          )}
      >
        ${(Object.keys(MATCHER_LABELS) as MatcherType[]).map(
          (type) =>
            html`<sl-option value=${type}>${MATCHER_LABELS[type]}</sl-option>`
        )}
      </sl-select>
      ${this.renderMatcher()} ${this.renderFilters()}
      <sl-select
        label="Count"
        name="dedupe-key"
        .value=${d.dedupeKey}
        @sl-change=${(e: Event) =>
          this.set('dedupeKey', String((e.target as HTMLSelectElement).value))}
      >
        ${this.dedupeOptions().map(
          (option) =>
            html`<sl-option value=${option.value}>${option.label}</sl-option>`
        )}
      </sl-select>
      ${this.renderHistoryNote()}
      <div class="pair">
        <sl-input
          label="Value per outcome"
          name="amount"
          inputmode="decimal"
          help-text="Optional"
          .value=${d.amount}
          @sl-input=${(e: Event) =>
            this.set('amount', (e.target as HTMLInputElement).value)}
        ></sl-input>
        <sl-input
          label="Currency"
          name="currency"
          maxlength="3"
          .value=${d.currency}
          @sl-input=${(e: Event) =>
            this.set('currency', (e.target as HTMLInputElement).value)}
        ></sl-input>
      </div>
      ${
        this.projects.length
          ? html`<sl-select
              label="Project"
              name="project"
              clearable
              placeholder="Whole account"
              .value=${d.projectId}
              @sl-change=${(e: Event) =>
                this.set(
                  'projectId',
                  String((e.target as HTMLSelectElement).value || '')
                )}
            >
              ${this.projects.map(
                (project) =>
                  html`<sl-option value=${project.id}
                    >${project.name}</sl-option
                  >`
              )}
            </sl-select>`
          : nothing
      }
      <sl-switch
        name="enabled"
        ?checked=${d.enabled}
        @sl-change=${(e: Event) =>
          this.set('enabled', (e.target as HTMLInputElement).checked)}
        >Count from now on</sl-switch
      >
      ${
        this.error
          ? html`<div class="error" role="alert">${this.error}</div>`
          : nothing
      }
    </form>`;
  }

  render() {
    return html`<sl-dialog
      label=${this.definition ? 'Edit outcome' : 'Count this as work'}
      ?open=${this.open}
      @sl-request-close=${(e: CustomEvent) => {
        if (e.target === e.currentTarget) this.close();
      }}
    >
      ${
        this.loading
          ? html`<div class="meta">Reading the tool call…</div>`
          : this.renderForm()
      }
      <sl-button slot="footer" variant="default" @click=${() => this.close()}
        >Cancel</sl-button
      >
      <sl-button
        slot="footer"
        variant="primary"
        ?loading=${this.saving}
        ?disabled=${this.loading}
        @click=${() => this.save()}
        >Save</sl-button
      >
    </sl-dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'outcome-definition-dialog': OutcomeDefinitionDialog;
  }
}
