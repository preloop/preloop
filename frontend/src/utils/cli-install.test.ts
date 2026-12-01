import { expect } from '@open-wc/testing';
import { cliInstallCommand } from './cli-install';

describe('cliInstallCommand', () => {
  it('uses the instance installer and sets the self-hosted login target', () => {
    expect(cliInstallCommand('https://preloop.ai')).to.equal(
      'curl -fsSL https://preloop.ai/install/cli | sh'
    );
    expect(cliInstallCommand('http://localhost:8080')).to.equal(
      `curl -fsSL 'http://localhost:8080/install/cli' | sh`
    );
  });
  it('passes the chosen agent to the piped installer', () => {
    expect(cliInstallCommand('https://preloop.ai', 'Claude Code')).to.equal(
      "curl -fsSL https://preloop.ai/install/cli | PRELOOP_ONBOARD_AGENT='Claude Code' sh"
    );
  });
});
