/**
 * Content-Security-Policy violation sweep (#2280).
 *
 * Loads every route of the console router plus the landing page, a blog
 * post, a `/vs/` page and a `/resources/` page from a production build, under
 * the policy `CSP_MODE=enforce` sends, with analytics off and on, and fails on
 * any `securitypolicyviolation` event or CSP console error. A separate test
 * checks that the analytics script still loads and an event leaves the
 * browser under the enforced policy.
 *
 * Run: npm run test:csp (builds dist-csp-sweep, then runs this file).
 *
 * The local server supplies synthetic capabilities, identity and navigation
 * for each frame. Other API reads return empty objects, so views render
 * their empty or error states. The access token is synthetic.
 */
import { expect, test, type Page } from '@playwright/test';
import { fileURLToPath } from 'url';
import { consoleRoutes } from './console-routes';
import {
  enforcedPolicy,
  helmAnalyticsTags,
  startAnalyticsStub,
  startConsoleServer,
  type AnalyticsEvent,
  type RunningServer,
} from './csp-server';

const DIST = fileURLToPath(new URL('../../dist-csp-sweep', import.meta.url));
const ANALYTICS_DOMAIN = 'csp-sweep.example.test';

/** The four public page types; the slugs are the fixture content's. */
const PUBLIC_PAGES = [
  '/',
  '/blog/csp-sweep-post',
  '/vs/aws-agentcore',
  '/resources/csp-sweep-guide',
];

/**
 * Content routes whose page must exist: an unknown slug makes static-view
 * fetch the SPA shell as its "content" and render the app inside itself,
 * which is a separate bug, not a CSP one.
 */
const ROUTE_URLS: Record<string, string> = {
  '/vs/:slug': '/vs/aws-agentcore',
  '/blog/:slug': '/blog/csp-sweep-post',
};

const CAPABILITIES = [
  'fleet_coverage',
  'multi_account',
  'account_hierarchy',
  'resource_sharing',
  'resource_access',
  'abac_rules',
  'chat_connections',
  'cloud_support',
  'anthropic_inference_hooks',
  'governance_review',
  'weekly_work_value',
  'runner_sharing',
];

function sweepApi(modern: boolean): (pathname: string) => unknown {
  const scope = 'csp-sweep';
  return (pathname) => {
    switch (pathname) {
      case '/api/v1/features':
        return {
          edition: 'oss',
          features: {
            registration: true,
            ...Object.fromEntries(CAPABILITIES.map((name) => [name, true])),
          },
        };
      case '/api/v1/auth/users/me':
        return { id: 'user', account_id: 'account', permissions: null };
      case '/api/v1/console/me':
        return {
          scope,
          revision: '1',
          impersonating: false,
          new_console: modern,
          // Every visit is already saved, so no page needs to update the fixture.
          revealed: [
            'agents',
            'people',
            'devices',
            'tools',
            'models',
            'rules',
            'flows',
            'runs',
            'sessions',
            'spend',
            'reports',
          ],
          show_everything: true,
          sections: {},
          home_tab: null,
        };
      case '/api/v1/console/navigation':
        return {
          scope,
          permission_revision: '1',
          exists: {},
          sections: [],
          children: {
            home: ['briefing'],
            inbox: ['attention', 'approvals'],
            agents: ['agents'],
            people: ['members', 'teams', 'invitations', 'grants'],
            devices: ['devices'],
            tools: ['tools'],
            models: ['models'],
            rules: ['rules'],
            flows: ['flows', 'runners', 'trackers'],
            runs: ['runs'],
            sessions: ['sessions'],
            audit: ['events', 'records', 'artifacts'],
            spend: ['spend'],
            reports: ['delivery', 'weekly', 'compliance'],
            settings: ['account', 'personal'],
            invite: ['invite'],
            emergency: ['emergency'],
          },
        };
      default:
        return {};
    }
  };
}

interface Violation {
  url: string;
  detail: string;
}

async function preparePage(page: Page): Promise<Violation[]> {
  const violations: Violation[] = [];
  await page.addInitScript(() => {
    localStorage.setItem('accessToken', 'csp-sweep-synthetic-token');
    localStorage.setItem('dashboard_welcome_dismissed', 'true');
    const store: string[] = [];
    (window as unknown as { __cspViolations: string[] }).__cspViolations =
      store;
    document.addEventListener('securitypolicyviolation', (event) => {
      store.push(
        `${event.effectiveDirective} blocked ${event.blockedURI || '(inline)'} at ${event.sourceFile}:${event.lineNumber}`
      );
    });
  });
  page.on('console', (message) => {
    const text = message.text();
    if (process.env.CSP_SWEEP_DEBUG) process.stdout.write(`[page] ${text}\n`);
    if (/Content[- ]Security[- ]Policy/i.test(text)) {
      violations.push({ url: page.url(), detail: `console: ${text}` });
    }
  });
  return violations;
}

