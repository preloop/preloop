import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys, emulateMedia, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import {
  boundary,
  minorUnits,
  refundExpression,
  type Draft,
} from './rule-matches';
import type { RuleDirectory } from './rule-directory';
import type { WriteRule } from './write-rule';
import type { ToolDirectoryList } from './tool-directory';
import './rule-directory';
import '../views/authed/tools-view';
import '../views/authed/policies-view';

const tool = {
  adapters: [],
  id: 'server/refund',
  name: 'refund',
  source_name: 'Payments',
  source: 'mcp',
  fields: { amount: 'integer', currency: 'string' },
  revision: 'inventory',
};
const flow = {
  id: 'review',
  name: 'Finance',
  channel: 'Inbox',
  ready: true,
  timeout: 300,
  unanswered: 'Refuse',
  reviewers: 'Finance team',
  used: 1,
  rules: ['Refunds'],
  state: 'Ready',
  revision: 'workflow',
};
const items = Array.from({ length: 50 }, (_, i) => ({
  id: String(i),
  name: 'Check ' + i,
  tool_name: 'lookup',
  source: 'Server',
  action: 'deny',
  is_enabled: true,
  priority: i,
}));
const original = location.href;
function button(root: ShadowRoot, name: string): HTMLElement {
  const result = Array.from(
    root.querySelectorAll<HTMLElement>('sl-button')
  ).find((el) => el.textContent?.trim() === name);
  expect(result, name).to.exist;
  return result!;
}

