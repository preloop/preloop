import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import '../../components/view-header';
import '../../components/tracker-list';
import '../../components/add-tracker-modal';
import '../../components/unlocked-tools-review-dialog';
import './trackers-view';
import type { TrackersView } from './trackers-view';
import type { UnlockedToolsReviewDialog } from '../../components/unlocked-tools-review-dialog';

describe('TrackersView', () => {
  let element: TrackersView;
  let fetchStub: sinon.SinonStub;

  const mockTrackers = [
    {
      id: 'tracker-1',
      name: 'Jira Production',
      tracker_type: 'jira',
      created: '2024-01-01T00:00:00Z',
      is_valid: true,
      url: 'https://jira.example.com',
    },
    {
      id: 'tracker-2',
      name: 'GitHub Repos',
      tracker_type: 'github',
      created: '2024-01-02T00:00:00Z',
      is_valid: true,
      url: 'https://github.com/example',
    },
  ];

  function createFetchStub(trackers: unknown[] = []) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        const json = (data: unknown) =>
          new Response(JSON.stringify(data), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });

        if (url.includes('/api/v1/trackers') && method === 'GET') {
          return json(trackers);
        }
        if (url.includes('/api/v1/tools') && method === 'GET') {
          return json([
            {
              name: 'get_issue',
              description: 'Get an issue',
              source: 'builtin',
              source_id: null,
              is_enabled: true,
              is_supported: true,
              config_id: null,
              schema_tokens_estimate: 120,
            },
            {
              name: 'add_comment',
              description: 'Add a comment',
              source: 'builtin',
              source_id: null,
              is_enabled: true,
              is_supported: true,
              config_id: null,
              schema_tokens_estimate: 80,
            },
          ]);
        }

        return json({ detail: `Unhandled: ${method} ${url}` });
      });
  }

  beforeEach(async () => {
    localStorage.removeItem('preloop.trackers.view_mode');
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    fetchStub = createFetchStub();
    element = await fixture(html`<trackers-view></trackers-view>`);
    const trackerList = element.shadowRoot?.querySelector(
      'tracker-list'
    ) as any;
    if (trackerList) {
      await waitUntil(
        () => !trackerList.isLoading,
        'Tracker list did not finish loading'
      );
      await trackerList.updateComplete;
    }
    await element.updateComplete;
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.removeItem('preloop.trackers.view_mode');
    localStorage.clear();
    sessionStorage.clear();
    // Reset URL
    window.history.replaceState({}, '', window.location.pathname);
  });

  it('names the browser tab after the page, not the marketing default', async () => {
    document.title = 'Marketing default';
    element = await fixture(html`<trackers-view></trackers-view>`);
    expect(document.title).to.match(/^Trackers( · .+)?$/);
  });

  it('keeps failures visible and folds only long diagnostics', async () => {
    const message = 'Verify the callback address. '.repeat(8);
    Object.assign(element, {
      jiraError: message,
      githubError: 'Access denied',
    });
    await element.updateComplete;
    const root = element.shadowRoot!;
    expect(root.textContent).to.contain('Access denied');
    expect(root.querySelectorAll('details')).to.have.length(1);
    const alert = root.querySelector('.jira-connect-error')!;
    expect(alert.querySelector('strong')?.textContent).to.contain(
      'Jira Connection Failed'
    );
    const details = alert.querySelector('details')!;
    expect(details.open).to.be.false;
    details.querySelector('summary')!.click();
    expect(details.open).to.be.true;
    expect(details.textContent).to.contain(message);
  });

  it('renders the view with header', async () => {
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect(header).to.exist;
    const h1 = header?.shadowRoot?.querySelector('h1');
    expect(h1?.textContent?.trim()).to.equal('Trackers');
  });

  function getAddButton() {
    return (
      element.shadowRoot?.querySelector('sl-button[variant="primary"]') ||
      element.shadowRoot
        ?.querySelector('tracker-list')
        ?.shadowRoot?.querySelector('sl-button[variant="primary"]')
    );
  }

  it('renders the Add tracker button', async () => {
    await element.updateComplete;

    const addButton = getAddButton();
    expect(addButton).to.exist;
    expect(addButton?.textContent?.trim()).to.include('Add tracker');
  });

  it('renders tracker-list', async () => {
    await element.updateComplete;

    const trackerList = element.shadowRoot?.querySelector('tracker-list');
    expect(trackerList).to.exist;
  });

  it('opens add tracker modal when the Add tracker button is clicked', async () => {
    await element.updateComplete;

    const addButton = getAddButton();
    expect(addButton).to.exist;
    addButton!.click();
    await element.updateComplete;

    const addModal = element.shadowRoot?.querySelector('add-tracker-modal');
    expect(addModal).to.exist;
  });

  it('fetches trackers on load', async () => {
    await waitUntil(() => fetchStub.called, 'Fetch was not called');

    const urls = fetchStub.getCalls().map((c) => String(c.args[0]));
    expect(urls.some((u) => u.includes('/api/v1/trackers'))).to.be.true;
  });

  it('opens unlock review dialog when tracker-added has unlocked tools', async () => {
    await element.updateComplete;
    const addButton = getAddButton();
    addButton!.click();
    await element.updateComplete;

    const addModal = element.shadowRoot?.querySelector('add-tracker-modal');
    expect(addModal).to.exist;

    addModal!.dispatchEvent(
      new CustomEvent('tracker-added', {
        detail: {
          tracker: {
            id: 't-1',
            unlocked_tool_names: ['get_issue', 'add_comment'],
          },
        },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;

    const review = element.shadowRoot?.querySelector(
      'unlocked-tools-review-dialog'
    ) as UnlockedToolsReviewDialog | null;
    expect(review).to.exist;
    expect(review!.open).to.be.true;
    expect(review!.toolNames).to.deep.equal(['get_issue', 'add_comment']);

    await waitUntil(
      () => review!.shadowRoot?.querySelector('.tool-row') !== null,
      'Review dialog rows did not load'
    );
    const tax = review!.shadowRoot?.querySelector('.context-tax');
    expect(tax?.textContent).to.include('~200');
  });

  it('does not open unlock review when unlocked_tool_names is empty', async () => {
    await element.updateComplete;
    getAddButton()!.click();
    await element.updateComplete;

    const addModal = element.shadowRoot?.querySelector('add-tracker-modal');
    addModal!.dispatchEvent(
      new CustomEvent('tracker-added', {
        detail: { tracker: { id: 't-1', unlocked_tool_names: [] } },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;

    const review = element.shadowRoot?.querySelector(
      'unlocked-tools-review-dialog'
    ) as UnlockedToolsReviewDialog;
    expect(review.open).to.be.false;
  });

  it('does not open unlock review when unlocked_tool_names is missing', async () => {
    await element.updateComplete;
    getAddButton()!.click();
    await element.updateComplete;

    const addModal = element.shadowRoot?.querySelector('add-tracker-modal');
    addModal!.dispatchEvent(
      new CustomEvent('tracker-added', {
        detail: { tracker: { id: 't-1' } },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;

    const review = element.shadowRoot?.querySelector(
      'unlocked-tools-review-dialog'
    ) as UnlockedToolsReviewDialog;
    expect(review.open).to.be.false;
  });

  it('queues unlock review until warnings modal is dismissed', async () => {
    await element.updateComplete;
    getAddButton()!.click();
    await element.updateComplete;

    const addModal = element.shadowRoot?.querySelector('add-tracker-modal');
    addModal!.dispatchEvent(
      new CustomEvent('tracker-added', {
        detail: {
          tracker: {
            id: 't-1',
            warnings: ['missing scope'],
            unlocked_tool_names: ['get_issue'],
          },
          hasWarnings: true,
        },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;

    let review = element.shadowRoot?.querySelector(
      'unlocked-tools-review-dialog'
    ) as UnlockedToolsReviewDialog;
    expect(review.open).to.be.false;
    // Add modal still present while warnings are shown
    expect(element.shadowRoot?.querySelector('add-tracker-modal')).to.exist;

    addModal!.dispatchEvent(
      new CustomEvent('close-modal', {
        detail: { success: true },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;

    review = element.shadowRoot?.querySelector(
      'unlocked-tools-review-dialog'
    ) as UnlockedToolsReviewDialog;
    expect(review.open).to.be.true;
    expect(review.toolNames).to.deep.equal(['get_issue']);
  });

  async function renderWithTrackers() {
    fetchStub.restore();
    fetchStub = createFetchStub(mockTrackers);
    element = await fixture(html`<trackers-view></trackers-view>`);
    const trackerList = element.shadowRoot?.querySelector(
      'tracker-list'
    ) as any;
    await waitUntil(
      () => !trackerList.isLoading,
      'Tracker list did not finish loading'
    );
    await trackerList.updateComplete;
    await element.updateComplete;
    return trackerList;
  }

  it('narrows list rows when search matches one tracker', async () => {
    const trackerList = await renderWithTrackers();
    expect(
      trackerList.shadowRoot?.querySelectorAll('.tracker-row')
    ).to.have.lengthOf(2);

    const toolbar = trackerList.shadowRoot?.querySelector('list-toolbar');
    toolbar!.dispatchEvent(
      new CustomEvent('search-change', {
        detail: { value: 'github' },
        bubbles: true,
        composed: true,
      })
    );
    await trackerList.updateComplete;

    const rows = trackerList.shadowRoot?.querySelectorAll('.tracker-row');
    expect(rows).to.have.lengthOf(1);
    expect(rows?.[0].textContent).to.include('GitHub Repos');
  });

  it('switches from list rows to the existing cards template', async () => {
    const trackerList = await renderWithTrackers();
    expect(trackerList.shadowRoot?.querySelector('.tracker-row')).to.exist;
    expect(trackerList.shadowRoot?.querySelector('.tracker-grid')).to.equal(
      null
    );

    const toolbar = trackerList.shadowRoot?.querySelector('list-toolbar');
    toolbar!.dispatchEvent(
      new CustomEvent('view-change', {
        detail: { value: 'cards' },
        bubbles: true,
        composed: true,
      })
    );
    await trackerList.updateComplete;

    expect(trackerList.shadowRoot?.querySelector('.tracker-grid')).to.exist;
    expect(
      trackerList.shadowRoot?.querySelectorAll('tracker-item')
    ).to.have.lengthOf(2);
    expect(trackerList.shadowRoot?.querySelector('.tracker-row')).to.equal(
      null
    );
  });
});
describe('TrackersView managed Bitbucket callback (issue #1065)', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      const json = (data: unknown) =>
        new Response(JSON.stringify(data), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.includes('/api/v1/features')) {
        return json({ plugins: [], features: { bitbucket_cloud_oauth: true } });
      }
      if (url.includes('/api/v1/auth/bitbucket/complete')) {
        return json({
          tracker_id: 'managed-1',
          name: 'Bitbucket Cloud',
          provider: 'bitbucket',
          managed: true,
          state: 'workspace_required',
          consumer_configured: true,
          actor: { display_name: 'Jane Doe' },
          capabilities: {},
          capabilities_verified: false,
        });
      }
      if (url.includes('/api/v1/auth/bitbucket/trackers/managed-1/discovery')) {
        return json({ actor: null, workspaces: [], repositories: null });
      }
      if (url.includes('/api/v1/trackers/auth-methods')) {
        return json({ methods: ['api_token'], github_app_configured: false });
      }
      return json([]);
    });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
    sessionStorage.clear();
    window.history.replaceState({}, '', window.location.pathname);
  });

  async function mount() {
    const el = (await fixture(
      html`<trackers-view></trackers-view>`
    )) as TrackersView;
    await el.updateComplete;
    return el;
  }

  it('consumes only the GitHub callback and keeps project and anchor on the Flows path', async () => {
    sessionStorage.setItem('github_oauth_state', 'test-state');
    history.replaceState(
      {},
      '',
      '/console/flows/trackers?project=p&github_installation_id=1&state=test-state&target_login=example#issues'
    );
    const el = await mount();
    expect(el['githubInstallationId']).to.equal('1');
    expect(location.search + location.hash).to.equal('?project=p#issues');
    expect(sessionStorage.getItem('github_oauth_state')).to.equal(null);
  });

  it('opens the modal with the opaque handle and clears every callback parameter', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/trackers?bitbucket_connect=opaque-handle&other=keep'
    );
    const el = await mount();
    expect(window.location.search).to.equal('?other=keep');
    expect(window.location.href).to.not.contain('opaque-handle');
    const modal = el.shadowRoot?.querySelector('add-tracker-modal') as any;
    expect(modal).to.exist;
    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) =>
            String(call.args[0]).includes('/auth/bitbucket/complete')
          ),
      'completion was not requested'
    );
    const completion = fetchStub
      .getCalls()
      .find((call) =>
        String(call.args[0]).includes('/auth/bitbucket/complete')
      );
    expect(JSON.parse(String(completion?.args[1]?.body))).to.deep.equal({
      handle: 'opaque-handle',
    });
    // The handle is used exactly once and never kept in browser storage.
    expect(modal.bitbucketConnectHandle).to.equal(null);
    for (const store of [localStorage, sessionStorage]) {
      for (let i = 0; i < store.length; i += 1) {
        expect(store.getItem(store.key(i)!)).to.not.contain('opaque-handle');
      }
    }
  });

  it('routes a reconnect handle to the named tracker', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/trackers?bitbucket_connect=opaque-handle&bitbucket_tracker=managed-1'
    );
    const el = await mount();
    expect(window.location.search).to.equal('');
    const modal = el.shadowRoot?.querySelector('add-tracker-modal') as any;
    expect(modal).to.exist;
    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) =>
            String(call.args[0]).includes(
              '/auth/bitbucket/trackers/managed-1/reconnect/complete'
            )
          ),
      'reconnect completion was not requested'
    );
    expect(
      fetchStub
        .getCalls()
        .some((call) =>
          String(call.args[0]).endsWith('/auth/bitbucket/complete')
        )
    ).to.equal(false);
  });

  it('shows a sanitized error and clears the parameter', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/trackers?bitbucket_error=access_denied'
    );
    const el = await mount();
    expect(window.location.search).to.equal('');
    const alert = el.shadowRoot?.querySelector(
      'sl-alert.bitbucket-connect-error'
    );
    expect(alert).to.exist;
    expect(alert?.textContent).to.contain('declined');
    expect(el.shadowRoot?.querySelector('add-tracker-modal')).to.not.exist;
  });

  it('does nothing without callback parameters', async () => {
    window.history.replaceState({}, '', '/console/trackers');
    const el = await mount();
    expect(el.shadowRoot?.querySelector('add-tracker-modal')).to.not.exist;
    expect(el.shadowRoot?.querySelector('sl-alert.bitbucket-connect-error')).to
      .not.exist;
  });
});
