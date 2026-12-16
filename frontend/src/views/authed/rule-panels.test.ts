import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { emulateMedia, setViewport, sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import type { ToolDirectoryList } from '../../components/tool-directory';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import type { GovernancePolicyPanel } from '../../components/governance-policy-panel';
import type { RulePanels } from './rule-panels';
import { Router } from '../../router';
import { answerConfirmDialog } from '../../utils/test-confirm-dialog';
import './policies-view';
import './tools-view';

const path = '/console/rules';
const initial = location.href;
const route = {
  id: 'one',
  tool_name: 'lookup',
  server_label: 'Billing',
  tool_source: 'mcp',
  state: 'pending',
  revision: 'seen',
  coverage: 'no_rules',
  first_seen_at: '2026-03-03T00:00:00Z',
  last_seen_at: '2026-03-04T00:00:00Z',
  seen_count: 2,
};
const row = {
  id: 'rules:one',
  name: 'Contact details',
  enabled: true,
  state: 'redact',
  targets: ['tool.args'],
  source: [],
  scope: {},
  types: ['email'],
  classifiers: [],
};
const access = {
  id: 'access',
  editable: true,
  inherited: false,
  version: 3,
  name: 'Projects',
  actions: ['resource:view'],
  resource_type: 'mcp_server',
  subject_selector: {},
  resource_selector: {},
  scope: 'self',
  effect: 'permit',
  priority: 0,
  is_enabled: true,
  conditions: {},
};
const button = (root: ShadowRoot, text: string): HTMLElement => {
  const node = Array.from(
    root.querySelectorAll<HTMLElement>('sl-button,sl-menu-item,button')
  ).find((el) => el.textContent?.trim() === text);
  expect(node, 'Missing ' + text).to.exist;
  return node!;
};
describe('Rules panels in the personal console', () => {
  let session: ConsoleSession;
  let calls: URL[];
  let writes: { path: string; body: unknown }[];
  let features: Record<string, boolean>;
  let instanceAdmin: boolean;
  let hold: boolean;
  let release: () => void;
  let gate: Promise<void>;
  let version: number;
  let stale: boolean;
  let revision: string;
  let empty: boolean;
  let readError: boolean;
  beforeEach(() => {
    session = {
      enabled: true,
      permissions: ['view_policies', 'view_approvals', 'manage_policies'],
      cache: new ConsoleReadCache({
        person: 'operator',
        effectivePerson: 'operator',
        account: 'account',
        scope: 'account',
        accessRevision: 'one',
      }),
    };
    setConsoleSession(session);
    setNewConsoleForTest(true);
    invalidateApiCaches();
    calls = [];
    writes = [];
    features = {};
    instanceAdmin = false;
    version = 1;
    stale = false;
    revision = 'first';
    hold = empty = readError = false;
    localStorage.setItem('accessToken', 'test');
    gate = new Promise((resolve) => (release = resolve));
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(
        input instanceof Request ? input.url : String(input),
        location.origin
      );
      const key = url.pathname.replace('/api/v1', '');
      const p = url.searchParams;
      calls.push(url);
      if (init?.method && init.method !== 'GET')
        writes.push({
          path: key,
          body:
            init.body instanceof FormData
              ? init.body
              : init.body
                ? JSON.parse(String(init.body))
                : null,
        });
      const ok = (value: unknown) => Response.json(value);
      if (key === '/features') return ok({ features });
      if (key === '/auth/users/me')
        return ok({
          permissions: session.permissions,
          is_superuser: instanceAdmin,
        });
      if (
        [
          '/tools/rules',
          '/policies/model-io-rules',
          '/approval-workflows',
        ].includes(key)
      )
        return ok([]);
      if (key === '/policies/proposals') return ok([]);
      if (key.startsWith('/console/rules/'))
        return ok(
          p.has('count')
            ? { matched: 0, total: 0 }
            : { items: [], nextCursor: null }
        );
      if (key === '/policies/current')
        return ok({
          text: "version: '1.0'\nmetadata: {name: Example}\n",
          baseline: 'base',
          version: { version_number: version, created_at: route.first_seen_at },
        });
      if (key === '/policies/review')
        return ok({
          changes: [
            {
              name: 'Refunds',
              operation: 'modify',
              section: 'tools',
              routes: {
                matched: 2,
                excluded: 1,
                examples: ['Billing / lookup'],
                exceptions: ['Archive / lookup'],
              },
            },
          ],
          revision: 'review',
          principals: { users: 2 },
          bindings: {},
          requires: ['manage_policies'],
        });
      if (key === '/policies/apply-reviewed')
        return stale
          ? Response.json({ detail: 'private-example' }, { status: 409 })
          : ok({ version: ++version });
      if (key.endsWith('/decision')) {
        if (hold) await gate;
        return Response.json({ detail: 'private-example' }, { status: 409 });
      }
      if (key.endsWith('/apply-to-stored')) {
        const dry = JSON.parse(String(init?.body)).dry_run;
        if (!dry && stale)
          return Response.json({ detail: 'private-example' }, { status: 409 });
        return ok({
          complete: true,
          dry_run: dry,
          rule_ids: ['one'],
          stores: {
            audit_log: {
              changed: 14,
              skipped_pending: 0,
              skipped_legal_hold: 1,
              done: true,
            },
          },
        });
      }
      if (key === '/policies/access-preview')
        return ok({ revision, inherited: 1, forbids: ['Restricted projects'] });
      if (key === '/access/modes') return ok({});
      if (key === '/governance-review/policy')
        return ok({
          id: 'guide',
          version,
          body_markdown: 'Guidance',
          watchlist: {},
          created_at: route.first_seen_at,
        });
      if (key === '/governance-review/policy/versions')
        return ok([
          {
            id: 'version-1',
            version: 1,
            is_active: true,
            created_at: route.first_seen_at,
            body_markdown: 'Guidance',
          },
        ]);
      if (key === '/governance-review/settings') return ok({ mode: 'off' });
      if (key === '/governance-review/review-settings')
        return ok({ groups: [] });
      if (key === '/weekly-report/preferences')
        return ok({ account_enabled: false, user_enabled: true });
      if (key.endsWith('directory') || key === '/policies/history') {
        if (p.has('count'))
          return ok({ matched: empty ? 0 : 100, total: 20000 });
        if (hold) await gate;
        if (readError) return Response.json({}, { status: 500 });
        const items = key.includes('sensitive')
          ? [row]
          : key.includes('access')
            ? [access]
            : Array.from({ length: 50 }, (_, i) => ({
                ...route,
                id: 'route-' + i,
                tool_name: i ? 'lookup ' + i : 'lookup',
              }));
        return ok({ items: empty ? [] : items, nextCursor: null });
      }
      return ok({});
    });
  });
  afterEach(async () => {
    release();
    sinon.restore();
    resetConfirmDialogForTests();
    resetConsolePreferencesForTest();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', initial);
    await emulateMedia({ reducedMotion: 'no-preference' });
    await setViewport({ width: 1280, height: 800 });
  });
  async function mount(dest: string): Promise<RulePanels> {
    history.replaceState(null, '', dest);
    const host = await fixture(html`<policies-view></policies-view>`);
    const panel = host.shadowRoot!.querySelector<RulePanels>('rule-panels')!;
    await panel.updateComplete;
    return panel;
  }
  for (const width of [360, 390, 767, 768, 820, 1199, 1200, 1280, 1440])
    it(
      'hydrates a bounded directory with independent totals at ' + width,
      async () => {
        await setViewport({ width, height: 844 });
        await emulateMedia({ reducedMotion: 'reduce' });
        hold = true;
        const panel = await mount(
          path +
            '?tab=tools-seen&state=pending&q=lookup&server=Billing&sort=-count#routes'
        );
        const root = panel.shadowRoot!;
        const list = root.querySelector<ToolDirectoryList>(
          'tool-directory-list'
        )!;
        expect(list.loading).to.equal(true);
        await waitUntil(() => !!root.textContent?.includes('20,000'));
        expect(
          calls
            .filter((u) => u.pathname.endsWith('directory'))
            .every(
              (u) =>
                u.searchParams.get('server') === 'Billing' &&
                u.searchParams.get('state') === 'pending' &&
                u.searchParams.get('q') === 'lookup'
            )
        ).to.equal(true);
        release();
        await waitUntil(() => !list.loading);
        expect(list.rows.length).to.equal(50);
        expect(
          list.shadowRoot!.querySelectorAll('tr[data-id]').length
        ).to.be.lessThan(50);
        expect(panel.scrollWidth).to.be.at.most(panel.clientWidth + 1);
        expect(
          Array.from(root.querySelectorAll('nav a'), (a) =>
            a.textContent?.trim()
          )
        ).to.deep.equal([
          'Rules',
          'Approval workflows',
          'Sensitive data',
          'Policy file',
        ]);
        expect(
          root.querySelectorAll('header [variant=primary]').length
        ).to.equal(1);
        expect(location.hash).to.equal('#routes');
        const more =
          list.shadowRoot!.querySelector<HTMLButtonElement>('.action button')!;
        more.focus();
        await sendKeys({ press: 'Enter' });
        await list.updateComplete;
        expect(list.shadowRoot!.textContent).to.contain('usual call checks');
        if (width < 768)
          expect(more.getBoundingClientRect().height).to.be.at.least(44);
        session.cache.dispose();
        await panel.updateComplete;
        expect(root.querySelector('main')).to.equal(null);
      }
    );
  for (const [suffix, plugin] of [
    ['access-rules', 'governance_review'],
    ['governance', 'abac_rules'],
  ])
    it('does not read a missing ' + suffix + ' plugin', async () => {
      features[plugin] = true;
      const panel = await mount('/console/policies?tab=' + suffix + '#here');
      await waitUntil(
        () => !!panel.shadowRoot!.querySelector('rule-directory')
      );
      expect(panel.shadowRoot!.textContent).to.contain('Return to Rules');
      expect(
        calls.some((u) =>
          /governance-review|access-directory|\/access\//.test(u.pathname)
        )
      ).to.equal(false);
    });
  it('does not fetch without view permission and shows a return path', async () => {
    session.permissions = [];
    const panel = await mount(path + '/policy-file');
    expect(panel.shadowRoot!.textContent).to.contain('cannot open');
    expect(calls.some((u) => u.pathname.includes('policies'))).to.equal(false);
  });
  it('keeps detector testing separate for a read-only viewer', async () => {
    session.permissions = ['view_policies'];
    const panel = await mount('/console/policies?tab=sensitive-data');
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('tool-directory-list'));
    expect(root.querySelector('header [variant=primary]')).to.equal(null);
    expect(root.textContent).not.to.contain('Apply to stored records');
    button(root, 'Test detector').click();
    await waitUntil(() => !!root.querySelector('sensitive-data-panel'));
    expect(writes).to.have.length(0);
  });
  it('requires a dry count, scope and irreversible warning before a rewrite', async () => {
    const root = (await mount(path + '/sensitive-data')).shadowRoot!;
    button(root, 'Apply to stored records').click();
    await waitUntil(() => !!root.querySelector('sl-dialog'));
    button(root, 'Count matches').click();
    await waitUntil(() => !!root.textContent?.includes('14 records'));
    expect(root.textContent).to.contain('irreversible');
    expect(
      writes.map((r) => (r.body as { dry_run: boolean }).dry_run)
    ).to.deep.equal([true]);
    button(root, 'Redact permanently').click();
    await waitUntil(() => writes.length === 2);
    expect(writes[1].body).to.include({
      dry_run: false,
      expected_baseline: 'base',
    });
    expect((writes[1].body as { until: string }).until).to.equal(
      (writes[0].body as { until: string }).until
    );
  });
  it('keeps a stale draft, sends the reviewed revision only after confirmation and withholds server errors', async () => {
    stale = true;
    const root = (await mount('/console/policies?tab=files')).shadowRoot!;
    await waitUntil(() => !!root.querySelector('pre'));
    button(root, 'Edit draft').click();
    await waitUntil(() => !!root.querySelector('textarea'));
    const input = root.querySelector('textarea')!;
    input.value = 'edited draft';
    input.dispatchEvent(new Event('input'));
    button(root, 'Apply file').click();
    await waitUntil(() => !!root.querySelector('sl-dialog'));
    expect(root.textContent).to.contain('Refunds');
    expect(root.textContent).to.contain('2 visible tools matched');
    expect(root.textContent).to.contain('Archive / lookup');
    expect(writes).to.have.length(1);
    root.querySelector<HTMLElement>('sl-dialog [variant=primary]')!.click();
    await waitUntil(() => !!root.textContent?.includes('changed'));
    expect((writes[1].body as FormData).get('expected_revision')).to.equal(
      'review'
    );
    expect(input.value).to.equal('edited draft');
    expect(root.textContent).not.to.contain('private-example');
  });
  it('loads access filters and refreshes ancestor restrictions before saving', async () => {
    features.abac_rules = true;
    const panel = await mount(
      path + '?tab=access-rules&resource_type=mcp_server&resource_id=server'
    );
    await waitUntil(() =>
      calls.some((u) => u.pathname.endsWith('access-directory'))
    );
    expect(
      calls
        .find((u) => u.pathname.endsWith('access-directory'))!
        .searchParams.get('resource_id')
    ).to.equal('server');
    button(panel.shadowRoot!, 'Add access rule').click();
    const root =
      panel.shadowRoot!.querySelector('access-rules-panel')!.shadowRoot!;
    await waitUntil(() => !!root.querySelector('access-rule-form'));
    root
      .querySelector('access-rule-form')!
      .dispatchEvent(new CustomEvent('rule-submit', { detail: access }));
    await waitUntil(() => !!root.textContent?.includes('Restricted projects'));
    revision = 'changed';
    button(root, 'Save rule').click();
    await waitUntil(
      () => !!root.textContent?.includes('Inherited limits changed')
    );
    expect(writes.every((w) => w.path === '/policies/access-preview')).to.equal(
      true
    );
  });
  it('guards a guidance draft on a changed revision or capability loss', async () => {
    features.governance_review = true;
    const root = (await mount(path + '?tab=governance')).shadowRoot!;
    await waitUntil(
      () =>
        !!root
          .querySelector('governance-policy-panel')
          ?.shadowRoot?.querySelector('textarea')
    );
    const panel = root.querySelector<GovernancePolicyPanel>(
      'governance-policy-panel'
    )!;
    const input = panel.shadowRoot!.querySelector('textarea')!;
    panel.confirm = async () => true;
    input.value = 'Draft';
    input.dispatchEvent(new Event('input'));
    version++;
    await panel.saveGuidance();
    await panel.updateComplete;
    expect(input.value).to.equal('Draft');
    expect(panel.shadowRoot!.textContent).to.contain('changed');
    expect(
      panel.shadowRoot!.querySelector(
        'a[href="/console/reports/weekly-review"]'
      )
    ).to.exist;
    features.governance_review = false;
    await panel.saveGuidance();
    await waitUntil(() => !!root.querySelector('rule-directory'));
    expect(writes).to.have.length(0);
  });
  it('keeps a cached page on refresh failure and clears the previous scope', async () => {
    const panel = await mount(path + '/sensitive-data');
    const root = panel.shadowRoot!;
    await waitUntil(
      () =>
        !!root.querySelector<ToolDirectoryList>('tool-directory-list')?.rows
          .length
    );
    readError = true;
    panel.address = location.href + '#back';
    await panel.updateComplete;
    expect(
      root.querySelector<ToolDirectoryList>('tool-directory-list')!.rows.length
    ).to.equal(1);
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('Showing results saved');
    session.cache.dispose();
    await panel.updateComplete;
    expect(root.querySelector('main')).to.equal(null);
  });
  it('opens the linked route, confirms its revision and recovers from a refused write', async () => {
    const panel = await mount(path + '?tab=tools-seen&item=route-0');
    const root = panel.shadowRoot!;
    const list = root.querySelector<ToolDirectoryList>('tool-directory-list')!;
    await waitUntil(() => !!list.shadowRoot?.querySelector('.details'));
    const rows = list.shadowRoot!;
    expect(rows.textContent).to.contain('No rule');
    expect(rows.textContent).to.contain('Billing');
    hold = true;
    button(rows, 'Approve').click();
    const confirm = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-testid=confirm-dialog-confirm]'
        );
    await waitUntil(() => !!confirm());
    expect(writes).to.have.length(0);
    confirm()!.click();
    await waitUntil(() => !!rows.textContent?.includes('Saving'));
    expect(writes[0].body).to.deep.equal({
      state: 'approved',
      expected_revision: 'seen',
    });
    release();
    await waitUntil(
      () => !!root.textContent?.includes('This route changed') && !panel.pending
    );
    expect(rows.textContent).to.contain('Pending');
    expect(root.textContent).not.to.contain('private-example');
  });
  it('keeps unsaved text during tab changes and clears it on a scope change', async () => {
    const panel = await mount(path + '/policy-file');
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('pre'));
    button(root, 'Edit draft').click();
    await waitUntil(() => !!root.querySelector('textarea'));
    const field = root.querySelector('textarea')!;
    field.value = 'local draft';
    field.dispatchEvent(new Event('input'));
    panel.panel = 'sensitive-data';
    await panel.updateComplete;
    panel.panel = 'files';
    await panel.updateComplete;
    expect(root.querySelector('textarea')!.value).to.equal('local draft');
    session.cache.dispose();
    await panel.updateComplete;
    expect(panel.dirty).to.equal(false);
  });
  for (const plugins of [true, false])
    it(
      'shares More destinations with Rules and workflows when plugins are ' +
        (plugins ? 'on' : 'off'),
      async () => {
        session.permissions!.push(
          'view_tools',
          'manage_tools',
          'manage_agents'
        );
        features = {
          abac_rules: plugins,
          governance_review: plugins,
          preloop_agent: plugins,
        };
        const links = (root: ShadowRoot) =>
          Array.from(
            root.querySelectorAll('header sl-menu-item[value^="/console/"]'),
            (item) => item.getAttribute('value')
          );
        const panel = await mount(path + '?defaults=1');
        await waitUntil(
          () => !!panel.shadowRoot!.querySelector('[data-testid=unknown-tools]')
        );
        const expected = links(panel.shadowRoot!);
        for (const suffix of [
          '?tab=access-rules',
          '?tab=governance',
          '/edit?builtin=preloop_agent',
        ])
          expect(expected.includes(path + suffix)).to.equal(plugins);
        expect(expected).to.include.members([
          path + '?defaults=1',
          path + '?tab=tools-seen',
          path + '?editor=advanced',
        ]);
        for (const kind of ['rules', 'workflows']) {
          const node = await fixture(
            html`<rule-directory
              .session=${session}
              .kind=${kind}
            ></rule-directory>`
          );
          await waitUntil(
            () => links(node.shadowRoot!).length === expected.length
          );
          expect(links(node.shadowRoot!)).to.deep.equal(expected);
        }
      }
    );

  for (const admin of [false, true])
    it(
      'honors the hidden Policies setting on workflows with instance admin ' +
        admin,
      async () => {
        instanceAdmin = admin;
        features.policies_console = false;
        const node = await fixture(
          html`<rule-directory
            .session=${session}
            kind="workflows"
          ></rule-directory>`
        );
        await waitUntil(() =>
          calls.some((c) => c.pathname.endsWith('/auth/users/me'))
        );
        await new Promise((resolve) => requestAnimationFrame(resolve));
        expect(node.shadowRoot!.querySelectorAll('nav a').length).to.equal(
          admin ? 4 : 1
        );
        expect(!!node.shadowRoot!.querySelector('header sl-dropdown')).to.equal(
          admin
        );
      }
    );

  it('keeps the coverage editor and generator under the same navigation', async () => {
    session.permissions!.push('view_tools', 'manage_tools');
    history.replaceState(null, '', '/console/policies?editor=advanced');
    const page = await fixture(html`<policies-view></policies-view>`);
    const root = page.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-testid=rule-search]'));
    expect(root.querySelectorAll('nav a')).to.have.length(4);
    expect(
      root.querySelector('sl-tab-group, view-header, #policy-defaults')
    ).to.equal(null);
    expect(button(root, 'Describe a change')).to.exist;
    expect(button(root, 'Import YAML')).to.exist;
    expect(button(root, 'Export YAML')).to.exist;
    expect(button(root, 'Policy defaults')).to.exist;
  });

  it('keeps unrelated edits and requires a workflow before reviewing first use', async () => {
    const file = await mount(path + '/policy-file');
    await waitUntil(() => !!file.shadowRoot!.querySelector('pre'));
    button(file.shadowRoot!, 'Edit draft').click();
    await waitUntil(() => !!file.shadowRoot!.querySelector('textarea'));
    const field = file.shadowRoot!.querySelector('textarea')!;
    field.value =
      "version: '1.0'\nmetadata: {name: Example}\ntools: [] # keep this draft\n";
    field.dispatchEvent(new Event('input'));
    const panel = await mount(path + '?defaults=1');
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-testid=approve-once]'));
    const first = root.querySelector<HTMLInputElement>(
      '[data-testid=approve-once]'
    )!;
    first.checked = true;
    first.dispatchEvent(new Event('sl-change'));
    await panel.updateComplete;
    expect(button(root, 'Review changes').hasAttribute('disabled')).to.equal(
      true
    );
    root.querySelector('rule-picker')!.dispatchEvent(
      new CustomEvent('choose', {
        detail: { id: 'workflow', name: 'Review' },
      })
    );
    await panel.updateComplete;
    expect(writes).to.be.empty;
    button(root, 'Review changes').click();
    await waitUntil(() => !!root.querySelector('sl-dialog[open]'));
    expect(writes.map((r) => r.path)).to.eql(['/policies/review']);
    const form = writes[0].body as FormData;
    expect(form.get('baseline')).to.equal('base');
    const text = await (form.get('file') as File).text();
    expect(text).to.contain('tools: [] # keep this draft');
    expect(text).to.contain('default_approval_workflow: Review');
    expect(text).to.contain('require_approval_for_new_tools: true');
    expect(root.textContent).not.to.contain(
      'Unmatched MCP calls will be allowed'
    );
    session.cache.dispose();
    await panel.updateComplete;
    expect(root.querySelector('rule-picker,sl-dialog')).to.equal(null);
  });

  it('shares defaults with the policy draft and sends no change before review', async () => {
    const panel = await mount('/console/policies?defaults=1&keep=1#here');
    expect(location.pathname + location.search + location.hash).to.equal(
      '/console/rules?defaults=1&keep=1#here'
    );
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-testid=unknown-tools]'));
    expect(root.querySelectorAll('nav a')).to.have.length(4);
    expect(
      root.querySelector('nav [aria-current=page]')?.textContent?.trim()
    ).to.equal('Rules');
    const select = root.querySelector<HTMLSelectElement>(
      '[data-testid=unknown-tools]'
    )!;
    select.value = 'deny';
    select.dispatchEvent(new Event('sl-change'));
    await panel.updateComplete;
    expect(panel.dirty).to.equal(true);
    expect(writes).to.be.empty;
    const file = await mount(path + '/policy-file');
    await waitUntil(() => !!file.shadowRoot!.querySelector('textarea'));
    expect(file.shadowRoot!.querySelector('textarea')!.value).to.include(
      'unknown_tools: deny'
    );
    expect(writes).to.be.empty;
  });

  it('keeps hidden workflows and unavailable plugins out of the defaults panel', async () => {
    session.permissions = ['view_policies'];
    const panel = await mount(path + '?defaults=1');
    const root = panel.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-testid=approve-once]'));
    expect(root.querySelectorAll('nav a')).to.have.length(3);
    expect(root.querySelector('rule-picker')).to.equal(null);
    expect(root.querySelector('sl-button[variant=primary]')).to.equal(null);
    expect(root.querySelector('sl-menu-item[value*="access-rules"]')).to.equal(
      null
    );
    expect(root.querySelector('sl-menu-item[value*="governance"]')).to.equal(
      null
    );
    expect(
      root.querySelector<HTMLInputElement>('[data-testid=approve-once]')
        ?.disabled
    ).to.equal(true);
    expect(
      calls.some((url) => url.searchParams.get('kind') === 'workflows')
    ).to.equal(false);
    expect(writes).to.be.empty;
  });

  it('protects the file draft across Rules, proposals and Approval workflows', async () => {
    session.permissions!.push('view_tools');
    const outlet = await fixture<HTMLElement>(html`<div></div>`);
    const router = new Router(outlet);
    const file = path + '/policy-file';
    const workflows = path + '/approval-workflows';
    const visit = (target: string) =>
      router.render(target, { history: 'push' });
    const panel = () =>
      outlet
        .querySelector('policies-view')
        ?.shadowRoot?.querySelector('rule-panels')?.shadowRoot;
    try {
      await router.setRoutes(
        [
          { path, component: 'policies-view', reuseAcrossAliases: true },
          { path: file, component: 'policies-view', reuseAcrossAliases: true },
          { path: workflows, component: 'tools-view' },
          { path: '/console', component: 'div' },
        ],
        true
      );
      await visit(file);
      await waitUntil(() => !!panel()?.querySelector('pre'));
      expect(panel()!.activeElement?.localName).to.equal('h1');
      button(panel()!, 'Edit draft').click();
      await waitUntil(() => !!panel()?.querySelector('textarea'));
      const field = panel()!.querySelector('textarea')!;
      field.value = 'local draft';
      field.dispatchEvent(new Event('input'));
      await visit(path + '?proposal=example');
      await waitUntil(() =>
        calls.some((u) => u.searchParams.get('proposal') === 'example')
      );
      expect(
        outlet
          .querySelector('policies-view')!
          .shadowRoot!.querySelector('rule-panels')
      ).to.equal(null);
      await visit(workflows);
      await waitUntil(
        () =>
          !!outlet
            .querySelector('tools-view')
            ?.shadowRoot?.querySelector('rule-directory')
      );
      const directory = outlet
        .querySelector('tools-view')!
        .shadowRoot!.querySelector('rule-directory')!;
      await directory.updateComplete;
      expect(directory.shadowRoot!.activeElement?.localName).to.equal('h1');
      const unload = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(unload);
      expect(unload.defaultPrevented).to.equal(true);
      const leaving = visit('/console');
      await answerConfirmDialog(false);
      await leaving;
      expect(location.pathname).to.equal(workflows);
      await visit(file);
      await waitUntil(() => !!panel()?.querySelector('textarea'));
      expect(panel()!.querySelector('textarea')!.value).to.equal('local draft');
      await visit(workflows);
      const discard = visit('/console');
      await answerConfirmDialog(true);
      await discard;
      await visit(file);
      await waitUntil(() => !!panel()?.querySelector('pre'));
      expect(panel()!.querySelector('textarea')).to.equal(null);
      expect(writes).to.be.empty;
    } finally {
      router.unsubscribe();
    }
  });
  it('requires a new dry count after a rewrite is interrupted', async () => {
    stale = true;
    const root = (await mount(path + '/sensitive-data')).shadowRoot!;
    button(root, 'Apply to stored records').click();
    await waitUntil(() => !!root.querySelector('sl-dialog'));
    button(root, 'Count matches').click();
    await waitUntil(() => !!root.textContent?.includes('14 records'));
    button(root, 'Redact permanently').click();
    await waitUntil(() => !!root.textContent?.includes('rewrite stopped'));
    expect(root.textContent).not.to.contain('private-example');
    expect(root.textContent).not.to.contain('Redact permanently');
    expect(button(root, 'Count matches')).to.exist;
  });
  it('loads one bounded guidance history page on demand', async () => {
    features.governance_review = true;
    const host = await mount(path + '?tab=governance');
    await waitUntil(
      () =>
        !!host
          .shadowRoot!.querySelector('governance-policy-panel')
          ?.shadowRoot?.querySelector('textarea')
    );
    const root = host.shadowRoot!.querySelector(
      'governance-policy-panel'
    )!.shadowRoot!;
    const history = () =>
      calls.find((u) => u.pathname.endsWith('/policy/versions'));
    expect(root.textContent).to.contain('Schedule unavailable');
    expect(history()).to.equal(undefined);
    const summary = Array.from(root.querySelectorAll('summary')).find((el) =>
      el.textContent?.includes('Version history')
    )!;
    summary.click();
    await waitUntil(
      () =>
        !!root
          .querySelector('console-windowed-list')
          ?.shadowRoot?.querySelector('tr[data-id]')
    );
    expect(history()!.searchParams.get('limit')).to.equal('50');
    expect(history()!.searchParams.get('offset')).to.equal('0');
  });
  it('distinguishes an empty collection from a filter miss', async () => {
    empty = true;
    const panel = await mount(path + '?tab=tools-seen&state=denied');
    await waitUntil(
      () => !!panel.shadowRoot!.textContent?.includes('No matching rows')
    );
    const pin =
      panel.shadowRoot!.querySelector<
        import('../../components/pin-view').PinView
      >('pin-view');
    expect(pin?.pin?.href).to.equal(
      '/console/rules?sort=-last&state=denied&tab=tools-seen'
    );
    button(panel.shadowRoot!, 'Clear filters').click();
    await waitUntil(
      () => !!panel.shadowRoot!.textContent?.includes('first observed')
    );
    expect(panel.shadowRoot!.querySelector('tool-directory-list')).to.equal(
      null
    );
  });
});
