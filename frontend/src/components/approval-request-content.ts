import { LitElement, css, html, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';

export interface HeldSegment {
  role: string;
  text: string;
  flagged?: boolean;
  spans?: [number, number][];
}

const PREVIEW_LENGTH = 600;

@customElement('approval-request-content')
export class ApprovalRequestContent extends LitElement {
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
      background: var(--sl-color-neutral-50);
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: var(--sl-border-radius-medium);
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

  private highlight(text: string, spans: [number, number][]) {
    const chars = Array.from(text);
    const parts = [];
    let cursor = 0;
    for (const [start, rawEnd] of [...spans].sort((a, b) => a[0] - b[0])) {
      const end = Math.min(rawEnd, chars.length);
      const first = Math.max(cursor, start);
      if (first >= chars.length || end <= first) continue;
      parts.push(chars.slice(cursor, first).join(''));
      parts.push(html`<mark>${chars.slice(first, end).join('')}</mark>`);
      cursor = end;
    }
    parts.push(chars.slice(cursor).join(''));
    return parts;
  }

  private text(text: string, spans: [number, number][] = []) {
    if (text.length <= PREVIEW_LENGTH) return this.highlight(text, spans);
    const preview = Array.from(text).slice(0, PREVIEW_LENGTH).join('');
    return html`<details>
        <summary>Show full content</summary>
        <p>${this.highlight(text, spans)}</p>
      </details>
      <p class="preview">${this.highlight(preview, spans)}…</p>`;
  }

  private value(value: unknown, path: string): unknown {
    if (Array.isArray(value)) {
      return value.length
        ? html`<ol>
            ${value.map((item, index) => html`<li>${this.value(item, `${path}[${index}]`)}</li>`)}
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
    return this.text(text, spans);
  }

  private fields(args: Record<string, unknown>, path = '') {
    const entries = Object.entries(args);
    return entries.length
      ? html`<dl>
          ${entries.map(
            ([key, value]) =>
              html`<dt>${key}</dt>
                <dd>${this.value(value, path ? `${path}.${key}` : key)}</dd>`
          )}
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
            ${segment.role}${segment.flagged ? ' · Flagged segment' : ''}
          </div>
          <div class="segment">${this.text(segment.text, spans)}</div>`;
      });
    }
    if (!this.args) return nothing;
    return this.fields(this.args);
  }
}
