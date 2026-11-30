import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { mockApi, type MockApi } from '../../../test-helpers/capability-api';
import { invalidateApiCaches } from '../../../api';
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
} from '../../../compliance-api';
import sinon from 'sinon';
import {
  EMPTY_REGISTER,
  REPORTED_NOT_ATTESTED,
  inlineActions,
  type ComplianceActionDeps,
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

describe('Compliance view', () => {
  let api: MockApi;
  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-token');
  });
  afterEach(() => {
    api?.restore();
    invalidateApiCaches();
    localStorage.removeItem('accessToken');
  });

  const COUNTS = { approved: 40, unapproved: 5, unknown: 15, total: 60 };
  const DECISIONS = {
    items: [
      {
        id: 'd1',
        created_at: '2026-11-28T09:00:00Z',
        agent_kind: 'claude_code',
        extension_kind: 'skill',
        extension_id: 'review-helper',
        action: 'state_changed',
        previous_state: 'approved',
        new_state: 'unapproved',
        content_hash: null,
        note: 'Not reviewed',
        decided_by_user_id: 'user-1',
        decided_by: 'Jane Doe',
      },
    ],
  };

  function setup(
    team: boolean,
    findings: FleetFinding[] = FINDINGS,
    page: { truncated?: boolean; total?: number } = {}
  ) {
    api = mockApi({
      capabilities: team ? ['fleet_coverage'] : [],
      profile: { permissions: ['view_agents', 'view_device_fleet'] },
      routes: [
        {
          path: '/api/v1/agents/discovery-extensions/state-counts',
          body: COUNTS,
        },
        { path: '/api/v1/agents/extension-decisions', body: DECISIONS },
        {
          path: '/api/v1/fleet/device-fleet',
          body: {
            items: DEVICES,
            total: page.total ?? 3,
            truncated: page.truncated ?? false,
            summary: {},
            unassigned_agents: [],
          },
        },
        { path: '/api/v1/fleet/findings', body: { items: findings } },
      ],
    });
  }

  async function render(
    actions?: ComplianceActionDeps
  ): Promise<ComplianceView> {
    const el = await fixture<ComplianceView>(
      actions
        ? html`<compliance-view .actions=${actions}></compliance-view>`
        : html`<compliance-view></compliance-view>`
    );
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="decisions"]'),
      'decisions render'
    );
    return el;
  }

  it('renders the team register, summary and decisions with the fleet capability', async () => {
    // protects=the page on a fleet edition; fails_when=a section is missing,
    // the fixed sentence is dropped or the page claims compliance;
    // no_claim=mocked routes, no visual regression claim.
    setup(true);
    const el = await render();
    const root = el.shadowRoot!;
    expect(root.querySelector('[data-testid="honesty"]')?.textContent).to.equal(
      REPORTED_NOT_ATTESTED
    );
    expect(
      root.querySelectorAll('[data-testid="register"] tbody tr')
    ).to.have.length(2);
    expect(
      root.querySelector('[data-testid="tile-devices"]')?.textContent
    ).to.contain('1 stale · 1 never reported');
    expect(
      root.querySelector('[data-testid="tile-extensions"]')?.textContent
    ).to.contain('5 unapproved · 15 not decided');
    expect(
      root.querySelector('[data-testid="decisions"]')?.textContent
    ).to.contain('Approved → Unapproved');
    expect(root.textContent?.toLowerCase()).not.to.contain('compliant');
    expect(root.querySelector('[data-testid="export-csv"]')).to.exist;
  });

  it('filters by a person whose name contains a space', async () => {
    // protects=the person select end to end; fails_when=a name with a space
    // never matches or the select drops the choice; no_claim=the change event
    // is dispatched directly rather than through a pointer.
    setup(true);
    const el = await render();
    const root = el.shadowRoot!;
    const select = root.querySelector(
      'sl-select[data-filter="person"]'
    ) as HTMLElement & { value: string };
    const option = [...select.querySelectorAll('sl-option')].find(
      (o) => o.textContent?.trim() === 'Jane Doe'
    ) as HTMLElement & { value: string };
    select.value = option.value;
    select.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    const rows = root.querySelectorAll('[data-testid="register"] tbody tr');
    expect(rows).to.have.length(1);
    expect(rows[0].textContent).to.contain('Jane Doe');
    expect(select.value).to.equal(option.value);
  });

  it('shows the truncation notice for a partial fleet page', async () => {
    // protects=the partial-fleet notice; fails_when=truncation is silent;
    // no_claim=none beyond protects.
    setup(true, FINDINGS, { truncated: true, total: 40 });
    const el = await render();
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="truncated"]')
        ?.textContent?.replace(/\s+/g, ' ')
    ).to.contain('Showing the first 3 of 40 devices');
  });

  it('shows the empty state without claiming compliance', async () => {
    // protects=the empty wording; fails_when=no rows read as "compliant";
    // no_claim=none beyond protects.
    setup(true, []);
    const el = await render();
    expect(
      el.shadowRoot!.querySelector('[data-testid="empty"]')?.textContent?.trim()
    ).to.equal(EMPTY_REGISTER);
  });

  it('falls back to the single-account summary without the fleet capability', async () => {
    // protects=the open-source fallback; fails_when=a fleet route is called or
    // the team note is missing; no_claim=none beyond protects.
    setup(false);
    const el = await render();
    const root = el.shadowRoot!;
    expect(root.querySelector('[data-testid="register"]')).to.equal(null);
    expect(root.querySelector('[data-testid="tile-extensions"]')).to.exist;
    expect(api.callsTo(/^\/api\/v1\/fleet\//)).to.be.empty;
  });

  function actionDeps(
    manage: boolean,
    overrides: Partial<ComplianceActionDeps> = {}
  ) {
    return {
      access: sinon.stub().resolves({ view: true, manage }),
      pendingExtensions: sinon.stub().resolves({
        truncated: false,
        items: [
          {
            agent_kind: 'claude_code',
            extension_kind: 'skill',
            extension_id: 'review-helper',
            reason: 'unapproved',
            approval_state: 'unapproved',
            content_hash: null,
          },
        ],
      }),
      candidates: sinon.stub().resolves({
        truncated: false,
        items: [
          {
            id: 'cand-1',
            agent_kind: 'cursor',
            agent_version: null,
            workstation_fingerprint: 'f'.repeat(64),
            config_path_hash: 'a'.repeat(64),
            mcp_server_count: 0,
            enrolled: false,
            os_family: 'macos',
            status: 'new',
            managed_agent_id: null,
            first_seen_at: '2026-11-27T10:00:00Z',
            last_seen_at: '2026-11-28T10:00:00Z',
          },
        ],
      }),
      setApproval: sinon.stub().resolves(),
      ignoreCandidate: sinon.stub().resolves({}),
      confirm: sinon.stub().resolves(true),
      ...overrides,
    } as ComplianceActionDeps & Record<string, sinon.SinonStub>;
  }

  it('offers the inline decision each finding allows', () => {
    // protects=which decisions are inline; fails_when=a version constraint
    // gets an inline approve or changed content cannot be pinned;
    // no_claim=none.
    const base = { approval_state: 'unapproved', content_hash: null };
    expect(inlineActions({ ...base, reason: 'unapproved' })).to.deep.equal([
      'approve',
    ]);
    expect(
      inlineActions({
        reason: 'content_changed',
        approval_state: 'approved',
        content_hash: 'sha256:x',
      })
    ).to.deep.equal(['pin', 'unapprove']);
    expect(
      inlineActions({
        reason: 'version_outside_constraint',
        approval_state: 'approved',
        content_hash: null,
      })
    ).to.deep.equal(['unapprove']);
  });

  it('approves, pins and unapproves register extensions after confirmation', async () => {
    // protects=inline extension decisions on the team register; fails_when=a
    // decision skips the dialog, names the wrong identity or the pin loses
    // its hash; no_claim=mocked routes.
    setup(true);
    const actions = actionDeps(true);
    const el = await render(actions);
    const root = el.shadowRoot!;
    const button = (action: string, id: string) =>
      root.querySelector(
        `[data-action="${action}"][data-extension="${id}"]`
      ) as HTMLElement;
    button('approve', 'review-helper').click();
    await waitUntil(() => actions.setApproval.callCount === 1);
    expect(actions.confirm.callCount).to.equal(1);
    expect(actions.setApproval.firstCall.args[0]).to.include({
      agent_kind: 'claude_code',
      extension_kind: 'skill',
      extension_id: 'review-helper',
    });
    expect(actions.setApproval.firstCall.args[1]).to.equal('approved');
    await waitUntil(() => button('pin', 'release-check'));
    button('pin', 'release-check').click();
    await waitUntil(() => actions.setApproval.callCount === 2);
    expect(actions.setApproval.secondCall.args.slice(1)).to.deep.equal([
      'approved',
      'sha256:' + 'b'.repeat(64),
    ]);
    await waitUntil(() => button('unapprove', 'build-tools'));
    button('unapprove', 'build-tools').click();
    await waitUntil(() => actions.setApproval.callCount === 3);
    expect(actions.setApproval.thirdCall.args[1]).to.equal('unapproved');
    expect(
      root.querySelector('[data-testid="register"]')?.textContent
    ).to.contain('Open');
  });

  it('writes nothing when a decision is cancelled', async () => {
    // protects=confirmation; fails_when=a cancelled dialog still writes;
    // no_claim=mocked routes.
    setup(false);
    const actions = actionDeps(true, { confirm: sinon.stub().resolves(false) });
    const el = await render(actions);
    const root = el.shadowRoot!;
    (root.querySelector('[data-action="approve"]') as HTMLElement).click();
    (root.querySelector('[data-action="ignore"]') as HTMLElement).click();
    await new Promise((r) => setTimeout(r, 0));
    expect(actions.setApproval.called).to.equal(false);
    expect(actions.ignoreCandidate.called).to.equal(false);
  });

  it('lists unapproved extensions and discovered agents with actions in the open-source edition', async () => {
    // protects=inline actions without the fleet; fails_when=the list is
    // missing, ignore is not sent or the onboard command is absent;
    // no_claim=mocked routes.
    setup(false);
    const actions = actionDeps(true);
    const el = await render(actions);
    const root = el.shadowRoot!;
    const table = root.querySelector('[data-testid="actionable-table"]')!;
    expect(table.querySelector('[data-pending="review-helper"]')).to.exist;
    const copy = table.querySelector(
      '[data-action="onboard"]'
    ) as HTMLElement & {
      value: string;
    };
    expect(copy.value).to.equal('preloop agents onboard cursor');
    (table.querySelector('[data-action="ignore"]') as HTMLElement).click();
    await waitUntil(() => actions.ignoreCandidate.called);
    expect(actions.ignoreCandidate.firstCall.args[0]).to.equal('cand-1');
    // The page reloads so the decision history shows the change.
    await waitUntil(() => actions.candidates.callCount === 2);
  });

  it('says when a list holds only the first rows', async () => {
    // protects=honesty about capped lists; fails_when=a truncated extension
    // or agent list reads as complete; no_claim=mocked routes.
    setup(false);
    const base = actionDeps(true);
    const actions = actionDeps(true, {
      candidates: sinon.stub().callsFake(async () => ({
        ...(await base.candidates()),
        truncated: true,
      })),
    });
    const el = await render(actions);
    const note = el.shadowRoot!.querySelector(
      '[data-testid="actionable-truncated"]'
    );
    expect(note?.textContent?.replace(/\s+/g, ' ')).to.contain(
      'discovered agent'
    );
    expect(note?.textContent).not.to.contain('unapproved extension');
  });

  it('shows rows without decision controls to a reader', async () => {
    // protects=RBAC on inline actions; fails_when=a reader sees approve,
    // pin, unapprove or ignore; no_claim=server checks are separate.
    setup(true);
    const el = await render(actionDeps(false));
    const root = el.shadowRoot!;
    expect(
      root.querySelector('[data-action]:not([data-action="onboard"])')
    ).to.equal(null);
    expect(root.querySelector('[data-testid="register"]')).to.exist;
  });
});
