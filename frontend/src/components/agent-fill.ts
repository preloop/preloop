/**
 * Fill an open form for the person, and mark every value that was filled.
 *
 * The form stays the one the console always opens, with its own checks and
 * its own Save. It only names its controls: `data-agent-form` on the form,
 * with the form id of the destination registry, and `data-agent-field` on
 * each control that may be filled. A form that brought back its own draft has
 * `data-agent-restored` instead. This module sets those controls and
 * nothing else. It never submits, never moves to the next step of a form,
 * never fills a password and never replaces what a person entered.
 *
 * Values live in this module's memory only. They are dropped when the form
 * closes, the console session changes, or a newer step opens a form.
 */
import {
  DESTINATIONS,
  type Destination,
} from '../services/console-destinations';

export const FILLED_MARK = 'Filled by Preloop agent';

/** How long a form may take to appear before its values are dropped. */
export const FILL_WAIT_MS = 15_000;
/** Later steps of a form show their controls when the person gets there. */
const LOOK_EVERY_MS = 250;

/** A control that is not one input sets this to take a value itself. */
export interface FillTarget {
  /**
   * False while the value cannot be applied yet. The id is there when the
   * value names one object: it is that object and no other of the same name.
   */
  fillFromAgent?: (value: string, id?: string) => boolean;
  /** Whether a value taken before is still what the form holds. */
  holdsFromAgent?: (value: string) => boolean;
}

type Control = HTMLElement & {
  value?: unknown;
  type?: string;
  disabled?: boolean;
  helpText?: string;
  updateComplete?: Promise<unknown>;
} & FillTarget;

/** The GitHub step uses the tracker form, so both names mean one form. */
const SAME_FORM: Readonly<Record<string, string>> = {
  'github.connect': 'tracker.connect',
};

export function formName(form: string | undefined): string {
  return form ? (SAME_FORM[form] ?? form) : '';
}

/** Every match below a root, through open shadow roots. */
function* deep(
  root: ParentNode,
  selector: string
): Generator<HTMLElement, void> {
  // A form can be a component itself, with its controls in its own shadow.
  if (root instanceof Element && root.shadowRoot)
    yield* deep(root.shadowRoot, selector);
  for (const element of root.querySelectorAll<HTMLElement>('*')) {
    if (element.matches(selector)) yield element;
    if (element.shadowRoot) yield* deep(element.shadowRoot, selector);
  }
}

function first(root: ParentNode, selector: string): HTMLElement | null {
  return deep(root, selector).next().value ?? null;
}

/** The mounted form of this destination, if the person has it open. */
export function openForm(form: string | undefined): HTMLElement | null {
  const name = formName(form);
  return name ? first(document.body, `[data-agent-form="${name}"]`) : null;
}

/**
 * The mounted form of this destination that came back with its own saved
 * draft. What is in it is the person's, so nothing is filled into it.
 */
export function restoredForm(form: string | undefined): HTMLElement | null {
  const name = formName(form);
  return name ? first(document.body, `[data-agent-restored="${name}"]`) : null;
}

/** Controls a person changed in this tab, whatever opened the form. */
const touched = new WeakSet<Element>();
let applying = false;

function fieldIn(event: Event): Element | undefined {
  return event
    .composedPath()
    .find(
      (node): node is Element =>
        node instanceof Element && node.hasAttribute('data-agent-field')
    );
}

function onEdit(event: Event): void {
  if (applying) return;
  const control = fieldIn(event);
  if (!control) return;
  if (
    event.type === 'click' &&
    !event
      .composedPath()
      .some((n) => n instanceof Element && n.hasAttribute('data-agent-pick'))
  )
    return;
  // Shoelace also reports the value we just set, once it has rendered it.
  const field = control.getAttribute('data-agent-field') ?? '';
  const set = active?.filled.get(field);
  if (set !== undefined && text(control as Control) === set) return;
  touched.add(control);
  active?.edited.add(field);
  unmark(control);
}

for (const kind of [
  'input',
  'change',
  'click',
  'sl-input',
  'sl-change',
  'sl-clear',
  'sl-select',
])
  window.addEventListener(kind, onEdit, true);

