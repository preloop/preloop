import { render } from 'lit';
/**
 * Accessibility contract for the console header's user menu trigger.
 *
 * The avatar replaced an <sl-icon-button>, so the trigger has to keep the
 * button semantics it used to get for free: a real focusable control with an
 * accessible name that opens the dropdown on activation. These tests pin that
 * contract so a future restyle cannot silently drop keyboard access.
 */
import { APPROVAL_DECIDED } from '../api';
import { requestStarted } from '../utils/after-page-reads';
import { skipTime } from '../test-helpers/skip-time';
import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import { readInboxCounts, pendingDecision } from '../console-inbox-item';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../services/unified-websocket-manager';
import './console-header.ts';
import {
  INITIAL_LIVE_COUNTS_FALLBACK_MS,
  PENDING_APPROVALS_EVENT,
} from './console-header.ts';
import type { ConsoleHeader } from './console-header.ts';
import { publishAttentionSummary } from '../utils/attention-summary';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { Router } from '../router';
import { invalidateApiCaches } from '../api';

const USER = {
  id: 'user-1',
  account_id: 'current',
  username: 'alice',
  email: 'alice@example.com',
  full_name: 'Alice Smith',
  avatar_url: null,
};

/** Answer every console-header startup request so rendering is deterministic. */
function stubFetch(approvals: () => unknown[] = () => []): () => void {
  const original = window.fetch;
  window.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input.toString();
    const body = url.includes('/users/me')
      ? USER
      : url.includes('/features')
        ? {
            edition: 'cloud',
            server_version: '1.2.3',
            features: {},
            plugins: [{ name: 'billing' }],
          }
        : url.includes('/approval-requests')
          ? approvals()
          : [];
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  }) as typeof window.fetch;
  return () => {
    window.fetch = original;
  };
}

describe('console-header user menu trigger', () => {
  let restoreFetch: () => void;
  let el: ConsoleHeader;

  beforeEach(async () => {
    // fetchWithAuth short-circuits to /login without a token, so the header
    // would never reach the stubbed responses.
    localStorage.setItem('accessToken', 'test-token');
    restoreFetch = stubFetch();
    el = await fixture<ConsoleHeader>(html`<console-header></console-header>`);
    await el.updateComplete;
  });

  afterEach(() => {
    restoreFetch();
    localStorage.removeItem('accessToken');
  });

  function trigger(): HTMLButtonElement {
    const found = el.shadowRoot!.querySelector<HTMLButtonElement>(
      'button.user-menu-trigger'
    );
    expect(found, 'user menu trigger button').to.exist;
    return found!;
  }

  it('is a real button, not a bare avatar', () => {
    expect(trigger().type).to.equal('button');
  });

  it('has an accessible name', () => {
    expect(trigger().getAttribute('aria-label')).to.equal('User Menu');
  });

  it('wraps the avatar', () => {
    expect(trigger().querySelector('user-avatar')).to.exist;
  });

  it('is keyboard focusable', () => {
    const button = trigger();
    button.focus();
    expect(el.shadowRoot!.activeElement).to.equal(button);
  });

  it('opens the dropdown when activated', async () => {
    const button = trigger();
    const dropdown = button.closest('sl-dropdown') as HTMLElement & {
      open: boolean;
    };
    expect(dropdown.open).to.be.false;

    button.click();

    await waitUntil(() => dropdown.open, 'dropdown did not open');
  });

  it('shows the signed-in user in the menu', async () => {
    await waitUntil(
      () => el.shadowRoot!.textContent?.includes('Alice Smith') ?? false,
      'user name never rendered'
    );
  });
});

/**
 * Only unread notification rows put a red number on the bell.
 * Published findings and live approval counts belong on the Attention link.
 */
