import { disclose } from '../../console-motion';
import '../../components/policy-simulator';
import '../../components/policy-explorer';
import '../../components/sensitive-data-panel';
import '../../components/sensitive-scope';
import type { ScopeRoute } from '../../components/sensitive-scope';
import type { SensitiveDataPanel } from '../../components/sensitive-data-panel';
import { html, nothing } from 'lit';
import { isMap, parseDocument, stringify } from 'yaml';
import {
  fetchWithAuth,
  getAccountAgents,
  getMCPServers,
  getToolRules,
  getSensitiveDataTypes,
  type SensitiveDataTypeInfo,
} from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import {
  Directory,
  request,
  DirectoryError,
  focusTitle,
} from '../../components/tool-directory';
import { invalidateRules } from '../../components/rule-matches';
import type { ConsoleRow } from '../../components/console-windowed-list';
import { confirmDialog } from '../../components/confirm-dialog';
import { statusBadge } from '../../utils/status-badge';
import {
  blockYaml,
  readScope,
  scopeMode,
  scopeLabel,
  hasExceptions,
  type Scope,
  type ScopeMode,
  readSensitiveData,
  ALL_TARGETS,
  TARGET_LABELS,
  canRedactLive,
  receivers,
  type SensitiveTarget,
  type RestoreDestination,
} from '../../utils/sensitive-data-policy';
import { redactionReach } from '../../utils/redaction-reach';
import { type RulePanels, when } from './rule-panels';
import { drafts } from './rule-file-draft';

interface Version {
  id: string;
  version_number: number;
  tag?: string;
  description?: string;
  is_active: boolean;
  created_at: string;
  created_by_user_id?: string;
  mcp_servers_count: number;
  tools_count: number;
  policies_count: number;
}
interface Export {
  rule_ids?: string[][];
  text: string;
  baseline: string;
  can_view_workflows?: boolean;
  data_revisions?: Record<string, string>;
  version?: Version;
}
interface DataRow {
  id: string;
  name: string;
  revision: string;
  group: 'rules' | 'reference_only';
  state: string;
  enabled: boolean;
  types: string[];
  targets: SensitiveTarget[];
  classifiers: string[];
  source: string[];
  workflow?: string;
  upstream: boolean;
  restore_to?: RestoreDestination[];
  conditional?: boolean;
  scope: Partial<Scope>;
}
interface DraftRule {
  id: string;
  enabled?: boolean;
  on?: SensitiveTarget[];
  types?: string[];
  action?: string;
  scope?: Partial<Scope>;
  redact_upstream?: boolean;
  restore_to?: RestoreDestination[];
}
interface DataBlock extends Record<string, unknown> {
  rules?: DraftRule[];
  reference_only?: DraftRule[];
}
interface Review {
  warnings?: string[];
  baseline: string;
  revision: string;
  requires: string[];
  changes: {
    section: string;
    fields?: string[];
    name: string;
    operation: string;
    enabled?: boolean;
    types?: string[];
    upstream?: boolean;
    restore_to?: RestoreDestination[];
    conditional?: boolean;
    routes?: {
      matched: number;
      excluded: number;
      examples: string[];
      exceptions: string[];
    };
    source?: string;
    targets?: SensitiveTarget[];
    scope?: Partial<Scope>;
    effect?: string;
    workflow?: string;
    subjects?: unknown;
  }[];
  principals: Record<string, number>;
  bindings: Record<string, number>;
}
interface Redaction {
  complete: boolean;
  dry_run: boolean;
  error?: string;
  rule_ids: string[];
  stores: Record<
    string,
    {
      changed: number;
      done: boolean;
      cursor?: string[];
      skipped_pending: number;
      skipped_legal_hold: number;
    }
  >;
}
const current = '/policies/current',
  historyPath = '/policies/history',
  rules = '/policies/sensitive-data/directory';
const restoreSummary = (routes?: RestoreDestination[]) =>
  routes?.map(
    (route) =>
      html`<small
        >Restore before sending to ${route.server} / ${route.tool} in
        ${route.arguments.join(', ')}.</small
      >`
  ) ?? nothing;
const effects: Record<string, string> = {
  redact: 'Hide in records',
  deny: 'Refuse',
  notify: 'Detect only',
  require_approval: 'Hold',
  reference: 'Reference only',
};
const time = (value: string): unknown => when(value);
const targets = (items: SensitiveTarget[]): string =>
  items.map((t) => TARGET_LABELS[t]).join(', ');
const actions = (name: string, run: () => void, disabled = false) =>
  html`<sl-button size="small" ?disabled=${disabled} @click=${run}
    >${name}</sl-button
  >`;
const errorText = (error: unknown): string =>
  error instanceof DirectoryError && error.status === 409
    ? 'The current rules or scope changed. Refresh and compare again. Your draft is kept.'
    : error instanceof DirectoryError && error.status === 403
      ? 'You do not have permission for this change.'
      : 'Could not verify the change. Refresh this section before trying again.';
function download(text: string, name: string): void {
  const anchor = document.createElement('a');
  anchor.href = URL.createObjectURL(
    new Blob([text], { type: 'application/yaml' })
  );
  anchor.download = name;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(anchor.href), 1000);
}
function describe(scope?: Partial<Scope>): string {
  return scopeLabel(scope || {});
}

