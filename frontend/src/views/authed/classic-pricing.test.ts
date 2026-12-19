import { expect } from '@open-wc/testing';
import { render } from 'lit';
import sinon from 'sinon';
import type { AttentionDismissal } from '../../api';
import { ClassicPrices } from '../../controllers/classic-prices';
import {
  PriceGapError,
  type PriceGap,
  type PriceGapPage,
} from '../../price-gap-api';
import type { AccountGatewayUsageSummaryResponse } from '../../types';
import { AttentionView } from './attention-view';
import { DashboardView } from './dashboard-control-plane-view';

function summary(
  id: string | null = 'model-1'
): AccountGatewayUsageSummaryResponse {
  return {
    period_start: '2026-01-01T00:00:00Z',
    period_end: '2026-01-31T00:00:00Z',
    total_requests: 4,
    unpriced_requests: 3,
    estimated_cost: 0.25,
    price_catalog: { model_count: 10, fetched_at: new Date().toISOString() },
    usage_by_model: [
      {
        model_alias: 'example/model',
        provider_name: 'example',
        ai_model_id: id,
        request_count: 4,
        unpriced_request_count: 3,
        zero_priced_request_count: 0,
        last_request_at: '2026-01-30T00:00:00Z',
        token_usage: { total_tokens: 120 },
        estimated_cost: 0.25,
      },
    ],
  } as AccountGatewayUsageSummaryResponse;
}

// Render just the pricing evidence. Never mount the live dashboard or feed.
function evidence(view: AttentionView): HTMLElement {
  const box = document.createElement('div');
  const item = view['items'].find((row) => row.id === 'pricing:catalog');
  if (item) render(view['renderPricingEvidence'](item), box);
  return box;
}

describe('Classic price advice', () => {
  it('never offers an editor from historical usage alone', () => {
    const view = new AttentionView();
    view['permissionsReady'] = true;
    view['permissions'] = ['view_cost'];
    for (const id of ['model-1', null]) {
      view['usageSummary'] = summary(id);
      const box = evidence(view);
      expect(box.textContent).to.contain('Open pricing');
      expect(box.textContent).not.to.contain('Set price');
      expect(box.querySelector('[href*="pricing=edit"]')).to.equal(null);
    }
  });
});

const alias = 'example/model';
function notice(patch: Partial<PriceGap> = {}): PriceGap {
  return {
    id: 'price:' + alias,
    model_alias: alias,
    providers: ['example'],
    requests: 3,
    first_at: '2026-01-03T00:00:00Z',
    last_at: '2026-01-29T00:00:00Z',
    cause: 'unavailable',
    editor: { available: false, ai_model_id: null },
    ai_model_id: null,
    model_name: null,
    current_alias: null,
    fingerprint: 'revision',
    dismissed: false,
    ...patch,
  } as PriceGap;
}

function page(...items: PriceGap[]): PriceGapPage {
  return { items, total: items.length, complete: true };
}

function fragment(template: unknown): HTMLElement {
  const box = document.createElement('div');
  render(template, box);
  return box;
}

function fixture(view: AttentionView | DashboardView = new AttentionView()) {
  const reader = { key: 'one', cost: true, edit: false };
  const read = sinon.stub().resolves(page(notice()));
  const dismiss = sinon.stub().resolves();
  const restore = sinon.stub().resolves();
  const changed = sinon.spy();
  const revoked = sinon.spy();
  const prices = new ClassicPrices(
    () => {
      if (view instanceof DashboardView) view['attentionMemo'] = null;
    },
    revoked,
    {
      viewer: () => ({ ...reader }),
      readPriceGaps: read,
      dismissPriceGap: dismiss,
      restorePriceGap: restore,
      changed,
    }
  );
  Object.assign(view, { prices });
  const usage = summary();
  if (view instanceof AttentionView) {
    view['permissionsReady'] = true;
    view['permissions'] = ['view_cost'];
    view['dismissalsSupported'] = true;
    view['usageSummary'] = usage;
  } else view['attentionInputs'] = { usageSummary: usage };
  const load = (): Promise<void> => prices.load(usage);
  const change = (): Promise<void> => prices['change'](prices.gaps.get(alias)!);
  const recovery = (): HTMLElement => fragment(prices.recovery());
  return {
    prices,
    revoked,
    reader,
    usage,
    load,
    change,
    read,
    dismiss,
    restore,
    changed,
    recovery,
  };
}

