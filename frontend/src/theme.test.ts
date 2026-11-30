import { expect } from '@open-wc/testing';

import { applyTheme } from './theme';

describe('applyTheme', () => {
  it('declares the colour scheme so forced dark modes leave the page alone', () => {
    const root = document.createElement('div');
    expect(applyTheme('dark', root)).to.be.true;
    expect(root.classList.contains('sl-theme-dark')).to.be.true;
    expect(root.style.colorScheme).to.equal('dark');

    expect(applyTheme('light', root)).to.be.false;
    expect(root.classList.contains('sl-theme-light')).to.be.true;
    expect(root.classList.contains('sl-theme-dark')).to.be.false;
    expect(root.style.colorScheme).to.match(/^(only light|light only)$/);
  });

  it('index.html says the console supports light and dark', async () => {
    const html = await (await fetch('/index.html')).text();
    expect(html).to.match(/<meta name="color-scheme" content="light dark">/);
  });
});
