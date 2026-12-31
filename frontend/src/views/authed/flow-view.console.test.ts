import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../../test-helpers/live-gap';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { FlowView } from './flow-view';
import {
  ApiError,
  currentUserProfile,
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
  onUserProfileRead,
} from '../../api';
import { Router } from '../../router';
import { PreloopFlowForm } from '../../components/preloop-flow-form';
import { FlowEditPreviewError } from '../../flow-edit-api';
import { readableError } from '../../utils/read-error';
import {
  isNewConsole,
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { setConsoleSession } from '../../console-session';
import { ConsoleReadCache } from '../../console-read-cache';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { reachMenu } from '../../test-helpers/reach-menu';

/** Synthetic data only. */
const FLOW = {
  id: 'flow-1',
  name: 'Review every pull request',
  agent_type: 'codex',
  is_enabled: true,
  revision: 4,
  trigger_event_source: 'webhook',
  trigger_event_types: ['webhook'],
  ai_model_id: 'model-1',
  ai_model_name: 'Synthetic reviewer',
  prompt_template: 'Review the change.',
  allowed_mcp_servers: ['preloop-mcp'],
  allowed_mcp_tools: [{ name: 'get_pull_request' }, { name: 'add_comment' }],
  git_clone_config: { review_publication: { required: true } },
  execution_stats: {
    total_execs: 2,
    estimated_cost: 0.08,
    runs: 2,
    failed: 1,
    first_execution_id: 'run-1',
  },
};

const RUNS = [
  {
    id: 'run-2',
    estimated_cost: 0.08,
    cost_is_partial: true,
    flow_id: 'flow-1',
    status: 'SUCCEEDED',
    start_time: new Date(Date.now() - 60_000).toISOString(),
  },
  {
    id: 'run-1',
    flow_id: 'flow-1',
    status: 'FAILED',
    start_time: new Date(Date.now() - 3_600_000).toISOString(),
  },
];

interface Api {
  trackers?: unknown[] | 'denied';
  preference?: false | null | 'failed';
  flow?: Record<string, unknown> | (() => Response | Promise<Response>);
  cost?: (url: URL) => Response | Promise<Response>;
  refuse?: 'page' | 'count';
  runs?: (url: URL) => { rows: unknown[]; total: number | null };
  permissions?: string[];
  personId?: string;
  profileReady?: Promise<void>;
  preview?: (init: RequestInit) => Response | Promise<Response>;
  create?: (init: RequestInit) => Response;
  saveScope?: () => Promise<Response>;
  save?: (init: RequestInit) => Response | Promise<Response>;
}

function json(
  data: unknown,
  status = 200,
  headers: Record<string, string> = {}
) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });
}

function stubApi(api: Api = {}) {
  return sinon
    .stub(window, 'fetch')
    .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), window.location.origin);
      const path = url.pathname;
      if (init?.method === 'POST' && /\/(trigger|retire)$/.test(path))
        return json({}, 409);
      if (path.endsWith('/console/me'))
        return api.preference === 'failed'
          ? json({}, 503)
          : json({
              scope: 'test',
              revision: 'one',
              new_console: api.preference,
            });
      if (path === '/api/v1/features')
        return json({ edition: 'cloud', features: {} });
      if (path.endsWith('/trackers'))
        return api.trackers === 'denied'
          ? json({}, 403)
          : json(api.trackers ?? []);
      if (path.endsWith('/auth/users/me')) {
        if (api.profileReady) await api.profileReady;
        return json({
          id: 'p',
          account_id: 'a',
          person_id: api.personId,
          permissions: api.permissions ?? [
            'view_flows',
            'edit_flows',
            'view_cost',
          ],
        });
      }
      if (path === '/api/v1/flows/executions') {
        if (api.refuse && url.searchParams.get('part') === api.refuse)
          return json({}, 403);
        const page = api.runs?.(url) ?? { rows: RUNS, total: RUNS.length };
        return json(
          page.rows,
          200,
          page.total === null ? {} : { 'X-Total-Count': String(page.total) }
        );
      }
      if (path.endsWith('/review-grant') && api.saveScope)
        return init?.method === 'PUT'
          ? api.saveScope()
          : json({ mode: 'project', flow_ids: [] });
      if (path === '/api/v1/flows/flow-1/edit-preview')
        return api.preview!(init!);
      if (path === '/api/v1/flows' && init?.method === 'POST')
        return api.create!(init);
      if (path === '/api/v1/flows/flow-1' && init?.method === 'PUT')
        return api.save!(init);
      if (path === '/api/v1/flows/flow-2')
        return json({
          ...FLOW,
          id: 'flow-2',
          name: 'Another flow',
          account_id: 'a',
        });
      if (path === '/api/v1/flows/flow-1') {
        const flow = api.flow ?? FLOW;
        return typeof flow === 'function' ? flow() : json(flow);
      }
      if (path.endsWith('/review-cost') && api.cost) return api.cost(url);
      if (path.endsWith('/review-cost'))
        return json({
          days: 30,
          cost: 0.08,
          attempts: 2,
          posted: 2,
          unpriced_requests: 0,
          complete: true,
          per_review: 0.04,
          first_posted: null,
          latest_posted: null,
        });
      return json([]);
    });
}

async function mount(search = '', create = false): Promise<FlowView> {
  const path = create ? 'new' : 'flow-1';
  window.history.replaceState(null, '', `/console/flows/${path}${search}`);
  const el = document.createElement('flow-view') as FlowView;
  el.onBeforeEnter({ params: create ? {} : { flowId: path }, search });
  return fixture<FlowView>(html`${el}`);
}

const q = (el: Element, selector: string) =>
  el.shadowRoot!.querySelector(selector) as HTMLElement | null;
const text = (node: Element | null) =>
  (node?.textContent ?? '').replace(/\s+/g, ' ').trim();

describe('Flow detail write ownership', () => {
  const definition = { ...FLOW, account_id: 'a', execution_stats: null };
  let api: Api;
  let fetch: sinon.SinonStub;
  let finish: (reply: Response) => void;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'inert');
    invalidateUserProfileCache();
    api = { flow: definition, permissions: ['view_flows', 'edit_flows'] };
    fetch = stubApi(api);
  });

  afterEach(() => {
    fetch.restore();
    setNewConsoleForTest(false);
    localStorage.clear();
    history.replaceState(null, '', '/');
  });

  const pending = () => new Promise<Response>((resolve) => (finish = resolve));
  const writes = () =>
    fetch.getCalls().filter(({ args }) => args[1]?.method === 'PUT');
  const pause = (view: FlowView) =>
    view['permittedFlowActions']().find((action) => action.id === 'pause');

  async function refreshEditor(editable: boolean): Promise<void> {
    api.permissions = editable ? ['view_flows', 'edit_flows'] : ['view_flows'];
    invalidateUserProfileCache();
    await getUserProfile();
    await nextFrame();
  }

  const posting = {
    ...definition,
    git_clone_config: {
      publication_mode: 'read_only',
      platform_review: { enabled: true },
    },
  };

  async function changePosting(): Promise<{
    view: FlowView;
    card: HTMLElement;
    group: HTMLInputElement;
  }> {
    const view = await mount('?tab=setup');
    await waitUntil(() => q(view, 'flow-platform-review-card'));
    const card = q(view, 'flow-platform-review-card')!;
    const group = q(card, '[data-field=mode]') as HTMLInputElement;
    group.value = 'off';
    group.dispatchEvent(new Event('sl-change'));
    await nextFrame();
    q(card, '[data-action=save]')!.click();
    await waitUntil(() => writes().length === 1);
    return { view, card, group };
  }

  it('keeps a posting edit made while the previous change is pending', async () => {
    api.flow = posting;
    api.save = pending;
    const { view, card, group } = await changePosting();
    group.value = 'manual';
    group.dispatchEvent(new Event('sl-change'));
    finish(
      json({
        ...posting,
        revision: 5,
        git_clone_config: {
          ...posting.git_clone_config,
          platform_review: { enabled: false },
        },
      })
    );
    await waitUntil(() => view['flow'].revision === 5);
    expect(q(card, '[data-saved]')).to.be.null;
    expect((q(card, '[data-field=mode]') as HTMLInputElement).value).to.equal(
      'manual'
    );
  });

  it('drops a conflict reload after the posting card changes flow', async () => {
    let reads = 0;
    api.flow = () => (++reads === 1 ? json(posting) : pending());
    api.save = () => json({}, 412);
    const { view, card } = await changePosting();
    await waitUntil(() => reads === 2);
    view.onBeforeEnter({ params: { flowId: 'flow-2' } });
    await waitUntil(() => view['flow'].id === 'flow-2');
    finish(json({ ...posting, revision: 6 }));
    await nextFrame();
    expect(view['flow'].id).to.equal('flow-2');
    expect(q(card, '[data-error]')).to.be.null;
  });

  for (const frame of ['Classic', 'New']) {
    it(`conditions Pause on the displayed revision in ${frame}`, async () => {
      setNewConsoleForTest(frame === 'New');
      api.save = () => json({}, 412);
      const view = await mount();
      await waitUntil(() => !!q(view, 'resource-actions'));
      await view.toggleFlowEnabled();
      expect(writes()).to.have.length(1);
      expect(new Headers(writes()[0].args[1].headers).get('If-Match')).to.equal(
        '"4"'
      );
      expect(view['flow'].is_enabled).true;
      expect(view['flow'].revision).to.equal(4);
    });

    it(`requires a fresh Pause after an edit regrant in ${frame}`, async () => {
      if (frame === 'Classic') {
        resetConsolePreferencesForTest();
        api.preference = 'failed';
        await setConsoleFramesAvailable(true);
        expect(isNewConsole()).false;
      } else setNewConsoleForTest(true);
      api.save = () => json({}, 409);
      const view = await mount();
      await waitUntil(() => !!pause(view));
      const held = pause(view)!;
      await refreshEditor(false);
      held.onClick!();
      await refreshEditor(true);
      held.onClick!();
      await nextFrame();
      expect(writes()).to.have.length(0);
      pause(view)!.onClick!();
      await nextFrame();
      expect(writes()).to.have.length(1);
    });

    it(`allows an editor to resume work after reconnect in ${frame}`, async () => {
      setNewConsoleForTest(frame === 'New');
      api.save = () => json({}, 409);
      const view = await mount();
      await waitUntil(() => !!pause(view));
      const held = pause(view)!;
      const host = view.parentElement!;
      view.remove();
      host.append(view);
      await waitUntil(() => view['flowReady'] && view['permissionsKnown']);
      await nextFrame();
      held.onClick!();
      await nextFrame();
      expect(writes()).to.have.length(0);
      pause(view)!.onClick!();
      await nextFrame();
      expect(writes()).to.have.length(1);
    });

    it(`rejects an old posting receipt and button after regrant in ${frame}`, async () => {
      setNewConsoleForTest(frame === 'New');
      api.flow = posting;
      api.save = pending;
      const { view, card } = await changePosting();
      const held = q(card, '[data-action=save]')!;
      await refreshEditor(false);
      await refreshEditor(true);
      finish(json({ ...posting, revision: 5 }));
      await nextFrame();
      expect(view['flow'].revision).to.equal(4);
      api.save = () => json({}, 409);
      held.click();
      await nextFrame();
      expect(writes()).to.have.length(1);
      const current = q(view, 'flow-platform-review-card')!;
      expect(
        (q(current, '[data-field=mode]') as HTMLInputElement).value
      ).to.equal('off');
      q(current, '[data-action=save]')!.click();
      await nextFrame();
      expect(writes()).to.have.length(2);
    });

    it(`does not retarget a held Pause or its reply in ${frame}`, async () => {
      setNewConsoleForTest(frame === 'New');
      api.save = pending;
      const view = await mount();
      await waitUntil(() => q(view, 'resource-actions'));
      const held = pause(view)!;
      held.onClick!();
      await waitUntil(() => writes().length === 1);
      view.onBeforeEnter({ params: { flowId: 'flow-2' } });
      await waitUntil(() => view['flow'].id === 'flow-2');
      finish(json({ ...definition, is_enabled: false, revision: 5 }));
      await nextFrame();
      expect(view['flow'].id).to.equal('flow-2');
      held.onClick!();
      await nextFrame();
      expect(writes()).to.have.length(1);
    });

    it(`rechecks Restore on edit withdrawal in ${frame}`, async () => {
      setNewConsoleForTest(frame === 'New');
      api.flow = {
        ...definition,
        is_enabled: false,
        retired_at: '2026-01-01T00:00:00Z',
      };
      const view = await mount();
      await waitUntil(() => q(view, 'resource-actions'));
      const restore = view['permittedFlowActions']().find(
        (a) => a.id === 'restore'
      )!;
      api.permissions = ['view_flows'];
      invalidateUserProfileCache();
      await getUserProfile();
      restore.onClick!();
      await nextFrame();
      expect(
        fetch
          .getCalls()
          .some(({ args }) => String(args[0]).endsWith('/restore'))
      ).to.be.false;
    });

    it(`ignores the posting receipt after edit loss in ${frame}`, async () => {
      setNewConsoleForTest(frame === 'New');
      api.flow = posting;
      api.save = pending;
      const { view, card } = await changePosting();
      api.permissions = ['view_flows'];
      invalidateUserProfileCache();
      await getUserProfile();
      finish(json({ ...definition, revision: 5 }));
      await nextFrame();
      expect(q(card, '[data-saved]')).to.be.null;
      expect(view['flow'].revision).to.equal(4);
    });

    it(`retires a detached review scope and its Save control in ${frame}`, async () => {
      setNewConsoleForTest(frame === 'New');
      api.saveScope = pending;
      const view = await mount('?tab=access');
      const selector = '.flow-governance-disclosure';
      await waitUntil(() => q(view, selector));
      (q(view, selector) as HTMLDetailsElement).open = true;
      const scope = () => q(view, 'flow-review-grant');
      await waitUntil(() => scope() && q(scope()!, 'fieldset:not([disabled])'));
      const grant = scope()!;
      const button = q(grant, 'sl-button')!;
      button.click();
      await waitUntil(() => writes().length === 1);
      view.remove();
      finish(json({}));
      await nextFrame();
      expect(text(q(grant, '[role=status]'))).to.equal('');
      button.click();
      await nextFrame();
      expect(writes()).to.have.length(1);
    });
  }
});

