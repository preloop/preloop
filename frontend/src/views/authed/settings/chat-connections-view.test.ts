import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './chat-connections-view';
import type { ChatConnectionsView } from './chat-connections-view';
const row = {
  id: 'c-1',
  provider: 'slack',
  workspace_id: 'team-1',
  name: 'Team chat',
  enabled: true,
  linked: false,
  external_user_id: null,
  ingress_url: '/api/v1/chat/ingress/c-1',
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
describe('Chat connections', () => {
  let stub: sinon.SinonStub;
  let manage: boolean;
  let linked: boolean;
  let enabled: boolean;
  let denied: boolean;
  let expiry: string;
  let provider: string;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    manage = false;
    provider = 'slack';
    linked = false;
    enabled = true;
    denied = false;
    expiry = new Date(Date.now() + 60000).toISOString();
    stub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const path = String(input);
        const method = init?.method ?? 'GET';
        const connection = {
          ...row,
          provider,
          linked,
          enabled,
          external_user_id: linked ? 'user-1' : null,
        };
        if (path.endsWith('/slack-link/preview'))
          return json({
            slack_user_label: '@member',
            slack_user_id: 'UMEMBER',
            workspace_name: 'Sample',
            workspace_id: 'T1',
            expires_at: new Date(Date.now() + 60000).toISOString(),
          });
        if (path.endsWith('/users/me')) return json({ username: 'Reviewer' });
        if (path.endsWith('/slack-link')) {
          linked = true;
          return json({ linked });
        }
        if (path.endsWith('/link-code'))
          return json(
            denied
              ? { detail: 'Link denied' }
              : {
                  code: 'private-code',
                  expires_at: expiry,
                  instruction: 'Link privately',
                },
            denied ? 403 : 200
          );
        if (path.endsWith('/identity')) {
          linked = false;
          return new Response(null, { status: 204 });
        }
        if (path.endsWith('/deliveries'))
          return json({
            deliveries: [
              {
                id: 'd-1',
                status: 'failed',
                created_at: new Date().toISOString(),
                last_error: 'Provider unavailable',
              },
            ],
          });
        if (method === 'PATCH') {
          enabled = JSON.parse(init!.body as string).enabled;
          return json({ ...connection, enabled });
        }
        if (method === 'POST') return json(connection);
        return json({ connections: [connection], can_manage: manage });
      });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });
  async function view() {
    const el = await fixture<ChatConnectionsView>(
      html`<chat-connections-view></chat-connections-view>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('article'));
    await new Promise((resolve) => setTimeout(resolve, 30));
    return el;
  }
  async function click(el: ChatConnectionsView, action: string) {
    (
      el.shadowRoot!.querySelector(`[data-action="${action}"]`) as HTMLElement
    ).click();
    await new Promise((resolve) => setTimeout(resolve, 30));
    await el.updateComplete;
  }
  it('saves one account destination at a time and rolls back a refusal', async () => {
    let saved = { direct_messages: false, channels: false };
    stub.callsFake(async (input, init) => {
      if (String(input).endsWith('/chat/approval-content')) {
        expect(init.method).to.equal('PATCH');
        const { destination, enabled } = JSON.parse(init.body);
        if (destination === 'channels')
          return json({ detail: 'Access denied' }, 403);
        saved = { ...saved, [destination]: enabled };
        return json(saved);
      }
      return json({
        connections: [row],
        can_manage: false,
        approval_content: saved,
      });
    });
    const root = (await view()).shadowRoot!;
    const switches = root.querySelectorAll<HTMLInputElement>('sl-switch');
    expect(switches.length).to.equal(2);
    switches[0].click();
    await waitUntil(() => saved.direct_messages);
    await waitUntil(() => !switches[1].disabled);
    switches[1].click();
    await waitUntil(() => root.textContent?.includes('Access denied'));
    expect(switches[0].checked).to.equal(true);
    expect(switches[1].checked).to.equal(false);
  });

  it('hides account choices from ordinary members', async () => {
    expect((await view()).shadowRoot!.querySelector('sl-switch')).to.equal(
      null
    );
  });

  it('shows the four health states for Teams', async () => {
    stub.callsFake(async () =>
      json({
        connections: [
          {
            ...row,
            provider: 'teams',
            linked: true,
            configured: true,
            worker_ready: true,
            callback_seen: true,
          },
        ],
        can_manage: false,
      })
    );
    const el = await view();
    const text = el.shadowRoot!.textContent!;
    expect(text).to.include('Configured');
    expect(text).to.include('Worker ready');
    expect(text).to.include('Provider event received');
    expect(text).to.include('Your account is linked');
  });
  it('saves the selected default flow and can clear it', async () => {
    manage = true;
    stub.callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes('/flows'))
        return json([
          {
            id: 'flow-1',
            name: 'Documents',
            chat_alias: 'docs',
            is_enabled: true,
          },
        ]);
      if (init?.method === 'PATCH')
        return json({ ...row, ...JSON.parse(init.body as string) });
      return json({ connections: [row], can_manage: true });
    });
    const el = await view();
    const select = el.shadowRoot!.querySelector(
      '[data-field="default-flow"]'
    ) as any;
    expect(select.textContent).to.contain('Documents (docs)');
    select.value = 'flow-1';
    select.dispatchEvent(new Event('sl-change'));
    await waitUntil(() =>
      stub.getCalls().some((call) => call.args[1]?.method === 'PATCH')
    );
    const patch = stub
      .getCalls()
      .find((call) => call.args[1]?.method === 'PATCH')!;
    expect(JSON.parse(patch.args[1].body)).to.deep.equal({
      default_flow_id: 'flow-1',
    });
    await new Promise((resolve) => setTimeout(resolve, 30));
    select.value = 'none';
    select.dispatchEvent(new Event('sl-change'));
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(JSON.parse(stub.lastCall.args[1].body)).to.deep.equal({
      default_flow_id: null,
    });
  });
  it('discards old identity responses after disconnect and reconnect', async () => {
    let finish!: (response: Response) => void;
    stub.onFirstCall().returns(
      new Promise<Response>((resolve) => {
        finish = resolve;
      })
    );
    const el = await fixture<ChatConnectionsView>(
      html`<chat-connections-view></chat-connections-view>`
    );
    el.remove();
    document.body.append(el);
    await waitUntil(() => !!el.shadowRoot!.querySelector('article'));
    finish(
      json({
        connections: [{ ...row, name: 'Old account', linked: true }],
        can_manage: true,
      })
    );
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(el.shadowRoot!.textContent).not.to.include('Old account');
    expect(el.shadowRoot!.querySelector('[data-action="create"]')).to.equal(
      null
    );
  });

  it('lets members link privately without management controls', async () => {
    const el = await view();
    expect(
      el.shadowRoot!.querySelector(
        'a[href="/console/settings/notification-preferences"]'
      )
    ).to.exist;
    expect(
      stub.getCalls().some((call) => String(call.args[0]).includes('/flows'))
    ).to.equal(false);
    for (const action of ['create', 'toggle'])
      expect(
        el.shadowRoot!.querySelector(`[data-action="${action}"]`)
      ).to.equal(null);
    expect(el.shadowRoot!.querySelector('.endpoint')).to.equal(null);
    await click(el, 'link');
    expect(el.shadowRoot!.textContent).to.include('link private-code');
    expect(
      stub
        .getCalls()
        .find((call) => String(call.args[0]).endsWith('/link-code'))!.args[1]
        .cache
    ).to.equal('no-store');
  });
  it('clears the linking command when a refresh confirms the account is linked', async () => {
    const el = await view();
    await click(el, 'link');
    expect(el.shadowRoot!.querySelector('.link-code')).to.exist;
    linked = true;
    [...el.shadowRoot!.querySelectorAll('sl-button')]
      .find((button) => button.textContent!.trim() === 'Refresh')!
      .click();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Your account is linked')
    );
    expect(el.shadowRoot!.querySelector('.link-code')).to.equal(null);
  });
  it('submits only one Slack test while a delivery is in progress', async () => {
    manage = true;
    const send = stub
      .withArgs('/api/v1/chat/setup/slack/c-1/test')
      .returns(new Promise(() => {}));
    const el = await view();
    const button = [...el.shadowRoot!.querySelectorAll('sl-button')].find(
      (item) => item.textContent!.trim() === 'Send test message'
    )!;
    button.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    button.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    expect(send.callCount).to.equal(1);
  });
  it('updates only the tested connection when Slack confirms the post', async () => {
    manage = true;
    let decision = 'pending';
    const connection = { ...row, linked: true, external_user_id: 'UREVIEW' };
    stub.withArgs('/api/v1/chat/connections').callsFake(async () =>
      json({
        connections: [
          connection,
          { ...connection, id: 'c-2', name: 'Other chat' },
        ],
        can_manage: true,
      })
    );
    stub
      .withArgs('/api/v1/chat/setup/slack/c-1/test')
      .callsFake(async () => json({ delivery_id: 'd-1', message: 'Queued' }));
    stub
      .withArgs('/api/v1/chat/connections/c-1/deliveries?delivery_id=d-1')
      .callsFake(async () =>
        json({
          deliveries: [
            {
              id: 'd-1',
              status: 'delivered',
              decision,
              destination: 'DM to UREVIEW',
              sent: true,
              sent_at: '2026-01-02T07:05:00Z',
              created_at: '2026-01-02T07:04:59Z',
            },
          ],
        })
      );
    stub
      .withArgs('/api/v1/chat/connections/c-1/deliveries?delivery_id=d-1')
      .onFirstCall()
      .resolves(json({}, 503));
    const el = await view();
    const [first, second] = el.shadowRoot!.querySelectorAll('article');
    const test = [...first.querySelectorAll('sl-button')].find(
      (item) => item.textContent!.trim() === 'Test approval'
    )!;
    test.click();
    await waitUntil(() => first.textContent!.includes('Retrying…'));
    await waitUntil(
      () => first.textContent!.includes('Waiting for a decision'),
      'delivery receipt',
      { timeout: 8000 }
    );
    expect(first.textContent).to.include('Sent · DM to UREVIEW');
    expect(second.textContent).not.to.include('Waiting for a decision');
    decision = 'approved';
    await waitUntil(
      () => first.textContent!.includes('Approved'),
      'final decision after Slack closed its watch',
      { timeout: 8000 }
    );
    expect(
      first.querySelector(
        'a[href="/console/settings/notification-preferences"]'
      )
    ).to.exist;
  });

  it('shows the specific test failure and destination next to its button', async () => {
    manage = true;
    stub.withArgs('/api/v1/chat/setup/slack/c-1/test').callsFake(async () =>
      json({
        delivery_id: 'd-2',
        message: 'Queued',
      })
    );
    stub
      .withArgs('/api/v1/chat/connections/c-1/deliveries?delivery_id=d-2')
      .callsFake(async () =>
        json({
          deliveries: [
            {
              id: 'd-2',
              status: 'failed',
              destination: '#CREVIEW',
              last_error: 'Invite the app to the channel.',
              created_at: '2026-01-02T07:05:00Z',
            },
          ],
        })
      );
    const el = await view();
    const test = [...el.shadowRoot!.querySelectorAll('sl-button')].find(
      (item) => item.textContent!.trim() === 'Test approval'
    )!;
    test.click();
    await waitUntil(
      () => el.shadowRoot!.textContent!.includes('#CREVIEW'),
      'failed receipt',
      { timeout: 8000 }
    );
    expect(el.shadowRoot!.textContent).to.include(
      'Invite the app to the channel.'
    );
  });

  it('marks a failed connection until a later confirmed delivery', async () => {
    const health = {
      last_failed_at: '2026-01-02T07:05:00Z',
      last_failure_destination: '#reviews',
      last_failure: 'Reconnect Slack.',
    };
    stub.withArgs('/api/v1/chat/connections').callsFake(async () =>
      json({
        connections: [
          { ...row, approval_delivery: health },
          {
            ...row,
            id: 'c-2',
            approval_delivery: {
              ...health,
              last_delivered_at: '2026-01-02T08:00:00Z',
            },
          },
        ],
        can_manage: false,
      })
    );
    const el = await view();
    const [failed, recovered] = el.shadowRoot!.querySelectorAll('article');
    expect(failed.textContent).to.include('Delivery failed');
    expect(failed.textContent).to.include('Reconnect Slack.');
    expect(failed.textContent).to.include('#reviews');
    expect(recovered.textContent).not.to.include('Delivery failed');
  });

  it('shows Slack app IDs when the connection names match', async () => {
    stub.withArgs('/api/v1/chat/connections').resolves(
      json({
        connections: [
          { ...row, slack_app_id: 'AEXAMPLE1' },
          { ...row, id: 'c-2', slack_app_id: 'AEXAMPLE2', enabled: false },
          {
            ...row,
            id: 'c-3',
            slack_app_id: 'AEXAMPLE3',
            name: 'Another bot',
            enabled: false,
          },
        ],
        can_manage: false,
      })
    );
    const el = await view();
    expect(el.shadowRoot!.textContent).to.include('App ID AEXAMPLE1');
    expect(el.shadowRoot!.textContent).to.include('App ID AEXAMPLE2');
    expect(el.shadowRoot!.textContent).not.to.include('AEXAMPLE3');
  });
  for (const [channel, command] of [
    ['mattermost', '/preloop /link private-code'],
    ['discord', '/preloop message:/link private-code'],
  ]) {
    it(`shows the supported ${channel} linking command`, async () => {
      provider = channel;
      const el = await view();
      await click(el, 'link');
      expect(el.shadowRoot!.textContent).to.include('Link privately');
      expect(
        el.shadowRoot!.querySelector('.link-code code')!.textContent
      ).to.equal(command);
      expect(
        (
          el.shadowRoot!.querySelector(
            '.link-code sl-copy-button'
          ) as HTMLElement & { value: string }
        ).value
      ).to.equal(command);
    });
  }
  it('pages past ineligible flows without fetching details', async () => {
    manage = true;
    const offsets: number[] = [];
    stub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), location.href);
      if (url.pathname.includes('/flows')) {
        expect(url.pathname).to.equal('/api/v1/flows/lookup');
        expect(url.searchParams.get('purpose')).to.equal('chat');
        const skip = Number(url.searchParams.get('skip'));
        offsets.push(skip);
        return json(
          skip < 1000
            ? Array.from({ length: 500 }, (_, i) => ({
                id: String(i + skip),
                name: 'Unavailable',
              }))
            : [{ id: 'last', name: 'Last', chat_alias: 'last' }]
        );
      }
      return json({ connections: [row], can_manage: true });
    });
    const el = await view();
    expect(offsets).to.eql([0, 500, 1000]);
    expect(el.shadowRoot!.querySelector('sl-option[value="last"]')).to.exist;
  });

  it('withholds partial defaults and preset installs at the paging bound', async () => {
    manage = true;
    const batch = Array.from({ length: 500 }, (_, i) => ({
      id: String(i),
      name: 'Sample',
      chat_alias: 'sample',
    }));
    let pages = 0;
    stub.callsFake(async (input: RequestInfo | URL) => {
      if (String(input).includes('/flows/lookup')) {
        pages++;
        return json(batch);
      }
      return json({ connections: [row], can_manage: true });
    });
    const el = await view();
    expect(pages).to.equal(50);
    expect(el.shadowRoot!.querySelector('[data-field="default-flow"]')).not.to
      .exist;
    expect(el.shadowRoot!.querySelector('[role=alert]')).to.exist;
    expect(
      stub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/flows/presets'))
    ).to.be.false;
  });

  it('offers only chat-compatible defaults', async () => {
    manage = true;
    stub
      .withArgs(
        sinon.match((url: unknown) => String(url).includes('/api/v1/flows'))
      )
      .resolves(
        json([
          {
            id: 'normal',
            name: 'Documents',
            chat_alias: 'docs',
            is_enabled: true,
          },
          {
            id: 'review',
            name: 'Review',
          },
        ])
      );
    const el = await view();
    expect(el.shadowRoot!.querySelector('sl-option[value="normal"]')).to.exist;
    expect(el.shadowRoot!.querySelector('sl-option[value="review"]')).not.to
      .exist;
  });
  it('reports denied and expired linking without exposing proof', async () => {
    const el = await view();
    denied = true;
    await click(el, 'link');
    expect(el.shadowRoot!.textContent).to.include('Link denied');
    denied = false;
    expiry = new Date(Date.now() - 1000).toISOString();
    await click(el, 'link');
    expect(el.shadowRoot!.textContent).to.include('expired');
    expect(el.shadowRoot!.querySelector('.link-code')).to.equal(null);
  });
  it('removes proof at expiry', async () => {
    const el = await view();
    expiry = new Date(Date.now() + 300).toISOString();
    await click(el, 'link');
    expect(el.shadowRoot!.querySelector('.link-code')).to.exist;
    await waitUntil(() => !el.shadowRoot!.querySelector('.link-code'));
  });
  it('cancels the Slack link without consuming the offer', async () => {
    history.replaceState(null, '', '#slack-link=c-1.UMEMBER.example-proof');
    const el = await view();
    await waitUntil(
      () => !!el.shadowRoot!.querySelector('sl-dialog sl-checkbox')
    );
    el.shadowRoot!.querySelector<HTMLElement>('sl-dialog [autofocus]')!.click();
    await waitUntil(() => !location.hash);
    expect(linked).to.equal(false);
    expect(
      stub.getCalls().some((c) => String(c.args[0]).endsWith('/slack-link'))
    ).to.equal(false);
  });
  it('consumes the Slack link offer once, including after unlinking', async () => {
    const original = location.href;
    try {
      history.replaceState(null, '', '#slack-link=c-1.UMEMBER.example-proof');
      const el = await view();
      await waitUntil(() =>
        el.shadowRoot!.textContent!.includes('Anyone using this Slack account')
      );
      expect(linked).to.equal(false);
      expect(
        el.shadowRoot!.querySelector('sl-dialog')!.getAttribute('label')
      ).to.include('@member');
      const offer = Array.from(
        el.shadowRoot!.querySelectorAll('sl-button')
      ).find((button) => button.textContent?.includes('Link Slack account'))!;
      offer.click();
      await waitUntil(() => linked && !location.hash);
      const request = stub
        .getCalls()
        .find((call) => String(call.args[0]).endsWith('/c-1/slack-link'))!;
      expect(request.args[1].method).to.equal('POST');
      expect(JSON.parse(request.args[1].body)).to.deep.equal({
        slack_user_id: 'UMEMBER',
        proof: 'example-proof',
        approval_notifications: false,
      });
      await waitUntil(
        () => !!el.shadowRoot!.querySelector('[data-action="unlink"]')
      );
      await click(el, 'unlink');
      expect(el.shadowRoot!.textContent).not.to.include('Link Slack account');
    } finally {
      history.replaceState(null, '', original);
    }
  });

  it('unlinks the current identity and refreshes', async () => {
    linked = true;
    const el = await view();
    await click(el, 'unlink');
    expect(
      stub
        .getCalls()
        .some(
          (call) =>
            String(call.args[0]).endsWith('/c-1/identity') &&
            call.args[1].method === 'DELETE'
        )
    ).to.equal(true);
    expect(el.shadowRoot!.querySelector('[data-action="link"]')).to.exist;
  });
  it('shows absolute admin endpoint and saves enabled state', async () => {
    manage = true;
    const el = await view();
    expect(
      el.shadowRoot!.querySelector('.endpoint code')!.textContent
    ).to.equal(`${window.location.origin}${row.ingress_url}`);
    await click(el, 'toggle');
    expect(enabled).to.equal(false);
    expect(
      el
        .shadowRoot!.querySelector('[data-action="link"]')!
        .hasAttribute('disabled')
    ).to.equal(true);
  });
  it('shows delivery failure', async () => {
    const el = await view();
    await click(el, 'deliveries');
    expect(el.shadowRoot!.textContent).to.include('Failed');
    expect(el.shadowRoot!.textContent).to.include('Provider unavailable');
  });
  it('refreshes callback and worker status while the card is open', async () => {
    let count = 0;
    stub.callsFake(async () =>
      json({
        can_manage: false,
        connections: [
          {
            ...row,
            worker_ready: ++count > 1,
            callback_seen: count > 1,
          },
        ],
      })
    );
    const el = await view();
    expect(el.shadowRoot!.textContent).to.contain('Waiting for worker');
    await waitUntil(
      () => el.shadowRoot!.textContent!.includes('Provider event received'),
      'poll for callback',
      { timeout: 9000 }
    );
    expect(el.shadowRoot!.textContent).to.contain('Worker ready');
  });
  it('creates a chat preset and sets the first flow as the default', async () => {
    const created: any[] = [];
    let savedDefault = '';
    stub.callsFake(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/flows/presets'))
        return json([
          {
            id: 'template',
            slug: 'ask-preloop',
            name: 'Ask Preloop',
            agent_type: 'opencode',
            prompt_template: 'Answer',
            agent_config: { chat_account_assistant: true },
          },
        ]);
      if (url.includes('/agents?')) return json({ items: [] });
      if (url.includes('/flows/lookup?')) return json([]);
      if (url.endsWith('/flows') && init?.method === 'POST') {
        created.push(JSON.parse(init.body as string));
        return json({ ...created[0], id: 'created' });
      }
      if (init?.method === 'PATCH') {
        savedDefault = JSON.parse(init.body as string).default_flow_id;
        return json({ ...row, default_flow_id: savedDefault });
      }
      return json({ can_manage: true, connections: [row] });
    });
    const el = await view();
    const button = Array.from(
      el.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) =>
      b.textContent!.replace(/\s+/g, ' ').includes('Add Ask Preloop')
    );
    expect(button?.textContent).to.contain('as default');
    (button as HTMLElement).click();
    await waitUntil(() => savedDefault === 'created');
    expect(created[0].chat_alias).to.equal('preloop');
    expect(created[0].source_preset_id).to.equal('template');
  });

  it('uses the discovery wizard and accepts its completed connection', async () => {
    manage = true;
    const el = await view();
    await click(el, 'create');
    const wizard = el.shadowRoot!.querySelector('chat-setup-wizard')!;
    expect(wizard).not.to.equal(null);
    wizard.dispatchEvent(
      new CustomEvent('chat-connection-created', {
        detail: { ...row, id: 'new', name: 'Discovered team' },
        bubbles: true,
        composed: true,
      })
    );
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('chat-setup-wizard')).to.equal(null);
    expect(el.shadowRoot!.textContent).to.include('Discovered team');
  });
  it('removes the credential wizard on cancellation and disconnect', async () => {
    manage = true;
    const el = await view();
    await click(el, 'create');
    const wizard = el.shadowRoot!.querySelector('chat-setup-wizard')!;
    wizard.dispatchEvent(
      new CustomEvent('chat-setup-cancel', { bubbles: true, composed: true })
    );
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('chat-setup-wizard')).to.equal(null);
    await click(el, 'create');
    el.remove();
    document.body.append(el);
    await waitUntil(
      () => !!el.shadowRoot!.querySelector('[data-action="create"]')
    );
    expect(el.shadowRoot!.querySelector('chat-setup-wizard')).to.equal(null);
  });
});
