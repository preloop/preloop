import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { SetInput } from '../services/tool-sets';
import consoleStyles from '../styles/console-styles.css?inline';

export type PreviewSubjectKind = 'member' | 'agent' | 'client' | 'invitee';

export interface PlannedAccess {
  tool_set_id?: string | null;
  no_tools?: boolean;
  team_ids?: string[];
}

/** A member id, an agent id, or `<member id>:<client id>` for a client. */
export interface PreviewSubject {
  kind: PreviewSubjectKind;
  id: string;
}

export type PreviewOutcome =
  'allowed' | 'approval_required' | 'blocked' | 'indeterminate';

export interface PreviewStage {
  key: string;
  label: string;
  outcome: 'pass' | 'approval' | 'block' | 'unknown';
  detail: string;
}

export interface PreviewAssignment {
  source: 'member' | 'team' | 'agent' | 'client';
  label: string;
  tool_set_id: string;
  tool_set_name: string;
  inherited: boolean;
  proposed: boolean;
}

export interface EffectiveAccess {
  outcome: PreviewOutcome;
  scope: 'saved' | 'proposed';
  controlling: PreviewStage | null;
  stages: PreviewStage[];
  assignments: PreviewAssignment[];
  credential: {
    preloop?: string;
    upstream?: { mode: string; auth_type: string };
  };
  approval_route: {
    workflow_id: string | null;
    workflow_name: string | null;
  } | null;
  unknowns: string[];
}

interface Choice {
  kind: string;
  id: string;
  name: string;
  detail: string;
}

/** One sample value as typed; kept local until the person tests the call. */
interface SampleValue {
  name: string;
  value: string;
}

/** The four outcome words, in the runtime's priority order. */
export const OUTCOME_WORD: Record<PreviewOutcome, string> = {
  blocked: 'Refused',
  indeterminate: 'Cannot tell yet',
  approval_required: 'Held',
  allowed: 'Allowed',
};

const STAGE_WORD: Record<PreviewStage['outcome'], string> = {
  pass: 'Lets it through',
  approval: 'Holds it for a decision',
  block: 'Refuses it',
  unknown: 'Cannot tell',
};

/**
 * Turn typed sample values into call arguments. Numbers, true, false, null
 * and JSON objects or lists are read as such; anything else stays text, so
 * nobody has to write JSON to try a call.
 */
export function sampleArguments(
  values: readonly SampleValue[]
): Record<string, unknown> {
  const args: Record<string, unknown> = {};
  for (const { name, value } of values) {
    const key = name.trim();
    if (!key) continue;
    const text = value.trim();
    let parsed: unknown = value;
    if (/^(-?\d+(\.\d+)?|true|false|null)$/.test(text) || /^[[{]/.test(text)) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = value;
      }
    }
    args[key] = parsed;
  }
  return args;
}

/** `issue_refund` reads "Issue refund"; a server adds "on Payments". */
export function callPhrase(tool: string, server = ''): string {
  const words = tool.replace(/[_-]+/g, ' ').trim();
  const phrase = words.charAt(0).toUpperCase() + words.slice(1);
  return server ? `${phrase} on ${server}` : phrase;
}

/** Whose provider sign-in a call would use, in plain words. */
export function signInPhrase(result: EffectiveAccess): string {
  const upstream = result.credential.upstream;
  switch (upstream?.mode) {
    case 'member':
      return 'It uses the caller’s own sign-in.';
    case 'owner':
      return 'It uses the agent owner’s sign-in.';
    case 'service':
      return 'It uses a dedicated service connection.';
    case 'shared':
      return 'It uses the server’s shared connection.';
    case 'pending_signin':
      return 'It needs the caller to sign in first.';
    default:
      return upstream?.auth_type && upstream.auth_type !== 'none'
        ? 'No provider sign-in is set up yet.'
        : 'No provider sign-in is used.';
  }
}

function sentence(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return '';
  return /[.!?]$/.test(trimmed) ? trimmed : `${trimmed}.`;
}

/** Who would be asked about a held call. Only a known workflow is named. */
export function reviewerPhrase(result: EffectiveAccess): string {
  if (result.outcome !== 'approval_required') return 'No one would be asked.';
  const name = result.approval_route?.workflow_name;
  return name
    ? `${name} would be asked.`
    : 'The account’s default approval route would be asked.';
}

/**
 * One sentence per call, outcome first: what decides it, whose sign-in it
 * uses and who would be asked. The outcome word itself is the chip.
 */
