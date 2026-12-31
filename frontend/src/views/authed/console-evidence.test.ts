import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../../test-helpers/live-gap';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';

import { ConsoleReadCache } from '../../console-read-cache';
import {
  beginConsoleSession,
  setConsoleSession,
  settleConsoleSession,
} from '../../console-session';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../../services/unified-websocket-manager';
import { auditRange, type AuditView } from './audit-view';
import {
  type ExportEvidence,
  verifyEvidence,
} from '../../components/export-evidence';
import './artifacts-view';
import './settings/records-view';

const instant = '2025-03-30T12:00:00Z';
const entry = {
  id: 'example',
  group: 'change:example',
  timestamp: instant,
  action: 'management_change',
  actor: 'Jane Doe',
  via_agent: true,
  decider: 'Reviewer',
  decision: 'approved',
  conversation_id: 'thread',
  details: {
    operation_id: 'update_policy',
    change: { target: 'Example policy' },
  },
  status: 'success',
  undo_reason: 'This change has no recorded inverse.',
  retention: { held: true },
};

function reply(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function table(element: HTMLElement): ShadowRoot | undefined | null {
  return element.shadowRoot?.querySelector('console-windowed-list')?.shadowRoot;
}

describe('Audit evidence in the new console', () => {
  let original: string;
  let cache: ConsoleReadCache;
  let fetchStub: sinon.SinonStub;
  let requests: { url: string; body: Record<string, unknown> }[];
  let failure: number;
  beforeEach(() => {
    original = location.href;
    localStorage.setItem('accessToken', 'example');
    history.replaceState(null, '', '/console/audit?q=policy');
    cache = new ConsoleReadCache({
      person: 'person',
      effectivePerson: 'person',
      account: 'account',
      scope: 'account',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    requests = [];
    failure = 0;
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      requests.push({ url, body: JSON.parse(String(init?.body || '{}')) });
      if (url.includes('/count')) return reply({ matched: 1, total: 2 });
      if (url.includes('/preview'))
        return reply({
          full_period: true,
          download_seconds: 300,
          digest: 'example',
          manifest: {
            account_id: 'account',
            counts: { events: 1 },
            redactions: [],
            retention: {},
            omissions: [],
          },
        });
      if (url.includes('/events/'))
        return failure
          ? reply({}, failure)
          : reply({ items: [entry], nextCursor: null, focus_at: instant });
      return reply([]);
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    sinon.restore();
    history.replaceState(null, '', original);
  });

  it('leaves the outlet skeleton in charge until the frame is known', async () => {
    beginConsoleSession();
    try {
      const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
      expect(!!view.shadowRoot!.querySelector('view-header')).to.be.false;
      expect(requests).to.be.empty;
      settleConsoleSession();
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      expect(
        requests.filter(({ url }) => url.includes('/events/page'))
      ).to.have.length(1);
      expect(
        requests.filter(({ url }) => url.endsWith('/events/count'))
      ).to.have.length(1);
    } finally {
      settleConsoleSession();
    }
  });

  it('announces new events without moving the list', async () => {
    let announce: (message: unknown) => void = () => {};
    let connection: (state: ConnectionState) => void = () => {};
    (unifiedWebSocketManager.subscribe as sinon.SinonStub).callsFake(
      (_topic, callback) => {
        announce = callback;
        return () => {};
      }
    );
    sinon
      .stub(unifiedWebSocketManager, 'onStateChange')
      .callsFake((listener) => {
        connection = listener;
        listener(ConnectionState.CONNECTED);
        return () => {};
      });
    const clock = sinon.useFakeTimers({ toFake: ['setTimeout'] });
    try {
      const mounted = fixture<AuditView>(html`<audit-view></audit-view>`);
      await clock.tickAsync(100);
      const view = await mounted;
      const reads = () =>
        requests.filter(({ url }) => url.includes('/events/page')).length;
      const line = () =>
        view
          .shadowRoot!.querySelector('[data-testid=audit-live]')!
          .textContent!.replace(/\s+/g, ' ')
          .trim();
      for (let i = 0; i < 50 && !table(view)?.querySelector('.name a'); i++)
        await clock.tickAsync(20);
      expect(reads()).to.equal(1);
      // No facts of an event nobody chose.
      expect(view.shadowRoot!.querySelector('.record-facts')).to.equal(null);
      expect(line()).to.contain('Live.');
      const event = (id: string) => ({ payload: { audit_log_id: id } });
      announce(event('new-1'));
      announce(event('new-1'));
      announce(event('new-2'));
      announce(event(entry.id));
      await clock.tickAsync(120_000);
      await view.updateComplete;
      expect(line()).to.equal('2 new events in this account · Show');
      expect(reads(), 'the list stays as it was read').to.equal(1);
      view
        .shadowRoot!.querySelector<HTMLElement>(
          '[data-testid=audit-live] button'
        )!
        .click();
      for (let i = 0; i < 50 && reads() < 2; i++) await clock.tickAsync(20);
      expect(reads()).to.equal(2);
      await view.updateComplete;
      expect(line()).to.contain('Live.');
      connection(ConnectionState.RECONNECTING);
      await view.updateComplete;
      expect(line()).to.contain('Not live.');
      // What happened meanwhile is unknown: say so, and do not move the list.
      startLive();
      dropLive();
      returnLive();
      connection(ConnectionState.CONNECTED);
      await clock.tickAsync(20);
      await view.updateComplete;
      expect(line()).to.contain('Events may be missing. Refresh');
      expect(reads()).to.equal(2);
    } finally {
      endLive();
      clock.restore();
    }
  });

  it('keeps the OAuth caller on a policy row with a separate decider', async () => {
    const saved = { ...entry };
    Object.assign(entry, {
      action: 'policy_require_approval',
      actor: 'Notebook, signed in as Jane Doe',
      via_agent: false,
      details: { runtime_principal_type: 'mcp_oauth' },
    });
    try {
      const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      expect(
        table(view)!.querySelector('.name a')!.closest('tr')!.textContent
      ).to.contain(entry.actor);
    } finally {
      Object.assign(entry, saved);
    }
  });

  it('keeps the original requester on an approval with a separate reviewer', async () => {
    const saved = { ...entry };
    Object.assign(entry, {
      action: 'approval_approved',
      via_agent: false,
      actor: 'Notebook, signed in as Jane Doe',
      approval: { actor: 'Notebook, signed in as Jane Doe' },
    });
    try {
      const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      expect(
        table(view)!.querySelector('.name a')!.closest('tr')!.textContent
      ).to.contain(entry.actor);
    } finally {
      Object.assign(entry, saved);
      Reflect.deleteProperty(entry, 'approval');
    }
  });

  it('names the agent that made a call once, never "System"', async () => {
    const saved = { ...entry };
    Object.assign(entry, {
      actor: 'Example Agent',
      actor_kind: 'agent',
      agent: 'Example Agent',
      via_agent: false,
      decider: null,
    });
    try {
      const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      const row = table(view)!.querySelector('.name a')!.closest('tr')!;
      expect(row.textContent).not.to.contain('System');
      expect(table(view)!.querySelector('.name a')!.textContent).not.to.contain(
        'Example Agent'
      );
      expect(row.textContent).to.contain('Example Agent');
    } finally {
      Object.assign(entry, saved);
    }
  });

  it('names the agent, its owner and key, and the cost of a model request', async () => {
    const saved = { ...entry };
    Object.assign(entry, {
      action: 'model_gateway_request',
      actor: 'Example Agent',
      actor_kind: 'agent',
      agent: 'Example Agent',
      agent_owner: 'Sam Lee',
      via_agent: false,
      approval: null,
      decider: null,
      details: {
        api_key_name: 'Example key',
        total_tokens: 1200,
        estimated_cost: 0.25,
      },
    });
    try {
      const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      const text = () =>
        table(view)!
          .querySelector('.name a')!
          .closest('tr')!
          .textContent!.replace(/\s+/g, ' ');
      expect(text()).to.contain('Example Agent · ');
      expect(text()).to.contain('1,200 tok');
      expect(text()).to.contain('$0.25');
      // Under the name and the time, where a narrow column does not cut it.
      const spent = table(view)!.querySelector<HTMLElement>('.spent')!;
      expect(spent.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
        '1,200 tok · $0.25'
      );
      expect(getComputedStyle(spent).display).to.equal('block');
    } finally {
      Object.assign(entry, saved);
    }
  });

  for (const [name, change, said] of [
    [
      'names the key of a request that no recorded agent made',
      {
        action: 'model_gateway_request',
        details: { api_key_name: 'Example key' },
      },
      'Key Example key',
    ],
    [
      'never calls an unnamed caller of a rule the system',
      { action: 'policy_allow', details: {} },
      'Not recorded',
    ],
  ] as const)
    it(name, async () => {
      const saved = { ...entry };
      Object.assign(
        entry,
        {
          actor: null,
          actor_kind: null,
          agent: null,
          user_id: null,
          via_agent: false,
          approval: null,
          decider: null,
        },
        change
      );
      try {
        const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
        await waitUntil(() => !!table(view)?.querySelector('.name a'));
        expect(table(view)!.textContent).to.contain(said);
        expect(table(view)!.textContent).not.to.contain('System');
      } finally {
        Object.assign(entry, saved);
      }
    });

  it('names Preloop as the sender of a notice, not the reviewer', async () => {
    const saved = { ...entry };
    Object.assign(entry, {
      action: 'approval_notification_sent',
      actor: null,
      actor_kind: null,
      agent: 'Example Agent',
      via_agent: false,
      decider: 'Jane Doe',
    });
    try {
      const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      const row = table(view)!.querySelector('.name a')!.closest('tr')!;
      expect(row.textContent).to.contain('Preloop ·');
      expect(row.textContent).not.to.contain('Not recorded');
      expect(row.textContent).not.to.contain('Jane Doe ·');
    } finally {
      Object.assign(entry, saved);
    }
  });

  it('says what the default range leaves out and widens it in one press', async () => {
    history.replaceState(null, '', '/console/audit');
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    await waitUntil(() => !!table(view)?.querySelector('.name a'));
    const note = () =>
      view.shadowRoot!.querySelector<HTMLElement>('[data-range-note]');
    const days = () => {
      const { start, end } = requests
        .filter(({ url }) => url.includes('/events/page'))
        .at(-1)!.body as { start: string; end: string };
      return Math.round((Date.parse(end) - Date.parse(start)) / 86400000);
    };
    expect(days()).to.equal(1);
    expect(note()!.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'Only the last 24 hours. Earlier events are not counted. Show 7 days'
    );
    expect(
      Boolean(note()!.previousElementSibling?.matches('.record-count'))
    ).to.equal(true);
    note()!.querySelector('button')!.click();
    await waitUntil(() => days() === 7);
    expect(new URL(location.href).searchParams.get('range')).to.equal('7d');
    await waitUntil(() => note()?.textContent?.includes('30 days'));
  });

  it('starts Today at midnight in the displayed time zone', () => {
    const now = new Date(2026, 1, 1, 4, 30);
    expect(auditRange('today', now)).to.deep.equal({
      start: new Date(2026, 1, 1).toISOString(),
      end: now.toISOString(),
    });
  });
  describe('grouped by call', () => {
    const at = '2025-03-30T12:00:00Z';
    const call = {
      correlation_id: 'call',
      outcome: 'executed',
      primary_event: {
        id: 'primary',
        action: 'tool_call',
        status: 'success',
        timestamp: at,
        details: { tool_name: 'example_tool', runtime_principal_name: 'Agent' },
      },
      sub_events: [
        {
          id: 'rule',
          action: 'policy_require_approval',
          status: 'require_approval',
          timestamp: at,
          details: { rule_description: 'Example rule' },
        },
        {
          id: 'asked',
          action: 'approval_created',
          status: 'pending',
          timestamp: at,
          details: {},
        },
        {
          id: 'decided',
          action: 'approval_approved',
          status: 'approved',
          timestamp: '2025-03-30T12:01:00Z',
          details: {},
        },
      ],
    };
    let answer: { groups: unknown[]; total: number; total_capped?: boolean };
    const grouped = () =>
      requests
        .filter(({ url }) => url.includes('/audit-logs/grouped?'))
        .map(({ url }) => new URL(url, location.origin).searchParams);
    const text = (view: AuditView) =>
      view.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    const press = (view: AuditView, label: string) =>
      [...view.shadowRoot!.querySelectorAll('button')]
        .find((button) => button.textContent!.includes(label))!
        .click();
    const open = async (query: string) => {
      history.replaceState(null, '', '/console/audit' + query);
      return fixture<AuditView>(html`<audit-view></audit-view>`);
    };
    const ready = (view: AuditView) =>
      waitUntil(() => view.shadowRoot!.querySelector('.timeline-group'));

    beforeEach(() => {
      answer = { groups: [call], total: 1 };
      fetchStub
        .withArgs(sinon.match(/audit-logs\/grouped/))
        .callsFake(async (input) => {
          requests.push({ url: String(input), body: {} });
          return reply(answer);
        });
    });

    it('shows one sign-in once and keeps its second record inside', async () => {
      const record = (id: string, action: string, second: number) => ({
        correlation_id: null,
        outcome: 'success',
        primary_event: {
          id,
          action,
          status: 'success',
          user_id: 'person',
          timestamp: `2025-03-30T12:00:0${second}Z`,
          details: {},
        },
        sub_events: [],
      });
      answer = {
        groups: [
          record('security', 'auth.login.succeeded', 1),
          record('account', 'user.login', 1),
          call,
        ],
        total: 3,
      };
      const view = await open('?view=calls');
      await ready(view);
      const rows = view.shadowRoot!.querySelectorAll('.timeline-group');
      expect(rows).to.have.length(2);
      rows[0].querySelector<HTMLElement>('.expand-toggle')!.click();
      await waitUntil(() => rows[0].querySelector('.sub-event-row'));
      expect(rows[0].querySelectorAll('.sub-event-row')).to.have.length(1);
    });

    it('keeps the event list as the default and the choice in the address', async () => {
      const view = await open('?range=7d&outcome=executed');
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      expect(grouped()).to.have.length(0);
      const events = requests.find(({ url }) => url.includes('/events/page'))!
        .body as { start: string; end: string };

      press(view, 'Group by call');
      await ready(view);
      const address = new URL(location.href).searchParams;
      expect(address.get('view')).to.equal('calls');
      expect(address.get('range')).to.equal('7d');
      const [asked] = grouped();
      expect(asked.getAll('outcome')).to.deep.equal(['executed']);
      const span =
        Date.parse(asked.get('end_date')!) -
        Date.parse(asked.get('start_date')!);
      expect(span).to.equal(
        Date.parse(events.end) - Date.parse(events.start) - 1
      );
      expect(text(view)).to.include('Only the last 7 days.');
      expect(text(view)).to.include('check the newest 5,000 entries');

      press(view, 'Group by call');
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      expect(new URL(location.href).searchParams.has('view')).to.equal(false);
      expect(grouped()).to.have.length(1);
    });

    it('shows one line per call and opens its events', async () => {
      const view = await open('?view=calls');
      await ready(view);
      const root = view.shadowRoot!;
      expect(root.querySelectorAll('.timeline-group')).to.have.length(1);
      expect(root.querySelector('.why')!.textContent).to.equal(
        'Rule: Example rule · approved after 1m'
      );
      expect(root.querySelector('.record-count')!.textContent!.trim()).to.equal(
        '1 entry'
      );
      expect(root.querySelector('.sub-event-row')).to.equal(null);
      root.querySelector<HTMLButtonElement>('.expand-toggle')!.click();
      await view.updateComplete;
      expect(root.querySelectorAll('.sub-event-row')).to.have.length(3);
      expect(requests.some(({ url }) => url.includes('/events/page'))).to.equal(
        false
      );
    });

    it('widens the period in the same view', async () => {
      const view = await open('?view=calls');
      await ready(view);
      view
        .shadowRoot!.querySelector<HTMLButtonElement>('[data-wider-range]')!
        .click();
      await waitUntil(() => grouped().length === 2);
      const params = grouped()[1];
      const days =
        (Date.parse(params.get('end_date')!) -
          Date.parse(params.get('start_date')!)) /
        86400000;
      expect(Math.round(days)).to.equal(7);
      expect(new URL(location.href).search).to.include('view=calls');
    });

    it('never ignores a filter it cannot apply', async () => {
      const view = await open('?view=calls&q=policy&agent=Example&range=30d');
      await waitUntil(() =>
        view.shadowRoot!.querySelector('[data-events-only]')
      );
      expect(text(view)).to.include(
        'Grouping by call cannot use: search, agent.'
      );
      expect(grouped()).to.have.length(0);
      press(view, 'Remove and group');
      await ready(view);
      const address = new URL(location.href).searchParams;
      expect(address.has('q') || address.has('agent')).to.equal(false);
      expect(address.get('range')).to.equal('30d');
    });

    it('says when a period is empty or the read failed', async () => {
      answer = { groups: [], total: 0 };
      const view = await open('?view=calls');
      await waitUntil(() =>
        text(view).includes('No events in the last 24 hours')
      );
      fetchStub
        .withArgs(sinon.match(/audit-logs\/grouped/))
        .callsFake(async () => reply({}, 500));
      view
        .shadowRoot!.querySelector<HTMLButtonElement>('[data-wider-range]')!
        .click();
      await waitUntil(() => text(view).includes('Could not load the calls.'));
      expect(text(view)).not.to.include('No events');
    });
  });

  it('offers a wider range when the last 24 hours are empty', async () => {
    history.replaceState(null, '', '/console/audit');
    fetchStub.callsFake(async (input) =>
      String(input).includes('/count')
        ? reply({ matched: 0, total: 0 })
        : String(input).includes('/events/')
          ? reply({ items: [], nextCursor: null })
          : reply([])
    );
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    await waitUntil(() =>
      view.shadowRoot!.textContent!.includes('No events in the last 24 hours')
    );
    expect(
      Boolean(view.shadowRoot!.querySelector('[data-wider-range]'))
    ).to.equal(true);
    expect(view.shadowRoot!.textContent).to.include('Connect an agent');
  });

  it('does not rebuild the classic timeline when the pager disconnects', async () => {
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    await waitUntil(() => !!table(view)?.querySelector('.name a'));
    view.remove();
    await view.updateComplete;
    expect(!!view.shadowRoot!.querySelector('.audit-view')).to.be.false;
  });

  it('renders the Records skeleton on the first update in a resolved frame', async () => {
    setConsoleSession({ enabled: true, permissions: ['view_policies'], cache });
    fetchStub.callsFake(async (url) =>
      String(url).includes('settings')
        ? reply({ classes: [{ record_class: 'audit', days: 180 }] })
        : reply({ total: 0 })
    );
    const host = await fixture(html`<div></div>`);
    const view = document.createElement('records-view');
    host.append(view);
    await view.updateComplete;
    const root = view.shadowRoot!;
    expect(!!root.querySelector('[data-skeleton-row]')).to.be.true;
    expect(root.querySelector('sl-spinner')).not.to.exist;
    await waitUntil(() => !!root.querySelector('button.class-row'));
    expect(root.textContent).to.contain('180 days');
  });

  for (const first of ['keys', 'retention']) {
    it(`keeps Records rows in place with ${first} first`, async () => {
      const keys = sinon.promise<Response>();
      const retention = sinon.promise<Response>();
      fetchStub.callsFake(async (url) => {
        if (String(url).endsWith('/signing/keys')) return keys;
        if (String(url).endsWith('/retention/settings')) return retention;
        return reply({});
      });
      const view = await fixture(html`<records-view></records-view>`);
      const root = view.shadowRoot!;
      const slots = () => [...root.querySelectorAll('.class-row:not(.labels)')];
      const positions = () =>
        slots().map((row) => row.getBoundingClientRect().top);
      const initial = positions();
      expect(initial).to.have.length(6);
      const loadKeys = () => keys.resolve(reply({ keys: [] }));
      const loadRetention = () =>
        retention.resolve(
          reply({
            classes: [
              'audit',
              'approvals',
              'evidence',
              'runtime_sessions',
              'usage',
            ].map((record_class) => ({ record_class, days: 180 })),
          })
        );
      const [loadFirst, loadRest] =
        first === 'keys'
          ? [loadKeys, loadRetention]
          : [loadRetention, loadKeys];
      loadFirst();
      await waitUntil(() => !!root.querySelector('button.class-row'));
      expect(positions()).to.eql(initial);
      const ready = root.querySelector<HTMLButtonElement>('button.class-row')!;
      expect(ready.textContent).to.contain(
        first === 'keys' ? 'Signing keys' : 'Audit events'
      );
      ready.focus();
      loadRest();
      await waitUntil(() => !root.querySelector('[data-skeleton-row]'));
      expect(positions()).to.eql(initial);
      expect(root.activeElement === ready).to.be.true;
      expect(slots()[5].textContent).to.contain('Signing keys');
    });
  }

  it('builds the export form on demand and returns focus on close', async () => {
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    await waitUntil(() => !!table(view)?.querySelector('.name a'));
    const root = view.shadowRoot!;
    const panel = root.querySelector<ExportEvidence>('export-evidence')!;
    const trigger = root.querySelector<HTMLButtonElement>('aside button.link')!;
    expect(!!panel.shadowRoot!.querySelector('dialog')).to.be.false;
    for (let i = 0; i < 2; i++) {
      trigger.focus();
      trigger.click();
      await waitUntil(() => !!panel.shadowRoot!.querySelector('dialog[open]'));
      panel
        .shadowRoot!.querySelector<HTMLButtonElement>('[aria-label="Close"]')!
        .click();
      await panel.updateComplete;
      expect(root.activeElement === trigger).to.be.true;
    }
    expect(
      requests.filter(({ url }) => url.endsWith('/preview'))
    ).to.have.length(2);
  });

  it('cancels a pending export open when the scope goes away', async () => {
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    await waitUntil(() => !!table(view)?.querySelector('.name a'));
    const panel =
      view.shadowRoot!.querySelector<ExportEvidence>('export-evidence')!;
    const opening = panel.open({ start: instant, end: '2025-03-31T12:00:00Z' });
    cache.dispose();
    await opening;
    expect(requests.some(({ url }) => url.endsWith('/preview'))).to.be.false;
    expect(!!panel.shadowRoot!.querySelector('dialog[open]')).to.be.false;
  });

  it('explains a completed reversal without offering Undo again', async () => {
    const undone = { ...entry, undo_reason: 'This change was already undone.' };
    fetchStub.callsFake(async (url) =>
      String(url).includes('/count')
        ? reply({ matched: 1, total: 1 })
        : reply({ items: [undone], nextCursor: null, focus_at: instant })
    );
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    await waitUntil(() => !!table(view)?.querySelector('.name a'));
    const name = table(view)!.querySelector('.name')!;
    expect(name.textContent).to.contain(undone.undo_reason);
    expect(name.querySelector('button')).not.to.exist;
  });

  for (const width of [390, 820, 1280, 1440]) {
    it(`links the agent, exposes Undo and restores filters at ${width}px`, async () => {
      await setViewport({ width, height: 844 });
      const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      const name = table(view)!.querySelector('.name')!;
      expect(name.textContent).to.contain('Jane Doe, via Preloop agent');
      expect(name.textContent).to.contain(entry.undo_reason);
      expect(name.querySelector('button')!.disabled).to.equal(true);
      expect(name.querySelector('a[href*="thread"]')).to.exist;
      const root = view.shadowRoot!;
      root.querySelector<HTMLButtonElement>('[aria-pressed]')!.click();
      await waitUntil(() => requests.some((r) => r.body.via_agent === true));
      await waitUntil(() => !!table(view)?.querySelector('.name a'));
      const saved = location.href;
      table(view)!.querySelector<HTMLAnchorElement>('.name a')!.click();
      await waitUntil(() => !!root.querySelector('#selected-event article'));
      expect(root.querySelector('#selected-event')!.textContent).to.contain(
        'Reviewer'
      );
      root.querySelector<HTMLElement>('view-header sl-button')!.click();
      await waitUntil(() => requests.some((r) => r.url.endsWith('/preview')));
      const body = requests.find((r) => r.url.endsWith('/preview'))!.body;
      expect(body.events).to.include({ group_id: entry.group });
      expect(body.include_files).to.equal(false);
      const dialog = root
        .querySelector<ExportEvidence>('export-evidence')!
        .shadowRoot!.querySelector('dialog')!;
      dialog.dispatchEvent(new Event('cancel'));
      expect(dialog.open).to.equal(false);
      history.replaceState(null, '', saved);
      window.dispatchEvent(new PopStateEvent('popstate'));
      await view.updateComplete;
      expect(root.querySelector('#selected-event')).not.to.exist;
      expect(
        root.querySelector<HTMLInputElement>('input[type=search]')!.value
      ).to.equal('policy');
    });
  }

  it('gives every open filter room for its value and the results the full width', async () => {
    await setViewport({ width: 1440, height: 900 });
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    // The page beside the open sidebar.
    view.style.cssText = 'display: block; width: 1144px';
    const root = view.shadowRoot!;
    await waitUntil(() => !!table(view)?.querySelector('.name a'));
    const results = root.querySelector('.record-table')!;
    const beside = results.getBoundingClientRect().width;
    expect(beside).to.be.lessThan(800);
    [...root.querySelectorAll<HTMLElement>('button')]
      .find((b) => b.textContent!.trim() === 'Filters')!
      .click();
    await waitUntil(() => root.querySelector('.filter-bar'));
    const fields = [
      ...root.querySelectorAll('.filter-bar :is(sl-input, sl-select)'),
      ...root.querySelectorAll('.record-fields label'),
    ];
    expect(fields).to.have.length(13);
    for (const field of fields)
      expect(
        field.getBoundingClientRect().width,
        field.getAttribute('label') ?? field.textContent!
      ).to.be.at.least(147);
    const selects = [
      ...root.querySelectorAll<HTMLSelectElement>('.record-fields select'),
    ];
    expect(selects).to.have.length(2);
    for (const select of selects)
      expect(getComputedStyle(select).appearance).to.equal('none');
    expect(results.getBoundingClientRect().width).to.be.greaterThan(1100);
    // The guidance is still there, below the results.
    expect(
      root.querySelector('aside')!.getBoundingClientRect().top
    ).to.be.at.least(results.getBoundingClientRect().bottom);
  });

  it('resolves a case entry as a child event and closes its legacy link', async () => {
    history.replaceState(null, '', '/console/audit?entry=example');
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('#selected-event article')
    );
    expect(requests.some((r) => r.url.includes('group?reference=example'))).to
      .be.true;
    view
      .shadowRoot!.querySelector<HTMLButtonElement>('#selected-event button')!
      .click();
    await view.updateComplete;
    expect(location.search).not.to.contain('entry=');
    expect(view.shadowRoot!.querySelector('#selected-event')).not.to.exist;
  });

  for (const key of ['approval_id', 'flow_execution_id']) {
    it(
      'applies the case link to counts, rows and export across all dates for ' +
        key,
      async () => {
        const id = '00000000-0000-4000-8000-000000000001';
        history.replaceState(null, '', '/console/audit?' + key + '=' + id);
        const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
        await waitUntil(() => !!table(view)?.querySelector('.name a'));
        const linked = requests.filter((r) => r.url.includes('/events/'));
        expect(linked).to.have.length(2);
        for (const { body } of linked)
          expect(body).to.include({ [key]: id, start: '1970-01-01T00:00:00Z' });
        view
          .shadowRoot!.querySelector<HTMLElement>('view-header sl-button')!
          .click();
        await waitUntil(() => requests.some((r) => r.url.endsWith('/preview')));
        expect(
          requests.find((r) => r.url.endsWith('/preview'))!.body.events
        ).to.include({ [key]: id });
      }
    );
  }

  it('reports an audit page timeout and offers Retry', async () => {
    failure = 504;
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('[role=alert] button')
    );
    expect(view.shadowRoot!.textContent).to.contain('Events timed out');
  });

  it('retries failed reads and clears a cached row when access is lost', async () => {
    failure = 503;
    const view = await fixture<AuditView>(html`<audit-view></audit-view>`);
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('[role=alert] button')
    );
    failure = 0;
    view
      .shadowRoot!.querySelector<HTMLButtonElement>('[role=alert] button')!
      .click();
    await waitUntil(() => !!table(view)?.querySelector('.name a'));
    failure = 403;
    window.dispatchEvent(new PopStateEvent('popstate'));
    await waitUntil(() => cache.disposed);
    await view.updateComplete;
    expect(table(view)).not.to.exist;
    expect(view.shadowRoot!.textContent).not.to.contain(entry.actor);
  });

  it('keeps audit actions private for a policy reader', async () => {
    await setViewport({ width: 390, height: 844 });
    setConsoleSession({ enabled: true, permissions: ['view_policies'], cache });
    fetchStub.callsFake(async (url) =>
      String(url).includes('settings')
        ? reply({
            classes: [{ record_class: 'audit', days: 180, source: 'account' }],
          })
        : reply({ total: 0 })
    );
    const view = await fixture(html`<records-view></records-view>`);
    await waitUntil(() => !!view.shadowRoot!.querySelector('button.class-row'));
    const trigger =
      view.shadowRoot!.querySelector<HTMLButtonElement>('button.class-row')!;
    trigger.focus();
    trigger.click();
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('#retention td[data-label="Days"]')
    );
    const days = view.shadowRoot!.querySelector(
      '#retention td[data-label="Days"]'
    )!;
    expect(getComputedStyle(days).display).to.equal('grid');
    view
      .shadowRoot!.querySelector<HTMLButtonElement>(
        '#record-controls > button'
      )!
      .click();
    expect(view.shadowRoot!.activeElement).to.equal(trigger);
    expect(view.shadowRoot!.textContent).to.contain('180 days');
    expect(view.shadowRoot!.textContent).not.to.contain('Export evidence');
    expect(fetchStub.args.some(([url]) => String(url).includes('/signing/'))).to
      .be.false;
  });

  it('keeps metadata and session links after a payload expires', async () => {
    fetchStub.callsFake(async (url) =>
      String(url).includes('/count')
        ? reply({ matched: 1, total: 1 })
        : reply({
            items: [
              {
                id: 'one',
                runtime_session_id: 'run',
                name: 'example.txt',
                size_bytes: 4,
                availability: 'expired',
                kind: 'document',
                retention: { held: true },
                created_at: instant,
                labels: {},
                sha256: 'example',
              },
            ],
            nextCursor: null,
          })
    );
    const view = await fixture<HTMLElement>(
      html`<artifacts-view></artifacts-view>`
    );
    await waitUntil(() => !!table(view)?.querySelector('.action button'));
    table(view)!.querySelector<HTMLButtonElement>('.action button')!.click();
    await waitUntil(() =>
      table(view)!.textContent!.includes('Metadata retained')
    );
    expect(table(view)!.textContent).to.contain('Open session');
    expect(table(view)!.textContent).not.to.contain('Download file');
    expect(table(view)!.textContent).not.to.contain('Include in export');
  });

  it('uses local calendar boundaries for Last night', () => {
    const { start, end } = auditRange('night', new Date(2025, 2, 30, 15));
    expect(new Date(start)).to.eql(new Date(2025, 2, 29, 18));
    expect(new Date(end)).to.eql(new Date(2025, 2, 30, 6));
  });

  it('stops on an altered archive before decompression or saving', async () => {
    try {
      await verifyEvidence(
        new ArrayBuffer(1),
        'incorrect',
        { job_id: 'one', expires_at: instant, digest: 'bad', key_id: 'key' },
        'account',
        []
      );
      expect.fail('Unexpected success');
    } catch (error) {
      expect((error as Error).message).to.include('Invalid archive');
    }
  });
});
