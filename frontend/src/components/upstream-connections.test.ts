import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { UpstreamConnections } from './upstream-connections';
import './upstream-connections';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import { resetConfirmDialogForTests } from './confirm-dialog';

describe('Your connections', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });

  const calendar = {
    server_id: 'calendar',
    name: 'Calendar',
    auth_type: 'bearer',
    state: 'connected',
    can_administer: true,
    provider_identity: 'Previous identity',
    assignments: [],
  };

  it('does not offer personal sign-in for an unavailable member state', async () => {
    const server = {
      id: 'calendar',
      connection_mode: 'per_member',
      status: 'active',
      member_connection_state: null,
    };
    const el = await fixture<UpstreamConnections>(
      html`<upstream-connections .summary=${server}></upstream-connections>`
    );
    expect(el.shadowRoot!.querySelector('sl-button')).to.be.null;
    expect(el.shadowRoot!.textContent).to.contain('Unavailable');
  });

  for (const available of [true, false]) {
    it(`keeps the assigned member or requires a choice (available: ${available})`, async () => {
      localStorage.setItem('accessToken', 'inert');
      sinon.stub(window, 'fetch').callsFake(async (url, init) => {
        if (init?.method !== 'GET') return new Response(null, { status: 403 });
        if (String(url).endsWith('/members'))
          return Response.json(
            (available ? ['a', 'b'] : ['a']).map((id) => ({
              user_id: id,
              username: 'Member ' + id,
              state: 'connected',
            }))
          );
        if (String(url).includes('/assignments/'))
          return Response.json({ mode: 'member', user_id: 'b' });
        return Response.json([calendar]);
      });
      const el = await fixture<UpstreamConnections>(
        html`<upstream-connections principalId="first"></upstream-connections>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => !!root.querySelector('sl-button'));
      root.querySelector('sl-button')!.click();
      await el.updateComplete;
      const field = root.querySelector<HTMLSelectElement>('[name=user_id]')!;
      expect(field.value).to.equal(available ? 'b' : '');
      expect(field.validity.valid).to.equal(available);
      el.principalId = 'next';
      await waitUntil(
        () => !!root.querySelector('sl-button') && !root.querySelector('form')
      );
    });
  }

  for (const target of ['serverId', 'principalId'] as const) {
    it(`drops controls and drafts before a denied ${target} retarget`, async () => {
      localStorage.setItem('accessToken', 'inert');
      let deny = false;
      const fetch = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
        if (deny || (init?.method && init.method !== 'GET'))
          return new Response(null, { status: 403 });
        if (String(url).endsWith('/members')) return Response.json([]);
        if (String(url).includes('/assignments/'))
          return Response.json({ mode: 'owner' });
        return Response.json([calendar]);
      });
      const el = await fixture<UpstreamConnections>(
        html`<upstream-connections
          .serverId=${target === 'serverId' ? 'calendar' : ''}
          .principalId=${target === 'principalId' ? 'first' : ''}
        ></upstream-connections>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => !!root.querySelector('sl-button'));
      root.querySelector('sl-button')!.click();
      await el.updateComplete;
      const form = root.querySelector('form')!;
      expect(form).to.exist;
      deny = true;
      el[target] = 'next';
      await el.updateComplete;
      expect(root.textContent).not.to.contain('Calendar');
      await waitUntil(() => !!root.querySelector('[role=alert]'));
      expect(root.querySelector('sl-button, form, table')).to.be.null;
      form.dispatchEvent(new Event('submit'));
      expect(fetch.getCalls().every(({ args }) => args[1]?.method === 'GET')).to
        .be.true;
    });
  }

  it('rechecks the personal identity on a fresh inventory with unchanged status', async () => {
    localStorage.setItem('accessToken', 'inert');
    const inventory = {
      id: 'calendar',
      name: calendar.name,
      auth_type: calendar.auth_type,
      connection_mode: 'per_member',
      member_connection_state: calendar.state,
      status: 'active',
    };
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(Response.json([calendar]));
    fetch.onSecondCall().resolves(new Response(null, { status: 403 }));
    const el = await fixture<UpstreamConnections>(
      html`<upstream-connections
        .inventory=${[inventory]}
      ></upstream-connections>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.textContent!.includes('Previous identity'));
    el.inventory = el.inventory!.map((server) => ({ ...server }));
    await el.updateComplete;
    expect(root.textContent).not.to.contain('Previous identity');
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('sl-button')).to.be.null;
  });

  it('does not continue a stale roster read against the next principal', async () => {
    localStorage.setItem('accessToken', 'inert');
    let release!: (response: Response) => void;
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url) => {
      if (String(url).endsWith('/members'))
        return new Promise<Response>((resolve) => (release = resolve));
      return Response.json([calendar]);
    });
    const el = await fixture<UpstreamConnections>(
      html`<upstream-connections principalId="first"></upstream-connections>`
    );
    await waitUntil(() => !!release);
    fetch.onThirdCall().resolves(new Response(null, { status: 403 }));
    el.principalId = 'next';
    await waitUntil(() => !!el.shadowRoot!.querySelector('[role=alert]'));
    release(Response.json([]));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(fetch.calledThrice).to.be.true;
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
      if (String(url).includes('/assignments/agent/example-agent')) {
        if (init?.method === 'PUT') {
          expect(String(url)).to.match(/example-agent\/reviewed$/);
          mode = JSON.parse(String(init.body)).mode;
          return new Response(null, {
            status: 204,
            headers: { 'X-Assignment-Id': 'fresh' },
          });
        }
        return Response.json({
          mode,
          id: mode === 'member' ? 'fresh' : null,
          state: mode === 'member' ? 'consent_required' : 'disconnected',
          user_id: 'operator',
        });
      }
      if (String(url).endsWith('/members'))
        return Response.json([
          { user_id: 'operator', username: 'Operator', state: 'connected' },
        ]);
      return Response.json([
        {
          server_id: 'example',
          name: 'Calendar',
          auth_type: 'bearer',
          state: 'connected',
          grant_revision: 'reviewed',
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
    expect(panel.textContent).to.contain('Unassigned');
    expect(panel.textContent).not.to.contain('Connected');
    panel.querySelectorAll('sl-button')[1].click();
    await el.updateComplete;
    const select = panel.querySelector('select')!;
    select.value = 'operator';
    select.dispatchEvent(new Event('change'));
    panel.querySelector('form')!.requestSubmit();
    await waitUntil(() => panel.textContent!.includes('Awaiting consent'));
  });

  it('uses the personal OAuth endpoint from the directory', async () => {
    localStorage.setItem('accessToken', 'example-session');
    const fetch = sinon.stub(window, 'fetch').callsFake(async (_, init) =>
      init?.method === 'GET'
        ? Response.json([
            {
              server_id: 'example',
              name: 'Calendar',
              auth_type: 'oauth',
              state: 'disconnected',
            },
          ])
        : new Response(null, { status: 403 })
    );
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
    expect(fetch.firstCall.args[1]?.method).to.equal('GET');
    expect(fetch.secondCall.args[0]).to.equal(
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
        expect(panel.shadowRoot!.textContent).to.contain('Use own connection');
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
          id: 'binding',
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
          return Response.json({ id: 'binding', mode: 'service', ...failed });
        return Response.json([
          {
            server_id: 'example',
            name: 'Calendar',
            auth_type: 'oauth',
            can_administer: true,
            grant_revision: 'reviewed',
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
      const scope = personal
        ? ''
        : '/assignments/' + kind + '/machine/reviewed';
      expect(fetch.lastCall.args[0]).to.equal(
        '/api/v1/upstream-connections/example' + scope + '/authorize-token'
      );
      expect(fetch.lastCall.args[1]?.method).to.equal('POST');
      expect(
        fetch.getCalls().filter((c) => c.args[1]?.method !== 'GET')
      ).to.have.length(1);
    });
  }

  for (const change of ['role', 'binding', 'state', 'target', 'mode']) {
    it(`blocks a dedicated retry after a change of ${change}`, async () => {
      localStorage.setItem('accessToken', 'inert');
      let changed = false;
      const fetch = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
        if (init?.method !== 'GET') return new Response(null, { status: 403 });
        if (String(url).endsWith('/members')) return Response.json([]);
        if (String(url).includes('/assignments/'))
          return Response.json({
            id: changed && change === 'binding' ? 'other' : 'binding',
            agent_id: changed && change === 'target' ? 'other' : 'agent',
            mode: changed && change === 'mode' ? 'owner' : 'service',
            state:
              changed && change === 'state'
                ? 'connected'
                : 'reconnect_required',
            sign_in_error: 'access_denied',
          });
        return Response.json([
          {
            ...calendar,
            auth_type: 'oauth',
            can_administer: !(changed && change === 'role'),
          },
        ]);
      });
      const panel = await fixture<UpstreamConnections>(
        html`<upstream-connections principalId="agent"></upstream-connections>`
      );
      const root = panel.shadowRoot!;
      await waitUntil(() => root.textContent!.includes('Retry'));
      changed = true;
      root.querySelector('sl-button')!.click();
      await waitUntil(() => !!root.querySelector('[role=alert]'));
      expect(fetch.getCalls().every((c) => c.args[1]?.method === 'GET')).to.be
        .true;
      expect(root.textContent).not.to.contain('Retry');
    });
  }

  it('stops watching a stuck sign-in and clears the old label on sign-out', async () => {
    localStorage.setItem('accessToken', 'inert');
    const fetch = sinon
      .stub(window, 'fetch')
      .callsFake(async () =>
        Response.json([
          { ...calendar, state: 'connecting', auth_type: 'oauth' },
        ])
      );
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections></upstream-connections>`
    );
    await clock.tickAsync(100);
    expect(panel.shadowRoot!.textContent).not.to.contain('Previous identity');
    await clock.tickAsync(12 * 60_000);
    const count = fetch.callCount;
    expect(count).to.be.greaterThan(1);
    await clock.tickAsync(60_000);
    expect(fetch.callCount).to.equal(count);
    localStorage.removeItem('accessToken');
    window.dispatchEvent(new Event('auth-change'));
    await panel.updateComplete;
    expect(panel.shadowRoot!.textContent).not.to.contain('Calendar');
  });

  it('keeps self-service available without a refused roster', async () => {
    localStorage.setItem('accessToken', 'inert');
    sinon
      .stub(window, 'fetch')
      .callsFake(async (url) =>
        String(url).endsWith('/members')
          ? new Response(null, { status: 403 })
          : Response.json([calendar])
      );
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections serverId="calendar"></upstream-connections>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-button'));
    expect(root.querySelector('table')).to.be.null;
    expect(root.textContent).to.contain('Previous identity');
  });

  it('does not follow a pending retry across sign-out', async () => {
    localStorage.setItem('accessToken', 'inert');
    let release!: () => void;
    const fetch = sinon.stub(window, 'fetch').callsFake(async (_, init) => {
      if (init?.method === 'POST') {
        return new Promise<Response>((resolve) => {
          release = () => resolve(Response.json({ authorize_token: 'inert' }));
        });
      }
      return Response.json([
        {
          ...calendar,
          auth_type: 'oauth',
          state: 'reconnect_required',
          sign_in_error: 'invalid_scope',
        },
      ]);
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections></upstream-connections>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-button'));
    root.querySelector('sl-button')!.click();
    await waitUntil(() => !!release);
    const count = fetch.callCount;
    localStorage.removeItem('accessToken');
    window.dispatchEvent(new Event('auth-change'));
    release();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(fetch.callCount).to.equal(count);
    expect(root.querySelector('sl-button')).to.be.null;
  });

  it('does not replay a refused Retry with a replacement session', async () => {
    localStorage.setItem('accessToken', 'original');
    let attempts = 0;
    const fetch = sinon.stub(window, 'fetch').callsFake(async (_, init) => {
      if (init?.method === 'POST') {
        attempts++;
        if (attempts === 1) {
          localStorage.setItem('accessToken', 'replacement');
          window.dispatchEvent(new Event('auth-change'));
        }
        return new Response(null, { status: 401 });
      }
      return Response.json([
        {
          ...calendar,
          auth_type: 'oauth',
          state: 'reconnect_required',
          sign_in_error: 'expired',
        },
      ]);
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections></upstream-connections>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-button'));
    root.querySelector('sl-button')!.click();
    await waitUntil(() => attempts > 0 && !root.querySelector('sl-button'));
    expect(attempts).to.equal(1);
    expect(String(fetch.lastCall.args[0])).to.equal(
      '/api/v1/upstream-connections/calendar/authorize-token'
    );
  });

  it('keeps the assignment draft through a passive update', async () => {
    localStorage.setItem('accessToken', 'inert');
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url) => {
      if (String(url).endsWith('/members')) return Response.json([]);
      if (String(url).includes('/assignments/'))
        return Response.json({
          mode: 'service',
          id: 'binding',
          state: 'connecting',
          agent_id: 'agent',
        });
      return Response.json([{ ...calendar, auth_type: 'oauth' }]);
    });
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections principalId="agent"></upstream-connections>`
    );
    await clock.tickAsync(100);
    const root = panel.shadowRoot!;
    Array.from(root.querySelectorAll('sl-button'))
      .find((b) => b.textContent!.trim() === 'Assign connection')!
      .click();
    await panel.updateComplete;
    const draft = root.querySelector('select')!;
    draft.value = 'owner';
    draft.dispatchEvent(new Event('change'));
    const count = fetch.callCount;
    await clock.tickAsync(30100);
    expect(fetch.callCount).to.equal(count);
    expect(root.querySelector('select')!.value).to.equal('owner');
    root.querySelectorAll('form sl-button')[1].click();
    await clock.tickAsync(30100);
    expect(fetch.callCount).to.be.greaterThan(count);
    expect(fetch.getCalls().every((c) => c.args[1]?.method === 'GET')).to.be
      .true;
  });

  it('does not authorize an old key after it becomes agent-bound', async () => {
    localStorage.setItem('accessToken', 'inert');
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url) => {
      if (String(url).endsWith('/auth/api-keys/key'))
        return Response.json({
          id: 'key',
          managed_agent_id: 'agent',
        });
      if (String(url).endsWith('/members')) return Response.json([]);
      if (String(url).includes('/assignments/'))
        return Response.json({
          mode: 'service',
          id: 'binding',
          state: 'reconnect_required',
          sign_in_error: 'expired',
        });
      return Response.json([{ ...calendar, auth_type: 'oauth' }]);
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections
        kind="key"
        sourceKeyId="key"
        principalId="key"
      ></upstream-connections>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-button'));
    root.querySelector('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(fetch.getCalls().some((c) => c.args[1]?.method === 'POST')).to.be
      .false;
    expect(root.querySelector('sl-button')).to.be.null;
  });

  it('discards a draft after its assignment changes before Save', async () => {
    localStorage.setItem('accessToken', 'inert');
    let binding = 'initial';
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url) => {
      if (String(url).endsWith('/members')) return Response.json([]);
      if (String(url).includes('/assignments/'))
        return Response.json({
          mode: 'owner',
          id: binding,
          agent_id: 'agent',
        });
      return Response.json([calendar]);
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections principalId="agent"></upstream-connections>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-button'));
    root.querySelector('sl-button')!.click();
    await panel.updateComplete;
    binding = 'replacement';
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('form')).to.be.null;
    expect(fetch.getCalls().every((c) => c.args[1]?.method === 'GET')).to.be
      .true;
  });
});
