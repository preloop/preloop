import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { disclose, motionSettled } from '../console-motion';
import consoleStyles from '../styles/console-styles.css?inline';
import { consoleDialogStyles } from '../styles/console-dialog';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import type SlSelect from '@shoelace-style/shoelace/dist/components/select/select.js';
import { DirectoryError, request, type Totals } from './tool-directory';

export type OutcomeKey =
  'allowed' | 'approval' | 'blocked' | 'depends' | 'unknown';
export type ToolKind = 'read' | 'change' | 'unmarked';
export type RuleAccess = 'write' | 'propose' | null;

/** What the server says about one tool. The client never works it out. */
export interface ToolOutcomeFields {
  outcome?: OutcomeKey;
  outcome_reason?: string;
  caller_rules?: {
    id: string;
    caller: { label: string; kind: string };
    action: string;
    is_enabled: boolean;
  }[];
  control?: 'choose' | 'rule' | 'none';
  rule_id?: string | null;
  kind?: ToolKind;
  description?: string;
}

interface OutcomeTool extends ToolOutcomeFields {
  id: string;
  name: string;
  source_id: string;
}

export interface OutcomeTotals extends Totals {
  groups?: Partial<Record<ToolKind, Partial<Record<OutcomeKey, number>>>>;
  rule_access?: RuleAccess;
}

interface ReviewItem {
  id: string;
  name: string;
  from: OutcomeKey;
  reason?: string;
  rule_id?: string | null;
}

interface Review {
  outcome: OutcomeKey;
  route: string | null;
  changes: ReviewItem[];
  unchanged: ReviewItem[];
  kept: ReviewItem[];
  revision: string;
  /** None of several routes is the default, so the person picks one. */
  routes?: Route[];
}

interface Route {
  id: string;
  name: string;
}

export type SavedOutcome = ToolOutcomeFields & { id: string; name: string };

/** Unsaved picks. `depends` and `unknown` are answers, never choices. */
const choices = [
  ['allowed', 'Allow'],
  ['approval', 'Ask'],
  ['blocked', 'Block'],
] as const;
type Choice = (typeof choices)[number][0];

export const outcomeWords: Record<OutcomeKey, string> = {
  allowed: 'Allowed',
  approval: 'Needs approval',
  blocked: 'Blocked',
  depends: 'Depends',
  unknown: 'Cannot tell',
};
export const outcomeFilter: string[][] = Object.entries(outcomeWords);

export const kinds: readonly (readonly [ToolKind, string])[] = [
  ['read', 'Reads'],
  ['change', 'Changes'],
  ['unmarked', 'Not marked'],
];
/** The server's own mark, in front of a tool's description. */
export const kindWords: Record<ToolKind, string> = {
  read: 'Read',
  change: 'Change',
  unmarked: 'Not marked',
};
const kindTools: Record<ToolKind, string> = {
  read: 'tools marked as reads',
  change: 'tools marked as changes',
  unmarked: 'tools that are not marked',
};

/** Literal variants keep the console chip check able to verify each tone. */
export function outcomeChip(outcome?: OutcomeKey): unknown {
  switch (outcome) {
    case 'allowed':
      return html`<sl-badge class="chip" pill variant="success"
        >Allowed</sl-badge
      >`;
    case 'approval':
      return html`<sl-badge class="chip" pill variant="warning"
        >Needs approval</sl-badge
      >`;
    case 'blocked':
      return html`<sl-badge class="chip" pill variant="neutral"
        >Blocked</sl-badge
      >`;
    case 'depends':
      return html`<sl-badge class="chip" pill variant="neutral"
        >Depends</sl-badge
      >`;
    default:
      return html`<sl-badge class="chip" pill variant="neutral"
        >Cannot tell</sl-badge
      >`;
  }
}

/** `700 allowed, 12 need approval`, without the outcomes nobody has. */
export function outcomeCounts(
  counts: Partial<Record<OutcomeKey, number>>
): string {
  const words: [OutcomeKey, string, string][] = [
    ['allowed', 'allowed', 'allowed'],
    ['approval', 'needs approval', 'need approval'],
    ['blocked', 'blocked', 'blocked'],
    ['depends', 'depends', 'depend on the call'],
    ['unknown', 'cannot tell', 'cannot tell'],
  ];
  return words
    .filter(([key]) => counts[key])
    .map(([key, one, many]) =>
      [counts[key]!.toLocaleString(), counts[key] === 1 ? one : many].join(' ')
    )
    .join(', ');
}

