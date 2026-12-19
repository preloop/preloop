import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import { PriceGapError, restorePriceGap } from './price-gap-api';

describe('restorePriceGap', () => {
  let fetchStub: sinon.SinonStub;
  const absent = { detail: 'Dismissal not found' };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.removeItem('accessToken');
    localStorage.removeItem('refreshToken');
  });

  for (const length of [7, 255, 256, 261]) {
    it(`sends one DELETE for the complete ${length}-character key`, async () => {
      const id =
        'price:' +
        [...('a/%2F?#+' + '𐐀'.repeat(255))].slice(0, length - 6).join('');
      fetchStub.resolves(new Response(null, { status: 204 }));
      await restorePriceGap(id);
      expect(fetchStub.calledOnce).to.be.true;
      const [url, init] = fetchStub.firstCall.args as [string, RequestInit];
      expect(url).to.equal(
        '/api/v1/console/price-gaps/dismissals/' + encodeURIComponent(id)
      );
      expect(init.method).to.equal('DELETE');
      expect(init.redirect).to.equal('manual');
    });
  }

  it('accepts the dismissal handler’s explicit already-absent reply', async () => {
    fetchStub.resolves(
      Response.json(absent, {
        status: 404,
        headers: { 'Content-Type': 'application/json; charset=utf-8' },
      })
    );
    await restorePriceGap('price:example/one');
    expect(fetchStub.calledOnce).to.be.true;
  });

  it('rejects a matching absence message for a different dismissal', async () => {
    const response = Response.json(absent, { status: 404 });
    const other = '/api/v1/console/price-gaps/dismissals/price%3Aexample%2Ftwo';
    Object.defineProperty(response, 'url', { value: location.origin + other });
    fetchStub.resolves(response);
    const error = await restorePriceGap('price:example/one').catch((e) => e);
    expect(error).to.be.instanceOf(PriceGapError);
    expect(fetchStub.calledOnce).to.be.true;
  });

  for (const [label, response] of [
    ['missing route', Response.json({ detail: 'Not Found' }, { status: 404 })],
    [
      'missing gap',
      Response.json(
        { detail: 'This price gap is no longer open.' },
        { status: 404 }
      ),
    ],
    ['proxy', new Response('<html>Not found</html>', { status: 404 })],
    ['empty body', new Response(null, { status: 404 })],
    [
      'wrong content type',
      new Response(JSON.stringify(absent), { status: 404 }),
    ],
    [
      'invalid JSON',
      new Response('{', {
        status: 404,
        headers: { 'Content-Type': 'application/json' },
      }),
    ],
    [
      'different envelope',
      Response.json({ message: absent.detail }, { status: 404 }),
    ],
    ['unsupported method', Response.json(absent, { status: 405 })],
    [
      'login page',
      new Response('<html>Sign in</html>', {
        headers: { 'Content-Type': 'text/html' },
      }),
    ],
    ['unexpected success', Response.json(absent)],
    ['accepted for later', new Response(null, { status: 202 })],
    ['gateway error', new Response(null, { status: 502 })],
  ] as const) {
    it(`does not confirm a restore on ${label}`, async () => {
      fetchStub.resolves(response.clone());
      const error = await restorePriceGap('price:example/one').catch((e) => e);
      expect(error).to.be.instanceOf(PriceGapError);
      expect(error.status).to.equal(response.status);
      expect(fetchStub.calledOnce).to.be.true;
    });
  }

  it('does not replay the DELETE after a sign-in challenge', async () => {
    localStorage.setItem('refreshToken', 'test-refresh');
    fetchStub.onFirstCall().resolves(Response.json({}, { status: 401 }));
    fetchStub
      .onSecondCall()
      .resolves(
        Response.json({ access_token: 'renewed', refresh_token: 'renewed' })
      );
    fetchStub.onThirdCall().resolves(new Response(null, { status: 204 }));
    const error = await restorePriceGap('price:example/one').catch((e) => e);
    expect(error).to.be.instanceOf(PriceGapError);
    expect(error.status).to.equal(401);
    expect(
      fetchStub.getCalls().filter((call) => call.args[1].method === 'DELETE')
    ).to.have.length(1);
  });

  it('does not replay the DELETE after a token refresh in another tab', async () => {
    const subject = btoa(JSON.stringify({ sub: 'synthetic' }));
    localStorage.setItem('accessToken', `x.${subject}.old`);
    fetchStub.onFirstCall().callsFake(async () => {
      localStorage.setItem('accessToken', `x.${subject}.new`);
      return Response.json({}, { status: 401 });
    });
    fetchStub.onSecondCall().resolves(new Response(null, { status: 204 }));
    const error = await restorePriceGap('price:example/one').catch((e) => e);
    expect(error).to.be.instanceOf(PriceGapError);
    expect(fetchStub.calledOnce).to.be.true;
  });
});
