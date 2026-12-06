/**
 * "Needs you" on /console/attention: answer a decision, and the case where
 * somebody answered it first.
 *
 * The approval-request API is mocked with page.route, so the spec needs no
 * human items in the database: a local backend seeded with
 * INIT_TEST_DATA=true (admin/admin) for the sign-in, and the dev frontend.
 * Synthetic data only.
 *
 * HOW TO RUN
 *        cd frontend
 *        PRELOOP_E2E_BASE_URL=http://localhost:5173 \
 *          npx playwright test --project=e2e-ci needs-you
 */
import { test, expect, type Page, type Route } from '@playwright/test';
import { dismissPlanChoiceIfShown } from './login';

const USERNAME = process.env.PRELOOP_E2E_USERNAME || 'admin';
const PASSWORD = process.env.PRELOOP_E2E_PASSWORD || 'admin';

const DECISION_ID = '00000000-0000-4000-8000-00000000d001';

function decision(overrides: Record<string, unknown> = {}) {
  return {
    id: DECISION_ID,
    tool_name: 'ask_user',
    is_question: true,
    status: 'pending',
    requested_at: new Date(Date.now() - 20 * 60_000).toISOString(),
    expires_at: null,
    item_kind: 'decide',
    urgency: 'today',
    effective_urgency: 'today',
    due_at: new Date(Date.now() + 26 * 3_600_000).toISOString(),
    repo_key: 'github.com/example/app',
    picked_up_at: null,
    tool_args: {
      question: 'Which database should the example app use?',
      options: ['Postgres', 'SQLite'],
      allow_free_text: true,
      blocks: 'the schema migration',
      default_option: 'Postgres',
      continuation: {
        mode: 'resume',
        brief: 'Write the migration for the chosen database.',
      },
    },
    ...overrides,
  };
}

async function login(page: Page): Promise<void> {
  await page.goto('/login');
  const username = page.locator('sl-input[name="username"]');
  await username.waitFor({ state: 'visible' });
  await username.click();
  await page.keyboard.type(USERNAME);
  await page.locator('sl-input[name="password"]').click();
  await page.keyboard.type(PASSWORD);
  await page.locator('sl-button[type="submit"]').click();
  await page.waitForURL(/\/console/, { timeout: 30_000 });
  await dismissPlanChoiceIfShown(page);
}

/**
 * Serves the list, the decision call and the single-request read. `onDecide`
 * decides what the approve call answers.
 */
async function mockApprovals(
  page: Page,
  onDecide: (route: Route) => Promise<void>,
  afterDecide: () => Record<string, unknown>
): Promise<{ decided: () => Record<string, unknown> | null }> {
  let decidedBody: Record<string, unknown> | null = null;
  await page.route('**/api/v1/approval-requests**', async (route) => {
    const url = new URL(route.request().url());
    const json = (body: unknown) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      });
    if (url.pathname.endsWith('/approve')) {
      decidedBody = route.request().postDataJSON();
      return onDecide(route);
    }
    if (url.pathname.endsWith(DECISION_ID)) return json(afterDecide());
    if (url.searchParams.get('status') === 'approved') return json([]);
    return json(decidedBody ? [] : [decision()]);
  });
  return { decided: () => decidedBody };
}

test('answers a decision from Needs you', async ({ page }) => {
  await login(page);
  const api = await mockApprovals(
    page,
    (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(decision({ status: 'approved' })),
      }),
    () => decision({ status: 'approved' })
  );
  await page.goto('/console/attention');

  const lane = page.locator('attention-view [data-lane="decisions"]');
  await expect(lane).toContainText(
    'Which database should the example app use?'
  );
  await expect(lane).toContainText('Blocks: the schema migration');
  await expect(lane.locator('.agent-brief')).toContainText(
    'written by the agent'
  );
  await expect(
    lane.locator('.human-option', { hasText: 'Postgres' }).locator(
      '.suggested-label'
    )
  ).toContainText('suggested');
  await expect(lane.locator('.default-note')).toContainText('Postgres applies');

  await lane.locator('.human-option', { hasText: 'SQLite' }).click();
  await expect.poll(() => api.decided()?.selected_option).toBe('SQLite');
  await expect(page.locator('attention-view .needs-you')).toHaveCount(0);
});

test('shows the recorded answer when it was answered elsewhere', async ({
  page,
}) => {
  await login(page);
  await mockApprovals(
    page,
    (route) =>
      route.fulfill({
        status: 400,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Request already approved' }),
      }),
    () =>
      decision({
        status: 'approved',
        approver_comment: 'Postgres',
        answered_via: 'terminal',
      })
  );
  await page.goto('/console/attention');

  const lane = page.locator('attention-view [data-lane="decisions"]');
  await lane.locator('.human-answer-input input').fill('Use SQLite for now');
  await lane.locator('.human-send').click();

  const recorded = lane.locator('.recorded-answer');
  await expect(recorded).toContainText('Postgres');
  await expect(recorded).toContainText('answered in terminal, unverified');
  await expect(lane.locator('.human-answer')).toHaveCount(0);
});
