/**
 * What the Overview costs to open.
 *
 * The console's first screen had grown to roughly forty requests before it
 * showed a number, and every websocket event replayed most of them. This spec
 * is the measurement that keeps that from coming back: it counts what the page
 * asks for, how much of it is the same question twice, how much of the traffic
 * overlaps, what a burst of gateway traffic costs, and how long the main thread
 * is blocked while all of that happens.
 *
 * ---------------------------------------------------------------------------
 * HOW TO RUN
 * ---------------------------------------------------------------------------
 * Same local harness as tests/e2e/custom-agent-session.spec.ts:
 *
 *   1. Postgres.
 *   2. cd preloop/backend
 *      python -m tests.e2e_support.fake_upstream --port 8081
 *   3. MODEL_ENDPOINT_ALLOWED_CIDRS=127.0.0.0/8 INIT_TEST_DATA=true TESTING=true python -m preloop.server        # :8000
 *      MODEL_ENDPOINT_ALLOWED_CIDRS=127.0.0.0/8 PRELOOP_E2E_FAKE_UPSTREAM=http://127.0.0.1:8081/v1 \
 *        python -m tests.e2e_support.seed_gateway_model
 *   4. Give the account something to show. An empty account renders empty
 *      cards and measures nothing: loop a few hundred completions through the
 *      gateway with the `preloop-fake` alias, and run a few flows.
 *   5. cd preloop/frontend && npx playwright test --project=e2e-ci \
 *        tests/e2e/overview-perf.spec.ts
 *
 * The frontend dev server on :5173 is started by Playwright's `webServer`.
 *
 * Set PRELOOP_PERF_RUNS to change the sample size (default 3; the report in
 * factory/reports uses 5). Numbers are printed per run and as a median so a
 * regression can be read off the console output, not just the pass or fail.
 * Set PRELOOP_PERF_ENFORCE_TIMINGS=1 on a controlled benchmark host to enforce
 * the wall-clock budgets. Shared CI always enforces the request budgets.
 */

import {
  test,
  expect,
  type Page,
  type Request,
  type Response,
} from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { dismissPlanChoiceIfShown } from './login';

const IS_STAGING = process.env.PRELOOP_E2E_TARGET === 'staging';
const RUNS = Number(process.env.PRELOOP_PERF_RUNS || 3);
const GATEWAY_MODEL = process.env.PRELOOP_E2E_MODEL || 'preloop-fake';
const ENFORCE_TIMINGS = process.env.PRELOOP_PERF_ENFORCE_TIMINGS === '1';
const GUIDE_PATH = '/api/v1/guide/me';

/**
 * Budgets. These are the numbers section 4 of the Overview performance report
 * asks for; a change that crosses one of them is a product decision, not an
 * accident, so it should move this line deliberately.
 */
const BUDGET = {
  firstUsableMs: 1000,
  coldRequests: 20,
  duplicateUrls: 0,
  requestsAfterBurst: 12,
  longTaskTotalMs: 200,
};

interface Creds {
  username: string;
  password: string;
}

function resolveCreds(): Creds {
  const envUser = process.env.PRELOOP_E2E_USERNAME;
  const envPass = process.env.PRELOOP_E2E_PASSWORD;
  if (envUser && envPass) {
    return { username: envUser, password: envPass };
  }
  const credsPath = path.resolve(process.cwd(), 'tmp', 'staging-creds.json');
  if (fs.existsSync(credsPath)) {
    const raw = JSON.parse(fs.readFileSync(credsPath, 'utf-8'));
    if (raw.username && raw.password) {
      return { username: raw.username, password: raw.password };
    }
  }
  return { username: 'admin', password: 'admin' };
}

