import { html, type TemplateResult } from 'lit';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';

export type StatusTone = 'success' | 'warning' | 'danger' | 'neutral';

/** Status chips reserve the primary colour for actions and links. */
export function statusBadge(
  text: string | TemplateResult,
  tone: StatusTone = 'neutral'
): TemplateResult {
  switch (tone) {
    case 'success':
      return html`<sl-badge class="chip" pill variant="success"
        >${text}</sl-badge
      >`;
    case 'warning':
      return html`<sl-badge class="chip" pill variant="warning"
        >${text}</sl-badge
      >`;
    case 'danger':
      return html`<sl-badge class="chip" pill variant="danger"
        >${text}</sl-badge
      >`;
    default:
      return html`<sl-badge class="chip" pill variant="neutral"
        >${text}</sl-badge
      >`;
  }
}
