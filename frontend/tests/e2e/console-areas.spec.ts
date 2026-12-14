import { expect, test, type Page } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('accessToken'))
      localStorage.setItem('accessToken', 'synthetic');
  });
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
  await expect(selector.locator('sl-option').first()).toBeHidden();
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
  await expect(nav.locator('[aria-current="page"]')).toHaveText('Runs');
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
  await page.goForward();
  await expect(nav.locator('[aria-current="page"]')).toHaveText(
    'Connected clients'
  );
  await page.goBack();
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

test('accepts explicit sign-in choices and isolates accounts, users and impersonators', async ({
  page,
}) => {
  let account = 'first';
  let user = 'viewer';
  await page.route('/api/v1/auth/users/me', (route) =>
    route.fulfill({
      json: { id: user, account_id: account, permissions: null, team_ids: [] },
    })
  );
  await page.goto('/console/approvals');
  const selector = page.locator('#console-nav sl-select');
  await expect(
    page.locator('#console-nav a[href="/console/agents"]')
  ).toBeVisible();
  for (const detail of ['factory', 'everything', 'tools', 'models']) {
    await page
      .locator('#console-main')
      .evaluate(
        (el, detail) =>
          el.dispatchEvent(new CustomEvent('console-area-choice', { detail })),
        detail
      );
    await expect(selector).toHaveJSProperty('value', detail);
  }
  account = 'second';
  await page.reload();
  await expect(
    page.locator('#console-nav a[href="/console/agents"]')
  ).toBeVisible();
  await selectArea(page, 'tools');
  account = 'first';
  user = 'other';
  await page.reload();
  await expect(
    page.locator('#console-nav a[href="/console/agents"]')
  ).toBeVisible();
  user = 'viewer';
  await page.evaluate(() =>
    localStorage.setItem(
      'accessToken',
      'sample.' +
        btoa(JSON.stringify({ impersonated_by: 'operator' })) +
        '.sample'
    )
  );
  await page.reload();
  await expect(
    page.locator('#console-nav a[href="/console/agents"]')
  ).toBeVisible();
  await selectArea(page, 'factory');
  await page.evaluate(() => localStorage.setItem('accessToken', 'synthetic'));
  await page.reload();
  await expect(selector).toHaveJSProperty('value', 'models');
});

test('keyboard switching survives blocked preference storage', async ({
  page,
}) => {
  await page.addInitScript(() => {
    for (const method of ['getItem', 'setItem'] as const) {
      Storage.prototype[method] = new Proxy(Storage.prototype[method], {
        apply(target, receiver, args) {
          if (args[0].startsWith('preloop.area.'))
            throw new DOMException('Unavailable');
          return Reflect.apply(target, receiver, args);
        },
      });
    }
  });
  await page.goto('/console/approvals');
  const selector = page.locator('#console-nav sl-select');
  await expect(
    page.locator('#console-nav a[href="/console/agents"]')
  ).toBeVisible();
  await selector.getByRole('combobox').focus();
  await page.keyboard.press('Enter');
  await expect(selector.locator('sl-option').first()).toBeVisible();
  await page.keyboard.press('Home');
  await page.keyboard.press('Enter');
  await expect(selector).toHaveJSProperty('value', 'tools');
  await page.reload();
  await expect(
    page.locator('#console-nav a[href="/console/agents"]')
  ).toBeVisible();
});

for (const policies of [false, true]) {
  test(
    'respects restricted permissions with policies ' + policies,
    async ({ page }) => {
      await page.route('/api/v1/features', (route) =>
        route.fulfill({
          json: { features: { policies_console: policies }, plugins: [] },
        })
      );
      await page.route('/api/v1/auth/users/me', (route) =>
        route.fulfill({
          json: {
            id: 'viewer',
            account_id: 'first',
            permissions: ['view_policies', 'view_ai_models', 'view_agents'],
            team_ids: [],
          },
        })
      );
      await page.goto('/console/approvals');
      const nav = page.locator('#console-nav');
      await selectArea(page, 'tools');
      await expect(nav.locator('a[href="/console/policies"]')).toHaveCount(
        Number(policies)
      );
      await expect(nav.getByText('Connected clients')).toBeVisible();
      await expect(
        nav.locator(
          'a[href="/console/audit"],a[href="/console/approvals"],a[href="/console/settings/emergency"]'
        )
      ).toHaveCount(0);
      await selectArea(page, 'factory');
      await expect(nav.locator('a[href="/console/agents"]')).toBeVisible();
      await expect(
        nav.locator(
          'a[href^="/console/flows"],a[href="/console/settings/runners"]'
        )
      ).toHaveCount(0);
      await selectArea(page, 'models');
      await expect(nav.locator('a[href="/console/ai-models"]')).toBeVisible();
      await expect(nav.locator('a[href^="/console/cost"]')).toHaveCount(0);
    }
  );
}

test('reselecting a temporary area makes it the saved choice', async ({
  page,
}) => {
  await page.goto('/console/approvals');
  await selectArea(page, 'models');
  await page.goto('/console/flows/executions');
  const selector = page.locator('#console-nav sl-select');
  await expect(selector).toHaveJSProperty('value', 'factory');
  await selectArea(page, 'factory');
  await page.goto('/console/approvals');
  await expect(selector).toHaveJSProperty('value', 'factory');
});
