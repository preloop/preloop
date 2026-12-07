/**
 * Compliance page at 1440x900, dark theme, side navigation open, every API
 * call answered from synthetic fixtures.
 *
 * Usage: PRELOOP_DISABLE_TELEMETRY=true node scripts/capture-compliance-route-defects.mjs <base> <before|after>
 *
 * "before" answers like the server before the fix (seat-linked agents counted
 * as not onboarded, no report sources); "after" like the server after it.
 */
import { chromium } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';

if (process.env.PRELOOP_DISABLE_TELEMETRY !== 'true')
  throw new Error('Set PRELOOP_DISABLE_TELEMETRY=true.');
const base = process.argv[2] || 'http://localhost:5231';
const revision = process.argv[3] || 'before';
if (!['before', 'after'].includes(revision))
  throw new Error('Expected before or after.');
if (!['localhost', '127.0.0.1'].includes(new URL(base).hostname))
  throw new Error('Synthetic screenshots require a local Vite server.');
const output = path.resolve('../docs/pr-screenshots/route-defects');
await mkdir(output, { recursive: true });

const now = '2026-12-07T12:00:00Z';
const days = (n) => new Date(Date.parse(now) - n * 86400000).toISOString();
const fp = (c) => c.repeat(64);
const devices = ['a', 'b', 'c', 'd'].map((c, i) => ({
  device: fp(c),
  version: `2.1.${i}`,
  verdict: 'needs_decision',
  reason: 'undecided',
  source: 'discovery',
  // Before the fix a seat-linked candidate read as not onboarded.
  onboarded: revision === 'after',
  candidate_id: `00000000-0000-4000-8000-00000000000${i + 1}`,
  first_seen_at: days(9 + i),
  last_seen_at: days(0),
}));
const agentInventory = {
  items: [
    {
      agent_kind: 'claude_code',
      decision: null,
      verdict: 'needs_decision',
      device_count: 4,
      not_onboarded_count: revision === 'after' ? 0 : 4,
      versions: devices.map((d) => ({
        version: d.version,
        verdict: 'needs_decision',
        reason: 'undecided',
        device_count: 1,
      })),
      devices,
      devices_truncated: false,
      first_seen_at: days(12),
      last_seen_at: days(0),
    },
  ],
  counts: { needs_decision: 1, approved: 0, not_allowed: 0 },
  versions_visible: true,
  ...(revision === 'after'
    ? { report_sources: ['claude_code_plugin', 'cli'] }
    : {}),
};
const extension = (id, name, i) => ({
  agent_kind: 'claude_code',
  extension_kind: 'mcp_server',
  extension_id: id,
  approval_state: 'unknown',
  effective_state: 'unknown',
  device_count: 2 + i,
  people_count: 2,
  versions: ['1.4.0', '1.5.2'],
  source_kinds: ['user'],
  first_seen_at: days(20 + i),
  details: { name },
  device_refs: [fp('a'), fp('b')],
  person_ids: ['user-example'],
  loaded: { seats: 3, last_loaded_at: days(1) },
});
const extensions = [
  extension(
    'example-issue-tracker-connector',
    'Example issue tracker connector',
    0
  ),
  extension('example-documentation-search', 'Example documentation search', 1),
  extension('example-database-explorer', 'Example database explorer', 2),
];
const fleetDevice = (c, i) => ({
  device_key: 'fp:' + fp(c),
  hostname: `workstation-${i + 1}.example.com`,
  os: 'macos',
  runner_state: 'never',
  collection_state: 'fresh',
  inventory_state: 'none',
  roster_state: 'not_on_roster',
  verification: 'unverified',
  last_seen_at: days(0),
  agents_onboarded: 1,
  agents_not_onboarded: 0,
  users: [{ id: 'user-example', label: 'Jane Doe', source: 'agent_owner' }],
  runners: [],
  agents: [],
  sources: [],
  possible_same_machine_as: [],
  findings: [],
});

