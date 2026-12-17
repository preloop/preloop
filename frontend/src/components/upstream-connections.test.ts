import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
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
      if (String(url).endsWith('/assignments/agent/example-agent')) {
        if (init?.method === 'PUT') {
          mode = JSON.parse(String(init.body)).mode;
          return new Response(null, { status: 204 });
        }
        return Response.json({
          mode,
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

describe('Machine connection choices', () => {
  afterEach(() => {
    resetConfirmDialogForTests();
    sinon.restore();
    localStorage.clear();
  });
  async function load(
    state: string,
    mode: string,
    server = false,
    auth = 'oauth',
    identity = 'Provider account',
    credentialKind = 'oauth',
    kind = 'agent'
  ) {
    localStorage.setItem('accessToken', 'synthetic');
    const machine = {
      mode,
      state,
      credential_kind: credentialKind,
      principal_name: 'Worker',
      kind,
      principal_id: 'worker',
      user_id: mode === 'service' ? undefined : 'member',
      provider_identity: identity,
      last_used_at: '2026-01-01T00:00:00Z',
      authorization_id: 'revision',
    };
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if (init?.method === 'POST' || init?.method === 'PUT')
        return new Response(null, { status: 204 });
      if (String(url).endsWith('/members'))
        return Response.json([
          { user_id: 'member', username: 'Operator', state: 'connected' },
        ]);
      if (String(url).endsWith('/machines')) return Response.json([machine]);
      if (String(url).includes('/assignments/')) return Response.json(machine);
      return Response.json([
        {
          server_id: 'example',
          name: 'Reports',
          auth_type: auth,
          can_administer: true,
          state: 'disconnected',
          assignments: [],
        },
      ]);
    });
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections
        .serverId=${server ? 'example' : ''}
        .principalId=${server ? '' : 'worker'}
        .kind=${kind}
      ></upstream-connections>`
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => root.textContent?.includes('Reports') === true);
    return { root, fetch };
  }

  for (const [state, mode, ...expected] of [
    ['disconnected', 'unassigned', 'Use own connection', 'Assign member'],
    ['connected', 'service', 'Replace', 'Disconnect', 'Provider account'],
    ['connecting', 'service', 'Sign-in in progress'],
    ['reconnect_required', 'service', 'Reconnect', 'expired or was rejected'],
    ['consent_required', 'member', 'Operator', 'Awaiting consent'],
    ['member_unavailable', 'member', 'Refused', 'no longer active'],
    ['connected', 'owner', 'Legacy owner', 'no recorded consent'],
    ['confirmation_required', 'service', 'Confirm account', 'Provider account'],
  ])
    it(`renders ${mode} in ${state}`, async () => {
      const { root } = await load(state, mode);
      for (const text of expected) expect(root.textContent).to.include(text);
      if (state === 'disconnected')
        expect(root.querySelector('sl-button')!.textContent).to.include(
          'Use own connection'
        );
    });

  for (const kind of ['agent', 'key']) {
    it(`saves a restricted key on an OAuth server for a ${kind} without starting sign-in`, async () => {
      const { root, fetch } = await load(
        'disconnected',
        'unassigned',
        false,
        'oauth',
        '',
        '',
        kind
      );
      root.querySelector<HTMLElement>('sl-button')!.click();
      await waitUntil(() => !!root.querySelector('form'));
      expect(root.textContent).to.include('Sign in with a dedicated account');
      expect(root.textContent).to.include('Use an API key');
      root.querySelector<HTMLInputElement>('input[value="key"]')!.click();
      await waitUntil(() => !!root.querySelector('input[name="token"]'));
      const input = root.querySelector<HTMLInputElement>(
        'input[name="token"]'
      )!;
      expect(input.type).to.equal('password');
      expect(input.required).to.be.true;
      input.value = 'restricted';
      root.querySelector('form')!.requestSubmit();
      await waitUntil(() => !root.querySelector('form'));
      const writes = fetch
        .getCalls()
        .filter((c) => ['PUT', 'POST'].includes(c.args[1]?.method || ''));
      expect(writes).to.have.length(1);
      expect(String(writes[0].args[0])).to.include(
        '/assignments/' + kind + '/worker'
      );
      expect(JSON.parse(writes[0].args[1]!.body as string)).to.deep.equal({
        mode: 'service',
        user_id: null,
        token: 'restricted',
      });
      expect(input.value).to.equal('');
    });
  }

  it('starts dedicated OAuth only after saving the service assignment', async () => {
    const { root, fetch } = await load('disconnected', 'unassigned');
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    expect(root.querySelector('input[name="token"]')).not.to.exist;
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() =>
      fetch.getCalls().some((c) => c.args[1]?.method === 'POST')
    );
    const writes = fetch
      .getCalls()
      .filter((c) => ['PUT', 'POST'].includes(c.args[1]?.method || ''));
    expect(writes.map((c) => c.args[1]?.method)).to.deep.equal(['PUT', 'POST']);
    expect(JSON.parse(writes[0].args[1]!.body as string)).to.deep.equal({
      mode: 'service',
      user_id: null,
      token: null,
    });
    expect(String(writes[1].args[0])).to.include(
      '/assignments/agent/worker/authorize-token'
    );
  });

  it('offers replacement instead of OAuth retry after a rejected API key', async () => {
    const { root, fetch } = await load(
      'reconnect_required',
      'service',
      false,
      'oauth',
      '',
      'key'
    );
    expect(root.textContent).to.include('Needs replacement');
    expect(root.textContent).to.include('Replace');
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('input[name="token"]'));
    expect(fetch.getCalls().some((c) => c.args[1]?.method === 'POST')).to.be
      .false;
  });

  it('identifies active keys and lets an admin replace them with OAuth', async () => {
    const { root } = await load(
      'connected',
      'service',
      false,
      'oauth',
      '',
      'key'
    );
    expect(root.textContent).to.include('Own connection · API key');
    expect(root.textContent).not.to.include('Identity unverified');
    expect(root.textContent).to.include('Disconnect');
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    expect(root.querySelector<HTMLInputElement>('input[value="key"]')!.checked)
      .to.be.true;
    root.querySelector<HTMLInputElement>('input[value="oauth"]')!.click();
    await waitUntil(() => !root.querySelector('input[name="token"]'));
    expect(root.querySelector('form')!.textContent).to.include('Sign in');
  });

  for (const auth of ['api_key', 'bearer'])
    it(`writes only a fresh ${auth} to the agent assignment`, async () => {
      const { root, fetch } = await load(
        'disconnected',
        'unassigned',
        false,
        auth
      );
      root.querySelector<HTMLElement>('sl-button')!.click();
      await waitUntil(() => !!root.querySelector('input'));
      const input = root.querySelector('input')!;
      expect(input.type).to.equal('password');
      input.value = 'restricted';
      root.querySelector('form')!.requestSubmit();
      await waitUntil(() =>
        fetch.getCalls().some((c) => c.args[1]?.method === 'PUT')
      );
      const request = fetch
        .getCalls()
        .find((c) => c.args[1]?.method === 'PUT')!;
      expect(String(request.args[0])).to.include('/assignments/agent/worker');
      expect(JSON.parse(request.args[1]!.body as string)).to.deep.equal({
        mode: 'service',
        user_id: null,
        token: 'restricted',
      });
      expect(input.value).to.equal('');
    });

  it('asks before enabling an unverified provider account and confirms only the reviewed revision', async () => {
    const { root, fetch } = await load(
      'confirmation_required',
      'service',
      false,
      'oauth',
      ''
    );
    const confirm = root.querySelector<HTMLElement>('sl-button')!;
    confirm.click();
    expect(await answerConfirmDialog(false)).to.include('Identity unverified');
    expect(fetch.getCalls().some((c) => c.args[1]?.method === 'POST')).to.equal(
      false
    );
    confirm.click();
    await answerConfirmDialog(true);
    await waitUntil(() =>
      fetch.getCalls().some((c) => c.args[1]?.method === 'POST')
    );
    const request = fetch.getCalls().find((c) => c.args[1]?.method === 'POST')!;
    expect(String(request.args[0])).to.include(
      '/assignments/agent/worker/confirm'
    );
    expect(JSON.parse(request.args[1]!.body as string)).to.deep.equal({
      authorization_id: 'revision',
    });
  });

  it('lists callers separately and links to the agent credential row', async () => {
    const { root } = await load('connected', 'service', true);
    expect(root.textContent).to.include('Members');
    expect(root.textContent).to.include('Agents and keys');
    expect(
      root.querySelector('a[href*="agents/worker"]')?.getAttribute('href')
    ).to.include('tab=credentials&assign=example');
  });
});
