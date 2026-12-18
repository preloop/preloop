import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { Router, router, warmDestination } from '../router';
import { navigationTree } from './console-navigation';
import { revealableEntries } from '../utils/console-preferences';
import type { Sidebar } from './navigation-growth';
import './console-navigation';
import './navigation-more';
import type { NavigationMore } from './navigation-more';

const tree = navigationTree({
  can: () => true,
  feature: () => true,
  capability: () => true,
  fleetAllowed: true,
  superuser: false,
  ciSetup: true,
});

function dormant(revealed: string[] = []): Sidebar['dormant'] {
  return tree.filter(
    (entry): entry is Sidebar['dormant'][number] =>
      revealableEntries.some((id) => id === entry.id) &&
      !revealed.includes(entry.id)
  );
}

describe('More', () => {
  let menu: NavigationMore;
  let root: ShadowRoot;

  async function mount(): Promise<void> {
    menu = await fixture<NavigationMore>(
      html`<navigation-more .entries=${dormant()}></navigation-more>`
    );
    root = menu.shadowRoot!;
  }

  function button(selector: string): HTMLButtonElement {
    return root.querySelector<HTMLButtonElement>(selector)!;
  }

  afterEach(async () => {
    sinon.restore();
    await setViewport({ width: 1280, height: 800 });
  });

  it('explains each place and gives every pin its own name', async () => {
    await mount();
    expect(root.querySelectorAll('.purpose')).to.have.length(11);
    for (const entry of menu.entries) {
      const label = button(`[data-entry="${entry.id}"]`);
      expect(label.textContent).to.contain(entry.label);
      expect(label.querySelector('.purpose')?.textContent?.trim()).not.to.equal(
        ''
      );
      expect(button(`[aria-label="Pin ${entry.label}"]`)).to.exist;
    }
    expect(root.textContent).not.to.contain('Start something new');
  });

  it('warms a permitted import on intent without revealing it or running a guard', async () => {
    await mount();
    const load = sinon.stub().resolves();
    const action = sinon.stub();
    const match = sinon
      .stub(router, 'match')
      .returns({ chain: [{ path: 'agents', load, action }], params: {} });
    const go = sinon.stub(Router, 'go').returns(false);
    const pin = (menu.pin = sinon.stub().resolves(true));
    const first = button('[data-entry="agents"]');
    first.dispatchEvent(new PointerEvent('pointerenter'));
    first.focus();
    expect(match.calledWith('/console/agents')).to.be.true;
    expect(load.called).to.be.true;
    expect(action.called || go.called || pin.called).to.be.false;
    first.click();
    expect(go.calledOnceWithExactly('/console/agents')).to.be.true;
    expect(pin.called).to.be.false;
    expect(root.querySelector('dialog')?.open).to.be.false;
  });

  it('matches a warmed destination with its query', () => {
    const match = sinon.stub(router, 'match').returns(null);
    warmDestination('/console/flows?tab=trackers');
    expect(match.calledOnceWithExactly('/console/flows', '?tab=trackers')).to.be
      .true;
  });

  it('pins with the keyboard, keeps the menu open and focuses the next destination', async () => {
    await mount();
    const saved: string[] = [];
    menu.pin = async (id: string): Promise<boolean> => {
      saved.push(id);
      menu.entries = dormant(saved);
      return true;
    };
    button('[data-entry="agents"]').focus();
    await sendKeys({ press: 'ArrowRight' });
    expect(root.activeElement).to.equal(button('[aria-label="Pin Agents"]'));
    await sendKeys({ press: 'Enter' });
    expect(saved).to.eql(['agents']);
    expect(root.activeElement).to.equal(button('[data-entry="people"]'));
    expect(root.querySelector('dialog')?.open).to.be.true;
    expect(button('[aria-label="Pin Agents"]')).to.equal(null);
    button('[aria-label="Pin Reports"]').focus();
    await sendKeys({ press: 'Space' });
    expect(root.activeElement).to.equal(button('.command'));
    await sendKeys({ press: 'Escape' });
    expect(root.querySelector('dialog')?.open).to.be.false;
  });

  it('rolls a refused pin back in place, suppresses duplicate sends and retries', async () => {
    await mount();
    let finish!: (ok: boolean) => void;
    const pending = new Promise<boolean>((resolve) => {
      finish = resolve;
    });
    const pin = sinon
      .stub()
      .onFirstCall()
      .returns(pending)
      .onSecondCall()
      .resolves(true);
    menu.pin = pin;
    const first = button('[aria-label="Pin Agents"]');
    first.click();
    first.click();
    expect(pin.calledOnce).to.be.true;
    finish(false);
    await waitUntil(
      () =>
        root.activeElement === button('.error button') && !!root.activeElement
    );
    expect(root.textContent).to.contain('Could not save the pin.');
    expect(button('[aria-label="Pin Agents"]')).to.equal(first);
    button('.error button').click();
    await waitUntil(() => !root.querySelector('[role=alert]'));
    expect(pin.calledTwice).to.be.true;
    expect(pin.secondCall.args).to.eql(['agents']);
  });

  it('leaves commands reachable and retries a refused toggle without pinning', async () => {
    await mount();
    menu.entries = [];
    menu.showAll = true;
    menu.start = '/console';
    const toggle = (menu.toggle = sinon
      .stub()
      .onFirstCall()
      .rejects()
      .onSecondCall()
      .resolves());
    const pin = (menu.pin = sinon.stub());
    await menu.updateComplete;
    expect(root.querySelectorAll('.row')).to.have.length(0);
    expect(root.textContent).to.contain('Start something new');
    expect(root.textContent).to.contain('Use my sidebar');
    button('.command:last-of-type').click();
    await waitUntil(() => root.querySelector('.error button'));
    expect(toggle.calledOnceWithExactly(false)).to.be.true;
    expect(root.querySelector('dialog')?.open).to.be.true;
    button('.error button').click();
    await waitUntil(() => !root.querySelector('dialog')?.open);
    expect(toggle.calledTwice).to.be.true;
    expect(pin.called).to.be.false;
  });

  for (const width of [360, 390, 767, 768, 820, 1199, 1200, 1280, 1440]) {
    it(`fits a scrollable list at ${width}px`, async () => {
      await setViewport({ width, height: 640 });
      await mount();
      const dialog = root.querySelector('dialog')!;
      const box = dialog.getBoundingClientRect();
      expect(box.left).to.equal(width < 768 ? 6 : width < 1200 ? 64 : 215);
      expect(box.right).to.be.at.most(width);
      expect(box.bottom).to.be.at.most(640);
      expect(dialog.scrollWidth).to.equal(dialog.clientWidth);
      expect(dialog.scrollHeight).to.be.greaterThan(dialog.clientHeight);
      const back = button('.back');
      expect(back.getClientRects().length > 0).to.equal(width < 768);
      if (width < 768) {
        for (const target of root.querySelectorAll('button:not(.close)')) {
          const rect = target.getBoundingClientRect();
          expect(rect.height).to.be.at.least(44);
          expect(rect.width).to.be.at.least(44);
        }
      }
      button('.command').focus();
      expect(button('.command').getBoundingClientRect().bottom).to.be.at.most(
        box.bottom
      );
      if (width < 768) back.click();
      else button('.close').click();
      expect(dialog.open).to.be.false;
    });
  }
});
