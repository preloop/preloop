import { memberName } from '../../utils/member-name';
import { FormDraft } from '../../controllers/form-draft';
import { failureText, gotNoAnswer } from '../../utils/save-failure';
import { focusTitle } from '../../components/tool-directory';
import { focusedElement } from '../../utils/focused-element';
import { sortChoices } from '../../components/page-filters';
import '../../components/page-filters';
import { pageFrameStyles } from '../../styles/page-frame';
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
import {
  type BudgetBasis,
  type BudgetPolicy,
  type BudgetPolicyCreate,
  deleteBudgetPolicy,
  extractErrorMessage,
  fetchWithAuth,
  getAIModel,
  getConfigurationCapabilities,
  getUserProfile,
  hasPermission,
} from '../../api';
import { modelSource } from './model-data';
import { REST_API_PREFIX } from '../../api-path';
import {
  INBOX_CHANGED_EVENT,
  refreshInboxCount,
} from '../../console-inbox-item';
import {
  ConsolePager,
  type CursorPage,
  type ConsoleCount,
} from '../../console-paging';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  currentConsoleSession,
  isHistoryTraversal,
} from '../../console-session';
import { type ConsoleRow } from '../../components/console-windowed-list';
import '../../components/console-windowed-list';
import '../../components/notify-recipients-field';
import type { NotifyRecipientsValue } from '../../components/notify-recipients-field';
import { consoleDialogStyles } from '../../styles/console-dialog';
import consoleStyles from '../../styles/console-styles.css?inline';
import type { User, Team } from '../../types';
import {
  BASIS_CHOICES,
  ESTIMATE_BASIS,
  ESTIMATE_HELP,
  ESTIMATE_LABEL,
  allowsEstimate,
  budgetAmount,
  isEstimate,
} from '../../utils/budget-basis';
import { budgetForecast, forecastEndLabel } from '../../utils/budget-forecast';
import { replaceListFilters } from '../../utils/list-filter-url';
import { formatUsd, formatUsdExact } from '../../utils/money';
import { statusBadge } from '../../utils/status-badge';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '../../components/price-gap-fix';

interface Receipt {
  kind: string;
  recipient: string;
  email: string;
  mobile: string;
  inbox: boolean;
  spent: number;
  projected: number | null;
  refused: boolean;
  advance_impossible: boolean;
  created_at: string;
}
interface Row extends BudgetPolicy {
  name: string;
  scope: string;
  state: string;
  receipts: Receipt[];
  gaps: string[];
  version: string;
  /** Missing on servers that do not say; the link is then offered. */
  target_available?: boolean;
}
interface Choice {
  id: string;
  name: string;
  alias?: string;
}
interface Review {
  current: number;
  basis?: BudgetBasis;
  reset: string | null;
  token: string;
  conflict: string | null;
  sample_refused: boolean;
  samples?: Array<{ cost: number | null; refused: boolean | null }>;
  limits?: Array<{
    period: string;
    soft: number | null;
    hard: number | null;
    alias: string | null;
  }>;
  other_limits: number;
  recipients: number;
  email_enabled: boolean;
  saved?: BudgetPolicy;
}

/** What a person entered into the budget form. */
interface TypedBudget {
  scope: string;
  basis: BudgetBasis;
  target: string;
  period: string;
  alias: string;
  limit: string;
  warn: string;
  warnOnly: boolean;
  advance: boolean;
  percentage: boolean;
  manualWarning: boolean;
  notifySoft: boolean;
  notifyHard: boolean;
  sample: string;
  recipients: NotifyRecipientsValue;
  /** The saved budget that this draft started from. */
  version?: string;
}

const scopes: Record<string, string> = {
  account: 'Account',
  user: 'Person',
  managed_agent: 'Agent',
  api_key: 'API key',
  ai_model: 'Model',
  team: 'Team',
};
const periods: Record<string, string> = {
  monthly: 'Monthly',
  hourly: 'Hourly',
  daily: 'Daily',
  weekly: 'Weekly',
  yearly: 'Yearly',
  all_time: 'All time',
};
const columns = [
  { label: 'Scope', sort: 'scope' },
  { label: 'State', sort: 'state' },
  { label: 'Spend est.', numeric: true, sort: 'spend' },
  { label: 'Warn at', numeric: true },
  { label: 'Limit', numeric: true },
  { label: 'Reset' },
];
const usd = (n?: number | null): string =>
  n == null ? '—' : formatUsdExact(n);
const spent = (n?: number | null): string => (n == null ? '—' : formatUsd(n));
const date = (v?: string | null): string =>
  v
    ? new Date(v).toLocaleString('en-GB', {
        day: 'numeric',
        month: 'short',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        timeZone: 'UTC',
      }) + ' UTC'
    : 'No reset';

export function warningSuggestion(value: string): string {
  const hard = Number(value);
  return Number.isFinite(hard) && hard > 0
    ? String(Number((hard * 0.8).toPrecision(12)))
    : '';
}

async function request<T>(
  path: string,
  signal: AbortSignal,
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/budget/' + path, {
    signal,
    ...(body
      ? {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      : {}),
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || !result)
    throw Object.assign(
      new Error(
        extractErrorMessage(result, 'Could not verify yet. Check again.')
      ),
      { status: response.status }
    );
  return result as T;
}

@customElement('budgets-view')
export class BudgetsView extends LitElement {
  @property({ type: Boolean }) readOnly = true;
  @property({ type: Boolean }) embedded = false;
  @property() subjectType?: string;
  @property() subjectId?: string;
  /** Embedded only: show this budget alone and open its form. */
  @property() policyId?: string;
  @property({ type: Boolean }) builtin = false;
  @state() private filters: Record<string, string> = {};
  @state() private denied = false;
  @state() private dialog:
    'create' | 'edit' | 'detail' | 'remove' | 'test' | '' = '';
  @state() private selected?: Row;
  @state() private error = '';
  @state() private notice = '';
  @state() private busy = false;
  @state() private review?: Review;
  @state() private advanced = false;
  @state() private capabilitiesReady = false;
  @state() private scope = 'account';
  @state() private basis: BudgetBasis = 'metered';
  @state() private target = '';
  @state() private period = 'monthly';
  @state() private alias = '';
  @state() private limit = '';
  @state() private warn = '';
  @state() private warnOnly = false;
  @state() private advance = true;
  @state() private confirmed = false;
  @state() private notifySoft = true;
  @state() private notifyHard = true;
  @state() private sample = '1';
  @state() private recipients: NotifyRecipientsValue = {
    userIds: [],
    teamIds: [],
    customEmails: [],
  };
  @state() private people: User[] = [];
  @state() private teams: Team[] = [];
  @state() private choices: Choice[] = [];
  @state() private models: Choice[] = [];
  @state() private moreChoices = false;
  @state() private moreUsers = false;
  @state() private moreTeams = false;
  @state() private optionsFailure = false;
  @state() private readingDetail = false;
  private userOffset = 0;
  private teamOffset = 0;
  @state() private subjectQuery = '';
  @state() private optionError = '';
  private manualWarning = false;
  /** Somebody else saved this budget, so theirs can replace the draft. */
  @state() private outdated = false;
  private version?: string;
  private readonly typed = new FormDraft<TypedBudget>(this, {
    kind: 'budget',
    read: () => ({
      scope: this.scope,
      basis: this.basis,
      target: this.target,
      period: this.period,
      alias: this.alias,
      limit: this.limit,
      warn: this.warn,
      warnOnly: this.warnOnly,
      advance: this.advance,
      percentage: this.percentage,
      manualWarning: this.manualWarning,
      notifySoft: this.notifySoft,
      notifyHard: this.notifyHard,
      sample: this.sample,
      recipients: this.recipients,
      version: this.version,
    }),
    address: () =>
      this.embedded
        ? ''
        : '/console/spend/budgets?dialog=set' +
          (this.selected
            ? '&policy=' + encodeURIComponent(this.selected.id)
            : ''),
  });
  private self = '';
  private testId = '';
  private pager?: ConsolePager<Row>;
  private cache!: ConsoleReadCache;
  private local = false;
  private release?: () => void;
  private controller = new AbortController();
  private selectionRequest = 0;
  private activeLaunch?: AbortSignal;
  private modelCursor: string | null = null;
  private aliasCursor: string | null = null;
  private aliasSource = modelSource({}, 'last-30', 'name');
  private choicesSource = this.aliasSource;
  @state() private loadingAliases = false;
  @state() private loadingModels = false;

