import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './mcp-server-form';
import './connect-server';
import './ask-for-server';
import './server-asks';
import './inbox-access';
import type { MCPServerForm } from './mcp-server-form';
import type { InboxRow } from '../console-inbox-item';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';

const SAMPLE = {
  id: 'deepwiki',
  name: 'DeepWiki',
  description: 'Ask questions about any public repository.',
  url: 'https://mcp.deepwiki.com/mcp',
  transport: 'http-streaming',
  auth_type: 'none',
  suggested_prefix: 'deepwiki',
  sample: true,
  publisher: 'Cognition',
  category: 'docs',
  tools: [{ name: 'ask_question', access: 'read' }],
  tools_as_of: '2026-12-24',
  docs_url: 'https://docs.example.com',
  starter_rules: [],
};
const CODE = {
  ...SAMPLE,
  id: 'code',
  name: 'Code host',
  description: 'Repositories.',
  url: 'https://mcp.code.example/mcp',
  auth_type: 'oauth',
  suggested_prefix: null,
  sample: false,
  publisher: 'Example',
  category: 'code',
  tools: [
    { name: 'read_one', access: 'read' },
    { name: 'read_two', access: 'read' },
    { name: 'read_three', access: 'read' },
    { name: 'read_four', access: 'read' },
    { name: 'merge', access: 'change' },
  ],
};
const ASKED = {
  id: 'ask-1',
  catalog_id: 'code',
  name: 'Code host',
  url: CODE.url,
  reason: 'To read our issues',
  state: 'pending',
  decision_reason: null,
  server_id: null,
  created_at: '2026-12-24T08:00:00',
  updated_at: new Date().toISOString(),
};

