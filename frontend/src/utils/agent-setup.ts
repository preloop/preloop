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
  /** A tools-only agent whose key was used: it has nothing left to set up. */
  tools_connected?: boolean;
}

export function needsAgentSetup(agent: SetupAgent): boolean {
  if (agent.onboarding_state === 'waiting_for_local_config') return true;
  if (agent.onboarding_state !== 'incomplete') return false;
  if (agent.tools_connected) return false;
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

/**
 * Copy-ready connection snippets. Neither contains the key: a snippet gets
 * pasted into chats and tickets, and the key is shown once beside it.
 */
export function connectSnippets(endpoint: string): {
  client: string;
  terminal: string;
} {
  const client = JSON.stringify(
    {
      mcpServers: {
        preloop: {
          type: 'http',
          url: endpoint,
          headers: { Authorization: 'Bearer ${PRELOOP_API_KEY}' },
        },
      },
    },
    null,
    2
  );
  const quoted = endpoint.replace(/'/g, `'\\''`);
  const terminal = [
    `export PRELOOP_API_KEY='paste the key here'`,
    `curl -sS '${quoted}' \\`,
    `  -H "Authorization: Bearer $PRELOOP_API_KEY" \\`,
    `  -H 'Content-Type: application/json' \\`,
    `  -H 'Accept: application/json, text/event-stream' \\`,
    `  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'`,
  ].join('\n');
  return { client, terminal };
}
