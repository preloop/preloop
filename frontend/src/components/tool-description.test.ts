import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { ToolDescription } from './tool-description';
import './tool-description';

describe('tool-description', () => {
  it('keeps a short description on one line without a disclosure', async () => {
    const el = await fixture<ToolDescription>(
      html`<tool-description description="List records."></tool-description>`
    );
    expect(el.shadowRoot!.querySelector('button')).to.equal(null);
  });

  it('shows a disclosure for a clipped single line and removes it when it fits', async () => {
    const el = await fixture<ToolDescription>(
      html`<tool-description
        style="width: 3ch"
        description="List records"
      ></tool-description>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('button'));
    el.style.width = '40ch';
    await waitUntil(() => !el.shadowRoot!.querySelector('button'));
  });

  it('preserves HTML-wrapped instructions as inert text and names their disclosure', async () => {
    const el = await fixture<ToolDescription>(
      html`<tool-description
        .toolName=${'query_catalog'}
        .description=${'<p>Read the catalog.</p>\n<p>Use the cursor.</p>'}
      ></tool-description>`
    );
    const root = el.shadowRoot!;
    const button = root.querySelector('button')!;
    expect(button.getAttribute('aria-label')).to.include('query_catalog');
    button.click();
    await el.updateComplete;
    const body = root.querySelector('.markdown-body')!;
    expect(body.textContent).to.include('Read the catalog.');
    expect(body.querySelector('p')).to.equal(null);
  });

  it('opens formatted instructions without moving the row or loading third-party content', async () => {
    const description = [
      'Query the catalog. Additional instructions follow.',
      '- Set the `query` argument.\n- Limit the result count.',
      '```js\nreturn catalog.search();\n```',
      '<strong>Raw markup</strong> ![preview](https://example.com/image.png) [reference](https://example.com)',
      'Read the cursor before requesting another page. '.repeat(80),
    ].join('\n\n');
    const el = await fixture<ToolDescription>(
      html`<tool-description .description=${description}></tool-description>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('.preview')!.textContent).to.equal(
      'Query the catalog.'
    );
    const height = el.offsetHeight;
    root.querySelector('button')!.click();
    await el.updateComplete;
    expect(root.querySelector('dialog')!.open).to.equal(true);
    expect(el.offsetHeight).to.equal(height);
    const body = root.querySelector('.markdown-body')!;
    expect(body.querySelectorAll('li')).to.have.length(2);
    expect(body.querySelector('li code')!.textContent).to.equal('query');
    expect(body.querySelector('pre code')!.textContent).to.contain(
      'catalog.search'
    );
    expect(body.querySelector('strong, img, a, [src]')).to.equal(null);
    expect(body.scrollHeight).to.be.greaterThan(body.clientHeight);
    root.querySelector('dialog button')!.dispatchEvent(new MouseEvent('click'));
    expect(root.querySelector('dialog')!.open).to.equal(false);
  });
});
