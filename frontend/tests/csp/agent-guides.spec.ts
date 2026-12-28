/**
 * The Preloop agent takes a person to a form of the real console.
 *
 * Runs the production build and the real shell. Every form of the first set
 * is opened from a step card, and the server sees no write until the person
 * saves. The GitHub example leaves the console and comes back through a full
 * page load, as it does with the real GitHub.
 *
 * Run: npm run test:csp -- agent-guides.spec.ts
 */
import { expect, test, type Browser, type Page } from '@playwright/test';
import { fileURLToPath } from 'url';
import {
  DESTINATIONS,
  type DestinationSpec,
} from '../../src/services/console-destinations';
import { enforcedPolicy, startConsoleServer } from './csp-server';
import { sweepApi } from './sweep-api';

const DIST = fileURLToPath(new URL('../../dist-csp-sweep', import.meta.url));
const THREAD = '20000000-0000-4000-8000-000000000002';
const STEP = '40000000-0000-4000-8000-00000000000';
const PROJECT = '50000000-0000-4000-8000-000000000001';
const MARK = 'Filled by Preloop agent';
const WIDE = { width: 1600, height: 1000 };
const NARROW = { width: 390, height: 844 };

type Values = Record<string, string>;

/** Id, title and aliases, as the curated action list has them. */
const ACTIONS = [
  ['person.invite', 'Invite a person'],
  ['agent.add', 'Add an agent', 'agent.create'],
  ['server.connect', 'Connect a server'],
  ['rule.create', 'Write a rule'],
  ['flow.create', 'New flow'],
  ['review.setup', 'Set up review'],
  ['tracker.connect', 'Connect a tracker'],
  ['model.add', 'Add a model', 'model.create'],
];

const TRACKER = {
  id: 'tracker',
  tracker_type: 'github',
  is_active: true,
  is_valid: true,
  name: 'Example',
};

const REVIEWER = {
  id: 'preset',
  slug: 'pull-request-reviewer',
  name: 'Pull request reviewer',
  prompt_template: 'Review',
  agent_type: 'codex',
  agent_config: {},
  allowed_mcp_tools: [
    { name: 'get_pull_request' },
    { name: 'update_pull_request' },
  ],
  git_clone_config: { review_publication: { required: true } },
  webhook_config: { supersede_on_update: true },
};

/** An account budget with a warning at 80 and a limit of 100. */
const BUDGET = {
  id: '60000000-0000-4000-8000-000000000001',
  name: 'Account',
  scope: 'account',
  state: 'Active',
  period: 'monthly',
  current_spend_usd: 2,
  soft_limit_usd: 80,
  hard_limit_usd: 100,
  subject_type: 'account',
  version: '1',
  receipts: [],
  gaps: [],
};

