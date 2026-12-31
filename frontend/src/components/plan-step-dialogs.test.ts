import {
  expect,
  fixture,
  html,
  waitUntil,
  oneEvent,
  aTimeout,
} from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { PLAN_CHANGED_EVENT, type PlanStep } from '../console-plan-api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import './plan-step-dialogs';

const grants = [
  'manage_account',
  'manage_tools',
  'manage_policies',
  'view_tools',
  'view_policies',
  'view_mcp_servers',
  'view_approvals',
];
const step: PlanStep = {
  key: 'controls',
  state: 'todo',
  evidence: '',
  revision: 1,
  href: null,
  facts: { controls: { rule: false, budget: true, check: false } },
};
const server = {
  id: 'records',
  name: 'Records',
  status: 'active',
  account_id: 'account',
  tool_count: 3,
};
const inventory = ['list_items', 'edit_item', 'get_unknown'].map((name, i) => ({
  source: 'mcp',
  source_id: server.id,
  name,
  is_enabled: true,
  read_only_hint: [true, false, null][i],
  access_rules:
    i === 1
      ? [
          {
            id: 'current',
            is_enabled: true,
            action: 'allow',
            condition_expression: 'true',
          },
        ]
      : [],
}));

function button(root: ShadowRoot, label: string): HTMLElement | undefined {
  return [...root.querySelectorAll<HTMLElement>('sl-button')].find(
    (b) => b.textContent!.trim() === label
  );
}

