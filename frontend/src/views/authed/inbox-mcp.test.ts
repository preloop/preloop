import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  INBOX_CHANGED_EVENT,
  inboxWaiting,
  refreshInboxCount,
  type InboxRow,
} from '../../console-inbox-item';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import type { MCPFinding } from '../../mcp-findings-api';
import type { InboxView } from './inbox-view';
import './inbox-view';
import '../../components/inbox-needs-you';

const finding: MCPFinding = {
  id: 'report-1',
  server_id: 'registry-1',
  registry_revision: '10',
  evidence_class: 'observed_call',
  source: 'preloop_mcp_dispatch',
  approval_state: 'unknown',
  state: 'open',
  first_seen_at: '2026-01-02T03:04:05Z',
  last_seen_at: '2026-01-02T03:04:06Z',
  ignored_until: null,
  agent_id: null,
  person_id: null,
  limitation: 'Only completed calls are visible.',
};

const registered: InboxRow = {
  id: 'mcp:' + finding.id,
  kind: 'failures',
  title: 'Review a server',
  detail: 'Routed call',
  evidence: { source: 'mcp', finding },
  eligible: true,
  priority: 4,
  deadline: null,
  requested_at: finding.first_seen_at,
  revision: '1',
  case_id: null,
  decided_at: null,
  state: 'waiting',
  fingerprint: null,
};

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('Linked server evidence in the shared Inbox', () => {
  let cache: ConsoleReadCache;
  let permissions: string[];
  let source: () => Response | Promise<Response>;
  let enabled: boolean;
  let items: InboxRow[];
  let reads: number;
  let counts: number;
  let partial: boolean;
  let writes: string[];
  const mount = async (search = '?item=mcp%3Areport-1') => {
    setConsoleSession({ enabled: true, permissions, cache });
    const view = await fixture<InboxView>(
      html`<inbox-view
        .location=${{ pathname: '/console/inbox', search }}
      ></inbox-view>`
    );
    await waitUntil(() => view.shadowRoot!.querySelector('article, .empty'));
    return view;
  };
  const notices = (view: InboxView) =>
    view.shadowRoot!.querySelectorAll('inbox-notice');
  const words = (view: InboxView) =>
    view.shadowRoot!.textContent!.replace(/\s+/g, ' ');
  const evidence = (view: InboxView) =>
    notices(view)[0]?.shadowRoot?.textContent?.replace(/\s+/g, ' ') ?? '';

  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    cache = new ConsoleReadCache({
      account: 'account',
      scope: 'self',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    permissions = ['view_mcp_findings'];
    enabled = true;
    items = [];
    reads = 0;
    counts = 0;
    partial = false;
    writes = [];
    source = () =>
      json({ items: [finding], limit: 500, possibly_truncated: false });
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      const path = new URL(String(url), location.origin).pathname;
      if (path.endsWith('/features'))
        return json({ features: { mcp_findings: enabled } });
      if (path.endsWith('/mcp-findings')) {
        reads++;
        return source();
      }
      if (init?.method === 'POST') writes.push(path);
      if (path.endsWith('/inbox/count')) {
        counts++;
        return json({
          partial,
          waiting: items.length,
          mine: 0,
          decided: 0,
          by_kind: { failures: items.length },
        });
      }
      if (path.endsWith('/inbox')) return json({ items, next_cursor: null });
      return json({ items: [] });
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    invalidateApiCaches();
    localStorage.clear();
  });

  it('does not promote routine inventory or ask for it on ordinary visits', async () => {
    const view = await mount('');
    expect(reads).to.equal(0);
    expect(notices(view)).to.be.empty;
    expect(words(view)).to.contain('Nothing is waiting');
  });

  for (const reason of ['feature', 'permission']) {
    it(`never requests evidence without the ${reason}`, async () => {
      enabled = reason !== 'feature';
      if (reason === 'permission') permissions = ['approve_mcp_servers'];
      const view = await mount();
      await nextFrame();
      expect(reads).to.equal(0);
      expect(notices(view)).to.be.empty;
      expect(words(view)).to.match(/unavailable|access/i);
    });
  }

  it('uses the single registered row, including its decision restriction', async () => {
    permissions.push('approve_mcp_servers', 'ignore_mcp_findings');
    items = [{ ...registered, eligible: false }];
    const view = await mount();
    await waitUntil(() => evidence(view).includes(finding.server_id));
    expect(notices(view)).to.have.length(1);
    expect(reads).to.equal(0);
    expect(words(view)).to.include('1 waiting');
    expect(evidence(view)).not.to.match(/Approve inventory|Ignore for/);
  });

  it('distinguishes a clipped result from an empty result and a failed read', async () => {
    let finish!: (response: Response) => void;
    source = () => new Promise((resolve) => (finish = resolve));
    const view = await mount();
    await waitUntil(() => reads === 1);
    expect(
      view.shadowRoot!.querySelector(
        '[aria-label="Server finding"][aria-busy="true"]'
      )
    ).to.exist;
    finish(json({}, 503));
    await waitUntil(() =>
      words(view).includes('Could not load the server finding')
    );
    source = () => json({ items: [], limit: 500, possibly_truncated: true });
    view
      .shadowRoot!.querySelector<HTMLElement>(
        '[aria-label="Server finding"] sl-button'
      )!
      .click();
    await waitUntil(() => words(view).includes('500'));
    expect(words(view)).not.to.include('No server findings');
    source = () => json({ items: [], limit: 500, possibly_truncated: false });
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    await waitUntil(() => words(view).includes('No server findings'));
  });

  for (const state of ['ignored', 'resolved'] as const) {
    it(`names a linked ${state} finding without offering another decision`, async () => {
      permissions.push('approve_mcp_servers', 'ignore_mcp_findings');
      source = () =>
        json({
          items: [
            { ...finding, state },
            { ...finding, id: 'other' },
          ],
          limit: 500,
          possibly_truncated: true,
        });
      const view = await mount();
      await waitUntil(() => evidence(view).includes(finding.server_id));
      expect(evidence(view).toLowerCase()).to.include(state);
      expect(evidence(view)).not.to.match(/Approve inventory|Ignore for/);
      expect(words(view)).to.include('500');
      expect(words(view)).to.include('Nothing is waiting');
    });
  }

  it('discards late evidence on a same-view link change and on loss of scope', async () => {
    let finish!: (response: Response) => void;
    source = () => new Promise((resolve) => (finish = resolve));
    const view = await mount();
    await waitUntil(() => reads === 1);
    source = () =>
      json({ items: [{ ...finding, id: 'other', server_id: 'second' }] });
    view.location = { pathname: '/console/inbox', search: '?item=mcp:other' };
    await waitUntil(() => evidence(view).includes('second'));
    finish(json({ items: [finding] }));
    await nextFrame();
    expect(evidence(view)).not.to.include(finding.server_id);
    cache.dispose();
    await nextFrame();
    expect(notices(view)).to.be.empty;
  });

  const confirm = () =>
    document
      .querySelector('confirm-dialog')
      ?.shadowRoot?.querySelector<HTMLElement>(
        '[data-testid="confirm-dialog-confirm"]'
      );

  it('keeps the existing ignore scope and reloads the settled target after saving', async () => {
    permissions.push('ignore_mcp_findings');
    const view = await mount();
    await waitUntil(() => evidence(view).includes('Ignore for'));
    notices(view)[0]
      .shadowRoot!.querySelector<HTMLElement>('sl-button')!
      .click();
    await waitUntil(confirm);
    source = () => json({ items: [{ ...finding, state: 'ignored' }] });
    confirm()!.click();
    await waitUntil(() => evidence(view).includes('Ignored'));
    expect(writes).to.eql(['/api/v1/mcp-findings/report-1/ignore']);
    expect(inboxWaiting()).to.equal(0);
    expect(evidence(view)).not.to.include('Ignore for 7 days');
  });

  it('does not reattach a late result to another access revision', async () => {
    let finish!: (response: Response) => void;
    source = () => new Promise((resolve) => (finish = resolve));
    const view = await mount();
    await waitUntil(() => reads === 1);
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        ...cache.scope,
        accessRevision: '2',
      }),
    });
    finish(json({ items: [finding] }));
    await nextFrame();
    expect(notices(view)).to.be.empty;
    expect(words(view)).not.to.include(finding.server_id);
    expect(inboxWaiting()).to.equal(undefined);
  });

  it('shows a missing plugin without retrying a broken route or inventing a finding', async () => {
    source = () => json({}, 404);
    const view = await mount();
    await waitUntil(() => words(view).includes('unavailable'));
    expect(notices(view)).to.be.empty;
    expect(reads).to.equal(1);
  });

  it('shares one count for an advisory-only person and clears Home on access loss', async () => {
    items = [registered];
    partial = true;
    setConsoleSession({ enabled: true, permissions, cache });
    const home = await fixture(html`<inbox-needs-you></inbox-needs-you>`);
    const count = () => home.shadowRoot!.querySelector('.count')?.textContent;
    await waitUntil(() => count()?.includes('At least 1 waiting'));
    expect(counts).to.equal(1);
    expect(inboxWaiting()).to.equal(1);
    expect(reads).to.equal(0);
    const notice = home.shadowRoot!.querySelector('inbox-notice')!;
    await notice.updateComplete;
    expect(notice.shadowRoot!.textContent).to.include(finding.server_id);
    expect(notice.shadowRoot!.querySelector('sl-button')).not.to.exist;
    partial = false;
    await refreshInboxCount();
    await nextFrame();
    expect(count()).to.equal('1 waiting');
    cache.dispose();
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    await nextFrame();
    expect(count()).to.equal(undefined);
    expect(home.shadowRoot!.querySelector('inbox-notice')).not.to.exist;
    expect(counts).to.equal(2);
  });

  it('revokes evidence on a forbidden refresh, even during confirmation', async () => {
    permissions.push('ignore_mcp_findings');
    const view = await mount();
    await waitUntil(() => evidence(view).includes('Ignore for'));
    expect(evidence(view)).not.to.include('Approve inventory');
    notices(view)[0]
      .shadowRoot!.querySelector<HTMLElement>('sl-button')!
      .click();
    await waitUntil(confirm);
    source = () => json({}, 403);
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
    await nextFrame();
    confirm()!.click();
    await nextFrame();
    expect(writes).to.be.empty;
    expect(notices(view)).to.be.empty;
    expect(words(view)).to.match(/access/i);
  });
});
