import { approvalRouteSentence } from '../utils/approval-route-label';
import type { EditorSession } from '../utils/editor-session';
import { toolMatchStyles, toolMatchPreview } from './tool-match-preview';
import './code-rule-presets';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { stringify } from 'yaml';
import { getConsoleAuthIdentity } from '../utils/console-auth-identity';
import {
  saveSuggestedRules,
  suggestServerRules,
  type RuleAction,
  type RuleSuggestions,
  type SavedSuggestedRule,
  type SuggestedRule,
  type SuggestionCheck,
} from '../api';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';

type ExampleOutcome = RuleAction | 'existing_policy';

interface SuggestionReview {
  serverId: string;
  identity: string | null;
  controller: AbortController;
}

const OUTCOME_TEXT: Record<ExampleOutcome, string> = {
  existing_policy: 'follows existing policy',
  allow: 'runs',
  require_approval: 'waits for approval',
  deny: 'is blocked',
};

/** Optional transport for a single, scoped plan review. */
export interface PlanSuggestionReview {
  request: typeof suggestServerRules;
  save: (
    data: RuleSuggestions,
    chosen: SuggestedRule[]
  ) => Promise<SavedSuggestedRule[]>;
}

/** Detail of `suggestions-loaded`. */
export interface SuggestionsLoadedDetail {
  /** True when there are rules to offer. */
  offered: boolean;
  /** False when the server has not listed any tools yet. */
  hasTools: boolean;
  /** Why nothing is offered, when the server said. */
  message: string | null;
}

/** Detail of `suggestions-done`. */
export interface SuggestionsDoneDetail {
  /** What saving did; empty when nothing was saved. */
  results: SavedSuggestedRule[];
}

/**
 * "Suggested rules for <server>": the rules a server is offered right after
 * it is added, or later from its row.
 *
 * Every rule arrives already checked by the server (tools and arguments
 * exist, the condition type-checks, example calls through the evaluator).
 * Each is a ticked or unticked sentence; a text box revises the set in plain
 * words; one "Add rules" action saves the ticked ones. The exact rules and
 * YAML stay behind a collapsed section.
 *
 * @fires suggestions-loaded - {@link SuggestionsLoadedDetail}
 * @fires suggestions-done - {@link SuggestionsDoneDetail}, after saving or
 *   when the user moves on without rules.
 */
@customElement('server-rule-suggestions')
export class ServerRuleSuggestions extends LitElement {
  /** The account's MCP server id. */
  @property({ attribute: 'server-id' }) serverId = '';

  /** The server name rules are keyed by, for the YAML. */
  @property({ attribute: 'server-name' }) serverName = '';

  /** How long the server waits for the model before giving up. */
  @property({ type: Number, attribute: 'wait-seconds' }) waitSeconds = 8;

  /** Label of the button that moves on without saving. */
  @property({ attribute: 'skip-label' }) skipLabel = 'Not now';

  /** Keep authoring available when a server has no starter suggestions. */
  @property({ type: Boolean }) authoring = false;

  @property({ attribute: false }) editorSession?: EditorSession;
  @property({ attribute: false }) planReview?: PlanSuggestionReview;

  @state() private _filter = '';
  @state() private _showYaml = false;
  @state() private _showChecks = false;
  @state() private _loading = false;
  @state() private _data: RuleSuggestions | null = null;
  @state() private _rules: SuggestedRule[] = [];
  @state() private _instruction = '';
  @state() private _revising = false;
  @state() private _revisionNote: string | null = null;
  @state() private _saving = false;
  @state() private _error: string | null = null;

  private _review?: SuggestionReview;

