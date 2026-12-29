import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import './connections-view';

describe('Connection tool set selection', () => {
  let cache: ConsoleReadCache;

  afterEach(() => {
    cache.dispose();
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  let samples: number;

  async function openSetup(): Promise<{
    opener: HTMLElement;
    root: ShadowRoot;
    field: HTMLSelectElement;
    reply: (status?: number) => void;
  }> {
    samples = 0;
    localStorage.setItem('accessToken', 'test');
    cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      account: 'account',
      scope: 'account',
      accessRevision: '1',
    });
    let reply!: (status?: number) => void;
    const check = new Promise<number>((resolve) => {
      reply = (status = 200) => resolve(status);
    });
    const setup = {
      member: 'self',
      sets: [{ id: 'review', name: 'Review set', slug: 'review' }],
      bound: null,
      can_preview: true,
      slug: null,
      servers: [],
    };
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname === '/api/v1/effective-access/samples') {
        samples++;
        return Response.json({ samples: [] });
      }
      if (init?.method && init.method !== 'GET')
        throw new Error('Unexpected write');
      if (url.pathname === '/api/v1/agents/connections/setup') {
        if (!url.searchParams.has('selection')) return Response.json(setup);
        const slug = url.searchParams.get('selection');
        return Response.json({ ...setup, slug }, { status: await check });
      }
      if (url.pathname !== '/api/v1/agents/connections')
        return new Response(null, { status: 404 });
      return Response.json(
        url.searchParams.has('count')
          ? { total: 0, matched: 0 }
          : { items: [], nextCursor: null }
      );
    });
    const session = { enabled: true, permissions: [], cache };
    const view = await fixture(
      html`<connections-view .session=${session}></connections-view>`
    );
    const opener =
      view.shadowRoot!.querySelector<HTMLElement>('[data-primary]')!;
    opener.focus();
    await sendKeys({ press: 'Enter' });
    const root = view.shadowRoot!.querySelector('connect-agent')!.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-switch'));
    await nextFrame();
    root.querySelector('details')!.open = true;
    const field = root
      .querySelector('option[value="review"]')!
      .closest('select')!;
    return { opener, root, field, reply };
  }

  async function selectSet(): ReturnType<typeof openSetup> {
    const { opener, root, field, reply } = await openSetup();
    root.querySelector('sl-switch')!.focus();
    await sendKeys({ press: 'Space' });
    expect(root.querySelector('sl-switch')!.checked).to.be.true;
    await sendKeys({ press: 'Shift+Tab' });
    expect(root.activeElement).to.equal(field);
    await sendKeys({ press: 'r' });
    await waitUntil(() => field.disabled);
    // Let the browser render the disabled control before resolving the read.
    await nextFrame();
    await nextFrame();
    expect(field.value).to.equal('review');
    return { opener, root, field, reply };
  }

  async function continueSetup(root: ShadowRoot): Promise<void> {
    root.querySelector<HTMLElement>('footer [variant="primary"]')!.click();
    await waitUntil(() => !!root.querySelector('sl-copy-button'));
    await nextFrame();
  }

  for (const clear of [false, true]) {
    it(`continues without examples or a test form ${clear ? 'after clearing the set' : 'with inherited access'}`, async () => {
      const { root, field, reply } = clear
        ? await selectSet()
        : await openSetup();
      if (clear) {
        reply();
        await waitUntil(() => !field.disabled);
        field.value = '';
        field.dispatchEvent(new Event('change'));
        await nextFrame();
        await waitUntil(() => !field.disabled);
      }
      await continueSetup(root);
      expect(samples).to.equal(0);
      expect(root.querySelector('what-this-allows')).to.be.null;
      expect(root.querySelector('details')).to.be.null;
      expect(root.textContent).to.include('under shared rules');
    });
  }

  it('keeps examples and the test form for a selected tool set', async () => {
    const { root, field, reply } = await selectSet();
    reply();
    await waitUntil(() => !field.disabled);
    await continueSetup(root);
    const preview = root.querySelector('what-this-allows')!;
    await waitUntil(
      () => !!preview.shadowRoot?.querySelector('effective-access-preview')
    );
    expect(samples).to.equal(1);
    expect(preview).to.have.property('toolSetId', 'review');
  });

  it('keeps focus on the checked set and tabs to Discovery mode', async () => {
    const { root, field, reply } = await selectSet();
    reply();
    await waitUntil(() => !field.disabled);
    expect(root.activeElement).to.equal(field);
    expect(field.value).to.equal('review');
    expect(root.querySelector('sl-switch')!.checked).to.be.false;
    await sendKeys({ press: 'Tab' });
    expect(root.activeElement).to.equal(root.querySelector('sl-switch'));
  });

  it('leaves focus alone after another field gained and lost focus', async () => {
    const { root, field, reply } = await selectSet();
    const other = root.querySelector('select')!;
    other.focus();
    expect(root.activeElement).to.equal(other);
    other.blur();
    reply();
    await waitUntil(() => !field.disabled);
    expect(root.activeElement).to.be.null;
  });

  it('does not refocus a refused selection', async () => {
    const { root, field, reply } = await selectSet();
    const other = root.querySelector('select')!;
    other.focus();
    reply(403);
    await waitUntil(() => !!root.querySelector('[role="alert"]'));
    expect(field.isConnected).to.be.false;
    expect(root.activeElement).to.equal(other);
  });

  it('returns to the opener on Escape during a tool set check', async () => {
    const { opener, root, reply } = await selectSet();
    await sendKeys({ press: 'Escape' });
    await waitUntil(() => !root.host.isConnected);
    reply();
    await nextFrame();
    expect(opener.matches(':focus-within')).to.be.true;
  });
});
