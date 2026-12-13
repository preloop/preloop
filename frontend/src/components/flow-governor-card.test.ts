import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../api';
import './flow-governor-card';
import type { FlowGovernorCard } from './flow-governor-card';

const savedPolicy = () => ({
  enabled: true,
  escalate_after_hours: 6,
  rules: [
    {
      id: 'bot_pr_cap',
      type: 'open_pull_requests',
      authors: { include: ['preloop[bot]'], exclude: [] },
      include_drafts: false,
      min_count: 6,
    },
  ],
  revision: 3,
  updated_at: '2026-09-02T08:00:00Z',
  active_holds: [
    {
      flow_id: '00000000-0000-4000-8000-000000000001',
      flow_name: 'Nightly triage',
      held_by: 'bot_pr_cap',
      held_since: '2026-09-02T09:10:00Z',
      governor: {
        held_by: 'bot_pr_cap',
        rule_type: 'open_pull_requests',
        measured: 8,
        threshold: 6,
        repository: 'acme/app',
        policy_revision: 3,
      },
    },
  ],
});

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

describe('flow-governor-card', () => {
  let fetchStub: sinon.SinonStub;
  let putResponse: () => Response;
  let evaluateResponse: () => Response;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    invalidateApiCaches();
    putResponse = () => json({ ...savedPolicy(), revision: 4 });
    evaluateResponse = () =>
      json({
        policy_revision: 3,
        flows: [
          {
            flow_id: '00000000-0000-4000-8000-000000000001',
            flow_name: 'Nightly triage',
            action: 'held',
            held_by: 'bot_pr_cap',
            summary: 'Held by bot_pr_cap: 8 open pull requests, cap 6',
            error_message: null,
            rules: { bot_pr_cap: { matched: true, count: 8 } },
            governor: null,
          },
          {
            flow_id: '00000000-0000-4000-8000-000000000002',
            flow_name: 'Docs sweep',
            action: 'pass',
            held_by: null,
            summary: 'No rule matched',
            error_message: null,
            rules: {},
            governor: null,
          },
        ],
      });
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/flow-governor/evaluate')) return evaluateResponse();
        if (url.endsWith('/flow-governor') && init?.method === 'PUT') {
          return putResponse();
        }
        if (url.endsWith('/flow-governor')) return json(savedPolicy());
        return json({ detail: `Unhandled ${url}` }, 404);
      });
  });

  afterEach(() => {
    fixtureCleanup();
    sinon.restore();
    localStorage.clear();
  });

  const mount = async () => {
    const el = await fixture<FlowGovernorCard>(
      html`<flow-governor-card></flow-governor-card>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('[data-save-governor]'));
    return el;
  };

  const q = <T extends Element = HTMLElement>(
    el: FlowGovernorCard,
    selector: string
  ) => el.shadowRoot!.querySelector(selector) as T;

  const putCall = () =>
    fetchStub
      .getCalls()
      .find(
        (call) => (call.args[1] as RequestInit | undefined)?.method === 'PUT'
      );

  it('loads the policy, its rules and the active holds', async () => {
    const el = await mount();
    expect(q<HTMLInputElement>(el, 'sl-switch[data-field="enabled"]').checked)
      .to.be.true;
    expect(q(el, '[data-governor-rule="bot_pr_cap"]')).to.exist;
    expect(
      q<HTMLInputElement>(el, 'sl-input[data-field="authors.include"]').value
    ).to.equal('preloop[bot]');
    const holdRow = q(el, '[data-governor-holds] li');
    expect(holdRow.textContent).to.contain('Nightly triage');
    expect(holdRow.textContent).to.contain('Held by bot_pr_cap since');
    expect(holdRow.textContent).to.contain('(8 open pull requests, cap 6)');
  });

  it('adds a rule with the defaults and saves with If-Match', async () => {
    const el = await mount();
    q(el, '[data-add-rule]').click();
    await el.updateComplete;
    const hours = q<HTMLInputElement>(
      el,
      'sl-input[data-field="escalate_after_hours"]'
    );
    hours.value = '';
    hours.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    q(el, '[data-save-governor]').click();
    await waitUntil(() => q(el, '[data-governor-saved]'));

    const call = putCall()!;
    const init = call.args[1] as RequestInit;
    expect(new Headers(init.headers).get('If-Match')).to.equal('"3"');
    const body = JSON.parse(String(init.body));
    expect(body.escalate_after_hours).to.equal(null);
    expect(body.rules.map((rule: { id: string }) => rule.id)).to.eql([
      'bot_pr_cap',
      'bot_pr_cap_2',
    ]);
    expect(body).to.not.have.property('revision');
  });

  it('changes a rule type to that type with its defaults', async () => {
    const el = await mount();
    const type = q<HTMLSelectElement>(el, 'sl-select[data-field="type"]');
    type.value = 'ci_queue';
    type.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(
      q<HTMLInputElement>(el, 'sl-input[data-field="max_queued"]').value
    ).to.equal('20');
    expect(
      q<HTMLInputElement>(el, 'sl-input[data-field="max_oldest_minutes"]').value
    ).to.equal('30');
  });

  it('tells the user to reload on 412 and does not overwrite', async () => {
    putResponse = () =>
      json(
        {
          detail: {
            code: 'flow_governor_revision_mismatch',
            message: 'The governor changed since it was read.',
            current_revision: 5,
          },
        },
        412
      );
    const el = await mount();
    q(el, '[data-save-governor]').click();
    await waitUntil(() => q(el, '[data-governor-save-error]'));
    expect(q(el, '[data-governor-save-error]').textContent).to.contain(
      'Reload'
    );
    const reload = q(el, '[data-reload-governor]');
    expect(reload).to.exist;
    const gets = () =>
      fetchStub
        .getCalls()
        .filter((call) => !(call.args[1] as RequestInit | undefined)?.method)
        .length;
    const before = gets();
    reload.click();
    await waitUntil(() => gets() > before);
  });

  it('shows the 422 detail from the server', async () => {
    putResponse = () =>
      json({ detail: [{ msg: 'Value error, rule ids must be unique' }] }, 422);
    const el = await mount();
    q(el, '[data-save-governor]').click();
    await waitUntil(() => q(el, '[data-governor-save-error]'));
    expect(q(el, '[data-governor-save-error]').textContent).to.contain(
      'rule ids must be unique'
    );
  });

  it('"Evaluate now" sends the draft and lists the flows it would hold', async () => {
    const el = await mount();
    q(el, '[data-evaluate-governor]').click();
    await waitUntil(() => q(el, '[data-governor-evaluation]'));
    const call = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).endsWith('/flow-governor/evaluate'))!;
    const body = JSON.parse(String((call.args[1] as RequestInit).body));
    expect(body.policy.rules[0].id).to.equal('bot_pr_cap');
    expect(body).to.not.have.property('flow_id');
    const evaluation = q(el, '[data-governor-evaluation]');
    expect(evaluation.textContent).to.contain('1 of 2 obeying flows');
    const rows = evaluation.querySelectorAll('[data-governor-evaluated]');
    expect(rows).to.have.length(1);
    expect(rows[0].textContent).to.contain('Nightly triage');
    expect(rows[0].textContent).to.contain('Would hold');
  });

  it('says when the dry run evaluated only the first flows', async () => {
    evaluateResponse = () =>
      json({
        policy_revision: 3,
        truncated: true,
        flows: [
          {
            flow_id: '00000000-0000-4000-8000-000000000001',
            flow_name: 'Nightly triage',
            action: 'pass',
            held_by: null,
            summary: 'Not held',
            error_message: null,
            rules: {},
            governor: null,
          },
        ],
      });
    const el = await mount();
    q(el, '[data-evaluate-governor]').click();
    await waitUntil(() => q(el, '[data-governor-evaluation]'));
    expect(
      q(el, '[data-governor-evaluation-truncated]').textContent
    ).to.contain('Only the first 1 obeying flows were evaluated');
  });

  it('does not mention truncation for a complete dry run', async () => {
    const el = await mount();
    q(el, '[data-evaluate-governor]').click();
    await waitUntil(() => q(el, '[data-governor-evaluation]'));
    expect(q(el, '[data-governor-evaluation-truncated]')).to.not.exist;
  });

  it('is read-only without edit_flows', async () => {
    const el = await mount();
    el.canEdit = false;
    await el.updateComplete;
    expect(q<HTMLButtonElement>(el, '[data-save-governor]').disabled).to.be
      .true;
    expect(q<HTMLButtonElement>(el, '[data-add-rule]').disabled).to.be.true;
    expect(q<HTMLButtonElement>(el, '[data-evaluate-governor]').disabled).to.be
      .false;
  });
});
