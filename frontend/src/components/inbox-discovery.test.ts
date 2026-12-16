import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { resetInboxCountForTest, type InboxRow } from '../console-inbox-item';
import type { InboxDiscovery } from './inbox-discovery';
import { discoveryConsequence } from './inbox-discovery';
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

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('inbox-discovery', () => {
  const writes: Array<{ url: string; body: Record<string, unknown> }> = [];
  let status = 200;

  const mount = (row: InboxRow) =>
    fixture<InboxDiscovery>(
      html`<inbox-discovery .row=${row}></inbox-discovery>`
    );
  const click = async (el: InboxDiscovery, label: string) => {
    Array.from(el.shadowRoot!.querySelectorAll<HTMLElement>('sl-button'))
      .find((b) => b.textContent!.trim() === label)!
      .click();
    await el.updateComplete;
  };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    writes.length = 0;
    status = 200;
    resetInboxCountForTest();
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      if (init?.method === 'PUT') {
        writes.push({ url, body: JSON.parse(String(init.body)) });
        return json({ approval_state: 'approved' }, status);
      }
      if (url.includes('/console/inbox/count'))
        return json({ waiting: 1, decided: 0, mine: 0, by_kind: {} });
      return json({}, 404);
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  for (const kind of ['skill', 'plugin', 'mcp_server', 'hook']) {
    it(`shows the reported scope for a ${kind}`, async () => {
      const el = await mount(discovery({ extension_kind: kind }));
      const text = el.shadowRoot!.textContent!;
      expect(text).to.contain('2 devices');
      expect(text).to.contain('laptop-a, laptop-b');
      expect(text).to.contain('1.2.0');
      expect(text).to.contain('codex');
    });
  }

  it('names the consequence and affected devices before saving', async () => {
    const el = await mount(discovery());
    await click(el, 'Pin this version');
    expect(writes).to.have.length(0);
    expect(el.shadowRoot!.querySelector('p')!.textContent).to.contain(
      'Only this version will be allowed on matching devices after delivery. 2 devices reported it.'
    );
    await click(el, 'Save');
    await waitUntil(() => writes.length === 1);
    expect(writes[0].url).to.contain(
      '/agents/extension-approvals/codex/skill/review-notes'
    );
    expect(writes[0].body).to.include({
      approval_state: 'approved',
      content_scope: 'exact',
    });
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Saved. Waiting for the device.')
    );
  });

  it('cancels before saving and denies through the shared writer', async () => {
    const el = await mount(discovery());
    await click(el, 'Deny');
    await click(el, 'Cancel');
    expect(writes).to.have.length(0);
    await click(el, 'Deny');
    await click(el, 'Save');
    await waitUntil(() => writes.length === 1);
    expect(writes[0].body.approval_state).to.equal('unapproved');
  });

  it('warns that content changed outside the pin', async () => {
    const el = await mount(
      discovery({ effective_state: 'content_changed', pin_count: 1 })
    );
    expect(el.shadowRoot!.textContent).to.contain(
      'Content changed outside its pin'
    );
    expect(el.shadowRoot!.textContent).to.contain('1 pinned version');
  });

  it('decides a pending agent type through agent approvals', async () => {
    const el = await mount(
      discovery({
        extension_kind: 'agent',
        agent_kind: 'claude_code',
        devices: 1,
      })
    );
    await click(el, 'Approve');
    expect(el.shadowRoot!.querySelector('p')!.textContent).to.contain(
      'Approving allows this agent type on 1 device after delivery.'
    );
    await click(el, 'Save');
    await waitUntil(() => writes.length === 1);
    expect(writes[0].url).to.contain('/agents/agent-approvals/claude_code');
  });

  it('keeps the choice and says why when the save fails', async () => {
    status = 403;
    const el = await mount(discovery());
    await click(el, 'Approve');
    await click(el, 'Save');
    await waitUntil(() => el.shadowRoot!.querySelector('[role="alert"]'));
    expect(
      el.shadowRoot!.querySelector('[role="alert"]')!.textContent
    ).to.contain('permission');
    expect(el.shadowRoot!.textContent).not.to.contain('Saved.');
  });

  it('words each consequence', () => {
    const evidence = discovery().evidence as never;
    expect(discoveryConsequence(evidence, 'approve')).to.contain(
      'in any version on 2 devices'
    );
    expect(discoveryConsequence(evidence, 'deny')).to.contain(
      'Denying blocks Review notes'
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
        'Reported by 2 devices',
        'laptop-a, laptop-b',
        'Version 1.2.0',
        'file',
        '1 pinned version',
        'last seen',
      ])
        expect(meta).to.contain(fact);
      expect(meta).not.to.contain('codex ·');
      expect(el.shadowRoot!.querySelector('dl')).to.equal(null);
    });

    it('reads link, then Deny, then Approve, and still confirms before saving', async () => {
      const el = await compact(discovery());
      const actions = el.shadowRoot!.querySelector('.actions')!;
      expect(
        Array.from(actions.querySelectorAll('a, sl-button')).map((c) =>
          c.textContent!.trim()
        )
      ).to.deep.equal([
        'Open in Agents',
        'Pin this version',
        'Deny',
        'Approve',
      ]);
      await click(el, 'Approve');
      expect(writes).to.have.length(0);
      expect(el.shadowRoot!.querySelector('.what')!.textContent).to.contain(
        'Approving allows Review notes in any version on 2 devices'
      );
      await click(el, 'Save');
      await waitUntil(() => writes.length === 1);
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
  });
});
