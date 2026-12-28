import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { recoverMissingRoute } from '../components/route-loading';
import { consoleLoadingRenderer } from '../components/console-route-skeleton';
import '../components/preloop-agent-panel';
import { Router, type LoadingSlot } from '../router';
import '../views/authed/attention-view';
import {
  hasUnsavedInput,
  isMissingModule,
  recoverStaleBuild,
  staleBuildSeams,
} from './stale-build';

const MISSING = new TypeError(
  'Failed to fetch dynamically imported module: https://console.example.com/assets/flow-execution-view-old.js'
);
const OLD = '/assets/main-old.js';
const NEW = '/assets/main-new.js';

function served(entry: string): Response {
  return new Response(
    `<html><head><script type="module" crossorigin src="${entry}"></script></head></html>`
  );
}

describe('a page opened before a deploy', () => {
  let reload: sinon.SinonStub;
  let page: sinon.SinonStub;

  beforeEach(() => {
    sessionStorage.removeItem('preloop.stale_build_tried');
    sinon.stub(staleBuildSeams, 'ownEntry').returns(OLD);
    reload = sinon.stub(staleBuildSeams, 'reload');
    page = sinon.stub(window, 'fetch').callsFake(async () => served(NEW));
  });

  afterEach(() => sinon.restore());

  it('knows a missing file from an error inside the module', () => {
    for (const message of [
      MISSING.message,
      'error loading dynamically imported module: /assets/x.js',
      'Importing a module script failed.',
      'Unable to preload CSS for /assets/x.css',
      "'text/html' is not a valid JavaScript MIME type.",
    ])
      expect(isMissingModule(new TypeError(message)), message).to.equal(true);
    expect(isMissingModule(new TypeError('x is not a function'))).to.equal(
      false
    );
  });

  it('opens a fresh document once per served build, never in a loop', async () => {
    expect(await recoverStaleBuild(MISSING)).to.equal('reloading');
    // The tab came back on the old build: another pod or a cache served it.
    expect(await recoverStaleBuild(MISSING)).to.equal('failed');
    expect(reload.callCount).to.equal(1);
    page.callsFake(async () => served('/assets/main-newest.js'));
    expect(await recoverStaleBuild(MISSING)).to.equal('reloading');
    expect(reload.callCount).to.equal(2);
  });

  it('leaves the page alone when the build is the same or cannot be read', async () => {
    page.callsFake(async () => served(OLD));
    expect(await recoverStaleBuild(MISSING)).to.equal('failed');
    page.rejects(new TypeError('Failed to fetch'));
    expect(await recoverStaleBuild(MISSING)).to.equal('failed');
    page.callsFake(async () => new Response('', { status: 503 }));
    expect(await recoverStaleBuild(MISSING)).to.equal('failed');
    expect(await recoverStaleBuild(new Error('x is null'))).to.equal('failed');
    expect(reload.called).to.equal(false);
  });

  it('keeps words that are not sent, on the page or in a closed chat panel', async () => {
    const panel = document.createElement('div') as HTMLDivElement & {
      draft?: string;
    };
    document.body.append(panel);
    const guard = (event: Event): void => event.preventDefault();
    try {
      expect(hasUnsavedInput()).to.equal(false);
      panel.draft = 'Half a question';
      expect(await recoverStaleBuild(MISSING)).to.equal('unsaved');
      panel.draft = ' ';
      const root = panel.attachShadow({ mode: 'open' });
      root.innerHTML = '<textarea></textarea>';
      expect(hasUnsavedInput()).to.equal(false);
      root.querySelector('textarea')!.value = 'Half a reply';
      expect(await recoverStaleBuild(MISSING)).to.equal('unsaved');
      root.innerHTML = '';
      window.addEventListener('beforeunload', guard);
      expect(await recoverStaleBuild(MISSING)).to.equal('unsaved');
      expect(reload.called).to.equal(false);
    } finally {
      window.removeEventListener('beforeunload', guard);
      panel.remove();
    }
  });

  it('keeps the words of the chat panel beside the page that is left', async () => {
    // The shell draws the panel in its shadow root and holds the page as its
    // child. A navigation replaces the page and nothing else.
    const shell = document.createElement('div');
    const root = shell.attachShadow({ mode: 'open' });
    root.innerHTML = '<main><slot></slot></main>';
    const panel = document.createElement(
      'preloop-agent-panel'
    ) as HTMLElementTagNameMap['preloop-agent-panel'];
    root.append(panel);
    const left = document.createElement('textarea');
    left.value = 'The router asked about this page already';
    shell.append(left);
    document.body.append(shell);
    const slot = {
      parent: shell,
      atOutlet: false,
      pathname: '/console/runs/r1',
    } as unknown as LoadingSlot;
    const open = (): void =>
      recoverMissingRoute({
        pending: () => () => undefined,
        failed: () => undefined,
      }).failed(slot, MISSING);
    try {
      expect(hasUnsavedInput(shell)).to.equal(false);
      panel.draft = 'Half a question';
      open();
      await waitUntil(() => shell.querySelector('route-load-error'));
      expect(shell.querySelector('route-load-error')!.unsaved).to.equal(true);
      expect(panel.draft).to.equal('Half a question');
      // Words the panel set aside live in memory only.
      panel.draft = '';
      panel.setAside = [
        { text: 'An earlier question' },
      ] as unknown as typeof panel.setAside;
      expect(hasUnsavedInput(shell)).to.equal(true);
      expect(reload.called).to.equal(false);
      panel.setAside = [];
      open();
      await waitUntil(() => reload.called);
    } finally {
      shell.remove();
    }
  });

  it('takes a followed link to the page it names', async () => {
    const outlet = await fixture<HTMLElement>(html`<main></main>`);
    const router = new Router(outlet);
    const before = location.href;
    const at: string[] = [];
    reload.callsFake(() =>
      at.push(location.pathname + location.search + location.hash)
    );
    router.setLoadingRenderer(
      recoverMissingRoute(
        consoleLoadingRenderer(
          () => ({ heading: 'Run' }),
          () => undefined
        )
      )
    );
    try {
      await router.setRoutes(
        [
          { path: '/console/find', action: () => document.createElement('p') },
          {
            path: '/console/runs/:id',
            component: 'p',
            load: () => Promise.reject(MISSING),
          },
        ],
        true
      );
      await router.render('/console/find', { history: 'push' });
      await router.render('/console/runs/r1?tab=output#end', {
        history: 'push',
      });
      await waitUntil(() => at.length === 1);
      expect(at).to.deep.equal(['/console/runs/r1?tab=output#end']);
      // No error flashes by on the way to the fresh document.
      expect(outlet.querySelector('route-load-error')).to.equal(null);
      expect(outlet.textContent).not.to.contain('could not load');
      // Still the old build afterwards: say so and let the person decide.
      await router.render('/console/runs/r2', { history: 'push' });
      await waitUntil(() =>
        outlet.firstElementChild?.shadowRoot?.textContent?.includes(
          'This page could not load'
        )
      );
      expect(at.length).to.equal(1);
      sessionStorage.removeItem('preloop.stale_build_tried');
      const words = document.createElement('textarea');
      words.value = 'Half a question';
      document.body.append(words);
      await router.render('/console/runs/r3', { history: 'push' });
      await waitUntil(() => outlet.querySelector('route-load-error'));
      words.remove();
      const panel = outlet.querySelector('route-load-error')!;
      await panel.updateComplete;
      expect(panel.shadowRoot!.textContent).to.contain('not sent or');
      expect(location.pathname).to.equal('/console/runs/r3');
      expect(at.length).to.equal(1);
    } finally {
      router.unsubscribe();
      history.replaceState(null, '', before);
    }
  });

  it('does not reload a page the person has already left', async () => {
    let current = true;
    page.callsFake(async () => {
      current = false;
      return served(NEW);
    });
    await recoverStaleBuild(MISSING, undefined, () => current);
    expect(reload.called).to.equal(false);
  });

  it('recovers the Inbox, whose list is a second module', async () => {
    const view = document.createElement(
      'attention-view'
    ) as HTMLElementTagNameMap['attention-view'];
    view.importInbox = () => Promise.reject(MISSING);
    expect(
      await (view as unknown as { loadInbox(): Promise<boolean> }).loadInbox()
    ).to.equal(false);
    expect(reload.callCount).to.equal(1);
  });
});
