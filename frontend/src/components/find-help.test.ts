import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  docsIndexLoaded,
  loadDocsIndex,
  queryTerms,
  setDocsImportForTest,
  searchDocs,
  DOCS_SITE,
} from '../console-docs-search';
import { Router } from '../router';
import {
  ASK_EVENT,
  clearPendingAsk,
  FIND_EVENT,
  findWords,
  takePendingAsk,
  type AskDetail,
} from './agent-ask';
import { clearFindCache, type ConsoleFindDialog } from './console-launchers';
import './console-launchers';

const QUESTION = 'How do I setup code review?';
const REVIEW_DOCS = `${DOCS_SITE}guide/flows/pull-request-review/`;

describe('local docs search', () => {
  before(async () => {
    await loadDocsIndex();
  });

  it('takes the setup question to the pull request review docs', () => {
    const [first] = searchDocs(QUESTION);
    expect(first.page.url).to.equal(REVIEW_DOCS);
    expect(first.page.title).to.equal('Pull request review');
    // An understandable excerpt: a sentence about what the page covers.
    expect(first.page.excerpt).to.match(/pull request/i);
    expect(first.page.excerpt.length).to.be.within(60, 230);
  });

  it('finds the single-seat and private review instructions', () => {
    for (const [query, path, heading] of [
      ['Claude seat invite', 'clients/claude-code', 'Invite one Claude seat'],
      [
        'run one text review with the CLI',
        'providers/private-review',
        'Run one text review with the CLI',
      ],
      [
        'pin a custom Responses client',
        'providers/private-review',
        'Pin a custom Responses client',
      ],
    ]) {
      const match = searchDocs(query).find(
        ({ page }) => page.url === `${DOCS_SITE}guide/${path}/`
      );
      expect(match?.heading, query).to.equal(heading);
    }
  });

  it('maps everyday words onto the words the docs use', () => {
    expect(queryTerms('set up PR reviews')).to.include.members([
      'setup',
      'pull',
      'request',
      'review',
    ]);
    expect(searchDocs('turn on the kill switch')[0].page.title).to.equal(
      'Account kill switch'
    );
    expect(searchDocs('invite a teammate')[0].page.title).to.equal(
      'Roles and permissions'
    );
  });

  it('returns nothing for words the docs do not cover or only filler', () => {
    expect(searchDocs('xyzzy frobnicate')).to.deep.equal([]);
    expect(searchDocs('how do I set up')).to.deep.equal([]);
  });

  it('links only public docs pages, never contributor internals', async () => {
    const index = await loadDocsIndex();
    expect(index.length).to.be.greaterThan(100);
    for (const { page } of index) {
      expect(page.url.startsWith(DOCS_SITE)).to.equal(true, page.url);
      expect([
        'Contributing',
        'Architecture (for contributors)',
      ]).not.to.include(page.section);
      expect(page.url).not.to.match(/[?#]|\.md$/);
    }
  });
});

describe('Find help and Ask', () => {
  let go: sinon.SinonStub;
  let open: sinon.SinonStub;
  let fetch: sinon.SinonSpy;
  /** Requests other than static icons: none are allowed while typing. */
  const requests = () =>
    fetch
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => !/\.svg(\?|$)/u.test(url));

  beforeEach(async () => {
    await loadDocsIndex();
    clearFindCache();
    clearPendingAsk();
    go = sinon.stub(Router, 'go').returns(true);
    open = sinon.stub(window, 'open').returns(null);
    fetch = sinon.spy(window, 'fetch');
  });

  afterEach(() => {
    sinon.restore();
    clearPendingAsk();
  });

  async function find(
    props: { ask?: boolean; askUnavailable?: string } = {}
  ): Promise<ConsoleFindDialog> {
    const el = await fixture<ConsoleFindDialog>(
      html`<console-find-dialog
        scope="acct-one:one"
        ?ask=${props.ask ?? false}
        askUnavailable=${props.askUnavailable ?? ''}
      ></console-find-dialog>`
    );
    await el.open();
    return el;
  }

  async function type(el: ConsoleFindDialog, words: string): Promise<void> {
    const input =
      el.shadowRoot!.querySelector<HTMLInputElement>('input.words')!;
    input.value = words;
    input.dispatchEvent(new Event('input'));
    await el.updateComplete;
  }

  const q = (el: ConsoleFindDialog, selector: string) =>
    el.shadowRoot!.querySelector<HTMLElement>(selector);
  const docRows = (el: ConsoleFindDialog) => [
    ...el.shadowRoot!.querySelectorAll<HTMLElement>('[data-kind="doc"]'),
  ];

  it('shows docs with an excerpt for a question and sends nothing while typing', async () => {
    const el = await find({ ask: true });
    await type(el, QUESTION);
    const rows = docRows(el);
    expect(rows[0].dataset.href).to.equal(REVIEW_DOCS);
    expect(rows[0].textContent).to.contain('Pull request review');
    expect(rows[0].querySelector('.excerpt')!.textContent).to.match(
      /pull request/i
    );
    expect(rows[0].textContent).to.contain('Opens in a new tab');
    expect(q(el, '[data-testid="find-ask"]')).not.to.equal(null);
    expect(requests()).to.deep.equal([]);
  });

  it('distinguishes account Teams from chat docs for the plain teams query', async () => {
    const el = await find();
    el.pages = [
      {
        kind: 'page',
        id: 'teams',
        label: 'Teams',
        href: '/console/people/teams',
        detail: 'People',
        icon: 'people',
      },
    ];
    await type(el, 'teams');
    const chat = docRows(el).find(
      (row) => row.dataset.href === `${DOCS_SITE}chat-connections/`
    );
    expect(chat?.querySelector('.meta')?.textContent).to.contain(
      'Chat integration'
    );
    expect(docRows(el).map((row) => row.dataset.href)).to.deep.equal(
      searchDocs('teams').map(({ page }) => page.url)
    );
    expect(
      q(el, '[data-href="/console/people/teams"] .meta')?.textContent
    ).to.equal('Account teams · People');
  });

  it('opens a docs page in a new tab by keyboard without moving the console', async () => {
    const el = await find();
    await type(el, QUESTION);
    q(el, 'input.words')!.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    );
    expect(open.calledOnceWith(REVIEW_DOCS, '_blank', 'noopener,noreferrer')).to
      .be.true;
    expect(go.called).to.equal(false);
  });

  it('finds the MCP guides by Classic and New setup labels without a request', async () => {
    const el = await find();
    for (const [label, path] of [
      ['Connection setup', 'getting-started/connect-mcp-client'],
      ['Set up MCP', 'getting-started/connect-mcp-client'],
      ['My provider sign-ins', 'tools/member-connections'],
      ['Your connections', 'tools/member-connections'],
      ['Upstream connection mode', 'tools/upstream-connection-modes'],
      ['What you can call', 'tools/tool-sets'],
    ]) {
      await type(el, label);
      expect(docRows(el)[0]?.dataset.href, label).to.equal(
        DOCS_SITE + 'guide/' + path + '/'
      );
    }
    expect(requests()).to.deep.equal([]);
  });

  it('keeps only the latest words', async () => {
    const el = await find();
    await type(el, 'kill switch');
    await type(el, QUESTION);
    expect(docRows(el)[0].dataset.href).to.equal(REVIEW_DOCS);
    await type(el, '');
    expect(docRows(el)).to.have.length(0);
  });

  it('offers Ask with no match and hands the words over as a new conversation', async () => {
    const el = await find({ ask: true });
    await type(el, 'xyzzy frobnicate');
    expect(q(el, '[data-testid="find-no-match"]')!.textContent).to.contain(
      'Ask the Preloop agent instead'
    );
    let asked: AskDetail | null = null;
    const listener = (e: Event) => (asked = (e as CustomEvent).detail);
    window.addEventListener(ASK_EVENT, listener);
    q(el, '[data-testid="find-ask"]')!.click();
    window.removeEventListener(ASK_EVENT, listener);
    expect(asked).to.deep.equal({
      text: 'xyzzy frobnicate',
      fresh: true,
      scope: 'acct-one:one',
    });
    expect(requests()).to.deep.equal([]);
  });

  it('says why Ask is unavailable and points to docs, with no agent request', async () => {
    const reason =
      'The Preloop agent is not turned on for this Preloop instance.';
    const el = await find({ askUnavailable: reason });
    await type(el, 'xyzzy frobnicate');
    expect(q(el, '[data-testid="find-ask"]')).to.equal(null);
    const row = q(el, '[data-testid="find-ask-unavailable"]')!;
    expect(row.textContent).to.contain('Chat is unavailable');
    expect(row.textContent).to.contain(reason);
    expect(row.querySelector('a')!.getAttribute('href')).to.equal(DOCS_SITE);
    await type(el, QUESTION);
    expect(
      q(el, '[data-testid="find-ask-unavailable"]')!.textContent
    ).to.contain('The docs above may answer it.');
    expect(requests()).to.deep.equal([]);
  });

  it('shows neither Ask nor a reason where the agent is not part of the frame', async () => {
    const el = await find();
    await type(el, 'xyzzy frobnicate');
    expect(q(el, '[data-testid="find-ask"]')).to.equal(null);
    expect(q(el, '[data-testid="find-ask-unavailable"]')).to.equal(null);
  });

  it('opens from another page with its words', async () => {
    const el = await find();
    el.close();
    expect(findWords(QUESTION)).to.equal(true);
    await waitUntil(() => docRows(el).length > 0);
    expect(
      el.shadowRoot!.querySelector<HTMLInputElement>('input.words')!.value
    ).to.equal(QUESTION);
  });
});