  private dialogRequest = 0;
  private timer?: number;
  private opened = false;
  /** Fields the launcher will fill once the editor is open. */
  private wanted: readonly string[] = [];
  private launch = false;
  private pendingEdit?: Row;
  private dialogMounted = false;
  @state() private verifyId?: string;
  protected willUpdate(changed: Map<string, unknown>): void {
    if (this.dialog) this.dialogMounted = true;
    // The dialog itself only remembers the outermost element of the page.
    if (changed.has('dialog') && this.dialog && !changed.get('dialog'))
      this.opener = focusedElement();
  }

  /** What had the focus when the dialog opened. */
  private opener: HTMLElement | null = null;

  private returnFocus(): void {
    const opener = this.opener?.isConnected
      ? this.opener
      : this.renderRoot.querySelector<HTMLElement>(
          'sl-button[variant=primary]:not([slot])'
        );
    this.opener = null;
    opener?.focus({ preventScroll: true });
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.controller = new AbortController();
    const cache = currentConsoleSession()?.cache;
    this.local = !cache;
    this.cache =
      cache ??
      new ConsoleReadCache({
        person: 'local',
        effectivePerson: 'local',
        account: 'local',
        scope: 'local',
        accessRevision: 'local',
      });
    this.release = this.cache.onDispose(() => this.revoke());
    const params = new URLSearchParams(location.search);
    if (!this.embedded)
      for (const key of [
        'q',
        'period',
        'state',
        'subject_type',
        'subject_id',
        'policy',
        'sort',
      ]) {
        const value = params.get(key);
        if (value) this.filters[key] = value;
      }
    if (this.filters.subject_type && this.filters.subject_id) {
      this.subjectType = this.filters.subject_type;
      this.subjectId = this.filters.subject_id;
    }
    if (this.subjectType && this.subjectId)
      Object.assign(this.filters, {
        subject_type: this.subjectType,
        subject_id: this.subjectId,
      });
    if (this.embedded && this.policyId) this.filters.policy = this.policyId;
    this.load();
    void this.loadCapabilities();
  }

  disconnectedCallback(): void {
    this.release?.();
    this.pager?.disconnect();
    this.controller.abort();
    if (this.local) this.cache.dispose();
    clearTimeout(this.timer);
    super.disconnectedCallback();
  }

  private revoke(): void {
    this.denied = true;
    this.pendingEdit = undefined;
    this.verifyId = undefined;
    this.typed.stop();
    this.controller.abort();
    this.pager?.disconnect();
    this.dialog = '';
    this.selected = undefined;
    this.review = undefined;
    this.people = [];
    this.teams = [];
    this.models = [];
    this.choices = [];
    this.recipients = { userIds: [], teamIds: [], customEmails: [] };
    this.cache.invalidate('budgets', 'budgets.count');
  }

  private async loadCapabilities(): Promise<void> {
    try {
      const [profile, caps] = await Promise.all([
        getUserProfile(),
        getConfigurationCapabilities(),
      ]);
      if (this.controller.signal.aborted) return;
      this.advanced = caps.advanced_budget_administration;
      this.self = profile.id;
      this.capabilitiesReady = true;
      this.people = [{ id: profile.id, username: 'Me' } as User];
      if (
        !this.embedded &&
        new URLSearchParams(location.search).get('dialog') === 'set' &&
        !this.filters.policy &&
        hasPermission(profile.permissions, 'manage_budgets')
      ) {
        this.launch = true;
        this.requestUpdate();
      }
    } catch {
      this.notice = 'Budget settings are unavailable. Reload to try again.';
    }
  }

  protected updated(changed: Map<string, unknown>): void {
    // A dialog that is mounted open does not take the focus by itself.
    if (changed.has('dialog') && this.dialog && !changed.get('dialog'))
      void focusTitle(this);
    // The message sits under a long form: on a phone the footer can hide it.
    if (changed.has('error') && this.error)
      this.renderRoot
        .querySelector('sl-dialog p[role="alert"].failure')
        ?.scrollIntoView({ block: 'nearest' });
    if (
      this.launch &&
      this.capabilitiesReady &&
      !this.readOnly &&
      !this.denied
    ) {
      this.launch = false;
      this.openEditor(this.pendingEdit);
      this.pendingEdit = undefined;
    }
    if (this.readOnly && this.dialog && this.dialog !== 'detail') this.close();
  }

  private load(): void {
    if (this.denied) return;
    const filters = { ...this.filters };
    const params = new URLSearchParams(filters);
    this.pager?.disconnect();
    const read = async <T>(path: string, signal: AbortSignal): Promise<T> => {
      try {
        return await request<T>(path, signal);
      } catch (e) {
        if (
          !signal.aborted &&
          [401, 403].includes((e as { status: number }).status)
        )
          this.revoke();
        throw e;
      }
    };
    this.pager = new ConsolePager<Row>(
      this.cache,
      { resource: 'budgets', filters },
      {
        page: (cursor, limit, signal) => {
          const query = new URLSearchParams(params);
          query.set('limit', String(limit));
          if (cursor) query.set('cursor', cursor);
          return read<CursorPage<Row>>('page?' + query, signal).then(
            (page) => ({
              ...page,
              items: page.items.map((row) => ({
                ...row,
                notification_user_ids: null,
                notification_team_ids: null,
                notification_emails: null,
                receipts: [],
              })),
            })
          );
        },
        count: (signal) => read<ConsoleCount>('count?' + params, signal),
      },
      () => this.requestUpdate()
    );
    const pager = this.pager;
    void pager.refresh(isHistoryTraversal()).then(() => {
      if (pager !== this.pager || this.denied || !pager.ready) return;
      if (filters.policy && !this.opened && pager.rows[0]) {
        this.opened = true;
        void this.inspect(
          pager.rows[0],
          this.embedded ||
            new URLSearchParams(location.search).get('dialog') === 'set'
        );
      }
    });
  }

  private filter(change: Record<string, string>, delay = false): void {
    this.filters = Object.fromEntries(
      Object.entries({ ...this.filters, policy: '', ...change }).filter(
        ([, v]) => v
      )
    );
    if (!this.embedded) replaceListFilters({ policy: null, ...change });
    clearTimeout(this.timer);
    if (delay) this.timer = window.setTimeout(() => this.load(), 150);
    else this.load();
  }

  private async subjects(append = false): Promise<void> {
    const generation = ++this.selectionRequest;
    if (!append) this.choices = [];
    this.moreChoices = false;
    this.optionError = '';
    if (this.scope === 'account' || this.selected || this.subjectType) return;
    try {
      if (this.scope === 'ai_model') {
        if (!append) {
          this.choicesSource = modelSource(
            { q: this.subjectQuery },
            'last-30',
            'name'
          );
          this.modelCursor = null;
        }
        this.loadingModels = true;
        const signal = this.controller.signal;
        const page = await this.choicesSource.page(
          this.modelCursor,
          50,
          signal
        );
        if (generation !== this.selectionRequest || signal.aborted) return;
        this.modelCursor = page.nextCursor;
        this.moreChoices = !!this.modelCursor;
        this.choices = [
          ...this.choices,
          ...page.items.map((m) => ({ id: m.id, name: m.alias || m.name })),
        ];
        return;
      }
      const items = await request<Choice[]>(
        'subjects?' +
          new URLSearchParams({
            kind: this.scope,
            q: this.subjectQuery,
            offset: String(this.choices.length),
          }),
        this.controller.signal
      );
      if (
        generation !== this.selectionRequest ||
        this.controller.signal.aborted
      )
        return;
      this.moreChoices = items.length === 50;
      this.choices = [...this.choices, ...items];
    } catch {
      if (generation === this.selectionRequest)
        this.optionError = 'Could not load these choices.';
    } finally {
      if (generation === this.selectionRequest) this.loadingModels = false;
    }
  }

