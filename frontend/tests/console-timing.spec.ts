/** Opt-in production-build benchmark. Run with playwright.console-timing.config.ts. */
import {
  expect,
  test,
  type Browser,
  type CDPSession,
  type Page,
  type Response,
  type Locator,
  type TestInfo,
} from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { writeFile } from 'node:fs/promises';
import { arch, cpus, totalmem } from 'node:os';
import {
  assessTimings,
  readSize,
  observe,
  measureFrames,
  projectTrace,
  type Destination,
  type Mode,
  type Sample,
  type Tick,
} from '../src/console-timing';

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
      sections: {
        attention: modern ? 'article[data-id] .title' : '.attention-chip-link',
        usage: modern
          ? '[data-section="usage"] .head .figure'
          : '.slot-usage > *',
        plan: modern
          ? 'section[aria-label="Your plan"], a.start[href="/console/plan"], .slot-next > *'
          : '.slot-next > *',
        inventory: modern
          ? '[data-section="inventory"] .head .figure'
          : '.slot-inventory > *',
        gateway: modern
          ? '[data-section="gateway"] .head .figure'
          : '.slot-gateway .header-action-link',
        activity: modern
          ? '[data-section="activity"] .head .figure'
          : '.slot-fleet > *',
        delivery: modern
          ? '[data-section="delivery"] .head .figure, [data-section="delivery"] .manage a'
          : '.slot-delivery > *',
        compliance: modern
          ? '[data-section="compliance"] .head .figure'
          : '.slot-compliance > *',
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
            list: '.group[data-anchor]',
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
        ? '.group[data-anchor]'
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

async function signIn(browser: Browser, username: string, frame: Frame) {
  const context = await browser.newContext({ baseURL });
  try {
    await localOnly(context);
    const response = await context.request.post('/api/v1/auth/token/json', {
      maxRedirects: 0,
      data: { username, password: 'synthetic-console-scale-password' },
    });
    if (!response.ok())
      throw Error('Seeded login failed: ' + response.status());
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
        change.click(),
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
  frame: Frame
): Promise<void> {
  const link = await control(page, journey, frame);
  await link.tap();
  await page.locator(journey.leaf).locator(journey.useful).first().waitFor();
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

async function exercise(page: Page, journey: Journey) {
  const leaf = page.locator(journey.leaf);
  const rows = leaf.locator(journey.list!);
  await rows.last().scrollIntoViewIfNeeded();
  const next = leaf
    .locator('table-pagination .next,button,sl-button')
    .filter({ hasText: /^(Next|Load more|Show 50 more|Show more groups)/i })
    .or(leaf.locator('table-pagination .next'))
    .filter({ visible: true })
    .first();
  if ((await next.isVisible()) && (await next.isEnabled())) {
    await next.click();
    await page.waitForTimeout(300);
  }
  const sort = leaf
    .locator('th .sort-button,th.sortable,button[aria-label^="Sort"]')
    .filter({ visible: true })
    .first();
  if (await sort.isVisible()) await sort.click();
  await page.mouse.wheel(0, 600);
  await page.waitForTimeout(300);
  await page.evaluate(() => (window.consoleObservation.returning = true));
  await page.goBack();
  await page.waitForTimeout(300);
}

/** Only successful reads of the measured list contribute paging metadata. */
function listRead(
  api: RegExp,
  response: Response,
  started = 0,
  server?: string | null
): string | undefined {
  if (!response.ok()) return;
  const url = new URL(response.url());
  if (!url.pathname.startsWith('/api/v1/')) return;
  const resource = url.pathname.slice('/api/v1/'.length).replace(/\/$/, '');
  const request = response.request();
  // This page's frame can already have an unfiltered count in flight when
  // the observer attaches. Inbox and Approvals share that exact GET.
  if (
    request.timing().startTime < started &&
    !(
      request.method() === 'GET' &&
      response.url() === baseURL + '/api/v1/console/inbox/count' &&
      api.test('console/inbox')
    )
  )
    return;
  if (
    request.method() === 'POST' &&
    resource === 'sessions/query' &&
    api.test(resource)
  ) {
    // Keep only count intent and page size, never the query or filters.
    const { limit, count_only } = request.postDataJSON();
    return count_only === true ? 'count' : String(limit);
  }
  if (
    request.method() === 'POST' &&
    /^(audit-logs\/events|artifacts\/records)\/(page|count)$/.test(resource) &&
    api.test(resource.replace(/\/(page|count)$/, ''))
  )
    return resource.endsWith('/count')
      ? 'count'
      : readSize(resource, url, response.headers()['x-total-count']);
  if (request.method() !== 'GET') return;
  if (resource === 'mcp-servers/inventory' && api.test(resource)) {
    const params = url.searchParams;
    if (server !== undefined) {
      // The server detail also reads the server itself in parallel. Only
      // its unfiltered tools directory may supply this page and count.
      if (
        !server ||
        params.get('server_id') !== server ||
        params.getAll('server_id').length !== 1 ||
        params.get('tools') !== 'true' ||
        params.getAll('tools').length !== 1 ||
        [...params.keys()].some(
          (key) =>
            ![
              'server_id',
              'tools',
              'sort',
              'limit',
              'cursor',
              'count',
            ].includes(key)
        )
      )
        return;
    } else if (params.has('server_id') || params.get('tools') === 'true')
      return;
    if (params.get('count') === 'true') return 'count';
  } else if (server !== undefined) return;
  // A large account can request a flat page while the default is being
  // resolved. Only the grouped endpoint and its own count prove this view.
  if (resource === 'flows/count')
    return api.test('flows/groups') ? 'count' : undefined;
  if (
    /\/counts?$/.test(resource) &&
    api.test(resource.replace(/\/counts?$/, ''))
  )
    return 'count';
  if (!api.test(resource)) return;
  const size = readSize(resource, url, response.headers()['x-total-count']);
  // A zero-row response with a missing total is neither a page nor a count.
  if (/^flows(\/summary)?$/.test(resource) && size === '0') return;
  return size;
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
  const reads: { at: number; size: string }[] = [];
  let server: string | null | undefined = journey.serverTools
    ? null
    : undefined;
  let started = Date.now();
  page.on('response', (response) => {
    const at = response.request().timing().startTime;
    if (!journey.api) return;
    const size = listRead(journey.api, response, started, server);
    if (size !== undefined) reads.push({ at, size });
  });
  if (mode !== 'cold') await prime(page, journey, frame);
  const link = await control(page, journey, frame);
  if (journey.serverTools) {
    // Match the exact activated anchor. Never persist its ID or query.
    server = new URL(
      (await link.getAttribute('href')) ?? '',
      baseURL
    ).searchParams.get('server');
    started = Date.now();
  }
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
    if (api) {
      if (
        journey.serverTools &&
        (!server || new URL(page.url()).searchParams.get('server') !== server)
      )
        issues.push('missing selected server');
      const sizes = reads.sort((a, b) => a.at - b.at).map((read) => read.size);
      if (sizes.find((x) => x !== 'count') !== '50')
        issues.push('first request did not ask for 50 rows');
      if (!sizes.includes('count')) issues.push('missing independent count');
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
      await exercise(page, journey);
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
    return sample;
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
    destination: { leaf: home.leaf, useful: home.useful, sections },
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
      '<section aria-label="Your plan"><a href="/console/plan">Open plan</a></section>';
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
      let state = await signIn(browser, 'northwind-scale', frame);
      let signedIn = Date.now();
      let groups = 0;
      for (const width of widths)
        for (const journey of journeys(frame))
          for (const mode of ['cold', 'pointer', 'focus'] as const) {
            const group = `${width} ${journey.name} ${mode}`;
            if (!match.test(group)) continue;
            groups++;
            await test.step(group, async () => {
              const prefix = group.replaceAll(' ', '-');
              if (Date.now() - signedIn > 10 * 60_000) {
                state = await signIn(browser, 'northwind-scale', frame);
                signedIn = Date.now();
              }
              const samples: Sample[] = [];
              const lost: { index: number; issues: string[] }[] = [];
              const traces: Tick[][] = [];
              const metadata = {
                frame,
                width,
                route: journey.name,
                mode,
                seed: process.env.CONSOLE_SEED ?? '3238',
                revision: execFileSync('git', ['rev-parse', 'HEAD'], {
                  encoding: 'utf8',
                }).trim(),
                hardware: [arch(), cpus()[0].model, cpus().length, totalmem()],
                browser: browser.version(),
              };
              for (let i = 0; i < repetitions; i++) {
                const context = await browser.newContext({
                  baseURL,
                  storageState: state,
                  viewport: { width, height: width === 390 ? 844 : 900 },
                  hasTouch: true,
                  reducedMotion: mode === 'focus' ? 'reduce' : 'no-preference',
                });
                const ticks: Tick[] = [];
                traces.push(ticks);
                try {
                  await localOnly(context);
                  const sample = await measure(
                    await context.newPage(),
                    frame,
                    journey,
                    mode,
                    ticks
                  );
                  if ('sections' in sample) samples.push(sample);
                  else lost.push({ index: i, issues: sample.issues });
                } catch (error) {
                  console.log(
                    'Missing sample',
                    i,
                    error instanceof Error
                      ? error.message.split(':')[0].slice(0, 50)
                      : 'unknown'
                  );
                  break;
                } finally {
                  await context.close();
                }
              }
              const result = assessTimings(samples, repetitions, mode);
              for (const { issues } of lost)
                for (const issue of issues)
                  if (!result.issues.includes(issue)) result.issues.push(issue);
              const report = { ...metadata, ...result, samples, lost };
              await writeFile(
                info.outputPath(prefix + '-timings.json'),
                JSON.stringify(report)
              );
              if (
                result.issues.length ||
                process.env.CONSOLE_KEEP_FRAMES === '1'
              )
                await writeFile(
                  info.outputPath(prefix + '-frames.json'),
                  JSON.stringify(traces)
                );
              console.log(
                JSON.stringify({
                  ...metadata,
                  ...result,
                  measured: samples.length,
                })
              );
              if (result.issues.length)
                failures.push(group + ' — ' + result.issues.join(', '));
            });
          }
      expect(groups, 'no matching groups').toBeGreaterThan(0);
      expect(failures).toEqual([]);
    });
  });