/** Ephemeral editor state. Only an unsaved file survives navigation inside this scope. */
export class PolicyFiles {
  private export?: Export;
  private versions?: Directory<Version>;
  private data?: Directory<DataRow>;
  private historyOpen = false;
  private failed = false;
  private reading = false;
  private received?: number;
  private read = 0;
  private dialog = '';
  private origin?: HTMLElement;
  private review?: Review;
  private source = '';
  private version?: Version;
  private tag = '';
  private description = '';
  private days = 90;
  private keep = 10;
  private tagged = true;
  private plan?: number[];
  private stored?: {
    count: number;
    skipped: number;
    until: string;
    rules: string[];
    store: string;
    baseline: string;
  };
  private store = 'audit_log';
  private error = '';
  private editing?: DataRow;
  /** What the open rule form has selected, for the choice that depends on it. */
  private restoreTo: RestoreDestination[] = [];
  private chosen: {
    types: string[];
    action: string;
    on: SensitiveTarget[];
    live: boolean;
  } = {
    action: 'redact',
    types: [],
    on: ['tool.args'],
    live: false,
  };
  private typeOptions: SensitiveDataTypeInfo[] = [];
  private agents: { id: string; name: string }[] = [];
  private tools: string[] = [];
  private routes: ScopeRoute[] = [];
  private dataScope = readScope({});
  private mode: ScopeMode = 'all';
  private servers: string[] = [];
  private optionsError = '';
  private openDraft = false;
  private showSimulator = false;
  /** Detector settings were opened to add a classifier. */
  private adding = false;
  private signal: AbortSignal;
  busy = false;
  constructor(private host: RulePanels) {
    this.signal = host.signal;
  }
  private get defaults(): boolean {
    return this.host.panel === 'defaults';
  }
  private get sensitive(): boolean {
    return this.host.panel === 'sensitive-data';
  }
  get dirty(): boolean {
    return !!this.host.session && drafts.has(this.host.session.cache);
  }
  private get draft(): string {
    return drafts.get(this.host.session.cache)?.text ?? this.export?.text ?? '';
  }
  private setDraft(text: string): void {
    const cache = this.host.session.cache;
    if (cache.disposed) return;
    if (!drafts.has(cache)) cache.onDispose(() => drafts.delete(cache));
    drafts.set(cache, {
      text,
      baseline: drafts.get(cache)?.baseline || this.export?.baseline || '',
    });
    this.review = undefined;
    this.error = '';
    this.host.requestUpdate();
  }
  start(): void {
    if (this.sensitive) this.loadList();
    else {
      this.openDraft = this.dirty;
      if (
        !this.defaults &&
        !this.host.fullFile &&
        Object.entries(this.host.filters).some(([k, v]) => k !== 'sort' && v)
      ) {
        this.historyOpen = true;
        this.loadList();
      }
      void this.load();
    }
  }
  disconnect(): void {
    this.versions?.pager.disconnect();
    this.data?.pager.disconnect();
    this.source = '';
    this.review = undefined;
    this.export = undefined;
    this.parsedDefaults = undefined;
  }
  loadList(): void {
    if (this.sensitive) {
      this.data?.pager.disconnect();
      this.data = new Directory<DataRow>(
        this.host,
        this.host.session,
        rules,
        this.host.filters
      );
    } else {
      this.versions?.pager.disconnect();
      this.versions = new Directory<Version>(
        this.host,
        this.host.session,
        historyPath,
        this.host.filters
      );
    }
  }
  private async load(dataOnly = false): Promise<boolean> {
    const generation = ++this.read;
    const saved = this.host.session.cache.read(
      {
        resource: current,
        filters: dataOnly
          ? { data_only: 'true' }
          : this.defaults
            ? { defaults_only: 'true' }
            : {},
      },
      (signal) =>
        request<Export>(
          dataOnly
            ? current + '?data_only=true'
            : this.defaults
              ? current + '?defaults_only=true'
              : current,
          { signal }
        ),
      this.signal
    );
    if (saved.hit) {
      this.export = saved.hit.value;
      this.received = saved.hit.savedAt;
    }
    this.reading = true;
    this.failed = false;
    this.host.requestUpdate();
    try {
      const value = await saved.refresh;
      if (this.signal.aborted || generation !== this.read) return false;
      this.export = value;
      this.received = Date.now();
      return true;
    } catch {
      if (generation === this.read && !this.signal.aborted) this.failed = true;
      return false;
    } finally {
      if (generation === this.read) this.reading = false;
      this.host.requestUpdate();
    }
  }
  private invalidate(): void {
    const { session } = this.host;
    session.cache.invalidate(
      current,
      rules,
      rules + '.count',
      historyPath,
      historyPath + '.count',
      '/policies/access-directory',
      '/policies/access-directory.count'
    );
    invalidateRules(session);
  }
  private async run(task: () => Promise<void>): Promise<void> {
    if (this.busy || this.signal.aborted) return;
    this.busy = true;
    this.error = this.host.message = '';
    this.host.requestUpdate();
    try {
      await task();
    } catch (error) {
      if (!this.signal.aborted) this.error = errorText(error);
    } finally {
      this.busy = false;
      this.host.requestUpdate();
    }
  }
  private open(dialog: string): void {
    this.origin = this.host.shadowRoot?.activeElement as HTMLElement;
    this.dialog = dialog;
    this.review = undefined;
    this.version = undefined;
    this.error = '';
    this.tag = this.description = '';
    this.plan = undefined;
    this.stored = undefined;
    this.host.requestUpdate();
    void focusTitle(this.host);
  }
  private close(): void {
    this.dialog = '';
    this.adding = false;
    this.review = undefined;
    this.error = '';
    this.source = '';
    this.host.requestUpdate();
    void this.host.updateComplete.then(() =>
      this.origin?.focus({ preventScroll: true })
    );
  }
  private get canCheckFile(): boolean {
    return (
      !this.signal.aborted &&
      !this.busy &&
      !this.reading &&
      !this.failed &&
      !!this.export?.baseline &&
      !!this.draft.trim()
    );
  }
  get canReviewFile(): boolean {
    return (
      this.host.manage &&
      this.canCheckFile &&
      this.dirty &&
      this.draft !== this.export?.text
    );
  }
  primary(): void {
    if (!this.host.manage || this.signal.aborted || this.busy) return;
    if (this.sensitive) void this.dataEditor('Add data rule');
    else if (this.defaults ? this.canReviewDefaults : this.canReviewFile)
      void this.compare();
  }
  private edit(): void {
    this.openDraft = true;
    this.host.requestUpdate();
    void this.host.updateComplete.then(() =>
      this.host.shadowRoot?.querySelector('textarea')?.focus()
    );
  }
  private async choose(event: Event): Promise<void> {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    input.value = '';
    if (
      this.dirty &&
      !(await confirmDialog({
        title: 'Replace draft?',
        message: 'Discard the current file draft and read this local file?',
        confirmLabel: 'Replace draft',
        variant: 'danger',
      }))
    )
      return;
    try {
      const text = await file.text();
      if (this.signal.aborted) return;
      this.setDraft(text);
      this.edit();
    } catch {
      this.error = 'Could not read the file. Choose readable YAML or JSON.';
      this.host.requestUpdate();
    }
  }
  private async post<T>(
    applying = false,
    baseline?: string
  ): Promise<T | undefined> {
    const body = new FormData();
    if (this.version) body.append('version_id', this.version.id);
    else body.append('file', new File([this.source], 'policy.yaml'));
    if (applying && this.review)
      body.append('expected_revision', this.review.revision);
    if (baseline) body.append('baseline', baseline);
    const response = await fetchWithAuth(
      REST_API_PREFIX + '/policies/' + (applying ? 'apply-reviewed' : 'review'),
      { method: 'POST', body, signal: this.signal }
    );
    if (!response.ok) {
      if (response.status === 422) {
        const { detail } = await response.json().catch(() => ({}));
        const line =
          typeof detail === 'string'
            ? detail.match(
                /^Check (line [0-9]+|sensitive_data|defaults|model_io|tools|tool_sets|approval_workflows|approval_routes|mcp_servers|access_rules)\./
              )?.[1]
            : null;
        this.error =
          typeof detail === 'string' && detail.includes('unsupported top-level')
            ? 'Remove unsupported sections' +
              (detail.match(/ on lines? [0-9, ]+/)?.[0] || '') +
              '. Extension overlays use another format.'
            : 'Check ' +
              (line || 'the file') +
              '. Correct the syntax, field types and references before comparing.';
        return;
      }
      throw new DirectoryError(
        'Could not complete the request.',
        response.status
      );
    }
    return response.json();
  }
  private async compare(
    version?: Version,
    source?: string,
    validate = false
  ): Promise<void> {
    if (!version && !this.sensitive && !this.defaults && !this.canCheckFile)
      return;
    await this.run(async () => {
      this.version = version;
      this.source = source ?? this.draft;
      this.review = undefined;
      const saved = drafts.get(this.host.session.cache);
      const baseline = version
        ? undefined
        : this.sensitive
          ? this.export?.baseline
          : saved?.baseline || this.export?.baseline;
      const preview = await this.post<Review>(false, baseline);
      if (!preview || this.signal.aborted) return;
      if (!preview.revision) {
        this.error = 'Could not verify the review. Retry and compare again.';
        return;
      }
      if (validate) {
        this.host.message = [
          'The file is valid. No changes were made.',
          ...(preview.warnings || []),
        ].join(' ');
        return;
      }
      if (!this.dialog) this.open('Review changes');
      this.version = version;
      this.review = preview;
      this.host.requestUpdate();
      void focusTitle(this.host);
    });
  }
  private get missing(): string[] {
    return this.review?.requires.filter((key) => !this.host.can(key)) || [];
  }
  private get canApply(): boolean {
    return (
      !!this.review &&
      this.host.manage &&
      !this.missing.length &&
      (!!this.version || this.review.changes.length > 0)
    );
  }
  private async apply(): Promise<void> {
    if (!this.canApply) return;
    await this.run(async () => {
      try {
        const result = await this.post<{
          version?: number;
          version_id?: string;
          warnings?: number;
          warning_messages?: string[];
        }>(true);
        if (!result || this.signal.aborted) return;
        if (!this.version && !this.sensitive) {
          drafts.delete(this.host.session.cache);
          this.openDraft = false;
        }
        this.invalidate();
        this.close();
        void this.data?.pager.refresh();
        void this.versions?.pager.refresh();
        const refreshed = await this.load();
        if (this.signal.aborted) return;
        const version = this.export?.version;
        this.host.message =
          refreshed &&
          version &&
          (result.version === version.version_number ||
            result.version_id === version.id)
            ? 'Version ' +
              version.version_number +
              ' is active. ' +
              (result.warning_messages?.length
                ? result.warning_messages.join(' ') + ' '
                : result.warnings
                  ? 'Check the applied settings for warnings. '
                  : '') +
              'Test a call to verify its outcome.'
            : 'The write returned. The active version still needs verification.';
      } catch (error) {
        this.review = undefined;
        if (this.dialog === 'Review changes') this.close();
        throw error;
      }
    });
  }
  private async reload(): Promise<void> {
    if (!(await this.load())) return;
    const draft = drafts.get(this.host.session.cache);
    if (draft && !this.sensitive && this.export)
      draft.baseline = this.export.baseline;
    this.review = undefined;
    this.error = '';
    this.host.requestUpdate();
  }
  private impact(): unknown {
    const review = this.review;
    if (!review)
      return html`<section class="surface">
        <h2>What this allows</h2>
        Check the changes before saving.<small>
          ${this.dirty ? 'Compare your draft with the active rules.' : 'Choose a file or edit a draft to review changes.'}</small
        >
      </section>`;
    return html`<h2>What this allows</h2>
      ${
        review.warnings?.length
          ? html`<sl-alert variant="warning" open>
              <strong>Policy warnings</strong>
              <ul>
                ${review.warnings.map((message) => html`<li>${message}</li>`)}
              </ul>
            </sl-alert>`
          : nothing
      }
      ${this.defaults ? this.defaultImpact() : nothing}
      <p>
        ${this.version ? 'Restoring version ' + this.version.version_number : this.sensitive ? 'Saving these data controls' : this.defaults ? 'Applying this draft' : 'Applying this file'}
        changes the listed settings for this account. Omitted sections stay in
        place.
      </p>
      ${
        review.changes.length
          ? review.changes.map(
              (c) =>
                html`<div class="line">
                  <div>
                    <strong>${c.name}</strong> · ${c.operation}
                    <small
                      >${c.section.replace(/_/g, ' ')} ${c.source || nothing}
                      ${c.effect ? effects[c.effect] || c.effect : nothing}
                      ${c.workflow || nothing}</small
                    >
                    ${c.targets ? html`<small>${targets(c.targets)} · ${describe(c.scope)}</small>` : nothing}
                    ${c.fields?.length ? html`<small>Changed · ${c.fields.map((k) => k.replace(/_/g, ' ')).join(', ')}</small>` : nothing}
                    ${c.enabled === false ? html`<small>Off · This rule will skip new calls.</small>` : nothing}
                    ${c.upstream ? html`<small>This also hides matching values in live calls.${c.targets?.includes('tool.args') && !c.restore_to?.length ? ' A tool that needs them will break.' : ''}</small>` : nothing}
                    ${restoreSummary(c.restore_to)}
                    ${c.conditional ? html`<small>Matching calls still depend on the rule condition.</small>` : nothing}
                    ${c.types?.length ? html`<small>Data types · ${c.types.join(', ')}</small>` : nothing}
                    ${
                      c.routes
                        ? html`<div>
                              ${c.routes.matched} visible tools matched ·
                              ${c.routes.excluded} excluded
                            </div>
                            ${c.routes.examples.length ? html`<small>Matched · ${c.routes.examples.join(', ')}</small>` : nothing}
                            ${c.routes.exceptions.length ? html`<small>Excluded · ${c.routes.exceptions.join(', ')}</small>` : nothing}`
                        : nothing
                    }
                    ${c.subjects ? html`<small>Subjects · ${JSON.stringify(c.subjects)}</small>` : nothing}
                  </div>
                </div>`
            )
          : html`<p>No rule changes found.</p>`
      }
      <h2>Who is in scope</h2>
      ${Object.entries(review.principals).map(([kind, n]) => html`<div class="line"><span>${kind === 'users' ? 'People' : kind}</span>${n} in account · ${review.bindings[kind] || 0} assigned to listed tool sets</div>`)}
      <p>
        ${statusBadge('Cannot tell yet')} Individual calls still depend on
        sign-in, inherited limits and other rules.
      </p>
      ${this.sensitive ? html`<p>Matching values can appear as [REDACTED] in new records. Stored records stay unchanged.</p>` : nothing}
      ${this.missing.length ? html`<p role="alert">Additional rights required · ${this.missing.map((k) => k.replace(/_/g, ' ')).join(', ')}</p>` : nothing}`;
  }
  private async changeVersion(
    path: string,
    method: string,
    body?: object
  ): Promise<void> {
    await this.run(async () => {
      await request('/policies/versions' + path, {
        method,
        body: body ? JSON.stringify(body) : undefined,
      });
      if (this.signal.aborted) return;
      this.close();
      this.invalidate();
      void this.load();
      void this.versions?.pager.refresh();
      this.host.message = 'Version history updated.';
    });
  }
  private async deleteVersion(v: Version): Promise<void> {
    if (!this.host.manage || v.is_active) return;
    if (
      await confirmDialog({
        title: 'Delete version ' + v.version_number + '?',
        message:
          'This permanently removes the saved file. The active rules stay in place.',
        variant: 'danger',
        confirmLabel: 'Delete version',
      })
    )
      await this.changeVersion('/' + v.id, 'DELETE');
  }
  private async prune(): Promise<void> {
    await this.run(async () => {
      const expected = this.plan;
      const versions = await request<number[]>('/policies/prune-plan', {
        method: 'POST',
        body: JSON.stringify({
          older_than_days: this.days,
          keep_count: this.keep,
          keep_tagged: this.tagged,
          expected,
        }),
      });
      if (this.signal.aborted) return;
      if (!expected) {
        this.plan = versions;
        return;
      }
      this.invalidate();
      this.close();
      void this.versions?.pager.refresh();
      this.host.message = versions.length + ' versions removed.';
    });
  }
  private author(v: Version): unknown {
    const id = v.created_by_user_id;
    if (!id) return 'System';
    return html`<span title=${id}
      >${id === this.host.session.cache.scope.effectivePerson ? 'You' : id}</span
    >`;
  }
  private versionRow(v: Version): ConsoleRow {
    const view = () => this.compare(v);
    return {
      id: v.id,
      name: 'Version ' + v.version_number,
      href: this.host.href(v.id),
      activate: view,
      facts: [
        v.is_active ? statusBadge('Active', 'success') : statusBadge('Saved'),
        this.author(v),
        time(v.created_at),
        v.tag || '—',
      ],
      actions: html`<section>
        <div class="full">
          ${v.description} · ${v.mcp_servers_count} servers ·
          ${v.policies_count} routes · ${v.tools_count} tools
        </div>
        ${actions('Compare', view)}
        ${actions('Download', () =>
          this.run(async () => {
            const data = await request<{ snapshot_data: unknown }>(
              '/policies/versions/' + v.id
            );
            if (!this.signal.aborted)
              download(
                stringify(data.snapshot_data, { version: '1.1' }),
                'policy-' + v.version_number + '.yaml'
              );
          })
        )}
        ${
          this.host.manage
            ? html`${actions('Tag version', () => {
                this.open('Tag version');
                this.version = v;
                this.tag = v.tag || '';
              })}
              ${!v.is_active ? html`${actions('Restore version', view)}<sl-button class="danger" size="small" variant="danger" outline @click=${() => this.deleteVersion(v)}>Delete</sl-button>` : nothing}`
            : nothing
        }
      </section>`,
    };
  }
  private parsedDefaults?: {
    text: string;
    document: ReturnType<typeof parseDocument>;
  };

