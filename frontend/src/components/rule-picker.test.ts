import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import './rule-matches';

describe('The approval workflow a new rule starts with', () => {
  let session: ConsoleSession;
  let items: object[];
  let nextCursor: string | null;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test');
    nextCursor = null;
    session = {
      enabled: true,
      permissions: ['view_approvals'],
      cache: new ConsoleReadCache({
        person: 'viewer',
        effectivePerson: 'viewer',
        account: 'workspace',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
    sinon.stub(window, 'fetch').callsFake(async () =>
      Response.json({
        items,
        nextCursor,
        total: items.length,
        matched: items.length,
      })
    );
  });

  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
  });

  const flow = (id: string, more: object = {}) => ({
    id,
    name: id,
    ready: true,
    default: false,
    ...more,
  });

  async function chosen(suggest = true, selected = ''): Promise<string[]> {
    session.cache.invalidate();
    const picked: string[] = [];
    const el = await fixture(
      html`<rule-picker
        kind="workflows"
        .session=${session}
        .suggest=${suggest}
        .selected=${selected}
        @choose=${(e: CustomEvent) => picked.push(e.detail?.id)}
      ></rule-picker>`
    );
    await waitUntil(() => (el as any).list?.pager.ready);
    await (el as any).updateComplete;
    return picked;
  }

  it('is the default one, or the only one', async () => {
    items = [flow('notes'), flow('standard', { default: true })];
    expect(await chosen()).to.eql(['standard']);
    items = [flow('single')];
    expect(await chosen()).to.eql(['single']);
  });

  it('is none when that would be a guess, not ready, or against a choice', async () => {
    items = [flow('one'), flow('two')];
    expect(await chosen()).to.eql([]);
    items = [flow('standard', { default: true, ready: false })];
    expect(await chosen()).to.eql([]);
    items = [flow('one')];
    nextCursor = 'more';
    expect(await chosen()).to.eql([]);
    nextCursor = null;
    items = [flow('standard', { default: true })];
    expect(await chosen(true, 'one')).to.eql([]);
    expect(await chosen(false)).to.eql([]);
  });
});