export function outcomeSentence(result: EffectiveAccess): string {
  const deciding = result.controlling?.detail ?? '';
  switch (result.outcome) {
    case 'allowed':
      return [signInPhrase(result), reviewerPhrase(result)].join(' ');
    case 'approval_required':
      return [sentence(deciding), signInPhrase(result), reviewerPhrase(result)]
        .filter(Boolean)
        .join(' ');
    case 'blocked':
      return sentence(deciding) || 'A check refuses it before it runs.';
    default:
      return (
        sentence(deciding) ||
        sentence(result.unknowns[0] ?? '') ||
        'There is not enough to decide yet.'
      );
  }
}

/**
 * Test a call: predicts what the runtime would decide for one caller and one
 * tool, without calling the tool, saving anything or starting an approval.
 *
 * Hosts set `.subject` (and `.subjectName`) for the person, agent or client
 * the host grants access to; without it the block offers a "Who" picker.
 * With `.toolId` as well the result follows the host's draft and refreshes
 * whenever `subject`, `toolId`, `toolSetId`, `arguments`, `proposed` or
 * `assign` change. Without `.toolId` the person picks a tool and sample
 * values. Set `collapsed` to start as a single secondary "Test a call"
 * button so the host keeps its own primary.
 *
 * Any change to an input clears the previous result at once and ignores
 * replies to earlier requests, so an outdated answer is never shown.
 */
@customElement('effective-access-preview')
export class EffectiveAccessPreview extends LitElement {
  @property({ attribute: false }) subject: PreviewSubject | null = null;
  @property({ attribute: false }) invitee: PlannedAccess | null = null;
  /** A key review must never fall back to selecting another caller. */
  @property({ attribute: false }) fixedCaller = false;
  /** Display name of `subject`, used in the heading. */
  @property({ attribute: false }) subjectName = '';
  @property({ attribute: false }) toolSetId = '';
  @property({ attribute: false }) toolId = '';
  /** Display name of `toolId`, used in the sentence. */
  @property({ attribute: false }) toolName = '';
  @property({ attribute: false }) arguments: Record<string, unknown> = {};
  /** Unsaved settings for `toolSetId`; validated by the server like a save. */
  @property({ attribute: false }) proposed: SetInput | null = null;
  /** Preview the subject as directly assigned to `toolSetId`. */
  @property({ attribute: false }) assign = false;
  /** Start closed behind a secondary "Test a call" button. */
  @property({ type: Boolean, reflect: true }) collapsed = false;

  @state() private open = false;
  @state() private result: EffectiveAccess | null = null;
  @state() private error = '';
  @state() private noAccess = false;
  @state() private loading = false;
  @state() private choices: { subjects: Choice[]; tools: Choice[] } | null =
    null;
  @state() private pickedSubject = '';
  @state() private pickedTool = '';
  @state() private values: SampleValue[] = [];
  private lastRun: (() => void) | null = null;

