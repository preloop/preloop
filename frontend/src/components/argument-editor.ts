import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { live } from 'lit/directives/live.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { getApprovalEditForm } from '../api';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import type { ApprovalEditForm } from '../types';
import {
  changesOf,
  fieldsOf,
  hasOwn,
  isSet,
  namesInWords,
  shownValue,
  textOf,
  type ArgumentField,
  type DraftChanges,
  type DraftTexts,
} from '../utils/argument-edit';
import { visibleLine, visibleText } from '../utils/visible-text';

interface Draft {
  form: ApprovalEditForm;
  texts: DraftTexts;
}

let drafts: {
  cache?: NonNullable<ReturnType<typeof currentConsoleSession>>['cache'];
  byRequest: Map<string, Draft>;
} = { byRequest: new Map() };

/**
 * Corrections typed and not sent, one for each request. They outlive the row
 * that was open, but not the page or the signed-in person.
 */
function typedDrafts(): Map<string, Draft> {
  const cache = currentConsoleSession()?.cache;
  if (drafts.cache !== cache) drafts = { cache, byRequest: new Map() };
  return drafts.byRequest;
}

/** Whether somebody started to correct this request and did not send it. */
export const hasDraft = (requestId: string | undefined): boolean =>
  !!requestId && typedDrafts().has(requestId);

/** The correction was sent, or its author gave it up. */
export const dropDraft = (requestId: string): void =>
  void typedDrafts().delete(requestId);

/** What a person approves instead: the body fields of an approval. */
export interface ArgumentCorrection {
  arguments_version: number;
  edited_arguments: Record<string, unknown>;
  removed_arguments: string[];
}

export interface ArgumentEditDetail {
  /** How many arguments differ from the call as it is now. */
  changed: number;
  /** Their names in one phrase. */
  names: string;
}

/** An answer that refuses a correction and keeps the request open. */
export function isEditRefusal(error: unknown): boolean {
  const code = (error as { code?: unknown } | null)?.code;
  return (
    typeof code === 'string' &&
    [
      'invalid_edit',
      'arguments_changed',
      'denied_by_rule',
      'other_route',
      'edit_not_offered',
    ].includes(code)
  );
}

/**
 * The arguments of a held call as fields, to correct them before approving.
 *
 * It decides nothing: the place around it has the buttons, asks `correction()`
 * for what to send and hands a refusal back to `refused()`. What a person
 * typed is kept until it was sent or put away, also when somebody else changed
 * the call in between: the new values then stand beside it.
 *
 * Events: `argument-edit` when the number of changes moves, and
 * `argument-edit-close` when the person puts the changes away.
 */
@customElement('argument-editor')
export class ArgumentEditor extends LitElement {
  @property({ attribute: 'request-id' }) requestId = '';
  /** The version of the arguments around this form. */
  @property({ type: Number }) version = 0;
  /** The approval is on its way, or can still be undone. */
  @property({ type: Boolean }) disabled = false;
  /** Somebody else decided: what was typed is only kept to read and copy. */
  @property({ type: Boolean }) late = false;

  @state() private form: ApprovalEditForm | null = null;
  @state() private texts: DraftTexts = Object.create(null);
  @state() private failure = '';
  /** What the server said, by argument. */
  @state() private refusals: Record<string, string> = {};
  /** Errors show once the person tried to send. */
  @state() private tried = false;
  /** Somebody changed these while this person was typing. */
  @state() private moved: string[] = [];

