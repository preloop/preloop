import { test, expect, type APIRequestContext } from '@playwright/test';
import { spawnSync } from 'node:child_process';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '../../..');
const python =
  process.env.PRELOOP_E2E_PYTHON || resolve(root, '.venv/bin/python');
const apiPort = Number(process.env.PRELOOP_FLOW_REVIEW_API_PORT || 58161);
const api = `http://127.0.0.1:${apiPort}`;

// Same synthetic value as PASSWORD in flow_review_server.py; the seed
// command does not print it, so it never reaches CI logs.
const password = 'synthetic-flow-review-password';

interface Seed {
  username: string;
  runtime_token: string;
  project_id: string;
  flow_id: string;
}

/** Seed after startup: execution recovery fails runs left over from boot. */
function seed(): Seed {
  const result = spawnSync(
    python,
    ['-m', 'tests.e2e_support.flow_review_server', 'seed'],
    {
      cwd: resolve(root, 'backend'),
      encoding: 'utf8',
      timeout: 60_000,
      env: {
        ...process.env,
        PYTHONPATH: resolve(root, 'backend'),
        PRELOOP_DISABLE_TELEMETRY: 'true',
        TESTING: 'true',
      },
    }
  );
  expect(result.status, result.stderr).toBe(0);
  return JSON.parse(result.stdout.trim().split('\n').pop()!);
}

/** One JSON-RPC call on the streamable HTTP MCP endpoint a flow agent uses. */
async function mcp(
  request: APIRequestContext,
  token: string,
  method: string,
  params: Record<string, unknown>
): Promise<any> {
  const response = await request.post(`${api}/mcp/v1`, {
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'application/json, text/event-stream',
    },
    data: { jsonrpc: '2.0', id: method, method, params },
  });
  expect(response.status()).toBe(200);
  const text = await response.text();
  const data = text
    .split('\n')
    .filter((line) => line.startsWith('data:'))
    .map((line) => JSON.parse(line.slice(5)))
    .pop();
  expect(data?.error, text).toBeUndefined();
  return data.result;
}

// protects=flow MCP proposal -> PostgreSQL -> console review -> applied revision;
// fails_when=the proposal is not listed, its diff is not shown, or accepting it
// does not update the target flow; no_claim=the agent run itself is synthetic.
test('a reviewing flow proposes a change that an operator accepts in the console', async ({
  page,
  request,
}) => {
  const fixture = seed();

  await mcp(request, fixture.runtime_token, 'initialize', {
    protocolVersion: '2025-03-26',
    capabilities: {},
    clientInfo: { name: 'flow-review-e2e', version: '1' },
  });
  const call = await mcp(request, fixture.runtime_token, 'tools/call', {
    name: 'propose_flow_change',
    arguments: {
      request: {
        project_id: fixture.project_id,
        flow_id: fixture.flow_id,
        base_revision: 1,
        changes: { max_budget: 5.0 },
        reason: 'excessive_cost',
        evidence: { metric: 'cost_usd' },
        expected_outcome: 'lower_run_cost',
        evaluation_window_days: 7,
      },
    },
  });
  expect(call.isError).toBe(false);
  const digest: string = call.structuredContent.digest;
  expect(digest).toMatch(/^[a-f0-9]{64}$/);
  expect(call.structuredContent.document.diff).toEqual([
    { field: 'max_budget', before: 10, after: 5 },
  ]);

  await page.goto('/login');
  const username = page.locator('sl-input[name="username"]');
  await username.waitFor({ state: 'visible' });
  await username.click();
  await page.keyboard.type(fixture.username);
  await page.locator('sl-input[name="password"]').click();
  await page.keyboard.type(password);
  await page.locator('sl-button[type="submit"]').click();
  await page.waitForURL(/\/console/, { timeout: 30_000 });

  // Exercise the Classic review cards even when this fresh operator starts
  // in New. The comparison link leaves the saved preference untouched.
  await page.goto('/console/flows/proposals?ui=classic');
  const view = page.locator('flow-proposals-view');
  const card = view.locator('article').filter({ hasText: 'Usage report' });
  await expect(card).toBeVisible({ timeout: 30_000 });
  await expect(card.locator('header span')).toHaveText('pending');
  await expect(card).toContainText('Base revision 1');
  await expect(card).toContainText('excessive_cost');
  const diff = card.locator('section').filter({ hasText: 'Maximum spend (USD)' });
  await expect(diff.locator('pre').first()).toHaveText('10');
  await expect(diff.locator('pre').last()).toHaveText('5');
  await expect(card).toContainText('1 runs');
  await expect(card).toContainText('cost usd = 8.5');
  await expect(card).toContainText('Expected in 7 days');

  await card.locator('textarea[name="note"]').fill('Cap spend at five dollars.');
  await card.getByRole('button', { name: 'Accept and apply' }).click();
  await expect(view.getByRole('status')).toHaveText(
    'Usage report updated to revision 2.'
  );
  await expect(view.getByText('No pending proposals.')).toBeVisible();

  await view.getByRole('combobox').selectOption('applied');
  const applied = view.locator('article').filter({ hasText: 'Usage report' });
  await expect(applied.locator('header span')).toHaveText('applied');
  await expect(applied).toContainText('Applied revision 2');
  await expect(applied).toContainText('Cap spend at five dollars.');

  // The reviewing flow sees the decision through its own MCP feedback tool.
  const feedback = await mcp(request, fixture.runtime_token, 'tools/call', {
    name: 'list_flow_change_decisions',
    arguments: { request: { limit: 10 } },
  });
  expect(feedback.structuredContent.proposals).toEqual([
    expect.objectContaining({
      digest,
      status: 'applied',
      applied_revision: 2,
      note: 'Cap spend at five dollars.',
    }),
  ]);
});
