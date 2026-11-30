import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from './api';
import { getGuidePreference, updateGuidePreference } from './guide-api';

describe('guide API', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'synthetic-test-token'));
  afterEach(() => {
    localStorage.removeItem('accessToken');
    sinon.restore();
    invalidateApiCaches();
  });

  // Protects AC 24: an older server without the endpoint must read as "no
  // guide", not as an error the Overview would surface or retry.
  it('resolves to null when the server has no guide endpoint', async () => {
    sinon
      .stub(window, 'fetch')
      .resolves(new Response('{"detail":"Not Found"}', { status: 404 }));
    expect(await getGuidePreference()).to.equal(null);
    expect(await updateGuidePreference({ intent: 'flows' })).to.equal(null);
  });

  // The PATCH carries only the keys passed. Rejects a client that sends the
  // whole state, which would overwrite a change made in another tab.
  it('sends a PATCH with only the changed keys', async () => {
    const stub = sinon.stub(window, 'fetch').resolves(new Response('{}'));
    await updateGuidePreference({ next_steps_hidden: true });
    expect(String(stub.firstCall.args[0])).to.contain('/api/v1/guide/me');
    expect(stub.firstCall.args[1]?.method).to.equal('PATCH');
    expect(JSON.parse(String(stub.firstCall.args[1]?.body))).to.deep.equal({
      next_steps_hidden: true,
    });
  });
});
