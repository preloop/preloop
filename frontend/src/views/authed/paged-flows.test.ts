import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import type { ConsoleWindowedList } from '../../components/console-windowed-list';
import type { ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import type { FlowsView } from './flows-view';
import './flows-view';

const flow = (i: number) => ({
  id: 'flow-' + i,
  name: 'Review ' + i,
  is_enabled: true,
  trigger_event_source: 'webhook',
  execution_stats: { total_execs: i },
  prompt: 'not a list field',
});
function response(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'X-Total-Count': '500', 'Content-Type': 'application/json' },
  });
}
const list = (view: FlowsView): ConsoleWindowedList | null =>
  view.shadowRoot!.querySelector('console-windowed-list');
const shape = (view: FlowsView): ConsoleRouteSkeleton =>
  view.shadowRoot!.querySelector('console-route-skeleton')!;
const mount = (
  cache: ConsoleReadCache,
  permissions: string[] | null = null
): Promise<FlowsView> =>
  fixture<FlowsView>(
    html`<flows-view
      .consoleSession=${{ enabled: true, cache, permissions, transitioned: true }}
    ></flows-view>`
  );

describe('Flows shared list behind the personal switch', () => {
  let cache: ConsoleReadCache;
  let fetchStub: sinon.SinonStub;
  let page: () => Promise<Response>;
  let write: () => Promise<Response>;
  let load: sinon.SinonStub;

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'member',
      scope: 'own',
      account: 'one',
      accessRevision: '1',
    });
    page = async () => response(Array.from({ length: 50 }, (_, i) => flow(i)));
    write = async () => response({ is_enabled: false });
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    load = sinon.stub(consoleRouteLoaders, 'flow-view').resolves();
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (init?.method === 'PUT') return write();
      if (url.searchParams.get('limit') === '0') return response([]);
      if (url.searchParams.get('limit') === '1') return response([flow(0)]);
      return page();
    });
  });
  afterEach(() => {
    sinon.restore();
    cache.dispose();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('opens Pause without selecting a target or sending a write', async () => {
    const view = await mount(cache, ['view_flows', 'edit_flows']);
    await waitUntil(() => !!list(view)?.rows.length);
    const request = new AbortController();
    await view.openConsoleForm({ id: 'flow.pause', signal: request.signal });
    const dialog = view.shadowRoot!.querySelector('sl-dialog')!;
    expect(dialog.open).to.be.true;
    expect(dialog.querySelector('sl-select')!.value).to.equal('');
    expect(
      dialog
        .querySelector('sl-button[variant=primary]')!
        .hasAttribute('disabled')
    ).to.be.true;
    expect(fetchStub.getCalls().some((c) => c.args[1]?.method === 'PUT')).to.be
      .false;
    request.abort();
    await view.updateComplete;
    expect(dialog.isConnected).to.be.false;
  });

  for (const width of [360, 390, 820, 1280, 1440]) {
    it(`reserves the final slots on a delayed read at ${width}px`, async () => {
      await setViewport({ width, height: 800 });
      let finish!: (value: Response) => void;
      page = () =>
        new Promise((resolve) => {
          finish = resolve;
        });
      const view = await mount(cache);
      await nextFrame();
      const root = shape(view).shadowRoot!;
      const placeholders = root.querySelector(
        'console-windowed-list'
      )!.shadowRoot!;
      const box = (element: Element): number[] => {
        const { x, y, width, height } = element.getBoundingClientRect();
        return [x, y, width, height];
      };
      const geometry = (body: ShadowRoot): number[][] => [
        ...['h1', 'nav', '.count'].map((selector) =>
          box(root.querySelector(selector)!)
        ),
        ...['tr.data', 'tr.data:nth-child(2)', 'td.name', 'td.action'].map(
          (selector) => box(body.querySelector(selector)!)
        ),
      ];
      const initial = geometry(placeholders);
      expect(root.querySelector('nav')!.querySelectorAll('a')).to.have.length(
        4
      );
      expect(root.querySelector('.count')!.textContent).to.contain('500');
      expect(root.querySelector('sl-spinner')).to.equal(null);
      expect(list(view)).to.equal(null);
      expect(fetchStub.args.map((args) => args[0])).to.have.members([
        '/api/v1/flows?limit=0',
        '/api/v1/flows/summary?skip=0&limit=50&include_stats=true',
      ]);
      finish(response(Array.from({ length: 50 }, (_, i) => flow(i))));
      await waitUntil(() => !!list(view)?.shadowRoot?.querySelector('tbody a'));
      await nextFrame();
      expect(geometry(list(view)!.shadowRoot!)).to.deep.equal(initial);
      expect(shape(view).busy).to.be.false;
      expect(
        view.shadowRoot!.querySelector('[data-console-status]')?.textContent
      ).to.contain('ready');
      expect(
        JSON.stringify(cache.peek({ resource: 'flows', sort: 'created_at,id' }))
      ).not.to.include('not a list field');
    });
  }

  it('warms only the detail module on focus or hover and makes a paused row pending before restoring a refusal', async () => {
    const view = await mount(cache);
    await waitUntil(() => !!list(view));
    const root = list(view)!.shadowRoot!;
    const link = root.querySelector<HTMLAnchorElement>('.name a')!;
    link.dispatchEvent(new PointerEvent('pointerenter'));
    link.focus();
    await nextFrame();
    expect(load.calledOnce).to.be.true;
    // Module only: no per-row data read.
    expect(fetchStub.args.some((args) => String(args[0]).includes('limit=1')))
      .to.be.false;
    expect(fetchStub.args.some((args) => args[1]?.method === 'PUT')).to.be
      .false;
    let finish!: (value: Response) => void;
    write = () =>
      new Promise((resolve) => {
        finish = resolve;
      });
    root.querySelector<HTMLButtonElement>('.action button')!.click();
    await nextFrame();
    const button = root.querySelector<HTMLButtonElement>('.details button')!;
    button.click();
    button.click();
    await nextFrame();
    expect(root.querySelector('.data')!.textContent).to.include('Pausing');
    expect(button.getAttribute('aria-disabled')).to.equal('true');
    expect(
      fetchStub.args.filter((args) => args[1]?.method === 'PUT')
    ).to.have.length(1);
    finish(response({ detail: 'This flow changed.' }, 422));
    await waitUntil(() => !!view.shadowRoot!.querySelector('[role=alert]'));
    expect(root.activeElement).to.equal(button);
    expect(root.querySelector('.data')!.textContent).to.include('Enabled');
    expect(view.shadowRoot!.textContent).to.include('This flow changed.');
  });

  it('uses the receipt, invalidates Home and revalidates the visible list', async () => {
    await cache.read({ resource: 'home' }, async () => 1).refresh;
    const view = await mount(cache);
    await waitUntil(() => !!list(view));
    const root = list(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('.action button')!.click();
    await nextFrame();
    page = async () => response([{ ...flow(0), is_enabled: false }]);
    root.querySelector<HTMLButtonElement>('.details button')!.click();
    await waitUntil(
      () => !!root.querySelector('.details')?.textContent?.includes('Resume')
    );
    expect(cache.peek({ resource: 'home' })).to.equal(undefined);
    expect(
      fetchStub.args.filter((args) => args[0].includes('limit=50'))
    ).to.have.length(2);
  });

  it('shows a cached hit during refresh, reports its age on transient failure and purges the mounted view on logout', async () => {
    const first = await mount(cache);
    await waitUntil(() => !!list(first));
    first.remove();
    let finish!: (value: Response) => void;
    page = () =>
      new Promise((resolve) => {
        finish = resolve;
      });
    const back = await mount(cache);
    expect(list(back)?.rows[0].name).to.equal('Review 0');
    expect(shape(back).busy).to.be.false;
    finish(response({}, 503));
    await waitUntil(() => !!back.shadowRoot!.querySelector('[role=alert]'));
    expect(back.shadowRoot!.textContent).to.include('Showing results saved');
    expect(list(back)?.rows[0].id).to.equal('flow-0');
    // Sign-out (not a token refresh) drops the list and its access.
    invalidateApiCaches();
    window.dispatchEvent(new CustomEvent('auth-change'));
    await nextFrame();
    expect(list(back)).to.equal(null);
    expect(back.shadowRoot!.textContent).to.include(
      'Access to flows is unavailable'
    );
  });

  it('restores a scrolled and focused row after the old leaf disconnects', async () => {
    await setViewport({ width: 390, height: 800 });
    const first = await mount(cache);
    await waitUntil(() => !!list(first));
    const previous = list(first)!;
    await nextFrame();
    await nextFrame();
    const body = previous.shadowRoot!.querySelector('tbody')!;
    body.scrollTop = 1500;
    await waitUntil(() => !!body.querySelector('[data-id="flow-20"]'));
    body
      .querySelector<HTMLAnchorElement>('[data-id="flow-20"] a')!
      .focus({ preventScroll: true });
    await nextFrame();
    const anchor = previous.anchor()!;
    expect(anchor.id).not.to.equal('flow-0');
    first.remove();
    const back = await fixture<FlowsView>(
      html`<flows-view
        .consoleSession=${{ enabled: true, cache, permissions: null, back: true, transitioned: true }}
      ></flows-view>`
    );
    await nextFrame();
    await nextFrame();
    await nextFrame();
    expect(list(back)?.anchor()?.id).to.equal(anchor.id);
    expect(list(back)?.shadowRoot?.activeElement?.textContent).to.contain(
      'Review 20'
    );
  });

  it('never restores an earlier permitted page after a 403 refresh', async () => {
    const first = await mount(cache);
    await waitUntil(() => !!list(first));
    first.remove();
    page = async () => response({}, 403);
    const back = await mount(cache);
    await waitUntil(() => cache.disposed);
    await nextFrame();
    expect(list(back)).to.equal(null);
    const denied = await mount(cache);
    expect(denied.shadowRoot!.textContent).to.include(
      'Access to flows is unavailable'
    );
  });

  it('keeps the previous page when the switch is off', async () => {
    const legacy = await fixture<FlowsView>(
      html`<flows-view
        .consoleSession=${{ enabled: false, cache, permissions: null }}
      ></flows-view>`
    );
    await waitUntil(() => !!legacy.shadowRoot!.querySelector('list-toolbar'));
    expect(legacy.shadowRoot!.querySelector('view-header')).to.exist;
    expect(shape(legacy)).to.equal(null);
    expect(fetchStub.args.some((args) => args[0].includes('limit=0'))).to.be
      .false;
  });

  it('omits denied links and writes, and makes no requests without view access', async () => {
    const denied = await mount(cache, []);
    expect(shape(denied)).to.equal(null);
    expect(fetchStub.called).to.be.false;
    const member = await mount(cache, ['view_flows']);
    await waitUntil(() => !!list(member));
    expect(shape(member).shadowRoot!.textContent).not.to.include('Trackers');
    const root = list(member)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('.action button')!.click();
    await nextFrame();
    expect(root.querySelector('.details button')).to.equal(null);
  });
});
