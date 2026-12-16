import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys } from '@web/test-runner-commands';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { resetInputModalityForTests } from '../utils/input-modality';
import { Router } from '../router';
import {
  consoleLoadingRenderer,
  ConsoleRouteSkeleton,
} from './console-route-skeleton';

describe('ConsoleRouteSkeleton', () => {
  it('moves focus to the title on a full load without drawing a ring', async () => {
    const element = await fixture<ConsoleRouteSkeleton>(
      html`<console-route-skeleton
        .shape=${{ heading: 'Flows', state: 'Choose what runs and when.' }}
      ></console-route-skeleton>`
    );
    // After a key press Chrome treats script focus as focus-visible, which
    // is when the ring appeared on a full load.
    await sendKeys({ press: 'Shift' });
    element.focusHeading();
    const heading = element.shadowRoot!.querySelector('h1')!;
    expect(element.shadowRoot!.activeElement).to.equal(heading);
    expect(getComputedStyle(heading).outlineStyle).to.equal('none');
  });

  it('focuses a cold or pointer title quietly and shows keyboard focus', async () => {
    await loadShoelaceTokens();
    resetInputModalityForTests();
    try {
      const el = await fixture<ConsoleRouteSkeleton>(
        html`<console-route-skeleton
          .shape=${{ heading: 'Runs' }}
        ></console-route-skeleton>`
      );
      const title = el.shadowRoot!.querySelector('h1')!;
      for (const input of ['cold', 'keyboard', 'pointer']) {
        if (input === 'keyboard')
          document.dispatchEvent(
            new KeyboardEvent('keydown', { key: 'Enter' })
          );
        if (input === 'pointer')
          document.dispatchEvent(new PointerEvent('pointerdown'));
        el.focusHeading();
        expect(el.shadowRoot!.activeElement).to.equal(title);
        expect(getComputedStyle(title).outlineStyle, input).to.equal(
          input === 'keyboard' ? 'solid' : 'none'
        );
        title.blur();
      }
    } finally {
      resetInputModalityForTests();
    }
  });

  it('publishes the busy geometry immediately, survives two interrupted imports and retries the rejected chunk', async () => {
    const outlet = await fixture<HTMLElement>(html`<div></div>`);
    const router = new Router(outlet);
    const old = location.href;
    const shape = {
      heading: 'Runs',
      state: 'Failures grouped by cause.',
      tabs: [{ label: 'Runs', href: '/runs' }],
      filters: ['All runs'],
      columns: [{ label: 'Cause' }, { label: 'State' }, { label: 'Runs' }],
    };
    const deferred = (): { load: () => Promise<void>; resolve: () => void } => {
      let resolve!: () => void;
      const promise = new Promise<void>((r) => {
        resolve = r;
      });
      return { load: () => promise, resolve };
    };
    const a = deferred(),
      b = deferred(),
      c = deferred();
    const load = sinon
      .stub()
      .onFirstCall()
      .callsFake(async () => {
        await c.load();
        throw new Error('Failed import');
      })
      .resolves();
    try {
      router.setLoadingRenderer(
        consoleLoadingRenderer(
          () => shape,
          () => void router.render('/runs')
        )
      );
      await router.setRoutes(
        [
          { path: '/a', component: 'first-page', load: a.load },
          { path: '/b', component: 'second-page', load: b.load },
          { path: '/runs', component: 'runs-page', load },
        ],
        true
      );
      const first = router.render('/a');
      await nextFrame();
      const second = router.render('/b');
      await nextFrame();
      const third = router.render('/runs');
      await nextFrame();
      const pending = outlet.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      )!;
      expect(pending).to.be.instanceOf(ConsoleRouteSkeleton);
      const root = pending.shadowRoot!;
      expect(root.querySelector('h1')!.textContent).to.equal('Runs');
      expect(root.querySelector('nav')!.textContent).to.include('Runs');
      const link = root.querySelector('nav a')!;
      link.dispatchEvent(
        new PointerEvent('pointerdown', { pointerType: 'touch' })
      );
      expect(link.classList.contains('pending')).to.be.true;
      link.dispatchEvent(new PointerEvent('pointercancel'));
      expect(link.classList.contains('pending')).to.be.false;
      expect(root.querySelector('.count')!.textContent?.trim()).to.equal('');
      expect(root.querySelector('section')!.getAttribute('aria-busy')).to.equal(
        'true'
      );
      const stroke = root
        .querySelector('console-windowed-list')!
        .shadowRoot!.querySelector('.stroke')!;
      expect(getComputedStyle(stroke).animationName).to.equal('none');
      expect(stroke.closest('tr')!.getAttribute('aria-hidden')).to.equal(
        'true'
      );
      b.resolve();
      a.resolve();
      await Promise.all([first, second]);
      expect(outlet.firstElementChild).to.equal(pending);
      c.resolve();
      await third;
      await nextFrame();
      outlet
        .querySelector('console-route-skeleton')!
        .shadowRoot!.querySelector('button')!
        .click();
      await waitUntil(() => !!outlet.querySelector('runs-page'));
      expect(load.calledTwice).to.be.true;
      expect(outlet.childElementCount).to.equal(1);
    } finally {
      router.unsubscribe();
      history.replaceState(null, '', old);
    }
  });
});
