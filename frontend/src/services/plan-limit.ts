/** Plans that lift a member limit, by the plan that reached it. */
const NEXT: Record<string, [name: string, next: string | undefined]> = {
  free: ['Free', 'Team'],
  // Pro is for one person too, so it never lifts this limit.
  pro: ['Pro', 'Team'],
  team: ['Team', 'Business'],
  business: ['Business', 'Enterprise'],
  enterprise: ['Enterprise', undefined],
};

/**
 * Say which plan limit refused a new member, and which plan lifts it.
 *
 * Returns undefined for any refusal that is not about the plan, so callers
 * keep their own message for those.
 */
export function memberLimitMessage(detail: unknown): string | undefined {
  if (!detail || typeof detail !== 'object') return;
  const { code, feature, plan_id, max_users } = detail as Record<
    string,
    unknown
  >;
  if (code === 'upgrade_required' && feature === 'rbac')
    return 'Your plan is for one person. The Team plan adds members and roles.';
  if (code !== 'seat_limit_reached') return;
  const [name, next] = NEXT[String(plan_id)] ?? [];
  const plan = name ? `The ${name} plan` : 'Your plan';
  const limit =
    typeof max_users === 'number' && max_users > 0
      ? `${plan} includes ${max_users} ${max_users === 1 ? 'person' : 'people'}, and ${max_users === 1 ? 'that place is' : 'all places are'} taken.`
      : `${plan} has no place left for another member.`;
  return next ? `${limit} The ${next} plan includes more.` : limit;
}

/** Direct existing subscriptions to switching. Only Free starts checkout. */
export function invitationLimit(
  detail: Record<string, unknown> | undefined,
  canBill: boolean
) {
  if (
    !detail ||
    (detail.code !== 'seat_limit_reached' && detail.required_plan !== 'team')
  )
    return;
  const trial =
    detail.required_plan === 'team' &&
    (!detail.plan_id || detail.plan_id === 'free') &&
    canBill;
  return {
    trial,
    message: !canBill
      ? 'Ask a billing manager to change plans or invite this person.'
      : trial
        ? 'Inviting teammates needs the Team plan'
        : (memberLimitMessage(detail) ?? 'Compare plans to invite teammates.'),
  };
}
