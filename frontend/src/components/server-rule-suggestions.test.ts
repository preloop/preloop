import { EditorSession } from '../utils/editor-session';
import { memberToken, renewMember } from '../test-helpers/member-token';
import { html, fixture, expect, waitUntil, oneEvent } from '@open-wc/testing';
import sinon from 'sinon';

import './server-rule-suggestions';
import type { ServerRuleSuggestions } from './server-rule-suggestions';

const REFUND = {
  id: 'refund',
  tool: 'create_refund',
  expression: 'args.amount > 5000',
  action: 'require_approval',
  description: 'large refunds',
  ticked: false,
  sentence:
    'When any agent calls billing create_refund when amount is over 5000: ask for approval using Default Approval Workflow.',
};

const SUGGESTIONS = {
  server_id: 'srv-1',
  server_label: 'billing',
  has_tools: true,
  origin: 'model',
  origin_line: 'Suggested by Example Model',
  rules: [REFUND],
  checks: [
    {
      label: 'an $80.00 refund',
      tool: 'create_refund',
      matches: [{ rule: 'refund', action: 'require_approval' }],
      expected: 'require_approval',
    },
    { label: 'a read', tool: 'list_invoices', matches: [], expected: 'allow' },
  ],
  reads_line: 'Reads run without approval: list_invoices',
  otherwise_line: 'Everything else runs without approval.',
  workflow: 'Default Approval Workflow',
  message: null,
};

const REVISED = {
  ...SUGGESTIONS,
  origin: 'revision',
  origin_line: 'Revised by Example Model',
  rules: [
    {
      ...REFUND,
      id: 'refund-small',
      expression: 'args.amount > 1000',
      ticked: true,
      sentence:
        'When any agent calls billing create_refund when amount is over 1000: ask for approval using Default Approval Workflow.',
    },
  ],
  checks: [
    {
      label: 'a 20.00 refund',
      tool: 'create_refund',
      matches: [{ rule: 'refund-small', action: 'require_approval' }],
      expected: 'require_approval',
    },
  ],
};

