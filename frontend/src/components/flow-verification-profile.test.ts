import {
  expect,
  fixture,
  fixtureCleanup,
  html,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import type { Flow } from '../types';
import {
  profileError,
  type VerificationProfile,
} from '../utils/verification-profile';
import './flow-verification-profile';
import type { FlowVerificationProfile } from './flow-verification-profile';

function profile(): VerificationProfile {
  return {
    version: 'v1',
    profile_id: 'sample',
    description: 'Repository checks',
    strip_trailing_whitespace: true,
    always: [
      {
        id: 'lint',
        command: 'make lint',
        reason: 'Catch mistakes',
        scope: 'shared',
        timeout_seconds: 300,
      },
    ],
    rules: [
      {
        id: 'docs',
        description: 'Documentation',
        path_globs: ['docs/**'],
        commands: [],
      },
    ],
    unknown_default: [
      {
        id: 'repository-profile-required',
        command: 'exit 1',
        reason: 'Configure checks',
        scope: 'unknown',
        timeout_seconds: 900,
      },
    ],
  };
}

function flow(): Flow {
  return {
    id: 'flow-1',
    is_enabled: false,
    revision: 7,
    git_clone_config: {
      enabled: true,
      source_branch: 'main',
      publication_mode: 'isolated',
      create_pull_request: true,
      verification: {
        mode: 'gate',
        image: 'pinned',
        gate_budget_seconds: 2500,
        profile: profile(),
      },
    },
  };
}

describe('flow-verification-profile', () => {
  let el: FlowVerificationProfile;
  let root: ShadowRoot;
  let bodies: RequestInit[];
  let status: number;

  async function mount(source: Flow = flow(), editable = true) {
    el = await fixture<FlowVerificationProfile>(
      html`<flow-verification-profile
        .flow=${source}
        .editable=${editable}
      ></flow-verification-profile>`
    );
    root = el.shadowRoot!;
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-token');
    localStorage.setItem('refreshToken', 'test-token');
    bodies = [];
    status = 200;
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if (init?.method !== 'PUT' || !String(input).endsWith('/flows/flow-1'))
        return new Response('[]');
      bodies.push(init);
      const payload =
        status === 200
          ? { ...flow(), ...JSON.parse(String(init.body)), revision: 8 }
          : { detail: 'Invalid profile' };
      return new Response(JSON.stringify(payload), { status });
    });
  });
  afterEach(() => {
    fixtureCleanup();
    sinon.restore();
    localStorage.clear();
  });

  function button(label: string, index = 0) {
    return [...root.querySelectorAll('sl-button')].filter(
      (b) => b.textContent?.trim() === label
    )[index];
  }
  async function click(label: string, index = 0) {
    button(label, index).click();
    await el.updateComplete;
  }
  function field(label: string, index = 0) {
    return root.querySelectorAll<HTMLInputElement>(
      `sl-dialog [label="${label}"]`
    )[index];
  }
  function fill(label: string, value: string, index = 0) {
    const target = field(label, index);
    target.value = value;
    target.dispatchEvent(new Event('sl-input'));
  }

  it('lets viewers inspect commands, selection and the blocking fallback without editing', async () => {
    await mount(flow(), false);
    const text = root.querySelector('details')!.textContent!;
    for (const detail of [
      'make lint',
      'Catch mistakes',
      'shared',
      '300 s',
      'docs/**',
      'repository-profile-required',
      'blocks publication',
    ]) {
      expect(text).to.contain(detail);
    }
    expect(button('Edit commands')).to.be.undefined;
    expect(root.querySelector('sl-dialog')).to.be.null;
    expect(bodies).to.have.length(0);
  });

  it('keeps presets and flows without revisions read-only', async () => {
    await mount({ ...flow(), is_preset: true });
    expect(button('Edit commands')).to.be.undefined;
    el.flow = { ...flow(), revision: undefined };
    await el.updateComplete;
    expect(button('Edit commands')).to.be.undefined;
  });

  it('saves new path rules and changed checks conditionally without changing other settings', async () => {
    const source = flow();
    await mount(source);
    let updated: Flow | undefined;
    el.addEventListener(
      'flow-updated',
      (e) => (updated = (e as CustomEvent).detail.flow)
    );
    await click('Edit commands');
    fill('Command', 'make lint-all');
    await click('Add rule');
    fill('Rule ID', 'go', 1);
    fill('Description', 'Backend', 1);
    fill('Path patterns (one per line)', '*.go\ngo.mod', 1);
    fill('Check ID', 'unit', 1);
    fill('Command', 'make test\necho done', 1);
    fill('Reason', 'Regression tests', 1);
    fill('Scope', 'backend', 1);
    fill('Timeout (seconds)', '720', 1);
    await el.updateComplete;
    await click('Save commands');
    await waitUntil(() => updated?.revision === 8);
    expect(bodies).to.have.length(1);
    expect(new Headers(bodies[0].headers).get('If-Match')).to.equal('"7"');
    const config = flow().git_clone_config!;
    const expected = config.verification!.profile;
    expected.always[0].command = 'make lint-all';
    expected.rules.push({
      id: 'go',
      description: 'Backend',
      path_globs: ['*.go', 'go.mod'],
      commands: [
        {
          id: 'unit',
          command: 'make test\necho done',
          scope: 'backend',
          reason: 'Regression tests',
          timeout_seconds: 720,
        },
      ],
    });
    expect(JSON.parse(String(bodies[0].body))).to.deep.equal({
      git_clone_config: config,
    });
    expect(source).to.deep.equal(flow());
    expect(root.querySelector('[role=status]')).to.exist;
  });

  it('does not save a missing fallback and discards all local edits on cancel', async () => {
    await mount();
    await click('Edit commands');
    await click('Remove rule');
    await click('Remove check', 1);
    await el.updateComplete;
    await click('Save commands');
    expect(root.querySelector('[role=alert]')!.textContent).to.contain(
      'unmatched paths'
    );
    await click('Add check', 1);
    fill('Check ID', 'all', 1);
    await click('Cancel');
    expect(el.flow).to.deep.equal(flow());
    expect(bodies).to.have.length(0);
  });

  it('preserves an inactive gate and the draft on server validation errors', async () => {
    status = 422;
    const source = flow();
    source.git_clone_config!.verification!.mode = 'off';
    await mount(source);
    await click('Edit commands');
    expect(field('Profile ID')).to.be.undefined;
    expect(root.querySelector('sl-dialog')!.textContent).to.contain('sample');
    expect(button('Save commands').disabled).to.be.true;
    expect(root.querySelector('sl-dialog')!.textContent).to.contain(
      'The gate is off'
    );
    fill('Command', 'make changed');
    await el.updateComplete;
    await click('Save commands');
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('[role=alert]')!.textContent).to.include(
      'Invalid profile'
    );
    expect(field('Command').value).to.equal('make changed');
    expect(
      JSON.parse(String(bodies[0].body)).git_clone_config.verification.mode
    ).to.equal('off');
  });

  it('requires an explicit save after authentication is refused', async () => {
    status = 401;
    await mount();
    await click('Edit commands');
    fill('Command', 'make changed');
    await el.updateComplete;
    await click('Save commands');
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(field('Command').value).to.equal('make changed');
    expect(bodies).to.have.length(1);
    expect(
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .some((call) => call.args[1]?.method === 'POST')
    ).to.be.false;
  });

  it('keeps a rejected draft visible and blocks a second write after a 412', async () => {
    status = 412;
    await mount();
    await click('Edit commands');
    fill('Command', 'make changed');
    await el.updateComplete;
    await click('Save commands');
    await waitUntil(() => !!root.querySelector('[role=alert]'));
    expect(root.querySelector('[role=alert]')!.textContent).to.include(
      'reload'
    );
    expect(field('Command').value).to.equal('make changed');
    expect(button('Save commands').disabled).to.be.true;
    expect(bodies).to.have.length(1);
  });

  it('does not use a newer revision to overwrite concurrent edits', async () => {
    await mount();
    await click('Edit commands');
    fill('Command', 'make changed');
    el.flow = { ...flow(), revision: 8 };
    await el.updateComplete;
    expect(button('Save commands').disabled).to.be.true;
    expect(field('Command').value).to.equal('make changed');
    el.flow = { ...flow(), id: 'other' };
    await el.updateComplete;
    expect(field('Command')).to.be.undefined;
    expect(bodies).to.have.length(0);
  });

  it('rejects invalid check IDs, commands, timeouts, path rules and conflicting definitions', () => {
    const p = profile();
    const check = p.always[0];
    const rule = p.rules[0];
    expect(profileError(p)).to.equal('');
    for (const patch of [
      { id: '../test' },
      { command: ' ' },
      { command: 'a\0b' },
      { command: '💡'.repeat(4097) },
      { reason: ' ' },
      { timeout_seconds: 0 },
      { timeout_seconds: 3601 },
      { timeout_seconds: 1.5 },
    ]) {
      expect(
        profileError({ ...p, always: [{ ...check, ...patch }] })
      ).not.to.equal('');
    }
    expect(profileError({ ...p, rules: [rule, rule] })).not.to.equal('');
    expect(
      profileError({ ...p, rules: [{ ...rule, path_globs: [' '] }] })
    ).not.to.equal('');
    rule.commands = [{ ...check }];
    expect(profileError(p)).to.equal('');
    rule.commands[0].command = 'make lint-all';
    expect(profileError(p)).to.contain('identical');
  });

  it('opens the editor once when a blocked run links to it', async () => {
    const element = await fixture<FlowVerificationProfile>(
      html`<flow-verification-profile
        .flow=${flow()}
        .editable=${undefined}
        openEditor
      ></flow-verification-profile>`
    );
    let opened = 0;
    element.addEventListener('editor-opened', () => opened++);
    const dialog = () =>
      element.shadowRoot!.querySelector<HTMLElement & { open: boolean }>(
        'sl-dialog'
      );
    expect(dialog()).to.not.exist;
    element.editable = true;
    await waitUntil(() => dialog()?.open);
    [...element.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')]
      .find((button) => button.textContent!.trim() === 'Cancel')!
      .click();
    await waitUntil(() => !dialog()!.open);
    await element.updateComplete;
    expect(dialog()!.open).to.be.false;
    expect(opened).to.equal(1);
  });
});