describe('Rollout plan · Controls · Rules preset', () => {
  let cache: ConsoleReadCache;
  let profile: Record<string, unknown>;
  let tools: typeof inventory;
  let workflows: unknown[];
  let posts: { path: string; body: Record<string, unknown> }[];
  let saveChanges: boolean;
  let delay: Promise<void> | undefined;
  let target: typeof server;
  let suggestionServer: string;
  let suggestionReply: Record<string, unknown>;
  let host: HTMLElement;
  let root: ShadowRoot;
  const session = (permissions: string[] | null = grants): void =>
    setConsoleSession({ enabled: true, permissions, cache });

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    setNewConsoleForTest(true);
    cache = new ConsoleReadCache({
      scope: 'test',
      effectivePerson: 'member',
      person: 'person',
      account: 'account',
      accessRevision: 'one',
    });
    session();
    profile = {
      id: 'member',
      account_id: 'account',
      person_id: 'person',
      permissions: grants,
    };
    tools = structuredClone(inventory);
    target = { ...server };
    saveChanges = true;
    delay = undefined;
    suggestionServer = server.id;
    suggestionReply = {};
    workflows = [];
    posts = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
      if (init?.method && init.method !== 'GET') {
        const body = JSON.parse(String(init.body));
        posts.push({ path, body });
        if (path.endsWith('/records/rule-suggestions'))
          return Response.json({
            server_id: suggestionServer,
            server_label: server.name,
            has_tools: true,
            rules: [
              {
                tool: 'get_unknown',
                id: 'hold',
                sentence: 'Hold for approval.',
                action: 'require_approval',
                ticked: true,
              },
            ],
            checks: [],
            otherwise_line: 'Other tools keep their rules.',
            ...suggestionReply,
          });
        if (path.endsWith('/records/rule-suggestions/save')) {
          if (saveChanges)
            for (const rule of body.rules) {
              const tool = tools.find((t) => t.name === rule.tool)!;
              tool.access_rules = [
                {
                  id: 'rule',
                  action: rule.action,
                  is_enabled: true,
                  condition_expression: 'true',
                },
              ];
            }
          return Response.json({
            results: body.rules.map((r: object) => ({
              ...r,
              status: 'created',
            })),
          });
        }
      }
      if (path.endsWith('/targets/approve'))
        return Response.json({
          items: [{ id: server.id, name: server.name }],
          total: 1,
        });
      if (path.endsWith('/console/inbox/count'))
        return Response.json({ waiting: 0 });
      if (path.endsWith('/auth/users/me')) return Response.json(profile);
      if (path.endsWith('/mcp-servers')) return Response.json([target]);
      if (path.endsWith('/tools/summary')) return Response.json(tools);
      if (path.endsWith('/approval-routes')) {
        await delay;
        return Response.json(workflows);
      }
      return Response.json({}, { status: 403 });
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.clear();
    invalidateApiCaches();
    sinon.restore();
  });
  async function open(): Promise<void> {
    host = await fixture(
      html`<plan-step-dialogs .steps=${[step]}></plan-step-dialogs>`
    );
    root = host.shadowRoot!;
    host.dispatchEvent(new CustomEvent('plan-controls', { detail: step }));
    await waitUntil(() => root.querySelector('sl-drawer[open]'));
  }
  async function pick(): Promise<void> {
    await open();
    button(root, 'Choose rules')!.click();
    await waitUntil(() => root.querySelector('plan-target'));
    const picker = root.querySelector('plan-target')!.shadowRoot!;
    picker.querySelector<HTMLButtonElement>('.link')!.click();
    const radio = (): HTMLInputElement | null | undefined =>
      picker
        .querySelector('plan-target-options')
        ?.shadowRoot?.querySelector('input[type=radio]');
    await waitUntil(radio);
    radio()!.click();
    await waitUntil(
      () => !button(picker, 'Continue')?.hasAttribute('disabled')
    );
    button(picker, 'Continue')!.click();
    await waitUntil(
      () =>
        root.querySelector('server-rule-suggestions') ||
        button(root, 'Request suggestions') ||
        button(root, 'Reload tools')
    );
  }
  it('keeps selection inert and shows the complete strict split with the route warning', async () => {
    await pick();
    expect(!!root.querySelector('server-rule-suggestions')).to.equal(false);
    expect(posts).to.be.empty;
    expect(root.textContent).to.contain('Run without approval (1)');
    expect(root.textContent).to.contain('Need approval (2)');
    expect(root.textContent).to.contain('get_unknown');
    expect(root.textContent).to.contain('Existing rules to replace');
    expect(root.textContent).to.contain('block calls');
    expect(button(root, 'Apply preset')).to.exist;
  });
  for (const missing of grants) {
    it('withholds the chooser without ' + missing, async () => {
      session(grants.filter((p) => p !== missing));
      await open();
      expect(!!button(root, 'Choose rules')).to.equal(false);
      expect(posts).to.be.empty;
    });
  }
  for (const mode of [
    'unset',
    'off',
    'no session',
    'empty grants',
    'unresolved',
    'other scope',
  ]) {
    it('never enters Rules with ' + mode, async () => {
      if (mode === 'unset') resetConsolePreferencesForTest();
      if (mode === 'off') setNewConsoleForTest(false);
      if (mode === 'no session') setConsoleSession(null);
      if (mode === 'empty grants') session([]);
      if (mode === 'unresolved') session(null);
      if (mode === 'other scope') {
        cache = new ConsoleReadCache({ ...cache.scope, scope: 'other' });
        session();
      }
      await open();
      expect(!!button(root, 'Choose rules')).to.equal(false);
      expect(posts).to.be.empty;
    });
  }

  it('uses the entire reviewed server once, then rereads plan evidence in the same drawer', async () => {
    await pick();
    const refreshed = oneEvent(window, PLAN_CHANGED_EVENT);
    const apply = button(root, 'Apply preset')!;
    apply.click();
    apply.click();
    await waitUntil(() => !!button(root, 'Choose rules'));
    await refreshed;
    expect(posts).to.deep.equal([
      {
        path: '/api/v1/mcp-servers/records/rule-suggestions/save',
        body: {
          read_only_preset: true,
          preset_review: {
            list_items: { hint: true, choice: 'default' },
            edit_item: { hint: false, choice: 'default' },
            get_unknown: { hint: null, choice: 'default' },
          },
          rules: [
            { tool: 'list_items', action: 'allow' },
            { tool: 'edit_item', action: 'require_approval' },
            { tool: 'get_unknown', action: 'require_approval' },
          ],
          expected_rules: {
            list_items: null,
            edit_item: { id: 'current', action: 'allow' },
            get_unknown: null,
          },
        },
      },
    ]);
    expect(!!root.querySelector('sl-drawer[open]')).to.equal(true);
    expect(root.querySelector('.evidence')?.textContent).to.contain(
      'Not in place yet.'
    );
  });

  it('retries only the read when saved rules are not visible', async () => {
    await pick();
    saveChanges = false;
    button(root, 'Apply preset')!.click();
    await waitUntil(() => button(root, 'Reload tools'));
    expect(!!button(root, 'Apply preset')).to.equal(false);
    button(root, 'Reload tools')!.click();
    await aTimeout(30);
    expect(posts).to.have.length(1);
    expect(!!button(root, 'Apply preset')).to.equal(false);
  });

  for (const missing of [
    'manage_tools',
    'manage_policies',
    'view_mcp_servers',
    'view_tools',
    'view_approvals',
    'view_policies',
  ]) {
    it(
      'rechecks ' + missing + ' after review and retires a stale Apply',
      async () => {
        await pick();
        profile.permissions = grants.filter((p) => p !== missing);
        const apply = button(root, 'Apply preset')!;
        apply.click();
        await waitUntil(() => button(root, 'Reload tools'));
        apply.click();
        expect(!!button(root, 'Apply preset')).to.equal(false);
        expect(posts).to.be.empty;
      }
    );
  }

  it('refuses a different principal on the first read', async () => {
    profile.person_id = 'another';
    await pick();
    expect(!!button(root, 'Apply preset')).to.equal(false);
    expect(!!button(root, 'Request suggestions')).to.equal(false);
    expect(posts).to.be.empty;
  });

  it('requires a new review if the route or a hint changes', async () => {
    await pick();
    workflows = [{ id: 'review', name: 'Review queue', is_default: true }];
    button(root, 'Apply preset')!.click();
    await waitUntil(() => root.textContent?.includes('Tool access changed'));
    expect(root.textContent).not.to.contain('block calls');
    tools[0].read_only_hint = false;
    button(root, 'Apply preset')!.click();
    await waitUntil(() => root.textContent?.includes('Need approval (3)'));
    expect(posts).to.be.empty;
  });

  it('does not replace a required approval with an Allow', async () => {
    tools[0].access_rules = [
      { ...tools[1].access_rules[0], id: 'held', action: 'require_approval' },
    ];
    await pick();
    expect(root.textContent).to.contain('Existing rules to review');
    expect(!!button(root, 'Apply preset')).to.equal(false);
    expect(posts).to.be.empty;
  });

  for (const kind of [
    'shared',
    'inactive',
    'disconnected',
    'incomplete',
    'unscanned',
  ]) {
    it('refuses ' + kind + ' discovery', async () => {
      Object.assign(
        target,
        {
          shared: { is_shared: true },
          inactive: { status: 'disabled' },
          disconnected: {
            auth_type: 'oauth',
            connection_state: 'disconnected',
            member_connection_state: 'connected',
          },
          incomplete: { tool_count: 4 },
          unscanned: { last_scan_at: null },
        }[kind]
      );
      await pick();
      expect(!!button(root, 'Apply preset')).to.equal(false);
      expect(!!button(root, 'Request suggestions')).to.equal(false);
      expect(posts).to.be.empty;
    });
  }

  for (const reason of [
    'Cancel',
    'Close',
    'scope disposal',
    'changed token',
    'lost permission',
    'Classic',
  ]) {
    it('abandons pending confirmation on ' + reason, async () => {
      await pick();
      let resume!: () => void;
      delay = new Promise((resolve) => (resume = resolve));
      button(root, 'Apply preset')!.click();
      await waitUntil(() =>
        button(root, 'Apply preset')?.hasAttribute('loading')
      );
      if (reason === 'scope disposal') cache.dispose();
      else if (reason === 'changed token')
        localStorage.setItem('accessToken', 'other');
      else if (reason === 'lost permission') session([]);
      else if (reason === 'Classic') setNewConsoleForTest(false);
      else button(root, reason)!.click();
      resume();
      await aTimeout(40);
      expect(posts).to.be.empty;
      expect(!!button(root, 'Apply preset')).to.equal(false);
    });
  }

  async function ask(): Promise<ShadowRoot> {
    const request = button(root, 'Request suggestions')!;
    request.click();
    request.click();
    await waitUntil(() =>
      root
        .querySelector('server-rule-suggestions')
        ?.shadowRoot?.querySelector(
          '[data-testid=suggestions-save], [role=alert]'
        )
    );
    return root.querySelector('server-rule-suggestions')!.shadowRoot!;
  }

  it('offers Ask for all, advanced rules and optional drafts without hints', async () => {
    tools.forEach((tool) => (tool.read_only_hint = null));
    await pick();
    expect(root.textContent).to.contain('Ask for all');
    expect(button(root, 'Apply preset')).to.exist;
    expect(root.querySelector('.rule-review a')?.getAttribute('href')).to.equal(
      '/console/tools?editor=advanced&server=records'
    );
    expect(posts).to.be.empty;
    const draft = await ask();
    expect(draft.textContent).to.contain('Hold for approval.');
    expect(posts.map((p) => p.path)).to.deep.equal([
      '/api/v1/mcp-servers/records/rule-suggestions',
    ]);
    button(root, 'Back')!.click();
    await waitUntil(() => button(root, 'Request suggestions'));
    button(root, 'Close')!.click();
    await waitUntil(() => button(root, 'Choose rules'));
    button(root, 'Choose rules')!.click();
    await aTimeout(30);
    expect(posts).to.have.length(1);
    expect(!!root.querySelector('server-rule-suggestions')).to.equal(false);
  });

  it('rechecks the grants before an explicit request', async () => {
    await pick();
    profile.permissions = [];
    button(root, 'Request suggestions')!.click();
    await waitUntil(() => button(root, 'Reload tools'));
    expect(posts).to.be.empty;
  });

  it('removes controls when the step changes during review', async () => {
    await pick();
    const apply = button(root, 'Apply preset')!;
    Object.assign(host, { steps: [{ ...step, revision: 2 }] });
    await waitUntil(() => !button(root, 'Apply preset'));
    apply.click();
    expect(posts).to.be.empty;
  });

  it('rejects missing permissions in a fresh profile', async () => {
    delete profile.permissions;
    await pick();
    expect(!!button(root, 'Reload tools')).to.equal(true);
    expect(posts).to.be.empty;
  });

  it('keeps a failed workflow read separate from no default', async () => {
    workflows = [null];
    await pick();
    expect(!!button(root, 'Reload tools')).to.equal(true);
    expect(!!button(root, 'Apply preset')).to.equal(false);
    expect(posts).to.be.empty;
  });

  it('prevents a draft from weakening an existing approval', async () => {
    tools[2].access_rules = [
      { ...tools[1].access_rules[0], id: 'held', action: 'require_approval' },
    ];
    suggestionReply = {
      rules: [
        {
          tool: 'get_unknown',
          id: 'allow',
          sentence: 'Allow every call.',
          action: 'allow',
          ticked: true,
        },
      ],
    };
    await pick();
    const draft = await ask();
    button(draft, 'Add rule')!.click();
    await waitUntil(() => draft.querySelector('[role=alert]'));
    expect(posts).to.have.length(1);
  });

  it('keeps inspection writes out of an explicit suggestion request', async () => {
    suggestionReply = {
      code_presets: [{ name: 'Inspection', rules: [], checks: [] }],
    };
    await pick();
    const draft = await ask();
    expect(!!draft.querySelector('code-rule-presets')).to.equal(false);
    expect(!!button(draft, 'Not now')).to.equal(false);
    expect(posts).to.have.length(1);
  });

  it('refuses incomplete coverage in an optional draft', async () => {
    suggestionReply = {
      tool_class: 'writes',
      total_tools: 3,
      checked_tools: 2,
    };
    await pick();
    const draft = await ask();
    expect(!!button(draft, 'Add rule')).to.equal(false);
    expect(posts).to.have.length(1);
  });

  it('rejects suggestions for a different server', async () => {
    await pick();
    suggestionServer = 'another';
    const draft = await ask();
    expect(!!button(draft, 'Add rule')).to.equal(false);
    expect(posts).to.have.length(1);
  });

  it('saves only an explicitly requested and reviewed suggestion once', async () => {
    await pick();
    const draft = await ask();
    const add = button(draft, 'Add rule')!;
    add.click();
    add.click();
    await waitUntil(() => button(root, 'Choose rules'));
    expect(posts).to.have.length(2);
    expect(posts[1].body).to.deep.equal({
      rules: [{ tool: 'get_unknown', action: 'require_approval' }],
    });
  });

  for (const missing of ['manage_tools', 'manage_policies', 'view_approvals']) {
    it('retires optional suggestions on loss of ' + missing, async () => {
      await pick();
      const draft = await ask();
      profile.permissions = grants.filter((p) => p !== missing);
      const add = button(draft, 'Add rule')!;
      add.click();
      add.click();
      await waitUntil(() => button(root, 'Reload tools'));
      expect(posts).to.have.length(1);
      expect(!!root.querySelector('server-rule-suggestions')).to.equal(false);
    });
  }
});
