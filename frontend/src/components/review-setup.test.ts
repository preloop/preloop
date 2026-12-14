import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateUserProfileCache } from '../api';
import './review-setup';
import type { ReviewSetup } from './review-setup';

describe('Hosted review setup', () => {
  const preset = {
    id: 'preset',
    slug: 'pull-request-reviewer',
    name: 'Renamed',
    prompt_template: 'Review',
    agent_type: 'codex',
    allowed_mcp_tools: [{ name: 'update_pull_request' }],
    git_clone_config: { review_publication: { required: true } },
    webhook_config: { supersede_on_update: true },
  };
  const tracker = {
    id: 'tracker',
    tracker_type: 'github',
    is_active: true,
    is_valid: true,
    name: 'Example',
  };
  const model = {
    id: 'model',
    name: 'Model',
    provider_name: 'openai',
    executor_eligibility: { hosted: { eligible: true } },
  };
  let data: Record<string, unknown>;
  let requests: string[];
  let writes: Record<string, unknown>[];
  beforeEach(() => {
    localStorage.setItem('accessToken', 'synthetic');
    invalidateUserProfileCache();
    requests = [];
    writes = [];
    data = {
      'auth/users/me': {
        id: 'member',
        account_id: 'account',
        permissions: null,
      },
      'flows/presets/summary': [preset],
      'flows/presets/preset': preset,
      trackers: [tracker],
      organizations: {
        items: [{ id: 'org', tracker_id: 'tracker', name: 'Example' }],
      },
      projects: [{ id: 'repo', name: 'sample', organization_id: 'org' }],
      'ai-models': [model],
      'account/details': { hosted_minutes_remaining: 12 },
      'flows/summary': [],
      'flows/executions': [],
    };
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = String(input).split('/api/v1/').pop()!.split('?')[0];
      requests.push(path);
      if (path === 'flows' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body));
        writes.push(body);
        const flow = { id: 'review', ...body };
        data['flows/review'] = flow;
        data['flows/summary'] = [flow];
        data.flows = flow;
      }
      return new Response(JSON.stringify(data[path] ?? []), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });
  afterEach(() => {
    localStorage.removeItem('accessToken');
    sinon.restore();
    invalidateUserProfileCache();
    sessionStorage.removeItem('review-setup:account:member');
  });
  async function setup() {
    const el = await fixture<ReviewSetup>(html`<review-setup></review-setup>`);
    const root = el.shadowRoot!;
    await waitUntil(() => !root.textContent?.includes('Checking review setup'));
    return root;
  }
  function click(root: ShadowRoot, text: string) {
    const button = Array.from(
      root.querySelectorAll<HTMLElement>('sl-button')
    ).find((b) => b.textContent?.trim() === text)!;
    expect(button.hasAttribute('disabled')).to.equal(false);
    button.click();
  }
  async function enable(root: ShadowRoot): Promise<void> {
    const confirm = root.querySelector('sl-checkbox') as HTMLInputElement;
    expect(
      root.querySelector('[variant=primary]')!.hasAttribute('disabled')
    ).to.equal(true);
    confirm.checked = true;
    confirm.dispatchEvent(new Event('sl-change'));
    await (root.host as ReviewSetup).updateComplete;
    click(root, 'Enable reviews');
  }

  it('links an updates-only reviewer without claiming opened requests are covered', async () => {
    const flow = {
      id: 'updates',
      source_preset_id: 'preset',
      trigger_event_source: 'tracker',
      trigger_event_types: ['pull_request_updated'],
      is_enabled: true,
    };
    data['flows/summary'] = [flow];
    data['flows/updates'] = flow;
    const root = await setup();
    expect(root.textContent).to.include('pull_request_opened');
    expect(root.textContent).not.to.include('Reviewer configured');
    expect(root.querySelector('a[href="/console/flows/updates"]')).to.exist;
    expect(root.querySelector('sl-checkbox')).to.be.null;
    expect(writes).to.be.empty;
  });

  it('rechecks for a concurrent reviewer before enabling', async () => {
    const root = await setup();
    const flow = {
      id: 'review',
      source_preset_id: 'preset',
      trigger_event_source: 'tracker',
      trigger_event_types: ['pull_request_opened'],
      trigger_project_ids: ['repo'],
      is_enabled: true,
    };
    data['flows/summary'] = [flow];
    data['flows/review'] = flow;
    await enable(root);
    await waitUntil(() => root.textContent!.includes('Waiting for'));
    expect(writes).to.be.empty;
  });

  it('restores GitLab trigger selection without restoring consent', async () => {
    data.trackers = [{ ...tracker, tracker_type: 'gitlab' }];
    const root = await setup();
    const trigger = root.querySelectorAll('select')[2];
    trigger.value = 'updates';
    trigger.dispatchEvent(new Event('change'));
    const resumed = await setup();
    expect(resumed.querySelectorAll('select')[2].value).to.equal('updates');
    await enable(resumed);
    await waitUntil(() => writes.length === 1);
    expect(writes[0].trigger_event_types).to.deep.equal([
      'merge_request_opened',
      'merge_request_updated',
    ]);
  });
  it('creates a scoped server flow with zero agents and requires a publication receipt', async () => {
    const root = await setup();
    await enable(root);
    await waitUntil(() => root.textContent!.includes('Waiting for'));
    expect(writes).to.have.length(1);
    expect(writes[0]).to.deep.include({
      source_preset_id: 'preset',
      trigger_event_source: 'tracker',
      trigger_event_types: ['pull_request_opened'],
      trigger_project_ids: ['repo'],
      trigger_organization_id: 'org',
      runner_pool: 'server',
      ai_model_id: 'model',
      git_clone_config: preset.git_clone_config,
      is_enabled: true,
      allowed_mcp_tools: [
        { server_name: 'preloop-mcp', tool_name: 'update_pull_request' },
      ],
    });
    expect(requests.some((p) => p.includes('agents'))).to.be.false;
    expect(root.querySelector('a[href="/console/flows/review"]')).to.exist;
    data['flows/executions'] = [{ id: 'run' }];
    for (const [status, label] of [
      ['unverified', 'Delivery unverified'],
      ['not_published', 'Delivery failed'],
      ['published', 'Review delivered'],
    ]) {
      data['flows/executions/run'] = {
        id: 'run',
        trigger_event_details: { type: 'pull_request_opened' },
        status: 'SUCCEEDED',
        result: { review_publication: { status } },
      };
      click(root, 'Refresh');
      await waitUntil(() => root.textContent!.includes(label));
      expect(root.querySelector('a[href="/console/flows/executions/run"]')).to
        .exist;
    }
    expect(writes).to.have.length(1);
  });
  it('resumes a disabled reviewer covering the whole tracker without another create', async () => {
    const flow = {
      id: 'review',
      source_preset_id: 'preset',
      trigger_event_source: 'tracker',
      trigger_event_types: ['pull_request_opened'],
      is_enabled: false,
    };
    data['flows/summary'] = [flow];
    data['flows/review'] = flow;
    const root = await setup();
    expect(root.textContent).to.include('Disabled');
    expect(root.querySelector('sl-checkbox')).to.be.null;
  });
  for (const [path, value, message] of [
    ['auth/users/me', { permissions: ['view_flows'] }, 'create flows'],
    [
      'flows/presets/summary',
      [{ name: 'Pull Request Reviewer' }],
      'unavailable',
    ],
    ['trackers', [], 'Connect and validate'],
    ['account/details', { hosted_minutes_remaining: 0 }, 'exhausted'],
    [
      'ai-models',
      [
        {
          ...model,
          executor_eligibility: {
            hosted: { eligible: false, message: 'Access denied' },
          },
        },
      ],
      'Access denied',
    ],
  ] as const) {
    it('blocks setup when missing ' + path, async () => {
      data[path] = value;
      const root = await setup();
      expect(root.textContent).to.include(message);
      expect(root.querySelector('sl-checkbox')).to.be.null;
      expect(writes).to.be.empty;
    });
  }
});
