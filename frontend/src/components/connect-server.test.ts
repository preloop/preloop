import { aTimeout, expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type SlInput from '@shoelace-style/shoelace/dist/components/input/input.js';
import './connect-server';
import type { ConnectServer } from './connect-server';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';

const ADDRESS = 'http://10.0.0.5:8080/mcp';
const FAILURE = 'The server refused the connection.';
const PRIVATE = {
  code: 'private_address',
  message: 'This address is on a private network and was not checked.',
  impact: { can_manage: true, sets: [], connections: null },
};

describe('Connecting a server by its address', () => {
  let sent: { path: string; method: string; body: any }[];
  let check: () => Response;
  let saved: Record<string, unknown>;
  let scan: () => Response;
  let inventorySort: string | null;
  let tools: Record<string, unknown>[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test');
    sent = [];
    inventorySort = null;
    tools = [];
    saved = {};
    check = () => Response.json({ detail: PRIVATE }, { status: 422 });
    scan = () => Response.json({ detail: 'Scan failed.' }, { status: 502 });
    setConsoleSession({
      enabled: true,
      permissions: [
        'view_tools',
        'view_mcp_servers',
        'create_mcp_servers',
        'manage_mcp_servers',
      ],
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
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      if (method !== 'GET') sent.push({ path, method, body });
      if (path === '/mcp-servers/catalog') return Response.json([]);
      if (path === '/mcp-servers/check' || path.endsWith('/impact'))
        return check();
      if (path === '/mcp-servers/reviewed/create') {
        saved = {
          ...body,
          id: 's1',
          grant_revision: 'g1',
          account_id: 'account',
          owner_user_id: 'member',
          status: 'active',
          last_error: null,
          last_scan_at: null,
          ...saved,
        };
        return Response.json(saved, { status: 201 });
      }
      if (path === '/mcp-servers/s1/scan') return scan();
      if (path === '/mcp-servers/s1') return Response.json(saved);
      if (path === '/mcp-servers/inventory' && url.searchParams.has('limit'))
        inventorySort = url.searchParams.get('sort');
      if (path === '/mcp-servers/inventory')
        return Response.json(
          url.searchParams.has('count')
            ? { total: 5, no_rule: 5, matched: 5 }
            : { items: tools, nextCursor: null }
        );
      if (path === '/mcp-servers') return Response.json([]);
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
  const words = (el: Element): string =>
    find(el, 'sl-dialog').textContent!.replace(/\s+/g, ' ');
  const primary = (el: Element): HTMLElement =>
    find(el, 'footer [variant="primary"]');

  function type(el: Element, name: string, text: string): void {
    const input = find<HTMLInputElement>(el, `[name="${name}"]`);
    input.value = text;
    input.dispatchEvent(
      new CustomEvent('sl-input', { bubbles: true, composed: true })
    );
  }

  async function custom(): Promise<ConnectServer> {
    const el = await fixture<ConnectServer>(
      html`<connect-server .canList=${true} .canScan=${true}></connect-server>`
    );
    await waitUntil(() => find(el, '[data-catalog-id="custom"]'));
    find(el, '[data-catalog-id="custom"]').click();
    await waitUntil(() => find(el, '[name="url"]'));
    return el;
  }

  async function refused(): Promise<ConnectServer> {
    const el = await custom();
    type(el, 'url', ADDRESS);
    primary(el).click();
    await waitUntil(() => find(el, '[role="alert"]'));
    return el;
  }

  async function save(el: ConnectServer): Promise<void> {
    find(el, '[data-unchecked]').click();
    await waitUntil(() => find(el, '[name="auth_type"]'));
    primary(el).click();
    await waitUntil(() => words(el).includes('What this allows'));
    expect(words(el)).to.contain('was not checked');
    primary(el).click();
    await waitUntil(() => words(el).includes('Step 4 of 4'));
  }

  it('says a private address was not checked, and offers to connect it anyway', async () => {
    const el = await refused();
    expect(words(el)).to.contain('on a private network');
    expect(words(el)).to.contain('was not checked');
    expect(words(el)).to.contain('MCP_OAUTH_ALLOWED_CIDRS');
    expect(find(el, '[data-unchecked]').textContent!.trim()).to.equal(
      'Connect without checking'
    );
    // Another address deserves its own check.
    type(el, 'url', 'https://example.com/mcp');
    await el.updateComplete;
    expect(find(el, '[data-unchecked]')).to.equal(null);
    expect(words(el)).not.to.contain('private network');
  });

  it('offers no shortcut around any other refusal', async () => {
    for (const detail of [
      'Could not reach this server. Check its address and try again.',
      // The words alone never open it.
      'Private addresses are not allowed on this installation.',
      { code: 'other', message: 'Another reason.' },
    ]) {
      check = () => Response.json({ detail }, { status: 422 });
      const el = await refused();
      expect(find(el, '[data-unchecked]')).to.equal(null);
      expect(find(el, '[role="alert"]').textContent).to.contain(
        typeof detail === 'string' ? detail : detail.message
      );
      el.remove();
    }
  });

  it('uses the ordinary create call and shows why the first scan failed', async () => {
    saved = { status: 'error', last_error: FAILURE };
    const el = await refused();
    await save(el);
    expect(sent.map((call) => call.path)).to.deep.equal([
      '/mcp-servers/check',
      '/mcp-servers/reviewed/create',
    ]);
    expect(sent[1].body).to.include({
      url: ADDRESS,
      auth_type: 'none',
      connection_mode: 'shared',
    });
    expect(words(el)).to.contain('Server saved, but the scan failed.');
    expect(words(el)).to.contain(FAILURE);
    // A new scan shows its own reason.
    saved = { ...saved, last_error: 'The server asked for a sign-in.' };
    primary(el).click();
    await waitUntil(() => words(el).includes('asked for a sign-in'));
    expect(words(el)).not.to.contain(FAILURE);
  });

  it('shows the tools the first scan found', async () => {
    saved = { last_scan_at: '2026-12-24T08:00:00' };
    const el = await refused();
    await save(el);
    await waitUntil(() => words(el).includes('5 tools'));
  });

  it('links only the verified executor to the rule editor with its original route', async () => {
    saved = { last_scan_at: '2026-12-24T08:00:00' };
    const executor = {
      name: 'edge_execute',
      upstream_name: 'execute',
      source_id: 's1',
      code_executor: true,
      is_enabled: true,
      shared: false,
      shadowed: false,
    };
    tools = [
      {
        ...executor,
        name: 'edge_search',
        upstream_name: 'search',
        code_executor: false,
      },
      { ...executor, name: 'edge_disabled', is_enabled: false },
      { ...executor, source_id: 'other' },
      executor,
    ];
    const el = await refused();
    await save(el);
    await waitUntil(() => words(el).includes('5 tools'));
    expect(find(el, '[data-protect-executor]')).to.be.null;
    el.canWrite = true;
    await el.updateComplete;
    const links = el.shadowRoot!.querySelectorAll<HTMLAnchorElement>(
      '[data-protect-executor]'
    );
    expect(inventorySort).to.equal('executors');
    expect(links.length).to.equal(1);
    expect(links[0].getAttribute('href')).to.equal(
      '/console/rules/edit?server=s1&source=s1&tool=s1%2Fexecute'
    );
    expect(words(el)).to.include('whole script');
    expect(sent.length).to.equal(2);
  });

  it('can still edit a saved server on a private address', async () => {
    const el = await fixture<ConnectServer>(
      html`<connect-server
        .server=${
          {
            id: 's1',
            name: 'Documents',
            url: ADDRESS,
            tool_prefix: 'docs',
            status: 'active',
            auth_type: 'none',
            connection_mode: 'shared',
          } as any
        }
      ></connect-server>`
    );
    await waitUntil(() => find(el, '[name="url"]'));
    primary(el).click();
    await waitUntil(() => find(el, '[data-unchecked]'));
    expect(find(el, '[data-unchecked]').textContent!.trim()).to.equal(
      'Continue without checking'
    );
    find(el, '[data-unchecked]').click();
    await waitUntil(() => find(el, '[name="auth_type"]'));
  });

  it('replaces the suggested name and prefix with what the person types', async () => {
    const el = await custom();
    type(el, 'url', ADDRESS);
    await el.updateComplete;
    expect(find<HTMLInputElement>(el, '[name="name"]').value).to.equal(
      '10.0.0.5'
    );
    expect(find<HTMLInputElement>(el, '[name="tool_prefix"]').value).to.equal(
      '10_0_0_5'
    );
    // Coming to the field selects the suggestion, so typing replaces it.
    const field = find<SlInput>(el, '[name="name"]');
    const selected = (): string => {
      const { value, selectionStart, selectionEnd } = field.input;
      return value.slice(selectionStart!, selectionEnd!);
    };
    // The test page has no focus of its own, so send the event.
    const arrive = (): boolean =>
      field.dispatchEvent(new CustomEvent('sl-focus'));
    arrive();
    await waitUntil(() => selected() === '10.0.0.5');
    type(el, 'name', 'Billing tools');
    await el.updateComplete;
    expect(find<HTMLInputElement>(el, '[name="tool_prefix"]').value).to.equal(
      'billing_tools'
    );
    arrive();
    await aTimeout(50);
    expect(selected()).to.equal('');
    // Someone who types at once keeps every letter.
    type(el, 'name', '');
    type(el, 'url', ADDRESS + '/');
    await el.updateComplete;
    arrive();
    field.input.value = 'Desk';
    type(el, 'name', 'Desk');
    await aTimeout(50);
    expect(selected()).to.equal('');
    // A typed name or prefix is theirs from then on.
    type(el, 'url', 'https://mcp.example.com/mcp');
    type(el, 'tool_prefix', 'bill');
    type(el, 'name', 'Billing');
    await el.updateComplete;
    expect(find<HTMLInputElement>(el, '[name="name"]').value).to.equal(
      'Billing'
    );
    expect(find<HTMLInputElement>(el, '[name="tool_prefix"]').value).to.equal(
      'bill'
    );
  });
});
