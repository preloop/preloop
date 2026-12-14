import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './issues-dependencies-view';
import type { IssuesDependenciesView } from './issues-dependencies-view';

/** Two projects whose short ids are what the issues area puts in a link. */
const PROJECTS = [
  { id: 'aaaaaaaa-1111-2222-3333-444444444444', name: 'First project' },
  { id: 'bbbbbbbb-5555-6666-7777-888888888888', name: 'Second project' },
];

function stubFetch() {
  return sinon
    .stub(window, 'fetch')
    .callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      const json = (data: unknown) =>
        new Response(JSON.stringify(data), { status: 200 });
      if (url.includes('/api/v1/projects')) return json(PROJECTS);
      if (url.includes('/api/v1/search'))
        return json({
          results: [
            {
              item: {
                id: 'issue-1',
                key: 'DOC-12',
                title: 'Review guide',
                status: 'opened',
                url: 'https://example.com',
              },
            },
          ],
        });
      if (url.includes('/api/v1/issue-dependencies'))
        return json({ dependencies: [] });
      return json({});
    });
}

async function renderAt(search: string): Promise<IssuesDependenciesView> {
  window.history.replaceState({}, '', `/console/issues/dependencies${search}`);
  const element = (await fixture(
    html`<issues-dependencies-view></issues-dependencies-view>`
  )) as IssuesDependenciesView;
  await waitUntil(
    () =>
      (element as unknown as { _selectedProjectId: string | null })
        ._selectedProjectId !== null,
    'projects and URL selection did not finish loading',
    { timeout: 10000 }
  );
  await element.updateComplete;
  return element;
}

describe('IssuesDependenciesView project selection', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = stubFetch();
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
    window.history.replaceState({}, '', window.location.pathname);
  });

  it('keeps the expanded scan issue and project visible until the project changes', async () => {
    const element = await renderAt('?projects=bbbbbbbb');
    const root = element.shadowRoot!;
    await waitUntil(
      () => !!root.querySelector('tbody sl-button'),
      'scan action'
    );
    root.querySelector<HTMLElement>('tbody sl-button')!.click();
    await waitUntil(
      () => !!root.querySelector('.dependency-anchor'),
      'selected issue'
    );
    const params = new URLSearchParams(location.search);
    expect(params.get('project')).to.equal(PROJECTS[1].id);
    expect(params.get('selectedIssue')).to.equal('issue-1');
    expect(root.querySelector('.dependency-anchor')?.textContent).to.contain(
      'DOC-12'
    );
    const filter = root.querySelector('sl-select')!;
    filter.value = PROJECTS[0].id;
    filter.dispatchEvent(new CustomEvent('sl-change'));
    await element.updateComplete;
    expect(root.querySelector('.dependency-anchor')).to.equal(null);
    expect(location.search).not.to.contain('selectedIssue');
  });

  it('selects the project named by ?projects=', async () => {
    // Duplicates, Compliance and the tracker pages all address a project by
    // its short id in `?projects=`. This page read only `?project=<uuid>`, so
    // arriving from a tracker showed the first project in the account and
    // said nothing about the substitution.
    const element = await renderAt('?projects=bbbbbbbb');
    expect((element as any)._selectedProjectId).to.equal(PROJECTS[1].id);
  });

  it('takes the first listed project it recognises', async () => {
    const element = await renderAt('?projects=cccccccc,bbbbbbbb');
    expect((element as any)._selectedProjectId).to.equal(PROJECTS[1].id);
  });

  it('falls back to the first project when no id matches', async () => {
    const element = await renderAt('?projects=cccccccc');
    expect((element as any)._selectedProjectId).to.equal(PROJECTS[0].id);
  });

  it('still honours a full id in ?project=', async () => {
    const element = await renderAt(`?project=${PROJECTS[1].id}`);
    expect((element as any)._selectedProjectId).to.equal(PROJECTS[1].id);
  });

  it('defaults to the first project with no project in the URL', async () => {
    const element = await renderAt('');
    expect((element as any)._selectedProjectId).to.equal(PROJECTS[0].id);
  });

  it('pages with the shared pager and a chosen page size', async () => {
    const element = await renderAt(`?projects=${PROJECTS[0].id}`);
    const searches = () =>
      fetchStub
        .getCalls()
        .map((call) => new URL(String(call.args[0]), window.location.origin))
        .filter((url) => url.pathname.includes('/api/v1/search'));
    await waitUntil(() => searches().length > 0, 'first page');
    (element as any)._onPageChange(
      new CustomEvent('page-change', { detail: { pageIndex: 2 } })
    );
    await waitUntil(
      () => searches().at(-1)!.searchParams.get('skip') === '20',
      'third page of ten'
    );
    (element as any)._onPageSizeChange(
      new CustomEvent('page-size-change', { detail: { pageSize: 25 } })
    );
    await waitUntil(
      () =>
        searches().at(-1)!.searchParams.get('limit') === '26' &&
        (searches().at(-1)!.searchParams.get('skip') ?? '0') === '0',
      'first page of 25'
    );
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('pagination-controls')).to.equal(
      null
    );
  });
});
