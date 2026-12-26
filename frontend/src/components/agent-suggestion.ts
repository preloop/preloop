/**
 * Typed navigation and prefilled drafts proposed in the Preloop agent panel.
 *
 * The server derives a suggestion from the person's own words in the latest
 * turn. The console accepts only a destination from its registry
 * (`services/console-destinations.ts`) and only the named fields of that
 * form, each checked again here. The console
 * owns every route: a suggestion never carries an address, role, credential or
 * free parameter. It may carry the id of an object a field names, which the
 * console puts under the one query parameter its registry gives that field.
 * Opening one needs a deliberate press, or the
 * person's own words asking to go there. It checks access and the revision
 * again, never replaces an open form and writes
 * nothing. The form's own Save, Send or Enable stays the only write.
 */
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import {
  DESTINATIONS,
  destinationFor,
  type Destination,
  type DestinationField,
  type DestinationSpec,
} from '../services/console-destinations';
import { conditionText, readCondition } from '../utils/agent-condition';
import { mounted, openForm } from './agent-fill';

/** Window event: the panel asks the shell to open a checked suggestion. */
export const SUGGESTION_OPEN_EVENT = 'preloop-agent-open';

export { DESTINATIONS, type Destination };

export interface AgentSuggestion {
  id: string;
  destination: Destination;
  draft: Record<string, string>;
  revision: string;
  /** Ids of the objects the draft names, by field. Never shown. */
  chosen?: Record<string, string>;
  /** The person's own words asked to go there: no press is needed. */
  move?: boolean;
  /** Part of the answer: it opens by itself where both stay in view. */
  opens?: boolean;
}

export const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/iu;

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

/** Whether a value fits its field, by the registry's type and length. */
export function fits(field: DestinationField, value: unknown): value is string {
  if (
    typeof value !== 'string' ||
    !value.trim() ||
    (field.max !== undefined && value.length > field.max) ||
    (field.type !== 'multiline' && /[\u0000-\u001f\u007f]/u.test(value))
  )
    return false;
  switch (field.type) {
    case 'choice':
      return Object.prototype.hasOwnProperty.call(field.choices ?? {}, value);
    case 'email':
      return validEmail(value);
    case 'amount':
      return /^\d{1,9}(?:\.\d{1,2})?$/u.test(value);
    case 'page':
      return /^[a-z0-9][a-z0-9/_-]*$/iu.test(value) && !value.includes('//');
    case 'condition':
      return readCondition(value) !== null;
    default:
      return true;
  }
}

/** A value in the words the form uses for it. */
export function shownValue(field: DestinationField, value: string): string {
  if (field.type === 'condition') return conditionText(value);
  return field.choices?.[value] ?? value;
}

/** A tool is known by its source and its name, everything else by a UUID. */
function validId(field: DestinationField, id: string): boolean {
  return field.pick?.kind === 'tool'
    ? id.length <= 400 &&
        /^[0-9a-z-]{1,40}\/[^\s\u0000-\u001f\u007f]+$/iu.test(id)
    : UUID.test(id);
}

/** The values, if each one is a field of this destination and fits it. */
export function checkFields(
  spec: DestinationSpec,
  raw: unknown
): Record<string, string> | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const values: Record<string, string> = {};
  for (const [name, value] of Object.entries(raw)) {
    if (!Object.prototype.hasOwnProperty.call(spec.fields, name)) return null;
    if (!fits(spec.fields[name], value)) return null;
    values[name] = value;
  }
  return values;
}

/**
 * Ids of the objects the values name. Each belongs to a field that picks one
 * and that has a value to show for it, so nothing is chosen unseen.
 */
export function checkChosen(
  spec: DestinationSpec,
  values: Readonly<Record<string, string>>,
  raw: unknown
): Record<string, string> | null {
  const given = raw === undefined || raw === null ? {} : raw;
  if (typeof given !== 'object' || Array.isArray(given)) return null;
  const chosen: Record<string, string> = {};
  for (const [name, id] of Object.entries(given)) {
    if (
      !Object.prototype.hasOwnProperty.call(spec.fields, name) ||
      !spec.fields[name].pick ||
      values[name] === undefined ||
      typeof id !== 'string' ||
      !validId(spec.fields[name], id)
    )
      return null;
    chosen[name] = id;
  }
  return chosen;
}

/** The ids as a suggestion carries them: nothing when nothing is chosen. */
export function withChosen(
  chosen: Record<string, string>
): Pick<AgentSuggestion, 'chosen'> {
  return Object.keys(chosen).length ? { chosen } : {};
}

/** The console's own route, with the chosen ids under its own parameters. */
export function hrefFor(
  suggestion: Pick<AgentSuggestion, 'destination' | 'chosen'>
): string | null {
  const spec = destinationOf(suggestion);
  const url = new URL(spec.href, location.origin);
  for (const [name, field] of Object.entries(spec.fields)) {
    if (!field.pick) continue;
    const id = suggestion.chosen?.[name];
    if (id) url.searchParams.set(field.pick.param, id);
    else if (field.required) return null;
  }
  return url.pathname + url.search;
}

/**
 * The suggestion, if every part is one the console supports. Anything else,
 * including an unknown key, a foreign field or a malformed value, is dropped
 * as a whole rather than trimmed into something the person did not ask for.
 */
