import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './agent-sessions-view';
import type { AgentSessionsView } from './agent-sessions-view';
import { pageTitle } from '../../utils/page-title';

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

const ITEM = {
  runtime_session_id: 'sess-1',
  managed_agent_id: 'agent-1',
  agent_kind: 'claude_code',
  agent_name: 'Claude Code',
  title: 'Fix the failing build',
  status: 'idle',
  live: false,
  last_activity_at: '2026-12-06T10:00:00Z',
  latest_seq: 0,
  queued_prompts: 0,
  control_online: true,
  control_offline_reason: null,
};

describe('agent-sessions-view', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => sinon.restore());

  async function mount(items: unknown[], next: string | null = null) {
    fetchStub.callsFake(async () => jsonResponse({ items, next_cursor: next }));
    const el = document.createElement(
      'agent-sessions-view'
    ) as AgentSessionsView;
    document.body.append(el);
    await waitUntil(() => (el as any).loading === false);
    await el.updateComplete;
    return el;
  }

  it('names the classic tab after the Resume conversations bookmark', async () => {
    const previous = document.title;
    const el = await mount([]);
    try {
      expect(document.title).to.equal(pageTitle('Resume conversations'));
      expect(el.shadowRoot!.querySelector('h1')?.textContent).to.equal(
        'Resume conversations'
      );
      expect(
        el.shadowRoot!.querySelector('.header a')?.getAttribute('href')
      ).to.equal('/console/runtime-sessions');
    } finally {
      document.title = previous;
      el.remove();
    }
  });

  it('lists conversations that continue in place, not in a popup', async () => {
    const open = sinon.stub(window, 'open');
    const el = await mount([ITEM]);
    expect(String(fetchStub.firstCall.args[0])).to.contain(
      '/api/v1/agent-sessions?status=all'
    );
    const link = el.shadowRoot!.querySelector(
      '[data-session-id="sess-1"] a.row'
    ) as HTMLAnchorElement;
    expect(link.getAttribute('href')).to.equal(
      '/console/agents/agent-1/talk?session=sess-1&source=sessions-home'
    );
    expect(link.getAttribute('target')).to.equal(null);
    expect(link.textContent).to.contain('Fix the failing build');
    expect(open.called).to.equal(false);
    el.remove();
  });

  it('says what a session is doing from its status, never Running for idle', async () => {
    const el = await mount([
      ITEM,
      { ...ITEM, runtime_session_id: 'sess-2', status: 'running' },
      {
        ...ITEM,
        runtime_session_id: 'sess-3',
        status: 'waiting_input',
        queued_prompts: 2,
      },
    ]);
    const chip = (id: string) =>
      el
        .shadowRoot!.querySelector(
          `[data-session-id="${id}"] [data-testid="status-chip"]`
        )!
        .textContent!.trim();
    expect(chip('sess-1')).to.equal('Idle');
    expect(chip('sess-2')).to.equal('Working');
    expect(chip('sess-3')).to.equal('Needs you');
    expect(
      el
        .shadowRoot!.querySelector(
          '[data-session-id="sess-3"] [data-testid="queued-chip"]'
        )!
        .textContent!.trim()
    ).to.equal('2 queued');
    expect(el.shadowRoot!.textContent).to.not.contain('Running');
    el.remove();
  });

  it('names an offline agent once, in the row meta', async () => {
    const el = await mount([
      {
        ...ITEM,
        control_online: false,
        control_offline_reason: 'sidecar_stopped',
      },
    ]);
    expect(
      el.shadowRoot!.querySelector('[data-session-id="sess-1"] .meta')!
        .textContent
    ).to.contain('The sidecar on the host is not running.');
    el.remove();
  });

  it('distinguishes matching titles and labels activity-only dates honestly', async () => {
    const exchange = '2026-12-03T11:00:00Z';
    const el = await mount([
      { ...ITEM, last_exchange_at: exchange },
      {
        ...ITEM,
        runtime_session_id: 'sess-2',
        managed_agent_id: 'agent-2',
        agent_name: 'Build review',
      },
    ]);
    const [first, second] = el.shadowRoot!.querySelectorAll('.meta');
    expect(first.textContent).to.contain('Last exchange');
    expect(first.querySelector('time')!.dateTime).to.equal(
      new Date(exchange).toISOString()
    );
    expect(second.textContent).to.contain('Build review');
    expect(second.textContent).to.contain('Last activity');
    el.remove();
  });

  it('shows an empty state with no conversations', async () => {
    const el = await mount([]);
    const empty = el.shadowRoot!.querySelector('.empty-state')!;
    expect(empty.textContent).to.contain('No conversations to continue yet.');
    // Sessions recorded by agents exist without any conversation here.
    expect(empty.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/runtime-sessions'
    );
    el.remove();
  });
});
