import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from './utils/console-preferences';
import { expect, waitUntil } from '@open-wc/testing';
import { Router, type RouterLocation, type RouterCommands } from './router';
import { withWeeklyReportRoutes } from './weekly-report-routes';
import sinon from 'sinon';
import {
  capabilityRoutesFor,
  capabilityRouteLoaders,
  withLazyRoutes,
} from './lazy-routes';

describe('lazy route modules', () => {
  let outlet: HTMLElement;
  let router: Router;

  beforeEach(() => {
    outlet = document.createElement('div');
    document.body.append(outlet);
    router = new Router(outlet);
  });

  afterEach(() => {
    router.unsubscribe();
    outlet.remove();
  });

  it('offers the support address only where support is on', () => {
    const paths = (caps: string[]) =>
      capabilityRoutesFor(new Set(caps))
        .filter((route) => route.component === 'support-view')
        .map((route) => route.path);
    expect(paths([])).to.eql([]);
    expect(paths(['cloud_support'])).to.include.members([
      'support',
      'settings/support',
    ]);
    expect(capabilityRouteLoaders['support-view']).to.be.a('function');
    const routes = capabilityRoutesFor(new Set(['cloud_support']));
    try {
      for (const modern of [false, true]) {
        setNewConsoleForTest(modern);
        for (const route of routes.filter(
          (r) => r.component === 'support-view'
        ))
          expect(route.matchesSearch!(new URLSearchParams())).to.equal(modern);
        expect(
          routes.find((r) => r.component === 'support-conversation-view')!
            .matchesSearch
        ).to.equal(undefined);
      }
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('registers governance list and detail lazily only with the plugin', () => {
    expect(
      capabilityRoutesFor(new Set()).some(
        (route) => route.component === 'governance-view'
      )
    ).to.equal(false);
    const routes = capabilityRoutesFor(new Set(['governance_review']));
    expect(routes.map((route) => route.path)).to.eql([
      'governance/findings/:findingId',
      'governance',
      // The same pages at their paths in the new navigation.
      'reports/weekly-review/findings/:findingId',
      'reports/weekly-review',
    ]);
    for (const route of routes)
      expect(route.load).to.equal(capabilityRouteLoaders['governance-view']);
  });

  it('runs report-route guards before loading the report or ordinary view', async () => {
    const load = sinon.spy(async () => undefined);
    const guard = sinon.spy(
      (_context: RouterLocation, commands: RouterCommands) =>
        commands.redirect('/login')
    );
    await router.setRoutes(
      withWeeklyReportRoutes([
        { path: '/guarded', component: 'cost-view', action: guard, load },
        { path: '/login', component: 'report-test-login' },
      ]),
      true
    );
    await router.render('/guarded?kind=cache');
    expect(guard.calledOnce).to.equal(true);
    expect(load.called).to.equal(false);
    expect(outlet.querySelector('weekly-report-list')).to.equal(null);
    expect(outlet.querySelector('report-test-login')).to.exist;
  });

  it('keeps Inbox kind filters on the Inbox and report links on reports', async () => {
    customElements.get('report-test-inbox') ??
      customElements.define('report-test-inbox', class extends HTMLElement {});
    await router.setRoutes(
      withWeeklyReportRoutes([
        { path: '/console/inbox', component: 'attention-view' },
        { path: '/console/attention', component: 'attention-view' },
      ]),
      true
    );
    await router.render('/console/inbox?kind=failures');
    expect(outlet.querySelector('weekly-report-list')).to.equal(null);
    await router.render(
      '/console/inbox?kind=failures&account_id=a&start_date=2026-01-01'
    );
    expect(outlet.querySelector('weekly-report-list')).to.exist;
    await router.render('/console/attention?kind=failures');
    expect(outlet.querySelector('weekly-report-list')).to.exist;
  });

  it('loads only matching routes and waits for registration before rendering', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    const load = sinon.spy(async () => {
      await pending;
      customElements.define('lazy-test-child', class extends HTMLElement {});
    });
    const unused = sinon.spy(async () => undefined);
    await router.setRoutes(
      withLazyRoutes(
        [
          {
            path: '/parent',
            component: 'lazy-test-parent',
            children: [{ path: '/child', component: 'lazy-test-child' }],
          },
          { path: '/unused', component: 'lazy-test-unused' },
        ],
        { 'lazy-test-child': load, 'lazy-test-unused': unused }
      ),
      true
    );
    expect(load.called).to.equal(false);
    const rendering = router.render('/parent/child');
    await waitUntil(() => load.called);
    expect(outlet.querySelector('lazy-test-child')).to.equal(null);
    release();
    await rendering;
    const child = outlet.querySelector('lazy-test-parent > lazy-test-child');
    expect(child).to.be.instanceOf(customElements.get('lazy-test-child')!);
    expect(unused.called).to.equal(false);
  });

  it('preserves guards and redirects before downloading a protected view', async () => {
    const load = sinon.spy(async () => undefined);
    const guard = sinon.spy(function (
      this: { path: string },
      _context,
      commands
    ) {
      expect(this.path).to.equal('/protected');
      return commands.redirect('/login');
    });
    await router.setRoutes(
      withLazyRoutes(
        [
          {
            path: '/protected',
            component: 'lazy-test-protected',
            action: guard,
          },
          { path: '/login', component: 'lazy-test-login' },
        ],
        { 'lazy-test-protected': load }
      ),
      true
    );
    await router.render('/protected');
    expect(outlet.querySelector('lazy-test-login')).to.exist;
    expect(guard.calledOnce).to.equal(true);
    expect(load.called).to.equal(false);
  });

  it('can retry a failed chunk instead of caching a rejected promise', async () => {
    const load = sinon.stub();
    load.onFirstCall().rejects(new Error('chunk unavailable'));
    load.onSecondCall().resolves();
    await router.setRoutes(
      withLazyRoutes([{ path: '/retry', component: 'lazy-test-retry' }], {
        'lazy-test-retry': load,
      }),
      true
    );
    let failure: unknown;
    try {
      await router.render('/retry');
    } catch (error) {
      failure = error;
    }
    expect(failure).to.be.instanceOf(Error);
    expect(outlet.querySelector('lazy-test-retry')).to.equal(null);
    await router.render('/retry');
    expect(outlet.querySelector('lazy-test-retry')).to.exist;
    expect(load.calledTwice).to.equal(true);
  });

  it('does not replace a newer navigation when an old chunk finishes', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    const load = sinon.spy(() => pending);
    await router.setRoutes(
      withLazyRoutes(
        [
          { path: '/slow', component: 'lazy-test-slow' },
          { path: '/fast', component: 'lazy-test-fast' },
        ],
        { 'lazy-test-slow': load }
      ),
      true
    );
    const oldNavigation = router.render('/slow');
    await waitUntil(() => load.called);
    await router.render('/fast');
    release();
    await oldNavigation;
    expect(outlet.querySelector('lazy-test-fast')).to.exist;
    expect(outlet.querySelector('lazy-test-slow')).to.equal(null);
  });
});
