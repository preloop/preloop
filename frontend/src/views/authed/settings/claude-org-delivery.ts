import { guard } from 'lit/directives/guard.js';
import { join } from 'lit/directives/join.js';
import { readArgument } from '../../../utils/argument-tokens';
import { consoleHref } from '../../../console-route-aliases';
import { html, nothing } from 'lit';
import { live } from 'lit/directives/live.js';
import type {
  BlockSection,
  ClaudeOrgConnection,
  ClaudeOrgConnectionUpdate,
  ClaudeOrgDevice,
  ClaudeOrgDevicePage,
  ClaudeOrgManagedSettings,
  DeviceAction,
  KeyAction,
} from '../../../services/claude-org-api';
import { deviceHref } from '../../../discovery-devices-api';
import { relativeTime } from '../../../utils/relative-time';
import { formatLocalDateTime } from '../../../utils/date';

type Save = (changes: ClaudeOrgConnectionUpdate) => void;

function radio(
  name: 'bootstrap_mode' | 'hook_fail_mode',
  value: string,
  label: string,
  checked: boolean,
  select: () => void
) {
  return html`<label
    ><input
      type="radio"
      name=${name}
      value=${value}
      .checked=${live(checked)}
      @change=${select}
    />${label}</label
  >`;
}

export function deliveryOptions(
  connection: ClaudeOrgConnection,
  save: Save,
  busy: boolean
) {
  const sections = connection.block_sections ?? ['tools'];
  const checkbox = (section: BlockSection, label: string) =>
    html`<label>
      <input
        type="checkbox"
        name=${section}
        .checked=${live(sections.includes(section))}
        @change=${(event: Event) => {
          const checked = (event.target as HTMLInputElement).checked;
          save({
            block_sections: checked
              ? [...sections, section]
              : sections.filter(
                  (s) =>
                    s !== section &&
                    !(section === 'discovery' && s === 'local_setup')
                ),
            ...(section === 'discovery' ? { discovery_enabled: checked } : {}),
          });
        }}
      />${label}</label
    >`;
  return html`<fieldset class="delivery-options" ?disabled=${busy}>
    <legend class="sr-only">Managed settings sections</legend>
    ${checkbox('tools', 'Tools')}
    <p class="meta">Delivers the Preloop MCP server to every seat.</p>
    ${
      sections.includes('tools')
        ? html`<p class="meta" data-testid="mcp-auth-note">
            The block registers an MCP server named <code>preloop</code>. Its
            tools act as a Preloop user, so on first start Claude Code shows “1
            MCP server needs authentication · run /mcp”. Each member who wants
            Preloop tools runs <code>/mcp</code>, picks <code>preloop</code> and
            signs in with their Preloop login. Tool governance, discovery and
            enforcement do not depend on this sign-in and work without it. Clear
            Tools to drop the server and the prompt.
          </p>`
        : nothing
    }
    ${checkbox('routing', 'Model routing')}
    <p class="meta">
      Routes model traffic through Preloop for usage and budgets per person.
      Seats keep their own Claude subscription.
    </p>
    ${sections.includes('routing') ? html`<p class="warning" data-testid="routing-policy-warning">With routing on, Claude Code stops fetching your organization’s own policy from claude.ai. On a seat, <code>/status</code> shows “Organization policy: not fetched with a custom ANTHROPIC_BASE_URL”. Managed settings pasted here still apply.</p>` : nothing}
    ${checkbox('discovery', 'Discovery and enforcement')}
    <p class="meta">
      Lists extensions on each seat’s device and applies your approvals when a
      skill, command, subagent or MCP server is used. Your organization enables
      a plugin from the public Preloop marketplace. Developers do not need to
      install it. The block also registers the plugin’s hooks itself, so
      headless runs (<code>claude -p</code>) and the first session of a fresh
      container are checked too. A seat whose <code>~/.claude/plugins</code>
      is read-only cannot install the plugin and is listed above as not checked.
    </p>
    ${
      sections.includes('discovery')
        ? html`<div class="discovery-options">
            <fieldset>
              <legend>Also install the Preloop agent on each device</legend>
              ${radio('bootstrap_mode', 'auto', 'Install automatically, with a notice to the developer', connection.bootstrap_mode === 'auto', () => save({ bootstrap_mode: 'auto' }))}
              ${
                connection.bootstrap_mode === 'auto'
                  ? html`<p class="meta">
                        Downloads and verifies the CLI for the developer’s user
                        account. Its background service scans daily, including
                        while Claude Code is closed. Installation requires no
                        administrator rights and preserves Claude settings.
                      </p>
                      ${checkbox('local_setup', 'Set up approvals and Agent Control on verified devices')}
                      <p class="meta">
                        Paste the updated block into Claude. After a session
                        starts, the CLI uses the verified member’s existing
                        Preloop login to configure local MCP, approval hooks and
                        Agent Control. Requires Developer access or equivalent
                        and Node.js 20+. Keeps organization routing. Existing
                        local enrollments are left alone. Turning this off stops
                        future setup. Use agent offboarding to remove an
                        existing setup.
                      </p>
                      <p class="meta">
                        Developers see “Your organization (${connection.name})
                        uses Preloop to inventory AI agents and their extensions
                        on this device. A small background service is being
                        installed for your user account. Details and opt-out:
                        ${location.origin}/docs/org-device”
                      </p>`
                  : nothing
              }
              ${radio('bootstrap_mode', 'offer', 'Show developers a command to run', connection.bootstrap_mode === 'offer', () => save({ bootstrap_mode: 'offer' }))}
              ${radio('bootstrap_mode', 'off', 'Plugin only', connection.bootstrap_mode === 'off', () => save({ bootstrap_mode: 'off' }))}
            </fieldset>
            <fieldset>
              <legend>If Preloop cannot be reached</legend>
              ${radio('hook_fail_mode', 'open', 'Allow', connection.hook_fail_mode === 'open', () => save({ hook_fail_mode: 'open' }))}
              ${radio('hook_fail_mode', 'closed', 'Block extensions until it can', connection.hook_fail_mode === 'closed', () => save({ hook_fail_mode: 'closed' }))}
              <p class="meta">
                Also applies while the plugin is missing on a seat.
              </p>
            </fieldset>
            <label
              ><input
                type="checkbox"
                name="allow_device_opt_out"
                .checked=${live(!!connection.allow_device_opt_out)}
                @change=${(e: Event) => save({ allow_device_opt_out: (e.target as HTMLInputElement).checked })}
              />Developers may opt a device out</label
            >
          </div>`
        : nothing
    }
    ${checkbox('overlay', 'Apply approvals in managed settings too')}
    <p class="meta">
      Re-paste the block when you change approvals. This page shows when devices
      are on an earlier version.
    </p>
    ${checkbox('telemetry', 'Claude Code telemetry')}
    <p class="meta" data-testid="telemetry-option-text">
      Sends Claude Code’s own event log to Preloop: which plugins, hooks and MCP
      servers each session loaded, and which tools ran. With tool details on,
      this includes shell commands and tool inputs. Prompts and model responses
      are not included.
    </p>
    ${
      sections.includes('telemetry')
        ? html`<div class="discovery-options">
            <label
              ><input
                type="checkbox"
                name="telemetry_tool_details"
                .checked=${live(connection.telemetry_tool_details !== false)}
                @change=${(e: Event) => save({ telemetry_tool_details: (e.target as HTMLInputElement).checked })}
              />Include tool details</label
            >
            <p class="meta">
              Without tool details, extension names arrive withheld and Preloop
              shows counts only. Preloop stores which extensions loaded and
              drops commands and tool inputs on arrival. Load evidence is
              reported by each seat’s client, so it never verifies a device. The
              ingest key rotates and revokes with the enrollment key.
            </p>
          </div>`
        : nothing
    }
  </fieldset>`;
}