describe('console-header in the new frame', () => {
  let restoreFetch: () => void;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    restoreFetch = stubFetch();
    (window as any).BRAND_CONFIG = {
      ...((window as any).BRAND_CONFIG ?? {}),
      name: 'Preloop',
      docs_url: 'https://docs.example.com',
    };
  });

  afterEach(() => {
    restoreFetch();
    localStorage.removeItem('accessToken');
  });

  it('keeps only account, Find, Add and person in the bar and moves Help into the person menu', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header new-frame></console-header>`
    );
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect(root.querySelector('.help-menu')).to.equal(null);
    expect(root.querySelector('.attention-link')).to.equal(null);
    expect(root.querySelector('.notification-button')).to.be.null;
    const help = root.querySelector('[data-testid="person-help"]');
    expect(help?.textContent).to.contain('Help');
    expect(
      help?.querySelector('sl-menu[slot="submenu"]')?.textContent
    ).to.contain('Documentation');
    const version = root.querySelector('[data-testid="person-help-version"]')!;
    expect(version.textContent).to.contain('version unavailable');
    el['productVersion'] = '1.2.3';
    await el.updateComplete;
    expect(version.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'Preloop v1.2.3'
    );
    expect(root.textContent).to.contain('Notifications');
    expect(root.textContent).not.to.contain('Notification preferences');
  });

  it('names the person menu and sets every row in the frame type, switch or not', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header new-frame></console-header>`
    );
    await el.updateComplete;
    const root = el.shadowRoot!;
    const trigger = root.querySelector('button.user-menu-trigger')!;
    expect(trigger.getAttribute('aria-label')).to.equal('Person menu');
    const menu = root.querySelector('sl-menu.person-menu') as HTMLElement;
    // The switch row is hidden until preferences load; the items must
    // still use the frame's 14 px type rather than the 16 px default.
    expect(getComputedStyle(menu).fontSize).to.equal('14px');
    const item = menu.querySelector('sl-menu-item')!;
    await (item as any).updateComplete;
    const label = item.shadowRoot!.querySelector('[part~="label"]')!;
    expect(getComputedStyle(label).fontSize).to.equal('14px');
    const old = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await old.updateComplete;
    expect(
      old
        .shadowRoot!.querySelector('button.user-menu-trigger')!
        .getAttribute('aria-label')
    ).to.equal('User Menu');
  });

  it('keeps session notices across a refresh and clears them on identity change', async () => {
    const original = window.fetch;
    window.fetch = async (input, init) =>
      String(input).includes('/flows/executions?')
        ? Response.json([
            {
              id: 'run',
              flow_id: 'flow',
              flow_name: 'Example run',
              status: 'RUNNING',
              start_time: new Date().toISOString(),
            },
          ])
        : original(input, init);
    const el = await fixture<ConsoleHeader>(
      html`<console-header new-frame .canViewRuns=${true}></console-header>`
    );
    el['_userNotifications'] = [
      {
        id: 'one',
        type: 'system',
        message: 'Review the change',
        title: 'Example notice',
        read: false,
        created_at: new Date().toISOString(),
      },
    ];
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    window.dispatchEvent(
      new KeyboardEvent('keydown', { altKey: true, key: 'i' })
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector('sl-dialog[open] .execution-item')
    );
    expect(
      el.shadowRoot!.querySelector('.notification-item')?.textContent
    ).to.contain('Example notice');
    expect(
      el.shadowRoot!.querySelector('.execution-item')?.textContent
    ).to.contain('Example run');
    window.dispatchEvent(new Event('auth-change'));
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).not.to.contain('Example notice');
    expect(el['_userNotifications']).to.be.empty;
  });

  it('counts unread role, team and policy notices on the person menu in New', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header new-frame></console-header>`
    );
    const root = el.shadowRoot!;
    const trigger = () =>
      root.querySelector<HTMLButtonElement>('.user-menu-trigger')!;
    expect(trigger().getAttribute('aria-label')).to.equal('Person menu');
    expect(root.querySelector('.notification-badge')).to.equal(null);
    el['_userNotifications'] = ['role', 'team', 'policy'].map((id) => ({
      id,
      type: 'system' as const,
      message: '',
      title: `Your ${id} changed`,
      read: id === 'policy',
      created_at: new Date().toISOString(),
    }));
    await el.updateComplete;
    expect(trigger().getAttribute('aria-label')).to.equal(
      'Person menu, 2 new notices'
    );
    expect(
      trigger().querySelector('.notification-badge')!.textContent!.trim()
    ).to.equal('2');
    // The number is on top of the avatar, not behind it.
    const badge = trigger().querySelector('.notification-badge')!;
    const box = badge.getBoundingClientRect();
    expect(
      root.elementFromPoint(box.left + box.width / 2, box.bottom - 3) === badge
    ).to.equal(true);
    expect(root.querySelector('.notice-words')!.textContent).to.equal(
      '2 new notices'
    );
    el['markNotificationAsRead']('role');
    el['markNotificationAsRead']('team');
    await el.updateComplete;
    expect(root.querySelector('.notification-badge')).to.equal(null);
  });

  for (const shortcut of [false, true]) {
    it(`returns to the ${shortcut ? 'focused control after Alt+I' : 'person trigger after Review Inbox'}`, async () => {
      const el = await fixture<ConsoleHeader>(
        html`<console-header
          new-frame
          .inboxScope=${'current'}
        ></console-header>`
      );
      const root = el.shadowRoot!;
      const trigger =
        root.querySelector<HTMLButtonElement>('.user-menu-trigger')!;
      const host = await fixture<HTMLElement>(html`<div></div>`);
      const button = document.createElement('button');
      host.attachShadow({ mode: 'open' }).append(button);
      button.focus();
      if (shortcut)
        button.dispatchEvent(
          new KeyboardEvent('keydown', {
            key: 'i',
            altKey: true,
            bubbles: true,
            composed: true,
          })
        );
      else
        root.querySelector<HTMLElement>('[aria-keyshortcuts="Alt+I"]')!.click();
      await waitUntil(() => root.querySelector('sl-dialog[open]'));
      const dialog = root.querySelector('sl-dialog')!;
      await waitUntil(() => !!dialog.shadowRoot?.activeElement);
      await dialog.hide();
      await waitUntil(() => !root.querySelector('sl-dialog'));
      expect(
        shortcut
          ? host.shadowRoot!.activeElement === button
          : root.activeElement === trigger
      ).to.be.true;
    });
  }

  it('drops a late preview when permissions change in the same account', async () => {
    const original = window.fetch;
    let reply!: (r: Response) => void;
    const pending = new Promise<Response>((resolve) => (reply = resolve));
    let read = false;
    window.fetch = (input, init) => {
      if (String(input).includes('/approval-requests?')) {
        read = true;
        return pending;
      }
      return original(input, init);
    };
    const el = await fixture<ConsoleHeader>(
      html`<console-header
        new-frame
        .inboxScope=${'current'}
        .inboxRevision=${'first'}
      ></console-header>`
    );
    const root = el.shadowRoot!;
    root.querySelector<HTMLElement>('[aria-keyshortcuts="Alt+I"]')!.click();
    await waitUntil(() => read);
    el.inboxRevision = 'second';
    await el.updateComplete;
    reply(
      Response.json([
        { id: 'example', tool_name: 'Earlier', status: 'pending' },
      ])
    );
    await waitUntil(() => !el['loadingPendingApprovals']);
    expect(root.querySelector('sl-dialog')).to.be.null;
    expect(el['_pendingApprovals']).to.be.empty;
  });

  it('reports the other routed items and restores the menu trigger', async () => {
    const original = window.fetch;
    window.fetch = async (input, init) =>
      String(input).endsWith('/console/inbox/count')
        ? Response.json({ scope: 'current', count: 0, waiting: 8 })
        : original(input, init);
    const el = await fixture<ConsoleHeader>(
      html`<console-header new-frame .inboxScope=${'current'}></console-header>`
    );
    const root = el.shadowRoot!;
    root.querySelector<HTMLElement>('[aria-keyshortcuts="Alt+I"]')!.click();
    await waitUntil(() => root.querySelector('sl-dialog[open] .no-items'));
    expect(root.querySelector('.no-items')!.textContent).to.contain(
      'No approvals to decide. 8 other items waiting.'
    );
    await root.querySelector('sl-dialog')!.hide();
    await waitUntil(
      () => root.activeElement === root.querySelector('.user-menu-trigger')
    );
  });

  it('keeps rule reviews apart from live tool counts in Review Inbox', async () => {
    const cache = new ConsoleReadCache({
      scope: 'current',
      account: 'team',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      cache,
      permissions: ['manage_policies'],
    });
    const original = window.fetch;
    let waiting = 0;
    window.fetch = async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/inbox/count'))
        return Response.json({ scope: 'current', count: 0, waiting });
      if (url.pathname.endsWith('/policies/proposals'))
        return Response.json([
          {
            id: 'proposed',
            kind: 'policy_change',
            status: 'pending',
            summary: { loosens: true },
            expires_at: new Date(Date.now() + 3600000).toISOString(),
          },
        ]);
      return original(input, init);
    };
    try {
      const header = await fixture<ConsoleHeader>(
        html`<console-header
          new-frame
          .countScope=${'current'}
        ></console-header>`
      );
      const root = header.shadowRoot!;
      root.querySelector<HTMLElement>('[aria-keyshortcuts="Alt+I"]')!.click();
      const summary = () =>
        root.querySelector('sl-dialog[open] .no-items')?.textContent?.trim();
      await waitUntil(() => summary() === '1 rule review waiting.');
      waiting = 2;
      await readInboxCounts();
      await waitUntil(
        () => summary() === '2 other items waiting. 1 rule review waiting.'
      );
      expect(root.querySelector('.approval-item, policy-proposals')).to.be.null;
      cache.dispose();
      await header.updateComplete;
      expect(summary()).not.to.include('rule review');
    } finally {
      setConsoleSession(null);
    }
  });

  it('uses the scoped count without approval access and returns Alt+I focus', async () => {
    const original = window.fetch;
    window.fetch = async (input, init) =>
      String(input).endsWith('/console/inbox/count')
        ? Response.json({
            scope: 'current',
            count: 0,
            waiting: 1,
            partial: true,
          })
        : original(input, init);
    const el = await fixture<ConsoleHeader>(
      html`<console-header new-frame .countScope=${'current'}></console-header>`
    );
    const button = await fixture<HTMLButtonElement>(
      html`<button>Open</button>`
    );
    button.focus();
    button.dispatchEvent(
      new KeyboardEvent('keydown', {
        altKey: true,
        key: 'i',
        bubbles: true,
        composed: true,
      })
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('sl-dialog[open] .no-items'));
    expect(
      root.querySelector('.no-items')!.textContent!.replace(/\s+/g, ' ')
    ).to.contain('At least 1 item waiting.');
    await root.querySelector('sl-dialog')!.hide();
    await waitUntil(() => document.activeElement === button);
  });

  it('keeps waiting and decisions together across a short preview, pending change and refresh', async () => {
    const original = window.fetch;
    const cache = new ConsoleReadCache({
      scope: 'current',
      account: 'team',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, cache, permissions: null });
    let counts = { scope: 'current', count: 12, waiting: 13 };
    window.fetch = async (input, init) =>
      String(input).endsWith('/console/inbox/count')
        ? Response.json(counts)
        : String(input).includes('/approval-requests?')
          ? Response.json(
              Array.from({ length: 10 }, (_, i) => ({
                id: String(i),
                tool_name: 'check',
                requested_at: new Date().toISOString(),
                status: 'pending',
              }))
            )
          : original(input, init);
    try {
      const header = await fixture<ConsoleHeader>(
        html`<console-header
          new-frame
          .inboxScope=${'current'}
          .inboxRevision=${'first'}
        ></console-header>`
      );
      const root = header.shadowRoot!;
      root.querySelector<HTMLElement>('[aria-keyshortcuts="Alt+I"]')!.click();
      const summary = () =>
        root.querySelector('sl-dialog[open] .no-items')?.textContent;
      await waitUntil(() =>
        summary()?.includes(
          '12 approvals waiting in Inbox. 1 other item waiting.'
        )
      );
      const undo = pendingDecision();
      await header.updateComplete;
      expect(summary()).not.to.contain('other item');
      undo(true);
      counts = { scope: 'current', count: 11, waiting: 16 };
      await readInboxCounts();
      await waitUntil(() =>
        summary()?.includes(
          '11 approvals waiting in Inbox. 5 other items waiting.'
        )
      );
      header.inboxRevision = 'changed';
      await header.updateComplete;
      expect(summary()).not.to.exist;
    } finally {
      setConsoleSession(null);
    }
  });

  it('links a changed call to the page that shows both versions', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header new-frame .canDecide=${true}></console-header>`
    );
    const actions = (extra: object) => {
      const box = document.createElement('div');
      render(
        (el as any).renderApprovalActions({
          id: 'one',
          tool_name: 'create_refund',
          status: 'pending',
          ...extra,
        }),
        box
      );
      return box;
    };
    expect(actions({}).querySelector('sl-button')).to.exist;
    const changed = actions({ argument_changes: [{ name: 'amount' }] });
    expect(changed.querySelector('sl-button')).to.not.exist;
    expect(changed.querySelector('a')!.getAttribute('href')).to.contain(
      '/console/approval/one'
    );
    expect(changed.textContent!.trim()).to.equal('Review changes');
  });

  it('reviews waiting decisions on demand in place and refreshes the total after a vote', async () => {
    const original = window.fetch;
    let pending = true;
    const requests: string[] = [];
    window.fetch = async (input, init) => {
      const url = String(input);
      if (url.endsWith('/console/inbox/count'))
        return Response.json({
          scope: 'current',
          count: pending ? 1250 : 1249,
        });
      if (url.endsWith('/approval-requests/one/approve')) {
        expect(init?.method).to.equal('POST');
        pending = false;
        return Response.json({ status: 'approved' });
      }
      if (url.includes('/approval-requests?')) {
        requests.push(url);
        return Response.json(
          pending
            ? [
                {
                  id: 'one',
                  tool_name: 'check',
                  requested_at: new Date().toISOString(),
                  status: 'pending',
                },
              ]
            : []
        );
      }
      return original(input, init);
    };
    const seen: number[] = [];
    const el = await fixture<ConsoleHeader>(
      html`<console-header
        new-frame
        .inboxScope=${'current'}
        .canDecide=${true}
        @inbox-count=${(e: CustomEvent<number>) => seen.push(e.detail)}
      ></console-header>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => seen.includes(1250));
    expect(requests).to.be.empty;
    const page = location.href;
    root.querySelector<HTMLElement>('[aria-keyshortcuts="Alt+I"]')!.click();
    await waitUntil(() =>
      root.querySelector('sl-dialog[open] .approval-actions sl-button')
    );
    expect(requests[0]).to.contain('inbox=true');
    root.querySelector<HTMLElement>('.approval-actions sl-button')!.click();
    await waitUntil(() => seen.includes(1249));
    expect(location.href).to.equal(page);
    expect(root.querySelector('.approval-item')).to.be.null;
    el.inboxScope = '';
    await el.updateComplete;
    expect(root.querySelector('sl-dialog[open]')).to.be.null;
    expect(root.querySelector('[aria-keyshortcuts="Alt+I"]')).to.be.null;
  });

  describe('the first count of a visit', () => {
    const original = window.fetch;
    let counts = 0;
    let done: (() => void) | undefined;
    beforeEach(() => {
      counts = 0;
      window.fetch = async (input, init) =>
        String(input).endsWith('/console/inbox/count')
          ? (counts++, Response.json({ scope: 'one', count: 2, waiting: 2 }))
          : original(input, init);
      // The page that is opening has a read under way.
      done = requestStarted();
    });
    afterEach(() => {
      done?.();
      window.fetch = original;
    });
    const mount = () =>
      fixture<ConsoleHeader>(
        html`<console-header new-frame .inboxScope=${'one'}></console-header>`
      );
    const pause = (ms: number) =>
      new Promise((resolve) => setTimeout(resolve, ms));

    it('reads the first creation immediately and coalesces the burst', async () => {
      let send: (message: any) => void = () => {};
      const subscription = sinon.stub(unifiedWebSocketManager, 'subscribe');
      subscription.callsFake((topic, callback) => {
        if (topic === 'approvals') send = callback;
        return () => {};
      });
      try {
        await mount();
        const create = (id: string) =>
          send({ type: 'approval_created', approval_request_id: id });
        create('first');
        await waitUntil(() => counts === 1, 'first approval', { timeout: 300 });
        create('second');
        await pause(400);
        expect(counts).to.equal(1);
      } finally {
        subscription.restore();
      }
    });

    it('coalesces repeated overdue deadlines with live refreshes', async () => {
      window.fetch = async (input, init) => {
        if (!String(input).endsWith('/console/inbox/count'))
          return original(input, init);
        counts++;
        return Response.json({
          scope: 'one',
          count: 1,
          waiting: 1,
          next_expiry: new Date(Date.now() - 500).toISOString(),
        });
      };
      await mount();
      const clock = sinon.useFakeTimers({
        now: Date.now(),
        toFake: ['Date', 'setTimeout', 'clearTimeout'],
      });
      try {
        done!();
        await clock.tickAsync(2_500);
        expect(counts).to.equal(1);
        await clock.tickAsync(5_000);
        expect(counts).to.equal(2);
      } finally {
        clock.restore();
      }
    });

    it('waits for the page', async () => {
      await mount();
      await pause(400);
      expect(counts).to.equal(0);
      done!();
      await waitUntil(() => counts === 1);
      await pause(200);
      expect(counts).to.equal(1);
    });

    it('is read after two seconds even if the page never ends', async () => {
      await mount();
      await waitUntil(() => counts === 1, 'count', { timeout: 2_600 });
    });

    it('is read at once after the person decided something', async () => {
      await mount();
      window.dispatchEvent(new CustomEvent(APPROVAL_DECIDED));
      await waitUntil(() => counts === 1, 'count', { timeout: 300 });
    });

    it('is read at once when the person opens the review', async () => {
      const el = await mount();
      el.shadowRoot!.querySelector<HTMLElement>(
        '[aria-keyshortcuts="Alt+I"]'
      )!.click();
      await waitUntil(() => counts === 1, 'count', { timeout: 300 });
    });

    it('is not read for a bar that has gone', async () => {
      const el = await mount();
      el.remove();
      done!();
      await pause(300);
      expect(counts).to.equal(0);
    });
  });

  it('ignores late count responses and never accepts a different scope', async () => {
    const original = window.fetch;
    const reads: ((r: Response) => void)[] = [];
    window.fetch = (input, init) =>
      String(input).endsWith('/console/inbox/count')
        ? new Promise<Response>((resolve) => reads.push(resolve))
        : original(input, init);
    const seen: (number | null)[] = [];
    const el = await fixture<ConsoleHeader>(
      html`<console-header
        new-frame
        .inboxScope=${'first'}
        @inbox-count=${(e: CustomEvent<number | null>) => seen.push(e.detail)}
      ></console-header>`
    );
    await waitUntil(() => reads.length > 0);
    const first = reads.length;
    el.inboxScope = 'second';
    await waitUntil(() => reads.length > first);
    reads[reads.length - 1](Response.json({ scope: 'second', count: 1250 }));
    await waitUntil(() => seen.includes(1250));
    for (const resolve of reads.slice(0, first))
      resolve(Response.json({ scope: 'first', count: 51 }));
    const second = reads.length;
    skipTime();
    window.dispatchEvent(new Event('focus'));
    await waitUntil(() => reads.length > second);
    reads[reads.length - 1](Response.json({ scope: 'first', count: 12 }));
    await waitUntil(() => seen[seen.length - 1] == null);
    expect(seen.filter((n) => n != null)).to.deep.equal([1250]);
  });

  it('keeps the person menu when the page has no brand', async () => {
    const brand = (window as any).BRAND_CONFIG;
    delete (window as any).BRAND_CONFIG;
    try {
      const el = await fixture<ConsoleHeader>(
        html`<console-header new-frame></console-header>`
      );
      await el.updateComplete;
      const menu = el.shadowRoot!.querySelector('.person-menu')!;
      expect(menu.textContent).to.contain('Sign out');
      expect(menu.querySelector('[data-testid="person-help"]')).to.equal(null);
    } finally {
      (window as any).BRAND_CONFIG = brand;
    }
  });

  it('puts Help and the version in the menu itself on a phone', async () => {
    await setViewport({ width: 390, height: 844 });
    const open = sinon.stub(window, 'open');
    try {
      const el = await fixture<ConsoleHeader>(
        html`<console-header new-frame></console-header>`
      );
      await el.updateComplete;
      const root = el.shadowRoot!;
      expect(root.querySelector('[slot="submenu"]')).to.equal(null);
      expect(root.querySelector('[data-testid="person-help-version"]')).to
        .exist;
      const docs = [
        ...root.querySelectorAll<HTMLElement>('sl-menu > [data-help]'),
      ].find((item) => item.textContent?.includes('Documentation'))!;
      docs.click();
      expect(open.calledOnce).to.be.true;
      await setViewport({ width: 1440, height: 900 });
      await waitUntil(() => !!root.querySelector('[slot="submenu"]'));
    } finally {
      open.restore();
      await setViewport({ width: 1440, height: 900 });
    }
  });

  it('opens Review Inbox without asking for browser alerts', async () => {
    const ask = sinon.stub().resolves('granted');
    sinon
      .stub(window, 'Notification')
      .value({ permission: 'default', requestPermission: ask });
    try {
      const el = await fixture<ConsoleHeader>(
        html`<console-header new-frame></console-header>`
      );
      el['openReview']();
      await el.updateComplete;
      expect(ask.called).to.be.false;
    } finally {
      sinon.restore();
    }
  });

  it('keeps the bell and help in the old frame', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect(root.querySelector('[data-testid="person-help"]')).to.equal(null);
    const bell = root
      .querySelector('.notification-button')!
      .closest('sl-dropdown')!;
    expect(getComputedStyle(bell).display).not.to.equal('none');
  });
});

describe('console-header notification button', () => {
  let restoreFetch: () => void;
  let el: ConsoleHeader;

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-token');
    restoreFetch = stubFetch();
    el = await fixture<ConsoleHeader>(html`<console-header></console-header>`);
    await el.updateComplete;
  });

  afterEach(() => {
    restoreFetch();
    localStorage.removeItem('accessToken');
  });

  it('sits at the optical size of the header icons around it', async () => {
    const bell = el.shadowRoot!.querySelector<HTMLElement>(
      '.notification-button sl-icon-button'
    )!;
    expect(bell.getAttribute('name'), 'the plain bell glyph').to.equal('bell');
    // 1.375rem. The size is set on the button, not baked into a special
    // icon, and it is below the 1.5rem nav toggle because a bell's ink fills
    // its box where a hamburger's does not. At 1.8rem the glyph was 28.8px
    // in a 45px box, taller than the 32px avatar beside it.
    const fontSize = parseFloat(getComputedStyle(bell).fontSize);
    expect(fontSize, 'bell glyph size').to.equal(22);
    const box = bell.getBoundingClientRect();
    expect(box.height, 'bell button height').to.be.at.most(40);
    expect(
      box.height,
      'bell button is still a comfortable target'
    ).to.be.at.least(32);

    const avatar = el
      .shadowRoot!.querySelector('button.user-menu-trigger')!
      .getBoundingClientRect();
    expect(
      box.height,
      'bell is no louder than the avatar beside it'
    ).to.be.at.most(avatar.height + 8);
  });

  it('keeps the badge on the corner of the smaller button', async () => {
    el['_userNotifications'] = [
      {
        id: 'notice',
        type: 'system',
        title: 'Update',
        message: '',
        created_at: new Date().toISOString(),
        read: false,
      },
    ];
    await waitUntil(
      () => !!el.shadowRoot?.querySelector('.notification-badge'),
      'badge never appeared'
    );

    const wrapper = el
      .shadowRoot!.querySelector('.notification-button')!
      .getBoundingClientRect();
    const badge = el
      .shadowRoot!.querySelector('.notification-badge')!
      .getBoundingClientRect();
    // Anchored to the button's own top-right corner, so the smaller button
    // did not leave it floating in the header.
    expect(
      Math.abs(badge.right - (wrapper.right + 4)),
      'badge x'
    ).to.be.at.most(1);
    expect(Math.abs(badge.top - (wrapper.top - 4)), 'badge y').to.be.at.most(1);
    expect(badge.width, 'badge is drawn').to.be.greaterThan(0);
  });
});

describe('console-header bell empty state', () => {
  let restoreFetch: () => void;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    restoreFetch = stubFetch();
    sessionStorage.removeItem('preloop:attention-summary');
  });

  afterEach(() => {
    restoreFetch();
    localStorage.removeItem('accessToken');
    sessionStorage.removeItem('preloop:attention-summary');
  });

  function dropdownText(el: ConsoleHeader): string {
    return (
      el
        .shadowRoot!.querySelector('.notification-dropdown')!
        .textContent?.replace(/\s+/g, ' ')
        .trim() || ''
    );
  }

  it('omits unavailable approvals and runs for a restricted member without offering retry', async () => {
    invalidateApiCaches();
    const respond = window.fetch;
    const restricted: string[] = [];
    window.fetch = async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/features'))
        return Response.json({ features: { runner_sharing: true } });
      if (
        url.pathname.endsWith('/runner-notices') ||
        url.pathname.endsWith('/approval-requests') ||
        url.pathname.endsWith('/flows/executions')
      ) {
        restricted.push(url.pathname);
        return new Response('{}', { status: 403 });
      }
      return respond(input, init);
    };
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.empty-state'));
    await el['refreshRunnerNotices']();
    expect(restricted).to.have.members([
      '/api/v1/runner-notices',
      '/api/v1/approval-requests',
      '/api/v1/flows/executions',
    ]);
    expect(dropdownText(el)).not.to.contain('Retry');
    expect(el.shadowRoot!.querySelector('[role=alert]')).not.to.exist;
  });

  it('names a failed settings check before runner sharing is known', async () => {
    invalidateApiCaches();
    const respond = window.fetch;
    let settings = 0;
    let notices = 0;
    window.fetch = async (input, init) => {
      if (String(input).includes('/features') && ++settings === 1)
        return new Response('{}', { status: 503 });
      if (String(input).includes('/runner-notices')) notices++;
      return respond(input, init);
    };
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('[role=alert]'));
    expect(dropdownText(el)).to.contain(
      'Could not check notification settings'
    );
    expect(dropdownText(el)).not.to.contain('runner notifications');
    el.shadowRoot!.querySelector<HTMLElement>(
      '[role=alert] sl-button'
    )!.click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('.empty-state'));
    expect(settings).to.equal(2);
    expect(notices).to.equal(0);
  });

  it('keeps the bell honest during a delayed check and retries only the failed source', async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    let runs = 0;
    let approvals = 0;
    const respond = window.fetch;
    window.fetch = async (input, init) => {
      if (String(input).includes('/flows/executions')) runs++;
      if (String(input).includes('/approval-requests') && ++approvals === 1) {
        await gate;
        return new Response('{}', { status: 500 });
      }
      return respond(input, init);
    };
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => approvals === 1 && runs === 1);
    expect(dropdownText(el)).to.contain('Checking notifications');
    expect(root.querySelector('.empty-state')).not.to.exist;
    release();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(dropdownText(el)).to.contain('Could not check approvals');
    expect(root.querySelector('.empty-state')).not.to.exist;
    root.querySelector<HTMLElement>('[role=alert] sl-button')!.click();
    await waitUntil(() => !!root.querySelector('.empty-state'));
    expect(approvals).to.equal(2);
    expect(runs).to.equal(1);
  });

  it('says what is empty when nothing needs attention', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.empty-state'));

    const text = dropdownText(el);
    expect(text).to.contain('No new notifications');
    expect(text).to.not.contain('need attention:');
  });

  it('states the attention counts published by the Overview', async () => {
    publishAttentionSummary([
      {
        id: 'flow:flow-1',
        kind: 'flow',
        severity: 'critical',
        title: 'Pull Request Reviewer',
        detail: '11 failed runs',
        href: '/console/flows',
        at: null,
        fingerprint: 'flow-1:11',
        dismissable: true,
      },
      {
        id: 'pricing:model-1',
        kind: 'pricing',
        severity: 'warning',
        title: 'No price catalog loaded',
        detail: 'Estimated spend is $0',
        href: '/console/cost',
        at: null,
        fingerprint: 'pricing:1',
        dismissable: true,
      },
    ]);

    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.empty-state'));

    expect(
      el.shadowRoot!.querySelector('.attention-link')?.getAttribute('title')
    ).to.equal('2 items need attention: 1 flow, 1 pricing question');
    expect(dropdownText(el)).not.to.contain('2 items need attention');
  });

  it('links durable findings separately from an empty session feed', async () => {
    publishAttentionSummary([
      {
        id: 'extension:finding-1',
        kind: 'extension',
        severity: 'warning',
        title: 'review-helper (skill): Unapproved',
        detail: 'Reported inventory',
        href: '/console/settings/device-fleet',
        at: null,
        fingerprint: 'finding-1',
        dismissable: true,
      },
    ]);
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.empty-state'));
    const text = dropdownText(el);
    expect(text).to.contain('No new notifications this session');
    expect(
      el.shadowRoot!.querySelector('.attention-count')?.textContent?.trim()
    ).to.equal('1');
    expect(el.shadowRoot!.querySelector('.notification-badge')).not.to.exist;
    expect(
      el.shadowRoot!.querySelector('.attention-link[href="/console/attention"]')
    ).to.exist;
  });

  it('follows a summary published while the header is on screen', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.empty-state'));

    publishAttentionSummary([
      {
        id: 'approval:approval-1',
        kind: 'flow',
        severity: 'critical',
        title: 'read_file',
        detail: 'waiting on you',
        href: '/console/approvals',
        at: null,
        fingerprint: 'approval-1',
        dismissable: false,
      },
    ]);
    await el.updateComplete;

    expect(
      el.shadowRoot!.querySelector('.attention-link')?.getAttribute('title')
    ).to.equal('1 item needs attention: 1 flow');

    publishAttentionSummary(null);
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('.attention-link')).to.be.null;
  });
});

/**
 * A handled approval is not a notification.
 *
 * The bell used to leave an unread "Approval approved" row behind every
 * resolution, so policy auto-approvals nobody ever looked at pushed the badge
 * up for good: there is no read-all, and nothing ages an entry out. The bell
 * now converges on the server's truth, which is pending unexpired approvals
 * and nothing else. The history of what was decided lives on the Approvals
 * page and in the audit trail.
 */
describe('console-header bell approvals', () => {
  const APPROVAL = {
    id: 'ar-1',
    tool_name: 'write_file',
    tool_args: {},
    status: 'pending',
    requested_at: new Date().toISOString(),
    expires_at: new Date(Date.now() + 600_000).toISOString(),
    execution_id: 'exec-1',
  };
  const OTHER_APPROVAL = {
    ...APPROVAL,
    id: 'ar-2',
    tool_name: 'read_file',
  };

  let restoreFetch: () => void;
  let restoreSubscribe: () => void;
  let approvalListeners: ((message: any) => void)[];
  let approvals: any[];
  let approvalReads: number;
  /** When set, the pending list request waits on it before answering. */
  let gate: Promise<void> | null;
  let routes: string[];
  let restoreRouterGo: () => void;

  /** Answer startup requests, including the pending approvals load. */
  function stubApprovalFetch(): () => void {
    const original = window.fetch;
    window.fetch = (async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      let body: unknown = [];
      if (url.includes('/users/me')) body = USER;
      else if (url.includes('/desktop-delivery'))
        body = !url.includes('/muted/');
      else if (url.includes('/approval-requests')) {
        approvalReads++;
        if (gate) await gate;
        // Read after the gate, so a test can change the answer mid-flight.
        body = approvals;
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }) as typeof window.fetch;
    return () => {
      window.fetch = original;
    };
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    approvals = [APPROVAL];
    approvalReads = 0;
    gate = null;
    approvalListeners = [];
    routes = [];
    restoreFetch = stubApprovalFetch();

    const originalSubscribe = unifiedWebSocketManager.subscribe;
    unifiedWebSocketManager.subscribe = ((
      topic: string,
      callback: (message: any) => void
    ) => {
      if (topic === 'approvals') approvalListeners.push(callback);
      return () => {};
    }) as typeof unifiedWebSocketManager.subscribe;
    restoreSubscribe = () => {
      unifiedWebSocketManager.subscribe = originalSubscribe;
    };

    const originalGo = Router.go;
    (Router as unknown as { go: (path: string) => void }).go = (
      path: string
    ) => {
      routes.push(path);
    };
    restoreRouterGo = () => {
      (Router as unknown as { go: unknown }).go = originalGo;
    };
  });

  afterEach(() => {
    restoreFetch();
    restoreSubscribe();
    restoreRouterGo();
    localStorage.removeItem('accessToken');
  });

  async function header(): Promise<ConsoleHeader> {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await el.updateComplete;
    await waitUntil(
      () => el.shadowRoot!.textContent?.includes('write_file') ?? false,
      'pending approval never rendered',
      { timeout: 2000 }
    ).catch(() => undefined);
    return el;
  }

  function emit(message: Record<string, unknown>) {
    approvalListeners.forEach((listener) => listener(message));
  }

  function notificationItems(el: ConsoleHeader): HTMLElement[] {
    return Array.from(
      el.shadowRoot!.querySelectorAll<HTMLElement>('.notification-item')
    );
  }

  function names(el: ConsoleHeader): string[] {
    return [...el.shadowRoot!.querySelectorAll('.approval-name')].map((row) =>
      row.textContent!.trim()
    );
  }

  function badge(el: ConsoleHeader): string | undefined {
    return el
      .shadowRoot!.querySelector('.attention-count')
      ?.textContent?.trim();
  }

  function unreadCount(el: ConsoleHeader): number {
    return (el as unknown as { _userNotifications: { read: boolean }[] })
      ._userNotifications.length;
  }

  /**
   * Every way an approval can stop waiting, including the one nobody looked
   * at: a policy bypass approving without review. The badge has to drop for
   * all of them, and none may leave an unread row behind.
   */
  const RESOLUTIONS: { label: string; message: Record<string, unknown> }[] = [
    {
      label: 'approved by another operator',
      message: { type: 'approval_approved', tool_name: 'write_file' },
    },
    {
      label: 'auto-approved by policy with nobody watching',
      message: {
        type: 'approval_approved',
        tool_name: 'write_file',
        status: 'approved',
        auto_approved_reason: 'configured_bypass',
        summary: 'Auto-approved without review: native tool approvals are off',
      },
    },
    {
      label: 'declined',
      message: { type: 'approval_declined', tool_name: 'write_file' },
    },
    {
      label: 'expired',
      message: { type: 'approval_expired', tool_name: 'write_file' },
    },
    {
      label: 'cancelled',
      message: { type: 'approval_cancelled', tool_name: 'write_file' },
    },
  ];

  RESOLUTIONS.forEach(({ label, message }) => {
    it(`drops a request ${label} from the list and the badge`, async () => {
      approvals = [APPROVAL, OTHER_APPROVAL];
      const el = await header();
      expect(names(el)).to.deep.equal(['write_file', 'read_file']);
      expect(badge(el)).to.equal('2');

      emit({ ...message, approval_request_id: 'ar-1' });
      await el.updateComplete;

      expect(names(el), 'pending rows').to.deep.equal(['read_file']);
      expect(badge(el), 'badge').to.equal('1');
      // Nothing was left for the operator to acknowledge.
      expect(notificationItems(el), 'notification rows').to.have.lengthOf(0);
      expect(unreadCount(el), 'stored notifications').to.equal(0);
    });
  });

  it('empties the bell when the last pending request resolves', async () => {
    const el = await header();
    expect(badge(el)).to.equal('1');

    emit({
      type: 'approval_approved',
      approval_request_id: 'ar-1',
      tool_name: 'write_file',
    });
    await el.updateComplete;

    expect(names(el)).to.deep.equal([]);
    expect(badge(el), 'badge is gone, not "1"').to.equal(undefined);
    expect(notificationItems(el)).to.have.lengthOf(0);
    expect(
      el.shadowRoot!.querySelector('.empty-state')?.textContent
    ).to.contain('No new notifications');
  });

  it('ignores a resolution for a request this bell never carried', async () => {
    const el = await header();

    emit({
      type: 'approval_approved',
      approval_request_id: 'somebody-elses-request',
      tool_name: 'deploy',
    });
    await el.updateComplete;

    expect(names(el)).to.deep.equal(['write_file']);
    expect(badge(el)).to.equal('1');
    expect(notificationItems(el), 'notification rows').to.have.lengthOf(0);
    expect(unreadCount(el), 'stored notifications').to.equal(0);
  });

  it('asks for a denial reason and submits it as comment on Enter', async () => {
    const el = await header();
    const sent: { comment?: string }[] = [];
    const original = window.fetch;
    window.fetch = async (input, init) => {
      if (!String(input).endsWith('/decline')) return original(input, init);
      sent.push(JSON.parse(String(init?.body)));
      return Response.json({ status: 'declined' });
    };
    try {
      el.shadowRoot!.querySelector<HTMLElement>(
        '.approval-actions sl-button[variant=danger]'
      )!.click();
      const root = document.querySelector('confirm-dialog')!.shadowRoot!;
      await waitUntil(() => root.activeElement?.localName === 'textarea');
      expect(sent).to.have.length(0);
      const field = root.querySelector('textarea')!;
      field.value = 'Check the date first';
      field.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Enter',
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(() => sent.length === 1);
      expect(sent[0].comment).to.equal('Check the date first');
    } finally {
      window.fetch = original;
      document.querySelector('confirm-dialog')?.remove();
    }
  });

  it('answers a question with the exact option from the pending list', async () => {
    approvals = [
      {
        ...APPROVAL,
        tool_name: 'ask_user',
        question: 'Which rollout color?',
        question_options: ['Blue', 'Dark green'],
        allow_free_text: false,
      },
    ];
    restoreFetch();
    const original = window.fetch;
    let sent: unknown;
    window.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input.toString();
      if (url.endsWith('/approve')) {
        sent = JSON.parse(String(init?.body));
        return Response.json({ status: 'approved' });
      }
      return Response.json(url.includes('/approval-requests') ? approvals : []);
    }) as typeof window.fetch;
    restoreFetch = () => {
      window.fetch = original;
    };
    const el = await header();
    const buttons = [
      ...el.shadowRoot!.querySelectorAll<HTMLElement>(
        '.approval-actions sl-button'
      ),
    ];
    expect(names(el)).to.deep.equal(['Which rollout color?']);
    expect(buttons.map((button) => button.textContent?.trim())).to.deep.equal([
      'Blue',
      'Dark green',
    ]);
    buttons[1].click();
    await waitUntil(
      () => names(el).length === 0,
      'answered question stayed in the bell'
    );
    expect(sent).to.include({ approved: true, selected_option: 'Dark green' });
  });

  it('reads the list for a live event that arrived without details', async () => {
    const el = await header();
    approvals = [
      {
        id: 'large-1',
        tool_name: 'large_tool',
        tool_args: {},
        status: 'pending',
        requested_at: new Date().toISOString(),
      },
    ];
    const before = approvalReads;
    emit({
      type: 'approval_created',
      approval_request_id: 'large-1',
      tool_name: 'large_tool',
      details_omitted: true,
    });
    await waitUntil(() => approvalReads > before, 'the list was not read');
    await waitUntil(() => names(el).includes('large_tool'));
  });

  it('opens a form question from a live event without showing approval buttons', async () => {
    const el = await header();
    emit({
      type: 'approval_created',
      approval_request_id: 'form-1',
      tool_name: 'ask_user',
      tool_args: {
        question: 'Which records should we keep?',
        options: ['None'],
        input_schema: { properties: { records: { type: 'array' } } },
      },
      // Sent beside the arguments: the server says that this is a form.
      question_schema: { properties: { records: { type: 'array' } } },
      has_answer_form: true,
    });
    await el.updateComplete;
    const row = el.shadowRoot!.querySelector('.approval-item')!;
    expect(row.textContent).to.contain('Which records should we keep?');
    expect(row.querySelectorAll('sl-button')).to.have.lengthOf(0);
    expect(
      row.querySelector('.approval-actions a')?.getAttribute('href')
    ).to.equal('/console/approval/form-1');
  });

  for (const newFrame of [false, true]) {
    it(`discards other accounts' approvals before notifying (new frame ${newFrame})`, async () => {
      const el = await header();
      el.newFrame = newFrame;
      el.inboxScope = 'current';
      await el.updateComplete;
      const notice = Object.assign(sinon.stub(), { permission: 'granted' });
      const close = sinon.spy();
      notice.prototype.close = close;
      const stub = sinon.stub(window, 'Notification').value(notice);
      try {
        const event = {
          type: 'approval_created',
          tool_name: 'example_tool',
          approval_request_id: 'another',
          account_id: 'previous',
        };
        emit(event);
        emit({ ...event, type: 'approval_declined' });
        await el.updateComplete;
        expect(notice.called).to.be.false;
        expect(names(el)).not.to.include(event.tool_name);
        emit({ ...event, account_id: 'current' });
        await waitUntil(() => notice.calledOnce, 'no approved desktop alert');
        window.dispatchEvent(new Event('auth-change'));
        expect(close.calledOnce).to.be.true;
        expect(el['shownApprovalNotifications'].size).to.equal(0);
      } finally {
        stub.restore();
      }
    });
  }

  it('checks personal switches before showing desktop alerts', async () => {
    await header();
    const notice = Object.assign(sinon.stub(), { permission: 'granted' });
    notice.prototype.close = sinon.spy();
    const stub = sinon.stub(window, 'Notification').value(notice);
    try {
      for (const id of ['muted', 'allowed']) {
        emit({
          type: 'approval_created',
          approval_request_id: id,
          tool_name: 'inspect',
        });
      }
      await waitUntil(() => notice.called, 'no desktop alert');
      expect(notice.callCount).to.equal(1);
      expect(notice.firstCall.args[1].tag).to.equal('approval-allowed');
    } finally {
      stub.restore();
    }
  });

  it('closes the old browser question notification when a console answer settles it', async () => {
    const close = sinon.spy();
    const FakeNotification = Object.assign(sinon.stub(), {
      permission: 'granted',
    });
    FakeNotification.prototype.close = close;
    const notification = sinon
      .stub(window, 'Notification')
      .value(FakeNotification);
    try {
      const el = await header();
      emit({
        type: 'approval_created',
        approval_request_id: 'question-2',
        tool_name: 'ask_user',
        question: 'Which rollout color?',
        question_options: ['Blue', 'Dark green'],
        allow_free_text: false,
      });
      await el.updateComplete;
      await waitUntil(() => FakeNotification.calledOnce, 'no question alert');
      expect(FakeNotification.firstCall.args[0]).to.equal('Agent question');

      emit({
        type: 'approval_approved',
        approval_request_id: 'question-2',
        tool_name: 'ask_user',
      });
      await el.updateComplete;
      expect(close.calledOnce).to.equal(true);
      expect(names(el)).not.to.include('Which rollout color?');
      expect(el['shownApprovalNotifications'].has('question-2')).to.equal(
        false
      );
    } finally {
      notification.restore();
    }
  });

  it('says nothing about a decision made in this bell', async () => {
    const el = await header();
    const approve = el.shadowRoot!.querySelector<HTMLElement>(
      '.approval-actions sl-button[variant="success"]'
    );
    expect(approve, 'approve button').to.exist;
    approve!.click();
    await waitUntil(
      () => el.shadowRoot!.querySelectorAll('.approval-item').length === 0,
      'approval row never cleared'
    );

    emit({
      type: 'approval_approved',
      approval_request_id: 'ar-1',
      tool_name: 'write_file',
    });
    await el.updateComplete;

    expect(notificationItems(el), 'notification rows').to.have.lengthOf(0);
  });

  it('does not resurrect a resolved row when a later list still says pending', async () => {
    const el = await header();

    emit({
      type: 'approval_approved',
      approval_request_id: 'ar-1',
      tool_name: 'write_file',
    });
    await el.updateComplete;
    expect(names(el)).to.deep.equal([]);

    // The refresh on focus answers with the row still pending, either from a
    // read replica behind the decision or from a response prepared before it.
    window.dispatchEvent(new Event('focus'));
    // approvalReads increments when the request starts, before the list is
    // applied. Wait until that load has finished or the assertion races it.
    await waitUntil(
      () =>
        approvalReads >= 2 &&
        !(el as unknown as { loadingPendingApprovals: boolean })
          .loadingPendingApprovals,
      'refresh never settled'
    );
    await el.updateComplete;

    expect(names(el), 'resolved row came back').to.deep.equal([]);
    expect(badge(el)).to.equal(undefined);
    expect(notificationItems(el)).to.have.lengthOf(0);
  });

  it('does not resurrect a row resolved while a list fetch is in flight', async () => {
    approvals = [APPROVAL, OTHER_APPROVAL];
    const el = await header();
    expect(names(el)).to.deep.equal(['write_file', 'read_file']);

    let release!: () => void;
    gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    window.dispatchEvent(new Event('focus'));
    await waitUntil(() => approvalReads >= 2, 'refresh never started');

    emit({
      type: 'approval_declined',
      approval_request_id: 'ar-1',
      tool_name: 'write_file',
    });
    await el.updateComplete;
    expect(names(el)).to.deep.equal(['read_file']);

    release();
    gate = null;
    await waitUntil(
      () => names(el).length > 0,
      'in-flight answer never applied'
    );
    await el.updateComplete;

    expect(names(el), 'resolved row came back').to.deep.equal(['read_file']);
    expect(badge(el)).to.equal('1');
    expect(notificationItems(el)).to.have.lengthOf(0);
  });

  it('forgets a resolution once the server list agrees', async () => {
    const el = await header();
    emit({
      type: 'approval_approved',
      approval_request_id: 'ar-1',
      tool_name: 'write_file',
    });
    await el.updateComplete;

    const held = (el as unknown as { resolvedApprovals: Map<string, number> })
      .resolvedApprovals;
    expect(held.has('ar-1'), 'held back until the server agrees').to.be.true;

    approvals = [];
    window.dispatchEvent(new Event('focus'));
    // approvalReads increments when the request starts, before the held id
    // is dropped. Wait until that load has finished or the size check races it.
    await waitUntil(
      () =>
        approvalReads >= 2 &&
        !(el as unknown as { loadingPendingApprovals: boolean })
          .loadingPendingApprovals,
      'refresh never settled'
    );
    await el.updateComplete;

    // A tab left open for a day must not accumulate one entry per approval.
    expect(held.size, 'resolved ids held').to.equal(0);
  });

  it('keeps a notification with no target reachable and marks it read', async () => {
    const el = await header();
    // The websocket also pushes notifications that carry no href (a budget
    // alert, a role change). Clicking one still marks it read, so it is a
    // control, and role="presentation" on a control tells a screen reader the
    // opposite of what it does.
    (el as unknown as { _userNotifications: unknown[] })._userNotifications = [
      {
        id: 'n-1',
        type: 'system',
        title: 'Budget threshold reached',
        message: '',
        created_at: new Date().toISOString(),
        read: false,
      },
    ];
    el.requestUpdate();
    await el.updateComplete;

    const item = notificationItems(el)[0];
    expect(item.getAttribute('role')).to.equal('button');
    expect(item.getAttribute('tabindex')).to.equal('0');

    item.click();
    await el.updateComplete;

    expect(notificationItems(el)[0].classList.contains('unread')).to.be.false;
    // Nothing to open, so nothing was opened.
    expect(routes).to.deep.equal([]);
  });

  it('opens a notification that names a destination and marks it read', async () => {
    const el = await header();
    (el as unknown as { _userNotifications: unknown[] })._userNotifications = [
      {
        id: 'n-2',
        type: 'policy_added',
        title: 'Policy assigned',
        message: 'Production guardrails',
        created_at: new Date().toISOString(),
        read: false,
        href: '/console/policies',
      },
    ];
    el.requestUpdate();
    await el.updateComplete;

    const item = notificationItems(el)[0];
    expect(item.getAttribute('data-href')).to.equal('/console/policies');
    item.click();
    await el.updateComplete;

    expect(routes).to.deep.equal(['/console/policies']);
    expect(item.classList.contains('unread')).to.be.false;
  });

  it('says when the agent behind a request has gone', async () => {
    const el = await header();
    const time = () =>
      el.shadowRoot!.querySelector('.approval-time')!.textContent;
    expect(time()).to.contain('Expires');

    const loaded = (
      el as unknown as { _pendingApprovals: Array<Record<string, unknown>> }
    )._pendingApprovals;
    loaded[0].rule_context = { caller_stopped_at: new Date().toISOString() };
    el.requestUpdate();
    await el.updateComplete;

    expect(time()).to.contain('Agent no longer waiting');
    expect(time()).to.not.contain('Expires');
  });

  it('drops an approval that expires while the tab stays open', async () => {
    const el = await header();

    // It loaded live, so the load-time filter is not what is under test here.
    expect(el.shadowRoot!.querySelectorAll('.approval-item').length).to.equal(
      1
    );
    expect(el.shadowRoot!.querySelector('.attention-count')).to.exist;

    // Nothing arrives when an approval times out, so the only thing between a
    // dead request and the badge is the filter on read.
    const loaded = (
      el as unknown as { _pendingApprovals: Array<{ expires_at?: string }> }
    )._pendingApprovals;
    loaded[0].expires_at = new Date(Date.now() - 1_000).toISOString();
    el.requestUpdate();
    await el.updateComplete;

    expect(el.shadowRoot!.querySelectorAll('.approval-item').length).to.equal(
      0
    );
    expect(el.shadowRoot!.querySelector('.attention-count')).to.not.exist;
  });

  it('links "View all" to the approvals page with a real href', async () => {
    const el = await header();
    const link = el
      .shadowRoot!.querySelector<HTMLAnchorElement>('.approval-list')!
      .parentElement!.querySelector<HTMLAnchorElement>('a.section-link')!;
    expect(link.getAttribute('href')).to.equal('/console/approvals');
  });

  it('reaches a pending approval from the keyboard through its name', async () => {
    const el = await header();
    const name = el.shadowRoot!.querySelector<HTMLAnchorElement>(
      '.approval-item a.approval-name'
    )!;
    expect(name.getAttribute('href')).to.equal('/console/approval/ar-1');
    // The row's own buttons stay reachable: the row is not a role="link"
    // that would flatten them.
    const row = el.shadowRoot!.querySelector('.approval-item')!;
    expect(row.getAttribute('role')).to.equal(null);

    // A click on the name is the router's (the href), not the row's too.
    name.addEventListener('click', (event) => event.preventDefault(), {
      once: true,
    });
    name.click();
    expect(routes).to.deep.equal([]);

    // Anywhere else on the row still opens it for a mouse.
    (row.querySelector('.approval-time') as HTMLElement).click();
    expect(routes).to.deep.equal(['/console/approval/ar-1']);
  });

  it('names the pending count in the bell label', async () => {
    const el = await header();
    const bell = el.shadowRoot!.querySelector(
      '.notification-button sl-icon-button'
    )!;
    expect(bell.getAttribute('label')).to.equal('Notifications, 1 pending');

    emit({ type: 'approval_approved', approval_request_id: 'ar-1' });
    await el.updateComplete;
    expect(bell.getAttribute('label')).to.equal('Notifications');
  });

  it('tells the operator when a decision from the bell fails', async () => {
    restoreFetch();
    const original = window.fetch;
    window.fetch = (async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/approve')) {
        return new Response(
          JSON.stringify({ detail: 'This approval request has expired.' }),
          { status: 409, headers: { 'Content-Type': 'application/json' } }
        );
      }
      const body = url.includes('/users/me')
        ? USER
        : url.includes('/features')
          ? {
              edition: 'cloud',
              server_version: '1.2.3',
              features: {},
              plugins: [{ name: 'billing' }],
            }
          : url.includes('/approval-requests')
            ? approvals
            : [];
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }) as typeof window.fetch;
    restoreFetch = () => {
      window.fetch = original;
    };

    const el = await header();
    el.shadowRoot!.querySelector<HTMLElement>(
      '.approval-actions sl-button[variant="success"]'
    )!.click();

    await waitUntil(
      () =>
        Array.from(document.querySelectorAll('sl-alert')).some((alert) =>
          alert.textContent?.includes('This approval request has expired.')
        ),
      'no toast for the failed approval'
    );
    const alert = Array.from(document.querySelectorAll('sl-alert')).find((a) =>
      a.textContent?.includes('This approval request has expired.')
    ) as HTMLElement & { variant: string };
    expect(alert.variant).to.equal('danger');
    // The row stays: nothing was decided.
    expect(names(el)).to.deep.equal(['write_file']);
    document.querySelectorAll('sl-alert').forEach((a) => a.remove());
  });
});

