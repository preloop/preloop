import { expect, fixture, html, oneEvent } from '@open-wc/testing';
import './flow-edit-review';
import type { FlowEditReviewStep } from './flow-edit-review';
import type { FlowEditReview } from '../flow-edit-api';
import { describeSettingChange, fieldLabel, valueText } from '../flow-edit-api';

function preview(outcome: string, key: string, detail: string) {
  return {
    outcome,
    scope: 'proposed',
    controlling: { key, label: key, outcome: 'block', detail },
    stages: [{ key, label: key, outcome: 'block', detail }],
    assignments: [],
    credential: { upstream: { mode: 'none', auth_type: 'none' } },
    approval_route: null,
    unknowns: [],
    signin: [],
    if_signed_in: null,
    rule: null,
  };
}

const review: FlowEditReview = {
  revision: 7,
  changes: [
    {
      field: 'prompt_template',
      before: 'review',
      after: 'review carefully',
      kind: 'changed',
    },
    {
      field: 'agent_config.execution_path',
      before: 'ephemeral',
      after: null,
      kind: 'removed',
    },
    {
      field: 'webhook_config.webhook_secret',
      before: '(hidden)',
      after: '(hidden)',
      kind: 'changed',
    },
  ],
  repositories: [
    { id: 'p1', name: 'example/docs', change: 'added' },
    { id: 'p2', name: 'example/api', change: 'kept' },
  ],
  repository_total: 2,
  access_changed: true,
  samples: [
    {
      tool_id: 'builtin/add_comment',
      tool_name: 'add_comment',
      server_name: 'Preloop',
      reason: 'outside',
      read_only: false,
      preview: preview('blocked', 'flow_tools', "Not in this flow's tools"),
    },
    {
      tool_id: 'builtin/get_pull_request',
      tool_name: 'get_pull_request',
      server_name: 'Preloop',
      reason: 'read',
      read_only: true,
      preview: preview(
        'indeterminate',
        'introspection',
        'Checked when it runs'
      ),
    },
  ] as any,
  unknowns: [],
};

describe('flow-edit-review', () => {
  it('keeps the full dispatch comparison when the policy also changes', () => {
    const change = {
      field: 'agent_config.dispatch',
      before: { enabled: false, policy: { risk: ['low'] } },
      after: { enabled: true, policy: { risk: ['low', 'medium'] } },
      kind: 'changed' as const,
    };
    expect(describeSettingChange(change)).deep.equal(change);
  });

  it('lists each changed setting, removed keys and hidden secrets', async () => {
    const el = await fixture<FlowEditReviewStep>(
      html`<flow-edit-review .review=${review}></flow-edit-review>`
    );
    const rows = [
      ...el.shadowRoot!.querySelectorAll('[data-testid="edit-changes"] li'),
    ];
    expect(rows.map((r) => r.getAttribute('data-field'))).to.deep.equal([
      'prompt_template',
      'agent_config.execution_path',
      'webhook_config.webhook_secret',
    ]);
    expect(rows[0]!.textContent).to.contain('Prompt');
    expect(rows[0]!.textContent).to.contain('review carefully');
    expect(rows[1]!.textContent).to.contain('Removed by this save');
    expect(el.shadowRoot!.textContent).to.contain('(hidden)');
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="edit-future-runs"]')!
        .textContent!.replace(/\s+/g, ' ')
    ).to.contain(
      'Future runs use this prompt and model. Existing runs keep their original inputs.'
    );
    expect(el.shadowRoot!.textContent).to.contain('Compared with revision 7.');
  });

  it('names affected repositories', async () => {
    const el = await fixture<FlowEditReviewStep>(
      html`<flow-edit-review .review=${review}></flow-edit-review>`
    );
    const section = el.shadowRoot!.querySelector(
      '[data-testid="edit-repositories"]'
    )!;
    expect(section.textContent).to.contain('example/docs');
    expect(section.textContent).to.contain('Added');
  });

  it('shows the draft samples with Refused and Cannot tell yet', async () => {
    const el = await fixture<FlowEditReviewStep>(
      html`<flow-edit-review
        .review=${review}
        flowName="Reviewer"
      ></flow-edit-review>`
    );
    const allows = el.shadowRoot!.querySelector('what-this-allows') as any;
    expect(allows).to.exist;
    await allows.updateComplete;
    const text = allows.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Refused');
    expect(text).to.contain('Cannot tell yet');
  });

  it('does not show What this allows when tools do not change', async () => {
    const el = await fixture<FlowEditReviewStep>(
      html`<flow-edit-review
        .review=${{ ...review, access_changed: false, samples: [] }}
      ></flow-edit-review>`
    );
    expect(el.shadowRoot!.querySelector('what-this-allows')).to.equal(null);
  });

  it('asks to compare again on a stale revision', async () => {
    const el = await fixture<FlowEditReviewStep>(
      html`<flow-edit-review .review=${review} stale></flow-edit-review>`
    );
    const notice = el.shadowRoot!.querySelector('[data-testid="edit-stale"]')!;
    expect(notice.textContent).to.contain('Flow changed. Compare again.');
    const button = notice.querySelector('sl-button') as HTMLElement;
    setTimeout(() => button.click());
    await oneEvent(el, 'flow-compare-again');
  });

  it('paints placeholders while the first review loads', async () => {
    const el = await fixture<FlowEditReviewStep>(
      html`<flow-edit-review busy></flow-edit-review>`
    );
    expect(el.shadowRoot!.querySelector('[data-testid="edit-review-loading"]'))
      .to.exist;
  });

  it('marks only changed description words and labels a real checkout change', async () => {
    const el = await fixture<FlowEditReviewStep>(
      html`<flow-edit-review
        .review=${{
          ...review,
          changes: [
            {
              field: 'description',
              before: 'Review all changes before release.',
              after: 'Review selected changes before release.',
              kind: 'changed',
            },
            {
              field: 'git_clone_config.ci_project_selection',
              before: true,
              after: false,
              kind: 'changed',
            },
          ],
        }}
      ></flow-edit-review>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('del')?.textContent).to.equal('all');
    expect(root.querySelector('ins')?.textContent).to.equal('selected');
    expect(root.textContent).to.include('CI project selection');
    expect(root.textContent).to.include('Off');
    expect(root.textContent).not.to.include('ci_project_selection');
  });

  it('labels fields and values in plain words', () => {
    expect(fieldLabel('ai_model_id')).to.equal('Model');
    expect(fieldLabel('agent_config.max_turns')).to.equal(
      'Agent settings › Max turns'
    );
    expect(valueText(null)).to.equal('None');
    expect(valueText([{ name: 'a' }, { tool_name: 'b' }])).to.equal('a, b');
    expect(valueText(true)).to.equal('Yes');
  });
});
