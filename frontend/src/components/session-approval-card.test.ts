import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { setViewport } from '@web/test-runner-commands';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './session-approval-card';
import type { SessionApprovalCard } from './session-approval-card';
import type { AnswerForm } from './answer-form';
import type { ApprovalRequest } from '../types';
import { resetConfirmDialogForTests } from './confirm-dialog';

const request = (
  overrides: Partial<ApprovalRequest> = {}
): ApprovalRequest => ({
  id: 'approval-example',
  account_id: 'account-example',
  tool_configuration_id: 'tool-example',
  approval_workflow_id: 'workflow-example',
  execution_id: null,
  runtime_session_id: 'session-example',
  tool_name: 'terminal',
  tool_args: { command: 'pwd' },
  agent_reasoning: null,
  status: 'pending',
  requested_at: '2026-10-02T10:00:00Z',
  resolved_at: null,
  expires_at: null,
  approver_comment: null,
  ...overrides,
});
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
describe('inline session decisions', () => {
  let fetchStub: sinon.SinonStub;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic-token');
    fetchStub = sinon.stub(window, 'fetch');
    resetConfirmDialogForTests();
  });
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
    resetConfirmDialogForTests();
  });
  async function mount(r = request()) {
    return fixture<SessionApprovalCard>(
      html`<session-approval-card
        .request=${r}
        .canDecide=${true}
      ></session-approval-card>`
    );
  }
  it('shows sensitive tool inputs and skips results and reference records', async () => {
    for (const target of ['tool.args', 'tool.result', 'reference']) {
      const card = await mount(
        request({
          rule_context: {
            source: 'sensitive_data_rule',
            target,
            reference_only: target === 'reference',
          } as ApprovalRequest['rule_context'],
          tool_args: { items: [{ amount: 45, currency: 'USD' }] },
        })
      );
      expect(!!card.shadowRoot!.querySelector('[data-batch]')).to.equal(
        target === 'tool.args'
      );
    }
  });

  it('renders prose from permitted arguments and never renders a withheld copy', async () => {
    const tool_args = { message_markdown: '**Ready**' };
    const card = await mount(request({ tool_args }));
    const reader = card.shadowRoot!.querySelector('approval-request-content')!;
    expect(
      reader
        .shadowRoot!.querySelector('approval-prose')!
        .shadowRoot!.querySelector('strong')?.textContent
    ).to.equal('Ready');
    const hidden = await mount(
      request({
        tool_args,
        rule_context: {
          reference_only: true,
        } as ApprovalRequest['rule_context'],
      })
    );
    expect(
      hidden.shadowRoot!.querySelector('approval-request-content')
    ).to.equal(null);
  });

  it('bounds long batches above the phone decision controls', async () => {
    await loadShoelaceTokens();
    await setViewport({ width: 390, height: 844 });
    try {
      const items = Array.from({ length: 30 }, (_, i) => ({
        amount: String(i + 1) + '0'.repeat(100),
        currency: 'USD',
      }));
      const el = await mount(request({ tool_args: { items } }));
      el.parentElement!.style.cssText = 'position:fixed;inset:0;padding:16px';
      await new Promise(requestAnimationFrame);
      const root = el.shadowRoot!;
      const summary = root.querySelector<HTMLElement>('[data-batch]')!;
      expect(summary.scrollHeight).to.be.greaterThan(summary.clientHeight);
      expect(getComputedStyle(summary).overflowY).to.equal('auto');
      const buttons = root.querySelectorAll('.actions sl-button');
      expect(buttons.length).to.be.greaterThan(1);
      for (const button of buttons)
        expect(button.getBoundingClientRect().bottom).to.be.at.most(844);
    } finally {
      await setViewport({ width: 1280, height: 900 });
    }
  });

  it('summarises the entire batch beside the decision', async () => {
    const args = {
      body: {
        memo: 'Adjustment '.repeat(60),
        currency: 'USD',
        items: [32, 45, 91, 120, 840, 180, 90, 4200].map((amount) => ({
          amount,
        })),
      },
    };
    const card = await mount(request({ tool_args: args }));
    const line = card.shadowRoot!.querySelector('[data-batch]')?.textContent;
    expect(line)
      .to.include('Total 5598 USD')
      .and.include('Highest 4200 USD')
      .and.include('32 USD');
  });

  it('shows what an approver changed before it approves that version', async () => {
    const el = await mount(
      request({
        tool_args: { amount: 80 },
        arguments_version: 1,
        argument_changes: [
          {
            name: 'amount',
            before: 120,
            after: 80,
            added: false,
            removed: false,
          },
        ],
        argument_history: [
          {
            version: 1,
            at: '2026-10-02T10:01:00Z',
            by: 'user-1',
            by_name: 'Jane Doe',
            channel: 'console',
            sent_to_other_approvers: false,
            changes: [],
          },
        ],
      })
    );
    const changes = el.shadowRoot!.querySelector('argument-changes')!;
    const text = changes.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Jane Doe changed amount');
    expect(text).to.contain('The agent sent120');
    expect(text).to.contain('Changed to80');
    fetchStub.resolves(json(request({ status: 'approved' })));
    el.shadowRoot!.querySelector<HTMLElement>(
      'sl-button[variant="success"]'
    )!.click();
    await waitUntil(() => fetchStub.called);
    expect(
      JSON.parse(fetchStub.firstCall.args[1].body).arguments_version
    ).to.equal(1);
  });
  it('says that the agent has gone instead of showing a live countdown', async () => {
    const el = await mount(
      request({
        expires_at: new Date(Date.now() + 60_000).toISOString(),
        execution_notice:
          'The agent stopped waiting, so this call will not run.',
        rule_context: { caller_stopped_at: '2026-10-02T10:01:00Z' } as never,
      })
    );
    const text = el.shadowRoot!.textContent!;
    expect(el.shadowRoot!.querySelector('sl-badge')!.textContent).to.equal(
      'Agent no longer waiting'
    );
    expect(text).to.contain('this call will not run');
    expect(text).to.not.contain('Expires');
  });
  it('shows an input_schema argument of a call as an argument', async () => {
    // The server sends no form for it, so the call is approved as it is.
    const el = await mount(
      request({
        tool_name: 'register_tool',
        is_question: false,
        has_answer_form: false,
        question_schema: null,
        tool_args: {
          name: 'create_ticket',
          input_schema: { properties: { title: { type: 'string' } } },
        },
      })
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('answer-form')).to.equal(null);
    const content = root.querySelector('approval-request-content')!;
    expect(content.shadowRoot!.textContent).to.contain('input_schema');
    expect(root.querySelector('.actions')!.textContent).to.contain('Approve');
  });
  it('labels agent intent before the command in the card payload', async () => {
    const el = await mount(
      request({
        agent_reasoning: 'Verify the export',
        tool_args: { command: 'ls -l' },
      })
    );
    const text = el.shadowRoot!.textContent!;
    expect(text).to.include('Why the agent wants this');
    expect(text.indexOf('Verify the export')).to.be.lessThan(
      text.indexOf('ls -l')
    );
  });
  it('posts once and reports an authoritative quorum vote until external resolution', async () => {
    let finish!: (response: Response) => void;
    fetchStub.returns(new Promise((resolve) => (finish = resolve)));
    const element = await mount();
    element.addEventListener(
      'session-approval-updated',
      (event) =>
        (element.request = (event as CustomEvent<ApprovalRequest>).detail)
    );
    const button =
      element.shadowRoot!.querySelector<HTMLElement>('.actions sl-button')!;
    button.click();
    button.click();
    await element.updateComplete;
    expect(fetchStub.callCount).to.equal(1);
    finish(json(request()));
    await waitUntil(() =>
      element.shadowRoot!.textContent!.includes('Your vote was recorded')
    );
    element.request = request({
      status: 'approved',
      resolved_at: '2026-10-02T10:03:00Z',
    });
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).not.to.include(
      'remaining approvers'
    );
    expect(element.shadowRoot!.textContent).to.include('Approved');
  });
  it('keeps approve and deny separate and denial never posts approval', async () => {
    fetchStub.resolves(json(request({ status: 'declined' })));
    const element = await mount();
    const buttons =
      element.shadowRoot!.querySelectorAll<HTMLElement>('.actions sl-button');
    expect(buttons).to.have.length(2);
    expect(buttons[0].contains(buttons[1])).to.equal(false);
    buttons[1].click();
    await waitUntil(() =>
      Boolean(
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog')
      )
    );
    const dialog = document
      .querySelector('confirm-dialog')!
      .shadowRoot!.querySelector('sl-dialog')!;
    const deny = dialog.querySelector<HTMLElement>(
      'sl-button[variant="danger"]'
    )!;
    deny.click();
    await waitUntil(() => fetchStub.called);
    expect(
      String(
        fetchStub.getCalls().find((call) => call.args[1]?.method === 'POST')!
          .args[0]
      ).endsWith('/decline')
    ).to.equal(true);
    expect(
      fetchStub.getCalls().some((c) => String(c.args[0]).endsWith('/approve'))
    ).to.equal(false);
  });
  it('approves with Y from the focused card, and Y typed in the comment is text', async () => {
    fetchStub.resolves(json(request({ status: 'approved' })));
    const element = await mount();
    const comment = element.shadowRoot!.querySelector('textarea')!;
    comment.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'y', bubbles: true, composed: true })
    );
    expect(fetchStub.called).to.equal(false);
    expect(element.focusChoices()).to.equal(true);
    const article = element.shadowRoot!.querySelector('article')!;
    expect(element.shadowRoot!.activeElement).to.equal(article);
    expect(
      element.shadowRoot!.querySelector('[data-testid="approval-keys"]')
        ?.textContent
    ).to.contain('approve');
    article.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'y', bubbles: true, composed: true })
    );
    await waitUntil(() => fetchStub.called);
    expect(String(fetchStub.firstCall.args[0]).endsWith('/approve')).to.equal(
      true
    );
  });
  it('denies with N through the deny confirmation', async () => {
    fetchStub.resolves(json(request({ status: 'declined' })));
    const element = await mount();
    element.shadowRoot!.querySelector('article')!.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'n',
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(() =>
      Boolean(
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog')
      )
    );
    expect(fetchStub.called).to.equal(false);
    document
      .querySelector('confirm-dialog')!
      .shadowRoot!.querySelector('sl-dialog')!
      .querySelector<HTMLElement>('sl-button[variant="danger"]')!
      .click();
    await waitUntil(() => fetchStub.called);
    expect(String(fetchStub.firstCall.args[0]).endsWith('/decline')).to.equal(
      true
    );
  });
  it('offers no key choices on a resolved request', async () => {
    const element = await mount(
      request({ status: 'approved', resolved_at: '2026-10-02T10:01:00Z' })
    );
    expect(element.focusChoices()).to.equal(false);
    expect(
      element.shadowRoot!.querySelector('[data-testid="approval-keys"]')
    ).to.equal(null);
  });
  it('validates required inline form fields before submitting the structured answer', async () => {
    fetchStub.resolves(json(request({ status: 'approved' })));
    const element = await mount(
      request({
        question_schema: {
          type: 'object',
          properties: { note: { type: 'string', minLength: 3 } },
          required: ['note'],
        },
      })
    );
    const button =
      element.shadowRoot!.querySelector<HTMLElement>('.actions sl-button')!;
    button.click();
    await element.updateComplete;
    expect(fetchStub.called).to.equal(false);
    const form = element.shadowRoot!.querySelector<AnswerForm>('answer-form')!;
    await form.updateComplete;
    const input = form.shadowRoot!.querySelector('sl-input') as HTMLElement & {
      value: string;
    };
    input.value = 'Example answer';
    input.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));
    await form.updateComplete;
    button.click();
    await waitUntil(() => fetchStub.called);
    expect(JSON.parse(fetchStub.firstCall.args[1].body).answer).to.deep.equal({
      note: 'Example answer',
    });
  });
  it('uses question answer controls and sends the answer without navigating', async () => {
    fetchStub.resolves(json(request({ status: 'approved' })));
    const element = await mount(
      request({
        is_question: true,
        question: 'Choose an example',
        question_options: ['Option A', 'Option B'],
      })
    );
    expect(element.shadowRoot!.querySelector('.actions')).to.equal(null);
    const panel = element.shadowRoot!.querySelector('question-answer-panel')!;
    panel.dispatchEvent(
      new CustomEvent('question-answer', {
        detail: { selectedOption: 'Option A' },
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(() =>
      fetchStub.getCalls().some((call) => call.args[1]?.method === 'POST')
    );
    const posted = fetchStub
      .getCalls()
      .find((call) => call.args[1]?.method === 'POST')!;
    expect(JSON.parse(posted.args[1].body).selected_option).to.equal(
      'Option A'
    );
  });
  it('refreshes forbidden server decisions and disables ineligible actions', async () => {
    fetchStub
      .onFirstCall()
      .resolves(json({ detail: 'Permission denied' }, 403));
    fetchStub.onSecondCall().resolves(json(request()));
    const element = await mount();
    element
      .shadowRoot!.querySelector<HTMLElement>('.actions sl-button')!
      .click();
    await waitUntil(() =>
      element.shadowRoot!.textContent!.includes('Permission denied')
    );
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('.actions')).to.equal(null);
    expect(fetchStub.callCount).to.equal(2);
  });
  it('shows the automatic deadline and credits Preloop after timeout', async () => {
    const element = await mount(
      request({
        timeout_decision: 'approve',
        timeout_approval_notice:
          'Will run automatically at 10:05 UTC unless denied.',
      })
    );
    expect(element.shadowRoot!.textContent).to.include(
      '10:05 UTC unless denied'
    );
    element.request = request({
      status: 'approved',
      timeout_decision: 'approve',
      resolved_at: '2026-10-02T10:05:00Z',
      auto_approved_reason: 'timeout',
      was_bypassed: false,
      decided_by_human: false,
    });
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).to.include('Approved at timeout');
    expect(element.shadowRoot!.textContent).to.include('· Preloop');
  });

  it('never offers expired or resolved actions and preserves bypass attribution', async () => {
    const expired = await mount(
      request({ expires_at: '2020-01-01T00:00:00Z' })
    );
    expect(expired.shadowRoot!.querySelector('.actions')).to.equal(null);
    expired.request = request({
      status: 'approved',
      was_bypassed: true,
      resolved_at: '2026-10-02T10:00:01Z',
    });
    await expired.updateComplete;
    expect(expired.shadowRoot!.textContent).to.include('Bypass');
    expect(fetchStub.called).to.equal(false);
  });
  it('colours a denied request as danger, as Approvals does', async () => {
    const card = await mount(
      request({ status: 'declined', resolved_at: '2026-10-02T10:00:01Z' })
    );
    const badge = card.shadowRoot!.querySelector('header sl-badge');
    expect(badge?.textContent?.trim()).to.equal('Denied');
    expect(badge?.getAttribute('variant')).to.equal('danger');
  });
  it('does not submit a confirmation after the session card is disposed', async () => {
    fetchStub.resolves(json(request({ status: 'declined' })));
    const element = await mount();
    element
      .shadowRoot!.querySelectorAll<HTMLElement>('.actions sl-button')[1]
      .click();
    await waitUntil(() =>
      Boolean(
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelector('sl-dialog')
      )
    );
    element.remove();
    document
      .querySelector('confirm-dialog')!
      .shadowRoot!.querySelector<HTMLElement>('sl-button[variant="danger"]')!
      .click();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(
      fetchStub.getCalls().filter((call) => call.args[1]?.method === 'POST')
    ).to.have.length(0);
  });
  it('offers scoped approvals only when the agent supports them', async () => {
    const plain = await mount();
    expect(plain.shadowRoot!.querySelector('[data-testid="approve-session"]'))
      .to.not.exist;
    expect(plain.shadowRoot!.textContent).to.include('Approve');

    fetchStub.resolves(json(request({ status: 'approved' })));
    const scoped = await fixture<SessionApprovalCard>(
      html`<session-approval-card
        .request=${request({ managed_agent_id: 'agent-example' })}
        .canDecide=${true}
        .approvalScopes=${['session', 'always']}
      ></session-approval-card>`
    );
    const labels = [
      ...scoped.shadowRoot!.querySelectorAll<HTMLElement>('.actions sl-button'),
    ].map((button) => button.textContent!.trim());
    expect(labels).to.deep.equal([
      'Allow once',
      'Allow for this session',
      'Always allow',
      'Deny',
    ]);
    scoped
      .shadowRoot!.querySelector<HTMLElement>(
        '[data-testid="approve-session"]'
      )!
      .click();
    await waitUntil(() => fetchStub.callCount === 1);
    const [url, init] = fetchStub.firstCall.args;
    expect(String(url)).to.match(
      /approval-requests\/approval-example\/approve$/
    );
    expect(JSON.parse(String(init.body)).scope).to.equal('session');
  });

  it('shows only the scopes the agent reports', async () => {
    const el = await fixture<SessionApprovalCard>(
      html`<session-approval-card
        .request=${request({ managed_agent_id: 'agent-example' })}
        .canDecide=${true}
        .approvalScopes=${['always']}
      ></session-approval-card>`
    );
    expect(el.shadowRoot!.querySelector('[data-testid="approve-session"]')).to
      .not.exist;
    expect(el.shadowRoot!.querySelector('[data-testid="approve-always"]')).to
      .exist;
  });

  it('draws Pending as the neutral tinted chip and styles its links (#2819)', async () => {
    const element = await mount(
      request({ external_url: 'https://approvals.example.com/r/1' })
    );
    const badge = element.shadowRoot!.querySelector('header sl-badge')!;
    expect(badge.getAttribute('variant')).to.equal('neutral');
    expect(badge.hasAttribute('pill')).to.equal(true);
    expect(badge.classList.contains('chip')).to.equal(true);
    expect(badge.classList.contains('solid')).to.equal(false);
    const links = [...element.shadowRoot!.querySelectorAll('a')];
    expect(links.length).to.equal(2);
    for (const link of links) {
      // The console link rule: link colour, no underline until hover.
      expect(getComputedStyle(link).textDecorationLine).to.equal('none');
    }
  });

  it('offers no scope where the server would refuse one', async () => {
    for (const unscopable of [
      request({ managed_agent_id: 'agent-example', tool_name: 'ask_user' }),
      request({ managed_agent_id: 'agent-example', is_question: true }),
      request({ managed_agent_id: null }),
      // Another approver already approved this call only.
      request({ managed_agent_id: 'agent-example', scope_limit: 'once' }),
    ]) {
      const el = await fixture<SessionApprovalCard>(
        html`<session-approval-card
          .request=${unscopable}
          .canDecide=${true}
          .approvalScopes=${['session', 'always']}
        ></session-approval-card>`
      );
      expect(el.shadowRoot!.querySelector('[data-testid="approve-session"]')).to
        .not.exist;
      expect(el.shadowRoot!.querySelector('[data-testid="approve-always"]')).to
        .not.exist;
    }
  });
});

