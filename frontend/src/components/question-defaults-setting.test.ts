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

  it('is off until a person switches it on for the account', async () => {
    const { el, field } = await setting();
    expect(field.checked).to.equal(false);
    field.checked = true;
    field.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => el.shadowRoot!.textContent!.includes('Saved'));
    expect(saves().map(({ body }) => body)).to.deep.equal([{ [NAME]: true }]);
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
      ).to.equal(shown === 'account');
      select.value = next;
      select.dispatchEvent(new Event('sl-change'));
      await el.updateComplete;
      await el._handleSave();
      const call = calls.find(
        ({ url, method }) => method === 'PUT' && url.includes('route-1')
      );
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
