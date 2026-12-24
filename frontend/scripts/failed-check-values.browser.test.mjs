// Runs failing checks through the real runner config, in both the normal and
// the CI retry setup. Run with `npm run test:module-diagnostics`.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const frontend = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '..'
);

for (const retry of ['0', '1']) {
  test(`names a failed check that holds an element (retry ${retry})`, () => {
    const run = spawnSync(
      path.join(frontend, 'node_modules/.bin/web-test-runner'),
      ['scripts/fixtures/failed-check-values.fixture.js'],
      {
        cwd: frontend,
        encoding: 'utf8',
        timeout: 60_000,
        env: { ...process.env, PRELOOP_CI_TEST_RETRY: retry },
      }
    );
    const output = run.stdout + run.stderr;
    assert.equal(run.error, undefined, output);
    assert.equal(run.status, 1, output);
    assert.match(output, /1 passed, 3 failed/);
    assert.doesNotMatch(output, /did not finish/);
    for (const name of ['an element', 'a list of elements', 'plain values']) {
      assert.match(output, new RegExp(`holds ${name}`));
    }
    assert.match(
      output,
      /expected <button data-held="1"><\/button> to be null/
    );
    // Values that can be copied keep their normal difference.
    assert.match(output, /"count": 2/);
  });
}
