import { defineConfig, devices } from '@playwright/test';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const python =
  process.env.PRELOOP_E2E_PYTHON || resolve(root, '.venv/bin/python');
const apiPort = Number(process.env.PRELOOP_FLOW_REVIEW_API_PORT || 58161);
const port = Number(process.env.PRELOOP_FLOW_REVIEW_FRONTEND_PORT || 58162);

/** Flow change proposal journey against a locally started stack. */
export default defineConfig({
  testDir: './tests/flow-review',
  testMatch: 'flow-proposal-review.spec.ts',
  workers: 1,
  retries: 0,
  reporter: [['list']],
  timeout: 120_000,
  use: {
    ...devices['Desktop Chrome'],
    baseURL: `http://localhost:${port}`,
    trace: 'off',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  webServer: [
    {
      command: `${python} -m tests.e2e_support.flow_review_server serve --port ${apiPort}`,
      cwd: resolve(root, 'backend'),
      url: `http://127.0.0.1:${apiPort}/api/v1/health`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        PYTHONPATH: resolve(root, 'backend'),
        PRELOOP_DISABLE_TELEMETRY: 'true',
        TESTING: 'true',
      },
    },
    {
      command: `npm run dev -- --host localhost --port ${port} --strictPort`,
      url: `http://localhost:${port}`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        VITE_API_PROXY_TARGET: `http://127.0.0.1:${apiPort}`,
        PRELOOP_DISABLE_TELEMETRY: 'true',
      },
    },
  ],
});