/** Small lists in the shapes the pages under these forms read. */
const EMPTY: Record<string, unknown> = {
  '/work/trackers': { items: [], matched: 0, nextCursor: null },
  '/work/installations/4242/projects': [
    { id: 'web', identifier: 'example-org/web', name: 'web', readable: true },
  ],
  '/trackers': [TRACKER],
  '/organizations': {
    items: [{ id: 'org', tracker_id: 'tracker', name: 'example-org' }],
  },
  '/projects': [{ id: 'repo', name: 'web', organization_id: 'org' }],
  '/flows/presets/preset': REVIEWER,
  '/flows/review-setup/coverage': { events: [], repositories: [] },
  '/ai-models': [
    {
      id: 'model-1',
      name: 'Example model',
      provider_name: 'openai',
      executor_eligibility: { hosted: { eligible: true } },
    },
  ],
  '/ai-models/directory': {
    items: [],
    next_cursor: null,
    matched: 0,
    total: 0,
  },
  '/tool-sets': [],
  '/policies/model-io-rules': [],
  '/policies/sensitive-data/types': { types: [], default_types: [] },
  '/policies/sensitive-data/directory': { items: [], nextCursor: null },
  '/policies/classifiers/status': {
    enabled: true,
    classifiers: [],
    local_models: ['local-guard'],
  },
  '/policies/current': {
    text: "version: '1.0'\nmetadata: {name: Example}\n",
    baseline: 'base',
  },
  // JSON is YAML too.
  '/policies/export': {
    sensitive_data: { detectors: { classifiers: [{ name: 'request_guard' }] } },
  },
  '/auth/api-keys/inventory': [],
  '/tools': [],
  '/tools/rules': [],
  '/agents': { items: [], next_cursor: null, total: 0 },
  '/tool-sets/mine': { can_manage: true },
  '/tool-sets/callers': [],
  '/teams': { teams: [] },
  '/approval-routes': [],
  '/account/governance-defaults': {
    defaults: { native_tool_approvals: null },
  },
  '/auth/api-keys/inventory/count': { matched: 0, total: 0 },
  '/flows/new/choices': { items: [], matched: 0, next_cursor: null },
  '/flows/presets/summary': [REVIEWER],
  '/budget/page': { items: [], next_cursor: null },
  '/budget/count': { matched: 0, total: 0 },
  '/mcp-servers': [],
  '/mcp-servers/catalog': [],
  '/mcp-servers/inventory': {
    items: [],
    next_cursor: null,
    matched: 0,
    total: 0,
  },
  '/agents/directory': { items: [], next_cursor: null, matched: 0, total: 0 },
  '/agents/discovery-summary': { agents: 0, machines: 0, definitions: 0 },
  '/chat/connections': { connections: [], can_manage: true },
  '/chat/setup/providers': { providers: [] },
};

interface World {
  /** Events of the stored conversation. */
  events: Record<string, unknown>;
  installed: boolean;
  writes: string[];
  replies: Record<string, unknown>;
}

function step(
  position: number,
  destination: string,
  fields: Values = {},
  extra: Record<string, unknown> = {}
) {
  return {
    id: STEP + position,
    destination,
    state: 'open',
    fields: Object.entries(fields).map(([name, value]) => ({
      name,
      label: name,
      value,
      shown: value,
    })),
    withheld: [],
    never: null,
    sentence: 'Check the form, then save it.',
    line: '',
    position,
    total: 1,
    move: false,
    ...extra,
  };
}

function conversation(
  steps: unknown[],
  extra: Record<string, unknown> = {}
): Record<string, unknown> {
  return {
    conversation_id: THREAD,
    session_id: 'thread-' + THREAD,
    state: 'waiting',
    notice: '',
    turns: 1,
    max_turns: 30,
    idle_deadline: null,
    pending_turn: false,
    messages: [
      {
        id: 'message-1',
        turn: 1,
        input_source: 'typed',
        text: 'I want my GitHub issues in Preloop.',
        answer: 'I can take you to the right form.',
        status: 'completed',
      },
    ],
    holds: [],
    changes: [],
    forms: [],
    verdicts: [],
    guide: {
      turn: 1,
      revision: 'steps-1',
      steps,
      expired: false,
      can_continue: false,
    },
    revision: 'events-1',
    review_scope: 'scope-1',
    can_propose: false,
    ...extra,
  };
}

const installation = {
  id: 'installation-1',
  installation_id: 4242,
  target_type: 'Organization',
  target_id: 7,
  target_login: 'example-org',
  permissions: {},
  repository_selection: 'all',
  is_suspended: false,
};

