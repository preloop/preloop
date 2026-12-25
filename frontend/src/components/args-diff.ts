import { visibleLine, visibleText } from '../utils/visible-text';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import './approval-request-content';
import { diffLines, toDiffLines, type DiffLine } from '../utils/line-diff';

/** One before/after pair pulled out of a tool call's arguments. */
export interface ArgsFileEdit {
  /** File the edit applies to, when the call names one. */
  path?: string;
  before: string;
  after: string;
}

function asString(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined;
}

function pathOf(args: Record<string, unknown>): string | undefined {
  return (
    asString(args.file_path) ??
    asString(args.filePath) ??
    asString(args.path) ??
    asString(args.notebook_path)
  );
}

function pairOf(entry: Record<string, unknown>): ArgsFileEdit | null {
  const before = asString(entry.old_string) ?? asString(entry.oldText);
  const after = asString(entry.new_string) ?? asString(entry.newText);
  if (before === undefined || after === undefined) return null;
  if (before === after) return null;
  return { before, after };
}

/**
 * Read the file edits out of a tool call's arguments.
 *
 * Covers the three shapes agents actually send: a single `old_string` /
 * `new_string` replacement, a list of them under `edits`, and a whole-file
 * `content` write, which is a diff against nothing. Anything else has no
 * before and no after, so it has no diff and the caller shows the raw
 * arguments instead.
 */
export function fileEditsFromArgs(
  args: Record<string, unknown> | null | undefined
): ArgsFileEdit[] {
  if (!args || typeof args !== 'object') return [];
  const path = pathOf(args);

  const single = pairOf(args);
  if (single) return [{ ...single, path }];

  if (Array.isArray(args.edits)) {
    const edits = args.edits
      .filter(
        (entry): entry is Record<string, unknown> =>
          !!entry && typeof entry === 'object'
      )
      .map((entry) => pairOf(entry))
      .filter((edit): edit is ArgsFileEdit => edit !== null)
      .map((edit) => ({ ...edit, path }));
    if (edits.length > 0) return edits;
  }

  const content = asString(args.content);
  if (content !== undefined && path) {
    return [{ path, before: '', after: content }];
  }

  return [];
}

const PATH_KEYS = ['file_path', 'filePath', 'path', 'notebook_path'];

/** The keys a before/after pair is read from. */
function pairKeys(entry: Record<string, unknown>): string[] {
  return [
    ['old_string', 'oldText'],
    ['new_string', 'newText'],
  ].flatMap((names) =>
    names.filter((name) => asString(entry[name]) !== undefined).slice(0, 1)
  );
}

/**
 * The arguments a diff does not show.
 *
 * The shape of the arguments decides whether a call is drawn as a diff, and
 * the agent chooses that shape. Whatever the diff leaves out is still part of
 * what the approver allows, so it is drawn under the diff.
 */
export function argumentsBesideDiff(
  args: Record<string, unknown> | null | undefined
): Record<string, unknown> {
  if (!args || fileEditsFromArgs(args).length === 0) return {};
  const shown = new Set<string>();
  const pathKey = PATH_KEYS.find((key) => asString(args[key]) !== undefined);
  if (pathKey && args[pathKey]) shown.add(pathKey);

  if (pairOf(args)) {
    pairKeys(args).forEach((key) => shown.add(key));
  } else if (
    Array.isArray(args.edits) &&
    fileEditsFromArgs({ edits: args.edits }).length > 0
  ) {
    // An entry with anything but its pair keeps the whole list visible.
    const complete = args.edits.every(
      (entry) =>
        !!entry &&
        typeof entry === 'object' &&
        pairOf(entry) !== null &&
        Object.keys(entry).length === pairKeys(entry).length
    );
    if (complete) shown.add('edits');
  } else {
    shown.add('content');
  }
  return Object.fromEntries(
    Object.entries(args).filter(([key]) => !shown.has(key))
  );
}

/** Longest diff or argument block shown before it collapses. */
export const COLLAPSE_LINE_LIMIT = 40;

/** What a collapsed block shows, and the label of the button that expands it. */
export interface CollapsePlan {
  /** Number of lines to render while collapsed (all of them if not collapsed). */
  visible: number;
  total: number;
  collapsed: boolean;
  /** Button label, e.g. "Show all 2000 lines (+2000 -0)"; empty if not collapsed. */
  label: string;
}

