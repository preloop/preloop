import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './approval-workflow-dialog';

describe('approval-workflow-dialog Slack', () => {
  let fetchStub: sinon.SinonStub;
  let posted: any = null;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    posted = null;
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/approval-routes/slack-test')) {
          posted = JSON.parse(String(init?.body));
          return new Response(
            JSON.stringify({
              ok: true,
              message: 'Sent. Check the channel you picked in Slack.',
            }),
            { status: 200 }
          );
        }
        return new Response('[]', { status: 200 });
      });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  it('shows Slack setup steps and sends a test message', async () => {
    const el: any = await fixture(
      html`<approval-workflow-dialog open></approval-workflow-dialog>`
    );
    el._approvalType = 'slack';
    await el.updateComplete;
    const root = el.shadowRoot!;
    const steps = root.querySelector('[data-testid="slack-steps"]')!;
    expect(steps.querySelectorAll('li').length).to.equal(4);
    const manifest = new URL(steps.querySelector('a')!.href).searchParams.get(
      'manifest_json'
    );
    const app = JSON.parse(manifest!);
    expect(app.settings.incoming_webhooks.incoming_webhooks_enabled).to.be.true;
    expect(app.oauth_config.scopes.bot).to.deep.equal(['incoming-webhook']);
    expect(root.querySelector('[aria-label="Webhook URL"]').type).to.equal(
      'password'
    );
    expect(steps.textContent).to.contain('Add New Webhook to Workspace');
    expect(root.querySelector('.slack-guide a')!.getAttribute('href')).to.equal(
      'https://docs.preloop.ai/guide/approvals/slack'
    );

    el._webhookUrl = 'https://hooks.slack.com/services/T000/B000/XXXX';
    await el.updateComplete;
    const button = root.querySelector('[data-testid="slack-test"]')!;
    button.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    button.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    await waitUntil(() => root.querySelector('.slack-test [role="status"]'));
    expect(
      fetchStub
        .getCalls()
        .filter((call) =>
          String(call.args[0]).endsWith('/approval-routes/slack-test')
        )
    ).to.have.length(1);
    expect(posted).to.deep.equal({
      webhook_url: 'https://hooks.slack.com/services/T000/B000/XXXX',
    });
    expect(root.querySelector('.slack-test')!.textContent).to.contain('Sent.');
  });
  it('tests a saved webhook by workflow ID', async () => {
    const policy = {
      id: 'sample-id',
      name: 'Saved notices',
      approval_type: 'slack',
      approval_config: { webhook_url: '••••••••' },
    };
    const el: any = await fixture(
      html`<approval-workflow-dialog
        open
        .policy=${policy}
      ></approval-workflow-dialog>`
    );
    const button = el.shadowRoot.querySelector('[data-testid="slack-test"]');
    expect(button.disabled).to.be.false;
    button.click();
    await waitUntil(() => posted !== null);
    expect(posted).to.deep.equal({ workflow_id: 'sample-id' });
  });
  for (const type of ['mattermost', 'teams', 'webhook']) {
    it(`says that the ${type} webhook is saved without showing it`, async () => {
      const el: any = await fixture(
        html`<approval-workflow-dialog
          open
          .policy=${{
            id: 'sample-id',
            name: 'Saved notices',
            approval_type: type,
            approval_config: { webhook_url: '••••••••' },
          }}
        ></approval-workflow-dialog>`
      );
      const input = el.shadowRoot.querySelector(
        'sl-input[aria-label="Webhook URL"]'
      );
      expect(input.type).to.equal('password');
      expect(input.parentElement.textContent).to.include(
        'Saved webhook. Paste a new URL to replace it.'
      );
    });
  }
  it('shows help for the selected type after switching from Slack to Standard', async () => {
    const el: any = await fixture(
      html`<approval-workflow-dialog open></approval-workflow-dialog>`
    );
    el._slackConnections = [{ id: 'test-connection', name: 'Review bot' }];
    el._approvalType = 'slack_bot';
    await el.updateComplete;
    const typeRow = el.shadowRoot.querySelector('.workflow-type-row');
    expect(typeRow.textContent).to.include(
      'Slack messages have approval buttons'
    );
    const select = typeRow.querySelector('sl-select');
    select.value = 'standard';
    select.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(typeRow.querySelector('small')).to.equal(null);
  });
});
