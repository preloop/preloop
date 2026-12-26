import { RunLocation } from '../controllers/run-location';
import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { currentConsoleSession } from '../console-session';
import {
  creationChoices,
  CreationError,
  type FlowChoice,
} from '../flow-creation-api';
import { firstSentence, presetGroups } from './preloop-flow-preset-picker';
import consoleStyles from '../styles/console-styles.css?inline';
import { ConsoleWindowedList } from './console-windowed-list';

export function presetEvent(row: FlowChoice): string {
  const source = row.trigger_event_source;
  if (source === 'chat') return 'Chat connection';
  if (source === 'schedule') return 'Schedule';
  if (source === 'manual') return 'Manual';
  if (source === 'flow_execution') return 'Flow result';
  if (
    source === 'webhook' ||
    !row.trigger_event_types?.length ||
    row.trigger_event_types.every((t) => t === 'webhook')
  )
    return 'Webhook';
  return 'Tracker and repository';
}

export function reviewPreset(row: FlowChoice): boolean {
  return row.slug === 'pull-request-reviewer' && !row.account_id;
}

const choiceStyles = css`
  .bar,
  .choice {
    display: flex;
    align-items: center;
    gap: var(--sl-spacing-medium);
    justify-content: space-between;
  }
  .bar {
    margin-bottom: var(--sl-spacing-small);
  }
  .bar small {
    white-space: nowrap;
  }
  sl-input,
  .choice > span {
    min-width: 0;
    flex: 1;
    white-space: normal;
  }
  .choice {
    padding: var(--sl-spacing-small) var(--sl-spacing-x-small);
    min-height: 44px;
    background: transparent;
    color: inherit;
    width: 100%;
    border: 0;
    cursor: pointer;
    text-align: left;
    font: inherit;
    font-size: var(--console-text-body);
    overflow-wrap: anywhere;
    line-height: 1.45;
  }
  .choice:focus-visible {
    outline: var(--sl-focus-ring);
    outline-offset: -3px;
  }
  .choice:disabled {
    cursor: default;
    color: var(--console-meta-color);
  }
  .choice:hover {
    background: var(--console-hover-tint);
  }
  .choice > sl-icon {
    flex: none;
    color: var(--console-meta-color);
  }
  .description,
  small {
    display: block;
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  .description {
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  strong {
    font-weight: 600;
  }
  @media (max-width: 767px), (pointer: coarse) {
    sl-input,
    sl-button {
      --sl-input-height-small: 44px;
    }
  }
`;

/** Compound rows render in the window's shadow root. */
@customElement('flow-choice-window')
class FlowChoiceWindow extends ConsoleWindowedList<FlowChoice> {
  static styles = [...ConsoleWindowedList.styles, choiceStyles];
}

/** One scoped, windowed picker for each of the potentially long choice lists. */
@customElement('flow-choice-list')
export class FlowChoiceList extends LitElement {
  /** Words where runs go once the server's edition is known. */
  private readonly runLocation = new RunLocation(this);

  @property() kind: 'preset' | 'model' | 'project' | 'flow' = 'preset';
  @property() tracker = '';
  @property() organization = '';
  @property({ attribute: false }) selected: string[] = [];
  @property({ attribute: false }) allowed?: string[];
  @property({ type: Boolean }) persistent = false;
  @state() private rows: FlowChoice[] = [];
  @state() private matched: number | null = null;
  @state() private search = '';
  @state() private busy = true;
  @state() private error = false;
  private generation = 0;
  /** Show a choice the page or the agent made, once. Never move after a click. */
  private reveal = true;
  private timer?: number;
  private release?: () => void;
  private read?: AbortController;