/**
 * Decide whether a block of lines collapses and what its expand button says.
 *
 * A 53 KB Write rendered as 29 viewports, so the decision controls fell far
 * below the fold. Blocks over the limit show their first lines and a button
 * that names the full size, with added and removed counts for diffs.
 */
export function planCollapse(
  lines: ReadonlyArray<{ type: string }> | number,
  expanded = false,
  limit = COLLAPSE_LINE_LIMIT
): CollapsePlan {
  const total = typeof lines === 'number' ? lines : lines.length;
  if (expanded || total <= limit) {
    return { visible: total, total, collapsed: false, label: '' };
  }
  let label = `Show all ${total} lines`;
  if (typeof lines !== 'number') {
    const added = lines.filter((l) => l.type === 'added').length;
    const removed = lines.filter((l) => l.type === 'removed').length;
    label += ` (+${added} -${removed})`;
  }
  return { visible: limit, total, collapsed: true, label };
}

/**
 * The file edits in an approval, shown as a diff.
 *
 * An approval for an edit used to print the whole call as JSON, so deciding
 * whether the change was safe meant reading two long escaped strings side by
 * side and spotting the difference by eye. This shows what leaves and what
 * arrives, and keeps the exact payload one click away under Raw, because the
 * diff is a reading aid and the raw arguments are the thing being approved.
 */
@customElement('args-diff')
export class ArgsDiff extends LitElement {
  /** The tool call arguments, already stripped of approval metadata. */
  @property({ attribute: false })
  args: Record<string, unknown> | null = null;

  /** The formatted arguments to show when there is no diff, or under Raw. */
  @property({ type: String })
  raw = '';

  /** Never cut here: the host bounds the content and says what it hides. */
  @property({ type: Boolean, reflect: true })
  full = false;

  @state()
  private showRaw = false;

  @state()
  private expanded = false;

  static styles = css`
    :host {
      display: block;
    }

    .raw,
    .diff {
      background: var(--console-page);
      border-radius: 4px;
      font-family: var(--sl-font-mono, monospace);
      font-size: 0.875rem;
    }

    .raw {
      padding: 1rem;
      max-height: 24rem;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
    }

    :host([full]) .raw {
      max-height: none;
    }

    .toolbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: var(--sl-spacing-small);
      margin-bottom: 0.5rem;
    }

    .path {
      font-family: var(--sl-font-mono, monospace);
      font-size: 0.8125rem;
      color: var(--console-meta-color);
      overflow-wrap: anywhere;
    }

    .diff {
      padding: 0.5rem 0;
      overflow: hidden;
    }

    .edit-label {
      padding: 0.25rem 1rem 0.5rem;
      font-family: var(--sl-font-sans);
      font-size: 0.8125rem;
      color: var(--console-meta-color);
    }

    .edit + .edit {
      margin-top: 0.5rem;
      border-top: 1px solid var(--console-hairline);
      padding-top: 0.5rem;
    }

    .line {
      display: flex;
      gap: 0.5rem;
      padding: 0 1rem;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }

    .sign {
      flex: 0 0 auto;
      width: 0.75rem;
      color: var(--console-meta-color);
      user-select: none;
    }

    /*
     * Added versus removed is a tint and a sign on screen, which is colour
     * plus a glyph a screen reader reads as "plus". The word goes in the
     * accessibility tree instead, and is left out of a selection so copying
     * the diff still yields the file's own text.
     */
    .state {
      position: absolute;
      width: 1px;
      height: 1px;
      margin: -1px;
      padding: 0;
      overflow: hidden;
      clip: rect(0 0 0 0);
      clip-path: inset(50%);
      white-space: nowrap;
      user-select: none;
    }

    /* States are 16% tints with -800 ink, not solid paint (D27). */
    .line.removed {
      background: color-mix(
        in srgb,
        var(--sl-color-danger-500) 16%,
        transparent
      );
      color: var(--sl-color-danger-800);
    }

    .line.removed .sign {
      color: var(--sl-color-danger-800);
    }

    .line.added {
      background: color-mix(
        in srgb,
        var(--sl-color-success-500) 16%,
        transparent
      );
      color: var(--sl-color-success-800);
    }

    .line.added .sign {
      color: var(--sl-color-success-800);
    }

    .expand {
      padding: 0.25rem 1rem;
    }

    .beside {
      margin-top: 1rem;
    }

    .beside-label {
      margin-bottom: 0.5rem;
      font-size: 0.8125rem;
      color: var(--console-meta-color);
    }

    .empty {
      padding: 0 1rem;
      font-family: var(--sl-font-sans);
      font-size: 0.8125rem;
      color: var(--console-meta-color);
    }
  `;

