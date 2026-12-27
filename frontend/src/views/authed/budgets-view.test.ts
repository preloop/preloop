import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { BudgetsView, warningSuggestion } from './budgets-view';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { startFill, stopFill } from '../../components/agent-fill';
import { memberToken } from '../../test-helpers/member-token';
import { forgetPriceGapTargets } from '../../components/price-gap-fix';

const budget = {
  id: 'p1',
  name: 'Account',
  scope: 'account',
  state: 'Warning',
  period: 'monthly',
  current_spend_usd: 9,
  soft_limit_usd: 8,
  hard_limit_usd: 10,
  subject_type: 'account',
  version: '1',
  receipts: [],
  gaps: [],
};
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
describe('Budget periods and delivery', () => {
  let previous: string;
  let failRead = false;
  let refuse = '';
  let advanced = true;
  let over: Record<string, unknown> = {};
  let budgetGaps: string[] = [];
  let priceGaps: () => Response = () => json({ items: [] });
  let fetchStub: sinon.SinonStub;
  let requests: URL[];
  let writes: Record<string, unknown>[];
  let cache: ConsoleReadCache;
  beforeEach(() => {
    previous = location.href;
    history.replaceState({}, '', '/console/spend/budgets');
    localStorage.setItem('accessToken', 'test-access-token');
    cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      scope: 'scope',
      accessRevision: '1',
      account: 'account',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    requests = [];
    writes = [];
    budgetGaps = [];
    refuse = '';
    advanced = true;
    over = {};
    priceGaps = () => json({ items: [] });
    forgetPriceGapTargets();
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), location.origin);
        requests.push(url);
        if (refuse && url.pathname.includes(refuse))
          return json({ detail: 'Refused by the account settings' }, 403);
        if (url.pathname.endsWith('/console/price-gaps')) return priceGaps();
        if (url.pathname.endsWith('/auth/users/me'))
          return json({ id: 'self', permissions: null });
        if (url.pathname.endsWith('/configuration-capabilities'))
          return json({ advanced_budget_administration: advanced });
        if (
          failRead &&
          url.pathname.endsWith('/budget/page') &&
          url.searchParams.get('policy')
        ) {
          failRead = false;
          return json({ detail: 'Read failed' }, 503);
        }
        if (url.pathname.endsWith('/ai-models/directory')) {
          const later = url.searchParams.has('cursor');
          const id = later ? 'second' : 'first';
          return json({
            items: [{ id, name: id, alias: id }],
            next_cursor: later ? null : 'after',
          });
        }
        if (url.pathname.endsWith('/budget/page'))
          return json({
            items: [{ ...budget, gaps: budgetGaps, ...over }],
            nextCursor: null,
          });
        if (url.pathname.endsWith('/budget/count'))
          return json({ matched: 1, total: 296 });
        if (url.pathname.endsWith('/budget/review')) {
          const body = JSON.parse(String(init?.body));
          writes.push(body);
          return json({
            current: 9,
            recipients: 1,
            sample_refused: false,
            other_limits: 0,
            token: 'review',
            saved: body.token ? budget : null,
          });
        }
        return json([]);
      });
  });
  afterEach(() => {
    fetchStub.restore();
    setConsoleSession(null);
    sessionStorage.clear();
    history.replaceState({}, '', previous);
  });
  const mount = async (readOnly = false): Promise<BudgetsView> => {
    const el = await fixture<BudgetsView>(
      html`<budgets-view .readOnly=${readOnly}></budgets-view>`
    );
    await waitUntil(() => el.shadowRoot!.textContent!.includes('296 total'));
    return el;
  };
  const openDetails = async (): Promise<ShadowRoot> => {
    history.replaceState({}, '', '/console/spend/budgets?policy=p1');
    const root = (await mount()).shadowRoot!;
    await waitUntil(() =>
      root.textContent!.includes('No delivery receipts this period')
    );
    return root;
  };
  const input = (el: BudgetsView, amount: string): void => {
    const field =
      el.shadowRoot!.querySelector<HTMLInputElement>('input[type=number]')!;
    field.value = amount;
    field.dispatchEvent(new Event('input'));
  };
  const primary = (el: BudgetsView): HTMLElement =>
    el.shadowRoot!.querySelector<HTMLElement>('sl-button[variant=primary]')!;
  it('keeps a typed limit when the form closes, and only then', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'self'));
    const el = await mount();
    el.openEditor();
    await waitUntil(() => el.shadowRoot!.querySelector('input[type=number]'));
    input(el, '25');
    await el.updateComplete;
    const dialog = el.shadowRoot!.querySelector('sl-dialog')!;
    dialog.dispatchEvent(new CustomEvent('sl-hide'));
    await el.updateComplete;
    el.openEditor();
    await el.updateComplete;
    const limit = (): string =>
      el.shadowRoot!.querySelector<HTMLInputElement>('input[type=number]')!
        .value;
    expect(limit()).to.equal('25');
    expect(el.shadowRoot!.querySelector('[data-draft-notice]')).to.exist;
    [...el.shadowRoot!.querySelectorAll('sl-button')]
      .find((button) => button.textContent!.trim() === 'Cancel')!
      .click();
    await el.updateComplete;
    el.openEditor();
    await el.updateComplete;
    expect(limit()).to.equal('');
  });
  it('gives the focus back to the button that opened the dialog', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    const opener = document.createElement('button');
    root.append(opener);
    opener.focus();
    el.openEditor();
    const dialog = () => root.querySelector('sl-dialog')!;
    await waitUntil(() => dialog()?.open);
    await waitUntil(() => root.activeElement !== opener, 'focus moved in');
    (
      dialog() as unknown as { requestClose(source: string): void }
    ).requestClose('keyboard');
    await waitUntil(() => !dialog().open, 'closed');
    await waitUntil(() => root.activeElement === opener, 'focus is back');
  });

  it('keeps the review when a save gets no answer', async () => {
    const el = await mount();
    el.openEditor();
    await waitUntil(() => el.shadowRoot!.querySelector('input[type=number]'));
    input(el, '25');
    await el.updateComplete;
    primary(el).click();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('What this allows')
    );
    fetchStub
      .withArgs(sinon.match('/budget/review'))
      .rejects(new TypeError('Failed to fetch'));
    primary(el).click();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Preloop did not answer')
    );
    expect(el.shadowRoot!.textContent).to.include('What this allows');
    expect(el.shadowRoot!.textContent).not.to.include('Failed to fetch');
  });
  it('can replace the typed values with what somebody else saved', async () => {
    localStorage.setItem('accessToken', memberToken(1, 'self'));
    const el = await mount();
    el.openEditor({ ...budget } as never);
    await waitUntil(() => el.shadowRoot!.querySelector('input[type=number]'));
    input(el, '25');
    await el.updateComplete;
    el.remove();
    over = { version: '2', hard_limit_usd: 40 };
    const again = await mount();
    again.openEditor({ ...budget, ...over } as never);
    await waitUntil(() =>
      again.shadowRoot!.querySelector('input[type=number]')
    );
    const limit = (): string =>
      again.shadowRoot!.querySelector<HTMLInputElement>('input[type=number]')!
        .value;
    expect(limit()).to.equal('25');
    expect(again.shadowRoot!.textContent).to.include(
      'Somebody else changed this budget'
    );
    again.shadowRoot!.querySelector<HTMLElement>('[data-use-saved]')!.click();
    await again.updateComplete;
    expect(limit()).to.equal('40');
  });
  it('explains a budget whose agent this person cannot open, without a dead link', async () => {
    over = {
      name: 'Unavailable agent',
      scope: 'managed_agent',
      subject_type: 'managed_agent',
      subject_id: 'agent-1',
      target_available: false,
    };
    const root = await openDetails();
    expect(root.textContent!.replace(/\s+/g, ' ')).to.contain(
      'This agent was removed, or you do not have access to it. The budget is still in place. You can change its limits or remove it.'
    );
    expect(root.querySelector('a[href*="agent-1"]')).to.equal(null);
    expect(root.querySelector('a[href*="Unavailable"]')).to.equal(null);
    expect(root.textContent).to.contain('Edit budget');
  });
  it('opens the agent of a budget this person can see', async () => {
    over = {
      name: 'Docs writer',
      scope: 'managed_agent',
      subject_type: 'managed_agent',
      subject_id: 'agent-1',
      target_available: true,
    };
    const root = await openDetails();
    await waitUntil(() => root.querySelector('a[href*="agents/agent-1"]'));
    expect(root.textContent).not.to.contain('do not have access');
  });
  it('suggests editable dollars and never rounds up to the limit', () => {
    expect(warningSuggestion('')).to.equal('');
    expect(warningSuggestion('1500')).to.equal('1200');
    expect(warningSuggestion('0.01')).to.equal('0.008');
    expect(warningSuggestion('0')).to.equal('');
  });
  it('keeps pages and counts separate, restores the cached page and clears on revocation', async () => {
    const el = await mount();
    el.remove();
    const next = await mount();
    for (const kind of ['page', 'count'])
      expect(
        requests.filter((u) => u.pathname.endsWith('/budget/' + kind))
      ).to.have.length(2);
    cache.dispose();
    await next.updateComplete;
    expect(next.shadowRoot!.querySelector('console-windowed-list')).to.equal(
      null
    );
    expect(next.shadowRoot!.textContent).to.contain('grant access');
  });
  it('keeps the entries when the review is refused and the list may still be read', async () => {
    const el = await mount();
    el.openEditor();
    await waitUntil(() => !!el.shadowRoot!.querySelector('input[type=number]'));
    input(el, '50');
    await el.updateComplete;
    refuse = '/budget/review';
    primary(el).click();
    await waitUntil(() => el.shadowRoot!.querySelector('[role=alert]'));
    const words = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(words).to.contain('Nothing was saved. Your entries stay here');
    expect(words).to.contain('296 total');
    expect(
      el.shadowRoot!.querySelector<HTMLInputElement>('input[type=number]')!
        .value
    ).to.equal('50');
    // The same entries go out again once access is back.
    refuse = '';
    primary(el).click();
    await waitUntil(() => writes.length === 1);
    expect(writes[0]).to.include({ hard_limit_usd: 50 });
  });
  it('closes the page when reading is refused as well', async () => {
    const el = await mount();
    el.openEditor();
    await waitUntil(() => !!el.shadowRoot!.querySelector('input[type=number]'));
    input(el, '50');
    await el.updateComplete;
    refuse = '/budget/';
    primary(el).click();
    await waitUntil(() => el.shadowRoot!.textContent!.includes('grant access'));
    expect(el.shadowRoot!.querySelector('input')).to.equal(null);
  });
  it('honours managed agent launches and sends nothing before review', async () => {
    history.replaceState(
      {},
      '',
      '/console/spend/budgets?dialog=set&subject_type=managed_agent&subject_id=agent'
    );
    const el = await mount();
    await waitUntil(() => !!el.shadowRoot!.querySelector('input[type=number]'));
    input(el, '50');
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelectorAll('input[type=number]')[1].value
    ).to.equal('40');
    expect(writes).to.have.length(0);
    primary(el).click();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('What this allows')
    );
    expect(writes[0]).to.include({
      subject_type: 'managed_agent',
      subject_id: 'agent',
      notify_on_soft: true,
      notify_on_hard: true,
      soft_limit_usd: 40,
    });
    expect(writes[0].notification_user_ids).to.deep.equal(['self']);
    expect(writes[0].token).to.equal(undefined);
    primary(el).click();
    await waitUntil(() => writes.length === 2);
    expect(writes[1].token).to.equal('review');
  });
  it('opens the exact budget with no writes or edit controls for a cost viewer', async () => {
    history.replaceState({}, '', '/console/spend/budgets?policy=p1&dialog=set');
    const el = await mount(true);
    await waitUntil(() => !!el.shadowRoot!.querySelector('sl-dialog[open]'));
    expect(requests.some((r) => r.searchParams.get('policy') === 'p1')).to.be
      .true;
    expect(el.shadowRoot!.textContent).to.contain('Delivery');
    expect(el.shadowRoot!.textContent).not.to.contain('Edit budget');
    expect(writes).to.be.empty;
  });
  for (const [name, row, says] of [
    ['notifications', { notify_on_hard: true }, 'sends notifications'],
    ['one person', { subject_type: 'user' }, 'Budgets for one person'],
  ] as const)
    it(`says why a budget for ${name} cannot be edited on this edition`, async () => {
      history.replaceState({}, '', '/console/spend/budgets?policy=p1');
      over = row;
      advanced = false;
      const locked = await mount();
      const shown = () => locked.shadowRoot!.querySelector('sl-dialog[open]');
      await waitUntil(() => !!shown()?.querySelector('[data-locked]'));
      expect(shown()!.textContent).to.contain(says);
      expect(shown()!.textContent).not.to.contain('Edit budget');
      locked.remove();

      cache.dispose();
      cache = new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        scope: 'scope',
        accessRevision: '2',
        account: 'account',
      });
      setConsoleSession({ enabled: true, permissions: null, cache });
      advanced = true;
      const open = await mount();
      await waitUntil(() =>
        open
          .shadowRoot!.querySelector('sl-dialog[open]')
          ?.textContent?.includes('Edit budget')
      );
      expect(open.shadowRoot!.querySelector('[data-locked]')).to.equal(null);
    });
  it('shows the forecast in cents, with the exact amount on hover', async () => {
    const now = Date.parse('2026-12-11T00:00:00Z');
    const day = 86_400_000;
    const saved = { ...budget };
    // A few milliseconds of render time can change the sixth decimal.
    const clock = sinon.useFakeTimers({ now, toFake: ['Date'] });
    try {
      // At the midpoint, $8.517207 spent projects to $17.034414.
      Object.assign(budget, {
        current_spend_usd: 8.517207,
        soft_limit_usd: 100,
        hard_limit_usd: 200,
        period_start: new Date(now - 10 * day).toISOString(),
        period_end: new Date(now + 10 * day).toISOString(),
      });
      history.replaceState({}, '', '/console/spend/budgets?policy=p1');
      const el = await mount(true);
      await waitUntil(() =>
        el
          .shadowRoot!.querySelector('details summary')
          ?.textContent?.includes('Forecast')
      );
      expect(el.shadowRoot!.textContent).to.contain('$8.52');
      expect(el.shadowRoot!.textContent).not.to.contain('$8.517207');
      const summary = el.shadowRoot!.querySelector('details summary')!;
      const text = summary.textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain('Forecast · $17.03 est.');
      expect(text).not.to.contain('17.034');
      expect(
        summary.querySelector('span[title]')!.getAttribute('title')
      ).to.equal('$17.034414');
    } finally {
      clock.restore();
      for (const key of Object.keys(budget))
        if (!(key in saved)) delete (budget as Record<string, unknown>)[key];
      Object.assign(budget, saved);
    }
  });
  it('retries the receipt read without repeating a confirmed save', async () => {
    const el = await mount();
    expect(el.shadowRoot!.querySelector('sl-dialog')).not.to.exist;
    el.openEditor();
    await el.updateComplete;
    input(el, '50');
    await el.updateComplete;
    primary(el).click();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('What this allows')
    );
    failRead = true;
    primary(el).click();
    await waitUntil(
      () => primary(el)?.textContent?.includes('Check again') ?? false
    );
    primary(el).click();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Budget saved and verified.')
    );
    expect(writes.length).to.equal(2);
  });

  it('keeps the typed values and can save after somebody else changed or removed the budget', async () => {
    const el = await mount();
    let stored: Record<string, unknown> | null = {
      ...budget,
      version: '2',
      hard_limit_usd: 61,
      soft_limit_usd: null,
    };
    const inner = window.fetch;
    fetchStub.restore();
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), location.origin);
        if (url.pathname.endsWith('/budget/page'))
          return json({ items: stored ? [stored] : [], nextCursor: null });
        if (url.pathname.endsWith('/budget/review')) {
          const body = JSON.parse(String(init?.body));
          if (body.policy_id && body.version !== stored?.version)
            return json({ detail: 'Review the change again.' }, 409);
        }
        return inner(input, init);
      });
    el.openEditor({ ...budget, notification_user_ids: ['self'] } as never);
    await el.updateComplete;
    input(el, '55');
    await el.updateComplete;
    const press = async (): Promise<string> => {
      primary(el).click();
      await waitUntil(() => !(el as unknown as { busy: boolean }).busy);
      await el.updateComplete;
      return el.shadowRoot!.querySelector('sl-dialog')!.textContent!;
    };
    const scrolled = sinon.spy(Element.prototype, 'scrollIntoView');
    expect(await press()).to.contain('It now has a limit of $61');
    // The footer hides the end of this form on a phone.
    expect(
      scrolled.thisValues.some((node: Element) =>
        node.textContent?.includes('It now has a limit of $61')
      )
    ).to.equal(true);
    scrolled.restore();
    expect(
      el.shadowRoot!.querySelector<HTMLInputElement>('input[type=number]')!
        .value
    ).to.equal('55');
    expect(await press()).to.contain('Refuse new priced calls');
    expect(writes.at(-1)).to.include({ version: '2', hard_limit_usd: 55 });

    stored = null;
    expect(await press()).to.contain('Somebody else removed this budget');
    await press();
    expect(writes.at(-1)!.policy_id).to.equal(undefined);
    expect(writes.at(-1)!.hard_limit_usd).to.equal(55);
  });
  it('pages model aliases and subjects, and cancels an unconfirmed launch', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    const launch = new AbortController();
    el.launchEditor(launch.signal);
    const button = (name: string) =>
      Array.from(root.querySelectorAll<HTMLElement>('sl-button')).find(
        (n) => n.textContent?.trim() === name
      );
    await waitUntil(() => button('More models'));
    button('More models')!.click();
    await waitUntil(() =>
      root.querySelector('[aria-label="Model alias"] option[value="second"]')
    );
    const scope = root.querySelector<HTMLSelectElement>(
      'sl-dialog [aria-label="Scope"]'
    )!;
    scope.value = 'ai_model';
    scope.dispatchEvent(new Event('change'));
    await waitUntil(() => button('Load more'));
    button('Load more')!.click();
    await waitUntil(() =>
      root.querySelector('[aria-label="Model"] option[value="second"]')
    );
    const reads = requests.filter((r) =>
      r.pathname.endsWith('/ai-models/directory')
    );
    expect(reads.map((r) => r.searchParams.get('cursor'))).to.deep.equal([
      null,
      'after',
      null,
      'after',
    ]);
    expect(reads.every((r) => r.searchParams.get('limit') === '50')).to.be.true;
    expect(requests.some((r) => r.pathname.endsWith('/ai-models'))).to.be.false;
    launch.abort();
    await el.updateComplete;
    expect(root.querySelector('sl-dialog[open]')).not.to.exist;
    expect(writes).to.be.empty;
  });

  it('opens one budget to edit and takes a new limit and warning, saving nothing', async () => {
    // The page may open by the same address: the editor still opens once.
    history.replaceState({}, '', '/console/spend/budgets?dialog=set&policy=p1');
    const el = await mount();
    await el.launchEditor(new AbortController().signal, {
      policy: 'p1',
      fields: ['limit_usd', 'warn_usd'],
    });
    await el.updateComplete;
    const form = el.shadowRoot!.querySelector<HTMLElement>(
      '[data-agent-form="budget.edit"]'
    )!;
    expect(form.dataset.agentObject).to.equal('p1');
    const field = (name: string): HTMLInputElement =>
      form.querySelector(`[data-agent-field="${name}"]`)!;
    expect(field('limit_usd').value).to.equal('10');
    try {
      startFill('draft.budget.edit', { limit_usd: '50', warn_usd: '40' });
      await waitUntil(() => field('warn_usd').value === '40');
      await el.updateComplete;
      expect(field('limit_usd').value).to.equal('50');
      expect(form.querySelectorAll('[data-agent-filled]')).to.have.length(2);
    } finally {
      stopFill();
    }
    expect(writes).to.be.empty;
  });

  it('shows the limit of a warning-only budget when a limit is on its way', async () => {
    over = { hard_limit_usd: null };
    const el = await mount();
    const limit = () =>
      el.shadowRoot!.querySelector('[data-agent-field="limit_usd"]');
    await el.launchEditor(new AbortController().signal, { policy: 'p1' });
    await el.updateComplete;
    expect(limit()).to.equal(null);
    await el.launchEditor(new AbortController().signal, {
      policy: 'p1',
      fields: ['limit_usd'],
    });
    await el.updateComplete;
    expect(limit()).to.exist;
  });

  it('says why when the budget of a launch cannot be read, and opens nothing', async () => {
    const el = await mount();
    failRead = true;
    await el.launchEditor(new AbortController().signal, { policy: 'p1' });
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('sl-dialog[open]')).not.to.exist;
    expect(el.shadowRoot!.textContent).to.contain('Read failed');
  });

  it('requires explicit warning opt-out and permits zero only when off', async () => {
    const el = await mount();
    el.openEditor();
    await el.updateComplete;
    input(el, '0');
    await el.updateComplete;
    primary(el).click();
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.contain(
      'above zero and below the limit'
    );
    el.shadowRoot!.querySelector<HTMLInputElement>(
      'input[type=checkbox]'
    )!.click();
    await el.updateComplete;
    input(el, '50');
    await el.updateComplete;
    primary(el).click();
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.contain(
      'Confirm you will get no advance warning'
    );
    input(el, '0');
    await el.updateComplete;
    primary(el).click();
    await waitUntil(() => writes.length === 1);
    expect(writes[0]).to.include({
      hard_limit_usd: 0,
      soft_limit_usd: null,
      notify_on_soft: false,
    });
  });
  it('fixes a price through the server target, never an empty model search', async () => {
    const gap = (alias: string, editor: string | null, extra = {}) => ({
      id: `price:${alias}`,
      model_alias: alias,
      requests: 2,
      first_at: '2026-12-01T00:00:00+00:00',
      last_at: '2026-12-02T00:00:00+00:00',
      providers: ['example-provider'],
      cause: editor ? 'unknown_price' : 'id_absent',
      ai_model_id: editor,
      model_name: null,
      current_alias: alias,
      fingerprint: 'f'.repeat(64),
      editor: { available: editor !== null, ai_model_id: editor },
      historical: { available: false, reason: 'use_editor' },
      dismissed: false,
      ...extra,
    });
    budgetGaps = [
      'example/editable',
      'example/no-record',
      'example/mine-dismissed',
      'example/closed',
    ];
    let failures = 1;
    priceGaps = () =>
      failures-- > 0
        ? json({ detail: 'unavailable' }, 503)
        : json({
            items: [
              gap('example/editable', 'model-1'),
              gap('example/no-record', null),
              gap('example/mine-dismissed', null, { dismissed: true }),
            ],
            // A targeted read answers for every alias it was asked about.
            complete: true,
          });
    history.replaceState({}, '', '/console/spend/budgets?policy=p1&dialog=set');
    const el = await mount(true);
    await waitUntil(() => !!el.shadowRoot!.querySelector('price-gap-fix'));
    const fixes = () => [...el.shadowRoot!.querySelectorAll('price-gap-fix')];
    const shown = () =>
      fixes()
        .map((f) => f.shadowRoot!.textContent!.replace(/\s+/g, ' ').trim())
        .join(' | ');
    // An unknown reply is said, with Retry; no link pretends to know.
    await waitUntil(() => shown().includes('Could not check this price'));
    expect(fixes().flatMap((f) => [...f.shadowRoot!.querySelectorAll('a')])).to
      .be.empty;
    fixes()[0].shadowRoot!.querySelector<HTMLButtonElement>('button')!.click();
    await waitUntil(() => shown().includes('Fix price'));
    const links = fixes().flatMap((f) => [
      ...f.shadowRoot!.querySelectorAll('a'),
    ]);
    const hrefs = links.map((a) => new URL(a.href));
    expect(hrefs.some((u) => u.pathname === '/console/models')).to.be.false;
    // No search anywhere; the Inbox link may only name its exact item.
    expect(
      hrefs.some(
        (u) =>
          u.searchParams.has('search') ||
          (u.searchParams.has('q') &&
            u.searchParams.get('q') !== u.searchParams.get('item'))
      )
    ).to.be.false;
    const editor = hrefs.find((u) => u.pathname === '/console/models/model-1')!;
    expect(editor.searchParams.get('pricing')).to.equal('edit');
    expect(editor.searchParams.get('back')).to.contain(
      '/console/spend/budgets'
    );
    expect(shown()).to.contain(
      'These requests name no model record you can open.'
    );
    expect(
      hrefs.some(
        (u) => u.searchParams.get('item') === 'price:example/no-record'
      )
    ).to.be.true;
    expect(shown()).to.contain('Dismissed for you');
    expect(shown()).to.contain('Not among your open price gaps');
    expect(shown()).not.to.match(/deleted/i);
    expect(writes).to.be.empty;
  });

  const select = (el: BudgetsView, label: string): HTMLSelectElement | null =>
    el.shadowRoot!.querySelector<HTMLSelectElement>(
      `sl-dialog select[aria-label="${label}"]`
    );
  const choose = async (
    el: BudgetsView,
    label: string,
    value: string
  ): Promise<void> => {
    const field = select(el, label)!;
    field.value = value;
    field.dispatchEvent(new Event('change'));
    await el.updateComplete;
  };

  it('reviews an alert-only budget on estimated usage without any stop option', async () => {
    history.replaceState(
      {},
      '',
      '/console/spend/budgets?dialog=set&subject_type=user&subject_id=user-1'
    );
    const el = await mount();
    await waitUntil(() => !!select(el, 'Counts'));
    expect(select(el, 'Counts')!.value).to.equal('metered');
    input(el, '50');
    await choose(el, 'Counts', 'api_equivalent_estimate');
    const words = (): string =>
      el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(
      [...select(el, 'Effect')!.options].map((o) => o.textContent!.trim())
    ).to.eql(['Warn only']);
    expect(words()).to.contain('This is an estimate, not a bill');
    for (const gone of ['Limit · USD', 'Notify on refusal', 'Try another call'])
      expect(words()).not.to.contain(gone);
    input(el, '120');
    await el.updateComplete;
    primary(el).click();
    await waitUntil(() => writes.length === 1);
    expect(writes[0]).to.include({
      basis: 'api_equivalent_estimate',
      subject_type: 'user',
      subject_id: 'user-1',
      hard_limit_usd: null,
      soft_limit_usd: 120,
      notify_on_soft: true,
      notify_on_hard: false,
    });
    await waitUntil(() => words().includes('This budget will not stop calls.'));
    expect(words()).to.contain('Estimated usage at API prices, not a bill');
    expect(words()).not.to.contain('What this allows');
  });

  it('offers a team only the estimate and an agent only metered spend', async () => {
    const el = await mount();
    el.openEditor();
    await waitUntil(() => !!select(el, 'Scope'));
    expect(select(el, 'Counts')).to.equal(null);
    await choose(el, 'Scope', 'team');
    expect(
      [...select(el, 'Counts')!.options].map((o) => o.textContent!.trim())
    ).to.eql(['Estimated usage']);
    await choose(el, 'Scope', 'managed_agent');
    expect(select(el, 'Counts')).to.equal(null);
    expect(select(el, 'Effect')!.options).to.have.length(2);
  });

  it('names the basis next to an estimated amount', async () => {
    const saved = { ...budget };
    try {
      Object.assign(budget, {
        name: 'Jane Doe',
        scope: 'user',
        subject_type: 'user',
        basis: 'api_equivalent_estimate',
        current_spend_usd: null,
        current_estimate_usd: 131.4,
        soft_limit_usd: 120,
        hard_limit_usd: null,
      });
      history.replaceState({}, '', '/console/spend/budgets?policy=p1');
      const el = await mount(true);
      await waitUntil(() => el.shadowRoot!.querySelector('sl-dialog .summary'));
      const list = el.shadowRoot!.querySelector('console-windowed-list')!;
      await waitUntil(() => list.shadowRoot!.textContent!.includes('Jane Doe'));
      const row = list.shadowRoot!.textContent!.replace(/\s+/g, ' ');
      expect(row).to.contain('$131.40');
      expect(row).to.contain('Estimated usage at API prices, not a bill');
      const detail = el
        .shadowRoot!.querySelector('sl-dialog')!
        .textContent!.replace(/\s+/g, ' ');
      expect(detail).to.contain('$131.40 est.');
      expect(detail).to.contain('This is an estimate, not a bill');
      expect(detail).not.to.contain('Limit—');
    } finally {
      for (const key of Object.keys(budget))
        if (!(key in saved)) delete (budget as Record<string, unknown>)[key];
      Object.assign(budget, saved);
    }
  });
});
