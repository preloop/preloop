import { expect, fixture, html } from '@open-wc/testing';
import { render } from 'lit';
import { recordStyles } from './record-list';

describe('Record headers', () => {
  it('keeps facts and filters in place when the reads finish independently', async () => {
    const host = await fixture<HTMLElement>(
      html`<div style="width: 700px"></div>`
    );
    const root = host.attachShadow({ mode: 'open' });
    const style = new CSSStyleSheet();
    style.replaceSync(recordStyles.cssText);
    root.adoptedStyleSheets = [style];
    const position = (ready: boolean) => {
      render(
        html`<div class="records-page">
          <dl class="record-facts">
            <div>
              <dt>Last check</dt>
              <dd>${ready ? 'No checks yet' : ''}</dd>
            </div>
            <div>
              <dt>Legal holds</dt>
              <dd>${ready ? '2' : ''}</dd>
            </div>
            <div>
              <dt>Purge window</dt>
              <dd>${ready ? 'Any hour UTC' : ''}</dd>
            </div>
            <div>
              <dt>Purge</dt>
              <dd>${ready ? 'Disabled' : ''}</dd>
            </div>
          </dl>
          <div class="record-tools">
            <input type="search" aria-label="Search" />
            <select aria-label="State">
              <option>Any state</option>
            </select>
            <button>Filters</button>
            <span class="record-count"
              >${ready ? '500 results' : html`<span class="pending-count"></span>`}</span
            >
          </div>
        </div>`,
        root
      );
      return Array.from(
        root.querySelectorAll('dt, select, button'),
        (el) => el.getBoundingClientRect().left
      );
    };
    expect(position(true)).to.deep.equal(position(false));
  });

  it('runs the hairline above the facts across the whole column', async () => {
    const host = await fixture<HTMLElement>(
      html`<div style="width: 1200px"></div>`
    );
    const root = host.attachShadow({ mode: 'open' });
    const style = new CSSStyleSheet();
    style.replaceSync(recordStyles.cssText);
    root.adoptedStyleSheets = [style];
    render(
      html`<div class="records-page">
        <dl class="record-facts">
          <div>
            <dt>Actor</dt>
            <dd>Example member</dd>
          </div>
          <div>
            <dt>Outcome</dt>
            <dd>Completed</dd>
          </div>
          <div>
            <dt>Record</dt>
            <dd>Example record</dd>
          </div>
        </dl>
      </div>`,
      root
    );
    const page = root.querySelector('.records-page')!.getBoundingClientRect();
    const facts = root.querySelector('.record-facts')!;
    expect(facts.getBoundingClientRect().width).to.equal(page.width);
    const columns = [...facts.querySelectorAll('dt')].map(
      (dt) => dt.getBoundingClientRect().left
    );
    // Facts still read as a compact group, not spread across 1200px.
    expect(columns[2] - columns[0]).to.be.at.most(36 * 16);
  });
});
