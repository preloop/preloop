// Real Chromium check of the retry-pass module relay (#3238). Fully offline:
// only the local fixture server answers. A loopback interface change cannot be
// induced safely, so a controlled stand-in breaks Chromium's own resolution of
// `localhost` in this test browser only; Playwright's relay fetch still
// reaches the fixture. Run with `npm run test:module-diagnostics`.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import test from 'node:test';
import { chromium } from 'playwright';
import { createModuleRequestDiagnostics } from './module-request-diagnostics.mjs';
import { relayOrigin, relayTestModules } from './module-relay.mjs';

const MODULES = {
  '/ok.js': 'export default "ok";',
  '/assert.js': 'throw new Error("expected 1 to equal 2");',
};

function fixtureServer(seen) {
  return createServer((req, res) => {
    const path = req.url.split('?')[0];
    seen.push(path);
    if (path === '/') {
      res.writeHead(200, { 'content-type': 'text/html' });
      return res.end('<!doctype html><title>fixture</title>');
    }
    if (path === '/redirect.js') {
      res.writeHead(302, { location: '/ok.js' });
      return res.end();
    }
    if (path === '/server-error.js') {
      res.writeHead(500, { 'content-type': 'text/plain' });
      return res.end('boom');
    }
    if (MODULES[path]) {
      res.writeHead(200, { 'content-type': 'text/javascript', 'x-fixture': 'served' });
      return res.end(MODULES[path]);
    }
    res.writeHead(404);
    res.end();
  });
}

async function scenario({ relay, brokenTransport }) {
  const seen = [];
  const server = fixtureServer(seen);
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = relayOrigin({ protocol: 'http:', hostname: 'localhost', port: server.address().port });
  const browser = await chromium.launch(brokenTransport
    ? { args: ['--host-resolver-rules=MAP localhost ~NOTFOUND'] }
    : {});
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    // Keep the fixture offline: nothing off this exact origin may leave.
    await page.route(url => url.origin !== origin, route => route.abort('connectionreset'));
    if (brokenTransport) {
      // The page document itself is not relayed; serve it so the page exists.
      await page.route(`${origin}/`, route => route.fulfill({
        contentType: 'text/html', body: '<!doctype html><title>fixture</title>',
      }));
    }
    const diagnostics = createModuleRequestDiagnostics();
    diagnostics.observe(page);
    const statuses = {};
    page.on('response', response => {
      statuses[new URL(response.url()).pathname] = response.status();
    });
    if (relay) await relayTestModules(page, origin);
    await page.goto(`${origin}/`);
    const results = await page.evaluate(async () => {
      const out = {};
      for (const path of ['/ok.js', '/assert.js', '/missing.js', '/server-error.js', '/redirect.js']) {
        try {
          out[path] = (await import(path)).default;
        } catch (error) {
          out[path] = `${error.name}: ${error.message.replace(/http:\/\/[^/]+/, '')}`;
        }
      }
      try {
        out.fetch = (await fetch('/ok.js')).status;
      } catch (error) {
        out.fetch = `${error.name}`;
      }
      return out;
    });
    return { results, statuses, seen, failures: diagnostics.summary() };
  } finally {
    await browser.close();
    server.close();
  }
}

const IMPORT_FAILED = path => `TypeError: Failed to fetch dynamically imported module: ${path}`;

test('without a transport failure the relay changes no outcome', async () => {
  const plain = await scenario({ relay: false, brokenTransport: false });
  const relayed = await scenario({ relay: true, brokenTransport: false });
  assert.deepEqual(relayed.results, plain.results);
  assert.deepEqual(plain.results, {
    '/ok.js': 'ok',
    '/assert.js': 'Error: expected 1 to equal 2',
    '/missing.js': IMPORT_FAILED('/missing.js'),
    '/server-error.js': IMPORT_FAILED('/server-error.js'),
    '/redirect.js': 'ok',
    fetch: 200,
  });
  // HTTP errors keep their status, and the diagnostics count them the same.
  assert.equal(relayed.statuses['/missing.js'], 404);
  assert.equal(relayed.statuses['/server-error.js'], 500);
  assert.deepEqual(relayed.failures, plain.failures);
  assert.deepEqual(relayed.failures, { http_4xx: 1, http_5xx: 1 });
  // The relay does not follow the redirect: Chromium does, as before.
  assert.equal(relayed.statuses['/redirect.js'], 302);
});

test('a broken browser transport fails modules without the relay', async () => {
  const { results } = await scenario({ relay: false, brokenTransport: true });
  assert.equal(results['/ok.js'], IMPORT_FAILED('/ok.js'));
  assert.equal(results['/assert.js'], IMPORT_FAILED('/assert.js'));
  assert.equal(results.fetch, 'TypeError');
});

test('the relay serves the same module responses over a broken browser transport', async () => {
  const { results, statuses, seen } = await scenario({ relay: true, brokenTransport: true });
  assert.equal(results['/ok.js'], 'ok');
  assert.equal(results['/assert.js'], 'Error: expected 1 to equal 2');
  assert.equal(results['/missing.js'], IMPORT_FAILED('/missing.js'));
  assert.equal(results['/server-error.js'], IMPORT_FAILED('/server-error.js'));
  assert.equal(statuses['/server-error.js'], 500);
  // The relay hands Chromium the 302 as received and never follows it, so the
  // redirect stays Chromium's own request and is not protected (the test
  // server does not redirect module scripts).
  assert.equal(statuses['/redirect.js'], 302);
  assert.equal(results['/redirect.js'], IMPORT_FAILED('/redirect.js'));
  // Application fetches are never relayed: they still use Chromium's transport.
  assert.equal(results.fetch, 'TypeError');
  // No retries: each module path reached the server exactly once.
  for (const path of ['/ok.js', '/assert.js', '/missing.js', '/server-error.js', '/redirect.js']) {
    assert.equal(seen.filter(entry => entry === path).length, 1, path);
  }
});
