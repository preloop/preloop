import { shellQuote } from './shell';

export function cliInstallCommand(
  origin = window.location.origin,
  agent?: string
): string {
  const shell = agent ? `PRELOOP_ONBOARD_AGENT=${shellQuote(agent)} sh` : 'sh';
  if (origin === 'https://preloop.ai') {
    return `curl -fsSL https://preloop.ai/install/cli | ${shell}`;
  }
  return `curl -fsSL ${shellQuote(`${origin}/install/cli`)} | ${shell}`;
}

export function clearOnboardingStep(): void {
  const url = new URL(window.location.href);
  if (!url.searchParams.has('onboard')) return;
  url.searchParams.delete('onboard');
  history.replaceState(history.state, '', url);
}
