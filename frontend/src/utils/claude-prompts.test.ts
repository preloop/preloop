import { expect, fixture, html } from '@open-wc/testing';
import {
  CLAUDE_PROMPT_CHOICES,
  claudePromptChoice,
  claudePromptSettingLink,
} from './claude-prompts';

const allowed = ['manage_own_agents', 'manage_policies'];

describe("Claude Code's own prompts", () => {
  it('says one sentence or more about each of the four choices', () => {
    expect(CLAUDE_PROMPT_CHOICES.map((choice) => choice.value)).to.deep.equal([
      'ask',
      'rules',
      'auto',
      'terminal',
    ]);
    for (const { says } of CLAUDE_PROMPT_CHOICES) expect(says).to.match(/\.$/);
    expect(claudePromptChoice('auto').says).to.contain(
      'calls it finds risky, such as removing files with a wildcard'
    );
    expect(claudePromptChoice('auto').says).to.contain('without anyone seeing');
    expect(claudePromptChoice(null).value).to.equal('ask');
  });

  it('links to the setting only for people who may change it', async () => {
    const link = async (agent: string | null, permissions: string[] | null) =>
      (
        await fixture(
          html`<div>${claudePromptSettingLink(agent, permissions)}</div>`
        )
      ).querySelector('a');
    const shown = await link('agent-1', allowed);
    expect(shown!.getAttribute('href')).to.contain(
      '/console/agents/agent-1?tab=tools#claude-code-prompts'
    );
    expect(shown!.textContent!.trim()).to.equal(
      'Change how these prompts are answered'
    );
    expect(await link('agent-1', null), 'no role limits').to.exist;
    expect(await link('agent-1', ['manage_own_agents'])).to.not.exist;
    expect(await link('agent-1', ['manage_policies'])).to.not.exist;
    expect(await link(null, allowed)).to.not.exist;
  });
});