describe('console-header desktop notification permission', () => {
  let restoreFetch: () => void;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    restoreFetch = stubFetch();
  });

  afterEach(() => {
    restoreFetch();
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('does not prompt on load, only when the bell is clicked', async () => {
    if (!('Notification' in window)) return;
    sinon.stub(Notification, 'permission').get(() => 'default');
    const request = sinon
      .stub(Notification, 'requestPermission')
      .resolves('default');

    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await el.updateComplete;
    expect(request, 'no prompt before the person does anything').to.not.have
      .been.called;

    el.shadowRoot!.querySelector<HTMLElement>('.notification-button')!.click();
    expect(request).to.have.been.calledOnce;
  });

  /**
   * A websocket message is not a user gesture: browsers ignore (or count
   * against the site) a permission prompt raised from one. An execution
   * start only shows a notification the person already allowed.
   */
  describe('on a websocket execution start', () => {
    let receiveFlowUpdate: Parameters<
      typeof unifiedWebSocketManager.subscribe
    >[1];
    let FakeNotification: sinon.SinonStub & {
      permission: NotificationPermission;
      requestPermission: sinon.SinonStub;
    };

    beforeEach(() => {
      sinon
        .stub(unifiedWebSocketManager, 'subscribe')
        .callsFake((topic, cb) => {
          if (topic === 'flow_executions') receiveFlowUpdate = cb;
          return () => {};
        });
      FakeNotification = Object.assign(sinon.stub(), {
        permission: 'default' as NotificationPermission,
        requestPermission: sinon.stub().resolves('default'),
      });
      FakeNotification.prototype.close = () => {};
      sinon.replace(
        window,
        'Notification',
        FakeNotification as unknown as typeof Notification
      );
    });

    async function startExecution(id: string): Promise<void> {
      const el = await fixture<ConsoleHeader>(
        html`<console-header></console-header>`
      );
      await el.updateComplete;
      receiveFlowUpdate({
        type: 'execution_started',
        execution_id: id,
        flow_id: 'flow-1',
        timestamp: '2030-01-01T12:00:00Z',
        payload: { status: 'RUNNING', flow_name: 'Nightly sweep' },
      } as never);
    }

    it('does not ask for permission while it is still undecided', async () => {
      await startExecution('exec-1');
      // Plain counts: a failing sinon-chai assertion on these stubs hangs
      // the runner while it serialises the stub.
      expect(FakeNotification.requestPermission.callCount).to.equal(0);
      expect(FakeNotification.callCount, 'no notification shown').to.equal(0);
    });

    it('shows the notification once permission was granted', async () => {
      FakeNotification.permission = 'granted';
      await startExecution('exec-2');
      expect(FakeNotification.requestPermission.callCount).to.equal(0);
      expect(FakeNotification.callCount).to.equal(1);
      expect(FakeNotification.firstCall.args[0]).to.equal(
        'Flow Execution Started'
      );
    });
  });

  it('fits the dropdown on a phone', () => {
    const cssText = (
      customElements.get('console-header') as unknown as {
        styles: { cssText: string };
      }
    ).styles.cssText;
    expect(cssText).to.contain('min-width: min(380px, calc(100vw - 16px))');
  });
});

