import {
  beginOwnerSetup,
  readOwnerSetup,
  visitSetupModels,
} from '../../utils/first-owner-setup';
import { INBOX_COUNT_EVENT } from '../../console-inbox-item';
import {
  setConsoleFramesAvailable,
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
  loadNavigation,
} from '../../utils/console-preferences';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, sendMouse, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import type { ConsolePlan } from '../../console-plan-api';
import { Router } from '../../router';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';

// The operator sections are their own slice; a stand-in keeps this test on
// the order and the plan.
if (!customElements.get('dashboard-view'))
  customElements.define(
    'dashboard-view',
    class extends HTMLElement {
      connectedCallback(): void {
        this.textContent = 'Operator sections';
      }
    }
  );

import type { InboxNeedsYou } from '../../components/inbox-needs-you';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  homeTabTarget,
  mayRedirectToStart,
  pinsFitBeside,
  PINS_BESIDE_MIN_WIDTH,
  type BriefingView,
  PLAN_HOLD_MS,
} from './briefing-view';
import './briefing-view';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const outcomes = (extra: Record<string, unknown> = {}) => ({
  revision: 'r'.repeat(64),
  choices: [],
  can_edit: true,
  landing: 'briefing',
  welcome_dismissed: false,
  legacy_intent: null,
  plan: false,
  ...extra,
});

const railPlan: ConsolePlan = {
  outcomes: ['approve'],
  can_edit: true,
  kind: 'rail',
  rails: [
    {
      outcome: 'approve',
      steps: [
        { key: 'server', state: 'done', evidence: '', href: null, facts: {} },
        { key: 'rule', state: 'todo', evidence: '', href: null, facts: {} },
        { key: 'connect', state: 'todo', evidence: '', href: null, facts: {} },
        {
          key: 'decision',
          state: 'waiting',
          evidence: '',
          href: null,
          facts: {},
        },
      ],
      progress: { verified: 1, skipped: 0, total: 4 },
    },
  ],
  team: null,
  personal: null,
};

const asOf = new Date(Date.now() - 5 * 60_000).toISOString();
const section = (name: string) => ({
  section: name,
  scope: 's'.repeat(64),
  range: '30d',
  since: new Date(Date.parse(asOf) - 60_000).toISOString(),
  until: asOf,
  prior_since: asOf,
  prior_until: asOf,
  as_of: asOf,
  buckets: [],
  visible: name === 'activity',
  unit: 'calls',
  headline: 4,
  prior: null,
  coverage: {},
  details: { counts: { calls: 4, errors: 0, work: 0, total: 4 } },
  items: [],
  next_cursor: null,
});

