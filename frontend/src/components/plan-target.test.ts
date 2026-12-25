import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { PLAN_CHANGED_EVENT, type OutcomeRail } from '../console-plan-api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { PlanTarget } from './plan-target';
import './plan-target';

describe('Choose setup evidence', () => {
  const rail: OutcomeRail = {
    outcome: 'automate',
    steps: [],
    progress: { total: 0, skipped: 0, verified: 0 },
    target: { key: 'flow_id', label: 'Flow', revision: 'original' },
  };
  const writes: unknown[] = [];
  let status = 200;
  let cache: ConsoleReadCache;
  beforeEach(() => {
    status = 200;
    writes.length = 0;
    localStorage.setItem('accessToken', 'test-only');
    cache = new ConsoleReadCache({
      scope: 'one',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (init?.method === 'PUT') {
        writes.push(JSON.parse(String(init.body)));
        return Response.json({}, { status });
      }
      if (!url.pathname.endsWith('/targets/automate')) return Response.json({});
      const suffix = url.searchParams.get('offset');
      return Response.json({
        total: 51,
        items: Array.from({ length: suffix === '0' ? 50 : 1 }, (_, index) => ({
          id: 'flow-' + (Number(suffix) + index),
          name: 'Flow ' + (Number(suffix) + index),
        })),
      });
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });
  const options = (root: ShadowRoot): ShadowRoot | null | undefined =>
    root.querySelector('plan-target-options')?.shadowRoot;
  async function open(): Promise<ShadowRoot> {
    const element = await fixture<PlanTarget>(
      html`<plan-target .rail=${rail}></plan-target>`
    );
    const root = element.shadowRoot!;
    root.querySelector<HTMLButtonElement>('.link')!.click();
    await waitUntil(() => options(root)?.querySelector('input[type=radio]'));
    return root;
  }
  it('moves focus into the search field when the picker opens', async () => {
    const root = await open();
    await waitUntil(
      () => root.activeElement?.getAttribute('type') === 'search'
    );
    expect(root.activeElement!.getAttribute('aria-label')).to.equal(
      'Find flow'
    );
  });
  it('names the only candidate and offers no picker for it', async () => {
    const element = await fixture<PlanTarget>(
      html`<plan-target
        .rail=${{
          ...rail,
          target: { ...rail.target!, id: 'f1', name: 'Only flow', only: true },
        }}
      ></plan-target>`
    );
    const root = element.shadowRoot!;
    expect(root.textContent).to.contain('Flow · Only flow');
    expect(root.querySelector('.link')).to.equal(null);
  });
  it('windows a page and moves keyboard selection to its last option', async () => {
    const root = await open();
    const list = options(root)!;
    expect(list.querySelectorAll('label').length).to.be.lessThan(50);
    list
      .querySelector('input')!
      .dispatchEvent(new KeyboardEvent('keydown', { key: 'End' }));
    await waitUntil(() =>
      list.querySelector('[data-id="flow-49"] input:checked')
    );
    expect(writes).to.eql([]);
  });
  it('saves only the confirmed page two ID and revision, then refreshes Home', async () => {
    const root = await open();
    root.querySelector<HTMLElement>('.pages button')!.click();
    await waitUntil(() =>
      options(root)?.querySelector('label')?.textContent?.includes('Flow 50')
    );
    expect(writes).to.eql([]);
    const changed = sinon.spy();
    window.addEventListener(PLAN_CHANGED_EVENT, changed, { once: true });
    options(root)!
      .querySelector<HTMLInputElement>('input[type=radio]')!
      .click();
    await waitUntil(
      () =>
        !root
          .querySelector('sl-button[variant=primary]')!
          .hasAttribute('disabled')
    );
    root.querySelector<HTMLElement>('sl-button[variant=primary]')!.click();
    await waitUntil(() => changed.called);
    expect(writes).to.eql([
      {
        choices: ['automate'],
        revision: 'original',
        targets: { automate: { flow_id: 'flow-50' } },
      },
    ]);
    expect(root.querySelector('sl-dialog')).to.equal(null);
  });
  it('requires review after a stale save and closes on permission loss', async () => {
    status = 409;
    const root = await open();
    options(root)!
      .querySelector<HTMLInputElement>('input[type=radio]')!
      .click();
    await waitUntil(
      () =>
        !root
          .querySelector('sl-button[variant=primary]')!
          .hasAttribute('disabled')
    );
    root.querySelector<HTMLElement>('sl-button[variant=primary]')!.click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelector('[role=alert]')!.textContent).to.contain(
      'Your plan changed'
    );
    expect(writes.length).to.equal(1);
    cache.dispose();
    await waitUntil(() => !root.querySelector('sl-dialog'));
  });
});
