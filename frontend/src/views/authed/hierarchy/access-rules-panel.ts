import { disclose } from '../../../console-motion';
import type { RulePanels } from '../rule-panels';
import {
  Directory,
  request,
  DirectoryError,
} from '../../../components/tool-directory';
import { consoleDialogStyles } from '../../../styles/console-dialog';
import { statusBadge } from '../../../utils/status-badge';
import type { ConsoleRow } from '../../../components/console-windowed-list';
import { consoleHref } from '../../../console-route-aliases';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { getUserProfile, hasPermission } from '../../../api';
import {
  loadCapabilities,
  isCapabilityOff,
  type CapabilitySet,
} from '../../../capabilities';
import { isConflict } from '../../../hierarchy-api';
import {
  emptyRule,
  labelsOf,
  listPolicyRules,
  writePolicyRule,
  deletePolicyRule,
  ruleDefinition,
  loadSubjectOptions,
  getAccountModes,
  previewAccountMode,
  saveAccountMode,
  type Action,
  type PolicyRule,
  type StoredRule,
  type SubjectOption,
  type ModePreview,
} from '../../../access-policy-api';
import { describeSubject } from './access-rule-form';
import './access-rule-form';
import { tableScrollStyles } from '../../../styles/table-scroll';

export const MODE_ACTIONS: Action[] = [
  'model:invoke',
  'tool:call',
  'flow:run',
  'runner:accept',
  'resource:view',
];
@customElement('access-rules-panel')
export class AccessRulesPanel extends LitElement {
  static styles = [
    consoleDialogStyles,
    tableScrollStyles,
    css`
      :host {
        display: block;
        min-width: 0;
      }
      section {
        margin-bottom: 1.5rem;
      }
      h3 {
        font-size: 1rem;
      }
      td,
      th {
        text-align: left;
        vertical-align: top;
        padding: 0.6rem;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }
      table {
        width: 100%;
        border-collapse: collapse;
      }
      .bar {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
        margin-bottom: var(--sl-spacing-small);
      }
      .bar sl-input {
        width: clamp(12rem, 22vw, 20rem);
      }
      .bar sl-select {
        width: 10rem;
      }
      .bar .count {
        margin-left: auto;
        color: var(--console-meta-color);
      }
      access-rule-form[hidden] {
        display: none;
      }
      :host([directory]) summary {
        cursor: pointer;
        min-height: var(--target);
        align-content: center;
      }
      sl-dialog {
        --width: 42rem;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .bar sl-input {
          width: 100%;
        }
        :host([directory]) :is(sl-input, sl-select, button, select, sl-button) {
          --sl-input-height-small: 44px;
          min-height: 44px;
        }
      }
      @media (max-width: 767px) {
        :host([directory]) tr,
        :host([directory]) td {
          display: block;
          overflow-wrap: anywhere;
        }
      }
      .actions {
        display: flex;
        gap: 0.5rem;
        flex-wrap: wrap;
        margin: 0.75rem 0;
      }
      button,
      select {
        font: inherit;
        padding: 0.4rem;
        max-width: 100%;
        color: inherit;
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: 0.3rem;
        background: var(--sl-color-neutral-0);
      }
      button {
        cursor: pointer;
      }
      .muted {
        color: var(--sl-color-neutral-600);
      }
      .error {
        color: var(--sl-color-danger-700);
      }
      .preview {
        background: var(--sl-color-warning-50);
        padding: 0.75rem;
      }
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      a {
        color: var(--sl-color-primary-700);
      }
    `,
  ];
  @property({ attribute: false }) panelHost?: RulePanels;
  private directory?: Directory<StoredRule>;
  @state() private preview?: {
    rule: PolicyRule;
    remove?: StoredRule;
    forbids: string[];
    inherited: number;
    revision: string;
  };
  @state() private verified = '';
  private async startPanel(): Promise<void> {
    const host = this.panelHost!;
    if (!this.capabilities?.has('abac_rules') || !host.can('view_policies'))
      return;
    this.canManage = host.manage;
    this.directoryError = '';
    this.loadList();
    const [modes, subjects] = await Promise.allSettled([
      getAccountModes(),
      loadSubjectOptions(host.session.permissions),
    ]);
    if (host.signal.aborted || !this.isConnected) return;
    if (modes.status === 'fulfilled') {
      this.modes = modes.value;
      this.draftModes = { ...modes.value };
    } else
      this.directoryError =
        'Could not load account requirements. Rule edits remain available.';
    if (subjects.status === 'fulfilled') this.subjects = subjects.value;
    else
      this.directoryError =
        'Could not load directory names. Existing IDs are preserved.';
  }
  loadList(): void {
    const host = this.panelHost!;
    this.directory?.pager.disconnect();
    this.directory = new Directory<StoredRule>(
      this,
      host.session,
      '/policies/access-directory',
      host.filters
    );
    this.requestUpdate();
  }
  add(): void {
    if (!this.canManage || !this.panelHost) return;
    const { resource_type, resource_id } = this.panelHost.filters;
    const rule = emptyRule();
    if (resource_type) rule.resource_type = resource_type;
    if (resource_id) rule.resource_selector = { ids: [resource_id] };
    this.editing = { rule };
    this.error = '';
  }
  private async inspectRule(
    rule: PolicyRule,
    remove?: StoredRule
  ): Promise<void> {
    if (this.busy || !this.canManage || !this.panelHost) return;
    const host = this.panelHost;
    this.busy = true;
    this.error = '';
    try {
      const review = await request<{
        revision: string;
        forbids: string[];
        inherited: number;
      }>('/policies/access-preview', {
        method: 'POST',
        body: JSON.stringify(rule),
      });
      if (!this.isConnected || host.signal.aborted) return;
      if (!this.preview) {
        this.preview = { rule, remove, ...review };
        return;
      }
      if (this.preview.revision !== review.revision) {
        this.preview = { rule, remove, ...review };
        this.error =
          'Inherited limits changed. Review the current scope before confirming.';
        return;
      }
      if (remove) await deletePolicyRule(remove);
      else await writePolicyRule(rule, this.editing?.version);
      if (host.signal.aborted || !this.isConnected) return;
      this.preview = undefined;
      this.editing = null;
      host.session.cache.invalidate(
        '/policies/access-directory',
        '/policies/access-directory.count',
        '/policies/current',
        'home'
      );
      await this.directory?.pager.refresh();
      this.verified = this.directory?.pager.pageFailed
        ? 'The write returned. Refresh to verify the result.'
        : 'Access rules refreshed. Other checks still apply.';
    } catch (error) {
      if (!this.isConnected) return;
      if (error instanceof DirectoryError && error.status === 404) {
        this.off();
        return;
      }
      this.preview = undefined;
      this.error = isConflict(error)
        ? 'This rule changed. Reload the current version and review your draft again.'
        : 'Could not verify the rule. Check the resource, subject and access. Your draft is kept.';
    } finally {
      this.busy = false;
    }
  }
  private async reloadDraft(): Promise<void> {
    const id = this.editing?.rule.id;
    if (!id) return;
    try {
      const data = await request<{ items: StoredRule[] }>(
        '/policies/access-directory?item=' + encodeURIComponent(id)
      );
      const row = data.items[0];
      if (!this.editing || row?.id !== id || !row.editable || row.inherited)
        throw Error();
      this.editing = { ...this.editing, version: row.version };
      this.error =
        'Current version loaded. Review your draft against version ' +
        row.version +
        '.';
      void this.directory?.pager.refresh();
    } catch {
      this.error = 'This rule is no longer editable. Your draft is kept.';
    }
  }
  private owner(rule: StoredRule): string {
    const id = encodeURIComponent(rule.resource_selector.ids?.[0] || '');
    switch (rule.resource_type) {
      case 'managed_agent':
        return '/console/agents/' + id;
      case 'ai_model':
        return '/console/models?model=' + id;
      case 'flow':
        return '/console/flows/' + id;
      case 'runner':
        return '/console/flows/runners?runner=' + id;
      default:
        return '/console/tools?server=' + id;
    }
  }
  private present(rule: StoredRule): ConsoleRow {
    const managed = !rule.editable && !rule.inherited;
    const tags = Object.entries(labelsOf(rule.resource_selector))
      .map(([k, v]) => k + '=' + v)
      .join(', ');
    return {
      id: rule.id,
      name: rule.name,
      href: this.panelHost!.href(rule.id),
      facts: [
        statusBadge(
          !rule.is_enabled
            ? 'Off'
            : rule.effect === 'permit'
              ? 'Permit'
              : 'Forbid',
          !rule.is_enabled
            ? 'neutral'
            : rule.effect === 'permit'
              ? 'success'
              : 'danger'
        ),
        describeSubject(rule, this.subjects),
        tags || 'Any',
        rule.inherited
          ? 'Parent account'
          : managed
            ? 'Resource owner'
            : 'This account',
      ],
      actions: html`<section>
        <div class="full">
          ${rule.resource_type?.replace(/_/g, ' ') || 'All resources'} ·
          ${rule.resource_selector.ids?.join(', ') || 'Tag target'} ·
          ${rule.actions.join(', ')} · ${rule.scope.replace(/_/g, ' ')} ·
          Version ${rule.version}
        </div>
        ${rule.inherited ? html`<div class="full">Inherited from account ${rule.account_id}. A local permit cannot override a parent forbid.</div>` : nothing}
        <details class="full">
          <summary>Selectors and conditions</summary>
          <pre style="white-space:pre-wrap;overflow-wrap:anywhere">
${JSON.stringify(ruleDefinition(rule), null, 2)}</pre>
        </details>
        ${managed ? html`<a href=${this.owner(rule)}>Edit on the resource owner’s page</a>` : nothing}
        ${
          this.canManage && rule.editable && !rule.inherited
            ? html`<sl-button
                  size="small"
                  @click=${() => {
                    this.editing = {
                      rule: ruleDefinition(rule),
                      version: rule.version,
                    };
                    this.error = '';
                  }}
                  >Edit</sl-button
                >
                <sl-button
                  size="small"
                  class="danger"
                  outline
                  variant="danger"
                  @click=${() => this.inspectRule(ruleDefinition(rule), rule)}
                  >Remove</sl-button
                >`
            : nothing
        }
      </section>`,
    };
  }
  private explainAccess(rule: PolicyRule, remove: boolean): unknown {
    const actionNames: Record<Action, string> = {
      'resource:view': 'View',
      'resource:share': 'Share',
      'model:invoke': 'Use a model',
      'tool:call': 'Call a tool',
      'flow:run': 'Run a flow',
      'runner:accept': 'Accept work',
    };
    const scope = {
      self: 'This account',
      subaccounts: 'Child accounts',
      self_and_subaccounts: 'This account and its children',
    };
    const selector = rule.resource_selector;
    const target = [
      ...(selector.ids || []),
      ...Object.entries(labelsOf(selector)).map(
        ([key, value]) => key + '=' + value
      ),
    ];
    const effect = remove
      ? 'Removing this rule ends its ' + rule.effect
      : !rule.is_enabled
        ? 'This rule will be off'
        : rule.effect === 'forbid'
          ? 'This rule refuses matching actions'
          : 'This rule permits matching actions within parent limits';
    return html`<p><strong>${rule.name}</strong> · ${effect}.</p>
      <p>
        Subject · ${describeSubject(rule, this.subjects)}<br />
        Resource · ${rule.resource_type?.replace(/_/g, ' ') || 'All resources'}
        ${target.join(', ')}<br />
        Actions ·
        ${rule.actions.map((action) => actionNames[action]).join(', ')}<br />
        Scope · ${scope[rule.scope]}
      </p>`;
  }
  private renderPanel(): unknown {
    const host = this.panelHost!;
    const preview = this.preview;
    const filters = host.filters;
    return html` ${filters.resource_type || filters.resource_id ? html`<p>Resource · ${filters.resource_type} ${filters.resource_id}</p>` : nothing}
      ${
        this.directory
          ? host.directory(
              this.directory,
              'Access rules',
              [
                { label: 'Resource', sort: 'name' },
                { label: 'Effect', sort: 'state' },
                { label: 'Subject' },
                { label: 'Tags' },
                { label: 'Source', sort: 'source' },
              ],
              [
                ['permit', 'Permit'],
                ['forbid', 'Forbid'],
              ],
              (row) => this.present(row),
              'Add a rule to limit a resource by subject and tags.'
            )
          : host.skeleton()
      }
      ${this.verified ? html`<p role="status">${this.verified}</p>` : nothing}
      ${this.error && !this.editing && !preview ? html`<p role="alert">${this.error}</p>` : nothing}
      ${this.directoryError ? html`<p role="alert">${this.directoryError} <sl-button size="small" @click=${this.startPanel}>Retry</sl-button></p>` : nothing}
      <details>
        <summary>Account-wide requirements</summary>
        <p>
          Permits are additive. Parent requirements and forbids always limit
          access.
        </p>
        ${this.renderModes()}
      </details>
      ${
        this.editing || preview
          ? html`<sl-dialog
              open
              data-console-form
              label=${preview ? 'What this allows' : this.editing?.version ? 'Edit access rule' : 'Add access rule'}
              @sl-request-close=${(e: Event) => {
                if (this.busy) e.preventDefault();
              }}
              @sl-after-hide=${(e: Event) => {
                if (e.target === e.currentTarget) {
                  this.editing = null;
                  this.preview = undefined;
                  this.error = '';
                }
              }}
            >
              ${disclose(
                this.editing,
                (editing) =>
                  html`<access-rule-form
                    ?hidden=${!!preview}
                    .review=${true}
                    .rule=${editing.rule}
                    .subjects=${this.subjects}
                    .busy=${this.busy}
                    @rule-submit=${(e: CustomEvent<PolicyRule>) => this.inspectRule(e.detail)}
                    @rule-cancel=${() => (this.editing = null)}
                  ></access-rule-form>`
              )}
              ${
                preview
                  ? html`${this.explainAccess(preview.rule, !!preview.remove)}
                      <p>
                        ${preview.inherited} possible parent
                        ${preview.inherited === 1 ? 'constraint' : 'constraints'}.
                        A local permit cannot override a parent forbid or grant
                        access on its own.
                      </p>
                      ${preview.forbids.map((name) => html`<p>${statusBadge('Forbid', 'danger')} ${name} still applies wherever its conditions match.</p>`)}
                      <p>
                        Matching subjects ·
                        ${preview.remove ? 'The selected rule will no longer apply.' : preview.rule.is_enabled ? (preview.rule.effect === 'forbid' ? 'A matching forbid refuses access.' : 'A permit can satisfy the local requirement.') : 'This rule is off.'}
                        Other subjects · Existing requirements still apply.
                      </p>
                      <p>
                        ${statusBadge('Cannot tell yet')} Individual outcomes
                        depend on matching tags, roles and runtime conditions.
                      </p>
                      <sl-button
                        slot="footer"
                        ?disabled=${this.busy}
                        @click=${() => (this.preview = undefined)}
                        >Back</sl-button
                      >
                      <sl-button
                        slot="footer"
                        variant=${preview.remove ? 'danger' : 'primary'}
                        ?disabled=${this.busy}
                        @click=${() => this.inspectRule(preview.rule, preview.remove)}
                        >${preview.remove ? 'Remove rule' : 'Save rule'}</sl-button
                      >`
                  : nothing
              }
              ${
                this.error
                  ? html`<p role="alert">${this.error}</p>
                      ${this.editing?.version ? html`<sl-button @click=${this.reloadDraft}>Reload current version, keep draft</sl-button>` : nothing}`
                  : nothing
              }
            </sl-dialog>`
          : nothing
      }`;
  }

