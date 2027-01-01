import { visibleLine, visibleText } from '../utils/visible-text';
import './approval-code';
import './approval-prose';
import { sqlStatements } from '../utils/sql-inspection';
import {
  argumentLanguage,
  proseArgument,
  type Inspection,
} from '../utils/argument-language';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';

export interface HeldSegment {
  role: string;
  text: string;
  flagged?: boolean;
  spans?: [number, number][];
}

const PREVIEW_LENGTH = 600;

/** Show only the request sites the server could inspect, in source order. */
export function requestOutline(inspection: Inspection) {
  if (!inspection) return nothing;
  if ('statements' in inspection) return sqlStatements(inspection);
  return html`<ol>
      ${inspection.requests.map((r) => html`<li><code>${visibleLine(`${r.method} ${r.path}`)}</code></li>`)}
    </ol>
    ${
      inspection.complete
        ? nothing
        : html`<p>
            ${
              inspection.reason
                ? `Could not read: ${visibleLine(inspection.reason)}.`
                : 'The code could not be fully read.'
            }
          </p>`
    }`;
}

@customElement('approval-request-content')
export class ApprovalRequestContent extends LitElement {
  @property({ type: Boolean }) outline = false;
  /** Render every value whole: the host bounds it and says what it hides. */
  @property({ type: Boolean }) full = false;
  @property({ attribute: false }) inspection?: Inspection;
  @property({ attribute: false }) args?: Record<string, unknown>;
  @property({ attribute: false }) segments?: HeldSegment[];
  @property({ attribute: false }) argumentSpans?: Record<
    string,
    [number, number][]
  >;
  @property({ type: Boolean }) flagged = false;

  static styles = css`
    :host {
      display: block;
    }
    dl,
    dd,
    p {
      margin: 0;
    }
    dt {
      color: var(--sl-color-neutral-700);
      font-size: var(--sl-font-size-small);
      font-weight: var(--sl-font-weight-semibold);
    }
    dd,
    .segment {
      padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      margin: var(--sl-spacing-2x-small) 0 var(--sl-spacing-small);
      min-width: 0;
      border-top: 1px solid var(--console-hairline);
      overflow-wrap: anywhere;
      white-space: pre-wrap;
    }
    .segment-label {
      text-transform: capitalize;
    }
    mark {
      color: var(--sl-color-warning-900);
      background: var(--sl-color-warning-100);
    }
    summary {
      cursor: pointer;
      color: var(--sl-color-primary-700);
    }
    details[open] + .preview {
      display: none;
    }
  `;

  /** Spans count the characters that were sent, so each piece is cut first. */
  private highlight(text: string, spans: [number, number][]) {
    const chars = Array.from(text);
    const parts = [];
    let cursor = 0;
    for (const [start, rawEnd] of [...spans].sort((a, b) => a[0] - b[0])) {
      const end = Math.min(rawEnd, chars.length);
      const first = Math.max(cursor, start);
      if (first >= chars.length || end <= first) continue;
      parts.push(visibleText(chars.slice(cursor, first).join('')));
      parts.push(
        html`<mark>${visibleText(chars.slice(first, end).join(''))}</mark>`
      );
      cursor = end;
    }
    parts.push(visibleText(chars.slice(cursor).join('')));
    return parts;
  }

  private text(text: string, spans: [number, number][] = []) {
    if (this.full || text.length <= PREVIEW_LENGTH)
      return this.highlight(text, spans);
    const preview = Array.from(text).slice(0, PREVIEW_LENGTH).join('');
    return html`<details>
        <summary>
          Show full content · ${Array.from(text).length.toLocaleString('en-US')}
          characters
        </summary>
        <p>${this.highlight(text, spans)}</p>
      </details>
      <p class="preview">${this.highlight(preview, spans)}…</p>`;
  }

  private value(value: unknown, path: string, field: string): unknown {
    if (Array.isArray(value)) {
      return value.length
        ? html`<ol>
            ${value.map((item, index) => html`<li>${this.value(item, `${path}[${index}]`, field)}</li>`)}
          </ol>`
        : 'Empty list';
    }
    if (value && typeof value === 'object') {
      return this.fields(value as Record<string, unknown>, path);
    }
    const text = typeof value === 'string' ? value : String(value);
    const spans = this.flagged
      ? [[0, Array.from(text).length] as [number, number]]
      : this.argumentSpans?.[path];
    if (typeof value === 'string' && !spans?.length) {
      const language = argumentLanguage(text, path, this.inspection);
      if (
        language === 'text' &&
        this.inspection?.argument !== path &&
        proseArgument(field, text)
      )
        return html`<approval-prose
          .source=${text}
          .limit=${this.full ? 0 : PREVIEW_LENGTH}
        ></approval-prose>`;
      if (language !== 'text' || text.length > PREVIEW_LENGTH)
        return html`<approval-code
          ?full=${this.full}
          .source=${text}
          .language=${language}
        ></approval-code>`;
    }
    return this.text(text, spans);
  }

  private fields(args: Record<string, unknown>, path = '') {
    const entries = Object.entries(args);
    return entries.length
      ? html`<dl>
          ${entries.map(([key, value]) => {
            const label =
              !path && key === 'intent' && typeof value === 'string'
                ? 'Agent’s reason (intent)'
                : visibleLine(key);
            const content = this.value(
              value,
              path ? `${path}.${key}` : key,
              key
            );
            return html`<dt>${label}</dt>
              <dd>${content}</dd>`;
          })}
        </dl>`
      : 'No arguments';
  }

  render() {
    if (this.segments) {
      return this.segments.map((segment) => {
        const spans = segment.flagged
          ? [[0, Array.from(segment.text).length] as [number, number]]
          : (segment.spans ?? []);
        return html`<div class="segment-label">
            ${visibleLine(segment.role)}${segment.flagged ? ' · Flagged segment' : ''}
          </div>
          <div class="segment">${this.text(segment.text, spans)}</div>`;
      });
    }
    if (!this.args) return nothing;
    return html`${this.outline ? requestOutline(this.inspection) : nothing}${this.fields(this.args)}`;
  }
}
