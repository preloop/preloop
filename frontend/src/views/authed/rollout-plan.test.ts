import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleReader, setConsoleSession } from '../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import type { ConsolePlan, PlanStep } from '../../console-plan-api';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { primaryAction, type RolloutPlan } from './rollout-plan';
import './rollout-plan';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const OWNER = { id: 'user-1', name: 'Jane Doe' };
const KEYS = ['team', 'agents', 'review', 'presets', 'controls', 'reports'];

function steps(
  states: Partial<Record<string, PlanStep['state']>> = {}
): PlanStep[] {
  return KEYS.map((key, index) => ({
    key,
    state: states[key] ?? 'todo',
    evidence: `Evidence for ${key}`,
    href: key === 'reports' ? '/console/reports/delivery/run-1' : null,
    facts:
      key === 'controls'
        ? { controls: { rule: true, budget: false, check: false } }
        : {},
    revision: index + 1,
    owner: OWNER,
    invitation: null,
    skipped: null,
  }));
}

function plan(rows: PlanStep[], extra: Partial<ConsolePlan> = {}): ConsolePlan {
  const verified = rows.filter((s) => s.state === 'done').length;
  const skipped = rows.filter((s) => s.state === 'skipped').length;
  const next = rows.find((s) => s.state === 'needs_you' || s.state === 'todo');
  return {
    outcomes: ['team'],
    can_edit: true,
    kind: 'team',
    rails: [],
    team: {
      steps: rows,
      progress: { verified, skipped, total: rows.length },
      next: next ? { key: next.key, owner: next.owner } : null,
      rails: [],
    },
    personal: null,
    ...extra,
  };
}

