import { selectArrowStyles } from '../styles/page-frame';
import {
  estimated,
  subtotal,
  exclusions,
  type Average,
} from '../pull-request-cost';
import './console-windowed-list';
import { readStatus } from '../console-read-cache';
import { RunLocation } from '../controllers/run-location';
import { formatUsd, formatUsdExact } from '../utils/money';
import { enterConsolePage, pressConsoleLink } from '../console-transition';
import './what-this-allows';
import './cost-days';
import { replaceListFilters } from '../utils/list-filter-url';
import { currentConsoleSession } from '../console-session';
import { offerDraft, takeDraft } from './agent-suggestion';
import { REVIEW_PERMISSIONS } from '../views/authed/flows-route';
/**
 * Set up review: hosted pull request reviews in four steps (#3260).
 *
 * Builds on the setup of #3209 (preset slug and publication contract, six
 * permission checks, hosted model eligibility, hosted minutes, server pool,
 * honest rights confirmation and first and latest receipts) and adds Azure
 * DevOps and Bitbucket, several repositories at once, a price estimate and
 * server-side deduplication: the enable call reserves each repository's events
 * in the same transaction that creates its reviewer.
 *
 * 1. Repository: tracker and repositories, hook health and existing reviewers.
 * 2. Reviewer: model and trigger, estimate, coverage per repository.
 * 3. Confirm: affected repositories, preset privacy, posting rights, Enable reviews.
 * 4. Receipt: first and latest attempts; only a provider receipt is "Posted".
 */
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
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import {
  getAccountOrganization,
  getAIModels,
  getFlowPreset,
  getFlowPresetSummaries,
  getTrackers,
  getUserProfile,
} from '../api';
import { consoleHref } from '../console-route-aliases';
import { hookLabel } from '../utils/tracker-status';
import { hasPermission } from '../permissions';
import { pageTitle } from '../utils/page-title';
import {
  RepairApiError,
  enableReview,
  newRequestId,
  readReviewCoverage,
  readReviewerChoices,
  type ReviewerChoices,
  readReviewCost,
  reviewProjectCount,
  reviewProjects,
  reviewSentence,
  type ReviewProject,
  readReviewReceipts,
  type ReviewCost,
  type ReviewCoverage,
  type ReviewReceipts,
  type ReviewTrigger,
  type ReviewerRef,
} from '../repair-api';
import consoleStyles from '../styles/console-styles.css?inline';
import type { AIModel } from '../types';

export const REVIEW_SLUG = 'pull-request-reviewer';
/** Providers in the order the mock gives them equal space. */
export const REVIEW_PROVIDERS: Record<string, string> = {
  github: 'GitHub',
  gitlab: 'GitLab',
  azure_devops: 'Azure DevOps',
  bitbucket: 'Bitbucket Cloud',
  bitbucket_dc: 'Bitbucket Data Center',
};

/** Normalized open and update events per provider, as the server maps them. */
export function reviewEvents(kind: string, trigger: ReviewTrigger): string[] {
  const prefix = kind === 'gitlab' ? 'merge_request' : 'pull_request';
  return [
    `${prefix}_opened`,
    ...(trigger === 'updates' ? [`${prefix}_updated`] : []),
  ];
}

const STEPS = ['Repository', 'Reviewer', 'Confirm', 'Receipt'] as const;
const POLL_MS = 15_000;
const SHOWN = 50;

type PresetPrivacy = 'standard' | 'no-summaries' | 'strict';

/** Match the outer options validated by flow_review_privacy. */
async function readPresetPrivacy(
  id: string
): Promise<PresetPrivacy | undefined> {
  const preset = await getFlowPreset(id);
  if (
    preset.slug !== REVIEW_SLUG ||
    preset.account_id ||
    preset.agent_type !== 'codex' ||
    !preset.git_clone_config?.review_publication?.required ||
    !preset.prompt_template ||
    !preset.allowed_mcp_tools?.some(
      (tool: { name?: string; tool_name?: string }) =>
        (tool.tool_name || tool.name) === 'update_pull_request'
    )
  )
    return;
  const config = preset.agent_config;
  if (config === null) return 'standard';
  if (!config || typeof config !== 'object' || Array.isArray(config)) return;
  const inner = config.agent_config;
  if (inner && typeof inner === 'object' && 'zdr_route' in inner) return;
  for (const key of ['require_zdr', 'disable_session_summaries']) {
    if (key in config && typeof config[key] !== 'boolean') return;
    if (inner && typeof inner === 'object' && key in inner) return;
  }
  if (config.require_zdr) return 'strict';
  return config.disable_session_summaries ? 'no-summaries' : 'standard';
}

export function reviewTrackers(rows: Tracker[]): {
  visible: Tracker[];
  summary: string;
} {
  let other = 0,
    inactive = 0,
    invalid = 0;
  const visible = rows.filter((t) => {
    if (
      !Object.prototype.hasOwnProperty.call(
        REVIEW_PROVIDERS,
        t.tracker_type.toLowerCase()
      )
    )
      other++;
    else if (!t.is_active) inactive++;
    else if (!t.is_valid) invalid++;
    else return true;
    return false;
  });
  const reasons = [
    other && other + ' not a code host',
    inactive && inactive + ' inactive',
    invalid && invalid + ' invalid',
  ].filter(Boolean);
  return {
    visible,
    summary: reasons.length
      ? rows.length - visible.length + ' hidden · ' + reasons.join(' · ')
      : '',
  };
}

type Tracker = {
  id: string;
  name: string;
  tracker_type: string;
  is_active: boolean;
  is_valid: boolean;
  oauth_installation_id?: string | null;
};

type Draft = {
  tracker: string;
  projects: string[];
  model: string;
  trigger: ReviewTrigger;
  step: number;
  flows: string[];
  requests: Record<string, string>;
};

type Outcome = {
  state: 'created' | 'existing' | 'conflict' | 'failed';
  flowId?: string;
  reviewer?: ReviewerRef;
  message?: string;
};

/** Offer explicit Codex bindings. The server validates the endpoint on save. */
export function supportsReviewer(model: AIModel): boolean {
  const gateway = model.meta_data?.gateway as
    { enabled?: boolean; responses_api?: string } | undefined;
  const provider = model.provider_name.trim().toLowerCase();
  const native =
    (gateway?.responses_api ?? model.meta_data?.responses_api) === 'native';
  return Boolean(
    model.executor_eligibility?.hosted?.eligible &&
    (!model.model_kind || model.model_kind === 'llm') &&
    !model.unpriced &&
    !model.is_shared &&
    (gateway?.enabled === true ||
      provider === 'openai' ||
      (native &&
        ['openai-codex', 'openai-compatible', 'custom'].includes(provider)))
  );
}

/** What a reviewer's receipts say, in the words of the spec. */
export function receiptLine(receipts: ReviewReceipts): {
  label: string;
  tone: 'success' | 'warning' | 'danger' | 'neutral';
} {
  if (receipts.first_posted) return { label: 'Posted', tone: 'success' };
  const latest = receipts.latest_attempt;
  if (receipts.target_available === false)
    return {
      label: 'Repository unavailable. Check tracker access.',
      tone: 'warning',
    };
  if (!receipts.is_enabled && !latest)
    return { label: 'Paused. Resume to receive events.', tone: 'neutral' };
  if (!latest && receipts.delayed)
    return {
      label: 'Event received. Waiting for the run to start.',
      tone: 'warning',
    };
  if (latest?.status === 'WAITING_FOR_HUMAN')
    return { label: 'Waiting for a response', tone: 'warning' };
  if (latest?.status === 'WAITING_FOR_CHILDREN')
    return { label: 'Waiting for linked runs', tone: 'warning' };
  if (
    latest &&
    ['AWAITING_APPROVAL', 'WAITING_FOR_APPROVAL', 'HELD'].includes(
      latest.status
    )
  )
    return { label: 'Waiting for approval', tone: 'warning' };
  if (!latest)
    return { label: 'Waiting for the next pull request', tone: 'neutral' };
  if (latest.publication === 'already_reviewed')
    return { label: 'Already reviewed', tone: 'neutral' };
  if (latest.publication === 'not_published')
    return { label: 'Delivery failed', tone: 'danger' };
  if (['PENDING', 'QUEUED', 'RUNNING', 'STARTING'].includes(latest.status))
    return { label: 'Review in progress', tone: 'warning' };
  if (latest.status === 'FAILED')
    return { label: 'Run failed · delivery unverified', tone: 'danger' };
  return { label: 'Review ran but posting is unconfirmed.', tone: 'warning' };
}

function duplicateLabels(labels: string[]): Set<string> {
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const label of labels) {
    if (seen.has(label)) duplicates.add(label);
    seen.add(label);
  }
  return duplicates;
}

const KEPT_NOTE =
  'Your review setup in progress was kept. The suggested values were not applied.';

