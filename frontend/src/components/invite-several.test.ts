import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import type { InvitePerson } from './invite-person';
import { InviteSeveral, MAX_ADDRESSES, parseAddresses } from './invite-several';
import './invite-several';

const permissions = [
  'invite_users',
  'view_users',
  'view_teams',
  'manage_billing',
];
const profile = { id: 'm', person_id: 'p', account_id: 'a', permissions };

function beginSession(): void {
  localStorage.setItem('accessToken', 'local');
  setConsoleSession({
    enabled: true,
    permissions,
    cache: new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'm',
      account: 'a',
      scope: 'account',
      accessRevision: 'one',
    }),
  });
}

const roles = [
  {
    id: 'r-exec',
    name: 'executor',
    description: null,
    is_system_role: true,
    permissions: ['view_tools'],
  },
];

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

const reviewed = {
  account_id: 'a',
  invited_by: 'm',
  scope_digest: 'scope',
  no_tools: true,
  tool_set_id: 'empty',
  workflow_id: null,
  role_ids: 'r-exec',
  team_ids: null,
};

/** Offline replies only. `send` decides each POST /invitations reply. */
function stubApi(
  send: (body: { email: string }) => Promise<Response> | Response = (b) =>
    json(
      {
        ...reviewed,
        id: 'inv',
        email: b.email,
        status: 'pending',
        email_sent: true,
      },
      201
    ),
  readProfile: () => Response | Promise<Response> = () => json(profile),
  checkout?: (request: RequestInit) => Response
) {
  const posts: { email: string; role_ids?: string[]; team_ids?: string[] }[] =
    [];
  sinon.stub(window, 'fetch').callsFake(async (input, init) => {
    const url = String(input);
    if (url.endsWith('/auth/users/me')) return readProfile();
    if (url.endsWith('/billing/create-checkout-session') && checkout)
      return checkout(init!);
    if (
      init?.method === 'POST' &&
      url.endsWith('/invitations/reviewed/create')
    ) {
      const body = JSON.parse(init.body as string);
      posts.push(body);
      return send(body);
    }
    if (url.includes('/effective-access/preview'))
      return json({
        scope: 'proposed',
        outcome: 'blocked',
        controlling: null,
        credential: null,
        signin: [],
        if_signed_in: null,
        assignments: [],
        stages: [],
        unknowns: [],
        approval_route: null,
      });
    if (url.includes('/effective-access/choices'))
      return json({ subjects: [], tools: [] });
    if (url.includes('/effective-access/schema'))
      return json({ fields: [], revision: 's', additional: false });
    if (url.includes('/effective-access/samples')) return json({ samples: [] });
    if (url.includes('/features'))
      return json({
        features: { user_management: true, team_management: true, rbac: true },
      });
    if (url.endsWith('/tool-sets/mine'))
      return json({ can_manage: true, assignments: [] });
    if (url.includes('/roles')) return json({ roles, total: 1 });
    if (url.includes('/teams'))
      return json({ teams: [{ id: 't-1', name: 'Support' }], total: 1 });
    if (url.includes('/tool-sets')) return json([]);
    if (url.includes('/approval-workflows')) return json([]);
    return json({});
  });
  return posts;
}

const root = (el: InviteSeveral) => el.shadowRoot!;
const person = (el: InviteSeveral) =>
  root(el).querySelector<InvitePerson>('invite-person')!;
const p = (el: InviteSeveral) => person(el).shadowRoot!;
const primaryOf = (r: ShadowRoot) =>
  r.querySelector<HTMLElement>('sl-button[variant="primary"]')!;
const text = (r: ShadowRoot) => r.textContent!.replace(/\s+/g, ' ');

async function enter(el: InviteSeveral, value: string): Promise<void> {
  await waitUntil(() => root(el).querySelector('textarea'));
  const area = root(el).querySelector('textarea')!;
  area.value = value;
  area.dispatchEvent(new Event('input'));
  primaryOf(root(el)).click();
  await el.updateComplete;
}

async function startReview(el: InviteSeveral): Promise<void> {
  primaryOf(root(el)).click();
  await el.updateComplete;
  await waitUntil(() => person(el).open);
  await waitUntil(() => text(p(el)).includes('More options'));
}

