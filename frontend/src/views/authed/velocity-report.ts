import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { recordRead } from './record-list';

interface Evidence {
  issue?: string;
  url?: string;
  label?: string;
  hours?: number;
}
interface Measure {
  median: number | null;
  p90: number | null;
  n: number;
  rows: Evidence[];
}
interface Week {
  from: string;
  to: string;
  opened: string[];
  closed: string[];
  open: string[];
  merged: Evidence[];
  unlinked: string[];
  times: Record<string, Measure>;
  ci?: {
    runs: number;
    jobs: number;
    decided: number;
    covered: number;
    success_rate: number | null;
    queue_n: number;
    wall_n: number;
    queue_p50_s: number | null;
    queue_p95_s: number | null;
    run_wall_p50_s: number | null;
    run_wall_p95_s: number | null;
    runner_minutes: number;
    flaky: string[];
    rows: Evidence[];
  };
}
interface Group {
  name: string;
  issues: Record<string, { key: string; url: string }>;
  weeks: Week[];
}
interface Report {
  groups: Group[];
  end: string;
  warnings: string[];
  people: boolean;
  owner: boolean;
  has_issues: boolean;
  has_forge: boolean;
  has_ci: boolean;
  ci_available: boolean;
}
interface Cell {
  value: string;
  coverage?: string;
  rows: Evidence[];
}
interface Metric {
  label: string;
  read: (week: Week) => Cell;
}

const PATH = '/delivery-reports/velocity';
const phases = {
  total: 'Created to merge',
  start: 'Created to start',
  development: 'Start to PR opened',
  review: 'PR opened to merge',
};

