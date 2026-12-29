/**
 * Sensitive data tab of the Policies page.
 *
 * A plain form over the `sensitive_data` policy block: which data types to
 * look for, what to do when one is found, where to look, which tools keep
 * only references, the classifiers that judge meaning with a local model
 * (#2760), a test box, a plain-language summary and the YAML it will write. Saving hands the full policy document to the page, which runs it
 * through the same diff and import path as the YAML editor so versioning and
 * audit are unchanged.
 */
import { runsOnThisInstallation } from '../utils/run-location';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  getClassifierStatus,
  getSensitiveDataTypes,
  testClassifier,
  testSensitiveData,
  type ClassifierStatusResponse,
  type ClassifierTestResponse,
  type SensitiveDataTestResponse,
  type SensitiveDataTypeInfo,
} from '../api';
import {
  unifiedYamlDiff,
  yamlDocumentsEqual,
} from '../utils/yaml-unified-diff';
import { redactionReach, redactionReachStyles } from '../utils/redaction-reach';
import {
  ACTION_LABELS,
  ALL_TARGETS,
  TARGET_LABELS,
  blockToForm,
  blockYaml,
  emptyClassifier,
  emptyForm,
  MAX_CLASSIFIERS,
  formErrors,
  formToBlock,
  readSensitiveData,
  rekeyType,
  segments,
  effectiveTypes,
  scannedTypes,
  storedForm,
  summarize,
  withSensitiveData,
  type ApproverView,
  type ClassifierForm,
  type ScopeMode,
  type SensitiveDataForm,
  type SensitiveTarget,
  type TypeAction,
} from '../utils/sensitive-data-policy';

/** Server-side cap on the test endpoint's `text` field. */
export const TEST_TEXT_LIMIT = 20_000;

export interface AgentOption {
  id: string;
  name: string;
}

const NATIONAL_ID_LOCALES: Record<string, string> = {
  us: 'United States (SSN)',
  de: 'Germany (tax id)',
  uk: 'United Kingdom (NI number)',
  fr: 'France (NIR)',
  nl: 'Netherlands (BSN)',
};

const APPROVER_VIEWS: Record<ApproverView, string> = {
  redacted:
    'Approvers see the tool name, kept fields, key names and sizes. The raw input is never stored.',
  original_until_decided:
    'Approvers see the raw input in the console while the request is pending. It is kept encrypted and deleted when the request is decided.',
};

@customElement('sensitive-data-panel')
export class SensitiveDataPanel extends LitElement {
  /** The active policy as exported YAML. */
  @property({ type: Boolean, reflect: true }) compact = false;
  @property({ type: Boolean }) testOnly = false;
  @property({ type: String }) policyYaml = '';
  @property({ type: Array }) agents: AgentOption[] = [];
  @property({ type: Array }) tools: string[] = [];
  @property({ type: Array }) servers: string[] = [];
  @property({ type: Boolean }) saving = false;
  @property({ type: Boolean }) readonly = false;
  /** Set by the page when the agent or server pickers could not load. */
  @property({ type: String }) optionsError = '';

  @state() private _types: SensitiveDataTypeInfo[] = [];
  @state() private _typesError = '';
  @state() private _form: SensitiveDataForm = emptyForm();
  @state() private _original: unknown = undefined;
  @state() private _parseError = '';
  @state() private _dirty = false;
  @state() private _showErrors = false;
  @state() private _testText = '';
  @state() private _testing = false;
  @state() private _testError = '';
  @state() private _testResult: SensitiveDataTestResponse | null = null;
  @state() private _testedText = '';
  /** The compact form keeps its sections closed until one is needed. */
  @state() private _adding = false;
  @state() private _classifierStatus: ClassifierStatusResponse | null = null;
  @state() private _classifierStatusError = '';
  /** '' runs the deterministic detectors; a name runs that classifier. */
  @state() private _testWith = '';
  @state() private _classifierResult: ClassifierTestResponse | null = null;

