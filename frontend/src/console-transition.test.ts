import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { resetInputModalityForTests } from './utils/input-modality';
import {
  enterConsolePage,
  consolePanelMotion,
  navigateConsoleOutlet,
} from './console-transition';

describe('Console navigation motion', () => {
  let outlet: HTMLElement;
  let shell: HTMLElement;
  let media: MediaQueryList;
  let stop: (() => void) | undefined;
  const page = (name: string): HTMLElement => {
    const heading = document.createElement('h1');
    heading.textContent = name;
    return heading;
  };

  beforeEach(async () => {
    shell = await fixture(
      html`<section>
        <nav>Still</nav>
        <div><h1>Old</h1></div>
      </section>`
    );
    outlet = shell.querySelector('div')!;
    media = Object.assign(new EventTarget(), {
      matches: false,
    }) as MediaQueryList;
    sinon.stub(window, 'matchMedia').returns(media);
    document.dispatchEvent(new Event('pointerdown'));
  });
  afterEach(() => {
    stop?.();
    sinon.restore();
  });

  it('scopes the 180ms rise to the outlet, disables root motion and never animates refreshes', async () => {
    const nav = shell.firstElementChild;
    const spy = sinon.spy(document, 'startViewTransition');
    const next = page('Agents');
    stop = navigateConsoleOutlet(outlet, next);
    expect(outlet.style.viewTransitionName).to.equal('');
    expect(next.style.viewTransitionName).to.equal('console-content');
    expect(document.head.textContent)
      .to.include('translateY(8px)')
      .and.include('180ms ease-out')
      .and.include('view-transition-name: none')
      .and.include('prefers-reduced-motion');
    expect(consolePanelMotion.cssText)
      .to.include('--console-motion-duration')
      .and.include('0ms');
    await waitUntil(() => outlet.contains(next));
    next.textContent = 'Refresh';
    await waitUntil(() => !next.style.viewTransitionName);
    expect(spy.calledOnce).to.be.true;
    expect(shell.firstElementChild).to.equal(nav);
    expect(document.activeElement).to.equal(next);
  });

  it('never connects a superseded page when the native snapshot is delayed', async () => {
    const first = page('One');
    const visited = sinon.spy(first, 'focus');
    navigateConsoleOutlet(outlet, first);
    stop = navigateConsoleOutlet(outlet, page('Two'));
    await waitUntil(() => outlet.textContent === 'Two');
    expect(visited.called).to.be.false;
    expect(first.isConnected).to.be.false;
    expect(first.style.viewTransitionName).to.equal('');
  });

  it('skips an active transition, guards later navigation and restores Back focus', async () => {
    const spy = sinon.spy(document, 'startViewTransition');
    stop = navigateConsoleOutlet(outlet, page('One'));
    Object.assign(media, { matches: true });
    media.dispatchEvent(new Event('change'));
    expect(outlet.style.viewTransitionName).to.equal('');
    const back = document.createElement('button');
    stop = navigateConsoleOutlet(outlet, back, () => back.focus());
    await nextFrame();
    expect(document.activeElement).to.equal(back);
    expect(spy.calledOnce).to.be.true;
  });

  it('cancels the initial rise immediately when motion is reduced', () => {
    stop = enterConsolePage(outlet);
    expect(outlet.getAnimations()[0].effect!.getTiming().duration).to.equal(
      180
    );
    Object.assign(media, { matches: true });
    media.dispatchEvent(new Event('change'));
    expect(outlet.getAnimations()).to.be.empty;
    enterConsolePage(outlet);
    expect(outlet.getAnimations()).to.be.empty;
  });

  it('continues a pending entrance on the same timeline and respects reduced motion', () => {
    const now = Number(document.timeline.currentTime);
    stop = enterConsolePage(outlet, now - 60);
    const [animation] = outlet.getAnimations();
    expect(animation.startTime).to.equal(now - 60);
    expect(animation.effect!.getTiming().duration).to.equal(180);
    expect(Number(getComputedStyle(outlet).opacity))
      .to.be.above(0)
      .and.below(1);
    Object.assign(media, { matches: true });
    media.dispatchEvent(new Event('change'));
    expect(outlet.getAnimations()).to.be.empty;
    enterConsolePage(outlet, now - 60);
    expect(outlet.getAnimations()).to.be.empty;
  });

  it('fades a page once when both it and its host ask for an entrance', () => {
    const inner = outlet.firstElementChild as HTMLElement;
    const fades = () =>
      outlet.getAnimations().length + inner.getAnimations().length;
    enterConsolePage(inner);
    const release = enterConsolePage(outlet);
    expect(inner.getAnimations()).to.be.empty;
    expect(fades()).to.equal(1);
    release();
    stop = enterConsolePage(outlet);
    enterConsolePage(inner);
    expect(inner.getAnimations()).to.be.empty;
    expect(fades()).to.equal(1);
  });

  it('does not animate a page that opens before anyone did anything', () => {
    resetInputModalityForTests();
    stop = enterConsolePage(outlet);
    expect(outlet.getAnimations()).to.be.empty;
  });

  it('keeps focus on a cold title without suppressing subsequent keyboard focus', async () => {
    resetInputModalityForTests();
    const next = page('Sessions');
    outlet.replaceChildren();
    stop = navigateConsoleOutlet(outlet, next);
    await nextFrame();
    expect(document.activeElement).to.equal(next);
    expect(getComputedStyle(next).outlineStyle).to.equal('none');
    next.blur();
    expect(next.style.outline).to.equal('');
  });

  it('is instant on the first frame with reduced motion', () => {
    Object.assign(media, { matches: true });
    const spy = sinon.spy(document, 'startViewTransition');
    const next = page('First');
    stop = navigateConsoleOutlet(outlet, next);
    expect(outlet.firstElementChild).to.equal(next);
    expect(spy.called).to.be.false;
  });

  it('cross-fades without native support, discarding inert layers on interruption', async () => {
    sinon.stub(document, 'startViewTransition').value(undefined);
    const old = outlet.firstElementChild as HTMLElement;
    stop = navigateConsoleOutlet(outlet, page('One'));
    expect(old.inert).to.be.true;
    expect(old.getAnimations()[0].effect!.getTiming().duration).to.equal(180);
    stop = navigateConsoleOutlet(outlet, page('Two'));
    expect(old.isConnected).to.be.false;
    stop = navigateConsoleOutlet(outlet, page('Three'));
    await waitUntil(() => outlet.childElementCount === 1);
    expect(outlet.textContent).to.equal('Three');
  });
});