function api(world: World): (pathname: string, method: string) => unknown {
  const base = sweepApi(true);
  return (pathname, method) => {
    if (method !== 'GET') world.writes.push(`${method} ${pathname}`);
    if (pathname in world.replies) return world.replies[pathname];
    switch (pathname) {
      case '/api/v1/features': {
        const body = base(pathname) as { features: Record<string, boolean> };
        return {
          ...body,
          features: {
            ...body.features,
            preloop_agent: true,
            github_app: true,
            user_management: true,
            policies_console: true,
          },
        };
      }
      case '/api/v1/actions':
        return {
          version: 2,
          visibility_revision: 'one',
          $defs: {},
          actions: ACTIONS.map(([id, title, ...aliases]) => ({
            id,
            title,
            phrases: [],
            aliases,
            addable: true,
          })),
        };
      case '/api/v1/agent/eligibility':
        return {
          account: 'Example',
          available: true,
          reason: 'available',
          enabled: true,
          can_manage: false,
          can_models: true,
          can_choose_model: true,
          can_audit: true,
          flow_id: PROJECT,
          model_id: 'model-1',
          model: 'Example model',
          daily_usd: 5,
          remaining_usd: 4.96,
        };
      case `/api/v1/agent/conversations/${THREAD}/events`:
        return world.events;
      case '/api/v1/trackers/auth-methods':
        return {
          methods: ['api_token', 'github_app'],
          github_app_configured: true,
        };
      case '/api/v1/github/installations':
        return { installations: world.installed ? [installation] : [] };
      case '/api/v1/auth/github/authorize':
        return {
          authorization_url:
            'https://github.com/apps/example/installations/new?state=one',
          state: 'one',
        };
      default:
        return EMPTY[pathname.replace('/api/v1', '')] ?? base(pathname);
    }
  };
}

async function open(
  browser: Browser,
  events: Record<string, unknown>,
  size = WIDE,
  replies: Record<string, unknown> = {}
) {
  const world: World = { events, installed: false, writes: [], replies };
  const site = await startConsoleServer({
    dist: DIST,
    policy: enforcedPolicy(),
    api: api(world),
  });
  const phone = size.width < 768;
  const context = await browser.newContext({
    viewport: size,
    hasTouch: phone,
    isMobile: phone,
    colorScheme: 'dark',
  });
  await context.addInitScript(() => {
    localStorage.setItem('accessToken', 'agent-guides-synthetic-token');
    localStorage.setItem('dashboard_welcome_dismissed', 'true');
  });
  const page = await context.newPage();
  // GitHub, as a redirect back. Nothing leaves this computer.
  await page.route('https://github.com/**', (route) => {
    world.installed = true;
    return route.fulfill({
      status: 302,
      headers: {
        location:
          site.origin +
          '/console/flows/trackers?github_installation_id=4242' +
          '&target_login=example-org&state=one',
      },
    });
  });
  await page.goto(site.origin + '/console');
  const panel = page.locator('preloop-agent-panel');
  await expect(panel).toBeAttached();
  await panel.evaluate((element, conversation) => {
    const { scope } = element as HTMLElement & { scope: string };
    sessionStorage.setItem(
      'preloop-agent-thread',
      JSON.stringify({ scope, conversation, open: true })
    );
  }, THREAD);
  // The conversation comes back with the page.
  await page.reload();
  await expect(panel.locator('aside')).toBeVisible();
  world.writes.length = 0;
  return {
    page,
    world,
    close: async () => {
      await context.close();
      await site.close();
    },
  };
}

const form = (page: Page, id: string) =>
  page.locator(`[data-agent-form="${id}"]`).first();

/** What one named control holds, in the words a person reads or its value. */
function value(page: Page, id: string, field: string): Promise<string> {
  return form(page, id)
    .locator(`[data-agent-field="${field}"]`)
    .first()
    .evaluate((control: HTMLElement & { value?: unknown }) =>
      typeof control.value === 'string'
        ? control.value
        : (control.textContent ?? '').replace(/\s+/g, ' ').trim()
    );
}

