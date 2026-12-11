/**
 * Before/after screenshots for the team-route blocker fixes: Claude
 * organization block preview, plugin-missing line and MCP auth note,
 * compliance runtime-denial refresh, and Claude organization seats on
 * Settings > Subscriptions. 1440x900, dark theme, every API call answered
 * from synthetic fixtures.
 *
 * Usage:
 *   PRELOOP_DISABLE_TELEMETRY=true node scripts/capture-team-route-blockers.mjs \
 *     <base> <before|after> <block.json>
 *
 * <block.json> holds the composed managed-settings blocks rendered by the
 * backend of the same revision with a fake enrollment key:
 * { "discovery": ComposedBlock, "tools": ComposedBlock }.
 */
import { chromium } from '@playwright/test';
import { mkdir, readFile } from 'node:fs/promises';
import path from 'node:path';

if (process.env.PRELOOP_DISABLE_TELEMETRY !== 'true')
  throw new Error('Set PRELOOP_DISABLE_TELEMETRY=true.');
const base = process.argv[2] || 'http://localhost:5231';
const revision = process.argv[3] || 'before';
const blockFile = process.argv[4];
if (!['before', 'after'].includes(revision))
  throw new Error('Expected before or after.');
if (!blockFile) throw new Error('Pass the composed block JSON file.');
if (!['localhost', '127.0.0.1'].includes(new URL(base).hostname))
  throw new Error('Synthetic screenshots require a local Vite server.');
const after = revision === 'after';
const blocks = JSON.parse(await readFile(blockFile, 'utf8'));
const output = path.resolve(
  process.env.CAPTURE_OUTPUT || '../docs/pr-screenshots/team-route-blockers'
);
await mkdir(output, { recursive: true });

const now = '2026-12-11T12:00:00Z';
const days = (n) => new Date(Date.parse(now) - n * 86400000).toISOString();
const CONNECTION = '00000000-0000-4000-8000-00000000c0de';
const ORG = '00000000-0000-4000-8000-0000000000aa';
const me = {
  id: 'user-example',
  username: 'jane',
  full_name: 'Jane Doe',
  email: 'jane.doe@example.com',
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
    'view_cost',
    'manage_account',
  ],
  roles: ['owner'],
};

function connection(sections) {
  return {
    id: CONNECTION,
    name: 'Example Team',
    claude_organization_uuid: ORG,
    api_key_id: null,
    allowed_email_domains: ['example.com'],
    enabled: true,
    created_at: days(10),
    updated_at: days(1),
    failure_count: 0,
    last_error: null,
    last_error_at: null,
    block_sections: sections,
    discovery_enabled: true,
    bootstrap_mode: 'auto',
    hook_fail_mode: 'open',
    allow_device_opt_out: false,
    telemetry_tool_details: true,
    seat_count: 2,
    last_seat_at: days(0),
    plugin_read_only_seats: 0,
    // Before the fix the count stayed after both seats enrolled.
    plugin_not_installed_seats: after ? 0 : 2,
    plugin_missing_last_at: days(1),
  };
}

const people = [
  ['jane.doe@example.com', 'Jane Doe', 'a'],
  ['john.roe@example.com', 'John Roe', 'b'],
];
const devices = people.map(([email], i) => ({
  id: `00000000-0000-4000-8000-00000000d00${i + 1}`,
  seat_email: email,
  identity_state: 'verified',
  verified_via: 'gateway',
  member_user_id: `user-${i + 1}`,
  os: 'darwin',
  arch: 'arm64',
  workstation_fingerprint: people[i][2].repeat(64),
  device_label: `workstation-${i + 1}.example.com`,
  bootstrap_state: 'enrolled',
  bootstrap_reason: null,
  plugin_version: '1.4.0',
  cli_version: null,
  policy_revision: null,
  last_report_at: days(0),
}));

function managedSettings(block) {
  return {
    tool_governance_settings: {},
    managed_settings: {},
    hooks_block: {},
    notes: [],
    composed_settings: block.settings,
    revision: block.revision,
    block_copied_revision: block.revision,
    enrollment_key_created_at: days(10),
    review_items_as_of: '2026-12-01',
    initial_bootstrap_mode: 'auto',
    sections: block.sections,
    warnings: block.warnings,
    seats_on_revision: { current: 2, older: 0, unknown: 0 },
  };
}

const gatewayGroup = {
  id: 'gateway-unresolved',
  provider: 'anthropic',
  provider_label: 'Claude',
  plan_label: null,
  plan_source: 'none',
  origin: 'gateway',
  unresolved_reason: 'The identity lookup failed.',
  owner: null,
  seats: [
    {
      id: 'seat-unresolved',
      email: null,
      assigned_user: null,
      identity_source: 'none',
      login_ids: [],
    },
  ],
};
const orgGroup = {
  id: `claude-org:${CONNECTION}`,
  provider: 'anthropic',
  provider_label: 'Claude',
  plan_label: 'Example Team',
  plan_source: 'claude_org',
  origin: 'claude_org',
  owner: null,
  seats: people.map(([email, name], i) => ({
    id: `claude-org-device:${devices[i].id}`,
    email,
    assigned_user: { id: `user-${i + 1}`, name },
    identity_source: 'verified',
    login_ids: [],
    source: 'claude_org',
    usage_status: 'no_usage_routed',
    device_count: 1,
  })),
};
const subscriptions = {
  subscriptions: [],
  provider_subscriptions: after ? [gatewayGroup, orgGroup] : [gatewayGroup],
  providers: [
    {
      provider: 'anthropic',
      label: 'Claude',
      tracked: true,
      subscriptions: 0,
      note: 'From gateway headers.',
    },
  ],
};

