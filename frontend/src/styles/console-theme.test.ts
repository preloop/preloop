import { expect, fixture, html, nextFrame } from '@open-wc/testing';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import shoelaceLight from '@shoelace-style/shoelace/dist/themes/light.css?inline';
import shoelaceDark from '@shoelace-style/shoelace/dist/themes/dark.css?inline';
import consoleSurfaces from './console-surfaces.css?inline';
import consoleStyles from './console-styles.css?inline';

/** Slotted icons inherit through the button's shadow tree, not its host. */
describe('empty-state button themes', () => {
  const sheets: HTMLStyleElement[] = [];
  before(() => {
    for (const css of [
      shoelaceLight,
      shoelaceDark,
      consoleSurfaces,
      consoleStyles,
    ]) {
      const style = document.createElement('style');
      style.textContent = css;
      document.head.append(style);
      sheets.push(style);
    }
  });
  after(() => sheets.forEach((sheet) => sheet.remove()));

  function contrast(a: string, b: string) {
    function luminance(rgb: string) {
      const [r, g, blue] = rgb.match(/\d+/g)!.map((part) => {
        const c = Number(part) / 255;
        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * r + 0.7152 * g + 0.0722 * blue;
    }
    const [low, high] = [luminance(a), luminance(b)].sort((x, y) => x - y);
    return (high + 0.05) / (low + 0.05);
  }

  for (const theme of ['light', 'dark']) {
    it(`keeps actions, chart lines and help legible in ${theme}`, async () => {
      const wrapper = await fixture<HTMLDivElement>(html`
        <div
          class="sl-theme-${theme}"
          style="color:var(--console-chart);background:var(--console-surface-raised)"
        >
          <sl-button variant="primary">Save</sl-button>
          <sl-input
            label="Title"
            help-text="Use a descriptive name."
          ></sl-input>
        </div>
      `);
      const button = wrapper.querySelector('sl-button')!;
      const field = wrapper.querySelector('sl-input')!;
      const root = wrapper.attachShadow({ mode: 'open' });
      const sheet = document.createElement('style');
      sheet.textContent = consoleStyles;
      root.append(sheet, button, field);
      await Promise.all([button.updateComplete, field.updateComplete]);
      const action = getComputedStyle(
        button.shadowRoot!.querySelector('[part~="base"]')!
      );
      const help = getComputedStyle(
        field.shadowRoot!.querySelector('[part~="form-control-help-text"]')!
      );
      const surface = getComputedStyle(wrapper);
      expect(contrast(action.color, action.backgroundColor)).to.be.at.least(
        4.5
      );
      expect(contrast(help.color, surface.backgroundColor)).to.be.at.least(4.5);
      expect(contrast(surface.color, surface.backgroundColor)).to.be.at.least(
        3
      );
      expect(help.fontSize).to.equal('14px');
      expect(help.lineHeight).to.equal('20px');
    });
  }

  it('keeps prefix and suffix icons on the button foreground through theme changes', async () => {
    const wrapper = await fixture<HTMLDivElement>(html`
      <div class="sl-theme-light">
        <div class="empty-state">
          <sl-icon name="diagram-3"></sl-icon>
          <sl-button variant="primary">
            <sl-icon slot="prefix" name="plus-lg"></sl-icon>
            Create item
            <sl-icon slot="suffix" name="arrow-right"></sl-icon>
          </sl-button>
        </div>
      </div>
    `);
    const button = wrapper.querySelector('sl-button')!;
    await button.updateComplete;
    for (const theme of ['light', 'dark', 'light']) {
      wrapper.className = `sl-theme-${theme}`;
      await nextFrame();
      const foreground = getComputedStyle(
        button.shadowRoot!.querySelector('[part~="base"]')!
      ).color;
      for (const icon of button.querySelectorAll('sl-icon')) {
        expect(getComputedStyle(icon).color, `${theme} ${icon.slot}`).to.equal(
          foreground
        );
        expect(getComputedStyle(icon).marginBottom).to.equal('0px');
      }
      expect(
        getComputedStyle(wrapper.querySelector('.empty-state > sl-icon')!)
          .fontSize
      ).to.equal('24px');
    }
  });
});