/** Each form of the first set, with what a step may put into it. */
const FORMS: {
  destination: string;
  fields: Values;
  shown?: Values;
  /** What the person presses first, where a later step holds the field. */
  press?: string;
  /** Ids of existing objects, and what the server says about them. */
  chosen?: Values;
  replies?: Record<string, unknown>;
  /** The draft is there again after a reload, not what is stored. */
  reload?: boolean;
}[] = [
  {
    destination: 'draft.tracker.connect',
    fields: { provider: 'gitlab', name: 'Support issues' },
  },
  {
    destination: 'draft.github.connect',
    fields: {},
    shown: { provider: 'github' },
  },
  {
    destination: 'draft.person.invite',
    fields: { email: 'jane.doe@example.com' },
  },
  { destination: 'draft.review.setup', fields: { repository: 'web' } },
  {
    destination: 'draft.flow.create',
    fields: { name: 'Weekly triage' },
    press: 'Start blank',
  },
  {
    destination: 'draft.model.add',
    fields: { provider: 'OpenAI' },
    shown: { provider: 'openai' },
  },
  {
    destination: 'draft.server.connect',
    fields: { name: 'Example server' },
    press: 'Custom server',
  },
  { destination: 'draft.agent.add', fields: { name: 'Example agent' } },
  {
    destination: 'draft.key.issue',
    fields: { name: 'Nightly job', expiry: '90days' },
    shown: { name: 'Nightly job', expiry: '90' },
  },
  { destination: 'draft.classifier.add', fields: {} },
  { destination: 'draft.rule.model', fields: {} },
  {
    destination: 'draft.budget.set',
    fields: { applies_to: 'account', limit_usd: '25' },
  },
  {
    destination: 'draft.budget.edit',
    fields: { budget: 'Account, monthly', limit_usd: '50', warn_usd: '40' },
    shown: { limit_usd: '50', warn_usd: '40' },
    chosen: { budget: BUDGET.id },
    replies: {
      '/api/v1/budget/page': { items: [BUDGET], next_cursor: null },
      '/api/v1/budget/count': { matched: 1, total: 1 },
    },
    reload: true,
  },
  { destination: 'draft.rule.create', fields: { description: 'Ask first' } },
  { destination: 'draft.chat.connect', fields: { provider: 'slack' } },
];

test('covers every form of the registry', () => {
  expect(
    [...FORMS.map((row) => row.destination), 'draft.emergency.stop'].sort()
  ).toEqual(
    Object.keys(DESTINATIONS)
      .filter((id) => id.startsWith('draft.'))
      .sort()
  );
});

for (const {
  destination,
  fields,
  shown,
  press,
  chosen,
  replies,
  reload,
} of FORMS) {
  test(`opens ${destination} from a step, marks what it filled and writes nothing`, async ({
    browser,
  }) => {
    const { page, world, close } = await open(
      browser,
      conversation([step(1, destination, fields, chosen ? { chosen } : {})]),
      WIDE,
      replies
    );
    const id = DESTINATIONS[destination as keyof typeof DESTINATIONS].form!;
    const name = id === 'github.connect' ? 'tracker.connect' : id;
    await page.getByTestId('agent-step-open').click();
    await expect(form(page, name)).toBeAttached();
    if (press)
      await form(page, name)
        .getByRole('button', { name: press })
        .first()
        .click();
    const filled = async () => {
      for (const [field, wanted] of Object.entries(shown ?? fields)) {
        await expect(
          form(page, name).locator(`[data-agent-filled="${field}"]`)
        ).toHaveText(MARK);
        expect.soft(await value(page, name, field), field).toContain(wanted);
      }
    };
    await filled();
    if (reload) {
      await page.reload();
      await filled();
    }
    // The answer and the card name the buttons this form really has.
    const spec = DESTINATIONS[
      destination as keyof typeof DESTINATIONS
    ] as DestinationSpec;
    if (spec.next)
      await expect
        .soft(
          page.getByRole('button', { name: spec.next, exact: true }).first()
        )
        .toBeVisible();
    if (spec.steps)
      await expect
        .soft(page.getByText(new RegExp(`of ${spec.steps}\\b`)).first())
        .toBeVisible();
    // Long enough for a form that would save or check by itself.
    await page.waitForTimeout(400);
    expect(world.writes).toEqual([]);
    if (process.env.AGENT_SHOTS)
      await page.screenshot({
        path: `${process.env.AGENT_SHOTS}/${destination}.png`,
      });
    await close();
  });
}

