import consoleStyles from '../styles/console-styles.css?inline';
import { consoleHref } from '../console-route-aliases';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { currentConsoleSession } from '../console-session';
import {
  presetEvidence,
  previewPreset,
  previewStyles,
  type PresetPreview,
} from './tracker-preview';
import { Router } from '../router';

import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import {
  ApiError,
  runPresetOnTarget,
  RunPresetError,
  type RunPresetResponse,
  type RunPresetSlug,
  type RunPresetTarget,
} from '../api';

export interface RunPresetDialogOptions {
  presetSlug: RunPresetSlug;
  target?: RunPresetTarget;
  targets?: RunPresetTarget[];
  issueKey: string;
  /** Present only for targets selected through the opt-in tracker pages. */
  trackers?: string[];
  role?: 'implementer' | 'reviewer' | 'triage';
}

/**
 * Resolve-or-create dialog for ad hoc preset runs.
 *
 * Probes with confirm_create false, then shows either the first-time create
 * copy or "Run {flow} on {key}?". Confirm sends confirm_create true.
 */
@customElement('run-preset-dialog')
export class RunPresetDialog extends LitElement {
  @state() private isOpen = false;
  @state() private loading = false;
  @state() private submitting = false;
  @state() private mode: 'create' | 'run' | 'disabled' | 'error' = 'run';
  @state() private flowName = '';
  @state() private flowId = '';
  @state() private issueKey = '';
  @state() private presetRole: 'implementer' | 'reviewer' | 'triage' =
    'implementer';
  @state() private modelAlert = false;
  @state() private errorMessage = '';

  @state() private preview?: PresetPreview;
  private request?: AbortController;
  private unsubscribe?: () => void;
  private options: RunPresetDialogOptions | null = null;

  static styles = [
    consoleDialogStyles,
    previewStyles,
    css`
      sl-dialog[data-console-form] {
        --width: 37rem;
        --sl-input-height-medium: 32px;
        --sl-input-font-size-medium: var(--console-text-body);
      }
      sl-dialog[data-console-form]::part(title) {
        font-size: var(--console-text-card-title);
        font-weight: 600;
        overflow-wrap: anywhere;
      }
      sl-dialog[data-console-form]::part(footer) {
        border-top: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      sl-dialog[data-console-form] .body {
        margin-bottom: var(--sl-spacing-medium);
        font-size: var(--console-text-body);
        line-height: 1.5;
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-dialog[data-console-form] {
          --sl-input-height-medium: 44px;
        }
      }
    `,
    css`
      :host {
        display: contents;
      }
      .body {
        color: var(--sl-color-neutral-800);
        white-space: pre-line;
      }
      .model-alert {
        margin-top: var(--sl-spacing-medium);
      }
      .disabled-link {
        margin-top: var(--sl-spacing-small);
      }
      .loading-row {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
    `,
  ];

  async start(options: RunPresetDialogOptions): Promise<void> {
    this.clearPreview();
    this.options = options;
    this.submitting = false;
    this.issueKey = options.issueKey;
    this.presetRole = options.role || 'implementer';
    this.modelAlert = false;
    this.errorMessage = '';
    this.flowName = '';
    this.flowId = '';
    this.mode = 'run';
    this.isOpen = true;
    this.loading = true;
    const session = currentConsoleSession();
    if (options.trackers) {
      if (!session?.enabled) return this.close();
      this.unsubscribe = session.cache.onDispose(() => this.close());
      await this.checkDraft(options);
      return;
    }
    try {
      const result = await runPresetOnTarget({
        preset_slug: options.presetSlug,
        target: options.target,
        targets: options.targets,
        confirm_create: false,
      });
      if (this.options !== options) return;
      this.flowName = result.flow_name;
      this.flowId = result.flow_id;
      this.mode = 'run';
    } catch (error) {
      if (this.options === options) this.applyError(error);
    } finally {
      if (this.options === options) this.loading = false;
    }
  }

