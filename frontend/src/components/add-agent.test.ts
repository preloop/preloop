/**
 * Add an agent: identity, tools, review, create and first-use verification
 * against the scoped setup API. Synthetic ids only; every request is answered
 * by a local stub and no secret is a real credential.
 */
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './add-agent';
import './step-up-dialog';
import type { StepUpDialog } from './step-up-dialog';
import { memberToken } from '../test-helpers/member-token';
import type { AddAgent } from './add-agent';
import { FIRST_USE_POLL_MS, reviewSamples } from './add-agent';
import { ConsoleReadCache } from '../console-read-cache';
import type { ConsoleSession } from '../console-session';
import { selectableTools } from '../services/agent-access';

type Json = Record<string, unknown>;

const SERVER = '11111111-1111-4111-8111-111111111111';
const OTHER = '22222222-2222-4222-8222-222222222222';
const FLOW = '33333333-3333-4333-8333-333333333333';
const ME = '44444444-4444-4444-8444-444444444444';
const AGENT = '55555555-5555-4555-8555-555555555555';
const CRED = '66666666-6666-4666-8666-666666666666';
const CRED2 = '77777777-7777-4777-8777-777777777777';
const CASE = '88888888-8888-4888-8888-888888888888';
const REVISION = 'a'.repeat(64);
/** A stand-in that only looks like a key. Never a real credential. */
const FAKE_KEY = 'synthetic-one-time-value';
const FAKE_KEY_2 = 'synthetic-replacement-value';
const FAKE_SERVICE = 'synthetic-service-secret';

const TOOLS = [
  {
    name: 'Read customer',
    source: 'mcp',
    source_id: SERVER,
    source_name: 'Billing',
    upstream_name: 'read_customer',
    read_only_hint: true,
  },
  {
    name: 'Update ticket',
    source: 'mcp',
    source_id: OTHER,
    source_name: 'Tickets',
    upstream_name: 'update_ticket',
    read_only_hint: false,
  },
  {
    name: 'Purge cache',
    source: 'mcp',
    source_id: OTHER,
    source_name: 'Tickets',
    upstream_name: 'purge_cache',
  },
  { name: 'search_issues', source: 'builtin' },
];

function preview(outcome: string): Json {
  return {
    outcome,
    scope: 'proposed',
    controlling: null,
    stages: [],
    assignments: [],
    credential: {},
    approval_route: null,
    unknowns: [],
  };
}

