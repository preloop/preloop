import { expect } from '@open-wc/testing';
import sinon from 'sinon';

import { router } from '../../router';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  setConsoleSession,
  currentConsoleSession,
} from '../../console-session';
import {
  checkSuggestion,
  clearDraft,
  takeDraft,
  type AgentSuggestion,
} from '../../components/agent-suggestion';
import { stopFill } from '../../components/agent-fill';
import './console-shell';

const ALL = [
  'create_flows',
  'view_flows',
  'view_trackers',
  'view_organizations',
  'view_projects',
  'view_ai_models',
  'view_audit_logs',
  'invite_users',
];

function suggestion(
  destination: string,
  draft: Record<string, string> = {},
  chosen: Record<string, string> = {}
): AgentSuggestion {
  return checkSuggestion({
    id: 'e'.repeat(32),
    destination,
    draft,
    chosen,
    revision: 'r1',
  }) as AgentSuggestion;
}

// The opener behind a panel suggestion, on a frame whose reads are stubbed.
describe('console-shell opens agent suggestions', () => {
  const start = window.location.href;
  let render: sinon.SinonStub;
  let shell: any;

  beforeEach(() => {
    window.history.replaceState(null, '', '/console');
    setConsoleSession({
      enabled: true,
      permissions: null,
      cache: new ConsoleReadCache({
        account: 'acct-one',
        scope: 'own',
        person: 'one',
        effectivePerson: 'one',
        accessRevision: '1',
      }),
    });
    render = sinon.stub(router, 'render').callsFake(async (href: string) => {
      window.history.pushState(null, '', href);
      (router as any).location = { pathname: href };
    });
    shell = document.createElement('console-shell');
    shell._newFrame = true;
    shell._scope = 'scope-one';
    shell._permissions = ALL;
    shell._readNavigation = async () => ({ scope: 'x' });
    shell._refreshActions = async () => ({ version: 2 });
    shell._deniedPermissionForPath = () => false;
    shell._forms = () => ({
      tree: [
        {
          id: 'audit',
          href: '/console/audit',
          links: [{ href: '/console/audit' }],
        },
      ],
      foot: [],
      actions: [{ id: 'flow.create' }],
      findActions: [],
    });
  });

  afterEach(() => {
    render.restore();
    clearDraft();
    setConsoleSession(null);
    window.history.replaceState(null, '', start);
  });

  it('opens a permitted page from its own table with a history entry for Back', async () => {
    const outcome = await shell._openSuggestion(
      suggestion('page.audit'),
      'scope-one'
    );
    expect(outcome).to.equal('opened');
    expect(
      render.calledOnceWith('/console/audit', { history: 'push' })
    ).to.equal(true);
  });

  it('refuses a page outside the permitted tree and moves nowhere', async () => {
    const outcome = await shell._openSuggestion(
      suggestion('page.rules'),
      'scope-one'
    );
    expect(outcome).to.equal('denied');
    expect(render.called).to.equal(false);
  });

  it('refuses another scope, the classic frame and a session window', async () => {
    expect(
      await shell._openSuggestion(suggestion('page.audit'), 'scope-two')
    ).to.equal('denied');
    shell._newFrame = false;
    expect(
      await shell._openSuggestion(suggestion('page.audit'), 'scope-one')
    ).to.equal('denied');
    shell._newFrame = true;
    shell._windowMode = true;
    expect(
      await shell._openSuggestion(suggestion('page.audit'), 'scope-one')
    ).to.equal('denied');
    expect(render.called).to.equal(false);
  });

  it('drops the open when the scope changes while access is checked', async () => {
    shell._readNavigation = async () => {
      shell._scope = 'scope-two';
      return { scope: 'x' };
    };
    expect(
      await shell._openSuggestion(suggestion('page.audit'), 'scope-one')
    ).to.equal('failed');
    expect(render.called).to.equal(false);
  });

  it('opens Set up review with the draft held for that form in this session only', async () => {
    const outcome = await shell._openSuggestion(
      suggestion('draft.review.setup', { repository: 'example-org/web' }),
      'scope-one'
    );
    expect(outcome).to.equal('opened');
    expect(
      render.calledOnceWith('/console/flows/new?setup=reviews', {
        history: 'push',
      })
    ).to.equal(true);
    expect(takeDraft('review.setup', {})).to.equal(null);
    expect(
      await shell._openSuggestion(
        suggestion('draft.review.setup', { repository: 'example-org/web' }),
        'scope-one'
      )
    ).to.equal('opened');
    expect(
      takeDraft('review.setup', currentConsoleSession()!.cache)
    ).to.deep.equal({ repository: 'example-org/web' });
  });

  it('leaves a different setup in progress to the page that is already open', async () => {
    const setup = document.createElement('div');
    const given: unknown[] = [];
    // The page itself decides; its own tests cover how.
    const host = Object.assign(document.createElement('review-setup'), {
      suggest: (...all: unknown[]) => given.push(all) > 0,
    });
    setup.append(host);
    document.body.append(setup);
    try {
      const ids = {
        tracker: '40000000-0000-4000-8000-000000000002',
        repository: '40000000-0000-4000-8000-000000000003',
      };
      const draft = { tracker: 'Example', repository: 'example-org/web' };
      expect(
        await shell._openSuggestion(
          suggestion('draft.review.setup', draft, ids),
          'scope-one'
        )
      ).to.equal('opened');
      expect(given).to.deep.equal([[draft, ids]]);
      expect(render.called).to.equal(false);
    } finally {
      setup.remove();
    }
  });

  it('opens a new flow with its preset, tracker and repository chosen', async () => {
    const outcome = await shell._openSuggestion(
      suggestion(
        'draft.flow.create',
        {
          preset: 'Security audit',
          tracker: 'Example GitHub',
          repository: 'example-org/web',
        },
        {
          preset: '40000000-0000-4000-8000-000000000001',
          tracker: '40000000-0000-4000-8000-000000000002',
          repository: '40000000-0000-4000-8000-000000000003',
        }
      ),
      'scope-one'
    );
    expect(outcome).to.equal('opened');
    expect(render.firstCall.args[0]).to.equal(
      '/console/flows/new?preset_id=40000000-0000-4000-8000-000000000001&trackerId=40000000-0000-4000-8000-000000000002&project=40000000-0000-4000-8000-000000000003'
    );
  });

  it('hands a budget to its editor, and never fills the editor of another', async () => {
    shell._permissions = [...ALL, 'view_cost', 'manage_budgets'];
    shell._forms = () => ({
      tree: [],
      foot: [],
      actions: [],
      findActions: [],
    });
    const host = document.createElement('div') as any;
    const editor = document.createElement('budget-policy-editor') as any;
    editor.openConsoleForm = sinon.stub().callsFake(async (request: any) => {
      const form = document.createElement('fieldset');
      form.dataset.agentForm = 'budget.edit';
      form.dataset.agentObject = request.chosen.budget;
      host.append(form);
    });
    host.append(editor);
    document.body.append(host);
    try {
      const edit = (id: string) =>
        shell._openSuggestion(
          suggestion(
            'draft.budget.edit',
            { budget: 'Account, monthly', limit_usd: '50' },
            { budget: id }
          ),
          'scope-one'
        );
      expect(await edit('40000000-0000-4000-8000-000000000004')).to.equal(
        'opened'
      );
      expect(render.firstCall.args[0]).to.equal(
        '/console/spend/budgets?dialog=set&policy=40000000-0000-4000-8000-000000000004'
      );
      const request = editor.openConsoleForm.firstCall.args[0];
      expect(request.id).to.equal('budget.edit');
      expect(request.fields).to.include('limit_usd');
      expect(await edit('40000000-0000-4000-8000-000000000005')).to.equal(
        'busy'
      );
      expect(await edit('40000000-0000-4000-8000-000000000004')).to.equal(
        'opened'
      );
      expect(editor.openConsoleForm.calledOnce).to.equal(true);
    } finally {
      stopFill();
      host.remove();
    }
  });

  it('refuses the review draft without every review permission', async () => {
    shell._permissions = ALL.filter((p) => p !== 'view_trackers');
    expect(
      await shell._openSuggestion(suggestion('draft.review.setup'), 'scope-one')
    ).to.equal('denied');
    shell._permissions = ALL;
    shell._forms = () => ({ tree: [], foot: [], actions: [], findActions: [] });
    expect(
      await shell._openSuggestion(suggestion('draft.review.setup'), 'scope-one')
    ).to.equal('denied');
    expect(render.called).to.equal(false);
    expect(takeDraft('review.setup', currentConsoleSession()!.cache)).to.equal(
      null
    );
  });

  it('hands an invitation draft to the reauthorized Add launch', async () => {
    const launch = sinon.stub().resolves();
    shell._launch = launch;
    shell._forms = () => ({
      tree: [],
      foot: [],
      actions: [{ id: 'person.invite' }],
      findActions: [],
    });
    await shell._openSuggestion(
      suggestion('draft.person.invite', { email: 'jane.doe@example.com' }),
      'scope-one'
    );
    expect(
      launch.calledOnceWith('person.invite', 'jane.doe@example.com')
    ).to.equal(true);
    shell._forms = () => ({ tree: [], foot: [], actions: [], findActions: [] });
    expect(
      await shell._openSuggestion(
        suggestion('draft.person.invite', { email: 'jane.doe@example.com' }),
        'scope-one'
      )
    ).to.equal('denied');
    expect(launch.calledOnce).to.equal(true);
  });
});
