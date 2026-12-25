import { expect } from '@open-wc/testing';
import sinon from 'sinon';
import {
  type Action,
  type ActionCatalogue,
  ActionCatalogueStore,
  type ActionScope,
  addableActions,
  findActions,
  resolveAction,
} from './action-catalogue';
import {
  type AccessSample,
  previewAction,
  previewFields,
} from './action-preview';

const scope: ActionScope = {
  newConsole: true,
  signedInPerson: 'person-1',
  effectivePerson: 'person-1',
  account: 'account-1',
  scope: 'project-1',
  accessRevision: 'one',
};

function example(
  id: string,
  phrases: string[],
  aliases: string[] = []
): Action {
  return {
    id,
    title: id,
    phrases,
    aliases,
    sources: [],
    permission: 'self',
    requires: [],
    inputs: { properties: {}, required: [], additionalProperties: false },
    preview: { sentence: 'Pause {flow}.', what_this_allows: false },
    addable: false,
    held_for_agent: false,
    status: 'existing',
    operation_id: 'update_flow',
    apply: 'PUT /api/v1/flows/{flow_id}',
    body_fields: ['is_enabled'],
    query_fields: [],
    related: [],
    undo: [],
  };
}

const catalogue: ActionCatalogue = {
  version: 2,
  visibility_revision: 'one',
  $defs: {},
  actions: [
    example('key.revoke', ['revoke key']),
    example('credential.revoke', ['revoke key']),
    {
      ...example('agent.add', ['add an agent'], ['agent.create']),
      addable: true,
    },
  ],
};

function response(revision = 'one'): Response {
  return new Response(
    JSON.stringify({ ...catalogue, visibility_revision: revision })
  );
}

describe('action discovery', () => {
  let fetchStub: sinon.SinonStub;
  let store: ActionCatalogueStore;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'example');
    fetchStub = sinon.stub(window, 'fetch').callsFake(async () => response());
    store = new ActionCatalogueStore();
  });

  afterEach(() => {
    store.clear();
    fetchStub.restore();
    localStorage.removeItem('accessToken');
  });

  it('does not request actions in the old frame and clears on switch back', async () => {
    const off = { ...scope, newConsole: false };
    expect(await store.read(off).refreshed).to.equal(undefined);
    expect(fetchStub.callCount).to.equal(0);
    const first = store.read(scope);
    expect(store.read(scope).refreshed).to.equal(first.refreshed);
    const loaded = await first.refreshed;
    expect(fetchStub.callCount).to.equal(1);
    expect(fetchStub.firstCall.args[0]).to.equal('/api/v1/actions');
    expect(store.read(scope).cached).to.equal(loaded);
    expect(store.read(off).cached).to.equal(undefined);
    const next = store.read(scope);
    expect(next.cached).to.equal(undefined);
    await next.refreshed;
  });

  for (const field of [
    'account',
    'scope',
    'signedInPerson',
    'effectivePerson',
    'accessRevision',
  ]) {
    it('discards stale results when changing ' + field, async () => {
      await store.read(scope).refreshed;
      let finish!: (value: Response) => void;
      fetchStub.onSecondCall().returns(
        new Promise<Response>((resolve) => {
          finish = resolve;
        })
      );
      const previous = store.read(scope);
      expect(previous.cached).to.exist;
      const nextScope = { ...scope, [field]: 'other' };
      fetchStub.onThirdCall().resolves(response('two'));
      const next = store.read(nextScope);
      expect(next.cached).to.equal(undefined);
      await next.refreshed;
      finish(response());
      expect(await previous.refreshed).to.equal(undefined);
      const current = store.read(nextScope);
      expect(current.cached?.catalogue.visibility_revision).to.equal('two');
      await current.refreshed;
    });
  }

  it('retains a dated hit on a transient error, clears on denial and retries', async () => {
    const original = await store.read(scope).refreshed;
    for (const status of [503, 403]) {
      fetchStub.resolves(new Response('{}', { status }));
      const read = store.read(scope);
      expect(read.cached?.fetchedAt).to.equal(original?.fetchedAt);
      const error = await read.refreshed.catch((reason) => reason);
      expect(error).to.be.instanceOf(Error);
    }
    fetchStub.resolves(response('two'));
    const retry = store.read(scope);
    expect(retry.cached).to.equal(undefined);
    expect((await retry.refreshed)?.catalogue.visibility_revision).to.equal(
      'two'
    );
  });

  it('keeps ambiguous matches and only uses visible aliases and Add flags', () => {
    expect(findActions(catalogue, '  REVOKE   key ')).to.deep.equal(
      catalogue.actions.slice(0, 2)
    );
    expect(findActions(catalogue, '  ')).to.deep.equal([]);
    const agent = resolveAction(catalogue, 'agent.create');
    expect(addableActions(catalogue)).to.deep.equal([agent]);
    expect(
      resolveAction(
        { ...catalogue, actions: [example('agent.add', [])] },
        'agent.create'
      )
    ).to.equal(undefined);
    expect(fetchStub.called).to.equal(false);
  });
});

