import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  oneEvent,
} from '@open-wc/testing';
import sinon, { SinonSandbox } from 'sinon';
import './preloop-flow-form.ts';
import type { PreloopFlowForm } from './preloop-flow-form';
import {
  gitLabProjectIds,
  parseGitLabProjectIds,
} from '../utils/gitlab-project-filter';

/**
 * Tests for the restored Event filters (optional) section in the
 * Create/Edit Flow form component (preloop-flow-form.ts).
 *
 * The source-substring block below is a coarse guard that every filter control
 * is still wired to its trigger_config key. The behaviour block that follows it
 * is what actually verifies the gating, the value bindings and the submitted
 * payload.
 */

let source: string;

before(async () => {
  const res = await fetch(
    new URL('./preloop-flow-form.ts', import.meta.url).href
  );
  expect(res.ok).to.be.true;
  source = await res.text();
});

describe('PreloopFlowForm event filters section', () => {
  it('declares filtersExpanded state property', () => {
    expect(source).to.include('filtersExpanded');
  });

  it('contains renderEventFilters method', () => {
    expect(source).to.include('renderEventFilters()');
  });

  it('renders Add filters button when collapsed', () => {
    expect(source).to.include('Add filters');
  });

  it('renders Hide filters button when expanded', () => {
    expect(source).to.include('Hide filters');
  });

  it('renders Event filters (optional) heading', () => {
    expect(source).to.include('Event filters (optional)');
  });

  it('renders the Created by filter input', () => {
    expect(source).to.include('Created by (username)');
    expect(source).to.include('trigger_config.author');
  });

  it('renders assignee filter input', () => {
    expect(source).to.include('Assigned to (username)');
    expect(source).to.include('trigger_config.assignee');
  });

  it('renders reviewer filter gated on MR/PR events', () => {
    expect(source).to.include('trigger_config.reviewer');
    expect(source).to.include('Reviewer (username)');
    expect(source).to.include('Requested reviewer (username)');
  });

  it('renders labels filter as comma-separated input', () => {
    expect(source).to.include('Labels (comma-separated)');
    expect(source).to.include('trigger_config.labels');
  });

  it('renders milestone filter for non-Jira trackers', () => {
    expect(source).to.include('trigger_config.milestone');
  });

  it('renders priority select for Jira trackers', () => {
    expect(source).to.include('trigger_config.priority');
    expect(source).to.include('Any priority');
  });

  it('renders issue type filter for Jira trackers', () => {
    expect(source).to.include('trigger_config.issue_type');
  });

  it('renders the moved-to-status filter for Jira trackers', () => {
    expect(source).to.include('trigger_config.status_to');
    expect(source).to.include('Moved to status');
  });

  it('renders merged and draft checkbox filters for PR/MR events', () => {
    expect(source).to.include('trigger_config.merged');
    expect(source).to.include('trigger_config.draft');
    expect(source).to.include('Only when marked as ready (not draft)');
  });

  it('renders GitLab-specific detailed_merge_status and state filters', () => {
    expect(source).to.include('trigger_config.detailed_merge_status');
    expect(source).to.include('Only when approved');
    expect(source).to.include('Merge status');
  });

  it('renders GitHub-specific state and mergeable_state filters', () => {
    expect(source).to.include('Pull request state');
    expect(source).to.include('trigger_config.mergeable_state');
    expect(source).to.include('Mergeable state');
  });

  it('renders Bitbucket-specific state filter with its own vocabulary', () => {
    expect(source).to.include('Filter by Bitbucket pull request state');
    expect(source).to.include('Declined');
    expect(source).to.include('Superseded');
    expect(source).to.include('changeRequestNoun(tracker.tracker_type)');
  });

  it('renders filter semantics help alert', () => {
    expect(source).to.include('How filters work:');
    expect(source).to.include('ALL conditions must');
  });

  it('includes trigger_config in the submit payload via conditional spread', () => {
    // The bundler may compile `!== undefined` to `!== void 0`
    const hasTriggerConfigGuard =
      source.includes('trigger_config !== undefined') ||
      source.includes('trigger_config !== void 0');
    expect(hasTriggerConfigGuard).to.be.true;
    expect(source).to.include('trigger_config: this.draftFlow.trigger_config');
  });

  it('calls renderEventFilters gated on trigger_event_source', () => {
    expect(source).to.include(
      'this.flow.trigger_event_source ? this.renderEventFilters()'
    );
  });
});

