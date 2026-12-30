import { html, nothing } from 'lit';

export interface PersonalDelivery {
  delivery?: { channel: string; state: string; reason: string | null }[];
  unreachable?: boolean;
}

/** Only destinations for the signed-in viewer are returned by the server. */
export function notificationReceipts(row: PersonalDelivery) {
  const names: Record<string, string> = {
    audience: 'Delivery',
    desktop: 'Browser',
    route_webhook: 'Shared webhook',
    mobile_push: 'Push',
    email: 'Email',
    slack: 'Slack',
    mattermost: 'Mattermost',
    discord: 'Discord',
    teams: 'Teams',
  };
  const reasons: Record<string, string> = {
    off: 'off',
    unconfirmed: 'unconfirmed',
    duplicate: 'another link is in use',
    disconnected: 'not connected',
    closed: 'already closed',
    no_recipients: 'no eligible reviewers',
    muted: 'muted',
    superseded: 'replaced',
    no_longer_needed: 'no longer needed',
    route_removed: 'route removed',
  };
  const labels: Record<string, string> = {
    sent: 'sent',
    pending: 'queued',
    retrying: 'retrying',
    failed: 'failed',
    sending: 'sending',
  };
  if (!row.delivery?.length && !row.unreachable) return nothing;
  return html`<div class="delivery" role="status">
    ${row.unreachable ? html`<strong>No reviewer was reached. Check the route and personal channels.</strong>` : nothing}
    ${
      row.delivery?.length
        ? html`<p>Notifications for you</p>
            <ul
              style="display:flex;flex-wrap:wrap;gap:8px 20px;list-style:none;padding:0"
            >
              ${row.delivery.map((record) => html`<li>${names[record.channel] ?? record.channel} · ${labels[record.state] ?? reasons[record.reason ?? ''] ?? 'skipped'}</li>`)}
            </ul>`
        : nothing
    }
  </div>`;
}
