// These checks fail on purpose. failed-check-values.browser.test.mjs runs them.
import { expect } from '@open-wc/testing';

describe('failed checks', () => {
  it('holds an element', () => {
    const button = document.createElement('button');
    button.dataset.held = '1';
    expect(button).to.be.null;
  });

  it('holds a list of elements', () => {
    expect([document.createElement('p')]).to.be.empty;
  });

  it('holds plain values', () => {
    expect({ count: 1 }).to.deep.equal({ count: 2 });
  });

  it('passes', () => {
    expect(document.querySelector('nav')).to.be.null;
  });
});
