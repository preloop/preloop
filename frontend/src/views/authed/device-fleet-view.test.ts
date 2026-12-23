// Capture the runner session before route tests replace the page URL.
import { setViewport } from '@web/test-runner-commands';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { mockApi, type MockApi } from '../../test-helpers/capability-api';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { invalidateApiCaches } from '../../api';
import { capabilityRoutesFor } from '../../lazy-routes';
import { hasFleetPermission, type FleetFinding } from '../../device-fleet-api';
import { fleetExtensionFindings } from '../../test-helpers/fleet-extension-findings';
import { sampleFleetMap } from '../../test-helpers/fleet-map-graph';
import { matchesExtensionFilter } from './device-fleet-view';
import { devicesSection } from './device-routes';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';

const device = {
  device_key: 'fp:' + 'a'.repeat(64),
  hostname: 'example-workstation',
  os: 'linux',
  runner_state: 'online',
  collection_state: 'none',
  inventory_state: 'fresh',
  roster_state: 'not_on_roster',
  verification: 'unverified',
  last_seen_at: '2026-10-16T12:00:00Z',
  agents_onboarded: 1,
  agents_not_onboarded: 1,
  users: [
    { id: 'user-1', label: 'Jane Doe', source: 'runner_registrant' },
    { id: 'user-1', label: 'Jane Doe', source: 'agent_owner' },
    { id: null, label: 'roster-person@example.com', source: 'roster' },
  ],
  runners: [{ id: 'runner-1', name: 'Example runner', state: 'online' }],
  agents: [
    {
      id: 'candidate-1',
      kind: 'codex',
      name: null,
      status: 'new',
      managed_agent_id: null,
      first_seen_at: '2026-10-15T12:00:00Z',
      last_seen_at: '2026-10-16T12:00:00Z',
      source: 'candidate',
    },
    {
      id: 'inventory-1',
      kind: 'claude-code',
      name: 'Example agent',
      status: 'onboarded',
      managed_agent_id: 'agent-1',
      first_seen_at: '2026-10-15T12:00:00Z',
      last_seen_at: '2026-10-16T12:00:00Z',
      source: 'inventory',
    },
    {
      id: 'managed-1',
      kind: 'claude-code',
      name: 'Example agent',
      status: 'onboarded',
      managed_agent_id: 'agent-1',
      first_seen_at: '2026-10-15T12:00:00Z',
      last_seen_at: '2026-10-16T12:00:00Z',
      source: 'managed_agent',
    },
  ],
  possible_same_machine_as: [],
  findings: [
    {
      id: 'finding-1',
      rule: 'discovered_not_onboarded',
      device_key: 'fp:' + 'a'.repeat(64),
      user_id: null,
      state: 'open',
      opened_at: '2026-10-16T12:00:00Z',
      last_evaluated_at: '2026-10-16T12:00:00Z',
      evidence: {},
      limitation: 'Self-reported.',
      title: 'Discovered agent not onboarded',
      detail: 'codex has not been onboarded.',
      href: '/console/settings/device-fleet',
    },
  ],
};
const settings = {
  schema_version: 1,
  rules: Object.fromEntries(
    ['traffic_without_runner', 'discovered_not_onboarded'].map((rule) => [
      rule,
      {
        enabled: false,
        channels: {
          attention: true,
          email: false,
          push: false,
          webhook: false,
        },
        window_minutes: 60,
        grace_minutes: 30,
        not_onboarded_days: 3,
      },
    ])
  ),
};

