/**
 * One page frame for the New console (styles/page-frame.ts, DESIGN.md).
 *
 * Walks every console route of the production build at a wide and a phone
 * width, and fails when a page puts its title, its tabs or its header buttons
 * somewhere else than the other pages do.
 *
 * Run: npm run test:csp -- page-frame.spec.ts
 */
import { expect, test, type Page } from '@playwright/test';
import { fileURLToPath } from 'url';
import { consoleRoutes } from './console-routes';
import { enforcedPolicy, startConsoleServer } from './csp-server';
import { sweepApi } from './sweep-api';

const DIST = fileURLToPath(new URL('../../dist-csp-sweep', import.meta.url));

/**
 * Pages that own the whole window: they have no list or detail to frame.
 * Everything else must hold the frame, so add to this list only with a reason.
 */
const WHOLE_WINDOW = [
  // One question in the middle of the window, before there is a console.
  /^\/console\/(authorize|onboarding|start)$/,
  // The fleet map and the talk composer fill the main area.
  /^\/console\/map$/,
  /^\/console\/agents\/[^/]+\/talk$/,
];

/**
 * On a phone a session opens on its conversation, under a compact header of
 * its own. Details opens the header that has to hold the frame.
 */
const OPENS_COMPACT =
  /^\/console\/((sessions|runtime-sessions)\/csp-sweep|flow-conversations\/csp-sweep\/talk)$/;

const CONTROL = {
  version: 'v1',
  delivery: null,
  mode: 'local',
  turn_state: 'idle',
  controller: 'local',
  can_release: false,
  queued_prompts: 0,
  owner: false,
  offline_reason: null,
  remaining_turns: null,
  idle_deadline: null,
};

/** A whole session: an empty answer stops its page before the header can open. */
const SESSION = {
  id: 'csp-sweep',
  runtime_session_id: 'csp-sweep',
  conversation_id: null,
  execution_id: null,
  flow_id: null,
  title: 'Check the invoice export',
  display_title: 'Check the invoice export',
  source: 'claude_code',
  state: 'live',
  agent_id: null,
  agent_kind: 'claude_code',
  agent_name: 'Example agent',
  model: 'example-model',
  started_at: '2026-01-01T10:00:00Z',
  last_activity_at: '2026-01-01T10:10:00Z',
  last_exchange_at: null,
  duration_seconds: 600,
  turn_count: 1,
  request_count: 1,
  estimated_cost: 0.01,
  cost_withheld: false,
  can_continue: false,
  control: CONTROL,
};

/** The sweep's account, with the rule pages on. */
function frameApi(): (pathname: string) => unknown {
  const api = sweepApi(true);
  return (pathname) => {
    if (pathname === '/api/v1/sessions/resolve') return SESSION;
    if (/^\/api\/v1\/sessions\/.+\/turns$/.test(pathname))
      return { items: [], total: 0, reset: true, control: CONTROL };
    const body = api(pathname) as { features?: Record<string, boolean> };
    if (pathname === '/api/v1/features')
      body.features = { ...body.features, policies_console: true };
    return body;
  };
}

interface Frame {
  title: string;
  x: number;
  y: number;
  size: string;
  crumb: number | null;
  tabs: number | null;
  tabsHeight: number | null;
  buttons: string[];
}

/** Read the header the reader sees, through every shadow root and slot. */
function readFrame(): Frame | null {
  const seen: Element[] = [];
  const walk = (node: ParentNode): void => {
    for (const child of node.children) {
      if (child instanceof HTMLSlotElement && child.assignedElements().length) {
        for (const item of child.assignedElements()) {
          seen.push(item);
          walk(item.shadowRoot ?? item);
        }
        continue;
      }
      seen.push(child);
      walk(child.shadowRoot ?? child);
    }
  };
  walk(document.body);
  const visible = (element: Element): boolean => {
    const box = element.getBoundingClientRect();
    return box.width > 1 && box.height > 1 && element.checkVisibility();
  };
  const heading = seen.find((e) => e.localName === 'h1' && visible(e));
  if (!heading) return null;
  const box = heading.getBoundingClientRect();
  const find = (selector: string): DOMRect | undefined =>
    seen
      .find((e) => e.matches(selector) && visible(e))
      ?.getBoundingClientRect();
  const tabs = find('.page-tabs');
  const actions = seen.filter((e) => e.matches('.page-actions'));
  const inActions = (element: Element): boolean => {
    for (let node: Element | null = element; node;) {
      if (actions.includes(node)) return true;
      node =
        node.assignedSlot ??
        node.parentElement ??
        ((node.getRootNode() as ShadowRoot).host || null);
    }
    return false;
  };
  const buttons = seen.filter(
    (e) =>
      /^(button|select|summary)$/.test(e.localName) &&
      visible(e) &&
      !e.closest('sl-menu') &&
      inActions(e)
  );
  return {
    title: heading.textContent!.trim(),
    x: Math.round(box.left),
    y: Math.round(box.top),
    size: getComputedStyle(heading).fontSize,
    crumb: find('.page-crumb')?.top ?? null,
    tabs: tabs ? Math.round(tabs.top) : null,
    tabsHeight: tabs ? Math.round(tabs.height) : null,
    buttons: [
      ...new Set(
        buttons.map(
          (e) =>
            Math.round(e.getBoundingClientRect().height) +
            '/' +
            getComputedStyle(e).fontSize
        )
      ),
    ],
  };
}