test('a value the person changes keeps their words and loses its mark', async ({
  browser,
}) => {
  const { page, world, close } = await open(
    browser,
    conversation([
      step(1, 'draft.tracker.connect', { provider: 'gitlab', name: 'Support' }),
    ])
  );
  await page.getByTestId('agent-step-open').click();
  const tracker = form(page, 'tracker.connect');
  await expect(tracker.locator('[data-agent-filled]')).toHaveCount(2);
  // The secret stays empty and is where the person goes on.
  const secret = tracker.locator('sl-input[type=password]');
  await expect(secret.locator('input')).toBeFocused();
  expect(await secret.evaluate((el: HTMLInputElement) => el.value)).toBe('');
  await tracker.locator('[data-agent-field="name"] input').fill('My own name');
  await expect(tracker.locator('[data-agent-filled="name"]')).toHaveCount(0);
  await expect(tracker.locator('[data-agent-filled="provider"]')).toHaveText(
    MARK
  );
  await page.waitForTimeout(700);
  expect(await value(page, 'tracker.connect', 'name')).toBe('My own name');
  expect(world.writes).toEqual([]);
  await close();
});

for (const [size, name] of [
  [WIDE, 'wide'],
  [NARROW, 'narrow'],
] as const)
  test(`connects GitHub, comes back after a full reload and goes on, ${name}`, async ({
    browser,
  }) => {
    const { page, world, close } = await open(
      browser,
      conversation([step(1, 'draft.github.connect', {}, { total: 2 })]),
      size
    );
    await page.getByTestId('agent-step-open').click();
    const tracker = form(page, 'tracker.connect');
    await expect(tracker.locator('[data-agent-filled="provider"]')).toHaveText(
      MARK
    );
    const connect = tracker.getByRole('button', {
      name: 'Connect with GitHub',
    });
    await expect(connect).toBeVisible();
    const panel = page.locator('preloop-agent-panel aside');
    if (name === 'narrow') await expect(panel).toBeHidden();
    // From here the server knows the installation and opens the next step.
    world.events = conversation(
      [
        step(
          1,
          'draft.github.connect',
          {},
          {
            total: 2,
            state: 'done',
            line: 'GitHub connected: example-org',
            sentence: '',
          }
        ),
        step(
          2,
          'draft.tracker.connect',
          { provider: 'github', name: 'Support' },
          {
            total: 2,
            sentence: 'I filled in the name. Check it, then add the tracker.',
          }
        ),
      ],
      { revision: 'events-2' }
    );
    await connect.click();
    await expect.poll(() => world.installed).toBe(true);
    await page.waitForURL(/\/console\/flows\/trackers(?:\?|$)/);
    // A new document: the tracker form is open again, for example-org, and
    // has gone on to the repositories by itself.
    await expect(form(page, 'tracker.connect')).toContainText('example-org');
    await expect(form(page, 'tracker.connect')).toContainText(
      'Choose only the repositories you need.'
    );
    // The name stays in view, also when the form shows other controls.
    await page.waitForTimeout(600);
    if (name === 'wide')
      await expect(page.getByTestId('agent-step-done')).toContainText(
        'GitHub connected: example-org'
      );
    await expect(
      form(page, 'tracker.connect').locator('[data-agent-filled="name"]')
    ).toHaveText(MARK);
    await expect(
      form(page, 'tracker.connect').getByLabel('Name', { exact: true })
    ).toHaveValue('Support');
    await expect(form(page, 'tracker.connect')).toContainText(
      'example-org / web'
    );
    // The form claims the installation the person just made on GitHub, as it
    // does without the agent. No tracker was added for them.
    expect(world.writes).toEqual([
      'POST /api/v1/auth/github/complete-installation',
    ]);
    if (process.env.AGENT_SHOTS)
      await page.screenshot({
        path: `${process.env.AGENT_SHOTS}/github-${name}.png`,
      });
    await close();
  });

