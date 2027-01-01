import { html, nothing } from 'lit';

export interface PersonalDelivery {
  wake_state?: string | null;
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
  const summary: Record<string, string> = {
    sent: 'sent in summary',
    pending: 'queued for summary',
    sending: 'sending summary',
  };
  const status = (state: string, reason: string | null) => {
    if (reason === 'summary' && summary[state]) return summary[state];
    return labels[state] ?? reasons[reason ?? ''] ?? 'skipped';
  };
  const agentStatus: Record<string, string> = {
    registered: 'The agent will be notified',
    sending: 'Notifying the agent…',
    retrying: 'Agent notification failed. Retrying…',
    delivered: 'Agent notification delivered',
    failed: 'Agent notification not delivered',
  };
  if (!row.delivery?.length && !row.unreachable && !row.wake_state)
    return nothing;
  return html`<div class="delivery" role="status">
    ${row.wake_state ? html`<p><strong>${agentStatus[row.wake_state]}</strong></p>` : nothing}
    ${row.unreachable ? html`<strong>No reviewer was reached. Check the route and personal channels.</strong>` : nothing}
    ${
      row.delivery?.length
        ? html`<p>Notifications for you</p>
            <ul
              style="display:flex;flex-wrap:wrap;gap:8px 20px;list-style:none;padding:0"
            >
              ${row.delivery.map((record) => html`<li>${names[record.channel] ?? record.channel} · ${status(record.state, record.reason)}</li>`)}
            </ul>`
        : nothing
    }
  </div>`;
}
