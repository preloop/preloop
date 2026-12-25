import { expect, fixture, html } from '@open-wc/testing';
import { LitElement, css, html as litHtml } from 'lit';
import { customElement } from 'lit/decorators.js';
import { pageFrameStyles, selectArrowStyles } from './page-frame';
import { settingsStyles } from '../views/authed/settings/settings-sections';

/**
 * A native select in a card used to keep the browser's own box and arrow
 * beside the styled selects of the page bar. A page with the frame gives a
 * card's select the class `page-select`; a component with a box of its own
 * takes the arrow alone.
 */
@customElement('test-page-select')
class TestPageSelect extends LitElement {
  static styles = [pageFrameStyles];
  render() {
    return litHtml`<section class="card">
      <select class="page-select" aria-label="Period">
        <option>December</option>
      </select>
    </section>`;
  }
}

@customElement('test-frame-select')
class TestFrameSelect extends LitElement {
  static styles = [pageFrameStyles];
  render() {
    return litHtml`<div class="page-bar">
      <select aria-label="State"><option>All states</option></select>
    </div>`;
  }
}

@customElement('test-arrow-select')
class TestArrowSelect extends LitElement {
  static styles = [
    css`
      select {
        min-height: 34px;
        padding: 0 12px;
        background: rgb(10, 20, 30);
        ${selectArrowStyles}
      }
    `,
  ];
  render() {
    return litHtml`<select aria-label="Key state">
      <option>Active</option>
    </select>`;
  }
}

@customElement('test-settings-select')
class TestSettingsSelect extends LitElement {
  static styles = [settingsStyles];
  render() {
    return litHtml`<div class="settings-controls">
      <input type="search" aria-label="Search" />
      <select aria-label="Key state"><option>Active</option></select>
    </div>`;
  }
}

function select(element: LitElement): CSSStyleDeclaration {
  return getComputedStyle(element.shadowRoot!.querySelector('select')!);
}

describe('the console look of a native select', () => {
  it('draws a select in a card as the page bar draws its own', async () => {
    const outside = await fixture<TestPageSelect>(
      html`<test-page-select></test-page-select>`
    );
    const inside = await fixture<TestFrameSelect>(
      html`<test-frame-select></test-frame-select>`
    );
    const a = select(outside);
    const b = select(inside);

    expect(a.appearance).to.equal('none');
    expect(a.backgroundImage).to.contain('data:image/svg+xml');
    for (const property of [
      'height',
      'paddingLeft',
      'paddingRight',
      'borderTopWidth',
      'borderTopLeftRadius',
      'backgroundImage',
      'backgroundPositionX',
      'backgroundSize',
      'backgroundRepeat',
      'fontSize',
    ] as const) {
      expect(a[property], property).to.equal(b[property]);
    }
    expect(a.height).to.equal('32px');
  });

  it('keeps the arrow when the box above it sets a background', async () => {
    const element = await fixture<TestArrowSelect>(
      html`<test-arrow-select></test-arrow-select>`
    );
    const style = select(element);

    expect(style.appearance).to.equal('none');
    expect(style.backgroundColor).to.equal('rgb(10, 20, 30)');
    expect(style.backgroundImage).to.contain('data:image/svg+xml');
    expect(style.backgroundRepeat).to.equal('no-repeat');
    // Room for the arrow, so a long option does not run under it.
    expect(style.paddingRight).to.equal('28px');
    expect(style.minHeight).to.equal('34px');
  });

  it('gives the select of a settings toolbar the arrow and its own height', async () => {
    const element = await fixture<TestSettingsSelect>(
      html`<test-settings-select></test-settings-select>`
    );
    const style = select(element);
    const search = getComputedStyle(
      element.shadowRoot!.querySelector('input')!
    );

    expect(style.appearance).to.equal('none');
    expect(style.backgroundImage).to.contain('data:image/svg+xml');
    expect(style.paddingRight).to.equal('28px');
    expect(style.minHeight).to.equal(search.minHeight);
  });
});