const TOOL = {
  id: '70000000-0000-4000-8000-000000000001/update_ticket',
  source: 'mcp',
  source_name: 'Tickets',
  name: 'update_ticket',
  revision: 'one',
  fields: { state: 'string', priority: 'integer' },
  adapters: [],
  unavailable: false,
};
const TOOLS = {
  '/api/v1/console/rules/detail': { tool: TOOL, rules: [] },
  '/api/v1/console/rules/directory': {
    items: [TOOL],
    nextCursor: null,
    total: 1,
    matched: 1,
  },
};
const shot = async (page: Page, name: string): Promise<void> => {
  if (process.env.AGENT_SHOTS)
    await page.screenshot({ path: `${process.env.AGENT_SHOTS}/${name}.png` });
};

/**
 * What was written. The rule editor asks for the ready-made rules of a tool's
 * server with a POST that stores nothing, with or without the agent.
 */
const saved = (world: World): string[] =>
  world.writes.filter((write) => !write.endsWith('/rule-suggestions'));

test('a rule opens with its tool and its condition', async ({ browser }) => {
  const { page, world, close } = await open(
    browser,
    conversation([
      step(
        1,
        'draft.rule.create',
        { tool: TOOL.name, condition: 'state == closed' },
        { chosen: { tool: TOOL.id } }
      ),
    ]),
    WIDE,
    TOOLS
  );
  await expect(page.getByTestId('agent-step-card')).toContainText(
    'state is closed'
  );
  await page.getByTestId('agent-step-open').click();
  const rule = form(page, 'rule.create');
  // When, Field, Comparison and Value.
  const when = rule.locator('[data-agent-field="condition"]');
  const condition = () =>
    when
      .locator('select, input')
      .evaluateAll((all) =>
        all.map((item) => (item as HTMLInputElement).value)
      );
  await expect.poll(condition).toEqual(['field', 'state', '==', 'closed']);
  await expect(
    rule.locator('[data-agent-field="tool"] select').first()
  ).toHaveValue(TOOL.id);
  await expect(page.getByTestId('rule-draft-gap')).toBeHidden();
  await shot(page, 'rule-condition');
  // The proposed draft is there again after a reload.
  await page.reload();
  await expect.poll(condition).toEqual(['field', 'state', '==', 'closed']);
  expect(saved(world)).toEqual([]);
  await close();
});

test('a rule says what it leaves out, and is kept or replaced by the next form', async ({
  browser,
}) => {
  const { page, world, close } = await open(
    browser,
    conversation([
      step(
        1,
        'draft.rule.create',
        { tool: TOOL.name, not_covered: 'only landline numbers' },
        { chosen: { tool: TOOL.id } }
      ),
    ]),
    WIDE,
    TOOLS
  );
  await page.getByTestId('agent-step-open').click();
  await expect(page.getByTestId('rule-draft-gap')).toHaveText(
    'This draft covers every call to this tool. Not in it: only landline numbers.'
  );
  await shot(page, 'rule-gap');
  // The next answer is about another form.
  world.events = conversation(
    [step(2, 'draft.tracker.connect', { name: 'Support' }, { position: 1 })],
    { revision: 'events-2' }
  );
  // The panel reads at once when the connection is back, not in 8 seconds.
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.getByTestId('agent-step-card')).toContainText(
    'Add tracker'
  );
  await page.getByTestId('agent-step-open').click();
  const blocked = page.getByTestId('agent-blocked-offer');
  await expect(blocked).toContainText('Another form is still open');
  await shot(page, 'blocked');
  await page.getByTestId('agent-keep-form').click();
  await expect(blocked).toHaveCount(0);
  await expect(form(page, 'rule.create')).toBeAttached();
  await page.getByTestId('agent-step-open').click();
  await page.getByTestId('agent-replace-form').click();
  await expect(form(page, 'tracker.connect')).toBeAttached();
  await expect(form(page, 'rule.create')).toHaveCount(0);
  await expect
    .poll(() => value(page, 'tracker.connect', 'name'))
    .toBe('Support');
  await page
    .locator('sl-dialog[open]')
    .getByRole('button', { name: 'Close', exact: true })
    .first()
    .click();
  await expect(page.getByTestId('agent-step-closed')).toContainText(
    'You closed this form.'
  );
  await shot(page, 'closed');
  expect(saved(world)).toEqual([]);
  await close();
});