const tools = (n: number): string =>
  n.toLocaleString() + (n === 1 ? ' tool' : ' tools');

/** What the reader is about to cause, in the words of the list. */
function effect(what: string, outcome: OutcomeKey, route: string | null) {
  if (outcome === 'allowed') return `${what} will run without asking anyone.`;
  if (outcome === 'blocked') return `${what} will be refused.`;
  return (
    `${what} will wait for approval.` + (route ? ` They go to ${route}.` : '')
  );
}

const path = (server: string, step: string): string =>
  '/mcp-servers/' + encodeURIComponent(server) + '/tool-outcomes/' + step;
const post = <T>(
  server: string,
  step: string,
  body: unknown,
  signal?: AbortSignal
): Promise<T> =>
  request<T>(path(server, step), {
    method: 'POST',
    body: JSON.stringify(body),
    signal,
  });

const problem = (error: unknown): string =>
  error instanceof Error && error.message
    ? error.message
    : 'Could not complete the change. Try again.';

const routeMissing = (error: unknown): boolean =>
  error instanceof DirectoryError && error.code === 'approval_route_missing';

const routesLink = html`<a href="/console/inbox/approval-routes"
  >Approval routes</a
>`;

function routePicker(
  routes: Route[],
  chosen: string,
  disabled: boolean,
  pick: (id: string) => void
): unknown {
  return html`<sl-select
    class="route"
    size="small"
    hoist
    label="Approval route"
    placeholder="Choose who approves"
    .value=${chosen}
    ?disabled=${disabled}
    @sl-change=${(event: Event) =>
      pick(String((event.target as SlSelect).value))}
    >${routes.map(
      ({ id, name }) => html`<sl-option value=${id}>${name}</sl-option>`
    )}</sl-select
  >`;
}

const controlStyles = css`
  .route {
    max-width: 22rem;
  }
  :host {
    --target: 32px;
    display: block;
    min-width: 0;
    white-space: normal;
    font-size: var(--console-text-body);
  }
  fieldset {
    display: inline-flex;
    margin: 0;
    padding: 2px;
    gap: 2px;
    min-width: 0;
    border: 1px solid var(--console-hairline);
    border-radius: var(--sl-border-radius-medium);
  }
  legend {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .choice {
    position: relative;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-height: calc(var(--target) - 6px);
    padding-inline: var(--sl-spacing-small);
    border-radius: var(--sl-border-radius-small);
    font-size: var(--console-text-meta);
    color: var(--console-meta-color);
    cursor: pointer;
    white-space: nowrap;
  }
  .choice input {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    margin: 0;
    opacity: 0;
    cursor: pointer;
  }
  .choice:hover {
    background: var(--console-hover-tint);
  }
  .choice:has(:checked) {
    background: var(--sl-color-neutral-200);
    color: var(--sl-color-neutral-900);
    font-weight: 600;
  }
  .choice:has(:focus-visible) {
    outline: var(--sl-focus-ring);
    outline-offset: 1px;
  }
  .choice:has(:disabled) {
    opacity: 0.6;
  }
  sl-button {
    --sl-input-height-small: var(--target);
    --sl-input-font-size-small: var(--console-text-body);
  }
  a,
  .link {
    color: var(--console-link-color);
    display: inline-flex;
    align-items: center;
    min-height: var(--target);
  }
  .link {
    font: inherit;
    background: none;
    border: 0;
    padding: 0;
    cursor: pointer;
  }
  .link:hover {
    text-decoration: underline;
  }
  small,
  .meta {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
    line-height: 1.45;
  }
  p {
    margin: 0;
  }
  @media (max-width: 767px), (pointer: coarse) {
    :host {
      --target: 44px;
    }
  }
`;

