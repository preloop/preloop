import { fixture, html, expect, waitUntil, nextFrame } from '@open-wc/testing';
import { ConsoleReadCache } from '../console-read-cache';
import type { ConsoleSession } from '../console-session';
import {
  mockApi,
  signInForTest,
  type MockApi,
  type MockRoute,
  type RecordedCall,
} from '../test-helpers/capability-api';
import {
  decisionLabel,
  type Review,
  route,
  path,
  inventory,
  delivery,
  loadEvidence,
  type Installation,
  type Key,
} from './extension-evidence';
import { setConsoleSession } from '../console-session';
import type { ExtensionBulkReview } from './extension-bulk-review';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../utils/console-preferences';
import '../views/authed/agents-view';
import './extension-directory';
import type { ExtensionDirectory } from './extension-directory';
import './extension-definition';
import './extension-context';

const directory = '/api/v1' + path;
const approvals = '/api/v1/agents/extension-approvals';
const hash = 'sha256:' + '1'.repeat(64),
  old = 'sha256:' + '2'.repeat(64);
const key = {
  agent_kind: 'claude_code',
  extension_kind: 'skill' as const,
  extension_id: 'lookup',
};
const second = { ...key, extension_id: 'second' };
const reported = {
  ...key,
  revision: 3,
  evidence_revision: 'a'.repeat(64),
  account: 'Workspace',
  devices: Array.from({ length: 6 }, (_, i) => 'device-' + i),
  installations: 7,
  sessions: 3,
  seats: 1,
  hashes: [hash],
  files: [
    {
      content_hash: hash,
      verification: 'verified',
      entry_count: 1,
      stored_count: 1,
      withheld_count: 0,
      redaction_count: 0,
    },
  ],
  versions: ['1.4'],
  scopes: ['user'],
  sources: ['local'],
  decidable: true,
  failures: [],
  delivered: 0,
  denial: { status: 'will_block' },
  approval: {
    ...key,
    revision: 3,
    approval_state: 'approved',
    content_scope: 'exact',
    pins: [{ content_hash: old }],
  },
};
const find = (root: ParentNode, label: string): HTMLElement | undefined =>
  [...root.querySelectorAll<HTMLElement>('sl-button')].find(
    (e) => e.textContent?.trim() === label
  );
const button = (root: ParentNode, label: string): HTMLElement =>
  find(root, label)!;
