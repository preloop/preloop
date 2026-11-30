import { expect, fixture, html } from '@open-wc/testing';
import './compliance-card';
import type { ComplianceCard } from './compliance-card';
import { buildComplianceChecks } from '../utils/overview-compliance';

describe('compliance-card links', () => {
  it('names what the header link opens and deep-links each row to its setting', async () => {
    // protects=the Overview card leads to the page where the policy is set;
    // fails_when=the header still says "Settings" or a row links to the wrong
    // section; no_claim=layout and colours, owned by the Overview cards.
    const checks = buildComplianceChecks({
      discoveredNotOnboarded: 2,
      unapprovedExtensions: 1,
      outsideRequiredRunner: 1,
      budgetPolicies: [
        {
          subject_type: 'managed_agent',
          subject_id: 'a1',
          hard_limit_usd: 1,
          current_spend_usd: 2,
        },
      ],
      redactions: 3,
      policyBlocks: 4,
    });
    const el = await fixture<ComplianceCard>(
      html`<compliance-card .checks=${checks}></compliance-card>`
    );
    const root = el.shadowRoot!;
    const header = root.querySelector(
      '.card-head a.range'
    ) as HTMLAnchorElement;
    expect(header.textContent?.trim()).to.equal('Manage compliance');
    expect(header.getAttribute('href')).to.equal(
      '/console/settings/compliance'
    );
    const manage = (id: string) =>
      root
        .querySelector(`[data-check="${id}"] [data-manage]`)
        ?.getAttribute('href');
    expect(manage('not-onboarded')).to.equal(
      '/console/settings/compliance#policy-onboarding'
    );
    expect(manage('outside-runner')).to.equal(
      '/console/settings/compliance#policy-runner'
    );
    expect(manage('unapproved-extensions')).to.equal(
      '/console/settings/compliance#policy-extensions'
    );
    expect(manage('over-hard-budget')).to.equal(
      '/console/settings/compliance#policy-budgets'
    );
    expect(manage('redactions')).to.equal(
      '/console/settings/compliance#policy-redaction'
    );
    expect(manage('policy-blocks')).to.equal(
      '/console/settings/compliance#policy-blocks'
    );
    // The evidence link of the extensions row opens the out-of-policy list.
    expect(
      root
        .querySelector('[data-check="unapproved-extensions"] a.row-primary')
        ?.getAttribute('href')
    ).to.equal('/console/settings/compliance#out-of-policy');
  });
});
