import { visibleLine } from './visible-text';
import type { ReactiveControllerHost } from 'lit';
import { getConsoleReaderIdentity } from './console-auth-identity';

let prefixedReader: string | null = null;
const observers = new Set<ReactiveControllerHost>();

/** Scope the display preference to the signed-in membership. */
export function setBuiltinPrefix(enabled: boolean): void {
  const next = enabled ? getConsoleReaderIdentity() : null;
  if (prefixedReader === next) return;
  prefixedReader = next;
  for (const host of observers) host.requestUpdate();
}

/** Refresh mounted lists after a confirmed settings change or profile read. */
export function observeToolLabels(host: ReactiveControllerHost): void {
  host.addController({
    hostConnected: () => observers.add(host),
    hostDisconnected: () => observers.delete(host),
  });
}

/**
 * Only labels use this spelling. Links, configuration and rules use name.
 * Hidden characters are written out: an agent can name a tool of its own.
 */
export function toolLabel(tool: { name: string; source?: string }): string {
  return visibleLine(
    tool.source === 'builtin' &&
      prefixedReader &&
      prefixedReader === getConsoleReaderIdentity() &&
      tool.name &&
      !tool.name.startsWith('preloop_')
      ? 'preloop_' + tool.name
      : tool.name
  );
}

/**
 * The name rules, filters and links know a held call's tool by. A tool that is
 * not Preloop's but is named like one of Preloop's asking tools is shown as
 * `mcp/ask_user`, and its own name is in `called_name`.
 */
export function calledTool(request: {
  tool_name: string;
  called_name?: string | null;
}): string {
  return request.called_name ?? request.tool_name;
}

/** Older call records identify the built-in server by its gateway name. */
export function callLabel(
  call: {
    tool_name?: string | null;
    tool_source?: string | null;
    server_name?: string | null;
  },
  fallback = ''
): string {
  return toolLabel({
    name: call.tool_name || fallback,
    source:
      call.tool_source ??
      (call.server_name === 'preloop-mcp' ? 'builtin' : undefined),
  });
}

export function inboxToolLabel(evidence: {
  tool: string;
  tool_source?: string | null;
  server?: string | null;
}): string {
  return callLabel({
    tool_name: evidence.tool,
    tool_source: evidence.tool_source,
    server_name: evidence.server,
  });
}
