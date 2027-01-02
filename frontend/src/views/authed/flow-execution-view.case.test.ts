import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import './flow-execution-view';
import type { FlowExecutionView } from './flow-execution-view';
import type { WorkCase } from '../../components/work-case';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { pageTitle } from '../../utils/page-title';
import {
  executionCaseSentence,
  shortSubject,
} from '../../utils/execution-subject';
import type { RunCase } from '../../work-case-api';

/** Rendered text with template line wrapping collapsed. */
function text(node: Node | null | undefined): string {
  return (node?.textContent ?? '').replace(/\s+/g, ' ');
}

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function execution(overrides: Record<string, unknown> = {}) {
  return {
    id: 'exec-1',
    flow_id: 'flow-1',
    flow_name: 'PR reviewer',
    status: 'FAILED',
    start_time: new Date(Date.now() - 120_000).toISOString(),
    end_time: new Date(Date.now() - 12_000).toISOString(),
    error_message: 'The tracker sign-in expired.',
    trigger_subject: '#482 Add idempotency keys',
    trigger_subject_url: 'https://example.com/example/api/pull/482',
    tool_calls_count: 4,
    estimated_cost: 0.04,
    total_tokens: 40100,
    mcp_usage_logs: [],
    logs: [],
    ...overrides,
  };
}

const original = '13572468-aaaa-4000-8000-000000000001';
const combined = { total_tokens: 52600, estimated_cost: 0.19 };

function continuation(overrides: Record<string, unknown> = {}) {
  return execution({
    resume_of: original,
    resume_totals: combined,
    continuation_navigation: {
      original_execution_id: original,
      follow_ups: [],
    },
    trigger_event_details: {
      type: 'implementation_feedback',
      _resume: { thread_id: 'thread-1', resume_root: original },
    },
    result: {
      continuation: {
        thread_id: 'thread-1',
        state: 'stopped',
        stop_reason: 'repair_runtime_failed',
      },
    },
    ...overrides,
  });
}

function runCase(overrides: Partial<RunCase> = {}): RunCase {
  return {
    kind: 'run',
    id: 'exec-1',
    status: 'FAILED',
    flow_id: 'flow-1',
    flow_name: 'PR reviewer',
    owner: 'Jane Doe',
    owner_hidden: false,
    started_at: null,
    ended_at: null,
    failure_category: null,
    attempts: [
      {
        id: 'exec-1',
        status: 'FAILED',
        started_at: null,
        ended_at: null,
        estimated_cost: 0.04,
        relation: 'this',
        href: '/console/runs/exec-1',
      },
    ],
    cost: {
      estimated_cost: 0.04,
      total_tokens: 40100,
      input_tokens: 38200,
      output_tokens: 1900,
      api_requests: 3,
      tool_calls: 4,
      partial: false,
      unpriced_requests: 0,
      metered: true,
      spend_href: '/console/spend?flow_execution_id=exec-1',
    },
    publications: [],
    publication_verified: false,
    can_retry: true,
    can_stop: false,
    links: [
      {
        kind: 'flow',
        id: 'flow-1',
        label: 'PR reviewer',
        href: '/console/flows/flow-1',
      },
    ],
    record: {
      retention_days: 365,
      retention_class: 'evidence',
      can_open: true,
      events: [],
      more: false,
      missing: false,
      href: '/console/audit?flow_execution_id=exec-1',
    },
    ...overrides,
  };
}

function linkedCase(): RunCase {
  const href = '/console/approvals/request-1';
  return runCase({
    links: [
      {
        kind: 'approval',
        id: 'request-1',
        label: 'Approval for post_review',
        href,
      },
    ],
    evidence: [
      {
        called_at: '2026-12-16T11:59:42Z',
        tool_name: 'post_review',
        approval_id: 'request-1',
        status: 'approved',
        source: 'decision',
        rule: 'matched',
        scope: 'once',
        wait_seconds: 20,
        automatic: null,
        deadline_passed: false,
        enforcement: null,
        outcome: 'failed',
      },
    ],
  });
}

describe('executionCaseSentence', () => {
  it('says posted only with a receipt', () => {
    const run = { status: 'SUCCEEDED', trigger_subject: '#482' };
    expect(executionCaseSentence(run, 'PR reviewer')).to.equal(
      'PR reviewer finished on #482'
    );
    expect(
      executionCaseSentence(run, 'PR reviewer', { verified: true })
    ).to.equal('PR reviewer posted a review on #482');
    expect(executionCaseSentence({ status: 'FAILED' }, 'PR reviewer')).to.equal(
      'PR reviewer could not finish'
    );
    expect(executionCaseSentence({ status: 'RUNNING' }, '')).to.equal(
      'This run is running'
    );
  });

  it('keeps the outcome and the request number, not the whole subject', () => {
    const run = {
      status: 'CANCELLED',
      trigger_subject: 'example/service #482 · Merge request updated · 0a1b2c3',
    };
    expect(executionCaseSentence(run, 'PR reviewer')).to.equal(
      'PR reviewer was stopped on #482'
    );
    expect(shortSubject('example/service !12 · Pushed · 0a1b2c3')).to.equal(
      '!12'
    );
    // A subject without a number keeps its first part only.
    expect(shortSubject('example/service@main · Pushed · 0a1b2c3')).to.equal(
      'example/service@main'
    );
    expect(shortSubject('#7')).to.equal('#7');
  });
});

