import { expect, test, type Page } from '@playwright/test';

const flow = '00000000-0000-4000-8000-000000000001';
const run = '00000000-0000-4000-8000-000000000002';

test.beforeEach(({}, info) => {
  test.skip(info.project.name !== 'e2e-ci', 'Local console only');
});

const fallback = ['404', '503', 'missing'] as const;
const choices = ['off', 'unset', 'on', ...fallback] as const;
type Choice = (typeof choices)[number];

async function open(
  page: Page,
  target: 'draft' | 'run',
  choice: Choice = 'on'
): Promise<void> {
  await page.addInitScript(
    ({ flow, run, choice }) => {
      localStorage.setItem('accessToken', 'inert');
      localStorage.setItem('preloop:disableTelemetry', 'true');
      // No live transport or actions in this fixture.
      window.WebSocket = class extends EventTarget {
        readyState = 0;
        close(): void {}
        send(): never {
          throw Error('Read-only test');
        }
      } as unknown as typeof WebSocket;
      const original = window.fetch;
      let profiles = 0;
      let details = 0;
      let drafts = 0;
      window.fetch = async (input, init) => {
        const url = new URL(
          input instanceof Request ? input.url : String(input),
          location.href
        );
        const state = document.documentElement.dataset;
        if (url.origin !== location.origin && url.protocol !== 'data:')
          throw Error('Unexpected origin');
        if (!url.pathname.startsWith('/api/v1/')) return original(input, init);
        const method =
          init?.method ?? (input instanceof Request ? input.method : 'GET');
        // Choosing a schedule asks for its next run times. That is a dry run
        // which stores nothing; it uses POST only to carry the draft.
        if (
          method === 'POST' &&
          url.pathname === '/api/v1/flows/schedule/preview'
        )
          return Response.json({
            type: 'interval',
            description: 'Every hour',
            timezone: 'UTC',
            next_run_times: [],
          });
        if (method !== 'GET') {
          state.writeAttempted = `${method} ${url.pathname}`;
          throw Error('Read-only test');
        }
        const path = url.pathname.slice(7).replace(/\/$/, '');
        const spend = profiles < 2 || state.result === 'edit-only';
        const scope = 'example';
        if (path === '/auth/users/me') {
          const read = ++profiles;
          state.profiles = String(read);
          // Hold startup and the navigation recheck independently. A later
          // refresh can finish while the superseded GET is still pending.
          if (read !== 2)
            await new Promise<void>((resolve) =>
              window.addEventListener('reply-' + read, () => resolve(), {
                once: true,
              })
            );
          if (state.result === 'failed')
            return Response.json({}, { status: 503 });
          return Response.json({
            id: 'member',
            account_id: 'account',
            team_ids: [],
            permissions: [
              ...(state.result === 'denied' ? [] : ['view_flows']),
              ...(state.result ? [] : ['edit_flows']),
              ...(read === 1 || state.result === 'edit-only'
                ? ['view_cost']
                : []),
            ],
          });
        }
        if (path === '/features')
          return Response.json({ features: {}, edition: 'oss' });
        if (path === '/console/me') {
          if (choice === '404' || choice === '503')
            return Response.json({}, { status: Number(choice) });
          return Response.json({
            scope,
            revision: '1',
            ...(choice === 'missing'
              ? {}
              : { new_console: choice === 'unset' ? null : choice === 'on' }),
            revealed: ['flows', 'runs', 'spend'],
            show_everything: false,
            sections: {},
          });
        }
        if (path === '/console/navigation')
          return Response.json({
            scope,
            permission_revision: spend ? '1' : '2',
            children: {
              flows: ['flows'],
              runs: ['runs'],
              ...(spend ? { spend: ['spend'] } : {}),
            },
            exists: {},
            sections: [],
          });
        if (path === '/account/details')
          return Response.json({ id: 'account' });
        if (path === '/flows/' + flow) {
          state.flows = String(++drafts);
          return Response.json({
            id: flow,
            account_id: 'account',
            name: 'Sample flow',
            revision: 7,
            agent_type: 'codex',
            is_enabled: true,
            trigger_event_source: 'webhook',
            trigger_event_types: [],
            allowed_mcp_servers: [],
            allowed_mcp_tools: [],
          });
        }
        const execution = {
          id: run,
          flow_id: flow,
          status: 'ERROR',
          start_time: '2026-01-01T00:00:00Z',
          end_time: '2026-01-01T00:00:01Z',
        };
        const base = '/flows/executions/' + run;
        if (path === base) {
          state.details = String(++details);
          return Response.json({
            ...execution,
            native_review_recoverable: true,
            estimated_cost: spend ? 1.75 : null,
            cost_withheld: !spend,
          });
        }
        if (path === base + '/metrics')
          return Response.json({
            estimated_cost: spend ? 1.75 : null,
            has_pricing: spend,
            cost_withheld: !spend,
          });
        if (path === base + '/tree')
          return Response.json({
            execution_id: run,
            execution,
            executions: [],
            rollup: { total: 0, by_status: {} },
          });
        if (path === base + '/logs' || path === base + '/gateway-events')
          return Response.json({ logs: [], total: 0, has_more: false });
        if (path === '/cases/run/' + run)
          return Response.json({
            ...execution,
            kind: 'run',
            flow_name: 'Sample flow',
            cost: spend
              ? {
                  metered: true,
                  estimated_cost: 1.75,
                  spend_href: '/console/spend',
                  api_requests: 1,
                  input_tokens: 9,
                  output_tokens: 2,
                  total_tokens: 11,
                  tool_calls: 0,
                  unpriced_requests: 0,
                }
              : null,
            attempts: [],
            publications: [],
            links: [],
            record: {
              events: [],
              retention_days: 7,
              retention_class: 'standard',
              can_open: false,
              missing: false,
              more: false,
            },
          });
        if (path === '/agents') return Response.json({ items: [], total: 0 });
        if (
          [
            '/ai-models',
            '/flows/summary',
            '/trackers',
            '/runners',
            '/organizations',
            '/projects',
            '/tools',
            '/mcp-servers',
            '/flows/harness-options',
          ].includes(path)
        )
          return Response.json([]);
        return Response.json({}, { status: 404 });
      };
    },
    { flow, run, choice }
  );
  const url =
    target === 'run'
      ? '/console/runs/' + run
      : '/console/flows/' + flow + '?edit=true';
  await page.goto(url);
  await expect(page.locator('html')).toHaveAttribute('data-profiles', '1');
  await expect(
    page.locator('preloop-flow-form, [data-testid=recover-review]')
  ).toHaveCount(0);
  await reply(page, 1);
  if (choice === '503') {
    // A failed preference read does not guess a console. Classic is one of the
    // two offered choices, and opening it loads the page again.
    await expect(
      page.getByRole('heading', { name: 'Console preference unavailable' })
    ).toBeVisible();
    await expect(page.locator('preloop-flow-form')).toHaveCount(0);
    await page.getByRole('link', { name: 'Open the classic console' }).click();
    await page.waitForURL(/[?&]ui=classic/);
    await expect(page.locator('html')).toHaveAttribute('data-profiles', '1');
    await reply(page, 1);
  }
  if (choice === 'on')
    await expect(
      page.locator('console-navigation a[href="/console/spend"]').first()
    ).toBeAttached();
}

