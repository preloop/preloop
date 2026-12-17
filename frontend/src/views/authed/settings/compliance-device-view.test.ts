import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { NotFoundError } from '../../../discovery-devices-api';
import './compliance-device-view';
import { ConsoleReadCache } from '../../../console-read-cache';
import { setConsoleSession } from '../../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../../utils/console-preferences';
import {
  sortDeviceExtensions,
  type ComplianceDeviceView,
  type DeviceDetailDeps,
} from './compliance-device-view';

const FP = 'c'.repeat(64);

const DEVICE = {
  fingerprint: FP,
  name: 'jane-laptop',
  name_source: 'reported_hostname',
  label: null,
  hostname: 'jane-laptop',
  os: 'darwin',
  os_version: '15.1',
  os_user: null,
  hardware_model: null,
  serial_number: null,
  cli_version: '0.16.0',
  reported_at: '2026-11-28T10:00:00Z',
  people: [{ id: 'user-1', name: 'Jane Doe', email: 'jane@example.com' }],
  agents: [{ agent_kind: 'claude_code', version: '2.0.1', onboarded: true }],
  extension_count: 2,
  first_seen_at: '2026-11-01T10:00:00Z',
  last_seen_at: '2026-11-28T10:00:00Z',
  runner_ids: [],
};

const EXT = (id: string, state: string) => ({
  agent_kind: 'claude_code',
  extension_kind: 'skill',
  extension_id: id,
  approval_state: state === 'unknown' ? 'unknown' : state,
  effective_state: state,
  fingerprint: FP,
  version: '1.0.0',
  details: { name: id.toUpperCase() },
});

function deps(overrides: Partial<DeviceDetailDeps> = {}): DeviceDetailDeps {
  return {
    device: async () => DEVICE as never,
    extensions: async () =>
      ({
        items: [EXT('approved-one', 'approved'), EXT('pending-one', 'unknown')],
        next_cursor: null,
        completeness: 'complete',
      }) as never,
    access: async () => ({ view: true, manage: true }),
    fleet: async () => ({ view: false }),
    deleteDevice: sinon.stub().resolves(),
    setLabel: sinon
      .stub()
      .resolves({ ...DEVICE, label: 'Build box', name: 'Build box' }),
    ...overrides,
  };
}

async function render(d: DeviceDetailDeps): Promise<ComplianceDeviceView> {
  const el = await fixture<ComplianceDeviceView>(
    html`<compliance-device-view
      .deps=${d}
      .location=${{ params: { fingerprint: FP } }}
    ></compliance-device-view>`
  );
  await waitUntil(
    () =>
      el.shadowRoot?.querySelector(
        '[data-testid="device-facts"], [data-testid="not-found"]'
      ),
    'page renders'
  );
  return el;
}

const q = (el: Element, selector: string) =>
  el.shadowRoot!.querySelector(selector) as HTMLElement | null;

