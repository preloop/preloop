import { expect, fixture, html, oneEvent, waitUntil } from '@open-wc/testing';
import { render, type TemplateResult } from 'lit';
import sinon from 'sinon';

import { invalidateApiCaches } from './api';
import { denyConfirmation } from './actions/approval-actions';
import './components/activity-feed';
import { feedEventFromRealtime } from './components/activity-feed';
import './components/answer-form';
import type { AnswerForm } from './components/answer-form';
import './components/approval-code';
import './components/approval-request-content';
import type { HeldSegment } from './components/approval-request-content';
import './components/args-diff';
import './components/inbox-decision';
import {
  decidedText,
  decidedTitle,
  type ApprovalEvidence,
} from './components/inbox-decision';
import './components/json-tree';
import './components/map-node';
import './components/preloop-gateway-event';
import './components/question-answer-panel';
import './components/rule-call-preview';
import './components/session-approval-card';
import './components/session-case-blocks';
import './components/session-replay-panel';
import './components/session-tool-card';
import type { InboxRow } from './console-inbox-item';
import { unifiedWebSocketManager } from './services/unified-websocket-manager';
import type { ApprovalRequest, QuestionSchema } from './types';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from './utils/console-preferences';
import { activityFromRealtime } from './utils/fleet-map-activity';
import { toolLabel } from './utils/tool-label';
import './views/authed/approval-view';
import './views/authed/approvals-view';
import './views/authed/attention-view';
import './views/authed/audit-view';
import './views/authed/inbox-view';

/**
 * Every text of a call goes through one rule: a character that hides text or
 * turns it around is written out. An agent chooses all of these texts, so each
 * one here carries U+202E, and nothing on screen may.
 */
const RLO = '\u202e';
const SHOWN = '\\u{202E}';
const h = (text: string): string => `${text}${RLO}txt`;
const s = (text: string): string => `${text}${SHOWN}txt`;

const DRAWN_ATTRIBUTES = [
  'title',
  'aria-label',
  'label',
  'help-text',
  'placeholder',
  'alt',
];

/** All that a person can see or have read out below a node. */
function drawn(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? '';
  if (node instanceof HTMLStyleElement) return '';
  const own =
    node instanceof Element
      ? DRAWN_ATTRIBUTES.map((name) => node.getAttribute(name) ?? '')
      : [];
  const shadow =
    node instanceof Element && node.shadowRoot ? [node.shadowRoot] : [];
  return [...own, ...[...shadow, ...node.childNodes].map(drawn)].join('\n');
}

/** Waits for the texts to be drawn, then looks for a raw character. */
async function expectWrittenOut(node: Node, texts: string[]): Promise<void> {
  for (const text of texts)
    await waitUntil(
      () => drawn(node).includes(s(text)),
      `${s(text)} is not drawn`
    );
  const raw = drawn(node)
    .split('\n')
    .filter((line) => line.includes(RLO));
  expect(raw, 'drawn raw').to.deep.equal([]);
}

const request = (overrides: Record<string, unknown> = {}): ApprovalRequest =>
  ({
    id: 'req-1',
    account_id: 'acc-1',
    tool_configuration_id: 'tc-1',
    approval_workflow_id: 'aw-1',
    execution_id: null,
    tool_name: h('tool'),
    server_name: h('server'),
    tool_args: {
      [h('name')]: h('value'),
      list: [h('entry')],
      nested: { [h('inner')]: h('deep') },
    },
    summary: h('summary'),
    agent_reasoning: h('reasoning'),
    managed_agent_name: h('Agent'),
    status: 'pending',
    requested_at: new Date(Date.now() - 60_000).toISOString(),
    resolved_at: null,
    expires_at: new Date(Date.now() + 3_600_000).toISOString(),
    approver_comment: null,
    ...overrides,
  }) as unknown as ApprovalRequest;