describe('console-header approval deadlines', () => {
  const NOW = Date.parse('2030-01-01T12:00:00Z');
  let clock: sinon.SinonFakeTimers;
  let restoreFetch: () => void;
  let el: ConsoleHeader;
  let approvals: Record<string, unknown>[];
  let approvalReads: number;
  let receiveApproval: Parameters<typeof unifiedWebSocketManager.subscribe>[1];
  let changeState: Parameters<typeof unifiedWebSocketManager.onStateChange>[0];
  let unsubscribeState: sinon.SinonSpy;

  function approval(id: string, delay?: number): Record<string, unknown> {
    return {
      id,
      tool_name: id,
      status: 'pending',
      requested_at: new Date(NOW).toISOString(),
      // Backend timestamps without a timezone must still be read as UTC.
      expires_at:
        delay === undefined
          ? null
          : new Date(NOW + delay).toISOString().replace('Z', ''),
    };
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    clock = sinon.useFakeTimers({
      now: NOW,
      toFake: ['Date', 'setTimeout', 'clearTimeout'],
    });
    approvals = [];
    approvalReads = 0;
    restoreFetch = stubFetch(() => {
      approvalReads++;
      return approvals;
    });
    sinon.stub(unifiedWebSocketManager, 'subscribe').callsFake((topic, cb) => {
      if (topic === 'approvals') receiveApproval = cb;
      return () => {};
    });
    unsubscribeState = sinon.spy();
    sinon.stub(unifiedWebSocketManager, 'onStateChange').callsFake((cb) => {
      changeState = cb;
      return unsubscribeState;
    });
    if ('Notification' in window) {
      sinon.stub(Notification, 'requestPermission').resolves('denied');
    }
  });

  afterEach(() => {
    el?.remove();
    clock.restore();
    sinon.restore();
    restoreFetch();
    localStorage.removeItem('accessToken');
  });

  /**
   * Fetch + json() are native promises, so a single tickAsync(0) can fire
   * the coalesced refresh timer without the list answer landing. Flush
   * microtasks without advancing expiry timers (those are at least 1ms).
   */
  async function flushApprovalReads(count: number): Promise<void> {
    for (let i = 0; i < 25; i++) {
      await Promise.resolve();
      await clock.tickAsync(0);
      await el.updateComplete;
      if (approvalReads >= count && !el['loadingPendingApprovals']) return;
    }
    expect(approvalReads, 'approval fetch did not start').to.be.at.least(count);
    expect(el['loadingPendingApprovals'], 'approval response did not settle').to
      .be.false;
  }

  async function mount(): Promise<void> {
    el = await fixture<ConsoleHeader>(html`<console-header></console-header>`);
    await flushApprovalReads(1);
  }

  function names(): string[] {
    return [...el.shadowRoot!.querySelectorAll('.approval-name')].map((row) =>
      row.textContent!.trim()
    );
  }

  function badge(): string | undefined {
    return el
      .shadowRoot!.querySelector('.attention-count')
      ?.textContent?.trim();
  }

  it('omits already-expired requests from the pending menu and badge', async () => {
    approvals = [approval('alive', 5_000), approval('already-expired', -1_000)];
    await mount();
    expect(names()).to.deep.equal(['alive']);
    expect(badge()).to.equal('1');
    expect(
      el.shadowRoot!.querySelector('.section-count')!.textContent
    ).to.contain('(1)');
    expect(clock.countTimers()).to.equal(1);
  });

  it('ignores a websocket create whose deadline has already passed', async () => {
    approvals = [approval('alive', 5_000)];
    await mount();
    receiveApproval({
      ...approval('stale', -1_000),
      type: 'approval_created',
      approval_request_id: 'stale',
    });
    await clock.tickAsync(0);
    await el.updateComplete;
    expect(names()).to.deep.equal(['alive']);
    expect(badge()).to.equal('1');
  });

  it('removes expired rows, decision buttons and badge at each deadline without a message', async () => {
    approvals = [approval('first', 1_000), approval('second', 3_000)];
    await mount();
    expect(names()).to.deep.equal(['first', 'second']);
    expect(badge()).to.equal('2');
    expect(clock.countTimers()).to.equal(1);
    await clock.tickAsync(1_000);
    await el.updateComplete;
    expect(names()).to.deep.equal(['second']);
    expect(badge()).to.equal('1');
    expect(
      el.shadowRoot!.querySelector('.section-count')!.textContent
    ).to.contain('(1)');
    await clock.tickAsync(2_000);
    await el.updateComplete;
    expect(names()).to.deep.equal([]);
    expect(el.shadowRoot!.querySelector('.approval-actions')).to.not.exist;
    expect(badge()).to.equal(undefined);
    expect(approvalReads).to.equal(1);
  });

  it('drops expired rows from updated() and converges without looping', async () => {
    approvals = [approval('first', 1_000), approval('second', 5_000)];
    await mount();
    const header = el as ConsoleHeader & {
      pruneAndScheduleApprovalExpiry: () => void;
    };
    const prune = sinon.spy(header, 'pruneAndScheduleApprovalExpiry');
    await clock.tickAsync(1_000);
    await el.updateComplete;
    await el.updateComplete;
    await clock.tickAsync(0);
    await el.updateComplete;
    expect(names()).to.deep.equal(['second']);
    expect(badge()).to.equal('1');
    // Timer callback prunes once; updated() prunes once more and the
    // length-equality check stops further _pendingApprovals writes.
    expect(prune.callCount).to.equal(2);
    expect(clock.countTimers()).to.equal(1);
    expect(approvalReads).to.equal(1);
  });

  it('keeps requests without deadlines and handles deadlines beyond the browser timer limit', async () => {
    approvals = [approval('indefinite'), approval('distant', 3_000_000_000)];
    await mount();
    await clock.tickAsync(2_147_483_647);
    await el.updateComplete;
    expect(names()).to.deep.equal(['indefinite', 'distant']);
    await clock.tickAsync(3_000_000_000 - 2_147_483_647);
    await el.updateComplete;
    expect(names()).to.deep.equal(['indefinite']);
    expect(badge()).to.equal('1');
    expect(clock.countTimers()).to.equal(0);
    expect(approvalReads).to.equal(1);
  });

  it('reschedules when a websocket request has an earlier deadline', async () => {
    approvals = [approval('later', 5_000)];
    await mount();
    receiveApproval({
      ...approval('earlier', 1_000),
      type: 'approval_created',
      approval_request_id: 'earlier',
    });
    await el.updateComplete;
    await clock.tickAsync(1_000);
    await el.updateComplete;
    expect(names()).to.deep.equal(['later']);
    expect(badge()).to.equal('1');
    await clock.tickAsync(4_000);
    await el.updateComplete;
    expect(names()).to.deep.equal([]);
  });

  it('prunes on focus after sleep and refreshes requests missed while away', async () => {
    approvals = [approval('expired-while-asleep', 1_000)];
    await mount();
    clock.setSystemTime(NOW + 2_000);
    approvals = [approval('new-request', 10_000)];
    window.dispatchEvent(new Event('focus'));
    changeState(ConnectionState.CONNECTED);
    window.dispatchEvent(new Event('focus'));
    await flushApprovalReads(2);
    expect(names()).to.deep.equal(['new-request']);
    expect(badge()).to.equal('1');
    expect(approvalReads).to.equal(2);
  });

  it('refreshes when a hidden tab becomes visible', async () => {
    approvals = [approval('expires-hidden', 1_000)];
    await mount();
    const visibility = sinon.stub(document, 'visibilityState');
    visibility.get(() => 'hidden');
    document.dispatchEvent(new Event('visibilitychange'));
    expect(approvalReads).to.equal(1);
    clock.setSystemTime(NOW + 2_000);
    approvals = [approval('visible-request', 10_000)];
    visibility.get(() => 'visible');
    document.dispatchEvent(new Event('visibilitychange'));
    await flushApprovalReads(2);
    expect(names()).to.deep.equal(['visible-request']);
    expect(badge()).to.equal('1');
    expect(approvalReads).to.equal(2);
  });

  it('refreshes on websocket reconnection and unregisters the state listener on removal', async () => {
    approvals = [approval('resolved-offline', 5_000)];
    await mount();
    approvals = [];
    changeState(ConnectionState.CONNECTED);
    await flushApprovalReads(2);
    expect(names()).to.deep.equal([]);
    expect(badge()).to.equal(undefined);
    expect(approvalReads).to.equal(2);
    el.remove();
    expect(unsubscribeState.calledOnce).to.equal(true);
  });

  it('reads the bell counts once when it mounts while the socket connects', async () => {
    // Before #1590 the mount read both counts and the CONNECTED callback that
    // follows a moment later read them again: two identical requests each.
    sinon
      .stub(unifiedWebSocketManager, 'getState')
      .returns(ConnectionState.CONNECTING);
    approvals = [approval('waiting', 5_000)];
    el = await fixture<ConsoleHeader>(html`<console-header></console-header>`);
    await clock.tickAsync(0);
    expect(approvalReads).to.equal(0);
    changeState(ConnectionState.CONNECTED);
    await flushApprovalReads(1);
    expect(approvalReads).to.equal(1);
    expect(names()).to.deep.equal(['waiting']);
    // The fallback was cancelled by the connect.
    await clock.tickAsync(INITIAL_LIVE_COUNTS_FALLBACK_MS);
    expect(approvalReads).to.equal(1);
  });

  it('opens promptly during socket startup and cancels the fallback', async () => {
    sinon
      .stub(unifiedWebSocketManager, 'getState')
      .returns(ConnectionState.CONNECTING);
    el = await fixture<ConsoleHeader>(html`<console-header></console-header>`);
    const dropdown = el
      .shadowRoot!.querySelector('.notification-button')!
      .closest('sl-dropdown')!;
    expect(approvalReads).to.equal(0);
    dropdown.dispatchEvent(new CustomEvent('sl-show'));
    dropdown.dispatchEvent(new CustomEvent('sl-show'));
    await clock.tickAsync(1);
    await flushApprovalReads(1);
    await clock.tickAsync(INITIAL_LIVE_COUNTS_FALLBACK_MS);
    expect(approvalReads).to.equal(1);
  });

  it('falls back to a direct read when the socket never connects', async () => {
    sinon
      .stub(unifiedWebSocketManager, 'getState')
      .returns(ConnectionState.CONNECTING);
    approvals = [approval('waiting', 60_000)];
    el = await fixture<ConsoleHeader>(html`<console-header></console-header>`);
    await clock.tickAsync(INITIAL_LIVE_COUNTS_FALLBACK_MS - 1);
    expect(approvalReads).to.equal(0);
    // The fallback fires, then the coalesced approvals refresh it schedules.
    await clock.tickAsync(1);
    await clock.tickAsync(1);
    await flushApprovalReads(1);
    expect(approvalReads).to.equal(1);
    expect(names()).to.deep.equal(['waiting']);
  });

  it('cancels expiry work on removal and refreshes after the element reconnects', async () => {
    approvals = [approval('expires-detached', 1_000)];
    await mount();
    el.remove();
    const timersAfterRemoval = clock.countTimers();
    expect(timersAfterRemoval).to.equal(0);
    window.dispatchEvent(new Event('focus'));
    await clock.tickAsync(2_000);
    expect(approvalReads).to.equal(1);
    document.body.append(el);
    await flushApprovalReads(2);
    expect(names()).to.deep.equal([]);
    expect(badge()).to.equal(undefined);
    expect(approvalReads).to.equal(2);
  });
});

