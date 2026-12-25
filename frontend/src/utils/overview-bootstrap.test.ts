import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import {
  getFlowExecutions,
  getFlowExecutionsPage,
  getPolicyNoticeSummary,
} from '../api';
import { getMemberships } from '../hierarchy-api';
import { querySessions } from '../session-reader-api';
import { loadPolicyNoticeData } from './attention-policy';
import {
  beginOverviewLoad,
  beginOverviewShell,
  closeOverviewShell,
  readOverviewInput,
  invalidateOverviewLoads,
  type OverviewLoad,
} from './overview-bootstrap';

const params = {
  start_date: '2026-10-01T00:00:00.000Z',
  prior_start: '2026-09-01T00:00:00.000Z',
  prior_end: '2026-10-01T00:00:00.000Z',
  now: '2026-10-28T00:00:00.000Z',
};

describe('Overview response stream', () => {
  let load: OverviewLoad;
  let stream: ReadableStreamDefaultController<Uint8Array>;
  const send = (value: object) =>
    stream.enqueue(new TextEncoder().encode(JSON.stringify(value) + '\n'));
  beforeEach(() => {
    localStorage.setItem('accessToken', 'tenant-a');
    sinon.stub(window, 'fetch').resolves(
      new Response(
        new ReadableStream({
          start(controller) {
            stream = controller;
          },
        })
      )
    );
    load = beginOverviewLoad(params);
  });
  afterEach(() => {
    load.close();
    localStorage.removeItem('accessToken');
    sinon.restore();
  });

  it('uses the older full rate report only for the same reader and filters', async () => {
    expect((window.fetch as sinon.SinonStub).firstCall.args[0]).to.include(
      'rate_limit_totals_only=true'
    );
    const old =
      '/api/v1/account/gateway-usage/rate-limits?start_date=2026-03-01';
    const lean = old + '&include_breakdown=false';
    send({ paths: [old] });
    send({ url: old, status: 403, body: '{}', headers: {} });
    expect((await load.read(lean, 'tenant-a'))?.status).to.equal(403);
    expect(await load.read(lean + '&end_date=2026-04-01', 'tenant-a')).to.be
      .null;
    expect(await load.read(lean, 'tenant-b')).to.be.null;
    expect(await load.read(old + '&include_breakdown=true', 'tenant-a')).to.be
      .null;
  });

  it('reuses legacy list pages only for the same scope and reader', async () => {
    expect((window.fetch as sinon.SinonStub).firstCall.args[0]).to.include(
      'lean_lists=true'
    );
    const sessions = '/api/v1/runtime-sessions?limit=1&start_date=2026-03-01';
    const approvals = '/api/v1/approval-requests?limit=100';
    send({ paths: [sessions, approvals] });
    for (const [url, hint] of [
      [sessions, 'include_prompt_previews'],
      [approvals, 'include_total'],
    ]) {
      send({ url, status: 403, body: '{}', headers: {} });
      const lean = url + '&' + hint + '=false';
      expect((await load.read(lean, 'tenant-a'))?.status).to.equal(403);
      expect(await load.read(lean, 'tenant-b')).to.be.null;
      for (const selector of [
        'end_date=2026-04-01',
        'inbox=true',
        'awaiting_me=true',
        'status=pending',
        hint + '=true',
      ])
        expect(await load.read(lean + '&' + selector, 'tenant-a')).to.be.null;
    }
  });

  it('never serves a reduced list to a caller expecting a full page', async () => {
    const full = '/api/v1/approval-requests?limit=100';
    const lean = full + '&include_total=false';
    send({ paths: [lean] });
    send({ url: lean, status: 200, body: '[]', headers: {} });
    expect(await load.read(full, 'tenant-a')).to.be.null;
    expect((await load.read(lean, 'tenant-a'))?.status).to.equal(200);
  });

  it('reuses an older combined manifest without widening scope or dates', async () => {
    expect((window.fetch as sinon.SinonStub).firstCall.args[0]).to.include(
      'defer_flow_breakdown=true'
    );
    const prefix =
      '/api/v1/account/gateway-usage/summary?start_date=2026-03-01&include_breakdown=true';
    const old =
      prefix +
      '&breakdown=models&breakdown=flows&breakdown=tool_invocations&breakdown=days&attributed_flows_only=true';
    const lean =
      prefix + '&breakdown=models&breakdown=tool_invocations&breakdown=days';
    const flows = prefix + '&breakdown=flows&attributed_flows_only=true';
    send({ paths: [old] });
    send({ url: old, status: 403, body: '{}', headers: {} });
    for (const url of [lean, flows]) {
      expect((await load.read(url, 'tenant-a'))?.status).to.equal(403);
      expect(await load.read(url + '&end_date=2026-04-01', 'tenant-a')).to.be
        .null;
      expect(await load.read(url, 'tenant-b')).to.be.null;
    }
  });

  it('matches an older flow manifest only for the same dates, selector and reader', async () => {
    expect((window.fetch as sinon.SinonStub).firstCall.args[0]).to.include(
      'attributed_flows_only=true'
    );
    const url =
      '/api/v1/account/gateway-usage/summary?start_date=2026-03-01&include_breakdown=true&breakdown=models&breakdown=flows';
    const linked = url + '&attributed_flows_only=true';
    send({ paths: [url] });
    send({ url, status: 403, body: '{}', headers: {} });
    expect((await load.read(linked, 'tenant-a'))?.status).to.equal(403);
    expect(await load.read(linked + '&end_date=2026-04-01', 'tenant-a')).to.be
      .null;
    expect(await load.read(linked + '&breakdown=days', 'tenant-a')).to.be.null;
    expect(await load.read(linked, 'tenant-b')).to.be.null;
  });

  it('joins the previous agent read even when the response arrives late', async () => {
    expect((window.fetch as sinon.SinonStub).firstCall.args[0]).to.include(
      'defer_agent_estimates=true'
    );
    const url =
      '/api/v1/account/gateway-usage/summary?start_date=2026-03-01&include_breakdown=true&breakdown=agents';
    const lean = url + '&defer_agent_estimates=true';
    send({ paths: [url] });
    const joined = load.read(lean, 'tenant-a');
    expect(await load.read(lean + '&end_date=2026-04-01', 'tenant-a')).to.be
      .null;
    expect(await load.read(lean, 'tenant-b')).to.be.null;
    send({ url, status: 200, body: '{}', headers: {} });
    expect((await joined)?.status).to.equal(200);
    expect((window.fetch as sinon.SinonStub).callCount).to.equal(1);
  });

  it('delivers ready fields before slow inputs and preserves denial responses', async () => {
    send({ paths: ['/api/v1/agents?limit=100', '/api/v1/users'] });
    const ready = load.read('/api/v1/agents?limit=100', 'tenant-a');
    send({
      url: '/api/v1/agents?limit=100',
      status: 200,
      body: '{"items":[]}',
      headers: { 'content-type': 'application/json' },
    });
    expect(await (await ready)!.json()).to.eql({ items: [] });
    const forbidden = load.read('/api/v1/users', 'tenant-a');
    send({
      url: '/api/v1/users',
      status: 403,
      body: '{"detail":"denied"}',
      headers: { 'content-type': 'application/json' },
    });
    expect((await forbidden)!.status).to.equal(403);
    expect(await load.read('/api/v1/unrelated', 'tenant-a')).to.equal(null);
  });

  it('never returns prior-user results after authentication changes', async () => {
    send({ paths: ['/api/v1/agents'] });
    const result = load.read('/api/v1/agents', 'tenant-a');
    localStorage.setItem('accessToken', 'tenant-b');
    send({
      url: '/api/v1/agents',
      status: 200,
      body: '{"secret":"a"}',
      headers: {},
    });
    expect(
      await result.then(
        () => 'resolved',
        (error) => error.name
      )
    ).to.equal('AbortError');
    expect(await load.read('/api/v1/agents', 'tenant-b')).to.equal(null);
  });

  it('serves the exact Overview queries, including refusals, without ordinary GETs', async () => {
    const previousUrl = location.href;
    history.replaceState(null, '', '/console');
    const notices =
      '/api/v1/policies/notices/summary?days=7&include_blocks=true';
    const runs = '/api/v1/flows/executions?part=page&limit=100';
    const failed = '/api/v1/flows/executions?part=page&limit=25&status=FAILED';
    const network = window.fetch as sinon.SinonStub;
    network.resetHistory();
    network.rejects(new Error('unexpected fallback'));
    try {
      send({ paths: [notices, runs, failed] });
      send({
        url: notices,
        status: 200,
        body: JSON.stringify({ rules: [], blocks: [{ rule_id: 'rule' }] }),
        headers: {},
      });
      send({ url: runs, status: 200, body: '[{"id":"run"}]', headers: {} });
      send({ url: failed, status: 403, body: '{}', headers: {} });
      expect(await loadPolicyNoticeData()).to.eql({
        notices: [],
        blocks: [{ rule_id: 'rule' }],
      });
      expect(await getFlowExecutions({ part: 'page', limit: 100 })).to.eql([
        { id: 'run' },
      ]);
      const refusal = await getFlowExecutions({
        part: 'page',
        limit: 25,
        status: 'FAILED',
      }).catch((error) => error);
      expect(refusal.status).to.equal(403);
      expect(network.called).to.be.false;

      // Old clients and paginated readers still need their own responses.
      network.onFirstCall().resolves(Response.json({ rules: [] }));
      network.onSecondCall().resolves(
        Response.json([{ id: 'other' }], {
          headers: { 'X-Total-Count': '137' },
        })
      );
      expect(await getPolicyNoticeSummary()).to.eql({ rules: [] });
      expect(await getFlowExecutionsPage({ limit: 100 })).to.eql({
        rows: [{ id: 'other' }],
        total: 137,
      });
      expect(network.getCalls().map((call) => call.args[0])).to.eql([
        '/api/v1/policies/notices/summary?days=7',
        '/api/v1/flows/executions?limit=100',
      ]);
    } finally {
      history.replaceState(null, '', previousUrl);
    }
  });

  it('falls back once per changed key on an older manifest without relaxing filters', async () => {
    const previousUrl = location.href;
    history.replaceState(null, '', '/console');
    const network = window.fetch as sinon.SinonStub;
    network.resetHistory();
    try {
      const paths = [
        '/api/v1/policies/notices/summary?days=7',
        '/api/v1/flows/executions?limit=25&status=FAILED',
        '/api/v1/flows/executions?limit=100',
      ];
      send({ paths });
      for (const url of paths)
        send({ url, status: 200, body: '[{"id":"unused"}]', headers: {} });
      network.onFirstCall().resolves(new Response(null, { status: 403 }));
      network.onSecondCall().resolves(Response.json([{ id: 'failure' }]));
      network.onThirdCall().resolves(Response.json([]));
      expect(await loadPolicyNoticeData()).to.eql({ notices: [], blocks: [] });
      expect(
        await getFlowExecutions({ part: 'page', status: 'FAILED', limit: 25 })
      ).to.eql([{ id: 'failure' }]);
      expect(await getFlowExecutions({ part: 'page', limit: 100 })).to.eql([]);
      expect(network.getCalls().map((call) => call.args[0])).to.eql([
        '/api/v1/policies/notices/summary?days=7&include_blocks=true',
        '/api/v1/flows/executions?part=page&limit=25&status=FAILED',
        '/api/v1/flows/executions?part=page&limit=100',
      ]);
    } finally {
      history.replaceState(null, '', previousUrl);
    }
  });

  it('invalidates snapshot responses after writes or authentication cache resets', async () => {
    send({ paths: ['/api/v1/agents'] });
    send({
      url: '/api/v1/agents',
      status: 200,
      body: '{"items":[]}',
      headers: {},
    });
    expect((await load.read('/api/v1/agents', 'tenant-a'))!.status).to.equal(
      200
    );
    invalidateOverviewLoads();
    expect(await load.read('/api/v1/agents', 'tenant-a')).to.equal(null);
  });

  it('keeps unrelated queries outside the snapshot cancellation scope', async () => {
    send({ paths: ['/api/v1/agents?limit=100'] });
    await load.read('/api/v1/not-in-manifest', 'tenant-a');
    const unrelated = load.read('/api/v1/agents?limit=20', 'tenant-a');
    invalidateOverviewLoads();
    expect(await unrelated).to.equal(null);
  });

  it('routes shell inputs using the server manifest without a client path list', async () => {
    load.close();
    const previousUrl = window.location.href;
    history.replaceState(null, '', '/console');
    (window.fetch as sinon.SinonStub).resolves(
      new Response(
        new ReadableStream({
          start(controller) {
            stream = controller;
          },
        })
      )
    );
    try {
      beginOverviewShell();
      send({ paths: ['/api/v1/new-server-owned-shell-input'] });
      send({
        url: '/api/v1/new-server-owned-shell-input',
        status: 200,
        body: '{"ready":true}',
        headers: {},
      });
      const response = await readOverviewInput(
        '/api/v1/new-server-owned-shell-input',
        'tenant-a'
      );
      expect(await response!.json()).to.eql({ ready: true });
    } finally {
      closeOverviewShell();
      history.replaceState(null, '', previousUrl);
    }
  });

  it('sends the pulse and Compliance reads at once, not after a manifest', async () => {
    const previousUrl = window.location.href;
    history.replaceState(null, '', '/console');
    try {
      // The bootstrap stream is open and has not sent its manifest: a read
      // it would serve waits; these go straight to the network.
      for (const path of [
        'overview/pulse?start_date=2026-11-01T00:00:00Z',
        'agents/discovery-extensions/state-counts',
        'agents/discovery-candidates?status=new',
      ]) {
        expect(readOverviewInput(`/api/v1/${path}`, 'tenant-a'), path).to.equal(
          null
        );
      }
      expect(readOverviewInput('/api/v1/agents', 'tenant-a')).to.not.equal(
        null
      );
    } finally {
      history.replaceState(null, '', previousUrl);
    }
  });

  it('releases pending readers when the view disconnects', async () => {
    send({ paths: ['/api/v1/agents'] });
    await load.read('/api/v1/not-in-manifest', 'tenant-a');
    const result = load.read('/api/v1/agents', 'tenant-a');
    load.close();
    expect(
      await result.then(
        () => 'resolved',
        (error) => error.name
      )
    ).to.equal('AbortError');
    expect(
      (window.fetch as sinon.SinonStub).firstCall.args[1].signal.aborted
    ).to.equal(true);
  });
});

