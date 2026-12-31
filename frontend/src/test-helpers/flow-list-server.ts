/**
 * Answers the flow list reads as the server does: it filters, sorts and then
 * pages, and the total travels in a header. The page relies on all four, so a
 * stub that returns every flow to every request proves nothing about it.
 */
export interface ListedFlow {
  id: string;
  name: string;
  description?: string | null;
  is_enabled?: boolean;
  agent_type?: string;
  source_preset_id?: string | null;
  execution_stats?: Record<string, any> | null;
}

/** @returns The answer to `/flows/summary` or `/flows/lookup?purpose=select`. */
export function flowListResponse(
  flows: readonly ListedFlow[],
  url: URL
): Response {
  const query = url.searchParams;
  const limit = Number(query.get('limit') ?? 100);
  const skip = Number(query.get('skip') ?? 0);
  if (limit > 500) return Response.json({}, { status: 422 });
  const search = (query.get('search') ?? '').toLowerCase();
  const types = query.getAll('type');
  const statuses = query.getAll('status');
  const statusOf = (flow: ListedFlow): string =>
    flow.is_enabled === false ? 'paused' : 'enabled';
  const matched = flows.filter(
    (flow) =>
      [flow.name, flow.description ?? '', statusOf(flow)].some((field) =>
        field.toLowerCase().includes(search)
      ) &&
      (!types.length || types.includes(flow.source_preset_id ?? 'custom')) &&
      (!statuses.length ||
        statuses.some((status) =>
          status === 'failing'
            ? flow.execution_stats?.failed > 0
            : status === statusOf(flow)
        ))
  );
  const value = (flow: ListedFlow, key: string): string | number => {
    if (key === 'flow') return flow.name.toLowerCase();
    if (key === 'status') return statusOf(flow);
    if (key === 'last_run')
      return Date.parse(flow.execution_stats?.last_run_at ?? '') || 0;
    return flow.execution_stats?.[key] ?? 0;
  };
  const sort = query.getAll('sort');
  matched.sort((a, b) => {
    for (const entry of sort) {
      const key = entry.replace('-', '');
      const [x, y] = [value(a, key), value(b, key)];
      if (x !== y) return (x < y ? -1 : 1) * (entry === key ? 1 : -1);
    }
    return 0;
  });
  const page = matched.slice(skip, skip + limit);
  return Response.json(
    url.pathname.endsWith('/lookup')
      ? page.map(({ id, name, is_enabled = true, agent_type = 'codex' }) => ({
          id,
          name,
          is_enabled,
          agent_type,
        }))
      : page,
    { headers: { 'X-Total-Count': String(matched.length) } }
  );
}
