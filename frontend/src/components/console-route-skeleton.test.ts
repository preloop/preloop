import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys } from '@web/test-runner-commands';
import { consoleRouteLoadingRenderer } from '../console-loading';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { extensionsRoute } from '../views/authed/agent-routes';
import { flowsRoute } from '../views/authed/flows-route';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { resetInputModalityForTests } from '../utils/input-modality';
import { Router } from '../router';
import {
  consoleLoadingRenderer,
  ConsoleRouteSkeleton,
} from './console-route-skeleton';

const deferred = (): { load: () => Promise<void>; resolve: () => void } => {
  let resolve!: () => void;
  const promise = new Promise<void>((r) => {
    resolve = r;
  });
  return { load: () => promise, resolve };
};

describe('ConsoleRouteSkeleton', () => {
  it('uses the singular for one flow and preserves filtered and grouped counts', async () => {
    const flows = flowsRoute({ permissions: ['view_flows'] });
    const el = await fixture<ConsoleRouteSkeleton>(
      html`<console-route-skeleton></console-route-skeleton>`
    );
    for (const [shape, matched, total, busy, label] of [
      [flows, 0, 0, true, ''],
      [flows, 0, 0, false, '0 flows'],
      [flows, 1, 1, false, '1 flow'],
      [flows, 2, 2, false, '2 flows'],
      [flows, 1, 2, false, '1 of 2'],
      [flows, 0, 1, false, '0 of 1'],
      [flows, 1, 1, true, '1 flow'],
      [extensionsRoute, 1, 1, false, '1 of 1 definitions'],
      [extensionsRoute, 1, 2, false, '1 of 2 definitions'],
    ] as const) {
      el.shape = shape;
      el.count = { matched, total };
      el.busy = busy;
      await el.updateComplete;
      const count = el.shadowRoot!.querySelector('[data-skeleton-count]')!;
      expect(count.textContent?.trim()).to.equal(label);
    }
  });

  it('moves focus to the title on a full load without drawing a ring', async () => {
    const element = await fixture<ConsoleRouteSkeleton>(
      html`<console-route-skeleton
        .shape=${{ heading: 'Flows', state: 'Choose what runs and when.' }}
      ></console-route-skeleton>`
    );
    // After a key press Chrome treats script focus as focus-visible, which
    // is when the ring appeared on a full load.
    await sendKeys({ press: 'Shift' });
    element.focusHeading();
    const heading = element.shadowRoot!.querySelector('h1')!;
    expect(element.shadowRoot!.activeElement).to.equal(heading);
    expect(getComputedStyle(heading).outlineStyle).to.equal('none');
  });

  it('focuses a cold or pointer title quietly and shows keyboard focus', async () => {
    await loadShoelaceTokens();
    resetInputModalityForTests();
    try {
      const el = await fixture<ConsoleRouteSkeleton>(
        html`<console-route-skeleton
          .shape=${{ heading: 'Runs' }}
        ></console-route-skeleton>`
      );
      const title = el.shadowRoot!.querySelector('h1')!;
      for (const input of ['cold', 'keyboard', 'pointer']) {
        if (input === 'keyboard')
          document.dispatchEvent(
            new KeyboardEvent('keydown', { key: 'Enter' })
          );
        if (input === 'pointer')
          document.dispatchEvent(new PointerEvent('pointerdown'));
        el.focusHeading();
        expect(el.shadowRoot!.activeElement).to.equal(title);
        expect(getComputedStyle(title).outlineStyle, input).to.equal(
          input === 'keyboard' ? 'solid' : 'none'
        );
        title.blur();
      }
    } finally {
      resetInputModalityForTests();
    }
  });

  it('publishes the busy geometry immediately, survives two interrupted imports and retries the rejected chunk', async () => {
    const outlet = await fixture<HTMLElement>(html`<div></div>`);
    const router = new Router(outlet);
    const old = location.href;
    const shape = {
      heading: 'Runs',
      state: 'Failures grouped by cause.',
      tabs: [{ label: 'Runs', href: '/runs' }],
      filters: ['All runs'],
      columns: [{ label: 'Cause' }, { label: 'State' }, { label: 'Runs' }],
    };
    const a = deferred(),
      b = deferred(),
      c = deferred();
    const load = sinon
      .stub()
      .onFirstCall()
      .callsFake(async () => {
        await c.load();
        throw new Error('Failed import');
      })
      .resolves();
    try {
      router.setLoadingRenderer(
        consoleLoadingRenderer(
          () => shape,
          () => void router.render('/runs')
        )
      );
      await router.setRoutes(
        [
          { path: '/a', component: 'first-page', load: a.load },
          { path: '/b', component: 'second-page', load: b.load },
          { path: '/runs', component: 'runs-page', load },
        ],
        true
      );
      const first = router.render('/a');
      await nextFrame();
      const second = router.render('/b');
      await nextFrame();
      const third = router.render('/runs');
      await nextFrame();
      const pending = outlet.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      )!;
      expect(pending).to.be.instanceOf(ConsoleRouteSkeleton);
      const root = pending.shadowRoot!;
      expect(root.querySelector('h1')!.textContent).to.equal('Runs');
      expect(root.querySelector('nav')!.textContent).to.include('Runs');
      const link = root.querySelector('nav a')!;
      link.dispatchEvent(
        new PointerEvent('pointerdown', { pointerType: 'touch' })
      );
      expect(link.classList.contains('pending')).to.be.true;
      link.dispatchEvent(new PointerEvent('pointercancel'));
      expect(link.classList.contains('pending')).to.be.false;
      expect(root.querySelector('.count')!.textContent?.trim()).to.equal('');
      expect(root.querySelector('section')!.getAttribute('aria-busy')).to.equal(
        'true'
      );
      const stroke = root
        .querySelector('console-windowed-list')!
        .shadowRoot!.querySelector('.stroke')!;
      expect(getComputedStyle(stroke).animationName).to.equal('none');
      expect(stroke.closest('tr')!.getAttribute('aria-hidden')).to.equal(
        'true'
      );
      b.resolve();
      a.resolve();
      await Promise.all([first, second]);
      expect(outlet.firstElementChild).to.equal(pending);
      c.resolve();
      await third;
      await nextFrame();
      outlet
        .querySelector('console-route-skeleton')!
        .shadowRoot!.querySelector('button')!
        .click();
      await waitUntil(() => !!outlet.querySelector('runs-page'));
      expect(load.calledTwice).to.be.true;
      expect(outlet.childElementCount).to.equal(1);
    } finally {
      router.unsubscribe();
      history.replaceState(null, '', old);
    }
  });
});