function picker(
  label: string,
  name: string,
  current: Choice | undefined,
  disabled: boolean,
  pick: (choice: Choice) => void
): unknown {
  return html`<fieldset ?disabled=${disabled}>
    <legend>${label}</legend>
    ${choices.map(
      ([value, word]) =>
        html`<label class="choice"
          ><input
            type="radio"
            name=${name}
            value=${value}
            .checked=${current === value}
            @change=${() => pick(value)}
          />${word}</label
        >`
    )}
  </fieldset>`;
}

const isChoice = (outcome?: OutcomeKey): outcome is Choice =>
  choices.some(([key]) => key === outcome);

/** One tool: what happens when an agent calls it, and the way to change it. */
@customElement('tool-outcome')
export class ToolOutcome extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    controlStyles,
    css`
      :host {
        padding-block: var(--sl-spacing-x-small);
      }
      .row {
        display: grid;
        grid-template-columns: 7.5rem minmax(0, 1fr) auto;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        align-items: center;
      }
      .reason {
        overflow-wrap: anywhere;
        line-height: 1.45;
      }
      .side {
        display: flex;
        align-items: center;
        justify-content: flex-end;
        gap: var(--sl-spacing-small);
      }
      .draft {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        margin-block-start: var(--sl-spacing-x-small);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        border-radius: var(--sl-border-radius-medium);
        background: var(--console-hover-tint);
      }
      .draft > :first-child {
        flex: 1 1 14rem;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .done {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0 var(--sl-spacing-small);
      }
      :host {
        container-type: inline-size;
      }
      @container (max-width: 520px) {
        .row {
          grid-template-columns: auto minmax(0, 1fr);
        }
        .draft > :first-child {
          flex-basis: 100%;
        }
        .side {
          grid-column: 1 / -1;
          justify-content: space-between;
          flex-wrap: wrap;
        }
      }
    `,
  ];

  @property({ attribute: false }) tool!: OutcomeTool;
  @property({ attribute: false }) access: RuleAccess = null;
  /** The reader may open a rule. */
  @property({ type: Boolean }) rules = false;
  /** The reader may test a call for anyone in the account. */
  @property({ type: Boolean }) test = false;
  @state() private draft?: Choice;
  @state() private review?: Review;
  @state() private routes: Route[] = [];
  @state() private route = '';
  @state() private noRoute = false;
  @state() private error = '';
  @state() private saving = false;
  @state() private done = '';
  @state() private undo?: unknown;
  private read?: AbortController;

  disconnectedCallback(): void {
    this.read?.abort();
    super.disconnectedCallback();
  }

  /** On a phone the question can open below the edge of the list. */
  protected updated(changed: Map<PropertyKey, unknown>): void {
    if (
      (changed.has('review') && this.review) ||
      (changed.has('error') && this.error)
    )
      void this.revealDraft();
  }

  private async revealDraft(): Promise<void> {
    const box = this.renderRoot.querySelector<HTMLElement>('.draft');
    if (!box) return;
    await motionSettled(box);
    box.scrollIntoView({ block: 'nearest' });
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    const before = changed.get('tool') as OutcomeTool | undefined;
    if (!before || before.id === this.tool.id) return;
    this.reset();
    this.done = '';
    this.undo = undefined;
  }

  private reset(): void {
    this.read?.abort();
    this.draft = this.review = undefined;
    this.routes = [];
    this.route = this.error = '';
    this.noRoute = false;
  }

  private pick = async (choice: Choice): Promise<void> => {
    this.reset();
    this.done = '';
    this.undo = undefined;
    if (choice === this.tool.outcome) return;
    this.draft = choice;
    await this.check();
  };

  private chooseRoute = (id: string): void => {
    if (!id || id === this.route) return;
    this.route = id;
    void this.check();
  };

  private async check(): Promise<void> {
    this.read?.abort();
    this.review = undefined;
    const { signal } = (this.read = new AbortController());
    try {
      const review = await post<Review>(
        this.tool.source_id,
        'review',
        {
          outcome: this.draft,
          tools: [this.tool.id],
          ...(this.route ? { approval_workflow_id: this.route } : {}),
        },
        signal
      );
      if (signal.aborted) return;
      if (review.routes) this.routes = review.routes;
      if (review.changes.length === 1) this.review = review;
      else
        this.error = review.kept.length
          ? 'This tool now has its own rules. Open the rule to change it.'
          : 'The rules already do this. Reload the list.';
    } catch (error) {
      if (signal.aborted) return;
      this.noRoute = routeMissing(error);
      this.error = problem(error);
    }
  }

  private focusCurrent(): void {
    void this.updateComplete.then(() => {
      const find = (selector: string): HTMLElement | null =>
        this.renderRoot.querySelector<HTMLElement>(selector);
      (find('input:checked') ?? find('input') ?? find('a, button'))?.focus({
        preventScroll: true,
      });
    });
  }

  private cancel = (): void => {
    this.reset();
    this.focusCurrent();
  };

  private announce(items: SavedOutcome[]): void {
    const saved = items.find((item) => item.id === this.tool.id);
    if (saved) this.tool = { ...this.tool, ...saved };
    this.dispatchEvent(
      new CustomEvent('outcomes-changed', {
        detail: items,
        bubbles: true,
        composed: true,
      })
    );
  }

  private confirm = async (): Promise<void> => {
    const { review, tool } = this;
    if (!review || review.routes || this.saving) return;
    const propose = this.access === 'propose';
    this.saving = true;
    this.error = '';
    const body = {
      outcome: review.outcome,
      tools: [tool.id],
      revision: review.revision,
      ...(this.route ? { approval_workflow_id: this.route } : {}),
    };
    try {
      if (propose) {
        await post(tool.source_id, 'propose', body);
        this.reset();
        this.done = 'Sent for review. Nothing changes until it is accepted.';
      } else {
        const saved = await post<{ items: SavedOutcome[]; undo: unknown }>(
          tool.source_id,
          'apply',
          body
        );
        this.reset();
        this.announce(saved.items);
        // The word comes from the server's answer, not from the click.
        const now = saved.items[0]?.outcome;
        this.done = now ? 'Saved. Now ' + outcomeWords[now].toLowerCase() : '';
        this.undo = saved.undo ?? undefined;
      }
    } catch (error) {
      this.review = undefined;
      this.error = problem(error);
    }
    this.saving = false;
    // The control was disabled until now, and the pressed button may be gone.
    this.focusCurrent();
  };

  private revert = async (): Promise<void> => {
    if (!this.undo || this.saving) return;
    this.saving = true;
    this.error = '';
    try {
      const saved = await post<{ items: SavedOutcome[] }>(
        this.tool.source_id,
        'undo',
        this.undo
      );
      this.undo = undefined;
      this.announce(saved.items);
      this.done = 'Undone.';
    } catch (error) {
      this.undo = undefined;
      this.done = '';
      this.error = problem(error);
    }
    this.saving = false;
    this.focusCurrent();
  };

  private change(): unknown {
    const { tool } = this;
    if (tool.control === 'rule')
      return this.rules
        ? html`<a
            href=${tool.rule_id ? '/console/rules?rule=' + encodeURIComponent(tool.rule_id) : '/console/rules?tool=' + encodeURIComponent(tool.name)}
            aria-label=${'Open the rule for ' + tool.name}
            >Open rule</a
          >`
        : nothing;
    if (tool.control !== 'choose' || !this.access) return nothing;
    return picker(
      'When an agent calls ' + tool.name,
      'outcome-' + tool.id,
      this.draft ?? (isChoice(tool.outcome) ? tool.outcome : undefined),
      this.saving,
      (choice) => void this.pick(choice)
    );
  }

  private pending(): unknown {
    if (this.error)
      return html`<div class="draft">
        <span role="alert"
          >${this.error} ${this.noRoute ? routesLink : nothing}</span
        >
        <sl-button size="small" @click=${this.cancel}>Close</sl-button>
      </div>`;
    const { draft, review } = this;
    const propose = this.access === 'propose';
    return html`<div class="draft">
      <span role="status"
        >${
          review?.routes
            ? `Who approves calls to ${this.tool.name}?`
            : review
              ? (propose ? 'If accepted: ' : '') +
                effect('Calls to ' + this.tool.name, draft!, review.route)
              : 'Checking what this changes…'
        }</span
      >
      ${this.routes.length ? routePicker(this.routes, this.route, this.saving, this.chooseRoute) : nothing}
      <sl-button
        size="small"
        variant="primary"
        ?disabled=${!review || !!review.routes}
        ?loading=${this.saving}
        @click=${this.confirm}
        >${propose ? 'Propose' : 'Confirm'}</sl-button
      >
      <sl-button size="small" ?disabled=${this.saving} @click=${this.cancel}
        >Cancel</sl-button
      >
    </div>`;
  }

  render(): unknown {
    const { tool } = this;
    return html`<div class="row">
        <span>${outcomeChip(tool.outcome)}</span>
        <span class="reason meta"
          >${tool.outcome_reason}
          ${
            this.rules
              ? tool.caller_rules?.map((rule) => {
                  const summary = `Only ${rule.caller.label} · ${rule.caller.kind} · ${rule.action === 'allow' ? 'Allow' : rule.action === 'deny' ? 'Block' : 'Ask'}${rule.is_enabled ? '' : ' (off)'}`;
                  const params = new URLSearchParams({
                    tool: tool.name,
                    source: tool.source_id,
                    rule: rule.id,
                    editor: 'advanced',
                  });
                  if (this.access === 'propose')
                    params.set('intent', 'propose');
                  return html`<div>
                    ${this.access ? html`<a href=${'/console/rules/edit?' + params}>${summary}</a>` : summary}
                  </div>`;
                })
              : nothing
          }
        </span>
        <span class="side">
          ${
            this.test
              ? html`<button
                  type="button"
                  class="link"
                  aria-label=${'Test a call to ' + tool.name + '. Nothing runs'}
                  @click=${() =>
                    this.dispatchEvent(
                      new CustomEvent('test-call', {
                        detail: tool,
                        bubbles: true,
                        composed: true,
                      })
                    )}
                >
                  Test a call
                </button>`
              : nothing
          }
          ${this.change()}
        </span>
      </div>
      ${disclose(this.error || this.draft, () => this.pending())}
      ${
        this.done
          ? html`<div class="done">
              <small role="status">${this.done}</small>
              ${
                this.undo
                  ? html`<button
                      type="button"
                      class="link"
                      ?disabled=${this.saving}
                      aria-label=${'Undo the change to ' + tool.name}
                      @click=${this.revert}
                    >
                      Undo
                    </button>`
                  : nothing
              }
            </div>`
          : nothing
      }`;
  }
}

