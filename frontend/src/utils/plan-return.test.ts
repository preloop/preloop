import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { PLAN_CHANGED_EVENT } from '../console-plan-api';
import {
  backToPlan,
  forgetPlanReturn,
  keepPlanReturn,
  planParam,
  planStepLink,
  rereadPlan,
  withPlan,
} from './plan-return';

describe('Return to the plan', () => {
  const start = location.href;
  afterEach(() => {
    forgetPlanReturn();
    history.replaceState(null, '', start);
  });
  const at = (path: string) => history.replaceState(null, '', path);

  it('goes back to the outcome that opened the dialog and rereads the plan', () => {
    at('/console/tools?add_server=1&plan=approve');
    let reread = 0;
    const count = () => reread++;
    window.addEventListener(PLAN_CHANGED_EVENT, count);
    expect(backToPlan()).to.be.true;
    window.removeEventListener(PLAN_CHANGED_EVENT, count);
    expect(location.pathname + location.search).to.equal(
      '/console?outcome=approve'
    );
    expect(reread).to.equal(1);
  });

  it('leaves a dialog opened anywhere else where it is', () => {
    at('/console/tools?add_server=1');
    expect(backToPlan()).to.be.false;
    expect(location.pathname).to.equal('/console/tools');
  });

  it('ignores a name that is not an outcome', () => {
    at('/console/tools?plan=https://example.com');
    expect(planParam()).to.equal('');
    expect(backToPlan()).to.be.false;
  });

  it('survives a provider sign-in, once, and only when asked', () => {
    at('/console/tools?add_server=1&plan=approve');
    keepPlanReturn();
    at('/console/tools');
    expect(backToPlan()).to.be.false;
    expect(backToPlan(true)).to.be.true;
    at('/console/tools');
    expect(backToPlan(true)).to.be.false;
  });

  it('offers the next step of the same plan only while it is to do', async () => {
    localStorage.setItem('accessToken', 'token');
    const steps = [
      { key: 'rule', state: 'done', href: '/console/rules' },
      { key: 'connect', state: 'todo', href: '/next?plan=approve' },
    ];
    const fetched = sinon
      .stub(window, 'fetch')
      .callsFake(async () =>
        Response.json({ rails: [{ outcome: 'approve', steps }] })
      );
    const cache = new ConsoleReadCache({
      account: 'account',
      person: 'person',
      effectivePerson: 'person',
      scope: 'account',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: [], cache });
    try {
      at('/console/rules');
      expect(await rereadPlan()).to.equal(undefined);
      expect(fetched.called).to.equal(false);
      at('/console/rules?plan=approve');
      const plan = await rereadPlan();
      expect(planStepLink(plan, 'connect')).to.equal('/next?plan=approve');
      expect(planStepLink(plan, 'rule')).to.equal('');
      at('/console/rules?plan=review');
      expect(planStepLink(plan, 'connect')).to.equal('');
    } finally {
      setConsoleSession(null);
      localStorage.removeItem('accessToken');
      fetched.restore();
    }
  });

  it('carries the plan to the next step', () => {
    at('/console/tools?plan=approve');
    expect(withPlan('/console/rules?dialog=write')).to.equal(
      '/console/rules?dialog=write&plan=approve'
    );
    at('/console/tools');
    expect(withPlan('/console/rules')).to.equal('/console/rules');
  });
});