  static styles = css`
    ${redactionReachStyles}
    :host {
      display: block;
      color: var(--sl-color-neutral-900);
    }
    section {
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: var(--sl-border-radius-medium, 6px);
      padding: 1rem 1.25rem;
      margin-bottom: 1rem;
    }
    h3 {
      margin: 0 0 0.25rem;
      font-size: 1rem;
    }
    .hint {
      color: var(--sl-color-neutral-600);
      font-size: 0.875rem;
      margin: 0 0 0.75rem;
    }
    .type-row {
      display: grid;
      grid-template-columns: minmax(14rem, 1fr) auto;
      gap: 0.5rem 1rem;
      align-items: center;
      padding: 0.5rem 0;
      border-top: 1px solid var(--sl-color-neutral-100);
    }
    .hint.type-rule {
      margin: 0;
      max-width: 22rem;
    }
    .type-row:first-of-type {
      border-top: none;
    }
    .type-label {
      font-weight: 600;
    }
    .type-desc {
      display: block;
      color: var(--sl-color-neutral-600);
      font-size: 0.85rem;
    }
    code,
    .example {
      font-family: var(--sl-font-mono, monospace);
      font-size: 0.85rem;
    }
    fieldset.segmented {
      display: inline-flex;
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 999px;
      padding: 2px;
      margin: 0;
    }
    fieldset.segmented legend {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip: rect(0 0 0 0);
    }
    fieldset.segmented label {
      padding: 0.2rem 0.75rem;
      border-radius: 999px;
      cursor: pointer;
      font-size: 0.85rem;
    }
    fieldset.segmented input {
      position: absolute;
      opacity: 0;
    }
    fieldset.segmented label:has(input:checked) {
      background: var(--sl-color-primary-600);
      color: var(--sl-color-neutral-0);
    }
    fieldset.segmented label:has(input:focus-visible) {
      outline: 2px solid var(--sl-color-primary-500);
      outline-offset: 1px;
    }
    .inline {
      display: flex;
      flex-wrap: wrap;
      gap: 0.75rem;
      align-items: center;
    }
    .stack {
      display: flex;
      flex-direction: column;
      gap: 0.5rem;
    }
    .entry {
      border: 1px dashed var(--sl-color-neutral-300);
      border-radius: 6px;
      padding: 0.75rem;
      margin-bottom: 0.75rem;
    }
    input[type='text'],
    textarea,
    select {
      font: inherit;
      padding: 0.35rem 0.5rem;
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 4px;
      background: var(--sl-color-neutral-0);
      color: inherit;
    }
    select[multiple] {
      min-width: 16rem;
      min-height: 6rem;
    }
    textarea {
      width: 100%;
      box-sizing: border-box;
      min-height: 5rem;
    }
    input[aria-invalid='true'] {
      border-color: var(--sl-color-danger-600);
    }
    .error {
      color: var(--sl-color-danger-700);
      font-size: 0.85rem;
    }
    button {
      font: inherit;
      padding: 0.35rem 0.85rem;
      border-radius: 4px;
      border: 1px solid var(--sl-color-neutral-300);
      background: var(--sl-color-neutral-0);
      color: inherit;
      cursor: pointer;
    }
    button.primary {
      background: var(--sl-color-primary-600);
      border-color: var(--sl-color-primary-600);
      color: var(--sl-color-neutral-0);
    }
    button:disabled {
      opacity: 0.6;
      cursor: not-allowed;
    }
    mark {
      border-radius: 3px;
      padding: 0 2px;
      background: var(--sl-color-warning-200);
    }
    mark .tag {
      font-size: 0.7rem;
      margin-left: 0.25rem;
      color: var(--sl-color-neutral-700);
    }
    pre {
      background: var(--sl-color-neutral-50);
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: 4px;
      padding: 0.75rem;
      overflow: auto;
      white-space: pre-wrap;
      font-size: 0.8rem;
      margin: 0.25rem 0 0;
    }
    .actions {
      display: flex;
      gap: 0.5rem;
      justify-content: flex-end;
    }
    .classifier-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr));
      gap: 0.75rem;
      margin-bottom: 0.75rem;
    }
    .classifier-grid label,
    .classifier-field {
      display: flex;
      flex-direction: column;
      gap: 0.25rem;
      font-size: 0.875rem;
    }
    .classifier-head {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 0.5rem;
      align-items: baseline;
      margin-bottom: 0.5rem;
    }
    .classifier-status {
      font-size: 0.85rem;
      color: var(--sl-color-neutral-600);
    }
    .status-ok {
      color: var(--sl-color-success-700);
      font-weight: 600;
    }
    .status-bad {
      color: var(--sl-color-danger-700);
      font-weight: 600;
    }
    .sub-entry {
      display: grid;
      grid-template-columns: minmax(10rem, 1fr) minmax(12rem, 2fr) auto;
      gap: 0.5rem;
      align-items: start;
      margin-bottom: 0.5rem;
    }
    .sub-entry.example-row {
      grid-template-columns: minmax(12rem, 3fr) auto minmax(9rem, 1fr) auto;
    }
    input[type='number'] {
      font: inherit;
      padding: 0.35rem 0.5rem;
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 4px;
      background: var(--sl-color-neutral-0);
      color: inherit;
      width: 6rem;
    }
    dl.verdict {
      display: grid;
      grid-template-columns: max-content 1fr;
      gap: 0.25rem 1rem;
      margin: 0.5rem 0 0;
      font-size: 0.875rem;
    }
    :host([compact]) {
      overflow-wrap: anywhere;
      min-width: 0;
    }
    :host([compact]) :is(input, textarea, select, button) {
      max-width: 100%;
      min-width: 0;
      box-sizing: border-box;
      min-height: var(--target);
    }
    :host([compact]) summary {
      min-height: var(--target);
      align-content: center;
      cursor: pointer;
    }
    @media (max-width: 767px) {
      :host([compact])
        :is(.type-row, .sub-entry, .sub-entry.example-row, dl.verdict) {
        grid-template-columns: minmax(0, 1fr);
      }
    }
    dl.verdict dt {
      color: var(--sl-color-neutral-600);
    }
    dl.verdict dd {
      margin: 0;
    }
    .reach {
      margin-top: 1rem;
    }
  `;

  connectedCallback() {
    super.connectedCallback();
    void this._loadTypes();
    void this._loadClassifierStatus();
  }

  private async _loadClassifierStatus() {
    try {
      this._classifierStatus = await getClassifierStatus();
      this._classifierStatusError = '';
    } catch (err: any) {
      this._classifierStatus = null;
      this._classifierStatusError =
        err?.message || 'Failed to load classifier status';
    }
  }

  /** Classifiers saved in the active policy; the test endpoint reads those. */
  private get _savedClassifiers(): string[] {
    return blockToForm(this._original).classifiers.map((item) => item.name);
  }

  willUpdate(changed: Map<string, unknown>) {
    if (changed.has('policyYaml') && !this._dirty) {
      this._loadFromPolicy();
    }
    // A save can add a classifier or change its model: refresh its status.
    if (changed.has('policyYaml') && changed.get('policyYaml') !== undefined) {
      void this._loadClassifierStatus();
    }
  }

  /** Reset the form to the active policy (after a save or on Revert). */
  reset() {
    this._dirty = false;
    this._showErrors = false;
    this._loadFromPolicy();
  }

  private _loadFromPolicy() {
    try {
      this._original = readSensitiveData(this.policyYaml);
      this._form = blockToForm(this._original);
      this._parseError = '';
    } catch (err: any) {
      this._parseError = err?.message || 'The active policy file is invalid.';
      this._original = undefined;
      this._form = emptyForm();
    }
  }

  private async _loadTypes() {
    try {
      const response = await getSensitiveDataTypes();
      this._types = response.types;
      this._typesError = '';
    } catch (err: any) {
      this._typesError = err?.message || 'Failed to load sensitive data types';
    }
  }

  private _update(mutate: (form: SensitiveDataForm) => void) {
    const next = structuredClone(this._form);
    mutate(next);
    this._form = next;
    this._dirty = true;
  }

  /** Start one more classifier and go to its name. An empty one is reused. */
  async addClassifier(): Promise<void> {
    if (!this.hasUpdated) await this.updateComplete;
    this._adding = true;
    const list = this._form.classifiers;
    let index = list.findIndex((item) => !item.name.trim());
    if (index < 0) {
      if (this.readonly || list.length >= MAX_CLASSIFIERS) return;
      index = list.length;
      this._update((form) => {
        form.classifiers.push(emptyClassifier());
      });
    }
    await this.updateComplete;
    const name = this.renderRoot.querySelectorAll<HTMLElement>(
      '[data-testid="classifier-name"]'
    )[index];
    name?.scrollIntoView({ block: 'center' });
    name?.focus({ preventScroll: true });
  }