describe('compliance-device-view', () => {
  it('heads the page with the device name and owner, not the hash', async () => {
    const el = await render(deps());
    const header = q(el, 'view-header') as HTMLElement & { headerText: string };
    expect(header.headerText).to.equal('jane-laptop');
    expect(header.textContent).to.contain('Jane Doe · macOS 15.1');
    expect(q(el, '[data-testid="fingerprint"]')!.textContent).to.contain(FP);
    expect(
      q(el, '[data-testid="device-people"] a')!.getAttribute('href')
    ).to.equal('/console/settings/users/user-1');
    expect(q(el, '[data-testid="device-agents"]')!.textContent).to.contain(
      '2.0.1'
    );
  });

  // protects=a person credited through an unverified Claude seat claim shows the claimed badge; fails_when=the badge is missing or shown for a verified person; no_claim=how the server decides.
  it('marks a claimed seat owner with a badge', async () => {
    const claimed = deps({
      device: async () =>
        ({
          ...DEVICE,
          people: [
            { ...DEVICE.people[0], claimed: true },
            { id: 'user-2', name: 'John Doe', email: null, claimed: false },
          ],
        }) as never,
    });
    const el = await render(claimed);
    const rows = el.shadowRoot!.querySelectorAll(
      '[data-testid="device-people"] li'
    );
    expect(rows[0].querySelector('[data-claimed]')?.textContent).to.contain(
      'claimed'
    );
    expect(rows[1].querySelector('[data-claimed]')).to.equal(null);
  });

  it('collapses missing machine details to one line', async () => {
    const el = await render(deps());
    const lines = el.shadowRoot!.querySelectorAll(
      '[data-testid="device-facts"] [data-testid="not-reported"]'
    );
    expect(lines.length).to.equal(1);
    expect(lines[0].textContent).to.contain('Not reported by this device');
    expect(lines[0].textContent).to.contain('serial number');
  });

  it('lists extensions needing a decision first, linked to their pages', async () => {
    const el = await render(deps());
    const links = [
      ...el.shadowRoot!.querySelectorAll('[data-testid="device-extensions"] a'),
    ];
    expect(links.map((a) => a.textContent)).to.deep.equal([
      'PENDING-ONE',
      'APPROVED-ONE',
    ]);
    expect(links[0].getAttribute('href')).to.equal(
      '/console/settings/compliance/extensions/claude_code/skill/pending-one'
    );
  });

  it('lets a manager set a label; others cannot', async () => {
    const d = deps();
    const el = await render(d);
    (q(el, 'sl-button.edit-label') as HTMLElement).click();
    await el.updateComplete;
    const input = q(el, 'sl-input') as HTMLElement & { value: string };
    input.value = 'Build box';
    input.dispatchEvent(new Event('sl-input'));
    q(el, 'form')!.dispatchEvent(new Event('submit', { cancelable: true }));
    await waitUntil(() => (d.setLabel as sinon.SinonStub).called);
    expect((d.setLabel as sinon.SinonStub).firstCall.args).to.deep.equal([
      FP,
      'Build box',
    ]);
    await waitUntil(
      () =>
        (q(el, 'view-header') as HTMLElement & { headerText: string })
          .headerText === 'Build box'
    );

    const viewer = await render(
      deps({ access: async () => ({ view: true, manage: false }) })
    );
    expect(q(viewer, '[data-testid="device-label"]')).to.equal(null);
  });

  it('asks before deleting the selected device and clears the detail on success', async () => {
    const d = deps();
    const el = await render(d);
    q(el, 'sl-button.delete-device')!.click();
    await waitUntil(() =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]')
    );
    const dialog = document.querySelector('confirm-dialog')!;
    expect(dialog.textContent || dialog.shadowRoot!.textContent).to.contain(
      'findings'
    );
    expect((d.deleteDevice as sinon.SinonStub).called).to.equal(false);
    (
      dialog.shadowRoot!.querySelector(
        'sl-button[variant="danger"]'
      ) as HTMLElement
    ).click();
    await waitUntil(() => q(el, '[data-testid="not-found"]'));
    expect((d.deleteDevice as sinon.SinonStub).firstCall.args).to.deep.equal([
      FP,
    ]);
    const viewer = await render(
      deps({ access: async () => ({ view: true, manage: false }) })
    );
    expect(q(viewer, 'sl-button.delete-device')).to.equal(null);
  });

  it('links the fleet page only with fleet access', async () => {
    const el = await render(deps({ fleet: async () => ({ view: true }) }));
    expect(
      q(el, '[data-testid="fleet-link"]')!.getAttribute('href')
    ).to.contain(encodeURIComponent('fp:' + FP));
    const plain = await render(deps());
    expect(q(plain, '[data-testid="fleet-link"]')).to.equal(null);
  });

  it('shows a not-found state for an unknown device', async () => {
    const el = await render(
      deps({ device: async () => Promise.reject(new NotFoundError()) })
    );
    expect(q(el, '[data-testid="not-found"]')).to.exist;
  });

  it('shows the changed hash beside the extension link and keeps the verdict', async () => {
    // protects=review context; fails_when=detail navigation drops filters; no_claim=text comparison.
    const original = location.href;
    try {
      history.replaceState(
        {},
        '',
        '?tab=needs-decision&kind=skill&other=unused'
      );
      const el = await render(
        deps({
          extensions: async () =>
            ({
              items: [
                {
                  ...EXT('sample', 'content_changed'),
                  content_hash: 'sha256:current',
                },
              ],
              next_cursor: null,
            }) as never,
        })
      );
      const link = q(el, '[data-testid="device-extensions"] a')!;
      expect(link.parentElement!.textContent).to.contain('current');
      expect(link.getAttribute('href')).to.match(
        /sample\?tab=needs-decision&kind=skill$/
      );
      expect(q(el, '.back')!.getAttribute('href')).to.equal(
        '/console/settings/compliance?tab=needs-decision&kind=skill'
      );
    } finally {
      history.replaceState({}, '', original);
    }
  });

  it('sorts not allowed between needs decision and approved', () => {
    const sorted = sortDeviceExtensions([
      EXT('a', 'approved'),
      EXT('b', 'unapproved'),
      EXT('c', 'content_changed'),
    ] as never);
    expect(sorted.map((r) => r.extension_id)).to.deep.equal(['c', 'b', 'a']);
  });
});

