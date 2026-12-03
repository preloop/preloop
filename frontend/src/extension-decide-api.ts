/**
 * Record one account-wide extension decision with the reason for it.
 *
 * `setExtensionApproval` keeps whatever note was stored before; a decision
 * made from an extension page states its own reason, so this writes the
 * note given here and keeps only the stored version constraint.
 */
import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import {
  invalidateVersionConstraints,
  type ApproveOptions,
  type ExtensionKey,
} from './extension-inventory-api';

const path = (
  key: Pick<ExtensionKey, 'agent_kind' | 'extension_kind' | 'extension_id'>
) =>
  `${REST_API_PREFIX}/agents/extension-approvals/${[
    key.agent_kind,
    key.extension_kind,
    key.extension_id,
  ]
    .map(encodeURIComponent)
    .join('/')}`;

export async function decideExtension(
  key: Pick<ExtensionKey, 'agent_kind' | 'extension_kind' | 'extension_id'>,
  approval_state: 'approved' | 'unapproved',
  note: string | null,
  options: Omit<ApproveOptions, 'note'> = {}
): Promise<void> {
  invalidateVersionConstraints();
  const current = await fetchWithAuth(path(key));
  if (!current.ok && current.status !== 404)
    throw new Error(`Extension request failed (${current.status})`);
  const existing: { version_constraint?: string | null } | null = current.ok
    ? await current.json()
    : null;
  const response = await fetchWithAuth(path(key), {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      approval_state,
      version_constraint: existing?.version_constraint ?? null,
      note: note?.trim() || null,
      ...(options.contentScope ? { content_scope: options.contentScope } : {}),
      ...(options.keepExistingPins ? { keep_existing_pins: true } : {}),
    }),
  });
  if (!response.ok)
    throw new Error(
      response.status === 403
        ? 'You do not have permission to decide on extensions.'
        : 'The decision could not be saved. Try again.'
    );
}
