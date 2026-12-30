import { expect, fixture, html } from '@open-wc/testing';
import './runner-server';
import { resetConfirmDialogForTests } from './confirm-dialog';
import type { RunnerServer } from './runner-server';

describe('Runner server', () => {
  afterEach(resetConfirmDialogForTests);

  it('warns about the machine and access before sharing', async () => {
    const row = {
      name: 'Documents',
      id: 'documents',
      runner_name: 'Laptop',
      runner_online: true,
      runner_owner: true,
      runner_shared: false,
    };
    const el = await fixture<RunnerServer>(
      html`<runner-server .server=${row} manage></runner-server>`
    );
    el.shadowRoot!.querySelector('sl-button')!.click();
    const dialog = document.querySelector('confirm-dialog')!;
    await dialog.updateComplete;
    const message = dialog.shadowRoot!.textContent!;
    expect(message).to.contain('whole account');
    expect(message).to.contain('Members and their agents');
    expect(message).to.contain('Laptop with your access');
    dialog.shadowRoot!.querySelector<HTMLElement>('.cancel')!.click();
    await el.updateComplete;
    expect(el.shadowRoot!.textContent!).to.contain('Private');
    el.server = { ...row, runner_owner: false };
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('sl-button')).to.equal(null);
  });

  for (const online of [true, false]) {
    it('shows machine, availability and scope without a URL', async () => {
      const row = {
        name: 'Documents',
        id: 'documents',
        runner_name: 'Laptop',
        runner_online: online,
        runner_shared: !online,
        runner_owner: true,
      };
      const el = await fixture<RunnerServer>(
        html`<runner-server .server=${row}></runner-server>`
      );
      const text = el.shadowRoot!.textContent!;
      expect(text).to.contain('Laptop');
      expect(text).to.contain(online ? 'Online' : 'Offline');
      expect(text).to.contain(online ? 'Private' : 'Whole account');
      expect(text).to.contain('preloop runner mcp add');
      expect(el.shadowRoot!.querySelector('sl-button')).to.equal(null);
      el.manage = true;
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('sl-button')).to.exist;
    });
  }
});
