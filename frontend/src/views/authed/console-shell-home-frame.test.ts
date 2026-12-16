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
    ['start', 'start-view'],
    ['plan', 'rollout-plan'],
  ]) {
    it('returns to classic Home when leaving ' + path, () => {
      const element = shell('/console/' + path, tag);
      element._newFrame = true;
      setNewConsoleForTest(false);
      element._handlePreferencesChanged();
      expect(
        render.calledOnceWith('/console', { history: 'replace' })
      ).to.equal(true);
    });
  }

  it('keeps an ordinary page mounted', () => {
    const element = shell('/console/flows', 'flows-view');
    setNewConsoleForTest(true);
    element._handlePreferencesChanged();
    expect(render.called).to.equal(false);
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
