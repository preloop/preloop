export const AREAS = {
  tools: { label: 'MCP Gateway', icon: 'shield-check' },
  models: { label: 'Model Gateway', icon: 'cpu' },
  factory: { label: 'Factory', icon: 'diagram-3' },
  everything: { label: 'All features', icon: 'grid' },
} as const;
export type Area = keyof typeof AREAS;
type Focus = Exclude<Area, 'everything'>;

/** Order here is also the fallback order when switching off an exclusive page. */
export const AREA_PAGES = {
  tools: ['tools', 'clients', 'policies', 'activity'],
  models: ['models', 'traffic', 'spend'],
  factory: [
    'flows',
    'executions',
    'proposals',
    'runners',
    'agents',
    'sessions',
    'trackers',
    'delivery',
    'artifacts',
  ],
  everything: [
    'agents',
    'sessions',
    'flows',
    'models',
    'tools',
    'policies',
    'trackers',
  ],
} as const;

export const PAGES = {
  tools: ['Tools', 'tools', 'tools'],
  activity: ['Activity', 'activity', 'audit'],
  runners: ['Runners', 'hdd-stack', 'settings/runners'],
  clients: ['Connected clients', 'plug', 'tools?tab=clients'],
  policies: ['Policies', 'shield-lock', 'policies'],
  models: ['Models', 'cpu', 'ai-models'],
  traffic: ['Gateway traffic', 'activity', 'cost/gateway'],
  spend: ['Spend', 'cash-coin', 'cost/spend'],
  flows: ['Flows', '/images/flow.svg', 'flows'],
  executions: ['Runs', 'play-circle', 'flows/executions'],
  proposals: ['Flow proposals', 'file-earmark-check', 'flows/proposals'],
  agents: ['Agents', 'robot', 'agents'],
  sessions: ['Sessions', 'chat-left-text', 'runtime-sessions'],
  trackers: ['Trackers', '/images/git.svg', 'trackers'],
  delivery: ['Delivery reports', 'journal-check', 'delivery-reports'],
  artifacts: ['Artifacts', 'archive', 'artifacts'],
} as const;
export type AreaPage = keyof typeof PAGES;

/** Unlisted routes (including approvals and general settings) are shared. */
export function routeArea(path: string): Focus | undefined {
  if (/^\/console\/settings\/runners(\/|$)/.test(path)) return 'factory';
  const section = path.split('/')[2];
  if (['tools', 'policies', 'rule-editor'].includes(section)) return 'tools';
  if (['ai-models', 'api-usage', 'cost'].includes(section)) return 'models';
  if (
    [
      'flows',
      'flow-executions',
      'flow-conversations',
      'agents',
      'runtime-sessions',
      'sessions',
      'trackers',
      'issues',
      'delivery-reports',
      'artifacts',
      'worker-results',
    ].includes(section)
  )
    return 'factory';
  return undefined;
}

export function readArea(key: string): Area | undefined {
  try {
    const value = localStorage.getItem(key);
    if (value && Object.keys(AREAS).includes(value)) return value as Area;
  } catch {
    // A blocked storage area should still allow switching in memory.
  }
  return undefined;
}

/** UI preference only. Never persist credentials or share an impersonated view. */
export function areaKey(account: string, user: string): string {
  try {
    const payload = localStorage.getItem('accessToken')?.split('.')[1];
    const actor = payload
      ? JSON.parse(atob(payload.replace(/-/g, '+').replace(/_/g, '/')))
          .impersonated_by
      : null;
    return 'preloop.area.' + JSON.stringify([account, user, actor ?? null]);
  } catch {
    return '';
  }
}

/** A deep link temporarily overrides only a focused preference. */
export function displayArea(preferred: Area, path: string): Area {
  return preferred === 'everything'
    ? preferred
    : (routeArea(path) ?? preferred);
}
