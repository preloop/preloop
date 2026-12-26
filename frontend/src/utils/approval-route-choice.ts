import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { approvalDestinations, joinWords } from './approval-destinations';
import { approvalRouteLabel } from './approval-route-label';

/** The fields of a route a list to choose from reads. */
export interface RouteChoice {
  id: string;
  name: string;
  approval_type?: string;
  notification_channels?: string[];
  timeout_seconds?: number | null;
  timeout_decision?: string | null;
}

/** Who is asked and where, as the directory of routes says it. */
export interface RouteFacts {
  id: string;
  reviewers: string;
  channel: string;
  unanswered: string;
  timeout: number;
}

/** 86400 is "24 h", never "1440 min". */
function duration(seconds: number): string {
  if (seconds >= 3600 && seconds % 3600 === 0) return `${seconds / 3600} h`;
  return seconds % 60 === 0 ? `${seconds / 60} min` : `${seconds} sec`;
}

function describe(route: RouteChoice, facts?: RouteFacts): string {
  if (facts)
    return [
      facts.reviewers || 'No eligible reviewer',
      facts.channel,
      `${facts.unanswered} after ${duration(facts.timeout)}`,
    ].join(' · ');
  const places = joinWords(approvalDestinations(route));
  return [
    places[0].toUpperCase() + places.slice(1),
    route.timeout_seconds
      ? `${route.timeout_decision === 'approve' ? 'Approve' : 'Refuse'} after ${duration(route.timeout_seconds)}`
      : '',
  ]
    .filter(Boolean)
    .join(' · ');
}

/** The name as a reader compares it: "Production" is "production". */
function spoken(route: RouteChoice): string {
  return approvalRouteLabel(route.name).trim().toLowerCase();
}

/** Whether two routes read the same, so the name alone is no choice. */
export function routesCollide(routes: readonly RouteChoice[]): boolean {
  return new Set(routes.map(spoken)).size < routes.length;
}

/**
 * The name of a route in a list to choose from. Routes that share a name also
 * say who is asked, where, and when they give up; ones that still read the
 * same add a short id.
 */
export function routeChoiceLabel(
  route: RouteChoice,
  routes: readonly RouteChoice[],
  facts: ReadonlyMap<string, RouteFacts> = new Map()
): string {
  const name = approvalRouteLabel(route.name);
  const same = routes.filter((r) => spoken(r) === spoken(route));
  if (same.length < 2) return name;
  const own = describe(route, facts.get(route.id));
  const alike = same.filter((r) => describe(r, facts.get(r.id)) === own);
  return [name, own, alike.length > 1 ? route.id.slice(0, 8) : '']
    .filter(Boolean)
    .join(' · ');
}

/**
 * Read who each route asks. Needed only when names collide, and never worth
 * an error: without it the label uses what the route itself says.
 */
export async function readRouteFacts(): Promise<Map<string, RouteFacts>> {
  try {
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/console/rules/directory?kind=workflows&limit=50`
    );
    if (!response.ok) return new Map();
    const { items } = (await response.json()) as { items?: RouteFacts[] };
    return new Map((items ?? []).map((row) => [row.id, row]));
  } catch {
    return new Map();
  }
}
