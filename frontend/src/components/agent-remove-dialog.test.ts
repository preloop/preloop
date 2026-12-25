import { expect, waitUntil } from '@open-wc/testing';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import { CLI_ONBOARDABLE_AGENT_KINDS } from '../utils/agent-kinds';
import {
  agentRestoreCommand,
  confirmAgentRemoval,
} from './agent-remove-dialog';
import { resetConfirmDialogForTests } from './confirm-dialog';

describe('agent remove dialog', () => {
  afterEach(() => resetConfirmDialogForTests());

  it('offers the command that restores the machine, ready to copy', async () => {
    const result = confirmAgentRemoval('Example workstation', 'claude_code');
    await waitUntil(() =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]')
    );
    const root = document.querySelector('confirm-dialog')!.shadowRoot!;
    const copy = root.querySelector('sl-copy-button') as HTMLElement & {
      value: string;
    };
    expect(copy.value).to.equal('preloop agents offboard claude-code');
    const text = await answerConfirmDialog(true);
    expect(text).to.contain('Remove Example workstation');
    expect(text).to.contain('preloop agents offboard claude-code');
    expect(await result).to.equal(true);
  });

  it('shows no command for an agent the CLI never set up', async () => {
    const result = confirmAgentRemoval('Researcher', 'custom');
    expect(await answerConfirmDialog(false)).not.to.contain('preloop agents');
    expect(await result).to.equal(false);
  });

  it('names every CLI agent the way the command line does', () => {
    for (const kind of CLI_ONBOARDABLE_AGENT_KINDS)
      expect(agentRestoreCommand(kind), kind).to.match(
        /^preloop agents offboard [a-z-]+$/
      );
    expect(agentRestoreCommand('geminicli')).to.equal(
      'preloop agents offboard gemini-cli'
    );
    expect(agentRestoreCommand(undefined)).to.equal(null);
  });
});
