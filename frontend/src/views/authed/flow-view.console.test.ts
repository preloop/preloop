import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './flow-view';
import { setNewConsoleForTest } from '../../utils/console-preferences';
import { setConsoleSession } from '../../console-session';
import { ConsoleReadCache } from '../../console-read-cache';
import type { FlowView } from './flow-view';

/** Synthetic data only. */
const FLOW = {
  id: 'flow-1',
  name: 'Review every pull request',
  agent_type: 'codex',
  is_enabled: true,
  revision: 4,
  trigger_event_source: 'webhook',
  trigger_event_types: ['webhook'],
  ai_model_id: 'model-1',
  ai_model_name: 'Synthetic reviewer',
  prompt_template: 'Review the change.',
  allowed_mcp_servers: ['preloop-mcp'],
  allowed_mcp_tools: [{ name: 'get_pull_request' }, { name: 'add_comment' }],
  git_clone_config: { review_publication: { required: true } },
  execution_stats: {
    total_execs: 2,
    estimated_cost: 0.08,
    runs: 2,
    failed: 1,
    first_execution_id: 'run-1',
  },
};

const RUNS = [
  {
    id: 'run-2',
    estimated_cost: 0.08,
    cost_is_partial: true,
    flow_id: 'flow-1',
    status: 'SUCCEEDED',
    start_time: new Date(Date.now() - 60_000).toISOString(),
  },
  {
    id: 'run-1',
    flow_id: 'flow-1',
    status: 'FAILED',
    start_time: new Date(Date.now() - 3_600_000).toISOString(),
  },
];

interface Api {
  flow?: Record<string, unknown> | (() => Response | Promise<Response>);
  runs?: (url: URL) => { rows: unknown[]; total: number | null };
  permissions?: string[];
  profileReady?: Promise<void>;
  preview?: (init: RequestInit) => Response;
  save?: (init: RequestInit) => Response;
}

function json(
  data: unknown,
  status = 200,
  headers: Record<string, string> = {}
) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });
}

function stubApi(api: Api = {}) {
  return sinon
    .stub(window, 'fetch')
    .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), window.location.origin);
      const path = url.pathname;
      if (path.endsWith('/auth/users/me')) {
        if (api.profileReady) await api.profileReady;
        return json({
          id: 'user-1',
          permissions: api.permissions ?? [
            'view_flows',
            'edit_flows',
            'view_cost',
          ],
        });
      }
      if (path === '/api/v1/flows/executions') {
        const page = api.runs?.(url) ?? { rows: RUNS, total: RUNS.length };
        return json(
          page.rows,
          200,
          page.total === null ? {} : { 'X-Total-Count': String(page.total) }
        );
      }
      if (path === '/api/v1/flows/flow-1/edit-preview')
        return api.preview!(init!);
      if (path === '/api/v1/flows/flow-1' && init?.method === 'PUT')
        return api.save!(init);
      if (path === '/api/v1/flows/flow-1') {
        const flow = api.flow ?? FLOW;
        return typeof flow === 'function' ? flow() : json(flow);
      }
      if (path.endsWith('/review-cost'))
        return json({
          days: 30,
          cost: 0.08,
          attempts: 2,
          posted: 2,
          unpriced_requests: 0,
          complete: true,
          per_review: 0.04,
          first_posted: null,
          latest_posted: null,
        });
      return json([]);
    });
}

async function mount(search = ''): Promise<FlowView> {
  window.history.replaceState(null, '', `/console/flows/flow-1${search}`);
  const el = document.createElement('flow-view') as FlowView;
  el.onBeforeEnter({ params: { flowId: 'flow-1' }, search });
  return fixture<FlowView>(html`${el}`);
}

const q = (el: Element, selector: string) =>
  el.shadowRoot!.querySelector(selector) as HTMLElement | null;
const text = (node: Element | null) =>
  (node?.textContent ?? '').replace(/\s+/g, ' ').trim();

