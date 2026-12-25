/**
 * T10 E2E: custom-agent onboarding + per-run session correctness.
 *
 * This spec walks the "In my own application" onboarding flow end to end and
 * proves the headline correctness property of the per-run session fix: two
 * gateway requests sharing one minted credential but carrying DIFFERENT
 * `X-Preloop-Session-Id` values produce TWO distinct runtime sessions, while
 * two requests with the SAME header collapse into ONE.
 *
 * It runs in two modes, selected by the Playwright project:
 *
 *   e2e-ci      (full assertion, fake upstream)
 *   e2e-staging (UI-only smoke against https://staging.preloop.ai)
 *
 * ---------------------------------------------------------------------------
 * HOW TO RUN — CI (full flow + two-runs-two-sessions assertion)
 * ---------------------------------------------------------------------------
 * The CI mode needs four things running locally:
 *
 *   1. Postgres (the backend's DATABASE_URL target).
 *   2. The fake upstream model server (so the gateway's litellm call resolves
 *      without a real provider key):
 *        source preloop/.venv/bin/activate
 *        python -m tests.e2e_support.fake_upstream --port 8081
 *      (run from preloop/backend)
 *   3. The backend, seeded with the admin test account:
 *        cd preloop/backend
 *        MODEL_ENDPOINT_ALLOWED_CIDRS=127.0.0.0/8 INIT_TEST_DATA=true TESTING=true python -m preloop.server   # :8000
 *      then seed the gateway-enabled fake model:
 *        MODEL_ENDPOINT_ALLOWED_CIDRS=127.0.0.0/8 PRELOOP_E2E_FAKE_UPSTREAM=http://127.0.0.1:8081/v1 \
 *          python -m tests.e2e_support.seed_gateway_model
 *   4. The frontend dev server is started automatically by Playwright's
 *      `webServer` (npm run dev on :5173, proxying /api + /openai to :8000).
 *
 * Then:
 *        cd preloop/frontend
 *        npm run test:e2e:ci
 *      (== npx playwright test --project=e2e-ci)
 *
 * Default test credentials come from INIT_TEST_DATA: admin / admin. Override
 * with PRELOOP_E2E_USERNAME / PRELOOP_E2E_PASSWORD if needed. The gateway model
 * alias the spec sends is `preloop-fake` (see seed_gateway_model.py).
 *
 * ---------------------------------------------------------------------------
 * HOW TO RUN — STAGING smoke (pre-demo; real backend, no fake upstream)
 * ---------------------------------------------------------------------------
 * Put staging creds in ./tmp/staging-creds.json (NOT committed):
 *        { "username": "<user>", "password": "<pass>" }
 * or export PRELOOP_E2E_USERNAME / PRELOOP_E2E_PASSWORD. Then:
 *        cd preloop/frontend
 *        npm run test:e2e:staging
 *      (== PRELOOP_E2E_TARGET=staging npx playwright test --project=e2e-staging)
 *
 * The staging run exercises the UI flow and asserts a credential is minted and
 * the result screen renders the gateway base URL + session-id snippet. It does
 * NOT script gateway traffic against the real provider (no fake upstream), and
 * skips the two-sessions assertion.
 */

import {
  test,
  expect,
  type APIRequestContext,
  type Locator,
  type Page,
} from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { dismissPlanChoiceIfShown } from './login';

const IS_STAGING = process.env.PRELOOP_E2E_TARGET === 'staging';

// Client-supplied per-run session header. MUST match the gateway + wizard.
const SESSION_HEADER = 'X-Preloop-Session-Id';
// Gateway model alias seeded by tests/e2e_support/seed_gateway_model.py.
const GATEWAY_MODEL = process.env.PRELOOP_E2E_MODEL || 'preloop-fake';

interface Creds {
  username: string;
  password: string;
}

