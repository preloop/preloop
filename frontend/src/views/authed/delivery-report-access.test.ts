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
import type { DeliveryReportView } from './delivery-report-view';
import './delivery-report-view';
import './delivery-reports-view';

function button(root: ShadowRoot, label: string): HTMLElement {
  const match = Array.from(
    root.querySelectorAll<HTMLElement>('button,sl-button')
  ).find((el) => el.textContent?.trim() === label);
  if (!match) throw Error('Missing button ' + label);
  return match;
}

function frame(
  enabled = true,
  permissions: string[] | null = null
): ConsoleSession {
  const session = {
    enabled,
    permissions,
    cache: new ConsoleReadCache({
      account: 'account',
      person: 'member',
      effectivePerson: 'member',
      scope: 'reports',
      accessRevision: '1',
    }),
  };
  setConsoleSession(session);
  return session;
}

function deferred(): { wait: Promise<void>; release: () => void } {
  let release!: () => void;
  const wait = new Promise<void>((done) => (release = done));
  return { wait, release };
}

const base = '/api/v1/delivery-reports';
const week = base + '/run-1';
const profile = '/api/v1/auth/users/me';
const work = week + '/work/page';
const policy = '/api/v1/delivery-report/policy';
const assessment = '/api/v1/projects/project/reviewer-week';
const columns = {
  shipped: 1,
  closed_issues: 0,
  open_past_window: 0,
  open_questions: 0,
  follow_ups: 0,
  reopen_requests: 0,
};
const project = {
  project_id: 'project',
  reviewer_flow_id: 'reviewer',
  as_of: '2026-10-24T00:00:00Z',
};

function summary() {
  const data = detail({
    cost_withheld: false,
    rerun_projects: ['example/app'],
  });
  data.report.reviewer_week = project;
  data.report.delta = {
    previous_report: {
      shipped: 3,
      spend_usd: '8.75',
      invoice_usd: 12,
      cost: 'label',
    },
  };
  return { ...data, sections: { ...columns } };
}

function rows(root: ShadowRoot): ShadowRoot | undefined {
  return root.querySelector('console-windowed-list')?.shadowRoot ?? undefined;
}

function content(root: ShadowRoot): string {
  return (root.textContent + ' ' + (rows(root)?.textContent ?? '')).replace(
    /\s+/g,
    ' '
  );
}

function htmlWithoutLitMarkers(root: ShadowRoot): string {
  // Inspect a copy so removing Lit's part markers cannot disturb a later render.
  const copy = document.implementation.createHTMLDocument();
  for (const child of root.childNodes) {
    copy.body.append(copy.importNode(child, true));
  }
  const comments = copy.createNodeIterator(copy.body, NodeFilter.SHOW_COMMENT);
  let node: Node | null;
  while ((node = comments.nextNode())) {
    if (node instanceof Comment && /^\?lit\$\d{9}\$$/.test(node.data)) {
      node.remove();
    }
  }
  return copy.body.innerHTML;
}

const runReplyPattern = /foreign-run|protected-run|Report run started|\$4/;

