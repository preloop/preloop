import { takePendingAsk } from './agent-ask';
import { currentConsoleSession } from '../console-session';
import {
  html,
  fixture,
  fixtureCleanup,
  expect,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys } from '@web/test-runner-commands';
import type SlButton from '@shoelace-style/shoelace/dist/components/button/button.js';

import {
  startTestSession,
  endTestSession,
} from '../test-helpers/console-session';
import './preloop-deploy-wizard';
import { getUserProfile, invalidateUserProfileCache } from '../api';
import { Router } from '../router';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import type { PreloopDeployWizard } from './preloop-deploy-wizard';

const memberProfile = {
  id: 'member-a',
  account_id: 'workspace',
  permissions: null,
};

function enter(root: ShadowRoot, selector: string, value: string): void {
  const field = root.querySelector<HTMLInputElement>(selector)!;
  expect(field, selector).to.exist;
  field.value = value;
  field.dispatchEvent(
    new Event(field.localName === 'sl-select' ? 'sl-change' : 'sl-input')
  );
}

function primary(el: PreloopDeployWizard): SlButton {
  return el.shadowRoot!.querySelector<SlButton>(
    '.wizard-actions sl-button[variant="primary"]'
  )!;
}

async function continueToModels(el: PreloopDeployWizard): Promise<void> {
  // The name form renders before the profile and assignment checks settle.
  await waitUntil(() => primary(el)?.disabled === false, 'Continue enabled');
  expect(primary(el).textContent?.trim()).to.equal('Continue');
  primary(el).click();
  await el.updateComplete;
  expect(primary(el).textContent?.trim()).to.equal(
    'Register agent & mint credential'
  );
}

function expectNoWrites(fetchStub: sinon.SinonStub): void {
  const methods = fetchStub
    .getCalls()
    .map((call) => call.args[1]?.method ?? 'GET');
  expect(methods.filter((method) => method !== 'GET')).to.be.empty;
}

describe('Custom setup dialog focus', () => {
  let wizard: PreloopDeployWizard;
  let root: ShadowRoot;
  let opener: SlButton;
  let reads: sinon.SinonStub;

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test');
    invalidateUserProfileCache();
    reads = sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      if ((init?.method ?? 'GET') !== 'GET')
        throw new Error('Unexpected write');
      const path = String(url);
      if (path.endsWith('/users/me'))
        return Response.json({ ...memberProfile, is_account_owner: true });
      if (path.endsWith('/tool-sets'))
        return Response.json([
          {
            id: 'selection',
            slug: 'docs',
            name: 'Documents',
            enabled: true,
            include_builtins: true,
            members: [],
          },
        ]);
      if (path.endsWith('/tools/summary'))
        return Response.json([
          { source: 'builtin', name: 'list_items', read_only_hint: true },
        ]);
      return Response.json([]);
    });
    const dialog = await fixture(
      html`<sl-dialog open label="Connect an agent">
        <preloop-deploy-wizard
          initial-path="custom"
          .modelsFromHost=${true}
          .initialSetSlug=${'docs'}
        ></preloop-deploy-wizard>
      </sl-dialog>`
    );
    wizard = dialog.querySelector<PreloopDeployWizard>(
      'preloop-deploy-wizard'
    )!;
    root = wizard.shadowRoot!;
    await waitUntil(() => root.querySelector('[name="display_name"]'));
    enter(root, '[name="display_name"]', 'Example reviewer');
    await waitUntil(() => primary(wizard)?.disabled === false);
    await primary(wizard).updateComplete;
    opener = root.querySelector<SlButton>('[data-create-set]')!;
  });

  afterEach(() => {
    fixtureCleanup();
    sinon.restore();
    invalidateUserProfileCache();
    localStorage.removeItem('accessToken');
    expectNoWrites(reads);
  });

  async function advance(): Promise<void> {
    const button = primary(wizard);
    expect(button.textContent?.trim()).to.equal('Continue');
    button.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => root.querySelector('.wizard-summary'));
  }

  async function openEditor(): Promise<ShadowRoot> {
    opener.focus();
    await sendKeys({ press: 'Enter' });
    const editor = () => root.querySelector('tool-sets-panel')?.shadowRoot;
    await waitUntil(() => editor()?.querySelector('form'));
    return editor()!;
  }

  it('focuses the Models heading and tabs into the review', async () => {
    await advance();
    expect(root.activeElement).to.equal(root.querySelector('.wizard-title'));
    await sendKeys({ press: 'Tab' });
    expect(root.activeElement).to.equal(root.querySelector('sl-switch'));
  });

  it('returns to the populated agent name on Back', async () => {
    await advance();
    root.querySelector<SlButton>('.wizard-back')!.focus();
    await sendKeys({ press: 'Enter' });
    const name = root.querySelector('[name="display_name"]');
    expect(name).to.have.property('value', 'Example reviewer');
    expect(root.activeElement).to.equal(name);
    await sendKeys({ press: 'Tab' });
    expect(root.activeElement).to.equal(root.querySelector('[name="usage"]'));
  });

  it('focuses the name in the inline tool set dialog', async () => {
    const editor = await openEditor();
    expect(editor.activeElement).to.equal(
      editor.querySelector('sl-input[label="Name"]')
    );
  });

  async function cancelEditor(editor: ShadowRoot): Promise<void> {
    editor
      .querySelector<SlButton>('footer sl-button:not([variant="primary"])')!
      .focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => !root.querySelector('tool-sets-panel'));
  }

  it('returns to the same opener after cancelling the editor', async () => {
    await cancelEditor(await openEditor());
    expect(root.activeElement).to.equal(opener);
    expect(root.querySelector('[label="Tool set"]')).to.have.property(
      'value',
      'selection'
    );
    await sendKeys({ press: 'Tab' });
    expect(root.activeElement).to.equal(root.querySelector('sl-switch'));
  });

  it('respects a focus change during editor dismissal', async () => {
    const editor = await openEditor();
    const name = root.querySelector<HTMLElement>('[name="display_name"]')!;
    let moved = false;
    editor.querySelector('sl-dialog')!.addEventListener('sl-hide', () => {
      queueMicrotask(() => {
        name.focus();
        moved = root.activeElement === name;
        name.blur();
      });
    });
    await cancelEditor(editor);
    expect(moved).to.be.true;
    expect(root.activeElement).not.to.equal(opener);
  });

  it('leaves a different field alone while the catalogue loads', async () => {
    let release!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      release = resolve;
    });
    reads.withArgs(sinon.match(/\/mcp-servers$/)).returns(pending);
    opener.focus();
    await sendKeys({ press: 'Enter' });
    await waitUntil(() => opener.disabled);
    const name = root.querySelector<HTMLElement>('[name="display_name"]')!;
    name.focus();
    expect(root.activeElement).to.equal(name);
    release(Response.json([]));
    await waitUntil(() => !opener.loading);
    expect(root.querySelector('tool-sets-panel')).to.be.null;
    expect(root.activeElement).to.equal(name);
  });
});