const page = (changes: Record<string, unknown> = {}): MockRoute => ({
  path: directory,
  body: ({ search }: RecordedCall) => {
    const q = new URLSearchParams(search);
    if (q.get('view') === 'review')
      return {
        ...reported,
        approval: { ...reported.approval, extension_id: q.get('extension_id') },
        ...changes,
        extension_id: q.get('extension_id'),
      };
    if (q.has('count'))
      return { matched: 212, total: 212, installations: 272, reported_only: 1 };
    if (q.has('freeze'))
      return {
        items: [
          { ...key, id: 'lookup', decidable: true, revision: 3 },
          { ...second, id: 'second', decidable: false },
        ],
      };
    if (q.get('group'))
      return { items: [{ id: 'skill', size: 212 }], nextCursor: null };
    if (q.get('view') === 'installations' || q.get('view') === 'history')
      return { items: [], nextCursor: null };
    return {
      items: Array.from({ length: 50 }, (_, i) => ({
        ...key,
        id: i ? 'row' + i : 'lookup',
        name: 'Lookup ' + i,
        decidable: true,
        revision: 3,
        effective_state: 'unknown',
        device_count: 6,
        installations: 7,
      })),
      nextCursor: null,
    };
  },
});
const receipt = {
  ...key,
  revision: 4,
  approval_state: 'approved',
  content_scope: 'exact',
  version_constraint: null,
  note: null,
  previous_hashes: [old],
  pins: [{ content_hash: hash }],
};
describe('Grouped extension decisions', () => {
  let session: ConsoleSession, api: MockApi, original: string;
  beforeEach(() => {
    signInForTest();
    original = location.href;
    session = {
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
  });
  afterEach(() => {
    session.cache.dispose();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    api?.restore();
    history.replaceState(history.state, '', original);
    localStorage.clear();
    sessionStorage.clear();
  });
  async function dialog(items: Key[] = [key]): Promise<ShadowRoot> {
    const el = await fixture(
      html`<extension-bulk-review
        .session=${session}
        .selection=${items}
      ></extension-bulk-review>`
    );
    const root = el.shadowRoot!;
    await waitUntil(
      () =>
        !!root.querySelector('.scope') || !!root.querySelector('[role=alert]')
    );
    return root;
  }
  async function click(root: ShadowRoot, label: string): Promise<void> {
    await waitUntil(() => !!find(root, label));
    button(root, label).click();
    await nextFrame();
  }
  it('tints every state in the directory, a denied one too', async () => {
    const rows = [
      ['approved', false],
      ['approved', true],
      ['unapproved', false],
      ['content_changed', false],
      ['unknown', false],
    ].map(([effective_state, legacy], i) => ({
      ...key,
      id: 'row' + i,
      name: 'Lookup ' + i,
      decidable: true,
      revision: 3,
      effective_state,
      legacy,
      device_count: 1,
      installations: 1,
    }));
    const base = page().body as (c: RecordedCall) => unknown;
    api = mockApi({
      routes: [
        {
          path: directory,
          body: (call: RecordedCall) => {
            const body = base(call) as Record<string, unknown>;
            return (body.items as unknown[])?.length === 50
              ? { items: rows, nextCursor: null }
              : body;
          },
        },
      ],
    });
    const el = await fixture(
      html`<extension-directory
        .session=${session}
        address=${inventory + '?state=all'}
      ></extension-directory>`
    );
    // The theme's tones, which this page does not load.
    for (const tone of ['neutral', 'primary', 'success', 'warning', 'danger'])
      (el as HTMLElement).style.setProperty(
        `--sl-color-${tone}-500`,
        'rgb(120, 40, 200)'
      );
    const pills = (): Element[] => {
      const found: Element[] = [];
      const walk = (root: ParentNode): void =>
        root.querySelectorAll('*').forEach((node) => {
          if (node.localName === 'sl-badge') found.push(node);
          if (node.shadowRoot) walk(node.shadowRoot);
        });
      walk(el.shadowRoot!);
      return found;
    };
    await waitUntil(() => pills().length >= rows.length);
    await nextFrame();
    for (const pill of pills()) {
      const base = pill.shadowRoot!.querySelector('[part~=base]')!;
      const colour = getComputedStyle(base).backgroundColor;
      expect(colour, pill.textContent!.trim()).to.match(/[/,] *0?\.16\)$/);
    }
    expect(
      pills().some((pill) => pill.getAttribute('variant') === 'danger')
    ).to.equal(true);
  });
  it('limits Inbox approval to the routed bytes and preserves scoped review on save', async () => {
    api = mockApi({
      routes: [
        page({ hashes: [hash, old] }),
        { method: 'PUT', path: approvals + route(key), body: receipt },
      ],
    });
    const selected = {
      ...key,
      review_id: 'item',
      content_hash: hash,
      revision: 3,
    };
    const root = await dialog([selected]);
    await click(root, 'Approve');
    await click(root, 'Review');
    await click(root, 'Save decision');
    await waitUntil(() => !!find(root, 'Done'));
    expect(api.callsTo(approvals + route(key), 'PUT')[0].body).to.deep.include({
      hashes: [hash],
      review_id: 'item',
      expected_revision: 3,
      evidence_revision: reported.evidence_revision,
    });
  });
  it('names the version and devices behind each hash it asks to choose', async () => {
    const content = (content_hash: string, version: string, count: number) => ({
      content_hash,
      versions: [version],
      device_count: count,
      device: count === 1 ? 'dddddddd' : null,
      last_seen_at: new Date().toISOString(),
    });
    api = mockApi({
      routes: [
        page({ hashes: [hash, old], approval: null }),
        {
          path: approvals + route(key) + '/current-hashes',
          body: {
            content_hashes: [hash, old],
            contents: [content(hash, '1.4.0', 3), content(old, '1.5.0', 1)],
          },
        },
      ],
    });
    const root = await dialog();
    const files = root.querySelector('extension-files')!.shadowRoot!;
    await waitUntil(() =>
      files.textContent!.includes('Version 1.4.0 · 3 devices')
    );
    await click(root, 'Pin');
    const choices = [...root.querySelectorAll('.hash-choice')].map(
      (choice) => choice.textContent!
    );
    expect(choices).to.have.length(2);
    expect(choices[0])
      .to.contain('Version 1.4.0 · 3 devices')
      .and.contain(hash);
    expect(choices[1])
      .to.contain('Version 1.5.0 · Device dddddddd')
      .and.contain(old);
  });
  it('says why Review is grey and brings the required box into view', async () => {
    api = mockApi({
      routes: [
        page({
          hashes: [hash, old],
          files: [{ ...reported.files[0], verification: 'unverified' }],
        }),
      ],
    });
    const root = await dialog();
    const missing = (): HTMLElement | null => root.querySelector('.missing');
    expect(missing()).to.equal(null);
    await click(root, 'Pin');
    expect(missing()!.textContent!.trim()).to.equal('Choose one hash first');
    expect(button(root, 'Review').hasAttribute('disabled')).to.equal(true);
    const radio = root.querySelector<HTMLInputElement>('.hash-choice input')!;
    await waitUntil(() => root.activeElement === radio);
    radio.click();
    await waitUntil(
      () =>
        missing()!.textContent!.trim() === 'Accept the listed hashes first' &&
        root.activeElement?.matches('.accept')
    );
    const box = root.querySelector('sl-checkbox.accept')!;
    (root.querySelector('sl-button') as HTMLElement).focus();
    missing()!.click();
    await waitUntil(() => root.activeElement === box);
    box.checked = true;
    box.dispatchEvent(new CustomEvent('sl-change'));
    await nextFrame();
    expect(missing()).to.equal(null);
    expect(button(root, 'Review').hasAttribute('disabled')).to.equal(false);
  });
  it('stops on an Inbox hash that left the inventory', async () => {
    api = mockApi({ routes: [page()] });
    const selected = {
      ...key,
      review_id: 'item',
      content_hash: old,
      revision: 3,
    };
    const root = await dialog([selected]);
    expect(root.textContent).to.contain('Return to Inbox');
    expect(find(root, 'Approve')).to.equal(undefined);
  });
  it('distinguishes a scoped refusal from a later runtime result', async () => {
    api = mockApi({ routes: [page({ scoped_refusal: true, runtime: true })] });
    const root = await dialog();
    expect(root.textContent).to.contain('Refuse until approved');
    expect(root.textContent).to.contain('No later call confirmed');
    expect(root.textContent).not.to.contain('needs an active check');
  });
  it('keeps the assigned review when mixed bytes need individual inspection', async () => {
    api = mockApi({ routes: [page({ hashes: [hash, old] })] });
    const selected = { ...key, review_id: 'item', content_hash: hash };
    const root = await dialog([selected, second]);
    const link = root.querySelector<HTMLAnchorElement>('a[href*="review=1"]')!;
    const url = new URL(link.href);
    expect(url.pathname).to.equal(inventory + route(key));
    expect(url.searchParams.get('reviewId')).to.equal('item');
    expect(url.searchParams.get('hash')).to.equal(hash);
  });
  it('keeps an unfinished Inbox review scoped across close and reopen', async () => {
    api = mockApi({ routes: [page({ hashes: [hash, old] })] });
    const query = new URLSearchParams({ review: '1', reviewId: 'item', hash });
    history.replaceState(
      history.state,
      '',
      inventory + route(key) + '?' + query
    );
    const el = await fixture(
      html`<extension-definition
        .session=${session}
        .identity=${key}
      ></extension-definition>`
    );
    const root = el.shadowRoot!;
    const review = () =>
      root.querySelector<ExtensionBulkReview>('extension-bulk-review');
    await waitUntil(() => !!review());
    review()!.dispatchEvent(new CustomEvent('review-close'));
    await nextFrame();
    expect(new URL(location.href).searchParams.get('reviewId')).to.equal(
      'item'
    );
    await waitUntil(() => !!root.querySelector('#review:not([disabled])'));
    await click(root, 'Review decision');
    await waitUntil(() => !!review());
    expect(review()!.selection).to.deep.equal([
      { ...key, review_id: 'item', content_hash: hash },
    ]);
  });
  it('shows full impact and limits before options, reads text only on demand and retains previous pins explicitly', async () => {
    api = mockApi({
      routes: [
        page(),
        {
          method: 'PUT',
          path: approvals + route(key),
          body: { ...receipt, pins: [...receipt.pins, { content_hash: old }] },
        },
      ],
    });
    const root = await dialog();
    expect(root.textContent).to.contain('6 machines');
    expect(root.textContent).to.contain('Machine unknown');
    expect(root.textContent!.indexOf('Runtime')).to.be.lessThan(
      root.textContent!.indexOf('Approve')
    );
    expect(
      root.querySelector('extension-files')?.shadowRoot?.textContent
    ).to.contain(hash);
    expect(api.callsTo(/extension-content/)).to.have.length(0);
    expect(root.querySelector('[aria-pressed=true]')).to.equal(null);
    await click(root, 'Approve');
    const retain = root.querySelector('sl-checkbox')!;
    retain.checked = true;
    retain.dispatchEvent(new CustomEvent('sl-change'));
    await nextFrame();
    await click(root, 'Review');
    expect(root.textContent).to.contain(old);
    expect(api.callsTo(approvals + route(key), 'PUT')).to.have.length(0);
    await click(root, 'Back');
    expect(root.querySelector('sl-checkbox')?.checked).to.equal(true);
    await click(root, 'Review');
    let saved = 0,
      sentKey: unknown;
    root.host.addEventListener('decisions-saved', (e: Event) => {
      saved++;
      sentKey = (e as CustomEvent<{ key?: string }[]>).detail[0]?.key;
    });
    const save = button(root, 'Save decision');
    save.click();
    save.click();
    await waitUntil(() => !!find(root, 'Done'));
    expect(saved).to.equal(1);
    const writes = api.callsTo(approvals + route(key), 'PUT');
    expect(writes).to.have.length(1);
    expect(writes[0].body).to.deep.include({
      hashes: [hash],
      keep_existing_pins: true,
      expected_revision: 3,
      evidence_revision: reported.evidence_revision,
    });
    // The saved event names the request key, so a host can read its receipt.
    expect(sentKey)
      .to.be.a('string')
      .and.equal(
        (writes[0].body as { idempotency_key: string }).idempotency_key
      );
    expect(root.textContent).to.contain('Revision 4');
  });
  it('keeps initial inventory available for optional review without a warning', async () => {
    const base = page().body as (call: RecordedCall) => unknown;
    api = mockApi({
      routes: [
        {
          path: directory,
          body: (call: RecordedCall) =>
            new URLSearchParams(call.search).get('state') === 'waiting'
              ? { matched: 0, total: 18, installations: 0, reported_only: 0 }
              : base(call),
        },
      ],
    });
    const el = await fixture(
      html`<extension-directory
        .session=${session}
        address=${inventory}
      ></extension-directory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('.notice.quiet'));
    expect(root.querySelector('aside.notice')).to.be.null;
    expect(find(root, 'Review discoveries')).to.be.undefined;
    expect(root.textContent).not.to.contain('Review all');
    await click(root, 'Select to review');
    expect(find(root, 'Review selected')).to.exist;
    const initial = { approval: null, needs_decision: false } as Review;
    expect(decisionLabel(initial)).to.equal('Undecided');
    expect(decisionLabel({ ...initial, needs_decision: true })).to.equal(
      'Needs review'
    );
  });

  it('approves everything that waits in one review, and leaves mixed content out', async () => {
    const third = { ...key, extension_id: 'third' };
    const saved = (item: Key) => ({
      ...item,
      status: 'saved',
      result: { ...receipt, ...item },
    });
    api = mockApi({
      routes: [
        {
          path: directory,
          body: (call: RecordedCall) => {
            const q = new URLSearchParams(call.search);
            const base = page().body as (c: RecordedCall) => unknown;
            if (q.has('freeze')) {
              expect(q.get('state')).to.equal('waiting');
              return {
                items: [key, second, third].map((item) => ({
                  ...item,
                  id: item.extension_id,
                  decidable: true,
                  revision: 3,
                })),
              };
            }
            const body = base(call) as Record<string, unknown>;
            return q.get('view') === 'review' &&
              q.get('extension_id') === 'third'
              ? { ...body, hashes: [hash, old] }
              : body;
          },
        },
        {
          path: approvals + '/bulk',
          method: 'POST',
          body: { items: [saved(key), saved(second)] },
        },
      ],
    });
    const el = await fixture(
      html`<extension-directory
        .session=${session}
        address=${inventory}
      ></extension-directory>`
    );
    await waitUntil(() => !!find(el.shadowRoot!, 'Review all 212 together'));
    // Agents and Devices count the first part only, so the strip names both.
    const strip = el.shadowRoot!.querySelector('.notice')!;
    expect(strip.textContent!.replace(/\s+/g, ' ')).to.contain(
      '212 extensions need a decision: 211 on devices, 1 seen only in reports.'
    );
    expect(
      [...strip.querySelectorAll('span a')].map((a) => a.getAttribute('href'))
    ).to.deep.equal([
      inventory + '?state=waiting_on_devices',
      inventory + '?state=waiting_reported',
    ]);
    await click(el.shadowRoot!, 'Review all 212 together');
    await waitUntil(() =>
      el
        .shadowRoot!.querySelector('extension-bulk-review')
        ?.shadowRoot?.textContent?.includes('2 selected · 1 excluded')
    );
    const review = el.shadowRoot!.querySelector(
      'extension-bulk-review'
    )!.shadowRoot!;
    // Everything is on the first page, the one left out included.
    const items = [...review.querySelectorAll('extension-summary')];
    expect(items).to.have.length(3);
    await nextFrame();
    expect(items.map((item) => item.shadowRoot!.textContent).join()).to.contain(
      'Mixed or unreadable content'
    );
    expect(items[0].shadowRoot!.querySelector('short-hash')).to.exist;
    // Nothing is decided for the person.
    expect(review.querySelector('[aria-pressed=true]')).to.equal(null);
    expect(review.querySelector('[data-undecided]')).to.exist;
    expect(button(review, 'Select a decision').hasAttribute('disabled')).to.be
      .true;
    await click(review, 'Approve');
    expect(find(review, 'Next definition')).to.equal(undefined);
    await click(review, 'Review');
    expect(api.callsTo(approvals + '/bulk')).to.have.length(0);
    expect(review.querySelector('[data-total]')!.textContent).to.match(
      /2\s+extensions will be\s+approved/
    );
    expect(review.textContent).to.contain('1 is not included');
    await click(review, 'Approve 2');
    await waitUntil(() => !!find(review, 'Done'));
    expect(review.querySelector('[data-total]')!.textContent).to.contain(
      '2 approved'
    );
    const { decisions } = api.callsTo(approvals + '/bulk')[0].body as {
      decisions: { extension_id: string; decision: Record<string, unknown> }[];
    };
    expect(decisions.map((d) => d.extension_id)).to.deep.equal([
      'lookup',
      'second',
    ]);
    expect(decisions[0].decision).to.deep.include({
      approval_state: 'approved',
      expected_revision: 3,
      evidence_revision: reported.evidence_revision,
      hashes: [hash],
    });
  });
  it('offers no shared review to a person who may not decide', async () => {
    session.permissions = ['view_agents'];
    api = mockApi({ routes: [page()] });
    const el = await fixture(
      html`<extension-directory
        .session=${session}
        address=${inventory}
      ></extension-directory>`
    );
    await waitUntil(() => el.shadowRoot!.textContent!.includes('50 of 212'));
    expect(el.shadowRoot!.textContent).not.to.contain('together');
  });
  it('requires a reason for a name exception and hides pinning when there are no bytes', async () => {
    api = mockApi({
      routes: [
        page({
          extension_kind: 'mcp_server',
          hashes: [],
          files: [],
          missing_hashes: 6,
          approval: null,
        }),
      ],
    });
    const root = await dialog([{ ...key, extension_kind: 'mcp_server' }]);
    expect(find(root, 'Pin')).to.equal(undefined);
    expect(find(root, 'Approve')).to.equal(undefined);
    await click(root, 'Any version');
    expect(button(root, 'Review').hasAttribute('disabled')).to.equal(true);
    const note = root.querySelector('sl-textarea')!;
    note.value = 'Reviewed publisher';
    note.dispatchEvent(new CustomEvent('sl-input'));
    await nextFrame();
    await click(root, 'Review');
    expect(root.textContent).to.contain('future versions');
    session.cache.dispose();
    await nextFrame();
    expect(root.querySelector('sl-textarea')).to.equal(null);
    expect(root.textContent).not.to.contain('Reviewed publisher');
    expect(root.textContent).not.to.contain('Workspace');
  });
  it('rolls back a conflict, refreshes the draft and keeps the reason for the refusal visible', async () => {
    api = mockApi({
      routes: [
        page(),
        { path: approvals + route(key), method: 'PUT', status: 409 },
      ],
    });
    const root = await dialog();
    let saved = false,
      refresh = false;
    root.host.addEventListener('decisions-saved', () => (saved = true));
    root.host.addEventListener('decision-uncertain', () => (refresh = true));
    await click(root, 'Deny');
    await click(root, 'Review');
    await click(root, 'Save decision');
    expect(refresh).to.equal(true);
    expect(saved).to.equal(false);
    expect(root.textContent).to.contain('Nothing was saved');
    await click(root, 'Check fields again');
    expect(api.callsTo(directory)).to.have.length(2);
    expect(root.querySelector('[aria-pressed=true]')).to.equal(null);
  });
  it('keeps only conflicts through a second retry and never replays a saved identity', async () => {
    api = mockApi({
      routes: [
        page(),
        {
          path: approvals + '/bulk',
          method: 'POST',
          body: {
            items: [
              { ...key, status: 'saved', result: receipt },
              { ...second, status: 'conflicted' },
            ],
          },
        },
      ],
    });
    const root = await dialog([key, second]);
    expect(find(root, 'Approve')).to.equal(undefined);
    await click(root, 'Next definition');
    await click(root, 'Approve');
    await click(root, 'Review');
    await click(root, 'Save decision');
    await click(root, 'Review conflicts only');
    expect(
      api
        .callsTo(directory)
        .filter((c) => c.search.includes('extension_id=lookup'))
    ).to.have.length(1);
    await click(root, 'Deny');
    await click(root, 'Review');
    await click(root, 'Save decision');
    await click(root, 'Check fields again');
    const writes = api.callsTo(approvals + '/bulk');
    expect(
      (writes[1].body as { decisions: unknown[] }).decisions
    ).to.have.length(1);
    expect(
      api
        .callsTo(directory)
        .filter((c) => c.search.includes('extension_id=lookup'))
    ).to.have.length(1);
  });
  it('withholds disclosure and writes from a viewer, and clears cached evidence on loss of access', async () => {
    session.permissions = ['view_agents'];
    api = mockApi({ routes: [page()] });
    const root = await dialog();
    expect(
      root.querySelector('extension-files')?.shadowRoot?.querySelector('button')
    ).to.equal(null);
    expect(find(root, 'Approve')).to.equal(undefined);
    session.cache.dispose();
    await nextFrame();
    expect(root.querySelector('extension-files')).to.equal(null);
    expect(root.textContent).to.contain('cannot save');
  });
  it('keeps the active Agents header for the pressed frame before swapping the list', async () => {
    history.replaceState(history.state, '', '/console/agents');
    setNewConsoleForTest(true);
    setConsoleSession(session);
    api = mockApi({ routes: [page()] });
    const el = await fixture<import('../views/authed/agents-view').AgentsView>(
      html`<agents-view></agents-view>`
    );
    let painted = false;
    const leaving = el.onBeforeLeave({ pathname: inventory });
    requestAnimationFrame(() => {
      painted = true;
    });
    await leaving;
    expect(painted).to.equal(true);
  });

  it('replaces the host skeleton with an explanation on a revoked directory read', async () => {
    history.replaceState(history.state, '', inventory);
    setNewConsoleForTest(true);
    setConsoleSession(session);
    api = mockApi({ routes: [{ path: directory, status: 403 }] });
    const el = await fixture(html`<agents-view></agents-view>`);
    await waitUntil(() => !!el.shadowRoot?.querySelector('[role=alert]'));
    expect(el.shadowRoot?.textContent).to.contain('cannot review discoveries');
    expect(el.shadowRoot?.querySelector('extension-inventory')).to.equal(null);
  });

  it('refuses even a metadata read without permission', async () => {
    session.permissions = [];
    api = mockApi();
    const root = await dialog();
    expect(api.callsTo(directory)).to.have.length(0);
    expect(root.textContent).to.contain('cannot save');
  });
  it('links failed writes only to fingerprint evidence and never infers a missing machine', async () => {
    const displayHostname = 'host.example.com';
    api = mockApi({
      routes: [
        page(),
        {
          path: '/api/v1/agents/discovery-summary',
          body: {
            failed: 1,
            missing: 1,
            failed_device: 'b'.repeat(64),
            missing_device: displayHostname,
          },
        },
      ],
    });
    const el = await fixture(
      html`<extension-directory
        .session=${session}
        address=${inventory}
      ></extension-directory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() =>
      root.querySelector('.notice')?.textContent?.includes('1 missing report')
    );
    expect(root.querySelectorAll('.notice')).to.have.length(1);
    const notice = root.querySelector('.notice')!;
    const links = [...notice.querySelectorAll('a')];
    const expected = [
      inventory + '?state=waiting_on_devices',
      inventory + '?state=waiting_reported',
      '/console/agents/extensions/claude_code/skill/lookup?review=1',
      '/console/devices/' + 'b'.repeat(64) + '?tab=evidence',
    ];
    expect(links.map((link) => link.getAttribute('href'))).to.deep.equal(
      expected
    );
    for (const [index, link] of links.entries()) {
      const url = new URL(link.href);
      expect(url.origin).to.equal(location.origin);
      expect(url.href).to.equal(location.origin + expected[index]);
    }
    expect(notice.textContent).to.contain('1 missing report');
    expect(notice.outerHTML).not.to.contain(displayHostname);
    expect(root.querySelector('sl-menu-item[value=types]')).to.exist;
    expect(root.querySelector('sl-menu-item[value=approval]')).to.exist;
  });
  it('pins the directory view without search text or a device fingerprint', async () => {
    setNewConsoleForTest(true);
    setConsoleSession(session);
    api = mockApi({ routes: [page()] });
    const address =
      inventory +
      '?view=decisions&state=legacy&source_kind=git&query=private&sort=-devices';
    const el = await fixture(
      html`<extension-directory
        .session=${session}
        address=${address}
      ></extension-directory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.textContent?.includes('50 of 212'));
    const control =
      root.querySelector<import('./pin-view').PinView>('pin-view');
    expect(control?.pin?.href).to.equal(
      '/console/agents/extensions?sort=-devices&source_kind=git&state=legacy&view=decisions'
    );
  });
  it('agrees definitions and installations with one and several', async () => {
    const count = async (
      matched: number,
      installations: number,
      rows: number
    ): Promise<string> => {
      api?.restore();
      api = mockApi({
        routes: [
          {
            path: directory,
            body: ({ search }: RecordedCall) =>
              new URLSearchParams(search).has('count')
                ? { matched, total: matched, installations, reported_only: 0 }
                : {
                    items: Array.from({ length: rows }, (_, i) => ({
                      ...key,
                      id: 'row' + i,
                      name: 'Lookup ' + i,
                      decidable: true,
                      revision: 3,
                      effective_state: 'unknown',
                      device_count: 1,
                      installations: 1,
                    })),
                    nextCursor: null,
                  },
          },
        ],
      });
      const el = await fixture(
        html`<extension-directory
          .session=${session}
          address=${inventory}
        ></extension-directory>`
      );
      const root = el.shadowRoot!;
      await waitUntil(
        () => root.querySelector('.bar .count small'),
        `count for ${matched}`
      );
      const text = root
        .querySelector('.bar .count')!
        .textContent!.replace(/\s+/g, ' ')
        .trim();
      el.remove();
      session.cache.dispose();
      session = {
        ...session,
        cache: new ConsoleReadCache(session.cache.scope),
      };
      return text;
    };
    expect(await count(1, 1, 1)).to.equal('1 of 1 definition 1 installation');
    expect(await count(3, 4, 3)).to.equal('3 of 3 definitions 4 installations');
  });
  it('places the list once no notice can still arrive above it', async () => {
    setConsoleSession(session);
    const settings = Promise.withResolvers<Response>();
    const rows = Promise.withResolvers<void>();
    api = mockApi({ routes: [page()] });
    const serve = window.fetch;
    const asked: string[] = [];
    window.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const { pathname } = new URL(String(input), location.origin);
      asked.push(pathname);
      if (/extension-(content|inventory)\/settings$/.test(pathname))
        return settings.promise.then((r) => r.clone());
      if (pathname === directory) await rows.promise;
      return serve(input, init);
    }) as typeof fetch;
    try {
      const el = await fixture(
        html`<extension-directory
          .session=${session}
          address=${inventory}
        ></extension-directory>`
      );
      const root = el.shadowRoot!;
      const list = () => root.querySelector('tool-directory-list');
      await waitUntil(() => asked.some((path) => path.endsWith('/settings')));
      await nextFrame();
      expect(!!list()).to.equal(false);
      // A failed setting has no notice to show, so it holds nothing back.
      settings.resolve(new Response('{}', { status: 500 }));
      await waitUntil(() => !!list());
      expect(root.textContent).not.to.contain('50 of 212');
      rows.resolve();
      await waitUntil(() => !!root.textContent?.includes('50 of 212'));
    } finally {
      window.fetch = serve;
    }
  });
  it('names each decision with the same word in the directory and on the agent', async () => {
    const states = [
      ['unknown', 'Undecided'],
      ['content_changed', 'Content changed'],
      ['content_unverified', 'Unverified'],
      ['unapproved', 'Denied'],
    ];
    const items = states.map(([effective_state], i) => ({
      ...key,
      id: 'row' + i,
      name: 'Lookup ' + i,
      decidable: true,
      revision: 3,
      effective_state,
      device_count: 1,
      installations: 1,
    }));
    api = mockApi({
      routes: [
        {
          path: directory,
          body: ({ search }: RecordedCall) =>
            search.includes('count=true')
              ? { matched: 4, total: 4, installations: 4, reported_only: 0 }
              : { items, nextCursor: null },
        },
      ],
    });
    const el = await fixture(
      html`<div style="height: 900px">
        <extension-directory
          .session=${session}
          address=${inventory}
        ></extension-directory>
        <extension-context
          .session=${session}
          agentId="agent"
        ></extension-context>
      </div>`
    );
    const words = (tag: string): string[] => {
      const list = el
        .querySelector(tag)!
        .shadowRoot!.querySelector('tool-directory-list');
      return [...(list?.shadowRoot?.querySelectorAll('.data') ?? [])].map(
        (r) => r.textContent ?? ''
      );
    };
    for (const tag of ['extension-directory', 'extension-context']) {
      await waitUntil(() => words(tag).length === 4, tag);
      words(tag).forEach((text, i) => expect(text).to.contain(states[i][1]));
    }
  });
  it('holds rows back that arrive before the notices are known', async () => {
    setConsoleSession(session);
    const settings = Promise.withResolvers<void>();
    api = mockApi({ routes: [page()] });
    const serve = window.fetch;
    let answered = false;
    window.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const { pathname } = new URL(String(input), location.origin);
      if (pathname.endsWith('/extension-content/settings')) {
        await settings.promise;
        return new Response('{}', { status: 500 });
      }
      if (pathname.endsWith('/extension-inventory/settings')) {
        await settings.promise;
        return new Response(JSON.stringify({ collect_enabled: false }), {
          headers: { 'Content-Type': 'application/json' },
        });
      }
      const response = await serve(input, init);
      if (pathname === directory) answered = true;
      return response;
    }) as typeof fetch;
    try {
      const el = await fixture<ExtensionDirectory>(
        html`<extension-directory
          .session=${session}
          address=${inventory}
        ></extension-directory>`
      );
      const root = el.shadowRoot!;
      const list = () => root.querySelector('tool-directory-list');
      await waitUntil(() => answered && el['directory']?.pager.ready);
      await el.updateComplete;
      expect(!!list()).to.equal(false);
      settings.resolve();
      await waitUntil(() => !!list());
      // The notice came with the list, not after it.
      expect(root.textContent).to.contain('Collection is off');
    } finally {
      window.fetch = serve;
    }
  });
  it('renders only the visible page window, counts independently and drops hidden selections on a filter change', async () => {
    api = mockApi({ routes: [page()] });
    const el = await fixture(
      html`<extension-directory
        .session=${session}
        address=${inventory}
      ></extension-directory>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.textContent?.includes('50 of 212'));
    expect(
      api.callsTo(directory).some((c) => c.search.includes('count=true'))
    ).to.equal(true);
    const list = root.querySelector('tool-directory-list')!.shadowRoot!;
    expect(list.querySelectorAll('.data').length).to.be.lessThan(50);
    root
      .querySelector('sl-menu')!
      .dispatchEvent(
        new CustomEvent('sl-select', { detail: { item: { value: 'select' } } })
      );
    await click(root, 'Select all matching');
    await waitUntil(
      () => !!root.textContent?.includes('1 selected · 1 excluded')
    );
    const risk = root.querySelector('inventory-risk-check')!;
    expect(risk.shadowRoot!.textContent).to.contain('Check selected for risks');
    expect(
      (risk as HTMLElement & { selection: Key[] }).selection
    ).to.deep.equal([key]);
    await click(root, 'Group by kind');
    await waitUntil(() => !!root.textContent?.includes('1 group'));
    expect(root.textContent).to.contain('0 selected');
    expect(risk.shadowRoot!.textContent).to.contain(
      'Check inventory for risks'
    );
    session.cache.dispose();
    await nextFrame();
    expect(root.querySelector('tool-directory-list')).to.equal(null);
  });
  it('rejects a preflight for a different identity before offering a decision', async () => {
    api = mockApi({ routes: [page({ agent_kind: 'different' })] });
    const root = await dialog();
    expect(root.textContent).to.contain('Could not load');
    expect(find(root, 'Approve')).to.equal(undefined);
  });
  it('confirms denial while retaining dormant pins and clearing the version constraint', async () => {
    api = mockApi({
      routes: [
        page({ approval: { ...reported.approval, version_constraint: '1.4' } }),
        {
          path: approvals + route(key),
          method: 'PUT',
          body: {
            ...receipt,
            approval_state: 'unapproved',
            content_scope: null,
            pins: reported.approval.pins,
          },
        },
      ],
    });
    const root = await dialog();
    await click(root, 'Deny');
    await click(root, 'Review');
    await click(root, 'Save decision');
    await waitUntil(() => !!find(root, 'Done'));
    expect(api.callsTo(approvals + route(key), 'PUT')[0].body).to.deep.include({
      approval_state: 'unapproved',
      version_constraint: null,
      hashes: [],
    });
  });
  it('does not count the same returned pin twice when keeping an older one', async () => {
    api = mockApi({
      routes: [
        page(),
        {
          path: approvals + route(key),
          method: 'PUT',
          body: { ...receipt, pins: [...receipt.pins, ...receipt.pins] },
        },
      ],
    });
    const root = await dialog();
    await click(root, 'Approve');
    const retain = root.querySelector('sl-checkbox')!;
    retain.checked = true;
    retain.dispatchEvent(new CustomEvent('sl-change'));
    await nextFrame();
    await click(root, 'Review');
    await click(root, 'Save decision');
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).to.contain('could not be confirmed');
    expect(find(root, 'Done')).to.equal(undefined);
  });
  for (const [field, change] of Object.entries({
    identity: second,
    constraint: { version_constraint: '2.0' },
    history: { previous_hashes: [] },
    pin: { pins: [{ content_hash: old }] },
    reason: { note: 'Changed reason' },
  })) {
    it(`rejects a receipt with the wrong ${field} even at the expected revision`, async () => {
      api = mockApi({
        routes: [
          page(),
          {
            path: approvals + route(key),
            method: 'PUT',
            body: { ...receipt, ...change },
          },
        ],
      });
      const root = await dialog();
      await click(root, 'Approve');
      await click(root, 'Review');
      await click(root, 'Save decision');
      await waitUntil(
        () => !!root.querySelector('[role=alert]') || !!find(root, 'Done')
      );
      expect(root.textContent).to.contain('could not be confirmed');
      expect(find(root, 'Done')).to.equal(undefined);
    });
  }
  it('leaves mixed and withheld definitions for individual review', async () => {
    api = mockApi({
      routes: [
        page({
          hashes: [hash, old],
          files: [
            {
              content_hash: hash,
              stored_count: 0,
              withheld_count: 2,
              verification: 'none',
            },
          ],
        }),
      ],
    });
    const root = await dialog([key, second]);
    await click(root, 'Next definition');
    expect(root.textContent).to.contain('0 selected · 2 excluded');
    expect(find(root, 'Approve')).to.equal(undefined);
    expect(
      root.querySelector('extension-files')?.shadowRoot?.textContent
    ).to.contain('2 withheld');
  });
  it('distinguishes a delivery before the decision from a later receipt', () => {
    const r = {
      current: true,
      decided_at: '2026-01-02T00:00:00Z',
      delivery_at: '2026-01-01T00:00:00Z',
    } as Installation;
    expect(delivery(r)).to.equal('Receipt predates decision');
    expect(delivery({ ...r, delivery_at: '2026-01-03T00:00:00Z' })).to.equal(
      'Current settings'
    );
    expect(
      delivery({ ...r, current: false, delivery: 'not_delivered' })
    ).to.equal('Write failed');
  });
  it('labels an administrator receipt and never reads a missing source as not loaded', () => {
    const r = {
      current: true,
      delivery: 'delivered',
      receipt_source: 'manual',
    } as Installation;
    expect(delivery(r)).to.equal('Current settings, reported manually');
    expect(delivery({ ...r, receipt_source: 'runner' })).to.equal(
      'Current settings'
    );
    const installed = { load_state: 'enabled' } as Installation;
    expect(
      loadEvidence({ ...installed, load_evidence: 'unavailable' })
    ).to.equal('Authenticated load evidence unavailable');
    expect(loadEvidence({ ...installed, load_evidence: 'none' })).to.equal(
      'Installed but not loaded at this observation'
    );
    expect(
      loadEvidence({
        ...installed,
        load_evidence: 'linked',
        direct: '2026-01-03T00:00:00Z',
      })
    ).to.contain('Direct load');
  });
  it('separates receipt facts and keeps the disclosure reachable inside the windowed list', async () => {
    const row = {
      ...key,
      id: 'report',
      fingerprint: '1'.repeat(64),
      current: true,
      delivery: 'delivered',
      receipt_source: 'manual',
      load_evidence: 'unavailable',
      source_kind: 'local',
      enabled: true,
      last_seen_at: '2026-01-03T00:00:00Z',
    };
    api = mockApi({
      routes: [
        {
          path: directory,
          body: ({ search }: RecordedCall) =>
            new URLSearchParams(search).has('count')
              ? { matched: 1, total: 1 }
              : { items: [row], nextCursor: null },
        },
      ],
    });
    const el = await fixture(
      html`<extension-reports
        .session=${session}
        .filters=${{ ...key, view: 'installations' }}
      ></extension-reports>`
    );
    const table = () =>
      el.shadowRoot?.querySelector('tool-directory-list')?.shadowRoot;
    await waitUntil(() => !!table()?.querySelector('summary'));
    const summary = table()!.querySelector('summary')!;
    summary.click();
    expect(table()!.textContent).to.contain('Reported by an administrator');
    expect(table()!.textContent).to.contain(
      'Authenticated load evidence unavailable'
    );
    expect(
      getComputedStyle(table()!.querySelector('details code')!).display
    ).to.equal('block');
    expect(summary.getBoundingClientRect().height).to.be.at.least(32);
  });

  it('keeps content collection behind its own permission and shows the deletion consequence before any write', async () => {
    const settings = '/api/v1/account/extension-content/settings';
    api = mockApi({
      routes: [
        {
          path: settings,
          body: {
            collect_enabled: true,
            stored_contents: 2,
            retention_days: 90,
          },
        },
        {
          path: '/api/v1/account/extension-inventory/settings',
          body: { collect_enabled: true },
        },
      ],
    });
    session.permissions = ['view_agents', 'manage_policies'];
    const el = await fixture(
      html`<extension-collection-settings
        .session=${session}
      ></extension-collection-settings>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelectorAll('sl-switch').length === 2);
    const [inventory, content] = root.querySelectorAll('sl-switch');
    expect(inventory.disabled).to.equal(true);
    content.dispatchEvent(new CustomEvent('sl-change'));
    await nextFrame();
    expect(root.textContent).to.contain('Delete all 2 stored definitions');
    await click(root, 'Cancel');
    expect(api.callsTo(settings, 'PUT')).to.have.length(0);
  });
  it('encodes an id as a single segment and preserves device filters and fragments on review', async () => {
    expect(route({ ...key, extension_id: 'scope/name' })).to.equal(
      '/claude_code/skill/scope%2Fname'
    );
    history.replaceState(
      history.state,
      '',
      inventory + route(key) + '?device=test#reports'
    );
    api = mockApi({ routes: [page()] });
    const el = await fixture(
      html`<extension-definition
        .session=${session}
        .identity=${key}
      ></extension-definition>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('extension-files'));
    await click(root, 'Review decision');
    expect(location.search).to.contain('device=test&review=1');
    expect(location.hash).to.equal('#reports');
    root
      .querySelector('extension-bulk-review')!
      .dispatchEvent(new CustomEvent('review-close'));
    await nextFrame();
    await waitUntil(() => root.activeElement?.id === 'review');
    expect(location.search).to.equal('?device=test');
  });
});