/**
 * The bell's in-flight count against the database.
 *
 * `_runningExecutions` is fetched once on connect and then maintained from
 * websocket status updates alone. A run stopped while it was still queued is
 * never dispatched to an orchestrator, so nothing publishes a status update
 * for it, and the bell went on counting runs the database had already marked
 * STOPPED: ten "pending" against zero PENDING rows, until a reload.
 */
describe('console-header in-flight executions', () => {
  let restoreFetch: () => void;
  let rows: unknown[];
  let executionRequests: number;

  const pendingRow = (n: number) => ({
    id: `exec-${n}`,
    flow_id: 'flow-1',
    flow_name: 'Automated runs',
    status: 'PENDING',
    start_time: '2026-09-15T15:25:00Z',
    end_time: null,
  });

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    rows = Array.from({ length: 10 }, (_, index) => pendingRow(index));
    executionRequests = 0;
    const original = window.fetch;
    window.fetch = (async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/flows/executions')) {
        executionRequests += 1;
        return new Response(JSON.stringify(rows), { status: 200 });
      }
      const body = url.includes('/users/me') ? USER : [];
      return new Response(JSON.stringify(body), { status: 200 });
    }) as typeof window.fetch;
    restoreFetch = () => {
      window.fetch = original;
    };
  });

  afterEach(() => {
    restoreFetch();
    localStorage.removeItem('accessToken');
  });

  function inFlight(el: ConsoleHeader): number {
    return (el as unknown as { _runningExecutions: unknown[] })
      ._runningExecutions.length;
  }

  async function header(): Promise<ConsoleHeader> {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await el.updateComplete;
    await waitUntil(() => inFlight(el) === 10, 'in-flight runs never loaded');
    return el;
  }

  it('links "View all" to the executions list that exists', async () => {
    const el = await header();
    const link = el
      .shadowRoot!.querySelector('.execution-list')!
      .parentElement!.querySelector('a.section-link')!;
    // /console/flow-executions was never a route; it fell through to the
    // full-page 404 outside the console chrome.
    expect(link.getAttribute('href')).to.equal('/console/flows/executions');
    expect(el.shadowRoot!.querySelectorAll('.execution-item').length).to.equal(
      10
    );
    expect(el.shadowRoot!.querySelector('.notification-badge')).not.to.exist;
  });

  it('opens a running execution from the keyboard', async () => {
    const routes: string[] = [];
    const go = sinon.stub(Router, 'go').callsFake((path: any) => {
      routes.push(String(path));
      return true;
    });
    try {
      const el = await header();
      const row = el.shadowRoot!.querySelector<HTMLElement>('.execution-item')!;
      expect(row.getAttribute('role')).to.equal('link');
      expect(row.getAttribute('tabindex')).to.equal('0');
      expect(row.getAttribute('data-href')).to.equal(
        '/console/flows/executions/exec-0'
      );
      row.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
      );
      row.dispatchEvent(
        new KeyboardEvent('keydown', { key: ' ', bubbles: true })
      );
      expect(routes).to.deep.equal([
        '/console/flows/executions/exec-0',
        '/console/flows/executions/exec-0',
      ]);
    } finally {
      go.restore();
    }
  });

  it('recounts the runs in flight when the tab becomes visible again', async () => {
    const el = await header();
    rows = [];

    document.dispatchEvent(new Event('visibilitychange'));

    await waitUntil(
      () => inFlight(el) === 0,
      'the bell kept counting stopped runs'
    );
  });

  it('recounts the runs in flight when the window regains focus', async () => {
    const el = await header();
    rows = [];

    window.dispatchEvent(new Event('focus'));

    await waitUntil(
      () => inFlight(el) === 0,
      'the bell kept counting stopped runs'
    );
  });

  it('drops a run the server no longer reports as in flight', async () => {
    const el = await header();
    rows = [pendingRow(0)];

    window.dispatchEvent(new Event('focus'));

    await waitUntil(() => inFlight(el) === 1, 'the count never narrowed');
    expect(executionRequests).to.be.greaterThan(1);
  });
});

