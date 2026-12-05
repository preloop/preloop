// Before/after screenshots of the Talk window for the remote control parity
// work. Mounts the real agent-talk-view with synthetic API responses on a
// local Vite server; no deployed environment or model provider is used.
//
//   PRELOOP_DISABLE_TELEMETRY=true node scripts/capture-remote-control-talk.mjs \
//     http://127.0.0.1:5198 before
//   PRELOOP_DISABLE_TELEMETRY=true node scripts/capture-remote-control-talk.mjs \
//     http://127.0.0.1:5197 after
import { chromium } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';

process.env.PRELOOP_DISABLE_TELEMETRY = 'true';
const baseUrl = process.argv[2] || 'http://127.0.0.1:5197';
const revision = process.argv[3] || 'after';
const outDir =
  process.argv[4] || '../docs/pr-screenshots/remote-control-parity';
// `offline`: the agent's control channel is down (sidecar stopped).
const scenario = process.argv[5] || 'live';
if (!['localhost', '127.0.0.1', '[::1]'].includes(new URL(baseUrl).hostname))
  throw new Error('Synthetic screenshots require a local Vite server.');
if (!['before', 'after'].includes(revision))
  throw new Error('Expected before or after.');
const output = path.resolve(outDir);
await mkdir(output, { recursive: true });

const AGENT = {
  id: 'agent-example',
  display_name: 'Example agent',
  agent_kind: 'claude_code',
  session_source_type: 'claude_code',
  session_source_id: 'workspace-example',
  lifecycle_state: 'active',
  activity_status: 'active_now',
  is_active_now: true,
  onboarding_state: 'fully_onboarded',
  live_validation_status: 'passed',
  control_state: 'plugin_connected',
  control_enabled: true,
  control_online: true,
  supports_interrupt: true,
  supports_voice: false,
  control_session_mode: 'remote',
  control_capabilities: [
    'send_text_prompt',
    'target_existing_session',
    'interrupt',
    'queue_prompt',
    'set_model',
    'set_mode',
    'attachments_image',
    'attachments_file',
  ],
  control_models: [
    { id: 'model-large', label: 'Large model' },
    { id: 'model-fast', label: 'Fast model' },
  ],
  control_modes: [
    { id: 'default', label: 'Default' },
    { id: 'plan', label: 'Plan' },
    { id: 'accept_edits', label: 'Accept edits' },
  ],
};
if (scenario === 'offline')
  Object.assign(AGENT, {
    control_online: false,
    control_offline_reason: 'sidecar_stopped',
    control_session_mode: 'offline',
    activity_status: 'idle',
    is_active_now: false,
  });
