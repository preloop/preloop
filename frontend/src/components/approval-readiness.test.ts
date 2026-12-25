import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './approval-readiness';
import type { ApprovalReadiness } from './approval-readiness';

const route = {
  workflow_name: 'Tool review',
  recipients: ['Jane Doe'],
  deciders: ['Jane Doe'],
  destinations: [],
  issues: [
    "Only the agent's owner receives requests, and no notification destination is available.",
  ],
  timeout_seconds: 300,
  ai_fallback: null,
  external: false,
};

describe('Approval readiness', () => {
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });
  it('shows the owner notification gap and links to the fixes', async () => {
    localStorage.setItem('accessToken', 'test-token');
    const fetch = sinon
      .stub(window, 'fetch')
      .resolves(new Response(JSON.stringify(route)));
    const el = await fixture<ApprovalReadiness>(
      html`<approval-readiness
        compact
        .agentId=${'agent-1'}
      ></approval-readiness>`
    );
    await waitUntil(() => !!el.shadowRoot?.querySelector('section'));
    const disclosure = el.shadowRoot!.querySelector('details')!;
    expect(disclosure.open).to.equal(false);
    expect(disclosure.querySelector('summary')!.textContent).to.contain(
      'needs attention'
    );
    disclosure.querySelector('summary')!.click();
    expect(disclosure.open).to.equal(true);
    expect(el.shadowRoot!.textContent).to.include("Only the agent's owner");
    expect(el.shadowRoot!.textContent!.replace(/\s+/g, ' ')).to.include(
      'Who can decide in the console: Jane Doe'
    );
    expect(
      el.shadowRoot!.querySelector(
        'a[href="/console/settings/notification-preferences"]'
      )
    ).to.exist;
    expect(String(fetch.firstCall.args[0])).to.include('agent_id=agent-1');
  });
  it('names a few people and says the wait in hours', async () => {
    localStorage.setItem('accessToken', 'test-token');
    sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          ...route,
          deciders: Array.from({ length: 40 }, (_, i) => `Person ${i}`),
          timeout_seconds: 86400,
        })
      )
    );
    const el = await fixture<ApprovalReadiness>(
      html`<approval-readiness .agentId=${'agent-1'}></approval-readiness>`
    );
    await waitUntil(() => !!el.shadowRoot?.querySelector('section'));
    const said = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(said).to.include('Person 0, Person 1, Person 2 and 37 more.');
    expect(said).to.include('Who receives requests: Jane Doe.');
    expect(said).to.include('Default approval window: 24 hours.');
  });
  it('claims no route when the server names one without an id', async () => {
    localStorage.setItem('accessToken', 'test-token');
    sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          ...route,
          workflow_id: null,
          issues: ['No approval route is configured.'],
        })
      )
    );
    const el = await fixture<ApprovalReadiness>(
      html`<approval-readiness .agentId=${'agent-1'}></approval-readiness>`
    );
    await waitUntil(() => !!el.shadowRoot?.querySelector('section'));
    const text = el.shadowRoot!.textContent!;
    expect(text).to.contain('No approval route is configured.');
    expect(text).not.to.contain('Tool review');
    expect(text).not.to.contain('Requests that need review go to');
    expect(
      el.shadowRoot!.querySelector(
        'a[href="/console/inbox/approval-routes?edit_workflow=new"]'
      )
    ).to.exist;
  });
  it('checks the route of Claude Code prompts with native approvals off', async () => {
    localStorage.setItem('accessToken', 'test-token');
    for (const [claudePrompts, claude_code_prompts, shown] of [
      [true, 'ask', true],
      [true, 'rules', true],
      [true, 'auto', true],
      [true, 'terminal', false],
      [true, undefined, false],
      [false, 'ask', false],
    ] as const) {
      const fetch = sinon.stub(window, 'fetch').resolves(
        new Response(
          JSON.stringify({
            ...route,
            workflow_id: null,
            enforced: false,
            claude_code_prompts,
            issues: ['No approval route is configured.'],
          })
        )
      );
      const el = await fixture<ApprovalReadiness>(
        html`<approval-readiness
          .claudePrompts=${claudePrompts}
        ></approval-readiness>`
      );
      await waitUntil(() => !el.shadowRoot!.textContent!.includes('Checking'));
      expect(
        el.shadowRoot!.textContent!.includes('No approval route is configured.')
      ).to.equal(shown);
      fetch.restore();
    }
  });
  it('hides the warning in Off mode without checking or changing enforcement', async () => {
    const fetch = sinon.stub(window, 'fetch');
    const el = await fixture<ApprovalReadiness>(
      html`<approval-readiness .enforced=${false}></approval-readiness>`
    );
    expect(el.shadowRoot!.textContent?.trim()).to.equal('');
    expect(fetch.called).to.equal(false);
  });
  it('shows a rule’s route even with account-wide native approvals turned off', async () => {
    localStorage.setItem('accessToken', 'test-token');
    sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          ...route,
          enforced: false,
          workflow_id: 'workflow-1',
        })
      )
    );
    const el = await fixture<ApprovalReadiness>(
      html`<approval-readiness
        workflowPreview
        workflowId="workflow-1"
      ></approval-readiness>`
    );
    await waitUntil(() => !!el.shadowRoot?.querySelector('section'));
    expect(el.shadowRoot!.textContent).to.contain('Tool review');
  });

  it('uses the stored deadline and request workflow for a waiting request', async () => {
    localStorage.setItem('accessToken', 'test-token');
    const fetch = sinon
      .stub(window, 'fetch')
      .resolves(new Response(JSON.stringify({ ...route, issues: [] })));
    const el = await fixture<ApprovalReadiness>(
      html`<approval-readiness
        .requestId=${'request-1'}
        .expiresAt=${'2026-11-26T12:07:15Z'}
      ></approval-readiness>`
    );
    await waitUntil(() => !!el.shadowRoot?.querySelector('section'));
    expect(String(fetch.firstCall.args[0])).to.include(
      '/approval-requests/request-1/readiness'
    );
    expect(el.shadowRoot!.textContent).to.include('Waiting in');
    expect(el.shadowRoot!.textContent).to.include('Deadline:');
    expect(el.shadowRoot!.textContent).not.to.include('300 seconds');
  });
  it('reports a failed readiness read and offers retry', async () => {
    localStorage.setItem('accessToken', 'test-token');
    sinon.stub(window, 'fetch').resolves(new Response('{}', { status: 500 }));
    const events: CustomEvent[] = [];
    const el = await fixture<ApprovalReadiness>(
      html`<approval-readiness
        @readiness-loaded=${(e: CustomEvent) => events.push(e)}
      ></approval-readiness>`
    );
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('could not be checked')
    );
    // The host is told, so a folded block opens on a failed check.
    expect(events.at(-1)?.detail).to.deep.equal({ issues: 0, failed: true });
    expect(el.shadowRoot!.querySelector('button')!.textContent).to.include(
      'Retry'
    );
  });
});