function answer(pathname) {
  const p = pathname.replace(/^\/api\/v1/, '');
  if (p === '/auth/users/me')
    return {
      id: 'user-example',
      username: 'jane',
      full_name: 'Jane Doe',
      email: 'jane@example.com',
      account_id: 'account-example',
      is_account_owner: true,
      is_superuser: false,
      permissions: [
        'view_agents',
        'manage_agents',
        'view_fleet',
        'manage_fleet',
        'view_extensions',
        'manage_extensions',
      ],
      roles: ['owner'],
    };
  if (p === '/features') return { features: {} };
  if (p === '/agents/agent-inventory') return agentInventory;
  if (p === '/agents/agent-decisions') return { items: [] };
  if (p === '/agents/extension-decisions') return { items: [] };
  if (p === '/agents/discovery-extensions/state-counts')
    return { unknown: 3, approved: 0, unapproved: 0 };
  if (p.startsWith('/agents/discovery-extensions'))
    return p.endsWith('/devices')
      ? { items: [], next_cursor: null }
      : { items: extensions, next_cursor: null };
  if (p === '/agents/discovery-devices')
    return {
      items: ['a', 'b', 'c', 'd'].map((c, i) => ({
        fingerprint: fp(c),
        label: null,
        name: `workstation-${i + 1}.example.com`,
        name_source: 'hostname',
        people: [{ id: 'user-example', label: 'Jane Doe' }],
      })),
    };
  if (p === '/fleet/device-fleet')
    return {
      items: ['a', 'b', 'c', 'd'].map(fleetDevice),
      total: 4,
      truncated: false,
      summary: {
        devices: 4,
        with_runner_online: 0,
        with_ungoverned_agents: 0,
        expected_missing: 0,
        has_roster: false,
      },
      unassigned_agents: [],
    };
  if (p === '/fleet/findings') return { items: [] };
  return null;
}

const browser = await chromium.launch();
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    timezoneId: 'UTC',
    colorScheme: 'dark',
    reducedMotion: 'reduce',
  });
  await context.addInitScript(() => {
    localStorage.setItem('accessToken', 'synthetic-fixture');
    localStorage.setItem('theme', 'dark');
    localStorage.setItem('preloop-theme', 'dark');
  });
  const page = await context.newPage();
  const unknown = new Set();
  await page.clock.install({ time: Date.parse(now) });
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== new URL(base).origin) return route.abort();
    if (!url.pathname.startsWith('/api/')) return route.continue();
    const data = answer(url.pathname);
    if (data === null) {
      unknown.add(url.pathname);
      return route.fulfill({ status: 404, json: { detail: 'Not found' } });
    }
    return route.fulfill({ json: data });
  });
  await page.goto(`${base}/console/settings/compliance`);
  await page.waitForTimeout(4000);
  if (process.env.CAPTURE_DEBUG) console.log([...unknown].join('\n'));
  // Mark the changed areas: the summary stat, the subtitle and the table.
  await page.evaluate(() => {
    const find = (root, selector) => {
      const stack = [root];
      while (stack.length) {
        const node = stack.pop();
        const hit = node.querySelector?.(selector);
        if (hit) return hit;
        for (const el of node.querySelectorAll?.('*') ?? [])
          if (el.shadowRoot) stack.push(el.shadowRoot);
      }
      return null;
    };
    for (const selector of [
      '[data-testid="stat-agents"]',
      '[data-testid="honesty"]',
      '.table-scroll:has([data-testid="inventory"])',
    ]) {
      const el = find(document, selector);
      if (el) {
        el.style.outline = '3px solid #f59e0b';
        el.style.outlineOffset = '3px';
      }
    }
  });
  await page.screenshot({
    path: path.join(output, `compliance-${revision}.png`),
  });
  const view = page.locator('compliance-view');
  const box = await view
    .locator('.table-scroll:has([data-testid="inventory"])')
    .evaluate((el) => ({
      client: el.clientWidth,
      scroll: el.scrollWidth,
      columns: [...el.querySelectorAll('th')].map(
        (th) => `${th.textContent.trim() || '-'}:${Math.round(th.offsetWidth)}`
      ),
    }));
  console.log(`inventory table: ${box.scroll}px in a ${box.client}px box`);
  if (process.env.CAPTURE_DEBUG) console.log(box.columns.join(' '));
} finally {
  await browser.close();
}