const sample: AccessSample = {
  call: 'Edit issue',
  sign_in: 'Personal sign-in',
  rule: 'Review writes',
  decider: 'Reviewer',
  decision: 'require_approval',
};

describe('action previews', () => {
  it('uses the same eight consequences as the server without a model or a write', async () => {
    const cases: Array<{
      id: string;
      addable: boolean;
      phrase: string;
      preview: Action['preview'];
      resolved: Record<string, string>;
      sentence: string;
    }> = await (
      await fetch(new URL('./action-preview.cases.json', import.meta.url))
    ).json();
    expect(cases).to.have.length(8);
    const network = sinon
      .stub(window, 'fetch')
      .throws(new Error('Unexpected request'));
    try {
      for (const entry of cases) {
        const action = {
          ...example(entry.id, [entry.phrase]),
          addable: entry.addable,
          preview: entry.preview,
        };
        const data = { ...catalogue, actions: [action] };
        const samples = entry.preview.what_this_allows ? [sample] : [];
        const page = resolveAction(data, entry.id)!;
        const found = findActions(data, entry.phrase)[0];
        expect(previewAction(found, entry.resolved, samples)).to.deep.equal({
          sentence: entry.sentence,
          samples,
        });
        expect(previewAction(page, entry.resolved, samples).sentence).to.equal(
          entry.sentence
        );
        if (entry.addable) {
          expect(
            previewAction(addableActions(data)[0], entry.resolved, samples)
              .sentence
          ).to.equal(entry.sentence);
        } else {
          expect(addableActions(data)).to.be.empty;
        }
      }
      expect(network.called).to.equal(false);
    } finally {
      network.restore();
    }
  });

  it('requires own resolved fields and evaluated calls for grants', () => {
    const action = {
      preview: { sentence: 'Grant {scope}.', what_this_allows: true },
    };
    expect(() => previewAction(action, { scope: 'Tools' })).to.throw(
      'Missing access'
    );
    for (const values of [
      {},
      { scope: ' ' },
      Object.create({ scope: 'Tools' }),
    ]) {
      expect(() => previewAction(action, values, [sample])).to.throw(
        'Unresolved'
      );
    }
    expect(() =>
      previewAction(action, { scope: 'Tools' }, [{ ...sample, rule: '' }])
    ).to.throw('Invalid access');
    expect(previewAction(action, { scope: 0 }, [sample]).sentence).to.equal(
      'Grant 0.'
    );
  });

  it('omits unchanged fields, distinguishes null and removal, and masks both sides', () => {
    const before = { nested: { a: 1, b: [2] }, token: 'first', limit: null };
    const after = { nested: { b: [2], a: 1 }, token: 'second', name: null };
    expect(
      previewFields('PUT', 'Review', before, after, ['token']).changes
    ).to.deep.equal([
      { field: 'token', before: 'Hidden', after: 'Replaced' },
      { field: 'limit', before: null, after: 'Removed' },
      { field: 'name', before: 'Absent', after: null },
    ]);
    expect(() => previewFields('PATCH', '  ', before, after)).to.throw(
      'Cannot verify'
    );
  });
});
