import type { ProposalPreview } from './components/rule-proposal-summary';
import {
  policyProposalPage,
  policyProposalsEndpoint,
} from './policy-proposals-api';
import { SectionRefused, type ConsoleReadCache } from './console-read-cache';
import { currentConsoleSession } from './console-session';
import { hasPermission } from './permissions';

// The review component invalidates this resource on decisions and refusals.
// Never put a summary in the cache slot used to confirm a full proposal.
const previewKey = {
  resource: policyProposalsEndpoint,
  filters: { preview: true },
};

export interface PolicyPreview {
  count: number;
  partial: boolean;
  proposals?: ProposalPreview[];
  first?: { id: string; loosens: boolean };
  expires?: number;
  failed?: boolean;
}

export function policyReviewLabel({ count, partial }: PolicyPreview): string {
  return `${partial ? 'At least ' : ''}${count} rule review${count === 1 ? '' : 's'}`;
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
  const { pending, partial } = await policyProposalPage({
    signal,
    retryAuth: false,
    isCurrent: () => canPreviewPolicies(cache),
  });
  if (!canPreviewPolicies(cache)) throw new SectionRefused();
  const preview: PolicyPreview = { count: pending.length, partial };
  if (pending.length)
    preview.proposals = pending.map(
      ({
        id,
        status,
        expires_at,
        proposer_name,
        effect,
        submitted_at,
        simulation,
        summary,
      }) => ({
        id,
        status,
        expires_at,
        proposer_name,
        effect,
        submitted_at,
        simulation,
        summary,
      })
    );
  for (const row of pending) {
    const expires = Date.parse(row.expires_at);
    preview.first ??= { id: row.id, loosens: row.summary?.loosens === true };
    preview.expires = Math.min(preview.expires ?? expires, expires);
  }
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
