import { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession, setConsoleSession } from '../console-session';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import type { InboxRow } from '../console-inbox-item';
import './inbox-notice';
import type { InboxNotice, NoticeDismissDetail } from './inbox-notice';
import type { InboxPriceForm } from './inbox-price-form';
import { dismissBody } from '../utils/inbox-wording';

const FIRST = '2026-12-01T09:00:00+00:00';
const LAST = '2026-12-03T09:00:00+00:00';

function row(
  evidence: Record<string, unknown>,
  extra: Partial<InboxRow> = {}
): InboxRow {
  return {
    id: 'notice:1',
    kind: 'failures',
    priority: 4,
    deadline: null,
    requested_at: FIRST,
    decided_at: null,
    revision: '1',
    eligible: true,
    title: 'Example notice',
    detail: 'Example detail',
    evidence,
    case_id: null,
    fingerprint: 'fp-1',
    state: 'waiting',
    ...extra,
  };
}

const free = (evidence: Record<string, unknown> = {}): InboxRow =>
  row(
    {
      source: 'zero_price',
      model: 'example-free',
      requests: 12,
      providers: ['example-provider'],
      ai_model_id: 'model-1',
      first_at: FIRST,
      newest_at: LAST,
      can_accept: true,
      can_set_price: true,
      ...evidence,
    },
    {
      id: 'pricing:zero-priced:example-free',
      kind: 'limits',
      fingerprint: 'zero:example-free',
    }
  );

const failing = (failures: Record<string, unknown>[]): InboxRow =>
  row({
    source: 'model',
    model: 'example-large',
    ai_model_id: 'model-1',
    count: failures.reduce((sum, f) => sum + Number(f.count ?? 1), 0),
    newest_at: LAST,
    failures,
  });

const ALL = [
  'manage_agents',
  'manage_budgets',
  'edit_ai_models',
  'edit_flows',
  'view_cost',
];

async function mount(
  item: InboxRow,
  permissions: string[] | null = ALL,
  compact = false
): Promise<InboxNotice> {
  const element = await fixture<InboxNotice>(
    html`<inbox-notice
      ?compact=${compact}
      .row=${item}
      .permissions=${permissions}
    ></inbox-notice>`
  );
  await element.updateComplete;
  return element;
}

const text = (element: HTMLElement) =>
  element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

const button = (element: HTMLElement, label: string) =>
  [...element.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')].find(
    (item) => item.textContent!.trim() === label
  );

const json = (body: unknown, status = 200) =>
  new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

function heard(element: HTMLElement): NoticeDismissDetail[] {
  const details: NoticeDismissDetail[] = [];
  element.addEventListener('inbox-notice-dismiss', (event) =>
    details.push((event as CustomEvent<NoticeDismissDetail>).detail)
  );
  return details;
}

