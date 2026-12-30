import { css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { pendingCell } from './pending-cell';
import './session-subagents';
import { subagentOrigin } from './session-subagents';
import {
  ConsoleWindowedList,
  shortName,
  type ConsoleRow,
} from './console-windowed-list';
import { pressConsoleLink } from '../console-transition';
import { costLabel, type CostLabel } from '../utils/cost-label';
import { formatEstimate } from '../work-case-api';
import type { SessionRow } from '../session-reader-api';
import { sessionLabels } from '../utils/session-labels';
import { sessionTitle } from '../utils/session-title';
import {
  openSessionWindow,
  sessionCaseHref,
  sessionEntryMode,
  sessionHref,
} from '../utils/session-window';
import { formatAbsoluteTime, formatRelativeTime } from '../utils/date';
import { agentKindLabel } from '../utils/agent-kinds';
import { stateLabels } from '../views/authed/session-criteria';
import consoleStyles from '../styles/console-styles.css?inline';

export function duration(seconds: number): string {
  if (seconds == null) return 'Unreported';
  const mins = Math.floor(seconds / 60);
  const days = Math.floor(mins / 1440);
  if (days >= 7) return `${days.toLocaleString()} days`;
  if (days) return `${days}d ${Math.floor(mins / 60) % 24}h`;
  return mins >= 60
    ? `${Math.floor(mins / 60)}h ${mins % 60}m`
    : mins
      ? `${mins}m ${seconds % 60}s`
      : seconds + 's';
}

export function cost(amount: number | null, currency = 'USD'): string {
  if (amount == null || !Number.isFinite(amount)) return 'Price unknown';
  return 'est. ' + formatEstimate(amount, currency);
}

/** What a session cost, worded as on every other page. */
export function sessionCostLabel(row: SessionRow): CostLabel {
  const say = (text: string): CostLabel => ({
    kind: 'unknown',
    text,
    note: '',
    title: text,
  });
  if (row.cost_withheld === true) return say('Withheld');
  if (row.cost_withheld !== false) return say('Unknown');
  if (!row.request_count) return say('Not metered');
  if (row.currency === 'MIXED') return say('Multiple currencies');
  // List prices are in USD, and covered use has no currency of its own.
  const covered = !!row.subscription?.request_count;
  const currency = row.currency || (covered ? 'USD' : null);
  if (!currency || (row.unpriced_requests == null && !covered))
    return say('Unpriced');
  const format = (value: number): string => formatEstimate(value, currency);
  return costLabel(
    {
      amount: row.estimated_cost,
      requests: row.request_count,
      unpriced: row.unpriced_requests,
      failed: row.failed_requests,
      covered: row.subscription,
    },
    format,
    format
  );
}

/** The same in one line, for a sentence or a list of facts. */
export function sessionPrice(row: SessionRow): string {
  const { text, note } = sessionCostLabel(row);
  return note ? `${text}, ${note}` : text;
}

export function agent(row: SessionRow): string {
  return (
    row.agent_name ||
    (row.agent_kind && agentKindLabel(row.agent_kind)) ||
    'Unreported'
  );
}

const narrow = css`
  thead,
  .wide,
  .activity {
    display: none;
  }
  tr.data {
    grid-template-columns: minmax(0, 1fr) auto 44px;
    column-gap: 6px;
    padding: 6px 6px 6px 12px;
    min-height: 71px;
  }
  td,
  td:first-child {
    padding: 0;
  }
  .subject {
    /* The free part below the name holds the line of facts. */
    min-height: 58px;
    justify-content: flex-start;
    padding-block: 6px 31px;
    box-sizing: border-box;
  }
  .small {
    display: block;
    position: relative;
    width: calc(100cqi - 64px);
    margin-block: -29px 10px;
    pointer-events: none;
  }
  .state {
    align-self: start;
  }
  .details {
    align-items: flex-start;
    padding-top: 6px;
  }
  .data:has(.lineage) {
    padding-top: 6px;
  }
  td.lineage {
    padding: 0 0 6px;
  }
  .action {
    grid-area: 1/3/2/4;
  }
  .stroke {
    margin-block: 4px;
  }
`;

/** The shared list owns measurement, scroll, focus pinning and load-more. */
@customElement('session-table')
export class SessionTable extends ConsoleWindowedList<SessionRow> {
  @property() account = '';
  @property({ type: Boolean }) costs = false;
  @property({ type: Boolean }) confirmed = false;
  /** The costs are being read again, so say nothing about them yet. */
  @property({ type: Boolean }) checking = false;
  @property({ attribute: false }) warm?: (row: SessionRow) => void;
  /** Rows that scroll away and come back keep their subagents open. */
  @state() private unfolded: ReadonlySet<string> = new Set();

  constructor() {
    super();
    this.present = (row) => ({
      id: row.id,
      name: sessionTitle(row),
      href: sessionCaseHref(row.id, { mode: sessionEntryMode(row) }),
      facts: [],
    });
  }

  private unfold(id: string, open: boolean): void {
    const next = new Set(this.unfolded);
    if (open) next.add(id);
    else next.delete(id);
    this.unfolded = next;
  }

  private sortByColumn(sort: string): void {
    this.dispatchEvent(new CustomEvent('sort-change', { detail: sort }));
  }

  private costCell(row: SessionRow): unknown {
    const { text, note, title } = sessionCostLabel(row);
    return html`<span title=${title}
      >${text}${note ? html`<small>${note}</small>` : nothing}</span
    >`;
  }

  protected override renderCells(item: ConsoleRow, index: number): unknown {
    const row = this.rows[index];
    const labels = sessionLabels(row);
    const label = agent(row);
    const model = row.model || 'Unreported';
    const elapsed = duration(row.duration_seconds);
    const turns = row.turn_count?.toLocaleString() ?? '—';
    const warm = () => this.warm?.(row);
    return html`
      <td class="name">
        <a
          class="subject"
          href=${item.href}
          title=${item.name}
          @pointerdown=${pressConsoleLink}
          @focus=${warm}
          @pointerenter=${warm}
        >
          <span class="title">${shortName(item.name)}</span>
          ${labels ? html`<span class="meta context" title=${labels}>${labels}</span>` : nothing}
          <span class="meta activity"
            ><time
              datetime=${row.last_activity_at}
              title=${formatAbsoluteTime(row.last_activity_at)}
              >${formatRelativeTime(row.last_activity_at)}</time
            >${row.can_continue ? ' · Can continue' : ''}</span
          >
        </a>
        <span class="meta small"
          >${label} · ${model} · ${turns}
          ${row.turn_count === 1 ? 'turn' : 'turns'} · ${elapsed}</span
        >
      </td>
      <td class="state">
        <button
          class="details"
          aria-label=${stateLabels[row.state] + ' · Details for ' + item.name}
          title="Session details"
          @click=${() => this.dispatchEvent(new CustomEvent('session-details', { detail: row }))}
        >
          ${row.state === 'live' ? html`<sl-badge class="chip" pill variant="success">Live</sl-badge>` : html`<sl-badge class="chip" pill variant="neutral">${stateLabels[row.state]}</sl-badge>`}
        </button>
      </td>
      <td class="wide" title=${label}>${label}</td>
      <td class="wide" title=${model}>${model}</td>
      <td class="wide num">${turns}</td>
      <td class="wide num">${elapsed}</td>
      ${this.costs ? html`<td class="wide num cost">${this.confirmed ? this.costCell(row) : this.checking ? pendingCell() : '—'}</td>` : nothing}
      <td class="action">
        <a
          class="window"
          title="Open in window"
          aria-label=${'Open in window · ' + item.name}
          href=${sessionCaseHref(row.id, { mode: sessionEntryMode(row), popup: true })}
          @click=${(event: MouseEvent) => openSessionWindow(event, this.account, row.id, { mode: sessionEntryMode(row) })}
        >
          <sl-icon name="box-arrow-up-right"></sl-icon
        ></a>
      </td>
      ${
        row.excerpt
          ? html`<td class="excerpt">
              <a
                href=${sessionHref(row.id, row.match_id)}
                @pointerdown=${pressConsoleLink}
                @focus=${warm}
                @pointerenter=${warm}
                >${row.excerpt.replace(/<\/?mark>/g, '')}</a
              >
            </td>`
          : nothing
      }
      ${
        row.is_subagent || row.subagents
          ? html`<td class="lineage">
              ${row.is_subagent ? html`<div>${subagentOrigin(row)}</div>` : nothing}
              ${
                row.subagents
                  ? html`<session-subagents
                      .parentId=${row.runtime_session_id ?? ''}
                      .counts=${row.subagents}
                      .open=${this.unfolded.has(row.id)}
                      @subagents-toggle=${(event: CustomEvent<boolean>) =>
                        this.unfold(row.id, event.detail)}
                    ></session-subagents>`
                  : nothing
              }
            </td>`
          : nothing
      }
    `;
  }

  override render(): unknown {
    return html`<table
        aria-label="Sessions"
        aria-busy=${this.loading}
        aria-rowcount=${this.count ? this.count.matched + 1 : -1}
        class=${this.costs ? 'metered' : ''}
      >
        <thead>
          <tr aria-rowindex="1">
            <th
              aria-sort=${this.sort === 'last_activity' ? 'descending' : 'none'}
            >
              <button
                title="Sort by last activity"
                @click=${() => this.sortByColumn('last_activity')}
              >
                Session
              </button>
            </th>
            <th aria-sort=${this.sort === 'live' ? 'descending' : 'none'}>
              <button
                title="Live first"
                @click=${() => this.sortByColumn('live')}
              >
                State
              </button>
            </th>
            <th>Agent</th>
            <th>Model</th>
            <th class="num">Turns</th>
            <th class="num">Duration</th>
            ${this.costs ? html`<th class="num cost" aria-sort=${this.sort === 'cost' ? 'descending' : 'none'}><button @click=${() => this.sortByColumn('cost')}>Cost</button></th>` : nothing}
            <th aria-label="Open in window"></th>
          </tr>
        </thead>
        <tbody @scroll=${this.handleScroll}>
          ${
            this.loading
              ? Array.from(
                  { length: 16 },
                  () =>
                    html`<tr class="data" data-skeleton-row aria-hidden="true">
                      <td>
                        <span class="stroke"></span
                        ><span class="stroke short"></span>
                      </td>
                      <td><span class="stroke short"></span></td>
                      ${Array.from({ length: this.costs ? 5 : 4 }, () => html`<td class="wide"><span class="stroke"></span></td>`)}
                    </tr>`
                )
              : this.renderBody()
          }
        </tbody>
      </table>
      ${this.more ? html`<button class="more" aria-disabled=${this.fetching} @click=${this.requestMore}>Load more</button>` : nothing}`;
  }

  static override styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        container-type: inline-size;
      }
      table,
      thead,
      tbody {
        display: block;
        width: 100%;
      }
      table {
        box-sizing: border-box;
        border-spacing: 0;
        border-radius: var(--console-card-radius);
        background: var(--console-surface);
        overflow: hidden;
        border: var(--console-card-border);
        box-shadow: var(--console-card-shadow);
      }
      tbody {
        max-height: var(--console-list-height, 80dvh);
        overflow: auto;
        overflow-anchor: none;
      }
      tr {
        display: grid;
        grid-template-columns: minmax(0, 1fr) 9% 15% 17% 8% 11% 52px;
        align-items: center;
        position: relative;
      }
      .metered tr {
        grid-template-columns: minmax(0, 1fr) 9% 14% 12% 6% 8% 14% 52px;
      }
      th,
      td {
        padding: 0 10px;
        min-width: 0;
        text-align: left;
        white-space: nowrap;
      }
      th:first-child,
      td:first-child {
        padding-left: 16px;
      }
      th {
        height: max(37px, var(--hit));
        display: flex;
        align-items: center;
        font-weight: 500;
      }
      th,
      .meta,
      .window {
        color: var(--console-meta-color);
      }
      th,
      .meta,
      .num,
      .excerpt,
      .more {
        font-size: var(--console-text-meta);
      }
      .data {
        min-height: 60px;
        border-top: 1px solid var(--console-hairline);
        box-sizing: border-box;
      }
      .data:hover {
        background: var(--console-hover-tint);
      }
      .title,
      .meta,
      .wide,
      .excerpt a {
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .num {
        text-align: right;
        justify-content: flex-end;
        font-variant-numeric: tabular-nums;
      }
      button {
        font: inherit;
        background: none;
        border: 0;
        color: inherit;
        padding: 0;
        cursor: pointer;
      }
      button,
      .window,
      .subject,
      .excerpt a {
        min-width: var(--hit);
        min-height: var(--hit);
        display: inline-flex;
        align-items: center;
        justify-content: center;
      }
      .subject,
      .excerpt a {
        display: flex;
        flex-direction: column;
        align-items: stretch;
        color: var(--console-link-color);
        text-decoration: none;
      }
      .subject.pending,
      .excerpt a.pending {
        background: var(--console-hover-tint);
      }
      .subject::after {
        position: absolute;
        content: '';
        inset: 0;
      }
      .subject:focus-visible::after {
        outline: 2px solid var(--console-action);
        outline-offset: -2px;
      }
      /* The name takes the spare width, then more lines: its length is bound. */
      .title {
        white-space: normal;
        overflow-wrap: anywhere;
        font-weight: 600;
        line-height: 21px;
      }
      .wide {
        white-space: normal;
        overflow-wrap: anywhere;
        line-height: 1.35;
        padding-block: 8px;
      }
      .cost small {
        display: block;
        font-size: inherit;
        color: var(--console-meta-color);
      }
      .subject {
        padding-block: 8px;
      }
      .context {
        white-space: normal;
        overflow-wrap: anywhere;
      }
      .meta {
        line-height: 19px;
      }
      .small {
        display: none;
      }
      .window,
      .details,
      .excerpt a {
        position: relative;
        border-radius: var(--sl-border-radius-medium);
      }
      .details:hover,
      .window:hover,
      .more:hover {
        background: var(--console-hover-tint);
      }
      .action {
        text-align: center;
        padding: 0;
      }
      .window {
        font-size: var(--console-text-body);
      }
      .window:hover,
      th button:hover {
        color: var(--console-link-color);
      }
      .excerpt {
        grid-column: 1/-1;
        white-space: normal;
        overflow-wrap: anywhere;
        padding: 0 16px;
      }
      .excerpt a {
        display: block;
        line-height: 1.55;
      }
      /* Above the row's own link, which covers the whole row. */
      .lineage {
        grid-column: 1/-1;
        white-space: normal;
        padding: 0 16px 6px;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        pointer-events: none;
      }
      /* The name brings 8px of its own. */
      .data:has(.lineage) {
        padding-top: 2px;
      }
      .lineage div {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .lineage a,
      .lineage session-subagents {
        position: relative;
        pointer-events: auto;
      }
      .data:has(.excerpt) {
        row-gap: 6px;
        padding-block: 8px;
      }
      .more {
        display: block;
        margin: 12px auto;
        padding-inline: 12px;
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
      }
      .stroke {
        display: block;
        width: 72%;
        height: 12px;
        background: var(--console-hairline);
        border-radius: var(--sl-border-radius-small);
      }
      .short {
        width: 45%;
        margin-top: 6px;
      }
      @container (max-width:900px) {
        .cost {
          display: none;
        }
        tr,
        .metered tr {
          grid-template-columns: minmax(0, 1fr) 11% 15% 17% 8% 12% 48px;
        }
        th,
        td {
          padding-inline: 6px;
        }
      }
      @media (max-width: 1199px) {
        .cost {
          display: none;
        }
        tr,
        .metered tr {
          grid-template-columns: minmax(0, 1fr) 11% 15% 17% 8% 12% 48px;
        }
        th,
        td {
          padding-inline: 6px;
        }
      }
      @container (max-width:640px) {
        ${narrow} .metered tr.data {
          grid-template-columns: minmax(0, 1fr) auto 44px;
        }
      }
      @media (max-width: 767px) {
        ${narrow} .metered tr.data {
          grid-template-columns: minmax(0, 1fr) auto 44px;
        }
      }
    `,
  ];
}
