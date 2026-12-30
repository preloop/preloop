import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import {
  TEST_WAIT_MS,
  testWaitLimitPlugin,
  withTestWaitLimit,
} from './test-wait-limit.mjs';

const path = '/node_modules/@open-wc/testing-helpers/src/helpers.js';
const installed = () => readFile(new URL('..' + path, import.meta.url), 'utf8');

/** The installed library as the plugin serves it. */
async function served() {
  const { body } = testWaitLimitPlugin().transform({ path, body: await installed() });
  return import('data:text/javascript,' + encodeURIComponent(body));
}

/** Let the promise callbacks between two timers run. */
const settle = () => new Promise((resolve) => setImmediate(resolve));

async function pass(t, ms) {
  for (let i = 0; i < ms; i += 50) {
    t.mock.timers.tick(50);
    await settle();
  }
}

test('a wait outlives a busy runner and ends as soon as its condition holds', async (t) => {
  const { waitUntil } = await served();
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let ready = false;
  let done = false;
  const wait = waitUntil(() => ready).then(() => (done = true));
  await pass(t, 5000);
  assert.equal(done, false);
  ready = true;
  await pass(t, 50);
  assert.equal(done, true);
  await wait;
});

test('a condition that never holds still fails and names its limit', async (t) => {
  const { waitUntil } = await served();
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const byDefault = assert.rejects(
    waitUntil(() => false),
    { message: `waitUntil timed out after ${TEST_WAIT_MS}ms` }
  );
  const ownLimit = assert.rejects(
    waitUntil(() => false, 'row missing', { timeout: 200 }),
    { message: 'Timeout: row missing' }
  );
  await pass(t, 200);
  await ownLimit;
  await pass(t, TEST_WAIT_MS);
  await byDefault;
});

test('a library without the expected default is reported, not ignored', () => {
  assert.throws(() => withTestWaitLimit('export const a = 1;'), /test-wait-limit/);
});

test('other modules are left alone', () => {
  assert.equal(testWaitLimitPlugin().transform({ path: '/src/a.ts', body: '' }), undefined);
});