/**
 * Bell notifications are session-only: they come from account events on the
 * 'system' channel, and the header makes no request for past notifications.
 */
describe('console-header system notifications', () => {
  let systemListeners: Array<(message: any) => void>;
  let urls: string[];
  let restoreFetch: () => void;
  let restoreSubscribe: () => void;
  let logSpy: sinon.SinonSpy;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    systemListeners = [];
    urls = [];
    const innerRestore = stubFetch();
    const stubbed = window.fetch;
    window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      urls.push(typeof input === 'string' ? input : input.toString());
      return stubbed(input, init);
    }) as typeof window.fetch;
    restoreFetch = innerRestore;

    const originalSubscribe = unifiedWebSocketManager.subscribe;
    unifiedWebSocketManager.subscribe = ((
      topic: string,
      callback: (message: any) => void
    ) => {
      if (topic === 'system') systemListeners.push(callback);
      return () => {};
    }) as typeof unifiedWebSocketManager.subscribe;
    restoreSubscribe = () => {
      unifiedWebSocketManager.subscribe = originalSubscribe;
    };
    logSpy = sinon.spy(console, 'log');
  });

  afterEach(() => {
    logSpy.restore();
    restoreFetch();
    restoreSubscribe();
    localStorage.removeItem('accessToken');
  });

  function stored(el: ConsoleHeader): { title: string; read: boolean }[] {
    return (
      el as unknown as {
        _userNotifications: { title: string; read: boolean }[];
      }
    )._userNotifications;
  }

  it('starts empty and never asks the server for past notifications', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await el.updateComplete;

    expect(stored(el)).to.deep.equal([]);
    expect(urls.some((url) => url.includes('notification'))).to.equal(false);
  });

  it('keeps runner polling quiet, preserves rows on failure and avoids overlapping polls', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => !!el.shadowRoot!.querySelector('.empty-state'));
    systemListeners[0]({
      type: 'role_changed',
      id: 'local',
      title: 'Role updated',
    });
    el['runnerNoticesEnabled'] = true;
    const respond = window.fetch;
    let calls = 0;
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    window.fetch = async (input, init) => {
      if (String(input).includes('/runner-notices')) {
        calls++;
        await gate;
        return new Response('{}', { status: 500 });
      }
      return respond(input, init);
    };
    const first = el['refreshRunnerNotices']();
    const second = el['refreshRunnerNotices']();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('.bell-status')).not.to.exist;
    release();
    await Promise.all([first, second]);
    await el.updateComplete;
    expect(calls).to.equal(1);
    expect(el.shadowRoot!.textContent).to.contain(
      'Could not check runner notifications'
    );
    expect(
      el.shadowRoot!.querySelector('.notification-item')?.textContent
    ).to.contain('Role updated');
  });

  it('loads owner runner notices into the bell and deduplicates refreshes', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    const previous = window.fetch;
    window.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes('/runner-notices'))
        return new Response(
          JSON.stringify([
            {
              id: 'runner-notice',
              title: 'Runner session started',
              message: 'Jane started Claude Code on Workstation in api.',
              href: '/console/runners',
              created_at: new Date().toISOString(),
            },
          ]),
          { status: 200 }
        );
      return previous(input, init);
    }) as typeof window.fetch;
    try {
      (el as any).runnerNoticesEnabled = true;
      await (el as any).refreshRunnerNotices();
      await (el as any).refreshRunnerNotices();
      await el.updateComplete;
      expect(stored(el)).to.have.lengthOf(1);
      expect(stored(el)[0].title).to.equal('Runner session started');
      expect(el.shadowRoot!.textContent).to.contain('Jane started Claude Code');
    } finally {
      window.fetch = previous;
    }
  });

  it('makes every counted notification reachable beyond five and decrements on read', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    for (let i = 0; i < 27; i++) {
      systemListeners[0]({
        type: 'role_changed',
        id: String(i),
        title: 'Updated',
      });
    }
    await el.updateComplete;
    const root = el.shadowRoot!;
    const badge = () =>
      root.querySelector('.notification-badge')?.textContent?.trim();
    expect(badge()).to.equal('27');
    expect(root.querySelectorAll('.notification-item').length).to.equal(10);
    const older = root.querySelector<HTMLElement>(
      '.notice-pages sl-button:last-child'
    )!;
    older.click();
    await el.updateComplete;
    older.click();
    await el.updateComplete;
    const rows = root.querySelectorAll<HTMLElement>(
      '.notification-item.unread'
    );
    expect(rows.length).to.equal(7);
    rows[6].click();
    await el.updateComplete;
    expect(badge()).to.equal('26');
    expect(root.querySelectorAll('.notification-item.unread').length).to.equal(
      6
    );
  });

  it('adds an unread notification for an account event without logging it', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await el.updateComplete;
    expect(systemListeners).to.have.lengthOf(1);

    systemListeners[0]({
      type: 'role_changed',
      id: 'n-role',
      title: 'Your role changed',
      message: 'You are now an admin',
    });
    await el.updateComplete;

    expect(stored(el)).to.have.lengthOf(1);
    expect(stored(el)[0].title).to.equal('Your role changed');
    expect(stored(el)[0].read).to.equal(false);
    expect(logSpy.called).to.equal(false);
  });
});

