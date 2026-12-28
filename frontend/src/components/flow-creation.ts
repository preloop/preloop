import {
  claimDrafts,
  draftsOutliveSession,
  trackOwnDraft,
  forStorage,
} from '../services/form-drafts';
import { pageCrumb } from './page-crumb';
import { pageFrameStyles } from '../styles/page-frame';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { getFlowPreset, getUserProfile } from '../api';
import { loadCapabilities } from '../capabilities';
import { currentConsoleSession } from '../console-session';
import { consoleHref } from '../console-route-aliases';
import { hasPermission } from '../permissions';
import { readReviewCoverage } from '../repair-api';
import { REVIEW_PERMISSIONS } from '../views/authed/flows-route';
import { randomUuid } from '../utils/random-uuid';
import { gitLabProjectSummary } from '../utils/gitlab-project-filter';
import { Router } from '../router';
import {
  CreationError,
  createReviewedFlow,
  creationReceipt,
  previewCreation,
  suggestCheck,
  type CheckSuggestion,
  type CreationPlan,
  type CreationReceipt,
  type FlowChoice,
} from '../flow-creation-api';
import { flowDetailLayout } from '../views/authed/flow-detail-route';
import consoleStyles from '../styles/console-styles.css?inline';
import { confirmDialog } from './confirm-dialog';
import { renderFlowSteps, flowStepsStyles } from './flow-steps';
import { flowRuntimeLabel } from '../utils/flow-runtime';
import type { GitCloneConfig } from '../types';
import {
  needsRepositoryChecks,
  withCheckChoice,
  type CheckChoice,
} from '../utils/verification-profile';
import { presetEvent, reviewPreset } from './flow-choice-list';
import type { CreationEditor, PreloopFlowForm } from './preloop-flow-form';
import './preloop-flow-form';
import './what-this-allows';

interface SavedDraft {
  preset?: string;
  name: string;
  editor?: string;
  step: number;
  enabled?: boolean;
  request?: string;
  pending?: boolean;
  entry: string;
}

const blank: FlowChoice = {
  id: 'blank',
  name: 'Start blank',
  trigger_event_source: 'manual',
};
const steps = ['Preset', 'Setup', 'Review', 'Saved'];
const route = '/console/flows/new';

function suggestedName(row: FlowChoice): string {
  if (row.id === 'blank') return '';
  return row.account_id ? row.name + ' flow' : row.name;
}

/** Recheck one quick setup selection before opening it in the full editor. */
async function reviewDraft(
  preset: FlowChoice,
  params: URLSearchParams,
  signal: AbortSignal
): Promise<CreationEditor['preset']> {
  const tracker = params.get('trackerId');
  const project = params.get('project');
  const model = params.get('ai_model_id');
  const trigger = params.get('review_trigger');
  if (
    !reviewPreset(preset) ||
    !tracker ||
    !project ||
    !model ||
    (trigger !== 'opened' && trigger !== 'updates')
  )
    return;
  const coverage = await readReviewCoverage(
    tracker,
    [project],
    trigger,
    model,
    signal
  );
  const target = coverage.repositories[0];
  if (
    coverage.preset_id !== preset.id ||
    target?.project_id !== project ||
    target.state !== 'uncovered' ||
    target.blocker ||
    !target.plan_digest ||
    !target.samples?.length ||
    !coverage.events.length
  )
    return;
  return {
    ...preset,
    ai_model_id: model,
    runner_pool: 'server',
    trigger_event_types: coverage.events,
  };
}

/** Only the working copy belongs in tab storage. Never persist a provider response. */
function safeDraft(text: string): string {
  return JSON.stringify(JSON.parse(text), (key, value) =>
    /(?:^|_)(?:password|secret|token|key_material|api_key|credential|credentials|private_key|custom_commands|authorization)$/i.test(
      key
    )
      ? undefined
      : value
  );
}

function priceLine(price: CreationPlan['price']): string {
  if (!price) return 'Price unavailable. Usage depends on each run.';
  const rates = [
    ['input per million tokens', price.input_per_1m],
    ['output per million tokens', price.output_per_1m],
    ['cached input per million', price.cached_input_per_1m],
    ['per million tokens', price.blended_per_1m],
    ['per request', price.request_price],
  ]
    .filter(([, rate]) => typeof rate === 'number')
    .map(([label, rate]) => `${price.currency} ${rate} ${label}`);
  return rates.length ? rates.join(' · ') : 'Price unavailable.';
}

