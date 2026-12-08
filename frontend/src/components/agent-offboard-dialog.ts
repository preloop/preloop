import { html, nothing, render } from 'lit';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import { getAgentOffboardFlows } from '../api';
import { AGENT_LIFECYCLE_WORDING } from '../actions/agent-actions';
import type {
  ManagedAgentUpdateRequest,
  OffboardFlowPlan,
  OffboardTarget,
} from '../types';
import { confirmDialog, showToast } from './confirm-dialog';

export async function confirmAgentOffboard(
  agentId: string,
  name: string
): Promise<ManagedAgentUpdateRequest | null> {
  try {
    return await confirmOffboardPlan(
      name,
      await getAgentOffboardFlows(agentId),
      (cursor) => getAgentOffboardFlows(agentId, cursor)
    );
  } catch (error) {
    showToast(
      error instanceof Error ? error.message : 'Could not load affected flows.',
      'danger'
    );
    return null;
  }
}

export async function confirmOffboardPlan(
  name: string,
  plan: OffboardFlowPlan,
  loadAgentPage?: (cursor: string) => Promise<OffboardFlowPlan>
): Promise<ManagedAgentUpdateRequest | null> {
  const content = document.createElement('div');
  const selection: { action: 'keep' | 'disable' | 'retarget' } = {
    action: 'keep',
  };
  const usesAgent = plan.flows.some((flow) => flow.uses_agent);
  const usesModel = plan.flows.some((flow) => flow.uses_model);
  const agents = [...plan.agents];
  let agentCursor = plan.next_agent_cursor;
  let loading = false;
  async function loadMore(): Promise<void> {
    if (!loadAgentPage || !agentCursor || loading) return;
    loading = true;
    draw();
    try {
      const page = await loadAgentPage(agentCursor);
      agents.push(...page.agents);
      agentCursor = page.next_agent_cursor;
    } catch (error) {
      showToast(
        error instanceof Error
          ? error.message
          : 'Could not load replacement agents.',
        'danger'
      );
    } finally {
      loading = false;
      draw();
    }
  }
  const targets = {
    agent_id: plan.agents[0]?.id,
    model_id: plan.models[0]?.id,
  };
  const canRetarget =
    (!usesAgent || plan.agents.length > 0) &&
    (!usesModel || plan.models.length > 0);
  const selectTarget = (
    key: keyof typeof targets,
    label: string,
    options: OffboardTarget[]
  ) =>
    html` <sl-select
      label=${label}
      .value=${targets[key]}
      @sl-change=${(event: Event) => {
        targets[key] = (event.target as HTMLSelectElement).value;
      }}
    >
      ${options.map((target) => html`<sl-option value=${target.id}>${target.name}</sl-option>`)}
    </sl-select>`;
  function draw(): void {
    render(
      html`
        <p><strong>Affected flows</strong></p>
        <ul>
          ${plan.flows.map((flow) => html`<li>${flow.name} · ${flow.is_enabled ? 'Enabled' : 'Disabled'}</li>`)}
        </ul>
        ${plan.hidden_flows ? html`<p>${plan.hidden_flows} additional affected flows are outside your visibility.</p>` : nothing}
        ${usesAgent ? html`<p>Flows targeting this machine need another connected agent to run after offboarding.</p>` : nothing}
        <sl-select
          label="When offboarding"
          .value=${selection.action}
          @sl-change=${(event: Event) => {
            selection.action = (event.target as HTMLSelectElement)
              .value as typeof selection.action;
            draw();
          }}
        >
          <sl-option value="keep"
            >Keep server-side models and credential</sl-option
          >
          <sl-option value="disable" ?disabled=${!plan.can_edit}
            >Disable affected flows</sl-option
          >
          <sl-option
            value="retarget"
            ?disabled=${!plan.can_edit || !canRetarget}
            >Retarget affected flows</sl-option
          >
        </sl-select>
        ${selection.action === 'retarget' && usesAgent ? selectTarget('agent_id', 'Replacement agent', agents) : nothing}
        ${
          selection.action === 'retarget' &&
          usesAgent &&
          agentCursor &&
          loadAgentPage
            ? html`<sl-button
                data-testid="more-agents"
                ?loading=${loading}
                @click=${loadMore}
                >Load more agents</sl-button
              >`
            : nothing
        }
        ${selection.action === 'retarget' && usesModel ? selectTarget('model_id', 'Replacement model', plan.models) : nothing}
      `,
      content
    );
  }
  if (plan.flows.length || plan.hidden_flows) draw();
  const confirmed = await confirmDialog({
    title: 'Decommission agent',
    message: `Decommission ${name}?`,
    detail:
      AGENT_LIFECYCLE_WORDING.decommission.detail +
      (plan.handback_pending
        ? ' A previous hand-back has already sealed this login. Finish recovery on the enrolled machine with --remove-model yes.'
        : ''),
    content,
    confirmLabel: 'Decommission',
    variant: 'danger',
  });
  if (!confirmed) return null;
  const payload: ManagedAgentUpdateRequest = {
    lifecycle_action: 'decommission',
  };
  if (selection.action !== 'keep') {
    payload.offboard_flows = {
      action: selection.action,
      flow_ids: plan.flows.map((flow) => flow.id),
      ...(selection.action === 'retarget' ? targets : {}),
    };
  }
  return payload;
}