describe('Delivery report access boundaries', () => {
  let data: ReturnType<typeof summary>;
  let permissions: string[] | null | undefined;
  let veto: boolean;
  let status: number;
  let calls: string[];
  let block: (path: string, url: URL) => Promise<Response | undefined>;
  let blob: sinon.SinonStub;
  const item = {
    id: '0',
    ref: 'example/app#1',
    title: 'Visible work',
    project: 'example/app',
    cost_usd: 0,
    unpriced: 1,
    runs: [
      {
        id: 'first',
        status: 'SUCCEEDED',
        cost_usd: 0,
        unpriced: false,
        retries: 1,
      },
      {
        id: 'other',
        status: 'FAILED',
        cost_usd: null,
        unpriced: true,
        retries: 0,
      },
    ],
  };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'inert');
    calls = [];
    veto = false;
    data = summary();
    status = 200;
    permissions = null;
    block = async () => undefined;
    blob = sinon.stub(URL, 'createObjectURL').returns('blob:report');
    sinon.stub(HTMLAnchorElement.prototype, 'click');
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname;
      if (!path.startsWith('/api/')) return new Response('', { status: 404 });
      calls.push(path);
      if (path === actions || path === trigger) {
        expect(init?.method).to.equal('POST');
        expect(init?.redirect).to.equal('error');
      }
      if (
        path === assessment ||
        (path === work && url.searchParams.has('cursor'))
      )
        expect(init?.cache).to.equal('no-store');
      const custom = await block(path, url);
      if (custom) return custom;
      if (path === profile)
        return Response.json({
          id: 'member',
          account_id: 'account',
          permissions,
        });
      if (path === week || path === week + '/summary')
        return Response.json(data, { status });
      if (path === base || path === base + '/page')
        return Response.json({ items: [data], total: 1, nextCursor: null });
      if (path === base + '/schedules')
        return Response.json({
          schedules: [],
          receipts: [],
          failing: [],
          members: [],
          projects: [],
        });
      if (path.endsWith('/count'))
        return Response.json({ matched: 1, total: 1 });
      if (path === work)
        return Response.json({
          items: [item],
          nextCursor: null,
          cost_withheld: veto,
        });
      if (path === assessment)
        return Response.json({ current: { cost: { priced_usd: 2 } } });
      if (path === policy)
        return Response.json({ effective: { per_run_usd: 5 } });
      throw Error('Unexpected request');
    });
  });
  afterEach(async () => {
    sinon.restore();
    setConsoleSession(null);
    history.replaceState({}, '', '/');
    localStorage.removeItem('preloop.delivery_reports.view_mode');
    await setViewport({ width: 1280, height: 800 });
  });

  async function mount(): Promise<DeliveryReportView> {
    return fixture<DeliveryReportView>(
      html`<delivery-report-view reportId="run-1"></delivery-report-view>`
    );
  }

  async function ready(): Promise<ShadowRoot> {
    const root = (await mount()).shadowRoot!;
    await waitUntil(
      () =>
        rows(root)?.textContent?.includes('Visible work') &&
        root.querySelector('.record-facts')?.textContent?.includes('Report run')
    );
    return root;
  }

  async function download(root: ShadowRoot, json = false): Promise<void> {
    button(
      root,
      json ? 'Download reviewer assessment' : 'Download report'
    ).click();
    await waitUntil(() => root.querySelector('dialog[open]'));
    button(root, json ? 'Download JSON' : 'Download CSV').click();
  }

  const trigger = '/api/v1/flows/flow-1/trigger';
  const actions = week + '/actions';

  async function editable(
    native: boolean,
    reopen = false
  ): Promise<ShadowRoot> {
    localStorage.setItem('accessToken', memberToken(1));
    permissions = [
      'view_flows',
      'view_cost',
      'view_projects',
      'execute_flows',
      'edit_issues',
      'create_issues',
    ];
    frame(native, permissions);
    await getUserProfile();
    data.actions = { dismiss: true, open_issue: true, reopen: true };
    data.sections.follow_ups = 1;
    if (native) {
      const anchor = reopen ? 'reopen-requests' : 'follow-ups';
      if (reopen) data.sections.reopen_requests = 1;
      history.replaceState({}, '', '/console/reports/delivery/run-1#' + anchor);
      return ready();
    }
    const root = (await mount()).shadowRoot!;
    await waitUntil(() =>
      root.querySelector('[data-testid=action-open-issue]')
    );
    return root;
  }

  async function draftReason(
    root: ShadowRoot,
    native: boolean
  ): Promise<HTMLInputElement | HTMLTextAreaElement> {
    if (native) {
      rows(root)!.querySelector<HTMLButtonElement>('td.action button')!.click();
      await waitUntil(() => content(root).includes('Dismiss'));
      button(rows(root)!, 'Dismiss').click();
    } else {
      root
        .querySelector<HTMLElement>(
          '[data-testid=follow-up] [data-testid=action-dismiss]'
        )!
        .click();
    }
    const field = native ? 'dialog[open] textarea' : '.dismiss-form input';
    await waitUntil(() => root.querySelector(field));
    const input = root.querySelector<HTMLInputElement | HTMLTextAreaElement>(
      field
    )!;
    input.value = 'Already covered';
    input.dispatchEvent(new Event('input'));
    input.focus();
    input.setSelectionRange(2, 6);
    await (root.host as LitElement).updateComplete;
    return input;
  }

  async function startChange(
    root: ShadowRoot,
    native: boolean,
    kind: string
  ): Promise<void> {
    if (kind === 'dismiss') {
      await draftReason(root, native);
      if (native) {
        button(root, 'Review change').click();
        await waitUntil(() =>
          root.querySelector('dialog footer')?.textContent?.includes('Dismiss')
        );
        button(root, 'Dismiss').click();
      } else {
        root.querySelector('form')!.requestSubmit();
      }
    } else if (kind === 'rerun') {
      if (native) {
        button(root, 'Run again').click();
        await waitUntil(() => root.querySelector('dialog[open]'));
        root.querySelector<HTMLElement>('dialog footer sl-button')!.click();
      } else root.querySelector<HTMLElement>('[data-testid=rerun]')!.click();
    } else if (native) {
      const label = kind === 'open_issue' ? 'Open issue' : 'Reopen issue';
      rows(root)!.querySelector<HTMLButtonElement>('td.action button')!.click();
      await waitUntil(() => content(root).includes(label));
      button(rows(root)!, label).click();
      await waitUntil(() => root.querySelector('dialog[open] textarea'));
      const text = root.querySelector('textarea')!;
      text.value = 'Measured again';
      text.dispatchEvent(new Event('input'));
      button(root, 'Review change').click();
      await waitUntil(() =>
        root.querySelector('dialog footer')?.textContent?.includes(label)
      );
      button(root, label).click();
    } else {
      button(root, kind === 'open_issue' ? 'Open issue' : 'Reopen').click();
    }
    await waitUntil(() => calls.some((p) => p === actions || p === trigger));
  }

  async function checkRunLocked(
    root: ShadowRoot,
    native: boolean
  ): Promise<void> {
    if (native) {
      button(root, 'Done').click();
      await waitUntil(() => !root.querySelector('dialog'));
      expect(content(root)).not.to.include('Run again');
    } else {
      const button = root.querySelector<HTMLElement>('[data-testid=rerun]')!;
      expect(button.hasAttribute('disabled')).to.equal(true);
      button.dispatchEvent(new Event('click'));
    }
    expect(calls.filter((p) => p === trigger)).to.have.length(1);
  }

  it('ignores only Lit marker comments when checking run replies', () => {
    const root = document.createElement('div').attachShadow({ mode: 'open' });
    const marker = '<!--?lit$412345678$-->';
    root.innerHTML = marker + marker;
    expect(htmlWithoutLitMarkers(root)).not.to.match(runReplyPattern);

    for (const disclosure of [
      '<span hidden>$4.12</span>',
      '<span title="$4"></span>',
      '<a href="/protected-run"></a>',
      '<a href="/foreign-run"></a>',
      'Report run started',
      '<!--cost $4.12-->',
      '<!--note ?lit$412345678$-->',
      '<span data-note="<!--?lit$412345678$-->"></span>',
    ]) {
      root.innerHTML = marker + disclosure + marker;
      expect(htmlWithoutLitMarkers(root), disclosure).to.match(runReplyPattern);
    }
  });

  for (const native of [false, true]) {
    const mode = native ? 'New' : 'Classic';
    const report = native ? week + '/summary' : week;

    it(
      mode + ' keeps the focused draft through a 503 and retries access only',
      async () => {
        const root = await editable(native);
        const input = await draftReason(root, native);
        const count = calls.length;
        block = async (path) =>
          path === profile ? Response.json({}, { status: 503 }) : undefined;
        renewMember(memberToken(2));
        await waitUntil(() => content(root).includes('Retry access'));
        expect(input.isConnected).to.equal(true);
        expect(root.activeElement === input).to.equal(true);
        expect([
          input.value,
          input.selectionStart,
          input.selectionEnd,
        ]).to.deep.equal(['Already covered', 2, 6]);
        expect(content(root)).not.to.match(/\$|8\.75|reviewer assessment/);
        if (native) {
          expect(
            button(root, 'Review change').hasAttribute('disabled')
          ).to.equal(true);
          button(root, 'Review change').click();
        } else root.querySelector('form')!.requestSubmit();
        await (root.host as LitElement).updateComplete;
        expect(calls.slice(count)).to.deep.equal([profile]);
        block = async () => undefined;
        button(root, 'Retry access').click();
        await waitUntil(() => content(root).includes('$4.12'));
        expect(input.isConnected).to.equal(true);
        expect(input.value).to.equal('Already covered');
        if (native)
          expect(
            button(root, 'Review change').hasAttribute('disabled')
          ).to.equal(false);
        expect(calls.slice(count)).to.deep.equal([profile, profile]);
      }
    );

    it(
      mode + ' retires the execution link on withdrawal even after regrant',
      async () => {
        const root = await editable(native);
        block = async (path) =>
          path === trigger ? Response.json({ id: 'temporary-run' }) : undefined;
        await startChange(root, native, 'rerun');
        await waitUntil(() => root.querySelector('a[href$="temporary-run"]'));
        const original = permissions;
        permissions = ['view_flows'];
        renewMember(memberToken(2));
        await getUserProfile();
        permissions = original;
        renewMember(memberToken(3));
        await getUserProfile();
        await (root.host as LitElement).updateComplete;
        expect(!!root.querySelector('a[href$="temporary-run"]')).to.equal(
          false
        );
        await checkRunLocked(root, native);
      }
    );

    it(
      mode +
        ' keeps the confirmed dismissal locked until the fresh report is available',
      async () => {
        const root = await editable(native);
        const pending = deferred();
        const before = calls.length;
        const decision = { kind: 'dismiss', status: 'dismissed' } as const;
        block = async (path) => {
          if (path === actions)
            return Response.json({ key: 'follow_up:0', decision });
          if (path === report) {
            await pending.wait;
            return Response.json({}, { status: 503 });
          }
          return undefined;
        };
        await startChange(root, native, 'dismiss');
        await waitUntil(() => calls.slice(before).includes(report));
        renewMember(memberToken(2));
        await getUserProfile();
        pending.release();
        await waitUntil(() => content(root).includes('Retry report'));
        expect(content(root)).to.include('Dismissed');
        if (native) {
          button(root, 'Done').click();
          await waitUntil(() => !root.querySelector('dialog'));
        }
        data.report.proposal_actions = { 'follow_up:0': decision };
        block = async () => undefined;
        button(root, 'Retry report').click();
        await waitUntil(
          () =>
            !content(root).includes('Retry report') &&
            content(root).includes('Dismissed')
        );
        expect(calls.slice(before)).to.deep.equal([
          actions,
          report,
          profile,
          report,
        ]);
      }
    );

    it(
      mode +
        ' preserves the open issue lock after regrant and an inconclusive read',
      async () => {
        const root = await editable(native);
        const post = deferred();
        const grants = permissions;
        block = async (path) => {
          if (path !== actions) return undefined;
          await post.wait;
          return Response.json({
            key: 'follow_up:0',
            decision: {
              kind: 'open_issue',
              status: 'applied',
              issue_url: 'https://example.com/hidden',
            },
          });
        };
        await startChange(root, native, 'open_issue');
        permissions = ['view_flows'];
        renewMember(memberToken(2));
        await getUserProfile();
        post.release();
        await waitUntil(() => content(root).includes('permissions changed'));
        permissions = grants;
        renewMember(memberToken(3));
        await getUserProfile();
        await (root.host as LitElement).updateComplete;
        if (native) {
          button(root, 'Done').click();
          await waitUntil(() => !root.querySelector('dialog'));
          expect(content(root)).not.to.include('Open issue');
        } else {
          const open = root.querySelector<HTMLElement>(
            '[data-testid=action-open-issue]'
          );
          expect(!open || open.hasAttribute('disabled')).to.equal(true);
          open?.dispatchEvent(new Event('click'));
        }
        expect(root.innerHTML).not.to.include('example.com/hidden');
        expect(calls.filter((p) => p === actions)).to.have.length(1);
      }
    );

    it(
      mode +
        ' shows a verified run only after recovery and keeps other projects available',
      async () => {
        data.rerun_projects = ['example/app', 'example/docs'];
        const root = await editable(native);
        const before = calls.length;
        block = async (path) => {
          if (path === trigger) return Response.json({ id: 'checked-run' });
          if (path === report) return Response.json({}, { status: 503 });
          return undefined;
        };
        await startChange(root, native, 'rerun');
        await waitUntil(() => content(root).includes('Retry report'));
        expect(!!root.querySelector('a[href$="checked-run"]')).to.equal(false);
        if (native) {
          button(root, 'Done').click();
          await waitUntil(() => !root.querySelector('dialog'));
        }
        block = async () => undefined;
        button(root, 'Retry report').click();
        await waitUntil(() => root.querySelector('a[href$="checked-run"]'));
        if (native) {
          button(root, 'Run again').click();
          await waitUntil(() => root.querySelector('dialog select'));
          expect(
            [...root.querySelectorAll('dialog option')].map(
              (o) => o.textContent
            )
          ).to.deep.equal(['example/docs']);
        } else {
          const run = root.querySelector('[data-testid=rerun]')!;
          expect(run.hasAttribute('disabled')).to.equal(true);
          const select = root.querySelector('sl-select')!;
          select.value = 'example/docs';
          select.dispatchEvent(new CustomEvent('sl-change'));
          await (root.host as LitElement).updateComplete;
          expect(run.hasAttribute('disabled')).to.equal(false);
        }
        expect(calls.slice(before).filter((p) => p !== policy)).to.deep.equal([
          trigger,
          report,
          report,
        ]);
      }
    );

    for (const kind of ['dismiss', 'rerun', 'open_issue', 'reopen'] as const) {
      it(mode + ' reconciles one ' + kind + ' across renewal', async () => {
        const root = await editable(native, kind === 'reopen');
        const post = deferred();
        const check = deferred();
        const key =
          kind === 'reopen'
            ? 'reopen:' + (native ? item.ref : 'example/app#7')
            : 'follow_up:0';
        const before = calls.length;
        block = async (path) => {
          if (path === profile) await check.wait;
          if (path === actions || path === trigger) {
            await post.wait;
            if (kind === 'rerun') return Response.json({ id: 'new-run' });
            const decision = {
              kind,
              status: kind === 'dismiss' ? 'dismissed' : 'applied',
            } as const;
            data.report.proposal_actions = { [key]: decision };
            return Response.json({ key, decision });
          }
          return undefined;
        };
        await startChange(root, native, kind);
        renewMember(memberToken(2));
        await waitUntil(() => calls.slice(before).includes(profile));
        if (kind === 'rerun' || kind === 'open_issue') {
          post.release();
          await new Promise((resolve) => setTimeout(resolve, 20));
          expect(calls.slice(before)).not.to.include(report);
          expect(!!root.querySelector('a[href$="new-run"]')).to.equal(false);
          check.release();
        } else {
          check.release();
          await getUserProfile();
          post.release();
        }
        await waitUntil(
          () => calls.slice(before).includes(report),
          'Missing report refresh',
          { timeout: 800 }
        );
        await waitUntil(() =>
          kind === 'rerun'
            ? root.querySelector('a[href$="new-run"]')
            : content(root).includes(
                kind === 'dismiss'
                  ? 'Dismissed'
                  : kind === 'reopen'
                    ? 'Reopened'
                    : 'Issue opened'
              )
        );
        expect(!!root.querySelector('form, textarea')).to.equal(false);
        expect(
          calls
            .slice(before)
            .filter((p) => [report, actions, trigger].includes(p))
        ).to.deep.equal([kind === 'rerun' ? trigger : actions, report]);
      });
    }

    it(
      mode +
        ' holds an uncertain write across a network failure and retries only the GET',
      async () => {
        const root = await editable(native);
        const post = deferred();
        const before = calls.length;
        block = async (path) => {
          if (path === profile) throw new TypeError('Offline');
          if (path === actions) {
            await post.wait;
            return Response.json({ detail: 'Private reply' }, { status: 503 });
          }
          if (path === report) return Response.json({}, { status: 503 });
          return undefined;
        };
        await startChange(root, native, 'dismiss');
        renewMember(memberToken(2));
        await waitUntil(() => content(root).includes('Retry access'));
        post.release();
        if (!native) root.querySelector('form')!.requestSubmit();
        await (root.host as LitElement).updateComplete;
        expect(calls.slice(before)).to.deep.equal([actions, profile]);
        expect(content(root)).not.to.match(/\$|Private reply/);
        block = async (path) =>
          path === report ? Response.json({}, { status: 503 }) : undefined;
        button(root, 'Retry access').click();
        await waitUntil(() => content(root).includes('Retry report'));
        expect(content(root)).not.to.match(/\$|Private reply/);
        expect(content(root)).to.include('Could not confirm');
        if (native) {
          expect(root.querySelector('dialog footer')?.textContent).to.include(
            'Done'
          );
          button(root, 'Done').click();
          await waitUntil(() => !root.querySelector('dialog'));
        } else {
          expect(
            root
              .querySelector('[data-testid=action-open-issue]')
              ?.hasAttribute('disabled')
          ).to.equal(true);
        }
        data.report.proposal_actions = {
          'follow_up:0': { kind: 'dismiss', status: 'dismissed' },
        };
        data.cost_withheld = true;
        block = async () => undefined;
        const retry = button(root, 'Retry report');
        retry.click();
        retry.click();
        await waitUntil(() => content(root).includes('Dismissed'));
        expect(content(root)).not.to.match(/Could not confirm|Retry report|\$/);
        expect(calls.slice(before)).to.deep.equal([
          actions,
          profile,
          profile,
          report,
          report,
        ]);
      }
    );

    it(
      mode + ' keeps an uncertain run locked after a successful read',
      async () => {
        const root = await editable(native);
        const count = calls.length;
        block = async (path) => {
          if (path === trigger) throw new TypeError('Offline');
          return undefined;
        };
        await startChange(root, native, 'rerun');
        await waitUntil(() =>
          content(root).includes('Could not confirm the run')
        );
        expect(!!root.querySelector('a[href$="new-run"]')).to.equal(false);
        await checkRunLocked(root, native);
        expect(calls.slice(count).filter((p) => p !== policy)).to.deep.equal([
          trigger,
          report,
        ]);
      }
    );

    it(mode + ' discards a completed run on membership change', async () => {
      const root = await editable(native);
      const post = deferred();
      block = async (path) => {
        if (path !== trigger) return undefined;
        await post.wait;
        return Response.json({ id: 'foreign-run' });
      };
      await startChange(root, native, 'rerun');
      const count = calls.length;
      renewMember(memberToken(2, 'other'));
      post.release();
      await waitUntil(() =>
        native
          ? content(root).includes('An admin')
          : root.querySelector('permission-denied')
      );
      expect(htmlWithoutLitMarkers(root)).not.to.match(runReplyPattern);
      expect(calls.slice(count)).to.deep.equal([]);
    });

    it(mode + ' checks a reduced role before showing a run reply', async () => {
      const root = await editable(native);
      const post = deferred();
      block = async (path) => {
        if (path !== trigger) return undefined;
        await post.wait;
        return Response.json({ id: 'protected-run' });
      };
      await startChange(root, native, 'rerun');
      const before = calls.length;
      permissions = ['view_flows'];
      renewMember(memberToken(2));
      await getUserProfile();
      post.release();
      await waitUntil(() => calls.slice(before).includes(report));
      await waitUntil(() => content(root).includes('permissions changed'));
      expect(htmlWithoutLitMarkers(root)).not.to.match(runReplyPattern);
      expect(calls.slice(before)).to.deep.equal([profile, report]);
      permissions = ['view_flows', 'execute_flows'];
      renewMember(memberToken(3));
      await getUserProfile();
      await (root.host as LitElement).updateComplete;
      await checkRunLocked(root, native);
    });

    it(
      mode + ' never retries a refused trigger or exposes its body',
      async () => {
        const root = await editable(native);
        const before = calls.length;
        block = async (path) =>
          path === trigger
            ? Response.json({ detail: 'Private reply' }, { status: 401 })
            : undefined;
        await startChange(root, native, 'rerun');
        await waitUntil(() => content(root).includes('server refused'));
        expect(content(root)).not.to.include('Private reply');
        expect(calls.slice(before).filter((p) => p !== policy)).to.deep.equal([
          trigger,
          report,
        ]);
      }
    );

    it(mode + ' drops a late response after removal', async () => {
      const root = await editable(native);
      const post = deferred();
      block = async (path) => {
        if (path !== actions) return undefined;
        await post.wait;
        return Response.json({
          key: 'follow_up:0',
          decision: { kind: 'dismiss', status: 'dismissed' },
        });
      };
      await startChange(root, native, 'dismiss');
      const count = calls.length;
      root.host.remove();
      post.release();
      await new Promise((resolve) => setTimeout(resolve, 25));
      expect(calls.slice(count)).to.deep.equal([]);
    });

    it(
      mode + ' keeps the run private after a loss and regrant before its reply',
      async () => {
        const root = await editable(native);
        const post = deferred();
        block = async (path) => {
          if (path !== trigger) return undefined;
          await post.wait;
          return Response.json({ id: 'hidden-run' });
        };
        await startChange(root, native, 'rerun');
        const grants = permissions;
        permissions = ['view_flows'];
        renewMember(memberToken(2));
        await getUserProfile();
        permissions = grants;
        renewMember(memberToken(3));
        await getUserProfile();
        post.release();
        await waitUntil(() => content(root).includes('permissions changed'));
        expect(root.innerHTML).not.to.match(/hidden-run|Report run started/);
        await checkRunLocked(root, native);
      }
    );

    it(
      mode + ' keeps late work private through a temporary profile failure',
      async () => {
        localStorage.setItem('accessToken', memberToken(1));
        frame(native);
        await getUserProfile();
        const pending = deferred();
        block = async (path) => {
          if (path === profile) return Response.json({}, { status: 503 });
          if (path === report || path === work) await pending.wait;
          return undefined;
        };
        const root = (await mount()).shadowRoot!;
        await waitUntil(() => calls.includes(report));
        renewMember(memberToken(2));
        await waitUntil(() => content(root).includes('Retry access'));
        pending.release();
        await new Promise((resolve) => setTimeout(resolve, 25));
        expect(content(root)).not.to.match(/\$|Visible work|example\/app/);
        block = async () => undefined;
        await getUserProfile();
        await waitUntil(() =>
          content(root).includes(
            native ? 'Visible work' : 'Add the export button'
          )
        );
        expect(calls.filter((p) => p === report)).to.have.length(1);
      }
    );
  }

  it('resumes one Classic list read after an initial profile outage', async () => {
    block = async (path) =>
      path === profile ? Response.json({}, { status: 503 }) : undefined;
    const root = (
      await fixture(html`<delivery-reports-view></delivery-reports-view>`)
    ).shadowRoot!;
    await waitUntil(() => content(root).includes('Retry access'));
    expect(calls).to.deep.equal([profile]);
    block = async () => undefined;
    button(root, 'Retry access').click();
    await waitUntil(() => content(root).includes('$4.12'));
    expect(calls).to.deep.equal([profile, profile, base]);
  });

  it('does not refresh the replacement Classic route for a late action', async () => {
    const root = await editable(false);
    const post = deferred();
    block = async (path) => {
      if (path === actions) {
        await post.wait;
        return Response.json({ detail: 'Old refusal' }, { status: 409 });
      }
      if (path === base + '/run-2')
        return Response.json(detail({ id: 'run-2' }));
      return undefined;
    };
    await startChange(root, false, 'open_issue');
    const page = root.host as DeliveryReportView;
    page.onBeforeEnter({ params: { reportId: 'run-2' } });
    page.onAfterEnter();
    await waitUntil(() => calls.includes(base + '/run-2'));
    post.release();
    await new Promise((resolve) => setTimeout(resolve, 25));
    expect(content(root)).not.to.include('Old refusal');
    expect(calls.filter((p) => p === base + '/run-2')).to.have.length(1);
  });

  it('refuses another native submit after a stale response', async () => {
    const root = await editable(true);
    block = async (path) => {
      if (path !== actions) return undefined;
      return Response.json(
        { detail: { code: 'stale', message: 'Review the issue again.' } },
        { status: 409 }
      );
    };
    await startChange(root, true, 'dismiss');
    await waitUntil(() =>
      root.querySelector('dialog footer')?.textContent?.includes('Done')
    );
    expect(content(root)).to.include('Review the issue again.');
    expect(calls.filter((p) => p === actions)).to.have.length(1);
  });

  for (const grant of [null, ['view_flows'], undefined]) {
    it(
      'requires a resolved Classic fallback profile with permissions ' +
        String(grant),
      async () => {
        permissions = grant;
        const list = (
          await fixture(html`<delivery-reports-view></delivery-reports-view>`)
        ).shadowRoot!;
        const root = (await mount()).shadowRoot!;
        for (const view of [list, root]) {
          if (grant === undefined) {
            await waitUntil(() => view.querySelector('permission-denied'));
            expect(calls).to.deep.equal([profile]);
          } else {
            await waitUntil(() =>
              view.textContent?.includes(
                grant === null ? '$4.12 est.' : 'Withheld'
              )
            );
            if (grant)
              expect(view.textContent).not.to.match(
                /\$|8\.75|reviewer assessment/
              );
          }
        }
      }
    );
  }

  it('discards an old profile after the no-shell identity expires', async () => {
    const pending = deferred();
    block = async (path) => {
      if (path === profile) await pending.wait;
      return undefined;
    };
    const root = (await mount()).shadowRoot!;
    await waitUntil(() => calls.includes(profile));
    invalidateApiCaches();
    pending.release();
    await waitUntil(() => root.querySelector('permission-denied'));
    expect(calls).to.deep.equal([profile]);
  });

  it('discards a late Classic price after a newer refusal, then permits a fresh read', async () => {
    frame(false);
    const pending = deferred();
    const previous = summary();
    block = async (path) => {
      if (path === week && calls.filter((p) => p === week).length === 1) {
        await pending.wait;
        return Response.json(previous);
      }
      return undefined;
    };
    const host = await mount();
    await waitUntil(() => calls.includes(week));
    data.cost_withheld = true;
    const latest = host.load();
    await waitUntil(() => calls.filter((p) => p === week).length === 2);
    await latest;
    pending.release();
    await waitUntil(() => host.shadowRoot!.textContent?.includes('Withheld'));
    expect(host.shadowRoot!.textContent).not.to.contain('$');
    data.cost_withheld = false;
    await host.load();
    expect(host.shadowRoot!.textContent).to.contain('$4.12 est.');
    status = 403;
    await host.load();
    expect(host.shadowRoot!.querySelector('permission-denied')).to.exist;
    expect(host.shadowRoot!.textContent).not.to.contain('$');
  });

  for (const enabled of [false, true]) {
    it(
      'abandons pending report answers on identity change, new frame ' +
        enabled,
      async () => {
        frame(enabled);
        const pending = deferred();
        block = async (path) => {
          if (path !== profile) await pending.wait;
          return undefined;
        };
        const root = (await mount()).shadowRoot!;
        const list = (
          await fixture(html`<delivery-reports-view></delivery-reports-view>`)
        ).shadowRoot!;
        await waitUntil(() => calls.includes(enabled ? base + '/page' : base));
        frame(enabled);
        pending.release();
        await waitUntil(() =>
          enabled
            ? root.textContent?.includes('An admin')
            : root.querySelector('permission-denied')
        );
        for (const view of [root, list])
          expect(content(view)).not.to.match(
            /\$|Visible work|example\/app|Download report/
          );
      }
    );

    it(
      'cancels the reviewer file on identity change, new frame ' + enabled,
      async () => {
        frame(enabled);
        const pending = deferred();
        block = async (path) => {
          if (path === assessment) await pending.wait;
          return undefined;
        };
        const root = enabled ? await ready() : (await mount()).shadowRoot!;
        if (enabled) await download(root, true);
        else {
          await waitUntil(() =>
            root.querySelector('[data-testid=reviewer-week]')
          );
          root
            .querySelector<HTMLElement>('[data-testid=reviewer-week]')!
            .click();
        }
        await waitUntil(() => calls.includes(assessment));
        frame(enabled);
        pending.release();
        await new Promise((resolve) => setTimeout(resolve, 30));
        expect(blob.called).to.equal(false);
      }
    );
  }

  for (const reason of ['work', 'summary', 'profile', 'legacy'] as const) {
    it(
      'drops stale prices, spend anchor and policy read on ' + reason,
      async () => {
        history.replaceState({}, '', '/console/reports/delivery/run-1#spend');
        frame(
          true,
          reason === 'profile'
            ? ['view_flows', 'execute_flows', 'view_projects']
            : null
        );
        veto = reason === 'work';
        if (reason === 'summary') data.cost_withheld = true;
        if (reason === 'legacy') {
          delete data.cost_withheld;
          delete data.cost_usd;
        }
        const root = await ready();
        expect(root.textContent).to.contain(
          reason === 'legacy' ? 'Unavailable' : 'Withheld'
        );
        expect(content(root)).not.to.match(
          /\$|8\.75|Unpriced|est. · Partial|USD est|tokens|reviewer assessment|Spend this week/
        );
        expect(root.querySelector('nav')?.textContent).not.to.contain('Cost');
        expect(content(root)).to.contain('invoice usd');
        expect(content(root)).to.contain('label');
        button(root, 'Run again').click();
        await waitUntil(() => root.querySelector('dialog[open]'));
        expect(content(root)).not.to.match(/Last estimate|Limit/);
        expect(calls).not.to.include(policy);
      }
    );
  }

  it('retains the native list and week across a verified same-cache renewal', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    permissions = ['view_flows', 'view_cost', 'view_projects'];
    const session = frame(true, permissions);
    await getUserProfile();
    const root = await ready();
    const list = (
      await fixture(html`<delivery-reports-view></delivery-reports-view>`)
    ).shadowRoot!;
    await waitUntil(() => content(list).includes('$4.12'));
    const search = list.querySelector<HTMLInputElement>('input[type=search]')!;
    search.focus();
    button(root, 'Download report').click();
    await waitUntil(() => root.querySelector('dialog[open]'));
    const dialog = root.querySelector('dialog');
    const before = calls.length;
    const pending = deferred();
    block = async (path) => {
      if (path === profile) await pending.wait;
      return undefined;
    };
    renewMember(memberToken(2));
    const checking = getUserProfile();
    await waitUntil(() => calls.length > before);
    for (const view of [list, root])
      expect(content(view)).not.to.match(/\$|8\.75|USD est/);
    pending.release();
    await checking;
    setConsoleSession({ ...session, permissions: [...permissions] });
    for (const view of [list, root]) (view.host as LitElement).requestUpdate();
    await waitUntil(() =>
      [list, root].every((view) => content(view).includes('$4.12'))
    );
    expect(root.querySelector('dialog[open]') === dialog).to.equal(true);
    expect(list.querySelector('input[type=search]') === search).to.equal(true);
    expect(calls.slice(before)).to.deep.equal([profile]);
    expect(blob.called).to.equal(false);
  });

  for (const change of [
    'cost',
    'missing',
    'null',
    'principal',
    'flow',
  ] as const) {
    it(
      'withdraws native amounts on a profile change before frame replacement: ' +
        change,
      async () => {
        localStorage.setItem('accessToken', memberToken(1));
        permissions = ['view_flows', 'view_cost', 'view_projects'];
        frame(true, permissions);
        await getUserProfile();
        const root = await ready();
        const list = (
          await fixture(html`<delivery-reports-view></delivery-reports-view>`)
        ).shadowRoot!;
        await waitUntil(() => content(list).includes('$4.12'));
        const before = calls.length;
        if (change === 'principal') {
          block = async (path) =>
            path === profile
              ? Response.json({
                  id: 'member',
                  account_id: 'account',
                  person_id: 'other',
                  permissions,
                })
              : undefined;
        } else {
          const grants = {
            cost: ['view_flows'],
            flow: ['view_cost'],
            missing: undefined,
            null: null,
          };
          permissions = grants[change];
        }
        invalidateUserProfileCache();
        await getUserProfile();
        await Promise.all(
          [root, list].map((view) => (view.host as LitElement).updateComplete)
        );
        for (const view of [root, list]) {
          expect(content(view)).not.to.match(
            /\$|8\.75|reviewer assessment|USD est/
          );
          expect(content(view)).to.include(
            change === 'cost' ? 'Withheld' : 'An admin'
          );
        }
        expect(calls.slice(before)).to.deep.equal([profile]);
      }
    );
  }

  it('keeps a native OSS grant on explicit null but retires an omitted decision', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const session = frame();
    await getUserProfile();
    const root = await ready();
    renewMember(memberToken(2));
    await getUserProfile();
    setConsoleSession({ ...session });
    const host = root.host as LitElement;
    host.requestUpdate();
    await host.updateComplete;
    expect(content(root)).to.include('$4.12');
    permissions = undefined;
    renewMember(memberToken(3));
    await getUserProfile();
    await host.updateComplete;
    expect(content(root)).to.include('An admin');
    expect(content(root)).not.to.match(/\$|Visible work|reviewer assessment/);
    expect(calls.filter((path) => path === work)).to.have.length(1);
  });

  it('preserves a native Dismiss draft and focus until the reader changes', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    permissions = ['view_flows', 'edit_issues', 'view_cost'];
    const session = frame(true, permissions);
    await getUserProfile();
    data.actions.dismiss = true;
    data.sections.follow_ups = 1;
    history.replaceState({}, '', '/console/reports/delivery/run-1#follow-ups');
    const root = await ready();
    rows(root)!.querySelector<HTMLButtonElement>('td.action button')!.click();
    await waitUntil(() => content(root).includes('Dismiss'));
    button(rows(root)!, 'Dismiss').click();
    await waitUntil(() => root.querySelector('dialog[open] textarea'));
    const draft = root.querySelector<HTMLTextAreaElement>('textarea')!;
    draft.value = 'Keep this draft';
    draft.dispatchEvent(new Event('input'));
    draft.focus();
    draft.setSelectionRange(2, 6);
    const before = calls.length;
    renewMember(memberToken(2));
    await getUserProfile();
    setConsoleSession({ ...session, permissions: [...permissions] });
    const host = root.host as LitElement;
    host.requestUpdate();
    await host.updateComplete;
    expect(root.activeElement === draft).to.equal(true);
    expect([
      draft.value,
      draft.selectionStart,
      draft.selectionEnd,
    ]).to.deep.equal(['Keep this draft', 2, 6]);
    expect(calls.slice(before)).to.deep.equal([profile]);
    renewMember(memberToken(3, 'member', 'other'));
    await host.updateComplete;
    expect(root.querySelector('textarea')).to.equal(null);
    expect(content(root)).not.to.match(/Keep this draft|Visible work|\$/);
    expect(calls.slice(before)).to.deep.equal([profile]);
  });

  it('suppresses a delayed native page and summary across loss and regrant', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    permissions = null;
    const session = frame(true);
    await getUserProfile();
    const held = deferred();
    block = async (path) => {
      if ([work, week + '/summary', base + '/page'].includes(path))
        await held.wait;
      return undefined;
    };
    const root = (await mount()).shadowRoot!;
    const list = (
      await fixture(html`<delivery-reports-view></delivery-reports-view>`)
    ).shadowRoot!;
    await waitUntil(() =>
      [work, week + '/summary', base + '/page'].every((path) =>
        calls.includes(path)
      )
    );
    for (const [version, grants] of [
      [2, null],
      [3, ['view_flows']],
      [4, ['view_cost', 'view_flows']],
    ] as const) {
      permissions = grants ? [...grants] : null;
      renewMember(memberToken(version));
      await getUserProfile();
    }
    held.release();
    await waitUntil(
      () =>
        content(root).includes('Visible work') &&
        content(list).includes('Withheld')
    );
    for (const view of [list, root]) {
      expect(content(view)).to.include('Withheld');
      expect(content(view)).not.to.match(
        /\$|8\.75|USD est|tokens|reviewer assessment/
      );
    }
    expect(calls.filter((path) => path === work)).to.have.length(1);
    expect(session.cache.disposed).to.equal(false);
  });

  for (const kind of ['CSV', 'reviewer']) {
    it('cancels a native ' + kind + ' read spanning renewal', async () => {
      localStorage.setItem('accessToken', memberToken(1));
      frame();
      await getUserProfile();
      const root = await ready();
      const pending = deferred();
      const path = kind === 'CSV' ? work : assessment;
      block = async (input) => {
        if (input === path) await pending.wait;
        return undefined;
      };
      const count = calls.length;
      await download(root, kind === 'reviewer');
      await waitUntil(() => calls.slice(count).includes(path));
      renewMember(memberToken(2));
      await getUserProfile();
      pending.release();
      await waitUntil(() => blob.called || root.querySelector('[role=alert]'));
      expect(blob.called).to.equal(false);
      expect(calls.slice(count)).to.deep.equal([path, profile]);
    });
  }

  it('does not replay a refused native export read', async () => {
    frame();
    const root = await ready();
    const before = calls.length;
    block = async (path) =>
      path === work ? Response.json({}, { status: 401 }) : undefined;
    await download(root);
    await waitUntil(() => content(root).includes('An admin'));
    expect(calls.slice(before)).to.deep.equal([work]);
    expect(blob.called).to.equal(false);
  });

  it('keeps partial zero, unpriced contributors and independently gated assessment', async () => {
    frame(true, ['view_cost', 'view_flows']);
    const root = await ready();
    expect(content(root)).to.contain('$0.00 est. · Partial');
    expect(content(root)).not.to.contain('Download reviewer assessment');
    rows(root)!.querySelector<HTMLButtonElement>('td.action button')!.click();
    await waitUntil(() => content(root).includes('Unpriced'));
    expect(content(root)).to.contain('1 retry');
    expect(content(root)).to.contain('8.75');
    button(root, 'Cost').click();
    await waitUntil(() => content(root).includes('120000 tokens'));
    expect(content(root)).to.contain('Limit $5.00');
    veto = true;
    button(root, 'Questions').click();
    await waitUntil(() => content(root).includes('Withheld'));
    button(root, 'Work').click();
    await waitUntil(() => content(root).includes('Withheld'));
    expect(content(root)).not.to.match(
      /8\.75|\$|USD est|Spend this week|120000/
    );
    veto = false;
    const search = root.querySelector<HTMLInputElement>('input[type=search]')!;
    search.value = 'Visible';
    search.dispatchEvent(new Event('input'));
    await waitUntil(() => content(root).includes('$4.12'));
    expect(content(root)).to.contain('est. · Partial');
  });

  it('keeps a page refusal visible beside a long repository at 820px', async () => {
    await setViewport({ width: 820, height: 900 });
    frame();
    data.projects = ['example/application-with-a-long-repository-name'];
    block = async (path) =>
      path === base + '/page'
        ? Response.json({
            items: [data],
            nextCursor: null,
            cost_withheld: true,
          })
        : undefined;
    const root = (
      await fixture(html`<delivery-reports-view></delivery-reports-view>`)
    ).shadowRoot!;
    await waitUntil(() => content(root).includes('Withheld'));
    const cell = rows(root)!.querySelector<HTMLElement>(
      'td.fact:nth-child(3)'
    )!;
    expect(cell.scrollWidth).to.be.at.most(cell.clientWidth + 1);
    expect(content(root)).not.to.contain('$');
    expect(root.querySelector('a[href="/console/spend"]')).not.to.exist;
  });

  for (const n of [1, 50]) {
    it(
      'keeps spend and counts legible on mixed 390px cards, total ' + n,
      async () => {
        await setViewport({ width: 390, height: 844 });
        frame();
        localStorage.setItem('preloop.delivery_reports.view_mode', 'cards');
        data.proposals = 1;
        data.shipped = 1;
        data.cost_withheld = true;
        data.cost_per_pr = 3.75;
        const items = [
          data,
          row('zero', { cost_usd: 0, cost_withheld: false }),
          row('unknown', { cost_usd: null, cost_withheld: false }),
          row('old', { cost_usd: null }),
        ];
        block = async (path) => {
          if (path === base + '/page')
            return Response.json({
              items:
                n === 1
                  ? [data]
                  : [
                      ...items,
                      ...Array.from({ length: 46 }, (_, i) => row(String(i))),
                    ],
              nextCursor: null,
            });
          if (path === base + '/count')
            return Response.json({ matched: n, total: n });
          return undefined;
        };
        const host = await fixture(
          html`<delivery-reports-view></delivery-reports-view>`
        );
        const root = host.shadowRoot!;
        await waitUntil(() => content(root).includes('Withheld'));
        expect(root.textContent).to.contain(
          n === 1 ? '1 result' : '50 results'
        );
        const first = rows(root)!.querySelector('article')!;
        expect(first.textContent?.replace(/\s+/g, ' ')).to.contain(
          '1 proposal'
        );
        expect(first.textContent).not.to.match(/3\.75|4\.12|1 proposals/);
        expect(host.scrollWidth).to.be.at.most(390);
        if (n > 1) {
          expect(content(root)).to.contain('$0.00 est.');
          expect(content(root)).to.contain('Unknown');
          expect(content(root)).to.contain('Unavailable');
          expect(rows(root)!.querySelectorAll('article').length).lessThan(50);
        } else
          expect(root.querySelector('a[href="/console/spend"]')).not.to.exist;
      }
    );
  }

  for (const allowed of [true, false]) {
    it(
      'exports only the reviewed columns with cost access ' + allowed,
      async () => {
        frame();
        data.cost_withheld = !allowed;
        const root = await ready();
        await download(root);
        await waitUntil(() => blob.calledOnce);
        const csv = await (blob.firstCall.args[0] as Blob).text();
        expect(csv).to.contain('Visible work');
        expect(csv.includes('USD est.')).to.equal(allowed);
        expect(csv.includes('Unpriced runs')).to.equal(allowed);
        expect(csv.includes(',"0","1"')).to.equal(allowed);
      }
    );
  }

  for (const loss of ['cost', 'report', 'identity', 'later page', 'summary']) {
    it('discards the entire pending CSV on loss of ' + loss, async () => {
      const session = frame(true, ['view_flows', 'view_cost']);
      data.sections.shipped = 51;
      const pending = deferred();
      block = async (path, url) => {
        if (path === work && url.searchParams.has('cursor')) {
          if (url.searchParams.get('cursor') === '50')
            return Response.json({
              items: [item],
              cost_withheld: loss === 'later page',
            });
          await pending.wait;
          return Response.json({
            items: Array.from({ length: 50 }, () => item),
            cost_withheld: false,
          });
        }
        return undefined;
      };
      const root = await ready();
      await download(root);
      await waitUntil(() => calls.filter((p) => p === work).length === 2);
      if (loss === 'identity') frame();
      if (loss === 'cost') session.permissions = ['view_flows'];
      if (loss === 'report') session.permissions = ['view_cost'];
      if (loss === 'summary') data.cost_withheld = true;
      pending.release();
      await waitUntil(() => root.querySelector('[role=alert]'));
      expect(blob.called).to.equal(false);
      expect(content(root)).not.to.match(/USD est|Unpriced runs|8\.75|\$/);
    });
  }
  for (const enabled of [false, true]) {
    it(
      'honors an assessment refusal despite stale reviewer data, new frame ' +
        enabled,
      async () => {
        frame(enabled);
        block = async (path) =>
          path === assessment
            ? Response.json({
                cost_withheld: true,
                current: { cost: { priced_usd: 9 } },
              })
            : undefined;
        const root = enabled ? await ready() : (await mount()).shadowRoot!;
        if (enabled) await download(root, true);
        else {
          await waitUntil(() =>
            root.querySelector('[data-testid=reviewer-week]')
          );
          root
            .querySelector<HTMLElement>('[data-testid=reviewer-week]')!
            .click();
        }
        await waitUntil(() => root.textContent?.includes('Withheld'));
        expect(content(root)).not.to.match(/8\.75|\$|Spend this week|USD est/);
        expect(blob.called).to.equal(false);
      }
    );
  }

  it('uses the pinned reviewer and checks an independent project grant', async () => {
    frame();
    const root = await ready();
    await download(root, true);
    await waitUntil(() => blob.calledOnce);
    expect(await (blob.firstCall.args[0] as Blob).text()).to.equal(
      '{"current":{"cost":{"priced_usd":2}}}'
    );
    expect(calls).to.include(assessment);
  });

  it('honors a late policy response only in the same readable week', async () => {
    frame();
    const pending = deferred();
    block = async (path) => {
      if (path === policy) await pending.wait;
      return undefined;
    };
    const root = await ready();
    button(root, 'Run again').click();
    await waitUntil(() => calls.includes(policy));
    veto = true;
    button(root, 'Questions').click();
    await waitUntil(() => content(root).includes('Withheld'));
    pending.release();
    await waitUntil(() => root.querySelector('dialog[open]'));
    expect(root.querySelector('dialog')!.textContent).not.to.match(
      /Last estimate|Limit|\$/
    );
  });

  it('rechecks report and cost access before painting cached summary and work', async () => {
    frame();
    const host = await mount();
    await waitUntil(() => content(host.shadowRoot!).includes('$4.12 est.'));
    host.remove();
    const pending = deferred();
    block = async (path) => {
      if (path === week + '/summary' || path === work) await pending.wait;
      return undefined;
    };
    data.cost_withheld = true;
    const root = (await mount()).shadowRoot!;
    await waitUntil(() => content(root).includes('Visible work'));
    expect(content(root)).not.to.match(
      /\$|8\.75|USD est|Spend this week|reviewer assessment/
    );
    pending.release();
    await waitUntil(() => content(root).includes('Withheld'));
    expect(content(root)).not.to.match(
      /\$|8\.75|USD est|Spend this week|reviewer assessment/
    );
  });

  it('retains a work refusal when the summary finishes after a tab change', async () => {
    frame();
    const pending = deferred();
    data.sections.open_questions = 1;
    block = async (path) => {
      if (path === week + '/summary') await pending.wait;
      return undefined;
    };
    veto = true;
    const root = (await mount()).shadowRoot!;
    await waitUntil(() => content(root).includes('Visible work'));
    veto = false;
    button(root, 'Questions').click();
    await waitUntil(() => calls.filter((path) => path === work).length === 2);
    pending.release();
    await waitUntil(() =>
      root.querySelector('.record-facts')?.textContent?.includes('Report run')
    );
    expect(content(root)).to.contain('Withheld');
    expect(content(root)).not.to.match(/\$|8\.75|Spend this week/);
    button(root, 'Work').click();
    await waitUntil(() => content(root).includes('$4.12 est.'));
  });

  it('checks both reads when clearing a refused search with no matches', async () => {
    frame();
    const root = await ready();
    const search = root.querySelector<HTMLInputElement>('input[type=search]')!;
    block = async (path) =>
      path === work
        ? Response.json({ items: [], nextCursor: null, cost_withheld: true })
        : undefined;
    search.value = 'absent';
    search.dispatchEvent(new Event('input'));
    await waitUntil(() => content(root).includes('No matches'));
    expect(content(root)).not.to.match(/\$|8\.75|Spend this week/);
    block = async () => undefined;
    data.cost_withheld = true;
    button(root, 'Clear filters').click();
    await waitUntil(() => content(root).includes('Visible work'));
    expect(content(root)).to.contain('Withheld');
    expect(content(root)).not.to.match(/\$|8\.75|Spend this week/);
    expect(calls.filter((path) => path === week + '/summary')).to.have.length(
      2
    );
  });

  it('keeps new work private while the old filter completes', async () => {
    frame();
    const pending = deferred();
    block = async (path) => {
      if (path === work && calls.filter((p) => p === work).length === 1) {
        await pending.wait;
        return Response.json({
          items: [{ ...item, title: 'Old quote', cost_usd: 9.25 }],
          cost_withheld: false,
          nextCursor: null,
        });
      }
      return undefined;
    };
    const root = (await mount()).shadowRoot!;
    await waitUntil(() => calls.includes(work));
    veto = true;
    button(root, 'Questions').click();
    await waitUntil(() => content(root).includes('Withheld'));
    pending.release();
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(content(root)).not.to.match(/Old quote|\$|8\.75|Spend this week/);
  });

  it('shows permitted unknown and zero without inferring an unpriced run', async () => {
    frame();
    data.cost_usd = null;
    data.report.spend = { cost_usd: 4.12 };
    const root = await ready();
    expect(content(root)).to.contain('Unknown');
    button(root, 'Cost').click();
    await waitUntil(() => content(root).includes('tokens'));
    expect(content(root)).not.to.match(/4\.12|could not price/);
    button(root, 'Run again').click();
    await waitUntil(() => root.querySelector('dialog[open]'));
    expect(root.querySelector('dialog')!.textContent).to.contain('Unknown');
    expect(root.querySelector('dialog')!.textContent).to.contain('Limit $5.00');
  });

  it('discards the export and old quotes if collection has since failed', async () => {
    frame();
    const root = await ready();
    data.status = 'FAILED';
    data.report.reason = 'Updated failure';
    await download(root);
    await waitUntil(
      () => content(root).includes('Updated failure') || blob.called
    );
    expect(blob.called).to.equal(false);
    expect(content(root)).not.to.match(/\$|8\.75|USD est|Spend this week/);
  });

  it('does not recover a cost-aware download from a failed report read', async () => {
    frame();
    const root = await ready();
    block = async (path, url) =>
      path === work && url.searchParams.has('cursor')
        ? Response.json({ detail: 'Report access changed.' }, { status: 403 })
        : undefined;
    await download(root);
    await waitUntil(() => content(root).includes('An admin'));
    expect(blob.called).to.equal(false);
    expect(content(root)).not.to.match(/Visible work|\$|Download report/);
  });
  it('keeps a legacy zero but never reads a price from a nested legacy omission', async () => {
    frame();
    delete data.cost_withheld;
    data.cost_usd = 0;
    block = async (path) =>
      path === work
        ? Response.json({
            items: [
              {
                ...item,
                cost_usd: undefined,
                unpriced: undefined,
                runs: [{ id: 'quote', status: 'FAILED', cost_usd: 9.25 }],
              },
            ],
            nextCursor: null,
          })
        : undefined;
    const root = await ready();
    expect(content(root)).to.contain('$0.00 est.');
    expect(content(root)).to.contain('Unavailable');
    rows(root)!.querySelector<HTMLButtonElement>('td.action button')!.click();
    await waitUntil(() => rows(root)!.querySelector('td.details'));
    expect(content(root)).not.to.contain('$9.25');
  });

  it('keeps a failed week and rerun available without an estimate', async () => {
    frame();
    data.status = 'FAILED';
    data.report.reason = 'Collection failed';
    const root = (await mount()).shadowRoot!;
    await waitUntil(() => content(root).includes('Collection failed'));
    expect(content(root)).not.to.match(
      /\$|8\.75|USD est|Spend this week|reviewer assessment/
    );
    button(root, 'Run again').click();
    await waitUntil(() => root.querySelector('dialog[open]'));
    expect(calls).not.to.include(policy);
  });

  it('does not request the page without underlying report access', async () => {
    frame(true, ['view_cost']);
    const root = (await mount()).shadowRoot!;
    const list = (
      await fixture(html`<delivery-reports-view></delivery-reports-view>`)
    ).shadowRoot!;
    for (const view of [root, list])
      expect(view.textContent).to.contain('An admin');
    expect(calls).to.deep.equal([]);
  });

  it('counts one Classic proposal and close at 390px', async () => {
    await setViewport({ width: 390, height: 844 });
    frame(false);
    data.proposals = 1;
    data.cost_withheld = true;
    const root = (
      await fixture(html`<delivery-reports-view></delivery-reports-view>`)
    ).shadowRoot!;
    await waitUntil(() => root.textContent?.includes('Withheld'));
    const text = root.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('1 report');
    expect(text).to.contain('1 proposal');
    expect(text).to.contain('1 unverified close');
    expect(text).not.to.match(/1 reports|1 proposals|1 unverified closes/);
  });
});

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
