import { REST_API_PREFIX } from '../api-path';
/** A single Overview load, never a shared or persistent response cache. */
interface Result {
  url: string;
  status: number;
  body: string;
  headers: Record<string, string>;
}

function key(url: string): string {
  const parsed = new URL(url, window.location.origin);
  parsed.searchParams.sort();
  return parsed.pathname + '?' + parsed.searchParams.toString();
}

export interface OverviewLoad {
  read(url: string, token: string): Promise<Response | null>;
  close(): void;
}

/** Overview reads no stream serves; they go straight to the network. */
export const STREAM_BYPASS = [
  'cost/timeseries',
  'audit-logs/grouped',
  'overview/pulse',
  'agents/discovery-extensions/state-counts',
  'agents/discovery-candidates',
];

let active: OverviewLoad | null = null;
let shell: OverviewLoad | null = null;

export function beginOverviewShell(): void {
  if (!['/console', '/console/'].includes(window.location.pathname)) return;
  if (shell || !localStorage.getItem('accessToken')) return;
  shell = createLoad(REST_API_PREFIX + '/overview/shell');
}

export function closeOverviewShell(): void {
  shell?.close();
  shell = null;
}

/** Writes and authentication changes make every snapshot a read of the past. */
export function invalidateOverviewLoads(): void {
  active?.close();
  closeOverviewShell();
}

export function readOverviewInput(
  url: string,
  token: string
): Promise<Response | null> | null {
  if (!['/console', '/console/'].includes(window.location.pathname)) {
    return null;
  }
  const parsed = new URL(url, window.location.origin);
  if (parsed.origin !== window.location.origin) return null;
  const path = parsed.pathname.replace(REST_API_PREFIX + '/', '');
  // These independent reads start immediately beside the bootstrap stream:
  // neither stream serves them, so waiting for a stream's manifest only to
  // learn that held them for nothing (the Fleet activity, Delivery and
  // Compliance cards sat behind the whole shell).
  if (STREAM_BYPASS.includes(path)) return null;
  const currentShell = shell;
  const currentLoad = active;
  if (!currentShell && !currentLoad) return null;
  return (async () => {
    const shellResult = await currentShell?.read(url, token);
    if (shellResult) return shellResult;
    return currentLoad?.read(url, token) ?? null;
  })();
}

export function beginOverviewLoad(
  params: {
    start_date: string;
    prior_start: string;
    prior_end: string;
    now: string;
  },
  phase: 'full' | 'gateway' = 'full'
): OverviewLoad {
  active?.close();
  active = createLoad(
    REST_API_PREFIX +
      '/overview/bootstrap?' +
      new URLSearchParams({
        ...params,
        phase,
        rate_limit_totals_only: 'true',
        ...(phase === 'full'
          ? {
              attributed_flows_only: 'true',
              defer_agent_estimates: 'true',
              defer_flow_breakdown: 'true',
              lean_lists: 'true',
            }
          : {}),
      })
  );
  return active;
}

function createLoad(endpoint: string): OverviewLoad {
  const token = localStorage.getItem('accessToken');
  const controller = new AbortController();
  const responses = new Map<string, Result>();
  const waiters = new Map<string, (result: Result | null) => void>();
  const pending = new Map<string, Promise<Result | null>>();
  const manifestKeys = new Set<string>();
  let closed = false;
  let resolveManifest!: () => void;
  const manifest = new Promise<void>((resolve) => {
    resolveManifest = resolve;
  });
  const finish = () => {
    closed = true;
    resolveManifest();
    for (const resolve of waiters.values()) resolve(null);
    waiters.clear();
  };
  const load: OverviewLoad = {
    async read(url, callerToken) {
      if (closed || !token || callerToken !== token) return null;
      await manifest;
      // Only inputs declared by this stream belong to its cancellation scope.
      // Keep keys (not response data) after close so pending callers can tell
      // unrelated ordinary reads from canceled snapshot reads.
      let input = key(url);
      if (!manifestKeys.has(input)) {
        // Older servers compute the full response. Join that
        // read only when every selector except the optional hint matches.
        const legacy = new URL(url, window.location.origin);
        const params = legacy.searchParams;
        const hint =
          legacy.pathname === REST_API_PREFIX + '/runtime-sessions'
            ? 'include_prompt_previews'
            : legacy.pathname === REST_API_PREFIX + '/approval-requests'
              ? 'include_total'
              : legacy.pathname ===
                  REST_API_PREFIX + '/account/gateway-usage/rate-limits'
                ? 'include_breakdown'
                : null;
        if (hint) {
          if (params.getAll(hint).join(',') !== 'false') return null;
          params.delete(hint);
        } else if (
          legacy.pathname ===
          REST_API_PREFIX + '/account/gateway-usage/summary'
        ) {
          const sections = params.getAll('breakdown');
          if (
            sections.join(',') === 'models,tool_invocations,days' ||
            (sections.length === 1 &&
              sections[0] === 'flows' &&
              params.get('attributed_flows_only') === 'true')
          ) {
            // A previous server dispatched both halves together. Only reuse
            // that exact manifest entry, retaining every date and scope filter.
            params.delete('breakdown');
            for (const section of [
              'models',
              'flows',
              'tool_invocations',
              'days',
            ])
              params.append('breakdown', section);
            params.set('attributed_flows_only', 'true');
            if (!manifestKeys.has(key(legacy.href)))
              params.delete('attributed_flows_only');
          } else if (
            params.get('defer_agent_estimates') === 'true' &&
            sections.length === 1 &&
            sections[0] === 'agents'
          )
            params.delete('defer_agent_estimates');
          else if (
            params.get('attributed_flows_only') === 'true' &&
            sections.includes('flows')
          )
            params.delete('attributed_flows_only');
          else return null;
        } else return null;
        input = key(legacy.href);
        if (!manifestKeys.has(input)) return null;
      }
      if (closed || callerToken !== localStorage.getItem('accessToken')) {
        throw new DOMException('Overview load canceled', 'AbortError');
      }
      const result = responses.get(input) ?? (await pending.get(input));
      if (closed || token !== localStorage.getItem('accessToken')) {
        throw new DOMException('Overview load canceled', 'AbortError');
      }
      return result
        ? new Response(result.body, {
            status: result.status,
            headers: result.headers,
          })
        : null;
    },
    close() {
      finish();
      controller.abort();
      responses.clear();
      pending.clear();
      if (active === load) active = null;
    },
  };
  void (async () => {
    try {
      const response = await fetch(endpoint, {
        headers: { Authorization: `Bearer ${token}` },
        signal: controller.signal,
        cache: 'no-store',
      });
      if (!response.ok || !response.body) return;
      const reader = response.body
        .pipeThrough(new TextDecoderStream())
        .getReader();
      let buffer = '';
      while (!closed) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buffer += chunk.value;
        let newline: number;
        while ((newline = buffer.indexOf('\n')) !== -1) {
          const line = JSON.parse(buffer.slice(0, newline)) as Result & {
            paths?: string[];
          };
          buffer = buffer.slice(newline + 1);
          if (line.paths) {
            for (const path of line.paths) {
              manifestKeys.add(key(path));
              pending.set(
                key(path),
                new Promise((resolve) => waiters.set(key(path), resolve))
              );
            }
            resolveManifest();
          } else {
            responses.set(key(line.url), line);
            waiters.get(key(line.url))?.(line);
            waiters.delete(key(line.url));
          }
        }
      }
    } catch {
      // Older deployments and interrupted streams use ordinary route reads.
    } finally {
      resolveManifest();
      for (const resolve of waiters.values()) resolve(null);
      waiters.clear();
    }
  })();
  return load;
}
