import { expect, fixture, html } from '@open-wc/testing';
import { emulateMedia, setViewport } from '@web/test-runner-commands';

import './explained-value';
import './page-filters';
import type { PageFilters } from './page-filters';

describe('page-filters', () => {
  afterEach(() => setViewport({ width: 1280, height: 800 }));
  const mount = () =>
    fixture<PageFilters>(
      html`<page-filters
        .active=${1}
        .sorts=${[
          ['name', 'Name'],
          ['-name', 'Name descending'],
        ]}
        .sort=${'name'}
        ><button id="state">All states</button></page-filters
      >`
    );

  it('shows the controls in the row on a wide page', async () => {
    await setViewport({ width: 1280, height: 800 });
    const el = await mount();
    expect(el.querySelector('#state')!.getClientRects().length).to.equal(1);
    const toggle = el.shadowRoot!.querySelector('button');
    expect(toggle?.getClientRects().length ?? 0).to.equal(0);
  });

  it('keeps filters and sort behind one named button on a phone', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await mount();
    const state = el.querySelector('#state')!;
    expect(state.getClientRects().length).to.equal(0);
    const toggle = el.shadowRoot!.querySelector('button')!;
    expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    expect(toggle.getBoundingClientRect().height).to.be.at.least(44);
    toggle.click();
    await el.updateComplete;
    expect(toggle.getAttribute('aria-expanded')).to.equal('true');
    expect(state.getClientRects().length).to.equal(1);
    let sort = '';
    el.addEventListener('sort-change', (event) => {
      sort = (event as CustomEvent<string>).detail;
    });
    const select = el.shadowRoot!.querySelector('select')!;
    select.value = '-name';
    select.dispatchEvent(new Event('change'));
    expect(sort).to.equal('-name');
  });
});

describe('explained-value', () => {
  it('gives the reason by name, on focus and on click', async () => {
    await emulateMedia({ reducedMotion: 'reduce' });
    const el = await fixture(
      html`<explained-value
        value="$1.20+"
        reason="Some requests had no price."
      ></explained-value>`
    );
    const root = el.shadowRoot!;
    const target = root.querySelector<HTMLElement>('[aria-label]')!;
    expect(target.getAttribute('aria-label')).to.contain('$1.20+');
    expect(target.getAttribute('aria-label')).to.contain('no price');
    expect(target.tabIndex).to.equal(0);
    const tip = root.querySelector('sl-tooltip')!;
    target.focus();
    await tip.updateComplete;
    expect(tip.open).to.equal(true);
    target.click();
    await tip.updateComplete;
    expect(tip.open, 'a tap leaves it open').to.equal(true);
  });
});
