import { css, html, nothing, unsafeCSS, type LitElement } from 'lit';
import { customElement } from 'lit/decorators.js';
import { pressConsoleLink } from '../console-transition';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import {
  ConsolePager,
  type ConsoleCount,
  type CursorPage,
} from '../console-paging';
import { type ConsoleReadCache } from '../console-read-cache';
import { type ConsoleSession } from '../console-session';
import { formatRelativeTime } from '../utils/date';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  ConsoleWindowedList,
  type ConsoleColumn,
  type ConsoleRow,
} from './console-windowed-list';

export const inventory = '/mcp-servers/inventory';
export const selections = '/tool-sets/directory';
export interface ToolRoute {
  id: string;
  source_id: string;
  source_name: string;
  shared: boolean;
  name: string;
  upstream_name: string;
  coverage: 'with_rules' | 'no_rules' | 'disabled' | 'unknown';
  read_hint: boolean | null;
  code_executor?: boolean;
  is_enabled: boolean;
  shadowed: boolean;
  approval: boolean;
}
export interface ServerSummary {
  id: string;
  name: string;
  shared: boolean;
  status: string;
  connection_mode: string;
  personal_state?: string | null;
  auth_type: string;
  tool_prefix: string | null;
  tools: number;
  no_rule: number | null;
  unknown: number;
  disabled: number;
  last_scan_at: string | null;
}
export interface Totals extends ConsoleCount {
  no_rule?: number;
  unknown?: number;
  tools?: number;
  rules_available?: boolean;
  can_manage?: boolean;
}

export class DirectoryError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
  }
}

/** Only passive, credential-free projections may enter the frame cache. */
export async function request<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    passive: !options.method,
    ...options,
    headers: options.body ? { 'Content-Type': 'application/json' } : undefined,
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    throw new DirectoryError(
      typeof detail === 'string' && response.status < 500
        ? detail
        : 'Could not complete the request. Try again.',
      response.status
    );
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

export function invalidateTools(cache: ConsoleReadCache): void {
  cache.invalidate(
    inventory,
    inventory + '.count',
    selections,
    selections + '.count',
    'tool.detail',
    'tool.defaults',
    'tool.set',
    'server.cases',
    'home'
  );
}

type Filters = Record<string, string>;
function pathFor(path: string, filters: Filters): string {
  return (
    path +
    '?' +
    new URLSearchParams(Object.entries(filters).filter(([, v]) => v)).toString()
  );
}

/** The query changes as a unit so old counts cannot settle into a new filter. */
export class Directory<R extends { id: string }> {
  readonly pager: ConsolePager<R>;
  get totals(): Totals | undefined {
    return this.pager.count;
  }
  constructor(
    host: LitElement,
    session: ConsoleSession,
    readonly path: string,
    readonly filters: Filters = {},
    onDenied?: () => void
  ) {
    const failed = (error: unknown): never => {
      if (error instanceof DirectoryError && [401, 403].includes(error.status))
        onDenied?.();
      throw error;
    };
    this.pager = new ConsolePager<R>(
      session.cache,
      { resource: path, filters },
      {
        page: (cursor, limit, signal) =>
          request<CursorPage<R>>(
            pathFor(path, {
              ...filters,
              limit: String(limit),
              cursor: cursor ?? '',
            }),
            { signal }
          ).catch(failed),
        count: (signal) =>
          request<Totals>(pathFor(path, { ...filters, count: 'true' }), {
            signal,
          }).catch(failed),
      },
      () => host.requestUpdate()
    );
    void this.pager.refresh();
  }
  render(
    label: string,
    columns: ConsoleColumn[],
    present: (item: R) => ConsoleRow,
    sort: (order: string) => void,
    empty: unknown,
    embedded = false
  ): unknown {
    const p = this.pager;
    const failed = p.pageFailed || p.countFailed;
    return html`${
      failed
        ? html`<p role="alert">
            Could not load ${p.pageFailed ? label.toLowerCase() : 'the count'}.
            ${p.staleSince ? 'Showing results saved ' + formatRelativeTime(new Date(p.staleSince).toISOString()) + '.' : nothing}
            <sl-button size="small" @click=${() => p.retry()}>Retry</sl-button>
          </p>`
        : nothing
    }
    ${
      p.ready && !p.rows.length
        ? html`<div class="empty">${empty}</div>`
        : !p.ready && p.pageFailed
          ? nothing
          : html`<tool-directory-list
              label=${label}
              ?embedded=${embedded}
              .sort=${this.filters.sort || 'name'}
              .loading=${!p.ready}
              .columns=${columns}
              .rows=${p.rows}
              .count=${p.count}
              .present=${present}
              .more=${p.hasMore}
              .fetching=${p.loading}
              @load-more=${() => p.loadMore()}
              @sort-change=${(e: CustomEvent<string>) => sort(e.detail)}
            ></tool-directory-list>`
    }`;
  }
}

