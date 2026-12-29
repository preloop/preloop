import assert from 'node:assert/strict';
import fs from 'node:fs';
import { after, before, test } from 'node:test';
import { chromium } from '@playwright/test';

const template = fs.readFileSync(
  new URL('../../backend/preloop/templates/approval.html', import.meta.url),
  'utf8'
);
const externalUrl = 'https://consent.example.com/decide?r=a%2fb&state=x%2By';
let browser;

before(async () => {
  browser = await chromium.launch();
});

after(async () => {
  await browser?.close();
});

for (const handoff of [
  { external_handoff_state: 'ready', external_url: externalUrl },
  { external_handoff_state: 'waiting' },
  { external_handoff_state: 'notify' },
  { external_handoff_state: 'failed' },
  {
    timeout_approval_notice:
      'Will be approved automatically at 12:05 UTC unless declined. The agent must poll to run it.',
    execution_notice: 'The agent must poll for the decision to run this call.',
  },
  {
    execution_notice:
      'The agent stopped waiting. Approving will not run this call.',
    rule_context: { caller_stopped_at: '2026-11-16T12:01:00Z' },
  },
  {},
]) {
  test(`token page handles ${handoff.external_handoff_state || (handoff.timeout_approval_notice ? 'async MCP' : handoff.rule_context ? 'stopped caller' : 'ordinary')} approval`, async (t) => {
    const page = await browser.newPage();
    t.after(() => page.close());
    const decisions = [];
    const data = {
      id: 'request-example',
      tool_name: 'read_record',
      tool_args: { sample: 'argument-value' },
      rule_draft_eligible: true,
      status: 'pending',
      requested_at: '2026-11-16T12:00:00Z',
      history: [],
      ...handoff,
    };
    await page.route('**/*', async (route) => {
      const pathname = new URL(route.request().url()).pathname;
      if (pathname.endsWith('/data')) {
        await route.fulfill({ json: data });
      } else if (pathname.endsWith('/decide')) {
        decisions.push(route.request().postDataJSON());
        await route.fulfill({ json: { ...data, status: 'approved' } });
      } else if (pathname === '/approval/request-example') {
        await route.fulfill({ contentType: 'text/html', body: template });
      } else {
        await route.abort();
      }
    });
    await page.goto(
      'https://preloop.example.com/approval/request-example?token=test-token'
    );
    await page.locator('#content').waitFor({ state: 'visible' });

    const rule = page.getByRole('link', {
      name: 'Create a rule from this call',
    });
    assert.equal(await rule.isVisible(), true);
    assert.equal(
      await rule.getAttribute('href'),
      '/console/rule-editor?from_approval=request-example'
    );
    assert.equal(await rule.getAttribute('referrerpolicy'), 'no-referrer');
    assert.doesNotMatch(
      await page.locator('#content').textContent(),
      /argument-value/
    );

    if (handoff.timeout_approval_notice) {
      assert.equal(
        await page.locator('#status').textContent(),
        handoff.timeout_approval_notice
      );
    }
    if (handoff.rule_context?.caller_stopped_at) {
      assert.equal(
        await page.locator('#status').textContent(),
        handoff.execution_notice
      );
    }
    const external = ['ready', 'waiting', 'notify'].includes(
      handoff.external_handoff_state
    );
    assert.equal(await page.locator('#approve-btn').isVisible(), !external);
    assert.equal(await page.locator('#decline-btn').isVisible(), !external);
    assert.equal(await page.locator('#comment-section').isVisible(), !external);
    if (handoff.external_url) {
      const link = page.getByRole('link', {
        name: 'Decide on external service',
      });
      assert.equal(await link.getAttribute('href'), externalUrl);
      assert.equal(await link.getAttribute('referrerpolicy'), 'no-referrer');
      assert.equal(await link.isVisible(), true);
    }
    if (external) {
      // A stale or scripted button event must not send a local decision either.
      await page.locator('#approve-btn').dispatchEvent('click');
      assert.deepEqual(decisions, []);
      if (handoff.external_handoff_state === 'waiting') {
        data.external_url = externalUrl;
        data.external_handoff_state = 'ready';
        const link = page.getByRole('link', {
          name: 'Decide on external service',
        });
        await link.waitFor({ state: 'visible' });
        assert.equal(await link.getAttribute('href'), externalUrl);
        assert.equal(await page.locator('#approve-btn').isVisible(), false);
      } else if (handoff.external_handoff_state === 'notify') {
        data.external_handoff_state = 'failed';
        await page.locator('#approve-btn').waitFor({ state: 'visible' });
        assert.equal(await page.locator('#decline-btn').isVisible(), true);
      }
    } else {
      data.execution_notice = 'Approved, not executed: agent stopped.';
      await page.locator('#approve-btn').click();
      await page
        .locator('#status')
        .filter({ hasText: data.execution_notice })
        .waitFor();
      assert.equal(decisions.length, 1);
      assert.equal(await rule.isVisible(), true);
    }
  });
}

test('owner consent links to signed-in details without offering a rule', async (t) => {
  const page = await browser.newPage();
  t.after(() => page.close());
  await page.route('**/*', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/data')) {
      await route.fulfill({
        json: {
          id: 'request-example',
          tool_name: 'owner_consent',
          tool_args: { workspace: 'private-workspace' },
          rule_draft_eligible: false,
          status: 'pending',
          requested_at: '2035-01-01T12:00:00Z',
          history: [],
        },
      });
    } else if (path === '/approval/request-example') {
      await route.fulfill({ contentType: 'text/html', body: template });
    } else {
      await route.abort();
    }
  });
  await page.goto(
    'https://preloop.example.com/approval/request-example?token=test-token'
  );
  await page.locator('#content').waitFor({ state: 'visible' });
  const review = page.getByRole('link', {
    name: 'View consent in the console',
  });
  assert.equal(await review.isVisible(), true);
  assert.equal(
    await review.getAttribute('href'),
    '/console/approval/request-example'
  );
  assert.equal(await review.getAttribute('referrerpolicy'), 'no-referrer');
  const content = await page.locator('#content').innerText();
  assert.match(content, /Owner consent can’t be used to create a tool rule/);
  assert.doesNotMatch(
    content,
    /private-workspace|Create a rule from this call/
  );
  assert.equal(await page.locator('[href*="from_approval"]').count(), 0);
});

