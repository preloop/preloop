import { getUserProfile, onApiCachesInvalidated } from '../../api';
import { subscribeConsolePreferences } from '../../utils/console-preferences';
import { currentConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
import type { ManagedAgentSummary } from '../../types';
import {
  type ConsoleSnapshotScope,
  getConsoleSnapshotScope,
  removeConsoleSnapshot,
  removeConsoleSnapshots,
} from '../../utils/console-snapshot';

// Older snapshots dropped the refusal and coverage markers.
export const AGENT_SNAPSHOT_PREFIX = 'agents-list-v2:';

/** Invalidate old readers too, using the scope captured before the request. */
export function forgetAgentSnapshots(
  scope: ConsoleSnapshotScope | null,
  filter?: string
): void {
  for (const prefix of ['agents-list-v1:', AGENT_SNAPSHOT_PREFIX]) {
    if (filter) removeConsoleSnapshot(scope, prefix + filter);
    else removeConsoleSnapshots(scope, prefix);
  }
}

export interface AgentAccess {
  scope: ConsoleSnapshotScope | null;
  canList: boolean;
  canReadSessions: boolean;
  canSpend: boolean;
}

/** The frame is optional. Only a verified profile can establish legacy OSS
 * access. The scoped read shares the same auth request and checks rotation. */
export async function readAgentAccess(): Promise<AgentAccess> {
  const [scope, profile] = await Promise.all([
    getConsoleSnapshotScope(),
    getUserProfile().catch(() => null),
  ]);
  const session = currentConsoleSession();
  const permissions = profile?.permissions;
  const verified =
    !!scope &&
    !!profile &&
    (permissions == null ||
      (Array.isArray(permissions) &&
        permissions.every((p) => typeof p === 'string'))) &&
    (!session ||
      (session.cache.scope.account === profile.account_id &&
        session.cache.scope.effectivePerson === profile.id));
  const allows = (permission: string): boolean =>
    verified &&
    hasPermission(permissions, permission) &&
    (!session || hasPermission(session.permissions, permission));
  return {
    scope,
    canList: allows('view_agents'),
    canReadSessions: allows('view_runtime_sessions'),
    canSpend: allows('view_cost'),
  };
}

/** A permission revision can retire a mounted frame without a sign-out. */
export function watchAgentAccess(
  reset: (reason?: 'refresh') => void
): () => void {
  const stopAuth = onApiCachesInvalidated(reset);
  let stopped = false;
  let cache = currentConsoleSession()?.cache;
  let stopFrame = cache?.onDispose(retired);
  function retired(): void {
    reset();
    // setConsoleSession disposes the old cache before publishing its successor.
    queueMicrotask(bindFrame);
  }
  function bindFrame(): void {
    const next = currentConsoleSession()?.cache;
    if (stopped || cache === next) return;
    stopFrame?.();
    cache = next;
    stopFrame = cache?.onDispose(retired);
  }
  const stopPreferences = subscribeConsolePreferences((reason) => {
    bindFrame();
    if (reason === 'reset') reset();
  });
  return () => {
    stopped = true;
    stopAuth();
    stopFrame?.();
    stopPreferences();
  };
}

/** Apply both the profile restriction and the independent server veto before
 * a row enters display state, sorting, subscription arithmetic or storage. */
export function visibleAgent(
  agent: ManagedAgentSummary,
  allowed: boolean
): ManagedAgentSummary {
  const withheld = !allowed || !!agent.cost_withheld || !!agent.is_shared;
  if (!withheld && agentUsageRead(agent)) return agent;
  return {
    ...agent,
    cost_withheld: withheld,
    estimated_cost: null,
    cost_unpriced_requests: null,
    subscription_usage: null,
    subscription_usage_computed: false,
  };
}

export function agentUsageRead(agent: ManagedAgentSummary): boolean {
  return !agent.is_shared && agent.usage_computed !== false;
}
