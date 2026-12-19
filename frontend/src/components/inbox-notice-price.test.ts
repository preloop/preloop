import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys } from '@web/test-runner-commands';
import type { InboxRow } from '../console-inbox-item';
import { INBOX_CHANGED_EVENT, inboxWaiting } from '../console-inbox-item';
import { ConsoleReadCache } from '../console-read-cache';
import './inbox-notice';
import type { InboxNotice } from './inbox-notice';
import type { PriceGapRepair } from './price-gap-repair';
import { setConsoleSession, type ConsoleSession } from '../console-session';

const ALIAS = 'example/legacy-model';
const FIRST = '2026-11-02T09:30:00+00:00';
const LAST = '2026-11-05T09:30:00+00:00';

function gapRow(evidence: Record<string, unknown> = {}): InboxRow {
  return {
    id: `price:${ALIAS}`,
    kind: 'limits',
    priority: 5,
    deadline: null,
    requested_at: FIRST,
    decided_at: null,
    revision: '3',
    eligible: true,
    title: `${ALIAS} needs a price`,
    detail: 'Review unpriced requests',
    evidence: {
      price_gap: true,
      model: ALIAS,
      requests: 3,
      ai_model_id: null,
      first_at: FIRST,
      last_at: LAST,
      can_edit: true,
      cause: 'id_absent',
      providers: ['example-provider'],
      model_name: null,
      current_alias: null,
      gap_fingerprint: 'a'.repeat(64),
      ...evidence,
    },
    case_id: null,
    fingerprint: null,
    state: 'waiting',
  };
}

async function mount(
  row: InboxRow,
  permissions: string[] | null = null,
  compact = false
): Promise<InboxNotice> {
  const element = await fixture<InboxNotice>(
    html`<inbox-notice
      ?compact=${compact}
      .row=${row}
      .permissions=${permissions}
    ></inbox-notice>`
  );
  await element.updateComplete;
  return element;
}

const text = (element: InboxNotice) =>
  element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

const buttons = (element: InboxNotice) =>
  Array.from(element.shadowRoot!.querySelectorAll('sl-button'));

const button = (element: InboxNotice, label: string) =>
  buttons(element).find((b) => b.textContent!.trim() === label) as
    HTMLElement | undefined;

const hrefs = (element: InboxNotice) =>
  Array.from(element.shadowRoot!.querySelectorAll('a'), (a) => ({
    text: a.textContent!.trim(),
    href: a.getAttribute('href'),
  }));

