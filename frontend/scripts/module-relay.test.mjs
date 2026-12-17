import assert from 'node:assert/strict';
import test from 'node:test';
import { isRelayedRequest, relayOrigin, relayRoute } from './module-relay.mjs';

const origin = 'http://localhost:8000';
const request = (url, { method = 'GET', type = 'script', navigation = false } = {}) => ({
  url: () => url,
  method: () => method,
  resourceType: () => type,
  isNavigationRequest: () => navigation,
});

test('the relay origin is the exact loopback http test server or nothing', () => {
  assert.equal(relayOrigin({ protocol: 'http:', hostname: 'localhost', port: 8000 }), origin);
  assert.equal(relayOrigin({ protocol: 'http:', hostname: '127.0.0.1', port: 9 }), 'http://127.0.0.1:9');
  for (const config of [
    { protocol: 'https:', hostname: 'localhost', port: 8000 },
    { protocol: 'http:', hostname: 'example.com', port: 8000 },
    { protocol: 'http:', hostname: 'localhost', port: 0 },
    { protocol: 'http:', hostname: 'localhost', port: undefined },
    { protocol: 'http:', hostname: 'localhost', port: '8000' },
    undefined,
  ]) {
    assert.equal(relayOrigin(config), null);
  }
});

test('only module script GETs from the exact origin are relayed', () => {
  assert.equal(isRelayedRequest(request(`${origin}/src/a.test.ts`), origin), true);
  assert.equal(isRelayedRequest(request(`${origin}/node_modules/x.js?wds-import-map=0`), origin), true);
  const rejected = [
    request(`${origin}/src/a.ts`, { method: 'POST' }),
    request(`${origin}/src/a.ts`, { type: 'fetch' }),
    request(`${origin}/src/a.ts`, { type: 'document', navigation: true }),
    request(`${origin}/src/a.ts`, { navigation: true }),
    request(`${origin}/api/v1/x`),
    request('http://localhost:8001/src/a.ts'),
    request('http://127.0.0.1:8000/src/a.ts'),
    request('https://localhost:8000/src/a.ts'),
    request('https://example.com/a.js'),
    request('ws://localhost:8000/socket', { type: 'websocket' }),
    request('not a url'),
    request(`${origin}/api`),
    request(`${origin}/api/`),
    request('http://user:secret@localhost:8000/src/a.ts'),
    request('http://user@localhost:8000/src/a.ts'),
    request('http://:secret@localhost:8000/src/a.ts'),
  ];
  for (const candidate of rejected) assert.equal(isRelayedRequest(candidate, origin), false);
  assert.equal(isRelayedRequest(request(`${origin}/src/a.ts`), null), false);
});

// A mock Playwright route that counts every transport decision.
function mockRoute(candidate, fetchResult) {
  const calls = { fetch: 0, fallback: 0, abort: 0, fulfill: 0, fetchOptions: [], fulfilled: [] };
  return {
    calls,
    request: () => candidate,
    fetch: async options => {
      calls.fetch += 1;
      calls.fetchOptions.push(options);
      if (fetchResult instanceof Error) throw fetchResult;
      return fetchResult;
    },
    fallback: async () => {
      calls.fallback += 1;
    },
    abort: async () => {
      calls.abort += 1;
    },
    fulfill: async ({ response }) => {
      calls.fulfill += 1;
      calls.fulfilled.push(response);
    },
  };
}

test('a failed relay fetch aborts and never falls back to a second request', async () => {
  const route = mockRoute(request(`${origin}/src/a.test.ts`), new Error('socket hang up'));
  await relayRoute(route, origin);
  assert.deepEqual(
    { fetch: route.calls.fetch, fallback: route.calls.fallback, abort: route.calls.abort, fulfill: route.calls.fulfill },
    { fetch: 1, fallback: 0, abort: 1, fulfill: 0 },
  );
  assert.deepEqual(route.calls.fetchOptions, [{ maxRedirects: 0, maxRetries: 0 }]);
});

test('every relayed status is handed over as received, once', async () => {
  for (const status of [200, 302, 304, 404, 500]) {
    const response = { status: () => status };
    const route = mockRoute(request(`${origin}/src/a.test.ts`), response);
    await relayRoute(route, origin);
    assert.equal(route.calls.fetch, 1);
    assert.equal(route.calls.fulfill, 1);
    assert.equal(route.calls.fallback, 0);
    assert.equal(route.calls.abort, 0);
    assert.equal(route.calls.fulfilled[0], response);
  }
});

test('excluded requests fall back before any relay attempt', async () => {
  for (const candidate of [
    request(`${origin}/api`),
    request(`${origin}/api/`),
    request(`${origin}/api/v1/x`),
    request('http://user:secret@localhost:8000/src/a.ts'),
    request('http://localhost:8001/src/a.ts'),
    request('https://example.com/a.js'),
    request(`${origin}/src/a.ts`, { type: 'fetch' }),
    request(`${origin}/src/a.ts`, { method: 'POST' }),
  ]) {
    const route = mockRoute(candidate, new Error('must not be fetched'));
    await relayRoute(route, origin);
    assert.equal(route.calls.fetch, 0);
    assert.equal(route.calls.fallback, 1);
    assert.equal(route.calls.abort, 0);
    assert.equal(route.calls.fulfill, 0);
  }
  const route = mockRoute(request(`${origin}/src/a.ts`), new Error('must not be fetched'));
  await relayRoute(route, null);
  assert.equal(route.calls.fetch, 0);
  assert.equal(route.calls.fallback, 1);
});