describe('Asking for a server', () => {
  let sent: { path: string; method: string; body: any }[];
  let own: object[];
  let answer: () => Response;
  let check: () => Promise<Response>;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test');
    sent = [];
    own = [];
    answer = () => Response.json({ ...ASKED, people: 1 });
    check = async () =>
      Response.json({ can_manage: true, sets: [], connections: null });
    setConsoleSession({
      enabled: true,
      permissions: ['view_tools', 'view_mcp_servers', 'create_mcp_servers'],
      cache: new ConsoleReadCache({
        account: 'account',
        person: 'person',
        effectivePerson: 'member',
        scope: 'account',
        accessRevision: '1',
      }),
    });
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname.replace(/^\/api\/v1/, '');
      const method = init?.method ?? 'GET';
      if (url.protocol === 'data:') return new Response('<svg></svg>');
      if (method !== 'GET')
        sent.push({
          path,
          method,
          body: init?.body ? JSON.parse(String(init.body)) : null,
        });
      if (path === '/mcp-servers/catalog') return Response.json([SAMPLE, CODE]);
      if (path === '/mcp-servers/check') return check();
      if (path === '/mcp-servers/probe-auth') return check();
      if (path === '/mcp-servers') return Response.json([]);
      if (path === '/server-requests')
        return method === 'POST' ? answer() : Response.json({ items: own });
      if (path === '/server-requests/ask-1') return Response.json(ASKED);
      if (path.startsWith('/server-requests/')) return answer();
      return Response.json({});
    });
  });

  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    sessionStorage.clear();
  });

  const find = <T extends HTMLElement>(host: Element, selector: string): T =>
    host.shadowRoot!.querySelector<T>(selector)!;

  async function open(tag: 'ask-for-server' | 'connect-server') {
    const el = (await fixture(
      tag === 'ask-for-server'
        ? html`<ask-for-server></ask-for-server>`
        : html`<connect-server
            .canList=${true}
            .canManageDiscovery=${true}
          ></connect-server>`
    )) as MCPServerForm;
    await waitUntil(() => find(el, '[data-catalog-id="code"]'));
    return el;
  }

  it('opens on the sample server when asked to, once', async () => {
    const el = (await fixture(
      html`<connect-server .canList=${true} .sample=${true}></connect-server>`
    )) as MCPServerForm;
    await waitUntil(() => sent.some((r) => r.path === '/mcp-servers/check'));
    expect(JSON.stringify(sent)).to.contain(SAMPLE.url);
    expect(find(el, '[data-catalog-id]')).to.equal(null);
  });

  it('shows compact choices and keeps every fact after selection', async () => {
    const el = await open('connect-server');
    const choices = el.shadowRoot!.querySelectorAll('[data-catalog-id]');
    expect(
      Array.from(choices)
        .slice(0, 2)
        .map((button) => button.getAttribute('data-catalog-id'))
    ).to.deep.equal(['custom', 'rest-api']);
    const sample = find(el, '[data-catalog-id="deepwiki"]');
    expect(sample.textContent).to.contain('Sample');
    expect(sample.textContent).not.to.contain('Cognition');
    const card = find(el, '[data-catalog-id="code"]');
    expect(card.tagName).to.equal('BUTTON');
    expect(card.getAttribute('aria-description')).to.equal(CODE.description);
    expect(card.textContent).not.to.contain('read_one');
    expect(card.textContent).not.to.contain('Sample');
    card.click();
    await el.updateComplete;
    const details = find(el, '.catalog-facts').textContent!.replace(
      /\s+/g,
      ' '
    );
    expect(details).to.contain(CODE.description);
    expect(details).to.contain('Run by Example · Provider sign-in');
    expect(details).to.contain(
      'Reads read_one, read_two, read_three, read_four'
    );
    expect(details).to.contain('Can change merge');
    expect(details).to.match(/Main tools as of .*2026/);
  });

  it('filters by category and never leaves an empty list without a way on', async () => {
    const el = await open('connect-server');
    find(el, '[data-category="code"]').click();
    await el.updateComplete;
    expect(find(el, '[data-catalog-id="deepwiki"]')).to.equal(null);
    const search = find<HTMLInputElement>(el, '[name="catalog_search"]');
    search.value = 'ask_question';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await el.updateComplete;
    find(el, '.catalog [role="status"] button').click();
    await el.updateComplete;
    expect(find(el, '[data-catalog-id="deepwiki"]')).to.exist;
  });

  it('goes from the sample card to the review, saying what it waits for', async () => {
    let release!: () => void;
    const held = new Promise<void>((done) => (release = done));
    check = async () => {
      await held;
      return Response.json({ can_manage: true, sets: [], connections: null });
    };
    const el = await open('connect-server');
    find(el, '[data-catalog-id="deepwiki"]').click();
    await el.updateComplete;
    await el.updateComplete;
    expect(find(el, 'sl-dialog > [role="status"]').textContent).to.contain(
      'mcp.deepwiki.com'
    );
    release();
    await waitUntil(() =>
      find(el, 'sl-dialog').textContent!.includes('What this allows')
    );
    const details = find(el, '.catalog-facts').textContent!;
    expect(details).to.contain(SAMPLE.description);
    expect(details).to.contain('Cognition');
    expect(details).to.contain('No sign-in');
    expect(details).to.contain('Sample');
    expect(find(el, 'sl-dialog').textContent).to.contain(
      'deepwiki_ask_question'
    );
  });

  it('keeps no sign-in for an open server that also offers one', async () => {
    check = async () =>
      Response.json({
        can_manage: true,
        oauth: true,
        required: false,
        sets: [],
        connections: null,
      });
    const el = await open('connect-server');
    find(el, '[data-catalog-id="deepwiki"]').click();
    await waitUntil(() => (el as any).step === 2);
    expect((el as any).authType).to.equal('none');
  });

  it('saves when the check ends instead of dropping the press', async () => {
    let release!: () => void;
    const held = new Promise<void>((done) => (release = done));
    check = async () => {
      await held;
      return Response.json({ oauth: false });
    };
    const el = await fixture<MCPServerForm>(
      html`<mcp-server-form .opened=${true}></mcp-server-form>`
    );
    await waitUntil(() => find(el, '[data-catalog-id="custom"]'));
    find(el, '[data-catalog-id="custom"]').click();
    await el.updateComplete;
    const url = find<HTMLInputElement>(el, '[name="url"]');
    url.value = 'https://mcp.tickets.example/mcp';
    url.dispatchEvent(new CustomEvent('sl-input'));
    url.dispatchEvent(new CustomEvent('sl-change'));
    await el.updateComplete;
    expect((el as any).serverName).to.equal('tickets');
    const save = el.handleSave();
    await el.updateComplete;
    expect(find(el, 'sl-dialog').textContent).to.contain('Checking the server');
    expect(sent.some((call) => call.path === '/mcp-servers')).to.equal(false);
    // Pressing again while it waits must not save twice.
    await el.handleSave();
    release();
    await save;
    expect(sent.filter((call) => call.path === '/mcp-servers')).to.have.length(
      1
    );
  });

  it('asks an admin for a listed server with one line why', async () => {
    const el = await open('ask-for-server');
    find(el, '[data-catalog-id="code"]').click();
    await el.updateComplete;
    find(el, '[data-ask]').click();
    await el.updateComplete;
    expect(find(el, '[role="alert"]').textContent).to.contain('one line');
    expect(sent).to.deep.equal([]);
    const reason = find<HTMLInputElement>(el, '[name="reason"]');
    reason.value = 'To read our issues';
    reason.dispatchEvent(new CustomEvent('sl-input'));
    find(el, '[data-ask]').click();
    await waitUntil(() =>
      find(el, 'sl-dialog').textContent!.includes('An admin sees your request')
    );
    expect(sent).to.deep.equal([
      {
        path: '/server-requests',
        method: 'POST',
        body: { catalog_id: 'code', reason: 'To read our issues' },
      },
    ]);
  });

  it('turns an empty search into a request, and shows a refusal in place', async () => {
    answer = () =>
      Response.json(
        { detail: [{ msg: 'Value error, Enter an HTTP or HTTPS address.' }] },
        { status: 422 }
      );
    const el = await open('ask-for-server');
    const search = find<HTMLInputElement>(el, '[name="catalog_search"]');
    search.value = 'Tickets';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await el.updateComplete;
    expect(find(el, '.catalog').textContent).to.contain('Tickets');
    find(el, '[data-catalog-id="custom"]').click();
    await el.updateComplete;
    expect(find<HTMLInputElement>(el, '[name="name"]').value).to.equal(
      'Tickets'
    );
    for (const [name, text] of [
      ['url', 'ftp://tickets'],
      ['reason', 'Support work'],
    ]) {
      const field = find<HTMLInputElement>(el, `[name="${name}"]`);
      field.value = text;
      field.dispatchEvent(new CustomEvent('sl-input'));
    }
    find(el, '[data-ask]').click();
    await waitUntil(() => find(el, '[role="alert"]'));
    expect(find(el, '[role="alert"]').textContent).to.equal(
      'Enter an HTTP or HTTPS address.'
    );
    expect(find<HTMLInputElement>(el, '[name="reason"]').value).to.equal(
      'Support work'
    );
  });

  it('shows the member each answer, and lets them withdraw while it waits', async () => {
    own = [
      ASKED,
      {
        ...ASKED,
        id: 'ask-2',
        name: 'Payments',
        state: 'declined',
        decision_reason: 'Use the finance tool.',
      },
      {
        ...ASKED,
        id: 'ask-3',
        name: 'Docs',
        state: 'connected',
        server_id: 'srv',
      },
      { ...ASKED, id: 'ask-4', name: 'Gone', state: 'withdrawn' },
      {
        ...ASKED,
        id: 'ask-5',
        name: 'Old',
        state: 'declined',
        updated_at: '2020-01-01T00:00:00',
      },
    ];
    const el = await fixture(html`<server-asks></server-asks>`);
    await waitUntil(() => find(el, 'li'));
    const rows = [...el.shadowRoot!.querySelectorAll('li')];
    expect(rows.map((row) => row.dataset.request)).to.eql([
      'ask-1',
      'ask-2',
      'ask-3',
    ]);
    expect(rows[1].textContent).to.contain('Use the finance tool.');
    expect(rows[2].querySelector('a')!.getAttribute('href')).to.equal(
      '/console/tools?server=srv'
    );
    own = [];
    rows[0].querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !find(el, 'li'));
    expect(sent[0].path).to.equal('/server-requests/ask-1/withdraw');
    expect(el.shadowRoot!.textContent).to.contain('You no longer ask for');
  });

  it('brings only fresh answers to Home', async () => {
    const day = 86_400_000;
    const ago = (days: number) =>
      new Date(Date.now() - days * day).toISOString();
    own = [
      ASKED,
      {
        ...ASKED,
        id: 'ask-2',
        name: 'Docs',
        state: 'connected',
        server_id: 'srv',
        updated_at: ago(1),
      },
      { ...ASKED, id: 'ask-3', state: 'declined', updated_at: ago(5) },
    ];
    const el = await fixture(html`<server-asks news></server-asks>`);
    await waitUntil(() => find(el, 'li'));
    expect(
      [...el.shadowRoot!.querySelectorAll('li')].map(
        (row) => row.dataset.request
      )
    ).to.eql(['ask-2']);
  });

  const row = (more: object = {}, evidence: object = {}): InboxRow =>
    ({
      id: 'server-request:ask-1',
      kind: 'access',
      state: 'waiting',
      eligible: true,
      evidence: {
        server_request: true,
        request_id: 'ask-1',
        person: 'Ana',
        requested: 'Code host',
        url: CODE.url,
        reasons: [{ person: 'Ana', reason: 'To read our issues' }],
        ...evidence,
      },
      ...more,
    }) as unknown as InboxRow;

  async function inbox(item: InboxRow) {
    const el = await fixture(html`<inbox-access .row=${item}></inbox-access>`);
    const inner = find(el, 'inbox-server-request');
    await (inner as any).updateComplete;
    return inner;
  }

  it('gives an admin Connect, or Decline only with a reason', async () => {
    const el = await inbox(row());
    expect(el.shadowRoot!.textContent).to.contain('To read our issues');
    expect(find(el, 'sl-button').getAttribute('href')).to.equal(
      '/console/tools?dialog=connect&server_request=ask-1'
    );
    const decided = sinon.spy();
    el.addEventListener('inbox-decided', decided);
    find(el, '[data-decline]').click();
    await (el as any).updateComplete;
    find(el, '[data-send]').click();
    await (el as any).updateComplete;
    expect(sent).to.deep.equal([]);
    expect(find(el, '[role="alert"]').textContent).to.contain('Say why');
    const reason = find<HTMLInputElement>(el, '[name="reason"]');
    reason.value = 'Use the finance tool.';
    reason.dispatchEvent(new CustomEvent('sl-input'));
    find(el, '[data-send]').click();
    await waitUntil(() => decided.called);
    expect(sent[0]).to.deep.equal({
      path: '/server-requests/ask-1/answer',
      method: 'POST',
      body: { reason: 'Use the finance tool.' },
    });
    expect(decided.firstCall.args[0].detail.id).to.equal(
      'server-request:ask-1'
    );
  });

  it('gives the member the answer and no decision', async () => {
    const el = await inbox(
      row(
        { state: 'decided', eligible: false },
        { state: 'declined', decision_reason: 'Not now.' }
      )
    );
    expect(el.shadowRoot!.textContent).to.contain(
      'An admin declined: Not now.'
    );
    expect(find(el, 'sl-button')).to.equal(null);
  });

  it('opens the wizard filled in with the server that was asked for', async () => {
    const el = await fixture<MCPServerForm>(
      html`<connect-server
        .canList=${true}
        .request=${'ask-1'}
      ></connect-server>`
    );
    await waitUntil(() => (el as any).asked);
    await el.updateComplete;
    expect(find<HTMLInputElement>(el, '[name="url"]').value).to.equal(CODE.url);
    expect(find(el, 'sl-dialog').textContent).to.contain('To read our issues');
  });

  it('tells the people who asked once the server is verified, also after provider sign-in', async () => {
    sessionStorage.setItem(
      'preloop.console.serverRequest',
      JSON.stringify(['ask-1', 'srv'])
    );
    const el = await open('connect-server');
    await (el as any).answerRequest('other');
    expect(sent).to.deep.equal([]);
    await (el as any).answerRequest('srv');
    expect(sent[0]).to.deep.equal({
      path: '/server-requests/ask-1/answer',
      method: 'POST',
      body: { server_id: 'srv' },
    });
    expect(sessionStorage.getItem('preloop.console.serverRequest')).to.equal(
      null
    );
  });

  async function openRequest(request: string) {
    const el = await fixture<MCPServerForm>(
      html`<connect-server
        .canList=${true}
        .request=${request}
      ></connect-server>`
    );
    await waitUntil(() => (el as any).asked);
    await el.updateComplete;
    return el;
  }
  const back = async (el: MCPServerForm) => {
    find(el, '[slot="footer"] sl-button').click();
    await waitUntil(() => find(el, '[data-catalog-id="deepwiki"]'));
  };
  const answers = () => sent.filter((call) => call.path.endsWith('/answer'));

  it('does not answer a request with another server', async () => {
    sessionStorage.setItem(
      'preloop.console.serverRequest',
      JSON.stringify(['ask-1', 'other'])
    );
    const el = await openRequest('ask-1');
    await back(el);
    expect(find(el, 'sl-dialog').textContent).to.contain(
      'The request for Code host still waits in the Inbox.'
    );
    find(el, '[data-catalog-id="deepwiki"]').click();
    await waitUntil(() => (el as any).step === 2);
    await (el as any).answerRequest('other');
    expect(answers()).to.deep.equal([]);
  });

  it('answers again when the admin returns to the server that was asked for', async () => {
    const el = await openRequest('ask-1');
    await back(el);
    find(el, '[data-catalog-id="code"]').click();
    await el.updateComplete;
    expect(find(el, 'sl-dialog').textContent).to.contain('To read our issues');
    expect(find(el, 'sl-dialog').textContent).not.to.contain('still waits');
    await (el as any).answerRequest('srv');
    expect(answers()).to.have.length(1);
  });

  it('does not bring back a request that loads after the admin moved on', async () => {
    const el = await open('connect-server');
    find(el, '[data-catalog-id="code"]').click();
    await el.updateComplete;
    await back(el);
    (el as any).request = 'ask-1';
    await (el as any).fillFromRequest();
    expect((el as any)._choosing).to.equal(true);
    expect((el as any).asked).to.equal(undefined);
  });

  it('still sends the answer when the dialog closes, and reports a failure', async () => {
    let settle!: (response: Response) => void;
    answer = () =>
      new Promise<Response>((done) => (settle = done)) as unknown as Response;
    const el = await openRequest('ask-1');
    const signal = () =>
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .find((call) => String(call.args[0]).endsWith('/answer'))?.args[1]
        ?.signal as AbortSignal | undefined;
    const written = (el as any).answerRequest('srv');
    await waitUntil(() => answers().length === 1);
    el.remove();
    expect(signal()?.aborted ?? false).to.equal(false);
    settle(Response.json({ detail: 'Not now.' }, { status: 409 }));
    await written;
    await waitUntil(() =>
      [...document.querySelectorAll('sl-alert')].some((toast) =>
        toast.textContent!.includes('the request still waits in the Inbox')
      )
    );
    document.querySelectorAll('sl-alert').forEach((toast) => toast.remove());
  });

  it('still sends a request when the dialog closes, and reports a failure', async () => {
    let settle!: (response: Response) => void;
    answer = () =>
      new Promise<Response>((done) => (settle = done)) as unknown as Response;
    const el = await open('ask-for-server');
    find(el, '[data-catalog-id="code"]').click();
    await el.updateComplete;
    (el as any).reason = 'To read our issues';
    const written = (el as any).send();
    await waitUntil(() => sent.length === 1);
    el.remove();
    const call = (window.fetch as sinon.SinonStub)
      .getCalls()
      .find((item) => item.args[1]?.method === 'POST')!;
    expect(call.args[1].signal?.aborted ?? false).to.equal(false);
    settle(Response.json({ detail: 'Not now.' }, { status: 409 }));
    await written;
    await waitUntil(() =>
      [...document.querySelectorAll('sl-alert')].some((toast) =>
        toast.textContent!.includes('Not now.')
      )
    );
    document.querySelectorAll('sl-alert').forEach((toast) => toast.remove());
  });

  it('leaves the notice about a private address with that address', async () => {
    const el = await openRequest('ask-1');
    Object.assign(el, {
      privateImpact: { can_manage: true, sets: [] },
      unchecked: true,
      checkedUrl: CODE.url,
      suggestedName: 'old',
    });
    await el.updateComplete;
    expect(find(el, '.private')).to.exist;
    await back(el);
    expect(!!find(el, '.private')).to.equal(false);
    expect((el as any).unchecked).to.equal(false);
    expect((el as any).checkedUrl).to.equal('');
    expect((el as any).suggestedName).to.equal('');
  });
});
