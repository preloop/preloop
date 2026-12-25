import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  openRunPresetDialog,
  resetRunPresetDialogForTests,
} from '../../components/run-preset-dialog';
import { Router } from '../../router';
import './trackers-view';
import './tracker-detail-view';
import { trackerRoute } from '../../console-loading';
import './tracker-work';
import '../../components/add-tracker-modal';
import { callerPath, readDetail, root, safeSubject } from './tracker-work-data';
import type { AddTrackerModal } from '../../components/add-tracker-modal';
import { trackerName } from './tracker-work';
import type { TrackerWork } from './tracker-work';

describe('Tracker work in the new console', () => {
  const start = location.href;
  let cache: ConsoleReadCache;
  let request: sinon.SinonStub;
  const rows = Array.from({ length: 50 }, (_, i) => ({
    id: 'tracker-' + i,
    name: 'Example',
    tracker_type: 'github',
    state: 'pending',
    projects: 1,
    oauth_installation_id: String(i).padStart(8, '0'),
  }));
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  const enable = (permissions: string[] | null = null) =>
    setConsoleSession({ enabled: true, cache, permissions });
  const button = (node: Element, text: string) =>
    Array.from(node.shadowRoot!.querySelectorAll('button')).find(
      (b) => b.textContent?.trim() === text
    );
  const issue = {
    id: 'subject',
    tracker_id: 'example',
    tracker: 'Tracker',
    key: '#3',
    title: 'Review',
    project: 'api',
    project_id: 'repository',
    description: '<img src=x onerror=alert(1)>',
    status: 'open',
    external_url: 'javascript:void(0)',
  };

  beforeEach(() => {
    history.replaceState({}, '', root);
    localStorage.setItem('accessToken', 'synthetic');
    cache = new ConsoleReadCache({
      person: 'viewer',
      effectivePerson: 'viewer',
      account: 'example',
      scope: 'read',
      accessRevision: '1',
    });
    enable();
    request = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = new URL(String(input), location.origin);
        if (url.pathname.endsWith('/issues/subject')) return json(issue);
        if (url.searchParams.has('count'))
          return json({ matched: 102, total: 110 });
        if (url.pathname.endsWith('/work/trackers'))
          return json({ items: rows, nextCursor: '50' });
        return json({});
      });
  });
  afterEach(() => {
    resetConfirmDialogForTests();
    resetRunPresetDialogForTests();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
    history.replaceState({}, '', start);
    sinon.restore();
  });

  it('scopes the opt-in table, counts separately and mounts only visible rows', async () => {
    enable(['view_trackers']);
    const page = await fixture<TrackerWork>(
      html`<tracker-work></tracker-work>`
    );
    const list = () =>
      page.shadowRoot!.querySelector('console-windowed-list')?.shadowRoot;
    await waitUntil(() => !!list()?.querySelector('tracker-work-line'));
    expect(list()!.querySelectorAll('tracker-work-line').length).to.be.lessThan(
      50
    );
    const reads = request.getCalls().map((c) => String(c.args[0]));
    expect(reads.some((url) => url.includes('limit=50&cursor=0'))).to.be.true;
    expect(reads.some((url) => url.includes('count=true'))).to.be.true;
    const line = list()!.querySelector('tracker-work-line')!;
    expect(line.shadowRoot!.textContent).to.contain('00000000');
    line.shadowRoot!.querySelector('button')!.click();
    await waitUntil(() => !!line.shadowRoot!.querySelector('.expanded'));
    expect(line.shadowRoot!.textContent).not.to.contain('Disconnect');
    expect(page.shadowRoot!.querySelector('#connect')).to.equal(null);
    cache.dispose();
    await page.updateComplete;
    expect(list()).to.be.undefined;
  });

  const draft = {
    revision: 'one',
    mode: 'run',
    flow_name: 'Review',
    flow_id: 'flow',
    target: 'API',
    sign_in: 'Installation',
    runner: 'Default pool',
    model: 'Default',
    samples: [
      { action: 'Read issue', outcome: 'allowed', rule: 'Project access' },
      {
        action: 'Post comment',
        outcome: 'approval_required',
        rule: 'External changes',
        workflow: 'Project owners',
      },
    ],
  };
  const preset = {
    presetSlug: 'issue-triage-assistant' as const,
    target: { kind: 'issue' as const, issue_id: 'subject' },
    trackers: ['example'],
    issueKey: 'API',
  };
  const dialog = () => document.querySelector('run-preset-dialog')!.shadowRoot!;
  const confirm = () =>
    dialog().querySelector<HTMLElement>('[data-testid=run-preset-confirm]');

  it('shows the held sample and rechecks the exact draft before dispatch', async () => {
    request.callsFake(async () => json(draft));
    await openRunPresetDialog(preset);
    await waitUntil(() => !!confirm());
    expect(dialog().textContent).to.contain('Held');
    expect(dialog().textContent).to.contain('Project owners');
    expect(dialog().textContent).to.contain('Cannot tell yet');
    request.callsFake(async () =>
      json({
        ...draft,
        revision: 'two',
        samples: [
          {
            action: 'Post comment',
            outcome: 'blocked',
            rule: 'Outside flow tools',
          },
        ],
      })
    );
    confirm()!.click();
    await waitUntil(() => dialog().textContent!.includes('Access changed'));
    expect(dialog().textContent).to.contain('Refused');
    expect(dialog().textContent).not.to.contain('Project owners');
    request.callsFake(async () => json({}, 403));
    confirm()!.click();
    await waitUntil(() => !confirm());
    expect(dialog().textContent).not.to.contain('Outside flow tools');
    expect(
      request
        .getCalls()
        .filter((c) => String(c.args[0]).includes('/api/v1/'))
        .every((c) =>
          String(c.args[0]).endsWith('/work/trackers/preset-preview')
        )
    ).to.be.true;
  });

  it('discards late results after changing the target or losing the account', async () => {
    let finish!: (response: Response) => void;
    request.callsFake((url: string) =>
      String(url).endsWith('/preset-preview')
        ? new Promise<Response>((resolve) => (finish = resolve))
        : Promise.resolve(json({}))
    );
    const first = openRunPresetDialog(preset);
    await waitUntil(() => !!finish);
    request.callsFake(async () => json({ ...draft, flow_name: 'New flow' }));
    await openRunPresetDialog({
      ...preset,
      issueKey: 'Next',
      target: { kind: 'issue', issue_id: 'next' },
    });
    finish(json({ ...draft, flow_name: 'Old flow' }));
    await first;
    expect(dialog().textContent).not.to.contain('Old flow');
    expect(dialog().textContent).to.contain('New flow');
    cache.dispose();
    await waitUntil(() => !dialog().textContent?.includes('Project owners'));
    expect(confirm()).to.be.null;
  });

  it('requires an unchanged preview and an explicit click for a first run', async () => {
    const dispatch = sinon.spy();
    request.callsFake(async (url: string, init: RequestInit) => {
      if (String(url).endsWith('/flows/run-preset')) {
        dispatch(JSON.parse(String(init.body)));
        return json({});
      }
      return json({ ...draft, mode: 'create', flow_id: null });
    });
    await openRunPresetDialog(preset);
    await waitUntil(() => !!confirm());
    expect(dialog().textContent).to.contain('proposed flow');
    expect(dispatch.called).to.be.false;
    confirm()!.click();
    await waitUntil(() => dialog().textContent!.includes('No run receipt'));
    expect(
      request
        .getCalls()
        .filter((c) => String(c.args[0]).endsWith('/preset-preview'))
    ).to.have.length(2);
    expect(
      dispatch.calledOnceWith({
        preset_slug: preset.presetSlug,
        target: preset.target,
        confirm_create: true,
      })
    ).to.be.true;
    expect(confirm()).to.be.null;
  });

  it('withholds dispatch when managed sign-in is unavailable', async () => {
    request.callsFake(async () =>
      json({ ...draft, authorization: 'unavailable' })
    );
    await openRunPresetDialog(preset);
    await waitUntil(() =>
      dialog().textContent!.includes('Managed sign-in unavailable')
    );
    expect(confirm()).to.be.null;
  });

  it('keeps the existing probe for classic preset entry', async () => {
    setConsoleSession({ enabled: false, cache, permissions: null });
    request.callsFake(async () => json({ flow_id: 'flow', flow_name: 'Old' }));
    await openRunPresetDialog({ ...preset, trackers: undefined });
    expect(request.firstCall.args[0]).to.contain('/flows/run-preset');
    expect(JSON.parse(request.firstCall.args[1].body).confirm_create).to.equal(
      false
    );
    expect(dialog().textContent).not.to.contain('What this allows');
  });

  it('offers reconnect if sign-in failed even after verified hook delivery', async () => {
    request.callsFake(async (url: string) =>
      String(url).includes('count=true')
        ? json({ total: 1, matched: 1 })
        : json({
            items: [
              {
                ...rows[0],
                state: 'verified',
                verified: 1,
                is_valid: false,
                last_validation: '2026-01-01',
                authorization_state: 'reconnect_required',
                auth_type: 'managed_oauth',
              },
            ],
          })
    );
    const page = await fixture<TrackerWork>(
      html`<tracker-work tracker="example" page="tracker"></tracker-work>`
    );
    await waitUntil(() => !!button(page, 'Reconnect'));
    expect(page.shadowRoot!.textContent).to.contain('Connection read failed');
    expect(page.shadowRoot!.textContent).to.contain('Hooks: 1 of 1 verified');
    expect(button(page, 'Sync now')).to.be.undefined;
  });

  it('counts the connection scope in the singular for one and plural otherwise', async () => {
    history.replaceState({}, '', root + '/example?tab=connection');
    let scope = {
      organization_include: 1,
      project_include: 1,
      project_exclude: 1,
    };
    let projects = 1;
    request.callsFake(async (url: string) =>
      String(url).includes('count=true')
        ? json({ total: 1, matched: 1 })
        : json({ items: [{ ...rows[0], projects, scope }] })
    );
    const text = async () => {
      const page = await fixture<TrackerWork>(
        html`<tracker-work tracker="example" page="tracker"></tracker-work>`
      );
      await waitUntil(() => page.shadowRoot!.textContent!.includes('excluded'));
      return page.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    };
    const one = await text();
    expect(one).to.contain('1 organization · 1 selected project · 1 excluded');
    expect(one).to.contain('1 project ·');
    expect(one).not.to.match(
      /\b1 (organizations|projects|selected projects)\b/
    );
    scope = { organization_include: 0, project_include: 0, project_exclude: 0 };
    projects = 0;
    cache.dispose();
    cache = new ConsoleReadCache({
      person: 'viewer',
      effectivePerson: 'viewer',
      account: 'example',
      scope: 'read',
      accessRevision: '2',
    });
    enable();
    const none = await text();
    expect(none).to.contain(
      '0 organizations · No repositories selected · 0 excluded'
    );
    expect(none).to.contain('0 projects ·');
    scope = { organization_include: 3, project_include: 2, project_exclude: 4 };
    projects = 12;
    cache.dispose();
    cache = new ConsoleReadCache({
      person: 'viewer',
      effectivePerson: 'viewer',
      account: 'example',
      scope: 'read',
      accessRevision: '3',
    });
    enable();
    const many = await text();
    expect(many).to.contain(
      '3 organizations · 2 selected projects · 4 excluded'
    );
    expect(many).to.contain('12 projects ·');
  });

  it('removes actions and tabs on unavailable trackers, even after a cached hit', async () => {
    history.replaceState({}, '', root + '/example?tab=connection');
    await readDetail(cache, 'example', '').refresh;
    let refuse!: () => void;
    request.callsFake(
      async () =>
        new Promise((resolve) => {
          refuse = () => resolve(json({}, 404));
        })
    );
    const page = await fixture<TrackerWork>(
      html`<tracker-work tracker="example" page="tracker"></tracker-work>`
    );
    await waitUntil(() => document.title.includes('Example') && !!refuse);
    expect(!!page.shadowRoot!.querySelector('.page-tabs')).to.be.true;
    refuse();
    await waitUntil(() => !!page.shadowRoot!.querySelector('[role=alert]'));
    expect(!!page.shadowRoot!.querySelector('.page-tabs, .primary')).to.be
      .false;
    expect(button(page, 'Retry')).to.be.undefined;
    expect(document.title).to.contain('Tracker not found');
  });

  it('connects scoped hook totals, repository evidence and keyboard tabs', async () => {
    history.replaceState({}, '', root + '/example');
    request.callsFake(async (url: string) => {
      if (url.includes('count=true')) return json({ matched: 2, total: 2 });
      if (url.includes('projects=true'))
        return json({
          items: [
            {
              id: 'api',
              name: 'api',
              state: 'verified',
              delivered_at: '2026-01-01',
            },
            {
              id: 'web',
              name: 'web',
              state: 'registered',
              subscription: 'registered',
            },
          ],
        });
      return json({
        items: [{ ...rows[0], id: 'example', projects: 2, verified: 1 }],
      });
    });
    let ready = 0;
    const heard = () => ready++;
    document.addEventListener('console-view-heading-ready', heard);
    const page = await fixture<TrackerWork>(
      html`<tracker-work tracker="example" page="tracker"></tracker-work>`
    );
    const ui = page.shadowRoot!;
    const lines = () =>
      ui
        .querySelector('console-windowed-list')
        ?.shadowRoot?.querySelectorAll('tracker-work-line');
    await waitUntil(() => lines()?.length === 2);
    expect(ui.textContent).to.include('Hooks: 1 of 2 verified');
    expect(lines()![0].shadowRoot!.textContent).to.include(
      'Verified: event received'
    );
    expect(lines()![1].shadowRoot!.textContent).to.include(
      'Registered, no event received yet'
    );
    expect(document.title).to.contain('Example');
    // A full load tells the frame once that the title exists to focus.
    document.removeEventListener('console-view-heading-ready', heard);
    expect(ready).to.equal(1);
    const tabs = ui.querySelectorAll<HTMLElement>('[role=tab]');
    expect(tabs).to.have.length(4);
    tabs[0].focus();
    for (const [key, index] of [
      ['ArrowLeft', 3],
      ['Home', 0],
      ['ArrowRight', 1],
      ['End', 3],
    ] as const) {
      ui.activeElement!.dispatchEvent(
        new KeyboardEvent('keydown', { key, bubbles: true })
      );
      expect(ui.activeElement === tabs[index]).to.be.true;
    }
    cache.dispose();
    await page.updateComplete;
    expect(document.title).not.to.contain('Example');
    expect(!!ui.querySelector('.page-tabs')).to.be.false;
  });

  it('confirms impact, uses the legacy soft delete, then checks removal', async () => {
    history.replaceState({}, '', root + '/example?tab=connection');
    const deleted: string[] = [];
    const go = sinon.stub(Router, 'go');
    request.callsFake(async (url: string, init?: RequestInit) => {
      if (init?.method === 'DELETE') deleted.push(url);
      if (url.includes('count=true')) return json({ matched: 0, total: 0 });
      return json({
        items: [
          {
            ...rows[0],
            id: 'example',
            flows: [{ id: 'one', name: 'Review changes' }],
          },
        ],
      });
    });
    const page = await fixture<TrackerWork>(
      html`<tracker-work tracker="example" page="tracker"></tracker-work>`
    );
    await waitUntil(() => !!button(page, 'Disconnect'));
    const action = button(page, 'Disconnect')!;
    expect(action.matches('.plain:last-child')).to.be.true;
    action.click();
    const dialog = () => document.querySelector('confirm-dialog')?.shadowRoot;
    await waitUntil(() => !!dialog()?.querySelector('.detail'));
    expect(dialog()!.textContent).to.include('Review changes');
    expect(deleted).to.be.empty;
    dialog()!
      .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
      .click();
    await waitUntil(() => go.called);
    expect(deleted).to.have.length(1);
    expect(deleted[0]).to.match(/\/trackers\/example$/);
    expect(request.lastCall.args[0]).to.include(
      'tracker_id=example&count=true'
    );
  });

  it('does not disconnect after the identity changes during confirmation', async () => {
    history.replaceState({}, '', root + '/example?tab=connection');
    request.callsFake(async () =>
      json({ items: [{ ...rows[0], id: 'example', flows: [] }] })
    );
    const page = await fixture<TrackerWork>(
      html`<tracker-work tracker="example" page="tracker"></tracker-work>`
    );
    await waitUntil(() => !!button(page, 'Disconnect'));
    button(page, 'Disconnect')!.click();
    const confirm = () =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-testid=confirm-dialog-confirm]'
        );
    await waitUntil(() => !!confirm());
    setConsoleSession(null);
    await page.updateComplete;
    expect(!!confirm()).to.be.false;
    expect(!!button(page, 'Disconnect')).to.be.false;
    expect(request.getCalls().some((c) => c.args[1]?.method === 'DELETE')).to.be
      .false;
  });

  it('offers the repository of a Jira project to people who may set it', async () => {
    history.replaceState({}, '', root + '/example');
    request.callsFake(async (url: string) => {
      if (url.includes('count=true')) return json({ matched: 1, total: 1 });
      const row = { ...rows[0], id: 'example', tracker_type: 'jira' };
      return json({
        items: [
          !url.includes('projects=true')
            ? row
            : { ...row, id: 'app', name: 'APP', open_issues: 0 },
        ],
      });
    });
    const deep = (node: ParentNode): Element[] =>
      [...node.querySelectorAll('*')].flatMap((child) => [
        child,
        ...(child.shadowRoot ? deep(child.shadowRoot) : []),
      ]);
    const details = async () => {
      fixtureCleanup();
      const page = await fixture<TrackerWork>(
        html`<tracker-work tracker="example" page="tracker"></tracker-work>`
      );
      const all = () => deep(page.shadowRoot!);
      const toggle = () =>
        all().find(
          (node) => node.getAttribute('aria-label') === 'Details for APP'
        ) as HTMLElement | undefined;
      await waitUntil(() => !!toggle());
      toggle()!.click();
      await waitUntil(() =>
        all().some((node) => node.textContent?.trim() === 'Report policy')
      );
      return all;
    };
    const action = (nodes: Element[]) =>
      nodes.find((node) => node.getAttribute('data-action') === 'repository');

    let all = await details();
    (action(all()) as HTMLElement).click();
    await waitUntil(() =>
      all().some(
        (node) =>
          node.localName === 'jira-repository-binding' &&
          node.getAttribute('project-id') === 'app'
      )
    );
    enable(['view_trackers', 'view_projects', 'view_organizations']);
    all = await details();
    expect(action(all())).to.not.exist;
  });

  it('keeps the Jira signing secret out of the connection page', async () => {
    history.replaceState({}, '', root + '/example?tab=connection');
    request.callsFake(async (url: string) =>
      url.includes('/work/trackers')
        ? json({ items: [{ ...rows[0], id: 'example', tracker_type: 'jira' }] })
        : json({
            jira_manual_webhook: {
              url: 'https://example.com/webhook',
              secret: 'synthetic-value',
              events: ['update'],
            },
          })
    );
    const page = await fixture<TrackerWork>(
      html`<tracker-work tracker="example" page="tracker"></tracker-work>`
    );
    await waitUntil(() => !!button(page, 'Show Jira webhook setup'));
    button(page, 'Show Jira webhook setup')!.click();
    await waitUntil(() => !!button(page, 'Hide setup'));
    expect(page.shadowRoot!.textContent).not.to.include('synthetic-value');
    expect(button(page, 'Copy signing secret')).to.exist;
    cache.dispose();
    await page.updateComplete;
    expect(!!button(page, 'Copy signing secret')).to.be.false;
  });

  it('updates reused leaves for tabs and restores Projects on Back', async () => {
    history.replaceState({}, '', root + '/example');
    const view = await fixture<HTMLElement & { onAfterEnter(): void }>(
      html`<tracker-detail-view
        .location=${{ params: { trackerId: 'example' } }}
      ></tracker-detail-view>`
    );
    const selected = () =>
      view
        .shadowRoot!.querySelector('tracker-work')
        ?.shadowRoot?.querySelector('.page-tabs [aria-current=page]')
        ?.textContent?.trim();
    await waitUntil(() => selected() === 'Projects');
    for (const [tab, title] of [
      ['?tab=issues', 'Issues'],
      ['?tab=connection', 'Connection'],
      ['', 'Projects'],
    ]) {
      history.replaceState({}, '', root + '/example' + tab);
      view.onAfterEnter();
      await waitUntil(() => selected() === title);
    }
    expect(trackerRoute('/console/issues/compliance')?.heading).to.equal(
      'Issue compliance'
    );
    expect(trackerRoute('/console/trackers/one/issues/two')?.heading).to.equal(
      'Issue'
    );
    expect(trackerRoute('/console/flows')).to.equal(undefined);
  });

  it('switches trackers between list and cards from the toolbar and remembers it', async () => {
    localStorage.removeItem('preloop.trackers.view_mode');
    const mount = () =>
      fixture<TrackerWork>(html`<tracker-work page="trackers"></tracker-work>`);
    const lines = (view: TrackerWork) => [
      ...(view
        .shadowRoot!.querySelector('console-windowed-list')
        ?.shadowRoot?.querySelectorAll('tracker-work-line') ?? []),
    ];
    const shows = (view: TrackerWork, selector: string) =>
      lines(view).some((line) => line.shadowRoot?.querySelector(selector));
    const page = await mount();
    const root = page.shadowRoot!;
    await waitUntil(() => shows(page, '.row.tracker'));
    const toggle = (label: string) =>
      root.querySelector<HTMLButtonElement>(
        `[role="group"][aria-label="View"] button[data-view="${label}"]`
      );
    // Visible on the toolbar without opening Filters, like Flows.
    expect(toggle('list')?.getAttribute('aria-pressed')).to.equal('true');
    toggle('cards')!.click();
    await waitUntil(() => shows(page, '.row.tracker-card'));
    expect(toggle('cards')!.getAttribute('aria-pressed')).to.equal('true');
    expect(localStorage.getItem('preloop.trackers.view_mode')).to.equal(
      'cards'
    );
    const card = lines(page)
      .map((line) => line.shadowRoot?.querySelector('.row.tracker-card'))
      .find(Boolean)!;
    expect(card.textContent!.replace(/\s+/g, ' ')).to.contain('1 project');
    expect(card.textContent).not.to.contain('1 projects');
    expect(card.textContent).to.contain('Hooks: count unavailable');
    page.remove();
    const again = await mount();
    await waitUntil(() => shows(again, '.row.tracker-card'));
    localStorage.removeItem('preloop.trackers.view_mode');
  });

  it('names a missing tracker, links back and offers no retry', async () => {
    history.replaceState({}, '', root + '/gone');
    request.callsFake(async () =>
      json({ detail: 'Tracker unavailable.' }, 404)
    );
    const page = await fixture<TrackerWork>(
      html`<tracker-work tracker="gone" page="tracker"></tracker-work>`
    );
    const ui = page.shadowRoot!;
    await waitUntil(() => !!ui.querySelector('[role=alert]'));
    expect(ui.querySelector('h1')!.textContent).to.contain('Tracker not found');
    expect(ui.querySelector('[role=alert]')!.textContent).to.contain(
      'does not exist in this account'
    );
    const back = ui.querySelector<HTMLAnchorElement>('.missing a')!;
    expect(back.textContent).to.contain('Back to Trackers');
    expect(back.getAttribute('href')).to.equal(root);
    expect(button(page, 'Retry')).to.be.undefined;
    expect(!!ui.querySelector('.page-tabs, .primary')).to.be.false;
    expect(document.title).to.contain('Tracker not found');
    page.remove();
    // A server failure is different: retrying can help there.
    request.callsFake(async () => json({}, 503));
    const failed = await fixture<TrackerWork>(
      html`<tracker-work tracker="other" page="tracker"></tracker-work>`
    );
    await waitUntil(() => !!button(failed, 'Retry'));
    expect(failed.shadowRoot!.textContent).not.to.contain('Tracker not found');
  });

  it('says where row details go and keeps connection reads apart from hooks', async () => {
    request.callsFake(async (url: string) =>
      String(url).includes('count=true')
        ? json({ matched: 2, total: 2 })
        : json({
            items: [
              {
                ...rows[0],
                name: 'GitHub - example',
                projects: 44,
                verified: 0,
                is_valid: true,
                last_validation: '2026-01-01T00:00:00Z',
              },
              {
                ...rows[1],
                name: 'Example',
                state: 'verified',
                projects: 4,
                verified: 4,
                checked_at: '2026-01-01T00:00:00Z',
              },
            ],
          })
    );
    const page = await fixture<TrackerWork>(
      html`<tracker-work page="trackers"></tracker-work>`
    );
    const lines = () => [
      ...(page
        .shadowRoot!.querySelector('console-windowed-list')
        ?.shadowRoot?.querySelectorAll('tracker-work-line') ?? []),
    ];
    await waitUntil(() => lines().length === 2);
    const [first, second] = lines().map((line) => line.shadowRoot!);
    expect(first.querySelector('.name')!.textContent).to.equal(
      'GitHub - example'
    );
    expect(second.querySelector('.name')!.textContent).to.equal(
      'GitHub · Example'
    );
    const badge = (ui: ShadowRoot) => ui.querySelector('.summary sl-badge')!;
    expect(badge(first).getAttribute('variant')).to.equal('warning');
    expect(badge(first).querySelector('.short')!.textContent).to.equal(
      '0 of 44'
    );
    expect(badge(first).querySelector('.long')!.textContent).to.equal(
      'Hooks: 0 of 44 verified'
    );
    expect(badge(second).getAttribute('variant')).to.equal('success');
    first.querySelector<HTMLButtonElement>('button.plain')!.click();
    await waitUntil(() => !!first.querySelector('.expanded'));
    const details = first.querySelector('.expanded')!.textContent!;
    expect(details).to.contain('Connection read passed');
    expect(details).to.contain('Hooks not checked yet');
    expect(details).to.contain('No hook receipt yet');
    expect(details).not.to.contain('Last check passed');
    const open = first.querySelector<HTMLAnchorElement>('.actions a')!;
    expect(open.textContent!.trim()).to.equal('Open projects');
    expect(open.getAttribute('href')).to.equal(
      root + '/tracker-0?sort=attention'
    );
    expect(first.textContent).not.to.contain('Check hooks');
    // The list never checks hooks for a row on its own.
    expect(request.getCalls().some((c) => String(c.args[0]).includes('/hooks')))
      .to.be.false;
    const sort = page.shadowRoot!.querySelector('button[aria-label=Filters]');
    (sort as HTMLButtonElement).click();
    await page.updateComplete;
    const labels = [
      ...page.shadowRoot!.querySelectorAll<HTMLLabelElement>('label.inline'),
    ].map((label) => label.textContent!.replace(/\s+/g, ' ').trim());
    expect(labels.some((label) => label.startsWith('Sort'))).to.be.true;
    expect(labels.some((label) => label.startsWith('Synced since'))).to.be.true;
  });

  const previewHooks = (matched: number) => ({
    matched,
    name: 'Example',
    tracker_id: 'example',
    tracker_type: 'github',
    continuation: matched ? 'initial' : null,
  });
  const hookDialog = () => document.querySelector('confirm-dialog')?.shadowRoot;
  const confirmHooks = () =>
    hookDialog()?.querySelector<HTMLElement>(
      '[data-testid=confirm-dialog-confirm]'
    );

  it('opens projects unconfirmed first and checks only missing hooks after consent', async () => {
    history.replaceState({}, '', root + '/example?sort=attention');
    const posts: unknown[] = [];
    let pending = 12;
    request.callsFake(async (url: string, init?: RequestInit) => {
      const address = new URL(String(url), location.origin);
      if (init?.method === 'POST' && address.pathname.endsWith('/hooks')) {
        const body = JSON.parse(String(init.body));
        posts.push(body);
        const checked = Math.min(10, pending);
        pending -= checked;
        return json({
          checked,
          outcomes:
            posts.length === 1
              ? { registered: 9, denied: 1 }
              : { registered: checked },
          continuation: pending ? 'next' : null,
          remaining: pending,
          failed: false,
        });
      }
      if (address.searchParams.get('count') === 'true')
        return json(
          address.searchParams.has('hook_preview')
            ? previewHooks(12)
            : { matched: 44, total: 44 }
        );
      if (address.searchParams.get('projects') === 'true')
        return json({
          items: [{ id: 'api', name: 'api', state: 'pending' }],
        });
      return json({
        items: [{ ...rows[0], id: 'example', projects: 44, verified: 30 }],
      });
    });
    const page = await fixture<TrackerWork>(
      html`<tracker-work tracker="example" page="tracker"></tracker-work>`
    );
    const ui = page.shadowRoot!;
    await waitUntil(() => !!button(page, 'Check missing hooks'));
    const reads = request.getCalls().map((c) => String(c.args[0]));
    expect(
      reads.some(
        (u) => u.includes('projects=true') && u.includes('sort=attention')
      )
    ).to.be.true;
    const select = [...ui.querySelectorAll('label.inline select')].find((s) =>
      s.closest('label')!.textContent!.includes('Sort')
    ) as HTMLSelectElement;
    expect(select.value).to.equal('attention');
    expect(select.selectedOptions[0].textContent).to.equal('Unconfirmed first');
    // No Open projects link while already on Projects.
    expect(
      [...ui.querySelectorAll('a')].some((a) =>
        a.textContent!.includes('Open projects')
      )
    ).to.be.false;
    button(page, 'Check missing hooks')!.click();
    const dialog = () => document.querySelector('confirm-dialog')?.shadowRoot;
    await waitUntil(() => !!dialog()?.querySelector('.detail'));
    expect(dialog()!.textContent).to.contain('Register 12 missing hooks?');
    expect(dialog()!.textContent).to.contain('Example');
    expect(confirmHooks()!.textContent!.trim()).to.equal(
      'Try to register hooks'
    );
    expect(
      dialog()!.querySelector('sl-dialog')!.hasAttribute('data-console-form')
    ).to.be.true;
    expect(dialog()!.textContent).to.contain(
      'Verified, registered, provider-managed, manual and refused hooks are not changed'
    );
    expect(posts).to.be.empty;
    dialog()!
      .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
      .click();
    await waitUntil(() => ui.textContent!.includes('Checked 12 of 12'));
    expect(posts).to.deep.equal([
      { continuation: 'initial' },
      { continuation: 'next' },
    ]);
    const notice = ui.querySelector('.notice')!.textContent!;
    expect(notice).to.contain('11 registered, waiting for an event');
    expect(notice).to.contain('1 refused');
    expect(notice).to.contain('verified when their first event arrives');
    expect(notice).not.to.match(/delivered|posted/i);
  });

  for (const change of [
    'scope',
    'permission',
    'account',
    'revision',
    'disconnect',
    'unknown',
    'provider',
    'malformed',
    'unverified',
  ]) {
    it(
      'stops the batch and ignores duplicate clicks on ' + change,
      async () => {
        history.replaceState({}, '', root + '/example?tab=connection');
        let previews = 0;
        const posts: string[] = [];
        let release!: () => void;
        const wait = new Promise<void>((done) => {
          release = done;
        });
        request.callsFake(async (url: string, init?: RequestInit) => {
          if (String(url).includes('hook_preview=true')) {
            previews++;
            return json(previewHooks(24));
          }
          if (init?.method !== 'POST')
            return json({
              items: [{ ...rows[0], id: 'example', projects: 24, verified: 0 }],
            });
          posts.push(JSON.parse(String(init.body)).continuation);
          if (posts.length === 1) {
            await wait;
            return json({
              checked: 10,
              remaining: 14,
              outcomes: { registered: 10 },
              continuation: 'second',
              failed: false,
            });
          }
          if (change === 'unknown') throw new TypeError('Network error');
          if (change === 'provider')
            return json({
              checked: 1,
              remaining: 13,
              outcomes: { manual: 1 },
              failed: true,
              continuation: null,
            });
          if (change === 'unverified')
            return json({
              checked: 10,
              remaining: 4,
              outcomes: { verified: 10 },
              failed: false,
              continuation: 'third',
            });
          if (change === 'malformed')
            return json({
              checked: 10,
              remaining: 6,
              outcomes: { registered: 10 },
              failed: false,
              continuation: 'third',
            });
          return json({}, 409);
        });
        const page = await fixture<TrackerWork>(
          html`<tracker-work tracker="example" page="tracker"></tracker-work>`
        );
        await waitUntil(() => !!button(page, 'Check missing hooks'));
        const trigger = button(page, 'Check missing hooks')!;
        trigger.click();
        trigger.click();
        await waitUntil(() => !!confirmHooks());
        expect(previews).to.equal(1);
        confirmHooks()!.click();
        confirmHooks()!.click();
        await waitUntil(() => posts.length === 1);
        expect(page.shadowRoot!.textContent).to.contain('0 of 24');
        if (change === 'permission') enable(['view_trackers']);
        if (change === 'account' || change === 'revision')
          setConsoleSession({
            enabled: true,
            permissions: null,
            cache: new ConsoleReadCache({
              person: 'viewer',
              effectivePerson: 'viewer',
              account: change === 'account' ? 'other' : 'example',
              scope: 'read',
              accessRevision: change === 'revision' ? '2' : '1',
            }),
          });
        if (change === 'disconnect') page.remove();
        release();
        await waitUntil(() => !(page as any).busy);
        const stopped = [
          'permission',
          'disconnect',
          'account',
          'revision',
        ].includes(change);
        expect(posts).to.deep.equal(
          stopped ? ['initial'] : ['initial', 'second']
        );
        if (!stopped || change === 'permission') {
          const notice =
            page.shadowRoot!.querySelector('.notice')!.textContent!;
          expect(notice).to.contain(
            change === 'provider' ? '11 of 24' : '10 of 24'
          );
          expect(notice).to.contain('10 registered, waiting for an event');
          if (change === 'scope')
            expect(notice).to.contain('Review missing hooks again');
          else if (change === 'permission')
            expect(notice).to.contain('permission');
          else expect(notice).to.contain('unknown');
        }
      }
    );
  }

  for (const change of [
    'replaced',
    'unbound',
    'no missing hooks',
    'permission',
    'account',
  ]) {
    it(
      'does not send a registration request for a preview with ' + change,
      async () => {
        history.replaceState({}, '', root + '/example?tab=connection');
        request.callsFake(async (url: string) =>
          String(url).includes('count=true')
            ? json({
                ...previewHooks(change === 'no missing hooks' ? 0 : 2),
                ...(change === 'replaced' ? { tracker_id: 'other' } : {}),
                ...(change === 'unbound' ? { continuation: undefined } : {}),
              })
            : json({
                items: [
                  { ...rows[0], id: 'example', projects: 2, verified: 0 },
                ],
              })
        );
        const page = await fixture<TrackerWork>(
          html`<tracker-work tracker="example" page="tracker"></tracker-work>`
        );
        await waitUntil(() => !!button(page, 'Check missing hooks'));
        button(page, 'Check missing hooks')!.click();
        if (change === 'permission' || change === 'account') {
          await waitUntil(() => !!confirmHooks());
          if (change === 'permission') {
            enable(['view_trackers']);
            confirmHooks()!.click();
          } else cache.dispose();
        }
        await waitUntil(() => !(page as any).confirming);
        expect(request.getCalls().some((c) => c.args[1]?.method === 'POST')).to
          .be.false;
      }
    );
  }

  it('cancels the missing-hook check without a write, and hides it without the grant', async () => {
    history.replaceState({}, '', root + '/example?tab=connection');
    request.callsFake(async (url: string) =>
      String(url).includes('count=true')
        ? json(previewHooks(3))
        : json({
            items: [{ ...rows[0], id: 'example', projects: 3, verified: 0 }],
          })
    );
    const page = await fixture<TrackerWork>(
      html`<tracker-work tracker="example" page="tracker"></tracker-work>`
    );
    await waitUntil(() => !!button(page, 'Check missing hooks'));
    const open = [...page.shadowRoot!.querySelectorAll('a')].find((a) =>
      a.textContent!.includes('Open projects')
    )!;
    expect(open.getAttribute('href')).to.equal(
      root + '/example?sort=attention'
    );
    button(page, 'Check missing hooks')!.click();
    const dialog = () => document.querySelector('confirm-dialog')?.shadowRoot;
    await waitUntil(() => !!dialog()?.querySelector('.detail'));
    dialog()!.querySelector<HTMLElement>('sl-button.cancel')!.click();
    await waitUntil(() => !(page as any).busy);
    expect(
      request
        .getCalls()
        .some((c) => (c.args[1] as RequestInit | undefined)?.method === 'POST')
    ).to.be.false;
    page.remove();
    enable(['view_trackers']);
    const viewer = await fixture<TrackerWork>(
      html`<tracker-work tracker="example" page="tracker"></tracker-work>`
    );
    await waitUntil(() =>
      viewer.shadowRoot!.textContent!.includes('Hooks: 0 of 3 verified')
    );
    expect(button(viewer, 'Check missing hooks')).to.be.undefined;
    expect(
      [...viewer.shadowRoot!.querySelectorAll('a')].some((a) =>
        a.textContent!.includes('Open projects')
      )
    ).to.be.true;
  });

  it('names a tracker once, without repeating its provider', () => {
    expect(trackerName('GitHub', 'GitHub - example-org')).to.equal(
      'GitHub - example-org'
    );
    expect(trackerName('Bitbucket Cloud', 'Bitbucket - example')).to.equal(
      'Bitbucket - example'
    );
    expect(trackerName('GitLab', 'Example')).to.equal('GitLab · Example');
    expect(trackerName('Jira', 'Jira')).to.equal('Jira');
    expect(trackerName('Jira', '')).to.equal('Jira');
  });

  it('announces its title once so the frame can focus it', async () => {
    const ready = sinon.spy();
    document.addEventListener('console-view-heading-ready', ready);
    const page = await fixture<TrackerWork>(
      html`<tracker-work page="trackers"></tracker-work>`
    );
    await waitUntil(() => ready.called);
    page.requestUpdate();
    await page.updateComplete;
    document.removeEventListener('console-view-heading-ready', ready);
    expect(ready.callCount).to.equal(1);
    expect(page.shadowRoot!.querySelector('header h1')).to.exist;
  });

  it('does not request data without access', async () => {
    enable([]);
    const page = await fixture<TrackerWork>(
      html`<tracker-work page="similar"></tracker-work>`
    );
    await waitUntil(() => !!page.shadowRoot!.querySelector('[role=alert]'));
    expect(request.getCalls().some((c) => String(c.args[0]).includes('/work/')))
      .to.be.false;
  });

  it('renders untrusted text literally and binds the implementer to the reviewed issue', async () => {
    const page = await fixture<TrackerWork>(
      html`<tracker-work
        page="issue"
        tracker="example"
        issue="subject"
      ></tracker-work>`
    );
    await waitUntil(() => !!button(page, 'Run implementer'));
    expect(page.shadowRoot!.querySelector('img')).to.be.null;
    expect(page.shadowRoot!.textContent).to.contain(issue.description);
    expect(page.shadowRoot!.querySelector('[href^="javascript:"]')).to.be.null;
    button(page, 'Run implementer')!.click();
    await waitUntil(() =>
      request
        .getCalls()
        .some((c) =>
          String(c.args[1]?.body).includes('automated-issue-implementation')
        )
    );
    const body = JSON.parse(
      request
        .getCalls()
        .find((c) =>
          String(c.args[1]?.body).includes('automated-issue-implementation')
        )!.args[1].body
    );
    expect(body.target).to.deep.equal({
      kind: 'issue',
      issue_id: 'subject',
      tracker_id: 'example',
    });
    expect(body.confirm_create).to.equal(false);
  });

  it('rejects unsafe subjects, foreign callers and credentials in return paths', () => {
    for (const value of [
      'javascript:alert(1)',
      'data:text/html,test',
      'https://user@example.com',
      '//example.com',
    ])
      expect(safeSubject(value)).to.equal(undefined);
    expect(safeSubject('https://example.com/issue')).to.equal(
      'https://example.com/issue'
    );
    expect(callerPath('//example.com/console/flows')).to.equal('');
    expect(callerPath('/console/../admin')).to.equal('');
    expect(
      callerPath('/console/flows/new?step=review&token=private#setup')
    ).to.equal('/console/flows/new?step=review#setup');
  });

  it('explains provider rights before selection and restores keyboard focus on cancel', async () => {
    const page = await fixture<HTMLElement>(
      html`<trackers-view></trackers-view>`
    );
    const connect = page
      .shadowRoot!.querySelector('tracker-work')!
      .shadowRoot!.querySelector<HTMLElement>('#connect')!;
    connect.focus();
    connect.click();
    await waitUntil(
      () => !!page.shadowRoot!.querySelector('add-tracker-modal')
    );
    const modal = page.shadowRoot!.querySelector(
      'add-tracker-modal'
    ) as AddTrackerModal;
    const ui = modal.shadowRoot!;
    const provider = ui.querySelector<HTMLSelectElement>('[name=type]')!;
    const hint = () => ui.querySelector('.rights')?.textContent;
    expect(hint()).to.contain('App hooks');
    expect(hint()).not.to.contain('Maintainer');
    expect(!!ui.querySelector('[name=url]')).to.be.false;
    expect(provider.textContent).to.contain('Edit subscriptions');
    for (const [kind, right] of [
      ['gitlab', 'Maintainer'],
      ['azure_devops', 'Edit subscriptions'],
      ['bitbucket', 'webhook'],
      ['jira', 'site admin'],
    ] as const) {
      provider.value = kind;
      provider.dispatchEvent(new Event('sl-change'));
      await modal.updateComplete;
      expect(hint()).to.include(right);
      expect(hint()).not.to.include('App hooks');
      if (kind === 'gitlab') {
        const toggle =
          ui.querySelector<HTMLInputElement>('[name=self-hosted]')!;
        toggle.checked = true;
        toggle.dispatchEvent(new Event('sl-change'));
        await modal.updateComplete;
        expect(
          ui.querySelector<HTMLInputElement>('[name=url]')!.value
        ).to.equal('');
        toggle.checked = false;
        toggle.dispatchEvent(new Event('sl-change'));
        await modal.updateComplete;
        expect(!!ui.querySelector('[name=url]')).to.be.false;
      }
    }
    modal.closeModal();
    await waitUntil(() => !page.shadowRoot!.querySelector('add-tracker-modal'));
    expect(connect.matches(':focus')).to.equal(true);
    expect(location.search).to.equal('');
  });

  it('returns to guided setup without requiring a project, including on cancellation', async () => {
    const target = '/console/flows/new?setup=reviews';
    const go = sinon.stub(Router, 'go');
    for (const success of [true, false]) {
      history.replaceState(
        {},
        '',
        root + '?dialog=connect&returnTo=' + encodeURIComponent(target)
      );
      const page = await fixture<HTMLElement>(
        html`<trackers-view></trackers-view>`
      );
      const modal = () => page.shadowRoot!.querySelector('add-tracker-modal');
      await waitUntil(() => !!modal());
      modal()!.dispatchEvent(
        new CustomEvent('close-modal', {
          detail: { success, trackerId: 'chosen' },
        })
      );
      expect(go.lastCall.args[0]).to.equal(
        target + (success ? '&trackerId=chosen' : '')
      );
      page.remove();
    }
  });

  it('returns to scoped review setup after consent without saving credentials', async () => {
    history.replaceState(
      {},
      '',
      root +
        '?dialog=connect&project=selected&returnTo=' +
        encodeURIComponent('/console/flows/new?step=review')
    );
    const page = await fixture<HTMLElement>(
      html`<trackers-view></trackers-view>`
    );
    const modal = () =>
      page.shadowRoot!.querySelector('add-tracker-modal') as AddTrackerModal;
    await waitUntil(() => !!modal());
    modal().dispatchEvent(new Event('tracker-consent'));
    page.remove();
    sessionStorage.setItem('github_oauth_state', 'fixture');
    history.replaceState(
      {},
      '',
      root + '?github_installation_id=19&state=fixture'
    );
    const go = sinon.stub(Router, 'go');
    const callback = await fixture<HTMLElement>(
      html`<trackers-view></trackers-view>`
    );
    const next = () =>
      callback.shadowRoot!.querySelector(
        'add-tracker-modal'
      ) as AddTrackerModal;
    await waitUntil(() => next()?.requestedProject === 'selected');
    expect(location.search).not.to.contain('state');
    next().dispatchEvent(
      new CustomEvent('close-modal', {
        detail: { success: true, trackerId: 'installation', project: 'scoped' },
      })
    );
    expect(
      go.calledWith(
        '/console/flows/new?step=review&trackerId=installation&project=scoped'
      )
    ).to.equal(true);
  });

  async function selectedModal(): Promise<AddTrackerModal> {
    const modal = await fixture<AddTrackerModal>(
      html`<add-tracker-modal guided requestedProject="41"></add-tracker-modal>`
    );
    Object.assign(modal, {
      step: 2,
      trackerType: 'gitlab',
      trackerName: 'Example',
      trackerToken: 'temporary',
      trackerUrl: 'https://example.com',
      includeFutureProjects: false,
      orgs: [{ id: 'owner', name: 'Group' }],
      projects: { owner: [{ id: '41', name: 'API', identifier: '41' }] },
      selectedOrgs: { owner: true },
      selectedProjects: { owner: { '41': true } },
      projectLoadState: { owner: 'loaded' },
    });
    await waitUntil(() => modal['bitbucketDcFeatureLoaded']);
    await modal.updateComplete;
    return modal;
  }

  const scope = {
    revision: 'one',
    samples: [{ saved: null, proposed: true }],
    flows: [],
  };
  const checkScope = async (modal: AddTrackerModal) => {
    modal.shadowRoot!.querySelector<HTMLElement>('[variant=primary]')!.click();
    await waitUntil(() => !!modal.shadowRoot!.querySelector('.scope-check'));
  };

  it('never opts a requested project or its organization back into saved access', async () => {
    const modal = await selectedModal();
    const projects = [
      { id: '41', name: 'API' },
      { id: '42', name: 'Docs' },
    ];
    modal._api = {
      ...modal._api,
      listProjectsForOrg: sinon.stub().resolves(projects),
    };
    Object.assign(modal, {
      projects: {},
      projectLoadState: {},
      includeFutureProjects: true,
      tracker: {
        id: 'saved',
        scope_rules: [
          { scope_type: 'PROJECT', rule_type: 'EXCLUDE', identifier: '41' },
        ],
      },
    });
    await modal.loadProjects('owner');
    await modal.loadProjects('other');
    expect(modal['selectedProjects'].owner).to.deep.equal({
      '41': false,
      '42': true,
    });
    expect(modal['selectedOrgs'].other).not.to.be.true;
  });

  it('preselects only the requested accessible project on a new sign-in', async () => {
    const modal = await selectedModal();
    Object.assign(modal, {
      projects: {},
      projectLoadState: {},
      selectedProjects: {},
      selectedOrgs: {},
    });
    modal._api = {
      ...modal._api,
      listProjectsForOrg: sinon.stub().resolves([
        { id: '41', name: 'API' },
        { id: '42', name: 'Docs' },
      ]),
    };
    await modal.loadProjects('owner');
    expect(modal['selectedProjects'].owner['41']).to.be.true;
    expect(modal['selectedProjects'].owner['42']).not.to.be.true;
  });

  it('samples the exact visible local project without changing scope', async () => {
    const modal = await selectedModal();
    Object.assign(modal, {
      tracker: { id: 'saved', scope_rules: [] },
      requestedProject: 'local-project',
      projects: {
        owner: [
          { id: '41', name: 'Docs' },
          { id: '42', name: 'API' },
        ],
      },
      selectedProjects: { owner: { 41: true, 42: true } },
    });
    request.callsFake(async (url: string) =>
      String(url).includes('preferred=local-project')
        ? json({ items: [{ id: 'local-project', identifier: '42' }] })
        : json(scope)
    );
    await checkScope(modal);
    const body = JSON.parse(
      request.getCalls().find((c) => String(c.args[0]).endsWith('/preview'))!
        .args[1].body
    );
    expect(body.samples[0].identifier).to.equal('42');
    expect(body.preferred).to.equal('local-project');
  });

  it('compares proposed inclusion and exclusion with the saved private host rules', async () => {
    const modal = await selectedModal();
    const projects = [
      {
        id: '41',
        name: 'API',
        identifier: '41',
        can_register_hook: false,
        can_post_review: null,
      },
      { id: '42', name: 'Docs', identifier: '42' },
    ];
    Object.assign(modal, {
      tracker: {
        id: 'saved',
        scope_rules: [
          { scope_type: 'PROJECT', rule_type: 'INCLUDE', identifier: '42' },
        ],
      },
      projects: { owner: projects },
    });
    const updateTracker = sinon.stub();
    modal._api = {
      ...modal._api,
      updateTracker,
      listProjectsForOrg: sinon.stub().resolves(projects),
    };
    request.resetHistory();
    request.callsFake(async () =>
      json({
        ...scope,
        flows: ['Review'],
        samples: [
          { saved: false, proposed: true },
          { saved: true, proposed: false },
        ],
      })
    );
    await checkScope(modal);
    const body = JSON.parse(request.lastCall.args[1].body);
    expect(body.tracker_id).to.equal('saved');
    expect(body.rules[1].identifier).to.equal('41');
    expect(body.samples[1].identifier).to.equal('42');
    expect(JSON.stringify(body)).not.to.contain('temporary');
    expect(JSON.stringify(body)).not.to.contain('example.com');
    const text = modal.shadowRoot!.textContent!;
    for (const value of [
      'Excluded → Included',
      'Included → Excluded',
      'Refused',
      'Cannot tell yet',
      'Affected flows · Review',
    ])
      expect(text).to.contain(value);
    expect(updateTracker.called).to.be.false;
    request.callsFake(async () =>
      json({
        ...scope,
        revision: 'changed',
        samples: [
          { saved: true, proposed: true },
          { saved: true, proposed: false },
        ],
      })
    );
    await modal.handleSave();
    expect(updateTracker.called).to.be.false;
    expect(modal.shadowRoot!.textContent).to.contain('Access changed');
  });

  it('stops when the provider changes posting rights without removing a repository', async () => {
    const modal = await selectedModal();
    const project = {
      id: '41',
      name: 'API',
      identifier: '41',
      can_post_review: true,
    };
    Object.assign(modal, { projects: { owner: [project] } });
    const addTracker = sinon.stub();
    const list = sinon.stub().resolves([project]);
    modal._api = { ...modal._api, addTracker, listProjectsForOrg: list };
    request.callsFake(async () => json(scope));
    await checkScope(modal);
    list.resolves([{ ...project, can_post_review: false }]);
    await modal.handleSave();
    expect(addTracker.called).to.be.false;
    expect(modal.shadowRoot!.textContent).to.contain(
      'Repository access changed'
    );
  });

  it('returns to the unmodified setup draft on cancel', async () => {
    const caller =
      '/console/flows/new?setup=reviews&draft=local&project=keep#setup';
    history.replaceState(
      {},
      '',
      root +
        '?dialog=connect&project=other&returnTo=' +
        encodeURIComponent(caller)
    );
    const go = sinon.stub(Router, 'go');
    const page = await fixture<HTMLElement>(
      html`<trackers-view></trackers-view>`
    );
    const modal = () =>
      page.shadowRoot!.querySelector('add-tracker-modal') as AddTrackerModal;
    await waitUntil(() => !!modal());
    modal().closeModal(false);
    expect(go.calledWith(caller)).to.be.true;
  });

  it('cancels a late scope check without storing a provider secret', async () => {
    const modal = await selectedModal();
    let finish!: (response: Response) => void;
    request.callsFake((url: string) =>
      String(url).endsWith('/preview')
        ? new Promise<Response>((resolve) => (finish = resolve))
        : Promise.resolve(json({}))
    );
    const list = sinon.stub();
    modal._api = { ...modal._api, listProjectsForOrg: list };
    modal.shadowRoot!.querySelector<HTMLElement>('[variant=primary]')!.click();
    await waitUntil(() => !!finish);
    modal.closeModal();
    finish(json(scope));
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(modal.shadowRoot!.textContent).not.to.contain('What this allows');
    expect(list.called).to.be.false;
    expect(JSON.stringify(sessionStorage)).not.to.contain('temporary');
  });

  it('preserves unseen exclusions with future projects and compares only visible samples', async () => {
    const modal = await selectedModal();
    const excluded = {
      scope_type: 'PROJECT',
      rule_type: 'EXCLUDE',
      identifier: 'previous',
    };
    Object.assign(modal, {
      includeFutureProjects: true,
      tracker: { id: 'saved', scope_rules: [excluded] },
    });
    request.callsFake(async () =>
      json({ ...scope, saved_organizations: 1, saved_excludes: 1 })
    );
    await checkScope(modal);
    const body = JSON.parse(
      request.getCalls().find((c) => String(c.args[0]).endsWith('/preview'))!
        .args[1].body
    );
    expect(body.rules).to.deep.include(excluded);
    expect(
      body.samples.map((p: { identifier: string }) => p.identifier)
    ).to.deep.equal(['41']);
    expect(modal.shadowRoot!.textContent).not.to.contain('previous');
  });

  it('returns a chosen project to review setup when none was requested', async () => {
    const caller = '/console/flows/new?setup=reviews';
    history.replaceState(
      {},
      '',
      root + '?dialog=connect&returnTo=' + encodeURIComponent(caller)
    );
    const go = sinon.stub(Router, 'go');
    const page = await fixture<HTMLElement>(
      html`<trackers-view></trackers-view>`
    );
    const modal = () =>
      page.shadowRoot!.querySelector('add-tracker-modal') as AddTrackerModal;
    await waitUntil(() => !!modal());
    const current = modal();
    const complete = sinon.stub().resolves({ tracker_id: 'bound' });
    current._api = { ...current._api, completeBitbucketReconnect: complete };
    current.bitbucketConnectHandle = 'fixture';
    current.bitbucketReconnectTrackerId = 'bound';
    request.callsFake(async () =>
      json({
        items: ['first', 'chosen'].map((id) => ({
          id,
          name: id,
          subscription: 'registered',
        })),
      })
    );
    await current.completeBitbucketConnect();
    await current.updateComplete;
    expect(current.shadowRoot!.textContent).not.to.contain('Use while waiting');
    const select = current.shadowRoot!.querySelector('sl-select')!;
    select.value = 'chosen';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await current.updateComplete;
    Array.from(current.shadowRoot!.querySelectorAll('sl-button'))
      .find((b) => b.textContent!.includes('Use while waiting'))!
      .click();
    expect(go.calledWith(caller + '&trackerId=bound&project=chosen')).to.be
      .true;
  });

  it('checks a changed managed workspace before saving the provider binding', async () => {
    const modal = await selectedModal();
    const bind = sinon.stub().resolves({
      tracker_id: 'bound',
      workspace: 'next',
      state: 'connected',
      capabilities: {},
    });
    const validate = sinon.stub().resolves({ success: true, orgs: [] });
    modal._api = {
      ...modal._api,
      bindBitbucketRepository: bind,
      validateTrackerToken: validate,
    };
    Object.assign(modal, {
      step: 1,
      trackerType: 'bitbucket',
      trackerToken: 'unchanged',
      tracker: {
        id: 'bound',
        auth_type: 'managed_oauth',
        scope_rules: [],
        connection_details: { workspace: 'prior' },
      },
      managedTrackerId: 'bound',
      managedWorkspace: 'next',
      bitbucketCloudOAuthEnabled: true,
      projects: {},
      orgs: [],
    });
    request.callsFake(async () =>
      json({ ...scope, authorization: 'connected' })
    );
    await modal.updateComplete;
    await checkScope(modal);
    expect(modal.shadowRoot!.textContent).to.contain('Saved · prior');
    expect(modal.shadowRoot!.textContent).to.match(
      /Proposed ·\s+next \/ All repositories/
    );
    expect(bind.called || validate.called).to.be.false;
    modal.shadowRoot!.querySelector<HTMLElement>('[variant=primary]')!.click();
    await waitUntil(() => validate.called);
    expect(bind.calledOnceWith('bound', { workspace: 'next' })).to.be.true;
  });

  it('checks a managed reconnect before redirect and withholds it after a changed grant', async () => {
    const modal = await selectedModal();
    const start = sinon.stub();
    modal._api = { ...modal._api, startBitbucketReconnect: start };
    Object.assign(modal, {
      step: 1,
      trackerType: 'bitbucket',
      tracker: { id: 'bound', auth_type: 'managed_oauth', scope_rules: [] },
      managedTrackerId: 'bound',
      bitbucketCloudOAuthEnabled: true,
      projects: {},
      orgs: [],
    });
    const data = {
      ...scope,
      authorization: 'connected',
      project: 'Platform / API',
      flows: ['Review changes'],
      saved_organizations: 1,
      saved_excludes: 0,
    };
    request.callsFake(async () => json(data));
    await modal.updateComplete;
    modal
      .shadowRoot!.querySelector<HTMLElement>('[name=bitbucket-reconnect]')!
      .click();
    await waitUntil(() => !!modal.shadowRoot!.querySelector('.scope-check'));
    expect(start.called).to.be.false;
    expect(modal.shadowRoot!.textContent).to.contain('Provider access unknown');
    expect(modal.shadowRoot!.textContent).to.contain('Review changes');
    request.callsFake(async () => json({ ...data, revision: 'rotated' }));
    modal.shadowRoot!.querySelector<HTMLElement>('[variant=primary]')!.click();
    await waitUntil(() =>
      modal.shadowRoot!.textContent!.includes('Access changed')
    );
    expect(start.called).to.be.false;
  });

  for (const kind of ['jira', 'bitbucket']) {
    it(
      'rechecks the selected project on managed ' + kind + ' reconnect',
      async () => {
        const modal = await fixture<AddTrackerModal>(
          html`<add-tracker-modal
            guided
            requestedProject="41"
          ></add-tracker-modal>`
        );
        const reconnect = sinon.stub().resolves({ tracker_id: 'chosen' });
        modal._api = {
          ...modal._api,
          completeBitbucketReconnect: reconnect,
          completeJiraReconnect: reconnect,
        };
        const closed = sinon.spy();
        modal.addEventListener('close-modal', closed);
        const project = {
          id: 'target',
          identifier: '41',
          state: 'denied',
          name: 'API',
          delivered_at: '2026-01-01',
          subscription: 'denied',
        };
        request.callsFake(async (url: string) =>
          String(url).endsWith('/hooks/target')
            ? json({ subscription: 'denied' })
            : json({ items: [project] })
        );
        if (kind === 'jira') {
          modal.jiraReconnectTrackerId = 'chosen';
          modal.jiraConnectHandle = 'fixture';
          await modal.completeJiraConnect();
        } else {
          modal.bitbucketReconnectTrackerId = 'chosen';
          modal.bitbucketConnectHandle = 'fixture';
          await modal.completeBitbucketConnect();
        }
        await modal.updateComplete;
        expect(closed.called).to.be.false;
        expect(reconnect.calledOnceWith('chosen', 'fixture')).to.be.true;
        expect(
          request
            .getCalls()
            .some((c) => String(c.args[0]).endsWith('/chosen/hooks/target'))
        ).to.be.true;
        expect(modal.shadowRoot!.textContent).to.contain(
          'An earlier event arrived'
        );
        expect(modal.shadowRoot!.textContent).not.to.contain(
          'Connection verified'
        );
      }
    );
  }

  it('stops after losing repository access between preview and save', async () => {
    const modal = await selectedModal();
    const addTracker = sinon.stub();
    modal._api = {
      ...modal._api,
      listProjectsForOrg: sinon
        .stub()
        .resolves([{ id: '41', identifier: '41', name: 'API' }]),
    };
    request.callsFake(async () => json(scope));
    await checkScope(modal);
    modal._api = {
      ...modal._api,
      addTracker,
      listProjectsForOrg: sinon.stub().resolves([]),
    };
    await modal.handleSave();
    expect(addTracker.called).to.be.false;
    expect(modal.shadowRoot!.textContent).to.contain(
      'Repository access changed'
    );
  });

  it('keeps the selected repository while waiting for delivery and never substitutes another', async () => {
    const modal = await selectedModal();
    const project = { name: 'API', id: '41', identifier: '41' };
    const addTracker = sinon.stub().resolves({ id: 'chosen' });
    modal._api = {
      ...modal._api,
      addTracker,
      listProjectsForOrg: sinon.stub().resolves([project]),
    };
    request.callsFake(async () => json(scope));
    await checkScope(modal);
    request.callsFake(async (url: string) =>
      String(url).endsWith('/preview')
        ? json(scope)
        : json({
            items: [
              {
                ...project,
                id: 'wrong',
                identifier: '42',
                state: 'registered',
                subscription: 'registered',
              },
            ],
          })
    );
    await modal.handleSave();
    await modal.updateComplete;
    expect(addTracker.firstCall.args[0].scope_rules).to.deep.include({
      scope_type: 'PROJECT',
      rule_type: 'INCLUDE',
      identifier: '41',
    });
    expect(modal.shadowRoot!.textContent).to.contain(
      'requested repository has not synced'
    );
    expect(modal.shadowRoot!.textContent).not.to.contain('Use tracker');
    request.callsFake(async () =>
      json({
        items: [
          {
            ...project,
            id: 'chosen-project',
            state: 'registered',
            subscription: 'registered',
          },
        ],
      })
    );
    const retry =
      modal.shadowRoot!.querySelector<HTMLElement>('[variant=primary]')!;
    retry.click();
    await waitUntil(() =>
      modal.shadowRoot!.textContent!.includes('Use while waiting')
    );
    expect(modal.shadowRoot!.textContent).to.contain(
      'Registered, no event received yet'
    );
    expect(modal.shadowRoot!.textContent).not.to.contain('Connection verified');
    expect(addTracker.callCount).to.equal(1);
  });
});
