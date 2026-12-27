/**
 * Ending a runtime session and stopping its runner, with the confirmation
 * each needs. One copy, so the session toolbar and the Live header cannot
 * promise different things about the same action. The server decides who may:
 * `manage_runtime_sessions` to end, `execute_flows` to stop a runner.
 */
import {
  getRuntimeSessionEndEffect,
  stopRunnerSession,
  updateAccountRuntimeSession,
  updateAccountAgent,
} from '../api';
import { agentLifecycleReason } from '../actions/agent-actions';
import type { RuntimeSessionEndEffect } from '../types';
import { confirmDialog, showToast } from './confirm-dialog';

export interface EndableSession {
  id: string;
  title: string;
  /** `runner_session` is hosted on a person's runner. */
  source: string | null | undefined;
}

type OutlivingAgent = NonNullable<RuntimeSessionEndEffect['agent']>;

/** What came of the question. A changed mind is null. */
export type SessionEnding =
  | {
      done: 'ended';
      /** The agent whose key keeps working, so the session may open again. */
      agent: OutlivingAgent | null;
      message: string;
    }
  | { done: 'paused'; agent: OutlivingAgent; message: string };

/** Pause an agent from a session, and say what that does. */
export async function pauseAgent(
  agent: OutlivingAgent,
  surface: string
): Promise<string> {
  await updateAccountAgent(agent.id, {
    lifecycle_action: 'suspend',
    reason: agentLifecycleReason('suspend', surface),
  });
  return `${agent.name} is paused. Preloop refuses its calls until someone resumes it.`;
}

/**
 * Ask, then end the session. When the agent has a key of its own, ending
 * stops nothing: the next call opens the session again. The dialog says so
 * and offers to pause the agent instead.
 *
 * @returns Null when the person changed their mind. A refusal throws.
 */
export async function confirmEndSession(
  session: EndableSession,
  reason: string
): Promise<SessionEnding | null> {
  const effect = await getRuntimeSessionEndEffect(session.id).catch(() => null);
  const keeps = effect?.key_keeps_working ?? null;
  const agent = keeps ? (effect?.agent ?? null) : null;
  let pause = false;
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
        ? 'The agent on your runner is asked to stop and the session ends. Keys issued for this session are revoked. What it did so far stays.'
        : agent
          ? `This does not stop ${agent.name}. Its own key keeps working, and its next call opens the session again. ${
              agent.can_pause
                ? 'Pause the agent to refuse every call it makes through Preloop.'
                : 'To stop it, ask someone who manages this agent to pause it.'
            }`
          : keeps === false
            ? 'Keys issued for this session are revoked, so the agent cannot call Preloop with them again. What it did so far stays.'
            : 'Keys issued for this session are revoked. Any other key the agent uses keeps working, and its next call opens the session again.',
    confirmLabel: 'End session',
    variant: 'danger',
    alternative: agent?.can_pause
      ? { label: 'Pause agent', onChoose: () => (pause = true) }
      : undefined,
  });
  if (pause && agent)
    return {
      done: 'paused',
      agent,
      message: await pauseAgent(agent, 'the End session question'),
    };
  if (!confirmed) return null;
  await updateAccountRuntimeSession(session.id, { action: 'end', reason });
  return {
    done: 'ended',
    agent,
    message: agent
      ? `Session ended. ${agent.name} can still call: its own key keeps working.`
      : keeps === false
        ? 'Session ended.'
        : 'Session ended. A key of its own would keep working.',
  };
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
