import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import {
  getFlowRepositoryProject,
  getTrackers,
  saveRepositoryBinding,
} from '../api';
import type { FlowChoice } from '../flow-creation-api';
import { hasPermission } from '../permissions';
import { currentConsoleSession } from '../console-session';
import type { Project, RepositoryBinding } from '../types';
import { confirmDialog } from './confirm-dialog';
import './flow-choice-list';

interface CodeTracker {
  id: string;
  name: string;
  hosts_repositories?: boolean;
  is_active?: boolean;
}

/**
 * Whether this person can list repositories and save the choice. Every place
 * that shows the picker uses this one rule.
 */
export function canBindRepository(): boolean {
  const permissions = currentConsoleSession()?.permissions;
  return ['edit_projects', 'create_flows'].every((right) =>
    hasPermission(permissions, right)
  );
}

/** The repository a run uses, or undefined when several have no default. */
export function boundRepository(
  bindings: RepositoryBinding[]
): RepositoryBinding | undefined {
  return bindings.length === 1
    ? bindings[0]
    : bindings.find((binding) => binding.default);
}

/**
 * Choose the code repository that flows on one Jira project work on.
 *
 * Saves to the project straight away through an endpoint that changes only the
 * binding, so the project's other settings are never sent or replaced.
 */
@customElement('jira-repository-binding')
export class JiraRepositoryBinding extends LitElement {
  @property({ attribute: 'project-id' }) projectId = '';

  @state() private project?: Project;
  @state() private trackers: CodeTracker[] = [];
  @state() private failed = false;
  @state() private editing = false;
  @state() private saving = false;
  @state() private saved = false;
  @state() private error = '';
  @state() private tracker = '';
  @state() private repository = '';
  @state() private selectedId = '';
  @state() private branch = '';
  private lifetime = new AbortController();