describe('Rollout plan', () => {
  let body: ConsolePlan | null;
  let status: number;
  let patch: (key: string, change: Record<string, unknown>) => Response;
  const patches: { key: string; change: Record<string, unknown> }[] = [];

  const mount = async (): Promise<RolloutPlan> => {
    const view = await fixture<RolloutPlan>(
      html`<rollout-plan></rollout-plan>`
    );
    await waitUntil(
      () => view.shadowRoot!.querySelector('plan-rows, .note, [role="alert"]'),
      'plan rendered'
    );
    return view;
  };
  const rows = (view: RolloutPlan) =>
    view.shadowRoot!.querySelector('plan-rows')!.shadowRoot!;

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    patches.length = 0;
    status = 200;
    body = plan(steps({ team: 'done', agents: 'waiting' }));
    patch = (_key, change) =>
      json(
        plan(
          steps({
            team: 'done',
            agents: 'waiting',
            presets: change.action === 'skip' ? 'skipped' : 'todo',
          })
        )
      );
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (init?.method === 'PATCH') {
        const key = url.pathname.split('/').pop()!;
        const change = JSON.parse(String(init.body));
        patches.push({ key, change });
        return patch(key, change);
      }
      if (url.pathname.endsWith('/console/plan'))
        return status === 200 ? json(body) : json({ detail: 'x' }, status);
      return json({ people: [], next_offset: null });
    });
  });

  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('names the browser tab after the page, not the marketing default', async () => {
    document.title = 'Marketing default';
    await mount();
    expect(document.title).to.match(/^Rollout plan( · .+)?$/);
  });

  describe('when the navigation revision replaces the session', () => {
    let cache: ConsoleReadCache;

    async function accept(
      account = 'account',
      permissions = ['manage_account']
    ): Promise<ConsoleReadCache> {
      (window.fetch as sinon.SinonStub)
        .withArgs(sinon.match(/auth\/users\/me$/))
        .resolves(
          json({
            id: 'member',
            person_id: 'reader',
            account_id: account,
            permissions,
          })
        );
      const profile = await getUserProfile();
      setConsoleReader(profile);
      cache = new ConsoleReadCache({
        account,
        person: 'reader',
        effectivePerson: 'member',
        scope: 'test',
        accessRevision: String(Math.random()),
      });
      setConsoleSession({
        enabled: true,
        permissions: profile.permissions ?? null,
        cache,
      });
      return cache;
    }

    function withdraw(): (next?: ConsoleReadCache) => void {
      let finish!: (next?: ConsoleReadCache) => void;
      cache.permissionCheck = new Promise((resolve) => (finish = resolve));
      setConsoleSession(null);
      invalidateUserProfileCache();
      return finish;
    }

    beforeEach(async () => {
      setNewConsoleForTest(true);
      await accept();
    });

    afterEach(() => {
      setConsoleSession(null);
      setConsoleReader(null);
      resetConsolePreferencesForTest();
    });

    it('reads the plan again instead of reporting lost access', async () => {
      const view = await mount();
      const finish = withdraw();
      await view.updateComplete;
      expect(view.shadowRoot!.querySelector('plan-rows')).to.be.null;
      expect(view.shadowRoot!.textContent).not.to.contain('access changed');
      finish(await accept());
      await waitUntil(() => view.shadowRoot!.querySelector('plan-rows'));
      expect(rows(view).querySelectorAll('[id]').length).to.be.greaterThan(0);
      // The next revision is handled the same way.
      const again = withdraw();
      again(await accept());
      await waitUntil(() => view.shadowRoot!.querySelector('plan-rows'));
    });

    it('says so when the new read is refused', async () => {
      const view = await mount();
      const finish = withdraw();
      status = 403;
      finish(await accept());
      await waitUntil(() =>
        view.shadowRoot!.textContent!.includes('Your access changed.')
      );
      expect(view.shadowRoot!.querySelector('plan-rows')).to.be.null;
    });

    for (const [name, next] of [
      ['no session follows', async () => undefined],
      ['another account follows', () => accept('other')],
    ] as const)
      it(`says so when ${name}`, async () => {
        const view = await mount();
        const finish = withdraw();
        finish(await next());
        await waitUntil(() =>
          view.shadowRoot!.textContent!.includes('Your access changed.')
        );
      });
  });

  it('offers editors Choose outcomes and Stop tracking, members neither', async () => {
    const view = await mount();
    const items = [
      ...view.shadowRoot!.querySelectorAll('.more sl-menu-item'),
    ].map((item) => item.textContent!.trim());
    expect(items).to.deep.equal(['Choose outcomes', 'Stop tracking']);
    body = plan(steps(), { can_edit: false });
    invalidateApiCaches();
    const member = await mount();
    expect(member.shadowRoot!.querySelector('.more')).to.be.null;
  });

  it('warns that handed steps leave the Inbox when one other outcome remains', async () => {
    const rows = steps();
    rows[1].assigned = {
      by: OWNER,
      by_you: true,
      to_you: false,
      at: '2026-12-20T00:00:00Z',
      back: false,
      reason: null,
    } as PlanStep['assigned'];
    body = plan(rows, { outcomes: ['team', 'review'] });
    const view = await mount();
    const stop = view.shadowRoot!.querySelector(
      'outcome-stop'
    ) as HTMLElement & {
      handed: number;
    };
    expect(stop.handed).to.equal(1);
  });

  it('shows the server invitation status when the invitation expires', async () => {
    body!.team!.steps[1].invitation = {
      id: 'invite',
      email: 'invite@example.com',
      status: 'expired',
      expires_at: '2026-01-01T00:00:00Z',
    };
    const view = await mount();
    expect(rows(view).querySelector('.pending')!.textContent).to.include(
      'Invitation expired'
    );
  });

  it('lists six ordered needs with one owner and one button each', async () => {
    const view = await mount();
    const items = [...rows(view).querySelectorAll('.row')];
    expect(
      items.map((row) => row.querySelector('.name')!.textContent!.trim())
    ).to.deep.equal([
      'Bring the team',
      'Onboard agents',
      'First flow, code review',
      'More flows from presets',
      'Controls',
      'Reports',
    ]);
    for (const row of items) {
      expect(row.querySelectorAll('.action sl-button')).to.have.length(1);
      expect(row.querySelector('.owner')!.textContent).to.contain('Jane Doe');
    }
    expect(
      view.shadowRoot!.querySelector('.state')!.textContent!.trim()
    ).to.equal(
      '1 verified · 0 skipped · First flow, code review next · Jane Doe'
    );
    // Done steps show a check; the rest keep their number.
    expect(items[0].querySelector('.mark.done')).to.exist;
    expect(items[1].querySelector('.mark')!.textContent!.trim()).to.equal('2');
  });

  it('labels row actions for their destinations', async () => {
    const planSteps = steps({ review: 'todo', reports: 'needs_you' });
    planSteps[2].href = '/console/flows/review-1';
    body = plan(planSteps);
    const action = (page: RolloutPlan, key: string) => {
      const button = rows(page).querySelector(
        '#' + key + ' .action sl-button'
      )!;
      return [button.textContent!.trim(), button.getAttribute('href')];
    };
    const view = await mount();
    expect(action(view, 'review')).to.deep.equal([
      'Open flow',
      '/console/flows/review-1',
    ]);
    expect(action(view, 'reports')).to.deep.equal([
      'Open report',
      '/console/reports/delivery/run-1',
    ]);

    planSteps[2].href = '/console/flows';
    planSteps[5].href = '/console/reports';
    planSteps[5].state = 'todo';
    invalidateApiCaches();
    const setup = await mount();
    expect(action(setup, 'review')).to.deep.equal([
      'Set up review',
      '/console/flows/new?setup=reviews',
    ]);
    expect(action(setup, 'reports')).to.deep.equal([
      'Schedule',
      '/console/reports',
    ]);
  });

  it('continues at the earliest actionable step, even out of order', () => {
    const rows = steps({ team: 'waiting', agents: 'waiting', review: 'todo' });
    expect(primaryAction(rows)).to.deep.include({
      label: 'Continue',
      key: 'review',
    });
    const waiting = steps(Object.fromEntries(KEYS.map((k) => [k, 'waiting'])));
    expect(primaryAction(waiting).label).to.equal('View evidence');
    const done = steps(Object.fromEntries(KEYS.map((k) => [k, 'done'])));
    expect(primaryAction(done)).to.deep.equal({
      label: 'Open report',
      href: '/console/reports/delivery/run-1',
    });
    const skippedReport = steps({
      ...Object.fromEntries(KEYS.map((k) => [k, 'done'])),
      reports: 'skipped',
    });
    expect(primaryAction(skippedReport).label).to.equal('Go Home');
  });

  it('does not repeat the need as evidence before anything is measured', async () => {
    const rowsBody = steps({ team: 'done' });
    rowsBody[1].state = 'todo';
    rowsBody[1].evidence = 'A Claude organization or the CLI on each machine.';
    body = plan(rowsBody);
    const view = await mount();
    const agents = rows(view).querySelectorAll('.row')[1];
    expect(agents.querySelector('.need')!.textContent).to.contain(
      'A Claude organization'
    );
    expect(agents.querySelector('.evidence')).to.equal(null);
  });

  it('titles the browser tab after the page', async () => {
    await mount();
    expect(document.title.startsWith('Rollout plan')).to.be.true;
  });

  it('shows exactly one primary action', async () => {
    const view = await mount();
    expect(
      view.shadowRoot!.querySelectorAll('sl-button[variant="primary"]')
    ).to.have.length(1);
  });

  it('reserves six line slots without guessed check marks while loading', async () => {
    let release: () => void = () => {};
    (window.fetch as sinon.SinonStub).callsFake(
      () =>
        new Promise<Response>((resolve) => {
          release = () => resolve(json(body));
        })
    );
    const view = await fixture<RolloutPlan>(
      html`<rollout-plan></rollout-plan>`
    );
    expect(view.shadowRoot!.querySelectorAll('.slot')).to.have.length(6);
    expect(view.shadowRoot!.querySelector('.mark.done')).to.equal(null);
    release();
  });

  it('says the check failed and retries', async () => {
    status = 500;
    const view = await mount();
    expect(
      view.shadowRoot!.querySelector('[role="alert"]')!.textContent
    ).to.contain('Could not check the plan.');
    status = 200;
    view
      .shadowRoot!.querySelector<HTMLElement>('[role="alert"] sl-button')!
      .click();
    await waitUntil(() => view.shadowRoot!.querySelector('plan-rows'));
  });

  it('asks for a choice when no plan exists', async () => {
    body = plan([], { team: null, kind: 'none' });
    const view = await mount();
    expect(view.shadowRoot!.querySelector('.note')!.textContent).to.contain(
      'Choose what the team needs first.'
    );
  });

  it('shows a member their own step in full and only the order of the rest', async () => {
    const own: PlanStep = {
      ...steps({ agents: 'waiting' })[1],
      number: 2,
      assigned: {
        by: 'Maya Example',
        by_you: false,
        to_you: true,
        at: '2026-12-14T10:00:00Z',
        back: false,
        reason: null,
      },
      can_hand_back: false,
    };
    body = plan([own], { can_edit: false });
    const view = await mount();
    const items = [...rows(view).querySelectorAll('.row')];
    expect(items).to.have.length(6);
    expect(
      items.map((row) => row.querySelector('.mark')!.textContent!.trim())
    ).to.deep.equal(['1', '2', '3', '4', '5', '6']);
    const quiet = items.filter((row) => row.classList.contains('quiet'));
    expect(quiet).to.have.length(5);
    for (const row of quiet) {
      expect(row.querySelector('.owner')!.textContent).to.equal(
        "Someone else's step"
      );
      expect(row.querySelector('.need, .evidence, sl-button, sl-dropdown')).to
        .be.null;
    }
    expect(items[1].classList.contains('quiet')).to.be.false;
    expect(items[1].querySelector('.owner')!.textContent).to.match(
      /Handed to you by Maya Example on /
    );
    const button = view.shadowRoot!.querySelector(
      'sl-button[variant="primary"]'
    )!;
    expect(button.textContent!.trim()).to.equal('Continue');
    expect(button.getAttribute('href')).to.equal(
      '/console/agents?dialog=onboard'
    );
    expect(rows(view).querySelector('sl-dropdown')).to.equal(null);
    expect(
      view.shadowRoot!.querySelector('.state')!.textContent!.trim()
    ).to.equal('You own 1 of 6 steps · Onboard agents · Waiting');
  });

  it('lets the owner hand a step back with a reason', async () => {
    const own: PlanStep = {
      ...steps({ agents: 'waiting' })[1],
      number: 2,
      assigned: {
        by: 'Maya Example',
        by_you: false,
        to_you: true,
        at: '2026-12-14T10:00:00Z',
        back: false,
        reason: null,
      },
      can_hand_back: true,
    };
    body = plan([own], { can_edit: false });
    patch = () => json(plan([], { can_edit: false }));
    const view = await mount();
    const menu = rows(view).querySelector('#agents sl-menu')!;
    const items = [...menu.querySelectorAll('sl-menu-item')].map((i) =>
      i.getAttribute('value')
    );
    // A member who is not an editor gets Hand back only.
    expect(items).to.deep.equal(['plan-handback']);
    view.shadowRoot!.querySelector('plan-rows')!.dispatchEvent(
      new CustomEvent('plan-handback', {
        detail: own,
        bubbles: true,
        composed: true,
      })
    );
    const host = view.shadowRoot!.querySelector('plan-step-dialogs')!;
    const dialog = host.shadowRoot!.querySelector('plan-handback')!;
    await waitUntil(() => dialog.open);
    const text = dialog.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Handed to you by Maya Example on');
    expect(text).to.contain(
      'Maya Example gets this step back in their Inbox with your reason. Your access stays the same.'
    );
    const send = () =>
      dialog.shadowRoot!.querySelector<HTMLElement & { disabled: boolean }>(
        'sl-button[variant="primary"]'
      )!;
    expect(send().disabled).to.be.true;
    const area = dialog.shadowRoot!.querySelector('textarea')!;
    area.value = '  I am not an admin of our Claude organization.  ';
    area.dispatchEvent(new Event('input'));
    await dialog.updateComplete;
    expect(send().disabled).to.be.false;
    send().click();
    await waitUntil(() => patches.length === 1);
    expect(patches[0]).to.deep.equal({
      key: 'agents',
      change: {
        action: 'hand_back',
        revision: 2,
        reason: 'I am not an admin of our Claude organization.',
      },
    });
    await waitUntil(() => !dialog.open);
  });

  it('says when a step is no longer yours and keeps the reason', async () => {
    const own: PlanStep = {
      ...steps()[1],
      number: 2,
      can_hand_back: true,
    };
    body = plan([own], { can_edit: false });
    patch = () => json({ detail: 'This step is no longer yours.' }, 403);
    const view = await mount();
    const host = view.shadowRoot!.querySelector('plan-step-dialogs')!;
    host.dispatchEvent(new CustomEvent('plan-handback', { detail: own }));
    const dialog = host.shadowRoot!.querySelector('plan-handback')!;
    await waitUntil(() => dialog.open);
    const area = dialog.shadowRoot!.querySelector('textarea')!;
    area.value = 'Not mine';
    area.dispatchEvent(new Event('input'));
    await dialog.updateComplete;
    dialog
      .shadowRoot!.querySelector<HTMLElement>('sl-button[variant="primary"]')!
      .click();
    await waitUntil(() => dialog.shadowRoot!.querySelector('[role="alert"]'));
    expect(
      dialog.shadowRoot!.querySelector('[role="alert"]')!.textContent!.trim()
    ).to.equal('This step is no longer yours.');
    expect(dialog.shadowRoot!.querySelector('textarea')!.value).to.equal(
      'Not mine'
    );
  });

  it('skips with a trimmed reason and shows it in place', async () => {
    const view = await mount();
    const host = view.shadowRoot!.querySelector('plan-step-dialogs')!;
    const presets = body!.team!.steps[3];
    host.dispatchEvent(new CustomEvent('plan-skip', { detail: presets }));
    const dialog = host.shadowRoot!.querySelector('plan-skip')!;
    await waitUntil(() => dialog.open);
    const skipButton = () =>
      dialog.shadowRoot!.querySelector<HTMLElement>(
        'sl-button[variant="primary"]'
      )!;
    skipButton().click();
    await waitUntil(() => dialog.shadowRoot!.querySelector('[role="alert"]'));
    expect(
      dialog.shadowRoot!.querySelector('[role="alert"]')!.textContent
    ).to.contain('Enter a reason.');
    expect(patches).to.have.length(0);
    const text = dialog.shadowRoot!.querySelector('textarea')!;
    text.value = '  Später  ';
    text.dispatchEvent(new Event('input'));
    skipButton().click();
    await waitUntil(() => patches.length === 1);
    expect(patches[0]).to.deep.equal({
      key: 'presets',
      change: { action: 'skip', revision: 4, reason: 'Später' },
    });
  });

  it('keeps the reason and explains a stale revision', async () => {
    patch = () => json({ detail: { message: 'changed', revision: 9 } }, 409);
    const view = await mount();
    const host = view.shadowRoot!.querySelector('plan-step-dialogs')!;
    host.dispatchEvent(
      new CustomEvent('plan-skip', { detail: body!.team!.steps[3] })
    );
    const dialog = host.shadowRoot!.querySelector('plan-skip')!;
    await waitUntil(() => dialog.open);
    const text = dialog.shadowRoot!.querySelector('textarea')!;
    text.value = 'Later';
    text.dispatchEvent(new Event('input'));
    dialog
      .shadowRoot!.querySelector<HTMLElement>('sl-button[variant="primary"]')!
      .click();
    await waitUntil(() => dialog.shadowRoot!.querySelector('[role="alert"]'));
    expect(
      dialog.shadowRoot!.querySelector('[role="alert"]')!.textContent
    ).to.contain('This step changed. Review it again.');
    expect(dialog.shadowRoot!.querySelector('textarea')!.value).to.equal(
      'Later'
    );
  });

  it('restores with a new evidence read', async () => {
    body = plan(steps({ presets: 'skipped' }));
    const view = await mount();
    const host = view.shadowRoot!.querySelector('plan-step-dialogs')!;
    host.dispatchEvent(
      new CustomEvent('plan-restore', { detail: body!.team!.steps[3] })
    );
    await waitUntil(() => patches.length === 1);
    expect(patches[0].change).to.deep.equal({ action: 'restore', revision: 4 });
  });

  it('sets all three controls from one sheet with evidence for each', async () => {
    const view = await mount();
    const host = view.shadowRoot!.querySelector('plan-step-dialogs')!;
    host.dispatchEvent(
      new CustomEvent('plan-controls', { detail: body!.team!.steps[4] })
    );
    await waitUntil(() => host.shadowRoot!.querySelector('sl-drawer[open]'));
    const lines = [...host.shadowRoot!.querySelectorAll('.control')];
    expect(
      lines.map((l) => l.querySelector('.title')!.textContent)
    ).to.deep.equal(['Rules preset', 'Budget', 'Compliance check']);
    expect(
      lines.map((l) => l.querySelector('.evidence')!.textContent!.trim())
    ).to.deep.equal(['In place.', 'Not in place yet.', 'Not in place yet.']);
  });

  it('numbers rows from the server, not from their place in the list', async () => {
    const controls = { ...steps()[4], number: 5 };
    body = plan([controls]);
    const view = await mount();
    expect(rows(view).querySelectorAll('.row')).to.have.length(1);
    expect(
      rows(view).querySelector('#controls .mark')!.textContent!.trim()
    ).to.equal('5');
  });

  it('marks optional rows from the server and offers no Skip on them', async () => {
    const rowsBody = steps().map((s, index) => ({
      ...s,
      number: index + 1,
      optional: !['review', 'controls'].includes(s.key),
    }));
    rowsBody[2].facts = {
      rail: { outcome: 'review', verified: 1, total: 3, next: 'review_flow' },
    };
    body = plan(rowsBody);
    body.team!.progress = { verified: 0, skipped: 0, total: 2 };
    body.team!.next = { key: 'review', owner: OWNER };
    const view = await mount();
    const items = [...rows(view).querySelectorAll('.row')];
    expect(items[0].querySelector('.optional')!.textContent).to.equal(
      'Optional'
    );
    expect(items[2].querySelector('.optional')).to.equal(null);
    expect(items[2].querySelector('.evidence')!.textContent).to.contain(
      'Review every pull request · 1 of 3 steps complete · Choose repository and reviewer next.'
    );
    const button = items[2].querySelector('.action sl-button')!;
    expect(button.textContent!.trim()).to.equal('Continue');
    expect(button.getAttribute('href')).to.equal('/console?outcome=review');
    expect(
      view.shadowRoot!.querySelector('.state')!.textContent!.trim()
    ).to.equal(
      '0 of 2 verified · 0 skipped · First flow, code review next · Jane Doe'
    );
    const menu = items[0].querySelector('sl-menu')!;
    expect(menu.querySelector('[value="plan-skip"]')).to.equal(null);
    expect(menu.querySelector('[value="plan-handoff"]')).to.exist;
    // The primary never points at an optional row.
    expect(primaryAction(body.team!.steps).key).to.equal('review');
  });

  it('names how each owner got the step, and when nobody holds it', async () => {
    const rowsBody = steps();
    rowsBody[1] = {
      ...rowsBody[1],
      owner: null,
      owner_left: true,
      assigned: {
        by: 'Jane Doe',
        by_you: true,
        to_you: false,
        at: '2026-12-01T10:00:00Z',
        back: false,
        reason: null,
      },
    };
    rowsBody[2] = {
      ...rowsBody[2],
      owner: null,
      unowned: true,
    };
    rowsBody[3] = {
      ...rowsBody[3],
      assigned: {
        by: 'Test User',
        by_you: true,
        to_you: false,
        at: '2026-12-01T10:00:00Z',
        back: false,
        reason: null,
      },
    };
    rowsBody[4] = {
      ...rowsBody[4],
      assigned: {
        by: 'Sam Lee',
        by_you: false,
        to_you: false,
        at: '2026-12-02T10:00:00Z',
        back: true,
        reason: 'Not my area.',
      },
    };
    body = plan(rowsBody);
    const view = await mount();
    const owners = [...rows(view).querySelectorAll('.owner')].map((o) =>
      o.textContent!.replace(/\s+/g, ' ').trim()
    );
    expect(owners[1]).to.equal('Owner left');
    expect(owners[2]).to.equal('No owner');
    expect(owners[3]).to.match(/^Jane Doe Handed over by you on /);
    expect(owners[4]).to.equal(
      'Jane Doe Handed back by Sam Lee: "Not my area."'
    );
  });

  it('returns focus to the row menu when the hand-off receipt is done', async () => {
    (window.fetch as sinon.SinonStub).callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (init?.method === 'PATCH') return json(body);
      if (url.pathname.endsWith('/console/plan')) return json(body);
      return json({
        people: [
          {
            id: 'u-9',
            name: 'Priya Example',
            email: 'p@example.com',
            eligible: true,
          },
        ],
        next_offset: null,
      });
    });
    const view = await mount();
    const planRows = view.shadowRoot!.querySelector('plan-rows')!;
    planRows.dispatchEvent(
      new CustomEvent('plan-handoff', {
        detail: body!.team!.steps[1],
        bubbles: true,
        composed: true,
      })
    );
    const host = view.shadowRoot!.querySelector('plan-step-dialogs')!;
    const handoff = host.shadowRoot!.querySelector('plan-handoff')!;
    await waitUntil(() =>
      handoff.shadowRoot!.querySelector('li[role="option"]')
    );
    handoff
      .shadowRoot!.querySelector<HTMLElement>('li[role="option"]')!
      .click();
    await handoff.updateComplete;
    handoff
      .shadowRoot!.querySelector<HTMLElement>('sl-button[variant="primary"]')!
      .click();
    await waitUntil(() => handoff.shadowRoot!.querySelector('.receipt'));
    handoff
      .shadowRoot!.querySelector<HTMLElement>(
        '.receipt ~ sl-button[variant="primary"]'
      )!
      .click();
    const menu = rows(view).querySelector('#agents .menu sl-icon-button');
    await waitUntil(
      () => rows(view).activeElement === menu,
      'focus back on the row menu'
    );
  });
});