  static styles = css`
    ${toolMatchStyles}
    :host {
      display: block;
    }
    h3 {
      font-size: var(--sl-font-size-medium);
      font-weight: 600;
      margin: 0 0 0.25rem;
    }
    .origin,
    .note,
    .covers {
      font-size: var(--sl-font-size-small);
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    .origin {
      margin: 0 0 0.75rem;
    }
    .rules {
      list-style: none;
      margin: 0;
      padding: 0;
      display: grid;
      gap: 0.5rem;
    }
    .rules sl-checkbox::part(label) {
      line-height: 1.4;
    }
    .covers {
      list-style: none;
      margin: 0.75rem 0 0;
      padding: 0;
      display: grid;
      gap: 0.25rem;
    }
    .coverage {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr));
      gap: var(--sl-spacing-medium);
      margin-block: 0.75rem;
    }
    .coverage h4,
    .coverage p {
      margin: 0 0 0.25rem;
    }
    .tool-names {
      list-style: none;
      margin: 0;
      padding: 0;
      max-height: 5.75rem;
      overflow: auto;
      font-size: var(--sl-font-size-small);
    }
    .tool-names li {
      overflow-wrap: anywhere;
      padding-block: 0.125rem;
    }
    .tool-names input {
      accent-color: var(--sl-color-primary-600);
    }
    .checks {
      margin-top: 0.75rem;
      font-size: var(--sl-font-size-small);
    }
    .checks-title {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    .checks ul {
      list-style: none;
      margin: 0.25rem 0 0;
      padding: 0;
    }
    .checks li {
      display: flex;
      justify-content: space-between;
      gap: 1rem;
      padding: 0.2rem 0;
    }
    .check-result {
      display: inline-flex;
      align-items: center;
      gap: 0.5rem;
      flex-wrap: wrap;
      justify-content: flex-end;
    }
    .if-ticked {
      font-size: var(--sl-font-size-x-small);
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    .check-outcome {
      border-radius: var(--sl-border-radius-pill);
      padding: 0 0.5rem;
      font-size: var(--sl-font-size-x-small);
      font-weight: 500;
      white-space: nowrap;
    }
    .check-outcome.allow {
      background: color-mix(
        in srgb,
        var(--sl-color-success-600) 16%,
        transparent
      );
      color: var(--sl-color-success-800);
    }
    .check-outcome.require_approval {
      background: color-mix(
        in srgb,
        var(--sl-color-warning-600) 16%,
        transparent
      );
      color: var(--sl-color-warning-800);
    }
    .check-outcome.deny {
      background: color-mix(
        in srgb,
        var(--sl-color-danger-600) 16%,
        transparent
      );
      color: var(--sl-color-danger-800);
    }
    .revise {
      margin-top: 1rem;
      display: grid;
      gap: 0.5rem;
    }
    .revise-actions {
      display: flex;
      align-items: center;
      gap: 0.75rem;
      flex-wrap: wrap;
    }
    sl-details {
      margin-top: 1rem;
    }
    pre {
      margin: 0;
      font-size: var(--sl-font-size-x-small);
      white-space: pre-wrap;
      word-break: break-word;
    }
    .loading {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      font-size: var(--sl-font-size-small);
    }
    .error {
      color: var(--sl-color-danger-700);
      font-size: var(--sl-font-size-small);
      margin-top: 0.5rem;
    }
    .class-actions {
      position: sticky;
      bottom: 0;
      padding-block: 0.5rem;
      border-top: 1px solid var(--console-hairline);
      background: var(--sl-panel-background-color);
    }
    .actions {
      display: flex;
      justify-content: flex-end;
      gap: 0.5rem;
      margin-top: 1.25rem;
      flex-wrap: wrap;
    }
  `;

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('serverId')) void this._load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this._review?.controller.abort();
  }

  // A response body can settle after abort, even after switching back to
  // the same server. Only the original review may page, publish or finish.
  private _current(review: SuggestionReview): boolean {
    return (
      this.isConnected &&
      !review.controller.signal.aborted &&
      review.serverId === this.serverId &&
      !!review.identity &&
      review.identity === getConsoleAuthIdentity()
    );
  }

  private get requestSuggestions(): typeof suggestServerRules {
    return this.planReview?.request ?? suggestServerRules;
  }

  /** Ask for suggestions for the current server. */
  private async _load(): Promise<void> {
    this._review?.controller.abort();
    const review = {
      serverId: this.serverId,
      identity: getConsoleAuthIdentity(),
      controller: new AbortController(),
    };
    this._review = review;
    this._loading = !!this.serverId && this._current(review);
    this._revising = false;
    this._saving = false;
    this._data = null;
    this._filter = '';
    this._instruction = '';
    this._revisionNote = null;
    this._rules = [];
    this._error = null;
    if (!this._loading) return;
    let data: RuleSuggestions | null = null;
    try {
      const result = await this.requestSuggestions(review.serverId, {
        waitSeconds: this.waitSeconds,
        signal: review.controller.signal,
      });
      if (result.server_id !== review.serverId)
        throw new Error('Suggestions belong to a different server.');
      data = result;
    } catch {
      if (!this._current(review)) return;
      this._error = this.planReview
        ? 'Could not verify suggestions for this server. Try again or return to the preset.'
        : 'Suggestions could not be loaded. Choose tools to add a rule manually.';
    }
    if (!this._current(review)) return;
    this._loading = false;
    this._data = data;
    this._rules = data?.rules ?? [];
    this.dispatchEvent(
      new CustomEvent<SuggestionsLoadedDetail>('suggestions-loaded', {
        detail: {
          offered:
            !!data?.code_presets?.length ||
            (this.authoring && data?.has_tools !== false) ||
            this._rules.length > 0 ||
            (data?.total_tools ?? 0) > 20,
          hasTools: data?.has_tools ?? true,
          message:
            this._error ??
            data?.message ??
            (this._rules.length ? null : 'No suggested rules for this server.'),
        },
        bubbles: true,
        composed: true,
      })
    );
  }

  private _ticked(): SuggestedRule[] {
    return this._rules.filter((r) => r.ticked);
  }

  private _toggle(id: string, on: boolean) {
    this._rules = this._rules.map((r) =>
      r.id === id ? { ...r, ticked: on } : r
    );
  }

  /**
   * What happens to an example call: under the ticked rules, or under every
   * suggested rule when `all` is set.
   */
  private _outcome(check: SuggestionCheck, all = false): ExampleOutcome {
    const ticked = new Set(this._ticked().map((r) => r.id));
    const first = check.matches.find(
      (m) => all || m.rule === 'existing' || ticked.has(m.rule)
    );
    return (
      first?.action ?? (this._data?.tool_class ? 'existing_policy' : 'allow')
    );
  }

  /** Revise the draft through the rule author, in the user's words. */
  private async _revise(): Promise<void> {
    const review = this._review;
    if (!review || !this._current(review) || this._saving) return;
    const instruction = this._instruction.trim();
    if (!instruction || this._revising) return;
    this._revising = true;
    this._revisionNote = null;
    try {
      const options = {
        instruction,
        paged: true,
        draft: this._rules.map(
          ({ tool, expression, action, description, ticked }) => ({
            tool,
            expression,
            action,
            description,
            ticked,
          })
        ),
        waitSeconds: 45,
        signal: review.controller.signal,
      };
      this._revisionNote = 'Checking tools…';
      const data = await this.requestSuggestions(review.serverId, options);
      if (!this._current(review)) return;
      if (data.server_id !== review.serverId)
        throw new Error('Suggestions belong to a different server.');
      let cursor = data.next_tool;
      const seen = new Set<string>();
      while (cursor) {
        if (seen.has(cursor))
          throw new Error('The inventory changed. Try again.');
        seen.add(cursor);
        this._revisionNote = `Checked ${data.checked_tools} of ${data.total_tools} tools…`;
        const page = await this.requestSuggestions(review.serverId, {
          ...options,
          startTool: cursor,
        });
        if (!this._current(review)) return;
        if (
          page.server_id !== review.serverId ||
          page.tool_class !== data.tool_class ||
          page.inventory_version !== data.inventory_version ||
          page.total_tools !== data.total_tools
        )
          throw new Error(page.message || 'The inventory changed. Try again.');
        data.rules.push(...page.rules);
        data.checks.push(...page.checks);
        data.excluded_tools?.push(...(page.excluded_tools ?? []));
        Object.assign((data.excluded_reasons ??= {}), page.excluded_reasons);
        (data.uncertain_tools ??= []).push(...(page.uncertain_tools ?? []));
        data.dropped?.push(...(page.dropped ?? []));
        data.checked_tools = page.checked_tools;
        cursor = page.next_tool;
      }
      if (!data.tool_class && data.rules.length === 0) {
        this._revisionNote =
          data.message || 'Could not make that change. Try other words.';
        return;
      }
      this._data = data;
      this._filter = '';
      this._showChecks = false;
      this._showYaml = false;
      this._rules = data.rules;
      this._instruction = '';
      this._revisionNote = data.message ?? null;
    } catch (err: any) {
      if (!this._current(review)) return;
      this._revisionNote =
        err?.message || 'Could not make that change. Try other words.';
    } finally {
      if (this._current(review)) this._revising = false;
    }
  }

  private async _save(): Promise<void> {
    const review = this._review;
    if (
      !review ||
      !this._current(review) ||
      this._saving ||
      this._revising ||
      (this.planReview && !this._data)
    )
      return;
    const chosen = this._ticked();
    if (chosen.length === 0) {
      this._finish([]);
      return;
    }
    this._saving = true;
    this._error = null;
    const session = this.editorSession;
    const verified = async (): Promise<boolean> =>
      (!session || (await session.verified())) &&
      session === this.editorSession &&
      this._current(review);
    try {
      if (!(await verified())) return;
      const results = this.planReview
        ? await this.planReview.save(this._data!, chosen)
        : await saveSuggestedRules(
            review.serverId,
            chosen.map(({ tool, expression, action, description }) => ({
              tool,
              expression,
              action,
              description,
            })),
            undefined,
            undefined,
            { retryAuth: false }
          );
      if (await verified()) this._finish(results);
    } catch (err: any) {
      if (!this._current(review)) return;
      this._error = err?.message || 'The rules could not be saved.';
    } finally {
      if (this._current(review)) this._saving = false;
    }
  }

  private _finish(results: SavedSuggestedRule[]) {
    this.dispatchEvent(
      new CustomEvent<SuggestionsDoneDetail>('suggestions-done', {
        detail: { results },
        bubbles: true,
        composed: true,
      })
    );
  }

  /** The ticked rules as policy YAML, for people who review policy as code. */
  private _yaml(): string {
    const byTool = new Map<string, SuggestedRule[]>();
    for (const rule of this._ticked()) {
      byTool.set(rule.tool, [...(byTool.get(rule.tool) ?? []), rule]);
    }
    if (byTool.size === 0) return '# No rule is ticked.';
    return stringify({
      tools: [...byTool].map(([name, rules]) => ({
        name,
        source: this.serverName || this._data?.server_label,
        conditions: rules.map((r) => ({
          expression: r.expression || 'true',
          action: r.action,
          ...(r.description ? { description: r.description } : {}),
        })),
      })),
    });
  }

  private _renderCoverage(data: RuleSuggestions) {
    const uncertain = new Set(data.uncertain_tools);
    const search = this._filter.trim().toLowerCase();
    const matches = (name: string) => name.toLowerCase().includes(search);
    const group = (
      title: string,
      names: string[],
      reason: string,
      choices?: Map<string, SuggestedRule>
    ) => {
      const visible = names.filter(matches);
      return html`<section>
        <h4>
          ${title} · ${search ? `${visible.length} of ` : ''}${names.length}
        </h4>
        <p class="note">${reason}</p>
        <ul class="tool-names">
          ${visible.map((name) => {
            const rule = choices?.get(name);
            return html`<li>
              ${
                rule
                  ? html`<label
                      ><input
                        type="checkbox"
                        data-rule-id=${rule.id}
                        .checked=${rule.ticked}
                        @change=${(e: Event) => this._toggle(rule.id, (e.target as HTMLInputElement).checked)}
                      />${name}</label
                    >`
                  : name
              }
            </li>`;
          })}
        </ul>
        ${search && !visible.length ? html`<span class="note">No matches</span>` : nothing}
      </section>`;
    };
    const choices = new Map(this._rules.map((r) => [r.tool, r]));
    const confirmed = [...choices.keys()].filter(
      (name) => !uncertain.has(name)
    );
    const leftOut = new Map<string, string[]>();
    for (const name of data.excluded_tools ?? []) {
      const reason =
        data.excluded_reasons?.[name] ??
        (data.tool_class === 'writes'
          ? 'Marked read-only by the server'
          : 'Outside the requested class');
      if (!leftOut.has(reason)) leftOut.set(reason, []);
      leftOut.get(reason)!.push(name);
    }
    return html`
      <sl-input
        size="small"
        clearable
        label="Find a tool"
        .value=${this._filter}
        @sl-input=${(e: Event) => (this._filter = (e.target as HTMLInputElement).value)}
      ></sl-input>
      <div class="coverage">
        ${group('Suggested for approval', confirmed, data.tool_class === 'writes' ? 'Tools that change data' : 'Tools matching the request', choices)}
        ${
          uncertain.size
            ? group(
                'Included for review',
                [...choices.keys()].filter((name) => uncertain.has(name)),
                'Unknown effect. Selected for approval.',
                choices
              )
            : nothing
        }
        ${[...leftOut].map(([reason, names]) => group('Left out', names, reason))}
        ${!leftOut.size ? group('Left out', [], 'No tools excluded by classification.') : nothing}
      </div>
      ${
        data.dropped?.length
          ? html`<div role="alert">
              <strong>Could not be added</strong>
              <ul>
                ${data.dropped.map((item) => html`<li>${item}</li>`)}
              </ul>
            </div>`
          : nothing
      }
    `;
  }

  render() {
    if (this._loading) {
      return html`
        <div class="loading" data-testid="suggestions-loading">
          <sl-spinner></sl-spinner>
          <span>Finding suggested rules…</span>
        </div>
        <div class="actions">
          <slot name="pick-tools"></slot>
          ${
            this.planReview
              ? nothing
              : html`<sl-button size="small" @click=${() => this._finish([])}
                  >${this.skipLabel}</sl-button
                >`
          }
        </div>
      `;
    }
    const data = this._data;
    if (this.authoring && !data && this._error) {
      return html`<p role="alert">${this._error}</p>
        <div class="revise-actions">
          <sl-button size="small" @click=${() => this._load()}
            >Try again</sl-button
          >
          <slot name="pick-tools"></slot>
        </div>`;
    }
    const presets =
      !this.planReview && data?.code_presets?.length
        ? html`<code-rule-presets
            .editorSession=${this.editorSession}
            .serverId=${this.serverId}
            .presets=${data.code_presets}
            @code-rules-added=${(e: CustomEvent) => this._finish(e.detail.results)}
          ></code-rule-presets>`
        : nothing;
    if (presets !== nothing && !this._rules.length) {
      return html`${presets}<slot name="pick-tools"></slot>`;
    }
    if (
      !data ||
      (!this.authoring &&
        !data.tool_class &&
        this._rules.length === 0 &&
        (data.total_tools ?? 0) <= 20)
    )
      return nothing;
    const renderRules = (rules: SuggestedRule[]) =>
      html` <ul class="rules">
        ${rules.map(
          (rule) => html`
            <li>
              <sl-checkbox
                data-rule-id=${rule.id}
                ?checked=${rule.ticked}
                @sl-change=${(e: Event) =>
                  this._toggle(rule.id, (e.target as HTMLInputElement).checked)}
                >${approvalRouteSentence(rule.sentence)}</sl-checkbox
              >
            </li>
          `
        )}
      </ul>`;
    const revise = html`<div class="revise">
      <sl-textarea
        label=${this.authoring ? 'Describe the rules for this server' : 'Change these in your own words'}
        placeholder=${this.authoring ? 'All tools that change data need approval' : 'Only refunds over $50 need approval'}
        rows="2"
        resize="auto"
        .value=${this._instruction}
        @sl-input=${(e: Event) =>
          (this._instruction = (e.target as HTMLTextAreaElement).value)}
        @keydown=${(e: KeyboardEvent) => {
          if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
            e.preventDefault();
            void this._revise();
          }
        }}
      ></sl-textarea>
      <div class="revise-actions">
        <sl-button
          size="small"
          data-testid="suggestions-revise"
          ?disabled=${!this._instruction.trim()}
          ?loading=${this._revising}
          @click=${() => this._revise()}
          >Preview rules</sl-button
        >
        <slot name="pick-tools"></slot>
        ${
          this._revisionNote
            ? html`<span
                class="note"
                role="status"
                data-testid="suggestions-revision-note"
                >${this._revisionNote}</span
              >`
            : nothing
        }
      </div>
    </div>`;
    if (this.authoring && !data.tool_class && !this._rules.length) {
      return html`<section data-testid="rule-suggestions">
        ${this.planReview ? html`<p class="note">${data.code_presets?.length ? 'Open the server in Tools to review inspection presets.' : data.message || 'No suggestions for this server. You can describe a rule below.'}</p>` : nothing}
        ${revise}
      </section>`;
    }
    const ticked = this._ticked().length;
    const server = this.serverName || data.server_label;
    return html`
      <section data-testid="rule-suggestions">
        ${presets}
        <h3>
          ${data.tool_class ? `${ticked} of ${data.total_tools} tools selected for approval` : `Suggested rules for ${server}`}
        </h3>
        ${
          data.origin_line && !data.tool_class
            ? html`<p class="origin" data-testid="suggestions-origin">
                ${data.origin_line}
              </p>`
            : nothing
        }
        ${
          data.tool_class
            ? this._renderCoverage(data)
            : html`${toolMatchPreview(
                this._ticked().map((rule) => ({
                  ...rule,
                  server,
                  conditional: !['', 'true'].includes(
                    rule.expression?.trim().toLowerCase() ?? ''
                  ),
                }))
              )}${renderRules(this._rules)}`
        }
        ${
          data.origin === 'catalog' && data.message
            ? html`<p class="note">${data.message}</p>`
            : nothing
        }
        <ul class="covers" data-testid="suggestions-covers">
          ${data.reads_line ? html`<li>${data.reads_line}</li>` : nothing}
          <li>${data.otherwise_line}</li>
        </ul>
        ${data.tool_class && data.checks.length ? html`<sl-details summary=${`Example: ${data.checks[0].label} ${OUTCOME_TEXT[this._outcome(data.checks[0])]}`} @sl-show=${() => (this._showChecks = true)} @sl-hide=${() => (this._showChecks = false)}>${this._showChecks ? this._renderChecks(data.checks) : nothing}</sl-details>` : this._renderChecks(data.checks)}
        ${data.tool_class ? html`<sl-details summary="Revise the instruction">${revise}</sl-details>` : revise}
        <sl-details
          summary="YAML"
          data-testid="suggestions-yaml"
          @sl-show=${() => (this._showYaml = true)}
          @sl-hide=${() => (this._showYaml = false)}
        >
          ${!data.tool_class || this._showYaml ? html`<pre>${this._yaml()}</pre>` : nothing}
        </sl-details>
        ${
          this._error
            ? html`<div class="error" role="alert">${this._error}</div>`
            : nothing
        }
        <div class=${data.tool_class ? 'actions class-actions' : 'actions'}>
          ${
            this.planReview
              ? nothing
              : html`<sl-button
                  size="small"
                  data-testid="suggestions-skip"
                  ?disabled=${this._saving}
                  @click=${() => this._finish([])}
                  >${this.skipLabel}</sl-button
                >`
          }
          <sl-button
            size="small"
            variant="primary"
            data-testid="suggestions-save"
            ?loading=${this._saving}
            ?disabled=${this._revising}
            @click=${() => this._save()}
            >${
              ticked
                ? data.tool_class
                  ? `Save ${ticked} approval rule${ticked === 1 ? '' : 's'}`
                  : `Add ${ticked === 1 ? 'rule' : `${ticked} rules`}`
                : 'Continue without rules'
            }</sl-button
          >
        </div>
      </section>
    `;
  }

  /** Example calls under the ticked rules, as the evaluator decided them. */
  private _renderChecks(checks: SuggestionCheck[]) {
    if (checks.length === 0) return nothing;
    return html`
      <div class="checks" data-testid="suggestions-checks">
        <span class="checks-title">Checked against</span>
        <ul>
          ${checks.map((check) => {
            const outcome = this._outcome(check);
            const suggested = this._outcome(check, true);
            return html`<li>
              <span>${check.label}</span>
              <span class="check-result">
                ${
                  suggested !== outcome
                    ? html`<span class="if-ticked"
                        >if ticked: ${OUTCOME_TEXT[suggested]}</span
                      >`
                    : nothing
                }
                <span class="check-outcome ${outcome}"
                  >${OUTCOME_TEXT[outcome]}</span
                >
              </span>
            </li>`;
          })}
        </ul>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'server-rule-suggestions': ServerRuleSuggestions;
  }
}
