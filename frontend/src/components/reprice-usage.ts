import { css, html, nothing, type TemplateResult } from 'lit';
import type { RepricePreview } from '../spend-api';
import { formatUsdExact } from '../utils/money';

function sourceLabel(key: string): string {
  const labels: Record<string, string> = {
    unpriced: 'Unpriced',
    model_config: 'Model',
    override: 'Override',
    catalog: 'Catalogue',
    litellm: 'Catalogue',
  };
  return key
    .split(' → ')
    .map((k) => labels[k] ?? k.replace(/_/g, ' '))
    .join(' → ');
}

/** Render the same amounts during review and after the verified repair. */
export function repriceFacts(
  data: RepricePreview,
  from: string,
  until: string
): TemplateResult {
  const changes = Object.entries(data.source_changes ?? {});
  const allUnpriced =
    changes.length > 0 &&
    data.rows_skipped === 0 &&
    changes.every(([source]) => source.startsWith('unpriced →'));
  if (data.rows_examined === 0 || data.rows_examined === data.rows_skipped)
    return html`<p role="status">No eligible estimates match these dates.</p>`;
  return html`<dl class="facts" aria-label="Review">
    <dt>Period</dt>
    <dd>${from} to ${until} UTC</dd>
    <dt>Eligibility</dt>
    <dd>
      ${data.rows_examined?.toLocaleString() ?? '—'}
      ${data.rows_examined === 1 ? 'request' : 'requests'} examined
    </dd>
    <dt>Before</dt>
    <dd>
      ${allUnpriced ? 'Unpriced' : data.cost_before == null ? '—' : formatUsdExact(data.cost_before) + ' est.'}
    </dd>
    <dt>After</dt>
    <dd>
      ${data.cost_after == null ? '—' : formatUsdExact(data.cost_after)} est.
    </dd>
    <dt>Skipped</dt>
    <dd>${data.rows_skipped?.toLocaleString() ?? '—'} unchanged or excluded</dd>
    ${
      changes.length
        ? html`<dt>Rate sources</dt>
            <dd>
              ${changes.map(([source, count]) => html`<div>${sourceLabel(source)} · ${count.toLocaleString()}</div>`)}
            </dd>`
        : nothing
    }
  </dl>`;
}

export const repriceStyles = css`
  sl-dialog {
    --width: 37rem;
  }
  sl-dialog::part(title) {
    font-size: var(--console-text-card-title);
    font-weight: 600;
  }
  sl-dialog::part(header) {
    border-bottom: 1px solid var(--console-hairline);
  }
  sl-dialog::part(footer) {
    border-top: 1px solid var(--console-hairline);
  }
  sl-dialog::part(body) {
    overflow-wrap: anywhere;
  }
  sl-dialog p {
    line-height: 1.5;
    margin: 0 0 var(--sl-spacing-small);
  }
  sl-dialog .consequence {
    margin: var(--sl-spacing-medium) 0 0;
  }
  sl-dialog .fields label:last-child {
    grid-column: 1/-1;
    align-items: center;
  }
  sl-dialog .fields input[type='checkbox'] {
    width: 1rem;
    height: 1rem;
    accent-color: var(--sl-color-primary-600);
  }
  sl-dialog .fields input[type='date'] {
    min-width: 0;
    width: 100%;
    box-sizing: border-box;
  }
  @media (max-width: 767px), (pointer: coarse) {
    sl-dialog input[type='date'],
    sl-dialog label,
    sl-dialog sl-button::part(base) {
      min-height: 44px;
    }
  }
  @media (max-width: 767px) {
    sl-dialog::part(panel) {
      width: 100%;
      height: 100dvh;
      max-height: 100dvh;
      max-width: 100%;
      border-radius: 0;
    }
    sl-dialog::part(body) {
      flex: 1;
    }
    sl-dialog::part(footer) {
      padding: var(--sl-spacing-small);
      padding-bottom: calc(
        var(--sl-spacing-small) + env(safe-area-inset-bottom)
      );
    }
    sl-dialog .fields {
      grid-template-columns: 1fr;
    }
  }
`;
