/** Opt-in production-build benchmark. Run with playwright.console-timing.config.ts. */
import {
  expect,
  test,
  type Browser,
  type BrowserContext,
  type CDPSession,
  type Page,
  type Response,
  type Request,
  type Locator,
  type TestInfo,
} from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { writeFile } from 'node:fs/promises';
import { arch, cpus, totalmem } from 'node:os';
import {
  observe,
  measureFrames,
  projectTrace,
  type Destination,
  type Mode,
  type Sample,
  type Tick,
} from '../src/console-timing';

import {
  checkLogin,
  exceptionIssues,
  navigationLogin,
  pacedLogin,
} from './console-timing-login';
import {
  auditReads,
  ListVisit,
  orders,
  projectRead,
  type Boundary,
  type Read,
} from './console-timing-reads';
import {
  frameReport,
  visitReport,
  type Attempt,
  type GroupSummary,
} from './console-timing-report';

process.env.PRELOOP_DISABLE_TELEMETRY = 'true';
const origin = new URL(process.env.CONSOLE_URL ?? 'http://127.0.0.1:4173');
if (
  !['127.0.0.1', 'localhost', '[::1]'].includes(origin.hostname) ||
  origin.protocol !== 'http:'
)
  throw Error('Local HTTP only');
const baseURL = origin.origin;
const repetitions = Number(process.env.CONSOLE_SAMPLES ?? 30);
if (!Number.isSafeInteger(repetitions) || repetitions < 1)
  throw Error('Invalid sample count');
const widths = [390, 820, 1280, 1440];
type Frame = 'old' | 'new';
interface Journey extends Destination {
  name: string;
  source?: string;
  link: string;
  api?: RegExp;
  serverTools?: boolean;
}

const journeys = (frame: Frame): Journey[] => {
  const modern = frame === 'new';
  const runs = modern ? '/runs' : '/flows/executions';
  const approvals = modern ? '/inbox/approvals' : '/approvals';
  return [
    {
      name: 'Home',
      link: modern
        ? 'a[data-entry="home"],console-bottom-bar a[href="/console"]'
        : 'a[href="/console"]',
      leaf: modern ? 'briefing-view' : 'dashboard-view',
      useful: modern
        ? 'article[data-id] .title,[data-section] .head .figure'
        : '.attention-chip-link,.gateway-card .header-action-link,.welcome-content a',
      // The scale owner can read these sections. Do not infer this list
      // from the subset that happened to finish rendering.
      sectionHosts: modern
        ? { plan: 'plan-card' }
        : {
            usage: '.slot-usage usage-card',
            plan: '.slot-next next-steps-card',
            activity: '.slot-fleet fleet-activity-card',
            inventory: '.slot-inventory inventory-card',
            compliance: '.slot-compliance compliance-card',
            delivery: '.slot-delivery delivery-card',
          },
      sections: {
        attention: modern ? 'article[data-id] .title' : '.attention-chip-link',
        usage: modern
          ? '[data-section="usage"] .head .figure'
          : '.primary-value,.budget-row-value',
        plan: modern
          ? 'section[aria-label="Your plan"] .summary'
          : '.next-step[data-step] .next-step-link .next-step-label',
        inventory: modern
          ? '[data-section="inventory"] .head .figure'
          : '.tab-count',
        gateway: modern
          ? '[data-section="gateway"] .head .figure'
          : '.slot-gateway .header-action-link',
        activity: modern
          ? '[data-section="activity"] .head .figure'
          : '[data-testid=fleet-figures],[data-testid=fleet-quiet]',
        delivery: modern
          ? '[data-section="delivery"] .head .figure, [data-section="delivery"] .manage a'
          : '[data-testid=delivery-total],[data-testid=delivery-empty],[data-testid=delivery-no-source]',
        compliance: modern
          ? '[data-section="compliance"] .head .figure'
          : '[data-testid=compliance-clear],[data-testid=compliance-summary],[data-testid=compliance-no-policies]',
      },
    },
    {
      name: 'Inbox',
      source: modern ? undefined : '/',
      link: modern
        ? 'a[href="/console/inbox"]'
        : '.attention-strip .attention-strip-all',
      leaf: modern ? 'inbox-view' : 'attention-view',
      useful: modern ? 'article[data-id] .title' : '.row-title',
      list: modern ? 'article[data-id]' : '.row-title',
      api: modern ? /^console\/inbox$/ : /^approval-requests$/,
    },
    {
      name: 'Approvals',
      link: 'a[href="/console' + approvals + '"]',
      leaf: modern ? 'inbox-view' : 'approvals-view',
      useful: modern
        ? 'article[data-id] .title'
        : '.approval-item .approval-tool',
      list: modern ? 'article[data-id]' : '.approval-item',
      api: modern ? /^console\/inbox$/ : /^approval-requests$/,
    },
    {
      name: 'Approval detail',
      source: approvals,
      link: modern
        ? 'inbox-decision a[data-case]'
        : '.approval-item .row-details',
      leaf: 'approval-view',
      useful: modern
        ? '[data-testid=case-facts] span'
        : '.fact-strip .fact,.status-badge',
    },
    {
      name: 'Flows',
      link: 'a[href="/console/flows"]',
      leaf: 'flows-view',
      // Legacy list, then the paged list of the new frame.
      useful:
        '.flow-identity .row-link,.flow-title a,' +
        'tr.data[data-id] td.name a',
      list: '.flow-identity,.flow-card,tr.data[data-id]',
      api: /^flows(\/summary)?$/,
    },
    ...(modern
      ? [
          {
            name: 'Grouped Flows',
            link: 'a[href="/console/flows"]',
            leaf: 'flows-view',
            useful: '.group[data-anchor] .name',
            list: '.group[data-anchor],.members .member[data-anchor]',
            api: /^flows\/groups$/,
          },
        ]
      : []),
    {
      name: 'Flow detail',
      source: modern ? '/flows?group=none' : '/flows',
      link:
        '.flow-identity .row-link,.flow-title a,' +
        'tr.data[data-id] td.name a',
      leaf: 'flow-view',
      useful: modern
        ? '.flow-page[aria-busy="false"] .flow-facts'
        : '.flow-summary-strip,.detail-grid,.execution-row',
    },
    {
      name: 'Runs',
      source: modern ? undefined : '/flows',
      link: 'a[href="/console' + runs + '"]',
      leaf: 'flow-executions-view',
      useful: modern ? '.group .name' : '.row-link',
      list: modern
        ? '.group[data-anchor],.members .member[data-anchor]'
        : '.execution-row,.execution-summary',
      api: modern ? /^runs(?:\/groups)?$/ : /^flows\/executions$/,
    },
    {
      name: 'Run detail',
      source: runs,
      link: modern
        ? 'console-runs-page .member a.case'
        : 'flow-executions-view .row-link',
      leaf: 'flow-execution-view',
      useful: modern
        ? '[data-testid=case-facts] span'
        : '.status-pill .chip,.strip-code',
    },
    {
      name: 'Sessions',
      link: modern
        ? 'a[href="/console/sessions"]'
        : 'a[href="/console/runtime-sessions"]',
      leaf: 'runtime-sessions-view',
      useful: modern ? 'tr.data[data-id] .title' : '.session-card .title',
      list: modern ? 'tr.data[data-id]' : '.session-card',
      api: modern ? /^sessions\/query$/ : /^runtime-sessions$/,
    },
    {
      name: 'Session detail',
      // Keep exercising the stable inbound alias in both frames. The list
      // journey above follows the frame's own link.
      source: '/runtime-sessions',
      link: modern ? 'session-table .subject' : '.session-select',
      leaf: modern ? 'session-case-view' : 'runtime-sessions-view',
      useful: modern
        ? '[data-testid=case-chip]'
        : '.session-heading .session-id,.session-facts',
      inline: !modern,
    },
    {
      name: 'Tools',
      link: 'a[href="/console/tools"]',
      leaf: 'tools-view',
      useful: modern ? 'table[aria-label="Servers"] .name a' : '.server-link',
      list: modern ? 'table[aria-label="Servers"] tr.data' : '.server-card',
      api: modern ? /^mcp-servers\/inventory$/ : /^tools(\/summary)?$/,
    },
    {
      name: 'Server tools',
      serverTools: modern,
      api: modern ? /^mcp-servers\/inventory$/ : undefined,
      source: '/tools',
      link: modern ? 'table[aria-label="Servers"] .name a' : '.server-link',
      leaf: 'tools-view',
      useful: modern ? 'table[aria-label="Tools"] .name a' : '.tool-name',
      list: modern ? 'table[aria-label="Tools"] tr.data' : 'tool-list-item',
      inline: true,
    },
    {
      name: 'Tool detail',
      source: '/tools',
      link: modern
        ? 'table[aria-label="Tools"] tr.data .action button'
        : 'tool-list-item .expand-toggle',
      leaf: 'tools-view',
      useful: modern
        ? 'inspect-tool tool-list-item,.fields tool-list-item'
        : '.tool-content code',
      inline: true,
    },
    {
      name: 'Audit',
      source: modern ? '/audit/records' : undefined,
      link: modern
        ? 'view-header .tabs a[href="/console/audit"]'
        : 'a[href="/console/audit"]',
      leaf: 'audit-view',
      useful: modern ? 'tr.data .name a' : '.timeline-group .primary-label',
      list: modern ? 'tr.data[data-id]' : '.timeline-group',
      api: modern ? /^audit-logs\/events$/ : /^audit-logs(\/grouped)?$/,
    },
    {
      name: 'Audit detail',
      source: '/audit',
      link: modern ? 'tr.data .name a' : '.timeline-group .expand-toggle',
      leaf: 'audit-view',
      useful: modern
        ? '#selected-event article'
        : '.event-details .detail-value',
      inline: true,
    },
    ...(modern
      ? [
          {
            name: 'Budgets',
            source: '/spend',
            link: 'view-header .tabs a[href="/console/spend/budgets"]',
            leaf: 'cost-view',
            useful: 'tr.data .name a',
            list: 'tr.data[data-id]',
            api: /^budget(?:\/page)?$/,
          },
          {
            name: 'Records',
            source: '/audit',
            link: 'view-header .tabs a[href="/console/audit/records"]',
            leaf: 'records-view',
            useful: 'button.class-row',
          },
          {
            name: 'Artifacts',
            source: '/audit',
            link: 'view-header .tabs a[href="/console/audit/artifacts"]',
            leaf: 'artifacts-view',
            useful: 'tr.data .name a',
            list: 'tr.data[data-id]',
            api: /^artifacts\/records$/,
          },
        ]
      : []),
  ];
};

