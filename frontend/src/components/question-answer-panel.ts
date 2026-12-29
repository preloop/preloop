import { visibleText } from '../utils/visible-text';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state, query } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import './answer-form';
import type { AnswerForm, AnswerFormState } from './answer-form';
import type { QuestionItem, QuestionSchema } from '../types';

/**
 * Payload emitted when the operator answers an agent question.
 *
 * One of `selectedOption` / `answerText` / `answer` is set. All map onto an
 * APPROVE decision server-side (precedence: answer_text > selected_option),
 * except `answer`, which is the filled-in form and is stored as data next to
 * the comment rather than inside it.
 */
export interface QuestionAnswerDetail {
  selectedOption?: string;
  answerText?: string;
  answer?: Record<string, unknown>;
  comment?: string;
}

/**
 * Shared UI for answering an agent question (`ask_user`).
 *
 * Renders the question, one button per offered option, and — when the agent
 * allows it — a free-text answer box. "Decline to answer" is an answer too:
 * the agent is told no. It is not Dismiss, which closes a question unanswered.
 *
 * Events:
 *  - `question-answer` (detail: QuestionAnswerDetail) — operator answered.
 *  - `question-dismiss` — the operator declined to answer.
 */
@customElement('question-answer-panel')
export class QuestionAnswerPanel extends LitElement {
  /** The question to put to the operator. */
  @property({ type: String })
  question = '';

  /** Options the agent offered. May be empty. */
  @property({ type: Array })
  options: string[] = [];

  /** The host offers Decline to answer itself, in its own menu. */
  @property({ type: Boolean, attribute: 'decline-elsewhere' })
  declineElsewhere = false;

  /** The host shows the question already, so it is not repeated here. */
  @property({ type: Boolean, attribute: 'question-shown' })
  questionShown = false;

  /** Whether the agent accepts a typed answer. */
  @property({ type: Boolean })
  allowFreeText = false;

  /**
   * The shape of the answer, when the agent asked for one. Present replaces
   * the options and the free-text box with a form.
   */
  @property({ type: Object })
  inputSchema: QuestionSchema | null = null;

  /** The rows the question is about, rendered as a table inside the form. */
  @property({ type: Array })
  items: QuestionItem[] = [];

  /** Who the platform will record as the author. Never typed by a human. */
  @property({ type: String })
  author = '';

  /** Disables all controls while a decision is in flight. */
  @property({ type: Boolean })
  submitting = false;

  /** Compact variant for inline use inside a list card. */
  @property({ type: Boolean, reflect: true })
  compact = false;

  /** The words on the send button, when sending does more than answer. */
  @property({ type: String, attribute: 'send-label' })
  sendLabel = 'Send answer';

  @state()
  private answerText = '';

  /** Live form state, so the send button can say whether it will go through. */
  @state()
  private formValid = false;

  @query('answer-form')
  private formElement?: AnswerForm;

  static styles = css`
    :host {
      display: block;
    }

    .question-panel {
      border: 1px solid var(--sl-color-neutral-200);
      border-left: 3px solid #30c9e8;
      border-radius: 4px;
      padding: 1rem;
      background: var(--sl-color-neutral-50);
    }

    :host([compact]) .question-panel {
      padding: 0.75rem;
    }

    .question-label {
      display: flex;
      align-items: center;
      gap: 0.375rem;
      font-size: 0.75rem;
      font-weight: 600;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      color: #30c9e8;
      margin-bottom: 0.5rem;
    }

    .question-text {
      font-size: 1.125rem;
      line-height: 1.5;
      color: var(--sl-color-neutral-900);
      margin: 0 0 1rem 0;
    }

    :host([compact]) .question-text {
      font-size: 1rem;
      margin-bottom: 0.75rem;
    }

    .options {
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      margin-bottom: 0.75rem;
    }

    .options sl-button::part(base) {
      border-radius: 4px;
    }

    .free-text {
      display: flex;
      flex-direction: column;
      gap: 0.5rem;
      margin-bottom: 0.75rem;
    }

    .free-text-actions {
      display: flex;
      justify-content: flex-end;
    }

    .dismiss-row {
      display: flex;
      justify-content: flex-end;
      border-top: 1px solid var(--sl-color-neutral-200);
      padding-top: 0.75rem;
    }

    .no-answer-hint {
      font-size: 0.875rem;
      color: var(--sl-color-neutral-600);
      margin-bottom: 0.75rem;
    }

    .answer-form-block {
      margin-bottom: 0.75rem;
    }

    .form-actions {
      display: flex;
      justify-content: flex-end;
      gap: 0.5rem;
      margin-bottom: 0.75rem;
    }
  `;

  private emitOption(option: string) {
    if (this.submitting) return;
    this.dispatchEvent(
      new CustomEvent<QuestionAnswerDetail>('question-answer', {
        detail: { selectedOption: option },
        bubbles: true,
        composed: true,
      })
    );
  }

  private emitFreeText() {
    const text = this.answerText.trim();
    if (this.submitting || !text) return;
    this.dispatchEvent(
      new CustomEvent<QuestionAnswerDetail>('question-answer', {
        detail: { answerText: text },
        bubbles: true,
        composed: true,
      })
    );
    // Only the confirmed outcome replaces the draft. A refusal leaves it editable.
  }

