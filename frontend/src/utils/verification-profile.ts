export interface VerificationCommand {
  id: string;
  command: string;
  reason: string;
  scope: string;
  timeout_seconds: number;
}

export interface VerificationRule {
  id: string;
  description: string;
  path_globs: string[];
  commands: VerificationCommand[];
}

export interface VerificationProfile {
  profile_id: string;
  version: 'v1';
  description: string;
  strip_trailing_whitespace: boolean;
  always: VerificationCommand[];
  rules: VerificationRule[];
  unknown_default: VerificationCommand[];
}

/** Keep the command editor aligned with the verifier's union-by-ID selection. */
export function profileError(profile: VerificationProfile): string {
  if (!profile.profile_id.trim()) return 'Enter a profile ID.';
  if (!profile.unknown_default.length) {
    return 'Add at least one check for unmatched paths.';
  }
  const ids = new Set<string>();
  for (const rule of profile.rules) {
    if (!rule.id.trim()) return 'Enter an ID for each path rule.';
    if (ids.has(rule.id)) return `Duplicate path rule ID “${rule.id}”.`;
    ids.add(rule.id);
    if (
      !rule.path_globs.length ||
      rule.path_globs.some((path) => !path.trim())
    ) {
      return `Enter a path pattern for “${rule.id}”.`;
    }
  }
  const commands = new Map<string, VerificationCommand>();
  for (const check of [
    ...profile.always,
    ...profile.rules.flatMap((rule) => rule.commands),
    ...profile.unknown_default,
  ]) {
    if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$/.test(check.id)) {
      return 'Check IDs must start with a letter or digit and use at most 120 letters, digits, dots, underscores or hyphens.';
    }
    if (
      !check.command.trim() ||
      check.command.includes('\0') ||
      new TextEncoder().encode(check.command).length > 16384
    ) {
      return `Enter a command of at most 16,384 bytes without null characters for “${check.id}”.`;
    }
    if (!check.reason.trim()) return `Enter a reason for “${check.id}”.`;
    if (
      !Number.isInteger(check.timeout_seconds) ||
      check.timeout_seconds < 1 ||
      check.timeout_seconds > 3600
    ) {
      return `Set the timeout for “${check.id}” to a whole number from 1 to 3600 seconds.`;
    }
    const prior = commands.get(check.id);
    if (
      prior &&
      (prior.command !== check.command ||
        prior.reason !== check.reason ||
        prior.scope !== check.scope ||
        prior.timeout_seconds !== check.timeout_seconds)
    ) {
      return `Checks sharing the ID “${check.id}” must have identical settings.`;
    }
    commands.set(check.id, check);
  }
  return '';
}