/** Log in and set up the saved guide state before measuring the Overview. */
async function prepareOverview(page: Page, creds: Creds): Promise<void> {
  await page.goto('/login');
  const username = page.locator('sl-input[name="username"]');
  const password = page.locator('sl-input[name="password"]');
  await username.waitFor({ state: 'visible' });
  await username.click();
  await page.keyboard.type(creds.username);
  await password.click();
  await page.keyboard.type(creds.password);
  await page.locator('sl-button[type="submit"]').click();
  await page.waitForURL(/\/console/, { timeout: 30_000 });
  await expect
    .poll(
      async () => page.evaluate(() => localStorage.getItem('accessToken')),
      {
        timeout: 30_000,
      }
    )
    .not.toBeNull();
  await dismissPlanChoiceIfShown(page);
  // Measure an account that has dismissed the takeover. A legacy storage key
  // would make the application migrate it with a PATCH during the cold load.
  const token = await page.evaluate(() => localStorage.getItem('accessToken'));
  const guide = await page.request.patch(GUIDE_PATH, {
    headers: { Authorization: `Bearer ${token}` },
    data: { welcome_dismissed: true, legacy_migrated: true },
  });
  expect(guide.ok(), 'could not seed the saved guide preference').toBe(true);
}

interface ApiCall {
  url: string;
  method: string;
  start: number;
  end: number;
}

interface RunResult {
  firstUsableMs: number;
  inventoryReadyMs: number;
  requests: number;
  asked: string[];
  duplicates: string[];
  guideMethods: string[];
  nonOverlappingRequests: number;
  longTaskCount: number;
  longTaskTotalMs: number;
}

/** Strip the moving parts so two asks for the same thing compare equal. */
function normalise(url: string): string {
  const parsed = new URL(url);
  const params = new URLSearchParams(parsed.search);
  // Range boundaries are computed per call and differ by milliseconds; the
  // question is still the same question.
  for (const key of ['start_date', 'end_date', '_']) {
    if (params.has(key)) {
      params.set(key, 'T');
    }
  }
  params.sort();
  return `${parsed.pathname}?${params.toString()}`;
}

/**
 * Count the longest set of non-overlapping requests for the timing report.
 * A later start can be entirely independent of an earlier response.
 */
function nonOverlappingRequests(calls: ApiCall[]): number {
  const ordered = [...calls].sort((a, b) => a.start - b.start);
  const depth: number[] = [];
  let longest = 0;
  ordered.forEach((call, index) => {
    let best = 1;
    for (let prior = 0; prior < index; prior += 1) {
      if (ordered[prior].end <= call.start) {
        best = Math.max(best, depth[prior] + 1);
      }
    }
    depth[index] = best;
    longest = Math.max(longest, best);
  });
  return longest;
}

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 0
    ? (sorted[middle - 1] + sorted[middle]) / 2
    : sorted[middle];
}

function p95(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[
    Math.min(sorted.length - 1, Math.ceil(sorted.length * 0.95) - 1)
  ];
}

