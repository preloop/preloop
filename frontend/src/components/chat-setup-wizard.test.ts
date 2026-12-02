import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './chat-setup-wizard';
import type { ChatSetupWizard } from './chat-setup-wizard';
import type SlInput from '@shoelace-style/shoelace/dist/components/input/input.js';

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
describe('Discovered chat setup', () => {
  let stub: sinon.SinonStub;
  let workspaces: { id: string; name: string }[];
  beforeEach(() => {
    localStorage.setItem('accessToken', 'fixture-auth');
    workspaces = [{ id: 'team-one', name: 'Engineering' }];
    stub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      if (String(input).endsWith('/options'))
        return json({ slack_oauth: false });
      if (String(input).endsWith('/finish'))
        return json({ id: 'draft', name: 'Discovered bot' }, 201);
      return json(
        {
          id: 'draft',
          provider: 'mattermost',
          name: 'Discovered bot',
          bot_username: 'team-assistant',
          callback_url: 'https://preloop.example.com/api/v1/chat/ingress/draft',
          workspaces,
          expires_at: new Date(Date.now() + 60000).toISOString(),
          signing_secret_required: false,
        },
        String(input) === '/api/v1/chat/setup' ? 201 : 200
      );
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.removeItem('accessToken');
  });
  async function view() {
    const el = await fixture<ChatSetupWizard>(
      html`<chat-setup-wizard></chat-setup-wizard>`
    );
    await el.updateComplete;
    return el;
  }
  async function discover(el: ChatSetupWizard) {
    const inputs = [...el.shadowRoot!.querySelectorAll<SlInput>('sl-input')];
    for (const input of inputs.filter((item) => item.required)) {
      input.value =
        input.type === 'url' ? 'https://chat.example.com' : 'credential-secret';
      input.dispatchEvent(new Event('sl-input'));
      await input.updateComplete;
    }
    await el.updateComplete;
    el.shadowRoot!.querySelector('form')!.dispatchEvent(
      new Event('submit', { cancelable: true })
    );
    await waitUntil(() => !el.shadowRoot!.querySelector('form'));
  }
  async function service(el: ChatSetupWizard, provider: string) {
    const select = el.shadowRoot!.querySelector('sl-select')!;
    select.value = provider;
    select.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
  }
  it('requires a service before showing setup fields or accepting submission', async () => {
    const el = await view();
    const root = el.shadowRoot!;
    const select = root.querySelector('sl-select')!;
    expect(select.value).to.equal('');
    expect(select.placeholder).to.equal('Choose a service');
    expect(root.querySelector('sl-input')).to.equal(null);
    const save = root.querySelector('sl-button[type=submit]')!;
    expect(save.textContent?.trim()).to.equal('Save');
    expect(save.disabled).to.equal(true);
    root
      .querySelector('form')!
      .dispatchEvent(new Event('submit', { cancelable: true }));
    expect(stub.calledWith('/api/v1/chat/setup')).to.equal(false);

    await service(el, 'mattermost');
    expect(root.querySelector('sl-input')?.label).to.equal(
      'Mattermost address'
    );
    expect(save.disabled).to.equal(false);
  });
  it('offers an instance manifest before asking for Slack credentials', async () => {
    const el = await view();
    const select = el.shadowRoot!.querySelector('sl-select')!;
    select.value = 'slack';
    select.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('sl-input[type=password]')).to.equal(
      null
    );
    const appName = el.shadowRoot!.querySelector<SlInput>(
      'sl-input[label="Slack app name"]'
    )!;
    expect(appName.value).to.equal('Preloop');
    appName.value = 'Review bot';
    appName.dispatchEvent(new Event('sl-input'));
    const yaml =
      'settings:\n  interactivity:\n    request_url: https://preloop.example.com/api/v1/chat/ingress/example';
    stub
      .withArgs('/api/v1/chat/setup/slack/manifest')
      .resolves(json({ id: 'draft', manifest_yaml: yaml }));
    const button = [...el.shadowRoot!.querySelectorAll('sl-button')].find((b) =>
      b.textContent?.includes('Set up with an app manifest')
    )!;
    button.click();
    await waitUntil(() => el.shadowRoot!.querySelector('pre'));
    const request = stub.withArgs(
      '/api/v1/chat/setup/slack/manifest'
    ).firstCall;
    expect(JSON.parse(request.args[1].body)).to.deep.equal({
      app_name: 'Review bot',
    });
    expect(el.shadowRoot!.querySelector('pre')!.textContent).to.equal(yaml);
    const url = new URL(
      el.shadowRoot!.querySelector<HTMLAnchorElement>('a[href*="new_app"]')!
        .href
    );
    expect(url.searchParams.get('manifest_yaml')).to.equal(yaml);
    expect(
      el.shadowRoot!.querySelectorAll('sl-input[type=password]').length
    ).to.equal(2);
  });
  it('requires explicit confirmation to replace the Slack connection named by Finish', async () => {
    const el = await view();
    await service(el, 'slack');
    const root = el.shadowRoot!;
    stub
      .withArgs('/api/v1/chat/setup/slack/manifest')
      .resolves(json({ id: 'draft', manifest_yaml: 'example' }));
    [...root.querySelectorAll('sl-button')]
      .find((button) =>
        button.textContent!.includes('Set up with an app manifest')
      )!
      .click();
    await waitUntil(() => root.querySelector('pre'));
    await discover(el);
    const finish = stub.withArgs('/api/v1/chat/setup/draft/finish');
    finish.onFirstCall().resolves(
      json(
        {
          detail: {
            message: '“Example approvals” is already enabled.',
            connection_id: 'old-connection',
            same_workspace: false,
          },
        },
        409
      )
    );
    finish
      .onSecondCall()
      .resolves(json({ id: 'draft', provider: 'slack' }, 201));
    const created = new Promise<CustomEvent>((resolve) =>
      el.addEventListener(
        'chat-connection-created',
        (event) => resolve(event as CustomEvent),
        { once: true }
      )
    );
    [...root.querySelectorAll('sl-button')]
      .find((button) => button.textContent!.trim() === 'Finish')!
      .click();
    await waitUntil(() => root.querySelector('[role="alert"]'));
    expect(root.querySelector('[role="alert"]')!.textContent).to.include(
      'Example approvals'
    );
    expect(root.textContent).to.include('Choose new Slack channels');
    expect(JSON.parse(finish.firstCall.args[1].body)).not.to.have.property(
      'replace_slack_connection_id'
    );
    [...root.querySelectorAll('sl-button')]
      .find((button) =>
        button.textContent!.includes('Replace the existing connection')
      )!
      .click();
    expect((await created).detail.replaced_connection_id).to.equal(
      'old-connection'
    );
    expect(
      JSON.parse(finish.secondCall.args[1].body).replace_slack_connection_id
    ).to.equal('old-connection');
  });
  it('shows Teams own-app fields and editable manifest URLs', async () => {
    const el = await view();
    await service(el, 'teams');
    const labels = [
      ...el.shadowRoot!.querySelectorAll<SlInput>('sl-input'),
    ].map((input) => input.label);
    expect(labels).to.include.members([
      'Application (client) ID',
      'Directory (tenant) ID',
      'Client secret',
      'Developer website URL',
      'Privacy URL',
      'Terms of use URL',
    ]);
    expect(el.shadowRoot!.textContent).to.include(
      'A Teams administrator must allow'
    );
    expect(el.shadowRoot!.textContent!.replace(/\s+/g, ' ')).to.include(
      "installation's own public origin"
    );
  });
  it('submits Teams credentials once and shows callback and package download', async () => {
    const el = await view();
    await service(el, 'teams');
    await discover(el);
    const call = stub
      .getCalls()
      .find((call) => call.args[0] === '/api/v1/chat/setup')!;
    expect(JSON.parse(call.args[1].body)).to.include({
      provider: 'teams',
      bot_token: 'credential-secret',
      teams_app_id: 'credential-secret',
      teams_app_tenant_id: 'credential-secret',
      teams_developer_url: '',
      teams_privacy_url: '',
      teams_terms_url: '',
    });
    expect((el as any).token).to.equal('');
    expect(el.shadowRoot!.querySelector('sl-copy-button')!.value).to.equal(
      'https://preloop.example.com/api/v1/chat/ingress/draft'
    );
    expect(el.shadowRoot!.textContent).to.include('Download Teams app package');
    expect(el.shadowRoot!.textContent).to.include(
      'Policy changes can take a few hours'
    );
  });
  it('downloads Teams package with authentication and no credentials in the URL', async () => {
    const el = await view();
    await service(el, 'teams');
    await discover(el);
    stub
      .withArgs('/api/v1/chat/setup/draft/teams-package')
      .resolves(new Response('synthetic-zip'));
    const create = sinon
      .stub(URL, 'createObjectURL')
      .returns('blob:synthetic-package');
    const click = sinon.stub(HTMLAnchorElement.prototype, 'click');
    [...el.shadowRoot!.querySelectorAll('sl-button')]
      .find((button) => button.textContent!.includes('Download Teams'))!
      .click();
    await waitUntil(() => click.called);
    expect(create.calledOnce).to.equal(true);
    const call = stub
      .getCalls()
      .find((call) => String(call.args[0]).endsWith('/teams-package'))!;
    expect(new Headers(call.args[1].headers).get('Authorization')).to.equal(
      'Bearer fixture-auth'
    );
    expect(call.args[1].cache).to.equal('no-store');
    expect(click.thisValues[0].download).to.equal('preloop-teams.zip');
  });
  it('reports a failed Teams download while keeping the setup draft', async () => {
    const el = await view();
    await service(el, 'teams');
    await discover(el);
    stub
      .withArgs('/api/v1/chat/setup/draft/teams-package')
      .resolves(json({ detail: 'Expired' }, 404));
    [...el.shadowRoot!.querySelectorAll('sl-button')]
      .find((button) => button.textContent!.includes('Download Teams'))!
      .click();
    await waitUntil(() => !!el.shadowRoot!.querySelector('[role=alert]'));
    expect(el.shadowRoot!.textContent).to.include(
      'Unable to download Teams package'
    );
    expect(el.shadowRoot!.querySelector('form')).to.equal(null);
  });
  it('has no normal bot, workspace ID or slash-token fields for any provider', async () => {
    const el = await view();
    for (const provider of ['mattermost', 'slack', 'discord']) {
      const select = el.shadowRoot!.querySelector('sl-select')!;
      select.value = provider;
      select.dispatchEvent(new Event('sl-change'));
      await el.updateComplete;
      const labels = [...el.shadowRoot!.querySelectorAll<SlInput>('sl-input')]
        .map((item) => item.label)
        .join(' ');
      expect(labels).not.to.match(
        /user ID|workspace ID|team ID|Server ID|Slash command token|public key/i
      );
      expect(el.shadowRoot!.textContent).not.to.include('Add to Slack');
    }
  });
  it('selects a single named team and drops credentials after discovery', async () => {
    const el = await view();
    await service(el, 'mattermost');
    await discover(el);
    expect(el.shadowRoot!.textContent).to.include('Engineering');
    expect(el.shadowRoot!.textContent).to.include('No slash command');
    expect(el.shadowRoot!.querySelector('sl-select')!.value).to.equal(
      'team-one'
    );
    expect(el.shadowRoot!.querySelector('sl-input[type=password]')).to.equal(
      null
    );
    expect((el as any).token).to.equal('');
    let created = false;
    el.addEventListener('chat-connection-created', () => (created = true));
    [...el.shadowRoot!.querySelectorAll('sl-button')]
      .find((button) => button.textContent!.trim() === 'Finish')!
      .click();
    await waitUntil(() => created);
    const post = stub
      .getCalls()
      .find((call) => String(call.args[0]).endsWith('/finish'))!;
    expect(JSON.parse(post.args[1].body)).to.include({
      workspace_id: 'team-one',
      name: 'Discovered bot',
    });
    expect(post.args[1].body).not.to.include('credential-secret');
  });
  it('requires explicit choice among multiple team names', async () => {
    workspaces.push({ id: 'team-two', name: 'Operations' });
    const el = await view();
    await service(el, 'mattermost');
    await discover(el);
    expect(el.shadowRoot!.querySelector('sl-select')!.value).to.equal('');
    expect(el.shadowRoot!.textContent).to.include('Operations');
    expect(
      [...el.shadowRoot!.querySelectorAll('sl-button')].find(
        (button) => button.textContent!.trim() === 'Finish'
      )!.disabled
    ).to.equal(true);
  });
  it('recovers from no teams using the same draft without reentering credentials', async () => {
    workspaces = [];
    const el = await view();
    await service(el, 'mattermost');
    await discover(el);
    const text = el.shadowRoot!.textContent!;
    expect(text).to.include('not a member of any team');
    expect(text).to.include('@team-assistant');
    expect(text).to.include('Invite People');
    expect(text).to.include('Invite Member');
    expect(text).to.include('System Console');
    expect(text).to.include('Add Members');
    expect(text).to.include('30 minutes');
    expect(
      el.shadowRoot!.querySelector(
        'a[href="https://docs.mattermost.com/developers/integrate/reference/bot-accounts/"]'
      )
    ).not.to.equal(null);
    const finish = () =>
      [...el.shadowRoot!.querySelectorAll('sl-button')].find(
        (button) => button.textContent!.trim() === 'Finish'
      )!;
    const refresh = () =>
      [...el.shadowRoot!.querySelectorAll('sl-button')].find((button) =>
        button.textContent!.includes('Refresh installation')
      )!;
    expect(finish().disabled).to.equal(true);
    stub
      .withArgs('/api/v1/chat/setup/draft/refresh')
      .onFirstCall()
      .resolves(json({ detail: 'Provider temporarily unavailable' }, 422));
    refresh().click();
    await waitUntil(() =>
      el.shadowRoot!.textContent!.includes('Provider temporarily unavailable')
    );
    expect(finish().disabled).to.equal(true);
    expect(el.shadowRoot!.querySelector('form')).to.equal(null);
    workspaces = [{ id: 'added-team', name: 'Added team' }];
    refresh().click();
    await waitUntil(() => el.shadowRoot!.textContent!.includes('Added team'));
    await waitUntil(() => !finish().disabled);
    expect(el.shadowRoot!.querySelector('sl-select')!.value).to.equal(
      'added-team'
    );
    expect((el as any).token).to.equal('');
    const refreshes = stub
      .getCalls()
      .filter((call) => String(call.args[0]).endsWith('/refresh'));
    expect(refreshes).to.have.length(2);
    for (const call of refreshes) {
      expect(call.args[0]).to.equal('/api/v1/chat/setup/draft/refresh');
      expect(JSON.parse(call.args[1].body)).to.deep.equal({});
    }
    expect(
      stub.getCalls().filter((call) => call.args[0] === '/api/v1/chat/setup')
    ).to.have.length(1);
    let created = false;
    el.addEventListener('chat-connection-created', () => (created = true));
    finish().click();
    await waitUntil(() => created);
    const post = stub
      .getCalls()
      .find((call) => String(call.args[0]).endsWith('/finish'))!;
    expect(post.args[0]).to.equal('/api/v1/chat/setup/draft/finish');
    expect(JSON.parse(post.args[1].body).workspace_id).to.equal('added-team');
    expect(post.args[1].body).not.to.include('credential-secret');
  });
  it('clears token material when disconnected', async () => {
    const el = await view();
    (el as any).token = 'credential-secret';
    el.remove();
    expect((el as any).token).to.equal('');
    expect((el as any).secret).to.equal('');
  });
});
