import { css, html, LitElement, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  createFlow,
  getAccountOrganization,
  getAIModels,
  getAllFlowSummaries,
  getCiProjects,
  getFlow,
  getFlowExecution,
  getFlowExecutionsPage,
  getFlowPreset,
  getFlowPresetSummaries,
  getTrackers,
  getUserProfile,
  listOrganizations,
} from '../api';
import { hasPermission } from '../permissions';
import type { AIModel, Organization, Project } from '../types';
import { SERVER_RUNNER_POOL } from '../utils/runner-pool';

const REVIEW_SLUG = 'pull-request-reviewer';
type Tracker = {
  id: string;
  name: string;
  tracker_type: string;
  is_active: boolean;
  is_valid: boolean;
};
type Choice = {
  tracker: string;
  project: string;
  model: string;
  trigger: string;
};
type Reviewer = {
  id: string;
  is_enabled: boolean;
  trigger_event_types?: string[] | null;
};
type Run = {
  id: string;
  status: string;
  result?: { review_publication?: { status: string } };
};

function deliveryStatus(run: Run): string {
  const publication = run.result?.review_publication?.status;
  if (publication === 'published') return 'Review delivered';
  if (publication === 'not_published') return 'Delivery failed';
  if (publication === 'already_reviewed') return 'Already reviewed';
  if (run.status === 'FAILED') return 'Run failed · delivery unverified';
  if (
    publication ||
    ['SUCCEEDED', 'CANCELLED', 'COMPLETED'].includes(run.status)
  )
    return 'Delivery unverified';
  return 'Review in progress';
}

