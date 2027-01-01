import { expect, fixture, html } from '@open-wc/testing';
import { notificationReceipts } from './notification-receipts';

describe('Personal delivery receipts', () => {
  for (const [state, label] of Object.entries({
    registered: 'The agent will be notified',
    delivered: 'Agent notification delivered',
    failed: 'Agent notification not delivered',
    retrying: 'Retrying',
  })) {
    it(`separates agent delivery (${state}) from reviewer channels`, async () => {
      const view = await fixture(
        html`<section>
          ${notificationReceipts({
            wake_state: state,
          })}
        </section>`
      );
      expect(view.textContent).to.contain(label);
      expect(view.textContent).not.to.contain('Notifications for you');
    });
  }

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

  it('distinguishes summary inclusion from an individual send', async () => {
    const view = await fixture(
      html`<section>
        ${notificationReceipts({
          delivery: [
            { channel: 'email', state: 'pending', reason: 'summary' },
            { channel: 'mobile_push', state: 'sent', reason: 'summary' },
          ],
        })}
      </section>`
    );
    expect(view.textContent).to.contain('Email · queued for summary');
    expect(view.textContent).to.contain('Push · sent in summary');
  });
});