const choiceStyles = css`
  .choice {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sl-spacing-small);
    flex-wrap: wrap;
    padding: var(--sl-spacing-small);
  }
  .choice label {
    display: flex;
    gap: var(--sl-spacing-small);
    min-height: var(--hit, var(--target));
    align-items: center;
    flex: 1 1 12rem;
    overflow-wrap: anywhere;
    min-width: 0;
  }
  .choice select {
    max-width: 100%;
    min-height: var(--hit, var(--target));
    background: var(--console-surface);
    color: inherit;
    border: 1px solid var(--console-hairline);
    border-radius: var(--sl-border-radius-medium);
    font: inherit;
  }
  .choice small {
    font-size: var(--console-text-meta);
    line-height: 1.55;
    display: block;
    color: var(--console-meta-color);
  }
  .choice input {
    margin: 0;
    accent-color: var(--console-action);
  }
  .choice span {
    overflow-wrap: anywhere;
    min-width: 0;
  }
  .choice sl-button {
    --sl-input-height-small: var(--hit, var(--target));
  }
`;

/** Keep the shared window, touch targets, anchor, keyboard and sorting behavior. */
@customElement('tool-directory-list')
export class ToolDirectoryList extends ConsoleWindowedList {
  protected renderCells(
    row: ConsoleRow,
    index: number,
    open: boolean,
    detailId: string
  ): unknown {
    if (this.label === 'Tools') {
      const inspect = (): void => {
        this.renderRoot
          .querySelector<HTMLButtonElement>(
            'tr[data-id="' + CSS.escape(row.id) + '"] .action button'
          )
          ?.click();
      };
      row = {
        ...row,
        activate: inspect,
        facts: [
          html`<button class="coverage" @click=${inspect}>
            ${row.facts[0]}
          </button>`,
          ...row.facts.slice(1),
        ],
      };
    }
    return super.renderCells(row, index, open, detailId);
  }
  protected firstUpdated(): void {
    this.renderRoot.addEventListener('pointerdown', (event: Event) => {
      const link = (event.target as Element).closest('.name a');
      if (!link) return;
      link.classList.add('pressed');
      window.setTimeout(() => link.classList.remove('pressed'), 350);
    });
    this.renderRoot.addEventListener('click', (event: Event) => {
      const action = (event.target as Element).closest('button[aria-expanded]');
      if (!action || this.label === 'Tools') return;
      void this.updateComplete.then(() => {
        const section = action
          .closest('tr')
          ?.querySelector('.details > section');
        if (
          section &&
          section.getBoundingClientRect().top > window.innerHeight - 180
        )
          section.firstElementChild?.scrollIntoView({ block: 'center' });
      });
    });
  }
  static styles = [
    ...ConsoleWindowedList.styles,
    choiceStyles,
    css`
      .coverage {
        background: transparent;
        border: none;
        padding: 0;
        min-height: var(--hit);
      }
      .details:has(inspect-tool) {
        display: contents;
      }
      .details:has(inspect-tool) > :not(inspect-tool) {
        display: none;
      }
      inspect-tool {
        display: contents;
      }
      .name a.pressed,
      .name a[aria-busy='true'] {
        background: var(--sl-color-neutral-200);
        color: var(--console-link-color);
      }
      .name a {
        color: inherit;
      }
      .name a:active {
        background: var(--sl-color-neutral-200);
      }
      .name a:hover {
        color: var(--console-link-color);
      }
      .details {
        padding: var(--sl-spacing-medium);
        border-top: 1px solid var(--console-hairline);
      }
      .details > div {
        display: inline-flex;
        margin: 0 var(--sl-spacing-large) var(--sl-spacing-small) 0;
        color: var(--console-meta-color);
      }
      .details > strong,
      .details > div:nth-of-type(-n + 2) {
        display: none;
      }
      @media (min-width: 1200px) {
        .details > div {
          display: none;
        }
      }
      .details a,
      .fact a {
        color: var(--console-link-color);
      }
      .fact a {
        display: inline-flex;
        align-items: center;
        min-height: var(--hit);
        min-width: var(--hit);
      }
      a.assign {
        margin-inline-start: var(--sl-spacing-small);
      }
      .details > section {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        align-items: center;
      }
      .details > section a {
        margin-inline-end: var(--sl-spacing-medium);
      }
      .details > section .danger {
        margin-inline-start: var(--sl-spacing-large);
      }
      .details > section > * {
        max-width: 100%;
      }
      .details > section > .full {
        width: 100%;
      }
      td,
      th {
        padding-inline: var(--sl-spacing-medium);
      }
      th button {
        padding: 0;
      }
      .action {
        padding-inline: var(--sl-spacing-x-small);
      }
      .open:hover {
        background: transparent;
      }
      .details > section .full a {
        margin-inline-end: var(--sl-spacing-medium);
      }
      :host([label='Agents']) .details > strong {
        display: block;
        overflow-wrap: anywhere;
      }
      :host([label='Agents']) resource-actions {
        --sl-input-height-small: var(--hit);
      }
      :host([label='Agents']) resource-actions::part(container) {
        flex-wrap: wrap;
      }
      @media (max-width: 767px) {
        :host([label='Agents']) .name a,
        :host([label='Connections']) .name a {
          display: -webkit-box;
          -webkit-line-clamp: 2;
          -webkit-box-orient: vertical;
          overflow-wrap: anywhere;
          white-space: normal;
          line-height: 1.4;
          min-height: var(--hit);
          align-content: center;
        }
        td,
        th {
          padding-inline: var(--sl-spacing-small);
        }
      }
    `,
  ];
}