describe('Ask before the panel mounts', () => {
  afterEach(() => clearPendingAsk());

  it('is taken once and dropped for another account', async () => {
    const { askPreloopAgent } = await import('./agent-ask');
    askPreloopAgent({ text: 'Words', scope: 'acct-two:one' });
    expect(takePendingAsk('acct-one:one')).to.equal(null);
    askPreloopAgent({ text: 'Words', scope: 'acct-one:one' });
    expect(takePendingAsk('acct-one:one')?.text).to.equal('Words');
    expect(takePendingAsk('acct-one:one')).to.equal(null);
  });

  it('reports when no Find is mounted', () => {
    expect(findWords('anything')).to.equal(false);
    const handled = (e: Event) => e.preventDefault();
    window.addEventListener(FIND_EVENT, handled);
    expect(findWords('anything')).to.equal(true);
    window.removeEventListener(FIND_EVENT, handled);
  });
});

describe('Docs index that fails to load', () => {
  afterEach(async () => {
    setDocsImportForTest(null);
    await loadDocsIndex();
    clearFindCache();
  });

  it('retries the import after a rejection and never claims no docs match before it loads', async () => {
    let attempts = 0;
    setDocsImportForTest(() => {
      attempts++;
      return attempts === 1
        ? Promise.reject(new Error('chunk failed'))
        : import('../generated/docs-index');
    });
    clearFindCache();
    const el = await fixture<ConsoleFindDialog>(
      html`<console-find-dialog scope="acct-one:one"></console-find-dialog>`
    );
    await el.open();
    const root = el.shadowRoot!;
    const input = root.querySelector<HTMLInputElement>('input.words')!;
    input.value = QUESTION;
    input.dispatchEvent(new Event('input'));
    await waitUntil(() =>
      root.querySelector('[data-testid="find-docs-error"]')
    );
    expect(docsIndexLoaded()).to.equal(false);
    const none = root.querySelector('[data-testid="find-no-match"]');
    if (none) expect(none.textContent).not.to.contain('docs');
    root
      .querySelector<HTMLButtonElement>(
        '[data-testid="find-docs-error"] button'
      )!
      .click();
    await waitUntil(
      () => root.querySelectorAll('[data-kind="doc"]').length > 0,
      'docs appear after Retry'
    );
    expect(attempts).to.equal(2);
    expect(root.querySelector('[data-testid="find-docs-error"]')).to.equal(
      null
    );
    expect(
      root.querySelector<HTMLElement>('[data-kind="doc"]')!.dataset.href
    ).to.equal(REVIEW_DOCS);
  });

  async function failingFind(results: boolean[]) {
    const gates: Array<() => void> = [];
    setDocsImportForTest(() => {
      const ok = results.shift() ?? true;
      return new Promise((resolve, reject) =>
        gates.push(() =>
          ok
            ? resolve(import('../generated/docs-index'))
            : reject(new Error('chunk failed'))
        )
      );
    });
    clearFindCache();
    const el = await fixture<ConsoleFindDialog>(
      html`<console-find-dialog scope="acct-one:one"></console-find-dialog>`
    );
    await el.open();
    const root = el.shadowRoot!;
    const input = root.querySelector<HTMLInputElement>('input.words')!;
    input.value = QUESTION;
    input.dispatchEvent(new Event('input'));
    await waitUntil(() => gates.length === 1);
    gates.shift()!();
    await waitUntil(() =>
      root.querySelector('[data-testid="find-docs-error"]')
    );
    const retry = () =>
      root.querySelector<HTMLButtonElement>(
        '[data-testid="find-docs-error"] button'
      );
    /** Activate Retry the way a keyboard does: focused, then a click. */
    const press = async () => {
      retry()!.focus();
      retry()!.click();
      await waitUntil(() => gates.length === 1);
    };
    const settle = async () => {
      gates.shift()!();
      await new Promise((resolve) => setTimeout(resolve, 20));
      await el.updateComplete;
    };
    /** Name where focus is, so a failure prints a word, not an element. */
    const focused = (): string => {
      const at = root.activeElement;
      if (!at) return document.activeElement?.localName ?? 'none';
      if (at === input) return 'input';
      if (at === retry()) return 'retry';
      return at.textContent?.trim() || at.localName;
    };
    return { el, root, input, retry, press, settle, focused };
  }

  it('keeps keyboard focus in Find when Retry succeeds and its button goes', async () => {
    const { root, input, retry, press, settle, focused } = await failingFind([
      false,
    ]);
    await press();
    expect(focused()).to.equal('retry');
    await settle();
    expect(retry() === null).to.be.true;
    expect(root.querySelectorAll('[data-kind="doc"]').length).to.be.above(0);
    expect(focused()).to.equal('input');
    expect(input.value).to.equal(QUESTION);
  });

  it('leaves focus on Retry when the second load fails too, then recovers', async () => {
    const { retry, press, settle, focused } = await failingFind([false, false]);
    await press();
    await settle();
    expect(retry() !== null).to.be.true;
    expect(focused()).to.equal('retry');
    await press();
    await settle();
    expect(focused()).to.equal('input');
  });

  it('never pulls back focus a person moved while Retry was loading', async () => {
    const { root, press, settle, focused } = await failingFind([false]);
    await press();
    const cancel = root.querySelector<HTMLButtonElement>('footer button')!;
    cancel.focus();
    await settle();
    expect(focused()).to.equal('Cancel');
  });

  it('does not take focus when Find closed while Retry was loading', async () => {
    const outside = document.createElement('button');
    document.body.append(outside);
    const { el, press, settle } = await failingFind([false]);
    await press();
    el.close();
    outside.focus();
    await settle();
    expect(document.activeElement === outside).to.be.true;
    outside.remove();
  });
});