  @property({ attribute: false }) context: Record<string, unknown> = {};
  @property({ attribute: false }) capabilities: CapabilitySet | null = null;
  @state() private rules: StoredRule[] | null = null;
  @state() private subjects: SubjectOption[] = [];
  @state() private error = '';
  @state() private directoryError = '';
  @state() private canManage = false;
  @state() private busy = false;
  @state() private editing: { rule: PolicyRule; version?: number } | null =
    null;
  @state() private modes: Record<string, 'additive' | 'require_permit'> | null =
    null;
  @state() private draftModes: Record<string, 'additive' | 'require_permit'> =
    {};
  @state() private previews: Record<string, ModePreview> = {};
  private generation = 0;
  connectedCallback(): void {
    super.connectedCallback();
    if (this.panelHost) void this.startPanel();
    else void this.load();
  }
  disconnectedCallback(): void {
    this.directory?.pager.disconnect();
    ++this.generation;
    super.disconnectedCallback();
  }
  private off(): void {
    this.rules = null;
    this.dispatchEvent(new CustomEvent('capability-off', { bubbles: true }));
  }
  private async load(): Promise<void> {
    const generation = ++this.generation;
    try {
      const capabilities = this.capabilities ?? (await loadCapabilities());
      if (generation !== this.generation) return;
      if (!capabilities.has('abac_rules')) {
        this.off();
        return;
      }
      const profile = await getUserProfile();
      if (generation !== this.generation) return;
      if (!hasPermission(profile.permissions, 'view_policies')) {
        this.off();
        return;
      }
      this.canManage = hasPermission(profile.permissions, 'manage_policies');
      const rules = await listPolicyRules();
      if (generation !== this.generation) return;
      this.rules = rules;
      const results = await Promise.allSettled([
        getAccountModes(),
        loadSubjectOptions(profile.permissions ?? null),
      ]);
      if (generation !== this.generation) return;
      const [modes, subjects] = results;
      if (modes.status === 'fulfilled') {
        this.modes = modes.value;
        this.draftModes = { ...modes.value };
      } else {
        this.modes = null;
        this.error =
          'Could not load account modes. Rule edits remain available.';
      }
      if (subjects.status === 'fulfilled') this.subjects = subjects.value;
      else
        this.directoryError =
          'Directory names could not be loaded. Existing IDs and advanced rules are preserved.';
      const kind = String(this.context.resourceType || ''),
        id = String(this.context.resourceId || '');
      if (kind && id && this.canManage && !this.editing)
        this.editing = {
          rule: {
            ...emptyRule(),
            resource_type: kind,
            resource_selector: { ids: [id] },
          },
        };
    } catch (error) {
      if (generation === this.generation && isCapabilityOff(error)) this.off();
      else if (generation === this.generation)
        this.error =
          error instanceof Error
            ? error.message
            : 'Could not load access rules';
    }
  }
  private async refresh(): Promise<void> {
    const generation = this.generation;
    const rules = await listPolicyRules();
    if (generation !== this.generation) return;
    this.rules = rules;
    if (this.editing?.version !== undefined) {
      const current = rules.find((rule) => rule.id === this.editing?.rule.id);
      if (current) this.editing = { ...this.editing, version: current.version };
      else
        this.error =
          'The edited rule was removed. Your draft is kept; cancel and add it as a new rule if needed.';
    }
  }
  private async saveRule(event: CustomEvent<PolicyRule>): Promise<void> {
    event.stopPropagation();
    if (!this.canManage || this.busy || !this.editing) return;
    if (
      this.editing.version !== undefined &&
      event.detail.id !== this.editing.rule.id
    ) {
      this.error = 'The rule identity cannot change while editing.';
      return;
    }
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      await writePolicyRule(event.detail, this.editing.version);
      if (generation !== this.generation) return;
      this.editing = null;
      await this.refresh();
    } catch (error) {
      if (generation === this.generation)
        this.error = isConflict(error)
          ? 'The rule changed or is managed by a resource access document. Your draft is kept. Reload before retrying, or edit a managed permit on its resource page.'
          : `${error instanceof Error ? error.message : 'Could not save'}. Your draft is kept.`;
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }
  private async removeRule(rule: StoredRule): Promise<void> {
    if (!this.canManage || !rule.editable || rule.inherited || this.busy)
      return;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      await deletePolicyRule(rule);
      if (generation !== this.generation) return;
      await this.refresh();
    } catch (error) {
      if (generation === this.generation)
        this.error = isConflict(error)
          ? 'The rule changed or is a managed local permit. Reload rules or use the resource access editor.'
          : error instanceof Error
            ? error.message
            : 'Could not remove rule';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }
  private chooseMode(
    action: Action,
    mode: 'additive' | 'require_permit'
  ): void {
    this.draftModes = { ...this.draftModes, [action]: mode };
    const previews = { ...this.previews };
    delete previews[action];
    this.previews = previews;
  }
  canSaveMode(action: Action): boolean {
    const preview = this.previews[action];
    return (
      this.canManage &&
      !this.busy &&
      !!preview &&
      preview.mode === (this.draftModes[action] ?? 'additive') &&
      Date.parse(preview.expires_at) > Date.now()
    );
  }
  private async previewMode(action: Action): Promise<void> {
    if (!this.canManage || this.busy) return;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      const value = await previewAccountMode(
        action,
        this.draftModes[action] ?? 'additive'
      );
      if (generation === this.generation)
        this.previews = { ...this.previews, [action]: value };
    } catch (error) {
      if (generation === this.generation)
        this.error =
          error instanceof Error ? error.message : 'Could not preview mode';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }
  async saveMode(action: Action): Promise<void> {
    if (!this.canSaveMode(action)) return;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      await saveAccountMode(this.previews[action]);
      if (generation !== this.generation) return;
      this.panelHost?.session.cache.invalidate(
        '/policies/current',
        '/policies/access-directory',
        '/policies/access-directory.count',
        'home'
      );
      this.modes = await getAccountModes();
      if (generation !== this.generation) return;
      this.draftModes = { ...this.modes };
      this.previews = {};
    } catch (error) {
      if (generation === this.generation) {
        this.previews = {};
        this.error = isConflict(error)
          ? 'Policy or preview changed or expired. Preview again before saving.'
          : error instanceof Error
            ? error.message
            : 'Could not save mode';
      }
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }
  render() {
    if (this.panelHost) return this.renderPanel();
    if (!this.rules)
      return this.error
        ? html`<p class="error" role="alert">${this.error}</p>`
        : nothing;
    return html`<section>
        <h3>Access rules</h3>
        <p>
          Permits are additive policy matches. They do not restrict other
          subjects unless an independent require-permit gate is active. RBAC,
          ancestor requirements and forbids still cap access.
        </p>
        ${!this.canManage ? html`<p>Read-only: policy management permission is required to edit.</p>` : nothing}
        ${this.error ? html`<p class="error" role="alert">${this.error}</p>` : nothing}
        ${this.directoryError ? html`<p class="muted">${this.directoryError}</p>` : nothing}
        <div class="table-scroll">
          <table data-testid="rules">
            <thead>
              <tr>
                <th>Name / provenance</th>
                <th>Effect</th>
                <th>Who</th>
                <th>Actions / target</th>
                <th>Scope</th>
                <th>Controls</th>
              </tr>
            </thead>
            <tbody>
              ${this.rules.map(
                (rule) =>
                  html`<tr data-inherited=${String(rule.inherited)}>
                    <td>
                      ${rule.name}${rule.inherited ? html`<p>Inherited from account ${rule.account_id} (read-only)</p>` : nothing}
                      <details>
                        <summary>Complete selectors and conditions</summary>
                        <pre>
${JSON.stringify(ruleDefinition(rule), null, 2)}</pre>
                      </details>
                    </td>
                    <td>
                      ${rule.effect === 'permit' ? 'Permit (additive)' : 'Forbid (denial ceiling)'}${rule.is_enabled ? '' : ' · disabled'}
                    </td>
                    <td>${describeSubject(rule, this.subjects)}</td>
                    <td>
                      ${rule.actions.join(', ')}
                      <p>
                        ${rule.resource_type || 'Any type'} ·
                        ${rule.resource_selector.ids?.join(', ') || 'Tag target'}
                      </p>
                    </td>
                    <td>${rule.scope}</td>
                    <td>
                      ${this.canManage && rule.editable && !rule.inherited ? html`<div class="actions"><button ?disabled=${this.busy} @click=${() => (this.editing = { rule: ruleDefinition(rule), version: rule.version })}>Edit</button><button ?disabled=${this.busy} @click=${() => this.removeRule(rule)}>Remove</button></div>` : nothing}
                    </td>
                  </tr>`
              )}
            </tbody>
          </table>
        </div>
        ${this.canManage && !this.editing ? html`<button data-testid="add-rule" ?disabled=${this.busy} @click=${() => (this.editing = { rule: emptyRule() })}>Add rule</button>` : nothing}
        ${disclose(
          this.editing,
          (editing) =>
            html`<access-rule-form
              .rule=${editing.rule}
              .subjects=${this.subjects}
              .busy=${this.busy}
              @rule-submit=${this.saveRule}
              @rule-cancel=${(event: Event) => {
                event.stopPropagation();
                this.editing = null;
              }}
            ></access-rule-form>`
        )}
        <div class="actions">
          <button
            data-testid="reload-rules"
            ?disabled=${this.busy}
            @click=${() => this.refresh().catch((error) => (this.error = String(error)))}
          >
            Reload current versions, keep draft</button
          ><a href=${consoleHref('/console/policies?tab=files')}
            >Full policy YAML import/export and diff</a
          >
        </div>
      </section>
      ${this.renderModes()}`;
  }
  private renderModes(): unknown {
    return html`<section>
      <h3>Account-wide mode per action</h3>
      <p>
        These modes apply account-wide. For one resource, use its Access editor.
        Inherited gates cannot be relaxed here. Every mode change requires a
        policy-only preview; runtime context remains unknown.
      </p>
      ${
        this.modes === null
          ? html`<p>Account modes unavailable.</p>`
          : html`<div class="table-scroll">
              <table>
                ${MODE_ACTIONS.map((action) => {
                  const preview = this.previews[action];
                  const draft = this.draftModes[action] ?? 'additive';
                  return html`<tr data-action=${action}>
                    <td>${action}</td>
                    <td>
                      <select
                        aria-label=${`Account mode for ${action}`}
                        .value=${draft}
                        ?disabled=${!this.canManage || this.busy}
                        @change=${(e: Event) => this.chooseMode(action, (e.target as HTMLSelectElement).value as 'additive' | 'require_permit')}
                      >
                        <option value="additive">Additive</option>
                        <option value="require_permit">Require permit</option>
                      </select>
                      ${
                        preview
                          ? html`<div
                              class="preview"
                              data-testid="mode-preview-result"
                            >
                              Policy-only; runtime context
                              unknown.${preview.mode !== draft ? html`<p>An ancestor requires permits. This change cannot relax that ceiling.</p>` : nothing}
                              <p>
                                ${preview.losing_subjects.length} known subjects
                                lose policy access.
                              </p>
                              <ul>
                                ${preview.losing_subjects.map((subject) => html`<li>${subject.kind}: ${subject.id} · ${subject.resources.map((resource) => `${resource.type}:${resource.id}${resource.flow_id ? ` (flow ${resource.flow_id})` : ''}`).join(', ')}</li>`)}
                              </ul>
                            </div>`
                          : nothing
                      }
                    </td>
                    <td>
                      ${this.canManage ? html`<div class="actions"><button data-testid="mode-preview" ?disabled=${this.busy || draft === (this.modes?.[action] ?? 'additive')} @click=${() => this.previewMode(action)}>Preview mode change</button><button data-testid="mode-save" ?disabled=${!this.canSaveMode(action)} @click=${() => this.saveMode(action)}>Save mode</button></div>` : nothing}
                    </td>
                  </tr>`;
                })}
              </table>
            </div>`
      }
    </section>`;
  }
}
declare global {
  interface HTMLElementTagNameMap {
    'access-rules-panel': AccessRulesPanel;
  }
}
