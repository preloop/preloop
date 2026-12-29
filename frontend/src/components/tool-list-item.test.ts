import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';

import './tool-list-item';
import type { ToolListItem } from './tool-list-item';

/**
 * Regression tests for per-tool justification settings in tool-list-item.
 *
 * Covers:
 *  - Opening the justification dialog populates current mode
 *  - Saving with an existing config_id calls updateToolConfiguration
 *  - Saving without config_id creates a new configuration first
 *  - Inheritance sends null as justification_mode
 *  - tool-updated event fires after save
 */
describe('ToolListItem – justification settings', () => {
  let fetchStub: sinon.SinonStub;

  const baseTool = {
    name: 'bash',
    description: 'Execute shell commands',
    source: 'builtin' as const,
    source_id: null,
    source_name: 'Built-in',
    schema: {},
    is_enabled: true,
    is_supported: true,
    approval_workflow_id: null,
    has_approval_condition: false,
    config_id: null as string | null,
    justification_mode: null as string | null,
  };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    setConsoleSession(null);
    fetchStub.restore();
    localStorage.clear();
  });

  // ---------------------------------------------------------------------------
  // Helpers
  // ---------------------------------------------------------------------------

  function stubApi(opts?: { configId?: string }) {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        // Create tool configuration
        if (url.endsWith('/api/v1/tool-configurations') && method === 'POST') {
          return new Response(
            JSON.stringify({
              id: opts?.configId || 'new-cfg-1',
              ...JSON.parse(String(init?.body)),
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        // Update tool configuration
        if (url.includes('/api/v1/tool-configurations/') && method === 'PUT') {
          return new Response(
            JSON.stringify({
              id: opts?.configId || 'cfg-1',
              ...JSON.parse(String(init?.body)),
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        return new Response(JSON.stringify({}), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    );
  }

  async function createItem(toolOverrides: Partial<typeof baseTool> = {}) {
    const tool = { ...baseTool, ...toolOverrides };
    const el = (await fixture(
      html`<tool-list-item
        .tool=${tool}
        .accessRules=${[]}
        .policies=${[]}
        .features=${{}}
      ></tool-list-item>`
    )) as ToolListItem;
    await el.updateComplete;
    return el;
  }

  // ---------------------------------------------------------------------------
  // Tests
  // ---------------------------------------------------------------------------

  it('puts the server block before the account default', async () => {
    const tool = {
      ...baseTool,
      source: 'mcp',
      gateway_block: 'Server Read-only blocks POST requests.',
    };
    const item = await fixture<ToolListItem>(
      html`<tool-list-item
        .tool=${tool}
        expanded
        mcpDefault="allow"
      ></tool-list-item>`
    );
    expect(item.shadowRoot!.textContent).to.include(tool.gateway_block);
    const ladder = item.shadowRoot!.querySelector('tool-rule-ladder')!;
    expect(ladder.shadowRoot!.textContent).to.include(tool.gateway_block);
  });

  it('opens justification dialog with current mode populated', async () => {
    stubApi();
    const el = await createItem({ justification_mode: 'required' });

    (el as any)._openJustificationDialog();
    await el.updateComplete;

    expect((el as any)._showJustificationDialog).to.be.true;
    expect((el as any)._justificationMode).to.equal('required');
  });

  it('ignores a late confirmation after the profile changes', async () => {
    const cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'operator',
      account: 'workspace',
      scope: 'account',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      permissions: ['manage_tools', 'manage_policies'],
      cache,
    });
    const el = await createItem({ config_id: 'configured' });
    const updated = sinon.spy();
    el.addEventListener('tool-updated', updated);
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.callsFake(async () => {
      await pending;
      return Response.json({
        id: 'configured',
        justification_mode: 'required',
      });
    });
    (el as any)._openJustificationDialog();
    (el as any)._justificationMode = 'required';
    const save = (el as any)._saveJustificationMode();
    await waitUntil(() => fetchStub.calledOnce);
    cache.dispose();
    release();
    await save;
    await el.updateComplete;
    expect(updated.called).to.equal(false);
    expect(el.tool.justification_mode).to.equal(null);
    expect(el.shadowRoot!.querySelector('sl-dialog')).not.to.exist;
  });

  it('keeps edits on failure, checks inheritance and prevents a duplicate save', async () => {
    const el = await createItem({
      config_id: 'configured',
      justification_mode: 'required',
    });
    const updated = sinon.spy();
    el.addEventListener('tool-updated', updated);
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.onFirstCall().callsFake(async () => {
      await pending;
      return Response.json({ detail: 'private failure' }, { status: 403 });
    });
    fetchStub
      .onSecondCall()
      .resolves(Response.json({ id: 'configured', justification_mode: 'off' }));
    fetchStub
      .onThirdCall()
      .resolves(Response.json({ id: 'configured', justification_mode: null }));
    (el as any)._openJustificationDialog();
    await el.updateComplete;
    const dialog = el.shadowRoot!.querySelector('sl-dialog')!;
    const group = dialog.querySelector('sl-radio-group')!;
    group.value = 'inherit';
    group.dispatchEvent(new Event('sl-change'));
    const save = dialog.querySelector('sl-button[variant=primary]')!;
    save.click();
    save.click();
    await waitUntil(() => fetchStub.called);
    expect(fetchStub.callCount).to.equal(1);
    expect(save.disabled).to.equal(true);
    expect(
      dialog.dispatchEvent(
        new CustomEvent('sl-request-close', { cancelable: true })
      )
    ).to.equal(false);
    release();
    await waitUntil(() => !!dialog.querySelector('[role=alert]'));
    expect(dialog.textContent).not.to.include('private failure');
    expect(group.value).to.equal('inherit');
    expect(el.tool.justification_mode).to.equal('required');
    save.click();
    await waitUntil(() => fetchStub.callCount === 2 && !save.disabled);
    expect(updated.called).to.equal(false);
    expect(dialog.open).to.equal(true);
    expect(dialog.querySelector('[role=alert]')).to.exist;
    save.click();
    await waitUntil(() => updated.calledOnce);
    expect(el.tool.justification_mode).to.equal(null);
    expect(el.shadowRoot!.querySelector('sl-dialog')).not.to.exist;
    for (const call of fetchStub.getCalls())
      expect(JSON.parse(call.args[1].body)).to.deep.equal({
        justification_mode: null,
      });
  });

  it('requires an explicit retry when create returns a different saved mode', async () => {
    const el = await createItem();
    fetchStub
      .onFirstCall()
      .resolves(Response.json({ id: 'existing', justification_mode: 'off' }));
    fetchStub
      .onSecondCall()
      .resolves(
        Response.json({ id: 'existing', justification_mode: 'required' })
      );
    (el as any)._openJustificationDialog();
    (el as any)._justificationMode = 'required';
    await (el as any)._saveJustificationMode();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[role=alert]')).to.exist;
    expect(fetchStub.callCount).to.equal(1);
    await (el as any)._saveJustificationMode();
    expect(String(fetchStub.secondCall.args[0])).to.include(
      '/tool-configurations/existing'
    );
    expect(JSON.parse(fetchStub.secondCall.args[1].body)).to.deep.equal({
      justification_mode: 'required',
    });
  });

  it('does not save from a native, read-only or scoped item', async () => {
    const el = await createItem();
    for (const state of [
      { readOnly: true },
      { readOnly: false, mode: 'scoped' },
      { mode: 'global', tool: { ...el.tool, source: 'agent' } },
    ]) {
      Object.assign(el, state);
      (el as any)._openJustificationDialog();
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('sl-dialog')).not.to.exist;
      await (el as any)._saveJustificationMode();
    }
    expect(fetchStub.called).to.equal(false);
  });

  it('inherits the account setting when tool has no mode', async () => {
    stubApi();
    const el = await createItem({ justification_mode: null });

    (el as any)._openJustificationDialog();
    await el.updateComplete;

    expect((el as any)._justificationMode).to.equal('inherit');
  });

  it('creates new config when saving justification on tool without config_id', async () => {
    stubApi({ configId: 'new-cfg-1' });
    const el = await createItem({ config_id: null });

    (el as any)._justificationMode = 'required';
    await (el as any)._saveJustificationMode();

    const createCall = fetchStub.getCalls().find((c) => {
      const url = String(c.args[0]);
      const method = String(
        (c.args[1] as RequestInit | undefined)?.method || 'GET'
      ).toUpperCase();
      return url.endsWith('/api/v1/tool-configurations') && method === 'POST';
    });

    expect(createCall).to.exist;
    const body = JSON.parse(
      (createCall!.args[1] as RequestInit).body as string
    );
    expect(body.justification_mode).to.equal('required');
    expect(body.tool_name).to.equal('bash');
  });

  it('updates existing config when config_id is present', async () => {
    stubApi({ configId: 'cfg-existing' });
    const el = await createItem({ config_id: 'cfg-existing' });

    (el as any)._justificationMode = 'optional';
    await (el as any)._saveJustificationMode();

    const updateCall = fetchStub.getCalls().find((c) => {
      const url = String(c.args[0]);
      const method = String(
        (c.args[1] as RequestInit | undefined)?.method || 'GET'
      ).toUpperCase();
      return (
        url.includes('/api/v1/tool-configurations/cfg-existing') &&
        method === 'PUT'
      );
    });

    expect(updateCall).to.exist;
    const body = JSON.parse(
      (updateCall!.args[1] as RequestInit).body as string
    );
    expect(body.justification_mode).to.equal('optional');
  });

  it('sends null justification_mode when inheriting', async () => {
    stubApi({ configId: 'cfg-1' });
    const el = await createItem({ config_id: 'cfg-1' });

    (el as any)._justificationMode = 'inherit';
    await (el as any)._saveJustificationMode();

    const updateCall = fetchStub.getCalls().find((c) => {
      const url = String(c.args[0]);
      const method = String(
        (c.args[1] as RequestInit | undefined)?.method || 'GET'
      ).toUpperCase();
      return url.includes('/api/v1/tool-configurations/') && method === 'PUT';
    });

    expect(updateCall).to.exist;
    const body = JSON.parse(
      (updateCall!.args[1] as RequestInit).body as string
    );
    expect(body.justification_mode).to.be.null;
  });

  it('dispatches tool-updated event after save', async () => {
    stubApi({ configId: 'cfg-1' });
    const el = await createItem({ config_id: 'cfg-1' });

    let eventFired = false;
    el.addEventListener('tool-updated', () => {
      eventFired = true;
    });

    (el as any)._justificationMode = 'required';
    await (el as any)._saveJustificationMode();

    expect(eventFired).to.be.true;
  });

  it('closes dialog after successful save', async () => {
    stubApi({ configId: 'cfg-1' });
    const el = await createItem({ config_id: 'cfg-1' });

    (el as any)._showJustificationDialog = true;
    (el as any)._justificationMode = 'optional';
    await (el as any)._saveJustificationMode();

    expect((el as any)._showJustificationDialog).to.be.false;
  });

  // ---------------------------------------------------------------------------
  // B-T1 / B-T4: a native row states the effective policy, and keeps its name
  // at phone width.
  // ---------------------------------------------------------------------------

  async function createNativeItem(
    toolOverrides: Partial<typeof baseTool> = {},
    accountAsksByDefault: boolean | null = false
  ) {
    const tool = {
      ...baseTool,
      name: 'Bash',
      source: 'agent',
      source_name: 'Claude Code',
      adapters: ['Claude Code', 'OpenCode'],
      ...toolOverrides,
    };
    const el = (await fixture(
      html`<tool-list-item
        .tool=${tool}
        .accessRules=${[]}
        .policies=${[]}
        .features=${{}}
        .accountAsksByDefault=${accountAsksByDefault}
      ></tool-list-item>`
    )) as ToolListItem;
    await el.updateComplete;
    return el;
  }

  function ruleSummaryText(el: ToolListItem) {
    return el.shadowRoot
      ?.querySelector('.no-rules')
      ?.textContent?.replace(/\s+/g, ' ')
      .trim();
  }

  it('carries the unmatched MCP policy into the rule summary and expanded row', async () => {
    stubApi();
    const el = await createItem();
    el.tool = { ...el.tool, source: 'mcp' };
    for (const [action, text] of [
      ['allow', 'allows every call'],
      ['deny', 'blocks every call'],
      ['require_approval', 'requires approval'],
      ['approve_first_use', 'approval before first use'],
    ] as const) {
      el.mcpDefault = action;
      await el.updateComplete;
      expect(ruleSummaryText(el)).to.contain(text);
      expect((el as any)._emptyRulesMessage()).to.contain(text);
    }
    el.mcpDefault = null;
    await el.updateComplete;
    expect(ruleSummaryText(el)).to.equal('No active rules');
    expect((el as any)._emptyRulesMessage()).not.to.contain('allowed');
    el.tool = { ...el.tool, approval_workflow_id: 'workflow' };
    el.mcpDefault = 'allow';
    await el.updateComplete;
    expect(ruleSummaryText(el)).to.contain('tool requires approval');
    el.tool = { ...el.tool, shadowed: true };
    await el.updateComplete;
    expect(ruleSummaryText(el)).to.contain('unavailable');
  });

  it('links the fallback rung to the account defaults that govern unmatched MCP calls', async () => {
    stubApi();
    const el = await createItem();
    el.tool = {
      ...el.tool,
      source: 'mcp',
      source_id: 'server-1',
      source_name: 'Records',
    };
    el.expanded = true;
    await el.updateComplete;
    expect(ruleSummaryText(el)).to.equal('No active rules');
    const editor = el.shadowRoot!.querySelector('tool-rule-ladder')!;
    await editor.updateComplete;
    expect(
      editor.shadowRoot!.querySelector('.fallback')?.textContent
    ).to.contain('Unavailable');
    expect(
      editor.shadowRoot!.querySelector('.fallback a')?.getAttribute('href')
    ).to.equal('/console/policies?defaults=1');
    el.tool = { ...el.tool, approval_workflow_id: 'workflow-1' };
    await el.updateComplete;
    expect(ruleSummaryText(el)).to.contain('tool requires approval');
  });

  it('says a ruleless native tool asks a human when the account default is on', async () => {
    stubApi();
    const el = await createNativeItem({ is_enabled: true }, true);

    expect(ruleSummaryText(el)).to.equal(
      'No rules · asks a human (account default)'
    );
    expect((el as any)._emptyRulesMessage()).to.contain(
      'ask a human first, from the account default'
    );
  });

  it('says a ruleless native tool is allowed when the account default is off', async () => {
    stubApi();
    const el = await createNativeItem({ is_enabled: true }, false);

    expect(ruleSummaryText(el)).to.equal('No rules · allowed');
    expect((el as any)._emptyRulesMessage()).to.contain(
      'All calls to this tool are allowed'
    );
  });

  it('says only No rules when the account default is unread', async () => {
    stubApi();
    const el = await createNativeItem({ is_enabled: true }, null);

    expect(ruleSummaryText(el)).to.equal('No rules');
    expect(ruleSummaryText(el)).to.not.include('allowed');
    expect(ruleSummaryText(el)).to.not.include('asks a human');
    expect((el as any)._emptyRulesMessage()).to.equal(
      'No access rules configured.'
    );
    expect((el as any)._emptyRulesMessage()).to.not.include('allowed');
    expect((el as any)._emptyRulesMessage()).to.not.include('ask a human');
  });

  it('says a ruleless native tool is blocked when the switch is on', async () => {
    stubApi();
    const el = await createNativeItem({ is_enabled: false }, true);

    expect(ruleSummaryText(el)).to.equal('No rules · blocked');
  });

  it('passes a rule delete or reorder up once, with the tool attached', async () => {
    stubApi();
    const el = await createItem();
    el.mode = 'scoped';
    el.expanded = true;
    await el.updateComplete;
    const editor = el.shadowRoot?.querySelector(
      'governance-rule-set-editor'
    ) as HTMLElement;
    expect(editor).to.exist;

    const seen: Array<{ type: string; detail: any }> = [];
    const record = (event: Event) =>
      seen.push({ type: event.type, detail: (event as CustomEvent).detail });
    document.addEventListener('delete-rule', record);
    document.addEventListener('reorder-rules', record);
    try {
      for (const type of ['delete-rule', 'reorder-rules']) {
        editor.dispatchEvent(
          new CustomEvent(type, {
            detail: {
              toolName: 'bash',
              rule: { id: 'r1' },
              reorderedRules: [],
            },
            bubbles: true,
            composed: true,
          })
        );
      }
    } finally {
      document.removeEventListener('delete-rule', record);
      document.removeEventListener('reorder-rules', record);
    }
    expect(seen.map((event) => event.type)).to.deep.equal([
      'delete-rule',
      'reorder-rules',
    ]);
    expect(seen.every((event) => event.detail.tool?.name === 'bash')).to.equal(
      true
    );
  });

  it('counts rules with the shared action words and colours', async () => {
    stubApi();
    const rule = (id: string, action: string) => ({
      id,
      action,
      condition_expression: null,
      condition_type: 'cel',
      priority: 1,
      description: null,
      is_enabled: true,
      approval_workflow_id: null,
    });
    const el = (await fixture(
      html`<tool-list-item
        .tool=${{ ...baseTool, source: 'mcp', source_name: 'Example MCP' }}
        .accessRules=${[
          rule('r1', 'require_approval'),
          rule('r2', 'require_approval'),
          rule('r3', 'deny'),
        ]}
        .policies=${[]}
        .features=${{}}
      ></tool-list-item>`
    )) as ToolListItem;
    await el.updateComplete;

    const counts = Array.from(
      el.shadowRoot?.querySelectorAll('.rule-count') ?? []
    );
    expect(
      counts.map((c) => c.textContent?.replace(/\s+/g, ' ').trim())
    ).to.deep.equal(['1 rule: deny', '2 rules: require approval']);
    expect(counts[1].classList.contains('warning')).to.equal(true);
    expect(counts[1].getAttribute('title')).to.equal(
      '2 require approval rules'
    );
  });

  it('names a single rule by its own words', async () => {
    stubApi();
    const el = (await fixture(
      html`<tool-list-item
        .tool=${{ ...baseTool, source: 'mcp', source_name: 'Stripe' }}
        .accessRules=${[
          {
            id: 'r1',
            action: 'require_approval',
            condition_expression: "args.op in ['PostRefunds']",
            condition_type: 'cel',
            priority: 0,
            description: 'refunds require human approval',
            is_enabled: true,
            approval_workflow_id: null,
          },
        ]}
        .policies=${[]}
        .features=${{}}
      ></tool-list-item>`
    )) as ToolListItem;
    await el.updateComplete;
    const pill = el.shadowRoot!.querySelector('.rule-count')!;
    expect(pill.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'refunds require human approval'
    );
  });

  it('labels the native switch with the verb Block', async () => {
    stubApi();
    const el = await createNativeItem();

    const toggle = el.shadowRoot?.querySelector('.tool-toggle sl-switch');
    expect(
      toggle?.querySelector('.switch-label')?.textContent?.trim()
    ).to.equal('Block');
    // The accessible name says which tool it blocks.
    expect(toggle?.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
      'Block Bash'
    );
  });

  it('labels the MCP switch Enabled instead of leaving it blank', async () => {
    stubApi();
    const el = await createItem({
      source: 'mcp',
      source_name: 'Example',
    } as any);

    const toggle = el.shadowRoot?.querySelector('.tool-toggle sl-switch');
    expect(
      toggle?.querySelector('.switch-label')?.textContent?.trim()
    ).to.equal('Enabled');
    expect(toggle?.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
      'Enabled bash'
    );
    // Named for assistive tech, not printed beside every switch: on a
    // disabled tool a visible "Enabled" reads as the wrong status.
    expect(
      toggle?.querySelector('.switch-label')?.classList.contains('sr-only')
    ).to.be.true;
  });

  it('opens the rules from a keyboard-reachable button with aria-expanded', async () => {
    stubApi();
    const el = await createItem();
    let toggles = 0;
    el.addEventListener('toggle-expand', () => toggles++);

    const button = el.shadowRoot?.querySelector(
      '.tool-header button.expand-toggle'
    ) as HTMLButtonElement;
    expect(button).to.exist;
    expect(button.getAttribute('aria-expanded')).to.equal('false');
    expect(button.getAttribute('aria-label')).to.equal('Rules for bash');

    button.click();
    // One toggle, not two: the row's own click handler must not also fire.
    expect(toggles).to.equal(1);

    el.expanded = true;
    await el.updateComplete;
    expect(button.getAttribute('aria-expanded')).to.equal('true');
  });

  it('keeps the tool name in the row header at 390px', async () => {
    stubApi();
    await setViewport({ width: 390, height: 844 });
    const el = await createNativeItem({ is_enabled: true }, true);
    await el.updateComplete;

    const name = el.shadowRoot?.querySelector('.tool-name') as HTMLElement;
    const badges = el.shadowRoot?.querySelector('.tool-badges') as HTMLElement;
    expect(name.textContent?.trim()).to.equal('Bash');
    expect(name.getBoundingClientRect().width).to.be.greaterThan(20);
    // Tags sit on their own line beneath the name, not beside it.
    expect(badges.getBoundingClientRect().top).to.be.greaterThan(
      name.getBoundingClientRect().top
    );

    await setViewport({ width: 1280, height: 800 });
  });

  it('keeps the MCP tool settings menu right of the name at 390px', async () => {
    stubApi();
    await setViewport({ width: 390, height: 844 });
    const el = await createItem({
      source: 'mcp',
      source_name: 'GitHub',
    } as any);
    await el.updateComplete;

    const name = el.shadowRoot?.querySelector('.tool-name') as HTMLElement;
    const menu = el.shadowRoot?.querySelector('.tool-menu') as HTMLElement;
    expect(menu).to.exist;
    // The wrapper has no order of its own without .tool-menu, so it would
    // sort with the chevron and land left of the name.
    expect(menu.getBoundingClientRect().left).to.be.greaterThan(
      name.getBoundingClientRect().left
    );

    await setViewport({ width: 1280, height: 800 });
  });

  it('mounts the settings menu on first use and still reaches justification', async () => {
    stubApi();
    const el = await createItem({ source: 'mcp' } as any);
    await el.updateComplete;
    // No dropdown per row until it is used: it made long lists quadratic.
    expect(el.shadowRoot!.querySelector('sl-dropdown')).not.to.exist;
    (
      el.shadowRoot!.querySelector('[label="Tool settings"]') as HTMLElement
    ).click();
    await el.updateComplete;
    const dropdown = el.shadowRoot!.querySelector('sl-dropdown') as any;
    expect(dropdown).to.exist;
    await waitUntil(() => dropdown.open, 'menu did not open');
    (el.shadowRoot!.querySelector('sl-menu-item') as HTMLElement).click();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('sl-dialog[open]')).to.exist;
  });

  it('renders no closed justification dialog in a row', async () => {
    stubApi();
    const el = await createItem({ source: 'mcp' } as any);
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('sl-dialog')).not.to.exist;
  });

  it('shows per-tool schema token estimate', async () => {
    stubApi();
    const el = await createItem({ schema_tokens_estimate: 245 } as any);
    await el.updateComplete;

    const badge = el.shadowRoot?.querySelector('.schema-tokens');
    expect(badge).to.exist;
    expect(badge!.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
      '~245 tokens/request'
    );
  });
});
