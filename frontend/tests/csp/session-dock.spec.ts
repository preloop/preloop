/**
 * The message box of a live session never covers the conversation.
 *
 * Measures the page in the production build and the real console shell: the
 * newest turn ends above the box while the page follows, and a held request
 * keeps its Approve button in view.
 *
 * Run: npm run test:csp -- session-dock.spec.ts
 */
import { expect, test, type Browser, type Page } from '@playwright/test';
import { fileURLToPath } from 'url';
import { enforcedPolicy, startConsoleServer } from './csp-server';
import { sweepApi } from './sweep-api';

const DIST = fileURLToPath(new URL('../../dist-csp-sweep', import.meta.url));
const ID = '10420000-0000-4000-8000-000000000001';
const AGENT = 'a0000000-0000-4000-8000-00000000000a';
const FLOW = 'f0000000-0000-4000-8000-00000000000f';
const THREAD = '20000000-0000-4000-8000-000000000002';
const HOLD = '30000000-0000-4000-8000-000000000003';
const ago = (seconds: number) =>
  new Date(Date.now() - seconds * 1000).toISOString();

const turn = (n: number, hosted: boolean) => ({
  id: hosted ? String(n) : `turn-${n}`,
  timestamp: ago(600 - n * 10),
  prompt: `Check batch ${n} and list each wrong total. `.repeat(6),
  answer: `Batch ${n} has two wrong totals. `.repeat(8),
  status: 'completed',
  turn: n,
  execution_id: null,
  model: 'example-model',
  total_tokens: 100,
  estimated_cost: 0.0001,
  tools: [],
  tool_count: 0,
  truncated: false,
});

const control = {
  version: 'v1',
  delivery: 'send',
  mode: 'local',
  turn_state: 'idle',
  controller: 'local',
  can_release: false,
  queued_prompts: 0,
  owner: true,
  offline_reason: null,
  remaining_turns: null,
  idle_deadline: null,
};

const heldCard = {
  request_id: HOLD,
  digest: 'a'.repeat(64),
  revision: 'b'.repeat(64),
  expires_at: ago(-540),
  conversation_id: THREAD,
  operation_id: 'update_flow_api_v1_flows__flow_id__put',
  // The server states who thought of the change and what the agent had read.
  proposer: 'agent',
  title: 'Update Flow',
  read: [
    {
      operation_id: 'get_issue_api_v1_issues__issue_id__get',
      title: 'Get Issue',
      path: { issue_id: '214' },
    },
  ],
  changes: [1, 2, 3, 4].map((n) => ({
    id: `flow-${n}`,
    target: `Pause example flow ${n}`,
    version: '1',
    changes: [
      { field: 'is_enabled', before: true, after: false },
      { field: 'schedule', before: 'Every night', after: 'Never' },
    ],
  })),
  workflows: [],
  workflow_required: false,
  actor: 'Requester',
  can_audit: true,
  can_decide: true,
  can_approve: true,
};

interface Fixture {
  turns: number;
  held: boolean;
}

