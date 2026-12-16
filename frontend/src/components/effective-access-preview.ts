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

export type PreviewSubjectKind = 'member' | 'agent' | 'client';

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

const OUTCOME_LABEL: Record<PreviewOutcome, string> = {
  allowed: 'Allowed',
  approval_required: 'Approval required',
  blocked: 'Blocked',
  indeterminate: 'Cannot tell yet',
};

const STAGE: Record<PreviewStage['outcome'], string> = {
  pass: 'Passes',
  approval: 'Holds for approval',
  block: 'Blocks',
  unknown: 'Unknown',
};

const MODE: Record<string, string> = {
  shared: 'Shared server credential',
  member: 'Personal connection',
  service: 'Dedicated service connection',
  owner: "Owner's connection",
  none: 'None',
};

/**
 * Explains what the runtime would decide for one caller and tool, without
 * calling the tool, saving anything or starting an approval.
 *
 * Composed use sets `.subject`, `.toolId` and optionally `.toolSetId`,
 * `.arguments`, `.proposed` and `.assign`; the preview refreshes whenever
 * they change. With no subject or tool it renders its own pickers.
 * A result from `.proposed` or `.assign` is labelled as a proposed change and
 * never as the saved scope.
 */
@customElement('effective-access-preview')
export class EffectiveAccessPreview extends LitElement {
  @property({ attribute: false }) subject: PreviewSubject | null = null;
  /** A grant can fix the caller while keeping the sample tool and arguments editable. */
  @property({ attribute: false }) fixedCaller = false;
  @property({ attribute: false }) toolSetId = '';
  @property({ attribute: false }) toolId = '';
  @property({ attribute: false }) arguments: Record<string, unknown> = {};
  /** Unsaved settings for `toolSetId`; validated by the server like a save. */
  @property({ attribute: false }) proposed: SetInput | null = null;
  /** Preview the subject as directly assigned to `toolSetId`. */
  @property({ attribute: false }) assign = false;

