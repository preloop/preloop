import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';

import {
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  prepareConsoleFrame,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import './flow-execution-view';
import './flow-executions-view';
import type { FlowExecutionView } from './flow-execution-view';
import type { FlowExecutionsView } from './flow-executions-view';
import { FINISHED_EXECUTION } from './test-finished-execution';

const run = {
  ...FINISHED_EXECUTION,
  id: 'run',
  flow_id: 'flow',
  result: { verdict: 'pass' },
  token_usage: { total_tokens: 1200 },
  resume_of: 'original',
  resume_totals: { total_tokens: 2500, estimated_cost: 0.17 },
};
const columns = ['tokens', 'tokens-in', 'tokens-out', 'tokens-cached', 'cost'];

describe('Classic run access', () => {
  let calls: string[];
  let permissions: string[] | null;
  let profileDenied: boolean;
  let account: string;
  let owner: boolean;
  let choice: boolean | null | number;
  let detail: Record<string, unknown>;
  let readOnly: boolean;
  let rows: () => Promise<Response>;
  let writes: string[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    history.replaceState(null, '', '/console/flows/executions');
    calls = [];
    writes = [];
    permissions = ['view_flows'];
    profileDenied = false;
    account = 'account';
    owner = false;
    choice = 404;
    readOnly = true;
    detail = run;
    rows = async () => Response.json([run]);
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
      calls.push(path);
      if (init?.method && init.method !== 'GET') {
        writes.push(path);
        return new Response(null, { status: 403 });
      }
      switch (path) {
        case '/api/v1/auth/users/me':
          if (profileDenied) return new Response(null, { status: 403 });
          return Response.json({
            id: 'member',
            account_id: account,
            permissions,
            is_account_owner: owner,
          });
        case '/api/v1/features':
          return Response.json({ features: {} });
        case '/api/v1/console/me':
          return typeof choice === 'number'
            ? new Response(null, { status: choice })
            : Response.json({
                scope: 'scope',
                revision: '1',
                new_console: choice,
              });
        case '/api/v1/flows/executions':
          return rows();
        case '/api/v1/flows/executions/run':
          return Response.json(detail);
        case '/api/v1/flows/flow':
          return Response.json({
            id: 'flow',
            name: 'Review',
            git_clone_config: readOnly
              ? { publication_mode: 'read_only' }
              : null,
          });
        default:
          return Response.json([]);
      }
    });
  });

  afterEach(() => {
    fixtureCleanup();
    resetConfirmDialogForTests();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.clear();
    expect(writes).to.be.empty;
  });

  function session(account: string, access: string[] | null): void {
    const cache = new ConsoleReadCache({
      account,
      person: 'member',
      effectivePerson: 'member',
      scope: 'scope',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: false, permissions: access, cache });
  }

  async function list(): Promise<FlowExecutionsView> {
    await prepareConsoleFrame();
    if (typeof choice !== 'number') session('account', permissions);
    return fixture<FlowExecutionsView>(
      html`<flow-executions-view></flow-executions-view>`
    );
  }

  for (const preference of [null, false, 403, 404] as const) {
    for (const access of ['reader', 'priced', 'OSS'] as const) {
      it(`keeps ${access} columns with preference ${preference}`, async () => {
        choice = preference;
        if (access === 'priced') permissions = ['view_flows', 'view_cost'];
        if (access === 'OSS') permissions = null;
        const view = await list();
        const root = view.shadowRoot!;
        await waitUntil(() => root.querySelector('tbody tr'));
        const picker = root.querySelector('column-picker')!.shadowRoot!;
        const visible = access !== 'reader';
        for (const id of columns) {
          expect(!!picker.querySelector(`[data-column="${id}"]`), id).to.equal(
            visible
          );
        }
        expect(!!root.querySelector('tbody token-figures')).to.equal(visible);
        expect(root.textContent!.includes('$0.08')).to.equal(visible);
        expect(root.textContent!.includes('$0.17')).to.equal(visible);
        expect(
          calls.filter((path) => path.endsWith('/auth/users/me'))
        ).to.have.length(1);
        expect(calls.some((path) => /navigation|metrics|\/cost\//.test(path)))
          .to.be.false;
      });
    }
  }

  it('does not read private rows or filters without view_flows', async () => {
    permissions = ['view_cost'];
    const view = await list();
    await view.updateComplete;
    expect(calls.filter((path) => /\/flows|\/account/.test(path))).to.be.empty;
    expect(view.shadowRoot!.querySelector('[role=alert]')).to.exist;
  });

  it('does not reinterpret a denied identity as OSS or start detail reads', async () => {
    profileDenied = true;
    await list();
    await fixture(
      html`<flow-execution-view executionId="run"></flow-execution-view>`
    );
    expect(
      calls.filter((path) => path.endsWith('/auth/users/me'))
    ).to.have.length(1);
    expect(calls.filter((path) => /\/flows|\/account/.test(path))).to.be.empty;
  });

  it('clears the unscoped Classic list on identity reset and ignores live refreshes', async () => {
    choice = 403;
    permissions = null;
    const view = await list();
    await waitUntil(() => view.filteredExecutions.length);
    const count = calls.length;
    resetConsolePreferencesForTest();
    await view.updateComplete;
    await view.loadExecutions();
    expect(view.filteredExecutions).to.be.empty;
    expect(view.shadowRoot!.querySelector('column-picker')).not.to.exist;
    expect(calls).to.have.length(count);
  });

  it('discards the old sort and figures when the session loses cost access', async () => {
    choice = false;
    permissions = ['view_flows', 'view_cost'];
    const view = await list();
    await waitUntil(() => view.filteredExecutions.length);
    view['table'].setSorting([{ id: 'cost', desc: true }]);
    rows = async () => Response.json([{ ...run, id: 'next' }]);
    session('account', ['view_flows']);
    await waitUntil(() => view.filteredExecutions[0]?.id === 'next');
    expect(view['table'].sorting).to.be.empty;
    expect(view.shadowRoot!.querySelector('token-figures')).not.to.exist;
    expect(view.shadowRoot!.textContent).not.to.contain('$0.08');
  });

  it('clears rows on disposal and rejects late reads from the old scope', async () => {
    choice = false;
    permissions = null;
    const view = await list();
    await waitUntil(() => view.filteredExecutions.length);
    let release!: (response: Response) => void;
    rows = () => new Promise((resolve) => (release = resolve));
    const refresh = view.loadExecutions();
    await waitUntil(() => !!release);
    setConsoleSession(null);
    await view.updateComplete;
    expect(view.filteredExecutions).to.be.empty;
    release(Response.json([run]));
    await refresh;
    expect(view.filteredExecutions).to.be.empty;
    expect(view.shadowRoot!.querySelector('tbody tr')).not.to.exist;
  });

  it('drops the previous page when a refresh denies access', async () => {
    const view = await list();
    await waitUntil(() => view.filteredExecutions.length);
    rows = async () => new Response(null, { status: 403 });
    await view.loadExecutions();
    expect(view.filteredExecutions).to.be.empty;
  });

  async function open(): Promise<ShadowRoot> {
    await prepareConsoleFrame();
    if (typeof choice !== 'number') session(account, permissions);
    const view = await fixture<FlowExecutionView>(
      html`<flow-execution-view .executionId=${'run'}></flow-execution-view>`
    );
    await waitUntil(() => view['flow']?.id === 'flow');
    await view.updateComplete;
    return view.shadowRoot!;
  }

  const failed = {
    ...run,
    status: 'FAILED',
    failure_category: 'model_transient',
  };

  for (const [label, execution] of [
    ['ordinary success', run],
    ['stopped review', { ...failed, stop_source: 'operator' }],
    ['unrelated failure', { ...failed, failure_category: 'budget_exceeded' }],
    ['missing answer', { ...failed, result: null }],
  ] as const) {
    it(`omits the recovery check for ${label}`, async () => {
      owner = true;
      detail = execution;
      const root = await open();
      expect(root.querySelector('execution-refinalize')).not.to.exist;
    });
  }

  it('does not offer saved answers or read metrics for a restricted member', async () => {
    detail = failed;
    const root = await open();
    expect(root.querySelector('execution-refinalize,[data-testid=strip-cost]'))
      .not.to.exist;
    expect(calls.some((path) => path.endsWith('/metrics'))).to.be.false;
  });

  it('does not carry an owner flag to a different account', async () => {
    const expected = [
      '/api/v1/auth/users/me',
      '/api/v1/flows/executions/run',
      '/api/v1/flows/flow',
    ];
    const reads = () => calls.filter((path) => expected.includes(path));
    choice = false;
    owner = true;
    detail = failed;
    const root = await open();
    expect(root.querySelector('execution-refinalize')).to.exist;

    // A replacement cache alone cannot authorize a read for another account.
    session('other', ['view_flows']);
    await waitUntil(() => root.textContent?.includes('Your access changed.'));
    expect(root.querySelector('sl-tab-group')).not.to.exist;
    expect(root.querySelector('execution-refinalize')).not.to.exist;
    expect(reads()).to.deep.equal(expected);

    // The shell replaces the routed view after verifying the new membership.
    root.host.remove();
    resetConsolePreferencesForTest();
    invalidateApiCaches();
    account = 'other';
    owner = false;
    const next = await open();
    expect(reads()).to.deep.equal([...expected, ...expected]);
    expect(next.querySelector('sl-tab-group')).to.exist;
    expect(next.querySelector('execution-refinalize')).not.to.exist;
  });

  it('removes the saved answer check after an unscoped identity reset', async () => {
    owner = true;
    detail = failed;
    const root = await open();
    expect(root.querySelector('execution-refinalize')).to.exist;
    resetConsolePreferencesForTest();
    await waitUntil(() => !root.querySelector('execution-refinalize'));
    expect(root.querySelector('sl-tab-group')).not.to.exist;
  });

  it('cancels review recovery on edit loss without a preferences cache', async () => {
    permissions = ['view_flows', 'edit_flows', 'execute_flows'];
    detail = { ...failed, native_review_recoverable: true };
    const root = await open();
    const recover = () =>
      [...root.querySelectorAll<HTMLElement>('.header-actions sl-button')].find(
        (button) => button.textContent?.trim() === 'Recover GitHub App review'
      );
    recover()!.click();
    const question = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]');
    await waitUntil(question);

    // Recovery needs edit rights independently of ordinary retry.
    permissions = ['view_flows', 'edit_flows'];
    invalidateUserProfileCache();
    await getUserProfile();
    await (root.host as FlowExecutionView).updateComplete;
    expect(question()).to.exist;
    permissions = ['view_flows'];
    invalidateUserProfileCache();
    await getUserProfile();
    await waitUntil(() => !question() && !recover());
    expect(root.querySelector('sl-tab-group')).to.exist;
    expect(
      calls.filter((path) => path.endsWith('/executions/run'))
    ).to.have.length(1);
  });

  it('does not offer recovery for an unrelated flow', async () => {
    owner = true;
    readOnly = false;
    detail = failed;
    expect((await open()).querySelector('execution-refinalize')).not.to.exist;
  });

  for (const status of ['FAILED', 'SUCCEEDED']) {
    it(`keeps manual review in Output for a recoverable ${status} run`, async () => {
      owner = status === 'FAILED';
      if (!owner) permissions?.push('manage_account');
      detail = owner
        ? failed
        : {
            ...run,
            result: {
              _preloop_native_result_candidates_v1: { native: run.result },
            },
          };
      const root = await open();
      const check = root.querySelector('execution-refinalize')!;
      expect(check.closest('sl-tab-panel')?.name).to.equal('output');
      expect(check.shadowRoot!.querySelector('[data-preview]')).to.exist;
      expect(calls.some((path) => path.endsWith('/refinalize'))).to.be.false;
    });
  }

  it('preserves the receipt for readers after recovery without another check', async () => {
    detail = {
      ...run,
      refinalization: { at: run.end_time, user_name: 'Account owner' },
    };
    const receipt = (await open()).querySelector(
      'execution-refinalize'
    )!.shadowRoot!;
    expect(receipt.textContent).to.contain('Re-finalized by');
    expect(receipt.querySelector('sl-button')).not.to.exist;
  });
});
