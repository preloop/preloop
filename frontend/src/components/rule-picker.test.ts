import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import './rule-matches';

describe('The approval route a new rule starts with', () => {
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

describe('Searching the tools for a rule', () => {
  let session: ConsoleSession;
  let asked: string[];
  const tools = ['lookup_30', 'lookup_31', 'refund'].map((name) => ({
    id: 'desk/' + name,
    source: 'mcp',
    source_name: 'Desk',
    name,
    fields: {},
    unavailable: false,
  }));

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test');
    asked = [];
    session = {
      enabled: true,
      permissions: ['view_tools'],
      cache: new ConsoleReadCache({
        person: 'viewer',
        effectivePerson: 'viewer',
        account: 'workspace',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
    sinon.stub(window, 'fetch').callsFake(async (url) => {
      const q = new URL(String(url), location.origin).searchParams.get('q');
      asked.push(q ?? '');
      const items = tools.filter((tool) => tool.name.includes(q ?? ''));
      return Response.json({
        items,
        nextCursor: q ? null : 'more',
        total: 120,
        matched: items.length,
      });
    });
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
  });

  async function search(text: string) {
    const picked: string[] = [];
    const el = await fixture<HTMLElement>(
      html`<rule-picker
        .session=${session}
        @choose=${(e: CustomEvent) => picked.push(e.detail?.id)}
      ></rule-picker>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-input'));
    const input = root.querySelector('sl-input')!;
    input.value = text;
    input.dispatchEvent(new CustomEvent('sl-input'));
    const said = (): string =>
      root.querySelector('[data-found]')?.textContent ?? '';
    await waitUntil(() => said().includes('match'));
    const key = (name: string, target: Element = input): void => {
      target.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: name,
          bubbles: true,
          composed: true,
          cancelable: true,
        })
      );
    };
    return { root, picked, said, key, input };
  }

  it('shows and announces what the text found', async () => {
    const { root, said, picked } = await search('lookup');
    expect(said()).to.equal('2 tools match.');
    expect(root.querySelector('[role=status][data-found]')).to.exist;
    const results = root.querySelectorAll<HTMLElement>('[data-result]');
    expect(results).to.have.length(2);
    expect(results[1].textContent).to.include('Desk');
    results[1].click();
    expect(picked).to.eql(['desk/lookup_31']);
    await waitUntil(() => !root.querySelector('[data-found]'));
  });

  it('chooses the only match on Enter and walks several with arrows', async () => {
    const one = await search('lookup_30');
    expect(one.said()).to.equal('1 tool matches.');
    one.key('Enter');
    expect(one.picked).to.eql(['desk/lookup_30']);

    const many = await search('lookup');
    const results = many.root.querySelectorAll<HTMLElement>('[data-result]');
    many.key('ArrowDown');
    expect(many.root.activeElement === results[0]).to.equal(true);
    many.key('ArrowDown', results[0]);
    expect(many.root.activeElement === results[1]).to.equal(true);
    many.key('ArrowUp', results[1]);
    many.key('ArrowUp', results[0]);
    expect(many.root.activeElement === many.input).to.equal(true);
  });

  it('says when nothing matches', async () => {
    const { said, root } = await search('zzz');
    expect(said()).to.equal('No tool matches.');
    expect(root.querySelector('[data-result]')).not.to.exist;
  });
});
