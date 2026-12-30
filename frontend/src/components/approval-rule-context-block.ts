import { windowDuration } from './answer-window';
import { visibleLine, visibleText } from '../utils/visible-text';
import { consoleHref } from '../console-route-aliases';
import { LitElement, html, css, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import type { ApprovalRuleContext } from '../types';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/tag/tag.js';

/**
 * "Why this needs approval": the policy rule that gated a tool call.
 *
 * The problem it solves: an approver used to see the tool name and the
 * argument values but not which rule fired, so a call sitting exactly on a
 * threshold looked identical to one in the middle of a band, and a
 * mis-scoped rule was invisible at the one moment someone could catch it.
 *
 * It reports what matched and nothing more. There is no risk score here and
 * no recommendation: an expression evaluated true, that is the whole claim.
 *
 * Renders nothing when there is no rule context. Approvals raised without
 * rule evaluation (the `request_approval` builtin) and rows created before
 * the field existed legitimately have none, and inventing an explanation for
 * them would be worse than showing none.
 */

/**
 * A stored rule's database id. It means nothing to an approver, so it is not
 * shown; a model I/O rule id is a name the author chose and is shown.
 */
const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

@customElement('approval-rule-context-block')
export class ApprovalRuleContextBlock extends LitElement {
  /** The snapshot taken when the approval was created. */
  @property({ type: Object })
  ruleContext: ApprovalRuleContext | null = null;

  /** The recorded approval requirement was resolved automatically. */
  @property({ type: Boolean })
  autoApproved = false;

  /**
   * Compact mode for list rows and other tight surfaces: rule name only, no
   * expression. A clipped expression reads as a different rule, so it is
   * omitted rather than truncated.
   */
  @property({ type: Boolean })
  compact = false;

  /**
   * The tool this approval is for, used to narrow the Tools page when the
   * reviewer follows the link. There is no per-tool route to deep-link to
   * yet, so the next best thing is to not make them scroll a catalogue.
   */
  @property({ type: String })
  toolName: string | null = null;

  static styles = css`
    :host {
      display: block;
    }

    .rule-block {
      background: var(--sl-color-neutral-50);
      border: 1px solid var(--sl-color-neutral-200);
      border-left: 3px solid var(--sl-color-primary-500);
      border-radius: var(--sl-border-radius-medium);
      padding: 0.875rem 1rem;
    }

    .rule-heading {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      font-weight: 600;
      font-size: 0.9rem;
      color: var(--sl-color-neutral-900);
      margin-bottom: 0.5rem;
    }

    .rule-name {
      font-weight: 600;
      color: var(--sl-color-neutral-900);
    }

    .rule-details > summary {
      cursor: pointer;
      color: var(--console-meta-color, var(--sl-color-neutral-600));
      font-size: var(--console-text-meta, 13px);
      margin-top: var(--sl-spacing-2x-small);
    }
    .rule-expression {
      font-family: var(--sl-font-mono);
      font-size: 0.8125rem;
      background: var(--sl-color-neutral-0);
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: var(--sl-border-radius-small);
      padding: 0.5rem 0.625rem;
      margin-top: 0.5rem;
      overflow-x: auto;
      white-space: pre-wrap;
      word-break: break-word;
      color: var(--sl-color-neutral-900);
    }

    .rule-meta {
      display: flex;
      flex-wrap: wrap;
      gap: 0.375rem;
      margin-top: 0.5rem;
    }

    .rule-explanation {
      font-size: 0.85rem;
      color: var(--sl-color-neutral-700);
      line-height: 1.5;
    }

    .rule-link {
      display: inline-block;
      margin-top: 0.625rem;
      font-size: 0.8125rem;
      color: var(--sl-color-primary-700);
    }

    .compact {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      font-size: 0.8125rem;
      color: var(--sl-color-neutral-700);
    }

    .compact sl-icon {
      color: var(--sl-color-primary-600);
    }
  `;

  /**
   * An expression worth printing under the name.
   *
   * Unnamed rules are recorded with their expression as the name, and
   * printing "args.amount >= 100" as the heading and again in the mono block
   * underneath reads as two facts when it is one. The compact variant
   * already makes the same test against the rule id.
   */
  private get hasExpression(): boolean {
    const context = this.ruleContext;
    return Boolean(
      context?.expression && context.expression !== context.rule_name
    );
  }

  /** Tools page, narrowed to this tool when we know which one it is. */
  private get toolsHref(): string {
    return this.toolName
      ? `/console/tools#tool=${encodeURIComponent(this.toolName)}`
      : '/console/tools';
  }

  private detectorHint(context: ApprovalRuleContext): string {
    const summary = context.detector_summary;
    if (!summary) {
      return '';
    }
    const parts: string[] = [];
    if (summary['pii.found']) {
      parts.push('PII');
    }
    if (typeof summary['injection.score'] === 'number') {
      parts.push(`injection ${summary['injection.score']}`);
    }
    if (summary['moderation.flagged']) {
      parts.push('Content moderation flagged this request');
    }
    return parts.join(', ');
  }

  private renderCompact(context: ApprovalRuleContext) {
    const detectorHint = this.detectorHint(context);
    const title = [context.expression, detectorHint]
      .filter(Boolean)
      .join(' · ');
    return html`
      <span class="compact" title=${title}>
        <sl-icon name="funnel"></sl-icon>
        <span
          >${context.rule_name}${detectorHint ? ` · ${detectorHint}` : ''}</span
        >
      </span>
    `;
  }

  render() {
    const context = this.ruleContext;
    const names: Record<string, string> = {
      account: 'account setting',
      workflow: 'approval route',
      flow: 'flow',
      default: 'built-in default',
      tool_argument: 'extended by the agent',
      desktop: 'desktop view',
      plan: 'plan validity',
      live_call: 'live call',
    };
    const window =
      context?.answer_window_seconds && !this.compact
        ? html`<p>
            Time to answer · ${windowDuration(context.answer_window_seconds)}
            (${names[context.answer_window_source ?? ''] ?? 'request'}).
            ${context.answer_window_reason ?? ''}
          </p>`
        : nothing;
    if (!context?.rule_name) return window;

    if (this.compact) {
      return this.renderCompact(context);
    }

    const referenced = context.referenced_args ?? [];
    const alsoMatched = context.also_matched_rule_ids ?? [];

    return html`
      ${window}
      <div class="rule-block" part="block">
        <div class="rule-heading">
          <sl-icon name="funnel"></sl-icon>
          <span
            >${this.autoApproved ? 'Why approval was requested' : 'Why this needs approval'}</span
          >
        </div>

        <div class="rule-name">${context.rule_name}</div>
        ${
          context.rule_id && !UUID_RE.test(context.rule_id)
            ? html`<div class="rule-explanation">
                Rule id: ${context.rule_id}
              </div>`
            : nothing
        }
        ${
          this.autoApproved && context.source === 'agent_permission_hook'
            ? html`<div class="rule-explanation">
                The agent's permission hook requested review. No Preloop access
                rule matched this call.
              </div>`
            : context.explanation
              ? html`<div class="rule-explanation">
                  ${visibleText(context.explanation)}
                </div>`
              : nothing
        }
        ${
          this.detectorHint(context)
            ? html`<div class="rule-explanation">
                ${this.detectorHint(context)}
              </div>`
            : nothing
        }
        ${
          this.hasExpression ||
          referenced.length > 0 ||
          alsoMatched.length > 0 ||
          context.priority !== undefined
            ? html`<details class="rule-details">
                <summary>Exact rule</summary>
                ${this.renderRuleDetails(context, referenced, alsoMatched)}
              </details>`
            : nothing
        }
        ${
          context.source === 'model_io_rule'
            ? html`<a class="rule-link" href=${consoleHref('/console/policies')}
                >Review this rule in Rules</a
              >`
            : context.tool_configuration_id
              ? html`<a class="rule-link" href=${this.toolsHref}
                  >Review this rule in Tools</a
                >`
              : nothing
        }
      </div>
    `;
  }

  /**
   * The condition and its evaluation facts. The rule's name above says
   * what it is for; this is what a person opens to check the exact match.
   */
  private renderRuleDetails(
    context: ApprovalRuleContext,
    referenced: string[],
    alsoMatched: string[]
  ) {
    // On one line with its tags below: the block keeps white space.
    const expression = visibleText(context.expression ?? '');
    return html`
      ${
        this.hasExpression
          ? html`<div class="rule-expression">${expression}</div>`
          : nothing
      }
      ${
        referenced.length > 0 ||
        alsoMatched.length > 0 ||
        context.priority !== undefined
          ? html`
              <div class="rule-meta">
                ${
                  context.priority !== undefined
                    ? html`<sl-tag size="small" variant="neutral"
                        >Priority ${context.priority}</sl-tag
                      >`
                    : nothing
                }
                ${referenced.map(
                  (name) =>
                    html`<sl-tag size="small" variant="primary"
                      >Checks ${visibleLine(name)}</sl-tag
                    >`
                )}
                ${
                  alsoMatched.length > 0
                    ? html`<sl-tag size="small" variant="warning"
                        >${alsoMatched.length} lower-priority
                        ${alsoMatched.length === 1 ? 'rule' : 'rules'} also
                        matched</sl-tag
                      >`
                    : nothing
                }
              </div>
            `
          : nothing
      }
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'approval-rule-context-block': ApprovalRuleContextBlock;
  }
}
