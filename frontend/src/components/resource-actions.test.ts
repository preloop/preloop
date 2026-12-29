import { html, fixture, expect, oneEvent } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import type SlButton from '@shoelace-style/shoelace/dist/components/button/button.js';
import type SlDropdown from '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';

import './resource-actions';
import type { ResourceAction, ResourceActions } from './resource-actions';
import { PHONE_WIDTH, renderInPhoneFrame } from '../test-helpers/phone-frame';
import { reachMenu } from '../test-helpers/reach-menu';

const ACTIONS = [
  { id: 'talk', label: 'Talk', icon: 'chat-dots' },
  { id: 'rename', label: 'Rename', icon: 'pencil' },
  { id: 'tags', label: 'Edit tags', icon: 'tags' },
  {
    id: 'remove',
    label: 'Remove',
    icon: 'trash',
    variant: 'danger' as const,
    outline: true,
    separated: true,
  },
];

describe('ResourceActions', () => {
  it('left-aligns the menu inside a right-aligned host cell', async () => {
    // Table action cells set `text-align: right`; the menu used to inherit it
    // through the slot, parking every label far away from its icon.
    const host = await fixture<HTMLElement>(html`
      <div style="text-align: right; width: 400px;">
        <resource-actions menu-only .actions=${ACTIONS}></resource-actions>
      </div>
    `);
    const el = host.querySelector('resource-actions') as ResourceActions;
    await el.updateComplete;

    await reachMenu(el);

    const menu = el.shadowRoot?.querySelector('sl-menu') as HTMLElement;
    expect(menu, 'overflow menu').to.exist;
    expect(getComputedStyle(menu).textAlign).to.equal('left');
    const item = el.shadowRoot?.querySelector('sl-menu-item') as HTMLElement;
    expect(getComputedStyle(item).textAlign).to.equal('left');
  });

  it('puts menu-pinned actions in a trailing More menu, never on the row', async () => {
    const actions = [
      { id: 'rename', label: 'Rename', icon: 'pencil' },
      {
        id: 'decommission',
        label: 'Decommission',
        variant: 'danger' as const,
        menu: true,
      },
      { id: 'remove', label: 'Remove', variant: 'danger' as const, menu: true },
    ];
    const host = await fixture<HTMLElement>(html`
      <div style="width: 1200px;">
        <resource-actions .actions=${actions}></resource-actions>
      </div>
    `);
    const el = host.querySelector('resource-actions') as ResourceActions;
    await el.updateComplete;
    const root = el.shadowRoot!;
    const rowIds = Array.from(
      root.querySelectorAll('sl-button[data-action]')
    ).map((button) => button.getAttribute('data-action'));
    expect(rowIds).to.deep.equal(['rename']);
    const container = root.querySelector('.actions-container')!;
    const last = container.lastElementChild as HTMLElement;
    expect(last.tagName).to.equal('SL-DROPDOWN');
    expect(
      last
        .querySelector('[data-testid="more-actions"]')
        ?.getAttribute('aria-label')
    ).to.equal('More actions');
    await reachMenu(el);
    const items = Array.from(last.querySelectorAll('sl-menu-item')).map(
      (item) => item.textContent?.trim()
    );
    expect(items).to.deep.equal(['Decommission', 'Remove']);
  });

  it('keeps the separated destructive action out of the row on a phone', async () => {
    const { element, cleanup } = await renderInPhoneFrame<ResourceActions>({
      moduleUrl: new URL('./resource-actions.ts', import.meta.url).href,
      tagName: 'resource-actions',
      markup: `<div style="padding: 0 16px;"><resource-actions></resource-actions></div>`,
    });

    try {
      element.actions = ACTIONS;
      await element.updateComplete;
      await new Promise((resolve) => setTimeout(resolve, 50));
      await element.updateComplete;

      const buttons = Array.from(
        element.shadowRoot?.querySelectorAll('sl-button') ?? []
      ) as HTMLElement[];
      // Every rendered button, including the overflow trigger, is inside the
      // 390px viewport: nothing is clipped by the container's `overflow:
      // hidden` (DESIGN.md, "the button's bounding box lies inside its cell").
      expect(buttons.length).to.be.greaterThan(0);
      for (const button of buttons) {
        const box = button.getBoundingClientRect();
        expect(box.left, `${button.textContent?.trim()} left`).to.be.at.least(
          0
        );
        expect(box.right, `${button.textContent?.trim()} right`).to.be.at.most(
          PHONE_WIDTH
        );
      }

      // Remove moved into the overflow menu rather than off the edge.
      const rowLabels = buttons.map((b) => b.textContent?.trim());
      expect(rowLabels).to.not.include('Remove');
      await reachMenu(element);
      const menuLabels = Array.from(
        element.shadowRoot?.querySelectorAll('sl-menu-item') ?? []
      ).map((item) => item.textContent?.trim());
      expect(menuLabels).to.include('Remove');
      expect(
        element.shadowRoot?.querySelector('sl-menu-item.danger-item'),
        'Remove keeps its danger styling in the menu'
      ).to.exist;
    } finally {
      cleanup();
    }
  });

  const talkRenderActions = () => [
    {
      id: 'talk',
      label: 'Talk',
      render: () => html`<button class="talk-button">Talk</button>`,
    },
    ...ACTIONS.slice(1),
    { id: 'pause', label: 'Pause', icon: 'pause' },
  ];

  async function renderTalkActionsAtWidth(widthPx: number) {
    const host = await fixture<HTMLElement>(html`
      <div style=${`width: ${widthPx}px;`}>
        <resource-actions></resource-actions>
      </div>
    `);
    const el = host.querySelector('resource-actions') as ResourceActions;
    el.actions = talkRenderActions();
    await el.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 50));
    await reachMenu(el);
    return el;
  }

  it('keeps an action that brings its own element out of the overflow menu', async () => {
    // The agent page passes Talk as a `render` action, and it is declared
    // first, which is the first thing the width heuristic folds. A menu item
    // built from a `render` action has neither href nor onClick, so folding it
    // left a row that did nothing at all. Talk stays on the row instead.
    const el = await renderTalkActionsAtWidth(420);

    const menuLabels = Array.from(
      el.shadowRoot?.querySelectorAll('sl-menu-item') ?? []
    ).map((item) => item.textContent?.trim());
    expect(menuLabels, 'something folded, so this is the case under test').to
      .not.be.empty;
    expect(menuLabels, 'no dead Talk row in the menu').to.not.include('Talk');
    expect(
      el.shadowRoot?.querySelector('.talk-button'),
      'Talk keeps its place on the row'
    ).to.exist;
  });

  it('does not clip a self-rendered action at an intermediate width', async () => {
    // Restoring Talk after the fold, without reserving its width, overflowed
    // `.actions-container` (overflow: hidden; flex-end) around 500-700px and
    // clipped Talk — the leftmost item, and the button this keeps clickable.
    const el = await renderTalkActionsAtWidth(560);

    expect(
      el.shadowRoot?.querySelector('.talk-button'),
      'Talk keeps its place on the row'
    ).to.exist;
    const menuLabels = Array.from(
      el.shadowRoot?.querySelectorAll('sl-menu-item') ?? []
    ).map((item) => item.textContent?.trim());
    expect(menuLabels, 'no dead Talk row in the menu').to.not.include('Talk');

    const container = el.shadowRoot?.querySelector(
      '.actions-container'
    ) as HTMLElement;
    expect(container, 'actions row').to.exist;
    expect(
      container.scrollWidth,
      'row is not clipped by overflow:hidden'
    ).to.be.at.most(container.clientWidth);
  });

  it('keeps every action on the row when there is room', async () => {
    const { element, cleanup } = await renderInPhoneFrame<ResourceActions>({
      moduleUrl: new URL('./resource-actions.ts', import.meta.url).href,
      tagName: 'resource-actions',
      width: 1200,
      markup: `<resource-actions></resource-actions>`,
    });

    try {
      element.actions = ACTIONS;
      await element.updateComplete;
      await new Promise((resolve) => setTimeout(resolve, 50));
      await element.updateComplete;

      const labels = Array.from(
        element.shadowRoot?.querySelectorAll('sl-button') ?? []
      ).map((button) => button.textContent?.trim());
      expect(labels).to.include('Remove');
      expect(element.shadowRoot?.querySelector('sl-menu-item')).to.not.exist;
    } finally {
      cleanup();
    }
  });

  describe('menu items', () => {
    const items = (el: ResourceActions) =>
      Array.from(el.shadowRoot!.querySelectorAll('sl-menu-item'));

    async function renderMenu(actions: ResourceAction[] = ACTIONS) {
      const host = await fixture<HTMLElement>(html`
        <div style="width: 400px;">
          <resource-actions menu-only .actions=${actions}></resource-actions>
        </div>
      `);
      const el = host.querySelector('resource-actions') as ResourceActions;
      await el.updateComplete;
      const trigger = el.shadowRoot!.querySelector(
        'sl-button[slot="trigger"]'
      ) as SlButton;
      const dropdown = el.shadowRoot!.querySelector(
        'sl-dropdown'
      ) as SlDropdown;
      return { el, trigger, dropdown };
    }

    it('are not built while the row is only drawn', async () => {
      // A list row draws this once per row. Building every closed menu made
      // one page of 50 agents freeze the browser for seconds (#3749).
      const { el, trigger } = await renderMenu();
      expect(items(el)).to.have.length(0);
      expect(trigger.getAttribute('aria-label')).to.equal('Resource actions');
    });

    it('are built when the pointer reaches the button', async () => {
      const { el, trigger } = await renderMenu();
      trigger.dispatchEvent(new PointerEvent('pointerenter'));
      await el.updateComplete;
      expect(items(el).map((item) => item.dataset.action)).to.deep.equal(
        ACTIONS.map((action) => action.id)
      );
    });

    it('are there when a click opens the menu without a hover', async () => {
      let renamed = 0;
      const { el, trigger, dropdown } = await renderMenu([
        { id: 'rename', label: 'Rename', onClick: () => renamed++ },
        { id: 'remove', label: 'Remove' },
      ]);
      const shown = oneEvent(dropdown, 'sl-after-show');
      trigger.click();
      await shown;
      expect(items(el)).to.have.length(2);
      expect(items(el)[0].getBoundingClientRect().height).to.be.greaterThan(0);
      items(el)[0].click();
      expect(renamed).to.equal(1);
    });

    it('take focus on the first arrow key', async () => {
      const { el, trigger, dropdown } = await renderMenu();
      trigger.focus();
      await el.updateComplete;
      const shown = oneEvent(dropdown, 'sl-after-show');
      await sendKeys({ press: 'ArrowDown' });
      await shown;
      expect(el.shadowRoot!.activeElement).to.equal(items(el)[0]);
    });

    it('leave a single action on the row when it fits', async () => {
      const { el } = await renderMenu([{ id: 'rename', label: 'Rename' }]);
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('sl-dropdown')).to.not.exist;
      expect(el.shadowRoot!.querySelector('sl-button[data-action="rename"]')).to
        .exist;
    });
  });
});
