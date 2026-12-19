import { currentConsoleSession } from '../console-session';
import { css, html, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { hasPermission } from '../permissions';
import { fetchWithAuth, isTokenRefresh } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { formatLocalDateTime } from '../utils/date';

interface RequestRoute {
  timestamp: string;
  purpose: string;
  model_alias: string | null;
  requested_model: string | null;
  model: string | null;
  store?: boolean | null;
  provider: string | null;
  upstream_provider: string | null;
  upstream_request_id: string | null;
  gateway_request_id?: string | null;
  status_code: number;
  is_retry: boolean | null;
  gateway_attempt: number | null;
  upstream_retries: number | null;
  transport_attempts?: number | null;
  endpoint_host: string | null;
  managed: boolean | null;
  credential_reference: string | null;
  strict: boolean | null;
  preferences: Record<string, unknown> | null;
}

interface Receipt {
  execution_id: string;
  total: number;
  session_summaries: number;
  errors: number;
  client_retries: number;
  upstream_retries: number;
  next_skip: number | null;
  requests: RequestRoute[];
}

const pageSize = 20;
const unknown = 'Not recorded';

function recordedCount(value: unknown, minimum = 0): number | string {
  return typeof value === 'number' &&
    Number.isInteger(value) &&
    value >= minimum &&
    value < 1_000_000_000
    ? value
    : unknown;
}

/** Load historical routing facts on demand without requesting a transcript. */
@customElement('execution-routing-receipt')
export class ExecutionRoutingReceipt extends LitElement {
  @property() executionId = '';
  @state() private receipt?: Receipt;
  @state() private loading = false;
  @state() private failed = false;
  private skip = 0;
  private generation = 0;
  private request?: AbortController;

  static styles = css`
    :host {
      display: block;
      font-size: var(--sl-font-size-small);
      margin: 0.5rem 0;
    }
    summary,
    button {
      cursor: pointer;
    }
    summary {
      font-weight: 600;
      width: fit-content;
    }
    header,
    footer {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 0.7rem;
      margin: 0.75rem 0;
    }
    ol {
      list-style: none;
      margin: 0;
      padding: 0;
    }
    li {
      padding: 0.7rem 0;
      border-top: 1px solid var(--sl-color-neutral-200);
      overflow-wrap: anywhere;
      line-height: 1.5;
    }
    dl {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(12rem, 100%), 1fr));
      gap: 0.5rem;
      margin: 0.5rem 0 0;
    }
    .attempts {
      display: flex;
      flex-wrap: wrap;
      gap: 0.25rem 1rem;
    }
    .attempts div {
      display: flex;
      gap: 0.35rem;
    }
    .attempts dd {
      font-weight: 600;
    }
    dt,
    p {
      color: var(--sl-color-neutral-600);
    }
    dd {
      margin: 0;
    }
    button {
      background: var(--sl-color-neutral-0);
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: var(--sl-border-radius-medium);
      padding: 0.3rem 0.5rem;
      font: inherit;
      color: inherit;
    }
    button:disabled {
      opacity: 0.6;
      cursor: default;
    }
    button:hover:enabled {
      border-color: var(--sl-color-primary-500);
    }
  `;

  private unbindScope?: () => void;
  @state() private expired = false;
  private expire = (event?: Event): void => {
    if (event && isTokenRefresh(event)) return;
    this.expired = true;
    this.reset();
  };

  connectedCallback(): void {
    super.connectedCallback();
    const session = currentConsoleSession();
    this.expired = !hasPermission(session?.permissions, 'view_flows');
    this.unbindScope = session?.cache.onDispose(this.expire);
    window.addEventListener('auth-change', this.expire);
    if (this.hasUpdated && this.renderRoot.querySelector('details')?.open)
      void this.load(0);
  }

  disconnectedCallback(): void {
    window.removeEventListener('auth-change', this.expire);
    this.unbindScope?.();
    this.reset();
    super.disconnectedCallback();
  }

  private reset(): void {
    this.generation++;
    this.request?.abort();
    this.receipt = undefined;
    this.loading = this.failed = false;
    this.skip = 0;
  }

  protected willUpdate(changes: PropertyValues<this>): void {
    if (changes.has('executionId')) {
      this.reset();
      if (this.renderRoot.querySelector('details')?.open) void this.load(0);
    }
  }

  private async load(skip: number) {
    const id = this.executionId;
    if (!id || !this.isConnected || this.expired) return;
    const generation = ++this.generation;
    this.request?.abort();
    const request = (this.request = new AbortController());
    this.loading = true;
    this.failed = false;
    try {
      const result = await fetchWithAuth(
        `${REST_API_PREFIX}/flows/executions/${encodeURIComponent(this.executionId)}/routing-receipt?skip=${skip}&limit=${pageSize}`,
        { signal: request.signal }
      );
      if (!result.ok) throw new Error();
      const page: Receipt = await result.json();
      if (generation !== this.generation || id !== this.executionId) return;
      if (
        page.execution_id !== this.executionId ||
        !Array.isArray(page.requests)
      )
        throw new Error();
      this.receipt = page;
      this.skip = skip;
    } catch {
      if (generation === this.generation && id === this.executionId) {
        this.receipt = undefined;
        this.failed = true;
      }
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private row(request: RequestRoute, index: number) {
    const policy = request.preferences;
    const fallback = policy?.allow_fallbacks;
    const label =
      request.purpose === 'gateway'
        ? 'Model request'
        : request.purpose.replace(/_/g, ' ');
    const toggle = (flag: unknown) =>
      flag === true ? 'On' : flag === false ? 'Off' : unknown;
    const gatewayId = request.gateway_request_id;
    const attempts: [string, number | string][] = [
      ['Gateway attempt', recordedCount(request.gateway_attempt, 1)],
      ['Upstream retries', recordedCount(request.upstream_retries)],
    ];
    if (request.strict === true) {
      attempts.push([
        'Transport attempts',
        recordedCount(request.transport_attempts),
      ]);
    }
    const fields: [string, unknown][] = [
      ['Requested model', request.requested_model],
      ['Model alias', request.model_alias],
      ['Model sent', request.model],
      ['Gateway provider', request.provider],
      ['Endpoint host', request.endpoint_host],
      [
        'Model ownership',
        request.managed === null
          ? unknown
          : request.managed
            ? 'Managed'
            : 'Account',
      ],
      ['Credential reference', request.credential_reference],
      ['Reported provider', request.upstream_provider],
      [
        'Gateway request ID',
        typeof gatewayId === 'string' && /^[0-9a-f]{32}$/.test(gatewayId)
          ? gatewayId
          : unknown,
      ],
      ['Upstream request ID', request.upstream_request_id],
      ['Response storage requested', toggle(request.store)],
      ['Strict review privacy', toggle(request.strict)],
      [
        'Fallback policy',
        fallback === false
          ? 'Disabled'
          : fallback === true
            ? 'Allowed'
            : unknown,
      ],
      ['Zero data retention requested', toggle(policy?.zdr)],
      ['Data collection preference', policy?.data_collection],
    ];
    if (Array.isArray(policy?.only) && policy.only.length) {
      fields.push(['Allowed providers', policy.only.join(', ')]);
    }
    const fact = ([name, value]: [string, unknown]) =>
      html`<div>
        <dt>${name}</dt>
        <dd>${value ?? unknown}</dd>
      </div>`;
    return html`<li>
      <strong>#${this.skip + index + 1} · ${label}</strong>
      · ${formatLocalDateTime(request.timestamp)} · HTTP ${request.status_code}
      ${request.is_retry ? ' · Client retry' : ''}
      <dl class="attempts">${attempts.map(fact)}</dl>
      <dl>${fields.map(fact)}</dl>
      ${
        policy && Object.keys(policy).length
          ? html`<details>
              <summary>Provider settings sent</summary>
              <code>${JSON.stringify(policy)}</code>
            </details>`
          : nothing
      }
    </li>`;
  }

  protected render() {
    if (this.expired) return nothing;
    const page = this.receipt;
    return html`<details
      @toggle=${(event: Event) => {
        if ((event.currentTarget as HTMLDetailsElement).open && !this.loading)
          void this.load(0);
      }}
    >
      <summary>Model routing receipt</summary>
      <header>
        <button ?disabled=${this.loading} @click=${() => this.load(0)}>
          Refresh
        </button>
        <span role="status"
          >${this.loading ? 'Loading requests…' : this.failed ? 'Unable to load routing details.' : ''}</span
        >
      </header>
      ${
        !page
          ? nothing
          : !page.total
            ? html`<p>No gateway requests recorded.</p>`
            : html`
                <strong
                  >${page.total} requests · ${page.session_summaries} session
                  summaries · ${page.errors} errors</strong
                >
                <p>
                  ${page.client_retries} client retries ·
                  ${page.upstream_retries} recorded upstream retries. Retries
                  and provider changes alone cannot confirm a fallback. Response
                  storage reflects the prepared request’s
                  <code>store</code> flag.
                  ${
                    page.requests.some((request) => request.strict === true)
                      ? 'Transport attempts count dispatches. A dispatch does not confirm provider receipt or retention.'
                      : 'The flag does not confirm provider receipt or retention.'
                  }
                </p>
                <ol>
                  ${page.requests.map((request, index) => this.row(request, index))}
                </ol>
                <footer>
                  <button
                    ?disabled=${this.loading || !this.skip}
                    @click=${() => this.load(Math.max(0, this.skip - pageSize))}
                  >
                    Previous
                  </button>
                  ${this.skip + 1}–${this.skip + page.requests.length} of
                  ${page.total}
                  <button
                    ?disabled=${this.loading || page.next_skip === null}
                    @click=${() => this.load(page.next_skip ?? 0)}
                  >
                    Next
                  </button>
                </footer>
              `
      }
    </details>`;
  }
}
