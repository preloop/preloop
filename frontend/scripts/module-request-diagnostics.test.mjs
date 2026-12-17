import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import test from 'node:test';
import { chromium } from 'playwright';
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

test('a real offline Chromium page reports only local module failures', async () => {
  const server = createServer((req, res) => {
    if (req.url === '/reset.js') return req.socket.destroy();
    if (req.url === '/ok.js') {
      res.writeHead(200, { 'content-type': 'text/javascript' });
      return res.end('export default 1;');
    }
    if (req.url === '/') {
      res.writeHead(200, { 'content-type': 'text/html' });
      return res.end('<!doctype html><title>fixture</title>');
    }
    res.writeHead(404);
    res.end();
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    // Keep the fixture offline: anything off the loopback server is aborted.
    await page.route(url => !url.href.startsWith(origin), route => route.abort('connectionreset'));
    const diagnostics = createModuleRequestDiagnostics();
    diagnostics.observe(page);
    await page.goto(`${origin}/`);
    await page.evaluate(async () => {
      const load = url => import(url).catch(() => null);
      await load('/ok.js');
      await load('/missing.js');
      await load('/reset.js');
      await load('/api/v1/stub.js');
      await load('https://example.com/remote.js');
      await fetch('/missing-data.json').catch(() => null);
    });
    assert.deepEqual(diagnostics.summary(), {
      'http_4xx': 1,
      'net::ERR_EMPTY_RESPONSE': 1,
    });
  } finally {
    await browser.close();
    server.close();
  }
});
