import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import {
  accessLaunch,
  type AccessRequestDialog,
  type AccessLaunch,
} from './access-request-dialog';
import './access-request-dialog';
import '../views/authed/access-directory';
import './person-access';
import './team-access-dialog';

const scope = {
  person: 'p',
  effectivePerson: 'm',
  account: 'a',
  scope: 'account',
  accessRevision: '1',
};
const pending = { id: 'req', case_id: 'original', state: 'pending' };
const result = {
  name: 'Member',
  current: 'Limited',
  proposed: 'Private',
  affected: [],
  tool: 'read',
  case_id: 'original',
  can_grant: true,
};
const json = (value: unknown, status = 200): Response =>
  new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
const button = (root: ShadowRoot, text: string) =>
  Array.from(root.querySelectorAll('sl-button')).find(
    (el) => el.textContent?.trim() === text
  )!;
async function dialog(launch: AccessLaunch): Promise<ShadowRoot> {
  const el = await fixture<AccessRequestDialog>(
    html`<access-request-dialog .launch=${launch}></access-request-dialog>`
  );
  return el.shadowRoot!;
}
function reason(root: ShadowRoot): void {
  const field = root.querySelector('textarea')!;
  field.value = 'Needed for support';
  field.dispatchEvent(new Event('input'));
}
describe('access review', () => {
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache(scope),
    });
  });
  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
    history.replaceState({}, '', '/');
  });

  it('checks a lost agent request receipt with a read and never repeats the write', async () => {
    let writes = 0;
    const receipt = {
      agent_access: true,
      case_id: null,
      id: 'agent-request',
      state: 'pending',
    };
    sinon.stub(window, 'fetch').callsFake(async (_, init) => {
      if (init?.method === 'POST') {
        writes++;
        return json({ ...receipt, id: 'other' });
      }
      return json({
        tool: 'Preloop agent',
        revision: 'a'.repeat(64),
        request: writes ? receipt : null,
      });
    });
    const root = await dialog({ agent: true });
    await waitUntil(
      () =>
        !!root.querySelector('textarea') && root.host.matches(':focus-within')
    );
    reason(root);
    await waitUntil(() => !button(root, 'Review').disabled);
    button(root, 'Review').click();
    await waitUntil(() => !!button(root, 'Send request'));
    button(root, 'Send request').click();
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.textContent).not.to.contain('Waiting for an admin');
    button(root, 'Check fields again').click();
    await waitUntil(() => root.textContent!.includes('Waiting for an admin'));
    expect(writes).to.equal(1);
    expect(root.querySelector('a')).not.to.exist;
  });

  it('only confirms agent eligibility the server has already established', async () => {
    sinon.stub(window, 'fetch').callsFake(async () =>
      json({
        agent_access: true,
        name: 'Member',
        tool: 'Preloop agent',
        reason: 'Review work',
        can_grant: false,
        message: 'Check the role separately.',
      })
    );
    const root = await dialog({ request: 'agent-request' });
    await waitUntil(() => !!button(root, 'Confirm access'));
    expect(button(root, 'Confirm access').disabled).to.be.true;
    expect(root.querySelector('a,what-this-allows')).not.to.exist;
    button(root, 'Decline request').click();
    await waitUntil(() => !!root.querySelector('textarea'));
  });

  it('reads one activity page and one count, preserves the first call and drops it on account change', async () => {
    const calls: string[] = [];
    const first = {
      id: 'f',
      runtime_session_id: 'first',
      tool_name: 'First lookup',
      timestamp: new Date().toISOString(),
    };
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      calls.push(url);
      if (url.includes('count=true')) return json({ total: 54, matched: 54 });
      if (url.includes('activity'))
        return json({
          first,
          items: [{ ...first, id: 'recent', tool_name: 'Recent lookup' }],
          next_cursor: 'next',
        });
      return json({
        id: 'm',
        name: 'Member',
        active: true,
        self: true,
        can_manage: false,
        teams: [],
        roles: [],
        inherited: [],
        limits: [],
        servers: [],
      });
    });
    const page = await fixture(
      html`<person-access memberId="m"></person-access>`
    );
    const root = page.shadowRoot!;
    await waitUntil(() => root.querySelector('.first a'));
    expect(root.querySelector('.first a')?.getAttribute('href')).to.equal(
      '/console/sessions?sessionId=first'
    );
    expect(calls.filter((path) => path.includes('/activity'))).to.have.length(
      2
    );
    expect(root.querySelector('what-this-allows')).not.to.exist;
    expect(
      root
        .querySelector('console-route-skeleton')
        ?.shadowRoot?.querySelector('.primary')
    ).not.to.exist;
    setConsoleSession(null);
    await waitUntil(() => !root.querySelector('.first'));
    expect(root.textContent).not.to.include('First lookup');
  });

  it('reaches later subjects and discards a selection when changing pages', async () => {
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const cursor = new URL(String(input), location.origin).searchParams.get(
        'cursor'
      );
      const id = cursor === 'second' ? 'last' : 'first';
      return json({
        can_manage: true,
        items: [{ id: 'm:' + id, subject_id: id, name: id }],
        next_cursor: cursor ? null : 'second',
      });
    });
    const root = await dialog({});
    await waitUntil(() => button(root, 'More subjects'));
    const select = root.querySelectorAll('select')[1];
    select.value = 'first';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => !button(root, 'Next').disabled);
    button(root, 'More subjects').click();
    await waitUntil(() => root.querySelector('option[value=last]'));
    expect(button(root, 'Next').disabled).to.be.true;
    expect(root.querySelector('option[value=first]')).not.to.exist;
    button(root, 'Previous subjects').click();
    await waitUntil(() => root.querySelector('option[value=first]'));
  });

  it('requires a fresh shared preview and sends only the reviewed assignment', async () => {
    const submitted: unknown[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = String(input);
      if (path.endsWith('/tool-sets'))
        return json([
          { id: 'set', enabled: true, name: 'Lookup', members: [] },
        ]);
      if (path.endsWith('/access-bindings/preview'))
        return json({ ...result, revision: 'review' });
      if (path.endsWith('/access-bindings')) {
        submitted.push(JSON.parse(String(init?.body)));
        return json({ ...result, current: 'Lookup' });
      }
      if (path.endsWith('/samples')) return json({ samples: [] });
      return json({});
    });
    const root = await dialog({ subject: 'm', set: 'set' });
    await waitUntil(() => root.querySelector('option[value=set]'));
    button(root, 'Review').click();
    await waitUntil(() => root.querySelector('what-this-allows'));
    const preview = root.querySelector('what-this-allows')!;
    const change = (fresh: boolean): boolean =>
      preview.dispatchEvent(
        new CustomEvent('what-this-allows-state', { detail: { fresh } })
      );
    change(false);
    await waitUntil(() => button(root, 'Give access').disabled);
    expect(submitted).to.be.empty;
    change(true);
    await waitUntil(() => !button(root, 'Give access').disabled);
    button(root, 'Give access').click();
    await waitUntil(() => button(root, 'Done'));
    expect(submitted).to.deep.equal([
      {
        kind: 'users',
        subject_id: 'm',
        action: 'assign',
        tool_set_id: 'set',
        revision: 'review',
      },
    ]);
    expect(root.textContent).to.include('Member · Lookup');
  });

  it('numbers only the steps a person fills in and marks revoke as destructive', async () => {
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const path = String(input);
      if (path.endsWith('/tool-sets'))
        return json([
          { id: 'set', enabled: true, name: 'Lookup', members: [] },
        ]);
      if (path.endsWith('/access-bindings/preview'))
        return json({ ...result, proposed: 'No tools', revision: 'review' });
      if (path.endsWith('/samples')) return json({ samples: [] });
      return json({});
    });
    const root = await dialog({ subject: 'm', set: 'revoke' });
    const step = (): string =>
      root
        .querySelector('.title .meta')!
        .textContent!.replace(/\s+/g, ' ')
        .trim();
    await waitUntil(() => root.querySelector('option[value=revoke]'));
    expect(step()).to.equal('Step 1 of 2 · Tools');
    button(root, 'Review').click();
    await waitUntil(() => button(root, 'Revoke tool access'));
    expect(step()).to.equal('Step 2 of 2 · Review');
    expect(button(root, 'Revoke tool access').getAttribute('variant')).to.equal(
      'danger'
    );
  });

  it('resolves both refusal links and opens preselected assignments without writing', () => {
    expect(
      accessLaunch('?request=approval:original&subject_id=other')
    ).to.deep.equal({ ask: 'original' });
    expect(accessLaunch('?ask=original')).to.deep.equal({ ask: 'original' });
    expect(accessLaunch('?status=req')).to.deep.equal({ status: 'req' });
    expect(accessLaunch('?give=&set=selection')).to.include({
      set: 'selection',
      kind: 'users',
    });
    expect(accessLaunch('?give=id&kind=teams')).to.include({
      kind: 'teams',
      subject: 'id',
    });
  });

  it('keeps the self form open without directory rights, reviews then withdraws', async () => {
    history.replaceState(
      {},
      '',
      '/console/people/access?request=approval:original'
    );
    const writes: unknown[] = [];
    const reads: string[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = String(input);
      reads.push(path);
      if (path.includes('access-directory'))
        return json(
          path.includes('count=true')
            ? { matched: 0, total: 0 }
            : { can_manage: false, items: [], next_cursor: null }
        );
      if (path.includes('effective-access'))
        return json({ tool: 'read', case_id: 'original' });
      if (init?.method !== 'POST') return json({});
      writes.push(init?.body ? JSON.parse(String(init.body)) : path);
      return json(
        path.includes('/withdraw')
          ? { ...pending, state: 'withdrawn' }
          : pending
      );
    });
    const page = await fixture(html`<access-directory></access-directory>`);
    const getRoot = () =>
      page.shadowRoot!.querySelector('access-request-dialog')?.shadowRoot;
    await waitUntil(() => getRoot()?.querySelector('textarea'));
    const root = getRoot()!;
    expect(reads.some((url) => url.includes('case_id=original'))).to.be.true;
    expect(reads.some((url) => url.includes('count=true'))).to.be.true;
    expect(page.shadowRoot!.textContent).to.contain('cannot give access');
    expect(button(root, 'Review').disabled).to.be.true;
    reason(root);
    await waitUntil(() => !button(root, 'Review').disabled);
    button(root, 'Review').click();
    await waitUntil(() => button(root, 'Send request'));
    expect(writes).to.be.empty;
    button(root, 'Send request').click();
    await waitUntil(() => button(root, 'Withdraw'));
    expect(writes).to.deep.equal([
      { target: 'original', reason: 'Needed for support' },
    ]);
    button(root, 'Withdraw').click();
    await waitUntil(() => root.textContent?.includes('Request withdrawn'));
    expect(writes[1]).to.contain('/req/withdraw');
  });

  it('requires a new comparison after another reviewer changes the grant', async () => {
    const decisions: unknown[] = [];
    let revision = 0;
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if (String(input).endsWith('/preview'))
        return json({ ...result, revision: String(++revision) });
      decisions.push(JSON.parse(String(init?.body)));
      return revision === 1
        ? json({ detail: 'Changed' }, 409)
        : json({ ...pending, state: 'granted' });
    });
    const root = await dialog({ request: 'req' });
    await waitUntil(() => button(root, 'Decline request'));
    expect(decisions).to.be.empty;
    button(root, 'Give access').click();
    await waitUntil(() => button(root, 'Check fields again'));
    expect(button(root, 'Give access').disabled).to.be.true;
    expect(root.textContent).to.include('Access changed');
    button(root, 'Check fields again').click();
    await waitUntil(() => button(root, 'Decline request'));
    button(root, 'Give access').click();
    await waitUntil(() => root.textContent?.includes('Access given'));
    expect(decisions).to.deep.equal([
      { approved: true, revision: '1' },
      { approved: true, revision: '2' },
    ]);
  });

  it('refuses a remaining denial and requires a reason to decline', async () => {
    let decision: unknown;
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if (String(input).endsWith('/preview'))
        return json({
          ...result,
          can_grant: false,
          revision: 'current',
          message: 'Team limit still refuses this call.',
        });
      decision = JSON.parse(String(init?.body));
      return json({ ...pending, state: 'declined' });
    });
    const root = await dialog({ request: 'req' });
    await waitUntil(() => button(root, 'Decline request'));
    expect(button(root, 'Give access').disabled).to.be.true;
    button(root, 'Decline request').click();
    await waitUntil(() => root.querySelector('textarea'));
    expect(button(root, 'Decline request').disabled).to.be.true;
    reason(root);
    await waitUntil(() => !button(root, 'Decline request').disabled);
    button(root, 'Decline request').click();
    await waitUntil(() => root.textContent?.includes('Request declined'));
    expect(decision).to.deep.equal({
      approved: false,
      revision: 'current',
      reason: 'Needed for support',
    });
  });

  it('aborts on account change and discards even a late successful response', async () => {
    let resolve!: (response: Response) => void;
    sinon
      .stub(window, 'fetch')
      .returns(new Promise<Response>((done) => (resolve = done)));
    const root = await dialog({ request: 'req' });
    const closed = sinon.spy();
    root.host.addEventListener('access-close', closed);
    setConsoleSession(null);
    resolve(json({ ...result, name: 'Previous account', revision: 'old' }));
    await waitUntil(() => closed.called);
    expect(root.textContent).not.to.include('Previous account');
    expect(root.querySelector('sl-button[variant=primary]')).not.to.exist;
  });

  it('shows the remaining limits and checks the team revision before removal', async () => {
    const calls: string[] = [];
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      calls.push((init?.method || 'GET') + ' ' + String(input));
      if (init?.method === 'DELETE')
        return json({ detail: 'Team changed' }, 409);
      return json({
        name: 'Support',
        roles: [],
        revision: 'team-2',
        members: [
          {
            name: 'Member',
            id: 'm',
            roles: [],
            affected: true,
            remaining: ['Read only'],
          },
        ],
      });
    });
    const page = await fixture(
      html`<team-access-dialog teamId="t"></team-access-dialog>`
    );
    const root = page.shadowRoot!;
    await waitUntil(() => button(root, 'Remove'));
    button(root, 'Remove').click();
    await waitUntil(
      () =>
        button(root, 'Remove member') && !button(root, 'Remove member').disabled
    );
    expect(root.textContent).to.include('Read only');
    button(root, 'Remove member').click();
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(calls.at(-1)).to.include('/teams/t/members/m?revision=team-2');
    expect(button(root, 'Remove member').disabled).to.be.true;
  });
});