  private async loadRecipients(
    kind: 'user' | 'team',
    append = false
  ): Promise<void> {
    const generation = this.dialogRequest;
    const signal = this.controller.signal;
    const offset = append
      ? kind === 'user'
        ? this.userOffset
        : this.teamOffset
      : 0;
    try {
      const items = await request<Choice[]>(
        'subjects?kind=' + kind + '&offset=' + offset,
        signal
      );
      if (generation !== this.dialogRequest || signal.aborted) return;
      if (kind === 'user') {
        this.moreUsers = items.length === 50;
        this.userOffset = offset + items.length;
        this.people = [
          ...(append
            ? this.people
            : [{ id: this.self, username: 'Me' } as User]),
          ...items
            .filter((u) => u.id !== this.self)
            .map((u) => ({ id: u.id, username: u.name }) as User),
        ];
      } else {
        this.moreTeams = items.length === 50;
        this.teamOffset = offset + items.length;
        this.teams = [...(append ? this.teams : []), ...(items as Team[])];
      }
    } catch {
      if (generation === this.dialogRequest && !signal.aborted)
        this.optionsFailure = true;
    }
  }

  private loadOptions(): void {
    this.optionsFailure = false;
    if (this.advanced) {
      void this.loadRecipients('user');
      void this.loadRecipients('team');
    }
    this.aliasSource = modelSource({}, 'last-30', 'name');
    this.aliasCursor = null;
    this.models = [];
    if (!this.selected) void this.loadModels();
  }

  private async loadModels(): Promise<void> {
    const generation = this.dialogRequest;
    const signal = this.controller.signal;
    this.loadingAliases = true;
    try {
      if (this.subjectType === 'ai_model' && this.subjectId) {
        const model = await getAIModel(this.subjectId);
        if (
          generation === this.dialogRequest &&
          !signal.aborted &&
          model.id === this.subjectId
        )
          this.models = [{ id: model.id, name: model.alias || model.name }];
        return;
      }
      const page = await this.aliasSource.page(this.aliasCursor, 50, signal);
      if (generation !== this.dialogRequest || signal.aborted) return;
      this.aliasCursor = page.nextCursor;
      this.models = [
        ...this.models,
        ...page.items.map((m) => ({
          id: m.id,
          name: m.alias || m.name,
          alias: m.alias || undefined,
        })),
      ];
    } catch {
      if (generation === this.dialogRequest && !signal.aborted)
        this.optionsFailure = true;
    } finally {
      if (generation === this.dialogRequest) this.loadingAliases = false;
    }
  }

  /**
   * Keep cancellation tied to the launcher that opened this editor.
   *
   * With a policy, that budget opens for editing as it is stored now. Named
   * fields get their controls shown, so values can go into them.
   */
  async launchEditor(
    signal: AbortSignal,
    {
      policy,
      fields = [],
    }: { policy?: string; fields?: readonly string[] } = {}
  ): Promise<void> {
    if (signal.aborted || this.readOnly || this.denied) return;
    this.activeLaunch = signal;
    signal.addEventListener(
      'abort',
      () => {
        if (this.activeLaunch !== signal) return;
        this.launch = false;
        this.pendingEdit = undefined;
        this.close();
      },
      { once: true }
    );
    this.wanted = fields;
    if (!policy) {
      this.openEditor();
      return;
    }
    // The address names this budget too. It opens once, from here.
    this.opened = true;
    await this.inspect({ id: policy } as Row, true, signal);
  }

  /** Fetch destinations on demand. They never enter the page cache. */
  private async inspect(
    row: Row,
    edit = false,
    launch?: AbortSignal
  ): Promise<void> {
    const generation = ++this.dialogRequest;
    this.notice = '';
    // A launch knows only the id. It shows nothing until the budget is read.
    if (!launch) {
      this.showDetails(row);
      this.readingDetail = true;
    }
    const signal = this.controller.signal;
    try {
      const page = await request<CursorPage<Row>>(
        'page?policy=' + encodeURIComponent(row.id),
        signal
      );
      if (
        generation !== this.dialogRequest ||
        signal.aborted ||
        launch?.aborted
      )
        return;
      const latest = page.items[0];
      if (!latest || latest.id !== row.id)
        throw Error('This budget is no longer available.');
      this.readingDetail = false;
      this.selected = latest;
      if (edit && !this.readOnly) this.openEditor(latest);
    } catch (e) {
      if (generation !== this.dialogRequest || signal.aborted) return;
      if ([401, 403].includes((e as { status: number }).status)) {
        this.revoke();
        return;
      }
      const failure =
        e instanceof Error ? e.message : 'Could not load this budget.';
      if (launch) this.notice = failure;
      else this.error = failure;
    }
  }

  openEditor(row?: Row): void {
    if (this.readOnly || this.denied || this.busy) return;
    if (!this.capabilitiesReady) {
      this.pendingEdit = row;
      this.launch = true;
      return;
    }
    this.typed.stop();
    this.readingDetail = false;
    this.outdated = false;
    this.version = row?.version;
    this.dialogRequest++;
    this.selectionRequest++;
    this.selected = row;
    this.review = undefined;
    this.error = '';
    this.notice = '';
    this.scope =
      row?.subject_type === 'global'
        ? 'account'
        : (row?.subject_type ?? this.subjectType ?? 'account');
    this.target = row ? (row.subject_id ?? '') : (this.subjectId ?? '');
    this.basis = row?.basis ?? 'metered';
    this.alias = row?.model_alias ?? '';
    this.period = row?.period ?? 'monthly';
    this.limit = String(row?.hard_limit_usd ?? '');
    this.warn = String(row?.soft_limit_usd ?? '');
    this.warnOnly = !!row && row.hard_limit_usd == null;
    this.advance = !row || row.soft_limit_usd != null;
    this.percentage = false;
    this.manualWarning = !!row;
    this.confirmed = false;
    // A limit or a warning that is about to be filled needs its control.
    if (this.wanted.includes('limit_usd') && this.basis !== ESTIMATE_BASIS)
      this.warnOnly = false;
    if (this.wanted.includes('warn_usd')) this.advance = true;
    this.wanted = [];
    if (!row && this.scope === 'team') this.count(ESTIMATE_BASIS);
    this.sample = '1';
    this.notifySoft = row?.notify_on_soft ?? true;
    this.notifyHard = row?.notify_on_hard ?? true;
    this.recipients = {
      userIds: row ? (row.notification_user_ids ?? []) : [this.self],
      teamIds: row?.notification_team_ids ?? [],
      customEmails: row?.notification_emails ?? [],
    };
    this.subjectQuery = '';
    this.optionError = '';
    this.choices = [];
    this.moreTeams = false;
    this.moreUsers = false;
    this.dialog = row ? 'edit' : 'create';
    this.putBack(
      this.typed.begin(
        row
          ? 'edit:' + row.id
          : ['new', this.subjectType, this.subjectId].filter(Boolean).join(':')
      ),
      row
    );
    void this.loadOptions();
  }

  private putBack(typed?: TypedBudget, row?: Row): void {
    if (!typed) return;
    const { version, ...fields } = typed;
    Object.assign(this, fields);
    if (row && version !== row.version) {
      this.outdated = true;
      this.error = this.theirs(row);
    }
  }

  /** Forget the draft and open the same form as it is saved. */
  private startOver(): void {
    const row = this.selected;
    this.typed.finish();
    this.openEditor(row);
    void focusTitle(this);
  }

  private showDetails(row: Row): void {
    this.readingDetail = false;
    this.selected = row;
    this.error = '';
    this.dialog = 'detail';
    this.review = undefined;
  }

  private cancel(): void {
    if (this.busy) return;
    this.typed.finish();
    this.close();
  }

  private close(): void {
    if (this.busy) return;
    this.typed.setAside();
    this.outdated = false;
    this.activeLaunch = undefined;
    this.dialogRequest++;
    this.selectionRequest++;
    this.dialog = '';
    this.readingDetail = false;
    this.selected = undefined;
    this.review = undefined;
    this.verifyId = undefined;
    this.error = '';
    if (!this.embedded) replaceListFilters({ dialog: null });
  }

  /** Switch what the budget counts. An estimate may only warn. */
  private count(basis: BudgetBasis): void {
    if (basis === this.basis) return;
    this.basis = basis;
    this.warnOnly = basis === ESTIMATE_BASIS;
    this.advance = true;
    this.percentage = false;
    this.confirmed = false;
    if (this.warnOnly) this.limit = '';
  }

