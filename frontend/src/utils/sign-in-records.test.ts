import { expect } from '@open-wc/testing';
import { foldSignIns } from './sign-in-records';

const row = (id: string, action: string, at: number, user_id = 'u') => ({
  id,
  action,
  user_id,
  timestamp: new Date(1e12 + at).toISOString(),
});

describe('foldSignIns', () => {
  it('shows one line per sign-in and keeps the second record', () => {
    const { rows, second } = foldSignIns([
      row('a', 'auth.login.succeeded', 9020),
      row('b', 'user.login', 9000),
      row('c', 'user.login', 60),
      row('d', 'sso.login.succeeded', 50),
      row('e', 'tool_call', 10),
    ]);
    expect(rows.map((r) => r.id)).to.deep.equal(['a', 'd', 'e']);
    expect([...second]).to.deep.equal([
      ['a', 'b'],
      ['d', 'c'],
    ]);
  });

  it('joins the two records around another event and across pages', () => {
    const first = [
      row('a', 'user.login', 9020),
      row('x', 'tool_call', 9010),
      row('y', 'user.login', 9005, 'other'),
    ];
    expect(foldSignIns(first).rows).to.deep.equal(first);
    // The list hands over every loaded page at once.
    const { rows, second } = foldSignIns([
      ...first,
      row('b', 'auth.login.succeeded', 9000),
      row('c', 'user.login', 3000),
    ]);
    // The line stands where the record it shows was written.
    expect(rows.map((r) => r.id)).to.deep.equal(['x', 'y', 'b', 'c']);
    expect([...second]).to.deep.equal([['b', 'a']]);
  });

  it('keeps apart people, later sign-ins, repeats and failures', () => {
    const rows = [
      row('a', 'auth.login.succeeded', 90000),
      row('b', 'user.login', 89990, 'other'),
      row('c', 'auth.login.succeeded', 50000),
      row('d', 'user.login', 1000),
      row('e', 'user.login', 990),
      row('f', 'auth.login.failed', 980),
    ];
    expect(foldSignIns(rows).rows).to.deep.equal(rows);
    const nobody = [
      { ...row('a', 'user.login', 1), user_id: null },
      { ...row('b', 'auth.login.succeeded', 2), user_id: null },
    ];
    expect(foldSignIns(nobody).rows).to.have.length(2);
  });
});
