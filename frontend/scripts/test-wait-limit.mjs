/**
 * How long `waitUntil` waits when a test gives no `timeout` of its own.
 * @open-wc/testing uses 1000 ms, which a busy runner can exceed although
 * nothing is wrong. `waitUntil` returns as soon as its condition holds, so only
 * a failing test takes longer.
 */
export const TEST_WAIT_MS = 10_000;

const LIBRARY_LIMIT = 'timeout = 1000 }';

/** Replace the default limit, and fail loudly when the library has moved it. */
export function withTestWaitLimit(source) {
  if (source.split(LIBRARY_LIMIT).length !== 2) {
    throw new Error(
      'The default limit of waitUntil was not found in @open-wc/testing-helpers. ' +
        'Update scripts/test-wait-limit.mjs.'
    );
  }
  return source.replace(LIBRARY_LIMIT, `timeout = ${TEST_WAIT_MS} }`);
}

/** Web Test Runner plugin: serve the library with that limit to every test. */
export function testWaitLimitPlugin() {
  return {
    name: 'test-wait-limit',
    transform(context) {
      if (context.path.endsWith('/@open-wc/testing-helpers/src/helpers.js')) {
        return { body: withTestWaitLimit(context.body) };
      }
      return undefined;
    },
  };
}
