import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import type { InboxRow } from './console-inbox-item';
import { decideExtensions } from './extension-step-api';
import { extensionRow, hashOf, reviewOf } from './test-helpers/extension-row';

const json = (data: unknown, status = 200): Response =>
  new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

describe('deciding the exact versions on screen', () => {
  let writes: Array<{ url: string; method: string; body: any }>;
  let reviews: Map<string, Array<Record<string, unknown>>>;
  let answer: (body: any, url: string) => Response;
  const saved = (key: any, body: any): Record<string, unknown> => ({
    ...key,
    approval_state: body.approval_state,
    revision: body.expected_revision + 1,
    pins: body.hashes.map((content_hash: string) => ({ content_hash })),
  });
  const keyOf = (one: any) => ({
    agent_kind: one.agent_kind,
    extension_kind: one.extension_kind,
    extension_id: one.extension_id,
  });
  const single =
    (row: InboxRow) =>
    (body: any): Response =>
      json(saved(keyOf(row.evidence), body));

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    writes = [];
    reviews = new Map();
    answer = (body) =>
      json({
        items: body.decisions.map((one: any) => ({
          ...keyOf(one),
          status: 'saved',
          result: saved(keyOf(one), one.decision),
        })),
      });
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (init?.method && init.method !== 'GET') {
        const body = JSON.parse(String(init.body));
        writes.push({ url: url.pathname, method: init.method, body });
        return answer(body, url.pathname);
      }
      const list = reviews.get(url.searchParams.get('extension_id') ?? '');
      const review = list && list.length > 1 ? list.shift() : list?.[0];
      return review ? json(review) : json({ detail: 'missing' }, 404);
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
  });
  const serve = (...rows: InboxRow[]) =>
    rows.forEach((row) =>
      reviews.set(String(row.evidence.extension_id), [reviewOf(row)])
    );

  it('approves one version with the evidence it was read with', async () => {
    const row = extensionRow(1);
    serve(row);
    answer = single(row);
    const [result] = await decideExtensions([row], true);
    expect(result.status).to.equal('saved');
    expect(writes).to.have.length(1);
    expect(writes[0].method).to.equal('PUT');
    expect(writes[0].url).to.contain(
      '/extension-approvals/claude_code/skill/example-1'
    );
    expect(writes[0].body).to.include({
      approval_state: 'approved',
      expected_revision: 1,
      evidence_revision: 'evidence-example-1',
      content_scope: 'exact',
      keep_existing_pins: false,
      version_constraint: '>=1.0.0',
    });
    expect(writes[0].body.hashes).to.deep.equal([hashOf(1)]);
  });

  it('keeps the approved version that some devices still run', async () => {
    const row = extensionRow(1);
    reviews.set('example-1', [
      reviewOf(row, { hashes: [hashOf(1), hashOf(9)] }),
    ]);
    answer = single(row);
    const [result] = await decideExtensions([row], true);
    expect(result.status).to.equal('saved');
    expect(writes[0].body.keep_existing_pins).to.equal(true);
    expect(writes[0].body.hashes).to.deep.equal([hashOf(1)]);
  });

  it('sends nothing for a version that is not the one on screen', async () => {
    const row = extensionRow(1);
    for (const change of [
      { hashes: [hashOf(4)] },
      { hashes: [hashOf(1), hashOf(4)] },
      { revision: 2, approval: null },
      { decidable: false },
    ]) {
      reviews.set('example-1', [reviewOf(row, change)]);
      const [result] = await decideExtensions([row], true);
      expect(result.status, JSON.stringify(change)).to.equal('changed');
    }
    expect(writes).to.deep.equal([]);
  });

  it('decides several in one request and reports each conflict', async () => {
    const rows = [1, 2, 3, 4].map((n) => extensionRow(n));
    serve(...rows);
    reviews.set('example-2', [reviewOf(rows[1], { hashes: [hashOf(8)] })]);
    answer = (body) =>
      json({
        items: body.decisions.map((one: any) =>
          one.extension_id === 'example-3'
            ? { ...keyOf(one), status: 'conflicted' }
            : one.extension_id === 'example-4'
              ? { ...keyOf(one), status: 'skipped', reason: 'unreadable' }
              : {
                  ...keyOf(one),
                  status: 'saved',
                  result: saved(keyOf(one), one.decision),
                }
        ),
      });
    // The second read of the conflicted item shows another version.
    reviews.set('example-3', [
      reviewOf(rows[2]),
      reviewOf(rows[2], { hashes: [hashOf(7)] }),
    ]);
    const results = await decideExtensions(rows, true);
    expect(results.map(({ status }) => status)).to.deep.equal([
      'saved',
      'changed',
      'changed',
      'failed',
    ]);
    expect(writes).to.have.length(1);
    expect(writes[0].url).to.contain('/extension-approvals/bulk');
    expect(
      writes[0].body.decisions.map((one: any) => one.extension_id).sort()
    ).to.deep.equal(['example-1', 'example-3', 'example-4']);
  });

  it('tries once more when only the evidence moved', async () => {
    const row = extensionRow(1);
    reviews.set('example-1', [
      reviewOf(row, { evidence_revision: 'old' }),
      reviewOf(row, { evidence_revision: 'new' }),
    ]);
    answer = (body) =>
      body.evidence_revision === 'old'
        ? json({ detail: 'conflict' }, 409)
        : single(row)(body);
    const [result] = await decideExtensions([row], true);
    expect(result.status).to.equal('saved');
    expect(writes).to.have.length(2);
  });

  it('denies without naming a version to accept', async () => {
    const row = extensionRow(1, { change: 'new' });
    serve(row);
    answer = single(row);
    const [result] = await decideExtensions([row], false);
    expect(result.status).to.equal('saved');
    expect(writes[0].body).to.include({
      approval_state: 'unapproved',
      keep_existing_pins: false,
    });
    expect(writes[0].body.hashes).to.deep.equal([]);
  });

  it('never claims a decision the server did not confirm', async () => {
    const row = extensionRow(1);
    serve(row);
    answer = () => json({ ...keyOf(row.evidence), revision: 7, pins: [] });
    const [result] = await decideExtensions([row], true);
    expect(result.status).to.equal('failed');
    expect(result.message).to.contain('could not be confirmed');
  });
});
