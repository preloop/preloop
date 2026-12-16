import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './console-header';
import type { ConsoleFrameSwitch } from './console-frame-switch';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import {
  consoleSwitchState,
  isNewConsole,
  setConsoleFramesAvailable,
  subscribe,
} from '../utils/console-preferences';

describe('console-frame-switch', () => {
  let fail: boolean;
  let writes: number;
  const start = location.href;

  beforeEach(async () => {
    await loadShoelaceTokens();
    fail = false;
    writes = 0;
    localStorage.setItem('accessToken', 'synthetic');
    sinon.stub(window, 'fetch').callsFake(async (url, options) => {
      if (!String(url).endsWith('/console/me')) return new Response('[]');
      if (options?.method === 'PATCH') {
        writes++;
        if (fail) return new Response('{}', { status: 500 });
      }
      return new Response(
        JSON.stringify({
          scope: 'one',
          revision: String(writes),
          new_console: null,
          impersonating: false,
          revealed: [],
          sections: {},
          show_everything: false,
          home_tab: null,
          ...JSON.parse(String(options?.body ?? '{}')),
        })
      );
    });
  });
  afterEach(async () => {
    await setConsoleFramesAvailable(false);
    sinon.restore();
    localStorage.removeItem('accessToken');
    localStorage.removeItem('preloop.console.changed');
    history.replaceState(null, '', start);
    document.querySelectorAll('sl-alert').forEach((alert) => alert.remove());
  });

  it('is hidden in today’s menu until both mounts are available and supports roving focus', async () => {
    const header = await fixture(html`<console-header></console-header>`);
    const item = header.shadowRoot!.querySelector<ConsoleFrameSwitch>(
      'console-frame-switch'
    )!;
    const menu = item.closest('sl-menu')!;
    const dropdown = menu.closest('sl-dropdown')!;
    await item.updateComplete;
    expect(item.hidden).to.be.true;
    expect(menu.getAllItems()).not.to.include(item);
    await setConsoleFramesAvailable(true);
    await item.updateComplete;
    expect(item.hidden).to.be.false;
    expect(item.shadowRoot!.textContent).to.contain('Only your view changes.');
    expect(menu.getAllItems()).to.include(item);
    await dropdown.show();
    const last = menu.getAllItems().at(-1)!;
    menu.setCurrentItem(last);
    last.focus();
    last.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'ArrowUp',
        bubbles: true,
        composed: true,
      })
    );
    expect(header.shadowRoot!.activeElement).to.equal(item);
    item.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'Enter',
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(isNewConsole);
    expect(dropdown.open).to.be.false;
    expect(document.querySelector('sl-alert')).to.equal(null);
    expect(header.shadowRoot!.activeElement).to.equal(
      header.shadowRoot!.querySelector('.user-menu-trigger')
    );
  });

  it('changes chrome only, preserving a shared child, route, draft and scroll', async () => {
    history.replaceState(null, '', '/console/runs?status=failed#run');
    const url = location.href;
    const length = history.length;
    const host = await fixture(
      html`<div>
        <console-frame-switch></console-frame-switch>
        <main style="height:40px;overflow:auto">
          <input />
          <div style="height:300px"></div>
        </main>
      </div>`
    );
    const unsubscribe = subscribe(() =>
      host.toggleAttribute('data-new', isNewConsole())
    );
    try {
      await setConsoleFramesAvailable(true);
      const item = host.querySelector<ConsoleFrameSwitch>(
        'console-frame-switch'
      )!;
      const child = host.querySelector('main')!;
      child.querySelector('input')!.value = 'draft';
      child.scrollTop = 90;
      for (const label of ['Try the new console', 'Switch back']) {
        await item.updateComplete;
        expect(item.shadowRoot!.textContent).to.contain(label);
        const before = isNewConsole();
        item.click();
        item.click();
        expect(consoleSwitchState()).to.equal('saving');
        await waitUntil(() => isNewConsole() !== before);
        expect(host.hasAttribute('data-new')).to.equal(!before);
        expect(host.querySelector('main')).to.equal(child);
        expect(child.querySelector('input')!.value).to.equal('draft');
        expect(child.scrollTop).to.equal(90);
        expect(location.href).to.equal(url);
        expect(history.length).to.equal(length);
      }
      expect(writes).to.equal(2);
    } finally {
      unsubscribe();
    }
  });

  it('keeps the old frame on failure and retries the original choice', async () => {
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await setConsoleFramesAvailable(true);
    fail = true;
    item.click();
    await waitUntil(() => !!document.querySelector('[data-toast-action]'));
    expect(document.querySelector('sl-alert')!.textContent).to.contain(
      'Could not save your view.'
    );
    expect(isNewConsole()).to.be.false;
    fail = false;
    document.querySelector<HTMLElement>('[data-toast-action]')!.click();
    await waitUntil(isNewConsole);
    expect(writes).to.equal(2);
  });
});
