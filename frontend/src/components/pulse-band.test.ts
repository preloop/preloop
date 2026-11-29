import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './pulse-band.ts';
import type { PulseBand } from './pulse-band';

const body = (window: string) => ({
  window,
  bucket_seconds: 120,
  start: '2026-11-29T10:00:00Z',
  end: '2026-11-29T10:06:00Z',
  buckets: [
    { start: '2026-11-29T10:00:00Z', events: 4, failures: 0 },
    { start: '2026-11-29T10:02:00Z', events: 0, failures: 0 },
    { start: '2026-11-29T10:04:00Z', events: 9, failures: 3 },
  ],
  markers: [
    {
      kind: 'agent',
      key: 'a1',
      label: 'Release bot',
      first_seen: '2026-11-29T10:05:00Z',
      bucket: 2,
    },
  ],
  events_total: 13,
  failures_total: 3,
});

const reply = (status: number, payload: unknown) =>
  new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

describe('pulse-band', () => {
  let fetchStub: sinon.SinonStub;
  beforeEach(() => {
    localStorage.removeItem('overview_pulse_window');
    localStorage.setItem('accessToken', 'synthetic-access');
    fetchStub = sinon.stub(window, 'fetch');
  });
  afterEach(() => {
    fetchStub.restore();
    localStorage.removeItem('overview_pulse_window');
    localStorage.removeItem('accessToken');
  });

  it('draws both series on one axis, links bars, and marks a new agent', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) =>
      reply(
        200,
        body(
          new URL(String(input), location.origin).searchParams.get('window')!
        )
      )
    );
    const el = await fixture<PulseBand>(html`<pulse-band></pulse-band>`);
    await waitUntil(() => el.shadowRoot!.querySelector('.bars'), 'no bars');
    const root = el.shadowRoot!;
    expect(String(fetchStub.firstCall.args[0])).to.contain(
      '/audit-logs/pulse?window=1h'
    );
    const events = root.querySelector('.bars.events')!;
    const failures = root.querySelector('.bars.failures')!;
    // Same bucket count, so the same horizontal scale.
    expect(events.children.length).to.equal(3);
    expect(failures.children.length).to.equal(3);
    // Only buckets with a count are links.
    expect(events.querySelectorAll('a').length).to.equal(2);
    const failureLink = failures.querySelector('a')!;
    // The list item wraps the link; the link keeps its own role.
    expect(failureLink.hasAttribute('role')).to.be.false;
    expect(failureLink.parentElement!.getAttribute('role')).to.equal(
      'listitem'
    );
    expect(failureLink.getAttribute('aria-label')).to.contain(
      '3 failed or denied'
    );
    const params = new URL(failureLink.getAttribute('href')!, 'http://x')
      .searchParams;
    expect(params.get('since')).to.equal('2026-11-29T10:04:00.000Z');
    expect(params.getAll('outcome')).to.include('failed');
    const mark = root.querySelector('.marker')!;
    expect(mark.textContent).to.contain('New agent: Release bot');
    expect(mark.getAttribute('href')).to.equal('/console/agents/a1');
  });

  it('switches window, remembers it, and asks once more', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) =>
      reply(
        200,
        body(
          new URL(String(input), location.origin).searchParams.get('window')!
        )
      )
    );
    const el = await fixture<PulseBand>(html`<pulse-band></pulse-band>`);
    await waitUntil(() => el.shadowRoot!.querySelector('.bars'), 'no bars');
    (el as any).setWindow('7d');
    await waitUntil(() => fetchStub.callCount === 2, 'no second request');
    expect(String(fetchStub.secondCall.args[0])).to.contain('window=7d');
    expect(localStorage.getItem('overview_pulse_window')).to.equal('7d');
  });

  it('says it is quiet rather than drawing empty bars', async () => {
    fetchStub.resolves(
      reply(200, {
        ...body('1h'),
        buckets: [],
        markers: [],
        events_total: 0,
        failures_total: 0,
      })
    );
    const el = await fixture<PulseBand>(html`<pulse-band></pulse-band>`);
    await waitUntil(
      () => el.shadowRoot!.querySelector('.quiet'),
      'no quiet line'
    );
    expect(el.shadowRoot!.querySelector('.bars')).to.not.exist;
    expect(el.shadowRoot!.textContent).to.contain('no events in the last hour');
  });

  it('hides itself from a viewer without audit access', async () => {
    fetchStub.resolves(reply(403, { detail: 'forbidden' }));
    const el = await fixture<PulseBand>(html`<pulse-band></pulse-band>`);
    await waitUntil(() => el.hidden, 'not hidden');
    expect(getComputedStyle(el).display).to.equal('none');
  });

  it('states a failed load in one line', async () => {
    fetchStub.resolves(reply(500, {}));
    const el = await fixture<PulseBand>(html`<pulse-band></pulse-band>`);
    await waitUntil(
      () => el.shadowRoot!.querySelector('.problem'),
      'no problem line'
    );
  });
});
