/**
 * Typed navigation and prefilled drafts proposed in the Preloop agent panel.
 *
 * The server derives a suggestion from the person's own words in the latest
 * turn. The console accepts only a destination from {@link DESTINATIONS} and
 * only the named fields of that form, each checked again here. The console
 * owns every route: a suggestion never carries an address, identifier, role,
 * credential or free parameter. Opening one needs a deliberate press, checks
 * access and the revision again, never replaces an open form and writes
 * nothing. The form's own Save, Send or Enable stays the only write.
 */
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';

/** Window event: the panel asks the shell to open a checked suggestion. */
export const SUGGESTION_OPEN_EVENT = 'preloop-agent-open';

export type DraftField = 'email' | 'repository' | 'trigger';

interface DestinationSpec {
  /** Words on the button. */
  label: string;
  /** The console route; nothing from the server is ever appended. */
  href: string;
  /** Present for a form: the form id the shell opens. */
  form?: 'person.invite' | 'review.setup';
  fields: readonly DraftField[];
}

export const DESTINATIONS = {
  'page.home': { label: 'Home', href: '/console', fields: [] },
  'page.inbox': { label: 'Inbox', href: '/console/inbox', fields: [] },
  'page.approvals': {
    label: 'Approvals',
    href: '/console/inbox/approvals',
    fields: [],
  },
  'page.sessions': { label: 'Sessions', href: '/console/sessions', fields: [] },
  'page.audit': { label: 'Audit log', href: '/console/audit', fields: [] },
  'page.agents': { label: 'Agents', href: '/console/agents', fields: [] },
  'page.flows': { label: 'Flows', href: '/console/flows', fields: [] },
  'page.rules': { label: 'Rules', href: '/console/rules', fields: [] },
  'page.models': { label: 'Models', href: '/console/models', fields: [] },
  'page.tools': { label: 'Tools', href: '/console/tools', fields: [] },
  'page.people': { label: 'People', href: '/console/people', fields: [] },
  'draft.person.invite': {
    label: 'Invite a person',
    href: '/console/people/invitations',
    form: 'person.invite',
    fields: ['email'],
  },
  'draft.review.setup': {
    label: 'Set up review',
    href: '/console/flows/new?setup=reviews',
    form: 'review.setup',
    fields: ['repository', 'trigger'],
  },
} as const satisfies Record<string, DestinationSpec>;

export type Destination = keyof typeof DESTINATIONS;

export interface AgentSuggestion {
  id: string;
  destination: Destination;
  draft: Partial<Record<DraftField, string>>;
  revision: string;
}

const FIELD_LABELS: Record<DraftField, string> = {
  email: 'Email',
  repository: 'Repository search',
  trigger: 'Review',
};

const TRIGGERS: Record<string, string> = {
  opened: 'New pull requests',
  updates: 'Every update',
};

function validEmail(value: string): boolean {
  if (
    value.length > 254 ||
    !/^[^\s@<>,;"']+@[^\s@<>,;"']+\.[^\s@<>,;"']+$/u.test(value)
  )
    return false;
  const input = document.createElement('input');
  input.type = 'email';
  input.value = value;
  return input.validity.valid && input.value === value;
}

const CHECKS: Record<DraftField, (value: string) => boolean> = {
  email: validEmail,
  repository: (value) =>
    /^[A-Za-z0-9][A-Za-z0-9._/-]{0,79}$/u.test(value) && !value.includes('..'),
  trigger: (value) => value in TRIGGERS,
};

/**
 * The suggestion, if every part is one the console supports. Anything else,
 * including an unknown key, a foreign field or a malformed value, is dropped
 * as a whole rather than trimmed into something the person did not ask for.
 */
export function checkSuggestion(raw: unknown): AgentSuggestion | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  const keys = Object.keys(item).sort().join(',');
  if (keys !== 'destination,draft,id,revision') return null;
  const { id, destination, draft, revision } = item;
  if (
    typeof id !== 'string' ||
    !/^[0-9a-f]{32}$/u.test(id) ||
    typeof revision !== 'string' ||
    !revision ||
    typeof destination !== 'string' ||
    !Object.prototype.hasOwnProperty.call(DESTINATIONS, destination) ||
    !draft ||
    typeof draft !== 'object' ||
    Array.isArray(draft)
  )
    return null;
  const spec: DestinationSpec = DESTINATIONS[destination as Destination];
  const values: Partial<Record<DraftField, string>> = {};
  for (const [key, value] of Object.entries(draft)) {
    const field = key as DraftField;
    if (
      !spec.fields.includes(field) ||
      typeof value !== 'string' ||
      !CHECKS[field](value)
    )
      return null;
    values[field] = value;
  }
  if (spec.form === 'person.invite' && !values.email) return null;
  return {
    id,
    destination: destination as Destination,
    draft: values,
    revision,
  };
}

