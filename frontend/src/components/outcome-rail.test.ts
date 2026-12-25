import { expect, fixture, html } from '@open-wc/testing';
import type { OutcomeRail, PlanStep } from '../console-plan-api';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { nextStep } from '../utils/plan-catalogue';
import type { OutcomeRailView } from './outcome-rail';
import './outcome-rail';

function step(
  key: string,
  state: PlanStep['state'],
  href: string | null = null
): PlanStep {
  return { key, state, evidence: `Evidence ${key}`, href, facts: {} };
}

function rail(steps: PlanStep[]): OutcomeRail {
  return {
    outcome: 'approve',
    steps,
    progress: {
      verified: steps.filter((s) => s.state === 'done').length,
      skipped: 0,
      total: steps.length,
    },
  };
}

describe('Your plan rail', () => {
  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.clear();
  });

  const mount = (value: OutcomeRail) =>
    fixture<OutcomeRailView>(
      html`<outcome-rail .rail=${value} scope="s-1"></outcome-rail>`
    );

  it('offers no choice of server before one exists', async () => {
    const target = { key: 'server_id', label: 'Server', revision: 'r' };
    const todo = [
      step('server', 'todo', '/console/tools?add_server=1'),
      step('rule', 'todo'),
      step('decision', 'waiting'),
    ];
    const empty = await mount({ ...rail(todo), target } as OutcomeRail);
    expect(empty.shadowRoot!.querySelector('plan-target')).to.equal(null);
    todo[0] = step('server', 'done', '/console/tools');
    const some = await mount({ ...rail(todo), target } as OutcomeRail);
    expect(some.shadowRoot!.querySelector('plan-target')).to.exist;
  });

  it('lists each ordered need with Continue beside the first actionable step', async () => {
    const view = await mount(
      rail([
        step('server', 'done', '/console/tools'),
        step('rule', 'todo'),
        step('connect', 'todo'),
        step('decision', 'waiting'),
      ])
    );
    const rows = [...view.shadowRoot!.querySelectorAll('.step')];
    expect(
      rows.map((r) =>
        r.querySelector(':scope > div > div:first-child')!.textContent!.trim()
      )
    ).to.deep.equal([
      'Connect a server',
      'Write a rule',
      'Connect an agent',
      'First held call',
    ]);
    const continues = [...view.shadowRoot!.querySelectorAll('a')].filter(
      (a) => a.textContent === 'Continue'
    );
    expect(continues).to.have.length(1);
    expect(rows[1].contains(continues[0])).to.be.true;
    expect(
      view.shadowRoot!.querySelector('.count')!.textContent!.trim()
    ).to.equal('1 of 4 steps complete');
    expect(
      view.shadowRoot!.querySelector('sl-button[variant="primary"]')
    ).to.equal(null);
  });

  it('opens a step from its title, and never an empty list', async () => {
    const write = '/console/rules?dialog=write&plan=approve';
    const view = await mount(
      rail([
        step('server', 'todo', '/console/tools?add_server=1&plan=approve'),
        step('rule', 'todo', write),
        step('connect', 'todo', '/console/agents/connections?dialog=connect'),
        step('decision', 'todo', '/console/inbox/approvals'),
      ])
    );
    const titles = [...view.shadowRoot!.querySelectorAll('.title')];
    expect(
      titles.map((t) => t.querySelector('a')?.getAttribute('href') ?? '')
    ).to.deep.equal([
      '/console/tools?add_server=1&plan=approve',
      write,
      '/console/agents/connections?dialog=connect',
      '',
    ]);
  });

  it('stays collapsed when the open plan is read again', async () => {
    const value = rail([step('server', 'todo', '/console/tools')]);
    const view = await mount(value);
    view.resume = true;
    await view.updateComplete;
    view.shadowRoot!.querySelector<HTMLElement>('button.link')!.click();
    await view.updateComplete;
    view.rail = { ...value };
    await view.updateComplete;
    expect(
      view
        .shadowRoot!.querySelector('button.link')!
        .getAttribute('aria-expanded')
    ).to.equal('false');
  });

  it('marks a finished step done and names the chosen server', async () => {
    const view = await mount({
      ...rail([step('server', 'done', '/console/tools'), step('rule', 'todo')]),
      target: {
        key: 'server_id',
        label: 'Server',
        revision: 'r',
        id: 's1',
        name: 'Example server',
        only: true,
      },
    });
    const [done, todo] = [...view.shadowRoot!.querySelectorAll('.step')];
    expect(done.querySelector('sl-icon.done')!.getAttribute('label')).to.equal(
      'Done'
    );
    expect(done.querySelector('.evidence')!.textContent).to.contain(
      'Example server'
    );
    expect(todo.querySelector('sl-icon.done')).to.equal(null);
    const picker = view.shadowRoot!.querySelector('plan-target')!;
    await picker.updateComplete;
    expect(picker.shadowRoot!.textContent).to.contain(
      'Server · Example server'
    );
    expect(picker.shadowRoot!.querySelector('.link')).to.equal(null);
  });

  it('marks a completed step without a destination only once', async () => {
    const view = await mount(
      rail([step('server', 'done'), step('rule', 'todo')])
    );
    const row = view.shadowRoot!.querySelector('.step')!;
    expect(row.querySelectorAll('sl-icon.done')).to.have.length(1);
    expect(row.querySelector('.title sl-icon')!.getAttribute('label')).to.equal(
      'Done'
    );
  });

  it('never shows unknown evidence as done', async () => {
    const view = await mount(
      rail([step('server', 'unknown'), step('rule', 'todo')])
    );
    const first = view.shadowRoot!.querySelector('.step .evidence')!;
    expect(first.textContent).to.contain('Cannot tell yet');
    expect(view.shadowRoot!.querySelector('sl-icon.done')).to.equal(null);
  });

  it('remembers collapse and names the next step when closed', async () => {
    const view = await mount(
      rail([
        step('tracker', 'done'),
        step('review_flow', 'todo'),
        step('posted', 'waiting'),
      ])
    );
    view.shadowRoot!.querySelector<HTMLButtonElement>('button.link')!.click();
    await view.updateComplete;
    expect(view.shadowRoot!.querySelector('.summary')!.textContent).to.contain(
      'Choose repository and reviewer next'
    );
    const again = await mount(
      rail([
        step('tracker', 'done'),
        step('review_flow', 'todo'),
        step('posted', 'waiting'),
      ])
    );
    expect(again.shadowRoot!.querySelector('.body')).to.equal(null);
  });

  it('becomes one dismissible line once verified', async () => {
    const done = rail([
      step('server', 'done'),
      step('rule', 'done'),
      step('connect', 'done'),
      step('decision', 'done', '/console/approval/req-1'),
    ]);
    const view = await mount(done);
    expect(view.shadowRoot!.querySelector('.summary')!.textContent).to.equal(
      'Approve risky tool calls is verified.'
    );
    expect(view.shadowRoot!.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/approval/req-1'
    );
    view.shadowRoot!.querySelector<HTMLButtonElement>('button.link')!.click();
    await view.updateComplete;
    expect(view.shadowRoot!.querySelector('section')).to.equal(null);
  });

  it('asks for no choice once everything is done without one', async () => {
    const done = rail([step('server', 'done'), step('rule', 'done')]);
    done.target = { key: 'server_id', label: 'Server', revision: 'r' };
    const view = await mount(done);
    expect(view.shadowRoot!.querySelector('.summary')!.textContent).to.contain(
      'is verified'
    );
    expect(view.shadowRoot!.querySelector('plan-target')).to.equal(null);
  });

  it('lets a ready step open before an earlier waiting one', () => {
    expect(
      nextStep([step('team', 'waiting'), step('agents', 'todo')])!.key
    ).to.equal('agents');
    expect(
      nextStep([
        step('team', 'done'),
        step('agents', 'needs_you'),
        step('x', 'todo'),
      ])!.key
    ).to.equal('agents');
  });
});
