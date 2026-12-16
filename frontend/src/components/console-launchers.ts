import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { getAccountAgents } from '../api';
import { Router } from '../router';
import { agentKindLabel } from '../utils/agent-kinds';
import { legacyConsolePath } from '../console-route-aliases';
import {
  resolveAction,
  type ActionCatalogue,
} from '../services/action-catalogue';
import type { SessionReads } from '../session-reader-data';
import { runtimeSessionPathRedirect } from '../utils/runtime-session-route';
import type { Membership } from '../hierarchy-api';
import type { NavAccess, NavEntry } from './console-navigation';

/**
 * The top bar's launchers in the new console frame: Find (plain results
 * over permitted pages, Add actions and scoped server matches) and Add
 * (today's creation forms). Neither runs a write: a selection only
 * navigates to the page that holds the existing form.
 *
 * The server catalogue supplies the permitted actions. The console owns the
 * destinations, so a response can never provide an arbitrary navigation URL.
 */

// ---------------------------------------------------------------------------
// Plain-text matching

/** NFKC, case folded, trimmed, whitespace collapsed. A copy for matching. */
export function normalizeFindText(text: string): string {
  return text
    .normalize('NFKC')
    .toLocaleLowerCase()
    .trim()
    .replace(/\s+/gu, ' ');
}

/** No match. Lower ranks are better. */
export const NO_MATCH = 4;

/**
 * Rank a label against a query: 0 exact label, 1 a leading phrase of the
 * action, 2 a word of the label starts with the query, 3 every query word
 * appears, otherwise {@link NO_MATCH}.
 */
export function rankFindLabel(
  query: string,
  label: string,
  phrases: readonly string[] = []
): number {
  const q = normalizeFindText(query);
  if (!q) return NO_MATCH;
  const n = normalizeFindText(label);
  if (q === n) return 0;
  if (
    phrases.some((phrase) => {
      const p = normalizeFindText(phrase);
      return q === p || q.startsWith(p + ' ');
    })
  ) {
    return 1;
  }
  const words = n.split(' ');
  if (words.some((_, i) => words.slice(i).join(' ').startsWith(q))) return 2;
  return q.split(' ').every((token) => n.includes(token)) ? 3 : NO_MATCH;
}

/** One result row of Find. */
export interface FindResult {
  kind: 'page' | 'object' | 'action';
  /** Stable id for de-duplication and ties. */
  id: string;
  label: string;
  /** Type and scope, then one distinguishing detail. */
  detail: string;
  icon: string;
  href: string;
  /** Leading phrases that select an action (`invite`). */
  phrases?: readonly string[];
}

export interface FindGroup {
  label: string;
  results: FindResult[];
}