describe('Device fleet', () => {
  let api: MockApi;
  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-token');
  });
  afterEach(() => {
    api?.restore();
    invalidateApiCaches();
    localStorage.removeItem('accessToken');
    history.replaceState({}, '', '/');
  });
  function setup(
    enabled = true,
    permissions: string[] = ['view_device_fleet', 'manage_device_fleet'],
    findings: FleetFinding[] = device.findings,
    extraRoutes: Parameters<typeof mockApi>[0]['routes'] = []
  ) {
    api = mockApi({
      capabilities: enabled ? ['fleet_coverage'] : [],
      profile: { permissions },
      routes: [
        ...(extraRoutes ?? []),
        {
          path: '/api/v1/fleet/device-fleet',
          body: {
            schema_version: 1,
            items: [{ ...device, findings }],
            total: 1,
            truncated: false,
            summary: {
              devices: 1,
              with_runner_online: 1,
              with_ungoverned_agents: 1,
              expected_missing: 0,
              has_roster: false,
            },
            unassigned_agents: [],
          },
        },
        {
          path: '/api/v1/fleet/device-fleet/detail',
          body: {
            schema_version: 1,
            device: { ...device, findings },
            observations: [],
          },
        },
        { path: '/api/v1/fleet/settings', body: settings },
        {
          path: '/api/v1/fleet/roster',
          body: { schema_version: 1, total: 2, items: [] },
        },
        {
          path: '/api/v1/fleet/roster/csv',
          method: 'PUT',
          body: { schema_version: 1, total: 1, items: [] },
        },
        {
          path: '/api/v1/fleet/settings',
          method: 'PUT',
          body: (call) => call.body,
        },
      ],
    });
  }
  async function mount() {
    const view = await fixture<any>(
      html`<device-fleet-view></device-fleet-view>`
    );
    await waitUntil(() => !view.loading);
    await view.updateComplete;
    return view;
  }
  it('never broadens a restored inventory filter without access to the counts', async () => {
    setNewConsoleForTest(true);
    try {
      history.replaceState(
        {},
        '',
        '/console/devices?view=list&inventory=needs_decision'
      );
      setup();
      const view = await mount();
      await waitUntil(() => !view.loadingCounts);
      await view.updateComplete;
      expect(view.shadowRoot.textContent).to.contain(
        'Extension counts are unavailable'
      );
      expect(view.shadowRoot.querySelector('table')).not.to.exist;
    } finally {
      resetConsolePreferencesForTest();
    }
  });
  it('says in New that agents are counted per device, with the Agents words', async () => {
    setNewConsoleForTest(true);
    try {
      setup();
      const view = await mount();
      const text = view.shadowRoot.textContent.replace(/\s+/g, ' ');
      expect(text).to.contain('Managed agents on devices');
      expect(text).to.contain('Discovered agents on devices');
      expect(text).to.contain('counted once per reporting device');
      expect(
        view.shadowRoot
          .querySelector('[data-counts-note] a')
          .getAttribute('href')
      ).to.equal('/console/agents');
    } finally {
      resetConsolePreferencesForTest();
    }
  });
  it('opens summary counts as table filters and preserves the list on device links', async () => {
    // protects=filter navigation; fails_when=mixed runners are lost; no_claim=server paging.
    history.replaceState(
      { fleetList: { search: 'example' } },
      '',
      '/console/settings/device-fleet?view=list&attention=offline&runner=online&sort=last_seen&desc=1'
    );
    setup();
    const view = await mount();
    const root = view.shadowRoot;
    expect(root.querySelector('#attention-filter').value).to.equal('offline');
    expect(root.querySelector('.filters select:not([id])').value).to.equal(
      'online'
    );
    expect(root.querySelector('a.primary-link')).not.to.exist;
    const mixed = {
      ...device,
      runners: [...device.runners, { id: 'second', state: 'offline' }],
    };
    view.page = { ...view.page, items: [mixed] };
    await view.updateComplete;
    const link = new URL(root.querySelector('a.primary-link').href);
    for (const [key, value] of new URLSearchParams(location.search))
      expect(link.searchParams.get(key)).to.equal(value);
    expect(root.querySelector('[data-testid="stat-findings"]').search).to.equal(
      '?view=list&attention=open'
    );
    expect(
      root.querySelector('[data-testid="stat-ungoverned"]').search
    ).to.equal('?view=list&agents=ungoverned');
    const search = root.querySelector('input[type="search"]');
    expect(search.value).to.equal('example');
    expect(link.searchParams.has('q')).to.equal(false);
    search.value = '';
    search.dispatchEvent(new Event('input'));
    await view.updateComplete;
    expect(history.state.fleetList.search).to.equal('');
  });

  it('renders extension findings from the fleet API producer contract', async () => {
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    setup(true, ['view_device_fleet'], fleetExtensionFindings);
    const view = await mount();
    expect(api.callsTo('/api/v1/fleet/device-fleet/detail')).to.have.length(1);
    const titles = Array.from(
      view.shadowRoot.querySelectorAll(
        '[data-testid="device-findings"] .row-main > span:first-child'
      )
    ).map((row) => (row as HTMLElement).textContent!.trim());
    expect(titles).to.deep.equal([
      'review-helper (skill): Unapproved',
      'release-check (hook): Content changed',
      'build-tools (plugin): Version outside constraint',
    ]);
  });
  it('shows how fresh and how complete discovery is for the device', async () => {
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    const now = Date.now();
    const iso = (minutes: number) =>
      new Date(now + minutes * 60000).toISOString();
    setup(true, ['view_device_fleet'], device.findings, [
      {
        path: '/api/v1/agents/discovery-extensions',
        body: {
          items: [],
          next_cursor: null,
          completeness: 'partial',
          coverage: [
            {
              fingerprint: 'a'.repeat(64),
              collector_version: '1.1.0',
              completeness: 'partial',
              reasons: ['extension_symlink'],
              partial_kinds: ['skill'],
              reported_at: iso(-3),
            },
          ],
        },
      },
      {
        path: '/api/v1/runners',
        body: [
          { id: 'runner-elsewhere', name: 'Other', capabilities: null },
          {
            id: 'runner-1',
            name: 'Example runner',
            capabilities: {
              discovery_status: {
                result: 'reported',
                last_success: iso(-3),
                next_attempt: iso(23 * 60 + 30),
                trigger: 'change',
                coverage: {
                  profiles: 'current',
                  project_roots: 1,
                  partial_kinds: ['skill'],
                },
              },
            },
          },
        ],
      },
    ]);
    const view = await mount();
    await waitUntil(() =>
      view.shadowRoot.querySelector('[data-testid="device-report-coverage"]')
    );
    const text = (id: string) =>
      (
        view.shadowRoot.querySelector(`[data-testid="${id}"]`) as HTMLElement
      ).textContent!.replace(/\s+/g, ' ');
    expect(text('device-report-coverage')).to.contain('Latest report 3m ago');
    expect(text('device-report-coverage')).to.contain(
      'Partial: skills not fully listed'
    );
    expect(text('device-runners')).to.contain(
      'Last scan 3m ago, after a change · next in 1d'
    );
    expect(text('device-runners')).to.contain(
      'Scanned: runner user, 1 project root · incomplete: skills'
    );
    expect(text('finding-age')).to.match(/^Open for /);
    const coverageCall = api.callsTo('/api/v1/agents/discovery-extensions')[0];
    expect(coverageCall.search).to.contain('fingerprint=' + 'a'.repeat(64));
    // One runner list, not one request per runner.
    expect(api.callsTo('/api/v1/runners')).to.have.length(1);
    expect(api.callsTo(/^\/api\/v1\/runners\/.+/)).to.have.length(0);
  });
  it('opens the requested finding from the device route', async () => {
    const finding = fleetExtensionFindings[1];
    const query = new URLSearchParams({
      device: device.device_key,
      finding: finding.id,
    });
    history.replaceState({}, '', '?' + query);
    setup(true, ['view_device_fleet'], fleetExtensionFindings);
    const view = await mount();
    const inventory = view.shadowRoot.querySelector('extension-inventory');
    expect(inventory.finding.id).to.equal(finding.id);

    const links = Array.from<HTMLAnchorElement>(
      view.shadowRoot.querySelectorAll(
        '[data-testid="device-findings"] .row-main > span > a'
      )
    );
    const link = links.find((anchor) =>
      anchor.textContent?.includes('release-check')
    );
    expect(link).to.exist;
    const destination = new URL(link!.href);
    expect(destination.searchParams.get('finding')).to.equal(finding.id);
    expect(destination.searchParams.get('device')).to.equal(device.device_key);
    const context = link!.closest('li')!.querySelector('.meta')!;
    expect(context.textContent).to.include('On example-workstation');
    expect(context.textContent).to.include('Associated with Jane Doe');
    expect(context.textContent).to.include('First seen');
    expect(context.querySelector('time')!.title).to.equal(
      finding.evidence.first_seen_at
    );
  });

  it('keeps the device inventory available for an unknown finding', async () => {
    const query = new URLSearchParams({
      device: device.device_key,
      finding: 'unknown-finding',
    });
    history.replaceState({}, '', '?' + query);
    setup(true, ['view_device_fleet'], fleetExtensionFindings);
    const view = await mount();
    const inventory = view.shadowRoot.querySelector('extension-inventory');
    expect(inventory.fingerprint).to.equal(device.device_key.slice(3));
    expect(inventory.finding).to.be.undefined;
  });

  it('names each extension finding and its effective reason before expanding evidence', async () => {
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    setup();
    const view = await mount();
    const generic = 'An installed agent extension needs approval.';
    const cases: Array<[Record<string, unknown>, string]> = [
      [
        { extension_id: 'review-helper', kind: 'skill', reason: 'unapproved' },
        'review-helper (skill): Unapproved',
      ],
      [
        {
          extension_id: 'release-check',
          kind: 'hook',
          reason: 'content_changed',
          approval_state: 'approved',
        },
        'release-check (hook): Content changed',
      ],
      [
        {
          extension_id: 'build-tools',
          kind: 'plugin',
          reason: 'version_outside_constraint',
          effective_state: 'approved',
        },
        'build-tools (plugin): Version outside constraint',
      ],
      [
        { extension_id: 'review-helper', kind: 'skill' },
        'review-helper (skill)',
      ],
      [{ extension_id: 'review-helper' }, 'review-helper'],
      [{ kind: 'command', reason: 'unapproved' }, 'command: Unapproved'],
      [{}, generic],
      [{ extension_id: null, kind: [], reason: {} }, generic],
      [{ extension_id: ' ', kind: '', reason: ' ' }, generic],
    ];
    view.device = {
      ...view.device,
      findings: cases.map(([evidence], index) => ({
        ...device.findings[0],
        id: `extension-finding-${index}`,
        rule: 'unapproved_extension',
        title: generic,
        evidence,
      })),
    };
    await view.updateComplete;
    const rows = view.shadowRoot.querySelectorAll(
      '[data-testid="device-findings"] li'
    );
    expect(rows).to.have.length(cases.length);
    cases.forEach(([, title], index) => {
      expect(
        rows[index].querySelector('.row-main > span').textContent.trim()
      ).to.equal(title);
      expect(rows[index].querySelector('details').open).to.equal(false);
    });
  });
  async function chooseRoster(
    view: any,
    file = new File(
      ['device_ref,platform\nexample-device,linux\n'],
      'roster.csv'
    )
  ) {
    const input = view.shadowRoot.querySelector(
      '#roster-file'
    ) as HTMLInputElement;
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
    await view.updateComplete;
    // The file is reviewed locally before it can be confirmed.
    if (view.rosterFile) await waitUntil(() => view.rosterReview);
    await view.updateComplete;
    return file;
  }
  // protects=device-scoped extension lookup; fails_when=detail loads the whole
  // account inventory; no_claim=synthetic fleet device and API fixtures.
  it('binds the extension table to the device fingerprint', async () => {
    history.replaceState(
      {},
      '',
      `?device=${encodeURIComponent(device.device_key)}`
    );
    setup();
    const view = await mount();
    const inventory = view.shadowRoot.querySelector('extension-inventory');
    expect(inventory).to.exist;
    expect(inventory.fingerprint).to.equal('a'.repeat(64));
  });

  const COUNTS = '/api/v1/agents/discovery-extensions/device-counts';
  const countsRoute = (body: unknown, status = 200) => ({
    path: COUNTS,
    status,
    body,
  });
  const withAgents = [
    'view_device_fleet',
    'manage_device_fleet',
    'view_agents',
  ];

  // protects=the list states each device's extensions and links to the
  // device's card with the matching filter; fails_when=the column is missing,
  // counts are not per device, or a link drops the filter; no_claim=fixture
  // counts stand in for the grouped inventory query.
  it("summarises each device's extensions in the list and links to the filtered card", async () => {
    setup(true, withAgents, device.findings, [
      countsRoute({
        items: [
          {
            fingerprint: 'a'.repeat(64),
            total: 12,
            needs_decision: 3,
            not_allowed: 1,
            changed: 2,
          },
        ],
      }),
    ]);
    const view = await mount();
    const root = view.shadowRoot;
    await waitUntil(() => root.querySelector('td[data-label="Extensions"]'));
    expect(
      [...root.querySelectorAll('thead th')].map((th: Element) =>
        th.textContent?.trim()
      )
    ).to.include('Extensions');
    const cell = root.querySelector('td[data-label="Extensions"]');
    expect(cell.textContent).to.include('12');
    expect(cell.textContent).to.include('3 need a decision');
    expect(cell.textContent).to.include('1 not allowed');
    expect(cell.textContent).to.include('2 changed');
    const hrefs = [...cell.querySelectorAll('a')].map((a: Element) =>
      a.getAttribute('href')
    );
    const base = `/console/settings/device-fleet?device=${encodeURIComponent(device.device_key)}`;
    expect(hrefs).to.include(`${base}&extensions=all`);
    expect(hrefs).to.include(`${base}&extensions=needs_decision`);
    expect(hrefs).to.include(`${base}&extensions=not_allowed`);
    expect(hrefs).to.include(`${base}&extensions=content_changed`);
    expect(api.callsTo(COUNTS)).to.have.length(1);
  });

  // protects=filtering the list by extension state; fails_when=a filter
  // keeps devices without that state; no_claim=one-device fixture.
  it('filters devices by extension state', async () => {
    setup(true, withAgents, device.findings, [
      countsRoute({
        items: [
          {
            fingerprint: 'a'.repeat(64),
            total: 2,
            needs_decision: 0,
            not_allowed: 1,
            changed: 0,
          },
        ],
      }),
    ]);
    const view = await mount();
    const root = view.shadowRoot;
    await waitUntil(() => root.querySelector('#extensions-filter'));
    const change = async (value: string) => {
      const select = root.querySelector('#extensions-filter');
      select.value = value;
      select.dispatchEvent(new Event('change'));
      await view.updateComplete;
    };
    await change('needs_decision');
    expect(root.querySelectorAll('tbody tr')).to.have.length(0);
    await change('not_allowed');
    expect(root.querySelectorAll('tbody tr')).to.have.length(1);
    await change('none');
    expect(root.querySelectorAll('tbody tr')).to.have.length(0);
    await change('');
    expect(root.querySelectorAll('tbody tr')).to.have.length(1);
  });

  // protects="None reported" means a fingerprinted device listed nothing;
  // fails_when=a device without a fingerprint (cell "No fingerprint") is
  // kept by that filter; no_claim=none beyond protects.
  it('keeps devices without a fingerprint out of "None reported"', () => {
    expect(matchesExtensionFilter(undefined, 'none', true)).to.equal(true);
    expect(matchesExtensionFilter(undefined, 'none', false)).to.equal(false);
    expect(matchesExtensionFilter(undefined, '', false)).to.equal(true);
    expect(matchesExtensionFilter(undefined, 'not_allowed', false)).to.equal(
      false
    );
  });

  // protects=a device with no report reads as none reported, not zero
  // decisions; fails_when=it shows a bare 0; no_claim=none beyond protects.
  it('says when a device reported no extensions', async () => {
    setup(true, withAgents, device.findings, [countsRoute({ items: [] })]);
    const view = await mount();
    const root = view.shadowRoot;
    await waitUntil(() => root.querySelector('td[data-label="Extensions"]'));
    expect(
      root.querySelector('td[data-label="Extensions"]').textContent
    ).to.include('None reported');
  });

  // protects=the inventory permission and a failed count read; fails_when=a
  // member without view_agents triggers the request or sees the column, or a
  // failed count hides the fleet; no_claim=EE role resolution.
  it('leaves the column out without view_agents or when counts fail', async () => {
    setup(true, ['view_device_fleet'], device.findings, [
      countsRoute({ items: [] }),
    ]);
    let view = await mount();
    expect(api.callsTo(COUNTS)).to.have.length(0);
    expect(view.shadowRoot.querySelector('#extensions-filter')).to.not.exist;
    expect(view.shadowRoot.querySelectorAll('tbody tr')).to.have.length(1);
    api.restore();
    invalidateApiCaches();
    setup(true, withAgents, device.findings, [
      countsRoute({ detail: 'error' }, 500),
    ]);
    view = await mount();
    await view.updateComplete;
    expect(view.shadowRoot.querySelector('td[data-label="Extensions"]')).to.not
      .exist;
    expect(view.shadowRoot.querySelectorAll('tbody tr')).to.have.length(1);
  });

  // protects=the list's links land on the filtered card; fails_when=the
  // device page ignores the filter; no_claim=scroll position.
  it('opens the device extensions with the linked filter', async () => {
    history.replaceState(
      {},
      '',
      `?device=${encodeURIComponent(device.device_key)}&extensions=needs_decision`
    );
    setup(true, withAgents);
    const view = await mount();
    const inventory = view.shadowRoot.querySelector('extension-inventory');
    expect(inventory.initialFilter).to.equal('needs_decision');
  });

  // protects=a list link lands on the Extensions card, once; fails_when=the
  // card is not brought into view or every re-render scrolls the page again;
  // no_claim=scroll position under real layout (checked by hand at 1440).
  it('brings the Extensions card into view once for a list link', async () => {
    const scroll = sinon.stub(Element.prototype, 'scrollIntoView');
    try {
      history.replaceState(
        {},
        '',
        `?device=${encodeURIComponent(device.device_key)}&extensions=all`
      );
      setup(true, withAgents);
      const view = await mount();
      await waitUntil(() => scroll.called);
      expect(scroll.firstCall.thisValue.dataset.testid).to.equal(
        'device-extensions'
      );
      view.requestUpdate();
      await view.updateComplete;
      expect(scroll.callCount).to.equal(1);
      expect(
        view.shadowRoot.querySelector('extension-inventory').initialFilter
      ).to.equal('');
    } finally {
      scroll.restore();
    }
  });

  it('combines governance and roster filters and clears both', async () => {
    setup();
    const view = await mount();
    const root = view.shadowRoot;
    const change = async (id: string, value: string) => {
      const select = root.querySelector(id);
      select.value = value;
      select.dispatchEvent(new Event('change'));
      await view.updateComplete;
    };
    await change('#governance-filter', 'ungoverned');
    expect(root.querySelectorAll('tbody tr')).to.have.length(1);
    await change('#roster-filter', 'expected_missing');
    expect(root.textContent).to.include('No devices match');
    root.querySelector('.empty-state sl-button').click();
    await view.updateComplete;
    expect(root.querySelector('#governance-filter').value).to.equal('');
    expect(root.querySelector('#roster-filter').value).to.equal('');
    expect(root.querySelectorAll('tbody tr')).to.have.length(1);
    await change('#governance-filter', 'none');
    expect(root.querySelectorAll('tbody tr')).to.have.length(0);
  });
  it('gives detail copy controls slotted accessible names', async () => {
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    setup();
    const view = await mount();
    const copies = view.shadowRoot.querySelectorAll('sl-copy-button');
    expect(copies.length).to.be.greaterThan(0);
    for (const copy of copies) {
      await copy.updateComplete;
      expect(
        copy.querySelector('[slot="copy-icon"] .sr-only')?.textContent.trim()
      ).to.match(/^Copy /);
    }
  });
  it('normalizes an unknown tab to the device table', async () => {
    history.replaceState({}, '', '?tab=obsolete');
    setup();
    const view = await mount();
    expect(view.tab).to.equal('devices');
    expect(view.shadowRoot.querySelectorAll('tbody tr')).to.have.length(1);
    expect(api.callsTo('/api/v1/fleet/device-fleet')).to.have.length(1);
  });
  it('returns positive matches for both roster wire states', async () => {
    setup();
    const view = await mount();
    view.page = {
      ...view.page,
      items: [
        {
          ...device,
          device_key: 'fp:' + 'b'.repeat(64),
          hostname: 'expected-missing',
          roster_state: 'expected_missing',
        },
        {
          ...device,
          device_key: 'fp:' + 'c'.repeat(64),
          hostname: 'expected-seen',
          roster_state: 'expected',
        },
      ],
      total: 2,
    };
    await view.updateComplete;
    for (const [state, name] of [
      ['expected_missing', 'expected-missing'],
      ['expected', 'expected-seen'],
    ]) {
      const filter = view.shadowRoot.querySelector('#roster-filter');
      filter.value = state;
      filter.dispatchEvent(new Event('change'));
      await view.updateComplete;
      const rows = view.shadowRoot.querySelectorAll('tbody tr');
      expect(rows).to.have.length(1);
      expect(rows[0].textContent).to.include(name);
    }
  });
  it('keeps copy controls named in copy, success and error states', async () => {
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    setup();
    const view = await mount();
    const copies = view.shadowRoot.querySelectorAll('sl-copy-button');
    expect(copies).to.have.length(2);
    for (const copy of copies) {
      await copy.updateComplete;
      for (const status of ['copy', 'success', 'error']) {
        copy.copyIcon.hidden = status !== 'copy';
        copy.successIcon.hidden = status !== 'success';
        copy.errorIcon.hidden = status !== 'error';
        await expect(copy).to.be.accessible();
      }
    }
    expect(
      view.shadowRoot.querySelector('sl-copy-button.onboard').successLabel
    ).to.equal('Onboard command copied');
  });
  it('names copy controls for unassigned agents in the list', async () => {
    setup();
    const view = await mount();
    view.page = { ...view.page, unassigned_agents: [device.agents[0]] };
    await view.updateComplete;
    const copies = view.shadowRoot.querySelectorAll('sl-copy-button');
    expect(copies).to.have.length(1);
    for (const slot of ['copy-icon', 'success-icon', 'error-icon'])
      expect(
        copies[0].querySelector(`[slot="${slot}"] .sr-only`).textContent
      ).to.include('Copy onboard command');
  });
  it('provides a native expandable limits disclosure', async () => {
    setup();
    const view = await mount();
    const details = view.shadowRoot.querySelector(
      '[data-testid="fleet-limits"] details'
    );
    expect(details.open).to.equal(false);
    expect(details.querySelector('summary').textContent).to.include(
      'What this page can and cannot prove'
    );
    details.querySelector('summary').click();
    expect(details.open).to.equal(true);
  });
  it('confirms roster replacement and sends multipart with private defaults', async () => {
    history.replaceState({}, '', '?tab=roster');
    setup();
    const view = await mount();
    expect(api.callsTo('/api/v1/fleet/device-fleet')).to.have.length(0);
    expect(view.shadowRoot.textContent.replace(/\s+/g, ' ')).to.include(
      '2 devices'
    );
    const file = await chooseRoster(view);
    expect(view.shadowRoot.querySelector('#replace-roster').disabled).to.equal(
      true
    );
    expect(view.shadowRoot.textContent).to.include('roster.csv');
    expect(view.shadowRoot.textContent).to.include('omitted');
    expect(api.callsTo('/api/v1/fleet/roster/csv', 'PUT')).to.have.length(0);
    const confirm = view.shadowRoot.querySelector('#roster-confirm');
    confirm.checked = true;
    confirm.dispatchEvent(new Event('change'));
    await view.updateComplete;
    view.shadowRoot.querySelector('#replace-roster').click();
    await waitUntil(
      () => api.callsTo('/api/v1/fleet/roster/csv', 'PUT').length === 1
    );
    await waitUntil(() => !view.rosterSaving);
    const call = api.stub
      .getCalls()
      .find((call: any) => String(call.args[0]).includes('/roster/csv'))!;
    expect(call.args[0]).to.include('retain_display_names=false');
    const init = call.args[1];
    expect(init.body).to.be.instanceOf(FormData);
    expect(init.body.get('file')).to.equal(file);
    expect(new Headers(init.headers).has('Content-Type')).to.equal(false);
    expect(view.shadowRoot.textContent).to.include('Roster replaced: 1 device');
    expect(view.shadowRoot.querySelector('#roster-file').value).to.equal('');
  });
  async function confirmRoster(view: any) {
    const confirm = view.shadowRoot.querySelector('#roster-confirm');
    confirm.checked = true;
    confirm.dispatchEvent(new Event('change'));
    await view.updateComplete;
  }
  it('reviews a roster file before replacement: counts, repeats, clear and what cannot be told', async () => {
    history.replaceState({}, '', '?tab=roster');
    setup();
    const view = await mount();
    const text = (id: string) =>
      view.shadowRoot
        .querySelector(`[data-testid=${id}]`)
        .textContent.replace(/\s+/g, ' ')
        .trim();
    // Synthetic rows only; the review names rows, never their values.
    await chooseRoster(
      view,
      new File(
        [
          'device_ref,platform,groups\n' +
            'synthetic-a,linux,\n' +
            ' synthetic-a ,darwin,\n' +
            'synthetic-b,beos,\n' +
            'synthetic-c,windows,one;;two\n',
        ],
        'roster.csv'
      )
    );
    expect(text('roster-current')).to.equal('2 machines');
    expect(text('roster-proposed')).to.match(/^4 machines/);
    expect(text('roster-added')).to.match(/^At least 2 machines/);
    expect(text('roster-duplicates')).to.include(
      'Row 3 repeats the device_ref of row 2.'
    );
    const problems = text('roster-problems');
    expect(problems).to.include('Row 4 has a platform other than');
    expect(problems).to.include('Row 5 has an empty group');
    expect(problems).not.to.include('synthetic');
    expect(text('roster-review-limit')).to.include('cannot be shown');
    expect(view.shadowRoot.querySelector('#roster-confirm').disabled).to.equal(
      false
    );

    // A header-only file says it clears every expected machine.
    await chooseRoster(view, new File(['device_ref,platform\n'], 'clear.csv'));
    expect(text('roster-removed')).to.include('All 2 machines');
    expect(text('roster-added')).to.equal('None.');
    expect(
      view.shadowRoot.querySelector('label:has(#roster-confirm)').textContent
    ).to.include('clear the roster and remove all 2 expected machines');
    expect(view.shadowRoot.querySelector('#replace-roster').disabled).to.equal(
      true
    );
    // Reviewing reads nothing more and sends nothing.
    expect(api.callsTo('/api/v1/fleet/roster/csv', 'PUT')).to.have.length(0);
    expect(api.callsTo('/api/v1/fleet/roster')).to.have.length(1);
  });

  it('requires renewed consent after changing the file or display-name privacy', async () => {
    history.replaceState({}, '', '?tab=roster');
    setup();
    const view = await mount();
    await chooseRoster(view);
    await confirmRoster(view);
    await chooseRoster(view, new File(['device_ref,platform\n'], 'clear.csv'));
    expect(view.shadowRoot.querySelector('#replace-roster').disabled).to.equal(
      true
    );
    await confirmRoster(view);
    const privacy = view.shadowRoot.querySelector('#retain-roster-names');
    privacy.checked = true;
    privacy.dispatchEvent(new Event('change'));
    await view.updateComplete;
    expect(view.shadowRoot.querySelector('#replace-roster').disabled).to.equal(
      true
    );
    await confirmRoster(view);
    view.shadowRoot.querySelector('#replace-roster').click();
    await waitUntil(
      () => api.callsTo('/api/v1/fleet/roster/csv', 'PUT').length === 1
    );
    expect(api.callsTo('/api/v1/fleet/roster/csv', 'PUT')[0].search).to.include(
      'retain_display_names=true'
    );
  });
  it('keeps the current roster on validation failure without reflecting private inputs', async () => {
    history.replaceState({}, '', '?tab=roster');
    setup();
    const view = await mount();
    api.stub.callsFake(
      async () =>
        new Response(
          JSON.stringify({ detail: [{ input: 'private-person@example.com' }] }),
          { status: 422 }
        )
    );
    await chooseRoster(view);
    await confirmRoster(view);
    view.shadowRoot.querySelector('#replace-roster').click();
    await waitUntil(() => Boolean(view.rosterError));
    await view.updateComplete;
    expect(view.shadowRoot.textContent).to.include('Roster was not replaced');
    expect(view.shadowRoot.textContent).not.to.include(
      'private-person@example.com'
    );
    expect(view.roster.total).to.equal(2);
    expect(view.rosterFile.name).to.equal('roster.csv');
    expect(view.shadowRoot.querySelector('#replace-roster').disabled).to.equal(
      true
    );
  });
  it('ignores a roster response after navigating away and prevents duplicate replacement', async () => {
    history.replaceState({}, '', '?tab=roster');
    setup();
    const view = await mount();
    let finish!: (response: Response) => void;
    api.stub.callsFake(
      async () =>
        new Promise<Response>((resolve) => {
          finish = resolve;
        })
    );
    await chooseRoster(view);
    await confirmRoster(view);
    const event = new Event('submit', { cancelable: true });
    const first = view.replaceRoster(event);
    await waitUntil(() => Boolean(finish));
    await view.replaceRoster(event);
    expect(api.stub.callCount).to.equal(4); // features, profile, roster, one PUT
    view.onBeforeEnter({ search: '' });
    finish(
      new Response(JSON.stringify({ schema_version: 1, items: [], total: 99 }))
    );
    await first;
    expect(view.notice).to.equal('');
    expect(view.rosterFile).to.equal(null);
    expect(view.roster?.total).not.to.equal(99);
  });
  it('rejects oversized CSV files before upload', async () => {
    history.replaceState({}, '', '?tab=roster');
    setup();
    const view = await mount();
    await chooseRoster(
      view,
      new File([new Uint8Array(1048577)], 'too-large.csv')
    );
    expect(view.shadowRoot.textContent).to.include('1 MiB');
    expect(view.shadowRoot.querySelector('#replace-roster').disabled).to.equal(
      true
    );
    expect(api.callsTo('/api/v1/fleet/roster/csv', 'PUT')).to.have.length(0);
  });
  it('does not read or show roster administration without manage permission', async () => {
    history.replaceState({}, '', '?tab=roster');
    setup(true, ['view_device_fleet']);
    const view = await mount();
    expect(view.shadowRoot.querySelector('#roster-file')).not.to.exist;
    expect(api.callsTo('/api/v1/fleet/roster')).to.have.length(0);
    expect(view.shadowRoot.querySelector('a[href$="tab=roster"]')).not.to.exist;
  });
  it('defers observer layout writes and cancels them on disconnect', async () => {
    setup();
    let notify!: ResizeObserverCallback;
    const observer = { observe() {}, unobserve() {}, disconnect() {} };
    const stub = sinon
      .stub(window, 'ResizeObserver')
      .callsFake(function (callback) {
        notify = callback;
        return observer;
      });
    try {
      const view = await mount();
      const content = document.createElement('div');
      content.className = 'map-content';
      view.shadowRoot.append(content);
      notify([], observer);
      notify([], observer);
      expect(content.style.getPropertyValue('--fleet-content-height')).to.equal(
        ''
      );
      await new Promise(requestAnimationFrame);
      expect(content.style.getPropertyValue('--fleet-content-height')).to.match(
        /^\d+(\.\d+)?px$/
      );
      content.style.removeProperty('--fleet-content-height');
      notify([], observer);
      view.remove();
      await new Promise(requestAnimationFrame);
      expect(content.style.getPropertyValue('--fleet-content-height')).to.equal(
        ''
      );
    } finally {
      stub.restore();
    }
  });
  it('registers only with the fleet capability', () => {
    expect(
      capabilityRoutesFor(new Set()).some(
        (r) => r.path === 'settings/device-fleet' || r.path === 'devices'
      )
    ).to.equal(false);
    expect(
      capabilityRoutesFor(new Set(['fleet_coverage'])).map((r) => r.path)
      // The phase 1 alias registers under the same capability.
    ).to.eql(['settings/device-fleet', 'devices']);
  });
  it('without RBAC permits only the selected account owner', () => {
    expect(
      hasFleetPermission({ permissions: null }, 'view_device_fleet')
    ).to.equal(false);
    expect(
      hasFleetPermission(
        { permissions: null, is_account_owner: true },
        'view_device_fleet'
      )
    ).to.equal(true);
  });
  it('makes no fleet requests without capability or permission', async () => {
    setup(false);
    let view = await mount();
    expect(view.shadowRoot.textContent).not.to.include('Device fleet');
    expect(api.callsTo(/\/fleet\//)).to.have.length(0);
    view.remove();
    api.restore();
    invalidateApiCaches();
    setup(true, ['view_flows']);
    view = await mount();
    expect(api.callsTo(/\/fleet\//)).to.have.length(0);
  });
  it('shows a runner device with no roster and independent evidence states', async () => {
    setup();
    const view = await mount();
    const text = view.shadowRoot.textContent.replace(/\s+/g, ' ');
    expect(text).to.include('example-workstation');
    expect(text).to.include('Jane Doe');
    // The person in the People column opens their own page.
    expect(
      view.shadowRoot.querySelector(
        'td[data-label="People"] a[href="/console/settings/users/user-1"]'
      )
    ).to.exist;
    expect(text).to.include('1 reported onboarded');
    expect(text).to.include('1 not onboarded');
    expect(text).to.include('1 open');
    expect(view.shadowRoot.querySelector('[data-testid="stat-missing"]')).not.to
      .exist;
    expect(text).to.include('not attestation');
    const stat = (id: string) =>
      view.shadowRoot
        .querySelector(`[data-testid="${id}"] .stat-number`)
        .textContent.trim();
    expect(stat('stat-devices')).to.equal('1');
    expect(stat('stat-ungoverned')).to.equal('1');
    expect(stat('stat-runners-offline')).to.equal('0');
    expect(stat('stat-findings')).to.equal('1');
    expect(view.shadowRoot.querySelector('a[href*="user=user-1"]')).to.not
      .exist;
  });

  it('says how to add the first device when the fleet is empty', async () => {
    setup();
    api.restore();
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet'] },
      routes: [
        {
          path: '/api/v1/fleet/device-fleet',
          body: {
            schema_version: 1,
            items: [],
            total: 0,
            truncated: false,
            summary: {
              devices: 0,
              with_runner_online: 0,
              with_ungoverned_agents: 0,
              expected_missing: 0,
              has_roster: false,
            },
            unassigned_agents: [],
          },
        },
      ],
    });
    const view = await mount();
    const empty = view.shadowRoot.querySelector('[data-testid="fleet-empty"]');
    expect(empty.textContent).to.include('preloop runner fg');
    const copy = empty.querySelector('sl-copy-button');
    expect(copy).to.exist;
    expect(
      copy.querySelector('[slot="copy-icon"] .sr-only').textContent
    ).to.include('Copy runner command');
  });

  it('gives first-device guidance, not a filter miss, when only unassigned agents exist', async () => {
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet'] },
      routes: [
        {
          path: '/api/v1/fleet/device-fleet',
          body: {
            schema_version: 1,
            items: [],
            total: 0,
            truncated: false,
            summary: {
              devices: 0,
              with_runner_online: 0,
              with_ungoverned_agents: 0,
              expected_missing: 0,
              has_roster: false,
            },
            unassigned_agents: [
              {
                id: 'managed-9',
                kind: 'codex',
                name: 'Example agent',
                status: 'onboarded',
                managed_agent_id: 'agent-9',
                first_seen_at: null,
                last_seen_at: null,
              },
            ],
          },
        },
      ],
    });
    const view = await mount();
    const root = view.shadowRoot;
    expect(
      root.querySelector('[data-testid="fleet-empty"]').textContent
    ).to.include('preloop runner fg');
    expect(root.textContent).not.to.include('No devices match');
    expect(root.querySelector('a[href="/console/agents/agent-9"]')).to.exist;
  });

  it('shows a retry when the fleet fails to load', async () => {
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet'] },
      routes: [{ path: '/api/v1/fleet/device-fleet', status: 500, body: {} }],
    });
    const view = await mount();
    const alert = view.shadowRoot.querySelector('sl-alert[role="alert"]');
    expect(alert.textContent).to.include('Retry to refresh it');
    expect(alert.querySelector('sl-button')).to.exist;
  });

  it('shows current decommissioning beside the last onboarded report and names evidence', async () => {
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet'] },
      routes: [
        {
          path: '/api/v1/fleet/device-fleet/detail',
          body: {
            device,
            observations: [
              {
                source_ref: 'observer-1',
                received_at: '2026-10-16T12:00:00Z',
                evidence: {
                  applications: [
                    {
                      agent_kind: 'claude_code',
                      claude_org_policy: {
                        fetched: true,
                        cached_keys: ['allowManagedHooksOnly'],
                        blocks: ['allowManagedHooksOnly'],
                      },
                    },
                  ],
                },
              },
            ],
          },
        },
        {
          path: '/api/v1/fleet/identities',
          method: 'POST',
          body: {
            agents: [
              {
                id: 'agent-1',
                name: 'Example agent',
                lifecycle_state: 'decommissioned',
              },
            ],
            observers: { 'observer-1': 'Workstation reporter' },
          },
        },
      ],
    });
    const view = await mount();
    const rows = view.shadowRoot.querySelector(
      '[data-testid="device-governed"]'
    );
    expect(rows.textContent).to.include('Decommissioned');
    expect(rows.textContent).to.include('Last reported: onboarded');
    expect(rows.textContent).not.to.include('Governed');
    const evidence = view.shadowRoot.querySelector(
      'section[aria-label="Device evidence"]'
    );
    expect(evidence.textContent).to.include('Workstation reporter');
    expect(evidence.textContent).to.include(
      'Claude organization policy · remote settings cached · blocked: approval hooks'
    );
    expect(evidence.querySelector('details code').textContent).to.equal(
      'observer-1'
    );
  });

  it('does not claim enrollment when the current registry cannot be read', async () => {
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    setup();
    const view = await mount();
    expect(
      view.shadowRoot.querySelector('[data-testid="device-governed"]')
        .textContent
    ).to.include('Current enrollment unknown');
  });

  // protects=Device fleet marks a person the core directory credits through an unverified Claude seat claim, on the table and the device page; fails_when=the badge is missing, or shown without the directory saying claimed; no_claim=EE's projection of users.
  it('marks people credited through a claimed Claude seat', async () => {
    const claimedRoute = (claimed: boolean) => ({
      path: '/api/v1/agents/discovery-devices',
      body: {
        items: [
          {
            fingerprint: 'a'.repeat(64),
            people: [{ id: 'user-1', name: 'Jane Doe', email: null, claimed }],
          },
        ],
        versions_visible: false,
      },
    });
    setup(true, undefined, undefined, [claimedRoute(true)]);
    let view = await mount();
    await waitUntil(() =>
      view.shadowRoot.querySelector('td[data-label="People"] [data-claimed]')
    );
    api.restore();
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    setup(true, undefined, undefined, [claimedRoute(true)]);
    view = await mount();
    await waitUntil(() =>
      view.shadowRoot.querySelector(
        '[data-testid="device-people"] [data-claimed]'
      )
    );
    api.restore();
    history.replaceState({}, '', '/');
    setup(true, undefined, undefined, [claimedRoute(false)]);
    view = await mount();
    await new Promise((resolve) => setTimeout(resolve, 50));
    await view.updateComplete;
    expect(view.shadowRoot.querySelector('[data-claimed]')).to.equal(null);
  });

  it('links people, runners and governed agents on the device page', async () => {
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    setup();
    const view = await mount();
    const root = view.shadowRoot;
    expect(api.callsTo('/api/v1/fleet/device-fleet')).to.have.length(0);
    expect(root.textContent).to.include('Unverified');
    expect(
      root.querySelector(
        '[data-testid="device-people"] a[href="/console/settings/users/user-1"]'
      ).textContent
    ).to.include('Jane Doe');
    const people = root.querySelector('[data-testid="device-people"]');
    expect(
      people.querySelectorAll('a[href="/console/settings/users/user-1"]')
    ).to.have.length(1);
    expect(people.textContent.replace(/\s+/g, ' ')).to.include(
      'Registered the runner · Owns an agent here'
    );
    // A roster entry with no account user is named, not linked.
    expect(people.textContent).to.include('roster-person@example.com');
    expect(people.querySelectorAll('a')).to.have.length(1);
    const governed = root.querySelectorAll(
      '[data-testid="device-governed"] a[href="/console/agents/agent-1"]'
    );
    expect(governed).to.have.length(1);
    const ungoverned = root.querySelector('[data-testid="device-ungoverned"]');
    expect(
      ungoverned.querySelector('sl-copy-button.onboard').getAttribute('value')
    ).to.equal('preloop agents onboard codex');
    expect(
      root.querySelector('[data-testid="device-findings"]').textContent
    ).to.include('Discovered agent not onboarded');
  });
  it('reads detail by encoded device key and links its runner', async () => {
    history.replaceState(
      {},
      '',
      '?device=' + encodeURIComponent(device.device_key)
    );
    setup();
    const view = await mount();
    expect(
      api.callsTo('/api/v1/fleet/device-fleet/detail')[0].search
    ).to.include('device_key=fp%3A');
    expect(view.shadowRoot.querySelector('a[href*="runner=runner-1"]')).to
      .exist;
  });
  it('reloads detail and settings on same-route query navigation', async () => {
    setup();
    const view = await mount();
    view.onBeforeEnter({
      search: '?device=' + encodeURIComponent(device.device_key),
    });
    await waitUntil(() => !view.loading);
    await view.updateComplete;
    expect(view.shadowRoot.querySelector('a[href*="runner=runner-1"]')).to
      .exist;
    view.onBeforeEnter({ search: '?tab=settings' });
    await waitUntil(() => !view.loading);
    await view.updateComplete;
    expect(view.shadowRoot.querySelector('form')).to.exist;
  });

  it('falls back to devices for a view-only settings URL', async () => {
    history.replaceState({}, '', '?tab=settings');
    setup(true, ['view_device_fleet']);
    const view = await mount();
    expect(view.shadowRoot.textContent).to.include('example-workstation');
    expect(view.shadowRoot.querySelector('form')).not.to.exist;
    expect(api.callsTo('/api/v1/fleet/settings')).to.have.length(0);
    view.onBeforeEnter({ search: '?tab=settings' });
    await waitUntil(() => !view.loading);
    await view.updateComplete;
    expect(view.shadowRoot.textContent).to.include('example-workstation');
  });

  it('saves complete opt-in settings using the shared wire contract', async () => {
    history.replaceState({}, '', '?tab=settings');
    setup();
    const view = await mount();
    const checkbox = view.shadowRoot.querySelector(
      'input[type=checkbox]'
    ) as HTMLInputElement;
    expect(checkbox.checked).to.equal(false);
    checkbox.click();
    view.shadowRoot
      .querySelector('form')
      .dispatchEvent(new Event('submit', { cancelable: true }));
    await waitUntil(
      () => api.callsTo('/api/v1/fleet/settings', 'PUT').length === 1
    );
    const body = api.callsTo('/api/v1/fleet/settings', 'PUT')[0]
      .body as typeof settings;
    expect(body.schema_version).to.equal(1);
    expect(body.rules.traffic_without_runner.enabled).to.equal(true);
    expect(body.rules.traffic_without_runner.channels.email).to.equal(false);
  });

  const sourceId = '11111111-1111-4111-8111-111111111111';
  const channelsOff = {
    attention: true,
    email: false,
    push: false,
    webhook: false,
  };
  const fiveRules = {
    schema_version: 1,
    rules: {
      ...settings.rules,
      control_drift: {
        enabled: false,
        channels: channelsOff,
        source_freshness_seconds: {},
        exceptions: [],
        expectations: [{ axis: 'hooks' }, { axis: 'mcp' }],
      },
      stale_inventory: {
        enabled: false,
        channels: channelsOff,
        source_freshness_seconds: {},
        exceptions: [],
        inventory_freshness_seconds: 86400,
      },
      agent_quiet: {
        enabled: false,
        channels: channelsOff,
        source_freshness_seconds: {},
        exceptions: [],
        inactivity_days: null,
        grace_minutes: null,
      },
    },
  };
  function setupFive(
    rules: unknown = fiveRules,
    put: { status?: number; body: unknown } | null = null,
    credentials: unknown[] = [
      {
        id: sourceId,
        binding: { version: 1, workstation_fingerprint: 'b'.repeat(64) },
        scopes: [],
        expires_at: '2026-12-01T00:00:00Z',
        state: 'active',
      },
    ]
  ) {
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet', 'manage_device_fleet'] },
      routes: [
        { path: '/api/v1/fleet/settings', body: rules },
        {
          path: '/api/v1/fleet/devices',
          body: { schema_version: 1, items: credentials, total: 1 },
        },
        {
          path: '/api/v1/fleet/settings',
          method: 'PUT',
          status: put?.status,
          body: put ? put.body : (call) => call.body,
        },
      ],
    });
  }
  const rows = (view: any): string[] =>
    [...view.shadowRoot.querySelectorAll('fieldset[data-rule]')].map(
      (f: HTMLElement) => f.dataset.rule as string
    );
  for (const enabled of [true, false]) {
    it(`round-trips the extension rule and its account toggle (${enabled})`, async () => {
      history.replaceState({}, '', '?tab=settings');
      const extension = {
        channels: { attention: true, email: false, push: true, webhook: false },
        exceptions: [
          {
            subject_key: 'example-extension',
            until: '2026-12-01T00:00:00Z',
            reason: 'owner_exception',
          },
        ],
      };
      setupFive({
        ...fiveRules,
        unapproved_extension_enabled: enabled,
        rules: { ...fiveRules.rules, unapproved_extension: extension },
      });
      const view = await mount();
      const fieldset = row(view, 'unapproved_extension');
      expect(fieldset).to.exist;
      expect(fieldset.textContent).to.include('Opens a finding');
      const toggle = fieldset.querySelector<HTMLInputElement>(
        '[data-field="enabled"]'
      )!;
      expect(toggle.checked).to.equal(enabled);
      for (const [channel, checked] of Object.entries(extension.channels)) {
        expect(
          fieldset.querySelector<HTMLInputElement>(
            `[data-channel="${channel}"]`
          )!.checked
        ).to.equal(checked);
      }
      await submit(view);
      await waitUntil(
        () => api.callsTo('/api/v1/fleet/settings', 'PUT').length === 1
      );
      const unchanged = api.callsTo('/api/v1/fleet/settings', 'PUT')[0]
        .body as any;
      expect(unchanged.unapproved_extension_enabled).to.equal(enabled);
      expect(unchanged.rules.unapproved_extension).to.deep.equal(extension);
      await waitUntil(() => !view.saving);
      toggle.click();
      await view.updateComplete;
      for (const channel of Object.keys(extension.channels)) {
        fieldset
          .querySelector<HTMLInputElement>(`[data-channel="${channel}"]`)!
          .click();
        await view.updateComplete;
      }
      await submit(view);
      await waitUntil(
        () => api.callsTo('/api/v1/fleet/settings', 'PUT').length === 2
      );
      const changed = api.callsTo('/api/v1/fleet/settings', 'PUT')[1]
        .body as any;
      expect(changed.unapproved_extension_enabled).to.equal(!enabled);
      expect(changed.rules.unapproved_extension).to.deep.equal({
        ...extension,
        channels: { attention: false, email: true, push: false, webhook: true },
      });
      expect(changed.rules.agent_quiet).to.deep.equal(
        fiveRules.rules.agent_quiet
      );
    });
  }
  const row = (view: any, rule: string): HTMLElement =>
    view.shadowRoot.querySelector(`fieldset[data-rule="${rule}"]`);
  async function input(view: any, el: HTMLInputElement, value: string) {
    el.value = value;
    el.dispatchEvent(new Event('input'));
    await view.updateComplete;
  }
  async function submit(view: any) {
    view.shadowRoot
      .querySelector('form')
      .dispatchEvent(new Event('submit', { cancelable: true }));
    await view.updateComplete;
  }

  it('renders the two rows a two-rule server returns and no device picker', async () => {
    history.replaceState({}, '', '?tab=settings');
    setup();
    const view = await mount();
    expect(rows(view)).to.eql([
      'traffic_without_runner',
      'discovered_not_onboarded',
    ]);
    expect(api.callsTo('/api/v1/fleet/devices')).to.have.length(0);
  });

  it('renders five rows with a neutral limitation each', async () => {
    history.replaceState({}, '', '?tab=settings');
    setupFive();
    const view = await mount();
    expect(rows(view)).to.eql([
      'traffic_without_runner',
      'discovered_not_onboarded',
      'agent_quiet',
      'control_drift',
      'stale_inventory',
    ]);
    for (const rule of rows(view)) {
      const text = row(view, rule)
        .querySelector('[data-testid="limitation"]')!
        .textContent!.trim();
      expect(text).not.to.equal('');
    }
    const form = view.shadowRoot.querySelector('form').textContent;
    expect(form.toLowerCase()).not.to.match(/complian|bypass/);
    expect(
      row(view, 'control_drift').querySelector('[data-testid="expectations"]')!
        .textContent
    ).to.include('2 expected controls');
    expect(row(view, 'agent_quiet').querySelector('input[type=text]')).to.equal(
      null
    );
    expect(
      row(view, 'agent_quiet').querySelector(
        '[data-field="require_fresh_report"]'
      )
    ).to.equal(null);
  });

  it('round-trips every rule through PUT, keeping unedited fields', async () => {
    history.replaceState({}, '', '?tab=settings');
    setupFive();
    const view = await mount();
    const quiet = row(view, 'agent_quiet');
    (quiet.querySelector('[data-field="enabled"]') as HTMLElement).click();
    const [days, grace] = quiet.querySelectorAll('input[type=number]');
    await input(view, days as HTMLInputElement, '7');
    await input(view, grace as HTMLInputElement, '60');
    (quiet.querySelector(`[data-source="${sourceId}"]`) as HTMLElement).click();
    await view.updateComplete;
    (quiet.querySelector('[data-channel="email"]') as HTMLElement).click();
    const stale = row(view, 'stale_inventory');
    await input(
      view,
      stale.querySelector('input[type=number]') as HTMLInputElement,
      '120'
    );
    const drift = row(view, 'control_drift');
    (drift.querySelector('[data-channel="webhook"]') as HTMLElement).click();
    await submit(view);
    await waitUntil(
      () => api.callsTo('/api/v1/fleet/settings', 'PUT').length === 1
    );
    const body = api.callsTo('/api/v1/fleet/settings', 'PUT')[0].body as any;
    expect(Object.keys(body.rules).sort()).to.eql(
      Object.keys(fiveRules.rules).sort()
    );
    expect(body.rules.agent_quiet).to.deep.include({
      enabled: true,
      inactivity_days: 7,
      grace_minutes: 60,
      source_freshness_seconds: { [sourceId]: 86400 },
      exceptions: [],
    });
    expect(body.rules.agent_quiet.channels.email).to.equal(true);
    expect(body.rules.stale_inventory.inventory_freshness_seconds).to.equal(
      7200
    );
    expect(body.rules.control_drift.channels.webhook).to.equal(true);
    expect(body.rules.control_drift.expectations).to.eql(
      fiveRules.rules.control_drift.expectations
    );
    expect(body.rules.traffic_without_runner).to.eql(
      settings.rules.traffic_without_runner
    );
    await waitUntil(() => view.notice === 'Alert settings saved.');
  });

  it('does not save an enabled quiet rule without its thresholds', async () => {
    history.replaceState({}, '', '?tab=settings');
    setupFive();
    const view = await mount();
    (
      row(view, 'agent_quiet').querySelector(
        '[data-field="enabled"]'
      ) as HTMLElement
    ).click();
    await submit(view);
    expect(api.callsTo('/api/v1/fleet/settings', 'PUT')).to.have.length(0);
    const alert = view.shadowRoot.querySelector('[data-testid="save-error"]');
    expect(alert.textContent).to.include('Could not save alert settings');
    expect(alert.textContent).to.include('freshness thresholds');
    expect(view.shadowRoot.querySelector('fieldset[data-rule="agent_quiet"]'))
      .to.exist;
    expect(view.shadowRoot.textContent).not.to.include(
      'Could not load the device fleet'
    );
    (
      row(view, 'agent_quiet').querySelector(
        '[data-channel="push"]'
      ) as HTMLElement
    ).click();
    await view.updateComplete;
    expect(
      view.shadowRoot.querySelector('[data-testid="save-error"]')
    ).to.equal(null);
  });

  it('shows the server validation message on a rejected save', async () => {
    history.replaceState({}, '', '?tab=settings');
    setupFive(fiveRules, {
      status: 422,
      body: {
        detail: [
          {
            msg: 'Value error, Enabled quiet rule requires inactivity_days and grace_minutes',
          },
        ],
      },
    });
    const view = await mount();
    await submit(view);
    await waitUntil(() =>
      view.shadowRoot.querySelector('[data-testid="save-error"]')
    );
    expect(
      view.shadowRoot.querySelector('[data-testid="save-error"]').textContent
    ).to.include(
      'Enabled quiet rule requires inactivity_days and grace_minutes'
    );
    expect(view.shadowRoot.querySelector('form')).to.exist;
  });

  it('sends rules this build does not know back unchanged', async () => {
    history.replaceState({}, '', '?tab=settings');
    const future = { enabled: true, channels: channelsOff, horizon: 5 };
    setupFive({
      ...fiveRules,
      rules: { ...fiveRules.rules, future_rule: future },
    });
    const view = await mount();
    expect(rows(view)).not.to.include('future_rule');
    await submit(view);
    await waitUntil(
      () => api.callsTo('/api/v1/fleet/settings', 'PUT').length === 1
    );
    expect(
      (api.callsTo('/api/v1/fleet/settings', 'PUT')[0].body as any).rules
        .future_rule
    ).to.eql(future);
  });

  it('keeps stale inventory per-source values without offering a picker', async () => {
    history.replaceState({}, '', '?tab=settings');
    setupFive({
      ...fiveRules,
      rules: {
        ...fiveRules.rules,
        stale_inventory: {
          ...fiveRules.rules.stale_inventory,
          source_freshness_seconds: { [sourceId]: 3600 },
        },
      },
    });
    const view = await mount();
    expect(
      row(view, 'stale_inventory').querySelector('[data-source]')
    ).to.equal(null);
    await submit(view);
    await waitUntil(
      () => api.callsTo('/api/v1/fleet/settings', 'PUT').length === 1
    );
    expect(
      (api.callsTo('/api/v1/fleet/settings', 'PUT')[0].body as any).rules
        .stale_inventory.source_freshness_seconds
    ).to.eql({ [sourceId]: 3600 });
  });

  it('says when device credentials could not be loaded', async () => {
    history.replaceState({}, '', '?tab=settings');
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet', 'manage_device_fleet'] },
      routes: [
        { path: '/api/v1/fleet/settings', body: fiveRules },
        { path: '/api/v1/fleet/devices', status: 500, body: {} },
      ],
    });
    const view = await mount();
    const quiet = row(view, 'agent_quiet');
    expect(quiet.querySelector('[data-testid="sources-failed"]')).to.exist;
    expect(quiet.querySelector('[data-testid="no-sources"]')).to.equal(null);
  });

  it('warns about a credentials failure above stored sources', async () => {
    history.replaceState({}, '', '?tab=settings');
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet', 'manage_device_fleet'] },
      routes: [
        {
          path: '/api/v1/fleet/settings',
          body: {
            ...fiveRules,
            rules: {
              ...fiveRules.rules,
              agent_quiet: {
                ...fiveRules.rules.agent_quiet,
                source_freshness_seconds: { [sourceId]: 3600 },
              },
            },
          },
        },
        { path: '/api/v1/fleet/devices', status: 500, body: {} },
      ],
    });
    const view = await mount();
    const quiet = row(view, 'agent_quiet');
    expect(quiet.querySelector('[data-testid="sources-failed"]')).to.exist;
    expect(quiet.querySelector(`[data-source="${sourceId}"]`)).to.exist;
    expect(quiet.textContent).not.to.include('Unlisted reporter');
  });

  it('gives a failed save its own wording', async () => {
    history.replaceState({}, '', '?tab=settings');
    setupFive(fiveRules, { status: 500, body: {} });
    const view = await mount();
    await submit(view);
    await waitUntil(() =>
      view.shadowRoot.querySelector('[data-testid="save-error"]')
    );
    const text = view.shadowRoot.querySelector(
      '[data-testid="save-error"]'
    ).textContent;
    expect(text).to.include('Alert settings could not be saved.');
    expect(text).not.to.include('could not be loaded');
  });

  it('offers no free-text source field when no device credential is listed', async () => {
    history.replaceState({}, '', '?tab=settings');
    setupFive(fiveRules, null, []);
    const view = await mount();
    const quiet = row(view, 'agent_quiet');
    expect(quiet.querySelector('[data-testid="no-sources"]')).to.exist;
    expect(
      quiet.querySelector('input:not([type=number]):not([type=checkbox])')
    ).to.equal(null);
  });

  it('renders the optional fresh-report flag only when the server returns it', async () => {
    history.replaceState({}, '', '?tab=settings');
    setupFive({
      ...fiveRules,
      rules: {
        ...fiveRules.rules,
        agent_quiet: {
          ...fiveRules.rules.agent_quiet,
          require_fresh_report: true,
        },
      },
    });
    const view = await mount();
    const flag = row(view, 'agent_quiet').querySelector(
      '[data-field="require_fresh_report"]'
    ) as HTMLInputElement;
    expect(flag.checked).to.equal(true);
    flag.click();
    await submit(view);
    await waitUntil(
      () => api.callsTo('/api/v1/fleet/settings', 'PUT').length === 1
    );
    expect(
      (api.callsTo('/api/v1/fleet/settings', 'PUT')[0].body as any).rules
        .agent_quiet.require_fresh_report
    ).to.equal(false);
  });

  it('keeps the 403 path for a member without manage permission', async () => {
    history.replaceState({}, '', '?tab=settings');
    setup(true, ['view_device_fleet']);
    const view = await mount();
    expect(view.shadowRoot.querySelector('fieldset[data-rule]')).to.equal(null);
    expect(api.callsTo('/api/v1/fleet/devices')).to.have.length(0);
  });

  it('switches to the map, loads it once, and remembers the choice', async () => {
    localStorage.removeItem('preloop.device_fleet.view_mode');
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet'] },
      routes: [
        {
          path: '/api/v1/fleet/device-fleet',
          body: {
            items: [device],
            total: 1,
            truncated: false,
            summary: {
              devices: 1,
              with_runner_online: 1,
              with_ungoverned_agents: 1,
              expected_missing: 0,
              has_roster: false,
            },
            unassigned_agents: [],
          },
        },
        { path: '/api/v1/fleet/map', body: sampleFleetMap() },
      ],
    });
    const view = await mount();
    expect(view.shadowRoot.querySelector('table')).to.exist;
    expect(api.callsTo('/api/v1/fleet/map').length).to.equal(0);
    const mapButton = [
      ...view.shadowRoot.querySelectorAll('.view-switch button'),
    ].find((b: Element) => b.textContent!.includes('Map')) as HTMLButtonElement;
    mapButton.click();
    await waitUntil(() => view.shadowRoot.querySelector('fleet-map')?.graph);
    expect(view.shadowRoot.querySelector('table')).to.not.exist;
    const pressed = view.shadowRoot.querySelector(
      '.view-switch [aria-pressed="true"]'
    );
    expect(pressed.textContent).to.include('Map');
    expect(localStorage.getItem('preloop.device_fleet.view_mode')).to.equal(
      'canvas'
    );
    expect(api.callsTo('/api/v1/fleet/map').length).to.equal(1);
    localStorage.removeItem('preloop.device_fleet.view_mode');
  });

  it('offers retry and the table when the map fails', async () => {
    localStorage.setItem('preloop.device_fleet.view_mode', 'canvas');
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet'] },
      routes: [
        {
          path: '/api/v1/fleet/device-fleet',
          body: {
            items: [device],
            total: 1,
            truncated: false,
            summary: {
              devices: 1,
              with_runner_online: 1,
              with_ungoverned_agents: 1,
              expected_missing: 0,
              has_roster: false,
            },
            unassigned_agents: [],
          },
        },
        { path: '/api/v1/fleet/map', status: 500, body: {} },
      ],
    });
    const view = await mount();
    await waitUntil(() => !view.mapLoading);
    await view.updateComplete;
    const text = view.shadowRoot.textContent.replace(/\s+/g, ' ');
    expect(text).to.include('Could not load the fleet map');
    expect(text).to.include('Back to the table');
    localStorage.removeItem('preloop.device_fleet.view_mode');
  });
  it('asks for the stored activity window and refetches when it changes', async () => {
    localStorage.setItem('preloop.device_fleet.view_mode', 'canvas');
    localStorage.removeItem('preloop:fleet-map:window');
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet'] },
      routes: [
        {
          path: '/api/v1/fleet/map',
          body: { ...sampleFleetMap(), active_within_minutes: 43200 },
        },
      ],
    });
    const view = await mount();
    await waitUntil(() => view.shadowRoot.querySelector('fleet-map')?.graph);
    expect(api.callsTo('/api/v1/fleet/map')[0].search).to.equal(
      '?active_within_minutes=43200'
    );
    const map = view.shadowRoot.querySelector('fleet-map');
    await map.updateComplete;
    expect(
      map.shadowRoot.querySelector('[data-window="30d"]').checked
    ).to.equal(true);
    map.shadowRoot.querySelector('[data-window="24h"]').click();
    await waitUntil(() => api.callsTo('/api/v1/fleet/map').length === 2);
    expect(api.callsTo('/api/v1/fleet/map')[1].search).to.equal(
      '?active_within_minutes=1440'
    );
    expect(localStorage.getItem('preloop:fleet-map:window')).to.equal('24h');
    map.shadowRoot.querySelector('[data-window="any"]').click();
    await waitUntil(() => api.callsTo('/api/v1/fleet/map').length === 3);
    expect(api.callsTo('/api/v1/fleet/map')[2].search).to.equal('');
    localStorage.removeItem('preloop:fleet-map:window');
    localStorage.removeItem('preloop.device_fleet.view_mode');
  });

  it('passes the users chosen on the map to the server as users=', async () => {
    localStorage.setItem('preloop.device_fleet.view_mode', 'canvas');
    api = mockApi({
      capabilities: ['fleet_coverage'],
      profile: { permissions: ['view_device_fleet'] },
      routes: [{ path: '/api/v1/fleet/map', body: sampleFleetMap() }],
    });
    const view = await mount();
    await waitUntil(() => view.shadowRoot.querySelector('fleet-map')?.graph);
    const map = view.shadowRoot.querySelector('fleet-map');
    await map.updateComplete;
    map.shadowRoot.querySelector('[data-user="user:maya"]').click();
    await waitUntil(() => api.callsTo('/api/v1/fleet/map').length === 2);
    expect(api.callsTo('/api/v1/fleet/map')[1].search).to.contain('users=maya');
    await view.updateComplete;
    expect(map.users).to.deep.equal(['user:maya']);
    localStorage.removeItem('preloop.device_fleet.view_mode');
  });

  it('keeps the Table/Map switch clear of the subtitle at 390 px', async () => {
    await setViewport({ width: 390, height: 844 });
    setNewConsoleForTest(true);
    try {
      localStorage.setItem('preloop.device_fleet.view_mode', 'canvas');
      api = mockApi({
        capabilities: ['fleet_coverage'],
        profile: { permissions: ['view_device_fleet'] },
        routes: [{ path: '/api/v1/fleet/map', body: sampleFleetMap() }],
      });
      const view = await mount();
      await view.updateComplete;
      const header = view.shadowRoot.querySelector('view-header');
      await header.updateComplete;
      const sw = view.shadowRoot.querySelector('.view-switch');
      const subtitle = view.shadowRoot.querySelector('[slot="description"]');
      // Phones read title, sentence, then the actions: the switch follows
      // the subtitle and never overlaps it.
      expect(sw.getBoundingClientRect().top).to.be.at.least(
        subtitle.getBoundingClientRect().bottom
      );
    } finally {
      resetConsolePreferencesForTest();
      await setViewport({ width: 1280, height: 800 });
      localStorage.removeItem('preloop.device_fleet.view_mode');
    }
  });

  describe('Roster, coverage settings and Map in the Devices frame', () => {
    function newFrame(permissions: string[]): void {
      setNewConsoleForTest(true);
      setConsoleSession({
        enabled: true,
        permissions,
        cache: new ConsoleReadCache({
          person: 'self',
          effectivePerson: 'self',
          account: 'account',
          scope: 'account',
          accessRevision: '1',
        }),
      });
    }
    afterEach(() => {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    });
    const frame = (view: any) =>
      view.shadowRoot.querySelector('console-route-skeleton');
    const heading = async (view: any) => {
      const skeleton = frame(view);
      await skeleton.updateComplete;
      return skeleton.shadowRoot.querySelector('h1').textContent.trim();
    };

    it('hosts the roster form in the frame with the page menu and a way back', async () => {
      newFrame(['manage_agents', 'view_device_fleet', 'manage_device_fleet']);
      history.replaceState({}, '', '/console/devices?tab=roster');
      setup();
      const view = await mount();
      await waitUntil(() => view.shadowRoot.querySelector('#roster-file'));
      expect(view.shadowRoot.querySelector('view-header')).to.equal(null);
      expect(view.shadowRoot.querySelector('.section-nav')).to.equal(null);
      expect(await heading(view)).to.equal('Roster');
      const more = [
        ...frame(view).shadowRoot.querySelectorAll('details.more a'),
      ].map((a: any) => a.textContent.trim());
      expect(more).to.include('Coverage settings');
      expect(more).to.include('Map');
      expect(more).not.to.include('Roster');
      const back = view.shadowRoot.querySelector('a.back');
      expect(back.getAttribute('href')).to.equal('/console/devices');
      // Today's gate and form: replace stays disabled until confirmed.
      expect(
        view.shadowRoot.querySelector('#replace-roster').disabled
      ).to.equal(true);
      expect(api.callsTo('/api/v1/fleet/roster')).to.have.length(1);
      expect(api.callsTo('/api/v1/fleet/device-fleet')).to.have.length(0);
    });

    it('hosts coverage settings and focuses the rule and alert channels a finding linked', async () => {
      newFrame(['view_device_fleet', 'manage_device_fleet']);
      history.replaceState(
        {},
        '',
        '/console/devices?tab=settings#rule-discovered_not_onboarded-channels'
      );
      setup();
      const view = await mount();
      await waitUntil(() =>
        view.shadowRoot.querySelector('[data-rule="discovered_not_onboarded"]')
      );
      expect(await heading(view)).to.equal('Coverage settings');
      const channels = view.shadowRoot.getElementById(
        'rule-discovered_not_onboarded-channels'
      );
      await waitUntil(() => view.shadowRoot.activeElement === channels);
      expect(channels.getAttribute('aria-label')).to.equal('Alert channels');
      expect(
        view.shadowRoot.querySelector('form sl-button[type=submit]').textContent
      ).to.contain('Save alert settings');
    });

    it('keeps the settings gate: without fleet management it shows the list', async () => {
      newFrame(['view_device_fleet']);
      history.replaceState({}, '', '/console/devices?tab=settings');
      setup(true, ['view_device_fleet']);
      const view = await mount();
      expect(view.shadowRoot.querySelector('form [data-rule]')).to.equal(null);
      expect(api.callsTo('/api/v1/fleet/settings')).to.have.length(0);
      expect(view.shadowRoot.querySelector('device-coverage')).to.exist;
    });

    it('hosts the map in the frame and keeps Classic on classic=1 and with the switch off', async () => {
      newFrame(['view_device_fleet']);
      history.replaceState({}, '', '/console/devices?view=canvas');
      api = mockApi({
        capabilities: ['fleet_coverage'],
        profile: { permissions: ['view_device_fleet'] },
        routes: [{ path: '/api/v1/fleet/map', body: sampleFleetMap() }],
      });
      const view = await mount();
      await waitUntil(() => view.shadowRoot.querySelector('fleet-map'));
      expect(await heading(view)).to.equal('Map');
      expect(view.shadowRoot.querySelector('.view-switch')).to.equal(null);
      expect(view.shadowRoot.querySelector('.map-content fleet-map')).to.exist;
      api.restore();
      invalidateApiCaches();

      history.replaceState({}, '', '/console/devices?tab=roster&classic=1');
      setup();
      const classic = await mount();
      await waitUntil(() => classic.shadowRoot.querySelector('#roster-file'));
      expect(classic.shadowRoot.querySelector('view-header')).to.exist;
      expect(
        classic.shadowRoot.querySelector('console-route-skeleton')
      ).to.equal(null);
      // Moving between classic sections stays in Classic.
      const nav = [
        ...classic.shadowRoot.querySelectorAll('.section-nav a'),
      ] as HTMLAnchorElement[];
      expect(
        nav.find((a) => a.textContent!.trim() === 'Alert settings')!.search
      ).to.contain('classic=1');
      api.restore();
      invalidateApiCaches();

      setNewConsoleForTest(false);
      history.replaceState({}, '', '/console/settings/device-fleet?tab=roster');
      setup();
      const off = await mount();
      await waitUntil(() => off.shadowRoot.querySelector('#roster-file'));
      expect(off.shadowRoot.querySelector('view-header')).to.exist;
      expect(off.shadowRoot.querySelector('console-route-skeleton')).to.equal(
        null
      );
    });

    it('writes no list filters into the entry Back returns to while the router enters', async () => {
      // A link from the rebuilt list to the Last seen list: the router runs
      // the guard before it writes the new entry.
      newFrame(['view_device_fleet']);
      history.replaceState({}, '', '/console/devices?runner=online');
      setup(true, ['view_device_fleet']);
      const view = await mount();
      view.onBeforeEnter({
        search: '?sort=last_seen&desc=1&runner=online',
      });
      await view.updateComplete;
      await waitUntil(() => !view.loading);
      await view.updateComplete;
      expect(location.search).to.equal('?runner=online');
      history.pushState(
        {},
        '',
        '/console/devices?sort=last_seen&desc=1&runner=online'
      );
      view.onAfterEnter();
      // In-page changes still keep the address.
      await waitUntil(
        () => view.shadowRoot.querySelector('#sort-filter'),
        view.shadowRoot.innerHTML.slice(0, 400)
      );
      const sort = view.shadowRoot.querySelector('#sort-filter');
      sort.value = 'last_seen:asc';
      sort.dispatchEvent(new Event('change'));
      await view.updateComplete;
      const address = new URLSearchParams(location.search);
      expect(address.get('sort')).to.equal('last_seen');
      expect(address.has('desc')).to.equal(false);
      history.back();
      await new Promise((resolve) =>
        window.addEventListener('popstate', resolve, { once: true })
      );
      expect(location.search).to.equal('?runner=online');
    });

    for (const sort of ['report', '-report']) {
      it(`keeps a cold sort=${sort} for the rebuilt list`, async () => {
        newFrame(['view_agents', 'view_device_fleet']);
        history.replaceState({}, '', `/console/devices?sort=${sort}`);
        setup(true, ['view_agents', 'view_device_fleet']);
        const view = await fixture<any>(
          html`<device-fleet-view></device-fleet-view>`
        );
        await waitUntil(() => view.shadowRoot.querySelector('device-coverage'));
        await view.updateComplete;
        await new Promise((resolve) => setTimeout(resolve, 50));
        expect(new URLSearchParams(location.search).get('sort')).to.equal(sort);
      });
    }

    it('opens the Map with the list filters and returns to the same list', async () => {
      newFrame(['view_device_fleet']);
      history.replaceState(
        {},
        '',
        '/console/devices?view=canvas&state=missing&sort=-report&runner=idle'
      );
      api = mockApi({
        capabilities: ['fleet_coverage'],
        profile: { permissions: ['view_device_fleet'] },
        routes: [{ path: '/api/v1/fleet/map', body: sampleFleetMap() }],
      });
      const view = await mount();
      await waitUntil(() => view.shadowRoot.querySelector('fleet-map'));
      expect(await heading(view)).to.equal('Map');
      expect(
        view.shadowRoot.querySelector('a.back').getAttribute('href')
      ).to.equal('/console/devices?state=missing&sort=-report&runner=idle');
      // The map's own address keeps the list sort it does not use.
      expect(new URLSearchParams(location.search).get('sort')).to.equal(
        '-report'
      );
      expect(api.callsTo('/api/v1/fleet/map')).to.have.length(1);
    });

    it('hosts the Last seen list in the frame with a sort control at every width', async () => {
      newFrame(['view_device_fleet']);
      history.replaceState(
        {},
        '',
        '/console/devices?sort=last_seen&desc=1&runner=online&attention=offline'
      );
      setup(true, ['view_device_fleet']);
      await setViewport({ width: 390, height: 844 });
      try {
        (document.activeElement as HTMLElement | null)?.blur();
        const view = await mount();
        expect(await heading(view)).to.equal('Last seen');
        // Entered from a link, focus fell to the page: the heading takes it.
        const h1 = frame(view).shadowRoot.querySelector('h1');
        await waitUntil(() => frame(view).shadowRoot.activeElement === h1);
        expect(view.shadowRoot.querySelector('view-header')).to.equal(null);
        const sort = view.shadowRoot.querySelector('#sort-filter');
        expect(sort.value).to.equal('last_seen:desc');
        expect(sort.getBoundingClientRect().width).to.be.greaterThan(0);
        const back = view.shadowRoot.querySelector('a.back');
        expect(back.textContent.trim()).to.equal('← Devices');
        const target = new URLSearchParams(back.search);
        expect(target.get('runner')).to.equal('online');
        expect(target.get('attention')).to.equal('offline');
        expect(target.has('sort')).to.equal(false);
        expect(view.shadowRoot.querySelector('[data-testid=fleet-limits]')).to
          .exist;
      } finally {
        await setViewport({ width: 1280, height: 900 });
      }
    });

    for (const choice of [
      'device:asc',
      'device:desc',
      'last_seen:desc',
      'last_seen:asc',
    ]) {
      it(`keeps the Last seen list sorted ${choice} across reload, pin and a device`, async () => {
        newFrame(['view_device_fleet']);
        history.replaceState(
          {},
          '',
          '/console/devices?sort=last_seen&desc=1&runner=online'
        );
        setup(true, ['view_device_fleet']);
        const view = await mount();
        await waitUntil(() => view.shadowRoot.querySelector('#sort-filter'));
        const sort = view.shadowRoot.querySelector('#sort-filter');
        sort.value = choice;
        sort.dispatchEvent(new Event('change'));
        await view.updateComplete;
        const address = location.search;
        expect(new URLSearchParams(address).get('runner')).to.equal('online');
        // Reload, Back and Forward read this address again.
        expect(devicesSection(address), address).to.equal('last_seen');
        const reloaded = document.createElement('device-fleet-view') as any;
        reloaded.routeSearch = address;
        expect(reloaded.coverageList, address).to.equal(false);
        reloaded.restoreList(address);
        expect(
          `${reloaded.sortKey}:${reloaded.sortDescending ? 'desc' : 'asc'}`
        ).to.equal(choice);
        // A pin of this view opens the same list.
        const pin = view.shadowRoot.querySelector('pin-view')?.pin;
        expect(pin, 'pin').to.exist;
        const pinned = new URL(pin.href, location.origin).search;
        expect(devicesSection(pinned), pinned).to.equal('last_seen');
        reloaded.restoreList(pinned);
        expect(
          `${reloaded.sortKey}:${reloaded.sortDescending ? 'desc' : 'asc'}`
        ).to.equal(choice);
        // A device opened from it returns to it, sorted the same way.
        reloaded.routeSearch = address + '&device=runner%3Aexample-1';
        const [back, label] = reloaded.sectionBack('fleet_device');
        expect(label).to.equal('← Last seen');
        const returned = new URL(back, location.origin).search;
        expect(devicesSection(returned), returned).to.equal('last_seen');
      });
    }

    it("keeps today's address for a device sort in Classic and with the switch off", () => {
      for (const [on, search] of [
        [true, '?sort=last_seen&desc=1&classic=1'],
        [false, '?sort=last_seen&desc=1'],
      ] as const) {
        newFrame(['view_device_fleet']);
        setNewConsoleForTest(on);
        const view = document.createElement('device-fleet-view') as any;
        view.routeSearch = search;
        view.restoreList(search);
        view.sortKey = 'device';
        view.sortDescending = false;
        const next = new URL(view.listHref(), location.origin).searchParams;
        expect(next.has('list'), search).to.equal(false);
        expect(next.has('sort'), search).to.equal(false);
      }
    });

    it('keeps a legacy device sort on the rebuilt list', () => {
      for (const legacy of [
        '?sort=device',
        '?sort=device&desc=1',
        '?sort=device&desc=1&view=list',
      ])
        expect(devicesSection(legacy), legacy).to.equal(null);
      expect(devicesSection('?list=last_seen&sort=device&classic=1')).to.equal(
        null
      );
    });

    it('hosts a fleet device in the frame, named, with Back to Last seen and focus on its name', async () => {
      newFrame(['view_device_fleet']);
      history.replaceState(
        {},
        '',
        '/console/devices?device=runner%3Aexample-1&sort=last_seen&desc=1&view=list'
      );
      setup(true, ['view_device_fleet']);
      (document.activeElement as HTMLElement | null)?.blur();
      const view = await mount();
      expect(await heading(view)).to.equal('example-workstation');
      const back = view.shadowRoot.querySelector('a.back');
      expect(back.textContent.trim()).to.equal('← Last seen');
      expect(new URLSearchParams(back.search).get('sort')).to.equal(
        'last_seen'
      );
      expect(new URLSearchParams(back.search).has('device')).to.equal(false);
      const h1 = frame(view).shadowRoot.querySelector('h1');
      await waitUntil(() => frame(view).shadowRoot.activeElement === h1);
      expect(view.shadowRoot.querySelector('[data-testid=device-runners]')).to
        .exist;
      expect(api.callsTo('/api/v1/fleet/device-fleet/detail')).to.have.length(
        1
      );
    });

    it('opens a classic finding link on the device Findings tab, not the fleet detail', async () => {
      newFrame(['view_device_fleet']);
      const fp = 'a'.repeat(64);
      history.replaceState(
        {},
        '',
        `/console/settings/device-fleet?device=fp%3A${fp}&finding=finding-1`
      );
      setup(true, ['view_device_fleet']);
      const pop = sinon.spy();
      window.addEventListener('popstate', pop);
      try {
        const view = await fixture<any>(
          html`<device-fleet-view></device-fleet-view>`
        );
        await view.updateComplete;
        expect(location.pathname + location.search).to.equal(
          `/console/devices/${fp}?tab=findings&finding=finding-1`
        );
        expect(pop.called).to.equal(true);
        expect(api.callsTo('/api/v1/fleet/device-fleet/detail')).to.have.length(
          0
        );
      } finally {
        window.removeEventListener('popstate', pop);
      }
    });
  });
});
