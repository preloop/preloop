/**
 * Client-side RBAC helpers.
 *
 * When `/api/v1/auth/users/me` returns `permissions: null` (or omits the field),
 * RBAC is inactive (OSS / DISABLE_RBAC) and access is unrestricted.
 * When it returns an array, that array is the allow-list.
 */

export type UserPermissions = string[] | null | undefined;

export class PermissionError extends Error {
  readonly status = 403;
  readonly requiredPermission?: string;

  constructor(message: string, requiredPermission?: string) {
    super(message);
    this.name = 'PermissionError';
    this.requiredPermission = requiredPermission;
  }
}

export function isRbacActive(permissions: UserPermissions): boolean {
  return Array.isArray(permissions);
}

export function hasPermission(
  permissions: UserPermissions,
  permission: string
): boolean {
  if (!isRbacActive(permissions)) {
    return true;
  }
  return permissions!.includes(permission);
}

/**
 * Both frames open the existing Tools host, then read the approval directory.
 */
export function canViewApprovalRoutes(permissions: UserPermissions): boolean {
  return (
    hasPermission(permissions, 'view_approvals') &&
    hasAnyPermission(permissions, ['view_tools', 'view_policies'])
  );
}

/** Session list, managed control, runner picker and runner start. */
export function canStartRunnerSession(permissions: UserPermissions): boolean {
  return [
    'view_runtime_sessions',
    'control_managed_agent',
    'view_flows',
    'execute_flows',
  ].every((name) => hasPermission(permissions, name));
}

export function hasAnyPermission(
  permissions: UserPermissions,
  required: string[]
): boolean {
  if (!isRbacActive(permissions)) {
    return true;
  }
  if (required.length === 0) {
    return true;
  }
  return required.some((permission) => permissions!.includes(permission));
}

/** Parse a FastAPI 403 body into a PermissionError when possible. */
export async function permissionErrorFromResponse(
  response: Response
): Promise<PermissionError> {
  let detail = 'You do not have permission to perform this action.';
  let requiredPermission: string | undefined;
  try {
    const body = await response.clone().json();
    if (typeof body?.detail === 'string' && body.detail.trim()) {
      detail = body.detail;
      const match = body.detail.match(/Required(?: one of)?: (.+)$/i);
      if (match) {
        requiredPermission = match[1];
        const words = match[1].replace(/_/g, ' ').replace(/\bmcp\b/gi, 'MCP');
        detail = 'You need permission to ' + words + '.';
      }
    }
  } catch {
    // ignore non-JSON bodies
  }
  return new PermissionError(detail, requiredPermission);
}

export function humanizePermission(permission: string): string {
  return permission
    .split(/[_:]/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

/** Direct tool configuration and rule writes require both grants. */
export function canWriteToolRules(permissions: UserPermissions): boolean {
  return (
    hasPermission(permissions, 'manage_tools') &&
    hasPermission(permissions, 'manage_policies')
  );
}

/** A server creator may connect, scan, edit and delete only their own rows. */
export function canManageServer(
  permissions: UserPermissions,
  memberId: string | undefined,
  server: { owner_user_id?: string | null } | undefined,
  permission: 'edit_mcp_servers' | 'delete_mcp_servers' | 'manage_mcp_servers'
): boolean {
  return (
    hasPermission(permissions, permission) ||
    Boolean(
      memberId &&
      server?.owner_user_id === memberId &&
      hasPermission(permissions, 'manage_own_mcp_servers')
    )
  );
}