describe('Home in the new frame', () => {
  let read: Record<string, unknown>;
  let plan: ConsolePlan;
  let go: sinon.SinonStub;
  let delayActivity: Promise<void> | undefined;

  const mount = async (): Promise<BriefingView> => {
    const view = await fixture<BriefingView>(
      html`<briefing-view></briefing-view>`
    );
    await waitUntil(() => !view.shadowRoot!.querySelector('.slot[aria-busy]'));
    await view.updateComplete;
    return view;
  };

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    delayActivity = undefined;
    read = outcomes();
    plan = railPlan;
    go = sinon.stub(Router, 'go');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/outcomes')) return json(read);
      if (url.pathname.endsWith('/console/plan')) return json(plan);
      if (url.pathname.includes('/console/inbox'))
        return json({ items: [], next_cursor: null, waiting: 0, by_kind: {} });
      if (url.pathname.endsWith('/briefing/activity')) await delayActivity;
      if (url.pathname.includes('/console/briefing/'))
        return json(section(url.pathname.split('/').pop()!));
      return json({ organization_name: 'Example Co' });
    });
  });

  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.clear();
    invalidateApiCaches();
  });

  describe('first self-hosted owner', () => {
    const original = location.href;
    const brand = Reflect.get(window, 'BRAND_CONFIG');
    const access = {
      enabled: false,
      available: false,
      reason: 'account_off',
      can_manage: true,
      can_choose_model: true,
      model_status: 'missing',
    };
    const eligibility = sinon.match(/agent\/eligibility$/);
    const stub = (): sinon.SinonStub => window.fetch as sinon.SinonStub;
    const session = (agentOffered = true): void =>
      setConsoleSession({
        enabled: true,
        permissions: null,
        agentOffered,
        cache: new ConsoleReadCache({
          scope: 'one',
          person: 'p',
          effectivePerson: 'p',
          account: 'a',
          accessRevision: '1',
        }),
      });
    const signal = (): AbortSignal => new AbortController().signal;

    beforeEach(() => {
      history.replaceState({}, '', '/console');
      Object.assign(window, { BRAND_CONFIG: { edition: 'selfhosted' } });
      session();
      plan = { ...railPlan, kind: 'none', outcomes: [], rails: [] };
      stub()
        .withArgs(sinon.match(/auth\/users\/me$/))
        .callsFake(async () =>
          json({
            id: 'p',
            account_id: 'a',
            permissions: null,
            is_account_owner: true,
          })
        );
      stub()
        .withArgs(eligibility)
        .callsFake(async () => json(access));
      beginOwnerSetup();
    });

    afterEach(() => {
      history.replaceState({}, '', original);
      Reflect.set(window, 'BRAND_CONFIG', brand);
    });

    it('offers two explicit destinations and restores the outcome choice on skip', async () => {
      const view = await mount();
      const root = view.shadowRoot!;
      await waitUntil(() => root.querySelector('.owner-setup'));
      expect(root.querySelector('.empty')).not.to.exist;
      expect(root.querySelector('.owner-setup [href="/console/models"]')).to
        .exist;
      expect(
        root.querySelector('.owner-setup a')?.getAttribute('href')
      ).to.equal('/console/agents/preloop_agent?tab=access');
      expect(go.called).to.equal(false);
      root
        .querySelector<HTMLElement>('.owner-setup sl-button:last-child')!
        .click();
      await waitUntil(() => !root.querySelector('.owner-setup'));
      expect(await readOwnerSetup(signal())).to.equal(null);
      expect(stub().withArgs(eligibility).callCount).to.equal(1);
    });

    it('only continues to access after visiting Models and verifying an own default', async () => {
      const ready = { ...access, model_status: 'ready', model_source: 'own' };
      stub()
        .withArgs(eligibility)
        .callsFake(async () => json(ready));
      expect(await readOwnerSetup(signal())).to.equal(null);
      visitSetupModels();
      expect(await readOwnerSetup(signal())).to.equal('access');
      for (const change of [
        { model_source: 'built_in' },
        { enabled: true },
        { can_manage: false },
        { can_choose_model: false },
        { reason: 'instance_off' },
        { model_status: 'ambiguous' },
      ]) {
        stub()
          .withArgs(eligibility)
          .callsFake(async () => json({ ...ready, ...change }));
        expect(await readOwnerSetup(signal())).to.equal(null);
      }
    });

    it('retains the offer through renewal but drops it on sign-out', async () => {
      const view = await mount();
      const offer = (): Element | null =>
        view.shadowRoot!.querySelector('.owner-setup');
      await waitUntil(offer);
      window.dispatchEvent(
        new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
      );
      await view.updateComplete;
      expect(offer()).to.exist;
      window.dispatchEvent(new Event('auth-change'));
      await view.updateComplete;
      expect(offer()).not.to.exist;
    });

    it('ignores a late reply on sign-out', async () => {
      let release!: (response: Response) => void;
      stub()
        .withArgs(eligibility)
        .returns(
          new Promise<Response>((resolve) => {
            release = resolve;
          })
        );
      const step = readOwnerSetup(signal());
      await waitUntil(() => stub().calledWith(eligibility));
      window.dispatchEvent(new Event('auth-change'));
      release(json(access));
      expect(await step).to.equal(null);
    });

    it('forgets setup when the console scope is replaced', async () => {
      expect(await readOwnerSetup(signal())).to.equal('models');
      session();
      expect(await readOwnerSetup(signal())).to.equal(null);
    });

    it('leaves explicit Home links alone', async () => {
      history.replaceState({}, '', '/console?range=7d');
      const view = await mount();
      await waitUntil(() =>
        view.shadowRoot!.querySelector('a[href="/console/start"]')
      );
      expect(stub().calledWith(eligibility)).to.equal(false);
    });

    it('does not probe for Cloud, disabled operators or non-owners', async () => {
      session(false);
      expect(await readOwnerSetup(signal())).to.equal(null);
      session();
      Object.assign(window, { BRAND_CONFIG: { edition: 'saas' } });
      beginOwnerSetup();
      expect(await readOwnerSetup(signal())).to.equal(null);
      Object.assign(window, { BRAND_CONFIG: { edition: 'selfhosted' } });
      beginOwnerSetup();
      stub()
        .withArgs(sinon.match(/auth\/users\/me$/))
        .resolves(
          json({
            id: 'p',
            account_id: 'a',
            permissions: null,
            is_account_owner: false,
          })
        );
      expect(await readOwnerSetup(signal())).to.equal(null);
      expect(stub().calledWith(eligibility)).to.equal(false);
    });
  });

  it('asks the owner nothing about an invitation on first-run Home', async () => {
    const original = location.href;
    history.replaceState({}, '', '/console?tab=overview');
    try {
      read = outcomes({ landing: 'start' });
      plan = { ...railPlan, kind: 'none', outcomes: [], rails: [] };
      (window.fetch as sinon.SinonStub)
        .withArgs(sinon.match(/auth\/users\/me$/))
        .resolves(json({ email: 'owner@example.com', is_account_owner: true }));
      const view = await mount();
      await waitUntil(() =>
        view.shadowRoot!.querySelector('a[href="/console/start"]')
      );
      expect(view.shadowRoot!.textContent).not.to.match(
        /invitation|owner@example\.com/
      );
      expect(go.calledWith('/console/start')).to.equal(false);
    } finally {
      history.replaceState({}, '', original);
    }
  });

  it('orders Needs you, Your plan, then the operator sections', async () => {
    const view = await mount();
    // The plan's holder is layout-neutral: its parts are items of the stack.
    const order = [...view.shadowRoot!.querySelector('.stack')!.children]
      .flatMap((el) =>
        el.classList.contains('plan-hold') ? [...el.children] : [el]
      )
      .map((el) => el.localName);
    // Next steps and its dialogs follow the sections once they settle.
    expect(order).to.deep.equal([
      'inbox-needs-you',
      'outcome-rail',
      'div',
      'dashboard-view',
    ]);
    expect(
      [...view.shadowRoot!.querySelector('.lower')!.children].map(
        (el) => el.localName
      )
    ).to.deep.equal(['briefing-sections', 'pinned-views']);
    expect(view.shadowRoot!.querySelector('h1')!.textContent).to.equal('Home');
  });

  describe('a plan that arrives before the queue above it', () => {
    let finishInbox: () => void;
    let inbox: Promise<void>;
    let inboxBody: () => Response;
    const rows = (n: number) =>
      Array.from({ length: n }, (_, i) => ({
        id: `failure:flow-${i}:tool_error`,
        kind: 'failures',
        priority: 4,
        deadline: null,
        requested_at: asOf,
        decided_at: null,
        revision: '1',
        eligible: true,
        title: `Example flow ${i} failed with a title long enough to wrap`,
        detail: 'Tool error',
        evidence: {},
        case_id: null,
        fingerprint: null,
        state: 'waiting',
      }));

    beforeEach(() => {
      inbox = new Promise((resolve) => (finishInbox = resolve));
      inboxBody = () =>
        json({ items: rows(3), next_cursor: null, waiting: 3, by_kind: {} });
    });

    const mountEarly = async (): Promise<BriefingView> => {
      const fetch = window.fetch as sinon.SinonStub;
      fetch.withArgs(sinon.match(/console\/inbox/)).callsFake(async () => {
        await inbox;
        return inboxBody();
      });
      const view = await fixture<BriefingView>(
        html`<briefing-view></briefing-view>`
      );
      await waitUntil(() => view.shadowRoot!.querySelector('outcome-rail'));
      return view;
    };
    const hold = (view: BriefingView) =>
      view.shadowRoot!.querySelector<HTMLElement>('.plan-hold')!;
    // Layout position below the page header: the page's shared entrance
    // moves the whole page together and is not a shift of the plan.
    const railTop = (view: BriefingView) => {
      const root = view.shadowRoot!;
      return (
        root.querySelector<HTMLElement>('outcome-rail')!.offsetTop -
        root.querySelector<HTMLElement>('.head')!.offsetTop
      );
    };

    for (const width of [390, 820, 1280, 1440])
      it(`keeps its controls inert until the queue has rows at ${width}`, async () => {
        await setViewport({ width, height: 900 });
        const view = await mountEarly();
        expect(hold(view).inert).to.equal(true);
        expect(
          view.shadowRoot!.querySelector('.lower')!.hasAttribute('inert')
        ).to.equal(true);
        expect(hold(view).getAttribute('aria-busy')).to.equal('true');
        // The plan keeps its place in the order and its real size.
        expect(
          view.shadowRoot!.querySelector('outcome-rail')!.offsetHeight
        ).to.be.greaterThan(0);
        finishInbox();
        await waitUntil(() => !hold(view).inert);
        expect(hold(view).hasAttribute('aria-busy')).to.equal(false);
        const settled = railTop(view);
        await new Promise((r) => setTimeout(r, 150));
        // Released only after the queue's last move: the controls stay put.
        expect(railTop(view)).to.equal(settled);
      });

    it('turns away a real click on the held plan, then accepts it', async () => {
      await setViewport({ width: 1280, height: 900 });
      const view = await mountEarly();
      const rail = view.shadowRoot!.querySelector('outcome-rail')!;
      let clicks = 0;
      rail.addEventListener('click', () => clicks++);
      const at = (): [number, number] => {
        const box = rail.getBoundingClientRect();
        return [Math.round(box.left + 12), Math.round(box.top + 12)];
      };
      await sendMouse({ type: 'click', position: at() });
      expect(clicks).to.equal(0);
      expect(rail.matches(':focus-within')).to.equal(false);
      finishInbox();
      await waitUntil(() => !hold(view).inert);
      await new Promise((r) => setTimeout(r, 150));
      await sendMouse({ type: 'click', position: at() });
      expect(clicks).to.equal(1);
    });

    it('never holds or dims the plan on a warm return', async () => {
      const cache = new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      });
      setConsoleSession({ enabled: true, permissions: [], cache });
      finishInbox();
      const first = await mountEarly();
      await waitUntil(() => !hold(first).inert);
      first.remove();
      // The second visit's reads hang: only the saved reads paint it.
      inbox = new Promise(() => undefined);
      const view = await fixture<BriefingView>(
        html`<briefing-view></briefing-view>`
      );
      await waitUntil(() => view.shadowRoot!.querySelector('outcome-rail'));
      await waitUntil(() => !hold(view).inert, 'held on a warm return', {
        timeout: 100,
      });
      await new Promise((r) => setTimeout(r, 200));
      const rail = view.shadowRoot!.querySelector('outcome-rail')!;
      expect(getComputedStyle(rail).opacity).to.equal('1');
      cache.dispose();
    });

    it('releases at once when nothing waits, and Home takes the space', async () => {
      inboxBody = () =>
        json({ items: [], next_cursor: null, waiting: 0, by_kind: {} });
      const view = await mountEarly();
      finishInbox();
      await waitUntil(() => !hold(view).inert);
      expect(
        view.shadowRoot!.querySelector('inbox-needs-you')!.hidden
      ).to.equal(true);
    });

    it('releases when the queue fails, keeping its Retry', async () => {
      inboxBody = () => json({ detail: 'unavailable' }, 500);
      const view = await mountEarly();
      finishInbox();
      await waitUntil(() => !hold(view).inert);
      const strip = view.shadowRoot!.querySelector('inbox-needs-you')!;
      expect(strip.shadowRoot!.textContent).to.contain('Retry');
    });

    it('releases after a bounded wait when the queue read hangs', async () => {
      const view = await mountEarly();
      const started = performance.now();
      expect(hold(view).inert).to.equal(true);
      await waitUntil(() => !hold(view).inert, 'still held', {
        timeout: PLAN_HOLD_MS + 1500,
      });
      expect(performance.now() - started).to.be.lessThan(PLAN_HOLD_MS + 1000);
      finishInbox();
    });

    describe('rows that arrive after the bounded wait', () => {
      const base = rows(1)[0];
      // A price notice, an approval with a long argument, then a discovery.
      const mixed = [
        {
          ...base,
          id: 'limit:price:example-model',
          kind: 'limits',
          title: 'Small model needs a price',
          evidence: { price_gap: true, requests: 34 },
        },
        {
          ...base,
          id: 'approval:r1',
          kind: 'approvals',
          title: 'Review worker asks to publish a change',
          deadline: new Date(Date.now() + 6 * 60_000).toISOString(),
          evidence: {
            request_id: 'r1',
            tool: 'publish_change',
            agent: 'Review worker',
            server: 'Example tools',
            rule: 'Review before publication',
            arguments_complete: true,
            arguments: { project: 'Example project '.repeat(10), revision: 42 },
            can_approve: true,
            high_risk: false,
            status: 'pending',
          },
        },
        {
          ...base,
          id: 'discovery:claude_code:agent',
          kind: 'discoveries',
          title: 'A new agent appeared on 8 devices',
          evidence: {
            agent_kind: 'claude_code',
            extension_kind: 'agent',
            versions: ['1.0.3'],
            sources: ['Project settings'],
            devices: 8,
            people: 2,
            device_refs: ['Laptop A', 'Laptop B', 'Builder'],
            approval_state: 'unknown',
            effective_state: 'unknown',
            review_id: 'r1',
            last_seen_at: asOf,
          },
        },
      ];
      let writes: string[];

      /** Count at once, rows only when the test lets them go. */
      const mountLate = async (
        items: unknown[],
        waiting = items.length,
        options: { policy?: Promise<unknown[]>; count?: Promise<void> } = {}
      ): Promise<BriefingView> => {
        writes = [];
        setConsoleSession({
          enabled: true,
          permissions: [
            'view_approvals',
            'decide_approvals',
            'manage_agents',
            'view_agents',
            ...(options.policy ? ['manage_policies', 'view_policies'] : []),
          ],
          cache: new ConsoleReadCache({
            scope: 'late',
            person: 'p',
            effectivePerson: 'p',
            account: 'a',
            accessRevision: '1',
          }),
        });
        const fetch = window.fetch as sinon.SinonStub;
        fetch.callsFake(async (input, init) => {
          const url = new URL(String(input), location.origin);
          const method = (init as RequestInit | undefined)?.method ?? 'GET';
          if (method !== 'GET') {
            writes.push(`${method} ${url.pathname}`);
            return json({ detail: 'refused in test' }, 403);
          }
          if (url.pathname.endsWith('/console/inbox/count')) {
            await options.count;
            return json({ waiting, decided: 0, mine: 0, by_kind: {} });
          }
          if (url.pathname.endsWith('/console/inbox')) {
            await inbox;
            return json({ items, next_cursor: null });
          }
          if (url.pathname.endsWith('/console/outcomes')) return json(read);
          if (url.pathname.endsWith('/console/plan')) return json(plan);
          if (url.pathname.endsWith('/console/briefing/usage'))
            return json({
              ...section('usage'),
              visible: true,
              unit: 'dollars',
              details: {
                current: {
                  requests: 3,
                  dollars: 4,
                  tokens: 50,
                  failed: 0,
                  unpriced: 0,
                  missing_tokens: 0,
                },
              },
            });
          if (url.pathname.includes('/console/briefing/'))
            return json(section(url.pathname.split('/').pop()!));
          if (url.pathname.includes('/policies/proposals'))
            return json((await options.policy) ?? []);
          return json({ organization_name: 'Example Co' });
        });
        const view = await fixture<BriefingView>(
          html`<briefing-view></briefing-view>`
        );
        await waitUntil(() => view.shadowRoot!.querySelector('outcome-rail'));
        await waitUntil(() => !hold(view).inert, 'still held', {
          timeout: PLAN_HOLD_MS + 1500,
        });
        return view;
      };
      const strip = (view: BriefingView) =>
        view.shadowRoot!.querySelector<InboxNeedsYou>('inbox-needs-you')!;
      /** The plan's first control, as a person would aim at it. */
      const target = (view: BriefingView): [number, number] => {
        const rail = view.shadowRoot!.querySelector('outcome-rail')!;
        const control =
          rail.shadowRoot!.querySelector<HTMLButtonElement>('button.link')!;
        expect(control.textContent?.trim()).to.equal('Expand');
        expect(control.disabled).to.equal(false);
        const box = control.getBoundingClientRect();
        return [
          Math.round(box.left + box.width / 2),
          Math.round(box.top + box.height / 2),
        ];
      };
      /** What a click there would reach, through every shadow root. */
      const hit = (x: number, y: number): Element[] => {
        const path: Element[] = [];
        let el = document.elementFromPoint(x, y);
        while (el && !path.includes(el)) {
          path.push(el);
          el = el.shadowRoot?.elementFromPoint(x, y) ?? null;
        }
        return path;
      };

      for (const width of [390, 820, 1280, 1440])
        it(`keeps the plan control under the pointer when mixed rows land late at ${width}`, async () => {
          await setViewport({ width, height: 900 });
          const view = await mountLate(mixed);
          const before = railTop(view);
          const height = strip(view).getBoundingClientRect().height;
          const [x, y] = target(view);
          const aimed = hit(x, y);
          expect(aimed.at(-1)?.closest('button')?.textContent?.trim()).to.equal(
            'Expand'
          );
          const lower = view.shadowRoot!.querySelector('.lower')!;
          expect(lower.hasAttribute('inert')).to.equal(false);
          const usage = view
            .shadowRoot!.querySelector('briefing-sections')!
            .shadowRoot!.querySelector<HTMLElement>(
              '[data-section="usage"] .head'
            )!;
          const usageTop = usage.getBoundingClientRect().top;
          const box = usage.getBoundingClientRect();
          const point: [number, number] = [
            box.left + box.width / 2,
            box.top + box.height / 2,
          ];
          const disclosure = hit(...point)
            .at(-1)
            ?.closest('button');
          expect(disclosure === usage).to.equal(true);
          finishInbox();
          const shadow = strip(view).shadowRoot!;
          await waitUntil(
            () => shadow.querySelectorAll('article[data-id]').length
          );
          const decision = shadow.querySelector('inbox-decision')!;
          const approve = [
            ...decision.shadowRoot!.querySelectorAll('sl-button'),
          ].find((button) => button.textContent?.trim() === 'Review');
          expect(approve?.disabled).to.equal(false);
          expect(
            approve?.shadowRoot?.querySelector('button')?.disabled
          ).to.equal(false);
          expect(usage.getBoundingClientRect().top).to.equal(usageTop);
          expect(
            hit(...point)
              .at(-1)
              ?.closest('button') === disclosure
          ).to.equal(true);
          // The late rows fill the strip's place; nothing below moves.
          expect(railTop(view)).to.equal(before);
          expect(strip(view).getBoundingClientRect().height).to.equal(height);
          const landed = hit(x, y);
          expect(landed.at(-1) === aimed.at(-1)).to.equal(true);
          expect(
            landed.some((el) =>
              ['inbox-decision', 'inbox-needs-you'].includes(el.localName)
            )
          ).to.equal(false);
          // Every row stays reachable: in the place, or by Show in full.
          const kept = shadow.querySelector<HTMLElement>('.kept-body')!;
          expect(kept.getAttribute('role')).to.equal('region');
          expect(shadow.querySelectorAll('article[data-id]')).to.have.length(3);
          if (kept.scrollHeight > kept.clientHeight) {
            await waitUntil(() => shadow.querySelector('button.full'));
            // Whole cards with a line for the rest, or a place that scrolls.
            if (!shadow.querySelector('button.more'))
              expect(kept.tabIndex).to.equal(0);
            shadow.querySelector<HTMLButtonElement>('button.full')!.click();
            await strip(view).updateComplete;
            await waitUntil(() => !shadow.querySelector('.kept-body'));
            const first = shadow.querySelector('article[data-id]')!;
            await waitUntil(() => shadow.activeElement === first);
            expect(
              strip(view).getBoundingClientRect().height
            ).to.be.greaterThan(height);
          } else expect(!!shadow.querySelector('button.full')).to.equal(false);
          expect(writes).to.deep.equal([]);
        });

      // A warm hit is usable during the page entrance. Aim after that
      // shared translation, before releasing the deferred replies.
      const entered = (view: BriefingView) =>
        Promise.all(
          view
            .shadowRoot!.querySelector('.page')!
            .getAnimations()
            .map((animation) => animation.finished)
        );

      for (const kind of ['queue', 'policy', 'beside rows']) {
        it(`keeps an active plan in place on a warm late ${kind} read`, async () => {
          await setViewport({ width: 820, height: 900 });
          const initial = kind === 'beside rows' ? mixed : [];
          finishInbox();
          const first = await mountLate(initial, initial.length, {
            policy: Promise.resolve([]),
          });
          await waitUntil(
            () => !strip(first).shadowRoot!.querySelector('[aria-busy]')
          );
          first.remove();
          const fresh = Promise.withResolvers<void>();
          const fetch = window.fetch as sinon.SinonStub;
          const items = kind === 'policy' ? [] : mixed;
          fetch
            .withArgs(sinon.match(/console\/inbox/))
            .callsFake(async (input) => {
              await fresh.promise;
              return json(
                String(input).includes('/count')
                  ? { waiting: items.length, decided: 0, mine: 0, by_kind: {} }
                  : { items, next_cursor: null }
              );
            });
          fetch
            .withArgs(sinon.match(/policies\/proposals/))
            .callsFake(async () => {
              await fresh.promise;
              return json(
                kind === 'queue'
                  ? []
                  : [
                      {
                        id: 'example',
                        kind: 'policy_change',
                        status: 'pending',
                        summary: {
                          added: 1,
                          removed: 0,
                          changed: 2,
                          loosens: true,
                        },
                        expires_at: new Date(
                          Date.now() + 3600000
                        ).toISOString(),
                      },
                    ]
              );
            });
          const view = await fixture<BriefingView>(
            html`<briefing-view></briefing-view>`
          );
          await waitUntil(
            () =>
              !hold(view).inert &&
              !!view.shadowRoot!.querySelector('outcome-rail')
          );
          await entered(view);
          const before = railTop(view);
          const [x, y] = target(view);
          const aimed = hit(x, y).at(-1);
          expect(aimed?.closest('button')?.textContent?.trim()).to.equal(
            'Expand'
          );
          const shadow = strip(view).shadowRoot!;
          const button = () =>
            kind === 'beside rows'
              ? shadow.querySelector<HTMLButtonElement>('button.latest')
              : view.shadowRoot!.querySelector<HTMLButtonElement>(
                  'button.show-inbox'
                );
          fresh.resolve();
          await waitUntil(button);
          expect(railTop(view)).to.equal(before);
          expect(hit(x, y).at(-1) === aimed).to.equal(true);
          button()!.focus();
          await sendKeys({ press: 'Enter' });
          await waitUntil(() => !button());
          if (kind !== 'queue')
            expect(
              shadow.querySelector('[data-policy-review]')?.getAttribute('href')
            ).to.equal('/console/rules?proposal=example');
          if (kind !== 'policy')
            expect(shadow.querySelectorAll('article[data-id]')).to.have.length(
              3
            );
          expect(strip(view).hidden).to.equal(false);
          expect(writes).to.deep.equal([]);
        });
      }

      it('offers the same reveal above a personal plan when an empty queue fills', async () => {
        await setViewport({ width: 820, height: 900 });
        read = outcomes({ landing: 'member', can_edit: false });
        plan = {
          ...railPlan,
          can_edit: false,
          kind: 'personal',
          rails: [],
          personal: {
            steps: [],
            progress: { verified: 0, skipped: 0, total: 0 },
          },
        };
        const replies = Promise.withResolvers<void>();
        const fetch = window.fetch as sinon.SinonStub;
        let waiting = 0;
        fetch
          .withArgs(sinon.match(/console\/inbox/))
          .callsFake(async (input) => {
            if (waiting) await replies.promise;
            return json(
              String(input).includes('/count')
                ? { waiting, decided: 0, mine: 0, by_kind: {} }
                : { items: waiting ? mixed : [], next_cursor: null }
            );
          });
        setConsoleSession({
          enabled: true,
          permissions: ['view_approvals', 'decide_approvals'],
          cache: new ConsoleReadCache({
            scope: 'member',
            person: 'p',
            effectivePerson: 'p',
            account: 'a',
            accessRevision: '1',
          }),
        });
        const member = (view: BriefingView) =>
          view.shadowRoot!.querySelector('member-home');
        const first = await mount();
        await waitUntil(
          () =>
            member(first)?.shadowRoot?.querySelector('inbox-needs-you')?.hidden
        );
        first.remove();
        waiting = 3;
        const view = await mount();
        await waitUntil(() => member(view) && !member(view)!.inert);
        await entered(view);
        const home = member(view)!.shadowRoot!;
        const rail = home.querySelector('outcome-rail')!;
        const before = rail.getBoundingClientRect().top;
        replies.resolve();
        const button = () =>
          view.shadowRoot!.querySelector<HTMLButtonElement>(
            'button.show-inbox'
          );
        await waitUntil(button);
        expect(button()!.textContent!.trim()).to.equal('Show 3 waiting items');
        expect(rail.getBoundingClientRect().top).to.equal(before);
        button()!.focus();
        await sendKeys({ press: 'Enter' });
        await waitUntil(
          () =>
            home
              .querySelector('inbox-needs-you')!
              .shadowRoot!.querySelectorAll('article[data-id]').length === 3
        );
        expect(button()).to.equal(null);
      });

      for (const empty of [true, false]) {
        it(`keeps the released plan stationary for a late count of ${empty ? 'zero' : 'three'}`, async () => {
          const count = Promise.withResolvers<void>();
          finishInbox();
          const view = await mountLate(empty ? [] : mixed, empty ? 0 : 3, {
            count: count.promise,
          });
          const before = railTop(view);
          const done = new Promise<void>((resolve) =>
            strip(view).addEventListener('inbox-ready', () => resolve(), {
              once: true,
            })
          );
          count.resolve();
          await done;
          await view.updateComplete;
          if (!empty)
            await waitUntil(() =>
              view.shadowRoot!.querySelector('button.show-inbox')
            );
          expect(strip(view).hidden).to.equal(true);
          expect(railTop(view)).to.equal(before);
          expect(writes).to.deep.equal([]);
        });
      }

      it('offers Show in full by keyboard for a long queue in a short place', async () => {
        await setViewport({ width: 820, height: 900 });
        const view = await mountLate(mixed);
        finishInbox();
        const shadow = strip(view).shadowRoot!;
        const full = await waitUntil(
          () => shadow.querySelector<HTMLButtonElement>('button.full'),
          'no Show in full'
        ).then(() => shadow.querySelector<HTMLButtonElement>('button.full')!);
        full.focus();
        await sendKeys({ press: 'Enter' });
        await waitUntil(() => !shadow.querySelector('.kept-body'));
        expect(shadow.activeElement?.getAttribute('data-id')).to.equal(
          'approval:r1'
        );
        expect(writes).to.deep.equal([]);
      });

      it('still clears a queue that turns out empty', async () => {
        const view = await mountLate([], 1);
        finishInbox();
        await waitUntil(() => strip(view).hidden, 'kept an empty place');
      });

      it('keeps the place with Retry when the late read fails', async () => {
        await setViewport({ width: 820, height: 900 });
        const view = await mountLate(mixed);
        const before = railTop(view);
        (window.fetch as sinon.SinonStub)
          .withArgs(sinon.match(/console\/inbox\?/))
          .callsFake(async () => {
            await inbox;
            return json({ detail: 'unavailable' }, 500);
          });
        strip(view).load();
        finishInbox();
        await waitUntil(() =>
          strip(view).shadowRoot!.textContent!.includes('Retry')
        );
        expect(railTop(view)).to.equal(before);
      });
    });
  });

  it('keeps operator sections in place while checking an empty plan', async () => {
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => (finish = resolve));
    (window.fetch as sinon.SinonStub)
      .withArgs(sinon.match(/console\/plan$/))
      .returns(pending);
    const view = await fixture<BriefingView>(
      html`<briefing-view></briefing-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(
      () =>
        !root
          .querySelector('inbox-needs-you')!
          .shadowRoot!.querySelector('[aria-busy]')
    );
    expect(root.querySelector('.slot[aria-busy]')).to.exist;
    const top = () =>
      root.querySelector<HTMLElement>('briefing-sections')!.offsetTop;
    const before = top();
    finish(json({ ...railPlan, kind: 'none', outcomes: [], rails: [] }));
    await waitUntil(() => !root.querySelector('.slot[aria-busy]'));
    expect(top()).to.equal(before);
  });

  it('reserves no column, heading or gap for Pinned views without pins', async () => {
    const view = await mount();
    const root = view.shadowRoot!;
    const pins = root.querySelector('pinned-views')!;
    await pins.updateComplete;
    expect(pins.hidden).to.equal(true);
    expect(root.textContent).not.to.contain('Pinned views');
    const lower = root.querySelector<HTMLElement>('.lower')!;
    expect(
      getComputedStyle(lower).gridTemplateColumns.split(' ')
    ).to.have.length(1);
    expect(
      root.querySelector<HTMLElement>('briefing-sections')!.offsetWidth
    ).to.equal(lower.clientWidth);
  });

  it('restores a nested link and the scroll port on Back when the row arrives late', async () => {
    const original = location.href;
    const state = history.state;
    const cache = new ConsoleReadCache({
      scope: 'one',
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: [], cache });
    const port = await fixture<HTMLElement>(
      html`<main id="console-main" style="height:150px;overflow:auto"></main>`
    );
    const open = async () => {
      const home = document.createElement('briefing-view');
      port.append(home);
      await home.updateComplete;
      return home;
    };
    const destination = (v: BriefingView) =>
      v
        .shadowRoot!.querySelector('briefing-sections')
        ?.shadowRoot?.querySelector('briefing-activity')
        ?.shadowRoot?.querySelector<HTMLAnchorElement>(
          'a[href^="/console/audit?since="]'
        );
    const cancel = (event: Event) => event.preventDefault();
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    document.addEventListener('click', cancel);
    try {
      history.replaceState({}, '', '/console');
      const first = await open();
      await waitUntil(() => !!destination(first));
      const link = destination(first)!;
      link.focus();
      const position = port.scrollTop;
      expect(position).to.be.greaterThan(0);
      link.click();
      expect(Object.keys(history.state)).to.deep.equal(['briefingVisit']);
      history.pushState({}, '', '/console/audit');
      first.remove();
      cache.invalidate('console.briefing.activity');
      delayActivity = gate;
      const back = new Promise<void>((done) =>
        window.addEventListener('popstate', () => done(), { once: true })
      );
      history.back();
      await back;
      port.scrollTop = 0;
      const second = await open();
      expect(!!destination(second)).to.equal(false);
      release();
      await waitUntil(
        () => !!destination(second)?.matches(':focus'),
        'Back to the original link'
      );
      expect(port.scrollTop).to.equal(position);
      destination(second)!.click();
      second.remove();
      cache.dispose();
      const other = await open();
      await waitUntil(() => !!destination(other));
      expect(destination(other)!.matches(':focus')).to.equal(false);
    } finally {
      release();
      document.removeEventListener('click', cancel);
      history.replaceState(state, '', original);
    }
  });

  it('puts pins below the sections unless they fit beside, and the last Unpin reclaims the width', async () => {
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    let saved = [{ list: 'inbox', filters: { state: 'decided' } }];
    (window.fetch as sinon.SinonStub)
      .withArgs(sinon.match(/console\/me$/))
      .callsFake(async (_: unknown, init?: RequestInit) => {
        if (init?.method === 'PATCH')
          saved = JSON.parse(String(init.body)).pins;
        return json({
          scope: 'one',
          pin_scope: 'personal',
          revision: 'r'.repeat(64),
          new_console: true,
          sections: {},
          revealed: [],
          pins: saved,
        });
      });
    await setConsoleFramesAvailable(true);
    const view = await fixture<BriefingView>(
      html`<briefing-view style="display:block;width:1000px"></briefing-view>`
    );
    const root = view.shadowRoot!;
    const lower = root.querySelector<HTMLElement>('.lower')!;
    const pins = root.querySelector('pinned-views')!;
    await waitUntil(
      () => !pins.hidden && !!root.querySelector('briefing-sections')
    );
    const dashboard = root.querySelector<HTMLElement>('briefing-sections')!;
    // 1000 px is below the beside threshold: the pins sit under the sections.
    expect(pins.beside).to.equal(false);
    expect(dashboard.offsetWidth).to.equal(lower.clientWidth);
    expect(pins.offsetTop).to.be.at.least(
      dashboard.offsetTop + dashboard.offsetHeight
    );
    view.style.width = '1700px';
    await waitUntil(() => pins.beside);
    await view.updateComplete;
    expect(dashboard.offsetWidth).to.be.at.least(
      PINS_BESIDE_MIN_WIDTH - 18 * 16 - 16 - 1
    );
    expect(pins.offsetTop).to.equal(dashboard.offsetTop);
    pins.shadowRoot!.querySelector<HTMLButtonElement>('li .remove')!.click();
    await waitUntil(() => pins.hidden);
    expect(pins.hidden).to.equal(true);
    expect(dashboard.offsetWidth).to.equal(lower.clientWidth);
  });

  it('only puts pins beside a lower area that keeps the sections whole', () => {
    expect(pinsFitBeside(1000)).to.equal(false);
    // The single-column rows keep 52rem beside an 18rem pin column.
    expect(PINS_BESIDE_MIN_WIDTH - 18 * 16 - 16).to.be.at.least(52 * 16 - 16);
    expect(pinsFitBeside(PINS_BESIDE_MIN_WIDTH)).to.equal(true);
  });

  it('has no primary action and keeps Start something new for editors', async () => {
    const view = await mount();
    expect(
      view.shadowRoot!.querySelector('sl-button[variant="primary"]')
    ).to.equal(null);
    expect(
      view.shadowRoot!.querySelector('.head a.start')!.getAttribute('href')
    ).to.equal('/console/start');
  });

  it('aligns the Home controls and keeps touch targets when the header wraps', async () => {
    const view = await mount();
    const root = view.shadowRoot!;
    await waitUntil(() => root.querySelector('dashboard-view[steps-only]'));
    root.querySelector('dashboard-view')!.dispatchEvent(
      new CustomEvent('briefing-header', {
        detail: { fleetMap: { userId: 'u-1', instanceAdmin: false } },
      })
    );
    await view.updateComplete;
    const launcher = root.querySelector('fleet-map-launcher')!;
    await launcher.updateComplete;
    const trigger = launcher.shadowRoot!.querySelector('sl-button')!;
    await trigger.updateComplete;
    const controls = [
      trigger,
      root.querySelector('a.start')!,
      root.querySelector('select.range')!,
    ];
    const original = { width: innerWidth, height: innerHeight };
    try {
      for (const width of [1440, 1280, 820, 767, 390, 360]) {
        await setViewport({ width, height: 900 });
        const visible = width <= 640 ? controls.slice(1) : controls;
        const boxes = visible.map((item) => item.getBoundingClientRect());
        expect(
          new Set(boxes.map((box) => Math.round(box.top))).size,
          String(width)
        ).to.equal(1);
        for (const box of boxes) {
          expect(box.height).to.be.closeTo(width < 768 ? 44 : 32, 0.01);
          expect(box.width).to.be.at.least(44);
        }
        expect(root.querySelectorAll('h1')).to.have.length(1);
        if (width <= 640)
          expect(launcher.getBoundingClientRect().width).to.equal(0);
      }
      await setViewport({ width: 1440, height: 900 });
      view.style.width = '320px';
      const head = root.querySelector('.head-actions')!;
      expect(head.scrollWidth).to.be.at.most(320);
      expect(head.clientHeight).to.be.at.most(2 * 32 + 8);
    } finally {
      await setViewport(original);
    }
  });

  it('keeps the header controls still when late controls arrive', async () => {
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => (finish = resolve));
    const fetch = window.fetch as sinon.SinonStub;
    fetch.withArgs(sinon.match(/console\/outcomes$/)).returns(pending);
    fetch
      .withArgs(sinon.match(/console\/plan$/))
      .callsFake(async () => (await pending, json(plan)));
    const original = { width: innerWidth, height: innerHeight };
    try {
      await setViewport({ width: 820, height: 900 });
      const view = await fixture<BriefingView>(
        html`<briefing-view></briefing-view>`
      );
      const root = view.shadowRoot!;
      await view.updateComplete;
      expect(root.querySelector('a.start')).to.equal(null);
      expect(root.querySelector('fleet-map-launcher')).to.equal(null);
      // Places relative to the title, so a scroll of the page is no move.
      const at = (selector: string) => {
        const box = root.querySelector(selector)!.getBoundingClientRect();
        const h1 = root.querySelector('h1')!.getBoundingClientRect();
        return [box.left - h1.left, box.top - h1.top];
      };
      const range = at('select.range');
      finish(json(outcomes()));
      await waitUntil(() => root.querySelector('a.start'));
      await waitUntil(() => root.querySelector('dashboard-view[steps-only]'));
      root.querySelector('dashboard-view')!.dispatchEvent(
        new CustomEvent('briefing-header', {
          detail: { fleetMap: { userId: 'u-1', instanceAdmin: false } },
        })
      );
      await view.updateComplete;
      await root.querySelector<
        HTMLElement & { updateComplete: Promise<unknown> }
      >('fleet-map-launcher')!.updateComplete;
      // Start something new and the map launcher fill free space on the
      // left: the range does not move.
      expect(at('select.range')).to.deep.equal(range);
      const start = root.querySelector('a.start')!.getBoundingClientRect();
      const launcher = root
        .querySelector('fleet-map-launcher')!
        .getBoundingClientRect();
      // Still one row, flush right, launcher first as before.
      expect(launcher.right).to.be.at.most(start.left);
      expect(launcher.top).to.be.at.most(start.bottom);
      expect(launcher.width).to.be.greaterThan(0);
    } finally {
      finish(json(outcomes()));
      await setViewport(original);
    }
  });

  it('shows no single-tab row and ages the sections own stamp', async () => {
    const view = await mount();
    const root = view.shadowRoot!;
    expect(root.querySelector('nav.tabs')).to.equal(null);
    expect(root.querySelector('.state')!.textContent).not.to.contain(
      'just now'
    );
    // The stamp is the time of the sections' last read, not a fixed word.
    await waitUntil(() => root.querySelector('.state relative-time-label'));
    expect(
      (
        root.querySelector('.state relative-time-label') as HTMLElement & {
          timestamp: string;
        }
      ).timestamp
    ).to.equal(asOf);
    const updated = new Date(Date.now() - 5 * 60_000).toISOString();
    await waitUntil(() => root.querySelector('dashboard-view[steps-only]'));
    root.querySelector('dashboard-view')!.dispatchEvent(
      new CustomEvent('briefing-header', {
        detail: {
          updatedAt: updated,
          fleetMap: {
            timeRange: 'last-30',
            userId: 'u-1',
            instanceAdmin: false,
          },
        },
      })
    );
    await view.updateComplete;
    const stamp = root.querySelector(
      '.state relative-time-label'
    ) as HTMLElement & {
      timestamp: string;
    };
    // Dashboard events supply the launcher, while the sections own freshness.
    expect(stamp.timestamp).to.equal(asOf);
    const launch = root
      .querySelector('.head')!
      .querySelector('fleet-map-launcher')!;
    expect(launch).to.exist;
    await launch.updateComplete;
    expect(launch.shadowRoot!.textContent).to.contain('Work activity map');
    const range = root.querySelector<HTMLSelectElement>('select.range')!;
    range.value = '7d';
    range.dispatchEvent(new Event('change'));
    await view.updateComplete;
    expect(launch.getAttribute('time-range')).to.equal('last-7');
  });

  it('lets the sections keep Next steps only while no plan step shows', async () => {
    const view = await mount();
    await waitUntil(() =>
      view.shadowRoot!.querySelector('dashboard-view[steps-only]')
    );
    const dashboard = view.shadowRoot!.querySelector(
      'dashboard-view'
    ) as HTMLElement & {
      planShown: boolean;
    };
    expect(dashboard.hasAttribute('plan-shown')).to.equal(true);
  });

  it('hands Next steps back to the sections when there is no plan', async () => {
    plan = { ...railPlan, kind: 'none', outcomes: [], rails: [] };
    const view = await mount();
    await waitUntil(() =>
      view.shadowRoot!.querySelector('dashboard-view[steps-only]')
    );
    const dashboard = view.shadowRoot!.querySelector(
      'dashboard-view'
    ) as HTMLElement & {
      planShown: boolean;
    };
    await waitUntil(() => !view.shadowRoot!.querySelector('.slot[aria-busy]'));
    await view.updateComplete;
    expect(dashboard.hasAttribute('plan-shown')).to.equal(false);
  });

  it('shows the team plan card for a team plan', async () => {
    plan = {
      ...railPlan,
      kind: 'team',
      rails: [],
      team: {
        steps: [
          {
            key: 'team',
            state: 'todo',
            evidence: '',
            href: null,
            facts: {},
            revision: 1,
            owner: { id: 'u', name: 'Jane Doe' },
          },
        ],
        progress: { verified: 0, skipped: 0, total: 1 },
        next: { key: 'team', owner: { id: 'u', name: 'Jane Doe' } },
        rails: [],
      },
    };
    const view = await mount();
    const card = view.shadowRoot!.querySelector('plan-card')!;
    await card.updateComplete;
    expect(card.shadowRoot!.querySelector('.summary')!.textContent).to.equal(
      'Bring the team next · Jane Doe'
    );
  });

  it('continues a chosen outcome and returns to the card on query-only moves', async () => {
    plan = {
      ...railPlan,
      kind: 'team',
      team: {
        steps: railPlan.rails[0].steps,
        progress: railPlan.rails[0].progress,
        next: null,
        rails: ['approve'],
      },
    };
    const view = await mount();
    expect(view.shadowRoot!.querySelector('plan-card')).to.exist;
    view.onAfterEnter({ searchParams: new URLSearchParams('outcome=approve') });
    await view.updateComplete;
    expect(
      view.shadowRoot!.querySelector('outcome-rail')?.rail?.outcome
    ).to.equal('approve');
    expect(view.shadowRoot!.querySelector('a[href="/console/plan"]')).to.exist;
    expect(view.shadowRoot!.querySelector('plan-card')).not.to.exist;
    view.onAfterEnter({ searchParams: new URLSearchParams() });
    await view.updateComplete;
    expect(view.shadowRoot!.querySelector('plan-card')).to.exist;
  });

  it('says so when the address names no outcome of the plan', async () => {
    const view = await mount();
    view.onAfterEnter({
      searchParams: new URLSearchParams('outcome=not-a-plan'),
    });
    await view.updateComplete;
    const note = view.shadowRoot!.querySelector('.unknown-outcome')!;
    expect(note.getAttribute('role')).to.equal('status');
    expect(note.textContent).to.contain('“not-a-plan” is not an outcome');
    view.onAfterEnter({ searchParams: new URLSearchParams('outcome=approve') });
    await view.updateComplete;
    expect(view.shadowRoot!.querySelector('.unknown-outcome')).to.equal(null);
  });

  it('gives an invited member the personal Home', async () => {
    read = outcomes({ landing: 'member', can_edit: false });
    plan = {
      ...railPlan,
      can_edit: false,
      kind: 'personal',
      rails: [],
      personal: {
        steps: [
          {
            key: 'connect',
            state: 'todo',
            evidence: '',
            href: null,
            facts: {},
          },
        ],
        progress: { verified: 0, skipped: 0, total: 1 },
      },
    };
    const view = await mount();
    await waitUntil(() => view.shadowRoot!.querySelector('member-home'));
    expect(view.shadowRoot!.querySelector('a.start')).to.equal(null);
    expect(view.shadowRoot!.querySelector('dashboard-view')).to.equal(null);
    // Only permitted, personal operator rows follow the member plan.
    expect(view.shadowRoot!.querySelector('briefing-sections')).to.exist;
    expect(go.called).to.be.false;
  });

  describe('work activity map for a member', () => {
    const personal = (): ConsolePlan => ({
      ...railPlan,
      can_edit: false,
      kind: 'personal',
      rails: [],
      personal: { steps: [], progress: { verified: 0, skipped: 0, total: 0 } },
    });
    let mask: Record<string, string[]>;
    let fleet: sinon.SinonStub;
    const original = { width: innerWidth, height: innerHeight };

    // Synthetic replies only: a test identity, a mask and a pending map.
    const memberHome = async (
      permissions: string[] | null,
      invited = false
    ): Promise<BriefingView> => {
      setNewConsoleForTest(true);
      setConsoleSession({
        enabled: true,
        permissions,
        cache: new ConsoleReadCache({
          person: 'member-1',
          effectivePerson: 'member-1',
          account: 'account',
          scope: 'account',
          accessRevision: '1',
        }),
      });
      await loadNavigation();
      read = outcomes({ landing: 'member', can_edit: false });
      plan = personal();
      if (invited)
        plan.personal!.steps = [
          {
            key: 'connect',
            state: 'todo',
            evidence: '',
            href: null,
            facts: {},
          },
        ];
      return mount();
    };

    beforeEach(() => {
      mask = { home: ['briefing'], agents: ['agents'] };
      fleet = sinon.stub().returns(new Promise<Response>(() => undefined));
      const stub = window.fetch as sinon.SinonStub;
      stub.withArgs(sinon.match(/console\/navigation$/)).callsFake(async () =>
        json({
          scope: 'test',
          permission_revision: 'p1',
          children: mask,
          exists: {},
          sections: [],
        })
      );
      stub
        .withArgs(sinon.match(/auth\/users\/me$/))
        .callsFake(async () =>
          json({ id: 'member-1', is_superuser: false, permissions: [] })
        );
      stub.withArgs(sinon.match(/fleet\/map/)).callsFake(fleet);
    });

    afterEach(async () => {
      await setViewport(original);
    });

    const launcher = (view: BriefingView) =>
      view.shadowRoot!.querySelector('fleet-map-launcher');

    for (const invited of [false, true]) {
      it(`offers the scoped launcher on ${invited ? 'invited' : 'member'} Home`, async () => {
        await setViewport({ width: 1280, height: 900 });
        const view = await memberHome(['view_agents'], invited);
        await waitUntil(() => view.shadowRoot!.querySelector('member-home'));
        await waitUntil(() => launcher(view));
        expect(launcher(view)!.hasAttribute('activity')).to.be.true;
        // Never the operator dashboard.
        expect(view.shadowRoot!.querySelector('dashboard-view')).to.equal(null);
      });
    }

    it('leaves it to the Map page once Home has a Map tab', async () => {
      mask = { home: ['briefing', 'map'], agents: ['agents'] };
      const view = await memberHome(['view_agents']);
      await waitUntil(() => view.shadowRoot!.querySelector('nav.tabs'));
      await new Promise((r) => setTimeout(r, 50));
      expect(launcher(view)).to.equal(null);
    });

    it('opens by keyboard, dismisses with Escape and returns focus', async () => {
      await setViewport({ width: 1280, height: 900 });
      const view = await memberHome(['view_agents']);
      await waitUntil(() => launcher(view));
      const host = launcher(view)! as HTMLElement & {
        updateComplete: Promise<unknown>;
      };
      await host.updateComplete;
      const open = host.shadowRoot!.querySelector<HTMLElement>(
        '[data-testid="fleet-map-open"]'
      )!;
      open.click();
      await waitUntil(() => host.shadowRoot!.querySelector('dialog[open]'));
      expect(fleet.called).to.be.true;
      window.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Escape', cancelable: true })
      );
      await waitUntil(() => !host.shadowRoot!.querySelector('dialog[open]'));
      await waitUntil(() => host.shadowRoot!.activeElement === open);
      expect(location.pathname).to.not.contain('map');
    });

    it('withholds it without a permitted source', async () => {
      mask = { home: ['briefing'] };
      const view = await memberHome(['view_agents']);
      await new Promise((r) => setTimeout(r, 50));
      expect(launcher(view)).to.equal(null);
    });

    it('withholds it when the mask allows but the person does not', async () => {
      const view = await memberHome(['view_flows']);
      await new Promise((r) => setTimeout(r, 50));
      expect(launcher(view)).to.equal(null);
    });

    it('removes it when access is revoked or the scope ends', async () => {
      const view = await memberHome(['view_agents']);
      await waitUntil(() => launcher(view));
      mask = { home: ['briefing'] };
      await loadNavigation();
      await waitUntil(() => !launcher(view));
      mask = { home: ['briefing'], agents: ['agents'] };
      await loadNavigation();
      await waitUntil(() => launcher(view));
      setConsoleSession(null);
      await waitUntil(() => !launcher(view));
    });

    it('hides the button on a phone, as Classic does', async () => {
      await setViewport({ width: 390, height: 844 });
      const view = await memberHome(['view_agents']);
      await waitUntil(() => launcher(view));
      const host = launcher(view)! as HTMLElement & {
        updateComplete: Promise<unknown>;
      };
      await host.updateComplete;
      const open = host.shadowRoot!.querySelector<HTMLElement>(
        '[data-testid="fleet-map-open"]'
      )!;
      expect(getComputedStyle(open).display).to.equal('none');
    });
  });

  for (const enabled of [true, false]) {
    it(
      'limits personal sign-in to an active member in the new frame (enabled=' +
        enabled +
        ')',
      async () => {
        read = outcomes({ landing: 'member', can_edit: false });
        const cache = new ConsoleReadCache({
          scope: 'own',
          person: 'p',
          effectivePerson: 'p',
          account: 'acct',
          accessRevision: 'one',
        });
        setConsoleSession({ enabled, cache, permissions: [] });
        const fetch = window.fetch as sinon.SinonStub;
        fetch
          .withArgs(sinon.match(/agents\/connections\/setup/))
          .callsFake(async () =>
            json({
              member: cache.scope.effectivePerson,
              sets: [],
              bound: null,
              slug: null,
              servers: [],
            })
          );
        fetch
          .withArgs(sinon.match(/agents\/connections[?]/))
          .callsFake(async () =>
            json({ items: [], total: 0, next_cursor: null })
          );
        const view = await mount();
        const root = view.shadowRoot!;
        await waitUntil(() => root.querySelector('member-home'));
        const launch = root.querySelector<HTMLButtonElement>('[data-connect]');
        expect(!!launch).to.equal(enabled);
        const dialog = () => root.querySelector('connect-agent');
        if (!enabled) {
          view.onAfterEnter({
            searchParams: new URLSearchParams('dialog=connect'),
          });
          await view.updateComplete;
          expect(dialog()).to.equal(null);
          return;
        }
        launch!.click();
        await waitUntil(() =>
          dialog()?.shadowRoot?.textContent?.includes(
            'Current inherited access'
          )
        );
        expect(
          dialog()!.shadowRoot!.querySelector('option[value=key]')
        ).to.equal(null);
        const discovery =
          dialog()!.shadowRoot!.querySelector<HTMLInputElement>('sl-switch')!;
        expect(discovery.checked).to.be.false;
        discovery.checked = true;
        discovery.dispatchEvent(new Event('sl-change'));
        expect(dialog()!.shadowRoot!.querySelector('[data-managed]')).to.be
          .null;
        const reads = fetch
          .getCalls()
          .filter((c) => String(c.args[0]).includes('/agents/'));
        expect(reads.some((c) => String(c.args[0]).includes('own=true'))).to.be
          .true;
        expect(
          reads.every(
            (c) =>
              String(c.args[0]).includes('/agents/connections') &&
              (c.args[1]?.method ?? 'GET') === 'GET'
          )
        ).to.be.true;
        view.onAfterEnter({ searchParams: new URLSearchParams() });
        await view.updateComplete;
        expect(dialog()).to.equal(null);
        view.onAfterEnter({
          searchParams: new URLSearchParams('dialog=connect'),
        });
        await waitUntil(() => dialog()?.shadowRoot?.querySelector('sl-switch'));
        expect(
          dialog()!.shadowRoot!.querySelector('sl-switch')
        ).to.have.property('checked', false);
        cache.dispose();
        await view.updateComplete;
        expect(dialog()).to.equal(null);
        expect(root.textContent).to.contain('Your access changed');
      }
    );
  }

  it('opens Map from a link that names its tab, with its filters', () => {
    const at = (search: string, pathname = '/console', hash = '') => ({
      pathname,
      search,
      hash,
    });
    expect(homeTabTarget(null, at('?tab=map'))).to.equal('/console/map');
    expect(homeTabTarget('briefing', at('?tab=map&kind=agent'))).to.equal(
      '/console/map?kind=agent'
    );
    expect(homeTabTarget('map', at('?tab=briefing'))).to.equal(null);
    expect(homeTabTarget('briefing', at(''))).to.equal(null);
    expect(homeTabTarget('map', at(''))).to.equal('/console/map');
  });

  it('sends a new owner to Start only from a bare Home link', () => {
    const at = (pathname: string, search = '', hash = '') => ({
      pathname,
      search,
      hash,
    });
    expect(mayRedirectToStart('start', at('/console'))).to.be.true;
    expect(mayRedirectToStart('start', at('/console', '?tab=map'))).to.be.false;
    expect(mayRedirectToStart('start', at('/console', '', '#usage'))).to.be
      .false;
    expect(mayRedirectToStart('briefing', at('/console'))).to.be.false;
    expect(mayRedirectToStart('member', at('/console'))).to.be.false;
  });

  it('keeps Home when the outcome read fails', async () => {
    sinon.restore();
    go = sinon.stub(Router, 'go');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/plan')) return json(railPlan);
      return json({ detail: 'down' }, 500);
    });
    const view = await mount();
    expect(go.called).to.be.false;
    expect(view.shadowRoot!.querySelector('h1')!.textContent).to.equal('Home');
  });

  it('shows a compact saved plan, its next link and exact refresh time on Home', async () => {
    const view = await mount();
    const root = view.shadowRoot!;
    const rail = root.querySelector('outcome-rail')!;
    await rail.updateComplete;
    const toggle =
      rail.shadowRoot!.querySelector<HTMLButtonElement>('[aria-expanded]')!;
    expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    expect(rail.shadowRoot!.querySelector('.head a')!.textContent).to.contain(
      'Write a rule'
    );
    toggle.click();
    await rail.updateComplete;
    expect(rail.shadowRoot!.querySelectorAll('.step')).to.have.length(4);
    await waitUntil(() => root.querySelector('relative-time-label time'));
    expect(root.querySelector('time')!.dateTime).to.equal(asOf);
    expect(root.querySelector('time')!.title).not.to.equal('');
    expect(document.title).to.contain('Home');
  });

  it('reads the plan again when a held call starts to wait', async () => {
    const view = await mount();
    const reads = () =>
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .filter((call) => String(call.args[0]).includes('/console/plan'))
        .length;
    const count = (detail: number) =>
      window.dispatchEvent(new CustomEvent(INBOX_COUNT_EVENT, { detail }));
    count(0);
    await view.updateComplete;
    const before = reads();
    count(0);
    expect(reads()).to.equal(before);
    count(1);
    await waitUntil(() => reads() > before);
  });

  it('opens the plan until its first step is done', async () => {
    plan = structuredClone(railPlan);
    plan.rails[0].steps[0].state = 'todo';
    plan.rails[0].progress.verified = 0;
    const view = await mount();
    const rail = view.shadowRoot!.querySelector('outcome-rail')!;
    await rail.updateComplete;
    expect(
      rail
        .shadowRoot!.querySelector('[aria-expanded]')!
        .getAttribute('aria-expanded')
    ).to.equal('true');
    expect(rail.shadowRoot!.querySelectorAll('.step')).to.have.length(4);
  });

  it('never restores the checklist on an unresolved plan failure', async () => {
    (window.fetch as sinon.SinonStub)
      .withArgs(sinon.match(/console\/plan$/))
      .resolves(new Response('{}', { status: 503 }));
    const view = await mount();
    const root = view.shadowRoot!;
    expect(root.querySelector('[role=alert]')?.textContent).to.include(
      'Could not check your plan'
    );
    expect(
      !!root.querySelector('dashboard-view[steps-only]:not([plan-shown])')
    ).to.equal(false);
  });
});
