import { canReviewToolRule } from '../utils/rule-authority';
import { css, html, nothing } from 'lit';
import { consolePanel, toolsSetup } from '../console-route-aliases';
import { pressConsoleLink } from '../console-transition';
import { hasPermission, type UserPermissions } from '../permissions';
import type { ConsoleColumn } from './console-windowed-list';
import type { ConsoleRouteShape } from './console-route-skeleton';
import { connectionsRoute } from '../views/authed/agent-routes';

export { toolsSetup };

/** Only the old advanced editor keeps the host's original panels. */
export function useToolsDirectory(
  path: string,
  params: URLSearchParams
): boolean {
  if (toolsSetup(params, path)) return true;
  const panel = consolePanel(path, params);
  return (
    (!panel ||
      panel === 'mcp' ||
      panel === 'tool-sets' ||
      panel === 'workflows' ||
      panel === 'native' ||
      panel === 'clients') &&
    params.get('editor') !== 'advanced'
  );
}

/** The line under the Connection setup heading, shared with its skeleton. */
export const setupState =
  'Connect an app to the gateway with the tools you may call.';

/** Carry only a service identifier between fixed destinations. */
export function serviceQuery(id: string | null): string {
  return id && /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(id)
    ? '&setup_service=' + id
    : '';
}

export function setupHref(id: string | null): string {
  return '/console/tools?setup=mcp' + serviceQuery(id);
}

export function setupReturn(params: URLSearchParams): boolean {
  return params.get('setup_return') === 'mcp' && !params.has('setup');
}

export function continueSetup(params: URLSearchParams): unknown {
  if (!setupReturn(params)) return nothing;
  return html`<div class="links">
    <a href=${setupHref(params.get('setup_service'))}
      >← Continue connection setup</a
    >
  </div>`;
}

/** Repeated filter keys of old bookmarks and the list the API takes for each. */
export const anyOfKeys: Readonly<Record<string, string>> = {
  mcp_server: 'servers',
  mcp_rule: 'coverages',
  mcp_status: 'statuses',
  mcp_workflow: 'workflows',
  native_rule: 'states',
  native_agent: 'sources',
};

/**
 * Values of one repeated key match any of them; different keys all apply.
 * Only keys with two or more distinct values are returned.
 */
export function anyOf(
  params: URLSearchParams,
  keys: string[] = Object.keys(anyOfKeys)
): Record<string, string[]> {
  const found: Record<string, string[]> = {};
  for (const key of keys) {
    const values = [...new Set(params.getAll(key).filter(Boolean))];
    if (values.length > 1) found[key] = values;
  }
  return found;
}

/** Built-in Preloop tools have their own list; the editor keeps the full page. */
export function builtinTools(params: URLSearchParams): boolean {
  const servers = params.getAll('mcp_server').filter(Boolean);
  return (
    servers.length > 0 &&
    servers.every((value) => value === 'preloop') &&
    !params.get('server')
  );
}

export function inventoryFilters(
  params: URLSearchParams,
  hash: string
): Record<string, string> {
  const many = anyOf(params, [
    'mcp_server',
    'mcp_rule',
    'mcp_status',
    'mcp_workflow',
  ]);
  const one = (key: string): string => (many[key] ? '' : params.get(key) || '');
  const lists: Record<string, string> = {};
  for (const [key, values] of Object.entries(many)) {
    // Built-in tools are not server routes; the page links to their list.
    const sent = values.filter((v) => key !== 'mcp_server' || v !== 'preloop');
    lists[anyOfKeys[key]] = sent.join(',');
  }
  return {
    query:
      params.get('mcp_q') ||
      new URLSearchParams(hash.slice(1)).get('tool') ||
      '',
    status: one('mcp_status'),
    state: params.get('state') || '',
    mode: params.get('mode') || '',
    coverage: one('mcp_rule'),
    hint: params.get('hint') || '',
    workflow: one('mcp_workflow'),
    outcome: params.getAll('mcp_outcome').join(','),
    kind: params.get('mcp_kind') || '',
    ...lists,
  };
}

