import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import type { ReviewCost, ReviewCostDay } from '../repair-api';
import { formatUsd, formatUsdExact } from '../utils/money';

/** Local calendar days from `since` to `until` in `zone`, oldest first. */
export function calendarDays(
  since: string,
  until: string,
  zone: string
): string[] {
  const format = new Intl.DateTimeFormat('en-CA', {
    timeZone: zone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  });
  const days: string[] = [];
  const end = format.format(new Date(until));
  // Step by 6 hours so a day shortened by a clock change is never skipped.
  for (let t = Date.parse(since); ; t += 6 * 3600_000) {
    const day = format.format(new Date(Math.min(t, Date.parse(until))));
    if (days[days.length - 1] !== day) days.push(day);
    if (day === end || t > Date.parse(until)) break;
  }
  return days;
}

export type CostDayRow = { day: string; row?: ReviewCostDay };

/** Every day of the range, with the server's row where there were attempts. */
export function costDayRows(cost: ReviewCost): CostDayRow[] {
  if (!cost.daily || !cost.since || !cost.until || !cost.timezone) return [];
  const byDay = new Map(cost.daily.map((row) => [row.day, row]));
  return calendarDays(cost.since, cost.until, cost.timezone).map((day) => ({
    day,
    row: byDay.get(day),
  }));
}

function dayLabel(day: string): string {
  return new Date(day + 'T12:00:00Z').toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  });
}

/** What a day's cost honestly is: priced, a subtotal, or not measured. */
export function dayCostText(row?: ReviewCostDay): string {
  if (!row) return 'No attempts';
  const gaps = row.unpriced_cases + row.unmetered_cases;
  if (row.cost == null) return 'Not priced';
  return gaps ? `${formatUsd(row.cost)} subtotal` : formatUsd(row.cost);
}

/**
 * Flow > Cost, day by day: one bar of priced cost per local day and the same
 * figures as a table. Days with unpriced or unmetered cases are drawn hollow
 * and say "subtotal"; days without attempts say so instead of reading as $0.
 */
@customElement('cost-days')
export class CostDays extends LitElement {
  static styles = css`
    :host {
      display: block;
      margin-block-start: var(--sl-spacing-small);
    }
    .bars {
      display: flex;
      align-items: flex-end;
      gap: 2px;
      height: 64px;
      border-block-end: 1px solid var(--console-hairline);
    }
    .bar {
      flex: 1 1 0;
      min-width: 1px;
      border-radius: 4px 4px 0 0;
      background: var(--sl-color-primary-600);
    }
    .bar.partial {
      background: transparent;
      border: 2px solid var(--sl-color-primary-600);
      border-block-end: 0;
    }
    .bar.none {
      height: 0;
    }
    .axis {
      display: flex;
      justify-content: space-between;
    }
    .meta {
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
      margin: 0;
    }
    details summary {
      cursor: pointer;
      min-height: 24px;
    }
    @media (max-width: 767px), (pointer: coarse) {
      details summary {
        min-height: 44px;
        display: flex;
        align-items: center;
      }
    }
    table {
      border-collapse: collapse;
      font-size: var(--console-text-meta);
      font-variant-numeric: tabular-nums;
    }
    th,
    td {
      text-align: start;
      padding: 2px var(--sl-spacing-small) 2px 0;
    }
    td.n {
      text-align: end;
    }
  `;

  @property({ attribute: false }) cost?: ReviewCost;
  @state() private open = false;

  render() {
    const rows = this.cost ? costDayRows(this.cost) : [];
    if (!rows.length) return nothing;
    const max = Math.max(0, ...rows.map(({ row }) => row?.cost ?? 0));
    const zone = this.cost!.timezone!;
    return html`
      <div class="bars" aria-hidden="true" data-testid="cost-day-bars">
        ${rows.map(({ day, row }) => {
          const gaps = row ? row.unpriced_cases + row.unmetered_cases : 0;
          const height =
            row?.cost && max ? Math.max(4, (row.cost / max) * 64) : 0;
          const tip = `${dayLabel(day)}: ${dayCostText(row)}${row ? `, ${row.attempts} attempt${row.attempts === 1 ? '' : 's'}` : ''}`;
          return html`<span
            class="bar ${!row ? 'none' : gaps ? 'partial' : ''}"
            style="height:${row && !height ? 4 : height}px"
            title=${tip}
          ></span>`;
        })}
      </div>
      <div class="axis meta" aria-hidden="true">
        <span>${dayLabel(rows[0].day)}</span
        ><span>${dayLabel(rows[rows.length - 1].day)}</span>
      </div>
      <p class="meta">
        Priced cost per day, ${zone} days. The first and last days are partial.
        Hollow bars include unpriced or unmetered cases.
      </p>
      <details
        @toggle=${(e: Event) =>
          (this.open = (e.target as HTMLDetailsElement).open)}
      >
        <summary class="meta">Per day</summary>
        ${
          this.open
            ? html`<table data-testid="cost-day-table">
                <caption class="meta" style="text-align:start">
                  Attempts and priced cost per day (${zone})
                </caption>
                <thead>
                  <tr>
                    <th scope="col">Day</th>
                    <th scope="col">Attempts</th>
                    <th scope="col">Cost</th>
                  </tr>
                </thead>
                <tbody>
                  ${[...rows].reverse().map(
                    ({ day, row }) =>
                      html`<tr>
                        <th scope="row">${dayLabel(day)}</th>
                        <td class="n">${row?.attempts ?? 0}</td>
                        <td
                          title=${
                            row?.cost != null
                              ? formatUsdExact(row.cost)
                              : nothing
                          }
                        >
                          ${dayCostText(row)}${
                            row && row.unpriced_cases + row.unmetered_cases
                              ? ` · ${row.unpriced_cases + row.unmetered_cases} case${row.unpriced_cases + row.unmetered_cases === 1 ? '' : 's'} not fully priced`
                              : ''
                          }
                        </td>
                      </tr>`
                  )}
                </tbody>
              </table>`
            : nothing
        }
      </details>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'cost-days': CostDays;
  }
}
