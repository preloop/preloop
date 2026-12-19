import { consoleHref } from '../../console-route-aliases';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import '../../components/view-header';

type Change = { field: string; before: unknown; after: unknown };
interface Proposal {
  digest: string;
  flow_name: string;
  status: string;
  note: string | null;
  applied_revision: number | null;
  document: {
    base_revision: number;
    reason: string;
    expected_outcome: string;
    evaluation_window_days: number;
    diff: Change[];
    evidence: {
      execution_ids?: string[];
      metric?: string;
      value?: number | null;
      runs?: number;
      start?: string;
      end?: string;
    };
  };
}

const url = REST_API_PREFIX + '/flow-change-proposals';
const format = (value: unknown) =>
  typeof value === 'string' ? value : JSON.stringify(value, null, 2);

const fieldLabels: Record<string, string> = {
  prompt_template: 'Prompt',
  ai_model_id: 'Model',
  source_preset_id: 'Source preset',
  schedule: 'Schedule',
  interval_every: 'Interval count',
  timeout_seconds: 'Timeout (seconds)',
  trigger_event_source: 'Trigger source',
  trigger_event_types: 'Trigger events',
  allowed_mcp_tools: 'Allowed tools',
  max_budget: 'Maximum spend (USD)',
  max_iterations: 'Maximum iterations',
};
const metricFormat = new Intl.NumberFormat(undefined, {
  maximumFractionDigits: 4,
});

