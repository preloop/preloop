import { html, fixture, expect } from '@open-wc/testing';
import sinon from 'sinon';
import './policy-simulator';
import type { PolicySimulator } from './policy-simulator';

describe('policy simulator', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test-token'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('cannot present a classifier fallback as a sample decision', async () => {
    const fetch = sinon.stub(window, 'fetch');
    const rule = {
      target: 'model.request',
      id: 'classifier',
      detectors: { classifier: { name: 'sample' } },
      conditions: [{ action: 'deny', expression: 'classifier.flagged' }],
    };
    const el = await fixture<PolicySimulator>(
      html`<policy-simulator .draftModel=${rule}></policy-simulator>`
    );
    expect(el.textContent).to.contain(
      'Samples are unavailable for classifier rules'
    );
    expect(el.querySelector('sl-button')).not.to.exist;
    await (el as any)._simulate();
    expect(fetch.called).to.be.false;
  });

  it('tests a model response in isolation and clears the result on a changed sample', async () => {
    const fetch = sinon
      .stub(window, 'fetch')
      .resolves(
        new Response(
          JSON.stringify({ decision: 'allow', model_decision: 'deny' })
        )
      );
    const rule = {
      target: 'model.response',
      id: 'review',
      conditions: [{ action: 'deny', expression: 'true' }],
    };
    const el = await fixture<PolicySimulator>(
      html`<policy-simulator .draftModel=${rule}></policy-simulator>`
    );
    const input = el.querySelector<any>('sl-textarea')!;
    input.value = 'Example response';
    input.dispatchEvent(new Event('sl-input'));
    await (el as any)._simulate();
    await el.updateComplete;
    expect(fetch.calledOnce).to.be.true;
    expect(fetch.firstCall.args[0]).to.contain('/policies/evaluate');
    const body = JSON.parse(fetch.firstCall.args[1]!.body as string);
    expect(body.model_target).to.equal('model.response');
    expect(JSON.parse(body.draft_yaml).model_io).to.deep.equal([rule]);
    expect(el.textContent).to.contain('Model decision · Deny');
    input.value = 'Another response';
    input.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    expect(el.textContent).not.to.contain('Model decision');
  });

  it('submits an unsaved rule and reports condition errors in light DOM', async () => {
    const response = {
      decision: 'require_approval',
      matched_rule: 'draft-1',
      checked_rules: [{ id: 'draft-1', matched: false, error: 'Missing path' }],
      also_matched_rule_ids: [],
    };
    const fetch = sinon.stub(window, 'fetch').resolves(
      new Response(JSON.stringify(response), {
        headers: { 'Content-Type': 'application/json' },
      })
    );
    const el = await fixture<PolicySimulator>(
      html`<policy-simulator
        .toolName=${'read_file'}
        .draftRule=${{ action: 'deny' }}
        .toolSchema=${{ properties: { path: { type: 'string', example: '/etc/../etc' } } }}
      ></policy-simulator>`
    );
    await (el as any)._simulate();
    await el.updateComplete;
    expect(el.shadowRoot).to.equal(null);
    expect(el.textContent).to.include('Require approval');
    expect(el.textContent).to.include('Missing path');
    const call = fetch
      .getCalls()
      .find((call) => call.args[0] === '/api/v1/policies/evaluate')!;
    const body = JSON.parse(call.args[1]!.body as string);
    expect(body.args).to.deep.equal({ path: '/etc/../etc' });
    expect(body.draft_rule).to.deep.equal({ action: 'deny' });
  });

  it("tests a rule inside the tool's live rules and names which rule decided", async () => {
    const response = {
      decision: 'deny',
      matched_rule: '7d0c-live-uuid',
      checked_rules: [{ id: '7d0c-live-uuid', matched: true, error: null }],
      also_matched_rule_ids: ['draft-1'],
    };
    const fetch = sinon.stub(window, 'fetch').resolves(
      new Response(JSON.stringify(response), {
        headers: { 'Content-Type': 'application/json' },
      })
    );
    const el = await fixture<PolicySimulator>(
      html`<policy-simulator
        .toolName=${'pay'}
        .draftRule=${{ action: 'require_approval' }}
        .draftRuleId=${'rule-9'}
      ></policy-simulator>`
    );
    await (el as any)._simulate();
    await el.updateComplete;
    const body = JSON.parse(
      fetch
        .getCalls()
        .find((call) => call.args[0] === '/api/v1/policies/evaluate')!.args[1]!
        .body as string
    );
    expect(body.draft_with_stored_rules).to.equal(true);
    expect(body.draft_rule_id).to.equal('rule-9');
    const status = el.querySelector('[role="status"]')!.textContent!;
    expect(status).to.include('Deny');
    expect(status).to.include('rule 1');
    expect(status).to.not.include('7d0c');
    expect(el.textContent).to.include('Also matched: this rule');
  });

  it('submits the current YAML draft and refuses non-object arguments', async () => {
    const fetch = sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          decision: 'allow',
          matched_rule: null,
          checked_rules: [],
          also_matched_rule_ids: [],
        })
      )
    );
    const el = await fixture<PolicySimulator>(
      html`<policy-simulator
        .toolName=${'read_file'}
        .draftYaml=${'version: "1.0"'}
      ></policy-simulator>`
    );
    (el as any)._args = '[]';
    await (el as any)._simulate();
    expect(fetch.called).to.equal(false);
    expect((el as any)._error).to.include('JSON object');
    (el as any)._args = '{}';
    await (el as any)._simulate();
    expect(
      JSON.parse(fetch.firstCall.args[1]!.body as string).draft_yaml
    ).to.equal('version: "1.0"');
  });
  it('keeps the shown result when the parent sends an equivalent draft', async () => {
    sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          decision: 'deny',
          checked_rules: [],
          also_matched_rule_ids: [],
        })
      )
    );
    const el = await fixture<PolicySimulator>(
      html`<policy-simulator
        .toolName=${'read_record'}
        .draftRule=${{ action: 'deny' }}
      ></policy-simulator>`
    );
    await (el as any)._simulate();
    await el.updateComplete;
    el.draftRule = { action: 'deny' };
    await el.updateComplete;
    expect(el.textContent).to.include('Deny');
    el.draftRule = { action: 'allow' };
    await el.updateComplete;
    expect((el as any)._result).to.equal(null);
  });
  it('submits only synthetic grant context and shows a grant denial reason', async () => {
    const fetch = sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          decision: 'deny',
          description: 'scope_not_granted',
          matched_rule: null,
          checked_rules: [],
          also_matched_rule_ids: [],
        })
      )
    );
    const el = await fixture<PolicySimulator>(
      html`<policy-simulator
        .toolName=${'read_record'}
        .draftRule=${{ action: 'allow' }}
      ></policy-simulator>`
    );
    const field = el.querySelector(
      'sl-textarea[label="Synthetic grant JSON (optional)"]'
    )! as any;
    field.value = '{"active":true,"scope":["read"]}';
    field.dispatchEvent(new Event('sl-input'));
    await (el as any)._simulate();
    await el.updateComplete;
    const body = JSON.parse(fetch.firstCall.args[1]!.body as string);
    expect(body.grant).to.deep.equal({ active: true, scope: ['read'] });
    expect(el.textContent).to.include('scope_not_granted');
    expect(el.shadowRoot).to.equal(null);
  });

  it('rejects a non-object synthetic grant without sending a request', async () => {
    const fetch = sinon.stub(window, 'fetch');
    const el = await fixture<PolicySimulator>(
      html`<policy-simulator
        .toolName=${'read_record'}
        .draftRule=${{ action: 'allow' }}
      ></policy-simulator>`
    );
    (el as any)._grant = '[]';
    await (el as any)._simulate();
    expect(fetch.called).to.equal(false);
    expect((el as any)._error).to.include(
      'Synthetic grant must be a JSON object'
    );
  });
});