interface Fill {
  form: string;
  root: HTMLElement | null;
  values: Map<string, string>;
  /** Ids of the objects some values name, by field. */
  chosen: Readonly<Record<string, string>>;
  /** What was set, by field, to recognize it when a step shows it again. */
  filled: Map<string, string>;
  edited: Set<string>;
  focus: boolean;
  seen: boolean;
  until: number;
}

let active: Fill | null = null;
let timer: number | undefined;
const marks = new WeakMap<Element, HTMLElement>();

function unmark(control: Element): void {
  marks.get(control)?.remove();
  marks.delete(control);
}

/** Drop the values and stop looking. Marks stay with the form they are in. */
export function stopFill(): void {
  window.clearTimeout(timer);
  active = null;
}

function text(control: Control): string {
  return typeof control.value === 'string' ? control.value : '';
}

function options(control: Control): HTMLElement[] {
  return [...control.querySelectorAll<HTMLElement>('option, sl-option')];
}

/** The option's own value for a value, or for the name the option shows. */
function choice(control: Control, value: string): string | null {
  const wanted = value.trim().toLowerCase();
  let named: string | null = null;
  for (const option of options(control)) {
    const own = String((option as HTMLElement & { value?: string }).value);
    if ((option as HTMLOptionElement).disabled) continue;
    if (own === value) return own;
    const name = option.dataset.agentName ?? option.textContent ?? '';
    if (name.trim().toLowerCase() === wanted) named ??= own;
  }
  return named;
}

function isChoice(control: Control): boolean {
  return ['select', 'sl-select'].includes(control.localName);
}

function announce(control: Control): void {
  const names = control.localName.startsWith('sl-')
    ? ['sl-input', 'sl-change']
    : ['input', 'change'];
  for (const name of names)
    control.dispatchEvent(new Event(name, { bubbles: true, composed: true }));
}

/** Set one control. False means: not now, look again later. */
function set(control: Control, value: string, id?: string): string | null {
  if (control.fillFromAgent)
    return control.fillFromAgent(value, id) ? value : null;
  if (control.disabled || control.type === 'password') return null;
  // Already so: saying it changed would make the form reset what depends on it.
  if (text(control) === value) return value;
  if (id && text(control) === id) return id;
  let next = value;
  if (isChoice(control)) {
    // With an id, a different object of the same name is not a match.
    const found = choice(control, id ?? value);
    if (found === null) return null;
    next = found;
  } else if (control.localName === 'sl-radio-group') {
    const radio = control.querySelector<HTMLInputElement>(
      `sl-radio[value="${CSS.escape(value)}"]`
    );
    if (!radio || radio.disabled) return null;
  } else if (
    // A person's own words stay. A default the form wrote may be replaced.
    text(control) !== '' &&
    !control.hasAttribute('data-agent-default')
  )
    return null;
  control.value = next;
  announce(control);
  return next;
}

function mark(control: Control, field: string, root: HTMLElement): void {
  // A note the form draws from the draft is not an entry of its own.
  if (control.hasAttribute('data-agent-plain')) return;
  if (marks.get(control)?.isConnected) return;
  const note = document.createElement('span');
  note.dataset.agentFilled = field;
  note.setAttribute('role', 'note');
  note.textContent = FILLED_MARK;
  Object.assign(note.style, {
    display: 'inline-block',
    width: 'fit-content',
    marginTop: '4px',
    padding: '1px 8px',
    borderRadius: '4px',
    fontSize: 'var(--console-text-eyebrow, 11px)',
    lineHeight: '1.5',
    color: 'var(--console-body-color, inherit)',
    background:
      'color-mix(in srgb, var(--console-action, #2563eb) 16%, transparent)',
  });
  const place = first(root, `[data-agent-mark="${field}"]`);
  if (place) place.append(note);
  else if (['sl-input', 'sl-textarea', 'sl-select'].includes(control.localName))
    // The form control's own help line keeps the mark in its label group and
    // is read with the field. Help the form already gives stays beside it.
    if (
      control.querySelector(':scope > [slot="help-text"]') ||
      control.helpText
    )
      control.after(note);
    else {
      note.slot = 'help-text';
      control.append(note);
    }
  else control.after(note);
  marks.set(control, note);
}

