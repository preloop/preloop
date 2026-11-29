import { expect } from '@open-wc/testing';
import {
  axisTicks,
  isPulseWindow,
  markerHref,
  markerText,
  placeMarkers,
  pulseSliceHref,
  type PulseMarker,
} from './audit-pulse';

const marker = (
  bucket: number,
  label = `m${bucket}`,
  kind: PulseMarker['kind'] = 'agent'
): PulseMarker => ({
  kind,
  key: `id-${label}`,
  label,
  first_seen: '2026-11-29T10:00:00Z',
  bucket,
});

describe('audit-pulse', () => {
  it('links a bar to exactly its bucket on the Audit page', () => {
    const href = pulseSliceHref(
      { start: '2026-11-29T10:02:00Z', events: 3, failures: 1 },
      120,
      'events'
    );
    const params = new URL(href, 'http://x').searchParams;
    expect(params.get('since')).to.equal('2026-11-29T10:02:00.000Z');
    expect(params.get('until')).to.equal('2026-11-29T10:04:00.000Z');
    expect(params.getAll('outcome')).to.deep.equal([]);
  });

  it('adds the failure outcomes to a failures bar', () => {
    const href = pulseSliceHref(
      { start: '2026-11-29T10:02:00', events: 3, failures: 1 },
      120,
      'failures'
    );
    const params = new URL(href, 'http://x').searchParams;
    // A value without an offset is UTC, as the server sends it.
    expect(params.get('since')).to.equal('2026-11-29T10:02:00.000Z');
    // Every status the server counts as a failure, not only the card's four.
    expect(params.getAll('outcome')).to.include.members([
      'failed',
      'failure',
      'error',
      'upstream_error',
      'deny',
      'denied',
      'budget_denied',
    ]);
    expect(params.get('outcome_match')).to.equal('any');
  });

  it('names markers and links agents and flows to their pages', () => {
    const data = {
      buckets: [{ start: '2026-11-29T10:00:00Z', events: 1, failures: 1 }],
      bucket_seconds: 120,
    };
    expect(markerText(marker(0, 'Release bot'))).to.equal(
      'New agent: Release bot'
    );
    expect(markerHref(marker(0, 'a'), data)).to.equal('/console/agents/id-a');
    expect(markerHref(marker(0, 'f', 'flow'), data)).to.equal(
      '/console/flows/id-f'
    );
    const errorHref = markerHref(marker(0, 'e', 'error_type'), data);
    expect(errorHref).to.contain('outcome=failed');
  });

  it('puts close markers in a second lane and folds the rest into +N', () => {
    const placed = placeMarkers(
      [marker(10), marker(10), marker(11), marker(40)],
      48,
      960
    );
    expect(placed.map((p) => p.lane)).to.deep.equal([0, 1, 0]);
    expect(placed[1].more.map((m) => m.label)).to.deep.equal(['m11']);
    expect(placed[2].marker.label).to.equal('m40');
    // Near the right edge a label grows leftwards instead of overflowing.
    expect(placed[2].alignEnd).to.be.true;
    expect(placed[0].alignEnd).to.be.false;
  });

  it('places nothing for an empty window', () => {
    expect(placeMarkers([marker(0)], 0, 800)).to.deep.equal([]);
    expect(placeMarkers([], 30, 800)).to.deep.equal([]);
  });

  it('labels five ticks and ends on now', () => {
    const ticks = axisTicks({
      window: '1h',
      start: '2026-11-29T10:00:00Z',
      end: '2026-11-29T11:00:00Z',
    });
    expect(ticks.map((t) => t.left)).to.deep.equal([0, 25, 50, 75, 100]);
    expect(ticks[4].label).to.equal('now');
  });

  it('accepts only the four windows', () => {
    expect(isPulseWindow('7d')).to.be.true;
    expect(isPulseWindow('30d')).to.be.false;
  });
});
