import { serverLogoStyles } from '../utils/server-logos';
import { pageFrameStyles } from '../styles/page-frame';
import { motionSettled } from '../console-motion';
import { css, html, nothing, unsafeCSS, type LitElement } from 'lit';
import { customElement } from 'lit/decorators.js';
import { toolsLayout } from './tools-route';
import { fetchWithAuth, type AuthFetchOptions, type UserProfile } from '../api';
import { currentConsoleSession } from '../console-session';
import {
  knownState,
  signInError,
  discoveryDiagnostic,
  type ConnectionState,
} from '../utils/mcp-sign-in';
import type { MCPServer } from './mcp-server-card';
import { REST_API_PREFIX } from '../api-path';
import {
  primePage,
  ConsolePager,
  type ConsoleCount,
  type CursorPage,
} from '../console-paging';
import { type ConsoleReadCache } from '../console-read-cache';
import { type ConsoleSession } from '../console-session';
import { formatRelativeTime } from '../utils/date';
import type { ToolOutcomeFields } from './tool-outcomes';
import { consoleDialogStyles } from '../styles/console-dialog';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  ConsoleWindowedList,
  type ConsoleColumn,
  type ConsoleRow,
} from './console-windowed-list';

export { tabs } from './tools-route';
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
  inspection_profile?: 'cloudflare' | 'fetch' | 'unsupported' | null;
  is_enabled: boolean;
  shadowed: boolean;
  approval: boolean;
  /** What a call would do, decided on the server for this reader. */
  outcome?: ToolOutcomeFields['outcome'];
  outcome_reason?: string;
  control?: ToolOutcomeFields['control'];
  rule_id?: string | null;
  kind?: ToolOutcomeFields['kind'];
  description?: string;
}
import type { RunnerSummary } from './runner-server';
export interface ServerSummary extends RunnerSummary {
  catalog_id?: string | null;
  transport?: string;
  rest_source?: 'manual' | 'url' | 'upload' | null;
  id: string;
  name: string;
  shared: boolean;
  read_only?: boolean;
  status: string;
  connection_mode: string;
  sign_in_issue?: string | null;
  can_retry_own_sign_in?: boolean;
  personal_state?: string | null;
  personal_sign_in_error?: string | null;
  auth_type: string;
  tool_prefix: string | null;
  tools: number;
  no_rule: number | null;
  unknown: number;
  disabled: number;
  last_scan_at: string | null;
  /** A real call or scan got no answer, and nothing has answered since. */
  unreachable?: boolean;
  unreachable_since?: string | null;
}
export interface Totals extends ConsoleCount {
  pending?: number;
  no_rule?: number;
  unknown?: number;
  tools?: number;
  /** Rows shown for the matches, when identical items share a row. */
  rows?: number;
  /** Matching tools with a route and no rule, left out of the list. */
  defaults?: number;
  /** Routes made for one owner question each, left out of the list. */
  generated?: number;
  rules_available?: boolean;
  can_manage?: boolean;
}

/** Owner recovery requires the same live membership and its explicit grants. */
export function hasOwnerSignInAccess(
  session: ConsoleSession,
  viewer?: UserProfile
): boolean {
  const current = currentConsoleSession();
  const allowed = (permissions: UserProfile['permissions']): boolean =>
    Array.isArray(permissions) &&
    ['view_tools', 'view_mcp_servers', 'manage_own_mcp_servers'].every(
      (grant) => permissions.includes(grant)
    );
  return !!(
    session.enabled &&
    current?.enabled &&
    current.cache === session.cache &&
    allowed(session.permissions) &&
    allowed(current.permissions) &&
    (!viewer || allowed(viewer.permissions))
  );
}

export class DirectoryError extends Error {
  constructor(
    message: string,
    readonly status: number,
    /** Set when the server names the refusal, so nobody matches its words. */
    readonly code?: string,
    readonly detail?: Record<string, unknown>
  ) {
    super(message);
  }
}

/** Only passive, credential-free projections may enter the frame cache. */
export async function request<T>(
  path: string,
  options: AuthFetchOptions = {}
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    passive: !options.method,
    ...options,
    headers: options.body ? { 'Content-Type': 'application/json' } : undefined,
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    const coded = detail && typeof detail === 'object' ? detail : undefined;
    const message = coded ? coded.message : detail;
    throw new DirectoryError(
      typeof message === 'string' && response.status < 500
        ? message
        : 'Could not complete the request. Try again.',
      response.status,
      typeof coded?.code === 'string' ? coded.code : undefined,
      coded
    );
  }
  if (response.status === 204) return undefined as T;
  const data = await response.json();
  if (path.split('?')[0] === inventory && Array.isArray(data?.items)) {
    for (const row of data.items as ServerSummary[]) {
      if (!('connection_mode' in row)) continue;
      if (
        row.shared ||
        row.status === 'disabled' ||
        row.connection_mode !== 'per_member' ||
        !knownState(row.personal_state)
      )
        row.personal_state = null;
      row.personal_sign_in_error = signInError(
        row.personal_state,
        row.personal_sign_in_error
      );
      if (!discoveryDiagnostic(row.sign_in_issue)) row.sign_in_issue = null;
    }
  }
  return data;
}

