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

  for (const [kind, target] of [
    ['agent', 'example'],
    ['key', 'example'],
    ['key', 'unknown'],
  ]) {
    it(`shows missing assignments and scrolls only to a matching ${kind} row (${target})`, async () => {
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
            principalId="example-machine"
            .kind=${kind}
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

  it('refreshes only while the dedicated grant is pending', async () => {
    localStorage.setItem('accessToken', 'example-session');
    let expired = false;
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url) => {
      if (String(url).endsWith('/members')) return Response.json([]);
      if (String(url).includes('/assignments/'))
        return Response.json({
          mode: 'service',
          state: expired ? 'reconnect_required' : 'connecting',
          sign_in_error: expired ? 'expired' : null,
        });
      return Response.json([
        {
          server_id: 'example',
          name: 'Calendar',
          auth_type: 'oauth',
          state: 'connected',
          can_administer: true,
        },
      ]);
    });
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    try {
      const el = await fixture<UpstreamConnections>(
        html`<upstream-connections
          principalId="machine"
        ></upstream-connections>`
      );
      await clock.tickAsync(100);
      expect(el.shadowRoot!.textContent).to.contain('Sign-in in progress');
      expired = true;
      await clock.tickAsync(30100);
      expect(el.shadowRoot!.textContent).to.contain('Request expired');
      const count = fetch.callCount;
      await clock.tickAsync(60000);
      expect(fetch.callCount).to.equal(count);
    } finally {
      clock.restore();
    }
  });

  for (const kind of ['member', 'agent', 'key']) {
    it(`retries an incomplete ${kind} sign-in on its own grant`, async () => {
      localStorage.setItem('accessToken', 'example-session');
      const personal = kind === 'member';
      const failed = {
        state: 'reconnect_required',
        sign_in_error: 'invalid_scope',
      };
      const fetch = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
        if (init?.method === 'POST') return new Response(null, { status: 403 });
        if (String(url).endsWith('/members')) return Response.json([]);
        if (String(url).includes('/assignments/'))
          return Response.json({ mode: 'service', ...failed });
        return Response.json([
          {
            server_id: 'example',
            name: 'Calendar',
            auth_type: 'oauth',
            can_administer: true,
            ...(personal ? failed : { state: 'connected' }),
          },
        ]);
      });
      const el = await fixture<UpstreamConnections>(
        html`<upstream-connections
          .principalId=${personal ? '' : 'machine'}
          .kind=${kind}
        ></upstream-connections>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => !!root.querySelector('sl-button'));
      expect(root.textContent).to.contain('Sign-in not completed');
      expect(root.textContent).to.contain('invalid_scope');
      const retry = Array.from(root.querySelectorAll('sl-button')).find(
        (b) => b.textContent?.trim() === 'Retry'
      )!;
      retry.click();
      await waitUntil(() => !!root.querySelector('[role=alert]'));
      const scope = personal ? '' : '/assignments/' + kind + '/machine';
      expect(fetch.lastCall.args[0]).to.equal(
        '/api/v1/upstream-connections/example' + scope + '/authorize-token'
      );
      expect(fetch.lastCall.args[1]?.method).to.equal('POST');
    });
  }
});