export const serverColumns: ConsoleColumn[] = [
  { label: 'Server', sort: 'name' },
  { label: 'State', sort: 'status' },
  { label: 'No rule', sort: 'no_rule', numeric: true },
  { label: 'Tools', sort: 'tools', numeric: true },
  { label: 'Sign-in', sort: 'mode', wrap: true },
  { label: 'Last scan', sort: 'scan' },
];
export const builtinColumns: ConsoleColumn[] = [
  { label: 'Tool', sort: 'name' },
  { label: 'State', sort: 'state' },
  { label: 'Rule state', sort: 'rules' },
  { label: 'Needs' },
];
export const toolColumns: ConsoleColumn[] = [
  { label: 'Tool', sort: 'name' },
  { label: 'When an agent calls it', wrap: true },
  { label: 'Server', sort: 'server' },
];
/** One server's tools: grouped by the server's own hints until sorted by name. */
export function serverToolColumns(calls: boolean): ConsoleColumn[] {
  return [
    ...toolColumns.slice(0, 2),
    calls ? { label: 'Recent call' } : { label: 'Server' },
  ];
}

export function tabs(
  active: string,
  warm?: () => void,
  setsHref = '/console/tools/tool-sets'
): unknown {
  return html`<nav aria-label="Tools">
    ${[
      ['Servers', '/console/tools'],
      ['Tool sets', setsHref],
      ['Native tools', '/console/tools/native'],
    ].map(
      ([label, path]) =>
        html`<a
          href=${path}
          @pointerdown=${pressConsoleLink}
          aria-current=${active === label ? 'page' : 'false'}
          @focus=${label === 'Tool sets' ? (warm ?? nothing) : nothing}
          @pointerenter=${label === 'Tool sets' ? (warm ?? nothing) : nothing}
          >${label}</a
        >`
    )}
  </nav>`;
}

export function serverTabs(
  query: URLSearchParams,
  server: string,
  panel: string,
  agents: boolean
): unknown {
  const params = new URLSearchParams(query);
  params.set('server', server);
  for (const key of ['connect', 'section', 'dialog']) params.delete(key);
  const href = '/console/tools?' + params;
  return html`<nav aria-label="Server">
      ${['Tools', 'Rules', 'Connections'].map((title) => html`<a href=${href + '&section=' + title.toLowerCase()} aria-current=${panel === title.toLowerCase() ? 'page' : 'false'}>${title}</a>`)}
    </nav>
    <div class="links">
      <a href="/console/tools/tool-sets">Tool sets</a>
      ${agents ? html`<a href="/console/agents">Agents</a>` : nothing}
      <a href="/console/rules">All rules</a
      ><a href="/console/agents/connections">Agent connections</a>
    </div>`;
}

/** Size the title with the same labels while the count checks access. */
export const pendingSetActions = html`
  <sl-button disabled aria-hidden="true" size="small">Give access</sl-button>
  <sl-button disabled aria-hidden="true" size="small" variant="primary"
    >Create tool set</sl-button
  >
`;

/** The directories and their import placeholder share wrapping and hit targets. */
export const toolsLayout = css`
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
  h1:focus:not(:focus-visible) {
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
  .set-actions sl-button[aria-hidden='true'] {
    visibility: hidden;
  }
  .reserve {
    display: grid;
    align-items: center;
    width: 6rem;
    min-height: var(--target);
  }
  .bar .reserve,
  .bar .uncovered {
    min-width: 5.25rem;
    width: auto;
  }
  /* Keep the same line breaks while the module and personal views load. */
  .bar .pin-slot {
    display: flex;
    flex: 0 0 7rem;
    min-height: var(--target);
  }
  @media (min-width: 768px) {
    .bar:has(.pin-slot) :is(sl-input, .search-slot) {
      flex: 1 1 12rem;
      max-width: clamp(12rem, 22vw, 20rem);
      min-width: 0;
    }
  }
  .count[data-kind='servers'] {
    min-width: 10rem;
  }
  .count[data-kind='tools'] {
    min-width: 7rem;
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
  nav[aria-label='Rules'] {
    flex-wrap: nowrap;
    overflow-x: auto;
    min-width: 0;
    scrollbar-width: thin;
    gap: 0 var(--sl-spacing-large);
  }
  nav[aria-label='Rules'] a {
    flex: none;
    box-sizing: border-box;
    white-space: nowrap;
    outline-offset: -2px;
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
  .bar sl-input,
  .bar .search-slot {
    width: clamp(12rem, 22vw, 20rem);
  }
  .bar sl-select,
  .bar .filter-slot {
    width: 8.5rem;
    max-width: 100%;
  }
  .bar sl-input,
  .bar sl-select,
  sl-button {
    --sl-input-height-small: var(--target);
    --sl-input-font-size-small: var(--console-text-body);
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
    nav[aria-label='Rules'] {
      gap: var(--sl-spacing-x-small);
      justify-content: space-between;
    }
    .bar sl-input,
    .bar .search-slot {
      width: 100%;
    }
    .bar sl-select,
    .bar .filter-slot {
      flex: 1 1 8rem;
      min-width: 0;
    }
    .bar .count {
      margin-left: 0;
    }
    .bar .pin-slot {
      /* Include the button's inline padding in the gap between controls. */
      flex-basis: 6.5rem;
      margin-inline: calc(-1 * var(--sl-spacing-x-small));
    }
    .page:has(nav[aria-label='Rules']) header .actions {
      justify-content: flex-start;
    }
    .actions {
      width: 100%;
      justify-content: flex-end;
    }
  }
`;

