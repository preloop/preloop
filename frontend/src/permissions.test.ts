import { expect } from '@open-wc/testing';
import {
  canViewApprovalRoutes,
  hasAnyPermission,
  hasPermission,
  humanizePermission,
  isRbacActive,
  PermissionError,
  permissionErrorFromResponse,
} from './permissions';

describe('permissions helpers', () => {
  it('shows approval routes only with access to the host and approvals', () => {
    expect(canViewApprovalRoutes(null)).to.be.true;
    expect(canViewApprovalRoutes(['view_tools'])).to.be.false;
    expect(canViewApprovalRoutes(['view_approvals'])).to.be.false;
    expect(canViewApprovalRoutes(['view_approvals', 'view_tools'])).to.be.true;
    expect(canViewApprovalRoutes(['view_approvals', 'view_policies'])).to.be
      .true;
  });

  it('treats null/undefined permissions as RBAC inactive', () => {
    expect(isRbacActive(null)).to.equal(false);
    expect(isRbacActive(undefined)).to.equal(false);
    expect(hasPermission(null, 'view_cost')).to.equal(true);
    expect(hasAnyPermission(undefined, ['view_cost'])).to.equal(true);
  });

  it('enforces allow-list when RBAC is active', () => {
    const permissions = ['view_cost', 'view_agents'];
    expect(isRbacActive(permissions)).to.equal(true);
    expect(hasPermission(permissions, 'view_cost')).to.equal(true);
    expect(hasPermission(permissions, 'manage_budgets')).to.equal(false);
    expect(
      hasAnyPermission(permissions, ['manage_budgets', 'view_agents'])
    ).to.equal(true);
    expect(hasAnyPermission(permissions, ['manage_budgets'])).to.equal(false);
  });

  it('explains denied tool edits without permission identifiers', async () => {
    const error = await permissionErrorFromResponse(
      Response.json(
        { detail: 'Insufficient permissions. Required: edit_mcp_servers' },
        { status: 403 }
      )
    );
    expect(error.requiredPermission).to.equal('edit_mcp_servers');
    expect(error.message).to.include('edit MCP servers');
  });
  it('humanizes permission names', () => {
    expect(humanizePermission('view_audit_logs')).to.equal('View Audit Logs');
  });

  it('PermissionError carries required permission', () => {
    const error = new PermissionError('Denied', 'view_cost');
    expect(error.status).to.equal(403);
    expect(error.requiredPermission).to.equal('view_cost');
  });
});
