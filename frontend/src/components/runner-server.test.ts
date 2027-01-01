import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { runnerEditor } from './runner-server';
import { resetConfirmDialogForTests } from './confirm-dialog';
import type { RunnerServer } from './runner-server';

describe('Runner server', () => {
  afterEach(() => {
    resetConfirmDialogForTests();
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('saves only the display name and prefix from the local editor', async () => {
    localStorage.setItem('accessToken', 'test');
    const request = sinon
      .stub(window, 'fetch')
      .callsFake(async () => Response.json({}));
    const saved = sinon.spy();
    const dialog = await fixture(
      runnerEditor(
        {
          id: 'documents',
          name: 'Documents',
          runner_owner: true,
          runner_local_name: '-docs',
        },
        false,
        () => {},
        saved
      )
    );
    const el = dialog.querySelector<RunnerServer>('runner-server')!;
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect(root.textContent).to.contain('preloop runner mcp update -- -docs');
    expect(root.textContent).to.contain(
      'preloop runner mcp update --ask-token -- -docs'
    );
    const [name, prefix] = root.querySelectorAll('sl-input');
    name.value = 'Local documents';
    prefix.value = 'local';
    await Promise.all([name.updateComplete, prefix.updateComplete]);
    expect(name.checkValidity()).to.be.true;
    expect(prefix.checkValidity()).to.be.true;
    const button = root.querySelector('sl-button')!;
    button.click();
    await waitUntil(() => saved.called);
    const writes = request
      .getCalls()
      .filter((call) => call.args[1]?.method === 'PUT');
    expect(writes).to.have.length(1);
    expect(String(writes[0].args[0])).to.include('/mcp-servers/documents');
    expect(JSON.parse(String(writes[0].args[1]?.body))).to.deep.equal({
      name: 'Local documents',
      tool_prefix: 'local',
    });
    expect(saved.calledOnce).to.be.true;
  });

  it('never puts arbitrary display names into a shell command', async () => {
    const row = { name: '$(example)', id: 'docs', runner_owner: true };
    const el = await fixture<RunnerServer>(
      html`<runner-server .server=${row}></runner-server>`
    );
    expect(el.shadowRoot!.querySelector('code')).to.equal(null);
  });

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
      expect(text).to.contain('preloop runner mcp update Documents');
      el.edit = true;
      el.server = { ...row, name: 'New name', runner_local_name: 'Documents' };
      await el.updateComplete;
      expect(el.shadowRoot!.textContent).to.contain(
        'preloop runner mcp update Documents'
      );
      expect(el.shadowRoot!.querySelectorAll('sl-input')).to.have.length(2);
      el.edit = false;
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('sl-button')).to.equal(null);
      el.manage = true;
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('sl-button')).to.exist;
    });
  }
});
