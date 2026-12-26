import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import { invalidateApiCaches, invalidateUserProfileCache } from '../api';
import { resetRunLocation } from '../utils/run-location';
import { REVIEW_PERMISSIONS } from '../views/authed/flows-route';
import './review-setup';
import { startFill, stopFill } from './agent-fill';
import { clearDraft, offerDraft } from './agent-suggestion';
import {
  costSentence,
  costTitle,
  receiptLine,
  reviewEvents,
  supportsReviewer,
  type ReviewSetup,
} from './review-setup';
import type { AIModel } from '../types';

/**
 * Hosted review setup. Fixtures replay the shapes of #3209 (preset contract,
 * permissions, minutes, model eligibility) against the server reservation
 * endpoints of #3260. Everything is synthetic; no provider is called.
 */
describe('Hosted review setup', () => {
  const preset = {
    id: 'preset',
    slug: 'pull-request-reviewer',
    name: 'Renamed',
    prompt_template: 'Review',
    agent_type: 'codex',
    agent_config: {},
    allowed_mcp_tools: [
      { name: 'get_pull_request' },
      { name: 'update_pull_request' },
    ],
    git_clone_config: { review_publication: { required: true } },
    webhook_config: { supersede_on_update: true },
  };
  const tracker = {
    id: 'tracker',
    tracker_type: 'github',
    is_active: true,
    is_valid: true,
    name: 'Example',
  };
  const model = {
    id: 'model',
    name: 'Model',
    provider_name: 'openai',
    executor_eligibility: { hosted: { eligible: true } },
  };
  const samples = ['read', 'write', 'outside'].map((reason) => ({
    tool_id:
      'builtin/' +
      (reason === 'read' ? 'get_pull_request' : 'update_pull_request'),
    tool_name: reason === 'read' ? 'get_pull_request' : 'update_pull_request',
    label: reason === 'read' ? 'Read the diff' : 'Post a review',
    reason,
    server_name: 'tracker',
    preview: {
      outcome: reason === 'outside' ? 'blocked' : 'indeterminate',
      stages: [],
      assignments: [],
      unknowns: [],
      credential: { upstream: { mode: 'shared', auth_type: 'tracker' } },
      controlling: null,
    },
  }));
  let data: Record<string, unknown>;
  let status: Record<string, number>;
  let requests: string[];
  let writes: string[];
  let enables: Record<string, unknown>[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    invalidateUserProfileCache();
    requests = [];
    writes = [];
    enables = [];
    status = {};
    invalidateApiCaches();
    resetRunLocation();
    data = {
      features: { edition: 'cloud', features: {} },
      'auth/users/me': {
        id: 'member',
        account_id: 'account',
        permissions: null,
      },
      'flows/presets/summary': [preset],
      'flows/presets/preset': preset,
      trackers: [tracker],
      'work/trackers': {
        matched: 2,
        nextCursor: null,
        items: ['api', 'web'].map((name, i) => ({
          id: i ? 'web' : 'repo',
          name,
          tracker_id: 'tracker',
          organization: 'example',
          state: 'pending',
        })),
      },
      organizations: {
        items: [{ id: 'org', tracker_id: 'tracker', name: 'example' }],
      },
      projects: [
        { id: 'repo', name: 'api', organization_id: 'org' },
        { id: 'web', name: 'web', organization_id: 'org' },
      ],
      'ai-models': [model],
      'account/details': { hosted_minutes_remaining: 12 },
      'flows/review-setup/coverage': {
        events: ['pull_request_opened'],
        preset_id: 'preset',
        repositories: [
          {
            project_id: 'repo',
            state: 'uncovered',
            plan_digest: 'a'.repeat(64),
            samples,
          },
        ],
        estimate: { per_review: 0.04, samples: 9, basis: 'Average of 9.' },
      },
      'flows/review-setup/receipts': {
        flow_id: 'review',
        is_enabled: true,
        first_attempt: null,
        latest_attempt: null,
        first_posted: null,
      },
    };
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = String(input).split('/api/v1/').pop()!.split('?')[0]!;
      if (init?.method && init.method !== 'GET') writes.push(path);
      requests.push(String(input).split('/api/v1/').pop()!);
      if (path === 'flows/review-setup/enable') {
        const body = JSON.parse(String(init!.body));
        enables.push(body);
      }
      const body =
        path === 'flows/review-setup/enable'
          ? (data[path] ?? { state: 'created', flow_id: 'review' })
          : (data[path] ?? []);
      const query = new URL(String(input), location.origin).searchParams;
      if (
        path === 'flows/review-setup/coverage' &&
        query.has('candidate_id') &&
        typeof body !== 'function' &&
        !(body as { choices?: unknown }).choices
      ) {
        const estimate = (body as { estimate: unknown }).estimate;
        return Response.json(
          {
            choices: Object.fromEntries(
              query.getAll('candidate_id').map((id) => [id, estimate])
            ),
          },
          { status: status[path] ?? 200 }
        );
      }
      const result =
        typeof body === 'function'
          ? await body(new URL(String(input), location.origin).searchParams)
          : body;
      return new Response(JSON.stringify(result), {
        status: status[path] ?? 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });

  afterEach(() => {
    localStorage.removeItem('accessToken');
    sinon.restore();
    invalidateUserProfileCache();
    invalidateApiCaches();
    resetRunLocation();
    sessionStorage.removeItem('review-setup:account:member');
  });

  async function setup() {
    const el = await fixture<ReviewSetup>(html`<review-setup></review-setup>`);
    const root = el.shadowRoot!;
    await waitUntil(() => !root.querySelector('[aria-busy="true"]'));
    return root;
  }
  function button(root: ShadowRoot, text: string): HTMLElement {
    return Array.from(root.querySelectorAll<HTMLElement>('sl-button')).find(
      (b) => b.textContent?.trim() === text
    )!;
  }
  async function click(root: ShadowRoot, text: string) {
    const target = button(root, text);
    expect(target, text).to.exist;
    expect(target.hasAttribute('disabled'), text).to.equal(false);
    target.click();
    await (root.host as ReviewSetup).updateComplete;
  }
  function projects(root: ShadowRoot) {
    return root.querySelector('console-windowed-list')!.shadowRoot!;
  }
  async function pick(root: ShadowRoot, label: string) {
    const box = Array.from(projects(root).querySelectorAll('label'))
      .find((l) => l.textContent?.includes(label))!
      .querySelector('input')!;
    box.checked = true;
    box.dispatchEvent(new Event('change'));
    await (root.host as ReviewSetup).updateComplete;
  }
  async function toConfirm(root: ShadowRoot) {
    await pick(root, 'example/api');
    await click(root, 'Continue');
    await click(root, 'Check coverage');
    await waitUntil(
      () => !!root.querySelector('[aria-label="What this allows"]')
    );
  }
  async function confirm(root: ShadowRoot) {
    const box = root.querySelector('sl-checkbox') as HTMLInputElement;
    box.checked = true;
    box.dispatchEvent(new Event('sl-change'));
    await (root.host as ReviewSetup).updateComplete;
  }

  it('orders trackers deterministically, shows repository proof and names each step', async () => {
    data.trackers = [{ ...tracker, id: 'later', name: 'Second' }, tracker];
    const page = data['work/trackers'] as { items: Record<string, unknown>[] };
    Object.assign(page.items[0], { state: 'registered' });
    Object.assign(page.items[1], {
      state: 'verified',
      delivered_at: '2026-01-01',
    });
    const root = await setup();
    expect(root.querySelector('select')!.value).to.equal('tracker');
    expect(projects(root).textContent).to.contain(
      'Registered, no event received yet'
    );
    expect(projects(root).textContent).to.contain('Verified: event received');
    expect(document.title).to.contain('Set up review');
    await pick(root, 'example/api');
    for (const [label, step] of [
      ['Continue', 'Reviewer'],
      ['Back', 'Repository'],
      ['Continue', 'Reviewer'],
    ] as const) {
      await waitUntil(() => !button(root, label)?.hasAttribute('disabled'));
      await click(root, label);
      expect(document.title).to.contain(step);
      expect(root.activeElement?.id).to.equal('review-title');
    }
  });

  for (const [share, headline] of [
    [null, 'Estimate: $7.70 to $38.00 per review without caching'],
    [0.4, 'Estimate: $7.70 to $38.00 per review'],
  ] as const) {
    it(`says whether the range counts cached input (${share})`, async () => {
      Object.assign(data['flows/review-setup/coverage']!, {
        estimate: {
          tier: 'reference',
          cached_share: share,
          low: 7.7,
          high: 38,
          per_review: 15,
          sizes: { small: 7.7, typical: 15, large: 38 },
          samples: 0,
          basis: 'From a reference review.',
        },
      });
      const root = await setup();
      await pick(root, 'example/api');
      await click(root, 'Continue');
      await waitUntil(() => root.textContent!.includes('Small change'));
      const shown = root.querySelector('.estimate .name')!.textContent!.trim();
      expect(shown).to.equal(headline);
    });
  }

  it('explains reference sizes, the inherited limit and the selected trigger', async () => {
    Object.assign(data['flows/review-setup/coverage']!, {
      estimate: {
        tier: 'reference',
        low: 0.02582778,
        high: 0.10259205,
        per_review: 0.04807746,
        sizes: { small: 0.02582778, typical: 0.04807746, large: 0.10259205 },
        limit_usd: 50,
        samples: 0,
        currency: 'USD',
        rate: {
          input_per_1m: 0.15,
          output_per_1m: 0.6,
          cached_input_per_1m: 0.015,
        },
        basis:
          'From a reference review at this model’s prices. No reviews have run in this account yet.',
      },
    });
    const root = await setup();
    await pick(root, 'example/api');
    await click(root, 'Continue');
    await waitUntil(() => root.textContent!.includes('Small change'));
    for (const phrase of [
      'Estimate: $0.03 to $0.10 per review',
      'Typical change',
      'Large change',
      'An estimate, not a quote.',
      'A review stops at $50.00.',
    ])
      expect(root.textContent).to.include(phrase);
    expect(root.textContent).not.to.include('each new push');
    const trigger = root.querySelectorAll('select')[1];
    trigger.value = 'updates';
    trigger.dispatchEvent(new Event('change'));
    await waitUntil(() => root.textContent!.includes('each new push'));
  });

  it('shows only proven choices, default first, distinguishes zero from a unit rate', async () => {
    data['ai-models'] = [
      { ...model, id: 'old', name: 'Old' },
      { ...model, id: 'zero', name: 'Zero', is_default: true },
      model,
    ];
    Object.assign(data['flows/review-setup/coverage']!, {
      choices: {
        zero: { per_review: 0, samples: 2, basis: 'Complete samples' },
        model: {
          per_review: null,
          samples: 0,
          basis: 'No comparable attempts.',
          rate: { input_per_1m: 1, output_per_1m: 2 },
        },
      },
    });
    const root = await setup();
    await pick(root, 'example/api');
    await click(root, 'Continue');
    const select = root.querySelector('select')!;
    await waitUntil(() => select.textContent!.includes('can review'));
    expect(select.value).to.equal('zero');
    expect(select.options[0].textContent).to.include('No metered cost');
    expect(select.options[1].textContent).to.include('Estimate unavailable');
    expect(select.textContent).not.to.include('Old');
    expect(requests.filter((p) => p.includes('candidate_id='))).to.have.length(
      1
    );
  });

  it('uses the unit tariff through confirmation and keeps positive amounts distinct from zero', async () => {
    Object.assign(data['flows/review-setup/coverage']!, {
      estimate: {
        per_review: null,
        samples: 0,
        basis: 'No comparable attempts.',
        currency: 'EUR',
        rate: {
          input_per_1m: 1.5,
          output_per_1m: 2,
          cached_input_per_1m: 0,
          request_price: 0.0000001,
        },
      },
    });
    const root = await setup();
    await toConfirm(root);
    expect(root.textContent).to.include('Price: €1.50 in, €2.00 out');
    expect(root.textContent).to.include('€0.00 cached');
    expect(root.textContent).not.to.include('€0.00 per request');
    expect(root.textContent).not.to.include('per review');
  });

  it('reuses the selected installation even when identical tracker names reorder', async () => {
    const other = {
      ...tracker,
      id: 'another',
      oauth_installation_id: 'second',
    };
    data.trackers = [other, { ...tracker, oauth_installation_id: 'first' }];
    sessionStorage.setItem(
      'review-setup:account:member',
      JSON.stringify({
        tracker: 'tracker',
        projects: ['repo'],
        step: 0,
      })
    );
    const root = await setup();
    const select = root.querySelector('select')!;
    expect(select.value).to.equal('tracker');
    expect(select.selectedOptions[0].textContent).to.include('first');
    expect(select.options[0].textContent).to.include('second');
    expect(projects(root).querySelector('input')?.checked).to.be.true;
  });

  describe('a draft opened from the Preloop agent', () => {
    let cache: ConsoleReadCache;
    beforeEach(() => {
      cache = new ConsoleReadCache({
        account: 'account',
        scope: 'own',
        person: 'member',
        effectivePerson: 'member',
        accessRevision: '1',
      });
      setConsoleSession({ enabled: true, cache, permissions: null });
    });
    afterEach(() => {
      clearDraft();
      setConsoleSession(null);
      sessionStorage.removeItem('review-setup:account:member:member');
    });

    it('fills only the repository search and trigger, selecting nothing and writing nothing', async () => {
      offerDraft('review.setup', cache, {
        repository: 'example/api',
        trigger: 'updates',
      });
      const root = await setup();
      const search = root.querySelector<HTMLInputElement>(
        'input[type="search"]'
      )!;
      expect(search.value).to.equal('example/api');
      expect(
        requests.some(
          (r) => r.startsWith('work/') && r.includes('search=example%2Fapi')
        ) || requests.some((r) => r.includes('example%2Fapi'))
      ).to.equal(true);
      const trigger = Array.from(root.querySelectorAll('select')).find((s) =>
        s.querySelector('option[value="updates"]')
      );
      expect(trigger?.value ?? 'updates').to.equal('updates');
      expect(enables).to.have.length(0);
      expect(projects(root).querySelector('input:checked')).to.equal(null);
      expect(root.querySelector('[data-testid="review-draft-note"]')).to.equal(
        null
      );
    });

    it('opens with the named repository ticked and marked', async () => {
      offerDraft('review.setup', cache, { repository: 'example/api' });
      history.replaceState(
        null,
        '',
        '/console/flows/new?setup=reviews&trackerId=tracker&project=repo'
      );
      const root = await setup();
      try {
        expect(projects(root).querySelector('input')?.checked).to.be.true;
        startFill(
          'draft.review.setup',
          { repository: 'example/api' },
          { repository: 'repo' }
        );
        expect(root.querySelector('[data-agent-filled="repository"]')).to.exist;
        expect(
          root.querySelector<HTMLInputElement>('input[type="search"]')!.value
        ).to.equal('');
        expect(location.search).to.equal('?setup=reviews');
        expect(enables).to.have.length(0);
      } finally {
        stopFill();
      }
    });

    it('offers another repository beside the one chosen on the open page', async () => {
      history.replaceState(
        null,
        '',
        '/console/flows/new?setup=reviews&trackerId=tracker&project=other'
      );
      sessionStorage.setItem(
        'review-setup:account:member:member',
        JSON.stringify({ tracker: 'tracker', projects: ['other'], step: 0 })
      );
      history.replaceState(null, '', '/console/flows/new?setup=reviews');
      const root = await setup();
      const el = root.host as ReviewSetup;
      const box = () => projects(root)?.querySelector('input');
      await waitUntil(box);
      const values = { repository: 'example/api' };
      // The same choice is no conflict: the form takes it as it is.
      expect(el.suggest(values, { tracker: 'tracker', repository: 'other' })).to
        .be.false;
      expect(el.suggest(values, { tracker: 'tracker', repository: 'repo' })).to
        .be.true;
      await el.updateComplete;
      expect(box()!.checked).to.equal(false);
      root
        .querySelector<HTMLElement>('[data-testid="review-use-draft"]')!
        .click();
      await waitUntil(() => box()?.checked);
      expect(root.textContent).to.include('1 selected');
      expect(root.querySelector('[data-testid="review-draft-note"]')).to.equal(
        null
      );
      expect(enables).to.have.length(0);
    });

    for (const ticked of [false, true])
      it(`${ticked ? 'keeps the ticked repository over' : 'switches an open form to'} the tracker of a new suggestion`, async () => {
        data.trackers = [
          tracker,
          { ...tracker, id: 'second', name: 'Second example' },
        ];
        history.replaceState(
          null,
          '',
          '/console/flows/new?setup=reviews&trackerId=tracker' +
            (ticked ? '&project=repo' : '')
        );
        const root = await setup();
        const select = root.querySelector<HTMLSelectElement>(
          'select[data-agent-field="tracker"]'
        )!;
        expect(select.value).to.equal('tracker');
        const repository = (id: string, tracker_id: string) => ({
          matched: 1,
          nextCursor: null,
          items: [
            {
              id,
              name: id,
              tracker_id,
              organization: 'example',
              state: 'pending',
            },
          ],
        });
        try {
          if (!ticked)
            data['work/trackers'] = repository('second-repo', 'second');
          startFill(
            'draft.review.setup',
            { tracker: 'Second example', repository: 'example/second-repo' },
            { tracker: 'second', repository: 'second-repo' }
          );
          if (ticked) {
            await new Promise((done) => setTimeout(done, 400));
            expect(select.value).to.equal('tracker');
            expect(root.textContent).to.include('1 selected');
          } else {
            await waitUntil(
              () => projects(root).querySelector('input')?.checked,
              'the repository of the second tracker is ticked'
            );
            expect(select.value).to.equal('second');
          }
        } finally {
          stopFill();
        }
      });

    it('keeps a setup in progress over the repository of a new suggestion', async () => {
      sessionStorage.setItem(
        'review-setup:account:member:member',
        JSON.stringify({ tracker: 'tracker', projects: ['repo'], step: 0 })
      );
      offerDraft('review.setup', cache, { repository: 'other' });
      history.replaceState(
        null,
        '',
        '/console/flows/new?setup=reviews&trackerId=tracker&project=other'
      );
      const root = await setup();
      expect(projects(root).querySelector('input')?.checked).to.be.true;
      expect(root.querySelector('[data-testid="review-draft-note"]')).to.exist;
    });

    it('keeps a setup in progress and says the suggestion was not applied', async () => {
      sessionStorage.setItem(
        'review-setup:account:member:member',
        JSON.stringify({ tracker: 'tracker', projects: ['repo'], step: 0 })
      );
      offerDraft('review.setup', cache, { repository: 'other' });
      const root = await setup();
      expect(projects(root).querySelector('input')?.checked).to.be.true;
      expect(
        root.querySelector('[data-testid="review-draft-note"]')?.textContent
      ).to.contain('Your review setup in progress was kept.');
    });

    it('replaces a setup in progress when the person asks for it', async () => {
      sessionStorage.setItem(
        'review-setup:account:member:member',
        JSON.stringify({ tracker: 'tracker', projects: ['other'], step: 0 })
      );
      offerDraft('review.setup', cache, { repository: 'example/api' });
      history.replaceState(
        null,
        '',
        '/console/flows/new?setup=reviews&trackerId=tracker&project=repo'
      );
      const root = await setup();
      const use = root.querySelector<HTMLElement>(
        '[data-testid="review-use-draft"]'
      )!;
      expect(projects(root).querySelector('input')?.checked).to.equal(false);
      use.click();
      await waitUntil(() => projects(root)?.querySelector('input')?.checked);
      expect(root.querySelector('[data-testid="review-draft-note"]')).to.equal(
        null
      );
      expect(enables).to.have.length(0);
    });

    it('ignores a draft offered in another session scope', async () => {
      offerDraft('review.setup', {}, { repository: 'example/api' });
      const root = await setup();
      expect(
        root.querySelector<HTMLInputElement>('input[type="search"]')?.value ??
          ''
      ).to.equal('');
    });
  });

  it('requires a new choice if the saved reviewer loses eligibility', async () => {
    data['ai-models'] = [model, { ...model, id: 'other', is_default: true }];
    sessionStorage.setItem(
      'review-setup:account:member',
      JSON.stringify({
        tracker: 'tracker',
        projects: ['repo'],
        model: 'model',
        step: 1,
      })
    );
    Object.assign(data['flows/review-setup/coverage']!, {
      choices: { other: { per_review: 0.02, samples: 1, basis: 'Current' } },
    });
    const root = await setup();
    expect(root.querySelector('select')?.value).to.equal('');
    expect(root.textContent).to.include('unavailable for hosted review');
    expect(button(root, 'Check coverage').hasAttribute('disabled')).to.be.true;
  });

  it('drops all cost links when the server withholds rates despite cached grants', async () => {
    Object.assign(data['flows/review-setup/coverage']!, {
      choices: { model: null },
    });
    const root = await setup();
    await pick(root, 'example/api');
    await click(root, 'Continue');
    expect(root.textContent).to.include('can review');
    expect(root.querySelectorAll('a[href*="tab=usage"]')).to.have.length(0);
    await click(root, 'Check coverage');
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    expect(root.textContent).not.to.include('$');
  });

  it('batches choices and discards late prices on an identity change', async () => {
    const cache = new ConsoleReadCache({
      person: 'initial',
      effectivePerson: 'initial',
      account: 'account',
      scope: 'read',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, cache, permissions: null });
    try {
      data['ai-models'] = Array.from({ length: 51 }, (_, i) => ({
        ...model,
        id: 'm' + i,
      }));
      let release!: () => void;
      const sizes: number[] = [];
      data['flows/review-setup/coverage'] = (query: URLSearchParams) => {
        const ids = query.getAll('candidate_id');
        sizes.push(ids.length);
        const choices = Object.fromEntries(
          ids.map((id) => [id, { per_review: 2, basis: 'Old' }])
        );
        return sizes.length === 1
          ? { choices }
          : new Promise((resolve) => {
              release = () => resolve({ choices });
            });
      };
      const root = await setup();
      await waitUntil(() => sizes.length === 2);
      expect(sizes).to.deep.equal([50, 1]);
      await pick(root, 'example/api');
      await click(root, 'Continue');
      setConsoleSession(null);
      release();
      await waitUntil(() =>
        root.textContent!.includes('You cannot create flows')
      );
      expect(root.textContent).not.to.include('$');
      expect(root.querySelectorAll('select, sl-checkbox')).to.have.length(0);
    } finally {
      setConsoleSession(null);
      sessionStorage.removeItem('review-setup:account:member:initial');
    }
  });

  it('ignores a late choice read after switching trackers and discards the old selection', async () => {
    data.trackers = [tracker, { ...tracker, id: 'next', name: 'Second' }];
    data['work/trackers'] = (query: URLSearchParams) => ({
      items: [
        {
          id: 'repo',
          name: 'api',
          organization: 'example',
          tracker_id: query.get('tracker_id'),
          state: 'denied',
        },
      ],
      matched: 1,
      nextCursor: null,
    });
    let release!: () => void;
    data['flows/review-setup/coverage'] = (query: URLSearchParams) =>
      query.get('tracker_id') === 'tracker'
        ? new Promise((resolve) => {
            release = () =>
              resolve({ choices: { model: { per_review: 5, basis: 'Old' } } });
          })
        : { choices: { model: { per_review: 0.02, basis: 'New' } } };
    const root = await setup();
    await pick(root, 'example/api');
    const trackerSelect = root.querySelector('select')!;
    trackerSelect.value = 'next';
    trackerSelect.dispatchEvent(new Event('change'));
    await waitUntil(() => root.textContent!.includes('0 selected'));
    await waitUntil(
      () =>
        !!root
          .querySelector('console-windowed-list')
          ?.shadowRoot?.querySelector('input')
    );
    await pick(root, 'example/api');
    await click(root, 'Continue');
    release();
    await waitUntil(() => root.textContent!.includes('$0.02'));
    expect(root.textContent).not.to.include('$5.00');
    expect(enables).to.be.empty;
  });

  it('fails closed on a denied model check and never displays old prices', async () => {
    status['flows/review-setup/coverage'] = 403;
    const root = await setup();
    await waitUntil(() =>
      root.textContent!.includes('You cannot create flows')
    );
    expect(root.textContent).not.to.include('$');
    expect(root.querySelectorAll('select, sl-checkbox')).to.have.length(0);
    expect(enables).to.be.empty;
  });

  it('keeps the title outside the shared entry motion', async () => {
    // Somebody opened this page; a first load would not move.
    document.dispatchEvent(new Event('pointerdown'));
    const animate = sinon.spy(HTMLElement.prototype, 'animate');
    const root = await setup();
    const body = root.querySelector('.inside');
    expect(body!.contains(root.querySelector('#review-title'))).to.be.false;
    expect(animate.calledOn(body)).to.equal(
      !matchMedia('(prefers-reduced-motion: reduce)').matches
    );
  });

  it('names the browser tab after the page, not the marketing default', async () => {
    document.title = 'Marketing default';
    await setup();
    expect(document.title).to.match(/^Set up review( · .+)?$/);
  });

  it('shows four steps, starts without an agent and keeps one primary', async () => {
    const root = await setup();
    expect(root.textContent).to.include('Step 1 of 4');
    expect(root.textContent).to.include('No agent install');
    expect(root.querySelectorAll('sl-button[variant=primary]')).to.have.length(
      1
    );
    expect(requests.some((p) => p.includes('agents'))).to.equal(false);
  });

  it('explains inherited privacy before consent and opens a scoped draft by keyboard', async () => {
    const root = await setup();
    await toConfirm(root);
    const privacy = root.querySelector('[aria-label="Preset privacy"]')!;
    const text = privacy.textContent!.replace(/\s+/g, ' ');
    expect(text).to.include('automatic summaries');
    expect(text).to.include('account’s default model');
    expect(text).to.include('doesn’t require zero data retention');
    expect(text).to.include('Gateway events may include message content');
    expect(text).to.include(
      'Preloop can keep review output, logs, tool evidence and proof of posting'
    );
    const rights = root.querySelector('sl-checkbox')!;
    expect(
      privacy.compareDocumentPosition(rights) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.be.ok;
    expect(button(root, 'Enable reviews').hasAttribute('disabled')).true;
    const link = privacy.querySelector('a')!;
    const url = new URL(link.href);
    expect(url.pathname).to.equal('/console/flows/new');
    expect(Object.fromEntries(url.searchParams)).to.deep.equal({
      preset_id: 'preset',
      trackerId: 'tracker',
      project: 'repo',
      ai_model_id: 'model',
      review_trigger: 'opened',
    });
    const navigate = sinon.spy((event: Event) => event.preventDefault());
    link.addEventListener('click', navigate);
    link.focus();
    await sendKeys({ press: 'Enter' });
    expect(navigate.calledOnce).true;
    expect(writes).empty;
  });

  it('treats a null agent configuration as the gateway default', async () => {
    data['flows/presets/preset'] = { ...preset, agent_config: null };
    const root = await setup();
    await toConfirm(root);
    expect(root.textContent).to.include('account’s default model');
    expect(writes).empty;
  });

  it('refreshes the preset before Confirm and distinguishes a summary opt-out from strict privacy', async () => {
    const root = await setup();
    data['flows/presets/preset'] = {
      ...preset,
      agent_config: { disable_session_summaries: true, extra: 'private-value' },
    };
    await toConfirm(root);
    const privacy = (): string =>
      root
        .querySelector('[aria-label="Preset privacy"]')!
        .textContent!.replace(/\s+/g, ' ');
    expect(privacy()).to.include('Automatic gateway summaries are off');
    expect(privacy()).to.include('doesn’t require zero data retention');
    expect(privacy()).not.to.include('private-value');
    await confirm(root);
    await click(root, 'Back');
    data['flows/presets/preset'] = {
      ...preset,
      agent_config: {
        require_zdr: true,
        native_result: true,
        disable_session_summaries: false,
        zdr_route: 'private-route',
      },
    };
    await click(root, 'Check coverage');
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    expect(privacy()).to.include('requires a zero data retention route');
    expect(privacy()).to.include('Automatic gateway summaries are off');
    expect(privacy()).to.include('omit message bodies and previews');
    expect(privacy()).to.include('tool evidence and proof of posting');
    expect(privacy()).not.to.include('private-route');
    expect(button(root, 'Enable reviews').hasAttribute('disabled')).true;
    expect(writes).empty;
  });

  for (const problem of [
    'changed preset',
    'unavailable',
    'invalid settings',
    'nested settings',
  ]) {
    it(
      'never claims defaults or offers enablement for ' + problem,
      async () => {
        const root = await setup();
        if (problem === 'changed preset')
          Object.assign(data['flows/review-setup/coverage']!, {
            preset_id: 'other',
          });
        else if (problem === 'unavailable')
          status['flows/presets/preset'] = 404;
        else
          data['flows/presets/preset'] = {
            ...preset,
            agent_config:
              problem === 'nested settings'
                ? { agent_config: { disable_session_summaries: true } }
                : { require_zdr: 'false' },
          };
        await pick(root, 'example/api');
        await click(root, 'Continue');
        await click(root, 'Check coverage');
        await waitUntil(
          () => !!root.querySelector('[role=alert], sl-checkbox')
        );
        expect(root.textContent).to.include('preset');
        expect(root.querySelector('sl-checkbox, a[href*="preset_id"]')).to.be
          .null;
        expect(button(root, 'Enable reviews')).undefined;
        expect(writes).empty;
      }
    );
  }

  it('offers full setup per eligible repository without including existing reviewers', async () => {
    const rows = ['repo', 'web'].map((project_id) => ({
      project_id,
      state: 'uncovered',
      plan_digest: 'a'.repeat(64),
      samples,
    }));
    Object.assign(data['flows/review-setup/coverage']!, { repositories: rows });
    const root = await setup();
    await pick(root, 'example/web');
    await toConfirm(root);
    const projects = (): (string | null)[] =>
      Array.from(
        root.querySelectorAll<HTMLAnchorElement>('a[href*="preset_id"]'),
        (a) => new URL(a.href).searchParams.get('project')
      );
    expect(projects()).deep.equal(['repo', 'web']);
    await click(root, 'Back');
    rows[0]!.state = 'covered';
    await click(root, 'Check coverage');
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    expect(projects()).deep.equal(['web']);
    expect(writes).empty;
  });

  it('enables one reviewer per uncovered repository with a request id and the server reservation', async () => {
    const root = await setup();
    await toConfirm(root);
    expect(document.title).to.contain('Confirm');
    expect(root.textContent).to.include('Estimate: about $0.04 per review');
    expect(
      button(root, 'Enable reviews').hasAttribute('disabled'),
      'rights unconfirmed'
    ).to.equal(true);
    await confirm(root);
    await click(root, 'Enable reviews');
    await waitUntil(() =>
      root.textContent!.includes('Waiting for the next pull request')
    );
    expect(document.title).to.contain('Receipt');
    expect(root.activeElement?.id).to.equal('review-title');
    expect(enables).to.have.length(1);
    expect(enables[0]).to.have.keys(
      'tracker_id',
      'project_id',
      'ai_model_id',
      'trigger',
      'rights_confirmed',
      'request_id',
      'plan_digest'
    );
    expect(enables[0]).to.deep.include({
      tracker_id: 'tracker',
      project_id: 'repo',
      ai_model_id: 'model',
      trigger: 'opened',
      rights_confirmed: true,
    });
    expect(String(enables[0]!.request_id)).to.match(/^[0-9a-f-]{36}$/);
    expect(root.querySelector('a[href="/console/flows/review"]')).to.exist;
  });

  it('clears the rights confirmation after any change', async () => {
    const root = await setup();
    await toConfirm(root);
    await confirm(root);
    await click(root, 'Back');
    await click(root, 'Check coverage');
    await waitUntil(
      () => !!root.querySelector('[aria-label="What this allows"]')
    );
    expect(
      (root.querySelector('sl-checkbox') as HTMLInputElement).checked
    ).to.equal(false);
  });

  it('links an existing paused reviewer and never creates an overlapping one', async () => {
    data['flows/review-setup/coverage'] = {
      events: ['pull_request_opened'],
      preset_id: 'preset',
      repositories: [
        {
          project_id: 'repo',
          state: 'paused',
          reviewers: [
            { id: 'old', name: 'Old', is_enabled: false, hidden: false },
          ],
        },
      ],
      estimate: {
        per_review: null,
        samples: 0,
        basis: 'Estimate unavailable: no metered reviews in this account yet.',
      },
    };
    const root = await setup();
    await toConfirm(root);
    expect(root.textContent).to.include('Estimate unavailable');
    expect(root.textContent).not.to.include('$0.00');
    expect(
      root.querySelector('a[href="/console/flows/old"]')!.textContent
    ).to.include('paused');
    expect(root.querySelector('sl-checkbox')).to.be.null;
    expect(enables).to.be.empty;
  });

  it('shows the reviewer that won a race and does not retry it', async () => {
    status['flows/review-setup/enable'] = 409;
    data['flows/review-setup/enable'] = {
      detail: {
        message: 'These events overlap an existing reviewer.',
        reviewer: { id: 'winner', name: 'Winner', hidden: false },
      },
    };
    const root = await setup();
    await toConfirm(root);
    await confirm(root);
    await click(root, 'Enable reviews');
    await waitUntil(() => root.textContent!.includes('Overlaps'));
    expect(root.querySelector('a[href="/console/flows/winner"]')).to.exist;
    expect(button(root, 'Retry 1 failed')).to.be.undefined;
  });

  it('keeps an opaque reviewer the caller cannot see unnamed', async () => {
    data['flows/review-setup/coverage'] = {
      events: ['pull_request_opened'],
      preset_id: 'preset',
      repositories: [
        {
          project_id: 'repo',
          state: 'covered',
          reviewers: [],
          hidden_reviewers: 1,
        },
      ],
      estimate: {
        per_review: null,
        samples: 0,
        basis: 'Estimate unavailable.',
      },
    };
    const root = await setup();
    await toConfirm(root);
    expect(root.textContent).to.include('An existing reviewer you cannot see.');
  });

  it('retries only the failed repositories with the same request ids', async () => {
    data['flows/review-setup/coverage'] = {
      events: ['pull_request_opened'],
      preset_id: 'preset',
      repositories: [
        {
          project_id: 'repo',
          state: 'uncovered',
          plan_digest: 'a'.repeat(64),
          samples,
        },
        {
          project_id: 'web',
          state: 'uncovered',
          plan_digest: 'a'.repeat(64),
          samples,
        },
      ],
      estimate: { per_review: 0.04, samples: 3, basis: 'Average of 3.' },
    };
    Object.assign(data['flows/review-setup/coverage']!, {
      choices: { model: null },
    });
    let calls = 0;
    (window.fetch as sinon.SinonStub).callsFake(async (input, init) => {
      const path = String(input).split('/api/v1/').pop()!.split('?')[0]!;
      if (path === 'flows/review-setup/enable') {
        const body = JSON.parse(String(init!.body));
        enables.push(body);
        calls += 1;
        if (body.project_id === 'web' && calls === 2)
          return new Response(JSON.stringify({ detail: 'Busy' }), {
            status: 503,
          });
        return new Response(
          JSON.stringify({ state: 'created', flow_id: 'f-' + body.project_id })
        );
      }
      if (path === 'flows/review-setup/receipts') {
        return Response.json({
          ...(data[path] as object),
          flow_id: new URL(String(input), location.origin).searchParams.get(
            'flow_id'
          ),
        });
      }
      return new Response(JSON.stringify(data[path] ?? []), {
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const root = await setup();
    await pick(root, 'example/web');
    await toConfirm(root);
    await confirm(root);
    await click(root, 'Enable reviews');
    await waitUntil(() => !!button(root, 'Retry 1 failed'));
    await click(root, 'Retry 1 failed');
    await waitUntil(() =>
      root.textContent!.includes('Waiting for the first review')
    );
    const web = enables.filter((e) => e.project_id === 'web');
    expect(web).to.have.length(2);
    expect(web[0]!.request_id).to.equal(web[1]!.request_id);
    expect(enables.filter((e) => e.project_id === 'repo')).to.have.length(1);
  });

  it('survives reload while waiting for the first review without restoring consent', async () => {
    const root = await setup();
    await toConfirm(root);
    await confirm(root);
    await click(root, 'Enable reviews');
    await waitUntil(() =>
      root.textContent!.includes('Waiting for the next pull request')
    );
    const resumed = await setup();
    await waitUntil(() =>
      resumed.textContent!.includes('Waiting for the next pull request')
    );
    expect(resumed.textContent).to.include('Step 4 of 4');
  });

  it('rechecks minutes on enable and blocks when they ran out', async () => {
    const root = await setup();
    await toConfirm(root);
    await confirm(root);
    data['account/details'] = { hosted_minutes_remaining: 0 };
    await click(root, 'Enable reviews');
    await waitUntil(() => root.textContent!.includes('exhausted'));
    expect(enables).to.be.empty;
  });

  it('accepts a returned reviewer model only from eligible choices and restores no consent', async () => {
    const before = location.href;
    try {
      data['ai-models'] = [
        model,
        { ...model, id: 'chosen', name: 'New choice' },
      ];
      sessionStorage.setItem(
        'review-setup:account:member',
        JSON.stringify({
          tracker: 'tracker',
          projects: ['repo'],
          model: 'model',
          step: 2,
          confirmed: true,
        })
      );
      history.replaceState(
        {},
        '',
        '/console/flows/new?setup=reviews&ai_model_id=chosen'
      );
      const root = await setup();
      expect(root.querySelector('select')?.value).to.equal('chosen');
      expect(root.querySelector('a[href*="/chosen?tab=usage"]')).to.exist;
      expect(location.search).to.equal('?setup=reviews');
      await click(root, 'Check coverage');
      await waitUntil(() => !!root.querySelector('sl-checkbox'));
      expect(
        (root.querySelector('sl-checkbox') as HTMLInputElement).checked
      ).to.equal(false);
      expect(enables).to.have.length(0);
    } finally {
      history.replaceState({}, '', before);
    }
  });

  for (const project of ['web', 'unavailable']) {
    it(`returns to the exact tracker project (${project}) without consent`, async () => {
      const before = location.href;
      const key = 'review-setup:account:member';
      try {
        sessionStorage.setItem(
          key,
          JSON.stringify({
            tracker: 'tracker',
            projects: ['repo'],
            model: 'model',
            trigger: 'updates',
            step: 2,
            confirmed: true,
          })
        );
        history.replaceState(
          {},
          '',
          `/console/flows/new?setup=reviews&trackerId=tracker&project=${project}#setup`
        );
        const root = await setup();
        const restored = JSON.parse(sessionStorage.getItem(key)!);
        expect(restored.projects).to.deep.equal(
          project === 'web' ? ['web'] : []
        );
        expect(restored.trigger).to.equal('updates');
        expect(restored.confirmed).not.to.equal(true);
        expect(location.search + location.hash).to.equal(
          '?setup=reviews#setup'
        );
        if (project === 'unavailable')
          expect(root.textContent).to.include('project is unavailable');
        expect(enables).to.have.length(0);
      } finally {
        history.replaceState({}, '', before);
      }
    });
  }

  it('keeps coverage and receipts without showing restricted usage or prices', async () => {
    Object.assign(data['auth/users/me']!, {
      permissions: [...REVIEW_PERMISSIONS],
    });
    Object.assign(data['flows/review-setup/receipts']!, {
      first_attempt: { id: 'one', status: 'SUCCEEDED', estimated_cost: 0.125 },
    });
    const root = await setup();
    await pick(root, 'example/api');
    await click(root, 'Continue');
    expect(root.querySelectorAll('a[href*="tab=usage"]').length).to.equal(0);
    await click(root, 'Check coverage');
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    expect(root.textContent).not.to.include('$0.04');
    expect(root.textContent).not.to.include('Average of 9');
    await confirm(root);
    await click(root, 'Enable reviews');
    await waitUntil(() => root.textContent!.includes('First attempt'));
    expect(root.textContent).to.include('Tune reviewer');
    expect(root.textContent).not.to.include('$0.125');
    expect(root.querySelectorAll('a[href*="tab=cost"]').length).to.equal(0);
  });

  it('shows the scoped estimate range, coverage and evaluated catalogue preview', async () => {
    Object.assign(data['flows/review-setup/coverage']!, {
      preview: {
        sentence: '{reviewer} uses {model} in {repositories}.',
        what_this_allows: true,
      },
      estimate: {
        per_review: 0.003,
        low: 0.001,
        high: 0.005,
        samples: 2,
        basis: '2 of 3 recent reviews.',
      },
    });
    const root = await setup();
    await toConfirm(root);
    expect(root.textContent!.replace(/\s+/g, ' ')).to.include(
      'Range $0.0010 to $0.0050'
    );
    expect(root.textContent).to.include('2 of 3 recent reviews.');
    expect(root.textContent).to.include('The hosted reviewer uses Model');
    const access = root.querySelector('what-this-allows')!;
    await access.updateComplete;
    expect(access.shadowRoot!.textContent).to.include('Cannot tell yet');
    expect(access.shadowRoot!.textContent).to.include('Refused');
    expect(root.activeElement?.id).to.equal('review-title');
  });

  it('says reviews run on this installation when Preloop is self-hosted', async () => {
    data.features = { edition: 'oss', features: {} };
    Object.assign(data['flows/review-setup/coverage']!, {
      preview: {
        sentence: '{reviewer} uses {model} in {repositories}.',
        what_this_allows: true,
      },
    });
    const root = await setup();
    const seen: string[] = [];
    const text = () => root.textContent!.replace(/\s+/g, ' ');
    await waitUntil(() =>
      text().includes('The reviewer runs on this installation.')
    );
    seen.push(text());
    await pick(root, 'example/api');
    await click(root, 'Continue');
    seen.push(text());
    await click(root, 'Check coverage');
    await waitUntil(
      () => !!root.querySelector('[aria-label="What this allows"]')
    );
    seen.push(text());
    expect(seen[1]).to.include('Runs on this installation.');
    expect(seen[2]).to.include(
      'Each review runs on this installation and may incur model charges.'
    );
    expect(seen[2]).to.include('The reviewer uses Model');
    for (const step of seen) {
      expect(step.toLowerCase()).to.not.include('hosted');
      expect(step).to.not.include('minutes');
      expect(step).to.not.include('Preloop runs');
    }
  });

  for (const project of ['web', 'outside']) {
    it(
      'validates the tracker return and keeps the originating route for ' +
        project,
      async () => {
        const before = location.href;
        try {
          history.replaceState(
            {},
            '',
            '/console/flows/new?setup=reviews&source=plan&trackerId=tracker&project=' +
              project +
              '#start'
          );
          const root = await setup();
          expect(
            requests.some((p) => p.includes('preferred=' + project))
          ).to.equal(true);
          expect(location.search + location.hash).to.equal(
            '?setup=reviews&source=plan#start'
          );
          const chosen = projects(root).querySelectorAll('input:checked');
          expect(chosen.length).to.equal(project === 'web' ? 1 : 0);
          if (project === 'web')
            expect(chosen[0]!.parentElement!.textContent).to.include(
              'example/web'
            );
          else expect(root.textContent).to.include('outside this tracker');
          expect(enables).to.be.empty;
        } finally {
          history.replaceState({}, '', before);
        }
      }
    );
  }

  it('pages and selects all matches by scoped count without rendering all pages', async () => {
    const rows = Array.from({ length: 52 }, (_, i) => ({
      id: String(i),
      name: 'api-' + i,
      tracker_id: 'tracker',
      organization: 'example',
    }));
    data['work/trackers'] = (params: URLSearchParams) => {
      if (params.get('count')) return { matched: rows.length, total: 70 };
      const index = Number(params.get('cursor'));
      return {
        items: rows.slice(index, index + 50),
        nextCursor: index ? null : '50',
      };
    };
    const root = await setup();
    const list = projects(root);
    expect(list.querySelectorAll('input').length).to.be.lessThan(50);
    list.querySelector<HTMLButtonElement>('.more')!.click();
    await waitUntil(() => list.textContent!.includes('example/api-51'));
    await click(root, 'Select all 52');
    await waitUntil(() => root.textContent!.includes('52 selected'));
    expect(list.querySelectorAll('input:checked').length).to.equal(
      list.querySelectorAll('input').length
    );
    expect(requests.some((p) => p.includes('count=true'))).to.be.true;
    expect(requests.some((p) => p.includes('cursor=50&limit=50'))).to.be.true;
  });

  it('drops consent and the reviewed plan on a stale or revoked enable', async () => {
    const root = await setup();
    await toConfirm(root);
    await confirm(root);
    const path = 'flows/review-setup/enable';
    data[path] = { detail: 'Access changed. Check coverage again.' };
    status[path] = 409;
    await click(root, 'Enable reviews');
    await waitUntil(() => !!button(root, 'Check coverage'));
    expect(root.querySelector('sl-checkbox')).to.be.null;
    await click(root, 'Check coverage');
    await waitUntil(() => !!root.querySelector('sl-checkbox'));
    expect((root.querySelector('sl-checkbox') as HTMLInputElement).checked).to
      .be.false;
    await confirm(root);
    status[path] = 403;
    await click(root, 'Enable reviews');
    await waitUntil(() =>
      root.textContent!.includes('You cannot create flows')
    );
    expect(root.querySelector('what-this-allows, sl-checkbox')).to.be.null;
    expect(enables).to.have.length(2);
  });

  it('keeps the newest scoped receipt, including a real hold and a missing post link', async () => {
    const path = 'flows/review-setup/receipts';
    const initial = { ...(data[path] as object), delayed: true };
    data[path] = initial;
    const root = await setup();
    await toConfirm(root);
    await confirm(root);
    await click(root, 'Enable reviews');
    await waitUntil(() => root.textContent!.includes('Event received'));
    let release!: () => void;
    data[path] = () =>
      new Promise((resolve) => {
        release = () => resolve(initial);
      });
    await click(root, 'Check for review');
    await waitUntil(() => !!release);
    data[path] = {
      ...initial,
      first_attempt: { id: 'one', status: 'SUCCEEDED' },
      latest_attempt: { id: 'two', status: 'WAITING_FOR_HUMAN' },
      first_posted: {
        execution_id: 'one',
        repository: 'example/api',
        pull_request: '7',
        provider_review_id: 'opaque',
      },
    };
    await click(root, 'Check for review');
    await waitUntil(() => root.textContent!.includes('No direct review link'));
    release();
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(root.textContent).to.include('Waiting for a response');
    expect(root.querySelector('a[href="/console/runs/two"]')).to.exist;
    expect(button(root, 'Open review')).to.be.undefined;
    data[path] = {
      ...(data[path] as object),
      latest_attempt: { id: 'two', status: 'SUCCEEDED', estimated_cost: 0.035 },
      latest_posted: {
        execution_id: 'two',
        review_url: 'https://example.com/example/api/pull/8',
      },
    };
    await click(root, 'Check for review');
    await waitUntil(() => root.textContent!.includes('Open latest review'));
    expect(root.textContent).to.include('Latest attempt · Posted');
    expect(root.textContent).to.include('$0.035');
    expect(root.textContent).not.to.include('unconfirmed');
    status[path] = 403;
    await click(root, 'Check for review');
    await waitUntil(() => root.textContent!.includes('outside your access'));
    expect(root.textContent).to.include('Receipt unavailable');
    expect(root.textContent).not.to.include('First review posted');
    expect(root.textContent).not.to.include('example/api');
  });

  it('hands off to Connect a tracker with a return to this setup', async () => {
    data.trackers = [];
    const root = await setup();
    const link = root.querySelector<HTMLAnchorElement>(
      'a[href*="dialog=connect"]'
    )!;
    expect(decodeURIComponent(link.href)).to.include(
      'returnTo=/console/flows/new?setup=reviews'
    );
    expect(root.textContent).to.include('Azure DevOps');
  });

  for (const [path, value, message] of [
    [
      'auth/users/me',
      { id: 'member', account_id: 'account', permissions: ['view_flows'] },
      'create flows',
    ],
    [
      'flows/presets/summary',
      [{ name: 'Pull Request Reviewer' }],
      'unavailable',
    ],
    [
      'ai-models',
      [
        {
          ...model,
          executor_eligibility: {
            hosted: { eligible: false, message: 'Access denied' },
          },
        },
      ],
      'Access denied',
    ],
  ] as const) {
    it('blocks setup when missing ' + path, async () => {
      data[path] = value;
      const root = await setup();
      if (path === 'ai-models') {
        await pick(root, 'example/api');
        await click(root, 'Continue');
      }
      expect(root.textContent).to.include(message);
      expect(root.querySelector('a[href*="preset_id"]')).to.be.null;
      expect(writes).empty;
      expect(root.querySelector('sl-checkbox')).to.be.null;
      expect(enables).to.be.empty;
    });
  }
});

describe('Review setup helpers', () => {
  it('maps all four providers to their open and update events', () => {
    expect(reviewEvents('github', 'opened')).to.deep.equal([
      'pull_request_opened',
    ]);
    expect(reviewEvents('gitlab', 'updates')).to.deep.equal([
      'merge_request_opened',
      'merge_request_updated',
    ]);
    expect(reviewEvents('azure_devops', 'updates')[1]).to.equal(
      'pull_request_updated'
    );
    expect(reviewEvents('bitbucket', 'opened')).to.deep.equal([
      'pull_request_opened',
    ]);
  });

  it('never calls a finished run posted', () => {
    const base = {
      flow_id: 'f',
      is_enabled: true,
      first_attempt: null,
      first_posted: null,
    };
    const attempt = (status: string, publication: string | null = null) => ({
      ...base,
      latest_attempt: { id: 'r', status, publication, start_time: null },
    });
    expect(receiptLine({ ...base, latest_attempt: null }).label).to.equal(
      'Waiting for the next pull request'
    );
    expect(receiptLine(attempt('SUCCEEDED')).label).to.equal(
      'Review ran but posting is unconfirmed.'
    );
    expect(receiptLine(attempt('SUCCEEDED', 'not_published')).label).to.equal(
      'Delivery failed'
    );
    expect(
      receiptLine(attempt('SUCCEEDED', 'already_reviewed')).label
    ).to.equal('Already reviewed');
    expect(receiptLine(attempt('RUNNING')).label).to.equal(
      'Review in progress'
    );
    expect(
      receiptLine({
        ...attempt('SUCCEEDED', 'published'),
        first_posted: {
          execution_id: 'r',
          repository: 'example/api',
          pull_request: '7',
          provider_review_id: '1',
          created_at: null,
        },
      }).label
    ).to.equal('Posted');
  });

  it('refuses unpriced or shared models', () => {
    const base = {
      id: 'm',
      name: 'm',
      provider_name: 'openai',
      executor_eligibility: { hosted: { eligible: true } },
    } as unknown as AIModel;
    expect(supportsReviewer(base)).to.equal(true);
    expect(supportsReviewer({ ...base, unpriced: true } as AIModel)).to.equal(
      false
    );
    expect(supportsReviewer({ ...base, is_shared: true } as AIModel)).to.equal(
      false
    );
  });
});

describe('Cost per review', () => {
  const base = {
    days: 30,
    cost: 0.1,
    attempts: 3,
    posted: 2,
    unpriced_requests: 0,
    complete: true,
    per_review: 0.05,
    first_posted: {
      execution_id: 'run-1',
      repository: 'example/api',
      pull_request: '7',
      created_at: null,
    },
    latest_posted: {
      execution_id: 'run-3',
      repository: 'example/api',
      pull_request: '8',
      created_at: null,
    },
  };

  it('titles a total Review cost, not Cost per review (#3357)', () => {
    expect(costTitle(base as never)).to.equal('Cost per review');
    expect(
      costTitle({ ...base, posted: 0, per_review: null } as never)
    ).to.equal('Review cost');
    expect(costTitle({ ...base, complete: false } as never)).to.equal(
      'Review cost'
    );
    expect(costTitle(undefined)).to.equal('Review cost');
  });

  it('states numerator and denominator and never invents an average', () => {
    expect(costSentence(base)).to.include('Est. $0.05 per review');
    expect(costSentence(base)).to.include('2 posted reviews and 3 attempts');
    const partial = {
      ...base,
      complete: false,
      per_review: null,
      unpriced_requests: 2,
    };
    expect(costSentence(partial)).to.include('Partial');
    expect(costSentence({ ...partial, posted: 0 })).to.include(
      '2 requests unpriced'
    );
    expect(costSentence({ ...base, per_review: null })).not.to.include('$0.00');
    expect(costSentence(partial)).not.to.include('per review:');
    const none = { ...base, posted: 0, per_review: null };
    expect(costSentence(none)).to.include('No posted reviews');
    expect(costSentence({ ...none, attempts: 0, cost: 0 })).to.equal(
      'No attempts in 30 days.'
    );
  });

  it('links the first and latest posted review cases', async () => {
    localStorage.setItem('accessToken', 'synthetic');
    sinon.stub(window, 'fetch').callsFake(
      async () =>
        new Response(JSON.stringify(base), {
          headers: { 'Content-Type': 'application/json' },
        })
    );
    try {
      const el = await fixture<
        HTMLElement & { updateComplete: Promise<boolean> }
      >(html`<review-cost .flowId=${'flow'}></review-cost>`);
      await waitUntil(() => el.shadowRoot!.textContent!.includes('Est.'));
      expect(el.shadowRoot!.querySelector('a[href="/console/runs/run-1"]')).to
        .exist;
      expect(el.shadowRoot!.querySelector('a[href="/console/runs/run-3"]')).to
        .exist;
    } finally {
      sinon.restore();
      localStorage.removeItem('accessToken');
    }
  });
});
