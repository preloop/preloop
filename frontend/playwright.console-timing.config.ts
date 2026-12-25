import { defineConfig } from '@playwright/test';

process.env.PRELOOP_DISABLE_TELEMETRY = 'true';

export default defineConfig({
  testDir: './tests',
  testMatch: 'console-timing.spec.ts',
  workers: 1,
  retries: 0,
  timeout: 0,
  use: {
    browserName: 'chromium',
    serviceWorkers: 'block',
    // Only the sanitized frame timeline is saved. Browser storage contains
    // credentials, so never capture Playwright network or DOM snapshots here.
    trace: 'off',
  },
});
