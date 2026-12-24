import assert from 'node:assert/strict';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { parsers } from 'prettier/plugins/typescript';

const retired = /\bapproval\s+(?:workflows?|polic(?:y|ies))\b/giu;
const labelFile = 'src/utils/approval-route-label.ts';

async function displayHits(file, source) {
  const hits = [];
  if (!source.match(retired)) return hits;
  const check = (text, line) => {
    for (const match of text.matchAll(retired)) {
      const offset = text.slice(0, match.index).split('\n').length - 1;
      hits.push(`${file}:${line + offset} ${match[0]}`);
    }
  };

  if (/\.[cm]?[jt]sx?$/u.test(file)) {
    // Inspect string literals and Lit template text, excluding comments,
    // type annotations, object keys and the exact stored seed constant.
    const tree = await parsers.typescript.parse(source, { filepath: file });
    function visit(node, parent) {
      if (!node?.type || node.type === 'TSLiteralType') return;
      if (node.type === 'Literal' && typeof node.value === 'string') {
        if (
          parent.key === node ||
          parent.type === 'SwitchCase' ||
          (parent.type === 'BinaryExpression' &&
            ['===', '!=='].includes(parent.operator))
        )
          return;
        if (
          file === labelFile &&
          parent.type === 'VariableDeclarator' &&
          parent.id.name === 'DEFAULT_WORKFLOW_NAME' &&
          node.value === 'Default Approval Workflow'
        )
          return;
        check(node.value, node.loc.start.line);
      } else if (node.type === 'TemplateElement') {
        check(node.value.raw, node.loc.start.line);
      } else {
        for (const [key, child] of Object.entries(node)) {
          if (key === 'tokens' || key === 'comments') continue;
          if (Array.isArray(child)) child.forEach((item) => visit(item, node));
          else if (child?.type) visit(child, node);
        }
      }
    }
    visit(tree);
  } else {
    const prose = source.replace(
      /<!--[\s\S]*?-->|^```[^\n]*\n[\s\S]*?^```|`[^`\n]*`/gmu,
      (block) => block.replace(/[^\n]/gu, ' ')
    );
    check(prose, 1);
  }
  return hits;
}

test('flags retired labels in headings, controls and wrapped Lit text', async () => {
  const copy =
    "const title = 'Approval Workflow'; html`<p>approval workflows</p><b>Approval\nPolicy</b>`";
  assert.equal((await displayHits('view.ts', copy)).length, 3);
  assert.equal(
    (await displayHits('guide.md', '# Approval policies')).length,
    1
  );
  assert.equal(
    (await displayHits(labelFile, 'html`Default Approval Workflow`')).length,
    1
  );
});

test('allows identifiers, comments, examples and only the scoped seed literal', async () => {
  const seed = "const DEFAULT_WORKFLOW_NAME = 'Default Approval Workflow';";
  assert.deepEqual(await displayHits(labelFile, seed), []);
  assert.equal((await displayHits('view.ts', seed)).length, 1);
  assert.deepEqual(
    await displayHits(
      'view.ts',
      `// Approval workflow
    const approval_workflow: ApprovalWorkflow = {
      'Approval workflow not found': 'Approval route not found',
      path: '/approval-workflows', permission: 'manage_approval_workflows',
    };
    const missing = detail === 'Approval workflow not found';`
    ),
    []
  );
  assert.deepEqual(
    await displayHits('guide.md', 'Use `Default Approval Workflow`.'),
    []
  );
});

test('frontend display copy uses approval routes', async () => {
  const files = ['index.html', 'brands.yaml'];
  for (const dir of ['src', 'content', 'public']) {
    for (const file of readdirSync(dir, { recursive: true })) {
      if (
        /\.(?:[cm]?[jt]sx?|html|md)$/u.test(file) &&
        !/(?:^|\/)(?:vendor|generated)\/|\.(?:test|spec)\./u.test(file)
      )
        files.push(join(dir, file));
    }
  }
  const hits = [];
  for (const file of files) {
    hits.push(...(await displayHits(file, readFileSync(file, 'utf8'))));
  }
  assert.deepEqual(hits, []);
});

// Keep the migration note and the former seed reference discoverable.
function retiredDocs(file, source) {
  if (file === '../docs/guide/concepts/policy-as-code.md') {
    source = source
      .replace('**Renamed from approval workflows.**', '')
      .replace('The former seed name `Default Approval Workflow`', '');
  }
  return [...source.matchAll(retired)].map(
    (hit) =>
      `${file}:${source.slice(0, hit.index).split('\n').length} ${hit[0]}`
  );
}

test('published guides and policy examples use route terminology', () => {
  const guide = '../docs/guide/concepts/policy-as-code.md';
  assert.equal(retiredDocs(guide, 'Use an approval workflow.').length, 1);
  assert.deepEqual(
    retiredDocs(guide, '**Renamed from approval workflows.**'),
    []
  );
  assert.equal(
    retiredDocs('other.md', '**Renamed from approval workflows.**').length,
    1
  );
  if (!existsSync('../mkdocs.yml')) return;
  const files = [
    '../README.md',
    '../ARCHITECTURE.md',
    '../cli/README.md',
    '../mkdocs.yml',
  ];
  for (const dir of ['../docs', '../examples', '../scripts/examples']) {
    for (const name of readdirSync(dir, { recursive: true })) {
      if (/\.(?:md|ya?ml)$/u.test(name)) files.push(join(dir, name));
    }
  }
  assert.deepEqual(
    files.flatMap((file) => retiredDocs(file, readFileSync(file, 'utf8'))),
    []
  );
});