export const directoryColumns: Record<
  'workflows' | 'native' | 'sets' | 'rules',
  ConsoleColumn[]
> = {
  rules: [
    { label: 'Rule', sort: 'name' },
    { label: 'State' },
    { label: 'Applies to', sort: 'source', wrap: true },
    { label: 'Outcome', sort: 'action' },
    { label: 'Workflow' },
    { label: 'Order per tool', sort: 'order', numeric: true },
    { label: 'Last match' },
  ],
  workflows: [
    { label: 'Workflow', sort: 'name' },
    { label: 'State', sort: 'state' },
    { label: 'Who decides', sort: 'reviewers' },
    { label: 'Where', sort: 'channel' },
    { label: 'If unanswered', sort: 'timeout' },
    { label: 'Used by', sort: 'used', numeric: true },
  ],
  native: [
    { label: 'Tool', sort: 'name' },
    { label: 'Mode', sort: 'state' },
    { label: 'Agent kind' },
    { label: 'Rule' },
    { label: 'Workflow' },
  ],
  sets: [
    { label: 'Tool set', sort: 'name' },
    { label: 'State' },
    { label: 'Scope', sort: 'selected' },
    { label: 'Assigned to', sort: 'assigned', numeric: true },
    { label: 'Endpoint', sort: 'slug' },
  ],
};
export const panels = {
  defaults: [
    'Policy defaults',
    'Choose what happens when no rule matches an MCP tool call.',
    'Review changes',
  ],
  'tools-seen': [
    'Tools seen',
    'Review routes as they first appear.',
    'Review next',
  ],
  'sensitive-data': [
    'Sensitive data',
    'Check where sensitive data can appear.',
    'Add data rule',
  ],
  files: [
    'Policy file',
    'Compare the proposed file with the active rules.',
    'Apply file',
  ],
  'access-rules': [
    'Access rules',
    'Check how resource access is limited.',
    'Add access rule',
  ],
  governance: [
    'AI usage policy',
    'See what the next review will check.',
    'Save guidance',
  ],
} as const;
export type Panel = keyof typeof panels;

// These are page links. Keep Tab, Enter and modified clicks native.
function moveRulesFocus(event: KeyboardEvent): void {
  if (
    event.altKey ||
    event.ctrlKey ||
    event.metaKey ||
    event.shiftKey ||
    !(event.target instanceof HTMLAnchorElement)
  )
    return;
  const links = Array.from(
    (event.currentTarget as HTMLElement).querySelectorAll('a')
  );
  const index = links.indexOf(event.target);
  const last = links.length - 1;
  let next: number;
  switch (event.key) {
    case 'Home':
      next = 0;
      break;
    case 'End':
      next = last;
      break;
    case 'ArrowLeft':
      next = index === 0 ? last : index - 1;
      break;
    case 'ArrowRight':
      next = index === last ? 0 : index + 1;
      break;
    default:
      return;
  }
  event.preventDefault();
  links[next].focus();
}

export function rulesTabs(
  heading: string,
  permissions: UserPermissions,
  policies = true
): unknown {
  const workflowPage = '/console/rules/approval-workflows';
  const root = '/console/rules';
  return html`<nav aria-label="Rules" @keydown=${moveRulesFocus}>
    ${[
      ['Rules', '/console/rules'],
      ['Approval workflows', workflowPage],
      ['Sensitive data', root + '/sensitive-data'],
      ['Policy file', root + '/policy-file'],
    ].map(([label, href]) =>
      (
        href === workflowPage
          ? hasPermission(permissions, 'view_approvals')
          : policies && hasPermission(permissions, 'view_policies')
      )
        ? html`<a
            href=${href}
            @pointerdown=${pressConsoleLink}
            aria-current=${label === heading ? 'page' : 'false'}
            >${label}</a
          >`
        : nothing
    )}
  </nav>`;
}

