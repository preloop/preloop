import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  WhatThisAllows,
  dependsOnSignIn,
  identityPhrase,
  outcomeLabel,
  outcomeVariant,
  sampleSentence,
  type AccessPreview,
  type AccessSample,
  type AllowsState,
} from './what-this-allows';
import { signInPhrase } from './effective-access-preview';
import './what-this-allows';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';

function preview(over: Partial<AccessPreview>): AccessPreview {
  return {
    outcome: 'allowed',
    scope: 'saved',
    controlling: null,
    stages: [],
    assignments: [],
    credential: { upstream: { mode: 'member', auth_type: 'oauth' } },
    approval_route: null,
    unknowns: [],
    signin: [],
    if_signed_in: null,
    ...over,
  };
}

function sample(
  tool: string,
  server: string,
  over: Partial<AccessPreview>
): AccessSample {
  return {
    tool_id: `${server}/${tool}`,
    tool_name: tool,
    server_name: server,
    reason: 'read',
    read_only: false,
    preview: preview(over),
  };
}

const held = sample('refund', 'Payments', {
  outcome: 'approval_required',
  controlling: {
    key: 'policy',
    label: 'Policy',
    outcome: 'approval',
    detail: 'Large GBP refunds need approval',
  },
  approval_route: { workflow_id: 'wf', workflow_name: 'Support review' },
});
const allowed = sample('reply', 'Tickets', {});
const refused = sample('run_code', 'Edge', {
  outcome: 'blocked',
  controlling: {
    key: 'tool_set',
    label: 'Tool set',
    outcome: 'block',
    detail: 'Support tools: Outside selection (direct assignment)',
  },
  credential: { upstream: { mode: 'none', auth_type: 'none' } },
});
const pending = sample('reply', 'Tickets', {
  outcome: 'indeterminate',
  controlling: {
    key: 'credential',
    label: 'Sign-in',
    outcome: 'unknown',
    detail: 'Signs in to Tickets with their own account after joining',
  },
  credential: { upstream: { mode: 'pending_signin', auth_type: 'oauth' } },
  signin: [{ server_id: 's', server_name: 'Tickets', pending: true }],
  if_signed_in: 'allowed',
});