  /** Send the filled-in form. Refuses while a required field is empty. */
  private emitForm() {
    if (this.submitting) return;
    const form = this.formElement;
    if (!form || !form.validate()) return;
    const note = this.answerText.trim();
    this.dispatchEvent(
      new CustomEvent<QuestionAnswerDetail>('question-answer', {
        detail: { answer: form.answer, comment: note || undefined },
        bubbles: true,
        composed: true,
      })
    );
  }

  private emitDismiss() {
    if (this.submitting) return;
    this.dispatchEvent(
      new CustomEvent('question-dismiss', { bubbles: true, composed: true })
    );
  }

  /**
   * The form path: the agent described the shape of the answer, so the human
   * fills fields instead of typing JSON that nobody can validate.
   */
  private renderForm() {
    return html`
      <div class="answer-form-block">
        <answer-form
          .schema=${this.inputSchema}
          .items=${this.items ?? []}
          .author=${this.author}
          .disabled=${this.submitting}
          ?compact=${this.compact}
          @answer-change=${(e: CustomEvent<AnswerFormState>) =>
            (this.formValid = e.detail.valid)}
        ></answer-form>
      </div>
      ${
        this.allowFreeText
          ? html`
              <div class="free-text">
                <sl-textarea
                  class="answer-input"
                  label="Note (optional)"
                  placeholder="Anything the agent should know"
                  rows="2"
                  resize="auto"
                  .value=${this.answerText}
                  ?disabled=${this.submitting}
                  @sl-input=${(e: Event) =>
                    (this.answerText = (e.target as HTMLTextAreaElement).value)}
                ></sl-textarea>
              </div>
            `
          : nothing
      }
      <div class="form-actions">
        <sl-button
          class="send-form"
          size=${this.compact ? 'small' : 'medium'}
          variant="success"
          aria-busy=${this.submitting}
          ?disabled=${this.submitting}
          @click=${this.emitForm}
        >
          <sl-icon slot="prefix" name="send"></sl-icon>
          ${this.submitting ? 'Sending…' : this.sendLabel}
        </sl-button>
      </div>
    `;
  }

  render() {
    const options = this.options ?? [];
    const hasForm = Boolean(
      this.inputSchema && Object.keys(this.inputSchema.properties ?? {}).length
    );
    const hasAnswerControl =
      hasForm || options.length > 0 || this.allowFreeText;

    return html`
      <div class="question-panel" part="panel">
        ${
          this.questionShown
            ? nothing
            : html`<div class="question-label">
                  <sl-icon name="chat-left-quote"></sl-icon>
                  Agent question
                </div>
                <p class="question-text">${visibleText(this.question)}</p>`
        }
        ${hasForm ? this.renderForm() : nothing}
        ${
          !hasForm && options.length > 0
            ? html`
                <div class="options">
                  ${options.map(
                    (option) => html`
                      <sl-button
                        class="question-option"
                        size=${this.compact ? 'small' : 'medium'}
                        variant="primary"
                        outline
                        data-option=${option}
                        ?disabled=${this.submitting}
                        @click=${() => this.emitOption(option)}
                      >
                        ${visibleText(option)}
                      </sl-button>
                    `
                  )}
                </div>
              `
            : ''
        }
        ${
          !hasForm && this.allowFreeText
            ? html`
                <div class="free-text">
                  <sl-textarea
                    class="answer-input"
                    label=${options.length > 0 ? 'Or type an answer' : 'Answer'}
                    placeholder="Type your answer..."
                    rows="2"
                    resize="auto"
                    .value=${this.answerText}
                    ?readonly=${this.submitting}
                    @sl-input=${(e: Event) =>
                      (this.answerText = (
                        e.target as HTMLTextAreaElement
                      ).value)}
                  ></sl-textarea>
                  <div class="free-text-actions">
                    <sl-button
                      class="send-answer"
                      size=${this.compact ? 'small' : 'medium'}
                      variant="success"
                      aria-busy=${this.submitting}
                      ?disabled=${this.submitting || !this.answerText.trim()}
                      @click=${this.emitFreeText}
                    >
                      <sl-icon slot="prefix" name="send"></sl-icon>
                      ${this.submitting ? 'Sending…' : this.sendLabel}
                    </sl-button>
                  </div>
                </div>
              `
            : ''
        }
        ${
          !hasAnswerControl
            ? html`<div class="no-answer-hint">
                This agent asked a question but offered no options and does not
                accept free text. You can only decline to answer.
              </div>`
            : ''
        }
        ${
          this.declineElsewhere
            ? nothing
            : html`<div class="dismiss-row">
                <sl-button
                  class="dismiss-question"
                  size="small"
                  variant="text"
                  ?disabled=${this.submitting}
                  @click=${this.emitDismiss}
                >
                  <sl-icon slot="prefix" name="x-circle"></sl-icon>
                  Decline to answer
                </sl-button>
              </div>`
        }
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'question-answer-panel': QuestionAnswerPanel;
  }
}