export const ruleDirectoryLayout = css`
  :is(tool-directory-list, console-windowed-list)[label='Rules'] {
    --console-columns: minmax(0, 2.6fr) 4rem minmax(0, 2fr) minmax(5rem, 0.9fr)
      minmax(0, 1.8fr) 7.5rem 6rem 5rem;
  }

  .bar .search {
    width: clamp(12rem, 23vw, 22rem);
  }
  .bar .more {
    width: 11rem;
  }
  .bar .fine {
    width: 10rem;
  }
  :is(tool-directory-list, console-windowed-list)[label='Approval workflows'] {
    --console-columns: minmax(0, 2fr) minmax(0, 1.15fr) minmax(0, 1.7fr)
      minmax(0, 1.35fr) minmax(0, 1.65fr) 6rem 5rem;
  }
  .count {
    display: inline-flex;
    align-items: center;
    justify-content: flex-end;
    min-height: var(--target);
    width: 6rem;
  }
  .bar .phone {
    display: none;
  }
  .bar .choices {
    display: contents;
  }
  @media (max-width: 767px) {
    .page {
      gap: var(--sl-spacing-small);
    }
    .actions {
      justify-content: flex-start;
    }
    .bar {
      display: grid;
      gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
      grid-template-columns: minmax(0, 1fr) auto;
    }
    .bar .phone {
      display: block;
    }
    .bar .wide,
    .bar:not([data-expanded]) .choices,
    .bar .filter-slot {
      display: none;
    }
    .bar[data-expanded] .choices {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      grid-column: 1 / -1;
      gap: var(--sl-spacing-small);
    }
    .bar .choices > * {
      width: 100%;
    }
    .bar .count {
      grid-column: 1/-1;
      min-height: 1.55em;
      justify-content: flex-start;
      width: auto;
    }
    .bar .search,
    .bar .more,
    .bar .fine {
      width: 100%;
    }
    .bar .count {
      margin: 0;
    }
    nav {
      gap: 0 var(--sl-spacing-medium);
    }
  }
`;

const placeholderStyles = css`
  @media (max-width: 767px) {
    :is(.page:has(nav[aria-label='Rules']), .page:has(.default))
      console-windowed-list::part(narrow-sort) {
      display: none;
    }
  }
  console-windowed-list::part(sort) {
    padding: 0;
  }
  .bar .search-slot,
  .bar .filter-slot,
  .count,
  .reserve,
  .default,
  .state:empty {
    display: block;
    background: var(--console-hover-tint);
    border-radius: var(--sl-border-radius-medium);
  }
  .bar .search-slot,
  .bar .filter-slot,
  .default {
    height: var(--target);
  }
  [data-skeleton-facts] {
    display: grid;
    gap: var(--sl-spacing-medium);
  }
  [data-skeleton-facts] .reserve {
    width: min(100%, 32rem);
  }
  /* The three group cards of a server and the note under them. */
  .groups-slot {
    height: calc(var(--target) + 6.9rem);
  }
  @media (max-width: 767px) {
    .groups-slot {
      height: 19.9rem;
    }
  }
  .default {
    width: 13rem;
  }
  .count {
    width: 10rem;
    height: 1.55em;
  }
  .count[data-kind='tools'] {
    width: 7rem;
  }

  .state:empty {
    height: 1.55em;
  }
`;

