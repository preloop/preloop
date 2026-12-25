import { takePendingAsk } from './agent-ask';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import { Router } from '../router';
import {
  mockApi,
  signInForTest,
  type MockApi,
  type MockRoute,
  type RecordedCall,
} from '../test-helpers/capability-api';
import type { ProgressCounts } from '../discovery-progress-api';
import { verifySentence, type OnboardAgents } from './onboard-agents';
import './onboard-agents';

const fp = (n: number): string => n.toString(16).padStart(64, '0');
const progress = '/api/v1/agents/discovery-progress';
const setup = '/api/v1/agents/discovery-setup';
const directory = '/api/v1/agents/discovery-extensions/directory';
const AGENT = '00000000-0000-4000-8000-000000000001';
const ENROLLMENT = '00000000-0000-4000-8000-000000000002';
const CREDENTIAL = '00000000-0000-4000-8000-000000000003';
const INSTALLATION = '00000000-0000-4000-8000-000000000004';
const KEY = '00000000-0000-4000-8000-000000000005';
const pending = `/api/v1/agents/${AGENT}/enrollments/${ENROLLMENT}/setup`;
const TOKEN = 'synthetic-once-only-value';

/** The issue's example: 30 expected, 29 fresh, 28 current, one locked, one missing. */
const COUNTS: ProgressCounts = {
  total: 31,
  reporting: 30,
  expected: 30,
  matched: 29,
  missing: 1,
  missing_device: fp(4),
  unmatched: 1,
  current: 28,
  locked: 1,
  failed: 1,
  channels: { organization: 15, cli: 14, managed_settings: 1 },
  discovered: 3,
  governed: 37,
  agents: 40,
  not_governed: 4,
  roster_source: 'roster_import',
  unlinked: 2,
  window_start: '2026-12-16T00:00:00Z',
  window_end: '2026-12-17T00:00:00Z',
  revision: 7,
  roster_unavailable: false,
};

function setupBody(call: RecordedCall) {
  const q = new URLSearchParams(call.search);
  const source = q.get('source');
  const destination = q.get('destination');
  return {
    source,
    destination,
    inventory: true,
    automatic_reporting: {},
    manual_fallback: destination === 'read_only',
    managed_handoff: destination === 'locked',
    changes_routing: false,
    changes_telemetry: false,
    collect_content: false,
    can_report: true,
    issues_key: false,
    ...(source === 'cli'
      ? { command: 'preloop agents discover --report --no-extension-content' }
      : source === 'mdm'
        ? { handoff: 'device_management' }
        : {
            connections: '/api/v1/account/claude-org-connections',
            ...(q.get('connection_id')
              ? {
                  organization: {
                    id: q.get('connection_id'),
                    enabled: true,
                    discovery_enabled: true,
                    max_devices: 50,
                    bootstrap_mode: 'signed',
                    allow_device_opt_out: true,
                    decision_max_age_seconds: 3600,
                    hook_fail_mode: 'open',
                    block_sections: [],
                    telemetry_tool_details: false,
                  },
                }
              : {}),
          }),
  };
}

function preview(destination: string, credential: string | null = null) {
  return {
    agent_id: AGENT,
    enrollment_id: ENROLLMENT,
    agent_kind: 'claude_code',
    expires_at: '2026-12-20T00:00:00Z',
    destination,
    can_issue: ['manual', 'writable'].includes(destination),
    next_action:
      destination === 'read_only'
        ? 'manual'
        : destination === 'locked'
          ? 'managed_settings'
          : destination === 'unknown'
            ? 'check_destination'
            : 'review',
    credential_id: credential,
    scopes: ['gateway'],
    tool_set_id: null,
    instructions: `/api/v1/agents/${AGENT}/manual-setup`,
    status: 'pending_local_config',
    preview: 'a'.repeat(64),
  };
}

