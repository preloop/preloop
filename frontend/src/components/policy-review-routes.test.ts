import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { emulateMedia, sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';

import { invalidateApiCaches } from '../api';
import {
  inboxBadge,
  inboxDecisions,
  readInboxCounts,
  refreshInboxPolicies,
} from '../console-inbox-item';
import { policyPreview } from '../console-inbox-policy';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { unifiedWebSocketManager } from '../services/unified-websocket-manager';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import type { InboxView } from '../views/authed/inbox-view';
import '../views/authed/inbox-view';
import '../views/authed/policies-view';
import { resetConfirmDialogForTests } from './confirm-dialog';

const reviewer = ['view_policies', 'manage_policies'];
const first = '00000000-0000-4000-8000-000000000001';
const second = '00000000-0000-4000-8000-000000000002';
const bookmark = '/console/policies?proposal=' + first + '#review';
const endpoint = '/api/v1/policies/proposals';

function proposal(id = first, status = 'pending'): Record<string, unknown> {
  return {
    id,
    status,
    kind: 'policy_change',
    proposer: { user_id: 'member' },
    summary: { added: 0, changed: 1, removed: 0, loosens: true },
    expires_at: new Date(Date.now() + 3600000).toISOString(),
    checks: { schema: 'passed', examples: [], warnings: [] },
    simulation: { days: 7, compared: 10, changed: 2, sampled: 11 },
    diff: {
      changes: [
        {
          path: 'defaults.unknown_tools',
          old_value: 'deny',
          new_value: id === first ? 'require_approval' : 'allow',
        },
      ],
    },
  };
}

describe('Rule review links', () => {
  const original = location.href;
  let cache: ConsoleReadCache;
  let requests: URL[];
  let writes: string[];
  let answer: () => Response | Promise<Response>;
  let decision: Response | Promise<Response> | undefined;
  let permissions: string[];

  function signIn(
    grants = reviewer,
    person = 'reviewer',
    enabled = true
  ): void {
    permissions = grants;
    cache = new ConsoleReadCache({
      person,
      effectivePerson: person,
      account: 'account',
      scope: 'account',
      accessRevision: '1',
    });
    setNewConsoleForTest(enabled);
    setConsoleSession({ enabled, cache, permissions });
  }

  beforeEach(async () => {
    invalidateApiCaches();
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'synthetic');
    signIn();
    requests = [];
    writes = [];
    decision = undefined;
    answer = () => Response.json([proposal()]);
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.startsWith('/api/')) requests.push(url);
      if ((init?.method ?? 'GET') !== 'GET') {
        writes.push(url.pathname);
        return decision ?? Response.json({}, { status: 403 });
      }
      if (url.pathname === endpoint || url.pathname === endpoint + '/mine')
        return answer();
      if (url.pathname.endsWith('/auth/users/me'))
        return Response.json({ permissions });
      if (url.pathname.endsWith('/features'))
        return Response.json({ features: { policies_console: true } });
      if (url.pathname.endsWith('/console/inbox/count'))
        return Response.json({
          waiting: 0,
          decisions: 0,
          decided: 0,
          mine: 0,
          by_kind: {},
        });
      if (url.pathname.endsWith('/console/rules/index'))
        return Response.json(
          url.searchParams.has('count')
            ? { matched: 1, total: 1 }
            : {
                items: [
                  {
                    id: 'check',
                    name: 'Check',
                    action: 'deny',
                    priority: 0,
                    tool_name: 'lookup',
                  },
                ],
                nextCursor: null,
              }
        );
      if (url.pathname.endsWith('/tools/rules'))
        return Response.json({}, { status: 403 });
      return Response.json({ items: [], next_cursor: null });
    });
  });

  afterEach(async () => {
    setConsoleSession(null);
    resetConfirmDialogForTests();
    resetConsolePreferencesForTest();
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', original);
    sinon.restore();
    await emulateMedia({ reducedMotion: 'no-preference' });
    await setViewport({ width: 1280, height: 800 });
    if (!decision) expect(writes).to.eql([]);
  });

  const reads = (): string[] =>
    requests.filter((u) => u.pathname === endpoint).map((u) => u.search);
  const review = (root: ShadowRoot): ShadowRoot | undefined | null =>
    root.querySelector('policy-proposals')?.shadowRoot;

  async function rules(path = bookmark): Promise<ShadowRoot> {
    history.replaceState(null, '', path);
    const page = await fixture(html`<policies-view></policies-view>`);
    const host = page.shadowRoot!.querySelector('rule-directory')!;
    await host.updateComplete;
    return host.shadowRoot!;
  }

  for (const width of [390, 820, 1280, 1440]) {
    it(
      'opens the bookmarked change without tool access at ' + width,
      async () => {
        await setViewport({ width, height: 844 });
        await emulateMedia({ reducedMotion: 'reduce' });
        const root = await rules();
        expect(location.pathname + location.search + location.hash).to.equal(
          bookmark.replace('policies', 'rules')
        );
        expect(review(root)).to.exist;
        const card = review(root)!;
        await waitUntil(() => card.querySelector('details[open]'));
        expect(reads()).to.eql(['?proposal=' + first]);
        expect(requests.map((u) => u.pathname)).to.have.members([
          '/api/v1/features',
          endpoint,
        ]);
        expect(root.textContent).to.contain('permission to view tools');
        expect(
          root.querySelector(
            'tool-directory-list, write-rule, discovery-rule-form, sl-input'
          )
        ).to.be.null;
        expect(root.querySelector('a[href*="approval-routes"]')).to.be.null;
        expect(card.textContent).to.contain('require_approval');
        expect(card.textContent).to.contain('May loosen access');
        const summary = card.querySelector('summary')!;
        summary.focus();
        await sendKeys({ press: 'Enter' });
        expect(card.querySelector('details')!.open).to.equal(false);
        await sendKeys({ press: 'Space' });
        await sendKeys({ press: 'Tab' });
        expect(card.activeElement?.textContent).to.contain('#00000000');
        for (let i = 0; i < 2; i++) await sendKeys({ press: 'Tab' });
        expect(card.activeElement?.textContent?.trim()).to.equal('Apply');
        const apply = card.activeElement;
        await sendKeys({ press: 'Enter' });
        await waitUntil(() =>
          document
            .querySelector('confirm-dialog')
            ?.shadowRoot?.querySelector('.cancel:focus-within')
        );
        await sendKeys({ press: 'Escape' });
        await waitUntil(() => card.activeElement === apply);
        await sendKeys({ press: 'Tab' });
        expect(card.activeElement?.textContent?.trim()).to.equal(
          'Decline with reason'
        );
        expect(document.documentElement.scrollWidth).to.be.at.most(width + 1);
      }
    );
  }

  it('keeps the pending queue available without a tool list or a focus', async () => {
    const root = await rules('/console/rules');
    expect(review(root)).to.exist;
    await waitUntil(() => review(root)?.querySelector('summary'));
    expect(review(root)?.querySelector('details')!.open).to.be.false;
    expect(reads()).to.eql(['?offset=0']);
  });

  it('pages the full queue separately from the latest review and its lower bound', async () => {
    answer = () =>
      Response.json(
        Array.from({ length: 50 }, (_, i) =>
          proposal(i ? 'change-' + i : first)
        )
      );
    await refreshInboxPolicies(cache);
    const card = review(await rules('/console/rules'))!;
    await waitUntil(
      () => card.querySelectorAll('sl-card > details > summary').length === 50
    );
    answer = () => Response.json([proposal(second)]);
    card.querySelector<HTMLElement>('sl-card > sl-button')!.click();
    await waitUntil(
      () => card.querySelectorAll('sl-card > details > summary').length === 51
    );
    expect(reads()).to.eql([
      '?offset=0&decidable=true',
      '?offset=0',
      '?offset=50',
    ]);
    expect(policyPreview(cache)).to.include({ count: 50, partial: true });
    expect(policyPreview(cache)?.first?.id).to.equal(first);
  });

  it('reviews a proposal alongside a read-only inventory', async () => {
    signIn([...reviewer, 'view_tools']);
    const root = await rules('/console/rules?proposal=' + first);
    await waitUntil(() => review(root)?.querySelector('details[open]'));
    expect(root.querySelector('tool-directory-list')).to.exist;
    expect(root.textContent).to.contain('rule list is read only');
    expect(
      review(root)?.querySelectorAll('sl-button:not([disabled])')
    ).to.have.length(2);
    expect(reads()).to.eql(['?proposal=' + first]);
  });

  for (const enabled of [true, false]) {
    it(
      'withdraws a member request in ' + (enabled ? 'Rules' : 'Classic'),
      async () => {
        signIn(['view_policies'], 'member', enabled);
        answer = () =>
          Response.json([
            {
              id: first,
              kind: 'policy_change',
              status: 'pending',
              can_withdraw: true,
              submitted_at: new Date().toISOString(),
              expires_at: new Date(Date.now() + 3600000).toISOString(),
              targets: ['Only member · lookup'],
              summary: { added: 1, removed: 0, changed: 0, loosens: false },
            },
          ]);
        history.replaceState(null, '', bookmark);
        const page = await fixture(html`<policies-view></policies-view>`);
        const root = enabled
          ? page.shadowRoot!.querySelector('rule-directory')!.shadowRoot!
          : page.shadowRoot!;
        await waitUntil(() => review(root)?.querySelector('details[open]'));
        const card = review(root)!;
        expect(card.textContent).to.contain('Only member · lookup');
        expect(reads()).to.eql([]);
        expect(
          requests.some(
            (u) =>
              u.pathname === endpoint + '/mine' &&
              u.searchParams.get('proposal') === first
          )
        ).to.be.true;
        const buttons =
          card.querySelectorAll<HTMLElement>('.actions sl-button');
        expect(Array.from(buttons, (b) => b.textContent?.trim())).to.eql([
          'Withdraw',
        ]);
        buttons[0].click();
        expect(await answerConfirmDialog(false)).to.contain('Withdraw');
        await nextFrame();
        expect(writes).to.eql([]);
        decision = Response.json({ status: 'withdrawn' });
        buttons[0].click();
        await answerConfirmDialog(true);
        await waitUntil(() => !card.querySelector('summary'));
        expect(writes).to.eql([endpoint + '/' + first + '/withdraw']);
      }
    );
  }

  for (const grants of [['manage_policies'], []]) {
    it('withholds the linked review with only ' + grants.join(), async () => {
      signIn(grants);
      const root = await rules();
      expect(review(root)).not.to.exist;
      expect(root.textContent).to.match(/cannot|permission to manage/i);
      expect(root.textContent).not.to.contain(first);
      expect(reads()).to.eql([]);
    });
  }

  it('keeps Classic Policies working when its separate tool read fails', async () => {
    signIn(reviewer, 'reviewer', false);
    history.replaceState(null, '', bookmark);
    const page = await fixture(html`<policies-view></policies-view>`);
    const root = page.shadowRoot!;
    await waitUntil(() => review(root)?.querySelector('details[open]'));
    expect(location.pathname).to.equal('/console/policies');
    expect(root.querySelector('rule-directory')).to.be.null;
    expect(reads()).to.eql(['?proposal=' + first]);
    expect(review(root)?.textContent).to.contain('require_approval');
  });

  it('never falls back to the queue for a missing or invalid target', async () => {
    for (const result of [
      Response.json([]),
      Response.json([proposal(second)]),
      Response.json({ detail: 'private' }, { status: 404 }),
      Response.json({ detail: 'private' }, { status: 422 }),
    ]) {
      answer = () => result;
      const card = review(await rules())!;
      await waitUntil(() => card.textContent?.includes('unavailable'));
      expect(card.querySelector('summary, sl-button')).to.be.null;
      expect(card.textContent).not.to.contain('private');
    }
    const empty = review(await rules('/console/rules?proposal='))!;
    await waitUntil(() => empty.textContent?.includes('unavailable'));
    expect(reads()).to.eql(Array(4).fill('?proposal=' + first));
  });

  it('shows a cached review while checking it and clears it on refusal', async () => {
    const original = review(await rules())!;
    await waitUntil(() => original.querySelector('summary'));
    original.host.remove();
    let release!: (response: Response) => void;
    answer = () => new Promise<Response>((resolve) => (release = resolve));
    const card = review(await rules())!;
    await waitUntil(() => reads().length === 2);
    expect(card.textContent).to.contain('require_approval');
    expect(card.querySelectorAll('sl-button[disabled]')).to.have.length(2);
    release(Response.json({ detail: 'private' }, { status: 503 }));
    await waitUntil(() => card.textContent?.includes('Last checked'));
    expect(card.querySelectorAll('sl-button[disabled]')).to.have.length(2);
    answer = () => Response.json({ detail: 'private' }, { status: 403 });
    card.querySelector<HTMLElement>('[role=alert] sl-button')!.click();
    await waitUntil(() => card.textContent?.includes('cannot review'));
    expect(card.textContent).not.to.match(/private|require_approval/);
    expect(card.querySelector('details, sl-button')).to.be.null;
    expect(cache.disposed).to.be.false;
    expect(reads()).to.eql(Array(3).fill('?proposal=' + first));
  });

  it('drops a delayed response across people even when both may review', async () => {
    let release!: (response: Response) => void;
    answer = () => new Promise<Response>((resolve) => (release = resolve));
    const previous = await rules();
    await waitUntil(() => reads().length === 1);
    expect(review(previous)?.querySelector('sl-skeleton[effect=none]')).to
      .exist;
    signIn(reviewer, 'another-member');
    answer = () => Response.json([]);
    const current = review(await rules())!;
    await waitUntil(() => current.textContent?.includes('unavailable'));
    release(Response.json([proposal()]));
    await nextFrame();
    expect(review(previous)).not.to.exist;
    expect(current.querySelector('details, sl-button')).to.be.null;
    expect(reads()).to.have.length(2);
  });

  it('cancels the decision on revocation and on explicit cancel', async () => {
    const root = await rules();
    const card = review(root)!;
    const apply = (): HTMLElement | null =>
      card.querySelector('sl-button[variant=primary]');
    await waitUntil(apply);
    apply()!.click();
    expect(await answerConfirmDialog(false)).to.contain('may loosen access');
    await nextFrame();
    apply()!.click();
    const dialog = (): Element | null | undefined =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]');
    await waitUntil(dialog);
    cache.dispose();
    await nextFrame();
    expect(dialog()).not.to.exist;
    expect(review(root)).not.to.exist;
  });

  for (const apply of [true, false]) {
    const action = apply ? 'apply' : 'decline';
    it(
      'retires a preview refreshed during ' +
        action +
        ' and publishes the next review',
      async () => {
        const card = review(await rules())!;
        await waitUntil(() => card.querySelector('summary'));
        await readInboxCounts();
        let finish!: (response: Response) => void;
        decision = new Promise((resolve) => (finish = resolve));
        const variant = apply ? 'primary' : 'danger';
        card
          .querySelector<HTMLElement>(`sl-button[variant=${variant}]`)!
          .click();
        await answerConfirmDialog(true, apply ? undefined : 'Please revise');
        await waitUntil(() => writes.length === 1);
        // Another surface regained focus while this decision was in flight.
        await refreshInboxPolicies(cache);
        expect(policyPreview(cache)?.first?.id).to.equal(first);
        let release!: (response: Response) => void;
        answer = () => new Promise((resolve) => (release = resolve));
        finish(Response.json(proposal(first, apply ? 'applied' : 'declined')));
        await waitUntil(() => !card.querySelector('summary'));
        expect(policyPreview(cache)).to.be.undefined;
        expect(inboxBadge(cache)?.waiting).to.equal(0);
        await waitUntil(() => !!release);
        release(Response.json([proposal(second)]));
        await waitUntil(() => policyPreview(cache)?.first?.id === second);
        expect(inboxBadge(cache)?.waiting).to.equal(1);
        // The New-frame badge counts the policy review as a decision.
        expect(inboxDecisions()).to.equal(1);
        expect(writes).to.eql([endpoint + '/' + first + '/' + action]);
        expect(reads()).to.eql([
          '?proposal=' + first,
          '?offset=0&decidable=true',
          '?offset=0&decidable=true',
        ]);
      }
    );
    it(
      'sends one confirmed ' + action + ' only to the proposal endpoint',
      async () => {
        const root = await rules();
        const card = review(root)!;
        const applied = sinon.spy();
        card.host.addEventListener('policy-applied', applied);
        await waitUntil(() => card.querySelector('summary'));
        decision = Response.json(
          proposal(first, apply ? 'applied' : 'declined')
        );
        const selector = apply
          ? 'sl-button[variant=primary]'
          : 'sl-button[variant=danger]';
        card.querySelector<HTMLElement>(selector)!.click();
        expect(writes).to.be.empty;
        await answerConfirmDialog(true, apply ? undefined : 'Please revise');
        await waitUntil(() => !card.querySelector('summary'));
        const receipt = card.querySelector('.receipt')!.textContent!;
        expect(receipt).to.include(apply ? 'applied' : 'declined');
        expect(receipt).to.include('View rules');
        expect(receipt).to.include('Review next');
        if (!apply) expect(receipt).to.include('Please revise');
        expect(writes).to.eql([endpoint + '/' + first + '/' + action]);
        expect(applied.callCount).to.equal(apply ? 1 : 0);
        expect(requests.some((url) => url.pathname.includes('/console/rules')))
          .to.be.false;
      }
    );
  }

  it('finishes the last review after checking the decidable queue', async () => {
    const card = review(await rules())!;
    await waitUntil(() => card.querySelector('summary'));
    decision = Response.json(proposal(first, 'applied'));
    answer = () => Response.json([]);
    card.querySelector<HTMLElement>('sl-button[variant=primary]')!.click();
    await answerConfirmDialog(true);
    await waitUntil(() => policyPreview(cache)?.count === 0);
    expect(card.querySelector('.receipt')!.textContent)
      .to.include('All caught up')
      .and.not.include('Review next');
  });

  it('honours refusal of an apply that requires extra authority', async () => {
    const card = review(await rules())!;
    const applied = sinon.spy();
    card.host.addEventListener('policy-applied', applied);
    await waitUntil(() => card.querySelector('summary'));
    decision = Response.json({ detail: 'private' }, { status: 403 });
    card.querySelector<HTMLElement>('sl-button[variant=primary]')!.click();
    await answerConfirmDialog(true);
    await waitUntil(() => card.textContent?.includes('cannot apply'));
    expect(card.textContent).not.to.match(/private|require_approval/);
    expect(card.querySelector('summary')).to.be.null;
    expect(applied.called).to.be.false;
    expect(writes).to.eql([endpoint + '/' + first + '/apply']);
  });

  it('reloads an uncertain result without repeating the decision', async () => {
    const card = review(await rules())!;
    await waitUntil(() => card.querySelector('summary'));
    decision = Response.json({}, { status: 503 });
    card.querySelector<HTMLElement>('sl-button[variant=primary]')!.click();
    await answerConfirmDialog(true);
    await waitUntil(() => card.textContent?.includes('Could not verify'));
    expect(card.querySelectorAll('sl-button[disabled]')).to.have.length(2);
    answer = () => Response.json([proposal(first, 'applied')]);
    card.querySelector<HTMLElement>('[role=alert] sl-button')!.click();
    await waitUntil(() => card.textContent?.includes('applied'));
    expect(card.querySelector('sl-button')).to.be.null;
    expect(reads()).to.eql(Array(2).fill('?proposal=' + first));
    expect(writes).to.eql([endpoint + '/' + first + '/apply']);
  });

  for (const grants of [['view_approvals'], ['manage_policies']]) {
    it(
      'withholds an Inbox approval link with only ' + grants.join(),
      async () => {
        signIn(grants);
        history.replaceState(
          null,
          '',
          '/console/inbox/approvals?proposal=' + first
        );
        const view = await fixture<InboxView>(html`<inbox-view></inbox-view>`);
        expect(view.shadowRoot!.textContent).to.contain('cannot review');
        expect(review(view.shadowRoot!)).not.to.exist;
        expect(reads()).to.eql([]);
      }
    );
  }

  for (const path of [
    '/console/inbox',
    '/console/inbox/approvals',
    '/console/approvals',
  ]) {
    it('follows a new proposal on the same Inbox host at ' + path, async () => {
      signIn(
        path === '/console/inbox'
          ? reviewer
          : ['view_approvals', 'manage_policies']
      );
      let release!: (response: Response) => void;
      answer = () => new Promise<Response>((resolve) => (release = resolve));
      const link = (id: string): InboxView['location'] => ({
        pathname: path,
        search: '?proposal=' + id,
      });
      const view = await fixture<InboxView>(
        html`<inbox-view .location=${link(first)}></inbox-view>`
      );
      const root = view.shadowRoot!;
      expect(review(root)).to.exist;
      await waitUntil(() => reads().length === 1);
      expect(review(root)?.querySelector('[aria-busy="true"]')).to.exist;
      answer = () => Response.json([proposal(second, 'expired')]);
      view.location = link(second);
      await waitUntil(() => review(root)?.textContent?.includes('expired'));
      release(Response.json([proposal()]));
      await nextFrame();
      expect(reads()).to.eql(['?proposal=' + first, '?proposal=' + second]);
      expect(review(root)?.textContent).not.to.contain('require_approval');
      expect(review(root)?.querySelector('sl-button')).to.be.null;
      expect(view['counts']?.waiting).to.equal(0);
      expect(view['selected'].size).to.equal(0);
    });
  }
});