type SessionState = Awaited<ReturnType<BrowserContext['storageState']>>;

function signIn(
  browser: Browser,
  username: string,
  frame: Frame
): Promise<SessionState> {
  return pacedLogin(test.info().project.outputDir, () =>
    prepareSession(browser, username, frame)
  );
}

async function prepareSession(
  browser: Browser,
  username: string,
  frame: Frame
): Promise<SessionState> {
  const context = await browser.newContext({ baseURL });
  try {
    await localOnly(context);
    const response = await context.request.post('/api/v1/auth/token/json', {
      maxRedirects: 0,
      data: { username, password: 'synthetic-console-scale-password' },
    });
    checkLogin(response);
    const auth = await response.json();
    const page = await context.newPage();
    await page.addInitScript((pair) => {
      localStorage.setItem('accessToken', pair.access_token);
      localStorage.setItem('refreshToken', pair.refresh_token);
    }, auth);
    await page.goto('/console/settings/profile');
    await page.locator('console-shell').waitFor();
    if ((await page.locator('script[src*="/assets/"]').count()) === 0)
      throw Error('Use the production build');
    const trigger = page
      .getByRole('button', { name: /^(User Menu|Person|Person menu)$/i })
      .first();
    await trigger.click();
    await page.getByText('Sign out', { exact: true }).first().waitFor();
    const change = page
      .getByText(frame === 'new' ? 'Try the new console' : 'Switch back', {
        exact: true,
      })
      .first();
    if (await change.isVisible()) {
      await Promise.all([
        page.waitForResponse(
          (r) =>
            new URL(r.url()).pathname === '/api/v1/console/me' &&
            r.request().method() === 'PATCH' &&
            r.ok()
        ),
        (async () => {
          await change.click();
          // Switching back asks first: it stops this person's built-in agent work.
          if (frame !== 'new')
            await page
              .getByRole('button', { name: 'Stop my work and switch back' })
              .click();
        })(),
      ]);
      await page
        .getByText('Sign out', { exact: true })
        .first()
        .waitFor({ state: 'hidden' });
      // A fresh document has to resolve the saved personal choice too.
      await page.reload();
      await trigger.click();
    }
    if (frame === 'new')
      await page.getByText('Switch back', { exact: true }).first().waitFor();
    else await expect(page.locator('#console-nav')).toBeAttached();
    // Never serialize the authenticated state to disk or carry list snapshots.
    return {
      cookies: [],
      origins: [
        {
          origin: baseURL,
          localStorage: [
            { name: 'accessToken', value: auth.access_token },
            { name: 'refreshToken', value: auth.refresh_token },
          ],
        },
      ],
    };
  } finally {
    await context.close();
  }
}

async function localOnly(context: Awaited<ReturnType<Browser['newContext']>>) {
  context.setDefaultTimeout(8000);
  await context.route('**/*', (route) =>
    new URL(route.request().url()).origin === baseURL
      ? route.continue()
      : route.abort()
  );
  await context.routeWebSocket('**/*', (ws) => {
    if (new URL(ws.url()).host === origin.host) ws.connectToServer();
    else void ws.close();
  });
}

async function control(
  page: Page,
  journey: Journey,
  frame: Frame
): Promise<Locator> {
  let links = page.locator(journey.link);
  if (
    journey.link.startsWith('console-runs-page ') &&
    !(await links.filter({ visible: true }).count())
  ) {
    const group = page
      .locator('console-runs-page .group button.toggle')
      .first();
    await group.waitFor();
    if ((await group.getAttribute('aria-expanded')) === 'false')
      await group.click();
  }
  if (!journey.source && frame === 'new') {
    // The old sidebar can exist briefly while the personal choice loads.
    // Wait for the scoped tree, including when CSS hides it on phones.
    const tree = page.locator('console-navigation');
    const sidebar = tree.locator('.static');
    await sidebar.locator('[data-entry="home"]').waitFor({ state: 'attached' });
    const quick = page.locator('console-bottom-bar').locator(journey.link);
    if (await quick.isVisible()) return quick;
    const approvals = journey.name === 'Approvals';
    const group = 'button[aria-label="More Inbox pages"]';
    let nav = sidebar;
    const phone = !(await sidebar.isVisible());
    if (phone || (approvals && !(await sidebar.locator(group).isVisible()))) {
      // The rail has no group buttons. Its Menu opens the labelled tree.
      const trigger = phone ? page.locator('console-bottom-bar') : sidebar;
      await trigger.getByRole('button', { name: 'Menu', exact: true }).click();
      nav = tree.locator('[data-console-panel]');
      await nav.waitFor();
    }
    if (approvals) {
      const expand = nav.locator(group);
      if ((await expand.getAttribute('aria-expanded')) !== 'true')
        await expand.click();
    }
    links = nav.locator('nav').locator(journey.link);
  } else if (!journey.source) {
    const nav = page.locator('#console-nav');
    await nav.waitFor({ state: 'attached' });
    if ((await nav.getAttribute('inert')) !== null)
      await page.getByRole('button', { name: 'Show navigation' }).click();
    links = nav.locator('.nav-list').locator(journey.link);
  }
  await links.first().waitFor({ state: 'attached' });
  const summary = links
    .first()
    .locator('xpath=ancestor::details[not(@open)]/summary');
  if (await summary.count()) await summary.click();
  const link = links.filter({ visible: true }).first();
  await link.scrollIntoViewIfNeeded();
  return link;
}

async function prime(
  page: Page,
  journey: Journey,
  frame: Frame,
  visit?: ListVisit
): Promise<void> {
  const link = await control(page, journey, frame);
  if (journey.serverTools && visit)
    visit.server = new URL(
      (await link.getAttribute('href')) ?? '',
      baseURL
    ).searchParams.get('server');
  await visit?.mark('prime');
  await link.tap();
  await page.locator(journey.leaf).locator(journey.useful).first().waitFor();
  await visit?.settle();
  await visit?.mark('back');
  if (journey.name === 'Tool detail' && journey.link.includes('aria-label'))
    await page.keyboard.press('Escape');
  else if (
    (journey.name === 'Audit detail' &&
      journey.link.includes('expand-toggle')) ||
    journey.name === 'Tool detail'
  )
    await link.tap();
  else await page.goBack();
  await page
    .locator(journey.leaf)
    .locator(journey.useful)
    .first()
    .waitFor({ state: 'hidden' });
}

/** Observe a real first-page hit on the same live shell cache at activation.
 * A cold miss, priming, count-only hit or unrelated hover is not evidence. */
async function watchCache(page: Page, journey: Journey) {
  const resource: Record<string, string> = {
    Inbox: 'console.inbox',
    Approvals: 'console.inbox',
    Flows: 'flows',
    'Grouped Flows': 'flows.groups',
    Runs: 'runs.groups',
    Sessions: 'sessions',
    Tools: '/mcp-servers/inventory',
    'Server tools': '/mcp-servers/inventory',
    Audit: 'audit.events',
    Artifacts: 'audit.files',
    Budgets: 'budgets',
  };
  return page.locator('console-shell').evaluateHandle((shell, name) => {
    type Cache = import('../src/console-read-cache').ConsoleReadCache;
    const host = shell as Element & { _actionCache?: Cache };
    const cache = host._actionCache;
    if (!cache || cache.disposed || !name) return () => false;
    const original = cache.peek;
    const hits = new Set<string>();
    const scope = cache.scope;
    cache.peek = function <T>(
      this: Cache,
      query: import('../src/console-read-cache').ConsoleQuery
    ) {
      const hit = original.call(this, query) as
        import('../src/console-read-cache').SavedRead<T> | undefined;
      if (
        query.resource === name &&
        !query.cursor &&
        hit &&
        performance.getEntriesByName('console-input').length
      ) {
        const row = (hit.value as { items?: { id?: string; key?: string }[] })
          .items?.[0];
        const id = row?.id ?? row?.key;
        if (id && hits.size < 4) hits.add(id);
      }
      return hit;
    };
    return (id: string) => {
      cache.peek = original;
      return (
        host._actionCache === cache &&
        !cache.disposed &&
        scope === cache.scope &&
        hits.has(id)
      );
    };
  }, resource[journey.name]);
}

async function sortList(leaf: Locator, name: string): Promise<boolean> {
  const order = orders[name];
  const session = name === 'Sessions';
  const narrow = leaf
    .locator(
      '[part=narrow-sort] select,.flow-sort select,.members .sort select'
    )
    .filter({ visible: true })
    .first();
  const header = leaf
    .locator(
      session
        ? 'th[aria-sort] button[title="Sort by last activity"]'
        : name === 'Flows'
          ? 'th button[data-sort-key="flow"]'
          : name === 'Runs'
            ? 'th button[data-sort-key="started"]'
            : 'th[aria-sort] button[part=sort]'
    )
    .filter({ visible: true })
    .first();
  if (await narrow.isVisible()) {
    if ((await narrow.inputValue()) === order) return false;
    await narrow.selectOption(order);
    return (await narrow.inputValue()) === order;
  }
  if (await header.isVisible()) {
    await header.click();
    const cell = header.locator('xpath=ancestor::th');
    return (
      (await cell.getAttribute('aria-sort')) ===
      (order.startsWith('-') || session ? 'descending' : 'ascending')
    );
  }
  if (session) {
    const filters = leaf.getByRole('button', { name: 'Filters', exact: true });
    if (!(await filters.isVisible())) return false;
    await filters.click();
    await leaf.locator('select[name=sort]').selectOption(order);
    await leaf.getByRole('button', { name: 'Apply filters' }).click();
    return true;
  }
  return false;
}

