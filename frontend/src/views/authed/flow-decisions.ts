import { css, html } from 'lit';
import { customElement } from 'lit/decorators.js';
import { fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { ConsoleWindowedList } from '../../components/console-windowed-list';
import '../../components/console-route-skeleton';
import { ConsolePager, type ConsoleCount } from '../../console-paging';
import type { ConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
import type { ConsoleReadCache } from '../../console-read-cache';
import { randomUuid } from '../../utils/random-uuid';
import { formatRelativeTime } from '../../utils/date';

/** Only a random reference enters history. Filters and anchors stay in this scope. */
export function decisionVisit(): string {
  const key = history.state?.flowDecisionVisit;
  if (typeof key === 'string') return key;
  const visit = randomUuid();
  history.replaceState({ ...history.state, flowDecisionVisit: visit }, '');
  return visit;
}

export async function readDecision<T>(
  path: string,
  signal: AbortSignal,
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    passive: true,
    signal,
    cache: 'no-store',
    ...(body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }),
  });
  if (!response.ok)
    throw Object.assign(new Error('Read failed'), { status: response.status });
  return response.json();
}

export function retries(
  pager: ConsolePager<{ id: string }>,
  noun: string
): unknown {
  if (!pager.pageFailed && !pager.countFailed) return null;
  return html`<p role="alert">
    ${pager.pageFailed ? noun + ' did not load.' : 'The count did not load.'}
    ${pager.staleSince ? 'Showing data from ' + formatRelativeTime(new Date(pager.staleSince).toISOString()) + '.' : ''}
    <button @click=${() => pager.retry()}>Retry</button>
  </p>`;
}

export const proposalPath = '/flow-change-proposals';
export const governorKey = { resource: 'flow-governor' };
export const readSettings = (signal: AbortSignal) =>
  readDecision<import('../../utils/flow-governor').GovernorPolicy>(
    '/flow-governor?summary=true',
    signal
  );
export interface Summary {
  id: string;
  flow_name: string;
  flow_id?: string;
  digest?: string;
  reason?: string;
  status?: string;
  created_at?: string;
  matched?: number;
  pending?: number;
}
export interface Totals extends ConsoleCount {
  pending: number;
  targets: number;
  matched_targets: number;
}
export const defaults = {
  q: '',
  flow_id: '',
  status: 'pending',
  since: '',
  order: 'pending',
  group: false,
};

export function proposalsPager(
  cache: ConsoleReadCache,
  filters: typeof defaults,
  changed: () => void
): ConsolePager<Summary> {
  const params = new URLSearchParams();
  for (const key of ['q', 'flow_id', 'status', 'since'] as const)
    if (filters[key]) params.set(key, filters[key]);
  const group = filters.group;
  return new ConsolePager(
    cache,
    { resource: 'flow-proposals', filters },
    {
      async page(cursor, limit, signal) {
        const query = new URLSearchParams(params);
        if (!group) query.set('order', filters.order);
        query.set('limit', String(limit));
        if (cursor) query.set('after', cursor);
        const page = await readDecision<{
          items: Summary[];
          next_after: string | null;
        }>(
          proposalPath + '/' + (group ? 'targets' : 'summaries') + '?' + query,
          signal
        );
        return {
          items: page.items.map((row) => ({
            ...row,
            id: row.digest || row.id,
          })),
          nextCursor: page.next_after,
        };
      },
      async count(signal) {
        const result = await readDecision<Totals>(
          proposalPath + '/count?' + params,
          signal
        );
        return group
          ? {
              ...result,
              matched: result.matched_targets,
              total: result.targets,
            }
          : result;
      },
    },
    changed
  );
}

export async function warmFlowDecisions({
  cache,
  permissions,
}: ConsoleSession): Promise<void> {
  if (hasPermission(permissions, 'view_flows'))
    await warmDecisions(cache, false);
}

export async function warmFlowSettings({
  cache,
  permissions,
}: ConsoleSession): Promise<void> {
  if (hasPermission(permissions, 'view_flows'))
    await warmDecisions(cache, true);
}

export async function warmDecisions(
  cache: ConsoleReadCache,
  settings: boolean
): Promise<void> {
  if (cache.disposed) return;
  if (settings) {
    await cache.read(governorKey, readSettings).refresh;
    return;
  }
  const pager = proposalsPager(cache, defaults, () => {});
  await pager.refresh();
  pager.disconnect();
}