const policy = (deny) => ({
  revision: deny ? 2 : 1,
  options: {
    block_unapproved_plugins: false,
    restrict_marketplaces: false,
    managed_hooks_only: false,
    block_user_project_skills: false,
    disable_skill_shell: false,
    disable_sideload_flags: false,
    deliver_to_devices: false,
    deny_unapproved_at_runtime: deny,
  },
  marketplaces: [],
  updated_at: days(0),
});

function answer(pathname, state) {
  const p = pathname.replace(/^\/api\/v1/, '');
  if (p === '/auth/users/me') return me;
  if (p === '/features') return { features: {} };
  const org = '/account/claude-org-connections';
  if (p === org) return [connection(state.sections)];
  if (p === `${org}/${CONNECTION}/managed-settings`)
    return managedSettings(
      state.sections.includes('tools') ? blocks.tools : blocks.discovery
    );
  if (p === `${org}/${CONNECTION}/devices`)
    return {
      items: devices,
      total: 2,
      offset: 0,
      limit: 25,
      bootstrap_counts: { enrolled: 2 },
    };
  if (p === `${org}/${CONNECTION}/seats`)
    return people.map(([email], i) => ({
      email,
      linked_user_id: `user-${i + 1}`,
      identity_state: 'verified',
      has_claimed_devices: true,
      first_seen_at: days(9),
      last_seen_at: days(0),
    }));
  if (p === `${org}/${CONNECTION}/seat-invitations`) return [];
  if (p === '/account/subscriptions') return subscriptions;
  if (p === '/agents/extension-policy/claude_code') return policy(state.deny());
  if (p === '/agents/extension-policy/claude_code/deliveries')
    return {
      enabled: false,
      devices: [],
      delivered_current: 0,
      not_delivered: 0,
      stale: 0,
      governed_devices: 0,
    };
  if (p === '/agents/agent-inventory')
    return {
      items: [
        {
          agent_kind: 'claude_code',
          decision: null,
          verdict: 'needs_decision',
          device_count: 2,
          not_onboarded_count: 0,
          versions: [
            {
              version: '2.1.0',
              verdict: 'needs_decision',
              reason: 'undecided',
              device_count: 2,
            },
          ],
          devices: [],
          devices_truncated: false,
          first_seen_at: days(9),
          last_seen_at: days(0),
        },
      ],
      counts: { needs_decision: 1, approved: 0, not_allowed: 0 },
      versions_visible: true,
    };
  if (
    p === '/agents/agent-decisions' ||
    p === '/agents/extension-decisions' ||
    p === '/fleet/findings'
  )
    return { items: [] };
  if (p === '/agents/discovery-extensions/state-counts')
    return { unknown: 0, approved: 0, unapproved: 0 };
  if (p.startsWith('/agents/discovery-extensions'))
    return { items: [], next_cursor: null };
  if (p === '/agents/discovery-devices') return { items: [] };
  if (p === '/fleet/device-fleet')
    return {
      items: [],
      total: 0,
      truncated: false,
      summary: {
        devices: 0,
        with_runner_online: 0,
        with_ungoverned_agents: 0,
        expected_missing: 0,
        has_roster: false,
      },
      unassigned_agents: [],
    };
  return null;
}

/** Outline the first element matching a selector, looking in shadow roots. */
async function outline(page, selector, scroll = true) {
  const found = await page.evaluate(
    ({ selector, scroll }) => {
      const stack = [document];
      while (stack.length) {
        const node = stack.pop();
        const hit = node.querySelector?.(selector);
        if (hit) {
          hit.style.outline = '3px solid #f59e0b';
          hit.style.outlineOffset = '3px';
          if (scroll) hit.scrollIntoView({ block: 'center' });
          return true;
        }
        for (const el of node.querySelectorAll?.('*') ?? [])
          if (el.shadowRoot) stack.push(el.shadowRoot);
      }
      return false;
    },
    { selector, scroll }
  );
  return found;
}

/** Scroll the page so the line holding `needle` in the block sits near the top. */
async function scrollBlockTo(page, needle, offset) {
  // The console scrolls an inner container; let the browser route a wheel.
  await page.mouse.move(820, 450);
  for (let i = 0; i < 4; i++) {
    const delta = await lineTop(page, needle, offset);
    if (delta === null) return false;
    if (Math.abs(delta) < 2) return true;
    await page.mouse.wheel(0, delta);
    await page.waitForTimeout(300);
  }
  return false;
}

