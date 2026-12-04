/**
 * Reads the account's "Unapproved extensions" mode for the approval dialogs,
 * from the same stores Settings > Compliance uses.
 */
import { extensionMode, type ChangedContentMode } from './compliance-settings';
import { fleetAccess, getFleetRules } from './device-fleet-api';
import { getEnforcementPolicy } from './extension-enforcement-api';

/**
 * The mode, `runs` when Warn and Record cannot be told apart, null unknown.
 *
 * The policy and fleet access are read in parallel; the fleet rule is read
 * only when runtime denial is off and the fleet is visible.
 */
export async function loadExtensionMode(): Promise<ChangedContentMode> {
  const [policy, access] = await Promise.all([
    getEnforcementPolicy().catch(() => null),
    fleetAccess().catch(() => null),
  ]);
  if (!policy) return null;
  if (policy.options.deny_unapproved_at_runtime) return 'block';
  if (!access?.view) return 'runs';
  const rules = await getFleetRules().catch(() => null);
  if (!rules) return 'runs';
  return extensionMode(
    policy.options,
    rules.items.find((rule) => rule.rule === 'unapproved_extension')
  );
}