/** Resolve login creds from env, then ./tmp/staging-creds.json, then defaults. */
function resolveCreds(): Creds {
  const envUser = process.env.PRELOOP_E2E_USERNAME;
  const envPass = process.env.PRELOOP_E2E_PASSWORD;
  if (envUser && envPass) {
    return { username: envUser, password: envPass };
  }
  const credsPath = path.resolve(process.cwd(), 'tmp', 'staging-creds.json');
  if (fs.existsSync(credsPath)) {
    const raw = JSON.parse(fs.readFileSync(credsPath, 'utf-8'));
    if (raw.username && raw.password) {
      return { username: raw.username, password: raw.password };
    }
  }
  if (IS_STAGING) {
    throw new Error(
      'Staging creds not found. Set PRELOOP_E2E_USERNAME/PASSWORD or create ' +
        './tmp/staging-creds.json with {username, password}.'
    );
  }
  // CI default: the INIT_TEST_DATA admin account.
  return { username: 'admin', password: 'admin' };
}

/** Log in through the real /login UI and land on /console. */
async function login(page: Page, creds: Creds): Promise<void> {
  await page.goto('/login');
  // Shoelace <sl-input> exposes a focusable input; fill by label/name.
  const username = page.locator('sl-input[name="username"]');
  const password = page.locator('sl-input[name="password"]');
  await username.waitFor({ state: 'visible' });
  await username.click();
  await page.keyboard.type(creds.username);
  await password.click();
  await page.keyboard.type(creds.password);
  await page.locator('sl-button[type="submit"]').click();
  // Auth stores the token and routes to /console.
  await page.waitForURL(/\/console/, { timeout: 30_000 });
  await expect
    .poll(
      async () => page.evaluate(() => localStorage.getItem('accessToken')),
      {
        timeout: 30_000,
      }
    )
    .not.toBeNull();
  await dismissPlanChoiceIfShown(page);
}

/**
 * Read the `.value` of the <sl-copy-button> in the labelled `.command-step`
 * containing `labelSubstring`. The result screen mirrors the exact base URL and
 * snippet onto a copy button in each labelled step. Keying off the visible
 * label is robust to step reordering, unlike positional `.nth()` indexing.
 * Playwright's CSS engine pierces the wizard's open shadow root, so
 * `.command-step` resolves inside it.
 */
async function readCopyValueByLabel(
  wizard: Locator,
  labelSubstring: string
): Promise<string> {
  const step = wizard
    .locator('.command-step')
    .filter({ hasText: labelSubstring })
    .first();
  await step.waitFor({ state: 'attached', timeout: 15_000 });
  return step
    .locator('sl-copy-button')
    .first()
    .evaluate((el) => (el as HTMLElement & { value: string }).value);
}

/**
 * Copy the credential the way a person does and return what reached the
 * clipboard. The page itself only ever shows the key masked, so there is no
 * value to read from the DOM.
 */
async function copyCredential(page: Page, wizard: Locator): Promise<string> {
  await page.evaluate(() => {
    const store = window as unknown as { __copied: string[] };
    store.__copied = [];
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: async (text: string) => {
          store.__copied.push(text);
        },
      },
    });
  });
  await wizard
    .locator('.command-step')
    .filter({ hasText: 'Gateway credential' })
    .locator('sl-button[data-key]')
    .click();
  await expect(wizard.getByText('Key copied.', { exact: true })).toBeVisible();
  const copied = await page.evaluate(
    () => (window as unknown as { __copied: string[] }).__copied
  );
  expect(copied).toHaveLength(1);
  await expect(wizard.getByText(copied[0], { exact: false })).toHaveCount(0);
  return copied[0];
}

/**
 * Open the deploy wizard, take the "In my own application" path, register the
 * agent + mint a credential, and return the gateway base URL, minted token, and
 * copy-paste snippet read off the result screen. Also asserts the result screen
 * is internally consistent: base URL is the OpenAI-compatible gateway on THIS
 * origin, the credential is surfaced with a copy-now warning, and the snippet
 * wires the exact base URL + per-run session header.
 */
