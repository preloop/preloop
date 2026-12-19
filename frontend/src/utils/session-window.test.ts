import { expect } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { sessionCasePath } from './runtime-session-route';
import {
  openSessionWindow,
  parseSessionCaseQuery,
  resetSessionWindowsForTests,
  sessionCaseHref,
  sessionCopyLink,
  sessionHref,
  SessionSync,
  sessionWindowName,
  talkAliasTarget,
  type SessionHint,
} from './session-window';
import {
  sessionDocumentTitle,
  sessionShortId,
  sessionTabLabel,
  sessionTitle,
} from './session-title';

const ONE = '10420000-0000-4000-8000-000000000001';
const TWO = '20000000-0000-4000-8000-000000000002';
const THREE = '30000000-0000-4000-8000-000000000003';

const gesture = (init: MouseEventInit = {}): MouseEvent =>
  new MouseEvent('click', { cancelable: true, ...init });

function fakeWindow(href: string): Window & { focus: sinon.SinonSpy } {
  return {
    focus: sinon.spy(),
    closed: false,
    location: { href: location.origin + href },
  } as unknown as Window & { focus: sinon.SinonSpy };
}

describe('session window addresses', () => {
  it('builds the case address with only id, mode and position', () => {
    expect(sessionCaseHref(ONE)).to.equal(`/console/sessions/${ONE}?mode=live`);
    expect(
      sessionCaseHref(ONE, { mode: 'replay', turn: 't-9', popup: true })
    ).to.equal(`/console/sessions/${ONE}?window=1&mode=replay&turn=t-9`);
    // An unsafe turn id never reaches a link.
    expect(sessionCaseHref(ONE, { turn: '<script>' })).to.equal(
      `/console/sessions/${ONE}?mode=live`
    );
    expect(sessionHref(ONE, null, true)).to.equal(
      `/console/sessions/${ONE}?window=1&mode=live`
    );
    expect(sessionCopyLink(ONE, 'optimize', 'a')).to.equal(
      `${location.origin}/console/sessions/${ONE}?mode=optimize&turn=a`
    );
    expect(sessionWindowName('acct', ONE)).to.equal(
      `preloop-session-acct-${ONE}`
    );
  });

  it('maps old query forms to the three modes', () => {
    const mode = (search: string) => parseSessionCaseQuery(search);
    expect(mode('').mode).to.equal('live');
    expect(mode('?mode=watch').mode).to.equal('live');
    expect(mode('?mode=talk')).to.include({ mode: 'live', compose: true });
    expect(mode('?replay=conversation').mode).to.equal('live');
    expect(mode('?replay=chat').mode).to.equal('live');
    expect(mode('?replay=timeline')).to.include({
      mode: 'live',
      requests: true,
    });
    expect(mode('?replay=replay').mode).to.equal('replay');
    expect(mode('?replay=optimize').mode).to.equal('optimize');
    // The explicit mode wins over the old replay parameter.
    expect(mode('?mode=live&replay=replay').mode).to.equal('live');
    expect(mode('?mode=bogus').mode).to.equal('live');
    expect(mode('?window=1&turn=t1')).to.include({ window: true, turn: 't1' });
    expect(mode('?turn=../../x').turn).to.equal(null);
  });

  it('leaves the default mode to the case, preserving explicit modes and positions', () => {
    expect(sessionCasePath(ONE, '?q=words&searchRef=key')).to.equal(
      '/console/sessions/' + ONE
    );
    expect(
      sessionCasePath(ONE, '?mode=live&turn=t1&q=words', '#position')
    ).to.equal('/console/sessions/' + ONE + '?mode=live&turn=t1#position');
    expect(sessionCasePath(ONE, '?replay=optimize')).to.equal(
      '/console/sessions/' + ONE + '?replay=optimize&mode=optimize'
    );
  });

  it('sends both old Talk addresses to Live with the composer focused', () => {
    expect(
      talkAliasTarget(
        '/console/agents/a1/talk',
        `?session=${ONE}&window=1&source=agent-detail-view&q=words&searchRef=key`,
        '#t'
      )
    ).to.equal(
      `/console/sessions/${ONE}?window=1&source=agent-detail-view&mode=live&compose=1#t`
    );
    expect(
      talkAliasTarget(
        `/console/flow-conversations/${TWO}/talk`,
        '?source=%3Cbad%3E'
      )
    ).to.equal(`/console/sessions/thread-${TWO}?mode=live&compose=1`);
    // No pinned session: the Talk page resolves latest or offers New session.
    expect(talkAliasTarget('/console/agents/a1/talk', '')).to.equal(null);
    expect(
      talkAliasTarget('/console/agents/a1/talk', '?session=a%2Fb')
    ).to.equal(null);
  });
});

