import type { ManagedAgentSummary } from '../../types';
import {
  getConsoleSnapshotScope,
  removeConsoleSnapshots,
} from '../../utils/console-snapshot';

// Older snapshots dropped the refusal and coverage markers.
export const AGENT_SNAPSHOT_PREFIX = 'agents-list-v2:';

export async function forgetAgentSnapshots(): Promise<void> {
  removeConsoleSnapshots(
    await getConsoleSnapshotScope(),
    AGENT_SNAPSHOT_PREFIX
  );
}

export function agentUsageRead(agent: ManagedAgentSummary): boolean {
  return !agent.is_shared && agent.usage_computed !== false;
}
