import { expect, fixture, html, waitUntil, nextFrame } from '@open-wc/testing';
import { sendKeys } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { memberToken } from '../test-helpers/member-token';
import { ConsoleReadCache } from '../console-read-cache';
import { setConsoleSession } from '../console-session';
import { setNewConsoleForTest } from '../utils/console-preferences';
import { Router } from '../router';
import type { FlowView } from '../views/authed/flow-view';
import '../views/authed/flow-view';
import type { FlowChoiceList } from './flow-choice-list';
import type { FlowCreation } from './flow-creation';
import type { PreloopFlowForm } from './preloop-flow-form';

const preset = {
  id: 'weekly',
  slug: 'weekly-flow-review',
  name: 'Weekly review',
  agent_type: 'opencode',
  prompt_template: 'Review the outcomes',
  trigger_event_source: 'schedule',
  trigger_event_types: ['schedule'],
  schedule_config: {
    type: 'cron',
    expr: '0 7 * * 1',
    timezone: 'UTC',
    payload: { days: 7 },
  },
  webhook_config: { dedupe_path: '$.id', webhook_secret: 'not-stored' },
  is_enabled: false,
  agent_config: {},
  allowed_mcp_tools: [{ name: 'get_pull_request' }],
  allowed_mcp_servers: ['preloop-mcp'],
};
const reviewer = {
  ...preset,
  id: 'reviewer',
  slug: 'pull-request-reviewer',
  name: 'Reviewer',
  agent_type: 'codex',
  agent_config: { disable_session_summaries: true, reasoning_effort: 'high' },
  trigger_event_source: null,
  trigger_event_types: ['pull_request_opened'],
  schedule_config: null,
};
const trackerPreset = {
  ...preset,
  id: 'triage',
  name: 'Triage',
  agent_config: {
    sandbox_type: 'exec',
    enable_auto_lint: false,
    dispatch: {
      enabled: false,
      label: 'agent-ready',
      policy: {
        readiness: ['readiness:ready'],
        risk: ['risk:low'],
        complexity: ['complexity:low', 'complexity:medium'],
      },
    },
  },
  trigger_event_source: null,
  trigger_event_types: ['issue_opened'],
  schedule_config: null,
};
const implementation = {
  ...preset,
  id: 'implementation',
  name: 'Implement tickets',
  trigger_event_source: 'manual',
  trigger_event_types: [],
  schedule_config: null,
  git_clone_config: {
    enabled: true,
    verification: {
      mode: 'gate',
      gate_budget_seconds: 3600,
      profile: {
        version: 'v1',
        profile_id: 'generic-repository-default',
        description: '',
        strip_trailing_whitespace: false,
        always: [],
        rules: [],
        unknown_default: [
          {
            id: 'repository-profile-required',
            command: 'exit 1',
            reason: 'Name the checks',
            scope: 'unknown',
            timeout_seconds: 900,
          },
        ],
      },
    },
  },
};
const rows = [
  preset,
  reviewer,
  trackerPreset,
  ...Array.from({ length: 117 }, (_, i) => ({
    ...preset,
    id: 'row' + i,
    name: 'Preset ' + i,
  })),
];
const receipt = {
  saved: true,
  flow_id: 'created',
  can_view_runs: true,
  name: 'Weekly review',
  enabled: true,
  source: 'schedule',
  first_execution_id: null,
};
const plan = {
  plan_digest: 'digest',
  trigger: 'Weekly · UTC',
  model: null,
  runner: 'Hosted runner',
  price: null,
  tools: ['get_pull_request'],
  repositories: [],
  requirements: [],
  blockers: [],
  samples: [],
  unknowns: [],
};
const json = (value: unknown, status = 200): Response =>
  new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
const q = (root: Element, selector: string): HTMLElement =>
  root.shadowRoot!.querySelector<HTMLElement>(selector)!;
function input(node: HTMLElement, value: string, event = 'sl-input'): void {
  Object.assign(node, { value });
  node.dispatchEvent(new CustomEvent(event, { bubbles: true, composed: true }));
}