export const decisionStyles = css`
  :host {
    display: block;
    min-width: 0;
    --target: 32px;
    font-size: var(--console-text-body);
    color: var(--console-body-color);
    overflow-wrap: anywhere;
  }
  *,
  *::before,
  *::after {
    box-sizing: border-box;
  }
  h2,
  h3,
  p {
    margin: 0;
  }
  h2,
  h3 {
    font-weight: 600;
    font-size: var(--console-text-card-title);
  }
  a,
  button,
  input,
  textarea,
  select,
  summary {
    font: inherit;
    min-height: var(--target);
    min-width: var(--target);
    color: inherit;
  }
  button[slot='actions'] {
    font-size: var(--console-text-meta);
    font-weight: 500;
  }
  input,
  textarea,
  select,
  button,
  summary {
    border: 1px solid var(--console-button-border);
    border-radius: var(--sl-border-radius-medium);
    padding: var(--sl-spacing-2x-small) var(--sl-spacing-small);
    background: transparent;
  }
  select option {
    background: var(--console-surface);
  }
  input,
  textarea,
  select {
    max-width: 100%;
    width: 100%;
    min-width: 0;
  }
  input[type='checkbox'] {
    width: 1rem;
    height: 1rem;
    min-height: 0;
    flex-shrink: 0;
    accent-color: var(--console-action);
  }
  textarea {
    resize: vertical;
  }
  a,
  button,
  summary {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    gap: var(--sl-spacing-x-small);
  }
  button:hover:not(:disabled),
  summary:hover,
  a.pending,
  button:active:not(:disabled) {
    background: var(--console-hover-tint);
  }
  button.primary,
  button.primary:hover:not(:disabled) {
    background: var(--console-action);
    color: var(--sl-color-neutral-0);
    font-weight: 600;
    border-color: transparent;
    padding-inline: var(--sl-spacing-medium);
  }
  button:disabled,
  input:disabled,
  select:disabled {
    opacity: 0.65;
    cursor: default;
  }
  a {
    color: var(--console-link-color);
    text-decoration: none;
  }
  a:hover {
    text-decoration: underline;
  }
  .meta,
  small,
  time {
    font-size: var(--console-text-meta);
    font-weight: 400;
    color: var(--console-meta-color);
    line-height: 1.45;
  }
  .actions,
  .line {
    display: flex;
    align-items: center;
    gap: var(--sl-spacing-small);
    flex-wrap: wrap;
  }
  .line {
    justify-content: space-between;
  }
  .stack {
    display: grid;
    min-width: 0;
    gap: var(--sl-spacing-medium);
  }
  .stack > * {
    min-width: 0;
  }
  .surface {
    background: var(--console-surface);
    border: var(--console-card-border);
    box-shadow: var(--console-card-shadow);
    border-radius: var(--sl-border-radius-large);
    padding: var(--sl-spacing-large);
  }
  label {
    font-weight: 600;
    display: grid;
    gap: var(--sl-spacing-x-small);
    min-width: 0;
  }
  label input,
  label select,
  label textarea {
    font-weight: 400;
  }
  label.check {
    display: flex;
    align-items: center;
    cursor: pointer;
    min-height: var(--target);
    font-weight: 400;
  }
  [role='alert'],
  .notice {
    line-height: 1.55;
    padding-block: var(--sl-spacing-small);
  }
  .placeholder {
    display: block;
    border-radius: var(--sl-border-radius-small);
    height: var(--target);
    background: var(--console-hairline);
  }
  .short {
    width: 55%;
  }
  @media (max-width: 767px), (pointer: coarse) {
    :host {
      --target: 44px;
    }
  }
  @media (max-width: 767px) {
    .surface {
      padding: var(--sl-spacing-medium);
    }
  }
`;

/** Compound rows keep the standard measured viewport, focus and Load more. */
@customElement('flow-decision-list')
export class FlowDecisionList extends ConsoleWindowedList<{ id: string }> {
  static styles = [
    ...ConsoleWindowedList.styles,
    decisionStyles,
    css`
      .entry {
        width: 100%;
        text-align: left;
        justify-content: start;
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        gap: var(--sl-spacing-small);
        border: none;
        min-height: 4rem;
      }
      .entry sl-icon {
        flex-shrink: 0;
        color: var(--console-meta-color);
      }
      .entry a {
        display: inline-flex;
      }
      .entry .name-block {
        display: grid;
        flex: 1;
        min-width: 0;
        gap: var(--sl-spacing-2x-small);
      }
      .single {
        overflow: hidden;
        white-space: nowrap;
        text-overflow: ellipsis;
      }
      .entry strong {
        font-weight: 600;
      }
      .entry[aria-expanded='true'] .single {
        white-space: normal;
      }
      .detail {
        padding: var(--sl-spacing-small) var(--sl-spacing-large)
          var(--sl-spacing-large);
        line-height: 1.5;
      }
      .diff {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: var(--sl-spacing-medium);
      }
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        font-size: var(--console-text-meta);
        margin: 0;
      }
      .detail section {
        padding-top: var(--sl-spacing-medium);
        border-top: 1px solid var(--console-hairline);
      }
      .detail .actions {
        justify-content: flex-end;
      }
      .detail label {
        gap: var(--sl-spacing-small);
      }
      .participant {
        display: grid;
        gap: var(--sl-spacing-2x-small);
        padding: var(--sl-spacing-x-small) 0;
      }
      .participant a {
        justify-content: start;
      }
      .participant .line {
        flex-wrap: nowrap;
      }
      .participant sl-icon {
        flex-shrink: 0;
      }
      .participant .line a {
        color: inherit;
        flex: 1;
        gap: var(--sl-spacing-small);
        min-width: 0;
      }
      @media (max-width: 1199px) {
        .diff {
          grid-template-columns: 1fr;
        }
      }
      @media (max-width: 767px) {
        .entry {
          padding-inline: var(--sl-spacing-small);
        }
        .detail {
          padding: var(--sl-spacing-medium);
        }
        .entry .single {
          white-space: normal;
          display: -webkit-box;
          -webkit-line-clamp: 2;
          -webkit-box-orient: vertical;
        }
        .entry[aria-expanded='true'] .single {
          display: block;
        }
      }
    `,
  ];
}