test('a card names every field the form still needs', async ({ browser }) => {
  const { page, close } = await open(
    browser,
    conversation([
      step(
        1,
        'draft.budget.set',
        { applies_to: 'account' },
        { left: ['the limit', 'the period', 'the effect'] }
      ),
    ])
  );
  const card = page.getByTestId('agent-step-card');
  await expect(card).toBeInViewport({ ratio: 1 });
  await shot(page, 'left');
  await expect(card).toContainText('the limit, the period and the effect');
  await close();
});

test('a form that brought back its own draft is not called closed', async ({
  browser,
}) => {
  const { page, world, close } = await open(
    browser,
    conversation([
      step(
        1,
        'draft.budget.edit',
        { budget: 'Account, monthly', limit_usd: '50', warn_usd: '40' },
        { chosen: { budget: BUDGET.id } }
      ),
    ]),
    WIDE,
    {
      '/api/v1/budget/page': { items: [BUDGET], next_cursor: null },
      '/api/v1/budget/count': { matched: 1, total: 1 },
    }
  );
  // The console keeps a draft only for a token that says whose it is.
  await page.addInitScript(() => {
    const claims = btoa(JSON.stringify({ sub: 'example-person' }));
    localStorage.setItem('accessToken', `synthetic.${claims}.token`);
  });
  await page.reload();
  await expect(page.getByTestId('agent-step-open')).toBeVisible();
  world.writes.length = 0;
  await page.getByTestId('agent-step-open').click();
  await expect
    .poll(() => value(page, 'budget.edit', 'limit_usd'))
    .toContain('50');
  // The person goes on typing, so the page keeps the draft as theirs.
  await form(page, 'budget.edit')
    .locator('input[data-agent-field="limit_usd"]')
    .fill('60');
  await page.reload();
  const limit = page.locator(
    'budgets-view input[data-agent-field="limit_usd"]'
  );
  await expect(limit).toHaveValue('60');
  // The panel waits 10 seconds for a form before it calls it closed.
  await page.waitForTimeout(10_500);
  await shot(page, 'restored');
  await expect(
    page.getByText('The form closed when the page reloaded')
  ).toHaveCount(0);
  await expect(limit).toHaveValue('60');
  expect(world.writes).toEqual([]);
  await close();
});

/** A verdict as the server writes it. */
const verdict = (card: Record<string, unknown>) => ({
  verdicts: [
    {
      turn: 1,
      card: {
        id: '80000000-0000-4000-8000-000000000001',
        scope: 'in',
        about: 'goal',
        checked: [],
        pages: [],
        actions: [],
        issues: [],
        can_propose: false,
        open_tracker: false,
        ...card,
      },
    },
  ],
});

test('a missing part without a list of issues leaves a way on', async ({
  browser,
}) => {
  const { page, world, close } = await open(browser, {
    ...conversation(
      [],
      verdict({
        served: 'partly',
        headline: 'Preloop does part of this',
        sentences: [
          'Covered by: Send weekly and delivery reports.',
          'I could not find this part: “phone them”.',
          'The list of public issues is not loaded here, so I cannot check ' +
            'whether someone asked for it.',
        ],
        open_tracker: true,
      })
    ),
    guide: null,
  });
  const card = page.locator('agent-verdict');
  await expect(card).toHaveCount(1);
  await expect(card).toContainText('“phone them”');
  await expect(
    card.getByRole('link', { name: 'Open the public issue tracker' })
  ).toHaveAttribute('href', 'https://github.com/preloop/preloop/issues');
  await shot(page, 'verdict-missing');
  expect(world.writes).toEqual([]);
  await close();
});
