/**
 * The agent's keys on the Access tab: compare a key with the saved access,
 * through its own binding or with a chosen tool set for a key no set limits.
 * Synthetic ids only; every request is answered by a local stub.
 */
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './agent-key-compare';
import type { AgentKeyCompare } from './agent-key-compare';
import { MAX_COMPARED_TOOLS } from './agent-key-compare';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import { setNewConsoleForTest } from '../utils/console-preferences';

type Json = Record<string, unknown>;

const AGENT = '11111111-1111-4111-8111-111111111111';
const BOUND = '22222222-2222-4222-8222-222222222222';
const UNBOUND = '33333333-3333-4333-8333-333333333333';
const SET = '44444444-4444-4444-8444-444444444444';
const SERVER = '55555555-5555-4555-8555-555555555555';
const REV = 'a'.repeat(64);
const NEXT = 'b'.repeat(64);
const TOOL = `${SERVER}/read_customer`;

function view(outcome: string): Json {
  return {
    outcome,
    scope: 'saved',
    controlling: null,
    stages: [],
    assignments: [],
    credential: {},
    approval_route: null,
    unknowns: [],
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function saved(revision = REV): Json {
  return {
    agent_id: AGENT,
    owner_user_id: 'u-1',
    revision,
    assignments: [
      {
        source: 'agent',
        label: 'Direct',
        tool_set_id: SET,
        name: 'Support tools',
        inherited: false,
      },
    ],
    credentials: [
      {
        credential_id: BOUND,
        api_key_id: 'k-1',
        name: 'production key',
        tool_set_id: SET,
        expires_at: null,
        can_call: true,
      },
      {
        credential_id: UNBOUND,
        api_key_id: 'k-2',
        name: 'unbound key',
        tool_set_id: null,
        expires_at: null,
        can_call: true,
      },
    ],
  };
}

interface Call {
  method: string;
  url: string;
  body: Json | null;
}

describe('agent-key-compare', () => {
  let calls: Call[];
  let access: () => Response;
  let previewReply: (body: Json) => Response;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    setNewConsoleForTest(true);
    setConsoleSession({
      enabled: true,
      permissions: ['manage_account'],
      cache: new ConsoleReadCache({
        account: 'acct-1',
        scope: 'own',
        person: 'p',
        effectivePerson: 'p',
        accessRevision: '1',
      }),
    });
    calls = [];
    access = () => json(saved());
    previewReply = (body) =>
      json({
        ...saved(),
        samples: (body.tool_ids as string[]).map((tool_id) => ({
          tool_id,
          reason: 'read',
          before: view('blocked'),
          preview: view('allowed'),
        })),
      });
    sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const call: Call = {
          method: (init?.method || 'GET').toUpperCase(),
          url: String(input),
          body: init?.body ? JSON.parse(String(init.body)) : null,
        };
        calls.push(call);
        const path = new URL(call.url, location.origin).pathname;
        if (path.endsWith(`/agents/${AGENT}/access`)) return access();
        if (path.endsWith(`/agents/${AGENT}/access/preview`))
          return previewReply(call.body!);
        if (path.endsWith('/effective-access/choices'))
          return json({
            subjects: [],
            tools: [
              {
                kind: 'tool',
                id: TOOL,
                name: 'Read customer',
                detail: 'Billing',
              },
            ],
          });
        if (path.endsWith('/tool-sets'))
          return json([{ id: SET, name: 'Support tools', bound_callers: [] }]);
        return json({}, 404);
      });
  });

  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    setNewConsoleForTest(false);
  });

  async function mount(): Promise<AgentKeyCompare> {
    const el = await fixture<AgentKeyCompare>(
      html`<agent-key-compare .agentId=${AGENT}></agent-key-compare>`
    );
    await waitUntil(() => $(el, '[data-key]'), 'keys');
    return el;
  }

  const $ = <T extends Element = HTMLElement>(
    el: AgentKeyCompare,
    selector: string
  ) => el.shadowRoot!.querySelector<T>(selector);

  type Select = HTMLElement & { value: string | string[] };

  async function pick(
    el: AgentKeyCompare,
    selector: string,
    value: string | string[]
  ) {
    const select = $(el, selector) as Select;
    select.value = value;
    select.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
  }

  async function open(el: AgentKeyCompare, credential: string) {
    (
      $(el, `[data-key="${credential}"] [data-key-open]`) as HTMLElement
    ).click();
    await waitUntil(() => $(el, '[data-key-compare]'), 'compare');
  }

  const previews = () => calls.filter((c) => c.url.endsWith('/access/preview'));
  const writes = () =>
    calls.filter((c) => c.method !== 'GET' && !c.url.endsWith('/preview'));

  it('lists keys with their limit and no secret', async () => {
    const el = await mount();
    const text = el.shadowRoot!.textContent!;
    expect(text).to.contain('production key');
    expect(text).to.contain('Limited to Support tools');
    expect(text).to.contain('Not limited to a tool set');
    expect(text).not.to.contain('k-1');
  });

  it('compares a key no tool set limits with a chosen set', async () => {
    const el = await mount();
    await open(el, UNBOUND);
    await waitUntil(() => $(el, '[data-key-set] sl-option'), 'sets');
    const run = $(el, '[data-key-run]') as HTMLElement & { disabled: boolean };
    expect(run.disabled, 'needs a set and a call').to.equal(true);
    await pick(el, '[data-key-set]', SET);
    await pick(el, '[data-key-tools]', [TOOL]);
    run.click();
    await waitUntil(() => $(el, '[data-key-rows]'), 'rows');
    expect(previews()[0].body).to.deep.equal({
      revision: REV,
      key_tool_set_id: SET,
      tool_ids: [TOOL],
    });
    expect($(el, '[data-key-rows]')!.textContent).to.match(
      /Read customer[\s\S]*Saved\s+Refused\s+·\s+With this\s+key\s+Allowed/
    );
    expect(writes()).to.have.length(0);
  });

  it('compares an issued key through its own binding', async () => {
    const el = await mount();
    await open(el, BOUND);
    expect($(el, '[data-key-set]'), 'a bound key keeps its set').to.equal(null);
    await waitUntil(() => $(el, '[data-key-tools] sl-option'), 'tools');
    await pick(el, '[data-key-tools]', [TOOL]);
    ($(el, '[data-key-run]') as HTMLElement).click();
    await waitUntil(() => $(el, '[data-key-rows]'), 'rows');
    expect(previews()[0].body).to.deep.equal({
      revision: REV,
      credential_id: BOUND,
      tool_ids: [TOOL],
    });
  });

  it('discards the comparison on Cancel without a write', async () => {
    const el = await mount();
    await open(el, BOUND);
    await pick(el, '[data-key-tools]', [TOOL]);
    ($(el, '[data-key-cancel]') as HTMLElement).click();
    await el.updateComplete;
    expect($(el, '[data-key-compare]')).to.equal(null);
    expect(previews()).to.have.length(0);
    expect(writes()).to.have.length(0);
  });

  it('reads saved access again when it changed and asks to compare again', async () => {
    const el = await mount();
    await open(el, BOUND);
    await pick(el, '[data-key-tools]', [TOOL]);
    previewReply = () => json({ detail: 'Access changed.' }, 409);
    access = () => json(saved(NEXT));
    ($(el, '[data-key-run]') as HTMLElement).click();
    await waitUntil(() => $(el, '[data-key-compare] [role="alert"]'), 'stale');
    expect($(el, '[data-key-compare] [role="alert"]')!.textContent).to.contain(
      'Access changed since you compared.'
    );
    expect($(el, '[data-key-rows]')).to.equal(null);
    previewReply = (body) =>
      json({ ...saved(NEXT), samples: [], tool_ids: body.tool_ids });
    ($(el, '[data-key-run]') as HTMLElement).click();
    await waitUntil(() => previews().length === 2, 'compared again');
    expect(previews()[1].body!.revision).to.equal(NEXT);
  });

  it('shows no keys and no detail when comparing is refused', async () => {
    const el = await mount();
    await open(el, BOUND);
    await pick(el, '[data-key-tools]', [TOOL]);
    previewReply = () => json({ detail: 'secret detail' }, 403);
    ($(el, '[data-key-run]') as HTMLElement).click();
    await waitUntil(() => !$(el, '[data-key]'), 'denied');
    const text = el.shadowRoot!.textContent!;
    expect(text).to.contain('You cannot compare keys here.');
    expect(text).not.to.contain('secret detail');
    expect(text).not.to.contain('production key');
  });

  it('says a key or set is gone without showing a stale result', async () => {
    const el = await mount();
    await open(el, UNBOUND);
    await pick(el, '[data-key-set]', SET);
    await pick(el, '[data-key-tools]', [TOOL]);
    previewReply = () => json({ detail: 'gone' }, 404);
    ($(el, '[data-key-run]') as HTMLElement).click();
    await waitUntil(() => $(el, '[data-key-compare] [role="alert"]'), 'gone');
    expect($(el, '[data-key-compare] [role="alert"]')!.textContent).to.contain(
      'no longer available'
    );
  });

  it('caps the calls compared at five', async () => {
    const el = await mount();
    await open(el, BOUND);
    await pick(
      el,
      '[data-key-tools]',
      Array.from({ length: 7 }, (_, i) => `${SERVER}/tool_${i}`)
    );
    ($(el, '[data-key-run]') as HTMLElement).click();
    await waitUntil(() => previews().length === 1, 'compared');
    expect((previews()[0].body!.tool_ids as string[]).length).to.equal(
      MAX_COMPARED_TOOLS
    );
  });

  it('drops the keys and the comparison on sign-out', async () => {
    const el = await mount();
    await open(el, BOUND);
    const session = (
      await import('../console-session')
    ).currentConsoleSession();
    session!.cache.dispose();
    await el.updateComplete;
    expect($(el, '[data-key-compare]')).to.equal(null);
    expect($(el, '[data-key]')).to.equal(null);
  });

  it('fits a phone width without horizontal scrolling', async () => {
    const wrapper = await fixture<HTMLDivElement>(
      html`<div style="width: 358px">
        <agent-key-compare .agentId=${AGENT}></agent-key-compare>
      </div>`
    );
    const el = wrapper.querySelector('agent-key-compare')!;
    await waitUntil(() => $(el, '[data-key]'), 'keys');
    await open(el, UNBOUND);
    expect(el.scrollWidth).to.be.at.most(358);
  });
});