  private fields: ArgumentField[] = [];
  private changes: DraftChanges = changesOf([], {});
  private turn = 0;
  private ready: Promise<void> = Promise.resolve();
  /** The call changed and nobody told this person yet. */
  private unseen = false;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        margin: var(--sl-spacing-small) 0;
        min-width: 0;
      }
      h3 {
        margin: 0 0 var(--sl-spacing-2x-small);
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      p {
        margin: 0;
        font-size: var(--console-text-meta);
        line-height: 1.45;
        color: var(--console-meta-color);
      }
      .field {
        padding: var(--sl-spacing-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      .name {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
        margin-bottom: 4px;
      }
      label,
      .fixed-name {
        font-size: var(--console-text-body);
        overflow-wrap: anywhere;
      }
      .pair {
        display: grid;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        grid-template-columns: minmax(0, 1fr);
      }
      input,
      select,
      textarea {
        display: block;
        width: 100%;
        box-sizing: border-box;
        min-height: 32px;
        font: inherit;
        font-size: var(--console-text-body);
        color: var(--sl-color-neutral-900);
        background: transparent;
        border: 1px solid var(--sl-color-neutral-400);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
      }
      select {
        background: var(--console-surface);
      }
      textarea {
        resize: vertical;
        line-height: 1.5;
      }
      .json,
      .was-value {
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
      }
      :is(input, select, textarea, button):focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 1px;
      }
      [aria-invalid='true'] {
        border-color: var(--sl-color-danger-600);
      }
      .was-value {
        display: block;
        max-height: 14rem;
        overflow: auto;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        color: var(--sl-color-neutral-900);
      }
      .error,
      [role='alert'] {
        margin-top: 4px;
        font-size: var(--console-text-meta);
        color: var(--sl-color-danger-700);
      }
      .moved {
        color: var(--sl-color-warning-800);
      }
      button {
        border: 0;
        background: none;
        padding: 0;
        font: inherit;
        font-size: var(--console-text-meta);
        color: var(--console-link-color);
        cursor: pointer;
      }
      button:disabled {
        opacity: 0.6;
        cursor: default;
      }
      .foot {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        padding-top: var(--sl-spacing-small);
      }
      @media (min-width: 768px) {
        .pair.changed {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        input,
        select,
        button {
          min-height: 44px;
        }
        button {
          min-width: 44px;
          text-align: start;
        }
        /* Safari on a phone zooms into a field with smaller text. */
        input,
        select,
        textarea {
          font-size: 16px;
        }
      }
    `,
  ];

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('requestId')) {
      this.form = null;
      this.texts = Object.create(null);
      this.failure = '';
      this.refusals = {};
      this.moved = [];
      this.tried = false;
      const draft = typedDrafts().get(this.requestId);
      if (draft) {
        this.form = draft.form;
        this.texts = draft.texts;
      }
      if (!this.late) this.ready = this.load();
    } else if (
      changed.has('version') &&
      !this.late &&
      this.form &&
      this.version > this.form.arguments_version
    )
      void this.load();
    if (changed.has('form') || changed.has('texts') || changed.has('requestId'))
      this.read();
  }

  private read(): void {
    this.fields = this.form ? fieldsOf(this.form) : [];
    this.changes = changesOf(this.fields, this.texts);
  }

  /** Read the arguments as they are now. What was typed stays. */
  private async load(told = false): Promise<void> {
    const turn = ++this.turn;
    this.failure = '';
    try {
      const form = await getApprovalEditForm(this.requestId);
      if (turn !== this.turn) return;
      const before = this.form;
      this.form = form;
      if (before && before.arguments_version !== form.arguments_version) {
        const value = (from: ApprovalEditForm, name: string) =>
          JSON.stringify(
            hasOwn(from.arguments, name) ? from.arguments[name] : null
          );
        this.moved = [
          ...new Set([
            ...Object.keys(before.arguments),
            ...Object.keys(form.arguments),
          ]),
        ].filter((name) => value(before, name) !== value(form, name));
        this.unseen =
          !told && this.moved.length > 0 && Object.keys(this.texts).length > 0;
      }
      this.keep();
      this.read();
      this.tell();
    } catch (error) {
      if (turn === this.turn) this.failure = (error as Error).message;
    }
  }

  private keep(): void {
    if (this.form && Object.keys(this.texts).length)
      typedDrafts().set(this.requestId, { form: this.form, texts: this.texts });
    else typedDrafts().delete(this.requestId);
  }

  private tell(): void {
    this.dispatchEvent(
      new CustomEvent<ArgumentEditDetail>('argument-edit', {
        detail: {
          changed: this.changes.names.length,
          names: namesInWords(this.changes.names),
        },
        bubbles: true,
        composed: true,
      })
    );
  }

  private set(name: string, text: string | null | undefined): void {
    const texts: DraftTexts = Object.assign(Object.create(null), this.texts);
    if (text === undefined) delete texts[name];
    else texts[name] = text;
    this.texts = texts;
    const { [name]: _gone, ...refusals } = this.refusals;
    this.refusals = refusals;
    this.read();
    this.keep();
    this.tell();
  }

  /**
   * What to send with the approval: null when nothing was changed. With a
   * field that cannot be read it returns false, and puts the focus there.
   */
  correction(): ArgumentCorrection | null | false {
    if (!this.form) return null;
    this.tried = true;
    if (this.unseen) {
      this.unseen = false;
      this.renderRoot.querySelector<HTMLElement>('.moved')?.focus();
      return false;
    }
    const wrong = Object.keys(this.changes.errors)[0];
    if (wrong !== undefined) {
      this.focusField(wrong);
      return false;
    }
    if (!this.changes.names.length) return null;
    return {
      arguments_version: this.form.arguments_version,
      edited_arguments: this.changes.edited,
      removed_arguments: this.changes.removed,
    };
  }

  /** The server refused the correction. Everything typed stays. */
  refused(error: { code?: string; argument?: string; message?: string }): void {
    if (error.argument !== undefined && this.isField(error.argument)) {
      this.refusals = { [error.argument]: error.message ?? 'Not accepted.' };
      this.focusField(error.argument);
    }
    if (error.code === 'arguments_changed') void this.load(true);
  }

  private isField(name: string): boolean {
    return this.fields.some((field) => field.name === name);
  }

  private focusField(name: string): void {
    void this.updateComplete.then(() =>
      Array.from(
        this.renderRoot.querySelectorAll<HTMLElement>('[data-argument]')
      )
        .find((control) => control.dataset.argument === name)
        ?.focus()
    );
  }

  /** Put the reader into the first field, once there is one. */
  async focusFirst(): Promise<void> {
    await this.updateComplete;
    await this.ready;
    await this.updateComplete;
    const first = this.renderRoot.querySelector<HTMLElement>('[data-argument]');
    (first ?? this.renderRoot.querySelector<HTMLElement>('h3'))?.focus({
      preventScroll: true,
    });
    (first ?? this).scrollIntoView({ block: 'nearest' });
  }

  private close(): void {
    this.texts = Object.create(null);
    this.read();
    this.keep();
    this.tell();
    this.dispatchEvent(
      new CustomEvent('argument-edit-close', { bubbles: true, composed: true })
    );
  }

  private renderControl(field: ArgumentField, index: number): unknown {
    const text = hasOwn(this.texts, field.name)
      ? (this.texts[field.name] ?? '')
      : textOf(field);
    const wrong = this.errorOf(field);
    const described = [
      field.description ? `about-${index}` : '',
      this.isChanged(field) ? `was-${index}` : '',
      wrong ? `error-${index}` : '',
    ]
      .filter(Boolean)
      .join(' ');
    const onInput = (event: Event) =>
      this.set(field.name, (event.target as HTMLInputElement).value);
    if (field.kind === 'boolean' || field.kind === 'choice') {
      const options =
        field.kind === 'boolean'
          ? [
              ['true', 'Yes'],
              ['false', 'No'],
            ]
          : field.options.map((value, at) => [
              String(at),
              visibleLine(shownValue(value)),
            ]);
      const known = options.some(([value]) => value === text);
      return html`<select
        id=${`field-${index}`}
        aria-labelledby=${`label-${index}`}
        data-argument=${field.name}
        aria-describedby=${described || nothing}
        aria-invalid=${wrong ? 'true' : 'false'}
        ?disabled=${this.disabled || this.late}
        @change=${onInput}
      >
        ${known ? nothing : html`<option value="" selected>Choose</option>`}
        ${options.map(
          ([value, label]) =>
            html`<option value=${value} .selected=${live(value === text)}>
              ${label}
            </option>`
        )}
      </select>`;
    }
    if (field.long)
      return html`<textarea
        id=${`field-${index}`}
        aria-labelledby=${`label-${index}`}
        class=${field.kind === 'json' ? 'json' : ''}
        data-argument=${field.name}
        rows=${Math.min(14, Math.max(3, text.split('\n').length + 1))}
        spellcheck=${field.kind === 'json' ? 'false' : 'true'}
        aria-describedby=${described || nothing}
        aria-invalid=${wrong ? 'true' : 'false'}
        .value=${live(text)}
        ?disabled=${this.disabled}
        ?readonly=${this.late}
        @input=${onInput}
      ></textarea>`;
    const number = field.kind !== 'text';
    return html`<input
      id=${`field-${index}`}
      aria-labelledby=${`label-${index}`}
      type="text"
      autocomplete="off"
      inputmode=${number ? (field.kind === 'integer' ? 'numeric' : 'decimal') : 'text'}
      data-argument=${field.name}
      aria-describedby=${described || nothing}
      aria-invalid=${wrong ? 'true' : 'false'}
      .value=${live(text)}
      ?disabled=${this.disabled}
      ?readonly=${this.late}
      @input=${onInput}
    />`;
  }

  private errorOf(field: ArgumentField): string {
    return (
      this.refusals[field.name] ??
      (this.tried ? (this.changes.errors[field.name] ?? '') : '')
    );
  }

  private isChanged(field: ArgumentField): boolean {
    return !!field.sent || this.changes.names.includes(field.name);
  }

  private renderField(field: ArgumentField, index: number): unknown {
    const name = visibleLine(field.name);
    const set = isSet(field, this.texts);
    const mine = this.changes.names.includes(field.name);
    const changed = this.isChanged(field);
    const locked = this.disabled || this.late;
    if (field.fixed)
      return html`<div class="field">
        <div class="name"><span class="fixed-name">${name}</span></div>
        <span class="was-value">${shownValue(field.value)}</span>
        <p>${field.fixed}</p>
      </div>`;
    const was = field.sent ? field.sent.value : field.value;
    const text = this.texts[field.name];
    // A hidden character does not show in a field, so it is spelled out below.
    const typed = text ?? (typeof field.value === 'string' ? field.value : '');
    const spelled = field.kind === 'text' ? visibleText(typed) : typed;
    const wrong = this.errorOf(field);
    return html`<div class="field">
      <div class="name">
        <label id=${`label-${index}`} for=${`field-${index}`}>${name}</label>
        ${
          changed
            ? html`<sl-badge class="chip" variant="neutral" pill
                >Changed</sl-badge
              >`
            : nothing
        }
        ${
          mine && !this.late
            ? html`<button
                type="button"
                ?disabled=${locked}
                aria-label=${`Undo the change of ${name}`}
                @click=${() => {
                  this.set(field.name, undefined);
                  this.focusField(field.name);
                }}
              >
                Undo change
              </button>`
            : nothing
        }
        ${
          set && field.optional && !this.late
            ? html`<button
                type="button"
                ?disabled=${locked}
                aria-label=${`Leave out ${name}`}
                @click=${() =>
                  this.set(
                    field.name,
                    field.value === undefined ? undefined : null
                  )}
              >
                Leave out
              </button>`
            : nothing
        }
      </div>
      <div class="pair ${changed ? 'changed' : ''}">
        <div>
          ${
            set
              ? this.renderControl(field, index)
              : html`<p>
                  ${field.value === undefined ? 'Not set.' : 'Left out of the call.'}
                </p>`
          }
          ${
            spelled !== typed.replace(/\r\n/g, '\n')
              ? html`<p>With hidden characters written out: ${spelled}</p>`
              : nothing
          }
          ${wrong ? html`<div class="error" id=${`error-${index}`}>${wrong}</div>` : nothing}
          ${field.description ? html`<p id=${`about-${index}`}>${visibleText(field.description)}</p>` : nothing}
        </div>
        ${
          changed
            ? html`<div id=${`was-${index}`}>
                <p>The agent sent</p>
                <span class="was-value">${shownValue(was)}</span>
                ${
                  field.sent && mine
                    ? html`<p>Now, after an earlier change</p>
                        <span class="was-value"
                          >${shownValue(field.value)}</span
                        >`
                    : nothing
                }
              </div>`
            : nothing
        }
      </div>
    </div>`;
  }

  render(): unknown {
    if (!this.form)
      return html`<section aria-label="Edit the arguments">
        ${
          this.failure
            ? html`<div role="alert">${this.failure}</div>
                <div class="foot">
                  <button type="button" @click=${() => void this.load()}>
                    Try again
                  </button>
                  <button type="button" @click=${this.close}>Close</button>
                </div>`
            : html`<p role="status">Loading the arguments</p>`
        }
      </section>`;
    const shown = this.fields.filter(
      (field) =>
        field.value !== undefined ||
        !!field.sent ||
        hasOwn(this.texts, field.name)
    );
    const unset = this.fields.filter((field) => !shown.includes(field));
    const count = this.changes.names.length;
    return html`<section aria-labelledby="title">
      <h3 id="title" tabindex="-1">
        ${this.late ? 'Your changes. They were not sent.' : 'Edit the arguments'}
      </h3>
      ${
        this.late
          ? nothing
          : html`<p>
              Only the call as you leave it here runs. It is checked against the
              rules again.
            </p>`
      }
      ${
        this.moved.length && !this.late
          ? html`<p class="moved" role="status" tabindex="-1">
              Somebody changed ${namesInWords(this.moved)} while you were
              editing. Your text is kept. Compare it with the current value,
              then decide again.
            </p>`
          : nothing
      }
      ${this.failure ? html`<div role="alert">${this.failure}</div>` : nothing}
      ${shown.map((field) => this.renderField(field, this.fields.indexOf(field)))}
      ${
        !shown.length && !unset.length
          ? html`<p>This call has no arguments.</p>`
          : nothing
      }
      ${
        this.late
          ? nothing
          : html`<div class="foot">
              ${
                unset.length
                  ? html`<label
                      >Add an argument
                      <select
                        data-add
                        ?disabled=${this.disabled}
                        @change=${(event: Event) => {
                          const select = event.target as HTMLSelectElement;
                          const field = this.fields[Number(select.value)];
                          select.value = '';
                          if (!field) return;
                          this.set(field.name, '');
                          this.focusField(field.name);
                        }}
                      >
                        <option value="">Choose</option>
                        ${unset.map(
                          (field) =>
                            html`<option value=${this.fields.indexOf(field)}>
                              ${visibleLine(field.name)}
                            </option>`
                        )}
                      </select></label
                    >`
                  : nothing
              }
              <button
                type="button"
                data-close
                ?disabled=${this.disabled}
                @click=${this.close}
              >
                ${count ? 'Discard changes' : 'Stop editing'}
              </button>
              <span role="status"
                ><p>
                  ${count ? `${count} ${count === 1 ? 'argument' : 'arguments'} changed` : 'No changes yet'}
                </p></span
              >
            </div>`
      }
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'argument-editor': ArgumentEditor;
  }
}