  @state() private result: EffectiveAccess | null = null;
  @state() private error = '';
  @state() private loading = false;
  @state() private choices: { subjects: Choice[]; tools: Choice[] } | null =
    null;
  @state() private pickedSubject = '';
  @state() private pickedTool = '';
  @state() private argumentText = '{}';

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
        align-items: end;
        margin-block-end: 1rem;
      }
      label {
        display: grid;
        gap: 0.25rem;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
      select,
      textarea {
        min-width: 0;
        font: inherit;
        color: inherit;
        background: transparent;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium, 4px);
        padding: 0.375rem 0.5rem;
      }
      textarea {
        font-family: var(--sl-font-mono, monospace);
        min-height: 2.25rem;
      }
      .headline {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.5rem;
      }
      .scope {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
      table {
        width: 100%;
        border-collapse: collapse;
        margin-block: 0.75rem;
      }
      th,
      td {
        padding: 0.5rem 0.75rem 0.5rem 0;
        text-align: start;
        border-bottom: 1px solid var(--console-hairline);
        vertical-align: top;
      }
      thead th,
      dt {
        font-weight: 500;
        color: var(--console-meta-color);
      }
      dl {
        display: grid;
        grid-template-columns: max-content 1fr;
        gap: 0.25rem 1rem;
        margin: 0.75rem 0;
      }
      dd {
        margin: 0;
      }
      @media (max-width: 767px) {
        dl {
          grid-template-columns: 1fr;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        select,
        textarea,
        sl-button::part(base) {
          min-height: 44px;
        }
      }
      ul {
        margin: 0.5rem 0 0;
        padding-inline-start: 1.25rem;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
    `,
  ];

  /** Preselect a subject in the standalone pickers. */
  chooseSubject(subject: PreviewSubject): void {
    this.pickedSubject = `${subject.kind}|${subject.id}`;
  }

  private get standalone(): boolean {
    return !this.subject || !this.toolId;
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (this.standalone) void this.loadChoices();
  }

  protected updated(changed: PropertyValues<this>): void {
    if (
      !this.standalone &&
      (
        [
          'subject',
          'toolId',
          'toolSetId',
          'arguments',
          'proposed',
          'assign',
        ] as const
      ).some((key) => changed.has(key))
    ) {
      void this.run(this.subject!, this.toolId, this.arguments);
    }
  }

  private async loadChoices(): Promise<void> {
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/effective-access/choices`
      );
      if (!response.ok) throw new Error();
      this.choices = await response.json();
    } catch {
      this.error = 'Only account administrators can preview access.';
    }
  }

  /** Request one preview; a later request supersedes an earlier one. */
  private async run(
    subject: PreviewSubject,
    toolId: string,
    args: Record<string, unknown>
  ): Promise<void> {
    const ticket = ++this.request;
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
            tool_id: toolId,
            arguments: args,
            tool_set_id: this.toolSetId || null,
            proposed: this.proposed,
            assign: this.assign,
          }),
        }
      );
      if (ticket !== this.request) return;
      if (!response.ok) {
        const { detail } = await response.json().catch(() => ({}));
        this.result = null;
        this.error =
          typeof detail === 'string' ? detail : 'Could not preview access.';
        return;
      }
      const result = await response.json();
      if (ticket === this.request) this.result = result;
    } catch {
      if (ticket === this.request) {
        this.result = null;
        this.error = 'Could not preview access.';
      }
    } finally {
      if (ticket === this.request) this.loading = false;
    }
  }

  private submit(event: Event): void {
    event.preventDefault();
    const subject = this.fixedCaller
      ? this.subject
      : this.choices?.subjects.find(
          (s) => `${s.kind}|${s.id}` === this.pickedSubject
        );
    if (!subject || !this.pickedTool) {
      this.error = 'Choose who and which tool to preview.';
      return;
    }
    let args: unknown;
    try {
      args = JSON.parse(this.argumentText || '{}');
    } catch {
      args = null;
    }
    if (!args || typeof args !== 'object' || Array.isArray(args)) {
      this.error = 'Arguments must be a JSON object.';
      return;
    }
    void this.run(
      { kind: subject.kind as PreviewSubjectKind, id: subject.id },
      this.pickedTool,
      args as Record<string, unknown>
    );
  }

  private renderPickers() {
    if (!this.choices) return nothing;
    const groups: [string, string][] = [
      ['member', 'Members'],
      ['agent', 'Agents'],
      ['client', 'Connected clients'],
    ];
    return html`<form @submit=${this.submit}>
      ${
        this.fixedCaller
          ? nothing
          : html`<label
              >Who
              <select
                aria-label="Who"
                .value=${this.pickedSubject}
                @change=${(e: Event) =>
                  (this.pickedSubject = (e.target as HTMLSelectElement).value)}
              >
                <option value="">Choose a member, agent or client</option>
                ${groups.map(
                  ([kind, label]) =>
                    html`<optgroup label=${label}>
                      ${this.choices!.subjects.filter(
                        (s) => s.kind === kind
                      ).map(
                        (s) =>
                          html`<option value=${`${s.kind}|${s.id}`}>
                            ${s.name}
                          </option>`
                      )}
                    </optgroup>`
                )}
              </select>
            </label>`
      }
      <label
        >Tool
        <select
          aria-label="Tool"
          .value=${this.pickedTool}
          @change=${(e: Event) =>
            (this.pickedTool = (e.target as HTMLSelectElement).value)}
        >
          <option value="">Choose a tool</option>
          ${this.choices.tools.map(
            (t) =>
              html`<option value=${t.id}>
                ${t.detail ? `${t.detail} · ${t.name}` : t.name}
              </option>`
          )}
        </select>
      </label>
      <label
        >Sample arguments (JSON)
        <textarea
          aria-label="Sample arguments"
          spellcheck="false"
          .value=${this.argumentText}
          @input=${(e: Event) =>
            (this.argumentText = (e.target as HTMLTextAreaElement).value)}
        ></textarea>
      </label>
      <sl-button
        type="submit"
        variant=${this.fixedCaller ? 'default' : 'primary'}
        ?loading=${this.loading}
        >Preview access</sl-button
      >
    </form>`;
  }

  private renderOutcome(outcome: PreviewOutcome) {
    const label = OUTCOME_LABEL[outcome];
    // Literal variants keep the console chip check able to verify each tone.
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
      case 'blocked':
        return html`<sl-badge
          class="chip"
          pill
          variant="danger"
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

  private renderResult(result: EffectiveAccess) {
    const upstream = result.credential.upstream;
    return html`<section aria-live="polite" aria-label="Effective access">
      <div class="headline">
        ${this.renderOutcome(result.outcome)}
        ${
          result.controlling
            ? html`<span
                >${result.controlling.label}: ${result.controlling.detail}</span
              >`
            : nothing
        }
        <span class="scope"
          >${
            result.scope === 'proposed'
              ? 'Proposed change, not saved'
              : 'Saved scope'
          }</span
        >
      </div>
      <dl>
        <dt>Assignment</dt>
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
                            ? `inherited from ${a.source} ${a.label}`
                            : `direct ${a.source} assignment`
                        }</span
                      >
                    </div>`
                )
              : 'No tool set assigned'
          }
        </dd>
        <dt>Preloop credential</dt>
        <dd>${result.credential.preloop ?? 'Unknown'}</dd>
        <dt>Upstream credential</dt>
        <dd>
          ${
            upstream
              ? `${MODE[upstream.mode] ?? upstream.mode}${upstream.auth_type !== 'none' ? ` (${upstream.auth_type})` : ''}`
              : 'Unknown'
          }
        </dd>
        ${
          result.approval_route
            ? html`<dt>Approval route</dt>
                <dd>
                  ${
                    result.approval_route.workflow_name ??
                    'No approval workflow configured'
                  }
                </dd>`
            : nothing
        }
      </dl>
      <table aria-label="Checks in runtime order">
        <thead>
          <tr>
            <th>Check</th>
            <th>Result</th>
            <th>Why</th>
          </tr>
        </thead>
        <tbody>
          ${result.stages.map(
            (s) =>
              html`<tr>
                <th scope="row">${s.label}</th>
                <td>${STAGE[s.outcome]}</td>
                <td>${s.detail}</td>
              </tr>`
          )}
        </tbody>
      </table>
      ${
        result.unknowns.length
          ? html`<ul aria-label="Limits of this preview">
              ${result.unknowns.map((u) => html`<li>${u}</li>`)}
            </ul>`
          : nothing
      }
    </section>`;
  }

  render() {
    return html`
      ${this.standalone ? this.renderPickers() : nothing}
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        this.loading && !this.result
          ? html`<p role="status">Checking…</p>`
          : nothing
      }
      ${this.result ? this.renderResult(this.result) : nothing}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'effective-access-preview': EffectiveAccessPreview;
  }
}
