import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import type {
  DeviceFleetDevice,
  FleetFinding,
} from '../../../device-fleet-api';
import { fleetExtensionFindings } from '../../../test-helpers/fleet-extension-findings';
import {
  NO_DEVICE,
  buildRegister,
  filterRows,
  registerCsv,
  CSV_COLUMNS,
  agentDecisionRow,
  agentItem,
  extensionDecisionRow,
  extensionItem,
  filterItems,
  itemsCsv,
  exportPartialNote,
  sortItems,
  type ComplianceItem,
} from '../../../compliance-api';
import sinon from 'sinon';
import {
  ROWS_SHOWN,
  agentUpdate,
  reportedNotAttested,
  reporterLabel,
  type ComplianceDeps,
} from './compliance-view';
import './compliance-view';
import type { ComplianceView } from './compliance-view';

const KEY_A = 'fp:' + 'a'.repeat(64);
const KEY_B = 'fp:' + 'b'.repeat(64);
const KEY_C = 'fp:' + 'c'.repeat(64);

function device(
  key: string,
  hostname: string,
  changes: Partial<DeviceFleetDevice> = {}
): DeviceFleetDevice {
  return {
    device_key: key,
    hostname,
    os: 'macos',
    runner_state: 'online',
    collection_state: 'fresh',
    inventory_state: 'fresh',
    roster_state: 'not_on_roster',
    verification: 'unverified',
    last_seen_at: '2026-11-28T10:00:00Z',
    agents_onboarded: 1,
    agents_not_onboarded: 0,
    users: [],
    runners: [],
    agents: [],
    sources: [],
    possible_same_machine_as: [],
    findings: [],
    ...changes,
  };
}

const DEVICES = [
  device(KEY_A, 'jane-laptop', {
    users: [{ id: 'user-1', label: 'Jane Doe', source: 'agent_owner' }],
  }),
  device(KEY_B, 'build-host', {
    collection_state: 'stale',
    agents_not_onboarded: 2,
  }),
  device(KEY_C, 'new-host', {
    collection_state: 'none',
    last_seen_at: null,
    agents_onboarded: 0,
  }),
];

const FINDINGS: FleetFinding[] = [
  { ...fleetExtensionFindings[0], opened_at: '2026-11-27T10:00:00Z' },
  { ...fleetExtensionFindings[1], opened_at: '2026-11-25T10:00:00Z' },
  {
    ...fleetExtensionFindings[2],
    id: 'f-b',
    device_key: KEY_B,
    opened_at: '2026-11-20T10:00:00Z',
    evidence: { ...fleetExtensionFindings[2].evidence, agent_kind: 'codex' },
  },
  {
    ...fleetExtensionFindings[0],
    id: 'f-resolved',
    state: 'resolved',
  },
];

describe('compliance register', () => {
  it('groups open findings per device, oldest first, with people and counts', () => {
    // protects=the register rows and summary; fails_when=resolved findings
    // count, rows sort newest first, or a device with no person is dropped;
    // no_claim=fixtures stand in for the fleet routes.
    const { rows, summary } = buildRegister({ items: DEVICES }, FINDINGS);
    expect(rows.map((r) => [r.device, r.person])).to.deep.equal([
      ['build-host', 'Unassigned'],
      ['jane-laptop', 'Jane Doe'],
    ]);
    expect(rows[1].since).to.equal('2026-11-25T10:00:00Z');
    expect(rows[1].extensions).to.deep.equal([
      'release-check (hook)',
      'review-helper (skill)',
    ]);
    expect(rows[1].reasons).to.deep.equal(['content_changed', 'unapproved']);
    expect(rows[1].decideHref).to.contain('finding=');
    expect(rows[0].agentKinds).to.deep.equal(['codex']);
    expect(summary).to.deep.equal({
      devicesReporting: 1,
      devicesStale: 1,
      devicesNeverReported: 1,
      agentsOnboarded: 2,
      agentsNotOnboarded: 2,
      openFindings: 3,
      findingsByReason: {
        unapproved: 1,
        content_changed: 1,
        version_outside_constraint: 1,
      },
    });
  });

  it('filters by person, device, agent and reason', () => {
    // protects=the four filters; fails_when=a filter leaves other rows in;
    // no_claim=none beyond protects.
    const { rows } = buildRegister({ items: DEVICES }, FINDINGS);
    expect(filterRows(rows, { person: 'Jane Doe' })).to.have.length(1);
    expect(filterRows(rows, { device: KEY_B })[0].device).to.equal(
      'build-host'
    );
    expect(filterRows(rows, { agent: 'codex' })).to.have.length(1);
    expect(filterRows(rows, { reason: 'unapproved' })[0].person).to.equal(
      'Jane Doe'
    );
    expect(filterRows(rows, { person: 'Jane Doe', agent: 'codex' })).to.be
      .empty;
    const orphan = buildRegister({ items: DEVICES }, [
      ...FINDINGS,
      { ...FINDINGS[0], id: 'f-none', device_key: null },
    ]).rows;
    expect(
      filterRows(orphan, { device: NO_DEVICE }).map((r) => r.device)
    ).to.deep.equal(['No device']);
  });

  it('reports a truncated fleet page instead of presenting it as complete', () => {
    // protects=truncation is carried to the page; fails_when=a partial fleet
    // reads as the whole register; no_claim=none beyond protects.
    const register = buildRegister(
      { items: DEVICES, total: 40, truncated: true },
      FINDINGS
    );
    expect(register.truncated).to.equal(true);
    expect(register.devicesShown).to.equal(3);
    expect(register.devicesTotal).to.equal(40);
  });

  it('writes a CSV with the as-of time, columns and neutralised formulas', () => {
    // protects=the export; fails_when=the timestamp or a column is missing or
    // a cell can run as a spreadsheet formula; no_claim=no browser download.
    const { rows } = buildRegister({ items: DEVICES }, FINDINGS);
    rows[0].person = '=HYPERLINK("x")';
    const csv = registerCsv(rows, new Date('2026-11-28T12:00:00Z'));
    const lines = csv.trim().split('\n');
    expect(lines[0]).to.equal(
      '# Compliance register as of 2026-11-28T12:00:00.000Z'
    );
    expect(lines[1]).to.equal(CSV_COLUMNS.join(','));
    expect(lines).to.have.length(2 + rows.length);
    expect(lines[2].startsWith(`"'=HYPERLINK(""x"")"`)).to.equal(true);
  });
});

const AGG = (
  id: string,
  state: string,
  devices: number,
  extra: Record<string, unknown> = {}
) => ({
  agent_kind: 'claude_code',
  extension_kind: 'skill' as const,
  extension_id: id,
  approval_state:
    state === 'unapproved' || state === 'approved' ? state : 'unknown',
  effective_state: state,
  device_count: devices,
  people_count: 2,
  versions: ['1.0.0'],
  source_kinds: [],
  first_seen_at: '2026-11-20T10:00:00Z',
  ...extra,
});