  private draft(): BudgetPolicyCreate & {
    policy_id?: string;
    version?: string;
    without_warning: boolean;
    sample_usd: number;
  } {
    const soft = this.warningAmount();
    const hard = this.warnOnly || this.limit === '' ? null : Number(this.limit);
    if (this.scope !== 'account' && !this.target)
      throw Error('Choose a scope.');
    if (!this.warnOnly && (hard === null || !Number.isFinite(hard) || hard < 0))
      throw Error('Enter a nonnegative limit.');
    if (this.percentage && this.advance && !this.warnOnly && !hard)
      throw Error('A percentage needs a positive hard limit.');
    if (
      this.advance &&
      (soft === null ||
        !Number.isFinite(soft) ||
        soft <= 0 ||
        (hard !== null && soft >= hard))
    )
      throw Error('Choose a warning above zero and below the limit.');
    if (!this.advance && hard && !this.confirmed)
      throw Error('Confirm you will get no advance warning.');
    const sendWarning = this.advanced && this.advance && this.notifySoft;
    const sendRefusal = this.advanced && !this.warnOnly && this.notifyHard;
    const send = sendWarning || sendRefusal;
    if (send && !Object.values(this.recipients).some((ids) => ids.length > 0))
      throw Error('Choose a reachable recipient.');
    if (
      !this.sample ||
      !Number.isFinite(Number(this.sample)) ||
      Number(this.sample) < 0
    )
      throw Error('Enter a nonnegative call amount.');
    return {
      policy_id: this.selected?.id,
      version: this.selected?.version,
      subject_type: this.scope,
      subject_id: this.target || null,
      basis: this.basis,
      period: this.period,
      model_alias: this.alias || null,
      hard_limit_usd: hard,
      soft_limit_usd: soft,
      notify_on_soft: sendWarning,
      notify_on_hard: sendRefusal,
      notification_user_ids: send ? this.recipients.userIds : null,
      notification_team_ids: send ? this.recipients.teamIds : null,
      notification_emails: send ? this.recipients.customEmails : null,
      without_warning: this.confirmed,
      sample_usd: Number(this.sample),
    };
  }

  private async invalidate(): Promise<void> {
    this.cache.invalidate(
      'budgets',
      'budgets.count',
      'spend.series',
      'spend.attention',
      'console.inbox',
      'console.inbox.count',
      'console.home.inbox'
    );
    window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
    void refreshInboxCount();
    await this.pager?.refresh();
    if (this.embedded)
      this.dispatchEvent(
        new CustomEvent('budget-policies-changed', {
          bubbles: true,
          composed: true,
          // Hosts add these to metered spend, so an estimate stays out.
          detail: {
            policies: (this.pager?.rows ?? []).filter(
              (row) => !isEstimate(row)
            ),
          },
        })
      );
  }

  private async submit(): Promise<void> {
    if (this.readOnly || this.busy || this.denied) return;
    this.busy = true;
    this.error = '';
    const signal = this.controller.signal;
    try {
      if (this.verifyId) {
        await this.verify(this.verifyId, signal);
        return;
      }
      let id = this.selected?.id;
      if (this.dialog === 'remove' && id) {
        await deleteBudgetPolicy(id);
        this.verifyId = id;
        await this.invalidate();
        await this.verify(id, signal);
        return;
      }
      if (this.dialog === 'test' && id) {
        await request(
          'policies/' +
            id +
            '/delivery' +
            (this.testId ? '?test_id=' + this.testId : ''),
          signal,
          {}
        );
      } else {
        const result = await request<Review>('review', signal, {
          ...this.draft(),
          token: this.review?.token,
        });
        if (signal.aborted) return;
        if (!this.review) {
          this.review = result;
          this.typed.stepped();
          void focusTitle(this);
          return;
        }
        if (!result.saved) throw Error('Could not verify yet. Check again.');
        this.typed.finish();
        id = result.saved.id;
      }
      this.verifyId = id;
      await this.invalidate();
      await this.verify(id, signal);
    } catch (e) {
      if (signal.aborted) return;
      const { status } = e as { status: number };
      if (status === 403 && !this.verifyId) {
        // The account may refuse the change and still allow reading. The
        // entries stay; the list asks again whether it may be shown.
        this.review = undefined;
        this.error =
          'Your access does not allow this change. Nothing was saved. Your entries stay here until you close this. An account admin can change your access.';
        void this.pager?.refresh();
        return;
      }
      if ([401, 403].includes(status)) {
        this.revoke();
        return;
      }
      this.error = failureText(
        e,
        !!this.review && !this.verifyId,
        'Could not verify yet. Check again.'
      );
      // A saved budget is only read again here, so nothing can be lost.
      if (this.verifyId && gotNoAnswer(e))
        this.error = 'Could not reach Preloop to verify it. Check again.';
      // Without an answer the review still holds. A refusal needs a new one.
      if (!this.verifyId && !gotNoAnswer(e)) this.review = undefined;
      if (this.dialog === 'edit' && (e as { status: number }).status === 409)
        await this.takeCurrent(signal);
    } finally {
      this.busy = false;
    }
  }

  /**
   * Somebody saved or removed this budget while it was open here. Base the
   * change on what is stored now, keep what the person typed, and say so.
   */
  private async takeCurrent(signal: AbortSignal): Promise<void> {
    const opened = this.selected;
    if (!opened) return;
    let latest: Row | undefined;
    try {
      const page = await request<CursorPage<Row>>(
        'page?policy=' + encodeURIComponent(opened.id),
        signal
      );
      latest = page.items.find((row) => row.id === opened.id);
    } catch {
      return;
    }
    if (signal.aborted || (latest && latest.version === opened.version)) return;
    this.selected = latest;
    if (latest) {
      this.outdated = true;
      this.version = latest.version;
      this.error = this.theirs(latest);
    } else {
      this.dialog = 'create';
      this.error =
        'Somebody else removed this budget. Your values are still here. Review them to add it again.';
    }
    void this.invalidate();
  }

  private theirs(latest: Row): string {
    const limit =
      latest.hard_limit_usd == null
        ? 'no limit, only a warning'
        : `a limit of ${usd(latest.hard_limit_usd)}`;
    return `Somebody else changed this budget. It now has ${limit}${
      latest.soft_limit_usd != null
        ? ` and warns at ${usd(latest.soft_limit_usd)}`
        : ''
    }. Your values are still here. Review them to replace theirs.`;
  }

  /** Retry a readback without repeating any already acknowledged write. */
  private async verify(id: string, signal: AbortSignal): Promise<void> {
    if (this.dialog === 'remove') {
      const count = await request<ConsoleCount>('count?policy=' + id, signal);
      if (count.matched !== 0)
        throw Error('Could not verify yet. Check again.');
      this.notice = 'Budget removed.';
      this.dialog = '';
      this.selected = undefined;
    } else {
      const page = await request<CursorPage<Row>>('page?policy=' + id, signal);
      if (page.items[0]?.id !== id)
        throw Error('Could not verify yet. Check again.');
      this.notice =
        this.dialog === 'test'
          ? 'Check the delivery receipts below.'
          : 'Budget saved and verified.';
      this.showDetails(page.items[0]);
    }
    this.verifyId = undefined;
  }

  private readonly present = (row: Row): ConsoleRow => {
    const state = row.state;
    const label = row.scope === 'account' ? 'Account' : row.name;
    return {
      id: row.id,
      name: label,
      href: '/console/spend/budgets?policy=' + encodeURIComponent(row.id),
      activate: () => void this.inspect(row),
      facts: [
        statusBadge(
          state,
          state === 'Active'
            ? 'success'
            : ['At limit', 'Refused'].includes(state)
              ? 'danger'
              : state === 'Inactive'
                ? 'neutral'
                : 'warning'
        ),
        spent(budgetAmount(row)),
        usd(row.soft_limit_usd),
        usd(row.hard_limit_usd),
        row.period_end
          ? new Date(row.period_end).toLocaleDateString('en-GB', {
              month: 'short',
              day: 'numeric',
              timeZone: 'UTC',
            })
          : 'None',
      ],
      annotation: html`<small
        style="color:var(--console-meta-color);font-size:var(--console-text-meta)"
        >${periods[row.period]}
        ${row.model_alias && row.scope !== 'ai_model' ? ' · ' + row.model_alias : ''}${isEstimate(row) ? ' · ' + ESTIMATE_LABEL : ''}</small
      >`,
      actions: html`<sl-button
          size="small"
          @click=${() => void this.inspect(row)}
          >Details</sl-button
        >
        ${this.rowActions(row)}`,
    };
  };