describe('approval card presentation', () => {
  it('shows the command as a code block, not key=value text', async () => {
    const el = await fixture<SessionApprovalCard>(
      html`<session-approval-card
        .request=${request({
          tool_name: 'Bash',
          tool_args: { cwd: '/work/example', command: 'touch notes.txt' },
          summary:
            'Allow Bash with cwd=/work/example, command=touch notes.txt?',
        } as Partial<ApprovalRequest>)}
      ></session-approval-card>`
    );
    const code = el.shadowRoot!.querySelector(
      '[data-testid="approval-command"]'
    );
    expect(code?.textContent).to.equal('touch notes.txt');
    expect(el.shadowRoot!.textContent).not.to.contain('cwd=/work/example');
  });

  it('collapses a decided request to one line with its scope', async () => {
    const el = await fixture<SessionApprovalCard>(
      html`<session-approval-card
        .request=${request({
          status: 'approved',
          resolved_at: '2026-10-02T10:01:00Z',
          scope: 'session',
        } as Partial<ApprovalRequest>)}
      ></session-approval-card>`
    );
    const row = el.shadowRoot!.querySelector(
      '[data-testid="approval-resolved"]'
    );
    expect(row?.textContent).to.contain('Approved for this session');
    expect(el.shadowRoot!.querySelector('sl-button')).to.equal(null);
  });
});
