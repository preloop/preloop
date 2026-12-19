import { expect, fixture, html, nextFrame, oneEvent } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import './grouped-runs';

describe('Grouped Runs member table', () => {
  it('keeps the scroll position and focused button as virtual rows move', async () => {
    const viewport = { width: innerWidth, height: innerHeight };
    const cache = new ConsoleReadCache({
      person: 'reader',
      effectivePerson: 'reader',
      account: 'one',
      scope: 'account',
      accessRevision: '1',
    });
    const rows = Array.from({ length: 50 }, (_, i) => ({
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
    try {
      await setViewport({ width: 1280, height: 560 });
      await loadShoelaceTokens();
      const outlet = await fixture<HTMLElement>(html`
        <main style="height: 525px; overflow: auto">
          <console-runs-page .session=${session}></console-runs-page>
        </main>
      `);
      const root = outlet.querySelector('console-runs-page')!.shadowRoot!;
      await nextFrame();
      root.querySelector<HTMLButtonElement>('button.toggle')!.click();
      await nextFrame();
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
      const mounted =
        root.querySelectorAll<HTMLButtonElement>('.detail-toggle');
      expect(mounted.length).to.be.lessThan(rows.length);
      const middle = mounted[Math.floor(mounted.length / 2)]!;
      middle.focus({ preventScroll: true });
      await scroll(0);
      expect(root.activeElement).to.equal(middle);
      expect(outlet.scrollTop).to.equal(0);
    } finally {
      sinon.restore();
      cache.dispose();
      await setViewport(viewport);
    }
  });
});