function review(overrides: Json = {}): Json {
  return {
    revision: REVISION,
    can_create: true,
    read_only: true,
    selection_name: 'Support agent tools',
    providers: [
      {
        server_id: SERVER,
        server_name: 'Billing',
        mode: 'shared',
        auth_type: 'bearer',
      },
    ],
    service_server_ids: [],
    workflow: null,
    samples: [
      {
        tool_id: `${SERVER}/read_customer`,
        reason: 'read',
        before: preview('blocked'),
        preview: preview('allowed'),
      },
      {
        tool_id: `${OTHER}/update_ticket`,
        reason: 'write',
        before: preview('blocked'),
        preview: preview('blocked'),
      },
    ],
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

interface Call {
  method: string;
  url: string;
  body: Json | null;
}

let calls: Call[];
let handlers: Record<string, (call: Call) => Response | Promise<Response>>;

function route(call: Call): Response | Promise<Response> {
  const path = new URL(call.url, location.origin).pathname;
  const key = `${call.method} ${path}`;
  for (const [pattern, handler] of Object.entries(handlers))
    if (key === pattern || key.startsWith(pattern + '?')) return handler(call);
  if (path.endsWith('/users/me') || path.endsWith('/profile'))
    return json({ id: ME, email: 'jane@example.com' });
  if (path.endsWith('/tools')) return json(TOOLS);
  if (path.endsWith('/tool-sets/callers'))
    return json([
      {
        kind: 'users',
        id: ME,
        user_id: ME,
        name: 'Jane Doe',
        tool_set_id: null,
      },
    ]);
  if (path.endsWith('/console/rules/directory'))
    return json({ items: [{ id: FLOW, name: 'Support approvals' }] });
  return json({}, 404);
}

function session(permissions: string[]): ConsoleSession {
  return {
    enabled: true,
    permissions,
    cache: new ConsoleReadCache({
      account: 'acct-1',
      scope: 'own',
      person: 'p',
      effectivePerson: 'p',
      accessRevision: '1',
    }),
  };
}

const ALL = [
  'manage_own_agents',
  'manage_agents',
  'view_tools',
  'manage_tools',
  'view_approvals',
  'view_users',
];

async function mount(permissions = ALL): Promise<AddAgent> {
  const el = await fixture<AddAgent>(
    html`<add-agent .session=${session(permissions)}></add-agent>`
  );
  el.confirm = async () => true;
  return el;
}

const $ = <T extends Element = HTMLElement>(el: AddAgent, selector: string) =>
  el.shadowRoot!.querySelector<T>(selector);

function primary(el: AddAgent): HTMLElement & { disabled: boolean } {
  return $(el, '[data-primary]') as HTMLElement & { disabled: boolean };
}

async function type(el: AddAgent, selector: string, value: string) {
  const input = $(el, selector) as HTMLInputElement;
  input.value = value;
  input.dispatchEvent(new Event('input'));
  await el.updateComplete;
}

async function check(el: AddAgent, selector: string) {
  const input = $(el, selector) as HTMLInputElement;
  input.checked = true;
  input.dispatchEvent(new Event('change'));
  await el.updateComplete;
}

async function toReview(el: AddAgent, writes = false): Promise<void> {
  await waitUntil(() => $(el, 'input[name="display_name"]'), 'identity');
  await type(el, 'input[name="display_name"]', 'support-agent');
  primary(el).click();
  await waitUntil(() => $(el, '[data-list="reads"]'), 'tools');
  await check(el, `[data-tool="${SERVER}/read_customer"]`);
  if (writes) {
    await check(el, '[data-allow-writes]');
    await check(el, `[data-tool="${OTHER}/update_ticket"]`);
    const select = $(el, 'select[name="workflow"]') as HTMLSelectElement;
    await waitUntil(() => select.options.length > 1, 'workflows');
    select.value = FLOW;
    select.dispatchEvent(new Event('change'));
    await el.updateComplete;
  }
  primary(el).click();
  await waitUntil(() => $(el, '[data-review-sentence]'), 'review');
}

function sent(method: string, fragment: string): Call[] {
  return calls.filter((c) => c.method === method && c.url.includes(fragment));
}

describe('add-agent', () => {
  let fetchStub: sinon.SinonStub;
  let logs: sinon.SinonSpy[];

  beforeEach(() => {
    sessionStorage.clear();
    localStorage.setItem('accessToken', 'test-token');
    // A reopenable check lives in the address; start each test without one.
    const url = new URL(location.href);
    url.searchParams.delete('operation');
    history.replaceState(history.state, '', url);
    calls = [];
    handlers = {
      'POST /api/v1/account/agents/with-access/preview': () => json(review()),
      'POST /api/v1/account/agents/with-access': (call) =>
        json({
          operation_id: call.body!.operation_id,
          state: 'waiting',
          agent_id: AGENT,
          credential_id: CRED,
          endpoint: '/mcp/v1/sets/agent-abc',
          revision: REVISION,
          token: FAKE_KEY,
        }),
    };
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const call = {
          method: (init?.method || 'GET').toUpperCase(),
          url: String(input),
          body: init?.body ? JSON.parse(String(init.body)) : null,
        };
        calls.push(call);
        return route(call);
      });
    logs = (['log', 'info', 'warn', 'error', 'debug'] as const).map((name) =>
      sinon.spy(console, name)
    );
  });

  afterEach(() => {
    // No secret ever reaches the console.
    for (const spy of logs)
      for (const call of spy.getCalls())
        expect(JSON.stringify(call.args)).not.to.match(
          /synthetic-(one-time|replacement|service)/
        );
    sinon.restore();
  });

  it('keeps only exact upstream routes and marks tools without a hint', () => {
    const tools = selectableTools(TOOLS);
    expect(tools.map((t) => t.id)).to.deep.equal([
      `${SERVER}/read_customer`,
      `${OTHER}/purge_cache`,
      `${OTHER}/update_ticket`,
    ]);
    expect(tools.find((t) => t.name === 'Purge cache')!.read_only).to.equal(
      null
    );
  });

  it('says so when the person cannot create an agent and key', async () => {
    const el = await mount(['view_agents']);
    expect($(el, '[data-no-access]')!.textContent).to.contain(
      'You cannot create an agent and key here.'
    );
    expect(primary(el).disabled).to.equal(true);
    expect(sent('GET', '/tools')).to.have.length(0);
  });

  it('creates a read-only agent and key in one operation and verifies the first read', async () => {
    const clock = sinon.useFakeTimers({
      shouldAdvanceTime: true,
      toFake: ['setInterval', 'clearInterval'],
    });
    const el = await mount();
    expect($(el, '.steps')!.textContent).to.contain('Step 1 of 4 · Identity');
    expect(primary(el).textContent!.trim()).to.equal('Continue');
    expect(primary(el).disabled).to.equal(true);
    await toReview(el);

    // The read and the refused write sit in the shared block.
    expect($(el, '[data-review-sentence]')!.textContent).to.contain(
      'Only the 1 named read will be available to support-agent.'
    );
    const previewBody = sent('POST', '/with-access/preview')[0].body!;
    expect(previewBody).to.include({
      display_name: 'support-agent',
      owner_user_id: ME,
      expires_in_days: 30,
    });
    expect(previewBody.reads).to.deep.equal([`${SERVER}/read_customer`]);
    expect(previewBody.writes).to.deep.equal([]);
    expect(previewBody).not.to.have.property('workflow_id');
    expect(previewBody).not.to.have.property('services');
    expect(primary(el).textContent!.trim()).to.equal('Create agent and key');

    primary(el).click();
    await waitUntil(() => $(el, '[data-created]'), 'created');
    const create = sent('POST', '/with-access').filter(
      (c) => !c.url.includes('preview')
    );
    expect(create).to.have.length(1);
    expect(create[0].body).to.deep.include({
      revision: REVISION,
      services: [],
      operation_id: previewBody.operation_id,
    });
    // Model routing and scopes are never chosen here.
    expect(Object.keys(create[0].body!).sort()).to.deep.equal(
      [
        'display_name',
        'expires_in_days',
        'operation_id',
        'owner_user_id',
        'reads',
        'revision',
        'services',
        'writes',
      ].sort()
    );

    // Endpoint and key are separate; the key is masked until asked for.
    expect($(el, '[data-endpoint]')!.textContent).to.equal(
      location.origin + '/mcp/v1/sets/agent-abc'
    );
    expect($(el, '[data-endpoint]')!.textContent).not.to.contain(FAKE_KEY);
    expect($(el, '[data-key] code')!.textContent).not.to.contain(FAKE_KEY);
    const clip = sinon.stub(navigator.clipboard, 'writeText').resolves();
    ($(el, '[data-copy="key"]') as HTMLElement).click();
    await waitUntil(() => clip.calledOnce, 'copied');
    expect(clip.firstCall.args[0]).to.equal(FAKE_KEY);
    await el.updateComplete;
    expect($(el, '[data-copy="key"]')!.textContent!.trim()).to.equal('Copied');
    for (let i = 0; i < localStorage.length; i++)
      expect(localStorage.getItem(localStorage.key(i)!)).not.to.contain(
        FAKE_KEY
      );
    expect(location.href).not.to.contain(FAKE_KEY);
    expect($(el, '[data-first-use]')!.textContent).to.contain('Waiting');

    handlers[
      `GET /api/v1/account/agents/with-access/${previewBody.operation_id}`
    ] = () =>
      json({
        operation_id: previewBody.operation_id,
        state: 'verified',
        agent_id: AGENT,
        credential_id: CRED,
        endpoint: '/mcp/v1/sets/agent-abc',
        first_use: {
          case_id: CASE,
          tool_name: 'read_customer',
          at: '2026-12-16T10:00:00Z',
        },
      });
    clock.tick(FIRST_USE_POLL_MS);
    await waitUntil(
      () => $(el, '[data-first-use]')!.textContent!.includes('Verified'),
      'verified'
    );
    const audit = $(el, '[data-first-use] a') as HTMLAnchorElement;
    expect(audit.getAttribute('href')).to.equal(`/console/audit?event=${CASE}`);
    // The key is gone once the first read arrives.
    expect($(el, '[data-key]')).to.equal(null);
    expect(el.shadowRoot!.innerHTML).not.to.contain(FAKE_KEY);
    clock.restore();
  });

  it('adds only the chosen tools, held by a workflow', async () => {
    const el = await mount();
    handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
      json(
        review({
          read_only: false,
          providers: [
            ...(review().providers as Json[]),
            {
              server_id: OTHER,
              server_name: 'Tickets',
              mode: 'shared',
              auth_type: 'bearer',
            },
          ],
          workflow: {
            id: FLOW,
            name: 'Support approvals',
            reviewers: 'Jane Doe',
            channel: 'Inbox',
            timeout: 300,
            unanswered: 'deny',
            required: 1,
            ready: true,
          },
        })
      );
    await toReview(el, true);
    const body = sent('POST', '/with-access/preview').pop()!.body!;
    expect(body.writes).to.deep.equal([`${OTHER}/update_ticket`]);
    expect(body.workflow_id).to.equal(FLOW);
    expect($(el, '[data-review-sentence]')!.textContent).to.contain(
      'support-agent can run 1 named read. 1 chosen tool waits for approval on every call. Every other tool is refused.'
    );
    expect($(el, '[data-workflow]')!.textContent).to.contain('Ready');
  });

  it('treats an unmarked tool as a read only when the person says so', async () => {
    handlers['GET /api/v1/tools'] = () =>
      json(TOOLS.filter((tool) => tool.upstream_name === 'purge_cache'));
    const el = await mount();
    await waitUntil(() => $(el, 'input[name="display_name"]'));
    await type(el, 'input[name="display_name"]', 'support-agent');
    primary(el).click();
    const trust = `[data-list="trusted"] [data-tool="${OTHER}/purge_cache"]`;
    const hold = `[data-list="writes"] [data-tool="${OTHER}/purge_cache"]`;
    await waitUntil(() => $(el, trust));
    const choice = $(el, '[data-treat-as-read]') as HTMLDetailsElement;
    // Nothing is chosen for the person, and the choice says what it does.
    expect(choice.open).to.equal(false);
    expect(($(el, trust) as HTMLInputElement).checked).to.equal(false);
    expect(choice.textContent!.replace(/\s+/g, ' ')).to.contain(
      'its calls run without approval'
    );
    await check(el, hold);
    await check(el, trust);
    expect(($(el, hold) as HTMLInputElement).checked).to.equal(false);
    expect(primary(el).disabled).to.equal(false);
    handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
      json(
        review({
          providers: [
            {
              server_id: OTHER,
              server_name: 'Tickets',
              mode: 'shared',
              auth_type: 'bearer',
            },
          ],
        })
      );
    primary(el).click();
    await waitUntil(() => $(el, '[data-review-trusted]'));
    const body = sent('POST', '/with-access/preview').pop()!.body!;
    expect(body.treat_as_read).to.deep.equal([`${OTHER}/purge_cache`]);
    expect(body.reads).to.deep.equal([]);
    expect(body.writes).to.deep.equal([]);
    expect($(el, '[data-review-sentence]')!.textContent).to.contain(
      'Only the 1 named read'
    );
  });

  for (const [mark, words] of [
    [false, 'a change'],
    [true, 'a read'],
    [undefined, 'gone'],
  ] as const)
    it(`drops a tool treated as read once its server says ${words}`, async () => {
      const id = `${OTHER}/purge_cache`;
      const el = await mount();
      await waitUntil(() => $(el, 'input[name="display_name"]'));
      await type(el, 'input[name="display_name"]', 'support-agent');
      primary(el).click();
      await waitUntil(() => $(el, '[data-list="trusted"]'));
      await check(
        el,
        `[data-list="reads"] [data-tool="${SERVER}/read_customer"]`
      );
      await check(el, `[data-list="trusted"] [data-tool="${id}"]`);

      // The server marks the tool between the choice and the preview.
      handlers['GET /api/v1/tools'] = () =>
        json(
          TOOLS.flatMap((tool) =>
            tool.upstream_name !== 'purge_cache'
              ? [tool]
              : mark === undefined
                ? []
                : [{ ...tool, read_only_hint: mark }]
          )
        );
      handlers['POST /api/v1/account/agents/with-access/preview'] = (call) =>
        call.body!.treat_as_read
          ? json(
              { detail: 'The server already says what this tool does.' },
              422
            )
          : json(review());
      primary(el).click();
      await waitUntil(() => $(el, '[data-dropped]'));
      expect($(el, '[data-dropped]')!.textContent).to.contain('Purge cache');
      expect($(el, '[data-error]')).to.equal(null);
      expect(
        ($(el, `[data-tool="${SERVER}/read_customer"]`) as HTMLInputElement)
          .checked
      ).to.equal(true);
      for (const box of el.shadowRoot!.querySelectorAll<HTMLInputElement>(
        `[data-tool="${id}"]`
      ))
        expect(box.checked).to.equal(false);

      primary(el).click();
      await waitUntil(() => $(el, '[data-review-sentence]'));
      const body = sent('POST', '/with-access/preview').pop()!.body!;
      expect(body).not.to.have.property('treat_as_read');
      expect(body.reads).to.deep.equal([`${SERVER}/read_customer`]);
    });

  it('keeps the choices when a review is refused for another reason', async () => {
    const el = await mount();
    handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
      json({ detail: 'Choose an active server.' }, 422);
    await waitUntil(() => $(el, 'input[name="display_name"]'));
    await type(el, 'input[name="display_name"]', 'support-agent');
    primary(el).click();
    await waitUntil(() => $(el, '[data-list="reads"]'));
    await check(el, `[data-tool="${SERVER}/read_customer"]`);
    primary(el).click();
    await waitUntil(() => $(el, '[data-error]'));
    expect($(el, '[data-dropped]')).to.equal(null);
    expect($(el, '[data-step-status]')!.textContent).to.contain('Step 3 of 4');
  });

  it('is never a dead end when a server marks none of its tools', async () => {
    handlers['GET /api/v1/tools'] = () =>
      json(TOOLS.filter((tool) => tool.upstream_name === 'purge_cache'));
    const el = await mount();
    await waitUntil(() => $(el, 'input[name="display_name"]'));
    await type(el, 'input[name="display_name"]', 'support-agent');
    primary(el).click();
    // Held is the default, and the only destination is already chosen.
    await waitUntil(() => $(el, `[data-tool="${OTHER}/purge_cache"]`));
    expect($(el, '[data-list="writes"]')!.textContent).to.contain('Not marked');
    expect($(el, '[data-unhinted]')!.textContent).to.contain(
      'every call waits for approval'
    );
    expect(primary(el).disabled).to.equal(true);
    await check(el, `[data-tool="${OTHER}/purge_cache"]`);
    expect(primary(el).disabled).to.equal(false);
    handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
      json(
        review({
          read_only: false,
          providers: [
            {
              server_id: OTHER,
              server_name: 'Tickets',
              mode: 'shared',
              auth_type: 'bearer',
            },
          ],
          workflow: {
            id: FLOW,
            name: 'Support approvals',
            reviewers: 'Jane Doe',
            channel: 'Inbox',
            timeout: 300,
            unanswered: 'deny',
            required: 1,
            ready: true,
          },
        })
      );
    primary(el).click();
    await waitUntil(() => sent('POST', '/with-access/preview').length);
    const body = sent('POST', '/with-access/preview')[0].body!;
    expect(body.reads).to.deep.equal([]);
    expect(body.writes).to.deep.equal([`${OTHER}/purge_cache`]);
    expect(body.workflow_id).to.equal(FLOW);
    // No read was chosen, so none can finish the setup: an approved call does.
    await waitUntil(() => $(el, '[data-review-sentence]'));
    primary(el).click();
    await waitUntil(() => $(el, '[data-created]'));
    const words = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(words).to.contain('wait for its first approved call');
    expect(words).not.to.contain('Only a real read');
  });

  it('starts with the default workflow when there are several', async () => {
    handlers['GET /api/v1/console/rules/directory'] = () =>
      json({
        items: [
          { id: OTHER, name: 'Finance approvals' },
          { id: FLOW, name: 'Support approvals', default: true },
        ],
      });
    const el = await mount();
    await waitUntil(() => $(el, 'input[name="display_name"]'));
    await type(el, 'input[name="display_name"]', 'support-agent');
    primary(el).click();
    await waitUntil(() => $(el, '[data-allow-writes]'));
    await check(el, '[data-allow-writes]');
    const select = $(el, 'select[name="workflow"]') as HTMLSelectElement;
    await waitUntil(() => select.options.length > 1);
    expect(select.selectedOptions[0].textContent!.trim()).to.equal(
      'Support approvals'
    );
  });

  it('needs a workflow before writes can continue', async () => {
    handlers['GET /api/v1/console/rules/directory'] = () =>
      json({
        items: [
          { id: FLOW, name: 'Support approvals' },
          { id: OTHER, name: 'Finance approvals' },
        ],
      });
    const el = await mount();
    await waitUntil(() => $(el, 'input[name="display_name"]'));
    await type(el, 'input[name="display_name"]', 'support-agent');
    primary(el).click();
    await waitUntil(() => $(el, '[data-list="reads"]'));
    await check(el, `[data-tool="${SERVER}/read_customer"]`);
    await check(el, '[data-allow-writes]');
    await check(el, `[data-tool="${OTHER}/update_ticket"]`);
    expect(primary(el).disabled).to.equal(true);
  });

  it('offers no writes to a person who cannot review approvals', async () => {
    const el = await mount(ALL.filter((p) => p !== 'view_approvals'));
    await waitUntil(() => $(el, 'input[name="display_name"]'));
    await type(el, 'input[name="display_name"]', 'support-agent');
    primary(el).click();
    await waitUntil(() => $(el, '[data-list="reads"]'));
    expect($(el, '[data-allow-writes]')).to.equal(null);
    expect(sent('GET', '/rules/directory')).to.have.length(0);
  });

  it('cannot create when the review refuses the selection', async () => {
    handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
      json(review({ can_create: false }));
    const el = await mount();
    await toReview(el);
    expect($(el, '[data-cannot-create]')).to.exist;
    expect(primary(el).disabled).to.equal(true);
  });

  const stepFocused = (el: HTMLElement): boolean =>
    el.shadowRoot!.activeElement === $(el, '[data-step-status]');

  it('lands on the step line when Continue opens Tools', async () => {
    const el = await mount();
    await waitUntil(() => $(el, 'input[name="display_name"]'));
    await type(el, 'input[name="display_name"]', 'support-agent');
    primary(el).focus();
    primary(el).click();
    await waitUntil(() => $(el, '[data-list="reads"]'));
    await el.updateComplete;
    // Continue is disabled on Tools, so focus would otherwise fall away.
    expect(primary(el).disabled).to.equal(true);
    expect(stepFocused(el)).to.equal(true);
    expect($(el, '[data-step-status]')!.textContent).to.contain(
      'Step 2 of 4 · Tools'
    );
  });

  it('lands on a step line that names a refused review', async () => {
    handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
      json(review({ can_create: false }));
    const el = await mount();
    await toReview(el);
    await el.updateComplete;
    expect(stepFocused(el)).to.equal(true);
    expect($(el, '[data-step-status]')!.textContent).to.contain(
      'Step 3 of 4 · Review · This selection cannot be created.'
    );
  });

  function keyReview(header?: string): Response {
    return json(
      review({
        providers: [
          {
            server_id: SERVER,
            server_name: 'Billing',
            mode: 'service',
            auth_type: 'oauth',
            credential_kind: 'key',
            agent_key_header: header,
          },
        ],
        service_server_ids: [SERVER],
      })
    );
  }

  for (const header of ['Authorization', 'X-Service']) {
    it(`reviews a dedicated key in ${header} and forgets it on Back and refusal`, async () => {
      handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
        keyReview(header);
      handlers['POST /api/v1/account/agents/with-access'] = () =>
        json({ detail: 'Refused' }, 403);
      const el = await mount();
      await toReview(el);
      const field = '[data-service]';
      expect(el.shadowRoot!.textContent).to.include(
        header === 'Authorization'
          ? 'Bearer token in Authorization'
          : 'Raw key in X-Service'
      );
      expect(
        sent('POST', '/with-access').every((c) => c.url.endsWith('/preview'))
      ).to.be.true;
      await type(el, field, ' padded');
      expect(primary(el).disabled).to.be.true;
      await type(el, field, FAKE_SERVICE);
      expect(primary(el).disabled).to.be.false;
      const previous = $<HTMLInputElement>(el, field)!;
      $(el, '[data-back]')!.click();
      await waitUntil(() => $(el, '[data-list="reads"]'));
      expect(previous.value).to.equal('');
      primary(el).click();
      await waitUntil(() => $(el, field));
      expect(primary(el).disabled).to.be.true;
      await type(el, field, FAKE_SERVICE);
      primary(el).click();
      await waitUntil(() => $(el, '[data-error]'));
      expect(primary(el).disabled).to.be.true;
      expect($<HTMLInputElement>(el, field)!.value).to.equal('');
      expect(
        sent('POST', '/with-access').filter((c) => !c.url.endsWith('/preview'))
      ).to.have.length(1);
      expect(
        sent('POST', '/with-access/preview').every(
          (c) => !JSON.stringify(c.body).includes(FAKE_SERVICE)
        )
      ).to.be.true;
    });
  }

  for (const [reason, reply] of [
    ['missing header', () => keyReview()],
    ['invalid header', () => keyReview('X-Service\nbad')],
    [
      'wrong target',
      () =>
        json(
          review({
            providers: [
              {
                server_id: OTHER,
                server_name: 'Billing',
                mode: 'service',
                auth_type: 'oauth',
                credential_kind: 'key',
                agent_key_header: 'Authorization',
              },
            ],
            service_server_ids: [OTHER],
          })
        ),
    ],
    [
      'mixed method',
      () =>
        json(
          review({
            providers: [
              {
                server_id: SERVER,
                server_name: 'Billing',
                mode: 'shared',
                auth_type: 'oauth',
                credential_kind: 'key',
              },
            ],
          })
        ),
    ],
  ] as const)
    it(`refuses ${reason} before collecting a credential`, async () => {
      handlers['POST /api/v1/account/agents/with-access/preview'] = reply;
      const el = await mount();
      await waitUntil(() => $(el, 'input[name="display_name"]'));
      await type(el, 'input[name="display_name"]', 'test-agent');
      primary(el).click();
      await waitUntil(() => $(el, '[data-list="reads"]'));
      await check(el, `[data-tool="${SERVER}/read_customer"]`);
      primary(el).click();
      await waitUntil(() => $(el, '[data-error]'));
      expect($(el, '[data-service]')).to.be.null;
      expect(primary(el).disabled).to.be.true;
    });

  it('clears the dedicated key and never resends it after successful step-up', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const root = '/api/v1/account/agents/with-access';
    handlers['POST ' + root + '/preview'] = () => keyReview('Authorization');
    handlers['POST ' + root] = () =>
      json({ detail: { code: 'step_up_required', methods: ['totp'] } }, 401);
    handlers['POST /api/v1/auth/mfa/step-up'] = () =>
      json({ access_token: memberToken(2), refresh_token: 'renew' });
    const el = await mount();
    await toReview(el);
    await type(el, '[data-service]', FAKE_SERVICE);
    primary(el).click();
    await waitUntil(() => !!document.querySelector('step-up-dialog'));
    const prompt = document.querySelector<StepUpDialog>('step-up-dialog')!;
    try {
      await prompt.updateComplete;
      expect($<HTMLInputElement>(el, '[data-service]')!.value).to.equal('');
      prompt
        .shadowRoot!.querySelector('form')!
        .dispatchEvent(new Event('submit', { cancelable: true }));
      await waitUntil(() => $(el, '[data-error]'));
      expect(localStorage.getItem('accessToken')).to.equal(memberToken(2));
      expect(
        sent('POST', root).filter((c) => c.url.endsWith(root))
      ).to.have.length(1);
      expect(primary(el).disabled).to.be.true;
      expect(el['token']).to.equal('');
    } finally {
      prompt.remove();
      localStorage.removeItem('refreshToken');
    }
  });

  it('retires the service secret on a membership switch before submit', async () => {
    handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
      keyReview('Authorization');
    const el = await mount();
    await toReview(el);
    await type(el, '[data-service]', FAKE_SERVICE);
    const field = $<HTMLInputElement>(el, '[data-service]')!;
    localStorage.setItem('accessToken', 'other-membership');
    primary(el).click();
    expect(field.value).to.equal('');
    window.dispatchEvent(new Event('auth-change'));
    await el.updateComplete;
    expect($(el, '[data-service]')).to.be.null;
    expect(
      sent('POST', '/with-access').every((c) => c.url.endsWith('/preview'))
    ).to.be.true;
  });

  it('never reveals a key returned for a different operation', async () => {
    handlers['POST /api/v1/account/agents/with-access'] = () =>
      json({
        operation_id: 'other',
        state: 'waiting',
        agent_id: AGENT,
        credential_id: CRED,
        token: FAKE_KEY,
      });
    const el = await mount();
    await toReview(el);
    primary(el).click();
    await waitUntil(() => $(el, '[data-error]'));
    expect(el['token']).to.equal('');
    expect($(el, '[data-created]')).to.be.null;
    expect(
      sent('POST', '/with-access').filter((c) => !c.url.endsWith('/preview'))
    ).to.have.length(1);
  });

  it('sends a service sign-in only with the confirmation', async () => {
    handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
      json(
        review({
          providers: [
            {
              server_id: SERVER,
              server_name: 'Billing',
              mode: 'service',
              auth_type: 'bearer',
            },
          ],
          service_server_ids: [SERVER],
        })
      );
    const el = await mount();
    await toReview(el);
    expect(primary(el).disabled).to.equal(true);
    await type(el, `[data-service="${SERVER}"]`, FAKE_SERVICE);
    expect(primary(el).disabled).to.equal(false);
    primary(el).click();
    await waitUntil(() => $(el, '[data-created]'));
    for (const call of sent('POST', '/with-access/preview'))
      expect(JSON.stringify(call.body)).not.to.contain(FAKE_SERVICE);
    const create = sent('POST', '/with-access').filter(
      (c) => !c.url.includes('preview')
    )[0];
    expect(create.body!.services).to.deep.equal([
      { server_id: SERVER, token: FAKE_SERVICE },
    ]);
  });

  it('recovers a lost reply from the receipt and replaces the key that was never shown', async () => {
    handlers['POST /api/v1/account/agents/with-access'] = () => {
      throw new TypeError('Failed to fetch');
    };
    const el = await mount();
    await toReview(el);
    const op = sent('POST', '/with-access/preview')[0].body!.operation_id;
    handlers[`GET /api/v1/account/agents/with-access/${op}`] = () =>
      json({
        operation_id: op,
        state: 'waiting',
        agent_id: AGENT,
        credential_id: CRED,
        endpoint: '/mcp/v1/sets/agent-abc',
        revision: REVISION,
      });
    handlers[`POST /api/v1/account/agents/with-access/${op}/replace`] = () =>
      json({
        operation_id: op,
        state: 'waiting',
        agent_id: AGENT,
        credential_id: CRED2,
        endpoint: '/mcp/v1/sets/agent-abc',
        revision: REVISION,
        token: FAKE_KEY_2,
      });
    primary(el).click();
    await waitUntil(() => $(el, '[data-replace]'), 'recovered');
    // Exactly one create: a lost reply is never resent.
    expect(
      sent('POST', '/with-access').filter(
        (c) => !c.url.includes('preview') && !c.url.includes('replace')
      )
    ).to.have.length(1);
    expect($(el, '[data-created]')!.textContent).to.contain(
      'The key cannot be shown again.'
    );
    ($(el, '[data-replace]') as HTMLElement).click();
    await waitUntil(() => $(el, '[data-key]'), 'replacement');
    expect(sent('POST', '/replace')[0].body).to.deep.equal({
      credential_id: CRED,
      revision: REVISION,
    });
    const clip = sinon.stub(navigator.clipboard, 'writeText').resolves();
    ($(el, '[data-copy="key"]') as HTMLElement).click();
    await waitUntil(() => clip.calledOnce, 'copied');
    expect(clip.firstCall.args[0]).to.equal(FAKE_KEY_2);
  });

  it('discards a replacement for a different agent and ignores unrelated proof', async () => {
    handlers['POST /api/v1/account/agents/with-access'] = () => json({}, 502);
    const el = await mount();
    await toReview(el);
    const op = sent('POST', '/with-access/preview')[0].body!.operation_id;
    const path = '/api/v1/account/agents/with-access/' + op;
    const original = {
      operation_id: op,
      state: 'waiting',
      agent_id: AGENT,
      credential_id: CRED,
      endpoint: '/mcp/v1/sets/agent-abc',
      revision: REVISION,
    };
    handlers['GET ' + path] = () => json(original);
    primary(el).click();
    await waitUntil(() => $(el, '[data-replace]'));
    handlers['GET ' + path] = () =>
      json({ ...original, credential_id: CRED2, state: 'verified' });
    handlers['POST ' + path + '/replace'] = () =>
      json({
        ...original,
        agent_id: OTHER,
        credential_id: CRED2,
        token: FAKE_KEY_2,
      });
    $(el, '[data-replace]')!.click();
    await waitUntil(
      () => sent('POST', '/replace').length === 1 && el['phase'] === 'issued'
    );
    expect(el['token']).to.equal('');
    expect(el['receipt']?.credential_id).to.equal(CRED);
    expect(el['receipt']?.state).to.equal('waiting');
    expect(el['checkFailed']).to.be.true;
    expect(sent('POST', '/replace')).to.have.length(1);
  });

  it('stops a late creation when nothing can be confirmed', async () => {
    handlers['POST /api/v1/account/agents/with-access'] = () =>
      json({ detail: 'x' }, 502);
    const el = await mount();
    const closed = sinon.spy();
    el.addEventListener('setup-close', closed);
    await toReview(el);
    const op = sent('POST', '/with-access/preview')[0].body!.operation_id;
    handlers[`DELETE /api/v1/account/agents/with-access/${op}`] = () =>
      json({ operation_id: op, state: 'revoked' });
    primary(el).click();
    await waitUntil(() => $(el, '[data-unconfirmed]'), 'unconfirmed');
    expect($(el, '[data-error]')!.textContent).to.contain(
      'Could not confirm whether the agent was created.'
    );
    expect(primary(el).disabled).to.equal(true);
    ($(el, '[data-back]') as HTMLElement).click();
    await waitUntil(() => closed.called, 'closed');
    const cancel = sent('DELETE', `/with-access/${op}`);
    expect(cancel).to.have.length(1);
    expect(cancel[0].url).not.to.contain('credential_id');
  });

  it('returns to review on a conflict when nothing was saved', async () => {
    handlers['POST /api/v1/account/agents/with-access'] = () =>
      json({ detail: 'Access changed.' }, 409);
    const el = await mount();
    await toReview(el);
    const reads = sent('POST', '/with-access/preview').length;
    primary(el).click();
    await waitUntil(() => $(el, '[data-error]'), 'error');
    expect($(el, '[data-error]')!.textContent).to.contain(
      'Access changed since you reviewed it.'
    );
    await waitUntil(
      () => sent('POST', '/with-access/preview').length > reads,
      'fresh review'
    );
    expect($(el, '[data-created]')).to.equal(null);
  });

  it('revokes the pending key on cancel and discards it', async () => {
    const el = await mount();
    await toReview(el);
    const op = sent('POST', '/with-access/preview')[0].body!.operation_id;
    handlers[`DELETE /api/v1/account/agents/with-access/${op}`] = () =>
      json({ operation_id: op, state: 'revoked', credential_id: CRED });
    primary(el).click();
    await waitUntil(() => $(el, '[data-revoke]'));
    ($(el, '[data-revoke]') as HTMLElement).click();
    await waitUntil(() => sent('DELETE', op).length === 1, 'revoked');
    expect(sent('DELETE', op)[0].url).to.contain(`credential_id=${CRED}`);
    await el.updateComplete;
    expect(el.shadowRoot!.innerHTML).not.to.contain(FAKE_KEY);
  });

  it('keeps the draft on Back and ignores a review that arrives late', async () => {
    let release: (r: Response) => void = () => {};
    const el = await mount();
    await waitUntil(() => $(el, 'input[name="display_name"]'));
    await type(el, 'input[name="display_name"]', 'support-agent');
    primary(el).click();
    await waitUntil(() => $(el, '[data-list="reads"]'));
    await check(el, `[data-tool="${SERVER}/read_customer"]`);
    handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
      new Promise<Response>((resolve) => (release = resolve));
    primary(el).click();
    await waitUntil(() => $(el, '[aria-busy="true"]'), 'loading');
    ($(el, '[data-back]') as HTMLElement).click();
    await el.updateComplete;
    release(json(review()));
    await new Promise((r) => setTimeout(r, 20));
    await el.updateComplete;
    expect($(el, '[data-review-sentence]')).to.equal(null);
    expect(
      ($(el, `[data-tool="${SERVER}/read_customer"]`) as HTMLInputElement)
        .checked
    ).to.equal(true);
  });

  describe('Test a call in the review', () => {
    const CALL = {
      tool_id: `${OTHER}/update_ticket`,
      arguments: { ticket: 'T-1' },
      schema_revision: 'schema-1',
    };
    type Tester = HTMLElement & {
      testDraft: (
        call: typeof CALL,
        signal: AbortSignal
      ) => Promise<{ preview: { outcome: string }; before?: string | null }>;
    };

    it('predicts one custom call without creating or running anything', async () => {
      handlers['POST /api/v1/account/agents/with-access/preview'] = (call) =>
        json(
          call.body?.call
            ? review({
                samples: [
                  ...(review().samples as Json[]),
                  {
                    tool_id: CALL.tool_id,
                    reason: 'custom',
                    before: preview('blocked'),
                    preview: preview('approval_required'),
                  },
                ],
              })
            : review()
        );
      const el = await mount();
      await toReview(el);
      const tester = $(
        el,
        'effective-access-preview[data-custom-call]'
      ) as Tester;
      expect(tester, 'Test a call is offered').to.exist;
      const row = await tester.testDraft(CALL, new AbortController().signal);
      expect(row.preview.outcome).to.equal('approval_required');
      expect(row.before).to.equal(undefined);
      const previews = sent('POST', '/with-access/preview');
      const last = previews[previews.length - 1].body!;
      expect(last.call).to.deep.equal(CALL);
      expect(last).not.to.have.property('services');
      expect(last).not.to.have.property('revision');
      expect(sent('POST', '/with-access').length).to.equal(previews.length);
      expect(primary(el).disabled).to.equal(false);
    });

    it('reviews again when the selection went stale', async () => {
      let stale = false;
      handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
        json(stale ? review({ revision: 'f'.repeat(64) }) : review());
      const el = await mount();
      await toReview(el);
      const tester = $(
        el,
        'effective-access-preview[data-custom-call]'
      ) as Tester;
      stale = true;
      let failed = false;
      await tester
        .testDraft(CALL, new AbortController().signal)
        .catch(() => (failed = true));
      expect(failed, 'a stale prediction is never shown').to.equal(true);
      await waitUntil(
        () =>
          sent('POST', '/with-access/preview').length === 3 &&
          !(el as unknown as { reviewing: boolean }).reviewing,
        'review read again'
      );
    });

    it('passes a refusal on so the block says the person cannot test', async () => {
      const el = await mount();
      await toReview(el);
      handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
        json({ detail: 'no' }, 403);
      const tester = $(
        el,
        'effective-access-preview[data-custom-call]'
      ) as Tester;
      const error = await tester
        .testDraft(CALL, new AbortController().signal)
        .catch((e: unknown) => e as { status?: number });
      expect((error as { status?: number }).status).to.equal(403);
    });
  });

  it('maps comparisons onto the shared block without inventing reviewers', () => {
    const samples = reviewSamples(review() as never, selectableTools(TOOLS));
    expect(samples.map((s) => [s.tool_name, s.preview.outcome])).to.deep.equal([
      ['Read customer', 'allowed'],
      ['Update ticket', 'blocked'],
    ]);
    expect(samples[0].preview.approval_route).to.equal(null);
  });

  describe('endpoint, connect and first call', () => {
    const ENDPOINT = '/mcp/v1/sets/agent-abc';
    const receiptPath = () =>
      'GET /api/v1/account/agents/with-access/' +
      sent('POST', '/with-access/preview')[0].body!.operation_id;

    function waiting(op: string, extra: Json = {}): Json {
      return {
        operation_id: op,
        state: 'waiting',
        agent_id: AGENT,
        credential_id: CRED,
        endpoint: ENDPOINT,
        agent_name: 'support-agent',
        ...extra,
      };
    }

    async function created(el: AddAgent): Promise<void> {
      primary(el).click();
      await waitUntil(() => $(el, '[data-created]'), 'created');
      await el.updateComplete;
    }

    it('shows the endpoint and every tool in Review without a key', async () => {
      handlers['POST /api/v1/account/agents/with-access/preview'] = () =>
        json(
          review({
            endpoint: ENDPOINT,
            read_only: false,
            providers: [
              ...(review().providers as Json[]),
              {
                server_id: OTHER,
                server_name: 'Tickets',
                mode: 'shared',
                auth_type: 'bearer',
              },
            ],
            workflow: {
              id: FLOW,
              name: 'Support approvals',
              reviewers: 'Jane Doe',
              channel: 'Inbox',
              timeout: 300,
              unanswered: 'deny',
              required: 1,
              ready: true,
            },
          })
        );
      const el = await mount();
      await toReview(el, true);
      await el.updateComplete;
      const line = $(el, '[data-review-endpoint]')!;
      expect(line.textContent).to.contain(location.origin + ENDPOINT);
      expect(el.shadowRoot!.textContent!.replace(/\s+/g, ' ')).to.contain(
        'Starts working when you create the agent. The key is created then and shown once.'
      );
      expect(el.shadowRoot!.innerHTML).not.to.contain(FAKE_KEY);
      const clip = sinon.stub(navigator.clipboard, 'writeText').resolves();
      ($(el, '[data-copy="review-endpoint"]') as HTMLElement).click();
      await waitUntil(() => clip.calledOnce, 'copied');
      expect(clip.firstCall.args[0]).to.equal(location.origin + ENDPOINT);

      const all = $(el, '[data-all-tools]')!;
      expect(all.querySelector('summary')!.textContent).to.contain(
        'All 2 tools'
      );
      const rows = [...all.querySelectorAll('li')];
      expect(rows.map((row) => row.dataset.tool)).to.deep.equal([
        `${SERVER}/read_customer`,
        `${OTHER}/update_ticket`,
      ]);
      expect(rows[0].textContent).to.contain('Allowed');
      expect(rows[1].textContent).to.contain('Held');
      expect(all.textContent).to.contain('Every other tool is refused.');
    });

    it('gives two snippets for the shown endpoint that never hold the key', async () => {
      const el = await mount();
      await toReview(el);
      await created(el);
      const shown = $(el, '[data-endpoint]')!.textContent!;
      const clip = sinon.stub(navigator.clipboard, 'writeText').resolves();
      for (const tab of ['client', 'terminal'] as const) {
        ($(el, `#connect-${tab}`) as HTMLElement).click();
        await el.updateComplete;
        const snippet = $(el, `[data-snippet="${tab}"]`)!.textContent!;
        expect(snippet).to.contain(shown);
        expect(snippet).to.contain('PRELOOP_API_KEY');
        expect(snippet).not.to.contain(FAKE_KEY);
        clip.resetHistory();
        ($(el, '[data-copy="snippet"]') as HTMLElement).click();
        await waitUntil(() => clip.calledOnce, 'copied');
        expect(clip.firstCall.args[0]).to.equal(snippet);
      }
      // Arrow keys move between the two tabs.
      ($(el, '#connect-terminal') as HTMLElement).dispatchEvent(
        new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true })
      );
      await el.updateComplete;
      expect(!!$(el, '[data-snippet="client"]')).to.equal(true);
      expect($(el, '[data-first-call]')!.getAttribute('role')).to.equal(
        'status'
      );
    });

    it('checks every 5 s, then every 30 s, stops after an hour and skips hidden tabs', async () => {
      const clock = sinon.useFakeTimers({
        now: Date.parse('2026-12-16T10:00:00Z'),
        shouldAdvanceTime: true,
        toFake: ['setInterval', 'clearInterval', 'Date'],
      });
      const el = await mount();
      await toReview(el);
      const path = receiptPath();
      handlers[path] = (call) =>
        json(
          waiting(new URL(call.url, location.origin).pathname.split('/').pop()!)
        );
      await created(el);
      const reads = () => sent('GET', path.slice(4)).length;
      const settle = async () => {
        for (let i = 0; i < 5; i++) await el.updateComplete;
        await new Promise((resolve) => setTimeout(resolve, 0));
      };

      clock.tick(FIRST_USE_POLL_MS);
      await settle();
      expect(reads()).to.equal(1);
      // The nothing-yet hint after a minute without a request.
      clock.tick(60_000);
      await settle();
      expect(reads()).to.equal(13);
      expect(el.shadowRoot!.textContent).to.match(/nothing|No request/i);

      const hidden = sinon.stub(document, 'hidden').get(() => true);
      clock.tick(FIRST_USE_POLL_MS * 3);
      await settle();
      expect(reads()).to.equal(13);
      hidden.restore();
      document.dispatchEvent(new Event('visibilitychange'));
      await settle();
      expect(reads()).to.equal(14);

      // After 10 minutes, one read per 30 s.
      clock.tick(10 * 60_000);
      await settle();
      const slow = reads();
      clock.tick(30_000);
      await settle();
      expect(reads() - slow).to.equal(1);

      // Check now reads at once, whatever the schedule.
      ($(el, '[data-check-now]') as HTMLElement).click();
      await settle();
      expect(reads() - slow).to.equal(2);

      clock.tick(60 * 60_000);
      await settle();
      const stopped = reads();
      clock.tick(5 * 60_000);
      await settle();
      expect(reads()).to.equal(stopped);
      expect(!!$(el, '[data-check-now]')).to.equal(true);
    });

    it('shows a connection and the calls that arrived, with held ones named', async () => {
      const el = await mount();
      await toReview(el);
      const path = receiptPath();
      const op = path.split('/').pop()!;
      handlers[path] = () =>
        json(
          waiting(op, {
            connected_at: '2026-12-16T10:00:00Z',
            arrivals: [
              {
                tool_name: 'update_ticket',
                result: 'held',
                at: '2026-12-16T10:00:05Z',
              },
            ],
          })
        );
      await created(el);
      ($(el, '[data-check-now]') as HTMLElement).click();
      await waitUntil(() => $(el, '[data-arrivals]'), 'arrivals');
      expect($(el, '[data-chip]')!.textContent).to.contain('Connected');
      const row = $(el, '[data-arrival="held"]')!;
      expect(row.textContent).to.contain('update_ticket');
      expect(row.textContent).to.contain('as support-agent');
      expect(el.shadowRoot!.innerHTML).not.to.match(/arguments|"args"/);
    });

    it('keeps the check in the address, reopens Verify without the key, and drops it on close', async () => {
      const el = await mount();
      await toReview(el);
      const path = receiptPath();
      const op = path.split('/').pop()!;
      handlers[path] = () => json(waiting(op));
      await created(el);
      expect(new URL(location.href).searchParams.get('operation')).to.equal(op);
      expect(location.href).not.to.contain(FAKE_KEY);
      el.remove();

      const again = await mount();
      await waitUntil(() => $(again, '[data-first-call]'), 'verify');
      expect(again.shadowRoot!.innerHTML).not.to.contain(FAKE_KEY);
      expect($(again, '[data-endpoint]')!.textContent).to.contain(ENDPOINT);
      expect(again.shadowRoot!.textContent).to.contain('Replace lost key');
      expect(sent('POST', '/with-access/preview')).to.have.length(1);
      for (let i = 0; i < localStorage.length; i++)
        expect(localStorage.getItem(localStorage.key(i)!)).not.to.contain(
          FAKE_KEY
        );
      primary(again).click();
      await again.updateComplete;
      expect(new URL(location.href).searchParams.has('operation')).to.equal(
        false
      );
    });

    it('offers Retry when the setup in the address cannot be read for now', async () => {
      const url = new URL(location.href);
      url.searchParams.set('operation', CASE);
      history.replaceState(history.state, '', url);
      const path = `GET /api/v1/account/agents/with-access/${CASE}`;
      handlers[path] = () => json({ detail: 'Unavailable' }, 503);
      const el = await mount();
      await waitUntil(() => $(el, '[data-resume-failed]'), 'resume failed');
      expect(!!$(el, '[data-foreign]')).to.equal(false);
      handlers[path] = () =>
        json({
          operation_id: CASE,
          state: 'waiting',
          agent_id: AGENT,
          credential_id: CRED,
          endpoint: ENDPOINT,
          agent_name: 'support-agent',
        });
      ($(el, '[data-resume-retry]') as HTMLElement).click();
      await waitUntil(() => $(el, '[data-first-call]'), 'verify');
      expect(!!$(el, '[data-resume-failed]')).to.equal(false);
    });

    it('starts the wait again for a replacement key', async () => {
      const clock = sinon.useFakeTimers({
        now: Date.parse('2026-12-16T10:00:00Z'),
        shouldAdvanceTime: true,
        toFake: ['setInterval', 'clearInterval', 'Date'],
      });
      const url = new URL(location.href);
      url.searchParams.set('operation', CASE);
      history.replaceState(history.state, '', url);
      const path = `GET /api/v1/account/agents/with-access/${CASE}`;
      handlers[path] = () => json(waiting(CASE, { revision: REVISION }));
      handlers[`POST /api/v1/account/agents/with-access/${CASE}/replace`] =
        () =>
          json(
            waiting(CASE, {
              credential_id: CRED2,
              revision: REVISION,
              token: FAKE_KEY_2,
            })
          );
      const el = await mount();
      try {
        await waitUntil(() => $(el, '[data-replace]'), 'reopened');
        const settle = async () => {
          for (let i = 0; i < 5; i++) await el.updateComplete;
          await new Promise((resolve) => setTimeout(resolve, 0));
        };
        // Past the fast phase, with the nothing-yet hint showing.
        clock.tick(11 * 60_000);
        await settle();
        expect(!!$(el, '[data-nothing-yet]')).to.equal(true);
        handlers[path] = () =>
          json(waiting(CASE, { credential_id: CRED2, revision: REVISION }));
        ($(el, '[data-replace]') as HTMLElement).click();
        await waitUntil(() => $(el, '[data-key]'), 'replacement');
        await settle();
        expect(!!$(el, '[data-nothing-yet]')).to.equal(false);
        // The new key is checked every 5 s again.
        const reads = () => sent('GET', path.slice(4)).length;
        const before = reads();
        clock.tick(FIRST_USE_POLL_MS);
        await settle();
        expect(reads()).to.equal(before + 1);
      } finally {
        clock.restore();
        el.remove();
      }
    });

    it('says a setup in the address is not yours without telling which', async () => {
      const url = new URL(location.href);
      url.searchParams.set('operation', CASE);
      history.replaceState(history.state, '', url);
      handlers[`GET /api/v1/account/agents/with-access/${CASE}`] = () =>
        json({ detail: 'Not found' }, 404);
      const el = await mount();
      await waitUntil(() => $(el, '[data-foreign]'), 'foreign');
      expect($(el, '[data-foreign]')!.textContent).to.contain(
        'This setup is not yours or no longer exists.'
      );
      expect(sent('POST', '/with-access')).to.have.length(0);
    });
  });

  it('fits a phone width without horizontal scrolling', async () => {
    const el = await mount();
    await waitUntil(() => $(el, 'input[name="display_name"]'));
    const dialog = $(el, 'sl-dialog')!;
    const panel =
      dialog.shadowRoot!.querySelector<HTMLElement>('[part="panel"]')!;
    expect(panel.scrollWidth).to.be.at.most(panel.clientWidth + 1);
  });

  describe('what a person typed, and the one-time key', () => {
    const requestClose = (el: AddAgent, source = 'keyboard'): void => {
      $(el, 'sl-dialog')!.dispatchEvent(
        new CustomEvent('sl-request-close', {
          detail: { source },
          cancelable: true,
        })
      );
    };
    const later = (): void => {
      const now = Date.now();
      sinon.stub(Date, 'now').returns(now + 5000);
    };
    let closed: number;
    const watch = (el: AddAgent): void => {
      closed = 0;
      el.addEventListener('setup-close', () => (closed += 1));
    };
    const toKey = async (): Promise<AddAgent> => {
      const el = await mount();
      watch(el);
      await toReview(el);
      primary(el).click();
      await waitUntil(() => $(el, '[data-key]'), 'key');
      await waitUntil(() => el.shadowRoot!.activeElement !== null);
      later();
      return el;
    };
    beforeEach(() => localStorage.setItem('accessToken', memberToken(1)));

    for (const source of ['keyboard', 'overlay'])
      it(`keeps the name and tools when it closes by ${source}`, async () => {
        const el = await mount();
        watch(el);
        await waitUntil(() => $(el, 'input[name="display_name"]'));
        await type(el, 'input[name="display_name"]', 'support-agent');
        primary(el).click();
        await waitUntil(() => $(el, '[data-list="reads"]'));
        await check(el, `[data-tool="${SERVER}/read_customer"]`);
        later();
        requestClose(el, source);
        expect(closed).to.equal(1);
        el.remove();
        const again = await mount();
        await waitUntil(() => $(again, '[data-draft-notice]'));
        expect($(again, '.steps')!.textContent).to.contain('Step 2 of 4');
        expect(
          $<HTMLInputElement>(
            again,
            `input[data-tool="${SERVER}/read_customer"]`
          )!.checked
        ).to.equal(true);
        $(again, '[data-back]')!.click();
        await again.updateComplete;
        expect(
          $<HTMLInputElement>(again, 'input[name="display_name"]')!.value
        ).to.equal('support-agent');
        $(again, '[data-back]')!.click();
        await again.updateComplete;
        expect(Object.keys(sessionStorage).join()).not.to.contain('form-draft');
      });

    for (const source of ['keyboard', 'overlay', 'close-button'])
      it(`shows the key until it is copied, on ${source}`, async () => {
        const el = await toKey();
        requestClose(el, source);
        await el.updateComplete;
        expect(closed).to.equal(0);
        expect($(el, '[data-keep-key]')!.textContent).to.contain(
          'Copy the key first'
        );
        sinon.stub(navigator.clipboard, 'writeText').resolves();
        $(el, '[data-copy="key"]')!.click();
        await waitUntil(() => !$(el, '[data-keep-key]'));
        requestClose(el, source);
        expect(closed).to.equal(1);
      });

    it('still counts the key as copied after another value was copied', async () => {
      const el = await toKey();
      sinon.stub(navigator.clipboard, 'writeText').resolves();
      $(el, '[data-copy="endpoint"]')!.click();
      await el.updateComplete;
      requestClose(el);
      expect(closed).to.equal(0);
      $(el, '[data-copy="key"]')!.click();
      await waitUntil(
        () => $(el, '[data-copy="key"]')!.textContent === 'Copied'
      );
      $(el, '[data-copy="endpoint"]')!.click();
      await el.updateComplete;
      requestClose(el);
      expect(closed).to.equal(1);
    });

    it('closes on Done, and never stores the key', async () => {
      const el = await toKey();
      expect(JSON.stringify({ ...sessionStorage })).not.to.contain(FAKE_KEY);
      primary(el).click();
      expect(closed).to.equal(1);
      expect(JSON.stringify({ ...sessionStorage })).not.to.contain(FAKE_KEY);
      expect(Object.keys(sessionStorage).join()).not.to.contain('form-draft');
    });
  });
});