const question = (overrides: Record<string, unknown> = {}): ApprovalRequest =>
  request({
    tool_name: 'ask_user',
    tool_args: {},
    is_question: true,
    question: h('question'),
    question_options: [h('option')],
    allow_free_text: false,
    summary: null,
    ...overrides,
  });

const row = (
  kind: InboxRow['kind'],
  evidence: Record<string, unknown> = {},
  extra: Partial<InboxRow> = {}
): InboxRow => ({
  id: 'approval:req-1',
  kind,
  priority: 0,
  deadline: new Date(Date.now() + 240_000).toISOString(),
  requested_at: new Date().toISOString(),
  decided_at: null,
  revision: 'pending:0:1',
  eligible: true,
  title: h('title'),
  detail: h('detail'),
  evidence: {
    request_id: 'req-1',
    agent: h('Agent'),
    tool: h('tool'),
    server: h('server'),
    can_approve: true,
    high_risk: true,
    arguments_complete: true,
    arguments: { [h('name')]: h('value') },
    reasoning: h('reasoning'),
    rule: 'Example rule',
    status: 'pending',
    votes: [],
    ...evidence,
  },
  case_id: 'req-1',
  fingerprint: null,
  state: 'waiting',
  ...extra,
});

const schema: QuestionSchema = {
  type: 'object',
  properties: {
    [h('plain_name')]: { type: 'string', description: h('help') },
    choice: { type: 'string', title: h('Choice'), enum: [h('one'), 'two'] },
    picks: {
      type: 'array',
      title: h('Picks'),
      items: { type: 'string', enum: ['item-1'] },
    },
    filled: { type: 'string', title: 'Filled', default: h('filled') },
  },
} as QuestionSchema;
const items = [
  {
    id: 'item-1',
    title: h('item'),
    description: h('https://example.com/a'),
    severity: h('high'),
    badges: [h('badge')],
    fields: { [h('lead')]: h('field') },
  },
];

