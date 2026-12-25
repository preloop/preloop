import { expect } from '@open-wc/testing';
import type { SessionSummarySetting } from '../session-summary-api';
import { deriveAttentionItems } from './attention';

const off = {
  enabled: false,
  auto_disabled: true,
  can_edit: true,
  off_since: '2026-01-02T05:10:00.250Z',
  off_reason: 'the summary model did not answer 5 times in a row',
} as SessionSummarySetting;

const items = (
  sessionSummaries: SessionSummarySetting | null,
  fingerprint?: string
) =>
  deriveAttentionItems({
    sessionSummaries,
    dismissals: fingerprint
      ? [
          {
            item_id: 'session_summaries:off',
            fingerprint,
            reason: 'noted',
            snooze_until: null,
          } as never,
        ]
      : [],
  }).items;

describe('attention: session summaries', () => {
  it('raises one item that opens the setting', () => {
    const [item, ...rest] = items(off);
    expect(rest).to.deep.equal([]);
    expect(item.id).to.equal('session_summaries:off');
    expect(item.detail).to.contain('The summary model did not answer');
    expect(item.href).to.equal('/console/settings/account#session-summaries');
  });

  it('shares its dismissal with the Inbox row', () => {
    // console_inbox_notices.py builds the same milliseconds.
    const at = Date.UTC(2026, 0, 2, 5, 10, 0, 250);
    expect(items(off, `off:${at}`)).to.deep.equal([]);
    expect(items(off, `off:${at - 1}`)).to.have.length(1);
  });

  it('stays quiet for a choice, for others and while summaries are on', () => {
    expect(items(null)).to.deep.equal([]);
    expect(items({ ...off, auto_disabled: false })).to.deep.equal([]);
    expect(items({ ...off, can_edit: false })).to.deep.equal([]);
    expect(items({ ...off, enabled: true })).to.deep.equal([]);
  });
});