function look(): void {
  window.clearTimeout(timer);
  const fill = active;
  if (!fill) return;
  const root = fill.root?.isConnected ? fill.root : openForm(fill.form);
  if (!root) {
    // Closed, or never opened: its values are not kept for another form.
    if (fill.seen || Date.now() > fill.until) return stopFill();
    timer = window.setTimeout(look, LOOK_EVERY_MS);
    return;
  }
  fill.root = root;
  fill.seen = true;
  for (const [field, value] of fill.values) {
    if (fill.edited.has(field)) continue;
    const control = first(
      root,
      `[data-agent-field="${field}"]`
    ) as Control | null;
    if (!control || touched.has(control)) continue;
    const before = fill.filled.get(field);
    if (before !== undefined) {
      // A later step can show the same value again, as a control of its own.
      // A picker does not ask for this: Back must not choose for the person.
      if (
        control.hasAttribute('data-agent-again') &&
        !marks.get(control)?.isConnected &&
        !control.fillFromAgent?.(before, fill.chosen[field])
      )
        continue;
      if (
        control.holdsFromAgent
          ? control.holdsFromAgent(before)
          : control.fillFromAgent || text(control) === before
      )
        mark(control, field, root);
      else unmark(control);
      continue;
    }
    applying = true;
    let result: string | null = null;
    try {
      result = set(control, value, fill.chosen[field]);
    } finally {
      applying = false;
    }
    if (result === null) continue;
    fill.filled.set(field, result);
    mark(control, field, root);
  }
  if (fill.focus) {
    // What the person does next: the connect button, or the empty token.
    const next = first(root, '[data-agent-next]');
    if (next) {
      fill.focus = false;
      void Promise.resolve((next as Control).updateComplete).then(() =>
        // After the dialog has settled its own first focus.
        window.setTimeout(() => {
          if (next.isConnected) next.focus();
        }, 120)
      );
    }
  }
  timer = window.setTimeout(look, LOOK_EVERY_MS);
}

/**
 * Fill the form of a destination while it is open.
 *
 * @param destination The step's destination.
 * @param values Values by field name. A field outside the registry is dropped.
 * @param chosen Ids of the objects some of the values name, by field name.
 */
export function startFill(
  destination: Destination,
  values: Readonly<Record<string, string>>,
  chosen: Readonly<Record<string, string>> = {}
): void {
  stopFill();
  const spec = DESTINATIONS[destination];
  if (!spec.form) return;
  // The GitHub step is the tracker form with GitHub chosen.
  const wanted: Readonly<Record<string, string>> =
    destination === 'draft.github.connect' ? { provider: 'github' } : values;
  const fields =
    destination === 'draft.github.connect'
      ? ['provider']
      : Object.keys(spec.fields);
  active = {
    form: spec.form,
    root: null,
    values: new Map(
      // In the registry's order: a provider first, then what depends on it.
      fields
        .filter((name) => typeof wanted[name] === 'string')
        .map((name) => [name, wanted[name]])
    ),
    chosen,
    filled: new Map(),
    edited: new Set(),
    focus: true,
    seen: false,
    until: Date.now() + FILL_WAIT_MS,
  };
  look();
}

/**
 * Fields the open form shows but did not take the value of: the person has an
 * entry of their own there, or what the value names is not in the list.
 */
export function unfilled(): string[] {
  const { root, values, filled } = active ?? {};
  if (!root?.isConnected || !values || !filled) return [];
  return [...values.keys()].filter(
    (field) =>
      !filled.has(field) && first(root, `[data-agent-field="${field}"]`)
  );
}

/** Wait for something the page is still mounting. Null when it never comes. */
export async function mounted<T>(
  find: () => T | null,
  wait = 4000
): Promise<T | null> {
  const until = Date.now() + wait;
  for (;;) {
    const found = find();
    if (found || Date.now() > until) return found;
    await new Promise((resolve) => window.setTimeout(resolve, 50));
  }
}

/** A mounted page component by tag, through open shadow roots. */
export function page(tag: string): HTMLElement | null {
  return first(document.body, tag);
}