  private get _block() {
    return formToBlock(this._form, this._original);
  }

  private get _errors() {
    return formErrors(
      this._form,
      this._types.filter((type) => type.builtin).map((type) => type.id)
    );
  }

  private get _labels(): Record<string, string> {
    const labels: Record<string, string> = {};
    for (const type of this._types) labels[type.id] = type.label;
    for (const agent of this.agents) labels[agent.id] = agent.name;
    return labels;
  }

  /** Server types plus custom names drafted here and not yet saved. */
  private get _allTypes(): SensitiveDataTypeInfo[] {
    const known = new Set(this._types.map((type) => type.id));
    const drafted = [
      ...this._form.customPatterns.map((item) => ({
        name: item.name.trim(),
        desc: 'Custom pattern',
        example: item.regex,
      })),
      ...this._form.keywords.map((item) => ({
        name: item.name.trim(),
        desc: 'Keyword list',
        example: item.terms.join(', '),
      })),
    ]
      .filter((item) => item.name && !known.has(item.name))
      .map((item) => ({
        id: item.name,
        label: item.name,
        description: item.desc,
        example: item.example,
        locales: [],
        checksum: false,
        builtin: false,
      }));
    return [...this._types, ...drafted];
  }

  private _proposedYaml(): string {
    return withSensitiveData(this.policyYaml, this._block);
  }

  private _save = () => {
    this._showErrors = true;
    if (Object.keys(this._errors).length) return;
    let yaml: string;
    try {
      yaml = this._proposedYaml();
    } catch (err: any) {
      this._parseError = err?.message || 'Could not build the policy file.';
      return;
    }
    this.dispatchEvent(
      new CustomEvent('sensitive-data-save', {
        detail: { yaml },
        bubbles: true,
        composed: true,
      })
    );
  };

  private _revert = () => this.reset();

  private _runTest = async () => {
    const text = this._testText;
    if (!text.trim()) {
      this._testError = 'Paste some sample text first.';
      this._testResult = null;
      this._classifierResult = null;
      return;
    }
    this._testing = true;
    this._testError = '';
    if (this._testWith) {
      this._testResult = null;
      try {
        this._classifierResult = await testClassifier(this._testWith, text);
      } catch (err: any) {
        this._classifierResult = null;
        this._testError = this.compact
          ? 'Cannot tell yet. The detector could not complete this check.'
          : err?.message || 'The test failed.';
      } finally {
        this._testing = false;
      }
      return;
    }
    this._classifierResult = null;
    try {
      const types = scannedTypes(this._form);
      const detectors = this._block?.detectors;
      this._testResult = await testSensitiveData({
        text,
        ...(types.length ? { types } : {}),
        ...(detectors ? { config: detectors } : {}),
      });
      this._testedText = text;
    } catch (err: any) {
      this._testResult = null;
      this._testError = this.compact
        ? 'Cannot tell yet. The detector could not complete this check.'
        : err?.message || 'The test failed.';
    } finally {
      this._testing = false;
    }
  };

  render() {
    if (this.testOnly) return this._renderTest();
    const errors = this._showErrors ? this._errors : {};
    return html`
      ${
        this._parseError
          ? html`<p class="error" role="alert">
              Could not read the active policy: ${this._parseError}
            </p>`
          : nothing
      }
      ${
        this.optionsError
          ? html`<p
              class="error"
              role="alert"
              data-testid="sensitive-options-error"
            >
              ${this.optionsError}
            </p>`
          : nothing
      }
      ${
        this.compact
          ? html` ${this._renderSummary()}
              <details>
                <summary>Data types and locales</summary>
                ${this._renderTypes()}
              </details>
              <details>
                <summary>Patterns and keywords</summary>
                ${this._renderCustom(errors)}
              </details>
              <details>
                <summary>Scope and direction</summary>
                ${this._renderWhere(errors)}
              </details>
              <details>
                <summary>Reference-only records</summary>
                ${this._renderReferences(errors)}
              </details>
              <details ?open=${this._adding}>
                <summary>Classifiers</summary>
                ${this._renderClassifiers(errors)}
              </details>
              <details>
                <summary>Test detector</summary>
                ${this._renderTest()}
              </details>
              <details>
                <summary>Review file</summary>
                ${this._renderYaml()}
              </details>`
          : html`${this._renderTypes()} ${this._renderCustom(errors)}
            ${this._renderWhere(errors)} ${this._renderReferences(errors)}
            ${this._renderClassifiers(errors)} ${this._renderTest()}
            ${this._renderSummary()} ${this._renderYaml()}`
      }
      <div class="actions">
        <button
          type="button"
          @click=${this._revert}
          ?disabled=${!this._dirty || this.saving}
        >
          Revert
        </button>
        <button
          type="button"
          class="primary"
          data-testid="sensitive-save"
          @click=${this._save}
          ?disabled=${this.readonly || this.saving || !this._dirty}
        >
          ${this.saving ? 'Saving…' : 'Review and save'}
        </button>
      </div>
      ${
        this._showErrors && Object.keys(this._errors).length
          ? html`<p class="error" role="alert">
              Fix the highlighted fields before saving.
            </p>`
          : nothing
      }
    `;
  }

  private _renderTypes() {
    const types = this._allTypes;
    return html`<section aria-labelledby="sd-types">
      <h3 id="sd-types">Data types</h3>
      <p class="hint">
        Pick what to look for and what happens when it is found. Detect only
        reports a match, Redact puts <code>[REDACTED:type]</code> in place of
        the value, Block stops the call.
      </p>
      ${
        this._typesError
          ? html`<p class="error" role="alert">${this._typesError}</p>`
          : nothing
      }
      ${types.map((type) => this._renderTypeRow(type))}
      ${
        Object.values(this._form.types).includes('redact')
          ? redactionReach(
              this._form.on,
              this._form.redactLive,
              (live) =>
                this._update((form) => {
                  form.redactLive = live;
                }),
              [this._form.types.email, this._form.types.phone].includes(
                'redact'
              )
                ? this._form.restoreTo
                : undefined,
              (routes) =>
                this._update((form) => {
                  form.restoreTo = routes;
                })
            )
          : nothing
      }
      ${
        this._showErrors && this._errors.restore
          ? html`<p class="error" role="alert">${this._errors.restore}</p>`
          : nothing
      }
      ${
        this._form.types['national_id']
          ? html`<fieldset class="inline" aria-describedby="sd-locale-hint">
              <legend>National id countries</legend>
              <span id="sd-locale-hint" class="hint"
                >None checked means every country.</span
              >
              ${Object.entries(NATIONAL_ID_LOCALES).map(
                ([code, label]) =>
                  html`<label
                    ><input
                      type="checkbox"
                      name="locale"
                      .value=${code}
                      .checked=${this._form.locales.includes(code)}
                      @change=${(e: Event) =>
                        this._update((form) => {
                          const on = (e.target as HTMLInputElement).checked;
                          form.locales = on
                            ? [...form.locales, code]
                            : form.locales.filter((item) => item !== code);
                        })}
                    />
                    ${label}</label
                  >`
              )}
            </fieldset>`
          : nothing
      }
    </section>`;
  }