function json(body: unknown, status = 200): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('inbox-notice: unpriced models', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    setConsoleSession(null);
    fetchStub.restore();
    localStorage.removeItem('accessToken');
  });

  it('explains a missing model record instead of landing on an empty search', async () => {
    const element = await mount(gapRow());
    expect(text(element)).to.contain(
      `no model you can open answers to ${ALIAS}`
    );
    expect(text(element)).to.contain('cannot be re-estimated');
    expect(hrefs(element).map((a) => a.text)).not.to.include('Set price');
    expect(
      hrefs(element).some((a) => (a.href ?? '').includes('/console/models?q='))
    ).to.equal(false);
    // Dates and context.
    expect(text(element)).to.contain('example-provider');
    expect(element.shadowRoot!.querySelector(`time[datetime="${FIRST}"]`)).to
      .exist;
    expect(element.shadowRoot!.querySelector(`time[datetime="${LAST}"]`)).to
      .exist;
    expect(button(element, 'Dismiss for me')).to.exist;
  });

  it('opens the authorized price editor in one step with the Spend return', async () => {
    const element = await mount(
      gapRow({
        cause: 'unknown_price',
        ai_model_id: 'model-1',
        can_edit_model: true,
        model_name: 'Example',
      }),
      ['view_cost', 'edit_ai_models']
    );
    const set = hrefs(element).find((a) => a.text === 'Set price')!;
    expect(set.href).to.equal(
      '/console/models/model-1?pricing=edit&back=' +
        encodeURIComponent('/console/spend?group=model')
    );
  });

  it('withholds the editor without model access and says who can act', async () => {
    const element = await mount(
      gapRow({ cause: 'unknown_price', ai_model_id: 'model-1' }),
      ['view_cost']
    );
    expect(hrefs(element).map((a) => a.text)).not.to.include('Set price');
    expect(text(element)).to.contain('An admin with model and budget access');
    expect(button(element, 'Dismiss for me')).to.exist;
  });

  it('opens no editor the server did not grant, whatever the role', async () => {
    const element = await mount(
      gapRow({
        cause: 'disabled',
        ai_model_id: 'model-1',
        model_name: 'Example',
        can_edit_model: false,
      }),
      ['view_cost', 'edit_ai_models', 'manage_budgets']
    );
    expect(
      hrefs(element).some((a) => (a.href ?? '').includes('/console/models/'))
    ).to.equal(false);
  });

  it('names each traced cause', async () => {
    const cases: [Record<string, unknown>, string][] = [
      [{ cause: 'unavailable' }, 'not available to you'],
      [{ cause: 'ambiguous' }, 'More than one provider or model answers'],
      [{ cause: 'retired', model_name: 'Example' }, 'Example is retired'],
      [{ cause: 'disabled', model_name: 'Example' }, 'gateway turned off'],
      [
        {
          cause: 'renamed',
          model_name: 'Example',
          current_alias: 'example/new',
        },
        'Example now answers to example/new',
      ],
      [
        { cause: 'built_in', model_name: 'Example' },
        'built-in model, so its own price is not edited here',
      ],
      [{ cause: 'priced_since', model_name: 'Example' }, 'has a price now'],
    ];
    for (const [evidence, sentence] of cases) {
      const element = await mount(gapRow(evidence));
      expect(text(element), String(evidence.cause)).to.contain(sentence);
    }
  });

  it('offers pricing the exact past period only where it is safe', async () => {
    const admin = ['view_cost', 'edit_ai_models', 'manage_budgets'];
    const builtIn = {
      cause: 'retired',
      ai_model_id: 'model-1',
      can_edit_model: true,
      past_price_target: true,
    };
    expect(button(await mount(gapRow(builtIn), admin), 'Price past requests'))
      .to.exist;
    // A shared built-in model, or an alias-only match, is never offered.
    for (const evidence of [
      { ...builtIn, cause: 'built_in', past_price_target: false },
      { ...builtIn, past_price_target: false },
      { ...builtIn, past_price_target: undefined },
      { ...builtIn, can_edit_model: false },
    ])
      expect(
        button(await mount(gapRow(evidence), admin), 'Price past requests'),
        JSON.stringify(evidence)
      ).not.to.exist;
    const shared = await mount(
      gapRow({
        ...builtIn,
        cause: 'built_in',
        past_price_target: false,
        can_edit_model: false,
      }),
      admin
    );
    expect(text(shared)).to.contain('set for the whole instance');
    const aliasOnly = await mount(
      gapRow({ ...builtIn, past_price_target: false, can_edit_model: false }),
      admin
    );
    expect(text(aliasOnly)).to.contain('do not name their model record');
    for (const evidence of [
      { cause: 'id_absent' },
      { cause: 'unavailable' },
      { cause: 'ambiguous' },
      { ...builtIn, providers: ['a', 'b'] },
      { ...builtIn, last_at: '2027-03-01T00:00:00+00:00' },
    ])
      expect(
        button(await mount(gapRow(evidence), admin), 'Price past requests'),
        JSON.stringify(evidence)
      ).not.to.exist;
    expect(
      button(
        await mount(gapRow(builtIn), ['view_cost', 'edit_ai_models']),
        'Price past requests'
      )
    ).not.to.exist;
  });

  it('dismisses a full-length alias for this person and keeps a receipt with Undo', async () => {
    const alias = 'example/%2F+#?'.padEnd(255, 'x');
    const id = `price:${alias}`;
    fetchStub.resolves(json({ id }));
    const element = await mount({ ...gapRow({ model: alias }), id });
    button(element, 'Dismiss for me')!.click();
    await waitUntil(() => text(element).includes('Dismissed for you'));
    const [url, init] = fetchStub.firstCall.args as [string, RequestInit];
    const path =
      '/api/v1/console/price-gaps/dismissals/' + encodeURIComponent(id);
    expect(url).to.contain(path);
    expect(init.method).to.equal('PUT');
    expect(JSON.parse(String(init.body))).to.deep.equal({
      fingerprint: 'a'.repeat(64),
      last_at: LAST,
    });
    expect(text(element)).to.contain('Others still see it');
    await waitUntil(
      () =>
        element.shadowRoot!.activeElement ===
        element.shadowRoot!.querySelector('.dismissed')
    );
    fetchStub.resetHistory();
    fetchStub.resolves(json(null, 204));
    button(element, 'Undo')!.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => text(element).includes('Dismiss for me'));
    expect(element.shadowRoot!.activeElement?.textContent?.trim()).to.equal(
      'Dismiss for me'
    );
    expect(fetchStub.firstCall.args[0]).to.contain(path);
    expect((fetchStub.firstCall.args[1] as RequestInit).method).to.equal(
      'DELETE'
    );
  });

  function startSession(): void {
    setConsoleSession({
      enabled: true,
      permissions: ['view_cost'],
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        scope: 'one',
        accessRevision: '1',
      }),
    });
  }

  for (const compact of [true, false]) {
    it(`keeps Undo and its count on ${compact ? 'Home' : 'Inbox'} until the dismissal handler answers`, async () => {
      startSession();
      let restored = false;
      const writes: string[] = [];
      const counts: number[] = [];
      const row = gapRow();
      fetchStub.callsFake(async (url, init) => {
        if (String(url).endsWith('/inbox/count')) {
          const waiting = restored ? 3 : 2;
          counts.push(waiting);
          return json({ scope: 'one', waiting });
        }
        writes.push(init.method);
        if (init.method === 'PUT') return json({ id: row.id });
        return json(
          { detail: restored ? 'Dismissal not found' : 'Not Found' },
          404
        );
      });
      const element = await mount(row, ['view_cost'], compact);
      const root = element.shadowRoot!;
      root.querySelector<HTMLElement>('[data-dismiss-price]')!.click();
      await waitUntil(() => inboxWaiting() === 2);
      const undo = root.querySelector<HTMLElement>(
        compact ? 'button.link' : 'sl-button'
      )!;
      undo.focus();
      await sendKeys({ press: 'Enter' });
      await waitUntil(
        () =>
          root.querySelector('[role="alert"]') ||
          !root.querySelector('.dismissed')
      );
      expect(
        root.querySelector('[role="alert"]')?.textContent ?? ''
      ).to.contain('Could not restore');
      expect(text(element)).to.contain('Dismissed for you');
      expect(root.activeElement).to.equal(undo);
      expect(inboxWaiting()).to.equal(2);
      expect(counts).to.deep.equal([2]);
      expect(writes).to.deep.equal(['PUT', 'DELETE']);

      // Another tab already restored it before the person tried Undo again.
      restored = true;
      await sendKeys({ press: 'Enter' });
      await waitUntil(() => inboxWaiting() === 3);
      expect(root.querySelector('[role="alert"]')).not.to.exist;
      expect(root.activeElement).to.equal(
        root.querySelector('[data-dismiss-price]')
      );
      expect(counts).to.deep.equal([2, 3]);
      expect(writes).to.deep.equal(['PUT', 'DELETE', 'DELETE']);
    });
  }

  it('ignores a late Undo after the account changes', async () => {
    startSession();
    fetchStub.onFirstCall().resolves(json({ id: gapRow().id }));
    fetchStub.onSecondCall().resolves(json({ waiting: 2 }));
    const element = await mount(gapRow());
    button(element, 'Dismiss for me')!.click();
    await waitUntil(() => inboxWaiting() === 2);
    let finish!: (response: Response) => void;
    fetchStub
      .onThirdCall()
      .returns(new Promise<Response>((resolve) => (finish = resolve)));
    const undo = button(element, 'Undo')!;
    undo.click();
    await waitUntil(() => undo.hasAttribute('loading'));
    setConsoleSession(null);
    finish(json({ detail: 'Dismissal not found' }, 404));
    await waitUntil(() => !undo.hasAttribute('loading') || !undo.isConnected);
    expect(fetchStub.callCount).to.equal(3);
    expect(inboxWaiting()).to.equal(undefined);
    expect(button(element, 'Dismiss for me')).not.to.exist;
  });

  it('rolls the notice back when the dismissal fails', async () => {
    fetchStub.resolves(json({ detail: 'boom' }, 500));
    const element = await mount(gapRow());
    button(element, 'Dismiss for me')!.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => text(element).includes('Could not dismiss'));
    expect(text(element)).not.to.contain('Dismissed for you');
    expect(element.shadowRoot!.activeElement?.textContent?.trim()).to.equal(
      'Dismiss for me'
    );
  });

  it('leaves focus where the person moved while dismissing', async () => {
    let finish!: (response: Response) => void;
    fetchStub.returns(new Promise<Response>((resolve) => (finish = resolve)));
    const element = await mount(gapRow());
    const next = await fixture<HTMLButtonElement>(html`<button>Next</button>`);
    button(element, 'Dismiss for me')!.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => button(element, 'Undo')?.hasAttribute('loading'));
    next.focus();
    finish(json({ id: element.row.id }));
    await waitUntil(() => !button(element, 'Undo')?.hasAttribute('loading'));
    expect(document.activeElement === next).to.equal(true);
  });

  it('asks for a new look when the gap changed since it was shown', async () => {
    fetchStub.resolves(
      json({ detail: 'This price gap changed. Review it again.' }, 409)
    );
    const changed = sinon.spy();
    window.addEventListener(INBOX_CHANGED_EVENT, changed);
    try {
      const element = await mount(gapRow());
      button(element, 'Dismiss for me')!.click();
      await waitUntil(() => text(element).includes('Review it again'));
      expect(changed.calledOnce).to.equal(true);
      expect(text(element)).not.to.contain('Dismissed for you');
    } finally {
      window.removeEventListener(INBOX_CHANGED_EVENT, changed);
    }
  });

  it('keeps fix and dismiss in the compact notification', async () => {
    const element = await mount(
      gapRow({
        cause: 'unknown_price',
        ai_model_id: 'model-1',
        can_edit_model: true,
      }),
      ['view_cost', 'edit_ai_models'],
      true
    );
    expect(hrefs(element).map((a) => a.text)).to.include('Set price');
    expect(element.shadowRoot!.querySelector('sl-button')).not.to.exist;
    fetchStub.resolves(json({ id: `price:${ALIAS}` }));
    const dismiss =
      element.shadowRoot!.querySelector<HTMLButtonElement>('button.link')!;
    expect(dismiss.textContent!.trim()).to.equal('Dismiss for me');
    dismiss.click();
    await waitUntil(() => text(element).includes('Dismissed for you'));
    expect(text(element)).to.contain('Undo');
    // Undo by keyboard hands focus back to Dismiss for me, not the page.
    fetchStub.resolves(json(null, 204));
    const undo = [
      ...element.shadowRoot!.querySelectorAll<HTMLButtonElement>('button.link'),
    ].find((b) => b.textContent!.trim() === 'Undo')!;
    undo.focus();
    undo.click();
    await waitUntil(() => text(element).includes('Dismiss for me'));
    await waitUntil(
      () =>
        element.shadowRoot!.activeElement?.textContent?.trim() ===
        'Dismiss for me',
      'focus returns to Dismiss for me'
    );
    const missing = await mount(gapRow(), null, true);
    expect(hrefs(missing).map((a) => a.href)).to.include(
      '/console/inbox?item=' + encodeURIComponent(`price:${ALIAS}`)
    );
  });
});

