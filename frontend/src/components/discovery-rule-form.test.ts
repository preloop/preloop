import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { setViewport, sendKeys, emulateMedia } from '@web/test-runner-commands';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import { pageTitle } from '../utils/page-title';
import {
  mockApi,
  signInForTest,
  type MockApi,
  type RecordedCall,
} from '../test-helpers/capability-api';
import './discovery-rule-form';
import './device-evidence';
import './discovery-type-review';

const path = '/api/v1/agents/discovery-rule',
  fp = 'a'.repeat(64);
const proof = '/api/v1/agents/discovery-devices/' + fp;
const draft = {
  enabled: false,
  mode: 'review',
  agent_kinds: ['claude_code'],
  extension_kinds: ['skill'],
  workflow_id: null,
  include_backlog: false,
};
const initial = {
  draft,
  agent_kinds: ['claude_code'],
  workflows: [],
  waiting: 0,
  failed: 1,
  missing: 1,
  revision: 0,
};
const impact = {
  revision: 0,
  token: 'preview',
  options: { deliver_to_devices: true },
  reviewers: [],
  organizations: [],
  backlog: 212,
  waiting: 0,
  machines: 30,
};
const find = (root: ShadowRoot, text: string): HTMLElement | undefined =>
  [...root.querySelectorAll<HTMLElement>('sl-button')].find(
    (b) => b.textContent?.trim().replace(/\s+/g, ' ') === text
  );
async function click(root: ShadowRoot, text: string): Promise<void> {
  await waitUntil(
    () => !!find(root, text) && !find(root, text)!.hasAttribute('disabled')
  );
  find(root, text)!.click();
  await nextFrame();
}

