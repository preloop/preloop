import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';

import './flow-precheck-editor';
import type { FlowPrecheckEditor } from './flow-precheck-editor';
import { precheckDraftError, type FlowPrecheck } from '../utils/flow-precheck';

const stored = (): FlowPrecheck => ({
  version: 1,
  applies_to: ['schedule'],
  run_if: 'any',
  on_error: 'fail',
  max_skip_hours: 24,
  skip_unchanged: true,
  checks: [
    {
      id: 'stale_prs',
      type: 'open_pull_requests',
      needs_any: ['failing_checks'],
      // Not rendered by the editor: must survive an unrelated edit.
      exclude: { claim_labels: ['in-progress'], claim_max_age_hours: 6 },
    },
  ],
});

const evaluation = {
  action: 'run',
  summary: '1 open pull request needs attention',
  reason: null,
  document: {
    decision: 'run',
    run_if: 'any',
    forced: false,
    checks: {
      stale_prs: {
        matched: true,
        count: 1,
        summary: '1 open pull request needs attention',
        items: [
          {
            number: 101,
            title: 'Fix login redirect',
            url: 'https://example.com/acme/app/pull/101',
            reasons: ['failing_checks'],
          },
        ],
      },
    },
  },
};

describe('flow-precheck-editor', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    fixtureCleanup();
    sinon.restore();
    localStorage.clear();
  });

  const mount = async (
    value: FlowPrecheck | null,
    flowId = 'flow-1'
  ): Promise<{ el: FlowPrecheckEditor; changes: (FlowPrecheck | null)[] }> => {
    const changes: (FlowPrecheck | null)[] = [];
    const el = await fixture<FlowPrecheckEditor>(html`
      <flow-precheck-editor
        flow-id=${flowId}
        .value=${value}
        @precheck-change=${(event: CustomEvent) =>
          changes.push(event.detail.value)}
      ></flow-precheck-editor>
    `);
    return { el, changes };
  };

  const q = <T extends Element = HTMLElement>(
    el: FlowPrecheckEditor,
    selector: string
  ) => el.shadowRoot!.querySelector(selector) as T;

  it('offers to add a pre-check when the flow has none', async () => {
    const { el, changes } = await mount(null);
    expect(q(el, '[data-precheck-check-index]')).to.equal(null);
    (q(el, '[data-add-precheck]') as HTMLElement).click();
    await el.updateComplete;
    expect(changes).to.have.length(1);
    expect(changes[0]!.checks).to.deep.equal([
      { id: 'open_pull_requests', type: 'open_pull_requests' },
    ]);
    expect(changes[0]!.on_error).to.equal('fail');
    expect(q(el, '[data-precheck-check-index="0"]')).to.exist;
  });

  it('round-trips a stored pre-check and keeps keys it does not render', async () => {
    const { el, changes } = await mount(stored());
    const maxSkip = q<HTMLInputElement>(
      el,
      'sl-input[data-field="max_skip_hours"]'
    );
    expect(maxSkip.value).to.equal('24');

    const idle = q<HTMLInputElement>(el, 'sl-input[data-field="idle_hours"]');
    idle.value = '2';
    idle.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;

    const last = changes[changes.length - 1]!;
    expect(last.checks[0]).to.deep.equal({
      id: 'stale_prs',
      type: 'open_pull_requests',
      needs_any: ['failing_checks'],
      exclude: { claim_labels: ['in-progress'], claim_max_age_hours: 6 },
      idle_hours: 2,
    });
    expect(last.skip_unchanged).to.equal(true);
    expect(last.max_skip_hours).to.equal(24);
  });

  it('edits run_if, on_error, applies_to and clears max_skip_hours', async () => {
    const { el, changes } = await mount(stored());
    const kind = q<HTMLInputElement>(
      el,
      'sl-checkbox[data-applies-to="event"]'
    );
    kind.checked = true;
    kind.dispatchEvent(new Event('sl-change'));
    const onError = q<HTMLSelectElement>(
      el,
      'sl-select[data-field="on_error"]'
    );
    onError.value = 'run';
    onError.dispatchEvent(new Event('sl-change'));
    const maxSkip = q<HTMLInputElement>(
      el,
      'sl-input[data-field="max_skip_hours"]'
    );
    maxSkip.value = '';
    maxSkip.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;

    const last = changes[changes.length - 1]!;
    expect(last.applies_to).to.deep.equal(['schedule', 'event']);
    expect(last.on_error).to.equal('run');
    expect('max_skip_hours' in last).to.equal(false);
  });

  it('removes the pre-check as null', async () => {
    const { el, changes } = await mount(stored());
    (q(el, '[data-remove-precheck]') as HTMLElement).click();
    await el.updateComplete;
    expect(changes[changes.length - 1]).to.equal(null);
    expect(q(el, '[data-add-precheck]')).to.exist;
  });

  it('evaluates the draft and shows the decision and matched items', async () => {
    fetchStub.callsFake(
      async () => new Response(JSON.stringify(evaluation), { status: 200 })
    );
    const { el } = await mount(stored());
    (q(el, '[data-evaluate-precheck]') as HTMLElement).click();
    for (let i = 0; i < 50 && !q(el, '[data-precheck-result]'); i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
    expect(
      q(el, '[data-precheck-result]'),
      el.shadowRoot!.textContent!.replace(/\s+/g, ' ').slice(-200)
    ).to.exist;

    const call = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).includes('/precheck/evaluate'))!;
    const [url, init] = call.args;
    expect(String(url)).to.contain('/flows/flow-1/precheck/evaluate');
    expect(JSON.parse(init.body).precheck.checks[0].id).to.equal('stale_prs');

    const decision = q(el, 'flow-precheck-decision')!;
    await (decision as any).updateComplete;
    const root = decision.shadowRoot!;
    expect(
      root.querySelector('[data-precheck-decision]')!.textContent!.trim()
    ).to.equal('Would run');
    expect(root.querySelector('[data-precheck-rule]')!.textContent).to.contain(
      'run_if: any, and stale_prs matched.'
    );
    const item = root.querySelector(
      '[data-precheck-item] a'
    ) as HTMLAnchorElement;
    expect(item.textContent!.trim()).to.equal('#101 Fix login redirect');
    expect(item.href).to.equal('https://example.com/acme/app/pull/101');
  });

  it('says why evaluation failed instead of showing a stale result', async () => {
    fetchStub.resolves(
      new Response(
        JSON.stringify({ detail: 'The repository is not in this flow' }),
        {
          status: 422,
        }
      )
    );
    const { el } = await mount(stored());
    (q(el, '[data-evaluate-precheck]') as HTMLElement).click();
    await waitUntil(() => q(el, '[data-precheck-error]'), 'no error');
    expect(q(el, '[data-precheck-error]').textContent).to.contain(
      'The repository is not in this flow'
    );
  });

  it('cannot evaluate a flow that is not saved yet', async () => {
    const { el } = await mount(stored(), '');
    expect(
      (q(el, '[data-evaluate-precheck]') as HTMLButtonElement).disabled
    ).to.equal(true);
    expect(el.shadowRoot!.textContent).to.contain(
      'Save the flow to evaluate it.'
    );
  });

  it('maps "Obey the account governor" to precheck.governor', async () => {
    const { el, changes } = await mount(stored());
    const toggle = q<HTMLInputElement>(el, 'sl-switch[data-field="governor"]');
    expect(toggle.checked).to.equal(false);
    expect(q(el, '[data-governor-note]').textContent).to.contain(
      'repair flows'
    );
    // One check and exempt: the last check cannot be removed.
    expect(q<HTMLButtonElement>(el, '[data-remove-check]').disabled).to.be.true;

    toggle.checked = true;
    toggle.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(changes[changes.length - 1]!.governor).to.equal('obey');

    // Obeying, a pre-check may hold no checks at all.
    expect(q<HTMLButtonElement>(el, '[data-remove-check]').disabled).to.be
      .false;
    q(el, '[data-remove-check]').click();
    await el.updateComplete;
    const last = changes[changes.length - 1]!;
    expect(last.checks).to.eql([]);
    expect(last.governor).to.equal('obey');

    const again = q<HTMLInputElement>(el, 'sl-switch[data-field="governor"]');
    again.checked = false;
    again.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(changes[changes.length - 1]!.governor).to.equal('exempt');
  });

  it('edits a ci_queue check without min_count', async () => {
    const { el, changes } = await mount({
      ...stored(),
      checks: [{ id: 'queue', type: 'open_pull_requests', min_count: 3 }],
    });
    const type = q<HTMLSelectElement>(el, 'sl-select[data-field="type"]');
    type.value = 'ci_queue';
    type.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    let last = changes[changes.length - 1]!;
    expect(last.checks[0]).to.deep.equal({
      id: 'queue',
      type: 'ci_queue',
      max_queued: 20,
      max_oldest_minutes: 30,
    });
    expect(q(el, 'sl-input[data-field="min_count"]')).to.equal(null);
    expect(q(el, 'sl-input[data-field="workflows"]')).to.exist;

    const queued = q<HTMLInputElement>(el, 'sl-input[data-field="max_queued"]');
    queued.value = '';
    queued.dispatchEvent(new Event('sl-change'));
    const workflows = q<HTMLInputElement>(
      el,
      'sl-input[data-field="workflows"]'
    );
    workflows.value = 'ci, e2e';
    workflows.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    last = changes[changes.length - 1]!;
    expect(last.checks[0]).to.deep.equal({
      id: 'queue',
      type: 'ci_queue',
      max_oldest_minutes: 30,
      workflows: ['ci', 'e2e'],
    });
    expect(precheckDraftError(last)).to.equal(null);
  });

  it('refuses a ci_queue check without limits, out of range, or with min_count', () => {
    const draft = (check: Record<string, unknown>): FlowPrecheck => ({
      ...stored(),
      checks: [{ id: 'queue', type: 'ci_queue', ...check }],
    });
    expect(precheckDraftError(draft({}))).to.contain('set a queued run limit');
    expect(precheckDraftError(draft({ max_queued: 101 }))).to.contain(
      '1 to 100'
    );
    expect(precheckDraftError(draft({ max_oldest_minutes: 10081 }))).to.contain(
      '1 to 10080'
    );
    expect(
      precheckDraftError(draft({ max_queued: 5, min_count: 2 }))
    ).to.contain('no minimum count');
    expect(precheckDraftError(draft({ max_oldest_minutes: 10080 }))).to.equal(
      null
    );
  });
});
