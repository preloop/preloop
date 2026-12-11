import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ToolSetsPanel } from './tool-sets-panel';
import './tool-sets-panel';
import { ToolSetBinding } from './tool-set-binding';
import './tool-set-binding';

describe('Tool set membership', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });
  it('searches and saves the upstream identity of the last of 450 tools', async () => {
    localStorage.setItem('accessToken', 'test');
    let body: Record<string, unknown> | undefined;
    sinon.stub(window, 'fetch').callsFake(async (_url, init) => {
      if (init?.method === 'POST') body = JSON.parse(init.body as string);
      return new Response(JSON.stringify([]));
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
      () => root.textContent?.includes('No tool sets yet') ?? false
    );
    root.querySelector<HTMLElement>('header sl-button')!.click();
    await el.updateComplete;
    const input = (label: string, value: string) => {
      const elem = root.querySelector<HTMLInputElement>(
        `sl-input[label="${label}"]`
      )!;
      elem.value = value;
      elem.dispatchEvent(new Event('sl-input'));
    };
    expect(root.querySelectorAll('.choices input')).to.have.length(40);
    input('Name', 'Support');
    await el.updateComplete;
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
    root
      .querySelector('form')!
      .dispatchEvent(new Event('submit', { cancelable: true }));
    await waitUntil(() => Boolean(body));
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