describe('FlowView in the new console', () => {
  let fetch: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    setNewConsoleForTest(true);
  });

  afterEach(() => {
    fetch?.restore();
    setNewConsoleForTest(false);
    localStorage.clear();
    window.history.replaceState(null, '', '/');
  });

  it('paints title, tabs, neighbour and case slots before the flow arrives', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch = stubApi({
      flow: async () => {
        await held;
        return json(FLOW);
      },
    });
    const el = await mount();
    expect(q(el, 'sl-spinner')).to.equal(null);
    expect(q(el, '[data-testid="flow-title"] .stroke')).to.exist;
    expect(el.shadowRoot!.querySelectorAll('[role="tab"]')).to.have.length(4);
    expect(q(el, '.flow-related [data-skeleton-row]')).to.exist;
    expect(q(el, '[data-skeleton-facts]')).to.exist;
    expect(text(q(el, '[data-testid="flow-title"]'))).to.equal('Flow');
    expect(q(el, '.cases [data-case-filter]')!.hasAttribute('disabled')).to.be
      .true;
    expect(
      el.shadowRoot!.querySelectorAll('.cases [data-skeleton-row]').length
    ).to.be.at.least(10);
    release();
    await waitUntil(() => !!q(el, '.flow-page[aria-busy="false"]'));
    expect(text(q(el, '[data-testid="flow-title"]'))).to.equal(
      'Review every pull request'
    );
  });

  it('does not present the live flow as an earlier proposal revision', async () => {
    fetch = stubApi();
    const el = await mount('?revision=3');
    await waitUntil(() =>
      text(q(el, '.flow-page')).includes('Revision 3 is unavailable')
    );
    expect(q(el, '.flow-page a[href="/console/flows/flow-1"]')).to.exist;
    expect(q(el, '[data-testid="flow-state"]')).to.equal(null);
  });

  it('names the browser tab Flow while loading, then after the flow', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch = stubApi({
      flow: async () => {
        await held;
        return json(FLOW);
      },
    });
    document.title = 'Marketing default';
    const el = await mount();
    await el.updateComplete;
    expect(document.title).to.match(/^Flow( · .+)?$/);
    release();
    await waitUntil(() => !!q(el, '.flow-page[aria-busy="false"]'));
    await el.updateComplete;
    expect(document.title).to.match(/^Review every pull request( · .+)?$/);
  });

  it('states name, state, trigger and runner with one primary', async () => {
    fetch = stubApi();
    const el = await mount();
    await waitUntil(
      () => (el as any).flowReady && (el as any).permissionsKnown
    );
    await el.updateComplete;
    expect(text(q(el, '[data-testid="flow-state"]'))).to.equal('Enabled');
    expect(text(q(el, '[data-testid="flow-sentence"]'))).to.contain(
      'Webhook. Codex CLI runs on a hosted runner.'
    );
    const primaries = [
      ...el.shadowRoot!.querySelectorAll(
        '.flow-head sl-button[variant="primary"]'
      ),
    ];
    expect(primaries).to.have.length(1);
    expect(text(primaries[0]!)).to.equal('Edit flow');
    expect(primaries[0]!.getAttribute('href')).to.equal(
      '/console/flows/flow-1?edit=true'
    );
    expect(q(el, 'resource-actions')!.hasAttribute('menu-only')).to.equal(true);
    const tabs = [...el.shadowRoot!.querySelectorAll('[role="tab"]')].map(text);
    expect(tabs).to.deep.equal(['Activity', 'Setup', 'Access', 'Cost']);
  });

  it('offers Open runs to a reader instead of Edit flow', async () => {
    fetch = stubApi({ permissions: ['view_flows'] });
    const el = await mount();
    await waitUntil(
      () => (el as any).flowReady && (el as any).permissionsKnown
    );
    await el.updateComplete;
    const primary = q(el, '[data-testid="flow-primary"]')!;
    expect(text(primary)).to.equal('Open runs');
    expect(primary.getAttribute('href')).to.contain('flow_id=flow-1');
  });

  it('reserves the cost and action slots without exposing them before authorization', async () => {
    let release!: () => void;
    const profileReady = new Promise<void>((resolve) => (release = resolve));
    fetch = stubApi({ profileReady });
    const el = await mount();
    try {
      await waitUntil(() => (el as any).flowReady && (el as any).cases);
      expect(q(el, '.flow-facts .stroke')).to.exist;
      expect(q(el, '.case-time .stroke')).to.exist;
      expect(text(q(el, '.case-list'))).not.to.include('$');
      expect(q(el, '[data-testid="flow-more"]')).to.equal(null);
      expect(q(el, '.flow-actions sl-button[aria-hidden="true"]')).to.exist;
    } finally {
      release();
    }
    await waitUntil(() => (el as any).permissionsKnown);
    expect(q(el, '.flow-facts .stroke')).to.equal(null);
    expect(q(el, '[data-testid="flow-more"]')).to.exist;
    expect(text(q(el, '.case-cost'))).to.include('$0.08');
  });

  it('does not disclose costs or offer mutations to readers', async () => {
    fetch = stubApi({ permissions: ['view_flows'] });
    const el = await mount();
    await waitUntil(() => (el as any).permissionsKnown && (el as any).cases);
    expect(q(el, '.case-cost')).to.equal(null);
    expect((q(el, '[data-testid="flow-more"]') as any).actions).to.be.empty;
    q(el, '[data-flow-tab="cost"]')!.click();
    await el.updateComplete;
    expect(q(el, 'review-cost')).to.equal(null);
    expect(text(el.shadowRoot)).to.contain('Cost is outside your access.');
    expect(
      fetch.getCalls().some((c) => String(c.args[0]).includes('/review-cost'))
    ).to.equal(false);
  });

  it('shows lifetime facts, a first run and only supported case costs', async () => {
    fetch = stubApi();
    const el = await mount();
    await waitUntil(() => (el as any).permissionsKnown && (el as any).cases);
    expect(text(q(el, '.flow-facts'))).to.include('50%');
    expect(q(el, '[data-first-case]')!.getAttribute('href')).to.contain(
      'run-1'
    );
    expect(text(q(el, '.case-cost'))).to.include('subtotal');
    expect(text(q(el, '.case-list'))).to.include('Not priced');
  });

  it('keeps the retired state and offers no edit for a retired flow', async () => {
    fetch = stubApi({
      flow: { ...FLOW, is_enabled: false, retired_at: '2026-12-01T00:00:00Z' },
    });
    const el = await mount();
    await waitUntil(
      () => (el as any).flowReady && (el as any).permissionsKnown
    );
    await el.updateComplete;
    expect(text(q(el, '[data-testid="flow-state"]'))).to.equal('Retired');
    expect(q(el, '[data-retired]')).to.exist;
    expect(text(q(el, '[data-testid="flow-primary"]'))).to.equal('Open runs');
  });

  it('reads cases a page at a time with the server count', async () => {
    const reads: URL[] = [];
    fetch = stubApi({
      runs: (url) => {
        reads.push(url);
        return { rows: RUNS, total: 1412 };
      },
    });
    const el = await mount();
    await waitUntil(() => (el as any).cases !== null);
    await el.updateComplete;
    const caseRead = reads.find(
      (url) => url.searchParams.get('limit') === '50'
    )!;
    expect(caseRead.searchParams.get('flow_id')).to.equal('flow-1');
    expect(caseRead.searchParams.get('skip')).to.equal('0');
    expect(text(q(el, '[data-testid="cases-count"]'))).to.equal('1–2 of 1,412');
    expect(el.shadowRoot!.querySelectorAll('.case-row')).to.have.length(2);
    expect(q(el, '.case-link')!.getAttribute('href')).to.contain('run-2');
  });

  it('distinguishes runs with matching prefixes and keeps source links separate', async () => {
    const rows = [
      { ...RUNS[0], id: '00000000-0000-4000-8000-000000000001' },
      { ...RUNS[1], id: '00000000-0000-4000-8000-000000000002' },
      {
        ...RUNS[0],
        trigger_subject: 'Review #123',
        trigger_subject_url: 'https://example.com/reviews/123',
        trigger_subject_ci: 'CI',
        trigger_subject_ci_url: 'https://example.com/ci/1',
      },
    ];
    fetch = stubApi({ runs: () => ({ rows, total: rows.length }) });
    const el = await mount();
    await waitUntil(() => (el as any).cases?.length === 3);
    const links = [...el.shadowRoot!.querySelectorAll('.case-link')];
    expect(text(links[0])).not.to.equal(text(links[1]));
    expect(text(links[2])).to.equal('Review #123');
    expect(q(el, '.case-list a a')).to.equal(null);
    expect(q(el, '.case-list a[href="https://example.com/reviews/123"]')).to
      .exist;
    expect(q(el, '.case-list a[href="https://example.com/ci/1"]')).to.exist;
  });

  it('filters recent cases by result on the server', async () => {
    const reads: URL[] = [];
    fetch = stubApi({
      runs: (url) => {
        reads.push(url);
        return url.searchParams.getAll('status').length
          ? { rows: [RUNS[1]], total: 1 }
          : { rows: RUNS, total: 2 };
      },
    });
    const el = await mount();
    await waitUntil(() => (el as any).cases?.length === 2);
    q(el, '[data-case-filter="failed"]')!.click();
    await waitUntil(() => (el as any).cases?.length === 1);
    const last = reads[reads.length - 1]!;
    expect(last.searchParams.getAll('status')).to.include('FAILED');
    expect(
      q(el, '[data-case-filter="failed"]')!.getAttribute('aria-pressed')
    ).to.equal('true');
  });

  it('paints saved flow and cases at once on a return visit, then refreshes', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: 'r',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    let hold = false;
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch = stubApi({
      runs: () => ({ rows: RUNS, total: 2 }),
      flow: async () => {
        if (hold) await held;
        return json(FLOW);
      },
    });
    try {
      const first = await mount();
      await waitUntil(() => (first as any).cases?.length === 2);
      first.remove();
      hold = true;
      fetch.restore();
      fetch = stubApi({
        runs: () => {
          throw new Error('not yet');
        },
        flow: async () => {
          await held;
          return json(FLOW);
        },
      });
      const second = await mount();
      await second.updateComplete;
      // Before any read resolves: the saved flow and its saved cases.
      expect(text(q(second, '[data-testid="flow-title"]'))).to.equal(
        'Review every pull request'
      );
      await waitUntil(() => (second as any).cases?.length === 2);
      expect((second as any).casesFailed).to.equal(false);
    } finally {
      release();
      setConsoleSession(null);
    }
  });

  it('says the flow waits for its first event and links the trigger', async () => {
    fetch = stubApi({ runs: () => ({ rows: [], total: 0 }) });
    const el = await mount();
    await waitUntil(() => (el as any).cases !== null);
    await el.updateComplete;
    const empty = q(el, '[data-testid="cases-empty"]')!;
    expect(text(empty)).to.contain(
      'This flow is waiting for its first matching event.'
    );
    expect(text(empty.querySelector('a'))).to.equal('Check trigger');
  });

  it('says a flow outside your access is outside your access', async () => {
    fetch = stubApi({ flow: () => json({ detail: 'Flow not found' }, 404) });
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    expect(text(q(el, '[data-flow-load-error]'))).to.contain(
      'This flow is outside your access.'
    );
  });

  it('offers a retry in place when the flow could not be read', async () => {
    let fail = true;
    fetch = stubApi({
      flow: () => (fail ? json({ detail: 'boom' }, 500) : json(FLOW)),
    });
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    const box = q(el, '[data-flow-load-error]')!;
    expect(text(box)).to.contain('Could not read the flow.');
    fail = false;
    (box.querySelector('sl-button') as HTMLElement).click();
    await waitUntil(() => !!q(el, '.flow-page[aria-busy="false"]'));
    expect(q(el, '[data-flow-load-error]')).to.equal(null);
  });

  it('moves between tabs by keyboard and keeps the tab in the address', async () => {
    fetch = stubApi();
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    const tablist = q(el, '[role="tablist"]')!;
    tablist.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })
    );
    await el.updateComplete;
    expect(window.location.search).to.equal('?tab=setup');
    expect(
      q(el, '[data-flow-tab="setup"]')!.getAttribute('aria-selected')
    ).to.equal('true');
    expect(text(q(el, '[data-testid="flow-revision"]'))).to.contain(
      'Revision 4.'
    );
    tablist.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })
    );
    await el.updateComplete;
    expect(text(q(el, '[data-testid="flow-tools"]'))).to.contain(
      'get_pull_request'
    );
    tablist.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'End', bubbles: true })
    );
    await el.updateComplete;
    expect(q(el, 'review-cost')).to.exist;
    expect(q(el, 'review-cost')!.hasAttribute('ranged')).to.equal(true);
  });

  it('opens on the tab named in the address without re-reading the flow', async () => {
    fetch = stubApi();
    const el = await mount('?tab=access');
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    expect(q(el, '[data-testid="flow-tools"]')).to.exist;
    const flowReads = () =>
      fetch
        .getCalls()
        .filter(
          (c) =>
            new URL(c.args[0].toString(), window.location.origin).pathname ===
            '/api/v1/flows/flow-1'
        ).length;
    const before = flowReads();
    el.onBeforeEnter({ params: { flowId: 'flow-1' }, search: '?tab=cost' });
    await el.updateComplete;
    expect(flowReads()).to.equal(before);
  });

  it('links neighbours: model, runner, rules and proposals', async () => {
    fetch = stubApi();
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    const links = [...el.shadowRoot!.querySelectorAll('[data-neighbour]')];
    expect(links.map((a) => a.getAttribute('data-neighbour'))).to.deep.equal([
      'model',
      'runner',
      'rules',
      'proposals',
    ]);
    expect(text(links[0]!)).to.equal('Synthetic reviewer');
  });

  it('keeps the old page with the switch off', async () => {
    setNewConsoleForTest(false);
    fetch = stubApi();
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    expect(q(el, 'view-header')).to.exist;
    expect(q(el, '[role="tablist"]')).to.equal(null);
  });
});

