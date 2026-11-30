import { shellQuote } from './shell';

export function cliInstallCommand(origin = window.location.origin): string {
  if (origin === 'https://preloop.ai') {
    return 'curl -fsSL https://preloop.ai/install/cli | sh';
  }
  return `curl -fsSL ${shellQuote(`${origin}/install/cli`)} | sh`;
}
