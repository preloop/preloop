import '../../components/page-filters';
import { pageCrumb } from '../../components/page-crumb';
import { pageFrameStyles } from '../../styles/page-frame';
import { disclose } from '../../console-motion';
import { statusBadge } from '../../utils/status-badge';
import { pinControl } from '../../components/pin-view';
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type TemplateResult,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  deleteTracker,
  getComplianceImprovementSuggestion,
  getJiraConnectionStatus,
  getBitbucketConnectionStatus,
  type JiraConnectionStatus,
  type BitbucketConnectionStatus,
  getIssueCompliance,
  listProjectPullRequests,
  syncTracker,
} from '../../api';
import { confirmDialog } from '../../components/confirm-dialog';
import {
  presetEvidence,
  previewPreset,
  previewStyles,
  type PresetPreview,
} from '../../components/tracker-preview';
import { openRunPresetDialog } from '../../components/run-preset-dialog';
import '../../components/console-windowed-list';
import '../../components/delivery-report-policy-settings';
import { canBindRepository } from '../../components/jira-repository-binding';
import '../../components/azure-devops-webhook-panel';
import type {
  ConsoleRow,
  ConsoleWindowedList,
  ListAnchor,
} from '../../components/console-windowed-list';
import { ConsolePager } from '../../console-paging';
import { enterConsolePage } from '../../console-transition';
import { consoleSessionReady, isHistoryTraversal } from '../../console-session';
import { readStatus, type ConsoleReadCache } from '../../console-read-cache';
import { Router } from '../../router';
import { pageTitle } from '../../utils/page-title';
import { WEBHOOKS_REMOVED } from '../../utils/tracker-status';
import { plural } from '../../utils/briefing-format';
import {
  authorizationStatus,
  hookLabel,
  validationStatus,
} from '../../utils/tracker-status';
import { formatRelativeTime, formatLocalDateTime } from '../../utils/date';
import { loadViewMode, saveViewMode } from '../../utils/view-mode';
import type { CompliancePromptMetadata } from '../../types';
import { projectPath } from '../../utils/tracker-scope';
import consoleStyles from '../../styles/console-styles.css?inline';
import { consoleDialogStyles } from '../../styles/console-dialog';
import {
  can,
  inventory,
  issueHref,
  issuePath,
  providers,
  readDetail,
  root,
  safeSubject,
  workRequest,
  invalidateWork,
  type WorkItem,
  type WorkPage,
} from './tracker-work-data';

const anchors = new WeakMap<ConsoleReadCache, Map<string, ListAnchor>>();

const styles = [
  unsafeCSS(consoleStyles),
  consoleDialogStyles,
  previewStyles,
  css`
    :host {
      display: block;
      min-width: 0;
      --target: 32px;
      font-size: var(--console-text-body);
      line-height: 1.5;
      overflow-wrap: anywhere;
    }
    * {
      box-sizing: border-box;
    }
    h1,
    h2,
    p {
      margin: 0;
    }
    h1 {
      font-size: var(--console-text-h1);
      line-height: 1.25;
      font-weight: 600;
    }
    h2,
    b,
    strong {
      font-weight: 600;
    }
    h2 {
      font-size: var(--console-text-card-title);
    }
    header,
    .line,
    .row,
    .actions,
    .tools,
    nav,
    .crumb,
    .caption,
    .ref {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-small);
    }
    header,
    .line,
    .caption,
    .ref {
      justify-content: space-between;
    }
    header {
      margin-block: var(--sl-spacing-x-small) var(--sl-spacing-medium);
    }
    header .sub {
      margin-top: var(--sl-spacing-x-small);
    }
    .crumb,
    .sub,
    time,
    small,
    .count {
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
    .crumb {
      margin-bottom: var(--sl-spacing-x-small);
    }
    a {
      color: var(--console-link-color);
      text-decoration: none;
    }
    a:hover {
      text-decoration: underline;
    }
    button,
    a.btn,
    input,
    select,
    textarea,
    summary {
      font: inherit;
      color: inherit;
      min-height: var(--target);
      min-width: var(--target);
      max-width: 100%;
      border-radius: var(--sl-border-radius-medium);
    }
    button,
    a.btn,
    input,
    select,
    textarea {
      background: transparent;
      border: 1px solid
        var(--console-button-border, var(--sl-color-neutral-300));
      padding: 0 var(--sl-spacing-small);
    }
    button,
    a.btn,
    summary {
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: var(--sl-spacing-x-small);
    }
    button:hover,
    a.btn:hover,
    .ref:hover {
      background: var(--console-hover-tint);
      text-decoration: none;
    }
    button:disabled {
      opacity: 0.55;
      cursor: default;
    }
    .primary,
    a.primary {
      background: var(--sl-color-primary-600);
      color: var(--sl-color-neutral-0);
      border-color: transparent;
      font-weight: 500;
      flex-shrink: 0;
    }
    .primary:hover {
      background: var(--sl-color-primary-700);
    }
    button.plain {
      background: none;
      border: none;
      padding: 0;
      text-align: left;
      justify-content: flex-start;
    }
    .actions button.plain {
      color: var(--console-meta-color);
      padding-inline: var(--sl-spacing-small);
    }
    .actions button.plain:hover {
      color: var(--console-link-color);
      text-decoration: underline;
    }
    .hook {
      max-width: 100%;
      justify-self: start;
    }
    .hook::part(base),
    .hook.summary sl-badge::part(base) {
      white-space: normal;
      text-align: left;
      line-height: 1.4;
    }
    select option {
      background: var(--console-surface-raised);
    }
    .hook.summary .short {
      display: none;
    }
    label.inline {
      display: inline-flex;
      align-items: center;
      gap: var(--sl-spacing-x-small);
      white-space: nowrap;
    }
    .missing .btn {
      margin-inline-start: var(--sl-spacing-x-small);
    }
    input,
    textarea {
      width: 100%;
      padding-block: var(--sl-spacing-2x-small);
    }
    input[type='checkbox'] {
      width: 1rem;
      height: 1rem;
      min-height: 0;
      min-width: 0;
    }
    label {
      display: flex;
      align-items: center;
      gap: var(--sl-spacing-x-small);
      min-height: var(--target);
    }
    label.field {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
    }
    textarea {
      min-height: 8rem;
    }
    nav {
      gap: var(--sl-spacing-large);
      border-bottom: 1px solid var(--console-hairline);
      margin-bottom: var(--sl-spacing-large);
      flex-wrap: wrap;
    }
    nav a,
    .crumb a,
    .related a,
    .ref {
      display: flex;
      align-items: center;
      min-height: var(--target);
      min-width: var(--target);
    }
    nav a {
      min-height: max(42px, var(--target));
      color: var(--console-meta-color);
      border-bottom: 2px solid transparent;
    }
    nav a[aria-current='page'] {
      color: inherit;
      border-color: var(--console-link-color);
      font-weight: 500;
    }
    nav a:hover {
      text-decoration: none;
      color: inherit;
    }
    .actions,
    .tools {
      flex-wrap: wrap;
      gap: var(--sl-spacing-x-small);
    }
    .tools {
      margin-block: var(--sl-spacing-medium);
    }
    /* List and Cards read as one segmented switch, as on Flows. */
    .view-switch {
      display: inline-flex;
    }
    .view-switch button {
      display: inline-flex;
      align-items: center;
      gap: var(--sl-spacing-2x-small);
    }
    .view-switch button:first-child {
      border-start-end-radius: 0;
      border-end-end-radius: 0;
    }
    .view-switch button:last-child {
      border-start-start-radius: 0;
      border-end-start-radius: 0;
      margin-inline-start: -1px;
    }
    .view-switch button[aria-pressed='true'] {
      background: var(--sl-color-primary-600);
      border-color: var(--sl-color-primary-600);
      color: var(--sl-color-neutral-0);
    }
    .tools .search {
      position: relative;
      flex: 1;
      max-width: 32rem;
      min-width: 12rem;
    }
    .search sl-icon {
      position: absolute;
      left: var(--sl-spacing-small);
      color: var(--console-meta-color);
    }
    .search input {
      padding-left: 2rem;
    }
    select.count {
      max-width: min(100%, 22rem);
      flex: 0 1 auto;
    }
    .count {
      margin-left: auto;
    }
    .card {
      background: var(--console-surface);
      border-radius: var(--sl-border-radius-large);
      overflow: hidden;
      min-width: 0;
      box-shadow: var(--console-card-shadow);
    }
    .pad,
    .caption,
    .expanded,
    .empty {
      padding: var(--sl-spacing-large);
    }
    .caption {
      padding-block: var(--sl-spacing-medium);
    }
    .split {
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(15rem, 26%);
      gap: var(--sl-spacing-medium);
      align-items: start;
    }
    .stack {
      display: grid;
      gap: var(--sl-spacing-medium);
      min-width: 0;
      grid-template-columns: minmax(0, 1fr);
    }
    .row {
      min-height: 64px;
      padding: var(--sl-spacing-small) var(--sl-spacing-large);
    }
    .row .name {
      display: block;
      line-height: 1.45;
      font-weight: 600;
    }
    .row .sub {
      display: block;
      line-height: 1.5;
      margin-top: var(--sl-spacing-3x-small);
    }
    .row .grow,
    .grow {
      min-width: 0;
      flex: 1;
    }
    .row .grow a,
    .row a.grow,
    .row button.grow {
      display: flex;
      justify-content: center;
      align-items: flex-start;
      flex-direction: column;
      min-height: var(--target);
      min-width: var(--target);
    }
    .row button.grow {
      gap: 0;
    }
    .tracker-card {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto auto;
      margin: var(--sl-spacing-small);
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
      padding: var(--sl-spacing-medium);
    }
    .tracker-card .grow {
      grid-column: 1 / 3;
    }
    .tracker-card button {
      grid-column: 3;
      grid-row: 1;
    }
    .tracker-card .meta {
      display: none;
    }
    .tracker {
      display: grid;
      grid-template-columns:
        minmax(0, 2fr) minmax(11rem, 1.4fr) minmax(0, 1fr)
        minmax(0, 1fr) var(--target);
    }
    .tracker .end {
      text-align: right;
    }
    .tracker.caption {
      min-height: 40px;
      padding-block: 0;
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
    }
    .tracker .meta {
      display: none;
    }
    .tracker button.plain {
      justify-content: center;
    }
    .tracker.caption button.plain {
      justify-content: start;
    }
    .tracker.caption button.end {
      justify-content: end;
    }
    .row sl-badge,
    .row .hook.summary {
      flex-shrink: 0;
    }
    .expanded,
    .ref {
      border-top: 1px solid var(--console-hairline);
    }
    .ref {
      padding: var(--sl-spacing-small) var(--sl-spacing-large);
    }
    .related a {
      color: inherit;
      gap: var(--sl-spacing-small);
      font-size: var(--console-text-meta);
    }
    .related sl-icon:last-child {
      margin-left: auto;
    }
    .related sl-icon {
      flex-shrink: 0;
    }
    summary {
      cursor: pointer;
      min-height: var(--target);
    }
    .text {
      white-space: pre-line;
      max-height: 24rem;
      overflow: auto;
    }
    .notice {
      padding: var(--sl-spacing-small) 0;
    }
    .stroke {
      display: block;
      width: 60%;
      height: 1em;
      background: var(--console-hairline);
      border-radius: var(--sl-border-radius-small);
    }
    console-windowed-list {
      --console-list-height: max(22rem, calc(100dvh - 19rem));
    }
    sl-dialog {
      --width: 38rem;
    }
    sl-dialog::part(panel) {
      background: var(--console-surface-raised);
    }
    @media (max-width: 1199px) {
      .split {
        grid-template-columns: minmax(0, 1fr);
      }
    }
    @media (max-width: 767px), (pointer: coarse) {
      :host {
        --target: 44px;
      }
      .row a,
      .crumb a,
      label {
        min-width: 44px;
        min-height: 44px;
      }
    }
    @media (max-width: 767px) {
      header {
        align-items: flex-start;
        flex-direction: column;
        margin-bottom: var(--sl-spacing-small);
      }
      nav {
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-small);
      }
      nav a {
        font-size: var(--console-text-meta);
      }
      .tools {
        margin-block: var(--sl-spacing-small);
      }
      .tools .search {
        flex-basis: 100%;
        max-width: none;
      }
      .pad,
      .caption,
      .row,
      .expanded,
      .ref {
        padding: var(--sl-spacing-small);
      }
      .row {
        gap: var(--sl-spacing-x-small);
      }
      .tracker {
        grid-template-columns: minmax(0, 1fr) auto var(--target);
      }
      .row.project {
        display: grid;
        grid-template-columns: minmax(0, 1fr) var(--target);
      }
      .project button.plain {
        grid-column: 2;
        grid-row: 1 / 3;
      }
      .tools select.count {
        max-width: calc(100% - 8.5rem);
      }
      .tracker.caption,
      .tracker .wide {
        display: none;
      }
      .tracker .meta {
        display: inline;
      }
      /* One line for the name and one for its facts; the badge keeps only
         its count ("0 of 44") and the sentence stays for screen readers. */
      .tracker .grow a {
        min-width: 0;
        max-width: 100%;
      }
      .tracker .name,
      .tracker .sub {
        max-width: 100%;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .row .hook.summary .short {
        display: inline;
      }
      .row .hook.summary .long {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip-path: inset(50%);
        white-space: nowrap;
      }
      .row .name {
        font-size: var(--console-text-body);
      }
      sl-dialog::part(panel) {
        width: 100vw;
        max-width: none;
        height: 100dvh;
        max-height: none;
        border-radius: 0;
      }
      sl-dialog::part(body) {
        flex: 1;
      }
    }
  `,
  pageFrameStyles,
];

