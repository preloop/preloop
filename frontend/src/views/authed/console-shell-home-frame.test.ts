import { expect } from '@open-wc/testing';
import sinon from 'sinon';

import { router } from '../../router';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import './console-shell';

// Switch an already mounted frame after the membership is known.
describe('console-shell frame flip on Home', () => {
  let render: sinon.SinonStub;
  const start = window.location.href;

  beforeEach(() => {
    resetConsolePreferencesForTest();
    render = sinon.stub(router, 'render').resolves();
  });
  afterEach(() => {
    render.restore();
    resetConsolePreferencesForTest();
    window.history.replaceState(null, '', start);
  });

  function shell(path: string, child: string) {
    window.history.replaceState(null, '', path);
    const element = document.createElement('console-shell') as any;
    element._permissionsLoaded = true;
    element._newFrame = false;
    element._currentPath = path;
    element.appendChild(document.createElement(child));
    return element;
  }

  it('re-renders /console when the dashboard mounted first', () => {
    const element = shell('/console', 'dashboard-view');
    setNewConsoleForTest(true);
    element._handlePreferencesChanged();
    expect(render.calledOnce).to.equal(true);
    expect(render.firstCall.args[0]).to.equal('/console');
  });

  it('re-renders a frame-only page that was not found', () => {
    const element = shell('/console/plan', 'not-found-view');
    setNewConsoleForTest(true);
    element._handlePreferencesChanged();
    expect(render.calledOnce).to.equal(true);
  });

  for (const [path, tag] of [
    ['map', 'home-map'],
    ['delivery', 'delivery-definition-view'],
    ['sessions/sample', 'session-case-view'],
    ['start', 'start-view'],
    ['plan', 'rollout-plan'],
    ['people/roles', 'roles-view'],
    ['approvals', 'inbox-view'],
  ]) {
    it(
      'hands ' + path + ' to the classic route guard with the original filters',
      () => {
        const href = '/console/' + path + '?via=guide#step';
        const element = shell(href, tag);
        element._newFrame = true;
        setNewConsoleForTest(false);
        element._handlePreferencesChanged();
        expect(render.calledOnceWith(href, { history: 'replace' })).to.equal(
          true
        );
      }
    );
  }

  it('replaces a failed Briefing with Classic Overview', () => {
    const element = shell('/console', 'console-route-skeleton');
    element._newFrame = true;
    setNewConsoleForTest(false);
    element._handlePreferencesChanged();
    expect(render.calledOnceWith('/console', { history: 'replace' })).to.be
      .true;
  });

  it('keeps an ordinary page mounted', () => {
    const element = shell('/console/flows', 'flows-view');
    setNewConsoleForTest(true);
    element._handlePreferencesChanged();
    expect(render.called).to.equal(false);
  });

  it('keeps fixed dialogs at the viewport during page and query navigation', () => {
    const element = shell('/console', 'agents-view');
    element._newFrame = true;
    const animate = sinon.spy(element.firstElementChild, 'animate');
    element._currentSearch = '?dialog=onboard';
    element.outletTransitionHook('/console/agents');
    element._scrolledPath = '/console/agents';
    element._currentSearch = '?dialog=onboard&source=cli';
    element.outletTransitionHook('/console/agents');
    element._currentSearch = '';
    element.outletTransitionHook('/console/agents');
    expect(animate.callCount).to.equal(0);
  });

  it('leaves the heading visible when the page animates its own contents', () => {
    const element = shell('/console/flows/new', 'flow-view');
    element._newFrame = true;
    const page = element.firstElementChild;
    const animate = sinon.spy(page, 'animate');
    Object.defineProperty(page, 'handlesConsoleEntry', { value: true });
    element.outletTransitionHook('/console/flows/new');
    expect(animate.called).to.equal(false);
  });
});
