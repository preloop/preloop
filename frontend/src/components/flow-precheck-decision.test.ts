import { expect, fixture, fixtureCleanup, html } from '@open-wc/testing';

import './flow-precheck-decision';
import type { FlowPrecheckDecision } from './flow-precheck-decision';
import type { PrecheckDocument } from '../utils/flow-precheck';

/**
 * Item URLs in a pre-check decision are tracker data (a commit status
 * `target_url` is free text), so only http(s) and same-origin paths may
 * become links; anything else renders as plain text.
 */
describe('flow-precheck-decision item links', () => {
  afterEach(() => fixtureCleanup());

  async function render(urls: string[]): Promise<FlowPrecheckDecision> {
    const document: PrecheckDocument = {
      decision: 'run',
      reason: 'matched',
      run_if: 'any',
      checks: {
        ci: {
          type: 'commit_status',
          matched: true,
          count: urls.length,
          items: urls.map((url, index) => ({
            number: index + 1,
            title: `Item ${index + 1}`,
            url,
            reasons: ['failing_status'],
          })),
        },
      },
    };
    const el = await fixture<FlowPrecheckDecision>(
      html`<flow-precheck-decision
        .document=${document}
      ></flow-precheck-decision>`
    );
    await el.updateComplete;
    return el;
  }

  it('links http(s) and same-origin URLs', async () => {
    const el = await render([
      'https://example.com/acme/app/pull/1',
      '/console/flows/flow-1',
    ]);
    const links = el.shadowRoot!.querySelectorAll('[data-precheck-item] a');
    expect(links.length).to.equal(2);
    expect(links[0].getAttribute('href')).to.equal(
      'https://example.com/acme/app/pull/1'
    );
  });

  it('renders javascript:, data: and protocol-relative URLs as text', async () => {
    const el = await render([
      'javascript:alert(1)',
      ' JavaScript:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      '//evil.example.com/x',
    ]);
    const items = el.shadowRoot!.querySelectorAll('[data-precheck-item]');
    expect(items.length).to.equal(4);
    expect(
      el.shadowRoot!.querySelectorAll('[data-precheck-item] a').length
    ).to.equal(0);
    expect(items[0].textContent).to.contain('Item 1');
  });
});