/** Show the final Rules navigation while the host module is loading. */
export function rulesRoute(
  path: string,
  params: URLSearchParams,
  permissions: UserPermissions
): ConsoleRouteShape | undefined {
  if (
    !hasPermission(permissions, 'view_policies') ||
    params.get('editor') === 'advanced'
  )
    return;
  const panel = consolePanel(path, params) || 'rules';
  const key =
    panel === 'rules' && params.get('defaults') === '1' ? 'defaults' : panel;
  const list = key === 'rules';
  if (!list && !Object.prototype.hasOwnProperty.call(panels, key)) return;
  const [heading, state, action] = list
    ? [
        'Rules',
        'See which calls will be held and who will be asked.',
        'Write a rule',
      ]
    : panels[key as Panel];
  const active = ['files', 'sensitive-data'].includes(key) ? heading : 'Rules';
  const columns =
    list && hasPermission(permissions, 'view_tools')
      ? directoryColumns.rules
      : undefined;
  return {
    heading,
    columns,
    pending: {
      styles: [toolsLayout, placeholderStyles, ruleDirectoryLayout],
      content: html`<div class="page">
        ${active !== heading ? html`<div class="links"><a>Rules</a>${heading}</div>` : nothing}
        <header>
          <div>
            <h1 tabindex="-1">${heading}</h1>
            <div class="state">${state}</div>
          </div>
          <div class="actions" inert aria-hidden="true">
            <sl-button size="small" disabled caret>More</sl-button>
            ${key === 'tools-seen' || (list ? canReviewToolRule(permissions) : hasPermission(permissions, 'manage_policies')) ? html`<sl-button size="small" disabled variant="primary">${action}</sl-button>` : nothing}
          </div>
        </header>
        ${rulesTabs(active, permissions)}
        ${
          columns
            ? html` <div class="bar" inert aria-hidden="true">
                  <span class="search-slot search"></span>
                  <span class="filter-slot"></span
                  ><span class="filter-slot"></span>
                  <sl-button size="small" disabled>Filters</sl-button>
                  <span class="count" data-skeleton-count></span>
                </div>
                <console-windowed-list
                  inert
                  loading
                  label="Rules"
                  .columns=${columns}
                ></console-windowed-list>`
            : html`<div data-skeleton-facts>
                ${Array.from({ length: 5 }, () => html`<span class="reserve" data-skeleton-row></span>`)}
              </div>`
        }
      </div>`,
    },
  };
}

