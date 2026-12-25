import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import {
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  currentConsoleSession,
  setConsoleSession,
} from '../../console-session';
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
  let pausedRevision: number | null;
  let owner: boolean;
  let requests: string[];
  let opened: string[];
  let reply: (response: Response) => void;
  let profileReads: number;
  let nextProfile: Promise<Response> | undefined;
  let nextDetail: Promise<Response> | undefined;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    permissions = ['view_flows', 'edit_flows', 'execute_flows'];
    member = 'member';
    account = 'account';
    status = 'ERROR';
    eligible = true;
    pausedRevision = null;
    owner = false;
    requests = [];
    opened = [];
    profileReads = 0;
    nextProfile = nextDetail = undefined;
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const { pathname: path, search } = new URL(
        String(input),
        location.origin
      );
      if (init?.method === 'POST' && path.endsWith('/recover-native-review')) {
        requests.push(path + search);
        return new Promise<Response>((resolve) => (reply = resolve));
      }
      if (init?.method && init.method !== 'GET')
        throw Error('Unexpected action');
      if (path.endsWith('/auth/users/me')) {
        profileReads++;
        const held = nextProfile;
        nextProfile = undefined;
        if (held) return held;
        return Response.json({
          id: member,
          account_id: account,
          is_account_owner: owner,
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
        const held = nextDetail;
        nextDetail = undefined;
        if (held) return held;
        return Response.json({
          id: path.split('/').pop(),
          flow_id: 'flow',
          status,
          native_review_recoverable: eligible,
          paused_project_revision: pausedRevision,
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

  afterEach(async () => {
    view.remove();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    resetConfirmDialogForTests();
    // Toast opens on the next frame and owns its removal on sl-after-hide.
    // Removing it directly leaves its auto-hide timer running into later cases.
    for (const alert of document.querySelectorAll('sl-alert')) {
      await waitUntil(() => alert.open);
      await alert.hide();
    }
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

  function deferRead(): {
    pending: Promise<Response>;
    resolve: (response: Response) => void;
  } {
    let resolve!: (response: Response) => void;
    const pending = new Promise<Response>((done) => (resolve = done));
    return { pending, resolve };
  }

  async function holdDetail(): Promise<
    (changes?: Record<string, unknown> | Response) => Promise<void>
  > {
    const { pending, resolve } = deferRead();
    nextDetail = pending;
    const read = view.fetchExecution();
    await waitUntil(() => !nextDetail, 'detail requested');
    return async (changes = {}) => {
      resolve(
        changes instanceof Response
          ? changes
          : Response.json({
              id: 'run-a',
              flow_id: 'flow',
              status,
              native_review_recoverable: eligible,
              start_time: '2026-03-01T10:00:00Z',
              end_time: '2026-03-01T10:02:00Z',
              cost_withheld: true,
              ...changes,
            })
      );
      await read;
      await view.updateComplete;
    };
  }

  function failRenewal(): void {
    invalidateUserProfileCache();
    nextProfile = Promise.resolve(new Response(null, { status: 503 }));
  }

  const checkAccess = () =>
    view.shadowRoot!.querySelector<HTMLElement>('[data-check-recovery]');

  it('opens the child once when the write finishes before the detail', async () => {
    await enter();
    await submit();
    const release = await holdDetail();
    reply(Response.json(child));
    await settled();
    expect(opened).to.be.empty;
    await release();
    expect(opened).to.eql(['child']);
    expect(requests).to.have.length(1);
  });

  it('shows a current refusal after a pending detail refresh', async () => {
    await enter();
    await submit();
    const release = await holdDetail();
    reply(Response.json({ detail: 'Already recovered' }, { status: 409 }));
    await settled();
    expect(document.querySelector('sl-alert')).not.to.exist;
    await release();
    expect(document.querySelector('sl-alert')?.textContent ?? '').to.contain(
      'Already recovered'
    );
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  it('explains a failed access check before sending', async () => {
    const clock = sinon.useFakeTimers({ toFake: ['Date'] });
    await enter();
    const confirm = await ask();
    clock.tick(45_000);
    nextProfile = Promise.resolve(new Response(null, { status: 503 }));
    confirm.click();
    await settled();
    expect(requests).to.be.empty;
    expect(document.querySelector('sl-alert')?.textContent ?? '').to.contain(
      'No request was sent'
    );
    expect(recover()!.hasAttribute('loading')).to.equal(false);
  });

  it('rechecks access to a private result without another write', async () => {
    await enter();
    await submit();
    failRenewal();
    reply(Response.json({ ...child, id: 'private-child' }));
    await settled();
    expect(opened).to.be.empty;
    expect(view.shadowRoot!.innerHTML).not.to.contain('private-child');
    expect(checkAccess()).to.exist;
    expect(checkAccess()!.closest('sl-alert')!.textContent).to.contain(
      'All executions'
    );
    expect(recover()).not.to.exist;
    checkAccess()!.click();
    await waitUntil(() => opened.length === 1);
    expect(opened).to.eql(['private-child']);
    expect(requests).to.have.length(1);
  });

  it('does not send while refreshing the confirmed run', async () => {
    await enter();
    const confirm = await ask();
    const release = await holdDetail();
    confirm.click();
    await settled();
    await release();
    expect(requests).to.be.empty;
    expect(opened).to.be.empty;
    expect(document.querySelector('sl-alert')?.textContent ?? '').to.contain(
      'No request was sent'
    );
  });

  it('waits for the newest detail even when an older read settles first', async () => {
    await enter();
    await submit();
    const older = await holdDetail();
    reply(Response.json(child));
    await settled();
    const newer = await holdDetail();
    await older();
    expect(opened).to.be.empty;
    await newer({ status: 'STOPPED' });
    expect(opened).to.be.empty;
    expect(document.querySelector('sl-alert')).not.to.exist;
  });

  it('ignores a superseded detail that outlives the accepted read', async () => {
    await enter();
    await submit();
    const older = await holdDetail();
    const newer = await holdDetail();
    reply(Response.json(child));
    await settled();
    await newer();
    expect(opened).to.eql(['child']);
    await older({ native_review_recoverable: false });
    expect(opened).to.eql(['child']);
    expect(requests).to.have.length(1);
  });

  it('discards a held child when the flow changes', async () => {
    await enter();
    await submit();
    const release = await holdDetail();
    reply(Response.json(child));
    await settled();
    await release({ flow_id: null });
    expect(opened).to.be.empty;
    expect(checkAccess()).not.to.exist;
  });

  it('does not trust a mismatched detail or show the held result', async () => {
    await enter();
    await submit();
    const release = await holdDetail();
    reply(Response.json(child));
    await settled();
    await release({ id: 'run-b' });
    expect(opened).to.be.empty;
    expect(view.shadowRoot!.textContent).to.contain('Could not load');
    expect(view.shadowRoot!.textContent).to.contain('All executions');
  });

  it('retires a held refusal when the latest detail loses eligibility', async () => {
    await enter();
    await submit();
    const release = await holdDetail();
    reply(Response.json({ detail: 'Old refusal' }, { status: 409 }));
    await settled();
    await release({ native_review_recoverable: false });
    expect(document.querySelector('sl-alert')).not.to.exist;
    expect(opened).to.be.empty;
  });

  it('renews an expired profile after the accepted detail', async () => {
    const clock = sinon.useFakeTimers({ toFake: ['Date'] });
    await enter();
    await submit();
    const release = await holdDetail();
    reply(Response.json(child));
    await settled();
    const reads = profileReads;
    clock.tick(45_000);
    permissions = ['view_flows', 'edit_flows'];
    await release();
    await waitUntil(() => opened.length === 1);
    expect(profileReads).to.equal(reads + 1);
    expect(view.canRetry()).to.equal(false);
    expect(requests).to.have.length(1);
  });

  it('keeps a refusal private until access is verified again', async () => {
    await enter();
    await submit();
    failRenewal();
    reply(Response.json({ detail: 'Review declined' }, { status: 409 }));
    await settled();
    expect(document.querySelector('sl-alert')).not.to.exist;
    expect(view.shadowRoot!.textContent).not.to.contain('Review declined');
    expect(checkAccess()).to.exist;
    checkAccess()!.click();
    await waitUntil(() => !!document.querySelector('sl-alert'));
    expect(document.querySelector('sl-alert')!.textContent).to.contain(
      'Review declined'
    );
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  it('lets a failed check be repeated without submitting or redirecting twice', async () => {
    await enter();
    await submit();
    failRenewal();
    reply(Response.json(child));
    await settled();
    const first = checkAccess()!;
    const reads = profileReads;
    const held = deferRead();
    nextProfile = held.pending;
    first.click();
    first.click();
    await waitUntil(() => profileReads === reads + 1);
    held.resolve(new Response(null, { status: 503 }));
    await waitUntil(() => !!checkAccess() && checkAccess() !== first);
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
    first.click();
    checkAccess()!.click();
    await waitUntil(() => opened.length === 1);
    expect(profileReads).to.equal(reads + 2);
    expect(opened).to.eql(['child']);
    expect(requests).to.have.length(1);
  });

  it('rejects a stale renewal overtaken by a revoked grant', async () => {
    await enter();
    await submit();
    const held = deferRead();
    nextProfile = held.pending;
    invalidateUserProfileCache();
    reply(Response.json(child));
    await waitUntil(() => !nextProfile);
    const old = Response.json({ id: member, account_id: account, permissions });
    permissions = ['view_flows', 'execute_flows'];
    await refresh();
    held.resolve(old);
    await settled();
    expect(opened).to.be.empty;
    expect(checkAccess()).not.to.exist;
    expect(recover()).not.to.exist;
    expect(view.canRetry()).to.equal(true);
  });

  it('honors the accepted profile over a superseded failure', async () => {
    await enter();
    await submit();
    const held = deferRead();
    nextProfile = held.pending;
    invalidateUserProfileCache();
    reply(Response.json(child));
    await waitUntil(() => !nextProfile);
    await refresh();
    held.resolve(new Response(null, { status: 503 }));
    await settled();
    expect(opened).to.eql(['child']);
    expect(checkAccess()).not.to.exist;
    expect(requests).to.have.length(1);
  });

  it('does not let a previous visit check the result after returning', async () => {
    await enter();
    await submit();
    failRenewal();
    reply(Response.json(child));
    await settled();
    const stale = checkAccess()!;
    await enter('run-b');
    await enter();
    const reads = profileReads;
    stale.click();
    await view.updateComplete;
    expect(profileReads).to.equal(reads);
    expect(opened).to.be.empty;
    expect(checkAccess()).not.to.exist;
    expect(requests).to.have.length(1);
  });

  it('never restores a private result after edit is withdrawn', async () => {
    await enter();
    await submit();
    failRenewal();
    reply(Response.json(child));
    await settled();
    const check = checkAccess()!;
    permissions = ['view_flows', 'execute_flows'];
    check.click();
    await waitUntil(() => !checkAccess() && view.canRetry() && !recover());
    permissions = ['view_flows', 'edit_flows'];
    await refresh();
    check.click();
    await view.updateComplete;
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
    expect(recover()).to.exist;
  });

  it('rejects an account switch while a check is in flight', async () => {
    await enter();
    await submit();
    failRenewal();
    reply(Response.json(child));
    await settled();
    account = 'replacement';
    checkAccess()!.click();
    await waitUntil(
      () => !!view.shadowRoot!.textContent?.includes('Your access changed')
    );
    expect(checkAccess()).not.to.exist;
    expect(opened).to.be.empty;
    expect(document.querySelector('sl-alert')).not.to.exist;
  });

  it('does not reuse an invalid child after an access check', async () => {
    await enter();
    await submit();
    failRenewal();
    reply(Response.json({ ...child, flow_id: 'other' }));
    await settled();
    checkAccess()!.click();
    await waitUntil(() => !!document.querySelector('sl-alert'));
    expect(document.querySelector('sl-alert')!.textContent).to.contain(
      'All executions'
    );
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  it('reports an unverified outcome if the detail read fails', async () => {
    await enter();
    await submit();
    const release = await holdDetail();
    reply(Response.json({ ...child, id: 'private-child' }));
    await settled();
    await release(new Response(null, { status: 503 }));
    expect(view.shadowRoot!.textContent).to.contain(
      'recovery request was sent'
    );
    expect(view.shadowRoot!.innerHTML).not.to.contain('private-child');
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  it('waits for a refresh started during a profile check', async () => {
    await enter();
    await submit();
    const held = deferRead();
    nextProfile = held.pending;
    invalidateUserProfileCache();
    reply(Response.json(child));
    await waitUntil(() => !nextProfile);
    const release = await holdDetail();
    held.resolve(
      Response.json({ id: member, account_id: account, permissions })
    );
    await settled();
    expect(opened).to.be.empty;
    await release();
    expect(opened).to.eql(['child']);
    expect(requests).to.have.length(1);
  });

  it('requires an explicit check when renewal fails during a detail read', async () => {
    await enter();
    await submit();
    const held = deferRead();
    nextProfile = held.pending;
    invalidateUserProfileCache();
    reply(Response.json(child));
    await waitUntil(() => !nextProfile);
    const release = await holdDetail();
    held.resolve(new Response(null, { status: 503 }));
    await settled();
    await release();
    expect(opened).to.be.empty;
    expect(checkAccess()).to.exist;
    checkAccess()!.click();
    await waitUntil(() => opened.length === 1);
    expect(requests).to.have.length(1);
  });

  it('does not navigate on a stale check after a login replacement', async () => {
    await enter();
    await submit();
    failRenewal();
    reply(Response.json(child));
    await settled();
    const reads = profileReads;
    localStorage.setItem('accessToken', 'other-reader');
    checkAccess()!.click();
    await view.updateComplete;
    expect(checkAccess()).not.to.exist;
    expect(profileReads).to.equal(reads);
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  it('keeps an unreadable reply out of navigation and points to executions', async () => {
    await enter();
    await submit();
    reply(new Response(''));
    await settled();
    expect(opened).to.be.empty;
    expect(document.querySelector('sl-alert')?.textContent ?? '').to.contain(
      'Check All executions'
    );
    expect(requests).to.have.length(1);
  });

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

  /** Retire the frame and hold its navigation permission check. */
  function retire(): () => Promise<void> {
    const previous = currentConsoleSession()!.cache;
    let finish!: (cache: ConsoleReadCache) => void;
    previous.permissionCheck = new Promise((resolve) => (finish = resolve));
    setConsoleSession(null);
    invalidateUserProfileCache();
    return async () => {
      const profile = await getUserProfile();
      permissions = profile.permissions ?? null;
      publish('scope');
      finish(currentConsoleSession()!.cache);
      await view.updateComplete;
    };
  }

  it('keeps an interrupted recovery private and never resends it after rechecking', async () => {
    await enterCase();
    await submit();
    const release = await holdDetail();
    const finish = retire();
    reply(Response.json(child));
    await settled();
    expect(recover()).not.to.exist;
    await finish();
    await waitUntil(() => !!view.shadowRoot!.querySelector('.recovery-notice'));
    await release({ native_review_recoverable: true });
    const warning = view.shadowRoot!.querySelector('.recovery-notice')!;
    expect(warning.textContent).to.include('request was sent');
    expect(warning.querySelector('a')?.pathname).to.equal('/console/runs');
    expect(recover()).not.to.exist;
    expect(checkAccess()).not.to.exist;
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  for (const change of ['login', 'visit', 'read grant']) {
    it(`cannot restore the old run after a changed ${change} during recheck`, async () => {
      await enterCase();
      const finish = retire();
      const read = sinon.spy(view, 'fetchExecution');
      if (change === 'login')
        localStorage.setItem('accessToken', 'other-reader');
      if (change === 'visit') {
        view.onBeforeEnter({ params: { executionId: 'run-b' } });
        view.onBeforeEnter({ params: { executionId: 'run-a' } });
      }
      if (change === 'read grant') permissions = [];
      await finish();
      await view.updateComplete;
      expect(read.callCount).to.equal(0);
      expect(recover()).not.to.exist;
      expect(view.shadowRoot!.querySelector('work-case[heading]')).not.to.exist;
    });
  }

  it('drops the renewed detail if a login changes before its storage event', async () => {
    await enterCase();
    const finish = retire();
    const held = deferRead();
    nextDetail = held.pending;
    const read = sinon.spy(view, 'fetchExecution');
    await finish();
    await waitUntil(() => !nextDetail);
    localStorage.setItem('accessToken', 'other-reader');
    held.resolve(
      Response.json({
        id: 'run-a',
        flow_id: 'flow',
        status,
        native_review_recoverable: true,
      })
    );
    await read.lastCall.returnValue;
    await view.updateComplete;
    expect(view.shadowRoot!.querySelector('work-case[heading]')).not.to.exist;
    expect(view['execution']).to.equal(null);
    expect(read.callCount).to.equal(1);
  });

  it('checks the flow of a renewed detail and ignores a retired response', async () => {
    await enterCase();
    const release = await holdDetail();
    const finish = retire();
    nextDetail = Promise.resolve(
      Response.json({
        id: 'run-a',
        flow_id: 'other-flow',
        status,
        native_review_recoverable: true,
      })
    );
    await finish();
    await waitUntil(() => !nextDetail);
    await release();
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('work-case[error]:not([error=""])')
    );
    expect(recover()).not.to.exist;
    expect(requests).to.be.empty;
  });

  const alertText = () => document.querySelector('sl-alert')?.textContent ?? '';
  const notice = () => checkAccess()?.closest('sl-alert')?.textContent ?? '';

  // Only the reader metadata is parsed. These placeholders have no signature.
  function setLogin(sid: string): void {
    const data = { sub: member, account_id: account, sid };
    localStorage.setItem('accessToken', `x.${btoa(JSON.stringify(data))}.x`);
  }

  for (const shell of ['Classic', 'New']) {
    const visit = () => (shell === 'New' ? enterCase() : enter());

    it(`${shell} authorizes only the paused revision shown in the question`, async () => {
      pausedRevision = 42;
      owner = true;
      await visit();
      const confirm = await ask();
      expect(question()!.textContent).to.contain(
        'review and publication under flow revision 42'
      );
      expect(confirm.textContent).to.contain('Authorize one review');
      await view.fetchExecution();
      confirm.click();
      await waitUntil(() => requests.length === 1);
      expect(requests[0]).to.equal(
        '/api/v1/flows/executions/run-a/recover-native-review?paused_project_revision=42'
      );
      reply(Response.json(child));
      await settled();
      expect(opened).to.eql(['child']);
    });

    it(`${shell} retires a paused confirmation when the same run changes revision`, async () => {
      pausedRevision = 42;
      owner = true;
      await visit();
      const old = await ask();
      pausedRevision = 43;
      await view.fetchExecution();
      await waitUntil(() => !question());
      old.click();
      await settled();
      expect(requests).to.be.empty;
      await ask();
      expect(question()!.textContent).to.contain('flow revision 43');
      question()!.querySelector<HTMLElement>('sl-button.cancel')!.click();
      await settled();
      expect(requests).to.be.empty;
    });

    it(`${shell} drops paused confirmation when the primary owner becomes an admin`, async () => {
      pausedRevision = 42;
      owner = true;
      permissions!.push('manage_account');
      await visit();
      const confirm = await ask();
      owner = false;
      await refresh();
      await waitUntil(() => !question() && !recover());
      confirm.click();
      await settled();
      expect(requests).to.be.empty;
    });

    it(`${shell} rejects a different login for the same reader before sending`, async () => {
      setLogin('first');
      await visit();
      const confirm = await ask();
      const held = deferRead();
      nextProfile = held.pending;
      invalidateUserProfileCache();
      confirm.click();
      await waitUntil(() => !nextProfile);
      setLogin('second');
      held.resolve(
        Response.json({ id: member, account_id: account, permissions })
      );
      await settled();
      expect(requests).to.be.empty;
      expect(opened).to.be.empty;
      expect(alertText()).to.equal('');
    });

    it(`${shell} drops a held reply after a fresh login for the same reader`, async () => {
      setLogin('first');
      await visit();
      await submit();
      const release = await holdDetail();
      reply(Response.json(child));
      await settled();
      setLogin('second');
      await refresh();
      await release();
      expect(opened).to.be.empty;
      expect(checkAccess()).not.to.exist;
      expect(requests).to.have.length(1);
    });

    it(`${shell} retires the run when the renewed profile is forbidden`, async () => {
      await visit();
      await submit();
      invalidateUserProfileCache();
      nextProfile = Promise.resolve(new Response(null, { status: 403 }));
      reply(Response.json({ detail: 'Private refusal' }, { status: 409 }));
      await settled();
      expect(alertText()).to.equal('');
      expect(view.shadowRoot!.textContent).not.to.contain('Private refusal');
      expect(checkAccess()).not.to.exist;
      expect(recover()).not.to.exist;
      expect(opened).to.be.empty;
      expect(requests).to.have.length(1);
    });

    it(`${shell} applies a delayed refusal only after the latest permitted detail`, async () => {
      await visit();
      await submit();
      const older = await holdDetail();
      const latest = await holdDetail();
      reply(Response.json({ detail: 'Not allowed' }, { status: 403 }));
      await settled();
      await older();
      expect(alertText()).to.equal('');
      await latest();
      await waitUntil(() => alertText().includes('Not allowed'));
      await waitUntil(
        () =>
          !!view.shadowRoot!.querySelector('work-case[heading], sl-tab-group')
      );
      expect(recover()).not.to.exist;
      expect(view.canRetry()).to.equal(true);
      expect(opened).to.be.empty;
      expect(requests).to.have.length(1);
    });

    it(`${shell} waits for access and detail before reporting unreadable results`, async () => {
      await visit();
      await submit();
      const release = await holdDetail();
      failRenewal();
      reply(new Response(''));
      await settled();
      expect(alertText()).to.equal('');
      await release();
      await waitUntil(() => !!checkAccess());
      expect(recover()).not.to.exist;
      expect(alertText()).to.equal('');
      checkAccess()!.click();
      await checked();
      expect(alertText()).to.contain(
        shell === 'New' ? 'Check Runs' : 'Check All executions'
      );
      expect(opened).to.be.empty;
      expect(requests).to.have.length(1);
    });
  }

  it('explains failed access before sending from the case', async () => {
    await enterCase();
    const confirm = await ask();
    failRenewal();
    confirm.click();
    await settled();
    expect(alertText()).to.contain('No request was sent');
    expect(recover()!.hasAttribute('loading')).to.equal(false);
    expect(requests).to.be.empty;
  });

  it('leaves the case loading state if the latest detail fails after sending', async () => {
    await enterCase();
    await submit();
    const release = await holdDetail();
    reply(Response.json(child));
    await settled();
    await release(new Response(null, { status: 503 }));
    const frame = view.shadowRoot!.querySelector('work-case')!;
    expect(frame.loading).to.equal(false);
    expect(frame.error).to.contain('recovery request was sent');
    expect(frame.error).to.contain('Check Runs');
    expect(frame.error).not.to.contain('child');
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  it('explains a current refusal even when its detail is blank', async () => {
    await enterCase();
    await submit();
    reply(Response.json({ detail: ' ' }, { status: 409 }));
    await settled();
    expect(alertText()).to.contain('The review could not be recovered');
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  it('drops a pending case refusal when the latest detail revokes access', async () => {
    await enterCase();
    await submit();
    const release = await holdDetail();
    reply(Response.json({ detail: 'Private refusal' }, { status: 409 }));
    await settled();
    await release(new Response(null, { status: 403 }));
    expect(view.shadowRoot!.querySelector('work-case')!.noAccess).to.be.ok;
    expect(alertText()).to.equal('');
    expect(checkAccess()).not.to.exist;
    expect(opened).to.be.empty;
    expect(requests).to.have.length(1);
  });

  it('honors a newer verified grant over a superseded forbidden read', async () => {
    await enterCase();
    await submit();
    const held = deferRead();
    nextProfile = held.pending;
    invalidateUserProfileCache();
    reply(Response.json(child));
    await waitUntil(() => !nextProfile);
    await refresh();
    held.resolve(new Response(null, { status: 403 }));
    await settled();
    expect(opened).to.eql(['child']);
    expect(requests).to.have.length(1);
  });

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

  it('reports failed verification before sending without starting a review', async () => {
    await enter();
    const confirm = await ask();
    failRenewal();
    confirm.click();
    await settled();
    expect(alertText()).to.contain('No request was sent');
    expect(requests).to.be.empty;
    expect(opened).to.be.empty;
  });

  async function failAfterSuccess(): Promise<HTMLElement> {
    await submit();
    failRenewal();
    reply(Response.json(child));
    await settled();
    expect(opened).to.be.empty;
    expect(notice()).to.contain('verify access');
    expect(notice()).not.to.contain('child');
    expect(recover()).not.to.exist;
    expect(checkAccess()!.textContent).to.contain('Open recovered run');
    return checkAccess()!;
  }

  it('only rechecks access to open a successful result after renewal fails', async () => {
    await enter();
    const button = await failAfterSuccess();
    const reads = profileReads;
    failRenewal();
    button.click();
    await checked();
    expect(profileReads).to.equal(reads + 1);
    expect(checkAccess()!.textContent).to.contain('Open recovered run');
    expect(opened).to.be.empty;
    checkAccess()!.click();
    checkAccess()!.click();
    await waitUntil(() => opened.length === 1);
    expect(opened).to.eql(['child']);
    expect(profileReads).to.equal(reads + 2);
    expect(question()).not.to.exist;
    expect(requests).to.have.length(1);
  });

  it('drops a held result when edit is revoked during the explicit read', async () => {
    await enterCase();
    const button = await failAfterSuccess();
    const held = deferRead();
    nextProfile = held.pending;
    const reads = profileReads;
    button.click();
    await waitUntil(() => profileReads === reads + 1);
    permissions = ['view_flows'];
    held.resolve(
      Response.json({ id: member, account_id: account, permissions })
    );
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
    failRenewal();
    reply(Response.json({ detail: 'Restricted response' }, { status: 409 }));
    await settled();
    expect(notice()).to.contain('verify access');
    expect(alertText()).not.to.contain('Restricted response');
    expect(notice()).not.to.contain('Restricted response');
    expect(recover()).not.to.exist;
    expect(checkAccess()!.textContent).to.contain('Check access');
    checkAccess()!.click();
    await checked();
    expect(alertText()).to.contain('Restricted response');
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
    const held = deferRead();
    nextProfile = held.pending;
    const reads = profileReads;
    invalidateUserProfileCache();
    confirm.click();
    await waitUntil(() => profileReads === reads + 1);
    permissions = ['edit_flows'];
    held.resolve(
      Response.json({ id: member, account_id: account, permissions })
    );
    await settled();
    expect(requests).to.be.empty;
    expect(opened).to.be.empty;
  });

  it('retires a saved child when another login replaces the reader', async () => {
    await enterCase();
    const button = await failAfterSuccess();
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
      expect(alertText()).to.contain('Could not confirm the recovery result');
      expect(alertText()).to.contain('Check Runs');
      expect(opened).to.be.empty;
      expect(requests).to.have.length(1);
    });
  }
});
