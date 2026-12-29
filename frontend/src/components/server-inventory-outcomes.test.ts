import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateUserProfileCache } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import '../views/authed/tools-view';
import { callOutcome } from './server-inventory';
import type { EffectiveAccessPreview } from './effective-access-preview';

const original = location.href;
const server = {
  id: 'shop',
  name: 'Shop',
  shared: false,
  status: 'active',
  auth_type: 'none',
  connection_mode: 'shared',
  tools: 2,
  no_rule: 1,
  last_scan_at: '2026-01-01T00:00:00Z',
};
const tool = {
  id: 't1',
  name: 'shop_find_order',
  upstream_name: 'find_order',
  description: 'Find an order.',
  source_id: 'shop',
  source_name: 'Shop',
  shared: false,
  shadowed: false,
  is_enabled: true,
  status: 'active',
  kind: 'read',
  outcome: 'allowed',
  outcome_reason: 'No rule stops it.',
  control: 'choose',
  rule_id: null,
};
const refund = {
  ...tool,
  id: 't2',
  name: 'shop_refund',
  upstream_name: 'refund',
  description: 'Refund an order.',
  kind: 'change',
  outcome: 'depends',
  outcome_reason: 'Needs approval when amount > 100. Otherwise allowed.',
  control: 'rule',
  rule_id: 'r1',
};

