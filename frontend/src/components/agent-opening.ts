/**
 * What the agent opens with: two to four next steps for this account.
 *
 * The server picks them from what the account has set up and writes every
 * word, so they are there as soon as the message is sent. Each step names a
 * console destination by id. The console owns the route and drops the whole
 * card when any part is not one it knows.
 */
import { LitElement, css, html } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import {
  destinationFor,
  type Destination,
} from '../services/console-destinations';
import {
  checkChosen,
  checkFields,
  withChosen,
  type AgentSuggestion,
} from './agent-suggestion';
import '@shoelace-style/shoelace/dist/components/button/button.js';

export interface OpeningStep {
  id: string;
  /** What is true for this account now. */
  fact: string;
  /** What to do about it. */
  action: string;
  destination: Destination;
  label: string;
  fields: Record<string, string>;
  /** Ids of the objects the fields name. */
  chosen: Record<string, string>;
}

export interface AgentOpening {
  turn: number;
  revision: string;
  steps: OpeningStep[];
}

const MOST = 4;

function words(value: unknown, max: number): string | null {
  return typeof value === 'string' && value.trim() && value.length <= max
    ? value.trim()
    : null;
}

function step(raw: unknown): OpeningStep | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  const spec = destinationFor(item.destination);
  const id = words(item.id, 40);
  const fact = words(item.fact, 300);
  const action = words(item.action, 300);
  const label = words(item.label, 100);
  const fields = spec && checkFields(spec, item.fields ?? {});
  const chosen = spec && fields && checkChosen(spec, fields, item.chosen);
  return spec && id && fact && action && label && fields && chosen
    ? {
        id,
        fact,
        action,
        destination: item.destination as Destination,
        label,
        fields,
        chosen,
      }
    : null;
}

/** The card, if every part is one the console supports. Else nothing. */
export function checkOpening(raw: unknown): AgentOpening | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  const revision = words(item.revision, 200);
  if (
    !Number.isInteger(item.turn) ||
    !revision ||
    !Array.isArray(item.steps) ||
    !item.steps.length ||
    item.steps.length > MOST
  )
    return null;
  const steps = item.steps.map(step);
  return steps.includes(null)
    ? null
    : { turn: item.turn as number, revision, steps: steps as OpeningStep[] };
}

/** What the shell opens for one step of the card. */
export function openingSuggestion(
  opening: AgentOpening,
  id: string
): AgentSuggestion | null {
  const found = opening.steps.find((item) => item.id === id);
  return found
    ? {
        id: `opening:${opening.turn}:${found.id}`,
        destination: found.destination,
        draft: found.fields,
        ...withChosen(found.chosen),
        revision: opening.revision,
      }
    : null;
}

@customElement('agent-opening')
export class AgentOpeningCard extends LitElement {
  @property({ attribute: false }) opening!: AgentOpening;
  /** Steps being checked or opened, by suggestion id. */
  @property({ attribute: false }) opened: Record<string, string> = {};

  static styles = css`
    :host {
      display: block;
      margin: var(--sl-spacing-x-small) 0;
      padding: var(--sl-spacing-small);
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
      font-size: var(--console-text-body);
      overflow-wrap: anywhere;
    }
    h3 {
      margin: 0;
      font-size: var(--console-text-card-title);
      font-weight: 600;
    }
    ol {
      margin: 0;
      padding: 0;
      list-style: none;
    }
    li {
      padding: var(--sl-spacing-small) 0;
    }
    li + li {
      border-top: 1px solid var(--console-hairline);
    }
    li:last-child {
      padding-bottom: 0;
    }
    p {
      margin: 0;
    }
    .action {
      margin: 2px 0 var(--sl-spacing-x-small);
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-button {
        --sl-input-height-small: 44px;
      }
    }
  `;

  render(): unknown {
    return html`<h3>Good next steps for this account</h3>
      <ol>
        ${this.opening.steps.map((item) => {
          const status =
            this.opened[`opening:${this.opening.turn}:${item.id}`] ?? 'ready';
          return html`<li data-step=${item.id}>
            <p>${item.fact}</p>
            <p class="action">${item.action}</p>
            <sl-button
              size="small"
              data-testid="agent-opening-open"
              ?loading=${status === 'checking'}
              @click=${() => {
                if (status !== 'checking')
                  this.dispatchEvent(
                    new CustomEvent('opening-open', {
                      detail: item.id,
                      bubbles: true,
                      composed: true,
                    })
                  );
              }}
              >${item.label}</sl-button
            >
          </li>`;
        })}
      </ol>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-opening': AgentOpeningCard;
  }
}
