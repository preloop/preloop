/**
 * The Activity tab of the new console's agent page.
 *
 * Recent cases first, newest first, then the five most recently active
 * sessions this person may see, each with Open in window. The state filter
 * limits only those five and the All sessions link. Session titles use the
 * shared formatter (a herdr tab label, then the title). Nothing here mounts a
 * session viewer, reads a transcript or takes control: titles open the
 * session in Live, and Open in window reuses that session's own window.
 *
 * Light DOM, so the page's console styles apply and the text is searchable.
 */
import { LitElement, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { statusBadge, type StatusTone } from '../utils/status-badge';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';

import type { AgentActivity } from '../agent-page-api';
import { readAgentSessions } from '../agent-page-api';
import {
  SessionReadError,
  type SessionPage,
  type SessionRow,
} from '../session-reader-api';
import {
  AGENT_SESSION_FILTERS,
  agentRangeWindow,
  allSessionsHref,
  caseApprover,
  caseDecision,
  caseDetail,
  caseSentence,
  type CaseTone,
  type AgentRangeChoice,
  type AgentSessionFilter,
} from '../utils/agent-page';
import { formatAbsoluteTime, formatRelativeTime } from '../utils/date';
import { sessionPrice } from './session-table';
import './session-subagents';
import { subagentOrigin } from './session-subagents';
import { sessionTitle } from '../utils/session-title';
import {
  openSessionWindow,
  sessionCaseHref,
  type SessionWindowOutcome,
} from '../utils/session-window';
import { stateLabels } from '../views/authed/session-criteria';

const CHIP: Record<CaseTone, StatusTone> = {
  ok: 'success',
  warn: 'warning',
  bad: 'danger',
  '': 'neutral',
};

/** Where focus returns after Back: the link the person followed. */
const RETURN_KEY = 'preloop.agent-page.return';

export function rememberAgentPageReturn(agentId: string, key: string): void {
  try {
    sessionStorage.setItem(RETURN_KEY, JSON.stringify({ agentId, key }));
  } catch {
    // Storage may be off; focus then starts at the page heading.
  }
}

export function takeAgentPageReturn(agentId: string): string | null {
  try {
    const raw = sessionStorage.getItem(RETURN_KEY);
    if (!raw) return null;
    const saved = JSON.parse(raw) as { agentId?: string; key?: string };
    if (saved.agentId !== agentId || typeof saved.key !== 'string') return null;
    sessionStorage.removeItem(RETURN_KEY);
    return saved.key;
  } catch {
    return null;
  }
}

@customElement('agent-page-activity')
export class AgentPageActivity extends LitElement {
  @property() agentId = '';
  @property() agentName = '';
  /** The account id of the frame; names each session window. */
  @property() account = '';
  @property({ attribute: false }) range: AgentRangeChoice = { key: 'last-30' };
  /** Range facts and cases, read by the page for its strip and this list. */
  @property({ attribute: false }) activity: AgentActivity | null = null;
  @property({ type: Boolean }) activityLoading = false;
  @property() activityError = '';
  @property({ attribute: false }) retryActivity?: () => void;
  /** Whether this person may open Sessions at all. */
  @property({ type: Boolean }) canSeeSessions = true;
  @property({ type: Boolean }) canSeeCost = false;
  @property({ type: Boolean }) canSeeCases = false;
  @property() status: AgentSessionFilter = '';

  @state() private page: SessionPage | null = null;
  @state() private sessionsLoading = false;
  @state() private sessionsError = '';
  @state() private windowNotice = '';

  private generation = 0;
  private controller: AbortController | null = null;

  createRenderRoot() {
    return this;
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (
      changed.has('agentId') ||
      changed.has('range') ||
      changed.has('status') ||
      changed.has('canSeeSessions') ||
      changed.has('canSeeCost')
    ) {
      this.page = null;
      this.controller?.abort();
      ++this.generation;
      void this.loadSessions();
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.controller?.abort();
    ++this.generation;
  }

  /** Read the five rows; paint a saved answer at once, then refresh. */
  async loadSessions(): Promise<void> {
    if (!this.agentId || !this.canSeeSessions) return;
    const generation = ++this.generation;
    this.controller?.abort();
    const controller = new AbortController();
    this.controller = controller;
    this.sessionsError = '';
    const read = readAgentSessions(
      this.agentId,
      agentRangeWindow(this.range),
      this.status || null,
      controller.signal
    );
    if (read.hit) this.page = { ...read.hit.value, cost_withheld: true };
    this.sessionsLoading = true;
    try {
      const page = await read.refresh;
      if (generation !== this.generation) return;
      this.page = page;
    } catch (error) {
      if (generation !== this.generation || controller.signal.aborted) return;
      if (
        error instanceof SessionReadError &&
        [401, 403, 404].includes(error.status)
      )
        this.page = null;
      this.sessionsError = this.page
        ? 'Could not refresh these sessions. Showing the last result.'
        : 'Could not load this agent’s sessions.';
    } finally {
      if (generation === this.generation) this.sessionsLoading = false;
    }
  }

  private rememberLink(event: MouseEvent, key: string): void {
    if (
      !event.button &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.shiftKey &&
      !event.altKey
    )
      rememberAgentPageReturn(this.agentId, key);
  }

  private changeStatus(value: AgentSessionFilter): void {
    this.status = value;
    this.dispatchEvent(
      new CustomEvent('status-change', {
        detail: { value },
        bubbles: true,
        composed: true,
      })
    );
  }

  private openWindow(event: MouseEvent, row: SessionRow): void {
    const outcome: SessionWindowOutcome = openSessionWindow(
      event,
      this.account,
      row.id,
      { mode: 'live' }
    );
    this.windowNotice =
      outcome === 'tab'
        ? 'Pop-ups are blocked, so the session opened in a new tab.'
        : outcome === 'link'
          ? 'Pop-ups and new tabs are blocked. The session opens here instead.'
          : '';
    if (outcome === 'narrow' || outcome === 'link')
      rememberAgentPageReturn(this.agentId, 'window:' + row.id);
  }

  private renderCases(): TemplateResult {
    const activity = this.activity;
    const loading = this.activityLoading && !activity;
    let body: TemplateResult;
    if (loading) {
      // As many as the list shows, so that a busy agent's sessions below
      // stay where they are.
      body = html`${[0, 1, 2, 3, 4].map(
        () =>
          html`<li class="ap-row" aria-hidden="true">
            <div class="ap-row-main">
              <sl-skeleton effect="pulse" style="width: 60%"></sl-skeleton>
              <sl-skeleton effect="pulse" style="width: 30%"></sl-skeleton>
            </div>
          </li>`
      )}`;
    } else if (!this.canSeeCases || (activity && !activity.cases_visible)) {
      body = html`<li class="ap-empty" data-testid="agent-cases-no-access">
        You cannot open this agent’s cases. An account admin can review your
        access.
      </li>`;
    } else if (!activity && this.activityError) {
      body = html`<li class="ap-empty" role="alert">
        Could not load this agent’s activity.
        <button class="ap-link-button" @click=${() => this.retryActivity?.()}>
          Try again
        </button>
      </li>`;
    } else if (!activity?.cases.length) {
      body = html`<li class="ap-empty" data-testid="agent-cases-empty">
        ${activity?.totals?.tool_calls ? html`No call needed a decision in this range. Tool calls: ${activity.totals.tool_calls}.` : 'No calls that needed a decision in this range.'}
      </li>`;
    } else {
      body = html`${activity.cases.map((row) => {
        const decision = caseDecision(row);
        const approver = caseApprover(row);
        const detail = caseDetail(row, this.agentName);
        return html`<li class="ap-row" data-testid="agent-case">
          <div class="ap-row-main">
            <div class="ap-row-title">${caseSentence(row, this.agentName)}</div>
            <div class="ap-row-meta">
              ${approver ? html`${approver} · ` : nothing}<time
                datetime=${row.requested_at}
                title=${formatAbsoluteTime(row.requested_at)}
                >${formatRelativeTime(row.requested_at)}</time
              >${row.denial_reason ? html` · <span data-testid="agent-case-reason">Reason: “${row.denial_reason}”</span>` : nothing}${detail ? html` · <span data-testid="agent-case-detail">${detail}</span>` : nothing}
            </div>
          </div>
          <div class="ap-row-side">
            ${statusBadge(decision.label, CHIP[decision.tone])}
            <a
              class="ap-open"
              href=${row.href}
              data-return-key=${'case:' + row.id}
              @click=${(event: MouseEvent) => this.rememberLink(event, 'case:' + row.id)}
              >Open case</a
            >
          </div>
        </li>`;
      })}`;
    }
    return html`<section class="ap-card" aria-labelledby="ap-cases-title">
      <header class="ap-card-head">
        <h2 id="ap-cases-title">Recent cases</h2>
        ${
          this.activity && this.activityError
            ? html`<span class="ap-stale" role="status"
                >Could not refresh. Showing the last result.
                <button
                  class="ap-link-button"
                  @click=${() => this.retryActivity?.()}
                >
                  Try again
                </button></span
              >`
            : nothing
        }
      </header>
      <ul class="ap-list" aria-busy=${loading ? 'true' : 'false'}>
        ${body}
      </ul>
    </section>`;
  }

  private renderSessionRow(row: SessionRow): TemplateResult {
    const title = sessionTitle(row);
    const when = row.last_activity_at || row.started_at;
    const calls = row.request_count;
    const live = row.state === 'live';
    return html`<li class="ap-row" data-testid="agent-session">
      <div class="ap-row-main">
        <a
          class="ap-row-title ap-title-link"
          href=${sessionCaseHref(row.id, { mode: 'live' })}
          data-return-key=${'session:' + row.id}
          @click=${(event: MouseEvent) => this.rememberLink(event, 'session:' + row.id)}
          >${title}</a
        >
        <div class="ap-row-meta">
          <time datetime=${when} title=${formatAbsoluteTime(when)}
            >${formatRelativeTime(when)}</time
          >
          · ${calls} ${calls === 1 ? 'request' : 'requests'}
          ${
            !this.canSeeCost
              ? nothing
              : this.sessionsLoading ||
                  this.sessionsError ||
                  this.page?.cost_withheld !== false
                ? nothing
                : html`· ${sessionPrice(row)}`
          }
          ${row.is_subagent ? html`· ${subagentOrigin(row)}` : nothing}
        </div>
        ${
          row.subagents
            ? html`<session-subagents
                .parentId=${row.runtime_session_id ?? ''}
                .counts=${row.subagents}
              ></session-subagents>`
            : nothing
        }
      </div>
      <div class="ap-row-side">
        ${statusBadge(live ? 'Active' : stateLabels[row.state], live ? 'success' : row.state === 'idle' ? 'warning' : 'neutral')}
        <a
          class="ap-window"
          href=${sessionCaseHref(row.id, { mode: 'live', popup: true })}
          aria-label=${'Open in window · ' + title}
          data-return-key=${'window:' + row.id}
          @click=${(event: MouseEvent) => this.openWindow(event, row)}
          >Open in window</a
        >
      </div>
    </li>`;
  }

  private renderSessions(): TemplateResult {
    const href = allSessionsHref(this.agentId, this.range, this.status);
    if (!this.canSeeSessions)
      return html`<section class="ap-card" aria-labelledby="ap-sessions-title">
        <header class="ap-card-head">
          <h2 id="ap-sessions-title">Recent sessions</h2>
        </header>
        <p class="ap-empty" data-testid="agent-sessions-no-access">
          You cannot open Sessions here. An account admin can review your
          access.
        </p>
      </section>`;
    const page = this.page;
    const loading = this.sessionsLoading && !page;
    let body: TemplateResult;
    if (loading) {
      body = html`${[0, 1, 2, 3, 4].map(
        () =>
          html`<li class="ap-row" aria-hidden="true">
            <div class="ap-row-main">
              <sl-skeleton effect="pulse" style="width: 50%"></sl-skeleton>
              <sl-skeleton effect="pulse" style="width: 25%"></sl-skeleton>
            </div>
          </li>`
      )}`;
    } else if (!page && this.sessionsError) {
      body = html`<li class="ap-empty" role="alert">
        ${this.sessionsError}
        <button class="ap-link-button" @click=${() => this.loadSessions()}>
          Try again
        </button>
      </li>`;
    } else if (!page?.items.length) {
      body = html`<li class="ap-empty" data-testid="agent-sessions-empty">
        ${
          this.status
            ? 'No ' +
              stateLabels[this.status].toLowerCase() +
              ' sessions in this range.'
            : 'No sessions in this range.'
        }
        <a href=${href}>Open All sessions</a>
      </li>`;
    } else {
      body = html`${page.items.slice(0, 5).map((row) => this.renderSessionRow(row))}`;
    }
    return html`<section class="ap-card" aria-labelledby="ap-sessions-title">
      <header class="ap-card-head">
        <h2 id="ap-sessions-title">Recent sessions</h2>
        <div class="ap-card-tools">
          <select
            class="ap-select page-select"
            aria-label="Session state"
            .value=${this.status}
            @change=${(event: Event) =>
              this.changeStatus(
                (event.target as HTMLSelectElement).value as AgentSessionFilter
              )}
          >
            ${AGENT_SESSION_FILTERS.map(
              (option) =>
                html`<option
                  value=${option.value}
                  ?selected=${option.value === this.status}
                >
                  ${option.label}
                </option>`
            )}
          </select>
          <a
            class="ap-open"
            data-testid="agent-all-sessions"
            href=${href}
            data-return-key="all-sessions"
            @click=${(event: MouseEvent) => this.rememberLink(event, 'all-sessions')}
            >All sessions</a
          >
        </div>
      </header>
      ${
        this.sessionsError && page
          ? html`<p class="ap-stale" role="status">${this.sessionsError}</p>`
          : nothing
      }
      ${
        this.windowNotice
          ? html`<p class="ap-stale" role="status">${this.windowNotice}</p>`
          : nothing
      }
      <ul class="ap-list" aria-busy=${loading ? 'true' : 'false'}>
        ${body}
      </ul>
    </section>`;
  }

  render() {
    return html`${this.renderCases()} ${this.renderSessions()}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-page-activity': AgentPageActivity;
  }
}
