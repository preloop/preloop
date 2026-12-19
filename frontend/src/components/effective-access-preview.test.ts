import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import {
  EffectiveAccessPreview,
  outcomeSentence,
  readPreviewChoices,
  sampleArguments,
  type EffectiveAccess,
} from './effective-access-preview';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { ConnectedMcpClients } from './connected-mcp-clients';
import './connected-mcp-clients';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';

const held: EffectiveAccess = {
  outcome: 'approval_required',
  scope: 'proposed',
  controlling: {
    key: 'policy',
    label: 'Policy',
    outcome: 'approval',
    detail: 'Large GBP refunds need approval',
  },
  stages: [
    {
      key: 'membership',
      label: 'Client',
      outcome: 'pass',
      detail: 'Signed in',
    },
    {
      key: 'policy',
      label: 'Policy',
      outcome: 'approval',
      detail: 'Large GBP refunds need approval',
    },
  ],
  assignments: [
    {
      source: 'member',
      label: 'janedoe',
      tool_set_id: 'set-1',
      tool_set_name: 'Payments',
      inherited: true,
      proposed: false,
    },
  ],
  credential: {
    preloop: 'Client sign-in (OAuth)',
    upstream: { mode: 'member', auth_type: 'oauth' },
  },
  approval_route: { workflow_id: 'wf-1', workflow_name: 'Finance review' },
  unknowns: ['The upstream service applies its own permissions.'],
};

const allowed: EffectiveAccess = {
  ...held,
  outcome: 'allowed',
  scope: 'saved',
  controlling: null,
  approval_route: null,
};

const choices = {
  subjects: [
    { kind: 'member', id: 'user-1', name: 'Jane Doe', detail: '' },
    { kind: 'client', id: 'user-1:desk', name: 'Desk client', detail: '' },
  ],
  tools: [
    { kind: 'tool', id: 'server-1/refund', name: 'refund', detail: 'Payments' },
  ],
};

function text(el: Element): string {
  return (el.shadowRoot!.textContent ?? '').replace(/\s+/g, ' ');
}

function deferred(): {
  promise: Promise<Response>;
  resolve: (r: Response) => void;
} {
  let resolve!: (r: Response) => void;
  const promise = new Promise<Response>((r) => (resolve = r));
  return { promise, resolve };
}

async function pick(el: EffectiveAccessPreview, label: string, value: string) {
  const select = el.shadowRoot!.querySelector<HTMLSelectElement>(
    `select[aria-label="${label}"]`
  )!;
  select.value = value;
  select.dispatchEvent(new Event('change'));
  await el.updateComplete;
}

function testButton(el: EffectiveAccessPreview): HTMLElement {
  return [...el.shadowRoot!.querySelectorAll('sl-button')].find(
    (b) => b.textContent?.trim() === 'Test a call'
  ) as HTMLElement;
}