  connectedCallback(): void {
    super.connectedCallback();
    this.release = currentConsoleSession()?.cache.onDispose(() => {
      this.stop();
      this.rows = [];
      this.matched = null;
    });
    if (this.hasUpdated) void this.load();
  }
  private stop(): void {
    this.generation++;
    clearTimeout(this.timer);
    this.read?.abort();
  }
  disconnectedCallback(): void {
    this.stop();
    this.release?.();
    super.disconnectedCallback();
  }
  protected willUpdate(changed: PropertyValues): void {
    if (
      changed.has('tracker') ||
      changed.has('organization') ||
      changed.has('kind')
    ) {
      this.search = '';
      void this.load();
    }
  }
  protected updated(): void {
    if (!this.reveal || this.busy) return;
    const chosen = this.rows.find((row) => this.selected.includes(row.id));
    if (!chosen) return;
    this.reveal = false;
    void this.renderRoot
      .querySelector<FlowChoiceWindow>('flow-choice-window')
      ?.restore({ id: chosen.id, offset: 0 });
  }
  public async load(offset = 0): Promise<void> {
    this.stop();
    const id = this.generation;
    this.read = new AbortController();
    const filters = {
      kind: this.kind,
      offset: String(offset),
      search: this.search.trim(),
      ...(this.tracker ? { tracker_id: this.tracker } : {}),
      ...(this.organization ? { organization_id: this.organization } : {}),
    };
    const cache = currentConsoleSession()?.cache;
    const query = { resource: 'create-' + this.kind, filters };
    const load = (signal: AbortSignal) => creationChoices(filters, signal);
    const previous = this.rows.slice(0, offset);
    const accept = (
      page: Awaited<ReturnType<typeof creationChoices>>
    ): void => {
      this.rows = [...previous, ...page.items];
      this.matched = page.matched;
    };
    this.busy = true;
    this.error = false;
    try {
      const cached = cache?.read(query, load);
      if (cached?.hit) accept(cached.hit.value);
      else if (!offset) {
        this.rows = [];
        this.matched = null;
      }
      const page = await (cached?.refresh ?? load(this.read.signal));
      if (id !== this.generation) return;
      accept(page);
      this.dispatchEvent(
        new CustomEvent('choices-loaded', {
          detail: { rows: this.rows, search: this.search },
        })
      );
    } catch (e) {
      if (id !== this.generation) return;
      this.error = true;
      if (e instanceof CreationError && [401, 403].includes(e.status)) {
        this.rows = [];
        this.matched = null;
        cache?.invalidate(query.resource);
        this.dispatchEvent(
          new CustomEvent('choices-denied', { bubbles: true, composed: true })
        );
      }
    } finally {
      if (id === this.generation) this.busy = false;
    }
  }

  /**
   * Choose the row with this id, or the preset with exactly this name, once
   * the list shows it. A row the page already opened with counts as chosen.
   */
  fillFromAgent(value: string, id?: string): boolean {
    if (id && this.selected.includes(id)) return true;
    if (
      !(this.kind === 'preset' || (this.kind === 'project' && id)) ||
      this.busy ||
      this.error
    )
      return false;
    const wanted = value.trim().toLowerCase();
    const row = this.rows.find((item) =>
      id
        ? item.id === id
        : item.slug === wanted || item.name.toLowerCase() === wanted
    );
    // The reviewer preset has its own setup page, with its own step.
    if (row && !reviewPreset(row)) {
      this.dispatchEvent(new CustomEvent('choice', { detail: row }));
      return true;
    }
    if (!row && !this.search && (this.matched ?? 0) > this.rows.length) {
      this.search = value.trim();
      void this.load();
    }
    return false;
  }

