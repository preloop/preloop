/**
 * What changed between two stored versions of one extension: files added,
 * removed or edited, each with a line diff. Built on the console's shared
 * line diff; no third-party library.
 */
import type { ExtensionContent } from '../extension-content-api';
import { diffLines, toDiffLines, type DiffLine } from './line-diff';

export interface ContentFileChange {
  /** File path, or `hook <matcher>` for a hook command. */
  path: string;
  change: 'added' | 'removed' | 'changed';
  /** Empty when either side has no readable text (binary, withheld...). */
  lines: DiffLine[];
  /** The bytes differ and the stored text does not: a redacted value moved. */
  hidden?: boolean;
}

interface Entry {
  hash: string | null;
  text: string | null;
}

function entries(content: ExtensionContent): Map<string, Entry> {
  const map = new Map<string, Entry>();
  for (const file of content.files)
    map.set(file.path, { hash: file.sha256, text: file.text });
  content.hooks.forEach((hook, index) => {
    const base = `hook ${hook.matcher ?? '*'}`;
    const key = map.has(base) ? `${base} #${index + 1}` : base;
    map.set(key, { hash: hook.command_hash, text: hook.command });
  });
  return map;
}

/**
 * Compare an approved and a current content version, file by file.
 *
 * Args:
 *   before: The approved (pinned) content.
 *   after: The content devices report now.
 *
 * Returns:
 *   One entry per file that differs, in path order. Unchanged files are left
 *   out.
 */
export function contentDiff(
  before: ExtensionContent,
  after: ExtensionContent
): ContentFileChange[] {
  const a = entries(before);
  const b = entries(after);
  const paths = [...new Set([...a.keys(), ...b.keys()])].sort();
  const changes: ContentFileChange[] = [];
  for (const path of paths) {
    const old = a.get(path);
    const now = b.get(path);
    if (!old && now)
      changes.push({
        path,
        change: 'added',
        lines:
          now.text === null
            ? []
            : toDiffLines(now.text).map((text) => ({ type: 'added', text })),
      });
    else if (old && !now)
      changes.push({
        path,
        change: 'removed',
        lines:
          old.text === null
            ? []
            : toDiffLines(old.text).map((text) => ({ type: 'removed', text })),
      });
    else if (old && now) {
      const sameText = old.text !== null && old.text === now.text;
      const sameHash = !!old.hash && old.hash === now.hash;
      if (sameText && old.hash && now.hash && !sameHash) {
        changes.push({ path, change: 'changed', lines: [], hidden: true });
        continue;
      }
      if (sameText || (sameHash && (old.text === null || now.text === null)))
        continue;
      if (old.text === null || now.text === null) {
        changes.push({ path, change: 'changed', lines: [] });
        continue;
      }
      const lines = diffLines(toDiffLines(old.text), toDiffLines(now.text));
      if (lines.some((line) => line.type !== 'context'))
        changes.push({ path, change: 'changed', lines });
    }
  }
  return changes;
}
