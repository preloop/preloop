import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import type { PlanStep } from '../console-plan-api';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import type { PlanSkip } from './plan-skip';
import './plan-skip';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const step: PlanStep = {
  key: 'reports',
  state: 'todo',
  evidence: 'Not scheduled.',
  href: null,
  facts: {},
  revision: 2,
  owner: { id: 'u-2', name: 'Alex Example' },
};

describe('Skip step', () => {
  let reply: () => Response;
  const sent: Record<string, unknown>[] = [];

  const mount = () =>
    fixture<PlanSkip>(html`<plan-skip .step=${step} open></plan-skip>`);
  const root = (view: PlanSkip) => view.shadowRoot!;
  const type = async (view: PlanSkip, value: string) => {
    const text = root(view).querySelector('textarea')!;
    text.value = value;
    text.dispatchEvent(new Event('input'));
    await view.updateComplete;
  };
  const submit = (view: PlanSkip) =>
    root(view)
      .querySelector<HTMLElement>('sl-button[variant="primary"]')!
      .click();

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    sent.length = 0;
    reply = () => json({ team: null });
    sinon.stub(window, 'fetch').callsFake(async (_input, init) => {
      sent.push(JSON.parse(String(init?.body)));
      return reply();
    });
  });

  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('names the step and states the consequence', async () => {
    const view = await mount();
    expect(root(view).querySelector('.need')!.textContent).to.contain(
      'Reports'
    );
    expect(
      root(view).querySelector('.consequence')!.textContent!.trim()
    ).to.equal('The step stays visible as skipped. No settings change.');
  });

  it('rejects a blank reason accessibly without a request', async () => {
    const view = await mount();
    await type(view, '   \n ');
    submit(view);
    await view.updateComplete;
    const error = root(view).querySelector('[role="alert"]')!;
    expect(error.textContent!.trim()).to.equal('Enter a reason.');
    expect(
      root(view).querySelector('textarea')!.getAttribute('aria-invalid')
    ).to.equal('true');
    expect(sent).to.have.length(0);
  });

  it('skips a delegated step with non-ASCII text', async () => {
    const view = await mount();
    await type(view, '  Nach dem Pilot — später  ');
    const saved = new Promise((resolve) =>
      view.addEventListener('plan-saved', resolve, { once: true })
    );
    submit(view);
    await saved;
    expect(sent).to.deep.equal([
      { action: 'skip', revision: 2, reason: 'Nach dem Pilot — später' },
    ]);
  });

  it('keeps the text intact to retry after a failure', async () => {
    reply = () => json({ detail: 'down' }, 500);
    const view = await mount();
    await type(view, 'Later');
    submit(view);
    await waitUntil(() => root(view).querySelector('[role="alert"]'));
    expect(root(view).querySelector('[role="alert"]')!.textContent).to.contain(
      'Could not save your reason.'
    );
    expect(root(view).querySelector('textarea')!.value).to.equal('Later');
    expect(
      root(view)
        .querySelector('sl-button[variant="primary"]')!
        .textContent!.trim()
    ).to.equal('Retry');
  });

  it('says only an editor can skip', async () => {
    reply = () => json({ detail: 'no' }, 403);
    const view = await mount();
    await type(view, 'Later');
    submit(view);
    await waitUntil(() => root(view).querySelector('[role="alert"]'));
    expect(root(view).querySelector('[role="alert"]')!.textContent).to.contain(
      'Only an editor can skip.'
    );
  });
});