  private _renderTypeRow(type: SensitiveDataTypeInfo) {
    const action = this._form.types[type.id];
    const id = `type-${type.id}`;
    // A hand-written rule already acts on this type. The form shows that and
    // leaves the rule to the YAML: a console rule for the same type would be
    // a duplicate (#2824).
    const handWritten = action ? undefined : this._form.handWritten[type.id];
    return html`<div class="type-row" data-type=${type.id}>
      <label for=${id}>
        <input
          id=${id}
          type="checkbox"
          .checked=${!!action || !!handWritten}
          ?disabled=${!!handWritten}
          aria-describedby=${handWritten ? `${id}-rule` : nothing}
          @change=${(e: Event) =>
            this._update((form) => {
              if ((e.target as HTMLInputElement).checked) {
                form.types[type.id] = 'notify';
              } else {
                delete form.types[type.id];
              }
            })}
        />
        <span class="type-label">${type.label}</span>
        <span class="type-desc"
          >${type.description}${
            type.example
              ? html` Example: <span class="example">${type.example}</span>`
              : nothing
          }</span
        >
      </label>
      ${
        action
          ? html`<fieldset class="segmented">
              <legend>Action for ${type.label}</legend>
              ${(['notify', 'redact', 'deny'] as TypeAction[]).map(
                (value) =>
                  html`<label
                    ><input
                      type="radio"
                      name="action-${type.id}"
                      .value=${value}
                      .checked=${action === value}
                      @change=${() =>
                        this._update((form) => {
                          form.types[type.id] = value;
                        })}
                    />${ACTION_LABELS[value]}</label
                  >`
              )}
            </fieldset>`
          : handWritten
            ? html`<span class="hint type-rule" id="${id}-rule"
                >${
                  handWritten.action in ACTION_LABELS
                    ? `${ACTION_LABELS[handWritten.action as TypeAction]}, set`
                    : 'Set'
                }
                by the rule
                <code>${handWritten.ruleId || 'without an id'}</code> in the
                policy file. Edit that rule there.</span
              >`
            : html`<span></span>`
      }
    </div>`;
  }

  private _renderCustom(errors: Record<string, string>) {
    const nameError = (index: number, name: string) =>
      errors[`name-${index}-${name.trim()}`];
    const keywordOffset = this._form.customPatterns.length;
    return html`<section aria-labelledby="sd-custom">
      <h3 id="sd-custom">Custom patterns and keyword lists</h3>
      <p class="hint">
        Each one becomes a data type above. Regular expressions are checked by
        the server when you save.
      </p>
      ${this._form.customPatterns.map(
        (item, index) =>
          html`<div class="entry inline">
            <label
              >Name
              <input
                type="text"
                .value=${item.name}
                placeholder="employee_id"
                aria-invalid=${nameError(index, item.name) ? 'true' : 'false'}
                @input=${(e: Event) =>
                  this._update((form) => {
                    const value = (e.target as HTMLInputElement).value;
                    rekeyType(form, form.customPatterns[index].name, value);
                    form.customPatterns[index].name = value;
                  })}
            /></label>
            <label
              >Regular expression
              <input
                type="text"
                .value=${item.regex}
                placeholder="EMP-\\d{6}"
                @input=${(e: Event) =>
                  this._update((form) => {
                    form.customPatterns[index].regex = (
                      e.target as HTMLInputElement
                    ).value;
                  })}
            /></label>
            <button
              type="button"
              aria-label="Remove pattern ${item.name || index + 1}"
              @click=${() =>
                this._update((form) => {
                  const [removed] = form.customPatterns.splice(index, 1);
                  delete form.types[removed.name.trim()];
                })}
            >
              Remove
            </button>
            ${
              nameError(index, item.name)
                ? html`<span class="error"
                    >${nameError(index, item.name)}</span
                  >`
                : nothing
            }
          </div>`
      )}
      ${this._form.keywords.map(
        (item, index) =>
          html`<div class="entry inline">
            <label
              >Name
              <input
                type="text"
                .value=${item.name}
                placeholder="project_codenames"
                aria-invalid=${
                  nameError(keywordOffset + index, item.name) ? 'true' : 'false'
                }
                @input=${(e: Event) =>
                  this._update((form) => {
                    const value = (e.target as HTMLInputElement).value;
                    rekeyType(form, form.keywords[index].name, value);
                    form.keywords[index].name = value;
                  })}
            /></label>
            <label
              >Keywords (comma separated)
              <input
                type="text"
                .value=${item.terms.join(', ')}
                placeholder="Bluebird, Nightjar"
                @input=${(e: Event) =>
                  this._update((form) => {
                    form.keywords[index].terms = (
                      e.target as HTMLInputElement
                    ).value.split(',');
                  })}
            /></label>
            <button
              type="button"
              aria-label="Remove keyword list ${item.name || index + 1}"
              @click=${() =>
                this._update((form) => {
                  const [removed] = form.keywords.splice(index, 1);
                  delete form.types[removed.name.trim()];
                })}
            >
              Remove
            </button>
            ${
              nameError(keywordOffset + index, item.name)
                ? html`<span class="error"
                    >${nameError(keywordOffset + index, item.name)}</span
                  >`
                : nothing
            }
          </div>`
      )}
      <div class="inline">
        <button
          type="button"
          @click=${() =>
            this._update((form) => {
              form.customPatterns.push({ name: '', regex: '' });
            })}
        >
          Add pattern
        </button>
        <button
          type="button"
          @click=${() =>
            this._update((form) => {
              form.keywords.push({ name: '', terms: [] });
            })}
        >
          Add keyword list
        </button>
      </div>
    </section>`;
  }