async function runCustomAgentWizard(
  page: Page,
  agentName: string
): Promise<{ baseUrl: string; token: string; snippet: string }> {
  // Navigate to the agents view, which hosts the deploy wizard dialog.
  await page.goto('/console/agents');

  const wizard = page.locator('preloop-deploy-wizard');
  const dialog = page.locator(
    'sl-dialog[label="Onboard an existing agent"][open]'
  );
  const trigger = page
    .getByRole('button', { name: /Onboard existing agent/i })
    .first();
  // A first visit opens this dialog after the agents request returns. The
  // header button is visible during that request, so a click started while
  // the wizard is still absent lands under the dialog. If the dialog is
  // already open, or it opens and steals the click, that is the wizard.
  await trigger.waitFor({ state: 'visible', timeout: 30_000 });
  if ((await dialog.count()) === 0) {
    try {
      await trigger.click({ timeout: 5_000 });
    } catch (error) {
      if ((await dialog.count()) === 0) throw error;
    }
  }
  await wizard.first().waitFor({ state: 'attached', timeout: 30_000 });

  // The wizard renders inside shadow DOM. Playwright pierces shadow roots for
  // text/role queries, so we drive it via getByText within the wizard.
  await wizard
    .getByText('In my own application', { exact: true })
    .first()
    .click();

  // Name form: type into the Shoelace name input.
  const nameInput = wizard.locator('sl-input[name="display_name"]');
  await nameInput.waitFor({ state: 'visible', timeout: 15_000 });
  await nameInput.click();
  await page.keyboard.type(agentName);

  // Model grants are a separate step. CI must choose the seeded fake model,
  // never whichever real-provider model happens to be first in the account.
  await wizard.getByRole('button', { name: 'Continue', exact: true }).click();
  const modelPicker = wizard.locator('sl-select[name="allowed_models"]');
  await expect(modelPicker).toBeVisible();
  await modelPicker.click();
  const modelOption = IS_STAGING
    ? modelPicker.locator('sl-option').first()
    : modelPicker
        .locator('sl-option')
        .filter({ hasText: `(${GATEWAY_MODEL})` });
  await modelOption.click();
  await page.keyboard.press('Escape');

  // Register + mint.
  await wizard
    .getByRole('button', { name: /Register agent .* mint credential/i })
    .click();

  // Result screen: "Agent registered" + base URL + token + snippet.
  await expect(wizard.getByText('Agent registered')).toBeVisible({
    timeout: 30_000,
  });

  // The credential is surfaced once, with an explicit warning that it goes.
  await expect(
    wizard.getByText(/Copy this key now\. It disappears after/).first()
  ).toBeVisible();

  // Read the exact values off each labelled step's copy button (robust to
  // ordering). See renderCustomResultState() in preloop-deploy-wizard.ts.
  const baseUrl = await readCopyValueByLabel(wizard, 'Gateway base URL');
  const token = await copyCredential(page, wizard);
  const snippet = await readCopyValueByLabel(wizard, 'Test request');

  // The gateway base URL must be the OpenAI-compatible endpoint on THIS origin
  // (dev: http://localhost:5173, staging: https://staging.preloop.ai). This is
  // exactly how buildGatewayBaseUrl() derives it from window.location.origin.
  const pageOrigin = await page.evaluate(() => window.location.origin);
  expect(baseUrl).toBe(`${pageOrigin}/openai/v1`);
  expect(token).toBeTruthy();
  expect(snippet.includes(token)).toBe(false);
  expect(snippet).toContain('PRELOOP_GATEWAY_KEY');

  // The copy-paste snippet must wire the exact base URL AND reference the
  // per-run session header the gateway reads, so a user pasting it gets working
  // per-run session attribution out of the box.
  expect(snippet).toContain(`base_url="${baseUrl}"`);
  expect(snippet).toContain(SESSION_HEADER);

  return { baseUrl, token, snippet };
}

/** Fire one gateway chat-completion using the minted token + a session id. */
async function gatewayChat(
  request: APIRequestContext,
  baseUrl: string,
  token: string,
  sessionId: string
): Promise<number> {
  const resp = await request.post(`${baseUrl}/chat/completions`, {
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
      [SESSION_HEADER]: sessionId,
    },
    data: {
      model: GATEWAY_MODEL,
      messages: [{ role: 'user', content: 'Hello from the T10 E2E.' }],
    },
  });
  return resp.status();
}