@customElement('review-setup')
export class ReviewSetup extends LitElement {
  /** Words where runs go once the server's edition is known. */
  private readonly runLocation = new RunLocation(this);

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      .sheet {
        box-sizing: border-box;
        overflow-wrap: anywhere;
        display: flex;
        flex-direction: column;
        max-height: calc(100dvh - 10rem);
        max-width: 40rem;
        margin: var(--sl-spacing-x-large) auto;
        background: var(--console-surface-raised);
        border-radius: var(--console-card-radius);
        box-shadow: var(--console-raised-shadow);
      }
      header,
      .inside,
      footer {
        padding: var(--sl-spacing-large);
      }
      .inside {
        overflow: auto;
        min-height: 0;
      }
      .sheet {
        font-size: var(--console-text-body);
        line-height: var(--sl-line-height-normal);
      }
      .sheet.loading {
        height: calc(100dvh - 10rem);
      }
      .sheet.loading .inside {
        flex: 1;
        align-content: start;
      }
      .sheet.confirm .inside {
        gap: var(--sl-spacing-small);
        line-height: var(--sl-line-height-dense);
      }
      ul[aria-live] {
        max-height: min(45dvh, 30rem);
      }
      ul[aria-live] li > div {
        width: 100%;
        min-width: 0;
      }
      ul[aria-live] .row-end {
        justify-content: flex-start;
        gap: var(--sl-spacing-medium);
      }
      .sheet.confirm header,
      .sheet.confirm footer {
        padding-block: var(--sl-spacing-medium);
      }
      .sheet.confirm .stack {
        gap: var(--sl-spacing-x-small);
      }
      .sheet.confirm .review-actions {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        margin-right: auto;
      }
      .sheet.confirm ul {
        max-height: 12rem;
      }
      .sheet.confirm ul:has(li:only-child) {
        max-height: none;
      }
      .sheet.confirm ul:has(li:only-child) li {
        padding: 0;
      }
      .sheet.confirm .inside {
        padding-block: var(--sl-spacing-small);
      }
      @media (max-width: 767px) {
        .sheet {
          position: fixed;
          inset: 0;
          z-index: var(--sl-z-index-dialog);
          width: 100%;
          height: 100dvh;
          max-height: 100dvh !important;
          max-width: none;
        }
        .inside {
          flex: 1;
          align-content: start;
        }
        footer {
          padding-bottom: max(
            var(--sl-spacing-medium),
            env(safe-area-inset-bottom)
          );
        }
      }
      sl-button.pending {
        opacity: 0.7;
      }
      .stack {
        grid-template-columns: minmax(0, 1fr);
      }
      .estimate,
      .sizes {
        display: grid;
        gap: var(--sl-spacing-small);
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .estimate {
        padding: var(--sl-spacing-medium);
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      .sizes {
        grid-template-columns: repeat(3, minmax(0, 1fr));
      }
      .sizes b {
        display: block;
        color: var(--sl-color-neutral-1000);
      }
      @media (max-width: 600px) {
        .sizes {
          grid-template-columns: 1fr;
        }
      }
      .meta {
        display: block;
      }
      li {
        border-bottom: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-2x-small);
      }
      li:last-child {
        border-bottom: none;
      }
      .row-end .grow {
        margin-right: auto;
      }
      li > span {
        min-width: 0;
      }
      .placeholder {
        height: 2.5rem;
        background: var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
      }
      header {
        border-bottom: 1px solid
          var(--console-border-color, var(--sl-color-neutral-200));
      }
      footer {
        border-top: 1px solid
          var(--console-border-color, var(--sl-color-neutral-200));
        display: flex;
        justify-content: flex-end;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
      }
      footer .grow {
        margin-right: auto;
      }
      .eyebrow {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        text-transform: uppercase;
        letter-spacing: 0.06em;
      }
      h1 {
        margin: 0;
        font-size: var(--console-text-section);
        font-weight: 600;
      }
      .stack {
        display: grid;
        gap: var(--sl-spacing-medium);
        min-width: 0;
      }
      p {
        margin: 0;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      b.name {
        display: block;
      }
      label.field {
        display: grid;
        gap: var(--sl-spacing-2x-small);
        font-weight: 600;
        min-width: 0;
      }
      select,
      input[type='search'] {
        font: inherit;
        font-weight: 400;
        color: var(--sl-input-color);
        background: var(--sl-input-background-color);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-input-border-radius-medium);
        padding: var(--sl-spacing-x-small);
        width: 100%;
        min-width: 0;
        box-sizing: border-box;
      }
      select {
        ${selectArrowStyles}
      }
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
        display: grid;
        gap: var(--sl-spacing-2x-small);
        max-height: 18rem;
        overflow: auto;
      }
      li {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        justify-content: space-between;
        min-height: 2rem;
        min-width: 0;
      }
      console-windowed-list {
        --console-list-height: 15rem;
      }
      li {
        content-visibility: auto;
        contain-intrinsic-block-size: auto 3rem;
      }
      .row-end {
        display: flex;
        gap: var(--sl-spacing-x-small);
        align-items: center;
        flex-wrap: wrap;
        justify-content: flex-end;
      }
      [role='alert'] {
        color: var(--sl-color-danger-600);
      }
      a {
        color: var(--console-link-color, var(--sl-color-primary-600));
      }
      @media (max-width: 767px), (pointer: coarse) {
        .sheet.confirm li:has(.review-actions) {
          row-gap: 0;
        }
        .sheet.confirm .review-actions {
          order: 1;
          flex-basis: 100%;
        }
        .review-actions sl-button::part(base) {
          align-items: center;
        }
        .sheet {
          max-height: calc(100dvh - 8rem);
          margin: 0;
          border-radius: 0;
        }
        li {
          min-height: 44px;
          flex-wrap: wrap;
        }
        .inside,
        header,
        footer {
          padding: var(--sl-spacing-medium);
        }
        a,
        sl-checkbox::part(base) {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
        select,
        input[type='search'],
        sl-button::part(base) {
          min-height: 44px;
        }
        footer {
          position: sticky;
          bottom: 0;
          background: var(--console-surface-raised);
        }
      }
    `,
  ];

  @state() private loading = true;
  @state() private busy = false;
  @state() private error = '';
  @state() private blocked = '';
  @state() private step = 0;
  @state() private draft: Draft = {
    tracker: '',
    projects: [],
    model: '',
    trigger: 'opened',
    step: 0,
    flows: [],
    requests: {},
  };
  @state() private query = '';
  /** Why a draft from the Preloop agent was not applied. */
  @state() private draftNote = '';
  private offered: Record<string, string> | null = null;
  /** Ids behind the offered names, when the page was already open. */
  private offeredIds: Record<string, string> = {};
  @state() private confirmed = false;
  @state() private coverage:
    (ReviewCoverage & { privacy: PresetPrivacy }) | null = null;
  private presetId = '';
  @state() private outcomes: Record<string, Outcome> = {};
  @state() private receipts: Record<string, ReviewReceipts> = {};
  @state() private minutes: number | null = null;
  private hiddenTrackers = '';
  private trackers: Tracker[] = [];
  @state() private projects: ReviewProject[] = [];
  @state() private matched = 0;
  @state() private offset = 0;
  private preferred = '';
  @state() private paging = false;
  @state() private pageError = '';
  @state() private receiptErrors: Record<string, string> = {};
  @state() private choices?: ReviewerChoices;
  private choiceRead?: AbortController;
  @state() private estimateError = '';
  @state() private selectedSample = '';
  private unbind?: () => void;
  private stopEntry?: () => void;
  private readGeneration = 0;
  private pageGeneration = 0;
  private searchTimer?: ReturnType<typeof setTimeout>;
  private canConnect = false;
  private canEdit = false;
  private canViewCost = false;
  private models: AIModel[] = [];
  private modelReason = '';
  private canAddModel = false;
  private key = '';
  private timer?: ReturnType<typeof setInterval>;
  private generation = 0;

  connectedCallback(): void {
    super.connectedCallback();
    // This page draws its own heading rather than view-header, so it names
    // the tab itself; otherwise the tab keeps the marketing default.
    document.title = pageTitle('Set up review');
    document.addEventListener('visibilitychange', this.onVisibility);
    this.unbind = currentConsoleSession()?.cache.onDispose(() => this.revoke());
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    document.removeEventListener('visibilitychange', this.onVisibility);
    this.stopEntry?.();
    this.cancelReads();
    this.unbind?.();
  }

  private cancelReads(): void {
    ++this.generation;
    ++this.pageGeneration;
    this.choiceRead?.abort();
    ++this.readGeneration;
    clearTimeout(this.searchTimer);
    this.stopPolling();
  }

  private revoke(): void {
    this.cancelReads();
    this.blocked =
      'You cannot create flows or see this repository. Ask an administrator for access.';
    this.loading = this.busy = this.confirmed = false;
    this.coverage = null;
    this.projects = [];
    this.choices = undefined;
    this.models = [];
    this.hiddenTrackers = '';
    this.trackers = [];
    this.receipts = {};
    this.outcomes = {};
    this.error = '';
  }

  protected firstUpdated(): void {
    const body = this.shadowRoot?.querySelector<HTMLElement>('.inside');
    if (body) this.stopEntry = enterConsolePage(body);
    // The frame focuses this title on a full load or a page change.
    this.dispatchEvent(
      new CustomEvent('console-view-heading-ready', {
        bubbles: true,
        composed: true,
      })
    );
    void this.load();
  }

  protected updated(changed: Map<string, unknown>): void {
    if (!this.isConnected) return;
    if (changed.has('step') || changed.has('loading') || changed.has('blocked'))
      document.title = pageTitle(
        this.blocked ? 'Set up review' : 'Set up review · ' + STEPS[this.step]
      );
    if (
      (changed.has('step') || (changed.has('loading') && this.step > 0)) &&
      !this.loading
    ) {
      const body = this.shadowRoot?.querySelector<HTMLElement>('.inside');
      if (body) body.scrollTop = 0;
      this.shadowRoot
        ?.querySelector<HTMLElement>('#review-title')
        ?.focus({ preventScroll: true });
    }
  }

  private readonly onVisibility = () => {
    if (document.visibilityState === 'visible' && this.step === 3)
      void this.refreshReceipts();
  };

  private save(): void {
    try {
      sessionStorage.setItem(
        this.key,
        JSON.stringify({ ...this.draft, step: this.step })
      );
    } catch {
      /* Storage is optional. */
    }
  }

  private restore(): Partial<Draft> {
    try {
      return JSON.parse(sessionStorage.getItem(this.key) || '{}') || {};
    } catch {
      return {};
    }
  }

  private async load(): Promise<void> {
    this.cancelReads();
    const generation = this.generation;
    this.loading = true;
    this.choices = undefined;
    this.estimateError = '';
    this.busy = this.confirmed = false;
    this.coverage = null;
    this.outcomes = {};
    this.receipts = {};
    this.offset = 0;
    this.query = '';
    this.error = '';
    this.blocked = '';
    try {
      const user = await getUserProfile();
      if (generation !== this.generation) return;
      this.canConnect = hasPermission(user.permissions, 'create_trackers');
      this.canEdit = hasPermission(user.permissions, 'edit_flows');
      this.canViewCost = hasPermission(user.permissions, 'view_cost');
      const missing = REVIEW_PERMISSIONS.filter(
        (key) => !hasPermission(user.permissions, key)
      );
      if (missing.length) {
        this.blocked =
          'You cannot create flows or see this repository. Ask an administrator for permission to ' +
          missing.map((k) => k.replace(/_/g, ' ')).join(', ') +
          '.';
        return;
      }
      this.canAddModel = hasPermission(user.permissions, 'create_ai_models');
      this.key = 'review-setup:' + user.account_id + ':' + user.id;
      const scope = currentConsoleSession()?.cache.scope;
      if (scope) this.key += ':' + scope.person;
      const [catalog, trackers, models, account] = await Promise.all([
        getFlowPresetSummaries(),
        getTrackers(),
        getAIModels(),
        getAccountOrganization(),
      ]);
      if (generation !== this.generation) return;
      const summary = catalog.find(
        (p: { slug?: string; account_id?: string | null }) =>
          p.slug === REVIEW_SLUG && !p.account_id
      );
      const privacy = summary && (await readPresetPrivacy(summary.id));
      if (generation !== this.generation) return;
      if (!privacy) {
        this.blocked =
          'The built-in pull request reviewer with delivery verification is unavailable. Ask an administrator to update the preset catalog.';
        return;
      }
      this.presetId = summary.id;
      const { visible, summary: hidden } = reviewTrackers(trackers);
      this.hiddenTrackers = hidden;
      this.trackers = visible.sort(
        (a, b) =>
          a.name.localeCompare(b.name) ||
          a.tracker_type.localeCompare(b.tracker_type) ||
          a.id.localeCompare(b.id)
      );
      this.minutes = account.hosted_minutes_remaining ?? null;
      this.models = (models as AIModel[]).filter((m) =>
        supportsReviewer({ ...m, unpriced: false })
      );
      this.modelReason =
        (models as AIModel[]).find(
          (m) => m.executor_eligibility?.hosted?.message
        )?.executor_eligibility?.hosted?.message ||
        `Add a model available for ${this.runLocation.installation ? 'review' : 'hosted review'}.`;
      const saved = this.restore();
      // A draft opened from the Preloop agent chooses the repository it
      // names, or searches for it, and never replaces entries in progress.
      const offered = takeDraft('review.setup', currentConsoleSession()?.cache);
      const inProgress = !!(
        saved.step ||
        saved.projects?.length ||
        saved.flows?.length
      );
      this.offered = inProgress ? offered : null;
      this.draftNote = offered && inProgress ? KEPT_NOTE : '';
      const url = new URL(location.href);
      const returned =
        url.searchParams.get('setup') === 'reviews' &&
        saved.step !== 3 &&
        !(offered && inProgress);
      const modelId = returned ? url.searchParams.get('ai_model_id') : null;
      const trackerId = returned ? url.searchParams.get('trackerId') : null;
      const projectId = trackerId ? url.searchParams.get('project') : null;
      const tracker =
        this.trackers.find((t) => t.id === trackerId)?.id ||
        this.trackers.find((t) => t.id === saved.tracker)?.id ||
        this.trackers[0]?.id ||
        '';
      const preferredModel = modelId || saved.model;
      this.models.sort(
        (a, b) =>
          Number(b.id === preferredModel) - Number(a.id === preferredModel) ||
          Number(!!b.is_default) - Number(!!a.is_default) ||
          a.name.localeCompare(b.name) ||
          a.id.localeCompare(b.id)
      );
      this.draft = {
        tracker,
        projects: [],
        model: this.models.find((m) => m.id === preferredModel)?.id || '',
        trigger:
          (offered && !inProgress && offered.trigger
            ? offered.trigger
            : saved.trigger) === 'updates'
            ? 'updates'
            : 'opened',
        step: 0,
        flows: Array.isArray(saved.flows) ? saved.flows : [],
        requests:
          saved.requests && typeof saved.requests === 'object'
            ? saved.requests
            : {},
      };
      this.preferred = tracker === trackerId ? projectId || '' : '';
      if (offered && !inProgress && offered.repository && !projectId)
        this.query = offered.repository;
      if (tracker && saved.step !== 3) {
        void this.readChoices(preferredModel);
        await this.readPage();
      }
      if (generation !== this.generation) return;
      const returnedProject =
        projectId &&
        tracker === trackerId &&
        (this.projects.find(
          (row) => row.tracker_id === tracker && row.id === projectId
        ) ??
          this.projects.find(
            (row) => row.tracker_id === tracker && row.identifier === projectId
          ));
      this.draft = {
        ...this.draft,
        projects: returnedProject
          ? [returnedProject.id]
          : !trackerId &&
              saved.tracker === tracker &&
              Array.isArray(saved.projects)
            ? saved.projects
            : [],
      };
      if (projectId && !returnedProject)
        this.error =
          'That project is unavailable or outside this tracker. Choose a repository.';
      // Waiting for the first review survives reload. Earlier steps resume
      // without the rights confirmation.
      if (this.draft.flows.length && saved.step === 3) {
        this.step = 3;
        void this.refreshReceipts();
      } else {
        this.step = this.draft.projects.length
          ? Math.min(saved.step ?? 0, 1)
          : 0;
        if (trackerId || modelId) {
          if (trackerId) this.step = 0;
          this.confirmed = false;
          if (trackerId && trackerId !== tracker)
            this.error =
              'That tracker is unavailable. Choose a connected tracker.';
          this.save();
          for (const key of ['ai_model_id', 'trackerId', 'project'])
            url.searchParams.delete(key);
          history.replaceState(history.state, '', url);
        }
      }
    } catch {
      if (generation !== this.generation) return;
      this.error = 'Could not load choices. Retry to keep your entries.';
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private async readPage(cursor = 0): Promise<void> {
    const preferred = this.preferred;
    clearTimeout(this.searchTimer);
    const generation = ++this.pageGeneration;
    const tracker = this.draft.tracker;
    const search = this.query.trim();
    const cache = currentConsoleSession()?.cache;
    const query = {
      resource: 'review-projects',
      filters: { tracker, search, preferred, cursor },
    };
    const load = async (signal?: AbortSignal) => {
      const [page, counts] = await Promise.all([
        reviewProjects(tracker, search, cursor, preferred, signal),
        reviewProjectCount(tracker, search, signal),
      ]);
      if (
        !Array.isArray(page.items) ||
        page.items.some((item) => item.tracker_id !== tracker) ||
        !Number.isInteger(counts.matched)
      )
        throw new Error('Invalid project list');
      return { projects: page.items, matched: counts.matched };
    };
    this.pageError = '';
    this.paging = true;
    const previous = cursor ? this.projects.slice(0, cursor) : [];
    try {
      const cached = cache?.read(query, load);
      if (cached?.hit) {
        this.projects = [...previous, ...cached.hit.value.projects];
        this.matched = cached.hit.value.matched;
        const saved = this.restore();
        if (!preferred && !saved.step && !saved.projects?.length)
          this.loading = false;
      } else if (!cursor) this.projects = [];
      const result = await (cached?.refresh ?? load());
      if (generation !== this.pageGeneration) return;
      const merged = [...previous, ...result.projects];
      if (
        new Set(merged.map((row) => row.id)).size !== merged.length ||
        (result.matched > cursor && !result.projects.length)
      ) {
        this.pageError =
          'The repository list changed. Refresh before continuing.';
        return;
      }
      this.projects = merged;
      this.matched = result.matched;
    } catch (error) {
      if (generation !== this.pageGeneration) return;
      if (
        error instanceof RepairApiError &&
        [401, 403, 404].includes(error.status)
      ) {
        this.revoke();
        return;
      }
      this.pageError = 'Could not read repositories.';
    } finally {
      if (generation === this.pageGeneration) this.paging = false;
    }
  }

  /**
   * Take a suggestion while this page is open. True when another repository
   * is already chosen here: that choice stays until the person replaces it.
   */
  suggest(
    values: Record<string, string>,
    ids: Record<string, string> = {}
  ): boolean {
    const { projects, tracker } = this.draft;
    const other =
      (!!ids.repository && !projects.includes(ids.repository)) ||
      (!!ids.tracker && tracker !== ids.tracker);
    if (this.loading || !projects.length || !other) return false;
    this.offered = values;
    this.offeredIds = ids;
    this.draftNote = KEPT_NOTE;
    return true;
  }

  /**
   * Replace the setup in progress with the values the agent suggested. The
   * address still names the tracker and the repository.
   */
  private useDraft = (): void => {
    const { offered } = this;
    const scope = currentConsoleSession()?.cache;
    if (!offered || !scope || this.busy || this.loading) return;
    const url = new URL(location.href);
    const { tracker, repository } = this.offeredIds;
    if (tracker) {
      url.searchParams.set('setup', 'reviews');
      url.searchParams.set('trackerId', tracker);
      url.searchParams.delete('project');
      if (repository) url.searchParams.set('project', repository);
      history.replaceState(history.state, '', url);
    }
    this.offeredIds = {};
    sessionStorage.removeItem(this.key);
    offerDraft('review.setup', scope, offered);
    void this.load();
  };

  /** Switch to the tracker with this id, unless that drops a choice made here. */
  private fillTracker = (_name: string, id?: string): boolean => {
    if (!id || this.draft.tracker === id) return !!id;
    if (
      this.draft.projects.length ||
      !this.trackers.some((tracker) => tracker.id === id)
    )
      return false;
    this.update_({ tracker: id, projects: [] });
    return true;
  };

  /** Tick the repository the agent named, or search for it by its name. */
  private fillRepository = (name: string, id?: string): boolean => {
    if (id && this.draft.projects.includes(id)) return true;
    if (this.paging || this.pageError) return false;
    if (id && this.projects.some((row) => row.id === id)) {
      this.toggle(id, true);
      return true;
    }
    if (this.query !== name) {
      this.query = name;
      void this.readPage();
    }
    return !id;
  };

  private async selectAll(): Promise<void> {
    const generation = ++this.pageGeneration;
    const ids = new Set<string>();
    this.paging = true;
    try {
      let cursor: number | null = 0;
      while (cursor !== null) {
        const page = await reviewProjects(
          this.draft.tracker,
          this.query.trim(),
          cursor,
          this.preferred
        );
        if (generation !== this.pageGeneration) return;
        for (const row of page.items) {
          if (row.tracker_id !== this.draft.tracker) throw new Error();
          ids.add(row.id);
        }
        const next: number | null =
          page.nextCursor === null ? null : Number(page.nextCursor);
        if (next !== null && (!Number.isInteger(next) || next <= cursor))
          throw new Error();
        cursor = next;
      }
      if (ids.size !== this.matched) throw new Error();
      this.update_({
        projects: [...new Set([...this.draft.projects, ...ids])],
      });
    } catch (error) {
      if (generation !== this.pageGeneration) return;
      if (
        error instanceof RepairApiError &&
        [401, 403].includes(error.status)
      ) {
        this.revoke();
        return;
      }
      this.pageError =
        'The repository list changed. Refresh before selecting all.';
    } finally {
      if (generation === this.pageGeneration) this.paging = false;
    }
  }

  private get eligibleModels(): AIModel[] {
    const choices = this.choices;
    return choices
      ? this.models.filter((m) =>
          Object.prototype.hasOwnProperty.call(choices, m.id)
        )
      : [];
  }

  private async readChoices(preferred = this.draft.model): Promise<void> {
    this.choiceRead?.abort();
    const read = (this.choiceRead = new AbortController());
    this.choices = undefined;
    this.estimateError = '';
    if (this.exhausted) return;
    try {
      const choices: ReviewerChoices = {};
      for (let offset = 0; offset < this.models.length; offset += SHOWN) {
        const ids = this.models.slice(offset, offset + SHOWN).map((m) => m.id);
        const page = await readReviewerChoices(
          this.draft.tracker,
          ids,
          read.signal
        );
        if (read.signal.aborted) return;
        if (!page.choices) throw new Error();
        for (const id of ids)
          if (Object.prototype.hasOwnProperty.call(page.choices, id))
            choices[id] = this.canViewCost ? page.choices[id] : null;
      }
      // A newer grant check can supersede a cached profile.
      if (Object.values(choices).includes(null)) {
        this.canViewCost = false;
        for (const id of Object.keys(choices)) choices[id] = null;
      }
      this.choices = choices;
      const eligible = this.eligibleModels;
      if (!eligible.some((m) => m.id === this.draft.model)) {
        const replacement = preferred
          ? undefined
          : eligible.find((m) => m.is_default) ||
            (eligible.length === 1 ? eligible[0] : undefined);
        if (preferred)
          this.error = `That model is unavailable for ${this.runLocation.installation ? 'review' : 'hosted review'}. Choose an eligible model.`;
        this.draft = {
          ...this.draft,
          model: replacement?.id || '',
          requests: {},
        };
        this.confirmed = false;
      }
    } catch (error) {
      if (read.signal.aborted) return;
      if (
        error instanceof RepairApiError &&
        [401, 403].includes(error.status)
      ) {
        this.revoke();
        return;
      }
      this.estimateError = 'Could not check reviewer eligibility and prices.';
    }
  }

  private pagination(total: number, go: (offset: number) => void) {
    if (total <= SHOWN) return nothing;
    return html`<div class="row-end">
      <span class="meta grow"
        >${this.offset + 1}–${Math.min(this.offset + SHOWN, total)} of
        ${total}</span
      >
      <sl-button
        size="small"
        ?disabled=${!this.offset || this.busy || this.paging}
        @click=${() => go(this.offset - SHOWN)}
        >Previous</sl-button
      >
      <sl-button
        size="small"
        ?disabled=${this.offset + SHOWN >= total || this.busy || this.paging}
        @click=${() => go(this.offset + SHOWN)}
        >Next</sl-button
      >
    </div>`;
  }

  private repoName(project: ReviewProject): string {
    return project.name.includes('/')
      ? project.name
      : project.organization + '/' + project.name;
  }

  private get exhausted(): boolean {
    return this.minutes != null && this.minutes <= 0;
  }

  /** Any change clears the rights confirmation and the coverage read. */
  private update_(patch: Partial<Draft>): void {
    if (!('requests' in patch)) {
      ++this.generation;
      this.busy = false;
      this.error = '';
      this.outcomes = {};
      this.coverage = null;
      if ('tracker' in patch || 'model' in patch || 'trigger' in patch)
        patch.requests = {};
    }
    this.draft = { ...this.draft, ...patch };
    if ('tracker' in patch) {
      this.preferred = '';
      this.query = '';
      void this.readChoices();
      void this.readPage();
    }
    this.confirmed = false;
    if ('tracker' in patch || 'projects' in patch || 'trigger' in patch)
      this.coverage = null;
    this.save();
  }

  private toggle(id: string, on: boolean): void {
    const set = new Set(this.draft.projects);
    if (on) set.add(id);
    else set.delete(id);
    this.update_({ projects: [...set] });
  }

  private async checkCoverage(): Promise<void> {
    if (
      this.busy ||
      !this.eligibleModels.some((m) => m.id === this.draft.model)
    )
      return;
    const generation = ++this.generation;
    this.choiceRead?.abort();
    this.busy = true;
    this.error = '';
    this.confirmed = false;
    this.outcomes = {};
    const { tracker, projects, model, trigger } = this.draft;
    try {
      let coverage: ReviewCoverage | undefined;
      for (let i = 0; i < projects.length; i += SHOWN) {
        const ids = projects.slice(i, i + SHOWN);
        const page = await readReviewCoverage(tracker, ids, trigger, model);
        if (generation !== this.generation) return;
        if (
          page.repositories.length !== ids.length ||
          ids.some(
            (id) => !page.repositories.some((row) => row.project_id === id)
          )
        )
          throw new Error();
        if (!coverage) coverage = page;
        else {
          if (
            page.preset_id !== coverage.preset_id ||
            page.events.join() !== coverage.events.join()
          )
            throw new Error();
          coverage.repositories.push(...page.repositories);
        }
      }
      if (!coverage) throw new Error();
      // The plan binds the preset revision, but coverage only returns its ID.
      // Refresh after the check so a long-lived draft cannot show old choices.
      const privacy =
        coverage.preset_id === this.presetId
          ? await readPresetPrivacy(this.presetId).catch(() => undefined)
          : undefined;
      if (generation !== this.generation) return;
      if (!privacy) {
        this.error =
          'Could not verify the reviewer preset. Retry before enabling.';
        return;
      }
      this.coverage = { ...coverage, privacy };
      if (this.canViewCost)
        this.choices = { ...this.choices, [model]: coverage.estimate };
      this.selectedSample = '';
      this.offset = 0;
      this.step = 2;
      this.save();
    } catch (error) {
      if (generation !== this.generation) return;
      if (
        error instanceof RepairApiError &&
        [401, 403].includes(error.status)
      ) {
        this.revoke();
        return;
      }
      if (error instanceof RepairApiError && error.status === 422)
        void this.readChoices();
      this.error =
        error instanceof RepairApiError
          ? error.message
          : 'Could not check existing reviewers. Try again before enabling.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private get uncovered(): string[] {
    const rows = this.coverage?.repositories ?? [];
    return rows
      .filter(
        (r) =>
          r.state === 'uncovered' &&
          !r.blocker &&
          r.plan_digest &&
          r.samples?.length &&
          !this.outcomes[r.project_id]
      )
      .map((r) => r.project_id);
  }

  private async enable(only?: string[]): Promise<void> {
    if (this.busy || !this.confirmed || !this.draft.model) return;
    const generation = ++this.generation;
    const plans = new Map(
      this.coverage?.repositories.map((row) => [row.project_id, row])
    );
    this.busy = true;
    this.error = '';
    try {
      const account = await getAccountOrganization();
      if (generation !== this.generation) return;
      this.minutes = account.hosted_minutes_remaining ?? null;
      if (this.exhausted) {
        this.confirmed = false;
        this.error =
          'Hosted minutes are exhausted. Ask your account administrator to restore hosted compute.';
        return;
      }
      const targets = only ?? this.uncovered;
      // One request id per repository, kept across reloads and retries.
      const requests = { ...this.draft.requests };
      for (const id of targets) requests[id] ??= newRequestId();
      this.update_({ requests });
      this.confirmed = true;
      const outcomes = { ...this.outcomes };
      for (const projectId of targets) {
        const plan = plans.get(projectId);
        if (
          generation !== this.generation ||
          !plan?.plan_digest ||
          plan.blocker ||
          plan.state !== 'uncovered'
        )
          return;
        try {
          const result = await enableReview({
            request_id: requests[projectId]!,
            tracker_id: this.draft.tracker,
            project_id: projectId,
            ai_model_id: this.draft.model,
            trigger: this.draft.trigger,
            rights_confirmed: true,
            plan_digest: plan.plan_digest,
          });
          if (generation !== this.generation) return;
          outcomes[projectId] = { state: result.state, flowId: result.flow_id };
          this.draft = {
            ...this.draft,
            flows: [...new Set([...this.draft.flows, result.flow_id])],
          };
          this.save();
        } catch (error) {
          if (generation !== this.generation) return;
          if (
            error instanceof RepairApiError &&
            [401, 403].includes(error.status)
          ) {
            this.revoke();
            return;
          }
          const detail =
            error instanceof RepairApiError ? error.detail : undefined;
          const reviewer =
            detail && typeof detail === 'object' && 'reviewer' in detail
              ? (detail as { reviewer: ReviewerRef }).reviewer
              : undefined;
          if (
            error instanceof RepairApiError &&
            ((error.status === 409 && !reviewer) ||
              [404, 412, 422].includes(error.status))
          ) {
            this.confirmed = false;
            this.error = error.message;
            this.coverage = null;
            this.step = 1;
            void this.readChoices();
            this.save();
            return;
          }
          outcomes[projectId] =
            error instanceof RepairApiError && error.status === 409
              ? { state: 'conflict', reviewer, message: error.message }
              : {
                  state: 'failed',
                  message:
                    error instanceof Error
                      ? error.message
                      : 'Could not enable.',
                };
        }
        this.outcomes = { ...outcomes };
      }
      const flows = Object.values(outcomes)
        .map((o) => o.flowId)
        .filter((id): id is string => !!id);
      const failed = Object.values(outcomes).some((o) => o.state === 'failed');
      this.draft = {
        ...this.draft,
        flows: [...new Set([...this.draft.flows, ...flows])],
      };
      if (
        flows.length &&
        !failed &&
        !Object.values(outcomes).some((o) => o.state === 'conflict')
      ) {
        await this.showReceipts();
      } else {
        this.save();
      }
    } catch {
      if (generation !== this.generation) return;
      this.confirmed = false;
      this.error = 'Could not verify or enable the reviewer. Try again.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async showReceipts(): Promise<void> {
    this.offset = 0;
    this.step = 3;
    this.confirmed = false;
    this.save();
    await this.refreshReceipts();
  }

  private async refreshReceipts(): Promise<void> {
    if (
      document.visibilityState !== 'visible' ||
      this.step !== 3 ||
      !this.isConnected
    )
      return;
    const generation = ++this.readGeneration;
    const flows = this.draft.flows.slice(this.offset, this.offset + SHOWN);
    const results = await Promise.allSettled(
      flows.map((id) => readReviewReceipts(id))
    );
    if (generation !== this.readGeneration || this.step !== 3) return;
    const receipts: Record<string, ReviewReceipts> = {};
    const errors: Record<string, string> = {};
    results.forEach((result, index) => {
      const id = flows[index]!;
      if (result.status === 'fulfilled' && result.value.flow_id === id)
        receipts[id] = result.value;
      else {
        const reason = result.status === 'rejected' ? result.reason : null;
        errors[id] =
          reason instanceof RepairApiError &&
          [401, 403, 404].includes(reason.status)
            ? 'This reviewer is outside your access.'
            : 'Could not read this receipt. Check again.';
      }
    });
    this.receipts = receipts;
    this.receiptErrors = errors;
    if (flows.every((id) => receipts[id]?.first_posted || errors[id]))
      this.stopPolling();
    else this.startPolling();
  }

  private startPolling(): void {
    if (this.timer) return;
    this.timer = setInterval(() => {
      // Poll only while visible.
      if (document.visibilityState === 'visible' && this.step === 3)
        void this.refreshReceipts();
    }, POLL_MS);
  }

  private stopPolling(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = undefined;
  }

  private connectHref(): string {
    const params = new URLSearchParams({
      dialog: 'connect',
      returnTo:
        location.pathname === '/console/flows/new'
          ? location.pathname + location.search + location.hash
          : '/console/flows/new?setup=reviews',
    });
    return consoleHref('/console/trackers') + '?' + params;
  }

  /** Shared chip colours: Allowed green, warnings amber, failures red. */
  private chip(
    label: string,
    tone: 'success' | 'warning' | 'danger' | 'neutral' = 'neutral'
  ) {
    switch (tone) {
      case 'success':
        return html`<sl-badge class="chip" pill variant="success"
          >${label}</sl-badge
        >`;
      case 'warning':
        return html`<sl-badge class="chip" pill variant="warning"
          >${label}</sl-badge
        >`;
      case 'danger':
        return html`<sl-badge class="chip" pill variant="danger"
          >${label}</sl-badge
        >`;
      default:
        return html`<sl-badge class="chip" pill variant="neutral"
          >${label}</sl-badge
        >`;
    }
  }

  private renderRepository() {
    const hint = this.hiddenTrackers
      ? html`<p class="meta">
          ${this.hiddenTrackers}. In
          <a href=${consoleHref('/console/trackers')}>Trackers</a>, reactivate
          inactive code hosts or repair invalid connections and validate again.
          Ask an admin if needed.
        </p>`
      : nothing;
    if (!this.trackers.length)
      return html`<div class="stack">
        ${hint}
        <p>Reviews need a repository and reviewer model. No agent install.</p>
        <p>
          ${this.canConnect ? html`<a href=${this.connectHref()}>Connect a tracker</a>` : 'Ask an administrator to connect a tracker'}.
          GitHub, GitLab, Azure DevOps or Bitbucket. You return here with your
          choices kept.
        </p>
      </div>`;
    const selected = new Set(this.draft.projects);
    const label = (t: Tracker) =>
      t.name + ' · ' + REVIEW_PROVIDERS[t.tracker_type.toLowerCase()];
    const duplicates = duplicateLabels(this.trackers.map(label));
    return html`<div class="stack">
      <div>
        <div class="row-end">
          <b class="name grow"
            >${this.runLocation.installation ? 'Pull request review' : 'Hosted review'}</b
          >
          ${this.canConnect && this.projects.length ? html`<a href=${this.connectHref()} @click=${() => this.save()}>Connect a tracker</a>` : nothing}
        </div>
        <span class="meta">No agent install. No unrelated setup prompts.</span>
      </div>
      <label class="field"
        >Tracker
        <select
          data-agent-field="tracker"
          .fillFromAgent=${this.fillTracker}
          @change=${(event: Event) =>
            this.update_({
              tracker: (event.target as HTMLSelectElement).value,
              projects: [],
            })}
        >
          ${this.trackers.map(
            (t) =>
              html`<option
                value=${t.id}
                .selected=${t.id === this.draft.tracker}
              >
                ${label(t)}${duplicates.has(label(t)) ? ' · ' + (t.oauth_installation_id || t.id).slice(0, 8) : ''}
              </option>`
          )}
        </select>
      </label>
      ${hint}
      ${
        this.projects.length || this.query || this.paging || this.pageError
          ? html`<label class="field"
                >Repositories
                <input
                  type="search"
                  data-agent-field="repository"
                  .fillFromAgent=${this.fillRepository}
                  placeholder="Find a repository"
                  .value=${this.query}
                  @input=${(event: Event) => {
                    this.query = (event.target as HTMLInputElement).value;
                    ++this.pageGeneration;
                    this.projects = [];
                    this.paging = true;
                    clearTimeout(this.searchTimer);
                    this.searchTimer = setTimeout(
                      () => void this.readPage(),
                      180
                    );
                  }}
              /></label>
              <div data-agent-mark="repository"></div>
              <div class="row-end">
                <span class="meta grow"
                  >${selected.size} selected ·
                  ${this.paging ? '…' : this.matched} matching</span
                >
                <sl-button
                  size="small"
                  ?disabled=${this.paging || !this.matched}
                  @click=${() => void this.selectAll()}
                  >Select all ${this.matched}</sl-button
                >
              </div>
              <console-windowed-list
                embedded
                label="Repositories"
                .rows=${this.projects}
                .fetching=${this.paging}
                .more=${!this.pageError && this.projects.length < this.matched}
                .count=${{ matched: this.matched }}
                @load-more=${() => {
                  if (!this.paging) void this.readPage(this.projects.length);
                }}
                .present=${(p: ReviewProject) => ({
                  id: p.id,
                  name: this.repoName(p),
                  facts: [],
                  href: '',
                  content: html`<label
                    style="display:flex; align-items:center; gap:var(--sl-spacing-small); min-height:var(--hit); overflow-wrap:anywhere"
                  >
                    <input
                      type="checkbox"
                      .checked=${selected.has(p.id)}
                      @change=${(event: Event) => this.toggle(p.id, (event.target as HTMLInputElement).checked)}
                    />
                    <span style="flex:1; min-width:0">${this.repoName(p)}</span>
                    <span
                      style="max-width:52%;color:var(--console-meta-color);font-size:var(--console-text-meta)"
                    >
                      ${hookLabel(p)}
                    </span>
                  </label>`,
                })}
              ></console-windowed-list>
              ${this.pageError ? html`<p role="alert">${this.pageError} <sl-button @click=${() => void this.readPage()}>Refresh</sl-button></p>` : this.paging ? html`<span aria-busy="true">Checking repositories…</span>` : !this.projects.length ? html`<p>No matching repositories.</p>` : nothing} `
          : html`<p>
              No repositories are synced for this tracker.
              ${this.canConnect ? html`<a href=${this.connectHref()}>Connect a tracker</a>` : 'Ask an administrator to connect a tracker'}
              or grant repository access, then return here.
            </p>`
      }
    </div>`;
  }

  private addModelLink() {
    if (!this.canAddModel) return nothing;
    const params = new URLSearchParams({
      dialog: 'add',
      return_to:
        location.pathname === '/console/flows/new'
          ? location.pathname + location.search + location.hash
          : '/console/flows/new?setup=reviews',
    });
    return html`<a
      href=${'/console/models?' + params}
      @click=${() => this.save()}
      >Add a model</a
    >`;
  }

  private renderReviewer() {
    if (this.exhausted)
      return html`<p role="alert">
        Hosted minutes are exhausted. Ask your account administrator to restore
        hosted compute.
      </p>`;
    if (this.estimateError)
      return html`<p role="alert">
        ${this.estimateError}
        <sl-button size="small" @click=${() => void this.readChoices()}
          >Retry</sl-button
        >
      </p>`;
    if (!this.choices)
      return html`<div aria-busy="true">
        Checking reviewer models…
        <div class="placeholder"></div>
      </div>`;
    const models = this.eligibleModels;
    const duplicates = duplicateLabels(models.map((m) => m.name));
    const estimate = this.choices[this.draft.model];
    const selected = models.find((m) => m.id === this.draft.model);
    if (!models.length)
      return html`<p>
        ${this.modelReason} ${this.addModelLink()}
        <a href=${consoleHref('/console/ai-models')}>Manage models</a>
      </p>`;
    return html`<div class="stack">
      <label class="field"
        >Reviewer model
        <select
          @change=${(event: Event) =>
            this.update_({ model: (event.target as HTMLSelectElement).value })}
        >
          ${!this.draft.model ? html`<option value="">Choose a reviewer model</option>` : nothing}
          ${models.map(
            (m) =>
              html`<option value=${m.id} .selected=${m.id === this.draft.model}>
                ${m.name}${duplicates.has(m.name) ? ' · ' + m.provider_name + ' · ' + m.id.slice(0, 8) : ''}
                · can review${this.optionPrice(m.id)}
              </option>`
          )}
        </select>
        <span class="meta"
          >${selected ? selected.provider_name + ' · ' : ''}${selected?.is_default ? 'Account default. ' : ''}${this.runLocation.installation ? 'Runs on this installation.' : 'Available on the hosted runner.'}</span
        >
      </label>
      ${this.addModelLink()}
      ${estimate ? this.renderEstimate(estimate) : nothing}
      ${
        this.canViewCost && this.draft.model
          ? html`<a
              href=${consoleHref('/console/models/' + encodeURIComponent(this.draft.model) + '?tab=usage&range=30d')}
              >Review model usage</a
            >`
          : nothing
      }
      <label class="field"
        >Trigger
        <select
          data-agent-field="trigger"
          @change=${(event: Event) =>
            this.update_({
              trigger: (event.target as HTMLSelectElement)
                .value as ReviewTrigger,
            })}
        >
          <option value="opened" .selected=${this.draft.trigger === 'opened'}>
            On open
          </option>
          <option value="updates" .selected=${this.draft.trigger === 'updates'}>
            On open and updates
          </option>
        </select>
        <span class="meta">Review once or review later changes too.</span>
      </label>
      ${
        this.minutes != null && !this.runLocation.installation
          ? html`<p class="meta">${this.minutes} hosted minutes remaining.</p>`
          : nothing
      }
    </div>`;
  }

  private reviewerLink(ref: ReviewerRef | undefined) {
    if (!ref) return nothing;
    if (ref.hidden || !ref.id)
      return html`<span class="meta"
        >An existing reviewer you cannot see.</span
      >`;
    return html`<a href=${consoleHref(`/console/flows/${ref.id}`)}
      >${this.canEdit ? 'Edit existing' : 'Open reviewer'}${ref.is_enabled === false ? ' (paused)' : ''}</a
    >`;
  }

  private money(value: number, estimate: ReviewCoverage['estimate']): string {
    const format = new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: estimate.currency || 'USD',
      minimumFractionDigits: 2,
      maximumFractionDigits: value < 0.01 ? 6 : 4,
    });
    return value > 0 && value < 0.000001
      ? '<' + format.format(0.000001)
      : format.format(value);
  }

  private optionPrice(id: string): string {
    const estimate = this.choices?.[id];
    return this.canViewCost && estimate
      ? ' · ' + this.priceLabel(estimate)
      : '';
  }

  private amount(value: number, estimate: ReviewCoverage['estimate']): string {
    const digits = value > 0 && value < 0.01 ? 4 : 2;
    const fmt = new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: estimate.currency || 'USD',
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    return value > 0 && value < 0.0001
      ? '<' + fmt.format(0.0001)
      : fmt.format(value);
  }

  private priceLabel(e: ReviewCoverage['estimate']): string {
    if (e.per_review == null) return 'Estimate unavailable';
    if (e.per_review === 0) return "No metered cost at this model's price.";
    const value = e.sizes
      ? this.amount(e.sizes.small, e) + ' to ' + this.amount(e.sizes.large, e)
      : this.amount(e.per_review, e);
    const uncached =
      e.cached_share === null &&
      (e.tier === 'reference' || e.tier === 'own_repriced');
    return (
      'est. ' + value + ' per review' + (uncached ? ' without caching' : '')
    );
  }

  private renderEstimate(e: ReviewCoverage['estimate'], reviewer?: string) {
    if (!this.canViewCost)
      return reviewer ? html`<b class="name">${reviewer}</b>` : nothing;
    const { rate, sizes, low, high, per_review } = e;
    const help: string[] = [];
    const price = (v: number) => this.money(v, e);
    if (rate?.input_per_1m != null && rate.output_per_1m != null) {
      help.push(
        price(rate.input_per_1m) + ' in',
        price(rate.output_per_1m) + ' out'
      );
      if (rate.cached_input_per_1m != null)
        help.push(price(rate.cached_input_per_1m) + ' cached');
    } else if (rate?.blended_per_1m != null)
      help.push(price(rate.blended_per_1m));
    if (help.length) help.push('per 1M tokens');
    if (rate?.request_price != null)
      help.push(price(rate.request_price) + ' per request');
    const headline = this.priceLabel(e).replace(
      /^est\. /,
      sizes ? 'Estimate: ' : 'Estimate: about '
    );
    return html` ${help.length ? html`<span class="meta">Price: ${help.join(', ')}.</span>` : nothing}
      <div class="estimate" aria-live="polite">
        ${reviewer ? html`<span class="meta">${reviewer}</span>` : nothing}
        <b class="name">${headline}</b>
        ${
          per_review && sizes
            ? html`<span class="meta"
                  >About ${this.amount(per_review, e)} for a typical
                  change.</span
                >
                <div class="sizes">
                  ${(['small', 'typical', 'large'] as const).map((k) => html`<span class="meta">${k[0].toUpperCase() + k.slice(1)} change<b>${this.amount(sizes[k], e)} est.</b></span>`)}
                </div>`
            : per_review && low != null && high != null
              ? html`<span class="meta"
                  >Range ${this.amount(low, e)} to
                  ${this.amount(high, e)}.</span
                >`
              : nothing
        }
        <span class="meta">${e.basis}</span>
        ${
          per_review == null
            ? nothing
            : html`<span class="meta"
                  >An estimate, not a quote. The cost of each review depends on
                  the size of the change.</span
                >
                <span class="meta"
                  >${e.limit_usd != null ? 'A review stops at ' + this.amount(e.limit_usd, { ...e, currency: 'USD' }) + '. ' : ''}${this.draft.trigger === 'updates' ? 'With On open and updates, each new push is reviewed again.' : ''}</span
                >`
        }
      </div>`;
  }

  private firstCost(post: NonNullable<ReviewReceipts['first_posted']>) {
    const e = this.coverage?.estimate ?? this.choices?.[this.draft.model];
    if (
      !this.canViewCost ||
      post.estimated_cost == null ||
      e?.per_review == null
    )
      return nothing;
    return html`<span class="meta"
      >First review:
      ${this.amount(post.estimated_cost, { ...e, currency: 'USD' })} est. The
      estimate was
      ${this.priceLabel(e)
        .replace(/^est\. /, '')
        .replace(/\.$/, '')}.</span
    >`;
  }

  private fullSetup(project: string, name?: string): TemplateResult {
    const params = new URLSearchParams({
      preset_id: this.presetId,
      trackerId: this.draft.tracker,
      project,
      ai_model_id: this.draft.model,
      review_trigger: this.draft.trigger,
    });
    return html`<a
      href=${consoleHref('/console/flows/new?' + params)}
      aria-label=${name ? 'Customize in full setup for ' + name : nothing}
      >Customize in full setup</a
    >`;
  }

  private renderPrivacy(
    privacy: PresetPrivacy,
    project?: string
  ): TemplateResult {
    return html`<section aria-label="Preset privacy">
      <div class="row-end">
        <b class="grow">Preset privacy</b>
        ${project && !this.busy ? this.fullSetup(project) : nothing}
      </div>
      <p class="meta">
        ${
          privacy === 'standard'
            ? 'The gateway may send session context to the account’s default model for automatic summaries.'
            : 'Automatic gateway summaries are off.'
        }
        ${
          privacy === 'strict'
            ? 'Strict review requires a zero data retention route. Gateway events omit message bodies and previews.'
            : 'This preset doesn’t require zero data retention. Gateway events may include message content.'
        }
        Preloop can keep review output, logs, tool evidence and proof of
        posting. These records may contain code.
      </p>
    </section>`;
  }

  private renderConfirm() {
    const coverage = this.coverage!;
    const byId = new Map(this.projects.map((p) => [p.id, p]));
    const model = this.models.find((m) => m.id === this.draft.model);
    const trigger =
      this.draft.trigger === 'updates' ? 'On open and updates' : 'On open';
    const rows = coverage.repositories.slice(this.offset, this.offset + SHOWN);
    const sample =
      rows.find((r) => r.project_id === this.selectedSample) ??
      rows.find((r) => r.samples?.length);
    const price = this.canViewCost ? coverage.estimate.per_review : null;
    const uncovered = new Set(this.uncovered);
    const canEnable =
      uncovered.size > 0 ||
      Object.values(this.outcomes).some((o) => o.state === 'failed');
    const sentence = reviewSentence(
      coverage.preview,
      {
        reviewer: this.runLocation.installation
          ? 'The reviewer'
          : 'The hosted reviewer',
        repositories:
          uncovered.size === 1
            ? coverage.repositories.find((r) => uncovered.has(r.project_id))
                ?.name || 'the selected repository'
            : uncovered.size + ' repositories',
        model: model?.name || 'the selected model',
        estimate:
          price == null
            ? 'a cost that depends on usage'
            : this.priceLabel(coverage.estimate)
                .replace(/^est\. /, 'an estimated ')
                .replace(/^No metered cost.*$/, 'no metered cost'),
      },
      sample?.samples
    );
    return html`<div class="stack">
      <ul>
        ${rows.map((row) => {
          const project = byId.get(row.project_id);
          const name =
            row.name ||
            (project ? this.repoName(project) : 'Repository unavailable');
          const showAccess = row.samples?.length && rows.length > 1;
          const customize =
            !this.busy &&
            coverage.repositories.length > 1 &&
            uncovered.has(row.project_id);
          const outcome = this.outcomes[row.project_id];
          const label = outcome
            ? outcome.state === 'created'
              ? this.chip('Enabled', 'success')
              : outcome.state === 'existing'
                ? this.chip('Enabled', 'success')
                : outcome.state === 'conflict'
                  ? this.chip('Overlaps', 'warning')
                  : this.chip('Failed', 'danger')
            : row.blocker
              ? this.chip('Blocked', 'danger')
              : row.state === 'uncovered' &&
                  (!row.samples?.length || !row.plan_digest)
                ? this.chip('Check unavailable', 'warning')
                : row.state === 'uncovered'
                  ? this.chip('Will enable')
                  : row.state === 'covered'
                    ? this.chip('Covered')
                    : row.state === 'paused'
                      ? this.chip('Paused')
                      : row.state === 'partial'
                        ? this.chip('Partly covered', 'warning')
                        : this.chip('Unavailable');
          return html`<li>
            <span
              >${name}
              ${row.blocker ? html`<span class="meta">${row.blocker}</span>` : nothing}
            </span>
            ${
              showAccess || customize
                ? html`<span class="review-actions">
                    ${showAccess ? html`<sl-button size="small" variant="text" @click=${() => (this.selectedSample = row.project_id)}>Review access</sl-button>` : nothing}
                    ${customize ? this.fullSetup(row.project_id, name) : nothing}
                  </span>`
                : nothing
            }
            <span class="row-end"
              >${label}
              ${
                row.state !== 'uncovered'
                  ? (row.reviewers?.map((ref) => this.reviewerLink(ref)) ??
                    nothing)
                  : nothing
              }
              ${
                row.hidden_reviewers && !row.reviewers?.length
                  ? html`<span class="meta"
                      >An existing reviewer you cannot see.</span
                    >`
                  : nothing
              }
              ${
                outcome?.state === 'conflict'
                  ? this.reviewerLink(outcome.reviewer)
                  : nothing
              }
              ${
                outcome?.state === 'failed'
                  ? html`<span class="meta">${outcome.message}</span>`
                  : nothing
              }</span
            >
          </li>`;
        })}
      </ul>
      ${this.pagination(coverage.repositories.length, (offset) => {
        this.offset = offset;
        this.selectedSample = '';
      })}
      ${this.renderEstimate(coverage.estimate, (model?.name ?? 'Model') + ' · ' + trigger)}
      <section class="stack" aria-label="What this allows">
        ${sample?.samples?.length ? html`<what-this-allows review subjectName="PR reviewer" .samples=${sample.samples} .allowCustom=${false}></what-this-allows>` : html`<span class="meta">No new reviewer checked on this page.</span>`}
      </section>
      ${this.draft.flows.length && !this.busy ? html`<sl-button @click=${() => void this.showReceipts()}>View receipts</sl-button>` : nothing}
      ${
        canEnable
          ? html`<p class="meta">
                ${sentence || 'The reviewer will request the diff and try to post comments on matching pull requests.'}
                The provider checks access.
                ${this.runLocation.installation ? 'Each review runs on this installation and may incur model charges.' : 'Each review uses hosted minutes and may incur model charges.'}
              </p>
              ${this.renderPrivacy(coverage.privacy, coverage.repositories.length === 1 && uncovered.size ? rows[0]?.project_id : undefined)}
              <sl-checkbox
                .checked=${this.confirmed}
                ?disabled=${this.busy}
                @sl-change=${(event: Event) =>
                  (this.confirmed = (event.target as HTMLInputElement).checked)}
                >I confirm this sign-in can post reviews.</sl-checkbox
              >`
          : html`<p>No new reviewers can be enabled for this selection.</p>`
      }
    </div>`;
  }

  private postedLink(): string | undefined {
    for (const id of this.draft.flows.slice(this.offset, this.offset + SHOWN)) {
      const url = this.receipts[id]?.first_posted?.review_url;
      if (url && /^https:\/\//i.test(url)) return url;
    }
    return undefined;
  }

  private renderReceipt() {
    const flows = this.draft.flows.slice(this.offset, this.offset + SHOWN);
    const unavailable = flows.some((id) => this.receiptErrors[id]);
    const postedCount = flows.filter(
      (id) => this.receipts[id]?.first_posted
    ).length;
    return html`<div class="stack">
      <div>
        <b class="name"
          >${postedCount ? 'First review posted' : unavailable ? 'Receipt unavailable' : 'Waiting for the first review'}</b
        >
        <span class="meta"
          >${postedCount ? 'The tracker confirmed delivery. Open the review or inspect the run.' : 'A review counts only after the tracker confirms delivery.'}</span
        >
      </div>
      <sl-button
        size="small"
        @click=${() => {
          ++this.readGeneration;
          this.stopPolling();
          this.step = this.offset = 0;
          this.draft = { ...this.draft, projects: [], requests: {}, flows: [] };
          this.receipts = {};
          this.coverage = null;
          this.outcomes = {};
          this.query = '';
          this.save();
          if (this.draft.tracker) {
            void this.readChoices();
            void this.readPage();
          }
        }}
        >Set up another review</sl-button
      >
      <ul aria-live="polite">
        ${flows.map((id) => {
          const receipts = this.receipts[id];
          if (!receipts)
            return html`<li>
              <span class="meta">${this.receiptErrors[id] || 'Checking…'}</span>
            </li>`;
          const line = receiptLine(receipts);
          const posted = receipts.first_posted;
          const first = receipts.first_attempt;
          const latest = receipts.latest_attempt;
          const repo = posted?.repository || receipts.repository || 'Reviewer';
          const attempt = (label: string, row: NonNullable<typeof first>) =>
            html`<div>
              <a href=${consoleHref('/console/runs/' + row.id)}>${label}</a>
              <span class="meta"
                >${row.status.toLowerCase().replace(/_/g, ' ')}
                ${this.canViewCost && row.estimated_cost != null ? ' · est. $' + row.estimated_cost.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 6 }) : ''}
                ${row.start_time ? ' · ' + new Date(row.start_time).toLocaleString() : ''}</span
              >
            </div>`;
          return html`<li>
            <div>
              <b>${repo}${posted ? ' #' + posted.pull_request : ''}</b>
              ${this.chip(line.label, line.tone)}
              ${posted ? this.firstCost(posted) : nothing}
              ${posted && !posted.review_url ? html`<span class="meta">Delivery confirmed. No direct review link was returned.</span>` : nothing}
              ${posted && latest && latest.id !== posted.execution_id ? html`<span class="meta">Latest attempt · ${receiptLine({ ...receipts, first_posted: receipts.latest_posted ?? null }).label}</span>` : nothing}
              ${receipts.latest_posted?.review_url && receipts.latest_posted.execution_id !== posted?.execution_id && /^https:\/\//i.test(receipts.latest_posted.review_url) ? html`<a href=${receipts.latest_posted.review_url} rel="noreferrer">Open latest review</a>` : nothing}
              ${first ? attempt('First attempt', first) : nothing}
              ${latest && latest.id !== first?.id ? attempt('Latest attempt', latest) : nothing}
              <div class="row-end">
                ${posted?.review_url && /^https:\/\//i.test(posted.review_url) && flows.length > 1 ? html`<a href=${posted.review_url} rel="noreferrer">Open review</a>` : nothing}
                ${posted ? html`<a href=${consoleHref('/console/runs/' + posted.execution_id)}>Open case</a>` : nothing}
                ${
                  this.canViewCost
                    ? html`<a
                        href=${consoleHref('/console/flows/' + id + '?tab=cost')}
                        >Review cost</a
                      >`
                    : nothing
                }
                <a href=${consoleHref('/console/flows/' + id)}>Tune reviewer</a>
              </div>
            </div>
          </li>`;
        })}
      </ul>
      ${this.pagination(this.draft.flows.length, (offset) => {
        this.offset = offset;
        void this.refreshReceipts();
      })}
    </div>`;
  }

  private renderFoot() {
    const cancel = html`<a class="grow" href=${consoleHref('/console/flows')}
      >${this.step === 3 ? 'Back to flows' : 'Cancel'}</a
    >`;
    const back =
      this.step > 0 && this.step < 3
        ? html`<sl-button
            @pointerdown=${pressConsoleLink}
            ?disabled=${this.busy}
            @click=${() => {
              ++this.generation;
              this.offset = 0;
              if (this.step === 1) void this.readPage();
              this.step -= 1;
              this.confirmed = false;
              this.save();
            }}
            >Back</sl-button
          >`
        : nothing;
    let primary;
    if (this.step === 0)
      primary = html`<sl-button
        @pointerdown=${pressConsoleLink}
        variant="primary"
        ?disabled=${this.paging || !this.draft.projects.length}
        @click=${() => {
          this.step = 1;
          this.save();
        }}
        >Continue</sl-button
      >`;
    else if (this.step === 1)
      primary = html`<sl-button
        @pointerdown=${pressConsoleLink}
        variant="primary"
        ?loading=${this.busy}
        ?disabled=${this.busy || !this.draft.model || this.exhausted || !this.choices || this.choices[this.draft.model]?.tier === 'unavailable'}
        @click=${() => void this.checkCoverage()}
        >Check coverage</sl-button
      >`;
    else if (this.step === 2) {
      const failed = Object.entries(this.outcomes)
        .filter(([, o]) => o.state === 'failed')
        .map(([id]) => id);
      primary = failed.length
        ? html`<sl-button
            @pointerdown=${pressConsoleLink}
            variant="primary"
            ?loading=${this.busy}
            ?disabled=${this.busy || !this.confirmed}
            @click=${() => void this.enable(failed)}
            >Retry ${failed.length} failed</sl-button
          >`
        : html`<sl-button
            @pointerdown=${pressConsoleLink}
            variant="primary"
            ?loading=${this.busy}
            ?disabled=${this.busy || !this.confirmed || !this.uncovered.length}
            @click=${() => void this.enable()}
            >Enable reviews</sl-button
          >`;
    } else {
      const url = this.postedLink();
      const receipt = Object.values(this.receipts)[0];
      const hint = reviewSentence(receipt?.preview, {
        flow: receipt?.repository || 'this reviewer',
      });
      primary = html`<sl-button
          @pointerdown=${pressConsoleLink}
          variant=${url ? 'default' : 'primary'}
          title=${hint}
          @click=${() => void this.refreshReceipts()}
          >${url ? 'Refresh' : 'Check for review'}</sl-button
        >
        ${url ? html`<sl-button @pointerdown=${pressConsoleLink} variant="primary" href=${url} rel="noreferrer">Open review</sl-button>` : nothing}`;
    }
    return html`<footer>${cancel}${back}${primary}</footer>`;
  }

  render() {
    const body = this.loading
      ? html`<div class="stack" aria-busy="true">
          <p class="meta">${STEPS.join(' · ')}</p>
          <span class="meta">Tracker</span>
          <div class="placeholder"></div>
          <span class="meta">Repositories</span>
          <div class="placeholder"></div>
          <div class="placeholder"></div>
          <div class="placeholder"></div>
        </div>`
      : this.blocked
        ? html`<p>${this.blocked}</p>`
        : [
            () => this.renderRepository(),
            () => this.renderReviewer(),
            () => this.renderConfirm(),
            () => this.renderReceipt(),
          ][this.step]!();
    return html`<section
      data-agent-form=${this.draftNote ? nothing : 'review.setup'}
      data-agent-restored=${this.draftNote ? 'review.setup' : nothing}
      class=${this.loading ? 'sheet loading' : this.step === 2 ? 'sheet confirm' : 'sheet'}
      aria-labelledby="review-title"
    >
      <header>
        <span class="eyebrow" id="review-step"
          >Step ${this.step + 1} of 4 · ${STEPS[this.step]}</span
        >
        <h1 id="review-title" aria-describedby="review-step" tabindex="-1">
          Set up review
        </h1>
        ${this.step < 2 ? html`<span class="meta">${this.runLocation.installation ? 'The reviewer runs on this installation.' : 'Preloop runs the reviewer for you.'}</span>` : nothing}
      </header>
      <div class="inside stack">
        ${
          this.draftNote
            ? html`<div
                class="meta"
                role="status"
                data-testid="review-draft-note"
              >
                <p>${this.draftNote}</p>
                <sl-button
                  size="small"
                  data-testid="review-use-draft"
                  @click=${this.useDraft}
                >
                  Use the suggested values
                </sl-button>
              </div>`
            : nothing
        }
        ${body}
        ${
          this.error
            ? html`<p role="alert">
                ${this.error}
                <sl-button size="small" @click=${() => void this.load()}
                  >Retry</sl-button
                >
              </p>`
            : nothing
        }
      </div>
      ${this.loading ? html`<footer><sl-button disabled variant="primary">Continue</sl-button></footer>` : this.blocked ? html`<footer><a href=${consoleHref('/console/flows')}>Back to flows</a></footer>` : this.renderFoot()}
    </section>`;
  }
}

/** The cost range a flow address names (`?cost_days=7|30|90`), else 30. */
function ranged30(): number {
  const days = Number(new URLSearchParams(location.search).get('cost_days'));
  return [7, 30, 90].includes(days) ? days : 30;
}

/** The reader's IANA zone, so cost days match their calendar. */
function readerZone(): string | undefined {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
}

/** Words for the cost of a reviewer, never an invented exact average. */
export function costSentence(cost: ReviewCost): string {
  const money = formatUsd;
  if (!cost.attempts && !cost.posted)
    return `No attempts in ${cost.days} days.`;
  if (cost.cost === null)
    return 'No priced calls in this range. No exact average.';
  const total = money(cost.cost);
  if (cost.posts_truncated)
    return `${total} over ${cost.attempts} attempts. At least ${cost.posted} posted reviews. No exact average.`;
  const basis = `${cost.posted} posted reviews and ${cost.attempts} attempts in ${cost.days} days.`;
  const missing = cost.unpriced_requests
    ? ` ${cost.unpriced_requests} requests unpriced.`
    : '';
  if (!cost.posted)
    return `${total}${cost.complete ? '' : ' subtotal'} over ${cost.attempts} attempts. No posted reviews in ${cost.days} days.${missing}`;
  if (!cost.complete || cost.per_review == null)
    return `Partial estimate of ${total} over ${basis}${missing} No exact average.`;
  return `Est. ${money(cost.per_review)} per review. ${total} over ${basis}`;
}

/**
 * The heading names a per-review figure only when the card shows one; over
 * a total or a partial estimate it says Review cost (#3357).
 */
export function costTitle(cost: ReviewCost | null | undefined): string {
  return cost &&
    cost.posted > 0 &&
    cost.complete &&
    cost.per_review != null &&
    !cost.posts_truncated
    ? 'Cost per review'
    : 'Review cost';
}

/**
 * Cost per review on the flow page: attributable attempt cost over distinct
 * posted reviews, with the first and latest posted review linked.
 */
@customElement('review-cost')
export class ReviewCostCard extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      section {
        display: grid;
        gap: var(--sl-spacing-medium);
      }
      header,
      .numbers {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
        flex-wrap: wrap;
      }
      .numbers {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(8rem, 1fr));
        font-variant-numeric: tabular-nums;
        padding-block: var(--sl-spacing-medium);
        border-block: 1px solid var(--console-hairline);
      }
      .numbers span {
        display: grid;
        gap: var(--sl-spacing-2x-small);
      }
      .numbers b {
        font-weight: 600;
        color: var(--sl-color-neutral-900);
        font-size: var(--console-text-body);
      }
      .receipts {
        display: flex;
        flex-wrap: wrap;
        column-gap: var(--sl-spacing-large);
        overflow-wrap: anywhere;
      }
      .range select {
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }
      .loading {
        height: 4em;
        display: flex;
        align-items: center;
      }
      .loading::after {
        content: '';
        display: block;
        width: 60%;
        height: 1em;
        background: var(--console-hairline);
      }
      @media (max-width: 767px), (pointer: coarse) {
        a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-section);
        font-weight: 600;
      }
      p {
        margin: 0;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .range select {
        margin-inline-start: var(--sl-spacing-x-small);
        font: inherit;
        color: inherit;
        background: transparent;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        ${selectArrowStyles}
      }
      @media (max-width: 767px), (pointer: coarse) {
        .range select {
          min-height: 44px;
        }
      }
      a {
        color: var(--console-link-color, var(--sl-color-primary-600));
      }
    `,
  ];