async function visit(
  page: Page,
  origin: string,
  url: string,
  violations: Violation[]
): Promise<string> {
  if (process.env.CSP_SWEEP_DEBUG) process.stdout.write(`[visit] ${url}\n`);
  await page.goto(`${origin}${url}`, { waitUntil: 'load' });
  await page.waitForFunction(() => Boolean(customElements.get('lit-app')));
  // Lazy route chunks, Shoelace components and icons load after `load`.
  await page.waitForLoadState('networkidle', { timeout: 10_000 });
  await page.waitForTimeout(300);
  const recorded = await page.evaluate(
    () =>
      (window as unknown as { __cspViolations?: string[] }).__cspViolations ??
      []
  );
  for (const detail of recorded) violations.push({ url, detail });
  return new URL(page.url()).pathname;
}

// Keep the full idle and late-violation window for every document. Overlap
// those waits on separate pages, never two navigations on the same page.
async function sweep(
  pages: Page[],
  origin: string,
  urls: string[],
  modern: boolean
): Promise<Violation[]> {
  const remaining = urls.values();
  const results = await Promise.all(
    pages.map(async (page) => {
      const violations = await preparePage(page);
      for (const url of remaining) {
        const landed = await visit(page, origin, url, violations);
        if (url.startsWith('/console')) {
          expect(landed, url).not.toMatch(/^\/login/);
          const frame = modern
            ? 'console-navigation [data-entry="home"]'
            : '#console-nav';
          expect(
            await page.locator('console-shell ' + frame).isVisible(),
            url
          ).toBe(true);
        }
      }
      return violations;
    })
  );
  return results.flat();
}

function scriptSources(policy: string): string[] {
  const directive = policy
    .split(';')
    .map((part) => part.trim().split(/\s+/))
    .find((parts) => parts[0] === 'script-src');
  if (!directive) throw new Error(`no script-src in ${policy}`);
  return directive.slice(1);
}

const routes = consoleRoutes();

test('the route table reader finds the console router', () => {
  // protects=the sweep's coverage claim; fails_when=the reader silently
  // finds a fraction of the routes after a refactor of lit-app.ts;
  // no_claim=that every route is listed (spot checks only).
  const patterns = routes.map((route) => route.pattern);
  expect(patterns.length).toBeGreaterThanOrEqual(164);
  for (const expected of [
    '/login',
    '/console',
    '/console/agents/:agentId',
    '/console/agents/connections',
    '/console/flows/trackers/:trackerId',
    '/console/settings/api-keys',
    '/console/approval/:requestId',
    '/console/settings/subaccounts',
    '/console/settings/account/subaccounts',
    '/console/agents/connections/ci',
    '/console/inbox/approvals',
    '/console/runtime-sessions/:sessionId',
    '/console/sessions/:sessionId',
    '/console/sessions/worker-results',
    '/console/reports/weekly-review/findings/:findingId',
    '/console/reports/delivery/:reportId',
  ]) {
    expect(patterns).toContain(expected);
  }
});

test('overlaps route waits, reuses static chunks and catches late violations on each page', async ({
  context,
}) => {
  const site = await startConsoleServer({
    dist: DIST,
    policy: enforcedPolicy(),
    api: sweepApi(false),
  });
  try {
    const pages = await Promise.all([context.newPage(), context.newPage()]);
    const loads: Page[] = [];
    for (const page of pages) {
      page.on('load', () => loads.push(page));
      // Trigger a real policy event after network idle, during the grace period.
      await page.addInitScript(() => {
        window.addEventListener('load', () => {
          setTimeout(() => {
            const script = document.createElement('script');
            script.textContent = 'void 0';
            document.head.append(script);
          }, 600);
        });
      });
    }
    const urls = ['/login', '/register', '/forgot-password', '/reset-password'];
    const violations = await sweep(pages, site.origin, urls, false);
    expect(
      violations
        .filter((v) => v.detail.startsWith('script-src'))
        .map((v) => v.url)
        .sort()
    ).toEqual([...urls].sort());
    expect(violations.some((v) => v.detail.startsWith('console:'))).toBe(true);
    // Each page started before either was reused.
    expect(loads).toHaveLength(urls.length);
    expect(loads[0]).not.toBe(loads[1]);
    for (const page of pages) {
      const reused = await page.evaluate(() => {
        const entries = performance.getEntriesByType(
          'resource'
        ) as PerformanceResourceTiming[];
        return entries.some(
          (entry) =>
            entry.name.includes('/assets/') &&
            entry.name.endsWith('.js') &&
            entry.transferSize === 0 &&
            entry.decodedBodySize > 0
        );
      });
      expect(reused).toBe(true);
    }
  } finally {
    await site.close();
  }
});

