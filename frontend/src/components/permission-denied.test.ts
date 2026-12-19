import { expect, fixture, html } from '@open-wc/testing';

import './permission-denied';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';

describe('PermissionDenied', () => {
  afterEach(() => resetConsolePreferencesForTest());

  async function label(): Promise<string> {
    const el = await fixture(html`<permission-denied></permission-denied>`);
    return el.shadowRoot!.querySelector('sl-button')!.textContent!.trim();
  }

  it('leads Home in the new frame', async () => {
    setNewConsoleForTest(true);
    expect(await label()).to.equal('Go Home');
  });

  it("keeps today's words in the old frame", async () => {
    setNewConsoleForTest(false);
    expect(await label()).to.equal('Back to Overview');
  });
});
