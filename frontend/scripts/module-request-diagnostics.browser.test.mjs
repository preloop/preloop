// Real Chromium check of the module request diagnostics (#3238). It needs a
// Playwright Chromium, so it runs on its own (`npm run test:module-diagnostics`)
// and not in the browser-independent `test:config`. Fully offline: only the
// local fixture server answers; every other request is aborted.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import test from 'node:test';
import { chromium } from 'playwright';
import { createModuleRequestDiagnostics } from './module-request-diagnostics.mjs';

// A destroyed socket surfaces under one of these names depending on platform.
const DISCONNECTS = new Set([
  'net::ERR_EMPTY_RESPONSE',
  'net::ERR_CONNECTION_RESET',
  'net::ERR_CONNECTION_CLOSED',
]);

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
  let browser;
  try {
    const origin = `http://127.0.0.1:${server.address().port}`;
    browser = await chromium.launch();
    const page = await browser.newPage();
    // Keep the fixture offline: anything off this exact origin is aborted.
    await page.route(url => url.origin !== origin, route => route.abort('connectionreset'));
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
    const counted = diagnostics.summary();
    const disconnects = Object.keys(counted).filter(name => DISCONNECTS.has(name));
    assert.equal(disconnects.length, 1, JSON.stringify(counted));
    assert.deepEqual(counted, { http_4xx: 1, [disconnects[0]]: 1 });
  } finally {
    await browser?.close();
    await new Promise(resolve => server.close(resolve));
  }
});