describe('Discovery rules and follow-up', () => {
  let session: ConsoleSession, api: MockApi;
  const originalTitle = document.title;
  beforeEach(() => {
    signInForTest();
    session = {
      enabled: true,
      permissions: ['manage_agents', 'view_agents'],
      cache: new ConsoleReadCache({
        person: 'operator',
        effectivePerson: 'operator',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
  });
  afterEach(() => {
    document.title = originalTitle;
    session.cache.dispose();
    setConsoleSession(null);
    api?.restore();
    localStorage.clear();
  });
  async function form(): Promise<ShadowRoot> {
    const el = await fixture(
      html`<discovery-rule-form .session=${session}></discovery-rule-form>`
    );
    return el.shadowRoot!;
  }
  for (const moveFocus of [false, true])
    it(`keeps ${moveFocus ? 'link' : 'heading'} focus as the discovery rule loads`, async () => {
      api = mockApi({
        routes: [
          { path, body: initial },
          { path: path + '/preview', method: 'POST', body: impact },
        ],
      });
      let resume!: () => void;
      const paused = new Promise<void>((resolve) => (resume = resolve));
      api.stub.onFirstCall().callsFake(async () => {
        await paused;
        return Response.json(initial);
      });
      const root = await form();
      const heading = root.querySelector('h1')!;
      expect(document.title).to.equal(
        pageTitle('New extensions need approval')
      );
      expect(root.activeElement).to.equal(heading);
      const target = moveFocus ? root.querySelector('a')! : heading;
      target.focus();
      resume();
      await waitUntil(() => !!root.querySelector('input'));
      expect(root.activeElement).to.equal(target);
    });
  for (const refused of [false, true])
    it(
      refused
        ? 'keeps a stale write unconfirmed'
        : 'requires opt-in, a preview and a matching readback',
      async () => {
        let rule = initial;
        api = mockApi({
          routes: [
            { path, body: () => rule },
            {
              path: path + '/preview',
              method: 'POST',
              body: () => ({ ...impact, revision: rule.revision }),
            },
            {
              path,
              method: 'PUT',
              status: refused ? 409 : 200,
              body: ({ body }: RecordedCall) =>
                refused
                  ? { detail: 'Review again' }
                  : (rule = {
                      ...rule,
                      revision: 1,
                      draft: (body as typeof initial).draft,
                    }),
            },
          ],
        });
        await setViewport({ width: 390, height: 844 });
        await emulateMedia({ reducedMotion: 'reduce' });
        const root = await form();
        await waitUntil(() => !!root.querySelector('input'));
        const toggle = root.querySelector<HTMLInputElement>('input')!;
        expect(toggle.checked).to.equal(false);
        toggle.focus();
        await sendKeys({ press: 'Space' });
        await click(root, 'Review changes');
        expect(root.activeElement?.id).to.equal('confirm');
        expect(root.textContent).to.include('Leave out');
        expect(api.callsTo(path, 'PUT')).to.have.length(0);
        await click(root, 'Enable rule');
        await waitUntil(
          () => !!root.querySelector('[role=alert],[role=status]')
        );
        expect(api.callsTo(path, 'PUT')[0].body).to.deep.equal({
          token: 'preview',
          draft: { ...draft, enabled: true },
        });
        expect(root.textContent).to.include(
          refused ? 'Review again' : 'Saved revision 1'
        );
        expect(api.callsTo(path).length).to.equal(refused ? 2 : 3);
      }
    );
  for (const [checkable, manual, line] of [
    [0, 0, '0 known definitions with a supported check · 0 need manual review'],
    [1, 1, '1 known definition with a supported check · 1 needs manual review'],
    [1, 3, '1 known definition with a supported check · 3 need manual review'],
    [
      4,
      1,
      '4 known definitions with a supported check · 1 needs manual review',
    ],
  ] as const)
    it(`counts ${checkable} checkable and ${manual} manual independently`, async () => {
      api = mockApi({
        routes: [
          {
            path,
            body: {
              ...initial,
              draft: { ...draft, enabled: true, mode: 'refuse' },
            },
          },
          {
            path: path + '/preview',
            method: 'POST',
            body: { ...impact, checkable, manual, examples: [] },
          },
        ],
      });
      const root = await form();
      const text = () => (root.textContent ?? '').replace(/\s+/g, ' ');
      await waitUntil(() => text().includes('known definition'));
      expect(text()).to.include(line);
    });
  for (const [machines, waiting, backlog, line] of [
    [
      0,
      0,
      0,
      '0 reporting machines · 0 existing reviews in scope · 0 other undecided items',
    ],
    [
      1,
      1,
      1,
      '1 reporting machine · 1 existing review in scope · 1 other undecided item',
    ],
    [
      1,
      3,
      2,
      '1 reporting machine · 3 existing reviews in scope · 2 other undecided items',
    ],
    [
      5,
      1,
      4,
      '5 reporting machines · 1 existing review in scope · 4 other undecided items',
    ],
    [
      2,
      6,
      1,
      '2 reporting machines · 6 existing reviews in scope · 1 other undecided item',
    ],
  ] as const)
    it(`counts ${machines} machines, ${waiting} reviews and ${backlog} items independently`, async () => {
      api = mockApi({
        routes: [
          { path, body: initial },
          {
            path: path + '/preview',
            method: 'POST',
            body: { ...impact, machines, waiting, backlog },
          },
        ],
      });
      const root = await form();
      const text = () => (root.textContent ?? '').replace(/\s+/g, ' ');
      await waitUntil(() => text().includes('reporting machine'));
      expect(text()).to.include(line);
    });
  it('clears a warm result and the draft on membership loss', async () => {
    api = mockApi({
      routes: [
        { path, body: initial },
        { path: path + '/preview', method: 'POST', body: impact },
      ],
    });
    const root = await form();
    await waitUntil(() => !!root.querySelector('input'));
    const warm = await form();
    expect(warm.textContent).to.include('New extensions need approval');
    session.cache.dispose();
    await nextFrame();
    expect(warm.querySelector('input')).to.equal(null);
    expect(root.textContent).to.include('cannot review');
  });
  it('avoids reads without permission', async () => {
    session.permissions = ['view_agents'];
    api = mockApi();
    expect((await form()).textContent).to.include('cannot review');
    expect(api.callsTo(path)).to.have.length(0);
  });
  it('does not claim assignment from another machine’s receipt', async () => {
    const assignment = { id: 'task', recipient_id: 'member', reason: 'failed' };
    const data = {
      fingerprint: fp,
      status: 'failed',
      gaps: ['failed'],
      recipients: [{ id: 'member', name: 'You', role: 'Owner' }],
      assignments: [],
      token: 'scope',
    };
    api = mockApi({
      routes: [
        { path: proof + '/evidence', body: data },
        {
          path: proof + '/follow-up',
          method: 'PUT',
          body: {
            ...assignment,
            fingerprint: 'b'.repeat(64),
            state: 'waiting',
          },
        },
      ],
    });
    const el = await fixture(
      html`<device-evidence
        .session=${session}
        .fingerprint=${fp}
      ></device-evidence>`
    );
    const root = el.shadowRoot!;
    await click(root, 'Assign to me · Owner');
    expect(api.callsTo(proof + '/follow-up')).to.have.length(0);
    await click(root, 'Send request');
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).to.include('could not be confirmed');
    expect(root.textContent).to.include('Write failed');
    expect(root.textContent).to.include('Cannot tell yet');
  });
  it('keeps type pages bounded and binds the exact suffix to the reviewed scope', async () => {
    const url = '/api/v1/agents/discovery-types/claude_code',
      save = '/api/v1/agents/agent-approvals/claude_code';
    const item = {
      agent_kind: 'claude_code',
      device_count: 11,
      total: 11,
      decision: null,
      releases: ['2.1-beta'],
      evidence_revision: 'scope',
    };
    api = mockApi({
      routes: [
        {
          path: url,
          body: ({ search }: RecordedCall) =>
            search.includes('count=true')
              ? item
              : {
                  devices: [
                    { device: fp, source: 'discovery', version: '2.1-beta' },
                  ],
                  next_cursor: 'next',
                },
        },
        {
          path: save,
          method: 'PUT',
          body: ({ body }: RecordedCall) => ({
            ...(body as object),
            agent_kind: 'claude_code',
            revision: 1,
          }),
        },
      ],
    });
    const el = await fixture(
      html`<discovery-type-review
        .session=${session}
        address="/console/agents?reviewType=claude_code&reviewId=one"
      ></discovery-type-review>`
    );
    const root = el.shadowRoot!;
    await click(root, 'Next devices');
    expect(
      api.callsTo(url).some((c) => c.search.includes('cursor=next'))
    ).to.equal(true);
    await click(root, 'Choose decision');
    root.querySelectorAll<HTMLInputElement>('input')[1].click();
    await nextFrame();
    const select = root.querySelector('select')!;
    select.value = '2.1-beta';
    select.dispatchEvent(new Event('change'));
    await nextFrame();
    await click(root, 'Review decision');
    expect(root.textContent).to.include(
      'Only version 2.1-beta will count as approved'
    );
    await click(root, 'Save type decision');
    expect(api.callsTo(save, 'PUT')[0].body).to.deep.include({
      exact_version: '2.1-beta',
      review_id: 'one',
      evidence_revision: 'scope',
      expected_revision: 0,
    });
  });
});