  private rowActions(row: Row, detail = false): unknown {
    if (this.readOnly) return nothing;
    const supported =
      [
        'account',
        'global',
        'api_key',
        'managed_agent',
        'user',
        'ai_model',
      ].includes(row.subject_type) || isEstimate(row);
    // Without advanced administration these stay as they are. Say why.
    const locked =
      !supported || this.advanced
        ? ''
        : row.subject_type === 'user'
          ? 'Budgets for one person need advanced administration to edit.'
          : row.notify_on_soft || row.notify_on_hard
            ? 'This budget sends notifications. Editing it needs advanced administration.'
            : '';
    const editable = supported && !locked;
    return html`${editable ? html`<sl-button size="small" @click=${() => (detail ? this.openEditor(row) : void this.inspect(row, true))}>Edit budget</sl-button>` : nothing}
    ${locked && this.capabilitiesReady ? html`<span class="meta" data-locked>${locked}</span>` : nothing}
    ${this.advanced && (row.notify_on_soft || row.notify_on_hard) ? html`<sl-button size="small" @click=${() => this.test(row)}>Send test warning</sl-button>` : nothing}
    ${this.advanced && row.receipts.some((r) => r.email === 'failed' || r.mobile === 'failed') ? html`<sl-button size="small" @click=${() => this.test(row, true)}>Retry delivery</sl-button>` : nothing}
    ${
      supported || row.subject_type === 'flow'
        ? html`<sl-button
            variant="danger"
            outline
            size="small"
            @click=${() => {
              this.selected = row;
              this.error = '';
              this.dialog = 'remove';
            }}
            >Remove budget</sl-button
          >`
        : nothing
    }`;
  }

  private test(row: Row, retry = false): void {
    this.selected = row;
    this.testId = retry ? '' : crypto.randomUUID();
    this.error = '';
    this.dialog = 'test';
  }

  private summary(row: Row): TemplateResult {
    return html`<div class="summary">
      <div>
        ${periods[row.period]} · ${row.name}<b
          >${spent(budgetAmount(row))} est.</b
        >
      </div>
      ${isEstimate(row) ? html`<div>Counts<b>${BASIS_CHOICES[ESTIMATE_BASIS]}</b></div>` : nothing}
      <div>Warn at<b>${usd(row.soft_limit_usd)}</b></div>
      ${isEstimate(row) ? nothing : html`<div>Limit<b>${usd(row.hard_limit_usd)}</b></div>`}
    </div>`;
  }

  /** Where the spend is, and the agent or model itself. */
  private targetLinks(row: Row): TemplateResult {
    return html`<a
        href=${isEstimate(row) && row.scope === 'team' ? '/console/spend?group=person' : '/console/spend?group=' + ({ user: 'person', managed_agent: 'agent', ai_model: 'model' }[row.scope] ?? 'model') + (row.scope !== 'account' ? '&q=' + encodeURIComponent(row.name) : '')}
        >Open Spend</a
      >
      ${row.subject_id && ['managed_agent', 'ai_model'].includes(row.subject_type) ? html`<a href=${'/console/' + (row.subject_type === 'ai_model' ? 'models/' : 'agents/') + encodeURIComponent(row.subject_id)}>Open ${scopes[row.subject_type]}</a>` : nothing}`;
  }

  /** The target is gone or closed to this person. The budget is still theirs. */
  private lostTarget(row: Row): TemplateResult {
    const what = (scopes[row.scope] ?? 'target').toLowerCase();
    return html`<p>
      This ${what} was removed, or you do not have access to it. The budget is
      still in place.
      ${this.readOnly ? nothing : 'You can change its limits or remove it.'}
    </p>`;
  }

  private detail(row: Row): TemplateResult {
    const forecast = budgetForecast({
      period: row.period,
      spend: budgetAmount(row) ?? 0,
      periodStart: row.period_start,
      periodEnd: row.period_end,
      hardLimit: row.hard_limit_usd,
      softLimit: row.soft_limit_usd,
    });
    return html`${this.notice ? html`<p role="status">${this.notice}</p>` : nothing}
      ${this.summary(row)}
      <p>
        ${scopes[row.scope] ?? row.scope} · ${row.model_alias ?? 'All models'} ·
        ${row.state}
      </p>
      <p class="meta">
        ${row.period_start ? 'From ' + date(row.period_start) + ' · Resets ' : ''}${date(row.period_end)}
      </p>
      ${
        forecast
          ? html`<details>
              <summary>
                Forecast ·
                <span title=${formatUsdExact(forecast.amount)}
                  >${formatUsd(forecast.amount)}</span
                >
                est. by
                ${forecastEndLabel(row.period, forecast.end, forecast.endBasis)}
              </summary>
              ${spent(budgetAmount(row))} divided by
              ${(forecast.elapsedFraction * 100).toFixed(1)}% of the period
              elapsed.
              ${forecast.tone === 'danger' ? 'At this pace, spend could exceed the limit.' : ''}
            </details>`
          : nothing
      }
      ${row.gaps.map(
        // The server resolves the exact record this person may price, or why
        // there is none: never a model search by alias.
        (alias) =>
          html`<p>
            Limit could not be checked for ${alias}.
            <price-gap-fix
              explain
              .alias=${alias}
              .back=${location.pathname + location.search}
            ></price-gap-fix>
          </p>`
      )}
      <p>
        ${isEstimate(row) ? ESTIMATE_HELP : row.hard_limit_usd === null ? 'This budget only warns.' : 'Only new priced calls projected above the limit are refused.'}
        Other limits still apply.
      </p>
      ${row.target_available === false ? this.lostTarget(row) : this.targetLinks(row)}
      ${row.crossing ? html`<a href="/console/inbox?kind=limits">Check Inbox</a>` : html`<p>No confirmed crossing.</p>`}
      <h3>Delivery</h3>
      ${
        this.readingDetail
          ? this.error
            ? html`<sl-button @click=${() => void this.inspect(row)}
                >Retry</sl-button
              >`
            : html`<p role="status">Loading delivery receipts…</p>`
          : html` ${!row.notify_on_soft && !row.notify_on_hard ? html`<p class="meta">Routed alerts are off.</p>` : html`<p>${row.notify_on_soft ? 'Warning on. ' : ''}${row.notify_on_hard ? 'Refusal alerts on.' : ''}</p>`}
              ${
                row.receipts.length === 0
                  ? html`<p class="meta">No delivery receipts this period.</p>`
                  : row.receipts.map(
                      (r) =>
                        html`<div class="line">
                          <strong
                            >${r.kind === 'test' ? 'Test warning' : r.kind === 'warning' ? 'Warning' : 'Refusal'}
                            · ${r.recipient}</strong
                          >
                          <div>
                            ${r.inbox ? 'Inbox delivered · ' : ''}Email
                            ${r.email} · Mobile ${r.mobile}
                          </div>
                          <small
                            >${date(r.created_at + 'Z')} · ${spent(r.spent)}
                            est. at the time
                            ${r.projected != null ? ' · ' + usd(r.projected) + ' projected' : ''}
                            ${r.refused ? ' · Call refused.' : ''}
                            ${r.advance_impossible ? 'Both thresholds crossed at once. Advance warning was impossible.' : ''}</small
                          >
                        </div>`
                    )
              }
              <div class="actions">${this.rowActions(row, true)}</div>`
      }`;
  }

  private pick(
    label: string,
    value: string,
    values: Record<string, string>,
    change: (value: string) => void,
    disabled = false,
    field?: string
  ): TemplateResult {
    return html`<label
      >${label}<select
        aria-label=${label}
        data-agent-field=${field ?? nothing}
        ?disabled=${disabled}
        @change=${(e: Event) => change((e.target as HTMLSelectElement).value)}
      >
        ${Object.entries(values).map(([v, name]) => html`<option value=${v} ?selected=${value === v}>${name}</option>`)}
      </select></label
    >`;
  }

  private check(
    label: string,
    checked: boolean,
    change: (checked: boolean) => void
  ): TemplateResult {
    return html`<label class="check"
      ><input
        type="checkbox"
        .checked=${checked}
        @change=${(e: Event) => change((e.target as HTMLInputElement).checked)}
      />${label}</label
    >`;
  }