const PERSON = (n: number) => ({
  id: `00000000-0000-4000-8000-00000000000${n}`,
  name: `Person ${n}`,
  email: `person${n}@example.com`,
});
const DEVICE = (fp: string, extra: Record<string, unknown> = {}) => ({
  fingerprint: fp,
  name: null,
  name_source: null,
  label: null,
  hostname: null,
  os: 'darwin',
  os_version: '15.1',
  os_user: null,
  hardware_model: null,
  serial_number: null,
  cli_version: null,
  reported_at: null,
  people: [PERSON(1)],
  agents: [],
  extension_count: 1,
  first_seen_at: null,
  last_seen_at: null,
  runner_ids: [],
  ...extra,
});
const FPS = ['1', '2', '3', '4', '5'].map((c) => c.repeat(64));
const DIRECTORY = [
  DEVICE(FPS[0], {
    name: 'laptop-1.example.com',
    name_source: 'reported_hostname',
  }),
  DEVICE(FPS[1], {
    name: 'Design laptop',
    name_source: 'label',
    people: [PERSON(2)],
  }),
  DEVICE(FPS[2], { name: 'build-host.example.com' }),
  DEVICE(FPS[3], { name: 'laptop-4.example.com' }),
  DEVICE(FPS[4]),
];

const AGENT = (
  kind: string,
  verdict: string,
  extra: Record<string, unknown> = {}
) => ({
  agent_kind: kind,
  decision: null,
  verdict,
  device_count: 2,
  not_onboarded_count: 1,
  versions: [
    {
      version: '2.0.0',
      verdict,
      reason: verdict === 'approved' ? 'approved' : 'undecided',
      device_count: 2,
    },
  ],
  devices: [
    {
      device: 'a'.repeat(64),
      version: '2.0.0',
      verdict,
      reason: 'undecided',
      source: 'discovery',
      onboarded: false,
      candidate_id: 'cand-1',
      first_seen_at: '2026-11-20T10:00:00Z',
      last_seen_at: '2026-11-28T10:00:00Z',
    },
  ],
  devices_truncated: false,
  first_seen_at: '2026-11-20T10:00:00Z',
  last_seen_at: '2026-11-28T10:00:00Z',
  ...extra,
});

describe('compliance items', () => {
  it('maps extension states and agent verdicts to one vocabulary', () => {
    // protects=the three tabs; fails_when=content drift or an undecided
    // extension lands outside "Unreviewed or unverified"; no_claim=server states.
    expect(extensionItem(AGG('a', 'unknown', 1)).verdict).to.equal(
      'needs_decision'
    );
    expect(extensionItem(AGG('a', 'content_changed', 1)).verdict).to.equal(
      'needs_decision'
    );
    expect(extensionItem(AGG('a', 'unapproved', 1)).verdict).to.equal(
      'not_allowed'
    );
    expect(extensionItem(AGG('a', 'approved', 1)).verdict).to.equal('approved');
    const agent = agentItem(AGENT('cursor', 'needs_decision') as never);
    expect(agent.name).to.equal('Cursor');
    expect(agent.context).to.equal('Agent type · 1 not onboarded');
  });

  it('filters, sorts and exports items as CSV', () => {
    // protects=search, sort and the auditor export; fails_when=sorting is
    // lexical or the CSV loses a column; no_claim=server-side search.
    const items: ComplianceItem[] = [
      extensionItem(AGG('alpha', 'unknown', 2)),
      extensionItem(AGG('beta', 'unknown', 9)),
      agentItem(AGENT('cursor', 'needs_decision') as never),
    ];
    expect(sortItems(items, 'devices').map((i) => i.name)).to.deep.equal([
      'beta',
      'alpha',
      'Cursor',
    ]);
    expect(filterItems(items, { q: 'BET' }).map((i) => i.name)).to.deep.equal([
      'beta',
    ]);
    expect(filterItems(items, { type: 'agent' })).to.have.length(1);
    const csv = itemsCsv(items, new Date('2026-12-01T00:00:00Z'))
      .trim()
      .split('\n');
    expect(csv[0]).to.contain('2026-12-01');
    expect(csv[2]).to.contain(
      'Unreviewed or unverified,Nobody decided,extension,alpha'
    );
  });

  it('marks the CSV partial when device names did not load', () => {
    // protects=an honest export; fails_when=short ids stand in for names
    // without a note; no_claim=which devices were missed.
    expect(exportPartialNote(4, 'complete', 'complete')).to.equal(undefined);
    expect(exportPartialNote(4, 'complete', 'failed')).to.contain(
      'device names did not load'
    );
    expect(exportPartialNote(4, 'more', 'truncated')).to.equal(
      '4 rows; more rows exist that were not read; only some devices are ' +
        'named; others show short device ids'
    );
  });

  it('names devices, people and enrolled agents in the CSV', () => {
    // protects=an export a reviewer can act on; fails_when=the CSV reduces
    // the person and device to a count of 1; no_claim=names past the sample.
    const items = [extensionItem(AGG('alpha', 'unapproved', 3))];
    const csv = itemsCsv(
      items,
      new Date('2026-12-01T00:00:00Z'),
      undefined,
      () => ({
        devices: ['build-host.example.com'],
        people: ['Jane Doe'],
        agents: ['Example reviewer (reviewer)'],
      })
    )
      .trim()
      .split('\n');
    expect(csv[1].split(',').slice(-3)).to.deep.equal([
      'device_names',
      'people_names',
      'enrolled_agents',
    ]);
    expect(csv[2]).to.contain(
      'build-host.example.com; 2 more,Jane Doe; 1 more,Example reviewer (reviewer)'
    );
  });

  it('keeps the complete pinned release in type history and exports', () => {
    const row = agentDecisionRow({
      id: '1',
      created_at: '2026-01-01T00:00:00Z',
      agent_kind: 'claude_code',
      previous_state: null,
      new_state: 'approved',
      exact_version: '2.0-beta',
      min_version: null,
      blocked_versions: [],
      note: null,
      decided_by: null,
    });
    expect(row.change).to.equal('Set to Approved (pinned to 2.0-beta)');
  });

  it('describes agent decisions with their version rules', () => {
    // protects=the audit trail wording; fails_when=a version rule is dropped
    // from history; no_claim=none.
    const row = agentDecisionRow({
      id: '1',
      created_at: '2026-11-28T09:00:00Z',
      agent_kind: 'claude_code',
      previous_state: null,
      new_state: 'approved',
      min_version: '2.0',
      blocked_versions: ['2.0.9'],
      note: null,
      decided_by: 'Jane Doe',
    });
    expect(row.change).to.equal('Set to Approved (minimum 2.0, blocked 2.0.9)');
    expect(row.subject).to.equal('Claude Code');
  });

  it('names the content scope of an extension approval in history', () => {
    // protects=Compliance history tells any version from pinned content;
    // fails_when=an any-version approval reads as a plain approval;
    // no_claim=none.
    const event = {
      id: '1',
      created_at: '2026-12-03T09:00:00Z',
      agent_kind: 'claude_code',
      extension_kind: 'skill',
      extension_id: 'release-notes',
      action: 'state_changed' as const,
      previous_state: 'unapproved',
      new_state: 'approved',
      content_hash: null,
      note: 'Maintained here',
      decided_by_user_id: null,
      decided_by: 'Jane Doe',
    };
    expect(
      extensionDecisionRow({ ...event, content_scope: 'any' }).change
    ).to.equal('Not allowed → Approved (any version)');
    expect(
      extensionDecisionRow({ ...event, content_scope: 'exact' }).change
    ).to.equal('Not allowed → Approved (this content)');
    expect(extensionDecisionRow(event).change).to.equal(
      'Not allowed → Approved'
    );
  });

  it('names any-version approvals in the row and the CSV', () => {
    // protects=any version is distinct wherever the decision appears;
    // fails_when=it reads plain Approved; no_claim=none.
    const any = extensionItem(
      AGG('trusted', 'approved', 1, { approval_mode: 'any_version' })
    );
    const legacy = extensionItem(
      AGG('old', 'approved', 1, { approval_mode: 'legacy_any_version' })
    );
    const pinned = extensionItem(
      AGG('kit', 'approved', 1, { approval_mode: 'pinned' })
    );
    expect([any.verdict, any.reason]).to.deep.equal([
      'approved',
      'any_version',
    ]);
    expect(legacy.reason).to.equal('legacy_any_version');
    expect(pinned.reason).to.equal('approved');
    const csv = itemsCsv([any, legacy], new Date('2026-12-03T00:00:00Z'));
    expect(csv).to.contain('Any version');
    expect(csv).to.contain('Approved (any version, from before pinning)');
  });

  it('keeps version rules only when an agent type stays approved', () => {
    // protects=quick decisions; fails_when=approving from the table wipes a
    // minimum version, or "not allowed" keeps stale rules; no_claim=none.
    const decision = {
      agent_kind: 'cursor',
      approval_state: 'approved' as const,
      min_version: '1.7',
      blocked_versions: ['1.7.0'],
      note: 'ok',
      decided_by_user_id: null,
      decided_at: null,
    };
    expect(agentUpdate({ decision }, 'approved').min_version).to.equal('1.7');
    expect(agentUpdate({ decision }, 'unapproved')).to.deep.equal({
      approval_state: 'unapproved',
      min_version: null,
      blocked_versions: [],
      note: 'ok',
    });
  });
});

