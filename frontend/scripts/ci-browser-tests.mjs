import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { reportFlake } from './ci-flake-report.mjs';
import { MODULE_RELAY_ENV } from './module-relay.mjs';

const startupError = /^(Could not import your test module\.|Browser tests did not start after \d+ms)/;
const unfinishedError = /^Browser tests did not finish within \d+ms/;
const loopbackNetworkChange = /^page\.goto: net::ERR_NETWORK_CHANGED at http:\/\/localhost:\d+\//;
const loopbackModuleFetch = /Failed to fetch dynamically imported module: http:\/\/localhost:\d+\//;

function hasCases(suite) {
  return !!suite && (suite.tests.length > 0 || suite.suites.some(hasCases));
}

// A lazy import awaited by a test is reported on that case, even if the
// session has no browser logs or top-level errors.
function* failedCases(suite) {
  if (!suite) return;
  for (const test of suite.tests) {
    if (!test.passed && !test.skipped) yield test;
  }
  for (const child of suite.suites) yield* failedCases(child);
}

function localImportError(error) {
  return (!error?.name || error.name === 'TypeError') &&
    error?.message?.replace(/^TypeError: /, '').search(loopbackModuleFetch) === 0;
}

/**
 * Only browser startup and local module transport failures qualify.
 *
 * A page that never finished may be an endless loop in the code under test, so
 * it qualifies only when `lostModule` says that this same page lost a module
 * script to a network change.
 */
export function sessionOutcome(session, lostModule = () => false) {
  if (session.passed === true) return 'passed';
  const failures = [...failedCases(session.testResults)];
  if (failures.length && !session.errors.length &&
      failures.every(test => localImportError(test.error))) return 'retry';
  if (session.errors.some(error =>
    loopbackNetworkChange.test(error.message) || localImportError(error)
  )) return 'retry';
  if (session.logs?.some(args => args.some(
    value => typeof value === 'string' && loopbackModuleFetch.test(value)
  ))) return 'retry';
  if (!hasCases(session.testResults) && session.errors.length &&
      session.errors.every(error => startupError.test(error.message))) {
    return 'retry';
  }
  if (!hasCases(session.testResults) && session.errors.length &&
      session.errors.every(error => unfinishedError.test(error.message)) &&
      lostModule(session.id)) {
    return 'retry';
  }
  return 'failed';
}

// Case titles may contain arbitrary text. Keep a stable file and digest.
function reportCases(file, suite, parents = []) {
  if (!suite) return;
  const path = [...parents, suite.name];
  for (const test of suite.tests) {
    if (!test.name || test.skipped || typeof test.passed !== 'boolean') continue;
    const id = createHash('sha256').update(JSON.stringify([...path, test.name])).digest('hex');
    console.log(`${test.passed ? 'PASSED' : 'FAILED'} ${file}::${id}`);
  }
  for (const child of suite.suites) reportCases(file, child, path);
}

/** Persist runner outcomes for the CI wrapper using the WTR reporter API. */
export function sessionReporter(output, lostModule) {
  return {
    stop({ sessions }) {
      if (process.env.GITHUB_ACTIONS) {
        for (const session of sessions) {
          reportCases(path.relative(process.cwd(), session.testFile), session.testResults);
        }
      }
      const results = Object.fromEntries(sessions.map(session => [
        path.relative(process.cwd(), session.testFile), sessionOutcome(session, lostModule),
      ]));
      fs.writeFileSync(output, JSON.stringify(results));
    },
  };
}

function readResults(file) {
  return fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {};
}

function runBrowserTests(files) {
  const temp = fs.mkdtempSync(path.join(tmpdir(), 'preloop-browser-'));
  const sessions = path.join(temp, 'sessions.json');
  const timings = path.join(temp, 'timings.json');
  const run = (targets, retry = false) => {
    fs.rmSync(sessions, { force: true });
    fs.rmSync(timings, { force: true });
    const result = spawnSync('./node_modules/.bin/web-test-runner', ['--config', 'web-test-runner.config.mjs', ...targets], {
      env: {
        ...process.env,
        PRELOOP_BROWSER_SESSION_RESULTS: sessions,
        PRELOOP_BROWSER_TIMINGS: timings,
        // Retry startup failures with one browser page at a time, and fetch
        // the test server's module scripts outside Chromium's network stack.
        ...(retry ? { PRELOOP_TEST_CONCURRENCY: '1', [MODULE_RELAY_ENV]: '1' } : {}),
      },
      stdio: 'inherit',
    });
    if (result.error) throw result.error;
    return {
      status: result.status ?? 1,
      sessions: readResults(sessions),
      timings: readResults(timings),
    };
  };
  try {
    const first = run(files);
    let status = first.status;
    if (status === 1) {
      const retryFiles = files.filter(file => first.sessions[file] === 'retry');
      if (retryFiles.length) {
        const second = run(retryFiles, true);
        Object.assign(first.timings, second.timings);
        for (const file of retryFiles) {
          if (second.sessions[file] === 'passed') {
            first.sessions[file] = 'passed';
            reportFlake(`Browser session: ${file}`);
          }
        }
        if (second.status === 0 && files.every(file => first.sessions[file] === 'passed')) {
          status = 0;
        }
      }
    }
    if (process.env.PRELOOP_BROWSER_TIMINGS) {
      fs.writeFileSync(process.env.PRELOOP_BROWSER_TIMINGS, JSON.stringify(first.timings) + '\n');
    }
    return status;
  } finally {
    fs.rmSync(temp, { recursive: true, force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = runBrowserTests(process.argv.slice(2));
}