/**
 * A change the person makes themselves. The server offers it when the agent
 * asked for something that needs a value the person did not type, or that
 * only a person may do. It names a destination, the reviewed name of the
 * operation and the kinds of value left empty. It never carries a value.
 */
export interface AgentForm {
  id: string;
  destination: Destination;
  title: string;
  withheld: string[];
  revision: string;
}

/** The kinds of value the server may say the person has to type. */
export const WITHHELD_KINDS: readonly string[] = [
  'an email address',
  'a web address',
  'a person, team or role',
  'an amount or limit',
  'a credential',
];

/** The offer, if every part is one the console supports. Else nothing. */
export function checkForm(raw: unknown): AgentForm | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  const keys = Object.keys(item).sort().join(',');
  if (keys !== 'destination,id,revision,title,withheld') return null;
  const { id, destination, title, withheld, revision } = item;
  if (
    typeof id !== 'string' ||
    !/^[0-9a-f]{32}$/u.test(id) ||
    typeof revision !== 'string' ||
    !revision ||
    typeof destination !== 'string' ||
    !Object.prototype.hasOwnProperty.call(DESTINATIONS, destination) ||
    typeof title !== 'string' ||
    !title.trim() ||
    title.length > 200 ||
    !Array.isArray(withheld) ||
    withheld.length > WITHHELD_KINDS.length ||
    !withheld.every((kind) => WITHHELD_KINDS.includes(kind as string))
  )
    return null;
  return {
    id,
    destination: destination as Destination,
    title: title.trim(),
    withheld: withheld as string[],
    revision,
  };
}

/** The same destination with every field empty, for the shell to open. */
export function formSuggestion(form: AgentForm): AgentSuggestion {
  return {
    id: form.id,
    destination: form.destination,
    draft: {},
    revision: form.revision,
  };
}

export function destinationOf(suggestion: AgentSuggestion): DestinationSpec {
  return DESTINATIONS[suggestion.destination];
}

// ---------------------------------------------------------------------------
// Opening: the panel asks, the shell checks and answers

export type OpenOutcome = 'opened' | 'denied' | 'busy' | 'failed';

export interface OpenRequest {
  suggestion: AgentSuggestion;
  scope: string;
  respond: (outcome: OpenOutcome) => void;
}

/**
 * Ask the mounted shell to open it. The shell takes the request by
 * cancelling the event; with no shell mounted it resolves `failed`.
 */
export function requestOpen(
  suggestion: AgentSuggestion,
  scope: string
): Promise<OpenOutcome> {
  return new Promise((resolve) => {
    const taken = !window.dispatchEvent(
      new CustomEvent<OpenRequest>(SUGGESTION_OPEN_EVENT, {
        detail: { suggestion, scope, respond: resolve },
        cancelable: true,
      })
    );
    if (!taken) resolve('failed');
  });
}

const FORM_PATHS = ['/console/flows/new', '/console/rules/edit'];

/**
 * An open dialog or a form page with entries in progress. A suggestion
 * never replaces it; the person finishes or leaves it first.
 */
export function formInProgress(
  root: Document | ShadowRoot = document
): boolean {
  if (root === document && FORM_PATHS.includes(location.pathname)) return true;
  for (const element of root.querySelectorAll('*')) {
    if (element.localName === 'preloop-agent-panel') continue;
    if (
      element.localName === 'sl-dialog' &&
      (element as HTMLElement & { open?: boolean }).open
    )
      return true;
    if (element.shadowRoot && formInProgress(element.shadowRoot)) return true;
  }
  return false;
}

// ---------------------------------------------------------------------------
// The one-shot draft handoff to a form that mounts after navigation

/** How long an opened draft waits for its form before it is dropped. */
export const DRAFT_WAIT_MS = 15_000;

/**
 * The scope is the console session's read cache: a new account, person or
 * access revision makes a new one, so a draft never crosses into it.
 */
let waiting: {
  form: string;
  scope: object;
  values: Partial<Record<DraftField, string>>;
  at: number;
} | null = null;