describe('Compliance view', () => {
  afterEach(() =>
    window.history.replaceState(null, '', window.location.pathname)
  );
  function deps(overrides: Partial<ComplianceDeps> = {}) {
    const extensions = sinon.spy(async (state: string) => ({
      items:
        state === 'unknown'
          ? Array.from({ length: 30 }, (_, i) =>
              AGG(`ext-${i}`, 'unknown', i + 1)
            )
          : state === 'unapproved'
            ? [AGG('blocked-skill', 'unapproved', 4)]
            : [],
      next_cursor: null,
    }));
    const value: ComplianceDeps = {
      access: async () => ({ view: true, manage: true }),
      team: async () => false,
      extensions,
      extensionDevices: async () => ({
        items: [
          {
            ...AGG('ext-29', 'unknown', 1),
            fingerprint: 'f'.repeat(64),
            version: '1.0.0',
            scope: 'user',
            last_seen_at: '2026-11-28T10:00:00Z',
          } as never,
        ],
        next_cursor: null,
      }),
      agents: async () =>
        ({
          items: [
            AGENT('cursor', 'needs_decision', { device_count: 100 }),
            AGENT('codex_cli', 'approved'),
          ],
          counts: { needs_decision: 1, approved: 1, not_allowed: 0 },
          versions_visible: true,
        }) as never,
      directory: async () => ({ items: DIRECTORY, versions_visible: true }),
      counts: async () => ({
        approved: 10,
        unapproved: 1,
        unknown: 30,
        total: 41,
      }),
      decisions: async () => [],
      enforcement: async () => null,
      fleetSummary: async () => null,
      setExtensions: sinon.stub().resolves(),
      currentHashes: sinon.stub().resolves(['sha256:' + '1'.repeat(64)]),
      askApprove: sinon
        .stub()
        .resolves({ scope: 'exact', note: null, keepExistingPins: false }),
      setAgent: sinon.stub().resolves({}),
      ignoreCandidate: sinon.stub().resolves({}),
      confirm: sinon.stub().resolves(true),
      extensionMode: async () => 'warn',
      ...overrides,
    };
    return value;
  }

  async function render(d: ComplianceDeps): Promise<ComplianceView> {
    const el = await fixture<ComplianceView>(
      html`<compliance-view .deps=${d}></compliance-view>`
    );
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="inventory"]'),
      'inventory renders'
    );
    return el;
  }

  const rows = (el: ComplianceView) =>
    [
      ...el.shadowRoot!.querySelectorAll(
        '[data-testid="inventory"] tbody tr[data-item]'
      ),
    ].map((r) => r.getAttribute('data-item'));

  it('shows the Loaded column and telemetry-only rows when evidence exists (#2869)', async () => {
    // protects=with telemetry evidence the table gains a Loaded column
    // ("N seats, ...", "Not in the last 90 days") and a telemetry-only row
    // says "Seen in telemetry" instead of devices, with withheld names shown
    // as "Name withheld"; fails_when=the column or label is missing, or a
    // telemetry-only row claims devices; no_claim=server seat counts.
    const recent = new Date(Date.now() - 2 * 86400000).toISOString();
    const d = deps({
      extensions: sinon.spy(async (state: string) => ({
        items:
          state === 'unknown'
            ? [
                AGG('used-skill', 'unknown', 2, {
                  loaded: { seats: 4, last_loaded_at: recent },
                }),
                AGG('idle-skill', 'unknown', 1, {
                  loaded: { seats: 0, last_loaded_at: null },
                }),
                AGG('example-docs', 'unknown', 0, {
                  extension_kind: 'mcp_server',
                  evidence_only: true,
                  loaded: { seats: 1, last_loaded_at: recent },
                }),
                AGG('redacted', 'unknown', 0, {
                  evidence_only: true,
                  loaded: { seats: 2, last_loaded_at: recent },
                }),
              ]
            : [],
        next_cursor: null,
      })) as never,
    });
    const el = await render(d);
    const root = el.shadowRoot!;
    const head = root.querySelector('[data-testid="inventory"] thead')!;
    expect(head.textContent).to.contain('Loaded');
    const cell = (id: string, col: string) =>
      root
        .querySelector(
          `tr[data-item="ext:claude_code/${id}"] [data-col="${col}"]`
        )!
        .textContent!.replace(/\s+/g, ' ')
        .trim();
    expect(cell('skill/used-skill', 'loaded')).to.equal('4 seats, 2d ago');
    expect(cell('skill/idle-skill', 'loaded')).to.equal(
      'Not in the last 90 days'
    );
    expect(cell('mcp_server/example-docs', 'devices')).to.contain(
      'Seen in telemetry'
    );
    expect(cell('skill/used-skill', 'devices')).not.to.contain('telemetry');
    const withheld = root.querySelector(
      'tr[data-item="ext:claude_code/skill/redacted"] .item-link'
    )!;
    expect(withheld.textContent!.trim()).to.equal('Name withheld');
  });

  it('has no Loaded column without telemetry evidence (#2869)', async () => {
    // protects=accounts that send no telemetry see the table unchanged;
    // fails_when=an empty Loaded column appears; no_claim=none beyond
    // protects.
    const el = await render(deps());
    const head = el.shadowRoot!.querySelector(
      '[data-testid="inventory"] thead'
    )!;
    expect(head.textContent).not.to.contain('Loaded');
    expect(el.shadowRoot!.querySelector('[data-col="loaded"]')).to.equal(null);
  });

  it('offers subagents as an extension kind and asks the server for them', async () => {
    // protects=custom subagent definitions are filterable like other kinds;
    // fails_when=the kind is missing from the filter or confused with agent
    // types; no_claim=the server's own filtering.
    const d = deps();
    const el = await render(d);
    const kind = el.shadowRoot!.querySelector<HTMLElement>(
      'sl-select[data-filter="kind"]'
    )!;
    const options = [...kind.querySelectorAll('sl-option')].map((o) => [
      o.getAttribute('value'),
      o.textContent?.trim(),
    ]);
    expect(options).to.deep.include(['subagent', 'Subagents']);
    expect(options).to.deep.include(['agent', 'Agent types']);
    (kind as unknown as { value: string }).value = 'subagent';
    kind.dispatchEvent(new Event('sl-change'));
    const extensions = d.extensions as sinon.SinonSpy;
    await waitUntil(() =>
      extensions
        .getCalls()
        .some((call) => call.args[1]?.extension_kind === 'subagent')
    );
  });

  it('names the reporter that actually sent the reports', () => {
    // protects=the subtitle credits the Claude Code plugin for its own
    // reports; fails_when=every report is credited to the Preloop CLI;
    // no_claim=per-device reporter labels.
    expect(reporterLabel(['cli'])).to.equal('the Preloop CLI');
    expect(reporterLabel(['claude_code_plugin'])).to.equal(
      'the Claude Code plugin'
    );
    expect(reporterLabel(['claude_code_plugin', 'cli'])).to.equal(
      'the Preloop CLI or the Claude Code plugin'
    );
    expect(reporterLabel([])).to.equal(
      'the Preloop CLI or the Claude Code plugin'
    );
  });

  it('credits plugin-only reports to the Claude Code plugin in the subtitle', async () => {
    // protects=the header reads the report_sources the server sends;
    // fails_when=the subtitle still says "the Preloop CLI" for plugin
    // reports; no_claim=older servers without report_sources.
    const el = await render(
      deps({
        agents: async () =>
          ({
            items: [AGENT('claude_code', 'needs_decision')],
            counts: { needs_decision: 1, approved: 0, not_allowed: 0 },
            versions_visible: true,
            report_sources: ['claude_code_plugin'],
          }) as never,
      })
    );
    const text = el.shadowRoot!.querySelector(
      '[data-testid="honesty"]'
    )!.textContent!;
    expect(text).to.contain('the Claude Code plugin on each device reported');
    expect(text).not.to.contain('Preloop CLI');
  });

  it('fits the inventory table, First seen included, in the page column with navigation open', async () => {
    // protects=at 1440px with the side navigation open (~1125px column)
    // First seen and the row actions stay inside the table box;
    // fails_when=the last column ends past the scroll container's edge or
    // the First seen header wraps; no_claim=narrower columns, where the
    // container scrolls.
    const recent = new Date(Date.now() - 86400000).toISOString();
    const long = (n: number) => `workstation-${n}.example.com`;
    const d = deps({
      extensions: sinon.spy(async (state: string) => ({
        items:
          state === 'unknown'
            ? [0, 1, 2].map((i) =>
                AGG(`example-connector-${i}`, 'unknown', 3, {
                  extension_kind: 'mcp_server',
                  details: { name: `Example documentation search ${i}` },
                  device_refs: FPS.slice(0, 3),
                  person_ids: [PERSON(1).id, PERSON(2).id],
                  loaded: { seats: 3, last_loaded_at: recent },
                })
              )
            : [],
        next_cursor: null,
      })),
      directory: async () => ({
        items: FPS.slice(0, 5).map((fp, i) =>
          DEVICE(fp, { name: long(i + 1), name_source: 'reported_hostname' })
        ),
        versions_visible: true,
      }),
    });
    // Shoelace's theme sizes the buttons and cells as the console does.
    const theme = document.createElement('link');
    theme.rel = 'stylesheet';
    theme.href = '/node_modules/@shoelace-style/shoelace/dist/themes/light.css';
    const loaded = new Promise((done) => (theme.onload = done));
    document.head.append(theme);
    document.documentElement.classList.add('sl-theme-light');
    await loaded;
    try {
      const wrap = await fixture<HTMLElement>(
        html`<div style="width: 1125px">
          <compliance-view .deps=${d}></compliance-view>
        </div>`
      );
      const el = wrap.querySelector('compliance-view') as ComplianceView;
      await waitUntil(
        () => el.shadowRoot?.querySelector('[data-testid="inventory"] td'),
        'inventory renders'
      );
      const scroll = el.shadowRoot!.querySelector(
        '.inventory-scroll'
      ) as HTMLElement;
      const headers = [...scroll.querySelectorAll('thead th')];
      const firstSeen = headers.find(
        (th) => th.textContent!.trim() === 'First seen'
      )!;
      const name = headers.find((th) => th.textContent!.trim() === 'Name')!;
      expect(firstSeen.getBoundingClientRect().height).to.be.at.most(
        name.getBoundingClientRect().height
      );
      const last = headers[headers.length - 1].getBoundingClientRect();
      expect(last.right).to.be.at.most(
        scroll.getBoundingClientRect().right + 1
      );
    } finally {
      theme.remove();
      document.documentElement.classList.remove('sl-theme-light');
    }
  });

  it('restores list controls and exposes changed hashes beside verdicts', async () => {
    // protects=review context; fails_when=filter state or hash evidence is lost; no_claim=content reads.
    history.replaceState(
      { complianceQuery: 'sample' },
      '',
      '?kind=skill&sort=name'
    );
    const el = await render(
      deps({
        extensions: async (state: string) => ({
          items:
            state === 'content_changed'
              ? [
                  AGG('sample', state, 2, {
                    content_hashes: [
                      {
                        content_hash: 'sha256:current',
                        device_count: 2,
                        pinned: false,
                      },
                    ],
                  }),
                ]
              : [],
          next_cursor: null,
        }),
      })
    );
    const root = el.shadowRoot!;
    expect(
      root.querySelector('[data-testid="inventory"] tbody')!.textContent
    ).to.contain('current');
    expect(root.querySelector('.item-link')!.getAttribute('href')).to.contain(
      '?kind=skill&sort=name'
    );
    const search = root.querySelector<HTMLInputElement>(
      '[data-testid="search"]'
    )!;
    expect(search.value).to.equal('sample');
    search.value = '';
    search.dispatchEvent(new Event('sl-input'));
    expect(location.search).to.equal('?kind=skill&sort=name');
    expect(history.state.complianceQuery).to.equal(undefined);
  });

  it('lists one row per item, undecided first, with counts and a page limit', async () => {
    // protects=the owner's complaint (one row per device); fails_when=items
    // repeat per device, undecided extensions are hidden or the table draws
    // every row at once; no_claim=visual layout.
    const el = await render(deps());
    const shadow = el.shadowRoot!;
    expect(
      shadow.querySelector('[data-testid="honesty"]')!.textContent
    ).to.contain(reportedNotAttested());
    const keys = rows(el);
    expect(keys).to.have.length(ROWS_SHOWN);
    expect(keys[0]).to.equal('agent:cursor');
    expect(keys[1]).to.equal('ext:claude_code/skill/ext-29');
    expect(
      shadow
        .querySelector('[data-testid="row-count"]')!
        .textContent!.replace(/\s+/g, ' ')
    ).to.contain('31 items');
    expect(
      shadow.querySelector('[data-testid="stat-needs"]')!.textContent
    ).to.contain('31');
    (shadow.querySelector('[data-testid="load-more"]') as HTMLElement).click();
    await el.updateComplete;
    expect(rows(el)).to.have.length(31);
    expect(rows(el)).to.include('agent:cursor');
    expect(rows(el)).not.to.include('agent:codex_cli');
  });

  it('switches to the not allowed tab and asks the server for that state', async () => {
    // protects=the split between needs a decision and not allowed;
    // fails_when=the tab reuses the other tab's rows; no_claim=none.
    const d = deps();
    const el = await render(d);
    (
      el.shadowRoot!.querySelector(
        '[data-testid="stat-not-allowed"]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => rows(el)[0] === 'ext:claude_code/skill/blocked-skill'
    );
    expect((d.extensions as sinon.SinonSpy).calledWith('unapproved')).to.be
      .true;
  });

  it('drills down from an extension to the devices it is on', async () => {
    // protects=where an item runs; fails_when=opening a row loads nothing or
    // the wrong extension; no_claim=device naming.
    const el = await render(deps());
    const toggle = el.shadowRoot!.querySelector(
      'tr[data-item="ext:claude_code/skill/ext-29"] button.toggle'
    ) as HTMLButtonElement;
    toggle.click();
    await waitUntil(() => el.shadowRoot!.querySelector('tr.drill td.cell'));
    expect(toggle.getAttribute('aria-expanded')).to.equal('true');
    expect(el.shadowRoot!.querySelector('tr.drill')!.textContent).to.contain(
      'Device ffffffff'
    );
  });

  it('applies a bulk decision to extensions and agent types after confirming', async () => {
    // protects=bulk decisions; fails_when=a selection writes without a
    // confirmation or agent types are skipped; no_claim=server transaction.
    const d = deps();
    const el = await render(d);
    const shadow = el.shadowRoot!;
    (
      shadow.querySelector('[data-testid="select-all"]') as HTMLElement
    ).dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    (
      shadow.querySelector('[data-action="bulk-disallow"]') as HTMLElement
    ).click();
    await waitUntil(() => (d.setExtensions as sinon.SinonStub).called);
    expect((d.confirm as sinon.SinonStub).calledOnce).to.be.true;
    const [sent, state] = (d.setExtensions as sinon.SinonStub).firstCall.args;
    expect(state).to.equal('unapproved');
    expect(sent).to.have.length(ROWS_SHOWN - 1);
    await waitUntil(() => (d.setAgent as sinon.SinonStub).called);
    expect((d.setAgent as sinon.SinonStub).firstCall.args[0]).to.equal(
      'cursor'
    );
  });

  it('says what a changed version does under Warn when bulk approving', async () => {
    // protects=bulk approve states the mode's consequence; fails_when=it
    // promises review while Warn lets a changed version run; no_claim=none.
    const d = deps();
    const el = await render(d);
    const shadow = el.shadowRoot!;
    (
      shadow.querySelector('[data-testid="select-all"]') as HTMLElement
    ).dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    (
      shadow.querySelector('[data-action="bulk-approve"]') as HTMLElement
    ).click();
    await waitUntil(() => (d.confirm as sinon.SinonStub).called);
    const message = (d.confirm as sinon.SinonStub).firstCall.args[1];
    expect(message).to.contain(
      'set to Warn: a changed version still runs. You are notified; it is not stopped.'
    );
    expect(message).not.to.contain('will need review');
  });

  it('approves one extension through the approve dialog, pinning its content', async () => {
    // protects=D-1203-04 a on the Compliance page; fails_when=a single
    // approve skips the pin list or drops the any-version reason;
    // no_claim=the server pins, stubbed here.
    const d = deps({
      agents: async () =>
        ({
          items: [],
          counts: { needs_decision: 0, approved: 0, not_allowed: 0 },
          versions_visible: true,
        }) as never,
      askApprove: sinon.stub().resolves({
        scope: 'any',
        note: 'Vendor-signed',
        keepExistingPins: false,
      }),
    });
    const el = await render(d);
    (
      el.shadowRoot!.querySelector('[data-action="approve"]') as HTMLElement
    ).click();
    await waitUntil(() => (d.setExtensions as sinon.SinonStub).called);
    expect((d.confirm as sinon.SinonStub).called).to.be.false;
    const asked = (d.askApprove as sinon.SinonStub).firstCall.args[0];
    expect(asked.hashes).to.deep.equal(['sha256:' + '1'.repeat(64)]);
    const [rows, state, options] = (d.setExtensions as sinon.SinonStub)
      .firstCall.args;
    expect(rows).to.have.length(1);
    expect(state).to.equal('approved');
    expect(options).to.deep.equal({
      contentScope: 'any',
      keepExistingPins: false,
      note: 'Vendor-signed',
    });
  });

  it('filters approvals from before pinning and offers to pin them', async () => {
    // protects=the legacy filter and one-click pin; fails_when=the filter
    // does not reach the server or Pin current content pins nothing;
    // no_claim=none.
    const legacy = AGG('old-skill', 'approved', 2, {
      approval_mode: 'legacy_any_version',
    });
    const extensions = sinon.spy(
      async (state: string, filters: { approval_mode?: string }) => ({
        items: state === 'approved' && filters.approval_mode ? [legacy] : [],
        next_cursor: null,
      })
    );
    const d = deps({
      extensions,
      counts: async () => ({
        approved: 1,
        unapproved: 0,
        unknown: 0,
        total: 1,
        legacy_any_version: 1,
      }),
    });
    window.history.replaceState(null, '', '?tab=approved');
    const el = await render(d);
    const find = () =>
      el.shadowRoot!.querySelector<HTMLInputElement>(
        '[data-testid="legacy-filter"]'
      );
    await waitUntil(find);
    const box = find()!;
    expect(box.textContent).to.contain('Approved before pinning');
    box.checked = true;
    box.dispatchEvent(new Event('sl-change'));
    await waitUntil(() =>
      el.shadowRoot!.querySelector(
        'tr[data-item="ext:claude_code/skill/old-skill"]'
      )
    );
    expect(extensions.lastCall.args[1]).to.include({
      approval_mode: 'legacy_any_version',
    });
    const row = el.shadowRoot!.querySelector(
      'tr[data-item="ext:claude_code/skill/old-skill"]'
    )!;
    expect(row.textContent).to.contain(
      'Approved (any version, from before pinning)'
    );
    (row.querySelector('.pin-current') as HTMLElement).click();
    await waitUntil(() => (d.setExtensions as sinon.SinonStub).called);
    const [, state, options] = (d.setExtensions as sinon.SinonStub).firstCall
      .args;
    expect(state).to.equal('approved');
    expect(options).to.deep.equal({ contentScope: 'exact' });
    expect(
      (d.askApprove as sinon.SinonStub).firstCall.args[0].pinOnly
    ).to.equal(true);
  });

  it('writes nothing when a decision is cancelled', async () => {
    // protects=the confirmation; fails_when=Cancel still saves; no_claim=none.
    const d = deps({ confirm: sinon.stub().resolves(false) });
    const el = await render(d);
    (
      el.shadowRoot!.querySelector('[data-action="approve"]') as HTMLElement
    ).click();
    await waitUntil(() => (d.confirm as sinon.SinonStub).called);
    expect((d.setExtensions as sinon.SinonStub).called).to.be.false;
  });

  it('saves an agent type policy with a minimum and blocked versions', async () => {
    // protects=the agent type policy editor; fails_when=the version fields are
    // not sent or are sent unparsed; no_claim=server validation.
    const d = deps();
    const el = await render(d);
    const row = el.shadowRoot!.querySelector(
      '[data-testid="agent-policy"] tr[data-agent="cursor"]'
    )!;
    const select = row.querySelector(
      '[data-field="state"]'
    ) as HTMLSelectElement;
    select.value = 'approved';
    select.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    const min = row.querySelector('[data-field="min"]') as HTMLInputElement;
    min.value = '1.7';
    min.dispatchEvent(new Event('sl-input'));
    const blocked = row.querySelector(
      '[data-field="blocked"]'
    ) as HTMLInputElement;
    blocked.value = '1.7.0, 1.8.*';
    blocked.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    (row.querySelector('[data-action="save-policy"]') as HTMLElement).click();
    await waitUntil(() => (d.setAgent as sinon.SinonStub).called);
    expect((d.setAgent as sinon.SinonStub).firstCall.args).to.deep.equal([
      'cursor',
      {
        approval_state: 'approved',
        min_version: '1.7',
        blocked_versions: ['1.7.0', '1.8.*'],
        note: null,
      },
    ]);
  });

  it('shows rows without decision controls to a reader', async () => {
    // protects=permissions in the UI; fails_when=a viewer sees Approve or
    // checkboxes or an editable policy; no_claim=server enforcement.
    const el = await render(
      deps({ access: async () => ({ view: true, manage: false }) })
    );
    const shadow = el.shadowRoot!;
    expect(rows(el).length).to.be.greaterThan(0);
    expect(shadow.querySelector('[data-action]')).to.equal(null);
    expect(shadow.querySelector('sl-checkbox')).to.equal(null);
    expect(shadow.querySelector('[data-field="state"]')).to.equal(null);
  });

  it('shows the empty state of a tab without claiming compliance', async () => {
    // protects=empty states; fails_when=an empty tab says nothing or claims
    // the organisation is compliant; no_claim=none.
    const el = await fixture<ComplianceView>(
      html`<compliance-view
        .deps=${deps({
          extensions: async () => ({ items: [], next_cursor: null }),
          agents: async () =>
            ({ items: [], counts: {}, versions_visible: true }) as never,
        })}
      ></compliance-view>`
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="empty"]')
    );
    expect(
      el.shadowRoot!.querySelector('[data-testid="empty"]')!.textContent
    ).to.contain('No unreviewed, changed or unverified items.');
    expect(el.shadowRoot!.querySelector('[data-testid="no-agents"]')).to.exist;
  });

  it('shows how data gets here on an account where nothing was reported', async () => {
    // protects=first run for a lead who installed nothing; fails_when=the
    // page shows five zero counters and two empty tables, or hides the
    // policy settings; no_claim=that the CLI install itself works.
    const el = await fixture<ComplianceView>(
      html`<compliance-view
        .deps=${deps({
          extensions: async () => ({ items: [], next_cursor: null }),
          agents: async () =>
            ({ items: [], counts: {}, versions_visible: true }) as never,
          counts: async () => ({
            approved: 0,
            unapproved: 0,
            unknown: 0,
            total: 0,
          }),
        })}
      ></compliance-view>`
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="nothing-reported"]')
    );
    const shadow = el.shadowRoot!;
    const panel = shadow.querySelector('[data-testid="nothing-reported"]')!;
    expect(
      panel.querySelector('sl-copy-button')!.getAttribute('value')
    ).to.contain(
      `https://preloop.ai/install/cli | PRELOOP_URL='${window.location.origin}' sh`
    );
    expect(
      panel.querySelector('a[href="/console/settings/claude-organization"]')
    ).to.exist;
    expect(shadow.querySelector('.strip')).to.equal(null);
    expect(shadow.querySelector('[data-testid="no-agents"]')).to.equal(null);
    expect(shadow.querySelector('#decisions')).to.equal(null);
    expect(shadow.querySelector('compliance-policy-settings')).to.exist;
  });

  it('stacks row decisions in a shrink-to-fit cell', async () => {
    // protects=the actions column stays on screen at 1440 (the seeded
    // small-team stack pushed it past the table edge); fails_when=the two
    // buttons sit side by side or the cell takes a share of the width.
    // no_claim=layout at every width; the PR screenshots show 1440 and 390.
    const el = await render(deps());
    const cell = el.shadowRoot!.querySelector('td.row-actions')!;
    const actions = cell.querySelector('.actions')!;
    expect(getComputedStyle(actions).flexDirection).to.equal('column');
    expect(cell.querySelectorAll('sl-button').length).to.equal(2);
    expect(cell.getBoundingClientRect().width).to.be.lessThan(200);
  });

  it('counts each tab from the server split and keeps decided agent types without devices', async () => {
    // protects=badges match rows; fails_when=content-changed rows count as
    // approved or a decided type with no devices vanishes; no_claim=none.
    const el = await render(
      deps({
        counts: async () => ({
          approved: 10,
          unapproved: 1,
          unknown: 30,
          total: 41,
          verdicts: { needs_decision: 33, not_allowed: 1, approved: 9 },
        }),
        agents: async () =>
          ({
            items: [
              AGENT('cursor', 'needs_decision'),
              AGENT('opencode', 'approved', { device_count: 0, devices: [] }),
            ],
            counts: {},
            versions_visible: true,
          }) as never,
      })
    );
    const text = (id: string) =>
      el
        .shadowRoot!.querySelector(`[data-testid="${id}"] .stat-value`)!
        .textContent!.trim();
    expect(text('stat-needs')).to.equal('34');
    expect(text('stat-approved')).to.equal('10');
  });

  it('shows a load failure instead of an empty state', async () => {
    // protects=absence vs failure; fails_when=a failed request renders as "No
    // agents reported" or keeps the previous tab's rows; no_claim=none.
    let fail = false;
    const el = await render(
      deps({
        agents: async () => {
          throw new Error('boom');
        },
        decisions: async () => {
          throw new Error('boom');
        },
        extensions: async (state: string) => {
          if (fail) throw new Error('boom');
          return {
            items: state === 'unknown' ? [AGG('only', 'unknown', 1)] : [],
            next_cursor: null,
          };
        },
      })
    );
    const shadow = el.shadowRoot!;
    expect(shadow.querySelector('[data-testid="agents-error"]')).to.exist;
    expect(shadow.querySelector('[data-testid="no-agents"]')).to.equal(null);
    expect(shadow.querySelector('[data-testid="decisions-error"]')).to.exist;
    expect(shadow.querySelector('[data-testid="no-decisions"]')).to.equal(null);
    fail = true;
    (
      shadow.querySelector('[data-testid="stat-approved"]') as HTMLElement
    ).click();
    await waitUntil(() => shadow.querySelector('[data-testid="list-error"]'));
    expect(rows(el)).to.deep.equal([]);
  });

  it('selects and approves matching extensions beyond the first page', async () => {
    const d = deps({
      extensions: async (state: string, _filters: unknown, cursor?: string) => {
        if (state !== 'unknown') return { items: [], next_cursor: null };
        return cursor
          ? { items: [AGG('second', 'unknown', 1)], next_cursor: null }
          : { items: [AGG('first', 'unknown', 2)], next_cursor: 'c2' };
      },
    });
    const el = await render(d);
    const shadow = el.shadowRoot!;
    shadow
      .querySelector('[data-testid="select-all"]')!
      .dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    (
      shadow.querySelector('[data-testid="select-all-matching"]') as HTMLElement
    ).click();
    await waitUntil(() => rows(el).some((row) => row.includes('second')));
    (
      shadow.querySelector('[data-action="bulk-approve"]') as HTMLElement
    ).click();
    await waitUntil(() => (d.setExtensions as sinon.SinonStub).called);
    const [extensions] = (d.setExtensions as sinon.SinonStub).firstCall.args;
    expect(
      extensions.map((item: { extension_id: string }) => item.extension_id)
    ).to.have.members(['first', 'second']);
  });

  it('reads every page before exporting the tab', async () => {
    // protects=the auditor export; fails_when=the CSV silently holds only the
    // first page; no_claim=download mechanics.
    const calls: (string | undefined)[] = [];
    const d = deps({
      extensions: async (state: string, _f: unknown, cursor?: string) => {
        if (state !== 'unknown') return { items: [], next_cursor: null };
        calls.push(cursor);
        return cursor
          ? { items: [AGG('second', 'unknown', 1)], next_cursor: null }
          : { items: [AGG('first', 'unknown', 2)], next_cursor: 'c2' };
      },
    });
    const el = await render(d);
    const click = sinon.stub(HTMLAnchorElement.prototype, 'click');
    try {
      (
        el.shadowRoot!.querySelector(
          '[data-testid="export-csv"]'
        ) as HTMLElement
      ).click();
      await waitUntil(() => click.called);
    } finally {
      click.restore();
    }
    expect(calls).to.deep.equal([undefined, 'c2']);
  });

  it('says when the device count covers only the first fleet page', async () => {
    // protects=honest totals; fails_when=a truncated fleet page reads as the
    // account total; no_claim=fleet routes themselves.
    const el = await render(
      deps({
        team: async () => true,
        fleetSummary: async () => ({
          summary: {
            devicesReporting: 40,
            devicesStale: 0,
            devicesNeverReported: 0,
            agentsOnboarded: 0,
            agentsNotOnboarded: 0,
            openFindings: 0,
            findingsByReason: {},
          },
          truncated: true,
          devicesShown: 50,
          devicesTotal: 500,
        }),
      })
    );
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="stat-agents"]')!
        .textContent!.replace(/\s+/g, ' ')
    ).to.contain('40 reporting among the first 50 of 500 devices');
  });

  it('blocks the export after a failed load and marks a failed page as partial', async () => {
    // protects=no silently incomplete export; fails_when=a CSV is written
    // after a failed request without saying it is partial; no_claim=none.
    const failedAgents = await render(
      deps({
        agents: async () => {
          throw new Error('boom');
        },
      })
    );
    const button = failedAgents.shadowRoot!.querySelector(
      '[data-testid="export-csv"]'
    ) as HTMLButtonElement & { disabled: boolean };
    expect(button.disabled).to.be.true;

    const el = await render(
      deps({
        extensions: async (state: string, _f: unknown, cursor?: string) => {
          if (state !== 'unknown') return { items: [], next_cursor: null };
          if (cursor) throw new Error('boom');
          return { items: [AGG('first', 'unknown', 2)], next_cursor: 'c2' };
        },
      })
    );
    const blobs: Blob[] = [];
    const create = sinon
      .stub(URL, 'createObjectURL')
      .callsFake((blob: Blob | MediaSource) => {
        blobs.push(blob as Blob);
        return 'blob:test';
      });
    const click = sinon.stub(HTMLAnchorElement.prototype, 'click');
    try {
      (
        el.shadowRoot!.querySelector(
          '[data-testid="export-csv"]'
        ) as HTMLElement
      ).click();
      await waitUntil(() => blobs.length > 0);
    } finally {
      create.restore();
      click.restore();
    }
    expect(await blobs[0].text()).to.contain(
      '# Partial: 2 rows; a page failed'
    );
  });

  it('says when the device list was capped', async () => {
    // protects=accounts with more devices than the list carries;
    // fails_when=names silently fall back to short ids; no_claim=the cap.
    const el = await render(
      deps({
        directory: async () => ({
          items: DIRECTORY,
          versions_visible: true,
          truncated: true,
        }),
      })
    );
    expect(
      el.shadowRoot!.querySelector('[data-testid="directory-truncated"]')
    ).to.not.equal(null);
  });

  it('shows runner-only devices unlinked and says when names failed to load', async () => {
    // protects=links only to device pages that exist; fails_when=a runner id
    // is linked as a fingerprint, or a failed directory looks like unnamed
    // devices; no_claim=runner page links.
    const runnerId = '0f6c1c2e-1111-4222-8333-944455556666';
    const extensions = async (state: string) => ({
      items:
        state === 'unknown'
          ? [AGG('runner-skill', 'unknown', 1, { device_refs: [runnerId] })]
          : [],
      next_cursor: null,
    });
    const el = await render(
      deps({
        extensions,
        agents: async () =>
          ({ items: [], counts: {}, versions_visible: true }) as never,
        directory: async () => {
          throw new Error('down');
        },
      })
    );
    const cell = el.shadowRoot!.querySelector('[data-col="devices"]')!;
    expect(cell.querySelector('a')).to.equal(null);
    expect(cell.textContent).to.contain('Runner 0f6c1c2e');
    expect(
      el.shadowRoot!.querySelector('[data-testid="directory-error"]')
    ).to.not.equal(null);
  });

  it('names devices and people with links, three inline, the rest behind "N more"', async () => {
    // protects=the owner's "devices and people are only a number";
    // fails_when=a cell shows a bare count or a hash prefix where a name is
    // known, or "N more" does not reveal the rest; no_claim=visual layout.
    const extensions = async (state: string) => ({
      items:
        state === 'unknown'
          ? [
              AGG('shared-skill', 'unknown', 7, {
                device_refs: FPS,
                person_ids: [PERSON(1).id, PERSON(2).id],
              }),
            ]
          : [],
      next_cursor: null,
    });
    const el = await render(
      deps({
        extensions,
        agents: async () =>
          ({ items: [], counts: {}, versions_visible: true }) as never,
      })
    );
    const cell = el.shadowRoot!.querySelector('[data-col="devices"]')!;
    const names = () =>
      [...cell.querySelectorAll('a')].map((a) => a.textContent!.trim());
    expect(names()).to.deep.equal([
      'laptop-1.example.com',
      'Design laptop',
      'build-host.example.com',
    ]);
    expect(cell.querySelector('a')!.getAttribute('href')).to.equal(
      `/console/settings/compliance/devices/${FPS[0]}`
    );
    expect(cell.textContent).not.to.match(/Device [0-9a-f]{8}/);
    const more = cell.querySelector<HTMLButtonElement>('.more-names')!;
    expect(more.textContent!.trim()).to.equal('4 more');
    more.click();
    await el.updateComplete;
    expect(names()).to.have.length(5);
    // The unnamed device reads as its owner's, not as a hash.
    expect(names()[4]).to.equal("Person 1's macOS device");
    const rest = cell.querySelector<HTMLButtonElement>('.more-names')!;
    expect(rest.dataset.more).to.equal('devices');
    const people = el.shadowRoot!.querySelector('[data-col="people"]')!;
    expect(
      [...people.querySelectorAll('a')].map((a) => a.getAttribute('href'))
    ).to.deep.equal([
      `/console/settings/users/${PERSON(1).id}`,
      `/console/settings/users/${PERSON(2).id}`,
    ]);
    const name = el.shadowRoot!.querySelector<HTMLAnchorElement>('.item-link')!;
    expect(name.getAttribute('href')).to.equal(
      '/console/settings/compliance/extensions/claude_code/skill/shared-skill'
    );
  });

  it('fills the agent filter from the rows when agent types fail to load', async () => {
    // protects=the production bug (empty Agents dropdown); fails_when=the
    // options come only from the agent-type inventory; no_claim=server
    // filtering, covered by the backend tests.
    const extensions = async (state: string) => ({
      items:
        state === 'unknown'
          ? [
              AGG('a-skill', 'unknown', 1, { agent_kind: 'codex_cli' }),
              AGG('b-skill', 'unknown', 2),
            ]
          : [],
      next_cursor: null,
    });
    const el = await render(
      deps({
        extensions,
        agents: async () => {
          throw new Error('agent types failed');
        },
      })
    );
    const options = [
      ...el.shadowRoot!.querySelectorAll('[data-filter="agent"] sl-option'),
    ].map((o) => o.getAttribute('value'));
    expect(options).to.have.members(['claude_code', 'codex_cli']);
  });

  it('keeps a row button bound to its own item when the rows re-order', async () => {
    // protects=an Approve press names the row it was pressed on;
    // fails_when=rows are rendered by index, so a button held across a
    // refresh or re-sort now belongs to another item (Approve on one skill
    // opened "Approve <other item>?"); no_claim=server ordering.
    const extensions = async (state: string) => ({
      items:
        state === 'unknown'
          ? [
              AGG('review-check', 'unknown', 9),
              AGG('ref-bad', 'unknown', 1, { extension_kind: 'mcp_server' }),
            ]
          : [],
      next_cursor: null,
    });
    const d = deps({
      extensions,
      agents: async () =>
        ({ items: [], counts: {}, versions_visible: true }) as never,
      // A single extension Approve asks through the approve dialog.
      askApprove: sinon.stub().resolves(null),
      currentHashes: async () => [],
    });
    const el = await render(d);
    expect(rows(el)[0]).to.equal('ext:claude_code/skill/review-check');
    const approve = el.shadowRoot!.querySelector<HTMLElement>(
      'tr[data-item="ext:claude_code/skill/review-check"] [data-action="approve"]'
    )!;
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-sort="name"]'
    )!.click();
    await el.updateComplete;
    expect(rows(el)[0]).to.equal('ext:claude_code/mcp_server/ref-bad');
    approve.click();
    await waitUntil(() => (d.askApprove as sinon.SinonStub).called);
    expect((d.askApprove as sinon.SinonStub).firstCall.args[0].name).to.equal(
      'review-check'
    );
    expect(approve.closest('tr')!.getAttribute('data-item')).to.equal(
      'ext:claude_code/skill/review-check'
    );
  });

  it('does not claim recorded-only when delivery did not load', async () => {
    // protects=the card never asserts an overlay state it does not know;
    // fails_when=a failed delivery fetch reads as "recorded, not blocked";
    // no_claim=none.
    const el = await render(
      deps({
        enforcement: async () => ({ runtimeDenial: false, delivery: null }),
      })
    );
    const text = el
      .shadowRoot!.querySelector('[data-testid="stat-enforcement"]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Managed overlay not loaded');
    expect(text).not.to.contain('recorded, not blocked');
  });

  it('re-reads the enforcement state when the tab becomes visible', async () => {
    // protects=a Block turned on elsewhere (another tab, the API) shows on
    // return to this tab; fails_when=the card keeps "Runtime denial Off"
    // from the first load; no_claim=server policy storage.
    let deny = false;
    const el = await render(
      deps({
        enforcement: async () => ({ runtimeDenial: deny, delivery: null }),
      })
    );
    const text = () =>
      el
        .shadowRoot!.querySelector('[data-testid="stat-enforcement"]')!
        .textContent!.replace(/\s+/g, ' ');
    expect(text()).to.contain('Runtime denial Off');
    deny = true;
    document.dispatchEvent(new Event('visibilitychange'));
    await waitUntil(() => text().includes('Runtime denial On'));
  });

  it('keeps a return refresh over a slower first load', async () => {
    // protects=the enforcement read on return wins over the first load that
    // was still in flight; fails_when=the first load resolves last and puts
    // "Runtime denial Off" back after the refresh showed On; no_claim=none.
    let release: (value: unknown) => void = () => undefined;
    const slow = new Promise((resolve) => (release = resolve));
    let calls = 0;
    const el = await fixture<ComplianceView>(
      html`<compliance-view
        .deps=${deps({
          enforcement: async () => {
            calls += 1;
            if (calls === 1) {
              await slow;
              return { runtimeDenial: false, delivery: null };
            }
            return { runtimeDenial: true, delivery: null };
          },
        })}
      ></compliance-view>`
    );
    await waitUntil(() => calls === 1, 'first load asks');
    document.dispatchEvent(new Event('visibilitychange'));
    await waitUntil(() => calls === 2, 'return refresh asks');
    await new Promise((resolve) => setTimeout(resolve, 0));
    release(undefined);
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="stat-enforcement"]'),
      'summary renders'
    );
    const text = el
      .shadowRoot!.querySelector('[data-testid="stat-enforcement"]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Runtime denial On');
  });

  it('states runtime denial and overlay delivery separately', async () => {
    // protects=the summary card agrees with a Block policy that refuses
    // calls; fails_when=the card says "Off" because the overlay is not
    // delivered while runtime denial is on; no_claim=hook installation.
    const card = async (policy: { deny: boolean; deliver: boolean }) => {
      const el = await render(
        deps({
          enforcement: async () => ({
            runtimeDenial: policy.deny,
            delivery: {
              enabled: policy.deliver,
              devices: [],
              delivered_current: 2,
              not_delivered: 1,
              stale: 0,
              governed_devices: 3,
            },
          }),
        })
      );
      return el
        .shadowRoot!.querySelector('[data-testid="stat-enforcement"]')!
        .textContent!.replace(/\s+/g, ' ');
    };
    const blockOnly = await card({ deny: true, deliver: false });
    expect(blockOnly).to.contain('Runtime denial On');
    expect(blockOnly).to.contain('Preloop hook');
    expect(blockOnly).to.contain('Managed overlay Off');
    expect(blockOnly).not.to.contain('recorded, not blocked');
    const both = await card({ deny: true, deliver: true });
    expect(both).to.contain('Managed overlay 2 of 3 devices');
    const none = await card({ deny: false, deliver: false });
    expect(none).to.contain('Runtime denial Off');
    expect(none).to.contain('recorded, not blocked');
  });

  it('shows the agent as its own column and sorts by it', async () => {
    // protects=agent is a sortable column, not only a subtitle;
    // fails_when=the column is missing or sorting ignores it; no_claim=none.
    const extensions = async (state: string) => ({
      items:
        state === 'unknown'
          ? [
              AGG('z-skill', 'unknown', 9, { agent_kind: 'codex_cli' }),
              AGG('a-skill', 'unknown', 1, { agent_kind: 'claude_code' }),
            ]
          : [],
      next_cursor: null,
    });
    const el = await render(
      deps({
        extensions,
        agents: async () =>
          ({ items: [], counts: {}, versions_visible: true }) as never,
      })
    );
    const agentsShown = () =>
      [...el.shadowRoot!.querySelectorAll('[data-col="agent"]')].map((c) =>
        c.textContent!.trim()
      );
    expect(agentsShown()).to.deep.equal(['Codex CLI', 'Claude Code']);
    el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-sort="agent"]'
    )!.click();
    await el.updateComplete;
    expect(agentsShown()).to.deep.equal(['Claude Code', 'Codex CLI']);
    expect(
      el
        .shadowRoot!.querySelector('[data-sort="agent"]')!
        .closest('th')!
        .getAttribute('aria-sort')
    ).to.equal('ascending');
  });
});
