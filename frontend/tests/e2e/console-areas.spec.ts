import { expect, test, type Page } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() =>
    localStorage.setItem('accessToken', 'synthetic')
  );
  await page.routeWebSocket('**/*', () => {});
  await page.route('/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    let json: unknown = [];
    if (path.endsWith('/features'))
      json = { features: { policies_console: true }, plugins: [] };
    if (path.endsWith('/auth/users/me'))
      json = {
        id: 'viewer',
        account_id: 'workspace',
        permissions: null,
        team_ids: [],
      };
    if (path.endsWith('/agents')) json = { items: [], total: 0 };
    await route.fulfill({ json });
  });
});

async function selectArea(page: Page, value: string): Promise<void> {
  const selector = page.locator('#console-nav sl-select');
  await selector.click();
  await selector.locator(`sl-option[value="${value}"]`).click();
  await expect(selector).toHaveJSProperty('value', value);
}

test('retains the chosen area on shared pages and follows a deep link without replacing it', async ({
  page,
}) => {
  await page.goto('/console/approvals');
  const nav = page.locator('#console-nav');
  const selector = nav.locator('sl-select');
  await selectArea(page, 'models');
  await expect(nav.getByText('Gateway traffic')).toBeVisible();
  await expect(nav.getByText('Tools', { exact: true })).toHaveCount(0);
  await page.reload();
  await expect(selector).toHaveJSProperty('value', 'models');
  await page.goto('/console/flows/executions?flow_id=sample');
  await expect(selector).toHaveJSProperty('value', 'factory');
  await expect(nav.locator('[aria-current="page"]')).toHaveText('Executions');
  await expect(page).toHaveURL(/executions\?flow_id=sample/);
  await selectArea(page, 'tools');
  await expect(page).toHaveURL(/\/tools\?tab=mcp/);
  await nav.getByText('Connected clients').click();
  await expect(page.locator('connected-mcp-clients')).toBeVisible();
  await expect(nav.locator('[aria-current="page"]')).toHaveText(
    'Connected clients'
  );
  await page.goBack();
  await expect(nav.locator('[aria-current="page"]')).toHaveText('Tools');
  await page.goBack();
  await expect(selector).toHaveJSProperty('value', 'factory');
  await page.goto('/console/approvals');
  await expect(selector).toHaveJSProperty('value', 'tools');
  await selectArea(page, 'everything');
  await expect(nav.getByText('Flows', { exact: true }).first()).toBeVisible();
  await expect(nav.getByText('Models', { exact: true })).toBeVisible();
});

test('keeps the drawer usable with reduced motion and a short viewport', async ({
  page,
}) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.setViewportSize({ width: 390, height: 540 });
  await page.goto('/console/approvals');
  await page.getByLabel('Show navigation').click();
  await selectArea(page, 'factory');
  const nav = page.locator('#console-nav');
  await expect(nav.locator('li').first()).toHaveCSS('animation-name', 'none');
  await nav.getByText('Settings', { exact: true }).click();
  await nav.getByText('Appearance', { exact: true }).click();
  await expect(page).toHaveURL(/settings\/appearance/);
  await expect(nav).toHaveAttribute('inert', '');
});

test('starts with the first sign-in choice and preserves it across visits', async ({
  page,
}) => {
  await page.goto('/console');
  const wizard = page.locator('preloop-deploy-wizard');
  await wizard.getByRole('button', { name: /Model gateway/ }).click();
  await expect(page).toHaveURL(/\/console\/ai-models/);
  await page.goto('/console/approvals');
  await expect(page.locator('#console-nav sl-select')).toHaveJSProperty(
    'value',
    'models'
  );
});

test('infers a focus from activity on an owned agent until the member chooses another', async ({
  page,
}) => {
  await page.route(/\/api\/v1\/agents\?/, (route) =>
    route.fulfill({
      json: {
        total: 1,
        items: [
          {
            id: 'sample',
            owner_user_id: 'viewer',
            display_name: 'Test',
            mcp_proxy_configured: true,
            model_gateway_configured: false,
            last_activity_at: new Date().toISOString(),
            total_requests: 0,
          },
        ],
      },
    })
  );
  await page.goto('/console');
  const selector = page.locator('#console-nav sl-select');
  await expect(selector).toHaveJSProperty('value', 'tools');
  await selectArea(page, 'everything');
  await page.reload();
  await expect(
    page.locator('#console-nav a[href="/console/agents"]')
  ).toBeVisible();
  await expect(selector).toHaveJSProperty('value', 'everything');
});
