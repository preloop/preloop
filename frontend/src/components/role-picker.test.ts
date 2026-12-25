import { expect, fixture, html } from '@open-wc/testing';
import type { Role } from '../types';
import { hasPermission } from '../permissions';
import {
  permissionGroups,
  renderRoles,
  groupPermissions,
  permissionNames,
} from './role-picker';

function role(name: string, permissions: Role['permissions'] = []): Role {
  return {
    id: name,
    name,
    permissions,
    description: null,
    is_system_role: true,
  };
}

describe('Role choices', () => {
  it('groups route management with approvals using the existing grant', () => {
    expect(permissionGroups.Approvals.manage_approval_routes).to.equal(
      'Manage approval routes'
    );
    expect(permissionGroups.Rules).not.to.have.property(
      'manage_approval_routes'
    );
  });

  it('uses one grant for both spellings in old and new role responses', () => {
    const current = 'manage_approval_routes';
    const old = 'manage_approval_workflows';
    expect(hasPermission([old], current)).to.equal(true);
    expect(hasPermission([current], old)).to.equal(true);
    expect(hasPermission([], old)).to.equal(false);
    expect(permissionNames(role('Custom', [old]))).to.deep.equal([current]);
    const choices = groupPermissions(
      [old, current].map((name) => ({ name, category: 'tools' }))
    );
    expect(choices.get('Approvals')).to.deep.equal([
      { name: current, label: 'Manage approval routes' },
    ]);
  });

  it('recommends existing system IDs and keeps custom roles visible', async () => {
    const roles = [
      role('owner'),
      role('viewer'),
      role('executor', ['execute_tools']),
      role('admin'),
      { ...role('reviewer'), is_system_role: false },
    ];
    const root = await fixture(html`<div>${renderRoles(roles)}</div>`);
    const labels = Array.from(root.querySelectorAll('.role-name'), (node) =>
      node.textContent?.trim()
    );
    expect(labels).to.deep.equal([
      'Admin',
      'Member (Executor)',
      'Viewer',
      'Reviewer',
      'Owner',
    ]);
    expect(root.querySelector('.more-roles')?.textContent).to.contain('Owner');
    expect(root.querySelector('.more-roles')?.textContent).not.to.contain(
      'Reviewer'
    );
    expect(root.querySelector('a')?.href).to.contain('/guide/users/roles');
  });

  it('uses the returned grants even for a familiar name and splits partial access', async () => {
    const grants = [
      'execute_tools',
      { id: 'a', name: 'decide_approvals' },
      'create_mcp_servers',
      'manage_tools',
      'view_cost',
      'custom_export',
    ];
    const root = await fixture(
      html`<div>${renderRoles([role('viewer', grants)])}</div>`
    );
    const list = (selector: string): string =>
      Array.from(root.querySelectorAll(selector), (el) => el.textContent).join(
        ' '
      );
    for (const action of [
      'Use tools',
      'Approve or decline requests',
      'Create servers',
      'Manage tools',
      'View costs',
      'Custom export',
    ]) {
      expect(list('.can')).to.include(action);
    }
    for (const action of [
      'Edit any server',
      'Manage tool sets',
      'Change rules',
      'Manage billing',
    ]) {
      expect(list('.cannot')).to.include(action);
    }
    expect(list('.cannot')).not.to.include('Use tools');
    expect(list('.role-summary')).to.include('use tools');
  });
});
