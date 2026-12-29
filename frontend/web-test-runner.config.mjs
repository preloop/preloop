import { playwrightLauncher } from '@web/test-runner-playwright';
import { build } from 'esbuild';
import { esbuildPlugin } from '@web/dev-server-esbuild';
import { defaultReporter, SESSION_STATUS } from '@web/test-runner';
import fs from 'fs/promises';
import path from 'path';
import { sessionReporter } from './scripts/ci-browser-tests.mjs';
import { describeFailedValues } from './scripts/failed-check-values.mjs';
import { reportFlake } from './scripts/ci-flake-report.mjs';
import { testConcurrency } from './scripts/test-concurrency.mjs';
import { testWaitLimitPlugin } from './scripts/test-wait-limit.mjs';
import { desktopMockServerPlugin } from './scripts/desktop-mock-server.mjs';
import { createModuleRequestDiagnostics } from './scripts/module-request-diagnostics.mjs';
import { MODULE_RELAY_ENV, relayOrigin, relayTestModules } from './scripts/module-relay.mjs';

const headed = process.env.HEADED === 'true';
const concurrency = testConcurrency();
const retryTests = process.env.PRELOOP_CI_TEST_RETRY === '1';
// Set by scripts/ci-browser-tests.mjs on its transport retry pass only (#3238).
const relayModules = process.env[MODULE_RELAY_ENV] === '1';
// Aggregate counts of failed test-server module requests (#3238).
const moduleRequests = createModuleRequestDiagnostics();
const reports = [moduleRequests.reporter()];
if (process.env.PRELOOP_BROWSER_TIMINGS) {
  reports.push(timingReporter(process.env.PRELOOP_BROWSER_TIMINGS));
}
if (process.env.PRELOOP_BROWSER_SESSION_RESULTS) {
  reports.push(sessionReporter(
    process.env.PRELOOP_BROWSER_SESSION_RESULTS, moduleRequests.lostModule,
  ));
}

function timingReporter(output) {
  const started = new Map();
  const durations = {};
  return {
    start({ sessions }) {
      // The runner may start the first pages before initializing reporters.
      for (const { id } of sessions.forStatus(SESSION_STATUS.INITIALIZING, SESSION_STATUS.TEST_STARTED)) {
        started.set(id, performance.now());
      }
      sessions.on('session-status-updated', ({ id, status, testFile }) => {
        if (status === SESSION_STATUS.INITIALIZING) {
          started.set(id, performance.now());
        } else if (status === SESSION_STATUS.FINISHED && started.has(id)) {
          const file = path.relative(process.cwd(), testFile);
          durations[file] = (performance.now() - started.get(id)) / 1000;
        }
      });
    },
    async stop() {
      await fs.writeFile(output, JSON.stringify(durations, null, 2) + '\n');
    },
  };
}

const cssInlinePlugin = {
  name: 'css-inline-plugin',
  async serve(context) {
    if (!context.url.endsWith('.css?inline')) return undefined;

    const cssUrl = context.url.replace('?inline', '');
    const filePath = path.resolve(process.cwd(), `.${cssUrl}`);
    const cssText = await fs.readFile(filePath, 'utf-8');

    return {
      body: `export default ${JSON.stringify(cssText)};`,
      type: 'js',
    };
  },
};

const browser = playwrightLauncher({
  product: 'chromium',
  launchOptions: { headless: !headed },
  createPage: async ({ config, context }) => {
    const page = moduleRequests.observe(await context.newPage());
    return relayModules ? relayTestModules(page, relayOrigin(config)) : page;
  },
});

// The default port finder releases its probe socket before WTR listens.
// Several slots on one host can all choose the same port in that gap.
const dynamicPort = process.env.CI === 'true';
let boundPort;
if (dynamicPort) {
  const initialize = browser.initialize.bind(browser);
  browser.initialize = (config, testFiles) => {
    config.port = boundPort;
    return initialize(config, testFiles);
  };
}
const dynamicPortPlugin = {
  name: 'ci-dynamic-port',
  serverStart({ server }) {
    boundPort = server.address().port;
  },
};

export default {
  ...(concurrency === undefined ? {} : { concurrency }),
  ...(dynamicPort ? { port: 0, testsStartTimeout: 60_000 } : {}),
  reporters: [defaultReporter(), ...reports],
  plugins: [
    ...(dynamicPort ? [dynamicPortPlugin] : []),
    testWaitLimitPlugin(),
    cssInlinePlugin,
    // Vite bundles CommonJS dependencies. Serve that same browser entry to
    // tests so they exercise the real grammars and string decoder.
    {
      name: 'argument-tokens',
      async serve(context) {
        if (context.path !== '/src/utils/argument-tokens.ts') return;
        const result = await build({
          entryPoints: ['src/utils/argument-tokens.ts'],
          bundle: true,
          format: 'esm',
          write: false,
        });
        return { body: result.outputFiles[0].text, type: 'js' };
      },
    },
    // Viewer socket of the #870 live desktop view, for desktop-view tests.
    desktopMockServerPlugin(),
    esbuildPlugin({
      ts: true,
      tsconfig: './tsconfig.json',
      // es2022: the vendored noVNC (vendor/novnc) uses top-level await, which
      // every browser the console supports runs natively.
      target: 'es2022',
      // Vite substitutes this in `npm run build`; the test runner serves the
      // same dependency sources untouched, so a library guarded by
      // `process.env.NODE_ENV` (table-core's debug logging) threw
      // "process is not defined" in the browser. Substituting the same value
      // the build uses keeps the two environments on one code path.
      define: {
        'process.env.NODE_ENV': '"production"',
        // Production builds constant-fold this to false. Tests load the
        // same modules, so the dev-only logger must not throw or print.
        'import.meta.env.DEV': 'false',
      },
    }),
  ],
  browsers: [browser],
  testFramework: {
    config: {
      timeout: '240000',
      retries: retryTests ? 1 : 0,
    },
  },
  // Invalidate short-TTL API caches between tests (features/profile caches
  // otherwise leak stubbed edition flags across cases).
  testRunnerHtml: (testFramework) => `
<!DOCTYPE html>
<html>
  <body>
    ${retryTests ? `<script type="module">
      import ${JSON.stringify(testFramework)};
      window.mocha.suite.afterEach(function () {
        const test = this.currentTest;
        if (test.state === 'passed' && test.currentRetry() > 0) {
          console.log('PRELOOP_CI_FLAKE', test.fullTitle());
        }
      });
    </script>` : `<script type="module" src="${testFramework}"></script>`}
    <script type="module">(${describeFailedValues})(window.Mocha);</script>
    <script type="module" src="/src/test-setup.ts"></script>
  </body>
</html>
`,
  filterBrowserLogs: ({ args }, session) => {
    if (retryTests && args[0] === 'PRELOOP_CI_FLAKE' && typeof args[1] === 'string') {
      reportFlake(`${session?.testFile || 'Browser'}: ${args[1]}`);
      return false;
    }
    return true;
  },
  nodeResolve: true,
};
