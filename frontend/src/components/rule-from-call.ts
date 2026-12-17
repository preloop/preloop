import { html, nothing } from 'lit';
import type { Tool } from './rule-matches';

export interface RuleSource {
  tool: Tool;
  outcome: string;
  can_save: boolean;
  can_propose?: boolean;
  agent_id?: string;
  rule_id?: string;
  workflow_id?: string;
  proposal_id?: string;
}

/** Never reconstruct a call from browser history, request arguments or a token. */
export function originalCase(id: string, source: RuleSource): unknown {
  return html`<div class="fields">
    <div>
      <small>Original case · ${source.outcome}</small>
      <h2>${source.tool.source_name} · ${source.tool.name}</h2>
      <a href=${'/console/approvals/' + encodeURIComponent(id)}
        >Open original case</a
      >
    </div>
    <p>
      Only future calls can change. The original decision stays unchanged and
      this call will not run again.
    </p>
    ${
      source.can_save
        ? html`<p>
            Start with this tool${source.agent_id ? ' and agent' : ''}. Choose
            the fields to compare. Private values have been left out.
          </p>`
        : source.can_propose
          ? html`<p>
              Propose a hold on future calls to this tool. An account admin will
              review the scope and choose a workflow. No arguments are sent.
            </p>`
          : html`<p>
              You cannot save a rule here. An account admin can review your
              access.
            </p>`
    }
    ${source.can_save && source.rule_id ? html`<small>The original decision recorded a rule. Check its current order before saving.</small>` : nothing}
  </div>`;
}
