import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './notification-preferences-view';
import { NotificationPreferencesView } from './notification-preferences-view';
import { invalidateApiCaches } from '../../api';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';

const tick = (ms = 150) => new Promise((r) => setTimeout(r, ms));

const PREFS = {
  id: 'pref-1',
  preferred_channel: 'email',
  enable_email: true,
  enable_mobile_push: false,
  stagger_email: true,
  mobile_device_tokens: [
    {
      platform: 'ios',
      token: 'abcdefghijklmnopqrstuvwxyz',
      registered_at: '2026-03-01T10:00:00Z',
    },
  ],
};

describe('NotificationPreferencesView', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    // /me is cached module-wide; without this the admin and non-admin cases
    // would see whichever profile the previous test cached.
    invalidateApiCaches();
  });

  afterEach(() => {
    fetchStub?.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  function stubPrefs(prefs: unknown, status = 200) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify(prefs), { status }));
  }

  for (const enabled of [true, false]) {
    it(`respects the Chat capability when linking settings (${enabled})`, async () => {
      fetchStub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input) =>
          Response.json(
            String(input).endsWith('/features')
              ? { features: { chat_connections: enabled } }
              : PREFS
          )
        );
      const el = await fixture<NotificationPreferencesView>(
        html`<notification-preferences-view></notification-preferences-view>`
      );
      await waitUntil(() => !!el.shadowRoot!.querySelector('h1'));
      if (enabled)
        await waitUntil(() =>
          el.shadowRoot!.textContent!.includes('Not connected')
        );
      expect(el.shadowRoot!.textContent!.includes('Not connected')).to.equal(
        enabled
      );
      expect(
        !!el.shadowRoot!.querySelector('a[href="/console/settings/chat"]')
      ).to.equal(enabled);
    });
  }

  for (const [frame, sends, on] of [
    ['new', true, true],
    ['new', false, false],
    ['classic', false, true],
  ] as const)
    it(`shows email as ${on ? 'on' : 'off'} in ${frame} when the server ${sends ? 'can' : 'cannot'} send it`, async () => {
      setNewConsoleForTest(frame === 'new');
      try {
        fetchStub = sinon
          .stub(window, 'fetch')
          .callsFake(async (input) =>
            Response.json(
              String(input).endsWith('/features')
                ? { features: { email_delivery: sends } }
                : { ...PREFS, enable_mobile_push: true }
            )
          );
        const el = await fixture<NotificationPreferencesView>(
          html`<notification-preferences-view></notification-preferences-view>`
        );
        const email = () =>
          [...el.shadowRoot!.querySelectorAll('sl-switch')].find((s) =>
            s.textContent!.includes('Email notifications')
          )!;
        await waitUntil(() => !!email());
        await tick();
        await el.updateComplete;
        expect(email().checked).to.equal(on);
        expect(email().disabled).to.equal(!on);
        const said = el.shadowRoot!.textContent!;
        expect(said.includes('This server cannot send email.')).to.equal(!on);
        // Delaying an email that is never sent is no choice.
        expect(said.includes('Quiet duplicate alerts')).to.equal(on);
        expect(
          fetchStub
            .getCalls()
            .every((c) => (c.args[1]?.method ?? 'GET') === 'GET')
        ).to.equal(true);
      } finally {
        resetConsolePreferencesForTest();
      }
    });

  for (const enabled of [true, false]) {
    it(`keeps the Chat connections shortcut in the new frame (${enabled})`, async () => {
      setNewConsoleForTest(true);
      try {
        fetchStub = sinon
          .stub(window, 'fetch')
          .callsFake(async (input) =>
            Response.json(
              String(input).endsWith('/features')
                ? { features: { chat_connections: enabled } }
                : PREFS
            )
          );
        const el = await fixture<NotificationPreferencesView>(
          html`<notification-preferences-view></notification-preferences-view>`
        );
        await waitUntil(
          () => !!el.shadowRoot!.querySelector('view-header sl-button')
        );
        if (enabled)
          await waitUntil(
            () => !!el.shadowRoot!.querySelector('a.chat-shortcut')
          );
        await el.updateComplete;
        const link = el.shadowRoot!.querySelector('a.chat-shortcut');
        expect(!!link).to.equal(enabled);
        if (link) expect(link.textContent!.trim()).to.equal('Chat connections');
      } finally {
        resetConsolePreferencesForTest();
      }
    });
  }

  for (const modern of [false, true]) {
    for (const state of [
      'missing',
      'linked',
      'failure',
      'off',
      'blocked',
      'disabled',
    ]) {
      it(`renders Slack state ${state} in modern=${modern}`, async () => {
        setNewConsoleForTest(modern);
        try {
          fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
            const url = String(input);
            if (url.endsWith('/features'))
              return Response.json({ features: { chat_connections: true } });
            if (url.includes('/chat/connections'))
              return Response.json({
                can_manage: true,
                connections:
                  state === 'missing'
                    ? []
                    : [
                        {
                          id: 'one',
                          provider: 'slack',
                          name: 'Workspace',
                          linked: true,
                          enabled: state !== 'disabled',
                          worker_ready: state !== 'failure',
                          approval_notifications: state !== 'off',
                          external_user_id: 'UMEMBER',
                        },
                      ],
              });
            if (url.endsWith('/users/me'))
              return Response.json({
                permissions: state === 'blocked' ? [] : ['decide_approvals'],
              });
            return Response.json(PREFS);
          });
          const el = await fixture(
            html`<notification-preferences-view></notification-preferences-view>`
          );
          const root = el.shadowRoot!;
          const expected = {
            missing: 'Connect Slack',
            linked: 'Linked as',
            failure: 'Not delivering',
            off: 'You won’t get approval messages in this direct chat',
            blocked: 'Nothing to send',
            disabled: 'This chat connection is disabled.',
          }[state]!;
          await waitUntil(() => root.textContent!.includes(expected));
          if (state === 'off')
            expect(root.querySelector('[data-testid="stagger-email-toggle"]'))
              .to.exist;
          if (state === 'blocked')
            expect(
              Array.from(root.querySelectorAll('sl-switch')).find((s) =>
                s.textContent?.includes('Slack')
              )!.disabled
            ).to.equal(true);
        } finally {
          resetConsolePreferencesForTest();
        }
      });
    }
  }

  it('updates Slack automatically after the member sends the command', async () => {
    let issued = false;
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      if (url.endsWith('/features'))
        return Response.json({ features: { chat_connections: true } });
      if (url.endsWith('/chat/connections'))
        return Response.json({
          connections: [
            {
              id: 'one',
              provider: 'slack',
              name: 'Workspace',
              linked: issued,
              enabled: true,
              worker_ready: true,
              approval_notifications: issued,
              open_dm_url: 'https://example.com/',
            },
          ],
        });
      if (url.endsWith('/approval-notifications')) {
        issued = true;
        return Response.json({
          enabled: false,
          link: {
            code: 'SAMPLE',
            expires_at: new Date(Date.now() + 60000).toISOString(),
          },
        });
      }
      return Response.json(PREFS);
    });
    const el = await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.textContent!.includes('Workspace'));
    const toggle = Array.from(root.querySelectorAll('sl-switch')).find((s) =>
      s.textContent?.includes('Slack')
    )!;
    toggle.checked = true;
    toggle.dispatchEvent(new CustomEvent('sl-change'));
    await waitUntil(() => root.textContent!.includes('Open Slack'));
    expect(toggle.checked).to.equal(false);
    await waitUntil(() => root.textContent!.includes('Linked as'), undefined, {
      timeout: 4900,
    });
    expect(toggle.checked).to.equal(true);
    expect(root.textContent).not.to.include('SAMPLE');
  });

  for (const [provider, label] of [
    ['slack', 'Slack'],
    ['mattermost', 'Mattermost'],
    ['discord', 'Discord'],
    ['teams', 'Microsoft Teams'],
  ]) {
    it(`offers enabled ${label} connections and starts pairing from the switch`, async () => {
      const connection = {
        id: 'enabled',
        provider,
        name: 'Sample workspace',
        enabled: true,
        linked: false,
      };
      fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
        const url = String(input);
        if (url.endsWith('/features'))
          return Response.json({ features: { chat_connections: true } });
        if (url.endsWith('/chat/connections'))
          return Response.json({
            connections: [
              connection,
              {
                ...connection,
                id: 'disabled',
                name: 'Disabled workspace',
                enabled: false,
              },
            ],
          });
        if (url.endsWith('/enabled/approval-notifications')) {
          expect(init?.method).to.equal('PUT');
          expect(JSON.parse(String(init?.body))).to.deep.equal({
            enabled: true,
          });
          return Response.json({
            enabled: false,
            link: {
              code: 'SAMPLE',
              instruction: 'Pair your account',
              expires_at: new Date(Date.now() + 600000).toISOString(),
            },
          });
        }
        return Response.json(PREFS);
      });
      const el = await fixture(
        html`<notification-preferences-view></notification-preferences-view>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => root.textContent!.includes('Sample workspace'));
      expect(root.textContent).not.to.contain('Disabled workspace');
      const toggle = [...root.querySelectorAll('sl-switch')].find((t) =>
        t.textContent?.includes(label)
      )!;
      toggle.checked = true;
      toggle.dispatchEvent(new CustomEvent('sl-change'));
      await waitUntil(() => root.textContent!.includes('SAMPLE'));
      expect(toggle.checked).to.be.false;
      expect(root.querySelector('sl-copy-button')).to.exist;
      expect(root.textContent).to.contain('Cancel');
    });
  }

  it('sends a private test and shows delivery history for the linked connection', async () => {
    let tested = false;
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/features'))
        return Response.json({ features: { chat_connections: true } });
      if (url.endsWith('/chat/connections')) {
        return Response.json({
          connections: [
            {
              id: 'linked',
              provider: 'mattermost',
              name: 'Sample workspace',
              enabled: true,
              linked: true,
              approval_notifications: true,
              approval_delivery: {
                last_failed_at: '2026-03-01T10:00:00Z',
                last_failure: 'Provider refused delivery',
                last_cancelled_at: '2026-03-01T10:02:00Z',
                last_cancellation: 'Member already responded',
                ...(tested && { last_delivered_at: '2026-03-01T10:01:00Z' }),
              },
            },
          ],
        });
      }
      if (url.endsWith('/linked/test-approval')) {
        expect(init?.method).to.equal('POST');
        tested = true;
        return Response.json({ id: 'test-job' }, { status: 202 });
      }
      if (url.endsWith('/linked/deliveries')) {
        return Response.json({
          deliveries: [{ id: 'test-job', status: 'delivered' }],
        });
      }
      return Response.json(PREFS);
    });
    const el = await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() =>
      root.textContent!.includes('Provider refused delivery')
    );
    const button = [...root.querySelectorAll('sl-button')].find((item) =>
      item.textContent?.includes('Send a test approval to me')
    )!;
    button.click();
    await waitUntil(() =>
      root.textContent!.includes('Test approval delivered.')
    );
    expect(root.textContent).to.contain('Last delivered');
    expect(root.textContent).to.contain('Last failure');
    expect(root.textContent).to.contain('Last cancellation');
    expect(root.textContent).to.contain('Member already responded');
  });

  it('renders preferences and registered devices after loading', async () => {
    fetchStub = stubPrefs(PREFS);
    const el = (await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    )) as NotificationPreferencesView;
    await tick();
    await el.updateComplete;
    expect((el as any).isLoading).to.be.false;
    // The page word is said once, in the title; the sections are named for
    // what they hold.
    expect(el.shadowRoot?.querySelector('h1')?.textContent).to.equal(
      'Notifications'
    );
    const sections = Array.from(
      el.shadowRoot?.querySelectorAll('.section-title') || []
    ).map((node) => (node.textContent || '').trim());
    expect(sections).to.include('Channels');
    expect(sections).to.include('Devices');
    expect(sections).to.not.include('Notification Channels');
    expect(el.shadowRoot?.querySelectorAll('sl-switch').length).to.equal(2);
    expect(el.shadowRoot?.querySelector('.device-item')).to.exist;

    // Unregister is outline, and the store links are default buttons rather
    // than two primary paints at the foot of a settings page.
    const unregister = el.shadowRoot?.querySelector(
      '.device-item sl-button[variant="danger"]'
    );
    expect(unregister?.hasAttribute('outline')).to.equal(true);
    const store = Array.from(
      el.shadowRoot?.querySelectorAll('.app-store-links sl-button') || []
    );
    expect(store).to.have.lengthOf(2);
    store.forEach((button) => {
      expect(button.getAttribute('variant')).to.equal('default');
    });
  });

  it('shows the empty state when no devices are registered', async () => {
    fetchStub = stubPrefs({ ...PREFS, mobile_device_tokens: [] });
    const el = (await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    )) as NotificationPreferencesView;
    await tick();
    await el.updateComplete;
    expect(el.shadowRoot?.textContent).to.contain(
      'No mobile devices registered'
    );
  });

  it('shows an error message when preferences fail to load', async () => {
    fetchStub = stubPrefs({ detail: 'boom' }, 500);
    const el = (await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    )) as NotificationPreferencesView;
    await tick();
    await el.updateComplete;
    expect((el as any).errorMessage)
      .to.be.a('string')
      .and.not.equal('');
    expect(el.shadowRoot?.querySelector('sl-alert[variant="danger"]')).to.exist;
  });

  it('persists an email-toggle change via the preferences endpoint', async () => {
    fetchStub = stubPrefs(PREFS);
    const el = (await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    )) as NotificationPreferencesView;
    await waitUntil(
      () => el.shadowRoot?.querySelector('sl-switch') !== null,
      'preferences must render before they can be changed',
      { timeout: 10000 }
    );
    await el.updateComplete;
    await (el as any).handleToggleEmail({ target: { checked: false } });
    const putCall = fetchStub
      .getCalls()
      .find((c) => (c.args[1]?.method || 'GET') === 'PUT');
    expect(putCall, 'a PUT request should be sent').to.exist;
    expect(String(putCall!.args[0])).to.contain(
      '/api/v1/notification-preferences/me'
    );
  });

  it('labels each switch with its own text', async () => {
    fetchStub = stubPrefs({ ...PREFS, enable_mobile_push: true });
    const el = (await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    )) as NotificationPreferencesView;
    await tick();
    await el.updateComplete;
    const labels = [...el.shadowRoot!.querySelectorAll('sl-switch')].map(
      (toggle) => toggle.textContent?.trim()
    );
    expect(labels).to.deep.equal([
      'Email notifications',
      'Mobile push notifications',
      'Quiet duplicate alerts',
    ]);
  });

  it('hides the quiet-alerts toggle unless both channels are enabled', async () => {
    fetchStub = stubPrefs(PREFS);
    const el = (await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    )) as NotificationPreferencesView;
    await tick();
    await el.updateComplete;
    expect(el.shadowRoot?.querySelector('[data-testid="stagger-email-toggle"]'))
      .to.not.exist;
  });

  it('shows the quiet-alerts toggle when email and push are enabled', async () => {
    fetchStub = stubPrefs({
      ...PREFS,
      enable_email: true,
      enable_mobile_push: true,
      stagger_email: true,
    });
    const el = (await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    )) as NotificationPreferencesView;
    await tick();
    await el.updateComplete;
    expect(el.shadowRoot?.textContent).to.contain('Quiet duplicate alerts');
    expect(el.shadowRoot?.querySelector('[data-testid="stagger-email-toggle"]'))
      .to.exist;
  });

  it('persists a quiet-alerts toggle change via PUT', async () => {
    fetchStub = stubPrefs({
      ...PREFS,
      enable_email: true,
      enable_mobile_push: true,
      stagger_email: true,
    });
    const el = (await fixture(
      html`<notification-preferences-view></notification-preferences-view>`
    )) as NotificationPreferencesView;
    await tick();
    await el.updateComplete;
    await (el as any).handleToggleStaggerEmail({ target: { checked: false } });
    await tick();
    const putCall = fetchStub
      .getCalls()
      .find((c) => (c.args[1]?.method || 'GET') === 'PUT');
    expect(putCall, 'a PUT request should be sent').to.exist;
    expect(String(putCall!.args[0])).to.contain(
      '/api/v1/notification-preferences/me'
    );
    const body = JSON.parse(String(putCall!.args[1]?.body || '{}'));
    expect(body.stagger_email).to.equal(false);
  });

  describe('admin test send', () => {
    /** Routes the profile call to an admin/non-admin user and the test-push
     * call to a canned provider result; everything else returns PREFS. */
    function stubAdminAndTestPush(opts: {
      isSuperuser: boolean;
      testPushBody?: unknown;
      testPushStatus?: number;
    }) {
      return sinon.stub(window, 'fetch').callsFake(async (input, init) => {
        const url =
          typeof input === 'string'
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;
        if (url.includes('/auth/users/me')) {
          return new Response(
            JSON.stringify({ id: 'u1', is_superuser: opts.isSuperuser }),
            { status: 200 }
          );
        }
        if (url.includes('/me/test-push')) {
          return new Response(JSON.stringify(opts.testPushBody ?? {}), {
            status: opts.testPushStatus ?? 200,
          });
        }
        return new Response(JSON.stringify(PREFS), { status: 200 });
      });
    }

    async function mount() {
      const el = (await fixture(
        html`<notification-preferences-view></notification-preferences-view>`
      )) as NotificationPreferencesView;
      await tick();
      await el.updateComplete;
      return el;
    }

    it('hides the test-send controls from non-admins', async () => {
      fetchStub = stubAdminAndTestPush({ isSuperuser: false });
      const el = await mount();
      expect((el as any).isAdmin).to.be.false;
      expect(el.shadowRoot?.querySelector('.test-send-card')).to.not.exist;
    });

    it('shows the test-send controls to admins', async () => {
      fetchStub = stubAdminAndTestPush({ isSuperuser: true });
      const el = await mount();
      await waitUntil(
        () => (el as any).isAdmin === true,
        'admin profile should resolve before the test-send card',
        { timeout: 4000 }
      );
      expect((el as any).isAdmin).to.be.true;
      expect(el.shadowRoot?.querySelector('.test-send-card')).to.exist;
      expect(el.shadowRoot?.textContent).to.contain('Send test approval');
      expect(el.shadowRoot?.textContent).to.contain('Send test question');
    });

    it('keeps the Admin chip out of the test-send heading', async () => {
      fetchStub = stubAdminAndTestPush({ isSuperuser: true });
      const el = await mount();
      await waitUntil(
        () => el.shadowRoot?.querySelector('.test-send-card'),
        'test-send card should render for admins',
        { timeout: 4000 }
      );
      const heading = el.shadowRoot!.querySelector('.test-send-card h2')!;
      expect(heading.textContent!.trim()).to.equal('Test push delivery');
      const chip = el.shadowRoot!.querySelector('.test-send-title sl-badge');
      expect(chip?.textContent?.trim()).to.equal('Admin');
    });

    it('posts the requested kind to the test-push endpoint', async () => {
      fetchStub = stubAdminAndTestPush({
        isSuperuser: true,
        testPushBody: {
          kind: 'question',
          request_id: 'r1',
          sent: 1,
          failed: 0,
          results: [],
        },
      });
      const el = await mount();
      await (el as any).handleSendTest('question');
      await tick();

      const call = fetchStub
        .getCalls()
        .find((c) => String(c.args[0]).includes('/me/test-push'));
      expect(call, 'a test-push request should be sent').to.exist;
      expect(call!.args[1]?.method).to.equal('POST');
      expect(JSON.parse(String(call!.args[1]?.body))).to.deep.equal({
        kind: 'question',
      });
    });

    it('surfaces the verbatim provider error for a failed device', async () => {
      const providerError =
        'The registration token is not a valid FCM registration token';
      fetchStub = stubAdminAndTestPush({
        isSuperuser: true,
        testPushBody: {
          kind: 'approval',
          request_id: 'r1',
          sent: 0,
          failed: 1,
          results: [
            {
              platform: 'android',
              token: 'cXqNs9Tg...ZZZZ',
              transport: 'fcm',
              success: false,
              error: providerError,
              error_reason: 'invalid_token',
              remediation: 'Check the Firebase project.',
              project_id: 'preloop-ai',
            },
          ],
        },
      });
      const el = await mount();
      await (el as any).handleSendTest('approval');
      await tick();
      await el.updateComplete;

      const text = el.shadowRoot?.textContent ?? '';
      expect(text).to.contain(providerError);
      expect(text).to.contain('invalid_token');
      expect(text).to.contain('preloop-ai');
      expect(el.shadowRoot?.querySelector('.test-result-item.failed')).to.exist;
    });

    it('renders a delivered result on success', async () => {
      fetchStub = stubAdminAndTestPush({
        isSuperuser: true,
        testPushBody: {
          kind: 'approval',
          request_id: 'r1',
          sent: 1,
          failed: 0,
          results: [
            {
              platform: 'android',
              token: 'cXqNs9Tg...ZZZZ',
              transport: 'fcm',
              success: true,
            },
          ],
        },
      });
      const el = await mount();
      await (el as any).handleSendTest('approval');
      await tick();
      await el.updateComplete;

      expect(el.shadowRoot?.querySelector('.test-result-item.ok')).to.exist;
      expect(el.shadowRoot?.textContent).to.contain('Delivered');
    });

    it('reports a failed test-send request without throwing', async () => {
      fetchStub = stubAdminAndTestPush({
        isSuperuser: true,
        testPushBody: { detail: 'Rate limit exceeded' },
        testPushStatus: 429,
      });
      const el = await mount();
      await (el as any).handleSendTest('approval');
      await tick();
      await el.updateComplete;

      expect((el as any).testError)
        .to.be.a('string')
        .and.not.equal('');
      expect((el as any).isSendingTest).to.equal(null);
    });
  });

  describe('device_registered replays (D6)', () => {
    let subscribeStub: sinon.SinonStub;
    let handler: ((message: unknown) => void) | null;

    beforeEach(() => {
      handler = null;
      subscribeStub = sinon
        .stub(unifiedWebSocketManager, 'subscribe')
        .callsFake((type: string, cb: any) => {
          if (type === 'device_registered') {
            handler = cb;
          }
          return () => {};
        });
    });

    afterEach(() => {
      subscribeStub.restore();
    });

    async function mount() {
      const el = (await fixture(
        html`<notification-preferences-view></notification-preferences-view>`
      )) as NotificationPreferencesView;
      await waitUntil(
        () => handler !== null,
        'the view should subscribe to device_registered'
      );
      await el.updateComplete;
      return el;
    }

    it('ignores a registration stamped before the page opened', async () => {
      fetchStub = stubPrefs(PREFS);
      const el = await mount();
      expect(handler, 'the view should subscribe to device_registered').to.be.a(
        'function'
      );

      handler!({
        type: 'device_registered',
        platform: 'ios',
        registered_at: '2020-01-01T00:00:00Z',
      });
      await tick();
      await el.updateComplete;

      expect((el as any).successMessage).to.equal('');
    });

    it('announces a registration that happens while the page is open', async () => {
      fetchStub = stubPrefs(PREFS);
      const el = await mount();

      handler!({
        type: 'device_registered',
        platform: 'ios',
        registered_at: new Date(Date.now() + 1000).toISOString(),
      });
      await tick();
      await el.updateComplete;

      expect((el as any).successMessage).to.contain('iOS');
    });

    it('announces a registration stamped inside the clock-skew tolerance', async () => {
      fetchStub = stubPrefs(PREFS);
      const el = await mount();

      // A server clock half a minute behind this browser still produces news.
      handler!({
        type: 'device_registered',
        platform: 'ios',
        registered_at: new Date(Date.now() - 30_000).toISOString(),
      });
      await tick();
      await el.updateComplete;

      expect((el as any).successMessage).to.contain('iOS');
    });

    it('treats an untimestamped registration as history on a fresh page load', async () => {
      fetchStub = stubPrefs({ ...PREFS, mobile_device_tokens: [] });
      const el = await mount();
      const prefsReads = () =>
        fetchStub
          .getCalls()
          .filter((call) =>
            String(call.args[0]).endsWith('/api/v1/notification-preferences/me')
          ).length;
      const before = prefsReads();

      handler!({ type: 'device_registered', platform: 'ios' });
      await tick();
      await el.updateComplete;

      expect((el as any).successMessage).to.equal('');
      expect(el.shadowRoot?.querySelector('sl-alert[variant="success"]')).to.not
        .exist;
      // The device list still refreshes, without the full-page spinner.
      expect(prefsReads()).to.equal(before + 1);
      expect(el.shadowRoot?.querySelector('.loading')).to.not.exist;
    });

    it('reads a zone-less timestamp as UTC, so an old one stays history', async () => {
      fetchStub = stubPrefs(PREFS);
      const el = await mount();
      // Ten minutes before the page opened, without a "Z". Parsed as local
      // time it would land hours in the future west of UTC.
      const stamp = new Date(Date.now() - 10 * 60 * 1000)
        .toISOString()
        .replace('Z', '');
      handler!({
        type: 'device_registered',
        platform: 'android',
        registered_at: stamp,
      });
      await tick();
      await el.updateComplete;
      expect((el as any).successMessage).to.equal('');
    });

    it('announces a registration this page asked for even without a timestamp', async () => {
      fetchStub = stubPrefs(PREFS);
      const el = await mount();
      (el as any).showQRDialog = true;

      handler!({ type: 'device_registered', platform: 'android' });
      await tick();
      await el.updateComplete;

      expect((el as any).successMessage).to.contain('Android');
    });
  });
});