/** Older full-server responses omit personal state. Resolve all such rows in
 * one interactive read. Null is an explicit refusal to project a member.
 */
export async function withMemberStates<
  T extends Pick<
    MCPServer,
    | 'id'
    | 'status'
    | 'is_shared'
    | 'member_connection_state'
    | 'member_sign_in_error'
  > & { connection_mode?: string },
>(servers: T[], signal: AbortSignal, viewer?: UserProfile): Promise<T[]> {
  const session = currentConsoleSession();
  servers = servers.map((row) => {
    const state =
      row.member_connection_state === undefined
        ? undefined
        : row.connection_mode === 'per_member' &&
            !row.is_shared &&
            row.status !== 'disabled' &&
            knownState(row.member_connection_state)
          ? row.member_connection_state
          : null;
    return {
      ...row,
      member_connection_state: state,
      member_sign_in_error: signInError(state, row.member_sign_in_error),
    };
  });
  const missing = servers.filter(
    (row) =>
      row.connection_mode === 'per_member' &&
      !row.is_shared &&
      row.status &&
      row.status !== 'disabled' &&
      row.member_connection_state === undefined
  );
  if ((!session?.enabled && !viewer) || signal.aborted || !missing.length)
    return servers;
  const targets = new Set(missing);
  try {
    const user =
      viewer ??
      (await request<UserProfile>('/auth/users/me', {
        signal,
        cache: 'no-store',
      }));
    const scope = session?.cache.scope;
    if (
      signal.aborted ||
      session?.cache.disposed ||
      !user?.id ||
      user.enroll_only ||
      (scope &&
        (user.id !== scope.effectivePerson ||
          (user.person_id || user.id) !== scope.person ||
          user.account_id !== scope.account))
    )
      return servers;
    const suffix =
      missing.length === 1
        ? '?server_id=' + encodeURIComponent(missing[0].id)
        : '';
    const own = await request<
      {
        server_id: string;
        state: ConnectionState;
        sign_in_error?: string | null;
      }[]
    >('/upstream-connections' + suffix, { signal, cache: 'no-store' });
    if (signal.aborted || session?.cache.disposed) return servers;
    const states = new Map(
      own
        .filter((row) => knownState(row.state))
        .map((row) => [row.server_id, row])
    );
    return servers.map((row) =>
      targets.has(row) && states.has(row.id)
        ? {
            ...row,
            member_connection_state: states.get(row.id)?.state,
            member_sign_in_error: signInError(
              states.get(row.id)?.state,
              states.get(row.id)?.sign_in_error
            ),
          }
        : row
    );
  } catch {
    return servers;
  }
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
    '/tools/summary',
    '/tool-sets/mine',
    'tool.set.mine',
    'console.plan',
    '/agents/connections',
    '/agents/connections.count',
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

/** Read a directory's first page before its page opens. */
export function primeDirectory(
  cache: ConsoleReadCache,
  path: string,
  filters: Filters
): Promise<void> {
  return primePage(
    cache,
    { resource: path, filters },
    {
      page: (cursor, limit, signal) =>
        request<CursorPage<unknown>>(
          pathFor(path, {
            ...filters,
            limit: String(limit),
            cursor: cursor ?? '',
          }),
          { signal }
        ),
    }
  );
}

/** The query changes as a unit so old counts cannot settle into a new filter. */
export class Directory<R extends { id: string }> {
  readonly pager: ConsolePager<R>;
  get confirmedCount(): Totals | undefined {
    return this.pager.countConfirmed ? this.totals : undefined;
  }
  get totals(): Totals | undefined {
    return this.pager.count;
  }
  /** The list counts rows, also where several matches share one. */
  private get shownCount(): Totals | undefined {
    const count = this.totals;
    return count?.rows === undefined
      ? count
      : { ...count, matched: count.rows };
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
              .count=${this.shownCount}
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
      void this.updateComplete.then(async () => {
        const details = action
          .closest('tr')
          ?.querySelector<HTMLElement>('.details');
        if (details) await motionSettled(details);
        const section = details?.querySelector(':scope > section');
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
    serverLogoStyles,
    choiceStyles,
    css`
      .name a:has(.server-logo) {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        min-height: var(--hit);
        padding-block: 0;
      }
      .server-logo {
        width: 1.5rem;
        height: 1.5rem;
      }
      /* Compound rows render in the list's shadow root. */
      .extension-report {
        padding-block: var(--sl-spacing-small);
        overflow-wrap: anywhere;
      }
      .extension-report small,
      .extension-report code {
        display: block;
        white-space: normal;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .extension-report summary,
      .extension-report a {
        cursor: pointer;
        color: var(--console-link-color);
        min-height: var(--hit);
        align-content: center;
      }
      .extension-report a {
        display: inline-flex;
        align-items: center;
      }
      :host([label='Rules']) :is(td, th):not(.action) {
        padding-inline: var(--sl-spacing-small);
      }
      :host([label='Rules']) .name a,
      :host([label='Rules']) .fact a.workflow {
        display: -webkit-box;
        -webkit-box-orient: vertical;
        -webkit-line-clamp: 2;
        align-content: center;
        white-space: normal;
        overflow-wrap: anywhere;
        line-height: 1.4;
        overflow: hidden;
      }
      :host([label='Rules']) .fact.wrap {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      @media (min-width: 1200px) {
        :host([label='Rules']) .name {
          padding-block: var(--sl-spacing-x-small);
        }
        :host([label='Rules']) .name a {
          -webkit-line-clamp: 3;
        }
        :host([label='Rules']) .fact .rule-tool {
          display: block;
          color: var(--sl-color-neutral-900);
        }
      }
      :host([label='Tools with this rule']) .name a {
        display: flex;
        align-items: center;
        line-height: 1.4;
        white-space: normal;
        overflow-wrap: anywhere;
      }
      :host([label='Tools with this rule']) :is(td, th):nth-child(2) {
        width: 6rem;
        padding-inline: var(--sl-spacing-small);
      }
      :host([label='Rules']) .details > div:nth-of-type(4),
      :host([label='Rules']) .details > strong,
      :host([label='Approval routes']) .details > strong {
        display: block;
        max-width: 100%;
      }
      :host([label='Rules']) .details > div:nth-of-type(4) a {
        max-width: 100%;
      }
      :host([label='Native tools']) sl-switch::part(base) {
        min-height: var(--hit);
        align-items: center;
      }
      @media (max-width: 767px) {
        :host(
            :is(
              [label='Rules'],
              [label='Approval routes'],
              [label='Native tools']
            )
          )
          .sort {
          display: none;
        }
        :host([label='Rules']) .fact:nth-child(2) {
          width: auto;
        }
        :host(:is([label='Rules'], [label='Approval routes'])) .name a {
          display: -webkit-box;
          -webkit-box-orient: vertical;
          -webkit-line-clamp: 2;
          overflow-wrap: anywhere;
          white-space: normal;
          line-height: calc(var(--hit) / 2);
          min-height: var(--hit);
          /* Padding would show the top of a third line below the clamp. */
          padding-block: 0;
          align-content: center;
        }
      }
      :host([label='Tools']) .name {
        padding-block: var(--sl-spacing-x-small);
      }
      :host([label='Tools']) .name a {
        line-height: 1.6;
        min-height: 0;
      }
      :host([label='Tools']) .name small {
        display: -webkit-box;
        -webkit-box-orient: vertical;
        -webkit-line-clamp: 1;
        overflow: hidden;
        overflow-wrap: anywhere;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        line-height: 1.45;
      }
      :host([label='Tools']) {
        --console-columns: minmax(0, 1.2fr) minmax(0, 2.6fr) 7rem 3.5rem;
      }
      :host([label='Tools']) .fact:nth-child(2) {
        overflow: visible;
      }
      :host([label='Tools']) .details > div {
        display: none;
      }
      @media (max-width: 1199px) {
        :host([label='Tools']) tr {
          grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) 6rem 3.5rem;
        }
      }
      @media (max-width: 899px) {
        :host([label='Tools']) tr.data {
          grid-template-columns: minmax(0, 1fr) var(--hit);
          grid-template-rows: auto;
        }
        :host([label='Tools']) .data .fact:nth-child(2) {
          grid-area: 2/1/3/3;
          width: auto;
          text-align: left;
          padding-block: 0;
        }
        :host([label='Tools']) .data .fact:nth-child(3) {
          grid-area: 3/1/4/3;
        }
        :host([label='Tools']) .data .action {
          grid-area: 1/2/2/3;
        }
        :host([label='Tools']) .fact:nth-child(2) .label {
          display: none;
        }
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
      :host([label='Servers']) .personal {
        display: inline-flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        white-space: normal;
        overflow-wrap: anywhere;
      }
      :host([label='Servers']) .compact-summary .personal {
        margin-inline-start: var(--sl-spacing-x-small);
      }
      :host([label='Servers']) .fact:nth-child(3):has(.personal) {
        white-space: normal;
      }
      :host([label='Servers']) .fact:nth-child(2) {
        width: auto;
      }
      @media (min-width: 1200px) {
        :host([label='Servers']) {
          --console-columns: minmax(0, 2fr) minmax(9rem, 1.25fr) minmax(0, 1fr)
            minmax(0, 1fr) minmax(10rem, 1.5fr) minmax(0, 1.25fr) 5rem;
        }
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
      /* Nine columns: less room between them, more for the name. */
      @media (min-width: 1200px) {
        :host([label='Agents']) :is(td, th):not(:first-child) {
          padding-inline: var(--sl-spacing-x-small);
        }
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
  toolsLayout,
  css`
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
    @media (max-width: 767px) {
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
  pageFrameStyles,
];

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
