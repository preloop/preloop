const REDACTED_REASON =
  'Call arguments were redacted, so they can’t be used to create a rule.';

/** Explain why the stored arguments cannot seed a rule, before stripping metadata. */
export function ruleArgumentIssue(
  args: Record<string, unknown> | null | undefined,
  context?: {
    reference_only?: boolean;
    tool_args_redacted?: boolean;
    has_held_content?: boolean;
  } | null
): string | null {
  if (context?.reference_only || args?._preloop_reference)
    return 'Only a reference to this call was stored. A rule needs the original arguments.';
  if (context?.tool_args_redacted) return REDACTED_REASON;
  if (
    !args ||
    typeof args !== 'object' ||
    Array.isArray(args) ||
    context?.has_held_content ||
    '_preloop_sealed_args' in args ||
    '_preloop_policy_held_args' in args
  )
    return 'The original call arguments are unavailable for rule creation.';

  // Older records predate the storage flag. Their redaction tokens can
  // occur inside a longer string, including inside nested argument values.
  const stored = JSON.stringify(args);
  if (
    stored.includes('[REDACTED]') ||
    stored.includes('[REDACTED:') ||
    stored.includes('***REDACTED***')
  )
    return REDACTED_REASON;
  return null;
}
