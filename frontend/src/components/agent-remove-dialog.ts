import { html, nothing, render } from 'lit';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import { REMOVE_AGENT_CONSEQUENCE } from '../utils/agent-display';
import {
  isCliOnboardableAgentKind,
  normalizeAgentKind,
} from '../utils/agent-kinds';
import { confirmDialog } from './confirm-dialog';

/**
 * The command that undoes onboarding on the agent's own machine, or null for
 * an agent the CLI never configured: a command that cannot find anything is
 * worse than none.
 */
export function agentRestoreCommand(
  kind: string | null | undefined
): string | null {
  if (!isCliOnboardableAgentKind(kind)) return null;
  const normalized = normalizeAgentKind(kind);
  const name = normalized === 'geminicli' ? 'gemini_cli' : normalized;
  return `preloop agents offboard ${name.replace(/_/g, '-')}`;
}

/**
 * The one Remove confirmation, for every page that offers it.
 *
 * Removal happens in Preloop only. The machine still holds the approval hook
 * and the gateway settings, so the dialog hands over the command that puts
 * the local configuration back.
 */
export function confirmAgentRemoval(
  name: string,
  kind: string | null | undefined
): Promise<boolean> {
  const command = agentRestoreCommand(kind);
  const content = document.createElement('div');
  render(
    command
      ? html`<div
          data-testid="agent-restore-command"
          style="margin-top: var(--sl-spacing-medium); color: var(--sl-color-neutral-800); font-size: var(--sl-font-size-small)"
        >
          <div>
            Removal does not change the agent's machine. Run this there to
            remove the Preloop hook and restore its configuration:
          </div>
          <div
            style="display: flex; align-items: center; gap: var(--sl-spacing-2x-small); margin: var(--sl-spacing-x-small) 0"
          >
            <code
              style="flex: 1; font-family: var(--sl-font-mono); overflow-wrap: anywhere; user-select: all"
              >${command}</code
            >
            <sl-copy-button
              .value=${command}
              copy-label="Copy command"
            ></sl-copy-button>
          </div>
          <div style="color: var(--sl-color-neutral-600)">
            If Preloop holds this agent's subscription login, run it before you
            remove the agent.
          </div>
        </div>`
      : nothing,
    content
  );
  return confirmDialog({
    title: 'Remove agent',
    message: `Remove ${name} from the managed agents list?`,
    detail: REMOVE_AGENT_CONSEQUENCE,
    content,
    confirmLabel: 'Remove agent',
    variant: 'danger',
  });
}