const GITHUB_TRACKER = {
  id: 'tracker-github',
  name: 'GitHub',
  tracker_type: 'github',
};
const GITLAB_TRACKER = {
  id: 'tracker-gitlab',
  name: 'GitLab',
  tracker_type: 'gitlab',
};
const BITBUCKET_TRACKER = {
  id: 'tracker-bitbucket',
  name: 'Bitbucket',
  tracker_type: 'bitbucket',
};
const JIRA_TRACKER = {
  id: 'tracker-jira',
  name: 'Jira',
  tracker_type: 'jira',
};
const ORGANIZATION = {
  id: 'org-1',
  name: 'Acme',
  identifier: 'acme',
  tracker_id: GITHUB_TRACKER.id,
};
const PROJECT = {
  id: 'project-1',
  name: 'api',
  identifier: 'api',
  organization_id: ORGANIZATION.id,
};

/** A saved tracker flow that already carries event filters. */
function trackerFlow(trigger_config?: Record<string, unknown>) {
  return {
    id: 'flow-1',
    name: 'PR Reviewer',
    prompt_template: 'review',
    agent_type: 'codex',
    trigger_event_source: GITHUB_TRACKER.id,
    trigger_event_types: ['pull_request_opened'],
    trigger_organization_id: ORGANIZATION.id,
    ...(trigger_config ? { trigger_config } : {}),
  };
}

