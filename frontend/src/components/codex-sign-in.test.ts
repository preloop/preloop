import { expect, fixture, html, oneEvent, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import type { InboxRow } from '../console-inbox-item';
import './codex-sign-in';
import type { CodexSignIn } from './codex-sign-in';
import './inbox-notice';
import type { InboxNotice } from './inbox-notice';
import './subscription-card';
import type { SubscriptionCard } from './subscription-card';

const CODE = {
  verification_url: 'https://auth.example.com/codex/device',
  user_code: 'ABCD-12345',
  interval: 0.3,
  expires_at: '2030-01-01T00:00:00Z',
  handle: 'opaque-handle',
};

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const words = (root: ParentNode | null | undefined): string =>
  (root?.textContent ?? '').replace(/\s+/g, ' ').trim();

describe('codex-sign-in', () => {
  let answers: Response[];
  let calls: { url: string; body: string }[];
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    answers = [];
    calls = [];
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      // Icons load through fetch too and must not use up an answer.
      if (!String(input).includes('/sign-in')) return json({});
      calls.push({ url: String(input), body: String(init?.body ?? '') });
      return answers.shift() ?? json({ status: 'pending' });
    });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  const mount = () =>
    fixture<CodexSignIn>(html`<codex-sign-in login-id="s1"></codex-sign-in>`);
  const click = (el: CodexSignIn, label: string) =>
    [...el.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')]
      .find((button) => words(button) === label)!
      .click();

  it('shows the code and reports once the login is stored', async () => {
    const el = await mount();
    answers = [
      json(CODE),
      json({ status: 'pending' }),
      json({ status: 'done' }),
    ];
    const done = oneEvent(el, 'signed-in');
    click(el, 'Sign in again');
    await waitUntil(() => el.shadowRoot!.querySelector('[data-code]'));
    expect(words(el.shadowRoot!.querySelector('[data-code]'))).to.equal(
      'ABCD-12345'
    );
    const link = el.shadowRoot!.querySelector('a')!;
    expect(link.href).to.equal(CODE.verification_url);
    expect(link.rel).to.equal('noopener');
    await done;
    await el.updateComplete;
    expect(!!el.shadowRoot!.querySelector('sl-dialog')).to.equal(false);
    expect(calls[0].url).to.contain('/logins/s1/sign-in');
    expect(JSON.parse(calls[1].body)).to.deep.equal({
      handle: 'opaque-handle',
    });
  });

  it('says why a sign-in failed and offers a new code', async () => {
    const el = await mount();
    answers = [
      json(CODE),
      json({ detail: 'That is a different ChatGPT account.' }, 409),
      json({ ...CODE, user_code: 'WXYZ-67890', interval: 60 }),
    ];
    click(el, 'Sign in again');
    await waitUntil(() =>
      words(el.shadowRoot).includes('different ChatGPT account')
    );
    expect(!!el.shadowRoot!.querySelector('[data-code]')).to.equal(false);
    click(el, 'Get a new code');
    await waitUntil(() => words(el.shadowRoot).includes('WXYZ-67890'));
  });

  it('stops asking when the dialog closes', async () => {
    const el = await mount();
    answers = [json(CODE)];
    click(el, 'Sign in again');
    await waitUntil(() => el.shadowRoot!.querySelector('[data-code]'));
    click(el, 'Cancel');
    await el.updateComplete;
    const asked = calls.length;
    await new Promise((resolve) => setTimeout(resolve, 500));
    expect(calls.length).to.be.at.most(asked + 1);
    expect(!!el.shadowRoot!.querySelector('sl-dialog')).to.equal(false);
  });

  it('is the action of the Inbox item for a person who may use it', async () => {
    const row = {
      id: 'sign_in:s1',
      kind: 'failures',
      priority: 4,
      deadline: null,
      requested_at: '2026-12-01T09:00:00+00:00',
      decided_at: null,
      revision: '1',
      eligible: true,
      title: 'Codex sign-in expired. 2 flows are waiting',
      detail: 'Codex models cannot run until somebody signs in again.',
      evidence: {
        source: 'sign_in',
        login_id: 's1',
        models: ['Codex example'],
        waiting_flows: 2,
        failed_runs: 3,
        failed_requests: 1,
      },
      case_id: null,
      fingerprint: 'ended:1',
      state: 'waiting',
    } as unknown as InboxRow;
    const notice = async (permissions: string[]) => {
      const el = await fixture<InboxNotice>(
        html`<inbox-notice
          .row=${row}
          .permissions=${permissions}
        ></inbox-notice>`
      );
      return el.shadowRoot!;
    };
    const allowed = await notice(['edit_ai_models']);
    expect(words(allowed)).to.contain('Waiting runs start by themselves');
    expect(words(allowed)).to.contain('3 runs, 1 request');
    expect(
      allowed.querySelector('codex-sign-in')!.getAttribute('login-id')
    ).to.equal('s1');
    expect(
      !!(await notice(['view_cost'])).querySelector('codex-sign-in')
    ).to.equal(false);
  });

  it('is offered on the subscription card only where the login needs it', async () => {
    const group = {
      id: 'g1',
      provider: 'openai',
      provider_label: 'ChatGPT / Codex',
      plan_label: 'ChatGPT Plus',
      plan_source: 'provider',
      origin: 'gateway',
      owner: null,
      seats: [
        {
          id: 'seat1',
          email: 'jane@example.com',
          assigned_user: null,
          identity_source: 'provider_profile',
          login_ids: ['s1', 's2'],
          windows: [],
        },
      ],
    };
    const login = (id: string, sign_in: string | null) => ({
      id,
      provider: 'openai-codex',
      provider_label: 'ChatGPT / Codex',
      plan: null,
      // A rejected access token leaves the stored status untouched.
      credential_status: 'active',
      sign_in,
      owners: [],
      models: [],
      agents: [],
      quota: null,
      created_at: null,
      last_reading_at: null,
      idle_days: null,
      is_idle: false,
    });
    const el = await fixture<SubscriptionCard>(
      html`<subscription-card
        .group=${group}
        .logins=${new Map([
          ['s1', login('s1', 'required')],
          ['s2', login('s2', null)],
        ])}
        .signIn=${true}
      ></subscription-card>`
    );
    const buttons = el.shadowRoot!.querySelectorAll('codex-sign-in');
    expect([...buttons].map((b) => b.getAttribute('login-id'))).to.deep.equal([
      's1',
    ]);
    expect(words(el.shadowRoot)).to.contain('Needs sign-in again');
  });
});
