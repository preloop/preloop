import {
  canRetryExecution,
  confirmRetryExecution,
  isManualRepair,
  type FlowExecutionActionResource,
} from '../../actions/flow-execution-actions';
import {
  currentUserProfile,
  getUserProfile,
  retryFlowExecution,
} from '../../api';
import {
  currentConsoleSession,
  matchesConsoleReader,
} from '../../console-session';
import { hasPermission, type UserPermissions } from '../../permissions';
import { getConsoleReaderIdentity } from '../../utils/console-auth-identity';

function allowed(permissions: UserPermissions): boolean {
  return (
    permissions !== undefined &&
    hasPermission(permissions, 'view_flows') &&
    hasPermission(permissions, 'execute_flows')
  );
}

/** Keep the row's login and grant, including Classic without preferences. */
export function bindRetryAccess(permissions: UserPermissions): () => boolean {
  const login = getConsoleReaderIdentity();
  const cache = currentConsoleSession()?.cache;
  const member = currentUserProfile();
  return () => {
    const session = currentConsoleSession();
    if (
      !login ||
      login !== getConsoleReaderIdentity() ||
      session?.cache !== cache ||
      !allowed(permissions)
    )
      return false;
    const profile = currentUserProfile();
    if (
      profile &&
      (!matchesConsoleReader(profile) ||
        !allowed(profile.permissions ?? null) ||
        (member &&
          (member.id !== profile.id ||
            member.account_id !== profile.account_id ||
            member.person_id !== profile.person_id ||
            (member.permissions && !profile.permissions))))
    )
      return false;
    return session ? allowed(session.permissions) : !!member?.account_id;
  };
}

interface RetryRow extends FlowExecutionActionResource {
  flow_id: string;
  flow_name?: string | null;
  failure_category?: string | null;
}

interface RetryFlow {
  id: string;
  name?: string;
  agent_type?: string;
  ai_model_name?: string | null;
}

/** One confirmation and one non-replayable request, both for the displayed run. */
export async function retryDisplayedRun(
  row: RetryRow,
  flow: RetryFlow | undefined,
  signal: AbortSignal,
  current: () => boolean,
  readOnly: () => boolean,
  open: (id: string) => void,
  fail: (message: string) => void,
  refresh?: () => void
): Promise<void> {
  const { id, flow_id, status } = row;
  const manualRepair = isManualRepair(row);
  const valid = () =>
    !signal.aborted &&
    current() &&
    row.id === id &&
    row.flow_id === flow_id &&
    flow?.id === flow_id &&
    row.status === status &&
    manualRepair === isManualRepair(row) &&
    canRetryExecution(row, readOnly());
  if (!valid()) return;
  try {
    const confirmed = await confirmRetryExecution(
      {
        manualRepair,
        status,
        flow_name: flow?.name || row.flow_name,
        agent_type: flow?.agent_type,
        model_name: flow?.ai_model_name,
        failure_category: row.failure_category,
      },
      signal
    );
    if (!confirmed || !valid()) return;
    if (!currentConsoleSession() && !currentUserProfile()) {
      await getUserProfile();
      if (!currentUserProfile() || !valid()) return;
    }
    const result = await retryFlowExecution(id, valid);
    if (!valid()) return;
    if (
      typeof result?.id !== 'string' ||
      !result.id.trim() ||
      result.id === id ||
      (result.flow_id != null && result.flow_id !== flow_id)
    ) {
      fail('The retry did not return a new run. Check the executions list.');
      refresh?.();
      return;
    }
    open(encodeURIComponent(result.id));
  } catch (error) {
    if (valid())
      fail(error instanceof Error ? error.message : 'Could not retry the run');
  }
}