describe('Tool outcomes on a server page', () => {
  let view: HTMLElement;
  let reads: URLSearchParams[];
  let access: string | null;
  let manage: boolean;
  let empty: boolean;
  let away: boolean;
  let scans: number;
  const host = (): ShadowRoot =>
    view.shadowRoot!.querySelector('server-inventory')!.shadowRoot!;
  /** Text of an element with every shadow root inside it. */
  const deep = (node: Node): string =>
    node instanceof Text
      ? node.data
      : [
          ...((node as Element).shadowRoot?.childNodes ?? []),
          ...node.childNodes,
        ]
          .filter((child) => child.nodeName !== 'STYLE')
          .map(deep)
          .join(' ')
          .replace(/\s+/g, ' ');
  const find = (selector: string, root: ParentNode = host()): HTMLElement[] => [
    ...root.querySelectorAll<HTMLElement>(selector),
    ...[...root.querySelectorAll('*')].flatMap((e) =>
      e.shadowRoot ? find(selector, e.shadowRoot) : []
    ),
  ];
  const open = async (path: string): Promise<void> => {
    history.replaceState(null, '', path);
    view = await fixture(html`<tools-view></tools-view>`);
    await waitUntil(() => deep(host()).includes('shop_refund'));
  };

  for (const [name, permissions, primary, buttons] of [
    [
      'offers to connect a server or try the sample one',
      ['view_tools', 'view_mcp_servers', 'create_mcp_servers'],
      'Connect a server',
      ['Try the sample server'],
    ],
    [
      'offers to ask when connecting is not allowed',
      ['view_tools', 'view_mcp_servers'],
      'Ask for a server',
      [],
    ],
  ] as const)
    it(`${name} where there is no server yet`, async () => {
      empty = true;
      setConsoleSession({
        enabled: true,
        permissions: [...permissions],
        cache: new ConsoleReadCache({
          person: 'p',
          effectivePerson: 'p',
          account: 'a',
          scope: 'account',
          accessRevision: '1',
        }),
      });
      history.replaceState(null, '', '/console/tools');
      view = await fixture(html`<tools-view></tools-view>`);
      await waitUntil(() => find('.empty p').length);
      const found = find('.empty sl-button');
      expect(found.map((b) => b.textContent!.trim())).to.deep.equal(buttons);
      // The header keeps the page's one button for it.
      const same = find('sl-button').filter(
        (b) => b.textContent!.trim() === primary
      );
      expect(same).to.have.length(1);
      (found[0] ?? same[0]).click();
      await waitUntil(
        () => find('connect-server').length || find('ask-for-server').length
      );
      const connect = find('connect-server')[0] as
        (HTMLElement & { sample: boolean }) | undefined;
      expect(connect?.sample).to.equal(buttons.length ? true : undefined);
    });

  beforeEach(() => {
    access = 'write';
    manage = true;
    empty = false;
    away = false;
    scans = 0;
    reads = [];
    setConsoleSession({
      enabled: true,
      permissions: ['view_tools', 'view_mcp_servers', 'view_policies'],
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        scope: 'account',
        accessRevision: '1',
      }),
    });
    setNewConsoleForTest(true);
    localStorage.setItem('accessToken', 'test');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      const path = url.pathname.replace(/^\/api\/v1/, '');
      const p = url.searchParams;
      if (path === '/mcp-servers/inventory') {
        if (p.has('tools')) reads.push(p);
        const items = empty
          ? []
          : p.has('tools')
            ? [tool, refund]
            : [
                {
                  ...server,
                  unreachable: away,
                  unreachable_since: away ? '2026-01-02T00:00:00Z' : null,
                },
              ];
        return Response.json(
          p.has('count')
            ? {
                matched: items.length,
                total: items.length,
                can_manage: manage,
                rules_available: true,
                rule_access: access,
                groups: { read: { allowed: 1 }, change: { depends: 1 } },
              }
            : { items, nextCursor: null }
        );
      }
      if (path === '/mcp-servers/shop/scan') {
        scans++;
        if (scans === 1)
          return Response.json({ detail: 'Scan failed.' }, { status: 502 });
        away = false;
        return Response.json({
          server_id: 'shop',
          tool_count: '2',
          scanned_at: '2026-01-03T00:00:00Z',
        });
      }
      if (path === '/effective-access/choices')
        return Response.json({
          subjects: [{ kind: 'member', id: 'u', name: 'Mia', detail: '' }],
          tools: [
            { kind: 'mcp', id: 'shop/refund', name: 'refund', detail: 'Shop' },
          ],
        });
      return Response.json([]);
    });
  });
  afterEach(() => {
    sinon.restore();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    invalidateUserProfileCache();
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', original);
  });

  it('accepts a search while the first inventory page is still pending', async () => {
    sinon.restore();
    const calls: string[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      calls.push(input.toString());
      return new Promise<Response>(() => {});
    });
    history.replaceState(null, '', '/console/tools');
    view = await fixture(html`<tools-view></tools-view>`);
    await waitUntil(() => !!view.shadowRoot!.querySelector('server-inventory'));
    const search = host().querySelector<HTMLInputElement>(
      '[aria-label="Search tools"]'
    )!;
    search.value = 'shop';
    search.dispatchEvent(new CustomEvent('sl-input'));
    await waitUntil(() => calls.some((c) => c.includes('shop')));
  });
  it('links a caller rule even when the account outcome is identical', async () => {
    const scoped = {
      id: 'mine',
      caller: { kind: 'member', label: 'Me' },
      action: 'allow',
      is_enabled: true,
    };
    Object.assign(tool, { caller_rules: [scoped] });
    try {
      await open('/console/tools?server=shop&section=rules');
      expect(deep(host())).to.include('Only Me');
      expect(find('a[href*="rule=mine"]')).to.have.length(1);
    } finally {
      Reflect.deleteProperty(tool, 'caller_rules');
    }
  });
  it('says what a call does, by group, and opens a conditional rule', async () => {
    await open('/console/tools?server=shop');
    await waitUntil(() => find('.group[data-kind]').length);
    const page = deep(host());
    expect(page).to.include('Read · Find an order.');
    expect(page).to.include('No rule stops it.');
    expect(page).to.include('Needs approval when amount > 100.');
    expect(find('.group[data-kind=read]')[0].textContent).to.match(
      /Reads\s*1\s+1 allowed/
    );
    const link = find('a').find((a) => a.textContent!.trim() === 'Open rule')!;
    expect(link.getAttribute('href')).to.equal('/console/rules?rule=r1');
    // The conditional tool has no control that could replace its rule.
    expect(find('input[name="outcome-t1"]')).to.have.length(3);
    expect(find('input[name="outcome-t2"]')).to.have.length(0);
    expect(reads.some((p) => p.get('mcp_sort') === 'coverage')).to.equal(false);
  });

  it('offers editing for manual REST operations instead of a scan', async () => {
    Object.assign(server, { rest_source: 'manual' });
    setConsoleSession({
      enabled: true,
      permissions: [
        'view_tools',
        'view_mcp_servers',
        'manage_mcp_servers',
        'edit_mcp_servers',
      ],
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        scope: 'account',
        accessRevision: '2',
      }),
    });
    try {
      await open('/console/tools?server=shop');
      expect(deep(host())).to.include('Edit operations');
      expect(deep(host())).not.to.include('Scan tools');
    } finally {
      Reflect.deleteProperty(server, 'rest_source');
    }
  });
  it('says since when a server is unreachable, what callers get, and checks again', async () => {
    away = true;
    setConsoleSession({
      enabled: true,
      permissions: [
        'view_tools',
        'view_mcp_servers',
        'view_policies',
        'manage_mcp_servers',
      ],
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        scope: 'account',
        accessRevision: '2',
      }),
    });
    await open('/console/tools?server=shop');
    await waitUntil(() => find('[data-unreachable] sl-button').length);
    const page = deep(host());
    expect(page).to.include('Unreachable since');
    expect(page).to.include(
      "The 'Shop' MCP server is temporarily unavailable, so the tool could not run."
    );
    expect(page).not.to.include('Connected ·');
    find('[data-unreachable] sl-button')[0].click();
    await waitUntil(() => deep(host()).includes('still cannot be reached'));
    expect(find('[data-unreachable]')).to.have.length(1);
    await waitUntil(
      () => !find('[data-unreachable] sl-button')[0].hasAttribute('disabled')
    );
    find('[data-unreachable] sl-button')[0].click();
    await waitUntil(() => deep(host()).includes('answers again · 2 tools'));
    await waitUntil(() => !find('[data-unreachable]').length);
  });

  it('gives a reader the reason without a button', async () => {
    away = true;
    manage = false;
    await open('/console/tools?server=shop');
    await waitUntil(() => find('[data-unreachable]').length);
    expect(find('[data-unreachable] sl-button')).to.be.empty;
  });

  it('filters by the outcome in the address', async () => {
    await open('/console/tools?server=shop&mcp_outcome=depends');
    expect(reads.some((p) => p.get('outcome') === 'depends')).to.equal(true);
    await waitUntil(() => deep(host()).includes('Clear the filters'));
    expect(find('input[name="group-read"], input[name="group-change"]')).to.be
      .empty;
  });

  it('shows no control and no test to a reader', async () => {
    access = null;
    manage = false;
    await open('/console/tools?server=shop');
    await waitUntil(() => find('.group[data-kind]').length);
    expect(find('input[type=radio]')).to.be.empty;
    expect(deep(host())).not.to.include('Test a call');
  });

  it('tests a call with the tool filled in', async () => {
    await open('/console/tools?server=shop');
    await waitUntil(() => find('button[aria-label^="Test a call"]').length);
    find(
      'button[aria-label="Test a call to shop_refund. Nothing runs"]'
    )[0].click();
    await waitUntil(
      () => find('sl-dialog[label="Test a call · shop_refund"]').length
    );
    const preview = (): EffectiveAccessPreview =>
      find('effective-access-preview')[0] as EffectiveAccessPreview;
    await waitUntil(() =>
      [...(preview()?.shadowRoot?.querySelectorAll('select') ?? [])].some(
        (s) => s.value === 'shop/refund'
      )
    );
    expect(deep(host())).to.include('Nothing runs.');
  });
});

describe('recorded call outcomes', () => {
  it('names what happened to each call', () => {
    const outcome = (status: string, action = 'tool_call') =>
      callOutcome({ action, status });
    expect(outcome('success')).to.equal('Allowed');
    expect(outcome('pending_approval')).to.equal('Held');
    expect(outcome('success', 'policy_require_approval')).to.equal('Held');
    expect(outcome('declined')).to.equal('Refused');
    expect(outcome('success', 'policy_deny')).to.equal('Refused');
    expect(outcome('expired')).to.equal('Expired');
    expect(outcome('error')).to.equal('Failed');
  });
});