describe('what-this-allows', () => {
  afterEach(() => {
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('maps the runtime outcomes to four words and colours', () => {
    expect(outcomeLabel('allowed')).to.equal('Allowed');
    expect(outcomeLabel('approval_required')).to.equal('Held');
    expect(outcomeLabel('blocked')).to.equal('Refused');
    expect(outcomeLabel('indeterminate')).to.equal('Cannot tell yet');
    expect(outcomeVariant('allowed')).to.equal('success');
    expect(outcomeVariant('approval_required')).to.equal('warning');
    // Refused and Cannot tell yet are neutral, never red or green.
    expect(outcomeVariant('blocked')).to.equal('neutral');
    expect(outcomeVariant('indeterminate')).to.equal('neutral');
  });

  it('writes one sentence naming action, identity, check and reviewer', () => {
    expect(sampleSentence(held, 'Jane')).to.deep.equal({
      action: 'Refund on Payments.',
      rest: 'Jane’s own sign-in. Large GBP refunds need approval. Asks Support review.',
    });
    expect(sampleSentence(refused, 'Jane')).to.deep.equal({
      action: 'Run code on Edge.',
      rest: 'Outside Support tools. No sign-in is used.',
    });
    expect(sampleSentence(allowed, 'Jane').rest).to.equal(
      'Jane’s own sign-in.'
    );
  });

  for (const [credential_kind, phrase] of [
    ['key', 'dedicated API key'],
    ['oauth', 'dedicated provider account'],
  ] as const)
    it(`identifies a ${phrase} without suggesting personal sign-in`, () => {
      const result = preview({
        credential: {
          upstream: { mode: 'service', auth_type: 'oauth', credential_kind },
        },
      });
      expect(signInPhrase(result)).to.contain(phrase);
      expect(identityPhrase(result, 'Caller', 'Reports')).to.contain(phrase);
    });

  it('distinguishes an assigned member from the caller in both previews', () => {
    const result = preview({
      stages: [
        {
          key: 'credential',
          label: 'Upstream credential',
          outcome: 'pass',
          detail: 'Assigned member oauth connection',
        },
      ],
    });
    expect(signInPhrase(result)).to.contain('assigned member');
    expect(identityPhrase(result, 'Caller', 'Reports')).to.contain(
      'assigned member'
    );
    result.stages[0].detail = 'Personal oauth connection';
    expect(signInPhrase(result)).to.contain('caller’s own');
    expect(identityPhrase(result, 'Caller', 'Reports')).to.equal(
      'Caller’s own sign-in'
    );
  });

  it('never invents a reviewer when only a default route is known', () => {
    const unnamed = {
      ...held,
      preview: { ...held.preview, approval_route: null },
    };
    expect(sampleSentence(unnamed, 'Jane').rest).to.contain(
      'Reviewer not known yet'
    );
  });

  it('names the check that decides once the person has signed in', () => {
    const heldLater = {
      ...pending,
      preview: {
        ...pending.preview,
        stages: [
          pending.preview.controlling!,
          {
            key: 'policy',
            label: 'Policy',
            outcome: 'approval' as const,
            detail: 'Refunds need review',
          },
        ],
        if_signed_in: 'approval_required' as const,
        approval_route: { workflow_id: 'wf', workflow_name: 'Support review' },
      },
    };
    const { rest } = sampleSentence(heldLater, 'Jane', 'approval_required');
    expect(rest).to.contain('Refunds need review.');
    expect(rest).to.contain('Asks Support review.');
    expect(rest).to.not.contain('after joining');
  });

  it('groups only pending sign-in results under the conditional heading', () => {
    expect(dependsOnSignIn(pending)).to.equal(true);
    expect(dependsOnSignIn(refused)).to.equal(false);
    // A known refusal with a missing sign-in stays a refusal.
    const refusedPending = {
      ...refused,
      preview: { ...refused.preview, signin: pending.preview.signin },
    };
    expect(dependsOnSignIn(refusedPending)).to.equal(false);
  });

  it('reads samples for an invitee and shows saved facts apart from sign-in', async () => {
    localStorage.setItem('accessToken', 'test');
    const bodies: Record<string, unknown>[] = [];
    sinon.stub(window, 'fetch').callsFake(async (_url, init) => {
      bodies.push(JSON.parse(init!.body as string));
      return new Response(
        JSON.stringify({ samples: [held, allowed, refused, pending] })
      );
    });
    const states: AllowsState[] = [];
    const el = await fixture<WhatThisAllows>(
      html`<what-this-allows
        .subject=${{ kind: 'invitee', id: 'new' }}
        .invitee=${{ tool_set_id: 'set-1', team_ids: [] }}
        subjectName="Jane"
        @what-this-allows-state=${(e: CustomEvent<AllowsState>) => states.push(e.detail)}
      ></what-this-allows>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelectorAll('li[data-tool]').length === 4);
    expect(bodies[0]).to.deep.equal({
      subject: { kind: 'invitee', id: 'new' },
      invitee: { tool_set_id: 'set-1', team_ids: [] },
    });
    const text = (root.textContent ?? '').replace(/\s+/g, ' ');
    expect(text).to.contain('Proposed');
    expect(text).to.contain('Before sign-in.');
    expect(text).to.contain('Jane needs to connect Tickets');
    expect(text).to.contain('If Jane signs in');
    const chips = [...root.querySelectorAll('li[data-tool] sl-badge')].map(
      (b) => b.textContent!.trim()
    );
    expect(chips).to.deep.equal(['Held', 'Allowed', 'Refused', 'Allowed']);
    expect(states.at(-1)).to.include({ loading: false, fresh: true });
  });

  // Measured in the console with five rows of usual length.
  for (const [width, room] of [
    [390, 560],
    [1024, 337],
    [1440, 287],
  ] as const)
    it(`keeps the room of a full answer at ${width} px`, async () => {
      await setViewport({ width, height: 900 });
      localStorage.setItem('accessToken', 'test');
      let answer!: (response: Response) => void;
      sinon
        .stub(window, 'fetch')
        .returns(new Promise<Response>((resolve) => (answer = resolve)));
      const el = await fixture<WhatThisAllows>(
        html`<what-this-allows
          reserve
          .subject=${{ kind: 'member', id: 'm' }}
          subjectName="Jane"
        ></what-this-allows>`
      );
      const root = el.shadowRoot!;
      const head = () => root.querySelector('header')!.offsetHeight;
      const refresh = root.querySelector<HTMLElement>('header sl-button')!;
      expect(getComputedStyle(refresh).visibility).to.equal('hidden');
      expect(
        root.querySelector<HTMLElement>('.pending')!.offsetHeight
      ).to.equal(room);
      const before = head();
      const samples = [1, 2, 3, 4, 5].map((n) =>
        sample(`refund_${n}`, 'Payments', held.preview)
      );
      answer(new Response(JSON.stringify({ samples })));
      await waitUntil(() => root.querySelectorAll('li').length === 5);
      await el.updateComplete;
      expect(getComputedStyle(refresh).visibility).to.equal('visible');
      expect(head()).to.equal(before);
      expect(root.querySelector('.pending')).to.equal(null);
    });

  it('removes the previous allowance and asks for a fresh preview on error', async () => {
    localStorage.setItem('accessToken', 'test');
    const fetch = sinon.stub(window, 'fetch');
    fetch
      .onFirstCall()
      .resolves(new Response(JSON.stringify({ samples: [allowed] })));
    fetch.onSecondCall().resolves(new Response('{}', { status: 500 }));
    const states: AllowsState[] = [];
    const el = await fixture<WhatThisAllows>(
      html`<what-this-allows
        .subject=${{ kind: 'member', id: 'user-1' }}
        @what-this-allows-state=${(e: CustomEvent<AllowsState>) => states.push(e.detail)}
      ></what-this-allows>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('li[data-tool]') !== null);
    expect(root.textContent).to.contain('Uses the saved settings');
    await el.refresh();
    await el.updateComplete;
    expect(root.querySelector('[role="alert"]')!.textContent).to.contain(
      'Could not load a reliable preview.'
    );
    expect(root.querySelector('li[data-tool]')).to.equal(null);
    expect(states.at(-1)!.fresh).to.equal(false);
  });

  it('keeps only the saved access of a known subject for a return', async () => {
    localStorage.setItem('accessToken', 'test');
    setNewConsoleForTest(true);
    const cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      account: 'account',
      scope: 'account',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    let answer: () => Promise<Response> = async () =>
      new Response(JSON.stringify({ samples: [allowed] }));
    sinon.stub(window, 'fetch').callsFake(() => answer());
    const states: AllowsState[] = [];
    const show = (props: Partial<WhatThisAllows>) =>
      fixture<WhatThisAllows>(
        html`<what-this-allows
          .subject=${props.subject ?? { kind: 'member', id: 'user-1' }}
          .invitee=${props.invitee}
          @what-this-allows-state=${(e: CustomEvent<AllowsState>) => states.push(e.detail)}
        ></what-this-allows>`
      );
    const drawn = (el: HTMLElement) =>
      el.shadowRoot!.querySelectorAll('li[data-tool]').length;
    const planned = {
      subject: { kind: 'invitee', id: 'new' },
      invitee: { tool_set_id: 'set-1', team_ids: [] },
    } as unknown as Partial<WhatThisAllows>;
    for (const props of [{}, planned]) {
      const el = await show(props);
      await waitUntil(() => drawn(el) === 1);
      el.remove();
    }

    const later = Promise.withResolvers<Response>();
    answer = () => later.promise.then((r) => r.clone());
    // A plan is never kept: the person would review an older answer.
    const plan = await show(planned);
    expect(drawn(plan)).to.equal(0);
    // The saved access is drawn at once, but nobody may act on it as checked.
    const back = await show({});
    expect(drawn(back)).to.equal(1);
    expect(states.at(-1)).to.include({ loading: true, fresh: false });
    later.resolve(new Response('{}', { status: 403 }));
    await waitUntil(() => drawn(back) === 0);
    cache.dispose();
  });

  it('uses the planned invitation for a custom call and clears it on a scope edit', async () => {
    localStorage.setItem('accessToken', 'test');
    setNewConsoleForTest(true);
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().resolves(
      new Response(
        JSON.stringify({
          tools: [{ id: 'tool-1', name: 'read', detail: 'Example' }],
          subjects: [],
        })
      )
    );
    fetch.onSecondCall().resolves(
      Response.json({
        revision: 'v1',
        fields: [{ name: 'reference', types: ['string'], required: true }],
        additional: false,
      })
    );
    fetch
      .onThirdCall()
      .resolves(Response.json({ ...pending.preview, scope: 'proposed' }));
    const plan = { tool_set_id: 'set-1', team_ids: ['team-1'] };
    const host = await fixture<WhatThisAllows>(
      html`<what-this-allows
        .subject=${{ kind: 'invitee', id: 'new' }}
        .invitee=${plan}
        .samples=${[held, allowed, refused, sample('view', 'Calendar', {}), sample('fetch', 'Archive', {})]}
      ></what-this-allows>`
    );
    const block = host.shadowRoot!.querySelector('effective-access-preview')!;
    const root = block.shadowRoot!;
    root.querySelector('sl-button')!.click();
    await waitUntil(() => !!root.querySelector('select'));
    expect(root.querySelector('[aria-label="Who"]')).to.equal(null);
    const tool = root.querySelector('select')!;
    tool.value = 'tool-1';
    tool.dispatchEvent(new Event('change'));
    await waitUntil(() => root.querySelector('input[name=reference]'));
    const field = root.querySelector<HTMLInputElement>(
      'input[name=reference]'
    )!;
    field.value = 'null';
    field.dispatchEvent(new Event('input'));
    expect(fetch.callCount).to.equal(2);
    expect(
      host.shadowRoot!.querySelectorAll('effective-access-preview')
    ).to.have.length(1);
    root.querySelector('form')!.requestSubmit();
    await waitUntil(() => !!root.querySelector('.result'));
    expect(JSON.parse(fetch.thirdCall.args[1]!.body as string)).to.deep.include(
      {
        subject: { kind: 'invitee', id: 'new' },
        invitee: plan,
        tool_id: 'tool-1',
        arguments: { reference: 'null' },
      }
    );
    expect(fetch.callCount).to.equal(3);
    expect(
      [...root.querySelectorAll('[data-outcome]')].map((e) =>
        e.textContent?.trim()
      )
    ).to.deep.equal(['Cannot tell yet', 'Allowed']);
    expect(root.textContent).to.contain('Proposed change');
    expect(root.textContent).not.to.contain('Saved access');
    host.invitee = { no_tools: true };
    await host.updateComplete;
    await block.updateComplete;
    expect(root.querySelector('.result')).to.equal(null);
  });

  it('ignores a stale response after the inputs change', async () => {
    localStorage.setItem('accessToken', 'test');
    let release!: (r: Response) => void;
    const fetch = sinon.stub(window, 'fetch');
    fetch.onFirstCall().returns(new Promise((r) => (release = r)));
    fetch
      .onSecondCall()
      .resolves(new Response(JSON.stringify({ samples: [refused] })));
    const el = await fixture<WhatThisAllows>(
      html`<what-this-allows
        .subject=${{ kind: 'member', id: 'user-1' }}
      ></what-this-allows>`
    );
    el.subject = { kind: 'member', id: 'user-2' };
    await waitUntil(() => el.shadowRoot!.querySelector('li[data-tool]'));
    release(new Response(JSON.stringify({ samples: [allowed] })));
    await new Promise((r) => setTimeout(r, 20));
    const chips = [
      ...el.shadowRoot!.querySelectorAll('li[data-tool] sl-badge'),
    ];
    expect(chips.map((c) => c.textContent!.trim())).to.deep.equal(['Refused']);
  });

  it('says so when the viewer cannot test calls', async () => {
    localStorage.setItem('accessToken', 'test');
    const calls = sinon
      .stub(window, 'fetch')
      .resolves(new Response('{}', { status: 403 }));
    const el = await fixture<WhatThisAllows>(
      html`<what-this-allows
        .subject=${{ kind: 'member', id: 'user-1' }}
      ></what-this-allows>`
    );
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('You cannot test a call here.')
    );
    expect(el.shadowRoot!.textContent).to.not.contain('Test a call');
    el.subject = { kind: 'member', id: 'user-2' };
    await el.updateComplete;
    expect(calls.callCount).to.equal(1);
    expect(el.shadowRoot!.textContent).to.contain(
      'You cannot test a call here.'
    );
  });

  it('shows the empty state and keeps Test a call secondary', async () => {
    localStorage.setItem('accessToken', 'test');
    sinon
      .stub(window, 'fetch')
      .resolves(new Response(JSON.stringify({ samples: [] })));
    const el = await fixture<WhatThisAllows>(
      html`<what-this-allows
        .subject=${{ kind: 'member', id: 'user-1' }}
      ></what-this-allows>`
    );
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes(
        'No example calls: this account has no discovered tools yet.'
      )
    );
    expect(
      el.shadowRoot!.querySelector('sl-button[variant="primary"]')
    ).to.equal(null);
  });
});