test.afterEach(async ({ page }) => {
  await expect(page.locator('html')).not.toHaveAttribute(
    'data-write-attempted',
    /.+/
  );
});

function renew(): void {
  window.dispatchEvent(
    new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
  );
}

async function reply(page: Page, read: number, result = ''): Promise<void> {
  await page.evaluate(
    ({ read, result }) => {
      document.documentElement.dataset.result = result;
      window.dispatchEvent(new Event('reply-' + read));
    },
    { read, result }
  );
}

/**
 * Losing only edit access discards the draft and reads the flow once more: a
 * saved or in-flight answer may predate the withdrawal. What comes back is
 * read-only.
 */
async function expectReadOnly(page: Page): Promise<void> {
  await expect(page.locator('html')).toHaveAttribute('data-flows', '2');
  await expect(page.getByText('This flow cannot be edited.')).toBeVisible();
  await expect(
    page.getByRole('link', { name: 'Open flow', exact: true })
  ).toHaveAttribute('href', new RegExp(`/${flow}$`));
  await expect(page.locator('preloop-flow-form')).toHaveCount(0);
}

async function recheck(page: Page): Promise<void> {
  await page.evaluate(renew);
  await expect(page.locator('html')).toHaveAttribute('data-profiles', '3');
  await expect(
    page.locator('[data-testid=recover-review], work-case[heading]')
  ).toHaveCount(0);
  await expect(page.locator('preloop-flow-form')).not.toBeVisible();
}

