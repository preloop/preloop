/**
 * #2823: the boot overlay (index.html, public/app-loading.js) fades out over
 * a console that is already drawing. Its prompt, a ">" and a block cursor,
 * must not fade with it, or a dimmed ">█" sits over the middle of the page.
 */
import { expect } from '@open-wc/testing';

async function bootStyles(): Promise<HTMLStyleElement> {
  const page = await (await fetch('/index.html')).text();
  const doc = new DOMParser().parseFromString(page, 'text/html');
  const css = Array.from(doc.querySelectorAll('style'))
    .map((style) => style.textContent || '')
    .find((text) => text.includes('#app-loading'));
  expect(css, 'index.html styles the boot overlay').to.be.a('string');
  const style = document.createElement('style');
  style.textContent = css!;
  document.head.append(style);
  return style;
}

describe('boot overlay', () => {
  let style: HTMLStyleElement;
  let overlay: HTMLDivElement;

  beforeEach(async () => {
    style = await bootStyles();
    overlay = document.createElement('div');
    overlay.id = 'app-loading';
    document.body.append(overlay);
  });

  afterEach(() => {
    overlay.remove();
    style.remove();
  });

  it('shows the prompt while the console loads', () => {
    expect(getComputedStyle(overlay, '::before').content).to.contain('>');
    expect(getComputedStyle(overlay, '::after').content).to.not.equal('none');
  });

  it('drops the prompt at once when it starts to fade', () => {
    overlay.classList.add('fade-out');
    expect(getComputedStyle(overlay, '::before').content).to.equal('none');
    expect(getComputedStyle(overlay, '::after').content).to.equal('none');
    expect(getComputedStyle(overlay).pointerEvents).to.equal('none');
  });
});
