import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';

// Whitespace distinguishes prose (including wrapped Lit templates) from
// approval_workflow, ApprovalWorkflow, /approval-workflows and similar IDs.
const retired = /\bapproval\s+(?:workflows?|polic(?:y|ies))\b/giu;

test('only matches retired display names, including line breaks', () => {
  const copy =
    'Approval Workflow, approval workflows, Approval\nPolicy, approval policies';
  assert.equal([...copy.matchAll(retired)].length, 4);
  const identifiers =
    'manage_approval_workflows ApprovalWorkflow /approval-workflows approval_policy';
  assert.equal([...identifiers.matchAll(retired)].length, 0);
});

test('frontend copy uses approval routes', () => {
  const hits = [];
  const files = ['index.html', 'brands.yaml'];
  for (const dir of ['src', 'content', 'public']) {
    for (const file of readdirSync(dir, { recursive: true })) {
      if (
        /\.(?:[cm]?[jt]sx?|html|md|json|ya?ml)$/u.test(file) &&
        !/(?:^vendor\/|\.(?:test|spec)\.)/u.test(file)
      )
        files.push(join(dir, file));
    }
  }
  for (const file of files) {
    const source = readFileSync(file, 'utf8');
    for (const match of source.matchAll(retired)) {
      hits.push(
        `${file}:${source.slice(0, match.index).split('\n').length} ${match[0]}`
      );
    }
  }
  assert.deepEqual(hits, []);
});