  private get defaultsDocument(): ReturnType<typeof parseDocument> | undefined {
    if (!this.export) return;
    if (this.parsedDefaults?.text !== this.draft)
      this.parsedDefaults = {
        text: this.draft,
        document: parseDocument(this.draft),
      };
    const doc = this.parsedDefaults.document;
    const defaults = doc.get('defaults', true);
    if (
      doc.errors.length ||
      !isMap(doc.contents) ||
      (defaults !== undefined && !isMap(defaults))
    )
      return;
    // A partial draft leaves omitted sections in place. Start with the
    // current defaults when adding that section to an existing draft.
    if (!defaults && this.dirty) {
      const currentDefaults = parseDocument(this.export.text).get(
        'defaults',
        true
      );
      if (isMap(currentDefaults)) doc.set('defaults', currentDefaults);
    }
    return doc;
  }

  private get workflowAccess(): boolean {
    return (
      this.host.can('view_approvals') &&
      this.export?.can_view_workflows !== false
    );
  }

  private get defaultValues() {
    const doc = this.defaultsDocument;
    if (!doc) return;
    const action = doc.getIn(['defaults', 'unknown_tools']) ?? 'allow';
    const first =
      doc.getIn(['defaults', 'require_approval_for_new_tools']) ?? false;
    const name =
      doc.getIn(['defaults', 'default_approval_route']) ??
      doc.getIn(['defaults', 'default_approval_workflow']) ??
      '';
    if (
      typeof action !== 'string' ||
      !['allow', 'require_approval', 'deny'].includes(action) ||
      typeof first !== 'boolean' ||
      typeof name !== 'string'
    )
      return;
    return {
      action,
      first,
      name,
      needsWorkflow: first || action === 'require_approval',
    };
  }

