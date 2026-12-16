import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { resetRunPresetDialogForTests } from '../../components/run-preset-dialog';
import { Router } from '../../router';
import './trackers-view';
import './tracker-detail-view';
import { trackerRoute } from '../../console-loading';
import './tracker-work';
import '../../components/add-tracker-modal';
import {
  callerPath,
  previewRule,
  root,
  safeSubject,
} from './tracker-work-data';
import type { AddTrackerModal } from '../../components/add-tracker-modal';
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

  it('labels rule outcomes and withholds an answer when the preview fails', async () => {
    request.callsFake(async () =>
      json({
        outcome: 'approval_required',
        credential: { upstream: { auth_type: 'none' } },
        controlling: { label: 'External changes' },
        approval_route: { workflow_name: 'Project owners' },
      })
    );
    expect(await previewRule('add_comment', 'Comment', {})).to.equal(
      'Comment · Approval required · External changes · Project owners'
    );
    request.callsFake(async () => json({}, 503));
    expect(await previewRule('add_comment', 'Comment', {})).to.equal(
      'Comment · Cannot tell yet'
    );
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
    expect(page.shadowRoot!.textContent).to.contain('Last check failed');
    expect(page.shadowRoot!.textContent).to.contain('Verified');
    expect(button(page, 'Sync now')).to.be.undefined;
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
        ?.shadowRoot?.querySelector('[aria-current=page]')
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
    expect(body.target).to.deep.equal({ kind: 'issue', issue_id: 'subject' });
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
    for (const label of [
      'App hooks',
      'GitLab',
      'Maintainer',
      'Azure DevOps',
      'Edit subscriptions',
      'Bitbucket',
      'Data Center',
      'Jira',
    ])
      expect(modal.shadowRoot!.textContent).to.include(label);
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
    await modal.updateComplete;
    return modal;
  }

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
    request.callsFake(async () =>
      json({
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
      'Waiting for the first event'
    );
    expect(modal.shadowRoot!.textContent).not.to.contain('Connection verified');
    expect(addTracker.callCount).to.equal(1);
  });
});