test('policy hold links to signed-in review without displaying tool arguments', async (t) => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const question =
    'Example agent wants to send a prompt to example-model. Allow it?';
  const decisions = [];
  await page.route('**/*', async (route) => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname.endsWith('/data')) {
      await route.fulfill({
        json: {
          id: 'request-example',
          tool_name: 'model.request',
          tool_args: { prompt: 'held-argument-value' },
          status: 'pending',
          requested_at: '2035-01-01T12:00:00Z',
          summary: question,
          history: [],
          rule_context: {
            source: 'model_io_rule',
            rule_name: 'Review sensitive text',
            explanation: 'The sensitive data policy flagged content.',
          },
        },
      });
    } else if (pathname.endsWith('/decide')) {
      decisions.push(route.request().postDataJSON());
      await route.abort();
    } else if (pathname === '/approval/request-example') {
      await route.fulfill({ contentType: 'text/html', body: template });
    } else {
      await route.abort();
    }
  });
  await page.goto(
    'https://preloop.example.com/approval/request-example?token=test-token'
  );
  const review = page.getByRole('link', {
    name: 'Sign in to review the held content',
  });
  await review.waitFor({ state: 'visible' });
  assert.equal(
    await review.getAttribute('href'),
    '/console/approval/request-example'
  );
  assert.equal(await page.locator('#summary').textContent(), question);
  assert.equal(
    await page.locator('#policy-rule').textContent(),
    'Review sensitive text'
  );
  assert.doesNotMatch(
    await page.locator('#content').textContent(),
    /held-argument-value/
  );
  assert.equal(await page.locator('[href*="from_approval"]').count(), 0);
  assert.equal(await page.locator('#approve-btn').isVisible(), false);
  await page.locator('#approve-btn').dispatchEvent('click');
  assert.deepEqual(decisions, []);
});

test('token page shows a changed call and approves the version it showed', async (t) => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const decisions = [];
  let data = {
    id: 'request-example',
    tool_name: 'create_refund',
    tool_args: {},
    status: 'pending',
    requested_at: '2026-11-16T12:00:00Z',
    history: [],
    arguments_version: 0,
    changed_arguments: [],
  };
  await page.route('**/*', async (route) => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname.endsWith('/data')) {
      await route.fulfill({ json: data });
    } else if (pathname.endsWith('/decide')) {
      const body = route.request().postDataJSON();
      decisions.push(body);
      if (body.action === 'approve' && body.arguments_version !== 1) {
        // Somebody corrected the call while this page was open.
        data = {
          ...data,
          arguments_version: 1,
          changed_arguments: ['amount', '<b>note</b>'],
        };
        await route.fulfill({
          status: 409,
          json: { detail: 'Changed. Reload the page.' },
        });
      } else {
        await route.fulfill({ json: { ...data, status: 'approved' } });
      }
    } else if (pathname === '/approval/request-example') {
      await route.fulfill({ contentType: 'text/html', body: template });
    } else {
      await route.abort();
    }
  });
  await page.goto(
    'https://preloop.example.com/approval/request-example?token=test-token'
  );
  await page.locator('#approve-btn').waitFor({ state: 'visible' });
  const changes = page.locator('#changes-section');
  assert.equal(await changes.isVisible(), false);
  await page.locator('#comment').fill('Fine by me');
  await page.locator('#approve-btn').click();
  await changes.waitFor({ state: 'visible' });
  assert.match(await changes.textContent(), /Changed: amount, <b>note<\/b>\./);
  assert.equal(
    await page.locator('#changes-link').getAttribute('href'),
    '/console/approval/request-example'
  );
  assert.match(
    await page.locator('#form-error').textContent(),
    /Your decision was not sent/
  );
  assert.equal(await page.locator('#comment').inputValue(), 'Fine by me');
  await page.locator('#approve-btn').click();
  await page.locator('#actions').waitFor({ state: 'hidden' });
  assert.deepEqual(
    decisions.map((body) => body.arguments_version),
    [0, 1]
  );
  assert.equal(await page.locator('#form-error').isVisible(), false);
});

test('token page redraws when its refresh finds a changed call', async (t) => {
  const page = await browser.newPage();
  t.after(() => page.close());
  await page.clock.install();
  const data = {
    id: 'request-example',
    tool_name: 'create_refund',
    tool_args: {},
    status: 'pending',
    requested_at: '2026-11-16T12:00:00Z',
    history: [],
    arguments_version: 0,
    changed_arguments: [],
  };
  await page.route('**/*', async (route) => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname.endsWith('/data')) await route.fulfill({ json: data });
    else if (pathname === '/approval/request-example')
      await route.fulfill({ contentType: 'text/html', body: template });
    else await route.abort();
  });
  await page.goto(
    'https://preloop.example.com/approval/request-example?token=test-token'
  );
  await page.locator('#approve-btn').waitFor({ state: 'visible' });
  Object.assign(data, { arguments_version: 1, changed_arguments: ['amount'] });
  await page.clock.runFor(11000);
  await page.locator('#changes-section').waitFor({ state: 'visible' });
});
