import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './code-read-settings';

describe('Code Mode reads', () => {
  const page = {
    locked: false,
    revision: 'one',
    tools: [{ id: 'list', server: 'Archive', name: 'list_items' }],
    selected: [] as string[],
  };
  beforeEach(() => localStorage.setItem('accessToken', 'example'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('saves an explicit selection with its revision', async () => {
    const calls: unknown[] = [];
    sinon.stub(window, 'fetch').callsFake(async (_, init) => {
      if (init?.method === 'PUT') {
        calls.push(JSON.parse(String(init.body)));
        return Response.json({ ...page, revision: 'two', selected: ['list'] });
      }
      return Response.json(page);
    });
    const el = await fixture(html`<code-read-settings></code-read-settings>`);
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    const box = root.querySelector('sl-checkbox')!;
    expect(root.textContent)
      .to.include('REST services')
      .and.include('read verb');
    expect(box.checked).to.equal(false);
    box.checked = true;
    box.dispatchEvent(new Event('sl-change'));
    await waitUntil(
      () => !root.querySelector('sl-button[variant=primary]')!.disabled
    );
    root.querySelector('sl-button[variant=primary]')!.click();
    await waitUntil(() => calls.length === 1);
    expect(calls).to.deep.equal([{ revision: 'one', selected: ['list'] }]);
  });

  it('leaves operator configuration read only', async () => {
    sinon
      .stub(window, 'fetch')
      .resolves(Response.json({ ...page, locked: true }));
    const el = await fixture(html`<code-read-settings></code-read-settings>`);
    const root = el.shadowRoot!;
    await waitUntil(() => root.textContent!.includes('operator'));
    expect(root.querySelector('sl-button[variant=primary]')).to.equal(null);
    expect(root.querySelector('sl-checkbox')).to.equal(null);
  });

  it('reloads a concurrent edit without replaying the old selection', async () => {
    const fetch = sinon.stub(window, 'fetch');
    fetch
      .onFirstCall()
      .resolves(Response.json({ ...page, selected: ['list'] }));
    fetch.onSecondCall().resolves(Response.json({}, { status: 409 }));
    fetch.onThirdCall().resolves(Response.json({ ...page, revision: 'two' }));
    const el = await fixture(html`<code-read-settings></code-read-settings>`);
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    root.querySelector('sl-button[variant=text]')!.click();
    await waitUntil(
      () => !root.querySelector('sl-button[variant=primary]')!.disabled
    );
    root.querySelector('sl-button[variant=primary]')!.click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('sl-button[variant=primary]')).to.equal(null);
    expect(JSON.parse(String(fetch.secondCall.args[1]?.body))).to.deep.equal({
      revision: 'one',
      selected: [],
    });
    root.querySelector('sl-button:not([slot])')!.click();
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    expect(root.querySelector('sl-checkbox')!.checked).to.equal(false);
    expect(fetch.callCount).to.equal(3);
  });

  it('lets managers remove unavailable selections', async () => {
    sinon
      .stub(window, 'fetch')
      .resolves(Response.json({ ...page, unavailable: 1 }));
    const el = await fixture(html`<code-read-settings></code-read-settings>`);
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    expect(root.textContent).to.include('unavailable');
    expect(root.querySelector('sl-button[variant=primary]')!.disabled).to.equal(
      false
    );
  });
});
