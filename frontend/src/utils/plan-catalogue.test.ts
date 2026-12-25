import { expect } from '@open-wc/testing';
import { CONSOLE_ROUTE_ALIASES } from '../console-route-aliases.js';
import { stepAction, type PlanStep } from './plan-catalogue.js';

const step = (key: string, state: string, href: string | null): PlanStep =>
  ({ key, state, href, evidence: '', facts: {} }) as unknown as PlanStep;

describe('plan step buttons', () => {
  // The links the server sends for a step nobody started.
  for (const [key, sent, starts] of [
    ['agents', '/console/agents', '/console/agents?dialog=onboard'],
    ['discover', '/console/devices', '/console/agents?dialog=onboard'],
    ['presets', '/console/flows', '/console/flows/new'],
    ['review', '/console/flows', '/console/flows/new?setup=reviews'],
    ['review_flow', '/console/flows', '/console/flows/new?setup=reviews'],
  ])
    it(`starts "${key}" where the work begins, not on the list`, () => {
      expect(stepAction(step(key, 'todo', sent)).href).to.equal(starts);
      expect(stepAction(step(key, 'todo', null)).href).to.equal(starts);
    });

  it('schedules a report on a page that exists', () => {
    const path = stepAction(step('reports', 'todo', null)).href;
    expect(
      CONSOLE_ROUTE_ALIASES.map((route) => '/console/' + route.path)
    ).to.include(path);
  });

  it('keeps the list once the step is done and a paused flow of its own', () => {
    expect(stepAction(step('presets', 'done', '/console/flows'))).to.deep.equal(
      { label: 'Flows', href: '/console/flows' }
    );
    expect(
      stepAction(step('presets', 'waiting', '/console/flows')).href
    ).to.equal('/console/flows');
    expect(
      stepAction(step('review_flow', 'todo', '/console/flows/flow-1')).href
    ).to.equal('/console/flows/flow-1');
  });
});