  get canReviewDefaults(): boolean {
    if (
      !this.dirty ||
      !this.host.manage ||
      this.failed ||
      this.reading ||
      !this.workflowAccess
    )
      return false;
    const values = this.defaultValues;
    return !!values && (!values.needsWorkflow || !!values.name);
  }

  private changeDefault(key: string, value: string | boolean): void {
    if (
      !this.host.manage ||
      !this.workflowAccess ||
      this.busy ||
      this.signal.aborted
    )
      return;
    const doc = this.defaultsDocument;
    if (!doc) return;
    if (key === 'default_approval_route')
      doc.deleteIn(['defaults', 'default_approval_workflow']);
    if (value === '') doc.deleteIn(['defaults', key]);
    else doc.setIn(['defaults', key], value);
    this.setDraft(doc.toString());
  }

  private defaultImpact(): unknown {
    const values = this.defaultValues;
    if (!values || !this.workflowAccess) return nothing;
    const { action, first, name } = values;
    if (first)
      return html`<p>
        ${name} will review new MCP tools on first use. Later calls follow the
        decision in Tools seen until a rule matches.
      </p>`;
    return html`<p>
      First-use approval is off.
      ${
        action === 'require_approval'
          ? 'Unmatched MCP calls will require approval from ' + name + '.'
          : action === 'deny'
            ? 'Unmatched MCP calls will be denied.'
            : 'Unmatched MCP calls will be allowed.'
      }
    </p>`;
  }

  private defaultsBody(): unknown {
    if (!this.export) return this.failed ? nothing : this.host.skeleton();
    const values = this.defaultValues;
    if (!values)
      return html`<p role="alert">
        Check the draft in
        <a href="/console/rules/policy-file">Policy file</a> before editing
        defaults.
      </p>`;
    const { action, first, name, needsWorkflow } = values;
    const disabled =
      !this.host.manage || this.busy || !this.workflowAccess || this.failed;
    return html`
      <section class="surface fields defaults">
        <h2>Unlisted MCP tools</h2>
        <sl-select
          data-testid="unknown-tools"
          label="When no rule matches"
          hoist
          .value=${String(action)}
          ?disabled=${disabled}
          @sl-change=${(e: Event) => this.changeDefault('unknown_tools', (e.target as HTMLSelectElement).value)}
        >
          <sl-option value="allow">Allow</sl-option>
          <sl-option value="require_approval">Require approval</sl-option>
          <sl-option value="deny">Deny</sl-option>
        </sl-select>
        <sl-switch
          data-testid="approve-once"
          ?checked=${first}
          ?disabled=${disabled}
          @sl-change=${(e: Event) => this.changeDefault('require_approval_for_new_tools', (e.target as HTMLInputElement).checked)}
        >
          Require approval the first time a tool is seen
        </sl-switch>
        ${first ? html`<small>For unmatched MCP calls, the decision in Tools seen takes priority over the setting above.</small>` : nothing}
        ${
          !this.workflowAccess
            ? html`<small
                >Approval route access is required to edit defaults.</small
              >`
            : needsWorkflow
              ? disabled
                ? html`<p>
                    Default approval route · ${name || 'No route selected'}
                  </p>`
                : html`<rule-picker
                      kind="workflows"
                      byName
                      data-testid="defaults-workflow"
                      .session=${this.host.session}
                      label="Default approval route"
                      placeholder="Choose a route"
                      .selected=${String(name || '')}
                      @choose=${(e: CustomEvent) => this.changeDefault('default_approval_route', e.detail?.name || '')}
                    >
                    </rule-picker>
                    ${
                      !name
                        ? html`<small
                            >Choose a route before reviewing these changes.
                            ${this.host.can('manage_approval_routes') ? html`<a href="/console/inbox/approval-routes?edit_workflow=new">Create route</a>` : nothing}</small
                          >`
                        : nothing
                    }`
              : nothing
        }
        <small>Native tools keep their client permission decision.</small>
      </section>
      <div class="links">
        <a href="/console/rules/policy-file"
          >${this.dirty ? 'Open draft in Policy file' : 'Policy file'}</a
        >
        <a href="/console/rules/tools-seen">Tools seen</a>
      </div>
      ${this.dirty ? html`<p role="status">Unsaved policy file changes. Review includes all changes in the file draft.</p>` : nothing}
    `;
  }

