import { expect, fixture, html } from '@open-wc/testing';
import { render } from 'lit';
import { deliveryOptions, deliveryPreview } from './claude-org-delivery';
import type {
  ClaudeOrgConnection,
  ClaudeOrgConnectionUpdate,
  ClaudeOrgManagedSettings,
} from '../../../services/claude-org-api';

// Telemetry section of the Claude organization block (#2869).

const connection: ClaudeOrgConnection = {
  id: 'conn-1',
  name: 'Example Team',
  claude_organization_uuid: '11111111-2222-4333-8444-555555555555',
  api_key_id: 'key-1',
  allowed_email_domains: [],
  enabled: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  failure_count: 0,
  last_error: null,
  last_error_at: null,
  block_sections: ['tools', 'telemetry'],
  telemetry_tool_details: true,
};
const ingestKey = 'otel_example_test_fixture';
const settings: ClaudeOrgManagedSettings = {
  tool_governance_settings: {},
  managed_settings: {},
  hooks_block: {},
  notes: [],
  composed_settings: {
    env: {
      CLAUDE_CODE_ENABLE_TELEMETRY: '1',
      OTEL_EXPORTER_OTLP_HEADERS: `Authorization=Bearer ${ingestKey}`,
    },
  },
  revision: 'r1',
  sections: [
    {
      id: 'telemetry',
      enabled: true,
      keys: ['env.OTEL_EXPORTER_OTLP_HEADERS'],
      review_items: ['Set environment variables (6)'],
    },
  ],
};

async function mountOptions(
  row: ClaudeOrgConnection,
  saved: ClaudeOrgConnectionUpdate[]
): Promise<HTMLElement> {
  const host = await fixture<HTMLElement>(html`<div></div>`);
  render(
    deliveryOptions(row, (changes) => saved.push(changes), false),
    host
  );
  return host;
}

describe('Claude organization telemetry section', () => {
  // protects=the option states what is sent, that tool details include
  // commands and inputs, and that prompts are not; fails_when=the warning
  // about commands is missing or the text promises prompts are collected;
  // no_claim=what Claude Code actually sends (server tests, live run).
  it('explains what the telemetry option sends', async () => {
    const host = await mountOptions(connection, []);
    const text = host
      .querySelector('[data-testid="telemetry-option-text"]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain(
      'which plugins, hooks and MCP servers each session loaded'
    );
    expect(text).to.contain(
      'With tool details on, this includes shell commands and tool inputs.'
    );
    expect(text).to.contain('Prompts and model responses are not included.');
  });

  // protects=choosing the section saves it, and the tool details box saves
  // its own switch; fails_when=the box is missing, starts unchecked by
  // default, or saves the wrong field; no_claim=the server's key minting.
  it('saves the section and the tool details switch', async () => {
    const saved: ClaudeOrgConnectionUpdate[] = [];
    const off = await mountOptions(
      {
        ...connection,
        block_sections: ['tools'],
        telemetry_tool_details: undefined,
      },
      saved
    );
    expect(off.querySelector('[name="telemetry_tool_details"]')).to.equal(null);
    const box = off.querySelector<HTMLInputElement>('[name="telemetry"]')!;
    box.checked = true;
    box.dispatchEvent(new Event('change'));
    expect(saved[0]).to.deep.equal({ block_sections: ['tools', 'telemetry'] });

    const on = await mountOptions(
      { ...connection, telemetry_tool_details: undefined },
      saved
    );
    const details = on.querySelector<HTMLInputElement>(
      '[name="telemetry_tool_details"]'
    )!;
    expect(details.checked).to.equal(true);
    details.checked = false;
    details.dispatchEvent(new Event('change'));
    expect(saved[1]).to.deep.equal({ telemetry_tool_details: false });
  });

  // protects=the ingest key is masked in the preview until revealed;
  // fails_when=the bearer token renders on screen by default;
  // no_claim=clipboard contents (covered by the view's copy test).
  it('masks the ingest key until shown', async () => {
    const host = await fixture<HTMLElement>(html`<div></div>`);
    const draw = (show: boolean) =>
      render(
        deliveryPreview(
          settings,
          show,
          false,
          () => {},
          () => {},
          () => {}
        ),
        host
      );
    draw(false);
    const code = () =>
      host.querySelector('pre[data-block="composed"]')!.textContent!;
    expect(code()).not.to.contain(ingestKey);
    expect(code()).to.contain('Authorization=Bearer ••••••••');
    expect(host.querySelector('[data-show-key]')!.textContent).to.contain(
      'Show ingest key'
    );
    draw(true);
    expect(code()).to.contain(ingestKey);
  });
});

describe('Claude organization tools section', () => {
  // protects=a seat's "1 MCP server needs authentication" prompt is explained
  // next to the Tools option: which server, that /mcp sign-in is only needed
  // for Preloop tools, and that governance works without it;
  // fails_when=the note is missing or claims governance needs the sign-in;
  // no_claim=what Claude Code prints (live run).
  it('explains the preloop MCP server sign-in when Tools is on', async () => {
    const host = await mountOptions(connection, []);
    const text = host
      .querySelector('[data-testid="mcp-auth-note"]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('MCP server named preloop');
    expect(text).to.contain('1 MCP server needs authentication · run /mcp');
    expect(text).to.contain('do not depend on this sign-in');
  });

  it('omits the note when Tools is off', async () => {
    const host = await mountOptions(
      { ...connection, block_sections: ['telemetry'] },
      []
    );
    expect(host.querySelector('[data-testid="mcp-auth-note"]')).to.equal(null);
  });
});
