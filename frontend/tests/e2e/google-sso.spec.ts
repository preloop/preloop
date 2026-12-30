import { expect, test, type Request } from '@playwright/test';

const start = '/api/v1/auth/sso/11111111-2222-4333-8444-555555555555/start';

test('Google Workspace loads the current SSO start document without email', async ({
  page,
  baseURL,
}) => {
  const origin = new URL(baseURL!).origin;
  const requests: Request[] = [];
  let release!: () => void;
  const pending = new Promise<void>((resolve) => (release = resolve));
  await page.routeWebSocket('**/*', () => {});
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === '/brand-config.js') {
      const response = await route.fetch();
      return route.fulfill({
        response,
        body:
          (await response.text()) +
          '\nwindow.BRAND_CONFIG.edition = "selfhosted";',
      });
    }
    if (url.pathname === '/api/v1/features')
      return route.fulfill({
        json: { features: { sso_login: true, passkeys: true }, plugins: [] },
      });
    if (url.pathname === '/api/v1/auth/sso/google') {
      await pending;
      return route.fulfill({ json: { sso_url: start } });
    }
    if (url.pathname === start) {
      requests.push(request);
      return route.fulfill({
        contentType: 'text/html',
        body: '<h1>SSO start document</h1>',
      });
    }
    if (url.pathname.startsWith('/api/')) return route.fulfill({ status: 404 });
    return route.continue();
  });

  await page.goto('/login?account_id=11111111-2222-4333-8444-555555555555');
  await expect(page.getByText('Checking single sign-on…')).toBeVisible();
  await expect(page.locator('#sso-email')).toHaveCount(0);
  await page
    .getByRole('button', { name: 'Use another sign-in method' })
    .click();
  await expect(page.getByText(/emergency access/)).toBeVisible();
  await expect(page.getByLabel('Username')).toBeFocused();
  await expect(page.locator('#password')).toBeVisible();
  await expect(page.locator('#passkey-sign-in')).toBeVisible();
  await page.getByLabel('Username').fill('example');
  const lookup = page.waitForResponse('**/api/v1/auth/sso/google');
  release();
  await (await lookup).finished();
  await expect(page.getByLabel('Username')).toHaveValue('example');
  await page.getByRole('button', { name: 'Use single sign-on' }).click();
  const google = page.getByRole('button', { name: 'Sign in with Google' });
  await expect(google).toBeVisible();
  await expect(page.locator('#sso-email')).toHaveCount(0);
  await expect(google).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.locator('h1')).toHaveText('SSO start document');
  expect(requests).toHaveLength(1);
  const [request] = requests;
  expect(request.method()).toBe('GET');
  expect(request.isNavigationRequest()).toBe(true);
  expect(request.frame()).toBe(page.mainFrame());
  expect(new URL(request.headers().referer).origin).toBe(origin);
});