/**
 * The header owns the approval fetch; the shell only reads the count it
 * publishes so the Approvals nav badge never needs a second request.
 */
describe('console-header pending-approvals publish', () => {
  let restoreFetch: () => void;
  let published: number[];

  const onPending = (event: Event) => {
    published.push((event as CustomEvent<number>).detail);
  };

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    published = [];
    window.addEventListener(PENDING_APPROVALS_EVENT, onPending);
  });

  afterEach(() => {
    window.removeEventListener(PENDING_APPROVALS_EVENT, onPending);
    restoreFetch();
    localStorage.removeItem('accessToken');
  });

  it('publishes the unexpired pending count after the initial load', async () => {
    restoreFetch = stubFetch(() => [
      {
        id: 'ar-1',
        tool_name: 'write_file',
        tool_args: {},
        status: 'pending',
        requested_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 600_000).toISOString(),
        execution_id: 'exec-1',
      },
    ]);

    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => published.includes(1), 'count never published', {
      timeout: 2000,
    });
    expect(published).to.include(1);
    el.remove();
  });

  it('publishes zero once expired rows are pruned', async () => {
    restoreFetch = stubFetch(() => [
      {
        id: 'ar-expired',
        tool_name: 'write_file',
        tool_args: {},
        status: 'pending',
        requested_at: new Date().toISOString(),
        expires_at: new Date(Date.now() - 1_000).toISOString(),
        execution_id: 'exec-1',
      },
    ]);

    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => published.length > 0, 'count never published', {
      timeout: 2000,
    });
    expect(published).to.include(0);
    expect(published).to.not.include(1);
    el.remove();
  });
});

