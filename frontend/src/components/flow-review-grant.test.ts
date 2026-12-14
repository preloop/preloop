import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './flow-review-grant';
import type { FlowReviewGrant } from './flow-review-grant';
import { invalidateApiCaches } from '../api';

const flows = [
  { id: 'reviewer', name: 'Reviewer', is_preset: false, is_enabled: true },
  { id: 'canary', name: 'Canary', is_preset: false, is_enabled: true },
  { id: 'report', name: 'Report', is_preset: false, is_enabled: false },
];

describe('Flow review grant', () => {
  let saved: Record<string, unknown> | null;
  const json = (body: unknown): Response =>
    new Response(JSON.stringify(body), { status: 200 });
  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-token');
    saved = null;
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (url.includes('/review-grant')) {
        if (init?.method === 'PUT') {
          saved = JSON.parse(String(init.body));
          return json(saved);
        }
        return json({
          mode: 'account',
          flow_ids: [],
          project_id: null,
          exclude_flow_ids: ['canary'],
          include_disabled: false,
        });
      }
      return json(flows);
    });
  });
  afterEach(() => {
    sinon.restore();
    invalidateApiCaches();
    localStorage.clear();
  });

  it('uses the editor inventory without a second catalog request', async () => {
    const loadFlows = sinon.stub().resolves({ flows, truncated: false });
    const el = await fixture<FlowReviewGrant>(
      html`<flow-review-grant
        flowId="reviewer"
        .loadFlows=${loadFlows}
      ></flow-review-grant>`
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector('select[multiple] option')
    );
    expect(loadFlows.callCount).to.equal(1);
    expect(
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .some((call) => String(call.args[0]).includes('/flows/summary'))
    ).to.be.false;
  });

  it('loads, edits and saves exclusions for account scope', async () => {
    const el = await fixture<FlowReviewGrant>(
      html`<flow-review-grant flowId="reviewer"></flow-review-grant>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('select[multiple] option'));
    const picker = root.querySelector<HTMLSelectElement>('select[multiple]')!;
    const names = Array.from(picker.options, (o) => o.textContent);
    expect(names).to.deep.equal(['Canary', 'Report']);
    expect(picker.options[0].selected).to.equal(true);

    picker.options[1].selected = true;
    picker.dispatchEvent(new Event('change'));
    const box = root.querySelector<HTMLInputElement>('input[type=checkbox]')!;
    box.checked = true;
    box.dispatchEvent(new Event('change'));
    await el.updateComplete;
    root.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => saved);
    expect(saved).to.deep.equal({
      mode: 'account',
      flow_ids: [],
      project_id: null,
      exclude_flow_ids: ['canary', 'report'],
      include_disabled: true,
    });
  });

  it('hides exclusions in selected-flows scope', async () => {
    const el = await fixture<FlowReviewGrant>(
      html`<flow-review-grant flowId="reviewer"></flow-review-grant>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('select[multiple] option'));
    const mode = root.querySelector<HTMLSelectElement>('select')!;
    mode.value = 'flows';
    mode.dispatchEvent(new Event('change'));
    await el.updateComplete;
    expect(root.querySelector('input[type=checkbox]')).to.equal(null);
    expect(root.textContent).not.to.contain('Except these flows');
  });
});