/** Counts per group and one reviewed change for a whole group. */
@customElement('tool-groups')
export class ToolGroups extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    controlStyles,
    css`
      .groups {
        display: grid;
        grid-template-columns: repeat(3, minmax(0, 1fr));
        gap: var(--sl-spacing-small);
      }
      .group {
        display: grid;
        gap: var(--sl-spacing-2x-small);
        align-content: start;
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        border-radius: var(--sl-border-radius-large);
        background: var(--console-surface);
        min-width: 0;
      }
      .group[data-current] {
        box-shadow: inset 0 0 0 1px var(--console-action);
      }
      .head {
        font-weight: 600;
        text-decoration: none;
        justify-self: start;
        text-align: left;
      }
      .head span {
        color: var(--console-meta-color);
        font-weight: 400;
        margin-inline-start: var(--sl-spacing-x-small);
        font-variant-numeric: tabular-nums;
      }
      .group small {
        min-height: 1.45em;
      }
      .set {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        align-self: end;
      }
      .skeleton {
        height: calc(var(--target) + 5.2rem);
      }
      .note {
        display: block;
        margin-block-start: var(--sl-spacing-x-small);
      }
      sl-dialog {
        --width: 38rem;
      }
      details {
        border-top: 1px solid var(--console-hairline);
      }
      summary {
        cursor: pointer;
        min-height: var(--target);
        align-content: center;
      }
      ul {
        max-height: 14rem;
        overflow: auto;
        margin: 0 0 var(--sl-spacing-small);
        padding-inline-start: var(--sl-spacing-large);
      }
      li {
        overflow-wrap: anywhere;
        line-height: 1.55;
      }
      .fields {
        display: grid;
        gap: var(--sl-spacing-small);
      }
      footer {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        justify-content: flex-end;
      }
      @media (max-width: 767px) {
        .groups {
          grid-template-columns: minmax(0, 1fr);
        }
        .group {
          grid-template-columns: minmax(0, 1fr) auto;
          align-items: center;
          padding-block: var(--sl-spacing-x-small);
        }
        .group small {
          grid-row: 2;
          grid-column: 1 / -1;
        }
        .set > span {
          display: none;
        }
        .skeleton {
          height: calc(var(--target) + 2.5rem);
        }
      }
    `,
  ];

  @property() server = '';
  @property() serverName = '';
  @property({ attribute: false }) totals?: OutcomeTotals;
  @property() kind = '';
  /** A search hides tools, so a change of the whole group would surprise. */
  @property({ type: Boolean }) filtered = false;
  @state() private target?: { kind: ToolKind; outcome: Choice };
  @state() private review?: Review;
  @state() private routes: Route[] = [];
  @state() private route = '';
  @state() private noRoute = false;
  @state() private error = '';
  @state() private saving = false;
  @state() private message = '';
  private read?: AbortController;

  disconnectedCallback(): void {
    this.read?.abort();
    super.disconnectedCallback();
  }

  private open = (kind: ToolKind, outcome: Choice): Promise<void> => {
    this.target = { kind, outcome };
    this.routes = [];
    this.route = this.message = '';
    return this.check();
  };

  private chooseRoute = (id: string): void => {
    if (!id || id === this.route) return;
    this.route = id;
    void this.check();
  };

  private check = async (): Promise<void> => {
    this.read?.abort();
    this.review = undefined;
    this.error = '';
    this.noRoute = false;
    const { signal } = (this.read = new AbortController());
    try {
      const review = await post<Review>(
        this.server,
        'review',
        {
          ...this.target,
          ...(this.route ? { approval_workflow_id: this.route } : {}),
        },
        signal
      );
      if (signal.aborted) return;
      if (review.routes) this.routes = review.routes;
      this.review = review;
    } catch (error) {
      if (signal.aborted) return;
      this.noRoute = routeMissing(error);
      this.error = problem(error);
    }
  };

  private close = (): void => {
    if (this.saving) return;
    this.read?.abort();
    const { kind, outcome } = this.target ?? {};
    this.target = this.review = undefined;
    this.error = '';
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>(
          `[data-kind="${kind}"] input[value="${outcome}"]`
        )
        ?.focus({ preventScroll: true })
    );
  };

  private confirm = async (): Promise<void> => {
    const { review, target } = this;
    if (!review || review.routes || !target || this.saving) return;
    const propose = this.totals?.rule_access === 'propose';
    this.saving = true;
    this.error = '';
    let items: SavedOutcome[] | undefined;
    try {
      const answer = await post<{ items?: SavedOutcome[] }>(
        this.server,
        propose ? 'propose' : 'apply',
        {
          ...target,
          revision: review.revision,
          ...(this.route ? { approval_workflow_id: this.route } : {}),
        }
      );
      items = answer.items ?? [];
    } catch (error) {
      this.review = undefined;
      this.error = problem(error);
    } finally {
      this.saving = false;
    }
    if (!items) return;
    const counts: Partial<Record<OutcomeKey, number>> = {};
    for (const { outcome } of items)
      if (outcome) counts[outcome] = (counts[outcome] ?? 0) + 1;
    this.message = propose
      ? 'Sent for review. Nothing changes until it is accepted.'
      : `Saved for ${tools(items.length)}. Now ${outcomeCounts(counts)}.`;
    this.close();
    if (!propose)
      this.dispatchEvent(
        new CustomEvent('outcomes-changed', {
          detail: items,
          bubbles: true,
          composed: true,
        })
      );
  };

  private list(title: string, items: ReviewItem[], open = false): unknown {
    if (!items.length) return nothing;
    return html`<details ?open=${open}>
      <summary>${title}</summary>
      <ul>
        ${items.map(
          (item) =>
            html`<li>
              ${item.name}
              <small
                >${item.reason ? `${item.reason}.` : 'Currently ' + outcomeWords[item.from].toLowerCase()}
              </small>
              ${item.reason && item.rule_id ? html`<a href=${'/console/rules?rule=' + encodeURIComponent(item.rule_id)}>Open rule</a>` : nothing}
            </li>`
        )}
      </ul>
    </details>`;
  }

  private dialog(): unknown {
    const { target, review } = this;
    if (!target) return nothing;
    const propose = this.totals?.rule_access === 'propose';
    const count = review?.changes.length ?? 0;
    const tooMany = propose && count > 100;
    return html`<sl-dialog
      open
      label=${(propose ? 'Propose a change' : 'Review the change') + (this.serverName ? ' · ' + this.serverName : '')}
      @sl-request-close=${(event: Event) => {
        if (event.target !== event.currentTarget) return;
        event.preventDefault();
        this.close();
      }}
    >
      <div class="fields">
        ${this.error ? html`<p role="alert">${this.error} ${this.noRoute ? routesLink : nothing} <sl-button size="small" @click=${this.check}>Check again</sl-button></p>` : nothing}
        ${!review && !this.error ? html`<p role="status">Checking what this changes…</p>` : nothing}
        ${this.routes.length ? routePicker(this.routes, this.route, this.saving, this.chooseRoute) : nothing}
        ${
          review
            ? html`<p role="status">
                  ${
                    review.routes && count
                      ? `Choose who approves calls to ${tools(count)}.`
                      : count
                        ? (propose ? 'If accepted: ' : '') +
                          effect(
                            `Calls to ${tools(count)}`,
                            target.outcome,
                            review.route
                          )
                        : `Nothing to change in the ${kindTools[target.kind]}.`
                  }
                </p>
                ${tooMany ? html`<p role="alert">A proposal holds up to 100 tools. Change them one by one, or ask an account admin.</p>` : nothing}
                ${this.list(tools(count) + ' will change', review.changes, true)}
                ${this.list(`${tools(review.kept.length)} will stay as ${review.kept.length === 1 ? 'it is' : 'they are'}`, review.kept, true)}
                ${this.list(tools(review.unchanged.length) + ' already set this way', review.unchanged)}`
            : nothing
        }
      </div>
      <footer slot="footer">
        <sl-button size="small" ?disabled=${this.saving} @click=${this.close}
          >Cancel</sl-button
        >
        <sl-button
          size="small"
          variant="primary"
          ?disabled=${!count || tooMany || !!review?.routes}
          ?loading=${this.saving}
          @click=${this.confirm}
          >${propose ? 'Propose' : 'Change'}
          ${count ? tools(count) : ''}</sl-button
        >
      </footer>
    </sl-dialog>`;
  }

  render(): unknown {
    const groups = this.totals?.groups;
    const access = this.totals?.rule_access;
    return html`<div class="groups" role="group" aria-label="Groups of tools">
        ${kinds.map(([kind, label]) => {
          if (!groups)
            return html`<div class="group skeleton" aria-hidden="true"></div>`;
          const counts = groups[kind] ?? {};
          const total = Object.values(counts).reduce((a, b) => a + b, 0);
          const current = this.kind === kind;
          return html`<div
            class="group"
            data-kind=${kind}
            ?data-current=${current}
          >
            <button
              type="button"
              class="link head"
              aria-pressed=${current}
              @click=${() =>
                this.dispatchEvent(
                  new CustomEvent('kind-picked', {
                    detail: current ? '' : kind,
                  })
                )}
            >
              ${label}<span>${total.toLocaleString()}</span>
            </button>
            <small>${outcomeCounts(counts) || 'None'}</small>
            ${
              access && total && !this.filtered
                ? html`<div class="set">
                    <span class="meta" aria-hidden="true">Set all</span>
                    ${picker(
                      `Change all ${kindTools[kind]}`,
                      'group-' + kind,
                      this.target?.kind === kind
                        ? this.target.outcome
                        : undefined,
                      this.saving,
                      (choice) => void this.open(kind, choice)
                    )}
                  </div>`
                : nothing
            }
          </div>`;
        })}
      </div>
      <small class="note"
        >Grouped by what the server says about each tool. Preloop does not check
        it.
        ${access && this.filtered ? 'Clear the filters to change a whole group.' : nothing}</small
      >
      ${this.message ? html`<p role="status">${this.message}</p>` : nothing}
      ${this.dialog()}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'tool-outcome': ToolOutcome;
    'tool-groups': ToolGroups;
  }
}
