import {
  expect,
  fixture,
  html,
  nextFrame,
  oneEvent,
  waitUntil,
} from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import { render } from 'lit';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { disclosureScrollDelta } from './grouped-runs';
import { RunWindow } from './run-window';

describe('Grouped Runs member table', () => {
  const memberCount = 50;
  let viewport: { width: number; height: number };
  let cache: ConsoleReadCache;
  let outlet: HTMLElement;
  let root: ShadowRoot;

  beforeEach(async () => {
    viewport = { width: innerWidth, height: innerHeight };
    cache = new ConsoleReadCache({
      person: 'reader',
      effectivePerson: 'reader',
      account: 'one',
      scope: 'account',
      accessRevision: '1',
    });
    const rows = Array.from({ length: memberCount }, (_, i) => ({
      id: 'run-' + i,
      flow_id: 'flow',
      flow_name: 'Review',
      subject: 'Run ' + i,
      status: 'SUCCEEDED',
      outcome: 'succeeded',
    }));
    const group = {
      key: 'flow',
      label: 'Review',
      runs: rows.length,
      failed: 0,
      affected_flows: 1,
    };
    const reads: Record<string, unknown> = {
      'runs.groups': {
        as_of: '2026-01-30T12:00:00Z',
        items: [group],
        next_cursor: null,
      },
      'runs.count': {
        matched: rows.length,
        total: rows.length,
        groups: { flow: 1 },
      },
      'runs.group.runs': { items: rows, next_cursor: null },
      'runs.group.count': { matched: rows.length },
    };
    sinon.stub(cache, 'read').callsFake(({ resource }) => ({
      refresh: Promise.resolve(reads[resource]),
    }));
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(history, 'replaceState');
    const session = {
      enabled: true,
      cache,
      permissions: ['view_flows'],
      transitioned: true,
    };
    await setViewport({ width: 1280, height: 560 });
    await loadShoelaceTokens();
    outlet = await fixture<HTMLElement>(html`
      <main style="height: 525px; overflow: auto">
        <console-runs-page .session=${session}></console-runs-page>
      </main>
    `);
    root = outlet.querySelector('console-runs-page')!.shadowRoot!;
    await nextFrame();
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await nextFrame();
  });

  afterEach(async () => {
    sinon.restore();
    cache.dispose();
    await setViewport(viewport);
  });

  it('keeps the scroll position and focused button as virtual rows move', async () => {
    const first = root.querySelector<HTMLButtonElement>('.detail-toggle')!;
    first.focus();
    first.click();
    await nextFrame();
    expect(root.querySelector('.run-details')).to.exist;

    const scroll = async (position: number) => {
      const scrolled = oneEvent(outlet, 'scroll');
      outlet.scrollTop = position;
      await scrolled;
      await nextFrame();
    };
    await scroll(2000);
    expect(outlet.scrollTop).to.equal(2000);
    expect(root.activeElement).to.equal(first);
    const mounted = root.querySelectorAll<HTMLButtonElement>('.detail-toggle');
    expect(mounted.length).to.be.lessThan(memberCount);
    const middle = mounted[Math.floor(mounted.length / 2)]!;
    middle.focus({ preventScroll: true });
    await scroll(0);
    expect(root.activeElement).to.equal(middle);
    expect(outlet.scrollTop).to.equal(0);
  });

  const member = (selector: string): HTMLElement | null =>
    root.querySelector<HTMLElement>(`[data-window="run-1"] ${selector}`);

  it('leaves room for the focus outline at either edge on transfer', () => {
    const button = member('.detail-toggle')!;
    const rect = sinon.stub(button, 'getBoundingClientRect');
    const { top, bottom } = outlet.getBoundingClientRect();
    for (const [gap, correction] of [
      [-0.5, 5],
      [0, 4],
      [1, 3],
      [1.5, 3],
      [2, 2],
      [2.5, 2],
      [3, 1],
      [4, 0],
      [5, 0],
    ]) {
      rect.returns(new DOMRect(0, top + gap, 80, 32));
      expect(disclosureScrollDelta(button, outlet)).to.equal(-correction);
      rect.returns(new DOMRect(0, bottom - gap - 32, 80, 32));
      expect(disclosureScrollDelta(button, outlet)).to.equal(correction);
      // Prior visibility only requires the button itself to fit.
      expect(disclosureScrollDelta(button, outlet, 0) === 0).to.equal(gap >= 0);
    }
  });

  async function resize(width: number, selector: string): Promise<void> {
    await setViewport({ width, height: 560 });
    await waitUntil(() => member(selector));
    await nextFrame();
  }

  it('keeps focus on the same disclosure when switching between table and cards', async () => {
    member('.detail-toggle')!.focus({ preventScroll: true });
    await resize(820, 'summary');
    await waitUntil(() => root.activeElement);
    expect(root.activeElement).to.equal(member('summary'));
    expect(member('details')!.hasAttribute('open')).to.be.false;
    expect(outlet.scrollTop).to.equal(0);
    await sendKeys({ press: 'Tab' });
    expect(root.activeElement).to.equal(member('a.case'));
    await sendKeys({ press: 'Shift+Tab' });
    expect(root.activeElement).to.equal(member('summary'));

    await resize(1280, '.detail-toggle');
    await waitUntil(() => root.activeElement);
    expect(root.activeElement).to.equal(member('.detail-toggle'));
    expect(root.activeElement!.getAttribute('aria-expanded')).to.equal('false');
    await sendKeys({ press: 'Shift+Tab' });
    expect(root.activeElement).to.equal(member('a.case'));
  });

  it('leaves focus alone when the reader moves on before a layout change', async () => {
    const button = member('.detail-toggle')!;
    button.focus();
    button.blur();
    await resize(820, 'summary');
    expect(root.activeElement).to.be.null;

    member('summary')!.focus();
    const search = root.querySelector<HTMLInputElement>('.search input')!;
    search.focus();
    await resize(1280, '.detail-toggle');
    expect(root.activeElement).to.equal(search);
  });

  it('keeps the focused disclosure visible across desktop and phone layouts', async () => {
    const disclosure = (selector: string): HTMLElement | null =>
      root.querySelector<HTMLElement>(`[data-window="run-21"] ${selector}`);
    const center = async (control: HTMLElement): Promise<void> => {
      const rect = control.getBoundingClientRect();
      outlet.scrollTop +=
        rect.top -
        outlet.getBoundingClientRect().top +
        (rect.height - outlet.clientHeight) / 2;
      await nextFrame();
    };
    const check = async (selector: string): Promise<void> => {
      await waitUntil(async () => {
        const target = disclosure(selector);
        if (!target || target !== root.activeElement) return false;
        const top = target.getBoundingClientRect().top;
        await nextFrame();
        return top === target.getBoundingClientRect().top;
      });
      const control = disclosure(selector)!;
      expect(root.activeElement).to.equal(control);
      const rect = control.getBoundingClientRect();
      const bounds = outlet.getBoundingClientRect();
      expect(rect.top).to.be.at.least(bounds.top);
      expect(rect.bottom).to.be.at.most(bounds.bottom);
    };

    outlet.style.height = '844px';
    await setViewport({ width: 1440, height: 900 });
    root.querySelector<HTMLButtonElement>('.detail-toggle')!.click();
    await nextFrame();
    outlet.scrollTop = 2000;
    await waitUntil(() => disclosure('.detail-toggle'));
    const button = disclosure('.detail-toggle')!;
    button.focus({ preventScroll: true });
    await center(button);

    outlet.style.height = '729px';
    await setViewport({ width: 390, height: 844 });
    await check('summary');
    await center(disclosure('summary')!);

    outlet.style.height = '844px';
    await setViewport({ width: 1440, height: 900 });
    await check('.detail-toggle');
  });
});

