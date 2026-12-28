/**
 * The steps the Preloop agent proposed, as the server stored them.
 *
 * A step names a console destination and the values its form opens with. The
 * console owns the route, checks every part again and draws the card. The
 * agent's own sentence stands beside the card as plain text. Only the server
 * says a step is done, from its own records; nothing here can.
 */
import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  destinationFor,
  type Destination,
  type DestinationSpec,
} from '../services/console-destinations';
import {
  UUID,
  WITHHELD_KINDS,
  checkChosen,
  checkFields,
  shownValue,
  withChosen,
  type AgentSuggestion,
} from './agent-suggestion';
import { DOCS_SITE } from '../console-docs-search';
import { docsAddress } from './agent-verdict';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';

export interface AgentStep {
  id: string;
  destination: Destination;
  state: 'open' | 'done';
  fields: Record<string, string>;
  /** Ids of the objects the fields name. */
  chosen: Record<string, string>;
  withheld: string[];
  /** What the server found still empty or never filled, in its own words. */
  left: string[];
  /** The agent's words. Plain text, beside the card, never inside it. */
  sentence: string;
  /** The server's line once the step is done. */
  line: string;
  position: number;
  total: number;
  /** The person's own words asked to go there. */
  move: boolean;
  /** The answer's own form: it opens where the page and the panel fit. */
  opens: boolean;
}

export interface AgentGuide {
  turn: number;
  revision: string;
  steps: AgentStep[];
  expired: boolean;
  canContinue: boolean;
}

const MAX_STEPS = 5;
const MAX_LEFT = 12;

function line(value: unknown, max: number): string {
  return typeof value === 'string' && value.length <= max ? value.trim() : '';
}

function checkStep(raw: unknown): AgentStep | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  const spec = destinationFor(item.destination);
  const { position, total, withheld } = item;
  if (
    !spec ||
    typeof item.id !== 'string' ||
    !UUID.test(item.id) ||
    (item.state !== 'open' && item.state !== 'done') ||
    !Array.isArray(item.fields) ||
    !Array.isArray(withheld) ||
    !withheld.every((kind) => WITHHELD_KINDS.includes(kind as string)) ||
    !Number.isInteger(position) ||
    !Number.isInteger(total) ||
    (total as number) > MAX_STEPS
  )
    return null;
  const fields = checkFields(
    spec,
    Object.fromEntries(
      item.fields.map((field: { name?: unknown; value?: unknown }) => [
        String(field?.name),
        field?.value,
      ])
    )
  );
  const done = line(item.line, 200);
  const chosen = fields && checkChosen(spec, fields, item.chosen);
  if (!fields || !chosen || (item.state === 'done' && !done)) return null;
  return {
    id: item.id,
    destination: item.destination as Destination,
    state: item.state,
    fields,
    chosen,
    withheld: withheld as string[],
    left: (Array.isArray(item.left) ? item.left.slice(0, MAX_LEFT) : [])
      .map((part) => line(part, 80))
      .filter(Boolean),
    sentence: line(item.sentence, 1000),
    line: done,
    position: position as number,
    total: total as number,
    move: item.move === true,
    opens: item.opens === true,
  };
}

/** The steps, if every part is one the console supports. Else nothing. */
export function checkGuide(raw: unknown): AgentGuide | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  if (
    !Number.isInteger(item.turn) ||
    typeof item.revision !== 'string' ||
    !item.revision ||
    !Array.isArray(item.steps) ||
    item.steps.length > MAX_STEPS
  )
    return null;
  const steps = item.steps.map(checkStep);
  if (steps.some((step) => !step)) return null;
  return {
    turn: item.turn as number,
    revision: item.revision,
    steps: steps as AgentStep[],
    expired: item.expired === true,
    canContinue: item.can_continue === true,
  };
}

/** What the shell opens for a step: its destination and its values. */
export function stepSuggestion(
  step: AgentStep,
  revision: string
): AgentSuggestion {
  return {
    id: step.id,
    destination: step.destination,
    draft: step.fields,
    ...withChosen(step.chosen),
    revision,
  };
}