  private _multiSelect(
    label: string,
    options: { value: string; label: string }[],
    selected: string[],
    onChange: (values: string[]) => void
  ) {
    return html`<label class="stack"
      >${label}
      <select
        multiple
        aria-label=${label}
        @change=${(e: Event) =>
          onChange(
            Array.from((e.target as HTMLSelectElement).selectedOptions).map(
              (option) => option.value
            )
          )}
      >
        ${[
          ...options,
          ...selected
            .filter((value) => !options.some((o) => o.value === value))
            .map((value) => ({ value, label: value })),
        ].map(
          (option) =>
            html`<option
              .value=${option.value}
              ?selected=${selected.includes(option.value)}
            >
              ${option.label}
            </option>`
        )}
      </select></label
    >`;
  }

  private get _agentOptions() {
    return this.agents.map((agent) => ({ value: agent.id, label: agent.name }));
  }

  private get _toolOptions() {
    return this.tools.map((tool) => ({ value: tool, label: tool }));
  }

  private get _serverOptions() {
    return this.servers.map((server) => ({ value: server, label: server }));
  }

  private _renderWhere(errors: Record<string, string>) {
    const modes: [ScopeMode, string][] = [
      ['all', 'All agents'],
      ['agents', 'Selected agents'],
      ['targets', 'Selected tools or servers'],
    ];
    return html`<section aria-labelledby="sd-where">
      <h3 id="sd-where">Where</h3>
      <fieldset class="inline">
        <legend>Apply to</legend>
        ${modes.map(
          ([value, label]) =>
            html`<label
              ><input
                type="radio"
                name="scope-mode"
                .value=${value}
                .checked=${this._form.scopeMode === value}
                @change=${() =>
                  this._update((form) => {
                    form.scopeMode = value;
                  })}
              />
              ${label}</label
            >`
        )}
      </fieldset>
      ${
        this._form.scopeMode === 'agents'
          ? this._multiSelect(
              'Agents',
              this._agentOptions,
              this._form.scope.agents,
              (values) =>
                this._update((form) => {
                  form.scope.agents = values;
                })
            )
          : nothing
      }
      ${
        this._form.scopeMode === 'targets'
          ? html`<div class="inline">
                ${this._multiSelect(
                  'Tools',
                  this._toolOptions,
                  this._form.scope.tools,
                  (values) =>
                    this._update((form) => {
                      form.scope.tools = values;
                    })
                )}
                ${this._multiSelect(
                  'MCP servers',
                  this._serverOptions,
                  this._form.scope.servers,
                  (values) =>
                    this._update((form) => {
                      form.scope.servers = values;
                    })
                )}
              </div>
              <p class="hint">
                Tool and server choices narrow tool inputs and results. Prompts
                and model replies are checked for every agent.
              </p>`
          : nothing
      }
      ${
        errors.scope
          ? html`<p class="error" role="alert">${errors.scope}</p>`
          : nothing
      }
      <fieldset class="inline">
        <legend>Check</legend>
        ${ALL_TARGETS.map(
          (target: SensitiveTarget) =>
            html`<label
              ><input
                type="checkbox"
                name="target"
                .value=${target}
                .checked=${this._form.on.includes(target)}
                @change=${(e: Event) =>
                  this._update((form) => {
                    const on = (e.target as HTMLInputElement).checked;
                    form.on = ALL_TARGETS.filter((item) =>
                      item === target ? on : form.on.includes(item)
                    );
                  })}
              />
              ${TARGET_LABELS[target]}</label
            >`
        )}
      </fieldset>
      ${errors.on ? html`<p class="error" role="alert">${errors.on}</p>` : nothing}
    </section>`;
  }

  private _renderReferences(errors: Record<string, string>) {
    return html`<section aria-labelledby="sd-refs">
      <h3 id="sd-refs">Reference-only logging</h3>
      <p class="hint">
        For the tools picked here no input or result is stored, only a
        fingerprint, key names, sizes and the fields you choose to keep.
      </p>
      ${this._form.referenceOnly.map((entry, index) =>
        this._renderReference(entry, index, errors)
      )}
      <button
        type="button"
        @click=${() =>
          this._update((form) => {
            form.referenceOnly.push({
              id: '',
              scope: { agents: [], tools: [], servers: [] },
              keepFields: [''],
              approverView: 'redacted',
            });
          })}
      >
        Add reference-only scope
      </button>
    </section>`;
  }

