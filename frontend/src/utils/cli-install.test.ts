import { expect } from '@open-wc/testing';
import { cliInstallCommand } from './cli-install';

describe('cliInstallCommand', () => {
  it('uses the instance installer and sets the self-hosted login target', () => {
    expect(cliInstallCommand('https://preloop.ai')).to.equal(
      'curl -fsSL https://preloop.ai/install/cli | sh'
    );
    expect(cliInstallCommand('http://localhost:8080')).to.equal(
      `export PRELOOP_URL='http://localhost:8080' && curl -fsSL "$PRELOOP_URL/install/cli" | sh`
    );
  });
});