export function checkSuggestion(raw: unknown): AgentSuggestion | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  const keys = Object.keys(item)
    .filter((key) => !['move', 'opens', 'chosen'].includes(key))
    .sort()
    .join(',');
  if (keys !== 'destination,draft,id,revision') return null;
  const { id, destination, draft, revision, move, opens } = item;
  const spec = destinationFor(destination);
  if (
    typeof id !== 'string' ||
    !/^[0-9a-f]{32}$/u.test(id) ||
    typeof revision !== 'string' ||
    !revision ||
    !spec ||
    (move !== undefined && typeof move !== 'boolean') ||
    (opens !== undefined && typeof opens !== 'boolean')
  )
    return null;
  const values = checkFields(spec, draft);
  const chosen = values && checkChosen(spec, values, item.chosen);
  if (
    !values ||
    !chosen ||
    // The search box of Set up review takes a repository name, never markup.
    (values.repository !== undefined &&
      (!/^[A-Za-z0-9][A-Za-z0-9._/-]{0,254}$/u.test(values.repository) ||
        values.repository.includes('..')))
  )
    return null;
  return {
    id,
    destination: destination as Destination,
    draft: values,
    revision,
    ...withChosen(chosen),
    ...(move ? { move } : {}),
    ...(opens ? { opens } : {}),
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
    !destinationFor(destination) ||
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

export function destinationOf(
  suggestion: Pick<AgentSuggestion, 'destination'>
): DestinationSpec {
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
 * never replaces it; the person finishes or leaves it first. The form a step
 * asks for is not in its way when it is the one already open.
 */
export function formInProgress(
  root: Document | ShadowRoot = document,
  wanted?: string
): boolean {
  if (root === document && wanted && openForm(wanted)) return false;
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

/** The open dialogs outside the panel, the one on top last. */
function openDialogs(root: Document | ShadowRoot = document): HTMLElement[] {
  const found: HTMLElement[] = [];
  for (const element of root.querySelectorAll<HTMLElement>('*')) {
    if (element.localName === 'preloop-agent-panel') continue;
    if (
      element.localName === 'sl-dialog' &&
      (element as HTMLElement & { open?: boolean }).open
    )
      found.push(element);
    if (element.shadowRoot) found.push(...openDialogs(element.shadowRoot));
  }
  return found;
}

/** The dialog in the way, the one on top. Null when it is a form page. */
export function blockingDialog(): HTMLElement | null {
  const open = openDialogs();
  return open[open.length - 1] ?? null;
}

/**
 * Close the form the person chose to replace, the way its own close button
 * does. A form that asks before it lets entries go still asks. A form page has
 * nothing to close: leaving it is the navigation itself. Nothing else closes:
 * another dialog or form is a choice of its own.
 *
 * @param blocking The dialog that was in the way, or null for a form page.
 * @param wanted The form that opens next, which is never in its own way.
 * @returns False when something is still open.
 */
export async function leaveForm(
  blocking: HTMLElement | null,
  wanted?: string
): Promise<boolean> {
  if (!blocking) return !openDialogs().length;
  if (openDialogs().includes(blocking)) {
    if (blockingDialog() !== blocking) return false;
    blocking.shadowRoot
      ?.querySelector<HTMLElement>('[part~="close-button"]')
      ?.click();
    if (!(await mounted(() => !openDialogs().includes(blocking) || null, 2000)))
      return false;
  }
  return !formInProgress(document, wanted);
}

/** Words that ask for a page and nothing else, in the agent's own grammar. */
const GO =
  /^(?:please )?(?:(?:can|could) you )?(?:please )?(?:open|go to|show(?: me)?|take me to|navigate to|bring up)(?: (?:the|my|our))? (.+?)(?: (?:page|screen|form))?(?: please)?[.!?]*$/iu;

/**
 * The page or form a message asks to open, by the name the console gives it.
 * It needs neither the server nor a model, so it works on a used-up day too.
 */
export function pageAsked(text: string): AgentSuggestion | null {
  const wanted = GO.exec(text.trim().replace(/\s+/gu, ' '))?.[1].toLowerCase();
  if (!wanted) return null;
  const named = Object.entries(DESTINATIONS).find(([, raw]) => {
    const spec: DestinationSpec = raw;
    return (
      spec.label.toLowerCase() === wanted &&
      !Object.values(spec.fields).some((field) => field.required) &&
      !Object.values(spec.fields).some((field) => field.type === 'page')
    );
  });
  return named
    ? {
        id: crypto.randomUUID().replace(/-/gu, ''),
        destination: named[0] as Destination,
        draft: {},
        revision: 'asked-here',
      }
    : null;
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
  values: Record<string, string>;
  at: number;
} | null = null;

export function offerDraft(
  form: string,
  scope: object,
  values: Record<string, string>
): void {
  waiting = { form, scope, values: { ...values }, at: Date.now() };
}

/** Taken once, only by the named form in the same scope, while recent. */
export function takeDraft(
  form: string,
  scope: object | undefined
): Record<string, string> | null {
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
    const entries = Object.entries(s.draft);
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
                  html`<dt>${spec.fields[field].label}</dt>
                    <dd>${shownValue(spec.fields[field], value)}</dd>`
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