export function pasteGuide(block: string) {
  return html`<p class="paste-guide">
    Copy ${block}. As an organization owner, open
    <a
      href="https://claude.ai/admin-settings/claude-code"
      target="_blank"
      rel="noopener"
      >Claude Code settings</a
    >
    and click <strong>Manage</strong> under Managed settings. Paste the JSON
    into the dialog. This replaces the whole configuration, so merge any
    existing settings before saving.
  </p>`;
}

export function settingsPreview(block: string, label: string, text: string) {
  const tokens = guard([text], () =>
    join(
      readArgument(text, 'json', true).lines.map((line) =>
        line.map(({ text, tone }) =>
          tone ? html`<span class=${tone}>${text}</span>` : text
        )
      ),
      '\n'
    )
  );
  return html`<pre
    data-block=${block}
    tabindex="0"
    role="region"
    aria-label=${label}
  ><code>${tokens}</code></pre>`;
}

export function deliveryPreview(
  settings: ClaudeOrgManagedSettings,
  showKey: boolean,
  busy: boolean,
  reveal: () => void,
  copy: () => void,
  keyAction: (action: KeyAction) => void
) {
  const older = settings.seats_on_revision?.older ?? 0;
  const stale =
    older > 0 ||
    (settings.block_copied_revision &&
      settings.block_copied_revision !== settings.revision);
  const review = new Map<string, number>();
  for (const section of settings.sections ?? []) {
    for (const item of section.review_items) {
      const [, label, count] = /^(.*) \((\d+)\)$/.exec(item) ?? ['', item, '1'];
      review.set(label, (review.get(label) ?? 0) + Number(count));
    }
  }
  const routing = settings.sections?.some(
    (s) => s.id === 'routing' && s.enabled
  );
  const overlay = settings.sections?.find((s) => s.id === 'overlay');
  const discovery = settings.sections?.some(
    (s) => s.id === 'discovery' && s.enabled
  );
  const telemetry = settings.sections?.some(
    (s) => s.id === 'telemetry' && s.enabled
  );
  const keyLabel =
    discovery && telemetry
      ? 'keys'
      : discovery
        ? 'enrollment key'
        : 'ingest key';
  const text = JSON.stringify(
    settings.composed_settings,
    (key, value) => {
      if (showKey || !value) return value;
      // The block's one enrollment key copy (older blocks: the plugin option).
      if (key === 'PRELOOP_ORG_ENROLL' || key === 'enroll') return '••••••••';
      if (key === 'OTEL_EXPORTER_OTLP_HEADERS')
        return 'Authorization=Bearer ••••••••';
      return value;
    },
    2
  );
  return html` ${overlay?.enabled && overlay.keys.length ? html`<p class="meta">Approval keys: ${overlay.keys.join(', ')}</p>` : nothing}
    ${routing ? settings.notes.map((note) => html`<p class="warning">${note}</p>`) : nothing}
    ${settings.warnings?.map((w) => html`<p class="warning">${w}</p>`)}
    ${
      stale
        ? html`<p class="stale" data-stale role="status">
            The block in claude.ai may be older than your current choices.
            ${older ? `${older} ${older === 1 ? 'device is' : 'devices are'} on an earlier version.` : nothing}
            Copy and paste the block again.
          </p>`
        : nothing
    }
    ${pasteGuide('the JSON below')}
    <div class="code-head">
      <h4>Managed settings JSON</h4>
      <div class="actions">
        ${discovery || telemetry ? html`<sl-button size="small" data-show-key @click=${reveal}>${showKey ? 'Hide' : 'Show'} ${keyLabel}</sl-button>` : nothing}
        <sl-button
          size="small"
          variant="primary"
          data-copy-block
          ?disabled=${busy}
          @click=${copy}
          >Copy</sl-button
        >
      </div>
    </div>
    ${settingsPreview('composed', 'Managed settings JSON', text)}
    ${
      review.size
        ? html`<h4>What claude.ai will ask you to review</h4>
            <ul class="notes">
              ${[...review].map(([label, count]) => html`<li>${label} (${count})</li>`)}
            </ul>
            <p class="meta">
              Review labels as of ${settings.review_items_as_of}.
            </p>`
        : nothing
    }
    ${
      discovery || telemetry || settings.enrollment_key_created_at
        ? html`<div class="actions key-actions">
            <span
              >${settings.enrollment_key_created_at ? `Enrollment key created ${formatLocalDateTime(settings.enrollment_key_created_at)}` : 'No active enrollment key'}</span
            >
            <sl-button
              size="small"
              data-action="rotate"
              ?disabled=${busy}
              @click=${() => keyAction('rotate')}
              >Rotate</sl-button
            >
            <sl-button
              size="small"
              data-action="revoke"
              ?disabled=${busy || (!settings.enrollment_key_created_at && !telemetry)}
              @click=${() => keyAction('revoke')}
              >Revoke</sl-button
            >
          </div>`
        : nothing
    }`;
}

