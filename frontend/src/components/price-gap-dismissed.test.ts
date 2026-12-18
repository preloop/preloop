import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import './price-gap-dismissed';
import type { PriceGapDismissed } from './price-gap-dismissed';
import './price-gap-fix';
import {
  forgetPriceGapTargets,
  readPriceGapAnswer,
  type PriceGapFix,
} from './price-gap-fix';

function gap(
  alias: string,
  dismissed: boolean,
  editor: string | null = null
): Record<string, unknown> & { id: string; dismissed: boolean } {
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
    editor: { available: editor !== null, ai_model_id: editor },
    historical: { available: false, reason: 'no_model_record' },
    dismissed,
  };
}

/** A synthetic access token for `sub`; never a real credential. */
function token(sub: string, sid?: string): string {
  const body = btoa(JSON.stringify({ sub, sid }))
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '');
  return `x.${body}.y`;
}

/**
 * The server's reply to GET /console/price-gaps for `url`, over `rows` (the
 * account's gaps for this person): exact aliases, the person's own dismissed
 * page with its total, or the bounded top page.
 */
function serve(rows: ReturnType<typeof gap>[], url: URL, top = 500): Response {
  const aliases = url.searchParams.getAll('alias');
  if (url.searchParams.get('dismissed') === 'only') {
    const mine = rows.filter((row) => row.dismissed);
    const offset = Number(url.searchParams.get('offset') ?? 0);
    const limit = Number(url.searchParams.get('limit') ?? 50);
    expect(limit).to.be.at.most(50);
    return json({
      items: mine.slice(offset, offset + limit),
      total: mine.length,
      complete: true,
    });
  }
  if (aliases.length) {
    expect(aliases.length).to.be.at.most(50);
    const items = rows.filter((row) => aliases.includes(row.id.slice(6)));
    return json({ items, total: items.length, complete: true });
  }
  const items = rows.slice(0, top);
  return json({ items, total: items.length, complete: rows.length < top });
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
        // Only this person's own dismissed page, never the whole account.
        expect(url.searchParams.get('dismissed')).to.equal('only');
        return serve(items, url);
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

  /** Open the collapsed list and wait for its first rows. */
  async function open(element: PriceGapDismissed): Promise<void> {
    const details = element.shadowRoot!.querySelector('details')!;
    details.open = true;
    await waitUntil(() => element.shadowRoot!.querySelector('li[data-id]'));
  }

  const reads = () =>
    fetchStub
      .getCalls()
      .filter(
        (c) =>
          ((c.args[1] as RequestInit | undefined)?.method ?? 'GET') === 'GET' &&
          String(c.args[0]).includes('/console/price-gaps')
      )
      .map((c) => new URL(String(c.args[0]), location.href).searchParams);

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
    // Collapsed: only the independent count was read, no rows.
    expect(new Set(reads().map((q) => q.get('limit')))).to.deep.equal(
      new Set(['0'])
    );
    expect(element.shadowRoot!.querySelector('li')).not.to.exist;
    await open(element);
    expect(reads().at(-1)!.get('limit')).to.equal('50');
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
    await open(element);
    let changed = 0;
    const heard = () => (changed += 1);
    window.addEventListener(INBOX_CHANGED_EVENT, heard);
    const button = element.shadowRoot!.querySelector('li sl-button')!;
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
    expect(element.shadowRoot!.querySelector('li[data-id]')).not.to.exist;
  });

  it('keeps a second Enter from restoring the next notice', async () => {
    items = [gap('example/one', true), gap('example/two', true)];
    const element = await mount();
    await open(element);
    const root = element.shadowRoot!;
    root.querySelector<HTMLElement>('li sl-button')!.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => text(element).includes('shows in your Inbox again'));
    await sendKeys({ press: 'Enter' });
    expect(deletes()).to.deep.equal([
      '/api/v1/console/price-gaps/dismissals/price:example/one',
    ]);
    expect(root.activeElement?.getAttribute('role')).to.equal('status');
    expect(root.activeElement?.matches(':focus-visible')).to.equal(true);
    expect(root.querySelector('.alias')!.textContent).to.equal('example/two');
    await sendKeys({ press: 'Tab' });
    expect(root.activeElement).to.equal(
      root.querySelector<HTMLElement>('li sl-button')
    );
  });

  it('keeps focus on a different row chosen during a pending restore', async () => {
    items = [gap('example/one', true), gap('example/two', true)];
    let finish!: (response: Response) => void;
    restoreReply = () => new Promise((resolve) => (finish = resolve));
    const element = await mount();
    await open(element);
    const root = element.shadowRoot!;
    const [first, second] = root.querySelectorAll<HTMLElement>('li sl-button');
    first.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => deletes().length === 1);
    second.focus();
    finish(json(null, 204));
    await waitUntil(() => text(element).includes('shows in your Inbox again'));
    expect(second.matches(':focus-within')).to.equal(true);
    expect(second.getAttribute('aria-label')).to.equal('Restore example/two');
  });

  for (const [kind, alias] of [
    ['Latin', 'X'.repeat(255)],
    ['Unicode', 'a/?#%' + '𐐷'.repeat(250)],
  ]) {
    it(`wraps a 255-character ${kind} alias in the row and restore status`, async () => {
      await loadShoelaceTokens();
      expect(Array.from(alias)).to.have.length(255);
      items = [gap(alias, true), gap('example/next', true)];
      const element = await mount();
      // Like the shell, this scroller can overflow even when the document fits.
      const scroller = element.parentElement!;
      scroller.style.overflow = 'auto';
      await open(element);
      const root = element.shadowRoot!;
      const check = async (
        target: HTMLElement,
        expected: string
      ): Promise<void> => {
        expect(target.textContent).to.equal(expected);
        for (const width of [390, 820, 1280, 1440]) {
          await setViewport({ width, height: width === 390 ? 844 : 900 });
          for (const box of [
            document.documentElement,
            document.body,
            scroller,
            target,
            ...root.querySelectorAll('li'),
          ]) {
            expect(
              box.scrollWidth,
              `${box.localName} at ${width}`
            ).to.be.at.most(box.clientWidth);
          }
          const range = document.createRange();
          range.selectNodeContents(target);
          const bounds = target.getBoundingClientRect();
          const lines = [...range.getClientRects()];
          expect(lines.length).to.be.greaterThan(1);
          for (const line of lines) {
            expect(line.left).to.be.at.least(bounds.left - 1);
            expect(line.right).to.be.at.most(bounds.right + 1);
            expect(line.top).to.be.at.least(bounds.top - 1);
            expect(line.bottom).to.be.at.most(bounds.bottom + 1);
          }
        }
      };
      try {
        await check(root.querySelector<HTMLElement>('.alias')!, alias);
        const restore = root.querySelector<HTMLElement>('li sl-button')!;
        expect(restore.getAttribute('aria-label')).to.equal(`Restore ${alias}`);
        restore.click();
        await waitUntil(() =>
          text(element).includes('shows in your Inbox again')
        );
        await check(
          root.querySelector<HTMLElement>('[role="status"]')!,
          `${alias} shows in your Inbox again.`
        );
        expect(deletes()).to.deep.equal([
          `/api/v1/console/price-gaps/dismissals/price:${alias}`,
        ]);
      } finally {
        await setViewport({ width: 1280, height: 900 });
      }
    });
  }

  it('keeps the row, count and focus on a route 404 until an explicit restore result', async () => {
    const prefix = 'a/?#%' + '𐐀'.repeat(249);
    items = [gap(prefix + 'a', true), gap(prefix + 'b', true)];
    restoreReply = () => json({ detail: 'Not Found' }, 404);
    const element = await mount();
    await open(element);
    const root = element.shadowRoot!;
    const restore = root.querySelector<HTMLElement>('li sl-button')!;
    const changed = sinon.spy();
    window.addEventListener(INBOX_CHANGED_EVENT, changed);
    try {
      restore.focus();
      await sendKeys({ press: 'Enter' });
      await waitUntil(() => root.querySelector('[role="status"]')!.textContent);
      expect(text(element)).to.contain('Could not restore');
      expect(text(element)).to.contain('Dismissed for you (2)');
      expect(root.activeElement).to.equal(restore);
      expect(root.querySelectorAll('li[data-id]')).to.have.length(2);
      expect(changed.called).to.be.false;
      const path = '/api/v1/console/price-gaps/dismissals/' + items[0].id;
      expect(deletes()).to.deep.equal([path]);

      restoreReply = () => json({ detail: 'Dismissal not found' }, 404);
      await sendKeys({ press: 'Enter' });
      await waitUntil(() =>
        text(element).includes('shows in your Inbox again')
      );
      expect(text(element)).to.contain('Dismissed for you (1)');
      expect(root.querySelector('li')!.dataset.id).to.equal(items[1].id);
      expect(root.activeElement?.getAttribute('role')).to.equal('status');
      expect(changed.calledOnce).to.be.true;
      expect(deletes()).to.deep.equal([path, path]);
    } finally {
      window.removeEventListener(INBOX_CHANGED_EVENT, changed);
    }
  });

  it('ignores the old account’s restore even if the new one has the same alias', async () => {
    let finish!: (response: Response) => void;
    restoreReply = () => new Promise((resolve) => (finish = resolve));
    const element = await mount();
    await open(element);
    const root = element.shadowRoot!;
    root.querySelector<HTMLElement>('li sl-button')!.click();
    await waitUntil(() => deletes().length === 1);
    items = [gap('example/one', true), gap('example/two', true)];
    window.dispatchEvent(new CustomEvent('auth-change'));
    await waitUntil(() => root.querySelectorAll('li[data-id]').length === 2);
    finish(json(null, 204));
    await new Promise(requestAnimationFrame);
    expect(text(element)).to.contain('Dismissed for you (2)');
    expect(root.querySelector('[role="status"]')!.textContent).to.equal('');
    expect(deletes()).to.have.length(1);
  });

  it('keeps the notice dismissed when the restore is refused', async () => {
    restoreReply = () => json({ detail: 'no' }, 403);
    const element = await mount();
    await open(element);
    const restore =
      element.shadowRoot!.querySelector<HTMLElement>('li sl-button')!;
    restore.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => text(element).includes('It stays dismissed for you'));
    expect(element.shadowRoot!.activeElement).to.equal(restore);
    expect(element.shadowRoot!.querySelector('li[data-id]')).to.exist;
  });

  it('re-reads after an unknown restore outcome instead of guessing', async () => {
    restoreReply = () => {
      // The server applied it, but the reply never arrived.
      items = [gap('example/open', false)];
      throw new TypeError('network');
    };
    const element = await mount();
    await open(element);
    const root = element.shadowRoot!;
    root.querySelector<HTMLElement>('li sl-button')!.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => text(element).includes('not known whether'));
    await waitUntil(() => !element.shadowRoot!.querySelector('li[data-id]'));
    expect(root.activeElement?.getAttribute('role')).to.equal('status');
    expect(text(element)).not.to.contain('shows in your Inbox again');
  });

  for (const read of ['refresh', 'next page']) {
    it(`clears the restore status and rows on a denied ${read}`, async () => {
      items = Array.from({ length: 51 }, (_, i) => gap(`example/${i}`, true));
      const element = await mount();
      await open(element);
      const root = element.shadowRoot!;
      root.querySelector<HTMLElement>('li sl-button')!.click();
      await waitUntil(() =>
        text(element).includes('shows in your Inbox again')
      );
      fetchStub.callsFake(async () => json({}, 403));
      if (read === 'refresh') await element.load();
      else root.querySelector<HTMLElement>('details > sl-button')!.click();
      await waitUntil(() => !root.querySelector('details'));
      expect(text(element)).not.to.contain('example/');
    });
  }

  it('shows nothing without spend access and clears on a new identity', async () => {
    const none = await mount(['view_agents']);
    expect(none.shadowRoot!.querySelector('details')).not.to.exist;
    expect(fetchStub.called).to.be.false;
    const element = await mount();
    await open(element);
    items = [];
    window.dispatchEvent(new CustomEvent('auth-change'));
    await waitUntil(() => !element.shadowRoot!.querySelector('details'));
  });

  it('reads a long list from the server 50 at a time, beyond the first 500', async () => {
    // More dismissed notices than the bounded top page of gaps holds.
    items = Array.from({ length: 620 }, (_, i) =>
      gap(`example/model-${String(i).padStart(3, '0')}`, true)
    );
    const element = await mount();
    expect(text(element)).to.contain('Dismissed for you (620)');
    await open(element);
    expect(element.shadowRoot!.querySelectorAll('li[data-id]')).to.have.length(
      50
    );
    for (let shown = 50; shown < 600; shown += 50) {
      const more = [...element.shadowRoot!.querySelectorAll('sl-button')].find(
        (b) => b.textContent!.includes('more')
      )!;
      expect(more.textContent!.replace(/\s+/g, ' ')).to.contain(
        `Show 50 more of ${620 - shown}`
      );
      more.click();
      await waitUntil(
        () =>
          element.shadowRoot!.querySelectorAll('li[data-id]').length ===
          shown + 50
      );
    }
    const offsets = reads().map((q) => q.get('offset'));
    expect(offsets.at(-1)).to.equal('550');
    // A notice ranked far beyond 500 is reachable and restorable.
    const far = element.shadowRoot!.querySelector<HTMLElement>(
      'li[data-id="price:example/model-575"] sl-button'
    )!;
    far.click();
    await waitUntil(() => text(element).includes('shows in your Inbox again'));
    expect(text(element)).to.contain('Dismissed for you (619)');
    // The place in the long list is kept: no re-read from the top.
    expect(reads().at(-1)!.get('offset')).to.equal('550');
    expect(element.shadowRoot!.querySelectorAll('li[data-id]')).to.have.length(
      599
    );
  });

  it('says a failed page and retries it without losing the shown rows', async () => {
    items = Array.from({ length: 60 }, (_, i) =>
      gap(`example/model-${String(i).padStart(3, '0')}`, true)
    );
    const element = await mount();
    await open(element);
    fetchStub.callsFake(async () => json({ detail: 'down' }, 503));
    [...element.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')]
      .find((b) => b.textContent!.includes('more'))!
      .click();
    await waitUntil(() =>
      text(element).includes('Could not load your dismissed')
    );
    expect(element.shadowRoot!.querySelectorAll('li[data-id]')).to.have.length(
      50
    );
    fetchStub.callsFake(async (input) =>
      serve(items, new URL(String(input), location.href))
    );
    [...element.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')]
      .find((b) => b.textContent!.includes('Retry'))!
      .click();
    await waitUntil(
      () => element.shadowRoot!.querySelectorAll('li[data-id]').length === 60
    );
  });
});

