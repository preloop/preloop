import { approvalRouteLabel } from '../utils/approval-route-label';
import { consoleHref } from '../console-route-aliases';
import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { ClaudeCodePrompts } from '../types';
import { durationWords, formatLocalDateTime } from '../utils/date';

interface Readiness {
  enforced?: boolean;
  claude_code_prompts?: ClaudeCodePrompts | null;
  workflow_id: string | null;
  workflow_name: string | null;
  recipients: string[];
  deciders: string[];
  destinations: string[];
  issues: string[];
  timeout_seconds: number | null;
  ai_fallback: string | null;
  external: boolean;
}

/** The first names of a list, and how many more there are. */
function nameList(names: string[] | undefined): string {
  const all = names ?? [];
  return all.length > 4
    ? `${all.slice(0, 3).join(', ')} and ${(all.length - 3).toLocaleString()} more`
    : all.join(', ');
}

/** Shared routing facts beside native mode controls and pending requests. */
@customElement('approval-readiness')
export class ApprovalReadiness extends LitElement {
  @property({ type: Boolean }) compact = false;
  @property({ type: Boolean }) workflowPreview = false;
  @property() agentId = '';
  @property() workflowId = '';
  @property() requestId = '';
  @property() expiresAt = '';
  @property({ attribute: false }) revision: unknown = null;
  @property({ type: Boolean }) enforced = true;
  /** Claude Code's own prompts use the route even with native approvals off. */
  @property({ type: Boolean }) claudePrompts = false;
  @state() private data: Readiness | null = null;
  @state() private failed = false;
  private generation = 0;

  static styles = css`
    :host {
      display: block;
      font-size: var(--console-text-meta, 13px);
    }
    summary {
      cursor: pointer;
    }
    summary span {
      color: var(--console-link-color);
    }
    p {
      margin: 0.5rem 0;
      overflow-wrap: anywhere;
    }
    a,
    button {
      color: var(--console-link-color);
    }
    button {
      font: inherit;
      background: none;
      border: none;
      padding: 0;
      text-decoration: underline;
      cursor: pointer;
    }
    .issue {
      border-left: 2px solid var(--sl-color-warning-600);
      padding-left: 0.6rem;
    }
  `;

  protected updated(changed: PropertyValues): void {
    if (
      ['agentId', 'workflowId', 'requestId', 'enforced', 'revision'].some(
        (key) => changed.has(key)
      )
    )
      void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    ++this.generation;
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    this.data = null;
    this.failed = false;
    if (!this.enforced) return;
    const query = new URLSearchParams();
    if (this.agentId) query.set('agent_id', this.agentId);
    if (this.workflowId) query.set('workflow_id', this.workflowId);
    const path = this.requestId
      ? `/approval-requests/${encodeURIComponent(this.requestId)}/readiness`
      : `/account/approval-readiness?${query}`;
    try {
      const response = await fetchWithAuth(`${REST_API_PREFIX}${path}`);
      if (!response.ok) throw new Error('Readiness unavailable');
      const data = await response.json();
      if (generation === this.generation) {
        this.data = data;
        // A host that folds this block away opens it when something is wrong.
        this.dispatchEvent(
          new CustomEvent('readiness-loaded', {
            detail: { issues: (data?.issues ?? []).length },
            bubbles: true,
            composed: true,
          })
        );
      }
    } catch {
      if (generation === this.generation) {
        this.failed = true;
        // A check that could not run is as much a reason to look as an issue.
        this.dispatchEvent(
          new CustomEvent('readiness-loaded', {
            detail: { issues: 0, failed: true },
            bubbles: true,
            composed: true,
          })
        );
      }
    }
  }

  render() {
    if (!this.enforced) return nothing;
    if (this.failed)
      return html`<p role="status">
        Approval readiness could not be checked.
        <button @click=${() => void this.load()}>Retry readiness check</button>
      </p>`;
    const data = this.data;
    if (!data) return html`<p role="status">Checking approval readiness…</p>`;
    // A rule can still send a prompt to a person, so the route matters.
    const prompts =
      this.claudePrompts &&
      ['ask', 'rules', 'auto'].includes(data.claude_code_prompts ?? '');
    if (data.enforced === false && !this.workflowPreview && !prompts)
      return nothing;
    if (
      this.workflowPreview &&
      data.workflow_id !== this.workflowId &&
      !data.ai_fallback
    )
      return html`<p role="status">
        This route is no longer available. Refresh the rules to see its current
        assignment.
      </p>`;
    const details = html`
      ${data.issues?.map((issue) => html`<p class="issue" role="status">${issue}</p>`)}
      ${
        // Without an id there is no route yet, so nothing goes anywhere.
        data.workflow_id || data.external || this.requestId
          ? html`<p>
              <strong
                >${this.requestId ? 'Waiting in' : 'Requests that need review go to'}</strong
              >
              ${data.external ? 'the external approval service' : html`<a href=${consoleHref('/console/approvals')}>Approvals</a>`}
              ${data.workflow_name ? html` via ${approvalRouteLabel(data.workflow_name)}.` : '.'}
            </p>`
          : nothing
      }
      ${data.ai_fallback && !this.requestId ? html`<p>AI approval is enabled. When uncertain: ${data.ai_fallback === 'escalate' ? 'send for human review' : data.ai_fallback}.</p>` : nothing}
      ${
        data.external
          ? html`<p>The external service decides this request.</p>`
          : data.ai_fallback && data.ai_fallback !== 'escalate'
            ? nothing
            : html` <p>
                  Who can decide in the console:
                  ${nameList(data.deciders) || 'No active member with approval permission'}.
                </p>
                <p>
                  Who receives requests:
                  ${nameList(data.recipients) || 'Nobody'}. Notification
                  destinations: ${data.destinations?.join(', ') || 'None'}.
                </p>`
      }
      ${this.requestId ? html`<p>Deadline: ${this.expiresAt ? formatLocalDateTime(this.expiresAt) : 'Not provided by the server'}. The request's stored expiry controls this wait.</p>` : data.timeout_seconds ? html`<p>Default approval window: ${durationWords(data.timeout_seconds)}. A specific rule or client deadline can change the wait; each request shows its actual expiry.</p>` : nothing}
      ${data.issues?.length ? html`<p><a href=${consoleHref(`/console/inbox/approval-routes?edit_workflow=${encodeURIComponent(data.workflow_id || 'new')}`)}>Configure approval route</a> · <a href=${consoleHref('/console/settings/notification-preferences')}>My notifications</a> · <a href=${consoleHref('/console/settings/users')}>Manage members</a></p>` : nothing}
      <p>
        Configured destinations do not confirm delivery or that someone is
        online.
        <button @click=${() => void this.load()}>Refresh readiness</button>
      </p>
    `;
    return html`<section aria-label="Approval readiness">
      ${
        this.compact
          ? html`<details>
              <summary>
                Approval routing
                ${data.issues?.length ? 'needs attention' : 'is configured'} ·
                <span>Details</span>
              </summary>
              ${details}
            </details>`
          : details
      }
    </section>`;
  }
}
