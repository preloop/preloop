import { ApiError, fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import type {
  BriefingRange,
  BriefingSection,
  DeliveryDetails,
  DeliveryItem,
} from './console-briefing-api';
import { sectionQuery } from './console-briefing-api';
import { getConsolePreferences } from './utils/console-preferences';

export const sources = {
  merge: ['Pull or merge request merged', 'Request type', 'git'],
  issue: ['Issue closed', 'Project', 'check-circle'],
  tool: ['Tool call succeeded', 'Tool', 'tools'],
  session: ['Agent session ended', 'Agent', 'terminal'],
  artifact: ['Artifact published', 'Artifact type', 'file-earmark-text'],
  approval: ['Request approved', 'Approval workflow', 'check2-square'],
} as const;
export type Kind = keyof typeof sources;
export interface Choice {
  label: string;
  target: string | null;
}
export interface Rule extends Choice {
  kind: Kind;
  available: boolean;
}
export const defaults: Rule[] = [
  {
    kind: 'merge',
    target: null,
    label: 'All pull and merge requests',
    available: true,
  },
  {
    kind: 'issue',
    target: null,
    label: 'All visible projects',
    available: true,
  },
];
export interface Definition {
  scope: string;
  revision: number;
  can_manage: boolean;
  available: Kind[];
  rules: Rule[];
  saved_total: number | null;
  result: BriefingSection<DeliveryDetails, DeliveryItem>;
}
export const deliveryResource = 'console.briefing.delivery';

export async function deliveryRead<T>(
  path: string,
  signal: AbortSignal,
  method = 'GET',
  body?: object
): Promise<T> {
  const scope = getConsolePreferences().scope;
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/console/briefing/delivery/' + path,
    {
      method,
      signal,
      cache: 'no-store',
      passive: true,
      ...(body && {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, scope }),
      }),
    }
  );
  if (!response.ok) throw new ApiError('Delivery unavailable', response.status);
  const data = await response.json();
  if (data.scope !== scope || getConsolePreferences().scope !== scope)
    throw new ApiError('Scope changed', 403);
  return data;
}

export function readDefinition(range: BriefingRange, signal: AbortSignal) {
  return deliveryRead<Definition>('definition?' + sectionQuery(range), signal);
}

export function reviewDefinition(
  range: BriefingRange,
  saved: Definition,
  rules: Rule[],
  save: boolean,
  signal: AbortSignal
) {
  if (saved.scope !== getConsolePreferences().scope)
    throw new ApiError('Scope changed', 403);
  return deliveryRead<Definition>(
    save ? 'definition' : 'preview',
    signal,
    save ? 'PUT' : 'POST',
    {
      range,
      revision: saved.revision,
      rules: rules.map(({ kind, target }) => ({ kind, target })),
      ...(save && { confirm: true }),
    }
  );
}
