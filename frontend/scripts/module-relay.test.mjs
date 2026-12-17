import assert from 'node:assert/strict';
import test from 'node:test';
import { isRelayedRequest, relayOrigin } from './module-relay.mjs';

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
  ];
  for (const candidate of rejected) assert.equal(isRelayedRequest(candidate, origin), false);
  assert.equal(isRelayedRequest(request(`${origin}/src/a.ts`), null), false);
});
