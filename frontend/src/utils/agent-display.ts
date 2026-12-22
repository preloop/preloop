import { html, type TemplateResult } from 'lit';
import type { ManagedAgentSummary, RuntimeSessionSummary } from '../types';
import { getAgentKindPresentation } from './agent-kinds';
import { needsAgentSetup } from './agent-setup';
import { agentStateChip } from './agent-status';

/**
 * Does a runtime session belong to this managed agent?
 *
 * Sessions reference an agent through the runtime principal or the session
 * source, and long-lived agents suffix those ids per run (`<base>:2`,
 * `<base>-cli`), so prefix matches count too. Shared by the Overview's active
 * agents card and the attention rules.
 */
export function sessionBelongsToAgent(
  session: Pick<
    RuntimeSessionSummary,
    'runtime_principal_id' | 'session_source_id'
  >,
  agent: Pick<ManagedAgentSummary, 'id' | 'session_source_id'>
): boolean {
  const base = agent.session_source_id;
  const candidates = [
    session.runtime_principal_id,
    session.session_source_id,
  ].filter((value): value is string => Boolean(value));
  return candidates.some(
    (id) =>
      id === base ||
      id === agent.id ||
      (Boolean(base) &&
        (id.startsWith(`${base}:`) || id.startsWith(`${base}-`)))
  );
}

export function getAgentSourceLabel(
  sourceType: string | null | undefined
): string {
  return getAgentKindPresentation(sourceType)?.label || sourceType || 'Unknown';
}

/**
 * Lifecycle first, then the one agent state (Working, Needs approval, Your
 * turn, Idle, Ended). "Active now" is recency, not work: it lives only in
 * the Last seen column.
 */
export function getAgentLifecycleVariant(agent: ManagedAgentSummary): string {
  if (agent.lifecycle_state === 'decommissioned') return 'danger';
  if (agent.lifecycle_state === 'suspended') return 'warning';
  return agentStateChip(agent).variant;
}

export function getAgentLifecycleLabel(agent: ManagedAgentSummary): string {
  if (agent.lifecycle_state === 'decommissioned') return 'Decommissioned';
  if (agent.lifecycle_state === 'suspended') return 'Paused';
  return agentStateChip(agent).label;
}

/**
 * Spelled out on every Remove confirmation, on the list and on the detail
 * page: removing an agent revokes its credentials, which is not obvious from
 * the word "remove" alone.
 */
export const REMOVE_AGENT_CONSEQUENCE =
  "Removal revokes this agent's Preloop credentials and deletes its enrollment history. Past sessions and activity remain. Subscription models stay in Preloop. Flows that use them may need another agent binding. To restore the local login and disconnect the machine, run `preloop agents offboard` there before removal.";

/**
 * Onboarding left a pending setup: the agent's config file could not be
 * written, and the user applies the change by hand.
 */
export const WAITING_FOR_LOCAL_CONFIG = 'waiting_for_local_config';
export const WAITING_FOR_LOCAL_CONFIG_LABEL = 'Waiting for local configuration';

export interface AgentStatusChip {
  label: string;
  variant: 'success' | 'neutral' | 'warning' | 'danger';
  /** Render as an outlined chip rather than a solid one. */
  outline?: boolean;
  /** Explains a neutral partial-onboarding chip; absent otherwise. */
  tooltip?: string;
}

/**
 * Partial onboarding is a configuration, not a fault.
 *
 * An agent that only speaks MCP through the tool firewall, or only calls
 * models through the gateway, is doing exactly what its operator set up: it
 * is neutral, with a tooltip that says which plane is in use. Only
 * `incomplete` (nothing was ever configured) is amber, because that agent is
 * not connected to anything.
 */
export const ORGANIZATION_MANAGED = {
  label: 'Organization managed',
  tooltip:
    'This device reported inventory through Claude organization settings. MCP sign-in, model routing and Agent Control are separate.',
};

const PARTIAL_ONBOARDING_CHIPS: Record<
  string,
  { label: string; tooltip: string }
> = {
  organization_managed: ORGANIZATION_MANAGED,
  mcp_proxy_only: {
    label: 'MCP only',
    tooltip: 'Tool firewall configured, model gateway not used',
  },
  gateway_only: {
    label: 'Gateway only',
    tooltip: 'Model gateway configured, tool firewall not used',
  },
};

export const OWN_MODEL_LOGIN_LABEL = 'Own model login';

