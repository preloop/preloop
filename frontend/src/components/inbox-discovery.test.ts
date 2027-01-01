import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import type { InboxRow } from '../console-inbox-item';
import type { InboxDiscovery } from './inbox-discovery';
import './inbox-discovery';

function discovery(evidence: Record<string, unknown> = {}): InboxRow {
  return {
    id: 'discovery:codex:skill:review-notes',
    kind: 'discoveries',
    priority: 3,
    deadline: null,
    requested_at: new Date().toISOString(),
    decided_at: null,
    revision: 'sha256:one',
    eligible: true,
    title: 'Codex loaded a new skill',
    detail: 'review-notes · 2 devices',
    evidence: {
      agent_kind: 'codex',
      extension_kind: 'skill',
      extension_id: 'review-notes',
      name: 'Review notes',
      versions: ['1.2.0'],
      sources: ['file'],
      devices: 2,
      device_refs: ['laptop-a', 'laptop-b'],
      approval_state: 'unknown',
      effective_state: 'unknown',
      content_hashes: [{ content_hash: 'sha256:one', count: 2 }],
      last_seen_at: new Date().toISOString(),
      ...evidence,
    },
    case_id: null,
    fingerprint: null,
    state: 'waiting',
  };
}

describe('inbox-discovery', () => {
  const mount = (row: InboxRow) =>
    fixture<InboxDiscovery>(
      html`<inbox-discovery .row=${row}></inbox-discovery>`
    );
  const scope = (permissions: string[] | null = null) =>
    setConsoleSession({
      enabled: true,
      permissions,
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
  beforeEach(() => scope());
  afterEach(() => setConsoleSession(null));
  for (const kind of ['skill', 'plugin', 'mcp_server', 'hook']) {
    it(`shows the reported scope for a ${kind}`, async () => {
      const el = await mount(discovery({ extension_kind: kind }));
      const text = el.shadowRoot!.textContent!;
      expect(text).to.contain('2 devices');
      expect(text).to.contain('laptop-a, laptop-b');
      expect(text).to.contain('1.2.0');
      expect(text).to.contain('Codex');
    });
  }

  it('requires a current inventory preview before accepting exact versions', async () => {
    const row = discovery({
      extension_kind: 'inventory',
      review_id: 'first',
      inventory_count: 2,
    });
    const el = await mount(row);
    const root = el.shadowRoot!;
    expect(root.textContent).to.contain('Review inventory');
    expect(root.textContent).not.to.contain('Approve all');
    const original = window.fetch;
    localStorage.setItem('accessToken', 'synthetic');
    const calls: RequestInit[] = [];
    try {
      window.fetch = async (_, options) => {
        calls.push(options ?? {});
        return Response.json(
          options?.method === 'POST'
            ? { approved: 2 }
            : {
                token: 'preview',
                items: ['Example', 'Other'].map((name) => ({
                  name,
                  extension_kind: 'skill',
                  extension_id: name,
                  versions: ['1.0'],
                  ready: true,
                  devices: 1,
                  blocked: false,
                  check: { status: 'unchecked' },
                  text: { state: 'none' },
                  sources: ['local'],
                })),
              }
        );
      };
      root.querySelector('sl-button')!.click();
      await waitUntil(() => root.textContent!.includes('Approve all 2'));
      expect(root.textContent).to.contain('Example');
      expect(root.textContent).to.contain('Other');
      root.querySelectorAll('sl-button')[1].click();
      await waitUntil(() => root.textContent!.includes('Approved 2'));
      expect(JSON.parse(String(calls[1].body))).to.deep.equal({
        token: 'preview',
      });
    } finally {
      window.fetch = original;
      localStorage.removeItem('accessToken');
    }
  });

  it('shows a nameless device as a short hash to copy', async () => {
    const device = 'ab12cd34'.repeat(8);
    const el = await mount(
      discovery({
        device_refs: ['laptop-a', device],
      })
    );
    const hashes = [...el.shadowRoot!.querySelectorAll('short-hash')];
    await Promise.all(hashes.map((hash) => hash.updateComplete));
    expect(
      hashes.map((hash) =>
        hash.shadowRoot!.querySelector('code')!.textContent!.trim()
      )
    ).to.deep.equal(['ab12cd34']);
    expect(
      hashes.map(
        (hash) => hash.shadowRoot!.querySelector('sl-copy-button')!.value
      )
    ).to.deep.equal([device]);
    expect(el.shadowRoot!.textContent).to.contain('laptop-a');
    expect(el.shadowRoot!.textContent).not.to.contain(device);
  });

  it('focuses review first and falls back to details for readers', async () => {
    const row = discovery({
      effective_state: 'content_changed',
      review_id: 'r1',
      content_hash: 'sha256:one',
    });
    const reviewer = await mount(row);
    expect(reviewer.focusDecision()).to.equal(true);
    expect(reviewer.shadowRoot!.activeElement).to.equal(
      reviewer.shadowRoot!.querySelector('.decide a')
    );
    scope(['view_agents']);
    const reader = await mount(row);
    expect(reader.focusDecision()).to.equal(true);
    expect(reader.shadowRoot!.activeElement).to.equal(
      reader.shadowRoot!.querySelector('.links a')
    );
    const incomplete = await mount(discovery({ extension_id: '' }));
    expect(incomplete.focusDecision()).to.equal(false);
  });

  it('routes one encoded identity with the original review and hash', async () => {
    const el = await mount(
      discovery({
        extension_id: 'a b?#',
        review_id: 'r1',
        content_hash: 'sha256:one',
      })
    );
    expect(
      el.shadowRoot!.querySelector('.decide a')?.getAttribute('href')
    ).to.equal(
      '/console/agents/extensions/codex/skill/a%20b%3F%23?review=1&reviewId=r1&hash=sha256%3Aone'
    );
    expect(
      el.shadowRoot!.querySelector('.links a')?.getAttribute('href')
    ).to.equal(
      '/console/agents/extensions/codex/skill/a%20b%3F%23?reviewId=r1&hash=sha256%3Aone'
    );
    expect(el.shadowRoot!.querySelector('sl-button')).to.equal(null);
  });
  it('keeps type decisions separate from enrollment or a name approval', async () => {
    const el = await mount(
      discovery({ extension_kind: 'agent', review_id: 'r2' })
    );
    expect(
      el.shadowRoot!.querySelector('.decide a')?.getAttribute('href')
    ).to.equal('/console/agents?reviewType=codex&reviewId=r2');
  });
  it('keeps withdrawn, incomplete and read-only items out of review', async () => {
    for (const r of [
      { ...discovery(), eligible: false },
      discovery({ evidence_only: true }),
      discovery({ extension_id: '' }),
    ]) {
      const el = await mount(r);
      expect(el.shadowRoot!.querySelector('.decide')).not.to.exist;
    }
    scope(['view_agents']);
    expect((await mount(discovery())).shadowRoot!.querySelector('.decide')).not
      .to.exist;
  });
  it('sends an assignment to exact device evidence', async () => {
    const fp = 'f'.repeat(64);
    const el = await mount(
      discovery({ extension_kind: 'device', fingerprint: fp, reason: 'failed' })
    );
    expect(el.shadowRoot!.querySelector('a')?.getAttribute('href')).to.equal(
      '/console/devices/' + fp + '?tab=evidence'
    );
  });
  it('says that it changed since the approved version, and when', async () => {
    const el = await mount(
      discovery({
        effective_state: 'content_changed',
        change: 'changed',
        changed_at: '2026-01-03T10:00:00Z',
        pin_count: 1,
      })
    );
    const text = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.match(/Changed .+ since the approved version/);
    expect(text).to.contain('1 approved version');
    expect(
      el
        .shadowRoot!.querySelector('time[title^="Changed"]')!
        .getAttribute('datetime')
    ).to.equal('2026-01-03T10:00:00Z');
  });
  it('distinguishes a denial from a pin', async () => {
    const el = await mount(
      discovery({
        approval_state: 'unapproved',
        effective_state: 'content_changed',
      })
    );
    expect(el.shadowRoot!.textContent!.replace(/\s+/g, ' ')).to.match(
      /Changed .+ since it was denied/
    );
  });

  describe('compact on Home', () => {
    const compact = (row: InboxRow) =>
      fixture<InboxDiscovery>(
        html`<inbox-discovery compact .row=${row}></inbox-discovery>`
      );

    it('keeps every reported fact on one meta line in plain words', async () => {
      const el = await compact(discovery({ pin_count: 1 }));
      const meta = el
        .shadowRoot!.querySelector('.meta')!
        .textContent!.replace(/\s+/g, ' ');
      for (const fact of [
        'Skill for Codex',
        '2 devices: laptop-a, laptop-b',
        'Version 1.2.0',
        'file',
        '1 approved version',
        'last seen',
      ])
        expect(meta).to.contain(fact);
      expect(meta).not.to.contain('codex ·');
      // The reporters are said once on Home, not as a sentence and a list.
      expect(meta).not.to.contain('Reported by');
      expect(meta.match(/2 devices/g)).to.have.length(1);
      expect(el.shadowRoot!.querySelector('dl')).to.equal(null);
    });

    it('uses the same review link from Home', async () => {
      const el = await compact(discovery());
      expect(
        el.shadowRoot!.querySelector('.decide a')?.getAttribute('href')
      ).to.contain('review=1');
    });
    it('stays a short row with the actions at the right on wide', async () => {
      const el = await fixture<InboxDiscovery>(
        html`<inbox-discovery
          compact
          style="width: 1100px"
          .row=${discovery()}
        ></inbox-discovery>`
      );
      await el.updateComplete;
      const actions = el.shadowRoot!.querySelector<HTMLElement>('.actions')!;
      const meta = el.shadowRoot!.querySelector<HTMLElement>('.meta')!;
      expect(actions.getBoundingClientRect().left).to.be.greaterThan(
        meta.getBoundingClientRect().right - 1
      );
      expect(el.offsetHeight).to.be.below(80);
    });
    it('keeps the links beside the facts on a tablet column', async () => {
      const el = await fixture<InboxDiscovery>(
        html`<inbox-discovery
          compact
          style="width: 680px"
          .row=${discovery({ review_id: 'r1' })}
        ></inbox-discovery>`
      );
      await el.updateComplete;
      const actions = el.shadowRoot!.querySelector<HTMLElement>('.actions')!;
      const meta = el.shadowRoot!.querySelector<HTMLElement>('.meta')!;
      expect(actions.getBoundingClientRect().left).to.be.greaterThan(
        meta.getBoundingClientRect().right - 1
      );
      expect(el.shadowRoot!.querySelector('.links a')).to.exist;
      expect(el.shadowRoot!.querySelector('.decide a')).to.exist;
    });
    it('stacks a phone row as facts, then one line of links', async () => {
      const el = await fixture<InboxDiscovery>(
        html`<inbox-discovery
          compact
          style="width: 326px"
          .row=${discovery({ review_id: 'r1', people: 2 })}
        ></inbox-discovery>`
      );
      await el.updateComplete;
      const root = el.shadowRoot!;
      const meta = root.querySelector<HTMLElement>('.meta')!;
      const open = root.querySelector<HTMLElement>('.links a')!;
      const review = root.querySelector<HTMLElement>('.decide a')!;
      // Every fact stays; only the order of words is shorter.
      for (const fact of ['2 devices, 2 people: laptop-a, laptop-b', '1.2.0'])
        expect(meta.textContent!.replace(/\s+/g, ' ')).to.contain(fact);
      expect(open.getBoundingClientRect().top).to.be.at.least(
        meta.getBoundingClientRect().bottom - 1
      );
      // One line of links, review last in focus order and visually primary.
      expect(
        Math.abs(
          open.getBoundingClientRect().top - review.getBoundingClientRect().top
        )
      ).to.be.below(2);
      expect(getComputedStyle(review).fontWeight).to.equal('600');
      expect(
        open.compareDocumentPosition(review) & Node.DOCUMENT_POSITION_FOLLOWING
      ).to.be.ok;
    });
  });
});