describe('ServerRuleSuggestions', () => {
  let fetchStub: sinon.SinonStub;
  let requests: { url: string; body: any }[];
  let answers: any[];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    requests = [];
    answers = [SUGGESTIONS];
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        requests.push({ url, body });
        if (url.endsWith('/rule-suggestions/save')) {
          return new Response(
            JSON.stringify({
              results: body.rules.map((r: any) => ({
                ...r,
                status: 'created',
                summary: `Saved ${r.tool}`,
              })),
            }),
            { status: 200 }
          );
        }
        if (url.endsWith('/rule-suggestions')) {
          return new Response(JSON.stringify(answers.shift() ?? SUGGESTIONS), {
            status: 200,
          });
        }
        return new Response('{}', { status: 404 });
      });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  async function mount(): Promise<ServerRuleSuggestions> {
    const el = await fixture<ServerRuleSuggestions>(
      html`<server-rule-suggestions
        server-id="srv-1"
        server-name="billing"
      ></server-rule-suggestions>`
    );
    await waitUntil(
      () => el.shadowRoot!.querySelector('[data-testid="rule-suggestions"]'),
      'suggestions never shown'
    );
    return el;
  }

  const text = (el: Element) => (el.textContent || '').replace(/\s+/g, ' ');

  it('keeps conditional suggestions on the named server as selections change', async () => {
    answers = [
      {
        ...SUGGESTIONS,
        server_label: 'Catalog',
        rules: [
          { ...REFUND, ticked: true },
          {
            ...REFUND,
            id: 'fallback',
            action: 'deny',
            expression: 'true',
            sentence: 'Block other refunds.',
            ticked: true,
          },
        ],
      },
    ];
    const el = await mount();
    const root = el.shadowRoot!;
    const preview = () => text(root.querySelector('.tool-matches')!);
    expect(preview()).to.include('billing /');
    expect(preview()).to.include('Require approval / Block (conditional)');
    const box = root.querySelector<HTMLInputElement>('[data-rule-id=refund]')!;
    box.checked = false;
    box.dispatchEvent(new CustomEvent('sl-change'));
    await el.updateComplete;
    expect(preview()).to.include('Block').and.not.include('conditional');
    expect(text(root.querySelector('pre')!)).not.to.include('args.amount');
  });

  it('updates the allow warning with the selected tools', async () => {
    answers = [
      {
        ...SUGGESTIONS,
        rules: [
          {
            ...REFUND,
            action: 'allow',
            ticked: true,
            write_warning: 'Write verb “refund”',
          },
        ],
      },
    ];
    const el = await mount();
    const root = el.shadowRoot!;
    expect(root.querySelector('[role=alert]')!.textContent).to.contain(
      'refund'
    );
    const box = root.querySelector('[data-rule-id]') as HTMLInputElement;
    box.checked = false;
    box.dispatchEvent(new CustomEvent('sl-change'));
    await el.updateComplete;
    expect(root.querySelector('[data-testid=tool-matches]')).not.to.exist;
  });

  it('offers SQL presets in multiple-tool authoring without model suggestions', async () => {
    const name = 'Read-only queries run, anything else needs approval';
    answers = [
      {
        ...SUGGESTIONS,
        rules: [],
        checks: [],
        code_presets: [
          {
            tool: 'execute_sql',
            name,
            rules: [
              { ...REFUND, tool: 'execute_sql', expression: 'sql.writes' },
            ],
            checks: [],
          },
        ],
      },
    ];
    const el = await fixture<ServerRuleSuggestions>(html`
      <server-rule-suggestions
        server-id="srv-1"
        authoring
      ></server-rule-suggestions>
    `);
    await waitUntil(() => !!el.shadowRoot!.querySelector('code-rule-presets'));
    const presets = el.shadowRoot!.querySelector('code-rule-presets')!;
    expect(presets.shadowRoot!.textContent).to.contain(name);
  });

  it('says each rule in plain words, what is not covered, and where it comes from', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    expect(text(root.querySelector('h3')!)).to.contain(
      'Suggested rules for billing'
    );
    expect(
      text(root.querySelector('[data-testid="suggestions-origin"]')!)
    ).to.contain('Suggested by Example Model');
    const box = root.querySelector('sl-checkbox') as any;
    expect(text(box)).to.contain(
      'When any agent calls billing create_refund when amount is over 5000'
    );
    expect(box.checked).to.equal(false);
    const covers = text(
      root.querySelector('[data-testid="suggestions-covers"]')!
    );
    expect(covers).to.contain('Reads run without approval');
    expect(covers).to.contain('Everything else runs without approval');
    const details = root.querySelector(
      '[data-testid="suggestions-yaml"]'
    ) as any;
    expect(details.getAttribute('summary')).to.equal('YAML');
    expect(details.open).to.not.equal(true);
  });

  it('re-evaluates the checks for the ticked rules', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    const outcomes = () =>
      Array.from(
        root.querySelectorAll('[data-testid="suggestions-checks"] li')
      ).map(text);
    expect(outcomes()[0]).to.contain('an $80.00 refund');
    expect(outcomes()[0]).to.contain('runs');
    // What the unticked suggestion would do is still said.
    expect(outcomes()[0]).to.contain('if ticked: waits for approval');

    const box = root.querySelector('sl-checkbox') as any;
    box.checked = true;
    box.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(outcomes()[0]).to.contain('waits for approval');
    expect(outcomes()[0]).not.to.contain('if ticked');
    expect(outcomes()[1]).to.contain('a read');
    expect(outcomes()[1]).to.contain('runs');
    expect(text(root.querySelector('pre')!)).to.contain('args.amount > 5000');
  });

  it('revises the draft in plain words and re-renders sentences and checks', async () => {
    answers = [SUGGESTIONS, REVISED];
    const el = await mount();
    const root = el.shadowRoot!;
    const area = root.querySelector('sl-textarea') as any;
    expect(area.getAttribute('placeholder')).to.contain(
      'Only refunds over $50 need approval'
    );
    area.value = 'refunds over 10 dollars need approval';
    area.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    (
      root.querySelector('[data-testid="suggestions-revise"]') as HTMLElement
    ).click();
    await waitUntil(
      () => text(root).includes('over 1000'),
      'revision never shown'
    );
    const revision = requests.filter((r) =>
      r.url.endsWith('/rule-suggestions')
    )[1].body;
    expect(revision.instruction).to.equal(
      'refunds over 10 dollars need approval'
    );
    expect(revision.draft[0].expression).to.equal('args.amount > 5000');
    expect(text(root)).to.contain('Revised by Example Model');
    expect(text(root)).to.contain('using Default Approval Route.');
    expect(text(root)).to.contain('a 20.00 refund');
    expect(text(root)).not.to.contain('over 5000');
  });

  it('collects class batches before showing the split', async () => {
    const page = {
      ...REVISED,
      tool_class: 'writes',
      total_tools: 3,
      checked_tools: 2,
      excluded_tools: ['list_records'],
      next_tool: 'update_record',
    };
    answers = [
      SUGGESTIONS,
      page,
      {
        ...page,
        next_tool: null,
        checked_tools: 3,
        rules: [
          { ...REFUND, id: 'update', tool: 'update_record', ticked: true },
        ],
        excluded_tools: [],
        uncertain_tools: ['update_record'],
      },
    ];
    const el = await mount();
    const root = el.shadowRoot!;
    const area = root.querySelector('sl-textarea') as any;
    area.value = 'everything except reads';
    area.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    (
      root.querySelector('[data-testid="suggestions-revise"]') as HTMLElement
    ).click();
    await waitUntil(() => root.querySelector('sl-input[label="Find a tool"]'));
    expect(text(root)).to.contain('Marked read-only by the server');
    const uncertain = root.querySelector<HTMLInputElement>(
      '[data-rule-id="update"]'
    )!;
    expect(uncertain.checked).to.equal(true);
    uncertain.click();
    await el.updateComplete;
    expect(uncertain.checked).to.equal(false);
    expect(
      text(root.querySelector('[data-testid=suggestions-save]')!)
    ).to.contain('Save 1 approval rule');
    const search = root.querySelector('sl-input')!;
    search.value = 'list_records';
    search.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    expect(text(root.querySelector('.coverage')!)).to.contain('list_records');
    expect(text(root.querySelector('.coverage')!)).not.to.contain(
      'update_record'
    );
    expect(root.querySelector('pre')).to.be.null;
    expect(
      text(root.querySelector('[data-testid=suggestions-save]')!)
    ).to.contain('Save 1 approval rule');
    search.value = '';
    search.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    root
      .querySelector<HTMLInputElement>('[data-rule-id="refund-small"]')!
      .click();
    await el.updateComplete;
    expect(root.querySelector('sl-details[summary*="follows existing policy"]'))
      .to.exist;
    expect(
      requests.filter((r) => r.url.endsWith('/rule-suggestions')).at(-1)?.body
        .start_tool
    ).to.equal('update_record');
  });

  it('discards a late revision before paging or replacing another server’s draft', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    const second = {
      ...SUGGESTIONS,
      server_id: 'srv-2',
      rules: [{ ...REFUND, id: 'current' }],
    };
    const calls: string[] = [];
    fetchStub.callsFake(async (url: string) => {
      if (!url.endsWith('/rule-suggestions')) return new Response(null);
      calls.push(url);
      if (url.includes('/srv-2/')) return Response.json(second);
      await pending;
      return Response.json({ ...REVISED, next_tool: 'next' });
    });
    const area = root.querySelector('sl-textarea')!;
    area.value = 'Review large refunds';
    area.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    const revision = (el as any)._revise();
    await waitUntil(() => calls.length === 1);
    el.serverId = second.server_id;
    await waitUntil(() => root.querySelector('[data-rule-id=current]'));
    release();
    await revision;
    await el.updateComplete;
    expect(calls).to.have.length(2);
    expect(root.querySelector('[data-rule-id=current]')).to.exist;
    expect(root.querySelector('sl-button[loading]')).not.to.exist;
  });

  it('does not save a reviewed selection under another account', async () => {
    answers = [REVISED];
    const el = await mount();
    localStorage.setItem('accessToken', 'other-session');
    el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid=suggestions-save]'
    )!.click();
    await el.updateComplete;
    expect(requests.some((r) => r.url.endsWith('/save'))).to.be.false;
  });

  it('keeps the draft and says so when a revision fails', async () => {
    answers = [
      SUGGESTIONS,
      {
        ...SUGGESTIONS,
        origin: 'none',
        rules: [],
        message:
          'That change could not be made. The tool has no amount argument.',
      },
    ];
    const el = await mount();
    const root = el.shadowRoot!;
    const area = root.querySelector('sl-textarea') as any;
    area.value = 'only on Tuesdays';
    area.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    (
      root.querySelector('[data-testid="suggestions-revise"]') as HTMLElement
    ).click();
    await waitUntil(
      () => root.querySelector('[data-testid="suggestions-revision-note"]'),
      'no note'
    );
    expect(text(root)).to.contain('The tool has no amount argument.');
    expect(text(root)).to.contain('over 5000');
    expect(area.value).to.equal('only on Tuesdays');
  });

  it('explains why a catalog starter is unavailable for the connection', async () => {
    const message =
      "Not offered: Any live-mode write needs approval. This server's tools do not support them.";
    answers = [{ ...SUGGESTIONS, origin: 'catalog', message }];
    const el = await mount();
    expect(text(el.shadowRoot!)).to.contain(message);
  });

  for (const current of [false, true]) {
    it(`waits for the renewed server review before saving suggestions · current ${current}`, async () => {
      localStorage.setItem('accessToken', memberToken(1));
      localStorage.setItem('refreshToken', 'initial');
      const el = await mount();
      let release!: (ok: boolean) => void;
      const pending = new Promise<boolean>((resolve) => (release = resolve));
      const session = new EditorSession(
        () => pending,
        () => el.remove()
      );
      el.editorSession = session;
      try {
        const root = el.shadowRoot!;
        const box = root.querySelector('sl-checkbox')!;
        box.checked = true;
        box.dispatchEvent(new Event('sl-change'));
        const save = fetchStub.withArgs(
          '/api/v1/mcp-servers/srv-1/rule-suggestions/save'
        );
        save.callsFake(async () => Response.json({}, { status: 401 }));
        renewMember(memberToken(2));
        root
          .querySelector<HTMLElement>('[data-testid=suggestions-save]')!
          .click();
        await el.updateComplete;
        expect(save.called).to.be.false;
        release(current);
        await waitUntil(
          () => !el.isConnected || !!root.querySelector('.error')
        );
        expect(save.callCount).to.equal(current ? 1 : 0);
        expect(fetchStub.withArgs('/api/v1/auth/refresh').called).to.equal(
          false
        );
      } finally {
        session.dispose();
      }
    });
  }

  it('saves only the ticked rules with one action', async () => {
    answers = [SUGGESTIONS, REVISED];
    const el = await mount();
    const root = el.shadowRoot!;
    const save = () =>
      root.querySelector('[data-testid="suggestions-save"]') as HTMLElement;
    expect(text(save())).to.contain('Continue without rules');

    const box = root.querySelector('sl-checkbox') as any;
    box.checked = true;
    box.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(text(save())).to.contain('Add rule');

    const done = oneEvent(el, 'suggestions-done');
    save().click();
    const event = await done;
    const call = requests.find((r) => r.url.endsWith('/save'))!;
    expect(call.body.rules).to.deep.equal([
      {
        tool: 'create_refund',
        expression: 'args.amount > 5000',
        action: 'require_approval',
        description: 'large refunds',
      },
    ]);
    expect(event.detail.results[0].status).to.equal('created');
  });

  it('moves on without saving when everything is unticked', async () => {
    const el = await mount();
    const done = oneEvent(el, 'suggestions-done');
    (
      el.shadowRoot!.querySelector(
        '[data-testid="suggestions-save"]'
      ) as HTMLElement
    ).click();
    const event = await done;
    expect(event.detail.results).to.deep.equal([]);
    expect(requests.some((r) => r.url.endsWith('/save'))).to.equal(false);
  });

  it('explains that suggestions failed and a rule can still be added manually', async () => {
    fetchStub.resolves(new Response('{}', { status: 503 }));
    const el = await fixture<ServerRuleSuggestions>(
      html`<server-rule-suggestions></server-rule-suggestions>`
    );
    const loaded = oneEvent(el, 'suggestions-loaded');
    el.serverId = 'srv-1';
    expect((await loaded).detail.message).to.contain(
      'Choose tools to add a rule manually'
    );
  });

  it('keeps the explicit manual picker available after a failed suggestion request', async () => {
    fetchStub.rejects(new Error('Network failed'));
    const el = await fixture<ServerRuleSuggestions>(
      html`<server-rule-suggestions authoring server-id="srv-1"
        ><button slot="pick-tools">
          Choose tools manually
        </button></server-rule-suggestions
      >`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('[role=alert]'));
    expect(
      el
        .shadowRoot!.querySelector<HTMLSlotElement>('slot[name=pick-tools]')!
        .assignedElements()
    ).to.have.length(1);
    expect(text(el.shadowRoot!.querySelector('[role=alert]')!)).to.contain(
      'Suggestions could not be loaded'
    );
  });

  it('shows no block and reports why when nothing is suggested', async () => {
    answers = [
      {
        ...SUGGESTIONS,
        origin: 'none',
        rules: [],
        message: 'No suggested rules for this server.',
      },
    ];
    const el = await fixture<ServerRuleSuggestions>(
      html`<server-rule-suggestions
        server-id="srv-1"
      ></server-rule-suggestions>`
    );
    const loaded = await oneEvent(el, 'suggestions-loaded');
    await el.updateComplete;
    expect(loaded.detail.offered).to.equal(false);
    expect(loaded.detail.message).to.contain('No suggested rules');
    expect(
      el.shadowRoot!.querySelector('[data-testid="rule-suggestions"]')
    ).to.equal(null);
  });
});
