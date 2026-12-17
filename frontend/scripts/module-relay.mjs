// Retry-pass relay for local test module scripts (#3238).
//
// Chromium cancels in-flight loopback requests with ERR_NETWORK_CHANGED when
// the host's interfaces change. In the transport retry pass only, the test
// server's own ES module scripts are fetched by Playwright (outside Chromium's
// network stack) and handed to the page as received: same status, headers and
// body, no redirects followed, no retries, nothing cached or synthesised.
// Every other request (documents, API stubs, application fetches, websockets,
// other origins) is left to Chromium untouched.

const loopbackHosts = new Set(['localhost', '127.0.0.1', '[::1]']);

/** The env marker the CI wrapper sets on its transport retry pass only. */
export const MODULE_RELAY_ENV = 'PRELOOP_CI_MODULE_RELAY';

/**
 * Exact test server origin a relay may serve, or null when unsupported.
 *
 * @param {{protocol?: string, hostname?: string, port?: number}} config
 * @returns {string | null}
 */
export function relayOrigin(config) {
  const { protocol, hostname, port } = config ?? {};
  if (protocol !== 'http:' || !loopbackHosts.has(hostname)) return null;
  if (!Number.isInteger(port) || port <= 0 || port > 65535) return null;
  return `http://${hostname}:${port}`;
}

/** True only for a GET of a module script from the exact test server origin. */
export function isRelayedRequest(request, origin) {
  if (!origin || request.method() !== 'GET') return false;
  if (request.resourceType() !== 'script' || request.isNavigationRequest()) {
    return false;
  }
  let url;
  try {
    url = new URL(request.url());
  } catch {
    return false;
  }
  return url.origin === origin && !url.pathname.startsWith('/api/');
}

/**
 * Relay the test server's module scripts on one page; other requests fall back.
 *
 * A relay fetch error also falls back, so Chromium makes the request itself
 * and any failure surfaces exactly as it would without the relay.
 */
export async function relayTestModules(page, origin) {
  if (!origin) return page;
  await page.route(url => url.origin === origin, async route => {
    if (!isRelayedRequest(route.request(), origin)) return route.fallback();
    let response;
    try {
      response = await route.fetch({ maxRedirects: 0, maxRetries: 0 });
    } catch {
      return route.fallback();
    }
    return route.fulfill({ response });
  });
  return page;
}
