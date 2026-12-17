import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { UpstreamConnections } from './upstream-connections';
import './upstream-connections';

describe('Your connections', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });

  it('shows disconnected servers and submits the member token only to its own route', async () => {
    localStorage.setItem('accessToken', 'example-session');
    let connected = false;
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if (init?.method === 'PUT') {
        expect(String(url)).to.include('/upstream-connections/example/token');
        expect(JSON.parse(String(init.body))).to.deep.equal({
          token: 'example-token',
        });
        connected = true;
        return new Response(null, { status: 204 });
      }
      return Response.json([
        {
          server_id: 'example',
          name: 'Example provider',
          auth_type: 'bearer',
          state: connected ? 'connected' : 'disconnected',
          can_administer: false,
          assignments: [],
        },
      ]);
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections></upstream-connections>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => root.textContent?.includes('Not connected') === true);
    expect(root.querySelector('sl-button')?.textContent?.trim()).to.equal(
      'Sign in'
    );
    (root.querySelector('sl-button') as HTMLElement).click();
    await panel.updateComplete;
    const input = root.querySelector('input')!;
    expect(input.type).to.equal('password');
    input.value = 'example-token';
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => root.textContent?.includes('Disconnect') === true);
    expect(fetch.calledThrice).to.equal(true);
    expect(root.querySelector('table')).to.equal(null);
  });
  it('offers an assignment to an unassigned agent without using the admin grant', async () => {
    localStorage.setItem('accessToken', 'example-session');
    let mode = 'unassigned';
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if (String(url).endsWith('/assignments/agent/example-agent')) {
        if (init?.method === 'PUT') {
          mode = JSON.parse(String(init.body)).mode;
          return new Response(null, { status: 204 });
        }
        return Response.json({ mode });
      }
      if (String(url).endsWith('/members')) return Response.json([]);
      return Response.json([
        {
          server_id: 'example',
          name: 'Calendar',
          auth_type: 'bearer',
          state: 'connected',
          can_administer: true,
        },
      ]);
    });
    const el = await fixture<UpstreamConnections>(
      html`<upstream-connections
        principalId="example-agent"
      ></upstream-connections>`
    );
    const panel = el.shadowRoot!;
    await waitUntil(() => !!panel.querySelector('sl-button'));
    expect(panel.textContent).to.contain('No connection assigned');
    expect(panel.textContent).not.to.contain('Connected');
    panel.querySelector('sl-button')!.click();
    await el.updateComplete;
    const select = panel.querySelector('select')!;
    select.value = 'owner';
    select.dispatchEvent(new Event('change'));
    panel.querySelector('form')!.requestSubmit();
    await waitUntil(() => panel.textContent!.includes('Owner connection'));
  });

  it('keeps the self read independent of a denied manager roster', async () => {
    localStorage.setItem('accessToken', 'example-session');
    const read = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if ((init?.method ?? 'GET') !== 'GET')
        throw new Error('Unexpected write');
      if (String(url).endsWith('/members'))
        return Response.json({}, { status: 403 });
      return Response.json([
        {
          server_id: 'one',
          name: 'Documents',
          auth_type: 'oauth',
          state: 'disconnected',
          can_administer: true,
          assignments: [],
        },
      ]);
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections serverId="one"></upstream-connections>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('sl-button')?.textContent?.trim()).to.equal(
      'Sign in'
    );
    expect(root.querySelector('table')).to.be.null;
    expect(read.callCount).to.equal(2);
  });

  it('abandons a delayed roster before reading assignments for another principal', async () => {
    localStorage.setItem('accessToken', 'example-session');
    let ready!: () => void;
    const pending = new Promise<void>((resolve) => (ready = resolve));
    const read = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if ((init?.method ?? 'GET') !== 'GET')
        throw new Error('Unexpected write');
      if (String(url).endsWith('/members')) {
        await pending;
        return Response.json([]);
      }
      if (read.callCount > 2) return Response.json({}, { status: 403 });
      return Response.json([
        {
          server_id: 'one',
          name: 'Documents',
          auth_type: 'oauth',
          state: 'connected',
          can_administer: true,
          assignments: [],
        },
      ]);
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections principalId="first"></upstream-connections>`
    );
    await waitUntil(() => read.callCount === 2);
    panel.principalId = 'second';
    await waitUntil(() => !!panel.shadowRoot!.querySelector('[role=alert]'));
    ready();
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(read.callCount).to.equal(3);
    expect(panel.shadowRoot!.querySelector('sl-button, form')).to.be.null;
  });

  it('uses the personal OAuth endpoint from the directory', async () => {
    localStorage.setItem('accessToken', 'example-session');
    const fetch = sinon
      .stub(window, 'fetch')
      .resolves(new Response(null, { status: 403 }));
    const server = {
      id: 'example',
      name: 'Calendar',
      auth_type: 'oauth',
      connection_mode: 'per_member',
      connection_state: 'connected',
      member_connection_state: 'disconnected',
    };
    const el = await fixture<UpstreamConnections>(
      html`<upstream-connections .summary=${server}></upstream-connections>`
    );
    expect(fetch.called).to.equal(false);
    el.shadowRoot!.querySelector('sl-button')!.click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('[role=alert]'));
    expect(fetch.firstCall.args[0]).to.equal(
      '/api/v1/upstream-connections/example/authorize-token'
    );
  });

  it('shows a personal key binding without assignment controls', async () => {
    localStorage.setItem('accessToken', 'example-session');
    sinon.stub(window, 'fetch').callsFake(async (url) => {
      if (String(url).includes('/assignments/'))
        return Response.json({ mode: 'personal' });
      if (String(url).endsWith('/members')) return Response.json([]);
      return Response.json([
        {
          server_id: 'example',
          name: 'Example provider',
          auth_type: 'bearer',
          state: 'connected',
          can_administer: true,
          assignments: [],
        },
      ]);
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections
        principalId="example-key"
        kind="key"
      ></upstream-connections>`
    );
    await waitUntil(
      () =>
        panel.shadowRoot!.textContent?.includes(
          'Signed-in member’s own connection'
        ) === true
    );
    expect(panel.shadowRoot!.querySelector('sl-button')).to.equal(null);
  });

  for (const target of ['example', 'unknown']) {
    it(`shows missing assignments and scrolls only to a matching key row (${target})`, async () => {
      const original = location.href;
      const scroll = sinon.stub(Element.prototype, 'scrollIntoView');
      try {
        history.replaceState({}, '', `?assign=${target}`);
        localStorage.setItem('accessToken', 'example-session');
        sinon.stub(window, 'fetch').callsFake(async (url) => {
          if (String(url).includes('/assignments/'))
            return Response.json({ mode: 'unassigned' });
          if (String(url).endsWith('/members')) return Response.json([]);
          return Response.json([
            {
              server_id: 'example',
              name: 'Example provider',
              auth_type: 'oauth',
              state: 'connected',
              can_administer: true,
              assignments: [],
            },
          ]);
        });
        const panel = await fixture<UpstreamConnections>(
          html`<upstream-connections
            principalId="example-key"
            kind="key"
          ></upstream-connections>`
        );
        await waitUntil(() => !!panel.shadowRoot!.querySelector('sl-button'));
        expect(panel.shadowRoot!.textContent).to.contain(
          'No connection assigned'
        );
        expect(panel.shadowRoot!.textContent).to.contain('Assign connection');
        if (target === 'example') {
          expect(scroll.calledOnce).to.equal(true);
          expect(scroll.firstCall.thisValue).to.equal(
            panel.shadowRoot!.querySelector('[data-server="example"]')
          );
        } else {
          expect(scroll.called).to.equal(false);
        }
      } finally {
        history.replaceState({}, '', original);
      }
    });
  }
});
