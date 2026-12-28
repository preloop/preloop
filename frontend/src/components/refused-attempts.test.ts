import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './refused-attempts';
import {
  sinceLast,
  type DeletedKeysInUse,
  type StoppedAgentAttempts,
} from './refused-attempts';

const text = (el: Element): string =>
  (el.shadowRoot!.textContent ?? '').replace(/\s+/g, ' ').trim();

describe('refused attempts', () => {
  let answer: () => Response;
  let stub: sinon.SinonStub;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    stub = sinon.stub(window, 'fetch').callsFake(async () => answer());
  });
  afterEach(() => {
    stub.restore();
    localStorage.removeItem('accessToken');
  });

  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  const paused = (lifecycle = 'suspended') =>
    fixture<StoppedAgentAttempts>(
      html`<stopped-agent-attempts
        .agentId=${'agent-1'}
        .lifecycle=${lifecycle}
      ></stopped-agent-attempts>`
    );

  it('says how often a paused agent was refused, and how recently', async () => {
    const last_at = new Date(Date.now() - 5_000).toISOString();
    answer = () =>
      json({ agent: {}, refused_attempts: { count: 58, last_at } });
    const el = await paused();
    await waitUntil(() => text(el));
    expect(text(el)).to.match(
      /^Paused\. 58 attempts refused since, last \d s ago ?\.$/
    );
  });

  it('tells a quiet agent from an unknown one', async () => {
    answer = () => json({ agent: {}, refused_attempts: null });
    const quiet = await paused('decommissioned');
    await waitUntil(() => text(quiet));
    expect(text(quiet)).to.equal(
      'Decommissioned. Nothing has tried its keys since.'
    );
    answer = () => json({ detail: 'no' }, 500);
    const unknown = await paused();
    await waitUntil(() => stub.callCount > 1);
    await new Promise((done) => setTimeout(done, 50));
    expect(text(unknown)).to.equal('');
  });

  it('names a deleted key that something still tries', async () => {
    const last_refused_at = new Date(Date.now() - 120_000).toISOString();
    answer = () =>
      json([{ id: '1', name: 'CI key', refused_count: 1, last_refused_at }]);
    const el = await fixture<DeletedKeysInUse>(
      html`<deleted-keys-in-use></deleted-keys-in-use>`
    );
    await waitUntil(() => text(el));
    expect(text(el)).to.contain(
      'CI key was deleted, and something still tries it. 1 attempt refused since'
    );
  });

  it('reads times without a zone as UTC, and never counts backwards', () => {
    const now = new Date('2027-01-01T12:00:30Z');
    expect(sinceLast('2027-01-01T12:00:10', now)).to.equal('20 s ago');
    expect(sinceLast('2027-01-01T12:00:40Z', now)).to.equal('0 s ago');
  });
});
