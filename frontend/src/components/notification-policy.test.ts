import { expect, fixture, html } from '@open-wc/testing';
import './notification-policy';
import type { NotificationPolicyEditor } from './notification-policy';

describe('Notification order', () => {
  it('clears just one override without losing the saved kinds', async () => {
    const view = await fixture<NotificationPolicyEditor>(
      html`<notification-policy
        .value=${{ delays: { email: 40 }, alerts: { access: false } }}
      ></notification-policy>`
    );
    const email =
      view.shadowRoot!.querySelector<HTMLInputElement>('input[name=email]')!;
    email.value = '';
    email.dispatchEvent(new Event('change'));
    expect(view.value).to.deep.equal({ delays: {}, alerts: { access: false } });
    expect(view.shadowRoot!.textContent).to.include('No alert');
  });
});
