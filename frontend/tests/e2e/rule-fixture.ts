import type { Page } from '@playwright/test';

/** Synthetic console data with a stateful rule API and no external traffic. */
export async function ruleFixture(
  page: Page,
  count = 1
): Promise<Record<string, unknown>[]> {
  const saved: Record<string, unknown>[] = [];
  const now = new Date().toISOString();
  const server = {
    id: 'documents',
    name: 'Documents',
    status: 'active',
    auth_type: 'none',
    transport: 'http',
    url: 'https://example.com/tools',
    created_at: now,
  };
  const tool = {
    name: 'update_record',
    source: 'mcp',
    source_id: server.id,
    source_name: server.name,
    description: 'Update a record in the selected collection.',
    read_only_hint: false,
    schema: {
      properties: { collection: { type: 'string' }, size: { type: 'integer' } },
    },
    config_id: 'records',
    is_enabled: true,
    is_supported: true,
    access_rules: saved,
  };
  const tools = [
    tool,
    ...Array.from({ length: count - 1 }, (_, i) => ({
      ...tool,
      name: 'read_record_' + i,
      config_id: 'read-' + i,
      read_only_hint: true,
      access_rules: [],
    })),
  ];
  const args = { collection: 'Invoices', size: 24 };
  const approval = {
    id: 'review',
    tool_name: tool.name,
    tool_configuration_id: tool.config_id,
    tool_args: args,
    status: 'pending',
    requested_at: now,
    created_at: now,
    expires_at: null,
    server_name: server.name,
  };
  const activity = {
    id: 'activity',
    timestamp: now,
    resource_id: tool.name,
    action: 'tool_call',
    resource_type: 'tool',
    status: 'success',
    details: {
      tool_name: tool.name,
      tool_args: args,
      mcp_server_name: server.name,
    },
  };
  await page.addInitScript(() => {
    localStorage.setItem('theme', 'dark');
    localStorage.setItem('accessToken', 'test');
  });
  await page.routeWebSocket('**/*', () => {});
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (!['127.0.0.1', 'localhost'].includes(url.hostname))
      return route.abort();
    if (!url.pathname.startsWith('/api/')) return route.continue();
    const path = url.pathname.replace(/^\/api\/(v1\/)?/, '');
    const json = (data: unknown) => route.fulfill({ json: data });
    if (
      path === 'tool-configurations/records/access-rules' &&
      request.method() === 'POST'
    ) {
      const rule = { ...request.postDataJSON(), id: 'saved', priority: 0 };
      saved.push(rule);
      return json(rule);
    }
    if (path === 'access-rules/saved' && request.method() === 'PUT') {
      return json(Object.assign(saved[0], request.postDataJSON()));
    }
    if (path === 'access-rules/saved' && request.method() === 'DELETE') {
      saved.splice(0, 1);
      return route.fulfill({ status: 204 });
    }
    if (path === 'policies/export')
      return route.fulfill({
        body: 'version: "1.0"\ndefaults:\n  unknown_tools: deny\n',
      });
    const responses: Record<string, unknown> = {
      'auth/users/me': {
        id: 'viewer',
        account_id: 'workspace',
        is_superuser: true,
        permissions: null,
        email_verified: true,
        username: 'Editor',
        is_active: true,
      },
      features: { features: { policy_simulation: true }, plugins: [] },
      tools: tools,
      'tools/summary': tools,
      'tools/rules': tools,
      'mcp-servers': [server],
      'approval-workflows': [
        {
          id: 'reviewers',
          name: 'Review team',
          is_default: true,
          timeout_seconds: 300,
        },
      ],
      'account/governance-defaults': { defaults: {}, mcp_default: 'deny' },
      'policies/model-io-rules': { rules: [] },
      'policies/versions': { versions: [], total: 0 },
      'policies/evaluate': {
        decision: 'deny',
        matched_rule: 'draft-1',
        checked_rules: [{ id: 'draft-1', matched: true }],
      },
      'approval-requests':
        url.searchParams.get('status') === 'pending' ? [approval] : [],
      'approval-requests/review': approval,
      'approval-requests/stats': { pending: 1, approved: 0, declined: 0 },
      'audit-logs/grouped': {
        groups: [
          { primary_event: activity, outcome: 'success', sub_events: [] },
        ],
        total: 1,
      },
      'audit-logs/activity': activity,
      users: { users: [] },
    };
    return json(responses[path] ?? []);
  });
  return saved;
}
