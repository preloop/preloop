import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './extension-detail-view';
import type {
  ExtensionDetailDeps,
  ExtensionDetailView,
} from './extension-detail-view';

const FP = 'a'.repeat(64);
const FP2 = 'b'.repeat(64);
const KEY = {
  agent_kind: 'claude_code',
  extension_kind: 'skill' as const,
  extension_id: 'pdf-tools',
};

const ROW = {
  ...KEY,
  approval_state: 'approved',
  effective_state: 'content_changed',
  details: { name: 'PDF tools', description: 'Reads PDF files.' },
  device_count: 2,
  versions: ['1.0.0', '1.1.0'],
  source_kinds: ['git'],
  person_ids: ['user-1'],
  device_refs: [FP, FP2],
  content_hashes: [
    { content_hash: 'sha256:old', status: 'ok', device_count: 1, pinned: true },
    {
      content_hash: 'sha256:new',
      status: 'ok',
      device_count: 1,
      pinned: false,
    },
  ],
};

const DEVICE_ROW = (fp: string, version: string) => ({
  ...KEY,
  approval_state: 'approved',
  fingerprint: fp,
  version,
  scope: 'user',
  enabled: 'true',
  effective_state: 'approved',
  first_seen_at: '2026-11-01T10:00:00Z',
  last_seen_at: '2026-11-28T10:00:00Z',
});

const DIRECTORY_DEVICE = (fp: string, name: string | null) => ({
  fingerprint: fp,
  name,
  name_source: name ? 'reported_hostname' : null,
  label: null,
  hostname: name,
  os: 'darwin',
  os_version: '15.1',
  os_user: null,
  hardware_model: null,
  serial_number: null,
  cli_version: null,
  reported_at: null,
  people: [{ id: 'user-1', name: 'Jane Doe', email: 'jane@example.com' }],
  agents: [],
  extension_count: 1,
  first_seen_at: null,
  last_seen_at: null,
  runner_ids: [],
});

const stored = (text: string) => ({
  extension_kind: 'skill',
  content_hash: 'x',
  files: [
    {
      path: 'SKILL.md',
      sha256: text,
      size: 1,
      status: 'stored',
      text,
      redactions: {},
      verified: true,
    },
  ],
  hooks: [],
});

function deps(
  overrides: Partial<ExtensionDetailDeps> = {}
): ExtensionDetailDeps {
  return {
    extensions: sinon.stub().callsFake(async (filters) => ({
      items: filters.agent_kind
        ? [ROW]
        : [ROW, { ...ROW, agent_kind: 'codex', effective_state: 'unknown' }],
      next_cursor: null,
      completeness: 'complete',
    })) as never,
    devices: async () =>
      ({
        items: [DEVICE_ROW(FP, '1.0.0'), DEVICE_ROW(FP2, '1.0.0')],
        next_cursor: null,
        completeness: 'complete',
      }) as never,
    directory: async () =>
      ({
        items: [
          DIRECTORY_DEVICE(FP, 'jane-laptop'),
          DIRECTORY_DEVICE(FP2, null),
        ],
        versions_visible: true,
      }) as never,
    decisions: async () =>
      [
        {
          id: 'e1',
          created_at: '2026-11-02T10:00:00Z',
          ...KEY,
          action: 'state_changed',
          previous_state: 'unknown',
          new_state: 'approved',
          content_hash: null,
          note: 'Reviewed by security',
          decided_by_user_id: 'user-2',
          decided_by: 'John Doe',
        },
      ] as never,
    pins: async () =>
      [
        {
          id: 'p1',
          content_hash: 'sha256:old',
          version: null,
          note: null,
          pinned_by_user_id: null,
          pinned_by: null,
          pinned_at: '2026-11-02T10:00:00Z',
        },
      ] as never,
    access: async () => ({ view: true, manage: true }),
    enforcement: async () => [],
    content: (async (_kind: string, hash: string) =>
      stored(hash === 'sha256:old' ? 'line one\n' : 'line two\n')) as never,
    decide: sinon.stub().resolves(),
    approveContent: sinon.stub().resolves(),
    confirm: sinon.stub().resolves(true),
    extensionMode: async () => 'warn',
    ...overrides,
  };
}

async function render(d: ExtensionDetailDeps): Promise<ExtensionDetailView> {
  const el = await fixture<ExtensionDetailView>(
    html`<extension-detail-view
      .deps=${d}
      .location=${{
        params: {
          agentKind: KEY.agent_kind,
          extensionKind: KEY.extension_kind,
          extensionId: KEY.extension_id,
        },
      }}
    ></extension-detail-view>`
  );
  await waitUntil(
    () =>
      el.shadowRoot?.querySelector(
        '[data-testid="extension-about"], [data-testid="not-found"], .page-message'
      ),
    'page renders'
  );
  return el;
}

const q = (el: Element, selector: string) =>
  el.shadowRoot!.querySelector(selector) as HTMLElement | null;

