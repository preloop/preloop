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
