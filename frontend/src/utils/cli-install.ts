import { shellQuote } from './shell';

export function cliInstallCommand(origin = window.location.origin): string {
  if (origin === 'https://preloop.ai') {
    return 'curl -fsSL https://preloop.ai/install/cli | sh';
  }
  return `export PRELOOP_URL=${shellQuote(origin)} && curl -fsSL "$PRELOOP_URL/install/cli" | sh`;
}
