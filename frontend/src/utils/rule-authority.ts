import {
  canWriteToolRules,
  hasPermission,
  type UserPermissions,
} from '../permissions';

/** Direct updates to a tool or its ordered rules need both grants. */
export function canConfigureTool(permissions: UserPermissions): boolean {
  return canWriteToolRules(permissions);
}

/** The reviewed editor and native preset also resolve the approval route. */
export function canReviewToolRule(permissions: UserPermissions): boolean {
  return (
    canConfigureTool(permissions) &&
    hasPermission(permissions, 'view_approvals')
  );
}
