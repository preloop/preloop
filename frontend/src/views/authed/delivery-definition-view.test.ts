import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  beginConsoleSession,
  settleConsoleSession,
  setConsoleSession,
} from '../../console-session';
import { defaults } from '../../delivery-definition-api';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import './delivery-definition-view';

function reply(data: object, status = 200): Response {
  return new Response(JSON.stringify({ scope: 'test', ...data }), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}
const saved = {
  can_manage: true,
  revision: 0,
  available: ['merge', 'issue', 'session', 'artifact', 'approval', 'tool'],
  rules: defaults,
  saved_total: 0,
  result: {
    range: '30d',
    headline: 0,
    coverage: {},
    as_of: new Date().toISOString(),
    details: { can_view_report: true, counts: {} },
    items: [],
  },
};
const preview = {
  ...saved,
  result: {
    ...saved.result,
    headline: 2051,
    details: { counts: { tool: 2051 } },
  },
};

describe('Account delivery definition', () => {
  let cache: ConsoleReadCache;
  let root: ShadowRoot;
  let writes: Record<string, unknown>[];
  let denied: boolean;
  let conflict: boolean;
  let readonly: boolean;
  let wait: Promise<void> | undefined;
  let pendingTool: Promise<void> | undefined;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    setNewConsoleForTest(true);
    cache = new ConsoleReadCache({
      scope: 'test',
      account: 'account',
      person: 'person',
      effectivePerson: 'person',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    writes = [];
    denied = conflict = readonly = false;
    wait = pendingTool = undefined;
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (denied) return reply({}, 403);
      if (url.pathname.endsWith('/options/count')) return reply({ total: 54 });
      if (url.pathname.endsWith('/options')) {
        const kind = url.searchParams.get('kind');
        if (kind === 'tool') await pendingTool;
        const id = kind + '-' + url.searchParams.get('offset');
        return reply({ items: [{ label: id, target: id }] });
      }
      if (init?.method === 'PUT') {
        const draft = JSON.parse(String(init.body));
        writes.push(draft);
        return conflict
          ? reply({}, 409)
          : reply({
              ...preview,
              revision: 1,
              rules: draft.rules.map((r: object) => ({
                ...r,
                label: 'Published',
                available: true,
              })),
            });
      }
      if (init?.method === 'POST') return reply(preview);
      await wait;
      return reply({ ...saved, can_manage: !readonly });
    });
  });
  afterEach(async () => {
    sinon.restore();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    localStorage.clear();
    await setViewport({ width: 1280, height: 800 });
  });

  async function mount(): Promise<HTMLElement> {
    const el = await fixture<HTMLElement>(
      html`<delivery-definition-view></delivery-definition-view>`
    );
    root = el.shadowRoot!;
    return el;
  }
  function button(label: string): HTMLElement {
    const node = Array.from(
      root.querySelectorAll<HTMLElement>('button,sl-button')
    ).find((el) => el.textContent?.trim() === label);
    if (!node) throw Error('Missing button ' + label);
    return node;
  }
  function choose(id: string, value: string): void {
    const field = root.querySelector<HTMLSelectElement>(id)!;
    field.value = value;
    field.dispatchEvent(new Event('change'));
  }
  const until = (text: string) =>
    waitUntil(() => root.textContent?.replace(/\s+/g, ' ').includes(text));
  async function remove(): Promise<void> {
    await mount();
    await until('Current definition');
    button('Remove').click();
    await until('2,051');
  }
  it('previews without writing, cancels and confirms one account save', async () => {
    await remove();
    expect(root.querySelector('a[href="/console/reports/delivery"]')).to.exist;
    button('Save changes').click();
    await until('Confirm save');
    expect(root.activeElement?.id).to.equal('cancel');
    button('Cancel').click();
    expect(writes).to.have.length(0);
    await waitUntil(() => !root.querySelector('dialog'));
    button('Save changes').click();
    await until('Confirm save');
    button('Confirm save').click();
    await until('Revision 1');
    expect(writes).to.deep.equal([
      {
        scope: 'test',
        range: '30d',
        revision: 0,
        rules: [{ kind: 'issue', target: null }],
        confirm: true,
      },
    ]);
    expect(root.activeElement?.id).to.equal('receipt');
    expect(
      cache.peek({
        resource: 'console.briefing.delivery.definition',
        range: '30d',
      })
    ).to.be.undefined;
  });
  it('keeps the draft on conflict and disables replay until reload', async () => {
    conflict = true;
    await remove();
    button('Save changes').click();
    await until('Confirm save');
    button('Confirm save').click();
    await until('Reload definition');
    expect(root.textContent).to.contain('Unsaved rules');
    expect(button('Save changes').hasAttribute('disabled')).to.be.true;
    button('Reload definition').click();
    await until('Current definition');
    expect(writes).to.have.length(1);
  });
  it('ignores a delayed selector, pages a scoped choice, edits and resets without saving', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await mount();
    await until('Current definition');
    button('Add rule').click();
    await waitUntil(() => root.querySelector('dialog[open]'));
    expect(
      root.querySelector('dialog')!.getBoundingClientRect().width
    ).to.equal(390);
    let release!: () => void;
    pendingTool = new Promise((resolve) => (release = resolve));
    choose('#event', 'tool');
    await until('Count successful audited calls');
    choose('#event', 'session');
    await waitUntil(() => root.querySelector('option[value=session-0]'));
    release();
    button('Next').click();
    await waitUntil(() => root.querySelector('option[value=session-50]'));
    expect(root.textContent).not.to.contain('tool-0');
    choose('#choice', 'session-50');
    await waitUntil(
      () => !root.querySelector('dialog sl-button')?.hasAttribute('disabled')
    );
    root.querySelector<HTMLElement>('dialog sl-button')!.click();
    await until('Unsaved rules');
    expect(root.textContent).to.contain('session-50');
    expect(el.scrollWidth).to.be.at.most(390);
    button('Edit').click();
    await until('Apply changes');
    choose('#event', 'artifact');
    await waitUntil(() => root.querySelector('option[value=artifact-0]'));
    choose('#choice', 'artifact-0');
    await waitUntil(
      () => !root.querySelector('dialog sl-button')?.hasAttribute('disabled')
    );
    button('Apply changes').click();
    await waitUntil(() => !root.querySelector('dialog'));
    expect(root.textContent).to.contain('artifact-0');
    button('Reset to defaults').click();
    await waitUntil(() => !root.textContent?.includes('artifact-0'));
    button('Cancel changes').click();
    await until('Current definition');
    expect(writes).to.have.length(0);
  });
  it('requires an explicit replacement when a selected project disappears', async () => {
    const fetch = window.fetch as sinon.SinonStub;
    fetch.onFirstCall().resolves(
      reply({
        ...saved,
        revision: 3,
        rules: [{ kind: 'issue', available: false }],
        result: {
          ...saved.result,
          headline: null,
          coverage: { unavailable: true },
        },
      })
    );
    await mount();
    await until('Edit or remove unavailable rules');
    button('Edit').click();
    await waitUntil(() => root.querySelector('#choice:enabled'));
    expect(root.querySelector<HTMLSelectElement>('#choice')!.value).to.equal(
      ''
    );
    expect(button('Apply changes').hasAttribute('disabled')).to.be.true;
    choose('#choice', 'all');
    await waitUntil(() => !button('Apply changes').hasAttribute('disabled'));
    button('Apply changes').click();
    await until('Unsaved rules');
    expect(root.textContent).to.contain('All visible projects');
    expect(writes).to.have.length(0);
  });
  it('labels zero and keeps a reader out of edit and save', async () => {
    readonly = true;
    await mount();
    await until('Read only');
    expect(root.textContent).to.contain('No matching results');
    expect(root.querySelector('button,sl-button')).to.be.null;
    cache.dispose();
    await until('Ask an account manager for access');
    expect(root.textContent).not.to.contain('Issue closed');
  });
  it('waits for the frame on a direct visit without treating loading as denial', async () => {
    setConsoleSession(null);
    beginConsoleSession();
    try {
      await mount();
      expect(root.querySelector('.skeleton')).to.exist;
      expect(root.querySelector('[role=alert]')).to.be.null;
      cache = new ConsoleReadCache(cache.scope);
      setConsoleSession({ enabled: true, permissions: null, cache });
    } finally {
      settleConsoleSession();
    }
    await until('Current definition');
    expect(button('Add rule').hasAttribute('disabled')).to.be.false;
  });
  it('paints a skeleton, restores a cached detail and clears it on a refused refresh', async () => {
    let release!: () => void;
    wait = new Promise((resolve) => (release = resolve));
    const el = await mount();
    expect(root.querySelector('[aria-busy=true]')).to.exist;
    release();
    await until('Current definition');
    el.remove();
    wait = new Promise((resolve) => (release = resolve));
    await mount();
    expect(root.textContent).to.contain('Issue closed');
    expect(button('Add rule').hasAttribute('disabled')).to.be.true;
    release();
    await waitUntil(() => !button('Add rule').hasAttribute('disabled'));
    denied = true;
    choose('[aria-label="Preview period"]', '7d');
    await until('Ask an account manager for access');
    expect(root.textContent).not.to.contain('Issue closed');
  });
});
