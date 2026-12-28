import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { Project } from '../types';

interface Draft {
  project_id: string;
  alias: string;
  kind: string;
  commit: string;
  path: string;
  roots: string;
  required: string;
}

interface Preview {
  selection: {
    primary: { slug: string };
    repositories: { slug: string; repository_id: string }[];
    proposal: { sources: { alias: string; commit: string }[] };
  };
  audience: string;
  route: { model: string; provider: string } | null;
  limits: { files: number; bytes: number; calls: number; result_bytes: number };
  blockers: string[];
}

function lines(value: string): string[] {
  return value
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
}

function source(draft: Draft) {
  return {
    ...draft,
    path: draft.kind === 'fixed' ? null : draft.path,
    roots: lines(draft.roots),
    required: lines(draft.required).map((value) => {
      const match = /^([^:]+):(\d+)-(\d+)$/.exec(value);
      return match
        ? { path: match[1], start: Number(match[2]), end: Number(match[3]) }
        : { path: value };
    }),
  };
}

/** A local proposal is never part of a save, clone or trigger payload. */
@customElement('repository-context-preview')
export class RepositoryContextPreview extends LitElement {
  @property() flowId = '';
  @property() primaryId = '';
  @property({ attribute: false }) projects: Project[] = [];
  @state() private drafts: Draft[] = [];
  @state() private manual = false;
  @state() private head = '';
  @state() private result?: Preview;
  @state() private error = '';
  @state() private pending = false;
  private generation = 0;

  static styles = css`
    :host {
      display: block;
      margin-block: var(--sl-spacing-medium);
    }
    .fields {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr));
      gap: var(--sl-spacing-medium);
      margin-block: 1rem;
    }
    section {
      border-top: 1px solid var(--sl-color-neutral-300);
      margin-block: 1rem;
      padding-top: 1rem;
    }
    p,
    li {
      line-height: 1.5;
      overflow-wrap: anywhere;
    }
    .actions {
      display: flex;
      flex-wrap: wrap;
      gap: 0.75rem;
    }
  `;

  protected willUpdate(changed: PropertyValues<this>) {
    if (changed.has('flowId') || changed.has('primaryId')) {
      this.drafts = [];
      this.head = '';
      this.manual = false;
      this.invalidate();
    }
  }

  private invalidate() {
    this.generation++;
    this.pending = false;
    this.error = '';
    this.result = undefined;
    this.requestUpdate();
  }

