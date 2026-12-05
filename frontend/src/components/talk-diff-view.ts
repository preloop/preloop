/**
 * A unified diff for an edit made by the agent: one collapsible section per
 * file with added and removed lines coloured, as native agent UIs show edits.
 */
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import { parseUnifiedDiff } from '../utils/talk-control';
import type { DiffFile } from '../utils/talk-control';

/** Files with more lines than this start collapsed. */
const COLLAPSE_AFTER_LINES = 40;

@customElement('talk-diff-view')
export class TalkDiffView extends LitElement {
  /** Unified diff text (`file_edit.diff` or an edit tool's result). */
  @property({ type: String }) diff = '';

  /** Path used when the diff has no file headers. */
  @property({ type: String }) path = '';

  /** Paths the operator collapsed or expanded, overriding the default. */
  @state() private toggled = new Set<string>();

  static styles = css`
    :host {
      display: block;
      font-family: var(--sl-font-mono);
      font-size: var(--sl-font-size-x-small);
    }
    .file {
      border: 1px solid var(--console-hairline, var(--sl-color-neutral-200));
      border-radius: var(--sl-border-radius-medium);
      margin: var(--sl-spacing-2x-small) 0;
      overflow: hidden;
    }
    .file-head {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-x-small);
      width: 100%;
      padding: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
      background: var(--console-surface-raised, var(--sl-color-neutral-50));
      border: 0;
      color: inherit;
      font: inherit;
      text-align: left;
      cursor: pointer;
    }
    .path {
      flex: 1;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .added {
      color: var(--sl-color-success-600);
    }
    .removed {
      color: var(--sl-color-danger-600);
    }
    pre {
      margin: 0;
      overflow-x: auto;
    }
    .line {
      display: block;
      padding: 0 var(--sl-spacing-x-small);
      white-space: pre;
    }
    .line.add {
      background: color-mix(
        in srgb,
        var(--sl-color-success-500) 16%,
        transparent
      );
    }
    .line.del {
      background: color-mix(
        in srgb,
        var(--sl-color-danger-500) 16%,
        transparent
      );
    }
    .line.hunk {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    .sign {
      display: inline-block;
      width: 1.2em;
      user-select: none;
    }
  `;

  private expanded(file: DiffFile): boolean {
    const byDefault = file.lines.length <= COLLAPSE_AFTER_LINES;
    return this.toggled.has(file.path) ? !byDefault : byDefault;
  }

  private toggle(path: string): void {
    const next = new Set(this.toggled);
    if (next.has(path)) next.delete(path);
    else next.add(path);
    this.toggled = next;
  }

  private renderFile(file: DiffFile) {
    const open = this.expanded(file);
    return html`<div class="file" data-testid="diff-file">
      <button
        class="file-head"
        aria-expanded=${open ? 'true' : 'false'}
        @click=${() => this.toggle(file.path)}
      >
        <span aria-hidden="true">${open ? '▾' : '▸'}</span>
        <span class="path">${file.path}</span>
        <span class="added">+${file.added}</span>
        <span class="removed">-${file.removed}</span>
      </button>
      ${
        open
          ? html`<pre>
${file.lines.map(
                (line) =>
                  html`<span class="line ${line.kind}" data-kind=${line.kind}
                    ><span class="sign"
                      >${
                        line.kind === 'add'
                          ? '+'
                          : line.kind === 'del'
                            ? '-'
                            : ' '
                      }</span
                    >${line.text}</span
                  >`
              )}</pre>`
          : nothing
      }
    </div>`;
  }

  render() {
    const files = parseUnifiedDiff(this.diff, this.path);
    if (!files.length) return nothing;
    return html`${files.map((file) => this.renderFile(file))}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'talk-diff-view': TalkDiffView;
  }
}