/** The key today's Trackers page uses for List or Cards. */
const TRACKER_VIEW_KEY = 'preloop.trackers.view_mode';

@customElement('tracker-work-line')
export class TrackerWorkLine extends LitElement {
  static styles = styles;
  @property({ attribute: false }) body?: TemplateResult;
  render(): unknown {
    return this.body;
  }
}

const pages = {
  trackers: [
    'Trackers',
    'Connections that supply issues and events.',
    'Connect a tracker',
    'Connections',
  ],
  tracker: ['Tracker', '', 'Sync now', 'Projects'],
  issue: ['Issue', '', 'Run triage', 'Details'],
  similar: [
    'Similar issues',
    'Confirm which reports describe the same problem.',
    'Compare issues',
    'Possible duplicates',
  ],
  compliance: [
    'Issue compliance',
    'Compare issues with a selected requirement.',
    'Check issues',
    'Acceptance criteria',
  ],
  dependencies: [
    'Issue dependencies',
    'Check which issue blocks another.',
    'Scan issues',
    'Proposed links',
  ],
};

function chip(value: string, text?: string): TemplateResult {
  const key = value.toLowerCase();
  const label = text ?? value.charAt(0).toUpperCase() + key.slice(1);
  if (['verified', 'succeeded', 'confirmed', 'passed'].includes(key))
    return html`<sl-badge
      class=${text ? 'chip hook' : 'chip'}
      pill
      variant="success"
      >${label}</sl-badge
    >`;
  if (['manual', 'denied', 'needs review', 'disconnected'].includes(key))
    return html`<sl-badge
      class=${text ? 'chip hook' : 'chip'}
      pill
      variant="warning"
      >${label}</sl-badge
    >`;
  if (key === 'failed')
    return html`<sl-badge
      class=${text ? 'chip hook' : 'chip'}
      pill
      variant="danger"
      >${label}</sl-badge
    >`;
  return html`<sl-badge
    class=${text ? 'chip hook' : 'chip'}
    pill
    variant="neutral"
    >${label}</sl-badge
  >`;
}

/**
 * One badge for a tracker's hooks. All verified is green, none verified on a
 * tracker with repositories is amber, a partial count stays neutral. On a
 * phone the badge drops its words and keeps "0 of 44"; the full sentence
 * stays the accessible name.
 */
function hookSummary(row: WorkItem): TemplateResult {
  const projects = Number(row.projects) || 0;
  const label = !projects
    ? 'Hooks: no projects'
    : row.verified == null
      ? 'Hooks: count unavailable'
      : `Hooks: ${row.verified} of ${projects} verified`;
  const short = !projects
    ? 'No projects'
    : row.verified == null
      ? 'Unknown'
      : `${row.verified} of ${projects}`;
  const variant =
    row.state === 'disconnected' || row.state === 'manual'
      ? 'warning'
      : projects && row.verified === projects
        ? 'success'
        : projects && row.verified === 0
          ? 'warning'
          : 'neutral';
  return html`<span class="hook summary" data-state=${row.state} title=${label}>
    ${statusBadge(
      html`<span class="long">${label}</span
        ><span class="short" aria-hidden="true">${short}</span>`,
      variant
    )}
  </span>`;
}

/** "Open projects" leads to the tracker's repositories, unconfirmed first. */
function projectsHref(id: string): string {
  return root + '/' + id + '?sort=attention';
}

// The router replaces the leaf when the tab changes. Carry only the intended
// destination within the current session, never focus after a scope change.
const tabDestinations = new WeakMap<ConsoleReadCache, string>();

function needsReconnect(row?: WorkItem): boolean {
  return (
    !!row &&
    (row.state === 'disconnected' ||
      row.token_expiry_status === 'expired' ||
      (row.is_valid === false && !!row.last_validation) ||
      [
        'disconnected',
        'reconnect_required',
        'site_required',
        'workspace_required',
      ].includes(row.authorization_state || ''))
  );
}

function connectionStatus(row: WorkItem): string {
  return [
    row.authorization_state &&
      authorizationStatus(row.authorization_state).text,
    validationStatus({ ...row, is_valid: !!row.is_valid }, true).text,
    row.token_expiry_status === 'expired' && 'Token expired',
  ]
    .filter(Boolean)
    .join(' · ');
}

function time(value?: string): unknown {
  return value
    ? html`<time title=${formatLocalDateTime(value)}
        >${formatRelativeTime(value)}</time
      >`
    : 'Not yet';
}

/** Name a tracker once: "GitHub · GitHub - example" repeats the provider. */
export function trackerName(provider: string, name: string): string {
  if (!name || name === provider) return provider;
  // "Bitbucket - example" under "Bitbucket Cloud" already names it.
  const word = provider.split(' ')[0]!.toLowerCase();
  return name.toLowerCase().startsWith(word) ? name : provider + ' · ' + name;
}
function textInput(e: Event): string {
  return (e.target as HTMLInputElement).value;
}
function selectable(items: Record<string, string>, value: string): unknown {
  return Object.entries(items).map(
    ([v, label]) =>
      html`<option value=${v} ?selected=${v === value}>${label}</option>`
  );
}

interface HookPreview {
  tracker_id: string;
  tracker_type: string;
  name: string;
  matched: number;
  continuation: string | null;
}

interface HookBatch {
  checked: number;
  outcomes: Record<string, number>;
  remaining: number;
  continuation: string | null;
  failed: boolean;
  changed?: boolean;
}

const hookOutcomes: Record<string, string> = {
  registered: 'registered, waiting for an event',
  provider: 'provider-managed',
  manual: 'need manual setup',
  denied: 'refused',
  pending: 'still unconfirmed',
};

const changedHooks =
  'The scope changed or confirmation expired. Review missing hooks again.';
const unknownHooks =
  'The last batch has an unknown result. Check the provider before trying again.';

@customElement('tracker-work')
export class TrackerWork extends LitElement {
  static styles = styles;
  @property() page: WorkPage = 'trackers';
  @property() tracker = '';
  @property() issue = '';
  private readonly params = new URLSearchParams(location.search);
  @state() private tab = this.params.get('tab') || 'projects';
  @state() private project =
    this.params.get('projects') || this.params.get('project') || '';
  @state() private status = this.params.get('status') || '';
  @state() private search = this.params.get('search') || '';
  @state() private sort = this.params.get('sort') || '';
  @state() private provider = this.params.get('provider') || '';
  @state() private since = this.params.get('since') || '';
  @state() private outcome = this.params.get('resolution') || 'unresolved';
  @state() private score = this.params.get('threshold') || '';
  /** A link such as "Open projects" carries its sort: show it, not hide it. */
  @state() private filters = !!(
    this.params.get('sort') || this.params.get('status')
  );
  /** List or cards for Trackers, remembered like today's Trackers page. */
  @state() private cards = loadViewMode(TRACKER_VIEW_KEY) === 'cards';
  @state() private prompt = '';
  @state() private prompts: CompliancePromptMetadata[] = [];
  @state() private detail?: WorkItem;
  @state() private error = '';
  @state() private notice = '';
  @state() private denied = false;
  /** The tracker does not exist for this account: retrying cannot help. */
  @state() private missing = false;
  @state() private expanded = '';
  @state() private busy = false;
  @state() private grant?: BitbucketConnectionStatus | JiraConnectionStatus;
  @state() private grantFailed = false;
  @state() private manual?: { url: string; events: string[]; secret?: string };
  @state() private triagePreview?: PresetPreview | null;
  private sampleRequest?: AbortController;
  @state() private policy = '';
  @state() private binding = '';
  @state() private selected = new Set<string>();
  @state() private dialog = '';
  @state() private review: WorkItem[] = [];
  @state() private target?: WorkItem;
  @state() private resolution = 'merge';
  @state() private survivor = '';
  @state() private dialogError = '';
  @state() private projectSearch = '';
  private cache?: ConsoleReadCache;
  private pager?: ConsolePager<WorkItem>;
  private choices?: ConsolePager<WorkItem>;
  private sources?: ConsolePager<WorkItem>;
  private timer?: number;
  private lifetime = new AbortController();
  private unsubscribe?: () => void;
  private stopEntry?: () => void;
  private restoreAnchor = false;
  private headingAnnounced = false;
  private get anchorKey(): string {
    return [this.tracker, this.listing, this.project].join('/');
  }
  private get windowed(): ConsoleWindowedList<WorkItem> | null {
    return this.renderRoot.querySelector('section console-windowed-list');
  }
  protected updated(): void {
    if (!this.isConnected) return;
    if (!this.headingAnnounced && this.renderRoot.querySelector('header h1')) {
      // The frame moves focus to the title on a full load or a page change.
      this.headingAnnounced = true;
      this.dispatchEvent(
        new CustomEvent('console-view-heading-ready', {
          bubbles: true,
          composed: true,
        })
      );
    }
    if (this.page === 'tracker') {
      document.title = pageTitle(
        this.missing
          ? 'Tracker not found'
          : this.denied || (this.error && !this.detail)
            ? 'Tracker unavailable'
            : this.detail?.name || 'Tracker'
      );
      if (this.cache && this.active && tabDestinations.has(this.cache)) {
        const destination = tabDestinations.get(this.cache);
        tabDestinations.delete(this.cache);
        if (destination === location.href)
          this.renderRoot
            .querySelector<HTMLElement>('[role=tab][aria-selected=true]')
            ?.focus({ preventScroll: true });
      }
    }
    if (
      !this.restoreAnchor ||
      !this.cache ||
      !this.pager?.ready ||
      !this.windowed
    )
      return;
    this.restoreAnchor = false;
    const saved = anchors.get(this.cache)?.get(this.anchorKey);
    if (saved) void this.windowed.restore(saved);
  }
  private get analysis(): boolean {
    return ['similar', 'dependencies', 'compliance'].includes(this.page);
  }
  private get editable(): boolean {
    return can('edit_issues');
  }
  private get path(): string {
    return root + '/' + this.tracker;
  }
  private get listing(): string {
    return this.page === 'tracker' ? this.tab : this.page;
  }
  private get rows(): WorkItem[] {
    return this.pager?.rows ?? [];
  }
  private get picked(): WorkItem[] {
    return this.rows.filter((r) => this.selected.has(r.id));
  }
  private get projects(): WorkItem[] {
    return this.choices?.rows ?? [];
  }
  private get projectName(): string {
    if (!this.project) return 'Choose project';
    if (this.project.includes(','))
      return this.project.split(',').length + ' projects';
    return (
      this.projects.find((p) => p.id.startsWith(this.project))?.name ||
      this.rows[0]?.project ||
      'Choose project'
    );
  }
  private get active(): boolean {
    return (
      !!this.cache && !this.cache.disposed && !this.lifetime.signal.aborted
    );
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.restoreAnchor = isHistoryTraversal();
    this.stopEntry = enterConsolePage(this);
    this.addEventListener('connection-closed', this.refresh);
    this.lifetime = new AbortController();
    void consoleSessionReady().then((session) => {
      if (!session?.enabled || !this.isConnected) return;
      if (this.page === 'trackers' && this.params.has('view')) {
        const mode = this.params.get('view');
        if (mode === 'list' || mode === 'cards') this.cards = mode === 'cards';
      }
      this.cache = session.cache;
      this.requestUpdate();
      this.unsubscribe = this.cache.onDispose(() => {
        this.detail = undefined;
        this.grant = this.manual = undefined;
        this.review = [];
        this.dialog = '';
        this.denied = true;
        this.release();
      });
      this.denied =
        !can(this.analysis || this.issue ? 'view_issues' : 'view_trackers') ||
        (this.page === 'tracker' &&
          this.tab === 'issues' &&
          !can('view_issues'));
      if (this.denied) return;
      if (this.tracker) this.loadDetail();
      if (
        this.page === 'tracker' &&
        ['issues', 'pull-requests'].includes(this.tab)
      ) {
        try {
          const key = 'preloop.tracker.project.' + this.tracker;
          if (this.project) sessionStorage.setItem(key, this.project);
          else this.project = sessionStorage.getItem(key) || '';
        } catch {
          /* Project memory is optional. */
        }
      }
      if (
        this.page === 'tracker' &&
        !['issues', 'projects', 'pull-requests', 'connection'].includes(
          this.tab
        )
      )
        this.tab = 'projects';
      if (this.analysis || ['issues', 'pull-requests'].includes(this.tab))
        this.loadProjects();
      if (this.page === 'compliance') void this.requirements();
      else this.load();
    });
  }
  disconnectedCallback(): void {
    this.stopEntry?.();
    const saved = this.windowed?.anchor();
    if (this.active && this.cache && saved) {
      const entries = anchors.get(this.cache) ?? new Map<string, ListAnchor>();
      entries.set(this.anchorKey, saved);
      if (entries.size > 32) entries.delete(entries.keys().next().value!);
      anchors.set(this.cache, entries);
    }
    this.removeEventListener('connection-closed', this.refresh);
    this.unsubscribe?.();
    this.release();
    super.disconnectedCallback();
  }
  private release(): void {
    this.sampleRequest?.abort();
    this.triagePreview = undefined;
    this.lifetime.abort();
    window.clearTimeout(this.timer);
    this.pager?.disconnect();
    this.sources?.disconnect();
    this.choices?.disconnect();
  }
  private loadDetail(): void {
    if (!this.cache || !this.active) return;
    this.error = '';
    this.missing = false;
    const result = readDetail(
      this.cache,
      this.tracker,
      this.issue,
      this.lifetime.signal
    );
    this.detail = result.hit?.value;
    void result.refresh.then(
      (value) => {
        if (!this.active) return;
        this.detail = value;
        if (this.tab === 'connection' && value.auth_type === 'managed_oauth')
          void this.loadGrant(value);
      },
      (error) => {
        if (!this.active) return;
        const code = readStatus(error);
        if (code === 401 || code === 403 || code === 404 || code === 422) {
          this.detail = undefined;
          this.grant = this.manual = undefined;
          this.denied = code === 401 || code === 403;
          this.missing = !this.issue && (code === 404 || code === 422);
        }
        this.error = this.issue
          ? 'Issue unavailable on this tracker.'
          : 'Tracker unavailable.';
      }
    );
  }
  private async loadGrant(row: WorkItem): Promise<void> {
    this.grantFailed = false;
    try {
      const grant = await (row.tracker_type === 'jira'
        ? getJiraConnectionStatus(row.id)
        : getBitbucketConnectionStatus(row.id));
      if (this.active && this.detail?.id === row.id) this.grant = grant;
    } catch {
      this.grant = undefined;
      this.grantFailed = true;
    }
  }

