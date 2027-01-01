import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { load } from 'js-yaml';
import { logoHosts } from '../src/utils/server-logos.ts';

test('every catalog entry has a local mark or an explicit null exemption', () => {
  const catalog = new URL(
    '../../backend/preloop/catalog/mcp_servers.yaml',
    import.meta.url
  );
  const { servers } = load(readFileSync(catalog, 'utf8'));
  const hosts = new Set();
  for (const entry of servers) {
    const allowed = logoHosts.get(entry.id);
    assert.notEqual(allowed, undefined, entry.id);
    if (allowed === null) continue;
    assert.deepEqual(allowed, entry.match.hosts, entry.id);
    for (const host of allowed) {
      assert.ok(!hosts.has(host), host);
      hosts.add(host);
    }
    for (const url of [
      entry.url,
      ...Object.values(entry.endpoint_options ?? {}),
    ]) {
      assert.ok(allowed.includes(new URL(url).hostname), url);
    }
    const file = new URL(
      `../public/images/servers/${entry.id}.svg`,
      import.meta.url
    );
    const svg = readFileSync(file, 'utf8');
    // Only the static geometry and solid fills used by these marks.
    assert.match(
      svg,
      /^<svg xmlns="http:\/\/www.w3.org\/2000\/svg" viewBox="[-.\d ]+">/
    );
    const shapes = svg.slice(svg.indexOf('>') + 1, svg.lastIndexOf('</svg>'));
    assert.ok(svg.trimEnd().endsWith('</svg>'));
    assert.match(shapes, /<path /);
    for (const shape of shapes.trim().split('\n')) {
      assert.match(
        shape,
        /^<(path|rect)( (d|x|y|width|height|rx|fill|fill-rule|clip-rule)="[a-zA-Z0-9.,# +\-]+")+\s*\/>$/,
        entry.id
      );
    }
  }
});