export function csvValue(value: unknown): string {
  const text = String(value ?? '');
  return (
    '"' + (/^\s*[=+@-]/.test(text) ? "'" : '') + text.replace(/"/g, '""') + '"'
  );
}

function link(url: string | undefined, label: string) {
  return url && /^https?:\/\//i.test(url)
    ? html`<a href=${url} target="_blank" rel="noopener noreferrer"
        >${label}</a
      >`
    : label;
}

function metrics(report: Report, showCi: boolean): Metric[] {
  const result: Metric[] = [];
  if (report.has_issues) {
    for (const [key, label] of [
      ['opened', 'Issues opened'],
      ['closed', 'Issues completed'],
      ['open', 'Open at week end'],
    ] as const) {
      result.push({
        label,
        read: (w) => ({
          value: String(w[key].length),
          rows: w[key].map((issue) => ({ issue })),
        }),
      });
    }
  }
  if (report.has_forge) {
    result.push(
      {
        label: 'Merged PRs',
        read: (w) => ({ value: String(w.merged.length), rows: w.merged }),
      },
      {
        label: 'Unlinked PRs',
        read: (w) => ({
          value: String(w.unlinked.length),
          rows: w.unlinked.map((url) => ({ url })),
        }),
      }
    );
    for (const [key, label] of Object.entries(phases)) {
      result.push({
        label,
        read: (w) => {
          const t = w.times[key];
          return {
            value:
              t.median == null
                ? 'Too little data'
                : `${t.median} h median · ${t.p90} h p90`,
            coverage: `${t.n} of ${w.merged.length} merged PRs`,
            rows: t.rows,
          };
        },
      });
    }
  }
  if (showCi && report.has_ci) {
    for (const label of [
      'CI success',
      'Queue time',
      'Run time',
      'Flaky jobs',
      'Runner minutes',
    ]) {
      result.push({
        label,
        read: (w) => {
          const c = w.ci;
          if (!c) return { value: 'No CI data', rows: [] };
          const rows = c.rows;
          if (label === 'CI success')
            return {
              value:
                c.success_rate === null
                  ? 'Too little data'
                  : (c.success_rate * 100).toFixed(1) + '%',
              coverage: `${c.decided} of ${c.runs} runs`,
              rows,
            };
          if (label === 'Flaky jobs')
            return {
              value: c.covered ? String(c.flaky.length) : 'No job data',
              coverage: `${c.covered} of ${c.runs} runs`,
              rows: [...c.flaky.map((label) => ({ label })), ...rows],
            };
          if (label === 'Runner minutes')
            return {
              value: c.jobs ? String(c.runner_minutes) : 'No job data',
              coverage: `${c.covered} of ${c.runs} runs`,
              rows,
            };
          const q = label === 'Queue time',
            p50 = q ? c.queue_p50_s : c.run_wall_p50_s,
            p95 = q ? c.queue_p95_s : c.run_wall_p95_s;
          return {
            value:
              p50 == null ? 'Too little data' : `${p50} s p50 · ${p95} s p95`,
            coverage: q
              ? `${c.queue_n} of ${c.jobs} jobs`
              : `${c.wall_n} of ${c.runs} runs`,
            rows,
          };
        },
      });
    }
  }
  return result;
}

@customElement('velocity-report')
export class VelocityReport extends LitElement {
  @state() private report?: Report;
  @state() private error = '';
  @state() private loadingCi = false;
  @state() private group = 'codebase';
  private request?: AbortController;
  private params = new URLSearchParams(location.search);
  private end = this.params.get('week_end') || '';
  private repo = this.params.get('repository');
  static styles = css`
    :host {
      display: block;
      min-width: 0;
      container-type: inline-size;
      font-size: var(--console-text-body, 14px);
      line-height: 1.5;
    }
    .tools {
      display: flex;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    button,
    select {
      font: inherit;
      color: inherit;
      background: var(--console-surface);
      border: 1px solid var(--sl-color-neutral-400);
      border-radius: 6px;
      padding: 7px 12px;
      cursor: pointer;
      min-height: 40px;
    }
    a,
    summary {
      color: var(--console-link-color, var(--sl-color-primary-600));
      cursor: pointer;
    }
    small,
    .note {
      display: block;
      color: var(--console-meta-color, var(--sl-color-neutral-600));
    }
    h2 {
      font-size: 1.15rem;
      margin: 24px 0 8px;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      table-layout: fixed;
      font-variant-numeric: tabular-nums;
    }
    td,
    th {
      text-align: left;
      vertical-align: top;
      padding: 12px;
      border-bottom: 1px solid
        var(--console-hairline, var(--sl-color-neutral-200));
      overflow-wrap: anywhere;
    }
    thead {
      background: var(--console-surface, var(--sl-color-neutral-100));
    }
    th:first-child {
      width: 25%;
    }
    summary {
      min-height: 24px;
    }
    ul {
      list-style: none;
      padding: 0;
      max-height: 17rem;
      overflow: auto;
    }
    li {
      margin-block: 8px;
    }
    @container (max-width:540px) {
      :host {
        font-size: 14px;
      }
      td,
      th {
        padding: 10px 4px;
      }
      th:first-child {
        width: 26%;
      }
      .tools {
        gap: 8px;
      }
      button,
      select {
        padding: 6px 9px;
      }
    }
  `;
  connectedCallback() {
    super.connectedCallback();
    void this.load();
  }
  disconnectedCallback() {
    this.request?.abort();
    this.report = undefined;
    super.disconnectedCallback();
  }
  private async load(setting?: boolean) {
    this.request?.abort();
    const request = (this.request = new AbortController());
    this.report = undefined;
    this.loadingCi = false;
    this.error = '';
    try {
      if (setting !== undefined) {
        const res = await fetchWithAuth(REST_API_PREFIX + PATH + '/people', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: setting }),
          signal: request.signal,
        });
        if (!res.ok) throw Error('Could not update person grouping.');
        this.group = 'codebase';
      }
      const query = new URLSearchParams({
        group: this.group,
        section: 'activity',
      });
      if (this.end) query.set('week_end', this.end);
      if (this.repo) query.set('repository', this.repo);
      const data = await recordRead<Report>(PATH + '?' + query, request.signal);
      if (request.signal.aborted) return;
      this.report = data;
      if (data.ci_available) {
        this.loadingCi = true;
        query.set('week_end', data.end);
        query.set('section', 'ci');
        try {
          const ci = await recordRead<Report>(
            PATH + '?' + query,
            request.signal
          );
          if (request.signal.aborted) return;
          const byGroup = new Map(
            ci.groups.map((group) => [group.name, group])
          );
          this.report = {
            ...data,
            has_ci: ci.has_ci,
            warnings: [...new Set([...data.warnings, ...ci.warnings])],
            groups: data.groups.map((group) => {
              const weeks = byGroup.get(group.name)?.weeks;
              return {
                ...group,
                weeks: group.weeks.map((week) => ({
                  ...week,
                  ci: weeks?.find((candidate) => candidate.from === week.from)
                    ?.ci,
                })),
              };
            }),
          };
        } catch {
          if (!request.signal.aborted)
            this.report = {
              ...data,
              warnings: [...data.warnings, 'CI is unavailable.'],
            };
        } finally {
          if (!request.signal.aborted) this.loadingCi = false;
        }
      }
    } catch (error) {
      if (!request.signal.aborted)
        this.error =
          error instanceof Error ? error.message : 'Could not read velocity.';
    }
  }
  private export(data: Report, lines: Metric[]) {
    const rows = [
      [
        'Group',
        'Week starting (UTC)',
        'Metric',
        'Value',
        'Coverage',
        'Evidence',
      ],
    ];
    for (const group of data.groups)
      for (const w of group.weeks)
        for (const line of lines) {
          const c = line.read(w);
          rows.push([
            group.name,
            w.from.slice(0, 10),
            line.label,
            c.value,
            c.coverage || '',
            c.rows
              .map((r) =>
                [r.issue && group.issues[r.issue]?.url, r.url, r.label]
                  .filter(Boolean)
                  .join(' ')
              )
              .join(' | '),
          ]);
        }
    for (const note of data.warnings)
      rows.push(['', '', 'Coverage note', note, '', '']);
    const url = URL.createObjectURL(
      new Blob([rows.map((row) => row.map(csvValue).join(',')).join('\r\n')], {
        type: 'text/csv;charset=utf-8',
      })
    );
    const a = document.createElement('a');
    a.href = url;
    a.download = 'velocity-' + data.end + '.csv';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  private cell(group: Group, cell: Cell) {
    const value = html`${cell.value}<small>${cell.coverage}</small>`;
    if (!cell.rows.length) return value;
    return html`<details>
      <summary>${value}</summary>
      <ul>
        ${cell.rows.map((row) => {
          const issue = row.issue ? group.issues[row.issue] : undefined;
          return html`<li>
            ${issue ? link(issue.url, issue.key) : nothing}
            ${row.url ? link(row.url, row.label || row.url.split('/').slice(-2).join(' ')) : row.label}
            ${row.hours != null ? row.hours.toFixed(2) + ' h' : nothing}
          </li>`;
        })}
      </ul>
    </details>`;
  }
  render() {
    const data = this.report;
    if (this.error)
      return html`<p role="alert">${this.error}</p>
        <button
          @click=${() => {
            this.group = 'codebase';
            this.end = '';
            this.repo = null;
            void this.load();
          }}
        >
          Retry latest week
        </button>`;
    if (!data)
      return html`<p role="status">Reading issues and pull requests…</p>`;
    const showCi = this.group === 'codebase' || this.group === 'repository';
    const lines = metrics(data, showCi);
    return html`<div class="tools">
        <label
          >Group by
          <select
            .value=${this.group}
            @change=${(e: Event) => {
              this.group = (e.target as HTMLSelectElement).value;
              void this.load();
            }}
          >
            <option value="codebase">Whole codebase</option>
            <option value="team">Team</option>
            <option value="repository">Repository</option>
            ${data.people ? html`<option value="person">Person</option>` : nothing}
          </select></label
        >
        <button
          @click=${() => this.export(data, lines)}
          ?disabled=${!data.groups.length}
        >
          Export CSV
        </button>
        ${data.owner ? html`<label><input type="checkbox" .checked=${data.people} @change=${(e: Event) => void this.load((e.target as HTMLInputElement).checked)} /> Allow person grouping for this account</label>` : nothing}
      </div>
      ${data.people || data.owner ? html`<p class="note">Person means current Linear assignee. This is not a performance score.</p>` : nothing}
      ${this.repo ? html`<p>${this.repo} · <a href="/console/reports/delivery?tab=velocity">All repositories</a></p>` : nothing}
      ${this.loadingCi ? html`<p role="status">Loading CI for these weeks…</p>` : nothing}
      ${data.warnings.map((w) => html`<p role="status">${w}</p>`)}
      ${!showCi ? html`<p>CI belongs to repositories. Choose Repository or Whole codebase for CI.</p>` : nothing}
      ${this.group === 'repository' || this.repo ? html`<p>Repository volumes include only issues linked to merges in these two weeks.</p>` : nothing}
      ${data.groups.map(
        (g) =>
          html`<section>
            <h2>${g.name}</h2>
            <table aria-label=${g.name}>
              <thead>
                <tr>
                  <th>Measure</th>
                  ${g.weeks.map((w, index) => html`<th scope="col">${index ? 'Previous' : 'Current'}<small>From ${w.from.slice(0, 10)}</small></th>`)}
                </tr>
              </thead>
              <tbody>
                ${lines.map(
                  (m) =>
                    html`<tr>
                      <th scope="row">${m.label}</th>
                      ${g.weeks.map((w) => html`<td>${this.cell(g, m.read(w))}</td>`)}
                    </tr>`
                )}
              </tbody>
            </table>
          </section>`
      )}
      ${!data.groups.length ? html`<p>Too little data for this grouping.</p>` : nothing}
      <p class="note">
        Weeks start Monday at 00:00 UTC. Expand a value to see its sources.
        Percentiles need two samples. Canceled issues leave the backlog without
        counting as completed.
      </p>`;
  }
}