describe('delayed Tools and Flow modules', () => {
  let parent: HTMLElement;
  let cache: ConsoleReadCache;
  const old = location.href;

  beforeEach(async () => {
    parent = await fixture<HTMLElement>(html`<div></div>`);
    cache = new ConsoleReadCache({
      person: 'member',
      effectivePerson: 'member',
      account: 'account',
      scope: 'team',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    sinon
      .stub(window, 'matchMedia')
      .returns({ matches: true } as MediaQueryList);
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    history.replaceState(null, '', old);
  });

  function pending(address: string): () => void {
    const { pathname, search, hash } = new URL(address, location.origin);
    return consoleRouteLoadingRenderer.pending({
      parent,
      atOutlet: false,
      pathname,
      search,
      hash,
    });
  }

  for (const [address, heading, active, column] of [
    ['/console/people', 'People', 'Members', 'Person'],
    ['/console/people/invitations', 'Pending invitations', 'Members', 'Person'],
    ['/console/people/roles', 'Roles', 'Roles', 'Role'],
    ['/console/rules', 'Rules', 'Rules', 'Rule'],
    ['/console/policies?state=on', 'Rules', 'Rules', 'Rule'],
    ['/console/tools', 'Tools', 'Servers', 'Server'],
    [
      '/console/tools?scope=all&mcp_rule=no_rules',
      'Tools without a rule',
      '',
      'Tool',
    ],
    ['/console/tools?server=one', 'Server', 'Tools', 'Tool'],
    ['/console/tools?scope=all', 'All tools', '', 'Tool'],
    ['/console/tools?server=one&section=rules', 'Server', 'Rules', 'Tool'],
    ['/console/tools/tool-sets', 'Tool sets', 'Tool sets', 'Tool set'],
    ['/console/tools?tab=tool-sets', 'Tool sets', 'Tool sets', 'Tool set'],
    ['/console/tools/native?tab=mcp', 'Native tools', 'Native tools', 'Tool'],
    ['/console/tools?tab=native', 'Native tools', 'Native tools', 'Tool'],
    [
      '/console/inbox/approval-routes',
      'Approval routes',
      'Approval routes',
      'Route',
    ],
    [
      '/console/tools?edit_workflow=example',
      'Approval routes',
      'Approval routes',
      'Route',
    ],
  ]) {
    it('reserves the selected directory at ' + address, async () => {
      const stop = pending(address);
      const el = parent.querySelector('console-route-skeleton')!;
      expect(el).to.exist;
      await nextFrame();
      const root = el.shadowRoot!;
      expect(root.activeElement).to.equal(root.querySelector('h1'));
      expect(root.querySelector('h1')!.textContent!.trim()).to.equal(heading);
      // Tabs name the open list; a page below the list has a breadcrumb.
      if (active)
        expect(
          root
            .querySelector('.page-tabs [aria-current="page"]')!
            .textContent!.trim()
        ).to.equal(active);
      else {
        expect(root.querySelector('.page-tabs')).to.equal(null);
        expect(
          root.querySelector('.page-crumb a')!.textContent!.trim()
        ).to.equal('Tools');
      }
      expect(root.querySelector('[aria-busy=true]')).to.exist;
      expect(
        root.querySelector('[data-skeleton-count]')!.textContent!.trim()
      ).to.equal('');
      const table = root.querySelector('console-windowed-list')!;
      expect(table.columns[0].label).to.equal(column);
      expect(table.shadowRoot!.querySelector('[data-skeleton-row]')).to.exist;
      expect(el.getAnimations({ subtree: true })).to.be.empty;
      stop();
      expect(parent.childElementCount).to.equal(0);
    });
  }

  it('reserves the clear control for a tool search in the destination fragment', async () => {
    const stop = pending('/console/tools#tool=example');
    await nextFrame();
    const bar = parent.firstElementChild!.shadowRoot!.querySelector('.bar')!;
    expect(bar.textContent).to.contain('Clear filters');
    expect(bar.hasAttribute('inert')).to.be.true;
    stop();
  });

  it('holds space for both Tool set actions while access is unknown', async () => {
    const stop = pending('/console/tools/tool-sets');
    await nextFrame();
    const root = parent.firstElementChild!.shadowRoot!;
    const actions = root.querySelector('.set-actions')!;
    expect(actions.hasAttribute('inert')).to.be.true;
    expect(actions.children).to.have.length(2);
    for (const slot of actions.children) {
      expect(getComputedStyle(slot).visibility).to.equal('hidden');
      expect(slot.getBoundingClientRect().width).to.be.greaterThan(0);
    }
    stop();
  });

  it('keeps Connections separate from servers and their tools', async () => {
    const clients = pending('/console/tools?tab=clients');
    await nextFrame();
    expect(
      parent.firstElementChild!.shadowRoot!.querySelector('h1')!.textContent
    ).to.equal('Connections');
    clients();
    const server = pending('/console/tools?connect=one');
    await nextFrame();
    const root = parent.firstElementChild!.shadowRoot!;
    expect(
      root.querySelector('.page-tabs [aria-current=page]')!.textContent
    ).to.equal('Connections');
    expect(root.querySelector('console-windowed-list')).to.equal(null);
    server();
  });

  it('paints the four steps and choice slots before importing New flow', async () => {
    const stop = pending('/console/flows/new?setup=reviews&preset_id=chosen');
    await nextFrame();
    const root = parent.firstElementChild!.shadowRoot!;
    expect(root.querySelector('h1')!.textContent).equal('New flow');
    expect(root.querySelectorAll('.flow-steps li')).length(4);
    expect(root.querySelector('[aria-busy=true]')).to.exist;
    expect(root.querySelector('[data-preset]')).to.exist;
    stop();
  });

  // Compare tag names, not elements: a failing match on a live skeleton
  // element never reaches the reporter and the file times out instead.
  const drawn = (): string | null =>
    parent.firstElementChild?.localName ?? null;

  it('keeps classic, setup, edit and other static routes on their own renderers', () => {
    for (const url of [
      '/console/tools?editor=advanced',
      '/console/flows/new?setup=reviews',
      '/console/flows/runners',
      '/console/flows/example?edit=true',
    ]) {
      const stop = pending(url);
      expect(drawn(), url).to.equal(null);
      stop();
    }
    for (const enabled of [true, false]) {
      setConsoleSession({ enabled, permissions: enabled ? [] : null, cache });
      for (const path of ['/console/tools', '/console/flows/example']) {
        const stop = pending(path);
        expect(drawn(), path).to.equal(null);
        stop();
      }
    }
  });

  it('reserves Connection setup and multi-value Tools bookmarks in the new directory', async () => {
    for (const [url, heading] of [
      ['/console/tools?setup=mcp', 'Connection setup'],
      ['/console/tools?mcp_server=a&mcp_server=b', 'All tools'],
    ]) {
      const stop = pending(url);
      expect(drawn(), url).to.equal('console-route-skeleton');
      const el = parent.firstElementChild as ConsoleRouteSkeleton;
      await el.updateComplete;
      expect(
        el.shadowRoot!.querySelector('h1')!.textContent!.trim(),
        url
      ).to.equal(heading);
      stop();
      expect(drawn(), url).to.equal(null);
    }
  });

  for (const path of ['inbox', 'inbox/approvals']) {
    it(`focuses a pending heading only during an actual reduced-motion ${path} import`, async () => {
      const router = new Router(parent);
      const chunk = deferred();
      const focus = sinon.spy(ConsoleRouteSkeleton.prototype, 'focusHeading');
      try {
        router.setLoadingRenderer(consoleRouteLoadingRenderer);
        await router.setRoutes(
          [
            {
              path: '/console',
              component: 'test-shell',
              children: [
                { path: 'start', component: 'test-start' },
                { path, component: 'test-inbox', load: chunk.load },
              ],
            },
          ],
          true
        );
        const visit = () => router.render('/console/' + path);
        await router.render('/console/start');
        const first = visit();
        await waitUntil(() => focus.calledOnce);
        await router.render('/console/start');
        const second = visit();
        await waitUntil(() => focus.calledTwice);
        chunk.resolve();
        await Promise.all([first, second]);
        await router.render('/console/start');
        await visit();
        expect(parent.querySelector('test-inbox')).to.exist;
        expect(focus.callCount).to.equal(2);
      } finally {
        chunk.resolve();
        router.unsubscribe();
      }
    });
  }

  it('uses the destination through interruptions and retries without losing the tab or fragment', async () => {
    const outlet = parent;
    const router = new Router(outlet);
    const tools = deferred(),
      sets = deferred(),
      flow = deferred();
    const load = sinon
      .stub()
      .onFirstCall()
      .callsFake(async () => {
        await flow.load();
        throw new Error('Rejected module');
      })
      .resolves();
    try {
      router.setLoadingRenderer(consoleRouteLoadingRenderer);
      await router.setRoutes(
        [
          {
            path: '/console',
            component: 'test-shell',
            children: [
              { path: 'start', component: 'test-start' },
              { path: 'tools', component: 'tools-view', load: tools.load },
              {
                path: 'tools/tool-sets',
                component: 'tools-view',
                load: sets.load,
              },
              { path: 'flows/:flowId', component: 'flow-view', load },
            ],
          },
        ],
        true
      );
      await router.render('/console/start');
      parent = outlet.firstElementChild as HTMLElement;
      const first = router.render('/console/tools');
      await nextFrame();
      const previous = parent.firstElementChild;
      expect(previous?.localName).to.equal('console-route-skeleton');
      const second = router.render('/console/tools/tool-sets');
      await nextFrame();
      expect(previous!.isConnected).to.be.false;
      const url = '/console/flows/example?tab=cost#details';
      const last = router.render(url);
      await nextFrame();
      const view = parent.firstElementChild!;
      const root = view.shadowRoot!;
      expect(root.querySelector('h1')!.textContent!.trim()).to.equal('Flow');
      expect(root.activeElement).to.equal(root.querySelector('h1'));
      expect(
        root
          .querySelector('.flow-tabs [aria-current=page]')!
          .textContent!.trim()
      ).to.equal('Cost');
      expect(root.querySelectorAll('.flow-facts .fact-label')).to.have.length(
        7
      );
      expect(root.querySelector('.cases [data-skeleton-row]')).to.exist;
      expect(root.querySelector('.flow-related [data-skeleton-row]')).to.exist;
      sets.resolve();
      tools.resolve();
      await Promise.all([first, second]);
      expect(parent.firstElementChild).to.equal(view);
      flow.resolve();
      await last;
      const go = sinon.spy(Router, 'go');
      parent
        .firstElementChild!.shadowRoot!.querySelector<HTMLButtonElement>(
          '[role=alert] button'
        )!
        .click();
      await waitUntil(() => !!parent.querySelector('flow-view'));
      expect(go.calledOnceWith(url)).to.be.true;
      expect(location.pathname + location.search + location.hash).to.equal(url);
      expect(load.calledTwice).to.be.true;
      expect(parent.childElementCount).to.equal(1);
    } finally {
      router.unsubscribe();
    }
  });

  it('reserves only the facts and actions available to a reader', async () => {
    setConsoleSession({ enabled: true, permissions: ['view_flows'], cache });
    const stop = pending('/console/flows/example?state=failed');
    await nextFrame();
    const root = parent.firstElementChild!.shadowRoot!;
    expect(root.querySelector('.flow-facts')!.textContent).not.to.contain(
      'Metered cost'
    );
    expect(root.querySelector('.flow-actions')!.textContent).to.contain(
      'Open runs'
    );
    expect(root.querySelector('[aria-pressed=true]')!.textContent).to.contain(
      'Failed'
    );
    stop();
  });

  it('clears a pending directory on scope disposal', async () => {
    const stop = pending('/console/tools');
    await nextFrame();
    expect(parent.firstElementChild?.localName).to.equal(
      'console-route-skeleton'
    );
    cache.dispose();
    expect(parent.childElementCount).to.equal(0);
    stop();
  });
});
