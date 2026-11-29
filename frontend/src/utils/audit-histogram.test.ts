import { expect } from '@open-wc/testing';
import {
  auditHistogramGranularity,
  auditHistogramRequest,
} from './audit-histogram';
import { resolveTimeRange } from './time-range';

describe('auditHistogramRequest', () => {
  const now = new Date('2026-11-29T10:07:00Z');

  it('reads the same window as the rest of the page', () => {
    const request = auditHistogramRequest('last-7', now);
    const window = resolveTimeRange('last-7', now);
    expect(request).to.deep.equal({
      startDate: window.startDate,
      endDate: window.endDate,
      granularity: 'day',
    });
  });

  it('uses hours up to a day and months for a year', () => {
    expect(auditHistogramGranularity('today')).to.equal('hour');
    expect(auditHistogramGranularity('last-24h')).to.equal('hour');
    expect(auditHistogramGranularity('this-month')).to.equal('day');
    expect(auditHistogramGranularity('last-90')).to.equal('day');
    expect(auditHistogramGranularity('this-year')).to.equal('month');
    expect(auditHistogramGranularity('last-365')).to.equal('month');
  });

  it('asks for nothing for all time or an unknown key', () => {
    expect(auditHistogramRequest('all', now)).to.equal(null);
    expect(auditHistogramRequest('bogus', now)).to.equal(null);
  });
});
