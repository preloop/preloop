/**
 * Ending a runtime session and stopping its runner, with the confirmation
 * each needs. One copy, so the session toolbar and the Live header cannot
 * promise different things about the same action. The server decides who may:
 * `manage_runtime_sessions` to end, `execute_flows` to stop a runner.
 */
import { stopRunnerSession, updateAccountRuntimeSession } from '../api';
import { confirmDialog } from './confirm-dialog';

export interface EndableSession {
  id: string;
  title: string;
  /** `runner_session` is hosted on a person's runner. */
  source: string | null | undefined;
}

/**
 * Ask, then end the session.
 *
 * @returns False when the person changed their mind. A refusal throws.
 */
export async function confirmEndSession(
  session: EndableSession,
  reason: string
): Promise<boolean> {
  // DESIGN "Destructive actions": the shared dialog, never window.confirm.
  const confirmed = await confirmDialog({
    title: 'End session',
    message: `End session "${session.title}"?`,
    // What the backend `end` action does (api/endpoints/account.py,
    // update_account_runtime_session): stamp ended_at, deactivate the
    // session's runtime keys, unbind the managed agent, and for a
    // runner-hosted session ask the runner to stop the harness (#1483).
    // Other agent processes are not stopped, so the dialog only promises
    // that for runner sessions.
    detail:
      session.source === 'runner_session'
        ? 'The agent on your runner is asked to stop and the session ends. Its runtime keys are revoked. What it did so far stays.'
        : 'Its runtime keys are revoked and nothing more is recorded. What it did so far stays.',
    confirmLabel: 'End session',
    variant: 'danger',
  });
  if (!confirmed) return false;
  await updateAccountRuntimeSession(session.id, { action: 'end', reason });
  return true;
}

/**
 * Ask, then stop the runner-hosted session: gracefully first, and killing the
 * harness once a stop was already requested.
 *
 * @returns False when the person changed their mind. A refusal throws.
 */
export async function confirmStopRunner(
  session: EndableSession,
  kill: boolean
): Promise<boolean> {
  const confirmed = await confirmDialog(
    kill
      ? {
          title: 'Kill session',
          message: `Kill session "${session.title}" now?`,
          detail:
            'A stop was already requested. Killing ends the agent process on your runner without letting it finish its turn.',
          confirmLabel: 'Kill',
          variant: 'danger',
        }
      : {
          title: 'Stop session',
          message: `Stop session "${session.title}"?`,
          detail:
            'The runner asks the agent to finish its current turn and exit. What it did so far stays.',
          confirmLabel: 'Stop',
          variant: 'danger',
        }
  );
  if (!confirmed) return false;
  await stopRunnerSession(session.id, kill ? 'kill' : 'graceful');
  return true;
}
