import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  oneEvent,
  waitUntil,
} from '@open-wc/testing';
import sinon, { SinonSandbox } from 'sinon';

import './preloop-flow-form.ts';
import type { PreloopFlowForm } from './preloop-flow-form';

const GITHUB_TRACKER = {
  id: 'tracker-github',
  name: 'GitHub',
  tracker_type: 'github',
};

const ISSUE_TRIAGE = {
  id: 'preset-001',
  name: 'Issue Triage Assistant',
  description: 'Automatically analyze new issues.',
  icon: 'funnel',
  prompt_template: 'Triage this issue.',
  trigger_event_types: ['issue_opened'],
  allowed_mcp_tools: [{ name: 'get_issue' }],
  agent_type: 'codex',
  agent_config: {},
};

const PR_REVIEWER = {
  id: 'preset-002',
  name: 'Pull Request Reviewer',
  description: 'Review a pull request when it opens.',
  icon: 'code-square',
  prompt_template: 'Review this pull request.',
  trigger_event_types: ['pull_request_opened'],
  allowed_mcp_tools: [{ name: 'get_pull_request' }],
  agent_type: 'codex',
  agent_config: {},
  git_clone_config: { enabled: true, create_pull_request: false },
  webhook_config: { supersede_on_update: true },
};

const OBSERVE_EVAL = {
  id: 'preset-003',
  name: 'Observe / Eval',
  description: 'Watch a repository on a schedule.',
  icon: 'eye',
  prompt_template: 'Observe the repository.',
  trigger_event_types: [],
  allowed_mcp_tools: [],
  agent_type: 'codex',
  agent_config: {},
};

const DAILY_REVIEW = {
  ...OBSERVE_EVAL,
  id: 'preset-004',
  name: 'Daily review',
  trigger_event_source: null,
  trigger_event_types: ['schedule'],
  schedule_config: {
    type: 'daily',
    at: '06:00',
    timezone: 'UTC',
    payload: { previous_result_execution_id: 'last' },
  },
};

const PRESETS = [ISSUE_TRIAGE, PR_REVIEWER, OBSERVE_EVAL, DAILY_REVIEW];