// Offer explicit Codex bindings. The server validates the endpoint on save.
function supportsReviewer(model: AIModel): boolean {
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

async function reviewer(
  presetId: string,
  tracker: string,
  project: Project,
  expected: string[]
): Promise<Reviewer | undefined> {
  const { flows, truncated } = await getAllFlowSummaries();
  if (truncated) throw new Error('Incomplete flow list');
  let partial: Reviewer | undefined;
  let disabled: Reviewer | undefined;
  for (const row of flows) {
    if (
      row.source_preset_id !== presetId ||
      row.trigger_event_source !== tracker ||
      row.is_preset
    )
      continue;
    const flow = await getFlow(row.id);
    if (
      flow.trigger_organization_id &&
      flow.trigger_organization_id !== project.organization_id
    )
      continue;
    if (
      !flow.trigger_project_ids?.length ||
      flow.trigger_project_ids.includes(project.id)
    ) {
      if (!expected.every((event) => flow.trigger_event_types?.includes(event)))
        partial ??= flow;
      else if (!flow.is_enabled) disabled ??= flow;
      else return flow;
    }
  }
  return disabled ?? partial;
}

@customElement('review-setup')
export class ReviewSetup extends LitElement {
  static styles = css`
    :host {
      display: block;
      font-size: var(--sl-font-size-small);
      line-height: 1.55;
    }
    main {
      max-width: 44rem;
      margin: 0 auto;
      padding: var(--sl-spacing-large);
    }
    section {
      display: grid;
      gap: 1rem;
    }
    a {
      color: var(--console-link-color, var(--sl-color-primary-600));
    }
    p,
    h2 {
      margin: 0;
    }
    h2 {
      font-size: var(--sl-font-size-medium);
    }
    footer {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
      flex-wrap: wrap;
    }
    label {
      display: grid;
      gap: 0.25rem;
    }
    select {
      font: inherit;
      color: var(--sl-input-color);
      background: var(--sl-input-background-color);
      border: 1px solid var(--sl-input-border-color);
      border-radius: var(--sl-input-border-radius-medium);
      padding: 0.5rem;
      width: 100%;
      min-width: 0;
    }
    section,
    label {
      min-width: 0;
      grid-template-columns: minmax(0, 1fr);
    }
  `;
  @state() private busy = true;
  @state() private error = '';
  @state() private blocked = '';
  @state() private choice: Choice = {
    tracker: '',
    project: '',
    model: '',
    trigger: 'opened',
  };
  @state() private confirmed = false;
  @state() private existing?: Reviewer;
  @state() private first?: Run;
  @state() private latest?: Run;
  private trackers: Tracker[] = [];
  private projects: Project[] = [];
  private orgs: Organization[] = [];
  private models: AIModel[] = [];
  private modelReason = '';
  private draft = '';
  private minutes?: number | null;
  private preset?: Awaited<ReturnType<typeof getFlowPreset>>;
  private generation = 0;

  protected firstUpdated(): void {
    void this.load();
  }

  private async load(): Promise<void> {
    this.busy = true;
    this.error = '';
    this.blocked = '';
    this.preset = undefined;
    this.existing = undefined;
    this.confirmed = false;
    try {
      const user = await getUserProfile();
      const missing = [
        'create_flows',
        'view_flows',
        'view_trackers',
        'view_organizations',
        'view_projects',
        'view_ai_models',
      ].filter((key) => !hasPermission(user.permissions, key));
      if (missing.length) {
        this.blocked =
          'Ask an administrator for permission to ' +
          missing.map((k) => k.replace(/_/g, ' ')).join(', ') +
          '.';
        return;
      }
      this.draft = 'review-setup:' + user.account_id + ':' + user.id;
      const catalog = await getFlowPresetSummaries();
      const summary = catalog.find(
        (p) => p.slug === REVIEW_SLUG && !p.account_id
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
      this.trackers = trackers.filter(
        (t: Tracker) =>
          t.is_active &&
          t.is_valid &&
          ['github', 'gitlab'].includes(t.tracker_type.toLowerCase())
      );
      this.preset = preset;
      this.orgs = orgs;
      this.projects = projects;
      this.minutes = account.hosted_minutes_remaining;
      this.models = models.filter(supportsReviewer);
      this.modelReason =
        models.find((m) => m.executor_eligibility?.hosted?.message)
          ?.executor_eligibility?.hosted?.message ||
        'Add a hosted-eligible language model with Responses API access or the Preloop gateway.';
      let saved: Partial<Choice> = {};
      try {
        saved = JSON.parse(sessionStorage.getItem(this.draft) || '{}') || {};
      } catch {
        /* Storage is optional. */
      }
      this.choice = {
        tracker:
          this.trackers.find((t) => t.id === saved.tracker)?.id ||
          this.trackers[0]?.id ||
          '',
        model:
          this.models.find((m) => m.id === saved.model)?.id ||
          this.models[0]?.id ||
          '',
        project: '',
        trigger: saved.trigger === 'updates' ? 'updates' : 'opened',
      };
      this.choice = {
        ...this.choice,
        project:
          this.repositories.find((p) => p.id === saved.project)?.id ||
          this.repositories[0]?.id ||
          '',
      };
      await this.check();
    } catch {
      this.error =
        'Could not load review prerequisites. Check access and try again.';
    } finally {
      this.busy = false;
    }
  }
  private get repositories(): Project[] {
    const orgs = new Set(
      this.orgs
        .filter((o) => o.tracker_id === this.choice.tracker)
        .map((o) => o.id)
    );
    return this.projects.filter((p) => orgs.has(p.organization_id));
  }
  private get project(): Project | undefined {
    return this.repositories.find((p) => p.id === this.choice.project);
  }
  private get model(): AIModel | undefined {
    return this.models.find((m) => m.id === this.choice.model);
  }
  private get events(): string[] {
    const prefix =
      this.trackers
        .find((t) => t.id === this.choice.tracker)
        ?.tracker_type.toLowerCase() === 'gitlab'
        ? 'merge_request'
        : 'pull_request';
    return [
      prefix + '_opened',
      ...(this.choice.trigger === 'updates' ? [prefix + '_updated'] : []),
    ];
  }
  private change(key: keyof Choice, event: Event): void {
    this.confirmed = false;
    this.choice = {
      ...this.choice,
      [key]: (event.target as HTMLSelectElement).value,
    };
    if (key === 'tracker')
      this.choice = { ...this.choice, project: this.repositories[0]?.id || '' };
    try {
      sessionStorage.setItem(this.draft, JSON.stringify(this.choice));
    } catch {
      /* Storage is optional. */
    }
    if (key !== 'model') void this.check();
  }
  private async check(enable = false): Promise<void> {
    if (enable && (this.busy || this.error || this.blocked)) return;
    const generation = ++this.generation;
    const project = this.project;
    this.error = '';
    this.existing = undefined;
    this.first = undefined;
    this.latest = undefined;
    this.busy = true;
    try {
      if (!project) {
        this.existing = undefined;
        return;
      }
      const match = await reviewer(
        this.preset.id,
        this.choice.tracker,
        project,
        this.events
      );
      if (generation !== this.generation || !this.isConnected) return;
      this.existing = match;
      if (match && this.missingEvents.length) return;
      if (!match && enable && this.confirmed && this.model && !this.exhausted) {
        const account = await getAccountOrganization();
        this.minutes = account.hosted_minutes_remaining;
        if (
          this.exhausted ||
          !this.isConnected ||
          generation !== this.generation
        )
          return;
        const p = this.preset;
        this.existing = await createFlow({
          name:
            'PR review · ' + project.name.slice(0, 100) + ' · ' + project.id,
          source_preset_id: p.id,
          description: p.description,
          icon: p.icon,
          prompt_template: p.prompt_template,
          agent_type: p.agent_type,
          agent_config: p.agent_config,
          git_clone_config: p.git_clone_config,
          timeout_seconds: p.timeout_seconds,
          webhook_config: {
            supersede_on_update: p.webhook_config?.supersede_on_update === true,
          },
          allowed_mcp_servers: ['preloop-mcp'],
          allowed_mcp_tools: p.allowed_mcp_tools.map(
            (tool: { name?: string; tool_name?: string }) => ({
              server_name: 'preloop-mcp',
              tool_name: tool.tool_name || tool.name,
            })
          ),
          trigger_event_source: this.choice.tracker,
          trigger_organization_id: project.organization_id,
          trigger_project_ids: [project.id],
          trigger_event_types: this.events,
          runner_pool: SERVER_RUNNER_POOL,
          ai_model_id: this.choice.model,
          is_enabled: true,
        });
      }
      if (this.existing) {
        const flowId = this.existing.id;
        const page = await getFlowExecutionsPage({
          flowId,
          limit: 1,
          excludeStatus: ['SKIPPED'],
        });
        if (page.rows.length) {
          const oldest =
            page.total && page.total > 1
              ? await getFlowExecutionsPage({
                  flowId,
                  limit: 1,
                  skip: page.total - 1,
                  excludeStatus: ['SKIPPED'],
                })
              : page;
          const latest = await getFlowExecution(page.rows[0].id);
          const first =
            oldest.rows[0].id === latest.id
              ? latest
              : await getFlowExecution(oldest.rows[0].id);
          if (generation === this.generation) {
            this.first = first;
            this.latest = latest;
          }
        }
      }
    } catch {
      if (generation === this.generation)
        this.error = this.existing
          ? 'Could not verify review delivery.'
          : 'Could not verify or enable the reviewer. Check flow permissions and Codex Responses API or gateway access, then retry.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }
  private get exhausted(): boolean {
    return this.minutes != null && this.minutes <= 0;
  }
  private select(key: keyof Choice, label: string, items: string[][]) {
    return html`<label
      >${label}<select
        ?disabled=${this.busy}
        @change=${(event: Event) => this.change(key, event)}
      >
        ${items.map(([id, text]) => html`<option value=${id} .selected=${this.choice[key] === id}>${text}</option>`)}
      </select></label
    >`;
  }
  private run(label: string, run: Run) {
    return html`<p>
      <a href=${'/console/flows/executions/' + run.id}>${label}</a> ·
      ${deliveryStatus(run)}
    </p>`;
  }
  private get missingEvents(): string[] {
    return this.events.filter(
      (event) => !this.existing?.trigger_event_types?.includes(event)
    );
  }
  private reviewOptions() {
    if (this.existing && this.missingEvents.length)
      return html`<p>
        An existing reviewer does not cover every selected event. Missing events
        include ${this.missingEvents.join(', ')}.
        <a href=${'/console/flows/' + this.existing.id}>Open flow</a> to adjust
        its triggers before enabling another reviewer.
      </p>`;
    if (this.existing)
      return html`<p>
          Reviewer configured ·
          <a href=${'/console/flows/' + this.existing.id}>Open flow</a>
        </p>
        ${!this.existing.is_enabled ? 'Disabled. Open the flow to resume reviews.' : !this.first && !this.busy && !this.error ? 'Waiting for a matching pull or merge request.' : nothing}
        ${this.first ? this.run('First run', this.first) : nothing}
        ${this.latest && this.latest.id !== this.first?.id ? this.run('Latest run', this.latest) : nothing}`;
    return html`
      <h2>Hosted execution</h2>
      <p>
        Preloop runs the reviewer on the server. No personal agent or local
        runner is needed.
        ${this.minutes != null ? this.minutes + ' hosted minutes remaining.' : ''}
        Provider usage is billed separately or draws on model credits.
      </p>
      ${
        this.exhausted
          ? 'Hosted minutes are exhausted. Ask your account administrator to restore hosted compute.'
          : !this.model
            ? html`<p>
                ${this.modelReason}
                <a href="/console/ai-models" target="_blank" rel="noopener"
                  >Manage models</a
                >, then return and refresh.
              </p>`
            : html` ${this.select(
                  'model',
                  'Model for hosted Codex',
                  this.models.map((m) => [
                    m.id,
                    m.name + ' · ' + m.provider_name,
                  ])
                )}
                <p>
                  Requires Responses API or gateway access. Provider access and
                  account limits are checked at run time.
                </p>
                <sl-checkbox
                  .checked=${this.confirmed}
                  ?disabled=${this.busy}
                  @sl-change=${(event: Event) => {
                    this.confirmed = (event.target as HTMLInputElement).checked;
                  }}
                  >I confirm the repository, events and model above. The tracker
                  can read code and issues, receive webhooks, post reviews and
                  comments, and edit request descriptions.</sl-checkbox
                >
                <sl-button
                  variant="primary"
                  ?disabled=${!this.confirmed || this.busy || !!this.error}
                  @click=${() => this.check(true)}
                  >Enable reviews</sl-button
                >`
      }
    `;
  }
  private settings() {
    if (this.blocked) return this.blocked;
    if (!this.preset) return nothing;
    return html`
      ${
        this.trackers.length
          ? this.select(
              'tracker',
              'Tracker',
              this.trackers.map((t) => [t.id, t.name])
            )
          : nothing
      }
      ${
        !this.project
          ? html`<p>
              <a href="/console/trackers" target="_blank" rel="noopener"
                >Connect and validate GitHub or GitLab</a
              >, grant repository access and sync projects. Return here and
              refresh.
            </p>`
          : html` ${this.select(
              'project',
              'Repository',
              this.repositories.map((p) => [
                p.id,
                this.orgs.find((o) => o.id === p.organization_id)?.name +
                  '/' +
                  p.name,
              ])
            )}
            ${this.select('trigger', 'Review pull or merge requests', [
              ['opened', 'When opened'],
              ['updates', 'When opened and updated'],
            ])}
            ${this.reviewOptions()}`
      }
    `;
  }
  render() {
    return html`<main>
      <section>
        <h1>Set up PR reviews</h1>
        ${this.settings()}
        <div role="status">
          ${this.busy ? 'Checking review setup…' : this.error}
        </div>
        <footer>
          <a href="/console/flows"
            >${this.existing ? 'Back to flows' : 'Cancel'}</a
          ><sl-button
            ?disabled=${this.busy}
            @click=${() => {
              void this.load();
            }}
            >Refresh</sl-button
          >
        </footer>
      </section>
    </main>`;
  }
}
