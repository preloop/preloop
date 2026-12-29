import { nextFrame } from '@open-wc/testing';
import type { AgentsView } from '../views/authed/agents-view';

/** One agent of a synthetic fleet, the most recently seen first. */
export function exampleAgent(index: number) {
  return {
    id: `agent-${index}`,
    // Every seventh name and tag set is long, so rows differ in height.
    display_name:
      index % 7 === 3
        ? `Example agent ${index} with a much longer name than the others have`
        : `Example agent ${index}`,
    agent_kind: 'claude_code',
    session_source_type: 'claude_code',
    session_source_id: `source-${index}`,
    lifecycle_state: 'active',
    tags: index % 7 === 3 ? { team: 'platform', region: 'europe-west' } : {},
    total_requests: index,
    estimated_cost: 0,
    last_seen_at: new Date(Date.UTC(2026, 0, 2) - index * 60_000).toISOString(),
    mcp_proxy_configured: true,
    model_gateway_configured: true,
  };
}

/** Waits until the rows near the screen are drawn and measured. */
export async function settleAgents(view: AgentsView): Promise<void> {
  for (let i = 0; i < 3; i++) {
    await view.updateComplete;
    await view.shadowRoot!.querySelector('data-table')?.updateComplete;
    await nextFrame();
  }
}