  private connectionFacts(row: WorkItem): unknown {
    if (row.auth_type !== 'managed_oauth') {
      return html`${row.token_expires_at ? html`<p>Token expiry · ${row.token_expires_at} ${chip(row.token_expiry_status || 'Unknown')}</p>` : nothing}
      ${
        row.tracker_type === 'jira' && can('manage_trackers')
          ? html`<button
                @click=${() =>
                  this.run(async () => {
                    if (this.manual) {
                      this.manual = undefined;
                      return;
                    }
                    const result = await workRequest<{
                      jira_manual_webhook?: TrackerWork['manual'];
                    }>('/trackers/' + row.id);
                    if (!this.active) return;
                    this.manual = result.jira_manual_webhook;
                    if (!this.manual)
                      this.notice = 'No manual webhook setup is required.';
                  })}
              >
                ${this.manual ? 'Hide setup' : 'Show Jira webhook setup'}
              </button>
              ${
                this.manual
                  ? html`<p>
                        In Jira admin, open System → WebHooks. Create a webhook
                        with this callback, signing secret and events.
                      </p>
                      <code>${this.manual.url}</code>
                      ${
                        this.manual.secret
                          ? html`<button
                              @click=${() =>
                                this.run(async () => {
                                  if (
                                    !this.manual?.secret ||
                                    !can('manage_trackers')
                                  )
                                    return;
                                  try {
                                    await navigator.clipboard.writeText(
                                      this.manual.secret
                                    );
                                    if (this.active)
                                      this.notice = 'Signing secret copied.';
                                  } catch {
                                    if (this.active)
                                      this.notice =
                                        'Could not copy the signing secret. Check clipboard access.';
                                  }
                                })}
                            >
                              Copy signing secret
                            </button>`
                          : nothing
                      }
                      <p>${this.manual.events.join(', ')}</p>`
                  : nothing
              }`
          : nothing
      }`;
    }
    const grant = this.grant;
    if (this.grantFailed)
      return html`<p role="alert">
        Managed sign-in details are unavailable.
        <button @click=${() => this.loadGrant(row)}>Retry</button>
      </p>`;
    if (!grant) return html`<span class="stroke"></span>`;
    const actor =
      'capabilities' in grant
        ? grant.actor?.display_name || grant.actor?.nickname
        : grant.actor?.name;
    return html`<p>
        ${chip(grant.state)} ${actor} ·
        ${'capabilities' in grant ? [grant.workspace, grant.repository].filter(Boolean).join('/') : grant.site_name || grant.site_url}
      </p>
      <p>Access expires · ${grant.expires_at || 'Unknown'}</p>
      <p>${grant.granted_scopes?.join(', ')}</p>
      ${'capabilities' in grant ? Object.entries(grant.capabilities || {}).map(([key, value]) => html`<div>${key.replace(/_/g, ' ')} · ${value === true ? 'Granted' : value === false ? 'Refused' : 'Cannot tell yet'}</div>`) : nothing}
      ${grant.reconnect_reason ? html`<p>${grant.reconnect_reason}</p>` : nothing}`;
  }
  private async requirements(): Promise<void> {
    try {
      const read = this.cache!.read(
        { resource: 'work.prompts' },
        (signal) =>
          workRequest<CompliancePromptMetadata[]>('/work/requirements', signal),
        this.lifetime.signal
      );
      this.prompts = read.hit?.value ?? (await read.refresh);
      if (!this.active) return;
      this.prompt = this.params.get('prompt') || this.prompts[0]?.id || '';
      void read.refresh.then(
        (p) => {
          if (this.active) this.prompts = p;
        },
        () => {}
      );
    } catch {
      this.notice =
        'Requirements are unavailable. You can still read synced issues.';
    }
    this.load();
  }
  private loadProjects(): void {
    if (!this.cache || !this.active) return;
    this.choices?.disconnect();
    this.choices = inventory(
      this.cache,
      'trackers',
      {
        projects: 'true',
        search: this.projectSearch,
        preferred: this.project.split(',')[0],
        ...(this.tracker ? { tracker_id: this.tracker } : {}),
      },
      () => {
        this.requestUpdate();
        if (
          this.choices?.ready &&
          !this.project &&
          this.projects.length &&
          !this.projectSearch
        ) {
          this.project = (
            this.projects.find((p) => Number(p.open_issues) > 0) ||
            this.projects[0]
          ).id;
          this.change();
        }
      }
    );
    const choices = this.choices;
    void choices.refresh().then(() => {
      if (
        !this.active ||
        choices !== this.choices ||
        this.listing !== 'pull-requests' ||
        !this.project ||
        this.projectSearch ||
        this.pager ||
        choices.pageFailed
      )
        return;
      if (!this.projects.some((p) => p.id === this.project)) {
        this.notice = 'Choose an accessible repository on this tracker.';
        this.project = '';
      } else this.load();
    });
  }
  private load(): void {
    if (
      !this.active ||
      !this.cache ||
      this.issue ||
      this.listing === 'connection'
    )
      return;
    this.pager?.disconnect();
    this.selected = new Set();
    this.expanded = '';
    const kind = this.listing;
    if (
      ((this.analysis || kind === 'pull-requests' || kind === 'issues') &&
        !this.project) ||
      (kind === 'pull-requests' &&
        !this.projects.some((p) => p.id === this.project))
    ) {
      this.pager = undefined;
      return;
    }
    if (kind === 'pull-requests') {
      this.loadPulls();
      return;
    }
    const trackers = ['trackers', 'projects'].includes(kind);
    const filters: Record<string, string> = {
      search: this.search,
      state: this.status,
      sort:
        this.sort ||
        (trackers || this.listing === 'projects' ? 'name' : '-updated'),
    };
    if (this.tracker) filters.tracker_id = this.tracker;
    if (kind === 'projects') filters.projects = 'true';
    if (this.provider) filters.provider = this.provider;
    if (this.since) filters.since = this.since;
    if (!trackers) {
      filters.kind = kind;
      filters.project_id = this.project;
      if (this.prompt) filters.prompt = this.prompt;
      if (this.score) filters.score = this.score;
      if (this.page === 'similar') filters.resolution = this.outcome;
    }
    this.pager = inventory(
      this.cache,
      trackers ? 'trackers' : 'issues',
      filters,
      () => this.requestUpdate()
    );
    void this.pager.refresh();
  }
  private loadPulls(): void {
    const project = this.project;
    let total: number | undefined;
    const first = listProjectPullRequests(project, {
      state: 'open',
      page: 1,
      limit: 50,
    });
    this.pager = new ConsolePager<WorkItem>(
      this.cache!,
      { resource: 'work.pulls', filters: { project } },
      {
        page: async (cursor, limit) => {
          const page = Number(cursor || 1);
          const result = await (page === 1
            ? first
            : listProjectPullRequests(project, { state: 'open', page, limit }));
          if (!result.supported) throw Error('Unsupported provider');
          total = result.total ?? undefined;
          return {
            items: result.items.map(
              (row) =>
                ({
                  ...row,
                  id: String(row.number),
                  project_id: project,
                  external_url: row.url,
                }) as unknown as WorkItem
            ),
            nextCursor: result.has_more ? String(page + 1) : null,
          };
        },
        count: async () => {
          const result = await first;
          total = result.total ?? undefined;
          return { matched: total ?? -1, total: total ?? -1 };
        },
      },
      () => this.requestUpdate()
    );
    void this.pager.refresh();
  }
  private refresh(): void {
    if (!this.cache || !this.active) return;
    invalidateWork(this.cache);
    if (this.tracker) this.loadDetail();
    this.load();
  }
  private change(search?: string): void {
    window.clearTimeout(this.timer);
    if (search !== undefined) {
      this.search = search;
      this.timer = window.setTimeout(() => this.change(), 200);
      return;
    }
    if (this.tracker && this.project) {
      try {
        sessionStorage.setItem(
          'preloop.tracker.project.' + this.tracker,
          this.project
        );
      } catch {
        /* Project memory is optional. */
      }
    }
    const url = new URL(location.href);
    const filters = {
      projects: this.analysis ? this.project : '',
      project: this.analysis ? '' : this.project,
      status: this.status,
      search: this.search,
      sort: this.sort,
      provider: this.provider,
      since: this.since,
      prompt: this.prompt,
      threshold: this.score,
      resolution: this.page === 'similar' ? this.outcome : '',
    };
    for (const [key, value] of Object.entries(filters))
      value ? url.searchParams.set(key, value) : url.searchParams.delete(key);
    history.replaceState(history.state, '', url);
    this.load();
  }
  private warm(tracker: string, issue = ''): void {
    if (!this.cache || !this.active) return;
    void readDetail(
      this.cache,
      tracker,
      issue,
      this.lifetime.signal
    ).refresh.catch(() => {});
  }
  private async run(task: () => Promise<void>): Promise<void> {
    if (this.busy || !this.active) return;
    this.busy = true;
    this.notice = '';
    this.dialogError = '';
    try {
      await task();
    } catch (error) {
      if (!this.active) return;
      const code = readStatus(error);
      const message =
        code === 403
          ? 'You do not have permission for this action.'
          : code === 409
            ? 'The issue changed or the tracker declined the change. Review again.'
            : code === 422
              ? 'Check the project, model and selected issues.'
              : 'Could not confirm the update. Refresh.';
      if (this.dialog) this.dialogError = message;
      else this.notice = message;
    } finally {
      this.busy = false;
    }
  }
  private async disconnect(id: string): Promise<void> {
    if (!can('delete_trackers')) return;
    if (!can('view_flows')) {
      this.notice = 'Ask an admin to review the affected flows.';
      return;
    }
    const tracker = await readDetail(this.cache!, id, '', this.lifetime.signal)
      .refresh;
    if (!this.active) return;
    if (!tracker.flows) {
      this.notice =
        'Ask a member with access to flows to check the impact before disconnecting.';
      return;
    }
    if (
      !(await confirmDialog({
        signal: this.lifetime.signal,
        title: 'Disconnect ' + tracker.name + '?',
        message: 'These flows will stop receiving tracker events.',
        detail:
          (tracker.flows.map((f) => f.name).join(', ') ||
            'No flows use this tracker.') + ` ${WEBHOOKS_REMOVED}`,
        confirmLabel: 'Disconnect',
        variant: 'danger',
      }))
    )
      return;
    if (!this.active || !can('delete_trackers') || !can('view_flows')) return;
    await deleteTracker(id);
    if (!this.active) return;
    invalidateWork(this.cache!);
    const result = await workRequest<{ matched: number }>(
      '/work/trackers?tracker_id=' + id + '&count=true'
    );
    if (!this.active) return;
    if (result.matched !== 0) throw Error('Still present');
    if (this.tracker) Router.go(root);
    else {
      this.notice = 'Tracker disconnected.';
      this.load();
    }
  }
  private async hooks(row: WorkItem): Promise<void> {
    const result = await workRequest<{ subscription: string }>(
      '/work/trackers/' + row.tracker_id + '/hooks/' + row.id,
      undefined,
      {}
    );
    if (!this.active) return;
    this.notice = hookLabel({
      ...row,
      state: result.subscription,
      subscription: result.subscription,
    });
    this.refresh();
  }
  private confirming = false;