describe('effective-access-preview', () => {
  afterEach(() => {
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('names every missing required argument at once', () => {
    const schema = {
      revision: 'v1',
      fields: [
        { name: 'customer_id', types: ['string'], required: true },
        {
          name: 'amount_minor',
          types: ['integer'],
          required: true,
          minor_units: true,
        },
        { name: 'currency', types: ['string'], required: true },
        { name: 'note', types: ['string'], required: false },
      ],
      additional: false,
    } as any;
    const blank = schema.fields.map((f: any) => ({
      name: f.name,
      type: f.types[0],
      value: '',
    }));
    expect(() => sampleArguments(blank, schema)).to.throw(
      'Enter a value for Customer id, Amount in minor units and Currency.'
    );
  });

  it('preserves explicit types, including text that looks like a literal', () => {
    expect(
      sampleArguments([
        { name: 'reference', type: 'string', value: '0012' },
        { name: 'note', type: 'string', value: 'true' },
        { name: 'other', type: 'string', value: 'null' },
        { name: 'text', type: 'string', value: ' ["a"] ' },
        { name: 'amount_minor', type: 'integer', value: '24000' },
        { name: 'urgent', type: 'boolean', value: 'false' },
        { name: 'count', type: 'number', value: '0.3' },
        { name: 'tags', type: 'array', value: '["a"]' },
        { name: 'data', type: 'object', value: '{"code":"0012"}' },
        { name: 'empty', type: 'null', value: 'null' },
      ])
    ).to.deep.equal({
      reference: '0012',
      note: 'true',
      other: 'null',
      text: ' ["a"] ',
      amount_minor: 24000,
      urgent: false,
      count: 0.3,
      tags: ['a'],
      data: { code: '0012' },
      empty: null,
    });
    for (const [type, value] of [
      ['array', '{}'],
      ['integer', '1.2'],
      ['boolean', '1'],
      ['object', '[]'],
      ['object', '{"password":"sample"}'],
      ['array', '[{"session_cookie":"sample"}]'],
      ['number', '1e999'],
      ['integer', '9007199254740993'],
      ['object', '{bad json'],
    ] as const)
      expect(() =>
        sampleArguments([{ name: 'field', type, value }])
      ).to.throw();
  });

  it('checks one visible schema locally, then compares the same call on explicit Test', async () => {
    setNewConsoleForTest(true);
    localStorage.setItem('accessToken', 'test');
    const requests: string[] = [];
    const checks: Record<string, unknown>[] = [];
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      requests.push(String(url));
      if (String(url).endsWith('/choices')) return Response.json(choices);
      if (String(url).includes('/schema?'))
        return Response.json({
          revision: 'v1',
          fields: [
            {
              name: 'amount_minor',
              types: ['integer'],
              minor_units: true,
              required: true,
            },
            { name: 'currency', types: ['string'], required: true },
            { name: 'reference', types: ['string'], required: false },
            { name: 'notify', types: ['boolean'], required: false },
          ],
          additional: false,
        });
      const body = JSON.parse(String(init!.body));
      checks.push(body);
      return Response.json(body.assign ? held : allowed);
    });
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        collapsed
        .subject=${{ kind: 'member', id: 'user-1' }}
        .assign=${true}
        .toolSetId=${'set-1'}
      ></effective-access-preview>`
    );
    expect(requests).to.be.empty;
    const root = el.shadowRoot!;
    testButton(el).click();
    await waitUntil(() => root.querySelector('form'));
    expect(requests.length).to.equal(1);
    await pick(el, 'Tool', 'server-1/refund');
    const input = (name: string): HTMLInputElement =>
      root.querySelector(`input[name="${name}"]`)!;
    await waitUntil(() => input('amount_minor'));
    expect(requests[1]).to.match(
      /\/effective-access\/schema\?tool_id=server-1%2Frefund$/
    );
    expect(requests).to.have.length(2);
    expect(text(el)).to.contain('Amount in minor units');
    expect(input('amount_minor').value).to.equal('');
    expect(root.querySelector('.value-row')).to.equal(null);
    const set = (name: string, value: string): void => {
      input(name).value = value;
      input(name).dispatchEvent(new Event('input'));
    };
    const submit = (): void => root.querySelector('form')!.requestSubmit();
    submit();
    await el.updateComplete;
    // Every missing required field is named once and marked, not only the first.
    const problem = root.querySelector('[role=alert]')!;
    expect(problem.classList.contains('problem')).to.equal(true);
    expect(problem.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'Enter a value for Amount in minor units and Currency.'
    );
    expect(input('amount_minor').getAttribute('aria-invalid')).to.equal('true');
    expect(input('currency').getAttribute('aria-invalid')).to.equal('true');
    expect(input('reference').getAttribute('aria-invalid')).to.equal('false');
    expect(input('currency').getAttribute('aria-describedby')).to.equal(
      'preview-problem'
    );
    await waitUntil(() => root.activeElement === input('amount_minor'));
    expect(checks).to.be.empty;
    set('amount_minor', '24.50');
    set('currency', 'GBP');
    submit();
    await el.updateComplete;
    expect(text(el)).to.include('whole minor units');
    set('amount_minor', '24000');
    set('currency', '123');
    submit();
    await el.updateComplete;
    expect(text(el)).to.include('three-letter currency');
    set('currency', 'GBP');
    set('reference', '0012');
    await pick(el, 'Notify', 'false');
    expect(checks).to.be.empty;
    submit();
    await waitUntil(() => !!root.querySelector('.result'));
    expect(checks).to.have.length(2);
    expect(checks.map((c) => c.assign)).to.deep.equal([true, false]);
    for (const body of checks)
      expect(body).to.deep.include({
        subject: { kind: 'member', id: 'user-1' },
        schema_revision: 'v1',
        tool_id: 'server-1/refund',
        arguments: {
          amount_minor: 24000,
          currency: 'GBP',
          reference: '0012',
          notify: false,
        },
      });
    expect(text(el)).to.include('Saved');
    expect(text(el)).to.include('Proposed');
    for (const width of [360, 390, 767, 768, 820, 1199, 1200, 1280, 1440]) {
      await setViewport({ width, height: 844 });
      expect(el.scrollWidth).to.be.at.most(el.clientWidth);
      if (width < 768)
        expect(input('currency').getBoundingClientRect().height).to.be.at.least(
          44
        );
    }
    set('reference', 'true');
    await el.updateComplete;
    expect(root.querySelector('.result')).to.equal(null);
    const reset = [...root.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Reset sample'
    )!;
    reset.click();
    await el.updateComplete;
    expect(input('currency').value).to.equal('');
    expect(input('reference').value).to.equal('');
    expect(checks).to.have.length(2);
  });

  it('ignores a superseded schema and reloads a changed schema without replaying inputs', async () => {
    setNewConsoleForTest(true);
    localStorage.setItem('accessToken', 'test');
    const later = deferred();
    const stub = sinon.stub(window, 'fetch');
    stub.onFirstCall().resolves(
      Response.json({
        ...choices,
        tools: [...choices.tools, { id: 'builtin/read', name: 'Read' }],
      })
    );
    stub.onSecondCall().returns(later.promise);
    stub
      .onThirdCall()
      .resolves(
        Response.json({ revision: '1', fields: null, additional: true })
      );
    stub.onCall(3).resolves(new Response('{}', { status: 409 }));
    stub.onCall(4).resolves(
      Response.json({
        revision: '2',
        fields: [{ name: 'item', types: ['integer'], required: true }],
      })
    );
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'agent', id: 'agent-1' }}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('form'));
    await pick(el, 'Tool', 'server-1/refund');
    root.querySelector('form')!.requestSubmit();
    expect(stub.callCount).to.equal(2);
    await pick(el, 'Tool', 'builtin/read');
    await waitUntil(() => text(el).includes('Supply the missing arguments'));
    later.resolve(
      Response.json({ fields: [{ name: 'stale', types: ['string'] }] })
    );
    const add = [...root.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Add a sample value'
    )!;
    add.click();
    await el.updateComplete;
    const [key, value] =
      root.querySelectorAll<HTMLInputElement>('.value-row input');
    key.value = 'reference';
    key.dispatchEvent(new Event('input'));
    value.value = 'true';
    value.dispatchEvent(new Event('input'));
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => root.querySelector('input[name=item]'));
    expect(JSON.parse(String(stub.getCall(3).args[1]?.body))).to.deep.include({
      arguments: { reference: 'true' },
      tool_id: 'builtin/read',
      schema_revision: '1',
    });
    expect(root.querySelector('input[name=stale]')).to.equal(null);
    expect(text(el)).to.contain('Tool inputs changed');
    expect(root.querySelector('.result')).to.equal(null);
    expect(stub.callCount).to.equal(5);
  });

  it('uses the host’s scoped choices and drops a tool removed by refresh', async () => {
    setNewConsoleForTest(true);
    localStorage.setItem('accessToken', 'test');
    const cache = new ConsoleReadCache({
      person: 'user-1',
      effectivePerson: 'user-1',
      account: 'account-1',
      scope: 'account',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    const refresh = deferred();
    const stub = sinon.stub(window, 'fetch');
    stub.onFirstCall().resolves(Response.json(choices));
    stub.onSecondCall().returns(refresh.promise);
    stub.onThirdCall().resolves(
      Response.json({
        revision: 'v1',
        fields: [{ name: 'reference', types: ['string'], required: false }],
      })
    );
    await readPreviewChoices().refresh;
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    await pick(el, 'Tool', 'server-1/refund');
    await waitUntil(() => root.querySelector('input[name=reference]'));
    refresh.resolve(Response.json({ subjects: [], tools: [] }));
    await waitUntil(() => !root.querySelector('input[name=reference]'));
    expect(root.querySelector('select')!.value).to.equal('');
    root.querySelector('form')!.requestSubmit();
    expect(stub.callCount).to.equal(3);
    expect(
      cache.peek({ resource: 'effective-access-choices' })?.value
    ).to.deep.equal({ subjects: [], tools: [] });
  });

  for (const reason of ['permission', 'tenant', 'switch']) {
    it(`discards choices, drafts and late inputs on ${reason} change`, async () => {
      setNewConsoleForTest(true);
      localStorage.setItem('accessToken', 'test');
      const cache = new ConsoleReadCache({
        person: 'user-1',
        effectivePerson: 'user-1',
        account: 'account-1',
        scope: 'account',
        accessRevision: 'one',
      });
      setConsoleSession({ enabled: true, permissions: null, cache });
      const pending = deferred();
      const stub = sinon.stub(window, 'fetch');
      stub.onFirstCall().resolves(Response.json(choices));
      stub.onSecondCall().returns(pending.promise);
      const el = await fixture<EffectiveAccessPreview>(
        html`<effective-access-preview></effective-access-preview>`
      );
      await waitUntil(() => el.shadowRoot!.querySelector('form'));
      await pick(el, 'Tool', 'server-1/refund');
      if (reason === 'tenant') setConsoleSession(null);
      if (reason === 'switch') setNewConsoleForTest(false);
      pending.resolve(
        reason === 'permission'
          ? new Response('{}', { status: 403 })
          : Response.json({ fields: null })
      );
      await waitUntil(() => text(el).includes('You cannot test a call'));
      expect(el.shadowRoot!.querySelector('form')).to.equal(null);
      expect(text(el)).not.to.include('Payments');
    });
  }

  it('shows only visible rules and sign-in for the interactive member', async () => {
    setNewConsoleForTest(true);
    localStorage.setItem('accessToken', 'test');
    const cache = new ConsoleReadCache({
      person: 'person-1',
      effectivePerson: 'user-1',
      account: 'account-1',
      scope: 'account',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: ['view_tools'], cache });
    const result = {
      ...held,
      outcome: 'blocked',
      scope: 'saved',
      controlling: {
        key: 'credential',
        outcome: 'block',
        label: 'Sign-in',
        detail: 'Sign-in required',
      },
      signin: [
        { server_id: 'server-1', server_name: 'Payments', pending: false },
      ],
      if_signed_in: 'approval_required',
      rule: {
        id: 'rule-1',
        description: 'Refunds',
        priority: 2,
        action: 'require_approval',
      },
    };
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(Response.json(result));
    fetch
      .onSecondCall()
      .resolves(
        Response.json({ ...result, rule: null, signin: [], if_signed_in: null })
      );
    const block = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
        .toolId=${'server-1/refund'}
      ></effective-access-preview>`
    );
    const root = block.shadowRoot!;
    await waitUntil(() => root.querySelector('.result'));
    expect(text(block)).to.contain('See rule');
    expect(text(block)).not.to.include('Open in Rules');
    expect(root.querySelector('a')?.getAttribute('href')).to.contain(
      'setup_service=server-1'
    );
    expect(text(block)).to.contain('Refused');
    expect(text(block)).to.contain('If the caller signs in');
    expect(text(block)).to.contain('Finance review would be asked.');
    block.subject = { kind: 'agent', id: 'other' };
    await block.updateComplete;
    await waitUntil(() => root.querySelector('.result'));
    expect(root.querySelector('a')).to.equal(null);
    expect(text(block)).not.to.contain('See rule');
    expect(text(block)).not.to.contain('signs in');
    expect(text(block)).to.contain('Refused');
    cache.dispose();
    await block.updateComplete;
    expect(root.querySelector('.result')).to.equal(null);
  });

  it('keeps the classic grant editor free of schema reads', async () => {
    setNewConsoleForTest(false);
    localStorage.setItem('accessToken', 'test');
    const fetch = sinon.stub(window, 'fetch').resolves(Response.json(choices));
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
      ></effective-access-preview>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('select'));
    await pick(el, 'Tool', 'server-1/refund');
    expect(fetch.callCount).to.equal(1);
    expect(text(el)).to.include('Add a sample value');
    expect(text(el)).not.to.include('Supply the missing arguments');
  });

  it('says each outcome in one sentence and never invents a reviewer', () => {
    expect(outcomeSentence(held)).to.equal(
      'Large GBP refunds need approval. It uses the caller’s own sign-in. ' +
        'Finance review would be asked.'
    );
    expect(outcomeSentence({ ...held, approval_route: null })).to.contain(
      'reviewer is not known yet'
    );
    expect(outcomeSentence(allowed)).to.contain('No one would be asked.');
    expect(
      outcomeSentence({ ...held, outcome: 'indeterminate', controlling: null })
    ).to.equal('The upstream service applies its own permissions.');
  });

  it('previews composed properties and labels a proposal as unsaved', async () => {
    localStorage.setItem('accessToken', 'test');
    const bodies: Record<string, unknown>[] = [];
    sinon.stub(window, 'fetch').callsFake(async (_url, init) => {
      bodies.push(JSON.parse(init!.body as string));
      return new Response(JSON.stringify(held));
    });
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'client', id: 'user-1:desk' }}
        .toolId=${'server-1/refund'}
        .toolName=${'Refund on Payments'}
        .toolSetId=${'set-1'}
        .arguments=${{ amount_minor: 10000, currency: 'GBP' }}
        .proposed=${{
          name: 'Payments',
          slug: 'payments',
          description: '',
          enabled: true,
          include_builtins: false,
          members: [],
        }}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('[data-outcome]') !== null);
    expect(bodies[0]).to.deep.include({
      subject: { kind: 'client', id: 'user-1:desk' },
      tool_id: 'server-1/refund',
      tool_set_id: 'set-1',
      assign: false,
    });
    const headline = root.querySelector('.headline')!.textContent!;
    expect(headline.trim().startsWith('Held')).to.equal(true);
    expect(headline).to.contain('Refund on Payments');
    expect(headline).to.contain('Finance review would be asked.');
    expect(text(el)).to.contain('Proposed change, not saved');
    expect(text(el)).not.to.contain('Saved access');
    expect(text(el)).not.to.contain('Passes');
    const details = root.querySelector('details')!;
    expect(details.open).to.equal(false);
    expect(details.textContent).to.contain('from member janedoe');
    expect(root.querySelector('form')).to.equal(null);
  });

  it('keeps Refused and Cannot tell yet neutral', async () => {
    localStorage.setItem('accessToken', 'test');
    const stub = sinon.stub(window, 'fetch');
    stub.onFirstCall().resolves(
      new Response(
        JSON.stringify({
          ...held,
          outcome: 'indeterminate',
          scope: 'saved',
          approval_route: null,
        })
      )
    );
    stub
      .onSecondCall()
      .resolves(new Response(JSON.stringify({ ...held, outcome: 'blocked' })));
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
        .toolId=${'builtin/ask_user'}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('[data-outcome]') !== null);
    let badge = root.querySelector('[data-outcome]')!;
    expect(badge.textContent).to.equal('Cannot tell yet');
    expect(badge.getAttribute('variant')).to.equal('neutral');
    expect(text(el)).to.contain('Saved access');
    el.toolId = 'builtin/other';
    await waitUntil(() => root.querySelector('[data-outcome="blocked"]'));
    badge = root.querySelector('[data-outcome]')!;
    expect(badge.textContent).to.equal('Refused');
    expect(badge.getAttribute('variant')).to.equal('neutral');
  });

  it('drops a late answer for an earlier draft', async () => {
    localStorage.setItem('accessToken', 'test');
    const first = deferred();
    const second = deferred();
    const stub = sinon.stub(window, 'fetch');
    stub.onFirstCall().returns(first.promise);
    stub.onSecondCall().returns(second.promise);
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
        .toolId=${'server-1/refund'}
      ></effective-access-preview>`
    );
    el.arguments = { amount_minor: 1 };
    await el.updateComplete;
    first.resolve(new Response(JSON.stringify(allowed)));
    await new Promise((r) => setTimeout(r, 20));
    expect(el.shadowRoot!.querySelector('[data-outcome]')).to.equal(null);
    expect(text(el)).to.contain('Checking this call');
    second.resolve(new Response(JSON.stringify(held)));
    await waitUntil(() => el.shadowRoot!.querySelector('[data-outcome]'));
    expect(
      el.shadowRoot!.querySelector('[data-outcome]')!.textContent
    ).to.equal('Held');
  });

  it('clears the result on any edit and ignores the reply in flight', async () => {
    localStorage.setItem('accessToken', 'test');
    const pending = deferred();
    let previews = 0;
    sinon.stub(window, 'fetch').callsFake(async (url) => {
      if (String(url).endsWith('/choices'))
        return new Response(JSON.stringify(choices));
      previews++;
      return previews === 1
        ? new Response(JSON.stringify(allowed))
        : pending.promise;
    });
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        collapsed
        .subject=${{ kind: 'member', id: 'user-1' }}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('select')).to.equal(null);
    expect(testButton(el).getAttribute('variant')).not.to.equal('primary');
    testButton(el).click();
    await waitUntil(() => root.querySelector('select[aria-label="Tool"]'));
    // A known subject needs no Who picker.
    expect(root.querySelector('select[aria-label="Who"]')).to.equal(null);
    await pick(el, 'Tool', 'server-1/refund');
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => root.querySelector('[data-outcome="allowed"]'));
    expect(root.querySelector('.headline')!.textContent).to.contain(
      'Refund on Payments'
    );

    // Adding a sample value makes the answer out of date at once.
    const add = [...root.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Add a sample value'
    ) as HTMLElement;
    add.click();
    await el.updateComplete;
    expect(root.querySelector('[data-outcome]')).to.equal(null);
    const [name, value] =
      root.querySelectorAll<HTMLInputElement>('.value-row input');
    name.value = 'amount_minor';
    name.dispatchEvent(new Event('input'));
    value.value = '24000';
    value.dispatchEvent(new Event('input'));
    root.querySelector('form')!.requestSubmit();
    await el.updateComplete;
    // Edit again while the second test is still in flight.
    value.value = '100';
    value.dispatchEvent(new Event('input'));
    await el.updateComplete;
    pending.resolve(new Response(JSON.stringify(held)));
    await new Promise((r) => setTimeout(r, 20));
    expect(root.querySelector('[data-outcome]')).to.equal(null);
    expect(text(el)).not.to.contain('Checking this call');
  });

  it('tells a person without the right that they cannot test here', async () => {
    localStorage.setItem('accessToken', 'test');
    sinon.stub(window, 'fetch').resolves(new Response('{}', { status: 403 }));
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview></effective-access-preview>`
    );
    await waitUntil(() => text(el).includes('You cannot test a call here'));
    expect(el.shadowRoot!.querySelector('form')).to.equal(null);
  });

  it('offers Try again after a failed check and keeps the draft', async () => {
    localStorage.setItem('accessToken', 'test');
    const stub = sinon.stub(window, 'fetch');
    stub.onFirstCall().resolves(new Response('{}', { status: 500 }));
    stub.onSecondCall().resolves(new Response(JSON.stringify(allowed)));
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
        .toolId=${'server-1/refund'}
      ></effective-access-preview>`
    );
    await waitUntil(() =>
      text(el).includes('Could not load a reliable preview')
    );
    const retry = [...el.shadowRoot!.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Try again'
    ) as HTMLElement;
    retry.click();
    await waitUntil(() => el.shadowRoot!.querySelector('[data-outcome]'));
    expect(stub.callCount).to.equal(2);
  });

  it('gives Connections a real empty state in the new console only', async () => {
    localStorage.setItem('accessToken', 'test');
    sinon
      .stub(window, 'fetch')
      .callsFake(async (url) =>
        String(url).endsWith('/connected-mcp-clients')
          ? new Response('[]')
          : new Response('[]')
      );
    setNewConsoleForTest(true);
    try {
      const el = await fixture<ConnectedMcpClients>(
        html`<connected-mcp-clients></connected-mcp-clients>`
      );
      await waitUntil(() => el.shadowRoot!.querySelector('[data-empty]'));
      const empty = el.shadowRoot!.querySelector('[data-empty]')!;
      expect(empty.textContent).to.contain('No client has signed in yet.');
      expect(empty.querySelector('a')!.getAttribute('href')).to.equal(
        '/console/tools?setup=mcp'
      );
    } finally {
      resetConsolePreferencesForTest();
    }
    const old = await fixture<ConnectedMcpClients>(
      html`<connected-mcp-clients></connected-mcp-clients>`
    );
    await waitUntil(() => text(old).includes('No signed-in clients.'));
  });

  it('sits in Connections as a secondary action, only in the new console and for admins', async () => {
    localStorage.setItem('accessToken', 'test');
    let choiceCalls = 0;
    let admin = true;
    sinon.stub(window, 'fetch').callsFake(async (url) => {
      const path = String(url);
      if (path.endsWith('/connected-mcp-clients'))
        return new Response(
          JSON.stringify([
            {
              client_id: 'desk',
              client_name: 'Desk client',
              user_id: 'user-1',
              user_name: 'janedoe',
              first_use: null,
              last_use: null,
              tool_calls: 0,
              tool_set_id: null,
              inherited_tool_sets: [
                { source: 'team', label: 'Support', name: 'Payments' },
              ],
            },
          ])
        );
      if (path.endsWith('/effective-access/choices')) {
        choiceCalls++;
        return new Response(JSON.stringify(choices));
      }
      if (path.includes('/tool-sets') && !admin)
        return new Response('{}', { status: 403 });
      return new Response(JSON.stringify([]));
    });
    const el = await fixture<ConnectedMcpClients>(
      html`<connected-mcp-clients></connected-mcp-clients>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('table'));
    const expectPreviousFrame = () => {
      expect(root.querySelector('effective-access-preview')).to.equal(null);
      expect(root.textContent).not.to.contain('Inherits');
      expect(root.textContent).not.to.contain('Test a call');
    };
    expectPreviousFrame();
    expect(choiceCalls).to.equal(0);
    setNewConsoleForTest(true);
    await waitUntil(() => root.querySelector('effective-access-preview'));
    expect(root.textContent?.replace(/\s+/g, ' ')).to.contain(
      'Inherits Payments from team Support'
    );
    const preview = root.querySelector('effective-access-preview')!;
    await preview.updateComplete;
    // Above the list, closed, and no extra primary on the page.
    expect(
      preview.compareDocumentPosition(root.querySelector('table')!) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).to.not.equal(0);
    expect(preview.hasAttribute('collapsed')).to.equal(true);
    expect(choiceCalls).to.equal(0);
    expect(
      [
        ...root.querySelectorAll('sl-button'),
        ...preview.shadowRoot!.querySelectorAll('sl-button'),
      ].some((b) => b.getAttribute('variant') === 'primary')
    ).to.equal(false);
    const rowButton = [...root.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Test a call'
    )!;
    for (const width of [390, 820, 1280, 1440]) {
      await setViewport({ width, height: 844 });
      expect(el.scrollWidth, String(width)).to.be.at.most(el.clientWidth);
      if (width < 768) {
        expect(rowButton.getBoundingClientRect().height).to.be.at.least(44);
      }
    }
    (rowButton as HTMLElement).click();
    await waitUntil(() =>
      preview.shadowRoot?.querySelector(
        'select[aria-label="Who"] option[value="client|user-1:desk"]'
      )
    );
    await preview.updateComplete;
    expect(
      preview.shadowRoot!.querySelector<HTMLSelectElement>(
        'select[aria-label="Who"]'
      )!.value
    ).to.equal('client|user-1:desk');
    for (const width of [390, 820, 1280, 1440]) {
      await setViewport({ width, height: 844 });
      expect(el.scrollWidth, `open ${width}`).to.be.at.most(el.clientWidth);
      if (width < 768) {
        const picker = preview.shadowRoot!.querySelector('select')!;
        expect(picker.getBoundingClientRect().height).to.be.at.least(44);
      }
    }
    setNewConsoleForTest(false);
    await el.updateComplete;
    expectPreviousFrame();
    expect(choiceCalls).to.equal(1);

    // A member without tool set rights sees no preview in either frame.
    admin = false;
    setNewConsoleForTest(true);
    const member = await fixture<ConnectedMcpClients>(
      html`<connected-mcp-clients></connected-mcp-clients>`
    );
    await waitUntil(() => member.shadowRoot!.querySelector('table'));
    expect(
      member.shadowRoot!.querySelector('effective-access-preview')
    ).to.equal(null);
    expect(member.shadowRoot!.textContent).not.to.contain('Test a call');
  });
});
