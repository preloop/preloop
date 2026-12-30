import { expect, fixture, html } from '@open-wc/testing';
import { notificationReceipts } from './notification-receipts';

describe('Personal delivery receipts', () => {
  it('distinguishes a delivery from an opt-out and a retry', async () => {
    const view = await fixture(
      html`<section>
        ${notificationReceipts({
          delivery: [
            { channel: 'email', state: 'sent', reason: null },
            { channel: 'mobile_push', state: 'skipped', reason: 'off' },
            { channel: 'mattermost', state: 'retrying', reason: 'provider' },
          ],
        })}
      </section>`
    );
    expect(view.textContent).to.contain('Email · sent');
    expect(view.textContent).to.contain('Push · off');
    expect(view.textContent).to.contain('Mattermost · retrying');
    expect(view.textContent).not.to.contain('provider');
  });
});