describe('FlowView Edit flow in the new console', () => {
  let fetch: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    setNewConsoleForTest(true);
  });

  afterEach(() => {
    fetch?.restore();
    setNewConsoleForTest(false);
    localStorage.clear();
    window.history.replaceState(null, '', '/');
  });

  const REVIEW = {
    revision: 4,
    changes: [
      {
        field: 'prompt_template',
        before: 'Review the change.',
        after: 'Review carefully.',
        kind: 'changed',
      },
    ],
    repositories: [],
    repository_total: 0,
    access_changed: false,
    samples: [],
    unknowns: [],
  };

  async function continueFrom(el: FlowView, draft: Record<string, unknown>) {
    await waitUntil(() => q(el, 'preloop-flow-form'));
    const form = q(el, 'preloop-flow-form')!;
    let saved = false;
    form.dispatchEvent(
      new CustomEvent('flow-submit', {
        detail: {
          flow: draft,
          markSaved: () => (saved = true),
          waitUntil: () => undefined,
        },
        bubbles: true,
        composed: true,
      })
    );
    await el.updateComplete;
    return () => saved;
  }

  it('reviews the draft before saving and reads the revision back', async () => {
    const previews: RequestInit[] = [];
    const saves: RequestInit[] = [];
    let revision = 4;
    fetch = stubApi({
      flow: () => json({ ...FLOW, revision }),
      preview: (init) => {
        previews.push(init);
        return json(REVIEW);
      },
      save: (init) => {
        saves.push(init);
        revision = 5;
        return json({ ...FLOW, revision: 5 });
      },
    });
    const el = await mount('?edit=true');
    expect(text(q(el, 'h1'))).to.equal('Edit flow');
    expect(text(q(el, '.flow-steps li[aria-current="step"]'))).to.contain(
      'Change'
    );
    await waitUntil(() => q(el, 'preloop-flow-form'));
    expect((q(el, 'preloop-flow-form') as any).submitLabel).to.equal(
      'Continue'
    );
    const wasSaved = await continueFrom(el, {
      prompt_template: 'Review carefully.',
    });
    expect(q(el, '[data-edit-step="1"]')!.hidden).to.equal(true);
    await waitUntil(() => (el as any).editReview);
    await el.updateComplete;
    expect(previews).to.have.length(1);
    expect(new Headers(previews[0]!.headers).get('If-Match')).to.equal('"4"');
    expect(saves).to.have.length(0);
    const review = q(el, 'flow-edit-review')!;
    await (review as any).updateComplete;
    expect(
      text(review.shadowRoot!.querySelector('[data-testid="edit-changes"]'))
    ).to.contain('Review carefully.');
    const save = q(el, '[data-testid="edit-save"]') as any;
    expect(save.disabled).to.equal(false);
    save.click();
    await waitUntil(() => (el as any).editStep === 3);
    await el.updateComplete;
    expect(new Headers(saves[0]!.headers).get('If-Match')).to.equal('"4"');
    expect(wasSaved()).to.equal(true);
    expect(text(q(el, '[data-edit-step="3"] h2'))).to.equal(
      'Saved as revision 5.'
    );
    expect(text(q(el, '[data-testid="edit-waiting"]'))).to.contain(
      'No matching event yet.'
    );
  });

  it('requires a new confirmation when access changes at the same revision', async () => {
    let calls = 0;
    let writes = 0;
    fetch = stubApi({
      preview: () =>
        json(
          ++calls === 1 ? REVIEW : { ...REVIEW, unknowns: ['Access changed'] }
        ),
      save: () => {
        writes++;
        return json(FLOW);
      },
    });
    const el = await mount('?edit=true');
    await continueFrom(el, { prompt_template: 'draft' });
    await waitUntil(() => (el as any).editReview);
    q(el, '[data-testid="edit-save"]')!.click();
    await waitUntil(() => (el as any).editChanged);
    expect(writes).to.equal(0);
    expect(text(q(el, '[data-edit-step="2"]'))).to.include(
      'Review the new comparison'
    );
    q(el, '[data-testid="edit-save"]')!.click();
    await waitUntil(() => (el as any).editStep === 3);
    expect(writes).to.equal(1);
  });

  it('refuses to save a stale draft and compares again with the latest revision', async () => {
    const previews: RequestInit[] = [];
    let current = 4;
    fetch = stubApi({
      flow: () => json({ ...FLOW, revision: current }),
      preview: (init) => {
        previews.push(init);
        const sent = new Headers(init.headers).get('If-Match');
        return sent === `"${current}"`
          ? json({ ...REVIEW, revision: current })
          : json({ detail: 'Precondition failed' }, 412, {
              ETag: `"${current}"`,
            });
      },
      save: () => json({}, 500),
    });
    const el = await mount('?edit=true');
    await waitUntil(() => q(el, 'preloop-flow-form'));
    current = 6; // someone else saved meanwhile
    await continueFrom(el, { ai_model_id: 'model-2' });
    await waitUntil(() => (el as any).editStale);
    await el.updateComplete;
    const review = q(el, 'flow-edit-review')!;
    await (review as any).updateComplete;
    expect(
      text(review.shadowRoot!.querySelector('[data-testid="edit-stale"]'))
    ).to.contain('Flow changed. Compare again.');
    expect((q(el, '[data-testid="edit-save"]') as any).disabled).to.equal(true);
    review.dispatchEvent(
      new CustomEvent('flow-compare-again', { bubbles: true, composed: true })
    );
    await waitUntil(() => (el as any).editReview?.revision === 6);
    await el.updateComplete;
    expect(
      new Headers(previews[previews.length - 1]!.headers).get('If-Match')
    ).to.equal('"6"');
    expect((q(el, '[data-testid="edit-save"]') as any).disabled).to.equal(
      false
    );
  });

  it('goes back to the same draft and moves focus to each step', async () => {
    fetch = stubApi({ preview: () => json(REVIEW) });
    const el = await mount('?edit=true');
    await continueFrom(el, { prompt_template: 'x' });
    await waitUntil(() => (el as any).editReview);
    await el.updateComplete;
    expect(
      el.shadowRoot!.activeElement?.classList.contains('edit-step-title')
    ).to.equal(true);
    const back = [
      ...el.shadowRoot!.querySelectorAll('.edit-foot sl-button'),
    ].find((b) => text(b) === 'Back') as HTMLElement;
    back.click();
    await el.updateComplete;
    expect(q(el, '[data-edit-step="1"]')!.hidden).to.equal(false);
    expect(q(el, 'preloop-flow-form')).to.exist;
  });

  it('keeps Save disabled when the server refuses the draft', async () => {
    fetch = stubApi({
      preview: () =>
        json({ detail: 'Choose a model available on this runner.' }, 422),
    });
    const el = await mount('?edit=true');
    await continueFrom(el, { ai_model_id: 'missing' });
    await waitUntil(() => (el as any).editError);
    await el.updateComplete;
    const review = q(el, 'flow-edit-review')!;
    await (review as any).updateComplete;
    expect(
      text(review.shadowRoot!.querySelector('[data-testid="edit-error"]'))
    ).to.contain('Choose a model available on this runner.');
    expect((q(el, '[data-testid="edit-save"]') as any).disabled).to.equal(true);
  });
});
