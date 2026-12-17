import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';

import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../../console-session';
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
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname;
      if (!path.startsWith('/api/')) return new Response('', { status: 404 });
      calls.push(path);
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
        block = async () => {
          await pending.wait;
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
