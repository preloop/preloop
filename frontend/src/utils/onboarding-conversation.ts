import {
  ApiError,
  fetchWithAuth,
  getUserProfile,
  hasConsoleIdentity,
} from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { OnboardingTarget } from '../components/agent-ask';
import type { AgentAccess } from '../components/preloop-agent-panel';
import {
  currentConsoleSession,
  matchesConsoleReader,
  onboardingScope,
} from '../console-session';
import { hasPermission } from '../permissions';
import { sameEditorGrants } from './editor-session';
import {
  conversationCanSend,
  type FlowConversation,
} from './flow-conversations';
import { isUuid } from './records-format';

type Admission = AgentAccess & {
  flow_id: string;
  model_id: string;
  onboarding_revision: string;
};

function validId(id: unknown): id is string {
  return typeof id === 'string' && id.length === 36 && isUuid(id);
}

export function validRevision(value: unknown): value is string {
  return typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
}

function positive(value: unknown): boolean {
  return (
    (typeof value === 'number' || typeof value === 'string') &&
    Number.isFinite(Number(value)) &&
    Number(value) > 0
  );
}

/** Start may never fall back to the ordinary agent or an account model. */
function eligible(access: AgentAccess): access is Admission {
  return (
    access?.available === true &&
    access.reason === 'available' &&
    access.enabled === true &&
    access.hosted === true &&
    access.can_models === true &&
    access.can_sessions === true &&
    access.model_source === 'built_in' &&
    access.model_status === 'ready' &&
    validId(access.flow_id) &&
    validId(access.model_id) &&
    validRevision(access.onboarding_revision) &&
    positive(access.daily_usd) &&
    positive(access.remaining_usd)
  );
}

export function canAskFromStart(scope: string): boolean {
  const session = currentConsoleSession();
  return (
    !!scope &&
    scope === onboardingScope() &&
    !!session &&
    (session.permissions === null || Array.isArray(session.permissions)) &&
    [
      'view_ai_models',
      'view_runtime_sessions',
      'view_flows',
      'execute_flows',
    ].every((p) => hasPermission(session.permissions, p))
  );
}

/** Read the human-only admission again on entry and before every Send. */
export async function readOnboardingAccess(
  scope: string,
  signal?: AbortSignal
): Promise<Admission | null> {
  const session = currentConsoleSession();
  if (!session || !canAskFromStart(scope)) return null;
  const profile = await getUserProfile();
  const current = () =>
    !signal?.aborted &&
    session.cache === currentConsoleSession()?.cache &&
    canAskFromStart(scope) &&
    hasConsoleIdentity(profile) &&
    matchesConsoleReader(profile) &&
    sameEditorGrants(profile.permissions, session.permissions);
  if (!current()) return null;
  const response = await fetchWithAuth(REST_API_PREFIX + '/agent/eligibility', {
    cache: 'no-store',
    signal,
    passive: true,
    isCurrent: current,
    retryAuth: false,
  });
  if (!response.ok)
    throw new ApiError('Could not check the Preloop agent.', response.status);
  const access: AgentAccess = await response.json();
  return current() && eligible(access) ? access : null;
}

export function matchesTarget(
  access: AgentAccess | null,
  target: OnboardingTarget
): access is Admission {
  return (
    !!access &&
    eligible(access) &&
    access.flow_id === target.flowId &&
    (target.modelId === undefined || target.modelId === access.model_id) &&
    access.onboarding_revision === target.revision
  );
}

export function matchesThread(
  thread: FlowConversation,
  target: OnboardingTarget
): boolean {
  return (
    validId(target.conversationId) &&
    validId(target.flowId) &&
    thread?.id === target.conversationId &&
    thread.builtin_agent === true &&
    thread.flow_id === target.flowId &&
    thread.owner_user_id ===
      currentConsoleSession()?.cache.scope.effectivePerson &&
    validRevision(target.revision) &&
    thread.onboarding_revision === target.revision
  );
}

/** Re-read the owner-checked header without walking or caching prior messages. */
export async function readOnboardingThread(
  target: OnboardingTarget,
  current: () => boolean
): Promise<FlowConversation> {
  const id = target.conversationId;
  if (!validId(id) || !current()) throw new ApiError('Chat unavailable.', 409);
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/flow-conversations/' + id + '?after_turn=2147483647',
    {
      cache: 'no-store',
      passive: true,
      isCurrent: current,
      retryAuth: false,
    }
  );
  if (!response.ok) throw new ApiError('Chat unavailable.', response.status);
  const thread: FlowConversation = await response.json();
  if (!current() || !matchesThread(thread, target) || thread.can_write !== true)
    throw new ApiError('Chat unavailable.', 409);
  return thread;
}

/** The distinct sources also make both requests fail closed on older servers. */
export async function sendOnboardingTurn(
  scope: string,
  target: OnboardingTarget,
  reviewed: AgentAccess,
  body: {
    message: string;
    request_id: string;
    input_source: 'typed' | 'voice';
  },
  current: () => boolean
): Promise<FlowConversation> {
  const changed = () =>
    new ApiError('Access changed. Review your conversation again.', 409);
  const access = await readOnboardingAccess(scope);
  if (
    !current() ||
    !matchesTarget(access, target) ||
    access.model_id !== reviewed.model_id ||
    Number(access.remaining_usd) !== Number(reviewed.remaining_usd)
  )
    throw changed();
  const id = target.conversationId;
  if (id) {
    const thread = await readOnboardingThread(target, current);
    if (!conversationCanSend(thread) || !(thread.turns < thread.max_turns))
      throw changed();
  }
  if (!current() || !canAskFromStart(scope)) throw changed();
  const response = await fetchWithAuth(
    REST_API_PREFIX +
      (id
        ? '/flow-conversations/' + id + '/messages'
        : '/flows/' + encodeURIComponent(access.flow_id) + '/conversations'),
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      noReplay: true,
      retryAuth: false,
      isCurrent: current,
      body: JSON.stringify({
        ...body,
        ...(!id && { origin: 'console' }),
        input_source:
          body.input_source === 'voice'
            ? 'onboarding_voice'
            : 'onboarding_typed',
        onboarding_revision: target.revision,
      }),
    }
  );
  if (!response.ok)
    throw new ApiError('Could not send this message.', response.status);
  const result: FlowConversation = await response.json();
  if (
    !matchesThread(result, { ...target, conversationId: id ?? body.request_id })
  )
    throw changed();
  return result;
}
