import { expect } from '@open-wc/testing';
import { duration } from './rule-matches';

describe('workflow window wording (#3357)', () => {
  it('reads a day as hours, not 1440 minutes', () => {
    expect(duration(86400)).to.equal('24 h');
    expect(duration(3600)).to.equal('1 h');
    expect(duration(300)).to.equal('5 min');
    expect(duration(90)).to.equal('90 sec');
  });
});