describe('PreloopDeployWizard custom agent path', () => {
  function stubProfile(admin = false): void {
    fetchStub
      .withArgs(sinon.match(/\/auth\/users\/me$/))
      .callsFake(async () =>
        Response.json({ ...memberProfile, is_account_owner: admin })
      );
  }

  function stubChoices(): sinon.SinonStub {
    stubProfile(true);
    return fetchStub.withArgs(
      sinon.match(/\/(tool-sets(\/callers)?|tools\/summary|mcp-servers)$/)
    );
  }

  let fetchStub: sinon.SinonStub;
  let confirmStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = sinon.stub(window, 'fetch');
    // Default: AI models call (made in connectedCallback) and anything else.
    fetchStub.callsFake(
      async () =>
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
    );
    invalidateUserProfileCache();
    stubProfile();
    confirmStub = sinon.stub(window, 'confirm');
  });

  afterEach(() => {
    // Cancel any in-flight first-data polling so timers from one test cannot
    // fire fetches during the next (which, with cleared tokens, would trigger
    // an auth redirect and reload the page).
    document
      .querySelectorAll('preloop-deploy-wizard')
      .forEach((el) => (el as any).cancelFirstDataPolling?.());
    fetchStub.restore();
    confirmStub.restore();
    localStorage.clear();
  });

  const issued = {
    id: 'cred-1',
    api_key_id: 'key-1',
    created_by_user_id: 'member-1',
    last_issued_at: '2026-01-01T00:00:00',
    status: 'active',
  };
  const pending = {
    agent_id: 'agent-123',
    owner_user_id: 'member-1',
    credential_id: issued.id,
    api_key_id: issued.api_key_id,
    last_issued_at: issued.last_issued_at,
    model_succeeded: false,
    mcp_succeeded: false,
  };

  function stubApi(opts?: {
    agentId?: string;
    token?: string;
    failRegister?: boolean;
    failMint?: boolean;
    legacyMint?: boolean;
    onMint?: () => void;
    failBindings?: boolean;
    failTags?: boolean;
    selection?: { id: string };
    // Active members returned by the owner recheck before registration.
    owners?: string[];
    check?: () => Promise<Response>;
  }) {
    const agentId = opts?.agentId || 'agent-123';
    const token = opts?.token || 'pl_gw_secret_token_value';
    invalidateUserProfileCache();
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (
          opts?.selection &&
          url.endsWith('/tool-sets/selection/' + opts.selection.id)
        )
          return Response.json(opts.selection);

        if (url.endsWith('/tool-sets/callers'))
          return Response.json(
            (opts?.owners ?? []).map((id) => ({ kind: 'users', id, name: id }))
          );
        if (url.endsWith('/credentials/cred-1/first-use'))
          return opts?.check?.() ?? Response.json(pending);

        // Model bindings replace.
        if (
          /\/api\/v1\/agents\/[^/]+\/model-bindings$/.test(url) &&
          method === 'PUT'
        ) {
          if (opts?.failBindings) {
            return new Response(JSON.stringify({ detail: 'Bindings failed' }), {
              status: 400,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        // Tags update: PATCH /agents/{id}. Checked before the GET poll matcher
        // and the bare /agents POST since those gate on different methods.
        if (/\/api\/v1\/agents\/[^/?]+$/.test(url) && method === 'PATCH') {
          if (opts?.failTags) {
            return new Response(JSON.stringify({ detail: 'Tags failed' }), {
              status: 400,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          return new Response(
            JSON.stringify({
              id: agentId,
              display_name: 'My Agent',
              tags: {},
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (url.endsWith('/credentials') && method === 'GET') {
          return Response.json([
            { ...issued, last_used_at: '2026-01-01T00:00:00Z' },
          ]);
        }

        // Credential mint must be checked before the bare /agents POST.
        if (
          /\/api\/v1\/agents\/[^/]+\/credentials$/.test(url) &&
          method === 'POST'
        ) {
          opts?.onMint?.();
          if (opts?.failMint) {
            return new Response(JSON.stringify({ detail: 'Mint failed' }), {
              status: 400,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          return new Response(
            JSON.stringify({
              credential: {
                ...(opts?.legacyMint ? { id: issued.id } : issued),
                name: 'c',
                scopes: ['mcp:read', 'mcp:write'],
              },
              token,
            }),
            { status: 201, headers: { 'Content-Type': 'application/json' } }
          );
        }

        // A failed MCP call contributes to total_requests. It cannot
        // establish first use, even if authentication updated last_used_at.
        if (/\/api\/v1\/agents\/[^/?]+(\?|$)/.test(url) && method === 'GET')
          return Response.json({
            agent: { id: agentId, total_requests: 1 },
            aggregate: { total_requests: 1, failed_requests: 1 },
          });

        if (/\/api\/v1\/agents$/.test(url) && method === 'POST') {
          if (opts?.failRegister) {
            return new Response(JSON.stringify({ detail: 'Register failed' }), {
              status: 400,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          return new Response(
            JSON.stringify({
              id: agentId,
              display_name: 'My Agent',
              session_source_type: 'custom',
              owner_user_id: 'member-1',
              lifecycle_state: 'active',
            }),
            { status: 201, headers: { 'Content-Type': 'application/json' } }
          );
        }

        // AI models / fallback.
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    );
  }

  // A gateway-enabled AI model fixture matching what getAIModels() returns.
  function gatewayModel(
    id: string,
    name: string,
    alias?: string
  ): Record<string, unknown> {
    return {
      id,
      name,
      provider_name: 'openai',
      model_kind: 'llm',
      model_identifier: name,
      meta_data: { gateway: { enabled: true, model_alias: alias } },
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    };
  }

  async function createWizard(
    modelsFromHost = false
  ): Promise<PreloopDeployWizard> {
    const el = (await fixture(
      html`<preloop-deploy-wizard
        .modelsFromHost=${modelsFromHost}
      ></preloop-deploy-wizard>`
    )) as PreloopDeployWizard;
    await getUserProfile();
    await el.updateComplete;
    return el;
  }

  it('does not fetch /ai-models when the host already owns that list', async () => {
    await fixture(
      html`<preloop-deploy-wizard
        ?modelsFromHost=${true}
      ></preloop-deploy-wizard>`
    );
    const modelCalls = fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/api/v1/ai-models'));
    expect(modelCalls).to.eql([]);
  });

  function findCardByText(
    el: PreloopDeployWizard,
    text: string
  ): HTMLElement | undefined {
    const buttons = Array.from(
      el.shadowRoot?.querySelectorAll('.wizard-option-button') || []
    ) as HTMLElement[];
    return buttons.find((b) => b.textContent?.includes(text));
  }

  // The custom-agent path now lives behind the "Govern Existing Agents"
  // sub-choice. Click into govern, then the "In my own application" card.
  async function goToGovern(el: PreloopDeployWizard): Promise<void> {
    const governCard = findCardByText(el, 'Govern Existing Agents');
    expect(governCard, 'govern card should exist').to.exist;
    governCard!.click();
    await el.updateComplete;
  }

  async function findCustomCard(
    el: PreloopDeployWizard
  ): Promise<HTMLElement | undefined> {
    await goToGovern(el);
    return findCardByText(el, 'In my own application');
  }

  async function enterCustom(el: PreloopDeployWizard): Promise<void> {
    (await findCustomCard(el))!.click();
    await el.updateComplete;
    await waitUntil(() => !(el as any).customChoicesLoading);
  }

  it('choose screen shows two cards: govern existing and deploy new', async () => {
    const el = await createWizard();
    expect((el as any).onboardingPath).to.equal('choose');
    const cards = Array.from(
      el.shadowRoot?.querySelectorAll('.wizard-option-button') || []
    ) as HTMLElement[];
    expect(cards.length).to.equal(2);
    expect(findCardByText(el, 'Govern Existing Agents')).to.exist;
    expect(findCardByText(el, 'Deploy New Agents')).to.exist;
    // The custom-agent card is no longer a top-level choice.
    expect(findCardByText(el, 'In my own application')).to.not.exist;
  });

  it('govern sub-choice offers CLI autodiscovery and connect-custom, routing correctly', async () => {
    const el = await createWizard();
    await goToGovern(el);
    expect((el as any).onboardingPath).to.equal('govern');

    const cliCard = findCardByText(el, 'On this computer');
    const customCard = findCardByText(el, 'In my own application');
    expect(cliCard, 'cli card').to.exist;
    expect(customCard, 'custom card').to.exist;

    cliCard!.click();
    await el.updateComplete;
    expect((el as any).onboardingPath).to.equal('cli');
    expect(el.shadowRoot?.textContent).to.contain(
      `https://preloop.ai/install/cli | PRELOOP_URL='${window.location.origin}' sh`
    );
  });

  it('restores the CLI step on remount and keeps one installer command', async () => {
    const url = window.location.href;
    try {
      const mount = () =>
        fixture<PreloopDeployWizard>(
          html`<preloop-deploy-wizard
            initial-path="govern"
            remember-onboarding
          ></preloop-deploy-wizard>`
        );
      const first = await mount();
      findCardByText(first, 'On this computer')!.click();
      await first.updateComplete;
      expect(
        new URL(window.location.href).searchParams.get('onboard')
      ).to.equal('cli');
      first.remove();
      const restored = await mount();
      expect(
        restored.shadowRoot!.querySelectorAll('.command-row')
      ).to.have.length(1);
      expect(
        restored.shadowRoot!.querySelector('.command-row')?.textContent
      ).to.include(
        `https://preloop.ai/install/cli | PRELOOP_URL='${window.location.origin}' sh`
      );
      expect(restored.shadowRoot!.textContent).to.include('approval hooks');
      expect(restored.shadowRoot!.textContent).to.include('Preloop runner');
    } finally {
      history.replaceState(history.state, '', url);
    }
  });

  it('routes from the govern sub-choice into the custom path', async () => {
    const el = await createWizard();
    const card = await findCustomCard(el);
    expect(card, 'custom card should exist').to.exist;
    expect(card!.textContent).to.contain(
      'Set the gateway URL and a private key in your server or SDK.'
    );

    card!.click();
    await el.updateComplete;

    expect((el as any).onboardingPath).to.equal('custom');
    expect((el as any).customSubStep).to.equal('name');
    const nameInput = el.shadowRoot?.querySelector(
      'sl-input[name="display_name"]'
    );
    expect(nameInput).to.exist;
  });

  it('initial-path deep-links land directly on cli, custom, and govern', async () => {
    const cliEl = (await fixture(
      html`<preloop-deploy-wizard initial-path="cli"></preloop-deploy-wizard>`
    )) as PreloopDeployWizard;
    await cliEl.updateComplete;
    expect((cliEl as any).onboardingPath).to.equal('cli');
    expect(cliEl.shadowRoot?.textContent).to.contain(
      `https://preloop.ai/install/cli | PRELOOP_URL='${window.location.origin}' sh`
    );

    const customEl = (await fixture(
      html`<preloop-deploy-wizard
        initial-path="custom"
      ></preloop-deploy-wizard>`
    )) as PreloopDeployWizard;
    await customEl.updateComplete;
    expect((customEl as any).onboardingPath).to.equal('custom');
    expect((customEl as any).customSubStep).to.equal('name');

    const governEl = (await fixture(
      html`<preloop-deploy-wizard
        initial-path="govern"
      ></preloop-deploy-wizard>`
    )) as PreloopDeployWizard;
    await governEl.updateComplete;
    expect((governEl as any).onboardingPath).to.equal('govern');
    expect(findCardByText(governEl, 'On this computer')).to.exist;
    expect(findCardByText(governEl, 'In my own application')).to.exist;
  });

  async function governAs(permissions: string[]) {
    invalidateUserProfileCache();
    fetchStub
      .withArgs(sinon.match(/\/auth\/users\/me$/))
      .callsFake(async () => Response.json({ ...memberProfile, permissions }));
    const el = (await fixture(
      html`<preloop-deploy-wizard
        initial-path="govern"
      ></preloop-deploy-wizard>`
    )) as PreloopDeployWizard;
    await new Promise((resolve) => setTimeout(resolve, 30));
    await el.updateComplete;
    return el;
  }

  it('offers account admins the Claude Team path that needs no install', async () => {
    const el = await governAs(['manage_account']);
    const card = findCardByText(el, 'Managed Claude workspace');
    expect(card).to.exist;
    expect(card!.closest('[data-option="claude-org"]')).to.exist;
    const cancelled = new Promise((resolve) =>
      el.addEventListener('deploy-cancel', resolve, { once: true })
    );
    const go = sinon.stub(Router, 'go').returns(true);
    try {
      card!.click();
      await cancelled;
      expect(go.calledWith('/console/settings/claude-organization')).to.equal(
        true
      );
    } finally {
      go.restore();
      invalidateUserProfileCache();
    }
  });

  it('does not offer the Claude Team path to members who cannot use it', async () => {
    const el = await governAs(['view_agents']);
    expect(findCardByText(el, 'Managed Claude workspace')).to.not.exist;
    invalidateUserProfileCache();
  });

  it('back from cli/custom returns to the govern sub-choice', async () => {
    const el = await createWizard();
    await goToGovern(el);
    findCardByText(el, 'On this computer')!.click();
    await el.updateComplete;
    expect((el as any).onboardingPath).to.equal('cli');
    (el as any).handleBack();
    await el.updateComplete;
    expect((el as any).onboardingPath).to.equal('govern');

    findCardByText(el, 'In my own application')!.click();
    await el.updateComplete;
    expect((el as any).onboardingPath).to.equal('custom');
    (el as any).handleBack();
    await el.updateComplete;
    expect((el as any).onboardingPath).to.equal('govern');
  });

  it('back from the govern sub-choice returns to the choose screen', async () => {
    const el = await createWizard();
    await goToGovern(el);
    (el as any).handleBack();
    await el.updateComplete;
    expect((el as any).onboardingPath).to.equal('choose');
    expect(findCardByText(el, 'Govern Existing Agents')).to.exist;
    expect(findCardByText(el, 'Deploy New Agents')).to.exist;
  });

  it('happy path: registers, mints credential, and keeps the key separate from the example', async () => {
    const selection = {
      id: 'set-1',
      name: 'Support',
      slug: 'support',
      enabled: true,
      include_builtins: true,
      members: [],
    };
    stubApi({ agentId: 'agent-xyz', token: 'pl_gw_TESTTOKEN', selection });
    stubChoices().callsFake(async (url: string) => {
      if (url.endsWith('/tool-sets/callers'))
        return Response.json([
          { kind: 'users', id: 'member-1', name: 'Review operator' },
        ]);
      if (url.endsWith('/tool-sets')) return Response.json([selection]);
      return Response.json([{ name: 'list_projects', source: 'builtin' }]);
    });
    const el = await createWizard();
    await enterCustom(el);
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[value="member-1"]'));
    enter(root, '[label="Owner"]', 'member-1');
    enter(root, '[label="Tool set"]', 'set-1');
    enter(root, '[name="display_name"]', 'Support agent');
    await continueToModels(el);
    const review = root.querySelector('.wizard-summary')!.textContent!;
    for (const label of [
      'About to register',
      'Support agent',
      'Review operator',
      'Support (support)',
      'MCP tools and models',
      'shown once',
    ]) {
      expect(review).to.include(label);
    }
    expectNoWrites(fetchStub);
    primary(el).click();
    await waitUntil(() => !!root.querySelector('[data-key]'));

    // Verify POST /agents body.
    const registerCall = fetchStub
      .getCalls()
      .find(
        (c) =>
          /\/api\/v1\/agents$/.test(String(c.args[0])) &&
          (c.args[1] as RequestInit)?.method === 'POST'
      );
    expect(registerCall, 'register call').to.exist;
    const registerBody = JSON.parse(
      (registerCall!.args[1] as RequestInit).body as string
    );
    expect(registerBody.display_name).to.equal('Support agent');
    expect(registerBody.owner_user_id).to.equal('member-1');
    expect(registerBody.tool_set_id).to.equal('set-1');

    // Verify POST /agents/{id}/credentials body and path.
    const mintCall = fetchStub
      .getCalls()
      .find(
        (c) =>
          /\/api\/v1\/agents\/agent-xyz\/credentials$/.test(
            String(c.args[0])
          ) && (c.args[1] as RequestInit)?.method === 'POST'
      );
    expect(mintCall, 'mint call').to.exist;
    const mintBody = JSON.parse(
      (mintCall!.args[1] as RequestInit).body as string
    );
    expect(mintBody.name).to.be.a('string').and.not.be.empty;
    expect(mintBody.scopes).to.be.an('array');

    expect((el as any).customSubStep).to.equal('result');

    await waitUntil(() =>
      el.shadowRoot?.textContent?.includes('Agent registered')
    );

    const commands = Array.from(
      root.querySelectorAll<HTMLInputElement>('sl-copy-button')
    );
    expect(
      commands.some((b) => b.value === location.origin + '/mcp/v1/sets/support')
    ).to.be.true;
    expect(commands.every((b) => !b.value.includes('pl_gw_TESTTOKEN'))).to.be
      .true;
    expect(root.innerHTML).not.to.contain('pl_gw_TESTTOKEN');
    expect(root.textContent).to.contain('PRELOOP_GATEWAY_KEY');
    const keys = root.querySelectorAll<HTMLElement>('[data-key]');
    expect(keys).to.have.length(2);
    const copyEvent = sinon.spy();
    el.addEventListener('sl-copy', copyEvent);
    const write = sinon.stub(navigator.clipboard, 'writeText').resolves();
    try {
      write.onFirstCall().rejects();
      keys[0].click();
      await waitUntil(() => root.textContent!.includes('Could not copy'));
      expect((el as any).customCredentialToken).to.be.a('string');
      keys[0].click();
      keys[1].click();
      await waitUntil(() => root.textContent!.includes('Key copied'));
      expect(write.secondCall.args[0]).to.equal(
        'Authorization: Bearer pl_gw_TESTTOKEN'
      );
      expect(write.thirdCall.args[0]).to.equal('pl_gw_TESTTOKEN');
      expect(copyEvent.called).to.be.false;
      expect(
        JSON.stringify([localStorage, sessionStorage, fetchStub.args])
      ).not.to.contain('pl_gw_TESTTOKEN');
      el.remove();
      expect((el as any).customCredentialToken).to.equal(null);
      keys[1].click();
      expect(write.callCount).to.equal(3);
    } finally {
      write.restore();
    }
  });

  it('revokes an unpresented key if the wizard closes mid-mint', async () => {
    const el = await createWizard();
    stubApi({ onMint: () => el.remove() });
    await enterCustom(el);
    (el as any).customDisplayName = 'Application';
    await (el as any).handleCustomRegister();
    expect((el as any).customCredentialToken).to.equal(null);
    expect((el as any).customPolling).to.equal(false);
    const deletes = fetchStub
      .getCalls()
      .filter((c) => c.args[1]?.method === 'DELETE');
    expect(deletes).to.have.length(1);
    expect(String(deletes[0].args[0])).to.include(
      '/agents/agent-123/credentials/cred-1'
    );
  });

  it('base_url is built from window.location.origin and carried on a copy button', async () => {
    stubApi();
    const el = await createWizard();
    await enterCustom(el);
    (el as any).customDisplayName = 'A';
    await (el as any).handleCustomRegister();
    await el.updateComplete;

    const expectedBase =
      window.location.hostname === 'preloop.ai'
        ? 'https://preloop.ai/openai/v1'
        : `${window.location.origin}/openai/v1`;

    expect((el as any).buildGatewayBaseUrl()).to.equal(expectedBase);

    const copyButtons = Array.from(
      el.shadowRoot?.querySelectorAll('sl-copy-button') || []
    ) as Array<HTMLElement & { value: string }>;
    const baseButton = copyButtons.find((b) => b.value === expectedBase);
    expect(baseButton, 'base url copy button').to.exist;

    // Snippet copy button carries the per-run session header.
    const snippetButton = copyButtons.find((b) =>
      b.value.includes('X-Preloop-Session-Id')
    );
    expect(snippetButton, 'snippet copy button with session header').to.exist;
    expect(snippetButton!.value).to.contain(expectedBase);
  });

  it('register failure shows an inline error and allows retry', async () => {
    stubApi({ failRegister: true });
    const el = await createWizard();
    await enterCustom(el);

    (el as any).customDisplayName = 'A';
    await (el as any).handleCustomRegister();
    await el.updateComplete;

    expect((el as any).customError).to.be.a('string').and.not.be.empty;
    expect((el as any).customSubStep).to.equal('name');
    expect((el as any).customBusy).to.equal(false);

    // Retry succeeds after the API recovers.
    stubApi();
    await (el as any).handleCustomRegister();
    await el.updateComplete;
    expect((el as any).customSubStep).to.equal('result');
    expect((el as any).customError).to.equal('');
  });

  it('mint failure shows an inline error', async () => {
    stubApi({ failMint: true });
    const el = await createWizard();
    await enterCustom(el);

    (el as any).customDisplayName = 'A';
    await (el as any).handleCustomRegister();
    await el.updateComplete;

    expect((el as any).customError).to.be.a('string').and.not.be.empty;
    expect((el as any).customSubStep).to.equal('name');
  });

  for (const failure of ['failBindings', 'failMint'] as const) {
    it(`${failure}: rolls back the just-registered agent so it is not orphaned`, async () => {
      stubApi({ agentId: 'agent-orphan', [failure]: true });
      const el = await createWizard();
      await enterCustom(el);
      (el as any).customDisplayName = 'A';
      (el as any).aiModels = [gatewayModel('m-1', 'gpt-5', 'gpt-5')];
      (el as any).customSelectedModelIds = ['m-1'];
      await (el as any).handleCustomRegister();
      await el.updateComplete;

      const deleteCall = fetchStub
        .getCalls()
        .find(
          (c) =>
            String(c.args[0]) ===
              '/api/v1/agents/agent-orphan?detach_subscriptions=true' &&
            (c.args[1] as RequestInit)?.method === 'DELETE'
        );
      expect(deleteCall, 'rollback DELETE').to.exist;
      expect((el as any).customAgentId).to.equal(null);
      expect((el as any).customError).to.be.a('string').and.not.be.empty;
    });
  }

  it('blocks register when the display name is empty', async () => {
    const el = await createWizard();
    await enterCustom(el);

    (el as any).customDisplayName = '   ';
    await (el as any).handleCustomRegister();
    await el.updateComplete;

    expect((el as any).customError).to.contain('required');
    const postCalls = fetchStub
      .getCalls()
      .filter((c) => (c.args[1] as RequestInit)?.method === 'POST');
    expect(postCalls.length).to.equal(0);
  });

  it('back from result confirms before discarding the token; cancel keeps it', async () => {
    stubApi({ token: 'pl_gw_KEEP' });
    const el = await createWizard();
    await enterCustom(el);
    (el as any).customDisplayName = 'A';
    await (el as any).handleCustomRegister();
    await el.updateComplete;
    expect((el as any).customSubStep).to.equal('result');

    // User cancels the confirm -> stays on the result screen, token retained.
    confirmStub.returns(false);
    (el as any).handleBack();
    await el.updateComplete;
    expect(confirmStub).to.have.been.calledOnce;
    expect((el as any).customSubStep).to.equal('result');
    expect((el as any).customCredentialToken).to.equal('pl_gw_KEEP');

    // User confirms -> token discarded, returns to name form.
    confirmStub.returns(true);
    (el as any).handleBack();
    await el.updateComplete;
    expect((el as any).customSubStep).to.equal('name');
    expect((el as any).customCredentialToken).to.equal(null);
  });

  it('back from the name substep returns to the govern sub-choice', async () => {
    const el = await createWizard();
    await enterCustom(el);
    expect((el as any).onboardingPath).to.equal('custom');

    (el as any).handleBack();
    await el.updateComplete;
    expect((el as any).onboardingPath).to.equal('govern');
    // No confirm needed when leaving the name substep.
    expect(confirmStub).not.to.have.been.called;
  });

  // Drive the custom path to the model-selection step with the given models
  // seeded, and a name entered.
  async function goToModelStep(
    models: Record<string, unknown>[]
  ): Promise<PreloopDeployWizard> {
    const el = await createWizard(true);
    await enterCustom(el);
    (el as any).aiModels = models;
    enter(el.shadowRoot!, '[name="display_name"]', 'Support agent');
    await continueToModels(el);
    return el;
  }

  it('skips model bindings even after going back from selected models to MCP only', async () => {
    stubApi({
      check: async () => Response.json({ ...pending, mcp_succeeded: true }),
    });
    const el = await goToModelStep([gatewayModel('m1', 'Example')]);
    const root = el.shadowRoot!;
    enter(root, '[name="allowed_models"]', 'm1');
    root.querySelector<HTMLElement>('.wizard-back')!.click();
    await el.updateComplete;
    enter(root, '[name="usage"]', 'mcp');
    await el.updateComplete;
    expect(root.textContent).to.include('Step 3 of 4');
    root
      .querySelector<HTMLElement>('.wizard-actions [variant="primary"]')!
      .click();
    await waitUntil(() => !!root.querySelector('[data-key]'));
    expect(root.textContent).to.include('Step 4 of 4');
    expect(root.textContent).to.include('MCP URL');
    expect(root.textContent).to.include('Test a call');
    expect(root.textContent).not.to.include('Configure a model');
    const calls = fetchStub.getCalls();
    expect(calls.some((c) => String(c.args[0]).endsWith('/model-bindings'))).to
      .be.false;
    const mint = calls.find((c) => String(c.args[0]).endsWith('/credentials'))!;
    expect(JSON.parse(mint.args[1].body).scopes).to.eql([
      'mcp:read',
      'mcp:write',
    ]);
    await waitUntil(
      () => !!root.querySelector('.conn-connected'),
      'MCP connection',
      { timeout: 6000 }
    );
    expect(root.querySelector('[data-key]')).to.be.null;
  });

  it('keeps the models step for models only', async () => {
    stubApi();
    const el = await goToModelStep([gatewayModel('m1', 'Example')]);
    const root = el.shadowRoot!;
    root.querySelector<HTMLElement>('.wizard-back')!.click();
    await el.updateComplete;
    enter(root, '[name="usage"]', 'models');
    await el.updateComplete;
    expect(root.querySelector('sl-select[label="Tool set"]')).to.be.null;
    root
      .querySelector<HTMLElement>('.wizard-actions [variant="primary"]')!
      .click();
    await el.updateComplete;
    expect(root.querySelector('[name="allowed_models"]')).to.exist;
  });

  for (const unavailable of ['tools/summary', 'mcp-servers']) {
    it(`keeps registration available without ${unavailable}`, async () => {
      stubApi();
      stubChoices().callsFake(async (url: string) => {
        if (url.endsWith('/' + unavailable))
          return new Response(null, { status: 403 });
        if (url.endsWith('/tool-sets/callers'))
          return Response.json([
            { kind: 'users', id: 'member', name: 'Member' },
          ]);
        if (url.endsWith('/tool-sets'))
          return Response.json([
            {
              id: 'set',
              slug: 'projects',
              name: 'Projects',
              enabled: true,
              members: [],
            },
          ]);
        return Response.json([]);
      });
      const el = await fixture<PreloopDeployWizard>(
        html`<preloop-deploy-wizard
          initial-path="custom"
          .isAdmin=${true}
        ></preloop-deploy-wizard>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => !!root.querySelector('sl-option[value="member"]'));
      expect(root.querySelector('sl-option[value="set"]')).to.exist;
      enter(root, '[name="display_name"]', 'Test client');
      root.querySelector<HTMLElement>('[data-create-set]')!.click();
      await waitUntil(() => !!root.querySelector('[role="alert"]'));
      expect(root.querySelector('tool-sets-panel')).to.be.null;
      const button = root.querySelector<HTMLButtonElement>(
        '.wizard-actions [variant="primary"]'
      )!;
      expect(button.disabled).to.be.false;
      enter(root, '[name="usage"]', 'mcp');
      await el.updateComplete;
      expect(button.disabled).to.be.false;
      enter(root, '[label="Tool set"]', 'set');
      await waitUntil(() => !!root.querySelector('[data-empty-set]'));
      expect(button.disabled).to.be.true;
      const ack = root.querySelector<HTMLInputElement>('[data-empty-set]')!;
      ack.checked = true;
      ack.dispatchEvent(new Event('sl-change'));
      await el.updateComplete;
      expect(button.disabled).to.be.false;
      stubApi({ selection: el['assignedSet'] });
      button.click();
      await waitUntil(() => !!root.querySelector('[data-key]'));
      expect(root.textContent).to.include('/mcp/v1/sets/projects');
    });
  }

  it('checks effective access on the set selected in Tools and resets acknowledgement on change', async () => {
    const set = { enabled: true, members: [], include_builtins: true };
    stubChoices().callsFake(async (url: string) => {
      if (url.endsWith('/tool-sets'))
        return Response.json([
          { ...set, id: '1', name: 'Reads', slug: 'reads', read_only: true },
          { ...set, id: '2', name: 'All', slug: 'all' },
        ]);
      if (url.endsWith('/tools/summary'))
        return Response.json([
          { source: 'builtin', name: 'create_issue', read_only_hint: false },
          {
            source: 'builtin',
            name: 'get_approval_status',
            read_only_hint: true,
          },
        ]);
      return Response.json([]);
    });
    const el = await fixture<PreloopDeployWizard>(
      html`<preloop-deploy-wizard
        initial-path="custom"
        .isAdmin=${true}
        .initialSetSlug=${'reads'}
      ></preloop-deploy-wizard>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('[data-empty-set]'));
    const ack = root.querySelector<HTMLInputElement>('[data-empty-set]')!;
    ack.checked = true;
    ack.dispatchEvent(new Event('sl-change'));
    enter(root, '[label="Tool set"]', '2');
    await el.updateComplete;
    expect(root.querySelector('[data-empty-set]')).to.be.null;
    enter(root, '[label="Tool set"]', '1');
    await el.updateComplete;
    expect(root.querySelector('[data-empty-set]')).to.have.property(
      'checked',
      false
    );
  });

  it('keeps agent fields through set cancellation, a failed save and creation', async () => {
    let attempts = 0;
    let saved: unknown;
    stubApi();
    stubChoices().callsFake(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/tool-sets/callers'))
        return Response.json([{ kind: 'users', id: 'member', name: 'Member' }]);
      if (url.endsWith('/tools/summary'))
        return Response.json([{ source: 'builtin', name: 'list_projects' }]);
      if (url.endsWith('/tool-sets') && init?.method === 'POST') {
        if (++attempts === 1)
          return Response.json(
            { detail: 'Slug already taken' },
            { status: 409 }
          );
        saved = { ...JSON.parse(init.body as string), id: 'new-set' };
        return Response.json(saved);
      }
      return Response.json(saved ? [saved] : []);
    });
    const el = await fixture<PreloopDeployWizard>(
      html`<preloop-deploy-wizard
        initial-path="custom"
        .isAdmin=${true}
      ></preloop-deploy-wizard>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => !!root.querySelector('sl-option[value="member"]'));
    enter(root, '[name="display_name"]', 'Test client');
    enter(root, '[name="usage"]', 'mcp');
    enter(root, '[label="Owner"]', 'member');
    enter(root, '[label="Description"]', 'Read projects');
    enter(root, '[name="tags"]', 'team=example');
    const open = async (): Promise<ShadowRoot> => {
      root.querySelector<HTMLElement>('[data-create-set]')!.click();
      await waitUntil(
        () =>
          !!root
            .querySelector('tool-sets-panel')
            ?.shadowRoot?.querySelector('form')
      );
      return root.querySelector('tool-sets-panel')!.shadowRoot!;
    };
    const first = await open();
    first
      .querySelector<HTMLElement>('footer sl-button:not([variant="primary"])')!
      .click();
    await el.updateComplete;
    expect(root.querySelector('tool-sets-panel')).to.be.null;
    const editor = await open();
    const submit = (): boolean =>
      editor
        .querySelector('form')!
        .dispatchEvent(new Event('submit', { cancelable: true }));
    enter(editor, '[label="Name"]', 'Projects');
    submit();
    await waitUntil(() => !!editor.querySelector('[role="alert"]'));
    expect(editor.textContent).to.include('Slug already taken');
    enter(editor, '[label="Name"]', 'New projects');
    submit();
    await waitUntil(() => !root.querySelector('tool-sets-panel'));
    const value = (selector: string): string =>
      root.querySelector<HTMLInputElement>(selector)!.value;
    expect(value('[label="Tool set"]')).to.equal('new-set');
    expect(value('[name="display_name"]')).to.equal('Test client');
    expect(value('[label="Owner"]')).to.equal('member');
    expect(value('[label="Description"]')).to.equal('Read projects');
    expect(value('[name="tags"]')).to.equal('team=example');
    expect(value('[name="usage"]')).to.equal('mcp');
    const register = root.querySelector<HTMLButtonElement>(
      '.wizard-actions [variant="primary"]'
    )!;
    expect(register.disabled).to.be.true;
    const ack = root.querySelector<HTMLInputElement>('[data-empty-set]')!;
    ack.checked = true;
    ack.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(register.disabled).to.be.false;
    stubApi({ selection: el['assignedSet'], owners: ['member'] });
    register.click();
    await waitUntil(() => !!root.querySelector('[data-key]'));
    expect(root.textContent).to.include('/mcp/v1/sets/new-projects');
    const toggle = root.querySelector<HTMLInputElement>('sl-switch')!;
    expect(toggle).to.exist;
    const calls = fetchStub.callCount;
    for (const enabled of [true, false]) {
      toggle.checked = enabled;
      toggle.dispatchEvent(new Event('sl-change'));
      await el.updateComplete;
      const endpoint =
        location.origin +
        '/mcp/v1/sets/new-projects' +
        (enabled ? '/discovery' : '');
      expect(root.textContent).to.include(endpoint);
      expect(
        Array.from(
          root.querySelectorAll<HTMLInputElement>('sl-copy-button')
        ).some((b) => b.value === endpoint)
      ).to.be.true;
      expect(root.querySelector('[data-key]')).to.exist;
    }
    expect(fetchStub.callCount).to.equal(calls);
    const post = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).endsWith('/agents'))!;
    expect(JSON.parse(post.args[1].body)).to.include({
      tool_set_id: 'new-set',
      owner_user_id: 'member',
    });
  });

  it('allows registering without bindings when models will be configured later', async () => {
    stubApi();
    const el = await goToModelStep([
      gatewayModel('m1', 'gpt-4o', 'openai/gpt-4o'),
      gatewayModel('m2', 'gpt-4o-mini'),
    ]);

    expect((el as any).customSubStep).to.equal('models');
    const select = el.shadowRoot?.querySelector(
      'sl-select[name="allowed_models"]'
    );
    expect(select, 'model multi-select renders').to.exist;
    const options = el.shadowRoot?.querySelectorAll('sl-option') || [];
    expect(options.length).to.equal(2);

    // MCP-only agents can skip model bindings.
    await (el as any).handleCustomRegister();
    await el.updateComplete;
    expect((el as any).customSubStep).to.equal('result');
    const bindingCalls = fetchStub
      .getCalls()
      .filter((c) => /\/model-bindings$/.test(String(c.args[0])));
    expect(bindingCalls.length).to.equal(0);
  });

  it('filters out non-gateway and non-llm models', async () => {
    stubApi();
    const directModel = gatewayModel('d1', 'direct');
    (directModel.meta_data as any) = { gateway: { enabled: false } };
    const sttModel = gatewayModel('s1', 'whisper');
    (sttModel as any).model_kind = 'stt';

    const el = await goToModelStep([
      gatewayModel('m1', 'gpt-4o', 'openai/gpt-4o'),
      directModel,
      sttModel,
    ]);

    expect(
      (el as any).gatewayEnabledModels().map((m: any) => m.id)
    ).to.deep.equal(['m1']);
  });

  it('PUTs model bindings after register and before mint, and uses the alias in the snippet', async () => {
    stubApi({ agentId: 'agent-xyz', token: 'pl_gw_TOK' });
    const el = await goToModelStep([
      gatewayModel('m1', 'gpt-4o', 'openai/gpt-4o'),
      gatewayModel('m2', 'gpt-4o-mini'),
    ]);
    (el as any).customSelectedModelIds = ['m1', 'm2'];

    await (el as any).handleCustomRegister();
    await el.updateComplete;

    // Ordering: register POST, then bindings PUT, then mint POST.
    const calls = fetchStub.getCalls();
    const indexOf = (re: RegExp, method: string) =>
      calls.findIndex(
        (c) =>
          re.test(String(c.args[0])) &&
          (c.args[1] as RequestInit)?.method === method
      );
    const registerIdx = indexOf(/\/api\/v1\/agents$/, 'POST');
    const bindingsIdx = indexOf(
      /\/api\/v1\/agents\/agent-xyz\/model-bindings$/,
      'PUT'
    );
    const mintIdx = indexOf(
      /\/api\/v1\/agents\/agent-xyz\/credentials$/,
      'POST'
    );
    expect(registerIdx).to.be.greaterThan(-1);
    expect(bindingsIdx).to.be.greaterThan(registerIdx);
    expect(mintIdx).to.be.greaterThan(bindingsIdx);

    // Bindings request shape.
    const bindingsBody = JSON.parse(
      (calls[bindingsIdx].args[1] as RequestInit).body as string
    );
    expect(bindingsBody.bindings).to.be.an('array').with.length(2);
    expect(bindingsBody.bindings[0].ai_model_id).to.equal('m1');
    expect(bindingsBody.bindings[0].gateway_alias).to.equal('openai/gpt-4o');
    expect(bindingsBody.bindings[0].is_primary).to.equal(true);
    // Second model has no explicit alias -> default provider/identifier.
    expect(bindingsBody.bindings[1].gateway_alias).to.equal(
      'openai/gpt-4o-mini'
    );

    // Snippet uses the primary alias.
    expect((el as any).customSubStep).to.equal('result');
    expect((el as any).customModelAlias).to.equal('openai/gpt-4o');
    const snippet =
      el.shadowRoot?.querySelector('.command-snippet')?.textContent;
    expect(snippet).to.contain('model="openai/gpt-4o"');

    (el as any).cancelFirstDataPolling();
  });

  it('renders the optional tags input on the name substep', async () => {
    const el = await createWizard();
    await enterCustom(el);
    expect((el as any).customSubStep).to.equal('name');

    const tagsInput = el.shadowRoot?.querySelector('sl-input[name="tags"]');
    expect(tagsInput, 'tags input should render on the name substep').to.exist;
  });

  it('PATCHes parsed tags after register/bindings and before mint', async () => {
    stubApi({ agentId: 'agent-xyz', token: 'pl_gw_TOK' });
    const el = await goToModelStep([
      gatewayModel('m1', 'gpt-4o', 'openai/gpt-4o'),
    ]);
    (el as any).customSelectedModelIds = ['m1'];
    // key=value, a second pair, and a bare boolean label.
    (el as any).customTagsInput = 'env=prod team=support beta';

    await (el as any).handleCustomRegister();
    await el.updateComplete;

    const calls = fetchStub.getCalls();
    const indexOf = (re: RegExp, method: string) =>
      calls.findIndex(
        (c) =>
          re.test(String(c.args[0])) &&
          (c.args[1] as RequestInit)?.method === method
      );
    const bindingsIdx = indexOf(
      /\/api\/v1\/agents\/agent-xyz\/model-bindings$/,
      'PUT'
    );
    const tagsIdx = indexOf(/\/api\/v1\/agents\/agent-xyz$/, 'PATCH');
    const mintIdx = indexOf(
      /\/api\/v1\/agents\/agent-xyz\/credentials$/,
      'POST'
    );
    expect(tagsIdx, 'tags PATCH should be issued').to.be.greaterThan(-1);
    // Ordering: bindings PUT -> tags PATCH -> mint POST.
    expect(tagsIdx).to.be.greaterThan(bindingsIdx);
    expect(mintIdx).to.be.greaterThan(tagsIdx);

    // Body shape: a flat Record<string,string>, bare token -> "true".
    const tagsBody = JSON.parse(
      (calls[tagsIdx].args[1] as RequestInit).body as string
    );
    expect(tagsBody.tags).to.deep.equal({
      env: 'prod',
      team: 'support',
      beta: 'true',
    });

    expect((el as any).customSubStep).to.equal('result');
    (el as any).cancelFirstDataPolling();
  });

  it('skips the tags PATCH entirely when no tags are entered', async () => {
    stubApi({ agentId: 'agent-xyz' });
    const el = await goToModelStep([
      gatewayModel('m1', 'gpt-4o', 'openai/gpt-4o'),
    ]);
    (el as any).customSelectedModelIds = ['m1'];
    (el as any).customTagsInput = '   ';

    await (el as any).handleCustomRegister();
    await el.updateComplete;

    const patchCalls = fetchStub
      .getCalls()
      .filter(
        (c) =>
          /\/api\/v1\/agents\/agent-xyz$/.test(String(c.args[0])) &&
          (c.args[1] as RequestInit)?.method === 'PATCH'
      );
    expect(patchCalls.length).to.equal(0);
    // The flow still completes through to the result screen.
    expect((el as any).customSubStep).to.equal('result');
    (el as any).cancelFirstDataPolling();
  });

  it('keeps waiting after a tool call without model traffic or use of the issued credential', async () => {
    const el = await registerForCheck('both', async () =>
      Response.json(pending)
    );
    await checkWithClock(el, async () => {
      expect((el as any).customConnState).to.equal('waiting');
      expect(el.shadowRoot!.querySelector('[data-key]')).to.exist;
      expect(
        fetchStub
          .getCalls()
          .some((c) => /aggregate|runtime-sessions/.test(String(c.args[0])))
      ).to.be.false;
    });
  });

  async function registerForCheck(
    usage: 'models' | 'mcp' | 'both',
    check: () => Promise<Response>
  ) {
    stubApi({ check });
    const el = await goToModelStep([]);
    const wizard = el as any;
    wizard.customUsage = usage;
    await wizard.handleCustomRegister();
    await el.updateComplete;
    expect(wizard.customConnState).to.equal('waiting');
    expect(el.shadowRoot!.querySelector('[data-key]')).to.exist;
    return el;
  }

  // Start the real polling loop on a controlled clock after mounting Lit.
  async function checkWithClock(
    el: PreloopDeployWizard,
    verify: (clock: sinon.SinonFakeTimers) => Promise<void>
  ): Promise<void> {
    const clock = sinon.useFakeTimers({
      toFake: ['Date', 'setTimeout', 'clearTimeout'],
    });
    try {
      (el as any).startFirstDataPolling('agent-123');
      await clock.tickAsync(2500);
      await new Promise(requestAnimationFrame);
      await el.updateComplete;
      await verify(clock);
    } finally {
      (el as any).cancelFirstDataPolling();
      clock.restore();
    }
  }

  for (const mode of ['models', 'both', 'mcp'] as const) {
    it(`keeps the key after failed activity and authentication in ${mode}`, async () => {
      const el = await registerForCheck(mode, async () =>
        Response.json(pending)
      );
      const wizard = el as any;
      await checkWithClock(el, async () => {
        expect(wizard.lastChecked).not.to.equal('');
        expect(wizard.customConnState).to.equal('waiting');
        expect(el.shadowRoot!.querySelector('[data-key]')).to.exist;
        expect(wizard.customCredentialToken).to.be.a('string');
        const reads = fetchStub
          .getCalls()
          .filter(
            (c) =>
              String(c.args[0]).includes('/agents/agent-123') &&
              (!c.args[1]?.method || c.args[1].method === 'GET')
          );
        expect(reads.map((c) => c.args[0])).to.eql([
          '/api/v1/agents/agent-123/credentials/cred-1/first-use',
        ]);
        expect(reads[0].args[1].cache).to.equal('no-store');
      });
    });
  }

  for (const [mode, model, tool, message] of [
    ['mcp', true, false, ''],
    ['models', false, true, ''],
    ['models', true, false, 'Model request succeeded'],
    ['both', false, true, 'MCP tool call succeeded'],
    ['both', true, false, 'Model request succeeded'],
    ['both', true, true, 'Model request and tool call succeeded'],
  ] as const) {
    it(`checks ${mode} with model=${model} and tool=${tool}`, async () => {
      const el = await registerForCheck(mode, async () =>
        Response.json({
          ...pending,
          model_succeeded: model,
          mcp_succeeded: tool,
        })
      );
      const root = el.shadowRoot!;
      const done = sinon.spy();
      el.addEventListener('deploy-wizard-done', done);
      await checkWithClock(el, async () => {
        expect(!!root.querySelector('[data-key]')).to.equal(!message);
        if (!message) {
          expect(root.querySelector('.conn-waiting sl-spinner')).to.exist;
          if (mode === 'models')
            expect(root.textContent).not.to.include('MCP URL');
          return;
        }
        expect(root.querySelector('.conn-connected')?.textContent).to.include(
          message
        );
        expect(root.textContent).to.include('First call seen');
        expect((el as any).customCredentialToken).to.equal(null);
        expect(root.querySelector('upstream-connections')).to.have.property(
          'principalId',
          'agent-123'
        );
        expect(
          fetchStub
            .getCalls()
            .some((c) => /aggregate|runtime-sessions/.test(String(c.args[0])))
        ).to.be.false;
        expect(done.called).to.be.false;
        expect((el as any).customPolling).to.be.false;
      });
    });
  }

  it('offers manual completion when the issued key has no binding metadata', async () => {
    stubApi({ legacyMint: true });
    const el = await goToModelStep([]);
    await (el as any).handleCustomRegister();
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.include('could not be verified');
    expect(el.shadowRoot!.querySelector('[data-key]')).to.exist;
    expect(el.shadowRoot!.querySelector('[data-retry], .conn-connected')).to.be
      .null;
    expect((el as any).customPolling).to.be.false;
  });

  it('keeps the one-time key for older or incomplete checks and retries without another mint', async () => {
    const check = sinon.stub();
    check.onFirstCall().resolves(new Response(null, { status: 404 }));
    check.onSecondCall().resolves(
      Response.json({
        ...issued,
        last_used_at: '2026-01-02',
        total_requests: 1,
      })
    );
    check
      .onThirdCall()
      .resolves(Response.json({ ...pending, model_succeeded: 'false' }));
    check
      .onCall(3)
      .resolves(
        Response.json({ ...pending, model_succeeded: true }, { status: 202 })
      );
    check
      .onCall(4)
      .resolves(Response.json({ ...pending, model_succeeded: true }));
    const el = await registerForCheck('both', check);
    const root = el.shadowRoot!;
    await checkWithClock(el, async (clock) => {
      for (let i = 0; i < 4; i++) {
        expect(root.querySelector('[data-key]')).to.exist;
        expect(root.textContent).to.include('could not be verified');
        root.querySelector<HTMLElement>('[data-retry]')!.click();
        await clock.tickAsync(2500);
        await new Promise(requestAnimationFrame);
      }
      expect(root.textContent).to.include('Model request succeeded');
      expect(
        fetchStub
          .getCalls()
          .filter((c) => String(c.args[0]).endsWith('/credentials'))
      ).to.have.length(1);
    });
  });

  for (const field of [
    'credential_id',
    'agent_id',
    'api_key_id',
    'owner_user_id',
    'last_issued_at',
  ]) {
    it(`withdraws the key on a changed ${field} without accepting a stale success`, async () => {
      const el = await registerForCheck('both', async () =>
        Response.json({ ...pending, [field]: 'changed', model_succeeded: true })
      );
      await checkWithClock(el, async () => {
        expect(el.shadowRoot!.textContent).to.include('Setup unavailable');
        expect((el as any).customCredentialToken).to.be.null;
        expect(
          el.shadowRoot!.querySelector(
            '.conn-connected, [data-key], [data-retry], upstream-connections'
          )
        ).to.be.null;
      });
    });
  }

  it('withdraws the receipt on a denied check', async () => {
    const el = await registerForCheck(
      'both',
      async () => new Response(null, { status: 403 })
    );
    await checkWithClock(el, async () => {
      expect((el as any).customCredentialToken).to.be.null;
      expect(
        el.shadowRoot!.querySelector(
          '.conn-connected, [data-key], [data-retry]'
        )
      ).to.be.null;
    });
  });

  it('bounds a stalled request and ignores its late success after retry', async () => {
    let release!: (response: Response) => void;
    const check = sinon.stub().resolves(Response.json(pending));
    check
      .onFirstCall()
      .returns(new Promise<Response>((resolve) => (release = resolve)));
    const el = await registerForCheck('both', check);
    const root = el.shadowRoot!;
    await checkWithClock(el, async (clock) => {
      const read = fetchStub
        .getCalls()
        .find((c) => String(c.args[0]).endsWith('/first-use'))!;
      await clock.tickAsync(180000);
      expect(read.args[1].signal.aborted).to.be.true;
      expect(root.querySelector('[data-key]')).to.exist;
      root.querySelector<HTMLElement>('[data-retry]')!.click();
      release(Response.json({ ...pending, model_succeeded: true }));
      await clock.tickAsync(2500);
      await new Promise(requestAnimationFrame);
      expect(check.callCount).to.equal(2);
      expect(root.querySelector('.conn-waiting sl-spinner')).to.exist;
      expect(root.querySelector('[data-key]')).to.exist;
    });
  });

  for (const leave of [
    'sign-out',
    'detach',
    'pagehide',
    'retarget',
    'set object',
    'Back',
    'Done',
  ]) {
    it(`ignores late verification after ${leave}`, async () => {
      let release!: (response: Response) => void;
      const el = await registerForCheck(
        'both',
        () => new Promise((resolve) => (release = resolve))
      );
      await checkWithClock(el, async (clock) => {
        confirmStub.returns(true);
        if (leave === 'sign-out')
          window.dispatchEvent(new Event('auth-change'));
        if (leave === 'pagehide') window.dispatchEvent(new Event('pagehide'));
        if (leave === 'retarget') el.initialSetSlug = 'replacement';
        if (leave === 'set object')
          el.initialSet = { id: 'replacement' } as NonNullable<
            typeof el.initialSet
          >;
        if (leave === 'detach') el.remove();
        if (leave === 'Back') (el as any).handleBack();
        if (leave === 'Done')
          el.shadowRoot!.querySelector<HTMLElement>(
            '.wizard-actions [variant="primary"]'
          )!.click();
        await el.updateComplete;
        release(Response.json({ ...pending, mcp_succeeded: true }));
        await clock.tickAsync(5000);
        expect((el as any).customCredentialToken).to.be.null;
        expect((el as any).customPolling).to.be.false;
        expect(el.shadowRoot!.querySelector('.conn-connected')).to.be.null;
        expect(fetchStub.getCalls().some((c) => c.args[1]?.method === 'DELETE'))
          .to.be.false;
      });
    });
  }

  for (const enabled of [false, true]) {
    it(`discards a late first-use result on scope disposal (new frame ${enabled})`, async () => {
      const cache = startTestSession(enabled, 'member-a', 'workspace');
      try {
        let finish!: (response: Response) => void;
        const el = await registerForCheck(
          'both',
          () => new Promise((resolve) => (finish = resolve))
        );
        await checkWithClock(el, async (clock) => {
          cache.dispose();
          finish(Response.json({ ...pending, model_succeeded: true }));
          await clock.tickAsync(0);
          await el.updateComplete;
          expect(el['customCredentialToken']).to.be.null;
          expect(el['confirmedCall']).to.be.undefined;
          expect(el.shadowRoot!.querySelector('[data-key]')).to.be.null;
        });
      } finally {
        endTestSession();
      }
    });
  }

  it('does not copy a previous key before the storage event arrives', async () => {
    const el = await registerForCheck('both', async () =>
      Response.json(pending)
    );
    const write = sinon.stub(navigator.clipboard, 'writeText').resolves();
    try {
      localStorage.setItem('accessToken', 'changed');
      el.shadowRoot!.querySelector<HTMLElement>('[data-key]')!.click();
      await el.updateComplete;
      expect(write.called).to.be.false;
      expect(el['customCredentialToken']).to.be.null;
    } finally {
      write.restore();
    }
  });

  it('never presents a late mint or revokes it as another member', async () => {
    const el = await createWizard();
    stubApi({ onMint: () => localStorage.setItem('accessToken', 'changed') });
    await enterCustom(el);
    el['customDisplayName'] = 'Application';
    await el['handleCustomRegister']();
    expect(
      fetchStub
        .getCalls()
        .filter(
          (c) =>
            c.args[1]?.method === 'POST' &&
            String(c.args[0]).endsWith('/credentials')
        )
    ).to.have.length(1);
    expect(el['customCredentialToken'] === null).to.be.true;
    expect(el['customPolling']).to.be.false;
    expect(fetchStub.getCalls().some((c) => c.args[1]?.method === 'DELETE')).to
      .be.false;
  });
  for (const outcome of ['success', 'dismissal', 'failure']) {
    it(`never presents or cleans up a late mint as another member after ${outcome}`, async () => {
      const el = await createWizard();
      stubApi({
        failMint: outcome === 'failure',
        onMint: () => {
          localStorage.setItem('accessToken', 'changed');
          if (outcome === 'dismissal') el.remove();
        },
      });
      await enterCustom(el);
      el['customDisplayName'] = 'Application';
      await el['handleCustomRegister']();
      const calls = fetchStub.getCalls();
      expect(
        calls.filter(
          (c) =>
            c.args[1]?.method === 'POST' &&
            String(c.args[0]).endsWith('/credentials')
        ).length
      ).to.equal(1);
      expect(el['customCredentialToken'] === null).to.be.true;
      expect(el['customPolling']).to.be.false;
      expect(calls.some((c) => c.args[1]?.method === 'DELETE')).to.be.false;
    });
  }

  it('keeps the active key through renewal and withdraws it on a membership switch', async () => {
    const el = await registerForCheck('both', async () =>
      Response.json(pending)
    );
    const notify = (sub: string) => {
      const claims = (id: string) =>
        'stub.' + btoa(JSON.stringify({ sub: id })) + '.stub';
      window.dispatchEvent(
        new StorageEvent('storage', {
          key: 'accessToken',
          oldValue: claims('member-1'),
          newValue: claims(sub),
        })
      );
    };
    notify('member-1');
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-key]')).to.exist;
    notify('member-2');
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-key]')).to.be.null;
    expect((el as any).customCredentialToken).to.be.null;
  });

  it('confirms dialog dismissal, then drops the key on hide before unmount', async () => {
    stubApi();
    const dialog = await fixture<HTMLElement>(
      html`<sl-dialog open>
        <preloop-deploy-wizard initial-path="custom"></preloop-deploy-wizard>
      </sl-dialog>`
    );
    const el = dialog.querySelector('preloop-deploy-wizard')!;
    await el.updateComplete;
    await waitUntil(() => (el as any).assignmentReady);
    (el as any).customDisplayName = 'Application';
    await (el as any).handleCustomRegister();
    await el.updateComplete;
    const close = () =>
      dialog.dispatchEvent(
        new CustomEvent('sl-request-close', { cancelable: true })
      );
    confirmStub.returns(false);
    expect(close()).to.be.false;
    expect(el.shadowRoot!.querySelector('[data-key]')).to.exist;
    confirmStub.returns(true);
    expect(close()).to.be.true;
    dialog.dispatchEvent(new Event('sl-hide'));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-key]')).to.be.null;
    expect((el as any).customCredentialToken).to.be.null;
  });

  it('polling cap leaves a manual Done fallback that dispatches done', async () => {
    stubApi({ agentId: 'agent-xyz' });
    const el = await goToModelStep([
      gatewayModel('m1', 'gpt-4o', 'openai/gpt-4o'),
    ]);
    (el as any).customSelectedModelIds = ['m1'];

    let doneFired = false;
    el.addEventListener('deploy-wizard-done', () => {
      doneFired = true;
    });

    await (el as any).handleCustomRegister();
    await el.updateComplete;
    expect((el as any).customSubStep).to.equal('result');

    // Simulate the polling cap being reached.
    (el as any).customPollDeadline = Date.now() - 1;
    await waitUntil(
      () => (el as any).customPolling === false,
      'polling should stop at the cap',
      { timeout: 8000 }
    );
    expect((el as any).customConnState).to.equal('waiting');

    await el.updateComplete;
    expect(el.shadowRoot?.querySelector('.conn-waiting sl-spinner')).not.to
      .exist;
    const retry = el.shadowRoot?.querySelector<HTMLElement>('[data-retry]');
    expect(retry).to.exist;
    retry!.click();
    expect((el as any).customPolling).to.equal(true);
    // Manual Done still works as a fallback.
    const doneButton = Array.from(
      el.shadowRoot?.querySelectorAll('sl-button') || []
    ).find((b) => b.textContent?.trim() === 'Done') as HTMLElement | undefined;
    expect(doneButton, 'manual Done button').to.exist;
    confirmStub.returns(false);
    doneButton!.click();
    await el.updateComplete;
    expect(doneFired).to.be.false;
    expect(el.shadowRoot!.querySelector('[data-key]')).to.exist;
    confirmStub.returns(true);
    doneButton!.click();
    await el.updateComplete;
    expect((el as any).customCredentialToken).to.be.null;
    expect(doneFired).to.equal(true);
  });
});

describe('PreloopDeployWizard CLI path polling', () => {
  let fetchStub: sinon.SinonStub;
  // Counts GET /api/v1/agents list polls so agents can "arrive" after the
  // baseline snapshot.
  let listCallCount = 0;

  function stubAgentsList(opts?: {
    // Agents present from the very first (baseline) fetch.
    baseline?: Array<Record<string, unknown>>;
    // Agents that appear from the Nth list call on (1-based).
    arrivals?: Array<Record<string, unknown>>;
    arriveOnCall?: number;
  }) {
    listCallCount = 0;
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        if (/\/api\/v1\/agents(\?|$)/.test(url) && method === 'GET') {
          listCallCount += 1;
          const arrived =
            listCallCount >= (opts?.arriveOnCall ?? 2)
              ? opts?.arrivals || []
              : [];
          const items = [...(opts?.baseline || []), ...arrived];
          return new Response(JSON.stringify({ total: items.length, items }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    );
  }

  function agentSummary(id: string, name: string): Record<string, unknown> {
    return {
      id,
      display_name: name,
      session_source_type: 'claude_code',
      session_source_id: `host-${id}`,
      enrolled_via: 'cli',
      lifecycle_state: 'active',
      activity_status: 'idle',
      is_active_now: false,
      last_seen_at: '2026-07-18T00:00:00Z',
      total_requests: 0,
      estimated_cost: 0,
      managed_mcp_servers: [],
      tags: {},
    };
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = sinon.stub(window, 'fetch');
    stubAgentsList();
  });

  afterEach(() => {
    document.querySelectorAll('preloop-deploy-wizard').forEach((el) => {
      (el as any).cancelFirstDataPolling?.();
      (el as any).cancelCliAgentPolling?.();
    });
    fetchStub.restore();
    localStorage.clear();
  });

  async function createCliWizard(): Promise<PreloopDeployWizard> {
    const el = (await fixture(
      html`<preloop-deploy-wizard initial-path="cli"></preloop-deploy-wizard>`
    )) as PreloopDeployWizard;
    await el.updateComplete;
    return el;
  }

  it('shows the waiting line and polls the agents list while the CLI screen is open', async () => {
    const el = await createCliWizard();
    expect((el as any).cliPollingActive).to.equal(true);
    const text = (el.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('Watching for new registrations…');
    // The baseline snapshot fetch fires immediately.
    await waitUntil(() => listCallCount >= 1, 'baseline fetch', {
      timeout: 3000,
    });
  });

  it('shows the registration as CLI-onboarded agents land', async () => {
    stubAgentsList({
      arrivals: [agentSummary('a1', 'Claude Code')],
      arriveOnCall: 2,
    });
    const el = await createCliWizard();

    await waitUntil(
      () => (el as any).cliConnectedAgents.length === 1,
      'agent should be detected after the baseline',
      { timeout: 8000 }
    );
    await el.updateComplete;

    const text = (el.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('Registered · Claude Code');
    expect(text).to.contain('Model traffic is optional');
    const link = el.shadowRoot?.querySelector('a.cli-connected-link');
    expect(link?.getAttribute('href')).to.equal('/console/agents/a1');
    // The next step after an agent connects is a tool to govern.
    const next = el.shadowRoot?.querySelector('a.cli-next-link');
    expect(next?.textContent?.trim()).to.equal('Connect a tool');
    expect(next?.getAttribute('href')).to.equal('/console/tools?add_server=1');
    // Polling continues so further agents can land.
    expect((el as any).cliPollingActive).to.equal(true);
  });

  it('does not count agents that existed before the CLI screen opened', async () => {
    stubAgentsList({
      baseline: [agentSummary('old', 'Existing Agent')],
      arrivals: [agentSummary('new', 'Codex CLI')],
      arriveOnCall: 2,
    });
    const el = await createCliWizard();

    await waitUntil(
      () => (el as any).cliConnectedAgents.length === 1,
      'only the new arrival should be detected',
      { timeout: 8000 }
    );
    await el.updateComplete;

    const text = (el.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('Registered · Codex CLI');
    expect(text).to.not.contain('Registered · Existing Agent');
  });

  it('stops polling when navigating away from the CLI screen', async () => {
    const el = await createCliWizard();
    expect((el as any).cliPollingActive).to.equal(true);

    (el as any).handleBack();
    await el.updateComplete;
    expect((el as any).onboardingPath).to.equal('govern');
    expect((el as any).cliPollingActive).to.equal(false);
    expect((el as any).cliPollTimer).to.equal(null);
  });

  it('stops polling quietly at the cap but keeps connected lines', async () => {
    stubAgentsList({
      arrivals: [agentSummary('a1', 'Claude Code')],
      arriveOnCall: 2,
    });
    const el = await createCliWizard();
    await waitUntil(() => (el as any).cliConnectedAgents.length === 1, '', {
      timeout: 8000,
    });

    // Simulate the deadline being hit before the next poll.
    (el as any).cliPollDeadline = Date.now() - 1;
    await waitUntil(
      () => (el as any).cliPollingActive === false,
      'polling should stop at the cap',
      { timeout: 8000 }
    );
    await el.updateComplete;

    const text = (el.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('Registered · Claude Code');
    expect(text).to.not.contain('Watching for new registrations');
    el.shadowRoot!.querySelector<HTMLElement>('[data-retry]')!.click();
    expect((el as any).cliPollingActive).to.equal(true);
    expect((el as any).cliConnectedAgents).to.have.length(1);
  });

  it('sets an absolute hard stop beyond the initial soft deadline', async () => {
    const before = Date.now();
    const el = await createCliWizard();
    expect((el as any).cliPollHardStop).to.be.greaterThan(
      (el as any).cliPollDeadline
    );
    // Soft window ~3m; hard cap ~10m from start.
    expect((el as any).cliPollHardStop - before).to.be.at.least(9 * 60 * 1000);
  });
});

/**
 * Step progress, the single-primary action bar, and the phone layout.
 *
 * The wizard used to render the same static dialog label on every screen with
 * no sense of position, and clipped long commands with `white-space: nowrap`
 * inside an `overflow-x: auto` box, which is invisible to a page-level "does
 * it scroll sideways" check. These tests pin both.
 */
describe('PreloopDeployWizard step progress and phone layout', () => {
  let fetchStub: sinon.SinonStub;
  let profileRead: sinon.SinonStub;
  const member = { ...memberProfile, permissions: ['manage_own_agents'] };

  beforeEach(async () => {
    await loadShoelaceTokens();
    invalidateUserProfileCache();
    localStorage.setItem('accessToken', 'test-access-token');
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      async () =>
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
    );
    profileRead = fetchStub
      .withArgs(sinon.match(/\/auth\/users\/me$/))
      .callsFake(async () => Response.json(member));
  });

  afterEach(() => {
    document.querySelectorAll('preloop-deploy-wizard').forEach((el) => {
      (el as any).cancelFirstDataPolling?.();
      (el as any).cancelCliAgentPolling?.();
    });
    fetchStub.restore();
    localStorage.clear();
  });

  const PHONE_WIDTH = 390;

  /** Mount the wizard in a phone-width column, the way a 390px viewport does. */
  async function mountNarrow(
    initialPath?: string,
    waitForProfile = true
  ): Promise<PreloopDeployWizard> {
    const host = (await fixture(html`
      <div style="width: ${PHONE_WIDTH}px;">
        <preloop-deploy-wizard
          initial-path=${initialPath || 'choose'}
        ></preloop-deploy-wizard>
      </div>
    `)) as HTMLElement;
    const el = host.querySelector(
      'preloop-deploy-wizard'
    ) as PreloopDeployWizard;
    if (waitForProfile) await getUserProfile();
    await el.updateComplete;
    return el;
  }

  function stepText(el: PreloopDeployWizard): string {
    return (
      el.shadowRoot?.querySelector('.wizard-step-count')?.textContent || ''
    )
      .replace(/\s+/g, ' ')
      .trim();
  }

  function rail(el: PreloopDeployWizard): HTMLElement | null {
    return el.shadowRoot?.querySelector('.wizard-step-rail') || null;
  }

  function cardByText(
    el: PreloopDeployWizard,
    text: string
  ): HTMLElement | undefined {
    return (
      Array.from(
        el.shadowRoot?.querySelectorAll('.wizard-option-button') || []
      ) as HTMLElement[]
    ).find((b) => b.textContent?.includes(text));
  }

  /**
   * Nothing inside the component may stick out past the column it was given.
   * Measured on the rendered boxes rather than on the document, because the
   * clipping this guards against happens inside the component.
   */
  function expectNoHorizontalOverflow(el: PreloopDeployWizard, step: string) {
    const shell = el.shadowRoot?.querySelector('.wizard-shell') as HTMLElement;
    expect(shell, `${step}: shell renders`).to.exist;
    expect(shell.scrollWidth, `${step}: shell scrollWidth`).to.be.at.most(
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
        `${step}: ${(node as HTMLElement).className || node.tagName} right edge`
      ).to.be.at.most(Math.round(right) + 1);
    });
    // A command must wrap, not scroll: a clipped command cannot be read.
    Array.from(el.shadowRoot?.querySelectorAll('.command-code') || []).forEach(
      (code) => {
        const box = code as HTMLElement;
        expect(box.scrollWidth, `${step}: command block`).to.be.at.most(
          box.clientWidth + 1
        );
      }
    );
  }

  it('numbers the choose path and draws a rail only once the total is known', async () => {
    const el = await mountNarrow('choose');
    expect(stepText(el)).to.equal('Step 1');
    expect(rail(el), 'no rail on a branch screen').to.equal(null);

    cardByText(el, 'Govern Existing Agents')!.click();
    await el.updateComplete;
    expect(stepText(el)).to.equal('Step 2');
    expect(rail(el)).to.equal(null);

    cardByText(el, 'On this computer')!.click();
    await el.updateComplete;
    expect(stepText(el)).to.contain('Step 3 of 3');
    expect(rail(el)!.children.length).to.equal(3);
    expect(rail(el)!.querySelectorAll('.done').length).to.equal(3);
  });

  it('counts the custom path from the step the wizard was opened on', async () => {
    // Deep-linked at govern (the agents-view dialog): govern is step 1, so the
    // custom path runs 2, 3, 4 rather than repeating a phantom step 1.
    const el = await mountNarrow('govern');
    expect(stepText(el)).to.equal('Step 1');

    cardByText(el, 'In my own application')!.click();
    await el.updateComplete;
    expect(stepText(el)).to.contain('Step 2 of 4');
    expect(rail(el)!.querySelectorAll('.done').length).to.equal(2);

    enter(el.shadowRoot!, '[name="display_name"]', 'Support triage agent');
    await continueToModels(el);
    expect(stepText(el)).to.contain('Step 3 of 4');
    expect(rail(el)!.querySelectorAll('.done').length).to.equal(3);
  });

  it('gives each step one primary action with Back as text beside it', async () => {
    const el = await mountNarrow('govern');
    cardByText(el, 'In my own application')!.click();
    await el.updateComplete;

    const actions = el.shadowRoot?.querySelector(
      '.wizard-actions'
    ) as HTMLElement;
    expect(actions, 'action bar').to.exist;
    const primaries = actions.querySelectorAll('sl-button[variant="primary"]');
    expect(primaries.length, 'exactly one primary').to.equal(1);
    expect(primaries[0].textContent?.trim()).to.equal('Continue');
    const back = actions.querySelector('.wizard-back') as HTMLElement;
    expect(back, 'back button').to.exist;
    expect(back.getAttribute('variant')).to.equal('text');
  });

  it('states what is about to be registered before minting a credential', async () => {
    let release!: (response: Response) => void;
    profileRead.returns(
      new Promise<Response>((resolve) => (release = resolve))
    );
    const el = await mountNarrow('govern', false);
    cardByText(el, 'In my own application')!.click();
    await el.updateComplete;
    enter(el.shadowRoot!, '[name="display_name"]', 'Support triage agent');
    enter(el.shadowRoot!, '[name="tags"]', 'env=prod');
    await el.updateComplete;
    expect(primary(el).disabled).to.be.true;
    expect(el.shadowRoot!.querySelector('.wizard-summary')).to.be.null;
    release(Response.json(member));
    await continueToModels(el);

    const summary = el.shadowRoot?.querySelector('.wizard-summary');
    expect(summary, 'summary block').to.exist;
    const text = (summary?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('Support triage agent');
    expect(text).to.contain('env=prod');
    expect(text).to.contain('Current member');
    expect(text).to.contain('No direct assignment');
    expect(text).to.contain('MCP tools and models');
    expect(text).to.contain('shown once');
    expectNoWrites(fetchStub);
  });

  it('keeps Continue disabled when the membership check fails', async () => {
    let refuse!: (response: Response) => void;
    profileRead.returns(new Promise<Response>((resolve) => (refuse = resolve)));
    const el = await mountNarrow('custom', false);
    const root = el.shadowRoot!;
    enter(root, '[name="display_name"]', 'Support triage agent');
    await el.updateComplete;
    expect(primary(el).disabled).to.be.true;
    refuse(new Response(null, { status: 403 }));
    await waitUntil(() => !!root.querySelector('[role="alert"]'));
    expect(root.querySelector('[role="alert"]')!.textContent).to.include(
      'cannot register'
    );
    expect(primary(el)).to.be.null;
    expect(root.querySelector('.wizard-summary')).to.be.null;
    expectNoWrites(fetchStub);
  });

  it('does not overflow horizontally at 390px on any step', async () => {
    const choose = await mountNarrow('choose');
    expectNoHorizontalOverflow(choose, 'choose');

    const govern = await mountNarrow('govern');
    expectNoHorizontalOverflow(govern, 'govern');

    const cli = await mountNarrow('cli');
    await cli.updateComplete;
    expectNoHorizontalOverflow(cli, 'cli');

    const custom = await mountNarrow('custom');
    expectNoHorizontalOverflow(custom, 'custom-name');

    enter(custom.shadowRoot!, '[name="display_name"]', 'Support triage agent');
    await continueToModels(custom);
    expect(custom.shadowRoot!.querySelector('.wizard-summary')).to.exist;
    expectNoHorizontalOverflow(custom, 'custom-models');

    // The result screen carries the longest strings in the wizard: a minted
    // token and a multi-line snippet.
    (custom as any).customCredentialToken =
      'pl_gw_9f3c2a7e5b1d4c8f6a0e2b7d9c4f1a3e0b8d6c4a2f1e9b7d5c3a1f0e8d6c4b2';
    (custom as any).customModelAlias = 'openai/gpt-4o';
    (custom as any).customSubStep = 'result';
    await custom.updateComplete;
    expectNoHorizontalOverflow(custom, 'custom-result');
  });
});

/**
 * The event-driven flow step saves through the flow form. The form only stays
 * busy while the parent hands its save back through `waitUntil`, so the
 * wizard has to: otherwise Save re-enables while the create is in flight and
 * a double click creates two flows.
 */
describe('PreloopDeployWizard flow step save', () => {
  let fetchStub: sinon.SinonStub;
  let finishCreate: ((response: Response) => void) | null;
  let createCalls: number;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    finishCreate = null;
    createCalls = 0;
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.includes('/api/v1/flows') && init?.method === 'POST') {
          createCalls += 1;
          return new Promise<Response>((resolve) => {
            finishCreate = resolve;
          });
        }
        if (url.includes('/api/v1/agents')) {
          return new Response(JSON.stringify({ items: [] }));
        }
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    );
  });

  afterEach(() => {
    fixtureCleanup();
    fetchStub.restore();
    localStorage.clear();
  });

  async function mountFlowStep(): Promise<{
    wizard: PreloopDeployWizard;
    form: any;
  }> {
    const wizard = await fixture<PreloopDeployWizard>(
      html`<preloop-deploy-wizard
        initial-path="deploy"
      ></preloop-deploy-wizard>`
    );
    (wizard as any).deploySubStep = 'flow-config';
    await wizard.updateComplete;
    const form = wizard.shadowRoot!.querySelector('preloop-flow-form') as any;
    expect(form, 'flow form renders').to.exist;
    await form.updateComplete;
    while (form._loadingReferenceData) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    form.flow = { ...form.flow, name: 'Inbound hook' };
    await form.updateComplete;
    return { wizard, form };
  }

  it('keeps the form busy until the create settles and creates one flow on a double click', async () => {
    const { wizard, form } = await mountFlowStep();
    const success = sinon.spy();
    wizard.addEventListener('deploy-flow-success', success);

    const first = form.handleFormSubmit(new Event('submit'));
    await waitUntil(() => createCalls === 1, 'create request sent');
    expect(form.isSaving, 'busy while the create is pending').to.equal(true);

    await form.handleFormSubmit(new Event('submit'));
    expect(createCalls, 'second click while saving').to.equal(1);

    finishCreate!(
      new Response(JSON.stringify({ id: 'flow-1', name: 'Inbound hook' }), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    await first;
    expect(form.isSaving, 'busy ends once the create settles').to.equal(false);
    expect(success.calledOnce).to.equal(true);
    expect(success.firstCall.args[0].detail.flow.id).to.equal('flow-1');
  });

  it('shows a failed create on the form once the request settles', async () => {
    const { form } = await mountFlowStep();

    const first = form.handleFormSubmit(new Event('submit'));
    await waitUntil(() => createCalls === 1, 'create request sent');
    expect(form.isSaving).to.equal(true);

    finishCreate!(
      new Response(JSON.stringify({ detail: 'Flow name already in use' }), {
        status: 409,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    await first;
    expect(form.isSaving).to.equal(false);
    expect(form.formError).to.contain('Flow name already in use');
  });
});

describe('PreloopDeployWizard guide intent', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async () => new Response('[]', { status: 200 }));
  });

  afterEach(() => {
    fetchStub.restore();
    fixtureCleanup();
  });

  function option(el: PreloopDeployWizard, text: string): HTMLElement {
    return (
      Array.from(
        el.shadowRoot!.querySelectorAll('.wizard-option-button')
      ) as HTMLElement[]
    ).find((b) => b.textContent?.includes(text))!;
  }

  async function mount(explore = false): Promise<{
    el: PreloopDeployWizard;
    intents: string[];
    done: () => number;
  }> {
    const el = await fixture<PreloopDeployWizard>(
      explore
        ? html`<preloop-deploy-wizard
            .modelsFromHost=${true}
            show-explore
          ></preloop-deploy-wizard>`
        : html`<preloop-deploy-wizard
            .modelsFromHost=${true}
          ></preloop-deploy-wizard>`
    );
    const intents: string[] = [];
    let doneCount = 0;
    el.addEventListener('guide-intent', (e) =>
      intents.push((e as CustomEvent).detail.intent)
    );
    el.addEventListener('deploy-wizard-done', () => (doneCount += 1));
    return { el, intents, done: () => doneCount };
  }

  for (const enabled of [false, true]) {
    it(`offers help with the current wizard step only in New (enabled ${enabled})`, async () => {
      startTestSession(enabled);
      try {
        currentConsoleSession()!.agentOffered = true;
        const { el } = await mount();
        option(el, 'Govern Existing Agents').click();
        await el.updateComplete;
        const help = el.shadowRoot!.querySelector<HTMLElement>(
          '[data-testid=agent-setup-help]'
        );
        expect(Boolean(help)).to.equal(enabled);
        help?.click();
        if (enabled)
          expect(takePendingAsk('account')?.text).to.include(
            'Where do you run your agent?'
          );
        expect(
          fetchStub
            .getCalls()
            .some((c) => String(c.args[0]).includes('/agent/'))
        ).to.be.false;
      } finally {
        endTestSession();
      }
    });
  }

  // Protects AC 22: the first choice is what the Overview records. Rejects
  // a wizard that only changes its own screen and tells the host nothing.
  it('says govern for "Govern Existing Agents"', async () => {
    const { el, intents } = await mount();
    option(el, 'Govern Existing Agents').click();
    expect(intents).to.deep.equal(['govern']);
  });

  it('says govern for "Deploy Persistent Agent"', async () => {
    const { el, intents } = await mount();
    option(el, 'Deploy New Agents').click();
    await el.updateComplete;
    option(el, 'Deploy Persistent Agent').click();
    expect(intents).to.deep.equal(['govern']);
  });

  it('says flows for "Configure Event-Driven Flow"', async () => {
    const { el, intents } = await mount();
    option(el, 'Deploy New Agents').click();
    await el.updateComplete;
    option(el, 'Configure Event-Driven Flow').click();
    expect(intents).to.deep.equal(['flows']);
  });

  // "Look around first" records explore and closes the takeover in one click.
  it('says explore and closes for "Look around first"', async () => {
    const { el, intents, done } = await mount(true);
    const button =
      el.shadowRoot!.querySelector<HTMLElement>('.wizard-explore')!;
    expect(button.textContent!.trim()).to.equal('Look around first');
    button.click();
    expect(intents).to.deep.equal(['explore']);
    expect(done()).to.equal(1);
  });

  // Protects AC 22's last case: the Agents page mounts the wizard without
  // show-explore, so it never offers a way out that records an intent.
  it('offers no "Look around first" without show-explore', async () => {
    const { el } = await mount();
    expect(el.shadowRoot!.querySelector('.wizard-explore')).to.not.exist;
  });
});
