import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import {
  mockApi,
  signInForTest,
  type MockApi,
} from '../../test-helpers/capability-api';
import './settings/compliance-device-view';
import type {
  ComplianceDeviceView,
  DeviceDetailDeps,
} from './settings/compliance-device-view';
import type { DevicePage } from './device-page';
import { receiptSourceLabel } from '../../components/device-evidence';
import { Router } from '../../router';

const FP = 'c'.repeat(64);
const summary = (extra: Record<string, unknown> = {}) => ({
  fingerprint: FP,
  expected: true,
  state: 'current',
  channel: 'organization',
  label: 'Build box',
  owners: 1,
  runners: 1,
  platform: 'darwin',
  reporter: 'organization',
  observed_at: '2026-12-16T23:50:00Z',
  received_at: '2026-12-16T23:50:00Z',
  completeness: 'complete',
  complete_at: '2026-12-16T23:50:00Z',
  first_report_at: '2026-12-16T08:00:00Z',
  first_reporter: 'organization',
  discovered: 0,
  governed: 1,
  settings: 'current',
  receipt_source: 'runner',
  extensions: { total: 3, needs_decision: 1, not_allowed: 0, changed: 0 },
  runtime: null,
  load_evidence: 'unavailable',
  next_action: null,
  window_start: '2026-12-10T00:00:00Z',
  window_end: '2026-12-17T00:00:00Z',
  policy_revision: 7,
  roster_unavailable: false,
  ...extra,
});
const evidence = (extra: Record<string, unknown> = {}) => ({
  fingerprint: FP,
  label: 'Build box',
  platform: 'darwin',
  revision: 7,
  status: 'unverified',
  receipt_source: 'manual',
  reported_at: '2026-12-16T23:00:00Z',
  expected: 'e'.repeat(64),
  received: 'e'.repeat(64),
  observed_at: '2026-12-16T23:50:00Z',
  received_at: '2026-12-16T23:50:00Z',
  completeness: 'complete',
  complete_at: '2026-12-16T23:50:00Z',
  gaps: [],
  assignments: [],
  recipients: [],
  mismatches: [],
  history: [
    {
      source: 'Administrator',
      platform: 'darwin',
      state: 'delivered',
      current_report: true,
      received_at: '2026-12-16T23:00:00Z',
      matches: true,
    },
    {
      source: 'Runner',
      platform: 'darwin',
      state: 'delivered',
      current_report: false,
      received_at: '2026-12-16T22:00:00Z',
      matches: false,
    },
  ],
  token: 'f'.repeat(64),
  runtime: null,
  ...extra,
});

const DEVICE = {
  fingerprint: FP,
  name: 'build-box',
  name_source: 'label',
  label: 'Build box',
  hostname: 'build-box',
  os: 'darwin',
  os_version: '15.1',
  os_user: null,
  hardware_model: null,
  serial_number: null,
  cli_version: '0.16.0',
  reported_at: '2026-12-16T23:50:00Z',
  people: [{ id: 'user-1', name: 'Jane Doe', email: null }],
  agents: [
    {
      agent_kind: 'claude_code',
      version: '2.1.3',
      onboarded: true,
      enrolled: [{ id: 'agent-1', name: 'Support agent', role: null }],
    },
    { agent_kind: 'codex', version: null, onboarded: false },
  ],
  extension_count: 3,
  first_seen_at: null,
  last_seen_at: null,
  runner_ids: [],
};

function deps(over: Partial<DeviceDetailDeps> = {}): DeviceDetailDeps {
  return {
    device: async () => DEVICE as never,
    extensions: async () =>
      ({ items: [], next_cursor: null, completeness: 'complete' }) as never,
    access: async () => ({ view: true, manage: true }),
    fleet: async () => ({ view: true }),
    deleteDevice: sinon.stub().resolves(),
    setLabel: sinon.stub().resolves({ ...DEVICE, label: 'Renamed' }),
    ...over,
  };
}