describe('price-gap-repair', () => {
  let fetchStub: sinon.SinonStub;
  const offer = {
    id: `price:${ALIAS}`,
    model_alias: ALIAS,
    requests: 3,
    first_at: FIRST,
    last_at: LAST,
    providers: ['example-provider'],
    cause: 'built_in',
    ai_model_id: 'model-1',
    model_name: 'Example',
    current_alias: ALIAS,
    fingerprint: 'a'.repeat(64),
    editor: { available: false, ai_model_id: 'model-1' },
    dismissed: false,
    historical: {
      available: true,
      reason: null,
      provider: 'example-provider',
      model_alias: ALIAS,
      ai_model_id: 'model-1',
      start: FIRST,
      end: '2026-11-05T09:30:01+00:00',
    },
  };
  const preview = {
    rows_examined: 3,
    rows_updated: 0,
    rows_skipped: 0,
    cost_before: 0,
    cost_after: 0.42,
    dry_run: true,
    preview_token: 'token-1',
    source_changes: { 'unpriced → override': 3 },
  };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.removeItem('accessToken');
  });

  async function open(): Promise<PriceGapRepair> {
    const element = await fixture<PriceGapRepair>(
      html`<price-gap-repair .gapId=${`price:${ALIAS}`}></price-gap-repair>`
    );
    await element.show();
    await element.updateComplete;
    return element;
  }

  const body = (element: PriceGapRepair) =>
    element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  const footer = (element: PriceGapRepair, label: string) =>
    Array.from(element.shadowRoot!.querySelectorAll('sl-button')).find(
      (b) => b.textContent!.trim() === label
    ) as HTMLElement | undefined;

  function type(element: PriceGapRepair, index: number, value: string): void {
    const input = element.shadowRoot!.querySelectorAll('sl-input')[
      index
    ] as HTMLElement & { value: string };
    input.value = value;
    input.dispatchEvent(new Event('sl-input'));
  }

  function route(handlers: Record<string, (init: RequestInit) => Response>) {
    fetchStub.callsFake(async (url: string, init: RequestInit = {}) => {
      const key = `${init.method ?? 'GET'} ${new URL(url, location.href).pathname}`;
      const handler = handlers[key];
      if (!handler) throw new Error('unexpected ' + key);
      return handler(init);
    });
  }

  /** Every non-GET request the dialog made, in order. */
  const writes = () =>
    fetchStub
      .getCalls()
      .map((call) => ({
        method: (call.args[1] as RequestInit | undefined)?.method ?? 'GET',
        path: new URL(String(call.args[0]), location.href).pathname,
        body: (call.args[1] as RequestInit | undefined)?.body,
      }))
      .filter((call) => call.method !== 'GET')
      .filter(
        (call) =>
          !(
            call.path === '/api/v1/cost/reprice/reviewed' &&
            JSON.parse(String(call.body)).dry_run === true
          )
      );

  function happy(extra: Record<string, (init: RequestInit) => Response> = {}) {
    const created: Record<string, unknown>[] = [];
    const reprices: Record<string, unknown>[] = [];
    route({
      'GET /api/v1/console/price-gaps': () => json({ items: [offer] }),
      'POST /api/v1/billing/cost/pricing-overrides': (init) => {
        created.push(JSON.parse(String(init.body)));
        return json({ id: 'override-1' });
      },
      'POST /api/v1/cost/reprice/reviewed': (init) => {
        const sent = JSON.parse(String(init.body));
        reprices.push(sent);
        return json(
          sent.dry_run
            ? preview
            : { ...preview, dry_run: false, rows_updated: 3 }
        );
      },
      ...extra,
    });
    return { created, reprices };
  }

  it('reads its one gap by exact alias, so a gap beyond 500 still opens', async () => {
    happy();
    const element = await open();
    expect(body(element)).to.contain('example-provider');
    const reads = fetchStub
      .getCalls()
      .map((call) => new URL(String(call.args[0]), location.href))
      .filter((url) => url.pathname === '/api/v1/console/price-gaps');
    expect(reads.length).to.be.greaterThan(0);
    // Never the bounded whole list: only this gap's own alias.
    for (const url of reads)
      expect(url.searchParams.getAll('alias')).to.deep.equal([ALIAS]);
  });

  it('reviews locally, saves only on its own confirmation, then applies by token', async () => {
    const { created, reprices } = happy();
    const element = await open();
    expect(body(element)).to.contain('example-provider');
    expect(body(element)).to.contain('2026-11-02 09:30:00 UTC');
    footer(element, 'Review')!.click();
    await waitUntil(() => body(element).includes('Enter a nonnegative'));
    type(element, 0, '-1');
    footer(element, 'Review')!.click();
    await element.updateComplete;
    type(element, 0, '3');
    type(element, 1, '15');
    footer(element, 'Review')!.click();
    await waitUntil(() => footer(element, 'Save historical price'));
    // Review wrote nothing and previewed nothing.
    expect(writes()).to.deep.equal([]);
    expect(reprices).to.have.length(0);
    expect(body(element)).to.contain('for exactly this period');
    expect(body(element)).to.contain('every request of the account');
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => footer(element, 'Apply to past usage'));
    expect(created).to.have.length(1);
    expect(created[0]).to.include({
      model_alias: ALIAS,
      provider_name: 'example-provider',
      ai_model_id: 'model-1',
      input_price_per_1k: 0.003,
      output_price_per_1k: 0.015,
      effective_from: FIRST,
      effective_until: '2026-11-05T09:30:01+00:00',
    });
    expect(reprices[0]).to.include({ dry_run: true, only_unpriced: true });
    expect(body(element)).to.contain('The historical price is saved');
    expect(body(element)).to.contain('Actual charges and budget counters stay');
    expect(body(element)).not.to.contain('UTC UTC');
    footer(element, 'Apply to past usage')!.click();
    await waitUntil(() => body(element).includes('3 estimates updated'));
    expect(reprices[1]).to.include({
      dry_run: false,
      preview_token: 'token-1',
    });
  });

  it('writes nothing when Review, Change price or Cancel is chosen', async () => {
    happy();
    const element = await open();
    type(element, 0, '3');
    footer(element, 'Review')!.click();
    await waitUntil(() => footer(element, 'Change price'));
    footer(element, 'Change price')!.click();
    await waitUntil(() => footer(element, 'Review'));
    footer(element, 'Review')!.click();
    await waitUntil(() => footer(element, 'Save historical price'));
    footer(element, 'Cancel')!.click();
    await waitUntil(() => !element.shadowRoot!.querySelector('sl-dialog'));
    expect(writes()).to.deep.equal([]);
  });

  it('never deletes a saved price and says how to remove it', async () => {
    happy();
    const element = await open();
    type(element, 0, '3');
    footer(element, 'Review')!.click();
    await waitUntil(() => footer(element, 'Save historical price'));
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => footer(element, 'Apply to past usage'));
    expect(footer(element, 'Close')).to.exist;
    expect(body(element)).to.contain('Spend settings > Price overrides');
    footer(element, 'Close')!.click();
    await waitUntil(() => !element.shadowRoot!.querySelector('sl-dialog'));
    expect(writes().map((w) => `${w.method} ${w.path}`)).to.deep.equal([
      'POST /api/v1/billing/cost/pricing-overrides',
    ]);
  });

  it('saves nothing when the gap changed between Review and Save', async () => {
    let reads = 0;
    happy({
      'GET /api/v1/console/price-gaps': () =>
        json({
          items: [
            ++reads < 3
              ? offer
              : {
                  ...offer,
                  historical: {
                    ...offer.historical,
                    end: '2026-11-06T00:00:00+00:00',
                  },
                },
          ],
        }),
    });
    const element = await open();
    type(element, 0, '3');
    footer(element, 'Review')!.click();
    await waitUntil(() => footer(element, 'Save historical price'));
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => body(element).includes('Nothing was saved'));
    expect(writes()).to.deep.equal([]);
  });

  it('keeps the save truthful when its outcome is unknown', async () => {
    happy({
      'POST /api/v1/billing/cost/pricing-overrides': () => {
        throw new TypeError('network');
      },
    });
    const element = await open();
    type(element, 0, '3');
    footer(element, 'Review')!.click();
    await waitUntil(() => footer(element, 'Save historical price'));
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => body(element).includes('not known whether'));
    expect(body(element)).not.to.contain('Nothing changed');
    expect(footer(element, 'Save historical price')).not.to.exist;
    expect(footer(element, 'Apply to past usage')).not.to.exist;
  });

  it('reports a failed apply without removing the saved price', async () => {
    happy({
      'POST /api/v1/cost/reprice/reviewed': (init) =>
        JSON.parse(String(init.body)).dry_run
          ? json(preview)
          : json({ detail: 'failed' }, 500),
    });
    const element = await open();
    type(element, 0, '3');
    footer(element, 'Review')!.click();
    await waitUntil(() => footer(element, 'Save historical price'));
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => footer(element, 'Apply to past usage'));
    footer(element, 'Apply to past usage')!.click();
    await waitUntil(() => body(element).includes('not known whether past'));
    expect(body(element)).to.contain('The historical price is saved');
    expect(writes().some((w) => w.method === 'DELETE')).to.equal(false);
    expect(footer(element, 'Preview again')).to.exist;
  });

  it('asks for a new preview when the preview went stale', async () => {
    happy({
      'POST /api/v1/cost/reprice/reviewed': (init) =>
        JSON.parse(String(init.body)).dry_run
          ? json(preview)
          : json({ detail: 'Review the change again.' }, 409),
    });
    const element = await open();
    type(element, 0, '3');
    footer(element, 'Review')!.click();
    await waitUntil(() => footer(element, 'Save historical price'));
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => footer(element, 'Apply to past usage'));
    footer(element, 'Apply to past usage')!.click();
    await waitUntil(() => body(element).includes('Preview again.'));
    expect(footer(element, 'Preview again')).to.exist;
    expect(footer(element, 'Save historical price')).not.to.exist;
  });

  it('explains why a period cannot be priced', async () => {
    route({
      'GET /api/v1/console/price-gaps': () =>
        json({
          items: [
            {
              ...offer,
              historical: {
                ...offer.historical,
                available: false,
                reason: 'overrides_unavailable',
              },
            },
          ],
        }),
    });
    const element = await open();
    expect(body(element)).to.contain('Custom model prices are not available');
    expect(footer(element, 'Review')).not.to.exist;
    expect(footer(element, 'Close')).to.exist;
  });
  // --- Session hazards: removal, identity, scope, rebind, double click ---

  /** A fake shell session; a new one is a new scope. */
  function session(): ConsoleSession {
    const cache = {
      scope: { effectivePerson: 'person-a' },
      disposed: false,
      dispose() {
        this.disposed = true;
      },
      invalidate: sinon.spy(),
    };
    return {
      enabled: true,
      permissions: null,
      cache,
    } as unknown as ConsoleSession;
  }

  /** A token whose subject is `sub`, as the dialog reads it. */
  const token = (sub: string) =>
    'h.' + btoa(JSON.stringify({ sub })).replace(/=+$/, '') + '.s';

  /** A reply held until the test releases it. */
  function held() {
    let release!: (response: Response | Error) => void;
    const promise = new Promise<Response>((resolve, reject) => {
      release = (r) => (r instanceof Error ? reject(r) : resolve(r));
    });
    return { promise, release };
  }

  /** Open, enter a rate and reach the Save confirmation. */
  async function toConfirm(): Promise<PriceGapRepair> {
    const element = await open();
    type(element, 0, '3');
    footer(element, 'Review')!.click();
    await waitUntil(() => footer(element, 'Save historical price'));
    return element;
  }

  /** Route where the GET after the first two (open, review) is held. */
  function heldRecheck() {
    const gate = held();
    let reads = 0;
    const created: unknown[] = [];
    route({
      'GET /api/v1/console/price-gaps': () => {
        reads += 1;
        return reads <= 2 ? json({ items: [offer] }) : (gate.promise as never);
      },
      'POST /api/v1/billing/cost/pricing-overrides': (init) => {
        created.push(JSON.parse(String(init.body)));
        return json({ id: 'override-1' });
      },
      'POST /api/v1/cost/reprice/reviewed': () => json(preview),
    });
    return { gate, created, reads: () => reads };
  }

  afterEach(() => setConsoleSession(null));

  const hazards: [string, (element: PriceGapRepair) => void | Promise<void>][] =
    [
      ['removed from the page', (element) => element.remove()],
      [
        'the signed-in person changes',
        () => {
          localStorage.setItem('accessToken', token('person-b'));
          window.dispatchEvent(new CustomEvent('auth-change'));
        },
      ],
      ['the account scope changes', () => setConsoleSession(session())],
      [
        'the dialog is bound to another gap',
        async (element) => {
          element.gapId = 'price:other';
          await element.updateComplete;
        },
      ],
    ];
  for (const [name, hazard] of hazards) {
    it(`saves nothing when ${name} while the gap is re-checked`, async () => {
      setConsoleSession(session());
      localStorage.setItem('accessToken', token('person-a'));
      const { gate, created, reads } = heldRecheck();
      const element = await toConfirm();
      footer(element, 'Save historical price')!.click();
      await waitUntil(() => reads() === 3);
      await hazard(element);
      // The same alias answers in the other scope too: still no write.
      gate.release(json({ items: [offer] }));
      await new Promise((r) => setTimeout(r, 20));
      expect(created).to.deep.equal([]);
      expect(writes()).to.deep.equal([]);
      if (element.isConnected) {
        await element.updateComplete;
        expect(element.shadowRoot!.querySelector('sl-dialog')).not.to.exist;
      }
    });
  }

  it('sends one save and one apply however often they are clicked', async () => {
    const saveGate = held();
    const applyGate = held();
    const created: unknown[] = [];
    const applied: unknown[] = [];
    route({
      'GET /api/v1/console/price-gaps': () => json({ items: [offer] }),
      'POST /api/v1/billing/cost/pricing-overrides': (init) => {
        created.push(JSON.parse(String(init.body)));
        return saveGate.promise as never;
      },
      'POST /api/v1/cost/reprice/reviewed': (init) => {
        const sent = JSON.parse(String(init.body));
        if (sent.dry_run) return json(preview);
        applied.push(sent);
        return applyGate.promise as never;
      },
    });
    const element = await toConfirm();
    const save = footer(element, 'Save historical price')!;
    save.click();
    save.click();
    await waitUntil(() => created.length === 1);
    save.click();
    saveGate.release(json({ id: 'override-1' }));
    await waitUntil(() => footer(element, 'Apply to past usage'));
    const apply = footer(element, 'Apply to past usage')!;
    apply.click();
    apply.click();
    await waitUntil(() => applied.length === 1);
    apply.click();
    applyGate.release(json({ ...preview, dry_run: false, rows_updated: 3 }));
    await waitUntil(() => body(element).includes('3 estimates updated'));
    expect(created).to.have.length(1);
    expect(applied).to.have.length(1);
  });

  async function lateSave(reply: Response | Error) {
    setConsoleSession(session());
    localStorage.setItem('accessToken', token('person-a'));
    const gate = held();
    const created: unknown[] = [];
    let previews = 0;
    route({
      'GET /api/v1/console/price-gaps': () => json({ items: [offer] }),
      'POST /api/v1/billing/cost/pricing-overrides': (init) => {
        created.push(JSON.parse(String(init.body)));
        return gate.promise as never;
      },
      'POST /api/v1/cost/reprice/reviewed': () => {
        previews += 1;
        return json(preview);
      },
    });
    const element = await toConfirm();
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => created.length === 1);
    // The notice re-renders the dialog for another gap mid-save.
    element.gapId = 'price:other';
    await element.updateComplete;
    gate.release(reply);
    await new Promise((r) => setTimeout(r, 20));
    return { element, created, previews: () => previews };
  }

  it('never binds a late save into a reopened dialog, and reports it', async () => {
    const { element, created, previews } = await lateSave(
      json({ id: 'override-1' })
    );
    expect(previews()).to.equal(0);
    element.gapId = `price:${ALIAS}`;
    await element.show();
    await element.updateComplete;
    // A fresh session: no saved state, no preview, Review again from rates.
    expect(body(element)).not.to.contain('The historical price is saved');
    expect(footer(element, 'Review')).to.exist;
    expect(footer(element, 'Cancel')).to.exist;
    expect(body(element)).to.contain('was saved after the dialog closed');
    expect(body(element)).to.contain('Spend settings > Price overrides');
    expect(previews()).to.equal(0);
    expect(created).to.have.length(1);
    expect(writes().filter((w) => w.method === 'DELETE')).to.deep.equal([]);
  });

  it('reports a late unknown save outcome without claiming either way', async () => {
    const { element } = await lateSave(new TypeError('network'));
    element.gapId = `price:${ALIAS}`;
    await element.show();
    await element.updateComplete;
    expect(body(element)).to.contain('not known whether the historical price');
    expect(body(element)).not.to.contain('Nothing was saved');
  });

  it('never reports a late save to another person or account', async () => {
    const { element } = await lateSave(json({ id: 'override-1' }));
    // Same alias, another account: the earlier outcome is not theirs.
    localStorage.setItem('accessToken', token('person-b'));
    setConsoleSession(session());
    element.gapId = `price:${ALIAS}`;
    await element.show();
    await element.updateComplete;
    expect(body(element)).not.to.contain('after the dialog closed');
    expect(body(element)).not.to.contain('not known whether');
  });

  it('keeps a saved rate and the unknown apply outcome after a late failure', async () => {
    setConsoleSession(session());
    localStorage.setItem('accessToken', token('person-a'));
    const applyGate = held();
    route({
      'GET /api/v1/console/price-gaps': () => json({ items: [offer] }),
      'POST /api/v1/billing/cost/pricing-overrides': () =>
        json({ id: 'override-1' }),
      'POST /api/v1/cost/reprice/reviewed': (init) =>
        JSON.parse(String(init.body)).dry_run
          ? json(preview)
          : (applyGate.promise as never),
    });
    const element = await toConfirm();
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => footer(element, 'Apply to past usage'));
    footer(element, 'Apply to past usage')!.click();
    await new Promise((r) => setTimeout(r, 0));
    element.gapId = 'price:other';
    await element.updateComplete;
    applyGate.release(new TypeError('network'));
    await new Promise((r) => setTimeout(r, 20));
    element.gapId = `price:${ALIAS}`;
    await element.show();
    await element.updateComplete;
    expect(body(element)).to.contain(
      'not known whether past estimates changed'
    );
    expect(body(element)).not.to.contain('Applied.');
  });
  it('keeps a late save on its own gap when the dialog reopens on another', async () => {
    setConsoleSession(session());
    localStorage.setItem('accessToken', token('person-a'));
    const other = {
      ...offer,
      id: 'price:example/other-model',
      model_alias: 'example/other-model',
      historical: { ...offer.historical, model_alias: 'example/other-model' },
    };
    const gate = held();
    const created: Record<string, unknown>[] = [];
    route({
      'GET /api/v1/console/price-gaps': () => json({ items: [offer, other] }),
      'POST /api/v1/billing/cost/pricing-overrides': (init) => {
        created.push(JSON.parse(String(init.body)));
        return gate.promise as never;
      },
      'POST /api/v1/cost/reprice/reviewed': () => json(preview),
    });
    const element = await toConfirm();
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => created.length === 1);
    // Rebound and reopened on gap B before A's reply arrives.
    element.gapId = other.id;
    await element.updateComplete;
    await element.show();
    await element.updateComplete;
    expect(body(element)).to.contain('example/other-model');
    gate.release(json({ id: 'override-a' }));
    await new Promise((r) => setTimeout(r, 20));
    await element.updateComplete;
    // B's open session is untouched: no saved state, no notice, no preview.
    expect(body(element)).not.to.contain('The historical price is saved');
    expect(body(element)).not.to.contain('after the dialog closed');
    expect(footer(element, 'Review')).to.exist;
    // Reopening B does not inherit A's outcome either.
    await element.show();
    await element.updateComplete;
    expect(body(element)).not.to.contain('after the dialog closed');
    expect(created).to.have.length(1);
    expect(created[0]).to.include({ model_alias: ALIAS });
  });

  it('reports a late save again when its own gap reopens after another', async () => {
    setConsoleSession(session());
    localStorage.setItem('accessToken', token('person-a'));
    const other = { ...offer, id: 'price:example/other-model' };
    const gate = held();
    let posts = 0;
    route({
      'GET /api/v1/console/price-gaps': () => json({ items: [offer, other] }),
      'POST /api/v1/billing/cost/pricing-overrides': () => {
        posts += 1;
        return gate.promise as never;
      },
      'POST /api/v1/cost/reprice/reviewed': () => json(preview),
    });
    const element = await toConfirm();
    footer(element, 'Save historical price')!.click();
    await waitUntil(() => posts === 1);
    element.gapId = other.id;
    await element.updateComplete;
    await element.show();
    gate.release(json({ id: 'override-a' }));
    await new Promise((r) => setTimeout(r, 20));
    element.gapId = `price:${ALIAS}`;
    await element.updateComplete;
    await element.show();
    await element.updateComplete;
    expect(body(element)).to.contain('was saved after the dialog closed');
  });

  describe('focus', () => {
    /** The deepest focused element, through shadow roots. */
    function deepActive(): Element | null {
      let active = document.activeElement;
      while (active?.shadowRoot?.activeElement)
        active = active.shadowRoot.activeElement;
      return active;
    }

    const panel = (element: PriceGapRepair) =>
      element
        .shadowRoot!.querySelector('sl-dialog')
        ?.shadowRoot?.querySelector('[part~="panel"]') ?? null;

    async function mountWithTrigger(): Promise<{
      element: PriceGapRepair;
      trigger: HTMLButtonElement;
    }> {
      const host = await fixture<HTMLDivElement>(
        html`<div>
          <button type="button">Price past requests</button>
          <price-gap-repair .gapId=${`price:${ALIAS}`}></price-gap-repair>
        </div>`
      );
      const trigger = host.querySelector('button')!;
      trigger.focus();
      return { element: host.querySelector('price-gap-repair')!, trigger };
    }

    /** Hold the gap read until the test answers it. */
    function heldGap(): (reply: Response) => void {
      let answer: (reply: Response) => void = () => {};
      route({
        'GET /api/v1/console/price-gaps': () =>
          new Promise<Response>((resolve) => (answer = resolve)) as never,
      });
      return (reply) => answer(reply);
    }

    it('takes focus into the dialog while the gap still loads', async () => {
      const answer = heldGap();
      const { element, trigger } = await mountWithTrigger();
      void element.show();
      await waitUntil(() => deepActive() === panel(element));
      expect(deepActive()).to.not.equal(trigger);
      expect(panel(element)!.getAttribute('aria-modal')).to.equal('true');
      answer(json({ items: [offer] }));
      // The rates arrive while focus still sits on the dialog: the first rate.
      const rate = () =>
        (deepActive()?.getRootNode() as ShadowRoot | null)?.host ?? null;
      await waitUntil(() => rate()?.localName === 'sl-input');
      expect(rate()!.getAttribute('data-field')).to.equal('input');
      expect(writes()).to.be.empty;
    });

    it('leaves a control the person moved to when the rates arrive', async () => {
      const answer = heldGap();
      const { element } = await mountWithTrigger();
      void element.show();
      await waitUntil(() => deepActive() === panel(element));
      const cancel = footer(element, 'Cancel')!;
      cancel.focus();
      const moved = deepActive();
      answer(json({ items: [offer] }));
      await waitUntil(() => body(element).includes('example-provider'));
      await element.updateComplete;
      expect(deepActive()).to.equal(moved);
    });

    it('keeps focus in the dialog on a late refusal, then returns it on Escape', async () => {
      const answer = heldGap();
      const { element, trigger } = await mountWithTrigger();
      void element.show();
      await waitUntil(() => deepActive() === panel(element));
      answer(json({ detail: 'no' }, 403));
      await waitUntil(() => body(element).includes('Could not load'));
      await element.updateComplete;
      expect(deepActive()).to.equal(panel(element));
      await sendKeys({ press: 'Escape' });
      await waitUntil(() => document.activeElement === trigger);
      expect(writes()).to.be.empty;
    });

    it('returns focus to the trigger after Cancel, also after a Retry', async () => {
      const answer = heldGap();
      const { element, trigger } = await mountWithTrigger();
      void element.show();
      await waitUntil(() => deepActive() === panel(element));
      answer(json({ detail: 'down' }, 503));
      await waitUntil(() => Boolean(footer(element, 'Retry')));
      footer(element, 'Retry')!.focus();
      happy();
      footer(element, 'Retry')!.click();
      await waitUntil(() => body(element).includes('example-provider'));
      footer(element, 'Cancel')!.click();
      await waitUntil(() => document.activeElement === trigger);
      expect(writes()).to.be.empty;
    });
  });
});
