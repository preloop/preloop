import { css, html, nothing, type TemplateResult } from 'lit';
import type { RunPresetSlug, RunPresetTarget } from '../api';
import { workRequest } from '../views/authed/tracker-work-data';
import { statusBadge, type StatusTone } from '../utils/status-badge';
import { OUTCOME_WORD, type PreviewOutcome } from './effective-access-preview';

export interface TrackerPreview {
  revision: string;
  authorization: string | null;
  flows: string[] | null;
  saved_includes: number;
  saved_excludes: number;
  saved_organizations: number;
  project: string | null;
  samples: { saved: boolean | null; proposed: boolean }[];
}

export interface PresetPreview {
  revision: string;
  mode: 'create' | 'run' | 'disabled';
  flow_id: string | null;
  flow_name: string;
  target: string;
  sign_in: string;
  runner: string;
  model: string;
  model_missing: boolean;
  authorization: string | null;
  samples: {
    action: string;
    outcome: PreviewOutcome;
    rule: string;
    workflow?: string;
  }[];
}

/** Bind each target to the tracker where the person selected it. */
export async function previewPreset(
  preset_slug: RunPresetSlug,
  targets: RunPresetTarget[],
  trackers: string[],
  signal: AbortSignal
): Promise<PresetPreview> {
  const bound = targets.map((target, i) => ({
    ...target,
    tracker_id: trackers[i],
  }));
  const result = await workRequest<PresetPreview>(
    '/work/trackers/preset-preview',
    signal,
    {
      preset_slug,
      ...(bound.length === 1 ? { target: bound[0] } : { targets: bound }),
      confirm_create: false,
    }
  );
  if (!result.revision || !result.samples?.length || !result.flow_name)
    throw Error('Preview unavailable');
  return result;
}

export const previewStyles = css`
  .scope-check {
    display: grid;
    gap: var(--sl-spacing-small);
    grid-template-columns: minmax(0, 1fr);
    color: var(--console-body-color);
    font-size: var(--console-text-body);
    line-height: 1.5;
    overflow-wrap: anywhere;
  }
  .scope-check summary {
    color: var(--console-link-color);
    cursor: pointer;
  }
  .scope-check small {
    display: block;
    font-size: var(--console-text-meta);
    color: var(--console-meta-color);
  }
  .scope-check .sample {
    border-top: 1px solid var(--console-hairline);
    padding-top: var(--sl-spacing-small);
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: baseline;
    gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
  }
  .sample small {
    grid-column: 1 / -1;
  }
  .sample strong {
    font-weight: var(--sl-font-weight-semibold);
  }
  .scope-check sl-badge {
    white-space: nowrap;
  }
`;

const tones: Record<PreviewOutcome, StatusTone> = {
  blocked: 'danger',
  approval_required: 'warning',
  indeterminate: 'neutral',
  allowed: 'success',
};

export function sampleRow(
  action: string,
  outcome: PreviewOutcome,
  detail: string
): TemplateResult {
  return html`<div class="sample">
    <strong>${action}</strong>
    ${statusBadge(OUTCOME_WORD[outcome], tones[outcome])}
    <small>${detail}</small>
  </div>`;
}

export function presetEvidence(
  preview: PresetPreview,
  batch = false
): TemplateResult {
  const state = preview.authorization;
  return html`<section class="scope-check">
    <strong>What this allows</strong>
    <div>
      ${preview.flow_name} ·
      ${batch ? 'Example from this selection · ' : ''}${preview.target}
      <small>Runner · ${preview.runner} · Model · ${preview.model}</small>
    </div>
    ${preview.mode === 'disabled' ? html`<small>This flow is disabled.</small>` : nothing}
    <small
      >Preloop rules for
      ${preview.mode === 'create' ? 'the proposed flow' : 'this flow'} · Sample
      calls</small
    >
    ${preview.samples.map((item) =>
      sampleRow(
        item.action,
        item.outcome,
        item.rule +
          (item.outcome === 'approval_required'
            ? item.workflow
              ? ' · Asks ' + item.workflow
              : ' · Approvers unknown'
            : '')
      )
    )}
    <div>
      <strong>Tracker sign-in · ${preview.sign_in}</strong>
      <small
        >${
          state && state !== 'connected'
            ? state === 'unavailable'
              ? 'Managed sign-in unavailable. Ask an admin to enable the provider.'
              : 'Reconnect this tracker before running.'
            : 'Provider access · Cannot tell yet. The provider checks reading and posting separately at run time.'
        }</small
      >
    </div>
    ${preview.mode === 'create' ? html`<small>Flow-specific rules can be checked once the flow exists.</small>` : nothing}
  </section>`;
}
