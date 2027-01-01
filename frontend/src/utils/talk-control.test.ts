import { expect } from '@open-wc/testing';

import type { ManagedAgentSummary } from '../types';
import {
  SessionSeqTracker,
  approvalScopes,
  attachmentAccept,
  codexPatchToUnified,
  editDiffFromTool,
  attachmentRejection,
  controlOptions,
  offlineReasonText,
  parseUnifiedDiff,
  queuedLabel,
  scopesForRequest,
} from './talk-control';

const agent = (overrides: Partial<ManagedAgentSummary>) =>
  ({ id: 'a', ...overrides }) as ManagedAgentSummary;

describe('talk-control helpers', () => {
  it('offers models only with set_model', () => {
    const models = [{ id: 'm', label: 'M' }];
    expect(controlOptions(agent({ control_models: models }), 'model')).to.be
      .empty;
    expect(
      controlOptions(
        agent({ control_models: models, control_capabilities: ['set_model'] }),
        'model'
      )
    ).to.deep.equal(models);
  });

  it('accepts images or any file by capability', () => {
    expect(attachmentAccept(agent({}))).to.equal('');
    expect(
      attachmentAccept(agent({ control_capabilities: ['attachments_image'] }))
    ).to.contain('image/webp');
    expect(
      attachmentAccept(agent({ control_capabilities: ['attachments_file'] }))
    ).to.equal('*/*');
  });

  it('enforces size, count and type limits', () => {
    const png = { name: 'a.png', size: 10, type: 'image/png' };
    expect(attachmentRejection(png, 'image/png', 0)).to.equal(null);
    expect(attachmentRejection(png, 'image/png', 5)).to.contain('Up to 5');
    expect(
      attachmentRejection({ ...png, size: 11 * 1024 * 1024 }, '*/*', 0)
    ).to.contain('10 MB');
    expect(
      attachmentRejection({ ...png, type: 'text/plain' }, 'image/png', 0)
    ).to.contain('images only');
  });

  it('names offline reasons and queue positions', () => {
    expect(offlineReasonText(null)).to.equal(null);
    expect(offlineReasonText('agent_window_closed')).to.contain('window');
    expect(offlineReasonText('something_new')).to.equal(
      'The agent is offline.'
    );
    expect(queuedLabel(2, false)).to.equal(
      'Queued (#2). Runs when the current turn ends.'
    );
    expect(queuedLabel(null, true)).to.contain('reconnects');
  });

  it('splits a multi-file git diff and counts lines', () => {
    const files = parseUnifiedDiff(
      [
        'diff --git a/x.ts b/x.ts',
        'index 1..2 100644',
        '--- a/x.ts',
        '+++ b/x.ts',
        '@@ -1 +1 @@',
        '-old',
        '+new',
        'diff --git a/y.ts b/y.ts',
        '--- /dev/null',
        '+++ b/y.ts',
        '@@ -0,0 +1,2 @@',
        '+one',
        '+two',
        '\\ No newline at end of file',
      ].join('\n')
    );
    expect(files.map((f) => [f.path, f.added, f.removed])).to.deep.equal([
      ['x.ts', 1, 1],
      ['y.ts', 2, 0],
    ]);
    expect(files[0].lines.map((l) => l.kind)).to.deep.equal([
      'hunk',
      'del',
      'add',
    ]);
  });

  it('names a headerless diff by the fallback path', () => {
    const [file] = parseUnifiedDiff('@@ -1 +1 @@\n-a\n+b\n ctx\n', 'f.py');
    expect(file.path).to.equal('f.py');
    expect(file.lines.at(-1)).to.deep.equal({ kind: 'ctx', text: 'ctx' });
  });

  it('tracks seq per session and reports gaps and stale events', () => {
    const tracker = new SessionSeqTracker();
    expect(tracker.observe('s', 5)).to.equal('first');
    expect(tracker.observe('s', 6)).to.equal('next');
    expect(tracker.observe('s', 6)).to.equal('stale');
    expect(tracker.observe('s', 9)).to.equal('gap');
    expect(tracker.lastSeq('s')).to.equal(6);
    tracker.advance('s', 9);
    expect(tracker.observe('s', 10)).to.equal('next');
    expect(tracker.observe('other', 1)).to.equal('first');
    tracker.reset('s');
    expect(tracker.lastSeq('s')).to.equal(null);
    expect(tracker.observe('s', 'x')).to.equal('next');
  });
  it('builds diffs from stored Edit, MultiEdit, Write and apply_patch calls', () => {
    const edit = editDiffFromTool(
      'Edit',
      JSON.stringify({ file_path: 'a.ts', old_string: 'x\ny', new_string: 'z' })
    )!;
    const [file] = parseUnifiedDiff(edit.diff);
    expect([file.path, file.removed, file.added]).to.deep.equal(['a.ts', 2, 1]);

    const multi = editDiffFromTool(
      'MultiEdit',
      JSON.stringify({
        file_path: 'b.ts',
        edits: [
          { old_string: 'a', new_string: 'b' },
          { old_string: 'c', new_string: 'd' },
        ],
      })
    )!;
    expect(parseUnifiedDiff(multi.diff)[0].added).to.equal(2);

    const write = editDiffFromTool(
      'Write',
      JSON.stringify({ file_path: 'new.md', content: 'one\ntwo\n' })
    )!;
    expect(parseUnifiedDiff(write.diff)[0]).to.include({
      path: 'new.md',
      added: 2,
      removed: 0,
    });

    const patch = [
      '*** Begin Patch',
      '*** Update File: src/c.py',
      '@@ def run():',
      '-    return 1',
      '+    return 2',
      '*** Add File: src/d.py',
      '+print("hi")',
      '*** End Patch',
    ].join('\n');
    const applied = editDiffFromTool(
      'apply_patch',
      JSON.stringify({ input: patch })
    )!;
    expect(parseUnifiedDiff(applied.diff).map((f) => f.path)).to.deep.equal([
      'src/c.py',
      'src/d.py',
    ]);
    expect(editDiffFromTool('apply_patch', patch)!.path).to.equal('src/c.py');
    expect(codexPatchToUnified(patch)).to.not.contain('*** ');
  });

  it('ignores tools that are not edits', () => {
    expect(editDiffFromTool('terminal', '{"command":"ls"}')).to.equal(null);
    expect(editDiffFromTool('Edit', '{"file_path":"a"}')).to.equal(null);
    expect(editDiffFromTool('Write', 'not json')).to.equal(null);
  });

  it('derives approval scopes from capabilities', () => {
    expect(approvalScopes(agent({}))).to.deep.equal([]);
    expect(
      approvalScopes(
        agent({
          control_capabilities: [
            'approval_scope_always',
            'approval_scope_session',
          ],
        })
      )
    ).to.deep.equal(['session', 'always']);
  });
});