async function continueList(
  leaf: Locator,
  visit: ListVisit,
  phase: 'page' | 'members' | 'sort'
) {
  const scope =
    phase === 'members' || (phase === 'sort' && visit.pages('members').length)
      ? leaf.locator('.members')
      : leaf;
  const before =
    phase === 'page' ? visit.pages('visit', 'page') : visit.pages(phase);
  const next = scope
    .locator('table-pagination .next,button,sl-button')
    .filter({ hasText: /^\s*(Next|Load more|Show 50 more|Show more)/i })
    .or(scope.locator('table-pagination .next'))
    .filter({ visible: true })
    .first();
  if (before.length > 1) return;
  if ((await next.isVisible()) && (await next.isEnabled())) await next.click();
  else if (before[0]?.next) {
    const body = scope.locator('tbody').filter({ visible: true }).first();
    if (await body.isVisible())
      await body.evaluate((el) => (el.scrollTop = el.scrollHeight));
  } else return;
  await leaf.page().waitForTimeout(300);
  await visit.settle();
  if (!visit.pages(phase).some((p) => p.cursor))
    visit.issues.add('continuation not used');
}

/** Compare the mounted window with the server order without retaining IDs. */
async function renderedOrder(
  leaf: Locator,
  journey: Journey,
  pages: Read[]
): Promise<boolean> {
  const selector =
    journey.name === 'Runs'
      ? '.members .member[data-window]'
      : journey.name === 'Flows'
        ? 'flow-windowed-list tr.data[data-id]'
        : journey.list!;
  const expected = pages.flatMap((p) => p.ids);
  return leaf.locator(selector).evaluateAll((rows, ids) => {
    if (!rows.length || !ids.length || (rows.length < 2 && ids.length > 1))
      return false;
    let last = -1;
    return rows.every((row) => {
      const id = row.getAttribute('data-window') ?? row.getAttribute('data-id');
      const index = id ? ids.indexOf(id) : -1;
      if (index <= last) return false;
      last = index;
      const position = row.getAttribute('aria-posinset');
      const table = row.getAttribute('aria-rowindex');
      return (
        (!position || Number(position) === index + 1) &&
        (!table || Number(table) === index + 2)
      );
    });
  }, expected);
}

async function verifyBack(
  page: Page,
  leaf: Locator,
  journey: Journey,
  visit: ListVisit
) {
  const runs = journey.name === 'Runs';
  const groups = journey.name === 'Grouped Flows';
  const sessions = journey.name === 'Sessions';
  const selector = runs
    ? '.member a.case'
    : groups
      ? '.members a.name'
      : sessions
        ? 'session-table .subject'
        : 'flow-windowed-list tr.data[data-id] .name a';
  const links = leaf.locator(selector);
  const n = await links.count();
  if (!n) {
    visit.issues.add('missing Back target');
    return;
  }
  const target = links.nth(Math.floor(n / 2));
  await target.scrollIntoViewIfNeeded();
  await target.focus();
  const active = leaf.locator(selector + ':focus');
  if (!(await active.count())) {
    visit.issues.add('missing row focus');
    return;
  }
  const href = await active.getAttribute('href');
  const body =
    runs || groups
      ? page.locator('console-shell .main-content').first()
      : leaf.locator(
          sessions ? 'session-table tbody' : 'flow-windowed-list tbody'
        );
  const offset = await body.evaluate((el) => el.scrollTop);
  const here = page.url();
  await visit.mark('return');
  await page.evaluate(() => (window.consoleObservation.returning = true));
  await page.keyboard.press('Enter');
  await page
    .locator(
      runs
        ? 'flow-execution-view work-case'
        : sessions
          ? 'session-case-view'
          : 'flow-view'
    )
    .first()
    .waitFor();
  await page.goBack();
  const restored = leaf.locator(selector + ':focus');
  await restored.waitFor({ timeout: 3000 }).catch(() => {});
  await page.waitForTimeout(300);
  if (page.url() !== here)
    visit.issues.add('Back did not restore the list address');
  if (
    !href ||
    !(await restored.count()) ||
    (await restored.getAttribute('href')) !== href
  )
    visit.issues.add('Back did not restore row focus');
  if (Math.abs((await body.evaluate((el) => el.scrollTop)) - offset) > 0.5)
    visit.issues.add('Back did not restore the scroll offset');
}

async function exercise(
  page: Page,
  journey: Journey,
  visit: ListVisit | undefined,
  modern: boolean
) {
  const leaf = page.locator(journey.leaf);
  const rows = leaf.locator(journey.list!);
  await visit?.settle();
  await visit?.mark('page');
  await rows.last().scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  if (visit) {
    await visit.settle();
    await continueList(leaf, visit, 'page');
    if (modern && ['Grouped Flows', 'Runs'].includes(journey.name)) {
      // Paging can move the first busy group outside the mounted window.
      await page
        .locator('console-shell .main-content')
        .first()
        .evaluate((el) => (el.scrollTop = 0));
      await page.waitForTimeout(300);
      await visit.mark('members');
      const toggle = leaf.locator('.group button.toggle').first();
      await toggle.click();
      await leaf
        .locator('.members .member:not(.placeholder)')
        .first()
        .waitFor();
      await visit.settle();
      await continueList(leaf, visit, 'members');
    }
    if (!modern) {
      const legacySort = leaf
        .locator('th .sort-button,th.sortable,button[aria-label^="Sort"]')
        .filter({ visible: true })
        .first();
      if (await legacySort.isVisible()) await legacySort.click();
    }
    const order = modern && orders[journey.name];
    if (order) {
      await visit.mark('sort');
      if (!(await sortList(leaf, journey.name)))
        visit.issues.add('missing or unchanged sort control');
      await page.waitForTimeout(300);
      await visit.settle();
      if (!(await renderedOrder(leaf, journey, visit.pages('sort'))))
        visit.issues.add('sorted rows did not reset in view');
      await continueList(leaf, visit, 'sort');
      if (!(await renderedOrder(leaf, journey, visit.pages('sort'))))
        visit.issues.add('rendered order mismatch');
    }
  }
  await page.mouse.wheel(0, 600);
  await page.waitForTimeout(300);
  await visit?.settle();
  if (
    visit &&
    modern &&
    ['Flows', 'Grouped Flows', 'Runs', 'Sessions'].includes(journey.name)
  )
    await verifyBack(page, leaf, journey, visit);
  else {
    await visit?.mark('return');
    await page.evaluate(() => (window.consoleObservation.returning = true));
    await page.goBack();
    await page.waitForTimeout(300);
  }
}

/** Compatibility with the held-import and request classification controls. */
function listRead(
  api: RegExp,
  response: Response,
  started = 0,
  server?: string | null
): string | undefined {
  if (!response.ok()) return;
  const read = projectRead(
    api,
    response.request(),
    server,
    response.headers()['x-total-count'],
    {},
    0
  );
  if (
    !read ||
    read.member ||
    (read.at < started && !read.shared) ||
    read.size === '0'
  )
    return;
  return read.size;
}

// A native document navigation destroys the observer along with the shell.
// Report that failed visit and keep measuring the rest of the group.
function finishObservation() {
  if (!window.consoleObservation) return null;
  window.finishConsoleObservation();
  return window.consoleObservation;
}

// dataCollected parses 64-bit trace IDs into rounded JS numbers before
// Playwright delivers them. Read the original integers in memory instead.
async function collectFrames(
  client: CDPSession,
  ticks: Tick[]
): Promise<boolean> {
  const done = new Promise<{ stream?: string; dataLossOccurred?: boolean }>(
    (resolve) => client.once('Tracing.tracingComplete', resolve)
  );
  await client.send('Tracing.end');
  const { stream, dataLossOccurred } = await done;
  if (!stream) return false;
  try {
    let json = '';
    for (;;) {
      const { data, eof, base64Encoded } = await client.send('IO.read', {
        handle: stream,
      });
      if (base64Encoded || json.length + data.length > 64 * 1024 * 1024)
        return false;
      json += data;
      if (eof) break;
    }
    return projectTrace(json, ticks) && !dataLossOccurred;
  } finally {
    await client.send('IO.close', { handle: stream });
  }
}

/** Leave first paint and useful content untouched, then expose below-fold facts. */
async function presentHome(page: Page, home: Journey): Promise<void> {
  const leaf = page.locator(home.leaf);
  for (const [name, selector] of Object.entries(home.sections!)) {
    if (
      await page.evaluate(
        (key) => performance.getEntriesByName('console-' + key).length > 0,
        name
      )
    )
      continue;
    const host = home.sectionHosts?.[name];
    const section = (host ? leaf.locator(host) : leaf)
      .locator(selector)
      .filter({ visible: true })
      .first();
    // A missing region must not suppress observations of later sections.
    if (
      !(await section.waitFor({ timeout: 1500 }).then(
        () => true,
        () => false
      ))
    )
      continue;
    await section.scrollIntoViewIfNeeded();
    await page
      .waitForFunction(
        (key) => performance.getEntriesByName('console-' + key).length > 0,
        name,
        { timeout: 1500 }
      )
      .catch(() => {});
  }
}

