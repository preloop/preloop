import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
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

  it('shows a member only their assigned work', async () => {
    body = plan(steps().slice(1, 2), { can_edit: false });
    const view = await mount();
    expect(rows(view).querySelectorAll('.row')).to.have.length(1);
    expect(rows(view).querySelector('sl-dropdown')).to.equal(null);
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
});
