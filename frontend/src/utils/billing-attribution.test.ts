import { expect } from '@open-wc/testing';
import { render } from 'lit';
import {
  billingAttribution,
  renderBillingAttribution,
} from './billing-attribution';
import { billingStatusLabel } from './billing-status';

describe('billing display contracts', () => {
  it('names the captured resolved path and model, never inferring from an alias', () => {
    expect(billingAttribution({ billing_path: 'allowance' })).to.equal(
      'Billed to: allowance'
    );
    expect(
      billingAttribution({
        billing_path: 'your_key',
        billing_model_name: 'Own example',
        billing_model_id: 'model-1',
      })
    ).to.equal('Billed to: your key (Own example)');
    expect(billingAttribution({ billing_path: 'subscription' })).to.equal(
      'Billed to: subscription'
    );
    expect(
      billingAttribution({ model_alias: 'hosted-looking-alias' })
    ).to.equal('Billing path not recorded');
  });
  it('links the model name and keeps the id only as a fallback (#2815)', () => {
    const id = '00000000-0000-4000-8000-000000000001';
    const host = document.createElement('p');
    render(
      renderBillingAttribution({
        billing_path: 'your_key',
        billing_model_name: 'Own example',
        billing_model_id: id,
      }),
      host
    );
    const link = host.querySelector('a')!;
    expect(link.textContent).to.equal('Own example');
    expect(link.getAttribute('href')).to.equal(`/console/ai-models/${id}`);
    expect(host.textContent).not.to.contain(id);
    expect(
      billingAttribution({ billing_path: 'your_key', billing_model_id: id })
    ).to.equal(`Billed to: your key (${id})`);
  });
  it('replaces provider codes with human status labels', () => {
    expect(
      ['trialing', 'active', 'past_due', 'pending_cancellation'].map(
        billingStatusLabel
      )
    ).to.deep.equal([
      'Trial',
      'Active',
      'Payment overdue',
      'Pending cancellation',
    ]);
    expect(billingStatusLabel('unknown_status')).to.equal('Unknown status');
  });
});