  private _renderReference(
    entry: SensitiveDataForm['referenceOnly'][number],
    index: number,
    errors: Record<string, string>
  ) {
    const set = (mutate: (item: typeof entry) => void) =>
      this._update((form) => mutate(form.referenceOnly[index]));
    return html`<div class="entry stack" data-ref=${index}>
      <div class="inline">
        <label
          >Scope name
          <input
            type="text"
            .value=${entry.id}
            placeholder="patient-tools"
            aria-invalid=${errors[`ref-${index}-id`] ? 'true' : 'false'}
            @input=${(e: Event) =>
              set((item) => {
                item.id = (e.target as HTMLInputElement).value;
              })}
        /></label>
        <button
          type="button"
          aria-label="Remove reference-only scope ${entry.id || index + 1}"
          @click=${() =>
            this._update((form) => {
              form.referenceOnly.splice(index, 1);
            })}
        >
          Remove
        </button>
      </div>
      ${
        errors[`ref-${index}-id`]
          ? html`<span class="error">${errors[`ref-${index}-id`]}</span>`
          : nothing
      }
      <div class="inline">
        ${this._multiSelect(
          'Tools',
          this._toolOptions,
          entry.scope.tools,
          (v) =>
            set((item) => {
              item.scope.tools = v;
            })
        )}
        ${this._multiSelect(
          'MCP servers',
          this._serverOptions,
          entry.scope.servers,
          (v) =>
            set((item) => {
              item.scope.servers = v;
            })
        )}
        ${this._multiSelect(
          'Agents',
          this._agentOptions,
          entry.scope.agents,
          (v) =>
            set((item) => {
              item.scope.agents = v;
            })
        )}
      </div>
      ${
        errors[`ref-${index}-scope`]
          ? html`<span class="error">${errors[`ref-${index}-scope`]}</span>`
          : nothing
      }
      <fieldset class="stack">
        <legend>Fields to keep as references</legend>
        <span class="hint"
          >JSON paths into the tool input, for example
          <code>$.consent_id</code> or <code>$.call.id</code>. Start a path with
          <code>$result</code> to keep a field the tool returns, for example
          <code>$result.consent_id</code>; the result itself is not
          stored.</span
        >
        ${entry.keepFields.map((field, fieldIndex) => {
          const key = `ref-${index}-field-${fieldIndex}`;
          const invalid = field.trim() !== '' && !!formErrors(this._form)[key];
          return html`<div class="inline">
            <input
              type="text"
              aria-label="Field to keep ${fieldIndex + 1}"
              .value=${field}
              placeholder="$.consent_id"
              aria-invalid=${invalid ? 'true' : 'false'}
              aria-describedby=${invalid ? `${key}-error` : nothing}
              @input=${(e: Event) =>
                set((item) => {
                  item.keepFields[fieldIndex] = (
                    e.target as HTMLInputElement
                  ).value;
                })}
            />
            <button
              type="button"
              aria-label="Remove field ${fieldIndex + 1}"
              @click=${() =>
                set((item) => {
                  item.keepFields.splice(fieldIndex, 1);
                })}
            >
              Remove
            </button>
            ${
              invalid
                ? html`<span class="error" id="${key}-error"
                    >${formErrors(this._form)[key]}</span
                  >`
                : nothing
            }
          </div>`;
        })}
        ${
          errors[`ref-${index}-fields`]
            ? html`<span class="error">${errors[`ref-${index}-fields`]}</span>`
            : nothing
        }
        <div>
          <button
            type="button"
            @click=${() =>
              set((item) => {
                item.keepFields.push('');
              })}
          >
            Add field
          </button>
        </div>
      </fieldset>
      <fieldset class="stack">
        <legend>What approvers see</legend>
        ${(Object.keys(APPROVER_VIEWS) as ApproverView[]).map(
          (view) =>
            html`<label
              ><input
                type="radio"
                name="approver-view-${index}"
                .value=${view}
                .checked=${entry.approverView === view}
                @change=${() =>
                  set((item) => {
                    item.approverView = view;
                  })}
              />
              <strong
                >${
                  view === 'redacted'
                    ? 'Redacted view'
                    : 'Original until decided'
                }</strong
              >: ${APPROVER_VIEWS[view]}</label
            >`
        )}
      </fieldset>
    </div>`;
  }

  private _renderTest() {
    const result = this._testResult;
    return html`<section aria-labelledby="sd-test">
      <h3 id="sd-test">Test it</h3>
      <label class="stack" for="sd-test-text"
        >${this.compact ? 'Synthetic sample only. The test does not save it.' : 'Sample text (synthetic data only; it is not stored)'}</label
      >
      <textarea
        aria-label="Sensitive data test text"
        id="sd-test-text"
        maxlength=${TEST_TEXT_LIMIT}
        .value=${this._testText}
        placeholder=${this.compact ? '' : 'mail a@example.com'}
        @input=${(e: Event) => {
          this._testText = (e.target as HTMLTextAreaElement).value;
        }}
      ></textarea>
      <div class="inline">
        ${this._renderTestWith()}
        <button
          type="button"
          data-testid="sensitive-test"
          @click=${this._runTest}
          ?disabled=${this._testing}
        >
          ${this._testing ? 'Testing...' : 'Test'}
        </button>
      </div>
      ${
        this._testError
          ? html`<p
              class="error"
              role="alert"
              data-testid="sensitive-test-error"
            >
              ${this._testError}
            </p>`
          : nothing
      }
      ${result ? this._renderTestResult(result) : nothing}
      ${
        this._classifierResult
          ? this._renderClassifierResult(this._classifierResult)
          : nothing
      }
    </section>`;
  }

  private _renderTestWith() {
    const saved = this._savedClassifiers;
    if (!saved.length) return nothing;
    return html`<label class="inline"
      >Test with
      <select
        aria-label="Test with"
        data-testid="sensitive-test-with"
        .value=${this._testWith}
        @change=${(e: Event) => {
          this._testWith = (e.target as HTMLSelectElement).value;
          this._testResult = null;
          this._classifierResult = null;
          this._testError = '';
        }}
      >
        <option value="" ?selected=${this._testWith === ''}>
          Data types and patterns
        </option>
        ${saved.map(
          (name) =>
            html`<option value=${name} ?selected=${this._testWith === name}>
              Classifier ${name}
            </option>`
        )}
      </select></label
    >`;
  }

  private _renderClassifierResult(result: ClassifierTestResponse) {
    if (result.unavailable) {
      return html`<p class="error" data-testid="classifier-test-unavailable">
        ${this.compact ? 'Cannot tell yet. ' : ''}Classifier
        ${result.classifier} is unavailable
        (${result.unavailable.replace(/_/g, ' ')}). Rules that use it fail
        closed.
      </p>`;
    }
    const confidence =
      result.confidence === null ? '-' : result.confidence.toFixed(2);
    return html`<div data-testid="classifier-test-result">
      <dl class="verdict">
        <dt>Verdict</dt>
        <dd>
          <span class=${result.flagged ? 'status-bad' : 'status-ok'}
            >${result.verdict ?? '-'}</span
          >
          ${
            result.flagged
              ? html`(flagged at threshold ${result.threshold})`
              : result.verdict === 'sensitive'
                ? html`(below threshold ${result.threshold}, not flagged)`
                : nothing
          }
        </dd>
        <dt>Category</dt>
        <dd>${result.category ?? '-'}</dd>
        <dt>Confidence</dt>
        <dd>${confidence}</dd>
        <dt>Latency</dt>
        <dd>
          ${result.latency_ms === null ? '-' : `${Math.round(result.latency_ms)} ms`}
        </dd>
      </dl>
      <p class="hint">
        Tests the saved definition. The text is not stored and the verdict is
        not cached.
      </p>
    </div>`;
  }

  private _patchClassifier(
    index: number,
    mutate: (item: ClassifierForm) => void
  ) {
    this._update((form) => mutate(form.classifiers[index]));
  }

