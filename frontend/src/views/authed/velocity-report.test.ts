import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { mockApi, signInForTest } from '../../test-helpers/capability-api';
import { csvValue } from './velocity-report';
import './velocity-report';

describe('Velocity', () => {
  it('quotes CSV fields and prevents formulas', () => {
    expect(csvValue('  =1,"x"')).to.equal('"\'  =1,""x"""');
  });
  it('keeps person grouping off and distinguishes missing data from zero', async () => {
    signInForTest();
    const api = mockApi({
      routes: [
        {
          path: '/api/v1/delivery-reports/velocity',
          body: {
            owner: false,
            people: false,
            warnings: ['No synced issues'],
            groups: [],
          },
        },
      ],
    });
    try {
      const el = await fixture(html`<velocity-report></velocity-report>`);
      await waitUntil(() =>
        el.shadowRoot?.textContent?.includes('No synced issues')
      );
      expect(el.shadowRoot!.querySelector('option[value=person]')).to.be.null;
      expect(el.shadowRoot!.querySelector('input[type=checkbox]')).to.be.null;
    } finally {
      api.restore();
    }
  });
});