const SESSION = {
  id: 'session-example-1',
  title: 'Tidy the release script',
  session_source_type: 'claude_code',
  session_source_id: 'workspace-example',
  started_at: '2026-12-05T10:00:00Z',
  last_activity_at: '2026-12-05T10:30:00Z',
  is_active_now: true,
  turn_state: 'working',
  start_directory: '/home/example/project',
};
const DIFF = [
  '--- a/scripts/release.sh',
  '+++ b/scripts/release.sh',
  '@@ -3,6 +3,7 @@ set -euo pipefail',
  ' VERSION="$(cat VERSION)"',
  '-echo "Releasing $VERSION"',
  '+echo "Releasing ${VERSION}"',
  '+test -n "${VERSION}" || exit 1',
  ' git tag "v${VERSION}"',
  ' git push --tags',
].join('\n');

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
await page.route('**/api/**', (route) => {
  const request = route.request();
  const pathname = new URL(request.url()).pathname;
  let data = {};
  if (pathname.endsWith('/agents/agent-example'))
    data = { agent: AGENT, sessions: [SESSION] };
  else if (
    pathname.endsWith('/control') &&
    pathname.includes('/runtime-sessions/')
  )
    data = {
      runtime_session_id: SESSION.id,
      mode: 'command',
      reason_code: null,
      reason: 'Preloop drives this session',
      delivery_preview: {
        state: 'available',
        description: 'Runs as the next prompt in this session',
      },
    };
  else if (pathname.endsWith('/control/queue'))
    data = {
      items: [
        {
          command_id: 'cmd-example-1',
          text: 'Then run the release dry run',
          created_at: '2026-12-05T10:30:30Z',
          position: 1,
        },
      ],
    };
  else if (pathname.endsWith('/gateway-events'))
    data = {
      logs: [
        {
          id: 'event-example',
          timestamp: '2026-12-05T10:29:00Z',
          type: 'model_gateway_call',
          payload: {
            outcome: 'success',
            conversation_preview: {
              messages: [
                {
                  role: 'user',
                  text: 'Quote the version variable in the release script.',
                },
                { role: 'assistant', text: 'Updating scripts/release.sh now.' },
              ],
            },
          },
        },
      ],
      pagination: { has_more: false },
    };
  else if (pathname.endsWith('/activity')) data = { items: [] };
  else if (pathname.endsWith('/approval-requests')) data = [];
  else if (pathname.endsWith('/auth/users/me'))
    data = {
      id: 'user-example',
      username: 'Jane Doe',
      email: 'jane@example.com',
      permissions: ['control_managed_agent', 'view_runtime_sessions'],
    };
  else if (pathname.endsWith('/features')) data = { features: {} };
  return route.fulfill({ json: data });
});
await page.route('**/__talk-capture**', (route) =>
  route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html class="sl-theme-dark"><head><script data-shoelace="/node_modules/@shoelace-style/shoelace/dist"></script><link rel="stylesheet" href="/node_modules/@shoelace-style/shoelace/dist/themes/light.css"><link rel="stylesheet" href="/node_modules/@shoelace-style/shoelace/dist/themes/dark.css"><link rel="stylesheet" href="/src/styles/console-surfaces.css"><link rel="stylesheet" href="/src/styles/console-fonts.css"><style>body{font-family:system-ui;margin:0;background:var(--console-surface);color:var(--sl-color-neutral-900)}</style></head><body></body></html>`,
  })
);
await page.goto(`${baseUrl}/__talk-capture`);
await page.evaluate(async (session) => {
  localStorage.setItem('accessToken', 'synthetic-test-token');
  localStorage.setItem('theme', 'dark');
  const { setBasePath } =
    await import('/node_modules/@shoelace-style/shoelace/dist/utilities/base-path.js');
  setBasePath('/node_modules/@shoelace-style/shoelace/dist');
  const { unifiedWebSocketManager: ws, ConnectionState } =
    await import('/src/services/unified-websocket-manager.ts');
  ws.connect = async () => {};
  ws.subscribe = () => () => {};
  ws.onStateChange = () => () => {};
  ws.send = () => true;
  ws.getState = () => ConnectionState.CONNECTED;
  await import('/src/views/authed/agent-talk-view.ts');
  const el = document.createElement('agent-talk-view');
  el.onBeforeEnter({
    params: { agentId: 'agent-example' },
    search: `?session=${session}`,
  });
  document.body.append(el);
}, SESSION.id);
await page.locator('talk-composer').waitFor({ state: 'attached' });
await page.waitForTimeout(1200);
// The same live state on both revisions: a running turn that edited a file.
await page.evaluate(
  ({ session, diff }) => {
    const el = document.querySelector('agent-talk-view');
    const send = (payload) =>
      el.receiveSessionProgress({
        managed_agent_id: 'agent-example',
        runtime_session_id: session,
        payload,
      });
    send({ kind: 'turn_started', turn_id: 't1', seq: 1 });
    send({ kind: 'tool_start', tool_name: 'Edit', call_id: 'c1', seq: 2 });
    send({ kind: 'file_edit', path: 'scripts/release.sh', diff, seq: 3 });
    send({
      kind: 'assistant_delta',
      turn_id: 't1',
      item_id: 'm1',
      delta: 'Quoted the variable and added a guard for an empty VERSION.',
      seq: 4,
    });
  },
  { session: SESSION.id, diff: DIFF }
);
await page.waitForTimeout(800);
// Icons load lazily: wait until every sl-icon in the composer has its SVG.
await page
  .waitForFunction(
    () => {
      const composer = document
        .querySelector('agent-talk-view')
        ?.shadowRoot?.querySelector('talk-composer');
      const icons = [];
      const walk = (root) => {
        for (const node of root.querySelectorAll('*')) {
          if (node.tagName === 'SL-ICON') icons.push(node);
          if (node.shadowRoot) walk(node.shadowRoot);
        }
      };
      if (composer?.shadowRoot) walk(composer.shadowRoot);
      return icons.every((icon) => icon.shadowRoot?.querySelector('svg'));
    },
    null,
    { timeout: 10000 }
  )
  .catch(() => console.error('icons did not load'));
const suffix = scenario === 'live' ? '' : `-${scenario}`;
await page.screenshot({
  path: path.join(output, `${revision}-talk${suffix}.png`),
});
// Highlight the composer area that changed.
const composer = page.locator('talk-composer');
await composer.evaluate((node) => {
  node.style.outline = '3px solid #f5a524';
  node.style.outlineOffset = '-3px';
});
await composer.screenshot({
  path: path.join(output, `${revision}-composer${suffix}.png`),
});
if (errors.length) console.error(JSON.stringify(errors));
console.log(JSON.stringify({ revision, errors: errors.length }));
await browser.close();
