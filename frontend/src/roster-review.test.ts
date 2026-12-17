import { expect } from '@open-wc/testing';
import {
  csvRecords,
  reviewRosterCsv,
  rosterReviewAccepts,
} from './roster-review';

const bytes = (text: string): ArrayBuffer =>
  new TextEncoder().encode(text).buffer as ArrayBuffer;

describe('roster review', () => {
  it('reads quoted fields, blank lines and stray quotes as the server does', () => {
    expect(csvRecords('a,b\r\n"x, ""y""",z\n\nq"r,s\n')).to.deep.equal([
      ['a', 'b'],
      ['x, "y"', 'z'],
      ['q"r', 's'],
    ]);
    expect(csvRecords('a,b\n"x"y,z\n')).to.equal(null);
    expect(csvRecords('a,b\n"open,z\n')).to.equal(null);
  });

  it('counts the file and bounds removals and additions from totals only', () => {
    const review = reviewRosterCsv(
      bytes('\ufeffdevice_ref,platform\nd-1,linux\nd-2,darwin\n'),
      5
    );
    expect(review.proposed).to.equal(2);
    expect(review.removesAtLeast).to.equal(3);
    expect(review.addsAtLeast).to.equal(0);
    expect(review.platforms).to.deep.equal({ linux: 1, darwin: 1 });
    expect(review.clears).to.equal(false);
    expect(rosterReviewAccepts(review)).to.equal(true);
  });

  it('marks a header-only file as an explicit clear', () => {
    const review = reviewRosterCsv(bytes('device_ref,platform\n'), 3);
    expect(review.clears).to.equal(true);
    expect(review.proposed).to.equal(0);
    expect(review.removesAtLeast).to.equal(3);
  });

  it('refuses what the server refuses, by row number and without values', () => {
    const bad = reviewRosterCsv(bytes('device_ref,host\nd-1,x\n'), 0);
    expect(bad.proposed).to.equal(null);
    expect(bad.problems[0]).to.include('device_ref and platform');
    const rows = reviewRosterCsv(
      bytes(
        'device_ref,platform,primary_user\n' +
          ',linux,\n' +
          'd-2,linux\n' +
          'd-3,amiga,\n' +
          `d-4,linux,${'u'.repeat(257)}\n`
      ),
      0
    );
    expect(rows.problems).to.deep.equal([
      'Row 2 has no device_ref.',
      'Row 3 has 2 fields, not 3.',
      'Row 4 has a platform other than darwin, linux, windows, other, unknown.',
      'Row 5 has a primary_user over 256 characters.',
    ]);
    expect(rows.problems.join(' ')).not.to.include('d-3');
    expect(rosterReviewAccepts(rows)).to.equal(false);
    const big = reviewRosterCsv(new ArrayBuffer(1_048_577), 0);
    expect(big.problems[0]).to.include('1 MiB');
    const latin = reviewRosterCsv(new Uint8Array([0xff, 0xfe]).buffer, 0);
    expect(latin.problems[0]).to.include('UTF-8');
    const many = reviewRosterCsv(
      bytes(
        'device_ref,platform\n' +
          Array.from({ length: 5001 }, (_, i) => `d-${i},linux`).join('\n')
      ),
      0
    );
    expect(many.problems[0]).to.include('at most 5,000');
  });

  it('finds repeats the way the server keys them: trimmed', () => {
    const review = reviewRosterCsv(
      bytes('device_ref,platform\nd-1,linux\n d-1 ,linux\nD-1,linux\n'),
      0
    );
    expect(review.duplicates).to.deep.equal([[2, 3]]);
    expect(rosterReviewAccepts(review)).to.equal(false);
  });
});