export function offerDraft(
  form: string,
  scope: object,
  values: Partial<Record<DraftField, string>>
): void {
  waiting = { form, scope, values: { ...values }, at: Date.now() };
}

/** Taken once, only by the named form in the same scope, while recent. */
export function takeDraft(
  form: string,
  scope: object | undefined
): Partial<Record<DraftField, string>> | null {
  const draft = waiting;
  if (!draft || draft.form !== form) return null;
  waiting = null;
  if (draft.scope !== scope || Date.now() - draft.at > DRAFT_WAIT_MS)
    return null;
  return draft.values;
}

export function clearDraft(): void {
  waiting = null;
}

// ---------------------------------------------------------------------------
// The card under the reply

@customElement('agent-suggestion')
export class AgentSuggestionCard extends LitElement {
  @property({ attribute: false }) suggestion!: AgentSuggestion;
  /** Checking or opened: the button waits or says it is done. */
  @property() state: 'ready' | 'checking' | 'opened' = 'ready';
  /** Set when the server offers a form for the person to fill in. */
  @property({ attribute: false }) form: AgentForm | null = null;

  static styles = css`
    :host {
      display: block;
      margin-top: var(--sl-spacing-x-small);
      padding: var(--sl-spacing-small);
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
    }
    .eyebrow {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    dl {
      display: grid;
      grid-template-columns: max-content 1fr;
      gap: 2px var(--sl-spacing-small);
      margin: var(--sl-spacing-x-small) 0;
      font-size: var(--console-text-meta);
    }
    dt {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    dd {
      margin: 0;
      overflow-wrap: anywhere;
    }
    p {
      margin: var(--sl-spacing-x-small) 0;
      font-size: var(--console-text-meta);
    }
    strong {
      display: block;
      overflow-wrap: anywhere;
    }
    button {
      min-height: 32px;
      padding: 0 var(--sl-spacing-small);
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
      background: transparent;
      color: var(--console-link-color);
      font: inherit;
      cursor: pointer;
    }
    button:focus-visible {
      outline: 2px solid var(--sl-color-primary-600);
      outline-offset: 2px;
    }
    button[aria-disabled='true'] {
      cursor: default;
      color: inherit;
      opacity: 0.7;
    }
    @media (pointer: coarse) {
      button {
        min-height: 44px;
      }
    }
  `;

  render(): unknown {
    const s = this.suggestion;
    const spec = destinationOf(s);
    const entries = Object.entries(s.draft) as [DraftField, string][];
    const draft = !!spec.form;
    const label =
      this.state === 'opened'
        ? 'Opened'
        : this.state === 'checking'
          ? 'Checking access…'
          : draft
            ? `Open draft: ${spec.label}`
            : `Open ${spec.label}`;
    if (this.form)
      return html`<div class="eyebrow">For you to do</div>
        <strong data-testid="agent-form-title">${this.form.title}</strong>
        <p>
          The agent did not make this change.
          ${
            this.form.withheld.length
              ? `You type ${this.form.withheld.join(', ')} yourself.`
              : 'Only a person can make it.'
          }
          Nothing is saved or sent until you choose to in the console.
        </p>
        ${this.button(s, this.state === 'opened' ? 'Opened' : this.state === 'checking' ? 'Checking access…' : `Open ${spec.label}`)}`;
    return html`<div class="eyebrow">
        ${draft ? 'Suggested draft' : 'Suggested page'}
      </div>
      ${
        entries.length
          ? html`<dl>
              ${entries.map(
                ([field, value]) =>
                  html`<dt>${FIELD_LABELS[field]}</dt>
                    <dd>${field === 'trigger' ? TRIGGERS[value] : value}</dd>`
              )}
            </dl>`
          : nothing
      }
      <p>
        ${
          draft
            ? 'Opens the form with these values for you to review. Nothing is saved or sent until you choose to in the form.'
            : 'Opens the page in this account. Nothing changes.'
        }
      </p>
      ${this.button(s, label)}`;
  }

  private button(suggestion: AgentSuggestion, label: string): unknown {
    return html`<button
      type="button"
      data-testid="agent-suggestion-open"
      aria-disabled=${this.state === 'ready' ? 'false' : 'true'}
      @click=${() => {
        if (this.state !== 'ready') return;
        this.dispatchEvent(
          new CustomEvent('suggestion-open', {
            detail: suggestion,
            bubbles: true,
            composed: true,
          })
        );
      }}
    >
      ${label}
    </button>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-suggestion': AgentSuggestionCard;
  }
}
