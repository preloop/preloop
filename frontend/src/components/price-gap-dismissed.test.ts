import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import './price-gap-dismissed';
import type { PriceGapDismissed } from './price-gap-dismissed';
import './price-gap-fix';
import { forgetPriceGapTargets, type PriceGapFix } from './price-gap-fix';

function gap(alias: string, dismissed: boolean) {
  return {
    id: `price:${alias}`,
    model_alias: alias,
    requests: 4,
    first_at: '2026-11-02T09:30:00+00:00',
    last_at: '2026-11-05T09:30:00+00:00',
    providers: ['example-provider'],
    cause: 'id_absent',
    ai_model_id: null,
    model_name: null,
    current_alias: null,
    fingerprint: 'a'.repeat(64),
    editor: { available: false, ai_model_id: null },
    historical: { available: false, reason: 'no_model_record' },
    dismissed,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('price-gap-dismissed', () => {
  let fetchStub: sinon.SinonStub;
  let items: ReturnType<typeof gap>[];
  let restoreReply: () => Response | Promise<Response>;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    items = [gap('example/one', true), gap('example/open', false)];
    restoreReply = () => json(null, 204);
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.href);
      const method = (init as RequestInit | undefined)?.method ?? 'GET';
      if (method === 'GET' && url.pathname === '/api/v1/console/price-gaps') {
        expect(url.searchParams.get('include_dismissed')).to.equal('true');
        return json({ items });
      }
      if (method === 'DELETE') return restoreReply();
      throw new Error(`unexpected ${method} ${url.pathname}`);
    });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.removeItem('accessToken');
  });

  async function mount(
    permissions: string[] | null = ['view_cost']
  ): Promise<PriceGapDismissed> {
    const element = await fixture<PriceGapDismissed>(
      html`<price-gap-dismissed
        .permissions=${permissions}
      ></price-gap-dismissed>`
    );
    await element.load();
    await element.updateComplete;
    return element;
  }

  const text = (element: PriceGapDismissed) =>
    element.shadowRoot!.textContent!.replace(/\s+/g, ' ');
  const deletes = () =>
    fetchStub
      .getCalls()
      .filter(
        (c) => (c.args[1] as RequestInit | undefined)?.method === 'DELETE'
      )
      .map((c) =>
        decodeURIComponent(new URL(String(c.args[0]), location.href).pathname)
      );

  it('lists only this person’s dismissed price notices, apart from others', async () => {
    const element = await mount();
    expect(text(element)).to.contain('Dismissed for you (1)');
    expect(text(element)).to.contain('example/one');
    expect(text(element)).not.to.contain('example/open');
    expect(text(element)).to.contain('Others still see them');
    // The restore control carries its icon.
    expect(
      element.shadowRoot!.querySelector(
        'sl-button sl-icon[name="arrow-counterclockwise"]'
      )
    ).to.exist;
  });

  it('restores one notice for this person and refreshes the Inbox', async () => {
    const element = await mount();
    let changed = 0;
    const heard = () => (changed += 1);
    window.addEventListener(INBOX_CHANGED_EVENT, heard);
    const button = element.shadowRoot!.querySelector('sl-button')!;
    expect(button.getAttribute('aria-label')).to.equal('Restore example/one');
    items = [gap('example/one', false), gap('example/open', false)];
    button.click();
    // A second click while restoring sends nothing more.
    button.click();
    await waitUntil(() => text(element).includes('shows in your Inbox again'));
    window.removeEventListener(INBOX_CHANGED_EVENT, heard);
    expect(deletes()).to.deep.equal([
      '/api/v1/console/price-gaps/dismissals/price:example/one',
    ]);
    expect(changed).to.be.greaterThan(0);
    expect(element.shadowRoot!.querySelector('li')).not.to.exist;
  });

  it('keeps the notice dismissed when the restore is refused', async () => {
    restoreReply = () => json({ detail: 'no' }, 403);
    const element = await mount();
    element.shadowRoot!.querySelector('sl-button')!.click();
    await waitUntil(() => text(element).includes('It stays dismissed for you'));
    expect(element.shadowRoot!.querySelector('li')).to.exist;
  });

  it('re-reads after an unknown restore outcome instead of guessing', async () => {
    restoreReply = () => {
      // The server applied it, but the reply never arrived.
      items = [gap('example/open', false)];
      throw new TypeError('network');
    };
    const element = await mount();
    element.shadowRoot!.querySelector('sl-button')!.click();
    await waitUntil(() => text(element).includes('not known whether'));
    await waitUntil(() => !element.shadowRoot!.querySelector('li'));
    expect(text(element)).not.to.contain('shows in your Inbox again');
  });

  it('shows nothing without spend access and clears on a new identity', async () => {
    const none = await mount(['view_agents']);
    expect(none.shadowRoot!.querySelector('details')).not.to.exist;
    expect(fetchStub.called).to.be.false;
    const element = await mount();
    expect(element.shadowRoot!.querySelector('li')).to.exist;
    items = [];
    window.dispatchEvent(new CustomEvent('auth-change'));
    await waitUntil(() => !element.shadowRoot!.querySelector('details'));
  });

  it('keeps a long list short and reveals more on request', async () => {
    items = Array.from({ length: 130 }, (_, i) =>
      gap(`example/model-${String(i).padStart(3, '0')}`, true)
    );
    const element = await mount();
    expect(text(element)).to.contain('Dismissed for you (130)');
    expect(element.shadowRoot!.querySelectorAll('li')).to.have.length(50);
    const more = [...element.shadowRoot!.querySelectorAll('sl-button')].find(
      (b) => b.textContent!.includes('more')
    )!;
    expect(more.textContent!.replace(/\s+/g, ' ')).to.contain(
      'Show 50 more of 80'
    );
    more.click();
    await element.updateComplete;
    expect(element.shadowRoot!.querySelectorAll('li')).to.have.length(100);
  });
});

describe('price-gap-fix', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    forgetPriceGapTargets();
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async () => json({ items: [gap('example/one', false)] }));
  });

  afterEach(() => fetchStub.restore());

  it('resolves every Fix price on a page with one server read', async () => {
    const root = await fixture<HTMLDivElement>(
      html`<div>
        ${Array.from(
          { length: 40 },
          () => html`<price-gap-fix alias="example/one"></price-gap-fix>`
        )}
      </div>`
    );
    const fixes = [...root.querySelectorAll<PriceGapFix>('price-gap-fix')];
    await waitUntil(() => fixes.every((f) => f.shadowRoot!.querySelector('a')));
    expect(fetchStub.callCount).to.equal(1);
    const href = fixes[0].shadowRoot!.querySelector('a')!.getAttribute('href')!;
    expect(href).to.equal('/console/inbox?item=price%3Aexample%2Fone');
  });
});
