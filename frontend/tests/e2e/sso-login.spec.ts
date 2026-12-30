import { expect, test, type Request } from '@playwright/test';

test('Continue with SSO loads the start document from the login page', async ({
  page,
  baseURL,
}) => {
  const origin = new URL(baseURL!).origin;
  const start = '/api/v1/auth/sso/example/start';
  const requests: Request[] = [];
  await page.routeWebSocket('**/*', () => {});
  await page.route('**/*', (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === '/api/v1/features')
      return route.fulfill({
        json: { features: { sso_login: true }, plugins: [] },
      });
    if (url.pathname === '/api/v1/auth/sso/discover')
      return route.fulfill({ json: { sso_url: start } });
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

  await page.goto('/login');
  await page.locator('#sso-email').fill('member@example.com');
  await page.locator('#sso-discovery-form sl-button[type=submit]').click();
  await page.locator('#continue-sso').click();
  await expect(page.locator('h1')).toHaveText('SSO start document');
  expect(requests).toHaveLength(1);
  const [request] = requests;
  expect(request.method()).toBe('GET');
  expect(request.isNavigationRequest()).toBe(true);
  expect(request.frame()).toBe(page.mainFrame());
  expect(new URL(request.headers().referer).origin).toBe(origin);
});
