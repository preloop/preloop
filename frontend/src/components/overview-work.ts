/**
 * Work delivered: PRs opened and merged, issues, generated artifacts.
 *
 * What counts is a server-side rule set (kind, source, match, label); this
 * card shows whatever kinds the rules return, so a later user-defined kind
 * appears without a frontend change. Clicking a bar (here or in Pulse)
 * narrows the list to that bucket.
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '../components/relative-time-label.ts';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  bucketLabel,
  bucketRange,
  getWorkDelivered,
  BandReadError,
  type BandWindow,
  type WorkDeliveredResponse,
  type WorkItem,
} from '../overview-bands-api';
import { histogramStyles, renderHistogram } from './band-histogram';
import { renderWindowPicker, windowPickerStyles } from './overview-pulse';

/** Colors per built-in kind; other kinds cycle through the rest. */
const KIND_COLORS: Record<string, string> = {
  pull_request_merged: 'var(--sl-color-success-600)',
  pull_request_opened: 'var(--sl-color-primary-500)',
  issue: 'var(--sl-color-warning-500)',
  artifact: 'var(--sl-color-neutral-400)',
};
const EXTRA_COLORS = [
  'var(--sl-color-violet-500)',
  'var(--sl-color-cyan-600)',
  'var(--sl-color-pink-500)',
];
/** Display order: merged first, it is the strongest signal. */
const KIND_ORDER = [
  'pull_request_merged',
  'pull_request_opened',
  'issue',
  'artifact',
];
const LIST_LIMIT = 8;

export function kindColor(kind: string, index: number): string {
  return KIND_COLORS[kind] ?? EXTRA_COLORS[index % EXTRA_COLORS.length];
}

export function orderedTotals(
  totals: WorkDeliveredResponse['totals']
): WorkDeliveredResponse['totals'] {
  const rank = (kind: string) => {
    const i = KIND_ORDER.indexOf(kind);
    return i === -1 ? KIND_ORDER.length : i;
  };
  return [...totals].sort(
    (a, b) => rank(a.kind) - rank(b.kind) || a.label.localeCompare(b.label)
  );
}

/** Items in a bucket (or all), newest first, capped for the card. */
export function visibleItems(
  items: WorkItem[],
  selected: number | null,
  limit = LIST_LIMIT
): WorkItem[] {
  return items
    .filter((item) => selected === null || item.bucket === selected)
    .slice(0, limit);
}

@customElement('overview-work')
export class OverviewWork extends LitElement {
  @property({ type: String }) window: BandWindow = '1d';
  @property({ type: Number }) selected: number | null = null;
  @property({ attribute: false }) data: WorkDeliveredResponse | null = null;

  @state() private error: string | null = null;
  /** The reader lacks the permission behind this band: render nothing. */
  @state() private forbidden = false;
  private fetched: BandWindow | null = null;
  private controller: AbortController | null = null;

  static styles = [
    unsafeCSS(consoleStyles),
    histogramStyles,
    windowPickerStyles,
    css`
      :host {
        display: block;
      }
      sl-card {
        height: 100%;
      }
      .card-header {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
      }
      .totals {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        margin: var(--sl-spacing-small) 0;
        font-size: var(--console-text-meta);
        color: var(--sl-color-neutral-600);
      }
      .total strong {
        color: var(--sl-color-neutral-900);
        font-size: var(--console-stat-value);
        font-variant-numeric: tabular-nums;
        margin-right: 4px;
        line-height: 1;
      }
      .swatch {
        display: inline-block;
        width: 8px;
        height: 8px;
        border-radius: 2px;
        margin-right: 6px;
      }
      ul {
        list-style: none;
        margin: var(--sl-spacing-small) 0 0;
        padding: 0;
        display: grid;
        gap: var(--sl-spacing-x-small);
      }
      li {
        display: grid;
        grid-template-columns: auto minmax(0, 1fr) auto;
        gap: var(--sl-spacing-x-small);
        align-items: baseline;
        font-size: var(--console-text-meta);
      }
      .item-title {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        color: var(--sl-color-neutral-900);
      }
      .item-meta {
        display: block;
        color: var(--console-meta-color);
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .when {
        color: var(--console-meta-color);
        white-space: nowrap;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .selection {
        font-size: var(--console-text-meta);
        color: var(--sl-color-neutral-700);
        margin-top: var(--sl-spacing-x-small);
      }
    `,
  ];

