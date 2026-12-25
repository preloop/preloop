import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { Router } from '../router';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import { ToolSetsPanel } from './tool-sets-panel';
import './tool-sets-panel';
import { ToolSetBinding } from './tool-set-binding';
import './tool-set-binding';

describe('Tool set membership', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });
  it('opens Assign with only the selected set in the new console', async () => {
    localStorage.setItem('accessToken', 'test');
    const set = {
      id: 's',
      name: 'Lookup',
      slug: 'lookup',
      enabled: true,
      members: [],
      rules: [],
      bound_callers: [],
    };
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify([set])));
    setNewConsoleForTest(true);
    try {
      const el = await fixture<ToolSetsPanel>(
        html`<tool-sets-panel></tool-sets-panel>`
      );
      const root = el.shadowRoot!;
      root.querySelector('summary')!.click();
      const row = () =>
        root
          .querySelector('console-windowed-list')
          ?.shadowRoot?.querySelector('tr.data');
      await waitUntil(() => row()?.querySelector('sl-button[href]'));
      expect(row()?.textContent).to.contain('Lookup');
      expect(
        row()?.querySelector('sl-button[href]')?.getAttribute('href')
      ).to.equal('/console/people/access?give=&set=s');
      row()?.querySelector('sl-button')?.click();
      await el.updateComplete;
      expect(
        root.querySelector('.actions sl-button[href]')?.getAttribute('href')
      ).to.equal('/console/people/access?give=&set=s');
      setNewConsoleForTest(false);
      el.requestUpdate();
      await el.updateComplete;
      expect(root.querySelector('.actions sl-button[href]')).not.to.exist;
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('routes removing an existing member limit to review without clearing it', async () => {
    localStorage.setItem('accessToken', 'test');
    const go = sinon.stub(Router, 'go');
    const reads = sinon.stub(window, 'fetch').callsFake(
      async (url) =>
        new Response(
          JSON.stringify(
            String(url).endsWith('/callers')
              ? [{ kind: 'users', id: 'u', name: 'Member', tool_set_id: 's' }]
              : [
                  {
                    id: 's',
                    name: 'Tools',
                    slug: 'tools',
                    enabled: true,
                    members: [],
                    rules: [],
                    bound_callers: [],
                  },
                ]
          )
        )
    );
    setNewConsoleForTest(true);
    try {
      const el = await fixture<ToolSetsPanel>(
        html`<tool-sets-panel></tool-sets-panel>`
      );
      const root = el.shadowRoot!;
      root.querySelector('summary')!.click();
      const pick = () =>
        root
          .querySelector('console-windowed-list')
          ?.shadowRoot?.querySelector<HTMLElement>('tr.data sl-button');
      await waitUntil(() => pick());
      pick()!.click();
      await waitUntil(() =>
        root.querySelector<HTMLElement>('.actions sl-button:not([href])')
      );
      root
        .querySelector<HTMLElement>('.actions sl-button:not([href])')!
        .click();
      await waitUntil(() =>
        root.querySelector<HTMLElement>('sl-dialog tbody sl-button')
      );
      root.querySelector<HTMLElement>('sl-dialog tbody sl-button')!.click();
      expect(
        go.calledWith('/console/people/access?give=u&kind=users&set=clear')
      ).to.be.true;
      expect(reads.getCalls().some((c) => c.args[1]?.method === 'PUT')).to.be
        .false;
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('copies discovery URLs for saved sets without modifying the draft', async () => {
    localStorage.setItem('accessToken', 'test');
    const fetch = sinon.stub(window, 'fetch').callsFake(async () =>
      Response.json(
        ['support', 'reports', 'disabled'].map((slug) => ({
          id: slug,
          name: slug,
          slug,
          enabled: slug !== 'disabled',
          members: [],
        }))
      )
    );
    const el = await fixture<ToolSetsPanel>(
      html`<tool-sets-panel></tool-sets-panel>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('option[value="reports"]'));
    const select = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Tool set"]'
    )!;
    for (const slug of ['support', 'reports']) {
      select.value = slug;
      select.dispatchEvent(new Event('change'));
      await el.updateComplete;
      const toggle = root.querySelector<HTMLInputElement>('sl-switch')!;
      expect(toggle).to.exist;
      expect(toggle.checked).to.equal(false);
      const copy = root.querySelector<HTMLInputElement>('sl-copy-button')!;
      const url = location.origin + '/mcp/v1/sets/' + slug;
      expect(copy.value).to.equal(url);
      toggle.checked = true;
      toggle.dispatchEvent(new Event('sl-change'));
      await el.updateComplete;
      expect(copy.value).to.equal(url + '/discovery');
      expect(
        root.querySelector<HTMLButtonElement>('sl-button[type=submit]')!
          .disabled
      ).to.be.true;
    }
    select.value = 'disabled';
    select.dispatchEvent(new Event('change'));
    await el.updateComplete;
    expect(root.querySelector('.endpoint, sl-copy-button, sl-switch')).to.be
      .null;
    expect(root.textContent).to.include('Enable this tool set');
    const requests = fetch
      .getCalls()
      .filter((c) => String(c.args[0]).endsWith('/tool-sets'));
    expect(requests.map((c) => c.args[1]?.method)).to.eql(['GET']);
  });

  it('searches and saves the upstream identity of the last of 450 tools', async () => {
    localStorage.setItem('accessToken', 'test');
    let body: Record<string, unknown> | undefined;
    let saved: Record<string, unknown> | undefined;
    sinon.stub(window, 'fetch').callsFake(async (_url, init) => {
      if (init?.method === 'POST' || init?.method === 'PUT') {
        body = JSON.parse(init.body as string);
        saved = { ...body, id: 'support-id', bound_callers: [] };
        return new Response(JSON.stringify(saved));
      }
      return new Response(JSON.stringify(saved ? [saved] : []));
    });
    const tools = Array.from({ length: 450 }, (_, i) => ({
      name: 'desk_lookup_' + i,
      upstream_name: 'lookup_' + i,
      source: 'mcp',
      source_id: 'example-server',
      source_name: 'Desk',
    }));
    const el = await fixture<ToolSetsPanel>(
      html`<tool-sets-panel .tools=${tools}></tool-sets-panel>`
    );
    const root = el.shadowRoot!;
    await waitUntil(
      () =>
        root.textContent?.includes(
          'All tools connects to your account endpoint'
        ) ?? false
    );
    const switcher = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Tool set"]'
    )!;
    switcher.value = '+';
    switcher.dispatchEvent(new Event('change'));
    await el.updateComplete;
    const input = (label: string, value: string) => {
      const elem = root.querySelector<HTMLInputElement>(
        `sl-input[label="${label}"]`
      )!;
      elem.value = value;
      elem.dispatchEvent(new Event('sl-input'));
    };
    input('Name', 'Support');
    await el.updateComplete;
    expect(root.textContent).to.include('Reads run, changes need approval');
    expect(root.querySelectorAll('.choices input')).to.have.length(40);
    input('Search servers and tools', 'lookup_449');
    await el.updateComplete;
    const check = root.querySelector<HTMLInputElement>('.choices input')!;
    check.click();
    await el.updateComplete;
    const rule = root.querySelector<HTMLSelectElement>('.choice select')!;
    rule.value = 'deny';
    rule.dispatchEvent(new Event('change'));
    const readonly = Array.from(
      root.querySelectorAll<HTMLElement & { checked: boolean }>('sl-checkbox')
    ).find((c) => c.textContent?.includes('Read-only'))!;
    readonly.checked = true;
    readonly.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(root.textContent).to.include('0 tools remain');
    expect(root.textContent).to.include('No read-only hint');
    root
      .querySelector('form')!
      .dispatchEvent(new Event('submit', { cancelable: true }));
    await waitUntil(() => body?.read_only === true);
    expect(body!.slug).to.equal('support');
    expect(body!.read_only).to.be.true;
    expect(body!.rules).to.deep.equal([
      {
        mcp_server_id: 'example-server',
        tool_name: 'lookup_449',
        decision: 'deny',
      },
    ]);
    expect(body!.members).to.deep.equal([
      { mcp_server_id: 'example-server', tool_name: 'lookup_449' },
    ]);
  });
  it('shows inherited rules and excludes one tool from a whole server in place', async () => {
    localStorage.setItem('accessToken', 'test');
    const toolSet = {
      id: 's',
      slug: 'support',
      name: 'Support',
      enabled: true,
      members: [{ mcp_server_id: 'desk', tool_name: null }],
      rules: [],
      bound_callers: [],
    };
    sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response(JSON.stringify([toolSet])));
    const tools = [
      {
        name: 'desk_reply',
        source_id: 'desk',
        source: 'mcp',
        upstream_name: 'reply',
        source_name: 'Desk',
        is_enabled: true,
        access_rules: [
          {
            action: 'require_approval',
            is_enabled: true,
            description: 'Review replies',
            condition_expression: 'true',
          },
        ],
      },
    ];
    const el = await fixture<ToolSetsPanel>(
      html`<tool-sets-panel
        .tools=${tools}
        .servers=${[{ id: 'desk', name: 'Desk' }]}
      ></tool-sets-panel>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('option[value="s"]'));
    const switcher = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Tool set"]'
    )!;
    switcher.value = 's';
    switcher.dispatchEvent(new Event('change'));
    await el.updateComplete;
    expect(switcher.value).to.equal('s');
    expect(root.querySelector('sl-dialog[open]')).to.equal(null);
    const row = Array.from(root.querySelectorAll('.choice')).find((c) =>
      c.textContent?.includes('desk_reply')
    )!;
    expect(row.textContent).to.contain('Review replies');
    const include = row.querySelector('input')!;
    expect(include.checked).to.equal(true);
    include.click();
    await el.updateComplete;
    expect(include.checked).to.equal(false);
    expect(row.querySelector('select')!.value).to.equal('deny');
  });
  it('offers the account code presets and persists the change ceiling', async () => {
    localStorage.setItem('accessToken', 'test');
    sinon.stub(window, 'fetch').callsFake(async () => Response.json([]));
    const el = await fixture<ToolSetsPanel>(
      html`<tool-sets-panel
        .tools=${[{ source: 'mcp', source_id: 'desk', upstream_name: 'execute', name: 'execute', is_enabled: true, code_inspection: true }]}
      ></tool-sets-panel>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !root.querySelector('select')?.disabled);
    const select = root.querySelector('select')!;
    select.value = '+';
    select.dispatchEvent(new Event('change'));
    await el.updateComplete;
    root.querySelector<HTMLInputElement>('.choices input')!.click();
    await el.updateComplete;
    const preset = root.querySelector<HTMLSelectElement>('.choice select')!;
    expect(preset.textContent).to.contain('Deny deletes, approve other writes');
    preset.value = 'code_no_delete';
    preset.dispatchEvent(new Event('change'));
    const mode = Array.from(root.querySelectorAll('sl-checkbox')).find((c) =>
      c.textContent?.includes('Reads run')
    )!;
    Object.assign(mode, { checked: true });
    mode.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect((el as any).draft.approve_changes).to.equal(true);
    expect((el as any).draft.rules[0]).to.deep.include({
      decision: 'require_approval',
      preset: 'code_no_delete',
    });
  });
  it('puts Cancel before Create tool set in the dialog, at the right edge', async () => {
    localStorage.setItem('accessToken', 'test');
    sinon.stub(window, 'fetch').callsFake(async () => Response.json([]));
    const el = await fixture<ToolSetsPanel>(
      html`<tool-sets-panel create-only .tools=${[]}></tool-sets-panel>`
    );
    const footer = () =>
      el.shadowRoot!.querySelector<HTMLElement>('sl-dialog footer');
    await waitUntil(footer);
    expect(
      [...footer()!.querySelectorAll('sl-button')].map((b) =>
        b.textContent!.trim()
      )
    ).to.deep.equal(['Cancel', 'Create tool set']);
    const last = footer()!.querySelector('sl-button:last-of-type')!;
    expect(last.getBoundingClientRect().right).to.be.closeTo(
      footer()!.getBoundingClientRect().right,
      1
    );
  });
  it('keeps the existing binding visible when an update fails', async () => {
    localStorage.setItem('accessToken', 'test');
    sinon
      .stub(window, 'fetch')
      .resolves(new Response('{"detail":"Set unavailable"}', { status: 404 }));
    const el = await fixture<ToolSetBinding>(
      html`<tool-set-binding
        .sets=${[{ id: 'support', name: 'Support' }]}
        value="support"
        path="/keys/example"
      ></tool-set-binding>`
    );
    const control = el.shadowRoot!.querySelector('select')!;
    control.value = '';
    control.dispatchEvent(new Event('change'));
    await waitUntil(() => !!el.shadowRoot!.querySelector('[role=alert]'));
    expect(control.value).to.equal('support');
    expect(el.value).to.equal('support');
  });
});