  private _renderClassifierStatus(name: string) {
    const status = this._classifierStatus?.classifiers.find(
      (entry) => entry.name === name
    );
    if (!status) {
      return html`<span
        class="classifier-status"
        data-testid="classifier-status"
        >Not saved yet</span
      >`;
    }
    const reachable = !status.problem;
    const parts: string[] = [];
    if (status.last_latency_ms !== null) {
      parts.push(`last latency ${status.last_latency_ms} ms`);
    }
    if (status.blocked_unavailable_last_hour > 0) {
      parts.push(
        `${status.blocked_unavailable_last_hour} blocked as unavailable in the last hour`
      );
    }
    return html`<span class="classifier-status" data-testid="classifier-status">
      <span class=${reachable ? 'status-ok' : 'status-bad'}
        >${
          reachable
            ? 'Local model reachable'
            : `Unavailable: ${(status.problem || '').replace(/_/g, ' ')}`
        }</span
      >${parts.length ? html` &middot; ${parts.join(' · ')}` : nothing}
    </span>`;
  }

  private _renderModelPicker(item: ClassifierForm, index: number, error = '') {
    const local = this._classifierStatus?.local_models;
    const onChange = (e: Event) =>
      this._patchClassifier(index, (target) => {
        target.model = (e.target as HTMLInputElement | HTMLSelectElement).value;
      });
    if (!local) {
      return html`<label
        >Model (gateway alias of a local model)
        <input
          type="text"
          data-testid="classifier-model"
          .value=${item.model}
          placeholder="local-classifier"
          aria-invalid=${error ? 'true' : 'false'}
          @input=${onChange}
        />
        ${error ? html`<span class="error">${error}</span>` : nothing}
      </label>`;
    }
    const known = !item.model || local.includes(item.model);
    return html`<label
      >Model (local models only)
      <select
        data-testid="classifier-model"
        aria-invalid=${error || !known ? 'true' : 'false'}
        @change=${onChange}
      >
        <option value="" ?selected=${!item.model}>Pick a local model</option>
        ${local.map(
          (alias) =>
            html`<option value=${alias} ?selected=${item.model === alias}>
              ${alias}
            </option>`
        )}
        ${
          known
            ? nothing
            : html`<option value=${item.model} selected>
                ${item.model} (not local)
              </option>`
        }
      </select>
      ${
        !local.length
          ? html`<span class="hint"
              >No local model is registered. Add a runner model or a private
              endpoint first.</span
            >`
          : nothing
      }
      ${error ? html`<span class="error">${error}</span>` : nothing}
    </label>`;
  }

  private _renderClassifiers(errors: Record<string, string>) {
    const classifiers = this._form.classifiers;
    const status = this._classifierStatus;
    return html`<section
      aria-labelledby="sd-classifiers"
      data-testid="sensitive-classifiers"
    >
      <h3 id="sd-classifiers">Classifiers</h3>
      <p class="hint">
        A classifier sends text to a model on hardware you control, with the
        policy and examples below, and gets back a verdict, a category and a
        confidence. Use it for what a keyword list cannot enumerate. Reference
        it from a model I/O rule with the Classifier detector.
        ${
          status && !status.enabled
            ? html`<strong
                >The classifier detector is off on this
                server${runsOnThisInstallation() ? ' (PRELOOP_CLASSIFIER_DETECTOR)' : ''},
                so rules using one fail closed.</strong
              >`
            : nothing
        }
      </p>
      ${
        this._classifierStatusError
          ? html`<p class="error" role="alert">
              ${this._classifierStatusError}
            </p>`
          : nothing
      }
      ${classifiers.map((item, index) =>
        this._renderClassifier(item, index, errors)
      )}
      <div class="inline">
        <button
          type="button"
          data-testid="classifier-add"
          ?disabled=${this.readonly || classifiers.length >= MAX_CLASSIFIERS}
          @click=${() => void this.addClassifier()}
        >
          Add classifier
        </button>
      </div>
    </section>`;
  }