function api(hosted: boolean, now: Fixture): (pathname: string) => unknown {
  const base = sweepApi(true);
  const row = {
    id: hosted ? 'thread-' + THREAD : ID,
    runtime_session_id: hosted ? null : ID,
    conversation_id: hosted ? THREAD : null,
    execution_id: null,
    flow_id: hosted ? FLOW : null,
    title: 'Check the invoice export',
    display_title: 'Check the invoice export',
    terminal_location: null,
    source: hosted ? 'hosted_flow' : 'claude_code',
    state: 'live',
    agent_id: hosted ? null : AGENT,
    agent_kind: hosted ? null : 'claude_code',
    agent_name: hosted ? null : 'Example agent',
    model: 'example-model',
    started_at: ago(600),
    last_activity_at: ago(1),
    last_exchange_at: null,
    duration_seconds: 600,
    turn_count: 12,
    request_count: 12,
    estimated_cost: 0.0123,
    cost_withheld: false,
    can_continue: true,
    control: { ...control, ...(hosted ? { remaining_turns: 9 } : {}) },
    match_id: null,
    excerpt: null,
  };
  return (pathname) => {
    if (pathname === '/api/v1/features') {
      const body = base(pathname) as { features: Record<string, boolean> };
      return { ...body, features: { ...body.features, preloop_agent: true } };
    }
    if (pathname === '/api/v1/sessions/resolve') return row;
    if (pathname.endsWith('/turns'))
      return {
        items: Array.from({ length: now.turns }, (_, i) => turn(i + 1, hosted)),
        total: now.turns,
        watermark: now.turns,
        latest_seq: now.turns,
        next_before: null,
        next_after: null,
        reset: true,
        control: row.control,
      };
    if (pathname === `/api/v1/agents/${AGENT}`)
      return {
        agent: {
          id: AGENT,
          display_name: 'Example agent',
          agent_kind: 'claude_code',
          control_enabled: true,
          control_online: true,
          control_capabilities: ['release', 'interrupt', 'send_text_prompt'],
          supports_interrupt: true,
        },
        sessions: [],
      };
    if (pathname.endsWith('/control'))
      return {
        mode: 'command',
        delivery: 'turn',
        runtime_session_id: ID,
        managed_agent_id: AGENT,
      };
    const runtime = `/api/v1/runtime-sessions/${ID}`;
    if (pathname === runtime)
      return {
        session: {
          id: ID,
          session_source_type: 'claude_code',
          session_source_id: 'example-workspace',
          session_reference: 'example-session',
          runtime_principal_name: 'Example agent',
          started_at: row.started_at,
          last_activity_at: row.last_activity_at,
          ended_at: null,
          is_active_now: true,
          activity_status: 'active_now',
          total_requests: now.turns,
          successful_requests: now.turns,
          failed_requests: 0,
          token_usage: {
            prompt_tokens: 90,
            completion_tokens: 10,
            total_tokens: 100,
          },
          estimated_cost: 0.0123,
          cost_withheld: false,
        },
      };
    if (pathname === `${runtime}/activity`)
      return {
        items: Array.from({ length: now.turns * 2 }, (_, i) => {
          const one = turn(Math.floor(i / 2) + 1, false);
          return {
            activity_id: `activity-${i}`,
            activity_type: 'transcript_message',
            timestamp: ago(600 - i * 5),
            title: 'Message',
            metadata: {
              role: i % 2 ? 'assistant' : 'user',
              text: i % 2 ? one.answer : one.prompt,
            },
          };
        }).reverse(),
        has_more: false,
        next_before: null,
        has_newer: false,
        next_after: null,
      };
    if (pathname === `${runtime}/gateway-events`) return { logs: [], total: 0 };
    if (pathname === `${runtime}/requests`)
      return {
        items: Array.from({ length: now.turns }, (_, i) => ({
          id: `request-${now.turns - i}`,
          timestamp: ago(600 - (now.turns - i) * 10),
          model_alias: 'example-model',
          provider_name: 'example',
          status_code: 200,
          is_error: false,
          finish_reason: 'stop',
          is_retry: false,
          prompt_tokens: 90,
          completion_tokens: 10,
          total_tokens: 100,
          estimated_cost: 0.0001,
          endpoint: '/v1/messages',
          tools: [],
          tools_total_schema_tokens: 0,
        })),
        total: now.turns,
        failed_count: 0,
        limit: 25,
        offset: 0,
        next_offset: null,
        has_more: false,
      };
    if (pathname === `/api/v1/flow-conversations/${THREAD}`)
      return {
        id: THREAD,
        flow_id: FLOW,
        owner_user_id: 'user',
        execution_id: null,
        state: 'waiting',
        notice: '',
        can_write: true,
        flow_name: 'Example flow',
        turns: now.turns,
        max_turns: 30,
        idle_deadline: null,
        messages: [],
        builtin_agent: true,
      };
    if (pathname === `/api/v1/agent/conversations/${THREAD}/events`)
      return {
        conversation_id: THREAD,
        session_id: 'thread-' + THREAD,
        state: 'waiting',
        notice: '',
        turns: now.turns,
        max_turns: 30,
        idle_deadline: null,
        pending_turn: false,
        messages: [],
        holds: now.held
          ? [
              {
                request_id: HOLD,
                status: 'held',
                expires_at: heldCard.expires_at,
                audit_ids: [],
              },
            ]
          : [],
        changes: [],
        revision: now.held ? 'held' : 'none',
      };
    if (pathname === `/api/v1/agent/holds/${HOLD}`) return heldCard;
    return base(pathname);
  };
}

const dock = '[data-testid="case-dock"]';
const lastTurn = 'session-live-transcript li.row';
const log = 'session-live-transcript .scroller';

