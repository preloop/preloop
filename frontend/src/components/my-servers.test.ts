import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { memberToken } from '../test-helpers/member-token';
import {
  endTestSession,
  startTestSession,
} from '../test-helpers/console-session';
import { currentConsoleSession, setConsoleSession } from '../console-session';
import { callableSummary } from './my-servers';
import type { MyServers } from './my-servers';

const shop = {
  id: 'shop',
  name: 'Shop',
  status: 'active',
  shared: false,
  auth_type: 'none',
  connection_mode: 'shared',
  sign_in: null,
  callable: 12,
  outcomes: { allowed: 9, approval: 3 },
};

describe('Your servers', () => {
  let reads: URL[];
  let items: object[];
  beforeEach(() => {
    localStorage.setItem('accessToken', memberToken(1));
    startTestSession(true);
    reads = [];
    items = [
      shop,
      {
        ...shop,
        id: 'calendar',
        name: 'Calendar',
        auth_type: 'oauth',
        connection_mode: 'per_member',
        sign_in: { state: 'disconnected', sign_in_error: null },
        callable: 1,
        outcomes: { allowed: 1 },
      },
    ];
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      reads.push(url);
      if (url.pathname.endsWith('/me/servers')) return Response.json({ items });
      const more = url.searchParams.get('cursor') !== '0';
      return Response.json({
        items: [
          {
            id: more ? 'b' : 'a',
            name: more ? 'shop_refund' : 'shop_order',
            description: 'What it does',
            outcome: more ? 'approval' : 'allowed',
            outcome_reason: more
              ? 'Your tool set Support asks for approval.'
              : 'No rule stops it.',
            after_sign_in: false,
          },
        ],
        matched: 2,
        outcomes: { allowed: 1, approval: 1 },
        nextCursor: more ? null : '1',
      });
    });
  });
  afterEach(() => {
    sinon.restore();
    endTestSession();
    localStorage.removeItem('accessToken');
  });

  const text = (host: Element): string =>
    host.shadowRoot!.textContent!.replace(/\s+/g, ' ');
  const mount = async (): Promise<MyServers> => {
    const host = await fixture<MyServers>(html`<my-servers></my-servers>`);
    await waitUntil(() => host.shadowRoot!.querySelector('article'));
    return host;
  };

  it('shows sign-in and what the member can call', async () => {
    const host = await mount();
    expect(text(host)).to.include('12 tools you can call, 3 need approval');
    expect(text(host)).to.include('Once you sign in: 1 tool you can call');
    const embed = host.shadowRoot!.querySelectorAll('upstream-connections');
    expect(embed).to.have.length(1);
    await waitUntil(() =>
      embed[0].shadowRoot?.textContent?.includes('Sign in')
    );
  });

  it('opens the tools with their outcome and why', async () => {
    const host = await mount();
    const button = [
      ...host.shadowRoot!.querySelectorAll<HTMLElement>('sl-button'),
    ].find((b) => /See tools\s+on Shop/.test(b.textContent!))!;
    button.click();
    await waitUntil(() => text(host).includes('shop_order'));
    expect(text(host)).to.include('No rule stops it.');
    [...host.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')]
      .find((b) => b.textContent!.trim() === 'Load more')!
      .click();
    await waitUntil(() => text(host).includes('shop_refund'));
    expect(text(host)).to.include('shop_order');
    expect(text(host)).to.include('Your tool set Support asks for approval.');
    const select = host.shadowRoot!.querySelector('select')!;
    select.value = 'approval';
    select.dispatchEvent(new Event('change'));
    await waitUntil(
      () => reads[reads.length - 1].searchParams.get('outcome') === 'approval'
    );
  });

  it('says so when there is nothing or the read failed', async () => {
    items = [];
    const empty = await fixture<MyServers>(html`<my-servers></my-servers>`);
    await waitUntil(() => text(empty).includes('No servers yet'));
    // Someone who may connect one is not sent to ask for it.
    expect(empty.shadowRoot!.querySelector('a')).to.equal(null);
    setConsoleSession({
      enabled: true,
      permissions: ['view_mcp_servers'],
      cache: currentConsoleSession()!.cache,
    });
    const member = await fixture<MyServers>(html`<my-servers></my-servers>`);
    await waitUntil(() => text(member).includes('No servers yet'));
    const ask = member.shadowRoot!.querySelector('a')!;
    expect(ask.textContent!.trim()).to.equal('Ask for a server');
    expect(ask.getAttribute('href')).to.equal('/console/tools?dialog=ask');
    (window.fetch as sinon.SinonStub).callsFake(
      async () => new Response('', { status: 500 })
    );
    const failed = await fixture<MyServers>(html`<my-servers></my-servers>`);
    await waitUntil(() => text(failed).includes('Could not load your servers'));
  });

  it('keeps the counts short', () => {
    expect(callableSummary({ callable: 0, outcomes: { blocked: 2 } })).to.equal(
      'No tools you can call'
    );
    expect(
      callableSummary({ callable: 2, outcomes: { depends: 1, approval: 1 } })
    ).to.equal('2 tools you can call, 1 needs approval, 1 depends on the call');
  });
});