describe('PreloopFlowForm event filters behaviour', () => {
  let sandbox: SinonSandbox;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    sandbox = sinon.createSandbox();
    sandbox.stub(window, 'fetch').callsFake(async (url: any) => {
      const target = String(url);
      if (target.includes('/api/v1/trackers')) {
        return new Response(
          JSON.stringify([
            GITHUB_TRACKER,
            GITLAB_TRACKER,
            BITBUCKET_TRACKER,
            JIRA_TRACKER,
          ])
        );
      }
      if (target.includes('/api/v1/organizations')) {
        return new Response(JSON.stringify({ items: [ORGANIZATION] }));
      }
      if (target.includes('/api/v1/projects')) {
        return new Response(JSON.stringify([PROJECT]));
      }
      if (target.includes('/api/v1/agents')) {
        return new Response(JSON.stringify({ items: [] }));
      }
      return new Response(JSON.stringify([]));
    });
  });

  afterEach(() => {
    fixtureCleanup();
    sandbox.restore();
    localStorage.clear();
  });

  const mount = async (flow: Record<string, unknown>, reviewed = false) => {
    const element = await fixture<PreloopFlowForm>(
      html`<preloop-flow-form
        .flow=${flow}
        .reviewChanges=${reviewed}
      ></preloop-flow-form>`
    );
    // connectedCallback loads trackers/orgs/projects before the form renders.
    while ((element as any)._loadingReferenceData) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    await element.updateComplete;
    return element;
  };

  /** Submit the form and return the payload carried by flow-submit. */
  const submit = async (element: PreloopFlowForm) => {
    const submitted = oneEvent(element, 'flow-submit');
    void (element as any).handleFormSubmit(new Event('submit'));
    const event = await submitted;
    return event.detail.flow;
  };

  const filterInput = (element: PreloopFlowForm, label: string) =>
    element.shadowRoot!.querySelector(`sl-input[label="${label}"]`) as any;

  const gitlabFlow = (config?: Record<string, unknown>) => ({
    ...trackerFlow(config),
    trigger_event_source: GITLAB_TRACKER.id,
    trigger_event_types: ['issue_opened'],
    trigger_project_ids: ['00000000-0000-4000-8000-000000000001'],
  });
  const ids = (form: PreloopFlowForm) =>
    form.shadowRoot!.querySelector<HTMLTextAreaElement>(
      '[data-field=gitlab_project_id]'
    );
  function typeIds(form: PreloopFlowForm, value: string): void {
    const field = ids(form)!;
    field.value = value;
    field.dispatchEvent(new CustomEvent('sl-input'));
  }

  it('only offers the field for a verified GitLab source in either editor', async () => {
    for (const tracker of [GITHUB_TRACKER, JIRA_TRACKER, BITBUCKET_TRACKER]) {
      for (const reviewed of [false, true]) {
        const form = await mount(
          { ...trackerFlow(), trigger_event_source: tracker.id },
          reviewed
        );
        expect(ids(form)).null;
      }
    }
    const classic = await mount(gitlabFlow({ gitlab_project_id: 123 }));
    expect(ids(classic)?.value).equal('123');
    expect((await submit(classic)).trigger_config).deep.equal({
      gitlab_project_id: 123,
    });
    const editor = await mount(gitlabFlow(), true);
    expect(ids(editor)?.value).equal('');
    expect(await submit(editor)).not.to.have.property('trigger_config');
    typeIds(editor, '42');
    expect(await submit(editor)).deep.equal({
      trigger_config: { gitlab_project_id: 42 },
    });
  });

  it('keeps legacy order and siblings until Classic explicitly replaces or clears both copies', async () => {
    const config = {
      filter_conditions: { gitlab_project_id: [8, 9], labels: 'ready' },
      gitlab_project_id: 7,
      draft: false,
    };
    const form = await mount(gitlabFlow(config));
    expect(ids(form)?.value).equal('7');
    expect(ids(form)?.textContent).contains('Conflicting filters');
    form.flow.description = 'Updated';
    const saved = await submit(form);
    expect(JSON.stringify(saved.trigger_config)).equal(JSON.stringify(config));
    expect(saved.trigger_project_ids).deep.equal(
      gitlabFlow().trigger_project_ids
    );
    typeIds(form, '10');
    const siblings = { filter_conditions: { labels: 'ready' }, draft: false };
    expect((await submit(form)).trigger_config).deep.equal({
      ...siblings,
      gitlab_project_id: 10,
    });
    typeIds(form, '');
    expect((await submit(form)).trigger_config).deep.equal(siblings);
  });

  it('keeps the Classic connection and incomplete list through a connection return', async () => {
    const flow = gitlabFlow({ gitlab_project_id: [123], draft: false });
    const form = await mount(structuredClone(flow));
    typeIds(form, '456,');
    form.dispatchEvent(new CustomEvent('github-oauth-starting'));
    form.remove();
    const restored = await mount(flow);
    expect(restored.flow.trigger_event_source).equal(GITLAB_TRACKER.id);
    expect(ids(restored)?.value).equal('456,');
    expect(ids(restored)?.getAttribute('aria-invalid')).equal('true');
    typeIds(restored, '456');
    expect((await submit(restored)).trigger_config).deep.equal({
      gitlab_project_id: 456,
      draft: false,
    });
  });

  it('does not save a pending Classic clear after losing tracker access', async () => {
    const flow = gitlabFlow({ gitlab_project_id: 123 });
    const form = await mount(structuredClone(flow));
    typeIds(form, '');
    form.dispatchEvent(new CustomEvent('github-oauth-starting'));
    form.remove();
    const restored = await mount(flow);
    expect(restored.flow.trigger_event_source).equal(GITLAB_TRACKER.id);
    (restored as any).trackers = [];
    await restored.updateComplete;
    expect(ids(restored)).null;
    expect(restored.shadowRoot!.textContent).contains('Pending removal');
    const sent = sinon.spy();
    restored.addEventListener('flow-submit', sent);
    await (restored as any).handleFormSubmit(new Event('submit'));
    expect(sent.called).false;
  });

  it('warns before replacing a Classic preset and resets the project draft only on confirmation', async () => {
    const form = await mount({ name: 'Issue triage' });
    await (form as any).selectPreset(gitlabFlow({ gitlab_project_id: [42] }));
    expect(form.flow.trigger_event_source).undefined;
    await (form as any).handleTrackerChange({
      target: { value: GITLAB_TRACKER.id },
    });
    await form.updateComplete;
    expect(ids(form)?.value).equal('42');
    expect((await submit(form)).trigger_config.gitlab_project_id).deep.equal([
      42,
    ]);
    typeIds(form, '123');
    const chooseBlank = (): void => {
      form
        .shadowRoot!.querySelector('preloop-flow-preset-picker')!
        .dispatchEvent(
          new CustomEvent('preset-select', { detail: { presetId: 'blank' } })
        );
    };
    chooseBlank();
    await form.updateComplete;
    const dialog = 'sl-dialog[label="Replace your edits?"]';
    expect(form.shadowRoot!.querySelector(dialog)?.textContent).contains(
      'GitLab project ID filter'
    );
    form
      .shadowRoot!.querySelector<HTMLElement>(dialog + ' sl-button[autofocus]')!
      .click();
    await form.updateComplete;
    expect(ids(form)?.value).equal('123');
    chooseBlank();
    await form.updateComplete;
    form
      .shadowRoot!.querySelector<HTMLElement>(
        dialog + ' sl-button[variant=primary]'
      )!
      .click();
    await form.updateComplete;
    expect(ids(form)).null;
    (form as any).handleTriggerTypeChange('tracker');
    await (form as any).handleTrackerChange({
      target: { value: GITLAB_TRACKER.id },
    });
    await form.updateComplete;
    expect(ids(form)?.value).equal('');
  });

  it('rejects partial, unsafe and non-decimal input without submitting the last valid value', async () => {
    const form = await mount(gitlabFlow({ gitlab_project_id: 123 }), true);
    const sent = sinon.spy();
    form.addEventListener('flow-submit', sent);
    for (const value of [
      '0',
      '-1',
      '+1',
      '1.0',
      '1.2',
      '1e3',
      '0x10',
      'true',
      ' ',
      '1 2',
      '1\n2',
      ',1',
      '1,',
      '1,,2',
      '1, ,2',
      '1,2.1',
      '1,9007199254740992',
      '9007199254740993',
      '123x',
      '00000000-0000-4000-8000-000000000001',
    ]) {
      typeIds(form, value);
      await (form as any).handleFormSubmit(new Event('submit'));
      expect(sent.called, value).false;
      expect(ids(form)?.value).equal(value);
      expect(ids(form)?.querySelector('[role=alert]')?.textContent).contains(
        'positive'
      );
      expect(form.shadowRoot!.activeElement).equal(ids(form));
    }
    typeIds(form, ' 1, 9007199254740991 ');
    expect((await submit(form)).trigger_config).deep.equal({
      gitlab_project_id: [1, Number.MAX_SAFE_INTEGER],
    });
  });

  it('does not turn corrupt saved JSON into a valid filter or an empty field', async () => {
    for (const value of [
      true,
      false,
      0,
      -1,
      2.5,
      '123',
      null,
      [],
      {},
      [123, '456'],
      [123, null],
      [[123]],
      [true],
      Number.MAX_SAFE_INTEGER + 1,
    ]) {
      expect(gitLabProjectIds({ gitlab_project_id: value })).null;
    }
    expect(parseGitLabProjectIds('')).undefined;
    const form = await mount(
      gitlabFlow({ gitlab_project_id: [123, '456'] }),
      true
    );
    const sent = sinon.spy();
    form.addEventListener('flow-submit', sent);
    await (form as any).handleFormSubmit(new Event('submit'));
    expect(sent.called).false;
    expect(ids(form)?.querySelector('[role=alert]')).to.exist;
    typeIds(form, '456');
    expect((await submit(form)).trigger_config).deep.equal({
      gitlab_project_id: 456,
    });
  });

  it('retains the scalar or list shape when editing another filter', async () => {
    for (const value of [42, [42], [42, 73]]) {
      const form = await mount(
        gitlabFlow({ gitlab_project_id: value, labels: ['ready'] }),
        true
      );
      const field = filterInput(form, 'Labels (comma-separated)');
      field.value = 'updated';
      field.dispatchEvent(new CustomEvent('sl-input'));
      expect(await submit(form)).deep.equal({
        trigger_config: { gitlab_project_id: value, labels: ['updated'] },
      });
    }
  });

  it('clears only the ID restriction, including the last or shadowed key', async () => {
    const form = await mount(
      gitlabFlow({
        gitlab_project_id: 7,
        filter_conditions: {
          gitlab_project_id: [8, 9],
          draft: false,
          future: { active: true },
        },
      }),
      true
    );
    expect(ids(form)?.value).equal('8, 9');
    expect(ids(form)?.textContent).contains('Conflicting filters');
    expect(ids(form)?.textContent).contains('top level 7');
    expect(ids(form)?.textContent).contains('nested 8, 9');
    expect(await submit(form)).deep.equal({});
    typeIds(form, '');
    expect(await submit(form)).deep.equal({
      trigger_config: {
        filter_conditions: { draft: false, future: { active: true } },
      },
    });
    const last = await mount(gitlabFlow({ gitlab_project_id: 42 }), true);
    typeIds(last, '');
    expect(await submit(last)).deep.equal({ trigger_config: null });
  });

  it('uses the matcher order and preserves scalar labels and unknown conditions', async () => {
    const form = await mount(
      gitlabFlow({
        filter_conditions: {
          gitlab_project_id: [8, 9],
          labels: 'ready',
          future: ['one'],
        },
        gitlab_project_id: 7,
      }),
      true
    );
    expect(ids(form)?.value).equal('7');
    expect(filterInput(form, 'Labels (comma-separated)').value).equal('ready');
    const author = filterInput(form, 'Created by (username)');
    author.value = 'automation';
    author.dispatchEvent(new CustomEvent('sl-input'));
    const untouched = (await submit(form)).trigger_config;
    expect(untouched).deep.equal({
      filter_conditions: {
        gitlab_project_id: [8, 9],
        labels: 'ready',
        future: ['one'],
      },
      gitlab_project_id: 7,
      author: 'automation',
    });
    expect(gitLabProjectIds(untouched)).equal('7');
    typeIds(form, '8');
    expect(await submit(form)).deep.equal({
      trigger_config: {
        filter_conditions: { labels: 'ready', future: ['one'] },
        author: 'automation',
        gitlab_project_id: 8,
      },
    });
  });

  for (const reviewed of [true, false]) {
    it(`warns on a source reset and keeps scope on reselection (reviewed: ${reviewed})`, async () => {
      const form = await mount(
        gitlabFlow({ gitlab_project_id: [123], labels: ['review'] }),
        reviewed
      );
      (form as any).handleTriggerTypeChange('tracker');
      await (form as any).handleTrackerChange({
        target: { value: GITLAB_TRACKER.id },
      });
      const unchanged = await submit(form);
      if (reviewed) expect(unchanged).deep.equal({});
      else {
        expect(unchanged.trigger_config.gitlab_project_id).deep.equal([123]);
        expect(unchanged.trigger_project_ids).deep.equal(
          gitlabFlow().trigger_project_ids
        );
      }
      typeIds(form, '123,');
      await (form as any).handleTrackerChange({
        target: { value: GITHUB_TRACKER.id },
      });
      await form.updateComplete;
      expect(ids(form)).null;
      expect(form.shadowRoot!.textContent).contains(
        'cleared the previous event filters'
      );
      form.flow.trigger_event_types = ['issue_opened'];
      const changes = await submit(form);
      expect(changes).include({
        trigger_event_source: GITHUB_TRACKER.id,
        trigger_config: null,
        trigger_project_ids: reviewed ? null : undefined,
        trigger_organization_id: reviewed ? null : undefined,
      });
      await (form as any).handleTrackerChange({
        target: { value: GITLAB_TRACKER.id },
      });
      await form.updateComplete;
      expect(ids(form)?.value).equal('');
      typeIds(form, '222');
      (form as any).handleTriggerTypeChange('webhook');
      await form.updateComplete;
      expect(ids(form)).null;
      expect(await submit(form)).include({
        trigger_event_source: 'webhook',
        trigger_config: null,
      });
    });
  }

  it('keeps an unavailable tracker filter read-only on an unrelated edit', async () => {
    const form = await mount(
      {
        ...gitlabFlow({ gitlab_project_id: [42] }),
        trigger_event_source: 'missing',
      },
      true
    );
    expect(ids(form)).null;
    expect(
      form.shadowRoot!.querySelector('[role=status].gitlab-projects')
        ?.textContent
    ).contains('42');
    form.flow.description = 'Updated';
    const submitted = oneEvent(form, 'flow-submit');
    form.shadowRoot!.querySelector('form')!.requestSubmit();
    expect((await submitted).detail.flow).deep.equal({
      description: 'Updated',
    });
  });

  it('keeps a saved event the tracker list does not offer, and warns', async () => {
    // A GitHub flow saved with GitLab's merge_request_opened: the event list
    // has no option for it, so it used to vanish from the select and be
    // dropped on the next save.
    const element = await mount({
      ...trackerFlow(),
      trigger_event_types: ['pull_request_opened', 'merge_request_opened'],
    });
    const select = element.shadowRoot!.querySelector(
      'sl-select[data-field="events"]'
    ) as any;
    const values = Array.from(select.querySelectorAll('sl-option')).map(
      (o: any) => o.value
    );
    expect(values).to.include('merge_request_opened');
    expect(select.helpText).to.contain('merge_request_opened');
    expect(select.helpText).to.match(/GitHub does not send/);
    const payload = await submit(element);
    expect(payload.trigger_event_types).to.deep.equal([
      'pull_request_opened',
      'merge_request_opened',
    ]);
  });

  it('renders saved filters and submits them unchanged', async () => {
    const element = await mount(
      trackerFlow({ author: 'octocat', labels: ['bug'] })
    );

    expect(filterInput(element, 'Created by (username)').value).to.equal(
      'octocat'
    );
    expect(filterInput(element, 'Labels (comma-separated)').value).to.equal(
      'bug'
    );

    const payload = await submit(element);
    expect(payload.trigger_config).to.deep.equal({
      author: 'octocat',
      labels: ['bug'],
    });
  });

  it('records typed filters on the flow', async () => {
    const element = await mount(trackerFlow());
    (element as any).filtersExpanded = true;
    await element.updateComplete;

    const author = filterInput(element, 'Created by (username)');
    author.value = 'alice';
    author.dispatchEvent(new CustomEvent('sl-input'));

    const labels = filterInput(element, 'Labels (comma-separated)');
    labels.value = ' bug, critical ';
    labels.dispatchEvent(new CustomEvent('sl-input'));

    const payload = await submit(element);
    expect(payload.trigger_config).to.deep.equal({
      author: 'alice',
      labels: ['bug', 'critical'],
    });
  });

  it('round-trips the all-of labels filter', async () => {
    const element = await mount(
      trackerFlow({ labels: ['agent-ready'], labels_all: ['complexity:low'] })
    );
    (element as any).filtersExpanded = true;
    await element.updateComplete;

    const all = filterInput(
      element,
      'Issue must also carry all of these labels'
    );
    expect(all.value).to.equal('complexity:low');
    all.value = ' complexity:medium, risk:low ';
    all.dispatchEvent(new CustomEvent('sl-input'));

    let payload = await submit(element);
    expect(payload.trigger_config).to.deep.equal({
      labels: ['agent-ready'],
      labels_all: ['complexity:medium', 'risk:low'],
    });

    all.value = '';
    all.dispatchEvent(new CustomEvent('sl-input'));
    payload = await submit(element);
    expect(payload.trigger_config).to.deep.equal({ labels: ['agent-ready'] });
  });

  it('shows a nested filter_conditions.labels filter and saves it flat (#2601)', async () => {
    const element = await mount(
      trackerFlow({ filter_conditions: { labels: ['agent-ready'] } })
    );
    (element as any).filtersExpanded = true;
    await element.updateComplete;

    expect(filterInput(element, 'Labels (comma-separated)').value).to.equal(
      'agent-ready'
    );
    const payload = await submit(element);
    expect(payload.trigger_config).to.deep.equal({ labels: ['agent-ready'] });
  });

  it('does not create trigger_config while rendering a flow without filters', async () => {
    const element = await mount(trackerFlow());

    expect(element.flow.trigger_config).to.equal(undefined);
    const payload = await submit(element);
    expect(payload).to.not.have.property('trigger_config');
  });

  it('clears filters when the trigger type moves away from a tracker', async () => {
    const element = await mount(trackerFlow({ author: 'octocat' }));

    (element as any).handleTriggerTypeChange('webhook');
    await element.updateComplete;

    // Explicit null so the backend clears the filters saved on the flow.
    expect(element.flow.trigger_config).to.equal(null);
    const payload = await submit(element);
    expect(payload.trigger_event_source).to.equal('webhook');
    expect(payload.trigger_config).to.equal(null);
  });

  it('clears filters when a different tracker is selected', async () => {
    const element = await mount(
      trackerFlow({ state: 'open', mergeable_state: 'clean' })
    );

    await (element as any).handleTrackerChange({
      target: { value: GITLAB_TRACKER.id },
    });
    await element.updateComplete;

    expect(element.flow.trigger_config).to.equal(null);
    // A tracker change clears the events, and a tracker trigger needs one.
    element.flow.trigger_event_types = ['merge_request_opened'];
    const payload = await submit(element);
    expect(payload.trigger_event_source).to.equal(GITLAB_TRACKER.id);
    expect(payload.trigger_config).to.equal(null);
  });

  it('shows Bitbucket vocabulary and pull request states for a Bitbucket tracker', async () => {
    const element = await mount({
      ...trackerFlow({ state: 'declined' }),
      trigger_event_source: BITBUCKET_TRACKER.id,
      trigger_organization_id: undefined,
    });
    (element as any).filtersExpanded = true;
    await element.updateComplete;

    const reviewer = filterInput(element, 'Reviewer (username)');
    expect(reviewer).to.not.equal(null);
    expect(reviewer.getAttribute('help-text')).to.include('request changes');
    expect(filterInput(element, 'Requested reviewer (username)')).to.equal(
      null
    );

    const state = element.shadowRoot!.querySelector(
      'sl-select[label="Pull request state"]'
    ) as any;
    expect(state).to.not.equal(null);
    expect(state.value).to.equal('declined');
    const options = Array.from(state.querySelectorAll('sl-option')).map(
      (option: any) => option.value
    );
    expect(options).to.deep.equal([
      '',
      'open',
      'merged',
      'declined',
      'superseded',
    ]);
    expect(
      element.shadowRoot!.querySelector('sl-select[label="Mergeable state"]')
    ).to.equal(null);
    expect(element.shadowRoot!.textContent!.replace(/\s+/g, ' ')).to.include(
      'Only when the pull request is merged'
    );

    const payload = await submit(element);
    expect(payload.trigger_config).to.deep.equal({ state: 'declined' });
  });

  it('keeps filters when the same tracker is re-selected', async () => {
    const element = await mount(trackerFlow({ author: 'octocat' }));

    await (element as any).handleTrackerChange({
      target: { value: GITHUB_TRACKER.id },
    });
    await element.updateComplete;

    expect(element.flow.trigger_config).to.deep.equal({ author: 'octocat' });
  });

  it('records the Jira moved-to-status filter as status_to', async () => {
    const element = await mount({
      ...trackerFlow(),
      trigger_event_source: JIRA_TRACKER.id,
      trigger_event_types: ['issue_status_changed'],
    });
    (element as any).filtersExpanded = true;
    await element.updateComplete;

    const status = filterInput(element, 'Moved to status');
    expect(status).to.exist;
    status.value = ' Ready for Dev ';
    status.dispatchEvent(new CustomEvent('sl-input'));

    const payload = await submit(element);
    expect(payload.trigger_config).to.deep.equal({
      status_to: 'Ready for Dev',
    });
  });

  it('does not offer the moved-to-status filter for code hosts', async () => {
    const element = await mount(trackerFlow());
    (element as any).filtersExpanded = true;
    await element.updateComplete;

    expect(filterInput(element, 'Moved to status')).to.equal(null);
  });
});
