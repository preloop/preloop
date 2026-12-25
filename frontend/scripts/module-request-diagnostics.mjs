// Aggregate counts of failed test-server module requests, by bounded type.
//
// Only Chromium net::ERR_* names from a fixed list and HTTP status classes are
// recorded. URLs, paths, ports, headers, bodies and messages are never kept.
// The runner's random session IDs of affected pages stay in memory only.

export const KNOWN_NET_ERRORS = Object.freeze([
  'net::ERR_ABORTED',
  'net::ERR_ACCESS_DENIED',
  'net::ERR_ADDRESS_UNREACHABLE',
  'net::ERR_CONNECTION_ABORTED',
  'net::ERR_CONNECTION_CLOSED',
  'net::ERR_CONNECTION_FAILED',
  'net::ERR_CONNECTION_REFUSED',
  'net::ERR_CONNECTION_RESET',
  'net::ERR_CONTENT_LENGTH_MISMATCH',
  'net::ERR_EMPTY_RESPONSE',
  'net::ERR_FAILED',
  'net::ERR_INCOMPLETE_CHUNKED_ENCODING',
  'net::ERR_INSUFFICIENT_RESOURCES',
  'net::ERR_INVALID_HTTP_RESPONSE',
  'net::ERR_NETWORK_CHANGED',
  'net::ERR_SOCKET_NOT_CONNECTED',
  'net::ERR_TIMED_OUT',
]);
export const UNKNOWN_NET_ERROR = 'net::unknown';

const knownErrors = new Set(KNOWN_NET_ERRORS);
const loopbackHosts = new Set(['localhost', '127.0.0.1', '[::1]']);

/** True for a script request to the local test server, not its API stubs. */
export function isTestModuleRequest(request) {
  if (request.resourceType() !== 'script') return false;
  let url;
  try {
    url = new URL(request.url());
  } catch {
    return false;
  }
  return url.protocol === 'http:' && loopbackHosts.has(url.hostname) &&
    !url.pathname.startsWith('/api/');
}

/** Map Playwright's failure text onto the bounded list, never echoing it. */
export function netErrorBucket(errorText) {
  const name = typeof errorText === 'string' ? errorText.trim().split(/\s/)[0] : '';
  return knownErrors.has(name) ? name : UNKNOWN_NET_ERROR;
}

/** HTTP status class for a failed module response, or null when it succeeded. */
export function httpStatusBucket(status) {
  if (!Number.isInteger(status) || status < 400) return null;
  return status < 500 ? 'http_4xx' : status < 600 ? 'http_5xx' : 'http_other';
}

/** The test runner's session ID of a page, or null for any other page. */
function sessionId(page) {
  try {
    return new URL(page.url()).searchParams.get('wtr-session-id');
  } catch {
    return null;
  }
}

export function createModuleRequestDiagnostics() {
  const counts = new Map();
  const add = bucket => counts.set(bucket, (counts.get(bucket) ?? 0) + 1);
  const changedSessions = new Set();
  const summary = () =>
    Object.fromEntries([...counts].sort(([a], [b]) => a.localeCompare(b)));
  return {
    /** Listen on one test page; only relevant module requests are counted. */
    observe(page) {
      // Chromium also fails a module with ERR_ABORTED after an HTTP error
      // response; count that request once, under its status class.
      const httpFailed = new WeakSet();
      page.on('response', response => {
        const bucket = httpStatusBucket(response.status());
        const request = response.request();
        if (bucket && isTestModuleRequest(request)) {
          httpFailed.add(request);
          add(bucket);
        }
      });
      page.on('requestfailed', request => {
        if (httpFailed.has(request) || !isTestModuleRequest(request)) return;
        const bucket = netErrorBucket(request.failure()?.errorText);
        add(bucket);
        if (bucket === 'net::ERR_NETWORK_CHANGED') {
          const session = sessionId(page);
          if (session) changedSessions.add(session);
        }
      });
      return page;
    },
    /** Whether this test page lost a module script to a network change. */
    lostModule: session => changedSessions.has(session),
    /** Sorted bucket counts; empty when nothing failed. */
    summary,
    /** WTR reporter printing one aggregate line, only when something failed. */
    reporter() {
      return {
        stop: () => {
          const counted = summary();
          if (Object.keys(counted).length) {
            console.log(`PRELOOP_MODULE_REQUEST_FAILURES ${JSON.stringify(counted)}`);
          }
        },
      };
    },
  };
}