  private facts(row: FlowChoice): string {
    const group = row.account_id
      ? row.origin
        ? 'Based on ' + row.origin
        : 'Your presets'
      : presetGroups([row])[0]?.id === 'security'
        ? 'Security and compliance'
        : '';
    return [
      group,
      row.prerequisite || presetEvent(row),
      row.reads_artifacts ? 'Reads own artifacts' : '',
      row.tool_count
        ? `${row.tool_count} ${row.tool_count === 1 ? 'tool' : 'tools'}`
        : '',
      row.clones ? 'Clones repository' : '',
      row.publishes ? 'Opens pull requests' : '',
      row.supports_persistent === false ? 'New runtime only' : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }
  private option(row: FlowChoice): unknown {
    const selected =
      this.selected.includes(row.id) ||
      (this.kind === 'flow' && this.selected.includes(row.name));
    const hosted = this.kind === 'preset' && reviewPreset(row);
    const blocked =
      (this.persistent && row.supports_persistent === false) ||
      (this.allowed && !this.allowed.includes(row.id));
    const description = hosted
      ? this.runLocation.installation
        ? 'Reviews on a tracker. Runs on this installation, no agent install.'
        : 'Hosted reviews on a tracker. No agent install.'
      : this.kind === 'preset'
        ? firstSentence(row.description)
        : this.kind === 'model'
          ? [
              row.provider_name,
              row.is_default ? 'Account default' : '',
              blocked ? 'Unavailable on this agent' : '',
            ]
              .filter(Boolean)
              .join(' · ')
          : '';
    const name = hosted ? 'Review every pull request' : row.name;
    return html`<button
      type="button"
      class="choice"
      data-agent-pick
      data-id=${row.id}
      aria-pressed=${selected}
      ?disabled=${blocked}
      @focus=${() => this.warm(row)}
      @pointerenter=${() => this.warm(row)}
      @click=${() => {
        this.reveal = false;
        this.dispatchEvent(new CustomEvent('choice', { detail: row }));
      }}
    >
      <span
        ><strong>${name}</strong>
        ${description ? html`<span class="description">${description}</span>` : nothing}
        ${this.kind === 'preset' && row.id !== 'blank' ? html`<small>${this.facts(row)}</small>` : nothing}</span
      >
      ${selected ? html`<sl-badge variant="success" pill>Selected</sl-badge>` : html`<sl-icon name=${this.kind === 'project' ? 'square' : 'chevron-right'}></sl-icon>`}
    </button>`;
  }
  private warm(row: FlowChoice): void {
    if (this.kind === 'preset' && !reviewPreset(row) && row.id !== 'blank')
      this.dispatchEvent(new CustomEvent('warm', { detail: row }));
  }
  render(): unknown {
    const label = {
      preset: 'presets',
      model: 'models',
      project: 'repositories',
      flow: 'flows',
    }[this.kind];
    return html` <div class="bar">
        <sl-input
          size="small"
          clearable
          aria-label=${'Search ' + label}
          placeholder=${'Search ' + label}
          maxlength="200"
          .value=${this.search}
          @sl-input=${(e: Event) => {
            this.stop();
            this.search = (e.target as HTMLInputElement).value;
            this.rows = this.rows.filter((r) =>
              r.name.toLowerCase().includes(this.search.trim().toLowerCase())
            );
            this.busy = true;
            this.matched = null;
            this.timer = window.setTimeout(() => void this.load(), 180);
          }}
          ><sl-icon slot="prefix" name="search"></sl-icon
        ></sl-input>
        <small aria-live="polite"
          >${this.matched === null ? '' : this.matched + ' matching'}</small
        >
      </div>
      ${this.kind === 'preset' ? this.option({ id: 'blank', name: 'Start blank', description: 'Select the agent, trigger and runner yourself.' }) : nothing}
      ${this.error ? html`<p role="alert">Could not load choices. <sl-button size="small" @click=${() => void this.load()}>Retry</sl-button></p>` : nothing}
      ${!this.busy && !this.error && !this.rows.length ? html`<p>${this.search ? 'No matching ' + label + '.' : this.kind === 'preset' ? 'No presets are available here.' : this.kind === 'model' ? 'No eligible models. Add a model or use a compatible private runner.' : this.kind === 'flow' ? 'No available flows.' : 'No repositories available. Check the tracker scope and sync status.'}</p>` : nothing}
      <flow-choice-window
        embedded
        .label=${label}
        .rows=${this.rows}
        .loading=${this.busy && !this.rows.length}
        .fetching=${this.busy}
        .count=${this.matched === null ? undefined : { matched: this.matched }}
        .more=${!this.error && this.rows.length < (this.matched ?? 0)}
        @load-more=${() => {
          if (!this.busy) void this.load(this.rows.length);
        }}
        .present=${(row: FlowChoice) => ({ id: row.id, name: row.name, href: '', facts: [], content: this.option(row) })}
      ></flow-choice-window>`;
  }
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        --console-list-height: min(52dvh, 32rem);
      }
      :host([kind='model']),
      :host([kind='project']),
      :host([kind='flow']) {
        --console-list-height: 14rem;
      }
    `,
    choiceStyles,
  ];
}
