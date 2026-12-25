import {
  elementUpdated,
  expect,
  fixture,
  html,
  waitUntil,
} from '@open-wc/testing';
import { CI_ACTIONS, type SharedBinding } from '../../../ci-administration-api';
import { ConsoleReadCache } from '../../../console-read-cache';
import {
  mockApi,
  signInForTest,
  type MockApi,
  type MockRoute,
  type RecordedCall,
} from '../../../test-helpers/capability-api';
import { memberToken } from '../../../test-helpers/member-token';
import './ci-directory';

const base = '/api/v1/ci-identities';
const path = base + '/shared-flows/review';
const checkout = (
  id: string,
  selected?: boolean
): SharedBinding['projects'][number] => ({
  project_id: id,
  name: id,
  repository_slug: 'example/' + id,
  identities: 2,
  trigger_selected: selected,
});
const scope: SharedBinding = {
  flow_id: 'review',
  name: 'Shared review',
  revision: 7,
  read_only: true,
  projects: [checkout('api', true), checkout('web', false)],
};

describe('Shared review repositories', () => {
  let api: MockApi, cache: ConsoleReadCache, root: ShadowRoot;
  let read: MockRoute, write: MockRoute, caps: MockRoute;
  const save = (): HTMLElement =>
    root.querySelector('sl-button[slot="footer"][variant="primary"]')!;
  const disabled = (): boolean => save().hasAttribute('disabled');
  const confirm = (): HTMLInputElement | null =>
    root.querySelector('.fields > label input[type="checkbox"]');
  const project = (id: string): HTMLInputElement =>
    [...root.querySelectorAll('fieldset label')]
      .find((el) => el.textContent?.includes(id))!
      .querySelector('input')!;
  const select = (id: string): void => {
    const field = root.querySelector('select')!;
    field.value = id;
    field.dispatchEvent(new Event('change'));
  };
  const writes = (): RecordedCall[] => api.callsTo(/shared-flows/, 'PUT');

  beforeEach(() => {
    signInForTest();
    cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      account: 'account',
      scope: 'account',
      accessRevision: '1',
    });
    read = { path, body: scope };
    write = { path, method: 'PUT', body: scope };
    caps = {
      path: base + '/capabilities',
      body: {
        available: true,
        can_view: true,
        can_manage: true,
        supported_actions: [...CI_ACTIONS],
      },
    };
    api = mockApi({
      routes: [
        caps,
        {
          path: base + '/directory',
          body: { items: [], nextCursor: null, matched: 0, total: 0 },
        },
        {
          path: '/api/v1/projects',
          body: ['api', 'web', 'docs'].map((id) => ({ id, name: id })),
        },
        {
          path: '/api/v1/flows/lookup',
          body: [
            { id: 'review', name: scope.name },
            { id: 'other', name: 'Other review' },
          ],
        },
        read,
        write,
        {
          path: /^\/api\/v1\/auth\/(refresh|mfa\/step-up)$/,
          method: 'POST',
          body: { access_token: memberToken(2), refresh_token: 'test-refresh' },
        },
        {
          path: base + '/shared-flows/other',
          body: { ...scope, flow_id: 'other', name: 'Other review' },
        },
      ],
    });
  });
  afterEach(() => {
    document.querySelector('step-up-dialog')?.remove();
    cache.dispose();
    api.restore();
    localStorage.clear();
  });

  async function open(): Promise<void> {
    const session = { enabled: true, permissions: null, cache };
    const el = await fixture(
      html`<ci-directory .session=${session}></ci-directory>`
    );
    root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[value="share"]'));
    root
      .querySelector('sl-menu')!
      .dispatchEvent(
        new CustomEvent('sl-select', { detail: { item: { value: 'share' } } })
      );
    await waitUntil(() => !!root.querySelector('option[value="review"]'));
    select('review');
    await waitUntil(
      () => !!root.querySelector('.fields :is(fieldset, [role="alert"])')
    );
  }

  async function accept(): Promise<void> {
    expect(confirm()).to.exist;
    confirm()!.click();
    await waitUntil(() => !disabled());
  }

  it('distinguishes paused checkout projects and confirms only the reviewed replacement', async () => {
    await open();
    expect(project('api').checked).to.equal(true);
    expect(project('web').checked).to.equal(false);
    expect(project('web').parentElement!.textContent).to.match(/paused/i);
    const text = root
      .querySelector('.fields')!
      .textContent!.replace(/\s+/g, ' ');
    expect(text).to.include('2 identities');
    expect(text).to.include('stops its bindings');
    expect(text).to.include('block bindings for every project');
    expect(text).to.match(/restart automatic reviews/i);
    expect(text).to.include('revision 7');
    expect(disabled()).to.equal(true);
    save().click();
    expect(writes()).to.be.empty;
    await accept();
    project('web').click();
    await waitUntil(disabled);
    expect(confirm()!.checked).to.equal(false);
    await accept();
    save().click();
    await waitUntil(() => !root.querySelector('sl-dialog'));
    expect(writes().map((call) => call.body)).to.deep.equal([
      { project_ids: ['api', 'web'] },
    ]);
    const request = api.stub
      .getCalls()
      .find((call) => call.args[1]?.method === 'PUT')!;
    expect(new Headers(request.args[1].headers).get('If-Match')).to.equal(
      '"7"'
    );
  });

  it('omits a paused checkout from a confirmed replacement unless selected', async () => {
    await open();
    await accept();
    save().click();
    await waitUntil(() => !root.querySelector('sl-dialog'));
    expect(writes().map((call) => call.body)).to.deep.equal([
      { project_ids: ['api'] },
    ]);
  });

  it('warns when the server omits trigger state and forgets consent on flow change', async () => {
    read.body = { ...scope, projects: [checkout('api')] };
    await open();
    expect(root.querySelector('fieldset')!.textContent).to.match(/unknown/i);
    expect(root.textContent!.replace(/\s+/g, ' ')).to.include(
      'unknown triggers can restart automatic reviews'
    );
    expect(disabled()).to.equal(true);
    expect(project('api').checked).to.equal(false);
    project('api').click();
    await elementUpdated(root.host);
    expect(disabled()).to.equal(true);
    await accept();
    select('other');
    await waitUntil(() => !!root.textContent?.includes('example/web'));
    expect(confirm()!.checked).to.equal(false);
    expect(disabled()).to.equal(true);
    expect(writes()).to.be.empty;
  });

  it('shows checkout projects missing from choices and rechecks the revision before saving', async () => {
    read.body = {
      ...scope,
      projects: [...scope.projects, checkout('archive', false)],
    };
    await open();
    expect(root.querySelector('fieldset')!.textContent).to.include(
      'example/archive'
    );
    await accept();
    read.body = { ...scope, revision: 8 };
    save().click();
    await waitUntil(() => root.textContent!.includes('revision 8'));
    expect(writes()).to.be.empty;
    expect(confirm()!.checked).to.equal(false);
    expect(disabled()).to.equal(true);
  });

  it('invalidates consent when binding counts change at the same revision', async () => {
    await open();
    await accept();
    read.body = {
      ...scope,
      projects: [
        checkout('api', true),
        { ...checkout('web', false), identities: 3 },
      ],
    };
    save().click();
    await waitUntil(() => root.textContent!.includes('3 identities'));
    expect(confirm()!.checked).to.equal(false);
    expect(writes()).to.be.empty;
  });

  it('discards confirmation after a write conflict without showing backend details', async () => {
    write.status = 412;
    write.body = { detail: 'private-response' };
    await open();
    await accept();
    save().click();
    await waitUntil(() => root.textContent!.includes('Select the flow again'));
    expect(root.textContent).not.to.include('private-response');
    expect(disabled()).to.equal(true);
    expect(writes()).to.have.length(1);
  });

  for (const challenge of ['401', 'step-up']) {
    it(`requires a new review and Save after ${challenge} without replaying the PUT`, async () => {
      signInForTest(memberToken(1));
      write.status = 401;
      write.body =
        challenge === 'step-up'
          ? { detail: { code: 'step_up_required', methods: ['totp'] } }
          : { detail: 'Expired' };
      await open();
      await accept();
      save().click();
      if (challenge === 'step-up') {
        const form = (): HTMLFormElement | null | undefined =>
          document
            .querySelector('step-up-dialog')
            ?.shadowRoot?.querySelector('form');
        await waitUntil(() => !!form());
        form()!.dispatchEvent(new Event('submit', { cancelable: true }));
      }
      await waitUntil(() =>
        root.textContent!.includes('Select the flow again')
      );
      expect(writes()).to.have.length(1);
      expect(disabled()).to.equal(true);
      if (challenge === 'step-up')
        expect(localStorage.getItem('accessToken')).to.equal(memberToken(2));
      else expect(api.callsTo('/api/v1/auth/refresh')).to.be.empty;

      write.status = 200;
      write.body = scope;
      select('review');
      await waitUntil(() => !!confirm());
      expect(confirm()!.checked).to.equal(false);
      await accept();
      expect(writes()).to.have.length(1);
      save().click();
      await waitUntil(() => !root.querySelector('sl-dialog'));
      expect(api.callsTo(path).map((call) => call.method)).to.deep.equal([
        'GET',
        'GET',
        'PUT',
        'GET',
        'GET',
        'PUT',
      ]);
    });
  }

  it('drops a pending replacement when the dialog closes during the final read', async () => {
    await open();
    await accept();
    read.body = () => {
      root.querySelector<HTMLElement>('sl-button[slot="footer"]')!.click();
      return scope;
    };
    save().click();
    await waitUntil(() => !root.querySelector('sl-dialog'));
    expect(writes()).to.be.empty;
  });

  it('saves matching lists without extra confirmation and refuses empty selections', async () => {
    read.body = { ...scope, projects: [checkout('api', true)] };
    await open();
    expect(confirm()).to.equal(null);
    expect(disabled()).to.equal(false);
    project('api').click();
    await waitUntil(disabled);
    project('docs').click();
    await waitUntil(() => !disabled());
    save().click();
    await waitUntil(() => !root.querySelector('sl-dialog'));
    expect(writes().map((call) => call.body)).to.deep.equal([
      { project_ids: ['docs'] },
    ]);
  });

  it('rechecks management permission after confirmation', async () => {
    await open();
    await accept();
    caps.body = { ...(caps.body as object), can_manage: false };
    save().click();
    await waitUntil(() => root.textContent!.includes('View only'));
    expect(root.querySelector('sl-dialog')).to.equal(null);
    expect(writes()).to.be.empty;
  });

  it('refuses a flow that is not read-only', async () => {
    read.body = { ...scope, read_only: false };
    await open();
    expect(root.textContent).to.include('Choose a read-only review flow');
    expect(disabled()).to.equal(true);
    expect(writes()).to.be.empty;
  });
});
