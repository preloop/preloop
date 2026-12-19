import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  getUserProfile,
  invalidateUserProfileCache,
  onUserProfileRead,
  type UserProfile,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  currentConsoleSession,
  setConsoleSession,
} from '../../console-session';
import { memberToken, renewMember } from '../../test-helpers/member-token';
import {
  getConsolePreferences,
  prepareConsoleFrame,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import './delivery-report-view';
import type { DeliveryReportView } from './delivery-report-view';
import type { DeliveryReportsView } from './delivery-reports-view';
import { detail, row } from './test-delivery-report';

function heldReply(): {
  reply: Promise<Response>;
  release: (response: Response) => void;
} {
  let release!: (response: Response) => void;
  const reply = new Promise<Response>((resolve) => (release = resolve));
  return { reply, release };
}

describe('Classic report access', () => {
  const full = ['view_flows', 'view_cost', 'view_projects', 'edit_issues'];
  const member = { id: 'member', account_id: 'account', person_id: 'person' };
  const withoutCost = full.filter((name) => name !== 'view_cost');
  let profile: () => Promise<Response>;
  let report: (list: boolean) => Promise<Response>;
  let assessment: () => Promise<Response>;
  let submit: ((path: string, body: string) => Promise<Response>) | undefined;
  let choice: 'missing' | null | false;
  let reads: string[];
  let stop: (() => void) | undefined;
  let list: DeliveryReportsView;
  let page: DeliveryReportView;
  let roots: ShadowRoot[];

  function answer(list: boolean, amount = 4.12, withheld = false): Response {
    const price = {
      cost_usd: amount,
      ...(withheld && { cost_withheld: true }),
    };
    if (list) return Response.json({ items: [row('run-1', price)], total: 1 });
    const data = detail(price);
    data.actions.dismiss = true;
    data.report.shipped![0].cost_usd = 1.25;
    data.report.spend = { cost_usd: amount, total_tokens: 15, limit_usd: 7 };
    data.report.reviewer_week = {
      project_id: 'project',
      reviewer_flow_id: 'reviewer',
      as_of: '2026-10-24T00:00:00Z',
    };
    return Response.json(data);
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', memberToken(1));
    choice = 'missing';
    reads = [];
    submit = undefined;
    profile = async () => Response.json({ ...member, permissions: full });
    report = async (list) => answer(list);
    assessment = async () => Response.json({ cost_withheld: true });
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
      if (
        submit &&
        init?.method === 'POST' &&
        (path === '/api/v1/delivery-reports/run-1/actions' ||
          path === '/api/v1/flows/flow-1/trigger')
      )
        return submit(path, String(init.body));
      if ((init?.method ?? 'GET') !== 'GET') {
        reads.push('write');
        throw new Error('Unexpected write');
      }
      if (!path.startsWith('/api/')) return new Response(null, { status: 404 });
      reads.push(path);
      if (path.endsWith('/auth/users/me')) return profile();
      if (path.endsWith('/features')) return Response.json({ features: {} });
      if (path.endsWith('/console/me'))
        return choice === 'missing'
          ? Response.json({}, { status: 404 })
          : Response.json({
              scope: 'frame',
              revision: '1',
              revealed: [],
              new_console: choice,
            });
      if (path.endsWith('/delivery-reports')) return report(true);
      if (path.endsWith('/delivery-reports/run-1')) return report(false);
      if (path.endsWith('/delivery-reports/run-2'))
        return Response.json(
          detail({ id: 'run-2', cost_usd: 0, cost_withheld: false })
        );
      if (path.endsWith('/reviewer-week')) return assessment();
      reads.push('unexpected');
      throw new Error('Unexpected read');
    });
  });

  afterEach(() => {
    stop?.();
    stop = undefined;
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    sinon.restore();
    expect(reads).not.to.include('write');
    expect(reads).not.to.include('unexpected');
  });

  // Like the shell, keep the same routed elements when a permission revision
  // replaces the cache. A missing preference has no cache to dispose.
  function publish(profile: Pick<UserProfile, 'permissions'>): void {
    const permissions = profile.permissions ?? null;
    const accessRevision = permissions?.slice().sort().join(',') ?? '*';
    if (currentConsoleSession()?.cache.scope.accessRevision === accessRevision)
      return;
    setConsoleSession({
      enabled: false,
      permissions,
      cache: new ConsoleReadCache({
        account: member.account_id,
        effectivePerson: member.id,
        person: member.person_id,
        scope: 'frame',
        accessRevision,
      }),
    });
  }

  async function open(): Promise<void> {
    const frame = await prepareConsoleFrame();
    if (getConsolePreferences().scope) {
      publish(frame!.profile!);
      stop = onUserProfileRead(publish);
    }
    list = await fixture(html`<delivery-reports-view></delivery-reports-view>`);
    page = await fixture(
      html`<delivery-report-view reportId="run-1"></delivery-report-view>`
    );
    roots = [list.shadowRoot!, page.shadowRoot!];
  }

  async function mount(): Promise<void> {
    await open();
    await waitUntil(() =>
      roots.every((root) => root.textContent!.includes('$4.12'))
    );
    expect(roots[1].textContent)
      .to.include('$1.25')
      .and.include('Ceiling $7.00');
  }

  function reportReads(): number {
    return reads.filter((path) => path.includes('delivery-reports')).length;
  }

  describe('verified report actions', () => {
    const grants = [...full, 'create_issues', 'execute_flows'];
    const actions = { open_issue: true, reopen: true, dismiss: true };
    const project = 'example/app';
    const reopen = 'reopen:example/app#7';
    const followUp = 'follow_up:0';
    type Action = 'dismiss' | 'open_issue' | 'reopen' | 'rerun';
    let posts: string[];
    let post: ReturnType<typeof heldReply>;

    beforeEach(() => {
      posts = [];
      post = heldReply();
      profile = async () => Response.json({ ...member, permissions: grants });
      report = async (list) => {
        if (list) return answer(true);
        const data = await answer(false).json();
        return Response.json({ ...data, actions, rerun_projects: [project] });
      };
      submit = async (path, body) => {
        posts.push(path.endsWith('/trigger') ? 'rerun' : JSON.parse(body).kind);
        return post.reply;
      };
    });

    afterEach(() => {
      expect(posts.length).to.be.at.most(1);
    });

    function button(id: string): HTMLElement | null {
      return roots[1].querySelector(`[data-testid="${id}"]`);
    }

    async function draft(): Promise<HTMLInputElement> {
      button('action-dismiss')!.click();
      await settled();
      const input = roots[1].querySelector<HTMLInputElement>(
        '.dismiss-form input'
      )!;
      input.value = 'Keep this draft';
      input.dispatchEvent(new Event('input'));
      await settled();
      input.focus();
      input.setSelectionRange(2, 6);
      return input;
    }

    function confirm(): void {
      button('dismiss-form')!.dispatchEvent(
        new Event('submit', { cancelable: true })
      );
    }

    async function start(kind: Action): Promise<void> {
      if (kind === 'dismiss') {
        await draft();
        confirm();
      } else {
        button(
          kind === 'rerun'
            ? 'rerun'
            : kind === 'open_issue'
              ? 'action-open-issue'
              : 'action-reopen'
        )!.click();
      }
      await settled();
      expect(posts).to.deep.equal([kind]);
    }

    function succeed(kind: Action): void {
      const key = kind === 'open_issue' ? followUp : reopen;
      const decision = {
        kind,
        status: kind === 'dismiss' ? 'dismissed' : 'applied',
      } as const;
      report = async () => {
        const data = detail({
          flow_name: 'Updated report',
          actions,
          rerun_projects: [project],
        });
        if (decision.kind !== 'rerun') {
          data.report.proposal_actions = {
            [key]: { ...decision, kind: decision.kind },
          };
        }
        return Response.json(data);
      };
      post.release(
        Response.json(kind === 'rerun' ? { id: 'new-run' } : { key, decision })
      );
    }

    for (const [kind, label] of [
      ['dismiss', 'Dismissed'],
      ['open_issue', 'Issue opened'],
      ['reopen', 'Reopened'],
      ['rerun', 'Open new execution'],
    ] as const) {
      for (const before of [true, false]) {
        it(`reconciles ${kind} verified ${before ? 'before' : 'after'} the reply`, async () => {
          choice = before ? false : 'missing';
          await mount();
          await start(kind);
          const held = heldReply();
          profile = () => held.reply;
          renewMember(memberToken(2));
          const checking = getUserProfile();
          if (!before) {
            succeed(kind);
            await new Promise(requestAnimationFrame);
            restricted();
            expect(reportReads()).to.equal(2);
            expect(roots[1].innerHTML).not.to.include('new-run');
          }
          held.release(Response.json({ ...member, permissions: grants }));
          await checking;
          if (before) succeed(kind);
          await waitUntil(() =>
            roots[1].textContent!.includes('Updated report')
          );
          expect(reportReads()).to.equal(3);
          expect(roots[1].textContent).to.include(label);
          expect(button('dismiss-form')).to.equal(null);
          if (kind === 'rerun')
            expect(button('rerun-execution')?.getAttribute('href')).to.include(
              'new-run'
            );
        });
      }
    }

    it('keeps an unsettled refusal private through a failed check and revocation', async () => {
      await mount();
      await start('reopen');
      profile = async () => Response.json({}, { status: 503 });
      renewMember(memberToken(2));
      await waitUntil(() => !!button('retry-report'));
      post.release(
        Response.json(
          {
            detail: { code: 'stale', message: 'Protected reason' },
          },
          { status: 409 }
        )
      );
      await new Promise(requestAnimationFrame);
      expect(roots[1].textContent).not.to.include('Protected reason');
      expect(reportReads()).to.equal(2);
      await renew(3, ['view_flows']);
      await waitUntil(() => reportReads() === 3);
      await renew(4, grants);
      expect(roots[1].textContent).not.to.include('Protected reason');
      expect(button('action-reopen')?.hasAttribute('disabled')).to.equal(true);
    });

    it('withdraws a completed execution link on loss through a later grant', async () => {
      await mount();
      await start('rerun');
      succeed('rerun');
      await waitUntil(() => !!button('rerun-execution'));
      await renew(2, full);
      expect(roots[1].innerHTML).not.to.include('new-run');
      await renew(3, grants);
      expect(roots[1].innerHTML).not.to.include('new-run');
      expect(button('rerun')?.hasAttribute('disabled')).to.equal(true);
    });

    it('never retries a dismissal while the report reload fails', async () => {
      await mount();
      await start('dismiss');
      confirm();
      await renew(2, grants);
      const reload = heldReply();
      report = () => reload.reply;
      post.release(
        Response.json({ key: reopen, decision: { status: 'dismissed' } })
      );
      await waitUntil(() => reportReads() === 3);
      confirm();
      reload.release(Response.json({}, { status: 503 }));
      await waitUntil(() => !!button('retry-report'));
      expect(roots[1].textContent).to.include('Action completed');
      expect(button('dismiss-confirm')?.hasAttribute('disabled')).to.equal(
        true
      );
      confirm();
      report = async () => {
        const data = detail({ actions });
        data.report.proposal_actions = {
          [reopen]: { kind: 'dismiss', status: 'dismissed' },
        };
        return Response.json(data);
      };
      button('retry-report')!.click();
      await waitUntil(() => !!button('decision'));
      expect(button('dismiss-form')).to.equal(null);
      expect(reportReads()).to.equal(4);
    });

    it('resumes only a fresh GET after repeated temporary failures and a late grant', async () => {
      await mount();
      await start('rerun');
      const check = heldReply();
      profile = () => check.reply;
      renewMember(memberToken(2));
      const checking = getUserProfile().catch(() => undefined);
      succeed('rerun');
      await new Promise(requestAnimationFrame);
      check.release(Response.json({}, { status: 503 }));
      await checking;
      await waitUntil(() => !!button('retry-report'));
      profile = async () => {
        throw new TypeError('Offline');
      };
      await page.load();
      await settled();
      restricted();
      expect(roots[1].innerHTML).not.to.include('new-run');
      expect(reportReads()).to.equal(2);
      profile = async () => Response.json({ ...member, permissions: grants });
      await getUserProfile();
      await waitUntil(() => !!button('rerun-execution'));
      expect(reportReads()).to.equal(3);
      expect(button('rerun')?.hasAttribute('disabled')).to.equal(true);
    });

    for (const kind of ['open_issue', 'rerun'] as const) {
      it(`keeps an uncertain ${kind} locked after a fresh read`, async () => {
        await mount();
        await start(kind);
        await renew(2, grants);
        post.release(
          Response.json({ detail: 'Private failure' }, { status: 502 })
        );
        await waitUntil(() =>
          roots[1].textContent!.includes('Could not confirm')
        );
        expect(roots[1].textContent).not.to.include('Private failure');
        const control = button(
          kind === 'rerun' ? 'rerun' : 'action-open-issue'
        )!;
        expect(control.hasAttribute('disabled')).to.equal(true);
        control.dispatchEvent(new Event('click'));
        expect(reportReads()).to.equal(3);
      });
    }

    it('does not replay an old-token 401 from the manual trigger', async () => {
      await mount();
      await start('rerun');
      await renew(2, grants);
      post.release(Response.json({}, { status: 401 }));
      await waitUntil(() => roots[1].textContent!.includes('Could not start'));
      expect(reportReads()).to.equal(3);
      expect(reads.some((path) => path.includes('refresh'))).to.equal(false);
    });

    it('uses the authoritative decision after a lost response and cost reduction', async () => {
      await mount();
      submit = async () => {
        posts.push('reopen');
        await post.reply;
        throw new TypeError('Offline');
      };
      await start('reopen');
      await renew(2, withoutCost);
      succeed('reopen');
      await waitUntil(() => !!button('decision'));
      expect(button('decision')!.textContent).to.include('Reopened');
      expect(roots[1].textContent).not.to.match(/\$\d|Ceiling/);
      expect(reportReads()).to.equal(3);
    });

    it('drops the protected rerun result on a narrower verified profile', async () => {
      await mount();
      await start('rerun');
      await renew(2, full);
      succeed('rerun');
      await waitUntil(() => roots[1].textContent!.includes('Updated report'));
      expect(roots[1].innerHTML).not.to.include('new-run');
      await renew(3, grants);
      expect(roots[1].innerHTML).not.to.include('new-run');
      expect(button('rerun')?.hasAttribute('disabled')).to.equal(true);
    });

    for (const loss of [
      'scope',
      'login',
      'permission',
      'refusal',
      'removal',
      'route',
    ] as const) {
      it(`discards a late reply on ${loss} change`, async () => {
        choice = false;
        await mount();
        await start('rerun');
        if (loss === 'scope') currentConsoleSession()!.cache.dispose();
        if (loss === 'login') renewMember(memberToken(2, 'member', 'other'));
        if (loss === 'permission') await renew(2, ['execute_flows']);
        if (loss === 'refusal') {
          profile = async () => Response.json({}, { status: 403 });
          renewMember(memberToken(2));
          await getUserProfile().catch(() => undefined);
        }
        if (loss === 'removal') page.remove();
        if (loss === 'route') {
          page.onBeforeEnter({ params: { reportId: 'run-2' } });
          page.onAfterEnter();
          await waitUntil(() => roots[1].textContent!.includes('$0.00'));
        }
        await settled();
        succeed('rerun');
        await new Promise(requestAnimationFrame);
        expect(roots[1].innerHTML).not.to.include('new-run');
        expect(reportReads()).to.equal(loss === 'route' ? 3 : 2);
        if (loss !== 'removal' && loss !== 'route') denied();
      });
    }

    it('discards late work and reviewer data until a fresh verified read', async () => {
      await mount();
      const reviewer = heldReply();
      assessment = () => reviewer.reply;
      const download = sinon.stub(URL, 'createObjectURL').returns('blob:inert');
      button('reviewer-week')!.click();
      await waitUntil(() =>
        reads.some((path) => path.endsWith('/reviewer-week'))
      );
      const late = heldReply();
      report = () => late.reply;
      const pending = page.load();
      await waitUntil(() => reportReads() === 3);
      profile = async () => Response.json({}, { status: 503 });
      renewMember(memberToken(2));
      await getUserProfile().catch(() => undefined);
      late.release(
        Response.json(detail({ flow_name: 'Old reply', cost_usd: 9 }))
      );
      await pending;
      await settled();
      restricted();
      expect(roots[1].textContent).not.to.include('Old reply');
      report = async (list) => answer(list, 2.71);
      await renew(3, grants);
      await waitUntil(() => roots[1].textContent!.includes('$2.71'));
      reviewer.release(Response.json({ cost_withheld: false }));
      await waitUntil(() => !page['downloadingAssessment']);
      expect(download.called).to.equal(false);
      expect(reportReads()).to.equal(4);
    });

    for (const mode of ['renewal', 'read'] as const) {
      it(`keeps the mounted draft through a transient profile failure on ${mode}`, async () => {
        await mount();
        const input = await draft();
        profile = async () => {
          if (mode === 'read') throw new TypeError('Offline');
          return Response.json({}, { status: 503 });
        };
        if (mode === 'renewal') {
          renewMember(memberToken(2));
          await getUserProfile().catch(() => undefined);
        } else {
          invalidateUserProfileCache();
          await Promise.all([page.load(), list.load()]);
        }
        await settled();
        expect(roots[1].activeElement === input).to.equal(true);
        expect([
          input.value,
          input.selectionStart,
          input.selectionEnd,
        ]).to.deep.equal(['Keep this draft', 2, 6]);
        restricted();
        expect(button('dismiss-confirm')?.hasAttribute('disabled')).to.equal(
          true
        );
        confirm();
        expect(posts).to.be.empty;
        expect(reportReads()).to.equal(2);
        profile = async () => Response.json({ ...member, permissions: grants });
        report = async (list) => answer(list, 2.25);
        for (const root of roots)
          root
            .querySelector<HTMLElement>('[data-testid="retry-report"]')!
            .click();
        await waitUntil(() =>
          roots.every((root) => root.textContent!.includes('$2.25'))
        );
        expect(
          roots[1].querySelector('.dismiss-form input') === input
        ).to.equal(true);
        expect(button('dismiss-confirm')?.hasAttribute('disabled')).to.equal(
          false
        );
        expect(reportReads()).to.equal(4);
      });
    }
  });

  function delayReports(amount = 4.12): () => void {
    const held = heldReply();
    report = async (list) => {
      await held.reply;
      return answer(list, amount);
    };
    return () => held.release(Response.json({}));
  }

  async function settled(): Promise<void> {
    await Promise.all([list.updateComplete, page.updateComplete]);
  }

  async function renew(version: number, permissions: string[]): Promise<void> {
    profile = async () => Response.json({ ...member, permissions });
    renewMember(memberToken(version));
    await getUserProfile();
    await settled();
  }

  function restricted(): void {
    for (const root of roots) {
      expect(root.textContent).to.include('Withheld');
      const titles = [...root.querySelectorAll('[title]')].map((node) =>
        node.getAttribute('title')
      );
      expect([root.textContent, ...titles].join(' ')).not.to.match(
        /\$\d|Ceiling/
      );
    }
    expect(roots[1].querySelector('#spend')?.textContent).to.include('15');
    expect(roots[1].querySelector('#shipped')?.textContent).to.include(
      'Add the export button'
    );
    expect(roots[1].querySelector('[data-testid="reviewer-week"]')).to.equal(
      null
    );
  }

  function denied(): void {
    for (const root of roots) {
      expect(root.querySelector('permission-denied')).to.exist;
      expect(root.innerHTML).not.to.match(
        /\$\d|example\/app|Add the export button/
      );
    }
  }

  for (const preference of ['missing', null, false] as const) {
    it(`removes mounted prices without a report read, choice ${preference}`, async () => {
      choice = preference;
      await mount();
      const input = roots[0].querySelector('sl-input')!;
      input.value = 'example';
      input.dispatchEvent(new Event('sl-input'));
      roots[1]
        .querySelector<HTMLElement>('[data-testid="action-dismiss"]')!
        .click();
      await settled();
      const draft = roots[1].querySelector<HTMLInputElement>(
        '.dismiss-form input'
      )!;
      draft.value = 'Keep this draft';
      draft.dispatchEvent(new Event('input'));
      await settled();
      draft.focus();
      draft.setSelectionRange(2, 6);
      await renew(2, full);
      for (const root of roots) expect(root.textContent).to.include('$4.12');
      await renew(3, withoutCost);
      restricted();
      expect(roots[0].querySelector('sl-input')?.value).to.equal('example');
      expect(roots[1].activeElement === draft).to.equal(true);
      expect([
        draft.value,
        draft.selectionStart,
        draft.selectionEnd,
      ]).to.deep.equal(['Keep this draft', 2, 6]);
      roots[1].querySelector<HTMLButtonElement>('#shipped .toggle')!.click();
      await settled();
      expect(
        roots[1].querySelector('#shipped .detail')?.textContent
      ).to.include('Export finishes');
      restricted();
      await renew(4, full);
      restricted();
      expect(
        reads.filter((path) => path.includes('delivery-reports'))
      ).to.have.length(2);
      expect(
        reads.filter((path) => path.endsWith('/auth/users/me'))
      ).to.have.length(4);
      expect(
        reads.filter((path) => path.endsWith('/console/me'))
      ).to.have.length(1);
      report = async (list) => answer(list, 3.21);
      await Promise.all([page.load(), list.load()]);
      await settled();
      for (const root of roots)
        expect(root.textContent).to.include('$3.21 est.');
      report = async (list) => answer(list, 0);
      await Promise.all([page.load(), list.load()]);
      await settled();
      for (const root of roots)
        expect(root.textContent).to.include('$0.00 est.');
    });
  }

  it('projects an interrupted opening read before the first paint', async () => {
    const release = delayReports();
    await open();
    await waitUntil(() => reportReads() === 2);
    await renew(2, full);
    await renew(3, withoutCost);
    const paints: string[] = [];
    const observer = new MutationObserver(() => {
      for (const root of roots) paints.push(root.textContent!);
    });
    try {
      for (const root of roots)
        observer.observe(root, {
          subtree: true,
          childList: true,
          characterData: true,
        });
      release();
      await waitUntil(
        () =>
          !!roots[1].querySelector('#spend') &&
          !!roots[0].querySelector('[data-testid="report-row"]')
      );
      restricted();
      expect(paints.join(' ')).not.to.match(/\$\d|Ceiling/);
      expect(
        reads.filter((p) => p.includes('delivery-reports'))
      ).to.have.length(2);
    } finally {
      observer.disconnect();
    }
  });

  it('requires a new report when access returns during a restricted read', async () => {
    await mount();
    await renew(2, withoutCost);
    const release = delayReports();
    const pending = [list.load(), page.load()];
    await waitUntil(() => reportReads() === 4);
    invalidateUserProfileCache();
    profile = async () => Response.json({ ...member, permissions: full });
    await getUserProfile();
    release();
    await Promise.all(pending);
    await settled();
    restricted();
  });

  it('honors a cached reduction even when the frame still allows cost', async () => {
    await mount();
    publish({ permissions: full });
    await renew(2, withoutCost);
    await Promise.all([list.load(), page.load()]);
    await settled();
    restricted();
  });

  it('rejects an interrupted profile after disconnect and reconnect', async () => {
    await mount();
    const held = heldReply();
    profile = () => held.reply;
    renewMember(memberToken(2));
    const checking = getUserProfile();
    const parents = [list.parentNode!, page.parentNode!];
    list.remove();
    page.remove();
    profile = async () =>
      Response.json({ ...member, permissions: withoutCost });
    renewMember(memberToken(3));
    await getUserProfile();
    parents[0].appendChild(list);
    parents[1].appendChild(page);
    await waitUntil(() =>
      roots.every((root) => root.textContent!.includes('Withheld'))
    );
    held.release(Response.json({ ...member, permissions: full }));
    await checking;
    await settled();
    restricted();
    list.remove();
    page.remove();
    const count = reads.length;
    renewMember(memberToken(4));
    await settled();
    expect(reads).to.have.length(count);
  });

  it('never retries a refused report or restores a previous price', async () => {
    await mount();
    report = async () =>
      Response.json({ detail: 'Required: view_cost' }, { status: 403 });
    await Promise.all([list.load(), page.load()]);
    await settled();
    restricted();
    report = async () => Response.json({}, { status: 401 });
    await Promise.all([list.load(), page.load()]);
    await settled();
    denied();
    expect(reads.filter((p) => p.includes('delivery-reports'))).to.have.length(
      6
    );
    expect(reads.some((p) => p.includes('refresh'))).to.equal(false);
  });

  it('withdraws work and drafts if the scoped reader is disposed', async () => {
    choice = false;
    await mount();
    roots[1]
      .querySelector<HTMLElement>('[data-testid="action-dismiss"]')!
      .click();
    await settled();
    expect(roots[1].querySelector('.dismiss-form')).to.exist;
    currentConsoleSession()!.cache.dispose();
    await Promise.resolve();
    await settled();
    denied();
    expect(roots[1].querySelector('.dismiss-form')).to.equal(null);
  });

  it('stops a delayed opening read after losing the flow role', async () => {
    const release = delayReports();
    await open();
    await waitUntil(() => reportReads() === 2);
    await renew(2, ['view_cost']);
    denied();
    release();
    await renew(3, full);
    denied();
  });

  it('does not trust an incomplete profile even without a preference scope', async () => {
    profile = async () => Response.json(member);
    await open();
    await waitUntil(() =>
      roots.every((root) => root.querySelector('permission-denied'))
    );
    denied();
    expect(reads.some((p) => p.includes('delivery-reports'))).to.equal(false);
  });

  it('retires old work on an unverified renewal without a retry', async () => {
    await mount();
    profile = async () => Response.json({}, { status: 403 });
    renewMember(memberToken(2));
    await waitUntil(() =>
      roots.every((root) => root.querySelector('permission-denied'))
    );
    denied();
    expect(reads.filter((p) => p.endsWith('/auth/users/me'))).to.have.length(2);
  });

  it('refuses a new login even with the same account and subject', async () => {
    await mount();
    renewMember(
      'x.' +
        btoa(
          JSON.stringify({
            sub: member.id,
            account_id: member.account_id,
            sid: 'other',
          })
        ) +
        '.x'
    );
    await settled();
    denied();
  });

  it('redacts an expired profile on expansion and shares one fresh check', async () => {
    await mount();
    const held = heldReply();
    profile = () => held.reply;
    const later = Date.now() + 60_000;
    sinon.stub(Date, 'now').returns(later);
    roots[1].querySelector<HTMLButtonElement>('#shipped .toggle')!.click();
    list.requestUpdate();
    await settled();
    restricted();
    held.release(Response.json({ ...member, permissions: withoutCost }));
    await getUserProfile();
    await settled();
    restricted();
    expect(reportReads()).to.equal(2);
    expect(reads.filter((p) => p.endsWith('/auth/users/me'))).to.have.length(2);
  });

  it('uses the latest accepted profile without an auth event or frame', async () => {
    await mount();
    invalidateUserProfileCache();
    profile = async () =>
      Response.json({ ...member, permissions: withoutCost });
    await getUserProfile();
    await settled();
    restricted();
    await renew(2, []);
    denied();
  });

  it('ignores a late grant after a second renewal and a cost veto after a newer read', async () => {
    await mount();
    const first = heldReply();
    profile = () => first.reply;
    renewMember(memberToken(2));
    const checking = getUserProfile();
    await settled();
    restricted();
    await renew(3, withoutCost);
    first.release(Response.json({ ...member, permissions: full }));
    await checking;
    await settled();
    restricted();
    await renew(4, full);
    const old = heldReply();
    report = async () => (await old.reply).clone();
    const pending = [list.load(), page.load()];
    await waitUntil(() => reportReads() === 4);
    report = async (list) => answer(list, 0);
    await Promise.all([list.load(), page.load()]);
    old.release(Response.json({}, { status: 403 }));
    await Promise.all(pending);
    await settled();
    for (const root of roots) expect(root.textContent).to.include('$0.00 est.');
  });

  it('keeps an independent server refusal through renewal and rejects older prices', async () => {
    await mount();
    const release = delayReports(8);
    const pending = [list.load(), page.load()];
    await waitUntil(() => reportReads() === 4);
    await renew(2, withoutCost);
    restricted();
    await renew(3, full);
    report = async (list) => answer(list, 5, true);
    await Promise.all([list.load(), page.load()]);
    release();
    await Promise.all(pending);
    await renew(4, full);
    restricted();
  });

  for (const field of ['id', 'person_id', 'account_id']) {
    it(`retires the original report on a different profile ${field}`, async () => {
      await mount();
      profile = async () =>
        Response.json({ ...member, [field]: 'other', permissions: full });
      renewMember(memberToken(2));
      await getUserProfile();
      await settled();
      denied();
    });
  }

  it('discards a delayed detail and list after membership replacement', async () => {
    await mount();
    const release = delayReports();
    const pending = [list.load(), page.load()];
    await waitUntil(() => reportReads() === 4);
    renewMember(memberToken(2, 'member', 'other'));
    release();
    await Promise.all(pending);
    await settled();
    denied();
  });

  it('keeps the newest routed detail when a superseded request ignores abort', async () => {
    await mount();
    const release = delayReports(8);
    const pending = page.load();
    await waitUntil(() => reportReads() === 3);
    page.onBeforeEnter({ params: { reportId: 'run-2' } });
    page.onAfterEnter();
    await waitUntil(() => roots[1].textContent!.includes('$0.00'));
    release();
    await pending;
    await settled();
    expect(roots[1].textContent).to.include('$0.00').and.not.include('$8.00');
    expect(roots[1].querySelector('#spend a')?.getAttribute('href')).to.equal(
      '/console/flows/executions/run-2'
    );
  });

  it('drops pending work if authentication is cleared during a check', async () => {
    await mount();
    const held = heldReply();
    profile = () => held.reply;
    renewMember(memberToken(2));
    const checking = getUserProfile();
    localStorage.removeItem('accessToken');
    window.dispatchEvent(new CustomEvent('auth-change'));
    await settled();
    denied();
    held.release(Response.json({ ...member, permissions: full }));
    await checking;
    await settled();
    denied();
  });

  it('does not finish an interrupted reviewer download on a later grant', async () => {
    await mount();
    const held = heldReply();
    assessment = () => held.reply;
    const download = sinon.stub(URL, 'createObjectURL').returns('blob:inert');
    roots[1]
      .querySelector<HTMLElement>('[data-testid="reviewer-week"]')!
      .click();
    await waitUntil(() =>
      reads.some((path) => path.endsWith('/reviewer-week'))
    );
    await renew(2, withoutCost);
    await renew(3, full);
    held.release(Response.json({ cost_withheld: false }));
    await waitUntil(() => !page['downloadingAssessment']);
    expect(download.called).to.equal(false);
    restricted();
  });

  it('withdraws cost on reviewer refusal without downloading or losing work', async () => {
    await mount();
    const download = sinon.stub(URL, 'createObjectURL').returns('blob:inert');
    roots[1]
      .querySelector<HTMLElement>('[data-testid="reviewer-week"]')!
      .click();
    await waitUntil(() =>
      reads.some((path) => path.endsWith('/reviewer-week'))
    );
    await waitUntil(() => roots[1].textContent!.includes('Withheld'));
    expect(download.called).to.equal(false);
    expect(roots[1].textContent)
      .to.include('Withheld')
      .and.include('Add the export button');
    expect(roots[1].textContent).not.to.match(/\$\d|Ceiling/);
  });
});
