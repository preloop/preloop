import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { UpstreamConnections } from './upstream-connections';
import './upstream-connections';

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
    expect(el.shadowRoot!.textContent).to.contain('Status unavailable');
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

describe('Machine connection recovery', () => {
  const members = [
    { user_id: 'first', username: 'Member A', state: 'connected' },
    { user_id: 'second', username: 'Member B', state: 'reconnect_required' },
  ];
  let roster: typeof members;
  let assignment: Record<string, unknown>;
  let admin: boolean;
  let writes: string[];
  let denied: boolean;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'example-session');
    roster = members;
    assignment = { mode: 'member', user_id: 'second', id: 'named' };
    admin = true;
    denied = false;
    writes = [];
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if ((init?.method || 'GET') !== 'GET') {
        writes.push(String(url));
        return Response.json({}, { status: 403 });
      }
      if (String(url).endsWith('/members')) return Response.json(roster);
      if (String(url).includes('/assignments/'))
        return denied
          ? Response.json({}, { status: 404 })
          : Response.json(assignment);
      return Response.json([
        {
          server_id: 'calendar',
          name: 'Calendar',
          auth_type: 'oauth',
          state: 'connected',
          can_administer: admin,
          provider_identity: 'Operator grant',
        },
      ]);
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    expect(writes).to.deep.equal([]);
  });
  async function mount(): Promise<UpstreamConnections> {
    const panel = await fixture<UpstreamConnections>(
      html`<upstream-connections
        kind="key"
        principalId="first-key"
        .ownerId=${'first'}
      ></upstream-connections>`
    );
    await waitUntil(
      () =>
        !!panel.shadowRoot!.querySelector(
          'sl-button, [role=alert], [role=status]'
        )
    );
    return panel;
  }
  async function editor(
    panel: UpstreamConnections
  ): Promise<HTMLSelectElement> {
    panel.shadowRoot!.querySelector('sl-button')!.click();
    await panel.updateComplete;
    return panel.shadowRoot!.querySelector<HTMLSelectElement>(
      'select[name=user_id]'
    )!;
  }

  it('restores a saved second member and discards the draft on retarget', async () => {
    const panel = await mount();
    const root = panel.shadowRoot!;
    expect(root.textContent).to.include(
      'Member B · awaiting consent · Needs sign-in'
    );
    expect((await editor(panel)).value).to.equal('second');
    assignment = { mode: 'owner', user_id: 'first' };
    panel.principalId = 'other-key';
    await waitUntil(() => root.textContent!.includes('Owner connection'));
    expect(root.querySelector('form')).to.be.null;
    expect(root.textContent).not.to.include('Operator grant');
  });
  it('requires a deliberate replacement for a missing member', async () => {
    roster = members.slice(0, 1);
    const panel = await mount();
    const select = await editor(panel);
    expect(select.value).to.equal('');
    expect(select.validity.valueMissing).to.equal(true);
    expect(
      panel.shadowRoot!.querySelector('sl-button[type=submit]')
    ).to.have.property('disabled', true);
  });
  it('does not silently select the first member for a new assignment', async () => {
    assignment = { mode: 'unassigned' };
    const panel = await mount();
    await editor(panel);
    const mode = panel.shadowRoot!.querySelector('select')!;
    mode.value = 'member';
    mode.dispatchEvent(new Event('change'));
    await panel.updateComplete;
    expect(
      panel.shadowRoot!.querySelector('select[name=user_id]')
    ).to.have.property('value', '');
  });
  it('rejects a stale consent or member before submitting the assignment', async () => {
    const panel = await mount();
    await editor(panel);
    roster = members.slice(0, 1);
    panel.shadowRoot!.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!panel.shadowRoot!.querySelector('[role=alert]'));
    expect(panel.shadowRoot!.querySelector('form')).to.be.null;
  });
  it('uses the exact saved member and stops after a cancelled MFA challenge', async () => {
    const panel = await mount();
    const path =
      '/api/v1/upstream-connections/calendar/assignments/key/first-key';
    const refused = (window.fetch as sinon.SinonStub).withArgs(
      path,
      sinon.match({ method: 'PUT' })
    );
    refused.callsFake(async () =>
      Response.json(
        { detail: { code: 'step_up_required', methods: ['totp'] } },
        { status: 401 }
      )
    );
    await editor(panel);
    panel.shadowRoot!.querySelector('form')!.requestSubmit();
    await waitUntil(
      () =>
        !!document
          .querySelector('step-up-dialog')
          ?.shadowRoot?.querySelector('sl-button[slot=footer]')
    );
    const prompt = document.querySelector('step-up-dialog')!;
    try {
      prompt
        .shadowRoot!.querySelector<HTMLElement>('sl-button[slot=footer]')!
        .click();
      await waitUntil(() => !!panel.shadowRoot!.querySelector('[role=alert]'));
      expect(refused.calledOnce).to.equal(true);
      expect(JSON.parse(refused.firstCall.args[1].body).user_id).to.equal(
        'second'
      );
      expect(panel.shadowRoot!.querySelector('form')).to.be.null;
    } finally {
      prompt.remove();
    }
  });

  it('does not show an old owner as connected after ownership changes', async () => {
    assignment = { mode: 'owner', user_id: 'first' };
    const panel = await mount();
    await editor(panel);
    panel.ownerId = 'second';
    await waitUntil(() => !panel.shadowRoot!.querySelector('form'));
    expect(panel.shadowRoot!.textContent).not.to.include('Connected');
    expect(panel.shadowRoot!.textContent).to.include('Owner changed');
  });
  it('does not offer assignment for unknown or mismatched answers', async () => {
    assignment = { mode: 'service', api_key_id: 'another-key' };
    const panel = await mount();
    expect(panel.shadowRoot!.querySelector('sl-button')).to.be.null;
    expect(panel.shadowRoot!.textContent).to.include('unavailable');
  });
  it('never infers dedicated health from a personal grant', async () => {
    assignment = { mode: 'service' };
    const panel = await mount();
    expect(panel.shadowRoot!.textContent).to.include(
      'Dedicated service connection'
    );
    expect(panel.shadowRoot!.textContent).to.include('Status unavailable');
    expect(panel.shadowRoot!.textContent).not.to.include('Connected');
  });
  it('hands an ordinary owner to an administrator without reading a roster', async () => {
    admin = false;
    const panel = await mount();
    expect(panel.shadowRoot!.textContent).to.include('account admin');
    expect(panel.shadowRoot!.querySelector('sl-button,form')).to.be.null;
    expect((window.fetch as sinon.SinonStub).callCount).to.equal(1);
  });
  it('drops a client summary and its draft when the account changes', async () => {
    const cache = new ConsoleReadCache({
      account: 'account',
      person: 'first',
      effectivePerson: 'first',
      scope: 'own',
      accessRevision: 'one',
    });
    setConsoleSession({ cache, enabled: true, permissions: [] });
    try {
      const server = {
        id: 'calendar',
        name: 'Calendar',
        auth_type: 'bearer',
        connection_mode: 'per_member',
        member_connection_state: 'disconnected',
      };
      const panel = await fixture<UpstreamConnections>(
        html`<upstream-connections .summary=${server}></upstream-connections>`
      );
      const root = panel.shadowRoot!;
      root.querySelector('sl-button')!.click();
      await waitUntil(() => !!root.querySelector('form'));
      setConsoleSession(null);
      await panel.updateComplete;
      expect(root.querySelector('form, sl-button')).to.be.null;
      expect((window.fetch as sinon.SinonStub).called).to.be.false;
    } finally {
      setConsoleSession(null);
    }
  });

  it('withdraws an editor after the server or management permission disappears', async () => {
    const panel = await mount();
    await editor(panel);
    admin = false;
    panel.shadowRoot!.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!panel.shadowRoot!.querySelector('[role=alert]'));
    expect(panel.shadowRoot!.querySelector('sl-button, form')).to.be.null;
    admin = true;
    panel.focusServer = 'missing';
    await waitUntil(() =>
      panel.shadowRoot!.textContent?.includes('Check the service')
    );
    expect(panel.shadowRoot!.querySelector('[data-server], form')).to.be.null;
    expect(panel.shadowRoot!.activeElement).to.be.null;
  });

  it('removes controls when the refreshed assignment is unavailable', async () => {
    const panel = await mount();
    await editor(panel);
    denied = true;
    panel.inventory = [];
    await waitUntil(() => !!panel.shadowRoot!.querySelector('[role=alert]'));
    expect(panel.shadowRoot!.querySelector('sl-button,form')).to.be.null;
    expect(panel.shadowRoot!.textContent).not.to.include('Member B');
  });
});
