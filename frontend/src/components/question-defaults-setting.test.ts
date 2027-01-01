import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './question-defaults-setting';
import './approval-workflow-dialog';
import type { QuestionDefaultsSetting } from './question-defaults-setting';

const NAME = 'question_defaults_on_timeout';

describe('question defaults', () => {
  let calls: Array<{ url: string; method: string; body: any }>;
  let stored: Record<string, unknown>;
  let refuse: boolean;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    calls = [];
    stored = {};
    refuse = false;
    sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        calls.push({ url, method: init?.method ?? 'GET', body });
        if (!url.includes('governance-defaults'))
          return new Response(body ? JSON.stringify(body) : '[]');
        if (init?.method === 'PUT') {
          if (refuse) return new Response('{}', { status: 403 });
          stored = { ...stored, ...body };
        }
        return new Response(JSON.stringify({ defaults: stored }));
      });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });

  const saves = () =>
    calls.filter(
      ({ url, method }) =>
        url.includes('governance-defaults') && method === 'PUT'
    );

  async function setting(): Promise<{
    el: QuestionDefaultsSetting;
    field: HTMLInputElement;
  }> {
    const el = await fixture<QuestionDefaultsSetting>(
      html`<question-defaults-setting></question-defaults-setting>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('sl-switch'));
    return {
      el,
      field: el.shadowRoot!.querySelector(
        'sl-switch'
      ) as unknown as HTMLInputElement,
    };
  }

  it('saves a question override and clears the approval override', async () => {
    stored = { approval_window_seconds: 900 };
    const el = await fixture<HTMLElement>(
      html`<answer-window scope="account" editable></answer-window>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('sl-button'));
    const [question, approval] = Array.from(root.querySelectorAll('sl-input'));
    question.value = '7200';
    approval.value = '';
    root.querySelector('sl-button')!.click();
    await waitUntil(() => root.textContent!.includes('Saved'));
    expect(saves()[0].body).to.deep.equal({
      question_window_seconds: 7200,
      approval_window_seconds: null,
    });
    expect(root.textContent).to.contain('2 hours (account)');
    expect(root.textContent).to.contain('1 day (built-in default)');
  });

  it('inherits account windows and shows route expirations', async () => {
    stored = { question_window_seconds: 7200 };
    const dialog = await fixture<any>(
      html`<approval-workflow-dialog
        open
        .policy=${{ id: 'route-1', name: 'Review', approval_type: 'standard', expired_unanswered_30d: 4 }}
      ></approval-workflow-dialog>`
    );
    const root = dialog.shadowRoot!;
    const info = root.querySelector('answer-window')!;
    await waitUntil(() => info.shadowRoot!.textContent!.includes('account'));
    expect(root.textContent).to.contain('4 expired');
    expect(
      root.querySelector('[aria-label="Timeout in seconds"]').value
    ).to.equal('');
    await dialog._handleSave();
    expect(
      calls.find((c) => c.method === 'PUT' && c.url.includes('route-1'))!.body
        .timeout_seconds
    ).to.equal(null);
  });

  it('is off until a person switches it on for the account', async () => {
    const { el, field } = await setting();
    expect(field.checked).to.equal(false);
    field.checked = true;
    field.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => el.shadowRoot!.textContent!.includes('Saved'));
    expect(saves().map(({ body }) => body)).to.deep.equal([{ [NAME]: true }]);
  });

  it('saves only the account wake switch', async () => {
    const { el } = await setting();
    const wake = el.shadowRoot!.querySelector<HTMLInputElement>('[data-wake]')!;
    expect(wake.checked).to.equal(true);
    wake.checked = false;
    wake.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => saves().length === 1);
    expect(saves()[0].body).to.deep.equal({ wake_after_approval: false });
  });

  it('goes back when the server refuses', async () => {
    refuse = true;
    const { el, field } = await setting();
    field.checked = true;
    field.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => el.shadowRoot!.textContent!.includes('Could not'));
    expect(field.checked).to.equal(false);
  });

  for (const [saved, shown, next, sent] of [
    [undefined, 'account', 'apply', true],
    [true, 'apply', 'wait', false],
    [false, 'wait', 'account', null],
  ] as const)
    it(`saves "${next}" on a route that says "${shown}"`, async () => {
      const el = await fixture<any>(
        html`<approval-workflow-dialog
          open
          .policy=${{
            id: 'route-1',
            name: 'Operations',
            approval_type: 'standard',
            timeout_seconds: 300,
            timeout_decision: 'decline',
            [NAME]: saved,
          }}
        ></approval-workflow-dialog>`
      );
      await el.updateComplete;
      const select = el.shadowRoot!.querySelector(
        '[data-question-defaults] sl-select'
      );
      expect(select.value).to.equal(shown);
      expect(
        !!el.shadowRoot!.querySelector('question-defaults-setting')
      ).to.equal(true);
      const wake = el.shadowRoot!.querySelector('sl-switch[data-wake]');
      expect(wake.checked).to.equal(true);
      wake.checked = false;
      wake.dispatchEvent(new Event('sl-change'));
      select.value = next;
      select.dispatchEvent(new Event('sl-change'));
      await el.updateComplete;
      await el._handleSave();
      const call = calls.find(
        ({ url, method }) => method === 'PUT' && url.includes('route-1')
      );
      expect(call!.body.wake_after_approval).to.equal(false);
      expect(call!.body[NAME]).to.equal(sent);
      expect(call!.body.timeout_decision).to.equal('decline');
    });

  it('hides the account switch from a reader who may not see rules', async () => {
    const el = await fixture<any>(
      html`<approval-workflow-dialog
        open
        .viewer=${{ id: 'member', account_id: 'account', permissions: [] }}
      ></approval-workflow-dialog>`
    );
    expect(el.shadowRoot!.querySelector('question-defaults-setting')).to.equal(
      null
    );
  });
});