describe('Flow detail action lifetime', () => {
  let fetch: sinon.SinonStub;
  const grants = ['view_flows', 'execute_flows', 'delete_flows', 'edit_flows'];
  const api: Api = {
    flow: {
      ...FLOW,
      account_id: 'a',
      prompt_template: 'Check {{trigger_event.label}}',
    },
  };
  const question = () =>
    document
      .querySelector('confirm-dialog')
      ?.shadowRoot?.querySelector('sl-dialog[open]');

  beforeEach(() => {
    localStorage.setItem('accessToken', 'inert');
    invalidateUserProfileCache();
    api.permissions = [...grants, 'view_cost'];
    fetch = stubApi(api);
  });

  afterEach(() => {
    resetConfirmDialogForTests();
    setConsoleSession(null);
    setNewConsoleForTest(false);
    localStorage.clear();
    fetch.restore();
    window.history.replaceState(null, '', '/');
  });

  async function open(id: string, modern = false): Promise<FlowView> {
    setNewConsoleForTest(modern);
    const el = await mount();
    const button = () =>
      q(el, 'resource-actions')?.shadowRoot?.querySelector<HTMLElement>(
        `[data-action="${id}"]`
      );
    await waitUntil(async () => {
      await reachMenu(q(el, 'resource-actions'));
      return !!button();
    });
    button()!.click();
    await waitUntil(() =>
      id === 'run-now' ? !!q(el, 'sl-dialog[open] sl-input') : !!question()
    );
    return el;
  }

  async function renew(permissions: string[]): Promise<void> {
    api.permissions = permissions;
    invalidateApiCaches('refresh');
    await getUserProfile();
    await nextFrame();
  }

  it('dismisses Delete on disconnect and Retire on a new Flow', async () => {
    const first = await open('delete');
    first.remove();
    await nextFrame();
    expect(!!question()).to.be.false;
    const second = await open('retire', true);
    second.onBeforeEnter({ params: { flowId: 'flow-2' } });
    await nextFrame();
    expect(!!question()).to.be.false;
  });

  it('closes Delete on grant loss with a Classic preference scope', async () => {
    const publish = (permissions: string[]) =>
      setConsoleSession({
        enabled: false,
        permissions,
        cache: new ConsoleReadCache({
          person: 'p',
          effectivePerson: 'p',
          account: 'a',
          scope: 'test',
          accessRevision: permissions.join(','),
        }),
      });
    await getUserProfile();
    publish(api.permissions!);
    const stop = onUserProfileRead((profile) => publish(profile.permissions!));
    try {
      const el = await open('delete');
      await renew(grants);
      expect(!!question()).to.be.true;
      await renew(grants.filter((p) => p !== 'delete_flows'));
      expect(!!question()).to.be.false;
      const menu = q(el, 'resource-actions')!;
      await reachMenu(menu);
      expect(q(menu, '[data-action=delete]')).to.equal(null);
      expect(q(menu, '[data-action=run-now]')).to.exist;
    } finally {
      stop();
    }
  });

  it('withdraws Retire on edit loss while leaving Delete available', async () => {
    const el = await open('retire', true);
    await renew(grants.filter((p) => p !== 'edit_flows'));
    expect(!!question()).to.be.false;
    await reachMenu(q(el, 'resource-actions'));
    expect(q(q(el, 'resource-actions')!, '[data-action=delete]')).to.exist;
  });

  it('keeps trigger values on Cost loss and clears them on execute loss', async () => {
    const el = await open('run-now');
    const field = q(el, 'sl-dialog[open] sl-input')!;
    Object.assign(field, { value: 'sample' });
    field.dispatchEvent(new Event('sl-input'));
    await renew(grants);
    expect(q(el, 'sl-dialog[open] sl-input') === field).to.be.true;
    expect(field).to.have.property('value', 'sample');
    await renew(grants.filter((p) => p !== 'execute_flows'));
    expect(q(el, 'sl-dialog[open]')).to.equal(null);
    expect(q(el, 'sl-dialog sl-input')).to.equal(null);
  });

  describe('Run input during a navigation recheck', () => {
    const definition = api.flow as Record<string, unknown>;
    const input = (el: FlowView) => q(el, 'sl-dialog[open] sl-input');
    let cache: ConsoleReadCache;
    let scope: string;
    let stop: () => void;

    beforeEach(async () => {
      scope = 'test';
      stop = onUserProfileRead(({ permissions }) => {
        cache = new ConsoleReadCache({
          person: 'p',
          effectivePerson: 'p',
          account: 'a',
          scope,
          accessRevision: permissions!.join(','),
        });
        setConsoleSession({ enabled: true, permissions: permissions!, cache });
      });
      await getUserProfile();
    });

    afterEach(() => {
      stop();
      api.flow = definition;
      invalidateUserProfileCache();
      expect(
        fetch.args.every(
          ([, options]) => !options?.method || options.method === 'GET'
        )
      ).true;
    });

    async function typeValue(): Promise<FlowView> {
      const el = await open('run-now', true);
      const field = input(el)!;
      Object.assign(field, { value: 'sample' });
      field.dispatchEvent(new Event('sl-input'));
      return el;
    }

    function withdraw(): () => void {
      let finish!: (next: ConsoleReadCache) => void;
      cache.permissionCheck = new Promise((resolve) => (finish = resolve));
      setConsoleSession(null);
      invalidateUserProfileCache();
      return () => finish(cache);
    }

    it('waits for both the accepted reader and fresh definition, retiring old controls', async () => {
      const el = await typeValue();
      const submit = q(el, 'sl-dialog[open] sl-button[variant=primary]')!;
      let release!: (response: Response) => void;
      api.flow = () => new Promise<Response>((resolve) => (release = resolve));
      const finish = withdraw();
      submit.click();
      await el.updateComplete;
      expect(input(el)).null;
      await renew(grants);
      finish();
      await waitUntil(() => !!release);
      expect(input(el)).null;
      release(json(definition));
      await waitUntil(() => !!input(el));
      expect(submit.isConnected).false;
      expect(input(el)).to.have.property('value', 'sample');
      submit.click();
      await nextFrame();
      expect(input(el)).to.have.property('value', 'sample');
    });

    it('keeps only the values through a Cost refresh followed by the revision', async () => {
      const el = await typeValue();
      const submit = q(el, 'sl-dialog[open] sl-button[variant=primary]')!;
      await renew(grants);
      await waitUntil(() => !!input(el));
      expect(input(el)).to.have.property('value', 'sample');
      const refreshed = q(el, 'sl-dialog[open] sl-button[variant=primary]')!;
      const finish = withdraw();
      await renew(grants);
      finish();
      await waitUntil(() => !!input(el));
      refreshed.click();
      expect(input(el)).to.have.property('value', 'sample');
      submit.click();
      await nextFrame();
      expect(input(el)).to.have.property('value', 'sample');
      q(el, 'sl-dialog[open] sl-button[variant=default]')!.click();
      await nextFrame();
      expect(input(el)).null;
    });

    for (const change of [
      'login',
      'scope',
      'revision',
      'execute',
      'other grant',
      'unchanged grants',
    ]) {
      it(`discards the value after a recheck with ${change}`, async () => {
        const el = await typeValue();
        const finish = withdraw();
        if (change === 'login')
          localStorage.setItem('accessToken', 'other-reader');
        if (change === 'scope') scope = 'elsewhere';
        if (change === 'revision') api.flow = { ...definition, revision: 5 };
        const removed =
          change === 'execute'
            ? 'execute_flows'
            : change === 'other grant'
              ? 'edit_flows'
              : '';
        await renew(
          change === 'unchanged grants'
            ? [...grants, 'view_cost']
            : grants.filter((p) => p !== removed)
        );
        finish();
        await waitUntil(() => !!q(el, '[data-testid=flow-state]'));
        await nextFrame();
        expect(input(el)).null;
        expect(q(el, 'sl-dialog sl-input')).null;
      });
    }
  });

  it('drops trigger values and their submit callback on Flow change', async () => {
    const el = await open('run-now', true);
    const submit = q(el, 'sl-dialog[open] sl-button[variant=primary]')!;
    el.onBeforeEnter({ params: { flowId: 'flow-2' } });
    submit.click();
    await nextFrame();
    expect(fetch.args.some(([, init]) => init?.method === 'POST')).to.be.false;
    expect(q(el, 'sl-dialog[open]')).to.equal(null);
    expect(q(el, 'sl-dialog sl-input')).to.equal(null);
  });

  it('does not retarget a settled Retire answer to a replacement revision', async () => {
    const el = await open('retire', true);
    question()!
      .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
      .click();
    Object.assign(el, { flow: { ...api.flow, revision: 5 } });
    await nextFrame();
    expect(fetch.args.some(([, init]) => init?.method === 'POST')).to.be.false;
  });
});