async function measure(
  page: Page,
  frame: Frame,
  journey: Journey,
  mode: Mode,
  ticks: Tick[]
): Promise<Sample | { issues: string[] }> {
  if (frame === 'new' && journey.name === 'Flows') {
    // Exercise the saved flat choice separately from the large-account default.
    await page.addInitScript(() =>
      localStorage.setItem('preloop.console.flows.group', 'none')
    );
  }
  const visit = journey.api
    ? new ListVisit(page, journey.api, journey.serverTools)
    : undefined;
  await page.goto('/console' + (journey.source ?? '/settings/profile'));
  await page.locator('console-shell').waitFor();
  await page
    .locator(frame === 'new' ? 'console-navigation' : '#console-nav')
    .waitFor({ state: 'attached' });
  if (journey.name === 'Tool detail')
    await page
      .locator('.server-link,table[aria-label="Servers"] .name a')
      .first()
      .tap();
  if (mode !== 'cold') await prime(page, journey, frame, visit);
  const link = await control(page, journey, frame);
  if (journey.serverTools && visit) {
    const selected = new URL(
      (await link.getAttribute('href')) ?? '',
      baseURL
    ).searchParams.get('server');
    if (!selected || (mode !== 'cold' && selected !== visit.server))
      visit.issues.add('missing selected server');
    visit.server = selected;
  }
  const cache =
    visit && mode !== 'cold' && frame === 'new'
      ? await watchCache(page, journey)
      : undefined;
  if (mode !== 'cold') await visit?.mark('intent');
  if (mode === 'pointer') await link.hover();
  if (mode === 'focus') await link.focus();
  if (mode !== 'cold') await page.waitForTimeout(250);
  const client = await page.context().newCDPSession(page);
  await client.send('Tracing.start', {
    transferMode: 'ReturnAsStream',
    categories:
      'blink.user_timing,devtools.timeline,disabled-by-default-devtools.timeline.frame,benchmark,latencyInfo',
  });
  try {
    const { api, ...destination } = journey;
    await page.evaluate(observe, {
      target: await link.elementHandle(),
      destination,
      keyboard: mode === 'focus',
    });
    if (mode === 'cold') await link.tap();
    else if (mode === 'pointer') await link.click();
    else await page.keyboard.press('Enter');
    await page
      .waitForFunction(
        () => !window.consoleObservation || window.consoleObservation.ready,
        null,
        {
          timeout: 5000,
        }
      )
      .catch(() => {});
    await page.waitForTimeout(300);
    const issues: string[] = [];
    if (journey.list && !api) issues.push('missing list API coverage');
    let hit = false;
    if (api && visit) {
      await visit.mark('visit');
      const id = visit.pages('prime')[0]?.ids[0];
      if (
        cache &&
        id &&
        (await page.evaluate(() => !!window.consoleObservation))
      )
        hit = await cache.evaluate((test, key) => test(key), id);
      if (
        journey.serverTools &&
        (!visit.server ||
          new URL(page.url()).searchParams.get('server') !== visit.server)
      )
        issues.push('missing selected server');
      if (
        journey.leaf === 'inbox-view' &&
        !(await page
          .locator('inbox-view .filters .count')
          .filter({ hasText: /\d+ of / })
          .isVisible())
      )
        issues.push('missing rendered Inbox total');
    }
    if (
      journey.list &&
      (await page.evaluate(() => window.consoleObservation?.ready))
    )
      await exercise(page, journey, visit, frame === 'new');
    if (
      journey.sections &&
      (await page.evaluate(() => window.consoleObservation?.ready))
    )
      await presentHome(page, journey);
    if (visit) {
      await visit.settle();
      const modern = frame === 'new';
      issues.push(
        ...visit.issues,
        ...auditReads(
          journey.name,
          visit.reads,
          visit.boundaries,
          mode !== 'cold',
          hit,
          modern,
          modern ? orders[journey.name] : undefined
        )
      );
    }
    const state = await page.evaluate(finishObservation);
    const complete = await collectFrames(client, ticks);
    if (!state) {
      return {
        issues: [...issues, 'remounted shell', 'missing first visible fact'],
      };
    }
    const sample = measureFrames(
      ticks,
      state,
      mode,
      Object.keys(journey.sections ?? {}),
      !complete
    );
    sample.issues.push(...issues);
    return Object.assign(
      sample,
      visit ? { list: visit.evidence(mode !== 'cold' ? hit : undefined) } : {}
    );
  } finally {
    await client.detach();
  }
}

test('Runs restores the exact focused row and offset after page 50 on the rail', async ({
  browser,
}) => {
  const storageState = await signIn(browser, 'northwind-scale', 'new');
  const context = await browser.newContext({
    baseURL,
    storageState,
    hasTouch: true,
    reducedMotion: 'reduce',
    viewport: { width: 820, height: 900 },
  });
  try {
    await localOnly(context);
    const page = await context.newPage();
    const path = '/console/runs?group=flow&range=30d&q=flow#work';
    await page.goto(path);
    const runs = page.locator('console-runs-page');
    await runs.locator('.group button.toggle').first().press('Enter');
    const more = runs.locator('[data-more="members"]');
    await more.waitFor();
    await expect(runs.locator('.group-tools .grow')).toContainText('50 of ');
    // Keep focus away from the paging control until page 50. Scrolling
    // it into view earlier also activates automatic paging.
    for (let i = 1; i < 50; i++) {
      await more.evaluate((button: HTMLButtonElement) => button.click());
      await expect(runs.locator('.group-tools .grow')).toContainText(
        ((i + 1) * 50).toLocaleString('en-US') + ' of '
      );
    }
    await more.focus();
    const rows = runs.locator('.member a.case');
    await expect
      .poll(() =>
        rows
          .last()
          .evaluate((el) =>
            Number(el.closest('[aria-posinset]')?.getAttribute('aria-posinset'))
          )
      )
      .toBeGreaterThan(2495);
    const mounted = await rows.count();
    expect(mounted).toBeLessThan(100);
    const target = rows.nth(Math.floor(mounted / 2));
    await target.focus();
    const focused = runs.locator('.member a.case:focus');
    const href = await focused.getAttribute('href');
    const body = page.locator('console-shell .main-content').first();
    const offset = await body.evaluate((el) => el.scrollTop);
    expect(offset).toBeGreaterThan(0);
    await page.keyboard.press('Enter');
    await page.locator('flow-execution-view work-case').first().waitFor();
    await page.goBack();
    await expect(page).toHaveURL(new URL(path, baseURL).href);
    await expect(focused).toHaveAttribute('href', href!);
    await expect
      .poll(() => body.evaluate((el) => el.scrollTop))
      .toEqual(offset);
  } finally {
    await context.close();
  }
});

test('Sessions keeps page 50 ordered and restores the focused row on Back', async ({
  browser,
}) => {
  const storageState = await signIn(browser, 'northwind-scale', 'new');
  const context = await browser.newContext({
    baseURL,
    storageState,
    viewport: { width: 1440, height: 900 },
  });
  try {
    await localOnly(context);
    const page = await context.newPage();
    await page.goto('/console/sessions');
    const list = page.locator('session-table');
    const body = list.locator('tbody');
    const count = page.locator('sessions-collection .count');
    for (let i = 1; i <= 50; i++) {
      await expect(count).toContainText(
        (i * 50).toLocaleString('en-US') + ' of '
      );
      if (i < 50) await body.evaluate((el) => (el.scrollTop = el.scrollHeight));
    }
    const summary = await list.evaluate((el) => {
      const { rows } =
        el as import('../src/components/session-table').SessionTable;
      return {
        distinct: new Set(rows.map((row) => row.id)).size,
        ordered: rows.every((row, i) => {
          if (!i) return true;
          const previous = rows[i - 1];
          if ((previous.state === 'live') !== (row.state === 'live'))
            return previous.state === 'live';
          const elapsed =
            Date.parse(previous.last_activity_at) -
            Date.parse(row.last_activity_at);
          return elapsed > 0 || (elapsed === 0 && previous.id > row.id);
        }),
      };
    });
    expect(summary).toEqual({ distinct: 2500, ordered: true });
    expect(await list.locator('tr.data').count()).toBeLessThan(100);
    await body.evaluate(
      (el) => (el.scrollTop = el.scrollHeight - el.clientHeight)
    );
    // The rendered window can change between focus and Enter. Pin a row
    // on page 50 and activate the actual keyboard focus.
    const { target, replay } = await list.evaluate((el) => {
      const row = (el as import('../src/components/session-table').SessionTable)
        .rows[2495];
      return {
        target: row.id,
        replay: row.state === 'ended' && !!row.runtime_session_id,
      };
    });
    const link = list.locator(`tr[data-id="${target}"] .subject`);
    await link.focus();
    await expect(link).toBeFocused();
    const href = await link.getAttribute('href');
    const offset = await body.evaluate((el) => el.scrollTop);
    await page.keyboard.press('Enter');
    await expect(page).toHaveURL(new URL(href!, baseURL).href);
    await expect(
      page.locator('session-case-view [role=tab][aria-selected=true]')
    ).toHaveText(replay ? 'Replay' : 'Live');
    await expect(
      page.locator(
        replay
          ? 'session-case-view preloop-session-observer'
          : 'session-case-view session-live-transcript'
      )
    ).toBeVisible();
    await page.goBack();
    await expect(list.locator('.subject:focus')).toHaveAttribute('href', href!);
    expect(await body.evaluate((el) => el.scrollTop)).toBeCloseTo(offset, 0);
  } finally {
    await context.close();
  }
});

test('classic Inbox uses the populated strip after Home replaces its temporary link', async ({
  page,
}) => {
  const inbox = journeys('old').find((journey) => journey.name === 'Inbox')!;
  await page.setContent(
    '<a class="attention-strip-all" href="/console/attention">Attention</a>'
  );
  await expect(page.locator(inbox.link)).toHaveCount(0);
  await page.setContent(
    '<div class="attention-strip"><a class="attention-strip-all" href="/console/attention">View all</a></div>'
  );
  await expect(await control(page, inbox, 'old')).toHaveText('View all');
});

test('a document replacement fails the shell and useful content checks', async ({
  page,
}) => {
  await page.route(baseURL + '/**', (route) =>
    route.fulfill({
      contentType: 'text/html',
      body: '<console-shell><a href="/detail">Open</a></console-shell>',
    })
  );
  await page.goto(baseURL);
  await page.evaluate(observe, {
    target: await page.locator('a').elementHandle(),
    destination: { leaf: 'detail-view', useful: '.row' },
    keyboard: false,
  });
  await page.locator('a').click();
  await page.waitForURL('**/detail');
  expect(await page.evaluate(finishObservation)).toBeNull();
});

