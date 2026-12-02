import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import {
  FINGERPRINT_BATCH,
  getDiscoveryDevices,
} from './discovery-devices-api';
import { allPages, type ExtensionPage } from './extension-inventory-api';

describe('discovery device helpers', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'synthetic-token'));
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('splits a long fingerprint list into short requests', async () => {
    // protects=the extension page on accounts with many devices;
    // fails_when=one request carries every id and exceeds proxy URL limits;
    // no_claim=server-side filtering.
    const fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(
        async () =>
          new Response(
            JSON.stringify({
              items: [{ fingerprint: 'x' }],
              versions_visible: true,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
      );
    const ids = Array.from({ length: FINGERPRINT_BATCH * 2 + 1 }, (_, i) =>
      i.toString(16).padStart(64, '0')
    );
    const list = await getDiscoveryDevices({ fingerprints: ids });
    expect(fetchStub.callCount).to.equal(3);
    for (const call of fetchStub.getCalls()) {
      const url = String(call.args[0]);
      expect(url.length).to.be.below(4000);
    }
    expect(list.items).to.have.length(3);
  });

  it('follows cursors and keeps the cursor when the page cap is hit', async () => {
    // protects=detail pages that read every row or say more exist;
    // fails_when=only the first page is read, or a capped list looks
    // complete; no_claim=page size.
    const page = (n: number, next: string | null): ExtensionPage => ({
      items: [{ n } as never],
      next_cursor: next,
      completeness: 'complete',
    });
    const pages: Record<string, ExtensionPage> = {
      start: page(1, 'c2'),
      c2: page(2, 'c3'),
      c3: page(3, null),
    };
    const fetchPage = async (cursor?: string) => pages[cursor ?? 'start'];
    const all = await allPages(fetchPage);
    expect(all.items).to.have.length(3);
    expect(all.next_cursor).to.equal(null);
    const capped = await allPages(fetchPage, 2);
    expect(capped.items).to.have.length(2);
    expect(capped.next_cursor).to.equal('c3');
  });
});