describe('FlowView in the new console', () => {
  let fetch: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    setNewConsoleForTest(true);
  });

  afterEach(() => {
    fetch?.restore();
    setNewConsoleForTest(false);
    localStorage.clear();
    window.history.replaceState(null, '', '/');
  });

  it('paints title, tabs, neighbour and case slots before the flow arrives', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch = stubApi({
      flow: async () => {
        await held;
        return json(FLOW);
      },
    });
    const el = await mount();
    expect(q(el, 'sl-spinner')).to.equal(null);
    expect(q(el, '[data-testid="flow-title"] .stroke')).to.exist;
    expect(el.shadowRoot!.querySelectorAll('[role="tab"]')).to.have.length(4);
    expect(q(el, '.flow-related [data-skeleton-row]')).to.exist;
    expect(q(el, '[data-skeleton-facts]')).to.exist;
    expect(text(q(el, '[data-testid="flow-title"]'))).to.equal('Flow');
    expect(q(el, '.cases [data-case-filter]')!.hasAttribute('disabled')).to.be
      .true;
    expect(
      el.shadowRoot!.querySelectorAll('.cases [data-skeleton-row]').length
    ).to.be.at.least(10);
    release();
    await waitUntil(() => !!q(el, '.flow-page[aria-busy="false"]'));
    expect(text(q(el, '[data-testid="flow-title"]'))).to.equal(
      'Review every pull request'
    );
  });

  it('does not present the live flow as an earlier proposal revision', async () => {
    fetch = stubApi();
    const el = await mount('?revision=3');
    await waitUntil(() =>
      text(q(el, '.flow-page')).includes('Revision 3 is unavailable')
    );
    expect(q(el, '.flow-page a[href="/console/flows/flow-1"]')).to.exist;
    expect(q(el, '[data-testid="flow-state"]')).to.equal(null);
  });

  it('names the browser tab Flow while loading, then after the flow', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch = stubApi({
      flow: async () => {
        await held;
        return json(FLOW);
      },
    });
    document.title = 'Marketing default';
    const el = await mount();
    await el.updateComplete;
    expect(document.title).to.match(/^Flow( · .+)?$/);
    release();
    await waitUntil(() => !!q(el, '.flow-page[aria-busy="false"]'));
    await el.updateComplete;
    expect(document.title).to.match(/^Review every pull request( · .+)?$/);
  });

  it('restores a filtered page, windows it and focuses the cases heading on Next', async () => {
    const reads: URL[] = [];
    fetch = stubApi({
      runs: (url) => {
        reads.push(url);
        const start = Number(url.searchParams.get('skip'));
        return {
          rows: Array.from({ length: 50 }, (_, i) => ({
            ...RUNS[1],
            id: 'case-' + (start + i),
          })),
          total: 160,
        };
      },
    });
    const el = await mount('?state=failed&page=2&keep=1#test');
    await waitUntil(() => !!q(el, '.case-link'));
    expect(text(q(el, '.case-count'))).to.equal('51–100 of 160');
    expect(
      q(el, '[data-case-filter=failed]')?.getAttribute('aria-pressed')
    ).to.equal('true');
    expect(el.shadowRoot!.querySelectorAll('.case-link').length).to.be.lessThan(
      50
    );
    expect(
      reads.some(
        (url) =>
          url.searchParams.get('part') === 'count' &&
          url.searchParams.getAll('status').includes('FAILED')
      )
    ).to.equal(true);
    q(el, '.pager sl-button:last-child')!.click();
    await waitUntil(() => text(q(el, '.case-count')) === '101–150 of 160');
    expect(el.shadowRoot!.activeElement).to.equal(q(el, '#cases-title'));
    expect(location.search).to.include('page=3');
    q(el, '[data-case-filter=succeeded]')!.click();
    expect(location.search).to.equal('?state=succeeded&keep=1');
    expect(location.hash).to.equal('#test');
  });

  it('names the page, restores recent facts and avoids unrelated CI reads', async () => {
    const start = Date.now() - 600000;
    fetch = stubApi({
      runs: () => ({
        rows: [
          {
            ...RUNS[0],
            start_time: new Date(start).toISOString(),
            end_time: new Date(start + 333000).toISOString(),
          },
        ],
        total: 1,
      }),
    });
    const el = await mount();
    await waitUntil(() => !!q(el, '.case-link'));
    expect(document.title).to.contain(FLOW.name);
    expect(text(q(el, '.case-time'))).to.contain('5m 33s');
    expect(text(q(el, '.flow-facts'))).to.include('5m 33s');
    expect(text(q(el, '.flow-facts'))).to.include('Last success');
    expect(
      q(el, 'aside a[data-neighbour=runs]')?.getAttribute('href')
    ).to.include('range=all');
    expect(
      fetch.getCalls().some((c) => String(c.args[0]).includes('/ci-health'))
    ).to.equal(false);
    expect(q(el, '.flow-actions capability-extension')).to.equal(null);
    q(el, '[data-flow-tab=access]')!.click();
    await el.updateComplete;
    expect(q(el, 'capability-extension[name="resource-access"]')).to.exist;
    expect(q(el, 'flow-review-grant')).to.equal(null);
    q(el, '.flow-governance-disclosure summary')!.click();
    await waitUntil(() => !!q(el, 'flow-review-grant'));
    expect(q(el, 'flow-governance-card')).to.exist;
  });

  it('remembers the opened case in the scoped history entry and restores its focus', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    try {
      fetch = stubApi({ runs: () => ({ rows: RUNS, total: 160 }) });
      const first = await mount('?state=failed&page=2');
      await waitUntil(() => !!q(first, '.case-link'));
      const link = q(first, '[data-window="run-1"] .case-link')!;
      link.addEventListener('click', (e) => e.preventDefault());
      link.click();
      first.remove();
      const next = document.createElement('flow-view') as FlowView;
      next.onBeforeEnter({
        params: { flowId: 'flow-1' },
        search: location.search,
      });
      const back = await fixture<FlowView>(html`${next}`);
      await waitUntil(
        () =>
          !!back.shadowRoot!.activeElement?.matches(
            '[data-window="run-1"] .case-link'
          )
      );
      expect(text(q(back, '.case-count'))).to.include('51–52');
      expect(JSON.stringify(history.state)).not.to.include('run-1');
      cache.dispose();
      await back.updateComplete;
      expect(q(back, '.case-link')).to.equal(null);
      expect(document.title).not.to.include(FLOW.name);
    } finally {
      setConsoleSession(null);
    }
  });

  it('only reads collector health for an existing ledger', async () => {
    fetch = stubApi({
      flow: {
        ...FLOW,
        execution_stats: { ...FLOW.execution_stats, has_ci_health: true },
      },
    });
    const el = await mount();
    await waitUntil(() => !!q(el, 'flow-ci-health-card'));
    expect(
      fetch.getCalls().filter((c) => String(c.args[0]).includes('/ci-health'))
    ).to.have.length(1);
  });

  it('shows a single clearable empty state without a pager', async () => {
    fetch = stubApi({ runs: () => ({ rows: [], total: 0 }) });
    const el = await mount('?state=running');
    await waitUntil(() => !!q(el, '[data-testid=cases-empty]'));
    expect(text(q(el, '.cases'))).to.include('No running cases.');
    expect(q(el, '.cases-foot')).to.equal(null);
    q(el, '.case-note button')!.click();
    expect(location.search).to.equal('');
  });

  it('shows covered means beside undelivered attempts', async () => {
    const average = {
      mean: 0.06,
      median: 0.04,
      p90: 0.13,
      counted: 8,
      of: 10,
      left_out: { partial: 2 },
    };
    fetch = stubApi({
      flow: {
        ...FLOW,
        execution_stats: {
          ...FLOW.execution_stats,
          total_execs: 12,
          runs: 12,
          estimated_cost: 0.81,
        },
      },
      cost: async () =>
        json({
          days: 30,
          attempts: 12,
          posted: 10,
          cost: 0.81,
          complete: false,
          per_review: 0.06,
          unpriced_requests: 2,
          summary: {
            per_review: {
              ...average,
              no_review: { attempts: 1, amount: 0.13 },
              unknown: { attempts: 3, amount: 0.4 },
            },
            per_run: { ...average, of: 12, counted: 10 },
          },
        }),
    });
    const el = await mount('?tab=cost');
    await waitUntil(() => text(q(el, '.flow-facts')).includes('$0.06'));
    const card = q(el, 'review-cost')!;
    await waitUntil(() =>
      text(q(card, 'section')).includes('From 8 of 10 reviewed pull requests')
    );
    expect(text(q(card, 'section'))).to.include('Partial');
    expect(text(q(card, 'section'))).to.include(
      'Attempts that posted no review: 1'
    );
    expect(text(q(card, 'section'))).to.include(
      'Cannot count 3 attempts, $0.40 est.: no matching record'
    );
    expect(text(q(card, 'section'))).to.include('Cost per run');
    // Spend reads `flow`; `flow_id` was dropped on arrival.
    expect(
      q(el, 'review-cost a[href^="/console/spend"]')!.getAttribute('href')
    ).to.equal('/console/spend?flow=flow-1');
  });

  it('shows the run mean above the tabs for a non-reviewer', async () => {
    fetch = stubApi({
      flow: { ...FLOW, git_clone_config: null },
      cost: async () =>
        json({
          days: 30,
          attempts: 6,
          cost: 1.5,
          complete: true,
          summary: { per_run: { mean: 0.25, counted: 6, of: 6 } },
        }),
    });
    const el = await mount('?tab=cost');
    await waitUntil(() => text(q(el, '.flow-facts')).includes('$0.25'));
    expect(text(q(el, '.flow-facts'))).to.include('Cost per run');
    const card = q(el, 'review-cost')!;
    await waitUntil(() => text(q(card, 'section')).includes('$0.25'));
    expect(text(q(card, 'section'))).not.to.include('Cost per review');
  });

  it('shows a priced range for flows without a required-publication flag', async () => {
    fetch = stubApi({ flow: { ...FLOW, git_clone_config: null } });
    const el = await mount('?tab=cost');
    await waitUntil(
      () => (el as any).permissionsKnown && (el as any).flowReady
    );
    await el.updateComplete;
    const cost = q(el, 'review-cost');
    expect(cost).to.exist;
    await waitUntil(() => !!q(cost!, '[data-testid=cost-range]'));
    expect(text(q(cost!, 'section'))).to.contain('2 posted');
  });

  it('never paints the previous range over a newer partial result', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch = stubApi({
      cost: async (url) => {
        const days = Number(url.searchParams.get('days'));
        if (days === 30) await held;
        return json({
          days,
          attempts: 5,
          cost: days === 7 ? 2 : 90,
          posted: 4,
          complete: days !== 7,
          unpriced_requests: 0,
          unmetered_cases: days === 7 ? 1 : 0,
          priced_cases: 4,
          unpriced_cases: 0,
          per_review: 22.5,
        });
      },
    });
    const el = await mount('?tab=cost');
    await waitUntil(() => !!q(el, 'review-cost'));
    const card = q(el, 'review-cost')!;
    const select = q(card, 'select') as HTMLSelectElement;
    select.value = '7';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      text(q(card, 'section')).includes('without metering')
    );
    release();
    await new Promise((resolve) => requestAnimationFrame(resolve));
    const visible = text(q(card, 'section'));
    expect(visible).to.include('$2.00');
    expect(visible).to.include('No exact average');
    expect(visible).not.to.include('$22.50');
    expect(visible).not.to.include('$90');
  });

  it('keeps the cost range in the address and draws each local day truthfully', async () => {
    const seen: URL[] = [];
    fetch = stubApi({
      cost: (url) => {
        seen.push(url);
        return json({
          days: Number(url.searchParams.get('days')),
          cost: 0.05,
          attempts: 3,
          posted: 1,
          unpriced_requests: 0,
          complete: false,
          unmetered_cases: 1,
          priced_cases: 2,
          unpriced_cases: 0,
          per_review: null,
          first_posted: null,
          latest_posted: null,
          timezone: 'UTC',
          since: '2026-12-09T12:00:00Z',
          until: '2026-12-16T12:00:00Z',
          daily: [
            {
              day: '2026-12-10',
              attempts: 2,
              cost: 0.02,
              unpriced_cases: 0,
              unmetered_cases: 1,
            },
            {
              day: '2026-12-15',
              attempts: 1,
              cost: 0.03,
              unpriced_cases: 0,
              unmetered_cases: 0,
            },
          ],
        });
      },
    });
    const el = await mount('?tab=cost&cost_days=7&keep=1');
    await waitUntil(() => !!q(el, 'review-cost'));
    const card = q(el, 'review-cost')!;
    await waitUntil(() => !!card.shadowRoot!.querySelector('cost-days'));
    // The facts use a fixed period independently of the selected chart.
    expect(seen.map((url) => url.searchParams.get('days'))).to.include.members([
      '7',
      '30',
    ]);
    for (const url of seen)
      expect(url.searchParams.get('tz')).to.be.a('string').and.not.empty;
    expect((q(card, 'select') as HTMLSelectElement).value).to.equal('7');
    const days = card.shadowRoot!.querySelector('cost-days')!;
    await days.updateComplete;
    const bars = days.shadowRoot!.querySelectorAll('.bar');
    // Eight calendar days from the 9th to the 16th, both partial.
    expect(bars.length).to.equal(8);
    expect(bars[1].classList.contains('partial')).to.equal(true);
    expect(bars[2].classList.contains('none')).to.equal(true);
    expect(
      days.shadowRoot!.querySelector('.bars')!.getAttribute('aria-hidden')
    ).to.equal('true');
    const details = days.shadowRoot!.querySelector('details')!;
    details.open = true;
    details.dispatchEvent(new Event('toggle'));
    await days.updateComplete;
    const table = text(q(days, 'table'));
    expect(table).to.include('$0.02 subtotal');
    expect(table).to.include('1 case not fully priced');
    expect(table).to.include('No attempts');
    expect(table).not.to.include('$0.00');

    const select = q(card, 'select') as HTMLSelectElement;
    select.value = '90';
    select.dispatchEvent(new Event('change'));
    const params = new URLSearchParams(location.search);
    expect(params.get('cost_days')).to.equal('90');
    expect(params.get('keep')).to.equal('1');
    select.value = '30';
    select.dispatchEvent(new Event('change'));
    expect(new URLSearchParams(location.search).has('cost_days')).to.equal(
      false
    );
  });

  it('adds connection advice for browser network failures', () => {
    for (const message of [
      'Failed to fetch',
      'Load failed',
      'NetworkError when attempting to fetch resource.',
      'Network request failed',
    ]) {
      expect(readableError(new TypeError(message), 'Could not read.')).to.equal(
        'Could not read. The server could not be reached.'
      );
    }
    expect(readableError(new Error('Flow not found'), 'X.')).to.equal(
      'Flow not found'
    );
    expect(readableError(null, 'X.')).to.equal('X.');
  });

  it('uses the safe fallback for HTTP failures even with a fetch prefix', () => {
    const fallback = 'Could not read the flow.';
    for (const status of [401, 403, 404, 429, 500]) {
      const error = new ApiError('Failed to fetch flow', status);
      expect(readableError(error, fallback)).to.equal(fallback);
    }
    for (const status of [401, 403, 404, 500]) {
      const error = new ApiError('Restricted message', status, 'private', {
        reason: 'Restricted detail',
      });
      expect(readableError(error, fallback)).to.equal(fallback);
    }
  });

  it('keeps actionable validation feedback and hides denied preview details', () => {
    const fallback = 'Could not review the change.';
    const invalid = new FlowEditPreviewError('Choose a model.', 422);
    const denied = new FlowEditPreviewError('Restricted detail', 403);
    expect(readableError(invalid, fallback)).to.equal('Choose a model.');
    expect(readableError(denied, fallback)).to.equal(fallback);
  });

  it('announces its title once loaded so a full load can focus it', async () => {
    fetch = stubApi();
    const heard: Event[] = [];
    const listener = (event: Event) => heard.push(event);
    document.addEventListener('console-view-heading-ready', listener);
    try {
      const el = await mount();
      await waitUntil(
        () => text(q(el, '[data-testid="flow-title"]')) !== 'Flow'
      );
      await el.updateComplete;
      expect(heard.length).to.be.greaterThan(0);
      const before = heard.length;
      el.requestUpdate();
      await el.updateComplete;
      expect(heard.length).to.equal(before);
    } finally {
      document.removeEventListener('console-view-heading-ready', listener);
    }
  });

  it('drops all old prices when a cached cost refresh refuses access', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      permissions: ['view_flows', 'view_cost'],
      cache,
    });
    try {
      let denied = false;
      fetch = stubApi({
        cost: () =>
          denied
            ? json({}, 403)
            : json({
                days: 30,
                attempts: 1,
                cost: 42,
                posted: 1,
                complete: true,
                per_review: 42,
                unpriced_requests: 0,
              }),
      });
      const el = await mount('?tab=cost');
      await waitUntil(
        () =>
          !!q(el, 'review-cost') &&
          text(q(q(el, 'review-cost')!, 'section')).includes('$42')
      );
      denied = true;
      q(el, '[data-flow-tab=activity]')!.click();
      await el.updateComplete;
      q(el, '[data-flow-tab=cost]')!.click();
      await waitUntil(() => cache.disposed);
      await el.updateComplete;
      expect(q(el, 'review-cost')).to.equal(null);
      expect(text(el.shadowRoot)).not.to.include('$');
      expect(text(q(el, '[data-console-status]'))).not.to.include(
        'complete the update'
      );
    } finally {
      setConsoleSession(null);
    }
  });

  it('reloads only the new scope when the reader loses cost and edit access', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      permissions: ['view_flows', 'view_cost', 'edit_flows'],
      cache,
    });
    try {
      let name = 'Initial flow';
      fetch = stubApi({ flow: () => json({ ...FLOW, name }) });
      const el = await mount();
      await waitUntil(() => !!q(el, '.case-cost'));
      name = 'Visible flow';
      setConsoleSession({
        enabled: true,
        permissions: ['view_flows'],
        cache: new ConsoleReadCache({ ...cache.scope, accessRevision: '2' }),
      });
      await waitUntil(
        () => text(q(el, 'h1')) === name && (el as any).permissionsKnown
      );
      expect(q(el, '.case-cost')).to.equal(null);
      expect(text(q(el, '[data-testid=flow-primary]'))).to.include('Open runs');
      expect(document.title).to.contain(name);
      expect(text(q(el, '.flow-page'))).not.to.include('$');
    } finally {
      setConsoleSession(null);
    }
  });

  it('refuses to open the current editor under a historical revision link', async () => {
    fetch = stubApi();
    const el = await mount('?edit=true&revision=1');
    await waitUntil(
      () => (el as any).permissionsKnown && (el as any).flowReady
    );
    expect(q(el, 'preloop-flow-form')).to.equal(null);
    expect(text(q(el, '.flow-page'))).to.include('Revision 1 is unavailable');
  });

  it('states name, state, trigger and runner with one primary', async () => {
    fetch = stubApi();
    const el = await mount();
    await waitUntil(
      () => (el as any).flowReady && (el as any).permissionsKnown
    );
    await el.updateComplete;
    expect(text(q(el, '[data-testid="flow-state"]'))).to.equal('Enabled');
    expect(text(q(el, '[data-testid="flow-sentence"]'))).to.contain(
      'Webhook. Codex CLI runs on a hosted runner.'
    );
    const primaries = [
      ...el.shadowRoot!.querySelectorAll(
        '.flow-head sl-button[variant="primary"]'
      ),
    ];
    expect(primaries).to.have.length(1);
    expect(text(primaries[0]!)).to.equal('Edit flow');
    expect(primaries[0]!.getAttribute('href')).to.equal(
      '/console/flows/flow-1?edit=true'
    );
    expect(q(el, 'resource-actions')!.hasAttribute('menu-only')).to.equal(true);
    const tabs = [...el.shadowRoot!.querySelectorAll('[role="tab"]')].map(text);
    expect(tabs).to.deep.equal(['Activity', 'Setup', 'Access', 'Cost']);
  });

  it('offers Open runs to a reader instead of Edit flow', async () => {
    fetch = stubApi({ permissions: ['view_flows'] });
    const el = await mount();
    await waitUntil(
      () => (el as any).flowReady && (el as any).permissionsKnown
    );
    await el.updateComplete;
    const primary = q(el, '[data-testid="flow-primary"]')!;
    expect(text(primary)).to.equal('Open runs');
    expect(primary.getAttribute('href')).to.contain('flow_id=flow-1');
  });

  it('reserves the cost and action slots without exposing them before authorization', async () => {
    let release!: () => void;
    const profileReady = new Promise<void>((resolve) => (release = resolve));
    fetch = stubApi({ profileReady });
    const el = await mount();
    try {
      await waitUntil(() => (el as any).flowReady && (el as any).cases);
      expect(q(el, '.flow-facts .stroke')).to.exist;
      expect(q(el, '.case-time .stroke')).to.exist;
      expect(text(q(el, '.case-list'))).not.to.include('$');
      expect(q(el, '[data-testid="flow-more"]')).to.equal(null);
      expect(q(el, '.flow-actions sl-button[aria-hidden="true"]')).to.exist;
    } finally {
      release();
    }
    await waitUntil(() => (el as any).permissionsKnown);
    expect(q(el, '.flow-facts .stroke')).to.equal(null);
    expect(q(el, '[data-testid="flow-more"]')).to.exist;
    expect(text(q(el, '.case-cost'))).to.include('$0.08');
  });

  it('does not disclose costs or offer mutations to readers', async () => {
    fetch = stubApi({ permissions: ['view_flows'] });
    const el = await mount();
    await waitUntil(() => (el as any).permissionsKnown && (el as any).cases);
    expect(q(el, '.case-cost')).to.equal(null);
    expect((q(el, '[data-testid="flow-more"]') as any).actions).to.be.empty;
    q(el, '[data-flow-tab="cost"]')!.click();
    await el.updateComplete;
    expect(q(el, 'review-cost')).to.equal(null);
    expect(text(el.shadowRoot)).to.contain('Cost is outside your access.');
    expect(
      fetch.getCalls().some((c) => String(c.args[0]).includes('/review-cost'))
    ).to.equal(false);
  });

  it('rates failures over the stated period with the last runs beside it', async () => {
    fetch = stubApi({
      flow: async () =>
        json({
          ...FLOW,
          execution_stats: {
            ...FLOW.execution_stats,
            runs: 130,
            failed: 10,
            recent_days: 30,
            recent_runs: 20,
            recent_failed: 6,
          },
        }),
    });
    const el = await mount();
    await waitUntil(() => q(el, '[data-testid="flow-last-runs"]'));
    const facts = text(q(el, '.flow-facts'));
    expect(facts).to.include('Failure rate, last 30 days');
    expect(facts).to.include('30%');
    // The run count is over the same period, with the whole history beside it.
    expect(facts).to.match(/Runs, last 30 days\s*20\s*130 in all/);
    expect(facts).not.to.include('7.7%');
    expect(text(q(el, '[data-testid="flow-last-runs"]'))).to.match(
      /1 of the last 2 finished runs failed/
    );
  });

  it('shows lifetime facts, a first run and only supported case costs', async () => {
    fetch = stubApi();
    const el = await mount();
    await waitUntil(() => (el as any).permissionsKnown && (el as any).cases);
    expect(text(q(el, '.flow-facts'))).to.include('50%');
    expect(q(el, '[data-first-case]')!.getAttribute('href')).to.contain(
      'run-1'
    );
    expect(text(q(el, '.case-cost'))).to.include('subtotal');
    expect(text(q(el, '.case-list'))).to.include('Not priced');
  });

  it('retires a delayed estimate across renewal until a fresh detail read', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: '1',
    });
    const permissions = ['view_flows', 'view_cost'];
    setConsoleSession({ enabled: true, permissions, cache });
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    let reads = 0;
    const api: Api = {
      permissions,
      cost: async () =>
        json({
          days: 30,
          attempts: 5,
          cost: 0,
          complete: true,
          posted: 0,
          unpriced_requests: 0,
          summary: { per_run: { mean: 0, of: 5, counted: 5, shown: true } },
        }),
      flow: async () => {
        const first = ++reads === 1;
        if (first) await held;
        return json({
          ...FLOW,
          account_id: 'a',
          git_clone_config: {},
          execution_stats: {
            ...FLOW.execution_stats,
            estimated_cost: first ? 3 : 0,
          },
        });
      },
    };
    fetch = stubApi(api);
    try {
      await getUserProfile();
      const el = await mount();
      await waitUntil(() => reads === 1);
      invalidateApiCaches('refresh');
      api.permissions = ['view_flows'];
      await getUserProfile();
      api.permissions = permissions;
      invalidateUserProfileCache();
      await getUserProfile();
      release();
      await waitUntil(() => !!q(el, '[data-first-case]'));
      expect(text(q(el, '.flow-facts'))).to.include('50%');
      expect(text(q(el, '.flow-page'))).not.to.include('$');
      expect(reads).to.equal(1);
      el.onBeforeEnter({ params: { flowId: 'flow-1' }, search: '?page=2' });
      await waitUntil(() => text(q(el, '.flow-facts')).includes('$0.00'));
      expect(reads).to.equal(2);
      api.permissions = ['view_flows'];
      invalidateUserProfileCache();
      await getUserProfile();
      await el.updateComplete;
      expect(text(q(el, '.flow-page'))).not.to.include('$');
    } finally {
      release();
      setConsoleSession(null);
    }
  });

  it('keeps the retired state and offers no edit for a retired flow', async () => {
    fetch = stubApi({
      flow: { ...FLOW, is_enabled: false, retired_at: '2026-12-01T00:00:00Z' },
    });
    const el = await mount();
    await waitUntil(
      () => (el as any).flowReady && (el as any).permissionsKnown
    );
    await el.updateComplete;
    expect(text(q(el, '[data-testid="flow-state"]'))).to.equal('Retired');
    expect(q(el, '[data-retired]')).to.exist;
    expect(text(q(el, '[data-testid="flow-primary"]'))).to.equal('Open runs');
  });

  it('reads cases a page at a time with the server count', async () => {
    const reads: URL[] = [];
    fetch = stubApi({
      runs: (url) => {
        reads.push(url);
        return { rows: RUNS, total: 1412 };
      },
    });
    const el = await mount();
    await waitUntil(() => (el as any).cases !== null);
    await el.updateComplete;
    const caseRead = reads.find(
      (url) => url.searchParams.get('limit') === '50'
    )!;
    expect(caseRead.searchParams.get('flow_id')).to.equal('flow-1');
    expect(caseRead.searchParams.get('skip')).to.equal('0');
    expect(
      reads.map((url) => url.searchParams.get('part')).sort()
    ).to.deep.equal(['count', 'page']);
    expect(text(q(el, '[data-testid="cases-count"]'))).to.equal('1–2 of 1,412');
    expect(el.shadowRoot!.querySelectorAll('.case-row')).to.have.length(2);
    expect(q(el, '.case-link')!.getAttribute('href')).to.contain('run-2');
  });

  it('corrects an older page of cases in place after live updates were away', async () => {
    startLive();
    try {
      let rows = RUNS;
      fetch = stubApi({ runs: () => ({ rows, total: 1412 }) });
      const el = await mount('?page=2');
      await waitUntil(() => el['cases']?.length === 2);
      const [first, second] = RUNS;
      // A new run moved the page by one. The rows in view must not move.
      rows = [
        { ...first, id: 'run-new' },
        { ...first, status: 'CANCELLED' },
      ] as typeof RUNS;
      dropLive();
      returnLive();
      await new Promise((resolve) => setTimeout(resolve, 20));
      el['runActivity']['refresh']();
      await waitUntil(() => el['cases']![0].status === 'CANCELLED');
      expect(el['cases']!.map((run: { id: string }) => run.id)).to.deep.equal([
        first.id,
        second.id,
      ]);
      // Every later gap counts as well.
      for (const status of ['FAILED', 'SUCCEEDED']) {
        rows = [{ ...first, status }, second] as typeof RUNS;
        dropLive();
        returnLive();
        await new Promise((resolve) => setTimeout(resolve, 20));
        el['runActivity']['refresh']();
        await waitUntil(() => el['cases']![0].status === status, status);
      }
    } finally {
      endLive();
    }
  });

  it('says why a run failed, in the words of Runs', async () => {
    const rows = [
      { ...RUNS[0], status: 'FAILED', failure_category: 'runner_conflict' },
      { ...RUNS[1], status: 'SUCCEEDED', failure_category: null },
      {
        ...RUNS[1],
        id: 'run-limit',
        status: 'FAILED',
        failure_category: 'budget_exceeded',
        failure_cause: 'limit_turns',
      },
    ];
    fetch = stubApi({ runs: () => ({ rows, total: rows.length }) });
    const el = await mount();
    await waitUntil(() => (el as any).cases?.length === 3);
    const causes = el.shadowRoot!.querySelectorAll(
      '[data-testid="case-cause"]'
    );
    expect([...causes].map((cause) => text(cause))).to.deep.equal([
      'Runner conflict',
      'Turn limit reached',
    ]);
  });

  it('reads an older page again when live updates return while the flow still loads', async () => {
    startLive();
    try {
      let rows = RUNS;
      let answer!: () => void;
      const flow = new Promise<void>((resolve) => (answer = resolve));
      fetch = stubApi({
        runs: () => ({ rows, total: 1412 }),
        flow: async () => {
          await flow;
          return json(FLOW);
        },
      });
      const el = await mount('?page=2');
      // The cases do not wait for the flow.
      await waitUntil(() => el['cases']?.length === 2);
      rows = [{ ...RUNS[0], status: 'CANCELLED' }, RUNS[1]] as typeof RUNS;
      dropLive();
      returnLive();
      await new Promise((resolve) => setTimeout(resolve, 20));
      answer();
      await waitUntil(() => el['flowReady'], 'flow ready');
      el['runActivity']['refresh']();
      await waitUntil(
        () => el['cases']![0].status === 'CANCELLED',
        'missed update'
      );
    } finally {
      endLive();
    }
  });

  it('distinguishes runs with matching prefixes and keeps source links separate', async () => {
    const rows = [
      { ...RUNS[0], id: '00000000-0000-4000-8000-000000000001' },
      { ...RUNS[1], id: '00000000-0000-4000-8000-000000000002' },
      {
        ...RUNS[0],
        trigger_subject: 'Review #123',
        trigger_subject_url: 'https://example.com/reviews/123',
        trigger_subject_ci: 'CI',
        trigger_subject_ci_url: 'https://example.com/ci/1',
      },
    ];
    fetch = stubApi({ runs: () => ({ rows, total: rows.length }) });
    const el = await mount();
    await waitUntil(() => (el as any).cases?.length === 3);
    const links = [...el.shadowRoot!.querySelectorAll('.case-link')];
    expect(text(links[0])).not.to.equal(text(links[1]));
    expect(text(links[2])).to.equal('Review #123');
    expect(q(el, '.case-list a a')).to.equal(null);
    expect(q(el, '.case-list a[href="https://example.com/reviews/123"]')).to
      .exist;
    expect(q(el, '.case-list a[href="https://example.com/ci/1"]')).to.exist;
  });

  it('filters recent cases by result on the server', async () => {
    const reads: URL[] = [];
    fetch = stubApi({
      runs: (url) => {
        reads.push(url);
        return url.searchParams.getAll('status').length
          ? { rows: [RUNS[1]], total: 1 }
          : { rows: RUNS, total: 2 };
      },
    });
    const el = await mount();
    await waitUntil(() => (el as any).cases?.length === 2);
    q(el, '[data-case-filter="failed"]')!.click();
    await waitUntil(() => (el as any).cases?.length === 1);
    const last = reads[reads.length - 1]!;
    expect(last.searchParams.getAll('status')).to.include('FAILED');
    expect(
      q(el, '[data-case-filter="failed"]')!.getAttribute('aria-pressed')
    ).to.equal('true');
  });

  it('paints saved flow and cases at once on a return visit, then refreshes', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: 'r',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    let hold = false;
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch = stubApi({
      runs: () => ({ rows: RUNS, total: 2 }),
      flow: async () => {
        if (hold) await held;
        return json(FLOW);
      },
    });
    try {
      const first = await mount();
      await waitUntil(() => (first as any).cases?.length === 2);
      first.remove();
      hold = true;
      fetch.restore();
      fetch = stubApi({
        runs: () => {
          throw new Error('not yet');
        },
        flow: async () => {
          await held;
          return json(FLOW);
        },
      });
      const second = await mount();
      await second.updateComplete;
      // Before any read resolves: the saved flow and its saved cases.
      expect(text(q(second, '[data-testid="flow-title"]'))).to.equal(
        'Review every pull request'
      );
      await waitUntil(() => (second as any).cases?.length === 2);
      expect((second as any).casesFailed).to.equal(false);
    } finally {
      release();
      setConsoleSession(null);
    }
  });

  for (const reason of ['definition', 'page', 'count'] as const) {
    it(`keeps the definition without stale run links after ${reason} withholding`, async () => {
      const flow = {
        ...FLOW,
        execution_stats: reason === 'definition' ? null : FLOW.execution_stats,
        agent_config: { interactive: { enabled: true } },
        recent_commit_trigger_skips: [
          {
            commit_sha: 'aaaaaaaa',
            existing_execution_id: 'run-1',
            timestamp: '2026-01-02T00:00:00Z',
          },
        ],
      };
      fetch = stubApi({
        flow,
        refuse: reason === 'definition' ? undefined : reason,
        permissions: ['view_flows', 'view_cost'],
      });
      const el = await mount();
      await waitUntil(
        () => !!q(el, '[data-testid=flow-title]') && (el as any).flowReady
      );
      await nextFrame();
      expect(text(q(el, '[data-testid=flow-title]'))).to.equal(FLOW.name);
      expect(text(q(el, '.cases'))).to.include('Run history unavailable');
      expect(
        q(el, '.case-link, [data-first-case], a[href*="/executions/"]')
      ).to.equal(null);
      expect(
        !!q(
          el,
          'flow-conversation-list, [data-neighbour=conversations], [data-testid=flow-primary]'
        )
      ).to.be.false;
      expect(text(q(el, '.flow-facts'))).not.to.include('$0.08');
    });
  }

  it('masks stale links on a saved refusal until a fresh definition permits history', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    await cache.read(
      { resource: 'flow', filters: { id: FLOW.id } },
      async () => ({
        ...FLOW,
        execution_stats: null,
        recent_commit_trigger_skips: [
          {
            existing_execution_id: 'old-run',
            commit_sha: 'aaaaaaaa',
            timestamp: '2026-01-02T00:00:00Z',
          },
        ],
      })
    ).refresh;
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetch = stubApi({
      flow: async () => {
        await pending;
        return json(FLOW);
      },
    });
    try {
      const el = await mount();
      await waitUntil(() =>
        text(q(el, '.cases')).includes('Run history unavailable')
      );
      await waitUntil(() => (el as any).cases?.length === RUNS.length);
      await el.updateComplete;
      expect(!!q(el, 'a[href*="/executions/"], .flow-facts time')).to.be.false;
      release();
      await waitUntil(() => !!q(el, '.case-link'));
      expect(q(el, '.flow-facts time')).to.exist;
      expect(q(el, 'a[href*="old-run"]')).to.equal(null);
    } finally {
      release();
      setConsoleSession(null);
      cache.dispose();
    }
  });

  it('keeps refreshing a saved definition after an independent case refusal', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: 'one',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    const key = { resource: 'flow', filters: { id: FLOW.id } };
    await cache.read(key, async () => structuredClone(FLOW)).refresh;
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetch = stubApi({
      refuse: 'count',
      flow: async () => {
        await pending;
        return json({ ...FLOW, name: 'Updated definition' });
      },
    });
    try {
      const el = await mount();
      await waitUntil(() =>
        text(q(el, '.cases')).includes('Run history unavailable')
      );
      expect(cache.disposed).to.be.false;
      expect(q(el, '[data-first-case], .case-link')).to.equal(null);
      release();
      await waitUntil(
        () => text(q(el, '[data-testid=flow-title]')) === 'Updated definition',
        'The permitted definition refresh should complete',
        { timeout: 2000 }
      );
      expect(text(q(el, '.cases'))).to.include('Run history unavailable');
      expect(q(el, '[data-first-case], .case-link')).to.equal(null);
      expect(cache.peek<typeof FLOW>(key)?.value.execution_stats).not.to.exist;
    } finally {
      release();
      setConsoleSession(null);
      cache.dispose();
    }
  });

  it('keeps a Classic definition without requesting withheld runs', async () => {
    setNewConsoleForTest(false);
    fetch = stubApi({
      flow: {
        ...FLOW,
        execution_stats: null,
        recent_commit_trigger_skips: [
          {
            existing_execution_id: 'run-1',
            commit_sha: 'aaaaaaaa',
            timestamp: '2026-01-02T00:00:00Z',
          },
        ],
      },
    });
    const el = await mount();
    await waitUntil(() => !!q(el, '[data-recent-executions]'));
    expect(text(q(el, '[data-recent-executions]'))).to.include(
      'Execution history unavailable'
    );
    expect(q(el, '[data-flow-details]')).to.exist;
    expect(q(el, 'a[href*="/executions/"], flow-ci-health-card')).to.equal(
      null
    );
    expect(
      fetch
        .getCalls()
        .some(({ args }) => String(args[0]).includes('/flows/executions'))
    ).to.be.false;
  });

  for (const state of ['paused', 'retired']) {
    it(`shows a ${state} flow instead of waiting for an event`, async () => {
      fetch = stubApi({
        flow: {
          ...FLOW,
          is_enabled: false,
          retired_at: state === 'retired' ? '2026-01-01T00:00:00Z' : null,
        },
        runs: () => ({ rows: [], total: 0 }),
      });
      const el = await mount();
      await waitUntil(() => !!q(el, '[data-testid="cases-empty"]'));
      const empty = text(q(el, '[data-testid="cases-empty"]'));
      expect(empty).to.include(`This flow is ${state}`);
      expect(empty).not.to.include('waiting');
    });
  }

  it('says the flow waits for its first event and links the trigger', async () => {
    fetch = stubApi({ runs: () => ({ rows: [], total: 0 }) });
    const el = await mount();
    await waitUntil(() => (el as any).cases !== null);
    await el.updateComplete;
    const empty = q(el, '[data-testid="cases-empty"]')!;
    expect(text(empty)).to.contain(
      'This flow is waiting for its first matching event.'
    );
    expect(text(empty.querySelector('a'))).to.equal('Check trigger');
  });

  it('says so when the saved schedule never fires', async () => {
    fetch = stubApi({ runs: () => ({ rows: [], total: 0 }) });
    const el = await mount();
    await waitUntil(() => (el as any).cases !== null);
    (el as any).scheduleNever = true;
    await el.updateComplete;
    expect(text(q(el, '[data-testid="cases-empty"]')!)).to.contain(
      'The schedule of this flow never fires'
    );
  });

  it('says a flow outside your access is outside your access', async () => {
    fetch = stubApi({ flow: () => json({ detail: 'Flow not found' }, 404) });
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    expect(text(q(el, '[data-console-status]'))).not.to.contain(
      'complete the update'
    );
    expect(text(q(el, '[data-flow-load-error]'))).to.contain(
      'This flow is outside your access.'
    );
  });

  it('offers a retry in place when the flow could not be read', async () => {
    let fail = true;
    fetch = stubApi({
      flow: () => (fail ? json({ detail: 'boom' }, 500) : json(FLOW)),
    });
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    const box = q(el, '[data-flow-load-error]')!;
    expect(text(box)).to.contain('Could not read the flow.');
    fail = false;
    (box.querySelector('sl-button') as HTMLElement).click();
    await waitUntil(() => !!q(el, '.flow-page[aria-busy="false"]'));
    expect(q(el, '[data-flow-load-error]')).to.equal(null);
  });

  it('moves between tabs by keyboard and keeps the tab in the address', async () => {
    fetch = stubApi();
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    const tablist = q(el, '[role="tablist"]')!;
    tablist.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })
    );
    await el.updateComplete;
    expect(window.location.search).to.equal('?tab=setup');
    expect(
      q(el, '[data-flow-tab="setup"]')!.getAttribute('aria-selected')
    ).to.equal('true');
    expect(text(q(el, '[data-testid="flow-revision"]'))).to.contain(
      'Revision 4.'
    );
    tablist.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })
    );
    await el.updateComplete;
    expect(text(q(el, '[data-testid="flow-tools"]'))).to.contain(
      'get_pull_request'
    );
    tablist.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'End', bubbles: true })
    );
    await el.updateComplete;
    expect(q(el, 'review-cost')).to.exist;
    expect(q(el, 'review-cost')!.hasAttribute('ranged')).to.equal(true);
  });

  it('opens on the tab named in the address without re-reading the flow', async () => {
    fetch = stubApi();
    const el = await mount('?tab=access');
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    expect(q(el, '[data-testid="flow-tools"]')).to.exist;
    const flowReads = () =>
      fetch
        .getCalls()
        .filter(
          (c) =>
            new URL(c.args[0].toString(), window.location.origin).pathname ===
            '/api/v1/flows/flow-1'
        ).length;
    const before = flowReads();
    const rest = sinon.spy((el as any).runActivity, 'reset');
    el.onBeforeEnter({ params: { flowId: 'flow-1' }, search: '?tab=cost' });
    await el.updateComplete;
    expect(flowReads()).to.equal(before);
    // The rest after a slow read is this flow's; the next one starts fresh.
    expect(rest.called).to.equal(false);
    el.onBeforeEnter({ params: { flowId: 'flow-2' } });
    expect(rest.calledOnce).to.equal(true);
  });

  it('links neighbours: model, runner, rules and proposals', async () => {
    fetch = stubApi();
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    const links = [...el.shadowRoot!.querySelectorAll('[data-neighbour]')];
    expect(links.map((a) => a.getAttribute('data-neighbour'))).to.deep.equal([
      'model',
      'runner',
      'rules',
      'proposals',
      'runs',
    ]);
    expect(text(links[0]!)).to.equal('Synthetic reviewer');
  });

  it('keeps the old page with the switch off', async () => {
    setNewConsoleForTest(false);
    fetch = stubApi();
    const el = await mount();
    await waitUntil(() => (el as any).flowReady);
    await el.updateComplete;
    expect(q(el, 'view-header')).to.exist;
    expect(q(el, '[role="tablist"]')).to.equal(null);
  });

  for (const [failure, message] of [
    [401, 'The server could not complete the request.'],
    [403, 'This flow is outside your access.'],
    [500, 'The server could not complete the request.'],
    [
      'network',
      'The flow could not be loaded. The server could not be reached.',
    ],
  ] as const) {
    it(`keeps Back and retry after a Classic flow error (${failure})`, async () => {
      setNewConsoleForTest(false);
      let retry = false;
      fetch = stubApi({
        flow: () => {
          if (retry) return json(FLOW);
          if (failure === 'network') throw new TypeError('Failed to fetch');
          // Return a 401 to the view without starting a session refresh.
          const body =
            failure === 401
              ? { error: { message: 'Restricted detail' } }
              : { detail: 'Restricted detail' };
          return json(body, failure);
        },
      });
      const el = await mount();
      await waitUntil(() => !!q(el, '[data-flow-load-error]'));
      const alert = q(el, '[data-flow-load-error]')!;
      expect(text(alert)).to.equal(
        `Could not load this flow ${message} Try again`
      );
      expect(text(q(el, 'sl-button[href="/console/flows"]'))).to.equal(
        'Back to flows'
      );
      retry = true;
      alert.querySelector('sl-button')!.click();
      await waitUntil(
        () => q(el, 'view-header')?.getAttribute('headerText') === FLOW.name
      );
      expect(q(el, '[data-flow-load-error]')).to.equal(null);
    });
  }
});

