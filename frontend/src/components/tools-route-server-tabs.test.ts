import { expect, fixture, html } from '@open-wc/testing';
import { serverTabs } from './tools-route';

describe('server page navigation (#3357)', () => {
  it('names each destination once', async () => {
    const el = await fixture(
      html`<div>
        ${serverTabs(new URLSearchParams(), 'srv-1', 'tools', true)}
      </div>`
    );
    const labels = Array.from(el.querySelectorAll('a')).map((a) =>
      a.textContent!.trim()
    );
    expect(new Set(labels).size).to.equal(labels.length);
    expect(labels).to.include('All rules');
  });
});
