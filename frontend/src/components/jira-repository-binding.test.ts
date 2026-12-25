import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon, { SinonSandbox } from 'sinon';
import './jira-repository-binding';
import type { JiraRepositoryBinding } from './jira-repository-binding';
import type { RepositoryBinding } from '../types';

const bitbucket = {
  id: 'bitbucket',
  name: 'Bitbucket',
  tracker_type: 'bitbucket',
  hosts_repositories: true,
  is_active: true,
};
const jira = { id: 'jira', name: 'Jira', tracker_type: 'jira' };
const repositories = [
  { id: 'r1', name: 'example/app' },
  { id: 'r2', name: 'example/web' },
];

describe('jira-repository-binding', () => {
  let sandbox: SinonSandbox;
  let trackers: object[];
  let stored: RepositoryBinding[];
  let failure: string | undefined;
  let writes: Array<{ url: string; body: any }>;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    trackers = [bitbucket, jira];
    stored = [];
    failure = undefined;
    writes = [];
    sandbox = sinon.createSandbox();
    sandbox.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = String(input);
      const project = () => ({
        id: 'app',
        name: 'APP',
        organization_id: 'org',
        settings: { labels: ['agent-ready'], repository_bindings: stored },
      });
      if (init?.method === 'PUT') {
        const body = JSON.parse(String(init.body));
        writes.push({ url, body });
        if (failure)
          return new Response(JSON.stringify({ detail: failure }), {
            status: 422,
          });
        stored = body.repository_bindings;
        return new Response(JSON.stringify(project()));
      }
      const data = url.includes('count_only')
        ? { matched: repositories.length }
        : url.includes('/flows/new/choices')
          ? { items: repositories }
          : url.includes('/trackers')
            ? trackers
            : project();
      return new Response(JSON.stringify(data));
    });
  });
  afterEach(() => {
    fixtureCleanup();
    sandbox.restore();
    localStorage.clear();
  });

  const find = <T extends HTMLElement>(
    element: JiraRepositoryBinding,
    selector: string
  ) => element.shadowRoot!.querySelector<T>(selector)!;

  async function mount(): Promise<JiraRepositoryBinding> {
    const element = await fixture<JiraRepositoryBinding>(
      html`<jira-repository-binding project-id="app"></jira-repository-binding>`
    );
    await waitUntil(() => find(element, '[data-current]'));
    return element;
  }
  async function choose(element: JiraRepositoryBinding, index: number) {
    find(element, '[data-edit]').click();
    await element.updateComplete;
    find(element, 'flow-choice-list').dispatchEvent(
      new CustomEvent('choice', { detail: repositories[index] })
    );
    await element.updateComplete;
    find(element, '[data-save]').click();
    await waitUntil(() => writes.length && !(element as any).saving);
    await element.updateComplete;
  }

  it('saves only the binding and shows the chosen repository', async () => {
    const element = await mount();
    expect(find(element, '[data-current]').textContent).to.contain(
      'No repository'
    );
    await choose(element, 0);
    expect(writes).to.have.length(1);
    expect(writes[0].url).to.match(/\/projects\/app\/repository-binding$/);
    expect(writes[0].body).to.deep.equal({
      repository_bindings: [
        {
          tracker_id: 'bitbucket',
          repository: 'example/app',
          base_branch: null,
        },
      ],
    });
    expect(find(element, '[data-current]').textContent).to.contain(
      'example/app · Bitbucket'
    );
    expect(find(element, '[role=status]')).to.exist;
  });

  it('keeps the other repositories of a project that has several', async () => {
    stored = [
      { tracker_id: 'bitbucket', repository: 'example/api', default: true },
      { tracker_id: 'bitbucket', repository: 'example/web', default: false },
    ];
    const element = await mount();
    await choose(element, 1);
    expect(stored.map((row) => [row.repository, row.default])).to.deep.equal([
      ['example/web', true],
      ['example/api', false],
    ]);
  });

  it('keeps the choice open when the server refuses it', async () => {
    failure = 'Repository example/app is not synced.';
    const element = await mount();
    await choose(element, 0);
    expect(find(element, '[role=alert]').textContent).to.contain(failure);
    expect(find(element, '[data-save]')).to.exist;
  });

  it('says what is missing without a code tracker', async () => {
    trackers = [jira];
    const element = await mount();
    expect(find(element, '[data-edit]')).to.not.exist;
    expect(element.shadowRoot!.textContent).to.contain(
      'Connect a code tracker first.'
    );
  });
});