/** Pixels of the newest turn that the message box covers. */
async function covered(page: Page): Promise<number> {
  const turnBox = (await page.locator(lastTurn).last().boundingBox())!;
  const logBox = (await page.locator(log).boundingBox())!;
  const box = (await page.locator(dock).boundingBox())!;
  const end = Math.max(turnBox.y + turnBox.height, logBox.y + logBox.height);
  return Math.round(end - box.y);
}

async function follows(page: Page, what: string): Promise<void> {
  await expect(page.getByTestId('follow-state')).toHaveText('Following live');
  await expect
    .poll(() => covered(page), { message: `${what}: covered pixels` })
    .toBeLessThanOrEqual(1);
  const box = (await page.locator(dock).boundingBox())!;
  const end = (await page.locator(lastTurn).last().boundingBox())!;
  // The end of the turn is on the screen, not only above the box.
  expect(end.y + end.height, what).toBeGreaterThan(60);
  expect(box.y + box.height, what).toBeLessThanOrEqual(
    page.viewportSize()!.height
  );
}

async function open(
  browser: Browser,
  size: { width: number; height: number },
  options: { hosted?: boolean; held?: boolean; before?: () => void } = {}
) {
  const now: Fixture = { turns: 12, held: !!options.held };
  const site = await startConsoleServer({
    dist: DIST,
    policy: enforcedPolicy(),
    api: api(!!options.hosted, now),
  });
  const phone = size.width < 768;
  const context = await browser.newContext({
    viewport: size,
    hasTouch: phone,
    isMobile: phone,
  });
  await context.addInitScript(() => {
    localStorage.setItem('accessToken', 'session-dock-synthetic-token');
    localStorage.setItem('dashboard_welcome_dismissed', 'true');
  });
  if (options.before) await context.addInitScript(options.before);
  const page = await context.newPage();
  await page.goto(
    `${site.origin}/console/sessions/${options.hosted ? 'thread-' + THREAD : ID}?mode=live`
  );
  await expect(page.locator(lastTurn)).toHaveCount(12);
  await expect(page.locator(`${dock} textarea`).first()).toBeVisible();
  return {
    page,
    now,
    close: async () => {
      await context.close();
      await site.close();
    },
  };
}

const SIZES = [
  { width: 1280, height: 720 },
  { width: 1440, height: 780 },
  { width: 1440, height: 900 },
  { width: 1920, height: 1080 },
  { width: 2560, height: 1300 },
  { width: 820, height: 1180 },
  { width: 390, height: 844 },
  { width: 360, height: 640 },
];

const PHONE = SIZES[6];

for (const size of SIZES)
  test(`the newest turn ends above the box at ${size.width}x${size.height}`, async ({
    browser,
  }) => {
    const { page, now, close } = await open(browser, size);
    try {
      await follows(page, 'on opening');

      // A draft of several lines makes the box grow, and shrink again.
      const draft = page.locator(`${dock} textarea`).first();
      const before = (await page.locator(dock).boundingBox())!.height;
      await draft.fill(Array.from({ length: 9 }, () => 'A line').join('\n'));
      await expect
        .poll(async () => (await page.locator(dock).boundingBox())!.height)
        .toBeGreaterThan(before + 20);
      await follows(page, 'with a long draft');
      await draft.fill('');
      await follows(page, 'with the draft removed');

      // Anything else that takes room between the two, such as an attachment.
      await page.locator(dock).evaluate((box) => {
        const file = document.createElement('div');
        file.style.height = '72px';
        box.prepend(file);
      });
      await follows(page, 'with an attachment');

      now.turns = 14;
      await expect(page.locator(lastTurn)).toHaveCount(14, { timeout: 15_000 });
      await follows(page, 'after new turns');
    } finally {
      await close();
    }
  });

test('the newest turn stays above the box when the menu is hidden', async ({
  browser,
}) => {
  const { page, close } = await open(browser, SIZES[2]);
  try {
    const width = (await page.locator(log).boundingBox())!.width;
    await page.getByRole('button', { name: /hide (navigation|menu)/i }).click();
    await expect
      .poll(async () => (await page.locator(log).boundingBox())!.width)
      .toBeGreaterThan(width);
    await follows(page, 'without the menu');
  } finally {
    await close();
  }
});