/** Drive one person through Person, Tools, Review and Send invite. */
async function sendOne(el: InviteSeveral): Promise<void> {
  const pr = p(el);
  // Nothing is carried from the last person: the role must be chosen.
  primaryOf(pr).click();
  await person(el).updateComplete;
  expect(text(pr)).to.contain('Choose a role.');
  [...pr.querySelectorAll<HTMLLabelElement>('label.choice')]
    .find((l) => l.textContent!.trim().startsWith('Member'))!
    .querySelector('input')!
    .click();
  await person(el).updateComplete;
  primaryOf(pr).click();
  await person(el).updateComplete;
  expect(
    pr.querySelector<HTMLInputElement>('input[name="set"]:checked')
  ).to.equal(null);
  pr.querySelector<HTMLInputElement>('input[name="set"]')!.click();
  await person(el).updateComplete;
  primaryOf(pr).click();
  await person(el).updateComplete;
  await waitUntil(() => !primaryOf(pr).hasAttribute('disabled'));
  primaryOf(pr).click();
}

describe('invite-several', () => {
  beforeEach(beginSession);
  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    invalidateApiCaches();
    localStorage.removeItem('accessToken');
  });

  it('separates valid, invalid and repeated addresses', () => {
    const parsed = parseAddresses(
      'a@example.com, not-an-address\nB@example.com;a@EXAMPLE.com'
    );
    expect(parsed.valid).to.deep.equal(['a@example.com', 'B@example.com']);
    expect(parsed.invalid).to.deep.equal(['not-an-address']);
    expect(parsed.duplicate).to.deep.equal(['a@EXAMPLE.com']);
    const many = Array.from(
      { length: MAX_ADDRESSES + 1 },
      (_, i) => `p${i}@example.com`
    ).join(' ');
    expect(parseAddresses(many).tooMany).to.equal(true);
  });

  it('confirms each person on their own and sends one request each', async () => {
    localStorage.setItem('accessToken', 'local');
    const posts = stubApi();
    const sent = sinon.spy();
    const el = await fixture<InviteSeveral>(
      html`<invite-several @invite-person-sent=${sent}></invite-several>`
    );
    el.open = true;
    await waitUntil(
      () => root(el).activeElement?.tagName === 'TEXTAREA',
      'the address field takes focus on open'
    );
    await enter(el, 'not-valid');
    expect(text(root(el))).to.contain('Enter at least one valid address.');
    await enter(el, 'one@example.com\nbad\ntwo@example.com\nONE@example.com');
    expect(text(root(el))).to.contain('2 to review · 0 sent');
    expect(text(root(el))).to.contain('Not valid, left out: bad');
    expect(text(root(el))).to.contain(
      'Listed twice, left out: ONE@example.com'
    );
    expect(posts).to.have.length(0);

    await startReview(el);
    expect(
      p(el).querySelector<HTMLInputElement>('input[type="email"]')!.value
    ).to.equal('one@example.com');
    expect(posts).to.have.length(0);
    await sendOne(el);
    await waitUntil(() => text(p(el)).includes('Step 4 of 4'));
    primaryOf(p(el)).click();
    await waitUntil(() => !person(el).open);
    await el.updateComplete;
    expect(text(root(el))).to.contain('1 to review · 1 sent');
    expect(sent.callCount).to.equal(1);

    await startReview(el);
    expect(
      p(el).querySelector<HTMLInputElement>('input[type="email"]')!.value
    ).to.equal('two@example.com');
    await sendOne(el);
    await waitUntil(() => text(p(el)).includes('Step 4 of 4'));
    expect(posts.map((b) => b.email)).to.deep.equal([
      'one@example.com',
      'two@example.com',
    ]);
    primaryOf(p(el)).click();
    await waitUntil(() => !person(el).open);
    await el.updateComplete;
    expect(text(root(el))).to.contain('0 to review · 2 sent');
    expect(primaryOf(root(el)).textContent!.trim()).to.equal('Done');
  });

  for (const change of ['none', 'person', 'membership', 'account', 'grants']) {
    it(`revalidates the queue on renewal during Send with changed ${change}`, async () => {
      let release!: (r: Response) => void;
      let confirm!: (r: Response) => void;
      const posts = stubApi(
        () => new Promise((r) => (release = r)),
        // Hold only the renewal that races the first Send; the fresh
        // access check when the next person opens answers at once.
        () =>
          posts.length && !confirm
            ? new Promise((r) => (confirm = r))
            : json(profile)
      );
      const el = await fixture<InviteSeveral>(
        html`<invite-several open></invite-several>`
      );
      await enter(el, 'one@example.com two@example.com');
      await startReview(el);
      await sendOne(el);
      await waitUntil(() => !!release);
      invalidateApiCaches('refresh');
      await waitUntil(() => !!confirm);
      release(
        json(
          {
            ...reviewed,
            id: 'i',
            email: 'one@example.com',
            status: 'pending',
            email_sent: false,
          },
          201
        )
      );
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(text(p(el))).not.to.include('Step 4 of 4');
      const renewed = { ...profile };
      if (change === 'person') renewed.person_id = 'other';
      if (change === 'membership') renewed.id = 'other';
      if (change === 'account') renewed.account_id = 'other';
      if (change === 'grants') renewed.permissions = ['invite_users'];
      confirm(json(renewed));
      if (change === 'none') {
        await waitUntil(() => text(p(el)).includes('Step 4 of 4'));
        primaryOf(p(el)).click();
        await waitUntil(() => !person(el).open);
        expect(text(root(el)))
          .to.include('1 to review · 1 created')
          .and.include('Email not sent');
        await startReview(el);
        expect(person(el).initialEmail).to.equal('two@example.com');
      } else {
        await waitUntil(() => !el.open);
        expect(text(root(el))).not.to.include('example.com');
        expect(person(el).open).to.equal(false);
      }
      expect(posts).to.have.length(1);
    });
  }

  for (const billing of [true, false]) {
    it(`checks Team billing (${billing}) before saving only remaining reviews`, async () => {
      const requests: unknown[] = [];
      let draft;
      const posts = stubApi(
        () => json({ detail: { required_plan: 'team' } }, 402),
        () =>
          json({
            ...profile,
            permissions:
              billing || !posts.length
                ? permissions
                : ['invite_users', 'view_users'],
          }),
        (request) => {
          requests.push(JSON.parse(request.body as string));
          draft = JSON.parse(sessionStorage.getItem('invitationCheckout')!);
          return json({
            action: 'unavailable',
            message: 'Checkout unavailable',
          });
        }
      );
      const el = await fixture<InviteSeveral>(
        html`<invite-several open></invite-several>`
      );
      await enter(el, 'one@example.com two@example.com');
      await startReview(el);
      await sendOne(el);
      await waitUntil(() => text(p(el)).includes('Start Team trial'));
      p(el).querySelector<HTMLElement>('[role=alert] sl-button')!.click();
      await waitUntil(() =>
        text(p(el)).includes(
          billing ? 'Could not open checkout' : 'Ask the account owner'
        )
      );
      expect(requests).to.deep.equal(
        billing
          ? [
              {
                plan_id: 'team',
                interval: 'month',
                return_to: '/console/settings/users?invite=resume',
              },
            ]
          : []
      );
      if (billing)
        expect(draft).to.deep.include({
          emails: 'one@example.com',
          roleIds: ['r-exec'],
          teamIds: [],
          person: {
            role: 'member',
            toolSet: 'none',
            workflowId: '',
            remaining: ['two@example.com'],
          },
        });
      expect(sessionStorage.getItem('invitationCheckout')).to.equal(null);
      expect(posts).to.have.length(1);
    });
  }

  it('stops on an unclear result and never sends that person again', async () => {
    localStorage.setItem('accessToken', 'local');
    const posts = stubApi(() => json({ detail: 'upstream' }, 502));
    const el = await fixture<InviteSeveral>(
      html`<invite-several open></invite-several>`
    );
    await enter(el, 'one@example.com two@example.com');
    await startReview(el);
    await sendOne(el);
    await waitUntil(() =>
      text(p(el)).includes('Could not confirm the invitation')
    );
    expect(primaryOf(p(el)).hasAttribute('disabled')).to.equal(true);
    await person(el).send();
    expect(posts).to.have.length(1);
    // Close the person dialog the way a person would.
    p(el).querySelector('sl-dialog')!.hide();
    await waitUntil(() => !person(el).open);
    await el.updateComplete;
    expect(text(root(el))).to.contain('1 to review · 0 sent · 1 not confirmed');
    expect(text(root(el))).to.contain('Check People before continuing.');
    expect(primaryOf(root(el)).hasAttribute('disabled')).to.equal(true);
    await waitUntil(
      () => root(el).activeElement?.classList.contains('reconcile') ?? false
    );
    root(el).querySelector<HTMLElement>('.reconcile')!.click();
    await el.updateComplete;
    expect(primaryOf(root(el)).hasAttribute('disabled')).to.equal(false);
    expect(posts).to.have.length(1);
  });

  it('keeps a refused person as a draft that can be removed', async () => {
    localStorage.setItem('accessToken', 'local');
    stubApi(() => json({ detail: 'Could not send the invitation.' }, 400));
    const el = await fixture<InviteSeveral>(
      html`<invite-several open></invite-several>`
    );
    await enter(el, 'one@example.com two@example.com');
    await startReview(el);
    await sendOne(el);
    await waitUntil(() => text(p(el)).includes('Could not send'));
    p(el).querySelector('sl-dialog')!.hide();
    await waitUntil(() => !person(el).open);
    await el.updateComplete;
    expect(text(root(el))).to.contain('Not sent');
    expect(text(root(el))).to.contain('2 to review · 0 sent');
    const drop = [...root(el).querySelectorAll<HTMLElement>('sl-button')].find(
      (b) => b.textContent!.trim() === 'Remove'
    )!;
    drop.click();
    await el.updateComplete;
    expect(text(root(el))).to.contain('1 to review');
    expect(text(root(el))).to.not.contain('one@example.com');
  });

  it('carries only the remaining drafts into Edit and forgets all on close', async () => {
    localStorage.setItem('accessToken', 'local');
    stubApi();
    const el = await fixture<InviteSeveral>(
      html`<invite-several open></invite-several>`
    );
    await enter(el, 'one@example.com two@example.com bad');
    [...root(el).querySelectorAll<HTMLElement>('sl-button')]
      .find((b) => b.textContent!.trim() === 'Edit addresses')!
      .click();
    await el.updateComplete;
    expect(root(el).querySelector('textarea')!.value).to.equal(
      'one@example.com\ntwo@example.com'
    );
    el.open = false;
    await el.updateComplete;
    el.open = true;
    await waitUntil(() => root(el).querySelector('textarea'));
    expect(root(el).querySelector('textarea')!.value).to.equal('');
  });

  it('keeps a reopened list when the earlier hide finishes late', async () => {
    localStorage.setItem('accessToken', 'local');
    stubApi();
    const el = await fixture<InviteSeveral>(
      html`<invite-several open></invite-several>`
    );
    await waitUntil(() => root(el).querySelector('textarea'));
    el.open = false;
    await el.updateComplete;
    el.open = true;
    await waitUntil(() => root(el).querySelector('textarea'));
    const dialog = root(el).querySelector('sl-dialog')!;
    // The hide animation of the earlier close ends after the reopen.
    dialog.dispatchEvent(new CustomEvent('sl-after-hide'));
    await el.updateComplete;
    expect(el.open).to.equal(true);
    expect(root(el).querySelector('textarea')).to.exist;
    expect(text(root(el))).not.to.include('Checking invitation access');
  });

  it('ignores a send that resolves after the list was closed', async () => {
    localStorage.setItem('accessToken', 'local');
    let release!: (r: Response) => void;
    stubApi(
      (b) =>
        new Promise<Response>((resolve) => {
          release = () =>
            resolve(
              json(
                {
                  ...reviewed,
                  id: 'i',
                  email: b.email,
                  status: 'pending',
                  email_sent: true,
                },
                201
              )
            );
        })
    );
    const el = await fixture<InviteSeveral>(
      html`<invite-several open></invite-several>`
    );
    await enter(el, 'one@example.com');
    await startReview(el);
    await sendOne(el);
    await waitUntil(() => release !== undefined);
    el.open = false;
    await el.updateComplete;
    release(new Response());
    await new Promise((r) => setTimeout(r, 50));
    el.open = true;
    await waitUntil(() => root(el).querySelector('textarea'));
    expect(root(el).querySelector('textarea')).to.exist;
    expect(root(el).querySelector('ul.drafts')).to.equal(null);
  });
});