/** Watch the main thread and the API traffic for one load of /console. */
async function measureLoad(page: Page, cold: boolean): Promise<RunResult> {
  const calls: ApiCall[] = [];
  const started = new Map<Request, number>();
  const onRequest = (request: Request) => {
    if (!request.url().includes('/api/v1')) return;
    started.set(request, Date.now());
  };
  const onResponse = (response: Response) => {
    const request = response.request();
    const start = started.get(request);
    if (start === undefined) return;
    calls.push({
      url: request.url(),
      method: request.method(),
      start,
      end: Date.now(),
    });
  };
  page.on('request', onRequest);
  page.on('response', onResponse);

  await page.addInitScript(() => {
    const store = window as unknown as { __longTasks: number[] };
    store.__longTasks = [];
    try {
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          store.__longTasks.push(entry.duration);
        }
      }).observe({ entryTypes: ['longtask'] });
    } catch {
      // Long tasks are not observable in this browser; the rest still runs.
    }
  });

  if (cold) {
    await page.evaluate(() => {
      sessionStorage.clear();
    });
    await page.goto('/console');
  } else {
    await page.reload();
  }

  // First usable: the gateway card left its skeleton. A brand-new account
  // has no traffic, so the Overview shows "Connect your first agent" or
  // "No traffic yet" instead of "N requests"; both are settled UI.
  const firstUsableMs = await page
    .waitForFunction(
      () => {
        const view = document
          .querySelector('lit-app')
          ?.shadowRoot?.querySelector('dashboard-view');
        const root = view?.shadowRoot;
        if (!root) return false;
        if (root.querySelector('.connect-first')) return performance.now();
        if (root.querySelector('.welcome-container')) return performance.now();
        const stats = root.querySelector('.plane-stats');
        if (!stats || stats.getAttribute('aria-busy') === 'true') return false;
        const text = stats.textContent || '';
        return /\d[\d.,KM]*\s+requests/.test(text) ||
          /No traffic yet/.test(text)
          ? performance.now()
          : false;
      },
      undefined,
      { timeout: 30_000 }
    )
    .then((handle) => handle.jsonValue() as Promise<number>);

  const inventoryReadyMs = await page
    .waitForFunction(
      () => {
        const view = document
          .querySelector('lit-app')
          ?.shadowRoot?.querySelector('dashboard-view');
        const root = view?.shadowRoot;
        if (!root) return false;
        if (root.querySelector('.welcome-container')) return performance.now();
        const card = root.querySelector('inventory-card');
        const cardRoot = card?.shadowRoot;
        if (!cardRoot) return false;
        if (cardRoot.querySelector('.empty')) return performance.now();
        const rows = cardRoot.querySelectorAll('tbody tr:not(.skeleton-row)');
        return rows.length > 0 ? performance.now() : false;
      },
      undefined,
      { timeout: 30_000 }
    )
    .then((handle) => handle.jsonValue() as Promise<number>);

  // Let the deferred pass finish before counting: a load that defers work is
  // only cheaper if the deferred work is cheaper too.
  await page.waitForTimeout(3000);

  const longTasks = await page.evaluate(
    () => (window as unknown as { __longTasks: number[] }).__longTasks || []
  );

  page.off('request', onRequest);
  page.off('response', onResponse);

  const seen = new Map<string, number>();
  for (const call of calls) {
    const key = `${call.method} ${normalise(call.url)}`;
    seen.set(key, (seen.get(key) || 0) + 1);
  }
  const duplicates = [...seen.entries()]
    .filter(([, count]) => count > 1)
    .map(([key, count]) => `${key} x${count}`);

  return {
    firstUsableMs,
    inventoryReadyMs,
    requests: calls.length,
    asked: calls.map((call) => `${call.method} ${normalise(call.url)}`).sort(),
    duplicates,
    guideMethods: calls
      .filter(({ url }) => new URL(url).pathname === GUIDE_PATH)
      .map(({ method }) => method),
    nonOverlappingRequests: nonOverlappingRequests(calls),
    longTaskCount: longTasks.length,
    longTaskTotalMs: longTasks.reduce((sum, value) => sum + value, 0),
  };
}