describe('FlowView flow editors', () => {
  let fetch: sinon.SinonStub;

  beforeEach(() => {
    invalidateUserProfileCache();
    localStorage.setItem('accessToken', 'test-token');
    setNewConsoleForTest(true);
  });

  afterEach(() => {
    fetch?.restore();
    setNewConsoleForTest(false);
    localStorage.clear();
    window.history.replaceState(null, '', '/');
  });

  const REVIEW = {
    revision: 4,
    changes: [
      {
        field: 'prompt_template',
        before: 'Review the change.',
        after: 'Review carefully.',
        kind: 'changed',
      },
    ],
    repositories: [],
    repository_total: 0,
    access_changed: false,
    samples: [],
    unknowns: [],
  };

  const gitlab = {
    id: 'tracker-1',
    tracker_type: 'gitlab',
    name: 'Development',
  };
  const tracked = {
    ...FLOW,
    trigger_event_source: gitlab.id,
    trigger_event_types: ['merge_request_opened'],
    trigger_project_ids: ['00000000-0000-4000-8000-000000000001'],
    trigger_config: {
      labels_all: ['ready'],
      filter_conditions: {
        gitlab_project_id: [123],
        draft: false,
        extra: { match: true },
      },
    },
  };
  const filter = '[data-field="gitlab_project_id"]';

  it('shows both conflicting limits on Activity and Setup but refuses a reader’s edit link', async () => {
    fetch = stubApi({
      permissions: ['view_flows'],
      trackers: [gitlab],
      flow: {
        ...tracked,
        trigger_config: { ...tracked.trigger_config, gitlab_project_id: 789 },
      },
    });
    for (const [search, selector] of [
      ['', '[data-testid=flow-facts]'],
      ['?tab=setup', '[data-flow-details]'],
    ]) {
      const el = await mount(search);
      await waitUntil(() =>
        text(q(el, selector)).includes('Conflicting filters')
      );
      expect(text(q(el, selector)))
        .contains('123')
        .and.contains('789');
      expect(q(el, 'preloop-flow-form')).null;
      el.remove();
    }
    const denied = await mount('?edit=true');
    await waitUntil(() =>
      text(q(denied, '[role=alert]')).includes('cannot be edited')
    );
    expect(q(denied, 'preloop-flow-form')).null;
  });

  it('keeps saved IDs visible but read-only when tracker access fails', async () => {
    fetch = stubApi({ flow: tracked, trackers: 'denied' });
    const el = await mount('?edit=true');
    await waitUntil(
      () =>
        !!q(el, 'preloop-flow-form')?.shadowRoot?.querySelector(
          '[data-reference-lists-warning]'
        )
    );
    const form = q(el, 'preloop-flow-form')!;
    expect(q(form, filter)).null;
    expect(text(q(form, '.gitlab-projects'))).contains('123');
    expect(text(q(form, '.gitlab-projects'))).contains('unavailable');
  });

  for (const preference of [false, null, 'failed'] as const) {
    it(`keeps Classic GitLab controls and readback for preference ${preference}`, async () => {
      resetConsolePreferencesForTest();
      fetch = stubApi({ flow: tracked, trackers: [gitlab], preference });
      await setConsoleFramesAvailable(true);
      const el = await mount('?edit=true');
      const field = q(await classicForm(el), filter) as HTMLTextAreaElement;
      expect(field?.value).equal('123');
      expect(field.getBoundingClientRect().height).greaterThan(0);
      el.remove();
      const detail = await mount('?tab=setup');
      await waitUntil(() => !!q(detail, '[data-flow-details]'));
      expect(text(q(detail, '[data-flow-details]'))).contains(
        'GitLab project IDs 123'
      );
      expect(isNewConsole()).false;
      expect(fetch.getCalls().some(({ args }) => args[1]?.method === 'PATCH'))
        .false;
    });
  }

  function change(
    form: Element,
    selector: string,
    value: string | string[],
    event = 'sl-input'
  ): void {
    const control = q(form, selector)!;
    Object.assign(control, { value });
    control.dispatchEvent(new CustomEvent(event));
  }

  async function classicForm(view: FlowView): Promise<PreloopFlowForm> {
    await waitUntil(
      () =>
        !!q(view, 'preloop-flow-form')?.shadowRoot?.querySelector(
          '[data-field=name]'
        )
    );
    return q(view, 'preloop-flow-form') as PreloopFlowForm;
  }

  it('vetoes a Classic submit before the new profile has rendered', async () => {
    setNewConsoleForTest(false);
    const save = sinon.stub().returns(json({}, 403));
    const api: Api = { flow: { ...FLOW, account_id: 'a' }, save };
    fetch = stubApi(api);
    await getUserProfile();
    // Run before the view's listener. The old button is still in the DOM.
    let form: PreloopFlowForm;
    let attempted = false;
    const stop = onUserProfileRead(() => {
      attempted = form.isConnected;
      form.dispatchEvent(
        new CustomEvent('flow-submit', { detail: { flow: form.flow } })
      );
    });
    try {
      const view = await mount('?edit=true');
      form = await classicForm(view);
      change(form, '[data-field=name]', 'Pending change');
      const leaving = form.confirmLeave();
      await waitUntil(
        () => !!q(document.querySelector('confirm-dialog')!, 'sl-dialog[open]')
      );
      api.permissions = ['view_flows', 'view_cost'];
      invalidateUserProfileCache();
      await getUserProfile();
      await view.updateComplete;
      expect(attempted).true;
      expect(save.callCount).to.equal(0);
      expect(form.isConnected).false;
      expect(await leaving).false;
      expect(q(document.querySelector('confirm-dialog')!, 'sl-dialog[open]'))
        .null;
    } finally {
      stop();
    }
  });

  it('drops a delayed Classic detail when edit is lost without a session', async () => {
    setNewConsoleForTest(false);
    let release!: (response: Response) => void;
    const api: Api = {
      flow: () => new Promise<Response>((resolve) => (release = resolve)),
    };
    fetch = stubApi(api);
    await getUserProfile();
    const view = await mount('?edit=true');
    await waitUntil(() => !!release);
    api.permissions = ['view_flows', 'view_cost'];
    invalidateUserProfileCache();
    await getUserProfile();
    release(json({ ...FLOW, account_id: 'a' }));
    await nextFrame();
    expect(q(view, 'preloop-flow-form')).null;
    expect(text(view.shadowRoot!)).not.to.contain(FLOW.name);
    expect(
      fetch.getCalls().some(({ args }) => String(args[0]).includes('/agents'))
    ).false;
  });

  it('keeps the permitted Classic detail without obsolete edit actions', async () => {
    setNewConsoleForTest(false);
    const api: Api = { flow: { ...FLOW, account_id: 'a' } };
    fetch = stubApi(api);
    const view = await mount();
    const actions = () =>
      view
        .shadowRoot!.querySelector('resource-actions')!
        .actions.map(({ id }) => id);
    await waitUntil(() => !!q(view, '[data-flow-details]'));
    expect(actions()).to.include.members(['edit', 'pause']);
    api.permissions = ['view_flows', 'view_cost'];
    invalidateUserProfileCache();
    await getUserProfile();
    await view.updateComplete;
    expect(q(view, '[data-flow-details]')).to.exist;
    expect(actions()).not.to.include('edit');
    expect(actions()).not.to.include('pause');
  });

  for (const changeOfAccess of ['login', 'view grant', 'other grants']) {
    it(`drops the sessionless Classic draft after a change of ${changeOfAccess}`, async () => {
      setNewConsoleForTest(false);
      const api: Api = { flow: { ...FLOW, account_id: 'a' } };
      fetch = stubApi(api);
      const view = await mount('?edit=true');
      const form = await classicForm(view);
      change(form, '[data-field=name]', 'Pending change');
      if (changeOfAccess === 'login') {
        localStorage.setItem('accessToken', 'other-reader');
        invalidateApiCaches('refresh');
      } else {
        api.permissions =
          changeOfAccess === 'view grant'
            ? ['edit_flows', 'view_cost']
            : ['view_flows', 'edit_flows', 'view_cost', 'execute_flows'];
        invalidateUserProfileCache();
        await getUserProfile();
      }
      await view.updateComplete;
      expect(form.isConnected).false;
      expect(q(view, 'preloop-flow-form')).null;
      expect(
        fetch
          .getCalls()
          .every(({ args }) => (args[1]?.method ?? 'GET') === 'GET')
      ).true;
    });
  }

  it('keeps a Classic draft dirty and never replays a submit during renewal', async () => {
    setNewConsoleForTest(false);
    const save = sinon.stub().returns(json({}, 412));
    const api: Api = { flow: { ...FLOW, account_id: 'a' }, save };
    fetch = stubApi(api);
    const view = await mount('?edit=true');
    const form = await classicForm(view);
    change(form, '[data-field=name]', 'Pending change');
    let release!: () => void;
    api.profileReady = new Promise((resolve) => (release = resolve));
    api.permissions = ['view_flows', 'edit_flows'];
    invalidateApiCaches('refresh');
    const renewed = getUserProfile();
    const submit = q(form, 'sl-button[type=submit]')!;
    submit.click();
    await nextFrame();
    expect(form.isDirty).true;
    expect(save.callCount).to.equal(0);
    release();
    await renewed;
    await nextFrame();
    expect(form.isConnected && form.isDirty).true;
    expect(save.callCount).to.equal(0);
    submit.click();
    await waitUntil(() => !!q(form, '[data-reload-latest]'));
    expect(save.callCount).to.equal(1);
    expect(
      new Headers(save.firstCall.args[0].headers).get('If-Match')
    ).to.equal('"4"');
  });

  it('saves on the first press after the profile expired', async () => {
    setNewConsoleForTest(false);
    const go = sinon.stub(Router, 'go');
    const save = sinon.stub().returns(json({ ...FLOW, revision: 5 }));
    fetch = stubApi({ flow: { ...FLOW, account_id: 'a' }, save });
    try {
      const view = await mount('?edit=true');
      const form = await classicForm(view);
      change(form, '[data-field=name]', 'Pending change');
      const now = Date.now();
      sinon.stub(Date, 'now').returns(now + 46_000);
      expect(currentUserProfile()).null;
      q(form, 'sl-button[type=submit]')!.click();
      await waitUntil(() => go.called);
      expect(save.callCount).to.equal(1);
      expect(text(form.shadowRoot!)).not.to.contain('Nothing was sent');
    } finally {
      (Date.now as sinon.SinonStub).restore?.();
      go.restore();
    }
  });

  it('continues and saves on the first press after the profile expired', async () => {
    setNewConsoleForTest(true);
    const save = sinon.stub().returns(json({ ...FLOW, revision: 5 }));
    const preview = sinon.stub().callsFake(() => json(REVIEW));
    fetch = stubApi({ flow: { ...FLOW, account_id: 'a' }, save, preview });
    const start = Date.now();
    let clock: sinon.SinonStub | undefined;
    try {
      const view = await mount('?edit=true');
      const form = await classicForm(view);
      change(form, '[data-field=name]', 'Pending change');
      clock = sinon.stub(Date, 'now').returns(start + 46_000);
      expect(currentUserProfile()).null;
      q(form, 'sl-button[type=submit]')!.click();
      await waitUntil(() => preview.callCount === 1);
      const button = () =>
        q(view, '[data-testid=edit-save]') as HTMLElement & {
          disabled: boolean;
        };
      await waitUntil(() => button() && !button().disabled);
      clock.returns(start + 120_000);
      expect(currentUserProfile()).null;
      button().click();
      await waitUntil(() => save.callCount === 1);
    } finally {
      clock?.restore();
    }
  });

  it('ignores a late Classic save after the profile changes person', async () => {
    setNewConsoleForTest(false);
    const go = sinon.stub(Router, 'go');
    let release!: (response: Response) => void;
    const api: Api = {
      flow: { ...FLOW, account_id: 'a' },
      save: () => new Promise<Response>((resolve) => (release = resolve)),
    };
    fetch = stubApi(api);
    try {
      const view = await mount('?edit=true');
      const form = await classicForm(view);
      change(form, '[data-field=name]', 'Pending change');
      const markSaved = sinon.spy(form, 'markSaved');
      q(form, 'sl-button[type=submit]')!.click();
      await waitUntil(() => !!release);
      api.personId = 'another';
      invalidateUserProfileCache();
      await getUserProfile();
      release(json({ ...FLOW, revision: 5 }));
      await nextFrame();
      expect(form.isConnected).false;
      expect(markSaved.called).false;
      expect(go.called).false;
    } finally {
      go.restore();
    }
  });

  it('lets Classic readers check the limit without offering a writable form by URL', async () => {
    setNewConsoleForTest(false);
    fetch = stubApi({
      flow: tracked,
      permissions: ['view_flows'],
      trackers: [gitlab],
    });
    const detail = await mount();
    await waitUntil(() => !!q(detail, '[data-flow-details]'));
    expect(text(q(detail, '.gitlab-projects'))).equal('123');
    detail.remove();
    for (const create of [false, true]) {
      const view = await mount(create ? '' : '?edit=true', create);
      await waitUntil(() => !!q(view, '[role=alert], preloop-flow-form'));
      expect(q(view, 'preloop-flow-form')).null;
      view.remove();
    }
  });

  for (const replacement of ['flow', 'login']) {
    it(`does not transfer a pending draft to another ${replacement}`, async () => {
      fetch = stubApi({ flow: { ...FLOW, account_id: 'a' } });
      const publish = async () => {
        const { permissions } = await getUserProfile();
        const cache = new ConsoleReadCache({
          person: 'p',
          effectivePerson: 'p',
          account: 'a',
          scope: 's',
          accessRevision: '1',
        });
        setConsoleSession({ enabled: true, permissions: permissions!, cache });
        return cache;
      };
      const cache = await publish();
      try {
        const view = await mount('?edit=true');
        const original = await classicForm(view);
        change(original, '[data-field=name]', 'Pending change');
        let finish!: (cache: ConsoleReadCache) => void;
        cache.permissionCheck = new Promise((resolve) => (finish = resolve));
        setConsoleSession(null);
        invalidateUserProfileCache();
        await view.updateComplete;
        expect(view.inert).true;
        expect(original.checkVisibility({ visibilityProperty: true })).false;
        if (replacement === 'flow') {
          view.onBeforeEnter({
            params: { flowId: 'flow-2' },
            search: '?edit=true',
          });
          await view.updateComplete;
          expect(q(view, 'preloop-flow-form')).null;
          expect(
            fetch
              .getCalls()
              .some(({ args }) => String(args[0]).endsWith('/flows/flow-2'))
          ).false;
        } else localStorage.setItem('accessToken', 'other-reader');
        finish(await publish());
        await waitUntil(() => !view.inert && !original.isConnected);
        const next = await classicForm(view);
        expect(next.flow.name).to.equal(
          replacement === 'flow' ? 'Another flow' : FLOW.name
        );
        expect(
          fetch
            .getCalls()
            .every(({ args }) => (args[1]?.method ?? 'GET') === 'GET')
        ).true;
      } finally {
        setConsoleSession(null);
      }
    });
  }

  it('unmounts the Classic editor when it loses access to the flow', async () => {
    setNewConsoleForTest(false);
    fetch = stubApi({ flow: tracked, trackers: [gitlab] });
    const cache = new ConsoleReadCache({
      person: 'viewer',
      effectivePerson: 'viewer',
      account: 'team',
      scope: 'team',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: false,
      permissions: ['view_flows', 'edit_flows'],
      cache,
    });
    try {
      const view = await mount('?edit=true');
      const form = await classicForm(view);
      change(form, filter, '456');
      setConsoleSession(null);
      await view.updateComplete;
      expect(q(view, 'preloop-flow-form')).null;
      expect(view.shadowRoot!.textContent).contains('outside your access');
    } finally {
      setConsoleSession(null);
    }
  });

  it('keeps the original Classic scope read-only on tracker denial and an unrelated save', async () => {
    setNewConsoleForTest(false);
    const writes: Record<string, unknown>[] = [];
    fetch = stubApi({
      flow: tracked,
      trackers: 'denied',
      save: (init) => {
        writes.push(JSON.parse(String(init.body)));
        return json({ detail: 'Access changed' }, 403);
      },
    });
    const form = await classicForm(await mount('?edit=true'));
    expect(q(form, filter)).null;
    expect(text(q(form, '.gitlab-projects')))
      .contains('123')
      .and.contains('unavailable');
    change(form, '[data-field=name]', 'Review changes');
    q(form, 'sl-button[type=submit]')!.click();
    await waitUntil(() => !!q(form, '[data-form-error]'));
    expect(writes[0].name).equal('Review changes');
    expect(writes[0]).not.to.have.property('trigger_config');
    expect(writes[0].trigger_project_ids).deep.equal(
      tracked.trigger_project_ids
    );
    expect(form.isDirty).true;
    expect(text(q(form, '.gitlab-projects'))).contains('123');
  });

  it('keeps Classic edits after cancelled Back and a rejected conditional save', async () => {
    setNewConsoleForTest(false);
    const writes: Record<string, unknown>[] = [];
    fetch = stubApi({
      flow: tracked,
      trackers: [gitlab],
      save: (init) => {
        writes.push(JSON.parse(String(init.body)));
        return json({ detail: { current_revision: 5 } }, 412);
      },
    });
    const el = await mount('?edit=true');
    const form = await classicForm(el);
    change(form, filter, '456');
    const prevent = sinon.spy();
    const leave = el.onBeforeLeave({} as any, { prevent } as any);
    await waitUntil(
      () =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.activeElement?.classList.contains('cancel') === true
    );
    q(document.querySelector('confirm-dialog')!, 'sl-button.cancel')!.click();
    await leave;
    expect(prevent.calledOnce).true;
    q(form, 'sl-button[type=submit]')!.click();
    await waitUntil(() => !!q(form, '[data-reload-latest]'));
    expect(writes[0].trigger_config).deep.equal({
      ...tracked.trigger_config,
      filter_conditions: {
        ...tracked.trigger_config.filter_conditions,
        gitlab_project_id: 456,
      },
    });
    expect(writes[0].trigger_project_ids).deep.equal(
      tracked.trigger_project_ids
    );
    expect((q(form, filter) as HTMLTextAreaElement).value).equal('456');
    expect(form.isDirty).true;
  });

  it('creates an enabled Classic flow, revisits it and explicitly clears its only filter', async () => {
    setNewConsoleForTest(false);
    const go = sinon.stub(Router, 'go');
    let saved: Record<string, unknown> = {};
    const writes: RequestInit[] = [];
    const write = (init: RequestInit): Response => {
      writes.push(init);
      saved = {
        ...saved,
        ...JSON.parse(String(init.body)),
        id: FLOW.id,
        revision: writes.length,
      };
      return json(saved);
    };
    fetch = stubApi({
      permissions: [
        'view_flows',
        'create_flows',
        'edit_flows',
        'view_trackers',
      ],
      trackers: [gitlab],
      create: write,
      save: write,
      flow: () => json(saved),
    });
    try {
      const create = await mount('', true);
      const form = await classicForm(create);
      change(form, '[data-field=name]', 'Review changes');
      change(form, '.prompt', 'Review the change.');
      change(
        form,
        'sl-radio-group[label="Trigger type"]',
        'tracker',
        'sl-change'
      );
      await waitUntil(() => !!q(form, '[data-field=tracker]'));
      change(form, '[data-field=tracker]', gitlab.id, 'sl-change');
      await waitUntil(() => !!q(form, '[data-field=events]'));
      change(
        form,
        '[data-field=events]',
        ['merge_request_opened'],
        'sl-change'
      );
      await form.updateComplete;
      expect(q(form, filter)).to.exist;
      q(form, '[data-field=events]')!.focus();
      await sendKeys({ press: 'Tab' });
      expect(form.shadowRoot!.activeElement).equal(q(form, filter));
      await sendKeys({ type: '123,' });
      q(form, 'sl-button[type=submit]')!.click();
      await waitUntil(() => form.shadowRoot!.activeElement === q(form, filter));
      expect(q(form, filter)?.getAttribute('aria-invalid')).equal('true');
      expect(writes).empty;
      change(form, filter, '123, 456');
      q(form, 'sl-button[type=submit]')!.click();
      await waitUntil(() => go.calledOnce);
      expect(saved).include({
        is_enabled: true,
        trigger_event_source: gitlab.id,
      });
      expect(saved.trigger_config).deep.equal({
        gitlab_project_id: [123, 456],
      });
      create.remove();
      const detail = await mount();
      await waitUntil(() => !!q(detail, '[data-flow-details]'));
      expect(text(q(detail, '[data-flow-details]'))).contains(
        'GitLab project IDs 123, 456'
      );
      detail.remove();
      const edit = await mount('?edit=true');
      const editor = await classicForm(edit);
      expect((q(editor, filter) as HTMLTextAreaElement).value).equal(
        '123, 456'
      );
      change(editor, filter, '');
      q(editor, 'sl-button[type=submit]')!.click();
      await waitUntil(() => go.calledTwice);
      expect(new Headers(writes[1].headers).get('If-Match')).equal('"1"');
      expect(saved).include({ is_enabled: true, trigger_config: null });
      edit.remove();
      const again = await mount();
      await waitUntil(() => !!q(again, '[data-flow-details]'));
      expect(q(again, '.gitlab-projects')).null;
    } finally {
      go.restore();
    }
  });

  it('reviews only the dispatch toggle and reopens the saved triage policy', async () => {
    const config = {
      sandbox_type: 'exec',
      enable_auto_lint: false,
      reasoning_effort: 'high',
      limits: { max_iterations: 42 },
      extra: { retained: true },
      harness: 'codex_cli',
      harness_fallback: 'queue',
      execution_path: 'ephemeral',
      dispatch: {
        enabled: false,
        label: 'implement',
        policy: { readiness: ['approved'], complexity: ['small'] },
      },
    };
    const expected = {
      agent_config: {
        ...config,
        dispatch: { ...config.dispatch, enabled: true },
      },
    };
    const previews: unknown[] = [];
    let saved = {};
    fetch = stubApi({
      flow: () => json({ ...FLOW, agent_config: config, ...saved }),
      preview: (init) => {
        previews.push(JSON.parse(String(init.body)).changes);
        return json({
          ...REVIEW,
          changes: [
            {
              field: 'agent_config.dispatch',
              before: config.dispatch,
              after: expected.agent_config.dispatch,
              kind: 'changed',
            },
          ],
        });
      },
      save: (init) => {
        saved = JSON.parse(String(init.body));
        return json({ ...FLOW, ...saved, revision: 5 });
      },
    });
    const selector = '[data-field=triage-dispatch]';
    const el = await mount('?edit=true');
    await waitUntil(() => !!(q(el, 'preloop-flow-form') as any)?.formSnapshot);
    const form = q(el, 'preloop-flow-form')!;
    const toggle = q(form, selector) as HTMLInputElement;
    expect(toggle).to.exist;
    expect(toggle.checked).false;
    expect(toggle.parentElement!.textContent)
      .contains('implement')
      .and.contains('approved')
      .and.not.contains('agent-ready');
    toggle.checked = true;
    toggle.dispatchEvent(new Event('sl-change'));
    q(form, 'sl-button[type=submit]')!.click();
    await waitUntil(() => !!q(el, '[data-testid=edit-save]'));
    expect(previews[0]).deep.equal(expected);
    expect(text(q(q(el, 'flow-edit-review')!, '[data-testid=edit-changes]')))
      .contains('Dispatch › Enabled')
      .and.contains('No')
      .and.contains('Yes');
    q(el, '[data-testid=edit-save]')!.click();
    await waitUntil(() => !!q(el, '[data-edit-step="3"]'));
    expect(saved).deep.equal(expected);
    el.remove();
    const again = await mount('?edit=true');
    await waitUntil(
      () => !!(q(again, 'preloop-flow-form') as any)?.formSnapshot
    );
    expect(
      (q(q(again, 'preloop-flow-form')!, selector) as HTMLInputElement).checked
    ).true;
  });

  it('keeps the saved filter out of unrelated edits, then reviews, saves and reopens IDs', async () => {
    const previews: Record<string, unknown>[] = [];
    let saved: Record<string, unknown> = {};
    fetch = stubApi({
      flow: () => json({ ...tracked, ...saved }),
      trackers: [gitlab],
      preview: (init) => {
        const changes = JSON.parse(String(init.body)).changes;
        previews.push(changes);
        return json({
          ...REVIEW,
          changes: [
            {
              field: 'description',
              before: null,
              after: 'Updated',
              kind: 'added',
            },
            ...(changes.trigger_config
              ? [
                  {
                    field: 'trigger_config.filter_conditions',
                    before: tracked.trigger_config.filter_conditions,
                    after: changes.trigger_config.filter_conditions,
                    kind: 'changed',
                  },
                ]
              : []),
          ],
        });
      },
      save: (init) => {
        saved = JSON.parse(String(init.body));
        return json({ ...tracked, ...saved, revision: 5 });
      },
    });
    const el = await mount('?edit=true');
    await waitUntil(() => !!(q(el, 'preloop-flow-form') as any)?.formSnapshot);
    const form = q(el, 'preloop-flow-form')!;
    const input = q(form, filter) as HTMLTextAreaElement;
    expect(input?.value).equal('123');
    const description = q(
      form,
      'sl-textarea[label="Description"]'
    ) as HTMLTextAreaElement;
    description.value = 'Updated';
    description.dispatchEvent(new CustomEvent('sl-input'));
    q(form, 'sl-button[type=submit]')!.click();
    await waitUntil(() => !!q(el, '[data-edit-step="2"] .gitlab-projects'));
    expect(previews[0]).deep.equal({ description: 'Updated' });
    expect(text(q(el, '[data-edit-step="2"]'))).contains('123');
    q(el, '[data-edit-step="2"] sl-button')!.click();
    await el.updateComplete;
    input.value = '234, 567';
    input.dispatchEvent(new CustomEvent('sl-input'));
    q(form, 'sl-button[type=submit]')!.click();
    await waitUntil(() => !!q(el, '[data-edit-step="2"] .gitlab-projects'));
    expect(text(q(el, '[data-edit-step="2"]'))).contains('234, 567');
    expect(text(q(q(el, 'flow-edit-review')!, '[data-testid=edit-changes]')))
      .contains('GitLab project IDs')
      .and.contains('234, 567');
    q(el, '[data-testid=edit-save]')!.click();
    await waitUntil(() => !!q(el, '[data-edit-step="3"]'));
    expect(previews[1]).deep.equal(previews[2]).and.deep.equal(saved);
    expect(saved).deep.equal({
      description: 'Updated',
      trigger_config: {
        labels_all: ['ready'],
        filter_conditions: {
          draft: false,
          extra: { match: true },
          gitlab_project_id: [234, 567],
        },
      },
    });
    el.remove();
    const detail = await mount('?tab=setup');
    await waitUntil(() => !!q(detail, '[data-flow-details]'));
    expect(text(q(detail, '[data-flow-details]'))).contains(
      'GitLab project IDs 234, 567'
    );
    detail.remove();
    const again = await mount('?edit=true');
    await waitUntil(
      () => !!q(again, 'preloop-flow-form')?.shadowRoot?.querySelector(filter)
    );
    expect(
      (q(q(again, 'preloop-flow-form')!, filter) as HTMLTextAreaElement).value
    ).equal('234, 567');
  });

  it('calls out removal of the final restriction before clearing it on save', async () => {
    let saved: unknown;
    const config = { gitlab_project_id: 123 };
    fetch = stubApi({
      flow: { ...tracked, trigger_config: config },
      trackers: [gitlab],
      preview: () =>
        json({
          ...REVIEW,
          changes: [
            {
              field: 'trigger_config',
              before: config,
              after: null,
              kind: 'changed',
            },
          ],
        }),
      save: (init) => {
        saved = JSON.parse(String(init.body));
        return json({ ...tracked, trigger_config: null, revision: 5 });
      },
    });
    const el = await mount('?edit=true');
    await waitUntil(
      () => !!q(el, 'preloop-flow-form')?.shadowRoot?.querySelector(filter)
    );
    const form = q(el, 'preloop-flow-form')!;
    const field = q(form, filter) as HTMLTextAreaElement;
    field.value = '';
    field.dispatchEvent(new CustomEvent('sl-input'));
    q(form, 'sl-button[type=submit]')!.click();
    await waitUntil(() => !!q(el, '[data-edit-step="2"] .gitlab-projects'));
    expect(text(q(el, '[data-edit-step="2"]'))).contains(
      'removes the GitLab project ID filter'
    );
    expect(saved).undefined;
    q(el, '[data-testid=edit-save]')!.click();
    await waitUntil(() => !!q(el, '[data-edit-step="3"]'));
    expect(saved).deep.equal({ trigger_config: null });
  });

  it('keeps the ID draft through a stale comparison and a refused save', async () => {
    let revision = 4;
    const writes: unknown[] = [];
    fetch = stubApi({
      trackers: [gitlab],
      flow: () =>
        json({
          ...tracked,
          revision,
          trigger_config: { gitlab_project_id: 123 },
        }),
      preview: (init) =>
        new Headers(init.headers).get('If-Match') !== `"${revision}"`
          ? json({}, 412)
          : json({
              ...REVIEW,
              revision,
              changes: [
                {
                  field: 'trigger_config.gitlab_project_id',
                  before: 123,
                  after: 456,
                  kind: 'changed',
                },
              ],
            }),
      save: (init) => {
        writes.push(JSON.parse(String(init.body)));
        return json({ detail: 'Could not save.' }, 422);
      },
    });
    const el = await mount('?edit=true');
    await waitUntil(
      () => !!q(el, 'preloop-flow-form')?.shadowRoot?.querySelector(filter)
    );
    const form = q(el, 'preloop-flow-form')!;
    const input = q(form, filter) as HTMLTextAreaElement;
    input.value = '456';
    input.dispatchEvent(new CustomEvent('sl-input'));
    revision = 5;
    q(form, 'sl-button[type=submit]')!.click();
    await waitUntil(
      () =>
        !!q(el, 'flow-edit-review')?.shadowRoot?.querySelector(
          '[data-testid=edit-stale]'
        )
    );
    expect(writes).empty;
    const review = q(el, 'flow-edit-review')!;
    q(review, 'sl-button')!.click();
    await waitUntil(() => text(q(el, '[data-edit-step="2"]')).includes('456'));
    q(el, '[data-testid=edit-save]')!.click();
    await waitUntil(() => !!q(review, '[data-testid=edit-error]'));
    expect(writes).deep.equal([{ trigger_config: { gitlab_project_id: 456 } }]);
    q(el, '[data-edit-step="2"] sl-button')!.click();
    await el.updateComplete;
    expect((q(form, filter) as HTMLTextAreaElement).value).equal('456');
    expect(q(el, '[data-edit-step="3"]')).null;
  });

  async function continueFrom(el: FlowView, draft: Record<string, unknown>) {
    await waitUntil(() => q(el, 'preloop-flow-form'));
    const form = q(el, 'preloop-flow-form')!;
    let saved = false;
    form.dispatchEvent(
      new CustomEvent('flow-submit', {
        detail: {
          flow: draft,
          markSaved: () => (saved = true),
          waitUntil: () => undefined,
        },
        bubbles: true,
        composed: true,
      })
    );
    await el.updateComplete;
    return () => saved;
  }

  it('reviews and saves only the edited spend limit on a GitLab flow', async () => {
    const flow = {
      ...tracked,
      max_budget: 50,
      agent_config: { limits: { max_usd: 50, max_turns: 20 } },
    };
    const previews: unknown[] = [];
    const writes: unknown[] = [];
    fetch = stubApi({
      flow,
      trackers: [gitlab],
      preview: (init) => {
        previews.push(JSON.parse(String(init.body)).changes);
        return json({
          ...REVIEW,
          changes: [
            { field: 'max_budget', before: 50, after: 0.7, kind: 'changed' },
          ],
        });
      },
      save: (init) => {
        writes.push(JSON.parse(String(init.body)));
        return json({ ...flow, max_budget: 0.7, revision: 5 });
      },
    });
    const el = await mount('?edit=true');
    const form = await classicForm(el);
    change(form, '[data-field=max_budget]', '0.70');
    await form.updateComplete;
    q(form, 'sl-button[type=submit]')!.click();
    await waitUntil(
      () =>
        !!q(el, 'flow-edit-review')?.shadowRoot?.querySelector(
          '[data-testid=edit-changes]'
        )
    );
    expect(text(q(q(el, 'flow-edit-review')!, '[data-testid=edit-changes]')))
      .contains('Spend limit')
      .and.contains('0.7');
    expect(writes).empty;
    q(el, '[data-testid=edit-save]')!.click();
    await waitUntil(() => !!q(el, '[data-edit-step="3"]'));
    const draft = { max_budget: 0.7 };
    expect(previews).deep.equal([draft, draft]);
    expect(writes).deep.equal([draft]);
  });

  it('omits untouched checkout defaults, keeps Access out of Edit and blocks a no-op', async () => {
    let sent: Record<string, unknown> = {};
    fetch = stubApi({
      flow: {
        ...FLOW,
        git_clone_config: { enabled: false, ci_project_selection: false },
      },
      preview: (init) => {
        sent = JSON.parse(String(init.body)).changes;
        return json({ ...REVIEW, changes: [] });
      },
    });
    const el = await mount('?edit=true');
    await continueFrom(el, {
      git_clone_config: { enabled: false, ci_project_selection: false },
    });
    await waitUntil(() => (el as any).editReview);
    expect(sent).to.deep.equal({});
    expect(q(el, 'flow-governance-card, flow-review-grant')).to.equal(null);
    expect((q(el, '[data-testid=edit-save]') as any).disabled).to.equal(true);
    expect(
      text(q(q(el, 'flow-edit-review')!, '[data-testid=edit-no-changes]'))
    ).to.contain('Nothing changed');
  });

  it('keeps the fields and continues once after renewal', async () => {
    let release!: () => void;
    const preview = sinon.stub().returns(json(REVIEW));
    const api: Api = { preview };
    fetch = stubApi(api);
    const el = await mount('?edit=true');
    const form = await classicForm(el);
    change(form, '[data-field=name]', 'Pending edit');
    api.profileReady = new Promise((resolve) => (release = resolve));
    invalidateUserProfileCache();
    const renewed = getUserProfile();
    const submit = q(form, 'sl-button[type=submit]')!;
    submit.click();
    await nextFrame();
    release();
    expect(preview.callCount).to.equal(0);
    await renewed;
    await waitUntil(() => el['editReview']);
    expect(form.isConnected && form.isDirty).true;
    expect(form.flow.name).to.equal('Pending edit');
    expect(preview.callCount).to.equal(1);
  });

  async function regrantClassicEdit(reply: Response): Promise<{
    el: FlowView;
    original: PreloopFlowForm;
    fresh: PreloopFlowForm | null;
  }> {
    resetConsolePreferencesForTest();
    const api: Api = {
      preference: 'failed',
      flow: { ...FLOW, account_id: 'a' },
    };
    fetch = stubApi(api);
    await setConsoleFramesAvailable(true);
    expect(isNewConsole()).false;

    const sandbox = sinon.createSandbox();
    try {
      // Profile publication starts the load. The form establishes its clean
      // snapshot only after its own reference data and first render.
      const loads = sandbox.spy(
        FlowView.prototype as unknown as {
          loadFlowData: FlowView['loadFlowData'];
        },
        'loadFlowData'
      );
      const references = sandbox.spy(
        PreloopFlowForm.prototype,
        'loadReferenceData'
      );
      const el = await mount('?edit=true');
      const form = (): PreloopFlowForm | null =>
        el.shadowRoot!.querySelector<PreloopFlowForm>('preloop-flow-form');
      const loadedForm = async (
        load: Promise<void>
      ): Promise<PreloopFlowForm | null> => {
        await load;
        await el.updateComplete;
        const editor = form();
        if (editor) {
          expect(references.lastCall.thisValue).to.equal(editor);
          await references.lastCall.returnValue;
          await editor.updateComplete;
          expect(q(editor, '[data-field=name]')).to.exist;
        }
        return editor;
      };

      await getUserProfile();
      const original = (await loadedForm(loads.firstCall.returnValue))!;
      expect(original).to.exist;
      expect(original.flow.revision).to.equal(FLOW.revision);
      change(original, '[data-field=name]', 'Discard on withdrawal');
      expect(original.isDirty).true;
      api.permissions = ['view_flows'];
      invalidateUserProfileCache();
      await getUserProfile();
      await el.updateComplete;
      expect(original.isConnected).false;
      expect(form()).null;

      // The view-only check cannot supply the editor, even for the same flow.
      let release!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => (release = resolve));
      api.flow = () => pending;
      api.permissions = ['view_flows', 'edit_flows'];
      invalidateUserProfileCache();
      await getUserProfile();
      await el.updateComplete;
      const whilePending = form();
      release(reply);
      const reads = fetch
        .getCalls()
        .filter(
          ({ args }) =>
            (args[1]?.method ?? 'GET') === 'GET' &&
            new URL(args[0], location.origin).pathname ===
              '/api/v1/flows/flow-1'
        );
      expect(reads).to.have.length(3);
      const [, viewOnly, regranted] = reads;
      expect(viewOnly.args[1].signal.aborted).true;
      expect(regranted.args[1].signal).to.be.instanceOf(AbortSignal);
      expect(regranted.args[1].signal.aborted).false;
      expect(whilePending).null;
      const fresh = await loadedForm(loads.thirdCall.returnValue);
      expect(fetch.getCalls().some(({ args }) => args[1]?.method === 'PUT'))
        .false;
      return { el, original, fresh };
    } finally {
      sandbox.restore();
    }
  }

  it('starts fresh after edit returns without a preference service', async () => {
    const { original, fresh } = await regrantClassicEdit(
      json({ ...FLOW, account_id: 'a', revision: 5 })
    );
    expect(fresh).to.exist;
    expect(fresh).not.to.equal(original);
    expect(fresh!.flow.id).to.equal(FLOW.id);
    expect(fresh!.flow.account_id).to.equal('a');
    expect(fresh!.flow.name).to.equal(FLOW.name);
    expect(fresh!.flow.revision).to.equal(5);
    expect(fresh!.isDirty).false;
  });

  it('keeps Classic editing closed when the fresh flow has no account', async () => {
    const { el, fresh } = await regrantClassicEdit(
      json({ ...FLOW, revision: 5 })
    );
    expect(fresh).null;
    expect(text(q(el, '[data-flow-load-error]'))).to.contain(
      'outside your access'
    );
  });

  it('keeps Classic editing closed when the fresh read is refused', async () => {
    const { el, fresh } = await regrantClassicEdit(json({}, 403));
    expect(fresh).null;
    expect(text(q(el, '[data-flow-load-error]'))).to.contain(
      'outside your access'
    );
  });

  it('does not save the next draft with a canceled review button', async () => {
    fetch = stubApi({
      preview: () => json(REVIEW),
      save: () => json({ ...FLOW, revision: 5 }),
    });
    const el = await mount('?edit=true');
    await continueFrom(el, { prompt_template: 'Earlier draft.' });
    await waitUntil(() => el['editReview']);
    const held = q(el, '[data-testid=edit-save]')!;
    q(el, '[data-edit-step="2"] sl-button')!.click();
    await el.updateComplete;
    const marked = await continueFrom(el, {
      prompt_template: 'Review carefully.',
    });
    await waitUntil(() => el['editReview']);
    held.click();
    await nextFrame();
    expect(fetch.getCalls().some(({ args }) => args[1]?.method === 'PUT'))
      .false;
    q(el, '[data-testid=edit-save]')!.click();
    await waitUntil(marked);
  });

  for (const change of ['same reader', 'edit regrant']) {
    it(`keeps the final comparison bound to the same grant on ${change}`, async () => {
      let finish!: (response: Response) => void;
      let previews = 0;
      const permissions = ['view_flows', 'edit_flows'];
      const api: Api = {
        permissions,
        preview: () =>
          ++previews === 1
            ? json(REVIEW)
            : new Promise<Response>((resolve) => (finish = resolve)),
        save: () => json({ ...FLOW, revision: 5 }),
      };
      fetch = stubApi(api);
      const cache = new ConsoleReadCache({
        account: 'a',
        effectivePerson: 'p',
        person: 'p',
        scope: 'test',
        accessRevision: 'one',
      });
      setConsoleSession({ enabled: true, permissions, cache });
      try {
        const el = await mount('?edit=true');
        const marked = await continueFrom(el, {
          prompt_template: 'Review carefully.',
        });
        await waitUntil(() => el['editReview']);
        const saving = sinon.spy(
          el as unknown as { saveEdit(): Promise<void> },
          'saveEdit'
        );
        q(el, '[data-testid=edit-save]')!.click();
        await waitUntil(() => previews === 2);
        if (change === 'edit regrant') {
          // Neither a navigation change nor a new cache is required to lose edit.
          api.permissions = ['view_flows'];
          invalidateUserProfileCache();
          await getUserProfile();
          api.permissions = permissions;
        }
        invalidateUserProfileCache();
        const profile = await getUserProfile();
        if (change === 'same reader')
          setConsoleSession({
            enabled: true,
            permissions: profile.permissions!,
            cache,
          });
        finish(json(REVIEW));
        await saving.firstCall.returnValue;
        expect(
          fetch.getCalls().filter(({ args }) => args[1]?.method === 'PUT')
        ).to.have.length(change === 'same reader' ? 1 : 0);
        expect(marked()).to.equal(change === 'same reader');
      } finally {
        setConsoleSession(null);
      }
    });
  }

  it('rechecks the editor after the final comparison', async () => {
    let finish!: (response: Response) => void;
    let previews = 0;
    const api: Api = {
      preview: () =>
        ++previews === 1
          ? json(REVIEW)
          : new Promise<Response>((resolve) => (finish = resolve)),
      save: () => json({}, 409),
    };
    fetch = stubApi(api);
    const el = await mount('?edit=true');
    await continueFrom(el, { prompt_template: 'Review carefully.' });
    await waitUntil(() => el['editReview']);
    q(el, '[data-testid=edit-save]')!.click();
    await waitUntil(() => previews === 2);
    api.permissions = ['view_flows'];
    invalidateUserProfileCache();
    await getUserProfile();
    finish(json(REVIEW));
    await nextFrame();
    expect(fetch.getCalls().some(({ args }) => args[1]?.method === 'PUT')).to.be
      .false;
  });

  it('does not claim a later edit as the revision saved', async () => {
    let revision = 4;
    fetch = stubApi({
      flow: () => json({ ...FLOW, revision }),
      preview: () => json(REVIEW),
      save: () => {
        revision = 6;
        return json({ ...FLOW, revision: 5 });
      },
    });
    const el = await mount('?edit=true');
    await continueFrom(el, { prompt_template: 'Review carefully.' });
    await waitUntil(() => (el as any).editReview);
    q(el, '[data-testid=edit-save]')!.click();
    await waitUntil(() => (el as any).editStep === 3);
    expect(text(q(el, '[data-edit-step="3"] h2'))).to.include('revision 5');
  });

  it('submits the real untouched form and keeps an unrelated edit sparse', async () => {
    const requests: Record<string, unknown>[] = [];
    fetch = stubApi({
      flow: {
        ...FLOW,
        description: 'Review all changes',
        allowed_mcp_servers: ['custom'],
        git_clone_config: {
          enabled: false,
          ci_project_selection: false,
          repositories: [{ repository_url: 'https://example.com/maintained' }],
        },
      },
      preview: (init) => {
        requests.push(JSON.parse(String(init.body)).changes);
        return json({ ...REVIEW, changes: [] });
      },
    });
    const el = await mount('?edit=true');
    await waitUntil(() => !!(q(el, 'preloop-flow-form') as any)?.formSnapshot);
    const form = q(el, 'preloop-flow-form') as any;
    await form.handleFormSubmit(new Event('submit'));
    await waitUntil(() => requests.length === 1);
    expect(requests[0]).to.deep.equal({});
    q(el, '[data-edit-step="2"] sl-button')!.click();
    await el.updateComplete;
    form.flow.description = 'Review new changes';
    await form.handleFormSubmit(new Event('submit'));
    await waitUntil(() => requests.length === 2);
    expect(requests[1]).to.deep.equal({ description: 'Review new changes' });
  });

  it('discards a late review and draft when the identity is replaced', async () => {
    const cache = new ConsoleReadCache({
      person: 'p',
      effectivePerson: 'p',
      account: 'a',
      scope: 's',
      accessRevision: '1',
    });
    setConsoleSession({
      enabled: true,
      permissions: ['view_flows', 'edit_flows'],
      cache,
    });
    let resolve!: (value: Response) => void;
    const pending = new Promise<Response>((done) => (resolve = done));
    fetch = stubApi({ preview: () => pending });
    const el = await mount('?edit=true');
    await continueFrom(el, { description: 'New' });
    setConsoleSession(null);
    resolve(json(REVIEW));
    await el.updateComplete;
    expect(q(el, 'flow-edit-review,preloop-flow-form')).to.equal(null);
    expect((el as any).editDraft).to.equal(null);
  });

  it('reviews the draft before saving and reads the revision back', async () => {
    const previews: RequestInit[] = [];
    const saves: RequestInit[] = [];
    let revision = 4;
    fetch = stubApi({
      flow: () => json({ ...FLOW, revision }),
      preview: (init) => {
        previews.push(init);
        return json(REVIEW);
      },
      save: (init) => {
        saves.push(init);
        revision = 5;
        return json({ ...FLOW, revision: 5 });
      },
    });
    const el = await mount('?edit=true');
    expect(text(q(el, 'h1'))).to.equal('Edit flow');
    expect(text(q(el, '.flow-steps li[aria-current="step"]'))).to.contain(
      'Change'
    );
    await waitUntil(() => q(el, 'preloop-flow-form'));
    expect((q(el, 'preloop-flow-form') as any).submitLabel).to.equal(
      'Continue'
    );
    const wasSaved = await continueFrom(el, {
      prompt_template: 'Review carefully.',
    });
    expect(q(el, '[data-edit-step="1"]')!.hidden).to.equal(true);
    await waitUntil(() => (el as any).editReview);
    await el.updateComplete;
    expect(previews).to.have.length(1);
    expect(new Headers(previews[0]!.headers).get('If-Match')).to.equal('"4"');
    expect(saves).to.have.length(0);
    const review = q(el, 'flow-edit-review')!;
    await (review as any).updateComplete;
    expect(
      text(review.shadowRoot!.querySelector('[data-testid="edit-changes"]'))
    ).to.contain('Review carefully.');
    const save = q(el, '[data-testid="edit-save"]') as any;
    expect(save.disabled).to.equal(false);
    save.click();
    await waitUntil(() => (el as any).editStep === 3);
    await el.updateComplete;
    expect(new Headers(saves[0]!.headers).get('If-Match')).to.equal('"4"');
    expect(JSON.parse(String(saves[0]!.body))).to.deep.equal(
      JSON.parse(String(previews[0]!.body)).changes
    );
    expect(wasSaved()).to.equal(true);
    expect(text(q(el, '[data-edit-step="3"] h2'))).to.equal(
      'Saved as revision 5.'
    );
    expect(text(q(el, '[data-testid="edit-waiting"]'))).to.contain(
      'No matching event yet.'
    );
  });

  it('requires a new confirmation when access changes at the same revision', async () => {
    let calls = 0;
    let writes = 0;
    fetch = stubApi({
      preview: () =>
        json(
          ++calls === 1 ? REVIEW : { ...REVIEW, unknowns: ['Access changed'] }
        ),
      save: () => {
        writes++;
        return json(FLOW);
      },
    });
    const el = await mount('?edit=true');
    await continueFrom(el, { prompt_template: 'draft' });
    await waitUntil(() => (el as any).editReview);
    q(el, '[data-testid="edit-save"]')!.click();
    await waitUntil(() => (el as any).editChanged);
    expect(writes).to.equal(0);
    expect(text(q(el, '[data-edit-step="2"]'))).to.include(
      'Review the new comparison'
    );
    q(el, '[data-testid="edit-save"]')!.click();
    await waitUntil(() => (el as any).editStep === 3);
    expect(writes).to.equal(1);
  });

  it('refuses to save a stale draft and compares again with the latest revision', async () => {
    const previews: RequestInit[] = [];
    let current = 4;
    fetch = stubApi({
      flow: () => json({ ...FLOW, revision: current }),
      preview: (init) => {
        previews.push(init);
        const sent = new Headers(init.headers).get('If-Match');
        return sent === `"${current}"`
          ? json({ ...REVIEW, revision: current })
          : json({ detail: 'Precondition failed' }, 412, {
              ETag: `"${current}"`,
            });
      },
      save: () => json({}, 500),
    });
    const el = await mount('?edit=true');
    await waitUntil(() => q(el, 'preloop-flow-form'));
    current = 6; // someone else saved meanwhile
    await continueFrom(el, { ai_model_id: 'model-2' });
    await waitUntil(() => (el as any).editStale);
    await el.updateComplete;
    const review = q(el, 'flow-edit-review')!;
    await (review as any).updateComplete;
    expect(
      text(review.shadowRoot!.querySelector('[data-testid="edit-stale"]'))
    ).to.contain('Flow changed. Compare again.');
    expect((q(el, '[data-testid="edit-save"]') as any).disabled).to.equal(true);
    review.dispatchEvent(
      new CustomEvent('flow-compare-again', { bubbles: true, composed: true })
    );
    await waitUntil(() => (el as any).editReview?.revision === 6);
    await el.updateComplete;
    expect(
      new Headers(previews[previews.length - 1]!.headers).get('If-Match')
    ).to.equal('"6"');
    expect((q(el, '[data-testid="edit-save"]') as any).disabled).to.equal(
      false
    );
  });

  it('goes back to the same draft and moves focus to each step', async () => {
    fetch = stubApi({ preview: () => json(REVIEW) });
    const el = await mount('?edit=true');
    await continueFrom(el, { prompt_template: 'x' });
    await waitUntil(() => (el as any).editReview);
    await el.updateComplete;
    expect(
      el.shadowRoot!.activeElement?.classList.contains('edit-step-title')
    ).to.equal(true);
    const back = [
      ...el.shadowRoot!.querySelectorAll('.edit-foot sl-button'),
    ].find((b) => text(b) === 'Back') as HTMLElement;
    back.click();
    await el.updateComplete;
    expect(q(el, '[data-edit-step="1"]')!.hidden).to.equal(false);
    expect(el.shadowRoot!.activeElement).to.equal(q(el, 'preloop-flow-form'));
    expect(q(el, 'preloop-flow-form')).to.exist;
  });

  it('keeps Save disabled when the server refuses the draft', async () => {
    fetch = stubApi({
      preview: () =>
        json({ detail: 'Choose a model available on this runner.' }, 422),
    });
    const el = await mount('?edit=true');
    await continueFrom(el, { ai_model_id: 'missing' });
    await waitUntil(() => (el as any).editError);
    await el.updateComplete;
    const review = q(el, 'flow-edit-review')!;
    await (review as any).updateComplete;
    expect(
      text(review.shadowRoot!.querySelector('[data-testid="edit-error"]'))
    ).to.contain('Choose a model available on this runner.');
    expect((q(el, '[data-testid="edit-save"]') as any).disabled).to.equal(true);
  });
});