/** Resolve the same panel and columns as the host without importing any readers. */
export function toolsRoute(
  path: string,
  params: URLSearchParams,
  permissions: UserPermissions,
  hash = ''
): ConsoleRouteShape | undefined {
  if (!useToolsDirectory(path, params)) return;
  const setup = toolsSetup(params, path);
  const panel = consolePanel(path, params);
  if (panel === 'clients') return connectionsRoute;
  const can = (permission: string): boolean =>
    hasPermission(permissions, permission);
  if (setup === 'mcp')
    return can('view_tools')
      ? {
          heading: 'Connection setup',
          pending: {
            styles: [toolsLayout, placeholderStyles],
            content: html`<div class="page">
              <div class="links">
                <a href="/console/tools">← Tools</a>
                <a href="/console/tools?editor=advanced">What you can call</a>
              </div>
              <header>
                <div>
                  <h1 tabindex="-1">Connection setup</h1>
                  <div class="state">${setupState}</div>
                </div>
              </header>
              ${tabs('Servers')}
              <div data-skeleton-facts>
                ${Array.from({ length: 5 }, () => html`<span class="reserve" data-skeleton-row></span>`)}
              </div>
            </div>`,
          },
        }
      : undefined;
  const native = panel === 'native';
  const workflows = panel === 'workflows';
  const sets = panel === 'tool-sets';
  const inventory = !native && !workflows && !sets;
  if (
    !(workflows ? can('view_approvals') : can('view_tools')) ||
    (inventory && !can('view_mcp_servers'))
  )
    return;
  if (inventory && builtinTools(params))
    return {
      heading: 'Preloop tools',
      columns: builtinColumns,
      pending: {
        styles: [toolsLayout, placeholderStyles],
        content: html`<div class="page">
          <div class="links"><a href="/console/tools">← Tools</a></div>
          <header>
            <div>
              <h1 tabindex="-1">Preloop tools</h1>
              <div class="state">
                Built into Preloop. Rules apply as for any server.
              </div>
            </div>
          </header>
          ${tabs('Servers')}
          <div class="bar" inert aria-hidden="true">
            <span class="search-slot"></span><span class="filter-slot"></span
            ><span class="filter-slot"></span>
            <span class="count" data-skeleton-count data-kind="tools"></span>
          </div>
          <console-windowed-list
            inert
            loading
            label="Preloop tools"
            .columns=${builtinColumns}
          ></console-windowed-list>
        </div>`,
      },
    };
  const server = inventory && (params.get('server') || params.get('connect'));
  const detail = params.has('connect')
    ? 'connections'
    : params.get('section') || 'tools';
  const tools =
    inventory &&
    (!!server ||
      params.get('scope') === 'all' ||
      Object.keys(anyOf(params, Object.keys(anyOfKeys).slice(0, 4))).length >
        0);
  const servers = inventory && !tools;
  const uncovered = tools && params.get('mcp_rule') === 'no_rules';
  const fixed = native
    ? {
        heading: 'Native tools',
        state: 'See which native calls ask for approval.',
        action: can('manage_policies') && 'Change default',
        columns: directoryColumns.native,
      }
    : workflows
      ? {
          heading: 'Approval workflows',
          state: 'Choose where held calls go and how long they wait.',
          action: can('manage_approval_workflows') && 'Create workflow',
          columns: directoryColumns.workflows,
        }
      : sets
        ? {
            heading: 'Tool sets',
            state: 'Limit tools by purpose. Every assigned limit applies.',
            action: false,
            columns: directoryColumns.sets,
          }
        : undefined;
  const { heading, state, columns, action } =
    fixed ??
    (server
      ? {
          heading: 'Server',
          state: nothing,
          columns: serverToolColumns(can('view_audit_logs')),
          action: canReviewToolRule(permissions) && 'Write a rule',
        }
      : {
          heading: uncovered
            ? 'Tools without a rule'
            : tools
              ? 'All tools'
              : 'Tools',
          state: uncovered
            ? 'No enabled explicit rule applies. Account defaults still matter.'
            : 'Check the rules and sign-in for each server.',
          columns: servers ? serverColumns : toolColumns,
          action: can('create_mcp_servers') && 'Connect a server',
        });
  const rules = native || workflows;
  const filters = inventoryFilters(params, hash);
  const advanced =
    inventory && (filters.workflow || filters.status || filters.hint);
  const selected = inventory && Object.values(filters).some(Boolean);
  return {
    heading,
    columns,
    pending: {
      styles: rules
        ? [toolsLayout, placeholderStyles, ruleDirectoryLayout]
        : [toolsLayout, placeholderStyles],
      content: html`<div class="page">
        ${tools ? html`<div class="links"><a href="/console/tools">← Tools</a></div>` : nothing}
        ${sets ? continueSetup(params) : nothing}
        <header>
          <div>
            <h1 tabindex="-1">${heading}</h1>
            <div class="state">${state}</div>
          </div>
          <div
            class=${sets ? 'actions set-actions' : 'actions'}
            inert
            aria-hidden="true"
          >
            ${sets ? pendingSetActions : nothing}
            ${!sets && (!workflows || can('view_policies')) ? html`<sl-button size="small" disabled caret>More</sl-button>` : nothing}
            ${action ? html`<sl-button size="small" disabled variant="primary">${action}</sl-button>` : nothing}
          </div>
        </header>
        ${server ? serverTabs(params, server, detail, can('view_agents')) : workflows ? rulesTabs(heading, permissions) : tabs(sets || native ? heading : 'Servers')}
        ${servers ? html`<div class="links"><a href="/console/tools?editor=advanced">What you can call</a></div>` : nothing}
        ${native && can('view_policies') ? html`<div class="default" aria-hidden="true"></div>` : nothing}
        ${rules && !action ? html`<small>Read only. An account admin can review your access.</small>` : nothing}
        ${
          server && detail === 'connections'
            ? nothing
            : html`
                ${server && detail === 'tools' ? html`<div class="groups-slot" aria-hidden="true"></div>` : nothing}
                <div class="bar" inert aria-hidden="true">
                  <span
                    class=${rules ? 'search-slot search' : 'search-slot'}
                  ></span>
                  ${!tools || (inventory && detail === 'tools') ? html`<span class="filter-slot"></span>` : nothing}
                  ${rules || (inventory && detail !== 'rules') ? html`<span class="filter-slot"></span>` : nothing}
                  ${rules ? html`<sl-button class="phone" size="small" disabled>Filters</sl-button>` : nothing}
                  ${inventory ? html`<sl-button size="small" disabled>Filters</sl-button>` : nothing}
                  ${inventory ? html`<span class="pin-slot"></span>` : nothing}
                  ${selected ? html`<a>Clear filters</a>` : nothing}
                  ${servers ? html`<span class="reserve"></span>` : nothing}
                  <span
                    class="count"
                    data-skeleton-count
                    data-kind=${rules ? 'rules' : tools ? 'tools' : servers ? 'servers' : 'sets'}
                  ></span>
                </div>
                ${
                  advanced
                    ? html`<div class="bar" inert aria-hidden="true">
                        ${Array.from({ length: servers ? 4 : 3 }, () => html`<span class="filter-slot"></span>`)}
                        <a>Preloop tools</a>
                      </div>`
                    : nothing
                }
                <console-windowed-list
                  inert
                  loading
                  .columns=${columns}
                  .label=${servers ? 'Servers' : tools ? 'Tools' : heading}
                ></console-windowed-list>
              `
        }
      </div>`,
    },
  };
}
