import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const template = readFileSync(
  resolve('..', 'backend/preloop/templates/invitation-accept.html'),
  'utf8'
);

for (const method of ['standard', 'sso']) {
  test(`explains changed invitation access before ${method} acceptance`, async ({
    page,
  }) => {
    await page.route('**/*', (route) =>
      route.request().isNavigationRequest()
        ? route.fulfill({ contentType: 'text/html', body: template })
        : route.abort()
    );
    await page.addInitScript(() => {
      window.fetch = async (input, init): Promise<Response> => {
        if (location.search || location.hash || init?.redirect !== 'error')
          throw new Error('Unsafe request');
        if (String(input).includes('/invitations/public/')) {
          if (
            init.cache !== 'no-store' ||
            init.referrerPolicy !== 'no-referrer'
          )
            throw new Error('Unsafe lookup');
          return Response.json({
            email: 'member@example.com',
            is_valid: true,
            sso_available: true,
          });
        }
        if (String(input).endsWith('/auth/sso/discover')) {
          if (JSON.stringify({ email: 'member@example.com' }) !== init.body)
            throw new Error('Unexpected discovery payload');
          return Response.json({ sso_url: '/api/v1/auth/sso/example' });
        }
        if (
          JSON.parse(String(init.body)).token === 'synthetic' &&
          init?.method === 'POST' &&
          String(input).includes('/invitations/accept')
        )
          return Response.json(
            { detail: { code: 'invitation_scope_stale' } },
            { status: 409 }
          );
        throw new Error('Unexpected request');
      };
    });
    await page.goto('https://example.com/invitations/accept?token=synthetic');
    await expect(page).toHaveURL('https://example.com/invitations/accept');
    await expect(page.locator('meta[name=referrer]')).toHaveAttribute(
      'content',
      'no-referrer'
    );
    await expect(page.locator('#content')).toBeVisible();
    if (method === 'standard')
      await page.locator('#accept-form').dispatchEvent('submit');
    else await page.locator('#accept-sso').press('Enter');
    await expect(page.locator('.toast')).toContainText(
      'ask for a new invitation',
      {
        timeout: 1500,
      }
    );
    await expect(page.locator('#accept-button')).toBeEnabled();
  });
}

for (const [name, joined, signIn, landing] of [
  ['opens the workspace', {}, 200, '/console'],
  ['asks for a second factor on the sign-in page', {}, 401, '/login'],
  ['never tries the password of an existing login', { linked: true }, 0, '/login'],
] as const) {
  test(`a new member who chose a password: ${name}`, async ({ page }) => {
    const attempts: unknown[] = [];
    await page.route('**/*', async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (request.isNavigationRequest())
        return route.fulfill({
          contentType: 'text/html',
          body: path === '/invitations/accept' ? template : '<p>Landed</p>',
        });
      if (path.startsWith('/api/v1/invitations/public/'))
        return route.fulfill({
          json: { email: 'member@example.com', is_valid: true },
        });
      if (path === '/api/v1/invitations/accept')
        return route.fulfill({
          status: 201,
          json: { username: 'member', ...joined },
        });
      if (path === '/api/v1/auth/token/json') {
        attempts.push(request.postDataJSON());
        return signIn === 200
          ? route.fulfill({
              json: { access_token: 'access', refresh_token: 'refresh' },
            })
          : route.fulfill({
              status: signIn,
              json: { detail: { code: 'mfa_required' } },
            });
      }
      return route.abort();
    });
    await page.goto('https://example.com/invitations/accept?token=synthetic');
    await page.locator('#username').fill('member');
    await page.locator('#password').fill('example-password');
    await page.locator('#password_confirm').fill('example-password');
    await page.locator('#accept-button').click();
    await page.waitForURL('https://example.com' + landing);
    expect(attempts).toEqual(
      signIn ? [{ username: 'member', password: 'example-password' }] : []
    );
    expect(
      await page.evaluate(() => [
        localStorage.getItem('accessToken'),
        localStorage.getItem('refreshToken'),
      ])
    ).toEqual(signIn === 200 ? ['access', 'refresh'] : [null, null]);
  });
}
}

test('only the SSO start receives an origin-only referrer after redemption', async ({
  page,
}) => {
  const origin = 'https://example.com';
  const start = '/api/v1/auth/sso/00000000-0000-4000-8000-000000000001/start';
  const requests: [string, string, string | undefined][] = [];
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === '/invitations/accept')
      return route.fulfill({ contentType: 'text/html', body: template });

    const headers = await request.allHeaders();
    requests.push([request.method(), request.url(), headers.referer]);
    switch (url.pathname) {
      case '/api/v1/invitations/public/synthetic':
        return route.fulfill({
          json: {
            email: 'member@example.com',
            is_valid: true,
            sso_available: true,
          },
        });
      case '/api/v1/auth/sso/discover':
        return route.fulfill({ json: { sso_url: start } });
      case '/api/v1/invitations/accept/sso':
        expect(request.postDataJSON()).toEqual({ token: 'synthetic' });
        return route.fulfill({ status: 201, json: {} });
      case start:
        if (headers.origin !== undefined) expect(headers.origin).toBe(origin);
        return route.fulfill({ contentType: 'text/html', body: 'SSO' });
      default:
        return route.abort();
    }
  });

  await page.goto(origin + '/invitations/accept?token=synthetic#private');
  await expect(page).toHaveURL(origin + '/invitations/accept');
  await page.locator('#accept-sso').click();
  await expect(page).toHaveURL(origin + start);
  expect(requests).toEqual([
    ['GET', origin + '/api/v1/invitations/public/synthetic', undefined],
    ['POST', origin + '/api/v1/auth/sso/discover', undefined],
    ['POST', origin + '/api/v1/invitations/accept/sso', undefined],
    ['GET', origin + start, origin + '/'],
  ]);
});