/** Every empty field the form needs and what it never fills, as one sentence. */
export function leftToThePerson(step: AgentStep): string {
  const never = destinationFor(step.destination)?.never;
  const parts = step.left.length
    ? step.left
    : [never, ...step.withheld].filter((part): part is string => !!part);
  if (!parts.length) return '';
  const words =
    parts.length === 1
      ? parts[0]
      : `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
  return `Left for you: ${words}.`;
}

/** What saves, by the name of the form's own button, and how far that is. */
export function savesWith(spec: DestinationSpec): string {
  if (!spec.last) return 'Nothing is saved until you choose to in the form.';
  return `Nothing is saved until you press “${spec.last}”${
    spec.steps ? ` in the last of ${spec.steps} steps` : ''
  }.`;
}

@customElement('agent-step')
export class AgentStepCard extends LitElement {
  @property({ attribute: false }) step!: AgentStep;
  /** Checking access, or opened once: the button then opens it again. */
  @property() state: 'ready' | 'checking' | 'opened' = 'ready';
  /** The answer above already says what to do: the card stands alone. */
  @property({ type: Boolean }) answered = false;
  /** The form was opened from here and is gone without a saved change. */
  @property({ type: Boolean }) closed = false;
  /** A documentation page opens on its own site, from the console's index. */
  @state() private address = DOCS_SITE;

  protected willUpdate(changed: PropertyValues<this>): void {
    if (
      !changed.has('step') ||
      this.step.destination !== 'page.documentation' ||
      changed.get('step')?.fields.page === this.step.fields.page
    )
      return;
    void docsAddress(this.step.fields.page).then(
      (address) => (this.address = address),
      () => undefined
    );
  }

  static styles = css`
    :host {
      display: block;
      margin-top: var(--sl-spacing-x-small);
      font-size: var(--console-text-body);
    }
    .sentence {
      margin: 0 0 var(--sl-spacing-x-small);
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }
    .card {
      padding: var(--sl-spacing-small);
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
    }
    .eyebrow,
    dl,
    .card p {
      font-size: var(--console-text-meta);
    }
    .eyebrow,
    dt,
    .card p {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    strong {
      display: block;
      font-weight: 600;
    }
    dl {
      display: grid;
      grid-template-columns: max-content minmax(0, 1fr);
      gap: 2px var(--sl-spacing-small);
      margin: var(--sl-spacing-x-small) 0;
    }
    dd {
      margin: 0;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      max-height: 6em;
      overflow-y: auto;
    }
    .card p {
      margin: var(--sl-spacing-x-small) 0;
    }
    .done {
      display: flex;
      align-items: flex-start;
      gap: var(--sl-spacing-x-small);
      margin: 0;
      overflow-wrap: anywhere;
    }
    .done sl-icon {
      flex: none;
      margin-top: 3px;
      color: var(--sl-color-success-600);
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-button {
        --sl-input-height-small: 44px;
      }
    }
  `;

  render(): unknown {
    const step = this.step;
    if (step.state === 'done')
      return html`<p class="done" data-testid="agent-step-done">
        <sl-icon name="check-circle" aria-hidden="true"></sl-icon>
        <span>${step.line}</span>
      </p>`;
    const spec = destinationFor(step.destination);
    if (!spec) return nothing;
    const entries = Object.entries(step.fields);
    const left = leftToThePerson(step);
    const form = !!spec.form;
    return html`${
        step.sentence && !this.answered
          ? html`<p
              class="sentence"
              data-testid="agent-step-sentence"
              .textContent=${step.sentence}
            ></p>`
          : nothing
      }
      <div class="card" data-testid="agent-step-card">
        <div class="eyebrow">
          ${step.total > 1 ? `Step ${step.position} of ${step.total}` : 'Next step'}
        </div>
        <strong>${spec.label}</strong>
        ${
          entries.length
            ? html`<dl>
                ${entries.map(
                  ([name, value]) =>
                    html`<dt>${spec.fields[name].label}</dt>
                      <dd>${shownValue(spec.fields[name], value)}</dd>`
                )}
              </dl>`
            : nothing
        }
        <p>
          ${left}
          ${
            step.destination === 'draft.github.connect'
              ? 'You will leave for GitHub and come back here.'
              : ''
          }
          ${form ? savesWith(spec) : 'Opens the page. Nothing changes.'}
        </p>
        ${
          this.closed && this.state === 'ready'
            ? html`<p data-testid="agent-step-closed" role="status">
                You closed this form. No change was recorded for this step.
              </p>`
            : nothing
        }
        ${step.destination === 'page.documentation' ? this.reading() : this.opening(spec.label)}
      </div>`;
  }

  private reading(): unknown {
    return html`<sl-button
      size="small"
      href=${this.address}
      target="_blank"
      rel="noopener noreferrer"
      >Read this page</sl-button
    >`;
  }

  private opening(label: string): unknown {
    return html`<sl-button
      size="small"
      data-testid="agent-step-open"
      ?loading=${this.state === 'checking'}
      @click=${() => {
        if (this.state !== 'checking')
          this.dispatchEvent(
            new CustomEvent('step-open', { bubbles: true, composed: true })
          );
      }}
      >${this.state === 'opened' ? 'Open again' : `Open ${label}`}</sl-button
    >`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-step': AgentStepCard;
  }
}