const coverage: Record<string, string> = {
  none: 'Plugin',
  offered: 'Plugin',
  running: 'Plugin (installing agent)',
  enrolled: 'Plugin + agent',
  opted_out: 'Opted out',
  offboarding: 'Offboarding',
  offboarded: 'Offboarded',
  failed: 'Failed',
  skipped: 'Skipped',
};
const reasons: Record<string, string> = {
  checksum_mismatch: 'download did not match its checksum',
  container: 'container',
  read_only: 'read-only device',
  no_sha_tool: 'checksum tool unavailable',
  binary_guarded: 'existing CLI is protected',
  no_manifest: 'download manifest unavailable',
  already_onboarded: 'agent already installed',
  runner_forbidden: 'runner enrollment refused',
  no_service_manager: 'user service manager unavailable',
};

export function deviceTable(
  page: ClaudeOrgDevicePage | null,
  revision: string | undefined,
  busy: boolean,
  action: (
    action: DeviceAction | 'offboard-all',
    device?: ClaudeOrgDevice
  ) => void,
  paginate: (offset: number) => void
) {
  if (!page) return html`<p role="status">Loading devices…</p>`;
  const capacity = page.capacity;
  const summary = capacity
    ? html`<p class="meta" data-device-capacity>
        Active devices: ${capacity.active} of ${capacity.limit} · Without seat
        email: ${capacity.unidentified} of ${capacity.unidentified_limit}.
        ${
          capacity.active >= capacity.limit
            ? 'Device limit reached. Free up capacity before adding devices.'
            : capacity.unidentified >= capacity.unidentified_limit
              ? 'New devices must report a seat email.'
              : nothing
        }
      </p>`
    : nothing;
  if (!page.total)
    return html`${summary}
      <p class="empty-state">
        No device has reported yet. A device appears at its next Claude Code
        session start after the block is saved.
      </p>`;
  const counts = new Map<string, number>();
  for (const [state, count] of Object.entries(page.bootstrap_counts)) {
    const label = coverage[state] ?? state;
    counts.set(label, (counts.get(label) ?? 0) + count);
  }
  const button = (
    operation: DeviceAction | 'offboard-all',
    label: string,
    device?: ClaudeOrgDevice
  ) =>
    html`<sl-button
      size="small"
      data-action=${operation}
      ?disabled=${busy}
      @click=${() => action(operation, device)}
      >${label}</sl-button
    >`;
  return html`${summary}
    <div class="code-head">
      <p class="meta">
        ${[...counts].map(([label, count]) => `${label}: ${count}`).join(' · ')}
      </p>
      ${button('offboard-all', 'Offboard all devices')}
    </div>
    <div class="device-scroll">
      <table class="styled-table" data-devices>
        <thead>
          <tr>
            ${['Seat', 'Preloop member', 'Device', 'Coverage', 'Versions', 'Block', 'Last report', 'Actions'].map((label) => html`<th scope="col">${label}</th>`)}
          </tr>
        </thead>
        <tbody>
          ${page.items.map((d) => {
            const label =
              d.device_label ||
              [d.os, d.arch].filter(Boolean).join(' / ') ||
              'Device';
            const identity =
              d.identity_state === 'verified'
                ? `Verified (${d.verified_via})`
                : d.identity_state === 'rejected'
                  ? 'Rejected'
                  : 'Claimed';
            const state = coverage[d.bootstrap_state] ?? d.bootstrap_state;
            const reason =
              d.bootstrap_reason &&
              ['failed', 'skipped'].includes(d.bootstrap_state)
                ? (reasons[d.bootstrap_reason] ??
                  d.bootstrap_reason.replace(/_/g, ' '))
                : null;
            const stale =
              d.last_report_at &&
              Date.now() - Date.parse(d.last_report_at) > 7 * 86400000;
            return html`<tr>
              <td>
                ${d.seat_email || 'Email not reported'}<br /><sl-badge
                  variant="neutral"
                  >${identity}</sl-badge
                >
              </td>
              <td>
                ${d.member_user_id ? html`<a href=${consoleHref(`/console/settings/users/${encodeURIComponent(d.member_user_id)}`)}>Member</a>` : 'Not a member'}
              </td>
              <td>
                ${d.workstation_fingerprint ? html`<a href=${deviceHref(d.workstation_fingerprint)}>${label}</a>` : label}${d.device_label ? html`<div class="meta">${[d.os, d.arch].filter(Boolean).join(' / ')}</div>` : nothing}
              </td>
              <td>
                ${state}${reason ? `: ${reason}` : nothing}${
                  d.stateless
                    ? html`<br /><sl-badge variant="neutral" data-stateless
                          >Read-only environment</sl-badge
                        >`
                    : nothing
                }
              </td>
              <td>
                Plugin ${d.plugin_version ?? '—'}<br />CLI
                ${d.cli_version ?? '—'}
              </td>
              <td>
                ${!d.policy_revision ? 'Unknown' : d.policy_revision === revision ? 'Current' : 'Older'}
              </td>
              <td>
                ${stale ? html`<span class="warning">No report since ${formatLocalDateTime(d.last_report_at!)}</span>` : relativeTime(d.last_report_at, 'No report yet')}
              </td>
              <td>
                ${d.identity_state === 'claimed' ? button('verify', 'Verify', d) : nothing}
                ${d.identity_state !== 'rejected' ? button('reject', 'Reject', d) : nothing}
                ${!['offboarded', 'offboarding'].includes(d.bootstrap_state) && d.identity_state !== 'rejected' ? button('offboard', 'Offboard', d) : nothing}
              </td>
            </tr>`;
          })}
        </tbody>
      </table>
    </div>
    ${
      page.total > page.limit
        ? html`<div class="actions">
            <sl-button
              size="small"
              ?disabled=${busy || page.offset === 0}
              @click=${() => paginate(Math.max(0, page.offset - page.limit))}
              >Previous</sl-button
            >
            ${page.offset + 1}–${page.offset + page.items.length} of
            ${page.total}
            <sl-button
              size="small"
              ?disabled=${busy || page.offset + page.limit >= page.total}
              @click=${() => paginate(page.offset + page.limit)}
              >Next</sl-button
            >
          </div>`
        : nothing
    }`;
}
