import { expect } from '@open-wc/testing';
import sinon from 'sinon';

import { getModelPriceOverrides } from './api';

describe('passive price override reads', () => {
  let fetchStub: sinon.SinonStub;
  let urls: string[];

  function stub(customPrices: boolean | 'error') {
    urls = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      urls.push(url);
      if (url.endsWith('/configuration-capabilities')) {
        return customPrices === 'error'
          ? new Response('{}', { status: 500 })
          : new Response(
              JSON.stringify({ custom_model_prices: customPrices }),
              { status: 200 }
            );
      }
      if (url.includes('/billing/cost/pricing-overrides')) {
        return new Response('[]', { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });
  }

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  it('are not sent on a plan without custom prices', async () => {
    localStorage.setItem('accessToken', 'free-plan-token');
    stub(false);
    expect(await getModelPriceOverrides({ passive: true })).to.deep.equal([]);
    expect(urls.some((u) => u.includes('pricing-overrides'))).to.be.false;
  });

  it('are sent when the plan has them, or the check fails', async () => {
    localStorage.setItem('accessToken', 'paid-plan-token');
    stub(true);
    await getModelPriceOverrides({ passive: true });
    expect(urls.some((u) => u.includes('pricing-overrides'))).to.be.true;

    fetchStub.restore();
    localStorage.setItem('accessToken', 'check-fails-token');
    stub('error');
    await getModelPriceOverrides({ passive: true });
    expect(urls.some((u) => u.includes('pricing-overrides'))).to.be.true;
  });

  it('an explicit read is never held back', async () => {
    localStorage.setItem('accessToken', 'free-plan-token-2');
    stub(false);
    await getModelPriceOverrides({ activeOnly: false });
    expect(urls.some((u) => u.includes('pricing-overrides'))).to.be.true;
  });
});