describe('The account menu while Home loads', () => {
  const start = location.href;
  const members = '/api/v1/me/memberships';
  let fetch: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'tenant-a');
    history.replaceState(null, '', '/console');
    fetch = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.includes('/overview/shell'))
        return new Response(
          new ReadableStream({
            // The manifest names the read, and its answer never comes.
            start: (stream) =>
              stream.enqueue(
                new TextEncoder().encode(
                  JSON.stringify({ paths: [members] }) + '\n'
                )
              ),
          })
        );
      if (url.includes('/sessions/query'))
        return Response.json({ items: [], next_cursor: null });
      return Response.json([{ account_id: 'a', account_name: 'Parent' }]);
    });
    beginOverviewShell();
  });
  afterEach(() => {
    closeOverviewShell();
    history.replaceState(null, '', start);
    localStorage.removeItem('accessToken');
    sinon.restore();
  });
  const asked = () => fetch.args.filter(([url]) => url === members).length;
  const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

  it('does not cancel reads for a question sent as POST', async () => {
    let done = false;
    const rows = getMemberships().finally(() => (done = true));
    await settle();
    await querySessions({ limit: 1 });
    await settle();
    // Still joined to the load that is in the air.
    expect(done).to.equal(false);
    expect(asked()).to.equal(0);
    closeOverviewShell();
    await rows;
  });

  it('asks the network when a write cancels the load it had joined', async () => {
    const rows = getMemberships();
    await settle();
    invalidateOverviewLoads();
    expect((await rows)[0].account_name).to.equal('Parent');
    expect(asked()).to.equal(1);
  });
});