describe('Onboard agents (new console)', () => {
  let session: ConsoleSession, api: MockApi | undefined, go: sinon.SinonStub;
  let original: string;
  beforeEach(() => {
    signInForTest();
    original = location.href;
    session = {
      enabled: true,
      permissions: ['view_agents', 'manage_agents', 'manage_own_agents'],
      cache: new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
    go = sinon.stub(Router, 'go').returns(true);
  });
  afterEach(() => {
    api?.restore();
    api = undefined;
    session.cache.dispose();
    setConsoleSession(null);
    history.replaceState(null, '', original);
    sinon.restore();
  });

  function routes(
    extra: MockRoute[] = [],
    counts: Partial<ProgressCounts> = {}
  ) {
    return [
      ...extra,
      {
        path: progress,
        body: (call: RecordedCall) => {
          const q = new URLSearchParams(call.search);
          if (q.get('installation_id'))
            return { ...COUNTS, decision_receipt: null };
          return { ...COUNTS, ...counts };
        },
      },
      { path: setup, body: setupBody },
      {
        path: '/api/v1/account/claude-org-connections',
        body: [{ id: 'org-1', name: 'Example organization', enabled: true }],
      },
      {
        path: directory,
        body: {
          items: [
            {
              agent_kind: 'claude_code',
              extension_kind: 'skill',
              extension_id: 'support-lookup',
              name: 'Support lookup',
              devices: 6,
            },
          ],
          next_cursor: null,
        },
      },
    ];
  }

  async function mount(address: string): Promise<ShadowRoot> {
    const el = await fixture<OnboardAgents>(
      html`<onboard-agents
        .session=${session}
        .address=${address}
      ></onboard-agents>`
    );
    await el.updateComplete;
    return el.shadowRoot!;
  }
  const text = (root: ShadowRoot): string =>
    (root.textContent ?? '').replace(/\s+/g, ' ');
  const button = (root: ShadowRoot, label: string) =>
    [...root.querySelectorAll<HTMLElement>('sl-button')].find(
      (b) => b.textContent?.trim() === label
    );
  const lastGo = (): URL =>
    new URL(go.lastCall.args[0] as string, location.origin);

  it('offers an unsent draft about the current step without copying setup data', async () => {
    session.agentOffered = true;
    api = mockApi({ routes: routes() });
    const root = await mount(
      '/console/agents?dialog=onboard&source=cli&step=2'
    );
    root.querySelector<HTMLElement>('[data-testid=agent-setup-help]')!.click();
    const ask = takePendingAsk('account');
    expect(ask?.fresh).to.be.true;
    expect(ask?.text).to.include('step 2 of 4, Coverage');
    expect(ask?.dialog).to.equal(root.querySelector('sl-dialog'));
    expect(go.called).to.be.false;
  });

  it('starts on Source with the rail, three sources and no preselection', async () => {
    api = mockApi({ routes: routes() });
    const root = await mount('/console/agents?dialog=onboard');
    expect(text(root)).to.contain('Step 1 of 4 · Source');
    expect(text(root)).to.contain('See and govern the agents we already run');
    expect(
      [...root.querySelectorAll('.rail li')].map((l) => l.textContent?.trim())
    ).to.deep.equal([
      'Discover agents and devices',
      'Review loaded items',
      'Make the first decision',
    ]);
    const radios =
      root.querySelectorAll<HTMLInputElement>('input[name=source]');
    expect(radios).to.have.length(3);
    expect([...radios].some((r) => r.checked)).to.equal(false);
    expect(button(root, 'Continue')?.hasAttribute('disabled')).to.equal(true);
    // Nothing is read or written before a source is chosen.
    expect(api.callsTo(setup)).to.have.length(0);
    radios[1].click();
    expect(lastGo().searchParams.get('source')).to.equal('cli');
    expect(lastGo().searchParams.get('dialog')).to.equal('onboard');
    expect(root.querySelector('a[href="/console/agents?onboard=govern"]')).to
      .exist;
  });

  it('keeps the list filters in the address while moving through steps', async () => {
    api = mockApi({ routes: routes() });
    const root = await mount(
      '/console/agents?kind=custom&owner=me&dialog=onboard'
    );
    root.querySelectorAll<HTMLInputElement>('input[name=source]')[0].click();
    const url = lastGo();
    expect(url.searchParams.get('kind')).to.equal('custom');
    expect(url.searchParams.get('owner')).to.equal('me');
  });

  it('CLI: shows the command, says a copy is not a report, and offers paste for read-only settings', async () => {
    api = mockApi({ routes: routes() });
    const root = await mount(
      '/console/agents?dialog=onboard&source=cli&step=2'
    );
    await waitUntil(() => text(root).includes('preloop agents discover'));
    const read = api.callsTo(setup)[0];
    expect(new URLSearchParams(read.search).get('source')).to.equal('cli');
    expect(text(root)).to.contain('A copied command is not a report');
    expect(text(root)).to.contain('Extension text');
    expect(text(root)).to.contain('40 expected agents · 30 machines');
    expect(text(root)).to.contain('Expected machines from a roster import');
    expect(root.querySelector('details')).to.equal(null);
    const select = root.querySelector('select')!;
    select.value = 'read_only';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => !!root.querySelector('details'));
    expect(text(root)).to.contain('Cannot write settings? Paste this.');
    expect(
      new URLSearchParams(api.callsTo(setup).at(-1)!.search).get('destination')
    ).to.equal('read_only');
    expect(button(root, 'I will paste them')).to.exist;
    select.value = 'locked';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      text(root).includes('Machine policy locks these settings')
    );
    expect(
      root.querySelector(
        'a[href="/console/settings/account/claude-organization"]'
      )
    ).to.exist;
  });

  it('refuses to issue a key until writable or manual, issues once and keeps the key out of history and cache', async () => {
    api = mockApi({
      routes: routes([
        {
          path: `/api/v1/agents/${AGENT}/manual-setup`,
          body: {
            agent_id: AGENT,
            agent_kind: 'claude_code',
            display_name: 'Workstation agent',
            pending: {
              enrollment_id: ENROLLMENT,
              status: 'pending_local_config',
              created_at: '2026-12-16T00:00:00Z',
              expires_at: '2026-12-20T00:00:00Z',
            },
            instructions: {
              files: [
                {
                  path: '~/.claude/settings.json',
                  format: 'json',
                  exists: true,
                  merge: { env: { PRELOOP_KEY: '<AGENT_KEY>' } },
                },
              ],
            },
            resume_command: 'preloop agents onboard --resume',
          },
        },
        {
          path: pending,
          method: 'GET',
          body: (call: RecordedCall) =>
            preview(
              new URLSearchParams(call.search).get('destination') || 'unknown',
              api!.callsTo(pending, 'POST').length ? CREDENTIAL : null
            ),
        },
        {
          path: pending,
          method: 'POST',
          status: 201,
          body: { credential_id: CREDENTIAL, token: TOKEN },
        },
      ]),
    });
    const root = await mount(
      `/console/agents?dialog=onboard&source=cli&step=2&agent=${AGENT}`
    );
    await waitUntil(() => !!button(root, 'Issue key'));
    expect(button(root, 'Issue key')!.hasAttribute('disabled')).to.equal(true);
    expect(text(root)).to.contain('<AGENT_KEY>');
    const select = root.querySelector('select')!;
    select.value = 'writable';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => !button(root, 'Issue key')?.hasAttribute('disabled'));
    const issue = button(root, 'Issue key')!;
    issue.click();
    issue.click();
    await waitUntil(() => text(root).includes(TOKEN));
    const posts = api.callsTo(pending, 'POST');
    expect(posts).to.have.length(1);
    expect(posts[0].body).to.deep.equal({
      action: 'issue',
      destination: 'writable',
      preview: 'a'.repeat(64),
      credential_id: null,
    });
    expect(text(root)).to.contain('It is shown once');
    // The secret never reaches the address, history or the shared cache.
    for (const call of go.getCalls())
      expect(String(call.args[0])).not.to.contain(TOKEN);
    expect(location.href).not.to.contain(TOKEN);
    expect(JSON.stringify(history.state ?? null)).not.to.contain(TOKEN);
    expect(
      JSON.stringify([
        ...(
          (session.cache as unknown as { entries: Map<string, unknown> })
            .entries ?? new Map()
        ).values(),
      ])
    ).not.to.contain(TOKEN);
    await waitUntil(() => !!button(root, 'Replace key'));
  });

  it('rereads the preview after a lost or duplicate reply and revokes before replacing', async () => {
    let posts = 0;
    api = mockApi({
      routes: routes([
        {
          path: `/api/v1/agents/${AGENT}/manual-setup`,
          body: {
            agent_id: AGENT,
            agent_kind: 'claude_code',
            display_name: 'Workstation agent',
            pending: {
              enrollment_id: ENROLLMENT,
              status: 'pending_local_config',
              created_at: '2026-12-16T00:00:00Z',
              expires_at: '2026-12-20T00:00:00Z',
            },
            instructions: { files: [] },
            resume_command: 'preloop agents onboard --resume',
          },
        },
        {
          path: pending,
          method: 'GET',
          body: (call: RecordedCall) =>
            preview(
              new URLSearchParams(call.search).get('destination') || 'unknown',
              CREDENTIAL
            ),
        },
        {
          path: pending,
          method: 'POST',
          status: 409,
          body: () => {
            posts++;
            return { detail: 'Check this pending setup again.' };
          },
        },
      ]),
    });
    const root = await mount(
      `/console/agents?dialog=onboard&source=cli&step=2&agent=${AGENT}`
    );
    await waitUntil(() => text(root).includes('Not shown again'));
    const select = root.querySelector('select')!;
    select.value = 'manual';
    select.dispatchEvent(new Event('change'));
    await waitUntil(
      () => !button(root, 'Replace key')?.hasAttribute('disabled')
    );
    const reads = api.callsTo(pending, 'GET').length;
    button(root, 'Replace key')!.click();
    await waitUntil(() => text(root).includes('This setup changed'));
    expect(posts).to.equal(1);
    expect(api.callsTo(pending, 'POST')[0].body).to.deep.include({
      action: 'replace',
      credential_id: CREDENTIAL,
    });
    // A conflict never retries the write; it reads the preview again.
    await waitUntil(() => api!.callsTo(pending, 'GET').length > reads);
    expect(api.callsTo(pending, 'POST')).to.have.length(1);
    expect(text(root)).not.to.contain('shown once');
  });

  it('keeps organization setup when a simultaneous directory refresh invalidates counts', async () => {
    api = mockApi({
      routes: routes([
        {
          path: progress,
          body: () => {
            session.cache.invalidate('devices.account');
            return COUNTS;
          },
        },
      ]),
    });
    const root = await mount(
      '/console/agents?dialog=onboard&source=organization&step=2'
    );
    await waitUntil(() => text(root).includes('Telemetry details'));
    expect(root.querySelector('select')?.value).to.equal('org-1');
    expect(text(root)).not.to.include('Could not load available');
    expect(
      new URLSearchParams(api.callsTo(setup)[0].search).get('connection_id')
    ).to.equal('org-1');
  });

  it('organization: needs an admin, shows separate consequences and says a copied block is not evidence', async () => {
    api = mockApi({ routes: routes() });
    let root = await mount(
      '/console/agents?dialog=onboard&source=organization&step=2&connection=org-1'
    );
    await waitUntil(() => text(root).includes('Telemetry details'));
    expect(text(root)).to.contain('Discovery');
    expect(text(root)).to.contain('Enrollment limit');
    expect(text(root)).to.contain('A copied block is not evidence');
    expect(text(root)).to.contain('Model routing');
    expect(
      new URLSearchParams(api.callsTo(setup)[0].search).get('connection_id')
    ).to.equal('org-1');
    api.restore();
    api = mockApi({
      routes: routes([
        {
          path: setup,
          status: 403,
          body: { detail: 'Account administrator required.' },
        },
      ]),
    });
    root = await mount(
      '/console/agents?dialog=onboard&source=organization&step=2'
    );
    await waitUntil(() =>
      text(root).includes('An account admin manages the Claude organization')
    );
    // Partial: the other sources stay open and the scope survives.
    expect(session.cache.disposed).to.equal(false);
    expect(button(root, 'Retry')).to.exist;
  });

  it('MDM: hands settings to the device administrator without installing anything', async () => {
    api = mockApi({ routes: routes() });
    const root = await mount(
      '/console/agents?dialog=onboard&source=mdm&step=2'
    );
    await waitUntil(() => text(root).includes('device administrator'));
    expect(text(root)).to.contain('Preloop does not install software');
    expect(
      new URLSearchParams(api.callsTo(setup)[0].search).get('source')
    ).to.equal('mdm');
  });

  it('Start discovery fixes the rollout start and drops cached device coverage', async () => {
    api = mockApi({ routes: routes() });
    const spy = sinon.spy(session.cache, 'invalidate');
    const root = await mount(
      '/console/agents?dialog=onboard&source=cli&step=3'
    );
    expect(text(root)).to.contain('Model routing stays unchanged');
    expect(text(root)).to.contain('This step grants no tool access');
    await waitUntil(() => !!button(root, 'Start discovery'));
    button(root, 'Start discovery')!.click();
    const url = lastGo();
    expect(url.searchParams.get('step')).to.equal('4');
    expect(Date.parse(url.searchParams.get('since')!)).to.be.closeTo(
      Date.now(),
      5000
    );
    const dropped = spy.getCalls().flatMap((c) => c.args);
    expect(dropped).to.include.members([
      'devices.progress',
      'devices.account',
      'device.summary',
    ]);
  });

  it('Verify compares 30 expected with 29 reports, links the missing machine and keeps settings separate', async () => {
    api = mockApi({ routes: routes() });
    const since = '2026-12-16T10:00:00Z';
    const root = await mount(
      `/console/agents?dialog=onboard&source=cli&step=4&since=${since}`
    );
    await waitUntil(() => text(root).includes('29 of 30 machines reported.'));
    const read = api
      .callsTo(progress)
      .find((c) => c.search.includes('count=true'))!;
    expect(new URLSearchParams(read.search).get('since')).to.equal(since);
    expect(text(root)).to.contain('1 expected machine not reporting');
    expect(
      root.querySelector(`a[href="/console/devices/${fp(4)}?tab=evidence"]`)
    ).to.exist;
    expect(text(root)).to.contain('1 machine with locked settings');
    expect(text(root)).to.contain('2 fleet records without a fingerprint');
    expect(text(root)).to.contain(
      '28 machines have current settings. Reports and settings checks are separate.'
    );
    expect(
      root.querySelector(
        `a[href="/console/devices?since=${encodeURIComponent(since)}"]`
      )
    ).to.exist;
    expect(root.querySelector('.rail li.done')?.textContent?.trim()).to.equal(
      'Discover agents and devices'
    );
  });

  it('copied settings leave setup waiting and a missing roster says the total is unknown', async () => {
    expect(verifySentence({ ...COUNTS, reporting: 0, matched: 0 })).to.equal(
      'No machine has reported yet. Setup stays waiting.'
    );
    expect(
      verifySentence({ ...COUNTS, expected: null, reporting: 29 })
    ).to.equal('29 machines reported. Expected total unknown.');
    api = mockApi({
      routes: routes(
        [{ path: directory, body: { items: [], next_cursor: null } }],
        {
          reporting: 0,
          matched: null,
          expected: null,
          missing: null,
          missing_device: null,
          locked: 0,
          unlinked: 0,
          roster_source: null,
        }
      ),
    });
    const root = await mount(
      '/console/agents?dialog=onboard&source=organization&step=4&since=2026-12-16T10:00:00Z'
    );
    await waitUntil(() => text(root).includes('Setup stays waiting'));
    expect(text(root)).to.contain('Loaded items appear after the first report');
    expect(root.querySelector('.rail li.done')).to.equal(null);
  });

  it('rail: reviews a loaded item, binds the request key and links the first receipt', async () => {
    api = mockApi({
      routes: routes([
        {
          path: directory,
          body: (call: RecordedCall) =>
            new URLSearchParams(call.search).get('view') === 'installations'
              ? { items: [{ id: INSTALLATION }], next_cursor: null }
              : {
                  items: [
                    {
                      agent_kind: 'claude_code',
                      extension_kind: 'skill',
                      extension_id: 'support-lookup',
                      name: 'Support lookup',
                      devices: 6,
                    },
                  ],
                  next_cursor: null,
                },
        },
      ]),
    });
    const root = await mount(
      '/console/agents?dialog=onboard&source=cli&step=4&since=2026-12-16T10:00:00Z'
    );
    await waitUntil(() => !!button(root, 'Review'));
    expect(text(root)).to.contain('Support lookup');
    button(root, 'Review')!.click();
    await waitUntil(() => !!root.querySelector('extension-bulk-review'));
    const review = root.querySelector('extension-bulk-review')!;
    expect(
      (review as unknown as { selection: unknown[] }).selection
    ).to.deep.equal([
      {
        agent_kind: 'claude_code',
        extension_kind: 'skill',
        extension_id: 'support-lookup',
      },
    ]);
    review.dispatchEvent(
      new CustomEvent('decisions-saved', {
        detail: [
          {
            agent_kind: 'claude_code',
            extension_kind: 'skill',
            extension_id: 'support-lookup',
            status: 'saved',
            key: KEY,
          },
        ],
      })
    );
    await waitUntil(() =>
      go.getCalls().some((c) => String(c.args[0]).includes('decision='))
    );
    const url = new URL(
      String(
        go.getCalls().find((c) => String(c.args[0]).includes('decision='))!
          .args[0]
      ),
      location.origin
    );
    expect(url.searchParams.get('installation')).to.equal(INSTALLATION);
    expect(url.searchParams.get('decision')).to.equal(KEY);
  });

  it('rail: a matching receipt completes the first decision; null waits; foreign is refused', async () => {
    const receipt = {
      id: 'evt-1',
      agent_kind: 'claude_code',
      extension_kind: 'skill',
      extension_id: 'support-lookup',
      revision: 4,
      decision: 'approved',
      at: '2026-12-16T11:00:00Z',
      version: '1.2.0',
      content_scope: 'exact',
      content_hash: 'sha256:' + 'b'.repeat(60) + 'b41a',
      href: '/console/agents/extensions/claude_code/skill/support-lookup?tab=history',
    };
    let answer: unknown = receipt;
    api = mockApi({
      routes: routes([
        {
          path: progress,
          body: (call: RecordedCall) => {
            const q = new URLSearchParams(call.search);
            if (q.get('installation_id')) {
              return { ...COUNTS, decision_receipt: answer };
            }
            return COUNTS;
          },
        },
      ]),
    });
    const address = `/console/agents?dialog=onboard&source=cli&step=4&since=2026-12-16T10:00:00Z&installation=${INSTALLATION}&decision=${KEY}`;
    let root = await mount(address);
    await waitUntil(() => text(root).includes('First decision complete'));
    const read = api
      .callsTo(progress)
      .find((c) => c.search.includes('installation_id'))!;
    const q = new URLSearchParams(read.search);
    expect(q.get('decision_key')).to.equal(KEY);
    expect(q.get('installation_id')).to.equal(INSTALLATION);
    expect(q.get('count')).to.equal('true');
    expect(
      root.querySelector(`a[href="${receipt.href}"]`)?.textContent
    ).to.contain('View receipt');
    expect(text(root)).to.contain('SHA-256 …b41a');
    expect(text(root)).to.contain('Delivery and use are checked separately');
    expect(root.querySelectorAll('.rail li.done')).to.have.length(3);
    answer = null;
    root = await mount(address);
    await waitUntil(() => text(root).includes('Waiting for its receipt'));
    expect(text(root)).not.to.contain('First decision complete');
    api.restore();
    api = mockApi({
      routes: routes([
        {
          path: progress,
          status: 404,
          body: { detail: 'Installation not found.' },
        },
      ]),
    });
    root = await mount(address);
    await waitUntil(() => text(root).includes('outside the current scope'));
    expect(session.cache.disposed).to.equal(false);
  });

  it('rail: only a confirmed reply marks progress; refusals and failures never read as waiting', async () => {
    const address = `/console/agents?dialog=onboard&source=cli&step=4&since=2026-12-16T10:00:00Z&installation=${INSTALLATION}&decision=${KEY}`;
    const reply = (status: number, body: unknown) => {
      api?.restore();
      // Only the receipt read answers with this status; counts stay fine.
      api = mockApi({ routes: routes() });
      api.stub
        .withArgs(
          sinon.match((u: unknown) => String(u).includes('installation_id'))
        )
        .callsFake(async () => Response.json(body, { status }));
    };
    const reported = COUNTS.reporting ? 1 : 0;
    // A confirmed pending reply keeps the waiting line and two steps done.
    reply(200, { ...COUNTS, decision_receipt: null });
    let root = await mount(address);
    await waitUntil(() => text(root).includes('Waiting for its receipt'));
    expect(root.querySelectorAll('.rail li.done')).to.have.length(2);
    for (const [status, words] of [
      [404, 'outside the current scope'],
      [403, 'cannot read this decision'],
      [500, 'could not be confirmed'],
    ] as const) {
      reply(status, { detail: 'Synthetic.' });
      root = await mount(address);
      await waitUntil(() => text(root).includes(words), String(status));
      expect(text(root), String(status)).not.to.contain('Decision saved');
      expect(text(root), String(status)).not.to.contain(
        'Waiting for its receipt'
      );
      expect(
        root.querySelectorAll('.rail li.done'),
        String(status)
      ).to.have.length(reported);
    }
  });

  it('rail: rebinds the receipt when only the installation or decision changes', async () => {
    const OTHER = '00000000-0000-4000-8000-000000000006';
    const KEY2 = '00000000-0000-4000-8000-000000000007';
    const receipt = (id: string) => ({
      id: 'evt-' + id,
      agent_kind: 'claude_code',
      extension_kind: 'skill',
      extension_id: id,
      revision: 1,
      decision: 'approved',
      at: '2026-12-16T11:00:00Z',
      version: '1.0.0',
      content_scope: 'exact',
      content_hash: null,
      href: '/console/agents/extensions/claude_code/skill/' + id,
    });
    // Synthetic replies keyed by the bound pair; some are held open.
    const held = new Map<string, () => void>();
    const answers: Record<string, { status: number; body: unknown }> = {
      [`${INSTALLATION}/${KEY}`]: { status: 200, body: receipt('first-skill') },
      [`${OTHER}/${KEY}`]: { status: 200, body: receipt('second-skill') },
      [`${OTHER}/${KEY2}`]: { status: 403, body: { detail: 'Refused.' } },
    };
    api = mockApi({ routes: routes() });
    const hold = new Set<string>();
    api.stub
      .withArgs(
        sinon.match((u: unknown) => String(u).includes('installation_id'))
      )
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const q = new URL(String(input), location.origin).searchParams;
        const pair = `${q.get('installation_id')}/${q.get('decision_key')}`;
        if (hold.has(pair))
          await new Promise<void>((resolve, reject) => {
            held.set(pair, resolve);
            init?.signal?.addEventListener('abort', () =>
              reject(new DOMException('Aborted', 'AbortError'))
            );
          });
        const a = answers[pair];
        const body =
          a.status === 200 ? { ...COUNTS, decision_receipt: a.body } : a.body;
        return Response.json(body, { status: a.status });
      });
    const base = `/console/agents?dialog=onboard&source=cli&step=4&since=2026-12-16T10:00:00Z`;
    const at = (i: string, k: string | null) =>
      `${base}&installation=${i}${k ? '&decision=' + k : ''}`;
    const el = await fixture<OnboardAgents>(
      html`<onboard-agents
        .session=${session}
        .address=${at(INSTALLATION, KEY)}
      ></onboard-agents>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => text(root).includes('first-skill'));

    // Installation alone changes; its read is held: no stale receipt shows.
    hold.add(`${OTHER}/${KEY}`);
    el.address = at(OTHER, KEY);
    await el.updateComplete;
    expect(text(root)).not.to.contain('first-skill');
    expect(text(root)).not.to.contain('First decision complete');
    await waitUntil(() => held.has(`${OTHER}/${KEY}`));
    held.get(`${OTHER}/${KEY}`)!();
    await waitUntil(() => text(root).includes('second-skill'));

    // Back to the first pair, then forward again while the first is held:
    // the late first reply never lands on the second address.
    hold.add(`${INSTALLATION}/${KEY}`);
    held.clear();
    el.address = at(INSTALLATION, KEY);
    await el.updateComplete;
    expect(text(root)).not.to.contain('second-skill');
    await waitUntil(() => held.has(`${INSTALLATION}/${KEY}`));
    hold.delete(`${OTHER}/${KEY}`);
    el.address = at(OTHER, KEY);
    held.get(`${INSTALLATION}/${KEY}`)!();
    await waitUntil(() => text(root).includes('second-skill'));
    await new Promise((r) => setTimeout(r, 20));
    expect(text(root)).not.to.contain('first-skill');

    // Decision cleared: the receipt goes and no receipt read is made.
    const reads = () =>
      api!.stub
        .getCalls()
        .filter((c) => String(c.args[0]).includes('installation_id')).length;
    el.address = at(OTHER, null);
    await el.updateComplete;
    expect(text(root)).not.to.contain('second-skill');
    expect(text(root)).not.to.contain('Decision saved');
    const before = reads();
    await new Promise((r) => setTimeout(r, 30));
    expect(reads()).to.equal(before);

    // Back to the bound pair, then the decision alone changes to a refused
    // read: the earlier receipt is gone at once and after the refusal.
    el.address = at(OTHER, KEY);
    await waitUntil(() => text(root).includes('second-skill'));
    el.address = at(OTHER, KEY2);
    await el.updateComplete;
    expect(text(root)).not.to.contain('second-skill');
    await waitUntil(() => reads() > before + 1);
    await new Promise((r) => setTimeout(r, 30));
    expect(text(root)).not.to.contain('second-skill');
    expect(text(root)).not.to.contain('First decision complete');
  });

  it('rail: a held Check again reply never lands after the binding moved', async () => {
    const OTHER = '00000000-0000-4000-8000-000000000006';
    let release: (() => void) | undefined;
    let holdFirst = false;
    api = mockApi({ routes: routes() });
    api.stub
      .withArgs(
        sinon.match((u: unknown) => String(u).includes('installation_id'))
      )
      .callsFake(async (input: RequestInfo | URL) => {
        const q = new URL(String(input), location.origin).searchParams;
        const first = q.get('installation_id') === INSTALLATION;
        if (first && holdFirst) await new Promise<void>((r) => (release = r));
        return Response.json({
          ...COUNTS,
          decision_receipt:
            first && holdFirst
              ? {
                  id: 'evt-late',
                  agent_kind: 'claude_code',
                  extension_kind: 'skill',
                  extension_id: 'late-skill',
                  revision: 2,
                  decision: 'approved',
                  at: '2026-12-16T11:00:00Z',
                  version: '1.0.0',
                  content_scope: 'exact',
                  content_hash: null,
                  href: '/console/agents/extensions/claude_code/skill/late-skill',
                }
              : null,
        });
      });
    const base = `/console/agents?dialog=onboard&source=cli&step=4&since=2026-12-16T10:00:00Z`;
    const el = await fixture<OnboardAgents>(
      html`<onboard-agents
        .session=${session}
        .address=${`${base}&installation=${INSTALLATION}&decision=${KEY}`}
      ></onboard-agents>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => text(root).includes('Waiting for its receipt'));
    holdFirst = true;
    [...root.querySelectorAll('sl-button')]
      .find((b) => b.textContent?.includes('Check again'))!
      .click();
    await waitUntil(() => !!release);
    el.address = `${base}&installation=${OTHER}&decision=${KEY}`;
    await waitUntil(
      () =>
        api!.stub.getCalls().filter((c) => String(c.args[0]).includes(OTHER))
          .length > 0
    );
    release!();
    await new Promise((r) => setTimeout(r, 30));
    await el.updateComplete;
    expect(text(root)).not.to.contain('late-skill');
    expect(text(root)).to.contain('Waiting for its receipt');
  });

  it('rail: Back from a refused decision to the confirmed one drops the refusal', async () => {
    const KEY2 = '00000000-0000-4000-8000-000000000007';
    api = mockApi({ routes: routes() });
    api.stub
      .withArgs(
        sinon.match((u: unknown) => String(u).includes('installation_id'))
      )
      .callsFake(async (input: RequestInfo | URL) => {
        const q = new URL(String(input), location.origin).searchParams;
        if (q.get('decision_key') === KEY2)
          return Response.json({ detail: 'Synthetic.' }, { status: 404 });
        return Response.json({
          ...COUNTS,
          decision_receipt: {
            id: 'evt-kept',
            agent_kind: 'claude_code',
            extension_kind: 'skill',
            extension_id: 'kept-skill',
            revision: 1,
            decision: 'approved',
            at: '2026-12-16T11:00:00Z',
            version: '1.0.0',
            content_scope: 'exact',
            content_hash: null,
            href: '/console/agents/extensions/claude_code/skill/kept-skill',
          },
        });
      });
    const base = `/console/agents?dialog=onboard&source=cli&step=4&since=2026-12-16T10:00:00Z&installation=${INSTALLATION}`;
    const el = await fixture<OnboardAgents>(
      html`<onboard-agents
        .session=${session}
        .address=${`${base}&decision=${KEY}`}
      ></onboard-agents>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => text(root).includes('kept-skill'));
    // Only the decision changes, by address, to one outside the scope.
    el.address = `${base}&decision=${KEY2}`;
    await waitUntil(() => text(root).includes('outside the current scope'));
    expect(text(root)).not.to.contain('kept-skill');
    // Back: the confirmed receipt returns and the refusal does not linger.
    el.address = `${base}&decision=${KEY}`;
    await waitUntil(() => text(root).includes('kept-skill'));
    expect(text(root)).not.to.contain('outside the current scope');
    expect(root.querySelectorAll('.rail li.done')).to.have.length(3);
  });

  it('rail: Check again after a failed read binds to the address and keeps sign-out handling', async () => {
    const KEY2 = '00000000-0000-4000-8000-000000000007';
    let status = 500;
    let release: (() => void) | undefined;
    let hold = false;
    api = mockApi({ routes: routes() });
    api.stub
      .withArgs(
        sinon.match((u: unknown) => String(u).includes('installation_id'))
      )
      .callsFake(async (input: RequestInfo | URL) => {
        const q = new URL(String(input), location.origin).searchParams;
        const late = hold && q.get('decision_key') === KEY;
        if (late) await new Promise<void>((r) => (release = r));
        if (late || q.get('decision_key') === KEY2)
          return Response.json({ ...COUNTS, decision_receipt: null });
        return Response.json({ detail: 'Synthetic.' }, { status });
      });
    const unhandled: unknown[] = [];
    const onUnhandled = (e: PromiseRejectionEvent) => {
      unhandled.push(e.reason);
      e.preventDefault();
    };
    window.addEventListener('unhandledrejection', onUnhandled);
    try {
      const base = `/console/agents?dialog=onboard&source=cli&step=4&since=2026-12-16T10:00:00Z&installation=${INSTALLATION}`;
      const el = await fixture<OnboardAgents>(
        html`<onboard-agents
          .session=${session}
          .address=${`${base}&decision=${KEY}`}
        ></onboard-agents>`
      );
      const root = el.shadowRoot!;
      const checkAgain = () =>
        [...root.querySelectorAll('sl-button')]
          .find((b) => b.textContent?.includes('Check again'))!
          .click();
      await waitUntil(() => text(root).includes('Decision not confirmed'));
      // A held Check again whose decision then changes by direct address:
      // the late reply for the old decision never marks the new one.
      hold = true;
      checkAgain();
      await waitUntil(() => !!release, 'held');
      el.address = `${base}&decision=${KEY2}`;
      await waitUntil(() => text(root).includes('Waiting for its receipt'));
      release!();
      await new Promise((r) => setTimeout(r, 30));
      expect(text(root)).to.contain('Waiting for its receipt');
      // Back to the failed decision; Check again is now signed out while the
      // token refresh fails transiently, so the 401 reaches this view.
      api.stub
        .withArgs(sinon.match((u: unknown) => String(u).includes('/refresh')))
        .callsFake(async () => Response.json({}, { status: 503 }));
      hold = false;
      el.address = `${base}&decision=${KEY}`;
      await waitUntil(() => text(root).includes('Decision not confirmed'));
      status = 401;
      checkAgain();
      await waitUntil(
        () => text(root).includes('session has ended'),
        'signed out',
        // The renewal is tried three times, over about two seconds.
        { timeout: 4000 }
      );
      await new Promise((r) => setTimeout(r, 30));
      expect(unhandled).to.deep.equal([]);
      expect(text(root)).not.to.contain('Decision saved');
    } finally {
      window.removeEventListener('unhandledrejection', onUnhandled);
    }
  });

  // Only the managed-distribution read is refused; the CLI stays allowed.
  function memberApi(delay?: Promise<void>): MockApi {
    const m = mockApi({ routes: routes() });
    m.stub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(
        String(input instanceof Request ? input.url : input),
        location.origin
      );
      if (url.pathname === setup) {
        if (delay) await delay;
        if (url.searchParams.get('source') === 'mdm')
          return Response.json(
            { detail: 'Administrator required.' },
            { status: 403 }
          );
        return Response.json(setupBody({ search: url.search } as RecordedCall));
      }
      if (url.pathname === progress) return Response.json(COUNTS);
      return Response.json({ items: [], next_cursor: null });
    });
    return m;
  }

  for (const step of [2, 3, 4])
    it(`Managed distribution refused at step ${step}: explains, keeps Back and offers the CLI by keyboard`, async () => {
      session.permissions = ['view_agents', 'manage_own_agents'];
      api = memberApi();
      const root = await mount(
        `/console/agents?dialog=onboard&source=mdm&step=${step}`
      );
      await waitUntil(() =>
        text(root).includes('Managed distribution needs an admin')
      );
      expect(root.querySelector('[role=alert]')).to.exist;
      // Not the whole-dialog denial, and nothing of the refused source.
      expect(text(root)).not.to.contain('You cannot start discovery here');
      expect(text(root)).not.to.contain('Preloop does not install software');
      expect(text(root)).not.to.contain('preloop agents discover');
      expect(button(root, 'Close')).not.to.exist;
      const primary = root.querySelector('sl-button[variant=primary]')!;
      expect(primary.hasAttribute('disabled')).to.equal(true);
      if (step < 4) expect(button(root, 'Back')).to.exist;
      const cli = button(root, 'Use the CLI on one machine')!;
      expect(cli).to.exist;
      cli.focus();
      cli.click();
      const url = lastGo();
      expect(url.searchParams.get('source')).to.equal('cli');
      expect(url.searchParams.get('step')).to.equal('2');
      expect(session.cache.disposed).to.equal(false);
    });

  it('Managed distribution refused: Back and a change of source clear the refusal', async () => {
    session.permissions = ['view_agents', 'manage_own_agents'];
    api = memberApi();
    const el = await fixture<OnboardAgents>(
      html`<onboard-agents
        .session=${session}
        .address=${'/console/agents?dialog=onboard&source=mdm&step=2'}
      ></onboard-agents>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() =>
      text(root).includes('Managed distribution needs an admin')
    );
    button(root, 'Back')!.click();
    expect(lastGo().searchParams.get('step')).to.equal('1');
    el.address = '/console/agents?dialog=onboard&source=mdm&step=1';
    await el.updateComplete;
    expect(text(root)).not.to.contain('Managed distribution needs an admin');
    expect(text(root)).to.contain('Claude organization');
    el.address = '/console/agents?dialog=onboard&source=cli&step=2';
    await waitUntil(() => text(root).includes('preloop agents discover'));
    expect(text(root)).not.to.contain('Managed distribution needs an admin');
    const primary = root.querySelector('sl-button[variant=primary]')!;
    expect(primary.hasAttribute('disabled')).to.equal(false);
  });

  it('Managed distribution refused late: a stale reply never lands on the CLI, and CLI setup never shows under it', async () => {
    session.permissions = ['view_agents', 'manage_own_agents'];
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    api = memberApi(gate);
    const el = await fixture<OnboardAgents>(
      html`<onboard-agents
        .session=${session}
        .address=${'/console/agents?dialog=onboard&source=cli&step=2'}
      ></onboard-agents>`
    );
    const root = el.shadowRoot!;
    release();
    await waitUntil(() => text(root).includes('preloop agents discover'));
    // Change to managed distribution: the CLI setup is not kept under it.
    let release2!: () => void;
    api.restore();
    api = memberApi(new Promise<void>((r) => (release2 = r)));
    el.address = '/console/agents?dialog=onboard&source=mdm&step=2';
    await el.updateComplete;
    expect(
      root.querySelector('sl-button[variant=primary]')!.hasAttribute('disabled')
    ).to.equal(true);
    // Leave before the refusal arrives: it must not land on the CLI.
    el.address = '/console/agents?dialog=onboard&source=cli&step=2';
    release2();
    await waitUntil(() => text(root).includes('preloop agents discover'));
    await nextFrame();
    expect(text(root)).not.to.contain('Managed distribution needs an admin');
    expect(text(root)).not.to.contain('You cannot start discovery here');
  });

  it('Managed distribution refused at 390 px keeps the explanation and the CLI route in view', async () => {
    await setViewport({ width: 390, height: 844 });
    session.permissions = ['view_agents', 'manage_own_agents'];
    api = memberApi();
    const root = await mount(
      '/console/agents?dialog=onboard&source=mdm&step=2'
    );
    await waitUntil(() =>
      text(root).includes('Managed distribution needs an admin')
    );
    const cli = button(root, 'Use the CLI on one machine')!;
    const box = cli.getBoundingClientRect();
    expect(box.width).to.be.greaterThan(0);
    expect(box.right).to.be.at.most(390);
    await setViewport({ width: 1280, height: 800 });
  });

  it('signed out on managed distribution is never read as a source refusal', async () => {
    api = mockApi({
      routes: routes([
        { path: setup, status: 401, body: { detail: 'Not signed in.' } },
      ]),
    });
    const root = await mount(
      '/console/agents?dialog=onboard&source=mdm&step=2'
    );
    await waitUntil(() => api!.callsTo(setup).length > 0);
    await nextFrame();
    await nextFrame();
    expect(button(root, 'Use the CLI on one machine')).not.to.exist;
    expect(text(root)).not.to.contain('Managed distribution needs an admin');
    expect(
      root.querySelector('sl-button[variant=primary]')!.hasAttribute('disabled')
    ).to.equal(true);
  });

  it('keeps the whole-dialog denial for a refused CLI setup', async () => {
    api = mockApi({
      routes: routes([
        { path: setup, status: 403, body: { detail: 'Not allowed.' } },
      ]),
    });
    const root = await mount(
      '/console/agents?dialog=onboard&source=cli&step=2'
    );
    await waitUntil(() =>
      text(root).includes('You cannot start discovery here')
    );
    expect(button(root, 'Use the CLI on one machine')).not.to.exist;
    expect(text(root)).not.to.contain('Managed distribution needs an admin');
  });

  it('an unrelated failure on managed distribution stays a generic error', async () => {
    api = mockApi({
      routes: routes([{ path: progress, status: 500, body: { detail: 'x' } }]),
    });
    const root = await mount(
      '/console/agents?dialog=onboard&source=mdm&step=2'
    );
    await waitUntil(() => text(root).includes('Could not load'));
    expect(button(root, 'Use the CLI on one machine')).not.to.exist;
  });

  it('No access: without setup permission nothing is read', async () => {
    session.permissions = ['view_agents'];
    api = mockApi({ routes: routes() });
    const root = await mount(
      '/console/agents?dialog=onboard&source=cli&step=2'
    );
    await nextFrame();
    expect(text(root)).to.contain('You cannot start discovery here');
    expect(api.calls.filter((c) => c.path.startsWith('/api'))).to.deep.equal(
      []
    );
    expect(button(root, 'Close')).to.exist;
  });

  it('a refused count leaves the dialog usable and the scope alive', async () => {
    api = mockApi({
      routes: routes([
        {
          path: progress,
          status: 403,
          body: { detail: 'Discovery is unavailable.' },
        },
      ]),
    });
    const root = await mount(
      '/console/agents?dialog=onboard&source=cli&step=2'
    );
    await waitUntil(() => text(root).includes('preloop agents discover'));
    expect(session.cache.disposed).to.equal(false);
    expect(text(root)).not.to.contain('You cannot start discovery here');
  });

  describe('Verify receipt: alert, progress and focus stay in step', () => {
    const KEY2 = '00000000-0000-4000-8000-000000000007';
    const base = `/console/agents?dialog=onboard&source=cli&step=4&since=2026-12-16T10:00:00Z&installation=${INSTALLATION}`;
    let replies: { status: number; hold?: boolean }[];
    let release: (() => void) | undefined;
    let pendingFor: string;

    function receiptApi(): MockApi {
      const m = mockApi({ routes: routes() });
      m.stub
        .withArgs(
          sinon.match((u: unknown) => String(u).includes('installation_id'))
        )
        .callsFake(async (input: RequestInfo | URL) => {
          const q = new URL(String(input), location.origin).searchParams;
          if (q.get('decision_key') === pendingFor)
            return Response.json({ ...COUNTS, decision_receipt: null });
          const next = replies.shift() ?? { status: 200 };
          if (next.hold) await new Promise<void>((r) => (release = r));
          if (next.status !== 200)
            return Response.json(
              { detail: 'Synthetic.' },
              { status: next.status }
            );
          return Response.json({ ...COUNTS, decision_receipt: null });
        });
      // A refresh that cannot renew the session leaves the 401 standing.
      m.stub
        .withArgs(sinon.match((u: unknown) => String(u).includes('/refresh')))
        .callsFake(async () => Response.json({}, { status: 503 }));
      return m;
    }
    async function mountAt(address: string) {
      const el = await fixture<OnboardAgents>(
        html`<onboard-agents
          .session=${session}
          .address=${address}
        ></onboard-agents>`
      );
      return { el, root: el.shadowRoot! };
    }
    const alerts = (root: ShadowRoot) =>
      [...root.querySelectorAll('[role=alert]')].map((a) =>
        (a.textContent ?? '').replace(/\s+/g, ' ').trim()
      );
    const railCheck = (root: ShadowRoot) =>
      [...root.querySelectorAll<HTMLElement>('sl-button')].find(
        (b) =>
          b.textContent?.includes('Check again') && !b.closest('[slot=footer]')
      );
    const pressRail = (root: ShadowRoot) => {
      const b = railCheck(root)!;
      b.focus();
      b.click();
    };

    beforeEach(() => {
      replies = [];
      release = undefined;
      pendingFor = '';
    });

    it('a failed read then a pending Check again leaves no stale alert', async () => {
      replies = [{ status: 500 }, { status: 200 }];
      api = receiptApi();
      const { root } = await mountAt(`${base}&decision=${KEY}`);
      await waitUntil(() => text(root).includes('Decision not confirmed'));
      expect(alerts(root).join()).to.contain('could not be confirmed yet');
      pressRail(root);
      await waitUntil(() => text(root).includes('Waiting for its receipt'));
      expect(alerts(root)).to.deep.equal([]);
      expect(root.querySelectorAll('.rail li.done')).to.have.length(2);
    });

    it('a scope refusal then a pending Check again clears only the receipt alert', async () => {
      replies = [{ status: 404 }, { status: 200 }];
      api = receiptApi();
      const { el, root } = await mountAt(`${base}&decision=${KEY}`);
      await waitUntil(() => text(root).includes('outside the current scope'));
      // An unrelated failure elsewhere in the dialog must survive the re-read.
      (el as unknown as { error: string }).error =
        'Unrelated synthetic failure.';
      await el.updateComplete;
      expect(alerts(root)).to.have.length(2);
      // The scope refusal offers no rail Check again; re-read by the footer
      // keeps the generic path, so drive the rail through readReceipt instead.
      (el as unknown as { checkAgain: () => void }).checkAgain();
      await waitUntil(() => text(root).includes('Waiting for its receipt'));
      expect(alerts(root).join()).not.to.contain('outside the current scope');
      expect(alerts(root).join()).to.contain('Unrelated synthetic failure.');
    });

    it('a 401 on Check again shows one session alert and drops private state', async () => {
      replies = [{ status: 500 }, { status: 401 }];
      api = receiptApi();
      const { root } = await mountAt(`${base}&decision=${KEY}`);
      await waitUntil(() => text(root).includes('Decision not confirmed'));
      pressRail(root);
      // The renewal is tried three times, over about two seconds.
      await waitUntil(
        () => text(root).includes('session has ended'),
        'signed out',
        { timeout: 4000 }
      );
      expect(alerts(root)).to.have.length(1);
      expect(alerts(root)[0]).not.to.contain('could not be confirmed');
      expect(text(root)).not.to.contain('You cannot start discovery');
      expect(text(root)).not.to.contain('agents reported');
      expect(root.querySelector('a[href="/login"]')).to.exist;
      // Focus lands on the heading, never on the page body.
      expect(root.activeElement?.tagName).to.equal('H2');
    });

    it('the signed-out state holds across Back and reads nothing more', async () => {
      replies = [{ status: 500 }, { status: 401 }];
      api = receiptApi();
      const { el, root } = await mountAt(`${base}&decision=${KEY}`);
      await waitUntil(() => text(root).includes('Decision not confirmed'));
      pressRail(root);
      await waitUntil(
        () => text(root).includes('session has ended'),
        'signed out',
        { timeout: 4000 }
      );
      const before = api.stub.callCount;
      el.address = `${base}&decision=${KEY2}`;
      await el.updateComplete;
      await new Promise((r) => setTimeout(r, 30));
      expect(api.stub.callCount).to.equal(before);
      expect(text(root)).to.contain('session has ended');
    });

    it('a server refusal recovers on Back to an address it allows', async () => {
      api = mockApi({ routes: routes() });
      let refuse = true;
      api.stub
        .withArgs(
          sinon.match((u: unknown) => String(u).includes('/discovery-setup'))
        )
        .callsFake(async (input: RequestInfo | URL) =>
          refuse
            ? Response.json({ detail: 'Not allowed.' }, { status: 403 })
            : Response.json(
                setupBody({
                  search: new URL(String(input), location.origin).search,
                } as RecordedCall)
              )
        );
      const { el, root } = await mountAt(
        '/console/agents?dialog=onboard&source=cli&step=2'
      );
      await waitUntil(() => text(root).includes('You cannot start discovery'));
      refuse = false;
      el.address = '/console/agents?dialog=onboard&source=cli&step=3';
      await waitUntil(() => !text(root).includes('You cannot start discovery'));
      expect(text(root)).to.contain('Inventory reports only');
    });

    it('keeps keyboard focus in the rail while held and on Check again after', async () => {
      replies = [{ status: 500 }, { status: 200, hold: true }];
      api = receiptApi();
      const { el, root } = await mountAt(`${base}&decision=${KEY}`);
      await waitUntil(() => text(root).includes('Decision not confirmed'));
      pressRail(root);
      await waitUntil(() => !!release);
      await el.updateComplete;
      expect(document.activeElement === el, 'focus inside the dialog').to.equal(
        true
      );
      expect(root.activeElement?.classList.contains('receipt')).to.equal(true);
      release!();
      await waitUntil(() => text(root).includes('Waiting for its receipt'));
      await el.updateComplete;
      expect(
        root.activeElement === railCheck(root),
        'on rail Check again'
      ).to.equal(true);
    });

    it('never pulls focus back once the person moved on', async () => {
      replies = [{ status: 500 }, { status: 200, hold: true }];
      api = receiptApi();
      const { el, root } = await mountAt(`${base}&decision=${KEY}`);
      await waitUntil(() => text(root).includes('Decision not confirmed'));
      pressRail(root);
      await waitUntil(() => !!release);
      await el.updateComplete;
      const footer = button(root, 'Review agents')!;
      footer.focus();
      release!();
      await waitUntil(() => text(root).includes('Waiting for its receipt'));
      await el.updateComplete;
      expect(root.activeElement === footer, 'focus stays put').to.equal(true);
    });

    it('closing the review dialog returns focus to its Review button', async () => {
      api = mockApi({ routes: routes() });
      const { el, root } = await mountAt(
        '/console/agents?dialog=onboard&source=cli&step=4&since=2026-12-16T10:00:00Z'
      );
      await waitUntil(() => !!button(root, 'Review'));
      const review = button(root, 'Review')!;
      review.focus();
      review.click();
      await waitUntil(() => !!root.querySelector('extension-bulk-review'));
      root
        .querySelector('extension-bulk-review')!
        .dispatchEvent(new CustomEvent('review-close'));
      await waitUntil(() => !!button(root, 'Review'));
      await el.updateComplete;
      await waitUntil(
        () => root.activeElement === button(root, 'Review'),
        'focus back on Review'
      );
    });

    it('Back and Forward that remove the focused control refocus the heading', async () => {
      replies = [{ status: 500 }];
      pendingFor = KEY2;
      api = receiptApi();
      const { el, root } = await mountAt(`${base}&decision=${KEY}`);
      await waitUntil(() => text(root).includes('Decision not confirmed'));
      railCheck(root)!.focus();
      replies = [{ status: 200, hold: true }];
      el.address = `${base}&decision=${KEY2}`;
      await waitUntil(() => text(root).includes('Waiting for its receipt'));
      await el.updateComplete;
      expect(document.activeElement === el, 'focus inside the dialog').to.equal(
        true
      );
      expect(root.activeElement?.tagName).to.equal('H2');
    });
  });
});
