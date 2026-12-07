import { expect, aTimeout, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';

import {
  confirmDialog,
  resetConfirmDialogForTests,
  showToast,
} from './confirm-dialog';
import type { ConfirmDialog } from './confirm-dialog';

function dialogElement(): ConfirmDialog {
  const element = document.body.querySelector(
    'confirm-dialog'
  ) as ConfirmDialog | null;
  expect(element, 'confirm-dialog singleton is mounted').to.exist;
  return element as ConfirmDialog;
}

async function clickFooterButton(label: string) {
  const element = dialogElement();
  await element.updateComplete;
  const button = [
    ...(element.shadowRoot?.querySelectorAll('sl-button') || []),
  ].find((candidate) => candidate.textContent?.trim() === label);
  expect(button, `footer button "${label}" exists`).to.exist;
  (button as HTMLElement).click();
}

describe('confirmDialog', () => {
  afterEach(() => {
    resetConfirmDialogForTests();
    document.body
      .querySelectorAll('sl-alert')
      .forEach((alert) => alert.remove());
  });

  it('mounts a single shared dialog no matter how often it is called', async () => {
    const first = confirmDialog({ title: 'One', message: 'First question' });
    await aTimeout(0);
    const second = confirmDialog({ title: 'Two', message: 'Second question' });
    await aTimeout(0);

    expect(document.body.querySelectorAll('confirm-dialog')).to.have.length(1);
    // The superseded question resolves false instead of hanging forever.
    expect(await first).to.equal(false);

    await clickFooterButton('Confirm');
    expect(await second).to.equal(true);
  });

  it('resolves true only when the confirm button is pressed', async () => {
    const answer = confirmDialog({
      title: 'Remove agent',
      message: 'Remove Hermes from the managed agents list?',
      confirmLabel: 'Remove',
      variant: 'danger',
    });
    await aTimeout(0);

    const element = dialogElement();
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain(
      'Remove Hermes from the managed agents list?'
    );
    const dialog = element.shadowRoot?.querySelector('sl-dialog');
    expect(dialog?.getAttribute('label')).to.equal('Remove agent');

    await clickFooterButton('Remove');
    expect(await answer).to.equal(true);
  });

  it('remembers confirmed choices until the signed-in identity changes', async () => {
    const options = {
      title: 'Approve agent type',
      message: 'Approve the agent type for this account?',
      rememberKey: 'test:approve-agent-type',
    };
    const remember = async () => {
      const element = dialogElement();
      await element.updateComplete;
      const checkbox = element.shadowRoot!.querySelector('sl-checkbox')!;
      checkbox.checked = true;
      checkbox.dispatchEvent(new Event('sl-change'));
    };

    const first = confirmDialog(options);
    await remember();
    await clickFooterButton('Cancel');
    expect(await first).to.equal(false);

    const second = confirmDialog(options);
    await remember();
    await clickFooterButton('Confirm');
    expect(await second).to.equal(true);
    expect(await confirmDialog(options)).to.equal(true);

    window.dispatchEvent(new Event('auth-change'));
    const afterAuthChange = confirmDialog(options);
    await clickFooterButton('Cancel');
    expect(await afterAuthChange).to.equal(false);
  });

  it('resolves false when cancelled', async () => {
    const answer = confirmDialog({ title: 'Pause', message: 'Pause Hermes?' });
    await aTimeout(0);

    await clickFooterButton('Cancel');
    expect(await answer).to.equal(false);
  });

  it('resolves false when dismissed without answering', async () => {
    const answer = confirmDialog({ title: 'Pause', message: 'Pause Hermes?' });
    await aTimeout(0);

    const element = dialogElement();
    await element.updateComplete;
    element.shadowRoot
      ?.querySelector('sl-dialog')
      ?.dispatchEvent(new CustomEvent('sl-after-hide', { bubbles: false }));

    expect(await answer).to.equal(false);
  });

  it('renders the optional detail line under the message', async () => {
    const answer = confirmDialog({
      title: 'Remove agent',
      message: 'Remove Hermes?',
      detail: 'This also revokes its credentials.',
    });
    await aTimeout(0);

    const element = dialogElement();
    await element.updateComplete;
    expect(
      element.shadowRoot?.querySelector('.detail')?.textContent
    ).to.contain('This also revokes its credentials.');

    await clickFooterButton('Cancel');
    await answer;
  });
});

describe('confirmDialog accessibility', () => {
  let trigger: HTMLButtonElement;

  beforeEach(() => {
    trigger = document.createElement('button');
    trigger.textContent = 'Delete';
    document.body.append(trigger);
    trigger.focus();
  });

  afterEach(() => {
    resetConfirmDialogForTests();
    trigger.remove();
  });

  async function openDialog(variant?: 'danger' | 'primary') {
    const answer = confirmDialog({
      title: 'Remove agent',
      message: 'Remove the example agent?',
      detail: 'This also revokes its credentials.',
      confirmLabel: 'Remove',
      variant,
    });
    const element = dialogElement();
    await element.updateComplete;
    const root = element.shadowRoot!;
    const dialog = root.querySelector('sl-dialog') as HTMLElement & {
      updateComplete: Promise<unknown>;
    };
    await dialog.updateComplete;
    await waitUntil(
      () => dialog.hasAttribute('open') && dialog.shadowRoot,
      'dialog opened'
    );
    return { answer, element, root, dialog };
  }

  function deepActiveElement(): Element | null {
    let active = document.activeElement;
    while (active?.shadowRoot?.activeElement)
      active = active.shadowRoot.activeElement;
    return active;
  }

  it('exposes a destructive confirm as a modal alertdialog', async () => {
    const { answer, root, dialog } = await openDialog('danger');
    expect(dialog.getAttribute('role')).to.equal('alertdialog');
    expect(dialog.getAttribute('aria-modal')).to.equal('true');

    const labelId = dialog.getAttribute('aria-labelledby');
    expect(labelId, 'aria-labelledby is set').to.be.a('string');
    expect(root.getElementById(labelId!)?.textContent?.trim()).to.equal(
      'Remove agent'
    );
    const described = (dialog.getAttribute('aria-describedby') || '')
      .split(/\s+/)
      .filter(Boolean)
      .map((id) => root.getElementById(id)?.textContent?.trim());
    expect(described).to.deep.equal([
      'Remove the example agent?',
      'This also revokes its credentials.',
    ]);

    // Only one dialog node: Shoelace's own panel must not nest a second one.
    const panel = dialog.shadowRoot!.querySelector('[part~="panel"]')!;
    expect(panel.getAttribute('role')).to.not.equal('dialog');

    await clickFooterButton('Cancel');
    await answer;
  });

  it('uses the plain dialog role for non-destructive confirms', async () => {
    const { answer, dialog } = await openDialog();
    expect(dialog.getAttribute('role')).to.equal('dialog');
    await clickFooterButton('Cancel');
    await answer;
  });

  it('does not hide the host from the accessibility tree', async () => {
    const { answer, element } = await openDialog('danger');
    const display = getComputedStyle(element).display;
    expect(display).to.not.equal('contents');
    expect(display).to.not.equal('none');
    expect(element.getAttribute('aria-hidden')).to.equal(null);
    await clickFooterButton('Cancel');
    await answer;
  });

  it('moves focus to Cancel, cancels on Escape and restores focus', async () => {
    const { answer, dialog } = await openDialog('danger');
    const focusedHost = () =>
      (deepActiveElement()?.getRootNode() as ShadowRoot | null)?.host;
    await waitUntil(
      () => focusedHost()?.tagName === 'SL-BUTTON',
      'focus moved to a footer button'
    );
    expect(focusedHost()?.textContent?.trim()).to.equal('Cancel');

    // Focus is trapped: tabbing around never lands back on the page.
    for (const press of ['Tab', 'Tab', 'Tab', 'Shift+Tab']) {
      await sendKeys({ press });
      expect(document.activeElement).to.not.equal(trigger);
      let node: Node | null = deepActiveElement();
      while (node && node !== dialog)
        node = node.parentNode ?? (node as ShadowRoot).host ?? null;
      expect(node, `${press} keeps focus inside the dialog`).to.equal(dialog);
    }

    await sendKeys({ press: 'Escape' });
    expect(await answer).to.equal(false);
    await waitUntil(() => !dialog.hasAttribute('open'), 'dialog closed');
    await waitUntil(
      () => document.activeElement === trigger,
      'focus restored to the trigger'
    );
  });

  it('drops the dialog role once closed', async () => {
    const { answer, dialog } = await openDialog('danger');
    await clickFooterButton('Cancel');
    await answer;
    await waitUntil(() => !dialog.hasAttribute('open'), 'dialog closed');
    expect(dialog.hasAttribute('role')).to.equal(false);
  });
});

describe('showToast', () => {
  afterEach(() => {
    document.body
      .querySelectorAll('sl-alert')
      .forEach((alert) => alert.remove());
  });

  it('appends a Shoelace alert instead of blocking the tab', async () => {
    showToast('No user matched that username or email.', 'warning');
    await aTimeout(0);

    const alert = document.body.querySelector('sl-alert');
    expect(alert).to.exist;
    expect(alert?.getAttribute('variant')).to.equal('warning');
    expect(alert?.textContent).to.contain(
      'No user matched that username or email.'
    );
  });
});
