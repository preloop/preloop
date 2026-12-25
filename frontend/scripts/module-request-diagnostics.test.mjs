import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import test from 'node:test';
import {
  createModuleRequestDiagnostics,
  httpStatusBucket,
  isTestModuleRequest,
  netErrorBucket,
  UNKNOWN_NET_ERROR,
} from './module-request-diagnostics.mjs';

const request = (url, resourceType = 'script') => ({
  url: () => url,
  resourceType: () => resourceType,
});

test('only script requests to the local test server are relevant', () => {
  assert.equal(isTestModuleRequest(request('http://localhost:8000/src/a.test.ts')), true);
  assert.equal(isTestModuleRequest(request('http://127.0.0.1:9/src/b.js')), true);
  assert.equal(isTestModuleRequest(request('http://localhost:8000/api/v1/x')), false);
  assert.equal(isTestModuleRequest(request('http://localhost:8000/a.ts', 'fetch')), false);
  assert.equal(isTestModuleRequest(request('https://example.com/a.js')), false);
  assert.equal(isTestModuleRequest(request('data:text/javascript,1')), false);
  assert.equal(isTestModuleRequest(request('not a url')), false);
});

test('failure text maps onto the bounded list and never echoes input', () => {
  assert.equal(netErrorBucket('net::ERR_CONNECTION_RESET'), 'net::ERR_CONNECTION_RESET');
  assert.equal(netErrorBucket('net::ERR_EMPTY_RESPONSE at http://localhost:1/x'), 'net::ERR_EMPTY_RESPONSE');
  for (const text of ['net::ERR_SECRET_jane@example.com', 'http://localhost:1/x', '', undefined, 42]) {
    assert.equal(netErrorBucket(text), UNKNOWN_NET_ERROR);
  }
});

test('HTTP failures are counted by status class only', () => {
  assert.equal(httpStatusBucket(200), null);
  assert.equal(httpStatusBucket(304), null);
  assert.equal(httpStatusBucket(404), 'http_4xx');
  assert.equal(httpStatusBucket(503), 'http_5xx');
  assert.equal(httpStatusBucket(999), 'http_other');
  assert.equal(httpStatusBucket(undefined), null);
});

test('reporter prints one aggregate line, and nothing when clean', () => {
  const lines = [];
  const log = console.log;
  console.log = line => lines.push(line);
  try {
    createModuleRequestDiagnostics().reporter().stop();
    assert.deepEqual(lines, []);
    const diagnostics = createModuleRequestDiagnostics();
    const handlers = {};
    diagnostics.observe({ on: (event, fn) => { handlers[event] = fn; } });
    const failed = { ...request('http://localhost:1/src/x.ts?q=secret'), failure: () => ({ errorText: 'boom /src/x.ts' }) };
    handlers.requestfailed(failed);
    diagnostics.reporter().stop();
    assert.deepEqual(lines, [`PRELOOP_MODULE_REQUEST_FAILURES {"${UNKNOWN_NET_ERROR}":1}`]);
  } finally {
    console.log = log;
  }
});

const observed = () => {
  const diagnostics = createModuleRequestDiagnostics();
  const handlers = {};
  diagnostics.observe({ on: (event, fn) => { handlers[event] = fn; } });
  return { diagnostics, handlers };
};
const failing = (url, errorText, resourceType = 'script') => ({
  ...request(url, resourceType),
  failure: () => (errorText === undefined ? null : { errorText }),
});
const answered = (req, status) => ({ status: () => status, request: () => req });

test('an HTTP error and its follow-up abort count once, by status class', () => {
  const { diagnostics, handlers } = observed();
  const missing = failing('http://localhost:1/src/missing.ts', 'net::ERR_ABORTED');
  handlers.response(answered(missing, 404));
  handlers.requestfailed(missing);
  handlers.requestfailed(missing);
  const broken = failing('http://localhost:1/src/broken.ts', 'net::ERR_ABORTED');
  handlers.response(answered(broken, 502));
  handlers.requestfailed(broken);
  handlers.response(answered(request('http://localhost:1/src/ok.ts'), 200));
  assert.deepEqual(diagnostics.summary(), { http_4xx: 1, http_5xx: 1 });
});

test('network failures count by bounded type; other requests are ignored', () => {
  const { diagnostics, handlers } = observed();
  handlers.requestfailed(failing('http://localhost:1/src/a.ts', 'net::ERR_CONNECTION_RESET'));
  handlers.requestfailed(failing('http://127.0.0.1:1/src/b.ts', 'net::ERR_EMPTY_RESPONSE'));
  handlers.requestfailed(failing('http://localhost:1/src/c.ts', 'net::ERR_NEW_KIND'));
  handlers.requestfailed(failing('http://localhost:1/src/d.ts', undefined));
  handlers.requestfailed(failing('http://localhost:1/api/v1/x', 'net::ERR_FAILED'));
  handlers.requestfailed(failing('https://example.com/a.js', 'net::ERR_FAILED'));
  handlers.requestfailed(failing('http://localhost:1/data.json', 'net::ERR_FAILED', 'fetch'));
  handlers.response(answered(request('http://localhost:1/api/v1/x'), 500));
  handlers.response(answered(request('http://localhost:1/x.css', 'stylesheet'), 404));
  assert.deepEqual(diagnostics.summary(), {
    'net::ERR_CONNECTION_RESET': 1,
    'net::ERR_EMPTY_RESPONSE': 1,
    [UNKNOWN_NET_ERROR]: 2,
  });
});

test('pages share one aggregate and the line carries no request details', () => {
  const lines = [];
  const log = console.log;
  console.log = line => lines.push(line);
  try {
    const diagnostics = createModuleRequestDiagnostics();
    for (const port of [4100, 4200]) {
      const handlers = {};
      diagnostics.observe({ on: (event, fn) => { handlers[event] = fn; } });
      handlers.requestfailed(failing(
        `http://localhost:${port}/src/jane-doe.test.ts?token=secret`,
        'net::ERR_CONNECTION_RESET at http://localhost/jane-doe',
      ));
    }
    diagnostics.reporter().stop();
    assert.deepEqual(lines, ['PRELOOP_MODULE_REQUEST_FAILURES {"net::ERR_CONNECTION_RESET":2}']);
    for (const text of ['jane', 'secret', 'localhost', '4100', '/src']) {
      assert.equal(lines[0].includes(text), false);
    }
  } finally {
    console.log = log;
  }
});

test('a page that lost a module to a network change is known by its session', () => {
  const diagnostics = createModuleRequestDiagnostics();
  const open = id => {
    const handlers = {};
    diagnostics.observe({
      on: (event, fn) => { handlers[event] = fn; },
      url: () => `http://localhost:1/?wtr-session-id=${id}`,
    });
    return handlers;
  };
  open('changed').requestfailed(failing('http://localhost:1/src/a.ts', 'net::ERR_NETWORK_CHANGED'));
  open('aborted').requestfailed(failing('http://localhost:1/src/a.ts', 'net::ERR_ABORTED'));
  open('stub').requestfailed(failing('http://localhost:1/api/v1/x', 'net::ERR_NETWORK_CHANGED'));
  assert.equal(diagnostics.lostModule('changed'), true);
  assert.equal(diagnostics.lostModule('aborted'), false);
  assert.equal(diagnostics.lostModule('stub'), false);
  assert.equal(diagnostics.lostModule(undefined), false);
});
