import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../../api';
import { ConsoleReadCache } from '../../../console-read-cache';
import { setConsoleSession } from '../../../console-session';
import {
  resetKillSwitchStore,
  setKillSwitchStatus,
} from '../../../services/kill-switch-store';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../../utils/console-preferences';
import '../oauth-consent-view';
import './emergency-view';

function json(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function session(
  account = 'account',
  permissions: string[] | null = null
): void {
  setConsoleSession({
    enabled: true,
    permissions,
    cache: new ConsoleReadCache({
      account,
      person: 'member',
      effectivePerson: 'member',
      scope: account,
      accessRevision: 'one',
    }),
  });
}

const activated_at = '2026-01-02T03:04:05Z';
const stopped = {
  account_id: 'account',
  account_name: 'Example account',
  active: true,
  scopes: (['tools', 'gateway'] as const).map((scope) => ({
    scope,
    activated_at,
    operation_id: 'stop',
    activated_by_username: null,
    activated_by_user_id: null,
    reason: null,
  })),
};
function rows(label: string, custom = true): Response {
  return json({
    can_test_tools: custom,
    samples: [
      {
        label,
        reason: 'recent',
        before: 'blocked',
        preview: {
          outcome: 'indeterminate',
          scope: 'proposed',
          controlling: {
            key: 'credential',
            outcome: 'unknown',
            label: 'Provider',
            detail: 'Provider sign-in needed',
          },
          stages: [],
          credential: {},
          assignments: [],
          unknowns: [],
          signin: [],
          approval_route: null,
        },
      },
    ],
  });
}

describe('Reviewed request examples', () => {
  const original = location.href;
  let previews: RequestInit[];
  let respond: (init: RequestInit) => Response | Promise<Response>;
  let unexpected: string[];
  beforeEach(() => {
    invalidateApiCaches();
    resetKillSwitchStore();
    setNewConsoleForTest(true);
    localStorage.setItem('accessToken', 'synthetic');
    history.replaceState(
      {},
      '',
      '/console/authorize?client_id=sample&redirect_uri=https%3A%2F%2Fexample.com%2Freturn&scopes=mcp%3Aread'
    );
    session();
    previews = [];
    unexpected = [];
    respond = () => rows('Current example');
    sinon.stub(window, 'fetch').callsFake(async (input, init = {}) => {
      const path = String(input);
      if (path.endsWith('/auth/users/me'))
        return json({
          id: 'member',
          account_id: 'account',
          username: 'Member',
        });
      if (path.endsWith('/account/details'))
        return json({ id: 'account', organization_name: 'Example account' });
      if (path.endsWith('/oauth-consent/review'))
        return json({ client_name: 'Example app', handle: 'review' });
      if (path.endsWith('/kill-switch/status')) return json(stopped);
      if (
        path.endsWith('/oauth-consent/preview') ||
        path.endsWith('/kill-switch/preview')
      ) {
        previews.push(init);
        return respond(init);
      }
      if (path.endsWith('/choices?tools_only=true'))
        return json({
          subjects: [],
          tools: [
            { id: 'sample/get', name: 'get', kind: 'mcp', detail: 'Sample' },
          ],
        });
      if (path.includes('/effective-access/schema?'))
        return json({
          revision: 'revision',
          fields: [{ name: 'amount', types: ['integer'], required: true }],
          requires_secret: false,
          additional: false,
        });
      if (!path.startsWith('data:image/')) unexpected.push(path);
      return json({}, 400);
    });
  });
  afterEach(() => {
    sinon.restore();
    resetKillSwitchStore();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    history.replaceState({}, '', original);
    invalidateApiCaches();
    expect(unexpected.join(',')).to.equal('');
  });

  for (const [way, redirect] of [
    ['a local return', 'http://127.0.0.1:57666/callback'],
    ['a pasted code', 'urn:ietf:wg:oauth:2.0:oob'],
  ])
    it(`signs the CLI in with ${way} without tool examples`, async () => {
      history.replaceState(
        {},
        '',
        `/console/authorize?client_id=cli&redirect_uri=${encodeURIComponent(redirect)}`
      );
      const fallback = window.fetch;
      let allowed: RequestInit | undefined;
      sinon.restore();
      sinon.stub(window, 'fetch').callsFake(async (input, init = {}) => {
        const path = String(input);
        if (path.endsWith('/account/details'))
          return json({ id: 'account', organization_name: 'Example Inc.' });
        if (path.endsWith('.svg')) return new Response('<svg></svg>');
        if (path.endsWith('/oauth-consent/review'))
          return json({ client_name: 'Preloop CLI', handle: 'review' });
        if (path.endsWith('/oauth-consent/allow')) {
          allowed = init;
          return json({ action: 'manual', code: 'SYNTHETIC-CODE' });
        }
        return fallback(input, init);
      });
      const el = await fixture(html`<oauth-consent-view></oauth-consent-view>`);
      const root = el.shadowRoot!;
      await waitUntil(() => /will act\s+as/.test(root.textContent!));
      const text = root.textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain('Member in Example Inc., with the same access');
      expect(text).to.contain('just started this sign-in in your terminal');
      expect(text.includes('one-time code')).to.equal(
        redirect.startsWith('urn')
      );
      expect(text).not.to.match(/scope|callback|Test a call|tool set|\.\./i);
      const button = root.querySelector<HTMLElement & { disabled: boolean }>(
        'sl-button[variant="primary"]'
      )!;
      // The CLI prints this word, also in versions already installed.
      expect(button.textContent!.trim()).to.equal('Allow');
      await waitUntil(() => !button.disabled);
      expect(previews.length).to.equal(0);
      button.click();
      await waitUntil(() => !!allowed);
      expect(new Headers(allowed!.headers).get('X-Console-Review')).to.equal(
        'review'
      );
    });

  const allow = (root: ShadowRoot) =>
    root.querySelector<HTMLElement & { disabled: boolean }>(
      'sl-button[variant="primary"]'
    )!;

  it('says who an app acts as, where it returns and what it asks for', async () => {
    const el = await fixture(html`<oauth-consent-view></oauth-consent-view>`);
    const root = el.shadowRoot!;
    await waitUntil(() => /will act\s+as/.test(root.textContent!));
    const text = root.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Allow Example app to use your account?');
    expect(text).to.contain('Member in Example account');
    expect(text).to.contain('Returns to https://example.com');
    expect(text).to.contain('Asks for mcp:read');
    expect(text).to.contain('just started this in the app');
    expect(text).not.to.match(/What this allows|Test a call|Settings, under/);
    await waitUntil(() => !allow(root).disabled);
    expect(previews.length).to.equal(0);
  });

  it('leaves the access line out when an app asks for none', async () => {
    history.replaceState(
      {},
      '',
      '/console/authorize?client_id=sample&redirect_uri=com.example.app%3A%2Freturn&state=s'
    );
    const el = await fixture(html`<oauth-consent-view></oauth-consent-view>`);
    const root = el.shadowRoot!;
    await waitUntil(() => /will act\s+as/.test(root.textContent!));
    expect(root.textContent).to.contain('com.example.app:/return');
    expect(root.textContent).not.to.contain('Asks for');
  });

  it('cannot allow an app after the account changed', async () => {
    const el = await fixture(html`<oauth-consent-view></oauth-consent-view>`);
    const root = el.shadowRoot!;
    await waitUntil(() => /will act\s+as/.test(root.textContent!));
    session('other');
    await waitUntil(() => root.textContent!.includes('This sign-in changed'));
    expect(root.textContent).not.to.contain('Example account');
    expect(allow(root).disabled).to.equal(true);
  });

  async function mount(): Promise<ShadowRoot> {
    const el = await fixture(html`<emergency-view></emergency-view>`);
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    expect(previews.length).to.equal(0);
    root.querySelector('sl-checkbox')!.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => previews.length > 0);
    return root;
  }

  it('locks recovery examples and custom arguments to the reviewed scope', async () => {
    const root = await mount();
    await waitUntil(() => root.textContent?.includes('Current example'));
    expect(root.textContent).to.contain('Cannot tell yet');
    expect(root.textContent).to.contain('Last 30 days');
    const body = JSON.parse(String(previews[0].body));
    expect(previews[0].cache).to.equal('no-store');
    expect(body).to.eql({
      scopes: ['gateway'],
      expected_activation: { tools: activated_at, gateway: activated_at },
      expected_user_id: 'member',
      expected_account_id: 'account',
    });
    expect(root.textContent).to.contain('Now Refused');
    const editor = root.querySelector('effective-access-preview')!.shadowRoot!;
    editor.querySelector('sl-button')!.click();
    await waitUntil(() => !!editor.querySelector('select'));
    expect(editor.querySelector('[aria-label="Who"]')).to.equal(null);
    const pick = editor.querySelector('select')!;
    pick.value = 'sample/get';
    pick.dispatchEvent(new Event('change'));
    await waitUntil(() => !!editor.querySelector('input'));
    const input = editor.querySelector('input')!;
    input.value = '12';
    input.dispatchEvent(new Event('input'));
    editor.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!editor.querySelector('[data-outcome]'));
    expect(JSON.parse(String(previews[1].body))).to.eql({
      ...body,
      call: {
        tool_id: 'sample/get',
        schema_revision: 'revision',
        arguments: { amount: 12 },
      },
    });
    input.value = '13';
    input.dispatchEvent(new Event('input'));
    await waitUntil(() => !editor.querySelector('[data-outcome]'));
    respond = () => json({ detail: { code: 'schema_changed' } }, 409);
    editor.querySelector('form')!.requestSubmit();
    await waitUntil(() => editor.textContent?.includes('Tool inputs changed'));
    expect(root.textContent).to.contain('Current example');
    expect(editor.querySelector('[data-outcome]')).to.equal(null);
  });

  it('discards late recovery results across accounts', async () => {
    let finish!: (value: Response) => void;
    respond = () =>
      new Promise((resolve) => {
        finish = resolve;
      });
    const root = await mount();
    session('other');
    finish(rows('Previous account'));
    await waitUntil(() => !root.querySelector('.examples'));
    expect(root.textContent).not.to.contain('Previous account');
    expect(root.textContent).not.to.contain('Example account');
    expect(previews[0].signal?.aborted).to.equal(true);
  });

  it('retries a failed recovery read and withholds the tool editor without permission', async () => {
    respond = () => json({}, 503);
    const root = await mount();
    await waitUntil(() => !!root.querySelector('.examples [role=alert]'));
    expect(
      root.querySelector('sl-button[variant=primary]:not([disabled])')
    ).to.equal(null);
    respond = () => rows('Limited example', false);
    root.querySelector<HTMLElement>('.examples sl-button')!.click();
    await waitUntil(() => root.textContent?.includes('Limited example'));
    expect(root.querySelector('effective-access-preview')).to.equal(null);
  });

  it('drops an expired recovery review', async () => {
    respond = () => json({}, 409);
    const root = await mount();
    await waitUntil(() => !root.querySelector('.examples'));
    expect(
      root.querySelector('sl-button[variant=primary]:not([disabled])')
    ).to.equal(null);
    expect(root.textContent).to.contain('changed');
  });

  it('discards an older selection, then clears a replaced stop', async () => {
    let finish!: (value: Response) => void;
    respond = () =>
      new Promise((resolve) => {
        finish = resolve;
      });
    const el = await fixture(html`<emergency-view></emergency-view>`);
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    const controls = root.querySelectorAll('sl-checkbox');
    controls[0].dispatchEvent(new Event('sl-change'));
    await waitUntil(() => previews.length === 1);
    respond = () => rows('Two areas');
    controls[1].dispatchEvent(new Event('sl-change'));
    await waitUntil(() => root.textContent?.includes('Two areas'));
    finish(rows('One area'));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(root.textContent).not.to.contain('One area');
    expect(previews[0].signal?.aborted).to.equal(true);
    setKillSwitchStatus({
      ...stopped,
      scopes: stopped.scopes.map((row) => ({ ...row, operation_id: 'new' })),
    });
    await waitUntil(() => !root.querySelector('.examples'));
    expect(root.textContent).not.to.contain('Two areas');
  });

  it('keeps recovery unavailable for a stop without an account', async () => {
    setKillSwitchStatus({ ...stopped, account_id: undefined });
    const el = await fixture(html`<emergency-view></emergency-view>`);
    const root = el.shadowRoot!;
    await waitUntil(() => root.textContent?.includes('Status unknown'));
    expect(root.querySelector('sl-checkbox')).to.equal(null);
    expect(previews.length).to.equal(0);
    expect(root.textContent).to.contain('Stop everything');
  });
});
