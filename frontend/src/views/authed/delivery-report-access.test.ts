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
    profile = async () => Response.json({ ...member, permissions: full });
    report = async (list) => answer(list);
    assessment = async () => Response.json({ cost_withheld: true });
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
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
