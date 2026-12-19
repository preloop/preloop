import { confirmDialog } from '../../components/confirm-dialog';
import type { ConsoleReadCache } from '../../console-read-cache';
import { consolePanel } from '../../console-route-aliases';
import type { RouterLocation } from '../../router';
import { isNewConsole } from '../../utils/console-preferences';

// Approval workflows and Policy file live in different route components.
// Only the current scope may retain a draft across those tabs.
export const drafts = new WeakMap<
  ConsoleReadCache,
  { text: string; baseline: string }
>();
export function hasFileDraft(cache?: ConsoleReadCache): boolean {
  return !!cache && drafts.has(cache);
}
export function discardFileDraft(cache?: ConsoleReadCache): void {
  if (cache) drafts.delete(cache);
}

export function staysInRules(next: RouterLocation): boolean {
  return (
    isNewConsole() &&
    (next.route?.component === 'policies-view' ||
      (next.route?.component === 'tools-view' &&
        consolePanel(next.pathname, next.searchParams) === 'workflows'))
  );
}

export function confirmDiscardYaml(): Promise<boolean> {
  return confirmDialog({
    title: 'Discard unsaved changes?',
    message: 'Your policy YAML has unsaved changes.',
    detail: 'Leave without saving these changes?',
    confirmLabel: 'Discard changes',
    variant: 'danger',
  });
}
