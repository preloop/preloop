import { html, nothing } from 'lit';
import { consoleHref } from '../console-route-aliases';
import { hasPermission } from '../permissions';
import type { ClaudeCodePrompts } from '../types';

/** The address part that opens an agent's page at this setting. */
export const CLAUDE_PROMPTS_ANCHOR = 'claude-code-prompts';

/** The choices for Claude Code's own prompts, one sentence each. */
export const CLAUDE_PROMPT_CHOICES: {
  value: ClaudeCodePrompts;
  label: string;
  says: string;
}[] = [
  {
    value: 'ask',
    label: 'Ask in Preloop',
    says: "A person answers every prompt on this agent's approval route.",
  },
  {
    value: 'rules',
    label: 'Follow my rules',
    says: 'An allow rule you wrote, or an AI review on the approval route that approves, answers the prompt. A person is asked about everything else.',
  },
  {
    value: 'auto',
    label: 'Approve automatically',
    says: 'Claude Code raises these prompts for calls it finds risky, such as removing files with a wildcard. They will run without anyone seeing them first. Each one is listed under Decided.',
  },
  {
    value: 'terminal',
    label: 'Leave in the terminal',
    says: 'Only Claude Code asks, in its terminal.',
  },
];

/** The choice stored under a value; asking is the default. */
export function claudePromptChoice(value: ClaudeCodePrompts | null) {
  return (
    CLAUDE_PROMPT_CHOICES.find((choice) => choice.value === value) ??
    CLAUDE_PROMPT_CHOICES[0]
  );
}

/**
 * A quiet way from one of Claude Code's own prompts to the setting that
 * decides about all of them. Shown only to people who may change it.
 */
export function claudePromptSettingLink(
  agentId: string | null | undefined,
  permissions: string[] | null | undefined
): unknown {
  if (
    !agentId ||
    !hasPermission(permissions, 'manage_own_agents') ||
    !hasPermission(permissions, 'manage_policies')
  )
    return nothing;
  return html`<a
    data-prompt-setting
    href=${consoleHref(
      `/console/agents/${encodeURIComponent(agentId)}?tab=tools#${CLAUDE_PROMPTS_ANCHOR}`
    )}
    >Change how these prompts are answered</a
  >`;
}
