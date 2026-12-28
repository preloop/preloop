import { expect } from '@open-wc/testing';
import { extensionRow } from '../test-helpers/extension-row';
import {
  groupTitle,
  happened,
  reviewReason,
  stepOf,
  unreadPart,
  type DiscoveryEvidence,
} from './extension-step';

describe('the next step of an extension', () => {
  const text = (
    state: 'partial' | 'none',
    change: Partial<DiscoveryEvidence['text']> = {}
  ): Partial<DiscoveryEvidence> => ({
    text: {
      state,
      stored: 0,
      entries: 3,
      withheld: 0,
      reason: null,
      ...change,
    } as DiscoveryEvidence['text'],
  });

  it('decides one exact version that can be read here', () => {
    expect(stepOf(extensionRow(1))).to.equal('decide');
    expect(stepOf(extensionRow(1, { change: 'new' }))).to.equal('decide');
  });

  it('asks first when part of the version cannot be read', () => {
    for (const state of ['partial', 'none'] as const) {
      const row = extensionRow(1, text(state));
      expect(stepOf(row)).to.equal('confirm');
      expect(unreadPart(row)).not.to.equal('');
    }
    expect(
      unreadPart(
        extensionRow(1, text('partial', { withheld: 2, reason: 'withheld' }))
      )
    ).to.contain('2 of 3 files cannot be read here');
    expect(
      unreadPart(
        extensionRow(1, { ...text('none'), extension_kind: 'mcp_server' })
      )
    ).to.contain('has no text to read');
  });

  it('leaves what has no single exact version to its own page', () => {
    for (const evidence of [
      { open_versions: 2, content_hash: null },
      { change: 'unreadable', content_hash: null, missing_hash: true },
      { evidence_only: true },
      { extension_kind: 'agent' },
      { text: undefined },
      { decision_revision: undefined },
    ] as Partial<DiscoveryEvidence>[])
      expect(
        stepOf(extensionRow(1, evidence)),
        JSON.stringify(evidence)
      ).to.equal('review');
    expect(stepOf(extensionRow(1, {}, { eligible: false }))).to.equal('review');
    expect(
      reviewReason(extensionRow(1, { open_versions: 2, content_hash: null }))
    ).to.contain('2 different versions');
    expect(
      reviewReason(
        extensionRow(1, { change: 'unreadable', missing_hash: true })
      )
    ).to.contain('could not read its content');
  });

  it('dates a change by the change, and says when that is not known', () => {
    expect(happened(extensionRow(1)).at).to.equal('2026-01-03T10:00:00Z');
    const unknown = happened(extensionRow(1, { changed_at: null }));
    expect(unknown.at).to.equal('2026-01-02T10:00:00Z');
    expect(unknown.text).to.match(/^after /);
    expect(unknown.title).to.contain('exact date was not recorded');
    expect(happened(extensionRow(1, { change: 'new' })).at).to.equal(
      '2026-01-01T10:00:00Z'
    );
  });

  it('says that a publisher is what the extension names itself', () => {
    expect(
      groupTitle({ key: 'k', kind: 'publisher', label: 'Example' })
    ).to.equal('Names Example as its publisher');
  });
});
