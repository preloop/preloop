import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import type SlInput from '@shoelace-style/shoelace/dist/components/input/input.js';
import {
  getFlow,
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import type { FlowVerificationProfile } from '../../components/flow-verification-profile';
import type { PreloopFlowForm } from '../../components/preloop-flow-form';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  loadConsolePreferences,
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { resetTalkWindowsForTests } from '../../utils/talk-window';
import { Router } from '../../router';
import sinon from 'sinon';

import './flow-view';
import type { FlowView } from './flow-view';
import { flowRuntimeLabel, referenceListsSentence } from './flow-view';

describe('FlowView reference list names', () => {
  it('names one, two or more failed lists as a sentence start', () => {
    expect(referenceListsSentence(['projects'])).to.equal('Projects');
    expect(referenceListsSentence(['trackers', 'projects'])).to.equal(
      'Trackers and projects'
    );
    expect(
      referenceListsSentence(['models', 'projects', 'organizations'])
    ).to.equal('Models, projects and organizations');
  });
});

describe('FlowView model selection', () => {
  function createElement(): FlowView {
    return document.createElement('flow-view') as FlowView;
  }

  it('does not filter AI models by selected agent type', () => {
    const element = createElement() as any;
    element.flow = { name: 'Test', agent_type: 'gemini' };
    element.models = [
      { id: 'openai-1', name: 'GPT', provider_name: 'openai' },
      { id: 'anthropic-1', name: 'Claude', provider_name: 'anthropic' },
      { id: 'google-1', name: 'Gemini', provider_name: 'google' },
    ];

    expect(
      element.getSelectableModels().map((model: any) => model.id)
    ).to.deep.equal(['openai-1', 'anthropic-1', 'google-1']);
  });

  it('describes the gateway protocol selected for each harness', () => {
    const element = createElement() as any;

    expect(element.getAgentProtocolLabel('gemini')).to.equal(
      'Gemini-compatible gateway endpoint'
    );
    expect(element.getAgentProtocolLabel('codex')).to.equal(
      'OpenAI-compatible gateway endpoint'
    );
    expect(element.getAgentProtocolLabel('opencode')).to.equal(
      'OpenAI-compatible gateway endpoint'
    );
  });
});

describe('FlowView trigger summary', () => {
  function createElement(): any {
    return document.createElement('flow-view') as FlowView as any;
  }

  it('describes webhook triggers', () => {
    const element = createElement();
    element.flow = { name: 'Test', trigger_event_source: 'webhook' };
    expect(element.getTriggerSummary().label).to.equal('Webhook');
  });

  it('describes schedule triggers with the backend summary', () => {
    const element = createElement();
    element.flow = {
      name: 'Test',
      trigger_event_source: 'schedule',
      schedule_config: {
        type: 'daily',
        at: '09:00',
        timezone: 'Europe/Athens',
      },
      schedule_state: {
        active: true,
        type: 'daily',
        description: 'Daily at 09:00 (Europe/Athens)',
        timezone: 'Europe/Athens',
        next_run_at: '2026-08-17T06:00:00+00:00',
      },
    };
    expect(element.getTriggerSummary().label).to.equal(
      'Daily at 09:00 (Europe/Athens)'
    );
  });

  it('falls back to a generic label when schedule state is missing', () => {
    const element = createElement();
    element.flow = {
      name: 'Test',
      trigger_event_source: 'schedule',
      schedule_config: { type: 'daily', at: '09:00', timezone: 'UTC' },
    };
    expect(element.getTriggerSummary().label).to.equal('Schedule');
  });

  it('humanises tracker event ids the way the list does', () => {
    // The list said "Pull request opened, Pull request updated" while this
    // page printed "pull_request_opened, pull_request_updated" for the same
    // flow. Both now read the trigger through one function.
    const element = createElement();
    element.trackers = [{ id: 'tracker-1', name: 'GitHub - preloop' }];
    element.flow = {
      name: 'Test',
      trigger_event_source: 'tracker-1',
      trigger_event_types: ['pull_request_opened', 'pull_request_updated'],
    };
    expect(element.getTriggerSummary().label).to.equal(
      'GitHub - preloop \u00b7 Pull request opened, Pull request updated'
    );
  });
});

describe('FlowView runtime label', () => {
  it('names a runtime as the flow form names it', () => {
    expect(flowRuntimeLabel('opencode')).to.equal('OpenCode');
    expect(flowRuntimeLabel('codex')).to.equal('Codex CLI');
    expect(flowRuntimeLabel('gemini')).to.equal('Gemini CLI');
    // An id nobody has a label for is still better than an empty chip.
    expect(flowRuntimeLabel('some_new_runtime')).to.equal('some_new_runtime');
    expect(flowRuntimeLabel('')).to.equal('Unknown');
  });
});

describe('FlowView recent executions', () => {
  it('says how long the flow has been failing above its runs', async () => {
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flow = {
      id: 'flow-1',
      name: 'Merge Request Reviewer',
      agent_type: 'codex',
      trigger_event_source: 'webhook',
    };
    element.recentExecutions = [
      {
        id: 'e-2',
        status: 'FAILED',
        failure_category: 'repository_access',
        start_time: new Date(Date.now() - 3600_000).toISOString(),
      },
      {
        id: 'e-1',
        status: 'FAILED',
        failure_category: 'repository_access',
        start_time: new Date(Date.now() - 3 * 86400_000).toISOString(),
      },
    ];
    document.body.appendChild(element);
    await element.updateComplete;
    try {
      const banner = element.shadowRoot!.querySelector(
        '[data-testid="flow-failing-since"]'
      ) as HTMLElement;
      expect(banner, 'failing banner').to.exist;
      const text = banner.textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain('The last 2 runs failed');
      expect(text).to.contain('repository access');
      expect(text).to.contain('failing since 3d ago');
      // Ten loaded failures: the streak may be longer than the window.
      element.recentExecutions = Array.from({ length: 10 }, (_, i) => ({
        id: `e-${i}`,
        status: 'FAILED',
        failure_category: 'repository_access',
        start_time: new Date(Date.now() - i * 86400_000).toISOString(),
      }));
      await element.updateComplete;
      const longer = element
        .shadowRoot!.querySelector('[data-testid="flow-failing-since"]')!
        .textContent!.replace(/\s+/g, ' ');
      expect(longer).to.contain('At least the last 10 runs failed');
      expect(longer).to.contain('failing since at least');
    } finally {
      element.remove();
    }
  });

  it('names what each run was about, since they all share the flow name', async () => {
    // Every row on this page is the same flow: without a subject the table
    // is three timestamps and a status, and a reader cannot pick a run.
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flow = {
      id: 'flow-1',
      name: 'PR Reviewer',
      agent_type: 'codex',
      trigger_event_source: 'webhook',
    };
    element.recentExecutions = [
      {
        id: 'dee1da93-6d1e-4c0e-9f3a-2b1d0c4e5f60',
        status: 'FAILED',
        start_time: '2026-03-09T10:00:00Z',
        end_time: '2026-03-09T10:02:00Z',
        trigger_subject: 'spacecode/preloop-ios !17 · Merge Request Updated',
        trigger_subject_url:
          'https://gitlab.com/spacecode/preloop-ios/-/merge_requests/17',
      },
    ];
    document.body.appendChild(element);
    await element.updateComplete;

    try {
      const headers = Array.from(
        element.shadowRoot!.querySelectorAll('.executions-table thead th')
      ).map((th: any) => (th.textContent || '').trim());
      // The Actions column is gone: the row itself opens the run, so the
      // View button only repeated a route the row already offers.
      expect(headers).to.eql(['Subject', 'Status', 'Started', 'Duration']);

      const link = element.shadowRoot!.querySelector(
        '.executions-table .subject-cell a'
      )!;
      // A failed run is the solid danger pill here too, as on the
      // executions list and the flows list (02-8).
      const chip = element.shadowRoot!.querySelector(
        '.executions-table sl-badge.chip'
      )!;
      expect(chip.classList.contains('solid')).to.be.true;

      expect(link.textContent).to.contain('spacecode/preloop-ios !17');
      expect(link.getAttribute('href')).to.equal(
        'https://gitlab.com/spacecode/preloop-ios/-/merge_requests/17'
      );
    } finally {
      element.remove();
    }
  });
});

describe('FlowView interactive conversation rows', () => {
  it('says a live conversation is waiting and links its Talk window', async () => {
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flow = {
      id: 'flow-1',
      name: 'Example flow',
      agent_type: 'opencode',
      trigger_event_source: 'webhook',
      agent_config: {},
    };
    element.recentExecutions = [
      {
        id: 'execution-live',
        status: 'RUNNING',
        start_time: '2026-03-09T10:00:00Z',
      },
      {
        id: 'execution-done',
        status: 'RUNNING',
        start_time: '2026-03-09T09:00:00Z',
      },
    ];
    const conversation = (id: string, execution: string, state: string) => ({
      id,
      flow_id: 'flow-1',
      owner_user_id: 'owner-1',
      execution_id: execution,
      state,
      notice: '',
      can_write: true,
      turns: 1,
      max_turns: 30,
      idle_deadline: null,
      messages: [],
    });
    element.conversationsByExecution = new Map([
      [
        'execution-live',
        conversation('conversation-live', 'execution-live', 'waiting'),
      ],
      [
        'execution-done',
        conversation('conversation-done', 'execution-done', 'ended'),
      ],
    ]);
    document.body.appendChild(element);
    await element.updateComplete;
    try {
      const rows = element.shadowRoot!.querySelectorAll(
        '.executions-table tbody tr'
      );
      expect(rows[0].textContent).to.contain('Conversation · Waiting for you');
      expect(rows[0].textContent).not.to.contain('Running');
      const talk = [...rows[0].querySelectorAll('a')].find(
        (a: any) => a.textContent.trim() === 'Open Talk'
      ) as HTMLAnchorElement;
      expect(talk.getAttribute('href')).to.equal(
        '/console/flow-conversations/conversation-live/talk'
      );
      // A finished conversation falls back to the execution's own status.
      expect(rows[1].textContent).not.to.contain('Conversation ·');
    } finally {
      element.remove();
    }
  });
});

describe('FlowView conversation row refresh', () => {
  afterEach(() => sinon.restore());

  it('loads conversations for an interactive flow and lets a finished run fall back', async () => {
    localStorage.setItem('accessToken', 'test-token');
    const conversation = {
      id: 'conversation-live',
      flow_id: 'flow-1',
      owner_user_id: 'owner-1',
      execution_id: 'execution-live',
      state: 'working',
      notice: '',
      can_write: true,
      turns: 1,
      max_turns: 30,
      idle_deadline: null,
      messages: [],
    };
    const fetch = sinon.stub(window, 'fetch').callsFake(
      async () =>
        new Response(JSON.stringify([conversation]), {
          headers: { 'Content-Type': 'application/json' },
        })
    );
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flowId = 'flow-1';
    element.flow = {
      id: 'flow-1',
      name: 'Example flow',
      agent_type: 'opencode',
      trigger_event_source: 'webhook',
      agent_config: { interactive: { enabled: true } },
    };
    element.recentExecutions = [
      {
        id: 'execution-live',
        status: 'RUNNING',
        start_time: '2026-03-09T10:00:00Z',
      },
    ];
    document.body.appendChild(element);
    try {
      await element.loadExecutionConversations(element.flowLoadGeneration);
      await element.updateComplete;
      const url = String(
        fetch
          .getCalls()
          .find((call) => String(call.args[0]).includes('flow-conversations'))!
          .args[0]
      );
      expect(url).to.contain('flow_id=flow-1');
      const row = () =>
        element.shadowRoot!.querySelector('.executions-table tbody tr')!;
      expect(row().textContent).to.contain('Conversation · Working');

      // A stale generation is dropped.
      fetch.callsFake(
        async () =>
          new Response(
            JSON.stringify([{ ...conversation, state: 'waiting' }]),
            {
              headers: { 'Content-Type': 'application/json' },
            }
          )
      );
      await element.loadExecutionConversations(element.flowLoadGeneration - 1);
      await element.updateComplete;
      expect(row().textContent).to.contain('Conversation · Working');

      // The socket marks the run finished before the snapshot is refreshed.
      element.recentExecutions = [
        {
          id: 'execution-live',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:05:00Z',
        },
      ];
      await element.updateComplete;
      expect(row().textContent).not.to.contain('Conversation ·');
      expect(row().textContent).not.to.contain('Open Talk');
    } finally {
      element.remove();
      localStorage.clear();
    }
  });

  it('does not ask for conversations when the flow is not interactive', async () => {
    const fetch = sinon.stub(window, 'fetch');
    const element = document.createElement('flow-view') as any;
    element.flowId = 'flow-1';
    element.flow = { id: 'flow-1', agent_config: {} };
    await element.loadExecutionConversations(element.flowLoadGeneration);
    expect(
      fetch
        .getCalls()
        .some((call) => String(call.args[0]).includes('flow-conversations'))
    ).to.equal(false);
  });
});

describe('FlowView compact counts (U-01)', () => {
  it('states the executions total compactly with the exact count in the title', async () => {
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flowId = 'flow-1';
    element.flow = {
      id: 'flow-1',
      name: 'PR Reviewer',
      agent_type: 'codex',
      execution_stats: { total_execs: 1998, running_execs: 0 },
    };
    element.recentExecutions = [
      {
        id: 'dee1da93-6d1e-4c0e-9f3a-2b1d0c4e5f60',
        status: 'SUCCEEDED',
        start_time: '2026-03-09T10:00:00Z',
        end_time: '2026-03-09T10:02:00Z',
      },
    ];
    document.body.appendChild(element);
    await element.updateComplete;
    try {
      const link = element.shadowRoot!.querySelector('.all-executions a')!;
      expect((link.textContent || '').trim()).to.equal(
        'View all 2K executions'
      );
      expect(link.getAttribute('title')).to.equal('1,998 executions');
    } finally {
      element.remove();
    }
  });
});

describe('FlowView summary strip (F-02)', () => {
  const granted = ['view_flows', 'view_cost'];
  let permissions: string[] | null;
  let cost: number | string | null | undefined;
  let account: string;
  let profileStatus: number;
  let profileDelay: Promise<void> | undefined;
  let flowDelay: Promise<void> | undefined;
  let privateHistory: boolean;
  let emptyFlow: 'enabled' | 'paused' | 'retired' | undefined;
  let verification: boolean;
  let retired: boolean;
  let writeDelay: Promise<void> | undefined;
  let conflict: boolean;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    permissions = granted;
    cost = 1.25;
    account = 'account';
    profileStatus = 200;
    privateHistory = false;
    emptyFlow = undefined;
    verification = retired = conflict = false;
    writeDelay = undefined;
    profileDelay = flowDelay = undefined;
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
      if (
        verification &&
        init?.method === 'PUT' &&
        path.endsWith('/flows/flow-1')
      ) {
        expect(new Headers(init.headers).get('If-Match')).to.equal('"3"');
        await writeDelay;
        if (conflict) return Response.json({}, { status: 412 });
        return Response.json({
          ...JSON.parse(String(init.body)),
          id: 'flow-1',
          account_id: 'account',
          revision: 4,
          execution_stats: privateHistory
            ? { total_execs: 23, estimated_cost: 9 }
            : null,
          recent_commit_trigger_skips: [],
        });
      }
      expect(init?.method || 'GET').to.equal('GET');
      if (path.endsWith('/console/me'))
        return Response.json({}, { status: 404 });
      if (path.endsWith('/auth/users/me')) {
        const profile = { id: 'member', account_id: 'account', permissions };
        await profileDelay;
        return Response.json(profile, { status: profileStatus });
      }
      if (path.endsWith('/flows/flow-1')) {
        const stats = {
          total_execs: 17,
          running_execs: 1,
          estimated_cost: cost,
        };
        const hidden = privateHistory;
        await flowDelay;
        return Response.json({
          id: 'flow-1',
          account_id: account,
          name: 'Example',
          trigger_event_source: 'webhook',
          ...(verification && {
            revision: 3,
            is_enabled: false,
            retired_at: retired ? '2026-01-01T00:00:00Z' : null,
            git_clone_config: {
              enabled: true,
              verification: {
                mode: 'gate',
                profile: {
                  version: 'v1',
                  profile_id: 'web',
                  always: [],
                  rules: [],
                  unknown_default: [
                    {
                      id: 'web',
                      command: 'npm test',
                      reason: 'Run tests',
                      scope: 'web',
                      timeout_seconds: 300,
                    },
                  ],
                },
              },
            },
            effective_publication_policy: {
              mode: 'sandbox_gated',
              configured_check_ids: ['web'],
              blockers: [],
            },
          }),
          execution_stats: hidden
            ? null
            : emptyFlow
              ? { total_execs: 0, running_execs: 0 }
              : stats,
          ...(emptyFlow && {
            is_enabled: emptyFlow === 'enabled',
            retired_at: emptyFlow === 'retired' ? '2026-01-01T00:00:00Z' : null,
          }),
          recent_commit_trigger_skips: hidden
            ? [
                {
                  commit_sha: 'abc123',
                  existing_execution_id: 'private-run',
                  timestamp: '2026-01-01T00:00:00Z',
                },
              ]
            : [],
        });
      }
      if (path.endsWith('/flows/executions')) {
        if (emptyFlow) return Response.json([]);
        return Response.json([
          {
            id: 'run-1',
            status: 'RUNNING',
            start_time: '2026-01-01T00:00:00Z',
          },
        ]);
      }
      return Response.json([]);
    });
  });

  afterEach(() => {
    sinon.restore();
    setConsoleSession(null);
    localStorage.removeItem('accessToken');
  });

  async function mount(): Promise<FlowView> {
    const view = await fixture<FlowView>(
      html`<flow-view flowId="flow-1"></flow-view>`
    );
    if (!flowDelay) await waitForLink(view);
    return view;
  }

  async function waitForLink(view: FlowView): Promise<void> {
    await waitUntil(
      () => !!view.shadowRoot!.querySelector('.all-executions a')
    );
  }

  function strip(view: FlowView): string {
    return (
      view.shadowRoot!.querySelector('.flow-summary-strip')?.textContent ?? ''
    );
  }

  function expectCountsOnly(view: FlowView): void {
    expect(strip(view)).to.include('17 runs').and.include('1 running');
    expect(strip(view)).not.to.include('$');
    expect(view.shadowRoot!.querySelector('.flow-summary-strip [title*="$"]'))
      .to.be.null;
    const link = view.shadowRoot!.querySelector('.all-executions a')!;
    expect(link.textContent).to.include('View all 17 executions');
    expect(link.getAttribute('href')).to.include('flow_id=flow-1');
  }

  describe('verification commands', () => {
    const editorGrants = ['view_flows', 'edit_flows'];
    const session = () => ({
      enabled: false,
      permissions: editorGrants,
      cache: new ConsoleReadCache({
        account: 'account',
        person: 'member',
        effectivePerson: 'member',
        scope: 'example',
        accessRevision: 'editor',
      }),
    });

    const initialUrl = location.href;
    afterEach(() => {
      resetConsolePreferencesForTest();
      history.replaceState(null, '', initialUrl);
    });

    async function openHost(setup = false) {
      verification = true;
      if (setup) {
        setNewConsoleForTest(true);
        history.replaceState(null, '', '/console/flows/flow-1?tab=setup');
      }
      await getUserProfile();
      const view = await fixture<FlowView>(
        html`<flow-view flowId="flow-1"></flow-view>`
      );
      const find = () =>
        view.shadowRoot!.querySelector<FlowVerificationProfile>(
          'flow-verification-profile'
        );
      await waitUntil(() => !!find());
      const editor = find()!;
      expect(
        view.shadowRoot!.querySelectorAll('flow-verification-profile')
      ).to.have.length(1);
      await editor.updateComplete;
      const button = (label: string) =>
        Array.from(editor.shadowRoot!.querySelectorAll('sl-button')).find(
          (b) => b.textContent?.trim() === label
        );
      const command = () =>
        editor.shadowRoot!.querySelector<HTMLInputElement>('[label="Command"]');
      async function change() {
        button('Edit commands')!.click();
        await editor.updateComplete;
        command()!.value = 'npm run check';
        command()!.dispatchEvent(new Event('sl-input'));
        await editor.updateComplete;
      }
      return { view, editor, button, command, change };
    }

    it('keeps a Setup draft through renewal and invalidates only definition and list reads', async () => {
      permissions = editorGrants;
      const frame = { ...session(), enabled: true };
      setConsoleSession(frame);
      const { view, editor, button, command, change } = await openHost(true);
      await change();
      let release!: () => void;
      profileDelay = new Promise((resolve) => (release = resolve));
      invalidateApiCaches('refresh');
      await view.updateComplete;
      await editor.updateComplete;
      expect(button('Save commands')!.disabled).to.be.true;
      setConsoleSession({ ...frame });
      release();
      await getUserProfile();
      await view.updateComplete;
      await editor.updateComplete;
      expect(command()?.value).to.equal('npm run check');
      const invalidate = sinon.spy(frame.cache, 'invalidate');
      const cases = view['cases'];
      const subscription = view['unsubscribe'];
      button('Save commands')!.click();
      await waitUntil(() => editor.flow.revision === 4);
      expect(invalidate.calledOnceWithExactly('flow', 'flows')).to.be.true;
      expect(view['cases'] === cases && !!cases?.length).to.be.true;
      expect(view['unsubscribe'] === subscription && !!subscription).to.be.true;
      expect(view['canViewCost']).to.be.false;
      expect(editor.flow.execution_stats?.total_execs).to.equal(17);
      expect(editor.flow.is_enabled).to.be.false;
      // A late, older GET may refresh activity only.
      await view['loadFlowData']();
      expect(view['flow'].revision).to.equal(4);
      expect(
        view['flow'].git_clone_config?.verification?.profile.unknown_default[0]
          .command
      ).to.equal('npm run check');
    });

    it('shows cached Setup commands but waits for a confirmed revision to edit', async () => {
      permissions = editorGrants;
      privateHistory = true;
      const frame = { ...session(), enabled: true };
      setConsoleSession(frame);
      const first = await openHost(true);
      first.view.remove();
      let release!: () => void;
      flowDelay = new Promise((resolve) => (release = resolve));
      const { view, editor, button, change } = await openHost(true);
      expect(editor.shadowRoot!.textContent).to.contain('npm test');
      expect(!!button('Edit commands')).to.be.false;
      release();
      await waitUntil(() => !!button('Edit commands'));
      await change();
      button('Save commands')!.click();
      await waitUntil(() => editor.flow.revision === 4);
      expect(editor.flow.execution_stats).to.be.null;
      expect(view['cases']).to.be.null;
      expect(view['casesTotal']).to.be.null;
      expect(view['recentExecutions']).to.be.empty;
      expect(view['unsubscribe']).to.be.undefined;
      expect(view['flow'].recent_commit_trigger_skips).to.be.empty;
    });

    it('keeps Setup read-only under either edit veto or retirement', async () => {
      permissions = editorGrants;
      const frame = { ...session(), enabled: true };
      setConsoleSession({ ...frame, permissions: granted });
      const { view, editor, button } = await openHost(true);
      expect(!!button('Edit commands')).to.be.false;
      permissions = granted;
      setConsoleSession(frame);
      invalidateUserProfileCache();
      await getUserProfile();
      await view.updateComplete;
      await editor.updateComplete;
      expect(!!button('Edit commands')).to.be.false;
      view.remove();
      retired = true;
      permissions = editorGrants;
      invalidateUserProfileCache();
      frame.cache.invalidate('flow');
      const other = await openHost(true);
      expect(!!other.button('Edit commands')).to.be.false;
    });

    it('keeps the refused Setup draft and its original revision for recovery', async () => {
      permissions = editorGrants;
      conflict = true;
      setConsoleSession({ ...session(), enabled: true });
      const { editor, button, command, change } = await openHost(true);
      await change();
      button('Save commands')!.click();
      await waitUntil(() => !!editor.shadowRoot!.querySelector('[role=alert]'));
      expect(command()?.value).to.equal('npm run check');
      expect(button('Save commands')!.disabled).to.be.true;
      expect(editor.flow.revision).to.equal(3);
    });

    it('discards an in-flight reply when Setup changes reader scope', async () => {
      permissions = editorGrants;
      setConsoleSession({ ...session(), enabled: true });
      const { editor, button, change } = await openHost(true);
      await change();
      let release!: () => void;
      writeDelay = new Promise((resolve) => (release = resolve));
      const updated = sinon.spy();
      editor.addEventListener('flow-updated', updated);
      button('Save commands')!.click();
      await waitUntil(() =>
        (window.fetch as sinon.SinonStub)
          .getCalls()
          .some((c) => c.args[1]?.method === 'PUT')
      );
      setConsoleSession({ ...session(), enabled: true });
      release();
      await waitUntil(() => !editor['saving']);
      expect(updated.called).to.be.false;
      expect(editor.flow.revision).to.equal(3);
    });

    it('loads the replacement Classic scope without transferring the open draft', async () => {
      permissions = editorGrants;
      setConsoleSession(session());
      const { view, editor, change } = await openHost();
      await change();
      setConsoleSession(session());
      const replacement = () =>
        view.shadowRoot!.querySelector<FlowVerificationProfile>(
          'flow-verification-profile'
        );
      await waitUntil(() => !!replacement() && replacement() !== editor);
      const next = replacement()!;
      await next.updateComplete;
      expect(next.editable).to.be.true;
      expect(next.shadowRoot!.querySelector('[label="Command"]')).to.be.null;
      expect(next.shadowRoot!.textContent).to.contain('npm test');
      expect(editor.isConnected).to.be.false;
    });

    it('preserves a priced Classic read when the write omits activity', async () => {
      permissions = [...editorGrants, 'view_cost'];
      setConsoleSession({ ...session(), permissions });
      const { view, editor, change, button } = await openHost();
      await waitForLink(view);
      const before = strip(view);
      expect(before).to.include('$1.25 est.');
      await change();
      button('Save commands')!.click();
      await waitUntil(() => editor.flow.revision === 4);
      expect(strip(view)).to.equal(before);
      permissions = editorGrants;
      invalidateUserProfileCache();
      await getUserProfile();
      await view.updateComplete;
      expectCountsOnly(view);
      expect(editor.editable).to.be.true;
    });

    it('keeps verification writes out of private history', async () => {
      privateHistory = true;
      permissions = [...editorGrants, 'view_cost'];
      const { view, editor, button, change } = await openHost();
      await change();
      button('Save commands')!.click();
      await waitUntil(() => editor.flow.revision === 4);
      expect(strip(view)).to.equal('');
      expect(editor.flow.execution_stats).to.be.null;
      expect(
        view.shadowRoot!.querySelector('[data-recent-executions]')!.textContent
      ).to.include('Execution history unavailable');
      expect(
        view.shadowRoot!.querySelectorAll('[href*="private-run"]').length
      ).to.equal(0);
    });

    it('keeps the verification draft through renewal and preserves visible activity on save', async () => {
      permissions = editorGrants;
      const frame = session();
      setConsoleSession(frame);
      const { view, editor, button, command, change } = await openHost();
      await change();
      let release!: () => void;
      profileDelay = new Promise((resolve) => (release = resolve));
      invalidateApiCaches('refresh');
      await view.updateComplete;
      await editor.updateComplete;
      expect(command()?.value).to.equal('npm run check');
      expect(button('Save commands')!.disabled).to.be.true;
      setConsoleSession({ ...frame });
      release();
      await getUserProfile();
      await view.updateComplete;
      await editor.updateComplete;
      expect(command()?.value).to.equal('npm run check');
      button('Save commands')!.click();
      await waitUntil(() => editor.flow.revision === 4);
      expectCountsOnly(view);
      expect(
        editor.flow.git_clone_config!.verification!.profile.unknown_default[0]
          .command
      ).to.equal('npm run check');
    });

    it('requires both verification edit grants and drops a revoked draft', async () => {
      const frame = session();
      setConsoleSession({ ...frame, permissions: granted });
      permissions = editorGrants;
      const { view, editor, button, change, command } = await openHost();
      expect(!!button('Edit commands')).to.be.false;
      setConsoleSession(frame);
      view.requestUpdate();
      await view.updateComplete;
      await editor.updateComplete;
      await change();
      permissions = granted;
      invalidateUserProfileCache();
      await getUserProfile();
      await view.updateComplete;
      await editor.updateComplete;
      expect(!!button('Edit commands')).to.be.false;
      expect(!!command()).to.be.false;
    });

    it('rechecks verification access at the click when the profile expired', async () => {
      permissions = editorGrants;
      const { view, editor, button, change } = await openHost();
      await change();
      invalidateUserProfileCache();
      permissions = granted;
      button('Save commands')!.click();
      await getUserProfile();
      await view.updateComplete;
      await editor.updateComplete;
      expect(!!button('Edit commands')).to.be.false;
      expect(editor.flow.revision).to.equal(3);
      expect(
        (window.fetch as sinon.SinonStub)
          .getCalls()
          .some((call) => call.args[1]?.method === 'PUT')
      ).to.be.false;
    });

    it('ignores stale, foreign and out-of-scope verification replies', async () => {
      permissions = editorGrants;
      setConsoleSession(session());
      const { view, editor } = await openHost();
      const original = editor.flow;
      async function reply(patch: Record<string, unknown>) {
        editor.dispatchEvent(
          new CustomEvent('flow-updated', {
            detail: { flow: { ...original, revision: 4, ...patch } },
          })
        );
        await view.updateComplete;
        expect(editor.flow === original).to.be.true;
      }
      await reply({ id: 'different' });
      await reply({ account_id: 'another' });
      await reply({ revision: 2 });
      await reply({ revision: undefined });
      setConsoleSession(session());
      await reply({});
    });
  });

  for (const [state, grant, hint] of [
    ['enabled', 'execute_flows', 'Run now starts one.'],
    ['paused', 'edit_flows', 'Choose Resume before starting a run.'],
    [
      'retired',
      'edit_flows',
      'Restore it, then Resume, before starting a run.',
    ],
  ] as const) {
    it(`updates empty history guidance for ${state} flows on refresh`, async () => {
      emptyFlow = state;
      permissions = ['view_flows', 'execute_flows', 'edit_flows'];
      invalidateUserProfileCache();
      await Promise.all([loadConsolePreferences(), getUserProfile()]);
      const view = await fixture<FlowView>(
        html`<flow-view flowId="flow-1"></flow-view>`
      );
      const message = () =>
        view
          .shadowRoot!.querySelector('[data-recent-executions] p')
          ?.textContent?.replace(/\s+/g, ' ')
          .trim();
      await waitUntil(() => !!message());
      expect(message()).to.equal(`No executions yet. ${hint}`);

      permissions = permissions.filter((permission) => permission !== grant);
      invalidateApiCaches('refresh');
      await getUserProfile();
      await view.updateComplete;
      expect(message()).to.equal('No executions yet.');
      invalidateUserProfileCache();
    });
  }

  it('keeps private history distinct from an empty flow', async () => {
    privateHistory = true;
    await Promise.all([loadConsolePreferences(), getUserProfile()]);
    const view = await fixture<FlowView>(
      html`<flow-view flowId="flow-1"></flow-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-flow-details]'));
    const recent = root.querySelector('[data-recent-executions]')!;
    expect(recent.textContent).to.include('Execution history unavailable');
    expect(recent.textContent).not.to.include('No executions yet');
    expect(recent.querySelector('a')).to.be.null;
    expect(root.querySelectorAll('[href*="private-run"]').length).to.equal(0);
    expect(root.querySelectorAll('flow-ci-health-card').length).to.equal(0);
    expect(root.querySelector('.flow-summary-strip')).to.be.null;
    expect(
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .some((call) => String(call.args[0]).includes('/flows/executions'))
    ).to.be.false;
  });

  for (const value of [null, undefined, 0]) {
    it(`distinguishes a reported zero from unavailable spend (${value})`, async () => {
      permissions = null;
      cost = value;
      await Promise.all([loadConsolePreferences(), getUserProfile()]);
      const view = await mount();
      if (value === 0) expect(strip(view)).to.include('$0.00 est.');
      else expectCountsOnly(view);
    });
  }

  it('withholds a malformed price and a price belonging to another account', async () => {
    await getUserProfile();
    cost = '1.25';
    const view = await mount();
    expectCountsOnly(view);
    view.remove();
    cost = 1.25;
    account = 'other';
    expectCountsOnly(await mount());
  });

  it('lets a scoped frame veto a priced profile and legacy response', async () => {
    setConsoleSession({
      enabled: false,
      permissions: ['view_flows'],
      cache: new ConsoleReadCache({
        account: 'account',
        person: 'member',
        effectivePerson: 'member',
        scope: 'example',
        accessRevision: 'viewer',
      }),
    });
    await getUserProfile();
    const view = await mount();
    expectCountsOnly(view);
  });

  it('keeps the count and link on a missing profile', async () => {
    profileStatus = 404;
    const view = await mount();
    expectCountsOnly(view);
  });

  it('waits for the Classic profile and withdraws spend on renewal', async () => {
    let release!: () => void;
    profileDelay = new Promise((resolve) => (release = resolve));
    const view = await mount();
    expectCountsOnly(view);
    release();
    await waitUntil(() => strip(view).includes('$1.25 est.'));
    permissions = ['view_flows'];
    invalidateApiCaches('refresh');
    await view.updateComplete;
    expectCountsOnly(view);
    await getUserProfile();
    await view.updateComplete;
    expectCountsOnly(view);
  });

  it('shares pending detail only within the same profile across mounts', async () => {
    await getUserProfile();
    let release!: () => void;
    flowDelay = new Promise((resolve) => (release = resolve));
    const original = await mount();
    const shared = getFlow('flow-1');
    original.remove();

    permissions = ['view_flows'];
    invalidateUserProfileCache();
    await getUserProfile();
    privateHistory = true;
    flowDelay = undefined;
    const replacement = await fixture<FlowView>(
      html`<flow-view flowId="flow-1"></flow-view>`
    );
    release();
    expect((await shared).execution_stats.total_execs).to.equal(17);
    await waitUntil(
      () => !!replacement.shadowRoot!.querySelector('[data-flow-details]')
    );
    const reads = (window.fetch as sinon.SinonStub)
      .getCalls()
      .filter(({ args }) => String(args[0]).endsWith('/flows/flow-1'));
    expect(reads).to.have.length(2);
    expect(replacement.shadowRoot!.textContent).to.include(
      'Execution history unavailable'
    );
    expect(strip(replacement)).to.equal('');
  });

  it('keeps an unsaved name and unload guard through Cost loss and cache reset', async () => {
    const original = location.href;
    history.replaceState(null, '', '?edit=true');
    try {
      permissions = [...granted, 'edit_flows'];
      const view = await fixture<FlowView>(
        html`<flow-view flowId="flow-1"></flow-view>`
      );
      const editor = () =>
        view.shadowRoot!.querySelector<PreloopFlowForm>('preloop-flow-form');
      const field = () =>
        editor()?.shadowRoot!.querySelector<SlInput>(
          'sl-input[data-field="name"]'
        );
      await waitUntil(() => field()?.value === 'Example');
      const form = editor()!;
      field()!.value = 'Pending edit';
      field()!.dispatchEvent(new Event('sl-input'));
      await form.updateComplete;
      expect(form.isDirty).to.be.true;
      permissions = ['view_flows', 'edit_flows'];
      invalidateUserProfileCache();
      await getUserProfile();
      await view.updateComplete;
      await form.updateComplete;
      expect(field()!.value).to.equal('Pending edit');
      invalidateApiCaches();
      await view.updateComplete;
      await form.updateComplete;
      expect(editor() === form).to.be.true;
      expect(field()!.value).to.equal('Pending edit');
      expect(form.isDirty).to.be.true;
      const unload = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(unload);
      expect(unload.defaultPrevented).to.be.true;
    } finally {
      history.replaceState(null, '', original);
    }
  });

  it('does not revive a delayed amount after loss and restoration of access', async () => {
    await getUserProfile();
    let release!: () => void;
    flowDelay = new Promise((resolve) => (release = resolve));
    const view = await mount();
    for (const next of [['view_flows'], granted]) {
      permissions = next;
      invalidateUserProfileCache();
      await getUserProfile();
    }
    release();
    await waitForLink(view);
    expectCountsOnly(view);
  });

  it('states runs, spend and how the recent runs went, sample named', async () => {
    await getUserProfile();
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flowId = 'flow-1';
    element.flow = {
      id: 'flow-1',
      name: 'PR Reviewer',
      agent_type: 'codex',
      execution_stats: {
        total_execs: 1998,
        running_execs: 1,
        estimated_cost: 42.5,
      },
    };
    const minutesAgo = (m: number) =>
      new Date(Date.now() - m * 60_000).toISOString();
    element.recentExecutions = [
      {
        id: 'e1',
        status: 'FAILED',
        start_time: minutesAgo(10),
        end_time: minutesAgo(8),
      },
      {
        id: 'e2',
        status: 'SUCCEEDED',
        start_time: minutesAgo(60),
        end_time: minutesAgo(56),
      },
      {
        id: 'e3',
        status: 'SUCCEEDED',
        start_time: minutesAgo(120),
        end_time: minutesAgo(118),
      },
      { id: 'e4', status: 'RUNNING', start_time: minutesAgo(1) },
      // A legacy terminal run with no end time has no duration to average.
      { id: 'e5', status: 'SUCCEEDED', start_time: minutesAgo(9000) },
    ];
    document.body.appendChild(element);
    await element.updateComplete;
    try {
      const strip = element.shadowRoot!.querySelector(
        '[data-testid="flow-summary-strip"]'
      ) as HTMLElement;
      expect(strip, 'summary strip').to.exist;
      const text = (strip.textContent || '').replace(/\s+/g, ' ').trim();
      expect(text).to.contain('2K runs');
      expect(text).to.contain('1 running');
      expect(text).to.contain('Lifetime spend $42.50 est.');
      // Four finished runs in the sample: one failed.
      expect(text).to.contain('25% failed in 4 recent finished runs');
      expect(text).to.contain('avg 2m 40s');
      expect(text).to.contain('last success 1h ago');
      const sample = strip.querySelector(
        '[data-testid="flow-summary-sample"]'
      )!;
      expect(sample.getAttribute('title')).to.contain('last 4 finished runs');
    } finally {
      element.remove();
    }
  });

  it('shows the governor hold with what it measured (#2542)', async () => {
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flowId = 'flow-1';
    element.flow = {
      id: 'flow-1',
      name: 'Nightly triage',
      agent_type: 'codex',
      execution_stats: {
        total_execs: 3,
        running_execs: 0,
        estimated_cost: 0,
        held_since: new Date(Date.now() - 3600_000).toISOString(),
        held_by: 'bot_pr_cap',
        hold: {
          held_by: 'bot_pr_cap',
          rule_type: 'open_pull_requests',
          measured: 8,
          threshold: 6,
          repository: 'acme/app',
          policy_revision: 3,
        },
      },
    };
    element.recentExecutions = [];
    document.body.appendChild(element);
    await element.updateComplete;
    try {
      const held = element.shadowRoot!.querySelector(
        '[data-testid="flow-summary-held"]'
      ) as HTMLElement;
      expect(held, 'held line').to.exist;
      const text = (held.textContent || '').replace(/\s+/g, ' ').trim();
      expect(text).to.match(
        /^Held by bot_pr_cap since .+ \(8 open pull requests, cap 6\)$/
      );
    } finally {
      element.remove();
    }
  });
});

describe('FlowView recent executions width (B-09)', () => {
  it('gives the subject the slack instead of a quarter of the table', async () => {
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flow = { id: 'flow-1', name: 'PR Reviewer', agent_type: 'codex' };
    element.recentExecutions = [
      {
        id: 'dee1da93-6d1e-4c0e-9f3a-2b1d0c4e5f60',
        status: 'SUCCEEDED',
        start_time: '2026-03-09T10:00:00Z',
        end_time: '2026-03-09T10:02:00Z',
        trigger_subject:
          'example/example #1203 · Pull request synchronize · 949d625b',
        trigger_subject_url: 'https://example.com/example/example/pull/1203',
      },
    ];
    const host = document.createElement('div');
    host.style.width = '760px';
    host.appendChild(element);
    document.body.appendChild(host);
    await element.updateComplete;
    try {
      const table = element.shadowRoot!.querySelector(
        '.executions-table'
      ) as HTMLElement;
      const subject = table.querySelector('td.subject-cell') as HTMLElement;
      expect(subject.clientWidth).to.be.at.least(table.clientWidth * 0.5);
    } finally {
      host.remove();
    }
  });
});

describe('FlowView detail page language', () => {
  /** A rendered detail page for one flow, torn down by the caller. */
  async function renderDetail(overrides: Record<string, unknown> = {}) {
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flowId = 'flow-1';
    element.trackers = [{ id: 'tracker-1', name: 'GitHub - preloop' }];
    element.flow = {
      id: 'flow-1',
      name: 'Pull Request Reviewer',
      agent_type: 'opencode',
      is_enabled: true,
      trigger_event_source: 'tracker-1',
      trigger_event_types: ['pull_request_opened', 'pull_request_updated'],
      execution_stats: { total_execs: 95, running_execs: 0 },
      ...overrides,
    };
    element.recentExecutions = [
      {
        id: 'dee1da93-6d1e-4c0e-9f3a-2b1d0c4e5f60',
        status: 'SUCCEEDED',
        start_time: new Date(Date.now() - 3 * 3600_000).toISOString(),
        end_time: new Date(Date.now() - 3 * 3600_000 + 60_000).toISOString(),
        trigger_subject: 'preloop/preloop #138',
      },
    ];
    document.body.appendChild(element);
    await element.updateComplete;
    return element;
  }

  it('collapses a long prompt to 10 lines with a toggle (#1692)', async () => {
    const prompt = Array.from({ length: 400 }, (_, i) => `line ${i}`).join(
      '\n'
    );
    const element = await renderDetail({ prompt_template: prompt });
    try {
      const pre = element.shadowRoot.querySelector(
        '[data-prompt-template]'
      ) as HTMLElement;
      expect(pre.classList.contains('collapsed')).to.equal(true);
      const lineHeight = parseFloat(getComputedStyle(pre).lineHeight);
      // Exactly ten visible lines: the box minus its padding is 10 lines.
      const style = getComputedStyle(pre);
      const visible =
        pre.getBoundingClientRect().height -
        parseFloat(style.paddingTop) -
        parseFloat(style.paddingBottom);
      expect(visible / lineHeight).to.be.closeTo(10, 0.05);
      const toggle = element.shadowRoot.querySelector(
        '[data-prompt-toggle]'
      ) as HTMLElement;
      expect(toggle.textContent).to.include('Show full prompt');
      toggle.click();
      await element.updateComplete;
      expect(pre.classList.contains('collapsed')).to.equal(false);
      expect(pre.getBoundingClientRect().height).to.be.above(lineHeight * 100);
    } finally {
      element.remove();
    }
  });

  it('offers no toggle for a short prompt', async () => {
    const element = await renderDetail({ prompt_template: 'one\ntwo' });
    try {
      expect(element.shadowRoot.querySelector('[data-prompt-toggle]')).to.not
        .exist;
    } finally {
      element.remove();
    }
  });

  it('points to the CI identity when a read-only review has no executions', async () => {
    const element = await renderDetail({
      git_clone_config: { publication_mode: 'read_only' },
    });
    try {
      element.recentExecutions = [];
      await element.updateComplete;
      const runs = element.shadowRoot.querySelector('[data-recent-executions]');
      expect(runs.textContent).to.include(
        'Runs start from this flow’s CI identity.'
      );
      expect(runs.textContent).not.to.include('Run now starts one.');
    } finally {
      element.remove();
    }
  });

  it('shows the flow branch rule and explicitly selected checkout project', async () => {
    const repository = {
      tracker_id: 'tracker-1',
      project_id: 'project-1',
      clone_path: '/workspace',
    };
    const element = await renderDetail({
      git_clone_config: {
        enabled: true,
        repositories: [repository],
      },
    });
    try {
      element.projects = [{ id: 'project-1', name: 'Widgets' }];
      await element.updateComplete;
      const details = element.shadowRoot.querySelector('[data-flow-details]');
      const checkoutCard = () =>
        Array.from(
          element.shadowRoot.querySelectorAll(
            'sl-card'
          ) as NodeListOf<HTMLElement>
        ).find((card) =>
          card
            .querySelector('[slot="header"]')
            ?.textContent?.includes('Git Clone Configuration')
        );
      expect(details.textContent).to.include(
        'From trigger or repository default'
      );
      expect(checkoutCard()?.textContent).to.include('Widgets');
      expect(checkoutCard()?.textContent).not.to.include(
        'Auto-detect from trigger'
      );

      element.flow = {
        ...element.flow,
        git_clone_config: {
          enabled: true,
          source_branch: 'release/1.0',
          repositories: [
            {
              ...repository,
              repository_url: 'https://example.com/team/widgets.git',
            },
          ],
        },
      };
      await element.updateComplete;

      expect(details.textContent).to.include('release/1.0');
      expect(checkoutCard()?.textContent).to.include(
        'https://example.com/team/widgets.git'
      );
    } finally {
      element.remove();
    }
  });

  it('puts recent executions before the prompt (#1692)', async () => {
    const element = await renderDetail({ prompt_template: 'Review it' });
    try {
      const runs = element.shadowRoot.querySelector('[data-recent-executions]');
      const pre = element.shadowRoot.querySelector('[data-prompt-template]');
      expect(runs).to.exist;
      expect(
        runs.compareDocumentPosition(pre) & Node.DOCUMENT_POSITION_FOLLOWING
      ).to.not.equal(0);
    } finally {
      element.remove();
    }
  });

  it('puts recent executions before the flow details (#1692)', async () => {
    const element = await renderDetail({ prompt_template: 'Review it' });
    try {
      const runs = element.shadowRoot.querySelector('[data-recent-executions]');
      const details = element.shadowRoot.querySelector('[data-flow-details]');
      expect(runs).to.exist;
      expect(details).to.exist;
      expect(
        runs.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING
      ).to.not.equal(0);
    } finally {
      element.remove();
    }
  });

  it('shows effective saved publication policy without claiming verification passed', async () => {
    const element = await renderDetail({
      effective_publication_policy: {
        mode: 'isolated',
        reason: 'Tracker authorization and isolation are checked at execution.',
        configured_check_ids: ['lint', 'unit-tests'],
        blockers: [],
        runtime_validation_required: true,
      },
    });
    try {
      const card = element.shadowRoot.querySelector(
        '[data-publication-policy]'
      );
      expect(card.textContent).to.include('Isolated verification configured');
      expect(card.textContent).to.include('lint, unit-tests');
      expect(card.textContent).to.include('Each execution must validate');
      expect(card.textContent).not.to.include('Verification passed');
    } finally {
      element.remove();
    }
  });

  it('shows the saved verification commands on a disabled implementation flow', async () => {
    const element = await renderDetail({
      is_enabled: false,
      revision: 3,
      git_clone_config: {
        enabled: true,
        verification: {
          mode: 'gate',
          profile: {
            version: 'v1',
            profile_id: 'web',
            always: [],
            rules: [],
            unknown_default: [
              { id: 'web-tests', command: 'npm test', reason: 'Run tests' },
            ],
          },
        },
      },
      effective_publication_policy: {
        mode: 'sandbox_gated',
        reason: 'Checks run inside the sandbox.',
        configured_check_ids: ['web-tests'],
        blockers: [],
        runtime_validation_required: false,
      },
    });
    try {
      const editor = element.shadowRoot.querySelector(
        '[data-publication-policy] flow-verification-profile'
      );
      expect(editor).to.exist;
      await editor.updateComplete;
      expect(editor.shadowRoot.textContent).to.include('npm test');
      expect(editor.flow.revision).to.equal(3);
    } finally {
      element.remove();
    }
  });

  it('keeps future policy modes readable before a console update', async () => {
    const element = await renderDetail({
      effective_publication_policy: {
        mode: 'future_mode',
        reason: 'A newly supported publication policy.',
        configured_check_ids: [],
        blockers: [],
        runtime_validation_required: true,
      },
    });
    try {
      const card = element.shadowRoot.querySelector(
        '[data-publication-policy]'
      );
      expect(card.querySelector('strong').textContent).to.equal(
        'Publication policy'
      );
      expect(card.textContent).to.include(
        'A newly supported publication policy.'
      );
    } finally {
      element.remove();
    }
  });

  it('renders an ungated customized flow explicitly', async () => {
    const element = await renderDetail({
      effective_publication_policy: {
        mode: 'ungated',
        reason: 'Publication has no required verification gate.',
        configured_check_ids: [],
        blockers: [],
        runtime_validation_required: false,
      },
    });
    try {
      expect(
        element.shadowRoot.querySelector('[data-publication-policy]')
          .textContent
      ).to.include('No verification gate');
    } finally {
      element.remove();
    }
  });

  for (const page of ['Classic', 'Setup']) {
    it(`only suggests editing limits and native results for editable flows on ${page}`, async () => {
      const element = await renderDetail({
        effective_limits: {},
        agent_config: { native_result: true },
        result_schema: null,
      });
      try {
        await waitUntil(() => element.permissionsKnown);
        if (page === 'Setup') {
          setNewConsoleForTest(true);
          element.onBeforeEnter({
            params: { flowId: 'flow-1' },
            search: '?tab=setup',
          });
        }
        const text = (selector: string): string =>
          element.shadowRoot
            .querySelector(selector)
            .textContent.replace(/\s+/g, ' ')
            .trim();
        const limits = '[data-run-limits]';
        const warning = '[data-native-result-error]';
        const expectReadOnly = (): void => {
          expect(text(limits)).to.equal('None.');
          expect(text(warning)).to.equal(
            'Native results require a result schema with validation enabled.'
          );
        };
        element.applyPermissions({
          permissions: ['view_flows', 'execute_flows'],
        });
        await element.updateComplete;
        expectReadOnly();

        element.applyPermissions({ permissions: ['view_flows', 'edit_flows'] });
        await element.updateComplete;
        expect(text(limits))
          .to.contain('Advanced limits')
          .and.not.contain('agent_config');
        expect(text(warning)).to.contain('Edit this flow');

        element.flow = { ...element.flow, retired_at: '2026-01-01T00:00:00Z' };
        await element.updateComplete;
        expectReadOnly();
      } finally {
        element.remove();
        resetConsolePreferencesForTest();
      }
    });
  }

  it('shows the effective run limits and marks the defaults', async () => {
    const element = await renderDetail({
      effective_limits: {
        max_total_tokens: { value: 5000000, source: 'flow' },
        max_turns: { value: 250, source: 'environment' },
        max_usd: { value: 4, source: 'flow' },
      },
    });
    try {
      const cell = element.shadowRoot.querySelector('[data-run-limits]');
      const text = (cell.textContent || '').replace(/\s+/g, ' ').trim();
      expect(text).to.contain('5M tokens');
      expect(text).to.contain('250 turns (instance default)');
      expect(text).to.contain('$4.00 est.');
      expect(text).to.not.contain('$4.00 est. (');
    } finally {
      element.remove();
    }
  });

  it('disables Run now on a read-only review flow and says why', async () => {
    const element = await renderDetail({
      git_clone_config: { enabled: true, publication_mode: 'read_only' },
    });
    try {
      const run = element
        .getFlowActions()
        .find((action: any) => action.id === 'run-now');
      expect(run.disabled).to.equal(true);
      expect(run.tooltip).to.contain('CI identity');
      expect(run.tooltip).to.contain('POST /api/v1/flows/flow-1/trigger');
      expect(run.tooltip).to.contain('pr_number');
      expect(run.tooltip).to.contain('head_sha');
    } finally {
      element.remove();
    }
  });

  it('uses the list verbs in the header actions', async () => {
    // The header said "Edit Flow / Disable / Test Run" for the three commands
    // the list kebab calls Edit, Pause and Run now, and "Test Run" implied a
    // rehearsal of a run that spends real money. Both surfaces now read the
    // same registry, so the page can also delete the flow it is showing.
    const element = await renderDetail();
    try {
      const labels = element
        .getFlowActions()
        .map((action: any) => action.label);
      expect(labels).to.eql(['Run now', 'Edit', 'Pause', 'Delete']);

      const paused = await renderDetail({ is_enabled: false });
      try {
        const pausedActions = paused.getFlowActions();
        expect(pausedActions.map((action: any) => action.label)).to.eql([
          'Run now',
          'Edit',
          'Resume',
          'Delete',
        ]);
        // Run now stays on screen, disabled, and says what has to change.
        const run = pausedActions.find(
          (action: any) => action.id === 'run-now'
        );
        expect(run.disabled).to.equal(true);
        expect(run.tooltip).to.equal('Resume the flow before running it');
      } finally {
        paused.remove();
      }
    } finally {
      element.remove();
    }
  });

  it('states the trigger, the runtime and the labels in the console register', async () => {
    const element = await renderDetail();
    try {
      const text = (element.shadowRoot!.textContent || '').replace(/\s+/g, ' ');
      expect(text).to.contain(
        'GitHub - preloop · Pull request opened, Pull request updated'
      );
      expect(text).to.not.contain('pull_request_opened');
      expect(text).to.contain('OpenCode');
      expect(text).to.not.contain('opencode');

      // Meta register: no colons, no bold labels, sentence-case card titles.
      const labels = Array.from(
        element.shadowRoot!.querySelectorAll('.detail-label')
      ).map((node: any) => (node.textContent || '').trim());
      expect(labels).to.include('Agent type');
      expect(labels.some((label: string) => label.endsWith(':'))).to.equal(
        false
      );
      expect(text).to.contain('Flow details');
      expect(text).to.contain('Recent executions');
      expect(text).to.not.contain('Flow Details');
      expect(text).to.not.contain('Recent Executions');
    } finally {
      element.remove();
    }
  });

  it('says Succeeded, times a run relatively and links to all of them', async () => {
    const element = await renderDetail();
    try {
      const row = element.shadowRoot!.querySelector(
        '.executions-table tbody tr'
      )!;
      const cells = Array.from(row.querySelectorAll('td')).map((cell: any) =>
        (cell.textContent || '').trim()
      );
      expect(cells[1]).to.equal('Succeeded');
      expect(cells[1]).to.not.equal('SUCCEEDED');
      // Relative, with the absolute value in the title, as every other list.
      expect(cells[2]).to.contain('ago');
      expect(row.querySelectorAll('td')[2].getAttribute('title')).to.be.a(
        'string'
      );
      // The row click is a convenience on top of a real anchor: without it a
      // keyboard user and cmd-click have no route from this card to a run.
      const runLink = row.querySelector('td:nth-child(3) a.row-link')!;
      expect(runLink.getAttribute('href')).to.equal(
        '/console/flows/executions/dee1da93-6d1e-4c0e-9f3a-2b1d0c4e5f60'
      );

      const link = element.shadowRoot!.querySelector('.all-executions a')!;
      expect((link.textContent || '').trim()).to.equal(
        'View all 95 executions'
      );
      expect(link.getAttribute('href')).to.equal(
        '/console/flows/executions?flow_id=flow-1'
      );
    } finally {
      element.remove();
    }
  });

  it('links a skipped trigger to the run for its commit', async () => {
    const element = await renderDetail({
      recent_commit_trigger_skips: [
        {
          commit_sha: 'abc123456789',
          timestamp: '2026-09-15T15:25:00Z',
          existing_execution_id: 'existing-run',
        },
      ],
    });
    try {
      const link = element.shadowRoot!.querySelector(
        'a[href="/console/flows/executions/existing-run"]'
      );
      expect(link?.textContent?.trim()).to.equal('Open existing run');
      expect(link?.parentElement?.textContent).to.contain('abc12345');
    } finally {
      element.remove();
    }
  });
});

async function mountPausedFlow(retired = false) {
  localStorage.setItem('accessToken', 'inert');
  invalidateApiCaches();
  const flow = {
    id: 'flow-1',
    account_id: 'a',
    name: 'Example flow',
    agent_type: 'codex',
    trigger_event_source: 'webhook',
    revision: 4,
    is_enabled: false,
    retired_at: retired ? '2026-12-01T00:00:00Z' : null,
    execution_stats: null,
  };
  const fetch = sinon.stub(window, 'fetch').callsFake(async (input) => {
    const path = String(input);
    if (path.endsWith('/auth/users/me'))
      return Response.json({
        id: 'member',
        account_id: 'a',
        permissions: ['view_flows', 'edit_flows'],
      });
    if (path.endsWith('/flows/flow-1')) return Response.json(flow);
    return Response.json([]);
  });
  try {
    const element = await fixture<FlowView>(
      html`<flow-view flowId="flow-1"></flow-view>`
    );
    await waitUntil(() => element['flowReady'] && element['permissionsKnown']);
    return element;
  } finally {
    fetch.restore();
  }
}

describe('FlowView production logging', () => {
  afterEach(() => {
    document.body.querySelectorAll('sl-alert').forEach((node) => node.remove());
    localStorage.clear();
  });

  it('confirms enablement in a toast and does not use console.log', async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    const element = await mountPausedFlow();
    const fetchStub = sinon.stub(window, 'fetch').resolves(
      new Response(JSON.stringify({ id: 'flow-1', is_enabled: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    const log = sinon.spy(console, 'log');

    try {
      await element.toggleFlowEnabled();
      expect(log.called, 'no console.log').to.equal(false);
      expect(element['flow'].is_enabled).to.equal(true);
      const alert = document.body.querySelector('sl-alert');
      expect(alert?.textContent).to.contain('Flow enabled successfully');
    } finally {
      log.restore();
      fetchStub.restore();
      element.remove();
    }
  });

  it('toasts the server reason when enabling a flow fails', async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    const alertStub = sinon.stub(window, 'alert');
    const element = await mountPausedFlow();
    const fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input, init) => {
        const url = String(input);
        const method = (init?.method || 'GET').toUpperCase();
        if (url.includes('/api/v1/flows/') && method === 'PUT') {
          return new Response(
            JSON.stringify({ detail: 'Schedule is invalid' }),
            {
              status: 400,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }
        return new Response('{}', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });

    try {
      await element.toggleFlowEnabled();
      expect(alertStub.called).to.equal(false);
      expect(element['flow'].is_enabled).to.equal(false);
      const toast = document.body.querySelector('sl-alert');
      expect(toast?.textContent).to.contain('Schedule is invalid');
    } finally {
      alertStub.restore();
      fetchStub.restore();
      element.remove();
    }
  });

  it('keeps console.log and console.debug out of the flow view', async () => {
    const response = await fetch(new URL('./flow-view.ts', import.meta.url));
    const source = await response.text();
    expect(source).to.not.match(/console\.log\s*\(/);
    expect(source).to.not.match(/console\.debug\s*\(/);
  });
});

describe('FlowView review instructions', () => {
  async function renderDetail(overrides: Record<string, unknown> = {}) {
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flowId = 'flow-1';
    element.flow = {
      id: 'flow-1',
      name: 'Pull Request Reviewer',
      agent_type: 'codex',
      is_enabled: true,
      trigger_event_source: 'webhook',
      ...overrides,
    };
    element.recentExecutions = [];
    document.body.appendChild(element);
    await element.updateComplete;
    return element;
  }

  it('shows review instructions read-only when they are set', async () => {
    const element = await renderDetail({
      review_instructions: 'Keep the declared runtime.',
    });
    try {
      const card = element.shadowRoot.querySelector(
        '[data-review-instructions]'
      );
      expect(card).to.exist;
      expect(card.textContent).to.include('Review instructions');
      expect(card.textContent).to.include('Keep the declared runtime.');
      expect(card.querySelector('sl-textarea')).to.equal(null);
    } finally {
      element.remove();
    }
  });

  it('hides review instructions when they are unset or blank', async () => {
    const unset = await renderDetail();
    const blank = await renderDetail({ review_instructions: '   ' });
    try {
      expect(
        unset.shadowRoot.querySelector('[data-review-instructions]')
      ).to.equal(null);
      expect(
        blank.shadowRoot.querySelector('[data-review-instructions]')
      ).to.equal(null);
    } finally {
      unset.remove();
      blank.remove();
    }
  });
});

describe('FlowView editor permissions', () => {
  for (const servers of [[], ['custom-mcp']]) {
    it(`preserves the saved MCP list [${servers}] on a project edit`, async () => {
      const el = document.createElement('flow-view') as any;
      localStorage.setItem('accessToken', 'test-token');
      el.flowId = 'flow-1';
      el.isEditing = true;
      const saved = {
        id: el.flowId,
        name: 'PR review',
        agent_type: 'codex',
        trigger_project_ids: ['keep', 'pause'],
        allowed_mcp_servers: servers,
        allowed_mcp_tools: [],
      };
      const fetchStub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input) =>
          Response.json(
            input.toString().startsWith('/api/v1/flows/flow-1')
              ? saved
              : { items: [] }
          )
        );
      try {
        await el.loadFlowData();
        expect(el.loadError).to.equal(null);
        expect(el.flow.id).to.equal(saved.id);
        el.flow.trigger_project_ids = ['keep'];
        expect(el.flow.allowed_mcp_servers).to.deep.equal(servers);
        expect(el.flow.allowed_mcp_tools).to.deep.equal([]);
      } finally {
        localStorage.removeItem('accessToken');
        fetchStub.restore();
      }
    });
  }
});

describe('FlowView progressive detail', () => {
  it('shows flow details without waiting for executions and avoids editor-only catalogs', async () => {
    localStorage.setItem('accessToken', 'test-token');
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    const fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = input.toString();
        if (url.includes('/flows/executions')) await pending;
        const data = url.startsWith('/api/v1/account/governance/flows/flow-1')
          ? { config: {}, has_override: false, account_defaults: {} }
          : url.startsWith('/api/v1/flows/flow-1')
            ? {
                id: 'flow-1',
                name: 'Nightly sweep',
                agent_type: 'codex',
                trigger_event_source: 'webhook',
                allowed_mcp_servers: [],
                allowed_mcp_tools: [],
              }
            : url.endsWith('/auth/users/me')
              ? { id: 'user-1' }
              : [];
        return new Response(JSON.stringify(data), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
    try {
      const el = await fixture<FlowView>(
        html`<flow-view flowId="flow-1"></flow-view>`
      );
      await waitUntil(() => (el as any).flowReady);
      await el.updateComplete;
      expect(el.shadowRoot!.textContent).to.include('Nightly sweep');
      expect(
        fetchStub
          .getCalls()
          .filter((call) =>
            /\/(tools|mcp-servers|agents)(?:\?|$)/.test(call.args[0].toString())
          )
      ).to.have.length(0);
      expect(
        fetchStub
          .getCalls()
          .filter((call) => (call.args[1]?.method || 'GET') !== 'GET')
      ).to.have.length(0);
      expect(
        fetchStub
          .getCalls()
          .some((call) =>
            call.args[0].toString().includes('/account/governance/flows/')
          )
      ).to.equal(false);
      const disclosure = el.shadowRoot!.querySelector(
        '.flow-governance-disclosure'
      ) as HTMLDetailsElement;
      disclosure.open = true;
      await waitUntil(() =>
        fetchStub
          .getCalls()
          .some((call) => call.args[0].toString() === '/api/v1/tools')
      );
      expect(el.shadowRoot!.querySelector('flow-governance-card')).to.exist;
      const card = el.shadowRoot!.querySelector('flow-governance-card') as any;
      await waitUntil(() => !card.loading);
      const catalogCalls = fetchStub
        .getCalls()
        .filter((call) => call.args[0].toString() === '/api/v1/tools').length;
      disclosure.open = false;
      await el.updateComplete;
      disclosure.open = true;
      await el.updateComplete;
      expect(
        fetchStub
          .getCalls()
          .filter((call) => call.args[0].toString() === '/api/v1/tools')
      ).to.have.length(catalogCalls);
    } finally {
      release();
      fetchStub.restore();
      localStorage.clear();
    }
  });
});

describe('FlowView governance card', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    fetchStub = sinon
      .stub(window, 'fetch')
      .resolves(new Response('{}', { status: 404 }));
  });

  afterEach(() => {
    fetchStub.restore();
  });

  it('passes the flow allowed tools to the governance card', async () => {
    const { render } = await import('lit');
    const element = document.createElement('flow-view') as any;
    element.flowId = 'flow-1';
    element.flow = {
      name: 'Test',
      allowed_mcp_tools: [
        { server_name: 'preloop', tool_name: 'search_issues' },
      ],
    };
    const container = document.createElement('div');
    render(element.renderGovernanceCard(), container);
    const card = container.querySelector('flow-governance-card') as any;
    expect(card).to.exist;
    expect(card.flowId).to.equal('flow-1');
    expect(card.allowedToolNames).to.deep.equal(['search_issues']);
  });

  it('renders no governance card for an unsaved flow', () => {
    const element = document.createElement('flow-view') as any;
    element.flowId = undefined;
    expect(element.renderGovernanceCard()).to.equal('');
  });
});

describe('FlowView webhook URL', () => {
  let element: any;
  let fetchStub: sinon.SinonStub;
  let toastStub: sinon.SinonStub;

  beforeEach(async () => {
    toastStub = sinon
      .stub(customElements.get('sl-alert')!.prototype, 'toast')
      .resolves();
    localStorage.setItem('accessToken', 'test-token');
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        if (input.toString().endsWith('/webhook-secret/rotate')) {
          return new Response(
            JSON.stringify({
              webhook_secret: 'new-example-secret',
              webhook_secret_hint: 'cret',
              webhook_secret_set: true,
              webhook_secret_rotated_at: '2026-11-16T12:00:00Z',
              execution_stats: null,
              revision: 8,
            }),
            { status: 200 }
          );
        }
        return new Response('{}', { status: 200 });
      });
    element = document.createElement('flow-view') as any;
    Object.assign(element, {
      flowReady: true,
      isNew: false,
      isEditing: false,
      initialized: true,
      flowId: 'flow-1',
      canEditFlows: true,
      flow: {
        id: 'flow-1',
        name: 'Inbound hook',
        agent_type: 'codex',
        trigger_event_source: 'webhook',
        webhook_secret_set: true,
        webhook_secret_hint: 'abcd',
        webhook_config: {},
        execution_stats: { total_execs: 7 },
        revision: 7,
      },
    });
    document.body.appendChild(element);
    await element.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 0));
    element.canEditFlows = true;
    await element.updateComplete;
  });

  afterEach(() => {
    element.remove();
    localStorage.clear();
    fetchStub.restore();
    toastStub.restore();
    document.querySelector('confirm-dialog')?.remove();
    document.querySelectorAll('sl-alert').forEach((alert) => alert.remove());
  });

  it('keeps a URL template and status visible to editors without a read secret', () => {
    const input = element.shadowRoot.querySelector(
      'sl-input[label="Webhook URL"]'
    );
    expect(input?.value).to.contain('/flow-1/{webhook_secret}');
    expect(element.shadowRoot.textContent).to.contain('abcd');
    expect(element.shadowRoot.querySelector('[data-rotate-webhook-secret]')).to
      .exist;
  });

  // protects=the webhook panel says whether deliveries are signature-checked
  // and how many inputs are mapped; fails_when=an unsigned flow claims
  // signing, a signed flow omits header/scheme/algorithm, or the inputs line
  // shows with an empty mapping; no_claim=the flow object is set directly.
  it('shows the delivery signature status and mapped inputs', async () => {
    const status = () =>
      element.shadowRoot
        .querySelector('[data-webhook-signature-status]')
        ?.textContent.replace(/\s+/g, ' ')
        .trim();
    expect(status()).to.equal('Deliveries are not signature-checked.');

    element.flow = {
      ...element.flow,
      signing_secret_set: true,
      signing_secret_hint: 'wxyz',
      webhook_config: {
        signature_header: 'X-Hub-Signature-256',
        signature_scheme: 'body',
        signature_algorithm: 'sha512',
        inputs: {
          service: { path: 'data.project.slug', default: 'unknown' },
          detail: { path: 'data.event.title', default: null },
        },
      },
    };
    await element.updateComplete;
    expect(status()).to.equal(
      'Signed deliveries required (header X-Hub-Signature-256, body, sha512). Inputs: 2 mapped.'
    );

    element.flow = {
      ...element.flow,
      webhook_config: { inputs: {} },
    };
    await element.updateComplete;
    expect(status()).to.equal(
      'Signed deliveries required (header X-Preloop-Signature, timestamp, sha256).'
    );
  });

  it('hides the URL and rotation action from readers', async () => {
    element.canEditFlows = false;
    await element.updateComplete;
    expect(element.shadowRoot.querySelector('[data-rotate-webhook-secret]')).not
      .to.exist;
    expect(element.shadowRoot.querySelector('sl-input[label="Webhook URL"]'))
      .not.to.exist;
  });

  it('cancels rotation without sending a request', async () => {
    const pending = element.rotateWebhookSecret();
    const dialog = document.querySelector('confirm-dialog') as any;
    await dialog.updateComplete;
    dialog.shadowRoot.querySelector('sl-button[slot="footer"]').click();
    await pending;
    expect(
      fetchStub.getCalls().some((call) => call.args[1]?.method === 'POST')
    ).to.equal(false);
    expect(element.newWebhookSecret).to.equal(null);
  });

  it('keeps the secret hidden when rotation fails', async () => {
    fetchStub.callsFake(
      async () =>
        new Response(JSON.stringify({ detail: 'edit_flows required' }), {
          status: 403,
        })
    );
    const pending = element.rotateWebhookSecret();
    const dialog = document.querySelector('confirm-dialog') as any;
    await dialog.updateComplete;
    dialog.shadowRoot
      .querySelector('[data-testid="confirm-dialog-confirm"]')
      .click();
    await pending;
    expect(element.newWebhookSecret).to.equal(null);
    expect(element.rotatingWebhookSecret).to.equal(false);
  });

  it('shows the new URL once after confirmed rotation and clears it on navigation', async () => {
    element.shadowRoot.querySelector('[data-rotate-webhook-secret]').click();
    const dialog = document.querySelector('confirm-dialog') as any;
    await dialog.updateComplete;
    dialog.shadowRoot
      .querySelector('[data-testid="confirm-dialog-confirm"]')
      .click();
    await waitUntil(() =>
      element.shadowRoot
        .querySelector('sl-input[label="Webhook URL"]')
        ?.value.includes('new-example-secret')
    );
    const call = fetchStub
      .getCalls()
      .find((call) =>
        call.args[0].toString().endsWith('/webhook-secret/rotate')
      );
    expect(call?.args[1]?.method).to.equal('POST');
    expect(element.flow.webhook_secret).to.be.undefined;
    expect(element.flow.execution_stats).to.deep.equal({ total_execs: 7 });
    // Rotation moved the revision; the next save must not send the old one.
    expect(element.flow.revision).to.equal(8);
    expect(element.shadowRoot.textContent).to.contain('shown once');
    element.disconnectedCallback();
    expect(element.newWebhookSecret).to.equal(null);
  });

  for (const change of ['disconnect', 'reload', 'another-flow']) {
    it(`warns when a confirmed rotation completes after ${change}`, async () => {
      let finish!: (response: Response) => void;
      fetchStub.callsFake((input: RequestInfo | URL) => {
        if (input.toString().endsWith('/webhook-secret/rotate')) {
          return new Promise<Response>((resolve) => {
            finish = resolve;
          });
        }
        return Promise.resolve(new Response('{}', { status: 200 }));
      });
      const pending = element.rotateWebhookSecret();
      const dialog = document.querySelector('confirm-dialog') as any;
      await dialog.updateComplete;
      dialog.shadowRoot
        .querySelector('[data-testid="confirm-dialog-confirm"]')
        .click();
      await waitUntil(() => typeof finish === 'function');
      if (change === 'disconnect') element.remove();
      else if (change === 'reload') ++element.flowLoadGeneration;
      else element.flowId = 'flow-2';
      finish(
        new Response(
          JSON.stringify({ webhook_secret: 'late-example-secret' }),
          { status: 200 }
        )
      );
      await pending;
      const warning = [...document.querySelectorAll('sl-alert')].find((alert) =>
        alert.textContent?.includes('Webhook secret rotated')
      ) as any;
      expect(warning).to.exist;
      expect(warning.textContent).to.contain('Rotate again');
      expect(warning.duration).to.equal(Infinity);
      expect(warning.textContent).not.to.contain('late-example-secret');
      expect(element.newWebhookSecret).to.equal(null);
    });
  }
});

describe('FlowView load failure', () => {
  afterEach(() => {
    localStorage.clear();
  });

  it('shows an error with Back to flows and Try again instead of spinning', async () => {
    localStorage.setItem('accessToken', 'test-token');
    let flowFails = true;
    const fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = input.toString();
        if (url.startsWith('/api/v1/flows/flow-1')) {
          return flowFails
            ? new Response(JSON.stringify({ detail: 'Flow not found' }), {
                status: 404,
                headers: { 'Content-Type': 'application/json' },
              })
            : new Response(
                JSON.stringify({
                  id: 'flow-1',
                  name: 'Nightly sweep',
                  agent_type: 'codex',
                  trigger_event_source: 'webhook',
                  allowed_mcp_servers: [],
                  allowed_mcp_tools: [],
                }),
                { status: 200, headers: { 'Content-Type': 'application/json' } }
              );
        }
        return new Response('[]', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
    try {
      const el = await fixture<FlowView>(
        html`<flow-view flowId="flow-1"></flow-view>`
      );
      await waitUntil(() => (el as any).flowReady);
      await el.updateComplete;
      const root = el.shadowRoot!;
      expect(root.querySelector('sl-spinner')).to.equal(null);
      const alert = root.querySelector('[data-flow-load-error]');
      expect(alert?.getAttribute('role')).to.equal('alert');
      expect(alert?.textContent).to.include('Could not load this flow');
      expect(alert?.textContent).to.include(
        'This flow is outside your access.'
      );
      expect(alert?.textContent).not.to.include('Flow not found');
      expect(alert?.textContent).not.to.include('server could not be reached');
      const back = root.querySelector('sl-button[href="/console/flows"]');
      expect(back?.textContent).to.include('Back to flows');

      flowFails = false;
      const retry = [...alert!.querySelectorAll('sl-button')].find((b) =>
        b.textContent?.includes('Try again')
      ) as HTMLElement;
      retry.click();
      await waitUntil(() => (el as any).flowReady && !(el as any).loadError);
      await el.updateComplete;
      expect(root.textContent).to.include('Nightly sweep');
    } finally {
      fetchStub.restore();
    }
  });

  it('warns inline when trackers and models could not be loaded', async () => {
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.referenceListsFailed = ['trackers', 'models'];
    element.flow = {
      id: 'flow-1',
      name: 'PR Reviewer',
      agent_type: 'codex',
      trigger_event_source: 'webhook',
    };
    document.body.appendChild(element);
    try {
      await element.updateComplete;
      const warning = element.shadowRoot.querySelector(
        '[data-reference-data-warning]'
      );
      expect(warning?.textContent).to.include(
        'Trackers and models could not be loaded'
      );
    } finally {
      element.remove();
    }
  });

  it('retains trigger and repository names when one checkout project is missing', async () => {
    localStorage.setItem('accessToken', 'test-token');
    const fetch = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const path = String(input).split('?')[0];
      if (path === '/api/v1/projects/missing')
        return new Response('{}', { status: 503 });
      if (path === '/api/v1/projects/extra')
        return new Response(JSON.stringify({ id: 'extra', name: 'Other' }));
      if (path === '/api/v1/projects')
        return new Response(
          JSON.stringify([{ id: 'trigger', name: 'Widgets' }])
        );
      return new Response('[]');
    });
    try {
      const element = document.createElement('flow-view') as any;
      element.flow = {
        trigger_organization_id: 'one',
        trigger_project_ids: ['trigger'],
        git_clone_config: {
          repositories: [{ project_id: 'missing' }, { project_id: 'extra' }],
        },
      };
      const failed = await element.loadReferenceLists(
        ['projects'],
        element.flowLoadGeneration
      );
      expect(failed).to.deep.equal(['projects']);
      expect(element.getProjectName('trigger')).to.equal('Widgets');
      expect(element.getProjectName('extra')).to.equal('Other');
      expect(element.getProjectName('missing')).to.equal('Unavailable project');
    } finally {
      fetch.restore();
    }
  });

  it('names the lists that failed and retries only those', async () => {
    localStorage.setItem('accessToken', 'test-token');
    const failing = new Set(['/api/v1/trackers', '/api/v1/projects']);
    const requested: string[] = [];
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });
    const fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = input.toString();
        requested.push(url);
        if (url.startsWith('/api/v1/flows/flow-1/executions')) {
          return json([]);
        }
        if (url.startsWith('/api/v1/flows/flow-1')) {
          return json({
            id: 'flow-1',
            name: 'Nightly sweep',
            agent_type: 'codex',
            trigger_event_source: 'tracker-1',
            trigger_organization_id: 'org-1',
            trigger_project_ids: ['project-1'],
            allowed_mcp_servers: [],
            allowed_mcp_tools: [],
          });
        }
        const path = url.split('?')[0];
        if (failing.has(path)) {
          return json({ detail: 'Unavailable' }, 503);
        }
        if (path === '/api/v1/projects')
          return json([{ id: 'project-1', organization_id: 'org-1' }]);
        if (path === '/api/v1/organizations')
          return json({ items: [{ id: 'org-1', tracker_id: 'tracker-1' }] });
        if (path === '/api/v1/trackers') {
          return json([{ id: 'tracker-1', name: 'Example tracker' }]);
        }
        return json([]);
      });
    try {
      const el = await fixture<FlowView>(
        html`<flow-view flowId="flow-1"></flow-view>`
      );
      const view = el as any;
      await waitUntil(() => view.flowReady && !view._loadingReferenceData);
      await el.updateComplete;
      expect(
        requested.filter((url) => url.includes('/projects?'))
      ).to.deep.equal(['/api/v1/projects?organization_id=org-1&limit=1000']);
      const warning = () =>
        el.shadowRoot!.querySelector('[data-reference-data-warning]');
      expect(warning()?.textContent).to.include(
        'Trackers and projects could not be loaded.'
      );
      expect(warning()?.textContent).not.to.include('models');

      // Trackers come back; projects are still down.
      failing.delete('/api/v1/trackers');
      requested.length = 0;
      const retry = () =>
        [...warning()!.querySelectorAll('sl-button')].find((b) =>
          b.textContent?.includes('Try again')
        ) as HTMLElement;
      retry().click();
      await waitUntil(
        () => requested.length > 0 && !view.retryingReferenceLists
      );
      await el.updateComplete;
      expect(requested.map((url) => url.split('?')[0]).sort()).to.deep.equal([
        '/api/v1/projects',
        '/api/v1/trackers',
      ]);
      expect(view.trackers.map((t: any) => t.id)).to.deep.equal(['tracker-1']);
      expect(warning()?.textContent).to.include(
        'Projects could not be loaded.'
      );

      failing.clear();
      requested.length = 0;
      retry().click();
      await waitUntil(
        () => requested.length > 0 && !view.retryingReferenceLists
      );
      await el.updateComplete;
      expect(requested.map((url) => url.split('?')[0])).to.deep.equal([
        '/api/v1/projects',
      ]);
      expect(warning()).to.equal(null);
    } finally {
      fetchStub.restore();
    }
  });
});

describe('FlowView project names', () => {
  const runner = '11111111-2222-4333-8444-555555555555';
  let stub: sinon.SinonStub;
  let requested: string[];
  let projectStatus: number;
  const open = async (flow: Record<string, unknown>) => {
    requested = [];
    stub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      requested.push(url);
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.startsWith('/api/v1/flows/flow-1/executions')) return json([]);
      if (url.startsWith('/api/v1/flows/flow-1'))
        return json({
          id: 'flow-1',
          name: 'Example flow',
          agent_type: 'codex',
          trigger_event_source: 'tracker-1',
          allowed_mcp_servers: [],
          allowed_mcp_tools: [],
          ...flow,
        });
      if (url.startsWith('/api/v1/projects/'))
        return projectStatus === 200
          ? json({ id: url.split('/').pop(), name: 'Example shop' })
          : json({ detail: 'No' }, projectStatus);
      if (url.startsWith('/api/v1/runners'))
        return json([{ id: runner, name: 'build-1' }]);
      if (url.startsWith('/api/v1/trackers'))
        return json([{ id: 'tracker-1', name: 'Example tracker' }]);
      return json([]);
    });
    const el = await fixture<FlowView>(
      html`<flow-view flowId="flow-1"></flow-view>`
    );
    const view = el as any;
    await waitUntil(
      () =>
        view.flowReady &&
        !view._loadingReferenceData &&
        view.trackers.length === 1
    );
    await el.updateComplete;
    return view;
  };
  const warning = (view: any) =>
    view.shadowRoot!.querySelector('[data-reference-data-warning]');
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    projectStatus = 200;
  });
  afterEach(() => {
    stub.restore();
    localStorage.clear();
  });

  it('reads each project of a flow that names no organization', async () => {
    const view = await open({ trigger_project_ids: ['project-1'] });
    expect(warning(view)).to.equal(null);
    expect(view.getProjectName('project-1')).to.equal('Example shop');
    expect(requested.some((url) => url.includes('/projects?'))).to.equal(false);
  });

  for (const status of [403, 404])
    it(`is not a failed load when a project answers ${status}`, async () => {
      projectStatus = status;
      const view = await open({
        trigger_organization_id: undefined,
        trigger_project_ids: ['project-1'],
      });
      expect(warning(view)).to.equal(null);
      expect(view.getProjectName('project-1')).to.equal('Unavailable project');
    });

  it('warns after a real failure and reads the name on Try again', async () => {
    projectStatus = 503;
    const view = await open({ trigger_project_ids: ['project-1'] });
    expect(warning(view)?.textContent).to.include(
      'Projects could not be loaded.'
    );
    projectStatus = 200;
    warning(view).querySelector('sl-button').click();
    await waitUntil(() => !view.retryingReferenceLists && !warning(view));
    expect(view.getProjectName('project-1')).to.equal('Example shop');
  });

  it('names the runner a flow is pinned to by id', async () => {
    const view = await open({ runner_pool: runner });
    await waitUntil(() => view.pinnedRunner === 'build-1');
    await view.updateComplete;
    expect(view.shadowRoot!.textContent).not.to.include(runner);
  });
});

describe('FlowView saving from the form', () => {
  afterEach(() => {
    localStorage.clear();
  });

  it('hands the save back to the form and puts a server error on it', async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    const fetchStub = sinon.stub(window, 'fetch').callsFake(async () => {
      return new Response(JSON.stringify({ detail: 'Name already taken' }), {
        status: 400,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const element = document.createElement('flow-view') as any;
    element.isNew = false;
    element.flowId = 'flow-1';

    // The form lives in the view's shadow root, so once dispatch ends the
    // event's target is cleared. The error must still reach the form.
    const host = document.createElement('div');
    const root = host.attachShadow({ mode: 'open' });
    const form = document.createElement('div') as HTMLElement & {
      formError?: string;
    };
    root.appendChild(form);
    document.body.appendChild(host);
    const waited: Promise<unknown>[] = [];
    form.addEventListener('flow-submit', (event) => {
      const save = element.saveFlowFromForm(event as CustomEvent);
      (event as CustomEvent).detail.waitUntil(save);
    });

    try {
      form.dispatchEvent(
        new CustomEvent('flow-submit', {
          bubbles: true,
          composed: true,
          detail: {
            flow: { name: 'Example flow' },
            waitUntil: (work: Promise<unknown>) => waited.push(work),
          },
        })
      );
      expect(waited).to.have.length(1);
      await waited[0];
      expect(form.formError).to.equal('Name already taken');
    } finally {
      host.remove();
      fetchStub.restore();
    }
  });
});

describe('FlowView saving a flow someone else changed', () => {
  afterEach(() => {
    localStorage.clear();
  });

  it('sends If-Match, keeps the edit on 412 and offers a reload', async () => {
    localStorage.setItem('accessToken', 'test-access-token');
    const sent: RequestInit[] = [];
    const fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (_input, init) => {
        sent.push(init || {});
        return new Response(
          JSON.stringify({
            detail: {
              code: 'flow_revision_mismatch',
              message: 'The flow changed since it was read.',
              current_revision: 4,
            },
          }),
          { status: 412, headers: { 'Content-Type': 'application/json' } }
        );
      });
    const routed = sinon.stub(Router, 'go');
    const element = document.createElement('flow-view') as any;
    element.isNew = false;
    element.flowId = 'flow-1';
    element.flow = { id: 'flow-1', name: 'Example flow', revision: 3 };

    const host = document.createElement('div');
    const root = host.attachShadow({ mode: 'open' });
    const form = document.createElement('div') as HTMLElement & {
      formError?: string;
      revisionConflict?: boolean;
    };
    root.appendChild(form);
    document.body.appendChild(host);
    const waited: Promise<unknown>[] = [];
    const markSaved = sinon.spy();
    form.addEventListener('flow-submit', (event) => {
      const save = element.saveFlowFromForm(event as CustomEvent);
      (event as CustomEvent).detail.waitUntil(save);
    });

    try {
      form.dispatchEvent(
        new CustomEvent('flow-submit', {
          bubbles: true,
          composed: true,
          detail: {
            flow: { name: 'Example flow', description: 'My unsaved edit' },
            markSaved,
            waitUntil: (work: Promise<unknown>) => waited.push(work),
          },
        })
      );
      await waited[0];
      expect(new Headers(sent[0].headers).get('If-Match')).to.equal('"3"');
      expect(form.revisionConflict).to.equal(true);
      expect(form.formError).to.include('changed after you opened it');
      // Nothing navigates away and the form is not marked saved, so the
      // typed edit stays on screen until the user chooses to reload.
      expect(routed.called).to.equal(false);
      expect(markSaved.called).to.equal(false);
    } finally {
      host.remove();
      routed.restore();
      fetchStub.restore();
    }
  });
});

describe('FlowView leave guard', () => {
  it('prevents route leave when the mounted form declines discard', async () => {
    const element = document.createElement('flow-view') as FlowView;
    const root = element.shadowRoot || element.attachShadow({ mode: 'open' });
    const form = document.createElement('preloop-flow-form') as any;
    root.append(form);
    const confirm = sinon.stub(form, 'confirmLeave').resolves(false);
    const prevent = sinon.stub().returns({ prevented: true });
    try {
      expect(
        await element.onBeforeLeave({} as any, { prevent } as any)
      ).to.deep.equal({ prevented: true });
      expect(prevent.calledOnce).to.equal(true);
      confirm.resolves(true);
      expect(
        await element.onBeforeLeave({} as any, { prevent } as any)
      ).to.equal(undefined);
      expect(prevent.calledOnce).to.equal(true);
    } finally {
      confirm.restore();
    }
  });
});

describe('FlowView invalid native results', () => {
  for (const validate of [true, false]) {
    it(`shows a saved configuration problem (validation ${validate})`, async () => {
      const element = document.createElement('flow-view') as any;
      element.flowReady = true;
      element.isNew = false;
      element.isEditing = false;
      element.initialized = true;
      element.flow = {
        id: 'flow-1',
        name: 'Review',
        agent_type: 'codex',
        agent_config: { native_result: true },
        result_schema: validate ? null : { type: 'object' },
        validate_result: validate,
      };
      document.body.appendChild(element);
      await element.updateComplete;
      try {
        const warning = element.shadowRoot.querySelector(
          '[data-native-result-error]'
        );
        expect(warning).not.to.equal(null);
        expect(warning.textContent).to.contain(
          'Native results require a result schema'
        );
      } finally {
        element.remove();
      }
    });
  }
});

describe('FlowView configuration warnings', () => {
  const WARNING = {
    code: 'openrouter_unpinned_structured_result',
    message:
      'Structured results on OpenRouter depend on the upstream provider that serves each request.',
    ai_model_id: 'model-1',
    docs_url:
      'https://docs.preloop.ai/guide/providers/openrouter/#structured-results-and-upstream-providers',
  };

  async function mount(warnings: unknown[]) {
    const element = document.createElement('flow-view') as any;
    element.flowReady = true;
    element.isNew = false;
    element.isEditing = false;
    element.initialized = true;
    element.flowId = 'flow-1';
    element.flow = {
      id: 'flow-1',
      name: 'Native review',
      agent_type: 'codex',
      config_warnings: warnings,
    };
    document.body.appendChild(element);
    await element.updateComplete;
    return element;
  }

  it('shows each server warning with its guide link, without blocking', async () => {
    const element = await mount([WARNING]);
    try {
      const alert = element.shadowRoot!.querySelector(
        '[data-testid="flow-config-warning"]'
      ) as HTMLElement;
      expect(alert).to.exist;
      expect(alert.getAttribute('variant')).to.equal('warning');
      expect(alert.textContent).to.contain('depend on the upstream provider');
      expect(alert.querySelector('a')!.getAttribute('href')).to.equal(
        WARNING.docs_url
      );
    } finally {
      element.remove();
    }
  });

  it('shows nothing when the flow has no warnings', async () => {
    const element = await mount([]);
    try {
      expect(
        element.shadowRoot!.querySelector('[data-testid="flow-config-warning"]')
      ).to.not.exist;
    } finally {
      element.remove();
    }
  });
});

describe('FlowView conversation start', () => {
  let element: any;
  let fetch: sinon.SinonStub;
  let popup: any;
  let open: sinon.SinonStub;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    resetTalkWindowsForTests();
    sinon.stub(window, 'innerWidth').value(1200);
    popup = {
      closed: false,
      focus: sinon.stub(),
      close: sinon.stub(),
      location: { replace: sinon.stub() },
    };
    open = sinon.stub(window, 'open').returns(popup);
    fetch = sinon.stub(window, 'fetch');
    element = document.createElement('flow-view');
    element.flowId = 'flow-example';
    element.flow = { name: 'Repository questions' };
    element.conversationFirstMessage = 'Inspect the README.';
  });
  afterEach(() => {
    sinon.restore();
    resetTalkWindowsForTests();
    localStorage.clear();
  });
  it('reuses the start identity after a lost response, and renews it after success', async () => {
    fetch.onFirstCall().rejects(new TypeError('Response lost'));
    fetch.callsFake(
      async (_url, init) =>
        new Response(JSON.stringify({ id: JSON.parse(init.body).request_id }))
    );
    await element.startConversation();
    await element.startConversation();
    const first = JSON.parse(fetch.firstCall.args[1].body);
    const retry = JSON.parse(fetch.secondCall.args[1].body);
    expect(retry).to.deep.equal(first);
    expect(retry.message).to.equal('Inspect the README.');
    await element.startConversation();
    expect(JSON.parse(fetch.thirdCall.args[1].body).request_id).not.to.equal(
      first.request_id
    );
  });
  it('scopes retry identity to the flow after navigation following a lost response', async () => {
    fetch.rejects(new TypeError('Response lost'));
    await element.startConversation();
    const first = JSON.parse(fetch.firstCall.args[1].body);
    element.flowId = 'another-flow';
    await element.startConversation();
    const next = JSON.parse(fetch.secondCall.args[1].body);
    expect(String(fetch.secondCall.args[0])).to.contain(
      '/flows/another-flow/conversations'
    );
    expect(next.request_id).not.to.equal(first.request_id);
    expect(next.message).to.equal(first.message);
    expect(Object.keys(next).sort()).to.deep.equal(['message', 'request_id']);
    await element.startConversation();
    expect(JSON.parse(fetch.thirdCall.args[1].body)).to.deep.equal(next);
  });
  it('opens the conversation in place, without a popup, once it exists', async () => {
    const navigate = sinon.stub(Router, 'go');
    let respond!: (value: Response) => void;
    fetch.returns(
      new Promise<Response>((resolve) => {
        respond = resolve;
      })
    );
    const pending = element.startConversation();
    expect(open.called).to.equal(false);
    expect(navigate.called).to.equal(false);
    await waitUntil(() => fetch.called);
    const id = JSON.parse(fetch.firstCall.args[1].body).request_id;
    respond(new Response(JSON.stringify({ id })));
    await pending;
    expect(open.called).to.equal(false);
    expect(navigate.firstCall.args[0]).to.equal(
      `/console/flow-conversations/${id}/talk`
    );
  });
  it('navigates on phones only after the conversation exists', async () => {
    sinon.restore();
    sinon.stub(window, 'innerWidth').value(390);
    open = sinon.stub(window, 'open');
    const navigate = sinon.stub(Router, 'go');
    let respond!: (value: Response) => void;
    fetch = sinon.stub(window, 'fetch').returns(
      new Promise<Response>((resolve) => {
        respond = resolve;
      })
    );
    const pending = element.startConversation();
    expect(navigate.called).to.equal(false);
    expect(open.called).to.equal(false);
    await waitUntil(() => fetch.called);
    const id = JSON.parse(fetch.firstCall.args[1].body).request_id;
    respond(new Response(JSON.stringify({ id })));
    await pending;
    expect(navigate.firstCall.args[0]).to.equal(
      `/console/flow-conversations/${id}/talk`
    );
  });
  it('assigns a new identity when the first message changes after failure', async () => {
    fetch.rejects(new TypeError('Response lost'));
    await element.startConversation();
    element.conversationFirstMessage = 'Inspect the tests instead.';
    await element.startConversation();
    const first = JSON.parse(fetch.firstCall.args[1].body);
    const changed = JSON.parse(fetch.secondCall.args[1].body);
    expect(changed.request_id).not.to.equal(first.request_id);
    expect(changed.message).to.equal('Inspect the tests instead.');
  });
  it('opens nothing if starting fails', async () => {
    const navigate = sinon.stub(Router, 'go');
    fetch.rejects(new TypeError('Response lost'));
    await element.startConversation();
    expect(open.called).to.equal(false);
    expect(navigate.called).to.equal(false);
  });
});

describe('FlowView retirement', () => {
  afterEach(() => {
    sinon.restore();
    invalidateApiCaches();
    localStorage.removeItem('accessToken');
  });

  it('says a retired flow is retired and offers Restore instead of Run, Pause or Edit', async () => {
    const element = await mountPausedFlow(true);
    try {
      const banner = element.shadowRoot!.querySelector('[data-retired]');
      expect(banner, 'retired banner').to.exist;
      expect(banner!.textContent!.replace(/\s+/g, ' ')).to.contain(
        'This flow is retired.'
      );
      const ids = element['getFlowActions']().map(
        (action: { id: string; disabled?: boolean }) =>
          action.disabled ? action.id + ':disabled' : action.id
      );
      expect(ids).to.deep.equal(['run-now:disabled', 'restore', 'delete']);
    } finally {
      element.remove();
    }
  });

  it('restores through the endpoint with the loaded revision and stays paused', async () => {
    const element = await mountPausedFlow(true);
    const fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = String(input);
      const body = url.endsWith('/restore')
        ? { id: 'flow-1', is_enabled: false, retired_at: null }
        : {
            id: 'flow-1',
            name: 'Example flow',
            is_enabled: false,
            retired_at: null,
            revision: 5,
          };
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    try {
      await element['restoreFlow']();
      const restore = fetchStub.args.find((args) =>
        String(args[0]).endsWith('/flows/flow-1/restore')
      )!;
      expect(restore[1]!.method).to.equal('POST');
      expect(JSON.parse(String(restore[1]!.body))).to.deep.equal({
        config_revision: 4,
      });
      await waitUntil(() => element['flow'].revision === 5);
      expect(element['flow'].retired_at).to.equal(null);
      expect(element['flow'].is_enabled).to.equal(false);
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('[data-retired]')).to.equal(
        null
      );
    } finally {
      element.remove();
    }
  });
});

describe('Review setup route', () => {
  afterEach(() => setNewConsoleForTest(false));

  it('only takes over new flows without an explicit preset, in the new console', () => {
    const view = document.createElement('flow-view') as FlowView;
    for (const [search, flowId, on, setup] of [
      ['?setup=reviews', undefined, true, true],
      ['?setup=reviews&preset_id=preset', undefined, true, false],
      ['?setup=reviews', 'existing', true, false],
      ['', undefined, true, false],
      ['?setup=reviews', undefined, false, false],
    ] as const) {
      setNewConsoleForTest(on);
      view.onBeforeEnter({ params: { flowId }, search });
      expect(view.handlesConsoleEntry).to.equal(setup);
      const rendered = view.render() as { strings?: readonly string[] };
      expect(
        (rendered.strings ?? []).join('').includes('<review-setup>'),
        `${search} ${flowId} ${on}`
      ).to.equal(setup);
    }
  });
});