describe('console header branded help', () => {
  let restore: () => void;
  let original: unknown;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    original = (window as any).BRAND_CONFIG;
    (window as any).BRAND_CONFIG = {
      name: 'Example',
      docs_url: 'https://example.com/docs',
      changelog_url: 'https://example.com/releases',
      report_issue_url: 'https://example.com/support',
    };
    restore = stubFetch();
  });
  afterEach(() => {
    restore();
    localStorage.removeItem('accessToken');
    (window as any).BRAND_CONFIG = original;
  });
  it('uses the backend release for the blog link and inherits menu typography', async () => {
    (window as any).BRAND_CONFIG.changelog_url =
      'https://preloop.ai/blog/preloop-{version}';
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => el.shadowRoot!.textContent!.includes('v1.2.3'));
    const links = el.shadowRoot!.querySelectorAll('.help-menu sl-menu-item a');
    expect(links[1].getAttribute('href')).to.equal(
      'https://preloop.ai/blog/preloop-1-2-3'
    );
    const styles = getComputedStyle(links[1]);
    expect(styles.textDecorationLine).to.equal('none');
    expect(styles.color).to.equal(
      getComputedStyle(
        links[1].parentElement!.shadowRoot!.querySelector('[part=base]')!
      ).color
    );
    const open = sinon.stub(window, 'open');
    try {
      (links[1].parentElement as HTMLElement).click();
      expect(open).to.have.been.calledOnceWith(
        'https://preloop.ai/blog/preloop-1-2-3',
        '_blank',
        'noopener'
      );
    } finally {
      open.restore();
    }
  });

  // protects=an edition image shows its installed release in the footer;
  // fails_when=the footer shows the bundled open-source package version;
  // no_claim=server is stubbed.
  it('shows the product release version when the server reports one', async () => {
    const original = window.fetch;
    window.fetch = (async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url.includes('/users/me')
        ? USER
        : url.includes('/features')
          ? {
              edition: 'enterprise',
              server_version: '1.2.3',
              product_version: '2.0.0-rc.1',
              features: {},
              plugins: [],
            }
          : [];
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }) as typeof window.fetch;
    try {
      invalidateApiCaches();
      const el = await fixture<ConsoleHeader>(
        html`<console-header></console-header>`
      );
      await waitUntil(() =>
        el.shadowRoot!.textContent!.includes('v2.0.0-rc.1')
      );
      expect(el.shadowRoot!.textContent).not.to.contain('v1.2.3');
    } finally {
      window.fetch = original;
      invalidateApiCaches();
    }
  });

  it('opens an accessible menu with branded links and the backend version', async () => {
    const el = await fixture<ConsoleHeader>(
      html`<console-header></console-header>`
    );
    await waitUntil(() => el.shadowRoot!.textContent!.includes('v1.2.3'));
    const dropdown = el.shadowRoot!.querySelector('.help-menu') as any;
    const trigger = dropdown.querySelector('sl-icon-button') as any;
    expect(trigger.label).to.equal('Help');
    await trigger.updateComplete;
    const button = trigger.shadowRoot.querySelector('button');
    button.focus();
    button.click();
    await waitUntil(() => dropdown.open);
    const links = Array.from(
      dropdown.querySelectorAll('sl-menu-item a')
    ) as Element[];
    expect(links.map((link) => link.getAttribute('href'))).to.deep.equal([
      'https://example.com/docs',
      'https://example.com/releases',
      'https://example.com/support',
    ]);
    expect(dropdown.textContent.replace(/\s+/g, ' ')).to.contain(
      'Example v1.2.3'
    );
    for (const link of links)
      expect(link.getAttribute('rel')).to.equal('noopener');
    const open = sinon.stub(window, 'open');
    try {
      const item = dropdown.querySelector('sl-menu-item');
      dropdown.querySelector('sl-menu').setCurrentItem(item);
      item.focus();
      item.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Enter',
          bubbles: true,
          composed: true,
        })
      );
      expect(open).to.have.been.calledOnceWith(
        'https://example.com/docs',
        '_blank',
        'noopener'
      );
    } finally {
      open.restore();
    }
  });
});