describe('scopesForRequest', () => {
  const both: Array<'session' | 'always'> = ['session', 'always'];
  const base = {
    tool_name: 'Bash',
    managed_agent_id: 'agent-1',
    runtime_session_id: 'sess-1',
  };

  it('offers what the agent supports for a scopable request', () => {
    expect(scopesForRequest(base, both)).to.deep.equal(both);
  });

  it('offers only what the earlier approvers chose', () => {
    expect(
      scopesForRequest({ ...base, scope_limit: 'once' }, both)
    ).to.deep.equal([]);
    expect(
      scopesForRequest({ ...base, scope_limit: 'session' }, both)
    ).to.deep.equal(['session']);
    for (const scope_limit of ['always', null] as const) {
      expect(scopesForRequest({ ...base, scope_limit }, both)).to.deep.equal(
        both
      );
    }
  });

  it('offers no grants for an every-call rule even without arguments', () => {
    expect(
      scopesForRequest(
        {
          ...base,
          rule_context: { expression: 'true', approval_behavior: 'every_call' },
        },
        both
      )
    ).to.deep.equal([]);
  });

  it('offers nothing for tools decided one call at a time', () => {
    for (const tool of [
      'ask_user',
      'send_note',
      'desktop_control',
      'security_maintenance',
    ]) {
      expect(
        scopesForRequest({ ...base, tool_name: tool }, both)
      ).to.deep.equal([]);
    }
    expect(
      scopesForRequest({ ...base, is_question: true }, both)
    ).to.deep.equal([]);
  });

  it('needs a managed agent, and a session for the session scope', () => {
    expect(
      scopesForRequest({ ...base, managed_agent_id: null }, both)
    ).to.deep.equal([]);
    expect(
      scopesForRequest({ ...base, runtime_session_id: null }, both)
    ).to.deep.equal(['always']);
  });

  it('never remembers inspected calls even without stored argument hints', () => {
    for (const expression of [
      '!sql.strict_read_only',
      'sql.writes',
      '!code.writes',
      '!(sql["read_only"])',
      'false || (code.read_only)',
    ]) {
      expect(
        scopesForRequest({ ...base, rule_context: { expression } }, both)
      ).to.deep.equal([]);
    }
  });

  it('offers nothing when an argument rule asked', () => {
    expect(
      scopesForRequest(
        { ...base, rule_context: { referenced_args: ['amount'] } },
        both
      )
    ).to.deep.equal([]);
  });
});
