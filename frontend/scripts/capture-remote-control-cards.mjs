// After-only screenshots for the remote control parity work: the inline
// approval with scope choices and a stored Edit call rendered as a diff.
// Mounts the real components with synthetic data on a local Vite server.
//
//   PRELOOP_DISABLE_TELEMETRY=true node scripts/capture-remote-control-cards.mjs \
//     http://127.0.0.1:5297
import { chromium } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';

process.env.PRELOOP_DISABLE_TELEMETRY = 'true';
const baseUrl = process.argv[2] || 'http://127.0.0.1:5297';
if (!['localhost', '127.0.0.1', '[::1]'].includes(new URL(baseUrl).hostname))
  throw new Error('Synthetic screenshots require a local Vite server.');
const output = path.resolve('../docs/pr-screenshots/remote-control-parity');
await mkdir(output, { recursive: true });

const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: 720, height: 900 },
  timezoneId: 'UTC',
  reducedMotion: 'reduce',
  colorScheme: 'dark',
});
const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(error.message));
await page.clock.install({ time: Date.parse('2026-12-05T10:31:00Z') });
await page.route('**/api/**', (route) => route.fulfill({ json: {} }));
await page.route('**/__cards-capture**', (route) =>
  route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html class="sl-theme-dark"><head><script data-shoelace="/node_modules/@shoelace-style/shoelace/dist"></script><link rel="stylesheet" href="/node_modules/@shoelace-style/shoelace/dist/themes/light.css"><link rel="stylesheet" href="/node_modules/@shoelace-style/shoelace/dist/themes/dark.css"><link rel="stylesheet" href="/src/styles/console-surfaces.css"><link rel="stylesheet" href="/src/styles/console-fonts.css"><style>body{font-family:system-ui;margin:0;padding:16px;background:var(--console-surface);color:var(--sl-color-neutral-900)}#approval,#edit{display:block;margin-bottom:16px}</style></head><body><div id="approval"></div><div id="edit"></div></body></html>`,
  })
);
await page.goto(`${baseUrl}/__cards-capture`);
await page.evaluate(async () => {
  localStorage.setItem('accessToken', 'synthetic-test-token');
  await import('/src/components/session-approval-card.ts');
  await import('/src/components/session-tool-card.ts');
  const card = document.createElement('session-approval-card');
  card.request = {
    id: 'approval-example',
    account_id: 'account-example',
    tool_configuration_id: 'tool-example',
    approval_workflow_id: 'workflow-example',
    execution_id: null,
    runtime_session_id: 'session-example-1',
    tool_name: 'Bash',
    tool_args: { command: 'npm test' },
    agent_reasoning: 'Run the test suite after the change.',
    status: 'pending',
    requested_at: '2026-12-05T10:30:00Z',
    resolved_at: null,
    expires_at: null,
    approver_comment: null,
  };
  card.canDecide = true;
  card.approvalScopes = ['session', 'always'];
  document.getElementById('approval').append(card);
  const tool = document.createElement('session-tool-card');
  tool.call = {
    key: 'gw:call_edit',
    id: 'call_edit',
    stableId: true,
    name: 'Edit',
    serverName: null,
    state: 'succeeded',
    summary: 'scripts/release.sh',
    argumentsText: JSON.stringify({
      file_path: 'scripts/release.sh',
      old_string: 'echo "Releasing $VERSION"',
      new_string: 'echo "Releasing ${VERSION}"\ntest -n "${VERSION}" || exit 1',
    }),
    resultText: 'The file was updated.',
    durationMs: 120,
    timestamp: '2026-12-05T10:29:30Z',
    redacted: false,
    truncated: false,
    repositoryArgs: null,
  };
  document.getElementById('edit').append(tool);
});
await page.waitForTimeout(1500);
for (const [id, name] of [
  ['approval', 'after-approval-scopes.png'],
  ['edit', 'after-stored-edit-diff.png'],
]) {
  const box = page.locator(`#${id}`);
  await box.evaluate((node) => {
    node.style.outline = '3px solid #f5a524';
    node.style.outlineOffset = '4px';
  });
  await box.screenshot({ path: path.join(output, name) });
}
if (errors.length) console.error(JSON.stringify(errors));
console.log(JSON.stringify({ errors: errors.length }));
await browser.close();