@customElement('flow-creation')
export class FlowCreation extends LitElement {
  @property() search = '';
  @state() private step = 1;
  @state() private selected?: FlowChoice;
  @state() private name = '';
  @state() private error = '';
  @state() private busy = false;
  @state() private ready = false;
  @state() private denied = false;
  @state() private revoked = false;
  @state() private canView = false;
  @state() private canCreate = false;
  @state() private chat = false;
  @state() private editor?: CreationEditor;
  @state() private loaded = false;
  @state() private plan?: CreationPlan;
  @state() private saved?: CreationReceipt;
  @state() private pending = false;
  @state() private storageError = false;
  @state() private resumed = false;
  @state() private reading = false;
  /** The submitted clone settings, before any choice about checks. */
  @state() private clone?: GitCloneConfig;
  @state() private checks?: CheckChoice;
  @state() private checkMode: 'command' | 'docs' = 'command';
  @state() private checkCommand = '';
  @state() private suggestion?: CheckSuggestion;
  private flow?: Record<string, unknown>;
  private snapshot?: string;
  private entry = '';
  private key = '';
  private permissions: string[] | null = null;
  private requestId?: string;
  private recovery?: SavedDraft;
  private timer?: number;
  private directory?: { id: string; value: Promise<FlowChoice | undefined> };
  private generation = 0;
  private abort = new AbortController();
  private release?: () => void;
  private untrack?: () => void;
  private leaving = false;
  private dirty = false;

