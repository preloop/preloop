import { expect } from '@open-wc/testing';
import { latestConversationFor } from './agent-sessions-api';
import {
  mockApi,
  signInForTest,
  type MockApi,
} from './test-helpers/capability-api';

const AGENT = '00000000-0000-4000-8000-000000000001';
const OTHER = '00000000-0000-4000-8000-000000000002';

function item(agentId: string, sessionId: string) {
  return {
    runtime_session_id: sessionId,
    managed_agent_id: agentId,
    agent_kind: 'codex',
    agent_name: 'Example agent',
    title: 'Example',
    live: false,
    status: 'idle',
    last_activity_at: '2026-01-01T00:00:00Z',
    latest_seq: 0,
    queued_prompts: 0,
    control_online: false,
    control_offline_reason: null,
  };
}

describe('latestConversationFor', () => {
  let api: MockApi;
  beforeEach(() => signInForTest());
  afterEach(() => {
    api?.restore();
    localStorage.clear();
  });

  it("asks the server for this agent's latest conversation only", async () => {
    api = mockApi({
      routes: [
        {
          path: '/api/v1/agent-sessions',
          body: { items: [item(AGENT, 'session-latest')], next_cursor: null },
        },
      ],
    });
    expect(await latestConversationFor(AGENT)).to.equal('session-latest');
    const [call] = api.callsTo('/api/v1/agent-sessions');
    const query = new URLSearchParams(call.search);
    expect(query.get('managed_agent_id')).to.equal(AGENT);
    expect(query.get('status')).to.equal('all');
    expect(query.get('limit')).to.equal('1');
  });

  it("ignores another agent's row from a server without the filter", async () => {
    api = mockApi({
      routes: [
        {
          path: '/api/v1/agent-sessions',
          body: { items: [item(OTHER, 'session-other')], next_cursor: null },
        },
      ],
    });
    expect(await latestConversationFor(AGENT)).to.equal(null);
  });
});
