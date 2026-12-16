import { expect, test } from '@playwright/test';
import { fileURLToPath } from 'url';
import { enforcedPolicy, startConsoleServer } from './csp-server';

test('reviewing a folded upload under enforced CSP with reduced motion', async ({
  page,
}) => {
  const site = await startConsoleServer({
    dist: fileURLToPath(new URL('../../dist-csp-sweep', import.meta.url)),
    policy: enforcedPolicy(),
  });
  try {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.addInitScript(() => {
      localStorage.setItem('accessToken', 'local-fixture');
      window.addEventListener(
        'securitypolicyviolation',
        () => (document.body.dataset.blocked = 'true')
      );
    });
    const injection = '<img src=x onerror=alert(1)>';
    const file =
      'export const title = "' +
      injection +
      '";\n' +
      '// embedded file\n'.repeat(600);
    const code = (
      'const file = new Blob([' +
      JSON.stringify(file) +
      ']);\nfetch("/status");'
    ).padEnd(12000);
    const request = {
      id: 'review',
      status: 'pending',
      tool_name: 'execute',
      summary: 'Allow upload?',
      requested_at: new Date().toISOString(),
      agent_reasoning: 'Publish ' + injection,
      tool_args: { code },
    };
    await page.route(site.origin + '/api/**', (route) => {
      const path = new URL(route.request().url()).pathname;
      return route.fulfill({
        json: path.endsWith('/approval-requests/review')
          ? request
          : path.endsWith('/approval-requests')
            ? [request]
            : path.endsWith('/history')
              ? []
              : {},
      });
    });
    await page.goto(site.origin + '/console/approval/review');
    await expect(
      page.locator('approval-view .reasoning-text').first()
    ).toHaveText(request.agent_reasoning);
    const reader = page.locator('approval-code').first();
    await expect(reader).toContainText('12,000');
    await expect(reader.locator('summary')).toContainText('Embedded file');
    await reader.locator('summary').click();
    await expect(reader.locator('approval-code code').first()).toContainText(
      injection
    );
    await expect(reader.locator('img')).toHaveCount(0);
    expect(
      await reader.evaluate((el) => el.getAnimations({ subtree: true }).length)
    ).toBe(0);
    await expect(page.locator('body')).not.toHaveAttribute(
      'data-blocked',
      'true'
    );
    await page.goto(site.origin + '/console/approvals');
    await expect(page.locator('.approval-info .reason').first()).toContainText(
      request.agent_reasoning
    );
  } finally {
    await site.close();
  }
});
