import { test, expect, type Page } from '@playwright/test';
import { ruleFixture } from './rule-fixture';

const entries = ['server', 'tool', 'policies', 'approval', 'activity'] as const;
type Entry = (typeof entries)[number];

async function open(page: Page, entry: Entry): Promise<void> {
  const button = (name: string | RegExp) =>
    page.getByRole('button', { name, exact: true });
  if (entry === 'server' || entry === 'tool') {
    await page.goto('/console/tools');
    if (entry === 'server') {
      await button('Actions for Documents').click();
      await page.locator('[data-action="add-rule"]').click();
    } else {
      await button(/Show .* for Documents/).click();
      await page
        .locator('.tool-name')
        .filter({ hasText: 'update_record' })
        .first()
        .click();
      await page.locator('tool-rule-ladder .add').click();
    }
  } else if (entry === 'policies') {
    await page.goto('/console/policies');
    await button('Add rule').click();
  } else {
    if (entry === 'approval') await page.goto('/console/approvals');
    else {
      await page.goto('/console');
      await button('Look around first').click();
      await page.locator('activity-feed .row-text').first().click();
    }
    await page
      .getByRole('link', { name: 'Create a rule from this call' })
      .click();
  }
}

for (const entry of entries) {
  test(`${entry} opens the shared editor, saves and edits a rule`, async ({
    page,
  }) => {
    const saved = await ruleFixture(page, entry === 'server' ? 260 : 1);
    const editor = page.locator('tool-rule-page');
    const next = editor.locator('footer .primary');
    const when = editor.getByRole('heading', { name: 'When should it apply?' });
    const decision = editor.getByRole('heading', { name: 'What happens?' });
    await open(page, entry);
    if (entry === 'server' || entry === 'policies') {
      if (entry === 'server') {
        await expect(editor.getByLabel('Server', { exact: true })).toHaveValue(
          'documents'
        );
        await expect(editor.locator('.list .choice')).toHaveCount(260);
        await editor.getByRole('searchbox').fill('update_record');
        await expect(editor.locator('.list .choice')).toHaveCount(1);
      }
      await editor
        .locator('.choice')
        .filter({ hasText: 'update_record' })
        .click();
      await next.click();
    }
    if (entry !== 'approval' && entry !== 'activity') {
      await expect(when).toBeFocused();
      await editor
        .getByRole('button', { name: 'Conditions', exact: true })
        .click();
      await editor.getByLabel('Value 1').fill('Invoices');
      await next.click();
    }
    if (entry === 'approval') {
      // An approval pins its call but preselects no argument, so the person
      // chooses what the rule matches before deciding.
      await expect(when).toBeFocused();
      const collection = editor.getByLabel('Match collection');
      await expect(collection).not.toBeChecked();
      await collection.check();
      await next.click();
    }
    await expect(decision).toBeVisible();
    await editor.locator('button.deny').click();
    await next.click();
    await expect(editor.locator('.summary')).toContainText('Deny');
    await page.goBack();
    await expect(decision).toBeFocused();
    await page.reload();
    await expect(editor.locator('button.deny')).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    await editor.locator('nav button').nth(1).click();
    await expect(when).toBeVisible();
    await next.click();
    await expect(editor.locator('button.deny')).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    await next.click();
    await editor
      .getByRole('button', { name: 'Save rule', exact: true })
      .click();
    await expect(editor).toHaveCount(0);
    const origin = {
      server: '/console/tools',
      tool: '/console/tools',
      approval: '/console/approvals',
      activity: '/console',
      policies: '/console/policies',
    };
    // The editor unmounts before the closing transition settles the address.
    await expect.poll(() => new URL(page.url()).pathname).toBe(origin[entry]);
    expect(saved).toHaveLength(1);
    expect(saved[0].action).toBe('deny');
    expect(saved[0].condition_expression).toContain('Invoices');
    await page.goto('/console/policies');
    await page.locator('[data-server="documents"]').click();
    await page
      .locator('[data-rule-id="update_record"] .access-rule-name')
      .click();
    await expect(when).toBeVisible();
    await next.click();
    await editor.locator('button.allow').click();
    await next.click();
    await expect(editor.locator('.summary')).toContainText('Allow');
    await page.goBack();
    await expect(decision).toBeFocused();
    await next.click();
    await editor
      .getByRole('button', { name: 'Save rule', exact: true })
      .click();
    await expect(editor).toHaveCount(0);
    expect(saved).toHaveLength(1);
    expect(saved[0].action).toBe('allow');
    expect(saved[0].condition_expression).toContain('Invoices');
    if (entry === 'policies') {
      await page
        .locator('[data-rule-id="update_record"] .access-rule-name')
        .click();
      await editor
        .getByRole('button', { name: 'Delete rule', exact: true })
        .click();
      await page.locator('[data-testid="confirm-dialog-confirm"]').click();
      await expect(editor).toHaveCount(0);
      expect(saved).toHaveLength(0);
    }
  });
}

test('reduced motion and unsaved changes on exit', async ({ page }) => {
  await ruleFixture(page);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await open(page, 'tool');
  const editor = page.locator('tool-rule-page');
  await editor.getByText('Expression', { exact: true }).click();
  await editor.getByRole('textbox').fill('args.size > 100');
  await page.goBack();
  await page
    .locator('confirm-dialog sl-button')
    .filter({ hasText: 'Cancel' })
    .click();
  await expect(editor.getByRole('textbox')).toHaveValue('args.size > 100');
  await expect(page.locator('html')).not.toHaveClass(/changing-rule/);
  await expect(editor.locator('policy-generate-dialog')).toBeAttached();
  await editor
    .locator('section.editor > footer')
    .getByRole('button', { name: 'Cancel', exact: true })
    .click();
  await page.locator('[data-testid="confirm-dialog-confirm"]').click();
  await expect(page).toHaveURL(/console\/tools/);
});