export const toolsStyles = [
  unsafeCSS(consoleStyles),
  consoleDialogStyles,
  choiceStyles,
  css`
    :host {
      display: block;
      min-width: 0;
      font-size: var(--console-text-body);
      color: var(--sl-color-neutral-900);
      --target: 32px;
    }
    .page {
      max-width: 100%;
      min-width: 0;
      display: grid;
      grid-template-columns: minmax(0, 1fr);
      gap: var(--sl-spacing-medium);
    }
    header,
    .bar,
    .links,
    .actions,
    footer {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: var(--sl-spacing-small);
    }
    header {
      justify-content: space-between;
    }
    header > div:first-child {
      min-width: 0;
      flex: 1 1 18rem;
    }
    h1 {
      margin: 0;
      font-size: var(--console-text-h1);
      line-height: 1.3;
      font-weight: 600;
      overflow-wrap: anywhere;
    }
    h1:focus {
      outline: none;
    }
    h2 {
      font-size: var(--console-text-card-title);
      margin: var(--sl-spacing-medium) 0 var(--sl-spacing-small);
    }
    .state,
    small,
    .count,
    .note {
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
      line-height: 1.55;
    }
    .state {
      margin-top: var(--sl-spacing-x-small);
      font-size: var(--console-text-body);
    }
    .state sl-skeleton {
      height: 1.55em;
      max-width: 22rem;
    }
    .count sl-skeleton {
      width: 10rem;
      height: 1.55em;
    }
    .count[data-kind='tools'] sl-skeleton {
      width: 7rem;
    }
    .reserve.primary {
      height: var(--target);
    }
    .reserve {
      display: grid;
      align-items: center;
      width: 6rem;
      min-height: var(--target);
    }
    .bar .reserve {
      width: 5.25rem;
    }
    .count {
      margin-inline-start: auto;
      font-variant-numeric: tabular-nums;
    }
    nav {
      display: flex;
      gap: var(--sl-spacing-large);
      border-bottom: 1px solid var(--console-hairline);
      flex-wrap: wrap;
    }
    nav a,
    .links a,
    .bar a {
      display: inline-flex;
      align-items: center;
      min-height: var(--target);
      min-width: var(--target);
      text-decoration: none;
    }
    nav a {
      color: var(--console-meta-color);
      border-bottom: 2px solid transparent;
      padding-block: var(--sl-spacing-x-small);
      font-weight: 500;
    }
    nav a.pending {
      background: var(--sl-color-neutral-200);
    }
    nav a[aria-current='page'] {
      color: inherit;
      border-color: var(--console-action);
    }
    a {
      color: var(--console-link-color);
    }
    .links {
      gap: var(--sl-spacing-large);
      row-gap: 0;
    }
    .bar sl-input {
      width: clamp(12rem, 22vw, 20rem);
    }
    .bar sl-select {
      width: 8.5rem;
      max-width: 100%;
    }
    .bar sl-input,
    .bar sl-select,
    sl-button {
      --sl-input-height-small: var(--target);
      --sl-input-font-size-small: var(--console-text-body);
    }
    .empty {
      display: flex;
      min-height: 72px;
      justify-content: center;
      align-items: center;
      gap: var(--sl-spacing-small);
      flex-wrap: wrap;
    }
    .surface {
      background: var(--console-surface);
      border-radius: var(--sl-border-radius-large);
      padding: var(--sl-spacing-medium);
      overflow-wrap: anywhere;
    }
    .line {
      display: flex;
      gap: var(--sl-spacing-small);
      align-items: center;
      justify-content: space-between;
      padding-block: var(--sl-spacing-small);
      border-top: 1px solid var(--console-hairline);
      overflow-wrap: anywhere;
      flex-wrap: wrap;
    }
    .line > :first-child {
      flex: 1 1 12rem;
      min-width: 0;
    }
    .line small {
      display: block;
    }
    summary,
    label {
      cursor: pointer;
      min-height: var(--target);
      align-content: center;
      overflow-wrap: anywhere;
    }
    .fields {
      display: grid;
      gap: var(--sl-spacing-medium);
      min-width: 0;
    }
    .fields > * {
      min-width: 0;
    }
    sl-dialog {
      --width: 38rem;
      --header-spacing: var(--sl-spacing-large);
      --body-spacing: var(--sl-spacing-large);
      --footer-spacing: var(--sl-spacing-large);
    }
    sl-dialog::part(title) {
      font-size: var(--console-stat-value);
      font-weight: 600;
    }
    sl-dialog::part(header) {
      border-bottom: 1px solid var(--console-hairline);
    }
    sl-dialog::part(footer) {
      border-top: 1px solid var(--console-hairline);
    }
    sl-dialog::part(body) {
      overflow-wrap: anywhere;
    }
    footer {
      justify-content: space-between;
    }
    sl-menu-item.danger {
      margin-top: var(--sl-spacing-large);
      color: var(--sl-color-danger-700);
    }
    [role='alert'] {
      overflow-wrap: anywhere;
    }
    @media (max-width: 767px), (pointer: coarse) {
      :host {
        --target: 44px;
      }
      sl-menu-item::part(base) {
        min-height: 44px;
        align-items: center;
      }
    }
    @media (max-width: 767px) {
      nav {
        gap: var(--sl-spacing-medium);
      }
      .bar sl-input {
        width: 100%;
      }
      .bar sl-select {
        flex: 1 1 8rem;
        min-width: 0;
      }
      .bar .count {
        margin-left: 0;
      }
      .actions {
        width: 100%;
        justify-content: flex-end;
      }
      sl-dialog {
        --header-spacing: var(--sl-spacing-medium);
        --body-spacing: var(--sl-spacing-medium);
        --footer-spacing: var(--sl-spacing-medium);
      }
      sl-dialog::part(panel) {
        width: 100%;
        max-width: 100%;
        height: 100dvh;
        max-height: 100dvh;
        border-radius: 0;
      }
      sl-dialog::part(footer) {
        padding-bottom: calc(
          var(--sl-spacing-medium) + env(safe-area-inset-bottom)
        );
      }
    }
  `,
];