describe('Classic price advice projections', () => {
  it('distinguishes an unavailable historical record and an absent ID for a cost reader', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    await f.load();
    expect(f.read.calledOnce).to.equal(true);
    expect(f.read.firstCall.args[0]).to.include({ includeDismissed: true });
    expect(f.read.firstCall.args[0].aliases).to.eql([alias]);
    const box = evidence(view);
    expect(box.textContent).to.contain('unavailable to you');
    expect(box.textContent?.replace(/\s+/g, ' ')).to.contain('3 unpriced');
    expect(box.textContent).to.contain('Dismiss for me');
    expect(box.textContent).not.to.contain('Set price');
    expect(box.querySelector('.requests-cell[title="4"]')).to.exist;
    expect(
      fragment(view['renderDismiss'](view['items'][0])).textContent
    ).not.to.contain('Dismiss');
    f.usage.usage_by_model[0].ai_model_id = null;
    f.read.resolves(page(notice({ cause: 'id_absent' })));
    await f.load();
    expect(evidence(view).textContent).to.contain('no model ID');
    expect(evidence(view).textContent).not.to.contain('Set price');
  });

  it('requires an attributed editor and local permission, independent of account management', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    const editable = notice({
      cause: 'unknown_price',
      ai_model_id: 'model-1',
      editor: { available: true, ai_model_id: 'model-1' },
    });
    f.read.resolves(page(editable));
    await f.load();
    expect(evidence(view).textContent).not.to.contain('Set price');
    f.reader.edit = true;
    await f.load();
    expect(
      evidence(view)
        .querySelector('a[href="/console/ai-models/model-1?pricing=edit"]')
        ?.textContent?.trim()
    ).to.equal('Set price');
    view['permissions'] = ['view_cost', 'manage_agents'];
    expect(
      fragment(view['renderDismiss'](view['items'][0])).textContent
    ).to.contain('Dismiss for account');
    expect(evidence(view).textContent).to.contain('Dismiss for me');
    f.usage.usage_by_model[0].ai_model_id = null;
    await f.load();
    expect(evidence(view).textContent).not.to.contain('Set price');
  });

  it('projects a personal receipt, Undo and a separately read Restore without changing any usage', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    const original = structuredClone(f.usage);
    await f.load();
    await f.change();
    expect(
      f.dismiss.calledOnceWithExactly({
        id: 'price:' + alias,
        fingerprint: 'revision',
        last_at: notice().last_at,
      })
    ).to.equal(true);
    expect(view['items']).to.be.empty;
    expect(f.recovery().textContent).to.contain('Undo');
    await f.change();
    expect(f.restore.calledOnceWithExactly('price:' + alias)).to.equal(true);
    expect(evidence(view).textContent).to.contain('Dismiss for me');
    const later = new AttentionView();
    const other = fixture(later);
    other.read.resolves(page(notice({ dismissed: true })));
    await other.load();
    expect(later['items']).to.be.empty;
    expect(other.recovery().textContent).to.contain('Dismissed for you');
    expect(other.recovery().textContent).to.contain('Restore');
    expect(other.recovery().textContent).not.to.contain('Undo');
    await other.change();
    expect(other.restore.calledOnceWithExactly('price:' + alias)).to.equal(
      true
    );
    expect(other.dismiss.called).to.equal(false);
    expect(f.usage).to.eql(original);
    expect(other.usage.estimated_cost).to.equal(0.25);
  });

  it('keeps the Overview strip and personal recovery in step with Alerts', async () => {
    const view = new DashboardView();
    const f = fixture(view);
    const strip = (): string =>
      fragment(view['renderAttentionStrip']()).textContent!;
    await f.load();
    expect(strip()).to.contain('Dismiss for me');
    await f.change();
    expect(strip()).to.contain('Undo');
    expect(strip()).not.to.contain('need attention');
    await f.change();
    expect(strip()).to.contain('Dismiss for me');
    expect(f.changed.callCount).to.equal(2);
  });

  it('leaves aggregate evidence when a read is refused, incomplete, stale or unsupported', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    const hidden = notice({ dismissed: true });
    for (const result of [
      page(),
      { ...page(hidden), complete: false },
      page(hidden, hidden),
      page({ ...hidden, requests: 1 }),
      page({ ...hidden, last_at: '2025-12-01' }),
      page({ ...hidden, providers: ['other'] }),
      page({ ...hidden, fingerprint: '' }),
    ]) {
      f.read.resolves(result);
      await f.load();
      expect(view['items'][0].evidence?.unpricedRequests).to.equal(3);
      expect(f.prices.gaps.size).to.equal(0);
      expect(evidence(view).textContent).not.to.contain('Dismiss for me');
    }
    for (const status of [403, 404]) {
      f.read.rejects(new PriceGapError('Unavailable', status));
      await f.load();
      expect(view['items'][0].evidence?.unpricedRequests).to.equal(3);
      expect(evidence(view).textContent).not.to.contain('Set price');
    }
    f.usage.usage_by_model = [];
    await f.load();
    expect(view['items'][0].detail).to.contain('3 requests unpriced');
  });

  it('does not claim success after a refusal or a change of viewer', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    await f.load();
    f.dismiss.rejects(new PriceGapError('Changed', 409));
    await f.change();
    expect(f.recovery().textContent).to.contain('changed');
    expect(f.recovery().textContent).not.to.contain('Undo');
    expect(view['items'][0].evidence?.unpricedRequests).to.equal(3);
    await f.load();
    f.dismiss.callsFake(async () => {
      f.reader.key = 'two';
    });
    await f.change();
    expect(f.changed.called).to.equal(false);
    expect(f.revoked.calledOnce).to.equal(true);
    expect(f.prices.gaps.size).to.equal(0);
    expect(f.recovery().textContent).not.to.contain('Undo');
    f.read.callsFake(async () => {
      f.reader.key = 'three';
      return page(notice({ dismissed: true }));
    });
    await f.load();
    expect(f.prices.gaps.size).to.equal(0);
    f.reader.cost = false;
    f.read.resetHistory();
    await f.load();
    expect(f.read.called).to.equal(false);
    expect(f.prices.denied).to.equal(true);
  });

  it('preserves aggregate totals and the shared fingerprint when only one alias is dismissed', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    const other = 'example/another';
    f.usage.usage_by_model.push({
      ...f.usage.usage_by_model[0],
      model_alias: other,
    });
    f.usage.total_requests = 8;
    f.usage.unpriced_requests = 6;
    delete f.usage.price_catalog;
    const before = view['items'][0].fingerprint;
    f.read.resolves(
      page(
        notice({ dismissed: true }),
        notice({ id: 'price:' + other, model_alias: other })
      )
    );
    await f.load();
    const item = view['items'][0];
    expect(item.fingerprint).to.equal(before);
    expect(item.evidence?.unpricedModels?.map((row) => row.alias)).to.eql([
      other,
    ]);
    expect(item.evidence?.unpricedRequests).to.equal(6);
    expect(item.title).not.to.contain('No price catalog');
    f.usage.price_catalog = {
      model_count: 5,
      fetched_at: '2025-10-01T00:00:00Z',
    };
    expect(view['items'][0].detail).to.contain('catalog last updated');
  });

  it('explains the single check when long aliases no longer fit and keeps their usage', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    const long = '界'.repeat(250);
    const hidden = long + '1';
    const another = long + '2';
    const row = f.usage.usage_by_model[0];
    const byName = (name: string, dismissed: boolean): PriceGap =>
      notice({ model_alias: name, id: 'price:' + name, dismissed });
    f.usage.usage_by_model = [{ ...row, model_alias: hidden }];
    f.read.resolves(page(byName(hidden, true)));
    await f.load();
    expect(view['items']).to.be.empty;
    expect(f.recovery().textContent).to.contain(hidden);

    f.usage.usage_by_model = [
      row,
      { ...row, model_alias: another },
      { ...row, model_alias: hidden },
    ];
    f.usage.total_requests = 12;
    f.usage.unpriced_requests = 9;
    f.read.resetHistory();
    f.read.resolves(page(notice(), byName(another, true)));
    await f.load();
    expect(f.read.calledOnce).to.be.true;
    expect(f.read.firstCall.args[0].aliases).to.eql([alias, another]);
    const item = view['items'][0];
    expect(item.evidence?.unpricedRequests).to.equal(9);
    expect(item.evidence?.unpricedModels?.map((model) => model.alias)).to.eql([
      alias,
    ]);
    expect(evidence(view).textContent).not.to.contain(hidden);
    expect(f.recovery().textContent).not.to.contain(hidden);
    expect(f.recovery().textContent).to.contain(another);
    expect(item.detail).to.include('fit in one price check');
    expect(item.detail).to.include(
      'Only verified notices have personal actions'
    );
    expect(f.dismiss.called || f.restore.called).to.be.false;
  });

  it('bounds a single read and never uses a fallback display name as an alias', async () => {
    const f = fixture();
    const row = f.usage.usage_by_model[0];
    f.usage.total_requests = 244;
    f.usage.unpriced_requests = 183;
    f.usage.usage_by_model = [
      { ...row, model_alias: null },
      ...Array.from({ length: 60 }, (_, i) => ({
        ...row,
        model_alias: 'model-' + i,
      })),
    ];
    await f.load();
    expect(f.read.calledOnce).to.equal(true);
    expect(f.read.firstCall.args[0].aliases).to.have.length(50);
    expect(f.read.firstCall.args[0].aliases).not.to.include('example');
    f.usage.usage_by_model = Array.from({ length: 3 }, (_, i) => ({
      ...row,
      model_alias: '界'.repeat(250) + i,
    }));
    await f.load();
    expect(f.read.secondCall.args[0].aliases).to.have.length(1);
  });

  it('retains the account restore when the reader also dismissed the alias', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    view['permissions'] = ['view_cost', 'manage_agents'];
    const item = view['items'][0];
    view['dismissals'] = [
      {
        item_id: item.id,
        fingerprint: item.fingerprint,
        reason: 'expected',
      } as AttentionDismissal,
    ];
    f.read.resolves(page(notice({ dismissed: true })));
    await f.load();
    expect(view['items']).to.be.empty;
    expect(f.recovery().textContent).to.contain('Dismissed for you');
    view['showDismissed'] = true;
    const shared = fragment(
      view['renderDismissedSection'](view['derived'].dismissed)
    );
    expect(shared.textContent).to.contain('Restore for account');
    expect(f.restore.called).to.equal(false);
  });

  it('only explains and dismisses a multi-provider alias once', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    f.usage.usage_by_model.push({
      ...f.usage.usage_by_model[0],
      provider_name: 'second',
    });
    f.usage.total_requests = 8;
    f.usage.unpriced_requests = 6;
    f.read.resolves(
      page(
        notice({
          cause: 'ambiguous',
          providers: ['example', 'second'],
          requests: 6,
        })
      )
    );
    await f.load();
    const box = evidence(view);
    expect(box.querySelectorAll('.price-advice')).to.have.length(1);
    expect(box.querySelectorAll('.requests-cell[title="4"]')).to.have.length(2);
    expect(box.textContent).not.to.contain('Set price');
    await f.change();
    expect(view['items']).to.be.empty;
  });

  it('retains the independent stale catalog warning when the last alias is dismissed', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    f.read.resolves(page(notice({ dismissed: true })));
    f.usage.price_catalog = {
      model_count: 5,
      fetched_at: '2025-10-01T00:00:00Z',
    };
    await f.load();
    expect(view['items'][0].detail).to.contain('Price catalog stale');
    f.usage.price_catalog = null;
    expect(view['items']).to.be.empty;
    f.usage.price_catalog = { model_count: 0 };
    expect(view['items'][0].evidence?.catalogMissing).to.be.true;
    expect(view['items'][0].evidence?.unpricedModels).to.be.empty;
  });

  it('does not reapply a late answer after clearing or replacing the reader', async () => {
    const f = fixture();
    const current = f.prices.watch();
    const pending = f.load();
    f.prices.clear();
    await pending;
    expect(current()).to.equal(false);
    expect(f.read.firstCall.args[0].signal.aborted).to.equal(true);
    expect(f.prices.gaps.size).to.equal(0);
    await f.load();
    const stale = f.prices.gaps.get(alias)!;
    f.reader.cost = false;
    f.reader.key = 'narrower';
    await f.prices['change'](stale);
    expect(f.dismiss.called).to.equal(false);
    expect(f.prices.gaps.size).to.equal(0);
  });

  it('keeps unverified evidence separate from visible and dismissed aliases', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    const model = f.usage.usage_by_model[0];
    f.usage.usage_by_model.push({ ...model, model_alias: 'unknown' });
    f.usage.total_requests = 8;
    f.usage.unpriced_requests = 6;
    f.read.resolves(
      page(
        notice({
          dismissed: true,
          first_at: '2025-12-01T00:00:00Z',
          requests: 5,
        })
      )
    );
    await f.load();
    expect(view['items'][0].evidence?.unpricedRequests).to.equal(6);
    expect(view['items'][0].detail).to.contain('could not be verified');
    expect(view['items'][0].evidence?.unpricedModels).to.be.empty;
    expect(evidence(view).textContent).not.to.contain(alias);
    expect(evidence(view).textContent).not.to.contain('Dismiss for me');
    expect(f.recovery().textContent).to.contain('Restore');
    f.restore.rejects(new PriceGapError('Refused', 403));
    await f.change();
    expect(f.recovery().textContent).to.contain('Could not confirm');
    expect(f.changed.called).to.equal(false);
    expect(f.prices.gaps.size).to.equal(0);
  });

  it('reviews measured zero separately without inferring an editable record or a cancellation', async () => {
    const view = new AttentionView();
    const f = fixture(view);
    const row = f.usage.usage_by_model[0];
    row.zero_priced_request_count = 2;
    row.unpriced_request_count = 0;
    f.usage.unpriced_requests = 0;
    await f.load();
    expect(f.read.called).to.equal(false);
    expect(view['items'][0].id).to.equal('pricing:zero-priced');
    const box = fragment(view['renderPricingEvidence'](view['items'][0]));
    expect(
      box.querySelector('a[href="/console/cost/spend?panel=pricing"]')
        ?.textContent
    ).to.equal('Review price');
    expect(box.querySelector('.requests-cell[title="2"]')).to.exist;
    expect(box.textContent).to.contain('HTTP 499');
    expect(box.textContent).not.to.contain('Dismiss for me');
    expect(view['items'][0].quickDismiss?.reason).to.equal('expected');
    row.zero_priced_request_count = 0;
    expect(view['items']).to.be.empty;
  });
});