  protected updated(): void {
    if (this.data && this.fetched === null) return;
    if (this.fetched !== this.window) void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.controller?.abort();
  }

  async load(): Promise<void> {
    this.fetched = this.window;
    this.controller?.abort();
    const controller = new AbortController();
    this.controller = controller;
    try {
      const data = await getWorkDelivered(this.window, controller.signal);
      if (!Array.isArray(data?.buckets)) throw new BandReadError(500);
      this.data = data;
      this.error = null;
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof BandReadError && error.status === 403) {
        this.forbidden = true;
        return;
      }
      this.error =
        error instanceof Error
          ? error.message
          : 'Work delivered could not be loaded.';
    }
  }

  private emit(name: string, detail: unknown): void {
    this.dispatchEvent(
      new CustomEvent(name, { detail, bubbles: true, composed: true })
    );
  }

  render() {
    if (this.forbidden) return nothing;
    const data = this.data?.window === this.window ? this.data : null;
    return html`<sl-card class="content-card" data-testid="overview-work">
      <div class="card-header">
        <div class="card-title">Work delivered</div>
        ${renderWindowPicker(this.window, (w) =>
          this.emit('band-window-change', w)
        )}
      </div>
      ${
        this.error
          ? html`<p class="meta" role="alert">${this.error}</p>`
          : data
            ? this.renderBody(data)
            : html`<sl-skeleton style="height: 180px"></sl-skeleton>`
      }
    </sl-card>`;
  }

  private renderBody(data: WorkDeliveredResponse) {
    const totals = orderedTotals(data.totals);
    const series = totals.map((t, i) => ({
      key: t.kind,
      label: t.label,
      color: kindColor(t.kind, i),
      values: data.buckets.map((b) => b.counts[t.kind] ?? 0),
    }));
    const colors = new Map(series.map((s) => [s.key, s.color]));
    const items = visibleItems(data.items, this.selected);
    const sel = this.selected;
    const selBucket = sel !== null ? data.buckets[sel] : undefined;
    return html`
      <div class="totals">
        ${totals.map(
          (t) =>
            html`<span class="total" data-kind=${t.kind}
              ><span
                class="swatch"
                style="background: ${colors.get(t.kind)}"
              ></span
              ><strong>${t.count}</strong>${t.label}</span
            >`
        )}
      </div>
      ${renderHistogram({
        label: 'Work delivered per bucket',
        series,
        ticks: data.buckets.map((b) =>
          bucketLabel(b.start, data.bucket_seconds)
        ),
        selected: sel,
        onSelect: (index) => this.emit('band-bucket-select', index),
        height: 56,
      })}
      ${
        selBucket
          ? html`<div class="selection">
              Showing ${bucketRange(selBucket.start, data.bucket_seconds)}
            </div>`
          : nothing
      }
      ${
        items.length === 0
          ? html`<p class="meta">
              ${
                sel !== null
                  ? 'Nothing delivered in this bucket.'
                  : 'No PRs, issues or artifacts in this window yet.'
              }
            </p>`
          : html`<ul data-testid="work-items">
              ${items.map((item) => this.renderItem(item, colors))}
            </ul>`
      }
      ${
        data.truncated
          ? html`<p class="meta">
              A source hit its read limit; counts may be low.
            </p>`
          : nothing
      }
    `;
  }

  private renderItem(item: WorkItem, colors: Map<string, string>) {
    const who = [
      item.actor,
      item.session_title ? `session: ${item.session_title}` : null,
    ]
      .filter(Boolean)
      .join(' · ');
    const external = item.url?.startsWith('http');
    return html`<li>
      <span
        class="swatch"
        title=${item.label}
        style="background: ${colors.get(item.kind) ?? 'currentColor'}"
      ></span>
      <span style="min-width: 0">
        ${
          item.url
            ? html`<a
                class="item-title"
                href=${item.url}
                target=${external ? '_blank' : nothing}
                rel=${external ? 'noopener noreferrer' : nothing}
                >${item.title}</a
              >`
            : html`<span class="item-title">${item.title}</span>`
        }
        <span class="item-meta"
          >${item.label}${
            who
              ? html` ·
                ${
                  item.session_id
                    ? html`<a
                        href="/console/runtime-sessions?sessionId=${item.session_id}"
                        >${who}</a
                      >`
                    : who
                }`
              : nothing
          }</span
        >
      </span>
      <relative-time-label
        class="when"
        .timestamp=${item.at}
      ></relative-time-label>
    </li>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'overview-work': OverviewWork;
  }
}