test.describe('Overview performance', () => {
  test.skip(IS_STAGING, 'Timings are only meaningful against the local stack.');
  test.describe.configure({ mode: 'serial' });
  test.setTimeout(240_000);

  test('opens quickly, without asking twice', async ({ page }) => {
    await prepareOverview(page, resolveCreds());

    const cold: RunResult[] = [];
    const warm: RunResult[] = [];
    for (let run = 0; run < RUNS; run += 1) {
      cold.push(await measureLoad(page, true));
      warm.push(await measureLoad(page, false));
    }

    const report = (label: string, runs: RunResult[]) => {
      const usable = runs.map((r) => r.firstUsableMs);
      const inventory = runs.map((r) => r.inventoryReadyMs);
      console.log(
        `${label}: first usable median ${Math.round(median(usable))}ms ` +
          `p95 ${Math.round(p95(usable))}ms, inventory median ` +
          `${Math.round(median(inventory))}ms, requests median ` +
          `${median(runs.map((r) => r.requests))}, longest non-overlapping series ` +
          `${Math.max(...runs.map((r) => r.nonOverlappingRequests))}, long tasks ` +
          `${Math.round(median(runs.map((r) => r.longTaskTotalMs)))}ms`
      );
      for (const run of runs) {
        if (run.duplicates.length) {
          console.log(`${label} duplicates: ${run.duplicates.join(', ')}`);
        }
        // Name what was asked, so a crossed budget can be traced from the log.
        if (run.requests > BUDGET.coldRequests) {
          console.log(`${label} over budget:\n  ${run.asked.join('\n  ')}`);
        }
      }
    };
    report('cold', cold);
    report('warm', warm);

    if (ENFORCE_TIMINGS) {
      expect(median(cold.map((r) => r.firstUsableMs))).toBeLessThan(
        BUDGET.firstUsableMs
      );
      expect(median(cold.map((r) => r.longTaskTotalMs))).toBeLessThan(
        BUDGET.longTaskTotalMs
      );
    }
    expect(median(cold.map((r) => r.requests))).toBeLessThanOrEqual(
      BUDGET.coldRequests
    );
    expect(cold.flatMap((r) => r.duplicates)).toHaveLength(
      BUDGET.duplicateUrls
    );
    expect(cold.map((r) => r.guideMethods)).toEqual(cold.map(() => ['GET']));
  });

  test('stays quiet while the gateway is busy', async ({ page, request }) => {
    let gatewayEvents = 0;
    page.on('websocket', (socket) => {
      socket.on('framereceived', ({ payload }) => {
        try {
          const message = JSON.parse(String(payload));
          if (
            message.topic === 'gateway_activity' &&
            message.type !== 'subscription_ack' &&
            message.type !== 'subscription_error'
          )
            gatewayEvents += 1;
        } catch {
          /* Non-JSON control frames do not carry activity. */
        }
      });
    });
    await prepareOverview(page, resolveCreds());
    await measureLoad(page, true);

    const burstPaths: string[] = [];
    const onRequest = (req: Request) => {
      const pathname = new URL(req.url()).pathname;
      if (!pathname.startsWith('/api/v1/')) return;
      // The safety banners poll every 15s and 30s during idle periods too.
      if (
        req.method() === 'GET' &&
        (pathname === '/api/v1/account/kill-switch/status' ||
          pathname === '/api/v1/approval-bypasses/status')
      ) {
        return;
      }
      burstPaths.push(pathname);
    };
    page.on('request', onRequest);
    const key = await page.evaluate(() => localStorage.getItem('accessToken'));
    // Twenty model calls over ten seconds: each one publishes a
    // gateway_activity event to the open page.
    for (let call = 0; call < 20; call += 1) {
      const response = await request.post('/openai/v1/chat/completions', {
        headers: { Authorization: `Bearer ${key}` },
        data: {
          model: GATEWAY_MODEL,
          messages: [{ role: 'user', content: 'perf burst' }],
        },
      });
      expect(
        response.ok(),
        'fake gateway must accept burst requests'
      ).toBeTruthy();
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    await expect
      .poll(() => gatewayEvents, {
        timeout: 5_000,
        message:
          'gateway events must reach the browser; enable the isolated realtime test lifecycle',
      })
      .toBeGreaterThan(0);
    // The refresh floor is ten seconds per topic; watch three of them.
    await page.waitForTimeout(30_000);
    page.off('request', onRequest);

    console.log(
      `burst: ${burstPaths.length} API requests over the 40s window, ${gatewayEvents} delivered gateway events`
    );
    expect(burstPaths.length, JSON.stringify(burstPaths)).toBeLessThanOrEqual(
      BUDGET.requestsAfterBurst
    );
  });
});
