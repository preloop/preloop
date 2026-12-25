import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { getApiKey } from '../api';
import { assignableKey, boundAgent } from '../views/authed/settings/key-facts';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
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
          return Response.json({
            mode: 'member',
            user_id: 'b',
            id: 'assignment',
            state: 'connected',
          });
        return Response.json([calendar]);
      });
      const el = await fixture<UpstreamConnections>(
        html`<upstream-connections principalId="first"></upstream-connections>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => !!root.querySelector('sl-button'));
      Array.from(root.querySelectorAll('sl-button'))
        .find((b) => b.textContent!.trim() === 'Replace')!
        .click();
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
          return Response.json({
            mode: 'owner',
            id: 'assignment',
            state: 'connected',
          });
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
      // Response bodies and Lit renders finish independently of the poll timer.
      const waitForStatusChange = (previous?: string): Promise<string> =>
        new Promise((resolve) => {
          const root = el.shadowRoot!;
          const check = (): void => {
            const status = root.querySelector('sl-badge')?.textContent;
            if (!status || status === previous) return;
            observer.disconnect();
            resolve(status);
          };
          const observer = new MutationObserver(check);
          observer.observe(root, {
            childList: true,
            characterData: true,
            subtree: true,
          });
          check();
        });
      const pending = await waitForStatusChange();
      expect(el.shadowRoot!.textContent).to.contain('Sign-in in progress');
      expired = true;
      await clock.tickAsync(30_000);
      await waitForStatusChange(pending);
      expect(el.shadowRoot!.textContent).to.contain('Request expired');
      const count = fetch.callCount;
      await clock.tickAsync(60_000);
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
          return Response.json({
            id: 'binding',
            mode: 'service',
            credential_kind: 'oauth',
            ...failed,
          });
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
    expect(fetch.callCount).to.equal(1);
    await clock.tickAsync(29_800);
    expect(fetch.callCount).to.equal(1);
    for (let i = 0; i < 22; i++) {
      await clock.tickAsync(30_000);
      for (let j = 0; j < 12 && fetch.callCount < i + 2; j++)
        await clock.tickAsync(10);
    }
    const count = fetch.callCount;
    expect(count).to.equal(23);
    await clock.tickAsync(60_000);
    expect(fetch.callCount).to.equal(count);
    localStorage.removeItem('accessToken');
    window.dispatchEvent(new Event('auth-change'));
    await panel.updateComplete;
    expect(panel.shadowRoot!.textContent).not.to.contain('Calendar');
  });

  for (const administrator of [true, false]) {
    it(`explains an expired sign-in to ${administrator ? 'an administrator' : 'a member'}`, async () => {
      localStorage.setItem('accessToken', 'inert');
      sinon.stub(window, 'fetch').callsFake(async (input) => {
        const url = input instanceof Request ? input.url : String(input);
        if (url.endsWith('/members'))
          return Response.json([
            {
              user_id: 'jane',
              username: 'Jane Doe',
              state: 'reconnect_required',
              expired_attempts: 2,
            },
            {
              user_id: 'john',
              username: 'John Doe',
              state: 'reconnect_required',
              expired_attempts: 1,
            },
          ]);
        if (url.endsWith('/machines')) return Response.json([]);
        return Response.json([
          {
            server_id: 'calendar',
            name: 'Calendar',
            auth_type: 'oauth',
            state: 'reconnect_required',
            sign_in_error: 'expired',
            can_administer: administrator,
            assignments: [],
          },
        ]);
      });
      const el = await fixture<UpstreamConnections>(
        html`<upstream-connections serverId="calendar"></upstream-connections>`
      );
      await waitUntil(() => el.shadowRoot!.querySelector('.guidance'));
      const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain(
        'Calendar did not send you back within 10 minutes.'
      );
      expect(text).to.contain('You need your own account at Calendar.');
      expect(text).to.contain('Retry');
      const register = el.shadowRoot!.querySelector('[data-register-client]');
      if (administrator) {
        expect(register).to.exist;
        const notices = el.shadowRoot!.querySelectorAll('.stuck');
        expect(notices.length).to.equal(1);
        expect(notices[0].textContent!.replace(/\s+/g, ' ')).to.contain(
          'Jane Doe started sign-in to Calendar 2 times in a row'
        );
      } else {
        expect(register).not.to.exist;
        expect(text).to.contain('ask your administrator');
        expect(text).not.to.contain('Jane Doe');
      }
    });
  }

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

  for (const change of [
    'permission',
    'person',
    'owner',
    'assignment',
    'principal',
    'service',
  ]) {
    it('cancels a dedicated return on a late change of ' + change, async () => {
      localStorage.setItem('accessToken', 'inert');
      const cache = new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account: 'account',
        scope: 'own',
        accessRevision: 'one',
      });
      setConsoleSession({
        enabled: true,
        cache,
        permissions: ['manage_account'],
      });
      const requests: string[] = [];
      let late = false;
      const reads: string[] = [];
      sinon.stub(window, 'fetch').callsFake(async (url, init) => {
        const path = String(url);
        if ((init?.method ?? 'GET') !== 'GET') {
          requests.push(init!.method + ' ' + path);
          late = true;
          return Response.json({ authorize_token: 'inert' });
        }
        reads.push(path);
        if (path.endsWith('/auth/users/me')) {
          expect(init?.cache).to.equal('no-store');
          return Response.json({
            id: 'self',
            person_id: late && change === 'person' ? 'other' : 'self',
            account_id: 'account',
            permissions:
              late && change === 'permission' ? [] : ['manage_account'],
          });
        }
        if (path.includes('/agents/worker?'))
          return Response.json({
            agent: {
              id: 'worker',
              lifecycle_state: 'active',
              owner_user_id: late && change === 'owner' ? 'other' : 'self',
            },
          });
        if (path.endsWith('/members')) return Response.json([]);
        if (path.includes('/assignments/'))
          return Response.json({
            id: late && change === 'assignment' ? 'next' : 'binding',
            mode: 'service',
            credential_kind: 'oauth',
            agent_id: late && change === 'principal' ? 'other' : 'worker',
            state:
              late && change === 'service' ? 'connected' : 'reconnect_required',
            sign_in_error: 'expired',
          });
        return Response.json([
          {
            ...calendar,
            auth_type: 'oauth',
            grant_revision: 'reviewed',
            agent_key_header: 'X-Example',
          },
        ]);
      });
      try {
        const panel = await fixture<UpstreamConnections>(
          html`<upstream-connections
            principalId="worker"
            .ownerId=${'self'}
            .focusServer=${'calendar'}
          ></upstream-connections>`
        );
        const root = panel.shadowRoot!;
        await waitUntil(() => root.textContent?.includes('Retry'));
        root.querySelector('sl-button')!.click();
        await waitUntil(() => !!root.querySelector('[role=alert]'));
        expect(requests).to.deep.equal([
          'POST /api/v1/upstream-connections/calendar/assignments/agent/worker/reviewed/authorize-token',
        ]);
        expect(reads.filter((r) => r.endsWith('users/me'))).to.have.length(2);
        expect(root.querySelector('sl-button')).to.be.null;
      } finally {
        setConsoleSession(null);
      }
    });
  }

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
      if (String(url).endsWith('/members'))
        return Response.json([{ user_id: 'member', username: 'Member' }]);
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
      .find((b) => b.textContent!.trim() === 'Assign member')!
      .click();
    await panel.updateComplete;
    const draft = root.querySelector('select')!;
    draft.value = 'member';
    draft.dispatchEvent(new Event('change'));
    const count = fetch.callCount;
    await clock.tickAsync(30100);
    expect(fetch.callCount).to.equal(count);
    expect(root.querySelector('select')!.value).to.equal('member');
    root.querySelectorAll('form sl-button')[1].click();
    await clock.tickAsync(30100);
    expect(fetch.callCount).to.be.greaterThan(count);
    expect(fetch.getCalls().every((c) => c.args[1]?.method === 'GET')).to.be
      .true;
  });

  for (const administrator of [true, false]) {
    it(`offers registering again for an expired service sign-in only to administrators: ${administrator}`, async () => {
      localStorage.setItem('accessToken', 'inert');
      sinon.stub(window, 'fetch').callsFake(async (url) => {
        if (String(url).endsWith('/members')) return Response.json([]);
        if (String(url).includes('/assignments/'))
          return Response.json({
            mode: 'service',
            id: 'binding',
            state: 'reconnect_required',
            sign_in_error: 'expired',
            agent_id: 'agent',
          });
        return Response.json([
          { ...calendar, auth_type: 'oauth', can_administer: administrator },
        ]);
      });
      const panel = await fixture<UpstreamConnections>(
        html`<upstream-connections principalId="agent"></upstream-connections>`
      );
      const text = (): string =>
        panel.shadowRoot!.textContent!.replace(/\s+/g, ' ');
      const [register, ask] = [
        'did not send you back within 10 minutes. If it showed an error, choose Register again on the server.',
        'Ask an account admin to check the provider assignment.',
      ];
      await waitUntil(() => text().includes(administrator ? register : ask));
      expect(text()).not.to.contain(administrator ? ask : register);
    });
  }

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
        sourceKey="key"
        .checkBinding=${async (signal: AbortSignal) => {
          const key = await getApiKey('key', signal);
          return assignableKey(key) && !boundAgent(key);
        }}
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
          state: 'connected',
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
    root.querySelector('input')!.value = 'synthetic';
    binding = 'replacement';
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('form')).to.be.null;
    expect(fetch.getCalls().every((c) => c.args[1]?.method === 'GET')).to.be
      .true;
  });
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
  let revision: string | undefined;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'example-session');
    roster = members;
    assignment = {
      mode: 'member',
      user_id: 'second',
      id: 'named',
      state: 'consent_required',
    };
    admin = true;
    denied = false;
    revision = undefined;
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
          grant_revision: revision,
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
    Array.from(panel.shadowRoot!.querySelectorAll('sl-button'))
      .find((button) =>
        ['Replace', 'Assign member', 'Review access'].includes(
          button.textContent!.trim()
        )
      )!
      .click();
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
    assignment = {
      mode: 'owner',
      user_id: 'first',
      id: 'legacy',
      state: 'connected',
    };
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
    expect(panel.shadowRoot!.querySelector('select')!.required).to.equal(true);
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
    revision = 'reviewed';
    const panel = await mount();
    const path =
      '/api/v1/upstream-connections/calendar/assignments/key/first-key/reviewed';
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
    assignment = {
      mode: 'owner',
      user_id: 'first',
      id: 'legacy',
      state: 'connected',
    };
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
    assignment = { mode: 'service', id: 'dedicated' };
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

describe('Machine connection choices', () => {
  afterEach(() => {
    resetConfirmDialogForTests();
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.clear();
  });
  // The confirmation dialog can also fetch an inline icon with an implicit GET.
  function onlyReads(fetch: sinon.SinonStub): boolean {
    return fetch
      .getCalls()
      .every(
        ({ args: [input, init] }) => new Request(input, init).method === 'GET'
      );
  }

  async function load(
    state: string,
    mode: string,
    server = false,
    auth = 'oauth',
    identity = 'Provider account',
    credentialKind = 'oauth',
    kind = 'agent',
    afterPut = 'current'
  ) {
    localStorage.setItem('accessToken', 'synthetic');
    const machine = {
      id: mode === 'unassigned' ? null : 'binding',
      mode,
      state,
      credential_kind: mode === 'service' ? credentialKind : null,
      principal_name: 'Worker',
      kind,
      principal_id: 'worker',
      user_id: mode === 'service' ? undefined : 'member',
      provider_identity: identity,
      last_used_at: '2026-01-01T00:00:00Z',
      authorization_id:
        state === 'confirmation_required' ? 'revision' : undefined,
    };
    const fetch = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if (init?.method === 'PUT') {
        if (
          ['legacy', 'stale'].includes(afterPut) &&
          String(url).endsWith('/reviewed')
        )
          return new Response('Do not display this', {
            status: afterPut === 'legacy' ? 404 : 409,
          });
        if (afterPut === 'refused')
          return Response.json(
            { detail: { code: 'step_up_required' } },
            { status: 401 }
          );
        const { mode, token } = JSON.parse(String(init.body));
        if (afterPut !== 'unchanged' && mode === 'service') {
          Object.assign(machine, {
            mode,
            id: afterPut === 'swapped' ? 'swapped' : 'fresh',
            state: token ? 'connected' : 'disconnected',
            credential_kind: token ? 'key' : 'oauth',
            provider_identity: undefined,
            user_id: undefined,
            authorization_id: undefined,
          });
        }
        return new Response(null, {
          status: 204,
          headers:
            afterPut === 'no-receipt' ? {} : { 'X-Assignment-Id': 'fresh' },
        });
      }
      if (init?.method === 'POST') {
        if (String(url).endsWith('/authorize-token')) {
          if (afterPut === 'missing-start')
            return new Response(null, { status: 404 });
          if (afterPut === 'switched') machine.credential_kind = 'key';
          return Response.json({ authorize_token: 'synthetic' });
        }
        return new Response(null, { status: 204 });
      }
      if (String(url).endsWith('/members'))
        return Response.json([
          { user_id: 'member', username: 'Operator', state: 'connected' },
          { user_id: 'second', username: 'Second member', state: 'connected' },
        ]);
      if (String(url).endsWith('/machines')) return Response.json([machine]);
      if (String(url).includes('/assignments/')) return Response.json(machine);
      return Response.json([
        {
          server_id: 'example',
          name: 'Reports',
          auth_type: auth,
          grant_revision: afterPut === 'old' ? undefined : 'server-generation',
          agent_key_header: afterPut === 'old' ? undefined : 'X-Service',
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
    const redirect = sinon.stub(panel as any, 'openSignIn');
    return { root, fetch, machine, panel, redirect };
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
        '/assignments/' + kind + '/worker/reviewed'
      );
      expect(JSON.parse(writes[0].args[1]!.body as string)).to.deep.equal({
        mode: 'service',
        user_id: null,
        expected_assignment_id: null,
        expected_grant_revision: 'server-generation',
        token: 'restricted',
      });
      expect(input.value).to.equal('');
    });
  }

  it('does not authorize an unchanged row after a service PUT', async () => {
    const { root, fetch } = await load(
      'disconnected',
      'unassigned',
      false,
      'oauth',
      '',
      '',
      'key',
      'unchanged'
    );
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(
      fetch
        .getCalls()
        .filter((c) => c.args[1]?.method !== 'GET')
        .map((c) => c.args[1]?.method)
    ).to.deep.equal(['PUT']);
  });

  it('starts dedicated OAuth only after saving the service assignment', async () => {
    const { root, fetch, redirect } = await load('disconnected', 'unassigned');
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    expect(root.querySelector('input[name="token"]')).not.to.exist;
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => redirect.calledOnce);
    expect(redirect.firstCall.args[0]).to.equal(
      '/api/v1/mcp-servers/example/oauth/authorize?code=synthetic'
    );
    const writes = fetch
      .getCalls()
      .filter((c) => ['PUT', 'POST'].includes(c.args[1]?.method || ''));
    expect(writes.map((c) => c.args[1]?.method)).to.deep.equal(['PUT', 'POST']);
    expect(JSON.parse(writes[0].args[1]!.body as string)).to.deep.equal({
      mode: 'service',
      user_id: null,
      expected_assignment_id: null,
      expected_grant_revision: 'server-generation',
      token: null,
    });
    expect(JSON.parse(String(writes[1].args[1]?.body))).to.deep.equal({
      expected_assignment_id: 'fresh',
      expected_grant_revision: 'server-generation',
    });
    expect(writes[1].args[1]?.redirect).to.equal('error');
    expect(String(writes[1].args[0])).to.include(
      '/assignments/agent/worker/reviewed/authorize-token'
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
      expect(String(request.args[0])).to.include(
        '/assignments/agent/worker/reviewed'
      );
      expect(JSON.parse(request.args[1]!.body as string)).to.deep.equal({
        mode: 'service',
        user_id: null,
        expected_assignment_id: null,
        expected_grant_revision: 'server-generation',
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

  for (const action of ['Confirm account', 'Disconnect']) {
    it(`refuses a stale ${action} after the reviewed binding changes`, async () => {
      const { root, fetch, machine } = await load(
        'confirmation_required',
        'service'
      );
      const button = Array.from(root.querySelectorAll('sl-button')).find(
        (b) => b.textContent!.trim() === action
      );
      button!.click();
      machine.authorization_id = 'replacement';
      await answerConfirmDialog(true);
      await waitUntil(() => !!root.querySelector('[role=alert]'));
      expect(root.querySelector('.machine')).to.be.null;
      expect(onlyReads(fetch)).to.be.true;
    });
  }

  it('does not disconnect the next caller after a retarget during confirmation', async () => {
    const { root, fetch, panel } = await load('connected', 'service');
    const button = Array.from(root.querySelectorAll('sl-button')).find(
      (b) => b.textContent!.trim() === 'Disconnect'
    );
    button!.click();
    panel.principalId = 'next';
    await panel.updateComplete;
    await answerConfirmDialog(true);
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(onlyReads(fetch)).to.be.true;
  });

  it('does not reassign an unknown dedicated grant as a reconnect', async () => {
    const { root } = await load('unexpected', 'service');
    expect(root.textContent).to.include('Status unavailable');
    expect(root.querySelector('sl-button')).to.be.null;
  });

  it('sends the reviewed assignment ID on disconnect', async () => {
    const { root, fetch } = await load('connected', 'service');
    root.querySelector<HTMLElement>('sl-button[variant=text]')!.click();
    await answerConfirmDialog(true);
    await waitUntil(() =>
      fetch.getCalls().some((c) => c.args[1]?.method === 'PUT')
    );
    const req = fetch.getCalls().find((c) => c.args[1]?.method === 'PUT')!;
    expect(String(req.args[0])).to.match(/worker\/reviewed$/);
    expect(JSON.parse(req.args[1].body)).to.eql({
      mode: 'unassigned',
      expected_assignment_id: 'binding',
      expected_grant_revision: 'server-generation',
    });
  });

  for (const outcome of [
    'refused',
    'swapped',
    'switched',
    'no-receipt',
    'missing-start',
  ]) {
    it(`stops sign-in on a ${outcome} binding without replaying the assignment`, async () => {
      const { root, fetch, redirect } = await load(
        'connected',
        'service',
        false,
        'oauth',
        '',
        'key',
        'key',
        outcome
      );
      root.querySelector<HTMLElement>('sl-button')!.click();
      await waitUntil(() => !!root.querySelector('form'));
      root.querySelector<HTMLInputElement>('input[value="oauth"]')!.click();
      await waitUntil(() => !root.querySelector('input[name="token"]'));
      root.querySelector('form')!.requestSubmit();
      await waitUntil(() => !!root.querySelector('[role=alert]'));
      expect(redirect.called).to.be.false;
      const writes = fetch
        .getCalls()
        .filter((c) => c.args[1]?.method !== 'GET');
      expect(writes.map((c) => c.args[1]?.method)).to.deep.equal(
        ['switched', 'missing-start'].includes(outcome)
          ? ['PUT', 'POST']
          : ['PUT']
      );
      if (outcome === 'missing-start')
        expect(root.textContent).to.contain('choose Sign in');
      if (outcome === 'no-receipt')
        expect(root.textContent).to.contain('Could not verify');
      expect(JSON.parse(String(writes[0].args[1]?.body))).to.include({
        expected_assignment_id: 'binding',
        expected_grant_revision: 'server-generation',
        token: null,
      });
    });
  }

  it('refuses an older sign-in handler without replacing the assignment', async () => {
    const { root, fetch, redirect } = await load(
      'disconnected',
      'service',
      false,
      'oauth',
      '',
      'oauth',
      'agent',
      'missing-start'
    );
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    const writes = fetch.getCalls().filter((c) => c.args[1]?.method !== 'GET');
    expect(writes).to.have.length(1);
    expect(writes[0].args[1]?.method).to.equal('POST');
    expect(String(writes[0].args[0])).to.match(
      /worker\/reviewed\/authorize-token$/
    );
    expect(redirect.called).to.be.false;
    expect(root.textContent).to.contain('updated console');
  });

  it('keeps an explicit second member and never submits the previous key', async () => {
    const { root, fetch, redirect } = await load(
      'connected',
      'service',
      false,
      'oauth',
      '',
      'key'
    );
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('input[name=token]'));
    const token = root.querySelector<HTMLInputElement>('input[name=token]')!;
    token.value = 'discarded';
    Array.from(root.querySelectorAll('sl-button'))
      .find((b) => b.textContent!.trim() === 'Assign member')!
      .click();
    await waitUntil(() => !!root.querySelector('select'));
    const member = root.querySelector('select')!;
    expect(token.value).to.equal('');
    expect(member.value).to.equal('');
    member.value = 'second';
    member.dispatchEvent(new Event('change'));
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !root.querySelector('form'));
    const writes = fetch.getCalls().filter((c) => c.args[1]?.method !== 'GET');
    expect(writes.map((c) => c.args[1]?.method)).to.deep.equal(['PUT']);
    expect(String(writes[0].args[0])).to.match(/worker\/reviewed$/);
    expect(JSON.parse(String(writes[0].args[1]?.body))).to.deep.equal({
      mode: 'member',
      user_id: 'second',
      token: null,
      expected_assignment_id: 'binding',
      expected_grant_revision: 'server-generation',
    });
    expect(redirect.called).to.be.false;
  });

  for (const [state, method] of [
    ['connected', 'unknown'],
    ['confirmation_required', 'key'],
    ['rejected_key', 'oauth'],
  ]) {
    it(`refuses an inconsistent ${method} service reply in ${state}`, async () => {
      const { root, fetch } = await load(
        state,
        'service',
        false,
        'oauth',
        'Hidden identity',
        method
      );
      expect(root.textContent).to.contain('Status unavailable');
      expect(root.textContent).not.to.contain('Hidden identity');
      expect(root.querySelector('sl-button')).to.be.null;
      expect(fetch.getCalls().every((c) => c.args[1]?.method === 'GET')).to.be
        .true;
    });
  }

  for (const [kind, preference, outcome] of [
    ['agent', 'unset', 'legacy'],
    ['key', 'off', 'legacy'],
    ['agent', 'on', 'legacy'],
    ['key', 'on', 'legacy'],
    ['agent', 'off', 'stale'],
    ['key', 'on', 'stale'],
  ]) {
    it(`keeps the ${kind} review without fallback (${preference}, ${outcome})`, async () => {
      if (preference !== 'unset') setNewConsoleForTest(preference === 'on');
      const { root, fetch, redirect } = await load(
        'connected',
        'service',
        false,
        'oauth',
        '',
        'key',
        kind,
        outcome
      );
      root.querySelector<HTMLElement>('sl-button')!.click();
      await waitUntil(() => !!root.querySelector('input[name=token]'));
      const input = root.querySelector<HTMLInputElement>('input[name=token]')!;
      input.value = 'discarded';
      root.querySelector('form')!.requestSubmit();
      await waitUntil(
        () =>
          !root.querySelector('sl-button[loading]') &&
          fetch.getCalls().some((c) => c.args[1]?.method === 'PUT')
      );
      const writes = fetch
        .getCalls()
        .filter((c) => c.args[1]?.method !== 'GET');
      expect(writes).to.have.length(1);
      expect(String(writes[0].args[0])).to.equal(
        `/api/v1/upstream-connections/example/assignments/${kind}/worker/reviewed`
      );
      expect(writes[0].args[1]?.redirect).to.equal('error');
      expect(input.value).to.equal('');
      expect(redirect.called).to.be.false;
      expect(root.textContent)
        .to.contain('Refresh')
        .and.not.contain('Do not display');
      expect(root.querySelector<HTMLInputElement>('input[value=key]')?.checked)
        .to.be.true;
      root.querySelector<HTMLButtonElement>('button')!.click();
      await waitUntil(() => !root.querySelector('[role=alert]'));
      expect(
        fetch.getCalls().filter((c) => c.args[1]?.method !== 'GET')
      ).to.have.length(1);
    });
  }

  it('requires a current source-key check before a dedicated retry', async () => {
    const { panel, root, fetch } = await load(
      'disconnected',
      'service',
      false,
      'oauth',
      '',
      'oauth',
      'key'
    );
    panel.sourceKey = 'worker';
    await panel.updateComplete;
    await waitUntil(() => !!root.querySelector('sl-button'));
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(fetch.getCalls().every((c) => c.args[1]?.method === 'GET')).to.be
      .true;
  });

  it('does not send a key to an older assignment handler', async () => {
    const { root, fetch } = await load(
      'disconnected',
      'unassigned',
      false,
      'oauth',
      '',
      '',
      'agent',
      'old'
    );
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('form'));
    const key = root.querySelector<HTMLInputElement>('input[value="key"]')!;
    expect(key.disabled).to.be.true;
    key.click();
    expect(root.textContent).to.contain('Update the server');
    expect(root.querySelector('input[name="token"]')).to.be.null;
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('Refresh');
    expect(fetch.getCalls().every((c) => c.args[1]?.method === 'GET')).to.be
      .true;
  });

  it('scrubs method changes and cancellation, and replaces a pending sign-in with one key', async () => {
    const { root, fetch } = await load('connecting', 'service');
    const replace = () =>
      Array.from(root.querySelectorAll('sl-button'))
        .find((b) => b.textContent!.trim() === 'Replace')!
        .click();
    for (const action of ['switch', 'cancel', 'submit']) {
      if (!root.querySelector('form')) replace();
      await waitUntil(() => !!root.querySelector('form'));
      root.querySelector<HTMLInputElement>('input[value="key"]')!.click();
      await waitUntil(() => !!root.querySelector('input[name="token"]'));
      expect(root.textContent).to.contain('X-Service');
      const input = root.querySelector<HTMLInputElement>(
        'input[name="token"]'
      )!;
      expect(input.value).to.equal('');
      input.value = 'restricted';
      if (action === 'switch')
        root.querySelector<HTMLInputElement>('input[value="oauth"]')!.click();
      else if (action === 'cancel')
        root.querySelectorAll('form sl-button')[1].click();
      else root.querySelector('form')!.requestSubmit();
      await waitUntil(() => !root.querySelector('input[name="token"]'));
      expect(input.value).to.equal('');
    }
    const writes = fetch.getCalls().filter((c) => c.args[1]?.method !== 'GET');
    expect(writes.map((c) => c.args[1]?.method)).to.deep.equal(['PUT']);
    expect(JSON.parse(String(writes[0].args[1]?.body))).to.include({
      expected_assignment_id: 'binding',
      token: 'restricted',
    });
    expect(root.textContent).to.contain('Own connection · API key');
  });

  it('discards the key on a session replacement before storage notification', async () => {
    const { root, fetch } = await load(
      'connected',
      'service',
      false,
      'oauth',
      '',
      'key'
    );
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('input[name="token"]'));
    const input = root.querySelector<HTMLInputElement>('input[name="token"]')!;
    input.value = 'restricted';
    localStorage.setItem('accessToken', 'other');
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !root.querySelector('form'));
    expect(input.value).to.equal('');
    expect(fetch.getCalls().every((c) => c.args[1]?.method === 'GET')).to.be
      .true;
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