  @property() flowId = '';
  /** Offer a range (7, 30 or 90 days) instead of the fixed 30. */
  @property({ type: Boolean }) ranged = false;
  @property({ type: Boolean }) reviewer = true;
  @state() private days = 30;
  @state() private cost: ReviewCost | null = null;
  private unbind?: () => void;
  @state() private failed = false;
  private controller?: AbortController;

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('ranged') && this.ranged) this.days = ranged30();
    if (changed.has('flowId') || changed.has('days') || changed.has('ranged')) {
      this.cost = null;
      if (this.flowId) void this.load();
    }
  }

  private renderRange() {
    if (!this.ranged) return nothing;
    return html`<label class="meta range"
      >Range
      <select
        data-testid="cost-range"
        .value=${String(this.days)}
        @change=${(event: Event) => {
          this.cost = null;
          this.days = Number((event.target as HTMLSelectElement).value);
          // The range is part of the flow's address, so reload and a
          // shared link keep it; other parameters and the anchor stay.
          replaceListFilters({
            cost_days: this.days === 30 ? null : String(this.days),
          });
        }}
      >
        ${[7, 30, 90].map(
          (days) =>
            html`<option value=${days} ?selected=${days === this.days}>
              Last ${days} days
            </option>`
        )}
      </select></label
    >`;
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unbind?.();
    this.controller?.abort();
  }

  private async load(): Promise<void> {
    this.unbind?.();
    this.controller?.abort();
    const controller = (this.controller = new AbortController());
    const session = currentConsoleSession();
    const flow = this.flowId;
    const days = this.days;
    const tz = this.ranged ? readerZone() : undefined;
    const current = () =>
      !controller.signal.aborted &&
      this.isConnected &&
      this.flowId === flow &&
      days === this.days &&
      currentConsoleSession()?.cache === session?.cache;
    this.failed = false;
    if (session && !hasPermission(session.permissions, 'view_cost')) {
      this.cost = null;
      return;
    }
    this.unbind = session?.cache.onDispose(() => {
      controller.abort();
      this.cost = null;
    });
    try {
      const load = (signal: AbortSignal) =>
        readReviewCost(flow, days, signal, tz);
      const read = session
        ? session.cache.read(
            { resource: 'flow.cost', filters: { flow, days, tz: tz ?? '' } },
            load,
            controller.signal
          )
        : { hit: undefined, refresh: load(controller.signal) };
      if (read.hit) this.cost = read.hit.value;
      const cost = await read.refresh;
      if (current() && cost.days === days) this.cost = cost;
    } catch (error) {
      if (!current()) return;
      this.failed = true;
      if ([401, 403, 404].includes(readStatus(error) ?? 0)) {
        this.cost = null;
        session?.cache.invalidate('flow.cost');
      }
    }
  }

  private distribution(a: Average, review: boolean) {
    const unit = review ? 'reviewed pull requests' : 'runs';
    return html`<div>
      ${
        !a.of
          ? review && a.unknown?.attempts
            ? `Cannot count the reviews of the last ${this.days} days.`
            : `No ${review ? 'confirmed reviews' : 'runs'} in the last ${this.days} days.`
          : a.mean == null
            ? subtotal(a, unit)
            : html`<strong style="font-size:var(--console-stat-value)"
                  >${estimated(a.mean)}</strong
                >
                per ${review ? 'review' : 'run'}
                <p class="meta">
                  From ${a.counted} of ${a.of}
                  ${unit}${review ? '' : ' in the last ' + this.days + ' days'}.
                  ${exclusions(a)}
                </p>`
      }
      ${a.counted < a.of ? html`<sl-badge variant="warning" pill>Partial</sl-badge>` : nothing}
    </div>`;
  }
  private rangeMetrics(cost: ReviewCost) {
    const a = cost.summary?.per_review;
    const runs = cost.summary!.per_run;
    const fact = (label: string, value: string | number) =>
      html`<span class="meta">${label}<b>${value}</b></span>`;
    return html`${
        this.reviewer && a
          ? html`${this.distribution(a, true)}
              <div class="numbers">
                ${fact('Median', a.median == null ? '—' : estimated(a.median))}${fact('9 in 10 under', a.p90 == null ? '—' : estimated(a.p90))}
                ${fact('Reviewed pull requests', a.of)}${fact('Attempts', cost.attempts)}${fact('All attempts', estimated(cost.cost))}
              </div>
              ${a.no_review?.attempts ? html`<p class="meta">Attempts that posted no review: ${a.no_review.attempts}, ${estimated(a.no_review.amount)}. They are not in the figure. <a href=${consoleHref('/console/runs?flow_id=' + encodeURIComponent(this.flowId))}>Open runs</a></p>` : nothing}
              ${a.unknown?.attempts ? html`<p class="meta">Cannot count ${a.unknown.attempts} ${a.unknown.attempts === 1 ? 'attempt' : 'attempts'}, ${estimated(a.unknown.amount)}: no matching record of the posted review. They are not in the figure.</p>` : nothing}
              <p class="meta">
                One review per pull request, with its retries. Skipped runs cost
                nothing and are not counted. The setup estimate is separate.
              </p>`
          : nothing
      }
      ${cost.unpriced_requests ? html`<p class="meta">${cost.unpriced_requests} requests had no price. <a href=${consoleHref('/console/cost/spend?panel=pricing')}>Set price</a></p>` : nothing}
      ${cost.backfilling ? html`<p class="meta">Older runs are still being counted.</p>` : nothing}
      <cost-days .cost=${cost}></cost-days>
      ${this.reviewer ? html`<h2>Cost per run</h2>` : nothing}${this.distribution(runs, false)}`;
  }

  private metrics(cost: ReviewCost) {
    const exact =
      cost.complete &&
      !cost.posts_truncated &&
      cost.posted > 0 &&
      cost.cost != null &&
      cost.per_review != null &&
      !cost.unpriced_requests &&
      !cost.unpriced_cases &&
      !cost.unmetered_cases;
    const fact = (label: string, value: string, title?: string) =>
      html`<span class="meta"
        >${label}<b title=${title ?? nothing}>${value}</b></span
      >`;
    return html`
      <div class="numbers">
        ${fact('Per posted review', exact ? 'Est. ' + formatUsd(cost.per_review!) : '—', exact ? formatUsdExact(cost.per_review!) : undefined)}
        ${fact(cost.complete ? 'Attempt cost' : 'Priced subtotal', cost.cost == null ? 'Unavailable' : formatUsd(cost.cost), cost.cost == null ? undefined : formatUsdExact(cost.cost))}
        ${fact('Posted reviews', (cost.posts_truncated ? 'At least ' : '') + cost.posted.toLocaleString())}
        ${fact('Attempts', cost.attempts.toLocaleString())}
      </div>
      ${
        cost.priced_cases != null
          ? html`<p class="meta">
              ${cost.priced_cases.toLocaleString()} fully priced ·
              ${cost.unpriced_cases?.toLocaleString()} with unpriced calls ·
              ${cost.unmetered_cases?.toLocaleString()} without metering
            </p>`
          : nothing
      }
      ${
        !cost.attempts
          ? html`<p>No attempts in ${cost.days} days.</p>`
          : cost.posts_truncated
            ? html`<p>
                Some publication records could not be checked. No exact average.
              </p>`
            : !cost.posted
              ? html`<p>
                  No confirmed reviews in this range. Cost per review is
                  unavailable.
                </p>`
              : !exact
                ? html`<p>
                    Incomplete pricing. The subtotal excludes missing prices. No
                    exact average.
                  </p>`
                : html`<p class="meta">
                    All attempt costs divided by ${cost.posted} posted reviews.
                  </p>`
      }
    `;
  }

  render() {
    const cost = this.cost;
    const link = (label: string, ref: ReviewCost['first_posted']) =>
      ref
        ? html`<a href=${consoleHref(`/console/runs/${ref.execution_id}`)}
            >${label}${ref.repository && ref.pull_request ? ` · ${ref.repository} #${ref.pull_request}` : ''}</a
          >`
        : nothing;
    const later =
      cost?.latest_posted &&
      cost.latest_posted.execution_id !== cost.first_posted?.execution_id;
    return html`<section
      aria-labelledby="cost-title"
      aria-busy=${String(!cost && !this.failed)}
    >
      <header>
        <h2 id="cost-title">
          ${this.reviewer ? costTitle(cost) : 'Cost per run'}
        </h2>
        ${this.renderRange()}
      </header>
      ${
        this.failed
          ? html`<p role="alert">
              ${cost ? 'Could not refresh the saved cost.' : 'Could not read the cost.'}
              <sl-button size="small" @click=${() => void this.load()}
                >Retry</sl-button
              >
            </p>`
          : nothing
      }
      ${
        cost
          ? html`${this.ranged && cost.summary ? this.rangeMetrics(cost) : this.ranged ? html`${this.metrics(cost)}<cost-days .cost=${cost}></cost-days>` : html`<p>${costSentence(cost)}</p>`}
              <p class="meta receipts">
                ${link('First posted', cost.first_posted)}
                ${later ? link('Latest posted', cost.latest_posted) : nothing}
              </p>
              <slot name="lifetime"></slot>`
          : this.failed
            ? nothing
            : html`<div class="loading" aria-hidden="true"></div>`
      }
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'review-setup': ReviewSetup;
    'review-cost': ReviewCostCard;
  }
}
