import { html, fixture, expect } from '@open-wc/testing';

import './governance-rule-set-editor';

describe('Describe a rule from a tool', () => {
  it('offers the AI rule author pre-scoped to the MCP tool', async () => {
    const el = await fixture(
      html`<governance-rule-set-editor
        toolName="stripe_api_write"
        serverName="stripe"
        .workflows=${[]}
        .features=${{}}
      ></governance-rule-set-editor>`
    );
    let detail: any = null;
    document.addEventListener(
      'describe-rule',
      ((e: CustomEvent) => (detail = e.detail)) as EventListener,
      { once: true }
    );
    const button = el.shadowRoot!.querySelector(
      '[data-testid="describe-tool-rule"]'
    ) as HTMLElement;
    expect(button.textContent).to.contain('Write a rule for this tool');
    button.click();
    expect(detail).to.deep.equal({
      serverName: 'stripe',
      toolName: 'stripe_api_write',
      freeFormCode: false,
    });
  });

  it('is not offered for built-in tools', async () => {
    const el = await fixture(
      html`<governance-rule-set-editor
        toolName="bash"
        .workflows=${[]}
        .features=${{}}
      ></governance-rule-set-editor>`
    );
    expect(el.shadowRoot!.querySelector('[data-testid="describe-tool-rule"]'))
      .to.not.exist;
  });
});
