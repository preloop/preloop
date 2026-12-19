import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  readMigratedSnapshot,
  removeConsoleSnapshot,
  removeConsoleSnapshots,
  writeConsoleSnapshot,
} from './console-snapshot';

describe('console snapshots', () => {
  let profile: {
    id: string;
    account_id: string;
    permissions: string[];
  };
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'example-token');
    profile = {
      id: 'example-user',
      account_id: 'example-account',
      permissions: ['view_cost'],
    };
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (url) => {
      expect(url).to.equal('/api/v1/auth/users/me');
      return Response.json(profile);
    });
  });

  afterEach(() => {
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
    fetchStub.restore();
  });

  it('uses the verified profile and preserves matching snapshots through a credential refresh', async () => {
    const scope = await getConsoleSnapshotScope(['view_cost']);
    writeConsoleSnapshot(scope, 'cost:30d', { total: 25 });
    expect(readConsoleSnapshot(scope, 'cost:30d')).to.deep.equal({ total: 25 });
    expect(readConsoleSnapshot(scope, 'cost:7d')).to.equal(null);
    expect(await getConsoleSnapshotScope(['view_flows'])).to.equal(null);
    expect(fetchStub.callCount).to.equal(1);

    localStorage.setItem('accessToken', 'rotated-example-token');
    expect(readConsoleSnapshot(scope, 'cost:30d')).to.equal(null);
    invalidateApiCaches();
    const refreshed = await getConsoleSnapshotScope(['view_cost']);
    writeConsoleSnapshot(scope, 'cost:30d', { total: 99 });
    expect(readConsoleSnapshot(refreshed, 'cost:30d')).to.deep.equal({
      total: 25,
    });
  });

  it('clears snapshots on permission changes, account switches and sign-out', async () => {
    let scope = await getConsoleSnapshotScope(['view_cost']);
    writeConsoleSnapshot(scope, 'cost:30d', 25);
    profile.permissions = [];
    invalidateApiCaches();
    expect(await getConsoleSnapshotScope(['view_cost'])).to.equal(null);
    profile.permissions = ['view_cost'];
    invalidateApiCaches();
    scope = await getConsoleSnapshotScope(['view_cost']);
    expect(readConsoleSnapshot(scope, 'cost:30d')).to.equal(null);

    writeConsoleSnapshot(scope, 'cost:30d', 25);
    profile.account_id = 'another-account';
    invalidateApiCaches();
    scope = await getConsoleSnapshotScope(['view_cost']);
    expect(readConsoleSnapshot(scope, 'cost:30d')).to.equal(null);

    writeConsoleSnapshot(scope, 'cost:30d', 75);
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
    expect(readConsoleSnapshot(scope, 'cost:30d')).to.equal(null);
    expect(
      Object.keys(localStorage).some((key) =>
        key.startsWith('preloop:console-snapshot:')
      )
    ).to.be.false;
  });

  it('drops expired or oversized entries and supports scoped removal', async () => {
    const scope = await getConsoleSnapshotScope();
    const now = sinon.stub(Date, 'now').returns(1_000_000_000);
    try {
      writeConsoleSnapshot(scope, 'flows', [{ name: 'Example' }]);
      now.returns(1_000_000_000 + 86_400_001);
      expect(readConsoleSnapshot(scope, 'flows')).to.equal(null);
      writeConsoleSnapshot(scope, 'agents', 'x'.repeat(33 * 1024));
      expect(readConsoleSnapshot(scope, 'agents')).to.equal(null);
      writeConsoleSnapshot(scope, 'flows', []);
      removeConsoleSnapshot(scope, 'flows');
      expect(readConsoleSnapshot(scope, 'flows')).to.equal(null);
    } finally {
      now.restore();
    }
  });

  it('preserves snapshot age and rejects an obsolete scope when replacing a legacy entry', async () => {
    const scope = await getConsoleSnapshotScope();
    const now = sinon.stub(Date, 'now').returns(1_000_000_000);
    const migrate = () =>
      readMigratedSnapshot<{ count: number; cost?: number }>(
        scope,
        'current',
        'legacy',
        ({ count }) => ({ count })
      );
    try {
      writeConsoleSnapshot(scope, 'legacy', { count: 4, cost: 9 });
      now.returns(1_000_000_000 + 86_399_999);
      expect(migrate()).to.deep.equal({ count: 4 });
      expect(readConsoleSnapshot(scope, 'legacy')).to.be.null;
      expect(readConsoleSnapshot(scope, 'current')).to.deep.equal({ count: 4 });
      now.returns(1_000_000_000 + 86_400_001);
      expect(migrate()).to.be.null;

      profile.account_id = 'another-account';
      invalidateApiCaches();
      const next = await getConsoleSnapshotScope();
      writeConsoleSnapshot(next, 'legacy', { count: 6 });
      expect(migrate()).to.be.null;
      expect(readConsoleSnapshot(next, 'legacy')).to.deep.equal({ count: 6 });
      expect(readConsoleSnapshot(next, 'current')).to.be.null;
    } finally {
      now.restore();
    }
  });

  it('bounds persisted entries and clears all variants of a section', async () => {
    const scope = await getConsoleSnapshotScope();
    for (let index = 0; index < 35; index++) {
      writeConsoleSnapshot(scope, `cost:${index}`, index);
    }
    writeConsoleSnapshot(scope, 'flows:30d', 42);
    const entries = () =>
      Object.keys(localStorage).filter((key) =>
        key.startsWith('preloop:console-snapshot:v1:entry:')
      );
    expect(entries()).to.have.length(32);
    removeConsoleSnapshots(scope, 'cost:');
    expect(entries()).to.have.length(1);
    expect(readConsoleSnapshot(scope, 'flows:30d')).to.equal(42);
  });

  it('rejects a profile response that completes after an identity change', async () => {
    let finish!: (response: Response) => void;
    fetchStub.returns(
      new Promise<Response>((resolve) => {
        finish = resolve;
      })
    );
    const scope = getConsoleSnapshotScope();
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
    finish(Response.json(profile));
    expect(await scope).to.equal(null);
  });
});