describe('price-gap-fix', () => {
  let fetchStub: sinon.SinonStub;
  let rows: ReturnType<typeof gap>[];
  /** Replies held back until released, oldest first. */
  let held: (() => void)[];
  let hold: boolean;

  beforeEach(() => {
    localStorage.setItem('accessToken', token('person-a'));
    setConsoleSession(null);
    forgetPriceGapTargets();
    rows = [gap('example/one', false)];
    held = [];
    hold = false;
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.href);
      // What the server holds when the request arrives.
      const reply = serve(rows, url);
      if (!hold) return reply;
      return new Promise<Response>((resolve) =>
        held.push(() => resolve(reply))
      );
    });
  });

  afterEach(() => {
    fetchStub.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
  });

  const shown = (fix: PriceGapFix) =>
    fix.shadowRoot!.textContent!.replace(/\s+/g, ' ').trim();
  const href = (fix: PriceGapFix) =>
    fix.shadowRoot!.querySelector('a')?.getAttribute('href') ?? null;
  const asked = () =>
    fetchStub
      .getCalls()
      .map((c) => new URL(String(c.args[0]), location.href).searchParams);

  async function one(alias: string): Promise<PriceGapFix> {
    return fixture<PriceGapFix>(
      html`<price-gap-fix alias=${alias}></price-gap-fix>`
    );
  }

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
    // Asked for the exact alias, never the whole account.
    expect(asked()[0].getAll('alias')).to.deep.equal(['example/one']);
    // The Inbox link names the exact item, also as its search, so the Inbox
    // finds it beyond its first page of gaps.
    expect(href(fixes[0])).to.equal(
      '/console/inbox?q=price%3Aexample%2Fone&item=price%3Aexample%2Fone'
    );
  });

  it('links the longest alias by its exact search too', async () => {
    const alias = 'example/' + 'l'.repeat(255 - 'example/'.length);
    rows = [gap(alias, false)];
    const fix = await one(alias);
    await waitUntil(() => fix.shadowRoot!.querySelector('a'));
    const link = new URL(href(fix)!, location.href).searchParams;
    // A 261-character id is still a valid search, so the Inbox reads it.
    expect(link.get('q')).to.equal('price:' + alias);
    expect(link.get('item')).to.equal('price:' + alias);
  });

  it('asks for many aliases 50 at a time', async () => {
    rows = Array.from({ length: 120 }, (_, i) => gap(`example/m-${i}`, false));
    const root = await fixture<HTMLDivElement>(
      html`<div>
        ${rows.map(
          (row) =>
            html`<price-gap-fix alias=${row.id.slice(6)}></price-gap-fix>`
        )}
      </div>`
    );
    const fixes = [...root.querySelectorAll<PriceGapFix>('price-gap-fix')];
    await waitUntil(() => fixes.every((f) => href(f)));
    expect(asked().map((q) => q.getAll('alias').length)).to.deep.equal([
      50, 50, 20,
    ]);
  });

  function lines(): number[] {
    return fetchStub.getCalls().map(({ args }) => {
      const url = new URL(String(args[0]), location.href);
      expect(url.pathname).to.equal('/api/v1/console/price-gaps');
      expect(url.searchParams.get('include_dismissed')).to.equal('true');
      return new TextEncoder().encode(
        `GET ${url.pathname}${url.search} HTTP/1.1\r\n`
      ).length;
    });
  }

  const long = (i: number) => String.fromCodePoint(0x10400 + i).repeat(255);

  it('splits a Gateway page whose single ASCII request exceeds 8 KiB', async () => {
    const aliases = Array.from(
      { length: 50 },
      (_, i) => 'a'.repeat(154) + String(i).padStart(2, '0')
    );
    rows = aliases.map((alias, i) => gap(alias, false, `model-${i}`)).reverse();
    const root = await fixture<HTMLDivElement>(
      html`<div>
        ${aliases.map(
          (alias) => html`<price-gap-fix .alias=${alias}></price-gap-fix>`
        )}
      </div>`
    );
    const fixes = [...root.querySelectorAll('price-gap-fix')];
    await waitUntil(() => fixes.every((f) => href(f)));
    // One GET would take 64 + 50 * (7 + 156) = 8,214 bytes.
    expect(lines()).to.deep.equal([3976, 3976, 390]);
    expect(asked().flatMap((q) => q.getAll('alias'))).to.deep.equal(aliases);
    fixes.forEach((f, i) =>
      expect(href(f)).to.include(`/console/models/model-${i}?`)
    );
  });

  it('keeps three maximum supplementary aliases intact in separate reads', async () => {
    const aliases = [long(0), long(1), long(2)];
    rows = [gap(aliases[0], true), gap(aliases[2], false)];
    const answers = await Promise.all(aliases.map(readPriceGapAnswer));
    expect(lines()).to.deep.equal([3131, 3131, 3131]);
    expect(asked().flatMap((q) => q.getAll('alias'))).to.deep.equal(aliases);
    expect(answers).to.deep.equal([rows[0], null, rows[1]]);
  });

  it('counts form escaping, delimiters and the full line at 4096 bytes', async () => {
    // The second field contributes 79 * 12 + 10 encoded value bytes.
    const tail = '𐐀'.repeat(79) + 'abcdefghij';
    const mixed = 'a +&=/%?#~!*é中';
    const aliases = [long(0), tail, long(1), tail + 'k', mixed];
    await Promise.all(aliases.map(readPriceGapAnswer));
    expect(lines().slice(0, 2)).to.deep.equal([4096, 3131]);
    expect(lines().every((n) => n <= 4096)).to.equal(true);
    expect(asked().map((q) => q.getAll('alias'))).to.deep.equal([
      [long(0), tail],
      [long(1)],
      [tail + 'k', mixed],
    ]);
  });

  it('skips unsupported aliases without truncating or spoiling their neighbours', async () => {
    const valid = 'a'.repeat(255);
    rows = [gap(valid, false)];
    const answers = await Promise.all(
      ['', long(1).repeat(2), valid + 'b', '\ud800', valid].map(
        readPriceGapAnswer
      )
    );
    expect(answers).to.deep.equal([
      'unknown',
      'unknown',
      'unknown',
      'unknown',
      rows[0],
    ]);
    expect(asked().map((q) => q.getAll('alias'))).to.deep.equal([[valid]]);
  });

  it('serializes later arrivals and shares pending answers across a slow read', async () => {
    hold = true;
    const first = readPriceGapAnswer(long(0));
    const second = readPriceGapAnswer(long(1));
    await waitUntil(() => held.length === 1);
    const later = readPriceGapAnswer('short');
    expect(readPriceGapAnswer(long(1))).to.equal(second);
    await Promise.resolve();
    expect(fetchStub.callCount).to.equal(1);
    hold = false;
    held[0]();
    expect(await Promise.all([first, second, later])).to.deep.equal([
      null,
      null,
      null,
    ]);
    expect(asked().map((q) => q.getAll('alias'))).to.deep.equal([
      [long(0)],
      [long(1), 'short'],
    ]);
  });

  it('keeps exact matches and treats missing older-server answers as unknown', async () => {
    const matching = gap(long(1), false, 'model-1');
    fetchStub.callsFake(async () => json({ items: [matching] }));
    const aliases = [long(0), long(1), long(2)];
    expect(await Promise.all(aliases.map(readPriceGapAnswer))).to.deep.equal([
      'unknown',
      matching,
      'unknown',
    ]);
    expect(fetchStub.callCount).to.equal(3);
    fetchStub.callsFake(async () => json({ items: [], complete: true }));
    expect(await Promise.all(aliases.map(readPriceGapAnswer))).to.deep.equal([
      null,
      matching,
      null,
    ]);
    expect(fetchStub.callCount).to.equal(5);
  });

  it('stops queued reads on refusal, rate limit or unsupported server and allows retry', async () => {
    const aliases = [long(0), long(1), long(2)];
    for (const status of [403, 429, 404]) {
      fetchStub.callsFake(async () => json({}, status));
      const count = fetchStub.callCount;
      const answers = await Promise.all(aliases.map(readPriceGapAnswer));
      expect(answers).to.deep.equal(
        aliases.map(() => (status === 403 ? 'no_access' : 'unknown'))
      );
      expect(fetchStub.callCount).to.equal(count + 1);
    }
    fetchStub.callsFake(async () => json({ items: [], complete: true }));
    expect(await Promise.all(aliases.map(readPriceGapAnswer))).to.deep.equal([
      null,
      null,
      null,
    ]);
  });

  it('withdraws earlier links if access is lost during a later chunk', async () => {
    const aliases = [long(0), long(1), long(2)];
    fetchStub.onFirstCall().resolves(
      json({
        items: [gap(aliases[0], false, 'old-model')],
        complete: true,
      })
    );
    fetchStub.onSecondCall().resolves(json({}, 403));
    const root = await fixture<HTMLDivElement>(
      html`<div>
        ${aliases.map(
          (alias) => html`<price-gap-fix .alias=${alias}></price-gap-fix>`
        )}
      </div>`
    );
    const fixes = [...root.querySelectorAll('price-gap-fix')];
    await waitUntil(() =>
      shown(fixes[1]).includes('An admin can grant access')
    );
    expect(
      fixes.every(
        (fix) => !href(fix) && shown(fix).includes('An admin can grant access')
      )
    ).to.equal(true);
    expect(fetchStub.callCount).to.equal(2);
    expect(await readPriceGapAnswer(aliases[0])).to.equal(null);
    expect(fetchStub.callCount).to.equal(3);
  });

  function scope(revision: string): ConsoleReadCache {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      scope: 'one',
      accessRevision: revision,
      account: 'a',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    return cache;
  }

  it('settles every pending ask on disposal before the old response arrives', async () => {
    const cache = scope('edit_ai_models,view_cost');
    hold = true;
    rows = [gap(long(0), false, 'old-model')];
    const pending = [long(0), long(1), long(2)].map(readPriceGapAnswer);
    const fix = await one(long(0));
    await waitUntil(() => held.length === 1);
    let settled = false;
    const all = Promise.all(pending).then((answers) => {
      settled = true;
      return answers;
    });
    cache.dispose();
    await new Promise((resolve) => setTimeout(resolve, 0));
    const settledBeforeRelease = settled;
    hold = false;
    held[0]();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(settledBeforeRelease).to.equal(true);
    expect(await all).to.deep.equal(['unknown', 'unknown', 'unknown']);
    expect(fetchStub.callCount).to.equal(1);
    expect(href(fix)).to.equal(null);
    expect(fix.shadowRoot!.querySelector('[aria-busy]')).to.equal(null);
  });

  it('does not join a retired read when a new scope asks for the same URL', async () => {
    scope('edit_ai_models,view_cost');
    hold = true;
    rows = [gap(long(0), false, 'old-model')];
    const fix = await one(long(0));
    await waitUntil(() => held.length === 1);
    rows = [gap(long(0), false)];
    hold = false;
    scope('view_cost');
    await new Promise((resolve) => setTimeout(resolve, 0));
    held[0]();
    await waitUntil(() => href(fix));
    expect(href(fix)).to.include('/console/inbox?');
    expect(fetchStub.callCount).to.equal(2);
  });

  it('drops queued aliases when the login changes before its event', async () => {
    hold = true;
    rows = [gap('example/0', false, 'old-model')];
    const aliases = Array.from({ length: 51 }, (_, i) => `example/${i}`);
    const replies = Promise.all(aliases.map(readPriceGapAnswer));
    await waitUntil(() => held.length === 1);
    localStorage.setItem('accessToken', token('person-a', 'another-login'));
    hold = false;
    held[0]();
    const answers = await replies;
    expect(fetchStub.callCount).to.equal(1);
    expect(answers.every((answer) => answer === 'unknown')).to.equal(true);
  });

  it('does not start a retired batch even before the first microtask', async () => {
    const reply = readPriceGapAnswer('example/one');
    forgetPriceGapTargets();
    expect(await reply).to.equal('unknown');
    expect(fetchStub.callCount).to.equal(0);
  });

  it('finds a gap ranked beyond the first 500, never claims it closed', async () => {
    rows = [
      ...Array.from({ length: 600 }, (_, i) => gap(`example/busy-${i}`, false)),
      gap('example/tail', false, 'model-tail'),
    ];
    const fix = await one('example/tail');
    await waitUntil(() => href(fix));
    expect(href(fix)).to.match(/^\/console\/models\/model-tail\?pricing=edit/);
    expect(shown(fix)).not.to.contain('Not among');
  });

  it('says closed only when a complete reply lacks the alias', async () => {
    const fix = await one('example/priced-meanwhile');
    await waitUntil(() =>
      shown(fix).includes('Not among your open price gaps')
    );
    expect(href(fix)).to.equal(null);
    // An older server's bounded whole list proves nothing: say unknown.
    fetchStub.callsFake(async () =>
      json({ items: [gap('example/one', false)], total: 1 })
    );
    forgetPriceGapTargets();
    const other = await one('example/somewhere');
    await waitUntil(() => shown(other).includes('Could not check this price'));
    expect(href(other)).to.equal(null);
  });

  it('drops a late reply for another person; shows nothing of theirs', async () => {
    rows = [gap('example/one', false, 'model-secret')];
    hold = true;
    const fix = await one('example/one');
    await waitUntil(() => held.length === 1);
    // Another tab signs in as someone else before the reply lands.
    localStorage.setItem('accessToken', token('person-b'));
    window.dispatchEvent(new CustomEvent('auth-change'));
    rows = [gap('example/one', false)];
    await waitUntil(() => held.length === 2);
    held[0]();
    await new Promise((r) => setTimeout(r, 20));
    // The first person's editor link never appears for the second.
    expect(href(fix)).to.equal(null);
    expect(fix.shadowRoot!.innerHTML).not.to.contain('model-secret');
    held[1]();
    await waitUntil(() => href(fix));
    expect(href(fix)).to.contain('/console/inbox?');
  });

  it('clears a shown link when scope or rights change, then asks again', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      scope: 'one',
      accessRevision: 'edit_ai_models,view_cost',
      account: 'a',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    rows = [gap('example/one', false, 'model-1')];
    const fix = await one('example/one');
    await waitUntil(() => href(fix)?.includes('model-1'));
    // Same person, rights narrowed: the shell replaces the scoped cache.
    rows = [gap('example/one', false)];
    hold = true;
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'p',
        scope: 'one',
        accessRevision: 'view_cost',
        account: 'a',
      }),
    });
    // At once: the editor link is gone while the new answer is out.
    await waitUntil(() => href(fix) === null);
    await waitUntil(() => held.length === 1);
    held[0]();
    await waitUntil(() => href(fix));
    expect(href(fix)).to.contain('/console/inbox?');
    expect(fetchStub.callCount).to.equal(2);
  });

  it('reads again after access is refused, and after a change elsewhere', async () => {
    fetchStub.callsFake(async () => json({ detail: 'no' }, 403));
    const fix = await one('example/one');
    await waitUntil(() => shown(fix).includes('An admin can grant access'));
    // Not kept: a later ask reads the server again.
    fetchStub.callsFake(async (input) =>
      serve(rows, new URL(String(input), location.href))
    );
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    await waitUntil(() => href(fix));
    // Priced in another tab: coming back to this one asks again.
    rows = [];
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    await waitUntil(() => shown(fix).includes('Not among'));
  });

  it('keeps Open in Inbox whole beside the reason on a phone', async () => {
    for (const zoom of ['100%', '200%']) {
      const wrap = await fixture<HTMLDivElement>(
        html`<div>
          <button>before</button>
          <p style="width: 358px; font-size: ${zoom}">
            Limit could not be checked for example/one.
            <price-gap-fix explain alias="example/one"></price-gap-fix>
          </p>
        </div>`
      );
      const root = wrap.querySelector('p')!;
      const fix = root.querySelector<PriceGapFix>('price-gap-fix')!;
      await waitUntil(() => href(fix)?.includes('/console/inbox?'));
      const link = fix.shadowRoot!.querySelector('a')!;
      expect(link.textContent!.trim()).to.equal('Open in Inbox');
      // One line box: the action never breaks across two lines.
      expect(link.getClientRects().length, zoom).to.equal(1);
      expect(link.getBoundingClientRect().right).to.be.at.most(
        root.getBoundingClientRect().right + 0.5
      );
      // Keyboard focus shows a visible ring on the whole action.
      wrap.querySelector('button')!.focus();
      await sendKeys({ press: 'Tab' });
      expect(fix.shadowRoot!.activeElement).to.equal(link);
      expect(link.matches(':focus-visible')).to.equal(true);
    }
    // A named link carries a long alias: it is never held on one line.
    const alias = `example/${'x'.repeat(255 - 'example/'.length)}`;
    rows = [gap(alias, false)];
    const root = await fixture<HTMLParagraphElement>(
      html`<p style="width: 358px">
        <price-gap-fix named alias=${alias}></price-gap-fix>
      </p>`
    );
    const fix = root.querySelector<PriceGapFix>('price-gap-fix')!;
    await waitUntil(() => href(fix)?.includes('/console/inbox?'));
    const link = fix.shadowRoot!.querySelector('a')!;
    expect(getComputedStyle(link).whiteSpace).to.not.equal('nowrap');
    // ...and it breaks inside its paragraph instead of running past it.
    expect(link.textContent).to.contain(alias);
    expect(link.getClientRects().length).to.be.greaterThan(1);
    for (const rect of link.getClientRects())
      expect(rect.right).to.be.at.most(
        root.getBoundingClientRect().right + 0.5
      );
    expect(root.scrollWidth).to.be.at.most(root.clientWidth + 1);
    // Still reachable by keyboard, with a visible ring.
    const before = document.createElement('button');
    root.before(before);
    before.focus();
    await sendKeys({ press: 'Tab' });
    expect(fix.shadowRoot!.activeElement).to.equal(link);
    expect(link.matches(':focus-visible')).to.equal(true);
    before.remove();
  });

  it('reopened, never shows an answer from another person', async () => {
    rows = [gap('example/one', false, 'model-a')];
    const root = await fixture<HTMLDivElement>(
      html`<div><price-gap-fix alias="example/one"></price-gap-fix></div>`
    );
    const fix = root.querySelector<PriceGapFix>('price-gap-fix')!;
    await waitUntil(() => href(fix)?.includes('model-a'));
    fix.remove();
    // Signed in as someone else while the dialog was closed; no event seen.
    localStorage.setItem('accessToken', token('person-b'));
    rows = [gap('example/one', false)];
    root.append(fix);
    await waitUntil(() => href(fix) && !href(fix)!.includes('model-a'));
    expect(href(fix)).to.contain('/console/inbox?');
  });
});