  private clearPreview(): void {
    this.unsubscribe?.();
    this.request?.abort();
    this.preview = undefined;
    this.errorMessage = '';
  }

  disconnectedCallback(): void {
    this.clearPreview();
    super.disconnectedCallback();
  }

  private async checkDraft(options: RunPresetDialogOptions): Promise<boolean> {
    this.request?.abort();
    const request = (this.request = new AbortController());
    const before = this.preview;
    this.preview = undefined;
    this.errorMessage = '';
    try {
      const result = await previewPreset(
        options.presetSlug,
        options.targets ?? [options.target!],
        options.trackers!,
        request.signal
      );
      if (request.signal.aborted || this.options !== options) return false;
      this.preview = result;
      this.modelAlert = result.model_missing;
      this.flowName = result.flow_name;
      this.flowId = result.flow_id || '';
      this.mode = result.mode;
      if (before && before.revision !== result.revision) {
        this.errorMessage =
          'Access changed. Review the updated scope before running.';
        return false;
      }
      return !!before && this.showConfirm();
    } catch (error) {
      if (!request.signal.aborted) {
        this.mode = 'error';
        this.flowName = this.flowId = '';
        this.errorMessage =
          error instanceof ApiError && error.status === 422
            ? 'This preset cannot use this project.'
            : 'Cannot tell yet. Check access to this tracker, target and preset, then try again.';
      }
      return false;
    } finally {
      if (!request.signal.aborted) this.loading = false;
    }
  }

  private applyError(error: unknown): void {
    if (error instanceof RunPresetError) {
      if (error.code === 'flow_missing') {
        this.flowName = error.flowName || this.presetDisplayName();
        this.mode = 'create';
        return;
      }
      if (error.code === 'flow_disabled') {
        this.flowId = error.flowId || '';
        this.flowName = error.flowName || this.presetDisplayName();
        this.mode = 'disabled';
        return;
      }
      if (error.status === 422) {
        this.modelAlert = true;
        this.mode = this.mode === 'create' ? 'create' : 'run';
        return;
      }
      this.errorMessage = error.message;
      this.mode = 'error';
      return;
    }
    this.errorMessage =
      error instanceof Error ? error.message : 'Could not start the run.';
    this.mode = 'error';
  }

  private presetDisplayName(): string {
    if (this.options?.presetSlug === 'pull-request-reviewer') {
      return 'Pull Request Reviewer';
    }
    if (this.options?.presetSlug === 'issue-triage-assistant') {
      return 'Issue Triage Assistant';
    }
    return 'Automated Issue Implementation';
  }

  private titleText(): string {
    if (this.mode === 'create') {
      if (this.presetRole === 'reviewer') {
        return 'Create the reviewer flow?';
      }
      if (this.presetRole === 'triage') {
        return 'Create the triage flow?';
      }
      return 'Create the implementer flow?';
    }
    if (this.mode === 'disabled') {
      return `${this.flowName} is disabled`;
    }
    if (this.mode === 'error') {
      return 'Could not start the run';
    }
    return `Run ${this.flowName || this.presetDisplayName()} on ${this.issueKey}?`;
  }

  private bodyText(): string {
    if (this.mode === 'create') {
      if (this.options?.trackers)
        return `Preloop will create the flow and run it on ${this.issueKey}.`;
      return (
        `This account has no ${this.flowName || this.presetDisplayName()} ` +
        `flow yet. Preloop will create one from the preset with your default ` +
        `AI model and runner pool, then run it on ${this.issueKey}.`
      );
    }
    if (this.mode === 'disabled') {
      return `The ${this.flowName} flow is disabled. Enable it to run.`;
    }
    if (this.mode === 'error') {
      return this.errorMessage;
    }
    return '';
  }

  private confirmLabel(): string {
    return this.mode === 'create' ? 'Create and run' : 'Run';
  }

  private showConfirm(): boolean {
    if (!this.options || this.preview?.model_missing) return false;
    if (this.options?.trackers && !this.preview && !this.submitting)
      return false;
    const state = this.preview?.authorization;
    if (state && state !== 'connected') return false;
    return this.mode === 'create' || this.mode === 'run';
  }

