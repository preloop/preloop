import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { currentConsoleSession } from '../console-session';
import {
  startTestSession,
  endTestSession,
} from '../test-helpers/console-session';
import { takePendingAsk } from './agent-ask';
import './preloop-agent-deployer';
import type { PreloopAgentDeployer } from './preloop-agent-deployer';

/**
 * The deployer is the body of the "Deploy Governed Agent" dialog and of the
 * deploy path inside the onboarding wizard. It had no tests at all, so this
 * file pins what the redesign relies on: the step counter (including the
 * offset the wizard hands it), one primary action per step, the review block
 * before an irreversible action, the back routing between substeps, and the
 * phone layout.
 */
describe('PreloopAgentDeployer', () => {
  let fetchStub: sinon.SinonStub;

  const MODELS = [
    {
      id: 'm1',
      name: 'GPT-4o',
      provider_name: 'openai',
      model_kind: 'llm',
      model_identifier: 'gpt-4o',
    },
    {
      id: 'm2',
      name: 'Claude Sonnet',
      provider_name: 'anthropic',
      model_kind: 'llm',
      model_identifier: 'claude-sonnet',
    },
  ];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      async () =>
        new Response(JSON.stringify(MODELS), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
    );
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  const PHONE_WIDTH = 390;

  async function mount(
    attrs: { hideBack?: boolean; stepOffset?: number; width?: number } = {}
  ): Promise<PreloopAgentDeployer> {
    const host = (await fixture(html`
      <div style="width: ${attrs.width || 900}px;">
        <preloop-agent-deployer
          ?hide-back-button=${attrs.hideBack ?? false}
          .stepOffset=${attrs.stepOffset ?? 0}
          .aiModels=${MODELS}
          .edition=${'enterprise'}
          .isAdmin=${true}
        ></preloop-agent-deployer>
      </div>
    `)) as HTMLElement;
    const el = host.querySelector(
      'preloop-agent-deployer'
    ) as PreloopAgentDeployer;
    await el.updateComplete;
    return el;
  }

  it('keeps help available when the wizard hands off to deployment', async () => {
    startTestSession(true);
    try {
      currentConsoleSession()!.agentOffered = true;
      const el = await mount();
      el.shadowRoot!.querySelector<HTMLElement>(
        '[data-testid=agent-setup-help]'
      )!.click();
      expect(takePendingAsk('account')?.text).to.include(
        'Choose where the agent runs'
      );
    } finally {
      endTestSession();
    }
  });

  function stepText(el: PreloopAgentDeployer): string {
    return (
      el.shadowRoot?.querySelector('.wizard-step-count')?.textContent || ''
    )
      .replace(/\s+/g, ' ')
      .trim();
  }

  function cardByText(
    el: PreloopAgentDeployer,
    text: string
  ): HTMLElement | undefined {
    return (
      Array.from(
        el.shadowRoot?.querySelectorAll('.wizard-option-button') || []
      ) as HTMLElement[]
    ).find((b) => b.textContent?.includes(text));
  }

  async function goTo(
    el: PreloopAgentDeployer,
    step: string
  ): Promise<PreloopAgentDeployer> {
    (el as any).deploySubStep = step;
    el.requestUpdate();
    await el.updateComplete;
    return el;
  }

  it('numbers its own steps and draws a rail only where the total is known', async () => {
    const el = await mount({ hideBack: true });
    expect(stepText(el)).to.equal('Step 1');
    expect(el.shadowRoot?.querySelector('.wizard-step-rail')).to.equal(null);

    cardByText(el, 'Deploy on an existing host')!.click();
    await el.updateComplete;
    expect((el as any).deploySubStep).to.equal('existing-host-method');
    expect(stepText(el)).to.equal('Step 2');

    cardByText(el, 'SSH access')!.click();
    await el.updateComplete;
    expect((el as any).deploySubStep).to.equal('ssh-config');
    expect(stepText(el)).to.contain('Step 3 of 3');
    const rail = el.shadowRoot?.querySelector(
      '.wizard-step-rail'
    ) as HTMLElement;
    expect(rail.children.length).to.equal(3);
    expect(rail.querySelectorAll('.done').length).to.equal(3);
  });

  it('continues the wizard count when the wizard hands over mid-path', async () => {
    // The wizard reaches the deployer after choose + deploy-type, so the first
    // deployer screen is step 3, not step 1 all over again.
    const el = await mount({ stepOffset: 2 });
    expect(stepText(el)).to.equal('Step 3');
    await goTo(el, 'ssh-config');
    expect(stepText(el)).to.contain('Step 5 of 5');
  });

  it('hides Back on the first step when the host owns the exit', async () => {
    const hidden = await mount({ hideBack: true });
    expect(hidden.shadowRoot?.querySelector('.wizard-back')).to.equal(null);

    const shown = await mount({ hideBack: false });
    expect(shown.shadowRoot?.querySelector('.wizard-back')).to.exist;

    let cancelled = false;
    shown.addEventListener('deploy-cancel', () => (cancelled = true));
    (shown.shadowRoot?.querySelector('.wizard-back') as HTMLElement).click();
    await shown.updateComplete;
    expect(cancelled, 'first-step Back cancels').to.equal(true);
  });

  it('routes Back from a leaf step to the branch above it', async () => {
    const el = await mount({ hideBack: true });
    await goTo(el, 'ssh-config');
    (el.shadowRoot?.querySelector('.wizard-back') as HTMLElement).click();
    await el.updateComplete;
    expect((el as any).deploySubStep).to.equal('existing-host-method');

    await goTo(el, 'cli-install');
    (el.shadowRoot?.querySelector('.wizard-back') as HTMLElement).click();
    await el.updateComplete;
    expect((el as any).deploySubStep).to.equal('existing-host-method');

    await goTo(el, 'fresh-vm-premium');
    (el.shadowRoot?.querySelector('.wizard-back') as HTMLElement).click();
    await el.updateComplete;
    expect((el as any).deploySubStep).to.equal('agent-host');
  });

  it('keeps one primary action per step and blocks deploy until SSH is complete', async () => {
    const el = await mount({ hideBack: true });
    await goTo(el, 'ssh-config');

    const actions = el.shadowRoot?.querySelector(
      '.wizard-actions'
    ) as HTMLElement;
    const primaries = actions.querySelectorAll('sl-button[variant="primary"]');
    expect(primaries.length).to.equal(1);
    expect(primaries[0].textContent?.trim()).to.equal('Deploy agent');
    expect(
      (primaries[0] as HTMLElement & { disabled: boolean }).disabled
    ).to.equal(true);

    (el as any).sshHost = '192.168.1.100';
    (el as any).sshUsername = 'ubuntu';
    (el as any).sshPassword = 'secret';
    (el as any).sshHostKey = 'ssh-ed25519 AAAA-test';
    el.requestUpdate();
    await el.updateComplete;
    const enabled = el.shadowRoot?.querySelector(
      '.wizard-actions sl-button[variant="primary"]'
    ) as HTMLElement & { disabled: boolean };
    expect(enabled.disabled).to.equal(false);
  });

  it('summarises the deployment before the button that starts it', async () => {
    const el = await mount({ hideBack: true });
    (el as any).sshHost = '192.168.1.100';
    (el as any).sshUsername = 'ubuntu';
    (el as any).deployModel = 'm1';
    await goTo(el, 'ssh-config');

    const summary = (
      el.shadowRoot?.querySelector('.wizard-summary')?.textContent || ''
    ).replace(/\s+/g, ' ');
    expect(summary).to.contain('ubuntu@192.168.1.100:22');
    expect(summary).to.contain('GPT-4o');
    expect(summary).to.contain('Password');

    await goTo(el, 'fresh-vm-premium');
    const vmSummary = (
      el.shadowRoot?.querySelector('.wizard-summary')?.textContent || ''
    ).replace(/\s+/g, ' ');
    expect(vmSummary).to.contain('Standard (2 vCPU, 8GB RAM)');
    expect(vmSummary).not.to.contain('VNC');
  });

  it('renders the provisioning log from theme tokens and finishes with one action', async () => {
    const el = await mount({ hideBack: true });
    (el as any).isBooting = true;
    (el as any).deploymentSucceeded = true;
    (el as any).bootLogs = [
      '[ssh] Connecting to target host...',
      'SUCCESS: Persistent governed agent node successfully activated via SSH!',
    ];
    el.requestUpdate();
    await el.updateComplete;

    const log = el.shadowRoot?.querySelector('.boot-log') as HTMLElement;
    expect(log, 'log block').to.exist;
    expect(log.getAttribute('role')).to.equal('log');
    expect(log.querySelectorAll('.boot-log-line').length).to.equal(2);
    expect(log.querySelectorAll('.boot-log-line.success').length).to.equal(1);
    // No inline colour literals survive on the log or its lines.
    expect(log.getAttribute('style')).to.equal(null);

    let done = false;
    el.addEventListener('deploy-wizard-done', () => (done = true));
    const finish = el.shadowRoot?.querySelector(
      '.wizard-actions sl-button[variant="primary"]'
    ) as HTMLElement;
    expect(finish.textContent?.trim()).to.equal('View the connected agent');
    finish.click();
    await el.updateComplete;
    expect(done).to.equal(true);
  });

  it('includes the selected model in CLI install and separate onboard commands', async () => {
    const el = await mount();
    (el as any).deployModel = 'm2';
    await goTo(el, 'cli-install');
    const commands = Array.from(
      el.shadowRoot!.querySelectorAll('.command-code')
    ).map((node) => node.textContent || '');
    expect(
      commands.some((command) =>
        command.includes(
          "install-runtime hermes -y --model 'anthropic/claude-sonnet'"
        )
      )
    ).to.equal(true);
    expect(
      commands.some((command) =>
        command.includes(
          "agents onboard hermes -y --model 'anthropic/claude-sonnet'"
        )
      )
    ).to.equal(true);
    expect(el.shadowRoot!.querySelector('sl-select[label="AI model"]')).to
      .exist;
  });

  it('shell quotes configured gateway aliases in copyable commands', async () => {
    const el = await mount();
    el.aiModels = [
      {
        ...MODELS[0],
        meta_data: { gateway: { model_alias: "team's $(echo unsafe) model" } },
      },
    ] as any;
    (el as any).deployModel = 'm1';
    await goTo(el, 'cli-install');
    const command = (el as any).runtimeInstallAndOnboardCommand('openclaw');
    expect(command).to.contain("--model 'team'\\''s $(echo unsafe) model'");
  });

  it('submits real SSH credentials and only emits the server-confirmed agent', async () => {
    const el = await mount();
    Object.assign(el, {
      sshHost: 'example.org',
      sshUsername: 'ubuntu',
      sshPassword: 'secret',
      sshHostKey: 'ssh-ed25519 AAAA',
      deployModel: 'm1',
    });
    const success = sinon.spy();
    el.addEventListener('deploy-agent-success', success);
    let resolveRequest!: (response: Response) => void;
    fetchStub.callsFake((_url: string, options?: RequestInit) =>
      options?.method === 'POST'
        ? new Promise<Response>((resolve) => {
            resolveRequest = resolve;
          })
        : Promise.resolve(new Response(JSON.stringify({ gcp: true })))
    );
    const pending = (el as any).startSshDeployBootSequence();
    await el.updateComplete;
    expect(success.called).to.equal(false);
    const post = fetchStub
      .getCalls()
      .find((call) => call.args[1]?.method === 'POST')!;
    const body = JSON.parse(post.args[1].body);
    expect(body.ssh.host_key).to.equal('ssh-ed25519 AAAA');
    expect(body.model_id).to.equal('m1');
    expect(body.idempotency_key).to.be.a('string');
    const agent = { id: 'confirmed-agent', display_name: 'Hermes' };
    resolveRequest(
      new Response(
        JSON.stringify({ status: 'succeeded', agent, logs: ['Installed'] })
      )
    );
    await pending;
    expect(success.calledOnce).to.equal(true);
    expect(success.firstCall.args[0].detail.agent).to.deep.equal(agent);
    expect((el as any).sshPassword).to.equal('');
  });

  async function deployWith(
    el: PreloopAgentDeployer,
    response: Record<string, unknown>
  ): Promise<Record<string, unknown>> {
    Object.assign(el, {
      sshHost: 'example.org',
      sshUsername: 'ubuntu',
      sshPassword: 'secret',
      sshHostKey: 'ssh-ed25519 AAAA',
      deployModel: 'm1',
    });
    fetchStub.callsFake((_url: string, options?: RequestInit) =>
      Promise.resolve(
        new Response(
          JSON.stringify(options?.method === 'POST' ? response : { gcp: true })
        )
      )
    );
    await (el as any).startSshDeployBootSequence();
    await el.updateComplete;
    const post = fetchStub
      .getCalls()
      .find((call) => call.args[1]?.method === 'POST')!;
    return JSON.parse(post.args[1].body);
  }

  const DEPLOYED = {
    status: 'succeeded',
    agent: { id: 'a1', display_name: 'Hermes' },
    logs: ['Installed'],
  };

  it('offers a desktop install, off by default, on both deploy forms (#1359)', async () => {
    const el = await mount();
    for (const step of ['ssh-config', 'fresh-vm-premium']) {
      await goTo(el, step);
      const box = el.shadowRoot!.querySelector(
        'sl-checkbox.desktop-option'
      ) as any;
      expect(box, step).to.exist;
      expect(box.checked).to.equal(false);
      expect(box.disabled).to.equal(false);
      expect(box.textContent).to.contain('Install a desktop');
      expect(box.getAttribute('help-text')).to.contain('localhost only');
    }
  });

  it('leaves the payload unchanged when the desktop box is unticked', async () => {
    const el = await mount();
    const body = await deployWith(el, DEPLOYED);
    expect(Object.keys(body).sort()).to.deep.equal([
      'compute_size',
      'idempotency_key',
      'model_id',
      'runtime',
      'ssh',
      'target',
    ]);
  });

  it('sends desktop: true and shows the installed desktop stage', async () => {
    const el = await mount();
    await goTo(el, 'ssh-config');
    const box = el.shadowRoot!.querySelector(
      'sl-checkbox.desktop-option'
    ) as any;
    box.checked = true;
    box.dispatchEvent(new CustomEvent('sl-change'));
    const body = await deployWith(el, { ...DEPLOYED, desktop: 'installed' });
    expect(body.desktop).to.equal(true);
    expect(el.shadowRoot!.textContent).to.contain('Desktop installed');
    expect(el.shadowRoot!.querySelector('.boot-log-line.warning')).to.equal(
      null
    );
  });

  it('warns about a failed desktop stage without failing the deployment', async () => {
    const el = await mount();
    (el as any).deployDesktop = true;
    const success = sinon.spy();
    el.addEventListener('deploy-agent-success', success);
    await deployWith(el, { ...DEPLOYED, desktop: 'failed' });
    expect(success.calledOnce).to.equal(true);
    const warning = el.shadowRoot!.querySelector('.boot-log-line.warning');
    expect(warning?.textContent).to.contain('Desktop install failed');
    expect(el.shadowRoot!.textContent).to.contain('Agent node provisioned');
  });

  it('shows server failures without fabricated success or agent inventory', async () => {
    const el = await mount();
    const success = sinon.spy();
    el.addEventListener('deploy-agent-success', success);
    fetchStub.resolves(
      new Response(JSON.stringify({ detail: 'SSH host key mismatch' }), {
        status: 502,
      })
    );
    await (el as any).startSshDeployBootSequence();
    await el.updateComplete;
    expect(success.called).to.equal(false);
    expect(el.shadowRoot!.textContent).to.contain('SSH host key mismatch');
    expect(el.shadowRoot!.textContent).to.contain(
      'Back to deployment settings'
    );
    expect(el.shadowRoot!.querySelector('sl-spinner')).to.equal(null);
  });

  it('shows configured cloud provisioning on a self-hosted community instance', async () => {
    let releaseCapabilities!: () => void;
    const capabilities = new Promise<void>((resolve) => {
      releaseCapabilities = resolve;
    });
    fetchStub.callsFake(async () => {
      await capabilities;
      return new Response(JSON.stringify({ ssh: true, gcp: true }));
    });
    const el = await mount();
    el.edition = 'oss';
    await el.updateComplete;
    expect(cardByText(el, 'Deploy on a fresh cloud VM')).to.exist;
    releaseCapabilities();
    await waitUntil(
      () => (el as any).gcpConfigured,
      'Deployment capabilities did not finish loading'
    );
    await el.updateComplete;
    const cloud = cardByText(el, 'Deploy on a fresh cloud VM');
    expect(cloud).to.exist;
    cloud!.click();
    await el.updateComplete;
    expect((el as any).deploySubStep).to.equal('fresh-vm-premium');
  });

  it('accepts a cloud edition through the public string attribute', async () => {
    const el = await mount();
    el.setAttribute('edition', 'cloud');
    await el.updateComplete;
    expect(el.edition).to.equal('cloud');
  });

  for (const edition of ['oss', 'cloud', 'enterprise'] as const) {
    it(`shows the correct unconfigured VM dialog for ${edition}`, async () => {
      const el = await mount();
      el.edition = edition;
      (el as any).gcpConfigured = false;
      await el.updateComplete;
      cardByText(el, 'Deploy on a fresh cloud VM')!.click();
      await el.updateComplete;
      const open = el.shadowRoot!.querySelector('sl-dialog[open]')!;
      expect(open.getAttribute('label')).to.equal(
        edition === 'cloud'
          ? 'Contact support'
          : edition === 'oss'
            ? 'Unlock cloud VM provisioning'
            : 'Set up a compute backend'
      );
      if (edition === 'cloud')
        expect(open.textContent).not.to.contain('server environment variables');
    });
  }

  it('uses a separate branded support destination for Cloud', async () => {
    const original = (window as any).BRAND_CONFIG;
    (window as any).BRAND_CONFIG = {
      support_url: 'https://example.com/support',
      report_issue_url: 'https://example.com/issues',
    };
    try {
      const el = await mount();
      el.edition = 'cloud';
      (el as any).gcpConfigured = false;
      await el.updateComplete;
      cardByText(el, 'Deploy on a fresh cloud VM')!.click();
      await el.updateComplete;
      const button = el.shadowRoot!.querySelector(
        'sl-dialog[label="Contact support"] sl-button'
      )!;
      expect(button.getAttribute('href')).to.equal(
        'https://example.com/support'
      );
    } finally {
      (window as any).BRAND_CONFIG = original;
    }
  });

  it('does not overflow horizontally at 390px on any step', async () => {
    const steps = [
      'agent-host',
      'existing-host-method',
      'cli-install',
      'ssh-config',
      'fresh-vm-premium',
    ];
    for (const step of steps) {
      const el = await mount({ hideBack: true, width: PHONE_WIDTH });
      await goTo(el, step);
      const shell = el.shadowRoot?.querySelector(
        '.wizard-shell'
      ) as HTMLElement;
      expect(shell.scrollWidth, `${step}: shell`).to.be.at.most(
        PHONE_WIDTH + 1
      );
      const right = el.getBoundingClientRect().right;
      Array.from(el.shadowRoot?.querySelectorAll('*') || []).forEach((node) => {
        const rect = (node as HTMLElement).getBoundingClientRect();
        if (rect.width === 0) {
          return;
        }
        expect(
          Math.round(rect.right),
          `${step}: ${(node as HTMLElement).className || node.tagName}`
        ).to.be.at.most(Math.round(right) + 1);
      });
      Array.from(
        el.shadowRoot?.querySelectorAll('.command-code') || []
      ).forEach((code) => {
        const box = code as HTMLElement;
        expect(box.scrollWidth, `${step}: command block`).to.be.at.most(
          box.clientWidth + 1
        );
      });
    }
  });
});