function ranked(query: string, rows: readonly FindResult[]): FindResult[] {
  const seen = new Set<string>();
  return rows
    .map((row) => ({ row, rank: rankFindLabel(query, row.label, row.phrases) }))
    .filter(({ rank }) => rank < NO_MATCH)
    .sort(
      (a, b) =>
        a.rank - b.rank ||
        a.row.label.localeCompare(b.row.label) ||
        a.row.id.localeCompare(b.row.id)
    )
    .map(({ row }) => row)
    .filter((row) => {
      const key = `${row.kind}:${row.id}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

/**
 * Find's groups in their fixed order. An empty query lists the permitted
 * pages; actions appear once there are words to match.
 */
export function findGroups(
  query: string,
  pages: readonly FindResult[],
  actions: readonly FindResult[],
  objects: readonly FindResult[] = []
): FindGroup[] {
  if (!normalizeFindText(query)) {
    return [{ label: 'Pages', results: [...pages] }];
  }
  return [
    {
      label: 'Pages and objects',
      results: ranked(query, [...pages, ...objects]),
    },
    { label: 'Actions', results: ranked(query, actions) },
  ].filter((group) => group.results.length > 0);
}

// ---------------------------------------------------------------------------
// Pages and Add descriptors

/** Find's page rows for the permitted tree and foot. */
export function pageResults(
  tree: readonly NavEntry[],
  foot: readonly NavEntry[]
): FindResult[] {
  const rows = new Map<string, FindResult>();
  for (const entry of [...tree, ...foot]) {
    const add = (label: string, href: string, detail: string) => {
      if (rows.has(href)) return;
      rows.set(href, {
        kind: 'page',
        id: href,
        label,
        detail,
        icon: entry.icon,
        href,
      });
    };
    add(
      entry.label,
      entry.href,
      entry.section ? `Page · ${entry.section}` : 'Page'
    );
    for (const link of entry.links) {
      add(link.label, link.href, `Page · ${entry.label}`);
    }
  }
  return [...rows.values()];
}

/** One entry of the Add menu: a link to an existing creation form. */
export interface AddAction {
  id: string;
  label: string;
  /** The page that holds the form. */
  place: string;
  icon: string;
  href: string;
  phrases: readonly string[];
}

interface AddSpec extends AddAction {
  /** The tree entry (or foot entry) that must be permitted. */
  entry: string;
  /** The tree must hold this link under the entry, when given. */
  link?: string;
  allowed: (a: NavAccess) => boolean;
}

/** Tree order. Each opens the form the matching page already has. */
const ADD_SPECS: readonly AddSpec[] = [
  {
    id: 'agent.create',
    label: 'Add an agent',
    place: 'Agents',
    icon: 'robot',
    href: '/console/agents',
    phrases: ['add an agent', 'add agent', 'new agent'],
    entry: 'agents',
    link: '/console/agents',
    allowed: (a) => a.can(['manage_agents']),
  },
  {
    id: 'person.invite',
    label: 'Invite a person',
    place: 'People',
    icon: 'people',
    href: '/console/people/invitations',
    phrases: ['invite', 'add a member'],
    entry: 'invite',
    allowed: (a) => a.can(['invite_users']),
  },
  {
    id: 'server.connect',
    label: 'Connect a server',
    place: 'Tools',
    icon: 'hdd-stack',
    href: '/console/tools',
    phrases: ['connect a server', 'add a server', 'add server'],
    entry: 'tools',
    allowed: (a) => a.can(['create_mcp_servers']),
  },
  {
    id: 'model.create',
    label: 'Add a model',
    place: 'Models',
    icon: 'cpu',
    href: '/console/models',
    phrases: ['add a model', 'add model', 'new model'],
    entry: 'models',
    allowed: (a) => a.can(['create_ai_models']),
  },
  {
    id: 'rule.create',
    label: 'Write a rule',
    place: 'Rules',
    icon: 'shield',
    href: '/console/rules/edit',
    phrases: ['write a rule', 'new rule', 'add a rule'],
    entry: 'rules',
    allowed: (a) => a.can(['manage_policies']),
  },
  {
    id: 'flow.create',
    label: 'New flow',
    place: 'Flows',
    icon: 'diagram-3',
    href: '/console/flows/new',
    phrases: ['new flow', 'create a flow', 'add a flow'],
    entry: 'flows',
    link: '/console/flows',
    allowed: (a) => a.can(['create_flows']),
  },
  {
    id: 'tracker.connect',
    label: 'Connect a tracker',
    place: 'Flows',
    icon: 'git',
    href: '/console/flows/trackers',
    phrases: ['connect a tracker', 'add a tracker', 'add tracker'],
    entry: 'flows',
    link: '/console/flows/trackers',
    allowed: (a) => a.can(['manage_trackers']),
  },
];

/**
 * The Add actions this person may open: the creation permission, and the
 * page that holds the form is in the permitted tree. Opening grants nothing;
 * the server checks the permission again on save.
 */
export function addActionsFor(
  access: NavAccess,
  tree: readonly NavEntry[],
  foot: readonly NavEntry[]
): AddAction[] {
  const entries = new Map([...tree, ...foot].map((e) => [e.id as string, e]));
  return ADD_SPECS.filter((spec) => {
    const entry = entries.get(spec.entry);
    if (!entry || !spec.allowed(access)) return false;
    return !spec.link || entry.links.some((link) => link.href === spec.link);
  }).map(({ id, label, place, icon, href, phrases }) => ({
    id,
    label,
    place,
    icon,
    href,
    phrases,
  }));
}

/** Keep only installed, authorized forms, including the alias permission. */
export function catalogueActions(
  forms: AddAction[],
  catalogue?: ActionCatalogue,
  members = false
): AddAction[] {
  if (!catalogue) return [];
  return forms.flatMap((form) => {
    const action = resolveAction(catalogue, form.id);
    if (!action?.addable) return [];
    return [
      {
        ...form,
        href:
          action.id === 'person.invite'
            ? members
              ? '/console/people?dialog=invite'
              : '/console/people/invitations?classic=1&dialog=invite'
            : action.id === 'tracker.connect'
              ? '/console/flows/trackers?dialog=connect'
              : form.href,
        id: action.id,
        label: action.title,
        phrases: [...new Set([...form.phrases, ...action.phrases])],
      },
    ];
  });
}

/** Role assignment is a Find action, outside the creation menu. */
export function roleActions(
  access: NavAccess,
  members: boolean,
  catalogue?: ActionCatalogue
): FindResult[] {
  if (
    !members ||
    !access.feature('rbac') ||
    !access.can(['assign_roles']) ||
    !catalogue
  )
    return [];
  const action = resolveAction(catalogue, 'role.assign');
  return action
    ? [
        {
          kind: 'action',
          id: action.id,
          label: action.title,
          phrases: action.phrases,
          detail: 'People · Choose a member',
          icon: 'people',
          href: '/console/people?classic=1',
        },
      ]
    : [];
}

/** Add actions as Find rows. */
export function actionResults(actions: readonly AddAction[]): FindResult[] {
  return actions.map((action) => ({
    kind: 'action',
    id: action.id,
    label: action.label,
    detail: `${action.place} · Review before saving`,
    icon: action.icon,
    href: action.href,
    phrases: action.phrases,
  }));
}

// ---------------------------------------------------------------------------
// Scoped server matches

/** Reads names for Find. Must only return what the caller may open. */
export type ObjectSearch = (
  query: string,
  signal: AbortSignal
) => Promise<FindResult[]>;

/** Agents by name, from the agents list the person can already read. */
export const searchAgents: ObjectSearch = async (query) => {
  const response = await getAccountAgents({ query, limit: 8 });
  return response.items.map((agent) => ({
    kind: 'object',
    id: `agent:${agent.id}`,
    label: agent.display_name,
    detail: ['Agent', agent.agent_kind ? agentKindLabel(agent.agent_kind) : '']
      .filter(Boolean)
      .join(' · '),
    icon: 'robot',
    href: `/console/agents/${encodeURIComponent(agent.id)}`,
  }));
};

/** Keep transcripts out of Find and open only the exact returned target. */
export async function searchSessions(
  reads: SessionReads,
  query: string,
  signal: AbortSignal
): Promise<FindResult[]> {
  const cancel = () => reads.clear();
  signal.addEventListener('abort', cancel, { once: true });
  try {
    const page = await reads.list({
      query,
      limit: 8,
      include_snippet_text: false,
    }).fresh;
    return page.items.flatMap((row) => {
      const href = row.conversation_id
        ? `/console/flow-conversations/${encodeURIComponent(row.conversation_id)}/talk`
        : row.runtime_session_id &&
          runtimeSessionPathRedirect(row.runtime_session_id);
      if (!href) return [];
      return [
        {
          kind: 'object' as const,
          id: 'session:' + row.id,
          label: row.display_title,
          detail: 'Session',
          icon: 'chat-left-text',
          href,
        },
      ];
    });
  } finally {
    signal.removeEventListener('abort', cancel);
  }
}

const CACHE_LIMIT = 50;
const objectCache = new Map<string, FindResult[]>();

/** Drop every cached server match (account change, sign-out). */
export function clearFindCache(): void {
  objectCache.clear();
}

if (typeof window !== 'undefined') {
  window.addEventListener('auth-change', clearFindCache);
}

function cacheGet(key: string): FindResult[] | undefined {
  return objectCache.get(key);
}

function cachePut(key: string, rows: FindResult[]): void {
  objectCache.delete(key);
  objectCache.set(key, rows);
  while (objectCache.size > CACHE_LIMIT) {
    objectCache.delete(objectCache.keys().next().value!);
  }
}

/** Delay before a server search, after the last keystroke. */
export const FIND_DEBOUNCE_MS = 150;

// ---------------------------------------------------------------------------
// Account and scope

/** `Root › Child › Grandchild` for a membership, over the memberships known. */
export function membershipPath(
  membership: Membership,
  memberships: readonly Membership[]
): string {
  const byId = new Map(memberships.map((m) => [m.account_id, m]));
  const names = [membership.account_name];
  const seen = new Set([membership.account_id]);
  let parent = membership.parent_account_id;
  while (parent && byId.has(parent) && !seen.has(parent)) {
    seen.add(parent);
    const next = byId.get(parent)!;
    names.unshift(next.account_name);
    parent = next.parent_account_id;
  }
  return names.join(' › ');
}

/** The line under a membership's name: Account, or whose sub-account. */
export function membershipKind(
  membership: Membership,
  memberships: readonly Membership[]
): string {
  const parent = memberships.find(
    (m) => m.account_id === membership.parent_account_id
  );
  if (parent) return `Sub-account of ${membershipPath(parent, memberships)}`;
  return membership.parent_account_id ? 'Sub-account' : 'Account';
}

/** View options that mean the same in every account. */
const PORTABLE_PARAMS = new Set(['tab', 'range', 'period', 'view']);

/**
 * Where the new frame lands after an account switch. A shared collection
 * page keeps its portable view options; an object link (an id from the
 * old account), a free-text query or a page that is not a known
 * collection goes Home. The fragment never carries over.
 */
export function portableSwitchUrl(
  url: string,
  collections: ReadonlySet<string>
): string {
  const parsed = new URL(url, 'http://local.invalid');
  const path = parsed.pathname.replace(/\/+$/, '') || '/console';
  const known =
    collections.has(path) || collections.has(legacyConsolePath(path));
  if (path === '/console' || !known) return '/console';
  const kept = new URLSearchParams();
  for (const [key, value] of parsed.searchParams) {
    if (PORTABLE_PARAMS.has(key)) kept.set(key, value);
  }
  const search = kept.toString();
  return search ? `${path}?${search}` : path;
}

// ---------------------------------------------------------------------------
// Shared styles (tokens only)

const launcherStyles = css`
  :host {
    font-size: 14px;
  }
  button {
    font: inherit;
    color: inherit;
    cursor: pointer;
  }
  sl-icon {
    flex: none;
    font-size: 16px;
  }
  .meta {
    display: block;
    font-size: 12px;
    color: var(--console-meta-color);
  }
  .eyebrow {
    margin: 12px 0 4px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--console-meta-color);
  }
  .item {
    display: flex;
    align-items: center;
    gap: 12px;
    box-sizing: border-box;
    width: 100%;
    min-height: 44px;
    padding: 6px 12px;
    border: 0;
    border-radius: 6px;
    background: transparent;
    text-align: left;
  }
  .item .grow {
    flex: 1;
    min-width: 0;
  }
  .item:hover,
  .item:focus-visible,
  .item.active {
    background: var(--console-hover-tint);
    outline: none;
  }
  .icon-button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    border: 0;
    border-radius: 4px;
    background: transparent;
  }
  .icon-button:hover,
  .icon-button:focus-visible {
    background: var(--console-hover-tint);
  }
  .button {
    min-height: 32px;
    padding: 0 14px;
    border-radius: 4px;
    border: 1px solid var(--console-button-border, var(--console-hairline));
    background: var(--console-button-face, transparent);
  }
  .button.primary {
    border-color: var(--sl-color-primary-600);
    background: var(--sl-color-primary-600);
    color: var(--sl-color-neutral-0);
  }
  .button[disabled] {
    opacity: 0.5;
    cursor: default;
  }
  @media (max-width: 767px), (pointer: coarse) {
    .icon-button,
    .button {
      min-width: 44px;
      min-height: 44px;
    }
  }
  @media (pointer: fine) and (min-width: 768px) {
    .item {
      min-height: 40px;
    }
  }
`;

// ---------------------------------------------------------------------------
// Find

let findDialogSeq = 0;

/**
 * Find or ask, phase 1: the top bar's field-shaped trigger and the dialog
 * it opens. Cmd/Ctrl+K and the phone bar's Find call {@link open}.
 */
@customElement('console-find-dialog')
export class ConsoleFindDialog extends LitElement {
  /** Permitted pages, from the same tree as the sidebar. */
  @property({ attribute: false }) pages: FindResult[] = [];
  /** Permitted Add actions. */
  @property({ attribute: false }) actions: FindResult[] = [];
  /** Server name search for this person, or none. */
  @property({ attribute: false }) search: ObjectSearch | null = null;
  /** Account and identity; a change drops matches of the previous one. */
  @property() scope = '';

  @state() private _open = false;
  @state() private _query = '';
  @state() private _active = 0;
  @state() private _objects: FindResult[] = [];
  @state() private _searching = false;
  @state() private _searchFailed = false;

  @query('dialog') private _dialog?: HTMLDialogElement;
  @query('input.words') private _input?: HTMLInputElement;
  @query('button.trigger') private _trigger?: HTMLButtonElement;

  private _returnFocus: HTMLElement | null = null;
  private _timer: ReturnType<typeof setTimeout> | undefined;
  private _controller: AbortController | null = null;
  private _generation = 0;
  private readonly _uid = `find-${++findDialogSeq}`;

  static styles = [
    launcherStyles,
    css`
      :host {
        display: block;
        min-width: 0;
        width: min(36vw, 340px);
      }
      .trigger {
        display: flex;
        align-items: center;
        gap: 8px;
        box-sizing: border-box;
        width: 100%;
        height: 34px;
        padding: 0 8px 0 10px;
        border-radius: 4px;
        border: 1px solid var(--console-hairline);
        background: var(--console-page);
        color: var(--console-meta-color);
        text-align: left;
      }
      .trigger .grow {
        flex: 1;
      }
      .kbd {
        padding: 1px 5px;
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        font-size: 11px;
      }
      dialog {
        box-sizing: border-box;
        width: min(560px, calc(100vw - 32px));
        max-height: min(640px, calc(100vh - 64px));
        margin: 12vh auto auto;
        padding: 0;
        border: 1px solid var(--console-hairline);
        border-radius: 10px;
        background: var(--console-surface-raised, var(--console-surface));
        color: inherit;
        display: none;
        flex-direction: column;
      }
      dialog[open] {
        display: flex;
      }
      dialog::backdrop {
        background: rgb(0 0 0 / 45%);
      }
      header,
      footer {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 12px 16px;
      }
      header {
        border-bottom: 1px solid var(--console-hairline);
      }
      header h2 {
        flex: 1;
        margin: 0;
        font-size: 15px;
        font-weight: 600;
      }
      footer {
        justify-content: flex-end;
        border-top: 1px solid var(--console-hairline);
      }
      .body {
        flex: 1;
        min-height: 0;
        overflow: auto;
        padding: 16px;
      }
      .field {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 0 10px;
        border: 1px solid var(--console-hairline);
        border-radius: 6px;
      }
      .field input {
        flex: 1;
        min-width: 0;
        height: 34px;
        border: 0;
        background: transparent;
        color: inherit;
        font: inherit;
        outline: none;
      }
      .field:focus-within {
        border-color: var(--sl-color-primary-600);
      }
      [role='listbox'] {
        margin-top: 4px;
      }
      .item {
        cursor: pointer;
      }
      .item.reserved {
        cursor: default;
        color: var(--console-meta-color);
      }
      .retry {
        border: 0;
        background: transparent;
        color: var(--sl-color-primary-600);
        text-decoration: underline;
      }
      .sr-only {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip: rect(0 0 0 0);
        white-space: nowrap;
      }
      @media (max-width: 767px) {
        :host {
          width: auto;
        }
        .trigger {
          display: none;
        }
        dialog {
          width: 100vw;
          max-width: 100vw;
          height: 100dvh;
          max-height: 100dvh;
          margin: 0;
          border: 0;
          border-radius: 0;
        }
        .field input {
          height: 44px;
        }
        footer {
          padding-bottom: calc(12px + env(safe-area-inset-bottom, 0px));
        }
      }
      @media (prefers-reduced-motion: reduce) {
        dialog {
          transition: none;
        }
      }
    `,
  ];

  /** Is the dialog showing. */
  get isOpen(): boolean {
    return this._open;
  }

  /** Open the dialog with focus in the words field. */
  async open(trigger?: HTMLElement | null): Promise<void> {
    if (this._open) {
      this._input?.focus();
      return;
    }
    this.dispatchEvent(new Event('refresh-actions'));
    this._returnFocus =
      trigger ??
      (document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null);
    this._open = true;
    await this.updateComplete;
    const dialog = this._dialog;
    if (dialog && !dialog.open) {
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
    }
    this._input?.focus();
  }

  /** Close, keep the page, and return focus to what opened it. */
  close(): void {
    if (!this._open) return;
    this._cancelSearch();
    this._open = false;
    this._query = '';
    this._objects = [];
    this._active = 0;
    this._searchFailed = false;
    if (this._dialog?.open) this._dialog.close();
    const target = this._returnFocus ?? this._trigger;
    this._returnFocus = null;
    target?.focus();
  }

  /** Focusing the element opens Find (Cmd/Ctrl+K, the phone bar). */
  override focus(): void {
    void this.open();
  }

  override connectedCallback(): void {
    super.connectedCallback();
    document.addEventListener('keydown', this._onShortcut);
  }

  override disconnectedCallback(): void {
    document.removeEventListener('keydown', this._onShortcut);
    this._cancelSearch();
    super.disconnectedCallback();
  }

  /** Cmd/Ctrl+K from anywhere on the page, not only inside the shell. */
  private _onShortcut = (event: KeyboardEvent): void => {
    if (
      (event.metaKey || event.ctrlKey) &&
      !event.altKey &&
      event.key.toLowerCase() === 'k'
    ) {
      event.preventDefault();
      void this.open();
    }
  };

  protected override willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('scope') && changed.get('scope') !== undefined) {
      // Another account: nothing typed or found for the last one stays.
      clearFindCache();
      this._cancelSearch();
      this._objects = [];
      this._query = '';
    }
  }

  private _cancelSearch(): void {
    clearTimeout(this._timer);
    this._timer = undefined;
    this._controller?.abort();
    this._controller = null;
    this._generation++;
    this._searching = false;
  }

  private _onInput(value: string): void {
    this._query = value;
    this._active = 0;
    this._searchFailed = false;
    this._cancelSearch();
    const q = normalizeFindText(value);
    if (!q || !this.search) {
      this._objects = [];
      return;
    }
    const key = `${this.scope}\u0000${q}`;
    const hit = cacheGet(key);
    this._objects = hit ?? [];
    this._searching = true;
    this._timer = setTimeout(
      () => void this._runSearch(q, key),
      FIND_DEBOUNCE_MS
    );
  }

  private async _runSearch(q: string, key: string): Promise<void> {
    const search = this.search;
    if (!search) return;
    const generation = ++this._generation;
    const controller = new AbortController();
    this._controller = controller;
    try {
      const rows = await search(q, controller.signal);
      if (generation !== this._generation) return;
      cachePut(key, rows);
      this._objects = rows;
      this._searchFailed = false;
    } catch {
      if (generation !== this._generation) return;
      this._objects = [];
      clearFindCache();
      this._searchFailed = true;
    } finally {
      if (generation === this._generation) {
        this._searching = false;
        this._controller = null;
      }
    }
  }

  private _retry(): void {
    this._onInput(this._query);
    this._input?.focus();
  }

  private _flat(groups: FindGroup[]): FindResult[] {
    return groups.flatMap((group) => group.results);
  }

  private _choose(result: FindResult | undefined): void {
    if (!result) return;
    this._returnFocus = null;
    this.close();
    Router.go(result.href);
  }

  private _onKeydown(event: KeyboardEvent, flat: FindResult[]): void {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!flat.length) return;
      const step = event.key === 'ArrowDown' ? 1 : -1;
      this._active = (this._active + step + flat.length) % flat.length;
    } else if (event.key === 'Enter') {
      event.preventDefault();
      this._choose(flat[this._active]);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      this.close();
    }
  }

  private _renderTrigger(): TemplateResult {
    const mac = /Mac|iPhone|iPad/.test(navigator.platform);
    return html`<button
      class="trigger"
      type="button"
      aria-haspopup="dialog"
      aria-keyshortcuts=${mac ? 'Meta+K' : 'Control+K'}
      @click=${(e: Event) => void this.open(e.currentTarget as HTMLElement)}
    >
      <sl-icon name="search" aria-hidden="true"></sl-icon>
      <span class="grow">Find or ask</span>
      <span class="kbd" aria-hidden="true">${mac ? '⌘K' : 'Ctrl K'}</span>
    </button>`;
  }

  render() {
    const groups = this._open
      ? findGroups(this._query, this.pages, this.actions, this._objects)
      : [];
    const flat = this._flat(groups);
    const active = flat[Math.min(this._active, flat.length - 1)];
    const hasQuery = !!normalizeFindText(this._query);
    let index = 0;
    const listId = `${this._uid}-list`;
    const optionId = (i: number) => `${this._uid}-opt-${i}`;
    const count = flat.length;
    return html`${this._renderTrigger()}
      <dialog
        aria-labelledby="${this._uid}-title"
        @cancel=${(e: Event) => {
          e.preventDefault();
          this.close();
        }}
        @click=${(e: MouseEvent) => {
          if (e.target === this._dialog) this.close();
        }}
      >
        ${
          this._open
            ? html`<header>
                  <h2 id="${this._uid}-title">Find or ask</h2>
                  <button
                    class="icon-button"
                    type="button"
                    aria-label="Close"
                    @click=${() => this.close()}
                  >
                    <sl-icon name="x-lg" aria-hidden="true"></sl-icon>
                  </button>
                </header>
                <div class="body">
                  <div class="field">
                    <sl-icon name="search" aria-hidden="true"></sl-icon>
                    <input
                      class="words"
                      type="text"
                      role="combobox"
                      autocomplete="off"
                      spellcheck="false"
                      aria-label="Find a page, object or action"
                      placeholder="Find a page, object or action"
                      aria-expanded=${count > 0 ? 'true' : 'false'}
                      aria-controls=${listId}
                      aria-autocomplete="list"
                      aria-activedescendant=${
                        active ? optionId(flat.indexOf(active)) : ''
                      }
                      .value=${this._query}
                      @input=${(e: Event) =>
                        this._onInput((e.target as HTMLInputElement).value)}
                      @keydown=${(e: KeyboardEvent) => this._onKeydown(e, flat)}
                    />
                  </div>
                  <div id=${listId} role="listbox" aria-label="Results">
                    ${groups.map(
                      (group) =>
                        html`<div
                          role="group"
                          aria-label="${group.label}, ${group.results.length}"
                        >
                          <div class="eyebrow" aria-hidden="true">
                            ${group.label} · ${group.results.length}
                          </div>
                          ${group.results.map((result) => {
                            const i = index++;
                            const isActive = result === active;
                            return html`<div
                              id=${optionId(i)}
                              role="option"
                              class="item ${isActive ? 'active' : ''}"
                              aria-selected=${isActive ? 'true' : 'false'}
                              data-kind=${result.kind}
                              data-href=${result.href}
                              @mousemove=${() => (this._active = i)}
                              @click=${() => this._choose(result)}
                            >
                              <sl-icon
                                name=${result.icon}
                                aria-hidden="true"
                              ></sl-icon>
                              <span class="grow"
                                ><span class="label">${result.label}</span
                                ><span class="meta"
                                  >${result.detail}</span
                                ></span
                              >
                              ${
                                isActive
                                  ? html`<sl-icon
                                      name="chevron-right"
                                      aria-hidden="true"
                                    ></sl-icon>`
                                  : nothing
                              }
                            </div>`;
                          })}
                        </div>`
                    )}
                  </div>
                  ${
                    hasQuery && this._searching
                      ? html`<div
                          class="item reserved"
                          data-testid="find-server-row"
                        >
                          <sl-icon name="search" aria-hidden="true"></sl-icon>
                          <span class="grow"
                            >Looking for more matches<span class="meta"
                              >Pages above are ready to open.</span
                            ></span
                          >
                        </div>`
                      : nothing
                  }
                  ${
                    hasQuery && this._searchFailed
                      ? html`<p class="meta" data-testid="find-server-error">
                          More results could not load.
                          <button
                            class="retry"
                            type="button"
                            @click=${this._retry}
                          >
                            Retry
                          </button>
                        </p>`
                      : nothing
                  }
                  ${
                    hasQuery && !count && !this._searching
                      ? html`<p class="meta">
                          No matching page or action. Change the words or choose
                          a result.
                        </p>`
                      : nothing
                  }
                  <div class="sr-only" role="status" aria-live="polite">
                    ${hasQuery ? `${count} ${count === 1 ? 'result' : 'results'}` : ''}
                  </div>
                </div>
                <footer>
                  <button
                    class="button"
                    type="button"
                    @click=${() => this.close()}
                  >
                    Cancel
                  </button>
                  <button
                    class="button primary"
                    type="button"
                    ?disabled=${!active}
                    @click=${() => this._choose(active)}
                  >
                    Open
                  </button>
                </footer>`
            : nothing
        }
      </dialog>`;
  }
}

// ---------------------------------------------------------------------------
// Add

/**
 * Add: a secondary trigger and a menu of today's creation forms. A
 * selection closes the menu and opens the page that holds the form.
 * Hidden when nothing is addable.
 */
@customElement('console-add-menu')
export class ConsoleAddMenu extends LitElement {
  @property({ attribute: false }) actions: AddAction[] = [];
  @state() private _open = false;

  @query('button.add') private _trigger?: HTMLButtonElement;

  static styles = [
    launcherStyles,
    css`
      :host {
        position: relative;
        display: inline-block;
      }
      .add {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        min-height: 32px;
        padding: 0 12px;
        border-radius: 4px;
        border: 1px solid var(--console-button-border, var(--console-hairline));
        background: var(--console-button-face, transparent);
      }
      .menu {
        position: absolute;
        right: 0;
        top: calc(100% + 6px);
        z-index: 130;
        box-sizing: border-box;
        width: 314px;
        max-height: calc(100vh - 80px);
        overflow: auto;
        padding: 8px;
        background: var(--console-surface-raised, var(--console-surface));
        border: 1px solid var(--console-hairline);
        border-radius: 8px;
      }
      .menu-head {
        display: flex;
        align-items: center;
        padding: 0 0 4px 8px;
      }
      .menu-head b {
        flex: 1;
      }
      @media (max-width: 767px) {
        .add {
          min-height: 44px;
        }
        .menu {
          position: fixed;
          left: 8px;
          right: 8px;
          top: 60px;
          width: auto;
          max-height: calc(100dvh - 140px);
        }
      }
    `,
  ];

  private _items(): HTMLElement[] {
    return [...this.renderRoot.querySelectorAll<HTMLElement>('.menu .item')];
  }

  private async _show(): Promise<void> {
    this.dispatchEvent(new Event('refresh-actions'));
    this._open = true;
    await this.updateComplete;
    this._items()[0]?.focus();
    document.addEventListener('pointerdown', this._outside, true);
  }

  /** Close the menu; focus returns to Add unless a page was opened. */
  close(restoreFocus = true): void {
    if (!this._open) return;
    this._open = false;
    document.removeEventListener('pointerdown', this._outside, true);
    if (restoreFocus) this._trigger?.focus();
  }

  private _outside = (event: Event) => {
    if (!event.composedPath().includes(this)) this.close(false);
  };

  override disconnectedCallback(): void {
    document.removeEventListener('pointerdown', this._outside, true);
    super.disconnectedCallback();
  }

  private _onMenuKeydown(event: KeyboardEvent): void {
    const items = this._items();
    const at = items.indexOf(
      (this.renderRoot as ShadowRoot).activeElement as HTMLElement
    );
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      this.close();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const step = event.key === 'ArrowDown' ? 1 : -1;
      items[(at + step + items.length) % items.length]?.focus();
    } else if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault();
      items[event.key === 'Home' ? 0 : items.length - 1]?.focus();
    } else if (event.key.length === 1 && /\S/.test(event.key)) {
      // Type to jump to a name.
      const key = event.key.toLocaleLowerCase();
      const order = [...items.slice(at + 1), ...items.slice(0, at + 1)];
      order
        .find((item) =>
          (item.dataset.label ?? '').toLocaleLowerCase().startsWith(key)
        )
        ?.focus();
    }
  }

  private _choose(action: AddAction): void {
    this.close(false);
    Router.go(action.href);
  }

  render() {
    if (this.actions.length === 0) return nothing;
    return html`<button
        class="add"
        type="button"
        aria-haspopup="menu"
        aria-expanded=${this._open ? 'true' : 'false'}
        @click=${() => (this._open ? this.close() : void this._show())}
      >
        <sl-icon name="plus-lg" aria-hidden="true"></sl-icon> Add
      </button>
      ${
        this._open
          ? html`<div
              class="menu"
              role="menu"
              aria-label="Add"
              @keydown=${this._onMenuKeydown}
            >
              <div class="menu-head" role="presentation">
                <b aria-hidden="true">Add</b>
                <button
                  class="icon-button"
                  type="button"
                  aria-label="Close"
                  tabindex="-1"
                  @click=${() => this.close()}
                >
                  <sl-icon name="x-lg" aria-hidden="true"></sl-icon>
                </button>
              </div>
              ${this.actions.map(
                (action) =>
                  html`<button
                    class="item"
                    type="button"
                    role="menuitem"
                    data-id=${action.id}
                    data-label=${action.label}
                    data-href=${action.href}
                    @click=${() => this._choose(action)}
                  >
                    <sl-icon name=${action.icon} aria-hidden="true"></sl-icon>
                    <span class="grow"
                      ><span class="label">${action.label}</span
                      ><span class="meta">${action.place}</span></span
                    >
                  </button>`
              )}
            </div>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'console-find-dialog': ConsoleFindDialog;
    'console-add-menu': ConsoleAddMenu;
  }
}
