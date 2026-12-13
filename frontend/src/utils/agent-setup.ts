/** The guide also receives older summaries with only onboarding_state. */
export interface SetupAgent {
  id?: string;
  onboarding_state?: string | null;
  enrolled_via?: string;
  total_requests?: number;
  last_request_at?: string | null;
  lifecycle_state?: string;
  is_shared?: boolean;
  read_only?: boolean;
}

export function needsAgentSetup(agent: SetupAgent): boolean {
  if (agent.onboarding_state === 'waiting_for_local_config') return true;
  if (agent.onboarding_state !== 'incomplete') return false;
  // SDK registrations do not have a CLI enrollment. Their state can stay
  // incomplete even after the gateway recorded a request.
  return !(
    agent.enrolled_via === 'operator_registration' &&
    (Boolean(agent.last_request_at) || (agent.total_requests ?? 0) > 0)
  );
}

export function canResumeSetup(agent: SetupAgent): boolean {
  return (
    !agent.is_shared &&
    !agent.read_only &&
    (!agent.lifecycle_state || agent.lifecycle_state === 'active') &&
    needsAgentSetup(agent)
  );
}

export function setupUrl(id: string): string {
  return `/console/agents/${encodeURIComponent(id)}?tab=credentials`;
}

/** Keep secrets out of the copyable example, including on a later visit. */
export function gatewayExample(baseUrl: string, model: string | null): string {
  return `import os
from uuid import uuid4
from openai import OpenAI

client = OpenAI(
    base_url=${JSON.stringify(baseUrl)},
    api_key=os.environ["PRELOOP_GATEWAY_KEY"],
)
reply = client.chat.completions.create(
    model=${JSON.stringify(model || 'your-model-alias')},
    messages=[{"role": "user", "content": "Reply only with OK."}],
    extra_headers={"X-Preloop-Session-Id": str(uuid4())},
)
print(reply.choices[0].message.content)`;
}