describe('extension-detail-view', () => {
  it('names devices and people instead of hashes', async () => {
    const el = await render(deps());
    const header = q(el, 'view-header') as HTMLElement & { headerText: string };
    expect(header.headerText).to.equal('PDF tools');
    const devices = q(el, '[data-testid="extension-devices"]')!.textContent!;
    expect(devices).to.contain('jane-laptop');
    expect(devices).to.contain("Jane Doe's macOS device");
    expect(devices).not.to.contain(FP);
    const people = q(el, '[data-testid="extension-people"]')!;
    expect(people.textContent).to.contain('Jane Doe');
    expect(people.textContent).to.contain('jane@example.com');
    expect(people.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/settings/users/user-1'
    );
    const agents = q(el, '[data-testid="extension-agents"]')!;
    expect(agents.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/settings/compliance/extensions/codex/skill/pdf-tools'
    );
    expect(q(el, '[data-testid="extension-history"]')!.textContent).to.contain(
      'Reviewed by security'
    );
    expect(q(el, '[data-testid="extension-versions"]')!.textContent).to.contain(
      '2 devices'
    );
  });

  it('says once what was not reported', async () => {
    const el = await render(deps());
    const lines = el.shadowRoot!.querySelectorAll(
      '[data-testid="extension-about"] [data-testid="not-reported"]'
    );
    expect(lines.length).to.equal(1);
    expect(lines[0].textContent).to.contain('Not reported by this device');
    expect(lines[0].textContent).to.contain('publisher');
  });

  // protects=the changed chip says what happens under the account's mode
  // and links to the setting; fails_when=a changed skill reads as stopped
  // while Warn lets it run; no_claim=the hook's own enforcement.
  it('says what a changed version does under the account mode', async () => {
    for (const [mode, says] of [
      ['warn', 'still runs. You are notified; it is not stopped.'],
      [
        'block',
        'refused until someone reviews it, on agents with the Preloop hook installed.',
      ],
    ] as const) {
      const el = await render(deps({ extensionMode: async () => mode }));
      const line = q(el, '[data-testid="changed-consequence"]')!;
      expect(line.textContent!.replace(/\s+/g, ' ')).to.contain(says);
      expect(line.querySelector('a')!.getAttribute('href')).to.equal(
        '/console/settings/compliance#policy-extensions'
      );
    }
  });

  // protects=a pinned, unchanged extension page does not wait on the mode;
  // fails_when=every pinned page reads policy, features, profile and fleet
  // rules first; no_claim=none.
  it('reads the mode only when content changed', async () => {
    const extensionMode = sinon.stub().resolves('warn');
    const approved = {
      ...ROW,
      effective_state: 'approved',
      content_hashes: [],
    };
    const el = await render(
      deps({
        extensionMode,
        extensions: (async () => ({
          items: [approved],
          next_cursor: null,
          completeness: 'complete',
        })) as never,
      })
    );
    expect(q(el, '[data-testid="content-changed"]')).to.equal(null);
    expect(extensionMode.called).to.equal(false);
  });

  it('shows drift and a line diff of approved against current text', async () => {
    const el = await render(deps());
    expect(q(el, '[data-testid="content-changed"]')!.textContent).to.contain(
      'Changed since approval'
    );
    const evidence = q(
      el,
      '[data-testid="extension-decide"] [data-testid="decision-evidence"]'
    )!;
    expect(evidence.textContent).to.contain('old');
    expect(evidence.textContent).to.contain('new');
    expect(evidence.textContent).to.contain('1 device');
    expect(q(el, '.detail-grid [data-testid="extension-decide"]')).to.exist;
    (q(el, 'sl-button.compare') as HTMLElement).click();
    await waitUntil(() => q(el, '[data-testid="content-diff"]'));
    const diff = q(el, '[data-testid="content-diff"]')!.textContent!;
    expect(diff).to.contain('- line one');
    expect(diff).to.contain('+ line two');
    expect(q(el, '.diff-lines .added')!.textContent).to.equal('+ line two');
  });

  it('hides text and decisions without manage_agents', async () => {
    const content = sinon.spy();
    const el = await render(
      deps({
        access: async () => ({ view: true, manage: false }),
        content: content as never,
      })
    );
    expect(q(el, 'sl-button.approve')).to.equal(null);
    expect(q(el, 'sl-button.not-allowed')).to.equal(null);
    expect(q(el, 'sl-button.compare')).to.equal(null);
    expect(q(el, 'sl-button.read-content')).to.equal(null);
    expect(q(el, '[data-testid="text-hidden"]')).to.exist;
    expect(q(el, '[data-testid="decide-hidden"]')).to.exist;
    expect(content.called).to.equal(false);
  });

  it('confirms, then records the decision with its reason', async () => {
    const d = deps();
    const el = await render(d);
    const textarea = q(el, 'sl-textarea') as HTMLElement & { value: string };
    textarea.value = 'Not needed by the team';
    textarea.dispatchEvent(new Event('sl-input'));
    (q(el, 'sl-button.not-allowed') as HTMLElement).click();
    await waitUntil(() => (d.decide as sinon.SinonStub).called);
    expect((d.confirm as sinon.SinonStub).calledOnce).to.equal(true);
    expect((d.decide as sinon.SinonStub).firstCall.args).to.deep.equal([
      KEY,
      'unapproved',
      'Not needed by the team',
    ]);
  });

  it('writes nothing when the confirmation is declined', async () => {
    const d = deps({ confirm: sinon.stub().resolves(false) });
    const el = await render(d);
    (q(el, 'sl-button.not-allowed') as HTMLElement).click();
    await waitUntil(() => (d.confirm as sinon.SinonStub).called);
    await new Promise((r) => setTimeout(r, 0));
    expect((d.decide as sinon.SinonStub).called).to.equal(false);
  });

  it('says so when nothing reports or decided the extension', async () => {
    const el = await render(
      deps({
        extensions: async () =>
          ({ items: [], next_cursor: null, completeness: 'complete' }) as never,
        devices: async () =>
          ({ items: [], next_cursor: null, completeness: 'complete' }) as never,
        decisions: async () => [],
      })
    );
    expect(q(el, '[data-testid="not-found"]')).to.exist;
  });
});