  /** Keep consent with the original page, session and tracker through every await. */
  private onTracker(id: string, signal: AbortSignal): boolean {
    return (
      this.active &&
      !signal.aborted &&
      this.isConnected &&
      this.tracker === id &&
      this.detail?.id === id &&
      can('view_trackers') &&
      !this.denied
    );
  }

  private canRegisterHooks(): boolean {
    return (
      can('view_trackers') &&
      can('edit_trackers') &&
      !needsReconnect(this.detail)
    );
  }

  /** Keep the trigger focusable until the dialog closes, including on Escape. */
  private async confirmMissing(
    row: WorkItem,
    trigger: HTMLElement
  ): Promise<void> {
    const { signal } = this.lifetime;
    const id = row.id;
    if (
      this.busy ||
      this.confirming ||
      !this.onTracker(id, signal) ||
      !this.canRegisterHooks()
    )
      return;
    this.confirming = true;
    this.notice = 'Counting missing hooks…';
    try {
      const preview = await workRequest<HookPreview>(
        '/work/trackers?tracker_id=' +
          encodeURIComponent(id) +
          '&projects=true&state=pending&count=true&hook_preview=true',
        signal
      );
      if (!this.onTracker(id, signal)) return;
      this.notice = '';
      if (!this.canRegisterHooks()) return;
      const { matched, continuation } = preview;
      if (
        preview.tracker_id !== id ||
        preview.tracker_type !== row.tracker_type ||
        preview.name !== row.name ||
        !Number.isSafeInteger(matched) ||
        matched < 0 ||
        (matched > 0 && !continuation)
      ) {
        this.notice = changedHooks;
        this.refresh();
        return;
      }
      if (!matched || !continuation) {
        this.notice =
          'No repository is missing a hook registration. Registered hooks are verified when their first event arrives.';
        return;
      }
      const provider = providers[row.tracker_type] || 'the provider';
      const confirmed = await confirmDialog({
        signal,
        returnFocusOnCancel: trigger,
        consoleForm: true,
        title:
          'Register ' +
          matched +
          (matched === 1 ? ' missing hook?' : ' missing hooks?'),
        message: `${trackerName(provider, preview.name)}\nPreloop will try to register one hook per repository with no registration on record, across all pages.`,
        detail:
          'Verified, registered, provider-managed, manual and refused hooks are not changed. Only a later event verifies delivery.',
        confirmLabel: 'Try to register hooks',
      });
      if (confirmed && this.onTracker(id, signal))
        await this.run(() =>
          this.checkMissing(id, matched, continuation, signal)
        );
    } catch (error) {
      if (this.onTracker(id, signal))
        this.notice =
          readStatus(error) === 409
            ? changedHooks
            : 'Could not count missing hooks. Refresh.';
    } finally {
      this.confirming = false;
    }
  }

  /** Only a successful batch may authorize the next request. Never retry a write. */
  private async checkMissing(
    id: string,
    missing: number,
    continuation: string,
    signal: AbortSignal
  ): Promise<void> {
    const outcomes: Record<string, number> = {};
    let checked = 0;
    let stopped = '';
    while (checked < missing) {
      if (!this.onTracker(id, signal)) return;
      if (!this.canRegisterHooks()) {
        stopped = 'Check your connection and permission to edit this tracker.';
        break;
      }
      this.notice = `Trying to register hooks… ${checked} of ${missing}`;
      let batch: HookBatch;
      try {
        batch = await workRequest(
          '/work/trackers/' + encodeURIComponent(id) + '/hooks',
          signal,
          { continuation }
        );
      } catch (error) {
        const status = readStatus(error);
        stopped =
          status === 409 || status === 404
            ? changedHooks
            : status === 403
              ? 'You no longer have permission to edit this tracker.'
              : unknownHooks;
        break;
      }
      if (!this.onTracker(id, signal)) return;
      if (
        !Number.isInteger(batch?.checked) ||
        batch.checked < 0 ||
        batch.checked > 10 ||
        batch.remaining < 0 ||
        checked + batch.checked + batch.remaining !== missing ||
        !batch.outcomes ||
        typeof batch.failed !== 'boolean' ||
        Object.entries(batch.outcomes).some(
          ([state, n]) =>
            typeof hookOutcomes[state] !== 'string' ||
            !Number.isInteger(n) ||
            n < 0
        ) ||
        Object.values(batch.outcomes).reduce((sum, n) => sum + n, 0) !==
          batch.checked
      ) {
        stopped = unknownHooks;
        break;
      }
      checked += batch.checked;
      for (const [state, n] of Object.entries(batch.outcomes))
        outcomes[state] = (outcomes[state] || 0) + n;
      if (batch.failed) {
        stopped = batch.changed ? changedHooks : unknownHooks;
        break;
      }
      if (!batch.remaining) break;
      if (
        !batch.checked ||
        !batch.continuation ||
        batch.continuation === continuation
      ) {
        stopped = unknownHooks;
        break;
      }
      continuation = batch.continuation;
    }
    if (!this.onTracker(id, signal)) return;
    const parts = Object.entries(outcomes)
      .filter(([, n]) => n)
      .map(([state, n]) => n + ' ' + hookOutcomes[state]);
    this.notice =
      (stopped
        ? `Stopped after ${checked} of ${missing}. ${stopped}`
        : `Checked ${checked} of ${missing}.`) +
      (parts.length ? ' ' + parts.join(', ') + '.' : '') +
      ' Hooks are verified when their first event arrives.';
    this.refresh();
  }
  private edit(id: string): void {
    Router.go(
      root +
        '?dialog=connect&edit=' +
        id +
        (this.tracker && this.project
          ? '&project=' + encodeURIComponent(this.project)
          : '') +
        '&returnTo=' +
        encodeURIComponent(location.pathname + location.search + location.hash)
    );
  }
  private presets(rows: WorkItem[], implement = false): void {
    if (!can('execute_flows') || !rows.length) return;
    const targets = rows.map((row) => ({
      kind: 'issue' as const,
      issue_id: row.issue_id || row.id,
    }));
    void openRunPresetDialog({
      trackers: rows.map((row) => row.tracker_id || this.tracker),
      presetSlug: implement
        ? 'automated-issue-implementation'
        : 'issue-triage-assistant',
      ...(rows.length === 1 ? { target: targets[0] } : { targets }),
      issueKey: rows.length === 1 ? rows[0].key : rows.length + ' issues',
      role: implement ? 'implementer' : 'triage',
    });
  }

  private openSources(): void {
    this.review = [];
    this.dialogError = '';
    this.dialog = 'sources';
    this.sources?.disconnect();
    this.sources = inventory(
      this.cache!,
      'issues',
      {
        kind: 'issues',
        project_id: this.project,
        state: this.status,
        search: this.search,
        sort: '-updated',
      },
      () => this.requestUpdate()
    );
    void this.sources.refresh();
  }
  private closeDialog(): void {
    this.dialog = '';
    this.expanded = '';
    this.review = [];
    this.target = undefined;
    this.dialogError = '';
    this.sources?.disconnect();
  }
  private async evidence(row: WorkItem): Promise<void> {
    if (this.expanded === row.id) {
      this.expanded = '';
      return;
    }
    this.expanded = row.id;
    this.review = [];
    const result = await Promise.all(
      [row.issue_id, ...(row.other_id ? [row.other_id] : [])].map(
        (id) =>
          readDetail(this.cache!, row.tracker_id, id, this.lifetime.signal)
            .refresh
      )
    );
    if (this.active && this.expanded === row.id)
      this.review = result.map((item) => ({ ...item }));
  }
  private async checkSources(): Promise<void> {
    const selected = this.review;
    if (
      !selected.length ||
      (this.page !== 'compliance' && selected.length < 2)
    ) {
      this.dialogError = 'Choose issues in this project.';
      return;
    }
    if (
      this.page !== 'compliance' &&
      new Set(selected.map((item) => item.project_id)).size !== 1
    ) {
      this.dialogError = 'Choose issues from one project.';
      return;
    }
    if (this.page === 'similar' && selected.length !== 2) {
      this.dialogError = 'Choose exactly two issues.';
      return;
    }
    try {
      if (this.page === 'similar') {
        await workRequest(
          '/issue-duplicates/check?issue1_id=' +
            selected[0].id +
            '&issue2_id=' +
            selected[1].id
        );
      } else if (this.page === 'compliance') {
        for (const row of selected) {
          if (!this.active) return;
          await getIssueCompliance(row.id, this.prompt);
        }
      } else {
        await workRequest('/issue-dependencies/detect', undefined, {
          issue_ids: selected.map((r) => r.id),
        });
      }
      this.closeDialog();
      this.refresh();
      this.notice = 'Check finished. Review the results below.';
    } catch {
      this.dialogError =
        'The check is unavailable. Check the default model and your access, then retry.';
    }
  }
  private async suggest(row: WorkItem): Promise<void> {
    if (
      !(await confirmDialog({
        title: 'Suggest changes?',
        message:
          'Checking ' +
          row.key +
          ' and suggesting wording may incur a model charge.',
        confirmLabel: 'Suggest changes',
        variant: 'primary',
      })) ||
      !this.active
    )
      return;
    const suggestion = await getComplianceImprovementSuggestion(
      row.issue_id,
      this.prompt
    );
    if (!this.active || this.expanded !== row.id) return;
    this.target = {
      ...this.review[0],
      title: suggestion.title,
      description: suggestion.description,
    };
    this.dialog = 'wording';
  }
  private async suggestResolution(): Promise<void> {
    const [first, second] = this.review;
    const action = this.resolution;
    if (
      !(await confirmDialog({
        title: 'Suggest wording?',
        message:
          'Checking ' +
          first.key +
          ' and ' +
          second.key +
          ' may incur a model charge.',
        confirmLabel: 'Suggest wording',
        variant: 'primary',
      })) ||
      !this.active
    )
      return;
    const result = await workRequest<Record<string, string>>(
      '/ai-suggestion',
      undefined,
      {
        issue1_id: first.id,
        issue2_id: second.id,
        resolution: action === 'merge' ? 'merged' : 'deconflicted',
      }
    );
    if (
      !this.active ||
      this.dialog !== 'resolve' ||
      this.resolution !== action ||
      this.review[0] !== first
    )
      return;
    if (action === 'merge' && this.target && result.merged_title) {
      this.target = {
        ...this.target,
        title: result.merged_title,
        description: result.merged_description ?? this.target.description,
      };
    } else if (action === 'deconflict') {
      this.review = this.review.map((item, i) => ({
        ...item,
        title: result['deconflicted_title' + (i + 1)] || item.title,
        description:
          result['deconflicted_description' + (i + 1)] ?? item.description,
      }));
    }
  }

