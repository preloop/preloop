import { css, html, LitElement, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import {
  reviewStyles,
  reviewWrites,
  writePreview,
  type WriteApproval,
  type WritePreview,
} from '../../components/code-execution-review';
import { fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { Router } from '../../router';
import { pageFrameStyles } from '../../styles/page-frame';
import { auditActor, auditHref } from '../../utils/audit-link';
import { formatUsdExact } from '../../utils/money';
import '@shoelace-style/shoelace/dist/components/button/button.js';

interface Execution {
  execution_id: string;
  mode: 'read' | 'interactive' | 'plan';
  approval?: WriteApproval | null;
  state: string;
  cancel_requested: boolean;
  started_at: string;
  finished_at: string | null;
  source_digest: string;
  limits: Record<string, number>;
  usage: Record<string, number>;
  error: string | null;
  children: {
    sequence: number;
    preview?: WritePreview | null;
    tool_name: string | null;
    tool_id: string | null;
    server_id: string | null;
    state: string;
    policy: string;
    started_at: string;
    latency_ms: number | null;
    cost: number | null;
    error: string | null;
    audit_id: string | null;
    approval_id: string | null;
  }[];
}

function instant(value: string) {
  return html`<time datetime=${value}
    >${new Date(value).toLocaleString()}</time
  >`;
}

@customElement('code-executions-view')
export class CodeExecutionsView extends LitElement {
  @state() private execution?: Execution;
  @state() private busy = false;
  @state() private error = '';
  @state() private executionId = '';
  private pending?: AbortController;
  private timer?: number;

  static styles = [
    css`
      :host {
        display: block;
        max-width: 54rem;
        overflow-wrap: anywhere;
        line-height: 1.5;
      }
      form,
      .row {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 0.5rem 1rem;
      }
      form {
        align-items: end;
      }
      label {
        flex: 1 1 22rem;
        min-width: 0;
        font-weight: 500;
      }
      input {
        display: block;
        width: 100%;
        box-sizing: border-box;
        margin-top: 0.25rem;
        border: 1px solid var(--sl-color-neutral-400);
        border-radius: var(--sl-border-radius-medium);
        color: inherit;
        background: var(--sl-input-background-color);
        min-height: 40px;
        padding-inline: 0.75rem;
        font: inherit;
      }
      h2 {
        font-size: 1.12rem;
        margin-block: 1.5rem 0.5rem;
      }
      .state {
        background: var(--sl-color-neutral-100);
        border-radius: 1rem;
        padding: 0.15rem 0.65rem;
        text-transform: capitalize;
      }
      [role='alert'],
      .error {
        color: var(--sl-color-danger-700);
      }
      details,
      li {
        padding-block: 0.75rem;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }
      summary {
        cursor: pointer;
      }
      ol {
        padding-left: 1.75rem;
        margin: 0;
      }
      li::marker {
        font-weight: 600;
      }
      .meta {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin-top: 0.35rem;
      }
      a {
        color: var(--console-link-color);
      }
      @media (max-width: 767px), (pointer: coarse) {
        input,
        summary,
        a {
          min-height: 44px;
        }
        sl-button {
          --sl-input-height-medium: 44px;
        }
        a {
          display: inline-flex;
          align-items: center;
        }
      }
    `,
    reviewStyles,
    pageFrameStyles,
  ];

  onAfterEnter({ params }: { params: { id?: string } }): void {
    this.stop();
    this.execution = undefined;
    this.error = '';
    this.busy = false;
    this.executionId = params.id ?? '';
    if (this.executionId) void this.load();
  }

  disconnectedCallback(): void {
    this.stop();
    super.disconnectedCallback();
  }

  private stop(): void {
    window.clearTimeout(this.timer);
    this.pending?.abort();
  }

  private schedule(run: Execution): void {
    if (run.approval?.state === 'pending') {
      const remaining = Date.parse(run.approval.expires_at) - Date.now();
      if (remaining > 0)
        this.timer = window.setTimeout(
          () => this.requestUpdate(),
          remaining + 1
        );
    } else if (
      (run.mode === 'interactive' || run.mode === 'plan') &&
      (run.state === 'running' || run.state === 'queued')
    ) {
      // A subsequent write can require a new, short-lived decision.
      this.timer = window.setTimeout(() => {
        if (document.hidden) this.schedule(run);
        else void this.load(undefined, true);
      }, 3000);
    }
  }

  private lookup(event: SubmitEvent): void {
    event.preventDefault();
    const input = this.renderRoot.querySelector('input')!;
    const id = auditActor(input.value.trim());
    if (!id) {
      this.error = 'Enter a valid execution ID.';
      input.focus();
    } else if (id === this.executionId) {
      void this.load();
    } else {
      Router.go('/console/code-executions/' + id);
    }
  }

  private decide(run: Execution, approve: boolean): void {
    const approval = run.approval;
    if (
      this.execution !== run ||
      this.busy ||
      run.cancel_requested ||
      run.state !== 'awaiting_approval' ||
      approval?.state !== 'pending'
    )
      return;
    if (!(Date.parse(approval.expires_at) > Date.now())) {
      this.requestUpdate();
      return;
    }
    void this.load({ digest: approval.digest, approve });
  }

  private async load(
    action?: 'cancel' | { digest: string; approve: boolean },
    poll = false
  ): Promise<void> {
    const id = auditActor(this.executionId);
    if (!id) {
      this.error = 'Enter a valid execution ID.';
      return;
    }
    if (this.busy) return;
    this.stop();
    const decision = typeof action === 'object';
    const suffix = decision ? '/decision' : action ? '/cancel' : '';
    const controller = new AbortController();
    this.pending = controller;
    this.busy = !poll;
    this.error = '';
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/mcp/executions/' + id + suffix,
        {
          method: action ? 'POST' : 'GET',
          noReplay: !!action,
          poll,
          passive: poll,
          headers: decision
            ? { 'Content-Type': 'application/json' }
            : undefined,
          body: decision ? JSON.stringify(action) : undefined,
          signal: controller.signal,
          cache: 'no-store',
        }
      );
      if (!response.ok) throw new Error();
      const execution: Execution = await response.json();
      if (execution.execution_id !== id) throw new Error();
      if (controller.signal.aborted) return;
      this.execution = execution;
      this.schedule(execution);
    } catch {
      if (controller.signal.aborted) return;
      this.execution = undefined;
      this.error = decision
        ? 'Decision could not be confirmed. Check status and review the current request before deciding again.'
        : action
          ? 'Cancellation could not be confirmed. Check the execution again.'
          : 'Execution unavailable. Check your access and execution ID, then try again.';
    } finally {
      if (!controller.signal.aborted) {
        this.busy = false;
        if (decision) {
          await this.updateComplete;
          if (!controller.signal.aborted)
            this.renderRoot
              .querySelector<HTMLElement>('[role="status"]')
              ?.focus();
        }
      }
    }
  }

  private metrics(title: string, values: Record<string, number>) {
    return html`<p class="row">
      <strong>${title}</strong
      >${Object.entries(values).map(([name, value]) => html`<span>${name.replace(/_/g, ' ')} · ${value.toLocaleString()}</span>`)}
    </p>`;
  }

  private timeline(run: Execution) {
    const awaiting = run.state === 'awaiting_approval';
    const running =
      run.state === 'running' || run.state === 'queued' || awaiting;
    const plan = run.mode === 'plan';
    const approval = run.approval;
    const title = plan
      ? 'Bulk plan'
      : run.mode === 'interactive'
        ? 'Interactive execution'
        : 'Read-only execution';
    return html`
      <h2 class="row">${title}</h2>
      <code>${run.execution_id}</code>
      <div class="row meta">
        <span>Started ${instant(run.started_at)}</span>
        ${run.finished_at ? html`<span>Finished ${instant(run.finished_at)}</span>` : nothing}
      </div>
      ${run.state === 'unknown' ? html`<p role="alert">An upstream operation may have completed. Check the destination using the receipt below before taking further action. Do not replay this script.</p>` : nothing}
      ${run.error === 'interactive_required' ? html`<p>Use interactive mode when a later call needs the result of a write.</p>` : nothing}
      ${run.error ? html`<p class="error">${run.error.replace(/_/g, ' ')}</p>` : nothing}
      ${
        awaiting &&
        !run.cancel_requested &&
        (plan || run.mode === 'interactive') &&
        approval?.state === 'pending'
          ? keyed(
              approval.digest,
              reviewWrites(
                approval,
                plan,
                run.children.flatMap((call) =>
                  call.preview && call.state === 'completed'
                    ? [call.preview]
                    : []
                ),
                this.busy,
                (approve) => this.decide(run, approve)
              )
            )
          : approval
            ? html`<p>Last decision · ${approval.state}</p>`
            : nothing
      }
      ${plan && run.state === 'completed' && !run.children.some((call) => call.preview) ? html`<p>No changes in this plan.</p>` : nothing}
      ${running || run.cancel_requested ? html`<p>Cancellation stops new calls. Already dispatched calls may still complete.</p>` : nothing}
      ${running && !run.cancel_requested ? html`<sl-button variant="danger" outline ?disabled=${this.busy} @click=${() => this.load('cancel')}>Cancel execution</sl-button>` : nothing}
      <details>
        <summary>Usage, limits and source digest</summary>
        ${this.metrics('Usage', run.usage)}
        ${this.metrics('Limits', run.limits)}
        <code>${run.source_digest}</code>
      </details>
      <h2>Tool calls · ${run.children.length}</h2>
      ${
        run.children.length
          ? html`<ol>
              ${run.children.map(
                (call) =>
                  html` <li value=${call.sequence}>
                    <div class="row">
                      <strong
                        >${call.tool_name ?? call.tool_id ?? 'Tool request'}</strong
                      >
                      <span class="state">${call.state}</span>
                      <span>Policy · ${call.policy}</span>
                    </div>
                    ${
                      call.preview && call.state !== 'planned'
                        ? html`<details>
                            <summary>Write details</summary>
                            ${writePreview(call.preview)}
                          </details>`
                        : nothing
                    }
                    <div class="row meta">
                      ${instant(call.started_at)}
                      ${call.latency_ms !== null ? html`<span>${call.latency_ms} ms</span>` : nothing}
                      ${call.cost !== null ? html`<span>${formatUsdExact(call.cost)}</span>` : nothing}
                      ${call.server_id ? html`<span>Server · ${call.server_id}</span>` : nothing}
                    </div>
                    <div class="row">
                      ${call.error ? html`<span class="error">${call.error.replace(/_/g, ' ')}</span>` : nothing}
                      ${call.audit_id ? html`<a href=${auditHref({ event: call.audit_id })} aria-label=${'Audit record for call ' + call.sequence}>Audit record</a>` : nothing}
                      ${
                        call.approval_id &&
                        /^[a-f0-9]{64}$/i.test(call.approval_id)
                          ? html`<details>
                              <summary>Approval digest</summary>
                              <code>${call.approval_id}</code>
                            </details>`
                          : call.approval_id
                            ? html`<a
                                href=${'/console/approvals/' + encodeURIComponent(call.approval_id)}
                                aria-label=${'Approval for call ' + call.sequence}
                                >Approval</a
                              >`
                            : nothing
                      }
                    </div>
                  </li>`
              )}
            </ol>`
          : html`<p>No tool calls recorded.</p>`
      }
    `;
  }

  render() {
    return html`
      <div class="page-top">
        <header class="page-head">
          <h1>Code Mode executions</h1>
          <p class="page-state">
            Enter the execution ID from your MCP client. To check a running
            execution, use the UUIDv4 supplied as <code>request_id</code>.
          </p>
        </header>
      </div>
      <form @submit=${this.lookup}>
        <label
          >Execution ID<input
            required
            .value=${this.executionId}
            ?readonly=${this.busy}
            @input=${() => {
              this.stop();
              this.execution = undefined;
              this.error = '';
            }}
            autocomplete="off"
            spellcheck="false"
        /></label>
        <sl-button type="submit" variant="primary" ?disabled=${this.busy}
          >Check status</sl-button
        >
      </form>
      <p role="status" tabindex="-1">
        ${this.busy ? 'Updating…' : this.execution?.cancel_requested && this.execution.state === 'running' ? 'Cancellation requested.' : this.execution ? html`<span class="state">${this.execution.state.replace(/_/g, ' ')}</span>` : nothing}
      </p>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${this.execution ? this.timeline(this.execution) : nothing}
    `;
  }
}
