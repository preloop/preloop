import { html, nothing } from 'lit';

type HookEvidence = {
  state: string;
  subscription?: string | null;
  delivered_at?: string | null;
};

/** A repository's current refusal takes precedence over a historical event. */
export function hookLabel(row: HookEvidence): string {
  const state = row.subscription || row.state;
  if (state === 'denied' || row.state === 'denied')
    return 'Hook access refused';
  if (state === 'manual' || row.state === 'manual')
    return 'Manual setup required';
  if (row.delivered_at || row.state === 'verified')
    return 'Verified: event received';
  if (state === 'provider') return 'Provider-managed, no event received yet';
  if (state === 'registered') return 'Registered, no event received yet';
  return 'Registration unconfirmed';
}

export interface TrackerStatus {
  auth_type?: string;
  authorization_state?: string | null;
  is_valid: boolean;
  last_validation?: string | null;
  validation_message?: string | null;
}

/**
 * The validation check reads the connection. It says nothing about hooks, so
 * the new console names it as a connection read; the classic page keeps its
 * words.
 */
export function validationStatus(tracker: TrackerStatus, read = false) {
  if (tracker.is_valid)
    return {
      text: read ? 'Connection read passed' : 'Last check passed',
      variant: 'success',
    };
  if (tracker.last_validation || tracker.validation_message)
    return {
      text: read ? 'Connection read failed' : 'Last check failed',
      variant: 'danger',
    };
  return {
    text:
      tracker.auth_type?.toLowerCase() === 'managed_oauth'
        ? 'Not synced yet'
        : read
          ? 'Connection not read yet'
          : 'Not yet checked',
    variant: 'neutral',
  };
}

export function authorizationStatus(state?: string | null) {
  switch (state) {
    case 'connected':
      return { text: 'Authorized', variant: 'success' };
    case 'site_required':
      return { text: 'Choose site', variant: 'warning' };
    case 'workspace_required':
      return { text: 'Choose workspace', variant: 'warning' };
    case 'reconnect_required':
      return { text: 'Reconnect required', variant: 'danger' };
    case 'disconnected':
      return { text: 'Disconnected', variant: 'danger' };
    case 'unavailable':
      return { text: 'Provider unavailable', variant: 'warning' };
    default:
      return { text: 'Authorization unknown', variant: 'neutral' };
  }
}

/** Shared by table, cards and detail: grant authorization never implies sync. */
export function renderTrackerStatus(tracker: TrackerStatus) {
  const validation = validationStatus(tracker);
  const authorization = authorizationStatus(tracker.authorization_state);
  return html`
    ${
      tracker.auth_type?.toLowerCase() === 'managed_oauth'
        ? html`<sl-badge
            class="chip managed-connection"
            data-state=${tracker.authorization_state ?? 'unknown'}
            variant=${authorization.variant as any}
            pill
            >${authorization.text}</sl-badge
          >`
        : nothing
    }
    <sl-badge
      class="chip tracker-validation"
      variant=${validation.variant as any}
      pill
      title=${tracker.last_validation ? `Last check: ${tracker.last_validation}` : ''}
      >${validation.text}</sl-badge
    >
  `;
}

/** What disconnecting does at the provider, for each confirmation. */
export const WEBHOOKS_REMOVED =
  'Preloop also removes its webhooks there. If one cannot be removed, the audit log names it.';
