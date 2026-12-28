import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { parse } from 'yaml';
import { readDestinations, renderDestinations } from './build-destinations.mjs';

const mirror = new URL(
  '../../backend/preloop/catalog/destinations.yaml',
  import.meta.url
);
const skip = !existsSync(mirror) && 'backend sources absent';

test(
  'the server copy of the destinations matches the console',
  { skip },
  async () => {
    assert.equal(
      readFileSync(mirror, 'utf8'),
      renderDestinations(await readDestinations()),
      'run node scripts/build-destinations.mjs'
    );
  }
);

test('a changed destination makes the copy stale', { skip }, async () => {
  const list = structuredClone(await readDestinations());
  list['page.extra'] = {
    label: 'Extra',
    href: '/console/x',
    permissions: [],
    fields: {},
  };
  assert.notEqual(readFileSync(mirror, 'utf8'), renderDestinations(list));
});

test('the server copy never carries a route', { skip }, async () => {
  const text = readFileSync(mirror, 'utf8');
  assert.ok(!text.includes('/console'));
  assert.ok(!/href|https?:/u.test(text));
  const { destinations } = parse(text);
  assert.deepEqual(
    Object.keys(destinations),
    Object.keys(await readDestinations())
  );
});

test('no destination accepts a secret, and each form says when it is done', async () => {
  for (const [id, spec] of Object.entries(await readDestinations())) {
    for (const name of Object.keys(spec.fields))
      assert.ok(
        !/token|secret|password|credential|api_?key|url|address|role|scope/iu.test(
          name
        ),
        `${id}.${name}`
      );
    assert.equal(!!spec.form, id.startsWith('draft.'), id);
    assert.equal(!!spec.form, !!spec.done, id);
    assert.equal(!!spec.form, !!spec.never, id);
  }
});

/** The file whose button saves, for each form that names its last button. */
const SAVES = {
  'draft.tracker.connect': 'components/add-tracker-modal.ts',
  'draft.person.invite': 'components/invite-person.ts',
  'draft.review.setup': 'components/review-setup.ts',
  'draft.flow.create': 'components/flow-creation.ts',
  'draft.model.add': 'components/add-model.ts',
  'draft.agent.add': 'components/add-agent.ts',
  'draft.key.issue': 'components/issue-key.ts',
  'draft.budget.set': 'views/authed/budgets-view.ts',
  'draft.budget.edit': 'views/authed/budgets-view.ts',
  'draft.rule.create': 'components/write-rule.ts',
  'draft.rule.model': 'views/authed/tool-rule-page.ts',
};

test('the named last button is one its form really has', async () => {
  const named = Object.entries(await readDestinations()).filter(
    ([, spec]) => spec.last
  );
  assert.deepEqual(named.map(([id]) => id).sort(), Object.keys(SAVES).sort());
  for (const [id, spec] of named) {
    assert.ok(spec.next, id);
    const source = readFileSync(
      new URL(`../src/${SAVES[id]}`, import.meta.url),
      'utf8'
    );
    // The rule editor counts: "Save rule" or "Save 3 rules".
    const wanted = id === 'draft.rule.create' ? "'Save '" : spec.last;
    assert.ok(source.includes(wanted), `${id}: ${spec.last}`);
  }
});