  private close(): void {
    this.clearPreview();
    this.options = null;
    this.flowName = this.flowId = this.issueKey = '';
    this.isOpen = false;
    this.submitting = false;
  }

  private async confirm(): Promise<void> {
    if (!this.options || this.submitting || this.loading || !this.showConfirm())
      return;
    const options = this.options;
    this.submitting = true;
    this.modelAlert = false;
    try {
      if (options.trackers && !(await this.checkDraft(options))) {
        if (this.options === options) this.submitting = false;
        return;
      }
      if (this.options !== options) return;
      const result = await runPresetOnTarget({
        preset_slug: this.options.presetSlug,
        target: this.options.target,
        targets: this.options.targets,
        confirm_create: true,
      });
      if (this.options !== options) return;
      if (options.trackers && !result.execution_id && !result.results?.length)
        throw Error('Missing receipt');
      this.close();
      this.showRunResultToast(result);
    } catch (error) {
      if (this.options !== options) return;
      this.submitting = false;
      if (options.trackers) {
        this.preview = undefined;
        this.flowName = this.flowId = '';
        this.mode = 'error';
        this.errorMessage =
          'No run receipt. Check status and access before trying again.';
        this.modelAlert =
          error instanceof RunPresetError && error.status === 422;
        return;
      }
      if (error instanceof RunPresetError && error.status === 422) {
        this.modelAlert = true;
        return;
      }
      this.applyError(error);
    }
  }

  private showRunResultToast(result: RunPresetResponse): void {
    const items = result.results;
    const failures =
      items?.filter(
        (item) =>
          item.error ||
          (item.coalesced &&
            ['FAILED', 'CANCELLED', 'STOPPED', 'TIMED_OUT', 'ABORTED'].includes(
              item.execution_status || ''
            ))
      ).length || 0;
    const reused = items?.filter((item) => item.coalesced).length || 0;
    const created =
      items?.filter((item) => item.execution_id && !item.coalesced).length || 0;
    const alert = Object.assign(document.createElement('sl-alert'), {
      variant: failures ? 'warning' : 'success',
      duration: Infinity,
      closable: true,
    });
    const icon = document.createElement('sl-icon');
    icon.slot = 'icon';
    icon.setAttribute(
      'name',
      failures ? 'exclamation-triangle' : 'check2-circle'
    );
    alert.append(icon);
    const summary = items
      ? (created
          ? `${created} ${created === 1 ? 'run' : 'runs'} created.`
          : 'No runs were created.') +
        (reused
          ? ` ${reused} existing ${reused === 1 ? 'run' : 'runs'} reused.`
          : '') +
        (failures
          ? ` ${failures} ${failures === 1 ? 'target needs' : 'targets need'} attention.`
          : '')
      : 'Run started';
    alert.append(document.createTextNode(summary));
    const addRunLink = (parent: HTMLElement, url: string): void => {
      const view = document.createElement('sl-button');
      view.setAttribute('size', 'small');
      view.setAttribute('variant', 'text');
      view.textContent = 'View run';
      view.addEventListener('click', () => {
        Router.go(url);
        void (alert as unknown as { hide: () => Promise<void> }).hide();
      });
      parent.append(view);
    };
    if (items) {
      for (const [index, item] of items.entries()) {
        const line = document.createElement('div');
        // Name the target. A position in the list cannot tell a reader which
        // of 25 selected issues needs attention.
        const label =
          item.project_id && item.number != null
            ? `Pull request #${item.number}`
            : item.issue_key || `Issue ${index + 1}`;
        const outcome =
          item.error ||
          (item.coalesced
            ? `Existing run reused${item.execution_status ? ` (${item.execution_status.toLowerCase()})` : ''}.`
            : 'Run created.');
        line.append(document.createTextNode(`${label}: ${outcome} `));
        if (item.execution_url) addRunLink(line, item.execution_url);
        alert.append(line);
      }
    } else if (result.execution_url) {
      addRunLink(alert, result.execution_url);
    }
    const edit = document.createElement('sl-button');
    edit.setAttribute('size', 'small');
    edit.setAttribute('variant', 'text');
    edit.textContent = 'Edit flow';
    edit.addEventListener('click', () => {
      Router.go(`/console/flows/${result.flow_id}`);
      void (alert as unknown as { hide: () => Promise<void> }).hide();
    });
    alert.append(edit);
    document.body.append(alert);
    void (alert as unknown as { toast: () => Promise<void> }).toast();
  }

