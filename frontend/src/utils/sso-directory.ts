/** Plain words for the directory sync card: codes in, sentences out. */
import type {
  DirectoryCheck,
  DirectoryCounts,
  DirectoryPreviewRow,
  DirectorySync,
  SsoConnection,
} from '../services/sso-api';

const GOOGLE_ISSUER = 'https://accounts.google.com';

const REASONS: Record<string, string> = {
  auth_rejected:
    'Google rejected the service account key. Upload a new key, or check that the account still exists.',
  permission_denied:
    'The service account may not read this directory. Check its admin role and the customer ID.',
  rate_limited: 'Google is limiting requests. The next check tries again.',
  unreachable: 'Google could not be reached. The next check tries again.',
  bad_response:
    'Google sent an answer Preloop could not read. The next check tries again.',
  config_incomplete:
    'Settings are incomplete. Add a service account key and a customer ID.',
};

export const directoryReason = (code: string | null): string =>
  (code && REASONS[code]) || 'The check failed for an unknown reason.';

export const CHECK_LABELS: Record<DirectoryCheck['name'], string> = {
  token: 'Sign in as the service account',
  read_users: 'Read users',
  read_groups: 'Read groups',
};

export const CHANGE_LABELS: Record<DirectoryPreviewRow['change'], string> = {
  remove: 'Would lose access',
  restore: 'Would regain access',
  roles: 'Roles or teams would change',
  unmatched: 'Not found in Google, kept',
  owner_skipped: 'Owner, kept',
};

export const STATE_LABELS: Record<DirectoryPreviewRow['state'], string> = {
  active: 'Active',
  suspended: 'Suspended',
  archived: 'Archived',
  deleted: 'Deleted',
  unmatched: 'Not found',
};

const people = (count: number): string =>
  `${count} ${count === 1 ? 'person' : 'people'}`;

export function previewSummary(counts: DirectoryCounts): string {
  return (
    `Would remove ${counts.offboard_count ?? 0}, ` +
    `would restore ${counts.restore_count ?? 0}, ` +
    `would change roles for ${counts.role_change_count ?? 0}, ` +
    `${counts.unmatched_count ?? 0} not found in Google.`
  );
}

/** What applying the plan does right away, for the confirm dialogs. */
export const removalSentence = (counts: DirectoryCounts): string =>
  `${people(counts.offboard_count ?? 0)} would lose access now: their sessions end and their API keys are revoked.`;

export function resultSummary(counts: DirectoryCounts): string {
  const parts = [`${people(counts.governed_count ?? 0)} checked`];
  for (const [key, label] of [
    ['offboard_count', 'removed'],
    ['restore_count', 'restored'],
    ['role_change_count', 'role changes'],
    ['unmatched_count', 'not found in Google'],
    ['group_missing_count', 'mapped groups missing'],
    ['owner_skipped_count', 'owners kept'],
    ['seat_refused_count', 'not restored, no free seat'],
  ] as const)
    if (counts[key]) parts.push(`${counts[key]} ${label}`);
  return parts.join(', ');
}

/** One status word per sync, the most urgent first. */
export function directoryState(sync: DirectorySync): {
  label: string;
  tone: 'success' | 'warning' | 'neutral';
} {
  if (!sync.enabled) return { label: 'Off', tone: 'neutral' };
  if (sync.hold_reason) return { label: 'On hold', tone: 'warning' };
  if (sync.stale_applied_at) return { label: 'Out of date', tone: 'warning' };
  if (sync.last_error_code) return { label: 'Check failed', tone: 'warning' };
  return sync.mode === 'enforce'
    ? { label: 'Automatic removal on', tone: 'success' }
    : { label: 'Preview only', tone: 'neutral' };
}

/** Whether to offer setup: Google over OIDC, or SAML, whose IdP is not named. */
export const canUseDirectory = (row: SsoConnection): boolean =>
  row.protocol === 'saml' ||
  row.oidc_issuer?.replace(/\/+$/, '') === GOOGLE_ISSUER;

/**
 * Reads the chosen key file as text for one write-only request.
 *
 * @throws Error with safe text when it is not a service account key.
 */
export async function readServiceAccountKey(file: File): Promise<string> {
  const refusal = new Error(
    'Choose the JSON key file of a Google service account.'
  );
  if (file.size > 64 * 1024) throw refusal;
  const text = await file.text();
  let key: unknown;
  try {
    key = JSON.parse(text);
  } catch {
    throw refusal;
  }
  const fields = key as Record<string, unknown> | null;
  if (
    !fields ||
    fields.type !== 'service_account' ||
    typeof fields.client_email !== 'string' ||
    typeof fields.private_key !== 'string'
  )
    throw refusal;
  return text;
}
