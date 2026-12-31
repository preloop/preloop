import {
  expect,
  fixture,
  html,
  nextFrame,
  oneEvent,
  waitUntil,
} from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import type SlButton from '@shoelace-style/shoelace/dist/components/button/button.js';
import { invalidateUserProfileCache, invalidateApiCaches } from '../../api';
import { toolSetRequest } from '../../services/tool-sets';
import type { PreloopDeployWizard } from '../../components/preloop-deploy-wizard';
import type { MCPSetupDialog } from '../../components/mcp-setup-dialog';
import type { ToolsView } from './tools-view';
import './tools-view';

describe('Classic Tools → Connect an agent', () => {
  const documents = {
    id: 'set-a',
    name: 'Documents',
    slug: 'docs',
    enabled: true,
    include_builtins: true,
    members: [],
    rules: [],
  };
  const owner = { kind: 'users', id: 'member-b', name: 'Member B' };
  const profile = {
    id: 'member-a',
    account_id: 'workspace',
    permissions: ['manage_own_agents', 'manage_account'],
  };
  let sets: (typeof documents)[];
  let callerReads: number;
  let callers: (typeof owner)[];
  let user: typeof profile;
  let identity: () => Promise<Response>;
  let access: () => Promise<Response>;
  let catalogue: boolean;
  let summary: () => Promise<Response>;
  let setReads: number;
  let choices: () => Promise<Response>;
  let requests: unknown[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'inert');
    sets = [documents];
    user = profile;
    identity = async () => Response.json(user);
    access = async () => Response.json({ can_manage: true, assignments: [] });
    callerReads = 0;
    callers = [owner];
    catalogue = true;
    summary = async () =>
      catalogue
        ? Response.json([{ source: 'builtin', name: 'list_documents' }])
        : new Response(null, { status: 403 });
    setReads = 0;
    choices = async () => Response.json(sets);
    requests = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input).split('?')[0];
      if (init?.method && init.method !== 'GET') {
        requests.push([init.method, url, JSON.parse(String(init.body))]);
        return Response.json({ detail: 'Refused by fixture' }, { status: 409 });
      }
      if (url.endsWith('/auth/users/me')) return identity();
      if (url.endsWith('/tool-sets/mine')) return access();
      if (url.endsWith('/tool-sets/callers')) {
        callerReads++;
        return Response.json(callers);
      }
      if (url.includes('/tool-sets/selection/')) {
        expect(init?.cache).to.equal('no-store');
        const result = await choices();
        if (!result.ok) return result;
        const set = (await result.json()).find((row: typeof documents) =>
          url.endsWith('/' + row.id)
        );
        return set ? Response.json(set) : new Response(null, { status: 404 });
      }
      if (url.endsWith('/tool-sets')) {
        setReads++;
        return choices();
      }
      if (url.endsWith('/tools/summary')) return summary();
      if (url.endsWith('/features')) return Response.json({ features: {} });
      if (url.endsWith('/agents')) return Response.json({ items: [] });
      return Response.json([]);
    });
  });

  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  function change(root: ShadowRoot, selector: string, value: string): void {
    const field = root.querySelector<HTMLInputElement>(selector)!;
    field.value = value;
    field.dispatchEvent(
      new Event(field.localName === 'sl-input' ? 'sl-input' : 'sl-change')
    );
  }

  async function selectSet(): Promise<ToolsView> {
    const view = await fixture<ToolsView>(html`<tools-view></tools-view>`);
    const root = view.shadowRoot!;
    const panel = (): ShadowRoot | null | undefined =>
      root.querySelector('tool-sets-panel')?.shadowRoot;
    await waitUntil(() => !!panel()?.querySelector('option[value="set-a"]'));
    const field = panel()!.querySelector('select')!;
    field.value = documents.id;
    field.dispatchEvent(new Event('change'));
    await view.updateComplete;
    return view;
  }

  async function selectDocuments(): Promise<MCPSetupDialog> {
    const view = await selectSet();
    const root = view.shadowRoot!;
    const connect = Array.from(root.querySelectorAll('sl-button')).find(
      (button) => button.textContent?.includes('Connect an agent')
    )!;
    connect.click();
    await view.updateComplete;
    const dialog = root.querySelector<MCPSetupDialog>('mcp-setup-dialog')!;
    expect(dialog.setSlug).to.equal('docs');
    expect(dialog.shadowRoot!.textContent).to.include('/mcp/v1/sets/docs');
    return dialog;
  }

  async function setupRefresh(): Promise<{
    view: ToolsView;
    root: ShadowRoot;
    connect: SlButton;
    dialog: MCPSetupDialog;
    refresh: SlButton;
  }> {
    const previous = location.href;
    history.replaceState({}, '', '/console/tools?setup=mcp');
    const view = await selectSet().finally(() =>
      history.replaceState({}, '', previous)
    );
    const root = view.shadowRoot!;
    const connect = root.querySelector<SlButton>('[data-connect-agent]')!;
    const dialog = root.querySelector<MCPSetupDialog>('mcp-setup-dialog')!;
    const guide = root.querySelector('mcp-connection-setup')!;
    const refresh = Array.from(
      guide.shadowRoot!.querySelectorAll('sl-button')
    ).find((button) => button.textContent?.includes('Refresh setup status'))!;
    return { view, root, connect, dialog, refresh };
  }

  async function openWithKeyboard(): Promise<{
    root: ShadowRoot;
    connect: SlButton;
    dialog: MCPSetupDialog;
    client: ShadowRoot;
    modal: HTMLElementTagNameMap['sl-dialog'];
  }> {
    const view = await selectSet();
    const root = view.shadowRoot!;
    const connect = root.querySelector<SlButton>('[data-connect-agent]')!;
    const dialog = root.querySelector<MCPSetupDialog>('mcp-setup-dialog')!;
    const client = dialog.shadowRoot!;
    const modal = client.querySelector('sl-dialog')!;
    const shown = oneEvent(modal, 'sl-after-show');
    connect.focus();
    await sendKeys({ press: 'Enter' });
    await shown;
    return { root, connect, dialog, client, modal };
  }

  it('returns focus to Connect an agent on Escape after Back', async () => {
    const { root, connect, dialog, client, modal } = await openWithKeyboard();

    client.querySelector<HTMLElement>('sl-switch')!.click();
    change(client, '#agent', 'custom');
    await dialog.updateComplete;
    const wizard = client.querySelector('preloop-deploy-wizard')!;
    await waitUntil(
      () => !!wizard.shadowRoot?.querySelector('[value="set-a"]')
    );
    wizard.shadowRoot!.querySelector<HTMLElement>('.wizard-back')!.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => client.activeElement?.id === 'agent');
    expect(client.querySelector('sl-switch')!.checked).to.be.true;

    const hidden = oneEvent(modal, 'sl-after-hide');
    await sendKeys({ press: 'Escape' });
    await hidden;
    expect(dialog.open).to.be.false;
    await waitUntil(() => root.activeElement === connect);
    expect(requests).to.be.empty;
  });

  it('returns to the opener after Escape from the Custom dialog close button', async () => {
    const { root, connect, client, dialog, modal } = await openWithKeyboard();
    client.querySelector<HTMLElement>('#agent')!.focus();
    change(client, '#agent', 'custom');
    await dialog.updateComplete;
    const wizard = client.querySelector('preloop-deploy-wizard')!;
    await waitUntil(
      () => !!wizard.shadowRoot?.querySelector('[value="set-a"]')
    );
    const close = modal.shadowRoot!.querySelector<HTMLElement>(
      '[part="close-button"]'
    )!;
    close.focus();
    expect(close.matches(':focus-within')).to.be.true;
    const hidden = oneEvent(modal, 'sl-after-hide');
    await sendKeys({ press: 'Escape' });
    await hidden;
    await waitUntil(() => root.activeElement === connect);
    expect(dialog.open).to.be.false;
    expect(root.activeElement).to.equal(connect);
    expect(connect.shadowRoot!.activeElement?.localName).to.equal('button');
    expect(requests).to.be.empty;
  });

  it('respects a different focus destination during dismissal', async () => {
    const { root, connect, modal } = await openWithKeyboard();
    const other = root.querySelector<SlButton>('[data-mcp-setup]')!;
    const focus = sinon.spy(connect, 'focus');
    modal.addEventListener('sl-after-hide', () => other.focus(), {
      once: true,
    });
    const hidden = oneEvent(modal, 'sl-after-hide');
    await sendKeys({ press: 'Escape' });
    await hidden;
    await nextFrame();
    await nextFrame();
    expect(root.activeElement).to.equal(other);
    expect(focus.called).to.be.false;
    expect(requests).to.be.empty;
  });

  it('cancels focus return when another dialog opens', async () => {
    const { connect, modal } = await openWithKeyboard();
    const other = await fixture<HTMLElementTagNameMap['sl-dialog']>(
      html`<sl-dialog label="Review"></sl-dialog>`
    );
    const focus = sinon.spy(connect, 'focus');
    const shown = oneEvent(other, 'sl-after-show');
    modal.addEventListener('sl-after-hide', () => void other.show(), {
      once: true,
    });
    await sendKeys({ press: 'Escape' });
    await shown;
    await nextFrame();
    expect(other.matches(':focus-within')).to.be.true;
    expect(focus.called).to.be.false;
    expect(requests).to.be.empty;
  });

  it('keeps a selection on renewal and withdraws it on a permission change', async () => {
    const { view, root, dialog, connect } = await setupRefresh();
    invalidateApiCaches('refresh');
    await view.updateComplete;
    expect(dialog.selectedSet?.id).to.equal(documents.id);
    connect.click();
    await view.updateComplete;
    user = { ...user, permissions: ['view_tools'] };
    await view['loadData']();
    await view.updateComplete;
    expect(dialog.open).to.be.false;
    expect(dialog.selectedSet).to.be.null;
    expect(connect.disabled).to.be.true;
    expect(
      root.querySelector('tool-sets-panel')?.shadowRoot?.querySelector('select')
        ?.value
    ).to.equal('');
    expect(requests).to.be.empty;
  });

  it('ignores the initial managed setup profile if sign-out comes first', async () => {
    const dialog = await selectDocuments();
    invalidateUserProfileCache();
    let finish!: (response: Response) => void;
    identity = () => new Promise((resolve) => (finish = resolve));
    const wizard = await fixture<PreloopDeployWizard>(
      html`<preloop-deploy-wizard
        .initialPath=${'custom'}
      ></preloop-deploy-wizard>`
    );
    await waitUntil(() => !!finish);
    invalidateApiCaches();
    finish(Response.json(profile));
    await new Promise((resolve) => requestAnimationFrame(resolve));
    await wizard.updateComplete;
    expect(wizard['setupAllowed']).to.be.false;
    expect(
      !!wizard.shadowRoot!.querySelector(
        '[label="Owner"], [name="display_name"]'
      )
    ).to.be.false;
    expect(dialog.open).to.be.false;
    expect(requests).to.be.empty;
  });

  it('invalidates a held submission on sign-out before a late profile', async () => {
    const wizard = await custom(await selectDocuments());
    await chooseOwner(wizard);
    await waitUntil(() => !primary(wizard.shadowRoot!).disabled);
    let finish!: (response: Response) => void;
    identity = () => new Promise((resolve) => (finish = resolve));
    const pending = wizard['handleCustomRegister']();
    await waitUntil(() => !!finish);
    invalidateApiCaches();
    finish(Response.json(profile));
    await pending;
    expect(requests).to.be.empty;
  });

  it('withdraws an open editor and ignores old choices on sign-out', async () => {
    const { view, root, dialog, connect } = await setupRefresh();
    connect.click();
    await view.updateComplete;
    let finish!: (response: Response) => void;
    choices = () => new Promise((resolve) => (finish = resolve));
    const pending = view['loadData']();
    await waitUntil(() => !!finish);
    localStorage.removeItem('accessToken');
    window.dispatchEvent(new CustomEvent('auth-change'));
    finish(Response.json([documents]));
    await pending;
    await view.updateComplete;
    expect(view['tools']).to.be.empty;
    expect(dialog.open).to.be.false;
    expect(
      root.querySelectorAll(
        'tool-sets-panel, [data-connect-agent], mcp-setup-dialog'
      ).length
    ).to.equal(0);
    expect(requests).to.be.empty;
  });

  for (const status of [401, 403]) {
    it(`clears the previous setup when both reads return ${status}`, async () => {
      const { view, root, connect, dialog, refresh } = await setupRefresh();
      connect.click();
      await view.updateComplete;
      await dialog.updateComplete;
      expect(dialog.open).to.be.true;
      expect(dialog.shadowRoot!.textContent).to.include('/sets/docs');
      const refused = async () =>
        Response.json({ error: 'Unavailable' }, { status });
      const allowed = summary;
      summary = access = refused;
      refresh.click();
      await view.updateComplete;
      await waitUntil(() => !refresh.isConnected || !refresh.loading);
      expect(
        root.querySelectorAll(
          'tool-sets-panel, tools-editor-component, mcp-connection-setup'
        ).length
      ).to.equal(0);
      expect(dialog.open).to.be.false;
      expect(dialog.shadowRoot!.querySelector('pre, sl-copy-button')).to.be
        .null;
      expect(root.querySelector('[data-connect-agent]')).to.be.null;
      summary = allowed;
      access = async () => Response.json({ can_manage: true, assignments: [] });
      root.querySelector<SlButton>('[role="alert"] sl-button')!.click();
      await waitUntil(() => !!root.querySelector('tool-sets-panel'));
      const restored = root.querySelector<SlButton>('[data-connect-agent]')!;
      expect(restored.disabled).to.be.true;
      root.querySelector<SlButton>('[role="alert"] sl-button')!.click();
      await view.updateComplete;
      expect(restored.disabled).to.be.false;
      restored.click();
      await view.updateComplete;
      const next = root.querySelector<MCPSetupDialog>('mcp-setup-dialog')!;
      expect(next.open).to.be.true;
      expect(next.selectedSet).to.be.null;
      expect(next.shadowRoot!.textContent).not.to.include('/sets/docs');
      expect(requests).to.be.empty;
    });
  }

  it('ignores a previous refresh that finishes after access changes', async () => {
    const view = await selectSet();
    const root = view.shadowRoot!;
    let finish!: (response: Response) => void;
    summary = () => new Promise((resolve) => (finish = resolve));
    const previous = view['loadData']();
    expect(finish).to.be.a('function');
    summary = access = async () => new Response(null, { status: 403 });
    const refusal = sinon.spy(summary);
    summary = refusal;
    try {
      const latest = view['loadData']();
      expect(refusal.calledOnce).to.be.true;
      await latest;
    } finally {
      finish(Response.json([{ source: 'builtin', name: 'previous_result' }]));
      await previous;
    }
    await view.updateComplete;
    expect(view['tools']).to.be.empty;
    expect(view['memberAccess']).to.be.null;
    expect(view['selectedToolSet']).to.be.null;
    expect(root.querySelector('[data-connect-agent]')).to.be.null;
    expect(requests).to.be.empty;
  });

  it('keeps disabled sets editable without offering setup', async () => {
    sets = [{ ...documents, enabled: false }];
    const view = await selectSet();
    const root = view.shadowRoot!;
    const panel = root.querySelector('tool-sets-panel')!.shadowRoot!;
    expect(panel.querySelector('form')).to.exist;
    expect(!!panel.querySelector('.endpoint')).to.be.false;
    expect(root.querySelector<SlButton>('[data-connect-agent]')!.disabled).to.be
      .true;
    expect(requests).to.be.empty;
  });

  for (const reason of ['disabled', 'removed', 'replaced']) {
    it(`refreshes a ${reason} selection without offering its endpoint`, async () => {
      const { view, root, refresh, connect, dialog } = await setupRefresh();
      const reads = setReads;
      invalidateUserProfileCache();
      sets =
        reason === 'removed'
          ? []
          : [
              {
                ...documents,
                enabled: reason !== 'disabled',
                id: reason === 'replaced' ? 'set-b' : documents.id,
              },
            ];
      refresh.click();
      await view.updateComplete;
      await waitUntil(() => !refresh.loading);
      expect(setReads - reads).to.equal(1);
      const panel = root.querySelector('tool-sets-panel')!.shadowRoot!;
      expect(!!panel.querySelector('.endpoint')).to.be.false;
      expect(connect.disabled).to.be.true;
      connect.click();
      await view.updateComplete;
      expect(dialog.open).to.be.false;
      expect(dialog.selectedSet).to.be.null;
      if (reason === 'disabled') {
        expect(panel.querySelector('form')).to.exist;
        const select = panel.querySelector('select')!;
        expect(select.value).to.equal(documents.id);
        select.value = '';
        select.dispatchEvent(new Event('change'));
      } else {
        expect(panel.querySelector('option[value="set-a"]')).to.be.null;
        root.querySelector<SlButton>('[role="alert"] sl-button')!.click();
      }
      await view.updateComplete;
      expect(connect.disabled).to.be.false;
      connect.click();
      await view.updateComplete;
      expect(dialog.open).to.be.true;
      expect(dialog.setSlug).to.equal('');
      expect(requests).to.be.empty;
    });
  }

  it('keeps unsaved edits and requires a successful read after a temporary error', async () => {
    const { view, root, refresh, connect, dialog } = await setupRefresh();
    const panel = root.querySelector('tool-sets-panel')!.shadowRoot!;
    const field = panel.querySelector<HTMLInputElement>('[label="Name"]')!;
    change(panel, '[label="Name"]', 'Working draft');
    const allowed = summary;
    summary = async () => new Response(null, { status: 503 });
    refresh.click();
    await view.updateComplete;
    await waitUntil(() => !refresh.loading);
    expect(connect.disabled).to.be.true;
    expect(panel.querySelector('.endpoint')).to.be.null;
    expect(field.isConnected).to.be.true;
    summary = allowed;
    root.querySelector<SlButton>('[role="alert"] sl-button')!.click();
    await waitUntil(() => !connect.disabled);
    expect(field.isConnected).to.be.true;
    expect(field.value).to.equal('Working draft');
    expect(dialog.selectedSet?.id).to.equal(documents.id);
    expect(panel.querySelector('.endpoint')).to.exist;
    expect(requests).to.be.empty;
  });

  for (const result of ['retained', 'denied', 'member', 'changed account']) {
    it(`reconciles the selected set after a setup refresh (${result})`, async () => {
      const { view, root, connect, dialog, refresh } = await setupRefresh();
      let finish!: (response: Response) => void;
      access = () => new Promise((resolve) => (finish = resolve));
      if (result === 'changed account') {
        user = { ...profile, account_id: 'workspace-b' };
        invalidateUserProfileCache();
      }
      refresh.click();
      await view.updateComplete;
      expect(connect.disabled).to.be.true;
      finish(
        result === 'denied'
          ? new Response(null, { status: 403 })
          : Response.json({
              can_manage: result !== 'member',
              assignments:
                result === 'member'
                  ? [
                      {
                        name: 'Reports',
                        slug: 'reports',
                        source: 'member',
                        label: 'Member',
                        enabled: true,
                      },
                    ]
                  : [],
            })
      );
      await waitUntil(() => !refresh.loading);
      if (result === 'retained') {
        expect(connect.disabled).to.be.false;
        expect(dialog.selectedSet?.id).to.equal(documents.id);
        expect(dialog.setSlug).to.equal(documents.slug);
      } else {
        expect(dialog.selectedSet).to.be.null;
        expect(dialog.setSlug).to.equal('');
        expect(dialog.inheritedSlug).to.equal(
          result === 'member' ? 'reports' : ''
        );
        expect(connect.disabled).to.be.true;
        connect.click();
        await view.updateComplete;
        expect(dialog.open).to.be.false;
        expect(root.querySelector('tools-editor-component')).to.exist;
        const panel = root.querySelector('tool-sets-panel');
        if (result === 'changed account') {
          expect(panel!.shadowRoot!.querySelector('select')!.value).to.equal(
            ''
          );
        } else {
          expect(panel).to.be.null;
        }
        const notice = root.querySelector('[role="alert"]')!;
        expect(notice.textContent).to.contain('selected tool set');
        if (result === 'member') {
          notice.querySelector('sl-button')!.click();
          await view.updateComplete;
          expect(connect.disabled).to.be.false;
          expect(root.activeElement).to.equal(connect);
          expect(dialog.selectedSet).to.be.null;
        }
      }
      expect(requests).to.be.empty;
    });
  }

  async function custom(dialog: MCPSetupDialog): Promise<PreloopDeployWizard> {
    change(dialog.shadowRoot!, '[label="Agent"]', 'custom');
    await dialog.updateComplete;
    const wizard = dialog.shadowRoot!.querySelector('preloop-deploy-wizard')!;
    await wizard.updateComplete;
    change(wizard.shadowRoot!, '[name="display_name"]', 'Review agent');
    await wizard.updateComplete;
    return wizard;
  }

  function primary(root: ShadowRoot): HTMLButtonElement {
    return root.querySelector<HTMLButtonElement>(
      '.wizard-actions [variant="primary"]'
    )!;
  }

  async function chooseOwner(wizard: PreloopDeployWizard): Promise<void> {
    const root = wizard.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[value="member-b"]'));
    change(root, '[label="Owner"]', owner.id);
    await wizard.updateComplete;
  }

  const expected = {
    display_name: 'Review agent',
    owner_user_id: owner.id,
    tool_set_id: documents.id,
  };

  for (const [reason, next] of [
    ['missing', []],
    ['disabled', [{ ...documents, enabled: false }]],
    ['replaced under the same slug', [{ ...documents, id: 'set-b' }]],
    ['edited', [{ ...documents, include_builtins: false }]],
  ] as const) {
    it(`requires a new choice when the selection is ${reason}`, async () => {
      const dialog = await selectDocuments();
      sets = [...next];
      const wizard = await custom(dialog);
      await chooseOwner(wizard);
      const root = wizard.shadowRoot!;
      expect(primary(root).disabled).to.be.true;
      expect(root.querySelector('[role="alert"]')?.textContent).to.include(
        'Documents'
      );
      expect(root.querySelector('[data-empty-set]')).to.be.null;
      // A stale event must be harmless even if it bypasses the disabled button.
      primary(root).dispatchEvent(new Event('click'));
      await wizard.updateComplete;
      expect(requests).to.be.empty;
      if (reason === 'disabled')
        expect(root.querySelector('sl-option[value="set-a"]')).to.have.property(
          'disabled',
          true
        );
      change(root, '[label="Tool set"]', 'account');
      await wizard.updateComplete;
      expect(root.querySelector('.wizard-summary')?.textContent).to.include(
        'No direct assignment'
      );
      primary(root).click();
      await waitUntil(() => requests.length > 0);
      expect(requests).to.deep.equal([
        [
          'POST',
          '/api/v1/agents',
          {
            display_name: expected.display_name,
            owner_user_id: owner.id,
          },
        ],
      ]);
    });
  }

  for (const usage of ['mcp', 'models', 'both']) {
    it(`reviews and sends the selected owner and set for ${usage}`, async () => {
      const wizard = await custom(await selectDocuments());
      const root = wizard.shadowRoot!;
      await chooseOwner(wizard);
      change(root, '[name="usage"]', usage);
      await waitUntil(() => !primary(root).disabled);
      if (usage !== 'mcp') {
        primary(root).click();
        await wizard.updateComplete;
      }
      const summary = root.querySelector('.wizard-summary')!.textContent!;
      for (const label of ['Review agent', 'Documents', owner.name, 'docs'])
        expect(summary).to.include(label);
      primary(root).click();
      await waitUntil(() => root.textContent!.includes('Refused by fixture'));
      expect(requests).to.deep.equal([['POST', '/api/v1/agents', expected]]);
      expect(primary(root).disabled).to.be.false;
    });
  }

  it('checks again at submit after review and retains the draft on failure', async () => {
    const wizard = await custom(await selectDocuments());
    const root = wizard.shadowRoot!;
    await chooseOwner(wizard);
    change(root, '[name="usage"]', 'both');
    await waitUntil(() => !primary(root).disabled);
    primary(root).click();
    await wizard.updateComplete;
    sets = [{ ...documents, enabled: false }];
    primary(root).click();
    await waitUntil(() => !!root.querySelector('[role="alert"]'));
    expect(requests).to.be.empty;
    expect(root.querySelector('[name="display_name"]')).to.have.property(
      'value',
      expected.display_name
    );
    expect(root.querySelector('[label="Owner"]')).to.have.property(
      'value',
      owner.id
    );
    expect(primary(root).disabled).to.be.true;
  });

  it('retains the review and rechecks the owner after a transient profile failure', async () => {
    const wizard = await custom(await selectDocuments());
    await chooseOwner(wizard);
    const root = wizard.shadowRoot!;
    await waitUntil(() => !primary(root).disabled);
    identity = async () => new Response(null, { status: 503 });
    primary(root).click();
    await waitUntil(() =>
      root.textContent!.includes('Could not verify your account')
    );
    expect(root.querySelector('.wizard-summary')?.textContent).to.include(
      owner.name
    );
    expect(requests).to.be.empty;
    identity = async () => Response.json(user);
    callers = [];
    primary(root).click();
    await waitUntil(() =>
      root.textContent!.includes('Could not confirm the selected owner')
    );
    expect(primary(root).disabled).to.be.true;
    expect(requests).to.be.empty;
  });

  it('does not join an older in-flight tool set read at submit', async () => {
    const wizard = await custom(await selectDocuments());
    const root = wizard.shadowRoot!;
    await chooseOwner(wizard);
    await waitUntil(() => !primary(root).disabled);
    let release!: (response: Response) => void;
    choices = () => new Promise((resolve) => (release = resolve));
    const previous = toolSetRequest();
    await waitUntil(() => !!release);
    choices = async () => Response.json([{ ...documents, id: 'replacement' }]);
    const reads = callerReads;
    primary(root).click();
    await waitUntil(() => callerReads > reads);
    release(Response.json([documents]));
    await previous;
    await waitUntil(
      () => !!requests.length || !!root.querySelector('[role=alert]')
    );
    expect(requests).to.be.empty;
    expect(primary(root).disabled).to.be.true;
  });

  it('invalidates acknowledgement on owner change and usage changes after Back', async () => {
    const dialog = await selectDocuments();
    catalogue = false;
    const wizard = await custom(dialog);
    const root = wizard.shadowRoot!;
    const accept = async (): Promise<void> => {
      await waitUntil(() => !!root.querySelector('[data-empty-set]'));
      const ack = root.querySelector<HTMLInputElement>('[data-empty-set]')!;
      expect(ack.checked).to.be.false;
      ack.checked = true;
      ack.dispatchEvent(new Event('sl-change'));
      await wizard.updateComplete;
      expect(primary(root).disabled).to.be.false;
    };
    await accept();
    await chooseOwner(wizard);
    expect(primary(root).disabled).to.be.true;
    change(root, '[name="usage"]', 'both');
    await accept();
    primary(root).click();
    await wizard.updateComplete;
    root.querySelector<HTMLElement>('.wizard-back')!.click();
    await wizard.updateComplete;
    change(root, '[name="usage"]', 'mcp');
    await accept();
    primary(root).click();
    await waitUntil(() => requests.length > 0);
    expect(requests).to.deep.equal([['POST', '/api/v1/agents', expected]]);
  });

  it('blocks a late lookup, supports retry and ignores a cancelled review', async () => {
    const dialog = await selectDocuments();
    let finish!: (value: Response) => void;
    choices = () => new Promise((resolve) => (finish = resolve));
    const wizard = await custom(dialog);
    const root = wizard.shadowRoot!;
    await waitUntil(() => !!finish);
    expect(primary(root).disabled).to.be.true;
    finish(new Response(null, { status: 503 }));
    await waitUntil(() => !!root.querySelector('[role="alert"]'));
    expect(primary(root).disabled).to.be.true;
    choices = async () => Response.json([documents]);
    root.querySelector<HTMLElement>('[role="alert"] sl-button')!.click();
    await chooseOwner(wizard);
    await waitUntil(() => !primary(root).disabled);
    let resolveReview!: (value: Response) => void;
    choices = () => new Promise((resolve) => (resolveReview = resolve));
    primary(root).click();
    await waitUntil(() => !!resolveReview);
    dialog.open = false;
    await dialog.updateComplete;
    resolveReview(Response.json([documents]));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(requests).to.be.empty;
  });

  it('keeps a personal sign-in endpoint separate from a managed agent assignment', async () => {
    user = { ...profile, permissions: ['manage_own_agents'] };
    const dialog = await fixture<MCPSetupDialog>(html`
      <mcp-setup-dialog
        open
        .assignedSets=${['Documents']}
        .inheritedSlug=${'docs'}
      ></mcp-setup-dialog>
    `);
    expect(dialog.shadowRoot!.textContent).to.include('/mcp/v1/sets/docs');
    const wizard = await custom(dialog);
    const root = wizard.shadowRoot!;
    await waitUntil(() => !primary(root).disabled);
    expect(root.querySelector('[label="Owner"]')).to.be.null;
    expect(root.querySelector('.wizard-summary')?.textContent).to.include(
      'No direct assignment'
    );
    primary(root).click();
    await waitUntil(() => requests.length > 0);
    expect(requests).to.deep.equal([
      ['POST', '/api/v1/agents', { display_name: expected.display_name }],
    ]);
  });

  it('waits for the profile and refuses to drop a direct set for a member', async () => {
    const dialog = await selectDocuments();
    invalidateUserProfileCache();
    let finish!: (value: Response) => void;
    identity = () => new Promise((resolve) => (finish = resolve));
    const wizard = await custom(dialog);
    const root = wizard.shadowRoot!;
    expect(primary(root).disabled).to.be.true;
    finish(Response.json({ ...profile, permissions: ['manage_own_agents'] }));
    await waitUntil(() => !!root.querySelector('[role="alert"]'));
    expect(primary(root).disabled).to.be.true;
    expect(requests).to.be.empty;
  });

  it('does not send an obsolete assignment if the host clears the selection during review', async () => {
    const dialog = await selectDocuments();
    const wizard = await custom(dialog);
    const root = wizard.shadowRoot!;
    await chooseOwner(wizard);
    await waitUntil(() => !primary(root).disabled);
    let resolveReview!: (value: Response) => void;
    choices = () => new Promise((resolve) => (resolveReview = resolve));
    primary(root).click();
    await waitUntil(() => !!resolveReview);
    dialog.selectedSet = null;
    dialog.setSlug = '';
    await dialog.updateComplete;
    await wizard.updateComplete;
    resolveReview(Response.json([documents]));
    await waitUntil(() => !!dialog.shadowRoot!.querySelector('[role="alert"]'));
    expect(wizard.isConnected).to.be.false;
    expect(
      dialog.shadowRoot!.querySelector(
        'pre,sl-copy-button,preloop-deploy-wizard'
      )
    ).to.be.null;
    expect(requests).to.be.empty;
  });

  it('blocks submission in the editor and reviews the saved inline set', async () => {
    const wizard = await custom(await selectDocuments());
    const root = wizard.shadowRoot!;
    await chooseOwner(wizard);
    await waitUntil(() => !primary(root).disabled);
    root.querySelector<HTMLElement>('[data-create-set]')!.click();
    await waitUntil(() => !!root.querySelector('tool-sets-panel'));
    expect(primary(root).disabled).to.be.true;
    const created = {
      ...documents,
      id: 'set-b',
      name: 'Reports',
      slug: 'reports',
    };
    sets.push(created);
    root
      .querySelector('tool-sets-panel')!
      .dispatchEvent(new CustomEvent('tool-set-created', { detail: created }));
    await wizard.updateComplete;
    expect(root.querySelector('.wizard-summary')?.textContent).to.include(
      'Reports'
    );
    primary(root).click();
    await waitUntil(() => requests.length > 0);
    expect(requests).to.deep.equal([
      ['POST', '/api/v1/agents', { ...expected, tool_set_id: created.id }],
    ]);
  });

  for (const lost of [
    'owner',
    'identity',
    'owner label',
    'permission',
    'registration permission',
  ]) {
    it(`does not submit after losing the reviewed ${lost}`, async () => {
      const wizard = await custom(await selectDocuments());
      const root = wizard.shadowRoot!;
      await chooseOwner(wizard);
      await waitUntil(() => !primary(root).disabled);
      if (lost === 'owner') callers = [];
      if (lost === 'owner label')
        callers = [{ ...owner, name: 'Updated member' }];
      if (lost === 'identity') user = { ...profile, id: 'member-c' };
      if (lost === 'permission')
        user = { ...profile, permissions: ['manage_own_agents'] };
      if (lost === 'registration permission')
        user = { ...profile, permissions: ['manage_account'] };
      primary(root).click();
      await waitUntil(() => !!root.querySelector('[role="alert"]'));
      expect(requests).to.be.empty;
      if (lost.startsWith('owner')) expect(primary(root).disabled).to.be.true;
      else expect(primary(root)).to.be.null;
    });
  }
});
