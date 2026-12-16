import { consoleHref } from '../console-route-aliases';
import { html, type TemplateResult } from 'lit';

/** What a gateway event without a recorded billing path reads. */
export const BILLING_NOT_RECORDED = 'Billing path not recorded';

/** The model a your-key call was billed to, as the gateway captured it. */
function billedModel(data: Record<string, unknown>): {
  name: string;
  id: string;
} {
  return {
    name:
      typeof data.billing_model_name === 'string'
        ? data.billing_model_name.trim()
        : '',
    id: typeof data.billing_model_id === 'string' ? data.billing_model_id : '',
  };
}

/**
 * Captured resolved-model attribution; older rows remain unknown.
 *
 * A your-key call names the model by its display name. The id is printed
 * only when no name was captured, because a UUID tells a reader nothing the
 * name does not (#2815).
 */
export function billingAttribution(
  data: Record<string, unknown> | null | undefined
): string {
  if (data?.billing_path === 'allowance') return 'Billed to: allowance';
  if (data?.billing_path === 'subscription') return 'Billed to: subscription';
  if (data?.billing_path === 'your_key') {
    const { name, id } = billedModel(data);
    return `Billed to: your key (${name || id || 'model'})`;
  }
  return BILLING_NOT_RECORDED;
}

/**
 * The same line, with the model name linked to its model page.
 *
 * The id falls back to plain text when no name was captured, since the
 * model it names may no longer exist.
 */
export function renderBillingAttribution(
  data: Record<string, unknown> | null | undefined
): TemplateResult | string {
  if (data?.billing_path !== 'your_key') return billingAttribution(data);
  const { name, id } = billedModel(data);
  if (!name || !id) return billingAttribution(data);
  return html`Billed to: your key (<a
      href=${consoleHref(`/console/ai-models/${encodeURIComponent(id)}`)}
      >${name}</a
    >)`;
}
