import type { GitCloneConfig } from '../types';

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

/** The presets' placeholder: it refuses every code change until replaced. */
export const PROFILE_REQUIRED_CHECK = 'repository-profile-required';

export type VerificationPolicy = NonNullable<GitCloneConfig['verification']>;

/** What someone decided about checking the repository's code. */
export type CheckChoice = { command: string } | { docsOnly: true };

/** Whether a flow still has the placeholder instead of the repository's checks. */
export function needsRepositoryChecks(config?: GitCloneConfig | null): boolean {
  const policy = config?.enabled ? config.verification : undefined;
  return (
    policy?.mode === 'gate' &&
    policy.profile.unknown_default.some(
      (check) => check.id === PROFILE_REQUIRED_CHECK
    )
  );
}

/** Apply a decision to the preset's own policy, never to an earlier decision. */
export function withCheckChoice(
  policy: VerificationPolicy,
  choice: CheckChoice
): VerificationPolicy {
  if ('docsOnly' in choice) return { ...policy, docs_only: true };
  return {
    ...policy,
    docs_only: false,
    profile: {
      ...policy.profile,
      unknown_default: policy.profile.unknown_default.map((check) =>
        check.id === PROFILE_REQUIRED_CHECK
          ? {
              id: 'repository-checks',
              command: choice.command.trim(),
              reason: 'Test or lint command chosen when the flow was created.',
              scope: 'unknown',
              timeout_seconds: 900,
            }
          : check
      ),
    },
  };
}

/** Whether a run stopped because its flow still has the placeholder check. */
export function blockedByMissingProfile(run: {
  failure_category?: string | null;
  error_message?: string | null;
}): boolean {
  return (
    ['verification_failed', 'verification_blocked'].includes(
      run.failure_category ?? ''
    ) &&
    /repository-profile-required|repository verification profile is required/i.test(
      run.error_message ?? ''
    )
  );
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
