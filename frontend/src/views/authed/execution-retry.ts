import {
  canRetryExecution,
  confirmRetryExecution,
  isManualRepair,
  retryChildId,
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
import { preparedConsoleFrame } from '../../utils/console-preferences';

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
  const member = currentUserProfile() ?? preparedConsoleFrame()?.profile;
  return () => {
    const session = currentConsoleSession();
    if (
      !login ||
      login !== getConsoleReaderIdentity() ||
      session?.cache !== cache ||
      !allowed(permissions) ||
      (Array.isArray(permissions) && session?.permissions === null)
    )
      return false;
    const profile = currentUserProfile();
    if (
      profile &&
      (!matchesConsoleReader(profile) ||
        !allowed(profile.permissions) ||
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
  failure_cause?: string | null;
}

interface RetryFlow {
  id: string;
  name?: string;
  agent_type?: string | null;
  ai_model_name?: string | null;
}

interface RetryContext {
  signal: AbortSignal;
  current: () => boolean;
  readOnly?: () => boolean;
  starting?: () => void;
  submitted?: () => void;
  open: (id: string) => void;
  fail: (message: string) => void;
  refresh?: () => void;
}

/** One confirmation and one non-replayable request, both for the displayed run. */
export async function retryDisplayedRun(
  row: RetryRow,
  flow: RetryFlow,
  context: RetryContext
): Promise<void> {
  const { id, flow_id, status } = row;
  const { signal, current, readOnly } = context;
  const manualRepair = isManualRepair(row);
  const valid = () =>
    !signal.aborted &&
    current() &&
    row.id === id &&
    row.flow_id === flow_id &&
    flow.id === flow_id &&
    row.status === status &&
    manualRepair === isManualRepair(row) &&
    canRetryExecution(row, readOnly?.());
  if (!valid()) return;
  try {
    const confirmed = await confirmRetryExecution(
      {
        manualRepair,
        status,
        flow_name: flow.name || row.flow_name,
        agent_type: flow.agent_type,
        model_name: flow.ai_model_name,
        failure_category: row.failure_category,
        failure_cause: row.failure_cause,
      },
      signal
    );
    if (!confirmed || !valid()) return;
    if (!currentConsoleSession() && !currentUserProfile()) {
      await getUserProfile();
      if (!currentUserProfile() || !valid()) return;
    }
    context.starting?.();
    const result = await retryFlowExecution(id, valid);
    if (!valid()) return;
    const child = retryChildId(row, result);
    context.submitted?.();
    if (!child) {
      context.fail(
        'The retry did not return a new run. Check the executions list.'
      );
      context.refresh?.();
      return;
    }
    context.open(child);
  } catch (error) {
    if (valid())
      context.fail(
        error instanceof Error ? error.message : 'Could not retry the run'
      );
  }
}
