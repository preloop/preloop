import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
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
import {
  compareVersions,
  typeOutcome,
  type DiscoveryTypeReview,
} from './discovery-type-review';
import './discovery-type-review';

const fp = (n: number): string => n.toString(16).padStart(64, '0');
const types = '/api/v1/agents/discovery-types/claude_code';
const approvals = '/api/v1/agents/agent-approvals/claude_code';
const history = '/api/v1/agents/agent-decisions';
const none = { release: '', minimum: '', excluded: [] as string[] };

const decision = {
  agent_kind: 'claude_code',
  revision: 2,
  approval_state: 'approved',
  exact_version: null,
  min_version: null,
  blocked_versions: [],
  note: null,
  decided_by_user_id: 'former-user',
  decided_at: '2026-12-15T10:00:00Z',
};
const scope = {
  agent_kind: 'claude_code',
  total: 3,
  device_count: 3,
  releases: ['2.1.3', '2.1.4', '2.1.4-beta'],
  evidence_revision: 'e'.repeat(64),
  decision,
  impact: [
    {
      version: '2.1.3',
      installations: 1,
      devices: 1,
      verdict: 'approved',
      reason: 'approved',
    },
    {
      version: '2.1.4',
      installations: 1,
      devices: 1,
      verdict: 'approved',
      reason: 'approved',
    },
    {
      version: null,
      installations: 1,
      devices: 1,
      verdict: 'needs_decision',
      reason: 'version_unknown',
    },
  ],
};
const device = (n: number, version: string | null, extra = {}) => ({
  device: fp(n),
  version,
  verdict: 'approved',
  reason: 'approved',
  source: 'discovery',
  onboarded: true,
  candidate_id: null,
  first_seen_at: null,
  last_seen_at: '2026-12-16T10:00:00Z',
  verification: 'waiting',
  follow_up: `/console/devices/${fp(n)}?tab=evidence`,
  ...extra,
});

