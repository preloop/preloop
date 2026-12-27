import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { signOut } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../console-session';
import { memberToken } from '../test-helpers/member-token';
import './write-rule';
import type { WriteRule } from './write-rule';

const tool = {
  id: 'reports/run_query',
  source: 'mcp',
  source_name: 'Reports',
  name: 'reports_run_query',
  revision: 'one',
  fields: { query: 'string' },
  adapters: [],
  unavailable: false,
};
const saved = {
  id: 'rule-one',
  description: 'Hold exports',
  action: 'deny',
  condition_expression: 'true',
  is_enabled: true,
  rule_revision: 'r1',
};

describe('Write a rule · what a person typed', () => {
  let session: ConsoleSession;
  let detail: { tool: typeof tool; rules: (typeof saved)[] };
  let apply: () => Response | Promise<Response>;
  let applied: Record<string, unknown>[];

  const newSession = (): ConsoleSession => ({
    enabled: true,
    permissions: [
      'manage_tools',
      'view_tools',
      'view_approvals',
      'view_policies',
      'manage_policies',
    ],
    cache: new ConsoleReadCache({
      person: 'viewer',
      effectivePerson: 'viewer',
      account: 'workspace',
      scope: 'account',
      accessRevision: '1',
    }),
  });

  beforeEach(() => {
    session = newSession();
    setConsoleSession(session);
    localStorage.setItem('accessToken', memberToken(1, 'viewer', 'workspace'));
    detail = { tool, rules: [saved] };
    applied = [];
    apply = () => Response.json({ ids: ['rule-one'] });
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      const { pathname } = new URL(String(url), location.origin);
      if (pathname.endsWith('/auth/users/me'))
        return Response.json({
          id: 'viewer',
          account_id: 'workspace',
          permissions: session.permissions,
        });
      if (pathname.endsWith('/apply')) {
        applied.push(JSON.parse(String(init?.body)));
        return apply();
      }
      if (pathname.endsWith('/verify')) return Response.json({ results: [] });
      if (pathname.endsWith('/review'))
        return Response.json({
          revision: 'reviewed',
          items: [],
          totals: { Matched: 1 },
          comparison: [],
          nextCursor: null,
        });
      if (pathname.endsWith('/directory'))
        return Response.json({
          items: [tool],
          nextCursor: null,
          total: 1,
          matched: 1,
        });
      if (pathname.endsWith('/detail')) return Response.json(detail);
      return Response.json({});
    });
  });
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.clear();
    sessionStorage.clear();
    document.querySelectorAll('sl-alert').forEach((alert) => alert.remove());
  });

  const mount = async (query = '', overlay = true): Promise<WriteRule> => {
    const node = await fixture<WriteRule>(
      html`<write-rule
        .session=${session}
        .overlay=${overlay}
        .address=${location.origin + '/console/rules' + query}
      ></write-rule>`
    );
    await waitUntil(() => !node.shadowRoot!.querySelector('[aria-busy=true]'));
    return node;
  };
  const root = (node: WriteRule): ShadowRoot => node.shadowRoot!;
  const click = async (node: WriteRule, text: string): Promise<void> => {
    const button = [...root(node).querySelectorAll('sl-button')].find(
      (el) => el.textContent?.trim() === text
    );
    expect(button, text).to.exist;
    button!.click();
    await node.updateComplete;
  };
  const nameField = (node: WriteRule): HTMLInputElement =>
    root(node).querySelector('input[data-agent-field=description]')!;
  const type = async (node: WriteRule, text: string): Promise<void> => {
    nameField(node).value = text;
    nameField(node).dispatchEvent(new Event('input'));
    await node.updateComplete;
  };
  const toDecision = async (node: WriteRule): Promise<void> => {
    root(node)
      .querySelector('rule-picker')!
      .dispatchEvent(new CustomEvent('choose', { detail: tool }));
    await click(node, 'Continue');
    const decision = root(node).querySelector('select')!;
    decision.value = 'deny';
    decision.dispatchEvent(new Event('change'));
    await node.updateComplete;
  };
  const requestClose = (node: WriteRule, source: string): Event => {
    const event = new CustomEvent('sl-request-close', {
      detail: { source },
      cancelable: true,
      bubbles: true,
    });
    root(node).querySelector('sl-dialog')!.dispatchEvent(event);
    return event;
  };
  const focused = (node: WriteRule): Element | null | undefined => {
    let active: Element | null | undefined = root(node).activeElement;
    while (active?.shadowRoot?.activeElement)
      active = active.shadowRoot.activeElement;
    return active;
  };

  for (const source of ['keyboard', 'close-button', 'overlay'])
    it(`keeps the draft when it closes by ${source}`, async () => {
      const clock = sinon.useFakeTimers({
        now: Date.now(),
        toFake: ['Date'],
      });
      const node = await mount();
      await toDecision(node);
      await type(node, 'No exports');
      clock.tick(5000);
      requestClose(node, source);
      clock.restore();
      expect(document.body.textContent).to.include('Your draft is kept.');
      node.remove();
      const again = await mount();
      expect(nameField(again).value).to.equal('No exports');
      expect(root(again).querySelector('[data-draft-notice]')).to.exist;
      await click(again, 'Start over');
      await waitUntil(() => !!root(again).querySelector('rule-picker'));
      expect(root(again).querySelector('[data-draft-notice]')).not.to.exist;
    });

  it('discards the draft on Cancel only', async () => {
    const node = await mount('?rule=rule-one');
    await waitUntil(() => !!root(node).querySelector('rule-matches'));
    await click(node, 'Back');
    await waitUntil(() => !!nameField(node));
    await type(node, 'Other name');
    expect(Object.keys(sessionStorage).join()).to.include('form-draft:v1:rule');
    await click(node, 'Back');
    await click(node, 'Cancel');
    expect(Object.keys(sessionStorage).join()).not.to.include('form-draft');
  });

  it('ignores the second click of a double click on Continue', async () => {
    const node = await mount();
    let closed = false;
    node.addEventListener('close', () => (closed = true));
    await toDecision(node);
    expect(requestClose(node, 'overlay').defaultPrevented).to.equal(true);
    expect(closed).to.equal(false);
    requestClose(node, 'keyboard');
    expect(closed).to.equal(true);
  });

  it('comes back after the session ended, for the same person', async () => {
    const node = await mount();
    await toDecision(node);
    await type(node, 'No exports');
    await signOut({
      serverSignOut: false,
      rememberLocation: true,
      navigate: () => undefined,
    });
    expect(localStorage.getItem('loginRedirect')).to.equal(
      '/console/rules?dialog=write'
    );
    node.remove();
    session = newSession();
    setConsoleSession(session);
    localStorage.setItem('accessToken', memberToken(2, 'viewer', 'workspace'));
    const again = await mount('?dialog=write');
    expect(nameField(again).value).to.equal('No exports');
  });

  it('does not store a secret typed into a rule', async () => {
    const node = await mount();
    await toDecision(node);
    const key = 'sk-' + 'test0123456789abcdef';
    await type(node, 'Uses ' + key);
    const stored = Object.values(sessionStorage).join();
    expect(stored).to.include('Uses ');
    expect(stored).not.to.include(key);
  });

  it('asks again for the value a secret argument is compared with', async () => {
    const node = await mount();
    await toDecision(node);
    await type(node, 'No old password');
    (node as any).mode = 'expression';
    (node as any).patch({ condition_expression: 'args.password == "hunter2"' });
    await node.updateComplete;
    expect(Object.values(sessionStorage).join()).not.to.include('hunter2');
    node.remove();
    const again = await mount();
    expect(
      root(again).querySelector('[data-draft-notice]')!.textContent
    ).to.include('never kept');
    await click(again, 'Review rule');
    await waitUntil(() =>
      root(again).textContent!.includes('Enter the value again')
    );
    expect(root(again).textContent).not.to.include('Step 3 of 4');
  });

  it('stays on the review with a plain sentence when a save gets no answer', async () => {
    const node = await mount();
    await toDecision(node);
    await click(node, 'Review rule');
    await waitUntil(() => root(node).textContent!.includes('Step 3 of 4'));
    apply = () => Promise.reject(new TypeError('Failed to fetch'));
    await waitUntil(() =>
      [...root(node).querySelectorAll('sl-button')].some(
        (b) => b.textContent?.trim() === 'Save rule' && !b.disabled
      )
    );
    await click(node, 'Save rule');
    await waitUntil(() => !!root(node).querySelector('[role=alert]'));
    const alert = root(node).querySelector('[role=alert]')!.textContent!;
    expect(alert).to.include('Preloop did not answer');
    expect(alert).not.to.include('Failed to fetch');
    expect(root(node).textContent).to.include('Step 3 of 4');
    apply = () => Response.json({ ids: ['rule-one'] });
    await click(node, 'Save rule');
    await waitUntil(() => root(node).textContent!.includes('Step 4 of 4'));
    expect(applied).to.have.length(2);
    expect(Object.keys(sessionStorage).join()).not.to.include('form-draft');
  });

  it('moves focus to the heading of every step', async () => {
    const node = await mount();
    await waitUntil(() => focused(node)?.getAttribute('part') === 'title');
    await toDecision(node);
    await waitUntil(() => focused(node)?.getAttribute('part') === 'title');
    await click(node, 'Review rule');
    await waitUntil(() => focused(node)?.id === 'comparison');
    await waitUntil(() =>
      [...root(node).querySelectorAll('sl-button')].some(
        (b) => b.textContent?.trim() === 'Save rule' && !b.disabled
      )
    );
    await click(node, 'Save rule');
    await waitUntil(() => focused(node)?.getAttribute('part') === 'title');
  });

  describe('when somebody else saves first', () => {
    const edit = async (): Promise<WriteRule> => {
      const node = await mount('?rule=rule-one', false);
      await waitUntil(() => !!nameField(node));
      await waitUntil(() => !!root(node).querySelector('rule-matches'));
      await type(node, 'My name');
      return node;
    };
    const refuse = (): void => {
      apply = () =>
        Response.json(
          { detail: 'The tool or rule changed. Reopen the editor.' },
          { status: 409 }
        );
    };
    const save = async (node: WriteRule): Promise<void> => {
      if (root(node).textContent!.includes('Review rule'))
        await click(node, 'Review rule');
      const ready = (): boolean =>
        [...root(node).querySelectorAll('sl-button')].some(
          (b) => b.textContent?.trim() === 'Save rule' && !b.disabled
        );
      await waitUntil(ready);
      await click(node, 'Save rule');
    };
    const theirs = { ...saved, description: 'Their name', rule_revision: 'r2' };
    const conflict = (node: WriteRule): HTMLElement | null =>
      root(node).querySelector('[data-conflict]');

    it('shows the saved version beside the draft and can keep the draft', async () => {
      const node = await edit();
      refuse();
      detail = { tool: { ...tool, revision: 'two' }, rules: [theirs] };
      await save(node);
      await waitUntil(() => !!conflict(node));
      expect(conflict(node)!.textContent).to.include(
        'Somebody else changed this rule'
      );
      expect(conflict(node)!.textContent).to.include('Their name');
      expect(conflict(node)!.textContent).to.include('My name');
      expect(nameField(node).value).to.equal('My name');
      conflict(node)!.querySelector<HTMLElement>('[data-keep-mine]')!.click();
      apply = () => Response.json({ ids: ['rule-one'] });
      await waitUntil(() => !conflict(node));
      await save(node);
      await waitUntil(() => applied.length === 2);
      expect(applied[1]).to.include({
        description: 'My name',
        original_revision: 'two',
        rule_revision: 'r2',
      });
    });

    it('can use the saved version', async () => {
      const node = await edit();
      refuse();
      detail = { tool: { ...tool, revision: 'two' }, rules: [theirs] };
      await save(node);
      await waitUntil(() => !!conflict(node));
      conflict(node)!.querySelector<HTMLElement>('[data-use-saved]')!.click();
      await waitUntil(() => nameField(node).value === 'Their name');
      expect(Object.keys(sessionStorage).join()).not.to.include('form-draft');
    });

    it('says so when a kept draft is older than the saved rule', async () => {
      (await edit()).remove();
      session = newSession();
      setConsoleSession(session);
      detail = { tool: { ...tool, revision: 'two' }, rules: [theirs] };
      const node = await mount('?rule=rule-one', false);
      await waitUntil(() => !!conflict(node));
      expect(nameField(node).value).to.equal('My name');
    });

    it('only asks for a new review when another rule of the tool changed', async () => {
      const node = await edit();
      refuse();
      detail = {
        tool: { ...tool, revision: 'two' },
        rules: [{ ...theirs, id: 'other' }, saved],
      };
      await save(node);
      await waitUntil(() =>
        root(node).textContent!.includes('The rules of this tool changed.')
      );
      expect(conflict(node)).not.to.exist;
      apply = () => Response.json({ ids: ['rule-one'] });
      await save(node);
      await waitUntil(() => applied.length === 2);
      expect(applied[1]).to.include({ original_revision: 'two', position: 1 });
    });
  });
});