export function tabs(active: string, warm?: () => void): unknown {
  return html`<nav aria-label="Tools">
    ${[
      ['Servers', ''],
      ['Tool sets', '/tool-sets'],
      ['Native tools', '/native'],
    ].map(
      ([label, path]) =>
        html`<a
          href=${'/console/tools' + path}
          @pointerdown=${pressConsoleLink}
          aria-current=${active === label ? 'page' : 'false'}
          @focus=${label === 'Tool sets' ? (warm ?? nothing) : nothing}
          @pointerenter=${label === 'Tool sets' ? (warm ?? nothing) : nothing}
          >${label}</a
        >`
    )}
  </nav>`;
}

export function filter(
  label: string,
  value: string,
  choices: string[][],
  change: (value: string) => void
): unknown {
  return html`<sl-select
    size="small"
    aria-label=${label}
    .value=${value}
    @sl-change=${(e: Event) => change((e.target as HTMLSelectElement).value)}
  >
    <sl-option value="">${label}</sl-option>
    ${choices.map(([key, text]) => html`<sl-option value=${key}>${text}</sl-option>`)}
  </sl-select>`;
}

export async function focusTitle(host: LitElement): Promise<void> {
  await host.updateComplete;
  const dialog = host.renderRoot.querySelector('sl-dialog');
  if (!dialog) return;
  await dialog.updateComplete;
  const title = dialog.shadowRoot?.querySelector<HTMLElement>('[part=title]');
  if (!title) return;
  title.tabIndex = -1;
  if (dialog.isConnected && dialog.open) title.focus({ preventScroll: true });
}
