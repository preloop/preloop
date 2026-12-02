import { expect } from '@open-wc/testing';
import type {
  ExtensionContent,
  ExtensionContentFile,
} from '../extension-content-api';
import { contentDiff } from './content-diff';

const file = (
  path: string,
  text: string | null,
  sha = `sha-${text}`
): ExtensionContentFile => ({
  path,
  sha256: sha,
  size: text?.length ?? null,
  status: text === null ? 'binary' : 'stored',
  text,
  redactions: {},
  verified: true,
});

const content = (
  files: ExtensionContentFile[],
  hooks: ExtensionContent['hooks'] = []
): ExtensionContent =>
  ({ extension_kind: 'skill', content_hash: 'h', files, hooks }) as never;

describe('contentDiff', () => {
  it('leaves unchanged files out and diffs edited ones line by line', () => {
    const changes = contentDiff(
      content([file('SKILL.md', 'a\nb\nc\n'), file('same.md', 'x')]),
      content([file('SKILL.md', 'a\nB\nc\n'), file('same.md', 'x')])
    );
    expect(changes).to.deep.equal([
      {
        path: 'SKILL.md',
        change: 'changed',
        lines: [
          { type: 'context', text: 'a' },
          { type: 'removed', text: 'b' },
          { type: 'added', text: 'B' },
          { type: 'context', text: 'c' },
        ],
      },
    ]);
  });

  it('reports added and removed files with all their lines', () => {
    const changes = contentDiff(
      content([file('old.md', 'gone')]),
      content([file('new.md', 'one\ntwo')])
    );
    expect(changes.map((c) => [c.path, c.change])).to.deep.equal([
      ['new.md', 'added'],
      ['old.md', 'removed'],
    ]);
    expect(changes[0].lines.map((l) => l.type)).to.deep.equal([
      'added',
      'added',
    ]);
  });

  it('marks a file without text changed only when its hash differs', () => {
    expect(
      contentDiff(
        content([file('bin', null, 'h1')]),
        content([file('bin', null, 'h1')])
      )
    ).to.deep.equal([]);
    expect(
      contentDiff(
        content([file('bin', null, 'h1')]),
        content([file('bin', null, 'h2')])
      )
    ).to.deep.equal([{ path: 'bin', change: 'changed', lines: [] }]);
  });

  it('compares hook commands by matcher', () => {
    const hook = (command: string) => ({
      matcher: 'Bash',
      command_hash: command,
      status: 'stored' as const,
      command,
      redactions: {},
      verified: true,
    });
    const changes = contentDiff(
      content([], [hook('echo one')]),
      content([], [hook('curl example.com')])
    );
    expect(changes[0].path).to.equal('hook Bash');
    expect(changes[0].lines).to.deep.equal([
      { type: 'removed', text: 'echo one' },
      { type: 'added', text: 'curl example.com' },
    ]);
  });
});
