/**
 * Before/after evidence for "Needs you" on the Attention page: the real
 * local attention-view, synthetic fixtures, all backend traffic intercepted.
 *
 *   PRELOOP_DISABLE_TELEMETRY=true npx vite --port 5187 --strictPort &
 *   PRELOOP_DISABLE_TELEMETRY=true CAPTURE_OUT=../docs/pr-screenshots/<n> \
 *     CAPTURE_NAME=attention-after.png node scripts/capture-needs-you.mjs
 */
import { chromium } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';

if (process.env.PRELOOP_DISABLE_TELEMETRY !== 'true')
  throw new Error('Disable telemetry.');
const base = 'http://127.0.0.1:5187';
const output = resolve(process.env.CAPTURE_OUT || '../docs/pr-screenshots');
const name = process.env.CAPTURE_NAME || 'attention.png';
await mkdir(output, { recursive: true });

const minutesAgo = (minutes) =>
  new Date(Date.now() - minutes * 60_000).toISOString();
const hoursAhead = (hours) =>
  new Date(Date.now() + hours * 3_600_000).toISOString();
const id = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;

const approval = {
  id: id(1),
  tool_name: 'refund_order',
  status: 'pending',
  requested_at: minutesAgo(3),
  expires_at: hoursAhead(0.2),
  managed_agent_name: 'Example agent',
  summary: 'Refund order 1001',
};
const human = (n, kind, args, extra = {}) => ({
  id: id(n),
  tool_name: 'ask_user',
  is_question: true,
  status: 'pending',
  requested_at: minutesAgo(20 + n),
  expires_at: null,
  item_kind: kind,
  urgency: 'today',
  effective_urgency: 'today',
  repo_key: 'github.com/example/app',
  picked_up_at: null,
  managed_agent_name: 'Example agent',
  tool_args: { allow_free_text: true, ...args },
  ...extra,
});
const pending = [
  approval,
  human(
    2,
    'decide',
    {
      question: 'Ship the release notes as drafted?',
      options: ['Yes', 'No'],
      allow_free_text: false,
    },
    { effective_urgency: 'now', urgency: 'now' }
  ),
  human(
    3,
    'decide',
    {
      question: 'Which database should the example app use?',
      options: ['Postgres', 'SQLite'],
      blocks: 'the schema migration',
      default_option: 'Postgres',
      continuation: {
        mode: 'resume',
        brief: 'Write the migration for the chosen database.',
      },
    },
    { due_at: hoursAhead(26) }
  ),
  human(4, 'act', {
    question: 'Rotate the staging API key in the example dashboard',
    options: [],
    blocks: 'the deploy check',
  }),
  human(5, 'provide', {
    question: 'Which support address should the footer show?',
    options: [],
  }),
];
const answered = [
  human(
    6,
    'decide',
    {
      question: 'Keep the legacy export endpoint?',
      options: ['Keep', 'Remove'],
      continuation: { mode: 'new_session', brief: 'Remove it in a new PR.' },
    },
    {
      status: 'approved',
      approver_comment: 'Remove',
      answered_via: 'console',
      answered_by: 'Jane Doe',
      resolved_at: minutesAgo(90),
      delivery_stale: true,
    }
  ),
  human(
    7,
    'provide',
    {
      question: 'Which time zone do reports use?',
      options: [],
      continuation: { mode: 'resume' },
    },
    {
      status: 'approved',
      approver_comment: 'UTC',
      answered_via: 'terminal',
      resolved_at: minutesAgo(30),
      delivery_stale: false,
    }
  ),
];

const browser = await chromium.launch();
try {
  const context = await browser.newContext({
    timezoneId: 'UTC',
    viewport: { width: 1440, height: 1300 },
    colorScheme: 'dark',
  });
  await context.addInitScript(() =>
    localStorage.setItem('accessToken', 'synthetic-fixture')
  );
  await context.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/capture')
      return route.fulfill({
        contentType: 'text/html',
        body: '<!doctype html><html lang="en" class="sl-theme-dark"><head><link rel="stylesheet" href="/vendor/shoelace/themes/dark.css"><link rel="stylesheet" href="/src/main.css"></head><body style="margin:32px;background:var(--sl-color-neutral-0)"><main id="capture"></main></body></html>',
      });
    if (!url.pathname.startsWith('/api/')) return route.continue();
    const path = url.pathname;
    let data = [];
    if (path.endsWith('/features'))
      data = { features: { advanced_approvals: true }, plugins: [] };
    else if (path.endsWith('/auth/users/me'))
      data = {
        id: 'user-1',
        username: 'reviewer',
        email: 'reviewer@example.com',
        account_id: 'account-1',
        is_account_owner: true,
        is_superuser: true,
        permissions: null,
      };
    else if (path.endsWith('/approval-requests')) {
      const status = url.searchParams.get('status');
      data = status === 'approved' ? answered : pending;
    } else if (path.endsWith('/agents')) data = { agents: [], total: 0 };
    return route.fulfill({ json: data });
  });
  const page = await context.newPage();
  await page.routeWebSocket('**/*', (socket) => socket.close());
  await page.goto(base + '/capture');
  await page.evaluate(async () => {
    await import('/src/views/authed/attention-view.ts');
    const el = document.createElement('attention-view');
    document.querySelector('#capture').append(el);
    await el.updateComplete;
  });
  await page.waitForFunction(
    () => document.querySelector('attention-view').loading === false
  );
  await page.waitForTimeout(500);
  await page.screenshot({ path: resolve(output, name) });
} finally {
  await browser.close();
}
