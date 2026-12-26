/**
 * What a flow offers, by enabled state.
 *
 * The list called the same two actions `run-now` and `edit`; the flow page
 * called them `test-run` and `edit-flow`, so nothing could line them up and
 * the flow page could not delete the flow it was showing. One declaration,
 * one set of ids.
 */
import type { ResourceAction } from '../components/resource-actions';
import { defineActions, type ActionContext } from './registry';

/** The little a flow action needs to know, from a list row or a full flow. */
export interface FlowActionResource {
  id: string;
  name?: string;
  agent_type?: string;
  trigger_event_source?: string | null;
  /** False means paused: the flow exists but no trigger starts it. */
  is_enabled: boolean;
  /**
   * True for a read-only review flow, which only its restricted CI identity
   * may start. The server refuses a person's trigger with 409, so Run now is
   * shown disabled with the reason instead of failing on click.
   */
  ci_only?: boolean;
  /**
   * When the flow was retired: nothing starts it, manual runs included, and
   * its history stays. Restore returns it paused.
   */
  retired_at?: string | null;
}

/** A retired flow is only ever restored; every start path refuses it. */
export function isRetiredFlow(flow: Pick<FlowActionResource, 'retired_at'>) {
  return !!flow.retired_at;
}

/** Why Run now is disabled on a read-only review flow; matches the API 409. */
export function ciOnlyRunTooltip(flowId: string): string {
  return `Read-only review runs only from its CI identity: POST /api/v1/flows/${flowId}/trigger with pr_number and head_sha`;
}

export interface FlowActionContext extends ActionContext {
  /** True while a call for this flow is in flight. */
  busy?: boolean;
  /** Offered on a list row, where the flow page is somewhere else. */
  includeOpen?: boolean;
  onRun?: (flow: FlowActionResource) => void;
  onToggleEnabled?: (flow: FlowActionResource) => void;
  onDelete?: (flow: FlowActionResource) => void;
  /** Offered only where retirement is wired (the new console). */
  onRetire?: (flow: FlowActionResource) => void;
  onRestore?: (flow: FlowActionResource) => void;
  /** The flow page edits in place; the list links to the page in edit mode. */
  onEdit?: (flow: FlowActionResource) => void;
}

export function manualStartAllowed(
  flow: Pick<FlowActionResource, 'agent_type' | 'trigger_event_source'>
): boolean {
  return (
    flow.agent_type !== 'mcp_code' || flow.trigger_event_source === 'manual'
  );
}

export function flowDetailUrl(
  flow: Pick<FlowActionResource, 'id' | 'agent_type'>
): string {
  const page = flow.agent_type === 'mcp_code' ? 'code-flows' : 'flows';
  return `/console/${page}/${encodeURIComponent(flow.id)}`;
}

/**
 * The ids the flows bulk bar can run. Edit is a per-row link with an href
 * fallback, so it is always wired and would otherwise survive intersection
 * even though the bar has no handler for it.
 */
export const FLOW_BULK_ACTION_IDS: Record<
  string,
  'pause' | 'resume' | 'delete'
> = {
  pause: 'pause',
  resume: 'resume',
  delete: 'delete',
};

export function flowActions(
  flow: FlowActionResource,
  ctx: FlowActionContext = {}
): ResourceAction[] {
  const busy = ctx.busy === true;
  return defineActions(
    flow,
    [
      ctx.includeOpen
        ? {
            id: 'open',
            label: 'Open',
            icon: 'box-arrow-up-right',
            href: flowDetailUrl(flow),
          }
        : null,
      // Paused keeps Run now on screen, disabled: an operator who paused the
      // flow this morning should read why it cannot run, not hunt for a
      // button that quietly left.
      {
        id: 'run-now',
        label: 'Run now',
        icon: 'play-circle',
        variant: 'primary',
        loading: busy,
        disabled: busy,
        available: (item) =>
          item.is_enabled &&
          manualStartAllowed(item) &&
          !item.ci_only &&
          !isRetiredFlow(item),
        visibleWhenUnavailable: true,
        unavailableTooltip: isRetiredFlow(flow)
          ? 'Restore the flow before running it'
          : flow.ci_only
            ? ciOnlyRunTooltip(flow.id)
            : !manualStartAllowed(flow)
              ? 'Scheduled Code Mode flows run on their schedule'
              : flow.agent_type === 'mcp_code'
                ? 'Review and activate the version before running it'
                : 'Resume the flow before running it',
        onClick: ctx.onRun ? () => ctx.onRun!(flow) : undefined,
      },
      {
        id: 'edit',
        label: 'Edit',
        icon: 'pencil',
        available: (item) => !isRetiredFlow(item),
        href: ctx.onEdit ? undefined : `${flowDetailUrl(flow)}?edit=true`,
        onClick: ctx.onEdit ? () => ctx.onEdit!(flow) : undefined,
      },
      // Two ids, not one toggle: a bulk bar over a mixed selection can then
      // say honestly that neither Pause nor Resume suits all of them.
      {
        id: 'pause',
        label: 'Pause',
        icon: 'pause-circle',
        variant: 'default',
        loading: busy,
        available: (item) =>
          item.agent_type !== 'mcp_code' &&
          item.is_enabled &&
          !isRetiredFlow(item),
        onClick: ctx.onToggleEnabled
          ? () => ctx.onToggleEnabled!(flow)
          : undefined,
      },
      {
        id: 'resume',
        label: 'Resume',
        icon: 'play-circle',
        variant: 'success',
        loading: busy,
        available: (item) =>
          item.agent_type !== 'mcp_code' &&
          !item.is_enabled &&
          !isRetiredFlow(item),
        onClick: ctx.onToggleEnabled
          ? () => ctx.onToggleEnabled!(flow)
          : undefined,
      },
      // Retire keeps history and can be undone, so it sits above Delete,
      // which stays last.
      {
        id: 'retire',
        label: 'Retire',
        icon: 'archive',
        variant: 'default',
        loading: busy,
        separated: true,
        available: (item) => !isRetiredFlow(item),
        onClick: ctx.onRetire ? () => ctx.onRetire!(flow) : undefined,
      },
      {
        id: 'restore',
        label: 'Restore',
        icon: 'arrow-counterclockwise',
        variant: 'default',
        loading: busy,
        available: (item) => isRetiredFlow(item),
        onClick: ctx.onRestore ? () => ctx.onRestore!(flow) : undefined,
      },
      {
        id: 'delete',
        label: 'Delete',
        icon: 'trash',
        variant: 'danger',
        outline: true,
        separated: true,
        onClick: ctx.onDelete ? () => ctx.onDelete!(flow) : undefined,
      },
    ],
    ctx
  );
}