describe('PreloopFlowForm presets', () => {
  let sandbox: SinonSandbox;
  let previousUrl: string;

  beforeEach(() => {
    previousUrl = `${window.location.pathname}${window.location.search}`;
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    sandbox.stub(window, 'fetch').callsFake(async (url: any) => {
      const target = String(url);
      if (target.includes('/api/v1/flows/presets')) {
        return new Response(JSON.stringify(PRESETS));
      }
      if (target.includes('/api/v1/trackers')) {
        return new Response(JSON.stringify([GITHUB_TRACKER]));
      }
      if (target.includes('/api/v1/agents')) {
        return new Response(JSON.stringify({ items: [] }));
      }
      if (target.includes('/api/v1/organizations')) {
        return new Response(JSON.stringify({ items: [] }));
      }
      return new Response(JSON.stringify([]));
    });
  });

  afterEach(() => {
    window.history.replaceState({}, '', previousUrl);
    fixtureCleanup();
    sandbox.restore();
    localStorage.clear();
  });

  const mount = async (flow: Record<string, unknown> = {}) => {
    const element = await fixture<PreloopFlowForm>(
      html`<preloop-flow-form .flow=${flow}></preloop-flow-form>`
    );
    while ((element as any)._loadingReferenceData) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    await element.updateComplete;
    return element;
  };

  const submit = async (element: PreloopFlowForm) => {
    const submitted = oneEvent(element, 'flow-submit');
    void (element as any).handleFormSubmit(new Event('submit'));
    const event = await submitted;
    return event.detail.flow;
  };

  const picker = (element: PreloopFlowForm) =>
    element.shadowRoot!.querySelector('preloop-flow-preset-picker') as any;

  it('loads one preset on demand and preserves the draft on failure', async () => {
    const fetch = window.fetch as sinon.SinonStub;
    const detail = '/api/v1/flows/presets/' + ISSUE_TRIAGE.id;
    fetch
      .withArgs('/api/v1/flows/presets/summary', sinon.match.any)
      .callsFake(
        async () =>
          new Response(
            JSON.stringify([{ id: ISSUE_TRIAGE.id, name: ISSUE_TRIAGE.name }])
          )
      );
    const request = fetch.withArgs(detail, sinon.match.any);
    request.onFirstCall().resolves(new Response('{}', { status: 503 }));
    request.onSecondCall().resolves(new Response(JSON.stringify(ISSUE_TRIAGE)));
    const form: any = await mount({ name: 'Draft' });
    expect(request.callCount).to.equal(0);
    await form.applyPresetSelection(ISSUE_TRIAGE.id);
    expect(form.flow.name).to.equal('Draft');
    expect(form.failedPreset).to.equal(ISSUE_TRIAGE.id);
    await form.applyPresetSelection(ISSUE_TRIAGE.id);
    expect(request.callCount).to.equal(2);
    expect(form.flow.prompt_template).to.equal(ISSUE_TRIAGE.prompt_template);
  });

  it('ignores a late response after starting fresh', async () => {
    const form: any = await mount();
    form.presets = [{ id: ISSUE_TRIAGE.id, name: ISSUE_TRIAGE.name }];
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    (window.fetch as sinon.SinonStub)
      .withArgs('/api/v1/flows/presets/' + ISSUE_TRIAGE.id, sinon.match.any)
      .returns(pending);
    const selection = form.applyPresetSelection(ISSUE_TRIAGE.id);
    await form.applyPresetSelection('blank');
    finish(new Response(JSON.stringify(ISSUE_TRIAGE)));
    await selection;
    expect(form.pickerSelectedId).to.equal('blank');
    expect(form.flow.prompt_template).to.equal(undefined);
  });

  it('scopes project reads and does not reload for unrelated edits', async () => {
    const form: any = await mount({
      id: 'f',
      trigger_event_source: GITHUB_TRACKER.id,
      trigger_organization_id: 'one',
    });
    await form.handleOrganizationChange({ target: { value: 'two' } });
    form.flow = { ...form.flow, name: 'New title' };
    await form.updateComplete;
    const urls = (window.fetch as sinon.SinonStub)
      .getCalls()
      .map((call) => String(call.args[0]));
    expect(urls.filter((url) => url.includes('/projects?'))).to.deep.equal([
      '/api/v1/projects?organization_id=one&limit=1000',
      '/api/v1/projects?organization_id=two&limit=1000',
    ]);
    expect(urls.filter((url) => url.includes('/organizations'))).to.have.length(
      1
    );
    expect(urls.some((url) => url.includes('/presets'))).to.be.false;
  });

  it('does not set flow.id when selecting a preset and submits source_preset_id without id', async () => {
    const element = await mount();
    await (element as any).applyPresetSelection('preset-002');
    await element.updateComplete;

    expect(element.flow.id).to.equal(undefined);
    expect((element as any).sourcePresetId).to.equal('preset-002');

    const payload = await submit(element);
    expect(payload.source_preset_id).to.equal('preset-002');
    expect(payload.is_enabled).to.equal(false);
    expect(
      element.shadowRoot!.querySelector('[data-testid=preset-disabled-notice]')
        ?.textContent
    ).to.include('saved paused');
    expect(payload).to.not.have.property('id');
    expect(payload.webhook_config).to.deep.equal({ supersede_on_update: true });
  });

  it('preserves a preset schedule when the account has a tracker', async () => {
    const element = await mount();
    await (element as any).applyPresetSelection(DAILY_REVIEW.id);
    await element.updateComplete;

    expect(element.shadowRoot!.querySelector('schedule-config-editor')).to
      .exist;
    const payload = await submit(element);
    expect(payload.trigger_event_source).to.equal('schedule');
    expect(payload.trigger_event_types).to.deep.equal(['schedule']);
    expect(payload.schedule_config).to.deep.equal(DAILY_REVIEW.schedule_config);
    expect(payload.is_enabled).to.equal(false);
  });

  it('requires a tracker after switching away from a schedule in an account without trackers', async () => {
    const element = await mount();
    (element as any).trackers = [];
    await (element as any).applyPresetSelection(DAILY_REVIEW.id);
    await (element as any).applyPresetSelection(PR_REVIEWER.id);

    expect((element as any).triggerType).to.equal('tracker');
    expect(element.flow.schedule_config).to.equal(undefined);
    expect(element.shadowRoot!.querySelector('schedule-config-editor')).to.not
      .exist;

    const submitted = sandbox.spy();
    element.addEventListener('flow-submit', submitted);
    await (element as any).handleFormSubmit(new Event('submit'));
    expect(submitted.called).to.equal(false);
    expect(element.shadowRoot!.textContent).to.include(
      'Choose a tracker for this trigger.'
    );
  });

  it('keeps the saved webhook settings when a preset flow is reopened and edited', async () => {
    const element = await mount({
      id: 'reviewer-flow',
      name: 'Configured reviewer',
      prompt_template: 'Review',
      trigger_event_source: GITHUB_TRACKER.id,
      webhook_config: {
        supersede_on_update: true,
        dedupe_path: 'data.id',
        webhook_secret: 'server-managed-secret',
      },
    });

    expect((element as any).triggerType).to.equal('tracker');
    expect((await submit(element)).webhook_config).to.deep.equal({
      supersede_on_update: true,
      dedupe_path: 'data.id',
    });
  });

  // protects=a console save resends the seven signature and mapping keys set
  // through the API; fails_when=a save erases them (the update replaces
  // webhook_config whole) or sends signing_secret; no_claim=the server-side
  // keep of an omitted signing_secret is covered by the backend tests.
  it('carries signature and mapping keys through a save without the secret', async () => {
    const signed = {
      signature_header: 'X-Hub-Signature-256',
      signature_algorithm: 'sha512',
      signature_scheme: 'body',
      replay_window_seconds: 600,
      delivery_id_path: 'event.id',
      inputs: { service: { path: 'data.project.slug', default: 'unknown' } },
      pass_payload: false,
    };
    const element = await mount({
      id: 'signed-flow',
      name: 'Signed alerts',
      prompt_template: 'Investigate',
      trigger_event_source: GITHUB_TRACKER.id,
      webhook_config: {
        ...signed,
        signing_secret: 'never-sent-back-by-the-server-anyway',
      },
    });

    expect((await submit(element)).webhook_config).to.deep.equal(signed);
  });

  it('preserves Azure review request settings when saving a flow', async () => {
    const element = await mount({
      id: 'reviewer-flow',
      name: 'Configured reviewer',
      prompt_template: 'Review',
      trigger_event_source: GITHUB_TRACKER.id,
      webhook_config: {
        azure_review_label: 'review-now',
        azure_review_comment_enabled: false,
      },
    });
    expect((await submit(element)).webhook_config).to.deep.equal({
      azure_review_label: 'review-now',
      azure_review_comment_enabled: false,
    });
  });

  it('keeps an explicitly disabled supersession setting while editing', async () => {
    const element = await mount({
      id: 'reviewer-flow',
      name: 'Configured reviewer',
      prompt_template: 'Review',
      trigger_event_source: GITHUB_TRACKER.id,
      source_preset_id: PR_REVIEWER.id,
      webhook_config: { supersede_on_update: false },
    });

    expect((await submit(element)).webhook_config).to.deep.equal({
      supersede_on_update: false,
    });
  });

  it('preserves explicitly enabled and disabled existing flows', async () => {
    for (const is_enabled of [true, false]) {
      const element = await mount({
        id: 'configured-flow',
        name: 'Configured reviewer',
        prompt_template: 'Review',
        is_enabled,
      });
      const payload = await submit(element);
      expect(payload.is_enabled).to.equal(is_enabled);
      element.remove();
    }
  });

  it('keeps issue_opened when Issue Triage is selected on a GitHub tracker', async () => {
    const element = await mount();
    await (element as any).applyPresetSelection('preset-001');
    await element.updateComplete;

    expect(element.flow.trigger_event_types).to.deep.equal(['issue_opened']);
    expect(element.flow.trigger_event_source).to.equal(GITHUB_TRACKER.id);
  });

  it('does not turn Observe / Eval into a PR tracker flow', async () => {
    const element = await mount();
    await (element as any).applyPresetSelection('preset-003');
    await element.updateComplete;

    expect(element.flow.trigger_event_types).to.deep.equal([]);
    expect(element.flow.trigger_event_source).to.equal(undefined);
    expect((element as any).triggerType).to.equal('webhook');
  });

  it('clears the prompt when Blank flow is chosen after a preset', async () => {
    const element = await mount();
    await (element as any).applyPresetSelection('preset-002');
    await element.updateComplete;
    expect(element.flow.prompt_template).to.equal('Review this pull request.');

    await (element as any).applyPresetSelection('blank');
    await element.updateComplete;

    expect(element.flow.prompt_template).to.be.undefined;
    expect((element as any).sourcePresetId).to.equal(null);
    expect((element as any).pickerSelectedId).to.equal('blank');
  });

  it('shows Replace your edits? after an edited prompt is switched', async () => {
    const element = await mount();
    await (element as any).applyPresetSelection('preset-002');
    await element.updateComplete;

    element.flow = {
      ...element.flow,
      prompt_template: 'A rewritten review prompt.',
    };
    await element.updateComplete;

    (element as any).handlePickerSelect(
      new CustomEvent('preset-select', { detail: { presetId: 'preset-001' } })
    );
    await element.updateComplete;

    const dialog = element.shadowRoot!.querySelector(
      'sl-dialog[label="Replace your edits?"]'
    );
    expect(dialog).to.exist;
    const dialogText = (element.shadowRoot!.textContent || '').replace(
      /\s+/g,
      ' '
    );
    expect(dialogText).to.include(
      'Switching presets replaces the prompt, tools and trigger you changed.'
    );
    expect(element.shadowRoot!.textContent).to.include('Keep editing');
    expect(element.shadowRoot!.textContent).to.include('Switch preset');
    const keepEditing = element.shadowRoot!.querySelector(
      'sl-button[autofocus]'
    );
    expect(keepEditing).to.exist;
    expect(keepEditing!.textContent).to.contain('Keep editing');
    expect((element as any).pickerSelectedId).to.equal('preset-002');
    expect(element.flow.prompt_template).to.equal('A rewritten review prompt.');
  });

  it('replaces the prompt when Switch preset is confirmed', async () => {
    const element = await mount();
    await (element as any).applyPresetSelection('preset-002');
    await element.updateComplete;

    element.flow = {
      ...element.flow,
      prompt_template: 'A rewritten review prompt.',
    };
    await element.updateComplete;

    (element as any).handlePickerSelect(
      new CustomEvent('preset-select', { detail: { presetId: 'preset-001' } })
    );
    await element.updateComplete;
    expect(element.flow.prompt_template).to.equal('A rewritten review prompt.');

    (element as any).confirmSwitchPreset();
    await waitUntil(
      () => (element as any).pickerSelectedId === 'preset-001',
      'Switch preset did not apply the Issue Triage selection'
    );
    await element.updateComplete;

    expect(element.flow.prompt_template).to.equal('Triage this issue.');
    expect((element as any).pickerSelectedId).to.equal('preset-001');
    expect((element as any).replaceEditsOpen).to.be.false;
  });

  it('collapses the picker when the already-selected row is chosen again', async () => {
    const element = await mount();
    await (element as any).applyPresetSelection('preset-002');
    await element.updateComplete;
    expect((element as any).pickerCollapsed).to.be.true;

    (element as any).handlePickerChangeRequest();
    await element.updateComplete;
    expect((element as any).pickerCollapsed).to.be.false;

    (element as any).handlePickerSelect(
      new CustomEvent('preset-select', { detail: { presetId: 'preset-002' } })
    );
    await element.updateComplete;

    expect((element as any).pickerCollapsed).to.be.true;
    expect((element as any).pickerSelectedId).to.equal('preset-002');
    expect(element.flow.prompt_template).to.equal('Review this pull request.');
  });

  it('collapses the picker when opened with ?preset_id=', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/flows/new?preset_id=preset-002'
    );
    const element = await mount();

    expect((element as any).pickerSelectedId).to.equal('preset-002');
    expect((element as any).pickerCollapsed).to.be.true;
    expect(picker(element).collapsed).to.be.true;
    expect(picker(element).selectedId).to.equal('preset-002');
  });

  it('warns on the next pick after typing into an unknown ?preset_id= draft', async () => {
    window.history.replaceState(
      {},
      '',
      '/console/flows/new?preset_id=missing-preset'
    );
    const element = await mount();
    expect((element as any).presetSnapshot).to.not.equal(null);

    element.flow = {
      ...element.flow,
      prompt_template: 'A typed prompt.',
    };
    await element.updateComplete;

    (element as any).handlePickerSelect(
      new CustomEvent('preset-select', { detail: { presetId: 'preset-002' } })
    );
    await element.updateComplete;

    expect(
      element.shadowRoot!.querySelector(
        'sl-dialog[label="Replace your edits?"]'
      )
    ).to.exist;
    expect(element.flow.prompt_template).to.equal('A typed prompt.');
  });
});