  private request = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        overflow-wrap: anywhere;
        font-size: var(--console-text-body, 0.875rem);
      }
      form {
        display: grid;
        gap: 0.75rem;
        grid-template-columns: repeat(auto-fit, minmax(min(14rem, 100%), 1fr));
        align-items: start;
        margin-block-end: 0.75rem;
      }
      label,
      .field {
        display: grid;
        gap: 0.25rem;
        align-content: start;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
      select,
      input {
        min-width: 0;
        min-height: 2.25rem;
        box-sizing: border-box;
        font: inherit;
        font-size: var(--console-text-body, 0.875rem);
        color: var(--console-text-color, inherit);
        background: transparent;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium, 4px);
        padding: 0.375rem 0.5rem;
      }
      .values {
        grid-column: 1 / -1;
        display: grid;
        gap: 0.5rem;
      }
      .value-row {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) auto;
        gap: 0.5rem;
        align-items: center;
      }
      .actions {
        grid-column: 1 / -1;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.5rem 1rem;
      }
      .meta,
      .scope {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
      .result {
        display: grid;
        gap: 0.5rem;
        padding-block: 0.75rem;
        border-top: 1px solid var(--console-hairline);
      }
      .headline {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 0.25rem 0.5rem;
        margin: 0;
      }
      .headline sl-badge {
        align-self: center;
      }
      details summary {
        cursor: pointer;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
      dl {
        display: grid;
        grid-template-columns: max-content 1fr;
        gap: 0.25rem 1rem;
        margin: 0.5rem 0 0;
      }
      dt {
        color: var(--console-meta-color);
      }
      dd {
        margin: 0;
      }
      ol,
      ul {
        margin: 0;
        padding-inline-start: 1.25rem;
      }
      @media (max-width: 767px) {
        dl {
          grid-template-columns: 1fr;
        }
        dd {
          margin-block-end: 0.25rem;
        }
        .value-row {
          grid-template-columns: 1fr;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        select,
        input,
        sl-button::part(base) {
          min-height: 44px;
        }
      }
    `,
  ];

  /** Preselect a subject in the picker and open the block. */
  chooseSubject(subject: PreviewSubject): void {
    this.pickedSubject = `${subject.kind}|${subject.id}`;
    this.open = true;
    this.invalidate();
    void this.ensureChoices();
  }

  /** Whether the host drives the whole call (subject and tool). */
  private get composed(): boolean {
    return !!this.subject && !!this.toolId;
  }

  private get expanded(): boolean {
    return !this.collapsed || this.open;
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (!this.composed && this.expanded) void this.ensureChoices();
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    const inputs = [
      'subject',
      'invitee',
      'fixedCaller',
      'toolId',
      'toolSetId',
      'arguments',
      'proposed',
      'assign',
    ] as const;
    // Clear before rendering so an answer for an older draft never shows.
    if (inputs.some((key) => changed.has(key))) this.invalidate();
  }

  protected updated(changed: PropertyValues<this>): void {
    // Hosts lay the open block out at full width.
    this.toggleAttribute('open', this.expanded);
    const inputs = [
      'subject',
      'invitee',
      'fixedCaller',
      'toolId',
      'toolSetId',
      'arguments',
      'proposed',
      'assign',
    ] as const;
    if (!this.composed && this.expanded && changed.get('toolId')) {
      void this.ensureChoices();
    }
    if (this.composed && this.expanded && inputs.some((k) => changed.has(k))) {
      this.testComposed();
    }
  }

  /** Drop the shown result and any reply still on its way. */
  private invalidate(): void {
    this.request++;
    this.lastRun = null;
    this.result = null;
    this.loading = false;
    if (!this.noAccess) this.error = '';
  }

  private testComposed(): void {
    void this.run(this.subject!, this.toolId, this.arguments);
  }

  private async ensureChoices(): Promise<void> {
    if (this.choices || this.noAccess) return;
    this.error = '';
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/effective-access/choices`
      );
      if (response.status === 401 || response.status === 403) {
        this.noAccess = true;
        return;
      }
      if (!response.ok) throw new Error();
      this.choices = await response.json();
      this.error = '';
    } catch {
      this.error = 'Could not load the tools to test.';
    }
  }

  /** Request one preview; a later request or any edit supersedes it. */
  private async run(
    subject: PreviewSubject,
    toolId: string,
    args: Record<string, unknown>
  ): Promise<void> {
    const ticket = ++this.request;
    this.lastRun = () => void this.run(subject, toolId, args);
    this.result = null;
    this.loading = true;
    this.error = '';
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/effective-access/preview`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            subject,
            ...(subject.kind === 'invitee' ? { invitee: this.invitee } : {}),
            tool_id: toolId,
            arguments: args,
            tool_set_id: this.toolSetId || null,
            proposed: this.proposed,
            assign: this.assign,
          }),
        }
      );
      if (ticket !== this.request) return;
      if (response.status === 401 || response.status === 403) {
        this.noAccess = true;
        return;
      }
      if (!response.ok) {
        const { detail } = await response.json().catch(() => ({}));
        if (ticket !== this.request) return;
        this.error =
          typeof detail === 'string'
            ? detail
            : 'Could not load a reliable preview.';
        return;
      }
      const result: EffectiveAccess = await response.json();
      if (ticket === this.request) this.result = result;
    } catch {
      if (ticket === this.request)
        this.error = 'Could not load a reliable preview.';
    } finally {
      if (ticket === this.request) this.loading = false;
    }
  }

  private pickedSubjectValue(): PreviewSubject | null {
    if (this.subject || this.fixedCaller) return this.subject;
    const subject = this.choices?.subjects.find(
      (s) => `${s.kind}|${s.id}` === this.pickedSubject
    );
    return subject
      ? { kind: subject.kind as PreviewSubjectKind, id: subject.id }
      : null;
  }

  private submit(event: Event): void {
    event.preventDefault();
    if (this.composed) {
      this.testComposed();
      return;
    }
    const subject = this.pickedSubjectValue();
    if (!subject || !this.pickedTool) {
      this.invalidate();
      this.error = this.subject
        ? 'Choose a tool to try a sample call.'
        : 'Choose who and which tool to test.';
      return;
    }
    void this.run(subject, this.pickedTool, sampleArguments(this.values));
  }

  /** Any edit makes the shown answer out of date. */
  private edit(apply: () => void): void {
    apply();
    this.lastRun = null;
    this.invalidate();
  }

  private setValue(index: number, patch: Partial<SampleValue>): void {
    this.edit(() => {
      this.values = this.values.map((v, i) =>
        i === index ? { ...v, ...patch } : v
      );
    });
  }

  private openBlock(): void {
    this.open = true;
    if (this.composed) this.testComposed();
    else void this.ensureChoices();
  }

  private toolLabel(id: string): string {
    if (this.toolName) return this.toolName;
    const tool = this.choices?.tools.find((t) => t.id === id);
    if (tool) return callPhrase(tool.name, tool.detail);
    const last = id.split('/').pop() ?? '';
    return last ? callPhrase(last) : 'This call';
  }

  private renderWho() {
    if (this.subject || this.fixedCaller) return nothing;
    const groups: [string, string][] = [
      ['member', 'People'],
      ['agent', 'Agents'],
      ['client', 'Connected apps'],
    ];
    return html`<label
      >Who
      <select
        aria-label="Who"
        .value=${this.pickedSubject}
        @change=${(e: Event) =>
          this.edit(
            () => (this.pickedSubject = (e.target as HTMLSelectElement).value)
          )}
      >
        <option value="">Choose a person, agent or app</option>
        ${groups.map(
          ([kind, label]) =>
            html`<optgroup label=${label}>
              ${this.choices!.subjects.filter((s) => s.kind === kind).map(
                (s) =>
                  html`<option
                    value=${`${s.kind}|${s.id}`}
                    ?selected=${`${s.kind}|${s.id}` === this.pickedSubject}
                  >
                    ${s.name}
                  </option>`
              )}
            </optgroup>`
        )}
      </select>
    </label>`;
  }

  private renderValues() {
    return html`<div class="values" role="group" aria-label="Sample values">
      ${this.values.map(
        (v, i) =>
          html`<div class="value-row">
            <input
              aria-label=${`Value ${i + 1} name`}
              placeholder="Name, e.g. amount"
              spellcheck="false"
              .value=${v.name}
              @input=${(e: Event) =>
                this.setValue(i, {
                  name: (e.target as HTMLInputElement).value,
                })}
            />
            <input
              aria-label=${`Value ${i + 1}`}
              placeholder="Value, e.g. 2400"
              spellcheck="false"
              .value=${v.value}
              @input=${(e: Event) =>
                this.setValue(i, {
                  value: (e.target as HTMLInputElement).value,
                })}
            />
            <sl-button
              size="small"
              variant="text"
              @click=${() =>
                this.edit(
                  () => (this.values = this.values.filter((_, j) => j !== i))
                )}
              >Remove</sl-button
            >
          </div>`
      )}
      <div>
        <sl-button
          size="small"
          variant="text"
          @click=${() =>
            this.edit(
              () => (this.values = [...this.values, { name: '', value: '' }])
            )}
          >Add a sample value</sl-button
        >
        <span class="meta"
          >Optional. Rules that look at amounts or other values need them.</span
        >
      </div>
    </div>`;
  }

  private renderForm() {
    if (!this.choices) {
      return this.error
        ? nothing
        : html`<p role="status" class="meta">Loading tools…</p>`;
    }
    return html`<form @submit=${this.submit}>
      ${this.renderWho()}
      <label
        >Tool
        <select
          aria-label="Tool"
          .value=${this.pickedTool}
          @change=${(e: Event) =>
            this.edit(
              () => (this.pickedTool = (e.target as HTMLSelectElement).value)
            )}
        >
          <option value="">Choose a tool</option>
          ${this.choices.tools.map(
            (t) =>
              html`<option value=${t.id} ?selected=${t.id === this.pickedTool}>
                ${t.detail ? `${t.detail} · ${t.name}` : t.name}
              </option>`
          )}
        </select>
      </label>
      ${this.renderValues()}
      <div class="actions">
        <sl-button type="submit" size="small" ?loading=${this.loading}
          >Test a call</sl-button
        >
        ${
          this.values.length || this.result
            ? html`<sl-button
                size="small"
                variant="text"
                @click=${() => this.edit(() => (this.values = []))}
                >Reset sample</sl-button
              >`
            : nothing
        }
        <span class="meta">Nothing runs and nothing is saved.</span>
      </div>
    </form>`;
  }

  private renderOutcome(outcome: PreviewOutcome) {
    const label = OUTCOME_WORD[outcome];
    // Literal variants keep the console chip check able to verify each tone.
    // Allowed green, Held amber, Refused and Cannot tell yet neutral.
    switch (outcome) {
      case 'allowed':
        return html`<sl-badge
          class="chip"
          pill
          variant="success"
          data-outcome=${outcome}
          >${label}</sl-badge
        >`;
      case 'approval_required':
        return html`<sl-badge
          class="chip"
          pill
          variant="warning"
          data-outcome=${outcome}
          >${label}</sl-badge
        >`;
      default:
        return html`<sl-badge
          class="chip"
          pill
          variant="neutral"
          data-outcome=${outcome}
          >${label}</sl-badge
        >`;
    }
  }

  private renderDetail(result: EffectiveAccess) {
    const upstream = result.credential.upstream;
    return html`<details>
      <summary>How this was decided</summary>
      <dl>
        <dt>Tool set</dt>
        <dd>
          ${
            result.assignments.length
              ? result.assignments.map(
                  (a) =>
                    html`<div>
                      ${a.tool_set_name}
                      <span class="scope"
                        >${a.proposed ? 'proposed, ' : ''}${
                          a.inherited
                            ? `from ${a.source} ${a.label}`
                            : `given directly to this ${a.source}`
                        }</span
                      >
                    </div>`
                )
              : 'None given yet'
          }
        </dd>
        <dt>Preloop sign-in</dt>
        <dd>${result.credential.preloop ?? 'Not known'}</dd>
        <dt>Provider sign-in</dt>
        <dd>
          ${signInPhrase(result)}
          ${
            upstream && upstream.auth_type !== 'none'
              ? html`<span class="scope">${upstream.auth_type}</span>`
              : nothing
          }
        </dd>
        <dt>Checks in order</dt>
        <dd>
          <ol aria-label="Checks in runtime order">
            ${result.stages.map(
              (s) =>
                html`<li>
                  ${s.label}: ${STAGE_WORD[s.outcome]}
                  ${s.detail ? html`<span class="scope">${s.detail}</span>` : nothing}
                </li>`
            )}
          </ol>
        </dd>
        ${
          result.unknowns.length
            ? html`<dt>Not known here</dt>
                <dd>
                  <ul aria-label="Limits of this preview">
                    ${result.unknowns.map((u) => html`<li>${u}</li>`)}
                  </ul>
                </dd>`
            : nothing
        }
      </dl>
    </details>`;
  }

  private renderResult(result: EffectiveAccess, toolId: string) {
    return html`<section
      class="result"
      aria-live="polite"
      aria-label="Test result"
    >
      <p class="headline">
        ${this.renderOutcome(result.outcome)}
        <strong>${this.toolLabel(toolId)}</strong>
        <span>${outcomeSentence(result)}</span>
      </p>
      <span class="scope"
        >${
          result.scope === 'proposed'
            ? 'Proposed change, not saved.'
            : 'Saved access.'
        }
        Nothing ran. The provider still decides its own access.</span
      >
      ${this.renderDetail(result)}
    </section>`;
  }

  render() {
    if (!this.expanded) {
      return html`<sl-button size="small" @click=${this.openBlock}
        >Test a call</sl-button
      >`;
    }
    if (this.noAccess) {
      return html`<p class="meta">
        You cannot test a call here. An account admin can review your access.
      </p>`;
    }
    const toolId = this.composed ? this.toolId : this.pickedTool;
    return html`
      ${this.composed ? nothing : this.renderForm()}
      ${
        this.error
          ? html`<p role="alert">
              ${this.error}
              ${
                this.lastRun || (!this.composed && !this.choices)
                  ? html`<sl-button
                      size="small"
                      variant="text"
                      @click=${() => (this.lastRun ? this.lastRun() : this.ensureChoices())}
                      >Try again</sl-button
                    >`
                  : nothing
              }
            </p>`
          : nothing
      }
      ${
        this.loading
          ? html`<p role="status" class="meta">Checking this call…</p>`
          : nothing
      }
      ${this.result ? this.renderResult(this.result, toolId) : nothing}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'effective-access-preview': EffectiveAccessPreview;
  }
}