describe('hidden characters in the text of a call', () => {
  let fetchStub: sinon.SinonStub;
  let answers: (url: string) => unknown;
  let posted: Array<{ url: string; body: string }>;

  beforeEach(() => {
    invalidateApiCaches();
    localStorage.setItem('accessToken', 'test-only');
    answers = () => undefined;
    posted = [];
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(unifiedWebSocketManager, 'onStateChange').returns(() => {});
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (init?.method && init.method !== 'GET')
        posted.push({ url, body: String(init.body) });
      const body = answers(url);
      return body === undefined
        ? Response.json({ detail: 'not stubbed' }, { status: 404 })
        : Response.json(body);
    });
  });

  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
    resetConsolePreferencesForTest();
  });

  it('are written out in a tool name, which links and rules keep raw', () => {
    const tool = { name: h('tool') };
    expect(toolLabel(tool)).to.equal(s('tool'));
    expect(tool.name).to.equal(h('tool'));
  });

  it('are written out in argument names and values, flagged parts too', async () => {
    const plain = await fixture(
      html`<approval-request-content
        outline
        .args=${request().tool_args}
        .inspection=${{ language: 'python', argument: 'code', complete: true, requests: [{ method: 'GET', path: h('/path') }] }}
      ></approval-request-content>`
    );
    await expectWrittenOut(plain, [
      'name',
      'value',
      'entry',
      'inner',
      'deep',
      '/path',
    ]);
  });

  it('do not move the highlighted part of a value', async () => {
    const segments: HeldSegment[] = [
      { role: h('role'), text: `a${RLO}bcd`, spans: [[2, 4]] },
    ];
    const held = await fixture(
      html`<approval-request-content
        .segments=${segments}
      ></approval-request-content>`
    );
    await expectWrittenOut(held, ['role']);
    expect(held.shadowRoot!.querySelector('mark')!.textContent).to.equal('bc');
    expect(held.shadowRoot!.querySelector('.segment')!.textContent).to.contain(
      `a${SHOWN}bcd`
    );
  });

  it('are written out in code, and Copy original copies what was sent', async () => {
    const source = `echo one\r\n${h('echo two')}`;
    const code = await fixture(
      html`<approval-code .source=${source} language="shell"></approval-code>`
    );
    await expectWrittenOut(code, ['two']);
    // A Windows line end is no hidden character.
    expect(drawn(code)).not.to.contain('\\u{D}');
    const write = sinon.stub(navigator.clipboard, 'writeText').resolves();
    code.shadowRoot!.querySelector<HTMLElement>('[data-copy]')!.click();
    expect(write.firstCall.args[0]).to.equal(source);
  });

  it('are written out in a file edit, as a diff and raw', async () => {
    const args = {
      file_path: h('/srv/file'),
      old_string: h('before'),
      new_string: h('after'),
    };
    const diff = await fixture(
      html`<args-diff
        .args=${args}
        .raw=${JSON.stringify(args, null, 2)}
      ></args-diff>`
    );
    await expectWrittenOut(diff, ['/srv/file', 'before', 'after']);
    diff
      .shadowRoot!.querySelector<HTMLElement>('[data-testid="raw-toggle"]')!
      .click();
    await waitUntil(() =>
      diff.shadowRoot!.querySelector('[data-testid="args-raw"]')
    );
    await expectWrittenOut(diff, ['before', 'after']);
  });

  it('are written out in a question, and the answer goes back as it came', async () => {
    const panel = await fixture<HTMLElement>(
      html`<question-answer-panel
        .question=${h('question')}
        .options=${[h('option')]}
      ></question-answer-panel>`
    );
    await expectWrittenOut(panel, ['question', 'option']);
    setTimeout(() =>
      panel.shadowRoot!.querySelector<HTMLElement>('.question-option')!.click()
    );
    const { detail } = await oneEvent(panel, 'question-answer');
    expect(detail.selectedOption).to.equal(h('option'));
  });

  it('are written out in an answer form, which sends its values as they came', async () => {
    const form = await fixture<AnswerForm>(
      html`<answer-form .schema=${schema} .items=${items}></answer-form>`
    );
    await expectWrittenOut(form, [
      'plain name',
      'help',
      'Choice',
      'one',
      'Picks',
      'item',
      'https://example.com/a',
      'high',
      'badge',
      'Lead',
      'field',
      // The input itself holds the raw value, so the help repeats it.
      'filled',
    ]);
    const radio = [
      ...form.shadowRoot!.querySelectorAll<HTMLInputElement>('sl-radio'),
    ].find((choice) => drawn(choice).includes(s('one')))!;
    expect(radio.value).to.equal(h('one'));
    expect((form.answer as Record<string, unknown>).filled).to.equal(
      h('filled')
    );
  });

  it('are written out on the session card', async () => {
    const card = (r: ApprovalRequest): TemplateResult =>
      html`<session-approval-card
        .request=${r}
        .canDecide=${true}
      ></session-approval-card>`;
    await expectWrittenOut(await fixture(card(request())), [
      'tool',
      'summary',
      'reasoning',
      'name',
      'value',
    ]);
    await expectWrittenOut(
      await fixture(card(request({ tool_args: { command: h('ls') } }))),
      ['ls']
    );
    await expectWrittenOut(await fixture(card(question())), [
      'question',
      'option',
    ]);
  });

  it('are written out in an Inbox row and in what a decision says', async () => {
    const open = (r: InboxRow): TemplateResult =>
      html`<inbox-decision .row=${r}></inbox-decision>`;
    await expectWrittenOut(await fixture(open(row('approvals'))), [
      'server',
      'reasoning',
      'name',
      'value',
    ]);
    await expectWrittenOut(
      await fixture(
        open(
          row('questions', { question: h('question'), options: [h('option')] })
        )
      ),
      ['question', 'option']
    );
    const evidence = row('approvals').evidence as unknown as ApprovalEvidence;
    for (const text of [
      decidedTitle(row('approvals')),
      decidedTitle(row('questions', { question: h('question') })),
      decidedText(evidence, false, true),
      decidedText(
        evidence,
        true,
        true,
        { selectedOption: h('option') },
        undefined,
        h('title')
      ),
      denyConfirmation({ tool: h('tool'), agent: h('Agent') }).message,
    ]) {
      expect(text).to.contain(SHOWN);
      expect(text).not.to.contain(RLO);
    }
  });

  it('are written out in the Inbox list', async () => {
    setNewConsoleForTest(true);
    answers = (url) =>
      url.includes('/console/inbox/count')
        ? { waiting: 2, decided: 0, mine: 0, by_kind: {} }
        : url.includes('/console/inbox/dismissed')
          ? { items: [] }
          : url.includes('/console/inbox')
            ? {
                items: [
                  row('approvals'),
                  row(
                    'questions',
                    { question: h('question'), options: [h('option')] },
                    { id: 'approval:req-2' }
                  ),
                ],
                next_cursor: null,
              }
            : {};
    const view = await fixture(
      html`<inbox-view
        .location=${{ pathname: '/console/inbox', search: '' }}
      ></inbox-view>`
    );
    await expectWrittenOut(view, ['title', 'tool', 'Agent', 'name', 'value']);
  });

  for (const next of [false, true]) {
    const where = next ? 'the new approval page' : 'the approval page';
    const open = async (r: ApprovalRequest): Promise<Element> => {
      setNewConsoleForTest(next);
      answers = (url) =>
        url.endsWith('/api/v1/approval-requests/req-1')
          ? r
          : url.endsWith('/api/v1/cases/approval/req-1')
            ? approvalCase
            : url.includes('/auth/users/me')
              ? { email: 'jane@example.com', permissions: null }
              : url.includes('/history') || url.includes('approval-requests?')
                ? []
                : undefined;
      return fixture(html`<approval-view requestId="req-1"></approval-view>`);
    };

    it(`are written out on ${where}`, async () => {
      const view = await open(request());
      await expectWrittenOut(view, [
        'tool',
        'summary',
        'reasoning',
        'name',
        'value',
      ]);
      // The block keeps white space, so its text stands alone in it.
      const blocks = view.shadowRoot!.querySelectorAll('.reasoning-text');
      expect([...blocks].map((block) => block.textContent)).to.include(
        s('reasoning')
      );
    });

    it(`are written out in a command and a question on ${where}`, async () => {
      await expectWrittenOut(
        await open(
          request({
            summary: null,
            tool_args: { command: h('ls'), description: h('List') },
          })
        ),
        ['ls', 'List']
      );
      await expectWrittenOut(await open(question()), ['question', 'option']);
    });
  }

  it('are written out in the heading of a held prompt', async () => {
    answers = (url) =>
      url.endsWith('/api/v1/approval-requests/req-1')
        ? request({
            tool_args: { target: 'model.request', model: h('model') },
            rule_context: { source: 'model_io_rule', rule_name: 'Example' },
          })
        : [];
    const view = await fixture(
      html`<approval-view requestId="req-1"></approval-view>`
    );
    await expectWrittenOut(view, ['summary', 'model']);
  });

  it('are written out in the activity feed', async () => {
    const event = feedEventFromRealtime('approvals', {
      type: 'approval_created',
      approval_request_id: 'req-1',
      tool_name: h('tool'),
      managed_agent_name: h('Agent'),
      timestamp: new Date().toISOString(),
    })!;
    const feed = await fixture(html`<activity-feed></activity-feed>`);
    const holder = await fixture<HTMLElement>(html`<div></div>`);
    render(
      (
        feed as unknown as {
          renderRow(row: unknown): TemplateResult;
        }
      ).renderRow({ event, repeats: [] }),
      holder
    );
    await expectWrittenOut(holder, ['tool', 'Agent']);
  });

  it('are written out in what waits on the Attention page', async () => {
    answers = (url) =>
      url.includes('/api/v1/approval-requests')
        ? url.includes('status=approved')
          ? [
              question({
                id: 'req-3',
                status: 'approved',
                item_kind: 'decide',
                question: h('answered'),
                tool_args: { question: h('answered') },
                approver_comment: h('answer'),
                dialog_shown: true,
                resolved_at: new Date().toISOString(),
              }),
            ]
          : [
              request(),
              question({
                id: 'req-2',
                item_kind: 'decide',
                tool_args: { question: h('question'), options: [h('option')] },
              }),
            ]
        : url.includes('/agents')
          ? { agents: [], total: 0 }
          : [];
    const view = await fixture(html`<attention-view></attention-view>`);
    await expectWrittenOut(view, [
      'summary',
      'Agent',
      'question',
      'option',
      'answered',
      'answer',
    ]);
  });

  it('are written out in a call held at a node of the map', async () => {
    const node = document.createElement('map-node') as unknown as {
      renderHeld(details: unknown): TemplateResult;
    };
    const holder = await fixture<HTMLElement>(html`<div></div>`);
    render(
      node.renderHeld({
        held: [
          {
            asked_by: h('Agent'),
            tool: h('tool'),
            server: h('server'),
            arguments: { [h('name')]: h('value') },
            rule: 'Example rule',
            compared: h('compared'),
            deadline: null,
            href: '/console/approval/req-1',
          },
        ],
      }),
      holder
    );
    await expectWrittenOut(holder, [
      'Agent',
      'tool',
      'server',
      'name',
      'value',
      'compared',
    ]);
  });

  it('are written out in a recorded tool event', async () => {
    const element = await fixture(
      html`<preloop-gateway-event
        .event=${{
          id: 'ev-1',
          type: 'mcp_call',
          timestamp: new Date().toISOString(),
          payload: { tool_name: h('tool'), arguments: { [h('name')]: h('v') } },
        }}
      ></preloop-gateway-event>`
    );
    await expectWrittenOut(element, ['tool', 'name', 'v']);
  });

  it('are written out in a tree of values', async () => {
    const element = await fixture(
      html`<json-tree
        .data=${{ [h('name')]: h('value'), deep: { [h('in')]: 1 } }}
        .expanded=${true}
      ></json-tree>`
    );
    await expectWrittenOut(element, ['name', 'value', 'in']);
  });

  it('are written out in the tool rows of a session', async () => {
    const panel = document.createElement('session-replay-panel') as unknown as {
      renderToolCallRow(item: unknown): TemplateResult;
      getEventTitle(event: unknown): string;
    };
    const holder = await fixture<HTMLElement>(html`<div></div>`);
    render(
      panel.renderToolCallRow({
        activity_type: 'tool_call',
        tool_name: h('tool'),
        server_name: h('server'),
        status: 'completed',
        timestamp: new Date().toISOString(),
      }),
      holder
    );
    await expectWrittenOut(holder, ['tool', 'server']);
    expect(
      panel.getEventTitle({
        type: 'mcp_call',
        payload: { tool_name: h('tool') },
      })
    ).to.equal(`Tool: ${s('tool')}`);
  });

  it('are written out in the bubble over an agent on the map', () => {
    const hit = activityFromRealtime('approvals', {
      type: 'approval_created',
      managed_agent_id: 'agent-1',
      tool_name: h('tool'),
    });
    expect(hit?.label).to.equal(`approval: ${s('tool')}`);
  });

  it('are written out in the approvals list, which decides by id', async () => {
    answers = (url) =>
      url.includes('/api/v1/approval-requests')
        ? [request(), question({ id: 'req-2' })]
        : [];
    const view = await fixture(html`<approvals-view></approvals-view>`);
    await expectWrittenOut(view, [
      'tool',
      'summary',
      'reasoning',
      'question',
      'option',
    ]);
  });

  it('are written out in the audit record', async () => {
    const view = document.createElement('audit-view') as unknown as {
      _renderGroup(group: unknown): TemplateResult;
      _renderEventDetails(details: unknown): TemplateResult;
      _renderStorySummary(group: unknown): TemplateResult;
      argumentLine(event: unknown): TemplateResult;
      titleFor(event: unknown): string;
      _expandedGroups: Set<string>;
      _getGroupKey(group: unknown): string;
    };
    const details = {
      tool_name: h('tool'),
      tool_args: { [h('name')]: h('value') },
      result_preview: h('result'),
      reason: h('reason'),
      [h('extra')]: h('more'),
    };
    const event = {
      id: 'e-1',
      action: 'tool_call',
      status: 'executed',
      timestamp: '2026-12-01T10:00:00Z',
      details,
    };
    const group = {
      outcome: 'executed',
      primary_event: event,
      sub_events: [
        { ...event, id: 'e-2', action: 'approval_created' },
        {
          ...event,
          id: 'e-3',
          action: 'approval_tool_executed',
          status: 'failed',
          details: { ...details, error: h('error') },
        },
      ],
    };
    view._expandedGroups = new Set([view._getGroupKey(group)]);
    const holder = await fixture<HTMLElement>(html`<div></div>`);
    for (const [template, texts] of [
      [view._renderGroup(group), ['tool', 'name', 'value', 'error']],
      [
        view._renderEventDetails(details),
        ['name', 'value', 'result', 'reason', 'more'],
      ],
      [view._renderStorySummary(group), ['tool']],
      [view.argumentLine(event), ['name', 'value']],
      [html`${view.titleFor(event)}`, ['tool']],
    ] as Array<[TemplateResult, string[]]>) {
      render(template, holder);
      await expectWrittenOut(holder, texts);
    }
  });

  it('are written out in the rule preview, which evaluates the raw call', async () => {
    answers = () => ({ decision: 'allow', checked_rules: [] });
    const calls = [{ arguments: { [h('name')]: h('value') } }];
    const preview = await fixture(
      html`<rule-call-preview
        toolName="read_record"
        .draft=${{ action: 'allow', is_enabled: true, condition_expression: null, condition_type: 'auto' }}
        .calls=${calls}
      ></rule-call-preview>`
    );
    await expectWrittenOut(preview, ['name', 'value']);
    expect(fetchStub.called).to.equal(true);
    expect(JSON.parse(posted[0].body).args).to.deep.equal(calls[0].arguments);
  });
});

const approvalCase = {
  kind: 'approval',
  id: 'req-1',
  status: 'pending',
  tool_name: h('tool'),
  server_name: h('server'),
  agent_name: h('Agent'),
  requester: 'Jane Doe',
  requester_hidden: false,
  sign_in: null,
  requested_at: null,
  resolved_at: null,
  rule: {
    source: 'current',
    rule_name: 'Example rule',
    expression: 'true',
    explanation: 'Example calls need approval.',
    rule_id: null,
  },
  routing: {
    workflow: 'Example approvers',
    approvers: ['Jane Doe'],
    hidden_approvers: 0,
    approvals_required: 1,
    timeout_decision: 'deny',
    expires_at: null,
    votes: [],
  },
  my_decision: null,
  can_decide: true,
  cannot_decide_reason: null,
  receipt: { state: 'waiting', status: null, summary: null },
  own_refusal: false,
  rule_draft: null,
  links: [],
  record: {
    retention_days: 365,
    retention_class: 'approvals',
    can_open: true,
    events: [],
    more: false,
    missing: false,
    href: '/console/audit?approval_id=req-1',
  },
  decided_href: '/console/inbox?tab=decided',
};
