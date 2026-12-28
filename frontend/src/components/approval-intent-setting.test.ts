import { expect, fixture, html } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import type { ConsoleSession } from '../console-session';
import { ToolRulePage } from '../views/authed/tool-rule-page';
import {
  ApprovalIntentSetting,
  approvalIntentViewer,
} from './approval-intent-setting';
import { ApprovalWorkflowDialog } from './approval-workflow-dialog';

const reader = { id: 'member', account_id: 'account' };
const workflow = ['view_policies', 'manage_approval_routes'];
const editor = [...workflow, 'manage_policies'];

describe('Account justification access', () => {
  const sandbox = sinon.createSandbox();
  let cache: ConsoleReadCache;
  let load: sinon.SinonStub;

  beforeEach(() => {
    cache = new ConsoleReadCache({
      account: reader.account_id,
      person: reader.id,
      effectivePerson: reader.id,
      accessRevision: 'one',
      scope: 'account',
    });
    // Mount the hosts without starting any reads or operating the controls.
    const dialog = ApprovalWorkflowDialog.prototype as unknown as {
      _loadData(): Promise<void>;
      _loadSlackConnections(): Promise<void>;
    };
    const field = ApprovalIntentSetting.prototype as unknown as {
      load(): Promise<void>;
    };
    for (const method of ['_loadData', '_loadSlackConnections'] as const)
      sandbox.stub(dialog, method).resolves();
    load = sandbox.stub(field, 'load').resolves();
  });

  afterEach(() => {
    cache.dispose();
    sandbox.restore();
  });

  async function project(host: Element): Promise<ApprovalIntentSetting> {
    const field = host.shadowRoot!.querySelector<ApprovalIntentSetting>(
      'approval-intent-setting'
    )!;
    await field.updateComplete;
    field['mode'] = 'optional';
    await field.updateComplete;
    return field;
  }

  for (const permissions of [workflow, ['view_policies'], editor, null]) {
    it(
      'uses the route viewer’s policy access for ' +
        (permissions?.join(', ') ?? 'OSS'),
      async () => {
        const dialog = await fixture<ApprovalWorkflowDialog>(html`
          <approval-workflow-dialog
            open
            .viewer=${{ ...reader, permissions }}
          ></approval-workflow-dialog>
        `);
        const field = await project(dialog);
        const select = field.shadowRoot!.querySelector('sl-select')!;
        const readonly =
          permissions !== null && !permissions.includes('manage_policies');
        expect(select.disabled).to.equal(readonly);
        expect(select.helpText).to.include(
          readonly ? 'manage rules' : 'until you confirm'
        );
        expect(select.helpText).to.include('Per-tool');
        expect(select.value).to.equal('optional');
      }
    );
  }

  it('is a plain select in a form of plain selects', async () => {
    const field = await fixture<ApprovalIntentSetting>(
      html`<approval-intent-setting
        plain
        .viewer=${{ ...reader, permissions: editor }}
      ></approval-intent-setting>`
    );
    field['mode'] = 'optional';
    await field.updateComplete;
    const select = field.shadowRoot!.querySelector('select')!;
    expect(field.shadowRoot!.querySelector('sl-select')).to.equal(null);
    expect(select.value).to.equal('optional');
    select.value = 'required';
    select.dispatchEvent(new Event('change'));
    await field.updateComplete;
    expect(field.shadowRoot!.querySelector('.confirm')!.textContent).to.contain(
      'Required'
    );
  });

  it('does not read or expose a default while the scoped editor is pending or after revocation', async () => {
    const page = new ToolRulePage();
    Object.assign(page, {
      ready: true,
      step: 'decision',
      scoped: true,
      intentViewer: null,
    });
    page['draft'].action = 'require_approval';
    const container = await fixture<HTMLDivElement>(html`<div></div>`);
    container.append(page);
    await page.updateComplete;
    const field = await project(page);
    expect(load.called).to.be.false;
    expect(field.shadowRoot!.querySelector('sl-select')).to.be.null;
    expect(field.shadowRoot!.querySelector('sl-skeleton')).to.exist;
    page['intentViewer'] = { ...reader, permissions: workflow };
    await page.updateComplete;
    await project(page);
    expect(field.shadowRoot!.querySelector('sl-select')!.disabled).to.be.true;
    Object.assign(page, { canWorkflows: true, createWorkflow: true });
    await page.updateComplete;
    const dialog = page.shadowRoot!.querySelector<ApprovalWorkflowDialog>(
      'approval-workflow-dialog'
    )!;
    await dialog.updateComplete;
    const nested = await project(dialog);
    expect(nested.shadowRoot!.querySelector('sl-select')!.disabled).to.be.true;
    page['intentViewer'] = { ...reader, permissions: [] };
    await page.updateComplete;
    await field.updateComplete;
    expect(field.shadowRoot!.querySelector('sl-select')).to.be.null;
    expect(field['mode']).to.be.undefined;
    await dialog.updateComplete;
    await nested.updateComplete;
    expect(nested.shadowRoot!.querySelector('sl-select')).to.be.null;
    expect(load.callCount).to.equal(2);
  });

  for (const enabled of [false, true]) {
    it(
      'narrows frame grants and clears disposed scope with enabled=' + enabled,
      async () => {
        const session: ConsoleSession = {
          cache,
          enabled,
          permissions: workflow,
        };
        const field = await fixture<ApprovalIntentSetting>(html`
          <approval-intent-setting
            .session=${session}
            .viewer=${{ ...reader, permissions: editor }}
          ></approval-intent-setting>
        `);
        field['mode'] = 'optional';
        await field.updateComplete;
        expect(field.shadowRoot!.querySelector('sl-select')!.disabled).to.be
          .true;
        field.session = { ...session, permissions: [] };
        await field.updateComplete;
        expect(field['mode']).to.be.undefined;
        expect(field.shadowRoot!.querySelector('sl-select')).to.be.null;
        field.session = { ...session, permissions: editor };
        await field.updateComplete;
        field['mode'] = 'optional';
        await field.updateComplete;
        expect(field.shadowRoot!.querySelector('sl-select')!.disabled).to.be
          .false;
        cache.dispose();
        await field.updateComplete;
        expect(field.shadowRoot!.querySelector('sl-select')).to.be.null;
      }
    );
  }

  it('requires an explicit OSS result or verified legacy access', async () => {
    const field = await fixture<ApprovalIntentSetting>(
      html`<approval-intent-setting></approval-intent-setting>`
    );
    for (const viewer of [
      approvalIntentViewer(reader, undefined),
      approvalIntentViewer(reader, true),
      approvalIntentViewer({ ...reader, permissions: null }, true),
      approvalIntentViewer(
        { ...reader, permissions: editor, enroll_only: true },
        false
      ),
      { ...reader, permissions: ['manage_policies'] },
      { ...reader, permissions: [...editor, ''] },
    ]) {
      field.viewer = viewer;
      await field.updateComplete;
      expect(field.shadowRoot!.querySelector('sl-select')).to.be.null;
    }
    expect(load.called).to.be.false;
    const legacy = await fixture<ApprovalIntentSetting>(html`
      <approval-intent-setting
        .viewer=${approvalIntentViewer(reader, false)}
      ></approval-intent-setting>
    `);
    legacy['mode'] = 'optional';
    await legacy.updateComplete;
    expect(legacy.shadowRoot!.querySelector('sl-select')!.disabled).to.be.false;
    expect(load.callCount).to.equal(1);
  });

  it('keeps stable grants and retires a stale frame instead of falling back to its viewer', async () => {
    const viewer = { ...reader, permissions: editor };
    const session = { cache, enabled: false, permissions: editor };
    const field = await fixture<ApprovalIntentSetting>(html`
      <approval-intent-setting
        .session=${session}
        .viewer=${viewer}
      ></approval-intent-setting>
    `);
    field['mode'] = 'optional';
    await field.updateComplete;
    field.session = { ...session };
    field.viewer = { ...viewer };
    await field.updateComplete;
    expect(field['mode']).to.equal('optional');
    field.session = null;
    await field.updateComplete;
    expect(field.shadowRoot!.querySelector('sl-select')).to.be.null;
    expect(load.callCount).to.equal(1);
  });

  it('does not turn a withdrawn allow-list into unrestricted access', async () => {
    const field = await fixture<ApprovalIntentSetting>(html`
      <approval-intent-setting
        .viewer=${{ ...reader, permissions: workflow }}
      ></approval-intent-setting>
    `);
    field.viewer = { ...reader, permissions: null };
    await field.updateComplete;
    expect(load.callCount).to.equal(1);
    expect(field.shadowRoot!.querySelector('sl-select')).to.be.null;
  });

  it('clears the previous value before accepting a new OSS scope', async () => {
    const field = await fixture<ApprovalIntentSetting>(html`
      <approval-intent-setting
        .session=${{ cache, enabled: false, permissions: workflow }}
      ></approval-intent-setting>
    `);
    field['mode'] = 'optional';
    await field.updateComplete;
    expect(field.shadowRoot!.querySelector('sl-select')!.disabled).to.be.true;
    cache.dispose();
    cache = new ConsoleReadCache({
      ...cache.scope,
      account: 'another',
      scope: 'another',
    });
    field.session = { cache, enabled: false, permissions: null };
    await field.updateComplete;
    expect(field['mode']).to.be.undefined;
    expect(load.callCount).to.equal(2);
    field['mode'] = 'optional';
    await field.updateComplete;
    expect(field.shadowRoot!.querySelector('sl-select')!.disabled).to.be.false;
  });

  it('fails closed without grants or for an unrelated viewer', async () => {
    const field = await fixture<ApprovalIntentSetting>(
      html`<approval-intent-setting></approval-intent-setting>`
    );
    field.session = { enabled: false, permissions: editor, cache };
    field.viewer = { ...reader, account_id: 'elsewhere', permissions: editor };
    await field.updateComplete;
    expect(load.called).to.be.false;
  });
});