describe('RunWindow options', () => {
  const keys = Array.from({ length: 200 }, (_, i) => 'row-' + i);
  let box: HTMLElement;

  beforeEach(async () => {
    box = await fixture(html`<div></div>`);
  });

  /** Draws, measures what was drawn, and draws again, as a view does. */
  function draw(rows: RunWindow): HTMLElement[] {
    for (let i = 0; i < 2; i++) {
      render(
        rows.render(
          keys,
          (key) => key,
          40,
          [],
          (key) => html`<div data-window=${key} style="height: 40px"></div>`
        ),
        box
      );
      rows.measure(box, keys, 40);
    }
    return [...box.querySelectorAll<HTMLElement>('[data-window]')];
  }
  const height = () => box.getBoundingClientRect().height;

  it('draws as many rows beyond the screen as asked', () => {
    const few = draw(new RunWindow(1)).length;
    render(html``, box);
    expect(draw(new RunWindow(11)).length).to.equal(few + 10);
  });

  it('draws every row when whole', () => {
    const rows = new RunWindow();
    rows.whole = true;
    expect(draw(rows)).to.have.length(200);
  });

  it('counts the gap a container puts between rows', () => {
    box.style.cssText = 'display: grid; gap: 10px';
    const rows = new RunWindow(5);
    rows.gap = 10;
    expect(draw(rows).length).to.be.lessThan(100);
    expect(height()).to.equal(200 * 50 - 10);
  });

  it('uses the spacer it is given', () => {
    const drawn = draw(
      new RunWindow(
        5,
        (px) => html`<hr style="all: unset; display: block; height: ${px}px" />`
      )
    );
    expect(box.querySelectorAll('hr')).to.have.length(1);
    expect(box.querySelector('hr')!.getBoundingClientRect().height).to.equal(
      (200 - drawn.length) * 40
    );
  });
});
