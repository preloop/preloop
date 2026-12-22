import { html, nothing } from 'lit';
import type { RunRow } from '../../run-groups-api';
import type { ListColumn } from '../../table';
import { formatLocalDateTime, formatRelativeTime } from '../../utils/date';
import { executionDurationText } from '../../utils/execution';
import {
  renderExecutionModel,
  renderPrecheckSkipLine,
} from '../../utils/execution-presentation';
import { renderSubjectLink } from '../../utils/execution-subject';
import { flowRuntimeLabel } from '../../utils/flow-runtime';
import {
  cacheSplitOf,
  formatCacheHitRate,
  formatTokenCount,
  inputTokensOf,
  outputTokensOf,
  totalTokensOf,
} from '../../components/token-figures';
import { formatSpend } from './grouped-list';

export function caseHref(run: RunRow): string {
  return '/console/runs/' + encodeURIComponent(run.id);
}

export function runSubject(run: RunRow): unknown {
  return html`<span class="subject" title=${run.subject ?? nothing}
      >${renderSubjectLink(run.subject, run.subject_url, 'Run ' + run.id.slice(-8))}</span
    >
    ${run.trigger_subject_ci ? html`<span class="meta">via ${renderSubjectLink(run.trigger_subject_ci, run.trigger_subject_ci_url)}</span>` : nothing}
    ${renderPrecheckSkipLine(run)}`;
}

export function runTime(run: RunRow): unknown {
  return run.start_time
    ? html`<time
        datetime=${run.start_time}
        title=${formatLocalDateTime(run.start_time)}
        >${formatRelativeTime(run.start_time)}</time
      >`
    : 'Not started';
}

/** Keep the per-person column identifiers and token split used by the flat list. */
export function runColumns(
  status: (row: RunRow) => unknown,
  remember: (event: MouseEvent, row: RunRow) => void,
  canViewCost: () => boolean
): ListColumn<RunRow>[] {
  const cached = (row: RunRow) => cacheSplitOf(row.token_usage ?? null);
  const columns: ListColumn<RunRow>[] = [
    {
      id: 'flow',
      header: 'Flow',
      hideable: false,
      width: 156,
      value: (r) => r.flow_name,
      cell: (r) =>
        html`<a
            href=${caseHref(r)}
            title=${r.flow_name}
            @click=${(event: MouseEvent) => remember(event, r)}
            data-anchor=${'flow:' + r.id}
            >${r.flow_name}</a
          >
          ${r.runner_name ? html`<span class="meta runner">${r.runner_name}</span>` : nothing}`,
    },
    {
      id: 'subject',
      header: 'Subject',
      hideable: false,
      resizable: false,
      minWidth: 116,
      value: (r) => r.subject,
      cell: runSubject,
    },
    {
      id: 'status',
      header: 'Status',
      width: 102,
      value: (r) => r.status,
      cell: status,
    },
    {
      id: 'started',
      header: 'Started',
      width: 78,
      value: (r) => r.start_time,
      cell: runTime,
    },
    {
      id: 'duration',
      header: 'Duration',
      width: 90,
      value: (r) => r.end_time,
      cell: (r) =>
        r.start_time
          ? executionDurationText({ ...r, start_time: r.start_time }) || '—'
          : '—',
    },
    {
      id: 'model',
      header: 'Model',
      pickerLabel: 'Agent / model',
      width: 120,
      value: (r) => r.model_alias,
      cell: (r) =>
        renderExecutionModel(r, {
          aliasOnly: true,
          harness: r.agent_type ? flowRuntimeLabel(r.agent_type) : undefined,
        }),
    },
    {
      id: 'tools',
      header: 'Tools',
      pickerLabel: 'Tool calls',
      width: 64,
      numeric: true,
      value: (r) => r.tool_calls_count,
      cell: (r) => r.tool_calls_count?.toLocaleString() ?? '—',
    },
    ...(['tokens', 'tokens-in', 'tokens-out'] as const).map(
      (id, index): ListColumn<RunRow> => {
        const value = (r: RunRow) =>
          r.token_usage
            ? [totalTokensOf, inputTokensOf, outputTokensOf][index](
                r.token_usage
              )
            : null;
        return {
          id,
          header: ['Tokens', 'In', 'Out'][index],
          group: 'Tokens',
          pickerLabel: ['Total', 'Input', 'Output'][index],
          numeric: true,
          visible: index === 0,
          width: 74,
          value,
          cell: (r) =>
            r.token_usage
              ? html`<span title=${value(r)?.toLocaleString() ?? ''}
                  >${formatTokenCount(value(r))}</span
                >`
              : '—',
        };
      }
    ),
    {
      id: 'tokens-cached',
      header: 'Cached',
      group: 'Tokens',
      visible: false,
      width: 92,
      numeric: true,
      value: (r) => cached(r)?.hit,
      cell: (r) => {
        const split = cached(r);
        return split
          ? html`${formatTokenCount(split.hit)}
              <span class="meta">${formatCacheHitRate(split.ratio)}</span>`
          : '—';
      },
    },
    {
      id: 'cost',
      header: '$ est.',
      pickerLabel: 'Estimated cost',
      width: 70,
      numeric: true,
      value: (r) => r.estimated_cost_usd,
      cell: (r) => formatSpend(r.estimated_cost_usd).replace(/^est\. /, ''),
    },
  ];
  return columns.map((column) => ({
    ...column,
    available:
      column.id === 'cost' || column.group === 'Tokens'
        ? canViewCost
        : undefined,
    headerTitle: 'Sort these runs',
  }));
}