  private fileHref(full: boolean): string {
    const url = new URL(this.host.address);
    if (full) url.searchParams.set('view', 'full');
    else url.searchParams.delete('view');
    return url.pathname + url.search + url.hash;
  }
  private fileBody(): unknown {
    if (this.host.fullFile) {
      return html`<a href=${this.fileHref(false)}>← Back to Policy file</a>
        <h1 tabindex="-1">Current policy file</h1>
        ${
          this.export
            ? html`<policy-explorer
                .text=${this.export.text}
                .ruleIds=${this.export.rule_ids}
                @download=${() => download(this.export!.text, 'policy.yaml')}
              ></policy-explorer>`
            : this.failed
              ? nothing
              : this.host.skeleton()
        }`;
    }
    const active = this.export?.version;
    if (!this.export && !this.failed && !this.openDraft)
      return this.host.skeleton();
    return html` <input
        type="file"
        aria-label="Choose a policy file"
        hidden
        accept=".yaml,.yml,.json"
        @change=${(e: Event) => this.choose(e)}
      />
      ${
        !this.export && !this.failed
          ? this.host.skeleton()
          : this.export
            ? html`<section class="surface">
                <h2>Current policy file</h2>
                <div class="line">
                  <div>
                    ${active ? 'Version ' + active.version_number : 'Active rules'}
                    ${active?.tag || nothing}
                    <small
                      >${active ? html`Last saved ${time(active.created_at)} · ${this.author(active)}` : 'No saved version yet.'}</small
                    >
                  </div>
                  <a href=${this.fileHref(true)}>Explore full file</a>
                  ${actions('Download', () => download(this.export!.text, 'policy.yaml'))}
                  ${actions('Choose file', () => this.host.shadowRoot?.querySelector<HTMLInputElement>('input[type=file]')?.click(), this.busy)}
                  ${actions(this.openDraft ? 'Compare' : 'Edit draft', () => (this.openDraft ? this.compare() : this.edit()), this.openDraft ? !this.canCheckFile : this.busy)}
                </div>
                ${this.export.text.split('\n', 13).length > 12 ? html`<small>Preview · First 12 lines</small>` : nothing}
                <pre tabindex="0" aria-label="Current policy file">
${this.export.text.split('\n', 12).join('\n')}</pre>
                <small
                  >Server credentials are masked. Extension overlays and usage
                  guidance are managed separately.</small
                >
              </section>`
            : nothing
      }
      ${disclose(
        this.openDraft,
        () =>
          html`<section class="surface fields">
            <label
              >Draft<textarea
                rows="12"
                class="code"
                spellcheck="false"
                ?readonly=${this.busy}
                .value=${this.draft}
                @input=${(e: Event) => this.setDraft((e.target as HTMLTextAreaElement).value)}
              ></textarea>
            </label>
            <div class="actions">
              ${actions(
                'Revert',
                () => {
                  drafts.delete(this.host.session.cache);
                  this.openDraft = false;
                  this.error = '';
                  this.host.requestUpdate();
                },
                this.busy
              )}
              ${actions('Validate', () => this.compare(undefined, undefined, true), !this.canCheckFile)}
              ${actions('Compare', () => this.compare(), !this.canCheckFile)}
              ${actions('Test a call', () => {
                this.showSimulator = !this.showSimulator;
                this.host.requestUpdate();
              })}
            </div>
            ${disclose(this.showSimulator, () => html`<policy-simulator .draftYaml=${this.draft}></policy-simulator>`)}
          </section>`
      )}
      <details class="file-format surface">
        <summary>Policy file format and example</summary>
        <p>
          Use YAML or JSON with version 1.0 and a name under metadata. A file
          can include MCP servers, approval routes, tool rules, model input and
          output rules, defaults and sensitive data controls.
        </p>
        <p>
          This example redacts email addresses in tool arguments. Use synthetic
          values and leave credentials out of the file.
        </p>
        <pre tabindex="0" aria-label="Example policy file"><code>version: '1.0'
metadata:
  name: Example
sensitive_data:
  rules:
    - id: redact-email
      'on': [tool.args]
      types: [email]
      action: redact</code></pre>
        <p>
          Choose a file or edit a draft, then validate it. Compare the changes
          with the active rules before confirming. This example does not change
          stored records.
        </p>
      </details>
      ${this.review ? nothing : this.impact()}
      <details
        class="file-history"
        .open=${this.historyOpen}
        @toggle=${(e: Event) => {
          this.historyOpen = (e.target as HTMLDetailsElement).open;
          if (this.historyOpen && !this.versions) this.loadList();
        }}
      >
        <summary>Version history</summary>
        ${
          this.versions
            ? this.host.directory(
                this.versions,
                'Versions',
                [
                  { label: 'Version', sort: 'name' },
                  { label: 'State', sort: 'state' },
                  { label: 'Author' },
                  { label: 'Time', sort: 'time' },
                  { label: 'Tag', sort: 'tag' },
                ],
                [
                  ['active', 'Active'],
                  ['saved', 'Saved'],
                ],
                (v) => this.versionRow(v),
                'Save a version to keep a copy of the active rules.'
              )
            : nothing
        }
      </details>
      <div class="links">
        <a href="/console/rules?defaults=1">Rule defaults</a>
        ${this.host.can('view_approvals') ? html`<a href="/console/inbox/approval-routes">Approval routes</a>` : nothing}
      </div>`;
  }
  more(): unknown {
    return this.sensitive
      ? html` <sl-menu-item @click=${() => this.dataEditor('Test detector')}
            >Test detector</sl-menu-item
          >
          <sl-menu-item @click=${() => this.dataEditor('Detector settings')}
            >Detector settings</sl-menu-item
          >
          <sl-menu-item @click=${() => this.data?.pager.refresh()}
            >Refresh</sl-menu-item
          >
          ${this.host.manage ? html`<sl-menu-item class="danger" @click=${() => this.open('Apply to stored records')}>Apply to stored records</sl-menu-item>` : nothing}`
      : html`<sl-menu-item @click=${() => this.reload()}
            >Refresh current file</sl-menu-item
          >
          <sl-menu-item
            @click=${() => {
              this.historyOpen = true;
              if (this.versions) void this.versions.pager.refresh();
              else this.loadList();
              this.host.requestUpdate();
            }}
            >Refresh history</sl-menu-item
          >
          ${
            this.host.manage
              ? html`<sl-menu-item @click=${() => this.open('Save version')}
                    >Save version</sl-menu-item
                  >
                  <sl-menu-item
                    class="danger"
                    @click=${() => this.open('Prune versions')}
                    >Prune versions</sl-menu-item
                  >`
              : nothing
          }`;
  }

