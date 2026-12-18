import { expect, waitUntil } from '@open-wc/testing';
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
  isNewConsole,
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { FlowExecutionView } from './flow-execution-view';

describe('Review recovery', () => {
  const child = { id: 'child', flow_id: 'flow' };
  let view: FlowExecutionView;
  let permissions: string[] | null;
  let member: string;
  let account: string;
  let status: string;
  let settled: () => Promise<void>;
  let checked: () => Promise<void>;
  let eligible: boolean;
  let profileFailed: boolean;
  let detailGate: Promise<void> | undefined;
  let profileGate: Promise<void> | undefined;
  let profileReads: number;
  let detailReads: number;
  let requests: string[];
  let opened: string[];
  let reply: (response: Response) => void;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    permissions = ['view_flows', 'edit_flows', 'execute_flows'];
    member = 'member';
    account = 'account';
    status = 'ERROR';
    eligible = true;
    profileFailed = false;
    detailGate = profileGate = undefined;
    profileReads = detailReads = 0;
    requests = [];
    opened = [];
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
      if (init?.method === 'POST' && path.endsWith('/recover-native-review')) {
        requests.push(path);
        return new Promise<Response>((resolve) => (reply = resolve));
      }
      if (init?.method && init.method !== 'GET')
        throw Error('Unexpected action');
      if (path.endsWith('/auth/users/me')) {
        profileReads++;
        await profileGate;
        if (profileFailed) return Response.json({}, { status: 503 });
        return Response.json({
          id: member,
          account_id: account,
          permissions,
        });
      }
      if (path.endsWith('/runtime-sessions')) {
        return Response.json({ items: [], total: 0 });
      }
      if (path.endsWith('/flows/flow')) {
        return Response.json({ id: 'flow', name: 'Example flow' });
      }
      if (path.includes('/cases/run/')) {
        return Response.json({
          kind: 'run',
          id: path.split('/').pop(),
          flow_id: 'flow',
          flow_name: 'Example flow',
          status,
          attempts: [],
          links: [],
          cost: null,
          can_retry: true,
          can_stop: false,
          publications: [],
          record: {
            retention_days: 30,
            events: [],
            can_open: false,
            missing: true,
          },
        });
      }
      if (path.endsWith('/tree')) {
        const id = path.split('/').slice(-2)[0];
        return Response.json({
          execution_id: id,
          root_execution_id: id,
          execution: { id, flow_id: 'flow', status, cost_withheld: true },
          executions: [],
          rollup: {},
        });
      }
      if (/\/executions\/run-[ab]$/.test(path)) {
        detailReads++;
        await detailGate;
        return Response.json({
          id: path.split('/').pop(),
          flow_id: 'flow',
          status,
          native_review_recoverable: eligible,
          start_time: '2026-03-01T10:00:00Z',
          end_time: '2026-03-01T10:02:00Z',
          cost_withheld: true,
        });
      }
      return Response.json({ logs: [], events: [], source: 'database' });
    });
    view = new FlowExecutionView();
    // Drive the real header and dialog. Wait for the handler itself, even
    // when an old response should produce no observable change.
    const actions = view as unknown as {
      recoverAppReview(): Promise<void>;
      openReviewResult(): Promise<void>;
      openRecoveredRun(id: string): void;
    };
    const handler = sinon.spy(actions, 'recoverAppReview');
    const check = sinon.spy(actions, 'openReviewResult');
    checked = async () => {
      await check.lastCall.returnValue;
      await view.updateComplete;
    };
    sinon.stub(actions, 'openRecoveredRun').callsFake((id) => opened.push(id));
    settled = async () => {
      await handler.lastCall.returnValue;
      await view.updateComplete;
    };
  });

  afterEach(() => {
    view.remove();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    resetConfirmDialogForTests();
    document.querySelectorAll('sl-alert').forEach((el) => el.remove());
    sinon.restore();
    localStorage.clear();
  });

  const recover = () =>
    view.shadowRoot?.querySelector<HTMLElement>(
      isNewConsole()
        ? '[data-testid=recover-review]'
        : '.header-actions > sl-button'
    );
  const question = () =>
    document
      .querySelector('confirm-dialog')
      ?.shadowRoot?.querySelector('sl-dialog[open]');

  function publish(scope: string): void {
    setConsoleSession({
      enabled: isNewConsole(),
      permissions,
      cache: new ConsoleReadCache({
        account: 'account',
        person: member,
        effectivePerson: member,
        scope,
        accessRevision: permissions?.join(',') ?? '*',
      }),
    });
  }

  async function refresh(): Promise<void> {
    invalidateUserProfileCache();
    await getUserProfile();
    await view.updateComplete;
  }

  async function enter(id = 'run-a'): Promise<void> {
    view.onBeforeEnter({ params: { executionId: id } });
    if (!view.isConnected) document.body.append(view);
    await view.updateComplete;
    await waitUntil(
      () =>
        !!recover() &&
        view.canRetry() &&
        !view.shadowRoot!.querySelector('.page-loading'),
      'run header'
    );
  }

  async function ask(): Promise<HTMLElement> {
    recover()!.click();
    await waitUntil(() => !!question(), 'review confirmation');
    return question()!.querySelector<HTMLElement>(
      '[data-testid=confirm-dialog-confirm]'
    )!;
  }

  async function submit(): Promise<void> {
    const count = requests.length;
    (await ask()).click();
    await waitUntil(() => requests.length === count + 1, 'recovery request');
  }

  it('drops the question when the route changes', async () => {
    await enter();
    const old = await ask();
    await enter('run-b');
    old.click();
    await settled();
    expect(requests).to.be.empty;
    expect(recover()!.hasAttribute('loading')).to.equal(false);
  });

  it('drops the question when edit access is withdrawn', async () => {
    await enter();
    const old = await ask();
    permissions = ['view_flows', 'execute_flows'];
    await refresh();
    await settled();
    expect(recover()).not.to.exist;
    expect(view.shadowRoot!.querySelector('sl-tab-group')).to.exist;
    expect(question()).not.to.exist;
    old.click();
    await settled();
    expect(requests).to.be.empty;
  });

  it('ignores a late failure after returning to the same route', async () => {
    await enter();
    await submit();
    await enter('run-b');
    await enter();
    reply(Response.json({ detail: 'Old failure' }, { status: 409 }));
    await settled();
    expect(document.querySelector('sl-alert')).not.to.exist;
  });

  it('cancels without submitting', async () => {
    await enter();
    await ask();
    question()!.querySelector<HTMLElement>('sl-button.cancel')!.click();
    await settled();
    expect(requests).to.be.empty;
    expect(recover()!.hasAttribute('loading')).to.equal(false);
  });

  it('recovers once after a same-reader renewal without execute access', async () => {
    await enter();
    const confirm = await ask();
    permissions = ['view_flows', 'edit_flows'];
    invalidateApiCaches('refresh');
    await refresh();
    expect(view.canRetry()).to.equal(false);
    expect(question()).to.exist;
    recover()!.click();
    confirm.click();
    await waitUntil(() => requests.length > 0);
    reply(Response.json(child));
    await waitUntil(() => opened.length > 0);
    expect(opened).to.eql(['child']);
    expect(requests).to.eql([
      '/api/v1/flows/executions/run-a/recover-native-review',
    ]);
    expect(recover()!.hasAttribute('loading')).to.equal(false);
  });

  it('allows the OSS reader to recover after the cached profile expires', async () => {
    permissions = null;
    status = 'TIMED_OUT';
    await enter();
    invalidateUserProfileCache();
    await submit();
    reply(Response.json(child));
    await waitUntil(() => opened.length === 1);
  });

  it('checks a renewed profile before submitting without a frame', async () => {
    await enter();
    const confirm = await ask();
    permissions = ['view_flows'];
    invalidateUserProfileCache();
    confirm.click();
    await waitUntil(() => !recover(), 'grant rechecked');
    expect(requests).to.be.empty;
  });

  it('keeps the same eligible run across a detail and profile refresh', async () => {
    await enter();
    const confirm = await ask();
    await view.fetchExecution();
    await refresh();
    expect(question()).to.exist;
    confirm.click();
    await waitUntil(() => requests.length === 1);
    await view.fetchExecution();
    reply(Response.json(child));
    await waitUntil(() => opened.length === 1);
  });

  it('checks a profile invalidated during recovery before navigating', async () => {
    await enter();
    await submit();
    permissions = ['view_flows'];
    invalidateUserProfileCache();
    reply(Response.json(child));
    await settled();
    expect(opened).to.be.empty;
    expect(recover()).not.to.exist;
  });

  it('cannot revive a submitted recovery by restoring edit access', async () => {
    await enter();
    await submit();
    permissions = ['view_flows'];
    await refresh();
    permissions = ['view_flows', 'edit_flows'];
    await refresh();
    expect(recover()!.hasAttribute('loading')).to.equal(false);
    reply(Response.json(child));
    await settled();
    expect(opened).to.be.empty;
  });

  it('dismisses the question on a scoped edit reduction and keeps retry separate', async () => {
    await getUserProfile();
    publish('scope');
    await enter();
    await ask();
    permissions = ['view_flows', 'execute_flows'];
    await refresh();
    publish('scope');
    await waitUntil(() => !question() && !recover() && view.canRetry());
    const pending = view.retryExecution();
    await waitUntil(() => !!question());
    expect(question()!.textContent).to.contain('Retry run');
    question()!.querySelector<HTMLElement>('sl-button.cancel')!.click();
    await pending;
    expect(requests).to.be.empty;
  });

  it('retires the question when the displayed run becomes ineligible', async () => {
    await enter();
    const old = await ask();
    eligible = false;
    await view.fetchExecution();
    await waitUntil(() => !question() && !recover());
    old.click();
    await settled();
    expect(requests).to.be.empty;
  });

  it('refuses the old button between route selection and the next paint', async () => {
    await enter();
    const old = recover()!;
    view.onBeforeEnter({ params: { executionId: 'run-b' } });
    old.click();
    await settled();
    expect(question()).not.to.exist;
    expect(requests).to.be.empty;
  });

  it('does not send after a login replacement before its storage event', async () => {
    await enter();
    const confirm = await ask();
    localStorage.setItem('accessToken', 'other-reader');
    confirm.click();
    await settled();
    expect(requests).to.be.empty;
  });

  for (const change of [
    'route',
    'reconnect',
    'edit',
    'member',
    'account',
    'scope',
    'status',
    'eligibility',
  ]) {
    it(`ignores a recovery result after a change of ${change}`, async () => {
      if (change === 'scope') {
        await getUserProfile();
        publish('original');
      }
      await enter();
      await submit();
      if (change === 'route') {
        await enter('run-b');
        await enter();
      } else if (change === 'reconnect') {
        view.remove();
        await enter();
      } else if (change === 'scope') {
        publish('replacement');
      } else if (change === 'eligibility' || change === 'status') {
        if (change === 'status') status = 'STOPPED';
        else eligible = false;
        await view.fetchExecution();
      } else {
        if (change === 'member') member = 'replacement';
        else if (change === 'account') account = 'replacement';
        else permissions = ['view_flows', 'execute_flows'];
        await refresh();
      }
      reply(Response.json(child));
      await settled();
      expect(opened).to.be.empty;
      expect(document.querySelector('sl-alert')).not.to.exist;
      expect(recover()?.hasAttribute('loading')).not.to.equal(true);
    });
  }

  it('does not release a newer recovery when the old request settles', async () => {
    await enter();
    await submit();
    const old = reply;
    const finished = settled();
    await enter('run-b');
    await submit();
    old(Response.json(child));
    await finished;
    expect(opened).to.be.empty;
    expect(recover()!.hasAttribute('loading')).to.equal(true);
    reply(Response.json({ ...child, id: 'new-child' }));
    await waitUntil(() => opened.length === 1);
    expect(opened).to.eql(['new-child']);
  });

  it('suppresses rate-limit notices from a previous login', async () => {
    const toast = sinon.spy();
    window.addEventListener('show-toast', toast);
    try {
      await enter();
      await submit();
      localStorage.setItem('accessToken', 'other-reader');
      reply(Response.json({ detail: 'Old failure' }, { status: 429 }));
      await settled();
      expect(toast.called).to.equal(false);
      expect(document.querySelector('sl-alert')).not.to.exist;
    } finally {
      window.removeEventListener('show-toast', toast);
    }
  });

  it('reports a current refusal once without replay', async () => {
    await enter();
    await submit();
    reply(Response.json({ detail: 'Review refused' }, { status: 401 }));
    await waitUntil(() => !!document.querySelector('sl-alert'));
    expect(document.querySelector('sl-alert')!.textContent).to.contain(
      'Review refused'
    );
    expect(requests).to.have.length(1);
    expect(opened).to.be.empty;
    expect(recover()!.hasAttribute('loading')).to.equal(false);
  });

  it('rejects a child from another flow', async () => {
    await enter();
    await submit();
    reply(Response.json({ ...child, flow_id: 'other' }));
    await waitUntil(() => !!document.querySelector('sl-alert'));
    expect(opened).to.be.empty;
  });

  async function enterCase(): Promise<void> {
    setNewConsoleForTest(true);
    await getUserProfile();
    publish('scope');
    await enter();
    expect(view.shadowRoot!.querySelector('work-case')?.heading).to.be.ok;
  }

  async function holdDetail(): Promise<() => Promise<void>> {
    let release!: () => void;
    detailGate = new Promise<void>((resolve) => (release = resolve));
    const reads = detailReads;
    const pending = view.fetchExecution();
    await waitUntil(() => detailReads === reads + 1);
    return async () => {
      release();
      await pending;
      await view.updateComplete;
    };
  }

  const alertText = () => document.querySelector('sl-alert')?.textContent ?? '';

  it('keeps a successful child when the POST finishes before the same run refresh', async () => {
    await enterCase();
    await submit();
    const finish = await holdDetail();
    const response = Response.json(child);
    const parsed = sinon.spy(response, 'json');
    reply(response);
    await waitUntil(() => parsed.called);
    await parsed.firstCall.returnValue;
    expect(opened).to.be.empty;
    await finish();
    await settled();
    expect(opened).to.eql(['child']);
    expect(requests).to.eql([
      '/api/v1/flows/executions/run-a/recover-native-review',
    ]);
  });

  it('checks eligibility again when a held detail changes after the POST', async () => {
    await enterCase();
    await submit();
    const finish = await holdDetail();
    const response = Response.json(child);
    const parsed = sinon.spy(response, 'json');
    reply(response);
    await waitUntil(() => parsed.called);
    await parsed.firstCall.returnValue;
    expect(opened).to.be.empty;
    eligible = false;
    await finish();
    await settled();
    expect(opened).to.be.empty;
    expect(recover()).not.to.exist;
  });

  it('does not send while refreshing the confirmed run', async () => {
    await enter();
    const confirm = await ask();
    const finish = await holdDetail();
    confirm.click();
    await settled();
    await finish();
    expect(requests).to.be.empty;
    expect(opened).to.be.empty;
  });

  it('reports failed verification before sending without starting a review', async () => {
    await enter();
    const confirm = await ask();
    profileFailed = true;
    invalidateUserProfileCache();
    confirm.click();
    await settled();
    expect(alertText()).to.contain('No review was requested');
    expect(requests).to.be.empty;
    expect(opened).to.be.empty;
  });

  async function failAfterSuccess(): Promise<HTMLElement> {
    await submit();
    profileFailed = true;
    invalidateUserProfileCache();
    reply(Response.json(child));
    await settled();
    expect(opened).to.be.empty;
    expect(alertText()).to.contain('verify access');
    expect(alertText()).not.to.contain('child');
    expect(recover()!.textContent).to.contain('Open recovered run');
    return recover()!;
  }

  it('only rechecks access to open a successful result after renewal fails', async () => {
    await enter();
    const button = await failAfterSuccess();
    const reads = profileReads;
    button.click();
    await checked();
    expect(profileReads).to.equal(reads + 1);
    expect(recover()!.textContent).to.contain('Open recovered run');
    expect(opened).to.be.empty;
    profileFailed = false;
    recover()!.click();
    recover()!.click();
    await waitUntil(() => opened.length === 1);
    expect(opened).to.eql(['child']);
    expect(profileReads).to.equal(reads + 2);
    expect(question()).not.to.exist;
    expect(requests).to.have.length(1);
  });

  it('drops a held result when edit is revoked during the explicit read', async () => {
    await enterCase();
    const button = await failAfterSuccess();
    profileFailed = false;
    let release!: () => void;
    profileGate = new Promise<void>((resolve) => (release = resolve));
    const reads = profileReads;
    button.click();
    await waitUntil(() => profileReads === reads + 1);
    permissions = ['view_flows'];
    release();
    await getUserProfile();
    publish('scope');
    await checked();
    await waitUntil(() => !recover());
    expect(view.shadowRoot!.querySelector('work-case')?.heading).to.be.ok;
    button.click();
    expect(requests).to.have.length(1);
    expect(opened).to.be.empty;
  });

  it('ignores a result button retained across visits to the same run', async () => {
    await enter();
    const old = await failAfterSuccess();
    profileFailed = false;
    await enter('run-b');
    await enter();
    old.click();
    await view.updateComplete;
    expect(question()).not.to.exist;
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  it('never exposes a refusal after failed profile renewal', async () => {
    await enterCase();
    await submit();
    profileFailed = true;
    invalidateUserProfileCache();
    reply(Response.json({ detail: 'Restricted response' }, { status: 409 }));
    await settled();
    expect(alertText()).to.contain('verify access');
    expect(alertText()).not.to.contain('Restricted response');
    expect(requests).to.have.length(1);
    expect(opened).to.be.empty;
  });

  it('rejects a stale case button between selecting a new route and rendering it', async () => {
    await enterCase();
    const old = recover()!;
    view.onBeforeEnter({ params: { executionId: 'run-b' } });
    old.click();
    await settled();
    expect(question()).not.to.exist;
    expect(requests).to.be.empty;
  });

  it('ignores case replies after a profile revokes edit before the frame updates', async () => {
    await enterCase();
    await submit();
    permissions = ['view_flows'];
    await refresh();
    reply(Response.json(child));
    await settled();
    expect(opened).to.be.empty;
    expect(document.querySelector('sl-alert')).not.to.exist;
  });

  it('ignores a late refusal when another case is active', async () => {
    await enterCase();
    await submit();
    await enter('run-b');
    reply(Response.json({ detail: 'Old refusal' }, { status: 403 }));
    await settled();
    expect(document.querySelector('sl-alert')).not.to.exist;
    expect(recover()).to.exist;
  });

  it('rejects a confirmed row whose flow changed before the request', async () => {
    await enterCase();
    const confirm = await ask();
    view['execution']!.flow_id = 'other';
    confirm.click();
    await settled();
    expect(requests).to.be.empty;
    expect(opened).to.be.empty;
  });

  it('never sends on late read revocation during confirmation renewal', async () => {
    await enterCase();
    const confirm = await ask();
    let release!: () => void;
    profileGate = new Promise<void>((resolve) => (release = resolve));
    const reads = profileReads;
    invalidateUserProfileCache();
    confirm.click();
    await waitUntil(() => profileReads === reads + 1);
    permissions = ['edit_flows'];
    release();
    await settled();
    expect(requests).to.be.empty;
    expect(opened).to.be.empty;
  });

  it('retires a saved child when another login replaces the reader', async () => {
    await enterCase();
    const button = await failAfterSuccess();
    profileFailed = false;
    const reads = profileReads;
    localStorage.setItem('accessToken', 'other-reader');
    button.click();
    await checked();
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
    expect(profileReads).to.equal(reads);
  });

  it('keeps the original question through a verified case refresh', async () => {
    status = 'TIMEOUT';
    await enterCase();
    const confirm = await ask();
    await view.fetchExecution();
    await refresh();
    expect(question()).to.exist;
    confirm.click();
    await waitUntil(() => requests.length === 1);
    reply(Response.json(child));
    await settled();
    expect(opened).to.eql(['child']);
  });

  for (const [why, result] of [
    ['missing flow', { id: 'child' }],
    ['wrong flow', { ...child, flow_id: 'other' }],
    ['missing ID', { flow_id: 'flow' }],
    ['invalid ID', { ...child, id: '../other' }],
    ['original ID', { ...child, id: 'RUN-A' }],
  ] as const) {
    it(`rejects a malformed case result with ${why}`, async () => {
      await enterCase();
      await submit();
      reply(Response.json(result));
      await settled();
      expect(alertText()).to.contain('did not return a new run');
      expect(opened).to.be.empty;
      expect(requests).to.have.length(1);
    });
  }
});
