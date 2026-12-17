import { hasPermission, type UserPermissions } from '../permissions';

/** Direct updates to a tool or its ordered rules. */
export function canConfigureTool(permissions: UserPermissions): boolean {
  return ['manage_tools', 'manage_policies'].every((name) =>
    hasPermission(permissions, name)
  );
}

/** The reviewed editor and native preset also resolve the approval route. */
export function canReviewToolRule(permissions: UserPermissions): boolean {
  return (
    canConfigureTool(permissions) &&
    hasPermission(permissions, 'view_approvals')
  );
}
