import { expect } from '@open-wc/testing';
import { cliInstallCommand } from './cli-install';

describe('cliInstallCommand', () => {
  it('fetches the installer from preloop.ai for every instance', () => {
    expect(cliInstallCommand('https://preloop.ai')).to.equal(
      'curl -fsSL https://preloop.ai/install/cli | sh'
    );
    expect(cliInstallCommand('http://localhost:8080')).to.equal(
      "curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL='http://localhost:8080' sh"
    );
  });
  it('shell-quotes the instance origin', () => {
    expect(cliInstallCommand("https://example.com/it's")).to.equal(
      `curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL='https://example.com/it'\\''s' sh`
    );
  });
  it('passes the chosen agent to the piped installer', () => {
    expect(cliInstallCommand('https://preloop.ai', 'Claude Code')).to.equal(
      "curl -fsSL https://preloop.ai/install/cli | PRELOOP_ONBOARD_AGENT='Claude Code' sh"
    );
    expect(cliInstallCommand('https://preloop.example.com', 'Codex')).to.equal(
      "curl -fsSL https://preloop.ai/install/cli | PRELOOP_URL='https://preloop.example.com' PRELOOP_ONBOARD_AGENT='Codex' sh"
    );
  });
});