  render() {
    return html`
      ${
        this.options?.trackers
          ? html`<style>
              ${consoleStyles}
            </style>`
          : nothing
      }
      <sl-dialog
        ?data-console-form=${!!this.options?.trackers}
        label=${this.titleText()}
        @sl-request-close=${() => this.close()}
        ?open=${this.isOpen}
        @sl-after-hide=${(event: Event) => {
          if (
            event.target !== event.currentTarget ||
            (event.target as HTMLElement & { open: boolean }).open
          )
            return;
          this.close();
        }}
      >
        ${
          this.loading
            ? this.options?.trackers
              ? html`<div class="scope-check" role="status">
                  Checking access…<sl-skeleton></sl-skeleton
                  ><sl-skeleton></sl-skeleton>
                </div>`
              : html`<div class="loading-row">
                  <sl-spinner></sl-spinner>
                  Checking for an existing flow
                </div>`
            : html`
                ${this.errorMessage && this.mode !== 'error' ? html`<p role="alert">${this.errorMessage}</p>` : nothing}
                ${this.bodyText() ? html`<div class="body">${this.bodyText()}</div>` : nothing}
                ${this.preview && this.mode !== 'disabled' ? presetEvidence(this.preview, !!this.options?.targets) : nothing}
                ${this.submitting && this.options?.trackers && !this.preview ? html`<p role="status">Checking access again…</p>` : nothing}
                ${this.mode === 'error' && this.options?.trackers ? html`<sl-button @click=${() => this.start(this.options!)}>Check again</sl-button>` : nothing}
                ${
                  this.mode === 'disabled' && this.flowId
                    ? html`<div class="disabled-link">
                        <sl-button
                          variant="text"
                          size="small"
                          href="/console/flows/${this.flowId}"
                          @click=${() => this.close()}
                          >Edit flow</sl-button
                        >
                      </div>`
                    : nothing
                }
                ${
                  this.modelAlert
                    ? html`<sl-alert class="model-alert" variant="warning" open>
                        No usable AI model for this preset. Add one under
                        Models, then try again.
                        <sl-button
                          variant="text"
                          size="small"
                          href=${consoleHref('/console/ai-models')}
                          @click=${() => this.close()}
                          >Models</sl-button
                        >
                      </sl-alert>`
                    : nothing
                }
              `
        }
        <sl-button slot="footer" @click=${() => this.close()}>Cancel</sl-button>
        ${
          this.showConfirm() && !this.loading
            ? html`<sl-button
                slot="footer"
                variant="primary"
                ?loading=${this.submitting}
                data-testid="run-preset-confirm"
                @click=${() => this.confirm()}
              >
                ${this.confirmLabel()}
              </sl-button>`
            : nothing
        }
      </sl-dialog>
    `;
  }
}

let singleton: RunPresetDialog | null = null;

function getRunPresetDialog(): RunPresetDialog {
  if (singleton?.isConnected) return singleton;
  singleton = document.createElement('run-preset-dialog') as RunPresetDialog;
  document.body.append(singleton);
  return singleton;
}

export function openRunPresetDialog(
  options: RunPresetDialogOptions
): Promise<void> {
  return getRunPresetDialog().start(options);
}

export function resetRunPresetDialogForTests(): void {
  singleton?.remove();
  singleton = null;
}

declare global {
  interface HTMLElementTagNameMap {
    'run-preset-dialog': RunPresetDialog;
  }
}
