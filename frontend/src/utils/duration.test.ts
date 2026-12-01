import { expect } from '@open-wc/testing';
import { formatCallDuration, formatElapsedCompact } from './duration';

describe('formatCallDuration', () => {
  it('says minutes and seconds instead of raw milliseconds', () => {
    expect(formatCallDuration(102254)).to.equal('1m 42s');
    expect(formatCallDuration(301868)).to.equal('5m 2s');
    expect(formatCallDuration(300000)).to.equal('5m');
  });

  it('keeps short calls readable', () => {
    expect(formatCallDuration(755)).to.equal('755 ms');
    expect(formatCallDuration(2300)).to.equal('2.3s');
    expect(formatCallDuration(42000)).to.equal('42s');
    expect(formatCallDuration(3_900_000)).to.equal('1h 5m');
    expect(formatCallDuration(-1)).to.equal('');
    // Rounded minutes carry into the hour.
    expect(formatCallDuration(7_170_000)).to.equal('2h');
  });

  it('leaves the compact elapsed format alone', () => {
    expect(formatElapsedCompact(62000)).to.equal('1m 02s');
  });
});