  private mergeText(): void {
    const [keep, other] =
      this.review[0].id === this.survivor
        ? this.review
        : [this.review[1], this.review[0]];
    this.target = {
      ...keep,
      description: [keep.description, other.description]
        .filter(Boolean)
        .join('\n\n'),
    };
  }
  private beginResolution(action: string): void {
    this.resolution = action;
    this.survivor = this.review[0].id;
    this.mergeText();
    this.dialog = 'resolve';
  }
  private async submitReview(): Promise<void> {
    const [first, second] = this.review;
    if (this.dialog === 'wording' && this.target) {
      const { title, description } = this.target;
      if (!title.trim()) {
        this.dialogError = 'Enter a title.';
        return;
      }
      if (
        !(await confirmDialog({
          title: 'Update ' + first.key + '?',
          message:
            'Saving replaces this issue’s text on the tracker. Rechecking it may incur a model charge.',
          confirmLabel: 'Update issue',
        })) ||
        !this.active
      )
        return;
      await workRequest(
        '/work/compliance/' + first.id,
        undefined,
        { revision: first.updated_at, title, description: description ?? '' },
        'PATCH'
      );
      this.closeDialog();
      this.notice = 'Update verified. Checking the new wording…';
      this.refresh();
      try {
        await getIssueCompliance(first.id, this.prompt);
        this.notice = 'Update verified and checked.';
        this.refresh();
      } catch {
        this.notice = 'Update verified. The new check is unavailable.';
      }
      return;
    }
    const action = this.resolution;
    const keep = first.id === this.survivor ? first : second;
    const other = keep === first ? second : first;
    const message =
      action === 'dismiss'
        ? 'Remove this pair from suggestions. Both issues stay open.'
        : action === 'deconflict'
          ? 'Replace the text of ' +
            first.key +
            ' and ' +
            second.key +
            ' on the tracker.'
          : 'Keep ' + keep.key + ' and close ' + other.key + ' on the tracker.';
    if (
      !(await confirmDialog({
        title:
          action === 'dismiss'
            ? 'Dismiss suggestion?'
            : 'Resolve these issues?',
        message,
        confirmLabel: action === 'dismiss' ? 'Dismiss' : 'Resolve',
      })) ||
      !this.active
    )
      return;
    const edit = (row: WorkItem) => {
      const text =
        action === 'merge' && row.id === keep.id ? this.target! : row;
      return {
        id: row.id,
        title: text.title,
        description: text.description || '',
        revision: row.updated_at,
      };
    };
    const result = await workRequest<{
      survivor?: string;
      statuses: Record<string, string>;
    }>('/work/resolve', undefined, {
      pair_id: this.expanded,
      action,
      survivor: this.survivor,
      first: edit(first),
      second: edit(second),
    });
    this.closeDialog();
    this.refresh();
    this.notice =
      action === 'dismiss'
        ? 'Suggestion dismissed.'
        : (result.survivor ? 'Kept ' + result.survivor + '. ' : '') +
          Object.entries(result.statuses)
            .map(([key, status]) => key + ' · ' + status)
            .join(', ');
  }
  private async addLinks(rows: WorkItem[]): Promise<void> {
    if (!rows.length || !this.editable) return;
    const detail = rows
      .map((row) => row.key + ' blocks ' + row.other_key)
      .join(' · ');
    if (
      !(await confirmDialog({
        title: 'Add links?',
        message:
          'Adding these links marks the named issues as blocked on the tracker.',
        detail,
        confirmLabel: 'Add links',
      })) ||
      !this.active
    )
      return;
    const failed = new Set<string>();
    for (const row of rows) {
      if (!this.active) return;
      this.notice = 'Checking ' + row.key + ' and ' + row.other_key + '…';
      try {
        const result = await workRequest<{ status: string }>(
          '/work/link',
          undefined,
          {
            source: row.issue_id,
            target: row.other_id,
            source_revision: row.updated_at,
            target_revision: row.other_updated_at,
          }
        );
        if (result.status !== 'confirmed') failed.add(row.id);
      } catch {
        failed.add(row.id);
      }
    }
    invalidateWork(this.cache!);
    this.selected = failed;
    await this.pager?.refresh();
    this.notice = failed.size
      ? String(failed.size) +
        ' links could not be confirmed. Check direction and current text. Retry selected links only.'
      : 'Links confirmed by the tracker.';
  }
  private editor(row: WorkItem): TemplateResult {
    return html`<label class="field"
        >${row.key} title<input
          maxlength="255"
          .value=${row.title}
          @input=${(e: Event) => (row.title = textInput(e))}
      /></label>
      <label class="field"
        >${row.key} description<textarea
          .value=${row.description || ''}
          @input=${(e: Event) => (row.description = textInput(e))}
        ></textarea>
      </label>`;
  }
  private renderDialog(): unknown {
    if (!this.dialog) return nothing;
    const sources = this.dialog === 'sources',
      wording = this.dialog === 'wording';
    const label = sources
      ? pages[this.page][2]
      : wording
        ? 'Update issue'
        : 'Review resolution';
    const submit = sources
      ? label
      : wording
        ? 'Update issue'
        : this.resolution === 'dismiss'
          ? 'Dismiss'
          : 'Resolve';
    return html`<sl-dialog
      open
      label=${label}
      @sl-request-close=${(event: Event) => {
        if (this.busy) event.preventDefault();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.closeDialog();
      }}
    >
      <div class="stack">
        ${
          sources
            ? html`<p>
                  ${this.projectName} · ${this.review.length} selected. This
                  check uses a model and may incur a charge.
                </p>
                ${this.sources?.pageFailed ? html`<button @click=${() => this.sources?.retry()}>Retry</button>` : nothing}
                <console-windowed-list
                  label="Source issues"
                  style="--console-list-height:42dvh"
                  .loading=${!this.sources?.ready}
                  .rows=${this.sources?.rows ?? []}
                  .present=${(row: WorkItem) =>
                    this.line(
                      row,
                      html`<label class="row"
                        ><input
                          type="checkbox"
                          .checked=${this.review.some((i) => i.id === row.id)}
                          @change=${(e: Event) => {
                            this.review = (e.target as HTMLInputElement).checked
                              ? [...this.review, row]
                              : this.review.filter((i) => i.id !== row.id);
                          }}
                        />${row.key} · ${row.title}</label
                      >`
                    )}
                  .more=${this.sources?.hasMore}
                  .fetching=${this.sources?.loading}
                  @load-more=${() => this.sources?.loadMore()}
                ></console-windowed-list>`
            : wording
              ? html`<h2>Current wording</h2>
                  <strong>${this.review[0].title}</strong>
                  <p class="text">${this.review[0].description}</p>
                  <h2>Proposed wording</h2>
                  ${this.editor(this.target!)}`
              : html`<label class="field"
                    >Resolution<select
                      @change=${(e: Event) => (this.resolution = textInput(e))}
                    >
                      ${selectable({ merge: 'Merge', close: 'Close one', deconflict: 'Edit both', dismiss: 'Keep separate' }, this.resolution)}
                    </select></label
                  >
                  ${
                    ['merge', 'close'].includes(this.resolution)
                      ? html`<label class="field"
                          >Surviving issue<select
                            @change=${(e: Event) => {
                              this.survivor = textInput(e);
                              this.mergeText();
                            }}
                          >
                            ${this.review.map((row) => html`<option value=${row.id} ?selected=${row.id === this.survivor}>${row.key} · ${row.title}</option>`)}
                          </select></label
                        >`
                      : nothing
                  }
                  ${this.resolution === 'merge' ? this.editor(this.target!) : this.resolution === 'deconflict' ? this.review.map((r) => this.editor(r)) : nothing}
                  ${['merge', 'deconflict'].includes(this.resolution) ? html`<button ?disabled=${this.busy} @click=${() => this.run(() => this.suggestResolution())}>Suggest wording</button>` : nothing}`
        }
        ${this.dialogError ? html`<p role="alert">${this.dialogError}</p>` : nothing}
      </div>
      <div slot="footer" class="actions">
        <button ?disabled=${this.busy} @click=${() => this.closeDialog()}>
          Cancel</button
        ><button
          class="primary"
          ?disabled=${this.busy}
          @click=${() => this.run(() => (sources ? this.checkSources() : this.submitReview()))}
        >
          ${this.busy ? 'Checking…' : submit}
        </button>
      </div>
    </sl-dialog>`;
  }
  private tabKey(event: KeyboardEvent): void {
    if (event.altKey || event.metaKey || event.ctrlKey) return;
    const tabs = Array.from(
      this.renderRoot.querySelectorAll<HTMLAnchorElement>('[role=tab]')
    );
    const index = tabs.indexOf(event.target as HTMLAnchorElement);
    if (index < 0) return;
    const target = {
      Home: 0,
      End: tabs.length - 1,
      ArrowLeft: (index + tabs.length - 1) % tabs.length,
      ArrowRight: (index + 1) % tabs.length,
    }[event.key];
    if (event.key === ' ') {
      event.preventDefault();
      tabs[index]!.click();
    } else if (target !== undefined) {
      event.preventDefault();
      tabs.forEach((tab, i) => {
        tab.tabIndex = i === target ? 0 : -1;
      });
      tabs[target]!.focus();
    }
  }

