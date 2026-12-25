type Change = { field: string; before: unknown; after: unknown };
export interface Proposal {
  digest: string;
  decided_at?: string;
  current_revision?: number;
  source_name?: string;
  source_revision?: number;
  can_apply?: boolean;
  samples?: import('../../components/what-this-allows').AccessSample[];
  flow_name: string;
  status: string;
  note: string | null;
  applied_revision: number | null;
  document: {
    flow_id?: string;
    proposer_flow_id?: string;
    proposer_execution_id?: string;
    access_changes?: Change[];
    base_revision: number;
    reason: string;
    expected_outcome: string;
    evaluation_window_days: number;
    diff: Change[];
    evidence: {
      execution_ids?: string[];
      metric?: string;
      value?: number | null;
      runs?: number;
      start?: string;
      end?: string;
    };
  };
}

export const format = (value: unknown) =>
  typeof value === 'string' ? value : JSON.stringify(value, null, 2);

export const fieldLabels: Record<string, string> = {
  prompt_template: 'Prompt',
  ai_model_id: 'Model',
  source_preset_id: 'Source preset',
  schedule: 'Schedule',
  interval_every: 'Interval count',
  timeout_seconds: 'Timeout (seconds)',
  trigger_event_source: 'Trigger source',
  trigger_event_types: 'Trigger events',
  allowed_mcp_tools: 'Allowed tools',
  max_budget: 'Maximum spend (USD)',
  max_iterations: 'Maximum iterations',
};
export const metricFormat = new Intl.NumberFormat(undefined, {
  maximumFractionDigits: 4,
});