  private get params(): URLSearchParams {
    return new URLSearchParams(this.search);
  }
  private get form(): PreloopFlowForm | null {
    return this.renderRoot.querySelector<PreloopFlowForm>('preloop-flow-form');
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.abort = new AbortController();
    this.release = currentConsoleSession()?.cache.onDispose(() =>
      this.revoke()
    );
    this.untrack = trackOwnDraft(() => this.key);
    window.addEventListener('beforeunload', this.warn);
    document.addEventListener('visibilitychange', this.visible);
    void this.start();
  }
  disconnectedCallback(): void {
    this.generation++;
    this.abort.abort();
    this.release?.();
    this.untrack?.();
    clearTimeout(this.timer);
    window.removeEventListener('beforeunload', this.warn);
    document.removeEventListener('visibilitychange', this.visible);
    super.disconnectedCallback();
  }
  private revoke(): void {
    this.revoked = true;
    this.generation++;
    this.abort.abort();
    clearTimeout(this.timer);
    this.plan =
      this.saved =
      this.editor =
      this.selected =
      this.flow =
      this.directory =
      this.recovery =
        undefined;
    this.name = '';
    this.snapshot = undefined;
    this.error = '';
    this.dirty = false;
    // Lost access removes the draft. A session that only ended keeps it for
    // the same person, who comes back to this page after signing in.
    if (!draftsOutliveSession()) this.forget();
  }
  private warn = (event: BeforeUnloadEvent): void => {
    if (this.dirty && !this.leaving) {
      event.preventDefault();
      event.returnValue = '';
    }
  };
  private visible = (): void => {
    clearTimeout(this.timer);
    if (
      !document.hidden &&
      this.canView &&
      this.step === 4 &&
      !this.saved?.first_execution_id
    )
      void this.check();
  };
  private get focusTarget(): HTMLElement | undefined {
    let active = document.activeElement;
    while (active?.shadowRoot?.activeElement)
      active = active.shadowRoot.activeElement;
    return active instanceof HTMLElement ? active : undefined;
  }
  async confirmLeave(): Promise<boolean> {
    if (this.leaving || this.revoked) return true;
    if (this.pending) return true;
    if (
      this.dirty &&
      !(await confirmDialog({
        signal: this.abort.signal,
        returnFocusOnCancel: this.focusTarget,
        title: 'Discard unsaved changes?',
        message: 'Your flow has unsaved changes.',
        detail: 'Leave without saving this draft?',
        confirmLabel: 'Discard changes',
        variant: 'danger',
      }))
    )
      return false;
    this.forget();
    this.dirty = false;
    return true;
  }
  private forget(): void {
    try {
      if (this.key) sessionStorage.removeItem(this.key);
    } catch {
      this.storageError = true;
    }
  }
  private persist(): void {
    if (!this.key || this.revoked || !this.isConnected) return;
    const state: SavedDraft = this.saved
      ? { name: '', step: 4, entry: this.entry, request: this.requestId }
      : {
          entry: this.entry,
          preset: this.selected?.id,
          name: this.name,
          step: this.step,
          editor: this.snapshot,
          enabled: this.flow?.is_enabled as boolean | undefined,
          request: this.requestId,
          pending: this.pending,
        };
    try {
      if (state.editor)
        state.editor = JSON.stringify(
          forStorage(JSON.parse(state.editor)).data
        );
      claimDrafts();
      sessionStorage.setItem(this.key, JSON.stringify(forStorage(state).data));
      this.storageError = false;
    } catch {
      this.storageError = true;
    }
  }
  private async start(retry?: SavedDraft): Promise<void> {
    const generation = ++this.generation;
    this.error = '';
    const session = currentConsoleSession();
    try {
      const profile = session ? null : await getUserProfile();
      if (generation !== this.generation) return;
      this.permissions = session
        ? session.permissions
        : (profile?.permissions ?? null);
      this.canView = hasPermission(this.permissions, 'view_flows');
      this.canCreate = hasPermission(this.permissions, 'create_flows');
      this.denied = !this.canCreate;
      const scope = session?.cache.scope;
      const params = this.params;
      const review = params.has('review_trigger');
      const entryKeys = review
        ? ['preset_id', 'review_trigger', 'ai_model_id', 'trackerId', 'project']
        : ['preset_id', 'agent_id', 'agent_type', 'runner_pool'];
      this.entry = new URLSearchParams(
        [...params].filter(([key]) => entryKeys.includes(key))
      ).toString();
      if (scope)
        this.key =
          'flow-creation:' +
          JSON.stringify([
            scope.account,
            scope.person,
            scope.effectivePerson,
            scope.scope,
            scope.accessRevision,
          ]);
      let stored: SavedDraft | undefined;
      try {
        const raw = this.key && sessionStorage.getItem(this.key);
        if (raw) {
          const state: SavedDraft = JSON.parse(raw);
          if (state.entry === this.entry || params.get('draft') === 'flow') {
            stored = state;
            this.entry = state.entry;
          }
        }
      } catch {
        this.forget();
      }
      if (retry) stored = { ...retry, pending: false, step: 2 };
      if (
        new URLSearchParams(this.entry).has('review_trigger') &&
        !REVIEW_PERMISSIONS.every((right) =>
          hasPermission(this.permissions, right)
        )
      ) {
        this.denied = this.ready = true;
        return;
      }
      if (!this.canCreate && !this.canView) {
        this.ready = true;
        this.forget();
        return;
      }
      this.ready = true;
      if (stored?.request && (stored.step === 4 || stored.pending)) {
        this.requestId = stored.request;
        this.pending = !!stored.pending;
        this.step = 4;
        if (!this.canView) {
          if (!this.pending) this.accept({ saved: true });
          else this.step = 2;
          this.pending = false;
          if (this.saved) return;
        } else {
          this.recovery = stored;
          this.denied = false;
          void this.check();
          return;
        }
      }
      if (!this.canCreate) {
        this.forget();
        return;
      }
      this.requestId = stored?.request;
      const preset = stored?.preset || params.get('preset_id');
      if (!preset) return;
      if (preset !== 'blank' && !this.canView) {
        this.denied = true;
        return;
      }
      this.busy = true;
      const row = preset === 'blank' ? blank : await getFlowPreset(preset);
      if (generation !== this.generation) return;
      if (review && !stored?.editor && preset === params.get('preset_id')) {
        const draft = await reviewDraft(row, params, this.abort.signal);
        if (generation !== this.generation) return;
        if (!draft) {
          this.error =
            'Return to Set up review and check the repository again.';
          return;
        }
        this.selected = draft;
      } else this.selected = row;
      this.name = stored?.name ?? suggestedName(row);
      if (stored) {
        this.resumed = this.dirty = true;
        this.snapshot = stored.editor;
        if (stored.step > 1) {
          this.step = 2;
          this.mountEditor(stored.enabled);
        }
      }
    } catch (e) {
      if (generation !== this.generation) return;
      if ([401, 403].includes((e as { status: number })?.status)) this.revoke();
      else this.error = 'Could not load choices.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private warm(row: FlowChoice): void {
    if (
      (this.busy && this.selected?.id !== row.id) ||
      this.directory?.id === row.id
    )
      return;
    this.directory = {
      id: row.id,
      value: getFlowPreset(row.id).catch(() => undefined),
    };
  }
  private async choose(row: FlowChoice): Promise<void> {
    if (this.busy || !this.canCreate || this.selected?.id === row.id) return;
    if (
      this.dirty &&
      (this.snapshot ||
        (this.name.trim() &&
          this.name !== (this.selected && suggestedName(this.selected)))) &&
      !(await confirmDialog({
        signal: this.abort.signal,
        returnFocusOnCancel: this.focusTarget,
        title: 'Replace your edits?',
        message:
          'Switching presets replaces the current name, prompt, tools and trigger.',
        confirmLabel: 'Switch preset',
      }))
    )
      return;
    if (this.revoked) return;
    if (reviewPreset(row)) {
      this.forget();
      this.dirty = false;
      Router.go(route + '?setup=reviews');
      return;
    }
    this.editor = undefined;
    this.flow = undefined;
    this.clearChecks();
    this.snapshot = undefined;
    this.requestId = undefined;
    this.loaded = false;
    this.plan = undefined;
    this.error = '';
    this.resumed = false;
    this.selected = row;
    this.name = suggestedName(row);
    if (row.id !== 'blank') this.warm(row);
    this.dirty = true;
    this.persist();
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('[data-name]')?.focus();
  }
  private mountEditor(enabled?: boolean): void {
    const params = new URLSearchParams(this.entry);
    // On reload the old preset link must not override a tracker changed in
    // Setup. Only a deliberate return from Connect replaces a draft's source.
    for (const key of ['trackerId', 'project']) {
      params.delete(key);
      if (this.snapshot && this.params.get('draft') !== 'flow') continue;
      const value = this.params.get(key);
      if (value) params.set(key, value);
    }
    this.editor = {
      name: this.name.trim(),
      preset: this.selected?.id === 'blank' ? undefined : { ...this.selected! },
      permissions: this.permissions,
      restored: this.snapshot,
      params,
    };
    if (enabled !== undefined) this.flow = { is_enabled: enabled };
    void loadCapabilities().then((caps) => {
      if (!this.revoked) this.chat = caps.has('chat_connections');
    });
  }
  private async advance(): Promise<void> {
    if (this.busy || this.pending || this.revoked || !this.canCreate) return;
    if (this.step === 2) {
      this.form?.submitCreation();
      return;
    }
    if (this.step === 3) {
      await this.create();
      return;
    }
    if (!this.selected || !this.name.trim()) {
      this.error = this.selected
        ? 'Name this flow.'
        : 'Choose a preset or Start blank.';
      this.renderRoot.querySelector<HTMLElement>('[data-name]')?.focus();
      return;
    }
    this.busy = true;
    try {
      if (
        !this.editor &&
        this.selected.id !== 'blank' &&
        !('prompt_template' in this.selected)
      ) {
        this.warm(this.selected);
        const row = await this.directory?.value;
        if (!this.isConnected || this.revoked) return;
        if (!row) {
          this.directory = undefined;
          this.error = 'Could not load choices.';
          return;
        }
        this.selected = { ...this.selected, ...row };
      }
      if (!this.editor) this.mountEditor();
      else if (this.form)
        this.form.flow = { ...this.form.flow, name: this.name.trim() };
      this.dirty = true;
      await this.go(2);
    } finally {
      this.busy = false;
    }
  }
  private async go(step: number): Promise<void> {
    this.error = '';
    this.step = step;
    this.persist();
    await this.updateComplete;
    const title = this.renderRoot.querySelector<HTMLElement>('h1');
    title?.focus({ preventScroll: true });
    this.scrollIntoView({ block: 'start' });
  }
  private connect(path: string): void {
    this.persist();
    if (!this.key) this.storageError = true;
    if (this.storageError) return;
    this.leaving = true;
    Router.go(consoleHref(path));
  }
  private onDraft(event: CustomEvent<string>): void {
    this.loaded = true;
    this.snapshot = safeDraft(event.detail);
    this.persist();
  }
  private submit(
    event: CustomEvent<{
      flow: Record<string, unknown>;
      waitUntil: (work: Promise<void>) => void;
    }>
  ): void {
    event.stopPropagation();
    if (this.step !== 2 || this.busy || this.revoked) return;
    const flow = structuredClone(event.detail.flow);
    flow.is_enabled = this.flow?.is_enabled ?? flow.is_enabled;
    this.flow = flow;
    this.clone = flow.git_clone_config as GitCloneConfig | undefined;
    // Going back to Setup must not drop a choice already made in Review.
    if (this.checks) this.applyChecks(this.checks);
    event.detail.waitUntil(this.preview().then(() => this.suggest()));
  }
  private clearChecks(): void {
    this.clone = this.checks = this.suggestion = undefined;
    this.checkMode = 'command';
    this.checkCommand = '';
  }
  private applyChecks(choice: CheckChoice): void {
    const { clone } = this;
    if (!clone?.verification || !needsRepositoryChecks(clone)) return;
    this.checks = choice;
    this.flow = {
      ...this.flow,
      git_clone_config: {
        ...clone,
        verification: withCheckChoice(clone.verification, choice),
      },
    };
  }
  /** Offer a detected command. A failed read only leaves the field empty. */
  private async suggest(): Promise<void> {
    if (!this.plan?.checks_required || !this.flow) return;
    const { clone } = this;
    try {
      const found = await suggestCheck(this.flow, this.abort.signal);
      if (this.clone !== clone || this.revoked) return;
      this.suggestion = found;
      if (!this.checkCommand && found.command)
        this.checkCommand = found.command;
    } catch {
      /* The person types the command. */
    }
  }
  /** Whether the draft holds the choice the controls show. */
  private get checksApplied(): boolean {
    if (!needsRepositoryChecks(this.clone)) return true;
    const applied = this.checks;
    if (!applied) return false;
    return 'docsOnly' in applied
      ? this.checkMode === 'docs'
      : this.checkMode === 'command' &&
          applied.command === this.checkCommand.trim();
  }
  private checkChoice(): unknown {
    if (!needsRepositoryChecks(this.clone)) return nothing;
    const command = this.checkCommand.trim();
    const found = this.suggestion;
    const disabled = this.busy || this.pending;
    return html`<section class="checks" data-checks>
      <sl-radio-group
        label="Checks before a pull request"
        .value=${this.checkMode}
        @sl-change=${(event: Event) => {
          this.checkMode = (event.target as HTMLInputElement).value as
            'command' | 'docs';
        }}
      >
        <sl-radio value="command" ?disabled=${disabled}
          >Run a test or lint command</sl-radio
        >
        <sl-radio value="docs" ?disabled=${disabled}
          >Docs only for now</sl-radio
        >
      </sl-radio-group>
      ${
        this.checkMode === 'command'
          ? html`<sl-input
              data-check-command
              label="Command"
              placeholder="npm test"
              help-text=${
                found?.command && this.checkCommand === found.command
                  ? `Suggested from ${found.detected_from} in ${found.repository}. Check it before you use it.`
                  : 'Runs in the repository. A pull request opens only when it succeeds.'
              }
              maxlength="4000"
              .value=${this.checkCommand}
              ?disabled=${disabled}
              @sl-input=${(event: Event) => (this.checkCommand = (event.target as HTMLInputElement).value)}
            ></sl-input>`
          : html`<p>
              Changes to documentation can open a pull request. Any other change
              is blocked until you add a command to the flow.
            </p>`
      }
      ${
        this.checksApplied
          ? html`<p role="status">
              ${this.checkMode === 'docs' ? 'Docs only for now.' : 'This command runs before each pull request.'}
            </p>`
          : html`<sl-button
              size="small"
              variant="primary"
              data-use-checks
              ?disabled=${disabled || (this.checkMode === 'command' && !command)}
              @click=${() => {
                this.applyChecks(
                  this.checkMode === 'docs' ? { docsOnly: true } : { command }
                );
                void this.preview();
              }}
              >${this.checkMode === 'docs' ? 'Continue with docs only' : 'Use this command'}</sl-button
            >`
      }
    </section>`;
  }
  private async preview(): Promise<void> {
    if (!this.flow || this.busy) return;
    this.busy = true;
    this.error = '';
    this.plan = undefined;
    try {
      const result = await previewCreation(this.flow, this.abort.signal);
      if (this.revoked || !this.isConnected) return;
      this.plan = result;
      await this.go(3);
    } catch (e) {
      this.failure(e);
    } finally {
      this.busy = false;
    }
  }
  private failure(e: unknown): void {
    if (e instanceof CreationError && [401, 403].includes(e.status)) {
      this.revoke();
      return;
    }
    this.error =
      e instanceof CreationError
        ? e.message
        : 'Could not check the flow. Try again.';
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>('[role=alert]')?.focus()
    );
  }
  private async create(): Promise<void> {
    if (!this.flow || !this.plan || this.plan.blockers.length) return;
    if (!this.checksApplied) return;
    this.busy = true;
    this.pending = true;
    this.error = '';
    this.requestId ??= randomUuid();
    this.persist();
    try {
      const result = await createReviewedFlow(
        this.flow,
        this.plan.plan_digest,
        this.requestId,
        AbortSignal.any([this.abort.signal, AbortSignal.timeout(15000)])
      );
      this.accept(result);
    } catch (e) {
      if (this.revoked || !this.isConnected) return;
      if (e instanceof CreationError && e.status >= 400 && e.status < 500) {
        this.pending = false;
        this.plan = undefined;
        this.persist();
        this.failure(e);
      } else if (!this.canView) {
        this.pending = false;
        this.error = 'Could not confirm the save. Retry with the same request.';
        this.persist();
      } else await this.check();
    } finally {
      this.busy = false;
    }
  }
  private accept(result: CreationReceipt): void {
    if (this.revoked || !this.isConnected) return;
    if (!result?.saved) throw new Error('Missing receipt');
    clearTimeout(this.timer);
    const first = !this.saved;
    if (first)
      currentConsoleSession()?.cache.invalidate(
        'flows',
        'flows.count',
        'flow.summary',
        'flow',
        'home',
        'plan'
      );
    this.saved = result;
    this.dirty = false;
    this.pending = false;
    this.error = '';
    this.step = 4;
    this.snapshot =
      this.flow =
      this.editor =
      this.selected =
      this.plan =
      this.directory =
      this.recovery =
        undefined;
    this.persist();
    if (first) void this.go(4);
    if (
      result.can_view_runs &&
      result.enabled &&
      !result.first_execution_id &&
      !document.hidden
    )
      this.timer = window.setTimeout(() => void this.check(), 10000);
  }
  private async check(): Promise<void> {
    if (!this.requestId || this.reading || this.revoked) return;
    this.reading = true;
    this.error = '';
    clearTimeout(this.timer);
    const request = this.requestId;
    try {
      const result = await creationReceipt(request, this.abort.signal);
      if (this.requestId === request) this.accept(result);
    } catch (e) {
      if (this.requestId !== request || this.revoked || !this.isConnected)
        return;
      if (e instanceof CreationError && e.status === 410) {
        this.forget();
        this.saved = undefined;
        this.requestId = undefined;
        this.recovery = undefined;
        this.step = 1;
        this.dirty = false;
        this.pending = false;
        this.error = 'This flow has been deleted.';
        this.denied = !this.canCreate;
      } else if (
        e instanceof CreationError &&
        e.status === 404 &&
        this.pending
      ) {
        if (!this.canCreate) {
          this.revoke();
          return;
        }
        this.pending = false;
        if (this.recovery) {
          const stored = this.recovery;
          this.recovery = undefined;
          this.step = 1;
          await this.start(stored);
        } else this.persist();
        if (!this.error)
          this.error =
            'No receipt yet. Review again or retry with the same request.';
      } else if (e instanceof CreationError && [401, 403].includes(e.status))
        this.revoke();
      else this.error = 'Could not confirm the first event. Check again.';
    } finally {
      this.reading = false;
    }
  }
  private reset(): void {
    this.forget();
    this.clearChecks();
    this.dirty = false;
    this.requestId = undefined;
    this.saved = undefined;
    this.step = 1;
    this.name = '';
    this.error = '';
    this.entry = '';
    this.loaded = false;
    this.resumed = false;
    this.denied = !this.canCreate;
    clearTimeout(this.timer);
  }
  private picker(): unknown {
    const row = this.selected;
    const event = row ? presetEvent(row) : '';
    return html`<div class="flow-grid">
      <section class="flow-card">
        <h2>Choose a preset</h2>
        ${
          this.canView
            ? html`<flow-choice-list
                data-agent-field="preset"
                kind="preset"
                .selected=${row ? [row.id] : []}
                @choice=${(e: CustomEvent<FlowChoice>) => void this.choose(e.detail)}
                @warm=${(e: CustomEvent<FlowChoice>) => this.warm(e.detail)}
              ></flow-choice-list>`
            : html`<sl-button @click=${() => this.choose(blank)}
                >Start blank</sl-button
              >`
        }
      </section>
      <aside class="flow-card" ?data-selected=${!!row}>
        <h2>What you need</h2>
        <p>A trigger, an agent and a place to run.</p>
        ${
          row
            ? html`<strong>${row.name}</strong>
                <div data-agent-mark="preset"></div>
                <p>
                  ${event}${row.agent_type ? ' · ' + flowRuntimeLabel(row.agent_type) : ''}
                </p>
                ${event.startsWith('Tracker') ? html`<p>Choose an existing tracker and the repositories it can use, or connect one in Setup.</p>` : nothing}
                <sl-input
                  data-name
                  data-agent-field="name"
                  ?data-agent-default=${this.name === suggestedName(row)}
                  label="Flow name"
                  required
                  .value=${this.name}
                  @sl-input=${(e: Event) => {
                    this.name = (e.target as HTMLInputElement).value;
                    this.dirty = true;
                    this.error = '';
                    this.persist();
                  }}
                ></sl-input>`
            : nothing
        }
        ${row?.description ? html`<p>${row.description}</p>` : nothing}
        ${row?.reads_artifacts ? html`<p>This flow can read its own artifacts. Reading other agents’ artifacts requires an account grant.</p>` : nothing}
        <p>Trackers and chat are requested only when the flow uses them.</p>
      </aside>
    </div>`;
  }
  private review(): unknown {
    const p = this.plan;
    return html`<div class="flow-grid">
      <section class="flow-card">
        <h2>${this.name}</h2>
        <sl-switch
          .checked=${this.flow?.is_enabled === true}
          ?disabled=${this.busy || this.pending}
          @sl-change=${(event: Event) => {
            this.flow = {
              ...this.flow,
              is_enabled: (event.target as HTMLInputElement).checked,
            };
            void this.preview();
          }}
          >Enable on creation</sl-switch
        >
        ${this.checkChoice()}
        ${
          p
            ? html`
                <p>
                  ${this.flow?.is_enabled ? 'This flow can run on every matching event and use the listed tools.' : 'This flow will stay paused until you resume it. It can then use the listed tools.'}
                </p>
                <dl>
                  ${[
                    ['First trigger', p.trigger],
                    [
                      'GitLab project IDs',
                      gitLabProjectSummary(this.flow?.trigger_config),
                    ],
                    ['Repositories', p.repositories.join(', ')],
                    [
                      'Agent',
                      flowRuntimeLabel(this.flow?.agent_type as string),
                    ],
                    ['Model', p.model || 'No account model selected'],
                    ['Runner', p.runner],
                    [
                      'Tools',
                      p.tools.map((n) => n.replace(/_/g, ' ')).join(', ') ||
                        'None selected',
                    ],
                    ['Price', priceLine(p.price)],
                  ].map(([label, value]) =>
                    value
                      ? html`<div>
                          <dt>${label}</dt>
                          <dd>${value}</dd>
                        </div>`
                      : nothing
                  )}
                </dl>
                <details>
                  <summary>Prompt</summary>
                  <p class="prompt">${this.flow?.prompt_template}</p>
                </details>
                ${p.requirements.map((text) => html`<p role="status">${text}</p>`)}
                ${this.chat && this.flow?.chat_alias && p.requirements.some((r) => r.includes('chat')) ? html`<sl-button size="small" @click=${() => this.connect('/console/settings/chat')}>Connect chat</sl-button>` : nothing}
                ${this.flow?.is_enabled && p.requirements.length ? html`<p>Go back to fix these requirements or turn off Enable on creation to save paused.</p>` : nothing}
              `
            : this.busy
              ? html`<p aria-busy="true">Checking the current settings…</p>`
              : nothing
        }
      </section>
      <section class="flow-card">
        ${
          p
            ? html`<what-this-allows
                  subjectName="This flow"
                  .samples=${p.samples}
                  .allowCustom=${false}
                ></what-this-allows
                >${p.unknowns.map((note) => html`<p>${note}</p>`)}`
            : html`<h2>What this allows</h2>
                <span class="stroke"></span>`
        }
      </section>
    </div>`;
  }
  private receipt(): unknown {
    const saved = this.saved;
    return html`<section class="flow-card" aria-live="polite">
      <h2>${saved?.name || 'First event'}</h2>
      ${
        saved
          ? html`<p>
                ${
                  !saved.can_view_runs
                    ? 'Flow saved. Ask an admin for access to runs.'
                    : saved.first_execution_id
                      ? html`First run received.
                          <a
                            href=${consoleHref('/console/flows/executions/' + encodeURIComponent(saved.first_execution_id))}
                            >Open case</a
                          >`
                      : !saved.enabled
                        ? 'Saved paused. Resume to receive events.'
                        : saved.source === 'manual'
                          ? 'Ready to run. Open the flow to start the first run.'
                          : 'Waiting for the first matching event. No run yet.'
                }
              </p>
              ${saved.can_view_runs && !saved.first_execution_id ? html`<sl-button size="small" ?disabled=${this.reading} @click=${() => this.check()}>Check again</sl-button>` : nothing}
              ${this.canCreate ? html`<sl-button size="small" @click=${this.reset}>New flow</sl-button>` : nothing}`
          : this.reading
            ? html`<p aria-busy="true">Checking for a saved flow…</p>`
            : nothing
      }
    </section>`;
  }
  render(): unknown {
    const blocked = this.revoked || this.denied;
    return html`<div
      class="flow-page"
      data-agent-form=${this.resumed || this.step === 4 ? nothing : 'flow.create'}
      data-agent-restored=${this.resumed && this.step !== 4 ? 'flow.create' : nothing}
      @choices-denied=${() => this.revoke()}
    >
      <div class="page-top">
        ${pageCrumb([{ label: 'Flows', href: '/console/flows' }], 'New flow')}
        <header class="flow-head page-head">
          <div class="flow-title">
            <h1 tabindex="-1">New flow</h1>
            <p class="flow-sentence page-state">
              ${
                this.step <= 2 &&
                this.params.has('review_trigger') &&
                this.selected &&
                reviewPreset(this.selected)
                  ? 'In Setup, change summary and privacy settings under Agent, model and runner.'
                  : 'Choose the event and what happens next.'
              }
            </p>
          </div>
          <div class="flow-actions page-actions">
            ${
              this.step < 4 && !blocked
                ? html`<sl-button
                      size="small"
                      ?disabled=${this.busy || this.pending}
                      @click=${() => (this.step === 1 ? Router.go('/console/flows') : this.go(this.step - 1))}
                      >${this.step === 1 ? 'Cancel' : 'Back'}</sl-button
                    >
                    <sl-button
                      size="small"
                      data-primary
                      variant="primary"
                      ?disabled=${this.busy || !this.ready || this.pending || (this.step === 2 && !this.loaded) || (this.step === 3 && !!this.plan && (this.plan.blockers.length > 0 || !this.checksApplied))}
                      @click=${() => (this.step === 3 && !this.plan ? this.preview() : this.advance())}
                      >${this.busy ? (this.pending ? 'Creating…' : 'Checking…') : this.step < 3 ? 'Continue' : this.plan ? 'Create flow' : 'Review again'}</sl-button
                    >`
                : !blocked && this.saved?.flow_id
                  ? html`<sl-button
                      size="small"
                      variant="primary"
                      href=${'/console/flows/' + encodeURIComponent(this.saved.flow_id)}
                      >Open flow</sl-button
                    >`
                  : html`<sl-button
                      size="small"
                      variant="primary"
                      href="/console/flows"
                      >Back to flows</sl-button
                    >`
            }
          </div>
        </header>
      </div>
      ${renderFlowSteps(steps, this.step)}
      ${
        this.error
          ? html`<div class="flow-card" role="alert" tabindex="-1">
              ${this.error}
              ${this.step === 1 && this.error === 'Could not load choices.' ? html`<sl-button size="small" @click=${() => this.start()}>Retry</sl-button>` : this.pending || this.step === 4 ? html`<sl-button size="small" @click=${() => this.check()}>Check again</sl-button>` : nothing}
            </div>`
          : nothing
      }
      ${this.storageError ? html`<p role="status">Tab storage is unavailable. Keep this page open until you finish.</p>` : nothing}
      ${
        blocked
          ? html`<div class="flow-card" role="alert">
              ${
                this.params.has('review_trigger')
                  ? 'Ask an admin for permission to set up reviews.'
                  : 'Only flow creators may save. Ask an admin for access.'
              }
            </div>`
          : !this.ready
            ? html`<div class="flow-card" aria-busy="true">
                <h2>Choose a preset</h2>
                <span class="stroke"></span>
              </div>`
            : html` ${this.resumed && this.step < 3 ? html`<p role="status">Draft restored. Check the settings before creating the flow.</p>` : nothing}
              ${this.step === 1 ? this.picker() : nothing}
              ${
                this.editor
                  ? html`<preloop-flow-form
                      guided
                      ?hidden=${this.step !== 2}
                      ?inert=${this.busy || this.step !== 2}
                      .creation=${this.editor}
                      @creation-draft=${this.onDraft}
                      @flow-submit=${this.submit}
                      @connect-tracker=${() => this.connect('/console/trackers?' + new URLSearchParams({ dialog: 'connect', returnTo: route + '?draft=flow' + location.hash }))}
                    ></preloop-flow-form>`
                  : nothing
              }
              ${this.step === 3 ? this.review() : this.step === 4 ? this.receipt() : nothing}`
      }
    </div>`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    flowDetailLayout,
    flowStepsStyles,
    css`
      :host {
        display: block;
        min-width: 0;
        color: var(--sl-color-neutral-900);
      }
      [hidden] {
        display: none !important;
      }
      .flow-page {
        gap: var(--sl-spacing-medium);
        font-size: var(--console-text-body);
      }
      .flow-grid > * {
        min-width: 0;
        overflow-wrap: anywhere;
      }
      p,
      dd {
        line-height: 1.55;
        overflow-wrap: anywhere;
      }
      .checks {
        display: grid;
        gap: var(--sl-spacing-small);
        justify-items: start;
        margin-block: var(--sl-spacing-medium);
        padding-top: var(--sl-spacing-medium);
        border-top: 1px solid var(--console-hairline);
      }
      .checks sl-input {
        width: 100%;
      }
      .checks p {
        margin: 0;
      }
      p,
      dt {
        color: var(--console-meta-color);
      }
      .prompt {
        white-space: pre-wrap;
      }
      ol.flow-steps {
        margin-bottom: 0;
      }
      dl > div {
        display: grid;
        grid-template-columns: 9rem minmax(0, 1fr);
        padding-block: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
      }
      dd {
        margin: 0;
      }
      summary {
        cursor: pointer;
      }
      @media (min-width: 1200px) {
        .flow-grid {
          grid-template-columns: minmax(0, 2fr) minmax(18rem, 1fr);
        }
      }
      @media (max-width: 1099px) {
        aside[data-selected] {
          grid-row: 1;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host {
          --sl-input-height-small: 44px;
          --sl-input-height-medium: 44px;
        }
        sl-switch::part(base),
        a,
        summary {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
      }
      @media (max-width: 767px) {
        header,
        .flow-head {
          display: contents;
        }
        .flow-actions {
          order: 10;
          position: sticky;
          bottom: calc(-1 * var(--sl-spacing-medium));
          background: var(--console-page);
          padding: var(--sl-spacing-small) 0;
          z-index: 2;
          justify-content: space-between;
        }
        .flow-crumb {
          margin: 0;
        }
        .flow-card {
          padding: var(--sl-spacing-medium);
        }
        ol.flow-steps {
          gap: var(--sl-spacing-small);
          justify-content: space-between;
        }
        ol.flow-steps li {
          gap: var(--sl-spacing-2x-small);
        }
        dl > div {
          grid-template-columns: minmax(0, 1fr);
        }
        .flow-head {
          gap: var(--sl-spacing-small);
        }
        .flow-sentence {
          min-height: 0;
        }
        aside p {
          margin-block: var(--sl-spacing-x-small);
        }
      }
    `,
    pageFrameStyles,
  ];
}