@customElement('flow-proposals-view')
export class FlowProposalsView extends LitElement {
  @state() private proposals: Proposal[] = [];
  @state() private filter = 'pending';
  @state() private next: string | null = null;
  @state() private loading = true;
  @state() private saving = '';
  @state() private message = '';
  @state() private error = '';
  @state() private loadFailure: 'denied' | 'temporary' | 'unavailable' | null =
    null;
  private generation = 0;

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  private async load(after?: string): Promise<void> {
    const generation = ++this.generation;
    this.loading = true;
    this.loadFailure = null;
    this.error = '';
    if (!after) {
      this.proposals = [];
      this.next = null;
    }
    try {
      const query = new URLSearchParams();
      if (this.filter) query.set('status', this.filter);
      if (after) query.set('after', after);
      const response = await fetchWithAuth(url + '?' + query);
      if (generation !== this.generation) return;
      if (!response.ok) {
        const { status } = response;
        if (status === 403) {
          this.loadFailure = 'denied';
          this.proposals = [];
          this.next = null;
        } else if (status === 401) {
          // A transient refresh failure returns the original 401. Leave
          // explicit challenges and gateway errors to fetchWithAuth.
          const body = await response.json().catch(() => null);
          if (generation !== this.generation) return;
          this.loadFailure =
            body?.detail?.code || body?.error ? 'unavailable' : 'temporary';
        } else {
          this.loadFailure = [408, 429, 500, 502, 503, 504].includes(status)
            ? 'temporary'
            : 'unavailable';
        }
        return;
      }
      const page = await response.json();
      if (generation !== this.generation) return;
      this.proposals = [...this.proposals, ...page.proposals];
      this.next = page.next_after;
    } catch (error) {
      if (generation === this.generation) {
        this.loadFailure =
          error instanceof TypeError ? 'temporary' : 'unavailable';
      }
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private async decide(event: SubmitEvent, proposal: Proposal): Promise<void> {
    event.preventDefault();
    if (this.saving) return;
    const form = event.target as HTMLFormElement;
    const note = String(new FormData(form).get('note') ?? '').trim();
    if (!note) {
      this.error = 'Enter a decision note.';
      return;
    }
    const decision = (event.submitter as HTMLButtonElement).value;
    this.saving = proposal.digest;
    this.error = this.message = '';
    try {
      const response = await fetchWithAuth(
        url + '/' + proposal.digest + '/decision',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ decision, note }),
        }
      );
      if (response.status === 403) {
        this.error =
          'Sign in to the console with permission to edit flows (edit_flows) to accept or reject a proposal.';
        return;
      }
      const result = await response.json();
      if (!response.ok) {
        if (response.status === 409) await this.load();
        throw new Error(result.detail || 'Decision could not be saved.');
      }
      this.message =
        result.status === 'applied'
          ? `${proposal.flow_name} updated to revision ${result.applied_revision}.`
          : `Rejected the proposal for ${proposal.flow_name}.`;
      await this.load();
    } catch (error) {
      this.error = (error as Error).message;
    } finally {
      this.saving = '';
    }
  }

  private review(p: Proposal) {
    const doc = p.document;
    const e = doc.evidence;
    return html`<article>
      <header>
        <h2>${p.flow_name}</h2>
        <span>${p.status}</span>
      </header>
      <div class="meta">
        Base revision ${doc.base_revision}
        ${p.applied_revision ? html` · Applied revision ${p.applied_revision}` : nothing}
      </div>
      <p>${doc.reason}</p>
      ${doc.diff.map(
        (d) =>
          html`<section>
            <h3>${fieldLabels[d.field] ?? d.field}</h3>
            <div class="diff">
              <div>
                <strong>Before</strong>
                <pre>${format(d.before)}</pre>
              </div>
              <div>
                <strong>After</strong>
                <pre>${format(d.after)}</pre>
              </div>
            </div>
          </section>`
      )}
      <h3>Evidence</h3>
      ${
        e.start
          ? html`<p>
              ${e.runs} runs · ${e.start.slice(0, 10)} to ${e.end?.slice(0, 10)}
              UTC
              ${e.metric ? html` · ${e.metric.replace(/_/g, ' ')} = ${e.value == null ? 'Unknown' : metricFormat.format(e.value)}` : nothing}
            </p>`
          : html`<p>Historical proposal with caller-reported evidence.</p>`
      }
      ${e.execution_ids?.map((id) => html`<a href=${consoleHref('/console/flows/executions/' + id)}>${id}</a> `)}
      <p>
        <strong>Expected in ${doc.evaluation_window_days} days</strong> ·
        ${doc.expected_outcome}
      </p>
      ${
        p.status === 'pending'
          ? html`<form @submit=${(event: SubmitEvent) => this.decide(event, p)}>
              <label
                >Decision note<textarea
                  name="note"
                  required
                  maxlength="2000"
                  rows="2"
                ></textarea>
              </label>
              <div class="actions">
                <button type="submit" value="reject" ?disabled=${!!this.saving}>
                  Reject
                </button>
                <button
                  class="primary"
                  type="submit"
                  value="accept"
                  ?disabled=${!!this.saving}
                >
                  Accept and apply
                </button>
              </div>
            </form>`
          : html`<p>
              <strong>Decision note</strong> · ${p.note ?? 'No note recorded'}
            </p>`
      }
    </article>`;
  }

  render() {
    if (this.loadFailure === 'denied') {
      return html`<view-header
          headerText="Flow proposals"
          width="extra-wide"
        ></view-header>
        <main>
          <article role="alert">
            <h2>Access required</h2>
            <p>
              To view proposals, sign in to the console with permission to view
              flows (view_flows).
            </p>
            <p>
              Ask an account owner for a role with this permission. Accepting or
              rejecting proposals also requires permission to edit flows
              (edit_flows).
            </p>
            <a href="/console/flows">Back to flows</a>
          </article>
        </main>`;
    }
    return html`<view-header headerText="Flow proposals" width="extra-wide">
        <a slot="main-column" href="/console/flows"
          >Back to flows</a
        ></view-header
      >
      <main>
        <label
          >Status
          <select
            .value=${this.filter}
            @change=${(e: Event) => {
              this.filter = (e.target as HTMLSelectElement).value;
              this.message = '';
              void this.load();
            }}
          >
            ${['pending', 'applied', 'rejected', 'stale', ''].map((s) => html`<option value=${s}>${s ? s[0].toUpperCase() + s.slice(1) : 'All'}</option>`)}
          </select></label
        >
        <p role="status">${this.message}</p>
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
        ${
          this.loadFailure
            ? html`<p role="alert">
                Could not load proposals.
                ${this.loadFailure === 'temporary' ? html`<button @click=${() => this.load(this.next ?? undefined)}>Retry</button>` : nothing}
              </p>`
            : nothing
        }
        ${this.proposals.map((p) => this.review(p))}
        ${
          this.loading
            ? html`<p>Loading proposals…</p>`
            : !this.loadFailure && !this.error && !this.proposals.length
              ? html`<p>No ${this.filter} proposals.</p>`
              : nothing
        }
        ${this.next && !this.loadFailure ? html`<button ?disabled=${this.loading} @click=${() => this.load(this.next!)}>Load more</button>` : nothing}
      </main>`;
  }

  static styles = css`
    :host {
      display: block;
      color: var(--sl-color-neutral-900);
    }
    main {
      max-width: 70rem;
      margin: auto;
      padding: 1.5rem;
      font-size: var(--sl-font-size-medium);
    }
    article {
      background: var(--console-surface);
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-large);
      margin: 1rem 0;
      padding: 1.25rem;
    }
    header,
    .actions {
      display: flex;
      align-items: center;
      gap: 1rem;
    }
    header span {
      color: var(--sl-color-neutral-700);
      text-transform: capitalize;
    }
    h2 {
      font-size: 1.2rem;
      margin: 0;
    }
    h3 {
      font-size: 1rem;
      margin-bottom: 0.5rem;
    }
    .meta,
    strong {
      font-size: 0.875rem;
      color: var(--sl-color-neutral-700);
    }
    .diff {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 1rem;
    }
    section,
    form {
      border-top: 1px solid var(--console-hairline);
      padding-top: 0.75rem;
    }
    pre {
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      font-size: 0.875rem;
    }
    label,
    button,
    select,
    textarea {
      font: inherit;
    }
    textarea,
    select,
    button {
      border: 1px solid var(--sl-color-neutral-400);
      border-radius: 0.3rem;
      background: var(--console-surface);
      color: inherit;
      padding: 0.45rem 0.7rem;
    }
    textarea {
      display: block;
      box-sizing: border-box;
      width: 100%;
      margin: 0.4rem 0;
      resize: vertical;
    }
    button {
      cursor: pointer;
    }
    button:disabled {
      opacity: 0.6;
    }
    .actions {
      justify-content: flex-end;
      margin-top: 0.7rem;
    }
    .primary {
      background: var(--sl-color-primary-600);
      color: var(--sl-color-neutral-0);
    }
    a {
      color: var(--sl-color-primary-700);
    }
    article[role='alert'] {
      max-width: 40rem;
      line-height: 1.5;
      overflow-wrap: anywhere;
    }
    p[role='alert'] {
      color: var(--sl-color-danger-700);
    }
    @media (max-width: 640px) {
      .diff {
        grid-template-columns: 1fr;
      }
      main {
        padding: 0.75rem;
      }
    }
  `;
}
