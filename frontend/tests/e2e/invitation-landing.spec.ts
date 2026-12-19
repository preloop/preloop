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
