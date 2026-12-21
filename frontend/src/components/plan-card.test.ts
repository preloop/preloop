import { expect, fixture, html } from '@open-wc/testing';
import type { PlanStep, TeamPlan } from '../console-plan-api';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import type { PlanCard } from './plan-card';
import './plan-card';

const KEYS = ['team', 'agents', 'review', 'presets', 'controls', 'reports'];

function team(
  states: Partial<Record<string, PlanStep['state']>>,
  optional: string[] = []
): TeamPlan {
  const steps: PlanStep[] = KEYS.map((key, index) => ({
    key,
    number: index + 1,
    optional: optional.includes(key),
    state: states[key] ?? 'done',
    evidence: 'Evidence.',
    href: null,
    facts: {},
    owner: { id: 'u1', name: 'Jane Doe' },
  }));
  const required = steps.filter((s) => !s.optional);
  return {
    steps,
    progress: {
      verified: required.filter((s) => s.state === 'done').length,
      skipped: required.filter((s) => s.state === 'skipped').length,
      total: required.length,
    },
    next: (() => {
      const next = required.find((s) => s.state !== 'done');
      return next ? { key: next.key, owner: next.owner ?? null } : null;
    })(),
    rails: [],
  };
}

describe('Your plan on Home', () => {
  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.clear();
  });
  afterEach(() => localStorage.clear());

  const mount = (plan: TeamPlan) =>
    fixture<PlanCard>(
      html`<plan-card scope="acct" .plan=${plan} editor></plan-card>`
    );

  it('brings the line back when a dismissed plan needs work again', async () => {
    const card = await mount(team({}));
    expect(card.shadowRoot!.textContent).to.contain('Rollout complete.');
    card.shadowRoot!.querySelector<HTMLButtonElement>('button.link')!.click();
    await card.updateComplete;
    expect(card.shadowRoot!.querySelector('section')).to.equal(null);
    // The review flow was paused: a required step is To do again.
    card.plan = team({ review: 'todo' });
    await card.updateComplete;
    expect(card.shadowRoot!.querySelector('.summary')!.textContent).to.contain(
      'First flow, code review next'
    );
    // Completing again shows a new receipt: the dismissal was forgotten.
    card.plan = team({});
    await card.updateComplete;
    expect(card.shadowRoot!.textContent).to.contain('Rollout complete.');
  });

  it('keeps a dismissed receipt away when a read only cannot tell', async () => {
    const card = await mount(team({}));
    card.shadowRoot!.querySelector<HTMLButtonElement>('button.link')!.click();
    await card.updateComplete;
    card.plan = team({ agents: 'unknown' });
    await card.updateComplete;
    expect(card.shadowRoot!.querySelector('section')).to.equal(null);
    card.plan = team({});
    await card.updateComplete;
    expect(card.shadowRoot!.querySelector('section')).to.equal(null);
  });

  it('ignores optional rows for the receipt', async () => {
    const card = await mount(
      team({ team: 'todo' }, ['team', 'agents', 'presets', 'reports'])
    );
    expect(card.shadowRoot!.textContent).to.contain('Rollout complete.');
  });

  it('shows a member their own step and its place on Home', async () => {
    const plan = team({ agents: 'waiting' });
    plan.steps = plan.steps.filter((s) => s.key === 'agents');
    plan.progress = { verified: 0, skipped: 0, total: 1 };
    const card = await fixture<PlanCard>(
      html`<plan-card scope="acct" .plan=${plan}></plan-card>`
    );
    expect(
      card.shadowRoot!.querySelector('.summary')!.textContent!.trim()
    ).to.equal('Onboard agents · Step 2 of 6 · Waiting');
    expect(card.shadowRoot!.querySelector('h2')!.textContent).to.equal(
      'Your plan'
    );
    expect(card.shadowRoot!.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/plan#agents'
    );
    expect(card.shadowRoot!.textContent).not.to.contain('Rollout complete');
  });
});
