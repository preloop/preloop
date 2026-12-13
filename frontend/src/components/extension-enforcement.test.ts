import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import './extension-enforcement';
import type { ExtensionEnforcement } from './extension-enforcement';
import type {
  EnforcementPolicy,
  RenderedOverlay,
} from '../extension-enforcement-api';

const policy = (): EnforcementPolicy => ({
  revision: 3,
  marketplaces: [],
  options: {
    block_unapproved_plugins: true,
    restrict_marketplaces: false,
    managed_hooks_only: false,
    block_user_project_skills: false,
    disable_skill_shell: false,
    disable_sideload_flags: false,
  },
});
const overlay: RenderedOverlay = {
  settings_json: '{"enabledPlugins":{"a@m":false}}\n',
  policy_revision_hash: 'a'.repeat(64),
  keys: ['enabledPlugins'],
  omitted: [
    {
      key: 'enabledPlugins',
      subject: 'hash:1234',
      reason: 'not a marketplace plugin id',
    },
  ],
  platform: 'darwin',
  target_path:
    '/Library/Application Support/ClaudeCode/managed-settings.d/50-preloop-extensions.json',
  minimum_claude_code_version: '2.1.332',
  vendor_console_status: 'unverified_for_preloop_routed_agents',
  inputs: { policy_revision: 3, approval_count: 1, approvals_updated_at: null },
};
async function mount(
  extra: Partial<ExtensionEnforcement> = {}
): Promise<ExtensionEnforcement> {
  const el = await fixture<ExtensionEnforcement>(
    html`<extension-enforcement></extension-enforcement>`
  );
  Object.assign(
    el,
    {
      canManage: true,
      policyLoader: async () => policy(),
      registryLoader: async () => [
        {
          manifest: {
            app_id: 'claude-code-extensions',
            platform: 'darwin',
            policy_revision_hash: 'b'.repeat(64),
          },
          registered_at: '2026-11-25T12:00:00Z',
        },
      ],
      renderer: async () => overlay,
      deliveryLoader: async () => ({
        enabled: true,
        devices: [
          {
            workstation_fingerprint: 'e'.repeat(64),
            platform: 'darwin',
            state: 'not_delivered',
            policy_revision_hash: null,
            reason: 'cannot write the managed file (needs administrator)',
            target_path: overlay.target_path,
            reported_at: '2026-11-29T12:00:00Z',
            current: false,
          },
        ],
        delivered_current: 2,
        not_delivered: 1,
        stale: 0,
        governed_devices: 3,
      }),
      saver: async (p: EnforcementPolicy) => ({
        ...p,
        revision: p.revision + 1,
      }),
    },
    extra
  );
  await el.updateComplete;
  (el.shadowRoot!.querySelector('summary') as HTMLElement).click();
  await waitUntil(() => !!el.shadowRoot!.querySelector('[data-preview]'));
  return el;
}

