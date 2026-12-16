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
 * 3. Confirm: affected repositories, posting rights, Enable reviews.
 * 4. Receipt: first and latest attempts; only a provider receipt is "Posted".
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import {
  getAccountOrganization,
  getAIModels,
  getCiProjects,
  getFlowPreset,
  getFlowPresetSummaries,
  getTrackers,
  getUserProfile,
  listOrganizations,
} from '../api';
import { consoleHref } from '../console-route-aliases';
import { hasPermission } from '../permissions';
import { pageTitle } from '../utils/page-title';
import {
  RepairApiError,
  enableReview,
  newRequestId,
  readReviewCoverage,
  readReviewCost,
  readReviewReceipts,
  type ReviewCost,
  type ReviewCoverage,
  type ReviewReceipts,
  type ReviewTrigger,
  type ReviewerRef,
} from '../repair-api';
import consoleStyles from '../styles/console-styles.css?inline';
import type { AIModel, Organization, Project } from '../types';

export const REVIEW_SLUG = 'pull-request-reviewer';
/** Providers in the order the mock gives them equal space. */
export const REVIEW_PROVIDERS: Record<string, string> = {
  github: 'GitHub',
  gitlab: 'GitLab',
  azure_devops: 'Azure DevOps',
  bitbucket: 'Bitbucket',
  bitbucket_dc: 'Bitbucket',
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

type Tracker = {
  id: string;
  name: string;
  tracker_type: string;
  is_active: boolean;
  is_valid: boolean;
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
    (gateway?.enabled ||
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
  if (!receipts.is_enabled && !latest)
    return { label: 'Paused. Resume to receive events.', tone: 'neutral' };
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

@customElement('review-setup')
export class ReviewSetup extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      .sheet {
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
      li label {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        min-width: 0;
        overflow-wrap: anywhere;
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
        .sheet {
          margin: 0;
          border-radius: 0;
        }
        li {
          min-height: 44px;
          flex-wrap: wrap;
        }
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
  @state() private confirmed = false;
  @state() private coverage: ReviewCoverage | null = null;
  @state() private outcomes: Record<string, Outcome> = {};
  @state() private receipts: Record<string, ReviewReceipts> = {};
  @state() private minutes: number | null = null;
  private trackers: Tracker[] = [];
  private projects: Project[] = [];
  private orgs: Organization[] = [];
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
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    document.removeEventListener('visibilitychange', this.onVisibility);
    this.stopPolling();
  }

  protected firstUpdated(): void {
    void this.load();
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
    this.loading = true;
    this.error = '';
    this.blocked = '';
    try {
      const user = await getUserProfile();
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
      const catalog = await getFlowPresetSummaries();
      const summary = catalog.find(
        (p: { slug?: string; account_id?: string | null }) =>
          p.slug === REVIEW_SLUG && !p.account_id
      );
      const preset = summary && (await getFlowPreset(summary.id));
      if (
        preset?.slug !== REVIEW_SLUG ||
        preset.agent_type !== 'codex' ||
        !preset.git_clone_config?.review_publication?.required ||
        !preset.prompt_template ||
        !preset.allowed_mcp_tools?.some(
          (tool: { name?: string; tool_name?: string }) =>
            (tool.tool_name || tool.name) === 'update_pull_request'
        )
      ) {
        this.blocked =
          'The built-in pull request reviewer with delivery verification is unavailable. Ask an administrator to update the preset catalog.';
        return;
      }
      const [trackers, orgs, projects, models, account] = await Promise.all([
        getTrackers(),
        listOrganizations(),
        getCiProjects(),
        getAIModels(),
        getAccountOrganization(),
      ]);
      this.trackers = (trackers as Tracker[]).filter(
        (t) =>
          t.is_active &&
          t.is_valid &&
          t.tracker_type.toLowerCase() in REVIEW_PROVIDERS
      );
      this.orgs = orgs;
      this.projects = projects;
      this.minutes = account.hosted_minutes_remaining ?? null;
      this.models = (models as AIModel[]).filter(supportsReviewer);
      this.modelReason =
        (models as AIModel[]).find(
          (m) => m.executor_eligibility?.hosted?.message
        )?.executor_eligibility?.hosted?.message ||
        'Add a model available for hosted review.';
      const saved = this.restore();
      const url = new URL(location.href);
      const returned =
        url.searchParams.get('setup') === 'reviews' && saved.step !== 3;
      const modelId = returned ? url.searchParams.get('ai_model_id') : null;
      const trackerId = returned ? url.searchParams.get('trackerId') : null;
      const projectId = trackerId ? url.searchParams.get('project') : null;
      const tracker =
        this.trackers.find((t) => t.id === trackerId)?.id ||
        this.trackers.find((t) => t.id === saved.tracker)?.id ||
        this.trackers[0]?.id ||
        '';
      this.draft = {
        tracker,
        projects: [],
        model:
          this.models.find((m) => m.id === modelId)?.id ||
          this.models.find((m) => m.id === saved.model)?.id ||
          this.models[0]?.id ||
          '',
        trigger: saved.trigger === 'updates' ? 'updates' : 'opened',
        step: 0,
        flows: Array.isArray(saved.flows) ? saved.flows : [],
        requests:
          saved.requests && typeof saved.requests === 'object'
            ? saved.requests
            : {},
      };
      const valid = new Set(this.repositoriesFor(tracker).map((p) => p.id));
      this.draft = {
        ...this.draft,
        projects: trackerId
          ? projectId && tracker === trackerId && valid.has(projectId)
            ? [projectId]
            : []
          : (saved.projects || []).filter((id) => valid.has(id)),
      };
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
          this.confirmed = false;
          if (modelId && modelId !== this.draft.model)
            this.error =
              'That model is unavailable for hosted review. Choose an eligible model.';
          if (trackerId && trackerId !== tracker)
            this.error =
              'That tracker is unavailable. Choose a connected tracker.';
          else if (projectId && !valid.has(projectId))
            this.error =
              'That project is unavailable. Choose a project on this tracker.';
          this.save();
          for (const key of ['ai_model_id', 'trackerId', 'project'])
            url.searchParams.delete(key);
          history.replaceState(history.state, '', url);
        }
      }
    } catch {
      this.error = 'Could not load choices. Retry to keep your entries.';
    } finally {
      this.loading = false;
    }
  }

  private repositoriesFor(tracker: string): Project[] {
    const orgs = new Set(
      this.orgs.filter((o) => o.tracker_id === tracker).map((o) => o.id)
    );
    return this.projects.filter((p) => orgs.has(p.organization_id));
  }

  private get repositories(): Project[] {
    return this.repositoriesFor(this.draft.tracker);
  }

  private get trackerKind(): string {
    return (
      this.trackers
        .find((t) => t.id === this.draft.tracker)
        ?.tracker_type.toLowerCase() || 'github'
    );
  }

  private repoName(project: Project): string {
    const org = this.orgs.find((o) => o.id === project.organization_id);
    return (org ? org.name + '/' : '') + project.name;
  }

  private get exhausted(): boolean {
    return this.minutes != null && this.minutes <= 0;
  }

  /** Any change clears the rights confirmation and the coverage read. */
  private update_(patch: Partial<Draft>): void {
    this.draft = { ...this.draft, ...patch };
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
    const generation = ++this.generation;
    this.busy = true;
    this.error = '';
    try {
      const coverage = await readReviewCoverage(
        this.draft.tracker,
        this.draft.projects,
        this.draft.trigger
      );
      if (generation !== this.generation) return;
      this.coverage = coverage;
      this.step = 2;
      this.save();
    } catch {
      if (generation === this.generation)
        this.error =
          'Could not check existing reviewers. Try again before enabling.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private get uncovered(): string[] {
    const rows = this.coverage?.repositories ?? [];
    return rows.filter((r) => r.state === 'uncovered').map((r) => r.project_id);
  }

  private async enable(only?: string[]): Promise<void> {
    if (this.busy || !this.confirmed || !this.draft.model) return;
    this.busy = true;
    this.error = '';
    try {
      const account = await getAccountOrganization();
      this.minutes = account.hosted_minutes_remaining ?? null;
      if (this.exhausted) {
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
        try {
          const result = await enableReview({
            request_id: requests[projectId]!,
            tracker_id: this.draft.tracker,
            project_id: projectId,
            ai_model_id: this.draft.model,
            trigger: this.draft.trigger,
            rights_confirmed: true,
          });
          outcomes[projectId] = { state: result.state, flowId: result.flow_id };
        } catch (error) {
          const detail =
            error instanceof RepairApiError ? error.detail : undefined;
          const reviewer =
            detail && typeof detail === 'object' && 'reviewer' in detail
              ? (detail as { reviewer: ReviewerRef }).reviewer
              : undefined;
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
      if (flows.length && !failed) {
        this.step = 3;
        this.save();
        await this.refreshReceipts();
      } else {
        this.save();
      }
    } catch {
      this.error = 'Could not verify or enable the reviewer. Try again.';
    } finally {
      this.busy = false;
    }
  }

  private async refreshReceipts(): Promise<void> {
    const flows = this.draft.flows.slice(0, SHOWN);
    const results = await Promise.allSettled(
      flows.map((id) => readReviewReceipts(id))
    );
    const receipts = { ...this.receipts };
    results.forEach((result, index) => {
      if (result.status === 'fulfilled') receipts[flows[index]!] = result.value;
    });
    this.receipts = receipts;
    const done = flows.every((id) => receipts[id]?.first_posted);
    if (done) this.stopPolling();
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
      returnTo: '/console/flows/new?setup=reviews',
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
    if (!this.trackers.length)
      return html`<div class="stack">
        <p>Reviews need a repository and reviewer model. No agent install.</p>
        <p>
          <a href=${this.connectHref()}>Connect a tracker</a>: GitHub, GitLab,
          Azure DevOps or Bitbucket. You return here with your choices kept.
        </p>
      </div>`;
    const query = this.query.trim().toLowerCase();
    const matching = this.repositories.filter(
      (p) => !query || this.repoName(p).toLowerCase().includes(query)
    );
    const selected = new Set(this.draft.projects);
    return html`<div class="stack">
      <div>
        <b class="name">Hosted review</b>
        <span class="meta">No agent install. No unrelated setup prompts.</span>
      </div>
      <label class="field"
        >Tracker
        <select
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
                ${t.name} · ${REVIEW_PROVIDERS[t.tracker_type.toLowerCase()]}
              </option>`
          )}
        </select>
        <span class="meta"
          >Hooks verified on
          ${REVIEW_PROVIDERS[this.trackerKind] ?? 'this tracker'}</span
        >
      </label>
      ${
        this.repositories.length
          ? html`<label class="field"
                >Repositories
                <input
                  type="search"
                  placeholder="Find a repository"
                  .value=${this.query}
                  @input=${(event: Event) =>
                    (this.query = (event.target as HTMLInputElement).value)}
              /></label>
              <div class="row-end">
                <span class="meta grow"
                  >${selected.size} selected · ${matching.length} matching</span
                >
                <sl-button
                  size="small"
                  @click=${() =>
                    this.update_({
                      projects: [
                        ...new Set([
                          ...this.draft.projects,
                          ...matching.map((p) => p.id),
                        ]),
                      ],
                    })}
                  >Select all ${matching.length}</sl-button
                >
              </div>
              <ul>
                ${matching.slice(0, SHOWN).map(
                  (p) =>
                    html`<li>
                      <label
                        ><input
                          type="checkbox"
                          .checked=${selected.has(p.id)}
                          @change=${(event: Event) =>
                            this.toggle(
                              p.id,
                              (event.target as HTMLInputElement).checked
                            )}
                        />${this.repoName(p)}</label
                      >
                    </li>`
                )}
              </ul>
              ${
                matching.length > SHOWN
                  ? html`<p class="meta">
                      Showing ${SHOWN} of ${matching.length}. Search to narrow
                      the list.
                    </p>`
                  : nothing
              }`
          : html`<p>
              No repositories are synced for this tracker.
              <a href=${this.connectHref()}>Connect a tracker</a> or grant
              repository access, then return here.
            </p>`
      }
    </div>`;
  }

  private addModelLink() {
    if (!this.canAddModel) return nothing;
    const params = new URLSearchParams({
      dialog: 'add',
      return_to: '/console/flows/new?setup=reviews',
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
    if (!this.models.length)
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
          ${this.models.map(
            (m) =>
              html`<option value=${m.id} .selected=${m.id === this.draft.model}>
                ${m.name} · ${m.provider_name}
              </option>`
          )}
        </select>
        <span class="meta"
          >Available on the hosted runner. Requires Responses API or gateway
          access.</span
        >
      </label>
      ${this.addModelLink()}
      <a
        href=${'/console/models/' + encodeURIComponent(this.draft.model) + '?tab=usage&range=30d'}
        >Review model usage</a
      >
      <label class="field"
        >Trigger
        <select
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
        this.minutes != null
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
      >${ref.is_enabled === false ? 'Edit existing (paused)' : 'Edit existing'}</a
    >`;
  }

  private renderConfirm() {
    const coverage = this.coverage!;
    const byId = new Map(this.projects.map((p) => [p.id, p]));
    const model = this.models.find((m) => m.id === this.draft.model);
    const estimate = coverage.estimate.per_review;
    const trigger =
      this.draft.trigger === 'updates' ? 'On open and updates' : 'On open';
    return html`<div class="stack">
      <div>
        <b class="name"
          >${model?.name ?? 'Model'} · ${trigger} ·
          ${
            estimate != null
              ? `est. $${estimate.toFixed(2)} per review`
              : 'Estimate unavailable'
          }</b
        >
        <span class="meta"
          >${coverage.estimate.basis.replace(/^Estimate unavailable: /, '')}</span
        >
      </div>
      <ul>
        ${coverage.repositories.map((row) => {
          const project = byId.get(row.project_id);
          const outcome = this.outcomes[row.project_id];
          const label = outcome
            ? outcome.state === 'created'
              ? this.chip('Enabled', 'success')
              : outcome.state === 'existing'
                ? this.chip('Enabled', 'success')
                : outcome.state === 'conflict'
                  ? this.chip('Overlaps', 'warning')
                  : this.chip('Failed', 'danger')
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
            <span>${project ? this.repoName(project) : row.project_id}</span>
            <span class="row-end"
              >${label}
              ${
                row.state !== 'uncovered'
                  ? this.reviewerLink(row.reviewers?.[0]) || nothing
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
      <section class="stack" aria-label="What this allows">
        <b>What this allows</b>
        <div>
          ${this.chip('Allowed', 'success')} The hosted reviewer can read the
          selected repositories.
        </div>
        <div>
          ${this.chip('Cannot tell yet')} Posting a review depends on
          ${REVIEW_PROVIDERS[this.trackerKind] ?? 'tracker'} permissions.
        </div>
        <div>
          ${this.chip('Refused')} Other repositories are outside this selection.
        </div>
      </section>
      <p class="meta">
        The hosted reviewer can read changes and post comments on every selected
        pull request. Each review uses hosted minutes and may incur model
        charges.
      </p>
      ${
        this.uncovered.length
          ? html`<sl-checkbox
              .checked=${this.confirmed}
              ?disabled=${this.busy}
              @sl-change=${(event: Event) =>
                (this.confirmed = (event.target as HTMLInputElement).checked)}
              >I confirm this sign-in can post reviews.</sl-checkbox
            >`
          : html`<p>Every selected repository already has a reviewer.</p>`
      }
    </div>`;
  }

  private renderReceipt() {
    const flows = this.draft.flows.slice(0, SHOWN);
    return html`<div class="stack">
      <div>
        <b class="name">Waiting for the first review</b>
        <span class="meta"
          >The next matching pull request starts a hosted run. A review counts
          only after the tracker confirms delivery.</span
        >
      </div>
      <ul>
        ${flows.map((id) => {
          const receipts = this.receipts[id];
          if (!receipts)
            return html`<li>
              <span class="meta">Checking…</span>
            </li>`;
          const line = receiptLine(receipts);
          const posted = receipts.first_posted;
          const latest = receipts.latest_attempt;
          return html`<li>
            <span
              >${
                posted
                  ? `${posted.repository} #${posted.pull_request}`
                  : 'Reviewer'
              }</span
            >
            <span class="row-end">
              ${this.chip(line.label, line.tone)}
              ${
                posted
                  ? html`<a
                      href=${consoleHref(`/console/runs/${posted.execution_id}`)}
                      >Open case</a
                    >`
                  : latest
                    ? html`<a href=${consoleHref(`/console/runs/${latest.id}`)}
                        >Open case</a
                      >`
                    : nothing
              }
              <a href=${consoleHref(`/console/flows/${id}`)}>Tune reviewer</a>
            </span>
          </li>`;
        })}
      </ul>
    </div>`;
  }

  private renderFoot() {
    const cancel = html`<a class="grow" href=${consoleHref('/console/flows')}
      >${this.step === 3 ? 'Back to flows' : 'Cancel'}</a
    >`;
    const back =
      this.step > 0 && this.step < 3
        ? html`<sl-button
            ?disabled=${this.busy}
            @click=${() => {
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
        variant="primary"
        ?disabled=${!this.draft.projects.length}
        @click=${() => {
          this.step = 1;
          this.save();
        }}
        >Continue</sl-button
      >`;
    else if (this.step === 1)
      primary = html`<sl-button
        variant="primary"
        ?loading=${this.busy}
        ?disabled=${this.busy || !this.draft.model || this.exhausted}
        @click=${() => void this.checkCoverage()}
        >Check coverage</sl-button
      >`;
    else if (this.step === 2) {
      const failed = Object.entries(this.outcomes)
        .filter(([, o]) => o.state === 'failed')
        .map(([id]) => id);
      primary = failed.length
        ? html`<sl-button
            variant="primary"
            ?loading=${this.busy}
            ?disabled=${this.busy || !this.confirmed}
            @click=${() => void this.enable(failed)}
            >Retry ${failed.length} failed</sl-button
          >`
        : html`<sl-button
            variant="primary"
            ?loading=${this.busy}
            ?disabled=${this.busy || !this.confirmed || !this.uncovered.length}
            @click=${() => void this.enable()}
            >Enable reviews</sl-button
          >`;
    } else
      primary = html`<sl-button
        variant="primary"
        @click=${() => void this.refreshReceipts()}
        >Check for review</sl-button
      >`;
    return html`<footer>${cancel}${back}${primary}</footer>`;
  }

  render() {
    const body = this.loading
      ? html`<div class="stack" aria-busy="true">
          <p class="meta">${STEPS.join(' · ')}</p>
        </div>`
      : this.blocked
        ? html`<p>${this.blocked}</p>`
        : [
            () => this.renderRepository(),
            () => this.renderReviewer(),
            () => this.renderConfirm(),
            () => this.renderReceipt(),
          ][this.step]!();
    return html`<section class="sheet" aria-labelledby="review-title">
      <header>
        <span class="eyebrow"
          >Step ${this.step + 1} of 4 · ${STEPS[this.step]}</span
        >
        <h1 id="review-title">Set up review</h1>
        <span class="meta">Preloop runs the reviewer for you.</span>
      </header>
      <div class="inside stack">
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
      ${this.loading || this.blocked ? nothing : this.renderFoot()}
    </section>`;
  }
}

/** Words for the cost of a reviewer, never an invented exact average. */
export function costSentence(cost: ReviewCost): string {
  const money = (value: number) => `$${value.toFixed(2)}`;
  if (!cost.attempts && !cost.posted)
    return `No attempts in ${cost.days} days.`;
  const total = money(cost.cost);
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
        gap: var(--sl-spacing-x-small);
        padding: var(--sl-spacing-medium) 0;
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
  @state() private days = 30;
  @state() private cost: ReviewCost | null = null;
  @state() private failed = false;
  private controller?: AbortController;

  protected updated(changed: Map<string, unknown>): void {
    if ((changed.has('flowId') || changed.has('days')) && this.flowId)
      void this.load();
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
    this.controller?.abort();
  }

  private async load(): Promise<void> {
    this.controller?.abort();
    const controller = (this.controller = new AbortController());
    this.failed = false;
    try {
      const cost = await readReviewCost(
        this.flowId,
        this.days,
        controller.signal
      );
      if (!controller.signal.aborted) this.cost = cost;
    } catch {
      if (!controller.signal.aborted) this.failed = true;
    }
  }

  render() {
    const cost = this.cost;
    const link = (label: string, ref: ReviewCost['first_posted']) =>
      ref
        ? html`<a href=${consoleHref(`/console/runs/${ref.execution_id}`)}
            >${label}: ${ref.repository} #${ref.pull_request}</a
          >`
        : nothing;
    const later =
      cost?.latest_posted &&
      cost.latest_posted.execution_id !== cost.first_posted?.execution_id;
    return html`<section
      aria-labelledby="cost-title"
      aria-busy=${String(!cost && !this.failed)}
    >
      <h2 id="cost-title">Cost per review</h2>
      ${this.renderRange()}
      ${
        this.failed
          ? html`<p role="alert">
              Could not read the cost.
              <sl-button size="small" @click=${() => void this.load()}
                >Retry</sl-button
              >
            </p>`
          : cost
            ? html`<p>${costSentence(cost)}</p>
                <p class="meta">
                  ${link('First posted', cost.first_posted)}
                  ${
                    later
                      ? html` · ${link('Latest posted', cost.latest_posted)}`
                      : nothing
                  }
                </p>
                <p class="meta">
                  Only reviews the tracker confirmed count as posted. The setup
                  estimate is separate.
                </p>`
            : html`<p class="meta">Last ${this.days} days</p>`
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