describe('inbox-notice: fixes in place', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
    document.querySelectorAll('sl-dialog').forEach((dialog) => dialog.remove());
  });

  const calls = (method: string, path: string) =>
    fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]).includes(path) &&
          (call.args[1]?.method ?? 'GET') === method
      );

  it('answers a free model with one press, for that model only', async () => {
    const element = await mount(free());
    expect(text(element)).to.contain(
      '12 requests to example-free in the last 7 days were recorded at $0. Is example-free free for you?'
    );
    const details = heard(element);
    button(element, 'Yes, it is free')!.click();
    expect(details).to.have.length(1);
    expect(details[0].text).to.contain('example-free is free');
    expect(dismissBody(details[0].row, details[0].reason)).to.deep.equal({
      fingerprint: 'zero:example-free',
      reason: 'expected',
    });
    // The counting rules are there, but not in the way.
    const counted = element.shadowRoot!.querySelector('details')!;
    expect(counted.open).to.equal(false);
    expect(text(element)).not.to.contain('499');
  });

  it('offers only the answers this person may give', async () => {
    const reader = await mount(
      free({ can_accept: false, can_set_price: false })
    );
    expect(!!button(reader, 'Yes, it is free')).to.equal(false);
    expect(!!button(reader, 'No, set a price')).to.equal(false);
    expect(text(reader)).to.contain('An admin with model and budget access');
    const home = await mount(free(), ALL, true);
    expect(!!button(home, 'Yes, it is free')).to.equal(true);
    expect(!!button(home, 'No, set a price')).to.equal(true);
  });

  async function price(element: InboxNotice): Promise<InboxPriceForm> {
    button(element, 'No, set a price')!.click();
    await waitUntil(
      () => !!element.shadowRoot!.querySelector('inbox-price-form')
    );
    const form = element.shadowRoot!.querySelector('inbox-price-form')!;
    await form.updateComplete;
    return form;
  }

  function type(form: InboxPriceForm, field: string, value: string): void {
    const input = form.shadowRoot!.querySelector<HTMLInputElement>(
      `[data-field="${field}"]`
    )!;
    input.value = value;
    input.dispatchEvent(new CustomEvent('sl-input'));
  }

  it('saves the price for that model and can take it back', async () => {
    fetchStub.callsFake(async (url: string, init?: RequestInit) => {
      if (init?.method === 'POST') return json({ id: 'override-1' }, 201);
      if (init?.method === 'DELETE') return json(null, 204);
      return json([]);
    });
    const cache = new ConsoleReadCache({
      scope: 'one',
      account: 'a',
      person: 'p',
      effectivePerson: 'p',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      cache,
      permissions: currentConsoleSession()?.permissions,
    });
    const totals = { resource: 'spend.series' };
    await cache.read(totals, async () => 1).refresh;
    expect(cache.peek(totals)?.value).to.equal(1);
    const element = await mount(free());
    const details = heard(element);
    const form = await price(element);
    button(form, 'Save price')!.click();
    await form.updateComplete;
    expect(text(form)).to.contain(
      'Enter an input, output or per request price'
    );
    type(form, 'input', '0');
    button(form, 'Save price')!.click();
    await form.updateComplete;
    expect(text(form)).to.contain('This is still $0');
    expect(calls('POST', 'pricing-overrides')).to.have.length(0);
    type(form, 'input', '2');
    type(form, 'output', '8');
    button(form, 'Save price')!.click();
    await waitUntil(() => text(form).includes('The price is saved'));
    // Spend and Home may not paint totals from before the price.
    expect(cache.peek(totals)).to.equal(undefined);
    const [saved] = calls('POST', 'pricing-overrides');
    const body = JSON.parse(saved.args[1].body);
    expect(body).to.include({
      ai_model_id: 'model-1',
      provider_name: 'example-provider',
      model_alias: 'example-free',
      input_price_per_1k: 0.002,
      output_price_per_1k: 0.008,
      effective_from: FIRST,
    });
    button(form, 'Leave past usage')!.click();
    await waitUntil(() => details.length === 1);
    expect(details[0].reason).to.equal('fixed');
    expect(dismissBody(details[0].row, 'fixed').fingerprint).to.equal(
      `last:${LAST}`
    );
    await details[0].undo!();
    expect(calls('DELETE', 'pricing-overrides/override-1')).to.have.length(1);
    setConsoleSession(null);
  });

  it('corrects a saved $0 instead of adding a price that would lose to it', async () => {
    fetchStub.callsFake(async (_url: string, init?: RequestInit) =>
      init?.method === 'PUT'
        ? json({ id: 'zero' })
        : json([
            {
              id: 'zero',
              ai_model_id: 'model-1',
              provider_name: 'example-provider',
              model_alias: 'example-free',
              input_price_per_1k: 0,
              output_price_per_1k: 0,
              cache_read_input_price_per_1k: null,
              request_price: null,
              effective_from: '2026-12-02T00:00:00Z',
              effective_until: null,
              is_active: true,
            },
          ])
    );
    const element = await mount(free());
    const details = heard(element);
    const form = await price(element);
    type(form, 'input', '2');
    button(form, 'Save price')!.click();
    await waitUntil(() => text(form).includes('The price is saved'));
    expect(calls('POST', 'pricing-overrides')).to.have.length(0);
    expect(
      JSON.parse(calls('PUT', 'pricing-overrides/zero')[0].args[1].body)
    ).to.include({ input_price_per_1k: 0.002, effective_from: FIRST });
    button(form, 'Leave past usage')!.click();
    await waitUntil(() => details.length === 1);
    await details[0].undo!();
    expect(
      JSON.parse(calls('PUT', 'pricing-overrides/zero')[1].args[1].body)
    ).to.include({
      input_price_per_1k: 0,
      effective_from: '2026-12-02T00:00:00Z',
    });
  });

  it('keeps the form and what was typed when the save is refused', async () => {
    fetchStub.callsFake(async (_url: string, init?: RequestInit) =>
      init?.method === 'POST'
        ? json({ detail: 'Not on this plan.' }, 402)
        : json([])
    );
    const element = await mount(free());
    const form = await price(element);
    type(form, 'input', '2');
    button(form, 'Save price')!.click();
    await waitUntil(() => text(form).includes('Not saved.'));
    expect(
      form.shadowRoot!.querySelector<HTMLInputElement>('[data-field="input"]')!
        .value
    ).to.equal('2');
    button(form, 'Cancel')!.click();
    await waitUntil(
      () => !element.shadowRoot!.querySelector('inbox-price-form')
    );
  });

  it('says who called, how often, when and what the status means', async () => {
    const element = await mount(
      failing([
        {
          at: LAST,
          first_at: FIRST,
          count: 5,
          status_code: 403,
          error_class: null,
          provider: 'example-provider',
          cause: 'refused',
          sampled: 5,
          callers: [{ type: 'agent', id: 'a1', name: 'Build agent', count: 5 }],
        },
      ])
    );
    const words = text(element);
    expect(words).to.contain('5 requests to example-large failed');
    expect(words).to.contain('from Build agent');
    expect(words).to.contain(
      'The provider refused these. No reason was recorded.'
    );
    expect(words).to.contain('403, access was refused · 5 times');
    expect(words).to.contain('first');
    expect(words).not.to.contain('No error class recorded');
    // Nothing to fix without evidence: no button pretends otherwise.
    expect(!!element.shadowRoot!.querySelector('[data-fix]')).to.equal(false);
  });

  const notAllowed = () =>
    failing([
      {
        at: LAST,
        first_at: FIRST,
        count: 2,
        status_code: 403,
        cause: 'model_not_allowed',
        sampled: 2,
        callers: [{ type: 'agent', id: 'a1', name: 'Build agent', count: 2 }],
      },
    ]);

  async function confirm(label: string): Promise<void> {
    let press: HTMLElement | undefined;
    await waitUntil(() => {
      const dialog = document.querySelector('confirm-dialog');
      const root = dialog?.shadowRoot ?? document;
      press = [...root.querySelectorAll<HTMLElement>('sl-button')].find(
        (item) => item.textContent!.trim() === label
      );
      return !!press;
    });
    press!.click();
  }

  it('allows the model for the caller that was refused, with Undo', async () => {
    let allowed = ['example-small'];
    fetchStub.callsFake(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'PUT')
        allowed = JSON.parse(String(init.body)).allowed_models;
      return json({
        subject_type: 'managed_agents',
        subject_id: 'a1',
        config: { allowed_models: allowed, model_budgets: {}, tool_rules: {} },
      });
    });
    const element = await mount(notAllowed());
    expect(text(element)).to.contain(
      'example-large is not on the list of models Build agent may use'
    );
    const details = heard(element);
    button(element, 'Allow model')!.click();
    await confirm('Allow model');
    await waitUntil(() => details.length === 1);
    expect(allowed).to.deep.equal(['example-small', 'example-large']);
    expect(details[0]).to.include({ reason: 'fixed' });
    expect(details[0].text).to.contain('Build agent may now use example-large');
    await details[0].undo!();
    expect(allowed).to.deep.equal(['example-small']);
  });

  it('offers no fix to a person who may not make it', async () => {
    const element = await mount(notAllowed(), ['view_cost']);
    expect(!!element.shadowRoot!.querySelector('[data-fix]')).to.equal(false);
  });

  it('opens limits, key and repair here for their causes', async () => {
    const budget = await mount(
      failing([{ at: LAST, count: 1, status_code: 429, cause: 'budget' }])
    );
    expect(!!button(budget, 'Raise limit')).to.equal(true);
    const key = await mount(
      failing([{ at: LAST, count: 1, status_code: 401, cause: 'credential' }])
    );
    expect(!!button(key, 'Replace key')).to.equal(true);
    const down = await mount(
      failing([
        { at: LAST, count: 1, status_code: 503, cause: 'provider_down' },
      ])
    );
    expect(text(down)).to.contain('Callers can retry later');
    expect(!!down.shadowRoot!.querySelector('[data-fix]')).to.equal(false);
    // A subscription has no key to replace, and the provider was not down.
    const signIn = await mount(
      failing([{ at: LAST, count: 1, status_code: 401, cause: 'sign_in' }])
    );
    expect(text(signIn)).to.contain('Sign in again where the agent runs');
    expect(!!button(signIn, 'Replace key')).to.equal(false);
    const renewing = await mount(
      failing([
        { at: LAST, count: 1, status_code: 503, cause: 'sign_in_renewing' },
      ])
    );
    expect(text(renewing)).to.contain('503, the sign-in was being renewed');
    expect(text(renewing)).to.not.contain('not available');
    const evidence = {
      flow_id: 'f1',
      flow: 'Review flow',
      count: 3,
      newest_at: LAST,
      execution_id: 'run-1',
      can_edit_limits: true,
    };
    const limit = (key: string, setting: string | null, allowed?: number) => ({
      key,
      label: key,
      setting,
      allowed: allowed ?? null,
      instance_default: false,
    });
    const stop = (key: string, setting: string | null, allowed?: number) =>
      mount(
        row({ ...evidence, cause: key, limit: limit(key, setting, allowed) })
      );
    const undated = await mount(row({ ...evidence, newest_at: undefined }));
    expect(text(undated)).not.to.contain('last Unknown');
    const turns = await stop('limit_turns', 'max_iterations', 40);
    expect(text(turns)).to.contain('reached its turn limit 3 times');
    expect(text(turns)).to.not.contain('spending');
    expect(
      turns.shadowRoot!.querySelector('a[href*="setting=max_iterations"]')
    ).to.not.equal(null);
    button(turns, 'Raise limit')!.click();
    await waitUntil(() => turns.shadowRoot!.querySelector('run-repair'));
    expect(!!turns.shadowRoot!.querySelector('budget-limits-dialog')).to.equal(
      false
    );
    const stopped = await stop('limit_budget', null);
    expect(text(stopped)).to.contain('was stopped by a budget 3 times');
    button(stopped, 'Raise limit')!.click();
    await waitUntil(() =>
      stopped.shadowRoot!.querySelector('budget-limits-dialog')
    );
    const provider = await stop('provider_rate_limit', null);
    expect(text(provider)).to.contain('The provider sets this limit');
    expect(!!button(provider, 'Raise limit')).to.equal(false);
    const unknown = await stop('limit_unknown', null);
    expect(text(unknown)).to.contain('The run did not record which one');
    expect(!!button(unknown, 'Raise limit')).to.equal(false);
    const repeated = await mount(row({ ...evidence, cause: 'timeout' }));
    expect(!!button(repeated, 'Repair flow')).to.equal(true);
    const viewer = await mount(row({ ...evidence, cause: 'timeout' }), []);
    expect(!!button(viewer, 'Repair flow')).to.equal(false);
  });

  it('keeps the same sentence and button on Home', async () => {
    const inbox = await mount(notAllowed());
    const home = await mount(notAllowed(), ALL, true);
    const said = (element: InboxNotice, selector: string) =>
      element
        .shadowRoot!.querySelector(selector)!
        .textContent!.replace(/\s+/g, ' ')
        .trim();
    expect(said(home, 'p.short')).to.equal(said(inbox, 'p'));
    expect(!!button(home, 'Allow model')).to.equal(true);
    expect(!!home.shadowRoot!.querySelector('dl')).to.equal(false);
  });
});

describe('inbox dismissals', () => {
  it('records what each choice says', () => {
    const notice = row({ source: 'policy' });
    expect(dismissBody(notice, 'expected')).to.deep.equal({
      fingerprint: '*',
      reason: 'expected',
    });
    expect(dismissBody(notice, 'snoozed')).to.deep.equal({
      fingerprint: '*',
      reason: 'snoozed',
      snooze_days: 7,
    });
    expect(dismissBody(notice, 'fixed').fingerprint).to.equal('fp-1');
    // A budget never stays silent past its own period.
    const budget = row({ policy_id: 'p1' }, { kind: 'limits' });
    expect(dismissBody(budget, 'expected').fingerprint).to.equal('fp-1');
  });
});