describe('FlowExecutionView in the new console', () => {
  const originalTitle = document.title;
  let fetchStub: sinon.SinonStub;
  let profile: { id: string; account_id: string; permissions: string[] | null };
  let stubs: sinon.SinonStub[] = [];
  let retries = 0;

  function stubFetch(
    exec: Record<string, unknown>,
    data: RunCase | number,
    gateway?: Promise<Response>,
    permissions: string[] | null = null,
    extra?: (url: string, method: string) => Promise<Response> | null
  ): void {
    retries = 0;
    profile = { id: 'reader', account_id: 'one', permissions };
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        const special = extra?.(url, method);
        if (special) return special;
        if (url.endsWith('/repair-preview'))
          return json({
            execution_id: 'exec-1',
            flow_id: 'flow-1',
            blockers: [],
          });
        if (url.endsWith('/api/v1/cases/run/exec-1'))
          return typeof data === 'number'
            ? json({ detail: 'x' }, data)
            : json(data);
        if (url.endsWith('/api/v1/flows/executions/exec-1') && method === 'GET')
          return json(exec);
        if (url.endsWith('/retry') && method === 'POST') {
          retries++;
          return json({ id: 'exec-2' });
        }
        if (gateway && url.includes('/gateway-events')) return gateway;
        if (url.includes('/logs') || url.includes('/gateway-events'))
          return json({ logs: [], events: [], source: 'database' });
        if (url.endsWith('/metrics'))
          return json({
            tool_calls: 4,
            api_requests: 3,
            token_usage: {},
            estimated_cost: 0.04,
          });
        if (url.endsWith('/api/v1/flows/flow-1'))
          return json({ id: 'flow-1', name: 'PR reviewer', is_enabled: true });
        if (url.endsWith('/auth/users/me')) return json(profile);
        return json({ detail: 'not stubbed' }, 404);
      });
  }

  /** Publish the session only after the shell's matching profile read. */
  async function activate(
    id: string,
    permissions: string[]
  ): Promise<ConsoleReadCache> {
    profile = { id, account_id: 'one', permissions };
    invalidateUserProfileCache();
    const member = await getUserProfile();
    expect(member).to.deep.equal(profile);
    const cache = new ConsoleReadCache({
      person: member.id,
      effectivePerson: member.id,
      scope: 'account',
      account: member.account_id,
      accessRevision: [...permissions].sort().join(','),
    });
    setConsoleSession({ enabled: true, cache, permissions });
    return cache;
  }

  async function mount(): Promise<{
    view: FlowExecutionView;
    frame: WorkCase;
  }> {
    const view = await fixture<FlowExecutionView>(
      html`<flow-execution-view executionId="exec-1"></flow-execution-view>`
    );
    await waitUntil(() => {
      const current = view.shadowRoot!.querySelector('work-case');
      expect(current?.noAccess, 'run access was withdrawn during mount').not.to
        .be.ok;
      return current?.heading && (!current.loading || current.error);
    }, 'run case did not load');
    const frame = view.shadowRoot!.querySelector('work-case')!;
    await frame.updateComplete;
    return { view, frame };
  }

  async function dialog(): Promise<HTMLElement> {
    await waitUntil(() => {
      const host = document.body.querySelector('confirm-dialog');
      return host?.shadowRoot?.querySelector('sl-dialog[open]');
    }, 'confirmation did not open');
    return document.body.querySelector('confirm-dialog')!;
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    stubs = [
      sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {}),
      sinon.stub(unifiedWebSocketManager, 'onStateChange').returns(() => {}),
    ];
    setNewConsoleForTest(true);
  });

  afterEach(() => {
    resetConfirmDialogForTests();
    document.title = originalTitle;
    setConsoleSession(null);
    fetchStub?.restore();
    invalidateApiCaches();
    stubs.forEach((stub) => stub.restore());
    resetConsolePreferencesForTest();
    localStorage.clear();
    history.replaceState(null, '', '/');
  });

  for (const modern of [false, true]) {
    it(
      'keeps decisions, receipts and starts in one stream in ' +
        (modern ? 'New' : 'Classic'),
      async () => {
        setNewConsoleForTest(modern);
        const at = (second: number) =>
          new Date(Date.now() - second * 1000).toISOString();
        const approval = linkedCase().evidence![0];
        const trail = {
          id: 'exec-1',
          links: [
            {
              direction: 'parent',
              id: 'previous',
              name: 'Review',
              reason: 'agent',
              at: at(120),
              status: 'SUCCEEDED',
            },
            {
              direction: 'child',
              id: 'next',
              name: '<img src=x>',
              reason: 'success',
              at: at(10),
              status: 'FAILED',
            },
          ],
          approvals: [
            {
              ...approval,
              requested_at: at(110),
              resolved_at: at(100),
              called_at: at(90),
              approvers: ['Reviewer'],
            },
            {
              ...approval,
              approval_id: 'second',
              requested_at: at(85),
              resolved_at: at(80),
              called_at: at(80),
              outcome: null,
              enforcement: 'allowed',
              approvers: [],
            },
            {
              ...approval,
              approval_id: 'third',
              status: 'declined',
              requested_at: at(75),
              resolved_at: at(70),
              called_at: at(70),
              outcome: 'refused',
              approvers: [],
            },
          ],
          receipts: [
            {
              id: 'proof',
              at: at(60),
              provider: 'github',
              repository: 'example/app',
              pull_request: '42',
              review_action: 'comment',
            },
          ],
          next_offset: null,
          receipts_shortened: true,
        };
        stubFetch(execution(), runCase(), undefined, null, (url) =>
          url.endsWith('/trail') ? Promise.resolve(json(trail)) : null
        );
        const view = await fixture<FlowExecutionView>(
          html`<flow-execution-view executionId="exec-1"></flow-execution-view>`
        );
        const root = view.shadowRoot!;
        await waitUntil(() => root.querySelector('.trail-receipt'));
        const stream = root.querySelector('.timeline-stream')!;
        const body = text(stream);
        expect(body).to.match(
          /Reviewer.*Approved · call failed.*Allowed · outcome unknown.*Call refused.*GitHub confirmed.*#42.*Started next.*Failed/
        );
        expect(body).to.include('<img src=x>');
        expect(stream.querySelector('img')).not.to.exist;
        expect(stream.querySelector('.trail-receipt')!.closest('a')).not.to
          .exist;
        expect(stream.querySelectorAll('a[href*="/approval"]')).to.have.length(
          3
        );
        expect(text(root)).to.include('First 50 receipts');
        const parent = modern
          ? root.querySelector('work-case')!.shadowRoot!
          : root;
        expect(text(parent)).to.match(/Started by Review.*Agent called/);
        expect(parent.querySelector('a[href*="previous"]')).to.exist;
      }
    );
  }

  it('shows a refused start without inventing a child and retries a failed trail read', async () => {
    let reads = 0;
    stubFetch(execution(), runCase(), undefined, null, (url) => {
      if (url.includes('/logs'))
        return Promise.resolve(
          json({
            logs: [
              {
                execution_id: 'exec-1',
                type: 'delegation_refusal',
                timestamp: new Date().toISOString(),
                payload: { message: 'Refused' },
              },
            ],
            source: 'database',
          })
        );
      if (!url.includes('/trail')) return null;
      reads++;
      if (reads === 1) return Promise.resolve(json({}, 503));
      return Promise.resolve(
        json({
          id: 'exec-1',
          links: [],
          receipts: [],
          approvals: [],
          next_offset: null,
        })
      );
    });
    const { view } = await mount();
    const root = view.shadowRoot!;
    await waitUntil(() => root.querySelector('.trail-notice button'));
    root.querySelector<HTMLButtonElement>('.trail-notice button')!.click();
    await waitUntil(
      () => reads === 2 && !text(root).includes('Run trail unavailable')
    );
    expect(text(root.querySelector('.timeline-stream'))).to.include(
      'Start refused'
    );
    expect(root.querySelector('.trail-link')).not.to.exist;
  });

  it('keeps original events visible when a trail cannot load', async () => {
    stubFetch(execution({ trigger_subject: null }), runCase());
    const { view } = await mount();
    await waitUntil(() =>
      text(view.shadowRoot).includes('Run trail unavailable')
    );
    expect(text(view.shadowRoot!.querySelector('.timeline-stream'))).to.include(
      'Run started'
    );
    expect(
      text(view.shadowRoot!.querySelector('work-case')!.shadowRoot)
    ).to.include('Trigger unavailable');
  });

  it('separates a recorded match, approval and failed call, with a case link', async () => {
    const href = '/console/approvals/request-1';
    stubFetch(execution(), linkedCase());
    const { frame } = await mount();
    const root = frame.shadowRoot!;
    const rules = root.querySelector('[data-step="rules"]');
    const approval = root.querySelector('[data-step="approval"]');
    expect(text(rules)).to.include('post_review');
    expect(text(rules)).to.match(/rule matched/i);
    expect(text(approval)).to.include('Approved once');
    expect(text(approval)).to.include('20s');
    expect(text(approval)).to.match(/call failed/i);
    expect(approval!.querySelector('a')!.getAttribute('href')).to.equal(href);
    expect(
      root.querySelector('a[data-kind="approval"]')!.getAttribute('href')
    ).to.equal(href);
    expect(frame.steps.map((step) => step.id)).to.deep.equal([
      'triggered',
      'flow',
      'rules',
      'approval',
      'calls',
      'result',
      'cost',
    ]);
  });

  for (const [automatic, label] of [
    ['unreviewed', 'Approved without review'],
    ['timeout', 'Approved on timeout'],
    ['ai', 'Approved by AI review'],
  ] as const) {
    it('labels automatic decisions as ' + label, async () => {
      const data = linkedCase();
      data.evidence = [{ ...data.evidence![0]!, automatic, scope: null }];
      stubFetch(execution(), data);
      const { frame } = await mount();
      const approval = frame.shadowRoot!.querySelector(
        '[data-step="approval"]'
      );
      expect(text(approval)).to.include(label);
      expect(text(approval)).not.to.include('Approved once');
    });
  }

  it('distinguishes a pending request and a native check without a receipt', async () => {
    const data = linkedCase();
    data.evidence = [
      {
        ...data.evidence![0]!,
        source: 'request',
        status: 'pending',
        scope: null,
        wait_seconds: null,
        enforcement: 'held',
        outcome: null,
      },
      {
        ...data.evidence![0]!,
        approval_id: 'request-2',
        source: null,
        rule: 'unavailable',
        outcome: null,
        enforcement: 'allowed',
      },
    ];
    data.links.push({
      id: 'request-2',
      kind: 'approval',
      label: 'Second approval',
      href: '/console/approvals/request-2',
    });
    stubFetch(execution(), data);
    const { frame } = await mount();
    const root = frame.shadowRoot!;
    expect(text(root)).to.include('Request snapshot');
    // The second call has no rule on record, so only the first has a row.
    expect(
      root.querySelectorAll('[data-step="rules"] .run-check')
    ).to.have.length(1);
    expect(text(root)).to.include('Pending decision');
    expect(text(root)).to.include('Call held for approval');
    expect(text(root)).to.include('Hook allowed the call');
    expect(text(root)).to.include('Call outcome unavailable');
    expect(text(root)).not.to.include('Call succeeded');
    expect(root.querySelectorAll('[data-step="approval"] a')).to.have.length(2);
  });

  for (const reason of [
    'missing link',
    'refused role',
    'wrong flow',
    'legacy response',
  ]) {
    it('withholds unverified approval evidence for a ' + reason, async () => {
      const data = linkedCase();
      if (reason === 'missing link') data.links = [];
      if (reason === 'wrong flow') data.flow_id = 'flow-2';
      if (reason === 'legacy response') delete data.evidence;
      stubFetch(
        execution(),
        data,
        undefined,
        reason === 'refused role' ? ['view_flows'] : null
      );
      const { frame } = await mount();
      expect(
        frame.shadowRoot!.querySelector(
          '[data-step="rules"], [data-step="approval"]'
        )
      ).to.not.exist;
      expect(text(frame.shadowRoot)).not.to.include('evidence unavailable');
      expect(text(frame.shadowRoot)).not.to.include('post_review');
      expect(frame.shadowRoot!.querySelector('a[href*="/approvals/"]')).not.to
        .exist;
    });
  }

  for (const refresh of ['empty', 'failed']) {
    it(
      'removes an old decision without taking focus when refresh is ' + refresh,
      async () => {
        let finish!: (response: Response) => void;
        const pending = new Promise<Response>((resolve) => {
          finish = resolve;
        });
        stubFetch(execution(), runCase(), undefined, null, (url) =>
          url.endsWith('/cases/run/exec-1') ? pending : null
        );
        const cache = await activate('reader', [
          'view_flows',
          'view_approvals',
        ]);
        await cache.read(
          { resource: 'run-case', filters: { id: 'exec-1' } },
          async () => linkedCase()
        ).refresh;
        const { frame } = await mount();
        expect(text(frame.shadowRoot)).to.include('Approved once');
        const flow = frame.shadowRoot!.querySelector<HTMLElement>(
          '[data-step="flow"] a'
        )!;
        flow.focus();
        finish(
          refresh === 'empty' ? json(runCase({ evidence: [] })) : json({}, 500)
        );
        await waitUntil(
          () => !frame.shadowRoot!.querySelector('[data-step="approval"]')
        );
        expect(frame.shadowRoot!.activeElement).to.equal(flow);
        expect(frame.shadowRoot!.querySelector('a[href*="/approvals/"]')).not.to
          .exist;
      }
    );
  }

  it('ignores a late case response after switching executions', async () => {
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    stubFetch(execution(), runCase(), undefined, null, (url) => {
      if (url.endsWith('/cases/run/exec-1')) return pending;
      if (url.endsWith('/cases/run/exec-2'))
        return Promise.resolve(json(runCase({ id: 'exec-2' })));
      if (url.endsWith('/executions/exec-2'))
        return Promise.resolve(json(execution({ id: 'exec-2' })));
      return null;
    });
    const view = await fixture<FlowExecutionView>(
      html`<flow-execution-view executionId="exec-1"></flow-execution-view>`
    );
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((c) => String(c.args[0]).endsWith('/cases/run/exec-1'))
    );
    view.executionId = 'exec-2';
    const current = () => view.shadowRoot!.querySelector('work-case')!;
    await waitUntil(
      () =>
        current()?.shadowRoot?.querySelector('[data-step="calls"]') &&
        view['execution']?.id === 'exec-2' &&
        !current().loading
    );
    finish(json(linkedCase()));
    await pending;
    await new Promise((resolve) => requestAnimationFrame(resolve));
    await view.updateComplete;
    expect(current().shadowRoot!.querySelector('[data-step="approval"]')).to.not
      .exist;
    expect(text(current().shadowRoot)).not.to.include('post_review');
    expect(current().loading).to.be.false;
  });

  it('paints the attempt before loading the pull request and its parts', async () => {
    let finish!: (r: Response) => void;
    const pending = new Promise<Response>((r) => (finish = r));
    stubFetch(execution(), runCase({ owner: null }), undefined, null, (url) =>
      url.includes('/cost/pull-request?') ? pending : null
    );
    const { frame } = await mount();
    await waitUntil(() => text(frame.shadowRoot).includes('Open Spend'));
    const key = 'https://github.com/example/api/pull/482';
    finish(
      json({
        key,
        url: key,
        repository: 'example/api',
        number: '482',
        is_review: true,
        amount: 6.42,
        parts: {
          review: { amount: 0.11, count: 2 },
          runs: { count: 1, amount: 2.31 },
          sessions: { count: 1, amount: 4 },
        },
      })
    );
    await waitUntil(() => text(frame.shadowRoot).includes('All work on #482'));
    expect(text(frame.shadowRoot)).to.contain('Review of example/api #482');
    expect(text(frame.shadowRoot)).to.contain('over 2 attempts');
    expect(frame.shadowRoot!.querySelector('a[href*="group=pull_request"]')).to
      .exist;
  });

  it('shows what the run produced and why it failed without opening anything', async () => {
    const message =
      'Verification failed: 2 checks did not pass\n  lint: exit 1\n  unit: exit 1';
    stubFetch(
      execution({
        error_message: message,
        failure_category: 'verification_failed',
        model_output_summary: 'Changed the retry order and added a test.',
        result: {
          published_prs: [
            { url: 'https://example.com/example/api/pull/7', branch: 'fix' },
          ],
        },
      }),
      runCase()
    );
    const { view, frame } = await mount();
    const root = frame.shadowRoot!.querySelector('[data-step="result"]')!;
    const open = (selector: string) => {
      const found = root.querySelector(selector);
      expect(found, selector).to.exist;
      expect(found!.closest('details'), selector).to.equal(null);
      return text(found);
    };
    expect(open('[data-testid="run-error"]')).to.contain('unit: exit 1');
    // The step opens with the first line; the box holds only the rest.
    expect(text(root).split('checks did not pass')).to.have.length(2);
    expect(open('[data-testid="run-answer"]')).to.contain(
      'Changed the retry order'
    );
    expect(open('[data-testid="published-prs"]')).to.contain('example/api');
    const tree = view.shadowRoot!.querySelector('preloop-execution-tree')!;
    expect(tree.closest('details')).to.equal(null);
  });

  it('names the limit that stopped the run as Runs does, and keeps the refusal under Output', async () => {
    const message =
      'Execution budget exceeded: execution turn ceiling reached: 40 turns used of 40 allowed (limit agent_config.limits.max_turns=40)';
    stubFetch(
      execution({
        error_message: message,
        failure_category: 'budget_exceeded',
        failure_cause: 'limit_turns',
        stop_limit: {
          key: 'limit_turns',
          label: 'Turn limit reached',
          setting: 'max_iterations',
          allowed: 40,
          instance_default: false,
        },
      }),
      runCase()
    );
    const { view, frame } = await mount();
    expect(text(frame.shadowRoot)).to.contain(
      'Turn limit reached. The run stopped at its own turn limit of 40 turns (model calls) per run.'
    );
    expect(text(frame.shadowRoot)).not.to.contain('budget exceeded');
    // The timeline names the same cause; the refusal's own words are in Output.
    expect(text(view.shadowRoot)).not.to.contain('budget exceeded');
    (view as unknown as { selectCaseTab(tab: string): void }).selectCaseTab(
      'output'
    );
    await view.updateComplete;
    expect(text(view.shadowRoot)).to.contain(message);
  });

  it('shows what to change after a memory kill, once', async () => {
    const headline =
      'The agent ran out of memory and the run was stopped. The limit is 4 GB.';
    stubFetch(
      execution({
        error_message: `${headline}\n\nTo fix it, run fewer test workers at once.`,
        failure_category: 'runner_error',
        failure_cause: 'out_of_memory',
        result: {
          container_termination: { oom_killed: true, exit_code: 137 },
        },
      }),
      runCase()
    );
    const { frame } = await mount();
    const root = frame.shadowRoot!.querySelector('[data-step="result"]')!;
    expect(text(root).split('out of memory')).to.have.length(2);
    expect(text(root)).to.contain(headline);
    expect(
      root.querySelector('[data-testid="run-error"]')!.textContent!.trimEnd()
    ).to.equal('To fix it, run fewer test workers at once.');
  });

  it('does not repeat an error the Result step already holds', async () => {
    stubFetch(
      execution({
        error_message: 'The model refused the request.',
        failure_category: 'model_config',
      }),
      runCase()
    );
    const { frame } = await mount();
    expect(text(frame.shadowRoot)).to.contain('The model refused the request.');
    expect(
      frame.shadowRoot!.querySelector('[data-testid="run-error"]')
    ).to.equal(null);
  });

  it('lists the sessions beside the calls, outside the closed details', async () => {
    stubFetch(execution(), runCase());
    const { view, frame } = await mount();
    const list = frame.shadowRoot!.querySelector(
      '[data-step="calls"] run-investigation'
    );
    expect(list).to.have.property('executionId', 'exec-1');
    const details = view.shadowRoot!.querySelector('.case-run-details')!;
    expect(details.querySelector('run-investigation')).to.not.exist;
    expect(text(details.querySelector('summary'))).to.equal(
      'Run details: usage, records'
    );
  });

  it('offers no session list to a person who may not see sessions', async () => {
    stubFetch(execution(), runCase(), undefined, ['view_flows']);
    const { frame } = await mount();
    expect(frame.shadowRoot!.querySelector('run-investigation')).to.not.exist;
  });

  it('reports a review by its verdict, not by the model thinking aloud', async () => {
    stubFetch(
      execution({
        model_output_summary: 'Let me scroll up. Maybe a marker is expected.',
        trigger_subject_url: 'https://example.com/example/api/pull/7',
        result: {
          review_posted: true,
          review_action: 'request_changes',
          findings_count: 3,
          review_publication: {
            status: 'published',
            review_action: 'request_changes',
          },
        },
      }),
      runCase()
    );
    const { view, frame } = await mount();
    const answer = text(
      frame.shadowRoot!.querySelector('[data-testid="run-answer"]')
    );
    expect(answer).to.contain('Changes requested · 3 findings');
    expect(answer).to.contain('did not store its findings here');
    expect(answer).to.not.contain('scroll up');
    view['selectCaseTab']('output');
    await view.updateComplete;
    const root = view.shadowRoot!;
    expect(text(root.querySelector('[data-testid="reported"]'))).to.not.contain(
      'scroll up'
    );
    expect(
      text(root.querySelector('[data-testid="output-summary"]'))
    ).to.contain('scroll up');
  });

  it('shows the last message of an event log as Markdown, without its markup', async () => {
    const message =
      '**Two** differences\n\n| Item | Count |\n| --- | --- |\n| lamp | 2 |\n\n' +
      '<img src=x onerror=alert(1)>\n\n[bad](javascript:alert(1)) ![pixel](https://example.com/p.png)';
    const log = [
      { type: 'turn.started' },
      {
        type: 'item.completed',
        item: { type: 'command_execution', aggregated_output: 'noise' },
      },
      {
        type: 'item.completed',
        item: { type: 'agent_message', text: message },
      },
    ]
      .map((event) => JSON.stringify(event))
      .join('\n');
    stubFetch(
      execution({ result: null, model_output_summary: log }),
      runCase()
    );
    const { view, frame } = await mount();
    const answer = frame.shadowRoot!.querySelector(
      '[data-testid="run-answer"]'
    )!;
    expect(text(answer.querySelector('strong'))).to.equal('Two');
    expect(answer.querySelectorAll('td')).to.have.length(2);
    expect(text(answer)).not.to.include('noise');
    expect(answer.querySelector('img, script, [onerror]')).to.not.exist;
    expect(answer.querySelector('a[href^="javascript"]')).to.not.exist;
    view['selectCaseTab']('output');
    await view.updateComplete;
    const root = view.shadowRoot!;
    expect(root.querySelector('[data-testid="reported"] strong')).to.exist;
    // The record itself stays readable in full below.
    expect(
      root.querySelector('[data-testid="output-summary"]')!.textContent
    ).to.include('command_execution');
  });

  it('says so when a log holds no final message', async () => {
    stubFetch(
      execution({
        result: null,
        model_output_summary: '{"type":"turn.started"}',
      }),
      runCase()
    );
    const { frame } = await mount();
    const result = text(
      frame.shadowRoot!.querySelector('[data-step="result"]')
    );
    expect(result).to.include('It recorded no final message.');
    expect(result).not.to.include('turn.started');
  });

  it('shows effort, reference and routing receipt above the timeline, once', async () => {
    stubFetch(
      execution({
        effective_requests: [
          { model: 'model-a', reasoning_effort: 'high', request_count: 3 },
        ],
      }),
      runCase()
    );
    const { view } = await mount();
    const root = view.shadowRoot!;
    const line = root.querySelector('[data-testid="run-reference"]')!;
    expect(text(line)).to.contain('Effort sent High');
    expect(line.querySelector('.strip-code')!.textContent).to.equal('exec-1');
    expect(line.querySelector('sl-copy-button')!.value).to.equal('exec-1');
    expect(line.querySelector('execution-routing-receipt')).to.have.property(
      'executionId',
      'exec-1'
    );
    const stream = root.querySelector('.case-run-details')!;
    expect(
      line.compareDocumentPosition(stream) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.be.greaterThan(0);
    expect(root.querySelectorAll('execution-routing-receipt')).to.have.length(
      1
    );
    expect(
      root.querySelectorAll('[data-testid="strip-effort"]')
    ).to.have.length(1);
    expect(root.querySelectorAll('.strip-code')).to.have.length(1);
  });

  it('opens the timeline and details without a recovery request or any write', async () => {
    stubFetch(execution(), runCase());
    const { view } = await mount();
    const details =
      view.shadowRoot!.querySelector<HTMLDetailsElement>('.case-run-details')!;
    details.open = true;
    await view.updateComplete;
    expect(
      fetchStub
        .getCalls()
        .filter((c) => (c.args[1]?.method || 'GET') !== 'GET')
        .map((c) => String(c.args[0]))
    ).to.deep.equal([]);
    expect(details.querySelector('execution-refinalize')).to.exist;
  });

  it('makes no metrics request or unmetered claim for a restricted case', async () => {
    stubFetch(
      execution({ estimated_cost: null }),
      { ...runCase(), cost: null },
      undefined,
      ['view_flows']
    );
    const { view, frame } = await mount();
    expect(
      fetchStub.getCalls().some((c) => String(c.args[0]).endsWith('/metrics'))
    ).to.equal(false);
    expect(text(frame.shadowRoot) + text(view.shadowRoot)).not.to.match(
      /not metered|Open Spend|\$0\.00/i
    );
    expect(text(frame.shadowRoot)).to.contain('Calls');
    expect(text(frame.shadowRoot)).to.contain('4 tool calls');
  });

  it('keeps the run for a return and forgets it once the server refuses it', async () => {
    let refused = false;
    stubFetch(execution(), runCase(), undefined, null, (url, method) =>
      refused && method === 'GET' && url.endsWith('/executions/exec-1')
        ? Promise.resolve(json({ detail: 'Not found' }, 404))
        : null
    );
    const cache = await activate('viewer', ['view_flows', 'view_cost']);
    const kept = (resource: string) =>
      cache.peek({ resource, filters: { id: 'exec-1' } });
    const { view } = await mount();
    await waitUntil(() => kept('run') && kept('run-logs') && kept('run-calls'));
    view.remove();
    expect(kept('run'), 'leaving the page dropped its copy').to.exist;
    refused = true;
    const back = await fixture<FlowExecutionView>(
      html`<flow-execution-view executionId="exec-1"></flow-execution-view>`
    );
    await waitUntil(
      () => !kept('run') && !kept('run-logs') && !kept('run-calls')
    );
    await back.updateComplete;
    expect(text(back.shadowRoot)).not.to.contain('PR reviewer');
  });

  it('keeps nothing of a read that was under way when the price was withheld', async () => {
    stubFetch(execution(), runCase());
    const cache = await activate('viewer', ['view_flows', 'view_cost']);
    const { view } = await mount();
    const query = { resource: 'run-calls', filters: { id: 'exec-1' } };
    await waitUntil(() => cache.peek(query));
    cache.expire('run-calls');
    const held = Promise.withResolvers<unknown>();
    const { refresh } = cache.read(query, () => held.promise);
    view['withholdUsage']();
    held.resolve([{ cost: 4 }]);
    await refresh;
    expect(cache.peek(query)).to.equal(undefined);
  });

  it('replaces the kept run with the live answer', async () => {
    const shown = execution({ status: 'WAITING_FOR_HUMAN', end_time: null });
    stubFetch(shown, runCase({ status: 'WAITING_FOR_HUMAN' }));
    await activate('viewer', ['view_flows', 'view_cost']);
    const first = await mount();
    first.view.remove();
    // Decided, and the run ended, while nobody looked.
    Object.assign(shown, execution({ status: 'SUCCEEDED' }));
    const { view } = await mount();
    await waitUntil(() => view['execution']?.status === 'SUCCEEDED');
  });

  it('does not come back to a wait the person already saw end', async () => {
    let hang = false;
    const shown = execution({ status: 'WAITING_FOR_HUMAN', end_time: null });
    stubFetch(shown, runCase(), undefined, null, (url, method) =>
      hang && method === 'GET' && url.endsWith('/executions/exec-1')
        ? new Promise<Response>(() => {})
        : null
    );
    await activate('viewer', ['view_flows', 'view_cost']);
    const { view } = await mount();
    Object.assign(shown, { status: 'SUCCEEDED' });
    await view['refreshExecutionMetadata']();
    expect(view['execution']?.status).to.equal('SUCCEEDED');
    view.remove();
    hang = true;
    const back = await fixture<FlowExecutionView>(
      html`<flow-execution-view executionId="exec-1"></flow-execution-view>`
    );
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(back['execution']?.status).not.to.equal('WAITING_FOR_HUMAN');
  });

  it('drops the old cost and reloads a still-visible run after revocation', async () => {
    stubFetch(continuation(), runCase());
    await activate('viewer', ['view_flows', 'view_cost']);
    const { view, frame } = await mount();
    await waitUntil(() => text(frame.shadowRoot).includes('Open Spend'));
    expect(text(frame.shadowRoot)).to.contain('$0.19');
    fetchStub.resetHistory();
    await activate('viewer', ['view_flows']);
    const reads = (suffix: string) =>
      fetchStub.getCalls().filter((c) => String(c.args[0]).endsWith(suffix));
    await waitUntil(
      () =>
        reads('/cases/run/exec-1').length === 1 &&
        reads('/executions/exec-1').length === 1 &&
        !view['metadataRefreshRunning'],
      'the restricted case and detail were not reloaded'
    );
    await view.updateComplete;
    await frame.updateComplete;
    expect(view.shadowRoot!.querySelector('work-case')).to.equal(frame);
    expect(frame.heading).to.be.ok;
    expect(text(frame.shadowRoot)).to.contain('Calls');
    expect(text(frame.shadowRoot) + text(view.shadowRoot)).not.to.match(
      /not metered|Open Spend|\$0\.04|Combined usage|52\.6K|\$0\.19/i
    );
    expect(reads('/metrics')).to.be.empty;
  });

  for (const allowed of [false, true]) {
    for (const delivery of [false, true]) {
      const kind = delivery ? 'delivery' : 'portfolio';
      it(`renders ${kind} output with current cost access=${allowed}`, async () => {
        history.replaceState(null, '', '/console/runs/exec-1?tab=output');
        const ordinary = {
          invoice_usd: 12,
          cost: 'label',
          data: [{ usage: 'indoor', refund_usd: 2 }],
          usage: { hours: 5 },
          tool_calls: [{ arguments: { total_tokens: 4, cost_usd: 3 } }],
        };
        const content = delivery
          ? {
              schema: 'preloop.delivery_report/v1',
              budget: { hours: 4 },
              spend: { source: 'gateway', skipped_for_budget: [] },
            }
          : {
              schema: 'preloop.review.portfolio/v1',
              budget: { stopped_after: 'module', ceiling_hit: true },
              projects: [{ lenses: [{ child: { state: 'SUCCEEDED' } }] }],
            };
        const visible = { ...ordinary, ...content };
        const result = {
          ...visible,
          lifetime_cost_usd: 0.1,
          premium_requests: 2,
          token_metadata: { total_tokens: 5 },
          ...(delivery
            ? {
                spend: {
                  ...content.spend,
                  cost_usd: 0,
                  total_tokens: 5,
                  limit_usd: 2,
                },
                report_markdown: 'Gateway spend $0.00',
              }
            : {
                budget: { ...content.budget, max_cost_usd: 2, spent_usd: 0 },
                projects: [
                  { lenses: [{ child: { state: 'SUCCEEDED', cost_usd: 0 } }] },
                ],
              }),
        };
        const original = structuredClone(result);
        stubFetch(
          execution({ result }),
          runCase(),
          undefined,
          allowed ? ['view_flows', 'view_cost'] : ['view_flows']
        );
        const { view } = await mount();
        const tree = () =>
          view.shadowRoot!.querySelector('.output-panel json-tree');
        await waitUntil(tree);
        const expected = allowed ? original : visible;
        expect(tree()).to.have.property('data').that.deep.equals(expected);
        view['handleWebSocketMessage']({
          execution_id: 'exec-1',
          type: 'status_update',
          timestamp: new Date().toISOString(),
          seq: 1,
          payload: { result: { ...result, summary: 'Updated' } },
        });
        await view.updateComplete;
        expect(tree())
          .to.have.property('data')
          .that.deep.equals({ ...expected, summary: 'Updated' });
        expect(result).to.deep.equal(original);
      });
    }
  }

  for (const denial of ['row', 'metrics', 'case']) {
    it(
      'hides usage across a priced case after denial by ' + denial,
      async () => {
        stubFetch(
          execution({
            cost_withheld: denial === 'row',
            result: {
              summary: 'Done',
              cost: 'label',
              response: {
                usage: { cost: 0 },
                choices: [
                  { message: { text: 'OK', usage: { output_tokens: 4 } } },
                ],
              },
            },
          }),
          runCase(denial === 'case' ? { cost: null } : {}),
          undefined,
          ['view_flows', 'view_cost'],
          (url) =>
            denial === 'metrics' && url.endsWith('/metrics')
              ? Promise.resolve(json({}, 403))
              : null
        );
        const { view, frame } = await mount();
        await waitUntil(
          () => !view.shadowRoot!.querySelector('[data-testid="strip-cost"]')
        );
        await frame.updateComplete;
        expect(text(frame.shadowRoot) + text(view.shadowRoot)).not.to.match(
          /Open Spend|40,100|\$0\.04|not metered/i
        );
        expect(text(frame.shadowRoot)).to.include('Calls');
        expect(view['execution']?.result).to.deep.equal({
          summary: 'Done',
          cost: 'label',
          response: { choices: [{ message: { text: 'OK' } }] },
        });
        if (denial === 'row')
          expect(
            fetchStub
              .getCalls()
              .some((c) => String(c.args[0]).endsWith('/metrics'))
          ).to.be.false;
      }
    );
  }

  it('rejects a case response carrying a stale live status', async () => {
    stubFetch(execution(), runCase({ status: 'RUNNING', can_stop: true }));
    const { view, frame } = await mount();
    expect(frame.error).to.equal('Case details could not load.');
    expect(text(view.shadowRoot)).not.to.include('Fix and run again');
    expect(frame.shadowRoot!.querySelector('[data-step="approval"]')).to.not
      .exist;
  });

  it('requires a receipt as well as a verified flag before claiming a review', async () => {
    stubFetch(
      execution({ status: 'SUCCEEDED', error_message: null }),
      runCase({
        status: 'SUCCEEDED',
        publication_verified: true,
        publications: [],
      })
    );
    const { view, frame } = await mount();
    expect(frame.heading).not.to.include('posted');
    expect(text(frame.shadowRoot)).to.include('Review delivery unconfirmed');
    expect(text(view.shadowRoot)).not.to.include('Open review');
  });

  for (const [url, label] of [
    ['https://bitbucket.org/example/demo/pull-requests/4', 'pull request #4'],
    ['https://github.com/example/demo/pull/4', 'pull request #4'],
    ['https://gitlab.com/example/demo/-/merge_requests/4', 'merge request !4'],
  ])
    it(`says a run published ${label} at ${new URL(url).host}`, async () => {
      stubFetch(
        execution({
          status: 'SUCCEEDED',
          error_message: null,
          result: { pr_url: url },
        }),
        runCase({ status: 'SUCCEEDED' })
      );
      const { frame } = await mount();
      const body = text(frame.shadowRoot);
      expect(body).to.include(`Published ${label}`);
      expect(body).not.to.include('Review delivery unconfirmed');
      expect(frame.shadowRoot!.querySelector(`a[href="${url}"]`)).to.exist;
    });

  it('keeps visible activity in place while the gateway read is pending', async () => {
    let finish!: (response: Response) => void;
    const gateway = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    stubFetch(execution(), runCase(), gateway);
    const { view } = await mount();
    const stream = view.shadowRoot!.querySelector('.timeline-stream')!;
    expect(stream.getAttribute('aria-busy')).to.equal('true');
    expect(stream.querySelector('.timeline-row')).to.exist;
    expect(stream.querySelector('.panel-loading,sl-spinner')).not.to.exist;
    const height = stream.getBoundingClientRect().height;
    finish(json({ events: [], source: 'database' }));
    await waitUntil(() => stream.getAttribute('aria-busy') === 'false');
    expect(stream.getBoundingClientRect().height).to.equal(height);
  });

  it('reads a failed run with one chip, the run chain and Fix and run again', async () => {
    stubFetch(execution(), runCase());
    const { view, frame } = await mount();
    expect(frame.heading).to.equal(
      'PR reviewer could not finish on #482 Add idempotency keys'
    );
    expect(frame.chip).to.not.equal('');
    const stream = view.shadowRoot!.querySelector('.timeline-stream')!;
    expect(parseFloat(getComputedStyle(stream).minHeight)).to.be.greaterThan(0);
    expect(stream.querySelector('sl-spinner')).not.to.exist;
    expect(frame.chipTone).to.equal('bad');
    expect(frame.steps.map((step) => step.label)).to.deep.equal([
      'Triggered by',
      'Flow',
      'Calls',
      'Result',
      'Cost',
    ]);
    expect(frame.facts.join(' ')).to.include('est. $0.04');
    const actions = view.shadowRoot!.querySelectorAll(
      'work-case > [slot="actions"]'
    );
    expect(actions).to.have.length(2);
    expect(actions[0]!.textContent!.trim()).to.equal('Run again');
    expect(
      text(frame.shadowRoot!.querySelector('[data-step="cost"]'))
    ).to.include('for this attempt');
    expect(frame.tabs.map((tab) => tab.label)).to.include.members([
      'Timeline',
      'Output',
      'Transcript',
      'Logs',
      'Input',
    ]);
  });

  for (const [category, expected] of [
    ['tracker_auth', 'Fix and run again'],
    ['policy_denied', 'Fix and run again'],
    ['prompt_invalid', 'Fix and run again'],
    ['limit_turns', 'Fix and run again'],
    ['model_transient', 'Run again'],
    ['runner_error', 'Run again'],
    ['unknown', 'Run again'],
  ]) {
    it('offers one primary action for ' + category, async () => {
      stubFetch(
        execution({
          failure_category: category,
          stop_limit:
            category === 'limit_turns'
              ? {
                  key: category,
                  label: 'Turn limit reached',
                  setting: 'max_iterations',
                  allowed: 40,
                  instance_default: false,
                }
              : null,
        }),
        runCase()
      );
      const { view } = await mount();
      const primary = view.shadowRoot!.querySelectorAll(
        'work-case > [slot="actions"][variant="primary"]'
      );
      expect(primary).to.have.length(1);
      expect(primary[0].textContent!.trim()).to.equal(expected);
    });
  }

  it('offers neither action without execute_flows', async () => {
    stubFetch(execution(), runCase(), undefined, ['view_flows']);
    const { view } = await mount();
    expect(text(view.shadowRoot)).not.to.match(/Run again|Fix and run again/);
  });

  it('opens the list confirmation directly with the repeat posting warning', async () => {
    stubFetch(execution(), runCase());
    const { view } = await mount();
    view
      .shadowRoot!.querySelector<HTMLElement>('work-case > [slot="actions"]')!
      .click();
    expect(text((await dialog()).shadowRoot)).to.include(
      'may post its results again'
    );
    expect(view.shadowRoot!.querySelector('run-repair[open]')).not.to.exist;
  });

  it('shows the npm failure instead of its log footer on Cause', async () => {
    const message = 'npm error 404 Not Found - GET https://example.com/package';
    stubFetch(
      execution({
        error_message:
          'npm error A complete log of this run can be found in: debug.log',
      }),
      runCase(),
      undefined,
      null,
      (url) =>
        url.includes('/logs')
          ? Promise.resolve(
              json({
                logs: [
                  {
                    execution_id: 'exec-1',
                    type: 'log',
                    timestamp: new Date().toISOString(),
                    payload: { message },
                  },
                ],
                source: 'database',
              })
            )
          : null
    );
    const { view } = await mount();
    view
      .shadowRoot!.querySelector<HTMLElement>('[data-testid="fix-run"]')!
      .click();
    await waitUntil(() =>
      view
        .shadowRoot!.querySelector('run-repair')
        ?.shadowRoot?.textContent?.includes(message)
    );
  });

  it('opens the repair sheet and runs again only on confirmation', async () => {
    stubFetch(execution(), runCase());
    const { view } = await mount();
    view
      .shadowRoot!.querySelector<HTMLElement>('[data-testid="fix-run"]')!
      .click();
    await waitUntil(() => view.shadowRoot!.querySelector('run-repair[open]'));
    const repair = view.shadowRoot!.querySelector('run-repair')!;
    await repair.updateComplete;
    const dialog = repair.shadowRoot!.querySelector('sl-dialog')!;
    expect(text(dialog)).to.include('The tracker sign-in expired.');
    expect(text(dialog)).to.include('Step 1 of 4');
    expect(text(dialog)).to.include('The failed run stays as it is');
    expect(retries).to.equal(0);
  });

  it('waits for the matching flow before resuming guided repair', async () => {
    history.replaceState({}, '', '/console/runs/exec-1?step=repair');
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    stubFetch(execution(), runCase(), undefined, null, (url) =>
      url.endsWith('/api/v1/flows/flow-1') ? pending : null
    );
    const { view } = await mount();
    const open = () => view.shadowRoot!.querySelector('run-repair[open]');
    expect(open()).not.to.exist;
    finish(json({ id: 'flow-1', name: 'PR reviewer', is_enabled: true }));
    await waitUntil(open);
    expect(location.search).to.equal('');
    expect(retries).to.equal(0);
  });

  it('links repair to the selected tracker and returns to this case without retrying', async () => {
    stubFetch(
      execution({
        trigger_event_details: {
          tracker_id: 'selected',
          project_id: 'project-1',
        },
      }),
      runCase()
    );
    const { view } = await mount();
    const repair = view.shadowRoot!.querySelector('run-repair')!;
    const query = new URL(repair.signinHref, location.origin).searchParams;
    expect(query.get('edit')).to.equal('selected');
    expect(query.get('project')).to.equal('project-1');
    const back = new URL(query.get('returnTo')!, location.origin);
    expect(back.pathname).to.equal('/console/runs/exec-1');
    expect(back.searchParams.get('step')).to.equal('repair');
    expect(back.searchParams.get('project')).to.equal('project-1');
    expect(retries).to.equal(0);
  });

  it('reports an authorized metered zero with full coverage', async () => {
    stubFetch(
      execution({ estimated_cost: 0 }),
      runCase({ cost: { ...runCase().cost!, estimated_cost: 0 } })
    );
    const { frame } = await mount();
    expect(
      text(frame.shadowRoot!.querySelector('[data-step="cost"]'))
    ).to.include('$0.00');
    expect(
      fetchStub.getCalls().filter((c) => String(c.args[0]).endsWith('/metrics'))
    ).to.have.length(1);
  });

  for (const [result, message] of [
    ['', 'No tracker change confirmed'],
    ['&trackerId=selected', 'Tracker updated'],
    ['&trackerId=different', 'original destination'],
  ] as const) {
    it('returns to repair for a tracker callback with ' + message, async () => {
      history.replaceState(
        {},
        '',
        '/console/runs/exec-1?tab=logs&step=repair&project=project-1' +
          result +
          '#event'
      );
      stubFetch(
        execution({
          trigger_event_details: {
            tracker_id: 'selected',
            project_id: 'project-1',
          },
        }),
        runCase()
      );
      const { view } = await mount();
      const repair = view.shadowRoot!.querySelector('run-repair')!;
      await waitUntil(() => text(repair.shadowRoot).includes(message));
      expect(text(repair.shadowRoot)).to.include('Recheck');
      expect(location.search + location.hash).to.equal('?tab=logs#event');
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).endsWith('/repair'))
      ).to.be.false;
      expect(retries).to.equal(0);
    });
  }

  it('marks a partial price and never says posted without a receipt', async () => {
    stubFetch(
      execution({ status: 'SUCCEEDED', error_message: null }),
      runCase({
        status: 'SUCCEEDED',
        cost: { ...runCase().cost!, partial: true, unpriced_requests: 2 },
      })
    );
    const { frame } = await mount();
    expect(frame.heading).to.equal(
      'PR reviewer finished on #482 Add idempotency keys'
    );
    expect(frame.facts.join(' ')).to.include('(partial)');
    expect(text(frame.shadowRoot)).to.include('2 requests unpriced');
    expect(text(frame.shadowRoot)).to.include('Review delivery unconfirmed.');
  });

  it('links the publishing run beside the trigger without a retry', async () => {
    stubFetch(
      continuation(),
      runCase({ retry_kind: 'manual_repair', owner: null })
    );
    const { frame, view } = await mount();
    const trigger = frame.shadowRoot!.querySelector('[data-step="triggered"]')!;
    const link = trigger.querySelector<HTMLAnchorElement>(
      '[data-testid="resume-of-link"]'
    );
    expect(link?.getAttribute('href')).to.equal('/console/runs/' + original);
    expect(text(trigger)).to.contain('Continuation of');
    expect(text(trigger)).to.match(/Combined.*52\.6K tokens.*\$0\.19/);
    expect(text(trigger)).not.to.contain('$0.04');
    expect(
      text(frame.shadowRoot!.querySelector('[data-step="cost"]'))
    ).to.contain('$0.04 for this attempt');
    expect(view.shadowRoot!.querySelector('.case-attempts')).not.to.exist;
    expect(text(view.shadowRoot!.querySelector('[slot="actions"]'))).to.equal(
      'Retry run'
    );
    expect(retries).to.equal(0);
  });

  it('keeps continuation and retry links separate with an unpriced chain', async () => {
    const data = runCase();
    data.attempts.push({
      ...data.attempts[0]!,
      id: 'previous',
      href: '/console/runs/previous',
      relation: 'retried',
    });
    stubFetch(
      continuation({ resume_totals: { ...combined, estimated_cost: null } }),
      data
    );
    const { frame, view } = await mount();
    const trigger = frame.shadowRoot!.querySelector('[data-step="triggered"]')!;
    expect(trigger.querySelector('a[href="/console/runs/previous"]')).to.exist;
    expect(trigger.querySelector('a[href="/console/runs/' + original + '"]')).to
      .exist;
    expect(text(trigger)).to.match(/52\.6K tokens.*[Cc]ost unavailable/);
    expect(text(trigger)).not.to.include('$0');
    expect(
      view.shadowRoot!.querySelector('.case-attempts')!.querySelectorAll('a')
    ).to.have.length(2);
  });

  it('shows combined usage on the publishing run without linking to itself', async () => {
    stubFetch(
      execution({
        continuation_navigation: {
          original_execution_id: 'exec-1',
          follow_ups: [],
        },
        resume_totals: combined,
      }),
      runCase()
    );
    const { frame } = await mount();
    const trigger = frame.shadowRoot!.querySelector('[data-step="triggered"]')!;
    expect(text(trigger)).to.match(/Combined.*52\.6K tokens.*\$0\.19/);
    expect(trigger.querySelector('[data-testid="resume-of-link"]')).not.to
      .exist;
  });

  for (const restriction of ['permission', 'detail', 'case']) {
    it(
      'keeps continuation navigation without usage on ' +
        restriction +
        ' denial',
      async () => {
        stubFetch(
          continuation({ cost_withheld: restriction === 'detail' }),
          runCase(restriction === 'case' ? { cost: null } : {}),
          undefined,
          restriction === 'permission'
            ? ['view_flows']
            : ['view_flows', 'view_cost']
        );
        const { frame } = await mount();
        const trigger = frame.shadowRoot!.querySelector(
          '[data-step="triggered"]'
        )!;
        expect(
          trigger.querySelector('a[href="/console/runs/' + original + '"]')
        ).to.exist;
        expect(text(trigger)).not.to.match(/Combined|tokens|\$/);
      }
    );
  }

  it('drops continuation data when the visible detail loses its publisher', async () => {
    const row = { ...continuation(), resume_totals: { estimated_cost: null } };
    stubFetch(row, runCase());
    const { frame, view } = await mount();
    const trigger = frame.shadowRoot!.querySelector('[data-step="triggered"]')!;
    expect(trigger.querySelector('[data-testid="resume-of-link"]')).to.exist;
    expect(text(trigger)).not.to.match(/0 tokens|\$0/);
    Object.assign(row, {
      resume_of: null,
      resume_totals: null,
      continuation_navigation: null,
      parent_execution_id: original,
    });
    await view.fetchExecution();
    await view.updateComplete;
    const current = view.shadowRoot!.querySelector('work-case')!;
    await current.updateComplete;
    expect(text(current.shadowRoot)).to.contain('Triggered by');
    expect(text(current.shadowRoot)).not.to.match(/Continuation|Combined/);
    expect(current.shadowRoot!.querySelector('a[href*="' + original + '"]')).not
      .to.exist;
  });

  it('does not project a hidden or inconsistent publisher from trigger data', async () => {
    stubFetch(continuation({ resume_of: null }), runCase());
    const { frame } = await mount();
    const trigger = frame.shadowRoot!.querySelector('[data-step="triggered"]')!;
    expect(trigger.querySelector('a[href*="' + original + '"]')).not.to.exist;
    expect(text(trigger)).not.to.match(/Continuation|Combined/);
  });

  it('does not turn a missing chain measurement into a free run', async () => {
    stubFetch(
      continuation({ resume_totals: { total_tokens: 0, estimated_cost: 0 } }),
      runCase()
    );
    const { frame } = await mount();
    const trigger = frame.shadowRoot!.querySelector('[data-step="triggered"]')!;
    expect(text(trigger)).to.match(/Tokens unavailable.*Cost unavailable/);
    expect(text(trigger)).not.to.match(/0 tokens|\$0/);
  });

  it('marks a known partial chain estimate', async () => {
    stubFetch(continuation({ cost_is_partial: true }), runCase());
    const { frame } = await mount();
    expect(
      text(frame.shadowRoot!.querySelector('[data-step="triggered"]'))
    ).to.contain('$0.19 (partial)');
  });

  it('omits a conflicting continuation target and its amounts', async () => {
    stubFetch(
      continuation({ resume_of: '13572468-aaaa-4000-8000-000000000002' }),
      runCase()
    );
    const { frame } = await mount();
    expect(
      text(frame.shadowRoot!.querySelector('[data-step="triggered"]'))
    ).not.to.match(/Continuation|Combined/);
    expect(frame.shadowRoot!.querySelector('[data-testid="resume-of-link"]'))
      .not.to.exist;
  });

  it('targets the failed status from View failures', async () => {
    stubFetch(execution(), runCase());
    const { view } = await mount();
    const link = [
      ...view.shadowRoot!.querySelectorAll('.case-side-buttons sl-button'),
    ].find((button) => text(button).trim() === 'View failures');
    expect(link?.getAttribute('href')).to.equal('/console/runs?status=failed');
  });

  it('links retry attempts both ways', async () => {
    stubFetch(
      execution(),
      runCase({
        attempts: [
          ...runCase().attempts,
          {
            id: 'exec-0',
            status: 'FAILED',
            started_at: null,
            ended_at: null,
            estimated_cost: 0.03,
            relation: 'retried',
            href: '/console/runs/exec-0',
          },
          {
            id: 'exec-2',
            status: 'SUCCEEDED',
            started_at: null,
            ended_at: null,
            estimated_cost: 0.05,
            relation: 'retry',
            href: '/console/runs/exec-2',
          },
        ],
      })
    );
    const { view, frame } = await mount();
    expect(
      text(frame.shadowRoot!.querySelector('[data-step="triggered"]'))
    ).not.to.match(/Continuation|Combined/);
    const attempts = view.shadowRoot!.querySelector(
      '[data-testid="case-attempts"]'
    )!;
    const hrefs = [...attempts.querySelectorAll('a')].map((a) =>
      a.getAttribute('href')
    );
    expect(hrefs).to.deep.equal([
      '/console/runs/exec-1',
      '/console/runs/exec-0',
      '/console/runs/exec-2',
    ]);
  });

  it('opens the tab named in the link and keeps the choice in the address', async () => {
    history.replaceState(null, '', '/console/runs/exec-1?tab=logs');
    stubFetch(execution(), runCase());
    const { view, frame } = await mount();
    expect(frame.tab).to.equal('logs');
    expect(frame.shadowRoot!.querySelector('.chain')).not.to.exist;
    frame.dispatchEvent(
      new CustomEvent('case-tab', {
        detail: { tab: 'transcript' },
        bubbles: true,
        composed: true,
      })
    );
    await view.updateComplete;
    expect(new URL(location.href).searchParams.get('tab')).to.equal(
      'transcript'
    );
  });

  it('Inspect model reply opens the transcript', async () => {
    history.replaceState(null, '', '/console/runs/exec-1?tab=timeline');
    stubFetch(execution(), runCase());
    const { view, frame } = await mount();
    frame
      .shadowRoot!.querySelector<HTMLElement>(
        '[data-step="calls"] sl-button.inspect'
      )!
      .click();
    await view.updateComplete;
    expect(new URL(location.href).searchParams.get('tab')).to.equal(
      'transcript'
    );
  });

  it('offers one way to stop a run, in the header', async () => {
    stubFetch(
      execution({ status: 'RUNNING', end_time: null }),
      runCase({ status: 'RUNNING', can_stop: true, can_retry: false })
    );
    const { view } = await mount();
    const menu = view.shadowRoot!.querySelector(
      '.case-more resource-actions'
    ) as HTMLElement & { actions: { id: string }[] };
    expect(text(view.shadowRoot!.querySelector('[slot=actions]'))).to.include(
      'Stop'
    );
    expect(menu.actions.map((a) => a.id)).to.include('view-flow');
    expect(menu.actions.map((a) => a.id)).not.to.include('cancel');
  });

  it('keeps Stop out of the menu when the selected case denies it', async () => {
    stubFetch(
      execution({ status: 'RUNNING', end_time: null }),
      runCase({ status: 'RUNNING', can_stop: false, can_retry: false })
    );
    const { view } = await mount();
    const menu = view.shadowRoot!.querySelector(
      '.case-more resource-actions'
    ) as HTMLElement & { actions: { id: string }[] };
    expect(menu.actions.map((a) => a.id)).not.to.include('cancel');
    expect(
      text(view.shadowRoot!.querySelector('[slot=actions]'))
    ).not.to.include('Stop');
  });

  it('discards a held retry when live status changes before confirmation', async () => {
    stubFetch(execution(), runCase());
    const { view } = await mount();
    await waitUntil(() => view.canRetry(), 'retry needs the matching flow');
    const settled = sinon.spy();
    const pending = view.retryExecution().finally(settled);
    const host = await dialog();
    const confirm = host.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid=confirm-dialog-confirm]'
    )!;
    view['handleWebSocketMessage']({
      type: 'status_update',
      execution_id: 'exec-1',
      payload: { status: 'RUNNING' },
    });
    await view.updateComplete;
    confirm.click();
    await waitUntil(() => settled.called, 'retry did not settle');
    await pending;
    expect(retries).to.equal(0);
  });

  it('offers Stop while running and says when nothing has reported yet', async () => {
    stubFetch(
      execution({ status: 'RUNNING', end_time: null, error_message: null }),
      runCase({ status: 'RUNNING', can_stop: true, can_retry: false })
    );
    const { view, frame } = await mount();
    const primary = view.shadowRoot!.querySelector(
      'work-case > [slot="actions"]'
    )!;
    expect(primary.textContent!.trim()).to.equal('Stop');
    expect(frame.heading).to.include('is running');
  });

  it('keeps Open conversation for a run started from a conversation', async () => {
    stubFetch(
      execution({ trigger_event_details: { _conversation_id: 'conv-1' } }),
      runCase()
    );
    const { view } = await mount();
    expect(
      view
        .shadowRoot!.querySelector('[data-testid="open-conversation"]')!
        .getAttribute('href')
    ).to.equal('/console/flow-conversations/conv-1/talk');
  });

  it('renders a successful mixed-case response and enables run actions', async () => {
    stubFetch(execution({ id: 'EXEC-1' }), runCase());
    const { frame, view } = await mount();
    expect(frame.error).to.equal('');
    expect(text(frame.shadowRoot)).to.include('Open Spend');
    expect(
      view
        .shadowRoot!.querySelector('work-case > [slot="actions"]')
        ?.textContent?.trim()
    ).to.equal('Run again');
  });

  it('requests a failed run case even with a mixed-case route id', async () => {
    stubFetch(execution({ id: 'EXEC-1', status: 'FAILED' }), 500);
    const { frame } = await mount();
    expect(frame.error).to.equal('Case details could not load.');
    expect(
      fetchStub
        .getCalls()
        .filter((c) => String(c.args[0]).endsWith('/cases/run/exec-1'))
    ).to.have.length(1);
    expect(frame.shadowRoot!.textContent).to.include('Retry');
  });

  it('keeps the run when the case read fails', async () => {
    stubFetch(execution(), 500);
    document.title = 'Previous page';
    const { frame } = await mount();
    expect(document.title).to.equal(pageTitle('Run case'));
    // The same words as the session case; a failed read never blames access.
    expect(frame.error).to.equal('Case details could not load.');
    expect(text(frame.shadowRoot)).to.include('the case record did not load');
    expect(text(frame.shadowRoot)).not.to.include('visible to you');
    expect(text(frame.shadowRoot)).not.to.include('Checking how long');
    expect(frame.heading).to.include('PR reviewer');
  });

  describe('native review recovery', () => {
    let recoverReply: () => Promise<Response>;
    let recoveries = 0;
    let opened: string[] = [];

    function recoverable(overrides: Record<string, unknown> = {}) {
      return execution({
        status: 'ERROR',
        native_review_recoverable: true,
        ...overrides,
      });
    }

    function stubRecovery(
      exec: Record<string, unknown>,
      data: RunCase,
      permissions: string[] | null = null,
      flow: Record<string, unknown> | null = null
    ): void {
      recoveries = 0;
      opened = [];
      recoverReply = async () =>
        json({ id: 'exec-9', flow_id: 'flow-1', status: 'PENDING' });
      stubFetch(exec, data, undefined, permissions, (url) => {
        if (url.endsWith('/recover-native-review')) {
          recoveries++;
          return recoverReply();
        }
        if (flow && url.endsWith('/api/v1/flows/flow-1'))
          return Promise.resolve(json(flow));
        return null;
      });
    }

    async function mountRecovery() {
      const mounted = await mount();
      sinon
        .stub(
          mounted.view as unknown as { openRecoveredRun(id: string): void },
          'openRecoveredRun'
        )
        .callsFake((id: string) => {
          opened.push(id);
        });
      await waitUntil(() =>
        mounted.view.shadowRoot!.querySelector('[data-testid="recover-review"]')
      );
      return mounted;
    }

    function recoverButton(view: FlowExecutionView): HTMLElement & {
      loading: boolean;
      disabled: boolean;
    } {
      return view.shadowRoot!.querySelector('[data-testid="recover-review"]')!;
    }

    async function answer(confirm: boolean): Promise<void> {
      const host = await dialog();
      host
        .shadowRoot!.querySelector<HTMLElement>(
          confirm
            ? '[data-testid="confirm-dialog-confirm"]'
            : 'sl-button.cancel'
        )!
        .click();
    }

    it('offers Recover review as the primary on a read-only review that cannot retry', async () => {
      stubRecovery(recoverable(), runCase({ status: 'ERROR' }));
      const { view } = await mountRecovery();
      const button = recoverButton(view);
      expect(button.getAttribute('slot')).to.equal('actions');
      expect(button.textContent!.trim()).to.equal('Recover review');
      // Never the ordinary retry under another name.
      expect(text(view.shadowRoot)).not.to.include('Fix and run again');
      expect(
        view.shadowRoot!.querySelectorAll('[data-testid="recover-review"]')
      ).to.have.length(1);
      expect(text(view.shadowRoot)).not.to.include('Recover GitHub App review');
    });

    it('offers no Fix and run again on a read-only review', async () => {
      stubRecovery(
        recoverable({ status: 'FAILED' }),
        runCase({ status: 'FAILED' }),
        null,
        {
          id: 'flow-1',
          name: 'PR reviewer',
          git_clone_config: { publication_mode: 'read_only' },
        }
      );
      const { view } = await mountRecovery();
      await waitUntil(
        () => recoverButton(view).getAttribute('slot') === 'actions',
        'recovery did not become the primary'
      );
      expect(text(view.shadowRoot)).to.include(
        'This read-only review requires'
      );
      expect(text(view.shadowRoot)).not.to.include('Fix and run again');
    });

    it('keeps Fix and run again primary and recovery beside it when both apply', async () => {
      stubRecovery(
        recoverable({ status: 'FAILED', failure_category: 'tracker_auth' }),
        runCase({ status: 'FAILED' })
      );
      const { view } = await mountRecovery();
      const primary = view.shadowRoot!.querySelector(
        'work-case > [slot="actions"]'
      )!;
      expect(primary.textContent!.trim()).to.equal('Fix and run again');
      expect(recoverButton(view).closest('.case-side-buttons')).to.exist;
    });

    for (const [why, exec, permissions] of [
      ['without edit rights', recoverable(), ['view_flows', 'execute_flows']],
      [
        'when the server says not eligible',
        recoverable({ native_review_recoverable: false }),
        null,
      ],
      ['on a succeeded run', recoverable({ status: 'SUCCEEDED' }), null],
    ] as const) {
      it(`hides recovery ${why}`, async () => {
        stubRecovery(
          exec as Record<string, unknown>,
          runCase({ status: String((exec as { status: string }).status) }),
          permissions as string[] | null
        );
        const { view } = await mount();
        await view.updateComplete;
        expect(view.shadowRoot!.querySelector('[data-testid="recover-review"]'))
          .not.to.exist;
        expect(text(view.shadowRoot)).not.to.include(
          'Recover GitHub App review'
        );
      });
    }

    it('asks honestly, posts once for repeated clicks and opens the new run', async () => {
      stubRecovery(recoverable(), runCase({ status: 'ERROR' }));
      const { view } = await mountRecovery();
      const button = recoverButton(view);
      button.click();
      button.click();
      const host = await dialog();
      const words = text(host.shadowRoot);
      expect(words).to.include(
        'Start a fresh review of the original pull request candidate?'
      );
      expect(words).to.include('This is not a retry of this run.');
      expect(words).to.include('nothing runs');
      let release!: () => void;
      const gate = new Promise<void>((resolve) => (release = resolve));
      recoverReply = async () => {
        await gate;
        return json({ id: 'exec-9', flow_id: 'flow-1', status: 'PENDING' });
      };
      await answer(true);
      await waitUntil(() => recoveries === 1);
      await view.updateComplete;
      expect(recoverButton(view).loading).to.be.true;
      recoverButton(view).click();
      release();
      await waitUntil(() => opened.length === 1);
      expect(opened).to.deep.equal(['exec-9']);
      expect(recoveries).to.equal(1);
      expect(retries).to.equal(0);
    });

    it('sends nothing on cancel and returns focus to the button', async () => {
      stubRecovery(recoverable(), runCase({ status: 'ERROR' }));
      const { view } = await mountRecovery();
      const button = recoverButton(view);
      button.focus();
      button.click();
      await answer(false);
      await waitUntil(() => !recoverButton(view).disabled);
      expect(recoveries).to.equal(0);
      expect(opened).to.deep.equal([]);
      await waitUntil(
        () => view.shadowRoot!.activeElement === recoverButton(view),
        'focus did not return to Recover review'
      );
    });

    it('shows a refusal, stays on the run and re-reads eligibility', async () => {
      stubRecovery(recoverable(), runCase({ status: 'ERROR' }));
      const { view } = await mountRecovery();
      recoverReply = async () =>
        json(
          {
            detail:
              'The original pull request candidate is no longer open and unchanged on GitHub.',
          },
          409
        );
      const reads = () =>
        fetchStub
          .getCalls()
          .filter((c) => String(c.args[0]).endsWith('/flows/executions/exec-1'))
          .length;
      const before = reads();
      recoverButton(view).click();
      await answer(true);
      await waitUntil(() => recoveries === 1);
      await waitUntil(() => reads() > before, 'eligibility was not re-read');
      await waitUntil(() => !recoverButton(view).disabled);
      expect(opened).to.deep.equal([]);
      const toast = [...document.querySelectorAll('sl-alert')].map((a) =>
        text(a)
      );
      expect(toast.join(' ')).to.include('no longer open and unchanged');
    });

    it('reads a credential refusal object as words', async () => {
      stubRecovery(recoverable(), runCase({ status: 'ERROR' }));
      const { view } = await mountRecovery();
      recoverReply = async () =>
        json({ detail: { message: 'The model key was rejected.' } }, 409);
      recoverButton(view).click();
      await answer(true);
      await waitUntil(() =>
        [...document.querySelectorAll('sl-alert')].some((a) =>
          text(a).includes('The model key was rejected.')
        )
      );
      expect(
        [...document.querySelectorAll('sl-alert')].some((a) =>
          text(a).includes('[object Object]')
        )
      ).to.be.false;
    });

    it('drops the control when the server refuses for access', async () => {
      stubRecovery(recoverable(), runCase({ status: 'ERROR' }));
      const { view } = await mountRecovery();
      recoverReply = async () => json({ detail: 'Not allowed.' }, 403);
      recoverButton(view).click();
      await answer(true);
      await waitUntil(
        () => !view.shadowRoot!.querySelector('[data-testid="recover-review"]'),
        'recovery stayed after access was lost'
      );
      expect(opened).to.deep.equal([]);
    });

    it('does not post when access is lost while asking', async () => {
      stubRecovery(recoverable(), runCase({ status: 'ERROR' }));
      await activate('editor', ['view_flows', 'edit_flows', 'execute_flows']);
      const { view } = await mountRecovery();
      recoverButton(view).click();
      const host = await dialog();
      const oldConfirm = host.shadowRoot!.querySelector<HTMLElement>(
        '[data-testid="confirm-dialog-confirm"]'
      )!;
      await activate('editor', ['view_flows']);
      await waitUntil(
        () =>
          !host.shadowRoot!.querySelector('sl-dialog[open]') &&
          view['recovery'] === 'idle',
        'the question outlived the access'
      );
      expect(view.shadowRoot!.querySelector('work-case')?.heading).to.be.ok;
      expect(recoverButton(view)).not.to.exist;
      oldConfirm.click();
      await view.updateComplete;
      expect(recoveries).to.equal(0);
      expect(opened).to.deep.equal([]);
    });

    it('does not post for a run the page has moved away from', async () => {
      stubRecovery(recoverable(), runCase({ status: 'ERROR' }));
      const { view } = await mountRecovery();
      recoverButton(view).click();
      const host = await dialog();
      const oldConfirm = host.shadowRoot!.querySelector<HTMLElement>(
        '[data-testid="confirm-dialog-confirm"]'
      )!;
      view.executionId = 'exec-other';
      await waitUntil(() => !host.shadowRoot!.querySelector('sl-dialog[open]'));
      oldConfirm.click();
      await view.updateComplete;
      expect(recoveries).to.equal(0);
      expect(opened).to.deep.equal([]);
    });

    it('hands only the recovered run id to the navigation seam', async () => {
      stubRecovery(recoverable(), runCase({ status: 'ERROR' }));
      const { view } = await mountRecovery();
      recoverButton(view).click();
      await answer(true);
      await waitUntil(() => opened.length === 1);
      // The seam receives the id; the page builds a run-case address.
      expect(opened[0]).to.equal('exec-9');
    });
  });

  it('keeps Run again on a succeeded case for a person who may execute', async () => {
    stubFetch(
      execution({ status: 'SUCCEEDED', error_message: null }),
      runCase({ status: 'SUCCEEDED' })
    );
    const { view } = await mount();
    const actions = view.shadowRoot!.querySelector(
      '.case-more resource-actions'
    ) as (HTMLElement & { actions: { id: string; label: string }[] }) | null;
    expect(actions!.actions.map((a) => a.label)).to.include('Run again');
  });

  it('keeps Retry run on an ERROR case and drops it without execute rights', async () => {
    stubFetch(
      execution({ status: 'ERROR' }),
      runCase({ status: 'ERROR', can_retry: false }),
      undefined,
      ['view_flows']
    );
    const { view } = await mount();
    const actions = view.shadowRoot!.querySelector(
      '.case-more resource-actions'
    ) as HTMLElement & { actions: { id: string }[] };
    expect(actions.actions.map((a) => a.id)).not.to.include('retry');
    expect(text(view.shadowRoot)).not.to.include('Fix and run again');
  });

  it('asks for the case and the timeline beside the run, and for each thing once', async () => {
    const run = Promise.withResolvers<Response>();
    const seen: string[] = [];
    stubFetch(execution(), runCase(), undefined, null, (url, method) => {
      if (method === 'GET') seen.push(url.split('/api/v1')[1] ?? url);
      return url.endsWith('/flows/executions/exec-1') ? run.promise : null;
    });
    await activate('reader', ['view_flows', 'view_cost']);
    const mounting = mount();
    const first = (part: string) => (url: string) => url.includes(part);
    await waitUntil(
      () =>
        seen.includes('/cases/run/exec-1') &&
        seen.some(first('/exec-1/logs')) &&
        seen.some(first('/exec-1/gateway-events'))
    );
    run.resolve(json(execution()));
    const { view } = await mounting;
    await waitUntil(() =>
      view.shadowRoot!.querySelector('execution-records-card')
    );
    await waitUntil(() => seen.some((url) => url.endsWith('/evidence-status')));
    await new Promise((resolve) => setTimeout(resolve, 100));
    const times = (end: string) =>
      seen.filter((url) => url.endsWith(end)).length;
    expect(times('/cases/run/exec-1')).to.equal(1);
    expect(seen.filter(first('/exec-1/logs')).length).to.equal(1);
    expect(seen.filter(first('/exec-1/gateway-events')).length).to.equal(1);
    // The stub refuses the first, so the card asks once more for itself.
    expect(times('/evidence-status')).to.equal(2);
  });

  it('shares the evidence status with the records card', async () => {
    let reads = 0;
    stubFetch(execution(), runCase(), undefined, null, (url) =>
      url.endsWith('/evidence-status')
        ? (reads++,
          Promise.resolve(
            json({ execution_id: 'exec-1', status: 'not_retained' })
          ))
        : null
    );
    const { view } = await mount();
    const card = () =>
      view.shadowRoot!.querySelector('execution-records-card')?.shadowRoot;
    await waitUntil(() => card()?.querySelector('.facts'));
    expect(reads).to.equal(1);
  });
});
