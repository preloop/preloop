import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { RiskOverview } from '../extension-risk-api';
import {
  extensionRow,
  riskCheck,
  riskOverview,
} from '../test-helpers/extension-row';
import './inbox-risk-checks';
import type { InboxRiskChecks } from './inbox-risk-checks';

const json = (data: unknown, status = 200): Response =>
  new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

describe('inbox-risk-checks', () => {
  let answer: () => Response;
  let start: () => Response;
  let sent: any[];
  let clock: sinon.SinonFakeTimers | undefined;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    sent = [];
    start = () => json(riskOverview({ checking: 3 }), 202);
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (init?.method === 'POST') {
        sent.push(JSON.parse(String(init.body)));
        return start();
      }
      if (url.includes('/console/inbox'))
        return json({
          items: [
            extensionRow(1, { check: riskCheck() }),
            // Changed since the count: it no longer belongs here.
            extensionRow(2, { check: riskCheck({ status: 'waiting' }) }),
          ],
          next_cursor: null,
        });
      return answer();
    });
  });
  afterEach(() => {
    clock?.restore();
    clock = undefined;
    sinon.restore();
    localStorage.clear();
  });

  const mount = async (overview: RiskOverview): Promise<InboxRiskChecks> => {
    answer = () => json(overview);
    const element = await fixture<InboxRiskChecks>(
      html`<inbox-risk-checks></inbox-risk-checks>`
    );
    await waitUntil(() => element.shadowRoot!.querySelector('section'));
    return element;
  };
  const words = (element: Element): string =>
    element
      .shadowRoot!.querySelector('section')!
      .textContent!.replace(/\s+/g, ' ');
  const press = (element: Element, what: string): void =>
    element.shadowRoot!.querySelector<HTMLElement>(`[data-${what}]`)!.click();

  it('turns automatic checks on only when the person ticks it', async () => {
    const element = await mount(riskOverview({ unchecked: 3 }));
    const box = element.shadowRoot!.querySelector('sl-checkbox')!;
    expect(box.checked).to.equal(false);
    box.click();
    await element.updateComplete;
    press(element, 'start');
    await waitUntil(() => sent.length);
    expect(sent[0]).to.deep.equal({ model_id: 'model-1', auto_check: true });
  });

  it('hides the automatic choice from people who may not make it', async () => {
    const element = await mount(
      riskOverview({ unchecked: 3 }, { can_change_auto: false })
    );
    expect(element.shadowRoot!.querySelector('sl-checkbox')).to.equal(null);
  });

  it('says what it costs, also when the price is not known', async () => {
    const unknown = await mount(
      riskOverview({ unchecked: 3 }, { cost_usd: null })
    );
    expect(words(unknown)).to.contain('price not known');
    const plan = await mount(
      riskOverview({ unchecked: 3 }, { included_model: true })
    );
    expect(words(plan)).to.contain('from your plan’s model allowance');
  });

  it('names the reason and leaves the manual way when nothing can check', async () => {
    const element = await mount(
      riskOverview(
        { unchecked: 3 },
        {
          model_id: null,
          model_name: null,
          problem: 'the account has no model for this',
        }
      )
    );
    expect(words(element)).to.contain(
      '3 changes are not checked: the account has no model for this.'
    );
    expect(words(element)).to.contain('You can still read and decide each one');
    expect(
      element.shadowRoot!.querySelector('a')!.getAttribute('href')
    ).to.equal('/console/settings/account#extension-risk');
    expect(element.shadowRoot!.querySelector('[data-start]')).to.equal(null);
  });

  it('says why a check failed and offers another try', async () => {
    const element = await mount(
      riskOverview(
        { failed: 2, clear: 1 },
        { last_failure: 'the model did not answer in time' }
      )
    );
    expect(words(element)).to.contain(
      '2 changes could not be checked by Example model: the model did not answer in time.'
    );
    expect(
      element.shadowRoot!.querySelector('[data-start]')!.textContent
    ).to.contain('Check again');
  });

  it('asks again when the model is another one than shown', async () => {
    const element = await mount(riskOverview({ unchecked: 3 }));
    start = () =>
      json(
        { detail: { code: 'model_changed', message: 'The model changed.' } },
        409
      );
    answer = () =>
      json(riskOverview({ unchecked: 3 }, { model_name: 'Other model' }));
    press(element, 'start');
    await waitUntil(() => words(element).includes('Other model'));
    expect(words(element)).to.contain('The model changed meanwhile.');
  });

  it('tells the list once, when the last check is done', async () => {
    clock = sinon.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    answer = () => json(riskOverview({ checking: 2 }));
    const checked = sinon.spy();
    const element = await fixture<InboxRiskChecks>(
      html`<inbox-risk-checks
        @inbox-risk-checked=${checked}
      ></inbox-risk-checks>`
    );
    const settle = async (text: string): Promise<void> => {
      for (let i = 0; i < 200; i++) {
        await new Promise((done) => requestAnimationFrame(done));
        if (element.shadowRoot!.textContent!.includes(text)) return;
      }
      throw new Error(`never said ${text}`);
    };
    await settle('is checking');
    answer = () => json(riskOverview({ checking: 1, clear: 1 }));
    clock.tick(3000);
    await settle('1 change left');
    expect(checked.called).to.equal(false);
    answer = () => json(riskOverview({ clear: 2 }));
    clock.tick(3000);
    await settle('2 changes, no risk found');
    expect(checked.callCount).to.equal(1);
  });

  it('hands over only rows that are without a risk now', async () => {
    const element = await mount(riskOverview({ clear: 2 }));
    const approve = sinon.spy();
    element.addEventListener('inbox-risk-approve', approve);
    press(element, 'approve-all');
    await waitUntil(() => approve.called);
    expect(
      approve.firstCall.args[0].detail.rows.map(
        (row: { title: string }) => row.title
      )
    ).to.deep.equal(['Changed skill: example-1']);
  });

  it('accounts for every waiting item', async () => {
    const done = await mount(
      riskOverview({
        clear: 51,
        high: 8,
        look: 1,
        partial: 2,
        unreadable: 9,
        no_version: 2,
        own: 3,
      })
    );
    expect(words(done)).to.contain(
      'Not included: 8 high risk, 1 to look at closer, 11 not read in full, 2 without a single version to check, 3 of Preloop’s own hooks.'
    );
    expect(
      done.shadowRoot!.querySelector('[data-approve-all]')!.textContent!.trim()
    ).to.equal('Approve all 51');
    const before = await mount(
      riskOverview({ unchecked: 64, unreadable: 7, no_version: 2 })
    );
    expect(words(before)).to.contain('9 others cannot be checked.');
    expect(words(before)).to.contain('Their stored text goes to this model.');
  });

  it('links each listed change to its page', async () => {
    const element = await mount(riskOverview({ clear: 1 }));
    press(element, 'list');
    await waitUntil(() => element.shadowRoot!.querySelector('li a'));
    expect(
      element.shadowRoot!.querySelector('li a')!.getAttribute('href')
    ).to.contain('example-1');
  });

  it('shows nothing on a server without checks', async () => {
    answer = () => json({}, 404);
    const element = await fixture<InboxRiskChecks>(
      html`<inbox-risk-checks></inbox-risk-checks>`
    );
    await new Promise((done) => setTimeout(done, 50));
    expect(element.shadowRoot!.querySelector('section')).to.equal(null);
  });
});
