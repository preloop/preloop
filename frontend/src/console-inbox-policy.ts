import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import { SectionRefused, type ConsoleReadCache } from './console-read-cache';
import { currentConsoleSession } from './console-session';
import { hasPermission } from './permissions';

// The review component invalidates this resource on decisions and refusals.
// Never put a summary in the cache slot used to confirm a full proposal.
const previewKey = {
  resource: REST_API_PREFIX + '/policies/proposals',
  filters: { preview: true },
};

export interface PolicyPreview {
  count: number;
  partial: boolean;
  first?: { id: string; loosens: boolean };
  expires?: number;
  failed?: boolean;
}

export function policyReviewLabel({ count, partial }: PolicyPreview): string {
  return `${partial ? 'At least ' : ''}${count} policy review${count === 1 ? '' : 's'}`;
}

export function canPreviewPolicies(
  cache?: ConsoleReadCache
): cache is ConsoleReadCache {
  const session = currentConsoleSession();
  return (
    !!session?.enabled &&
    session.cache === cache &&
    session.permissions !== undefined &&
    hasPermission(session.permissions, 'manage_policies')
  );
}

export function policyPreview(
  cache?: ConsoleReadCache
): PolicyPreview | undefined {
  if (!canPreviewPolicies(cache)) return;
  const preview = cache.peek<PolicyPreview>(previewKey)?.value;
  if (!preview?.expires || preview.expires > Date.now()) return preview;
}

/** One bounded page for discovery. The server has no proposal count endpoint. */
async function load(
  cache: ConsoleReadCache,
  signal: AbortSignal
): Promise<PolicyPreview> {
  if (!canPreviewPolicies(cache)) throw new SectionRefused();
  const response = await fetchWithAuth(previewKey.resource + '?offset=0', {
    passive: true,
    signal,
    cache: 'no-store',
    retryAuth: false,
    isCurrent: () => canPreviewPolicies(cache),
  });
  if ([401, 403, 404].includes(response.status)) throw new SectionRefused();
  if (!response.ok) throw new Error();
  const page: unknown = await response.json();
  if (!Array.isArray(page)) throw new Error();
  if (!canPreviewPolicies(cache)) throw new SectionRefused();
  const ids = new Set<string>();
  const preview: PolicyPreview = { count: 0, partial: page.length >= 50 };
  for (const row of page) {
    if (
      row?.kind !== 'policy_change' ||
      row.status !== 'pending' ||
      typeof row.id !== 'string' ||
      !row.id.trim() ||
      ids.has(row.id)
    )
      continue;
    const expires = Date.parse(row.expires_at);
    if (!(expires > Date.now())) continue;
    ids.add(row.id);
    preview.first ??= { id: row.id, loosens: row.summary?.loosens === true };
    preview.expires = Math.min(preview.expires ?? expires, expires);
  }
  preview.count = ids.size;
  return preview;
}

export async function readPolicyPreview(
  cache: ConsoleReadCache,
  signal?: AbortSignal
): Promise<void> {
  try {
    await cache.read(
      previewKey,
      async (request) => {
        try {
          return await load(cache, request);
        } catch (error) {
          if (error instanceof SectionRefused || request.aborted) throw error;
          return { count: 0, partial: true, failed: true };
        }
      },
      signal
    ).refresh;
  } catch (error) {
    if (error instanceof SectionRefused) cache.invalidate(previewKey.resource);
  }
}
