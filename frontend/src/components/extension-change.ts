import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import type { InboxRow } from '../console-inbox-item';
import {
  getExtensionContent,
  type ExtensionContent,
} from '../extension-content-api';
import type { ExtensionKey } from '../extension-inventory-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { contentDiff, type ContentFileChange } from '../utils/content-diff';
import { formatLocalDateTime } from '../utils/date';
import { evidenceOf, nounOf, unreadPart } from '../utils/extension-step';
import { visibleText } from '../utils/visible-text';
import { skeletonStroke } from './console-route-skeleton';
import { diffHunks, WITHHELD_FILE_TEXT } from './extension-content';

/** Lines of one file on show before the rest is asked for. */
const LINES = 40;

type Line = { type: string; text: string };
interface Part {
  path: string;
  word: string;
  lines: Line[];
  note?: string;
}

const plural = (n: number, one: string, many = `${one}s`): string =>
  `${n.toLocaleString()} ${n === 1 ? one : many}`;

/**
 * What a person approves, read in place: the lines that differ from the
 * version approved last, or the text when there is none to compare with.
 *
 * The text was written by whoever made the extension. It is shown as plain
 * text, with every hidden character written out. Each load is an audited
 * read, so it happens only when a person opens the row.
 */
@customElement('extension-change')
export class ExtensionChange extends LitElement {
  @property({ attribute: false }) row?: InboxRow;
  /** Reads one stored version. Tests replace it. */
  @property({ attribute: false }) loader = getExtensionContent;
  @state() private status: 'loading' | 'ready' | 'absent' | 'error' = 'loading';
  @state() private parts: Part[] = [];
  @state() private unread: string[] = [];
  @state() private compared = false;
  @state() private whole = new Set<string>();
  private token = 0;
  private shown = '';

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
      }
      p {
        margin: 0 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      details {
        border-top: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-x-small);
      }
      summary {
        cursor: pointer;
        overflow-wrap: anywhere;
      }
      summary code {
        font-size: var(--console-text-meta);
      }
      .word {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .lines {
        margin: var(--sl-spacing-x-small) 0 0;
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        line-height: 1.5;
        tab-size: 2;
      }
      .lines > div {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        padding-inline-start: 2ch;
        text-indent: -2ch;
      }
      .added {
        color: var(--sl-color-success-800);
      }
      .removed {
        color: var(--sl-color-danger-800);
      }
      .gap {
        color: var(--console-meta-color);
      }
      button {
        font: inherit;
        font-size: var(--console-text-meta);
        background: none;
        border: 0;
        padding: 0;
        color: var(--console-link-color);
        cursor: pointer;
      }
      button:focus-visible,
      summary:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      @media (max-width: 767px), (pointer: coarse) {
        button,
        summary {
          min-height: 44px;
          align-content: center;
        }
      }
    `,
  ];

  protected willUpdate(): void {
    const e = this.row && evidenceOf(this.row);
    const key = e ? [e.content_hash, e.baseline_hash].join() : '';
    if (!e || key === this.shown) return;
    this.shown = key;
    void this.load();
  }

  private async load(): Promise<void> {
    const token = ++this.token;
    const e = this.row && evidenceOf(this.row);
    this.parts = [];
    this.unread = [];
    this.compared = false;
    this.whole = new Set();
    if (!e?.content_hash || !e.text || e.text.state === 'none') {
      this.status = 'absent';
      return;
    }
    this.status = 'loading';
    const kind = e.extension_kind as ExtensionKey['extension_kind'];
    try {
      const [now, before] = await Promise.all([
        this.loader(kind, e.content_hash),
        e.baseline_hash && e.baseline_text
          ? this.loader(kind, e.baseline_hash)
          : null,
      ]);
      if (token !== this.token) return;
      if (!now) {
        this.status = 'absent';
        return;
      }
      this.compared = !!before;
      this.parts = before ? changesOf(contentDiff(before, now)) : textOf(now);
      this.unread = unreadFiles(now);
      this.status = 'ready';
    } catch {
      if (token === this.token) this.status = 'error';
    }
  }

  private lead(): string {
    const e = evidenceOf(this.row!);
    const noun = nounOf(e.extension_kind);
    if (!this.compared)
      return e.change === 'changed'
        ? `The text of the version approved before is not stored, so this is the whole ${noun}.`
        : `The whole ${noun}. Nothing of it was approved before.`;
    const count = (word: string): number =>
      this.parts.filter((part) => part.word === word).length;
    const said = [
      count('changed') && `${plural(count('changed'), 'file')} changed`,
      count('added') && `${count('added')} added`,
      count('removed') && `${count('removed')} removed`,
    ].filter(Boolean);
    const since = e.decided_at
      ? ` approved on ${formatLocalDateTime(e.decided_at)}`
      : ' approved last';
    return `${said.join(', ') || 'No readable difference'} since the version${since}.`;
  }

  render(): unknown {
    if (!this.row) return nothing;
    const gap = unreadPart(this.row);
    if (this.status === 'absent')
      return html`<p data-unread>${gap || 'The text is no longer stored.'}</p>`;
    if (this.status === 'error')
      return html`<p role="alert">
        Could not load what changed.
        <button type="button" @click=${() => void this.load()}>Retry</button>
      </p>`;
    if (this.status === 'loading')
      return html`<div aria-busy="true" aria-label="Loading what changed">
        ${skeletonStroke()}${skeletonStroke()}
      </div>`;
    return html`<p>${this.lead()}</p>
      ${gap ? html`<p data-unread>${gap}</p>` : nothing}
      ${this.parts.map((part, index) => this.file(part, index))}
      ${
        this.unread.length
          ? html`<details data-unread-files>
              <summary>
                ${plural(this.unread.length, 'file')} without text here
              </summary>
              ${this.unread.map((text) => html`<p>${visibleText(text)}</p>`)}
            </details>`
          : nothing
      }`;
  }

  private file(part: Part, index: number): unknown {
    const all = this.whole.has(part.path);
    const lines = all ? part.lines : part.lines.slice(0, LINES);
    const left = part.lines.length - lines.length;
    return html`<details ?open=${index < 3}>
      <summary>
        <code>${visibleText(part.path)}</code>
        <span class="word">${part.word}</span>
      </summary>
      ${part.note ? html`<p>${part.note}</p>` : nothing}
      ${
        lines.length
          ? html`<div class="lines">
              ${lines.map((line) => html`<div class=${line.type}>${SIGN[line.type] ?? ''}${visibleText(line.text)}</div>`)}
            </div>`
          : nothing
      }
      ${
        left > 0
          ? html`<button
              type="button"
              @click=${() => (this.whole = new Set(this.whole).add(part.path))}
            >
              Show ${plural(left, 'more line')}
            </button>`
          : nothing
      }
    </details>`;
  }
}

const SIGN: Record<string, string> = {
  added: '+ ',
  removed: '- ',
  context: '  ',
  gap: '… ',
};

function changesOf(changes: ContentFileChange[]): Part[] {
  return changes.map(({ path, change, lines, hidden }) => ({
    path,
    word: change,
    lines: diffHunks(lines),
    note: hidden
      ? 'It changed inside a value the device removed, so the difference is not visible here.'
      : lines.length
        ? undefined
        : 'Its text is not available here, so the difference cannot be read.',
  }));
}

function textOf(content: ExtensionContent): Part[] {
  const files = content.files
    .filter((file) => file.text !== null)
    // What the agent reads first is what a person should read first.
    .sort(
      (a, b) =>
        Number(/(^|\/)skill\.md$/i.test(b.path)) -
        Number(/(^|\/)skill\.md$/i.test(a.path))
    )
    .map((file) => ({ path: file.path, text: file.text! }));
  const hooks = content.hooks
    .filter((hook) => hook.command !== null)
    .map((hook) => ({
      path: hook.matcher ? `Runs on ${hook.matcher}` : 'Runs every time',
      text: hook.command!,
    }));
  return [...files, ...hooks].map(({ path, text }) => ({
    path,
    word: '',
    lines: text
      .replace(/\r\n/g, '\n')
      .replace(/\n$/, '')
      .split('\n')
      .map((line) => ({ type: 'text', text: line })),
  }));
}

function unreadFiles(content: ExtensionContent): string[] {
  return content.files.flatMap((file) =>
    file.status === 'stored'
      ? []
      : [`${file.path}: ${WITHHELD_FILE_TEXT[file.status]}`]
  );
}

declare global {
  interface HTMLElementTagNameMap {
    'extension-change': ExtensionChange;
  }
}
