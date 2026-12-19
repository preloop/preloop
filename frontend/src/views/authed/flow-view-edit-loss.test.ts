import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  getUserProfile,
  invalidateUserProfileCache,
  onUserProfileRead,
} from '../../api';
import type { PreloopFlowForm } from '../../components/preloop-flow-form';
import { ConsoleReadCache, sameScope } from '../../console-read-cache';
import {
  currentConsoleSession,
  setConsoleSession,
} from '../../console-session';
import {
  getConsolePreferences,
  isNewConsole,
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
} from '../../utils/console-preferences';
import './flow-view';
import type { FlowView } from './flow-view';

const flow = {
  id: 'flow-1',
  account_id: 'account',
  name: 'Saved definition',
  revision: 7,
  agent_type: 'codex',
  trigger_event_source: 'webhook',
  trigger_event_types: ['webhook'],
  execution_stats: null,
};
const editor = ['view_flows', 'edit_flows'];
const reader = ['view_flows'];

describe('Flow edit access changes', () => {
  let view: FlowView;
  let stop: () => void;
  let permissions: string[];
  let definition: () => Response | Promise<Response>;
  let reads: number;
  let writes: number;
  let scope: string;
  const form = () =>
    view.shadowRoot!.querySelector<PreloopFlowForm>('preloop-flow-form');
  const link = () =>
    view.shadowRoot!.querySelector<HTMLAnchorElement>('[role=alert] a');
  const name = () =>
    form()?.shadowRoot?.querySelector<HTMLInputElement>('[data-field=name]');

  function holdDefinition(): (reply: Response) => void {
    let finish!: (reply: Response) => void;
    const pending = new Promise<Response>((resolve) => (finish = resolve));
    definition = () => pending;
    return finish;
  }

  afterEach(() => {
    stop?.();
    view?.remove();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    invalidateUserProfileCache();
    sinon.restore();
    localStorage.removeItem('accessToken');
    history.replaceState(null, '', '/');
  });

  async function mount(preference: boolean | null | 'failed'): Promise<void> {
    resetConsolePreferencesForTest();
    localStorage.setItem('accessToken', 'test-only');
    invalidateUserProfileCache();
    permissions = editor;
    reads = writes = 0;
    definition = () => Response.json(flow);
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if ((init?.method ?? 'GET') !== 'GET' || init?.body) {
        writes++;
        throw new Error('Unexpected write');
      }
      switch (new URL(String(input), location.origin).pathname) {
        case '/api/v1/console/me':
          return preference === 'failed'
            ? Response.json({}, { status: 503 })
            : Response.json({
                scope: 'test',
                revision: '1',
                new_console: preference,
              });
        case '/api/v1/auth/users/me':
          return Response.json({
            id: 'member',
            account_id: flow.account_id,
            permissions,
          });
        case '/api/v1/flows/flow-1':
          reads++;
          return definition();
        default:
          return Response.json([]);
      }
    });
    await setConsoleFramesAvailable(true);
    expect(isNewConsole()).equal(preference === true);
    scope = getConsolePreferences().scope;
    // The shell publishes the accepted reader before the leaf observes it.
    stop = onUserProfileRead((profile) => {
      if (!scope) return;
      const next = {
        person: profile.id,
        effectivePerson: profile.id,
        account: profile.account_id,
        scope,
        accessRevision: [...profile.permissions!].sort().join(','),
      };
      const previous = currentConsoleSession()?.cache;
      const cache =
        previous && sameScope(previous.scope, next)
          ? previous
          : new ConsoleReadCache(next);
      setConsoleSession({
        enabled: isNewConsole(),
        permissions: profile.permissions!,
        cache,
      });
    });
    await getUserProfile();
    history.replaceState(null, '', '/console/flows/flow-1?edit=true');
    view = document.createElement('flow-view') as FlowView;
    view.onBeforeEnter({
      params: { flowId: flow.id },
      search: location.search,
    });
    await fixture(html`${view}`);
    await waitUntil(() => !!name());
    name()!.focus();
    name()!.value = 'Unsent name';
    name()!.dispatchEvent(new CustomEvent('sl-input'));
    expect(form()!.isDirty).true;
    expect(view.matches(':focus-within')).true;
  }

  async function renew(grants: string[], revised = false): Promise<void> {
    let finish: ((cache: ConsoleReadCache | undefined) => void) | undefined;
    if (revised) {
      const cache = currentConsoleSession()!.cache;
      cache.permissionCheck = new Promise((resolve) => (finish = resolve));
      setConsoleSession(null);
      await view.updateComplete;
      expect(view.inert).true;
      expect(link()).null;
    }
    permissions = grants;
    invalidateUserProfileCache();
    await getUserProfile();
    finish?.(currentConsoleSession()?.cache);
    await nextFrame();
  }

  for (const preference of [true, false, null, 'failed'] as const) {
    for (const revised of preference === 'failed' ? [false] : [false, true]) {
      it(`returns focus to the confirmed detail with preference ${preference} and ${revised ? 'revised' : 'stable'} navigation`, async () => {
        await mount(preference);
        const original = form()!;
        const finish = holdDefinition();
        await renew(reader, revised);
        expect(original.isConnected).false;
        expect(form()).null;
        expect(link()).null;
        expect(view.shadowRoot!.textContent).not.to.contain('Unsent name');
        expect(reads).equal(2);
        finish(Response.json(flow));
        await waitUntil(() => !!link());
        expect(view.shadowRoot!.textContent).to.contain(
          'This flow cannot be edited.'
        );
        expect(link()!.textContent).equal('Open flow');
        expect(link()!.getAttribute('href')).equal('/console/flows/flow-1');
        expect(view.shadowRoot!.activeElement).equal(link());
        expect(form()).null;
        expect(writes).equal(0);
      });
    }
  }

  for (const [problem, reply] of [
    ['a different account', { ...flow, account_id: 'elsewhere' }],
    ['a different flow', { ...flow, id: 'flow-2' }],
    ['a missing account', { ...flow, account_id: undefined }],
    ['access denial', 403],
    ['a failing service', 503],
  ] as const) {
    it(`withholds the link for ${problem}`, async () => {
      await mount(true);
      definition = () =>
        typeof reply === 'number'
          ? Response.json({}, { status: reply })
          : Response.json(reply);
      await renew(reader);
      await waitUntil(
        () => !!view.shadowRoot!.querySelector('[data-flow-load-error]')
      );
      expect(reads).equal(2);
      expect(view.shadowRoot!.textContent).to.contain(
        reply === 503
          ? 'Could not read the flow.'
          : 'This flow is outside your access.'
      );
      expect(form()).null;
      expect(link()).null;
    });
  }

  it('does not follow a replacement scope when edit is withdrawn', async () => {
    await mount(false);
    scope = 'another';
    await renew(reader);
    expect(reads).equal(1);
    expect(form()).null;
    expect(link()).null;
  });

  for (const change of ['withdrawal', 'pending profile']) {
    it(`ignores a delayed definition after ${change}`, async () => {
      await mount('failed');
      const finish = holdDefinition();
      await renew(reader);
      expect(reads).equal(2);
      if (change === 'withdrawal') await renew([]);
      else invalidateUserProfileCache();
      finish(Response.json(flow));
      await nextFrame();
      expect(view.shadowRoot!.textContent).to.contain('outside your access');
      expect(link()).null;
      expect(form()).null;
      expect(reads).equal(2);
    });
  }

  it('ignores an obsolete refusal after a fresh Classic regrant', async () => {
    await mount('failed');
    const finish = holdDefinition();
    await renew(reader);
    expect(form()).null;
    expect(reads).equal(2);
    definition = () => Response.json({ ...flow, revision: 8 });
    await renew(editor);
    await waitUntil(() => !!name());
    finish(Response.json({}, { status: 403 }));
    await nextFrame();
    expect(form()!.flow.revision).equal(8);
    expect(name()!.value).equal(flow.name);
    expect(form()!.isDirty).false;
    expect(link()).null;
  });

  it('preserves an authorized draft, respects outside focus and starts clean on regrant', async () => {
    await mount(true);
    const original = form()!;
    await renew([...editor, 'view_cost'], true);
    expect(form()).equal(original);
    expect(name()!.value).equal('Unsent name');
    const outside = await fixture<HTMLButtonElement>(
      html`<button>Menu</button>`
    );
    outside.focus();
    await renew(reader);
    await waitUntil(() => !!link());
    expect(document.activeElement).equal(outside);
    definition = () => Response.json({ ...flow, revision: 8 });
    await renew(editor);
    await waitUntil(() => !!name());
    expect(form()).not.equal(original);
    expect(form()!.flow.revision).equal(8);
    expect(name()!.value).equal(flow.name);
    expect(form()!.isDirty).false;
    expect(writes).equal(0);
  });
});
