/** Synthetic capabilities, identity and navigation for a route walk. */
const CAPABILITIES = [
  'fleet_coverage',
  'multi_account',
  'account_hierarchy',
  'resource_sharing',
  'resource_access',
  'abac_rules',
  'chat_connections',
  'cloud_support',
  'anthropic_inference_hooks',
  'governance_review',
  'weekly_work_value',
  'runner_sharing',
];

export function sweepApi(modern: boolean): (pathname: string) => unknown {
  const scope = 'csp-sweep';
  return (pathname) => {
    switch (pathname) {
      case '/api/v1/features':
        return {
          edition: 'oss',
          features: {
            registration: true,
            ...Object.fromEntries(CAPABILITIES.map((name) => [name, true])),
          },
        };
      case '/api/v1/auth/users/me':
        return { id: 'user', account_id: 'account', permissions: null };
      case '/api/v1/console/me':
        return {
          scope,
          revision: '1',
          impersonating: false,
          new_console: modern,
          // Every visit is already saved, so no page needs to update the fixture.
          revealed: [
            'agents',
            'people',
            'devices',
            'tools',
            'models',
            'rules',
            'flows',
            'runs',
            'sessions',
            'spend',
            'reports',
          ],
          show_everything: true,
          sections: {},
          home_tab: null,
        };
      case '/api/v1/console/navigation':
        return {
          scope,
          permission_revision: '1',
          exists: {},
          sections: [],
          children: {
            home: ['briefing'],
            inbox: ['attention', 'approvals'],
            agents: ['agents'],
            people: ['members', 'teams', 'invitations', 'grants'],
            devices: ['devices'],
            tools: ['tools'],
            models: ['models'],
            rules: ['rules'],
            flows: ['flows', 'runners', 'trackers'],
            runs: ['runs'],
            sessions: ['sessions'],
            audit: ['events', 'records', 'artifacts'],
            spend: ['spend'],
            reports: ['delivery', 'weekly', 'compliance'],
            settings: ['account', 'personal'],
            invite: ['invite'],
            emergency: ['emergency'],
          },
        };
      default:
        return {};
    }
  };
}