describe('Review agent type', () => {
  let session: ConsoleSession, api: MockApi | undefined, original: string;
  beforeEach(() => {
    signInForTest();
    original = location.href;
    session = {
      enabled: true,
      permissions: ['view_agents', 'manage_agents'],
      cache: new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
    sinon.stub(Router, 'go').returns(true);
  });
  afterEach(() => {
    api?.restore();
    api = undefined;
    session.cache.dispose();
    setConsoleSession(null);
    window.history.replaceState(null, '', original);
    sinon.restore();
  });

  function routes(extra: MockRoute[] = [], current = decision): MockRoute[] {
    return [
      ...extra,
      {
        path: types,
        body: (call: RecordedCall) =>
          new URLSearchParams(call.search).get('count') === 'true'
            ? { ...scope, decision: current }
            : {
                devices: [
                  device(1, '2.1.3'),
                  device(2, '2.1.4'),
                  device(3, null),
                ],
                next_cursor: null,
              },
      },
      {
        path: history,
        body: {
          items: [
            {
              id: 'e1',
              created_at: '2026-12-15T10:00:00Z',
              agent_kind: 'claude_code',
              revision: 2,
              exact_version: null,
              previous_state: 'unknown',
              new_state: 'approved',
              min_version: null,
              blocked_versions: [],
              note: null,
              decided_by_user_id: 'former-user',
              decided_by: null,
            },
          ],
        },
      },
    ];
  }
  async function mount(): Promise<ShadowRoot> {
    const el = await fixture<DiscoveryTypeReview>(
      html`<discovery-type-review
        .session=${session}
        .address=${'/console/agents?reviewType=claude_code'}
      ></discovery-type-review>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => text(root).includes('Current decision'));
    return root;
  }
  const text = (root: ShadowRoot): string =>
    (root.textContent ?? '').replace(/\s+/g, ' ');
  const button = (root: ShadowRoot, label: string) =>
    [...root.querySelectorAll<HTMLElement>('sl-button')].find(
      (b) => b.textContent?.trim() === label
    )!;
  async function choose(root: ShadowRoot, label: string, release = '') {
    button(root, 'Choose decision').click();
    await waitUntil(() => !!root.querySelector('input[name=choice]'));
    const radio = [
      ...root.querySelectorAll<HTMLInputElement>('input[name=choice]'),
    ].find((r) => r.parentElement?.textContent?.includes(label))!;
    radio.click();
    radio.dispatchEvent(new Event('change'));
    await nextFrame();
    if (release) {
      const select = root.querySelector('select')!;
      select.value = release;
      select.dispatchEvent(new Event('change'));
      await nextFrame();
    }
    button(root, 'Review decision').click();
    await waitUntil(() => text(root).includes('What this allows'));
  }

  it('compares the exact release string, suffix included, and never guesses a missing version', () => {
    const pin = { ...none, release: '2.1.4' };
    expect(typeOutcome('Pin version', '2.1.4', pin)).to.equal('Allowed');
    expect(typeOutcome('Pin version', '2.1.4-beta', pin)).to.equal('Refused');
    expect(typeOutcome('Pin version', '2.1.3', pin)).to.equal('Refused');
    expect(typeOutcome('Pin version', null, pin)).to.equal('Cannot tell yet');
    expect(typeOutcome('Approve type', null, none)).to.equal('Cannot tell yet');
    expect(
      typeOutcome('Approve type', '2.1.3', { ...none, minimum: '2.1.4' })
    ).to.equal('Refused');
    expect(
      typeOutcome('Approve type', '2.1.10', { ...none, minimum: '2.1.4' })
    ).to.equal('Allowed');
    expect(
      typeOutcome('Approve type', '2.1.4', { ...none, excluded: ['2.1.*'] })
    ).to.equal('Refused');
    expect(typeOutcome('Deny type', '2.1.4', none)).to.equal('Refused');
    expect(typeOutcome('Reset decision', '2.1.4', none)).to.equal(
      'Needs a decision'
    );
    expect(compareVersions('2.10.0', '2.9.9')).to.be.greaterThan(0);
  });

  it('names every reported version, the unknown one and the historical actor on Scope', async () => {
    api = mockApi({ routes: routes() });
    const root = await mount();
    expect(text(root)).to.contain('Step 1 of 4 · Scope');
    expect(text(root)).to.contain('Version 2.1.3 · 1 machine');
    expect(text(root)).to.contain('Version 2.1.4 · 1 machine');
    expect(text(root)).to.contain('Version unknown · 1 machine');
    // The decision's actor has left the account; the revision keeps them.
    expect(text(root)).to.contain('Revision 2 · Former member');
    expect(text(root)).to.contain(
      'Software, agent identities, keys and tool access stay unchanged'
    );
  });

  it('pins one release: What this allows is type policy only, with three outcomes', async () => {
    api = mockApi({ routes: routes() });
    const root = await mount();
    await choose(root, 'Pin version', '2.1.4');
    const t = text(root);
    expect(t).to.contain('Type policy only');
    expect(t).to.contain(
      'Only version 2.1.4 will count as approved, including its exact suffix'
    );
    expect(t).to.contain(
      'Software stays installed. A later report confirms the actual version.'
    );
    expect(t).to.contain('No process stops and no key is revoked');
    const chips = [...root.querySelectorAll('sl-badge')].map((b) =>
      b.textContent?.trim()
    );
    expect(chips).to.include.members(['Allowed', 'Refused', 'Cannot tell yet']);
    expect(t).to.contain(
      'Version 2.1.4 on 1 machine. Tool access stays unchanged.'
    );
    expect(t).to.contain('1 machine has no version report.');
  });

  it('approve, deny and pin two releases send only a type decision: no stop or revocation', async () => {
    let revision = 2;
    const sent: Record<string, unknown>[] = [];
    api = mockApi({
      routes: routes([
        {
          path: approvals,
          method: 'PUT',
          body: ({ body }: RecordedCall) => {
            const b = body as Record<string, unknown>;
            sent.push(b);
            revision = (b.expected_revision as number) + 1;
            return {
              ...decision,
              ...b,
              revision,
              decided_by_user_id: 'self',
            };
          },
        },
      ]),
    });
    for (const [label, release] of [
      ['Approve type', ''],
      ['Deny type', ''],
      ['Pin version', '2.1.4'],
      ['Pin version', '2.1.3'],
    ]) {
      const root = await mount();
      await choose(root, label, release);
      button(root, 'Save type decision').click();
      await waitUntil(() => text(root).includes('Step 4 of 4 · Verify'));
      expect(text(root)).to.contain(
        'Check a later complete report for each device'
      );
    }
    expect(sent.map((b) => [b.approval_state, b.exact_version])).to.deep.equal([
      ['approved', null],
      ['unapproved', null],
      ['approved', '2.1.4'],
      ['approved', '2.1.3'],
    ]);
    for (const b of sent) {
      expect(Object.keys(b).sort()).to.deep.equal(
        [
          'approval_state',
          'blocked_versions',
          'evidence_revision',
          'exact_version',
          'expected_revision',
          'min_version',
          'note',
          'review_id',
        ].sort()
      );
    }
    // Only the decision endpoint was written: no key, process or device call.
    const writes = api.calls.filter(
      (c) => c.method !== 'GET' && c.path.startsWith('/api')
    );
    expect(writes.every((c) => c.path === approvals)).to.equal(true);
  });

  it('a revision conflict returns to Scope with a reason and rereads the devices', async () => {
    api = mockApi({
      routes: routes([
        {
          path: approvals,
          method: 'PUT',
          status: 409,
          body: { detail: 'This decision changed. Check the latest version.' },
        },
      ]),
    });
    const root = await mount();
    await choose(root, 'Deny type');
    const reads = api.callsTo(types).length;
    button(root, 'Save type decision').click();
    await waitUntil(() => text(root).includes('This decision changed'));
    expect(text(root)).to.contain('Step 1 of 4 · Scope');
    await waitUntil(() => api!.callsTo(types).length > reads);
  });

  it('Verify offers Ask owner to update on mismatches and keeps evidence links by fingerprint', async () => {
    api = mockApi({
      routes: routes([
        {
          path: approvals,
          method: 'PUT',
          body: ({ body }: RecordedCall) => ({
            ...decision,
            ...(body as object),
            revision: 3,
          }),
        },
        {
          path: types,
          body: (call: RecordedCall) =>
            new URLSearchParams(call.search).get('count') === 'true'
              ? scope
              : {
                  devices: [
                    device(1, '2.1.3', {
                      verification: 'not_allowed',
                      complete_version: '2.1.3',
                    }),
                    device(2, '2.1.4', {
                      verification: 'approved',
                      complete_version: '2.1.4',
                    }),
                    device(3, null),
                  ],
                  next_cursor: null,
                },
        },
      ]),
    });
    const root = await mount();
    await choose(root, 'Pin version', '2.1.4');
    button(root, 'Save type decision').click();
    await waitUntil(() => text(root).includes('Step 4 of 4 · Verify'));
    await waitUntil(() =>
      text(root).includes('Later report is outside the decision')
    );
    expect(text(root)).to.contain('Later report matches the decision');
    expect(text(root)).to.contain('Waiting for a later complete report');
    const ask = [...root.querySelectorAll<HTMLAnchorElement>('a')].filter((a) =>
      a.textContent?.includes('Ask owner to update')
    );
    expect(ask.map((a) => a.getAttribute('href'))).to.deep.equal([
      `/console/devices/${fp(1)}?tab=evidence`,
      `/console/devices/${fp(3)}?tab=evidence`,
    ]);
  });

  it('empty: no installations offers Onboard agents and no save', async () => {
    api = mockApi({
      routes: [
        {
          path: types,
          body: (call: RecordedCall) =>
            new URLSearchParams(call.search).get('count') === 'true'
              ? {
                  ...scope,
                  total: 0,
                  device_count: 0,
                  impact: [],
                  releases: [],
                }
              : { devices: [], next_cursor: null },
        },
        { path: history, body: { items: [] } },
      ],
    });
    const root = await mount();
    expect(text(root)).to.contain('Onboard agents to see the versions in use');
    expect(root.querySelector('a[href="/console/agents?dialog=onboard"]')).to
      .exist;
    expect(button(root, 'Choose decision')).to.equal(undefined);
  });

  it('a viewer sees the scope but cannot save', async () => {
    session.permissions = ['view_agents'];
    api = mockApi({ routes: routes() });
    const root = await mount();
    expect(text(root)).to.contain('Version 2.1.4');
    expect(button(root, 'Choose decision')).to.equal(undefined);
  });
});
