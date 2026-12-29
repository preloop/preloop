import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys } from '@web/test-runner-commands';
import './console-header';
import type { ConsoleFrameSwitch } from './console-frame-switch';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { resetConfirmDialogForTests } from './confirm-dialog';
import {
  consoleSwitchState,
  isNewConsole,
  setConsoleFramesAvailable,
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
  subscribe,
} from '../utils/console-preferences';

describe('console-frame-switch', () => {
  let fail: boolean;
  let writes: number;
  let impersonating: boolean;
  let work: { conversations: number; changes: number } | null;
  let checks: number;
  const start = location.href;

  beforeEach(async () => {
    await loadShoelaceTokens();
    fail = false;
    writes = 0;
    impersonating = false;
    work = { conversations: 1, changes: 2 };
    checks = 0;
    localStorage.setItem('accessToken', 'synthetic');
    sinon.stub(window, 'fetch').callsFake(async (url, options) => {
      if (String(url).endsWith('/console/me/agent-work')) {
        checks++;
        return new Response(JSON.stringify(work), { status: work ? 200 : 500 });
      }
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
          impersonating,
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
    resetConfirmDialogForTests();
    resetConsolePreferencesForTest();
  });

  const dialog = () =>
    document
      .querySelector('confirm-dialog')
      ?.shadowRoot?.querySelector('sl-dialog') as
      (HTMLElement & { open: boolean }) | null;
  /** Answer the open switch-back question. */
  async function answer(confirm: boolean): Promise<void> {
    await waitUntil(() => dialog()?.open);
    const root = document.querySelector('confirm-dialog')!.shadowRoot!;
    root
      .querySelector<HTMLElement>(
        confirm ? '[data-testid="confirm-dialog-confirm"]' : 'sl-button.cancel'
      )!
      .click();
  }
  async function turnOn(item: ConsoleFrameSwitch): Promise<void> {
    await setConsoleFramesAvailable(true);
    item.click();
    await waitUntil(isNewConsole);
    await item.updateComplete;
  }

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
    expect(item.shadowRoot!.textContent).to.contain('across accounts');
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
        if (before) await answer(true);
        else expect(consoleSwitchState()).to.equal('saving');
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

  it('says what ends before switching back and sends nothing on Stay in New', async () => {
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    expect(item.shadowRoot!.textContent).to.contain('Asks if work is open.');
    const before = writes;
    item.click();
    item.click();
    await waitUntil(() => dialog()?.open);
    const root = document.querySelector('confirm-dialog')!.shadowRoot!;
    expect(dialog()!.getAttribute('role')).to.equal('alertdialog');
    const text = root.textContent!;
    expect(text).to.contain('Switch to Classic?');
    expect(text).to.contain(
      '1 open conversation and 2 changes that are not applied yet.'
    );
    expect(text).to.contain('Switch and end it');
    expect(text).to.contain('Stay in New');
    expect(checks).to.equal(1);
    await waitUntil(
      () => root.activeElement === root.querySelector('sl-button.cancel')
    );
    root.querySelector<HTMLElement>('sl-button.cancel')!.click();
    await waitUntil(() => !dialog()?.open);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(writes).to.equal(before);
    expect(isNewConsole()).to.be.true;
  });

  it('can visit Classic and return without saving or ending any work', async () => {
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    const before = writes;
    item.click();
    await waitUntil(() => dialog()?.open);
    const alternate = document
      .querySelector('confirm-dialog')!
      .shadowRoot!.querySelector<HTMLElement>(
        '[data-testid="confirm-dialog-alternative"]'
      );
    expect(alternate).to.exist;
    alternate!.click();
    await waitUntil(() => !isNewConsole());
    await item.updateComplete;
    expect(item.shadowRoot!.textContent).to.contain('Return to New');
    item.click();
    await waitUntil(isNewConsole);
    expect(writes).to.equal(before);
  });

  it('offers a temporary visit even when nothing is running', async () => {
    work = { conversations: 0, changes: 0 };
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    const before = writes;
    item.click();
    item.click();
    await answer(true);
    await waitUntil(() => !isNewConsole());
    expect(dialog()?.open ?? false).to.be.false;
    expect(checks).to.equal(1);
    expect(writes).to.equal(before + 1);
  });

  it('names only the kind of work that is running', async () => {
    work = { conversations: 2, changes: 0 };
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    item.click();
    await waitUntil(() => dialog()?.open);
    const text =
      document.querySelector('confirm-dialog')!.shadowRoot!.textContent!;
    expect(text).to.contain('Preloop agent: 2 open conversations.');
    await answer(false);
  });

  it('asks when the server cannot say what is running', async () => {
    work = null;
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    const before = writes;
    item.click();
    await waitUntil(() => dialog()?.open);
    expect(
      document.querySelector('confirm-dialog')!.shadowRoot!.textContent
    ).to.contain('We could not check');
    expect(writes).to.equal(before);
    await answer(true);
    await waitUntil(() => !isNewConsole());
  });

  it('treats Escape as Cancel', async () => {
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    const before = writes;
    item.click();
    await waitUntil(() => dialog()?.open);
    const root = document.querySelector('confirm-dialog')!.shadowRoot!;
    await waitUntil(
      () => root.activeElement === root.querySelector('sl-button.cancel')
    );
    await sendKeys({ press: 'Escape' });
    await waitUntil(() => !dialog()?.open);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(writes).to.equal(before);
    expect(isNewConsole()).to.be.true;
  });

  it('sends exactly one write once confirmed', async () => {
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    const before = writes;
    item.click();
    item.click();
    await answer(true);
    await waitUntil(() => !isNewConsole());
    expect(writes).to.equal(before + 1);
  });

  it('drops a stale question when the choice changes elsewhere', async () => {
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    const before = writes;
    item.click();
    await waitUntil(() => dialog()?.open);
    // Another tab already switched back while the question is open.
    setNewConsoleForTest(false);
    await waitUntil(() => !dialog()?.open);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(writes).to.equal(before);
  });

  it('drops the question when the signed-in identity changes', async () => {
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    const before = writes;
    item.click();
    await waitUntil(() => dialog()?.open);
    window.dispatchEvent(new CustomEvent('auth-change'));
    await waitUntil(() => !dialog()?.open);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(writes).to.equal(before);
  });

  it('withdraws a warning invalidated by a sibling tab', async () => {
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    const before = writes;
    item.click();
    await waitUntil(() => dialog()?.open);
    window.dispatchEvent(
      new StorageEvent('storage', { key: 'preloop.console.changed' })
    );
    await waitUntil(() => !dialog()?.open);
    expect(writes).to.equal(before);
    expect(isNewConsole()).to.be.true;
  });

  it('drops the question when the switch is removed', async () => {
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    const before = writes;
    item.click();
    await waitUntil(() => dialog()?.open);
    item.remove();
    await waitUntil(() => !dialog()?.open);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(writes).to.equal(before);
    expect(isNewConsole()).to.be.true;
  });

  it('never asks or writes on load', async () => {
    await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await setConsoleFramesAvailable(true);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(writes).to.equal(0);
    expect(dialog()?.open ?? false).to.be.false;
  });

  it('switches a delegated view back without asking or saving', async () => {
    impersonating = true;
    const item = await fixture<ConsoleFrameSwitch>(
      html`<console-frame-switch></console-frame-switch>`
    );
    await turnOn(item);
    expect(item.shadowRoot!.textContent).to.contain('Only your view changes.');
    item.click();
    await waitUntil(() => !isNewConsole());
    expect(dialog()?.open ?? false).to.be.false;
    expect(checks).to.equal(0);
    expect(writes).to.equal(0);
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