describe('Device page (new console)', () => {
  let session: ConsoleSession, api: MockApi | undefined, original: string;
  beforeEach(() => {
    signInForTest();
    original = location.href;
    history.replaceState(null, '', '/console/devices/' + FP);
    setNewConsoleForTest(true);
    session = {
      enabled: true,
      permissions: [
        'view_agents',
        'manage_agents',
        'view_users',
        'view_device_fleet',
      ],
      cache: new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
  });
  afterEach(() => {
    api?.restore();
    api = undefined;
    session.cache.dispose();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    history.replaceState(null, '', original);
    sinon.restore();
  });

  function serve(
    s: { status?: number; body?: unknown } = {},
    e: Record<string, unknown> = {}
  ): void {
    api = mockApi({
      routes: [
        {
          path: `/api/v1/agents/discovery-devices/${FP}/summary`,
          status: s.status,
          body: s.body ?? summary(),
        },
        {
          path: `/api/v1/agents/discovery-devices/${FP}/evidence`,
          body: evidence(e),
        },
      ],
    });
  }

  async function mount(
    search = '',
    d = deps()
  ): Promise<{ host: ComplianceDeviceView; page: () => ShadowRoot }> {
    const host = await fixture<ComplianceDeviceView>(
      html`<compliance-device-view
        .deps=${d}
        .location=${{ params: { fingerprint: FP }, search }}
      ></compliance-device-view>`
    );
    const page = () =>
      host.shadowRoot!.querySelector<DevicePage>('device-page')!.shadowRoot!;
    await waitUntil(() => host.shadowRoot?.querySelector('device-page'));
    await waitUntil(() => page().querySelector('h1'));
    return { host, page };
  }
  const text = (root: ShadowRoot): string =>
    (root.textContent ?? '').replace(/\s+/g, ' ');

  it('heads the page with linked facts, one primary and the tabs in order', async () => {
    serve();
    const { page } = await mount();
    await waitUntil(() => text(page()).includes('Jane Doe'));
    const root = page();
    expect(root.querySelector('h1')!.textContent).to.contain('Build box');
    const facts = text(root.querySelector('[data-testid=device-facts]')!);
    expect(facts).to.contain('Claude organization');
    expect(facts).to.contain('macOS');
    expect(facts).to.contain('1 agent');
    expect(facts).to.contain('3 extensions');
    expect(facts).to.contain('Discovery rule');
    expect(
      root.querySelectorAll('header sl-button[variant=primary]')
    ).to.have.length(1);
    expect(
      [...root.querySelectorAll('nav.page-tabs a')].map((a) =>
        a.textContent!.trim()
      )
    ).to.deep.equal(['Agents', 'Extensions', 'Evidence', 'Findings']);
    expect(text(root)).to.contain('Governed agents');
    expect(text(root)).to.contain('Open agent');
    expect(text(root)).to.contain('Discovered agents');
    expect(text(root)).to.contain('Review type');
    // The masked fingerprint never shows in full.
    expect(text(root)).not.to.contain(FP);
  });

  it('reads the tab from the router location in both directions on the same device', async () => {
    serve();
    const { host, page } = await mount('?tab=evidence');
    await waitUntil(() => page().querySelector('device-evidence'));
    // The window still shows the previous address when the router calls in.
    history.replaceState(null, '', '/console/devices/' + FP + '?tab=evidence');
    host.onBeforeEnter({ params: { fingerprint: FP }, search: '' });
    await waitUntil(() => !page().querySelector('device-evidence'));
    expect(
      page().querySelector('nav.page-tabs a[aria-current=page]')!.textContent
    ).to.contain('Agents');
    history.replaceState(null, '', '/console/devices/' + FP);
    host.onBeforeEnter({
      params: { fingerprint: FP },
      search: '?tab=evidence',
    });
    await waitUntil(() => page().querySelector('device-evidence'));
    expect(
      page().querySelector('nav.page-tabs a[aria-current=page]')!.textContent
    ).to.contain('Evidence');
  });

  it('separates manual and device receipts, the later result and unavailable load evidence', async () => {
    serve();
    const { page } = await mount('?tab=evidence');
    const ev = () => page().querySelector('device-evidence')!.shadowRoot!;
    await waitUntil(() => page().querySelector('device-evidence'));
    await waitUntil(() => ev().textContent?.includes('Managed settings'));
    const t = text(ev());
    expect(t).to.contain(
      'An administrator reported these settings. The device has not confirmed them.'
    );
    expect(t).to.contain(
      'Reported manually by an administrator, not device proof'
    );
    expect(t).to.contain('Reported by the device');
    expect(t).to.contain('Later runtime check');
    expect(t).to.contain('Cannot tell yet');
    expect(t).to.contain('Authenticated load evidence unavailable');
    // Embedded: the page keeps the only heading and the only primary.
    expect(ev().querySelector('h1')).to.equal(null);
    expect(receiptSourceLabel('runner')).to.equal('Reported by the device');
    expect(receiptSourceLabel(null)).to.equal('No settings receipt');
  });

  it('opens Evidence from Check evidence', async () => {
    serve();
    const go = sinon.stub(Router, 'go');
    const { page } = await mount();
    page()
      .querySelector<HTMLElement>('header sl-button[variant=primary]')!
      .click();
    expect(go.calledWith('/console/devices/' + FP + '?tab=evidence')).to.equal(
      true
    );
  });

  it('moves keyboard focus into Evidence and back to its trigger across history', async () => {
    serve();
    const { host, page } = await mount();
    // The router writes history, then hands the destination to the view.
    const visit = (search: string) =>
      host.onBeforeEnter({ params: { fingerprint: FP }, search });
    sinon.stub(Router, 'go').callsFake((url: string) => {
      history.pushState(null, '', url);
      visit(new URL(url, location.origin).search);
      return true;
    });
    const traverse = async (step: () => void) => {
      const moved = new Promise((r) =>
        window.addEventListener('popstate', r, { once: true })
      );
      step();
      await moved;
      visit(location.search);
    };
    const deep = (): Element | null => {
      let a = document.activeElement;
      while (a?.shadowRoot?.activeElement) a = a.shadowRoot.activeElement;
      return a;
    };
    const within = (el: Element) => {
      const a = deep();
      return !!a && (a === el || el.shadowRoot?.contains(a) === true);
    };
    const check = page().querySelector<HTMLElement>(
      'header sl-button[variant=primary]'
    )!;
    check.focus();
    check.click();
    await waitUntil(() => page().querySelector('device-evidence'));
    await waitUntil(() => deep() === page().querySelector('h1'), 'entry');
    await traverse(() => history.back());
    await waitUntil(() => !page().querySelector('device-evidence'));
    await waitUntil(() => within(check), 'Back restores Check evidence');
    await traverse(() => history.forward());
    await waitUntil(() => page().querySelector('device-evidence'));
    await waitUntil(() => deep() === page().querySelector('h1'), 'forward');
    const agents = page().querySelector<HTMLAnchorElement>(
      'nav.page-tabs a:not([aria-current=page])'
    )!;
    agents.focus();
    agents.click();
    await waitUntil(() => !page().querySelector('device-evidence'));
    await waitUntil(() => deep() === page().querySelector('h1'), 'Agents');
    await traverse(() => history.back());
    await waitUntil(() => page().querySelector('device-evidence'));
    await waitUntil(() => deep() === agents, 'Back restores the Agents tab');
  });

  it('tells the frame once that the device title exists, across a tab change', async () => {
    serve();
    let ready = 0;
    const count = (): void => {
      ready++;
    };
    document.addEventListener('console-view-heading-ready', count);
    try {
      const { host, page } = await mount();
      await waitUntil(() => text(page()).includes('Jane Doe'));
      expect(page().querySelector('h1')!.hasAttribute('data-device-heading')).to
        .be.true;
      expect(ready).to.equal(1);
      host.location = {
        params: { fingerprint: FP },
        search: '?tab=evidence',
      } as typeof host.location;
      await waitUntil(() => text(page()).includes('Evidence'));
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(ready).to.equal(1);
    } finally {
      document.removeEventListener('console-view-heading-ready', count);
    }
  });

  it('keeps focus a person moved outside the page during a tab change', async () => {
    serve();
    const { host, page } = await mount();
    const outside = document.createElement('button');
    document.body.appendChild(outside);
    outside.focus();
    host.onBeforeEnter({
      params: { fingerprint: FP },
      search: '?tab=evidence',
    });
    await waitUntil(() => page().querySelector('device-evidence'));
    await host.updateComplete;
    expect(document.activeElement).to.equal(outside);
    outside.remove();
  });

  it('renames at once and rolls back with a reason on failure', async () => {
    serve();
    const setLabel = sinon.stub().rejects(new Error('nope'));
    const { page } = await mount('', deps({ setLabel }));
    await waitUntil(() => text(page()).includes('Jane Doe'));
    const more = page().querySelector<HTMLButtonElement>(
      'details.more .menu button'
    )!;
    expect(more.textContent).to.contain('Rename device');
    more.click();
    await waitUntil(() => page().querySelector('form input'));
    const input = page().querySelector<HTMLInputElement>('form input')!;
    input.value = 'bad/name';
    input.dispatchEvent(new Event('input'));
    page().querySelector('form')!.dispatchEvent(new Event('submit'));
    await waitUntil(() => text(page()).includes('without slashes'));
    expect(setLabel.called).to.equal(false);
    input.value = 'Renamed';
    input.dispatchEvent(new Event('input'));
    page().querySelector('form')!.dispatchEvent(new Event('submit'));
    await waitUntil(() => setLabel.called);
    await waitUntil(() => !text(page()).includes('Saving'));
    expect(page().querySelector('h1')!.textContent).to.contain('Build box');
  });

  it('keeps destructive report removal last and separately confirmed', async () => {
    serve();
    const { page } = await mount();
    await waitUntil(() => page().querySelector('details.more .destructive'));
    const items = [...page().querySelectorAll('details.more .menu > *')];
    expect(items.at(-1)!.textContent).to.contain('Delete reports');
  });

  it('shows the partial scan beside the last complete report', async () => {
    serve({
      body: summary({ state: 'partial', completeness: 'partial' }),
    });
    const { page } = await mount();
    await waitUntil(() => text(page()).includes('partial'));
    expect(text(page())).to.contain('cannot prove removal');
  });

  it('refuses a denied reader and says who can help', async () => {
    serve({ status: 403, body: { detail: 'no' } });
    const { page } = await mount();
    await waitUntil(() => text(page()).includes('cannot check evidence'));
    expect(text(page())).to.contain('An account admin can review your access');
  });

  it('keeps the classic page with the switch off', async () => {
    resetConsolePreferencesForTest();
    setNewConsoleForTest(false);
    serve();
    const host = await fixture<ComplianceDeviceView>(
      html`<compliance-device-view
        .deps=${deps()}
        .location=${{ params: { fingerprint: FP }, search: '' }}
      ></compliance-device-view>`
    );
    await waitUntil(() =>
      host.shadowRoot?.querySelector('[data-testid="device-facts"]')
    );
    expect(host.shadowRoot!.querySelector('device-page')).to.equal(null);
  });

  const finding = (
    id: string,
    state: string,
    opened: string,
    extra: Record<string, unknown> = {}
  ) => ({
    id,
    rule: 'agent_quiet',
    device_key: 'fp:' + FP,
    user_id: null,
    state,
    opened_at: opened,
    last_evaluated_at: '2026-12-16T23:00:00Z',
    evidence: {},
    limitation: 'Based on synthetic reports.',
    title: 'Agent quiet ' + id,
    detail: '',
    href: '',
    ...extra,
  });

  it("shows this machine's findings in a Findings tab, open first, without the classic list", async () => {
    serve({ body: summary({ open_findings: 1 }) });
    const findings = sinon
      .stub()
      .resolves([
        finding('f-1', 'resolved', '2026-12-15T00:00:00Z'),
        finding('f-2', 'open', '2026-12-14T00:00:00Z'),
      ]);
    const { page } = await mount('?tab=findings', deps({ findings }));
    await waitUntil(() => page().querySelector('[data-finding]'));
    const root = page();
    expect(findings.firstCall.args[0]).to.equal(FP);
    const tab = [...root.querySelectorAll('nav.page-tabs a')].find(
      (a) => a.getAttribute('aria-current') === 'page'
    )!;
    expect(tab.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'Findings · 1'
    );
    expect(
      [...root.querySelectorAll('[data-finding]')].map((el) =>
        el.getAttribute('data-finding')
      )
    ).to.deep.equal(['f-2', 'f-1']);
    const panel = text(root.querySelector('[data-testid=device-findings]')!);
    expect(panel).to.contain('Findings · 1 open');
    expect(panel).to.contain('Open for');
    expect(panel).to.contain('Resolved');
    expect(
      api!.calls.some((c) => c.path.includes('/fleet/device-fleet'))
    ).to.equal(false);
  });

  it('selects a linked finding and links it to its extension, rule and alerts', async () => {
    serve({ body: summary({ open_findings: 2 }) });
    const findings = sinon.stub().resolves([
      finding('f-1', 'open', '2026-12-15T00:00:00Z'),
      finding('f-2', 'open', '2026-12-14T00:00:00Z', {
        rule: 'unapproved_extension',
        evidence: {
          extension_id: 'tools/review helper',
          kind: 'skill',
          agent_kind: 'claude_code',
        },
      }),
    ]);
    const { page } = await mount(
      '?tab=findings&finding=f-2',
      deps({ findings, fleet: async () => ({ view: true, manage: true }) })
    );
    await waitUntil(() => page().querySelector('[data-finding="f-2"]'));
    const root = page();
    const row = root.querySelector<HTMLElement>('[data-finding="f-2"]')!;
    await waitUntil(() => root.activeElement === row);
    expect(row.getAttribute('aria-current')).to.equal('true');
    expect(
      root.querySelector('[data-finding="f-1"]')!.hasAttribute('aria-current')
    ).to.equal(false);
    const links = Object.fromEntries(
      [...row.querySelectorAll<HTMLAnchorElement>('.finding-links a')].map(
        (a) => [a.textContent!.trim(), a.getAttribute('href')]
      )
    );
    expect(links['Review extension']).to.equal(
      '/console/agents/extensions/claude_code/skill/tools%2Freview%20helper?fingerprint=' +
        FP
    );
    expect(links['Rule settings']).to.equal(
      '/console/devices?tab=settings#rule-unapproved_extension'
    );
    expect(links['Alert channels']).to.equal(
      '/console/devices?tab=settings#rule-unapproved_extension-channels'
    );
    // The classic per-finding evidence stays reachable, collapsed.
    expect(
      row.querySelector('details.finding-evidence pre')!.textContent
    ).to.contain('tools/review helper');
    // No classic detour.
    for (const href of Object.values(links))
      expect(href).not.to.contain('classic=1');
  });

  it('hides rule and alert links without fleet management and names a gone finding', async () => {
    serve({ body: summary({ open_findings: 1 }) });
    const findings = sinon.stub().resolves([
      finding('f-1', 'open', '2026-12-15T00:00:00Z', {
        rule: 'unapproved_extension',
        evidence: {
          extension_id: 'helper',
          kind: 'skill',
          agent_kind: 'claude_code',
        },
      }),
    ]);
    const { page } = await mount(
      '?tab=findings&finding=f-9',
      deps({ findings })
    );
    await waitUntil(() => page().querySelector('[data-finding="f-1"]'));
    const root = page();
    const labels = [...root.querySelectorAll('.finding-links a')].map((a) =>
      a.textContent!.trim()
    );
    expect(labels).to.deep.equal(['Review extension']);
    expect(text(root.querySelector('[data-testid=finding-gone]')!)).to.contain(
      'no longer recorded'
    );
  });

  it('keeps a refused findings read inside the tab and the page scope alive', async () => {
    serve();
    const { DirectoryError } = await import('../../components/tool-directory');
    const findings = sinon.stub().rejects(new DirectoryError('No.', 403));
    const { page } = await mount('?tab=findings', deps({ findings }));
    await waitUntil(() =>
      text(page()).includes('You cannot see fleet findings here.')
    );
    expect(session.cache.disposed).to.equal(false);
  });

  it('drops warm findings after a refusal and does not show them on the next visit', async () => {
    serve();
    const { DirectoryError } = await import('../../components/tool-directory');
    const findings = sinon.stub();
    findings
      .onFirstCall()
      .resolves([finding('warm', 'open', '2026-12-14T00:00:00Z')]);
    findings.rejects(new DirectoryError('No.', 403));
    const first = await mount('?tab=findings', deps({ findings }));
    await waitUntil(() => first.page().querySelector('[data-finding]'));
    // The refresh on the next visit is refused: the warm row goes away.
    const second = await mount('?tab=findings', deps({ findings }));
    await waitUntil(() =>
      text(second.page()).includes('You cannot see fleet findings here.')
    );
    expect(second.page().querySelector('[data-finding]')).to.equal(null);
    expect(text(second.page())).not.to.contain('Agent quiet warm');
    // A third visit starts cold: nothing cached is shown before the reply.
    let release!: () => void;
    findings.callsFake(
      () =>
        new Promise((_, reject) => {
          release = () => reject(new DirectoryError('No.', 403));
        })
    );
    const third = await mount('?tab=findings', deps({ findings }));
    await waitUntil(() => findings.callCount === 3);
    expect(third.page().querySelector('[data-finding]')).to.equal(null);
    expect(text(third.page())).not.to.contain('Agent quiet warm');
    release();
    await waitUntil(() =>
      text(third.page()).includes('You cannot see fleet findings here.')
    );
    expect(session.cache.disposed).to.equal(false);
  });

  it('says when findings are unavailable and when the read fails, with Retry', async () => {
    serve();
    const { DirectoryError } = await import('../../components/tool-directory');
    const findings = sinon.stub();
    findings.onFirstCall().rejects(new DirectoryError('Missing', 404));
    const first = await mount('?tab=findings', deps({ findings }));
    await waitUntil(() =>
      text(first.page()).includes('Fleet findings are not available')
    );
    session.cache.invalidate('device.findings');
    findings.reset();
    findings.rejects(new DirectoryError('Down', 500));
    const second = await mount('?tab=findings', deps({ findings }));
    await waitUntil(() =>
      text(second.page()).includes('Could not load findings.')
    );
    findings.resolves([]);
    second
      .page()
      .querySelector<HTMLElement>('[data-testid=device-findings] sl-button')!
      .click();
    await waitUntil(() =>
      text(second.page()).includes('No findings for this machine.')
    );
  });

  it('refuses findings without view_device_fleet and sends no read', async () => {
    session.permissions = ['view_agents'];
    serve();
    const findings = sinon.stub().resolves([]);
    const { page } = await mount(
      '?tab=findings',
      deps({ findings, fleet: async () => ({ view: false }) })
    );
    await waitUntil(() =>
      text(page()).includes('You cannot see fleet findings here.')
    );
    expect(findings.called).to.equal(false);
  });

  it('drops a late findings reply from an earlier machine', async () => {
    serve();
    let release!: (rows: unknown[]) => void;
    const findings = sinon.stub();
    findings
      .onFirstCall()
      .returns(new Promise((resolve) => (release = resolve as never)));
    findings
      .onSecondCall()
      .resolves([finding('new', 'open', '2026-12-16T00:00:00Z')]);
    const { host, page } = await mount('?tab=findings', deps({ findings }));
    await waitUntil(() => findings.calledOnce);
    const devicePage =
      host.shadowRoot!.querySelector<DevicePage>('device-page')!;
    (devicePage as unknown as { findingsState: string }).findingsState = 'idle';
    session.cache.invalidate('device.findings');
    await devicePage.loadFindings();
    release([finding('old', 'open', '2026-12-01T00:00:00Z')]);
    await new Promise((r) => setTimeout(r, 20));
    expect(
      [...page().querySelectorAll('[data-finding]')].map((el) =>
        el.getAttribute('data-finding')
      )
    ).to.deep.equal(['new']);
  });
});
