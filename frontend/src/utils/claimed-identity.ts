import { html, type TemplateResult } from 'lit';

/**
 * A person credited only because a Claude seat claimed their email. The
 * claim is the seat's own word until the gateway or an admin verifies it.
 */
export const CLAIMED_TITLE =
  'Claimed by a Claude seat with this email; not verified yet.';

/** The "claimed" badge shown next to a person's name. */
export function claimedBadge(): TemplateResult {
  return html`<sl-badge
    class="claimed"
    variant="neutral"
    pill
    title=${CLAIMED_TITLE}
    data-claimed
    >claimed</sl-badge
  >`;
}

/** A person's name as plain text, for exports: "Jane Doe (claimed)". */
export function claimedName(name: string, claimed?: boolean): string {
  return claimed ? `${name} (claimed)` : name;
}
