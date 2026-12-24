import { setViewport } from '@web/test-runner-commands';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import { html, fixture, expect } from '@open-wc/testing';
import sinon from 'sinon';

import './view-header';
import type { ViewHeader } from './view-header';
import { resetInputModalityForTests } from '../utils/input-modality';
import { PHONE_WIDTH, renderInPhoneFrame } from '../test-helpers/phone-frame';

describe('ViewHeader', () => {
  // #2820: the shell focuses the heading after navigation for screen readers.
  // Only a keyboard navigation should draw the ring.
  describe('focus ring after navigation', () => {
    afterEach(() => resetInputModalityForTests());

    async function focusHeading(): Promise<HTMLElement> {
      const el = (await fixture(
        html`<view-header headerText="Spend"></view-header>`
      )) as ViewHeader;
      const h1 = el.shadowRoot!.querySelector('h1') as HTMLElement;
      h1.focus();
      return h1;
    }

    it('hides the ring when the last input was a pointer', async () => {
      document.body.dispatchEvent(
        new PointerEvent('pointerdown', { bubbles: true, composed: true })
      );
      const h1 = await focusHeading();
      expect(h1.matches(':focus')).to.be.true;
      expect(h1.hasAttribute('data-quiet-focus')).to.be.true;
      expect(getComputedStyle(h1).outlineStyle).to.equal('none');
    });

    it('hides the ring after a direct load with no input yet', async () => {
      const h1 = await focusHeading();
      expect(getComputedStyle(h1).outlineStyle).to.equal('none');
    });

    it('keeps the ring when the navigation came from the keyboard', async () => {
      document.body.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
      );
      const h1 = await focusHeading();
      expect(h1.hasAttribute('data-quiet-focus')).to.be.false;
      h1.blur();
      expect(h1.hasAttribute('data-quiet-focus')).to.be.false;
    });
  });

  it('renders the headerText as the page title', async () => {
    const el = (await fixture(
      html`<view-header headerText="Cost Analytics"></view-header>`
    )) as ViewHeader;

    const h1 = el.shadowRoot?.querySelector('h1');
    expect(h1).to.exist;
    expect(h1?.getAttribute('tabindex')).to.equal('-1');
    expect(h1?.textContent).to.contain('Cost Analytics');
  });

  it('renders the description as a muted line under the title', async () => {
    const el = (await fixture(
      html`<view-header
        headerText="Cost Analytics"
        description="Understand gateway spend by model, agent, session, flow, and API key."
      ></view-header>`
    )) as ViewHeader;

    const description = el.shadowRoot?.querySelector('.description');
    expect(description).to.exist;
    const style = getComputedStyle(description!);
    expect(style.fontSize).to.equal('15px');
    expect(style.lineHeight).to.equal('23px');
    expect(style.overflowWrap).to.equal('anywhere');
    expect(description?.textContent).to.contain(
      'Understand gateway spend by model, agent, session, flow, and API key.'
    );
  });

  // The test runner does not load the Shoelace theme, so its spacing tokens
  // are undefined and every gap collapses to zero. Define the ones the
  // header uses with the theme's values for the spacing tests.
  const SPACING_TOKENS: Record<string, string> = {
    '--sl-spacing-2x-small': '0.25rem',
    '--sl-spacing-x-small': '0.5rem',
    '--sl-spacing-small': '0.75rem',
    '--sl-spacing-medium': '1rem',
    '--sl-spacing-large': '1.25rem',
  };
  const withThemeSpacing = () => {
    for (const [name, value] of Object.entries(SPACING_TOKENS)) {
      document.documentElement.style.setProperty(name, value);
    }
  };
  afterEach(() => {
    for (const name of Object.keys(SPACING_TOKENS)) {
      document.documentElement.style.removeProperty(name);
    }
  });

  it('keeps the description right under the title, not a section away', async () => {
    withThemeSpacing();
    const el = (await fixture(
      html`<view-header
        headerText="Cost"
        description="Understand gateway spend by agent, tool and session."
      ></view-header>`
    )) as ViewHeader;

    const header = el.shadowRoot?.querySelector('.header') as HTMLElement;
    const description = el.shadowRoot?.querySelector(
      '.description'
    ) as HTMLElement;
    const gap =
      description.getBoundingClientRect().top -
      header.getBoundingClientRect().bottom;
    // The shared .header margin plus the column gap used to put ~44px
    // between a title and the line that explains it.
    expect(gap).to.be.at.most(12);
  });

  it('keeps room between a top-slot back link and the title', async () => {
    withThemeSpacing();
    const el = (await fixture(
      html`<view-header headerText="Flow">
        <a slot="top" href="/console/flows">Back to Flows</a>
      </view-header>`
    )) as ViewHeader;

    const link = el.querySelector('a') as HTMLElement;
    const header = el.shadowRoot?.querySelector('.header') as HTMLElement;
    const gap =
      header.getBoundingClientRect().top - link.getBoundingClientRect().bottom;
    expect(gap).to.be.at.least(8);
  });

  it('renders the title at the console H1 scale, not the marketing one', async () => {
    const el = (await fixture(
      html`<view-header headerText="Overview"></view-header>`
    )) as ViewHeader;

    const h1 = el.shadowRoot?.querySelector('h1') as HTMLElement;
    const styles = getComputedStyle(h1);
    // 26px/600: the title introduces the page, it does not compete with the
    // numbers on it (1.75rem/700 did).
    expect(styles.fontSize).to.equal('26px');
    expect(styles.fontWeight).to.equal('600');
  });

  it('offers a meta slot beside the title for "Updated ..." lines', async () => {
    const el = (await fixture(
      html`<view-header headerText="Overview"
        ><span slot="meta">Updated just now</span></view-header
      >`
    )) as ViewHeader;

    const slot = el.shadowRoot?.querySelector(
      'slot[name="meta"]'
    ) as HTMLSlotElement;
    expect(slot, 'meta slot').to.exist;
    expect(slot.assignedElements()[0]?.textContent).to.equal(
      'Updated just now'
    );
  });

  it('wraps the actions onto their own row on a phone', async () => {
    // Agents slots two buttons in one nowrap flex row; at 390px they used to
    // run off the right edge with only the "+" of the primary visible.
    const { element, frameWindow, cleanup } =
      await renderInPhoneFrame<ViewHeader>({
        moduleUrl: new URL('./view-header.ts', import.meta.url).href,
        tagName: 'view-header',
        markup: `
        <view-header headerText="Agents">
          <div
            slot="main-column"
            style="display: flex; gap: 12px; align-items: center;"
          >
            <button style="width: 200px">Deploy new agent</button>
            <button id="primary" style="width: 220px">
              Onboard existing agent
            </button>
          </div>
        </view-header>
      `,
      });

    try {
      const header = element.shadowRoot?.querySelector(
        '.header'
      ) as HTMLElement;
      expect(frameWindow.getComputedStyle(header).flexWrap).to.equal('wrap');

      const actions = element.querySelector(
        '[slot="main-column"]'
      ) as HTMLElement;
      // The actions row owns the full phone width, so it can wrap inside.
      expect(Math.round(actions.getBoundingClientRect().width)).to.equal(
        PHONE_WIDTH
      );
      expect(frameWindow.getComputedStyle(actions).flexWrap).to.equal('wrap');

      const primary = element.querySelector('#primary') as HTMLElement;
      const box = primary.getBoundingClientRect();
      expect(box.left).to.be.at.least(0);
      expect(box.right).to.be.at.most(PHONE_WIDTH);
    } finally {
      cleanup();
    }
  });

  for (const modern of [false, true]) {
    it(`keeps the phone action order for the selected frame (modern: ${modern})`, async () => {
      await setViewport({ width: PHONE_WIDTH, height: 844 });
      setNewConsoleForTest(modern);
      try {
        const element = await fixture<ViewHeader>(html`
          <view-header
            headerText="Runners"
            description="See who can accept new work."
          >
            <button slot="main-column" id="primary">Add runner</button>
          </view-header>
        `);
        const root = element.shadowRoot!;
        const title = root.querySelector('h1')!.getBoundingClientRect();
        const sentence = root
          .querySelector(modern ? '.page-state' : '.description')!
          .getBoundingClientRect();
        const action = element
          .querySelector('#primary')!
          .getBoundingClientRect();
        expect(sentence.top).to.be.at.least(title.bottom - 1);
        if (modern) {
          expect(action.top).to.be.at.least(sentence.bottom - 1);
          expect(action.width).to.be.lessThan(PHONE_WIDTH / 2);
        } else {
          expect(action.bottom).to.be.at.most(sentence.top + 1);
        }
      } finally {
        resetConsolePreferencesForTest();
        await setViewport({ width: 1280, height: 800 });
      }
    });
  }

  it('keeps the actions beside the title on a desktop viewport', async () => {
    const { element, frameWindow, cleanup } =
      await renderInPhoneFrame<ViewHeader>({
        moduleUrl: new URL('./view-header.ts', import.meta.url).href,
        tagName: 'view-header',
        width: 1024,
        markup: `
        <view-header headerText="Agents">
          <div slot="main-column" style="display: flex; gap: 12px;">
            <button style="width: 200px">Deploy new agent</button>
          </div>
        </view-header>
      `,
      });

    try {
      const header = element.shadowRoot?.querySelector(
        '.header'
      ) as HTMLElement;
      expect(frameWindow.getComputedStyle(header).flexWrap).to.equal('nowrap');
      const actions = element.querySelector(
        '[slot="main-column"]'
      ) as HTMLElement;
      expect(actions.getBoundingClientRect().width).to.be.below(1024);
    } finally {
      cleanup();
    }
  });

  it('renders no description element when description is not set', async () => {
    const el = (await fixture(
      html`<view-header headerText="Tools"></view-header>`
    )) as ViewHeader;

    expect(el.shadowRoot?.querySelector('.description')).to.equal(null);
  });

  it('shows the page tabs for a routed view that renders into light DOM', async () => {
    // A view without a shadow root (CI identities) still owns its header,
    // and the shell itself sits in the app's shadow root.
    const app = (await fixture(html`<div></div>`)) as HTMLElement;
    const appRoot = app.attachShadow({ mode: 'open' });
    appRoot.innerHTML =
      '<console-shell><light-routed-view><div></div></light-routed-view></console-shell>';
    const shell = appRoot.querySelector('console-shell') as HTMLElement & {
      pageNavigation?: unknown;
    };
    shell.querySelector('div')!.append(document.createElement('view-header'));
    shell.pageNavigation = {
      tabs: [
        { label: 'Agents', href: '/console/agents' },
        { label: 'Connections', href: '/console/agents/connections' },
      ],
      current: 'Connections',
    };
    shell.dispatchEvent(new Event('console-page-changed'));
    const header = shell.querySelector('view-header') as ViewHeader;
    await header.updateComplete;
    const tabs = [...header.shadowRoot!.querySelectorAll('nav.tabs a')];
    expect(tabs.map((a) => a.textContent!.trim())).to.deep.equal([
      'Agents',
      'Connections',
    ]);
    expect(tabs[1]!.getAttribute('aria-current')).to.equal('page');
    tabs[0]!.dispatchEvent(new PointerEvent('pointerdown'));
    expect(tabs[0]!.classList.contains('pending')).to.equal(true);
    tabs[0]!.dispatchEvent(new PointerEvent('pointercancel'));
    expect(tabs[0]!.classList.contains('pending')).to.equal(false);
  });

  async function pageTabs(): Promise<HTMLAnchorElement[]> {
    const shell = (await fixture(
      html`<console-shell
        ><light-routed-view
          ><view-header headerText="Tools"></view-header></light-routed-view
      ></console-shell>`
    )) as HTMLElement & { pageNavigation?: unknown };
    shell.pageNavigation = {
      tabs: [
        { label: 'Servers', href: '/console/tools' },
        { label: 'Tool sets', href: '/console/tools/tool-sets' },
      ],
      current: 'Servers',
    };
    const header = shell.querySelector('view-header') as ViewHeader;
    header.tabCounts = { Servers: 12 };
    shell.dispatchEvent(new Event('console-page-changed'));
    await header.updateComplete;
    return [
      ...header.shadowRoot!.querySelectorAll<HTMLAnchorElement>('nav.tabs a'),
    ];
  }

  it('prints a tab count beside its label', async () => {
    const tabs = await pageTabs();
    expect(tabs[0]!.querySelector('.tab-count')!.textContent).to.equal('12');
    expect(tabs[1]!.querySelector('.tab-count')).to.equal(null);
  });

  it('spaces short section links like long ones on a desktop', async () => {
    const shell = (await fixture(
      html`<console-shell
        ><light-routed-view
          ><view-header headerText="Plan"></view-header></light-routed-view
      ></console-shell>`
    )) as HTMLElement & { pageNavigation?: unknown };
    shell.pageNavigation = {
      tabs: [{ label: 'Account', href: '/console/settings/account' }],
      current: 'Account',
      sections: [
        { label: 'Account', href: '/console/settings/account' },
        { label: 'Plan', href: '/console/settings/account/plan' },
        {
          label: 'Subscriptions',
          href: '/console/settings/account/subscriptions',
        },
      ],
      section: 'Plan',
    };
    const header = shell.querySelector('view-header') as ViewHeader;
    shell.dispatchEvent(new Event('console-page-changed'));
    await header.updateComplete;
    const links = [...header.shadowRoot!.querySelectorAll('nav.sections a')];
    const box = links.map((a) => a.getBoundingClientRect());
    const text = links.map((a) => {
      const range = document.createRange();
      range.selectNodeContents(a);
      return range.getBoundingClientRect();
    });
    // The visible gap between words is the same after "Plan" as after
    // "Account": no empty target width trails a short label.
    const after = (i: number) => text[i + 1].left - text[i].right;
    expect(after(1)).to.be.closeTo(after(0), 1);
    expect(box.length).to.equal(3);
  });

  it('keeps quick presses on a count or a plain tab through the next frame', async () => {
    const [current, other] = await pageTabs();
    const count = current.querySelector<HTMLElement>('.tab-count')!;
    for (const [target, link] of [
      [count, current],
      [other, other],
    ]) {
      link.style.setProperty('--console-hover-tint', 'rgb(12, 34, 56)');
      const resting = getComputedStyle(link).backgroundColor;
      target.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
      expect(link.classList.contains('pending')).to.be.true;
      target.dispatchEvent(new PointerEvent('pointerup', { bubbles: true }));
      await new Promise(requestAnimationFrame);
      expect(link.classList.contains('pending')).to.be.true;
      expect(getComputedStyle(link).backgroundColor).to.equal(
        'rgb(12, 34, 56)'
      );
      link.dispatchEvent(new PointerEvent('pointercancel'));
      expect(link.classList.contains('pending')).to.be.false;
      expect(getComputedStyle(link).backgroundColor).to.equal(resting);
      expect(current.getAttribute('aria-current')).to.equal('page');
      expect(other.hasAttribute('aria-current')).to.be.false;
      expect(count.textContent).to.equal('12');
    }
  });

  it('expires the press at 250 ms and ignores modified or secondary clicks', async () => {
    const [, tab] = await pageTabs();
    const clock = sinon.useFakeTimers({ toFake: ['setTimeout'] });
    try {
      for (const init of [
        { ctrlKey: true },
        { metaKey: true },
        { shiftKey: true },
        { button: 1 },
        { button: 2 },
      ]) {
        tab.dispatchEvent(new PointerEvent('pointerdown', init));
        expect(tab.classList.contains('pending')).to.be.false;
      }
      tab.dispatchEvent(new PointerEvent('pointerdown'));
      clock.tick(249);
      expect(tab.classList.contains('pending')).to.be.true;
      clock.tick(1);
      expect(tab.classList.contains('pending')).to.be.false;
    } finally {
      clock.restore();
    }
  });

  describe('document title', () => {
    let originalTitle: string;

    beforeEach(() => {
      originalTitle = document.title;
    });

    afterEach(() => {
      document.title = originalTitle;
      delete (window as any).BRAND_CONFIG;
    });

    it('names the tab after the page and the brand', async () => {
      // White-label brands get their own name in the tab, not Preloop's.
      (window as any).BRAND_CONFIG = { name: 'Acme Console' };
      const el = (await fixture(
        html`<view-header headerText="Approvals"></view-header>`
      )) as ViewHeader;
      expect(document.title).to.equal('Approvals · Acme Console');

      // A page that learns its own name later (a detail view) retitles.
      el.headerText = 'Agent: build-bot';
      await el.updateComplete;
      expect(document.title).to.equal('Agent: build-bot · Acme Console');
    });

    it('uses the page name alone where no brand config is loaded', async () => {
      delete (window as any).BRAND_CONFIG;
      await fixture(html`<view-header headerText="Cost"></view-header>`);
      expect(document.title).to.equal('Cost');
    });

    it('leaves the title alone while the page has no name yet', async () => {
      document.title = 'Before';
      await fixture(html`<view-header headerText=""></view-header>`);
      expect(document.title).to.equal('Before');
    });
  });
});
