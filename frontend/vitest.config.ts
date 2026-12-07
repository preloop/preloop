import { defineConfig } from 'vitest/config';
import type { TestCase } from 'vitest/node';
import { playwright } from '@vitest/browser-playwright';

import { reportFlake } from './scripts/ci-flake-report.mjs';

const retryTests = process.env.PRELOOP_CI_TEST_RETRY === '1';

export default defineConfig({
  define: { 'import.meta.env.DEV': 'false' },
  optimizeDeps: {
    include: [
      '@shoelace-style/shoelace/dist/components/**/*.js',
      'lit',
      'lit/directives/*.js',
    ],
    noDiscovery: true,
  },
  test: {
    retry: retryTests ? 1 : 0,
    ...(retryTests
      ? {
          reporters: [
            'default',
            {
              onTestCaseResult(test: TestCase) {
                if (test.result().state === 'passed' && test.diagnostic()?.retryCount) {
                  reportFlake(test.fullName);
                }
              },
            },
          ],
        }
      : {}),
    include: ['tests/unit/**/*.test.ts'],
    fileParallelism: !retryTests,
    browser: {
      enabled: true,
      headless: true,
      provider: playwright(),
      ...(retryTests ? { connectTimeout: 120_000 } : {}),
      instances: [{ browser: 'chromium' }],
    },
  },
});
