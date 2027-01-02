import { expect, fixture, html } from '@open-wc/testing';
import type { ConsoleSession } from '../console-session';
import { evidenceRow } from './extension-evidence';

describe('extension evidence coverage', () => {
  const row = (reasons: string[]) => ({
    id: 'device',
    fingerprint: 'e'.repeat(64),
    collector_version: '1.1.0-rc.3',
    completeness: 'partial' as const,
    reasons,
    reported_at: new Date().toISOString(),
  });
  const text = async (reasons: string[]): Promise<string> =>
    (
      await fixture(
        html`<div>${evidenceRow(row(reasons), {} as ConsoleSession)}</div>`
      )
    ).textContent!.replace(/\s+/g, ' ');

  it('explains a collector failure with its local check', async () => {
    const shown = await text(['unavailable']);
    expect(shown).to.contain('could not finish checking');
    expect(shown).to.contain('preloop agents discover --inventory');
  });

  it('leaves out a command the reason does not have', async () => {
    expect(await text(['extension_symlink'])).not.to.contain('undefined');
  });
});