  private amount(
    label: string,
    value: string,
    change: (v: string) => void,
    field?: string,
    /** The form's own value, not one the person entered: it may be replaced. */
    own = false
  ): TemplateResult {
    return html`<label
      >${label}<input
        data-agent-field=${field ?? nothing}
        ?data-agent-default=${own}
        type="number"
        step="any"
        min="0"
        inputmode="decimal"
        .value=${value}
        @input=${(e: Event) => change((e.target as HTMLInputElement).value)}
    /></label>`;
  }

  private targetLabel(): string {
    return (
      this.selected?.name ??
      this.choices.find((c) => c.id === this.target)?.name ??
      this.pager?.rows.find((r) => r.subject_id === this.target)?.name ??
      this.models.find((c) => c.id === this.target)?.name ??
      this.target
    );
  }

  private form(): TemplateResult {
    const locked = !!this.selected || !!this.subjectType;
    const scopeChoices = Object.fromEntries(
      Object.entries(scopes).filter(
        ([v]) => !allowsEstimate(v) || this.advanced
      )
    );
    const estimate = this.basis === ESTIMATE_BASIS;
    // Only a person's budget has both; this form never sets metered team ones.
    const counts =
      this.scope === 'team'
        ? { [ESTIMATE_BASIS]: BASIS_CHOICES[ESTIMATE_BASIS] }
        : BASIS_CHOICES;
    const aliases = Object.fromEntries(
      this.models.filter((m) => m.alias).map((m) => [m.alias!, m.name])
    );
    return html`<p>
        Choose what counts and when to warn. Existing work may finish.
      </p>
      <fieldset
        ?disabled=${this.busy}
        data-agent-form=${this.typed.restored ? nothing : this.selected ? 'budget.edit' : 'budget.set'}
        data-agent-restored=${this.typed.restored ? (this.selected ? 'budget.edit' : 'budget.set') : nothing}
        data-agent-object=${this.selected?.id ?? nothing}
      >
        <div class="grid">
          ${this.pick(
            'Scope',
            this.scope,
            scopeChoices,
            (scope) => {
              this.scope = scope;
              this.target = '';
              this.alias = '';
              this.subjectQuery = '';
              if (scope === 'team') this.count(ESTIMATE_BASIS);
              else if (!allowsEstimate(scope)) this.count('metered');
              void this.subjects();
            },
            locked,
            'applies_to'
          )}
          ${allowsEstimate(this.scope) && this.advanced ? this.pick('Counts', this.basis, counts, (v) => this.count(v as BudgetBasis), !!this.selected) : nothing}
          ${this.pick('Period', this.period, periods, (v) => (this.period = v), !!this.selected)}
          ${
            this.scope === 'account'
              ? nothing
              : locked
                ? html`<p>${this.targetLabel()}</p>`
                : html` <label
                      >Search ${scopes[this.scope]?.toLowerCase()}s<input
                        type="search"
                        .value=${this.subjectQuery}
                        @input=${(e: Event) => {
                          this.subjectQuery = (
                            e.target as HTMLInputElement
                          ).value;
                          this.target = '';
                          void this.subjects();
                        }}
                    /></label>
                    ${this.pick(scopes[this.scope], this.target, { '': 'Choose…', ...Object.fromEntries(this.choices.map((c) => [c.id, c.name])) }, (v) => (this.target = v))}
                    ${this.loadingModels && this.scope === 'ai_model' ? html`<span role="status">Loading models…</span>` : nothing}
                    ${this.moreChoices ? html`<sl-button @click=${() => void this.subjects(true)}>Load more</sl-button>` : nothing}
                    ${this.optionError ? html`<p role="alert">${this.optionError} <button @click=${() => void this.subjects()}>Retry</button></p>` : nothing}`
          }
          ${this.pick(
            'Effect',
            this.warnOnly ? 'warn' : 'stop',
            {
              ...(estimate
                ? {}
                : { stop: this.advance ? 'Warn and stop' : 'Stop only' }),
              warn: 'Warn only',
            },
            (v) => {
              if (this.percentage && v === 'warn') {
                this.warn = String(this.warningAmount() ?? '');
                this.percentage = false;
              }
              this.warnOnly = v === 'warn';
              if (this.warnOnly) this.advance = true;
            }
          )}
          ${
            this.warnOnly
              ? nothing
              : this.amount(
                  'Limit · USD',
                  this.limit,
                  (v) => {
                    this.limit = v;
                    if (!this.manualWarning) this.warn = warningSuggestion(v);
                    this.confirmed = false;
                  },
                  'limit_usd',
                  !!this.selected &&
                    this.limit === String(this.selected.hard_limit_usd ?? '')
                )
          }
          ${
            this.advance
              ? this.amount(
                  this.percentage ? 'Warn at · %' : 'Warn at · USD',
                  this.warn,
                  (v) => {
                    this.warn = v;
                    this.manualWarning = true;
                  },
                  this.percentage ? undefined : 'warn_usd',
                  this.selected
                    ? this.warn === String(this.selected.soft_limit_usd ?? '')
                    : !this.manualWarning
                )
              : nothing
          }
          ${
            !this.warnOnly && this.advance
              ? this.pick(
                  'Warning unit',
                  this.percentage ? 'percent' : 'usd',
                  { usd: 'USD', percent: 'Percentage of limit' },
                  (v) => {
                    this.percentage = v === 'percent';
                    this.manualWarning = this.percentage;
                    this.warn = this.percentage
                      ? '80'
                      : warningSuggestion(this.limit);
                  }
                )
              : nothing
          }
        </div>
        ${estimate ? html`<small>${ESTIMATE_HELP}</small>` : nothing}
        ${this.percentage && !this.warnOnly ? html`<small>Warn at ${usd(this.warningAmount())}</small>` : nothing}
        ${
          !this.warnOnly
            ? this.check('Warn before the limit', this.advance, (v) => {
                this.advance = v;
                this.confirmed = false;
              })
            : nothing
        }
        ${!this.advance && Number(this.limit) > 0 ? this.check('You will get no advance warning.', this.confirmed, (v) => (this.confirmed = v)) : nothing}
        ${
          this.advanced
            ? html`<div class="actions">
                ${this.advance ? this.check('Notify at warning', this.notifySoft, (v) => (this.notifySoft = v)) : nothing}
                ${!this.warnOnly ? this.check('Notify on refusal', this.notifyHard, (v) => (this.notifyHard = v)) : nothing}
              </div>`
            : html`<p class="meta">
                Warnings appear in Inbox for people who can see spend. Routed
                delivery needs advanced administration.
              </p>`
        }
        <details>
          <summary>More options</summary>
          ${this.scope !== 'ai_model' ? this.pick('Model alias', this.alias, { '': 'Any model', ...(this.alias ? { [this.alias]: this.alias } : {}), ...aliases }, (v) => (this.alias = v), !!this.selected) : nothing}
          ${
            this.advanced
              ? html`<notify-recipients-field
                  .users=${this.people}
                  .teams=${this.teams}
                  .userIds=${this.recipients.userIds}
                  .teamIds=${this.recipients.teamIds}
                  .customEmails=${this.recipients.customEmails}
                  help-text="Teams expand to active members. Additional addresses receive spending details by email."
                  @notify-recipients-change=${(e: CustomEvent<NotifyRecipientsValue>) => (this.recipients = e.detail)}
                ></notify-recipients-field>`
              : nothing
          }
          ${this.advanced && this.moreUsers ? html`<sl-button size="small" @click=${() => void this.loadRecipients('user', true)}>Load more people</sl-button>` : nothing}
          ${this.advanced && this.moreTeams ? html`<sl-button size="small" @click=${() => void this.loadRecipients('team', true)}>Load more teams</sl-button>` : nothing}
          ${this.aliasCursor && !this.selected && this.scope !== 'ai_model' ? html`<sl-button ?disabled=${this.loadingAliases} @click=${() => void this.loadModels()}>More models</sl-button>` : nothing}
          ${this.optionsFailure ? html`<p role="alert">Some choices are unavailable. <sl-button size="small" @click=${() => void this.loadOptions()}>Retry</sl-button></p>` : nothing}
          ${estimate ? nothing : this.amount('Try another call · USD', this.sample, (v) => (this.sample = v))}
        </details>
        <small
          >${
            estimate
              ? 'Usage without a known price is not counted.'
              : 'Unpriced calls can pass. The Preloop agent requires a bounded price.'
          }</small
        >
      </fieldset>`;
  }