  private _renderClassifier(
    item: ClassifierForm,
    index: number,
    errors: Record<string, string>
  ) {
    const key = `classifier-${index}`;
    const categoryNames = item.categories
      .map((category) => category.name.trim())
      .filter(Boolean);
    return html`<div class="entry" data-testid="classifier-entry">
      <div class="classifier-head">
        <strong>${item.name || 'New classifier'}</strong>
        ${this._renderClassifierStatus(item.name)}
      </div>
      <div class="classifier-grid">
        <label
          >Name
          <input
            type="text"
            data-testid="classifier-name"
            .value=${item.name}
            placeholder="program_secrets"
            aria-invalid=${errors[`${key}-name`] ? 'true' : 'false'}
            @input=${(e: Event) =>
              this._patchClassifier(index, (target) => {
                target.name = (e.target as HTMLInputElement).value;
              })}
          />
          ${
            errors[`${key}-name`]
              ? html`<span class="error">${errors[`${key}-name`]}</span>`
              : nothing
          }
        </label>
        ${this._renderModelPicker(item, index, errors[`${key}-model`])}
        <label
          >Threshold (0 to 1)
          <input
            type="number"
            data-testid="classifier-threshold"
            min="0"
            max="1"
            step="0.05"
            .value=${String(item.threshold)}
            aria-invalid=${errors[`${key}-threshold`] ? 'true' : 'false'}
            @input=${(e: Event) =>
              this._patchClassifier(index, (target) => {
                target.threshold = Number((e.target as HTMLInputElement).value);
              })}
          />
          ${
            errors[`${key}-threshold`]
              ? html`<span class="error">${errors[`${key}-threshold`]}</span>`
              : nothing
          }
        </label>
      </div>
      <label class="classifier-field"
        >Rule: what counts as sensitive, in your words
        <textarea
          data-testid="classifier-policy"
          .value=${item.policy}
          placeholder="Flag text that names or describes internal programs. Public product names are clean."
          @input=${(e: Event) =>
            this._patchClassifier(index, (target) => {
              target.policy = (e.target as HTMLTextAreaElement).value;
            })}
        ></textarea>
        ${
          errors[`${key}-policy`]
            ? html`<span class="error">${errors[`${key}-policy`]}</span>`
            : nothing
        }
      </label>
      <p class="classifier-field"><strong>Categories</strong></p>
      ${item.categories.map(
        (category, categoryIndex) =>
          html`<div class="sub-entry">
            <input
              type="text"
              aria-label="Category name"
              data-testid="classifier-category-name"
              .value=${category.name}
              placeholder="program_name"
              @input=${(e: Event) =>
                this._patchClassifier(index, (target) => {
                  target.categories[categoryIndex].name = (
                    e.target as HTMLInputElement
                  ).value;
                })}
            />
            <input
              type="text"
              aria-label="Category description"
              .value=${category.description}
              placeholder="Names or describes an internal program"
              @input=${(e: Event) =>
                this._patchClassifier(index, (target) => {
                  target.categories[categoryIndex].description = (
                    e.target as HTMLInputElement
                  ).value;
                })}
            />
            <button
              type="button"
              aria-label="Remove category ${category.name || categoryIndex + 1}"
              @click=${() =>
                this._patchClassifier(index, (target) => {
                  target.categories.splice(categoryIndex, 1);
                })}
            >
              Remove
            </button>
            ${
              errors[`${key}-category-${categoryIndex}`]
                ? html`<span class="error"
                    >${errors[`${key}-category-${categoryIndex}`]}</span
                  >`
                : nothing
            }
          </div>`
      )}
      ${
        errors[`${key}-categories`]
          ? html`<p class="error">${errors[`${key}-categories`]}</p>`
          : nothing
      }
      <p class="classifier-field"><strong>Examples</strong></p>
      ${item.examples.map(
        (example, exampleIndex) =>
          html`<div class="sub-entry example-row">
            <input
              type="text"
              aria-label="Example text"
              .value=${example.text}
              placeholder="the Tidewater rework slips to March"
              @input=${(e: Event) =>
                this._patchClassifier(index, (target) => {
                  target.examples[exampleIndex].text = (
                    e.target as HTMLInputElement
                  ).value;
                })}
            />
            <select
              aria-label="Example verdict"
              @change=${(e: Event) =>
                this._patchClassifier(index, (target) => {
                  target.examples[exampleIndex].verdict = (
                    e.target as HTMLSelectElement
                  ).value as 'sensitive' | 'clean';
                })}
            >
              <option
                value="sensitive"
                ?selected=${example.verdict === 'sensitive'}
              >
                Sensitive
              </option>
              <option value="clean" ?selected=${example.verdict === 'clean'}>
                Clean
              </option>
            </select>
            <select
              aria-label="Example category"
              ?disabled=${example.verdict !== 'sensitive'}
              @change=${(e: Event) =>
                this._patchClassifier(index, (target) => {
                  target.examples[exampleIndex].category = (
                    e.target as HTMLSelectElement
                  ).value;
                })}
            >
              <option value="" ?selected=${!example.category}>Category</option>
              ${categoryNames.map(
                (name) =>
                  html`<option
                    value=${name}
                    ?selected=${example.category === name}
                  >
                    ${name}
                  </option>`
              )}
            </select>
            <button
              type="button"
              aria-label="Remove example ${exampleIndex + 1}"
              @click=${() =>
                this._patchClassifier(index, (target) => {
                  target.examples.splice(exampleIndex, 1);
                })}
            >
              Remove
            </button>
            ${
              errors[`${key}-example-${exampleIndex}`]
                ? html`<span class="error"
                    >${errors[`${key}-example-${exampleIndex}`]}</span
                  >`
                : nothing
            }
          </div>`
      )}
      <div class="inline">
        <button
          type="button"
          @click=${() =>
            this._patchClassifier(index, (target) => {
              target.categories.push({ name: '', description: '' });
            })}
        >
          Add category
        </button>
        <button
          type="button"
          @click=${() =>
            this._patchClassifier(index, (target) => {
              target.examples.push({
                text: '',
                verdict: 'sensitive',
                category: '',
              });
            })}
        >
          Add example
        </button>
        <button
          type="button"
          aria-label="Remove classifier ${item.name || index + 1}"
          @click=${() =>
            this._update((form) => {
              form.classifiers.splice(index, 1);
            })}
        >
          Remove classifier
        </button>
      </div>
    </div>`;
  }

  private _renderTestResult(result: SensitiveDataTestResponse) {
    if (!result.matches.length) {
      return html`<p class="hint" data-testid="sensitive-test-empty">
        Nothing sensitive found in this text.
      </p>`;
    }
    const labels = this._labels;
    const stored = storedForm(
      this._testedText,
      result.matches,
      effectiveTypes(this._form)
    );
    const matches = segments(this._testedText, result.matches).map((part) =>
      part.type
        ? html`<mark data-type=${part.type}
            >${part.text}<span class="tag">${part.type}</span></mark
          >`
        : part.text
    );
    const storedText = stored.blocked
      ? 'The call is blocked, nothing is forwarded or stored.'
      : stored.text;
    return html`<div data-testid="sensitive-test-result">
      <p>
        Found
        ${result.types_found
          .map(
            (type) =>
              `${labels[type] ?? type} (${result.matches.filter((m) => m.type === type).length})`
          )
          .join(', ')}.
      </p>
      <pre aria-label="Matches">${matches}</pre>
      <p><strong>Stored as</strong></p>
      <pre data-testid="sensitive-stored">${storedText}</pre>
    </div>`;
  }

  private _renderSummary() {
    return html`<section aria-labelledby="sd-summary">
      <h3 id="sd-summary">Summary</h3>
      <p data-testid="sensitive-summary">
        ${summarize(this._form, this._labels)}
      </p>
    </section>`;
  }

  private _renderYaml() {
    let preview = '';
    let diff = '';
    try {
      const block = this._block;
      preview = blockYaml(block);
      const before = blockYaml(
        (this._original as Record<string, unknown>) ?? null
      );
      diff = yamlDocumentsEqual(before, preview)
        ? ''
        : unifiedYamlDiff(before, preview, 'sensitive_data');
    } catch {
      preview = '';
    }
    return html`<section aria-labelledby="sd-yaml">
      <h3 id="sd-yaml">Generated YAML</h3>
      <p class="hint">
        Only the <code>sensitive_data</code> block changes. Save shows the full
        policy file diff before anything is applied.
      </p>
      <pre data-testid="sensitive-yaml" aria-label="Generated YAML">
${preview || '# No sensitive_data block'}</pre>
      ${
        diff
          ? html`<details>
              <summary>Changes against the active policy file</summary>
              <pre data-testid="sensitive-diff">${diff}</pre>
            </details>`
          : nothing
      }
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'sensitive-data-panel': SensitiveDataPanel;
  }
}