test('probe separates row reads from independent counts for the same list', async ({
  page,
}) => {
  const flows = journeys('new').find((j) => j.name === 'Flows')!;
  const sessions = journeys('new').find((j) => j.name === 'Sessions')!;
  const groups = journeys('new').find((j) => j.name === 'Grouped Flows')!;
  const groupedReads: string[] = [];
  const flowReads: string[] = [];
  const sessionReads: string[] = [];
  await page.route(baseURL + '/**', (route) =>
    route.fulfill({
      json: {},
      headers: route.request().url().includes('/summary')
        ? { 'X-Total-Count': '500' }
        : {},
    })
  );
  await page.goto(baseURL);
  page.on('response', (response) => {
    const grouped = listRead(groups.api!, response);
    if (grouped) groupedReads.push(grouped);
    const flow = listRead(flows.api!, response);
    const session = listRead(sessions.api!, response);
    if (flow) flowReads.push(flow);
    if (session) sessionReads.push(session);
  });
  await page.evaluate(async () => {
    // Invalid total, wrong first page and an unrelated count must stay visible
    // as failures even if later requests use the right size.
    await fetch('/api/v1/flows?limit=0');
    await fetch('/api/v1/flows/summary?limit=1');
    await fetch('/api/v1/flows/summary?limit=50');
    await fetch('/api/v1/tools/count');
    await fetch('/api/v1/flows/summary?search=example&limit=0');
    await fetch('/api/v1/flows/groups?by=preset&limit=10');
    await fetch('/api/v1/flows/groups?by=preset&limit=50');
    await fetch('/api/v1/flows/groups/preset/example/flows?limit=20');
    await fetch('/api/v1/flows/count');
    for (const data of [{ limit: 50 }, { count_only: true }]) {
      await fetch('/api/v1/sessions/query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
    }
  });
  expect(flowReads).toEqual(['1', '50', 'count']);
  expect(groupedReads).toEqual(['10', '50', 'count']);
  expect(sessionReads).toEqual(['50', 'count']);
});

test('Server tools requires a page and independent count for the selected server', async ({
  page,
}) => {
  const journey = journeys('new').find((j) => j.name === 'Server tools')!;
  expect(journey.serverTools).toBe(true);
  expect(journeys('old').find((j) => j.name === 'Server tools')?.link).toBe(
    '.server-link'
  );
  await page.route(baseURL + '/**', (route) =>
    route.fulfill({
      json: {},
      status: route.request().url().includes('limit=9&') ? 403 : 200,
    })
  );
  await page.goto(baseURL);
  const sizes: string[] = [];
  page.on('response', (response) => {
    const size = listRead(journey.api!, response, 0, 'selected');
    if (size) sizes.push(size);
  });
  await page.evaluate(async () => {
    const read = (query: string) =>
      fetch('/api/v1/mcp-servers/inventory?' + query);
    for (const scope of [
      '',
      'server_id=selected',
      'server_id=selected&tools=false',
      'server_id=other&tools=true',
      'server_id=selected&tools=true&coverage=no_rules',
      'server_id=selected&server_id=other&tools=true',
    ]) {
      await read(scope + '&limit=50');
      await read(scope + '&count=true');
    }
    await read('limit=9&server_id=selected&tools=true');
  });
  expect(sizes).toEqual([]);
  await page.evaluate(async () => {
    const url =
      '/api/v1/mcp-servers/inventory?server_id=selected&tools=true&sort=name';
    await fetch(url + '&limit=100');
    await fetch(url + '&limit=50');
    await fetch(url + '&count=true');
  });
  expect(sizes).toEqual(['100', '50', 'count']);
});

test('probe distinguishes native active and hover from a pending tab tint', async ({
  page,
}) => {
  await page.setContent(
    '<console-shell><view-header></view-header></console-shell>'
  );
  await page.evaluate(() => {
    document
      .querySelector('view-header')!
      .attachShadow({ mode: 'open' }).innerHTML =
      '<style>a:hover { color: red } a:active, a.pending { background: blue }</style><nav class="tabs"><a href="#next">Next</a></nav>';
  });
  const link = page.locator('a');
  await page.evaluate(observe, {
    target: await link.elementHandle(),
    destination: { leaf: 'next-page', useful: '.row' },
    keyboard: false,
  });
  await link.hover();
  await page.mouse.down();
  await page.waitForFunction(
    () => performance.getEntriesByName('console-feedback').length
  );
  await page.mouse.up();
  expect(
    await page.evaluate(() => window.consoleObservation.feedbackSignal)
  ).toBe('style');
  expect(
    await page.evaluate(
      () => performance.getEntriesByName('console-tab-tint').length
    )
  ).toBe(0);
  await link.evaluate((el) => el.classList.add('pending'));
  await page.waitForFunction(
    () => performance.getEntriesByName('console-tab-tint').length
  );
  await page.evaluate(finishObservation);
});

test('Home requires the permitted section itself, excluding unrelated actions and loading shells', async ({
  page,
}) => {
  const home = journeys('new').find((j) => j.name === 'Home')!;
  const sections = { plan: home.sections!.plan, usage: home.sections!.usage };
  await page.setContent(`<console-shell>
    <a href="#home">Home</a>
    <briefing-view><h1>Home</h1>
      <a class="start" href="/console/start">Start something new</a>
      <div class="slot-usage"><div aria-busy="true">Loading</div></div>
      <plan-card></plan-card>
    </briefing-view>
    </console-shell>`);
  await page.evaluate(observe, {
    target: await page.locator('a[href="#home"]').elementHandle(),
    destination: {
      leaf: home.leaf,
      useful: home.useful,
      sectionHosts: home.sectionHosts,
      sections,
    },
    keyboard: false,
  });
  await page.locator('a[href="#home"]').click();
  await page.evaluate(() => new Promise(requestAnimationFrame));
  expect(
    await page.evaluate(() =>
      ['plan', 'usage'].map(
        (s) => performance.getEntriesByName('console-' + s).length
      )
    )
  ).toEqual([0, 0]);
  await page.evaluate(() => {
    document
      .querySelector('plan-card')!
      .attachShadow({ mode: 'open' }).innerHTML =
      '<section aria-label="Your plan"><span class="summary">1 verified · 0 skipped</span><a href="/console/plan">Open plan</a></section>';
  });
  await page.waitForFunction(
    () => performance.getEntriesByName('console-plan').length
  );
  const state = await page.evaluate(finishObservation);
  expect(state?.issues).toContain('missing first visible fact');
  expect(
    await page.evaluate(
      () => performance.getEntriesByName('console-usage').length
    )
  ).toBe(0);
});

test('Home marks visible section facts and excludes pending or hidden rows', async ({
  page,
}) => {
  const home = journeys('new').find((j) => j.name === 'Home')!;
  await page.setContent(`<console-shell>
    <a href="#home">Home</a>
    <briefing-view><h1>Home</h1><briefing-sections></briefing-sections></briefing-view>
    </console-shell>`);
  await page.evaluate(() => {
    document
      .querySelector('briefing-sections')!
      .attachShadow({ mode: 'open' }).innerHTML = `
      <li data-section="usage"><button class="head"><span class="figure">23</span></button></li>
      <li data-section="delivery"><div class="manage"><a href="/console/reports/delivery">Manage delivery</a></div></li>
      <li data-section="activity" aria-busy="true"><button class="head"><span class="figure">Loading</span></button></li>
      <li data-section="inventory" hidden><button class="head"><span class="figure">20</span></button></li>`;
  });
  await page.evaluate(observe, {
    target: await page.locator('a[href="#home"]').elementHandle(),
    destination: home,
    keyboard: false,
  });
  await page.locator('a[href="#home"]').click();
  await page.evaluate(() => new Promise(requestAnimationFrame));
  await page.evaluate(finishObservation);
  expect(
    await page.evaluate(() =>
      ['usage', 'delivery', 'activity', 'inventory'].map(
        (s) => performance.getEntriesByName('console-' + s).length
      )
    )
  ).toEqual([1, 1, 0, 0]);
});

test('probe accepts only the shared successful Inbox count from before navigation', async ({
  page,
}) => {
  const api = journeys('new').find((j) => j.name === 'Inbox')!.api!;
  const reads: string[] = [];
  await page.route(baseURL + '/**', (route) =>
    route.fulfill({
      json: {},
      status: route.request().method() === 'POST' ? 403 : 200,
    })
  );
  await page.goto(baseURL);
  page.on('response', (response) => {
    const size = listRead(
      api,
      response,
      response.request().timing().startTime + 1
    );
    if (size) reads.push(size);
  });
  await page.evaluate(async () => {
    await fetch('/api/v1/console/inbox?limit=50');
    await fetch('/api/v1/console/inbox/count?q=example');
    await fetch('/api/v1/console/inbox/count', { method: 'POST' });
    await fetch('/api/v1/console/inbox/count');
  });
  expect(reads).toEqual(['count']);
});

for (const name of ['Flows', 'Grouped Flows']) {
  test(`probe sees drawer dismissal and outlet paint before the ${name} import resolves`, async ({
    browser,
  }) => {
    const storageState = await signIn(browser, 'northwind-scale', 'new');
    const context = await browser.newContext({
      baseURL,
      storageState,
      hasTouch: true,
      viewport: { width: 390, height: 844 },
    });
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    try {
      await localOnly(context);
      const page = await context.newPage();
      await page.route('**/assets/flows-view-*.js', async (route) => {
        await gate;
        await route.fallback();
      });
      await page.goto('/console/settings/profile');
      if (name === 'Flows')
        await page.evaluate(() =>
          localStorage.setItem('preloop.console.flows.group', 'none')
        );
      const flow = journeys('new').find((j) => j.name === name)!;
      const link = await control(page, flow, 'new');
      const { api, ...destination } = flow;
      await page.evaluate(observe, {
        target: await link.elementHandle(),
        destination,
        keyboard: false,
      });
      const reads: string[] = [];
      page.on('response', (response) => {
        const size = listRead(api!, response);
        if (size !== undefined) reads.push(size);
      });
      await link.tap();
      await expect(
        page.locator('console-shell > console-route-skeleton')
      ).toBeVisible();
      await page.waitForFunction(
        () => performance.getEntriesByName('console-paint').length
      );
      expect(
        await page.evaluate(
          () => performance.getEntriesByName('console-feedback').length
        )
      ).toBe(1);
      expect(await page.evaluate(() => window.consoleObservation.ready)).toBe(
        false
      );
      release();
      await page.waitForFunction(() => window.consoleObservation.ready);
      await expect.poll(() => reads).toContain('count');
      if (name === 'Grouped Flows') {
        await expect(page.locator('flows-view .group-note')).toHaveText(
          'Grouped by preset'
        );
      }
      expect(reads.find((size) => size !== 'count')).toBe('50');
      await page.evaluate(() => window.finishConsoleObservation());
      await page.goBack();
      const sessions = journeys('new').find((j) => j.name === 'Sessions')!;
      const next = await control(page, sessions, 'new');
      await expect(next).toHaveAttribute('href', '/console/sessions');
      await next.tap();
      await expect(
        page.locator(sessions.leaf).locator(sessions.useful).first()
      ).toBeVisible();
    } finally {
      release();
      await context.close();
    }
  });
}

for (const name of ['Tools', 'Flow detail'])
  for (const width of name === 'Tools' ? [390, 820, 1280, 1440] : [390, 1440]) {
    test(`cold ${width} ${name} import keeps the outlet geometry and heading focus`, async ({
      browser,
    }) => {
      const storageState = await signIn(browser, 'northwind-scale', 'new');
      const context = await browser.newContext({
        baseURL,
        storageState,
        viewport: { width, height: width === 390 ? 844 : 900 },
        hasTouch: true,
        reducedMotion: width === 390 ? 'reduce' : 'no-preference',
      });
      let release!: () => void;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      try {
        await localOnly(context);
        const page = await context.newPage();
        const journey = journeys('new').find((j) => j.name === name)!;
        const tools = name === 'Tools';
        let imports = 0;
        await page.route(`**/assets/${journey.leaf}-*.js`, async (route) => {
          imports++;
          await gate;
          await route.fallback();
        });
        await page.goto('/console' + (journey.source ?? '/settings/profile'));
        const shell = await page.locator('console-shell').elementHandle();
        const link = await control(page, journey, 'new');
        const { api, ...destination } = journey;
        await page.evaluate(observe, {
          target: await link.elementHandle(),
          destination,
          keyboard: false,
        });
        expect(imports).toBe(0);
        await link.tap();
        await expect.poll(() => imports).toBe(1);
        const pending = page.locator('console-shell > console-route-skeleton');
        await expect(pending).toBeVisible();
        await page.waitForFunction(
          () => performance.getEntriesByName('console-paint').length
        );
        // Keep the real module blocked beyond the first-paint budget.
        await page.waitForTimeout(160);
        expect(await page.evaluate(() => window.consoleObservation.ready)).toBe(
          false
        );
        await expect(page.locator(journey.leaf)).toHaveCount(0);
        await expect(pending.locator('h1')).toBeFocused();
        const slots = tools
          ? [
              'h1',
              '.state',
              'nav',
              '.bar',
              '.search-slot, .bar sl-input',
              '.filter-slot, .bar sl-select',
              '.bar .pin-slot',
              '.count',
              'tr.data',
            ]
          : [
              'h1',
              '.flow-sentence',
              '.flow-tabs',
              '.flow-facts',
              '.case-filters',
              '.case-row',
            ];
        const layout = async (root: Locator): Promise<number[][]> =>
          Promise.all(
            slots.map(async (selector) => {
              const box = await root.locator(selector).first().boundingBox();
              if (!box) throw Error('Missing layout slot ' + selector);
              return [box.x, box.y, box.width, box.height];
            })
          );
        const initial = await layout(pending);
        release();
        await page.waitForFunction(() => window.consoleObservation.ready);
        const leaf = page.locator(journey.leaf);
        await expect(leaf.locator('h1').first()).toBeFocused();
        await expect(
          leaf
            .locator(tools ? 'tr.data[data-id]' : '.case-row[role=listitem]')
            .first()
        ).toBeVisible();
        await expect.poll(() => layout(leaf)).toEqual(initial);
        expect(await shell!.evaluate((el) => el.isConnected)).toBe(true);
        expect(imports).toBe(1);
        await page.evaluate(() => window.finishConsoleObservation());
      } finally {
        release();
        await context.close();
      }
    });
  }

for (const frame of ['old', 'new'] as const)
  test.describe(frame, () => {
    test('empty scope', async ({ browser }) => {
      const empty = await signIn(browser, 'northwind-empty', frame);
      const context = await browser.newContext({
        baseURL,
        storageState: empty,
      });
      try {
        await localOnly(context);
        const page = await context.newPage();
        await page.goto('/console/flows');
        await expect(
          page.getByText('No flows yet', { exact: true })
        ).toBeVisible();
        await expect(page.getByText(/Northwind flow/)).toHaveCount(0);
      } finally {
        await context.close();
      }
    });
    test('navigation', async ({ browser }, info: TestInfo) => {
      // A group missing its target must not restart the worker and sign in
      // again for every route. Report all failures after the last group.
      const failures: string[] = [];
      const match = new RegExp(process.env.CONSOLE_GROUP ?? '.');
      const session = navigationLogin(() =>
        signIn(browser, 'northwind-scale', frame)
      );
      const inventory: GroupSummary[] = [];
      const modes = ['cold', 'pointer', 'focus'] as const;
      const plannedGroups =
        widths.length * journeys(frame).length * modes.length;
      const revision = execFileSync('git', ['rev-parse', 'HEAD'], {
        encoding: 'utf8',
      }).trim();
      const seed = process.env.CONSOLE_SEED ?? '3238';
      if (!/^-?\d{1,16}$/.test(seed)) throw Error('Invalid seed label');
      for (const width of widths)
        for (const journey of journeys(frame))
          for (const mode of modes) {
            const group = `${width} ${journey.name} ${mode}`;
            if (!match.test(group)) continue;
            await test.step(group, async () => {
              const prefix = group.replaceAll(' ', '-');
              const attempts: Attempt[] = Array.from(
                { length: repetitions },
                () => ({ status: 'unattempted' })
              );
              const traces: Tick[][] = [];
              const metadata = {
                frame,
                width,
                route: journey.name,
                mode,
                seed,
                revision,
                hardware: [arch(), cpus()[0].model, cpus().length, totalmem()],
                browser: browser.version(),
              };
              for (let i = 0; i < repetitions; i++) {
                const ticks: Tick[] = [];
                traces.push(ticks);
                let stage = 'sign-in';
                try {
                  const state = await session();
                  stage = 'context';
                  const context = await browser.newContext({
                    baseURL,
                    storageState: state,
                    viewport: { width, height: width === 390 ? 844 : 900 },
                    hasTouch: true,
                    reducedMotion:
                      mode === 'focus' ? 'reduce' : 'no-preference',
                  });
                  try {
                    await localOnly(context);
                    stage = 'measurement';
                    const sample = await measure(
                      await context.newPage(),
                      frame,
                      journey,
                      mode,
                      ticks
                    );
                    attempts[i] =
                      'sections' in sample
                        ? { status: 'measured', sample }
                        : { status: 'missing', issues: sample.issues };
                    stage = 'close';
                  } finally {
                    await context.close();
                  }
                } catch (error) {
                  // Error messages, call logs and page URLs may contain private data.
                  const prior = attempts[i];
                  const issues = exceptionIssues(stage, error);
                  if (prior.status === 'measured')
                    attempts[i] = {
                      status: 'exception',
                      issues,
                      sample: prior.sample,
                    };
                  else
                    attempts[i] = {
                      status: 'exception',
                      issues:
                        prior.status === 'missing'
                          ? [...prior.issues, ...issues]
                          : issues,
                    };
                  break;
                }
              }
              const result = visitReport(
                attempts,
                mode,
                Object.keys(journey.sections ?? {})
              );
              const { samples, visits, lost, ...summary } = result;
              await writeFile(
                info.outputPath(prefix + '-timings.json'),
                JSON.stringify({ ...metadata, ...result })
              );
              if (
                result.issues.length ||
                process.env.CONSOLE_KEEP_FRAMES === '1'
              )
                await writeFile(
                  info.outputPath(prefix + '-frames.json'),
                  JSON.stringify(traces)
                );
              inventory.push({ group, mode, ...summary });
              console.log(JSON.stringify({ ...metadata, ...summary }));
              if (result.issues.length)
                failures.push(group + ' — ' + result.issues.join(', '));
            });
          }
      await writeFile(
        info.outputPath(frame + '-inventory.json'),
        JSON.stringify({
          frame,
          revision,
          ...frameReport(inventory, plannedGroups),
          groups: inventory,
        })
      );
      expect(inventory.length, 'no matching groups').toBeGreaterThan(0);
      expect(failures).toEqual([]);
    });
  });

test('probe preserves independent precision, missing marks and exceptional slots', () => {
  const sample: Sample = {
    paint: 1,
    feedback: 49,
    content: 373.012345,
    sections: { plan: 1 },
    raw: { paint: 2, feedback: 50.00001, sections: {} },
    issues: [],
    unverified: ['unverified TouchStart'],
    longest: 0,
    shift: 0,
    rows: 1,
  };
  const report = visitReport(
    [
      { status: 'measured', sample },
      { status: 'missing', issues: ['remounted shell'] },
      { status: 'exception', issues: ['measurement exception'] },
      { status: 'unattempted' },
    ],
    'cold',
    ['plan']
  );
  expect(report.expected).toBe(4);
  expect(report.verified.p95).toEqual(373.012345);
  expect(report.verified.issues).not.toContain(
    'tap feedback missing or over 50 ms'
  );
  expect(report.verified.issues).toContain('unverified TouchStart');
  expect(report.raw.issues).toContain('tap feedback missing or over 50 ms');
  expect(report.raw.issues).not.toContain('unverified TouchStart');
  expect(report.verified.totals).toMatchObject({
    content: 1,
    sections: { plan: 1 },
  });
  expect(report.raw.totals).toMatchObject({
    content: 0,
    sections: { plan: 0 },
  });
  for (const stream of [report.verified, report.raw]) {
    expect(stream.complete).toBe(false);
    expect(stream.issues).toEqual(
      expect.arrayContaining([
        'remounted shell',
        'measurement exception',
        'unattempted visit',
      ])
    );
  }
  expect(report.visits.map((v) => v.status)).toEqual([
    'measured',
    'missing',
    'exception',
    'unattempted',
  ]);
  expect(report.lost.map((v) => v.index)).toEqual([1, 2]);
});

for (const narrow of [false, true])
  test(
    'probe requires the real sort and changed order ' +
      (narrow ? 'narrow' : 'wide'),
    async ({ page }) => {
      const root = page.locator('main');
      await page.setContent(
        '<main><button aria-label="Sort unrelated">Other</button></main>'
      );
      expect(await sortList(root, 'Tools')).toBe(false);
      await root.evaluate((el, narrow) => {
        el.innerHTML = narrow
          ? '<label part="narrow-sort"><select><option value="name">Name</option><option value="-name">Descending</option></select></label>'
          : '<table><thead><tr><th aria-sort="ascending"><button part="sort">Server</button></th></tr></thead></table>';
        el.querySelector('button')?.addEventListener('click', () =>
          el.querySelector('th')!.setAttribute('aria-sort', 'descending')
        );
      }, narrow);
      expect(await sortList(root, 'Tools')).toBe(true);
      if (narrow)
        expect(await root.locator('select').inputValue()).toBe('-name');
      else
        await expect(root.locator('th')).toHaveAttribute(
          'aria-sort',
          'descending'
        );
    }
  );

for (const frame of ['old', 'new'] as const)
  test(
    'Home checks clipped, busy and missing sections in the ' + frame + ' frame',
    async ({ page }) => {
      const home = journeys(frame)[0];
      const modern = frame === 'new';
      const markup = modern
        ? '<plan-card><section aria-label="Your plan"><span class="summary">1 verified · 0 skipped</span><a href="/console/plan">Open plan</a></section></plan-card>'
        : '<div class="slot-next"><next-steps-card><div class="next-step" data-step="step"><button class="next-step-link"><span class="next-step-label">Connect a tool</span></button></div></next-steps-card></div>';
      await page.setContent(`<console-shell><a href="#home">Home</a>
    <${home.leaf}><h1>Home</h1><div style="overflow:auto;height:80px">
    <div style="height:200px"></div><div id="pending" aria-busy="true">${markup}</div>
    </div></${home.leaf}></console-shell>`);
      const sections = {
        plan: home.sections!.plan,
        inventory: home.sections!.inventory,
      };
      await page.evaluate(observe, {
        target: await page.locator('a').first().elementHandle(),
        destination: { ...home, sections },
        keyboard: false,
      });
      await page.locator('a').first().click();
      const marks = () =>
        page.evaluate(
          () => performance.getEntriesByName('console-plan').length
        );
      await page.evaluate(() => new Promise(requestAnimationFrame));
      expect(await marks()).toBe(0);
      await page
        .locator('#pending')
        .evaluate((el) => el.removeAttribute('aria-busy'));
      await page.evaluate(() => new Promise(requestAnimationFrame));
      expect(await marks()).toBe(0);
      await presentHome(page, { ...home, sections: { plan: sections.plan } });
      await page.evaluate(finishObservation);
      expect(await marks()).toBe(1);
      expect(
        await page.evaluate(
          () => performance.getEntriesByName('console-inventory').length
        )
      ).toBe(0);
    }
  );

test('Home without a plan offers Start and next steps without a plan mark', async ({
  page,
}) => {
  const home = journeys('new')[0];
  await page.setContent(`<console-shell><a href="#home">Home</a><briefing-view>
    <h1>Home</h1><a class="start" href="/console/start">Start something new</a>
    <dashboard-view briefing steps-only><next-steps-card>Next steps</next-steps-card></dashboard-view>
    <plan-card><section aria-label="Your plan"><span class="summary">Loading</span><sl-skeleton></sl-skeleton></section></plan-card>
    </briefing-view></console-shell>`);
  await page.evaluate(observe, {
    target: await page.locator('a').first().elementHandle(),
    destination: home,
    keyboard: false,
  });
  await page.locator('a').first().click();
  await page.evaluate(() => new Promise(requestAnimationFrame));
  await page.evaluate(finishObservation);
  expect(
    await page.evaluate(
      () => performance.getEntriesByName('console-plan').length
    )
  ).toBe(0);
});

const boundaries: Boundary[] = [
  { phase: 'prime', at: 1 },
  { phase: 'back', at: 5 },
  { phase: 'intent', at: 8 },
  { phase: 'visit', at: 10 },
  { phase: 'page', at: 15 },
  { phase: 'sort', at: 20 },
];

function syntheticRead(
  name: string,
  path: string,
  at: number,
  payload: unknown = { items: [{ id: 'row' }] },
  body?: unknown,
  total?: string
) {
  const request = {
    url: () => baseURL + '/api/v1/' + path,
    method: () => (body ? 'POST' : 'GET'),
    headers: () => ({}),
    timing: () => ({ startTime: at, responseEnd: 1 }),
    postDataJSON: () => body,
  } as Request;
  return projectRead(
    journeys('new').find((j) => j.name === name)!.api!,
    request,
    undefined,
    total,
    payload,
    1
  )!;
}

test('probe partitions late prime, Back, intent and actual refresh by start', () => {
  const name = 'Grouped Flows';
  const page = syntheticRead(name, 'flows/groups?by=preset&limit=50', 2);
  const count = syntheticRead(name, 'flows/count', 3, { matched: 1 });
  const prime = [page, count, { ...count, at: 6, end: 13 }];
  const check = (reads: Read[], hit = true) =>
    auditReads(name, [...prime, ...reads], boundaries, true, hit, false);
  const visit = { ...page, at: 11, end: 13 };
  const fresh = { ...count, at: 12 };
  expect(check([{ ...visit, size: '10' }])).toEqual(
    expect.arrayContaining([
      'visit first request did not ask for 50 rows',
      'visit missing independent count',
    ])
  );
  expect(check([{ ...page, at: 8, end: 9 }, fresh])).toContain(
    'visit missing page refresh'
  );
  expect(check([{ ...page, at: 8, end: 12 }, fresh])).toEqual([]);
  expect(check([visit, fresh], false)).toContain('missing scoped cache hit');
  expect(check([visit, fresh])).toEqual([]);
  expect(check([visit, { ...fresh, scope: 'other' }])).toContain(
    'visit missing independent count'
  );
  expect(check([visit, { ...fresh, at: 16 }])).toContain(
    'visit missing independent count'
  );
  expect(
    check([visit, { ...fresh, scope: 'other' }, { ...fresh, at: 16 }])
  ).toContain('visit count predicate mismatch');
  expect(check([visit, visit, fresh])).toContain('visit broken cursor chain');
});

test('probe accepts a renewed default group window only between unfiltered visits', () => {
  const name = 'Grouped Flows';
  const windowAt = (at: number) => new Date(at - 30 * 86400000).toISOString();
  const pair = (at: number, since: string, extra = '') => {
    const params = 'stats_since=' + encodeURIComponent(since) + extra;
    return [
      syntheticRead(name, 'flows/groups?by=preset&limit=50&' + params, at),
      syntheticRead(name, 'flows/count?' + params, at + 1, { matched: 1 }),
    ];
  };
  const prime = pair(2, windowAt(1));
  const visit = pair(11, windowAt(10));
  const check = (reads: Read[]) =>
    auditReads(name, reads, boundaries, true, true, false);
  expect(check([...prime, ...visit])).toEqual([]);
  expect(check([...prime, ...pair(11, windowAt(5))])).toContain(
    'prime and visit differ'
  );
  expect(check([...prime, ...pair(11, windowAt(10 + 7 * 86400000))])).toContain(
    'prime and visit differ'
  );
  expect(
    check([...prime, ...pair(11, windowAt(10), '&search=other')])
  ).toContain('prime and visit differ');
  expect(
    check([...prime, { ...visit[0], scope: 'other' }, visit[1]])
  ).toContain('prime and visit differ');
  expect(
    check([
      ...pair(2, windowAt(1), '&status=failing'),
      ...pair(11, windowAt(10), '&status=failing'),
    ])
  ).toContain('prime and visit differ');
  expect(check([...prime, visit[0], { ...prime[1], at: 12 }])).toContain(
    'visit count predicate mismatch'
  );
  expect(check([...prime, ...visit, { ...prime[0], at: 16 }])).toContain(
    'visit page predicate changed'
  );
});

test('probe compares effective filters, POST bodies and scope without persisting values', () => {
  const name = 'Grouped Flows';
  const page = syntheticRead(
    name,
    'flows/groups?by=preset&search=alpha&status=a&status=b&limit=50',
    11
  );
  const count = (query: string) =>
    syntheticRead(name, 'flows/count?' + query, 12, { matched: 1 });
  const check = (reads: Read[]) =>
    auditReads(name, reads, boundaries, false, false, false);
  expect(check([page, count('status=b&search=alpha&status=a')])).toEqual([]);
  const mismatch = check([page, count('status=a&status=b&search=beta')]);
  expect(mismatch).toContain('visit count predicate mismatch');
  expect(JSON.stringify(mismatch)).not.toMatch(/alpha|beta|status|search/);
  const sessions = syntheticRead('Sessions', 'sessions/query', 12, undefined, {
    limit: 50,
    query: 'test',
    filters: { version: 2, state: 'live' },
  });
  const total = syntheticRead(
    'Sessions',
    'sessions/query',
    11,
    { total: 1 },
    { filters: { state: 'live', version: 2 }, query: 'test', count_only: true }
  );
  const all = syntheticRead(
    'Sessions',
    'sessions/query',
    12,
    { total: 5 },
    { filters: { version: 2 }, count_only: true }
  );
  expect(check([sessions, total])).toContain('visit missing overall count');
  expect(check([sessions, total, all])).toEqual([]);
  expect(check([sessions, { ...total, scope: 'different' }])).toContain(
    'visit count predicate mismatch'
  );
  const other = syntheticRead(
    'Sessions',
    'sessions/query',
    11,
    { total: 1 },
    { filters: { state: 'ended', version: 2 }, query: 'test', count_only: true }
  );
  expect(check([sessions, other])).toContain('visit count predicate mismatch');
  const audit = (kind: string, actor: string) =>
    syntheticRead(
      'Audit',
      'audit-logs/events/' + kind,
      12,
      kind === 'count' ? { matched: 1 } : undefined,
      { selection: { actor } }
    );
  expect(check([audit('page?limit=50', 'a'), audit('count', 'b')])).toContain(
    'visit count predicate mismatch'
  );
});

test('probe follows the offered cursor and checks every page through sort', () => {
  const name = 'Flows';
  const items = Array.from({ length: 50 }, (_, i) => ({
    id: String(i),
    name: 'row' + String(i).padStart(2, '0'),
  }));
  const first = syntheticRead(
    name,
    'flows/summary?limit=50&skip=0&sort=-last_run',
    11,
    items,
    undefined,
    '51'
  );
  const count = syntheticRead(
    name,
    'flows?limit=0',
    11,
    undefined,
    undefined,
    '51'
  );
  const next = syntheticRead(
    name,
    'flows/summary?skip=50&limit=50&sort=-last_run',
    16,
    [{ id: '50', name: 'row50' }],
    undefined,
    '51'
  );
  const check = (reads: Read[], sort?: string) =>
    auditReads(
      name,
      [first, count, ...reads],
      boundaries,
      false,
      false,
      true,
      sort
    );
  expect(check([])).toContain('visit continuation not used');
  expect(check([{ ...next, size: '10' }])).toContain(
    'visit page size is not 50'
  );
  expect(check([{ ...next, cursor: '100' }])).toContain(
    'visit broken cursor chain'
  );
  expect(check([{ ...next, filter: 'other' }])).toContain(
    'visit page predicate changed'
  );
  expect(check([next])).toEqual([]);
  const sorted = [
    next,
    { ...count, at: 21 },
    { ...first, at: 21, sort: 'flow' },
    { ...next, at: 22, sort: 'flow' },
  ];
  expect(check(sorted, 'flow')).toEqual([]);
  expect(
    check(
      sorted.filter((r) => r.size !== 'count'),
      'flow'
    )
  ).toContain('sort missing independent count');
  expect(check(sorted.slice(0, -1), 'flow')).toContain(
    'sort continuation not used'
  );
  expect(
    check(
      sorted.map((r) => (r.at === 21 ? { ...r, cursor: '50' } : r)),
      'flow'
    )
  ).toContain('sort cursor did not reset');
  expect(
    check(
      sorted.map((r) => (r.at === 22 ? { ...r, keys: ['row00'] } : r)),
      'flow'
    )
  ).toContain('wrong sorted order');
  expect(
    check(
      sorted.map((r) => (r.at === 22 ? { ...r, size: '10' } : r)),
      'flow'
    )
  ).toContain('sort page size is not 50');
  expect(
    auditReads(
      name,
      [first, next, { ...count, matched: undefined }],
      boundaries,
      false,
      false,
      true
    )
  ).toContain('visit missing independent count');
});

test('probe admits only the exact waiting aggregate and its routed breakdown', () => {
  const name = 'Approvals';
  const page = syntheticRead(
    name,
    'console/inbox?kind=approvals&state=waiting&range=30d&limit=50',
    11,
    { scope: 'a', items: [{ id: 'row' }] }
  );
  const aggregate = {
    scope: 'a',
    waiting: 5,
    mine: 0,
    by_kind: { approvals: 1 },
  };
  const count = syntheticRead(name, 'console/inbox/count', 0, aggregate);
  const check = (read: Read) =>
    auditReads(name, [page, read], boundaries, false, false, true);
  expect(check(count)).toEqual([]);
  for (const other of [
    { ...count, scope: 'b' },
    { ...count, byKind: undefined },
    syntheticRead(name, 'console/inbox/count?q=test', 0, aggregate),
  ])
    expect(check(other)).toContain('visit missing independent count');
});

test('probe observes only a scoped first-page cache hit after activation', async ({
  page,
}) => {
  const journey = journeys('new').find((j) => j.name === 'Flows')!;
  await page.setContent('<console-shell></console-shell>');
  for (const scenario of [
    'prime',
    'count',
    'cursor',
    'wrong row',
    'disposed',
    'replaced',
    'hit',
  ]) {
    await page.evaluate(() => {
      const cache = {
        scope: {},
        disposed: false,
        peek: () => ({ value: { items: [{ id: 'row' }] } }),
      };
      Object.assign(document.querySelector('console-shell')!, {
        _actionCache: cache,
      });
      performance.clearMarks();
    });
    const check = await watchCache(page, journey);
    await page.evaluate((kind) => {
      if (kind !== 'prime') performance.mark('console-input');
      const host = document.querySelector('console-shell') as Element & {
        _actionCache: { disposed: boolean; peek: (query: unknown) => unknown };
      };
      host._actionCache.peek({
        resource: kind === 'count' ? 'flows.count' : 'flows',
        cursor: kind === 'cursor' ? 'next' : null,
      });
      if (kind === 'disposed') host._actionCache.disposed = true;
      if (kind === 'replaced') host._actionCache = { ...host._actionCache };
    }, scenario);
    expect(
      await check.evaluate(
        (test, id) => test(id),
        scenario === 'wrong row' ? 'other' : 'row'
      )
    ).toBe(scenario === 'hit');
  }
});

test('probe rejects a stale or reordered visible sort window', async ({
  page,
}) => {
  const journey = journeys('new').find((j) => j.name === 'Tools')!;
  const leaf = page.locator('tools-view');
  await page.setContent(
    '<tools-view><table aria-label="Servers"><tr class="data" data-id="b" aria-rowindex="2"></tr><tr class="data" data-id="a" aria-rowindex="3"></tr></table></tools-view>'
  );
  const read = syntheticRead(
    'Tools',
    'mcp-servers/inventory?limit=50&sort=-name',
    21,
    {
      items: [
        { id: 'b', name: 'b' },
        { id: 'a', name: 'a' },
      ],
    }
  );
  expect(await renderedOrder(leaf, journey, [read])).toBe(true);
  expect(
    await renderedOrder(leaf, journey, [{ ...read, ids: ['a', 'b'] }])
  ).toBe(false);
  await leaf
    .locator('tr')
    .first()
    .evaluate((row) => row.setAttribute('aria-rowindex', '52'));
  expect(await renderedOrder(leaf, journey, [read])).toBe(false);
});

test('probe requires the full inventory and keeps simultaneous stream failures', () => {
  const sample: Sample = {
    paint: 1,
    content: 1,
    feedback: 10,
    sections: { plan: 1 },
    raw: { paint: 1, content: 1, feedback: 10, sections: { plan: 1 } },
    issues: [],
    longest: 0,
    shift: 0,
    rows: 1,
  };
  const group = (n: number) => ({
    ...visitReport(
      Array.from({ length: n }, () => ({ status: 'measured', sample })),
      'cold',
      ['plan']
    ),
    mode: 'cold' as const,
    group: 'Home',
  });
  expect(frameReport([group(1)], 1).complete).toBe(false);
  expect(frameReport([group(30), group(30)], 2).complete).toBe(false);
  const full = frameReport([group(30)], 1);
  expect(full.complete).toBe(true);
  expect(full.verified).toMatchObject({
    paint: 30,
    content: 30,
    coldFeedback: 30,
    sections: 30,
  });
  expect(full.raw).toEqual(full.verified);
  sample.raw!.feedback = sample.feedback = 50.00001;
  const failed = group(30);
  for (const stream of [failed.verified, failed.raw])
    expect(stream.issues).toContain('tap feedback missing or over 50 ms');
});

test('probe keeps only bounded read outcomes in evidence', async ({ page }) => {
  const visit = new ListVisit(page, /^flows\/groups$/);
  await page.route(baseURL + '/**', (route) =>
    route.fulfill({
      json: {
        items: [{ key: 'synthetic-key' }],
        next_cursor: 'synthetic-next',
      },
    })
  );
  await page.goto(baseURL);
  await visit.mark('page');
  await page.evaluate(() =>
    fetch(
      '/api/v1/flows/groups?search=synthetic-filter&cursor=synthetic-cursor&limit=synthetic-limit'
    ).then((r) => r.json())
  );
  await visit.settle();
  const result = visit.evidence();
  expect(result.reads).toEqual([
    {
      phase: 'page',
      size: 'other',
      continuation: true,
      more: false,
      member: false,
      shared: false,
    },
  ]);
  expect(JSON.stringify(result)).not.toContain('synthetic');
});

test('Briefing with setup and no outcome keeps Next steps separate from the plan', async ({
  browser,
}) => {
  const storageState = await signIn(browser, 'northwind-scale', 'new');
  const context = await browser.newContext({
    baseURL,
    storageState,
    viewport: { width: 1280, height: 900 },
  });
  try {
    await localOnly(context);
    const page = await context.newPage();
    // Only this untimed control uses the API shape of an editing owner who
    // has setup but no choices. Never change the comparison owner's selection.
    await page.route(baseURL + '/api/v1/console/plan', (route) =>
      route.fulfill({
        json: {
          can_edit: true,
          kind: 'none',
          outcomes: [],
          rails: [],
          team: null,
          personal: null,
        },
      })
    );
    await page.route(baseURL + '/api/v1/console/outcomes', (route) =>
      route.fulfill({
        json: {
          can_edit: true,
          landing: 'briefing',
          plan: false,
          choices: [],
          welcome_dismissed: false,
          revision: '1',
          legacy_intent: null,
        },
      })
    );
    await page.goto('/console');
    const home = page.locator('briefing-view');
    await expect(
      home
        .locator('dashboard-view[steps-only] next-steps-card .next-step-label')
        .first()
    ).toBeVisible();
    await expect(home.locator('a.start[href="/console/start"]')).toBeVisible();
    await expect(home.locator('plan-card')).toHaveCount(0);
  } finally {
    await context.close();
  }
});