  @state() private percentage = false;
  private warningAmount(): number | null {
    if (!this.advance || !this.warn) return null;
    return this.percentage && !this.warnOnly
      ? Number(((Number(this.limit) * Number(this.warn)) / 100).toPrecision(12))
      : Number(this.warn);
  }

  private renderReview(r: Review): TemplateResult {
    const hard = this.warnOnly ? null : Number(this.limit);
    const soft = this.warningAmount();
    const estimate = this.basis === ESTIMATE_BASIS;
    const names = [
      ...this.recipients.userIds.map(
        (id) => memberName(this.people.find((u) => u.id === id)) || id
      ),
      ...this.recipients.teamIds.map(
        (id) => this.teams.find((t) => t.id === id)?.name ?? id
      ),
      ...this.recipients.customEmails,
    ];
    return html`<p>
        ${scopes[this.scope]}${this.scope === 'account' ? '' : ' · ' + this.targetLabel()}
        ${this.alias} ·
        ${periods[this.period]}${estimate ? ' · ' + ESTIMATE_LABEL : ''}
      </p>
      ${r.conflict ? html`<p role="alert">This scope and period already have a budget. <a href=${'/console/spend/budgets?policy=' + r.conflict}>Edit budget</a></p>` : nothing}
      <p>
        ${soft != null ? 'Warn at ' + usd(soft) + '.' : 'No advance warning.'}
        ${hard != null ? 'Refuse new priced calls projected above ' + usd(hard) + '.' : 'This budget will not stop calls.'}
      </p>
      <p>
        ${usd(r.current)} est. so far ·
        ${r.reset ? 'Resets ' + date(r.reset) : 'No reset'}. ${r.other_limits}
        ${r.other_limits === 1 ? 'other budget' : 'other budgets'} on this
        scope.
      </p>
      ${
        r.limits?.length
          ? html`<details>
              <summary>Other limits</summary>
              ${r.limits.map((l) => html`<div class="line">${periods[l.period]} · ${l.alias ?? 'All models'}<small>Warn at ${usd(l.soft)} · Limit ${usd(l.hard)}</small></div>`)}
              ${r.other_limits > r.limits.length ? html`<small>Showing the first five. See Budgets for the full list.</small>` : nothing}
            </details>`
          : nothing
      }
      ${soft != null && r.current >= soft ? html`<p>Already at the warning. It applies immediately.</p>` : nothing}
      ${r.recipients ? html`<p>Notify ${names.join(', ')} · ${r.recipients} ${r.recipients === 1 ? 'recipient' : 'recipients'}. ${r.email_enabled ? 'Email follows preferences.' : 'Email delivery is disabled.'}</p>` : nothing}
      ${estimate ? html`<p>${ESTIMATE_HELP}</p>` : this.renderAllowed(r, hard)}`;
  }

  /** What a metered budget lets through. An estimate stops nothing. */
  private renderAllowed(r: Review, hard: number | null): TemplateResult {
    return html`<h3>What this allows</h3>
      <div class="line">
        ${usd(Number(this.sample))} priced call ·
        ${r.sample_refused ? 'Refused' : 'Within this budget'}<small
          >Other matching limits can stop it. A projection equal to the limit
          fits.</small
        >
      </div>
      ${hard != null ? html`<div class="line">Projected above ${usd(hard)} · Refused<small>Existing work may finish. Concurrent calls may exceed the limit.</small></div>` : nothing}
      <div class="line">
        Unpriced request · Cannot tell yet<small
          >Ordinary dollar limits cannot check it. Sign-in, rules and upstream
          access are unchanged.</small
        >
      </div>
      ${
        r.samples?.length
          ? html`<details>
              <summary>Recent calls · Last 30 days</summary>
              <small
                >Each amount is checked against this budget at current spend. No
                calls are sent.</small
              >
              ${r.samples.map((s) => html`<div class="line">${s.cost === null ? 'Unpriced' : usd(s.cost)} · ${s.refused === null ? 'Cannot tell yet' : s.refused ? 'Refused' : 'Within this budget'}</div>`)}
            </details>`
          : nothing
      }`;
  }

  private modal(): TemplateResult {
    const actions = {
      create: 'Set a budget',
      edit: 'Edit budget',
      remove: 'Remove budget',
      test: this.testId ? 'Send test warning' : 'Retry delivery',
      detail: 'Budget details',
    };
    const label = this.dialog ? actions[this.dialog] : '';
    const row = this.selected;
    const form = this.dialog === 'create' || this.dialog === 'edit';
    return html`<sl-dialog
      label=${label}
      ?open=${!!this.dialog}
      @sl-request-close=${(e: CustomEvent) => {
        if (this.busy || e.detail.source === 'overlay') e.preventDefault();
      }}
      @sl-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.close();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget && !this.dialog) this.returnFocus();
      }}
    >
      ${form ? this.typed.notice(() => this.startOver()) : nothing}
      ${
        form
          ? this.review
            ? this.renderReview(this.review)
            : this.form()
          : this.dialog === 'detail' && row
            ? this.detail(row)
            : this.dialog === 'remove'
              ? html`<p>
                  Remove the ${row?.name} budget?
                  ${row && isEstimate(row) ? 'Its alerts on estimated usage stop. Limits are not affected.' : 'Removing this limit leaves other matching limits in force.'}
                </p>`
              : this.dialog === 'test'
                ? html`<p>
                    ${row?.name} ·
                    ${this.testId ? 'Notify the chosen recipients once without changing spend.' : 'Retry failed channels only. Inbox items stay in place.'}
                  </p>`
                : nothing
      }
      ${this.error ? html`<p class="failure" role="alert">${this.error}</p>` : nothing}
      ${form && this.outdated && this.selected ? html`<sl-button size="small" data-use-saved ?disabled=${this.busy} @click=${() => this.startOver()}>Use the saved version</sl-button>` : nothing}
      ${
        form && this.review && !this.verifyId
          ? html`<sl-button
              slot="footer"
              ?disabled=${this.busy}
              @click=${() => {
                this.review = undefined;
                void focusTitle(this);
              }}
              >Back</sl-button
            >`
          : nothing
      }
      <sl-button
        slot="footer"
        ?disabled=${this.busy}
        @click=${() => this.cancel()}
        >${this.dialog === 'detail' ? 'Close' : 'Cancel'}</sl-button
      >
      ${this.dialog !== 'detail' && !this.review?.conflict ? html`<sl-button slot="footer" variant=${this.dialog === 'remove' ? 'danger' : 'primary'} ?loading=${this.busy} ?disabled=${this.readOnly || this.busy || !this.capabilitiesReady} @click=${() => void this.submit()}>${this.verifyId ? 'Check again' : form && !this.review ? 'Review' : label}</sl-button>` : nothing}
    </sl-dialog>`;
  }

