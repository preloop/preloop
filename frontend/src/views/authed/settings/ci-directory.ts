import { pinControl } from '../../../components/pin-view';
import { ciRoute } from '../agent-routes';
import '../../../components/view-header';
import { css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { getCiProjects, getFlowChoices, type FlowChoice } from '../../../api';
import {
  CI_ACTIONS,
  ciAdministration as api,
  completeCiCapabilities,
  type CiAction,
  type CiCapabilities,
  type CiGrant,
  type CiIdentity,
  type CiKey,
  type CiPreview,
  type SharedBinding,
} from '../../../ci-administration-api';
import type { Project } from '../../../types';
import { confirmDialog } from '../../../components/confirm-dialog';
import type { ConsoleRow } from '../../../components/console-windowed-list';
import { focusTitle } from '../../../components/tool-directory';
import { parseUTCDate } from '../../../utils/date';
import { AgentCollection, ciPath, statusChip, when } from '../agent-collection';

interface Identity extends CiIdentity {
  state: string;
  usable: number;
  runner_pool?: string;
  flow_name?: string;
  last_run?: string;
  expiry?: string;
  subscriptions: {
    id: string;
    kind: string;
    event?: string;
    events: string[];
    active: boolean;
  }[];
}
type Mode =
  | 'Add CI identity'
  | 'Issue key'
  | 'Rotate key'
  | 'Narrow grant'
  | 'Add subscription'
  | 'Replace dispatch token'
  | 'Shared review flow'
  | 'Save this secret';
const labels: Record<CiAction, string> = {
  'flow:trigger': 'Start flow',
  'execution:read': 'Read runs',
  'execution:result:read': 'Read results',
  'execution:evidence:read': 'Read evidence',
  'execution:result-export:read': 'Export results',
  'execution:stop': 'Stop runs',
  'execution:review:publish': 'Publish reviews',
  'subscription:create': 'Create subscriptions',
  'subscription:read': 'Read subscriptions',
  'subscription:update': 'Update subscriptions',
  'subscription:delete': 'Delete subscriptions',
  'subscription:secret:rotate': 'Rotate subscription secrets',
};
const actions = (grant: CiGrant): string =>
  grant.actions.map((a) => labels[a]).join(', ');
const input = (e: Event): string => (e.target as HTMLInputElement).value;
const checked = (e: Event): boolean => (e.target as HTMLInputElement).checked;
function triggerStatus(selected?: boolean): string {
  if (selected === true) return 'Automatic trigger selected';
  if (selected === false) return 'Checkout only · automatic reviews paused';
  return 'In checkout · automatic trigger status unknown';
}
const expired = (key: CiKey): boolean =>
  !!key.expires_at && !(parseUTCDate(key.expires_at).getTime() > Date.now());
function expiryLabel(value: string): unknown {
  const at = parseUTCDate(value);
  const days = Math.ceil((at.getTime() - Date.now()) / 86400000);
  return html`<time datetime=${at.toISOString()} title=${at.toLocaleString()}
    >${days <= 0 ? 'Expired' : days === 1 ? 'Within a day' : days <= 31 ? 'In ' + days + ' days' : at.toLocaleDateString()}</time
  >`;
}
const columns = ciRoute.columns;

@customElement('ci-directory')
export class CiDirectory extends AgentCollection<Identity> {
  protected path = ciPath;
  protected defaults = {
    query: '',
    sort: 'name',
    state: '',
    action: '',
    expiry: '',
    identify: '',
  };
  @state() private caps?: CiCapabilities;
  @state() private failed = false;
  @state() private mode?: Mode;
  @state() private row?: Identity;
  @state() private busy = false;
  @state() private error = '';
  @state() private name = '';
  @state() private project = '';
  @state() private flow = '';
  @state() private allowed: CiAction[] = [];
  @state() private issue = false;
  @state() private lifetime = '';
  @state() private preview?: CiPreview;
  @state() private secret = '';
  @state() private projects: Project[] = [];
  @state() private flows: FlowChoice[] = [];
  @state() private scope?: SharedBinding;
  @state() private admitted: string[] = [];
  @state() private confirmedScope = '';
  @state() private anchor = '';
  @state() private dispatch = false;
  @state() private url = '';
  @state() private eventType = 'preloop-review-completed';
  @state() private description = '';
  private key?: CiKey;
  private hook = '';
  private generation = 0;
  private trigger?: HTMLElement;
  static styles = [
    ...AgentCollection.styles,
    css`
      .loading-action {
        width: 7rem;
      }
      fieldset {
        margin: 0;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(13rem, 100%), 1fr));
        gap: var(--sl-spacing-x-small);
      }
      .fields label {
        display: grid;
        gap: var(--sl-spacing-x-small);
        min-width: 0;
      }
      .fields label:has(input[type='checkbox']) {
        display: flex;
        align-items: center;
      }
      input,
      select {
        font: inherit;
        min-width: 0;
        max-width: 100%;
        border: 1px solid var(--console-hairline);
        background: var(--console-surface);
        color: inherit;
        min-height: var(--target);
        padding-inline: var(--sl-spacing-small);
        border-radius: var(--sl-border-radius-medium);
      }
      input[type='checkbox'] {
        margin: 0;
        accent-color: var(--console-action);
      }
      code {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        user-select: all;
      }
      p {
        margin: 0;
        line-height: 1.55;
      }
    `,
  ];
  protected get readable(): boolean {
    return !!this.caps?.can_view && completeCiCapabilities(this.caps);
  }
  private get manage(): boolean {
    return this.readable && this.caps?.can_manage === true;
  }
  protected startScope(): void {
    void this.authorize();
  }
  protected updated(): void {
    super.updated();
    if (
      this.live &&
      this.manage &&
      !this.mode &&
      new URL(location.href).searchParams.get('dialog') === 'create'
    )
      void this.open('Add CI identity');
  }
  protected resetDraft(): void {
    ++this.generation;
    const secret = this.renderRoot?.querySelector('[data-secret]');
    if (secret) secret.textContent = '';
    this.renderRoot
      ?.querySelectorAll<HTMLInputElement>('input[type=password]')
      .forEach((field) => (field.value = ''));
    this.mode = this.row = this.preview = this.scope = this.key = undefined;
    this.secret =
      this.name =
      this.project =
      this.flow =
      this.lifetime =
      this.error =
      this.url =
      this.anchor =
      this.hook =
      this.description =
        '';
    this.issue = this.busy = this.dispatch = false;
    this.allowed = [];
    this.admitted = [];
    this.confirmedScope = '';
    this.projects = [];
    this.flows = [];
    this.eventType = 'preloop-review-completed';
  }
  private close = (): void => {
    const url = new URL(location.href);
    if (url.searchParams.get('dialog') === 'create') {
      url.searchParams.delete('dialog');
      history.replaceState(history.state, '', url);
    }
    this.resetDraft();
    this.trigger?.focus();
  };
  private current(ticket: number): boolean {
    return this.live && this.generation === ticket;
  }
  private async authorize(): Promise<void> {
    this.failed = false;
    this.resetDraft();
    this.caps = undefined;
    const ticket = this.generation;
    try {
      const caps = await api.capabilities();
      if (this.current(ticket)) this.caps = caps;
    } catch {
      if (this.current(ticket)) this.failed = true;
    }
  }
  private async run(work: (ticket: number) => Promise<void>): Promise<void> {
    if (!this.manage || this.busy || !this.live || this.secret) return;
    const ticket = this.generation;
    this.busy = true;
    this.error = '';
    try {
      const caps = await api.capabilities();
      if (!this.current(ticket)) return;
      this.caps = caps;
      if (!this.manage) {
        this.close();
        return;
      }
      await work(ticket);
    } catch {
      if (!this.current(ticket)) return;
      this.preview = undefined;
      if (this.mode === 'Shared review flow') {
        this.setScope('');
        this.error =
          'Could not confirm the current repositories. Select the flow again to review the latest revision.';
      } else {
        this.error =
          'Could not confirm the change. Check the current binding, permissions and expiry before trying again.';
      }
      this.refresh();
    } finally {
      if (this.current(ticket)) this.busy = false;
    }
  }
  private async open(
    mode: Mode,
    row?: Identity,
    key?: CiKey,
    hook = ''
  ): Promise<void> {
    if (!this.manage || this.busy) return;
    this.trigger = (this.renderRoot as ShadowRoot).activeElement as HTMLElement;
    this.resetDraft();
    this.mode = mode;
    this.row = row;
    this.key = key;
    this.hook = hook;
    this.name = row?.name || '';
    this.flow = row?.grant.flow_id || '';
    this.project = row?.grant.project_id || '';
    this.allowed = [...(row?.grant.actions || [])];
    this.anchor = row?.keys[0]?.id || '';
    void focusTitle(this);
    if (mode === 'Add CI identity' || mode === 'Shared review flow')
      await this.loadChoices();
    if (mode === 'Issue key' || mode === 'Rotate key') await this.check();
  }
  private async loadChoices(): Promise<void> {
    const ticket = this.generation;
    this.busy = true;
    this.error = '';
    try {
      const [projects, flows] = await Promise.all([
        getCiProjects(),
        getFlowChoices('ci'),
      ]);
      if (!this.current(ticket)) return;
      this.projects = projects;
      this.flows = flows;
    } catch {
      if (this.current(ticket))
        this.error = 'Could not load projects and flows.';
    } finally {
      if (this.current(ticket)) this.busy = false;
    }
  }
  private get grant(): CiGrant {
    return {
      version: 1,
      project_id: this.project,
      flow_id: this.flow,
      actions: [...this.allowed],
    };
  }
  private get ready(): boolean {
    return (
      !!this.name.trim() &&
      !!this.project &&
      !!this.flow &&
      !!this.allowed.length
    );
  }
  private async check(): Promise<void> {
    if (!this.ready) return;
    const grant = this.grant;
    await this.run(async (ticket) => {
      const preview = await api.preview(grant);
      if (
        this.current(ticket) &&
        JSON.stringify(grant) === JSON.stringify(this.grant)
      )
        this.preview = preview;
    });
  }
  private disclose(secret: string, ticket: number): void {
    if (!this.current(ticket)) return;
    this.mode = 'Save this secret';
    this.secret = secret;
    this.refresh();
    void focusTitle(this);
  }
  private async save(): Promise<void> {
    const grant = this.grant,
      preview = this.preview,
      mode = this.mode;
    if (
      !this.ready ||
      !preview ||
      JSON.stringify(grant) !== JSON.stringify(preview.grant)
    )
      return;
    const date = this.lifetime ? new Date(this.lifetime) : undefined;
    if (date && !(date.getTime() > Date.now())) {
      this.error = 'Choose a future expiry.';
      return;
    }
    const expires = date?.toISOString();
    await this.run(async (ticket) => {
      const current = await api.preview(grant);
      if (!this.current(ticket)) return;
      if (
        JSON.stringify(grant) !== JSON.stringify(this.grant) ||
        JSON.stringify(current) !== JSON.stringify(preview)
      ) {
        this.preview = undefined;
        this.error = 'The repository or flow changed. Check the binding again.';
        return;
      }
      if (mode === 'Add CI identity') {
        if (!this.issue) {
          await api.bind(this.name.trim(), grant);
          if (this.current(ticket)) {
            this.notice =
              'Identity saved without a key. Issue a key when the build is ready.';
            this.refresh();
            this.close();
          }
          return;
        }
        this.disclose(
          (await api.create(this.name.trim(), grant, expires)).token,
          ticket
        );
      } else if (this.row) {
        if (mode === 'Rotate key' && this.key) {
          if (expired(this.key)) throw Error('Expired');
          this.disclose(
            (await api.rotate(this.row.id, this.key.id, expires)).token,
            ticket
          );
        } else if (mode === 'Issue key')
          this.disclose((await api.issue(this.row.id, expires)).token, ticket);
        else if (mode === 'Narrow grant') {
          await api.change(this.row.id, { grant });
          if (this.current(ticket)) {
            this.refresh();
            this.close();
          }
        }
      }
    });
  }
  private async confirmAction(
    r: Identity,
    op: 'retire' | 'toggle' | 'revoke',
    key?: CiKey
  ): Promise<void> {
    const verb =
      op === 'retire'
        ? 'Retire identity'
        : op === 'revoke'
          ? 'Revoke key'
          : r.is_active
            ? 'Pause identity'
            : 'Resume identity';
    const detail =
      op === 'retire'
        ? 'All dependent keys stop permanently. History is kept.'
        : op === 'revoke'
          ? 'Builds using this key lose access immediately.'
          : r.is_active
            ? 'Builds cannot use this identity while paused.'
            : 'Active keys can use this binding again.';
    if (
      !(await confirmDialog({
        title: verb,
        message: r.name + ' · ' + r.repository_slug,
        detail,
        confirmLabel: verb,
        variant: op === 'toggle' ? 'primary' : 'danger',
      }))
    )
      return;
    await this.run(async (ticket) => {
      if (op === 'retire') await api.retire(r.id);
      else if (op === 'revoke' && key) await api.revoke(r.id, key.id);
      else await api.change(r.id, { enabled: !r.is_active });
      if (this.current(ticket)) this.refresh();
    });
  }
  private setScope(flow: string, scope?: SharedBinding): void {
    if (
      scope &&
      (scope.flow_id !== flow ||
        !Number.isSafeInteger(scope.revision) ||
        scope.revision < 1)
    )
      throw new Error('Invalid shared flow revision');
    this.flow = flow;
    this.scope = scope;
    this.confirmedScope = '';
    this.admitted = scope
      ? scope.projects
          .filter((p) => p.trigger_selected === true)
          .map((p) => p.project_id)
      : [];
  }
  private async loadScope(flow: string): Promise<void> {
    this.setScope(flow);
    if (!flow) return;
    await this.run(async (ticket) => {
      const scope = await api.shared(flow);
      if (this.current(ticket) && flow === this.flow)
        this.setScope(flow, scope);
    });
  }
  private get scopeConfirmation(): string {
    return this.scope?.projects.some((p) => p.trigger_selected !== true)
      ? JSON.stringify([this.scope, this.admitted])
      : '';
  }
  private get canSaveScope(): boolean {
    return (
      this.scope?.read_only === true &&
      this.scope.flow_id === this.flow &&
      this.admitted.length > 0 &&
      this.confirmedScope === this.scopeConfirmation
    );
  }
  private async saveScope(): Promise<void> {
    const scope = this.scope;
    const admitted = this.admitted;
    if (!scope || !this.canSaveScope) return;
    await this.run(async (ticket) => {
      // Binding counts can change independently of the flow revision.
      const current = await api.shared(scope.flow_id);
      if (
        !this.current(ticket) ||
        scope !== this.scope ||
        admitted !== this.admitted ||
        !this.canSaveScope
      )
        return;
      if (JSON.stringify(current) !== JSON.stringify(scope)) {
        this.setScope(scope.flow_id, current);
        this.error =
          'The flow or its bindings changed. Review the current repositories again.';
        return;
      }
      await api.share(scope.flow_id, admitted, scope.revision);
      if (this.current(ticket)) {
        this.refresh();
        this.close();
      }
    });
  }
  private async subscribe(): Promise<void> {
    const r = this.row;
    if (!r) return;
    const token =
      this.renderRoot.querySelector<HTMLInputElement>('[type=password]');
    const value = token?.value || '';
    if (token) token.value = '';
    if ((this.hook || this.dispatch) && !value) {
      this.error = 'Enter a repository dispatch token.';
      return;
    }
    if (!this.hook && !this.dispatch && !this.url.startsWith('https://')) {
      this.error = 'Enter an HTTPS callback URL.';
      return;
    }
    await this.run(async (ticket) => {
      if (this.hook) {
        await api.replace(r.id, this.hook, value);
        if (this.current(ticket)) {
          this.notice = 'Dispatch token replaced.';
          this.close();
        }
      } else {
        const issued = this.dispatch
          ? await api.dispatch(
              r.id,
              this.anchor,
              this.eventType,
              value,
              this.description
            )
          : await api.subscribe(r.id, this.anchor, this.url, this.description);
        this.disclose(issued.secret, ticket);
      }
    });
  }
  private subscriptions(r: Identity): unknown {
    return html`<p>
        ${r.repository_slug} ·
        ${this.hook ? 'The previous dispatch token will stop working.' : 'Only completed runs of this binding will send an event. Completion does not confirm publication.'}
      </p>
      ${
        !this.hook
          ? html` <label
                >Key audit anchor<select
                  @change=${(e: Event) => (this.anchor = input(e))}
                >
                  ${r.keys.map((k) => html`<option value=${k.id}>${k.id} ${!k.is_active ? '(revoked)' : ''}</option>`)}
                </select></label
              >
              ${r.tracker_type === 'github' ? html`<label><input type="checkbox" @change=${() => (this.dispatch = !this.dispatch)} />Dispatch to the bound GitHub repository</label>` : nothing}
              ${
                this.dispatch
                  ? html`<label
                      >Event type<input
                        .value=${this.eventType}
                        @input=${(e: Event) => (this.eventType = input(e))}
                    /></label>`
                  : html`<label
                      >Callback URL<input
                        type="url"
                        .value=${this.url}
                        @input=${(e: Event) => (this.url = input(e))}
                    /></label>`
              }
              <label
                >Description<input
                  maxlength="255"
                  @input=${(e: Event) => (this.description = input(e))}
              /></label>`
          : nothing
      }
      ${this.hook || this.dispatch ? html`<label>Dispatch token<input autocomplete="off" type="password" /></label><small>Use a dedicated token limited to this repository.</small>` : nothing}`;
  }
  private shared(): unknown {
    const scope = this.scope;
    const confirmation = this.scopeConfirmation;
    const existing = new Map(scope?.projects.map((p) => [p.project_id, p]));
    const choices = new Map(this.projects.map((p) => [p.id, p.name]));
    // Checkout can still include projects missing from the current picker.
    for (const [id, project] of existing) {
      choices.set(
        id,
        project.repository_slug || choices.get(id) || project.name || id
      );
    }
    return html`<label
        >Read-only review flow<select
          .value=${this.flow}
          @change=${(e: Event) => this.loadScope(input(e))}
        >
          <option value="">Choose a flow</option>
          ${this.flows.map((f) => html`<option value=${f.id}>${f.name}</option>`)}
        </select></label
      >
      ${
        !scope
          ? nothing
          : scope.read_only !== true
            ? html`<p role="alert">Choose a read-only review flow.</p>`
            : html`<p>
                  Saving replaces both the checkout and automatic trigger lists
                  with the checked projects. Leaving a project unchecked removes
                  it from checkout and stops its bindings on their next request.
                  Each new identity needs a separate grant.
                </p>
                <fieldset>
                  <legend>Approved repositories</legend>
                  ${Array.from(choices, ([id, name]) => {
                    const project = existing.get(id);
                    return html`<label
                      ><input
                        type="checkbox"
                        .checked=${this.admitted.includes(id)}
                        @change=${(e: Event) => {
                          this.confirmedScope = '';
                          this.admitted = checked(e)
                            ? [...this.admitted, id]
                            : this.admitted.filter((item) => item !== id);
                        }}
                      />${name}
                      ${
                        project
                          ? ` · ${project.identities} ${project.identities === 1 ? 'identity' : 'identities'} · ${triggerStatus(project.trigger_selected)}`
                          : nothing
                      }</label
                    >`;
                  })}
                </fieldset>
                ${
                  confirmation
                    ? html`<p role="alert">
                          Shared CI needs matching lists. A mismatch can block
                          bindings for every project. Including projects with
                          paused or unknown triggers can restart automatic
                          reviews.
                        </p>
                        <label>
                          <input
                            type="checkbox"
                            .checked=${this.confirmedScope === confirmation}
                            @change=${(e: Event) => {
                              this.confirmedScope = checked(e)
                                ? confirmation
                                : '';
                            }}
                          />
                          I confirm replacing both lists for ${scope.name} at
                          revision ${scope.revision}.
                        </label>`
                    : nothing
                }`
      }`;
  }
  private form(): unknown {
    const create = this.mode === 'Add CI identity';
    const choices = this.flows.filter((f) =>
      f.ci_project_ids?.includes(this.project)
    );
    return html`${
      create
        ? html`<label
              >Name<input
                maxlength="100"
                .value=${this.name}
                @input=${(e: Event) => {
                  this.name = input(e);
                  this.preview = undefined;
                }}
            /></label>
            <label
              >Repository<select
                @change=${(e: Event) => {
                  this.project = input(e);
                  this.flow = '';
                  this.preview = undefined;
                }}
              >
                <option value="">Choose a project</option>
                ${this.projects.map((p) => html`<option value=${p.id}>${p.name}</option>`)}
              </select></label
            >
            <label
              >Flow<select
                @change=${(e: Event) => {
                  this.flow = input(e);
                  this.preview = undefined;
                }}
              >
                <option value="" ?selected=${!this.flow}>Choose a flow</option>
                ${choices.map((f) => html`<option value=${f.id}>${f.name}${f.shared ? ' · Shared review' : ''}</option>`)}
              </select></label
            >
            ${this.project && !choices.length ? html`<small>Choose a project with an eligible hosted or private review flow.</small>` : nothing}`
        : html`<strong
            >${this.row?.name} · ${this.row?.repository_slug}</strong
          >`
    }
    ${
      create || this.mode === 'Narrow grant'
        ? html`<fieldset>
            <legend>Allowed actions</legend>
            ${(this.row?.grant.actions || CI_ACTIONS).map(
              (a) =>
                html`<label
                  ><input
                    type="checkbox"
                    .checked=${this.allowed.includes(a)}
                    @change=${() => {
                      this.preview = undefined;
                      this.allowed = this.allowed.includes(a)
                        ? this.allowed.filter((k) => k !== a)
                        : [...this.allowed, a];
                    }}
                  />${labels[a]}</label
                >`
            )}
          </fieldset>`
        : nothing
    }
    ${
      create
        ? html`<label
            ><input
              type="checkbox"
              @change=${() => {
                this.issue = !this.issue;
                this.lifetime = '';
                this.preview = undefined;
              }}
            />Issue an initial key</label
          >`
        : nothing
    }
    ${this.issue || this.mode === 'Issue key' || this.mode === 'Rotate key' ? html`<label>Key expires at (local time)<input type="datetime-local" .value=${this.lifetime} @input=${(e: Event) => (this.lifetime = input(e))} /></label><small>Leave blank for no expiry. ${this.key ? 'The old key stops at rotation.' : ''}</small>` : nothing}
    ${
      this.preview
        ? html`<div class="surface">
            <strong>What this allows</strong>
            <p>
              ${this.name} · ${this.preview.repository_slug} ·
              ${this.preview.flow_name || this.flows.find((f) => f.id === this.flow)?.name || this.row?.flow_name || 'Selected flow'}
              ·
              ${this.preview.runner_pool === 'server' ? 'Hosted flow' : 'Private pool ' + this.preview.runner_pool}
              ·
              ${this.preview.binding_mode === 'shared' ? 'Shared review' : 'Dedicated flow'}
            </p>
            <p>
              ${actions(this.grant)}. Other repositories and identities’ runs
              are outside this binding.
            </p>
          </div>`
        : nothing
    }`;
  }
  private dialog(mode: Mode): unknown {
    const subscribe =
      mode === 'Add subscription' || mode === 'Replace dispatch token';
    const shared = mode === 'Shared review flow';
    const action = subscribe
      ? () => this.subscribe()
      : shared
        ? () => this.saveScope()
        : this.preview
          ? () => this.save()
          : () => this.check();
    return html`<sl-dialog label=${mode} open @sl-request-close=${this.close}>
      <div class="fields" ?inert=${this.busy}>
        ${
          this.secret
            ? html`<p>
                  Shown once. Save in a protected secret store. Check the next
                  run to verify this binding.
                </p>
                <code data-secret>${this.secret}</code
                ><sl-button
                  size="small"
                  @click=${async () => {
                    try {
                      await navigator.clipboard.writeText(this.secret);
                    } catch {
                      this.error =
                        'Copy failed. Select and copy the value manually.';
                    }
                  }}
                  >Copy secret</sl-button
                >`
            : shared
              ? this.shared()
              : subscribe
                ? this.subscriptions(this.row!)
                : this.form()
        }
        ${this.error ? html`<p role="alert">${this.error} ${!this.flows.length && (mode === 'Add CI identity' || shared) ? html`<sl-button size="small" @click=${this.loadChoices}>Retry</sl-button>` : nothing}</p>` : nothing}
      </div>
      ${!this.secret ? html`<sl-button size="small" slot="footer" @click=${this.close}>Cancel</sl-button>` : nothing}
      <sl-button
        size="small"
        slot="footer"
        variant="primary"
        ?loading=${this.busy}
        ?disabled=${this.busy || (!this.secret && (shared ? !this.canSaveScope : !subscribe && !this.ready))}
        @click=${this.secret ? this.close : action}
        >${this.secret ? 'Close and forget secret' : shared ? 'Save repositories' : this.preview && mode === 'Add CI identity' && this.issue ? 'Create identity and key' : subscribe || this.preview ? mode : 'Preview binding'}</sl-button
      >
    </sl-dialog>`;
  }
  private present = (r: Identity): ConsoleRow => {
    const can = this.manage && !r.retired;
    const href = '/console/agents/connections/ci?identify=' + r.id;
    return {
      id: r.id,
      name: r.name,
      href,
      facts: [
        statusChip(r.state),
        r.repository_slug,
        r.grant.actions.length > 1
          ? r.grant.actions.length + ' actions'
          : actions(r.grant),
        r.flow_name || 'Unavailable',
        r.expiry
          ? expiryLabel(r.expiry)
          : r.state === 'expired'
            ? 'Expired'
            : r.usable
              ? 'No expiry'
              : '—',
      ],
      actions: html`<section>
        <span class="full"
          >${r.repository_slug} · ${r.tracker_type} ·
          ${r.binding_mode === 'shared' ? 'Shared review, this repository only' : 'Dedicated flow'}
          ·
          ${r.runner_pool === 'server' ? 'Hosted' : r.runner_pool ? 'Private pool ' + r.runner_pool : 'Runner unavailable'}</span
        >
        <details class="full">
          <summary>Binding identifiers</summary>
          Identity ${r.id} · Project ${r.grant.project_id} · Flow
          ${r.grant.flow_id}
        </details>
        <span class="full">${actions(r.grant)}</span>
        ${r.flow_name ? html`<a href=${'/console/flows/' + r.grant.flow_id}>${r.flow_name}</a>` : nothing}
        ${r.last_run ? html`<a href=${'/console/runs/' + r.last_run}>Last run</a>` : nothing}
        ${
          can
            ? html`<sl-button
                  size="small"
                  @click=${() => this.confirmAction(r, 'toggle')}
                  >${r.is_active ? 'Pause' : 'Resume'}</sl-button
                >
                <sl-button
                  size="small"
                  @click=${() => this.open('Narrow grant', r)}
                  >Narrow grant</sl-button
                >
                ${
                  r.is_active
                    ? html`<sl-button
                          size="small"
                          @click=${() => this.open('Issue key', r)}
                          >Issue key</sl-button
                        >
                        ${r.keys.length && r.grant.actions.includes('subscription:create') ? html`<sl-button size="small" @click=${() => this.open('Add subscription', r)}>Add subscription</sl-button>` : nothing}`
                    : nothing
                }`
            : nothing
        }
        ${r.keys.map(
          (k) =>
            html`<span class="full"
                >Key ${k.id} ·
                ${!k.is_active ? 'Revoked' : expired(k) ? 'Expired' : 'Active'}
                ·
                ${k.expires_at ? 'Expiry ' + parseUTCDate(k.expires_at).toLocaleString() : 'No expiry'}
                · Last used ${when(k.last_used_at)} ·
                ${k.actions.map((a) => labels[a]).join(', ')}</span
              >
              ${can && k.is_active ? html`${!expired(k) && r.is_active ? html`<sl-button size="small" @click=${() => this.open('Rotate key', r, k)}>Rotate key</sl-button>` : nothing}<sl-button class="danger" variant="danger" outline size="small" @click=${() => this.confirmAction(r, 'revoke', k)}>Revoke key</sl-button>` : nothing}`
        )}
        ${r.subscriptions.map(
          (s) =>
            html`<span class="full"
                >${s.active ? 'Active' : 'Paused'} ·
                ${s.event || s.events.join(', ')} · ${s.id}</span
              >
              ${can && s.kind === 'github_dispatch' ? html`<sl-button size="small" @click=${() => this.open('Replace dispatch token', r, undefined, s.id)}>Replace dispatch token</sl-button>` : nothing}`
        )}
        ${can ? html`<sl-button class="danger" variant="danger" outline size="small" @click=${() => this.confirmAction(r, 'retire')}>Retire identity</sl-button>` : nothing}
      </section>`,
    };
  };
  render(): unknown {
    if (!this.live) return this.unavailable;
    return html`<div class="page">
      <view-header
        directory
        headerText="CI identities"
        width="extra-wide"
        description=${ciRoute.state}
      >
        <div slot="main-column" class="actions">
          <sl-dropdown hoist placement="bottom-end"
            ><sl-button slot="trigger" size="small" caret>More</sl-button>
            <sl-menu
              @sl-select=${(e: CustomEvent) => (e.detail.item.value === 'share' ? this.open('Shared review flow') : this.authorize())}
            >
              <sl-menu-item value="refresh">Refresh permissions</sl-menu-item
              >${this.manage ? html`<sl-menu-item value="share">Shared review flow</sl-menu-item>` : nothing}
            </sl-menu></sl-dropdown
          >
          ${this.manage ? html`<sl-button variant="primary" size="small" @click=${() => this.open('Add CI identity')}>Add CI identity</sl-button>` : !this.caps && !this.failed ? html`<sl-skeleton class="loading-action" effect="none"></sl-skeleton>` : nothing}
        </div>
      </view-header>
      ${
        this.failed
          ? html`<p role="alert">
              Could not check CI permissions.
              <sl-button size="small" @click=${this.authorize}>Retry</sl-button>
            </p>`
          : !this.caps
            ? html`<div class="bar page-bar" inert>
                  <sl-input
                    disabled
                    size="small"
                    aria-label="Search identity or repository"
                  ></sl-input
                  >${[1, 2, 3].map(() => html`<sl-select disabled size="small" aria-label="Loading filters"></sl-select>`)}<span
                    class="count"
                    data-skeleton-count
                    ><sl-skeleton effect="none"></sl-skeleton
                  ></span>
                </div>
                <tool-directory-list
                  label="CI identities"
                  .columns=${columns}
                  loading
                ></tool-directory-list>`
            : !this.readable
              ? html`<p>
                  CI identities are unavailable or outside your access.
                  <a href="/console">Return Home</a>
                </p>`
              : html`${!this.manage ? html`<small>View only. An account admin can manage CI identities.</small>` : nothing}
                  <div class="bar page-bar">
                    ${this.search(ciRoute.filters[0])}${this.pick(
                      'state',
                      'All states',
                      [
                        ['active', 'Active'],
                        ['paused', 'Paused'],
                        ['no_key', 'No key'],
                        ['expired', 'Expired'],
                        ['retired', 'Retired'],
                      ]
                    )}
                    ${this.pick(
                      'action',
                      'All actions',
                      CI_ACTIONS.map((a) => [a, labels[a]])
                    )}${this.pick('expiry', 'Key expiry', [
                      ['soon', 'Next 30 days'],
                      ['expired', 'Expired'],
                      ['none', 'No future expiry'],
                    ])}${pinControl('ci', { ...this.filters, query: undefined })}
                    ${this.count('identities', 'identity')}
                  </div>
                  ${this.error && !this.mode ? html`<p role="alert">${this.error}</p>` : nothing}
                  ${this.notice ? html`<p role="status">${this.notice}</p>` : nothing}
                  ${this.directory?.render('CI identities', columns, (r) => this.present(r), this.sort, this.empty(this.manage ? 'No CI identities yet. Add a CI identity to let a build start a specific flow.' : 'No visible CI identities.'))}`
      }
      ${this.manage && this.mode ? this.dialog(this.mode) : nothing}
    </div>`;
  }
}
