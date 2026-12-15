import { expect, fixture, fixtureCleanup, html } from '@open-wc/testing';
import sinon, { SinonSandbox } from 'sinon';
import './preloop-flow-form.ts';
import type { PreloopFlowForm } from './preloop-flow-form';
import { parseMatchValue } from '../utils/flow-chain-trigger';

/**
 * #1417: a flow can start on another flow's execution result. The form offers
 * a "Flow result" trigger with the upstream flow, the statuses that start it
 * and an optional condition on one result field.
 */
const SELF_ID = '11111111-1111-1111-1111-111111111111';
const CLASSIFIER_ID = '22222222-2222-2222-2222-222222222222';
const NOTES_ID = '33333333-3333-3333-3333-333333333333';

const SUMMARIES = [
  { id: SELF_ID, name: 'Release notes drafter' },
  { id: CLASSIFIER_ID, name: 'Issue classifier' },
  { id: NOTES_ID, name: 'Changelog collector' },
];

// Full flow reads: only the classifier enforces a result schema.
const FULL_FLOWS: Record<string, Record<string, unknown>> = {
  [CLASSIFIER_ID]: {
    id: CLASSIFIER_ID,
    name: 'Issue classifier',
    result_schema: { type: 'object', required: ['verdict'] },
    validate_result: true,
  },
  [NOTES_ID]: {
    id: NOTES_ID,
    name: 'Changelog collector',
    result_schema: null,
    validate_result: true,
  },
};

