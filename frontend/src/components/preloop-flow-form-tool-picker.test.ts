import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon, { SinonSandbox } from 'sinon';
import './preloop-flow-form.ts';
import type { PreloopFlowForm } from './preloop-flow-form';

const TOOLS = Array.from({ length: 25 }, (_, i) => ({
  name: `example_tool_${i}`,
  description: 'Example tool',
  source: i < 15 ? 'builtin' : 'mcp',
  source_name: i < 15 ? 'Built-in' : 'Example server',
  is_supported: true,
}));

/** The tool picker reads one server page at a time (#3439). */
describe('PreloopFlowForm tool picker', () => {
  let sandbox: SinonSandbox;
  let reads: URL[];
  let status: number;
  let sendTotal: boolean;
  let catalogue: typeof TOOLS;
  /** Holds back replies to a search until the test releases them. */
  let held: Map<string, Promise<void>>;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    reads = [];
    status = 200;
    sendTotal = true;
    catalogue = TOOLS;
    held = new Map();
    sandbox = sinon.createSandbox();
    sandbox.stub(window, 'fetch').callsFake(async (input: any) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.startsWith('/api/v1/tools')) {
        reads.push(url);
        const search = url.searchParams.get('q') ?? '';
        const offset = Number(url.searchParams.get('offset'));
        const limit = Number(url.searchParams.get('limit'));
        const answered = status;
        await held.get(search);
        if (answered !== 200) return new Response('{}', { status: answered });
        const matches = catalogue.filter((tool) => tool.name.includes(search));
        return new Response(
          JSON.stringify(matches.slice(offset, offset + limit)),
          sendTotal
            ? { headers: { 'X-Total-Count': String(matches.length) } }
            : {}
        );
      }
      if (url.pathname.includes('/agents'))
        return new Response(JSON.stringify({ items: [] }));
      return new Response(JSON.stringify([]));
    });
  });

  afterEach(() => {
    fixtureCleanup();
    sandbox.restore();
    localStorage.clear();
    sessionStorage.clear();
  });

  const mount = async (): Promise<PreloopFlowForm> => {
    const el = await fixture<PreloopFlowForm>(
      html`<preloop-flow-form
        .flow=${{ name: 'Triage', allowed_mcp_tools: [] }}
      ></preloop-flow-form>`
    );
    await waitUntil(() => !(el as any)._loadingReferenceData);
    await el.updateComplete;
    return el;
  };
  const section = (el: PreloopFlowForm): HTMLElement =>
    el.shadowRoot!.querySelector('[data-advanced="tools"]')!;
  const names = (el: PreloopFlowForm): string[] =>
    [...section(el).textContent!.matchAll(/example_tool_\d+/g)].map(
      ([name]) => name
    );
  const goTo = (el: PreloopFlowForm, pageIndex: number): void => {
    section(el)
      .querySelector('table-pagination')!
      .dispatchEvent(new CustomEvent('page-change', { detail: { pageIndex } }));
  };
  const search = (el: PreloopFlowForm, value: string): void => {
    const input = section(el).querySelector(
      'sl-input[label="Search allowed tools"]'
    ) as HTMLElement & { value: string };
    input.value = value;
    input.dispatchEvent(new CustomEvent('sl-input'));
  };

  it('asks for one page of names, never the full catalogue', async () => {
    const el = await mount();
    expect(reads.map((url) => url.pathname)).to.deep.equal([
      '/api/v1/tools/summary',
    ]);
    const query = reads[0].searchParams;
    expect(query.get('limit')).to.equal('10');
    expect(query.get('offset')).to.equal('0');
    expect(query.getAll('source')).to.deep.equal(['builtin', 'mcp']);
    expect(names(el)).to.have.length(10);

    goTo(el, 2);
    await waitUntil(() => names(el).includes('example_tool_24'));
    expect(names(el)).to.have.length(5);
    expect(reads).to.have.length(2);
    expect(reads[1].searchParams.get('offset')).to.equal('20');
  });

  it('keeps a ticked tool while paging and searching', async () => {
    const el = await mount();
    const box = section(el).querySelector(
      '[data-builtin-tool="example_tool_3"]'
    ) as HTMLElement & { checked: boolean };
    box.checked = true;
    box.dispatchEvent(new CustomEvent('sl-change'));
    goTo(el, 1);
    await waitUntil(() => names(el).includes('example_tool_12'));
    search(el, 'example_tool_3');
    await waitUntil(() => names(el).join() === 'example_tool_3');
    expect(
      (
        section(el).querySelector(
          '[data-builtin-tool="example_tool_3"]'
        ) as typeof box
      ).checked
    ).to.equal(true);
    expect((el as any).flow.allowed_mcp_tools).to.deep.equal([
      { server_name: 'preloop-mcp', tool_name: 'example_tool_3' },
    ]);
  });

  it('searches once per pause and returns to the first page', async () => {
    const el = await mount();
    goTo(el, 1);
    await waitUntil(() => names(el).includes('example_tool_12'));
    for (const text of ['e', 'example_tool_', 'example_tool_1'])
      search(el, text);
    await waitUntil(() => reads.length === 3);
    expect(reads[2].searchParams.get('q')).to.equal('example_tool_1');
    expect(reads[2].searchParams.get('offset')).to.equal('0');
    await waitUntil(() => names(el)[0] === 'example_tool_1');
    expect(names(el)).to.have.length(10);

    search(el, 'nothing');
    await waitUntil(() =>
      section(el).textContent!.includes('No tools match this search.')
    );
    expect(names(el)).to.deep.equal([]);
  });

  it('ignores a slow reply to an earlier search', async () => {
    const el = await mount();
    let release!: () => void;
    held.set('example_tool_2', new Promise((resolve) => (release = resolve)));
    search(el, 'example_tool_2');
    await waitUntil(() => reads.length === 2);
    search(el, 'example_tool_7');
    await waitUntil(() => names(el).join() === 'example_tool_7');
    release();
    await new Promise((resolve) => setTimeout(resolve, 20));
    await el.updateComplete;
    expect(names(el)).to.deep.equal(['example_tool_7']);
    expect((el as any).toolsLoading).to.equal(false);
  });

  it('says when tools fail to load and retries the same page', async () => {
    const el = await mount();
    status = 500;
    goTo(el, 2);
    const alert = () => section(el).querySelector('[data-tools-load-error]');
    await waitUntil(() => alert());
    expect(names(el)).to.deep.equal([]);
    status = 200;
    alert()!.querySelector<HTMLElement>('sl-button')!.click();
    await waitUntil(() => names(el).includes('example_tool_24'));
    expect(alert()).to.not.exist;
    expect(reads.at(-1)!.searchParams.get('offset')).to.equal('20');
  });

  it('steps back when the last page no longer exists', async () => {
    const el = await mount();
    catalogue = TOOLS.slice(0, 12);
    goTo(el, 2);
    await waitUntil(() => names(el).includes('example_tool_11'));
    expect(names(el)).to.have.length(2);
    expect((el as any).toolPage).to.equal(1);
  });

  it('still pages when the server sends no total', async () => {
    sendTotal = false;
    const el = await mount();
    const pager = section(el).querySelector('table-pagination') as any;
    expect(pager.total).to.equal(null);
    expect(pager.hasNext).to.equal(true);
    goTo(el, 2);
    await waitUntil(() => names(el).includes('example_tool_24'));
    expect(pager.hasNext).to.equal(false);
  });
});