  /** The edits this call describes, if it describes any. */
  get edits(): ArgsFileEdit[] {
    return fileEditsFromArgs(this.args);
  }

  private toggleRaw() {
    this.showRaw = !this.showRaw;
  }

  private renderLine(line: DiffLine) {
    const sign =
      line.type === 'added' ? '+' : line.type === 'removed' ? '-' : ' ';
    const state =
      line.type === 'added'
        ? 'Added: '
        : line.type === 'removed'
          ? 'Removed: '
          : '';
    return html`
      <div class="line ${line.type}">
        ${state ? html`<span class="state">${state}</span>` : nothing}<span
          class="sign"
          aria-hidden="true"
          >${sign}</span
        ><span class="text">${visibleText(line.text) || ' '}</span>
      </div>
    `;
  }

  private get whole(): boolean {
    return this.full || this.expanded;
  }

  private expand() {
    this.expanded = true;
  }

  private renderExpand(plan: CollapsePlan) {
    if (!plan.collapsed) return nothing;
    return html`<div class="expand">
      <sl-button
        size="small"
        variant="text"
        data-testid="expand-lines"
        @click=${this.expand}
        >${plan.label}</sl-button
      >
    </div>`;
  }

  private renderRaw() {
    const rawLines = this.raw.split('\n');
    const plan = planCollapse(rawLines.length, this.whole);
    const text = plan.collapsed
      ? rawLines.slice(0, plan.visible).join('\n')
      : this.raw;
    // On one line with its tags: this block keeps white space.
    const shown = visibleText(text);
    return html`<div class="raw" data-testid="args-raw">${shown}</div>
      ${this.renderExpand(plan)}`;
  }

  private renderEdit(
    edit: ArgsFileEdit,
    index: number,
    total: number,
    budget: { left: number }
  ) {
    const all = diffLines(
      edit.before === '' ? [] : toDiffLines(edit.before),
      edit.after === '' ? [] : toDiffLines(edit.after)
    );
    const lines = this.whole ? all : all.slice(0, Math.max(0, budget.left));
    budget.left -= lines.length;
    if (!this.whole && lines.length === 0 && all.length > 0) return nothing;
    return html`
      <div class="edit">
        ${
          total > 1
            ? html`<div class="edit-label">Edit ${index + 1} of ${total}</div>`
            : nothing
        }
        ${
          lines.length === 0
            ? html`<div class="empty">No text changes.</div>`
            : lines.map((line) => this.renderLine(line))
        }
      </div>
    `;
  }

  render() {
    const edits = this.edits;
    if (edits.length === 0) {
      return this.renderRaw();
    }
    const allLines = edits.flatMap((edit) =>
      diffLines(
        edit.before === '' ? [] : toDiffLines(edit.before),
        edit.after === '' ? [] : toDiffLines(edit.after)
      )
    );
    const plan = planCollapse(allLines, this.whole);
    const budget = { left: plan.visible };

    const path = edits.find((edit) => edit.path)?.path;
    const beside = argumentsBesideDiff(this.args);
    return html`
      <div class="toolbar">
        <span class="path">${visibleLine(path ?? '')}</span>
        <!--
          The label says what the next click does rather than carrying
          aria-pressed: sl-button is a host with no button role of its own and
          does not forward the attribute to the button in its shadow root, so
          a pressed state set here would never reach a screen reader.
        -->
        <sl-button
          size="small"
          variant="text"
          data-testid="raw-toggle"
          @click=${this.toggleRaw}
        >
          ${this.showRaw ? 'Show diff' : 'Show raw'}
        </sl-button>
      </div>
      ${
        this.showRaw
          ? this.renderRaw()
          : html`<div class="diff" data-testid="args-diff">
                ${edits.map((edit, index) =>
                  this.renderEdit(edit, index, edits.length, budget)
                )}
              </div>
              ${this.renderExpand(plan)}
              ${
                Object.keys(beside).length > 0
                  ? html`<div class="beside" data-testid="args-beside-diff">
                      <div class="beside-label">Other arguments</div>
                      <approval-request-content
                        ?full=${this.full}
                        .args=${beside}
                      ></approval-request-content>
                    </div>`
                  : nothing
              }`
      }
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'args-diff': ArgsDiff;
  }
}