/**
 * Count distinct runtime sessions for this account whose principal id starts
 * with the custom agent's source id. The per-run fix keys sessions as
 * `{principal_id}:{client_session_id}`, so distinct headers => distinct rows.
 */
async function listSessions(
  request: APIRequestContext,
  accessToken: string,
  origin: string
): Promise<
  Array<{
    id: string;
    runtime_principal_id: string | null;
    session_source_id: string;
  }>
> {
  const resp = await request.get(
    `${origin}/api/v1/runtime-sessions?session_source_type=custom&limit=100`,
    { headers: { Authorization: `Bearer ${accessToken}` } }
  );
  expect(resp.ok()).toBeTruthy();
  const body = await resp.json();
  return body.items as Array<{
    id: string;
    runtime_principal_id: string | null;
    session_source_id: string;
  }>;
}

test.describe('Custom-agent onboarding + per-run session', () => {
  test.describe.configure({ timeout: 120_000 });

  test('walks the wizard and mints a gateway credential', async ({ page }) => {
    const creds = resolveCreds();
    await login(page, creds);
    const agentName = `E2E Custom Agent ${Date.now()}`;
    const { baseUrl, token, snippet } = await runCustomAgentWizard(
      page,
      agentName
    );

    // Origin match + snippet wiring are asserted inside runCustomAgentWizard for
    // both CI and staging. Re-assert the headline surface here so this smoke
    // test fails loudly if the result screen stops exposing them.
    expect(baseUrl.endsWith('/openai/v1')).toBeTruthy();
    expect(token.length).toBeGreaterThan(8);
    expect(snippet).toContain(SESSION_HEADER);
    // The header must also be visible on-screen (not just in the copied value).
    await expect(
      page
        .locator('preloop-deploy-wizard')
        .getByText(SESSION_HEADER, { exact: false })
        .first()
    ).toBeVisible();
  });

  test('two distinct session ids produce two sessions; same id reuses one', async ({
    page,
    request,
  }) => {
    test.skip(
      IS_STAGING,
      'Staging has no fake upstream; gateway traffic + session assertion is CI-only.'
    );

    const creds = resolveCreds();
    await login(page, creds);

    const agentName = `E2E Session Agent ${Date.now()}`;
    const { baseUrl, token } = await runCustomAgentWizard(page, agentName);

    const origin = new URL(baseUrl).origin;
    const accessToken = (await page.evaluate(() =>
      localStorage.getItem('accessToken')
    )) as string;
    expect(accessToken).toBeTruthy();

    // Unique per-run ids so this test is isolated from prior runs / agents.
    const stamp = Date.now();
    const runA = `e2e-run-a-${stamp}`;
    const runB = `e2e-run-b-${stamp}`;

    // Two requests with the SAME session id -> should collapse to ONE session.
    expect(await gatewayChat(request, baseUrl, token, runA)).toBe(200);
    expect(await gatewayChat(request, baseUrl, token, runA)).toBe(200);
    // One request with a DIFFERENT session id -> a SECOND distinct session.
    expect(await gatewayChat(request, baseUrl, token, runB)).toBe(200);

    // The runtime session principal id is `{agent_source_id}:{client_session_id}`.
    // Find the two principal ids we expect and assert exactly two distinct
    // sessions appeared for THIS run pair.
    await expect
      .poll(
        async () => {
          const sessions = await listSessions(request, accessToken, origin);
          const principals = new Set(
            sessions
              .map((s) => s.runtime_principal_id || s.session_source_id || '')
              .filter((p) => p.endsWith(`:${runA}`) || p.endsWith(`:${runB}`))
          );
          return principals.size;
        },
        { timeout: 30_000, intervals: [500, 1000, 2000] }
      )
      .toBe(2);

    // And the SAME-id pair must not have created a duplicate: exactly one
    // session ends in `:runA`.
    const sessions = await listSessions(request, accessToken, origin);
    const runASessions = sessions.filter((s) =>
      (s.runtime_principal_id || s.session_source_id || '').endsWith(`:${runA}`)
    );
    expect(runASessions.length).toBe(1);
  });
});