for (const modern of [false, true])
  for (const analytics of [false, true]) {
    test(`zero CSP violations on every route, ${modern ? 'new' : 'old'} frame, analytics ${analytics ? 'on' : 'off'}`, async ({
      context,
    }) => {
      // protects=acceptance criterion 3 of #2280: the enforced policy blocks
      // nothing the console, landing, blog, /vs/ and /resources/ pages need;
      // fails_when=any route raises a securitypolicyviolation event or a CSP
      // console error, or a console route bounces to /login (the sweep would
      // then not have rendered it); no_claim=views with real data (the API is
      // mocked with empty objects), interactions after load (no clicks, so the
      // video embed iframe and form posts are not exercised), the API's own
      // HTML pages, browsers other than Chromium, and nginx itself (the policy
      // string is read from the nginx template and served by a Node server).
      test.setTimeout(4 * 60 * 1000);
      const servers: RunningServer[] = [];
      try {
        let policy = enforcedPolicy();
        let analyticsTags: string | undefined;
        if (analytics) {
          const stub = await startAnalyticsStub();
          servers.push(stub);
          policy = enforcedPolicy([stub.origin], [stub.origin]);
          analyticsTags = helmAnalyticsTags(
            ANALYTICS_DOMAIN,
            `${stub.origin}/js/script.js`
          );
        }
        const scriptSrc = scriptSources(policy);
        expect(scriptSrc).not.toContain("'unsafe-inline'");
        expect(scriptSrc.filter((source) => /^[a-z]+:$/.test(source))).toEqual(
          []
        );
        const site = await startConsoleServer({
          dist: DIST,
          policy,
          analyticsTags,
          api: sweepApi(modern),
        });
        servers.push(site);

        const urls = [
          ...PUBLIC_PAGES,
          ...routes.map((route) => ROUTE_URLS[route.pattern] ?? route.url),
          '/console/sessions?view=continue',
          '/console/sessions?view=all',
        ];
        const pages = await Promise.all(
          Array.from({ length: 4 }, () => context.newPage())
        );
        const violations = await sweep(pages, site.origin, urls, modern);
        expect(
          violations.map((v) => `${v.url}: ${v.detail}`),
          `CSP violations across ${urls.length} URLs`
        ).toEqual([]);
      } finally {
        for (const server of servers.reverse()) await server.close();
      }
    });
  }

test('analytics script loads and an event leaves the browser under enforce', async ({
  page,
}) => {
  // protects=acceptance criterion 4 of #2280: with analytics on, the tracker
  // script runs under the enforced policy and its requests reach the
  // analytics origin, including events queued before it loaded;
  // fails_when=the queue stub or tracker is blocked, or no event request
  // arrives; no_claim=the real analytics platform (a local stub tracker on
  // another origin stands in) and Helm's derivation of the origin from
  // analytics.scriptUrl (backend Helm tests cover that).
  const stub = await startAnalyticsStub();
  const servers: RunningServer[] = [stub];
  try {
    const site = await startConsoleServer({
      dist: DIST,
      policy: enforcedPolicy([stub.origin], [stub.origin]),
      api: sweepApi(false),
      analyticsTags: helmAnalyticsTags(
        ANALYTICS_DOMAIN,
        `${stub.origin}/js/script.js`
      ),
    });
    servers.push(site);
    const violations = await preparePage(page);
    await page.addInitScript(() => {
      // A custom event fired before the tracker loads: analytics-queue.js
      // must queue it and the tracker must replay it.
      document.addEventListener('DOMContentLoaded', () => {
        (window as unknown as { plausible: (name: string) => void }).plausible(
          'csp-sweep-queued'
        );
      });
    });
    await visit(page, site.origin, '/login', violations);
    const names = (events: AnalyticsEvent[]) => events.map((e) => e.name);
    await expect.poll(() => names(stub.events)).toContain('pageview');
    await expect.poll(() => names(stub.events)).toContain('csp-sweep-queued');
    expect(stub.events.every((e) => e.domain === ANALYTICS_DOMAIN)).toBe(true);
    expect(violations).toEqual([]);
  } finally {
    for (const server of servers.reverse()) await server.close();
  }
});