  render(): unknown {
    if (this.denied)
      return html`<p role="alert">
        An admin can grant access to budgets. <a href="/console">Go back</a>
      </p>`;
    const pager = this.pager;
    if (!pager) return nothing;
    const failure = pager.pageFailed || pager.countFailed;
    const first = pager.rows[0];
    const account = first?.scope === 'account' ? first : null;
    const empty = pager.ready && !first;
    // A page fixed to one subject (a key, an agent) is not a filter.
    const fixed = this.subjectType ? ['subject_type', 'subject_id'] : [];
    const filtered = !!Object.keys(this.filters).filter(
      (k) => k !== 'sort' && !fixed.includes(k)
    ).length;
    return html` ${this.readOnly ? html`<p>You cannot save budgets here. An account admin can review your access.</p>` : nothing}
    ${this.filters.policy ? html`<a href="/console/spend/budgets">All budgets</a>` : nothing}
    ${this.embedded && !this.readOnly ? html`<sl-button size="small" variant="primary" @click=${() => this.openEditor()}>Set a budget</sl-button>` : nothing}
    ${this.notice && !this.dialog ? html`<p role="status">${this.notice}</p>` : nothing}
    ${!pager.ready && !failure ? html`<div class="summary" aria-hidden="true"><i></i><i></i><i></i></div>` : account ? this.summary(account) : nothing}
    ${
      !empty || filtered
        ? html`<div class="tools page-bar">
            <input
              type="search"
              placeholder="Search budgets"
              aria-label="Search budgets"
              maxlength="160"
              .value=${this.filters.q ?? ''}
              @input=${(e: Event) => this.filter({ q: (e.target as HTMLInputElement).value }, true)}
            />
            <page-filters
              .active=${Object.keys(this.filters).filter((k) => ['state', 'period', ...(this.subjectType ? [] : ['subject_type'])].includes(k)).length}
              .sorts=${sortChoices(columns)}
              .sort=${this.filters.sort ?? 'scope'}
              @sort-change=${(e: CustomEvent<string>) => this.filter({ sort: e.detail })}
            >
              ${this.pick('State', this.filters.state ?? '', { '': 'Any state', Active: 'Active', Warning: 'Warning', Refused: 'Refused', Unchecked: 'Unchecked', 'At limit': 'At limit', Inactive: 'Inactive' }, (v) => this.filter({ state: v }))}
              ${this.subjectType ? nothing : this.pick('Scope', this.filters.subject_type ?? '', { '': 'Any scope', ...scopes }, (v) => this.filter({ subject_type: v, subject_id: '' }))}
              ${this.pick('Period', this.filters.period ?? '', { '': 'Any period', ...periods }, (v) => this.filter({ period: v }))}
              ${pinControl('budgets', { ...this.filters, q: undefined, state: this.filters.state?.replace(' ', '_'), sort: this.filters.sort || 'scope' })}
            </page-filters>
            <small
              role="status"
              class="count"
              ?data-skeleton-count=${!pager.count}
              >${pager.count && first ? `${pager.rows.length} of ${pager.count.matched.toLocaleString()} budgets` + (pager.count.total !== pager.count.matched ? ' · ' + pager.count.total.toLocaleString() + ' total' : '') : ''}</small
            >
          </div>`
        : nothing
    }
    ${
      failure
        ? html`<p role="alert">
            ${pager.pageFailed ? 'Could not load budgets.' : 'Could not load the count.'}
            ${pager.staleSince ? 'Showing results from ' + new Date(pager.staleSince).toLocaleTimeString() + '.' : ''}
            <sl-button size="small" @click=${() => void pager.retry()}
              >Retry</sl-button
            >
          </p>`
        : nothing
    }
    ${
      empty
        ? html`<p>
            ${filtered ? 'No budgets match these filters.' : this.subjectType ? 'No budget is set here. Budgets warn people and can stop new priced calls.' : 'Budgets warn people and can stop new priced calls.'}
            ${filtered ? html`<sl-button size="small" @click=${() => this.filter({ q: '', state: '', period: '', policy: '', ...(!this.subjectType ? { subject_type: '', subject_id: '' } : {}) })}>Clear filters</sl-button>` : nothing}
          </p>`
        : pager.pageFailed && !first
          ? nothing
          : html`<console-windowed-list
              label="Budgets"
              .columns=${columns}
              .present=${this.present}
              .rows=${pager.rows}
              .count=${pager.count}
              .loading=${!pager.ready}
              .more=${pager.hasMore}
              .fetching=${pager.loading}
              .sort=${this.filters.sort ?? 'scope'}
              @load-more=${() => void pager.loadMore()}
              @sort-change=${(e: CustomEvent<string>) => this.filter({ sort: e.detail })}
            ></console-windowed-list>`
    }
    ${
      !this.embedded
        ? html`<div class="links">
            <span>All matching limits apply. Unpriced calls can pass.</span>
            <a href="/console/settings/personal/notifications">Notifications</a>
            ${this.builtin ? html`<a href="/console/agents/preloop_agent">Preloop agent cap</a>` : nothing}
            ${this.filters.policy || this.subjectType ? html`<a href="/console/spend/budgets">All budgets</a>` : nothing}
          </div>`
        : nothing
    }
    ${this.dialogMounted ? this.modal() : nothing}`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    css`
      :host {
        display: block;
        min-width: 0;
        font: inherit;
        font-size: var(--console-text-body);
        font-variant-numeric: tabular-nums;
        overflow-wrap: anywhere;
        --hit: 32px;
      }
      .summary,
      .tools,
      .links,
      .actions {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
      }
      .summary {
        border-top: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-medium);
        gap: var(--sl-spacing-large);
      }
      .summary div {
        min-width: 0;
      }
      .summary div,
      .meta,
      small,
      .links {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .summary b {
        display: block;
        color: var(--sl-color-neutral-900);
        font-size: var(--console-text-card-title);
        margin-top: var(--sl-spacing-2x-small);
      }
      .summary i {
        display: block;
        width: 6rem;
        height: 2.5rem;
        background: var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
      }
      .tools {
        margin-bottom: var(--sl-spacing-small);
      }
      .tools label {
        font-size: 0;
        gap: 0;
      }
      .tools small {
        margin-left: auto;
        width: 10rem;
        min-height: 1.5em;
        text-align: start;
      }
      .tools [data-skeleton-count] {
        background: var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
      }
      .tools label {
        min-width: 0;
      }
      .links,
      .actions {
        margin-top: var(--sl-spacing-medium);
      }
      .links span {
        margin-right: auto;
      }
      a,
      summary,
      button {
        color: var(--console-link-color);
        cursor: pointer;
      }
      a,
      summary {
        display: inline-flex;
        align-items: center;
        min-height: var(--hit);
      }
      summary {
        display: list-item;
        line-height: var(--hit);
      }
      h3 {
        font-size: var(--console-text-card-title);
        margin-bottom: var(--sl-spacing-small);
      }
      p {
        margin: 0 0 var(--sl-spacing-medium);
        line-height: 1.55;
      }
      small {
        display: block;
        line-height: 1.5;
      }
      .grid {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-small);
      }
      fieldset {
        margin: 0;
        padding: 0;
        border: none;
        min-width: 0;
      }
      label {
        display: grid;
        gap: var(--sl-spacing-2x-small);
        font-size: var(--console-text-meta);
        min-width: 0;
      }
      input,
      select {
        min-width: 0;
        max-width: 100%;
        height: var(--hit);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-input-background-color);
        color: var(--sl-input-color);
        font: inherit;
        font-size: var(--console-text-body);
        padding: 0 var(--sl-spacing-small);
        box-sizing: border-box;
      }
      input:focus-visible,
      select:focus-visible {
        outline: var(--sl-focus-ring);
      }
      .check {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        min-height: var(--hit);
        font-size: var(--console-text-body);
        cursor: pointer;
      }
      input[type='checkbox'] {
        accent-color: var(--sl-color-primary-600);
        width: 1rem;
        height: 1rem;
      }
      .line,
      details {
        padding-block: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
        line-height: 1.5;
      }
      details {
        margin-top: var(--sl-spacing-small);
      }
      details label {
        margin-bottom: var(--sl-spacing-small);
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
        margin-top: var(--sl-spacing-small);
      }
      sl-dialog {
        --width: 37rem;
      }
      sl-dialog::part(title) {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      sl-dialog::part(header) {
        border-bottom: 1px solid var(--console-hairline);
      }
      sl-dialog::part(footer) {
        border-top: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-medium);
        display: flex;
        flex-wrap: wrap;
        justify-content: flex-end;
        gap: var(--sl-spacing-x-small);
      }
      sl-dialog::part(body) {
        overflow-wrap: anywhere;
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host {
          --hit: 44px;
        }
        sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
        .tools label {
          flex: 1;
        }
        .tools select {
          width: 100%;
        }
      }
      @media (max-width: 767px) {
        sl-dialog::part(panel) {
          width: 100%;
          height: 100dvh;
          max-height: 100dvh;
          max-width: 100%;
          border-radius: 0;
        }
        sl-dialog::part(body) {
          flex: 1;
        }
        sl-dialog::part(footer) {
          padding-bottom: calc(
            var(--sl-spacing-medium) + env(safe-area-inset-bottom)
          );
        }
        .grid {
          grid-template-columns: minmax(0, 1fr);
          gap: var(--sl-spacing-small);
        }
        .summary {
          gap: var(--sl-spacing-medium);
        }
        console-windowed-list {
          --console-narrow-sort: none;
        }
      }
    `,
    pageFrameStyles,
  ];
}
