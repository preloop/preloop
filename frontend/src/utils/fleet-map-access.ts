import type { ConsoleNavigation } from './console-preferences';

/**
 * Each fleet source the work activity map draws, as the navigation entry
 * and child the server grants for it and the permission it needs.
 */
const ACTIVITY_SOURCES: readonly [string, string, string][] = [
  ['agents', 'agents', 'view_agents'],
  ['models', 'models', 'view_ai_models'],
  ['flows', 'flows', 'view_flows'],
  ['people', 'members', 'view_users'],
  ['devices', 'devices', 'view_device_fleet'],
];

/**
 * Whether the console may offer this person the work activity map, as Classic's
 * Overview does for anyone allowed one of its sources. Both the live
 * navigation mask and the session's permissions must allow a source; a
 * missing mask never counts as access. The server still scopes every row.
 */
export function memberMayOpenActivity(
  navigation: ConsoleNavigation | null,
  permissions: readonly string[] | null | undefined
): boolean {
  if (!navigation) return false;
  const children = navigation.children as Record<string, string[] | undefined>;
  return ACTIVITY_SOURCES.some(
    ([entry, child, permission]) =>
      !!children[entry]?.includes(child) &&
      (!Array.isArray(permissions) || permissions.includes(permission))
  );
}