  private async preview() {
    this.invalidate();
    const generation = this.generation;
    this.pending = true;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/flows/${encodeURIComponent(this.flowId)}/repository-context/preview`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            primary_id: this.primaryId,
            mode: this.manual ? 'manual' : 'event',
            primary_commit: this.manual ? this.head : null,
            sources: this.drafts.map(source),
          }),
        }
      );
      const data = await response.json();
      if (generation !== this.generation) return;
      if (!response.ok) {
        this.error =
          typeof data.detail === 'string'
            ? data.detail
            : 'Check project selection, unique aliases, full commits, paths and required lines.';
      } else {
        this.result = data;
      }
    } catch {
      if (generation === this.generation)
        this.error = 'Could not preview sources. Try again.';
    } finally {
      if (generation === this.generation) this.pending = false;
    }
  }

  render() {
    const result = this.result;
    return html`<sl-details summary="Read-only sources · Preview">
      <p>
        Check source access for this saved primary. Preview changes are
        temporary. Saving the flow won’t grant access, add triggers or change
        the workspace.
      </p>
      <div class="fields">
        <sl-select
          label="Run type"
          .value=${this.manual ? 'manual' : 'event'}
          @sl-change=${(e: Event) => {
            this.manual = (e.target as HTMLSelectElement).value === 'manual';
            this.invalidate();
          }}
        >
          <sl-option value="event">Pull request review</sl-option>
          <sl-option value="manual">Manual analysis</sl-option>
        </sl-select>
        ${
          this.manual
            ? html`<sl-input
                label="Primary commit"
                .value=${this.head}
                @sl-input=${(e: Event) => {
                  this.head = (e.target as HTMLInputElement).value;
                  this.invalidate();
                }}
              ></sl-input>`
            : nothing
        }
      </div>
      ${this.drafts.map((draft, i) => {
        const update = (key: keyof Draft) => (e: Event) => {
          draft[key] = (e.target as HTMLInputElement).value;
          this.invalidate();
        };
        return html`<section>
          <strong>Source ${i + 1}</strong>
          <div class="fields">
            <sl-select
              label="Connected project"
              .value=${draft.project_id}
              @sl-change=${update('project_id')}
            >
              ${this.projects.filter((p) => p.id !== this.primaryId).map((p) => html`<sl-option value=${p.id}>${p.name}</sl-option>`)}
            </sl-select>
            <sl-input
              label="Alias"
              placeholder="core"
              .value=${draft.alias}
              @sl-input=${update('alias')}
            ></sl-input>
            <sl-select
              label="Revision rule"
              .value=${draft.kind}
              @sl-change=${update('kind')}
            >
              <sl-option value="fixed">Fixed commit</sl-option>
              <sl-option value="gitlink">Primary gitlink</sl-option>
              <sl-option value="sha1_file">Primary SHA file</sl-option>
            </sl-select>
            ${draft.kind === 'fixed' ? nothing : html`<sl-input label="Pin path in primary" .value=${draft.path} @sl-input=${update('path')}></sl-input>`}
            <sl-input
              label="Approved commit"
              placeholder="40 lowercase hex digits"
              .value=${draft.commit}
              @sl-input=${update('commit')}
            ></sl-input>
            <sl-textarea
              rows="2"
              label="Allowed roots"
              help-text="One file or directory per line"
              .value=${draft.roots}
              @sl-input=${update('roots')}
            ></sl-textarea>
            <sl-textarea
              rows="2"
              label="Required reads"
              help-text="One file or range per line, e.g. include/api.h:1-20"
              .value=${draft.required}
              @sl-input=${update('required')}
            ></sl-textarea>
          </div>
          <sl-button
            size="small"
            @click=${() => {
              this.drafts.splice(i, 1);
              this.invalidate();
            }}
            >Remove source</sl-button
          >
        </section>`;
      })}
      <div class="actions">
        <sl-button
          data-add-source
          ?disabled=${this.drafts.length >= 4}
          @click=${() => {
            this.drafts.push({
              project_id: '',
              alias: '',
              kind: 'fixed',
              commit: '',
              path: '',
              roots: '',
              required: '',
            });
            this.invalidate();
          }}
          >Add source</sl-button
        >
        <sl-button
          variant="primary"
          ?disabled=${!this.drafts.length}
          ?loading=${this.pending}
          @click=${this.preview}
          >Check access</sl-button
        >
      </div>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        result
          ? html`<div role="status">
              <p>
                Saved primary · ${result.selection.primary.slug}<br />
                Model ·
                ${result.route ? `${result.route.provider} / ${result.route.model}` : 'Unavailable'}<br />
                Audience · ${result.audience}
              </p>
              ${result.selection.repositories.map((repo, i) => html`<p>${result.selection.proposal.sources[i].alias} · ${repo.slug} (#${repo.repository_id})<br /><code>${result.selection.proposal.sources[i].commit}</code></p>`)}
              <p>
                Objects unverified · Up to ${result.limits.files} files per
                source, ${result.limits.bytes} bytes total,
                ${result.limits.calls} calls and ${result.limits.result_bytes}
                bytes per result.
              </p>
              <strong>Access blocked</strong>
              <ul>
                ${result.blockers.map((reason) => html`<li>${reason}</li>`)}
              </ul>
            </div>`
          : nothing
      }
    </sl-details>`;
  }
}
