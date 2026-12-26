import { expect, fixture, html, oneEvent, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  dismissConsequence,
  dismissInboxItems,
  dismissSummary,
  type DismissResult,
} from '../console-inbox-dismiss';
import type { InboxRow } from '../console-inbox-item';
import { workerRow } from '../test-helpers/worker-row';
import type { InboxDecidedDetail } from './inbox-decision';
import './inbox-dismiss';
import type { InboxDismiss } from './inbox-dismiss';
import './inbox-earlier';
import type { InboxEarlier } from './inbox-earlier';

const worker = (n: number, extra: Partial<InboxRow> = {}): InboxRow =>
  workerRow({}, { id: `worker:spawn-${n}`, can_dismiss: true, ...extra });
const call = (n: number, state = 'waiting'): InboxRow =>
  ({
    ...worker(n),
    id: `approval:req-${n}`,
    kind: 'approvals',
    revision: 'pending:0:1',
    evidence: {},
    asker: { state, session_id: null, since: null },
  }) as InboxRow;

describe('dismissing Inbox items', () => {
  let result: DismissResult | number;
  let by: string | null;
  let sent: { id: string; revision: string }[][];
  let earlier: InboxRow[];
  let restored: string[];

  const json = (data: unknown, status = 200) =>
    new Response(JSON.stringify(data), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    result = 'dismissed';
    by = null;
    sent = [];
    earlier = [];
    restored = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/inbox/dismiss')) {
        const { items } = JSON.parse(String(init!.body));
        sent.push(items);
        if (typeof result === 'number') return json({ detail: 'no' }, result);
        return json({
          scope: 'account',
          results: items.map(({ id }: { id: string }) => ({
            id,
            result,
            by,
            can_restore: result === 'dismissed' && id.startsWith('worker:'),
          })),
        });
      }
      if (url.pathname.includes('/attention/dismissals/')) {
        restored.push(`${init!.method} ${url.pathname.split('/').pop()}`);
        return json({});
      }
      if (url.searchParams.get('group') === 'earlier')
        return json({ items: earlier, next_cursor: null });
      return json({});
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    document.querySelector('confirm-dialog')?.remove();
  });

  const mount = (row: InboxRow) =>
    fixture<InboxDismiss>(html`<inbox-dismiss .row=${row}></inbox-dismiss>`);
  const press = (el: InboxDismiss) =>
    el.shadowRoot!.querySelector<HTMLElement>('[data-dismiss]')!.click();
  const alert = (el: InboxDismiss) =>
    el.shadowRoot!.querySelector('[role="alert"]')?.textContent;

  it('shows nothing where the server does not allow it', async () => {
    const el = await mount(worker(1, { can_dismiss: undefined }));
    expect(el.shadowRoot!.querySelector('sl-button')).to.equal(null);
  });

  it('closes a request as it was shown, without Undo', async () => {
    const el = await mount(call(1));
    setTimeout(() => press(el));
    const { detail } = (await oneEvent(
      el,
      'inbox-decided'
    )) as CustomEvent<InboxDecidedDetail>;
    expect(sent).to.deep.equal([
      [{ id: 'approval:req-1', revision: 'pending:0:1' }],
    ]);
    expect(detail.text).to.equal('Dismissed. Nothing was started.');
    expect(detail.href).to.equal('/console/approvals/req-1');
    expect(detail.undo).to.equal(undefined);
  });

  it('hides a worker item with Undo', async () => {
    const el = await mount(worker(1));
    setTimeout(() => press(el));
    const { detail } = (await oneEvent(
      el,
      'inbox-decided'
    )) as CustomEvent<InboxDecidedDetail>;
    await detail.undo!();
    expect(decodeURIComponent(restored[0])).to.equal('DELETE worker:spawn-1');
  });

  it('names who was first', async () => {
    result = 'already_decided';
    by = 'Jane Doe';
    const el = await mount(call(1));
    setTimeout(() => press(el));
    const { detail } = (await oneEvent(
      el,
      'inbox-decided'
    )) as CustomEvent<InboxDecidedDetail>;
    expect(detail.text).to.equal(
      'Already closed by Jane Doe. Your Dismiss changed nothing.'
    );
  });

  for (const [outcome, text] of [
    ['changed', 'It was not dismissed'],
    ['forbidden', 'You may not dismiss'],
    [403, 'You may not dismiss'],
    [502, 'Could not confirm it'],
  ] as const)
    it(`keeps the row and says why after ${outcome}`, async () => {
      result = outcome;
      const el = await mount(call(1));
      let left = false;
      el.addEventListener('inbox-decided', () => (left = true));
      press(el);
      await waitUntil(() => alert(el));
      expect(alert(el)).to.contain(text);
      expect(left).to.equal(false);
    });

  it('ignores a press on a row that has just moved', async () => {
    const el = await mount(call(1));
    el.movedAt = performance.now();
    await el.dismiss();
    await el.updateComplete;
    expect(alert(el)).to.contain('The list moved');
    expect(sent).to.deep.equal([]);
  });

  it('sends a large selection in parts the server takes', async () => {
    const rows = Array.from({ length: 450 }, (_, n) => worker(n));
    const results = await dismissInboxItems(rows);
    expect(sent.map((part) => part.length)).to.deep.equal([200, 200, 50]);
    expect(results.length).to.equal(450);
  });

  it('says before a bulk dismissal what it affects', () => {
    const text = dismissConsequence([call(1), call(2, 'ended'), worker(3)]);
    expect(text).to.contain('2 requests close without a decision.');
    expect(text).to.contain('1 caller still waits');
    expect(text).to.contain('1 worker item leaves the Inbox of everyone');
    expect(text).to.contain('Nothing is started.');
    expect(text).to.contain('A closed request cannot be reopened.');
    expect(dismissConsequence([call(1, 'ended')])).to.contain(
      'No caller waits'
    );
    // Not known is not said to be nobody.
    expect(dismissConsequence([call(1, 'unknown')])).not.to.contain('aller');
    expect(dismissConsequence([worker(1)])).not.to.contain('reopened');
  });

  it('counts every kind of outcome', () => {
    const outcome = (kind: DismissResult) => ({
      id: kind,
      result: kind,
      by: null,
      can_restore: false,
    });
    expect(
      dismissSummary([
        outcome('dismissed'),
        outcome('already_decided'),
        outcome('changed'),
        outcome('forbidden'),
      ])
    ).to.equal(
      'Dismissed 1. Nothing was started. 1 had already been closed. ' +
        '1 changed since you read it and was not dismissed. ' +
        '1 is not yours to dismiss.'
    );
  });

  describe('Earlier', () => {
    const settled = (n: number, text: string) =>
      worker(n, { settled: { reason: 'old', text } } as Partial<InboxRow>);
    const open = async (count: number) => {
      const el = await fixture<InboxEarlier>(
        html`<inbox-earlier .count=${count}></inbox-earlier>`
      );
      const details = el.shadowRoot!.querySelector('details');
      if (details) details.open = true;
      return el;
    };

    it('is absent when it holds nothing', async () => {
      const el = await open(0);
      expect(el.shadowRoot!.querySelector('details')).to.equal(null);
    });

    it('says for each row why it needs nobody', async () => {
      earlier = [settled(1, 'Older than 7 days'), settled(2, 'Work closed')];
      const el = await open(2);
      await waitUntil(() => el.shadowRoot!.querySelectorAll('li').length === 2);
      const text = el.shadowRoot!.textContent!;
      expect(text).to.contain('Earlier (2)');
      expect(text).to.contain('Older than 7 days');
      expect(text).to.contain('Work closed');
    });

    it('dismisses all of them after saying how many', async () => {
      earlier = [settled(1, 'Old'), settled(2, 'Old')];
      const el = await open(2);
      const all = () =>
        el.shadowRoot!.querySelector<HTMLElement>('[data-dismiss-all]');
      await waitUntil(all);
      all()!.click();
      const dialog = () => document.querySelector('confirm-dialog')?.shadowRoot;
      await waitUntil(() =>
        dialog()?.textContent!.includes('Dismiss 2 earlier items?')
      );
      expect(sent).to.deep.equal([]);
      dialog()!
        .querySelector<HTMLElement>('[data-testid="confirm-dialog-confirm"]')!
        .click();
      await waitUntil(() => sent.length === 1);
      expect(sent[0].length).to.equal(2);
      await waitUntil(() =>
        el.shadowRoot!.textContent!.includes('Dismissed 2.')
      );
    });
  });
});