describe('extension enforcement', () => {
  // protects=AC10 permission gating; fails_when=non-managers see controls;
  // no_claim=server permissions tested separately.
  it('has no controls without manage_agents', async () => {
    const el = await fixture<ExtensionEnforcement>(
      html`<extension-enforcement></extension-enforcement>`
    );
    expect(el.shadowRoot!.querySelector('button')).to.equal(null);
    expect(el.shadowRoot!.textContent?.trim()).to.equal('');
  });
  // protects=a policy changed elsewhere (another tab, the API) is re-read
  // when the tab becomes visible and when the section is reopened;
  // fails_when=the first loaded policy is shown for the life of the tab;
  // no_claim=server-side policy storage.
  it('re-reads the policy on return to the tab and on reopen', async () => {
    let deny = false;
    const el = await mount({
      policyLoader: async () => ({
        ...policy(),
        options: { ...policy().options, deny_unapproved_at_runtime: deny },
      }),
    });
    const state = () =>
      el.shadowRoot!.querySelector('.state')!.textContent!.replace(/\s+/g, ' ');
    expect(state()).not.to.contain('Runtime denial on');
    deny = true;
    document.dispatchEvent(new Event('visibilitychange'));
    await waitUntil(() => state().includes('Runtime denial on'));
    deny = false;
    const details = el.shadowRoot!.querySelector('details')!;
    details.open = false;
    details.dispatchEvent(new Event('toggle'));
    details.open = true;
    details.dispatchEvent(new Event('toggle'));
    await waitUntil(() => !state().includes('Runtime denial on'));
  });
  // protects=AC10 options/editor, preview/omissions and stale registration;
  // fails_when=controls or out-of-date state disappear; no_claim=fixture APIs.
  it('renders seven options, marketplace editor, preview and registration status', async () => {
    const el = await mount();
    expect(el.shadowRoot!.querySelectorAll('[data-option]').length).to.equal(7);
    (
      el.shadowRoot!.querySelector('[data-preview]') as HTMLButtonElement
    ).click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('pre'));
    expect(el.shadowRoot!.textContent).to.include('Out of date');
    expect(el.shadowRoot!.textContent).to.include('hash:1234');
    (el.shadowRoot!.querySelector('[data-add]') as HTMLButtonElement).click();
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[aria-label="Marketplace name"]')
    ).not.to.equal(null);
    expect(el.shadowRoot!.querySelector('[data-download]')).to.equal(null);
  });
  // protects=AC10 saved response download and AC11a honest console label;
  // fails_when=only settings download or console verification claimed; no_claim=vendor delivery.
  it('downloads the complete response and links organization admins to the composer', async () => {
    const saved: string[] = [];
    const el = await mount({
      downloader: (_name: string, data: string) => saved.push(data),
    });
    (
      el.shadowRoot!.querySelector('[data-preview]') as HTMLButtonElement
    ).click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('[data-download]'));
    (
      el.shadowRoot!.querySelector('[data-download]') as HTMLButtonElement
    ).click();
    expect(JSON.parse(saved[0])).to.deep.equal(overlay);
    expect(el.shadowRoot!.textContent?.replace(/\s+/g, ' ')).to.include(
      'unverified for agents routed through Preloop'
    );
    expect(el.shadowRoot!.querySelector('[data-copy]')).to.be.null;
    expect(
      el.shadowRoot!.querySelector('[data-composer]')?.getAttribute('href')
    ).to.equal('/console/settings/claude-organization');
  });
  // protects=AC10 actionable refusals; fails_when=server explanation replaced;
  // no_claim=fixture rejects as server 409/422.
  it('shows the server refusal and clears an old preview', async () => {
    const el = await mount({
      renderer: async () => {
        throw new Error(
          'An empty marketplace allow-list locks out the official marketplace'
        );
      },
    });
    (
      el.shadowRoot!.querySelector('[data-preview]') as HTMLButtonElement
    ).click();
    await waitUntil(() => el.shadowRoot!.textContent!.includes('locks out'));
    expect(el.shadowRoot!.querySelector('[data-download]')).to.equal(null);
  });
  // protects=AC10 platform-specific downloads/commands; fails_when=old platform
  // artifact remains downloadable; no_claim=fixture renderer, no CLI invocation.
  it('invalidates preview when the platform changes', async () => {
    const platforms: string[] = [];
    const el = await mount({
      renderer: async (platform) => {
        platforms.push(platform);
        return { ...overlay, platform };
      },
    });
    (
      el.shadowRoot!.querySelector('[data-preview]') as HTMLButtonElement
    ).click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('[data-download]'));
    const select = el.shadowRoot!.querySelector(
      '[aria-label="Target platform"]'
    ) as HTMLSelectElement;
    select.value = 'linux';
    select.dispatchEvent(new Event('change'));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-download]')).to.equal(null);
    (
      el.shadowRoot!.querySelector('[data-preview]') as HTMLButtonElement
    ).click();
    await waitUntil(
      () =>
        platforms.length === 2 &&
        !!el.shadowRoot!.querySelector('[data-download]')
    );
    expect(platforms).to.deep.equal(['darwin', 'linux']);
    expect(el.shadowRoot!.textContent).to.include('--platform linux');
  });
  // protects=approval edits invalidate the downloadable snapshot; fails_when=
  // an old overlay remains available after a decision; no_claim=local view edits.
  it('invalidates preview after an account approval changes', async () => {
    const el = await mount();
    (
      el.shadowRoot!.querySelector('[data-preview]') as HTMLButtonElement
    ).click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('[data-download]'));
    Object.assign(el, { approvalRevision: 1 });
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-download]')).to.equal(null);
  });
  // protects=AC10 stale-edit recovery; fails_when=409 cannot be followed by a
  // fresh revision save; no_claim=fixture API models concurrent administration.
  it('reloads the saved policy and registrations after a stale save', async () => {
    let loads = 0;
    let registrations = 0;
    const saved: number[] = [];
    const el = await mount({
      policyLoader: async () => ({
        ...policy(),
        revision: ++loads === 1 ? 3 : 4,
      }),
      registryLoader: async () => {
        registrations++;
        return [];
      },
      saver: async (p: EnforcementPolicy) => {
        saved.push(p.revision);
        if (p.revision === 3)
          throw new Error('Policy revision changed; reload before saving');
        return { ...p, revision: 5 };
      },
    });
    const edit = () =>
      (
        el.shadowRoot!.querySelector(
          '[data-option="disable_skill_shell"]'
        ) as HTMLInputElement
      ).click();
    const preview = () =>
      (
        el.shadowRoot!.querySelector('[data-preview]') as HTMLButtonElement
      ).click();
    edit();
    preview();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('revision changed')
    );
    const reload = el.shadowRoot!.querySelector(
      '[data-reload]'
    ) as HTMLButtonElement;
    expect(reload).not.to.equal(null);
    reload.click();
    await waitUntil(
      () => loads === 2 && !el.shadowRoot!.querySelector('[role="alert"]')
    );
    expect(registrations).to.equal(2);
    expect(
      (
        el.shadowRoot!.querySelector(
          '[data-option="disable_skill_shell"]'
        ) as HTMLInputElement
      ).checked
    ).to.equal(false);
    edit();
    preview();
    await waitUntil(() => !!el.shadowRoot!.querySelector('[data-download]'));
    expect(saved).to.deep.equal([3, 4]);
  });
  // Enforcement is a visible section with its real state, not a collapsed
  // disclosure that only exports a file.
  it('heads with Enforcement, its delivery state and the reasons it failed', async () => {
    const el = await mount({
      policyLoader: async () => ({
        ...policy(),
        options: { ...policy().options, deliver_to_devices: true },
      }),
    });
    const root = el.shadowRoot!;
    expect(root.querySelector('h2')!.textContent).to.equal('Enforcement');
    await waitUntil(() =>
      root.querySelector('[data-state="on"]')?.textContent?.includes('2 of')
    );
    const state = root
      .querySelector('[data-state]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(state).to.contain('Delivered to 2 of 3 devices');
    expect(state).to.contain('not delivered on 1');
    expect(root.textContent).to.contain('needs administrator');
    expect(
      (
        root.querySelector(
          '[data-delivery="deliver_to_devices"]'
        ) as HTMLInputElement
      ).checked
    ).to.equal(true);
  });

  // protects=filming defect 1; fails_when=runtime denial on with delivery
  // off reads "Off ... recorded but not blocked" while Compliance says
  // Runtime denial On; no_claim=what devices enforce.
  it('says On when only runtime denial blocks', async () => {
    const el = await mount({
      policyLoader: async () => ({
        ...policy(),
        options: { ...policy().options, deny_unapproved_at_runtime: true },
      }),
    });
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('[data-state="on"]'));
    const state = root
      .querySelector('[data-state]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(state).to.contain('Runtime denial on');
    expect(state).to.contain('Managed settings are not delivered to devices.');
    expect(state).not.to.contain('recorded');
  });

  it('saves the delivery switches without previewing', async () => {
    const saved: EnforcementPolicy[] = [];
    const el = await mount({
      saver: async (p: EnforcementPolicy) => {
        saved.push(p);
        return { ...p, revision: p.revision + 1 };
      },
    });
    const root = el.shadowRoot!;
    expect(root.querySelector('[data-state="off"]')).to.exist;
    const runtime = root.querySelector(
      '[data-delivery="deny_unapproved_at_runtime"]'
    ) as HTMLInputElement;
    runtime.click();
    await el.updateComplete;
    (root.querySelector('[data-save]') as HTMLButtonElement).click();
    await waitUntil(() => saved.length === 1);
    expect(saved[0].options.deny_unapproved_at_runtime).to.equal(true);
  });
});
