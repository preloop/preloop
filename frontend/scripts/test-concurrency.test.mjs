import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { testConcurrency } from './test-concurrency.mjs';

test('flow containers run one browser test at a time', () => {
  assert.equal(testConcurrency({ FLOW_ID: 'flow', EXECUTION_ID: 'execution' }), 1);
});

test('local and CI runs preserve the test runner default', () => {
  assert.equal(testConcurrency({}), undefined);
  assert.equal(testConcurrency({ FLOW_ID: 'flow' }), undefined);
  assert.equal(testConcurrency({ EXECUTION_ID: 'execution' }), undefined);
});

test('operators can explicitly set the browser concurrency', () => {
  assert.equal(testConcurrency({ PRELOOP_TEST_CONCURRENCY: '2' }), 2);
  assert.equal(testConcurrency({
    FLOW_ID: 'flow', EXECUTION_ID: 'execution', PRELOOP_TEST_CONCURRENCY: '3',
  }), 3);
});

test('invalid overrides fail instead of silently enabling extra workers', () => {
  for (const value of ['', '0', '-1', '1.5', 'many', ' 2 ', 'Infinity', '9007199254740992']) {
    assert.throws(() => testConcurrency({ PRELOOP_TEST_CONCURRENCY: value }),
      /must be a positive integer/);
  }
});

for (const configFile of ['web-test-runner.config.mjs', 'web-test-runner.config.js']) {
  for (const [scenario, variables, expected] of [
    ['local/CI defaults', {}, undefined],
    ['flow container', { FLOW_ID: 'flow', EXECUTION_ID: 'execution' }, 1],
    ['operator override', { PRELOOP_TEST_CONCURRENCY: '2' }, 2],
  ]) {
    test(`${configFile} preserves runnable concurrency for ${scenario}`, () => {
      const env = { ...process.env };
      for (const key of ['FLOW_ID', 'EXECUTION_ID', 'PRELOOP_TEST_CONCURRENCY']) {
        delete env[key];
      }
      Object.assign(env, variables);
      // Load each actual config in a fresh environment and use the runner's
      // real merger: an own property with undefined erases its default and
      // prevents browser sessions from launching.
      const script = `
        import assert from 'node:assert/strict';
        import { createRequire } from 'node:module';
        import path from 'node:path';
        import config from './${configFile}';
        const require = createRequire(import.meta.url);
        const runner = require.resolve('@web/test-runner');
        const { parseConfig } = require(path.join(path.dirname(runner), 'config/parseConfig.js'));
        const options = { files: ['src/utils/debug.test.ts'], port: 8000 };
        const baseline = await parseConfig(options);
        const parsed = await parseConfig({ ...config, ...options });
        assert.ok(Number.isFinite(parsed.config.concurrency));
        assert.ok(parsed.config.concurrency > 0);
        assert.equal(parsed.config.concurrency, ${expected === undefined ? 'baseline.config.concurrency' : expected});
        ${expected === undefined ? "assert.equal(Object.hasOwn(config, 'concurrency'), false);" : ''}
      `;
      const result = spawnSync(process.execPath, ['--input-type=module', '-e', script], {
        cwd: fileURLToPath(new URL('..', import.meta.url)),
        env,
        encoding: 'utf8',
        timeout: 10000,
      });
      assert.equal(result.status, 0, result.stderr || String(result.error));
    });
  }
}

test('parallel CI browser runners use the ports their servers actually bound', () => {
  const script = `
    import assert from 'node:assert/strict';
    import { createServer } from 'node:net';
    const configs = await Promise.all(['first', 'second'].map(async name =>
      (await import('./web-test-runner.config.mjs?' + name)).default
    ));
    const servers = configs.map(() => createServer());
    try {
      await Promise.all(servers.map(server =>
        new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
      ));
      const ports = await Promise.all(configs.map(async (config, index) => {
        assert.equal(config.port, 0);
        assert.equal(config.testsStartTimeout, 60_000);
        const server = servers[index];
        config.plugins.find(plugin => plugin.name === 'ci-dynamic-port').serverStart({ server });
        await config.browsers[0].initialize(config, []);
        assert.equal(config.port, server.address().port);
        return config.port;
      }));
      assert.notEqual(ports[0], ports[1]);
    } finally {
      for (const server of servers) server.close();
    }
  `;
  const result = spawnSync(process.execPath, ['--input-type=module', '-e', script], {
    cwd: fileURLToPath(new URL('..', import.meta.url)),
    env: { ...process.env, CI: 'true' },
    encoding: 'utf8',
    timeout: 10000,
  });
  assert.equal(result.status, 0, result.stderr || String(result.error));
});