  private tabs(): TemplateResult {
    const links = this.analysis
      ? [
          ['Similar issues', issuePath('similar', this.project)],
          ['Compliance', issuePath('compliance', this.project)],
          ['Dependencies', issuePath('dependencies', this.project)],
        ]
      : this.issue
        ? [
            ['Details', location.pathname],
            ['Activity', location.pathname + '?tab=activity'],
          ]
        : this.tracker
          ? [
              ['Projects', this.path],
              ...(can('view_issues')
                ? [
                    [
                      'Issues',
                      this.path +
                        '?tab=issues' +
                        (this.project ? '&project=' + this.project : ''),
                    ],
                  ]
                : []),
              ...(this.detail?.tracker_type === 'jira'
                ? []
                : [
                    [
                      this.detail?.tracker_type === 'gitlab'
                        ? 'Merge requests'
                        : 'Pull requests',
                      this.path +
                        '?tab=pull-requests' +
                        (this.project ? '&project=' + this.project : ''),
                    ],
                  ]),
              ['Connection', this.path + '?tab=connection'],
            ]
          : [
              ['Flows', '/console/flows'],
              ['Proposals', '/console/flows/proposals'],
              ['Trackers', root],
              ['Runners', '/console/flows/runners'],
            ];
    const index = this.analysis
      ? ['similar', 'compliance', 'dependencies'].indexOf(this.page)
      : this.issue
        ? Number(this.tab === 'activity')
        : this.tracker
          ? links.findIndex(
              ([, href]) =>
                (new URL(href, location.origin).searchParams.get('tab') ||
                  'projects') === this.tab
            )
          : 2;
    if (this.page === 'tracker')
      return html`<nav
        class="page-tabs"
        role="tablist"
        aria-label="Tracker views"
        @keydown=${this.tabKey}
      >
        ${links.map(
          ([label, href], i) =>
            html`<a
              href=${href}
              role="tab"
              id=${i === index ? 'tracker-active-tab' : nothing}
              aria-controls="tracker-panel"
              aria-current=${i === index ? 'page' : 'false'}
              aria-selected=${i === index ? 'true' : 'false'}
              tabindex=${i === index ? 0 : -1}
              @click=${(event: MouseEvent) => {
                if (
                  !this.cache ||
                  event.metaKey ||
                  event.ctrlKey ||
                  event.shiftKey ||
                  event.altKey
                )
                  return;
                const link = event.currentTarget as HTMLAnchorElement;
                link.focus({ preventScroll: true });
                if (link.href !== location.href)
                  tabDestinations.set(this.cache, link.href);
              }}
              >${label}</a
            >`
        )}
      </nav>`;
    return html`<nav class="page-tabs" aria-label="Sections">
      ${links.map(([label, href], i) => html`<a href=${href} aria-current=${i === index ? 'page' : 'false'}>${label}</a>`)}
    </nav>`;
  }
  private actions(id: string): unknown {
    const onProjects = this.page === 'tracker' && this.listing === 'projects';
    return html`<div class="actions">
      ${can('edit_trackers') ? html`<button @click=${() => this.edit(id)}>Edit connection</button>` : nothing}
      ${onProjects ? nothing : html`<a class="btn" href=${projectsHref(id)}>Open projects</a>`}
      ${this.page === 'tracker' && !onProjects ? this.checkMissingButton() : nothing}
      ${can('delete_trackers') ? html`<button class="plain" ?disabled=${this.busy} @click=${() => this.run(() => this.disconnect(id))}>Disconnect</button>` : nothing}
    </div>`;
  }
  /** Shown only where a batch can help: some repositories are not verified. */
  private checkMissingButton(): unknown {
    const row = this.detail;
    if (
      !can('edit_trackers') ||
      !row ||
      row.state === 'disconnected' ||
      needsReconnect(row) ||
      !Number(row.projects) ||
      row.verified === Number(row.projects)
    )
      return nothing;
    return html`<button
      class="check-missing"
      ?disabled=${this.busy}
      @click=${(event: Event) =>
        void this.confirmMissing(row, event.currentTarget as HTMLElement)}
    >
      Check missing hooks
    </button>`;
  }
  private headerAction(): unknown {
    if (this.denied) return nothing;
    if (this.analysis)
      return html`<button
        class="primary"
        ?disabled=${!this.project || this.busy}
        @click=${() => this.openSources()}
      >
        ${pages[this.page][2]}
      </button>`;
    if (this.issue) {
      if (can('execute_flows'))
        return html`<button
          class="primary"
          ?disabled=${!this.detail}
          @click=${() => this.presets([this.detail!])}
        >
          Run triage
        </button>`;
      const href = safeSubject(this.detail?.external_url);
      return href
        ? html`<a
            class="btn primary"
            href=${href}
            rel="noopener noreferrer"
            target="_blank"
            >Open on tracker</a
          >`
        : nothing;
    }
    if (this.tracker)
      return can('edit_trackers')
        ? html`<div class="actions">
            <button
              class="primary"
              ?disabled=${!this.detail || this.busy}
              @click=${() =>
                needsReconnect(this.detail)
                  ? this.edit(this.tracker)
                  : this.run(async () => {
                      await syncTracker(this.tracker);
                      this.notice =
                        'Sync queued. Waiting for new project data.';
                      this.refresh();
                    })}
            >
              ${needsReconnect(this.detail) ? 'Reconnect' : 'Sync now'}
            </button>
            ${this.tab === 'projects' ? this.checkMissingButton() : nothing}
            ${
              this.tab === 'projects'
                ? html`<button
                    aria-label="Actions and filters"
                    aria-expanded=${this.filters}
                    @click=${() => (this.filters = !this.filters)}
                  >
                    <sl-icon name="sliders"></sl-icon>
                  </button>`
                : nothing
            }
          </div>`
        : nothing;
    return can('create_trackers')
      ? html`<button
          class="primary"
          id="connect"
          @click=${() => this.dispatchEvent(new CustomEvent('connect'))}
        >
          Connect a tracker
        </button>`
      : nothing;
  }
  private heading(): TemplateResult {
    const row = this.detail;
    const [heading, sub] = pages[this.page];
    const unavailable = this.denied || (!!this.error && !row);
    return html`<div class="page-top">
      ${this.page !== 'trackers' ? pageCrumb([{ label: 'Trackers', href: root }], this.issue ? row?.key || 'Issue' : this.analysis ? 'Issues' : row?.name || 'Tracker') : nothing}
      <header class="page-head">
        <div class="grow">
          <h1 tabindex="-1">
            ${this.missing ? 'Tracker not found' : row?.title || row?.name || heading}
          </h1>
          <div class="page-state">
            ${
              this.issue && row
                ? html`${chip(row.status)} · ${row.key} · ${row.project} ·
                  ${row.tracker}`
                : this.tracker && row
                  ? html`${hookSummary(row)} ·
                    ${needsReconnect(row) ? connectionStatus(row) + ' · ' : nothing}${row.host || providers[row.tracker_type]}
                    · Last sync ${time(row.synced)} ·
                    ${row.delivered_at ? html`Last event ${time(row.delivered_at)}` : 'No hook receipt yet.'}`
                  : unavailable
                    ? nothing
                    : sub || html`<span class="stroke"></span>`
            }
          </div>
        </div>
        <div class="page-actions">
          ${unavailable ? nothing : this.headerAction()}
        </div>
      </header>
      ${unavailable ? nothing : this.tabs()}
    </div>`;
  }
  private pin(): unknown {
    const list = this.listing;
    const filters = {
      status: this.status,
      since: this.since,
      sort: this.sort || 'name',
    };
    if (list === 'trackers')
      return pinControl(list, {
        ...filters,
        provider: this.provider,
        view: this.cards ? 'cards' : 'list',
      });
    if (list === 'projects')
      return pinControl(list, { ...filters, tracker: this.tracker });
    const issues = { ...filters, sort: this.sort || '-updated' };
    if (list === 'issues' || list === 'pull-requests') {
      return pinControl(list === 'issues' ? list : 'pulls', {
        ...(list === 'issues' ? issues : {}),
        tracker: this.tracker,
        project: this.project,
      });
    }
    const selected = { ...issues, projects: this.project };
    if (list === 'similar')
      return pinControl(list, {
        ...selected,
        threshold: this.score,
        resolution: this.outcome,
      });
    if (list === 'compliance')
      return pinControl('requirements', { ...selected, prompt: this.prompt });
    if (list === 'dependencies') return pinControl(list, selected);
    return nothing;
  }
  private toolbar(): unknown {
    const trackers = this.page === 'trackers';
    const project = !trackers && this.listing !== 'projects';
    const current =
      this.project && this.projects.find((p) => p.id.startsWith(this.project));
    return html`<div class="tools page-bar">
        ${this.listing === 'pull-requests' ? html`<button @click=${() => this.refresh()}>Refresh</button>` : html`<label class="search"><sl-icon name="search"></sl-icon><input type="search" aria-label="Search" placeholder=${trackers ? 'Find a tracker' : project ? 'Find an issue' : 'Find a project'} .value=${this.search} @input=${(e: Event) => this.change(textInput(e))} /></label>`}
        ${trackers && can('view_issues') ? html`<a class="btn" href=${root + '/issues'}>Issues</a>` : nothing}
        ${this.analysis && current ? html`<a class="btn" href=${root + '/' + current.tracker_id}>Tracker</a>` : nothing}
        ${this.pin()}
        ${!this.tracker ? html`<button aria-label="Filters" aria-expanded=${this.filters} @click=${() => (this.filters = !this.filters)}><sl-icon name="sliders"></sl-icon></button>` : nothing}
        ${trackers ? this.viewSwitch() : nothing}
        ${
          project
            ? html`<select
                  aria-label="Project"
                  class="count"
                  @change=${(e: Event) => {
                    this.project = textInput(e);
                    this.change();
                  }}
                >
                  ${current ? nothing : html`<option selected disabled>${this.projectName}</option>`}
                  ${this.projects.map((p) => html`<option value=${p.id} ?selected=${!!this.project && p.id.startsWith(this.project)}>${p.name} · ${p.tracker}</option>`)}</select
                >${this.choices?.hasMore ? html`<button @click=${() => this.choices?.loadMore()}>More projects</button>` : nothing}`
            : nothing
        }
        ${trackers ? html`<span class="count" role="status">${this.count('trackers')}</span>` : nothing}
      </div>
      ${
        this.filters ||
        this.listing === 'issues' ||
        this.listing === 'pull-requests'
          ? html`<div class="tools page-bar">
              ${this.tracker ? this.actions(this.tracker) : nothing}
              ${
                project
                  ? html`<input
                      class="search"
                      type="search"
                      aria-label="Find a project"
                      placeholder="Find a project"
                      @input=${(e: Event) => {
                        this.projectSearch = textInput(e);
                        window.clearTimeout(this.timer);
                        this.timer = window.setTimeout(
                          () => this.loadProjects(),
                          200
                        );
                      }}
                    />`
                  : nothing
              }
              ${
                this.analysis
                  ? html`<select
                      aria-label="Additional project"
                      @change=${(e: Event) => {
                        const input = e.target as HTMLSelectElement;
                        if (!input.value) return;
                        const keys = this.project.split(',').filter(Boolean);
                        const match = keys.find((k) =>
                          input.value.startsWith(k)
                        );
                        this.project = (
                          match
                            ? keys.filter((k) => k !== match)
                            : [...keys, input.value]
                        ).join(',');
                        input.value = '';
                        this.change();
                      }}
                    >
                      <option value="">Add or remove project</option>
                      ${this.projects.map((p) => html`<option value=${p.id}>${this.project.split(',').some((k) => p.id.startsWith(k)) ? 'Remove' : 'Add'} · ${p.name} · ${p.tracker}</option>`)}
                    </select>`
                  : nothing
              }
              ${
                this.listing === 'pull-requests'
                  ? nothing
                  : html`<select
                        aria-label="Status"
                        @change=${(e: Event) => {
                          this.status = textInput(e);
                          this.change();
                        }}
                      >
                        ${selectable(project ? { '': 'All states', open: 'Open', closed: 'Closed' } : { '': 'All states', verified: 'Verified', registered: 'Registered', manual: 'Manual setup', pending: 'Unconfirmed', ...(trackers ? { disconnected: 'Disconnected' } : { provider: 'Provider-managed', denied: 'Refused' }) }, this.status)}
                      </select>
                      ${
                        trackers
                          ? html`<select
                                aria-label="Kind"
                                @change=${(e: Event) => {
                                  this.provider = textInput(e);
                                  this.change();
                                }}
                              >
                                ${selectable({ '': 'All kinds', ...providers }, this.provider)}
                              </select>
                              <label class="inline"
                                >Synced since
                                <input
                                  type="date"
                                  .value=${this.since}
                                  @change=${(e: Event) => {
                                    this.since = textInput(e);
                                    this.change();
                                  }}
                              /></label> `
                          : nothing
                      }
                      ${
                        this.page === 'similar'
                          ? html`<label
                                >Similarity<input
                                  type="number"
                                  step=".05"
                                  min="0"
                                  max="1"
                                  .value=${this.score}
                                  @change=${(e: Event) => {
                                    this.score = textInput(e);
                                    this.change();
                                  }}
                              /></label>
                              <select
                                aria-label="Resolution"
                                @change=${(e: Event) => {
                                  this.outcome = textInput(e);
                                  this.change();
                                }}
                              >
                                ${selectable({ unresolved: 'Unresolved', resolved: 'Resolved', all: 'All resolutions' }, this.outcome)}
                              </select>`
                          : nothing
                      }
                      <label class="inline"
                        >Sort
                        <select
                          @change=${(e: Event) => {
                            this.sort = textInput(e);
                            this.change();
                          }}
                        >
                          ${selectable({ name: 'Name', '-name': 'Name descending', state: 'State', ...(trackers ? { provider: 'Provider', '-provider': 'Provider descending', validation: 'Failed checks first', '-validation': 'Passed checks first', '-sync': 'Last sync', sync: 'Oldest sync', '-checked': 'Last checked', checked: 'Oldest check', '-projects': 'Most projects', projects: 'Fewest projects' } : this.listing === 'projects' ? { attention: 'Unconfirmed first', group: 'Organization and group', '-sync': 'Last sync' } : { '-updated': 'Latest first' }) }, this.sort || (trackers || this.listing === 'projects' ? 'name' : '-updated'))}
                        </select></label
                      >
                      <button @click=${() => this.clear()}>
                        Clear filters
                      </button>`
              }
            </div>`
          : nothing
      }
      ${
        this.listing === 'issues' && can('execute_flows')
          ? html`<div class="tools">
              <button
                @click=${() => (this.selected = this.picked.length ? new Set() : new Set(this.rows.map((r) => r.id)))}
              >
                ${this.picked.length ? 'Clear selection' : 'Select visible'}
              </button>
              <button
                ?disabled=${!this.picked.length}
                @click=${() => this.presets(this.picked)}
              >
                Run triage on selected (${this.picked.length})
              </button>
            </div>`
          : nothing
      }
      ${this.page === 'dependencies' && this.editable && this.picked.length ? html`<button ?disabled=${this.busy} @click=${() => this.run(() => this.addLinks(this.picked))}>Review ${this.picked.length} selected links</button>` : nothing}`;
  }
  private clear(): void {
    this.outcome = 'unresolved';
    this.search =
      this.status =
      this.provider =
      this.score =
      this.since =
      this.sort =
      this.projectSearch =
        '';
    if (this.choices) this.loadProjects();
    this.change();
  }
  private count(noun: string): string {
    const count = this.pager?.count;
    if (!count || count.total < 0) return '';
    return (
      (count.matched === count.total
        ? String(count.total)
        : count.matched + ' of ' + count.total) +
      ' ' +
      (count.total === 1 ? noun.replace(/s$/, '') : noun)
    );
  }