describe('Reviewed console rules', () => {
  let session: ConsoleSession;
  let requests: URL[];
  let writes: { path: string; body: Draft }[];
  let fail = false;
  let empty = false;
  let canSave = true;
  let hold = false;
  let release: () => void;
  let gate: Promise<void>;

  beforeEach(() => {
    session = {
      enabled: true,
      permissions: [
        'manage_tools',
        'view_tools',
        'view_policies',
        'view_approvals',
        'manage_approval_workflows',
        'manage_policies',
      ],
      cache: new ConsoleReadCache({
        person: 'operator',
        effectivePerson: 'operator',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setNewConsoleForTest(true);
    setConsoleSession(session);
    requests = [];
    writes = [];
    fail = empty = hold = false;
    canSave = true;
    gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    localStorage.setItem('accessToken', 'test');
    history.replaceState(null, '', '/console/rules');
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      requests.push(url);
      const path = url.pathname.replace(/^\/api\/v1\/console\/rules/, '');
      const p = url.searchParams;
      if (init?.method === 'POST')
        writes.push({ path, body: JSON.parse(String(init.body)) });
      if (path === '/directory') {
        if (hold) await gate;
        const choices =
          p.get('kind') === 'workflows'
            ? [flow]
            : p.get('kind') === 'overrides'
              ? [{ id: 'agent', name: 'Build service' }]
              : p.get('kind') === 'members'
                ? [{ id: 'member', name: 'Operator' }]
                : [tool];
        return Response.json(
          p.has('count')
            ? { matched: 1, total: 1 }
            : { items: choices, nextCursor: null }
        );
      }
      if (path === '/index') {
        if (hold) await gate;
        if (fail) return Response.json({}, { status: 503 });
        if (p.has('count'))
          return Response.json({ matched: empty ? 0 : 96, total: 96 });
        return Response.json({ items: empty ? [] : items, nextCursor: 'next' });
      }
      if (path === '/case/one')
        return Response.json({
          tool,
          workflow_id: flow.id,
          outcome: 'declined',
          can_save: canSave,
        });
      if (path === '/case/expired')
        return Response.json(
          { detail: 'This case has expired.' },
          { status: 404 }
        );
      if (path === '/case/one/proposal')
        return Response.json({ id: 'suggestion' });
      if (path === '/review') {
        if (fail)
          return Response.json(
            { detail: 'Review matches again.' },
            { status: 409 }
          );
        return Response.json(
          p.has('count')
            ? {
                revision: 'checked',
                totals: { Matched: 1, Excluded: 95 },
                matched: 96,
                total: 96,
              }
            : {
                items: [],
                nextCursor: null,
                revision: 'checked',
                comparison: [
                  {
                    saved: { outcome: 'allowed' },
                    proposed: { outcome: 'approval_required', workflow: flow },
                  },
                ],
                sample: 'refund',
                sample_id: tool.id,
                order: ['Refunds'],
              }
        );
      }
      if (path === '/apply') {
        if (hold) await gate;
        return Response.json({ ids: ['new'] });
      }
      if (path === '/verify')
        return Response.json({
          results: [{ outcome: 'approval_required', workflow: flow }],
        });
      if (path === '/detail') return Response.json({ tool, rules: [] });
      if (path === '/routing') return Response.json({ ...flow, required: 1 });
      if (path === '/native')
        return Response.json({
          warnings: [],
          revision: 'default',
          items: [],
          inherited: 4,
          overrides: 1,
          route: flow,
        });
      if (path.endsWith('/governance-defaults'))
        return Response.json({
          defaults: {
            native_tool_approvals: 'enforce',
            approval_workflow_id: flow.id,
          },
          override_agent_ids: ['agent'],
        });
      if (path.endsWith('/approval-workflows/review'))
        return Response.json({
          ...flow,
          approval_type: 'standard',
          timeout_seconds: 300,
        });
      return Response.json({
        features: {},
        connections: [],
        advanced_approvals: false,
      });
    });
  });
  afterEach(async () => {
    release();
    sinon.restore();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', original);
    await emulateMedia({ reducedMotion: 'no-preference' });
    await setViewport({ width: 1280, height: 800 });
  });
  async function mount(kind = 'rules'): Promise<ShadowRoot> {
    const node = await fixture<RuleDirectory>(
      html`<rule-directory .session=${session} .kind=${kind}></rule-directory>`
    );
    return node.shadowRoot!;
  }
  it('opens the exact policy review in Rules and drops it on scope loss', async () => {
    history.replaceState(null, '', '/console/policies?proposal=example');
    const page = await fixture(html`<policies-view></policies-view>`);
    const rules = page.shadowRoot!.querySelector('rule-directory')!;
    await rules.updateComplete;
    const proposals = () => rules.shadowRoot!.querySelector('policy-proposals');
    expect(proposals()).to.exist;
    const reads = requests.filter((u) =>
      u.pathname.endsWith('/policies/proposals')
    );
    expect(reads.map((u) => u.searchParams.get('proposal'))).to.eql([
      'example',
    ]);
    expect(writes).to.be.empty;
    session.cache.dispose();
    await rules.updateComplete;
    expect(proposals()).to.equal(null);
  });

  it('keeps the policy queue private from rule viewers', async () => {
    session.permissions = ['view_tools', 'view_policies'];
    const root = await mount();
    expect(root.querySelector('policy-proposals')).to.equal(null);
    expect(
      requests.some((u) => u.pathname.endsWith('/policies/proposals'))
    ).to.equal(false);
  });

  async function editor(path = 'one'): Promise<ShadowRoot> {
    const node = await fixture<WriteRule>(
      html`<write-rule
        .session=${session}
        .address=${location.origin + '/console/rules/edit?from_approval=' + path}
      ></write-rule>`
    );
    await waitUntil(() => !!node.shadowRoot?.querySelector('[role=alert],h2'));
    return node.shadowRoot!;
  }

  for (const width of [390, 820, 1280, 1440])
    it('uses independent totals and bounded rows at ' + width, async () => {
      await setViewport({ width, height: 844 });
      await emulateMedia({ reducedMotion: 'reduce' });
      hold = true;
      const root = await mount();
      const list = () =>
        root.querySelector<ToolDirectoryList>('tool-directory-list')!;
      expect(list().loading).to.equal(true);
      release();
      await waitUntil(() => list()?.rows.length === 50 && !!list()?.count);
      expect(list().count?.matched).to.equal(96);
      expect(
        requests.some((r) => r.searchParams.get('limit') === '50')
      ).to.equal(true);
      expect(requests.some((r) => r.searchParams.has('count'))).to.equal(true);
      expect(
        list().shadowRoot!.querySelectorAll('tr[data-id]').length
      ).to.be.lessThan(50);
      expect(root.querySelector('main')!.scrollWidth).to.be.at.most(width);
      expect(root.querySelectorAll('[variant=primary]')).to.have.length(1);
    });
  it('keeps stale rows on a failed refresh, then clears them on scope disposal', async () => {
    const root = await mount();
    await waitUntil(
      () =>
        root.querySelector<ToolDirectoryList>('tool-directory-list')?.rows
          .length === 50
    );
    fail = true;
    const second = await mount();
    await waitUntil(() => !!second.querySelector('[role=alert]'));
    expect(
      second.querySelector<ToolDirectoryList>('tool-directory-list')?.rows
    ).to.have.length(50);
    session.cache.dispose();
    await waitUntil(() => !second.querySelector('main'));
  });
  it('offers filter recovery on a missed search and focuses search from the keyboard', async () => {
    empty = true;
    const root = await mount();
    await waitUntil(() => !!root.querySelector('.empty'));
    expect(root.textContent).to.contain('Clear filters');
    await sendKeys({ press: '/' });
    expect(root.activeElement?.tagName).to.equal('SL-INPUT');
  });
  it('makes no request for a forbidden directory or a classic frame', async () => {
    session.permissions = [];
    const root = await mount();
    expect(root.textContent).to.contain('cannot open');
    expect(requests).to.be.empty;
    session.enabled = false;
    const other = await mount();
    expect(other.querySelector('tool-directory-list')).to.equal(null);
    expect(requests).to.be.empty;
  });
  it('retains a case selection during refresh and requires a separate save', async () => {
    hold = true;
    const root = await editor();
    button(root, 'Continue').click();
    await waitUntil(() => !!root.querySelector('rule-picker'));
    const select = root
      .querySelector('rule-picker')!
      .shadowRoot!.querySelector('select')!;
    select.value = 'review';
    select.dispatchEvent(new Event('change'));
    release();
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('rule-matches'));
    expect(writes.map((r) => r.path)).to.deep.equal(['/review', '/review']);
    expect(writes[0].body.workflow_id).to.equal(flow.id);
    expect(writes[0].body.samples).to.deep.equal(boundary(10000));
    expect(writes[0].body.condition_expression).to.equal(
      refundExpression(10000)
    );
    expect(root.textContent).to.contain('Finance team');
    button(root, 'Back').click();
    await waitUntil(() => !!root.querySelector('rule-picker'));
    fail = true;
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('Review matches again.');
    expect(root.querySelector<HTMLInputElement>('[inputmode]')?.value).to.equal(
      '100'
    );
    expect(writes.some((r) => r.path === '/apply')).to.equal(false);
  });
  it('keeps the editor draft in memory and rejects a hold without a workflow', async () => {
    const node = await fixture<WriteRule>(
      html`<write-rule overlay .session=${session}></write-rule>`
    );
    const root = node.shadowRoot!;
    root
      .querySelector('rule-picker')!
      .dispatchEvent(new CustomEvent('choose', { detail: tool }));
    button(root, 'Continue').click();
    await node.updateComplete;
    button(root, 'Review rule').click();
    await node.updateComplete;
    expect(root.textContent).to.contain('Choose who will be asked');
    button(root, 'Open editor').click();
    await node.updateComplete;
    expect(root.querySelector<HTMLInputElement>('[inputmode]')?.value).to.equal(
      '100'
    );
    expect(root.textContent).to.contain('Create workflow');
    expect(writes).to.be.empty;
  });
  it('limits a routed approver to an argument-free proposal', async () => {
    canSave = false;
    const root = await editor();
    expect(root.querySelector('rule-picker')).to.equal(null);
    button(root, 'Propose rule').click();
    await waitUntil(() => !!root.querySelector('[role=status]'));
    expect(writes).to.deep.equal([{ path: '/case/one/proposal', body: {} }]);
    expect(root.textContent).to.contain('Withdraw pending proposal');
  });
  it('handles an expired case without opening a blank draft', async () => {
    const root = await editor('expired');
    expect(root.textContent).to.contain('expired');
    expect(root.querySelector('rule-picker')).to.equal(null);
    expect(writes).to.be.empty;
  });
  it('resolves both guided entry aliases and tests a selected member without applying', async () => {
    history.replaceState(null, '', '/console/rules?dialog=write&keep=1#where');
    const page = await mount();
    const sheet = page.querySelector<WriteRule>('write-rule')!;
    expect(sheet).to.exist;
    sheet.dispatchEvent(new CustomEvent('close'));
    expect(location.search + location.hash).to.equal('?keep=1#where');
    session.permissions = [
      ...session.permissions!,
      'view_users',
      'manage_account',
    ];
    const node = await fixture<WriteRule>(
      html`<write-rule
        .session=${session}
        .address=${location.origin + '/console/rules/edit?fromCase=one'}
      ></write-rule>`
    );
    const root = node.shadowRoot!;
    await waitUntil(() => !!root.querySelector('h2'));
    button(root, 'Continue').click();
    await node.updateComplete;
    root.querySelector('details')!.open = true;
    const picker = () =>
      root.querySelector('rule-picker[kind=members]')?.shadowRoot;
    await waitUntil(() => !!picker()?.querySelector('option[value=member]'));
    const select = picker()!.querySelector('select')!;
    select.value = 'member';
    select.dispatchEvent(new Event('change'));
    await node.updateComplete;
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('rule-matches'));
    expect(writes[0].body.member_id).to.equal('member');
    expect(root.textContent).to.contain('Testing as Operator');
    expect(writes.some((r) => r.path === '/apply')).to.equal(false);
  });
  it('loads named exceptions only when the default is expanded', async () => {
    session.permissions = [...session.permissions!, 'view_agents'];
    const root = await mount('native');
    await waitUntil(() => root.textContent?.includes('1 override') === true);
    expect(
      requests.some((r) => r.searchParams.get('kind') === 'overrides')
    ).to.equal(false);
    root.querySelector('details')!.open = true;
    const list = () =>
      root.querySelector<ToolDirectoryList>('details tool-directory-list');
    await waitUntil(() => list()?.rows.length === 1);
    expect(list()?.rows[0]).to.include({ name: 'Build service' });
  });
  it('keeps native setup and transfer actions alongside presets and advanced settings', async () => {
    const root = await mount('native');
    const actions = () =>
      [...root.querySelectorAll('header sl-menu-item')].map((item) =>
        item.textContent?.trim()
      );
    expect(actions()).to.include.members([
      'Connect an agent',
      'Connection setup',
      'Import configuration',
      'Export configuration',
      'Apply shell preset',
      'Usage and tool settings',
    ]);
    const result = sinon.spy();
    root.host.addEventListener('tools-action', result);
    root.querySelector<HTMLElement>('sl-menu-item[value=export]')!.click();
    await waitUntil(() => result.called);
    expect(result.firstCall.args[0].detail).to.equal('export');
    expect(writes).to.be.empty;
  });

  it('omits native changes and imports for readers', async () => {
    session.permissions = ['view_tools'];
    const root = await mount('native');
    expect(root.querySelector('header sl-menu-item[value=import]')).to.be.null;
    expect(root.querySelector('header sl-button[variant=primary]')).to.be.null;
    expect(root.querySelector('header sl-menu-item[value=export]')).to.exist;
  });

  it('reviews inherited native settings before applying', async () => {
    const root = await mount('native');
    await waitUntil(() => root.textContent?.includes('1 override') === true);
    button(root, 'Change default').click();
    await waitUntil(() => !!root.querySelector('sl-dialog'));
    button(root, 'Review').click();
    await waitUntil(
      () => root.textContent?.includes('4 agents inherit') === true
    );
    expect(writes).to.have.length(1);
    expect(writes[0].body).not.to.have.property('revision');
    button(root, 'Save default').click();
    await waitUntil(() => writes.length === 2);
    expect(writes[1].body).to.have.property('revision', 'default');
  });
  it('opens the previous workflow URL and preserves unrelated query and hash', async () => {
    history.replaceState(
      null,
      '',
      '/console/tools?edit_workflow=review&keep=1#where'
    );
    const root = await mount('workflows');
    await waitUntil(
      () => !!root.querySelector('approval-workflow-dialog[open]')
    );
    expect(location.search).to.contain('keep=1');
    expect(location.hash).to.equal('#where');
    expect(location.search).not.to.contain('edit_workflow');
    expect(writes).to.be.empty;
  });
  it('prevents duplicate confirmation and rereads the reviewed sample', async () => {
    const root = await editor();
    button(root, 'Continue').click();
    await waitUntil(() => !!root.querySelector('rule-picker'));
    button(root, 'Review rule').click();
    await waitUntil(() => !!root.querySelector('rule-matches'));
    hold = true;
    const save = button(root, 'Save rule');
    save.click();
    save.click();
    await waitUntil(() => writes.some((r) => r.path === '/apply'));
    const sends = writes.filter((r) => r.path === '/apply');
    expect(sends).to.have.length(1);
    expect(sends[0].body).to.include({ revision: 'checked' });
    expect(sends[0].body.samples).to.deep.equal([]);
    release();
    await waitUntil(() => !!root.querySelector('div[role=status] .line'));
    expect(writes[writes.length - 1]?.path).to.equal('/verify');
    expect(writes[writes.length - 1]?.body.sample_id).to.equal(tool.id);
  });
  it('keeps new workflows in review until confirmation', async () => {
    const root = await mount('workflows');
    button(root, 'Create workflow').click();
    await waitUntil(() => !!root.querySelector('approval-workflow-dialog'));
    const form = root.querySelector('approval-workflow-dialog')!.shadowRoot!;
    const name = form.querySelector<HTMLInputElement>(
      '[aria-label="Workflow name"]'
    )!;
    name.value = 'Review';
    name.dispatchEvent(new CustomEvent('sl-input'));
    await waitUntil(
      () => !button(form, 'Review routing').hasAttribute('disabled')
    );
    button(form, 'Review routing').click();
    await waitUntil(() => !!form.querySelector('.routing-preview'));
    expect(form.textContent).to.contain('Notice preview');
    expect(writes.map((r) => r.path)).to.deep.equal(['/routing']);
    button(form, 'Back').click();
    await waitUntil(() => !form.querySelector('.routing-preview'));
    expect(writes).to.have.length(1);
  });
  it('converts money without floating point rounding', () => {
    expect(minorUnits('19.99')).to.equal(1999);
    expect(minorUnits('0.01')).to.equal(1);
    expect(() => minorUnits('1.234')).to.throw();
    expect(() => minorUnits('1e3')).to.throw();
    expect(boundary(10000).map((s) => s.amount)).to.deep.equal([
      9999, 10000, 10001, 10001, 10001,
    ]);
  });
});
