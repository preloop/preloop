import { LitElement, html, css, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { fetchWithAuth, getFeatures, getUserProfile } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { editionOf } from '../capabilities';
import { parseUTCDate } from '../utils/date';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';

type Payload = Record<string, unknown>;

export interface UsageSummaryStatus {
  version_check_enabled: boolean;
  usage_summary_enabled: boolean;
  /** Why no summary is sent, written by the server. Null while it is sent. */
  not_sent_because: string | null;
  last: {
    attempted_at: string;
    delivered: boolean;
    payload: Payload;
  } | null;
  next: Payload | null;
}

const PATH = `${REST_API_PREFIX}/usage-summary/status`;

/**
 * "Data sent to Preloop", under Account settings.
 *
 * Read-only: both switches are environment variables of the server. Only an
 * Enterprise build serves the status and only its instance administrators may
 * read it, so nobody else asks and nobody else sees a card.
 */
@customElement('usage-summary-panel')
export class UsageSummaryPanel extends LitElement {
  @state() private status: UsageSummaryStatus | null = null;
  private generation = 0;

  static styles = css`
    :host {
      display: block;
    }
    section {
      margin-bottom: 2rem;
      padding: 1.25rem;
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: 0.5rem;
    }
    h2 {
      margin: 0 0 0.25rem;
      font-size: var(--console-text-card-title, 0.9375rem);
      font-weight: 600;
    }
    p,
    dl,
    summary {
      margin: 0 0 0.75rem;
      font-size: 13px;
      color: var(--sl-color-neutral-600);
      line-height: 1.5;
    }
    dl {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 0.5rem 1rem;
      align-items: center;
    }
    dt {
      color: var(--sl-color-neutral-900);
    }
    dt small {
      display: block;
      color: var(--sl-color-neutral-600);
      overflow-wrap: anywhere;
    }
    dd {
      margin: 0;
    }
    summary {
      cursor: pointer;
    }
    pre {
      margin: 0 0 0.75rem;
      padding: 0.75rem;
      overflow-x: auto;
      font-family: var(--sl-font-mono);
      font-size: 12px;
      background: var(--sl-color-neutral-50);
      border-radius: 0.25rem;
    }
    :last-child {
      margin-bottom: 0;
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  disconnectedCallback(): void {
    ++this.generation;
    this.status = null;
    super.disconnectedCallback();
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    try {
      if (editionOf(await getFeatures()) !== 'enterprise') return;
      if ((await getUserProfile()).is_superuser !== true) return;
      const response = await fetchWithAuth(PATH, { passive: true });
      if (!response.ok) return;
      const status: UsageSummaryStatus = await response.json();
      if (generation === this.generation) this.status = status;
    } catch {
      // A server without the summary shows no card.
    }
  }

  private toggle(name: string, variable: string, on: boolean) {
    return html`<dt>${name}<small>${variable}</small></dt>
      <dd>
        ${
          on
            ? html`<sl-badge pill variant="success">On</sl-badge>`
            : html`<sl-badge pill variant="neutral">Off</sl-badge>`
        }
      </dd>`;
  }

  private payload(title: string, body: Payload, open: boolean) {
    return html`<details ?open=${open}>
      <summary>${title}</summary>
      <pre tabindex="0" aria-label=${title}>
${JSON.stringify(body, null, 2)}</pre>
    </details>`;
  }

  render() {
    const status = this.status;
    if (!status) return nothing;
    const { last, next } = status;
    const at = last ? parseUTCDate(last.attempted_at).toLocaleString() : '';
    return html`<section aria-labelledby="usage-summary-title">
      <h2 id="usage-summary-title">Data sent to Preloop</h2>
      <p>
        Set in the server environment. The usage summary holds installation
        totals and the licence id. It never holds names, emails, prompts or
        code.
      </p>
      <dl>
        ${this.toggle('Version check', 'PRELOOP_DISABLE_TELEMETRY', status.version_check_enabled)}
        ${this.toggle('Daily usage summary', 'PRELOOP_USAGE_SUMMARY', status.usage_summary_enabled)}
      </dl>
      ${status.not_sent_because ? html`<p>${status.not_sent_because}</p>` : nothing}
      ${
        last
          ? this.payload(
              last.delivered
                ? `Last summary, sent ${at}`
                : `Last summary, not delivered ${at}`,
              last.payload,
              true
            )
          : nothing
      }
      ${
        next
          ? this.payload(
              status.not_sent_because
                ? 'What a summary would contain now'
                : 'Next summary, as of now',
              next,
              !last
            )
          : nothing
      }
    </section>`;
  }
}