describe('openSessionWindow', () => {
  let open: sinon.SinonStub;
  beforeEach(async () => {
    resetSessionWindowsForTests();
    await setViewport({ width: 1280, height: 900 });
    open = sinon.stub(window, 'open');
  });
  afterEach(() => {
    sinon.restore();
    resetSessionWindowsForTests();
  });

  it('requests 640 × 800 clamped to the screen, named by account and session', () => {
    sinon.stub(screen, 'availWidth').get(() => 600);
    sinon.stub(screen, 'availHeight').get(() => 2000);
    open.returns(fakeWindow(sessionHref(ONE, null, true)));
    const event = gesture();
    expect(openSessionWindow(event, 'acct', ONE)).to.equal('window');
    expect(event.defaultPrevented).to.equal(true);
    expect(open.firstCall.args).to.deep.equal([
      sessionHref(ONE, null, true),
      `preloop-session-acct-${ONE}`,
      'popup,width=600,height=800',
    ]);
  });

  it('refocuses a matching window without reloading it', () => {
    const popup = fakeWindow(sessionHref(ONE, null, true));
    open.returns(popup);
    openSessionWindow(gesture(), 'acct', ONE);
    openSessionWindow(gesture(), 'acct', ONE);
    expect(open.callCount).to.equal(1);
    expect(popup.focus.callCount).to.equal(2);
  });

  it('keeps two sessions of one agent and a third of another apart', () => {
    open.callsFake((href: string) =>
      fakeWindow(new URL(href, location.origin).pathname)
    );
    openSessionWindow(gesture(), 'acct', ONE);
    openSessionWindow(gesture(), 'acct', TWO);
    openSessionWindow(gesture(), 'acct', THREE);
    expect(open.getCalls().map((call) => call.args[1])).to.deep.equal([
      `preloop-session-acct-${ONE}`,
      `preloop-session-acct-${TWO}`,
      `preloop-session-acct-${THREE}`,
    ]);
  });

  it('opens a tab when popups are blocked, then leaves the link alone', () => {
    open.onFirstCall().returns(null);
    open.onSecondCall().returns(fakeWindow(sessionHref(ONE, null, true)));
    const blocked = gesture();
    expect(openSessionWindow(blocked, 'acct', ONE)).to.equal('tab');
    expect(open.secondCall.args).to.deep.equal([
      sessionHref(ONE, null, true),
      '_blank',
    ]);
    resetSessionWindowsForTests();
    open.reset();
    open.returns(null);
    const link = gesture();
    expect(openSessionWindow(link, 'acct', TWO)).to.equal('link');
    expect(link.defaultPrevented).to.equal(false);
  });

  it('opens nothing on narrow screens or modified clicks', async () => {
    expect(openSessionWindow(gesture({ metaKey: true }), 'acct', ONE)).to.equal(
      'browser'
    );
    await setViewport({ width: 390, height: 844 });
    const narrow = gesture();
    expect(openSessionWindow(narrow, 'acct', ONE)).to.equal('narrow');
    expect(narrow.defaultPrevented).to.equal(false);
    expect(open.called).to.equal(false);
  });
});

describe('SessionSync', () => {
  afterEach(() => sinon.restore());

  it('passes hints for this session only and refreshes on focus and reconnect', async () => {
    const seen: SessionHint[] = [];
    const refreshed: string[] = [];
    const mine = new SessionSync(
      'acct',
      ONE,
      (hint) => seen.push(hint),
      (why) => refreshed.push(why)
    );
    const other = new SessionSync(
      'acct',
      TWO,
      () => seen.push({ id: 'wrong', revision: '', kind: 'send' }),
      () => {}
    );
    const sender = new SessionSync(
      'acct',
      ONE,
      () => {},
      () => {}
    );
    sender.post('release', 'v2');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(seen).to.deep.equal([{ id: ONE, revision: 'v2', kind: 'release' }]);
    window.dispatchEvent(new Event('focus'));
    window.dispatchEvent(new Event('online'));
    expect(refreshed).to.deep.equal(['focus', 'reconnect']);
    mine.close();
    window.dispatchEvent(new Event('focus'));
    expect(refreshed).to.have.length(2);
    other.close();
    sender.close();
  });

  it('carries only the id, a revision and the kind', async () => {
    const channel = new BroadcastChannel('preloop-session-hints-acct');
    const messages: unknown[] = [];
    channel.onmessage = (event) => messages.push(event.data);
    const sync = new SessionSync(
      'acct',
      ONE,
      () => {},
      () => {}
    );
    sync.post('send', 'r1');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(messages).to.deep.equal([{ id: ONE, revision: 'r1', kind: 'send' }]);
    sync.close();
    channel.close();
  });
});

describe('session titles', () => {
  const herdr = (tab_label: string | null) => ({
    title: 'Check refund retries',
    terminal_location: { multiplexer: 'herdr' as const, tab_label },
  });

  it('prefixes the cleaned herdr tab label only', () => {
    expect(sessionTitle(herdr('api-fixes'))).to.equal(
      'api-fixes · Check refund retries'
    );
    expect(sessionTitle(herdr('   '))).to.equal('Check refund retries');
    expect(sessionTitle(herdr(null))).to.equal('Check refund retries');
    expect(
      sessionTitle({
        title: 'Check refund retries',
        terminal_location: { multiplexer: 'tmux' as never, tab_label: 'x' },
      })
    ).to.equal('Check refund retries');
    expect(sessionTabLabel(herdr('a\u202eb\u0007'))).to.equal('ab');
    expect(sessionTabLabel(herdr('/home/example/project/api'))).to.equal('');
    expect(sessionTabLabel(herdr('x'.repeat(300)))).to.have.length(64);
  });

  it('builds the switcher title with agent, short id and brand', () => {
    expect(
      sessionDocumentTitle({ id: ONE, ...herdr('api-fixes') }, 'Claude Code')
    ).to.equal(
      'api-fixes · Check refund retries · Claude Code · S-1042 · Preloop'
    );
    expect(sessionShortId('thread-' + TWO)).to.equal('S-2000');
    // Two sessions with the same title stay distinguishable.
    expect(sessionDocumentTitle({ id: ONE, title: 'Same' }, 'A')).not.to.equal(
      sessionDocumentTitle({ id: TWO, title: 'Same' }, 'A')
    );
    expect(
      sessionDocumentTitle(
        { id: ONE, title: 'Fix /Users/example/src/app.ts now' },
        null
      )
    ).to.equal('Fix … now · S-1042 · Preloop');
  });
});
