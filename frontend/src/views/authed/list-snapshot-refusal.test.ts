import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  ApiError,
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleReader, setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  isNewConsole,
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
} from '../../utils/console-preferences';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  removeConsoleSnapshot,
  resetConsoleSnapshotScopes,
  writeConsoleSnapshot,
  type ConsoleSnapshotScope,
} from '../../utils/console-snapshot';
import './flows-view';
import './settings/ai-models-view';

const flows = ['day', 'week', 'month', 'year'].flatMap((range) => [
  'flows-summary-v1:' + range,
  'flows-summary-v2:' + range,
]);
const models = [
  'models:v1:catalogue',
  'models:v1:usage:30d',
  'models:v2:usage:30d',
];
const permissions = ['view_flows', 'view_ai_models', 'view_cost'];
const row = { id: 'one', name: 'Saved example' };
const flow = {
  ...row,
  is_enabled: true,
  execution_stats: { runs: 7, failed: 1 },
};
const model = { ...row, provider_name: 'Example', model_identifier: 'example' };

function reply(body: unknown, status = 200): Response {
  return Response.json(body, { status, headers: { 'X-Total-Count': '1' } });
}

for (const section of ['flows', 'models'] as const) {
  const isFlow = section === 'flows';
  const keys = isFlow ? flows : models;
  const other = isFlow ? models : flows;

  describe(`${section} snapshots across frames`, () => {
    let original: string;
    let cache: ConsoleReadCache;
    let scope: ConsoleSnapshotScope | null;
    let page: (url: URL) => Promise<Response>;
    let countStatus: number;
    let fallback: boolean;
    let profileReads: number;

    beforeEach(async () => {
      original = location.href;
      history.replaceState(null, '', '/console/' + section);
      localStorage.setItem('accessToken', 'test-only');
      localStorage.setItem('preloop.console.flows.group', 'none');
      sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
      sinon.stub(unifiedWebSocketManager, 'connect').resolves();
      fallback = false;
      countStatus = 200;
      profileReads = 0;
      page = async () => reply({}, 403);
      sinon.stub(window, 'fetch').callsFake(async (input, init) => {
        expect(init?.method ?? 'GET').to.equal('GET');
        const url = new URL(String(input), location.origin);
        const path = url.pathname;
        if (path.endsWith('/auth/users/me')) {
          profileReads++;
          return reply({ id: 'member', account_id: 'account', permissions });
        }
        if (path.endsWith('/console/me'))
          return reply(
            { new_console: true, revision: '1', scope: 'example' },
            fallback ? 503 : 200
          );
        if (
          url.searchParams.has('count_only') ||
          path.endsWith('/flows') ||
          path.endsWith('/flows/count')
        )
          return reply(
            { matched: 1, total: 1, providers: [], health: {} },
            countStatus
          );
        if (
          path.endsWith('/flows/summary') ||
          path.endsWith('/flows/groups') ||
          path.endsWith('/ai-models/directory') ||
          path.endsWith('/ai-models') ||
          path.endsWith('/ai-models/overview')
        )
          return page(url);
        return reply([]);
      });
      setConsoleReader(await getUserProfile());
      await setConsoleFramesAvailable(true);
      cache = new ConsoleReadCache({
        account: 'account',
        effectivePerson: 'member',
        person: 'member',
        scope: 'example',
        accessRevision: '1',
      });
      setConsoleSession({ enabled: true, cache, permissions });
      scope = await getConsoleSnapshotScope();
      for (const key of flows)
        writeConsoleSnapshot(scope, key, { rows: [flow], total: 1 });
      writeConsoleSnapshot(scope, models[0], [model]);
      for (const key of models.slice(1))
        writeConsoleSnapshot(scope, key, [
          { ai_model_id: 'one', total_requests: 12 },
        ]);
    });

    afterEach(() => {
      setConsoleSession(null);
      setConsoleReader(null);
      resetConsolePreferencesForTest();
      sinon.restore();
      localStorage.clear();
      invalidateApiCaches();
      history.replaceState(null, '', original);
    });

    function mount(): Promise<HTMLElement> {
      return fixture<HTMLElement>(
        isFlow
          ? html`<flows-view></flows-view>`
          : html`<ai-models-view></ai-models-view>`
      );
    }

    function expectSaved(names: string[], saved: boolean): void {
      for (const key of names)
        expect(readConsoleSnapshot(scope, key) !== null, key).to.equal(saved);
    }

    async function fallBackToClassic(): Promise<void> {
      setConsoleSession(null);
      await setConsoleFramesAvailable(false);
      fallback = true;
      await setConsoleFramesAvailable(true);
      expect(isNewConsole()).to.be.false;
    }

    it('retires all saved ranges before navigation and cannot replay them in Classic', async () => {
      let atDisposal = false;
      cache.onDispose(() => {
        atDisposal = keys.every(
          (key) => readConsoleSnapshot(scope, key) === null
        );
      });
      const view = await mount();
      await waitUntil(() => cache.disposed);
      view.remove();
      expect(atDisposal).to.be.true;
      expectSaved(other, true);

      await fallBackToClassic();
      let finish!: () => void;
      const held = new Promise<void>((resolve) => (finish = resolve));
      page = async () => {
        await held;
        return reply({}, 503);
      };
      const classic = await mount();
      await nextFrame();
      expect(classic.shadowRoot!.textContent).not.to.include(row.name);
      finish();
      await waitUntil(() =>
        classic.shadowRoot!.textContent?.includes(
          isFlow ? 'Could not load your flows' : 'Failed to fetch AI models'
        )
      );
      expect(classic.shadowRoot!.textContent).not.to.include(row.name);
      expectSaved(keys, false);
    });

    it('retires the same family on a denied list count', async () => {
      countStatus = 403;
      page = async () => reply({}, 503);
      await mount();
      await waitUntil(() => cache.disposed);
      expectSaved(keys, false);
      expectSaved(other, true);
    });

    it('retires the memory fallback when storage is full', async () => {
      removeConsoleSnapshot(scope, keys[0]);
      const full = sinon
        .stub(Storage.prototype, 'setItem')
        .throws(new DOMException('Full', 'QuotaExceededError'));
      try {
        writeConsoleSnapshot(scope, keys[0], { recent: true });
      } finally {
        full.restore();
      }
      expect(readConsoleSnapshot(scope, keys[0])).to.deep.equal({
        recent: true,
      });
      await mount();
      await waitUntil(() => cache.disposed);
      expectSaved(keys, false);
      expectSaved(other, true);
    });

    if (isFlow) {
      it('retires all ranges on a denied group page', async () => {
        history.replaceState(null, '', '/console/flows?group=preset');
        const reads: string[] = [];
        page = async (url) => {
          reads.push(url.pathname);
          return reply({}, 403);
        };
        await mount();
        await waitUntil(() => cache.disposed);
        expect(reads).to.deep.equal(['/api/v1/flows/groups']);
        expectSaved(flows, false);
        expectSaved(models, true);
      });
    }

    it('handles denial immediately when the verified frame outlives the profile cache', async () => {
      let release!: (response: Response) => void;
      page = () => new Promise((resolve) => (release = resolve));
      await mount();
      await waitUntil(() => !!release);
      invalidateUserProfileCache();
      release(reply({}, 403));
      await waitUntil(() => cache.disposed);
      expect(profileReads).to.equal(1);
      expectSaved(keys, false);
      expectSaved(other, true);
    });

    it('preserves both families when an unrelated refusal disposes the cache', async () => {
      let release!: (response: Response) => void;
      page = () => new Promise((resolve) => (release = resolve));
      await mount();
      await waitUntil(() => !!release);
      const read = cache.read({ resource: 'other' }, async () => {
        throw new ApiError('Access denied', 403);
      });
      await read.refresh.catch(() => {});
      expect(cache.disposed).to.be.true;
      release(reply({}, 503));
      await nextFrame();
      expectSaved(keys, true);
      expectSaved(other, true);
    });

    it('keeps saved data for a refused Cost sort and a transient retry failure', async () => {
      history.replaceState(null, '', location.pathname + '?sort=-cost');
      const sorts: string[] = [];
      page = async (url) => {
        const sort = url.searchParams.get('sort')!;
        sorts.push(sort);
        return sort === '-cost'
          ? reply(
              {
                detail: isFlow ? 'Cost access required' : 'Cost is unavailable',
              },
              403
            )
          : reply({}, 503);
      };
      const view = await mount();
      // The other order also asks for its names ahead of the usage.
      await waitUntil(() => sorts.length >= 2);
      await nextFrame();
      expect(sorts[0]).to.equal('-cost');
      expect(sorts[1]).not.to.equal('-cost');
      expect(cache.disposed).to.be.false;
      expectSaved(keys, true);
      view.remove();
      await fallBackToClassic();
      page = async () => reply({}, 503);
      const classic = await mount();
      await waitUntil(() =>
        classic.shadowRoot!.textContent?.includes(row.name)
      );
    });

    it('ignores a late refusal after a replacement saves fresh data', async () => {
      let release!: (response: Response) => void;
      page = () => new Promise((resolve) => (release = resolve));
      const view = await mount();
      await waitUntil(() => !!release);
      view.remove();
      await fallBackToClassic();
      const name = 'Fresh example';
      page = async (url) => {
        if (url.pathname.endsWith('/overview'))
          return reply({
            models: [{ ai_model_id: row.id, total_requests: 23 }],
          });
        return reply([{ ...(isFlow ? flow : model), name }]);
      };
      const classic = await mount();
      await waitUntil(() => classic.shadowRoot!.textContent?.includes(name));
      const key = isFlow ? 'flows-summary-v2:month' : 'models:v1:catalogue';
      release(reply({}, 403));
      await nextFrame();
      expect(JSON.stringify(readConsoleSnapshot(scope, key))).to.include(name);
      expect(classic.shadowRoot!.textContent).to.include(name);
    });

    it('does not retire a newer snapshot generation for the same reader', async () => {
      let release!: (response: Response) => void;
      page = () => new Promise((resolve) => (release = resolve));
      await mount();
      await waitUntil(() => !!release);
      resetConsoleSnapshotScopes();
      scope = await getConsoleSnapshotScope();
      writeConsoleSnapshot(scope, keys[0], { recent: true });
      release(reply({}, 403));
      await waitUntil(() => cache.disposed);
      expect(readConsoleSnapshot(scope, keys[0])).to.deep.equal({
        recent: true,
      });
    });

    it('leaves another reader’s storage alone on a current denial', async () => {
      const prefix = 'preloop:console-snapshot:v1:';
      const owner = JSON.stringify([
        'account',
        'another',
        false,
        [...permissions].sort(),
      ]);
      localStorage.setItem(prefix + 'owner', owner);
      for (const key of keys)
        localStorage.setItem(
          prefix + 'entry:' + key,
          JSON.stringify({ owner, savedAt: Date.now(), value: [row] })
        );
      await mount();
      await waitUntil(() => cache.disposed);
      expect(localStorage.getItem(prefix + 'owner')).to.equal(owner);
      for (const key of keys)
        expect(localStorage.getItem(prefix + 'entry:' + key)).to.exist;
    });
  });
}
