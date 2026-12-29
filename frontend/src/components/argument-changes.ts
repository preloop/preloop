import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import consoleStyles from '../styles/console-styles.css?inline';
import type { ArgumentChange, ArgumentEdit } from '../types';
import { changeTexts, namesInWords } from '../utils/argument-edit';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';
import { visibleLine } from '../utils/visible-text';

/** Who changed a call, as far as this reader may know. */
export function changedBy(history: readonly ArgumentEdit[]): string {
  const names = [
    ...new Set(history.map((edit) => visibleLine(edit.by_name?.trim() ?? ''))),
  ];
  return names.every(Boolean) && names.length
    ? names.join(' and ')
    : 'an approver';
}

/** "Jane Doe changed amount", or an empty text for a call as it was sent. */
export function changedLine(
  changes: readonly ArgumentChange[] | undefined,
  history: readonly ArgumentEdit[] | undefined
): string {
  if (!changes?.length) return '';
  const who = changedBy(history ?? []);
  return `${who[0].toUpperCase()}${who.slice(1)} changed ${namesInWords(changes.map(({ name }) => name))}`;
}

/**
 * How a held call differs from the one its agent sent: every changed argument
 * with both values, and who changed it when.
 */
@customElement('argument-changes')
export class ArgumentChanges extends LitElement {
  @property({ attribute: false }) changes: ArgumentChange[] = [];
  @property({ attribute: false }) history: ArgumentEdit[] = [];

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      p,
      dl,
      dd {
        margin: 0;
      }
      .change {
        display: grid;
        gap: 2px var(--sl-spacing-medium);
        grid-template-columns: minmax(0, 1fr);
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      .change:last-child {
        border-bottom: 0;
      }
      .name {
        color: var(--sl-color-neutral-900);
        overflow-wrap: anywhere;
      }
      .value {
        display: block;
        max-height: 14rem;
        overflow: auto;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        font-family: var(--sl-font-mono);
        color: var(--sl-color-neutral-900);
      }
      @media (min-width: 768px) {
        .change {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
        .name {
          grid-column: 1 / -1;
        }
      }
    `,
  ];

  render(): unknown {
    const line = changedLine(this.changes, this.history);
    if (!line) return nothing;
    const last = this.history[this.history.length - 1];
    return html`<p>
        ${line}${
          last?.at
            ? html` ·
                <time datetime=${last.at} title=${formatLocalDateTime(last.at)}
                  >${formatRelativeTime(last.at)}</time
                >`
            : nothing
        }.
        ${last?.sent_to_other_approvers ? 'The rules ask other approvers about the changed call.' : nothing}
      </p>
      <dl>
        ${this.changes.map((change) => {
          const { before, after } = changeTexts(change);
          return html`<div class="change">
            <dt class="name">${visibleLine(change.name)}</dt>
            <dd>The agent sent<span class="value">${before}</span></dd>
            <dd>Changed to<span class="value">${after}</span></dd>
          </div>`;
        })}
      </dl>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'argument-changes': ArgumentChanges;
  }
}