describe('PreloopFlowForm flow result trigger', () => {
  let sandbox: SinonSandbox;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    sandbox.stub(window, 'fetch').callsFake(async (url) => {
      const path = String(url).split('?')[0];
      if (path.endsWith('/api/v1/flows/summary')) {
        return new Response(JSON.stringify(SUMMARIES));
      }
      const single = path.match(/\/api\/v1\/flows\/([0-9a-f-]{36})$/);
      if (single && FULL_FLOWS[single[1]]) {
        return new Response(JSON.stringify(FULL_FLOWS[single[1]]));
      }
      return new Response(JSON.stringify([]));
    });
  });

  afterEach(() => {
    fixtureCleanup();
    sandbox.restore();
    localStorage.clear();
    sessionStorage.clear();
  });

  const settle = async (element: PreloopFlowForm) => {
    for (let i = 0; i < 5; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 10));
      await element.updateComplete;
    }
  };

  const mount = async (
    extra: Record<string, unknown> = {}
  ): Promise<PreloopFlowForm> => {
    const flow = {
      id: SELF_ID,
      name: 'Release notes drafter',
      prompt_template: 'Draft the notes',
      agent_type: 'codex',
      trigger_event_source: 'webhook',
      trigger_event_types: ['webhook'],
      ...extra,
    };
    const element = await fixture<PreloopFlowForm>(
      html`<preloop-flow-form .flow=${flow}></preloop-flow-form>`
    );
    while ((element as any)._loadingReferenceData) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    await settle(element);
    return element;
  };

  const $ = (element: PreloopFlowForm, selector: string): any =>
    element.shadowRoot!.querySelector<any>(selector);

  const chooseTrigger = async (element: PreloopFlowForm, value: string) => {
    const group = $(element, 'sl-radio-group[label="Trigger type"]');
    group.value = value;
    group.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await settle(element);
  };

  const selectUpstream = async (element: PreloopFlowForm, id: string) => {
    const select = $(element, '[data-field="upstream_flow"]');
    select.value = id;
    select.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await settle(element);
  };

  const typeInto = async (
    element: PreloopFlowForm,
    field: string,
    value: string
  ) => {
    const input = $(element, `[data-field="${field}"]`);
    input.value = value;
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await settle(element);
  };

  const submit = async (
    element: PreloopFlowForm
  ): Promise<Record<string, any> | null> => {
    const listener = sandbox.spy();
    element.addEventListener('flow-submit', listener);
    await (element as any).handleFormSubmit(new Event('submit'));
    return listener.callCount ? listener.firstCall.args[0].detail.flow : null;
  };

  // protects=choosing "Flow result" shows the upstream, statuses and condition
  // fields, and the upstream list leaves out the flow being edited;
  // fails_when=the radio is missing, a field is not rendered, or the flow can
  // pick itself; no_claim=the visual layout or dark-theme contrast.
  it('shows the three fields under the Flow result radio', async () => {
    const element = await mount();
    const radio = $(element, 'sl-radio[value="flow"]');
    expect(radio.textContent.trim()).to.equal('Flow result');
    await chooseTrigger(element, 'flow');

    const select = $(element, 'sl-select[data-field="upstream_flow"]');
    expect(select).to.exist;
    const options = [...select.querySelectorAll('sl-option')].map(
      (option: any) => option.textContent.trim()
    );
    expect(options).to.deep.equal(['Issue classifier', 'Changelog collector']);
    expect($(element, '[data-chain-status="succeeded"]').checked).to.equal(
      true
    );
    expect($(element, '[data-chain-status="failed"]').checked).to.equal(false);
    expect($(element, '[data-field="match_path"]')).to.exist;
    expect($(element, '[data-field="match_op"]')).to.exist;
    expect($(element, '[data-field="match_value"]')).to.exist;
    expect($(element, '[data-chain-trigger]').textContent).to.contain(
      'pre-check does not run on a chained start'
    );
  });

  // protects=the save payload carries source flow_execution and the
  // trigger_config.flow_execution block with the typed condition value;
  // fails_when=the block is missing, the value stays a string for a numeric
  // comparison, or the source falls back to webhook; no_claim=that the server
  // accepts the block (backend tests cover that).
  it('sends the flow_execution block on save', async () => {
    const element = await mount();
    await chooseTrigger(element, 'flow');
    await selectUpstream(element, CLASSIFIER_ID);
    expect($(element, '[data-upstream-schema-help]').textContent).to.contain(
      'enforces a result schema'
    );
    const failed = $(element, '[data-chain-status="failed"]');
    failed.checked = true;
    failed.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await typeInto(element, 'match_path', 'confidence');
    const op = $(element, '[data-field="match_op"]');
    op.value = 'gte';
    op.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await typeInto(element, 'match_value', '0.8');

    const payload = await submit(element);
    expect(payload?.trigger_event_source).to.equal('flow_execution');
    expect(payload?.trigger_event_types).to.deep.equal([
      'flow_execution_finished',
    ]);
    expect(payload?.trigger_config).to.deep.equal({
      flow_execution: {
        upstream_flow_id: CLASSIFIER_ID,
        on_status: ['succeeded', 'failed'],
        match: { path: 'confidence', op: 'gte', value: 0.8 },
      },
    });
  });

  // protects=a stored flow_execution flow loads as "Flow result" with its
  // upstream, statuses and condition, not as a tracker trigger;
  // fails_when=the source falls through to the tracker branch or a field
  // loses its stored value; no_claim=presets with this source (same branch,
  // not exercised here).
  it('loads a stored flow_execution trigger', async () => {
    const element = await mount({
      trigger_event_source: 'flow_execution',
      trigger_event_types: ['flow_execution_finished'],
      trigger_config: {
        flow_execution: {
          upstream_flow_id: CLASSIFIER_ID,
          on_status: ['failed'],
          match: { path: 'verdict', op: 'in', value: ['reject', 'hold'] },
        },
      },
    });
    expect($(element, 'sl-radio-group[label="Trigger type"]').value).to.equal(
      'flow'
    );
    expect($(element, '[data-field="tracker"]')).to.equal(null);
    expect($(element, '[data-field="upstream_flow"]').value).to.equal(
      CLASSIFIER_ID
    );
    expect($(element, '[data-chain-status="succeeded"]').checked).to.equal(
      false
    );
    expect($(element, '[data-chain-status="failed"]').checked).to.equal(true);
    expect($(element, '[data-field="match_path"]').value).to.equal('verdict');
    expect($(element, '[data-field="match_op"]').value).to.equal('in');
    expect($(element, '[data-field="match_value"]').value).to.equal(
      'reject, hold'
    );
  });

  it('keeps an incomplete result condition when the flow updates', async () => {
    const element = await mount();
    await chooseTrigger(element, 'flow');
    await selectUpstream(element, CLASSIFIER_ID);
    await typeInto(element, 'match_path', 'confidence');
    const op = $(element, '[data-field="match_op"]');
    op.value = 'gte';
    op.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await typeInto(element, 'match_value', 'not a number');

    element.flow = { ...element.flow, chat_alias: 'example' };
    await settle(element);

    expect($(element, '[data-field="match_value"]').value).to.equal(
      'not a number'
    );
  });

  // protects=switching a chained flow to Webhook saves a trigger_config
  // without the flow_execution key; fails_when=the block is resent under the
  // webhook source (the server answers 422); no_claim=that unrelated
  // trigger_config keys survive the switch (the form clears filters too).
  it('drops the block when switched to Webhook', async () => {
    const element = await mount({
      trigger_event_source: 'flow_execution',
      trigger_event_types: ['flow_execution_finished'],
      trigger_config: {
        flow_execution: {
          upstream_flow_id: CLASSIFIER_ID,
          on_status: ['succeeded'],
        },
      },
    });
    await chooseTrigger(element, 'webhook');
    const payload = await submit(element);
    expect(payload?.trigger_event_source).to.equal('webhook');
    expect(payload?.trigger_config?.flow_execution).to.equal(undefined);
  });

  // protects=the condition row is disabled with an explanation when the
  // upstream has no enforced result schema, and no match is sent;
  // fails_when=the inputs stay editable or a match is saved for that upstream;
  // no_claim=a schema removed from the upstream after this check.
  it('disables the condition when the upstream has no schema', async () => {
    const element = await mount();
    await chooseTrigger(element, 'flow');
    await selectUpstream(element, NOTES_ID);
    expect($(element, '[data-chain-match]').disabled).to.equal(true);
    expect($(element, '[data-field="match_path"]').disabled).to.equal(true);
    expect($(element, '[data-field="match_value"]').disabled).to.equal(true);
    expect($(element, '[data-chain-match-help]').textContent).to.contain(
      'no enforced result schema'
    );
    expect($(element, '[data-upstream-schema-help]').textContent).to.contain(
      'no enforced result schema'
    );
    const payload = await submit(element);
    expect(payload?.trigger_config.flow_execution).to.not.have.property(
      'match'
    );
  });

  // protects=a server 422 naming a chained-trigger field is shown on that
  // field, and a client refusal (no status) lands on the statuses;
  // fails_when=the message only appears in the form-wide alert or on the
  // wrong field; no_claim=the wording of server messages.
  it('shows a refusal on the field it names', async () => {
    const element = await mount();
    await chooseTrigger(element, 'flow');
    await selectUpstream(element, CLASSIFIER_ID);
    (element as any).formError =
      "trigger_config.flow_execution.match needs a result schema with validation on for the upstream flow 'Issue classifier'";
    await settle(element);
    expect($(element, '[data-chain-error="match"]').textContent).to.contain(
      'needs a result schema'
    );
    expect($(element, '[data-chain-error="upstream"]')).to.equal(null);

    (element as any).formError =
      'trigger_config.flow_execution.upstream_flow does not name a flow in this account';
    await settle(element);
    expect($(element, '[data-chain-error="upstream"]').textContent).to.contain(
      'does not name a flow'
    );
    expect($(element, '[data-chain-error="match"]')).to.equal(null);

    const succeeded = $(element, '[data-chain-status="succeeded"]');
    succeeded.checked = false;
    succeeded.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
    await settle(element);
    expect(await submit(element)).to.equal(null);
    await settle(element);
    expect($(element, '[data-chain-error="on_status"]').textContent).to.contain(
      'at least one result'
    );
  });

  // protects=a truncated flow list swaps the select for a name input whose
  // text is sent as upstream_flow; fails_when=a partial list is offered as
  // if complete or the typed name is dropped; no_claim=server-side name
  // resolution.
  it('takes a typed name when the flow list is incomplete', async () => {
    const element = await mount();
    (element as any).accountFlowsComplete = false;
    await chooseTrigger(element, 'flow');
    expect($(element, 'sl-input[data-field="upstream_flow"]')).to.exist;
    await typeInto(element, 'upstream_flow', 'Issue classifier');
    const payload = await submit(element);
    expect(payload?.trigger_config.flow_execution.upstream_flow).to.equal(
      'Issue classifier'
    );
  });
  // protects=a result field with a blank value is refused before saving
  // instead of being sent as a comparison with the empty string;
  // fails_when=match {op: 'eq', value: ''} is saved and the chain silently
  // never starts; no_claim=server-side validation of the value.
  it('refuses eq and ne with a blank value', async () => {
    expect(parseMatchValue('eq', '')).to.have.property('error');
    expect(parseMatchValue('ne', '  ')).to.have.property('error');
    const element = await mount();
    await chooseTrigger(element, 'flow');
    await selectUpstream(element, CLASSIFIER_ID);
    await typeInto(element, 'match_path', 'verdict');
    expect(await submit(element)).to.equal(null);
    await settle(element);
    expect($(element, '[data-chain-error="match"]').textContent).to.contain(
      'Enter a value'
    );
  });
});

describe('parseMatchValue', () => {
  // protects=value parsing per operator; fails_when=a list, number or literal
  // is sent with the wrong type; no_claim=server-side comparison semantics.
  it('types values by operator', () => {
    expect(parseMatchValue('in', 'a, 2, true')).to.deep.equal({
      value: ['a', 2, true],
    });
    expect(parseMatchValue('gt', '3')).to.deep.equal({ value: 3 });
    expect(parseMatchValue('gt', 'x')).to.have.property('error');
    expect(parseMatchValue('eq', 'null')).to.deep.equal({ value: 'null' });
    expect(parseMatchValue('ne', 'approve')).to.deep.equal({
      value: 'approve',
    });
    expect(parseMatchValue('in', ' , ')).to.have.property('error');
  });
});
