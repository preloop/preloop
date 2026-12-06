import { expect } from '@open-wc/testing';
import sinon from 'sinon';

import {
  TALK_WINDOW_DEFAULT_HEIGHT,
  TALK_WINDOW_DEFAULT_WIDTH,
  openTalkWindow,
  readTalkWindowGeometry,
  resetTalkWindowsForTests,
  saveTalkWindowGeometry,
  talkRoutePath,
  talkWindowFeatures,
  talkWindowGeometryKey,
  talkWindowName,
  talkWindowUrl,
} from './talk-window';

describe('talk-window', () => {
  const agent = { id: 'agent-1', display_name: 'Hermes' };
  let openStub: sinon.SinonStub;

  beforeEach(() => {
    resetTalkWindowsForTests();
    localStorage.removeItem(talkWindowGeometryKey('agent-1'));
    openStub = sinon.stub(window, 'open');
  });

  afterEach(() => {
    sinon.restore();
    resetTalkWindowsForTests();
  });

  it('builds the route, the window url and the window name', () => {
    expect(talkRoutePath('agent-1')).to.equal('/console/agents/agent-1/talk');
    expect(talkRoutePath('agent-1', { id: 'sess-2' })).to.equal(
      '/console/agents/agent-1/talk?session=sess-2'
    );
    expect(talkWindowUrl('agent-1', 'sess-2')).to.equal(
      '/console/agents/agent-1/talk?session=sess-2&window=1'
    );
    expect(talkWindowUrl('agent-1')).to.equal(
      '/console/agents/agent-1/talk?window=1'
    );
    expect(talkWindowName('agent-1')).to.equal('preloop-talk-agent-1');
  });

  it('defaults to a 520x720 popup offset from the opener', () => {
    const geometry = readTalkWindowGeometry('agent-1');
    expect(geometry.width).to.equal(TALK_WINDOW_DEFAULT_WIDTH);
    expect(geometry.height).to.equal(TALK_WINDOW_DEFAULT_HEIGHT);
    const features = talkWindowFeatures(geometry);
    expect(features).to.contain('popup=yes');
    expect(features).to.contain('width=520');
    expect(features).to.contain('height=720');
    expect(features).to.contain(`left=${geometry.left}`);
    expect(features).to.contain(`top=${geometry.top}`);
  });

  it('round trips geometry through localStorage', () => {
    saveTalkWindowGeometry('agent-1', {
      width: 640.4,
      height: 800.6,
      left: 12,
      top: 34,
    });
    expect(readTalkWindowGeometry('agent-1')).to.deep.equal({
      width: 640,
      height: 801,
      left: 12,
      top: 34,
    });
  });

  it('ignores nonsense stored geometry', () => {
    localStorage.setItem(talkWindowGeometryKey('agent-1'), 'not json');
    expect(readTalkWindowGeometry('agent-1').width).to.equal(
      TALK_WINDOW_DEFAULT_WIDTH
    );
    localStorage.setItem(
      talkWindowGeometryKey('agent-1'),
      JSON.stringify({ width: 10, height: 10 })
    );
    expect(readTalkWindowGeometry('agent-1').height).to.equal(
      TALK_WINDOW_DEFAULT_HEIGHT
    );
  });

  it('continues in place instead of opening a popup', async () => {
    const router = await import('../router');
    const goStub = sinon.stub(router.Router, 'go');

    const result = openTalkWindow(
      agent,
      { id: 'sess-2' },
      {
        sourceContext: 'sessions-list',
      }
    );

    expect(result.outcome).to.equal('navigated');
    expect(openStub.called, 'no popup').to.be.false;
    expect(goStub.firstCall.args[0]).to.equal(
      '/console/agents/agent-1/talk?session=sess-2&source=sessions-list'
    );
  });

  it('leaves navigation to a caller that defers it', async () => {
    const router = await import('../router');
    const goStub = sinon.stub(router.Router, 'go');
    const result = openTalkWindow(agent, null, { deferNavigation: true });
    expect(result.outcome).to.equal('deferred');
    expect(goStub.called).to.be.false;
    expect(openStub.called).to.be.false;
  });

  it('carries the entry point into the url', () => {
    expect(
      talkRoutePath(
        'agent-1',
        { id: 'sess-2' },
        { sourceContext: 'agents-list' }
      )
    ).to.equal(
      '/console/agents/agent-1/talk?session=sess-2&source=agents-list'
    );
    expect(talkWindowUrl('agent-1', undefined, {})).to.equal(
      '/console/agents/agent-1/talk?window=1'
    );
  });
});

describe('talkWindowTitle (F-08)', () => {
  it('names the agent and a short subject without local paths', async () => {
    const { talkWindowTitle } = await import('./talk-window');
    expect(
      talkWindowTitle(
        'Codex CLI',
        'You are a backend worker. Read /Users/jane/work/app/brief.md and /home/jane/notes.txt first, then fix the failing tests in the payments module'
      )
    ).to.equal('Codex CLI · You are a backend worker. Read … and … first…');
    expect(talkWindowTitle('Claude Code', 'Fix the login bug')).to.equal(
      'Claude Code · Fix the login bug'
    );
    expect(talkWindowTitle('Claude Code', null)).to.equal('Claude Code · Talk');
    expect(talkWindowTitle('Claude Code', 'C:\\Users\\jane\\repo')).to.equal(
      'Claude Code · …'
    );
  });
});