/** How far the line holding `needle` sits below `offset`, or null. */
function lineTop(page, needle, offset) {
  return page.evaluate(
    ({ needle, offset }) => {
      const stack = [document];
      while (stack.length) {
        const node = stack.pop();
        const pre = node.querySelector?.('pre[data-block="composed"]');
        if (pre) {
          const walker = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT);
          for (let t = walker.nextNode(); t; t = walker.nextNode()) {
            const at = t.data.indexOf(needle);
            if (at >= 0) {
              const range = document.createRange();
              range.setStart(t, at);
              range.setEnd(t, at + needle.length);
              return range.getBoundingClientRect().top - offset;
            }
          }
          return null;
        }
        for (const el of node.querySelectorAll?.('*') ?? [])
          if (el.shadowRoot) stack.push(el.shadowRoot);
      }
    },
    { needle, offset }
  );
}

const browser = await chromium.launch();
async function capture(name, url, state, prepare) {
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
    const u = new URL(route.request().url());
    if (u.origin !== new URL(base).origin) return route.abort();
    if (!u.pathname.startsWith('/api/')) return route.continue();
    const data = answer(u.pathname, state);
    if (data === null) {
      unknown.add(u.pathname);
      return route.fulfill({ status: 404, json: { detail: 'Not found' } });
    }
    return route.fulfill({ json: data });
  });
  await page.goto(`${base}${url}`);
  await page.waitForTimeout(4000);
  const found = await prepare(page);
  if (!found) console.warn(`${name}: highlight target not found`);
  if (process.env.CAPTURE_DEBUG) console.log([...unknown].join('\n'));
  await page.screenshot({ path: path.join(output, `${name}-${revision}.png`) });
  await context.close();
}

const ORG_URL = '/console/settings/claude-organization';
const discoveryOnly = { sections: ['discovery'], deny: () => false };
try {
  // 1. The block preview: the hook commands, where the key used to repeat.
  await capture('org-block-key', ORG_URL, discoveryOnly, async (page) => {
    const ok = await outline(page, 'pre[data-block="composed"]', false);
    // Bring the first hook command into view inside the page and the block.
    await page.evaluate(() => {
      const stack = [document];
      while (stack.length) {
        const node = stack.pop();
        const pre = node.querySelector?.('pre[data-block="composed"]');
        if (pre) {
          const text = pre.textContent;
          const at = text.indexOf('"hooks"');
          const line = text.slice(0, at).split('\n').length;
          const lh = parseFloat(getComputedStyle(pre).lineHeight) || 18;
          pre.scrollIntoView({ block: 'start' });
          window.scrollBy(0, -120);
          pre.scrollTop = Math.max(0, (line - 12) * lh);
          return;
        }
        for (const el of node.querySelectorAll?.('*') ?? [])
          if (el.shadowRoot) stack.push(el.shadowRoot);
      }
    });
    return ok;
  });
  // 1b. The end of the block: the env, where the key's one copy now lives.
  await capture('org-block-env', ORG_URL, discoveryOnly, async (page) => {
    const ok = await outline(page, 'pre[data-block="composed"]', false);
    if (!(await scrollBlockTo(page, '"env": {', 300)))
      console.warn('env line not in view');
    return ok;
  });
  // 2. Plugin-missing line after both seats enrolled.
  await capture('org-plugin-missing', ORG_URL, discoveryOnly, (page) =>
    outline(page, `li[data-connection="${CONNECTION}"] .info`)
  );
  // 3. The MCP authentication note under Tools.
  await capture(
    'org-mcp-auth-note',
    ORG_URL,
    { sections: ['tools', 'discovery'], deny: () => false },
    async (page) => {
      // Same scroll on both sides: the note sits right under Tools.
      if (await outline(page, '[data-testid="mcp-auth-note"]', false))
        return true;
      // Before: no note; outline the Tools description it would follow.
      return outline(page, 'fieldset > p.meta', false);
    }
  );
  // 4. Compliance summary after the policy changed in another tab.
  let denied = false;
  await capture(
    'compliance-runtime-denial',
    '/console/settings/compliance',
    { sections: [], deny: () => denied },
    async (page) => {
      denied = true;
      await page.evaluate(() => {
        let state = 'hidden';
        Object.defineProperty(document, 'visibilityState', {
          configurable: true,
          get: () => state,
        });
        document.dispatchEvent(new Event('visibilitychange'));
        state = 'visible';
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await page.waitForTimeout(1500);
      return outline(page, '[data-testid="stat-enforcement"]');
    }
  );
  // 5. Settings > Subscriptions with Claude organization seats.
  await capture(
    'subscriptions-org-seats',
    '/console/settings/subscriptions',
    { sections: [], deny: () => false },
    async (page) =>
      (await outline(
        page,
        `tbody:has([data-group="claude-org:${CONNECTION}"])`
      )) || outline(page, 'tbody:has([data-group="gateway-unresolved"])')
  );
} finally {
  await browser.close();
}
