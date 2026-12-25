/**
 * Spend by model for one session. Which models a session used is a second,
 * heavier read, so it happens only when a person opens it.
 */
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { getAccountRuntimeSessionDetail } from '../api';
import consoleStyles from '../styles/console-styles.css?inline';
import { costLabel } from '../utils/cost-label';
import { sessionCost, sessionCostWithheld } from '../utils/session-observer';

type ModelRow = Awaited<
  ReturnType<typeof getAccountRuntimeSessionDetail>
>['usage_by_model'][number];

@customElement('session-model-spend')
export class SessionModelSpend extends LitElement {
  @property({ attribute: false }) session = '';
  @state() private open = false;
  @state() private rows?: ModelRow[];
  @state() private phase: 'idle' | 'loading' | 'failed' | 'withheld' = 'idle';

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      summary {
        cursor: pointer;
        min-height: 32px;
        display: list-item;
        align-content: center;
        color: var(--sl-color-primary-600);
        font-size: var(--console-text-meta);
      }
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      li {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: 0 8px;
        padding: 4px 0;
      }
      li > span:first-child {
        min-width: 0;
        overflow-wrap: anywhere;
      }
      p {
        margin: 0;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      button {
        font: inherit;
        color: var(--sl-color-primary-600);
        background: none;
        border: none;
        cursor: pointer;
        padding: 0;
        min-height: 32px;
      }
      @media (max-width: 767px), (pointer: coarse) {
        summary,
        button {
          min-height: 44px;
        }
      }
    `,
  ];

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (!changed.has('session')) return;
    // Another session's models never stay on screen under this one.
    this.rows = undefined;
    this.phase = 'idle';
    if (this.open) void this.load();
  }

  private async load(): Promise<void> {
    const session = this.session;
    if (!session || this.phase === 'loading' || this.rows) return;
    this.phase = 'loading';
    try {
      const detail = await getAccountRuntimeSessionDetail(
        encodeURIComponent(session)
      );
      if (session !== this.session) return;
      if (detail.session.id !== session) throw new Error('Session mismatch');
      if (sessionCostWithheld(detail.session)) {
        this.phase = 'withheld';
        return;
      }
      this.rows = detail.usage_by_model ?? [];
      this.phase = 'idle';
    } catch {
      if (session === this.session) this.phase = 'failed';
    }
  }

  private row(model: ModelRow): unknown {
    const covered = model.subscription_request_count;
    const { text, note, title } = costLabel({
      amount: sessionCost(model),
      requests: model.request_count,
      // Older servers count neither: their zero may hide a missing price.
      unpriced:
        model.unpriced_request_count ?? (model.estimated_cost ? 0 : null),
      covered: covered ? { request_count: covered } : null,
    });
    const withheld = sessionCostWithheld(model);
    const amount = withheld
      ? 'Cost hidden'
      : [text, note].filter(Boolean).join(', ');
    return html`<li>
      <span
        >${model.model_alias || model.provider_name || 'Unknown model'}</span
      >
      <span class="meta" title=${withheld ? '' : title}
        >${amount} · ${model.request_count.toLocaleString()}
        ${model.request_count === 1 ? 'request' : 'requests'}</span
      >
    </li>`;
  }

  private body(): unknown {
    if (this.phase === 'withheld')
      return html`<p class="meta">Spend needs permission to view cost.</p>`;
    if (this.phase === 'failed')
      return html`<p class="meta" role="alert">
        Spend by model could not load.
        <button type="button" @click=${() => void this.load()}>Retry</button>
      </p>`;
    if (!this.rows) return html`<p class="meta" role="status">Loading…</p>`;
    if (!this.rows.length)
      return html`<p class="meta">No model was recorded for this session.</p>`;
    return html`<ul>
      ${this.rows.map((model) => this.row(model))}
    </ul>`;
  }

  render(): unknown {
    return html`<details
      @toggle=${(event: Event) => {
        this.open = (event.target as HTMLDetailsElement).open;
        if (this.open) void this.load();
      }}
    >
      <summary>By model</summary>
      ${this.open ? this.body() : nothing}
    </details>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'session-model-spend': SessionModelSpend;
  }
}