describe('Codex managed policy on a device', () => {
  for (const [provider, text] of [
    ['preloop', 'yes'],
    ['other', 'other provider'],
    ['none', 'no'],
  ] as const) {
    // protects=each provider state names the policy route and discloses the cloud limit
    // fails_when=the source, block, provider state, cloud note or plugin badge disappears
    // no_claim=synthetic device and extension API responses, no enrollment or actual load
    it(`renders the ${provider} provider state and plugin load badge`, async () => {
      const el = await render(
        deps({
          device: async () => ({
            ...(DEVICE as Awaited<ReturnType<DeviceDetailDeps['device']>>),
            agents: [{ agent_kind: 'codex', version: null, onboarded: true }],
            codex_managed_policies: [
              {
                sources: ['system_requirements', 'mdm_config'],
                blocks: ['mcp_servers.allowlist', 'features.plugins_off'],
                provider,
                cloud: 'not_inspected',
              },
            ],
          }),
          extensions: async () =>
            ({
              items: [
                {
                  ...EXT('review', 'unknown'),
                  agent_kind: 'codex',
                  extension_kind: 'plugin',
                  load_state: 'installed_but_not_loaded',
                },
              ],
              next_cursor: null,
              completeness: 'complete',
            }) as never,
        })
      );
      const summary = q(
        el,
        '[data-testid="codex-managed-policy"]'
      )!.textContent?.replace(/\s+/g, ' ');
      expect(summary).to.contain('System requirements, MDM config');
      expect(summary).to.contain('MCP allowlist, Plugins off');
      expect(summary).to.contain(`Routed through Preloop by policy: ${text}`);
      expect(summary).to.contain(
        'Workspace (cloud) policy is not inspected on the device'
      );
      const extensions = q(el, '[data-testid="device-extensions"]')!;
      expect(extensions.textContent).to.contain('Installed, not loaded');
    });
  }

  // protects=older reports still display the cloud limitation for Codex
  // fails_when=the cloud note disappears or absent policy implies a route
  // no_claim=a pre-schema-8 fixture, no live workspace policy inspection
  it('discloses the cloud limit while awaiting a policy report', async () => {
    const el = await render(
      deps({
        device: async () => ({
          ...(DEVICE as Awaited<ReturnType<DeviceDetailDeps['device']>>),
          agents: [{ agent_kind: 'codex', version: null, onboarded: false }],
        }),
      })
    );
    const summary = q(
      el,
      '[data-testid="codex-managed-policy"]'
    )!.textContent?.replace(/\s+/g, ' ');
    expect(summary).to.contain('Awaiting a policy report');
    expect(summary).to.contain(
      'Workspace (cloud) policy is not inspected on the device'
    );
    expect(summary).not.to.contain('Routed through Preloop by policy');
  });

  describe('same device, evidence tab toggled while mounted', () => {
    let original: string;
    let cache: ConsoleReadCache;
    beforeEach(() => {
      original = location.href;
      cache = new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      });
      setNewConsoleForTest(true);
      setConsoleSession({ enabled: true, permissions: null, cache });
    });
    afterEach(() => {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
      cache.dispose();
      history.replaceState(history.state, '', original);
    });

    const path = `/console/devices/${FP}`;
    // The router calls onBeforeEnter with the destination before it writes
    // the address bar, so the view must read the search from its argument.
    async function navigate(
      el: ComplianceDeviceView,
      search: string
    ): Promise<void> {
      el.onBeforeEnter({ params: { fingerprint: FP }, search });
      history.pushState(history.state, '', path + search);
      await el.updateComplete;
    }

    const tabOf = (el: ComplianceDeviceView): string | undefined =>
      (q(el, 'device-page') as (HTMLElement & { tab?: string }) | null)?.tab;

    // protects=Check evidence and the Evidence panel's back link on one device
    // fails_when=the view compares the old address and keeps the old tab
    // no_claim=evidence content itself, covered by device-evidence tests
    it('opens the evidence tab from the device page', async () => {
      history.replaceState(history.state, '', path);
      const el = await fixture<ComplianceDeviceView>(
        html`<compliance-device-view
          .deps=${deps()}
          .location=${{ params: { fingerprint: FP }, search: '' }}
        ></compliance-device-view>`
      );
      await waitUntil(() => tabOf(el) === 'agents', 'agents tab');
      await navigate(el, '?tab=evidence');
      await waitUntil(() => tabOf(el) === 'evidence', 'evidence tab');
    });

    it('returns to the agents tab from the evidence tab', async () => {
      history.replaceState(history.state, '', path + '?tab=evidence');
      const el = await fixture<ComplianceDeviceView>(
        html`<compliance-device-view
          .deps=${deps()}
          .location=${{ params: { fingerprint: FP }, search: '?tab=evidence' }}
        ></compliance-device-view>`
      );
      await waitUntil(() => tabOf(el) === 'evidence', 'evidence tab');
      await navigate(el, '');
      await waitUntil(() => tabOf(el) === 'agents', 'agents tab');
    });

    // protects=the Classic device page link and the way back on one device
    // fails_when=the same fingerprint skips the reload between frames
    it('switches between the classic and rebuilt page', async () => {
      history.replaceState(history.state, '', path);
      const device = sinon.spy(async () => DEVICE as never);
      const el = await fixture<ComplianceDeviceView>(
        html`<compliance-device-view
          .deps=${deps({ device })}
          .location=${{ params: { fingerprint: FP }, search: '' }}
        ></compliance-device-view>`
      );
      await waitUntil(() => q(el, 'device-page') !== null, 'rebuilt page');
      await navigate(el, '?classic=1');
      await waitUntil(
        () => q(el, '[data-testid="device-facts"]') !== null,
        'classic page'
      );
      expect(device.called).to.equal(true);
      await navigate(el, '');
      await waitUntil(() => q(el, 'device-page') !== null, 'rebuilt again');
      expect(q(el, '[data-testid="device-facts"]') === null).to.equal(true);
    });
  });
});
