import { shellQuote } from './shell';

/**
 * The command that installs the CLI and connects it to this instance.
 *
 * The installer always comes from preloop.ai. Off preloop.ai the command sets
 * `PRELOOP_URL`, so the installer signs in to this instance and installs the
 * CLI version this instance accepts.
 */
export function cliInstallCommand(
  origin = window.location.origin,
  agent?: string
): string {
  const env = [
    ...(origin === 'https://preloop.ai'
      ? []
      : [`PRELOOP_URL=${shellQuote(origin)}`]),
    ...(agent ? [`PRELOOP_ONBOARD_AGENT=${shellQuote(agent)}`] : []),
  ];
  return `curl -fsSL https://preloop.ai/install/cli | ${[...env, 'sh'].join(' ')}`;
}

export function clearOnboardingStep(): void {
  const url = new URL(window.location.href);
  if (!url.searchParams.has('onboard')) return;
  url.searchParams.delete('onboard');
  history.replaceState(history.state, '', url);
}
