import { expect } from '@open-wc/testing';
import {
  discoveryCoverageText,
  discoveryRowLines,
  discoveryScheduleText,
  findingAgeText,
  reportCoverageText,
} from './discovery-freshness';

const NOW = new Date('2026-12-03T12:00:00Z');

describe('discovery freshness copy', () => {
  it('names the last successful scan, its trigger and the next attempt', () => {
    expect(
      discoveryScheduleText(
        {
          result: 'reported',
          last_success: '2026-12-03T11:57:00Z',
          next_attempt: '2026-12-04T11:00:00Z',
          trigger: 'change',
        },
        NOW
      )
    ).to.equal('Last scan 3m ago, after a change · next in 23h');
  });

  it('says when no scan has succeeded and when discovery is off', () => {
    expect(
      discoveryScheduleText(
        {
          result: 'failed; retry scheduled',
          next_attempt: '2026-12-03T12:04:00Z',
        },
        NOW
      )
    ).to.equal('No successful scan yet · next in 4m');
    expect(
      discoveryScheduleText({ result: 'disabled on device' }, NOW)
    ).to.equal('Discovery off on this device');
  });

  it('describes scope without paths and names incomplete kinds', () => {
    expect(
      discoveryCoverageText({
        profiles: 'current',
        project_roots: 0,
        partial_kinds: [],
      })
    ).to.equal('Scanned: runner user, no project roots');
    expect(
      discoveryCoverageText({
        profiles: 'all_users',
        project_roots: 2,
        partial_kinds: ['skill', 'mcp_server'],
      })
    ).to.equal(
      'Scanned: all user profiles, 2 project roots · incomplete: skills, MCP servers'
    );
  });

  it('gives a finding its age', () => {
    expect(findingAgeText('2026-12-03T09:00:00Z', NOW)).to.equal('Open for 3h');
    expect(findingAgeText('2026-12-03T11:59:40Z', NOW)).to.equal(
      'Open for under a minute'
    );
  });

  it('states the confidence of the latest report', () => {
    expect(
      reportCoverageText({
        completeness: 'partial',
        partial_kinds: ['skill'],
        reasons: ['extension_symlink'],
      })
    ).to.equal(
      'Partial: skills not fully listed. Other kinds are complete, so their removals count.'
    );
    expect(
      reportCoverageText({
        completeness: 'partial',
        partial_kinds: null,
        reasons: [],
      })
    ).to.equal(
      'Partial: the report did not list every kind, so nothing absent from it counts as removed.'
    );
    // Partial for a reason outside the extension lists (an unreadable
    // managed policy, say): every kind was listed, so removals counted.
    expect(
      reportCoverageText({
        completeness: 'partial',
        partial_kinds: [],
        reasons: [],
      })
    ).to.equal(
      'Partial for another reason. Every extension kind was fully listed, so removals count.'
    );
    expect(
      reportCoverageText({ completeness: 'complete', reasons: [] })
    ).to.equal('Complete');
    expect(
      reportCoverageText({ completeness: 'unknown', reasons: [] })
    ).to.equal('Unknown: the collector predates coverage reporting');
  });

  it('fits the runner row in short lines', () => {
    expect(
      discoveryRowLines(
        {
          result: 'reported',
          last_success: '2026-12-03T11:58:00Z',
          next_attempt: '2026-12-04T10:00:00Z',
          coverage: {
            profiles: 'current',
            project_roots: 1,
            partial_kinds: ['skill'],
          },
        },
        NOW
      )
    ).to.deep.equal([
      'Discovery scan 2m ago',
      'Next in 22h',
      '1 project root',
      'Skills partial',
    ]);
    expect(
      discoveryRowLines({ result: 'disabled on device' }, NOW)
    ).to.deep.equal(['Discovery off']);
  });
});
