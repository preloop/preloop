import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import type SlButton from '@shoelace-style/shoelace/dist/components/button/button.js';
import sinon from 'sinon';

import './tools-editor-component';
import type { CodeProtectionPreview } from './code-protection-preview';
import type { MCPServer } from './mcp-server-card';
import type { ToolsEditorComponent } from './tools-editor-component';
import type { ToolWithRules } from './tools-editor-component';
import { resetConfirmDialogForTests } from './confirm-dialog';

describe('ToolsEditorComponent – MCP server actions', () => {
  const server = {
    id: 'srv-1',
    name: 'Example MCP Server',
    url: 'https://example.com/mcp',
  };

  const tool = {
    name: 'list_issues',
    description: 'List issues',
    source: 'mcp',
    source_id: 'srv-1',
    source_name: 'Example MCP Server',
    schema: {},
    is_enabled: true,
    is_supported: true,
    approval_workflow_id: null,
    has_approval_condition: false,
    config_id: null,
    access_rules: [],
  };

  describe('Script protection after discovery', () => {
    const permissions = [
      'manage_policies',
      'view_approvals',
      'manage_tools',
      'view_policies',
      'view_tools',
    ];
    const executor: ToolWithRules = {
      ...tool,
      source: 'mcp',
      name: 'edge_execute',
      upstream_name: 'execute',
      inspection_profile: 'cloudflare',
    };

    function discovered(directory = false): Promise<ToolsEditorComponent> {
      return fixture<ToolsEditorComponent>(html`
        <tools-editor-component
          .permissions=${permissions}
          .detailView=${!directory}
          .serverDirectory=${directory}
          .mcpServers=${[{ ...server, status: 'active' }]}
          .tools=${[executor]}
        ></tools-editor-component>
      `);
    }

    it('lets an administrator test saved rules from the expanded server executor', async () => {
      sessionStorage.removeItem('preloopExpandedTools');
      const el = await discovered();
      el.permissions = [...permissions, 'manage_account'];
      el.canManageDiscovery = true;
      await el.updateComplete;
      const row = el.shadowRoot!.querySelector('tool-list-item')!;
      const preview = () =>
        row.querySelector<CodeProtectionPreview>('code-protection-preview');
      expect(preview()).to.equal(null);
      row
        .shadowRoot!.querySelector<HTMLButtonElement>('.expand-toggle')!
        .click();
      await waitUntil(
        () => !!row.shadowRoot!.querySelector('tool-rule-ladder')
      );
      expect(preview()?.toolId).to.equal('srv-1/execute');
      expect(preview()?.toolName).to.equal('edge_execute');
      expect(preview()?.profile).to.equal('cloudflare');
      expect(preview()?.assignedSlot).to.exist;
      expect(preview()?.shadowRoot!.textContent).to.contain('Test as a caller');
      expect(preview()?.expanded).to.equal(false);

      el.permissions = permissions;
      await el.updateComplete;
      expect(preview()).to.equal(null);
      el.permissions = [...permissions, 'manage_account'];
      el.canManageDiscovery = false;
      await el.updateComplete;
      expect(preview()).to.equal(null);
      el.canManageDiscovery = true;
      el.tools = [{ ...executor, inspection_profile: null }];
      await el.updateComplete;
      expect(preview()).to.equal(null);
      sessionStorage.removeItem('preloopExpandedTools');
    });

    it('opens the same review from the server card and server details', async () => {
      for (const directory of [false, true]) {
        const el = await discovered(directory);
        const cta = el.shadowRoot!.querySelector<SlButton>(
          '[data-protect-executor]'
        )!;
        expect(cta.textContent).to.contain('Protect scripts');
        const open = sinon.spy();
        el.addEventListener('protect-executor', open);
        cta.click();
        expect(open.calledOnce).to.equal(true);
        expect(open.firstCall.args[0].detail).to.equal(server.id);
      }
    });

    it('distinguishes inspection coverage from permission in server details', async () => {
      const el = await discovered();
      const text = () =>
        el
          .shadowRoot!.querySelector('[data-executor-coverage]')
          ?.textContent?.replace(/\s+/g, ' ');
      expect(text()).to.include('edge_execute');
      expect(text()).to.include('whole script');
      expect(text()).to.include('Search');
      el.tools = [
        {
          ...executor,
          inspection_profile: 'unsupported',
          code_inspection: true,
        },
      ];
      await el.updateComplete;
      expect(text()).to.include('cannot identify requests');
      el.permissions = ['view_tools'];
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('[data-protect-executor]')).to.be
        .null;
    });

    it('omits unavailable tools, search, shared servers, and SQL executors', async () => {
      const el = await discovered();
      for (const candidate of [
        { ...executor, is_enabled: false },
        { ...executor, missing_tool: true },
        { ...executor, shadowed: true },
        {
          ...executor,
          free_form_code: true,
          inspection_profile: undefined,
          upstream_name: 'execute_sql',
        },
        { ...executor, inspection_profile: null, upstream_name: 'search' },
      ]) {
        el.tools = [candidate];
        await el.updateComplete;
        expect(el.shadowRoot!.querySelector('[data-protect-executor]')).to.be
          .null;
      }
      el.tools = [
        { ...executor, inspection_profile: undefined, free_form_code: true },
      ];
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('[data-protect-executor]')).to.exist;
      el.mcpServers = el.mcpServers.map((s) => ({ ...s, is_shared: true }));
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('[data-protect-executor]')).to.be
        .null;
    });
  });

  it('requires both policy and tool management for direct writes', async () => {
    for (const permissions of [
      ['manage_tools'],
      ['manage_policies'],
      ['manage_tools', 'manage_policies'],
    ]) {
      const el = await fixture<ToolsEditorComponent>(html`
        <tools-editor-component
          .permissions=${permissions}
          .mcpServers=${[server]}
          .tools=${[tool]}
        ></tools-editor-component>
      `);
      const allowed = permissions.length === 2;
      expect(!!el.shadowRoot!.querySelector('[data-action=suggest]')).to.equal(
        allowed
      );
      expect(!!el.shadowRoot!.querySelector('[data-action=add-rule]')).to.equal(
        allowed
      );
    }
  });

  it('offers server actions only on a server created by the member', async () => {
    for (const owner of ['member', 'other', null]) {
      const el = await fixture<ToolsEditorComponent>(html`
        <tools-editor-component
          .memberId=${'member'}
          .permissions=${['manage_own_mcp_servers']}
          .mcpServers=${[{ ...server, owner_user_id: owner }]}
          .tools=${[tool]}
        ></tools-editor-component>
      `);
      for (const action of ['edit', 'refresh', 'delete']) {
        expect(
          !!el.shadowRoot!.querySelector('[data-action=' + action + ']')
        ).to.equal(owner === 'member');
      }
    }
  });

  describe('inline Retry in the server directory', () => {
    const viewer = ['view_tools', 'view_mcp_servers'];
    const editor = [...viewer, 'edit_mcp_servers'];
    const diagnostic = 'Sign-in not completed. Dynamic registration (DCR).';
    const failed: MCPServer = {
      ...server,
      transport: 'http-streaming',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      owner_user_id: 'other',
      auth_type: 'oauth',
      connection_mode: 'shared',
      connection_state: 'reconnect_required',
      status: 'error',
      last_error: diagnostic,
    };

    function directory(
      permissions: string[],
      row: MCPServer = failed
    ): Promise<ToolsEditorComponent> {
      return fixture<ToolsEditorComponent>(html`
        <tools-editor-component
          .serverDirectory=${true}
          .memberId=${'member'}
          .permissions=${permissions}
          .mcpServers=${[row]}
        ></tools-editor-component>
      `);
    }

    function retry(el: ToolsEditorComponent): SlButton | null {
      return el.shadowRoot!.querySelector<SlButton>('.card-meta > sl-button');
    }

    it('keeps the diagnostic and follows current edit permission', async () => {
      const el = await directory(viewer);
      const root = el.shadowRoot!;
      const status = root.querySelector('[data-testid=server-error-state]')!;
      expect(status.textContent?.trim()).to.equal(diagnostic);
      expect(status.getAttribute('title')).to.equal(diagnostic);
      expect(retry(el)).to.be.null;
      expect(root.querySelector('[data-testid=oauth-connect]')).to.be.null;

      el.permissions = editor;
      await el.updateComplete;
      expect(retry(el)?.textContent?.trim()).to.equal('Retry');
      expect(retry(el)?.disabled).to.be.false;
      expect(root.querySelector('[data-testid=oauth-connect]')).to.exist;

      el.permissions = [...viewer, 'manage_mcp_servers'];
      await el.updateComplete;
      expect(retry(el)).to.be.null;
      expect(root.querySelector('[data-testid=oauth-connect]')).to.be.null;
      expect(root.querySelector('[role=status]')?.textContent?.trim()).to.equal(
        diagnostic
      );
    });

    it('limits own-server management to the current creator', async () => {
      const el = await directory([...viewer, 'manage_own_mcp_servers']);
      expect(retry(el)).to.be.null;
      el.memberId = 'other';
      await el.updateComplete;
      expect(retry(el)?.textContent?.trim()).to.equal('Retry');
      el.permissions = viewer;
      await el.updateComplete;
      expect(retry(el)).to.be.null;
    });

    it('excludes shared-in, read-only, disabled and scan-only failures', async () => {
      for (const row of [
        { ...failed, is_shared: true },
        { ...failed, read_only: true },
        { ...failed, status: 'disabled' },
        { ...failed, connection_state: 'connected', last_error: 'Scan failed' },
      ] as const) {
        const el = await directory(editor, row);
        expect(el.shadowRoot!.querySelector('.card-status')).to.exist;
        expect(retry(el)).to.be.null;
      }
    });

    it('keeps discovery failures separate from personal status', async () => {
      const el = await directory(editor, {
        ...failed,
        connection_mode: 'per_member',
        member_connection_state: 'connected',
      });
      el.canManageDiscovery = true;
      await el.updateComplete;
      const root = el.shadowRoot!;
      expect(root.querySelector('[data-testid=discovery-connect]')).to.exist;
      expect(retry(el)).to.be.null;
      expect(
        root.querySelector('upstream-connections')?.shadowRoot?.textContent
      ).to.contain('Connected');
    });
  });

  for (const [state, label] of [
    ['connected', 'Disconnect discovery'],
    ['connecting', 'Cancel discovery sign-in'],
  ]) {
    it(`keeps the admin action ${label} separate from personal sign-in`, async () => {
      const row = {
        ...server,
        auth_type: 'oauth',
        status: 'active',
        connection_mode: 'per_member',
        connection_state: state,
        member_connection_state: 'disconnected',
      };
      const el = await fixture<ToolsEditorComponent>(
        html`<tools-editor-component
          .canManageDiscovery=${true}
          .serverDirectory=${true}
          .mcpServers=${[row]}
          .tools=${[tool]}
        ></tools-editor-component>`
      );
      const root = el.shadowRoot!;
      const action = root.querySelector<HTMLElement>(
        '[data-testid=discovery-disconnect]'
      );
      expect(action?.textContent?.trim()).to.equal(label);
      const disconnect = sinon.spy();
      el.addEventListener('disconnect-oauth', disconnect);
      action!.click();
      expect(disconnect.firstCall.args[0].detail).to.equal(server.id);
      expect(
        root.querySelector('upstream-connections')?.shadowRoot?.textContent
      ).to.contain('Not connected');
    });
  }

  for (const mode of ['global', 'scoped']) {
    it(`labels server health separately in ${mode} headers`, async () => {
      const row = {
        ...server,
        auth_type: 'oauth',
        status: 'error',
        connection_mode: 'per_member',
        connection_state: 'reconnect_required',
        member_connection_state: 'connected',
      };
      const el = await fixture<ToolsEditorComponent>(
        html`<tools-editor-component
          .mode=${mode}
          .mcpServers=${[row]}
          .tools=${[tool]}
        ></tools-editor-component>`
      );
      const root = el.shadowRoot!;
      expect(
        root
          .querySelector('[data-testid=server-error-state]')
          ?.textContent?.trim()
      ).to.equal('Server · error');
      expect(root.querySelector('[data-testid=oauth-connection-state]')).to.be
        .null;
      if (mode === 'global')
        expect(
          root.querySelector('upstream-connections')?.shadowRoot?.textContent
        ).to.contain('Connected');
    });
  }

  it('labels discovery separately from the member grant in server detail', async () => {
    localStorage.setItem('accessToken', 'synthetic-session');
    const fetch = sinon.stub(window, 'fetch').callsFake(async () =>
      Response.json([
        {
          server_id: server.id,
          auth_type: 'oauth',
          name: server.name,
          state: 'disconnected',
          can_administer: false,
        },
      ])
    );
    try {
      const row = {
        ...server,
        auth_type: 'oauth',
        status: 'active',
        connection_mode: 'per_member',
        connection_state: 'connected',
        member_connection_state: 'disconnected',
      };
      const el = await fixture<ToolsEditorComponent>(
        html`<tools-editor-component
          .detailView=${true}
          .mcpServers=${[row]}
          .tools=${[tool]}
        ></tools-editor-component>`
      );
      const root = el.shadowRoot!;
      const panel = root.querySelector('upstream-connections')!.shadowRoot!;
      await waitUntil(() => !!panel.querySelector('sl-button'));
      expect(panel.textContent).to.contain('Not connected');
      expect(panel.textContent).to.contain('Sign in');
      expect(root.textContent).to.contain('Discovery · Connected');
      expect(root.querySelector('[data-testid=oauth-disconnect]')).to.be.null;
    } finally {
      fetch.restore();
      localStorage.removeItem('accessToken');
    }
  });

  it('requires account management as well as edit and scan permissions for discovery', async () => {
    const row = {
      ...server,
      auth_type: 'oauth',
      status: 'active',
      connection_mode: 'per_member',
      connection_state: 'connected',
      member_connection_state: 'disconnected',
    };
    const el = await fixture<ToolsEditorComponent>(
      html`<tools-editor-component
        .permissions=${['edit_mcp_servers', 'manage_mcp_servers']}
        .detailView=${true}
        .mcpServers=${[row]}
        .tools=${[tool]}
      ></tools-editor-component>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('upstream-connections')).to.exist;
    expect(root.textContent).not.to.contain('Sign in for discovery');
    expect(root.textContent).not.to.contain('Edit connection');
    expect(root.querySelector('[data-action=refresh], [data-action=edit]')).to
      .be.null;
    el.canManageDiscovery = true;
    el.permissions = ['manage_account'];
    await el.updateComplete;
    expect(root.textContent).not.to.contain('Sign in for discovery');
    el.permissions = [
      'manage_account',
      'edit_mcp_servers',
      'manage_mcp_servers',
    ];
    await el.updateComplete;
    expect(root.textContent).to.contain('Sign in for discovery');
    expect(root.textContent).to.contain('Edit connection');
  });

  it('keeps the admin and discovery states out of scoped tool badges', async () => {
    const row = {
      ...server,
      auth_type: 'oauth',
      status: 'active',
      connection_mode: 'per_member',
      connection_state: 'connected',
      member_connection_state: 'connected',
    };
    const el = await fixture<ToolsEditorComponent>(
      html`<tools-editor-component
        mode="scoped"
        .mcpServers=${[row]}
        .tools=${[tool]}
      ></tools-editor-component>`
    );
    expect(el.shadowRoot!.querySelector('[data-testid=oauth-connection-state]'))
      .to.be.null;
    expect(el.shadowRoot!.querySelector('upstream-connections')).to.be.null;
  });

  it('shows shared server tools with read-only configuration controls', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        mode="global"
        .openSections=${[server.id]}
        .mcpServers=${[{ ...server, is_shared: true, read_only: true }]}
        .tools=${[tool]}
      ></tools-editor-component>
    `);
    const row = el.shadowRoot!.querySelector('tool-list-item') as any;
    row.expanded = true;
    await row.updateComplete;
    expect(row.shadowRoot.querySelector('sl-switch').disabled).to.equal(true);
    expect(row.shadowRoot.querySelector('[label="Tool settings"]')).not.to
      .exist;
    expect(el.shadowRoot!.querySelector('.section-actions')).not.to.exist;
    expect(el.shadowRoot!.textContent).to.include('Shared server');
    const ladder = row.shadowRoot.querySelector('tool-rule-ladder');
    await ladder.updateComplete;
    expect(ladder.readOnly).to.equal(true);
    expect(ladder.shadowRoot.querySelector('.add')).not.to.exist;
    const toggle = sinon.spy();
    el.addEventListener('toggle-enabled', toggle);
    row.shadowRoot
      .querySelector('sl-switch')
      .dispatchEvent(new Event('sl-change'));
    expect(toggle.called).to.equal(false);
  });

  it('allows flow-scoped overrides for shared tools without global settings', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        mode="scoped"
        .mcpServers=${[{ ...server, is_shared: true, read_only: true }]}
        .tools=${[tool]}
      ></tools-editor-component>
    `);
    const row = el.shadowRoot!.querySelector('tool-list-item') as any;
    row.expanded = true;
    await row.updateComplete;
    const toggle = sinon.spy();
    const save = sinon.spy();
    el.addEventListener('toggle-enabled', toggle);
    el.addEventListener('save-rule', save);
    const control = row.shadowRoot.querySelector('sl-switch');
    expect(control.disabled).to.equal(false);
    control.dispatchEvent(new Event('sl-change'));
    expect(toggle.calledOnce).to.equal(true);
    const editor = row.shadowRoot.querySelector('governance-rule-set-editor');
    await editor.updateComplete;
    expect(editor.shadowRoot.querySelector('sl-button').disabled).to.equal(
      false
    );
    editor.dispatchEvent(
      new CustomEvent('save-rule', { detail: { formData: { action: 'deny' } } })
    );
    expect(save.calledOnce).to.equal(true);
    expect(row.shadowRoot.querySelector('[label="Tool settings"]')).not.to
      .exist;
  });

  it('takes REST services to their operations instead of a generic scan', async () => {
    const el = await fixture(
      html`<tools-editor-component
        mode="global"
        .mcpServers=${[{ ...server, rest_api: { read_only: true, pending_review: 0 } }]}
        .tools=${[tool]}
      ></tools-editor-component>`
    );
    expect(el.shadowRoot!.querySelector('[data-action="refresh"]')).not.to
      .exist;
    expect(
      el.shadowRoot!.querySelector('[data-action="edit"]')?.textContent
    ).to.include('Edit operations');
  });
  it('refresh dispatches scan-server only', async () => {
    const el = (await fixture(html`
      <tools-editor-component
        mode="global"
        .hasDefaultAIModel=${true}
        .mcpServers=${[server]}
        .tools=${[tool]}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await el.updateComplete;

    const events: string[] = [];
    let scannedId: string | undefined;
    el.addEventListener('scan-server', (event: Event) => {
      events.push('scan-server');
      scannedId = (event as CustomEvent).detail;
    });
    el.addEventListener('suggest-rules', () => {
      events.push('suggest-rules');
    });

    const refresh = el.shadowRoot?.querySelector(
      'sl-menu-item[data-action="refresh"]'
    ) as HTMLElement | null;
    expect(refresh).to.exist;
    expect(refresh!.getAttribute('aria-label')).to.equal('Refresh tools');
    const magic = el.shadowRoot?.querySelector(
      'sl-menu-item[data-action="suggest"]'
    ) as HTMLElement | null;
    expect(magic).to.exist;
    expect(magic!.textContent).to.contain('Write rules for multiple tools');
    expect(el.shadowRoot!.querySelector('[data-testid=describe-server-rule]'))
      .to.be.null;
    refresh!.click();

    expect(events).to.deep.equal(['scan-server']);
    expect(scannedId).to.equal('srv-1');
  });

  it('names the edit and delete server buttons', async () => {
    const el = (await fixture(html`
      <tools-editor-component
        mode="global"
        .mcpServers=${[server]}
        .tools=${[tool]}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await el.updateComplete;

    expect(
      el.shadowRoot
        ?.querySelector('sl-menu-item[data-action="edit"]')
        ?.getAttribute('aria-label')
    ).to.equal('Edit server Example MCP Server');
    expect(
      el.shadowRoot
        ?.querySelector('sl-menu-item[data-action="delete"]')
        ?.getAttribute('aria-label')
    ).to.equal('Delete server Example MCP Server');
  });

  it('confirms in the console dialog, with what goes, before deleting a server', async () => {
    const el = (await fixture(html`
      <tools-editor-component
        mode="global"
        .mcpServers=${[server]}
        .tools=${[
          {
            ...tool,
            access_rules: [
              {
                id: 'r1',
                action: 'deny',
                condition_expression: null,
                condition_type: 'cel',
                priority: 1,
                description: null,
                is_enabled: true,
                approval_workflow_id: null,
              },
            ],
          },
        ]}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await el.updateComplete;
    const nativeConfirm = sinon.stub(window, 'confirm').returns(true);
    const deleted: string[] = [];
    el.addEventListener('delete-server', (event: Event) =>
      deleted.push((event as CustomEvent).detail)
    );
    try {
      (
        el.shadowRoot?.querySelector(
          'sl-menu-item[data-action="delete"]'
        ) as HTMLElement
      ).click();
      await waitUntil(
        () => !!document.querySelector('confirm-dialog'),
        'no confirm dialog'
      );
      const dialog = document.querySelector('confirm-dialog')!;
      await (dialog as any).updateComplete;
      const text = dialog.shadowRoot?.textContent?.replace(/\s+/g, ' ') ?? '';
      expect(text).to.contain('Example MCP Server');
      expect(text).to.contain('1 tool and 1 access rule');
      expect(nativeConfirm.called, 'used the native confirm').to.equal(false);
      expect(deleted).to.deep.equal([]);

      (
        dialog.shadowRoot?.querySelector(
          '[data-testid="confirm-dialog-confirm"]'
        ) as HTMLElement
      ).click();
      await waitUntil(() => deleted.length === 1, 'server was not deleted');
      expect(deleted).to.deep.equal(['srv-1']);
    } finally {
      nativeConfirm.restore();
      resetConfirmDialogForTests();
    }
  });

  it('opens and closes a server group from a real button with aria-expanded', async () => {
    sessionStorage.removeItem('preloopCollapsedGroups');
    const el = (await fixture(html`
      <tools-editor-component
        mode="global"
        .mcpServers=${[server]}
        .tools=${[tool]}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await el.updateComplete;

    const toggle = () =>
      el.shadowRoot?.querySelector(
        '.section-header button.section-toggle'
      ) as HTMLButtonElement;
    expect(toggle()).to.exist;
    expect(toggle().textContent).to.contain('Example MCP Server');
    const before = toggle().getAttribute('aria-expanded');
    expect(before === 'true' || before === 'false').to.equal(true);

    toggle().click();
    await el.updateComplete;
    // One click toggles once: the header's own click handler must not undo it.
    const after = toggle().getAttribute('aria-expanded');
    expect(after).to.equal(before === 'true' ? 'false' : 'true');
    expect(!!el.shadowRoot?.querySelector('.tool-list')).to.equal(
      after === 'true'
    );
    sessionStorage.removeItem('preloopCollapsedGroups');
  });
});

function makeTool(
  overrides: Partial<ToolWithRules> & { name: string }
): ToolWithRules {
  return {
    description: `${overrides.name} tool`,
    source: 'builtin',
    source_id: null,
    source_name: 'Built-in',
    schema: {},
    is_enabled: true,
    is_supported: true,
    approval_workflow_id: null,
    has_approval_condition: false,
    config_id: null,
    access_rules: [],
    ...overrides,
  };
}

function groupTitles(editor: ToolsEditorComponent): string[] {
  return [...(editor.shadowRoot?.querySelectorAll('.section-title') || [])].map(
    (node) => (node.textContent || '').trim()
  );
}

describe('Built-in server settings', () => {
  for (const mode of ['global', 'scoped']) {
    it(
      'offers server editing only in the global built-in group in ' + mode,
      async () => {
        const el = await fixture<ToolsEditorComponent>(
          html` <tools-editor-component
            .mode=${mode}
            .permissions=${['manage_policies', 'view_policies']}
            .tools=${[makeTool({ name: 'search' })]}
          >
          </tools-editor-component>`
        );
        expect(
          !!el.shadowRoot!.querySelector(
            '.section-header builtin-server-settings'
          )
        ).to.equal(mode === 'global');
      }
    );
  }
});

describe('ToolsEditorComponent – tool name collisions (#1135)', () => {
  it('shows the server warnings and a Shadowed badge on the tool row', async () => {
    const warning =
      "Tool 'read_scope' on MCP server 'newer' is shadowed by MCP server 'older'.";
    const server = {
      id: 'srv-2',
      name: 'newer',
      url: 'https://newer.example.com/mcp',
      tool_prefix: null,
      warnings: [warning],
    };
    const tool = {
      name: 'read_scope',
      description: 'Read',
      source: 'mcp',
      source_id: 'srv-2',
      source_name: 'newer',
      schema: {},
      is_enabled: true,
      is_supported: true,
      approval_workflow_id: null,
      has_approval_condition: false,
      config_id: null,
      access_rules: [],
      shadowed: true,
      warnings: [warning],
    };
    const el = (await fixture(html`
      <tools-editor-component
        mode="global"
        .mcpServers=${[server]}
        .tools=${[tool]}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect(
      root.querySelector('[data-testid="server-warning-badge"]')?.textContent
    ).to.contain('1 warning');
    const toggle = root.querySelector('.section-toggle') as HTMLElement;
    if (!root.querySelector('[data-testid="server-warnings"]')) toggle.click();
    await el.updateComplete;
    expect(
      root.querySelector('[data-testid="server-warnings"]')?.textContent
    ).to.contain(warning);
    const row = root.querySelector('tool-list-item') as any;
    await row.updateComplete;
    expect(row.shadowRoot.querySelector('[data-testid="tool-shadowed-badge"]'))
      .to.exist;
  });
});

describe('ToolsEditorComponent – native family', () => {
  const mixedTools: ToolWithRules[] = [
    makeTool({
      name: 'Bash',
      source: 'agent',
      source_name: 'Agent',
      adapters: ['Claude Code'],
      parameters: {
        command: { type: 'string', description: 'Shell command' },
      },
      schema: {
        type: 'object',
        properties: {
          command: { type: 'string', description: 'Shell command' },
        },
      },
    }),
    makeTool({
      name: 'Edit',
      source: 'agent',
      source_name: 'Agent',
      adapters: ['Claude Code', 'Cursor'],
      parameters: {
        file_path: { type: 'string', description: 'Path' },
      },
      schema: {
        type: 'object',
        properties: {
          file_path: { type: 'string', description: 'Path' },
        },
      },
    }),
    makeTool({
      name: 'shell',
      source: 'agent',
      source_name: 'Agent',
      adapters: ['Codex CLI'],
    }),
    makeTool({
      name: 'mystery_hook',
      source: 'agent',
      source_name: 'Agent',
      adapters: [],
    }),
    makeTool({
      name: 'github_search',
      source: 'mcp',
      source_id: 'srv-1',
      source_name: 'GitHub',
    }),
    makeTool({ name: 'example_tool', source: 'builtin' }),
  ];

  const mcpServers = [{ id: 'srv-1', name: 'GitHub' }];

  it('groups agent-source tools by adapter and hides server actions', async () => {
    const editor = (await fixture(html`
      <tools-editor-component
        family="native"
        .tools=${mixedTools}
        .mcpServers=${mcpServers}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await editor.updateComplete;

    expect(groupTitles(editor)).to.deep.equal([
      'Claude Code',
      'Codex CLI',
      'Cursor',
      'Seen from agents',
    ]);

    const groups = (
      editor as unknown as {
        _getToolGroups: () => { name: string; tools: { name: string }[] }[];
      }
    )._getToolGroups();
    expect(
      groups.find((g) => g.name === 'Claude Code')?.tools.map((t) => t.name)
    ).to.deep.equal(['Bash', 'Edit']);
    expect(
      groups.find((g) => g.name === 'Cursor')?.tools.map((t) => t.name)
    ).to.deep.equal(['Edit']);
    expect(
      groups
        .find((g) => g.name === 'Seen from agents')
        ?.tools.map((t) => t.name)
    ).to.deep.equal(['mystery_hook']);

    expect(
      editor.shadowRoot?.querySelector('sl-menu-item[data-action="refresh"]')
    ).to.equal(null);
    expect(
      editor.shadowRoot?.querySelector('sl-menu-item[data-action="suggest"]')
    ).to.equal(null);
    expect(
      editor.shadowRoot?.querySelector('sl-menu-item[data-action="edit"]')
    ).to.equal(null);
    expect(
      editor.shadowRoot?.querySelector('sl-menu-item[data-action="delete"]')
    ).to.equal(null);
    expect(editor.shadowRoot?.textContent).to.not.contain('enabled');
  });

  it('family="native" renders only agent tools', async () => {
    const editor = (await fixture(html`
      <tools-editor-component
        family="native"
        .tools=${mixedTools}
        .mcpServers=${mcpServers}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await editor.updateComplete;

    const titles = groupTitles(editor);
    expect(titles).to.not.include('Built-in');
    expect(titles).to.not.include('GitHub');
    const names = [
      ...(editor.shadowRoot?.querySelectorAll('tool-list-item') || []),
    ].map(
      (item) => (item as HTMLElement & { tool?: { name: string } }).tool?.name
    );
    expect(names).to.have.members([
      'Bash',
      'Edit',
      'Edit',
      'shell',
      'mystery_hook',
    ]);
    expect(names).to.not.include('github_search');
    expect(names).to.not.include('example_tool');
  });

  it('uses one empty-state string when no native rows remain', async () => {
    const editor = (await fixture(html`
      <tools-editor-component
        family="native"
        .tools=${[]}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await editor.updateComplete;

    const copy = editor.shadowRoot?.textContent || '';
    expect(copy).to.contain('No native tools match these filters.');
    expect(copy).to.not.contain('No native tools matching filter.');
    expect(copy).to.not.contain('No native tools found.');
  });

  it('groups OpenCode adapter tools under the OpenCode label', async () => {
    const editor = (await fixture(html`
      <tools-editor-component
        family="native"
        .tools=${[
          makeTool({ name: 'Bash', source: 'agent', adapters: ['opencode'] }),
          makeTool({ name: 'List', source: 'agent', adapters: ['OpenCode'] }),
        ]}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await editor.updateComplete;

    expect(groupTitles(editor)).to.deep.equal(['OpenCode']);
    const groups = (
      editor as unknown as {
        _getToolGroups: () => { name: string; tools: { name: string }[] }[];
      }
    )._getToolGroups();
    expect(
      groups.find((g) => g.name === 'OpenCode')?.tools.map((t) => t.name)
    ).to.deep.equal(['Bash', 'List']);
  });

  it('groups wire ids and unknown adapters through nativeAdapterGroupName', async () => {
    const editor = (await fixture(html`
      <tools-editor-component
        family="native"
        .tools=${[
          makeTool({
            name: 'Bash',
            source: 'agent',
            adapters: ['claude-code'],
          }),
          makeTool({
            name: 'mystery_hook',
            source: 'agent',
            adapters: ['not-a-catalogue-agent'],
          }),
        ]}
      ></tools-editor-component>
    `)) as ToolsEditorComponent;
    await editor.updateComplete;

    expect(groupTitles(editor)).to.deep.equal([
      'Claude Code',
      'Seen from agents',
    ]);
    const groups = (
      editor as unknown as {
        _getToolGroups: () => { name: string; tools: { name: string }[] }[];
      }
    )._getToolGroups();
    expect(
      groups.find((g) => g.name === 'Claude Code')?.tools.map((t) => t.name)
    ).to.deep.equal(['Bash']);
    expect(
      groups
        .find((g) => g.name === 'Seen from agents')
        ?.tools.map((t) => t.name)
    ).to.deep.equal(['mystery_hook']);
  });
});

describe('ToolsEditorComponent bounded pages', () => {
  beforeEach(() => sessionStorage.clear());
  afterEach(() => sessionStorage.clear());

  const exampleTool = (name: string, source: string, sourceId?: string) => ({
    name,
    source,
    source_id: sourceId,
    description: 'Example tool',
    is_enabled: true,
    is_supported: true,
    access_rules: [],
  });

  it('mounts a bounded window when a long server list is opened in full', async () => {
    const tools = Array.from({ length: 450 }, (_, i) =>
      exampleTool(`operation_${String(i).padStart(3, '0')}`, 'mcp', 'large')
    );
    const editor = await fixture<ToolsEditorComponent>(
      html` <tools-editor-component
        .tools=${tools}
        .mcpServers=${[{ id: 'large', name: 'Large server' }]}
      >
      </tools-editor-component>`
    );
    const root = editor.shadowRoot!;
    expect(root.querySelectorAll('tool-list-item')).to.have.length(0);
    (root.querySelector('.section-toggle') as HTMLElement).click();
    await editor.updateComplete;
    expect(root.querySelectorAll('tool-list-item')).to.have.length(25);
    (
      root.querySelector(
        '[data-testid="show-all-tools"] sl-button'
      ) as HTMLElement
    ).click();
    await editor.updateComplete;
    const scroller = root.querySelector('.virtual-tool-list') as HTMLElement;
    await waitUntil(
      () =>
        scroller.scrollHeight > scroller.clientHeight &&
        root.querySelectorAll('tool-list-item').length > 0,
      'Initial window did not mount',
      { timeout: 10000 }
    );
    expect(root.querySelectorAll('tool-list-item').length).to.be.lessThan(450);
    const lastMounted = Array.from(
      scroller.querySelectorAll('tool-list-item')
    ).at(-1)!;
    const nextIndex = Number(lastMounted.dataset.rowIndex) + 1;
    const toggle =
      lastMounted.shadowRoot!.querySelector<HTMLButtonElement>(
        '.expand-toggle'
      )!;
    toggle.focus({ preventScroll: true });
    toggle.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'ArrowDown',
        bubbles: true,
        composed: true,
        cancelable: true,
      })
    );
    await waitUntil(
      () =>
        root.activeElement?.getAttribute('data-row-index') ===
        String(nextIndex),
      'Focus did not reach the next virtual row'
    );
    await waitUntil(
      () => {
        // Measuring variable-height rows can revise the final scroll offset.
        scroller.scrollTop = scroller.scrollHeight;
        return Array.from(root.querySelectorAll('tool-list-item')).some(
          (row) => row.tool.name === 'operation_449'
        );
      },
      'Final tool did not mount',
      { timeout: 10000 }
    );
  });

  it('never splits a server across pages and lists every tool it counts', async () => {
    // "Says 11 tools, I see 7": the old pager cut a server's tools at the
    // page edge while its header still counted all of them.
    const servers = [
      { id: 'first', name: 'First server', created_at: '2026-11-02' },
      { id: 'second', name: 'Second server', created_at: '2026-11-01' },
    ];
    const tools = Array.from({ length: 16 }, (_, i) =>
      exampleTool(`tool_${i}`, 'mcp', i < 8 ? 'first' : 'second')
    );
    const el = await fixture<ToolsEditorComponent>(
      html`<tools-editor-component
        .openSections=${servers.map((server) => server.id)}
        .pageSize=${10}
        .tools=${tools}
        .mcpServers=${servers}
      ></tools-editor-component>`
    );
    const root = el.shadowRoot!;
    const groups = Array.from(root.querySelectorAll('.tool-group'));
    expect(groups.length).to.equal(2);
    for (const group of groups) {
      expect(
        group
          .querySelector('[data-testid="group-count"]')!
          .textContent!.replace(/\s+/g, ' ')
      ).to.contain('8 of 8 enabled');
      expect(group.querySelectorAll('tool-list-item').length).to.equal(8);
    }
    const pager = root.querySelector('table-pagination') as HTMLElement & {
      total: number;
    };
    expect(pager.total).to.equal(2);
  });

  it('pages by server when there are more servers than fit', async () => {
    const servers = Array.from({ length: 12 }, (_, i) => ({
      id: `s${i}`,
      name: `Server ${i}`,
      created_at: `2026-11-${String(30 - i).padStart(2, '0')}`,
    }));
    const tools = servers.flatMap((server) =>
      [0, 1, 2].map((n) => exampleTool(`${server.id}_t${n}`, 'mcp', server.id))
    );
    const el = await fixture<ToolsEditorComponent>(
      html`<tools-editor-component
        .openSections=${servers.map((server) => server.id)}
        .pageSize=${10}
        .tools=${tools}
        .mcpServers=${servers}
      ></tools-editor-component>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelectorAll('.tool-group').length).to.equal(10);
    expect(root.querySelectorAll('tool-list-item').length).to.equal(30);
    root
      .querySelector('table-pagination')!
      .dispatchEvent(
        new CustomEvent('page-change', { detail: { pageIndex: 1 } })
      );
    await el.updateComplete;
    expect(root.querySelectorAll('.tool-group').length).to.equal(2);
    expect(root.querySelectorAll('tool-list-item').length).to.equal(6);
  });

  it('lists the newest server first and hides servers a search leaves empty', async () => {
    const servers = [
      { id: 'old', name: 'crm', created_at: '2026-11-01T00:00:00Z' },
      { id: 'new', name: 'stripe', created_at: '2026-11-30T00:00:00Z' },
    ];
    const el = await fixture<ToolsEditorComponent>(
      html`<tools-editor-component
        .pageSize=${10}
        .tools=${[exampleTool('stripe_api_write', 'mcp', 'new')]}
        .mcpServers=${servers}
      ></tools-editor-component>`
    );
    const titles = () =>
      Array.from(el.shadowRoot!.querySelectorAll('.section-title')).map(
        (t) => t.textContent
      );
    expect(titles()).to.deep.equal(['stripe', 'crm']);
    el.filtered = true;
    await el.updateComplete;
    expect(titles()).to.deep.equal(['stripe']);
  });

  it('bounds empty server headers too', async () => {
    const servers = Array.from({ length: 30 }, (_, i) => ({
      id: `server-${i}`,
      name: `Example server ${i}`,
    }));
    const el = await fixture<ToolsEditorComponent>(
      html`<tools-editor-component
        .pageSize=${10}
        .mcpServers=${servers}
      ></tools-editor-component>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelectorAll('.tool-group').length).to.equal(10);
    root
      .querySelector('table-pagination')!
      .dispatchEvent(
        new CustomEvent('page-change', { detail: { pageIndex: 2 } })
      );
    await el.updateComplete;
    expect(root.querySelectorAll('.tool-group').length).to.equal(10);
    expect(root.textContent).to.contain('Example server 29');
  });

  it('keeps each native adapter whole when a tool appears under several', async () => {
    const tools = Array.from({ length: 20 }, (_, i) => ({
      ...exampleTool(`native_${i}`, 'agent'),
      adapters: ['codex-cli', 'claude-code'],
    }));
    const el = await fixture<ToolsEditorComponent>(
      html`<tools-editor-component
        family="native"
        .pageSize=${10}
        .tools=${tools}
      ></tools-editor-component>`
    );
    const root = el.shadowRoot!;
    const groups = Array.from(root.querySelectorAll('.tool-group'));
    expect(groups.length).to.equal(2);
    for (const group of groups) {
      expect(group.querySelectorAll('tool-list-item').length).to.equal(20);
    }
    expect(root.textContent).to.contain('Codex CLI');
  });
});

describe('ToolsEditorComponent – organisation', () => {
  beforeEach(() => sessionStorage.clear());

  const t = (
    name: string,
    source: string,
    sourceId: string | null,
    extra: Partial<ToolWithRules> = {}
  ) =>
    makeTool({
      name,
      source,
      source_id: sourceId,
      is_enabled: false,
      ...extra,
    });
  const own = {
    id: 'own',
    name: 'payments',
    url: 'https://mcp.payments.test',
    created_at: '2026-11-30',
  };
  const ruled = {
    access_rules: [
      { id: 'r1', action: 'deny', is_enabled: true },
      { id: 'r2', action: 'require_approval', is_enabled: true },
    ] as any,
  };
  const tools = [
    t('zeta', 'mcp', 'own', { is_enabled: true }),
    t('alpha', 'mcp', 'own'),
    t('mu', 'mcp', 'own', ruled),
    t('beta', 'mcp', 'own', { is_enabled: true }),
    t('ask_user', 'builtin', null, { is_enabled: true }),
    t('get_issue', 'builtin', null, { is_enabled: true, is_supported: false }),
    t('create_issue', 'builtin', null, { is_supported: false }),
  ];
  const rowNames = (group: Element) =>
    Array.from(group.querySelectorAll('tool-list-item')).map(
      (row: any) => row.tool.name
    );
  const groupFor = (el: ToolsEditorComponent, title: string) =>
    Array.from(el.shadowRoot!.querySelectorAll('.tool-group')).find(
      (g) => g.querySelector('.section-title')!.textContent!.trim() === title
    )!;

  it('collapses Built-in when the account has another server', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .tools=${tools}
        .mcpServers=${[own]}
      ></tools-editor-component>
    `);
    expect(groupTitles(el)).to.deep.equal(['payments', 'Built-in']);
    expect(groupFor(el, 'Built-in').querySelector('.tool-list')).not.to.exist;
    expect(groupFor(el, 'payments').querySelector('.tool-list')).not.to.exist;
  });

  it('opens Built-in when it is the only server', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .tools=${tools.filter((x) => x.source === 'builtin')}
      ></tools-editor-component>
    `);
    expect(groupFor(el, 'Built-in').querySelector('.tool-list')).to.exist;
  });

  it('labels where each server came from and sums its rules', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .tools=${tools}
        .mcpServers=${[own]}
      ></tools-editor-component>
    `);
    const header = groupFor(el, 'payments')
      .querySelector('.section-header')!
      .textContent!.replace(/\s+/g, ' ');
    expect(header).not.to.contain('Added by you');
    expect(header).to.contain('1 rule: deny');
    expect(header).to.contain('1 rule: require approval');
    expect(groupFor(el, 'Built-in').textContent).to.contain('Built in');
  });

  it("counts only what the agent's tool set allows", async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        mode="scoped"
        .tools=${tools}
        .mcpServers=${[own]}
        .openSections=${['own']}
        .toolLimit=${{
          sets: ['Lookup only'],
          tools: [{ server_id: 'own', name: 'zeta', decision: 'allow' }],
        }}
      ></tools-editor-component>
    `);
    const count = (title: string) =>
      groupFor(el, title)
        .querySelector('[data-testid="group-count"]')!
        .textContent!.replace(/\s+/g, ' ')
        .trim();
    expect(count('payments')).to.contain('1 of 4 allowed by Lookup only');
    expect(count('Built-in')).to.contain('0 of ');
    const notes = Array.from(
      groupFor(el, 'payments').querySelectorAll('tool-list-item')
    ).map((row: any) => [row.tool.name, row.matchNote]);
    expect(notes).to.deep.include(['zeta', '']);
    expect(notes).to.deep.include(['beta', 'refused: outside Lookup only']);
  });

  it('counts only available enabled tools, as "N of M enabled"', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .tools=${tools}
        .mcpServers=${[own]}
      ></tools-editor-component>
    `);
    const meta = (title: string) =>
      groupFor(el, title)
        .querySelector('[data-testid="group-count"]')!
        .textContent!.replace(/\s+/g, ' ')
        .trim();
    expect(meta('payments')).to.equal('2 of 4 enabled');
    expect(meta('Built-in')).to.equal('1 of 3 enabled · 2 unavailable');
  });

  it('orders rules first, then enabled, then the rest, by name', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .tools=${tools}
        .openSections=${['own']}
        .mcpServers=${[own]}
      ></tools-editor-component>
    `);
    expect(rowNames(groupFor(el, 'payments'))).to.deep.equal([
      'mu',
      'beta',
      'zeta',
      'alpha',
    ]);
    el.sort = 'name';
    await el.updateComplete;
    expect(rowNames(groupFor(el, 'payments'))).to.deep.equal([
      'alpha',
      'beta',
      'mu',
      'zeta',
    ]);
  });

  it('folds unavailable built-in tools under one line', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .tools=${tools.filter((x) => x.source === 'builtin')}
      ></tools-editor-component>
    `);
    const group = groupFor(el, 'Built-in');
    expect(rowNames(group)).to.deep.equal(['ask_user']);
    const fold = group.querySelector('[data-testid="unavailable-fold"]')!;
    expect(fold.textContent).to.contain('2 not available on this instance');
    (fold.querySelector('sl-button') as HTMLElement).click();
    await el.updateComplete;
    expect(rowNames(groupFor(el, 'Built-in'))).to.have.length(3);
  });

  it('shows unavailable tools when the status filter asks for them', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        filtered
        .tools=${tools.filter((x) => x.is_supported === false)}
      ></tools-editor-component>
    `);
    expect(rowNames(groupFor(el, 'Built-in'))).to.have.length(2);
  });

  it('opens matching sections, marks description-only matches, highlights', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        filtered
        query="issue"
        .tools=${[
          t('get_issue', 'builtin', null),
          t('ask_user', 'builtin', null, {
            description: 'Not an issue tracker',
          }),
        ]}
        .mcpServers=${[own]}
      ></tools-editor-component>
    `);
    const group = groupFor(el, 'Built-in');
    expect(group.querySelector('.tool-list')).to.exist;
    const rows = Array.from(group.querySelectorAll('tool-list-item')) as any[];
    expect(rows.map((r) => r.tool.name)).to.deep.equal([
      'get_issue',
      'ask_user',
    ]);
    expect(rows[0].matchNote).to.equal('');
    expect(rows[1].matchNote).to.equal('mentioned in description');
    await rows[0].updateComplete;
    expect(
      rows[0].shadowRoot.querySelector('.tool-name mark').textContent
    ).to.equal('issue');
  });

  it('reports open and closed sections so the page can keep them', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .tools=${tools}
        .mcpServers=${[own]}
        .openSections=${['builtin', 'own']}
      ></tools-editor-component>
    `);
    expect(groupFor(el, 'Built-in').querySelector('.tool-list')).to.exist;
    const changes: any[] = [];
    el.addEventListener('sections-change', (e: Event) =>
      changes.push((e as CustomEvent).detail)
    );
    (
      groupFor(el, 'payments').querySelector('.section-toggle') as HTMLElement
    ).click();
    await el.updateComplete;
    expect(changes.at(-1)).to.deep.equal({
      open: ['builtin'],
      closed: ['own'],
    });
    expect(groupFor(el, 'payments').querySelector('.tool-list')).not.to.exist;
  });

  it('opens a section the user closed earlier when a search matches in it', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        filtered
        query="ask"
        .tools=${[t('ask_user', 'builtin', null)]}
        .mcpServers=${[own]}
        .closedSections=${['builtin']}
      ></tools-editor-component>
    `);
    expect(groupFor(el, 'Built-in').querySelector('.tool-list')).to.exist;
    // Closing it during this search is still honoured.
    (
      groupFor(el, 'Built-in').querySelector('.section-toggle') as HTMLElement
    ).click();
    await el.updateComplete;
    expect(groupFor(el, 'Built-in').querySelector('.tool-list')).not.to.exist;
    // A new search opens it again.
    el.query = 'as';
    await el.updateComplete;
    expect(groupFor(el, 'Built-in').querySelector('.tool-list')).to.exist;
  });

  it('sums and orders by the rules in effect for a scope', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        mode="scoped"
        .tools=${[
          t('alpha', 'builtin', null, ruled),
          t('beta', 'builtin', null),
        ]}
        .scopedToolRules=${{
          alpha: [],
          beta: [{ id: 's1', action: 'allow', is_enabled: true }],
        }}
      ></tools-editor-component>
    `);
    const group = groupFor(el, 'Built-in');
    const header = group
      .querySelector('.section-header')!
      .textContent!.replace(/\s+/g, ' ');
    expect(header).to.contain('1 rule: allow');
    expect(header).not.to.contain('deny');
    expect(rowNames(group)).to.deep.equal(['beta', 'alpha']);
  });

  it('moves between rows with the arrow keys', async () => {
    const el = await fixture<ToolsEditorComponent>(html`
      <tools-editor-component
        .tools=${tools}
        .openSections=${['own']}
        .mcpServers=${[own]}
      ></tools-editor-component>
    `);
    const rows = Array.from(
      groupFor(el, 'payments').querySelectorAll('tool-list-item')
    ) as any[];
    await rows[0].updateComplete;
    const first = rows[0].shadowRoot.querySelector('.expand-toggle');
    first.focus();
    first.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'ArrowDown',
        bubbles: true,
        composed: true,
      })
    );
    expect(rows[1].shadowRoot.activeElement).to.equal(
      rows[1].shadowRoot.querySelector('.expand-toggle')
    );
  });

  describe('imported servers that cannot be reached', () => {
    const agents = [
      {
        display_name: 'Laptop agent',
        managed_mcp_servers: ['local-db', 'docs-template'],
      },
    ];
    const imported = [
      {
        id: 'i1',
        name: 'local-db',
        url: 'http://localhost:7000/mcp',
        created_at: '2026-11-29',
      },
      {
        id: 'i2',
        name: 'docs-template',
        url: 'https://your-server.example/mcp',
        created_at: '2026-11-28',
      },
    ];

    it('groups them under the agent after own servers', async () => {
      const el = await fixture<ToolsEditorComponent>(html`
        <tools-editor-component
          .tools=${tools}
          .mcpServers=${[...imported, own]}
          .agents=${agents}
          instanceHost="app.example.net"
        ></tools-editor-component>
      `);
      expect(groupTitles(el)).to.deep.equal([
        'payments',
        'Imported from Laptop agent',
        'Built-in',
      ]);
      const group = groupFor(el, 'Imported from Laptop agent');
      expect(group.textContent).to.contain('2 unreachable servers');
    });

    it('removes them all after one confirm that lists them', async () => {
      resetConfirmDialogForTests();
      try {
        const el = await fixture<ToolsEditorComponent>(html`
          <tools-editor-component
            .tools=${tools}
            .mcpServers=${[...imported, own]}
            .agents=${agents}
            instanceHost="app.example.net"
          ></tools-editor-component>
        `);
        const removed: string[][] = [];
        el.addEventListener('delete-servers', (e: Event) =>
          removed.push((e as CustomEvent).detail)
        );
        const button = el.shadowRoot!.querySelector(
          '[data-testid="remove-unreachable"]'
        ) as HTMLElement;
        button.click();
        await waitUntil(() => !!document.querySelector('confirm-dialog'));
        const dialog = document.querySelector('confirm-dialog')!;
        await (dialog as any).updateComplete;
        const asked = dialog.shadowRoot?.textContent ?? '';
        expect(asked).to.contain('local-db');
        expect(asked).to.contain('http://localhost:7000/mcp');
        expect(asked).to.contain('docs-template');
        expect(removed).to.deep.equal([]);
        (
          dialog.shadowRoot?.querySelector(
            '[data-testid="confirm-dialog-confirm"]'
          ) as HTMLElement
        ).click();
        await waitUntil(() => removed.length === 1);
        expect(removed[0]).to.deep.equal(['i1', 'i2']);
      } finally {
        resetConfirmDialogForTests();
      }
    });
  });
});

describe('ToolsEditorComponent in a side column', () => {
  it('wraps server headers by its own width, not only the viewport', async () => {
    const column = await fixture<HTMLDivElement>(html`
      <div style="width: 320px">
        <tools-editor-component
          mode="scoped"
          .mcpServers=${[{ id: 'docs', name: 'Shared documents', tool_prefix: 'documents' }]}
          .tools=${[{ name: 'list', source: 'mcp', source_id: 'docs', is_enabled: true }]}
        ></tools-editor-component>
      </div>
    `);
    const root = column.querySelector('tools-editor-component')!.shadowRoot!;
    const header = root.querySelector('.section-header')!;
    const toggle = root.querySelector('.section-toggle')!;
    await waitUntil(() => getComputedStyle(header).flexWrap === 'wrap');
    expect(getComputedStyle(toggle).flexWrap).to.equal('wrap');
    expect(toggle.scrollWidth).to.be.at.most(toggle.clientWidth);
    column.style.width = '700px';
    await waitUntil(() => getComputedStyle(header).flexWrap === 'nowrap');
    expect(getComputedStyle(toggle).flexWrap).to.equal('nowrap');
  });
});
