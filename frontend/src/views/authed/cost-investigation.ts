import { consoleHref } from '../../console-route-aliases';
import { historyStateForNavigation } from '../../utils/in-app-history';
import { html, css } from 'lit';
import type { DigestPeriod } from '../../utils/digest-period';
import { validFilterDate } from '../../utils/list-filter-url';
import { ceilToMinute } from '../../utils/time-range';

export type RequestScope = {
  model?: string;
  provider?: string;
  agent?: string;
  flow?: string;
};

const SCOPE_KEYS = ['model', 'provider', 'agent', 'flow'] as const;

export function requestScope(search = location.search): RequestScope {
  const params = new URLSearchParams(search);
  // Older links name the flow `flow_id`.
  if (!params.get('flow') && params.get('flow_id'))
    params.set('flow', params.get('flow_id')!);
  return Object.fromEntries(
    SCOPE_KEYS.filter((key) => params.get(key)).map((key) => [
      key,
      params.get(key),
    ])
  );
}

/** Freeze rolling windows across a drilldown, including a return via Back. */
export function investigationClock(): Date {
  const value = new URLSearchParams(location.search).get('as_of');
  const now = ceilToMinute();
  if (!value || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:00\.000Z$/.test(value)) return now;
  const date = new Date(value);
  return date <= now &&
    date.getUTCFullYear() >= 1970 &&
    date.toISOString() === value
    ? date
    : now;
}

/** Carry only supported filters. Never put captured text or a search in a link. */
export function investigationHref(
  view: 'spend' | 'gateway',
  range: string,
  clock: Date,
  period: DigestPeriod | null,
  scope: RequestScope,
  tab?: string
): string {
  const params = new URLSearchParams();
  if (period) {
    params.set('start_date', period.startDate);
    params.set('end_date', period.endDate);
    if (range === 'custom') params.set('range', range);
    const account = new URLSearchParams(location.search).get('account_id');
    if (account) params.set('account_id', account);
  } else {
    params.set('range', range);
    params.set('as_of', clock.toISOString());
  }
  if (tab) params.set('tab', tab);
  for (const key of SCOPE_KEYS) {
    const value = scope[key];
    if (value) params.set(key, value);
  }
  return consoleHref('/console/cost/' + view + '?' + params);
}

/** A plan can shorten an otherwise valid interval at the reporting boundary. */
export function retainedWindow(
  period: DigestPeriod,
  response?: { period_start: string; period_end: string } | null
): DigestPeriod {
  if (
    response &&
    Date.parse(response.period_start) > Date.parse(period.startDate) &&
    Date.parse(response.period_start) < Date.parse(period.endDate)
  ) {
    return {
      ...period,
      startDate: response.period_start.replace(/\+00:00$/, 'Z'),
    };
  }
  return period;
}

/** Inclusive calendar inputs become a half-open UTC interval. */
export function customDates(apply: (period: DigestPeriod) => void) {
  function submit(event: SubmitEvent): void {
    event.preventDefault();
    const form = event.currentTarget as HTMLFormElement;
    const start = validFilterDate(form.start.value);
    const end = validFilterDate(form.finish.value);
    const until = new Date(end + 'T00:00:00Z');
    until.setUTCDate(until.getUTCDate() + 1);
    const startDate = start + 'T00:00:00Z';
    if (
      !start ||
      !end ||
      start > end ||
      until.getUTCFullYear() > 9999 ||
      +until - Date.parse(startDate) > 366 * 86400000
    ) {
      form.finish.setCustomValidity('Choose 1 to 366 days in order.');
      form.reportValidity();
      return;
    }
    form.closest('details')?.removeAttribute('open');
    apply({ startDate, endDate: until.toISOString() });
  }
  return html`<details class="dates">
    <summary>Custom dates</summary>
    <form
      @submit=${submit}
      @input=${(event: Event) => (event.currentTarget as HTMLFormElement).finish.setCustomValidity('')}
    >
      <label>From (UTC) <input name="start" type="date" required /></label>
      <label>Through (UTC) <input name="finish" type="date" required /></label>
      <sl-button size="small" type="submit">Use dates</sl-button>
    </form>
  </details>`;
}

export const investigationStyles = css`
  .dates,
  .investigation {
    font-size: var(--sl-font-size-small);
    overflow-wrap: anywhere;
  }
  .dates summary,
  .investigation a,
  a.investigation {
    cursor: pointer;
    color: var(--sl-color-primary-600);
  }
  .dates form,
  .investigation {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--sl-spacing-small);
  }
  .dates[open] {
    flex-basis: 100%;
  }
  .dates form {
    margin-top: var(--sl-spacing-small);
  }
  .dates input {
    color: inherit;
    background: var(--sl-input-background-color);
    border: 1px solid var(--sl-input-border-color);
    padding: var(--sl-spacing-x-small);
    border-radius: var(--sl-border-radius-medium);
  }
`;

/** The console scrolls its main element. Restore as async sections gain height. */
export class InvestigationPosition {
  private observer?: ResizeObserver;
  constructor(private host: HTMLElement) {}
  private port(): Element | null {
    let node: Node | null = this.host;
    while (node) {
      if (node instanceof Element && node.matches('.main-content')) return node;
      node = node instanceof ShadowRoot ? node.host : node.parentNode;
    }
    return document.scrollingElement;
  }
  pushPeriod(period: DigestPeriod): void {
    const url = new URL(location.href);
    url.searchParams.delete('as_of');
    url.searchParams.set('range', 'custom');
    url.searchParams.set('start_date', period.startDate);
    url.searchParams.set('end_date', period.endDate);
    history.pushState(historyStateForNavigation('push'), '', url);
  }
  save(range: string, clock: Date, period: DigestPeriod | null): void {
    const url = new URL(location.href);
    if (!period) {
      url.searchParams.set('range', range);
      url.searchParams.set('as_of', clock.toISOString());
    }
    history.replaceState(
      {
        ...history.state,
        costPosition: { url: url.href, top: this.port()?.scrollTop },
      },
      '',
      url
    );
  }
  restore(): void {
    this.stop();
    const position = history.state?.costPosition;
    const port = this.port();
    if (!port || position?.url !== location.href) return;
    if (!position.top) {
      port.scrollTop = 0;
      return;
    }
    this.observer = new ResizeObserver(() => {
      port.scrollTop = position.top;
      if (Math.abs(port.scrollTop - position.top) < 1) this.stop();
    });
    this.observer.observe(this.host);
    window.addEventListener('wheel', this.stop);
    window.addEventListener('touchstart', this.stop);
    window.addEventListener('keydown', this.stop);
  }
  stop = (): void => {
    this.observer?.disconnect();
    window.removeEventListener('wheel', this.stop);
    window.removeEventListener('touchstart', this.stop);
    window.removeEventListener('keydown', this.stop);
  };
}