  private get block(): DataBlock {
    return (readSensitiveData(this.export?.text || '') || {}) as DataBlock;
  }
  private dataText(block: DataBlock): string {
    return (
      "version: '1.0'\nmetadata:\n  name: Data controls\n" + blockYaml(block)
    );
  }
  private async dataEditor(title: string, row?: DataRow): Promise<void> {
    this.open(title);
    this.editing = row;
    this.dataScope = readScope(row?.scope);
    this.mode = scopeMode(this.dataScope);
    this.restoreTo = [];
    this.chosen = {
      types: row?.types || [],
      action: row?.state || 'redact',
      on: row?.targets || ['tool.args'],
      live: !!row?.upstream,
    };
    this.typeOptions = [];
    await this.run(async () => {
      const choices =
        title === 'Test detector'
          ? undefined
          : Promise.allSettled([
              getSensitiveDataTypes(),
              this.host.can('view_agents')
                ? getAccountAgents({ limit: 100 })
                : undefined,
              this.host.can('view_tools') ? getToolRules() : undefined,
              this.host.can('view_tools') ? getMCPServers() : undefined,
            ]);
      const ok = await this.load(true);
      if (!ok || this.signal.aborted) return;
      if (row) {
        const original = this.block[row.group]?.find(
          (rule) => rule.id === row.name
        );
        if (
          !original ||
          this.export?.data_revisions?.[row.id] !== row.revision
        ) {
          this.export = undefined;
          this.error = 'This rule changed. Close and refresh.';
          return;
        }
        this.restoreTo = original.restore_to || [];
      }
      if (!choices) return;
      const [types, agents, tools, servers] = await choices;
      if (this.signal.aborted) return;
      this.typeOptions = types.status === 'fulfilled' ? types.value.types : [];
      this.agents =
        agents.status === 'fulfilled'
          ? agents.value?.items.map((a) => ({
              id: a.id,
              name: a.display_name || a.id,
            })) || []
          : [];
      this.routes = tools.status === 'fulfilled' ? tools.value || [] : [];
      this.tools =
        tools.status === 'fulfilled'
          ? [...new Set(tools.value?.map((t) => t.name))]
          : [];
      this.servers =
        servers.status === 'fulfilled'
          ? servers.value?.map((s) => String(s.name)) || []
          : [];
      this.optionsError = [agents, tools, servers, types].some(
        (r) => r.status === 'rejected'
      )
        ? 'Some choices are unavailable. Keep the existing scope or retry.'
        : '';
    });
  }
  /** Open the settings and start one empty classifier, unless one is there. */
  async addClassifier(signal: AbortSignal): Promise<void> {
    if (!this.host.manage || this.busy) return;
    this.adding = true;
    await this.dataEditor('Detector settings');
    await this.host.updateComplete;
    if (signal.aborted || !this.adding) return;
    await this.host.renderRoot
      .querySelector<SensitiveDataPanel>('sensitive-data-panel')
      ?.addClassifier();
  }
  private async changeRule(row: DataRow, remove = false): Promise<void> {
    if (!this.host.manage) return;
    const signal = this.signal;
    if (
      remove &&
      !(await confirmDialog({
        title: 'Delete data rule?',
        message:
          'Removing ' +
          row.name +
          ' ends its protection for ' +
          describe(row.scope) +
          '. Review the changes before applying.',
        confirmLabel: 'Review removal',
        variant: 'danger',
      }))
    )
      return;
    if (signal.aborted || !(await this.load(true))) return;
    const block = this.block;
    const items = block[row.group] || [];
    const index = items.findIndex((r) => r.id === row.name);
    if (index < 0 || this.export?.data_revisions?.[row.id] !== row.revision) {
      this.host.error = 'This rule changed. Refresh and retry.';
      return;
    }
    if (remove) items.splice(index, 1);
    else items[index].enabled = !row.enabled;
    await this.compare(undefined, this.dataText(block));
  }
  private dataRow(row: DataRow): ConsoleRow {
    const advanced =
      row.conditional ||
      row.group === 'reference_only' ||
      !!row.classifiers?.length ||
      row.state === 'require_approval';
    return {
      id: row.id,
      name: row.name,
      href: this.host.href(row.id),
      facts: [
        statusBadge(
          !row.enabled
            ? 'Off'
            : row.state === 'redact' && row.upstream
              ? 'Hide in live calls'
              : effects[row.state] || row.state,
          row.enabled && row.state === 'deny' ? 'danger' : 'neutral'
        ),
        [...row.types, ...row.classifiers].join(', ') ||
          (row.conditional
            ? 'Condition'
            : row.state === 'reference'
              ? 'Selected fields'
              : 'All types'),
        describe(row.scope),
        targets(row.targets),
      ],
      actions: html`<section>
        <div class="full">
          ${targets(row.targets)} · ${describe(row.scope)}
          ${
            row.state === 'redact'
              ? row.upstream
                ? `· Also hidden from ${receivers(row.targets, true)}.`
                : '· Live calls keep the original values.'
              : nothing
          }
          ${restoreSummary(row.restore_to)}
          ${row.classifiers.length ? '· Cannot tell yet until the classifier runs.' : ''}
          ${row.workflow ? html`<a href="/console/inbox/approval-routes">${row.workflow}</a>` : nothing}
        </div>
        ${actions('Test detector', () => this.dataEditor('Test detector'))}
        ${
          this.host.manage
            ? html` ${advanced ? html`<a href="/console/rules/policy-file">Edit in Policy file</a>` : actions('Edit', () => this.dataEditor('Edit data rule', row))}
                ${actions(row.enabled ? 'Disable' : 'Enable', () => this.changeRule(row))}
                <sl-button
                  size="small"
                  class="danger"
                  outline
                  variant="danger"
                  @click=${() => this.changeRule(row, true)}
                  >Delete</sl-button
                >`
            : nothing
        }
      </section>`,
    };
  }
  private dataBody(): unknown {
    if (!this.data) return this.host.skeleton();
    const warm = this.host.warmTools();
    const warmModels = this.host.warmModels();
    return html`${this.host.directory(
        this.data,
        'Sensitive data',
        [
          { label: 'Rule', sort: 'name' },
          { label: 'Action', sort: 'state' },
          { label: 'Data type', sort: 'types' },
          { label: 'Source', sort: 'source' },
          { label: 'Destination' },
        ],
        [
          ['tool.args', 'Tool inputs'],
          ['tool.result', 'Tool outputs'],
          ['model', 'Model traffic'],
          ['model.request', 'Prompts'],
          ['model.response', 'Model replies'],
        ],
        (r) => this.dataRow(r),
        html`Add a data rule to protect selected calls.
        ${actions('Test detector', () => this.dataEditor('Test detector'))}`
      )}
      <details ?hidden=${!this.data.pager.ready && !this.data.pager.pageFailed}>
        <summary>Check order and exclusions</summary>
        <p>
          Inputs are checked before the call and outputs on return. A refusal
          stops the call or withholds the result. Hiding values in records
          leaves live calls unchanged unless the rule hides values there too.
        </p>
        <p>
          Tool and server filters only narrow tool traffic. Model checks apply
          to all models in the selected agent scope. Stored records require a
          separate review.
        </p>
        <div class="links">
          ${this.host.can('view_tools') ? html`<a href="/console/tools" @pointerenter=${warm} @focus=${warm}>Tools</a>` : nothing}
          ${this.host.can('view_agents') ? html`<a href="/console/agents">Agents</a>` : nothing}
          ${this.host.can('view_ai_models') ? html`<a href="/console/models" @focus=${warmModels} @pointerenter=${warmModels}>Models</a>` : nothing}
        </div>
      </details>`;
  }
  private submitRule(): void {
    const form =
      this.host.shadowRoot?.querySelector<HTMLFormElement>('form[data-rule]');
    if (!form?.reportValidity() || !this.export) return;
    const data = new FormData(form);
    const block = this.block;
    const rules = (block.rules ??= []);
    const row = this.editing;
    const id = String(data.get('id')).trim();
    const on = data.getAll('on') as SensitiveTarget[];
    const types = data.getAll('type') as string[];
    const scope = this.dataScope;
    const original = rules.find((rule) => rule.id === row?.name);
    if (!id || (!row && rules.some((r) => r.id === id)))
      this.error = 'Choose a unique rule name.';
    else if (!on.length || !types.length)
      this.error = 'Choose a data type and at least one direction.';
    else if (this.mode === 'except' && !hasExceptions(scope))
      this.error = 'Choose a tool or server to exclude.';
    else if (
      this.mode === 'targets' &&
      !scope.tools.length &&
      !scope.servers.length
    )
      this.error = 'Choose a tool or server.';
    else if (
      (scope.tools.length || scope.servers.length || hasExceptions(scope)) &&
      !on.some((t) => t.startsWith('tool.'))
    )
      this.error = 'Select tool inputs or outputs for a tool or server scope.';
    else if (row && !original)
      this.error = 'The rule changed. Close and refresh.';
    else {
      const action = String(data.get('action'));
      const rule = original || { id };
      Object.assign(rule, { id, on, types, scope, action });
      if (
        action === 'redact' &&
        canRedactLive(on) &&
        data.get('redaction-reach') === 'live'
      )
        rule.redact_upstream = true;
      else delete rule.redact_upstream;
      if (
        rule.redact_upstream &&
        on.includes('tool.result') &&
        types.some((t) => t === 'email' || t === 'phone') &&
        this.restoreTo.length
      )
        rule.restore_to = this.restoreTo;
      else delete rule.restore_to;
      if (!original) rules.push(rule);
      void this.compare(undefined, this.dataText(block));
      return;
    }
    this.host.requestUpdate();
  }
  private editor(): unknown {
    if (
      !this.export ||
      (this.busy &&
        !this.typeOptions.length &&
        this.dialog !== 'Test detector' &&
        !this.source)
    )
      return this.failed || this.error ? nothing : this.host.skeleton();
    if (this.dialog === 'Detector settings' || this.dialog === 'Test detector')
      return html`<sensitive-data-panel
        data-agent-form=${this.adding ? 'classifier.add' : nothing}
        .compact=${true}
        .testOnly=${this.dialog === 'Test detector'}
        .policyYaml=${this.export.text}
        .readonly=${!this.host.manage}
        .saving=${this.busy}
        .agents=${this.agents}
        .routes=${this.routes}
        .tools=${this.tools}
        .servers=${this.servers}
        .optionsError=${this.optionsError}
        @sensitive-data-save=${(e: CustomEvent) => this.compare(undefined, this.dataText((readSensitiveData(e.detail.yaml) || {}) as DataBlock))}
      ></sensitive-data-panel>`;
    const row = this.editing;
    const types = new Map(this.typeOptions.map((t) => [t.id, t.label]));
    row?.types.forEach((t) => {
      if (!types.has(t)) types.set(t, t);
    });
    const choose = (e: Event) => {
      const form = (e.target as HTMLElement).closest('form');
      if (!form) return;
      const data = new FormData(form);
      this.chosen = {
        ...this.chosen,
        types: data.getAll('type') as string[],
        action: String(data.get('action')),
        on: data.getAll('on') as SensitiveTarget[],
      };
      this.host.requestUpdate();
    };
    return html`<form class="fields" data-rule @change=${choose}>
      ${this.optionsError ? html`<div role="alert">${this.optionsError} ${actions('Retry', () => this.dataEditor(this.dialog, row))}</div>` : nothing}
      <label
        >Rule name<input
          required
          name="id"
          ?readonly=${!!row}
          .value=${row?.name || ''}
      /></label>
      <label
        >Action<select name="action">
          ${['redact', 'deny', 'notify'].map((k) => html`<option value=${k} ?selected=${row?.state === k}>${k === 'redact' ? 'Hide values' : effects[k]}</option>`)}
        </select></label
      >
      <label
        >Data type<select name="type" multiple required size="5">
          ${Array.from(types, ([id, label]) => html`<option value=${id} ?selected=${row?.types.includes(id)}>${label}</option>`)}
        </select></label
      >
      <div>
        Direction${ALL_TARGETS.map((t) => html`<label class="check"><input name="on" type="checkbox" value=${t} ?checked=${row ? row.targets.includes(t) : t === 'tool.args'} />${TARGET_LABELS[t]}</label>`)}
      </div>
      ${
        this.chosen.action === 'redact'
          ? redactionReach(
              this.chosen.on,
              this.chosen.live,
              (live) => {
                this.chosen = { ...this.chosen, live };
                this.host.requestUpdate();
              },
              this.chosen.types.some((t) => t === 'email' || t === 'phone')
                ? this.restoreTo
                : undefined,
              (routes) => {
                this.restoreTo = routes;
                this.host.requestUpdate();
              }
            )
          : nothing
      }
      <details ?open=${!!row?.source.length}>
        <summary>Scope · ${scopeLabel(this.dataScope)}</summary>
        <sensitive-scope
          .scope=${this.dataScope}
          .mode=${this.mode}
          .routes=${this.routes}
          .tools=${this.tools}
          .agents=${this.agents}
          .servers=${this.servers}
          .changeScope=${(scope: Scope, mode: ScopeMode) => {
            this.dataScope = scope;
            this.mode = mode;
            this.host.requestUpdate();
          }}
        ></sensitive-scope>
      </details>
    </form>`;
  }
  private async redact(): Promise<void> {
    const preview = this.stored;
    if (!this.host.manage || this.busy) return;
    await this.run(async () => {
      const store = this.store;
      const until = preview?.until || new Date().toISOString();
      if (!(await this.load()) || !this.export) return;
      if (preview && preview.baseline !== this.export.baseline) {
        this.stored = undefined;
        this.error = 'The rules changed. Count again.';
        return;
      }
      const baseline = this.export.baseline;
      let count = 0,
        skipped = 0,
        cursor: string[] | undefined;
      this.stored = undefined;
      try {
        while (!this.signal.aborted) {
          const result = await request<Redaction>(
            '/policies/sensitive-data/apply-to-stored',
            {
              method: 'POST',
              body: JSON.stringify({
                dry_run: !preview,
                until,
                stores: [store],
                cursors: cursor ? { [store]: cursor } : undefined,
                expected_baseline: baseline,
              }),
            }
          );
          const part = result.stores[store];
          if (this.signal.aborted) return;
          if (
            result.error ||
            !part ||
            result.dry_run !== !preview ||
            (!result.complete &&
              (!part.cursor || String(cursor) === String(part.cursor)))
          )
            throw Error();
          count += part.changed;
          skipped += part.skipped_legal_hold + part.skipped_pending;
          if (result.complete) {
            if (!preview)
              this.stored = {
                count,
                skipped,
                until,
                rules: result.rule_ids,
                store,
                baseline,
              };
            else {
              this.close();
              this.invalidate();
              this.host.message =
                count + ' records changed. ' + skipped + ' skipped.';
            }
            break;
          }
          cursor = part.cursor;
        }
      } catch (error) {
        if (
          !preview ||
          (error instanceof DirectoryError && error.status === 403)
        )
          throw error;
        this.invalidate();
        this.error =
          'The rewrite stopped. Completed batches cannot be undone. Count remaining matches before trying again.';
      }
    });
  }
  private modalBody(): unknown {
    switch (this.dialog) {
      case 'Review changes':
        return html`The review is no longer current. Close and compare again.`;
      case 'Apply to stored records':
        return this.stored
          ? html`<p>
                ${this.stored.count} records would change in
                ${this.store.replace(/_/g, ' ')} before
                ${new Date(this.stored.until).toLocaleString()}.
                ${this.stored.skipped} on hold or pending will be skipped.
              </p>
              <p>Rules · ${this.stored.rules.join(', ') || 'None'}</p>
              <strong
                >This rewrite is irreversible. It cannot be undone.</strong
              >`
          : html`<label
                >Stored records<select
                  ?disabled=${this.busy}
                  @change=${(e: Event) => (this.store = (e.target as HTMLSelectElement).value)}
                >
                  ${['audit_log', 'approval_requests', 'runtime_session_activity', 'session_search_documents'].map((k) => html`<option value=${k} ?selected=${k === this.store}>${k.replace(/_/g, ' ')}</option>`)}
                </select></label
              >
              <p>
                Account admins can count matches under the active rules.
                Counting leaves every record unchanged.
              </p>`;
      case 'Prune versions':
        return this.plan
          ? html`<p>
              ${this.plan.length ? 'Permanently remove versions ' + this.plan.join(', ') + '? This cannot be undone.' : 'No versions match.'}
            </p>`
          : html`<label
                >Older than (days)<input
                  type="number"
                  min="1"
                  .value=${String(this.days)}
                  @input=${(e: Event) => (this.days = Number((e.target as HTMLInputElement).value))}
              /></label>
              <label
                >Keep newest versions<input
                  type="number"
                  min="1"
                  .value=${String(this.keep)}
                  @input=${(e: Event) => (this.keep = Number((e.target as HTMLInputElement).value))}
              /></label>
              <label class="check"
                ><input
                  type="checkbox"
                  .checked=${this.tagged}
                  @change=${(e: Event) => (this.tagged = (e.target as HTMLInputElement).checked)}
                />Keep tagged versions</label
              >`;
      case 'Tag version':
      case 'Save version':
        return html`${
            this.version
              ? html`<p>
                  Version ${this.version.version_number} · Clear the tag to
                  remove it.
                </p>`
              : html`<p>
                    Save the active account rules. Draft changes stay separate.
                  </p>
                  <label
                    >Description<input
                      .value=${this.description}
                      @input=${(e: Event) => (this.description = (e.target as HTMLInputElement).value)}
                  /></label>`
          }
          <label
            >Tag (optional)<input
              .value=${this.tag}
              @input=${(e: Event) => (this.tag = (e.target as HTMLInputElement).value)}
          /></label>`;
      default:
        return this.editor();
    }
  }
  private modalAction(): unknown {
    const button = (
      label: string,
      run: () => void,
      disabled = false,
      danger = false
    ) =>
      html`<sl-button
        slot="footer"
        variant=${danger ? 'danger' : 'primary'}
        ?disabled=${disabled || this.busy}
        @click=${run}
        >${this.busy ? 'Checking…' : label}</sl-button
      >`;
    if (this.review)
      return this.host.manage
        ? button(
            this.version
              ? 'Restore version'
              : this.sensitive
                ? 'Save data rules'
                : this.defaults
                  ? 'Apply changes'
                  : 'Apply file',
            () => this.apply(),
            !this.canApply
          )
        : nothing;
    switch (this.dialog) {
      case 'Apply to stored records':
        return button(
          this.stored ? 'Redact permanently' : 'Count matches',
          () => this.redact(),
          this.stored?.count === 0,
          !!this.stored
        );
      case 'Add data rule':
      case 'Edit data rule':
        return button('Review changes', () => this.submitRule(), !this.export);
      case 'Prune versions':
        return button(
          this.plan ? 'Prune versions' : 'Preview removal',
          () => this.prune(),
          this.plan?.length === 0,
          !!this.plan
        );
      case 'Save version':
        return button('Save version', () =>
          this.changeVersion('', 'POST', {
            description: this.description,
            tag: this.tag.trim() || null,
          })
        );
      case 'Tag version':
        return button('Save tag', () =>
          this.changeVersion(
            '/' + this.version!.id + '/tag',
            this.tag.trim() ? 'PUT' : 'DELETE',
            this.tag.trim() ? { tag: this.tag.trim() } : undefined
          )
        );
      default:
        return nothing;
    }
  }
  render(): unknown {
    const error = this.error || this.failed;
    const editing =
      this.sensitive &&
      this.dialog !== 'Review changes' &&
      this.dialog !== 'Apply to stored records';
    const warning = error
      ? html`<div role="alert">
          ${this.error || 'Could not load the current policy file.'}
          ${this.failed && this.received ? html`Last read ${time(new Date(this.received).toISOString())}.` : nothing}
          ${actions('Retry', () => this.reload(), this.busy || this.reading)}
        </div>`
      : nothing;
    return html`${!this.dialog ? warning : nothing}
    ${this.defaults ? this.defaultsBody() : this.sensitive ? this.dataBody() : this.fileBody()}
    ${
      this.dialog
        ? html`<sl-dialog
            data-console-form
            data-rule-editor
            open
            label=${this.review ? 'Review changes' : this.dialog}
            @sl-request-close=${(e: Event) => {
              if (this.busy) e.preventDefault();
            }}
            @sl-after-hide=${(e: Event) => {
              if (e.target === e.currentTarget) this.close();
            }}
          >
            <div ?hidden=${!!this.review}>
              <div class="fields">${this.modalBody()}</div>
            </div>
            <div class="fields">
              ${this.review ? this.impact() : nothing}${warning}
            </div>
            ${
              editing && this.review
                ? html`<sl-button
                    slot="footer"
                    ?disabled=${this.busy}
                    @click=${() => {
                      this.review = undefined;
                      this.host.requestUpdate();
                    }}
                    >Back</sl-button
                  >`
                : nothing
            }
            <sl-button
              slot="footer"
              ?disabled=${this.busy}
              @click=${() => this.close()}
              >Close</sl-button
            >
            ${this.modalAction()}</sl-dialog
          >`
        : nothing
    }`;
  }
}
