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

  it('opens beside its button, over a readable page, and never over the sidebar', async () => {
    await setViewport({ width: 1440, height: 900 });
    const side = await fixture<HTMLElement>(
      html`<div style="position: fixed; inset: 0 auto 0 0; width: 231px">
        <button style="position: absolute; top: 622px; left: 0; width: 231px">
          More
        </button>
      </div>`
    );
    menu = await fixture<NavigationMore>(
      html`<navigation-more
        .entries=${dormant().slice(0, 1)}
        .anchor=${side.querySelector('button')}
      ></navigation-more>`
    );
    root = menu.shadowRoot!;
    const dialog = root.querySelector('dialog')!;
    const box = () => dialog.getBoundingClientRect();
    expect(box().top).to.equal(622);
    expect(box().left).to.equal(239);
    expect(getComputedStyle(dialog, '::backdrop').backgroundColor).to.equal(
      'rgba(0, 0, 0, 0)'
    );
    // A longer menu moves up instead of leaving the window.
    menu.entries = dormant();
    await menu.updateComplete;
    expect(box().bottom).to.be.at.most(892);
    expect(box().left).to.equal(239);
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

describe('Edit sidebar', () => {
  const shown = (ids: string[]): Sidebar['dormant'] =>
    dormant().filter((entry) => ids.includes(entry.id));

  async function open(
    props: Partial<NavigationMore> = {}
  ): Promise<{ menu: NavigationMore; root: ShadowRoot }> {
    const menu = await fixture<NavigationMore>(
      html`<navigation-more
        .entries=${shown(['models'])}
        .shown=${shown(['agents', 'tools', 'reports'])}
      ></navigation-more>`
    );
    Object.assign(menu, props);
    await menu.updateComplete;
    return { menu, root: menu.shadowRoot! };
  }

  it('lists the shown entries by keyboard, each with a named Move to More', async () => {
    const move = sinon.stub().resolves(true);
    const { menu, root } = await open({ move });
    const edit = root.querySelector<HTMLButtonElement>('.edit-sidebar')!;
    expect(edit.textContent).to.contain('Edit sidebar');
    edit.focus();
    await sendKeys({ press: 'Enter' });
    await menu.updateComplete;
    expect(root.querySelector('#more-title')?.textContent).to.equal(
      'Edit sidebar'
    );
    const rows = [...root.querySelectorAll('.edit-row')].map((row) =>
      row.getAttribute('data-entry')
    );
    expect(rows).to.eql(['agents', 'tools', 'reports']);
    expect(root.textContent).to.contain(
      'Home, Inbox and Audit log always stay.'
    );
    expect(root.activeElement?.getAttribute('aria-label')).to.equal(
      'Move Agents to More'
    );
    const reports = root.querySelector<HTMLButtonElement>(
      '[aria-label="Move Reports to More"]'
    )!;
    reports.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => move.calledOnce);
    await menu.updateComplete;
    expect(move.firstCall.args).to.eql(['reports', true]);
    // The row changes in place and offers Undo; nothing reorders.
    const row = root.querySelector('.edit-row[data-entry="reports"]')!;
    expect(row.textContent).to.contain('Moved to More');
    expect(
      [...root.querySelectorAll('.edit-row')].map((r) =>
        r.getAttribute('data-entry')
      )
    ).to.eql(['agents', 'tools', 'reports']);
    expect(root.activeElement?.textContent?.trim()).to.equal('Undo');
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => move.calledTwice);
    expect(move.secondCall.args).to.eql(['reports', false]);
    await menu.updateComplete;
    expect(row.textContent).not.to.contain('Moved to More');
    root
      .querySelector<HTMLButtonElement>('[aria-label="Back to More"]')!
      .click();
    await menu.updateComplete;
    expect(root.querySelector('#more-title')?.textContent).to.equal('More');
  });

  it('offers Retry when a move is refused', async () => {
    const move = sinon.stub().resolves(false);
    const { menu, root } = await open({ move });
    root.querySelector<HTMLButtonElement>('.edit-sidebar')!.click();
    await menu.updateComplete;
    root
      .querySelector<HTMLButtonElement>('[aria-label="Move Tools to More"]')!
      .click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelector('[role=alert]')?.textContent).to.contain(
      'Could not save your sidebar.'
    );
  });

  it('is not offered during Show everything or while acting as someone else', async () => {
    let { root } = await open({ showAll: true });
    expect(root.querySelector('.edit-sidebar')).to.equal(null);
    expect(root.textContent).to.contain('Use my sidebar');
    ({ root } = await open({ impersonating: true }));
    expect(root.querySelector('.edit-sidebar')).to.equal(null);
    expect(root.querySelector('[aria-label^="Pin "]')).to.equal(null);
    expect(root.textContent).to.contain(
      'You cannot change this sidebar while acting as someone else.'
    );
  });

  it('says You are here on the moved entry of the current page', async () => {
    const { root } = await open({ here: 'models' });
    const row = root.querySelector('.row.current')!;
    expect(row.textContent).to.contain('Models');
    expect(row.textContent).to.contain('You are here');
    expect(root.querySelector('[aria-label="Pin Models"]')).to.exist;
  });
});