test('the box and the newest turn stay above an on-screen keyboard', async ({
  browser,
}) => {
  // Phones shrink only the visual viewport. Chromium has no keyboard here, so
  // the page reads a stand-in for it.
  const { page, close } = await open(browser, PHONE, {
    before: () => {
      const view = Object.assign(new EventTarget(), {
        scale: 1,
        offsetTop: 0,
        height: innerHeight,
      });
      Object.defineProperty(window, 'visualViewport', { value: view });
    },
  });
  try {
    await follows(page, 'without the keyboard');
    const keyboard = 300;
    await page.evaluate((height) => {
      const view = window.visualViewport as unknown as { height: number };
      view.height = innerHeight - height;
      window.visualViewport!.dispatchEvent(new Event('resize'));
    }, keyboard);
    await expect
      .poll(async () => {
        const box = (await page.locator(dock).boundingBox())!;
        return box.y + box.height;
      })
      .toBeLessThanOrEqual(PHONE.height - keyboard + 1);
    await follows(page, 'with the keyboard');
  } finally {
    await close();
  }
});

test('reading older turns or the header is never pulled away', async ({
  browser,
}) => {
  const { page, now, close } = await open(browser, SIZES[7]);
  try {
    await follows(page, 'on opening');
    await page.getByTestId('follow-toggle').click();
    const top = () => page.locator(log).evaluate((box) => box.scrollTop);
    await page.locator(log).evaluate((box) => (box.scrollTop = 40));
    const main = page.locator('.main-content');
    await main.evaluate((area) => (area.scrollTop = 0));
    now.turns = 14;
    await expect(page.locator(lastTurn)).toHaveCount(14, { timeout: 15_000 });
    expect(await top()).toBe(40);
    expect(await main.evaluate((area) => area.scrollTop)).toBe(0);
  } finally {
    await close();
  }
});

for (const size of SIZES)
  test(`Approve is in view above the box at ${size.width}x${size.height}`, async ({
    browser,
  }) => {
    const { page, now, close } = await open(browser, size, { hosted: true });
    try {
      await follows(page, 'on opening');
      now.held = true;
      const approve = page.getByTestId('approval-approve');
      await expect(approve).toBeVisible({ timeout: 20_000 });
      await expect
        .poll(
          async () => {
            const button = (await approve.boundingBox())!;
            const box = (await page.locator(dock).boundingBox())!;
            return button.y > 60 && button.y + button.height <= box.y;
          },
          { message: 'Approve is between the page header and the box' }
        )
        .toBe(true);
      // Nothing lies over it: a click reaches the button itself.
      await approve.click({ trial: true, timeout: 2_000 });
    } finally {
      await close();
    }
  });

for (const size of SIZES)
  test(`the Requests view ends above the box at ${size.width}x${size.height}`, async ({
    browser,
  }) => {
    const { page, close } = await open(browser, size);
    try {
      await page.getByTestId('open-requests').click();
      const view = page.locator('preloop-session-observer .content');
      const end = view.locator('session-chat-view');
      await expect(view.getByText('12 shown')).toBeVisible();
      await expect(end).toBeVisible();
      const hidden = async () => {
        const part = (await end.boundingBox())!;
        const box = (await page.locator(dock).boundingBox())!;
        return Math.round(part.y + part.height - box.y);
      };
      // Narrow windows have one scroll area, the page itself.
      const area = size.width > 950 ? view : page.locator('.main-content');
      const toEnd = () =>
        area.evaluate((box) => void (box.scrollTop = box.scrollHeight));
      await expect
        .poll(
          async () => {
            await toEnd();
            return hidden();
          },
          { message: 'pixels of the last entry under the box' }
        )
        .toBeLessThanOrEqual(1);

      await page.locator(`${dock} textarea`).first().fill('A line\n'.repeat(8));
      await expect
        .poll(
          async () => {
            await toEnd();
            return hidden();
          },
          { message: 'with a long draft' }
        )
        .toBeLessThanOrEqual(1);

      // Replay has no box, so the view gets its own height back.
      if (size.width > 950) {
        await page.getByRole('tab', { name: 'Replay' }).click();
        await expect(page.locator(dock)).toBeHidden();
        const height = (await page
          .locator('preloop-session-observer .observer')
          .boundingBox())!.height;
        expect(height).toBe(Math.max(560, size.height - 120));
      }
    } finally {
      await close();
    }
  });