test('browser startup or loopback transport failures qualify for a session retry', async () => {
  const { sessionOutcome } = await import('./ci-browser-tests.mjs');
  const startup = {
    passed: false,
    errors: [{ message: 'Could not import your test module. Check browser logs.' }],
    testResults: { suites: [], tests: [] },
  };
  assert.equal(sessionOutcome(startup), 'retry');
  assert.equal(sessionOutcome({ ...startup, passed: true }), 'passed');
  assert.equal(sessionOutcome({
    ...startup,
    errors: [{ message: 'page.goto: net::ERR_NETWORK_CHANGED at http://localhost:4321/' }],
  }), 'retry');
  const failedRoute = {
    ...startup,
    errors: [],
    testResults: { suites: [], tests: [{ passed: false }] },
  };
  assert.equal(sessionOutcome(failedRoute), 'failed');
  assert.equal(sessionOutcome({
    ...failedRoute,
    errors: [{ message: 'TypeError: Failed to fetch dynamically imported module: http://localhost:4321/route.ts' }],
  }), 'retry');
  assert.equal(sessionOutcome({
    ...failedRoute,
    errors: [{ message: 'TypeError: Failed to fetch dynamically imported module: https://example.com/route.ts' }],
  }), 'failed');
  assert.equal(sessionOutcome({
    ...failedRoute,
    errors: [{ message: 'AssertionError: expected a message containing Failed to fetch dynamically imported module: http://localhost:4321/route.ts' }],
  }), 'failed');
  assert.equal(sessionOutcome({
    ...failedRoute,
    logs: [['Failed to load route module', 'TypeError: Failed to fetch dynamically imported module: http://localhost:4321/route.ts']],
  }), 'retry');
  assert.equal(sessionOutcome({
    ...failedRoute,
    logs: [['TypeError: Failed to fetch dynamically imported module: https://example.com/route.ts']],
  }), 'failed');
  assert.equal(sessionOutcome({
    ...startup,
    testResults: { suites: [{ suites: [], tests: [{ passed: false }] }], tests: [] },
  }), 'failed');
  assert.equal(sessionOutcome({
    ...startup,
    errors: [{ message: 'Browser tests did not finish within 120000ms.' }],
  }), 'failed');
});

test('a local lazy import can fail inside a nested test case', async () => {
  const { sessionOutcome } = await import('./ci-browser-tests.mjs');
  const local = 'Failed to fetch dynamically imported module: http://localhost:4321/route.ts';
  const failure = (message, name = 'TypeError') => ({
    passed: false, skipped: false, error: { name, message },
  });
  const result = (...tests) => sessionOutcome({
    passed: false,
    errors: [],
    testResults: {
      tests: [{ passed: true }, { passed: false, skipped: true }],
      suites: [{ tests, suites: [] }],
    },
  });
  assert.equal(result(failure(local)), 'retry');
  assert.equal(result(failure('TypeError: ' + local)), 'retry');
  assert.equal(result(failure(local.replace('http://localhost:4321', 'https://example.com'))), 'failed');
  assert.equal(result(failure(local, 'AssertionError')), 'failed');
  assert.equal(result(failure(local), failure('expected 1 to equal 2', 'AssertionError')), 'failed');
  assert.equal(result(failure(local), { passed: false }), 'failed');
});

test('a hung page qualifies only when that page lost a module to the network', async () => {
  const { sessionOutcome } = await import('./ci-browser-tests.mjs');
  const hung = {
    id: 'hung',
    passed: false,
    errors: [{ message: 'Browser tests did not finish within 120000ms. You can increase this timeout.' }],
    testResults: { suites: [], tests: [] },
  };
  const lost = id => id === 'hung';
  assert.equal(sessionOutcome(hung, lost), 'retry');
  assert.equal(sessionOutcome({ ...hung, id: 'other' }, lost), 'failed');
  assert.equal(sessionOutcome(hung), 'failed');
  assert.equal(sessionOutcome({
    ...hung, errors: [...hung.errors, { message: 'AssertionError: expected 1 to equal 2' }],
  }, lost), 'failed');
  assert.equal(sessionOutcome({
    ...hung, testResults: { suites: [], tests: [{ passed: false }] },
  }, lost), 'failed');
});

test('the CI fleet-map runner enables its retry reporter under test options', () => {
  const script = `
    import assert from 'node:assert/strict';
    import { loadConfigFromFile } from 'vite';
    const { config } = await loadConfigFromFile({ command: 'serve', mode: 'test' }, 'vitest.config.ts');
    assert.equal(config.test.retry, 1);
    assert.equal(config.test.fileParallelism, false);
    assert.equal(config.test.browser.connectTimeout, 120_000);
    assert.equal(typeof config.test.reporters[1].onTestCaseResult, 'function');
    assert.equal(config.optimizeDeps.retry, undefined);
  `;
  const result = spawnSync(process.execPath, ['--input-type=module', '-e', script], {
    cwd: fileURLToPath(new URL('..', import.meta.url)),
    env: { ...process.env, PRELOOP_CI_TEST_RETRY: '1' },
    encoding: 'utf8',
    timeout: 10000,
  });
  assert.equal(result.status, 0, result.stderr || String(result.error));
});

test('browser evidence identifies individual executed cases without logging titles', async t => {
  const { sessionReporter } = await import('./ci-browser-tests.mjs');
  const fs = await import('node:fs');
  const output = fs.mkdtempSync((await import('node:os')).tmpdir() + '/cases-');
  t.after(() => fs.rmSync(output, { recursive: true, force: true }));
  const previous = process.env.GITHUB_ACTIONS;
  process.env.GITHUB_ACTIONS = 'true';
  t.after(() => {
    if (previous === undefined) delete process.env.GITHUB_ACTIONS;
    else process.env.GITHUB_ACTIONS = previous;
  });
  const log = t.mock.method(console, 'log', () => {});
  const session = { testFile: 'example.test.ts', passed: true, testResults: {
    tests: [{ name: 'one', passed: true }, { name: 'two', skipped: true, passed: true }],
    suites: [],
  } };
  const reporter = sessionReporter(output + '/sessions.json');
  reporter.stop({ sessions: [session] });
  session.testResults.tests[0].passed = false;
  reporter.stop({ sessions: [session] });
  const lines = log.mock.calls.map(call => call.arguments[0]);
  assert.equal(lines.length, 2);
  assert.match(lines[0], /^PASSED example\.test\.ts::[a-f0-9]{64}$/);
  assert.equal(lines[1], lines[0].replace('PASSED', 'FAILED'));
});