test('keeps the permitted run after a navigation revision rechecks access', async ({
  page,
}) => {
  await open(page, 'run');
  const view = page.locator('flow-execution-view');
  const recover = view.getByTestId('recover-review');
  await expect(recover).toBeVisible();
  await expect(view.getByText(/\$1\.75/).first()).toBeAttached();
  await recover.locator('button').press('Enter');
  await expect(page.locator('confirm-dialog sl-dialog[open]')).toBeAttached();
  await recheck(page);
  await expect(page.locator('confirm-dialog sl-dialog[open]')).toHaveCount(0);
  const reads = Number(await page.locator('html').getAttribute('data-details'));
  await page.evaluate(renew);
  await expect(page.locator('html')).toHaveAttribute('data-profiles', '4');
  await reply(page, 3);
  await expect(recover).toHaveCount(0);
  await reply(page, 4);
  await expect(recover).toBeVisible();
  await expect(view.locator('work-case[heading]:not([loading])')).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute(
    'data-details',
    String(reads + 1)
  );
  await expect(view.getByText(/\$1\.75/)).toHaveCount(0);
  await expect(
    page.locator('console-navigation a[href="/console/spend"]')
  ).toHaveCount(0);
});

test('restores a readable run without edit controls', async ({ page }) => {
  await open(page, 'run');
  const recover = page.getByTestId('recover-review');
  await expect(recover).toBeVisible();
  await recheck(page);
  await reply(page, 3, 'read');
  await expect(page.locator('work-case[heading]:not([loading])')).toBeVisible();
  await expect(recover).toHaveCount(0);
});

for (const choice of choices) {
  test(`withdraws the editor on edit-only loss (${choice})`, async ({
    page,
  }) => {
    await open(page, 'draft', choice);
    const form = page.locator('preloop-flow-form');
    const name = form.locator('sl-input[data-field=name] input');
    await name.fill('Pending change');
    await name.press('Tab');
    await expect(form.locator('sl-button[type=submit] button')).toBeEnabled();
    await page.evaluate(() => {
      document.documentElement.dataset.result = 'edit-only';
    });
    await page.evaluate(renew);
    await expect(page.locator('html')).toHaveAttribute('data-profiles', '2');
    await expect(form).toHaveCount(0);
    await expectReadOnly(page);
  });

  test(`keeps the working copy through cost-only renewal (${choice})`, async ({
    page,
  }) => {
    await open(page, 'draft', choice);
    const form = page.locator('preloop-flow-form');
    const name = form.locator('sl-input[data-field=name] input');
    const description = form.locator('sl-textarea[label=Description] textarea');
    await name.fill('Pending change');
    await description.fill('Keep this description');
    const schedule = form.locator('sl-radio[value=schedule]');
    await schedule.click();
    await expect(schedule).toHaveAttribute('aria-checked', 'true');
    const original = await form.elementHandle();
    if (choice === 'on') {
      await recheck(page);
      await page.evaluate(renew);
      await expect(page.locator('html')).toHaveAttribute('data-profiles', '4');
      await reply(page, 4);
      await expect(name).toBeVisible();
      await reply(page, 3, 'denied');
    } else {
      await expect(
        page.locator('.sidebar a[href^="/console/cost/"]').first()
      ).toBeAttached();
      await page.evaluate(renew);
      await expect(
        page.locator('.sidebar a[href^="/console/cost/"]')
      ).toHaveCount(0);
    }
    await expect(name).toHaveValue('Pending change');
    await expect(name).toBeEditable();
    await expect(description).toHaveValue('Keep this description');
    await expect(schedule).toHaveAttribute('aria-checked', 'true');
    expect(await original!.evaluate((el) => el.isConnected)).toBe(true);
    await expect(page.locator('html')).toHaveAttribute('data-flows', '1');
  });
}

for (const [result, reason] of [
  ['failed', 'verification fails'],
  ['denied', 'read access is revoked'],
  ['read', 'edit access is revoked'],
]) {
  test(`discards pending fields when ${reason}`, async ({ page }) => {
    await open(page, 'draft');
    const form = page.locator('preloop-flow-form');
    await form
      .locator('sl-input[data-field=name] input')
      .fill('Pending change');
    await recheck(page);
    await reply(page, 3, result);
    await expect(form).toHaveCount(0);
    if (result === 'read') return expectReadOnly(page);
    await expect(page.locator('html')).toHaveAttribute('data-flows', '1');
    await expect(
      page.getByRole('link', { name: 'Open flow', exact: true })
    ).toHaveCount(0);
  });
}
