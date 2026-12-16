import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { invalidateApiCaches } from '../api';
import './agent-plan';

const row = {
  id: 'flow',
  target: 'Review',
  effect: 'Pause',
  method: 'PUT',
  last_run: null,
  held: false,
  rule: 'Account rules',
  outcome: 'pending',
  changes: [{ field: 'is_enabled', before: true, after: false }],
};
function plan(extra: Record<string, unknown> = {}) {
  return {
    id: 'one',
    conversation_id: 'thread',
    digest: 'a'.repeat(64),
    condition: 'Idle for 30 days',
    created_at: new Date().toISOString(),
    expires_at: new Date(Date.now() + 600000).toISOString(),
    status: 'preview',
    effect: 'Pause',
    source: 'api.each()',
    items: [row],
    total: 1,
    held: 0,
    ...extra,
  };
}
function response(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}
describe('Frozen changes in the agent panel', () => {
  let cache: ConsoleReadCache;
  let read: (url: string) => Promise<Response>;
  let post: (body: unknown) => Promise<Response>;
  let writes: unknown[];
  beforeEach(() => {
    localStorage.setItem('accessToken', 'local-only');
    cache = new ConsoleReadCache({
      account: 'test',
      scope: 'own',
      person: 'one',
      effectivePerson: 'one',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    writes = [];
    read = async () => response(plan());
    post = async () => response({ id: 'one', digest: plan().digest });
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if (init?.method === 'POST') {
        const data = JSON.parse(String(init.body));
        writes.push(data);
        return post(data);
      }
      return read(String(input));
    });
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.clear();
    invalidateApiCaches();
  });
  async function mount(): Promise<ShadowRoot> {
    const el = await fixture<HTMLElement>(
      html`<agent-plan
        plan-id="one"
        conversation-id="thread"
        can-audit
      ></agent-plan>`
    );
    return el.shadowRoot!;
  }
  it('reserves the review, expands code as text only and renders every generic difference', async () => {
    let finish!: (r: Response) => void;
    read = () => new Promise((resolve) => (finish = resolve));
    const root = await mount();
    expect(root.querySelector('[aria-busy=true]')).to.exist;
    finish(
      response(
        plan({
          effect: 'Change',
          source: '<button>Approve</button>',
          items: [
            {
              ...row,
              effect: 'Change',
              method: 'PATCH',
              changes: [
                {
                  field: 'description',
                  before: 'Weekdays',
                  after: 'Every day',
                },
                { field: 'labels', before: ['A'], after: ['B'] },
              ],
            },
          ],
        })
      )
    );
    await waitUntil(() => !!root.querySelector('summary'));
    expect(root.querySelector('details')!.open).to.equal(false);
    root.querySelector('summary')!.click();
    expect(root.querySelector('pre')!.textContent).to.contain('<button>');
    expect(root.querySelector('pre button')).to.equal(null);
    expect(root.textContent).to.include('PATCH');
    expect(root.querySelectorAll('dd')).to.have.length(4);
    expect(writes).to.have.length(0);
  });
  it('pages only six of 200 changes and restores focus on the next page', async () => {
    read = async (url) => {
      const offset = Number(
        new URL(url, location.href).searchParams.get('offset')
      );
      return response(
        plan({
          total: 200,
          items: Array.from({ length: 6 }, (_, i) => ({
            ...row,
            target: 'Flow ' + (i + offset),
          })),
        })
      );
    };
    const root = await mount();
    await waitUntil(() => !!root.querySelector('article'));
    expect(root.querySelectorAll('article')).to.have.length(6);
    root
      .querySelectorAll('nav button')[1]
      .dispatchEvent(new MouseEvent('click'));
    await waitUntil(() => !!root.textContent?.includes('Flow 11'));
    expect(root.activeElement?.tagName).to.equal('H3');
    expect(writes).to.have.length(0);
  });
  it('binds a single click to the digest, then re-reads the held decision and denies the batch', async () => {
    const root = await mount();
    await waitUntil(() => !!root.querySelector('footer sl-button'));
    read = async () =>
      response(
        plan({
          held: 1,
          status: 'awaiting',
          review: { revision: 'b'.repeat(64), workflow: false, samples: [] },
        })
      );
    const button = root.querySelector<HTMLElement>('footer sl-button')!;
    button.click();
    button.click();
    await waitUntil(() => !!root.textContent?.includes('Deny'));
    expect(writes).to.deep.equal([{ action: 'apply', digest: plan().digest }]);
    const reason = root.querySelector<HTMLInputElement>('input')!;
    reason.value = 'Review separately';
    reason.dispatchEvent(new Event('input'));
    read = async () =>
      response(plan({ status: 'denied', decision_audit_id: 'declined' }));
    root.querySelectorAll<HTMLElement>('footer sl-button')[1].click();
    await waitUntil(() => !!root.textContent?.includes('No changes were made'));
    expect(writes[1]).to.deep.equal({
      action: 'deny',
      reason: 'Review separately',
      revision: 'b'.repeat(64),
      digest: plan().digest,
    });
    expect(root.querySelector('footer')).to.equal(null);
  });
  it('binds custom examples to the reviewed batch, never a standalone hold', async () => {
    read = async () =>
      response(
        plan({
          status: 'awaiting',
          held: 1,
          review: {
            revision: 'c'.repeat(64),
            workflow: false,
            samples: [
              {
                preview: {
                  subject: { kind: 'invitee', id: 'guest@example.com' },
                  invitee: { team_ids: [] },
                  samples: [],
                },
              },
            ],
          },
        })
      );
    const root = await mount();
    await waitUntil(() => !!root.querySelector('effective-access-preview'));
    const control = root.querySelector(
      'effective-access-preview'
    ) as HTMLElement & { heldReview: unknown };
    expect(control.heldReview).to.deep.equal({
      plan: true,
      request_id: 'one',
      digest: plan().digest,
      revision: 'c'.repeat(64),
    });
    control.dispatchEvent(new CustomEvent('preview-denied'));
    await nextFrame();
    expect(root.querySelector('article,button,sl-button')).to.equal(null);
    expect(writes).to.have.length(0);
  });
  it('rejects a response missing a before value', async () => {
    read = async () =>
      response(
        plan({
          items: [{ ...row, changes: [{ field: 'name', after: 'New' }] }],
        })
      );
    const root = await mount();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('footer')).to.equal(null);
  });
  it('keeps independent approvals separate', async () => {
    read = async () =>
      response(
        plan({
          status: 'awaiting',
          review: { revision: 'b'.repeat(64), workflow: true, samples: [] },
        })
      );
    const root = await mount();
    await waitUntil(() => !!root.textContent?.includes('Deny'));
    expect(root.querySelectorAll('footer sl-button')).to.have.length(1);
    expect(root.textContent).to.contain('independent approval');
  });
  it('rechecks the independent case by read and uses only the fresh owner revision', async () => {
    const id = '11111111-2222-4333-8444-555555555555';
    let ready = false;
    read = async () =>
      response(
        plan({
          status: 'awaiting',
          held: 1,
          items: [{ ...row, held: true }],
          review: {
            revision: (ready ? 'c' : 'b').repeat(64),
            samples: [],
            workflow: !ready,
            workflow_status: ready ? 'approved' : 'waiting',
            cases: [id],
          },
        })
      );
    const root = await mount();
    await waitUntil(() => !!root.querySelector('footer button'));
    expect(root.querySelector('a')?.getAttribute('href')).to.equal(
      '/console/approvals/' + id
    );
    expect(root.querySelector('footer [variant=primary]')).to.equal(null);
    ready = true;
    root.querySelector<HTMLButtonElement>('footer button')!.click();
    await waitUntil(() => !!root.querySelector('footer [variant=primary]'));
    expect(root.textContent).to.contain('Independent approval verified');
    expect(writes).to.have.length(0);
    expect(root.activeElement?.tagName).to.equal('H3');
    root.querySelector<HTMLElement>('footer [variant=primary]')!.click();
    await waitUntil(() => writes.length === 1);
    expect(writes).to.deep.equal([
      { action: 'approve', digest: plan().digest, revision: 'c'.repeat(64) },
    ]);
  });

  it('keeps an unavailable workflow blocked, with denial and no invented case', async () => {
    read = async () =>
      response(
        plan({
          status: 'awaiting',
          held: 1,
          review: {
            revision: 'c'.repeat(64),
            samples: [],
            workflow: true,
            workflow_status: 'unavailable',
            cases: [],
          },
        })
      );
    const root = await mount();
    await waitUntil(() => !!root.textContent?.includes('Deny'));
    expect(root.textContent).to.include('cannot verify');
    expect(
      root.querySelector('[variant=primary],a[href*="approvals"]')
    ).to.equal(null);
    expect(writes).to.have.length(0);
  });

  it('discards an old independent review after a failed or revoked refresh', async () => {
    read = async () =>
      response(
        plan({
          status: 'awaiting',
          held: 1,
          review: {
            revision: 'c'.repeat(64),
            samples: [],
            workflow: true,
            workflow_status: 'waiting',
            cases: [],
          },
        })
      );
    const root = await mount();
    await waitUntil(() => !!root.querySelector('footer button'));
    read = async () => response({}, 503);
    root.querySelector<HTMLButtonElement>('footer button')!.click();
    await waitUntil(() => !!root.querySelector('[role=alert] button'));
    expect(root.querySelector('footer')).to.equal(null);
    read = async () => response({}, 403);
    root.querySelector<HTMLButtonElement>('[role=alert] button')!.click();
    await waitUntil(() => !root.querySelector('article'));
    expect(root.activeElement?.getAttribute('role')).to.equal('alert');
    expect(root.querySelector('button,sl-button')).to.equal(null);
    expect(writes).to.have.length(0);
  });

  it('refuses inconsistent workflow state or an untrusted case path', async () => {
    read = async () =>
      response(
        plan({
          status: 'awaiting',
          held: 1,
          review: {
            revision: 'c'.repeat(64),
            samples: [],
            workflow: false,
            workflow_status: 'waiting',
            cases: ['../other'],
          },
        })
      );
    const root = await mount();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('footer,a')).to.equal(null);
  });

  it('drops delayed results when access is lost', async () => {
    let finish!: (r: Response) => void;
    read = () => new Promise((resolve) => (finish = resolve));
    const root = await mount();
    cache.dispose();
    finish(response(plan({ condition: 'Private selection' })));
    await nextFrame();
    expect(root.textContent).not.to.include('Private selection');
    expect(root.querySelector('button,sl-button')).to.equal(null);
  });
  it('never retries a write when a receipt is lost', async () => {
    const root = await mount();
    await waitUntil(() => !!root.querySelector('footer sl-button'));
    post = async () => response({}, 503);
    root.querySelector<HTMLElement>('footer sl-button')!.click();
    await waitUntil(() => !!root.querySelector('[role=alert] button'));
    read = async () => response(plan({ status: 'unknown', applied: 0 }));
    root.querySelector<HTMLButtonElement>('button')!.click();
    await waitUntil(() => !!root.textContent?.includes('Unknown'));
    expect(writes).to.have.length(1);
    expect(root.querySelector('footer')).to.equal(null);
  });
  for (const status of [403, 404]) {
    it('does not retry a restricted read ' + status, async () => {
      read = async () => response({}, status);
      const root = await mount();
      await waitUntil(() => !!root.querySelector('[role=alert]'));
      expect(root.querySelector('button,sl-button')).to.equal(null);
    });
  }
});