  private line(row: WorkItem, body: TemplateResult): ConsoleRow {
    return {
      id: row.id,
      name: row.title || row.name,
      href: '',
      facts: [],
      content: html`<tracker-work-line .body=${body}></tracker-work-line>`,
    };
  }
  private toggle(id: string): void {
    const selected = new Set(this.selected);
    if (selected.has(id)) selected.delete(id);
    else selected.add(id);
    this.selected = selected;
  }
  private checkbox(row: WorkItem): TemplateResult {
    return html`<label
      ><input
        aria-label=${'Select ' + row.key}
        type="checkbox"
        .checked=${this.selected.has(row.id)}
        @change=${() => this.toggle(row.id)}
    /></label>`;
  }
  /** List and Cards, beside the filters like Flows, remembered per person. */
  private viewSwitch(): TemplateResult {
    const pick = (cards: boolean): void => {
      this.cards = cards;
      saveViewMode(TRACKER_VIEW_KEY, cards ? 'cards' : 'list');
    };
    return html`<span class="view-switch" role="group" aria-label="View"
      >${(['list', 'cards'] as const).map(
        (view) =>
          html`<button
            data-view=${view}
            aria-pressed=${String(this.cards === (view === 'cards'))}
            @click=${() => pick(view === 'cards')}
          >
            <sl-icon
              name=${view === 'cards' ? 'grid-3x3-gap' : 'list-ul'}
            ></sl-icon
            >${view === 'cards' ? 'Cards' : 'List'}
          </button>`
      )}</span
    >`;
  }
  private trackerRow(row: WorkItem): TemplateResult {
    const label = providers[row.tracker_type] || row.tracker_type;
    const name = trackerName(label, row.name);
    const duplicate = this.rows.some(
      (other) =>
        other.id !== row.id &&
        other.tracker_type === row.tracker_type &&
        other.name === row.name
    );
    const reference = row.oauth_installation_id || (duplicate ? row.id : '');
    const open = this.expanded === row.id;
    return html`<div class=${this.cards ? 'row tracker-card' : 'row tracker'}>
        <div class="grow">
          <a
            href=${root + '/' + row.id}
            @pointerenter=${() => this.warm(row.id)}
            @focus=${() => this.warm(row.id)}
            ><span class="name" title=${name}>${name}</span>
            <span class="sub"
              >${needsReconnect(row) ? 'Reconnect · ' : nothing}${row.example || row.host || 'Waiting for sync'}
              ${reference ? ' · ' + reference.slice(0, 8) : ''}<span
                class="meta"
              >
                · ${time(row.synced)}</span
              ></span
            ></a
          >
        </div>
        ${hookSummary(row)}<span class="wide"
          >${row.projects}${this.cards ? (Number(row.projects) === 1 ? ' project' : ' projects') : ''}</span
        ><span class="wide end">${time(row.synced)}</span>
        <button
          class="plain"
          aria-label=${'Details for ' + name}
          aria-expanded=${open}
          @click=${() => (this.expanded = open ? '' : row.id)}
        >
          <sl-icon name="three-dots"></sl-icon>
        </button>
      </div>
      ${disclose(
        open,
        () =>
          html`<div class="expanded stack">
            <p>
              ${row.host} · ${row.projects} projects · Created
              ${time(row.created_at)}
            </p>
            <p>${connectionStatus(row)} · ${time(row.last_validation)}</p>
            <p>
              ${row.checked_at ? html`Hooks checked ${time(row.checked_at)}` : 'Hooks not checked yet'}
              ·
              ${row.delivered_at ? html`Last event ${time(row.delivered_at)}` : 'No hook receipt yet'}
            </p>
            ${row.token_expires_at ? html`<p>Token expiry · ${row.token_expires_at}</p>` : nothing}
            ${this.actions(row.id)}
          </div>`
      )}`;
  }
  private projectRow(row: WorkItem): TemplateResult {
    const href = this.path + '?tab=issues&project=' + row.id;
    const expanded = this.expanded === row.id;
    return html`<div class="row project">
        <a
          class="grow"
          href=${can('view_issues') ? href : this.path + '?tab=connection'}
          ><span class="name">${row.name}</span
          ><span class="sub"
            >${this.sort === 'group' || row.group ? projectPath(row.organization, row.group) + ' · ' : nothing}${row.open_issues === undefined ? row.identifier : row.open_issues + ' open issues'}</span
          ></a
        >
        ${chip(row.state, hookLabel(row))}<button
          class="plain"
          aria-label=${'Details for ' + row.name}
          aria-expanded=${expanded}
          @click=${() => (this.expanded = expanded ? '' : row.id)}
        >
          <sl-icon name="three-dots"></sl-icon>
        </button>
      </div>
      ${disclose(
        expanded,
        () =>
          html`<div class="expanded stack">
            <p>
              ${row.delivered_at ? html`${row.state === 'verified' ? 'Received' : 'Earlier event'} ${row.event || 'event'} · ${time(row.delivered_at)}` : row.checked_at ? html`Last hook check ${time(row.checked_at)}` : 'No hook receipt yet.'}
              ${row.subscription === 'provider' ? 'The provider manages this hook.' : ['denied', 'manual'].includes(row.state) ? 'Ask a provider admin to check webhook access.' : nothing}
            </p>
            <div class="actions">
              ${can('edit_trackers') ? html`<button ?disabled=${this.busy} @click=${() => this.run(() => this.hooks(row))}>Check hooks</button>` : nothing}
              ${row.tracker_type !== 'jira' ? html`<a class="btn" href=${this.path + '?tab=pull-requests&project=' + row.id}>Pull requests</a>` : nothing}
              ${can('view_issues') ? ['similar', 'compliance', 'dependencies'].map((kind) => html`<a class="btn" href=${issuePath(kind, row.id)}>${pages[kind as WorkPage][0]}</a>`) : nothing}
              ${row.tracker_type === 'jira' && canBindRepository() ? html`<button data-action="repository" aria-expanded=${this.binding === row.id} @click=${() => (this.binding = this.binding === row.id ? '' : row.id)}>Repository</button>` : nothing}
              <button
                @click=${() => (this.policy = this.policy === row.id ? '' : row.id)}
              >
                Report policy
              </button>
            </div>
            ${this.binding === row.id ? html`<jira-repository-binding project-id=${row.id}></jira-repository-binding>` : nothing}
            ${this.policy === row.id ? html`<delivery-report-policy-settings project-id=${row.id}></delivery-report-policy-settings>` : nothing}
          </div>`
      )}`;
  }
  private issueRow(row: WorkItem): TemplateResult {
    const pull = this.listing === 'pull-requests';
    const link = pull ? safeSubject(row.external_url) : issueHref(row);
    const warm = () => {
      if (!pull) this.warm(row.tracker_id, row.id);
    };
    const subject = html`<span class="name"
        >${pull ? '#' + row.number : row.key} · ${row.title}</span
      ><small
        >${pull ? [row.author, [row.source_branch, row.target_branch].filter(Boolean).join(' → ')].filter(Boolean).join(' · ') : row.project}</small
      >`;
    return html`<div class="row">
      ${!pull && can('execute_flows') ? this.checkbox(row) : nothing}
      ${link ? html`<a class="grow" href=${link} rel="noopener noreferrer" @pointerenter=${warm} @focus=${warm}>${subject}</a>` : html`<span class="grow">${subject}</span>`}
      ${chip(row.draft ? 'Draft' : row.status || row.state)}
      ${can('execute_flows') ? html`<button @click=${() => (pull ? openRunPresetDialog({ trackers: [this.tracker], presetSlug: 'pull-request-reviewer', target: { kind: 'pull_request', project_id: row.project_id, number: row.number! }, issueKey: '#' + row.number, role: 'reviewer' }) : this.presets([row], true))}>${pull ? 'Run reviewer' : 'Run implementer'}</button>` : nothing}
    </div>`;
  }
  private evidenceRow(row: WorkItem): TemplateResult {
    const expanded = this.expanded === row.id;
    const link = this.page === 'dependencies',
      compliance = this.page === 'compliance';
    const subtitle = link
      ? 'Blocks · ' + row.other_key + ' · ' + row.other_title
      : compliance
        ? row.suggestion || 'No check yet.'
        : 'Similar to · ' + row.other_key + ' · ' + row.other_title;
    const result = row.resolution
      ? row.resolution.replace(/_/g, ' ')
      : row.confirmed
        ? 'Confirmed'
        : compliance && !row.checked_at
          ? 'Unchecked'
          : compliance && Number(row.score) >= 1
            ? 'Passed'
            : 'Needs review';
    return html`<div class="row">
        ${link && this.editable && !row.confirmed ? this.checkbox(row) : nothing}
        <sl-icon name=${expanded ? 'chevron-down' : 'chevron-right'}></sl-icon>
        <button
          class="plain grow"
          aria-expanded=${expanded}
          @click=${() => this.run(() => this.evidence(row))}
        >
          <span class="name">${row.key} · ${row.title}</span
          ><span class="sub"
            >${subtitle}
            ${row.checked_at ? time(row.checked_at) : nothing}</span
          ></button
        >${chip(result)}
      </div>
      ${disclose(
        expanded,
        () =>
          html`<div class="expanded stack" aria-busy=${this.busy}>
            <h2>
              Evidence
              ${row.score != null ? ' · ' + Math.round(row.score * 100) + '%' : ''}
            </h2>
            <p>${row.decision} ${row.reason || 'No verdict yet.'}</p>
            ${!compliance && row.suggestion ? html`<p class="text">${row.suggestion}</p>` : nothing}
            ${this.review.map(
              (i) =>
                html`<div>
                  <a
                    class="btn"
                    href=${root + '/' + i.tracker_id + '/issues/' + i.id}
                    >${i.key} · ${i.title}</a
                  >
                  <p class="text">
                    ${i.description || 'The tracker supplied no description.'}
                  </p>
                </div>`
            )}
            ${
              this.review.length
                ? html`<div class="actions">
                    ${
                      link
                        ? html`<button
                              ?disabled=${this.busy}
                              @click=${() =>
                                this.run(async () => {
                                  if (
                                    (await confirmDialog({
                                      title: 'Expand scan?',
                                      message:
                                        'Check five additional issues in this project. A model charge may apply.',
                                      confirmLabel: 'Expand scan',
                                      variant: 'primary',
                                    })) &&
                                    this.active
                                  ) {
                                    await workRequest(
                                      '/issue-dependencies/extend',
                                      undefined,
                                      {
                                        issue_ids: [row.issue_id],
                                        extend_by: 5,
                                      }
                                    );
                                    this.refresh();
                                  }
                                })}
                            >
                              Expand scan</button
                            >${this.editable && !row.confirmed ? html`<button ?disabled=${this.busy} @click=${() => this.run(() => this.addLinks([row]))}>Review link</button>` : nothing}`
                        : compliance
                          ? html`<button
                                @click=${() =>
                                  this.run(async () => {
                                    if (
                                      (await confirmDialog({
                                        title: 'Check issue?',
                                        message:
                                          row.key +
                                          ' · This check may incur a model charge.',
                                        confirmLabel: 'Check issue',
                                        variant: 'primary',
                                      })) &&
                                      this.active
                                    ) {
                                      await getIssueCompliance(
                                        row.issue_id,
                                        this.prompt
                                      );
                                      this.refresh();
                                    }
                                  })}
                              >
                                Check issue
                              </button>
                              ${this.editable ? html`<button @click=${() => this.run(() => this.suggest(row))}>Improve wording</button>` : nothing}`
                          : row.pair_id === null
                            ? html`<button
                                ?disabled=${this.busy}
                                @click=${() =>
                                  this.run(async () => {
                                    if (
                                      !(await confirmDialog({
                                        title: 'Compare issues?',
                                        message:
                                          'Checking these two issues may incur a model charge.',
                                        confirmLabel: 'Compare issues',
                                        variant: 'primary',
                                      })) ||
                                      !this.active
                                    )
                                      return;
                                    try {
                                      await workRequest(
                                        '/issue-duplicates/check?issue1_id=' +
                                          row.issue_id +
                                          '&issue2_id=' +
                                          row.other_id
                                      );
                                      this.refresh();
                                    } catch {
                                      this.notice =
                                        'The verdict is unavailable. Check your default model and retry.';
                                    }
                                  })}
                              >
                                Check verdict
                              </button>`
                            : this.editable && !row.resolution
                              ? html`<button
                                    @click=${() => this.beginResolution('dismiss')}
                                  >
                                    Dismiss</button
                                  ><button
                                    @click=${() => this.beginResolution('merge')}
                                  >
                                    Review resolution
                                  </button>`
                              : nothing
                    }
                  </div>`
                : html`<button
                    @click=${() => {
                      this.expanded = '';
                      void this.run(() => this.evidence(row));
                    }}
                  >
                    Retry
                  </button>`
            }
          </div>`
      )}`;
  }
  private present(row: WorkItem): ConsoleRow {
    return this.line(
      row,
      this.analysis
        ? this.evidenceRow(row)
        : this.page === 'trackers'
          ? this.trackerRow(row)
          : this.tab === 'projects'
            ? this.projectRow(row)
            : this.issueRow(row)
    );
  }
  private list(): unknown {
    const trackers = this.page === 'trackers';
    const name =
      this.listing === 'pull-requests'
        ? this.detail?.tracker_type === 'gitlab'
          ? 'Merge requests'
          : 'Pull requests'
        : this.listing === 'issues'
          ? 'Issues'
          : pages[this.page][3];
    const pager = this.pager;
    const empty = pager?.ready && !this.rows.length;
    const failed = pager?.pageFailed || pager?.countFailed;
    return html`${this.toolbar()}
    ${this.choices?.pageFailed ? html`<p role="alert">Projects did not load. <button @click=${() => this.choices?.retry()}>Retry</button></p>` : nothing}
    ${
      failed
        ? html`<p role="alert" class="notice">
            ${trackers ? 'Trackers could not refresh.' : this.listing === 'projects' ? 'Projects did not load.' : this.listing === 'pull-requests' ? name + ' could not refresh. Check the connection and permissions.' : 'Could not load these issue results.'}
            ${pager?.staleSince ? html`Last updated ${time(new Date(pager.staleSince).toISOString())}` : nothing}
            <button
              @click=${() => (this.listing === 'pull-requests' ? this.refresh() : pager?.retry())}
            >
              Retry
            </button>
          </p>`
        : nothing
    }
    ${
      empty || (this.choices?.ready && !this.project && !this.projects.length)
        ? html`<div class="card empty">
            ${
              this.search ||
              this.status ||
              this.provider ||
              this.since ||
              this.score
                ? html`No matching results.
                    <button @click=${() => this.clear()}>Clear filters</button>`
                : trackers
                  ? 'Connect a tracker to receive changes.'
                  : this.analysis && !this.project
                    ? html`Choose a synced project to inspect its issues.
                        <a class="btn" href=${root}>Trackers</a>`
                    : this.listing === 'projects'
                      ? 'Select projects for this connection or sync to discover them.'
                      : this.analysis
                        ? 'No results yet. Choose issues to start a check.'
                        : 'No ' + name.toLowerCase() + ' in this project.'
            }
          </div>`
        : failed && !pager?.ready
          ? nothing
          : html`<section class="card">
              ${
                trackers && !this.cards
                  ? html`<div class="row tracker caption">
                      ${['Connection', 'Hooks', 'Projects', 'Last sync'].map(
                        (label, i) => {
                          const key = ['name', 'state', 'projects', 'sync'][i];
                          return html`<button
                            class=${i === 3 ? 'plain end' : 'plain'}
                            @click=${() => {
                              this.sort = this.sort === key ? '-' + key : key;
                              this.change();
                            }}
                          >
                            ${label}${this.sort === key ? ' ↑' : this.sort === '-' + key ? ' ↓' : ''}
                          </button>`;
                        }
                      )}
                    </div>`
                  : !trackers
                    ? html`<div class="caption">
                        <h2>
                          ${
                            this.page === 'compliance' && this.prompts.length
                              ? html`<select
                                  aria-label="Requirement"
                                  @change=${(e: Event) => {
                                    this.prompt = textInput(e);
                                    this.change();
                                  }}
                                >
                                  ${this.prompts.map((p) => html`<option value=${p.id} ?selected=${p.id === this.prompt}>${p.name}</option>`)}
                                </select>`
                              : name
                          }
                        </h2>
                        <span class="count" role="status"
                          >${this.count(this.page === 'similar' ? 'pairs' : this.page === 'dependencies' ? 'links' : this.analysis ? 'issues' : name.toLowerCase())}</span
                        >
                      </div>`
                    : nothing
              }
              <console-windowed-list
                embedded
                .label=${name}
                .rows=${this.rows}
                .present=${(row: WorkItem) => this.present(row)}
                .loading=${!pager?.ready}
                .count=${pager?.count}
                .fetching=${pager?.loading}
                .more=${pager?.hasMore}
                @load-more=${() => pager?.loadMore()}
              ></console-windowed-list>
            </section>`
    }`;
  }
  private recent(): unknown {
    if (!can('view_flows')) return nothing;
    return html`<section class="card">
      <h2 class="caption">Recent cases</h2>
      ${this.detail?.cases?.length ? this.detail.cases.map((item) => html`<a class="ref" href=${'/console/runs/' + item.id}><strong>${item.name}</strong>${chip(item.status || 'Pending')}${time(item.created_at)}</a>`) : html`<p class="pad sub">No matching runs yet.</p>`}
    </section>`;
  }
  private related(): unknown {
    const row = this.detail;
    const link = (href: string, label: string, icon: string) =>
      html`<a href=${href}
        ><sl-icon name=${icon}></sl-icon>${label}<sl-icon
          name="chevron-right"
        ></sl-icon
      ></a>`;
    return html`<aside class="card pad related">
      <h2>Related</h2>
      ${
        row && this.issue
          ? html`${link(this.path + '?tab=issues&project=' + row.project_id, row.project, 'git')}${link(this.path, row.tracker, 'link-45deg')}
            ${row.parent ? link(this.path + '/issues/' + row.parent.id, 'Parent · ' + row.parent.key, 'arrow-up') : nothing}`
          : nothing
      }
      ${row?.flows?.map((item) => link('/console/flows/' + item.id, item.name, 'diagram-3'))}
      ${!this.issue && can('view_issues') ? link(issuePath('similar', this.project), 'Similar issues', 'list-ul') : nothing}
    </aside>`;
  }
  private async issueRules(row: WorkItem, open: boolean): Promise<void> {
    this.sampleRequest?.abort();
    this.triagePreview = undefined;
    if (!open) return;
    const request = (this.sampleRequest = new AbortController());
    const result = await previewPreset(
      'issue-triage-assistant',
      [{ kind: 'issue', issue_id: row.id }],
      [this.tracker],
      request.signal
    ).catch(() => null);
    if (!request.signal.aborted && this.active && this.detail?.id === row.id)
      this.triagePreview = result;
  }
  private body(): unknown {
    const row = this.detail;
    if (this.issue) {
      if (this.tab === 'activity') return nothing;
      const href = safeSubject(row?.external_url);
      return html`<section class="card stack pad" aria-busy=${!row}>
        <h2>Description</h2>
        ${
          row
            ? html`<p class="text">
                  ${row.description || 'The tracker supplied no description.'}
                </p>
                <div class="sub">
                  ${row.labels?.map((value) => chip(value))} Updated
                  ${time(row.updated_at)}
                </div>
                <div class="actions">
                  <a class="btn" href=${issuePath('similar', row.project_id)}
                    >Find similar issues</a
                  >
                  ${can('execute_flows') ? html`<button @click=${() => this.presets([row], true)}>Run implementer</button>` : nothing}${href ? html`<a class="btn" href=${href} rel="noopener noreferrer" target="_blank">Open on tracker</a>` : nothing}
                </div>
                ${
                  can('execute_flows')
                    ? html`<details
                        @toggle=${(event: Event) => {
                          void this.issueRules(
                            row,
                            (event.target as HTMLDetailsElement).open
                          );
                        }}
                      >
                        <summary>Triage access</summary>
                        ${
                          this.triagePreview
                            ? presetEvidence(this.triagePreview)
                            : this.triagePreview === null
                              ? html`<p role="status">
                                  Cannot tell yet. Check access to this tracker
                                  and preset.
                                </p>`
                              : html`<span class="stroke"></span>`
                        }
                      </details>`
                    : nothing
                }`
            : html`<span class="stroke"></span><span class="stroke"></span>`
        }
      </section>`;
    }
    if (this.listing === 'connection')
      return html`<section class="card pad stack">
        <h2>Tracker identity</h2>
        ${
          row
            ? html`<p>
                  ${providers[row.tracker_type]} · ${row.host} ·
                  ${row.auth_type?.replace(/_/g, ' ') || 'Sign-in unknown'}
                </p>
                <p>
                  ${plural(row.projects || 0, 'project')} ·
                  ${connectionStatus(row)} · ${time(row.last_validation)}
                </p>
                <p>
                  ${row.delivered_at ? html`Last event ${time(row.delivered_at)}` : 'No hook receipt yet. A successful read does not prove delivery or posting rights.'}
                </p>
                <h2>Scope</h2>
                <p>
                  ${plural(row.scope?.organization_include || 0, 'organization')}
                  ·
                  ${row.scope?.project_include ? plural(row.scope.project_include, 'selected project') : row.scope?.organization_include ? 'Includes future projects' : 'No repositories selected'}
                  · ${row.scope?.project_exclude || 0} excluded
                </p>
                ${row.tracker_type === 'azure_devops' && can('edit_trackers') ? html`<azure-devops-webhook-panel .trackerId=${row.id}></azure-devops-webhook-panel>` : nothing}
                ${this.connectionFacts(row)} ${this.actions(row.id)}`
            : html`<span class="stroke"></span>`
        }
      </section>`;
    return this.list();
  }
  render(): unknown {
    return html`${this.heading()}
    ${
      this.denied
        ? html`<p role="alert">
            ${this.analysis || this.issue ? 'Project access is required.' : 'This account has not given you tracker access.'}
            Ask an admin for access.
          </p>`
        : html`${this.notice ? html`<p role="status" class="notice">${this.notice}</p>` : nothing}
          ${
            this.missing
              ? html`<p role="alert" class="missing">
                  This tracker does not exist in this account. It may have been
                  disconnected, or the address is wrong.
                  <a class="btn" href=${root}>Back to Trackers</a>
                </p>`
              : this.error
                ? html`<p role="alert">
                    ${this.error}
                    <button @click=${() => this.loadDetail()}>Retry</button>
                  </p>`
                : nothing
          }
          ${
            this.error && !this.detail
              ? nothing
              : this.tracker
                ? html`<div class="split">
                    <div
                      class="stack"
                      id="tracker-panel"
                      role=${this.page === 'tracker' ? 'tabpanel' : nothing}
                      aria-labelledby=${this.page === 'tracker' ? 'tracker-active-tab' : nothing}
                    >
                      ${this.body()}${this.recent()}
                    </div>
                    ${this.related()}
                  </div>`
                : this.body()
          }${this.renderDialog()}`
    }`;
  }
}