describe('New flow', () => {
  let cache: ConsoleReadCache;
  let writes: Record<string, unknown>[];
  let drafts: Record<string, unknown>[];
  let urls: URL[];
  let create: () => Response;
  let read: () => Response;
  let preview: () => Response;
  let failChoices: boolean;
  let runs: string[];
  let reviewState: string;
  let empty = false;
  let profile: string[] | null;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    setNewConsoleForTest(true);
    cache = new ConsoleReadCache({
      person: 'viewer',
      effectivePerson: 'viewer',
      scope: 'team',
      account: 'team',
      accessRevision: 'one',
    });
    urls = [];
    writes = [];
    drafts = [];
    failChoices = false;
    runs = ['2027-01-04T09:00:00Z'];
    reviewState = 'uncovered';
    empty = false;
    profile = null;
    create = () => json(receipt);
    read = () => json(receipt);
    preview = () => json(plan);
    sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(input.toString(), location.origin);
        urls.push(url);
        const path = url.pathname;
        if (path.endsWith('/auth/users/me'))
          return json({ id: 'viewer', permissions: profile });
        if (path.endsWith('/new/choices')) {
          if (failChoices) return json({}, 503);
          const params = url.searchParams;
          const start = Number(params.get('offset'));
          const items = empty
            ? []
            : params.get('kind') === 'preset'
              ? rows.filter((r) => r.name.includes(params.get('search') || ''))
              : params.get('kind') === 'project'
                ? [{ id: 'repo', name: 'Example' }]
                : [];
          return json(
            params.has('count_only')
              ? { matched: items.length }
              : { items: items.slice(start, start + 50) }
          );
        }
        if (path.endsWith('/flows/summary'))
          return new Response(
            JSON.stringify(
              url.searchParams.get('limit') === '0'
                ? []
                : [{ id: 'up', name: 'Earlier flow' }]
            ),
            {
              status: 200,
              headers: {
                'Content-Type': 'application/json',
                'X-Total-Count': '1',
              },
            }
          );
        if (path.endsWith('/presets/summary')) return json(rows);
        if (path.endsWith('/review-setup/coverage'))
          return json({
            preset_id: 'reviewer',
            events: ['pull_request_opened', 'pull_request_updated'],
            repositories: [
              {
                project_id: 'repo',
                state: reviewState,
                plan_digest: 'reviewed',
                samples: [{}],
              },
            ],
          });
        if (path.endsWith('/presets/limits'))
          return json({
            ...trackerPreset,
            id: 'limits',
            trigger_config: {
              gitlab_project_id: 123,
              filter_conditions: { gitlab_project_id: 456, labels: ['ready'] },
            },
          });
        if (path.endsWith('/presets/implementation'))
          return json(implementation);
        if (path.endsWith('/creation/check-suggestion'))
          return json({
            repository: 'example/app',
            command: 'npm ci && npm test',
            detected_from: 'package-lock.json',
          });
        if (path.includes('/presets/'))
          return json(rows.find((r) => path.endsWith('/' + r.id)));
        if (path.endsWith('/schedule/preview'))
          return json({
            description: 'Weekly',
            timezone: 'UTC',
            next_run_times: runs,
          });
        if (path.endsWith('/agents')) return json({ items: [] });
        if (path.endsWith('/trackers'))
          return json([
            {
              id: 'tracker',
              tracker_type: 'github',
              name: 'Development',
              is_valid: true,
              is_active: true,
            },
            {
              id: 'gitlab',
              tracker_type: 'gitlab',
              name: 'GitLab',
              is_valid: true,
              is_active: true,
            },
          ]);
        if (path.endsWith('/organizations'))
          return json({
            items: [{ id: 'org', tracker_id: 'tracker', name: 'Test' }],
          });
        if (path.endsWith('/projects/repo'))
          return json({ id: 'repo', name: 'Example', organization_id: 'org' });
        if (path.endsWith('/creation/preview')) {
          drafts.push(JSON.parse(String(init?.body)));
          return preview();
        }
        if (path.endsWith('/creation')) {
          writes.push(JSON.parse(String(init?.body)));
          return create();
        }
        if (path.includes('/creation/')) return read();
        return json([]);
      });
  });
  afterEach(() => {
    setConsoleSession(null);
    cache.dispose();
    sinon.restore();
    setNewConsoleForTest(false);
    localStorage.clear();
    sessionStorage.clear();
    history.replaceState(null, '', '/');
  });
  async function host(search = '', enabled = true): Promise<FlowView> {
    setNewConsoleForTest(enabled);
    setConsoleSession({ enabled, cache, permissions: profile });
    history.replaceState(null, '', '/console/flows/new' + search);
    const el = document.createElement('flow-view') as FlowView;
    el.onBeforeEnter({ params: {}, search: location.search });
    return fixture<FlowView>(html`${el}`);
  }
  async function start(search = ''): Promise<FlowCreation> {
    const view = await host(search);
    const wizard = q(view, 'flow-creation') as FlowCreation;
    await waitUntil(
      () =>
        !!q(
          wizard,
          'flow-choice-list,section sl-button,[role=alert],preloop-flow-form,section[aria-live]'
        )
    );
    return wizard;
  }
  const next = (wizard: Element) => q(wizard, '[data-primary]').click();
  async function editor(wizard: Element): Promise<PreloopFlowForm> {
    await waitUntil(
      () =>
        !!q(wizard, '[data-name]') &&
        !(q(wizard, '[data-primary]') as HTMLButtonElement)?.disabled
    );
    next(wizard);
    await waitUntil(
      () =>
        !!q(wizard, 'preloop-flow-form') &&
        !(q(wizard, '[data-primary]') as HTMLButtonElement)?.disabled
    );
    return q(wizard, 'preloop-flow-form') as PreloopFlowForm;
  }
  async function review(wizard: Element): Promise<void> {
    next(wizard);
    await waitUntil(() => !!q(wizard, 'what-this-allows'));
  }
  it('shows a real skeleton, counts independently and windows the choice rows', async () => {
    const wizard = await start();
    const picker = q(wizard, 'flow-choice-list');
    await waitUntil(() =>
      picker.shadowRoot!.textContent!.includes('120 matching')
    );
    const list = q(picker, 'flow-choice-window');
    expect(list.shadowRoot!.querySelectorAll('button.choice').length).lessThan(
      50
    );
    expect(urls.some((u) => u.searchParams.get('count_only') === 'true')).true;
    expect(urls.some((u) => u.pathname.endsWith('/trackers'))).false;
    input(q(picker, 'sl-input'), 'Weekly');
    await waitUntil(() =>
      picker.shadowRoot!.textContent!.includes('1 matching')
    );
    expect(q(list, 'button[data-id="weekly"]')).to.exist;
    expect(q(wizard, '.flow-steps')!.children).length(4);
  });
  it('marks the preset the address opened with, by its id alone', async () => {
    const wizard = await start('?preset_id=weekly');
    await waitUntil(() => !!q(wizard, '[data-name]'));
    const picker = q(wizard, 'flow-choice-list') as FlowChoiceList;
    expect(picker.fillFromAgent('Any name', 'weekly')).to.equal(true);
    await waitUntil(() => !picker.fillFromAgent('Weekly', 'not-there'));
    expect(picker.selected).to.deep.equal(['weekly']);
  });
  it('scrolls the list to the preset the address opened with', async () => {
    const wizard = await start('?preset_id=row40');
    const picker = q(wizard, 'flow-choice-list');
    await waitUntil(() => {
      const list = picker.shadowRoot?.querySelector('flow-choice-window');
      const row = list?.shadowRoot?.querySelector('button[data-id="row40"]');
      if (!row) return false;
      const body = list!.shadowRoot!.querySelector('tbody')!;
      const box = body.getBoundingClientRect();
      const top = row.getBoundingClientRect().top;
      return body.scrollTop > 0 && top >= box.top - 1 && top < box.bottom;
    }, 'the chosen preset is in view');
  });
  describe('with the implementation preset', () => {
    const verification = (draft: Record<string, any>) =>
      draft.git_clone_config.verification;
    const create = (wizard: Element) =>
      q(wizard, '[data-primary]') as HTMLButtonElement;
    async function undecided(): Promise<FlowCreation> {
      // The server's rule: the placeholder needs a command or a choice.
      preview = () => {
        const policy = verification(drafts.at(-1)!);
        const required =
          !policy.docs_only &&
          policy.profile.unknown_default[0].id ===
            'repository-profile-required';
        return json({
          ...plan,
          checks_required: required,
          blockers: required ? ['Enter the test or lint command.'] : [],
        });
      };
      const wizard = await start('?preset_id=implementation');
      await editor(wizard);
      await review(wizard);
      await waitUntil(
        () => (q(wizard, '[data-check-command]') as any)?.value !== ''
      );
      expect(create(wizard).disabled).to.be.true;
      return wizard;
    }
    async function decide(wizard: Element): Promise<void> {
      q(wizard, '[data-use-checks]').click();
      await waitUntil(() => !create(wizard).disabled);
    }

    it('asks for a command, offers a detected one and saves it', async () => {
      const wizard = await undecided();
      const field = q(wizard, '[data-check-command]') as any;
      expect(field.value).to.equal('npm ci && npm test');
      expect(field.helpText).to.contain('package-lock.json in example/app');
      await decide(wizard);

      // An edited command is not saved until it is used.
      input(q(wizard, '[data-check-command]'), 'npm run lint');
      await waitUntil(() => create(wizard).disabled);
      await decide(wizard);
      create(wizard).click();
      await waitUntil(() => writes.length === 1);
      const saved = verification((writes[0] as any).flow);
      expect(saved.profile.unknown_default).to.have.length(1);
      expect(saved.profile.unknown_default[0]).to.include({
        id: 'repository-checks',
        command: 'npm run lint',
      });
    });

    it('saves docs only as an explicit choice and keeps it after Back', async () => {
      const wizard = await undecided();
      input(q(wizard, '[data-checks] sl-radio-group'), 'docs', 'sl-change');
      await waitUntil(() => !q(wizard, '[data-check-command]'));
      expect(create(wizard).disabled).to.be.true;
      await decide(wizard);
      const back = [
        ...wizard.shadowRoot!.querySelectorAll<HTMLElement>('sl-button'),
      ].find((node) => node.textContent!.trim() === 'Back')!;
      back.click();
      await waitUntil(() => !q(wizard, 'what-this-allows'));
      await review(wizard);
      await waitUntil(() => !create(wizard).disabled);
      create(wizard).click();
      await waitUntil(() => writes.length === 1);
      const saved = verification((writes[0] as any).flow);
      expect(saved.docs_only).to.be.true;
      expect(saved.profile.unknown_default[0].id).to.equal(
        'repository-profile-required'
      );
    });
  });
  it('starts blank by keyboard, omits hidden inputs and saves paused without a model', async () => {
    const wizard = await start();
    const picker = q(wizard, 'flow-choice-list');
    q(picker, '[data-id=blank]').focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => q(wizard, '[data-name]'));
    next(wizard);
    await nextFrame();
    expect(wizard.shadowRoot!.textContent).contains('Name this flow.');
    input(q(wizard, '[data-name]'), 'Blank');
    const form = await editor(wizard);
    expect(
      q(
        form,
        '[data-field=tracker],schedule-config-editor,[data-field=chat_alias]'
      )
    ).not.to.exist;
    input(q(form, '.prompt'), 'Summarize');
    await review(wizard);
    expect(drafts[0]).to.include({
      name: 'Blank',
      trigger_event_source: 'manual',
      is_enabled: false,
    });
    for (const key of [
      'chat_alias',
      'schedule_config',
      'trigger_config',
      'trigger_project_ids',
      'webhook_config',
      'notifications',
      'ai_model_id',
    ])
      expect(drafts[0]).not.to.have.property(key);
    create = () => json({ ...receipt, enabled: false });
    next(wizard);
    next(wizard);
    await waitUntil(() =>
      wizard.shadowRoot!.textContent!.includes('Saved paused.')
    );
    expect(writes).length(1);
  });
  it('does not go on with a schedule that can never fire', async () => {
    runs = [];
    const wizard = await start('?preset_id=weekly');
    const form = await editor(wizard);
    next(wizard);
    await waitUntil(() =>
      form.shadowRoot!.textContent!.includes('This schedule never fires.')
    );
    // The form's own message is far below: say it beside the schedule too.
    const schedule = q(form, 'schedule-config-editor');
    await waitUntil(() => !!q(schedule, '[role=alert]'));
    expect(q(schedule, '[role=alert]').textContent).to.contain(
      'Choose a day and time that exist.'
    );
    expect(q(wizard, 'preloop-flow-form')).to.exist;
    expect(drafts).empty;
    runs = ['2027-01-04T09:00:00Z'];
    await review(wizard);
    expect(drafts).length(1);
  });
  it('keeps schedule payload and the same editor on Back, then resumes a changed prompt on reload', async () => {
    const wizard = await start('?preset_id=weekly');
    const form = await editor(wizard);
    expect(q(form, 'schedule-config-editor')).to.exist;
    input(q(form, '.prompt'), 'Edited prompt');
    await nextFrame();
    expect(JSON.stringify(sessionStorage)).not.contains('not-stored');
    await review(wizard);
    expect(drafts[0].schedule_config).deep.equal(preset.schedule_config);
    expect(drafts[0]).not.to.have.property('webhook_config');
    expect(writes).empty;
    q(wizard, '.flow-actions sl-button').click();
    await nextFrame();
    expect(q(wizard, 'preloop-flow-form')).equal(form);
    wizard.remove();
    const again = await start('?preset_id=weekly');
    await waitUntil(
      () =>
        !!q(again, 'preloop-flow-form') &&
        !!q(q(again, 'preloop-flow-form'), '.prompt')
    );
    await review(again);
    expect(drafts[1].prompt_template).equal('Edited prompt');
    expect(drafts[1].source_preset_id).equal('weekly');
  });
  it('routes the built-in reviewer only on selection and keeps explicit preset links in the editor', async () => {
    const go = sinon.stub(Router, 'go');
    const wizard = await start();
    const list = q(q(wizard, 'flow-choice-list'), 'flow-choice-window');
    await waitUntil(() => q(list, 'button[data-id=reviewer]'));
    q(list, 'button[data-id=reviewer]').click();
    expect(go.calledWith('/console/flows/new?setup=reviews')).true;
    const linked = await start('?setup=reviews&preset_id=reviewer#settings');
    expect(await editor(linked)).to.exist;
    expect(go.callCount).equal(1);
  });
  it('keeps classic isolated, including the review query', async () => {
    const classic = await host('?setup=reviews', false);
    await waitUntil(() => q(classic, 'preloop-flow-form'));
    expect(q(classic, 'flow-creation,review-setup')).not.to.exist;
    expect(
      urls.some(
        (u) =>
          u.pathname.includes('/creation') ||
          u.pathname.endsWith('/new/choices')
      )
    ).false;
  });
  it('keeps both privacy controls on Classic reviewer preset links', async () => {
    const classic = await host('?preset_id=reviewer', false);
    await waitUntil(() => !!q(classic, 'preloop-flow-form'));
    const form = q(classic, 'preloop-flow-form');
    await waitUntil(() => !!q(form, '[data-field=require-zdr]'));
    expect(
      (q(form, '[data-field=disable-session-summaries]') as HTMLInputElement)
        .checked
    ).true;
    expect(q(classic, 'review-setup,flow-creation')).to.be.null;
    expect(urls.some((url) => url.pathname.includes('/review-setup/'))).false;
    expect(writes).empty;
  });
  const fullReview =
    '?preset_id=reviewer&trackerId=tracker&project=repo&ai_model_id=chosen&review_trigger=updates';

  it('carries review choices into the full editor and keeps changes for explicit review', async () => {
    const wizard = await start(fullReview);
    const form = await editor(wizard);
    const coverage = urls.find((url) =>
      url.pathname.endsWith('/review-setup/coverage')
    )!;
    expect(Object.fromEntries(coverage.searchParams)).deep.equal({
      tracker_id: 'tracker',
      project_id: 'repo',
      trigger: 'updates',
      ai_model_id: 'chosen',
    });
    expect(form.flow).to.include({
      trigger_event_source: 'tracker',
      trigger_organization_id: 'org',
      ai_model_id: 'chosen',
      runner_pool: 'server',
    });
    expect(form.flow.trigger_event_types).deep.equal([
      'pull_request_opened',
      'pull_request_updated',
    ]);
    expect(form.flow.trigger_project_ids).deep.equal(['repo']);
    const summaries = q(
      form,
      '[data-field=disable-session-summaries]'
    ) as HTMLInputElement;
    expect(summaries.checked).true;
    expect(q(form, '[data-field=triage-dispatch]')).not.to.exist;
    expect(q(form, '[data-field=require-zdr]')).to.exist;
    expect(drafts).empty;
    expect(writes).empty;
    summaries.checked = false;
    summaries.dispatchEvent(new Event('sl-change'));
    await review(wizard);
    expect(drafts[0]).to.include({
      source_preset_id: 'reviewer',
      ai_model_id: 'chosen',
    });
    expect(drafts[0].agent_config).to.include({
      disable_session_summaries: false,
      reasoning_effort: 'high',
    });
    expect(writes).empty;
  });

  it('keeps tracker edits on reload of the quick setup link', async () => {
    const wizard = await start(fullReview);
    const form = await editor(wizard);
    input(q(form, '[data-field=tracker]'), 'gitlab', 'sl-change');
    await nextFrame();
    wizard.remove();
    const again = await start(fullReview);
    await waitUntil(() => !!q(again, 'preloop-flow-form'));
    const restored = q(again, 'preloop-flow-form') as PreloopFlowForm;
    await waitUntil(() => !!q(restored, '.prompt'));
    expect(restored.flow.trigger_event_source).equal('gitlab');
    expect(restored.flow.trigger_project_ids).undefined;
    expect(restored.flow.ai_model_id).equal('chosen');
    expect(writes).empty;
  });

  it('does not prefill a reviewer when the selected scope is already covered', async () => {
    reviewState = 'covered';
    const wizard = await start(fullReview);
    await waitUntil(() => !!q(wizard, '[role=alert]'));
    expect(q(wizard, '[role=alert]').textContent).to.include('Set up review');
    expect(q(wizard, '[data-name],preloop-flow-form')).to.be.null;
    expect(drafts).empty;
    expect(writes).empty;
  });

  it('does not open a scoped review draft with missing setup permissions', async () => {
    profile = ['create_flows', 'view_flows'];
    const wizard = await start(fullReview);
    expect(q(wizard, '[role=alert]')).to.exist;
    expect(q(wizard, 'preloop-flow-form,[data-primary]')).to.be.null;
    expect(urls.some((url) => url.pathname.includes('/review-setup/'))).false;
    expect(writes).empty;
  });
  it('opts into triage dispatch before preview and creates the reviewed policy', async () => {
    const wizard = await start(
      '?preset_id=triage&trackerId=gitlab&project=repo'
    );
    const form = await editor(wizard);
    const toggle = q(form, '[data-field=triage-dispatch]') as HTMLInputElement;
    expect(toggle).to.exist;
    expect(toggle.checked).false;
    const help = toggle.parentElement!.textContent!;
    for (const term of [
      'agent-ready',
      'Automated Issue Implementation',
      ...Object.values(trackerPreset.agent_config.dispatch.policy).flat(),
    ]) {
      expect(help).contains(term);
    }
    toggle.checked = true;
    toggle.dispatchEvent(new Event('sl-change'));
    await review(wizard);
    const config = trackerPreset.agent_config;
    expect(config.dispatch.enabled).false;
    expect(drafts[0].agent_config).deep.equal({
      ...config,
      dispatch: { ...config.dispatch, enabled: true },
    });
    next(wizard);
    await waitUntil(() => writes.length === 1);
    expect(writes[0].flow).deep.equal(drafts[0]);
  });

  it('does not preselect repositories and returns from Connect with the same edited draft', async () => {
    const wizard = await start('?preset_id=triage');
    const form = await editor(wizard);
    expect(form.flow.trigger_project_ids).undefined;
    input(q(form, '.prompt'), 'Read the issue');
    await nextFrame();
    const go = sinon.stub(Router, 'go');
    form.dispatchEvent(new CustomEvent('connect-tracker'));
    expect(go.firstCall.args[0]).contains('dialog=connect');
    wizard.remove();
    const returned = await start('?draft=flow&trackerId=tracker&project=repo');
    await waitUntil(
      () =>
        !!q(returned, 'preloop-flow-form') &&
        !!q(q(returned, 'preloop-flow-form'), 'flow-choice-list[kind=project]')
    );
    await review(returned);
    expect(drafts[0]).include({
      trigger_event_source: 'tracker',
      prompt_template: 'Read the issue',
      source_preset_id: 'triage',
    });
    expect(drafts[0].trigger_project_ids).deep.equal(['repo']);
    expect(drafts[0]).not.to.have.property('schedule_config');
  });
  it('reviews the exact GitLab event filter by keyboard and creates the same draft', async () => {
    const wizard = await start(
      '?preset_id=triage&trackerId=gitlab&project=repo'
    );
    const form = await editor(wizard);
    const ids = q(form, '[data-field=gitlab_project_id]');
    expect(ids).to.exist;
    q(form, '[data-field=events]').focus();
    await sendKeys({ press: 'Tab' });
    expect(form.shadowRoot!.activeElement).equal(ids);
    const textarea = ids.shadowRoot!.querySelector('textarea')!;
    expect(textarea.getAttribute('aria-describedby')).equal('help-text');
    expect(ids.textContent).matches(/Preloop\s+UUIDs/);
    await sendKeys({ type: '123,,456' });
    next(wizard);
    await nextFrame();
    expect(drafts).empty;
    expect(form.shadowRoot!.activeElement).equal(ids);
    expect(ids.textContent).contains('positive');
    textarea.select();
    await sendKeys({ type: '123, 456' });
    expect((ids as HTMLTextAreaElement).value).equal('123, 456');
    await review(wizard);
    expect(drafts[0].trigger_project_ids).deep.equal(['repo']);
    expect(drafts[0].trigger_config).deep.equal({
      gitlab_project_id: [123, 456],
    });
    expect(q(wizard, 'dl').textContent).contains('GitLab project IDs');
    expect(q(wizard, 'dl').textContent).contains('123, 456');
    next(wizard);
    await waitUntil(() => writes.length === 1);
    expect(writes[0].flow).deep.equal(drafts[0]);
  });
  it('restores a partial list without falling back to an earlier ID or an unfiltered draft', async () => {
    const url = '?preset_id=triage&trackerId=gitlab&project=repo';
    const wizard = await start(url);
    const form = await editor(wizard);
    const field = '[data-field=gitlab_project_id]';
    input(q(form, field), '123');
    input(q(form, field), '123,');
    await form.updateComplete;
    wizard.remove();
    const restored = await start(url);
    await waitUntil(
      () => !!q(restored, 'preloop-flow-form')?.shadowRoot?.querySelector(field)
    );
    const draft = q(restored, 'preloop-flow-form');
    const ids = q(draft, field);
    expect((ids as HTMLTextAreaElement).value).equal('123,');
    next(restored);
    await nextFrame();
    expect(drafts).empty;
    input(ids, '');
    await review(restored);
    expect(drafts[0]).not.to.have.property('trigger_config');
    expect(drafts[0].trigger_project_ids).deep.equal(['repo']);
  });
  it('requires an explicit choice between conflicting preset IDs and keeps the nested labels', async () => {
    const wizard = await start(
      '?preset_id=limits&trackerId=gitlab&project=repo'
    );
    const form = await editor(wizard);
    const field = q(form, '[data-field=gitlab_project_id]');
    expect(field.textContent).contains('Conflicting filters');
    next(wizard);
    await nextFrame();
    expect(drafts).empty;
    input(field, '456');
    await review(wizard);
    expect(drafts[0].trigger_config).deep.equal({
      gitlab_project_id: 456,
      filter_conditions: { labels: ['ready'] },
    });
  });
  it('rechecks enablement, reconciles a lost response and links only the first actual case', async () => {
    const wizard = await start('?preset_id=weekly');
    await editor(wizard);
    await review(wizard);
    q(wizard, 'sl-switch').click();
    await waitUntil(() => drafts.length === 2);
    await wizard.updateComplete;
    await nextFrame();
    await waitUntil(
      () =>
        q(wizard, '[data-primary]').textContent?.trim() === 'Create flow' &&
        !!q(wizard, 'what-this-allows') &&
        !(q(wizard, '[data-primary]') as HTMLButtonElement).disabled
    );
    expect(drafts[1].is_enabled).true;
    create = () => json({}, 503);
    next(wizard);
    next(wizard);
    await waitUntil(() =>
      wizard.shadowRoot!.textContent!.includes('Waiting for the first')
    );
    expect(writes).length(1);
    expect(
      urls.some((u) => u.pathname.endsWith('/creation/' + writes[0].request_id))
    ).true;
    expect(q(wizard, 'a[href*="executions"]')).not.to.exist;
    read = () => json({ ...receipt, first_execution_id: 'first' });
    wizard.remove();
    const restored = await start('?preset_id=weekly');
    await waitUntil(() => q(restored, 'a[href*="first"]'));
    expect(writes).length(1);
  });
  it('keeps a failed preview editable and blocks a stale or ineligible save', async () => {
    const wizard = await start('?preset_id=weekly');
    await editor(wizard);
    preview = () => json({ detail: 'Check the connection first.' }, 422);
    next(wizard);
    await waitUntil(() => q(wizard, '[role=alert]'));
    preview = () => json({ ...plan, blockers: ['No eligible runner.'] });
    await review(wizard);
    expect((q(wizard, '[data-primary]') as HTMLButtonElement).disabled).true;
    expect(writes).empty;
  });
  it('retries a failed catalogue in place and clears the draft on revocation', async () => {
    failChoices = true;
    const wizard = await start();
    const picker = q(wizard, 'flow-choice-list');
    await waitUntil(() => q(picker, '[role=alert]'));
    failChoices = false;
    q(picker, 'sl-button').click();
    await waitUntil(() =>
      picker.shadowRoot!.textContent!.includes('120 matching')
    );
    q(picker, '[data-id=blank]').click();
    await nextFrame();
    input(q(wizard, '[data-name]'), 'Draft name');
    cache.dispose();
    await nextFrame();
    expect(q(wizard, 'flow-choice-list')).not.to.exist;
    expect(JSON.stringify(sessionStorage)).not.contains('Draft name');
  });
  it('keeps the draft for the same person when the session ends', async () => {
    localStorage.setItem('accessToken', memberToken(1));
    const wizard = await start('?preset_id=weekly');
    const form = await editor(wizard);
    const key = 'sk-' + 'test0123456789abcdef';
    input(q(form, '.prompt'), 'Resume my edits with ' + key);
    await nextFrame();
    expect(JSON.stringify(sessionStorage)).not.contains(key);
    localStorage.removeItem('accessToken');
    cache.dispose();
    expect(await wizard.confirmLeave()).true;
    wizard.remove();
    expect(JSON.stringify(sessionStorage)).contains('Resume my edits');
    localStorage.setItem('accessToken', memberToken(2));
    invalidateApiCaches();
    expect(JSON.stringify(sessionStorage)).contains('Resume my edits');
    localStorage.setItem('accessToken', memberToken(3, 'somebody-else'));
    invalidateApiCaches();
    expect(JSON.stringify(sessionStorage)).not.contains('Resume my edits');
  });
  it('refuses a reader without fetching hidden choices', async () => {
    profile = ['view_flows'];
    const wizard = await start();
    expect(wizard.shadowRoot!.textContent).contains(
      'Only flow creators may save.'
    );
    expect(urls.some((u) => u.pathname.endsWith('/new/choices'))).false;
  });

  it('keeps Start blank available with no presets and requests only active fields', async () => {
    empty = true;
    const wizard = await start();
    const picker = q(wizard, 'flow-choice-list');
    await waitUntil(() =>
      picker.shadowRoot!.textContent!.includes('No presets are available here.')
    );
    q(picker, '[data-id=blank]').click();
    await nextFrame();
    expect(wizard.shadowRoot!.activeElement).equal(q(wizard, '[data-name]'));
    input(q(wizard, '[data-name]'), 'On demand');
    const form = await editor(wizard);
    expect(wizard.shadowRoot!.querySelectorAll('[variant=primary]')).length(1);
    expect(urls.some((u) => u.pathname.endsWith('/trackers'))).false;
    input(q(form, '.prompt'), 'Prepare changes');
    input(q(form, 'sl-radio-group'), 'flow', 'sl-change');
    await waitUntil(() => !!q(form, 'flow-choice-list[kind=flow]'));
    const pickerFlow = q(form, 'flow-choice-list[kind=flow]');
    await waitUntil(
      () => !!q(q(pickerFlow, 'flow-choice-window'), 'button[data-id=up]')
    );
    expect(
      urls.some(
        (u) =>
          u.pathname.endsWith('/flows/summary') &&
          u.searchParams.get('limit') === '0'
      )
    ).true;
    input(q(form, 'sl-radio-group'), 'tracker', 'sl-change');
    await waitUntil(() => urls.some((u) => u.pathname.endsWith('/trackers')));
    input(q(form, 'sl-radio-group'), 'manual', 'sl-change');
    await nextFrame();
    await review(wizard);
    expect(drafts[0]).not.to.have.property('trigger_config');
    expect(drafts[0].trigger_event_types).deep.equal([]);
    expect(wizard.shadowRoot!.activeElement).equal(q(wizard, 'h1'));
  });
  it('keeps a pending request and edited draft across a reload even when reconciliation is interrupted', async () => {
    const wizard = await start('?preset_id=weekly');
    const form = await editor(wizard);
    input(q(form, '.prompt'), 'Resume my edits');
    await review(wizard);
    create = () => json({}, 503);
    read = () => json({}, 503);
    next(wizard);
    await waitUntil(() => !!q(wizard, '[role=alert]'));
    wizard.remove();
    const again = await start('?preset_id=weekly');
    await waitUntil(() => !!q(again, '[role=alert] sl-button'));
    read = () => json({}, 404);
    q(again, '[role=alert] sl-button').click();
    await waitUntil(
      () =>
        !!q(again, 'preloop-flow-form') &&
        !!q(q(again, 'preloop-flow-form'), '.prompt')
    );
    await review(again);
    expect(drafts[1].prompt_template).equal('Resume my edits');
    create = () => json({ ...receipt, enabled: false });
    next(again);
    await waitUntil(() => writes.length === 2);
    expect(writes[1].request_id).equal(writes[0].request_id);
    await waitUntil(() =>
      again.shadowRoot!.textContent!.includes('Saved paused.')
    );
    expect(JSON.stringify(sessionStorage)).not.contains('Resume my edits');
  });
  it('asks before leaving and returns focus on cancel', async () => {
    const wizard = await start();
    q(q(wizard, 'flow-choice-list'), '[data-id=blank]').click();
    await nextFrame();
    input(q(wizard, '[data-name]'), 'Keep this draft');
    const leave = wizard.confirmLeave();
    await waitUntil(
      () =>
        document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.activeElement?.classList.contains('cancel') === true
    );
    q(document.querySelector('confirm-dialog')!, 'sl-button.cancel').click();
    expect(await leave).false;
    expect(JSON.stringify(sessionStorage)).contains('Keep this draft');
    await waitUntil(
      () => wizard.shadowRoot!.activeElement === q(wizard, '[data-name]')
    );
    const discard = wizard.confirmLeave();
    await nextFrame();
    q(
      document.querySelector('confirm-dialog')!,
      '[data-testid=confirm-dialog-confirm]'
    ).click();
    expect(await discard).true;
    expect(JSON.stringify(sessionStorage)).not.contains('Keep this draft');
  });
  it('drops the prompt and previous access samples on a role change during review', async () => {
    const wizard = await start('?preset_id=weekly');
    await editor(wizard);
    await review(wizard);
    preview = () => json({}, 403);
    q(wizard, 'sl-switch').click();
    await waitUntil(() =>
      wizard.shadowRoot!.textContent!.includes('Only flow creators')
    );
    expect(q(wizard, 'what-this-allows,preloop-flow-form')).not.to.exist;
    expect(JSON.stringify(sessionStorage)).not.contains('Review the outcomes');
    expect(writes).empty;
  });
  it('preserves a create-only caller and never guesses a case link or model', async () => {
    profile = ['create_flows'];
    const wizard = await start();
    q(wizard, 'section sl-button').click();
    await nextFrame();
    input(q(wizard, '[data-name]'), 'Restricted');
    const form = await editor(wizard);
    input(q(form, '.prompt'), 'Plan work');
    expect(q(form, 'flow-choice-list[kind=model]')).not.to.exist;
    await review(wizard);
    create = () => json({ saved: true });
    next(wizard);
    await waitUntil(() =>
      wizard.shadowRoot!.textContent!.includes(
        'Ask an admin for access to runs.'
      )
    );
    expect(writes).length(1);
    expect(
      urls.some(
        (u) =>
          u.pathname.endsWith('/new/choices') ||
          u.pathname.endsWith('/trackers')
      )
    ).false;
    expect(q(wizard, 'a[href*="executions"]')).not.to.exist;
  });

  it('loads the next window only on demand and keeps it bounded', async () => {
    const wizard = await start();
    const picker = q(wizard, 'flow-choice-list');
    await waitUntil(() =>
      picker.shadowRoot!.textContent!.includes('120 matching')
    );
    const list = q(picker, 'flow-choice-window');
    await waitUntil(() => !!q(list, 'button.more'));
    q(list, 'button.more').click();
    await waitUntil(() =>
      urls.some((u) => u.searchParams.get('offset') === '50')
    );
    await nextFrame();
    expect(list.shadowRoot!.querySelectorAll('button.choice').length).lessThan(
      50
    );
    expect(urls.some((u) => u.searchParams.get('offset') === '100')).false;
  });
  it('removes a chat alias and schedule on switching to manual', async () => {
    const wizard = await start('?preset_id=weekly');
    const form = await editor(wizard);
    input(q(form, 'sl-radio-group'), 'chat', 'sl-change');
    await nextFrame();
    input(q(form, '[data-field=chat_alias]'), 'updates');
    expect(q(form, 'schedule-config-editor')).not.to.exist;
    input(q(form, 'sl-radio-group'), 'manual', 'sl-change');
    await nextFrame();
    expect(q(form, '[data-field=chat_alias]')).not.to.exist;
    await review(wizard);
    expect(drafts[0]).to.include({ trigger_event_source: 'manual' });
    for (const key of [
      'chat_alias',
      'schedule_config',
      'trigger_config',
      'webhook_config',
    ])
      expect(drafts[0]).not.to.have.property(key);
  });
  it('reconciles an invalid success body and clears a deleted case link', async () => {
    const wizard = await start('?preset_id=weekly');
    await editor(wizard);
    await review(wizard);
    create = () => json({});
    next(wizard);
    await waitUntil(() =>
      wizard.shadowRoot!.textContent!.includes('Waiting for the first')
    );
    read = () => json({}, 410);
    q(wizard, 'section[aria-live] sl-button').click();
    await waitUntil(() =>
      wizard.shadowRoot!.textContent!.includes('This flow has been deleted.')
    );
    expect(q(wizard, 'a[href*="executions"]')).not.to.exist;
    expect(writes).length(1);
  });
});