/**
 * The single status taxonomy for an agent, shared by the agents list rows,
 * the agent cards, the canvas nodes and the agent detail header so the same
 * agent never reads as two different things in two places.
 *
 * Conditions are evaluated in order and the first match wins: lifecycle beats
 * health, health beats activity. Amber means "you have something to fix",
 * green means "working right now", neutral means "nothing to do". Being idle
 * for a long time is never amber: plenty of agents run once a quarter.
 */
export function getAgentStatusChip(
  agent: ManagedAgentSummary
): AgentStatusChip {
  if (agent.lifecycle_state === 'decommissioned') {
    return { label: 'Decommissioned', variant: 'neutral' };
  }
  if (agent.lifecycle_state === 'suspended') {
    return { label: 'Paused', variant: 'neutral' };
  }
  // The CLI could not write the agent's config, so the user has a change to
  // apply by hand: nothing is routed through Preloop until they do.
  if (agent.onboarding_state === WAITING_FOR_LOCAL_CONFIG) {
    return {
      label: WAITING_FOR_LOCAL_CONFIG_LABEL,
      variant: 'warning',
      tooltip: 'Onboarding is not finished until the config change is applied',
    };
  }
  if (agent.live_validation_status === 'failed') {
    return { label: 'Live check failed', variant: 'warning' };
  }
  if (needsAgentSetup(agent)) {
    return { label: 'Not connected', variant: 'warning' };
  }
  // Model routing turned off at onboarding is the operator's choice: the
  // agent keeps its own model login (a Claude subscription, say). "MCP only"
  // read as if routing were missing.
  if (
    agent.onboarding_state === 'mcp_proxy_only' &&
    agent.model_routing_disabled
  ) {
    return {
      label: OWN_MODEL_LOGIN_LABEL,
      variant: 'neutral',
      tooltip:
        "Model routing turned off at onboarding: tool calls go through Preloop, model calls use the agent's own login or key",
    };
  }
  const partial = PARTIAL_ONBOARDING_CHIPS[agent.onboarding_state];
  if (partial) {
    return {
      label: partial.label,
      variant: 'neutral',
      tooltip: partial.tooltip,
    };
  }
  return agentStateChip(agent);
}

/**
 * Tags in the reserved `identity.*` namespace are written by the server
 * (re-keying records `identity.previous_ids=...`). They are bookkeeping, not
 * operator labels, so they stay out of the default chip rows and out of the
 * tag editor — while still being preserved on save.
 */
export function isSystemAgentTag(key: string): boolean {
  return key.startsWith('identity.');
}

/** Operator-authored tags, i.e. everything outside the system namespaces. */
export function getVisibleAgentTags(
  tags: Record<string, string> | null | undefined
): [string, string][] {
  return Object.entries(tags || {}).filter(([key]) => !isSystemAgentTag(key));
}

/** Server-owned tags that must survive an operator tag edit. */
export function getSystemAgentTags(
  tags: Record<string, string> | null | undefined
): Record<string, string> {
  return Object.fromEntries(
    Object.entries(tags || {}).filter(([key]) => isSystemAgentTag(key))
  );
}

export function renderAgentIdentityBadges(
  agent: ManagedAgentSummary
): TemplateResult {
  const tags = getVisibleAgentTags(agent.tags);
  // The state is a chip (a tint); the owner and the operator's tags are
  // labels, so they get the boxless `tag-chip` treatment: an icon, the word,
  // meta colour. A solid pill per tag turned an agent row into a paint chart.
  return html`
    <div class="agent-identity-badges">
      <sl-badge class="chip" variant="${getAgentLifecycleVariant(agent)}" pill>
        ${getAgentLifecycleLabel(agent)}
      </sl-badge>
      ${
        agent.owner_username
          ? html`<sl-badge
              class="tag-chip"
              variant="neutral"
              pill
              title="Owner"
            >
              <sl-icon name="person"></sl-icon>${agent.owner_username}</sl-badge
            >`
          : null
      }
      ${tags.map(
        ([key, value]) => html`
          <sl-badge class="tag-chip" variant="neutral" pill>
            <sl-icon name="tag"></sl-icon>${key}${
              value && value !== 'true'
                ? html`<span class="tag-chip-value">=${value}</span>`
                : ''
            }
          </sl-badge>
        `
      )}
    </div>
  `;
}
