/** Opt-in production-build benchmark. Run with playwright.console-timing.config.ts. */
import {
  expect,
  test,
  type Browser,
  type Page,
  type Locator,
  type TestInfo,
} from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { writeFile } from 'node:fs/promises';
import { arch, cpus, totalmem } from 'node:os';
import {
  assess,
  readSize,
  observe,
  presentation,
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
        ? 'article[data-id] .title,.gateway-card .header-action-link,.welcome-content a'
        : '.attention-chip-link,.gateway-card .header-action-link,.welcome-content a',
      sections: {
        attention: modern ? 'article[data-id] .title' : '.attention-chip-link',
        usage: '.slot-usage > *',
        plan: modern
          ? 'plan-card a, outcome-rail a, a.start, member-home a, .slot-next > *'
          : '.slot-next > *',
        inventory: '.slot-inventory > *',
        gateway: '.slot-gateway .header-action-link',
        activity: '.slot-fleet > *',
        delivery: '.slot-delivery > *',
        compliance: '.slot-compliance > *',
      },
    },
    {
      name: 'Inbox',
      source: modern ? undefined : '/',
      link: modern ? 'a[href="/console/inbox"]' : '.attention-strip-all',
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
    {
      name: 'Flow detail',
      source: '/flows',
      link:
        '.flow-identity .row-link,.flow-title a,' +
        'tr.data[data-id] td.name a',
      leaf: 'flow-view',
      useful: '.flow-summary-strip,.detail-grid,.execution-row',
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
      source: '/runtime-sessions',
      link: modern ? 'session-table .subject' : '.session-select',
      leaf: 'runtime-sessions-view',
      useful: '.session-heading .session-id,.session-facts',
      inline: true,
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

async function control(page: Page, journey: Journey): Promise<Locator> {
  let links = page.locator(journey.link);
  if (
    !journey.source &&
    !(await links
      .first()
      .evaluate(
        (el) => el.getClientRects().length > 0 && !el.closest('[inert]'),
        undefined,
        { timeout: 1000 }
      )
      .catch(() => false))
  ) {
    const group = page
      .locator('console-runs-page .group button.toggle')
      .first();
    await group.waitFor();
    if ((await group.getAttribute('aria-expanded')) === 'false')
      await group.click();
  }
  if (!journey.source) {
    // The phone has a bottom bar and a separate drawer. On larger screens
    // wait for the real sidebar before deciding whether a group needs opening.
    const menu = page.getByRole('button', {
      name: /^(Menu|Show navigation|Open navigation)$/i,
    });
    const nested = journey.link.includes('/inbox/approvals');
    const expand = page.getByRole('button', {
      name: 'More Inbox pages',
      exact: true,
    });
    const navigation = nested ? expand : links;
    const visible = navigation.filter({ visible: true });
    await visible
      .first()
      .waitFor({ timeout: 1000 })
      .catch(() => {});
    if (!(await visible.count())) {
      await menu.filter({ visible: true }).first().click();
      const drawer = page.locator('[data-console-panel]');
      if (await drawer.count()) links = drawer.locator(journey.link);
    }
    if (nested && !(await links.filter({ visible: true }).count())) {
      const button = expand.filter({ visible: true }).first();
      await button.waitFor();
      if ((await button.getAttribute('aria-expanded')) === 'false')
        await button.click();
    }
  }
  const summary = links
    .first()
    .locator('xpath=ancestor::details[not(@open)]/summary');
  if (await summary.count()) await summary.click();
  const link = links.filter({ visible: true }).first();
  await link.scrollIntoViewIfNeeded();
  return link;
}

async function prime(page: Page, journey: Journey) {
  const link = await control(page, journey);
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

async function measure(
  page: Page,
  journey: Journey,
  mode: Mode,
  ticks: Tick[]
): Promise<Sample> {
  await page.goto('/console' + (journey.source ?? '/settings/profile'));
  await page.locator('console-shell').waitFor();
  if (journey.name === 'Tool detail')
    await page
      .locator('.server-link,table[aria-label="Servers"] .name a')
      .first()
      .tap();
  const reads: { at: number; size: string }[] = [];
  const started = Date.now();
  page.on('response', (response) => {
    const at = response.request().timing().startTime;
    if (at < started) return;
    const url = new URL(response.url());
    const resource = url.pathname
      .replace(/^\/api\/v1\//, '')
      .replace(/\/$/, '');
    if (
      resource === 'sessions/query' &&
      journey.api?.test(resource) &&
      response.ok() &&
      response.request().method() === 'POST'
    ) {
      // Record only page size and count intent. Never retain search words.
      const { limit, count_only } = response.request().postDataJSON();
      reads.push({ at, size: count_only ? 'count' : String(limit) });
      return;
    }
    if (
      resource === 'mcp-servers/inventory' &&
      journey.api?.test(resource) &&
      response.ok() &&
      url.searchParams.get('count') === 'true'
    ) {
      reads.push({ at, size: 'count' });
      return;
    }
    const scopedRead =
      /^(audit-logs\/events|artifacts\/records)\/(page|count)$/.test(
        resource
      ) && response.request().method() === 'POST';
    if (
      !journey.api ||
      !response.ok() ||
      (!scopedRead && response.request().method() !== 'GET')
    )
      return;
    if (
      journey.api.test(scopedRead ? resource.replace(/\/page$/, '') : resource)
    )
      reads.push({
        at,
        size: readSize(resource, url, response.headers()['x-total-count']),
      });
    if (
      journey.api.test(resource.replace(/\/counts?$/, '')) &&
      /\/counts?$/.test(resource)
    )
      reads.push({ at, size: 'count' });
  });
  if (mode !== 'cold') await prime(page, journey);
  const link = await control(page, journey);
  if (mode === 'pointer') await link.hover();
  if (mode === 'focus') await link.focus();
  if (mode !== 'cold') await page.waitForTimeout(250);
  const client = await page.context().newCDPSession(page);
  client.on('Tracing.dataCollected', ({ value }) => {
    for (const { name, ts, pid, ph, id2 } of value) {
      if (
        /^console-(input|paint|feedback|content|plan|attention|usage|inventory|gateway|activity|delivery|compliance)$/.test(
          name
        ) ||
        name === 'AnimationFrame::Render' ||
        name === 'AnimationFrame::Presentation'
      )
        ticks.push({
          name,
          ts: Number(ts),
          pid: Number(pid),
          ph,
          id: (id2 as unknown as { local?: string })?.local,
        });
    }
  });
  await client.send('Tracing.start', {
    categories:
      'blink.user_timing,devtools.timeline,disabled-by-default-devtools.timeline.frame',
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
      .waitForFunction(() => window.consoleObservation.ready, null, {
        timeout: 5000,
      })
      .catch(() => {});
    await page.waitForTimeout(300);
    const issues: string[] = [];
    if (api) {
      const sizes = reads.sort((a, b) => a.at - b.at).map((read) => read.size);
      if (sizes.find((x) => x !== 'count') !== '50')
        issues.push('first request did not ask for 50 rows');
      if (!sizes.includes('count')) issues.push('missing independent count');
    }
    if (
      journey.list &&
      (await page.evaluate(() => window.consoleObservation.ready))
    )
      await exercise(page, journey);
    const state = await page.evaluate(() => {
      window.finishConsoleObservation();
      return window.consoleObservation;
    });
    const done = new Promise<void>((resolve) =>
      client.once('Tracing.tracingComplete', () => resolve())
    );
    await client.send('Tracing.end');
    await done;
    const time = (name: string) =>
      presentation(ticks, 'console-' + name, state.delay);
    const sections: Record<string, number> = {};
    for (const name of Object.keys(journey.sections ?? {})) {
      const shown = time(name);
      if (shown !== undefined) sections[name] = shown;
      else if (ticks.some((t) => t.name === 'console-' + name))
        issues.push('missing presentation for ' + name);
    }
    return {
      paint: time('paint'),
      content: time('content'),
      feedback: time('feedback'),
      sections,
      issues: issues.concat(state.issues),
      longest: state.longest,
      shift: state.shift,
      rows: state.rows,
    };
  } finally {
    await client.detach();
  }
}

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
    const target = await list.evaluate(
      (el) =>
        (el as import('../src/components/session-table').SessionTable)
          .rows[2495].id
    );
    const link = list.locator(`tr[data-id="${target}"] .subject`);
    await link.focus();
    await expect(link).toBeFocused();
    const href = await link.getAttribute('href');
    const offset = await body.evaluate((el) => el.scrollTop);
    await page.keyboard.press('Enter');
    await expect(page).toHaveURL(new URL(href!, baseURL).href);
    await expect(
      page.locator('session-case-view session-live-transcript')
    ).toBeVisible();
    await page.goBack();
    await expect(list.locator('.subject:focus')).toHaveAttribute('href', href!);
    expect(await body.evaluate((el) => el.scrollTop)).toBeCloseTo(offset, 0);
  } finally {
    await context.close();
  }
});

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
                  samples.push(
                    await measure(await context.newPage(), journey, mode, ticks)
                  );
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
              const result = assess(samples, repetitions, mode);
              const report = { ...metadata, ...result, samples };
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
