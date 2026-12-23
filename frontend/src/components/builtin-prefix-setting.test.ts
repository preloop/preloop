import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './builtin-prefix-setting';
import { setBuiltinPrefix, toolLabel } from '../utils/tool-label';

describe('Built-in tool prefix', () => {
  afterEach(() => {
    setBuiltinPrefix(false);
    sinon.restore();
    localStorage.clear();
  });
  it('refreshes labels even when the editor closes before the PUT returns', async () => {
    localStorage.setItem('accessToken', 'test');
    let resolve!: (response: Response) => void;
    const pending = new Promise<Response>((done) => (resolve = done));
    sinon
      .stub(window, 'fetch')
      .callsFake(async (_, init) =>
        init?.method === 'PUT'
          ? pending
          : Response.json({ defaults: { prefix_builtin_tools: false } })
      );
    const node = await fixture(
      html`<builtin-prefix-setting></builtin-prefix-setting>`
    );
    const field = node.shadowRoot!.querySelector('input')!;
    await waitUntil(() => !field.disabled);
    field.click();
    node.remove();
    const tool = { name: 'search', source: 'builtin' };
    expect(toolLabel(tool)).to.equal('search');
    resolve(Response.json({ defaults: { prefix_builtin_tools: true } }));
    await waitUntil(() => toolLabel(tool) === 'preloop_search');
  });

  it('sends only the prefix and shows only confirmed changes', async () => {
    localStorage.setItem('accessToken', 'test');
    const writes: unknown[] = [];
    sinon.stub(window, 'fetch').callsFake(async (_, init) => {
      if (init?.method === 'PUT') writes.push(JSON.parse(String(init.body)));
      return Response.json({
        defaults: { prefix_builtin_tools: writes.length > 0 },
      });
    });
    const node = await fixture(
      html`<builtin-prefix-setting></builtin-prefix-setting>`
    );
    const field = node.shadowRoot!.querySelector('input')!;
    await waitUntil(() => !field.disabled);
    expect(field.checked).to.be.false;
    field.click();
    await waitUntil(() => field.checked);
    expect(writes).to.deep.equal([{ prefix_builtin_tools: true }]);
    field.click();
    await waitUntil(() =>
      node.shadowRoot!.textContent!.includes('Could not save')
    );
    expect(field.checked).to.be.true;
  });
});