/** What is out of place on this page, in words. */
function problems(frame: Frame, phone: boolean): string[] {
  const top = phone ? 70 : 72;
  const detail = frame.crumb !== null;
  const title = top + (detail ? 24 : 0);
  const out: string[] = [];
  if (frame.x !== (phone ? 16 : 264)) out.push(`title x ${frame.x}`);
  if (Math.abs(frame.y - title) > 1) out.push(`title y ${frame.y}`);
  if (frame.size !== '26px') out.push(`title size ${frame.size}`);
  // A phone title and sentence may wrap; a wide header has one place for tabs.
  if (!phone && frame.tabs !== null && Math.abs(frame.tabs - title - 68) > 1)
    out.push(`tabs y ${frame.tabs}`);
  if (frame.tabsHeight !== null && frame.tabsHeight !== (phone ? 45 : 36))
    out.push(`tabs height ${frame.tabsHeight}`);
  const button = phone ? '44/13px' : '32/13px';
  for (const found of frame.buttons)
    if (found !== button) out.push(`button ${found}`);
  return out;
}

async function walk(
  page: Page,
  origin: string,
  urls: Iterable<string>,
  phone: boolean
): Promise<string[]> {
  const found: string[] = [];
  for (const url of urls) {
    await page.goto(origin + url, { waitUntil: 'load' });
    await page.waitForLoadState('networkidle', { timeout: 10_000 });
    if (phone && OPENS_COMPACT.test(new URL(url, origin).pathname)) {
      const details = page.locator('.details-toggle');
      const opened = await details
        .click({ timeout: 5_000 })
        .then(() => details.waitFor({ state: 'hidden', timeout: 5_000 }))
        .then(() => true)
        .catch(() => false);
      if (!opened) found.push(`${url}: Details does not open the header`);
    }
    let frame: Frame | null = null;
    await expect
      .poll(async () => (frame = await page.evaluate(readFrame)), {
        message: `${url} shows a title`,
        timeout: 5_000,
      })
      .not.toBeNull()
      .catch(() => undefined);
    if (!frame) found.push(`${url}: no title`);
    else
      for (const problem of problems(frame, phone))
        found.push(`${url}: ${problem} (${(frame as Frame).title})`);
  }
  return found;
}

for (const phone of [false, true])
  test(`every console page keeps the page frame at ${phone ? 390 : 1440}px`, async ({
    browser,
  }) => {
    test.setTimeout(4 * 60 * 1000);
    const site = await startConsoleServer({
      dist: DIST,
      policy: enforcedPolicy(),
      api: frameApi(),
    });
    const context = await browser.newContext({
      viewport: { width: phone ? 390 : 1440, height: phone ? 844 : 900 },
    });
    try {
      await context.addInitScript(() => {
        localStorage.setItem('accessToken', 'page-frame-synthetic-token');
        localStorage.setItem('dashboard_welcome_dismissed', 'true');
      });
      const urls = [...new Set(consoleRoutes().map((route) => route.url))]
        .filter((url) => url.startsWith('/console'))
        .filter((url) => !WHOLE_WINDOW.some((page) => page.test(url)));
      expect(urls.length).toBeGreaterThan(100);
      const rest = urls.values();
      const pages = await Promise.all([context.newPage(), context.newPage()]);
      const found = await Promise.all(
        pages.map((page) => walk(page, site.origin, rest, phone))
      );
      expect(found.flat().sort()).toEqual([]);
    } finally {
      await context.close();
      await site.close();
    }
  });