  static styles = css`
    :host {
      display: block;
      min-width: 0;
      padding-block: var(--sl-spacing-small);
      border-top: 1px solid var(--console-hairline, var(--sl-color-neutral-200));
      font-size: var(--console-text-body, 14px);
      overflow-wrap: anywhere;
    }
    .row,
    .actions {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: var(--sl-spacing-small);
    }
    .row {
      justify-content: space-between;
    }
    .editor {
      display: grid;
      gap: var(--sl-spacing-medium);
      margin-top: var(--sl-spacing-small);
    }
    strong {
      font-weight: 600;
    }
    p {
      margin: 0;
    }
    p,
    .meta {
      color: var(--console-meta-color, var(--sl-color-neutral-600));
      font-size: var(--console-text-meta, 13px);
      line-height: 1.5;
    }
    [role='alert'] {
      color: var(--sl-color-danger-700);
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-button {
        --sl-input-height-small: 44px;
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    this.lifetime = new AbortController();
    if (this.hasUpdated) void this.load();
  }

  disconnectedCallback(): void {
    this.lifetime.abort();
    super.disconnectedCallback();
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('projectId')) {
      this.project = undefined;
      this.editing = this.saved = false;
      void this.load();
    }
  }

  private get bindings(): RepositoryBinding[] {
    return this.project?.settings?.repository_bindings ?? [];
  }

  private async load(): Promise<void> {
    const id = this.projectId;
    const { signal } = this.lifetime;
    if (!id) return;
    this.failed = false;
    try {
      const [project, trackers] = await Promise.all([
        getFlowRepositoryProject(id),
        getTrackers(),
      ]);
      if (signal.aborted || id !== this.projectId) return;
      this.project = project;
      this.trackers = (trackers as CodeTracker[]).filter(
        (row) => row.hosts_repositories === true && row.is_active !== false
      );
    } catch {
      if (!signal.aborted && id === this.projectId) this.failed = true;
    }
  }

  private edit(): void {
    const current = boundRepository(this.bindings);
    this.tracker = this.trackers.some((row) => row.id === current?.tracker_id)
      ? current!.tracker_id
      : (this.trackers[0]?.id ?? '');
    this.repository =
      current?.tracker_id === this.tracker ? current.repository : '';
    this.selectedId = '';
    this.branch = current?.base_branch ?? '';
    this.error = '';
    this.saved = false;
    this.editing = true;
  }

  private pick(row: FlowChoice): void {
    this.repository = row.name;
    this.selectedId = row.id;
    this.error = '';
  }

  /** One entry is replaced. Of several, the pick becomes the default. */
  private get next(): RepositoryBinding[] {
    const pick: RepositoryBinding = {
      tracker_id: this.tracker,
      repository: this.repository,
      base_branch: this.branch.trim() || null,
    };
    if (this.bindings.length < 2) return [pick];
    const others = this.bindings.filter(
      (row) =>
        row.tracker_id !== pick.tracker_id ||
        row.repository.toLowerCase() !== pick.repository.toLowerCase()
    );
    return [
      { ...pick, default: true },
      ...others.map((row) => ({ ...row, default: false })),
    ];
  }

  private async store(bindings: RepositoryBinding[]): Promise<void> {
    if (this.saving) return;
    const id = this.projectId;
    const { signal } = this.lifetime;
    this.saving = true;
    this.error = '';
    try {
      const project = await saveRepositoryBinding(id, bindings);
      if (signal.aborted || id !== this.projectId) return;
      this.project = project;
      this.editing = false;
      this.saved = true;
      this.dispatchEvent(
        new CustomEvent('repository-bound', {
          detail: { project },
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      if (signal.aborted || id !== this.projectId) return;
      this.error =
        error instanceof Error ? error.message : 'Could not save. Try again.';
    } finally {
      this.saving = false;
    }
  }

  private async unbind(): Promise<void> {
    const { signal } = this.lifetime;
    const confirmed = await confirmDialog({
      signal,
      title: 'Remove repository',
      message: `Stop using a repository for ${this.project?.name}?`,
      detail: 'Flows on this Jira project will have no repository to work on.',
      confirmLabel: 'Remove repository',
      variant: 'danger',
    });
    if (confirmed && !signal.aborted) await this.store([]);
  }

  private renderEditor(): unknown {
    return html`<div class="editor">
      ${
        this.trackers.length > 1
          ? html`<sl-select
              size="small"
              label="Code tracker"
              .value=${this.tracker}
              @sl-change=${(event: Event) => {
                this.tracker = (event.target as HTMLSelectElement).value;
                this.repository = this.selectedId = '';
              }}
            >
              ${this.trackers.map((row) => html`<sl-option value=${row.id}>${row.name}</sl-option>`)}
            </sl-select>`
          : nothing
      }
      <flow-choice-list
        kind="project"
        .tracker=${this.tracker}
        .selected=${this.selectedId ? [this.selectedId] : []}
        @choice=${(event: CustomEvent<FlowChoice>) => this.pick(event.detail)}
        @choices-loaded=${(event: CustomEvent<{ rows: FlowChoice[] }>) => {
          this.selectedId ||=
            event.detail.rows.find(
              (row) => row.name.toLowerCase() === this.repository.toLowerCase()
            )?.id ?? '';
        }}
      ></flow-choice-list>
      <sl-input
        size="small"
        label="Base branch (optional)"
        help-text="Pull requests target this branch. Leave blank to use the flow’s branch or the repository default."
        maxlength="255"
        .value=${this.branch}
        @sl-input=${(event: Event) => (this.branch = (event.target as HTMLInputElement).value)}
      ></sl-input>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <div class="actions">
        <sl-button
          size="small"
          variant="primary"
          data-save
          ?loading=${this.saving}
          ?disabled=${!this.repository || this.saving}
          @click=${() => this.store(this.next)}
          >Save repository</sl-button
        >
        <sl-button
          size="small"
          ?disabled=${this.saving}
          @click=${() => (this.editing = false)}
          >Cancel</sl-button
        >
        ${
          this.bindings.length === 1
            ? html`<sl-button
                size="small"
                variant="text"
                data-remove
                ?disabled=${this.saving}
                @click=${() => this.unbind()}
                >Remove repository</sl-button
              >`
            : nothing
        }
      </div>
    </div>`;
  }

  render(): unknown {
    if (this.failed)
      return html`<p role="alert">
        Could not load the repository.
        <sl-button size="small" @click=${() => this.load()}>Retry</sl-button>
      </p>`;
    if (!this.project)
      return html`<p aria-busy="true">Loading the repository…</p>`;
    const current = boundRepository(this.bindings);
    const others = this.bindings.length - 1;
    const host = this.trackers.find((row) => row.id === current?.tracker_id);
    return html`
      <div class="row">
        <div>
          <strong>${this.project.name}</strong>
          <div class="meta" data-current>
            ${
              current
                ? html`${current.repository}${host ? ` · ${host.name}` : ''}${current.base_branch ? ` · ${current.base_branch}` : ''}${others > 0 ? ` · ${others} more, not the default` : ''}`
                : this.bindings.length
                  ? 'Several repositories and no default. Choose one.'
                  : 'No repository. Runs cannot open a pull request.'
            }
          </div>
        </div>
        ${
          this.editing
            ? nothing
            : this.trackers.length
              ? html`<sl-button size="small" data-edit @click=${this.edit}
                  >${current ? 'Change' : 'Choose repository'}</sl-button
                >`
              : html`<span class="meta">Connect a code tracker first.</span>`
        }
      </div>
      ${this.saved ? html`<p role="status">Saved for every flow on this project.</p>` : nothing}
      ${this.editing ? this.renderEditor() : nothing}
    `;
  }
}
